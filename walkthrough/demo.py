"""Generate a fictional five-minute session and run the normal report pipeline."""

import gzip
import json
from pathlib import Path
from tempfile import gettempdir

import numpy as np

from . import anonymize, battery, catalog, cli, jumps, light_planes, occlusion_map, replay
from . import safe_tree, saved
from .safe_tree import TemporaryFolder
from .extract import ChannelLight, SOB_PERIOD_TICKS
from .report import angle, quat_to_matrix, wrap, write_page


LABEL = 'Synthetic demo session'
BIN_S = .1
DURATION_S = 300
FROZEN_S = 191.5, 192.7  # the driver uses no light for the right foot in this time, holds it still, and then it jumps
JUMPED_M = .23
BLOCK_LOW = np.array([-2.55, 0., -2.99])
BLOCK_HIGH = np.array([-1.61, 2.30, -2.45])
BODY_TABLE_CSS = '''
body{max-width:1440px}
@media(min-width:1100px){th{white-space:normal}th,td{padding:6px}}
'''


def _body(t):
    route = 2 * np.pi * t / 60
    x = 1.88 * np.sin(2 * route) + .29 * np.sin(5 * route)
    z = 1.51 * np.sin(3 * route + .42) + .27 * np.cos(4 * route)
    yaw = angle(np.column_stack((np.gradient(x), np.gradient(z)))) + .16 * np.sin(2 * route)
    forward = np.column_stack((np.sin(yaw), np.zeros_like(t), -np.cos(yaw)))
    right = np.column_stack((np.cos(yaw), np.zeros_like(t), np.sin(yaw)))
    root = np.column_stack((x, np.zeros_like(t), z))
    gait = 2 * np.pi * (.98 * t + .13 * np.sin(route))
    bob = .028 * np.cos(2 * gait)
    reach = (.5 + .5 * np.sin(7 * route)) ** 3
    positions, pitches, yaws = [], [], []

    def joint(lateral, ahead, height, pitch=0):
        p = root + np.broadcast_to(lateral, t.shape)[:, None] * right
        p += np.broadcast_to(ahead, t.shape)[:, None] * forward
        p[:, 1] = height
        positions.append(p)
        pitches.append(np.broadcast_to(pitch, t.shape))
        yaws.append(yaw)

    joint(0., .018, 1.68 + bob, .08 * np.sin(4 * route))
    for side in (-1, 1):
        arm = side * np.sin(gait)
        joint(side * (.49 + .09 * reach), .16 + .24 * arm + .18 * reach,
              1.10 + .12 * arm + .32 * reach + bob, .66 * arm + .6 * reach)
    joint(.018, -.09, 1.06 + bob * .70)
    joint(-.014, .09, 1.34 + bob * .85)
    for side in (-1, 1):
        arm = side * np.sin(gait)
        joint(side * (.40 + .07 * reach), -.048 + .19 * arm + .12 * reach,
              1.25 + .10 * arm + .15 * reach + bob, .52 * arm)
    for side in (-1, 1):
        stride = -side * np.sin(gait)
        lift = np.maximum(0, side * np.cos(gait))
        joint(side * .13, .05 + .17 * stride, .48 + .15 * lift + bob, .43 * stride)
    for side in (-1, 1):
        stride = -side * np.sin(gait)
        lift = np.maximum(0, side * np.cos(gait))
        joint(side * .14, .03 + .26 * stride, .056 + .19 * lift, .51 * stride)

    # Compose yaw about +Y (toward local -Z) with pitch about +X.
    heading = -np.column_stack(yaws) / 2
    tilt = np.column_stack(pitches) / 2
    c, s, cp, sp = np.cos(heading), np.sin(heading), np.cos(tilt), np.sin(tilt)
    quat = np.stack((c * cp, c * sp, s * cp, -s * sp), axis=-1)
    pos = np.stack(positions, axis=1)
    accel = np.gradient(np.gradient(pos, BIN_S, axis=0), BIN_S, axis=0) / 9.81
    accel[..., 1] += 1
    dq = np.abs((quat[1:] * quat[:-1]).sum(axis=-1)).clip(0, 1)
    gyro = np.degrees(2 * np.arccos(dq)) / BIN_S
    return pos, quat, np.abs(np.linalg.norm(accel, axis=-1) - 1), np.vstack((gyro[:1], gyro))


def _station_rotations(bases):
    forward = np.array([0., 1.02, 0.]) - bases
    forward /= np.linalg.norm(forward, axis=1, keepdims=True)
    right = np.cross(forward, [0., 1., 0.])
    right /= np.linalg.norm(right, axis=1, keepdims=True)
    return np.stack((right, np.cross(right, forward), -forward), axis=-1)


def _blocked(base, pos):
    """Intersect station-to-device segments with the fictional opaque cabinet."""
    delta = pos - base
    moving = np.abs(delta) > 1e-9
    within = (BLOCK_LOW <= base) & (base <= BLOCK_HIGH)
    first = np.divide(BLOCK_LOW - base, delta, out=np.full_like(delta, -np.inf), where=moving)
    last = np.divide(BLOCK_HIGH - base, delta, out=np.full_like(delta, np.inf), where=moving)
    return ((moving | within).all(axis=-1)
            & (np.maximum(0., np.minimum(first, last).max(axis=-1))
               <= np.minimum(1., np.maximum(first, last).min(axis=-1))))


def _radio(path, t, pos, devices):
    # Two independent radios, with one room-local interference source and a
    # smaller obstruction term from the projected distance behind the body.
    receivers = ('OHDG-ABCDEF01', 'OHDG-11223344')
    indices = np.arange(len(devices) - 1)
    links = [(receivers[i % 2], i // 2) for i in range(len(indices))]
    delta = pos[:, 1:, :][:, :, [0, 2]] - [1.24, -.81]
    hotspot = np.exp(-.5 * ((delta / [.53, .43]) ** 2).sum(axis=-1))
    offset = pos[:, 1:, :][:, :, [0, 2]] - pos[:, :1, :][:, :, [0, 2]]
    bearing = angle(offset)
    receiver_direction = np.where(indices % 2 == 0, -1.15, 1.85)
    body = np.maximum(0., np.cos(wrap(bearing - receiver_direction - np.pi))) ** 2
    drift = .003 * (1 + np.sin(t[:, None] / 7 + indices))
    rates = .004 + drift + .027 * body + np.where(indices % 2 == 0, .29, .17) * hotspot
    missing = np.zeros(pos.shape[:2], dtype=np.uint32)
    missing[:, 1:] = np.rint(100 * rates)
    received = np.zeros_like(missing)
    received[:, 1:] = 100 - missing[:, 1:]
    events = [dict(t=90., event=f'{device}: connected on Doorman Dongle {receiver} slot {slot}')
              for device, (receiver, slot) in zip(devices[1:], links)]
    for at in range(30, DURATION_S + 1, 30):
        window = (t >= at - 30) & (t < at)
        for receiver in receivers:
            fields = []
            for i, (name, slot) in enumerate(links):
                if name == receiver:
                    loss = 100 * rates[window, i].mean()
                    rssi = round(-48 - 1.6 * loss)
                    fields.append(f'slot {slot}: loss {loss:.2f}%, 18 kB/s, drops {loss * 2:.2f}/s, '
                                  f'rssi {rssi}/{rssi - 3} dBm')
            events.append(dict(t=100. + at, event=f'Doorman Dongle {receiver} link (30 s): ' + '; '.join(fields)))
    path.write_bytes(gzip.compress(''.join(json.dumps(row) + '\n' for row in events).encode(), mtime=0))
    return links, received, missing


def _reflection_input(path, bases, stations, pos):
    # Reflect one emitter in the plane of a fictional panel, then intersect
    # emitter-image-to-device rays with the panel. Supply samples, never a fit.
    plane_x = 2.84
    image = bases[1].copy()
    image[0] = 2 * plane_x - image[0]
    devices = pos[::20, :, :].reshape(-1, 3)
    fraction = (plane_x - image[0]) / (devices[:, 0] - image[0])
    points = image + fraction[:, None] * (devices - image)
    keep = ((fraction > 0) & (fraction < 1) & (points[:, 1] > .55) & (points[:, 1] < 2.25)
            & (points[:, 2] > -1.75) & (points[:, 2] < 1.55))
    data = {'bases': [{'serial': name, 'position': p.tolist()} for name, p in zip(stations, bases)],
            'surfaces': [{'points_sample': points[keep].round(4).tolist()}]}
    path.write_text(json.dumps(data), encoding='utf-8')


def _jump_path(t, foot, *, until=0.):
    """Plant a freeze and the jump after it in replay rows around that time. The real rule has to find them.

    The foot stands still where it lands and then walks on, so the picture of the jump ends at the size in its headline."""
    start, stop = FROZEN_S
    # Keep walking from the landing through the end of the player's longer view.
    ticks = np.arange(round(100 * (start - 4)), round(100 * max(stop + 3, until))) / 100
    place = np.column_stack([np.interp(ticks, t, axis) for axis in foot.T])
    speed = np.gradient(place, .01, axis=0)
    frozen = (ticks >= start) & (ticks < stop)
    held = place[np.argmax(frozen)]
    after = ticks >= stop
    since = ticks[after, None] - stop
    walk = place[after] - place[np.argmax(after)]
    way = (place[np.argmax(after)] - held) * [1, 0, 1]
    way *= JUMPED_M / np.linalg.norm(way)
    # The driver glides to the right place in a few poses.
    place[after] = held + way*np.clip(since / .06, 0, 1) + walk*np.clip(since - .6, 0, 1)
    place[frozen], speed[frozen] = held, 0
    speed[after] = np.gradient(walk*np.clip(since - .6, 0, 1), .01, axis=0)
    return ticks, place, speed, frozen


def _jump(info, t, foot):
    ticks, place, speed, frozen = _jump_path(t, foot)
    watch = jumps.Watch()
    for at, dark, p, v in zip(ticks, frozen, place.tolist(), speed.tolist()):
        at += info['capture_start']
        watch.row(info['devices'][-1], at, 'coasting' if dark else 'tracking', True, at, p, v)
    return watch.result(info['capture_start'])


def _diagnostics(root, info, t, seen, kind):
    """Plant a loss and a separate phase pattern. Run both through the real classifiers."""
    control, foot = info['devices'][-2:]
    info['metadata'][-2]['confirmed_role'] = 'left foot'
    info['metadata'][-2]['demo_control'] = True
    info['metadata'][-1]['confirmed_role'] = 'right foot'
    start = info['capture_start']
    during = (t >= 120) & (t < 124)
    kind[during, -1] = 0
    seen[during, -2:, 0] = 4
    states = [[start, device, 'tracking'] for device in info['devices']]
    states.extend([[start + 120, foot, 'lost'], [start + 124, foot, 'tracking'],
                   [start + FROZEN_S[0], foot, 'coasting'], [start + FROZEN_S[1], foot, 'tracking']])
    # Match the two-sensor sweep counts on channel one. Both feet have enough
    # timed pairs. Only the right foot frequently repeats a sensor in one half.
    channels = {}
    for i, device in [(-2, control), (-1, foot)]:
        light = channels[device, 0] = ChannelLight(0, light_planes.Phases())
        for rev in range(int(seen[:, i, 0].sum())):
            light.beam(rev * light.nominal, 0)
            # Alternate halves for the control. Its occasional repeat stays
            # close to the first hit instead of forming a second peak there.
            first = .105 if device == foot else .135 + .5 * (rev % 2)
            second = .435 if device == foot else first + .01
            light.hit((rev + first) * light.nominal, 0, 0)
            light.hit((rev + second) * light.nominal, 1, 0)
            if rev % (2 if device == foot else 16) == 0:
                light.hit((rev + second) * light.nominal, 0, 0)
    planes = light_planes.summarize(channels, {1: info['stations'][0]})
    station = info['stations'][0][4:]
    stdout = root / 'demo-events.jsonl'
    events = [(119.7, f'reacquiring on {station}'), (123.9, f'REACQUIRED base {station}')]
    stdout.write_text(''.join(json.dumps(dict(t=start+at, serial=foot, event=event)) + '\n'
                              for at, event in events), encoding='utf-8')
    log = root / 'demo-log.txt'
    log.write_text(
        f'2000-01-01 00:00:01 {control}: coasting -> tracking\n'
        f'2000-01-01 00:00:02 {foot}: coasting -> tracking\n'
        f'2000-01-01 00:00:10 {foot}: coasting -> lost\n'
        f'2000-01-01 00:00:11 {foot}: base {station}: 8 well-lit frames rejected in a row '
        '(too few sensor rows, 2 sensor rows)\n'
        f'2000-01-01 00:00:13 {foot}: light diagnostics (1 s): 50 frames, 5 used, 45 not used otherwise\n'
        f'2000-01-01 00:00:15 {foot}: lost -> tracking\n', encoding='utf-8')
    return states, planes, stdout, log


def _battery(devices):
    """Fictional charge reports, one every ten seconds: five trackers on power packs, the rest on their own battery.
    The headset reports none, like a real one."""
    log = battery.Log()
    for i, device in enumerate(devices[1:]):
        powered = 2 <= i < 7
        for t in range(3, DURATION_S, 10):
            log.add(device, t, 0x80 | 100 if powered else 88 - 7 * i % 40 - (t > 60) - (t > 270))
    return log.devices


def _make_inputs(root):
    t = np.arange(round(DURATION_S / BIN_S)) * BIN_S
    pos, quat, accel, gyro = _body(t)
    shape = pos.shape[:2]
    # These invented raw IDs are temporary parser inputs. Public reports use labels.
    devices = [f'LHR-{0xDE100000 + i:08X}' for i in range(shape[1])]
    stations = ['LHB-ABCDEF01', 'LHB-11223344', 'LHB-12345678', 'LHB-DEADBEEF']
    channels = [1, 4, 9, 13]
    bases = np.array([[-2.93, 2.43, -3.28], [2.58, 2.59, -2.84],
                      [2.74, 2.28, 2.36], [-2.74, 2.53, 2.63]])
    rotations = _station_rotations(bases)
    driver = root / 'demo.driver.jsonl.gz'
    links, received, missing = _radio(driver, t, pos, devices)
    models = ['Demo headset', 'Demo wand', 'Demo wand', *(['Demo puck'] * 8)]
    metadata = [{'model': model, 'class': 'hmd' if i == 0 else 'controller' if i <= 2 else 'tracker',
                 'hardware_role': {1: 'left', 2: 'right'}.get(i, ''),
                 'imu_forward': [0., 0., -1.],
                 'endpoints': [['wired', 0, 0]] if i == 0 else [['doorman', (i - 1) % 2, links[i - 1][1]]]}
                for i, model in enumerate(models)]
    info = {'recording': LABEL, 'capture_start': 100., 'bin_s': BIN_S, 'devices': devices,
            'stations': stations, 'channels': channels, 'documented_floor_y_m': 0., 'metadata': metadata}
    # Four sensors per face of a small wearable housing. The normal arrays are
    # also the calibration inputs consulted by the existing coverage analyzer.
    normals = np.repeat(np.vstack((np.eye(3), -np.eye(3))), 4, axis=0)
    sensors = normals * .037
    for i, n in enumerate(normals):
        other = np.flatnonzero(n == 0)
        sensors[i, other] = [.017 * (1 if i & bit else -1) for bit in (1, 2)]
    seen = np.zeros((*shape, len(bases)), dtype=np.uint16)
    for b, (base, rotation, channel) in enumerate(zip(bases, rotations, channels)):
        rate = 2 * 48e6 / SOB_PERIOD_TICKS[channel - 1]
        sweeps = np.diff(np.floor(np.arange(len(t) + 1) * BIN_S * rate)).astype(int)
        blocked = _blocked(base, pos)
        for i in range(shape[1]):
            facing = occlusion_map.reaches_base(pos[:, i], quat[:, i], normals, sensors, base, rotation, 3)
            body = occlusion_map.capsule_blocked(base, pos[:, i], pos[:, 0], 0.) if i else False
            visible = facing & ~blocked[:, i] & ~np.asarray(body)
            seen[:, i, b] = np.where(visible, sweeps - ((np.arange(len(t)) + i + b) % 19 == 0), 0)
    cache = root / 'demo.npz'
    counts = np.where(received > 0, received, 100)
    motion = np.stack((counts, counts * accel**2, counts * gyro**2), axis=-1)
    kind = np.ones(shape, np.uint8)
    # Wireless rates were generated along the full simulated route. Keep those
    # positions independent of the dropout planted in the replay below.
    route = root / 'demo-route.npz'
    samples = dict(pos=pos, quat=quat, motion=motion, received=received, missing=missing,
                   unplaced=np.zeros_like(missing), base_pos=bases)
    np.savez_compressed(route, info=json.dumps(dict(info, demo_route=True)), kind=kind, **samples)
    states, planes, stdout, log = _diagnostics(root, info, t, seen, kind)
    np.savez_compressed(cache, info=json.dumps(info), kind=kind, **samples,
                        states=json.dumps(states), jumps=json.dumps(_jump(info, t, pos[:, -1])),
                        light_planes=json.dumps(planes), battery=json.dumps(_battery(devices)),
                        seen=seen, beams=(seen > 0).astype(np.uint16) * 6, base_rot=rotations,
                        normals=np.tile(normals, (shape[1], 1, 1)), points=np.tile(sensors, (shape[1], 1, 1)))
    reflections = root / 'demo-reflections.json'
    _reflection_input(reflections, bases, stations, pos)
    return cache, driver, reflections, stdout, log, route


def fit_body_table(folder):
    page = folder / 'body_roles.html'
    html = page.read_text(encoding='utf-8')
    session = json.loads((folder / 'body_roles.json').read_bytes())['session_id']
    write_page(page, html.replace('</style>', BODY_TABLE_CSS + '</style>', 1), session)


_INPUTS = saved.DEMO_FILES


def run(out, on_progress=None, cancel=None, *, scratch_dir=None, no_cache=False, cache_root=None, read_motion=None):
    """Generate the synthetic session without a recording or replay executable."""
    def stage(label, fraction):
        replay.check_cancel(cancel)
        if on_progress is not None:
            on_progress(label, fraction)
        replay.check_cancel(cancel)

    out = replay._scratch_location(out)
    saved.check_output(out, cache_root)
    catalog.check_report_folder(out, require_empty=True)
    cli._check_output(out)
    parent = replay._scratch_location(gettempdir() if scratch_dir is None else scratch_dir)
    parent.mkdir(parents=True, exist_ok=True)
    stage('Generating synthetic tracking data', .05)
    # Also reached from the anonymous MCP server and the app: a cleanup note never names the folder.
    with TemporaryFolder(prefix='walkthrough-demo-', dir=parent) as temporary:
        scratch = Path(temporary)
        pages = safe_tree.make_dir(scratch / 'pages')
        root = cache_root or saved.location()
        identity = saved.key('demo', LABEL, BIN_S, DURATION_S, FROZEN_S, 'battery')
        hit = None if no_cache else saved.restore(root, identity, _INPUTS, scratch, cancel)
        if hit:
            stage('Using saved analysis', .55)
            cache, radio, reflections, stdout, log, route = (hit / name for name in _INPUTS)
        else:
            cache, radio, reflections, stdout, log, route = _make_inputs(scratch)
        mapping = cli._render_reports(cache, pages, radio, reflections, stage, stdout=stdout,
                                      current_log=log, demo_route=route)
        anonymize.apply(pages, mapping, shared_recording=LABEL)
        fit_body_table(pages)
        if not no_cache and not hit:
            saved.save(root, identity, scratch, _INPUTS, cancel)
        motion = None
        if read_motion:
            motion = read_motion(cache, None, mapping, json.loads((pages / 'timeline.json').read_bytes()), cancel)
        stage('Writing reports', .98)
        catalog.check_report_folder(out, require_empty=True)
        cli._publish(pages, out)
    if on_progress is not None:
        on_progress('Reports ready', 1.)
    return cli.RunResult(out, out / 'index.html', None, synthetic=True, motion=motion)
