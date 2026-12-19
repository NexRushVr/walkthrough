"""Top-down dwell, weak base-station coverage and tracking interruptions for each body role."""
from html import escape
import json
import math
from pathlib import Path

import numpy as np

from .body_roles import known_poses, placement
from .light_planes import LH2_REQUIRED
from .loss_map import CELL
from .occlusion_map import radio_impaired
from .report import fmt, groups, load, map_svg, recording_time, table, write_report

TITLE = 'Where each body part spent time'
ROLES = ('head', 'hands', 'hips', 'feet', 'other')
ROLE_TITLES = {'head': 'Head', 'hands': 'Hands', 'hips': 'Hips', 'feet': 'Feet', 'other': 'Other devices'}
GROUPS = {'head': 'head', 'hand': 'hands', 'hands': 'hands', 'waist': 'hips', 'hip': 'hips', 'hips': 'hips',
          'foot': 'feet', 'feet': 'feet'}
MIN_BASES = 2  # fewer contributing bases than this counts as weak coverage
POSE_SLACK_S = .03  # a bin's pose may come from up to this long after the bin centre
MIN_RATE_S = 6.  # a rate per occupied device-minute needs at least this much time in the cell or role
# Cell columns: x index, z index, dwell bins, bins with measurable coverage, weak-coverage bins, tracking interruptions.
DWELL, MEASURED, WEAK, STARTS = 2, 3, 4, 5


def role_group(label):
    words = str(label or '').split()
    return GROUPS.get(words[-1].lower(), 'other') if words else 'other'


def _place(loss, offset, info, valid, a, device_role):
    """Return (role, bin, cell) for a loss start, or a reason why it has no place in the room."""
    device, start = loss.get('device'), loss.get('start_s')
    if offset is None or not isinstance(start, (int, float)) or not math.isfinite(offset + start):
        return 'No time on the recording clock.'
    if device not in device_role:
        return 'Device not in the recording.'
    t = offset + start
    step = info['bin_s']
    if t < 0 or math.floor(t / step + 1e-9) >= len(valid):
        return 'Outside the recording.'
    # A bin's pose is the sample nearest its centre, up to POSE_SLACK_S later. Use only bins whose pose
    # certainly precedes the loss start.
    last = math.floor((t - POSE_SLACK_S) / step - .5 + 1e-9)
    i = info['devices'].index(device)
    known = np.flatnonzero(valid[:max(0, last + 1), i])
    if not len(known):
        return 'No known position before the loss.'
    j = int(known[-1])
    cell = np.floor(a['pos'][j, i, [0, 2]] / CELL).astype(int)
    return device_role[device], j, (int(cell[0]), int(cell[1]))


def analyze(info, a, body, driver):
    valid = known_poses(a)
    seen = a['seen']
    step = info['bin_s']
    devices = info['devices']
    contributing = (seen > 0).sum(axis=2) if seen.ndim == 3 else np.zeros(valid.shape, int)
    light = seen.any(axis=(0, 2)) if seen.ndim == 3 and seen.size else np.zeros(len(devices), bool)
    cells = {role: {} for role in ROLES}
    roles = {role: {'devices': {}, 'known_bins': 0, 'body_roles_pose_s': 0.} for role in ROLES}
    device_role = {}
    for i, (device, meta) in enumerate(zip(devices, info['metadata'])):
        row = body['devices'].get(device) or {}
        label = placement(row.get('confirmed_role') or row.get('guess'))
        role = device_role[device] = role_group(label)
        group = roles[role]
        group['devices'][device] = label
        keep = valid[:, i]
        group['known_bins'] += int(keep.sum())
        group['body_roles_pose_s'] = round(group['body_roles_pose_s'] + ((row.get('evidence') or {}).get('pose_s') or 0.), 3)
        if not keep.any():
            continue
        # Coverage is unknown without recorded light or with too few usable motion samples.
        measurable = keep & light[i] & ~radio_impaired(meta, a['received'][:, i], a['missing'][:, i])
        weak = measurable & (contributing[:, i] < MIN_BASES)
        index = np.floor(a['pos'][keep, i][:, [0, 2]] / CELL).astype(int)
        keys, counts = groups(index, np.ones(len(index)), measurable[keep], weak[keep])
        for key, *values in zip(map(tuple, keys.tolist()), *counts):
            total = cells[role].setdefault(key, [0, 0, 0, 0])
            for column, value in enumerate(values):
                total[column] += int(value)
    section = driver.get('replay') or {}
    offset = section.get('recording_offset_s')
    placed, unplaced = [], []
    for loss in section.get('losses') or []:
        where = _place(loss, offset, info, valid, a, device_role)
        if isinstance(where, str):
            unplaced.append({'device': loss.get('device'), 'start_s': loss.get('start_s'), 'reason': where})
            continue
        role, j, key = where
        cells[role][key][3] += 1
        placed.append({'device': loss['device'], 'role': role, 'recording_s': round(offset + loss['start_s'], 3),
                       'last_known_s': round((j + .5) * step, 3), 'cell': list(key)})
    for role in ROLES:
        roles[role]['cells'] = [[*key, *values] for key, values in sorted(cells[role].items())]
    return {'recording': info['recording'], 'cell_m': CELL, 'bin_s': step, 'min_bases': MIN_BASES,
            'min_rate_s': MIN_RATE_S, 'base_count': len(info['stations']),
            'coverage_measured': bool(light.any()),
            'stations': dict(zip(info['stations'], np.asarray(a['base_pos'], float).reshape(-1, 3).tolist())),
            'roles': roles,
            'losses': {'total': len(section.get('losses') or []), 'placed': placed, 'unplaced': unplaced}}


def rate(starts, seconds, minimum):
    return starts / (seconds / 60) if seconds >= minimum and seconds > 0 else None


def usable(data):
    """A partial optional map cannot supply positions, totals or links to a role."""
    if not isinstance(data, dict) or not isinstance(data.get('roles'), dict):
        return False
    losses = data.get('losses')
    if (not isinstance(losses, dict) or not isinstance(losses.get('placed'), list)
            or not isinstance(losses.get('unplaced'), list) or type(losses.get('total')) is not int
            or type(data.get('base_count')) is not int or type(data.get('coverage_measured')) is not bool
            or not all(type(data.get(k)) in (int, float) and 0 < data[k] < 1e15 for k in ('bin_s', 'min_rate_s'))):
        return False
    for name in ROLES:
        row = data['roles'].get(name)
        if (not isinstance(row, dict) or not isinstance(row.get('devices'), dict)
                or type(row.get('known_bins')) is not int or not isinstance(row.get('cells'), list)
                or any(not isinstance(c, list) or len(c) <= STARTS
                       or any(type(n) is not int for n in c) for c in row['cells'])):
            return False
    return True


def totals(data, role):
    row = data['roles'][role]
    step = data['bin_s']
    sums = [sum(cell[column] for cell in row['cells']) for column in (DWELL, MEASURED, WEAK, STARTS)]
    dwell, measured, weak, starts = sums
    return dict(dwell_s=dwell * step, measured_s=measured * step, weak_s=weak * step, starts=starts,
                cells=len(row['cells']), known_s=row['known_bins'] * step,
                matches=dwell == row['known_bins'], rate=rate(starts, dwell * step, data['min_rate_s']))


def reconcile(data):
    """The loss-start check: placed in cells + unplaced = the replay losses in driver_log.json."""
    losses = data['losses']
    in_cells = sum(totals(data, role)['starts'] for role in ROLES)
    unplaced = len(losses['unplaced'])
    return in_cells, unplaced, losses['total'], in_cells == len(losses['placed']) and in_cells + unplaced == losses['total']


def summary(data):
    in_cells, unplaced, total, ok = reconcile(data)
    if not total:
        return 'Body-part map: no replay tracking interruptions to place.'
    text = f'Body-part map: {in_cells} of {total} replay tracking interruptions placed by last known position'
    text += f', {unplaced} unplaced.' if unplaced else '.'
    return text if ok else text + ' The totals do not reconcile.'


def role_rows(data):
    rows = []
    for role in ROLES:
        row, t = data['roles'][role], totals(data, role)
        weak = (f'{fmt(t["weak_s"], 1)} of {fmt(t["measured_s"], 1)}' if t['measured_s'] else 'Not measured')
        rows.append((ROLE_TITLES[role], ', '.join(f'{d} ({label})' for d, label in row['devices'].items()) or 'None',
                     fmt(t['dwell_s'], 1), t['cells'], weak, t['starts'], fmt(t['rate'], 2)))
    return rows


def checks(data):
    lines = []
    for role in ROLES:
        t = totals(data, role)
        verdict = 'Matches.' if t['matches'] else '<strong>Does not match.</strong>'
        lines.append(f'{ROLE_TITLES[role]}: cells sum to {fmt(t["dwell_s"], 1)} s; known-position time '
                     f'{fmt(t["known_s"], 1)} s. {verdict}')
    in_cells, unplaced, total, ok = reconcile(data)
    lines.append(f'Tracking interruptions: {in_cells} placed in cells + {unplaced} unplaced = {in_cells + unplaced}; '
                 f'driver_log.json lists {total} replay tracking interruption{"" if total == 1 else "s"}. '
                 + ('Matches.' if ok else '<strong>Does not match.</strong>'))
    return lines


def _square(key, cell_m, opacity, text):
    x, z = (key[0] + .5) * cell_m, (key[1] + .5) * cell_m
    return x, z, cell_m, opacity, f'({x:.2f}, {z:.2f}) m: {text}'


def maps(data, role, markers):
    cells, cell_m, step = data['roles'][role]['cells'], data['cell_m'], data['bin_s']
    most = max(c[DWELL] for c in cells)
    dwell = [_square(c, cell_m, .15 + .85 * c[DWELL] / most, f'{c[DWELL] * step:.1f} s with a known position')
             for c in cells]
    weak = {'hot': [], 'lit': [], 'visit': []}
    for c in cells:
        if not c[MEASURED]:
            weak['visit'].append(_square(c, cell_m, .35, f'{c[DWELL] * step:.1f} s, coverage not measured'))
            continue
        share = c[WEAK] / c[MEASURED]
        text = f'{c[WEAK] * step:.1f} of {c[MEASURED] * step:.1f} measured s with fewer than {data["min_bases"]} bases'
        weak['hot' if c[WEAK] else 'lit'].append(_square(c, cell_m, .25 + .75 * share if c[WEAK] else .45, text))
    peak = max(c[STARTS] for c in cells) or 1
    starts = {'loss': [], 'visit': []}
    for c in cells:
        seconds = c[DWELL] * step
        per = rate(c[STARTS], seconds, data['min_rate_s'])
        text = (f'{c[STARTS]} tracking interruption{"s" if c[STARTS] != 1 else ""} in {seconds:.1f} s'
                + (f' ({per:.2f} per occupied device-minute)' if per is not None else ''))
        if c[STARTS]:
            starts['loss'].append(_square(c, cell_m, .35 + .65 * c[STARTS] / peak, text))
        else:
            starts['visit'].append(_square(c, cell_m, .2, text))
    axes = ['Room x (m)', 'Room z (m)']
    return ('<div class="maps"><div><h3>Dwell</h3>' + map_svg([('visit', dwell)], markers, axes)
            + '</div><div><h3>Fewer than two bases</h3>'
            + map_svg([(style, pts) for style, pts in weak.items()], markers, axes)
            + '<p><span class="key" style="background:var(--hot)"></span> Weak share '
            '<span class="key" style="background:var(--lit)"></span> Never weak '
            '<span class="key" style="background:var(--visited)"></span> Not measured</p>'
            '</div><div><h3>Tracking interruptions</h3>'
            + map_svg([(style, pts) for style, pts in starts.items()], markers, axes)
            + '<p><span class="key" style="background:var(--blue)"></span> Tracking interruptions '
            '<span class="key" style="background:var(--visited)"></span> Visited, none</p></div></div>')


def role_section(data, role, markers):
    row, t = data['roles'][role], totals(data, role)
    title = ROLE_TITLES[role]
    head = f'<section id="role-{role}"><h2>{title}</h2>'
    if not row['devices']:
        return head + '<p>No device was assigned this role. Every cell is unknown.</p></section>'
    names = ', '.join(f'{escape(d)} ({escape(label)})' for d, label in row['devices'].items())
    if not row['cells']:
        return head + f'<p>{names}. No known positions, so every cell is unknown.</p></section>'
    step = data['bin_s']
    weak = (f'Fewer than {data["min_bases"]} bases for {fmt(t["weak_s"], 1)} of {fmt(t["measured_s"], 1)} s '
            'with measurable coverage.' if t['measured_s'] else 'Coverage was not measured for this role.')
    per = f' {fmt(t["rate"], 2)} per occupied device-minute.' if t['rate'] is not None else ''
    ranked = sorted(row['cells'], key=lambda c: (-c[STARTS], -(c[WEAK] / c[MEASURED] if c[MEASURED] else -1), -c[DWELL]))
    top = [(fmt((c[0] + .5) * data['cell_m']), fmt((c[1] + .5) * data['cell_m']), fmt(c[DWELL] * step, 1),
            fmt(c[WEAK] * step, 1) if c[MEASURED] else 'Not measured', fmt(c[MEASURED] * step, 1), c[STARTS],
            fmt(rate(c[STARTS], c[DWELL] * step, data['min_rate_s']), 2)) for c in ranked[:12]]
    return (head + f'<p>{names}.</p><p>{fmt(t["dwell_s"], 1)} s with a known position across {t["cells"]} cells. '
            f'{weak} {t["starts"]} tracking interruption{"s" if t["starts"] != 1 else ""} placed.{per}</p>'
            + maps(data, role, markers)
            + '<details><summary>Cells with the most tracking interruptions and weak coverage</summary>'
            + table(['x m', 'z m', 'Time spent here (seconds)', 'Weak s', 'Measured s', 'Tracking interruptions', 'Interruptions per tracked minute'],
                    top, f'cells-{role}') + '</details></section>')


def render(data, *, short_stations=True):
    markers = [(p[0], p[2], s[-4:] if short_stations else s) for s, p in data['stations'].items()]
    notes = []
    if not data['coverage_measured']:
        notes.append(f'<p>Coverage was not measured: no recorded light. {LH2_REQUIRED}</p>')
    elif data['base_count'] == 1:
        notes.append('<p><strong>One base station in this session.</strong> Every measured second has fewer '
                     'than two bases, so every visited cell shows weak coverage.</p>')
    losses = data['losses']
    if not losses['total']:
        notes.append('<p>No replay tracking interruptions to place on the map.</p>')
    unplaced = [(row['device'] or '-', recording_time(row['start_s'], 3), row['reason'].replace('before the loss', 'before the tracking interruption'))
                for row in losses['unplaced']]
    placed = [(row['device'], ROLE_TITLES.get(row['role'], row['role']), recording_time(row['recording_s'], 3),
               recording_time(row['last_known_s'], 2), fmt(row['recording_s'] - row['last_known_s'], 1),
               f'{(row["cell"][0] + .5) * data["cell_m"]:.2f}, '
               f'{(row["cell"][1] + .5) * data["cell_m"]:.2f}') for row in losses['placed']]
    step = data['bin_s']
    return ('<section><h2>Body parts in the room</h2>' + ''.join(notes)
            + f'<p>Each square is a {data["cell_m"]:g} m floor cell in the room frame of Wireless details, seen from '
            f'above. Dwell counts {step:g} s bins with a known position, the fresh poses that Body roles uses. '
            f'Weak coverage counts those bins with fewer than {data["min_bases"]} base stations contributing a seen '
            'sweep, that is two or more sensors lit as on Base-station coverage. A device with no recorded light, '
            'or a bin with too few usable motion samples, has no coverage measurement. Tracking interruptions from the '
            'replay are placed at the device’s last known position before each interruption. The placed '
            'list shows how old that position was, to the nearest 0.1 s. Times for a role add up over all of its '
            'devices, so two hand trackers can show twice the session length, and rates are per occupied '
            'device-minute. Rates need at least '
            f'{data["min_rate_s"]:g} s in a cell. Blank cells were never visited: they are unknown, not zero. '
            'Roles are guesses unless confirmed. Check them on Body roles.</p>'
            + table(['Role', 'Devices', 'Time spent here (seconds)', 'Cells', 'Time with limited coverage', 'Tracking interruptions', 'Interruptions per tracked minute'],
                    role_rows(data))
            + '<h3>Totals check</h3><ul>' + ''.join(f'<li>{line}</li>' for line in checks(data)) + '</ul>'
            + ('<h3>Unplaced tracking interruptions</h3>' + table(['Device', 'Replay time', 'Reason'], unplaced, 'unplaced')
               if unplaced else '')
            + ('<details><summary>Placed tracking interruptions</summary>'
               + table(['Device', 'Role', 'Recording time', 'Last known position (bin centre)', 'Position age (s)',
                        'Cell centre x, z (m)'], placed, 'placed')
               + '</details>' if placed else '')
            + '</section>' + ''.join(role_section(data, role, markers) for role in ROLES))


def run(cache, out):
    out = Path(out)
    info, arrays = load(cache, 'pos', 'quat', 'kind', 'base_pos', 'seen', 'received', 'missing')
    body = json.loads((out / 'body_roles.json').read_bytes())
    driver = json.loads((out / 'driver_log.json').read_bytes())
    data = analyze(info, arrays, body, driver)
    return write_report(out, 'role_map', TITLE, data, render(data))
