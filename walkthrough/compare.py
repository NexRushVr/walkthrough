"""Descriptive A/B comparison of explicitly paired Walkthrough report devices."""

from collections import Counter
from contextlib import ExitStack, nullcontext, redirect_stderr, redirect_stdout
from html import escape
from itertools import count
import json
import math
import os
from pathlib import Path
import re
import sys

import numpy as np

from . import (anonymize, catalog, extract, inventory, jump_verdict, jumps, loss_map, model_scale, reach, replay, report,
               saved, tool_identity, verdicts, wear)
from .body_roles import ROLES, not_worn, placement
from .report import unused
from .safe_tree import TemporaryFolder, make_dir


MIN_POSE_S = 60
MAX_LENGTH_RATIO = 1.1
# Above the drift from refitting one map, below the smallest change seen between two maps.
SAME_POSITION_M, SAME_ROTATION = .002, .0005
# Also said when two openhouse versions replay one recording (try_version).
TOO_SHORT = 'Recording length is missing or too short. Record at least a minute each time.'
LITTLE_TRACKING = f'Too little tracking time. Record at least {MIN_POSE_S} seconds of tracked movement each time.'


def role(row):
    return placement(row.get('confirmed_role') or row.get('guess'))


def unworn(a, b, selected=()):
    """Trackers that hardly moved and look not worn in both recordings. They have no placement to compare."""
    first, second = (side[0]['devices'] for side in (a, b))
    return {device for device in first.keys() & second.keys()
            if device not in selected and not_worn(first[device]) and not_worn(second[device])}


def left_out(a, b, matched):
    """The unworn trackers that the placement check skips. Only private reports of the same trackers get there."""
    if (any(side[0].get('anonymized') for side in (a, b)) or a[0]['devices'].keys() != b[0]['devices'].keys()
            or any(x != y for x, y, _ in matched)):
        return set()
    return unworn(a, b, {x for x, _, _ in matched})


def matching_placements(a, b, selected=()):
    """The whole setup must match, including trackers outside the selected pair.

    A tracker that looks not worn both times is not part of the setup. One of the selected pair,
    or one worn in only one of the recordings, still counts.
    """
    spare = unworn(a, b, selected)
    first, second = ({device: role(row) for device, row in side[0]['devices'].items() if device not in spare}
                     for side in (a, b))
    positions = set(first.values())
    return (first == second and len(positions) == len(first)
            and positions.isdisjoint({'unknown', 'foot', 'hand', 'knee', 'elbow'}))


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
    names = {s for s, base in mapped_bases(data).items() if not unused(base)}
    events = (data[0].get('inputs') or {}).get('replay_events') or {}
    names.update(events.get('stations', []))
    section = data[4].get('replay') or {}
    for event in section.get('timeline') or []:
        names.update(event[k] for k in ('base', 'primary', 'contradicting') if event.get(k))
    rejections = section.get('rejections', {})
    names.update(rejections.get('bases', {}))
    names.update(group['base'] for group in rejections.get('groups', []) if group.get('base'))
    names.update(run['correction_base'] for group in rejections.get('groups', [])
                 for run in group.get('runs', []) if run.get('correction_base'))
    names.update(p['base'] for p in data[3].get('pairs', []) if p.get('base'))
    return names


def physical_id(name):
    return re.fullmatch(r'LHB-[0-9a-fA-F]{8}', name) and name != 'LHB-00000000'


def private_maps(a, b):
    return not any(side[i].get('anonymized') for side in (a, b) for i in (0, 2))


def base_pairs(a, b):
    left, right = stations(a), stations(b)
    # A shared channel or anonymous display name never identifies physical hardware.
    common = set(filter(physical_id, left & right)) if private_maps(a, b) else set()
    return ([(s, s) for s in sorted(common)] + [(s, None) for s in sorted(left - common)]
            + [(None, s) for s in sorted(right - common)])


def own_labels(data):
    """{station: its label in a copy of this report with hidden IDs}: "Base ch 9", or "Base K" without a known
    channel. Never a serial."""
    bases = mapped_bases(data)
    labels = report.base_labels(bases, [row.get('channel') for row in bases.values()])
    for station in sorted(stations(data) - labels.keys()):  # the room map lacks it
        hidden = re.fullmatch(r'Base (ch \d+[a-z]*|[A-Z]{1,2})', station) and station not in labels.values()
        labels[station] = station if hidden else free_letter(labels.values())
    return labels


def free_letter(taken):
    return next(label for i in count(1) if (label := f'Base {report.unnumbered(i)}') not in taken)


def station_labels(a, b, paired):
    """One label for each row of base_pairs(): the one that the recording's other pages have. A station of both
    recordings has the letter of A. No other row has the label of such a station, so none can be taken for it."""
    own = own_labels(a), own_labels(b)
    rows = []
    for pair in paired:
        found = [labels[station] for labels, station in zip(own, pair) if station]
        rows.append(' / '.join(dict.fromkeys(label for label in found if label.startswith('Base ch '))) or found[0])
    counts, seen = Counter(rows), Counter()
    in_both = {label for label, pair in zip(rows, paired) if all(pair)}
    for i, label in enumerate(rows):
        if label in in_both and counts[label] > 1:
            seen[label] += 1
            if label.startswith('Base ch '):  # another station took over the channel
                rows[i] = label + report.letters(seen[label]).lower()
            elif seen[label] > 1:
                rows[i] = free_letter({*own[0].values(), *own[1].values(), *rows})
    return rows


def station_pose(row):
    """Map-frame position and rotation matrix elements, or None when they cannot be a real pose."""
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
    return tuple(xyz), tuple(x for v in rotation for x in v)


def same_pose(a, b):
    """Each replay fits the stations again, so one map gives slightly different poses every time."""
    return all(abs(x - y) <= limit for limit, v, w in zip((SAME_POSITION_M, SAME_ROTATION), a, b)
               for x, y in zip(v, w))


def room_signature(a, b):
    """Compare parsed stations only. Return evidence categories, never station identifiers."""
    first, second = mapped_bases(a), mapped_bases(b)
    private = private_maps(a, b)
    identified = private and all(bases and all(map(physical_id, bases)) for bases in (first, second))
    unknown = []
    differences = []
    if private:
        # Maps keep retired stations. One that neither recording saw cannot change the result.
        idle = {k for k in filter(physical_id, first.keys() | second.keys())
                if all(k not in bases or unused(bases[k]) for bases in (first, second))}
        if first.keys() - idle and second.keys() - idle:
            first, second = ({k: row for k, row in bases.items() if k not in idle} for bases in (first, second))

    def signature(label, bases):
        if not bases:
            unknown.append(f'{label} has no usable map stations.')
            return {}
        if private and not all(map(physical_id, bases)):
            unknown.append(f'{label} has unidentified base stations.')
        measured = [row.get('channel') for row in bases.values()]
        counts = Counter(c for c in measured if type(c) is int and 1 <= c <= 16)
        rows = {}
        for key, row in bases.items():
            channel = row.get('channel')
            if type(channel) is not int or counts[channel] != 1:
                channel = None
            rows[key] = channel, station_pose(row)
        if any(c is None for c, _ in rows.values()):
            unknown.append(f'{label} has missing, invalid or duplicate measured channels.')
        if any(p is None for _, p in rows.values()):
            unknown.append(f'{label} has missing or invalid base poses.')
        return rows

    left, right = signature('A', first), signature('B', second)
    known = [p for _, p in left.values() if p]
    right = {k: (c, p and next((q for q in known if same_pose(p, q)), p)) for k, (c, p) in right.items()}
    maps = [(side[0].get('inputs') or {}).get('room') or {} for side in (a, b)]
    # Both recordings choose the same way between the same saved layouts. Older reports do not name them.
    if all('ambiguous' in room for room in maps) and maps[0]['ambiguous'] != maps[1]['ambiguous']:
        unknown.append('The two room maps hold different saved layouts for the same stations.')
    if private:
        extra = (stations(a) ^ stations(b)) - first.keys() - second.keys()
        if any(map(physical_id, extra)):
            unknown.append('Only one recording saw an extra base station. Its position is missing from the room map.')
    if left and right:
        if len(left) != len(right):
            differences.append('base count')
        common = set()
        if private:
            known_a, known_b = (set(filter(physical_id, rows)) for rows in (left, right))
            common = known_a & known_b
            # An unreadable ID alone does not prove a replacement. Keep any known
            # swaps at the same measured position, even with a third unknown base.
            def assignments_by_id(rows, ids):
                return {rows[k]: k for k in ids if None not in rows[k]}

            a_ids, b_ids = assignments_by_id(left, known_a), assignments_by_id(right, known_b)
            if (len(known_a | known_b) > min(len(left), len(right))
                    or any(a_ids[p] != b_ids[p] for p in a_ids.keys() & b_ids.keys())):
                differences.append('IDs')

        def changed(index):
            # A missing measurement cannot cancel a difference on another base.
            x = Counter(row[index] for row in left.values())
            y = Counter(row[index] for row in right.values())
            if None not in x and None not in y and x != y:
                return True
            return any(left[k][index] != right[k][index] and None not in (left[k][index], right[k][index])
                       for k in common)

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


def pose_seconds(data, name):
    value = (data[0]['devices'][name].get('evidence') or {}).get('pose_s')
    return value if verdicts._valid(value) else None


def metrics(data, name, *, worn=False):
    """worn: count only while the tracker was worn. Both reports must be able to tell, or neither does it."""
    _, radio, _, planes, driver = data
    section = driver.get('replay') or {}
    seconds = wear.worn_pose_seconds(section, name) if worn else pose_seconds(data, name)
    minutes = seconds / 60 if seconds is not None else None
    wireless = radio['devices'].get(name, {})
    losses = [row for row in (wear.counted(section) if worn else section.get('losses') or []) if row['device'] == name]
    tracked = isinstance(section.get('losses'), list) and any(
        row['device'] == name and row['kind'] == 'tracking' for row in section.get('timeline') or [])
    durations = [wear.lost_seconds(row) if worn else row['duration_s'] for row in losses]
    total = sum(durations) if tracked and None not in durations else None
    assessed = [p for p in planes['pairs'] if p['device'] == name and p['verdict'] is not None]
    count = len(losses) if tracked else None
    measured = wireless.get('motion_measured', True) is True
    missing = wireless.get('missing') if measured else None
    missing_pct = loss_map.percentage(wireless.get('missing_pct')) if measured else None
    return dict(pose_minutes=minutes, missing_samples=missing,
                expected_samples=wireless['received'] + missing if missing is not None else None,
                missing_pct=missing_pct, losses=count, loss_seconds=total,
                losses_per_pose_minute=count / minutes if tracked and minutes else None,
                loss_seconds_per_pose_minute=total / minutes if total is not None and minutes else None,
                assessed_pairs=len(assessed),
                plane_split_pairs=sum(p['verdict'] == 'plane_split' for p in assessed) if assessed else None,
                **jump_verdict.measures(section, name, tracked, worn=worn))


def receiver_windows(data, device):
    """The saved average can include a partial window from before recording started."""
    row = data[1]['devices'].get(device) or {}
    radio = row.get('radio_exchange')
    width = loss_map.RADIO_WINDOW
    if not isinstance(radio, dict) or radio.get('window_s') != width or not isinstance(radio.get('windows'), list):
        return []
    full = []
    for window in radio['windows']:
        if not isinstance(window, dict):
            return []
        start, end = window.get('start_s'), window.get('end_s')
        loss = loss_map.percentage(window.get('loss_pct'))
        pose = window.get('pose_s')
        if (not verdicts._number(start) or not verdicts._valid(end)
                or not math.isclose(end - start, width, abs_tol=1e-6) or end > data[1]['duration_s']):
            return []
        if start < 0:
            continue
        if loss is None or not verdicts._valid(pose) or not width / 2 <= pose <= width:
            return []
        full.append((start, loss))
    full.sort()
    if any(y[0] - x[0] < .9 * width for x, y in zip(full, full[1:])):
        return []
    return full


def receiver_rates(a, x, b, y):
    left, right = receiver_windows(a, x), receiver_windows(b, y)
    # Require the same parts of the routine, allowing 10% of a window for timing jitter.
    if (not left or len(left) != len(right)
            or any(abs(t - u) > .1 * loss_map.RADIO_WINDOW for (t, _), (u, _) in zip(left, right))):
        return None, None
    return tuple(sum(loss for _, loss in windows) / len(windows) for windows in (left, right))


def measured_passes(data, row):
    minimum = data[2].get('minimum_expected')
    return (type(minimum) is int and minimum > 0 and verdicts.measured_passes(row)
            and row['adjusted_expected'] >= minimum)


def coverage_rating(data):
    """A whole-room comparison needs one usable row per worn tracker at each station heard."""
    devices = data[0]['devices'].keys()
    if not data[3]['pairs']:
        return verdicts.UNKNOWN
    for base in mapped_bases(data).values():
        if unused(base):
            continue
        rows = base.get('devices')
        if (not isinstance(rows, list) or len(rows) != len(devices)
                or not all(measured_passes(data, row) or verdicts._dict(row).get('not_worn') is True for row in rows)
                or {row.get('device') for row in rows} != devices):
            return verdicts.UNKNOWN
    return verdicts.coverage(data[2], supported=True, paired=True).rating


def base_metrics(data, name, station):
    section = data[4].get('replay') or {}
    rejections = section.get('rejections')
    runs = None
    if station and rejections and rejections['counts_match']:
        runs = sum(len(wear.worn_runs(section, g)) if 'runs' in g else g['count']
                   for g in rejections['groups'] if g['base'] == station and g['device'] == name)
    rows = mapped_bases(data).get(station, {}).get('devices') or []
    row = next((r for r in rows if isinstance(r, dict) and r.get('device') == name), {})
    expected, seen = row.get('adjusted_expected'), row.get('adjusted_seen')
    coverage = report.pct(seen, expected) if measured_passes(data, row) else None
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
        room_notes.append('Physical base identity is unknown for one or more stations. Unidentified stations stay separate.')
    for side in (a, b):
        inputs = side[0].get('inputs') or {}
        if inputs.get('current_room'):
            note = (replay.CLIP_ROOM_NOTE if inputs.get('clip') else
                    'Current saved room used. Verify the capture pairing.')
            if note not in room_notes:
                room_notes.append(note)
    if spare := len(left_out(a, b, matched)):
        room_notes.append(f'{spare} tracker hardly moved in both recordings and looks not worn. '
                          'It is left out of the placement check. If you wore it, confirm its placement.'
                          if spare == 1 else
                          f'{spare} trackers hardly moved in both recordings and look not worn. '
                          'They are left out of the placement check. If you wore one, confirm its placement.')
    for name, side in zip('AB', (a, b)):
        if side[0].get('cut_off') is True:
            warnings.append(f'Recording {name} {replay.CUT_OFF_CAUSE.removeprefix("This recording ")} '
                            'The comparison uses the part that is there.')
    if room['status'] == 'differs':
        reasons.append('Room conditions differ.')
        warnings.append('Room change: ' + ', '.join(room['differences']) + '.')
    keys = [catalog.input_hash(side[0], 'recording') for side in (a, b)]
    duplicate = keys[0] and keys[0] == keys[1]
    if duplicate:
        reasons.append('Both reports use the same recording.')
    elif report.same_session(a[0], b[0]):
        duplicate = True
        # Same tracked positions, whatever the file bytes (a recompressed or renamed copy).
        reasons.append('Identical tracked paths. Cannot establish independent recordings.')
    builds = [tool_identity.said_live(side[0]) or (side[0].get('inputs') or {}).get('build') for side in (a, b)]
    if ran := tool_identity.live_builds(a[0], b[0], builds):
        warnings.append(ran)
    if one_side := model_scale.differ(a[4].get('replay'), b[4].get('replay')):
        warnings.append(one_side)
    stations_ab = base_pairs(a, b)
    labels = station_labels(a, b, stations_ab)
    rows = []
    for index, (x, y, name) in enumerate(matched, 1):
        worn = wear.measured(a[4].get('replay'), x) and wear.measured(b[4].get('replay'), y)
        values = deltas(metrics(a, x, worn=worn), metrics(b, y, worn=worn))
        if name == 'unknown':
            reasons.append('Role unknown or inconsistent across devices.')
        if any((values['pose_minutes'][side] or 0) * 60 < MIN_POSE_S for side in 'ab'):
            reasons.append(f'Missing or less than {MIN_POSE_S} seconds of pose exposure on a matched device.')
        if values['losses']['delta'] is None:
            reasons.append('Missing replay tracking evidence.')
        bases = []
        for label, (s, t) in zip(labels, stations_ab):
            changes = deltas(base_metrics(a, x, s), base_metrics(b, y, t))
            bases.append(dict(base=label, side='both' if s and t else 'A' if s else 'B', metrics=changes))
        row = dict(device=f'pair-{index}', role=name, metrics=values, bases=bases, worn_time=worn)
        if a[2].get('worn_only') or b[2].get('worn_only'):
            row['worn_light'] = True
        if worn:
            row['left_out'] = {key: sum(loss['device'] == device and not wear.counts(loss)
                                        for loss in wear.interruptions(side[4]['replay']))
                               for key, side, device in (('a', a, x), ('b', b, y))}
            row['left_out_jumps'] = {key: jumps.left_out(side[4]['replay'], device)['large_jumps']
                                     for key, side, device in (('a', a, x), ('b', b, y))}
        rows.append(row)
    # Only ordinal pair IDs, station labels and allowlisted role names leave this function. Never export
    # source labels, map hashes, paths, recording titles, timestamps, or private prose.
    totals = {}
    for row in rows:
        if row['role'] != 'unknown' and row['metrics']['pose_minutes']['delta'] is not None:
            total = totals.setdefault(row['role'], dict(a=0, b=0, delta=0))
            for key in total:
                total[key] = round(total[key] + row['metrics']['pose_minutes'][key], 6)
    result = dict(warnings=warnings, room=room, room_notes=room_notes, role_minutes=totals, pairs=rows)
    result['summary'] = dict(_summary(a, b, matched, result, duplicate),
                             worn=covers(rows) if any(row['worn_time'] or row.get('worn_light') for row in rows) else '')
    # Shown beside the caveats too: a moved station changes the room map, and this is the part that still holds then.
    if not duplicate and _overlap(a[0], b[0]) is False and (light := reach.compare(a, b)):
        result['summary']['two_stations'] = light
    result['reasons'] = list(dict.fromkeys(reasons)) or result['summary']['caveats']
    result['verdict'] = 'inconclusive' if result['reasons'] else 'descriptive'
    return anonymize.apply(None, {label: label for label in labels}, data=result)


def covers(pairs):
    """Which part of the recordings the rows of these pairs cover."""
    worn = [pair for pair in pairs if pair.get('worn_time')]
    light = ('Station checks leave out time when a device was not worn.'
             if any(pair.get('worn_light') for pair in pairs) else '')
    if not worn:
        return light or 'Each row covers the full session.'
    names = dict.fromkeys(pair['role'] if pair['role'] != 'unknown' else pair['device'] for pair in worn)
    jumped = any(verdicts._dict(verdicts._dict(pair.get('metrics')).get('large_jumps')).get(side) is not None
                 for pair in worn for side in 'ab')
    text = ('I' if len(worn) == len(pairs) else f'For {", ".join(names)}, i') + (
        f'nterruptions{", jumps" if jumped else ""} and tracked minutes count only while the tracker was worn.')
    for key, one in (('left_out', 'interruption'), ('left_out_jumps', 'large jump')):
        a, b = (sum(verdicts._dict(pair.get(key)).get(side) or 0 for pair in worn) for side in 'ab')
        if a or b:
            text += f' This leaves out {a} {one}{"" if a == 1 else "s"} in A and {b} in B.'
    return text + ' ' + (light or 'Everything else covers the full session.')


def _overlap(a, b):
    """None means a clip was identified but its origin cannot rule out shared footage."""
    def digest(value):
        return isinstance(value, str) and re.fullmatch('[0-9a-f]{64}', value)

    ranges, origins = [], []
    has_clip = False
    for body in (a, b):
        meta = body.get('inputs') or {}
        recording = verdicts._dict(meta.get('recording'))
        own = recording.get('sha256'), recording.get('content_sha256'), catalog.input_hash(body, 'archive')
        spans = {key: (0, math.inf) for key in own if digest(key)}
        # Older reports retained only the fixed member name written by trim.
        origin = recording
        if 'clip' in meta or str(recording.get('file')).lower() in replay.CLIP_NAMES:
            has_clip = True
            origin = verdicts._dict(meta.get('clip'))
            sources = [origin]
            if 'parent' in origin:
                sources.append(verdicts._dict(origin['parent']))
            for source in sources:
                start, end = source.get('start_s'), source.get('end_s')
                if not (digest(source.get('sha256')) and verdicts._valid(start)
                        and verdicts._valid(end) and start < end):
                    return None
                for key in ('sha256', 'archive_sha256', 'content_sha256'):
                    if digest(source.get(key)):
                        spans[source[key]] = start, end
        ranges.append(spans)
        origins.append(origin.get('content_sha256'))
    if not has_clip:
        return False
    left, right = ranges
    common = left.keys() & right.keys()
    if common:
        return any(left[k][0] < right[k][1] and right[k][0] < left[k][1] for k in common)
    # Different archive or member hashes alone cannot distinguish a repacked copy.
    if all(map(digest, origins)):
        return False
    return None


ANONYMOUS = 'Anonymous labels cannot verify the same trackers. Compare the private originals.'
OTHER_TRACKERS = 'The trackers differ. Use the same trackers and select the same device both times.'
PLACEMENTS = 'Tracker placements differ or are unclear. Check every tracker, including left and right.'
TRACKER_CAVEATS = {ANONYMOUS, OTHER_TRACKERS, PLACEMENTS}


def _caveats(a, b, matched, result, duplicate):
    """Use fixed copy and validated measurements only. Never pass through report headlines."""
    reasons = []
    duration = [side[1].get('duration_s') for side in (a, b)]
    if not all(verdicts._valid(t) and t >= MIN_POSE_S for t in duration):
        reasons.append(TOO_SHORT)
    elif max(duration) > MAX_LENGTH_RATIO * min(duration):
        lengths = ' and '.join(report.recording_time(t) for t in duration)
        reasons.append(f'The recordings have different lengths ({lengths}). Repeat for about the same time.')
    room = result['room']
    fallback = any((side[0].get('inputs') or {}).get('current_room') for side in (a, b))
    if room['status'] == 'differs':
        reasons.append('The room map changed. Use the same station setup and matching maps.')
    elif room['status'] == 'unknown' or not room['uses_ids'] or fallback:
        reasons.append('We cannot verify the room map. Use the original map from each recording.')
    if tools := tool_identity.differ(a[0], b[0]):
        reasons.append(tools)
    overlap = _overlap(a[0], b[0])
    if overlap:
        reasons.append('These reports overlap. A clip repeats part of the same recording. Choose a separate repeat.')
    elif overlap is None:
        reasons.append('We cannot verify which recording this clip came from. Compare the original recordings.')
    elif duplicate:
        reasons.append('These look like two copies of one recording. Choose a separate repeat.')
    if any(side[0].get('anonymized') for side in (a, b)):
        reasons.append(ANONYMOUS)
    elif a[0]['devices'].keys() != b[0]['devices'].keys() or any(x != y for x, y, _ in matched):
        reasons.append(OTHER_TRACKERS)
    elif not matching_placements(a, b, {x for x, _, _ in matched}):
        reasons.append(PLACEMENTS)
    for (x, y, _), row in zip(matched, result['pairs']):
        exposure = [pose_seconds(a, x), pose_seconds(b, y)]
        if (any(t is None or t < MIN_POSE_S for t in exposure)
                or any((row['metrics']['pose_minutes'][side] or 0) * 60 < MIN_POSE_S for side in 'ab')):
            reasons.append(LITTLE_TRACKING)
            break
        if (max(exposure) > MAX_LENGTH_RATIO * min(exposure)
                or any(verdicts._valid(d) and t > round(d, 1) for t, d in zip(exposure, duration))):
            reasons.append('Tracking time differs too much or exceeds the recording. Repeat with steady tracking.')
            break
    if any(verdicts.stayed_away(side[4].get('replay'), length) for side, length in zip((a, b), duration)):
        reasons.append('A device disconnected. Keep all trackers connected throughout both recordings.')
    if (any(row['metrics']['losses']['delta'] is None for row in result['pairs'])
            or any(verdicts.tracking(side[4].get('replay')).rating == verdicts.UNKNOWN for side in (a, b))):
        reasons.append('Tracking evidence is incomplete. Start with steady tracking and record through recovery.')
    return reasons


def _summary(a, b, matched, result, duplicate):
    reasons = _caveats(a, b, matched, result, duplicate)
    if reasons:
        return dict(caveats=reasons, checks=[])

    checks = []

    def add(label, before, after, unit='', *, ratings=False):
        if ratings:
            order = [verdicts.GOOD, verdicts.CHECK, verdicts.PROBLEM]
            valid = before in order and after in order
            if valid:
                delta = order.index(after) - order.index(before)
                values = f'{before} -> {after}'
        else:
            valid = all(verdicts._valid(n) and (unit != '%' or n <= 100) for n in (before, after))
            if valid:
                left, right = (f'{n:.3g}' for n in (before, after))
                delta = float(right) - float(left)
                values = f'{left}{unit} -> {right}{unit}'
        if valid:
            change = 'better' if delta < 0 else 'worse' if delta > 0 else 'same'
            line = f'{label}: {values}, {change}'
        else:
            change = 'not comparable'
            reason = 'recovery time unknown' if unit == ' s' else 'missing readings'
            line = f'{label}: not comparable ({reason})'
        checks.append(dict(change=change, headline=line))

    for pair, (x, y, name) in zip(result['pairs'], matched):
        subject = name.capitalize()
        values = pair['metrics']
        fields = [('losses_per_pose_minute', 'interruptions per tracked minute', ''),
                  ('loss_seconds_per_pose_minute', 'time without tracking per tracked minute', ' s'),
                  ('missing_pct', 'missing motion samples', '%')]
        for key, label, unit in fields:
            item = values[key]
            add(f'{subject} {label}', item['a'], item['b'], unit)
        add(f'{subject} failed radio exchanges', *receiver_rates(a, x, b, y), '%')
        checks += jump_verdict.change(subject, values['large_jumps'], values['pose_minutes'])
    add('Wireless', *(verdicts._named_wireless(s[1], s[0], s[4].get('replay')).rating for s in (a, b)), ratings=True)
    add('Room coverage', coverage_rating(a), coverage_rating(b), ratings=True)
    add('Tracker placements', *(verdicts.trackers(s[0]).rating for s in (a, b)), ratings=True)
    return dict(caveats=[], checks=checks)


def about_light(summary):
    """Whether light per body part can be compared although the rest cannot, in one sentence. Nothing when the trackers
    themselves are in doubt."""
    caveats, light = summary['caveats'], summary['two_stations']
    if not caveats or not TRACKER_CAVEATS.isdisjoint(caveats):
        return ''
    if not any(map(tool_identity.about_tools, caveats)):
        return reach.STILL
    # The replay tool only says which channel each base station has. Walkthrough reads the light from the recording.
    return reach.STILL_TOOLS if light['before_stations'] == light['after_stations'] else reach.OTHER_STATIONS


REPEAT = 'Repeat the same routine with just one change. Two recordings alone cannot tell you the cause.'


def render(data):
    def value(n):
        return 'unknown' if n is None else f'{n:g}'

    def rows(metrics):
        labels = {'pose_minutes': 'Tracked minutes', 'losses': 'Tracking interruptions', 'loss_seconds': 'Tracking interrupted (seconds)',
                  'losses_per_pose_minute': 'Interruptions per tracked minute',
                  'loss_seconds_per_pose_minute': 'Seconds interrupted per tracked minute',
                  'missing_samples': 'Missing motion samples', 'missing_pct': 'Missing motion samples (%)',
                  'large_jumps': f'Jumps of {jump_verdict.LARGE} in the replay',
                  'largest_jump_cm': 'Largest jump in the replay (cm)', 'freezes': 'Freezes in the replay'}
        return [[labels.get(key, key.replace('_', ' ')), *(value(metric[k]) for k in ('a', 'b', 'delta'))]
                for key, metric in metrics.items()]

    parts = ['<h2>Did my change help?</h2>']
    summary = data['summary']
    if summary['caveats']:
        parts.append('<h3>Not comparable yet</h3>')
        parts.extend(f'<p class="warn">{escape(line)}</p>' for line in summary['caveats'])
    else:
        parts.append('<p>Before (A) and after (B)</p>')
        parts.extend(f"<p><strong>{escape(row['headline'])}</strong></p>" for row in summary['checks'])
        if summary.get('worn'):
            parts.append(f"<p>{escape(summary['worn'])}</p>")
    if light := summary.get('two_stations'):
        parts.append(reach.section(light, about_light(summary)))
    parts.append(f'<p>{REPEAT}</p>')
    parts.append(f"<details><summary>Detailed measurements</summary><h2>{escape(data['verdict'].title())}</h2>")
    parts.extend(f'<p>{escape(line)}</p>' for line in data['room_notes'])
    parts.extend(f'<p class="warn">{escape(line)}</p>' for line in data['warnings'] + data['reasons'])
    parts.append('<p>B minus A, in confirmed pair order. Percent changes are percentage points. '
                 f'{escape(covers(data["pairs"]))} Replay tracking interruptions and rejection runs use the recording clock. '
                 'Unknown means evidence was unavailable or insufficient. A difference alone cannot establish cause.</p>')
    head = ['Metric', 'A', 'B', 'Change']
    if data['role_minutes']:
        parts.append(report.table(['Role (device minutes)', *head[1:]], rows(data['role_minutes'])))
    for pair in data['pairs']:
        parts.append(f"<h2>{escape(pair['device'])} &middot; {escape(pair['role'])}</h2>")
        parts.append(report.table(head, rows(pair['metrics'])))
        parts.append(report.table(['Base station', 'In', *head],
                                  [[base['base'], base['side'], *row] for base in pair['bases']
                                   for row in rows(base['metrics'])]))
    parts.append('</details>')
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
            # A cut-off recording is said once, by analyze, which names the side.
            cli.run_all(source, folder, lhtool=tool, no_cache=fresh, replay_priority=replay_priority)
    data = inventory.report_set(folder)
    if linked:
        # The linked report supplies the solved map and measured channels. Only
        # the recording needs to be identified here, even for a repacked ZIP.
        with TemporaryFolder(prefix='walkthrough-compare-') as scratch:
            try:
                inputs = replay.intake(source, scratch=Path(scratch))
            except replay.MissingRoom:
                inputs = None
            recording = inputs.recording if inputs else source
            digest = extract.sha256(recording)
            catalog.check_recording(data[0], digest)
            meta = data[0]['inputs']
            if 'content_sha256' not in meta['recording']:
                meta['recording']['content_sha256'] = extract.recording_content(recording, digest)
            if inputs and inputs.archive:
                meta['archive'] = {'sha256': extract.sha256(inputs.archive)}
                if inputs.clip:
                    meta['clip'] = inputs.clip
                if inputs.room_note:
                    meta['current_room'] = True
    return data


def run(args):
    out = catalog.physical_path(args.out)
    saved.check_output(out)
    catalog.check_report_folder(out)
    # Both replays can take minutes. Find a folder that write() would refuse before them, not after.
    # Existing first: the files of an earlier comparison in it would read as a location conflict.
    if os.path.lexists(out):
        raise FileExistsError('Output already exists. Choose a new folder with --out.')
    catalog.check_location(out, forbid_catalog=True)
    if args.catalog:
        catalog.check_library(args.catalog)
    with ExitStack() as stack:
        a, b = [load_session(path, linked, args.lhtool, stack, args.anonymize, args.no_cache, args.replay_priority)
                for path, linked in ((args.a, args.report_a), (args.b, args.report_b))]
        if args.catalog:
            entries = catalog.read(args.catalog)
            for body, *_ in (a, b):
                catalog.apply_roles(body, entries)
        data = analyze(a, b, args.map, args.confirm_role)
        for note in data['room_notes']:
            print(note)
        for warning in data['warnings']:
            print('Warning:', warning, file=sys.stderr)
        if light := data['summary'].get('two_stations'):
            print(light['headline'])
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
    parser.add_argument('--catalog', type=Path, help='apply confirmed placements from this private library')
    parser.add_argument('--lhtool', type=Path)
    replay.add_priority_argument(parser)
    parser.add_argument('--out', type=Path, default=Path('comparison'), help='new folder (default: comparison)')
    parser.add_argument('--no-cache', action='store_true', help='skip saved analyses for temporary reports')
    parser.add_argument('--anonymize', action='store_true',
                        help='hide local diagnostics and skip saved analyses. Output always uses aliases')
