"""Build the analysis cache from the existing placement extractor and session-report rules."""
import argparse
import array
import bisect
import collections
from collections import defaultdict
from contextlib import AbstractContextManager, contextmanager
from functools import partial
import gzip
import hashlib
import json
import math
from pathlib import Path
import re
import signal
import sys
from tempfile import TemporaryFile
import threading
import zlib

import numpy as np

from . import battery, capture_scan, gaps, jumps, light_planes, recalibration, recording as lhraw, room_origin
from .light_batch import BEAM, Light, Rotor
from .report import load, lower_priority, quat_to_matrix
from .replay import (UNREADABLE, ReplayResult, check_cancel, check_row, file_signature, interruptible, open_text,
                     worker_cancel)

BIN = 0.1
SOB_PERIOD_TICKS = [959000, 957000, 953000, 949000, 947000, 943000, 941000, 939000, 937000, 929000, 919000,
                    911000, 907000, 901000, 893000, 887000]
FRESH_LIGHT_S = 0.2
MAX_INTERP_GAP_S = 4.0


def slerp(q0, q1, f):
    """Row-wise slerp between unit quaternions q0, q1 (N x 4) at fractions f (N)."""
    q0 = q0 / np.linalg.norm(q0, axis=-1, keepdims=True)
    q1 = q1 / np.linalg.norm(q1, axis=-1, keepdims=True)
    d = np.sum(q0 * q1, axis=-1)
    q1 = np.where(d[:, None] < 0, -q1, q1)
    d = np.abs(d)
    th = np.arccos(np.clip(d, -1, 1))
    s = np.sin(th)
    small = s < 1e-6
    a = np.where(small, 1 - f, np.sin((1 - f) * th) / np.where(small, 1, s))
    b = np.where(small, f, np.sin(f * th) / np.where(small, 1, s))
    q = a[:, None] * q0 + b[:, None] * q1
    return q / np.linalg.norm(q, axis=-1, keepdims=True)


def imu_frame_model(config_json):
    """(points N x 3, normals N x 3, hw_channel_of_index list) in the IMU frame, exactly as
    TrackedObjectModel::FromJson + InImuFrame (openhouse src/tracking/tracked_object.cpp)."""
    j = json.loads(config_json)
    lc = j['lighthouse_config']
    pts = np.array(lc['modelPoints'], float)
    nrm = np.array(lc['modelNormals'], float)
    cmap = lc.get('channelMap', list(range(len(pts))))
    imu = j.get('imu', j)
    if 'trackref_from_imu' in j:
        p = j['trackref_from_imu']
        q = np.array([p[3], p[0], p[1], p[2]], float)
        t = np.array(p[4:7], float)
        Rq = quat_to_matrix(q)
    else:
        x = np.array(imu.get('plus_x', [1, 0, 0]), float)
        z = np.array(imu.get('plus_z', [0, 0, 1]), float)
        t = np.array(imu.get('position', [0, 0, 0]), float)
        x = x / np.linalg.norm(x)
        z = z / np.linalg.norm(z)
        c1 = np.cross(z, x)
        c1 /= np.linalg.norm(c1)
        c2 = np.cross(x, c1)
        c2 /= np.linalg.norm(c2)
        Rq = np.stack([x, c1, c2], axis=1)      # objectFromImu rotation
    # InImuFrame: p' = R^T (p - t), n' = R^T n
    pi = (pts - t) @ Rq
    ni = nrm @ Rq
    ni /= np.linalg.norm(ni, axis=1, keepdims=True)
    model = j.get('model_number') or j.get('model_name') or ''
    return pi, ni, list(cmap), model


def poses_on_bins(tr, nbins, binw):
    """Pose at each bin centre from light-fresh trace rows; gaps up to MAX_INTERP_GAP_S are bridged by
    interpolation (the replay's own output freezes in gaps, which would be wrong for geometry)."""
    pos = np.zeros((nbins, 3), np.float32)
    quat = np.zeros((nbins, 4), np.float32)
    quat[:, 0] = 1
    kind = np.zeros(nbins, np.uint8)
    t, fresh, p, q = tr
    if len(t) == 0 or not fresh.any():
        return pos, quat, kind
    tf, pf, qf = t[fresh], p[fresh], q[fresh]
    tc = (np.arange(nbins) + 0.5) * binw
    i = np.searchsorted(tf, tc)
    lo = np.clip(i - 1, 0, len(tf) - 1)
    hi = np.clip(i, 0, len(tf) - 1)
    dlo = tc - tf[lo]
    dhi = tf[hi] - tc
    near = np.where(np.abs(dlo) <= np.abs(dhi), lo, hi)
    dnear = np.abs(tc - tf[near])
    direct = dnear <= 0.03
    span = tf[hi] - tf[lo]
    bridge = (~direct) & (i > 0) & (i < len(tf)) & (span <= MAX_INTERP_GAP_S) & (span > 0)
    pos[direct] = pf[near[direct]]
    quat[direct] = qf[near[direct]]
    kind[direct] = 1
    if bridge.any():
        fr = np.clip(dlo[bridge] / span[bridge], 0, 1)
        pos[bridge] = pf[lo[bridge]] + (pf[hi[bridge]] - pf[lo[bridge]]) * fr[:, None]
        quat[bridge] = slerp(qf[lo[bridge]], qf[hi[bridge]], fr)
        kind[bridge] = 2
    return pos, quat, kind


class ChannelLight(Rotor):
    """Raw LH2 light from one base-station channel on one device, per revolution and sweep.

    A beam word marks the start of a rotor revolution (angle 0); a hit's angle is
    2*pi*(t - beam)/period and the first half turn is plane 0, the second plane 1
    (disambiguator_sob.cpp). One (revolution, plane) with at least one hit is one sweep:
    the same unit as one optical frame in the driver.

    This is the plain form of the rules, for the demo and for the tests of light_batch.Light, which a recording uses."""

    def __init__(self, channel, phases=None):
        super().__init__(SOB_PERIOD_TICKS[channel] / 48e6)
        self.channel = channel
        self.phases = phases
        self.beams = 0
        self.words = 0
        self.words_unassigned = 0
        self.open = {}
        # beams, sweeps, sensor_sum, welllit(>=4), words, sweeps>=2, eligible (>=2 sensors left after the duplicate
        # rule, own and next beam word seen), sweeps with a sensor hit twice, sensors hit twice
        self.bins = collections.defaultdict(lambda: [0, 0, 0, 0, 0, 0, 0, 0, 0])
        self.beam_revs = set()
        self.hist = [0] * 33
        self.first_rt = None
        self.last_rt = None

    def reset(self):
        self.flush(None)
        self.last_beam = None

    def beam(self, t, b):
        anchors = self.anchors
        if not self.turn(t):
            return
        if self.anchors != anchors:
            self.flush(None)
        self.beams += 1
        self.bins[b][0] += 1
        self.beam_revs.add(self.rev)
        self.flush(self.rev - 2)
        if len(self.beam_revs) > 64:
            self.beam_revs = {r for r in self.beam_revs if r > self.rev - 16}

    def hit(self, t, sensor, b):
        self.words += 1
        self.bins[b][4] += 1
        if self.last_beam is None or abs(t - self.last_beam) > 10.0:
            self.words_unassigned += 1
            return
        ph = (t - self.last_beam) / self.period
        r = math.floor(ph)
        key = (self.rev + r, 1 if ph - r >= 0.5 else 0)
        if self.phases is not None:
            self.phases.hit(key, sensor, t, ph - r, self.rev)
        e = self.open.get(key)
        bit = 1 << sensor
        if e is None:
            self.open[key] = [bit, b, 0]
        else:
            if e[0] & bit:
                e[2] |= bit  # this sensor was already hit in this sweep
            e[0] |= bit

    def flush(self, before):
        for key in [k for k in self.open if before is None or k[0] < before]:
            mask, b, dup = self.open.pop(key)
            n = mask.bit_count()
            nd = dup.bit_count()
            self.hist[n] += 1
            c = self.bins[b]
            c[1] += 1
            c[2] += n
            c[3] += n >= 4
            c[5] += n >= 2
            # The driver keeps a sensor only if it appears once in the frame (LighthouseDirect::Gather), and
            # LighthouseDirect::OnFrame drops a frame unless both its syncs are real: this revolution's beam
            # word and the next one's (SobDisambiguator::Emit marks a predicted sync as not real).
            c[6] += (n - nd) >= 2 and key[0] in self.beam_revs and (key[0] + 1) in self.beam_revs
            c[7] += nd > 0
            c[8] += nd


def report_rate(reports):
    """Reports per second over their observed span."""
    span = reports[-1] - reports[0] if len(reports) > 1 else 0
    return (len(reports) - 1) / span if span > 0 else 0


class Stream:
    def __init__(self):
        self.host = array.array('d')
        self.ticks = array.array('q')
        self.breaks = set()
        self.reports = array.array('d')
        self.motion = array.array('d')
        self.segments = []
        self.energy = defaultdict(lambda: [0, 0., 0.])

    def restart(self):
        if self.ticks:
            self.breaks.add(len(self.ticks))

    def missing(self, n):
        """Same count as session_report.py, using its device-period and pause rules."""
        bins = np.zeros(n, np.uint32)
        unplaced = bins.copy()
        if not self.segments or not any(link != gaps.LINK_WIRED for _, link in self.segments):
            return bins, unplaced, {}
        if len(self.ticks) < 3:
            return bins, unplaced, {}
        deltas = np.diff(np.asarray(self.ticks))
        steps = deltas.copy()
        excluded = np.array(sorted(k - 1 for k in self.breaks if k < len(self.ticks)), dtype=int)
        if len(excluded) >= len(steps):
            # Every interval crosses a stream restart: nothing measures the sampling, so report unmeasured.
            return bins, unplaced, {'error': 'no sample interval without a stream restart'}
        steps[excluded] = np.iinfo(steps.dtype).max
        middle = (len(steps) - len(excluded)) // 2
        steps.partition(middle)
        period = int(steps[middle])
        if period <= 0:
            return bins, unplaced, {'error': 'nonpositive median IMU step'}
        starts, links = zip(*self.segments)
        motion = self.motion, report_rate(self.motion)
        reports = self.reports, report_rate(self.reports)

        def rep_at(i):
            return motion if links[bisect.bisect_right(starts, i) - 1] == gaps.LINK_DOORMAN else reports

        total, gap_events, pauses, _, _, _ = gaps.imu_step_rule(
            deltas.tolist(), self.host, period, *reports, self.breaks, rep_at)
        for end, duration, count in gap_events:
            b = max(0, int(end / BIN))
            bins[b] += count
            if duration > 0.2:
                unplaced[b] += count
        assert int(bins.sum()) == total
        return bins, unplaced, {'missing': total, 'received': len(self.ticks), 'period_ticks': period,
                                 'gap_events': len(gap_events), 'excluded_pauses': len(pauses),
                                 'stream_restarts': len(self.breaks)}


def model_fields(cfg):
    j = json.loads(cfg)
    forward = np.array([0., 0., -1.])
    ref = j.get('trackref_from_imu')
    if ref:
        forward = -quat_to_matrix(np.array([ref[3], *ref[:3]]))[2]
    else:
        imu = j.get('imu', j)
        axis = np.asarray(imu.get('plus_z', [0, 0, 1]), float)
        if np.linalg.norm(axis) > 0:
            forward = -axis / np.linalg.norm(axis)
    return {'model': j.get('model_number') or j.get('model_name') or '',
            'class': j.get('device_class', ''), 'hardware_role': j.get('tracked_controller_role', ''),
            'imu_forward': forward.tolist()}


class AnalysisSink(lhraw.Sink):
    """Placement's capture origin and sensor model, with bounded sweep/energy storage."""

    def __init__(self):
        self.t0 = None
        self.cfg = {}
        self.streams = defaultdict(Stream)
        # (serial, channel) -> Light. Raw plane diagnostics need every hit, even without a sensor model.
        # The coverage map's sensor mask, start and radio resets are applied inside Light.
        self.planes = {}
        self.readings = None
        self.links = {}
        self.endpoints = {}
        self.sensor_masks = {}
        self.device_endpoints = defaultdict(set)
        self.ranges = {}
        self.elapsed = 0.
        self.last_bin = 0
        self.report_bin = 0
        self.battery = battery.Log()
        self.pulls = recalibration.Pulls()

    def on_endpoint(self, e):
        self.pulls.reset(e.serial)
        if e.config_json:
            self.cfg[e.serial] = e.config_json
        if not e.serial.startswith('LHR-'):
            return
        link = self.links[e.ep] = gaps.link_of(e)
        self.endpoints[e.ep] = e
        self.device_endpoints[e.serial].add((link, e.pid, e.iface))
        ranges = self.ranges.setdefault(e.serial, [-1, -1])
        for i, (value, scales) in enumerate(((e.accel_range, lhraw.ACCEL_FULL_SCALE_G),
                                             (e.gyro_range, lhraw.GYRO_FULL_SCALE_DPS))):
            if 0 <= value < len(scales):
                ranges[i] = value
        if link == gaps.LINK_DOORMAN and e.kind == lhraw.KIND_IMU:
            self.streams[e.serial].restart()
            self.on_radio_reset(e.serial, e.ep, None, 'Doorman reconnect')
        if e.config_json and e.serial not in self.sensor_masks:
            try:
                _, _, channels, _ = imu_frame_model(e.config_json)
                self.sensor_masks[e.serial] = sum(1 << c for c in set(channels) if 0 <= c < 32)
            except (KeyError, ValueError):
                pass

    def on_report(self, serial, ep, host, report_id, length):
        if self.t0 is None and host > 0:
            self.t0 = host
        if self.t0 is None:
            return
        rt = host - self.t0
        if rt > self.elapsed:
            self.elapsed = rt
        # Capture endpoints are merged in write order. A few initial timestamps
        # can precede the first written report; keep them in the first time bin.
        self.report_bin = report_bin = int(rt / BIN) if rt > 0 else 0
        if report_bin > self.last_bin:
            self.last_bin = report_bin
        link = self.links.get(ep)
        if link is None:
            return
        stream = self.streams[serial]
        stream.reports.append(rt)
        if link == gaps.LINK_DOORMAN and report_id == 0x20 and self.endpoints[ep].kind == lhraw.KIND_IMU:
            if stream.motion and rt - stream.motion[-1] > 1:
                stream.restart()
            stream.motion.append(rt)

    def on_radio_reset(self, serial, ep, host, why):
        self.pulls.reset(serial)
        for (device, _), light in self.planes.items():
            if device == serial:
                light.reset()

    def on_imu(self, serial, ep, host, ticks, raw6, new, known):
        if not new or ep not in self.endpoints or self.t0 is None:
            return
        stream = self.streams[serial]
        link = self.links[ep]
        if not stream.segments or stream.segments[-1][1] != link:
            stream.segments.append((len(stream.ticks), link))
        stream.ticks.append(ticks)
        stream.host.append(host - self.t0)
        ar, gr = self.ranges[serial]
        if known and ar >= 0 and gr >= 0:
            a, b, c, x, y, z = raw6
            accel = math.sqrt(a*a + b*b + c*c) * lhraw.ACCEL_FULL_SCALE_G[ar] / 32768 - 1
            gyro2 = (x*x + y*y + z*z) * (lhraw.GYRO_FULL_SCALE_DPS[gr] / 32768)**2
            row = stream.energy[self.report_bin]
            row[0] += 1
            row[1] += accel**2
            row[2] += gyro2

    def on_trigger(self, serial, ep, host, value):
        if self.t0 is not None:
            self.pulls.add(serial, host - self.t0, value)

    def on_battery(self, serial, ep, host, raw, millivolts=None):
        if ep in self.endpoints and self.t0 is not None:
            self.battery.add(serial, host - self.t0, raw)

    def on_lh2_beam(self, serial, ep, host, ticks, channel, bit26, bit27):
        if not 0 <= channel < len(SOB_PERIOD_TICKS):
            return
        light = self.planes.get((serial, channel))
        if light is None:
            save = partial(self.readings.add, (serial, channel)) if self.readings is not None else None
            light = self.planes[serial, channel] = Light(SOB_PERIOD_TICKS[channel] / 48e6, save)
        placed = self.t0 is not None and host >= self.t0
        if placed and not light.sensor_mask:
            light.sensor_mask = self.sensor_masks.get(serial, 0)
        light.beam(ticks * lhraw.TICK, self.report_bin, placed)

    def on_lh2_hits(self, serial, ep, host, times, channel, sensors):
        light = self.planes.get((serial, channel))
        if light is not None:
            light.hits(times, sensors, self.report_bin, self.t0 is not None and host >= self.t0)

    def on_lh2_sensor(self, serial, ep, host, t, channel, sensor):
        self.on_lh2_hits(serial, ep, host, (t,), channel, (sensor,))


def _clock(ticks):
    # Same two operations as recording._light, including rounding of a half tick after a whole tick.
    return (ticks >> 1) * lhraw.TICK + (ticks & 1) * lhraw.HALF_TICK


class LaserReadings(AbstractContextManager):
    """A private, one-run copy of the timing batches. Only the decoder writes, only the report reads."""

    LIMIT = 1_000_000_000

    def __init__(self, scratch):
        self.scratch = scratch
        self.file = None
        self.blocks = defaultdict(list)
        self.start = None
        self.cfg = {}

    def close(self):
        self.scratch = None
        if self.file is not None:
            self.file.close()
            self.file = None
        self.blocks.clear()
        self.start = None
        self.cfg = {}

    def __exit__(self, *exc):
        self.close()

    def add(self, key, times, marks):
        if self.scratch is None:
            return
        try:
            if self.file is None:
                self.file = TemporaryFile(dir=self.scratch, buffering=0)
            # The reader stamps in half ticks. Store differences, grouping bytes of the same significance.
            ticks = np.rint(times / lhraw.HALF_TICK).astype(np.int64)
            if not np.array_equal(_clock(ticks), times):
                return self.close()
            words = np.concatenate((np.diff(ticks, prepend=0), marks))
            data = zlib.compress(words[:, None].view(np.uint8).T.tobytes(), 1)
            at = self.file.tell()
            if at + len(data) > self.LIMIT or self.file.write(data) != len(data):
                return self.close()
            self.blocks[key].append((at, len(data), hashlib.sha256(data).digest()))
        except OSError:
            # Optional acceleration. Never use a partial set of words.
            self.close()

    def count(self, sink, checkpoint):
        """Select before pairing. Keep beam words across rests so the rotor follows the original clock."""
        keys = [key for key in self.blocks if key[0] in sink.keep]
        total = sum(len(self.blocks[key]) for key in keys)
        done = 0
        for device, channel in keys:
            light = sink.planes[device, channel] = Light(SOB_PERIOD_TICKS[channel] / 48e6)
            keep = sink.keep[device]
            for at, size, digest in self.blocks[device, channel]:
                checkpoint(done, total)
                self.file.seek(at)
                data = self.file.read(size)
                if hashlib.sha256(data).digest() != digest:
                    raise ValueError('Could not match the laser readings to this recording.')
                data = zlib.decompress(data)
                words = np.frombuffer(data, np.uint8).reshape(8, -1).T.copy().view(np.int64).ravel()
                n = len(words) // 2
                t, marks = _clock(np.cumsum(words[:n])), words[n:]
                use = (marks & BEAM != 0) | keep[marks >> 8]
                light.count(t[use], marks[use])
                done += 1


class _WornLight(AnalysisSink):
    """Another look at the light after the replay has shown when each tracker was worn."""

    def __init__(self, keep):
        super().__init__()
        self.keep = keep

    def on_endpoint(self, e):
        # Only the sensor order is needed. Leave the motion and coverage streams closed.
        if e.config_json:
            self.cfg[e.serial] = e.config_json

    def on_lh2_beam(self, serial, ep, host, ticks, channel, bit26, bit27):
        # Keep the rotor clock running across a rest. Beam words alone cannot contribute a sweep.
        if serial in self.keep:
            super().on_lh2_beam(serial, ep, host, ticks, channel, bit26, bit27)

    def on_lh2_hits(self, serial, ep, host, times, channel, sensors):
        # Filter before pairing, including hits on opposite sides of a rest in one half turn.
        if serial in self.keep and self.keep[serial][self.report_bin]:
            super().on_lh2_hits(serial, ep, host, times, channel, sensors)


def worn_light(recording, room, cache, section, devices, stage, cancel, readings=None):
    from . import wear

    info, a = load(cache, 'pos', 'quat', 'kind', 'base_pos', 'base_rot', 'points')
    times = np.arange(len(a['kind'])) * BIN
    sink = _WornLight({d: wear.worn_at(section, d, times) for d in devices})
    ready = readings is not None and readings.blocks and readings.start == info['capture_start']
    label = 'Checking laser timing while worn' if ready else 'Counting laser readings while worn'
    stage(label, .81)
    shown = 0

    def checkpoint(done, total):
        nonlocal shown
        check_cancel(cancel)
        percent = 100 * done // total
        if percent >= shown + 2:
            stage(f'{label} ({percent}%)', .81 + .02 * percent / 100)
            shown = percent

    if ready:
        readings.count(sink, checkpoint)
        sink.cfg = readings.cfg
    else:
        start, error = lhraw.decode_file(recording, sink, checkpoint=lambda: checkpoint(sink.last_bin, len(times)))
        if error or start != info['capture_start'] or sink.t0 != start:
            raise ValueError('Could not match the laser readings to this recording.')
    ids = []
    for d in info['devices']:
        try:
            ids.append(imu_frame_model(sink.cfg[d])[2])
        except (KeyError, ValueError):
            ids.append([])
    stations = [dict(name=name, pos=p, R=r) for name, p, r in zip(info['stations'], a['base_pos'], a['base_rot'])]
    geometry = light_planes.Geometry(room, stations, info['channels'], info['devices'], a['points'], ids,
                                     a['pos'], a['quat'], a['kind'])
    pairs = light_planes.summarize(sink.planes, dict(zip(info['channels'], info['stations'])), geometry)
    return dict(off={d: wear.spans(section, d) for d in devices}, light_planes=pairs,
                split_counts=_split_counts(sink.planes, pairs))


def _split_counts(planes, pairs):
    """Per-second counts for locating activity on confirmed split pairs only."""
    counts = []
    for row in pairs:
        if row['verdict'] == 'plane_split':
            light = planes[row['device'], row['channel'] - 1]
            counts.append(dict(device=row['device'], channel=row['channel'],
                               counts=[[s, c[1], c[7]] for s, c in sorted(light.bins.items()) if c[1]]))
    return counts


# A trace row as lhtool writes it: these keys in this order, plain decimals. Such a row passes replay.check_row, and
# the pattern takes half the time of json.loads. Rows of any other shape are left to json.
LHTOOL_ROW = re.compile(
    r'{"t":(N),"serial":S,"valid":([01]),"state":S,"result":-?(?:0|[1-9]\d{0,8}),"position":\[(N,N,N)\],'
    r'"orientation":\[(N,N,N,N)\],"velocity":\[(N,N,N)\],"acceleration":\[N,N,N\],"ft":(N),"fp":\[N,N,N\],"pt":(N)}[ \t\r\n]*'
    .replace('N', r'-?(?:0|[1-9]\d{0,19})\.\d{1,20}').replace('S', r'"([^"\\\x00-\x1f]*)"'), re.ASCII)


def read_poses(trace, t0, devices, n, *, changes=None, cancel=None, checked=None, watch=None):
    """Sample light-fresh poses every 25 ms, optionally collecting all trace state transitions.
    checked, a list, gets the file's signature if replay.validate_result would accept every row.
    watch, a jumps.Watch, is shown every row."""
    rows = {d: (array.array('d'), array.array('f'), array.array('f')) for d in devices}
    last = {}
    states = {}
    signature = file_signature(trace.stat())
    good, samples = checked is not None, 0

    def new_slot(d, rt):
        """False if the device has a pose in this 25 ms slot or a later one. Otherwise the slot is taken."""
        mark = math.floor(rt / 0.025)
        if d in last and mark <= last[d]:
            return False
        last[d] = mark
        return True

    def three(text):  # this for every row of a long recording, so it is written out
        x, y, z = text.split(',')
        return float(x), float(y), float(z)

    def add(d, rt, position, orientation):
        t, p, q = rows[d]
        t.append(rt)
        p.extend(position)
        q.extend(orientation)

    with open_text(trace) as f:
        for index, line in enumerate(f):
            if index % 4096 == 0:
                check_cancel(cancel)
            row = LHTOOL_ROW.fullmatch(line)
            if row is not None:
                samples += 1
                t, d, valid, state, position, orientation, velocity, ft, pt = row.groups()
                t = float(t)
                known = valid == '1'
                if changes is not None and states.get(d) != state:
                    states[d] = state
                    changes.append([t, d, state])
                # Tracking rows feed both the jump check and the grids. Convert shared fields once.
                when = float(pt) if known else t
                xyz = three(position) if watch is not None else None
                if watch is not None:  # the same as watch.add for a row that json has read
                    watch.row(d, t, state, known, when, xyz, three(velocity))
                if (d in rows and state == 'tracking' and known and (fresh := float(ft)) > 0
                        and -0.005 <= when - fresh < FRESH_LIGHT_S and new_slot(d, t - t0)):
                    add(d, t - t0, xyz or three(position), map(float, orientation.split(',')))
                continue
            used = '"state"' in line
            j = json.loads(line) if used else None
            if good and line.strip():
                try:
                    samples += check_row(j if used else json.loads(line))
                except UNREADABLE:
                    good = False
            if not used:
                continue
            d = j['serial']
            if changes is not None and states.get(d) != j['state']:
                states[d] = j['state']
                changes.append([j['t'], d, j['state']])
            if watch is not None:
                watch.add(j)
            if 'position' not in j:
                continue
            if d not in rows or j['state'] != 'tracking' or not j['valid'] or j['ft'] <= 0:
                continue
            if not -0.005 <= j['pt'] - j['ft'] < FRESH_LIGHT_S:
                continue
            if new_slot(d, j['t'] - t0):
                add(d, j['t'] - t0, j['position'], j['orientation'])
    if good and samples:
        checked.append(signature)
    pos = np.empty((n, len(devices), 3), np.float32)
    quat = np.empty((n, len(devices), 4), np.float32)
    kind = np.empty((n, len(devices)), np.uint8)
    for i, d in enumerate(devices):
        t, p, q = map(np.asarray, rows[d])
        data = t, np.ones(len(t), bool), p.reshape(-1, 3), q.reshape(-1, 4)
        pos[:, i], quat[:, i], kind[:, i] = poses_on_bins(data, n, BIN)
    return pos, quat, kind


# Labels used by openhouse for Lighthouse 2 and stock Lighthouse 1.
CHANNELS = [str(n) for n in range(1, 17)] + ['A', 'b', 'c']
CHANNEL_NAMES = {name.lower(): name for name in CHANNELS}


def station_id(value):
    if isinstance(value, int):
        return value
    return int(value.upper().removeprefix('LHB-'), 16)


def select_room(room_map, events):
    """The room the replay says it tracked in. An older lhtool does not say: then the room with the most stations
    heard during replay, then the paired stations. The same choice in both reports and video."""
    rooms = [room for room in room_map.get('rooms', []) if room.get('bases')]
    if not rooms:
        raise ValueError('No solved room in the recording. Include its matching room map.')
    channels = {}
    told = None
    for line in events:
        if '"channel"' in line and '"base"' in line:
            event = json.loads(line)
            channel = CHANNEL_NAMES.get(str(event.get('channel')).strip().lower())
            if channel and event.get('base') is not None:
                channels[station_id(event['base'])] = channel
        elif '"event"' in line and ' room ' in line:
            try:
                event = json.loads(line)
            except ValueError:
                continue  # a message that cannot be read names no room
            text = event.get('event') if isinstance(event, dict) else None
            told = isinstance(text, str) and room_origin.named_room(text) or told
    known = {station_id(b['serial']) for b in room_map.get('bluetooth', [])}

    def score(room):
        keys = {station_id(b['serial']) for b in room['bases']}
        return len(keys & channels.keys()), len(keys & known), room.get('updated', 0), len(keys)

    def layout(room):
        return {station_id(b['serial']): (b['pose']['position'], quat_to_matrix(b['pose']['orientation']).tolist())
                for b in room['bases']}

    room = max(rooms, key=score)
    # Recency breaks display ties but cannot establish which layout was used. Maps often keep older layouts of the
    # same stations, so name the tied layouts: two recordings with the same ones make the same choice.
    tied = {json.dumps(sorted(layout(other).items())) for other in rooms if score(other)[:2] == score(room)[:2]}
    ambiguous = hashlib.sha256('\n'.join(sorted(tied)).encode()).hexdigest() if len(tied) > 1 else None
    # The count above can prefer a large old room over the small one in use. The replay's last word decides.
    named = [other for other in rooms if told is not None and str(other.get('id')) == told]
    if named:
        room = max(named, key=score)
    return room, channels, known, ambiguous


def room_data(room_path, stdout):
    with room_path.open(encoding='utf-8') as f, open_text(stdout) as events:
        room, channels, _, ambiguous = select_room(json.load(f), interruptible(events))
    stations = sorted(({'name': 'LHB-%08X' % station_id(base['serial']),
                        'pos': np.array(base['pose']['position'], float),
                        'R': quat_to_matrix(base['pose']['orientation'])}
                       for base in room.get('bases', [])), key=lambda station: station['name'])
    floor = next((room[k] for k in ('floorY', 'floor_y') if isinstance(room.get(k), (float, int))), None)
    if room.get('floorAligned') is True:
        floor = 0.
    bases = [s['name'] for s in stations]
    heard = {'LHB-%08X' % key: int(ch) if ch.isdecimal() else 0 for key, ch in channels.items()}
    ch = [heard.get(s, 0) for s in bases]
    if len({c for c in ch if c}) != sum(c != 0 for c in ch):
        raise ValueError('Replay assigned the same channel to more than one room station')
    return stations, bases, ch, floor, sorted(heard), ambiguous


@contextmanager
def replay_completion(pid):
    """Hold the replay's Windows process handle while decoding, then check its exit."""
    if pid is None:
        yield None
        return
    import ctypes
    from ctypes import wintypes

    k = ctypes.WinDLL('kernel32', use_last_error=True)
    k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k.OpenProcess.restype = wintypes.HANDLE
    k.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
    k.WaitForSingleObject.restype = wintypes.DWORD
    k.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = k.OpenProcess(0x00101000, False, pid)  # synchronize and query limited information
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())

    def complete():
        print(f'Waiting for the replay process ({pid}) before reading its outputs.', flush=True)
        while (result := k.WaitForSingleObject(handle, 15000)) == 258:
            pass
        if result != 0:
            raise ctypes.WinError(ctypes.get_last_error())
        code = wintypes.DWORD()
        if not k.GetExitCodeProcess(handle, ctypes.byref(code)):
            raise ctypes.WinError(ctypes.get_last_error())
        if code.value:
            raise RuntimeError(f'Replay process {pid} exited with {code.value}')

    try:
        yield complete
    finally:
        k.CloseHandle(handle)


def sha256(path, cancel=None):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            check_cancel(cancel)
            h.update(chunk)
    return h.hexdigest()


def recording_content(path, digest, cancel=None):
    """Match the same recording across gzip wrappers, including compressed .lhraw members.
    digest is the hash of the file. The scan that measured the recording has the answer for it already."""
    if (known := capture_scan.content_of(digest)) is not None:
        return known
    with path.open('rb') as stream:
        if stream.read(2) != b'\x1f\x8b':
            return digest
        stream.seek(0)
        h = hashlib.sha256()
        try:
            with lhraw.inflated(stream) as capture:  # of a cut-off recording: the bytes before the cut
                for chunk in iter(lambda: capture.read(1 << 20), b''):
                    check_cancel(cancel)
                    h.update(chunk)
        except (EOFError, gzip.BadGzipFile, zlib.error) as error:
            raise lhraw._refused(error) from error  # as the record reader says it
        return h.hexdigest()


def build(recording, replay_result, cancel=None, decoded=None):
    """Build cache.npz next to a completed replay trace and return its path."""
    return build_cache(recording, replay_result, replay_result.trace.with_name('cache.npz'), cancel=cancel,
                       decoded=decoded)


def decode(recording, cancel=None, readings=None):
    """Decode the recording for build_cache. Reads no replay output, so it can run during the replay."""
    sink = AnalysisSink()
    sink.readings = readings
    start, error = lhraw.decode_file(recording, sink, checkpoint=lambda: check_cancel(cancel))
    if start is None or error:
        if error and error.startswith('unsupported recording version'):
            raise lhraw.UnsupportedRecording(error)
        raise ValueError(f'Incomplete decoding: {error or "the recording contains no reports"}')
    for light in sink.planes.values():
        check_cancel(cancel)
        light.flush()
    if readings is not None and readings.blocks:
        readings.start, readings.cfg = start, sink.cfg
    return sink, start


HANDOVER_US = 500
_switching = threading.Lock()
_decoders = [0, None]  # running decoders, and the interval in microseconds to restore, if it was lowered


def _interval_us():
    return round(sys.getswitchinterval() * 1e6)


def _set_interval_us(us):
    # Python keeps whole microseconds and truncates. Aim at the middle of one so that it round-trips.
    sys.setswitchinterval((us + .5) / 1e6)


@contextmanager
def _prompt_handover():
    """Let other threads take the GIL at once while a decoder thread decodes.

    The decoder is pure Python. By default another thread waits up to the 5 ms switch interval for the
    GIL after each native call, and Windows rounds such waits up to timer ticks. The replay's SteamVR
    process scan makes hundreds of those calls a second, so it took seconds per pass instead of ~10 ms.
    Below 1 ms the wait is not rounded up. At 1 ms a pass still took seconds. A shorter interval is
    left alone, and an interval someone else set meanwhile is kept.
    """
    with _switching:
        if not _decoders[0]:
            current = _interval_us()
            _decoders[1] = current if current > HANDOVER_US else None
            if _decoders[1] is not None:
                _set_interval_us(HANDOVER_US)
        _decoders[0] += 1
    try:
        yield
    finally:
        with _switching:
            _decoders[0] -= 1
            if not _decoders[0] and _decoders[1] is not None:
                if _interval_us() == HANDOVER_US:
                    _set_interval_us(_decoders[1])
                _decoders[1] = None


@contextmanager
def _ctrl_c_held():
    """Hold back Ctrl+C on the main thread for the block, then deliver it. Other threads never get it."""
    previous = signal.getsignal(signal.SIGINT)
    if threading.current_thread() is not threading.main_thread() or not callable(previous):
        yield
        return
    held = []
    signal.signal(signal.SIGINT, lambda number, frame: held.append(frame))
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous)
        if held:
            previous(signal.SIGINT, held[0])


@contextmanager
def decoding(recording, cancel=None, *, after=None, readings=None):
    """Decode the recording on a worker thread while the caller replays it.

    Yields a function for build_cache(decoded=...). It waits for the worker, polling cancel on the
    caller's thread only, then returns or raises what decode() would have. A cancel seen before the
    result is taken wins, as it would in the serial decode. The worker polls only its own stop flag.
    after() can read the recording's log on the same worker once the decoder has finished.

    Leaving the block, on any path, stops the worker and waits until it has finished, closed the
    recording and restored the switch interval, with Ctrl+C held back until then. So nothing reads the
    recording when the caller's scratch cleanup runs. An interrupted Thread.join can return early on
    Python 3.10, so the wait is on the worker's own completion event.
    """
    stop, done = threading.Event(), threading.Event()
    outcome = []

    def work():
        try:
            try:
                with _prompt_handover():
                    data = decode(recording, stop.is_set, readings)
                    if after is not None and not stop.is_set():
                        token = worker_cancel.set(stop.is_set)
                        try:
                            after()
                        finally:
                            worker_cancel.reset(token)
                    outcome.append((data, None))
            except BaseException as error:  # raised again on the caller's thread, if it asks for the result
                if not stop.is_set():
                    outcome.append((None, error))
        finally:
            done.set()

    def result():
        while not done.wait(.25):
            check_cancel(cancel)
        check_cancel(cancel)
        (value, error), = outcome
        try:
            if error is not None:
                raise error
            return value
        finally:
            value = error = None  # the traceback must not keep the decoded data alive through this frame

    worker = threading.Thread(target=work, name='walkthrough-decode', daemon=True)
    try:
        with _ctrl_c_held():
            worker.start()
        yield result
    finally:
        with _ctrl_c_held():
            stop.set()
            if worker.ident is not None:  # started, even if start() was interrupted
                done.wait()
                worker.join()
            outcome.clear()  # drop the decoded data, or an error's traceback, with the block


def build_cache(recording, replay_result, out, wait=None, *, cancel=None, decoded=None):
    """Write cache.npz. decoded, from decoding(), supplies a decode already run alongside the replay."""
    recording, out = Path(recording), Path(out)
    trace = replay_result.trace
    if out.exists():
        raise FileExistsError(out)
    check_cancel(cancel)
    sink, start = decode(recording, cancel) if decoded is None else decoded()
    n = sink.last_bin + 1
    device_order = [serial for serial in sink.device_endpoints if serial in sink.cfg or serial in sink.streams]
    devices = sorted(device_order)
    if sink.t0 is None:
        sink.t0 = start
    print(f'Decoded {n} bins, {len(devices)} devices.', flush=True)
    if wait:
        wait()
    print('Reading the completed replay and counting gaps.', flush=True)
    stations, bases, channels, floor, heard, ambiguous = room_data(replay_result.roommap, replay_result.stdout)
    shape = (n, len(devices))
    motion = np.zeros((*shape, 3), np.float32)
    received = np.zeros(shape, np.uint32)
    missing, unplaced = received.copy(), received.copy()
    seen = np.zeros((*shape, len(bases)), np.uint16)
    beams = seen.copy()
    changes = []
    watch = jumps.Watch()
    pos, quat, kind = read_poses(trace, sink.t0, devices, n, changes=changes, cancel=cancel,
                                 checked=replay_result.checked_trace, watch=watch)
    metadata = []
    points, normals, sensor_ids = [], [], []
    for i, d in enumerate(devices):
        check_cancel(cancel)
        cfg = sink.cfg.get(d, '{}')
        fields = model_fields(cfg)
        fields['endpoints'] = sorted(sink.device_endpoints[d])
        try:
            p, normal, ids, _ = imu_frame_model(cfg)
        except (KeyError, ValueError):
            p = normal = np.empty((0, 3))
            ids = []
        sensor_ids.append(ids)
        points.append(p)
        normals.append(normal)
        stream = sink.streams.pop(d, Stream())
        host_bins = np.maximum(0, (np.asarray(stream.host) / BIN).astype(int))
        received[:, i] = np.bincount(host_bins, minlength=n)
        missing[:, i], unplaced[:, i], fields['gap_check'] = stream.missing(n)
        if stream.energy:
            motion[list(stream.energy), i] = list(stream.energy.values())
        metadata.append(fields)
        for s, ch in enumerate(channels):
            light = sink.planes.get((d, ch - 1))
            if light is None:
                continue
            for counts, slots in ((seen, light.seen), (beams, light.beams)):
                # A recording whose clock stands still can have more in one slot than the cache holds.
                counts[:, i, s] = np.minimum(np.bincount(np.asarray(slots), minlength=n), np.iinfo(counts.dtype).max)
    size = max(map(len, points), default=0)
    pm = np.zeros((len(devices), size, 3))
    nm = np.zeros_like(pm)
    for i, (p, normal) in enumerate(zip(points, normals)):
        pm[i, :len(p)], nm[i, :len(p)] = p, normal
    inputs = {k: {'file': p.name, 'sha256': sha256(p, cancel)} for k, p in
              (('recording', recording), ('trace', trace), ('room', replay_result.roommap),
               ('replay_events', replay_result.stdout))}
    inputs['recording']['content_sha256'] = recording_content(recording, inputs['recording']['sha256'], cancel)
    inputs['replay_events']['stations'] = heard
    inputs['room']['ambiguous'] = ambiguous
    info = {'recording': recording.name.removesuffix('.lhraw'), 'capture_start': sink.t0,
            'bin_s': BIN, 'devices': devices, 'device_order': device_order, 'metadata': metadata, 'stations': bases,
            'channels': channels, 'documented_floor_y_m': floor, 'inputs': inputs}
    if sink.cut_off:
        info['cut_off'] = True  # kept with a saved analysis, which is opened without reading the recording again
    planes = light_planes.summarize(sink.planes, dict(zip(channels, bases)), light_planes.Geometry(
        replay_result.roommap, stations, channels, devices, points, sensor_ids, pos, quat, kind))
    split_counts = _split_counts(sink.planes, planes)
    check_cancel(cancel)
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open('xb') as f:
        np.savez_compressed(f, info=json.dumps(info), light_planes=json.dumps(planes), states=json.dumps(changes),
                            elapsed=sink.elapsed, split_counts=json.dumps(split_counts),
                            jumps=json.dumps(watch.result(sink.t0)),
                            battery=json.dumps(sink.battery.devices),
                            calibration_s=json.dumps(sink.pulls.marks(info, pos, kind)),
                            pos=pos, quat=quat, kind=kind, received=received,
                            missing=missing, unplaced=unplaced, motion=motion, points=pm, normals=nm,
                            seen=seen, beams=beams, base_pos=[s['pos'] for s in stations],
                            base_rot=[s['R'] for s in stations])
    return out


def main(*, priority=lower_priority):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--recording', type=Path, required=True)
    ap.add_argument('--trace', type=Path, required=True)
    ap.add_argument('--out', type=Path, required=True)
    ap.add_argument('--replay-pid', type=int, help="Windows lhtool PID. Decode during replay and wait for its successful exit.")
    args = ap.parse_args()
    priority()
    with replay_completion(args.replay_pid) as wait:
        replay = ReplayResult(args.trace, args.trace.with_name('roommap.json'), args.trace.with_name('stdout.jsonl'))
        build_cache(args.recording, replay, args.out, wait)
    print(f'Wrote {args.out}', flush=True)


if __name__ == '__main__':
    main()
