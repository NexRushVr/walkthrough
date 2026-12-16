"""Turn a window of replay poses into a panel with anonymous, role-based labels."""

from collections import Counter, defaultdict
import json
import math
import sys

import numpy as np

from . import body_roles, extract, recording
from .video_sync import COVERAGE, FPS


# Match the labels used by openhouse for Lighthouse 2 and stock Lighthouse 1.
CHANNELS = [str(n) for n in range(1, 17)] + ['A', 'b', 'c']
CHANNEL_NAMES = {name.lower(): name for name in CHANNELS}


def _key(value):
    if isinstance(value, int):
        return value
    return int(value.upper().removeprefix('LHB-'), 16)


def stations(room_map, events, *, station_ids=None):
    """Prefer the solve containing the stations heard during this replay."""
    rooms = [room for room in room_map.get('rooms', []) if room.get('bases')]
    if not rooms:
        raise ValueError('No solved room in the recording. Include its matching room map.')
    channels = {}
    for line in events:
        if b'"channel"' in line and b'"base"' in line:
            event = json.loads(line)
            if event.get('base') is not None and event.get('channel') is not None:
                channel = CHANNEL_NAMES.get(str(event['channel']).strip().lower())
                if channel:
                    channels[_key(event['base'])] = channel
    known = {_key(b['serial']) for b in room_map.get('bluetooth', [])}

    def score(room):
        keys = {_key(b['serial']) for b in room['bases']}
        return len(keys & channels.keys()), len(keys & known), room.get('updated', 0), len(keys)

    room = max(rooms, key=score)
    solved = {_key(b['serial']): b['pose'] for b in room['bases']}
    # A replay may identify only some channels. Without an active station
    # list, keep the entire solve so that unnamed stations remain visible.
    active = solved.keys()
    if known:
        active = active & (known | channels.keys()) or active
    counts = Counter(channels.get(key) for key in active)
    result = []
    def order(key):
        return (CHANNELS.index(channels[key]) if key in channels else len(CHANNELS), key)

    for i, key in enumerate(sorted(active, key=order), 1):
        ch = channels.get(key)
        label = f'Ch {ch}' if ch and counts[ch] == 1 else f'Station {i}'
        p, q = solved[key]['position'], solved[key]['orientation']
        if len(p) != 3 or len(q) != 4 or not all(map(math.isfinite, p + q)) or not any(q):
            raise ValueError('Invalid station pose. Include a matching room map.')
        result.append(dict(label=label, position=p, orientation=q))
        if station_ids is not None:
            station_ids.append(key)
    floor = next((room[k] for k in ('floorY', 'floor_y') if k in room), None)
    return result, 0. if room.get('floorAligned') else floor


def _capture(path):
    meta = {}
    origin = None
    for kind, value, *_ in recording.open_lhraw(path):
        if kind == 'endpoint' and value.config_json:
            meta[value.serial] = extract.model_fields(value.config_json)
        if kind == 'report':
            if origin is None:
                origin = value
            if value > origin + 1:
                break
    if origin is None:
        raise ValueError(COVERAGE)
    return origin, meta


def _poses(trace, origin):
    rows = defaultdict(list)
    with trace.open('rb') as stream:
        for line in stream:
            if b'"valid"' not in line:
                continue
            row = json.loads(line)
            if 'serial' not in row or 't' not in row:
                continue
            time = (row['t'] if row.get('pt') is None else row['pt']) - origin
            if not math.isfinite(time):
                continue
            state = row.get('state')
            usable = (row['valid'] and state in ('tracking', 'coasting')
                      and row.get('position') and row.get('orientation'))
            # Lost poses may have missing coordinates or a placeholder at
            # the origin. Keep the timestamp without using that geometry.
            pose = (*row['position'], *row['orientation']) if usable else (np.nan,) * 7
            rows[row['serial']].append((time, state == 'tracking', *pose))
    return {key: np.array(values, float) for key, values in rows.items() if len(values) >= 2}


def _sample(rows, grid, *, strict=False):
    """Interpolate gaps for drawing only. Keep missing light orange through the gap."""
    usable = np.isfinite(rows).all(axis=1) & (np.linalg.norm(rows[:, 5:], axis=1) > .5)
    barriers = np.unique(rows[~usable | (rows[:, 1] != 1), 0])
    rows = rows[usable]
    t, index = np.unique(rows[:, 0], return_index=True)
    rows = rows[index]
    if len(t) < 2:
        return None
    right = np.searchsorted(t, grid).clip(1, len(t) - 1)
    left = right - 1
    nearest = np.where(grid - t[left] < t[right] - grid, left, right)
    lit = (np.abs(t[nearest] - grid) < .026) & (rows[nearest, 1] == 1)
    # Never bridge a lost pose, even if a valid row shares its timestamp.
    # An exact sample depends only on itself, not the adjacent interval.
    begin = np.where(grid >= t[right], t[right], np.minimum(grid, t[left]))
    end = np.where(grid <= t[left], t[left], np.maximum(grid, t[right]))
    lit &= np.searchsorted(barriers, begin) == np.searchsorted(barriers, end, side='right')
    if strict:
        # A fitted point depends on both raw interpolation endpoints and
        # every grid sample in the five-tap smoother, even near a dropout.
        good = rows[:, 1] == 1
        lit &= ((grid == t[left]) & good[left]) | ((grid == t[right]) & good[right]) | (
            (grid > t[left]) & (grid < t[right]) & good[left] & good[right] & (t[right] - t[left] <= .052))
        lit = np.convolve(np.pad(lit.astype(int), 2, mode='edge'), np.ones(5), 'valid') == 5
    if not lit.any():
        return None
    p = np.column_stack([np.interp(grid, t, x) for x in rows[:, 2:5].T])
    # Symmetric smoothing on the 60 Hz grid keeps fast gestures in phase.
    weights = np.array([1, 4, 6, 4, 1]) / 16.
    p = np.column_stack([np.convolve(np.pad(x, 2, mode='edge'), weights, 'valid') for x in p.T])
    q = rows[nearest, 5:]
    return p, q / np.linalg.norm(q, axis=1, keepdims=True), lit


def _roles(samples, metadata, bases, floor):
    """Run Walkthrough's placement analysis on the same interval as the panel."""
    step = FPS // 10
    p, q, lit = (np.stack(items, axis=1) for items in zip(*samples.values()))
    default = {'class': '', 'model': '', 'hardware_role': '', 'imu_forward': [0, 0, -1]}
    info = dict(devices=list(samples), metadata=[metadata.get(d, default) for d in samples],
                recording='', documented_floor_y_m=floor, bin_s=step / FPS)
    # Estimate angular energy from consecutive orientations. Raw accelerometer
    # reports are not decoded for video, so leave that evidence neutral.
    delta = np.abs((q[1:] * q[:-1]).sum(axis=2)).clip(0, 1)
    omega = np.degrees(2 * np.arccos(delta)) * FPS
    motion = np.zeros((*lit.shape, 3))
    motion[1:, :, 0] = lit[1:] & lit[:-1]
    motion[1:, :, 2] = omega ** 2 * motion[1:, :, 0]
    data = dict(pos=p[::step], quat=q[::step], kind=lit[::step], motion=motion[::step],
                base_pos=np.array([b['position'] for b in bases]))
    roles = body_roles.analyze(info, data)
    _resolve_pairs(roles['devices'])
    return roles


def _resolve_pairs(roles):
    """Disambiguate competing limb guesses using the whole set of heights.

    Deep crouches can make knee minima look like feet and move both torso
    trackers sideways relative to the head. Require distinct median heights
    and lateral separation before assigning competing roles to pairs.
    """
    def group(parts):
        return sorted((r for r in roles.values() if r['guess'].split()[-1] in parts
                       and r['evidence']['below_head_m'] is not None),
                      key=lambda r: r['evidence']['below_head_m'])

    def pair(rows, part):
        if len(rows) != 2:
            return
        a, b = (row['evidence']['right_m'] for row in rows)
        if a is not None and b is not None and abs(a - b) > .08:
            left, right = rows if a < b else reversed(rows)
            left['guess'], right['guess'] = 'left ' + part, 'right ' + part

    lower = group({'knee', 'foot'})
    if len(lower) == 4:
        heights = [row['evidence']['below_head_m'] for row in lower]
        if heights[2] - heights[1] > .15:
            pair(lower[:2], 'knee')
            pair(lower[2:], 'foot')
    else:
        for part in ('foot', 'knee'):
            pair(group({part}), part)
    upper = group({'elbow', 'chest', 'waist'})
    if len(upper) == 4 and sum(r['guess'].endswith('elbow') for r in upper) > 2:
        heights = [row['evidence']['below_head_m'] for row in upper]
        if heights[1] - heights[0] > .04 and heights[3] - heights[2] > .1:
            upper[0]['guess'], upper[3]['guess'] = 'chest', 'waist'
    pair(group({'elbow'}), 'elbow')


def labels(roles):
    """Reserve each joint once. A duplicate or uncertain device remains visible."""
    names = {}
    unassigned = 0
    for device in sorted(roles, key=lambda d: -roles[d]['confidence']):
        name = roles[device]['guess']
        if name in ('unknown', 'static / not worn', 'knee', 'foot', 'elbow', 'hand') or name in names.values():
            unassigned += 1
            name = f'Tracker {unassigned}'
            print(f'Warning: device without a unique body role. Showing it as {name} without a link.',
                  file=sys.stderr)
        names[device] = name
    return names


def links(names):
    """Connect available joints in each chain, skipping unworn intermediate trackers."""
    bones = []
    chains = [['head', 'chest', 'waist']]
    torso = next((s for s in ('chest', 'waist', 'head') if s in names), '')
    for side in ('left ', 'right '):
        chains.append([torso, side + 'elbow', side + 'hand'])
        chains.append(['waist' if 'waist' in names else torso, side + 'knee', side + 'foot'])
    for chain in chains:
        joints = [names.index(n) for n in chain if n in names]
        bones.extend(zip(joints, joints[1:]))
    return bones


def panel(recording_path, result, start, end, *, overlay=None):
    """Return display-only data, motion positions and the first recording frame."""
    origin, meta = _capture(recording_path)
    with result.stdout.open('rb') as events:
        station_ids = []
        bases, floor = stations(json.loads(result.roommap.read_bytes()), events, station_ids=station_ids)
    rows = _poses(result.trace, origin)
    if not rows:
        raise ValueError('No tracked poses. Check the recording and its room map.')
    first = max(round(start * FPS), math.ceil(min(r[:, 0].min() for r in rows.values()) * FPS))
    stop = min(round(end * FPS), math.floor(max(r[:, 0].max() for r in rows.values()) * FPS) + 1)
    if stop - first < 2 * FPS:
        raise ValueError(COVERAGE)
    grid = np.arange(first, stop) / FPS
    samples = {d: s for d, r in rows.items() if (s := _sample(r, grid, strict=overlay is not None)) is not None}
    if not samples:
        raise ValueError('No tracked devices in the video window. Check the capture time.')
    roles = _roles(samples, meta, bases, floor)
    names = labels(roles['devices'])
    if overlay is not None:
        # Keep identifiers out of the display payload. Only the local optical
        # report reader needs to match them to the same row/column order.
        overlay.update(devices=list(names), station_ids=station_ids, epoch=origin,
                       orientations=np.stack([samples[d][1] for d in names], axis=1))
    print('Devices: ' + ', '.join(names.values()), flush=True)
    print('Stations: ' + ', '.join(b['label'] for b in bases), flush=True)
    tracks = []
    for device, name in names.items():
        p, _, lit = samples[device]
        side = -1 if name.startswith('left ') else int(name.startswith('right '))
        tracks.append(dict(name=name, part=name.split()[-1], side=side, p=p.round(5).ravel().tolist(),
                           flags=''.join(np.where(lit, '0', '1'))))
    positions = np.stack([s[0] for s in samples.values()])
    floor = roles['floor']['y_m']
    if floor is None:
        floor = float(np.min(positions[:, :, 1]))
    payload = dict(rate=FPS, frames=len(grid), floor=floor, tracks=tracks,
                   stations=bases, links=links(list(names.values())))
    return payload, positions, first
