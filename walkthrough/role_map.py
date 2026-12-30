"""Top-down dwell, weak base-station coverage and tracking interruptions for each body role."""
from html import escape
import json
import math
from pathlib import Path

import numpy as np

from . import wear
from .body_roles import known_poses, placement
from .light_planes import LH2_REQUIRED
from .loss_map import CELL
from .occlusion_map import radio_impaired
from .report import fmt, groups, load, map_svg, recording_time, room_stations, station_marker, station_names, table, write_report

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


def _place(loss, offset, info, valid, worn, a, device_role):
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
    if not worn[j, i]:
        return 'Its last known position is from time when it was not worn.'
    cell = np.floor(a['pos'][j, i, [0, 2]] / CELL).astype(int)
    return device_role[device], j, (int(cell[0]), int(cell[1]))


def analyze(info, a, body, driver):
    valid = known_poses(a)
    section = driver.get('replay') or {}
    # A tracker on the floor shows no body part. Neither its time nor its interruptions belong on the map.
    worn, times = valid.copy(), np.arange(len(valid)) * info['bin_s']
    for i, device in enumerate(info['devices']):
        worn[:, i] &= wear.worn_at(section, device, times)
    seen = a['seen']
    step = info['bin_s']
    devices = info['devices']
    contributing = (seen > 0).sum(axis=2) if seen.ndim == 3 else np.zeros(valid.shape, int)
    light = ((contributing > 0) & worn).any(axis=0)
    cells = {role: {} for role in ROLES}
    roles = {role: {'devices': {}, 'known_bins': 0, 'body_roles_pose_s': 0.} for role in ROLES}
    device_role = {}
    # Keep individual measurements as well as role totals. The standard devices
    # mapping is already relabeled on export, including for unconfirmed roles.
    by_device = {device: {} for device in devices}
    for i, (device, meta) in enumerate(zip(devices, info['metadata'])):
        row = body['devices'].get(device) or {}
        label = placement(row.get('confirmed_role') or row.get('guess'))
        role = device_role[device] = role_group(label)
        group = roles[role]
        group['devices'][device] = label
        keep = worn[:, i]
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
            by_device[device][key] = [*map(int, values), 0]
            total = cells[role].setdefault(key, [0, 0, 0, 0])
            for column, value in enumerate(values):
                total[column] += int(value)
    offset = section.get('recording_offset_s')
    placed, unplaced = [], []
    losses = wear.counted(section)
    for loss in losses:
        where = _place(loss, offset, info, valid, worn, a, device_role)
        if isinstance(where, str):
            unplaced.append({'device': loss.get('device'), 'start_s': loss.get('start_s'), 'reason': where})
            continue
        role, j, key = where
        cells[role][key][3] += 1
        by_device[loss['device']][key][3] += 1
        placed.append({'device': loss['device'], 'role': role, 'recording_s': round(offset + loss['start_s'], 3),
                       'last_known_s': round((j + .5) * step, 3), 'cell': list(key)})
    for role in ROLES:
        roles[role]['cells'] = [[*key, *values] for key, values in sorted(cells[role].items())]
    gone, seconds = len(wear.interruptions(section)) - len(losses), float((valid & ~worn).sum() * step)
    here = room_stations(info)
    positions = np.asarray(a['base_pos'], float).reshape(-1, 3).tolist()
    return {**({'not_worn': {'losses': gone, 'seconds': round(seconds, 1)}} if gone or seconds else {}),
            'recording': info['recording'], 'cell_m': CELL, 'bin_s': step, 'min_bases': MIN_BASES,
            'min_rate_s': MIN_RATE_S, 'base_count': len(here),
            'coverage_measured': bool(light.any()),
            'stations': {s: p for s, p in zip(info['stations'], positions) if s in here},
            'roles': roles,
            'devices': {d: [[*k, *v] for k, v in sorted(grid.items())] for d, grid in by_device.items()},
            'losses': {'total': len(losses), 'placed': placed, 'unplaced': unplaced}}


def rate(starts, seconds, minimum):
    return starts / (seconds / 60) if seconds >= minimum and seconds > 0 else None


def _cell_starts(cells):
    """Index validated cells once, including empty grids for devices without poses."""
    if not isinstance(cells, list):
        return None
    starts = {}
    for cell in cells:
        if (not isinstance(cell, list) or len(cell) != STARTS + 1
                or any(type(n) is not int or abs(n) >= 1e15 for n in cell)):
            return None
        x, z, dwell, measured, weak, count = cell
        if (x, z) in starts or not 0 <= weak <= measured <= dwell or dwell == 0 or count < 0:
            return None
        starts[x, z] = count
    return starts


def usable(data):
    """A partial optional map cannot supply positions, totals or links to a role."""
    from .verdicts import _number, _valid

    if (not isinstance(data, dict) or not isinstance(data.get('roles'), dict)
            or set(data['roles']) != set(ROLES)):
        return False
    losses = data.get('losses')
    if (not isinstance(losses, dict) or not isinstance(losses.get('placed'), list)
            or not isinstance(losses.get('unplaced'), list) or type(losses.get('total')) is not int
            or type(data.get('base_count')) is not int or type(data.get('coverage_measured')) is not bool
            or not all(_number(data.get(k)) and data[k] > 0 for k in ('bin_s', 'min_rate_s', 'cell_m'))
            or type(data.get('min_bases')) is not int or not isinstance(data.get('stations'), dict)
            or any(not isinstance(p, list) or len(p) != 3 or not all(map(_number, p))
                   for p in data['stations'].values())):
        return False
    roles, devices = {}, {}
    for name in ROLES:
        row = data['roles'].get(name)
        if (not isinstance(row, dict) or not isinstance(row.get('devices'), dict)
                or type(row.get('known_bins')) is not int or not _valid(row['known_bins'])):
            return False
        roles[name] = _cell_starts(row.get('cells'))
        if roles[name] is None:
            return False
        for device, label in row['devices'].items():
            if not isinstance(device, str) or not isinstance(label, str) or device in devices:
                return False
            devices[device] = name
    # Older reports have role grids only. A present but broken device grid is not a legacy report.
    grids = {}
    if 'devices' in data:
        if not isinstance(data['devices'], dict) or data['devices'].keys() != devices.keys():
            return False
        for device, cells in data['devices'].items():
            grid = _cell_starts(cells)
            if grid is None or not grid.keys() <= roles[devices[device]].keys():
                return False
            grids[device] = grid
    for event in losses['placed']:
        if not isinstance(event, dict):
            return False
        device, role, cell = event.get('device'), event.get('role'), event.get('cell')
        t, last = event.get('recording_s'), event.get('last_known_s')
        if (not isinstance(device, str) or device not in devices or devices[device] != role
                or not _valid(t) or not _valid(last) or last > t
                or not isinstance(cell, list) or len(cell) != 2 or any(type(x) is not int for x in cell)):
            return False
        key = tuple(cell)
        if not roles[role].get(key) or (grids and not grids[device].get(key)):
            return False
        roles[role][key] -= 1
        if grids:
            grids[device][key] -= 1
    for event in losses['unplaced']:
        if (not isinstance(event, dict) or not isinstance(event.get('reason'), str)
                or 'device' not in event or 'start_s' not in event
                or (event['start_s'] is not None and not _number(event['start_s']))):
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
    """The loss-start check: placed in cells + unplaced = the replay losses that count in driver_log.json."""
    losses = data['losses']
    in_cells = sum(totals(data, role)['starts'] for role in ROLES)
    unplaced = len(losses['unplaced'])
    return in_cells, unplaced, losses['total'], in_cells == len(losses['placed']) and in_cells + unplaced == losses['total']


def _gone(data):
    """How many interruptions are not on the map, as the tracker was not worn. None when no time is missing."""
    row = data.get('not_worn')
    count = row.get('losses') if isinstance(row, dict) else None
    return count if type(count) is int and count >= 0 else None


def left_out(data):
    """What this map leaves out, in one line. Empty when it leaves nothing out."""
    gone = _gone(data)
    if gone is None:
        return ''
    more = f' This leaves out {gone} interruption{"" if gone == 1 else "s"}.' if gone else ''
    return 'Time when a tracker was not worn is not on this map.' + more


def summary(data):
    in_cells, unplaced, total, ok = reconcile(data)
    if not total and _gone(data):
        return 'Body-part map: no tracking interruptions while the trackers were worn.'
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
                 f'driver_log.json counts {total} replay tracking interruption{"" if total == 1 else "s"}. '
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
    axes = ['Across the room (m)', 'Along the room (m)']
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


def age_ms(event):
    return round((event['recording_s'] - event['last_known_s']) * 1000)


def older_than_interval(event, step):
    return age_ms(event) > round(step * 1000)


def position_age(event):
    from .verdicts import seconds

    return seconds(age_ms(event) / 1000) + ' earlier'


def positions(data):
    """An incomplete optional event must never produce a plausible map pin."""
    if usable(data):
        yield from enumerate(data['losses']['placed'])


def spot_id(data, device, moment):
    return find_spot(positions(data), device, moment)


def find_spot(placed, device, moment):
    if moment is not None:
        for i, event in placed:
            if event['device'] == device and abs(event['recording_s'] - moment) <= .00051:
                return f'spot-{i}'


SELECTOR = """
<style>
#by-tracker select{max-width:100%;font:inherit;padding:5px}
#by-tracker .pin{display:none}
#by-tracker[data-mode="spots"] .pin.selected{display:inline}
#by-tracker[data-mode="light"] .movement,
#by-tracker:not([data-mode="light"]) .coverage{display:none}
#by-tracker:not([data-mode="spots"]) .events{display:none}
#by-tracker .weak{fill:var(--block);stroke:var(--block);stroke-dasharray:3 2}
</style>
<script>
{
  const section = document.getElementById('by-tracker');
  const tracker = document.getElementById('tracker-choice');
  const mode = document.getElementById('map-mode');
  const maps = [...section.querySelectorAll('article')];
  function update() {
    section.dataset.mode = mode.value;
    maps.forEach((map, i) => {
      map.hidden = i !== tracker.selectedIndex;
      const choice = map.querySelector('select');
      map.querySelectorAll('.pin').forEach(pin => {
        pin.classList.toggle('selected', choice && choice.value === pin.id);
      });
    });
  }
  function followLink() {
    const pin = document.getElementById(location.hash.slice(1));
    const missing = location.hash.startsWith('#spot-') && !pin;
    document.getElementById('missing-spot').hidden = !missing;
    if (missing) {
      maps.forEach(map => {
        const choice = map.querySelector('select');
        if (choice) choice.selectedIndex = -1;
      });
    }
    if (pin && pin.classList.contains('pin')) {
      const map = pin.closest('article');
      tracker.selectedIndex = maps.indexOf(map);
      map.querySelector('select').value = pin.id;
      mode.value = 'spots';
    }
    update();
  }
  section.addEventListener('change', update);
  addEventListener('hashchange', followLink);
  followLink();
}
</script>
"""


def spot_maps(data, markers):
    """Each device needs just one floor grid, even for hundreds of interruptions."""
    if not usable(data):
        return '<p>Tracker positions unavailable.</p>'
    groups = {}
    for i, event in enumerate(data['losses']['placed']):
        groups.setdefault(event['device'], []).append((i, event))
    devices = data.get('devices', {})
    if not groups and (not devices or not any(len(group['devices']) > 1 for group in data['roles'].values())):
        # The role maps already have a single tracker each.
        return ''
    names = list(dict.fromkeys([*groups, *devices]))
    options = ''.join(f'<option>{escape(name)}</option>' for name in names)
    parts = ['<section id="by-tracker"><h2>Where was my tracker?</h2>'
             f'<label>Tracker <select id="tracker-choice">{options}</select></label> '
             '<label>View <select id="map-mode">'
             + ('<option value="spots">Last known position</option>' if groups else '')
             + '<option value="movement">Time spent here</option><option value="light">Limited coverage</option>'
             '</select></label><p id="missing-spot" hidden>The requested interruption is unavailable.</p>'
             '<p>Blank areas have no usable recorded positions. Darker blue means more time here.</p>'
             '<p class="coverage">Purple shows limited coverage. Green means two or more stations. '
             'Gray means coverage was not measured.</p>']
    for device in names:
        losses = groups.get(device, [])
        cells = devices.get(device)
        parts.append('<article>')
        if cells is None:
            cells = data['roles'][losses[0][1]['role']]['cells']
            parts.append('<p>Movement includes other devices in the same body group.</p>')
        if not cells:
            parts.append('<p>No usable positions for this tracker.</p></article>')
            continue
        size, step = data['cell_m'], data['bin_s']
        peak = max(1, max(c[DWELL] for c in cells))
        layers = {'movement loss': [], 'coverage visit': [], 'coverage lit': [], 'coverage weak': []}
        for c in cells:
            layers['movement loss'].append(_square(c, size, .2 + .8*c[DWELL]/peak, f'{c[DWELL]*step:.1f} s here'))
            if not c[MEASURED]:
                layers['coverage visit'].append(_square(c, size, .5, 'Coverage not measured'))
            else:
                layer = 'coverage weak' if c[WEAK] else 'coverage lit'
                share = c[WEAK] / c[MEASURED]
                text = f'{c[WEAK]*step:.1f} of {c[MEASURED]*step:.1f} s with limited coverage'
                layers[layer].append(_square(c, size, .5 + .5*share, text))
        pins = []
        if losses:
            parts.append('<p class="events"><label>Interruption <select>')
            for i, event in losses:
                x, z = [(v + .5) * size for v in event['cell']]
                old = older_than_interval(event, step)
                age = position_age(event)
                parts.append(f'<option value="spot-{i}">{recording_time(event["recording_s"], 2)} · {age}</option>')
                pins.append((i, x, z, age, old))
            parts.append('</select></label> A hollow circle means the position is older than one measurement '
                         'interval. The interruption may have happened elsewhere.</p>')
        else:
            parts.append('<p class="events">No interruption has a known position for this tracker.</p>')
        parts.append(map_svg(layers.items(), markers, ['Across the room (m)', 'Along the room (m)'], spots=pins))
        parts.append('</article>')
    return ''.join(parts) + '</section>' + SELECTOR


def render(data, *, short_stations=True, names=None):
    if not usable(data):
        return '<p>Tracker map unavailable. The saved positions or interruption records are incomplete.</p>'
    markers = [(p[0], p[2], station_marker(s, names, short_stations)) for s, p in data['stations'].items()]
    notes = []
    if not data['coverage_measured']:
        notes.append(f'<p>Coverage was not measured: no recorded light. {LH2_REQUIRED}</p>')
    elif data['base_count'] == 1:
        notes.append('<p><strong>One base station in this session.</strong> Every measured second has fewer '
                     'than two bases, so every visited cell shows weak coverage.</p>')
    losses = data['losses']
    if not losses['total']:
        notes.append('<p>No tracking interruptions while the trackers were worn.</p>' if _gone(data) else
                     '<p>No replay tracking interruptions to place on the map.</p>')
    if off := left_out(data):
        notes.append(f'<p>{off} <a href="driver_log.html#worn">Show what was left out</a></p>')
    unplaced = [(row['device'] or '-', recording_time(row['start_s'], 3), row['reason'].replace('before the loss', 'before the tracking interruption'))
                for row in losses['unplaced']]
    placed = [(row['device'], ROLE_TITLES.get(row['role'], row['role']), recording_time(row['recording_s'], 3),
               recording_time(row['last_known_s'], 2), fmt(row['recording_s'] - row['last_known_s'], 1),
               f'{(row["cell"][0] + .5) * data["cell_m"]:.2f}, '
               f'{(row["cell"][1] + .5) * data["cell_m"]:.2f}') for row in losses['placed']]
    step = data['bin_s']
    audit = checks(data)
    if any('Does not match' in line for line in audit):
        notes.append('<p><strong>Totals disagree. Check the measurements before using these positions.</strong></p>')
    if unplaced:
        notes.append(f'<p>{len(unplaced)} interruptions have no reliable map position.</p>')
    selector = spot_maps(data, markers)
    grouped = ''.join(role_section(data, role, markers) for role in ROLES)
    if selector:
        grouped = '<details><summary>Details · Maps by body group</summary>' + grouped + '</details>'
    return (''.join(notes) + selector
            + '<details><summary>Expert · Body parts in the room and totals check</summary>'
            + f'<p>Each square is a {data["cell_m"]:g} m floor cell in the room frame of Wireless details, seen from '
            f'above. Dwell counts {step:g} s bins with a known position, the fresh poses that Body roles uses'
            f'{", without the time when a tracker was not worn" if off else ""}. '
            f'Weak coverage counts those bins with fewer than {data["min_bases"]} base stations contributing a seen '
            'sweep, that is two or more sensors lit as on Base-station coverage. A device with no recorded light, '
            'or a bin with too few usable motion samples, has no coverage measurement. Tracking interruptions from the '
            'replay are placed at the device’s last known position before each interruption. The placed '
            'list shows how old that position was, to the nearest 0.1 s. Times for a role add up over all of its '
            'devices, so two hand trackers can show twice the session length, and rates are per occupied '
            'device-minute. Rates need at least '
            f'{data["min_rate_s"]:g} s in a cell. Blank cells have no usable recorded positions. '
            'Roles are guesses unless confirmed. Check them on Body roles.</p>'
            + table(['Role', 'Devices', 'Time spent here (seconds)', 'Cells', 'Time with limited coverage', 'Tracking interruptions', 'Interruptions per tracked minute'],
                    role_rows(data))
            + '<h3>Totals check</h3><ul>' + ''.join(f'<li>{line}</li>' for line in audit) + '</ul>'
            + ('<h3>Unplaced tracking interruptions</h3>' + table(['Device', 'Replay time', 'Reason'], unplaced, 'unplaced')
               if unplaced else '')
            + ('<details><summary>Placed tracking interruptions</summary>'
               + table(['Device', 'Role', 'Recording time', 'Last known position (bin centre)', 'Position age (s)',
                        'Cell centre x, z (m)'], placed, 'placed')
               + '</details>' if placed else '')
            + '</details>' + grouped)


def run(cache, out):
    out = Path(out)
    info, arrays = load(cache, 'pos', 'quat', 'kind', 'base_pos', 'seen', 'received', 'missing')
    body = json.loads((out / 'body_roles.json').read_bytes())
    driver = json.loads((out / 'driver_log.json').read_bytes())
    data = analyze(info, arrays, body, driver)
    return write_report(out, 'role_map', TITLE, data, render(data, names=station_names(info['stations'], info['channels'])))
