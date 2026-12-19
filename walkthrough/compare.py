"""Descriptive A/B comparison of explicitly paired Walkthrough report devices."""

from collections import Counter
from contextlib import ExitStack, nullcontext, redirect_stderr, redirect_stdout
from html import escape
import json
import math
from pathlib import Path
import re
import sys

import numpy as np

from . import anonymize, catalog, extract, inventory, replay, report, saved
from .body_roles import ROLES
from .safe_tree import TemporaryFolder, make_dir


MIN_POSE_S = 60


def role(row):
    name = row.get('confirmed_role') or row.get('guess')
    return name if name in ROLES else 'unknown'


def pairs(left, right, mappings, roles):
    """Never match by order, equal aliases, or a role that the caller didn't confirm."""
    result = []
    for mapping in mappings:
        a, sep, b = mapping.partition('=')
        if not sep or not a.startswith('A:') or not b.startswith('B:'):
            raise replay.InputError('Use --map "A:device=B:device" for each pair.')
        a, b = a[2:], b[2:]
        if a not in left or b not in right:
            raise replay.InputError('Unmatched device. Check both Body reports and confirm the device IDs.')
        result.append((a, b, role(left[a]) if role(left[a]) == role(right[b]) else 'unknown'))
    for name in roles:
        matches = [[key for key, row in side.items() if role(row) == name] for side in (left, right)]
        if name not in ROLES or any(len(group) != 1 for group in matches):
            raise replay.InputError('Unmatched or ambiguous role. Use --map for the exact pair.')
        result.append((matches[0][0], matches[1][0], name))
    if not result:
        raise replay.InputError('No device mapping confirmed. Supply --map "A:device=B:device" or --confirm-role ROLE.')
    if any(len({row[i] for row in result}) != len(result) for i in (0, 1)):
        raise replay.InputError('A device may appear in only one confirmed pair.')
    return result


def mapped_bases(data):
    bases = data[2].get('bases')
    return bases if isinstance(bases, dict) and all(isinstance(r, dict) for r in bases.values()) else {}


def stations(data):
    names = set(mapped_bases(data))
    section = data[4]['replay'] or {}
    names.update(section.get('rejections', {}).get('bases', {}))
    names.update(p['base'] for p in data[3]['pairs'] if p.get('base'))
    return names


def physical_id(name):
    return re.fullmatch(r'LHB-[0-9a-fA-F]{8}', name) and name != 'LHB-00000000'


def base_pairs(a, b, identified):
    left, right = stations(a), stations(b)
    # A shared channel or anonymous display name never identifies physical hardware.
    common = {s for s in left & right if identified and physical_id(s)}
    return ([(s, s) for s in sorted(common)] + [(s, None) for s in sorted(left - common)]
            + [(None, s) for s in sorted(right - common)])


def rounded_pose(row):
    """Map-frame position to 1 mm and rotation matrix elements to 0.0001."""
    xyz, rotation = row.get('base_xyz_m'), row.get('rotation')
    if not isinstance(rotation, list) or len(rotation) != 3:
        return None
    try:
        if not all(isinstance(v, list) and len(v) == 3 and all(map(catalog.number, v))
                   for v in (xyz, *rotation)):
            return None
        matrix = np.array(rotation, dtype=float)
        if (np.max(np.abs(matrix)) > 1.001 or not np.allclose(matrix.T @ matrix, np.eye(3), atol=.001)
                or np.linalg.det(matrix) < 0):
            return None
    except OverflowError:
        return None
    return (tuple(round(x, 3) for x in xyz), tuple(round(x, 4) for v in rotation for x in v))


def room_signature(a, b):
    """Compare parsed stations only. Return evidence categories, never station identifiers."""
    first, second = mapped_bases(a), mapped_bases(b)
    identified = all(bases and not side[0].get('anonymized') and not side[2].get('anonymized')
                     and all(map(physical_id, bases)) for side, bases in ((a, first), (b, second)))
    unknown = []
    differences = []

    def signature(label, bases):
        if not bases:
            unknown.append(f'{label} has no usable map stations.')
            return {}
        measured = [row.get('channel') for row in bases.values()]
        counts = Counter(c for c in measured if type(c) is int and 1 <= c <= 16)
        rows = {}
        for key, row in bases.items():
            channel = row.get('channel')
            if type(channel) is not int or counts[channel] != 1:
                channel = None
            rows[key] = channel, rounded_pose(row)
        if any(c is None for c, _ in rows.values()):
            unknown.append(f'{label} has missing, invalid or duplicate measured channels.')
        if any(p is None for _, p in rows.values()):
            unknown.append(f'{label} has missing or invalid base poses.')
        return rows

    left, right = signature('A', first), signature('B', second)
    if left and right:
        if len(left) != len(right):
            differences.append('base count')
        if identified and left.keys() != right.keys():
            differences.append('IDs')

        def changed(index):
            # A missing measurement cannot cancel a difference on another base.
            x = Counter(row[index] for row in left.values())
            y = Counter(row[index] for row in right.values())
            if None not in x and None not in y and x != y:
                return True
            return identified and any(left[k][index] != right[k][index]
                                      and None not in (left[k][index], right[k][index])
                                      for k in left.keys() & right.keys())

        # Without IDs, a swap across unchanged poses is still a channel change.
        # Exclude a pose if any station there lacks a measured channel.
        poses = changed(1)
        incomplete = {p for rows in (left, right) for c, p in rows.values() if c is None}

        def assignments(rows):
            return Counter((c, p) for c, p in rows.values() if p and p not in incomplete)

        channels = changed(0)
        if not identified and not poses and all(p for rows in (left, right) for _, p in rows.values()):
            channels |= assignments(left) != assignments(right)
        if channels:
            differences.append('channels')
        if poses:
            differences.append('poses')
    status = 'differs' if differences else 'unknown' if unknown else 'same'
    return dict(status=status, differences=differences, unknown=unknown, uses_ids=identified)


def metrics(data, name):
    body, radio, _, planes, driver = data
    seconds = body['devices'][name]['evidence']['pose_s']
    minutes = seconds / 60
    wireless = radio['devices'].get(name, {})
    section = driver['replay']
    losses = [row for row in section['losses'] if row['device'] == name] if section else []
    tracked = section and any(row['device'] == name and row['kind'] == 'tracking' for row in section['timeline'])
    durations = [row['duration_s'] for row in losses]
    total = sum(durations) if tracked and None not in durations else None
    assessed = [p for p in planes['pairs'] if p['device'] == name and p['verdict'] is not None]
    count = len(losses) if tracked else None
    missing = wireless.get('missing')
    return dict(pose_minutes=minutes, missing_samples=missing,
                expected_samples=wireless['received'] + missing if missing is not None else None,
                missing_pct=wireless.get('missing_pct'), losses=count, loss_seconds=total,
                losses_per_pose_minute=count / minutes if tracked and minutes else None,
                loss_seconds_per_pose_minute=total / minutes if total is not None and minutes else None,
                assessed_pairs=len(assessed),
                plane_split_pairs=sum(p['verdict'] == 'plane_split' for p in assessed) if assessed else None)


def base_metrics(data, name, station):
    section = data[4]['replay']
    rejections = section and section['rejections']
    runs = None
    if station and rejections and rejections['counts_match']:
        runs = sum(g['count'] for g in rejections['groups'] if g['base'] == station and g['device'] == name)
    rows = mapped_bases(data).get(station, {}).get('devices', [])
    row = next((r for r in rows if r['device'] == name), {})
    expected, seen = row.get('adjusted_expected'), row.get('adjusted_seen')
    coverage = report.pct(seen, expected) if expected and expected >= data[2]['minimum_expected'] else None
    return dict(rejection_runs=runs, adjusted_seen=seen, adjusted_expected=expected, coverage_pct=coverage)


def deltas(left, right):
    def rounded(value):
        if value is None:
            return None
        if type(value) not in (int, float) or not math.isfinite(value):
            raise replay.InputError('Invalid numeric field in report. Rebuild the session.')
        return round(value, 6)

    result = {}
    for key in left:
        a, b = rounded(left[key]), rounded(right[key])
        result[key] = dict(a=a, b=b, delta=rounded(b - a) if None not in (a, b) else None)
    return result


def analyze(a, b, mappings=(), roles=()):
    matched = pairs(a[0]['devices'], b[0]['devices'], mappings, roles)
    room = room_signature(a, b)
    warnings, reasons = [], []
    room_notes = [f"Room: {room['status']}.", *room['unknown']]
    if not room['uses_ids']:
        room_notes.append('Physical base identity is unknown. Only measured channels and poses are compared.')
    if any((side[0].get('inputs') or {}).get('current_room') for side in (a, b)):
        room_notes.append('Current saved room used. Verify the capture pairing.')
    if room['status'] == 'differs':
        reasons.append('Room conditions differ.')
        warnings.append('Room change: ' + ', '.join(room['differences']) + '.')
    keys = [catalog.input_hash(side[0], 'recording') for side in (a, b)]
    if keys[0] and keys[0] == keys[1]:
        reasons.append('Both reports use the same recording.')
    elif a[0].get('session_id') and a[0]['session_id'] == b[0].get('session_id'):
        # Same tracked positions, whatever the file bytes (a recompressed or renamed copy).
        reasons.append('Identical tracked paths. Cannot establish independent recordings.')
    builds = [(side[0].get('inputs') or {}).get('build') for side in (a, b)]
    if all(builds) and builds[0] != builds[1]:
        warnings.append('Recorded builds differ.')
    stations_ab = base_pairs(a, b, room['uses_ids'])
    rows = []
    for index, (x, y, name) in enumerate(matched, 1):
        values = deltas(metrics(a, x), metrics(b, y))
        if name == 'unknown':
            reasons.append('Role unknown or inconsistent across devices.')
        if min(values['pose_minutes'][k] for k in ('a', 'b')) < MIN_POSE_S / 60:
            reasons.append(f'Less than {MIN_POSE_S} seconds of pose exposure on a matched device.')
        if values['losses']['delta'] is None:
            reasons.append('Missing replay tracking evidence.')
        bases = []
        for number, (s, t) in enumerate(stations_ab, 1):
            changes = deltas(base_metrics(a, x, s), base_metrics(b, y, t))
            bases.append(dict(base=f'station-{number}', side='both' if s and t else 'A' if s else 'B',
                              metrics=changes))
        rows.append(dict(device=f'pair-{index}', role=name, metrics=values, bases=bases))
    # Only ordinal pair IDs and allowlisted role names leave this function. Never export
    # source labels, map hashes, paths, recording titles, timestamps, or private prose.
    totals = {}
    for row in rows:
        if row['role'] != 'unknown':
            total = totals.setdefault(row['role'], dict(a=0, b=0, delta=0))
            for key in total:
                total[key] = round(total[key] + row['metrics']['pose_minutes'][key], 6)
    result = dict(verdict='inconclusive' if reasons else 'descriptive', warnings=warnings,
                  room=room, room_notes=room_notes, role_minutes=totals, reasons=list(dict.fromkeys(reasons)), pairs=rows)
    return anonymize.apply(None, {}, data=result)


def render(data):
    def value(n):
        return 'unknown' if n is None else f'{n:g}'

    def rows(metrics):
        labels = {'losses': 'Tracking interruptions', 'loss_seconds': 'Tracking interrupted (seconds)',
                  'losses_per_pose_minute': 'Interruptions per tracked minute',
                  'loss_seconds_per_pose_minute': 'Seconds interrupted per tracked minute',
                  'missing_samples': 'Missing motion samples', 'missing_pct': 'Missing motion samples (%)'}
        return [[labels.get(key, key.replace('_', ' ')), *(value(metric[k]) for k in ('a', 'b', 'delta'))]
                for key, metric in metrics.items()]

    parts = [f"<h2>{escape(data['verdict'].title())}</h2>"]
    parts.extend(f'<p>{escape(line)}</p>' for line in data['room_notes'])
    parts.extend(f'<p class="warn">{escape(line)}</p>' for line in data['warnings'] + data['reasons'])
    parts.append('<p>B minus A, in confirmed pair order. Percent changes are percentage points. '
                 'Each row covers the full session. Replay tracking interruptions and rejection runs use the recording clock. '
                 'Unknown means evidence was unavailable or insufficient. A difference alone cannot establish cause.</p>')
    head = ['Metric', 'A', 'B', 'Change']
    if data['role_minutes']:
        parts.append(report.table(['Role (device minutes)', *head[1:]], rows(data['role_minutes'])))
    for pair in data['pairs']:
        parts.append(f"<h2>{escape(pair['device'])} &middot; {escape(pair['role'])}</h2>")
        parts.append(report.table(head, rows(pair['metrics'])))
        parts.append(report.table(['Station', 'In', *head],
                                  [[base['base'], base['side'], *row] for base in pair['bases']
                                   for row in rows(base['metrics'])]))
    return report.html_page('Compare sessions', 'A and B', ''.join(parts))


def write(data, out, *, hold=nullcontext):
    """hold(folder) can keep the new folder in place, and check it again, while both files are written."""
    payload = json.dumps(data, allow_nan=False, indent=2) + '\n'
    page = render(data)
    out = catalog.check_location(out, forbid_catalog=True)
    out.mkdir(parents=True, exist_ok=False)
    with hold(out):
        for name, text in (('compare.json', payload), ('compare.html', page)):
            with (out / name).open('x', encoding='utf-8') as handle:
                handle.write(text)


def load_session(source, linked, tool, stack, anonymous, no_cache, replay_priority='normal'):
    from . import cli

    source = replay.local_path(source)
    if source.is_dir():
        if linked:
            raise replay.InputError('Use a linked report only with a recording or zip.')
        folder = source
    elif linked:
        folder = replay.local_path(linked)
    else:
        # Made and held now, like the run's own work folders, so it cannot be swapped before the run fills it.
        folder = make_dir(Path(stack.enter_context(TemporaryFolder(prefix='walkthrough-compare-'))) / 'report')
        # Pair on private data in temporary storage. Never join generated aliases.
        fresh = anonymous or no_cache
        action = 'Replaying recording' if fresh else 'Preparing recording'
        print(f'{action} ({replay_priority} speed)', file=sys.stderr, flush=True)
        with ExitStack() as output:
            if anonymous:
                output.enter_context(redirect_stdout(None))
                output.enter_context(redirect_stderr(None))
            cli.run_all(source, folder, lhtool=tool, no_cache=fresh, replay_priority=replay_priority)
    data = inventory.report_set(folder)
    if linked:
        # The linked report supplies the solved map and measured channels. Only
        # the recording needs to be identified here, even for a repacked ZIP.
        with TemporaryFolder(prefix='walkthrough-compare-') as scratch:
            try:
                recording = replay.intake(source, scratch=Path(scratch)).recording
            except replay.MissingRoom:
                recording = source
            catalog.check_recording(data[0], extract.sha256(recording))
    return data


def run(args):
    saved.check_output(catalog.physical_path(args.out))
    with ExitStack() as stack:
        a, b = [load_session(path, linked, args.lhtool, stack, args.anonymize, args.no_cache, args.replay_priority)
                for path, linked in ((args.a, args.report_a), (args.b, args.report_b))]
        data = analyze(a, b, args.map, args.confirm_role)
        for note in data['room_notes']:
            print(note)
        for warning in data['warnings']:
            print('Warning:', warning, file=sys.stderr)
        write(data, args.out)
        print('Comparison:', data['verdict'], '- open compare.html in the output folder.')


def add_command(commands):
    parser = commands.add_parser('compare', help='compare two reports or bug-report zips with confirmed device pairs')
    parser.set_defaults(action=run)
    parser.add_argument('a', type=Path, metavar='A')
    parser.add_argument('b', type=Path, metavar='B')
    parser.add_argument('--map', action='append', default=[], metavar='A:DEVICE=B:DEVICE')
    parser.add_argument('--confirm-role', action='append', default=[], metavar='ROLE')
    for side in ('a', 'b'):
        parser.add_argument('--report-' + side, type=Path, help='reuse a matching private report for this zip')
    parser.add_argument('--lhtool', type=Path)
    replay.add_priority_argument(parser)
    parser.add_argument('--out', type=Path, default=Path('comparison'), help='new folder (default: comparison)')
    parser.add_argument('--no-cache', action='store_true', help='skip saved analyses for temporary reports')
    parser.add_argument('--anonymize', action='store_true',
                        help='hide local diagnostics and skip saved analyses. Output always uses aliases')
