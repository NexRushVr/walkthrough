"""Guess body roles from the recording cache."""
import argparse
from html import escape
import json
from pathlib import Path

import numpy as np

from .report import angle, deg, fmt, good_poses, load, lower_priority, pct, quat_to_matrix, table, wrap, write_report


TITLE = 'Where each device was worn'
NOT_WORN = 'static / not worn'
NO_POSITION = 'No position in the replay'
ON_BODY = .8  # with less of its known positions from the time it was worn, the guess is made from that time alone
ROLES = {'head', 'chest', 'waist', *(side + part for side in ('', 'left ', 'right ')
                                   for part in ('hand', 'foot', 'knee', 'elbow'))}


def placement(value):
    """Only the classifier's vocabulary can describe a body position."""
    name = value.strip().lower() if isinstance(value, str) else ''
    return name if name in ROLES else 'unknown'


def not_worn(row):
    """Switched on but lying still, by the classifier's own label. A confirmed placement overrules that guess."""
    return isinstance(row, dict) and not row.get('confirmed_role') and row.get('guess') == NOT_WORN


def no_position(row):
    """Whether the replay never knew where this device was."""
    found = row.get('evidence') if isinstance(row, dict) else None
    return isinstance(found, dict) and found.get('pose_s') == 0


def places(role):
    """How many devices can share this placement. Without a side, one on each side is normal."""
    return 2 if role in ('hand', 'foot', 'knee', 'elbow') else 1


def quant(a, q):
    return float(np.quantile(a, q)) if len(a) else None


def rms(row, column):
    return float(np.sqrt(row[:, column].sum(dtype=float) / row[:, 0].sum(dtype=float))) if row[:, 0].sum() else None


def fixed(pos, good, motion):
    if good.sum() < 50:
        return False
    p = pos[good]
    spread = quant(np.linalg.norm(p - np.median(p, axis=0), axis=1), .95)
    return spread < .055 and (rms(motion, 2) or 0) < 12


def hardware_side(m):
    tag = ' '.join((str(m['hardware_role']), m['model'])).lower()
    for side in ('left', 'right'):
        if side in tag:
            return side
    return None


def find_head(info, a, valid, static):
    meta = info['metadata']
    candidates = [i for i, m in enumerate(meta) if not static[i] and valid[:, i].sum() >= 100
                  and m['class'] != 'controller' and hardware_side(m) is None]
    if not candidates:
        return None, 'No moving head reference found.'
    hmds = [i for i in candidates if meta[i]['class'] == 'hmd']
    if hmds:
        return max(hmds, key=lambda i: valid[:, i].sum()), 'Moving headset identified from its hardware class.'

    def head_score(i):
        high = quant(a['pos'][valid[:, i], i, 1], .7)
        # A wearable head reference is normally the highest tracker. Hands can rise above it.
        return high

    return max(candidates, key=head_score), 'Highest moving non-controller tracker used as the head reference.'


def find_floor(info, pos, valid, head, static):
    if info['documented_floor_y_m'] is not None:
        return {'y_m': info['documented_floor_y_m'], 'evidence': 'Floor field in the replay room solve.'}
    candidates = []
    for i, m in enumerate(info['metadata']):
        if static[i] or not valid[:, i].any() or i == head or m['class'] in ('hmd', 'controller'):
            continue
        y = pos[:, i, 1]
        low = quant(y[valid[:, i]], .04)
        both = valid[:, i] & valid[:, head] if head is not None else np.zeros(len(y), bool)
        delta = quant(pos[both, head, 1] - y[both], .65) if both.any() else None
        near = valid[:, i] & (abs(y - low) <= .05)
        pairs = near[2:] & near[:-2] & near[1:-1] & (abs(y[2:] - y[:-2]) < .025)
        sustained = pairs.sum() * info['bin_s']
        if sustained >= 3 and (delta is None or delta >= .86):
            candidates.append((low, i, sustained))
    if candidates:
        low, i, secs = min(candidates)
        return {'y_m': round(low, 4), 'evidence': 'Lowest sustained foot-like tracker height.',
                'device': info['devices'][i], 'low_plateau_s': round(float(secs), 1)}
    if head is not None:
        low = quant(pos[valid[:, head], head, 1], .8)
        return {'y_m': round(low - 1.6, 4), 'evidence': 'Fallback: head 80th-percentile height minus 1.60 m.',
                'weak': True}
    return {'y_m': None, 'evidence': 'Floor could not be estimated.', 'weak': True}


def head_frame(info, a, valid, head):
    yaw = np.zeros(len(valid))
    usable = np.zeros(len(valid), bool)
    if head is None:
        return yaw, usable, {}
    m = info['metadata'][head]
    usable = valid[:, head].copy()
    rotation = quat_to_matrix(a['quat'][:, head])
    forward = rotation @ m['imu_forward']
    usable &= np.linalg.norm(forward[:, [0, 2]], axis=1) > .3
    yaw = angle(forward[:, [0, 2]])
    if m['class'] == 'hmd':
        return yaw, usable, {'method': 'Headset model forward projected on the floor.'}
    controllers = {hardware_side(c): i for i, c in enumerate(info['metadata']) if c['class'] == 'controller'
                   or 'knuckles' in c['model'].lower()}
    if not {'left', 'right'} <= controllers.keys():
        return yaw, np.zeros(len(valid), bool), {'method': 'Head tracker yaw mount could not be calibrated.'}
    l, r = controllers['left'], controllers['right']
    diff = (a['pos'][:, r] - a['pos'][:, l])[:, [0, 2]]
    spread = np.linalg.norm(diff, axis=1)
    both = usable & valid[:, l] & valid[:, r] & (spread > .4) & (spread < 1.65)
    # Search the six local axes for the one that best follows the controllers' lateral baseline.
    target = angle(diff[both]) - np.pi / 2
    local_forward = np.moveaxis(rotation[:, [0, 2], :], -1, 1)
    raw_yaw = angle(local_forward)
    usable_axes = np.linalg.norm(local_forward, axis=2) > .4
    candidate = []
    for axis in range(3):
        keep = usable_axes[both, axis]
        err = np.exp(1j * (target[keep] - raw_yaw[both, axis][keep]))
        resultant = err.mean() if len(err) else 0j
        candidate.append((abs(resultant), axis, np.angle(resultant), len(err)))
    strength, axis, correction, n = max(candidate)
    present = n >= 100 and strength >= .3
    return wrap(raw_yaw[:, axis] + correction), usable & usable_axes[:, axis] & present, {
        'method': 'Head tracker axis calibrated against left-to-right controller separation.',
        'controller_overlap_s': round(n * info['bin_s'], 1), 'agreement': round(float(strength), 4),
        'yaw_offset_deg': deg(correction), 'axis': 'xyz'[axis], 'usable': bool(present)}


def known_poses(a):
    """Fresh poses inside the solved room with a usable orientation."""
    valid = good_poses(a['pos'], a['kind'], a['base_pos'])
    valid &= np.isfinite(a['quat']).all(axis=-1) & (np.linalg.norm(a['quat'], axis=-1) > .5)
    return valid


def frame(info, a):
    valid = known_poses(a)
    static = [fixed(a['pos'][:, i], valid[:, i], a['motion'][:, i]) for i in range(valid.shape[1])]
    head, reason = find_head(info, a, valid, static)
    floor = find_floor(info, a['pos'], valid, head, static)
    yaw, yaw_valid, yaw_info = head_frame(info, a, valid, head)
    return valid, static, head, reason, floor, yaw, yaw_valid, yaw_info


def step_pattern(y, good, bin_s):
    """Vertical velocity repeats at a walking cadence only in sufficiently lively windows."""
    stride = int(round(8 / bin_s))
    if len(y) < stride:
        return None, None, 0
    n = len(y) // stride
    p = y[:n * stride].reshape(n, stride)
    mask = good[:n * stride].reshape(n, stride)
    speed = np.diff(p[mask.all(axis=1)], axis=1) / bin_s
    if not len(speed):
        return None, None, 0
    speed -= speed.mean(axis=1, keepdims=True)
    speed = speed[(speed.std(axis=1) > .075) & (abs(speed).max(axis=1) < 8)]
    if not len(speed):
        return None, None, 0
    power = (speed**2).sum(axis=1)
    lags = np.arange(round(.35 / bin_s), round(1.4 / bin_s) + 1)
    corr = np.column_stack([(speed[:, k:] * speed[:, :-k]).sum(axis=1) / power for k in lags])
    best = np.argmax(corr, axis=1)
    score = corr[np.arange(len(corr)), best]
    periodic = score > .28
    return (round(float(1 / (np.median(lags[best[periodic]]) * bin_s)), 2) if periodic.any() else None,
            round(float(np.median(score)), 3), int(len(score)))


def evidence(info, a, i, mask, head, floor, yaw, yaw_valid, region):
    p = a['pos'][:, i]
    good = mask[:, i] & region
    y = p[good, 1]
    q = [quant(y, x) for x in (.1, .5, .9)]
    if floor is not None and q[1] is not None:
        q = [round(x - floor, 3) for x in q]
    else:
        q = [None] * 3
    overlap = good & mask[:, head] if head is not None else np.zeros(len(p), bool)
    d = p - a['pos'][:, head] if head is not None else np.zeros_like(p)
    aligned = overlap & yaw_valid
    x, z = d[aligned, 0], d[aligned, 2]
    fo = x * np.sin(yaw[aligned]) - z * np.cos(yaw[aligned])
    ri = x * np.cos(yaw[aligned]) + z * np.sin(yaw[aligned])
    f_median, r_median = quant(fo, .5), quant(ri, .5)
    swing = quant(np.hypot(fo - f_median, ri - r_median), .8) if len(fo) else None
    # Near-floor devices still have useful gait evidence even when they are picked up briefly.
    cadence, periodic, windows = step_pattern(p[:, 1], good, info['bin_s'])
    return {'height_p10_m': q[0], 'height_m': q[1], 'height_p90_m': q[2],
            'below_head_m': quant(-d[overlap, 1], .5),
            'radius_head_m': quant(np.linalg.norm(d[overlap][:, [0, 2]], axis=1), .5),
            'forward_m': f_median, 'right_m': r_median, 'horizontal_swing_p80_m': swing,
            'right_pct': pct((ri > .035).sum(), (abs(ri) > .035).sum()),
            'pose_s': round(float(good.sum() * info['bin_s']), 1),
            'aligned_s': round(float(aligned.sum() * info['bin_s']), 1),
            'accel_rms_g_from_1g': rms(a['motion'][region, i], 1), 'gyro_rms_dps': rms(a['motion'][region, i], 2),
            'step_hz': cadence, 'step_score': periodic, 'step_windows': windows,
            'position_spread_p95_m': quant(np.linalg.norm(p[good] - np.median(p[good], axis=0), axis=1), .95) if good.any() else None}


def label(m, e, is_head, is_static):
    if is_static:
        return [(NOT_WORN, 1.0)]
    if is_head:
        return [('head', 1.0 if m['class'] == 'hmd' else .83)]
    if e['pose_s'] < 5:
        return [('unknown', .15)]
    side = hardware_side(m)
    if m['class'] == 'controller' or 'knuckles' in m['model'].lower():
        return [(f'{side} hand' if side else 'hand', .99)]
    down, height = e['below_head_m'], e['height_m']
    if down is None and height is not None:
        down = 1.58 - height
    if down is None:
        return [('unknown', .15)]
    # Heights are soft evidence: use relative height to distinguish torso roles when seated.
    r = e['radius_head_m'] if e['radius_head_m'] is not None else .25
    g = e['gyro_rms_dps'] or 0
    accel = e['accel_rms_g_from_1g'] or 0
    step = max(0, e['step_score'] or 0)
    low = e['height_p10_m'] if height is not None else 1.55 - down
    right = e['right_m'] or 0.
    swing = e['horizontal_swing_p80_m']
    likely_side = 'right' if right >= .035 else 'left' if right <= -.035 else ''

    def loss(value, want, tolerance):
        return ((value - want) / tolerance) ** 2

    foot = .55 * loss(low, .035, .23) + .55 * loss(down, 1.43, .43) - .7 * step - .3 * min(accel, .7)
    knee = .45 * loss(low, .33, .26) + .62 * loss(down, 1.03, .33) - .5 * step
    waist = .82 * loss(down, .62, .25) + .42 * loss(r, .13, .23) + .18 * min(g / 90, 2)
    chest = .9 * loss(down, .34, .21) + .42 * loss(r, .13, .23) + .12 * min(g / 90, 2)
    elbow = .57 * loss(down, .42, .37) + .72 * loss(r, .39, .22) - .24 * min(g / 90, 2)
    hand = .4 * loss(down, .47, .46) + .62 * loss(r, .57, .26) - .3 * min(g / 135, 2) + .45
    if swing is not None:
        torso_motion = .25 * loss(max(.12, swing), .12, .23)
        waist += torso_motion
        chest += torso_motion
        elbow += .15 * loss(swing, .24, .27)
    costs = {'foot': foot, 'knee': knee, 'waist': waist, 'chest': chest, 'elbow': elbow, 'hand': hand}
    candidates = sorted(costs.items(), key=lambda x: x[1])
    scores = np.exp(-np.array([x[1] for x in candidates]))
    scores /= scores.sum()
    return [(f'{likely_side} {role}' if likely_side and role in ('foot', 'knee', 'elbow', 'hand') else role,
             float(score)) for (role, _), score in zip(candidates, scores)]


def paired_sides(data, info, pos, valid, yaw, yaw_valid):
    for role in ('foot', 'knee'):
        pair = [i for i, d in enumerate(info['devices']) if data[d]['guess'].split()[-1] == role]
        if len(pair) != 2:
            continue
        l, r = pair
        use = valid[:, l] & valid[:, r] & yaw_valid
        diff = pos[use, r] - pos[use, l]
        if len(diff) < 100:
            continue
        side = diff[:, 0] * np.cos(yaw[use]) + diff[:, 2] * np.sin(yaw[use])
        separation = float(np.median(side))
        agree = np.mean(side * np.sign(separation) > .04)
        if abs(separation) < .08 or agree < .75:
            continue
        if separation < 0:
            l, r = r, l
        for i, other, tag in ((l, r, 'left'), (r, l, 'right')):
            row = data[info['devices'][i]]
            row['guess'] = f'{tag} {role}'
            row['paired_side_evidence'] = {'compared_with': info['devices'][other],
                                           'median_separation_m': round(abs(separation), 3),
                                           'agreement_pct': round(float(100 * agree), 1),
                                           'seconds': round(float(len(diff) * info['bin_s']), 1)}


def analyze(info, a):
    valid, static, head, reason, floor, yaw, yaw_valid, yaw_info = frame(info, a)
    out = {'recording': info['recording'], 'inputs': info.get('inputs'), 'floor': floor,
           'head_device': info['devices'][head] if head is not None else None,
           'head_reason': reason, 'head_yaw': yaw_info, 'devices': {}}
    t = np.arange(len(valid))
    for i, (d, m) in enumerate(zip(info['devices'], info['metadata'])):
        e = evidence(info, a, i, valid, head, floor['y_m'], yaw, yaw_valid, t >= 0)
        scores = label(m, e, head == i, static[i])
        thirds = []
        for block in np.array_split(t, 3):
            r = (t >= block[0]) & (t <= block[-1]) if len(block) else t < 0
            sub = evidence(info, a, i, valid, head, floor['y_m'], yaw, yaw_valid, r)
            thirds.append(label(m, sub, head == i, static[i])[0][0] if sub['pose_s'] >= 5 else None)
        guess, score = scores[0]
        if guesses := [x for x in thirds if x is not None]:
            stability = guesses.count(guess) / len(guesses)
        else:
            stability = 0
        confidence = score * (.65 + .35 * stability)
        if m['class'] != 'controller' and guess.split()[-1] in ('foot', 'knee', 'elbow', 'hand'):
            right_pct = e['right_pct'] if e['right_pct'] is not None else 50
            confidence *= .75 + .25 * abs(right_pct - 50) / 50
        if floor.get('weak') and guess.split()[-1] in ('foot', 'knee'):
            confidence *= .8
        interpretation = None
        if static[i] and m['class'] == 'hmd':
            name = 'Valve Index' if m['model'] == 'Utah MP' else 'spare'
            interpretation = f'Probably a stationary {name} headset.'
        out['devices'][d] = {'guess': guess, 'confirmed_role': m.get('confirmed_role'),
                             'confidence': round(confidence, 3),
                             'score_type': 'heuristic', 'thirds': thirds, 'alternatives': scores[1:3],
                             'model': m['model'], 'hardware_class': m['class'], 'evidence': e,
                             'interpretation': interpretation}
        if m.get('demo_control'):
            out['devices'][d]['demo_control'] = True
    paired_sides(out['devices'], info, a['pos'], valid, yaw, yaw_valid)
    return out


def placements(data):
    """Report every duplicate, keeping confirmed assignments distinct from guesses."""
    from . import body_names

    labels = {}
    groups = {}
    for device, item in data['devices'].items():
        confirmed = item.get('confirmed_role')
        role = placement(confirmed or item.get('guess'))
        if role == 'unknown':
            labels[device] = NO_POSITION if no_position(item) else 'Placement unknown'
            continue
        labels[device] = f'Confirmed {role}' if confirmed else body_names.label(item) or body_names.possibly(role)
        if not item.get('not_received'):  # the second tracker of a pair is worn beside the first
            groups.setdefault(role, []).append(device)
    warnings = []
    for role, devices in groups.items():
        if len(devices) > places(role):
            assigned = sum(bool(data['devices'][d].get('confirmed_role')) for d in devices)
            warning = 'Conflicting assignments' if assigned > 1 else 'Possible duplicate'
            warnings.append(f'{warning} for {role} - {", ".join(devices)}. Check what you wore.')
    return labels, warnings


def render(data):
    from . import body_names

    rows = []
    interpretations = []
    for d, item in data['devices'].items():
        e = item['evidence']
        rows.append((d, item['model'], item['guess'], f'{item["confidence"]:.0%}',
                     fmt(e['pose_s'], 1), fmt(e['height_m']), fmt(e['below_head_m']),
                     fmt(e['forward_m']), fmt(e['right_m']), fmt(e['horizontal_swing_p80_m']), fmt(e['gyro_rms_dps'], 1),
                     fmt(e['accel_rms_g_from_1g'], 3), fmt(e['step_hz']),
                     ', '.join(g or '—' for g in item['thirds'])))
        if item['interpretation']:
            interpretations.append(f'<p><strong>{escape(d)}</strong> · {escape(item["interpretation"])} '
                                   f'The movement range covering 95% of positions was {fmt(e["position_spread_p95_m"], 3)} m.</p>')
        if pair := item.get('paired_side_evidence'):
            interpretations.append(f'<p><strong>{escape(d)}</strong> · Side checked against '
                                   f'{escape(pair["compared_with"])}. Median separation {pair["median_separation_m"]:.2f} m '
                                   f'with {pair["agreement_pct"]:.1f}% agreement over {pair["seconds"]:.0f} s.</p>')
    f = data['floor']
    note = '' if data['head_device'] else '<p>Not enough data to identify a moving head reference.</p>'
    labels, conflicts = placements(data)
    warnings = ''.join(f'<p><strong>{escape(w)}</strong></p>' for w in conflicts)
    return ('<section><h2>Check tracker placement</h2>' + warnings + note
            + (f'<p>{escape(legend, quote=False)}</p>' if (legend := body_names.legend(data)) else '')
            + '<p>Guesses come from movement. Placement confidence is a matching score, '
            'not the chance that a guess is correct.</p>'
            + table(['Device', 'Body placement'], labels.items(), 'role')
            + '</section><details><summary>Details · Role guesses and motion evidence</summary>'
            + f'<p>Inferred floor at room y = {fmt(f["y_m"])} m. '
            f'{escape(f["evidence"])} {escape(data["head_reason"])} '
            f'{escape(data["head_yaw"].get("method", ""))}</p>'
            + table(['Device', 'Hardware', 'Guess', 'Placement confidence', 'Time with a known position (s)', 'Height m', 'Below head m',
                     'Forward m', 'Right m', 'Swing m', 'Typical rotation speed (°/s)', 'Accel g', 'Step Hz', 'First / middle / last'],
                           rows)
            + ''.join(interpretations)
            + '</details>' + _health(data) + '<section><h2>What the numbers mean</h2><p>The recording supplies IMU motion and hardware '
            'identity. Openhouse supplies the pose estimates; the table uses medians of fresh pose bins. Negative right '
            'means left. Swing is the 80th-percentile horizontal spread around the device’s usual position in the '
            'headset frame. Gyro and acceleration are RMS values, and acceleration is the deviation of its magnitude from '
            '1 g. Step frequency is estimated from repeated height changes in active 8-second windows.</p>'
            '<p>Placement, floor and the score are inferred. The score is a heuristic based on fit and agreement '
            'across thirds of the session. The tracker yaw calibration can confuse left and right when hands are '
            'crossed or turn independently of the player. Hardware class and stillness can identify a spare headset.</p></section>')


def _health(data):
    from . import battery, health

    return health.section(data) + battery.section(data)


def settle(cache, out, section):
    """Bring this page in line with when each tracker was worn. Only the driver events tell that, and they come later.

    A tracker that turned about its joint was worn, however still it was. Where it lay before says nothing about
    its place on the body: a chest tracker on the floor looks like a foot. A spare that was at rest all the time was
    not worn, however far its position jumped. The battery needs the time off the body too."""
    from . import battery, body_names, wear

    path = Path(out) / 'body_roles.json'
    unseen = wear.not_received(section)
    if not unseen and (not isinstance(section, dict) or not isinstance(section.get('worn'), dict)):
        return path
    data, changed, again = json.loads(path.read_bytes()), bool(unseen), []
    for device in unseen & data['devices'].keys():
        data['devices'][device]['not_received'] = True
    for device, row in data['devices'].items():
        worn = wear.wore(section, device)
        if row.get('confirmed_role') or body_names.part(row):
            continue
        if worn and (not_worn(row) or wear.worn_pose_seconds(section, device) < ON_BODY * row['evidence']['pose_s']):
            again.append(device)
        elif worn is False and not not_worn(row):
            row.update(guess=NOT_WORN, confidence=1.)
            changed = True
    if again:
        info, arrays = load(cache, 'pos', 'quat', 'kind', 'motion', 'base_pos')
        fresh = analyze(info, _on_body(info, arrays, section))['devices']
        for device in again:
            row, new = data['devices'][device], fresh[device]
            row.pop('paired_side_evidence', None)
            row.update({key: new[key] for key in ('guess', 'confidence', 'thirds', 'alternatives', 'paired_side_evidence')
                        if key in new}, evidence=dict(new['evidence'], pose_s=row['evidence']['pose_s']))
            if not_worn(row):
                row.update(guess='unknown', confidence=.15)
        changed = True
    block = data.get('battery')
    if block and any(wear.spans(section, device) for device in block['devices']):
        data['battery'], changed = battery.measure(cache, section), True
    return write_report(Path(out), 'body_roles', TITLE, data, render(data), replace=True) if changed else path


def _on_body(info, a, section):
    """The same arrays without what each device measured while it was not worn."""
    from . import wear

    kind, motion = a['kind'].copy(), a['motion'].copy()
    for i, device in enumerate(info['devices']):
        for start, end, when in wear.spans(section, device):
            if when != wear.WHOLE:
                part = slice(round(start / info['bin_s']), round(end / info['bin_s']))
                kind[part, i] = motion[part, i] = 0
    return dict(a, kind=kind, motion=motion)


def main(*, priority=lower_priority):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('cache', type=Path)
    ap.add_argument('--out', type=Path, required=True)
    args = ap.parse_args()
    priority()
    run(args.cache, args.out)


def run(cache, out, *, entries=None):
    info, arrays = load(cache, 'pos', 'quat', 'kind', 'motion', 'base_pos')
    data = analyze(info, arrays)
    from . import body_names

    still = [device for device, row in data['devices'].items() if row['guess'] == NOT_WORN]
    facts = body_names.recognize(info, arrays, still)
    if entries:
        from .catalog import apply_roles

        apply_roles(data, entries)
    body_names.store(data['devices'], facts)
    from . import health

    # Each tracker's stored sensor layout against the others of its model. An analysis saved without sensor
    # positions has no block, and neither has a report made before this check: both read as not measured.
    if (block := health.measure(cache)) is not None:
        data['health'] = block
    from . import battery

    # Charge, charging and drain per device. An analysis saved before battery reports were read has no block.
    if (block := battery.measure(cache)) is not None:
        data['battery'] = block
    return write_report(Path(out), 'body_roles', TITLE, data, render(data))


if __name__ == '__main__':
    main()
