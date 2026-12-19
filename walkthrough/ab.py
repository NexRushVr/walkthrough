"""Compare app-visible poses across drivers. Only the recorder needs OpenVR."""
import csv
import math
import os
from pathlib import Path
import re
import time

import numpy as np

from . import anonymize
from .replay import local_path, open_text

CLASS_NAMES = {1: 'hmd', 2: 'controller', 3: 'tracker'}
MIN_HZ = 200
COLUMNS = 't serial class valid result x y z qw qx qy qz'.split()


def _quat_from_m34(m):
    r00, r01, r02 = m[0][0], m[0][1], m[0][2]
    r10, r11, r12 = m[1][0], m[1][1], m[1][2]
    r20, r21, r22 = m[2][0], m[2][1], m[2][2]
    tr = r00 + r11 + r22
    if tr > 0:
        s = math.sqrt(tr + 1.0) * 2
        w, x, y, z = 0.25 * s, (r21 - r12) / s, (r02 - r20) / s, (r10 - r01) / s
    elif r00 > r11 and r00 > r22:
        s = math.sqrt(1.0 + r00 - r11 - r22) * 2
        w, x, y, z = (r21 - r12) / s, 0.25 * s, (r01 + r10) / s, (r02 + r20) / s
    elif r11 > r22:
        s = math.sqrt(1.0 + r11 - r00 - r22) * 2
        w, x, y, z = (r02 - r20) / s, (r01 + r10) / s, 0.25 * s, (r12 + r21) / s
    else:
        s = math.sqrt(1.0 + r22 - r00 - r11) * 2
        w, x, y, z = (r10 - r01) / s, (r02 + r20) / s, (r12 + r21) / s, 0.25 * s
    return w, x, y, z


def rate_warning(hz):
    return '  WARNING below 200 Hz. Glitch counts cannot be compared with faster runs.' if hz < MIN_HZ else ''


def record(args):
    if not all(math.isfinite(x) and x > 0 for x in (args.seconds, args.hz)):
        raise ValueError('--seconds and --hz must be positive finite numbers.')
    if not re.fullmatch(r'[A-Za-z0-9_-]+', args.label) or (args.anonymize and anonymize.SERIAL.search(args.label)):
        raise ValueError('Use a generic --label with letters, numbers, underscores or hyphens.')
    path = local_path(args.dir) / (args.label + '.csv')
    if path.exists():
        raise FileExistsError('This run exists. Choose a new --label.')
    try:
        import openvr
    except (ImportError, OSError) as error:
        raise RuntimeError('ab record requires openvr. Install the optional walkthrough[ab] extra.') from error
    try:
        openvr.init(openvr.VRApplication_Background)
    except openvr.OpenVRError as error:
        raise RuntimeError('SteamVR is unavailable. Start SteamVR before recording.') from error
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open('x', encoding='utf-8', newline='') as output:
            writer = csv.writer(output)
            writer.writerow(COLUMNS)
            target = 'a CSV file' if args.anonymize else path.name
            print(f'Recording {args.seconds:g} s at {args.hz:g} Hz to {target} (Ctrl+C stops early)')
            poll(openvr, args, writer)
    finally:
        openvr.shutdown()


def poll(openvr, args, writer):
    vr = openvr.VRSystem()
    names = {}
    labels = {}
    period = 1.0 / args.hz
    buf = (openvr.TrackedDevicePose_t * openvr.k_unMaxTrackedDeviceCount)()
    n_polls = 0
    timer = None
    if os.name == 'nt':
        # Python 3.10 can otherwise sleep in 8-16 ms steps on Windows.
        import ctypes
        if ctypes.windll.winmm.timeBeginPeriod(1) == 0:
            timer = ctypes.windll.winmm
    try:
        start = nxt = time.perf_counter()
        while (now := time.perf_counter()) < start + args.seconds:
            poses = vr.getDeviceToAbsoluteTrackingPose(openvr.TrackingUniverseStanding, 0, buf)
            for i, pose in enumerate(poses):
                if i not in names:
                    if not pose.bDeviceIsConnected:
                        continue
                    cls = vr.getTrackedDeviceClass(i)
                    if cls not in CLASS_NAMES:
                        continue
                    try:
                        serial = vr.getStringTrackedDeviceProperty(i, openvr.Prop_SerialNumber_String)
                    except openvr.OpenVRError:
                        serial = f'dev{i}'
                    if args.anonymize:
                        labels = anonymize.device_labels([*labels, serial])
                        serial = labels[serial]
                    names[i] = serial, CLASS_NAMES[cls]
                # Keep polling known devices through disconnects so lost time counts.
                valid = pose.bDeviceIsConnected and pose.bPoseIsValid
                m = pose.mDeviceToAbsoluteTracking.m
                q = _quat_from_m34(m) if valid else (1., 0., 0., 0.)
                writer.writerow([f'{now-start:.5f}', *names[i], int(valid), int(pose.eTrackingResult),
                                 *(f'{m[j][3]:.6f}' for j in range(3)), *(f'{x:.7f}' for x in q)])
            n_polls += 1
            nxt += period
            delay = nxt - time.perf_counter()
            if delay <= 0:
                nxt = time.perf_counter()
            else:
                if delay > .002:
                    time.sleep(delay - .0015)
                while time.perf_counter() < nxt:
                    pass
    except KeyboardInterrupt:
        print('Stopped early.')
    finally:
        if timer is not None:
            timer.timeEndPeriod(1)
    duration = time.perf_counter() - start
    hz = n_polls / duration if duration else 0
    print(f'{n_polls} polls in {duration:.1f} s ({hz:.1f} Hz){rate_warning(hz)}')
    print('Devices recorded: ' + (', '.join(f'{s} ({c})' for s, c in names.values()) or 'none'))


RUNNING_OK = 200


def load(path):
    rows = {}
    with open_text(Path(path)) as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != COLUMNS:
            raise ValueError('Expected an ab record CSV header.')
        for r in reader:
            if None in r or None in r.values():
                raise ValueError('Incomplete A/B CSV row.')
            rows.setdefault((r['serial'], r['class']), []).append(r)
    if not rows:
        raise ValueError('The run contains no devices.')
    out = {}
    for key, rs in rows.items():
        out[key] = {
            't': np.array([float(r['t']) for r in rs]),
            'ok': np.array([r['valid'] == '1' and int(r['result']) == RUNNING_OK for r in rs]),
            'p': np.array([[float(r['x']), float(r['y']), float(r['z'])] for r in rs]),
            'q': np.array([[float(r['qw']), float(r['qx']), float(r['qy']), float(r['qz'])] for r in rs]),
        }
        d = out[key]
        if not all(np.isfinite(a).all() for a in d.values()) or np.any(np.diff(d['t']) <= 0):
            raise ValueError('Expected finite poses and increasing timestamps per device.')
    return out


def _qangle(a, b):
    d = np.abs(np.sum(a * b, axis=-1)).clip(0, 1)
    return np.degrees(2 * np.arccos(d))


def _qmul(a, b):
    w1, x1, y1, z1 = a.T
    w2, x2, y2, z2 = b.T
    return np.stack([w1 * w2 - x1 * x2 - y1 * y2 - z1 * z2, w1 * x2 + x1 * w2 + y1 * z2 - z1 * y2,
                     w1 * y2 - x1 * z2 + y1 * w2 + z1 * x2, w1 * z2 + x1 * y2 - y1 * x2 + z1 * w2], axis=-1)


def _qconj(a):
    return a * np.array([1, -1, -1, -1])


def motion_metrics(d):
    t, ok, p, q = d['t'], d['ok'], d['p'], d['q']
    dur_min = max((t[-1] - t[0]) / 60.0, 1e-9)
    tracked = 100.0 * ok.mean()
    not_ok_events = int(np.sum(ok[:-1] & ~ok[1:]))
    # fresh samples only: polling faster than the driver repeats the same pose
    sel = ok.copy()
    sel[1:] &= np.any(p[1:] != p[:-1], axis=1) | np.any(q[1:] != q[:-1], axis=1)
    idx = np.flatnonzero(sel)
    out = {'tracked %': tracked, 'not-ok events': not_ok_events}
    unavailable = dict.fromkeys(('pos>1cm/min', 'pos>2cm/min', 'pos>5cm/min', 'rot>5deg/min'), float('nan'))
    if len(idx) < 3:
        return out | unavailable
    ti = t[idx]
    dt = np.diff(ti)
    med = np.median(dt)
    # triples with even spacing and no gap (a gap is not a glitch; it is counted by tracked %)
    good = (dt[1:] < 3 * med) & (dt[:-1] < 3 * med) & (np.abs(dt[1:] - dt[:-1]) < 0.5 * med + 1e-4)
    i0, i1, i2 = idx[:-2][good], idx[1:-1][good], idx[2:][good]
    # Even a single invalid poll breaks a prediction triple.
    bad = np.cumsum(~ok)
    keep = bad[i0] == bad[i2]
    i0, i1, i2 = i0[keep], i1[keep], i2[keep]
    if not len(i2):
        return out | unavailable
    pred = 2 * p[i1] - p[i0]
    err = np.linalg.norm(p[i2] - pred, axis=1)
    # rotation: compare step i1->i2 with step i0->i1
    s1 = _qmul(q[i1], _qconj(q[i0]))
    qpred = _qmul(s1, q[i1])
    rerr = _qangle(q[i2], qpred)

    def events(flag):
        # One spike affects three predictions. Filtering can make flags on
        # opposite sides of a dropout adjacent, so use the original polls.
        polls = i2[flag]
        if not len(polls):
            return 0
        # Allow 1 ns for subtraction roundoff at exactly four intervals.
        separate = (np.diff(t[polls]) >= 4 * med - 1e-9) | (np.diff(bad[polls]) > 0)
        return int(1 + np.sum(separate))

    return out | {
        'pos>1cm/min': events(err > 0.01) / dur_min,
        'pos>2cm/min': events(err > 0.02) / dur_min,
        'pos>5cm/min': events(err > 0.05) / dur_min,
        'rot>5deg/min': events(rerr > 5.0) / dur_min,
    }


def still_metrics(d):
    ok = d['ok']
    p, q = d['p'][ok], d['q'][ok]
    if len(p) < 10:
        return {'tracked %': 100.0 * ok.mean()}
    dist = np.linalg.norm(p - np.median(p, axis=0), axis=1) * 1000.0
    qm = q[len(q) // 2]
    ang = _qangle(q, np.broadcast_to(qm, q.shape))
    return {'tracked %': 100.0 * ok.mean(), 'pos RMS mm': float(np.sqrt(np.mean(dist ** 2))),
            'pos p99 mm': float(np.percentile(dist, 99)), 'pos max mm': float(dist.max()),
            'rot RMS deg': float(np.sqrt(np.mean(ang ** 2)))}


def compare(args):
    runs = [(f'Run {i}' if args.anonymize else Path(f).stem, load(local_path(f)))
            for i, f in enumerate(args.files, 1)]
    for name, devices in runs:
        t = np.unique(np.concatenate([d['t'] for d in devices.values()]))
        duration = t[-1] - t[0]
        hz = (len(t) - 1) / duration if duration else 0.
        print(f'{name}: {duration:.1f} s, polled at {hz:.1f} Hz, devices {len(devices)}{rate_warning(hz)}')
    fn = still_metrics if args.still else motion_metrics
    devices = sorted({key for _, run in runs for key in run}, key=lambda key: (key[1], key[0]))
    labels = anonymize.device_labels(dev[0] for dev in devices) if args.anonymize else {}
    for dev in devices:
        kind = dev[1] if not args.anonymize or dev[1] in CLASS_NAMES.values() else 'unknown'
        print(f'\n{kind} {labels.get(dev[0], dev[0])}')
        cols = None
        for name, run in runs:
            if dev not in run:
                print(f'  {name:<28} (not in this run)')
                continue
            metrics = fn(run[dev])
            if cols != list(metrics):
                cols = list(metrics)
                print(' ' * 30 + ''.join(f'{c:>15}' for c in cols))
            print(f'  {name:<28}' + ''.join(f'{v:>15.2f}' if isinstance(v, float) else f'{v:>15}'
                                            for v in metrics.values()))


def add_command(commands):
    parser = commands.add_parser('ab', help='record or compare driver-neutral OpenVR poses')
    sub = parser.add_subparsers(dest='mode', required=True)
    r = sub.add_parser('record', help='poll an already running SteamVR session')
    r.add_argument('--label', required=True, help='run name, e.g. stock-motion-1')
    r.add_argument('--seconds', type=float, default=180)
    r.add_argument('--hz', type=float, default=250)
    r.add_argument('--dir', default='runs')
    r.add_argument('--anonymize', action='store_true', help='use session-local labels in the CSV')
    r.set_defaults(action=record)
    c = sub.add_parser('compare', help='score one or more recorded CSV files')
    c.add_argument('files', nargs='+')
    c.add_argument('--still', action='store_true', help='report jitter for stationary devices')
    c.add_argument('--anonymize', action='store_true', help='hide file names and device serials in the table')
    c.set_defaults(action=compare)
