"""Measure Lighthouse 2.0 coverage and carve candidate room blockers."""
import argparse
from collections import Counter, defaultdict
from html import escape
import math
from pathlib import Path

import numpy as np

from . import reach, wear
from .body_roles import frame, known_poses
from .light_planes import LH2_REQUIRED
from .replay import interruptible
from .report import (fmt, load, lower_priority, map_svg, mapped_names, pct, quat_to_matrix, station_marker, station_name, table,
                     unused, walk_voxels, write_report)
from .extract import SOB_PERIOD_TICKS

VOXEL = .2
RADIUS = .35
MIN_EXPECTED = 140
SHADOW_MAX = .22
LIT_MIN = .68
# Valve Index Base Station 2.0 specs give a 160 x 115 degree field of view.
# https://www.valvesoftware.com/en/index/base-stations
BASE_HFOV_DEG = 80.
BASE_VFOV_DEG = 57.5
TITLE = 'Where base-station light reached'


def reaches_base(pos, q, normals, points, base, base_rot, minimum,
                 hfov_deg=BASE_HFOV_DEG, vfov_deg=BASE_VFOV_DEG):
    """Test calibrated sensor normals from each actual sensor position in the room."""
    towards = base - pos
    local = -towards @ base_rot
    front = -local[:, 2]
    horizontal, vertical = np.tan(np.radians([hfov_deg, vfov_deg]))
    cone = (front > .05) & (abs(local[:, 0]) <= horizontal * front)
    cone &= abs(local[:, 1]) <= vertical * np.hypot(front, local[:, 0])
    keep = np.flatnonzero(cone)
    visible = np.zeros(len(pos), bool)
    if not len(keep):
        return visible
    rotation = quat_to_matrix(q[keep])
    in_imu = np.einsum('nji,nj->ni', rotation, towards[keep])
    ray = in_imu[:, None, :] - points[None, :, :]
    facing = np.einsum('nsi,si->ns', ray, normals) >= .3 * np.linalg.norm(ray, axis=-1)
    visible[keep] = (facing & (np.linalg.norm(normals, axis=1) > .5)).sum(axis=1) >= minimum
    return visible


def capsule_blocked(base, pos, head, floor):
    """Check a ray against a vertical capsule, leaving 22 cm at its wearable end."""
    v = pos - base
    length = np.linalg.norm(v, axis=1)
    end = np.maximum(0., 1. - .22 / np.maximum(.01, length))
    a = base - head
    vv = np.einsum('ni,ni->n', v, v)
    near = np.zeros(len(pos), bool)
    for at in (head[:, 1], np.full(len(pos), floor)):
        rel = a.copy()
        rel[:, 1] = base[1] - at
        t = np.clip(-np.einsum('ni,ni->n', rel, v) / np.maximum(vv, 1e-9), 0, end)
        near |= np.linalg.norm(rel + t[:, None] * v, axis=1) < RADIUS
    # The cylinder between the two caps. Evaluate its horizontal closest approach
    # over the height interval that the shortened ray actually passes through.
    u, w = a[:, [0, 2]], v[:, [0, 2]]
    horizontal = np.einsum('ni,ni->n', w, w)
    vy = v[:, 1]
    moving_y = abs(vy) > 1e-9
    t1 = np.divide(floor - base[1], vy, out=np.full(len(pos), -np.inf), where=moving_y)
    t2 = np.divide(head[:, 1] - base[1], vy, out=np.full(len(pos), np.inf), where=moving_y)
    tmin = np.maximum(0, np.minimum(t1, t2))
    tmax = np.minimum(end, np.maximum(t1, t2))
    clipped = np.clip(-np.einsum('ni,ni->n', u, w) / np.maximum(horizontal, 1e-9), tmin, tmax)
    y_possible = moving_y | ((floor <= base[1]) & (base[1] <= head[:, 1]))
    near |= (tmin <= tmax) & y_possible & (np.linalg.norm(u + clipped[:, None] * w, axis=1) < RADIUS)
    return (end > 0) & near


def carve(base, cells, occupied, floor):
    """Carve by independent endpoint voxels. Clear rays veto their crossed voxels."""
    shadow, lit = defaultdict(list), Counter()
    lit_cells = [c for c in cells if c['classification'] == 'lit']
    for cell in interruptible(lit_cells, 8):
        p = np.asarray(cell['centre_xyz_m'])
        # Add four off-centre rays to protect nearby bright paths from centre rounding.
        targets = np.vstack((p, p + VOXEL * .24 * np.array([[1,1,1],[-1,-1,1],[1,-1,-1],[-1,1,-1]])))
        crossed = {v for target in targets for v in walk_voxels(base, target, VOXEL)}
        lit.update(crossed)
    if len(lit_cells) < 5:
        return [], [], len(lit_cells)
    for cell in interruptible((c for c in cells if c['classification'] == 'shadow'), 32):
        for v in walk_voxels(base, cell['centre_xyz_m'], VOXEL):
            if v not in lit and v not in occupied:
                shadow[v].append(cell)
    surviving = {}
    for k, targets in shadow.items():
        center = (np.array(k) + .5) * VOXEL
        if len(targets) < 4 or np.linalg.norm(center - base) < .55 or (floor is not None and center[1] < floor):
            continue
        surviving[k] = targets
    candidates = []
    for k, targets in sorted(surviving.items(), key=lambda item: -len(item[1])):
        center = (np.array(k) + .5) * VOXEL
        if any(np.linalg.norm(center - np.array(c['xyz_m'])) < .65 for c in candidates):
            continue
        a = np.asarray([c['centre_xyz_m'] for c in targets])
        span = np.column_stack((a.min(axis=0), a.max(axis=0)))
        target_devices = sorted({d for c in targets for d in c['devices']})
        median_seen = float(np.median([c['seen_pct'] for c in targets]))
        # Single-view carving gives a line or cone. Compare depths of all supporting
        # voxels that share at least half the same shadow target IDs.
        ids = {tuple(c['ijk']) for c in targets}
        common_depths = [float(np.linalg.norm((np.asarray(v)+.5)*VOXEL-base))
                         for v, ts in surviving.items()
                         if len(ids & {tuple(c['ijk']) for c in ts}) >= max(4, (len(ids)+1)//2)]
        spread = max(common_depths) - min(common_depths)
        confidence = 'probable' if len(targets) >= 8 and len(target_devices) >= 2 and spread <= .8 else 'weak'
        candidates.append({'xyz_m': center.round(3).tolist(), 'height_m': round(float(center[1]-floor), 3) if floor is not None else None,
                           'blocked_xyz_range_m': span.round(3).tolist(), 'shadow_rays': len(targets),
                           'lit_rays': 0, 'median_target_seen_pct': round(median_seen, 2),
                           'devices': target_devices, 'confidence': confidence, 'compatible_depth_range_m':
                           [round(min(common_depths), 2), round(max(common_depths), 2)]})
        if len(candidates) >= 3:
            break
    rays = [[*map(int, k), len(v)] for k, v in surviving.items()]
    return candidates, rays, len(lit_cells)


def radio_impaired(meta, r, m):
    """Exclude bins with too few usable motion samples from the light analysis."""
    wire = any(link != 'wired' for link, _, _ in meta['endpoints'])
    return (r < 5) | (m > 2*r) if wire else np.zeros(len(r), bool)


def unique_rows(rows, inverse=False):
    """np.unique(rows, axis=0) for rows of whole numbers. Each row is packed into one number that sorts the same way,
    which numpy sorts several times faster than rows."""
    if len(rows):
        low, high = rows.min(axis=0).tolist(), rows.max(axis=0).tolist()
        spans = [b - a + 1 for a, b in zip(low, high)]
        if math.prod(spans) < 1 << 62:
            key = np.zeros(len(rows), np.int64)
            for column, a, span in zip(rows.T, low, spans):
                key = key * span + (column - a)
            _, first, which = np.unique(key, return_index=True, return_inverse=True)
            return (rows[first], which) if inverse else rows[first]
    return np.unique(rows, axis=0, return_inverse=inverse)


def base_rows(info, a, valid, worn, head, floor, station, minimum,
              hfov_deg=BASE_HFOV_DEG, vfov_deg=BASE_VFOV_DEG):
    channel = info['channels'][station]
    base = a['base_pos'][station]
    bins = len(valid)
    bwidth = info['bin_s']
    t = np.arange(bins)
    heard = a['beams'][:, :, station].sum(axis=1, where=worn)
    activity = (t*bwidth / 2).astype(int)
    active = np.bincount(activity, weights=heard)[activity] >= 3
    if 1 <= channel <= 16:
        rate = 2 * 48e6 / SOB_PERIOD_TICKS[channel-1]
        boundaries = np.floor(np.arange(bins+1) * bwidth * rate).astype(int)
        sweeps = np.diff(boundaries)
    else:
        sweeps = np.zeros(bins, int)
        active[:] = False
    device_rows = []
    positions, labels, time_blocks, weights = [], [], [], []
    for i, d in interruptible(enumerate(info['devices']), 1):
        indices = np.flatnonzero(valid[:, i])
        pos = a['pos'][indices, i]
        facing = reaches_base(pos, a['quat'][indices, i], a['normals'][i], a['points'][i],
                              base, a['base_rot'][station], minimum, hfov_deg, vfov_deg)
        expect = sweeps[indices] * active[indices] * facing
        eligible = expect > 0
        raw = a['seen'][indices, i, station].astype(int)
        seen = np.minimum(raw, expect)
        if head is not None and floor is not None and i != head:
            have_head = valid[indices, head]
            h = a['pos'][indices, head]
            blocked = have_head & eligible & capsule_blocked(base, pos, h, floor)
        else:
            have_head = np.zeros(len(pos), bool) if i != head else np.ones(len(pos), bool)
            blocked = np.zeros(len(pos), bool)
        poor_radio = radio_impaired(info['metadata'][i], a['received'][indices, i], a['missing'][indices, i])
        use = ~blocked & ~poor_radio
        weight = np.column_stack((np.ones(len(pos), int), expect, seen, expect*use, seen*use,
                                  expect*blocked, (expect-seen)*blocked, expect*poor_radio*~blocked,
                                  expect*~have_head, (raw-seen)*eligible))
        positions.append(pos)
        weights.append(weight)
        time_blocks.append((indices*bwidth / 30).astype(int))
        labels.append(np.full(len(pos), i))
        n, expected, hit, adjusted, adj_hit, bd, bd_miss, rd, no_head, clipped = map(int, weight.sum(axis=0))
        device_rows.append({'device': d, 'pose_bins': n, 'expected': expected, 'seen': hit, 'adjusted_expected': adjusted,
                            'adjusted_seen': adj_hit, 'body_discount': bd, 'body_unseen_discount': bd_miss,
                            'radio_discount': rd, 'expected_without_head_pose': no_head,
                            'excess_seen_in_eligible_bins': clipped})
        if not worn[:, i].any():
            device_rows[-1]['not_worn'] = True
    pos = np.concatenate(positions) if positions else np.empty((0, 3))
    label = np.concatenate(labels) if labels else np.empty(0, dtype=int)
    blocks = np.concatenate(time_blocks) if time_blocks else np.empty(0, dtype=int)
    w = np.concatenate(weights) if weights else np.empty((0, 10), dtype=int)
    voxels = np.floor(pos / VOXEL).astype(int)
    keys, g = unique_rows(voxels, inverse=True)
    sums = [np.bincount(g, weights=column, minlength=len(keys)).astype(int) for column in w.T]
    counts = sums[0]
    center = np.column_stack([np.bincount(g, weights=pos[:, i], minlength=len(keys)) / counts for i in range(3)])
    keep = w[:, 3] > 0
    devs = defaultdict(list)
    for j, i in unique_rows(np.column_stack((g[keep], label[keep]))):
        devs[int(j)].append(info['devices'][i])
    observed = unique_rows(np.column_stack((g[keep], blocks[keep])))
    time_count = np.bincount(observed[:, 0], minlength=len(keys))
    cells = []
    for j, (k, weights, p, recurrence) in interruptible(enumerate(zip(keys, zip(*sums), center, time_count))):
        n, exp, hit, adjust, adj_hit, body, body_fail, radio, unknown, clipped = map(int, weights)
        assert adj_hit <= adjust <= exp and body + radio + adjust == exp
        ratio = adj_hit / adjust if adjust else 0.
        category = 'visited'
        if adjust >= MIN_EXPECTED and ratio >= LIT_MIN:
            category = 'lit'
        if adjust >= MIN_EXPECTED and ratio <= SHADOW_MAX and (recurrence >= 2 or len(devs[j]) >= 2):
            category = 'shadow'
        cells.append({'ijk': k.tolist(), 'centre_xyz_m': p.round(4).tolist(), 'pose_bins': n,
                      'expected': exp, 'seen': hit, 'adjusted_expected': adjust, 'adjusted_seen': adj_hit,
                      'seen_pct': pct(adj_hit, adjust), 'body_discount': body, 'body_unseen_discount': body_fail,
                      'radio_discount': radio, 'expected_without_head_pose': unknown, 'excess_seen': clipped,
                      'classification': category, 'time_blocks': int(recurrence), 'devices': devs[j]})
    candidates, carved, nlit = carve(base, cells, set(map(tuple, keys)), floor)
    return {'channel': channel, 'base_xyz_m': base.tolist(), 'active_s': round(float(active.sum()*bwidth), 1),
            'devices': device_rows, 'cells': cells, 'blockers': candidates, 'carved': carved,
            'lit_voxels': nlit, 'shadow_voxels': sum(c['classification'] == 'shadow' for c in cells)}


def analyze(info, a, minimum, hfov_deg=BASE_HFOV_DEG, vfov_deg=BASE_VFOV_DEG, *, section=None):
    times = np.arange(len(a['kind'])) * info['bin_s']
    worn = np.ones(a['kind'].shape, bool)
    for i, device in enumerate(info['devices']):
        worn[:, i] = wear.worn_at(section, device, times)
    # A tracker on the charger cannot set the floor, stand in for the head or light up a station.
    poses = a if worn.all() else dict(a, kind=np.where(worn, a['kind'], 0),
                                      motion=np.where(worn[..., None], a['motion'], 0))
    valid, _, head, reason, floor, _, _, _ = frame(info, poses)
    results = {'recording': info['recording'], 'inputs': info.get('inputs'), 'voxel_m': VOXEL, 'floor': floor,
               'min_facing_sensors': minimum, 'base_hfov_deg': hfov_deg, 'base_vfov_deg': vfov_deg,
               'body_radius_m': RADIUS, 'head_reason': reason,
               'head_device': info['devices'][head] if head is not None else None,
               'minimum_expected': MIN_EXPECTED, 'shadow_max_pct': SHADOW_MAX * 100,
               'lit_min_pct': LIT_MIN * 100, 'bases': {}}
    if poses is not a:
        results['worn_only'] = True
    for i, name in enumerate(info['stations']):
        results['bases'][name] = base_rows(info, a, valid, worn, head, floor['y_m'], i, minimum, hfov_deg, vfov_deg)
    results['two_stations'] = reach.measure(info, a, valid if poses is a else known_poses(a), section)
    return results


def projection(base, marker, horiz, vertical, floor):
    series = {k: {} for k in ('visit', 'lit', 'shadow', 'block')}
    shift = floor if vertical == 1 and floor is not None else 0.
    for cell in base['cells']:
        key = cell['ijk'][horiz], cell['ijk'][vertical]
        cls = cell['classification']
        style = 'visit' if cls == 'visited' else cls
        weight = cell['pose_bins'] if style == 'visit' else cell['adjusted_expected']
        note = f'Voxel {cell["ijk"]}: {cell["adjusted_seen"]:,}/{cell["adjusted_expected"]:,} seen/expected'
        old = series[style].get(key)
        if old is None or old[0] < weight:
            series[style][key] = (weight, note)
    for *k, rays in base['carved']:
        key = k[horiz], k[vertical]
        old = series['block'].get(key)
        if old is None or old[0] < rays:
            series['block'][key] = rays, f'Possible blocker voxel {k} crossed by {rays} shadow rays'
    pts = [(style, [((x+.5)*VOXEL, (y+.5)*VOXEL-shift, VOXEL, .35 if style == 'visit' else .83, title)
                    for (x,y), (_, title) in group.items()]) for style, group in series.items()]
    p = base['base_xyz_m']
    height_label = 'Height above the floor (m)' if floor is not None else 'Room height coordinate (m)'
    axes = ['Across the room (m)', height_label if vertical == 1 else 'Along the room (m)']
    return map_svg(pts, [(p[horiz], p[vertical]-shift, marker)],
                   axes, flip_y=vertical == 1)


DARK, BLOCKED, WEAK, SHADOWED, INCOMPLETE, CLEAR = range(6)


def coverage_note(data):
    notes = []
    if data.get('worn_only'):
        notes.append('Time when a tracker was not worn is left out.')
    bases = data['bases']
    n = sum(unused(base) for base in bases.values())
    if 0 < n < len(bases):
        notes.append('One saved station is left out of coverage (not seen in this recording).' if n == 1 else
                     f'{n} saved stations were not seen in this recording and are left out.')
    return ' '.join(notes)


def ranked_stations(data, *, supported=True):
    """One order of concern for the verdict, findings and station list."""
    from .verdicts import _dict, _rows, measured_passes

    rows, names = [], mapped_names(_dict(data).get('bases'))
    for i, (name, base) in enumerate(_dict(_dict(data).get('bases')).items()):
        base = _dict(base)
        if unused(base):
            continue
        devices = [d for d in _rows(base.get('devices')) if _dict(d).get('not_worn') is not True] if supported else []
        measured = [d for d in devices if measured_passes(d)]
        ratios = [d['adjusted_seen'] / d['adjusted_expected'] for d in measured]
        blocked = any(_dict(row).get('confidence') == 'probable' for row in _rows(base.get('blockers')))
        if ratios and not any(ratios) and len(ratios) == len(devices):
            rank, note = DARK, 'No expected light detected'
        elif blocked:
            rank, note = BLOCKED, 'Possible obstruction'
        elif ratios and min(ratios) <= SHADOW_MAX:
            rank, note = WEAK, 'Very little light on at least one device'
        elif supported and base.get('shadow_voxels'):
            rank, note = SHADOWED, 'Some areas received little light'
        elif not ratios or len(ratios) < len(devices):
            rank, note = INCOMPLETE, 'Too little data for a full check'
        else:
            rank, note = CLEAR, 'No low coverage found'
        rows.append(((rank, min(ratios, default=1), i), (rank, i, names[name], note)))
    return [row for _, row in sorted(rows)]


def render(data, *, short_stations=True):
    sections = {}
    rows, names = [], mapped_names(data['bases'])
    for i, (station, base) in enumerate(data['bases'].items()):
        if unused(base):
            continue
        exp = sum(d['expected'] for d in base['devices'])
        hit = sum(d['seen'] for d in base['devices'])
        adj = sum(d['adjusted_expected'] for d in base['devices'])
        adj_hit = sum(d['adjusted_seen'] for d in base['devices'])
        disc = sum(d['body_unseen_discount'] for d in base['devices'])
        rows.append((names[station], base['channel'] or '—', f'{exp:,}', fmt(pct(hit,exp)), fmt(pct(adj_hit,adj)),
                     f'{disc:,}', fmt(pct(disc, exp-hit)), base['shadow_voxels'], base['lit_voxels'], len(base['carved'])))
        listed = []
        for c in base['blockers']:
            x, _, z = c['xyz_m']
            xr, _, zr = c['blocked_xyz_range_m']
            low, high = c['compatible_depth_range_m']
            listed.append(f'<li>{escape(c["confidence"].capitalize())} blocker near x={x:.2f}, z={z:.2f} m, '
                          f'height {fmt(c["height_m"])} m. It could dim this base for devices at x={xr[0]:.2f} to '
                          f'{xr[1]:.2f} m, z={zr[0]:.2f} to {zr[1]:.2f} m. {c["shadow_rays"]} shadow rays, '
                          f'0 clear rays. Compatible distances from the base {low:.2f}–{high:.2f} m.</li>')
        f = data['floor']['y_m']
        dev = [(d['device'] + (' (not worn)' if d.get('not_worn') else ''),
                d['expected'], d['seen'], d['adjusted_expected'], d['adjusted_seen'],
                d['body_discount'], d['body_unseen_discount'], d['radio_discount'],
                d['expected_without_head_pose']) for d in base['devices']]
        heading, marker = names[station], station_marker(station, names, short_stations)
        if not base['channel']:
            heading += ' · channel unknown'
        elif station_name(station) == station:  # its serial number, once
            heading += f' · {station}'
        sections[i] = (f'<section id="station-{i}"><h2>{escape(heading)}</h2>'
                        '<div class="maps"><div><h3>Top-down</h3>'
                        + projection(base, marker, 0, 2, f)
                        + '</div><div><h3>Side view along z</h3>'
                        + projection(base, marker, 0, 1, f)
                        + '</div></div><h3>Possible obstructions</h3>'
                        + ('<ul>' + ''.join(listed) + '</ul>' if listed else
                           '<p>No blocker crossed by at least four distinct shadow rays passed the clearance checks.</p>')
                        + '<details><summary>Coverage counts by device</summary>'
                        + table(['Device', 'Expected', 'Laser passes detected', 'Adjusted expected', 'Adjusted seen', 'Body removed',
                                 'Body unseen removed', 'Removed for too few usable motion samples',
                                 'Expected with no head pose'], dev, f'base-{i}')
                        + '</details></section>')
    note = '' if any(base['lit_voxels'] or base['shadow_voxels'] for base in data['bases'].values()) else (
        '<p>Not enough data to classify any voxels as lit or shadowed.</p>')
    if not any(base['active_s'] for base in data['bases'].values()):
        note = f'<p>Not enough data to measure coverage. {LH2_REQUIRED}</p>'
    if text := coverage_note(data):
        note += f'<p>{text}</p>'
    order = ranked_stations(data)
    ranked = ''.join(f'<li><a href="#station-{i}">{escape(label)}</a> · {text}</li>'
                     for _, i, label, text in order)
    return ('<section><h2>Base station coverage</h2>' + note + '<ol>' + ranked + '</ol>'
            '<p>Check the highlighted areas while facing each station. These estimates '
            'cannot tell us what caused a particular tracking interruption.</p>'
            '<details><summary>Details · Optical coverage and counts</summary><p>Measured light hits are grouped by base, device and sweep. '
            'A sweep is a half turn of the rotor. Coverage counts it as seen when at least two sensors detect light. '
            'Seen % divides those sweeps by expected sweeps. Expected counts are modeled '
            f'from rotor cadence in 0.1-second bins where at least {data["min_facing_sensors"]} sensors face '
            f'an active base and the pose lies within the station’s ±{data["base_hfov_deg"]:g}° horizontal and '
            f'±{data["base_vfov_deg"]:g}° vertical field of view. Openhouse supplies fresh poses. Sweep timing '
            'within each bin is approximate. Observed sweeps are capped at the number expected in that bin.</p>'
            '<p>The adjusted columns exclude rays crossing the estimated 0.35 m body capsule and bins with '
            'too few usable motion samples. Areas visited with limited support stay gray. '
            '<span class="key" style="background:var(--lit)"></span> Well-lit '
            '<span class="key" style="background:var(--hot)"></span> Shadowed '
            '<span class="key" style="background:var(--block)"></span> Possible blocker.</p>'
            + table(['Base station', 'Station channel', 'Expected', 'Seen %', 'Adjusted seen %', 'Unseen body removed',
                     'Share of raw misses %', 'Areas with very little detected light', 'Lit voxels', 'Carved voxels'], rows)
            + '<p>Shadows and obstacles are inferred. A single base can constrain a direction more tightly than '
            'a depth. Sensitive sensor orientations, missing motion samples and imperfect poses can resemble a shadow. '
            'Untested space has no coverage estimate.</p></details></section>' + ''.join(sections[i] for _, i, _, _ in order))


def half_angle(value):
    degrees = float(value)
    if not 0 < degrees < 90:
        raise argparse.ArgumentTypeError('expected a half-angle strictly between 0 and 90 degrees')
    return degrees


def main(*, priority=lower_priority):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('cache', type=Path)
    ap.add_argument('--out', type=Path, required=True)
    ap.add_argument('--min-facing', type=int, default=3, choices=range(1, 25), metavar='N')
    ap.add_argument('--base-hfov-deg', type=half_angle, default=BASE_HFOV_DEG, help='horizontal half-angle (default 80)')
    ap.add_argument('--base-vfov-deg', type=half_angle, default=BASE_VFOV_DEG, help='vertical half-angle (default 57.5)')
    args = ap.parse_args()
    priority()
    run(args.cache, args.out, args.base_hfov_deg, args.base_vfov_deg, minimum=args.min_facing)


def run(cache, out, hfov_deg=BASE_HFOV_DEG, vfov_deg=BASE_VFOV_DEG, *, minimum=3, section=None):
    """section: the driver report's replay part, which knows when each tracker was worn."""
    info, arrays = load(cache, 'pos', 'quat', 'kind', 'motion', 'base_pos', 'base_rot', 'normals', 'points',
                        'received', 'missing', 'beams', 'seen')
    if section is None:
        with np.load(cache, allow_pickle=False) as f:
            duration = float(f['elapsed']) if 'elapsed' in f else len(arrays['kind']) * info['bin_s']
        section = dict(worn=wear.measure(info, arrays, duration))
    data = analyze(info, arrays, minimum, hfov_deg, vfov_deg, section=section)
    return write_report(Path(out), 'occlusion_map', TITLE, data, render(data))


if __name__ == '__main__':
    main()
