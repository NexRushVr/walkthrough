"""Keep short stretches of actual replay samples in memory, before the worker lets go of its scratch files."""

from dataclasses import dataclass
import json
import math

import numpy as np

from walkthrough import extract, replay, report

LEAD = 2.
FRESH = .03


def _window(at, duration):
    start = max(0., min(at - LEAD, duration - 10.))
    return start, min(start + 10., duration)


class Track:
    """Latest report at or before the playhead. Invalid rows end the solid trail immediately."""

    def __init__(self, rows):
        self.times = np.array([t for t, _ in rows])
        self.xyz = np.array([point or (np.nan,) * 3 for _, point in rows], np.float32).reshape(len(rows), 3)
        if not np.isfinite(self.times).all() or (np.diff(self.times) < 0).any():
            raise ValueError('Unordered trace')
        direct = np.isfinite(self.xyz).all(axis=1)
        self.last = np.maximum.accumulate(np.where(direct, np.arange(len(rows)), -1)).astype(np.int32)

    def at(self, t):
        i = self.times.searchsorted(t, side='right') - 1
        if i < 0 or (j := self.last[i]) < 0:
            return None, False
        return tuple(self.xyz[j].tolist()), j == i and t - self.times[i] <= FRESH

    def playable(self, start, end, mark):
        a = self.times.searchsorted(start - FRESH)
        b = self.times.searchsorted(end, side='right')
        return b > a and self.last[b-1] >= a and self.times[b-1] >= mark - FRESH


@dataclass
class Frame:
    points: dict
    ghosts: dict
    lit: tuple
    rays: tuple
    has_light_data: bool = True


class Clip:
    def __init__(self, source, event):
        self.event = event
        self.devices, self.bases = source.devices, source.bases
        self.target = self.devices.index(event['device'])
        self.start, self.end = _window(event['start_s'], source.duration)
        self.begin = max(self.start, event['start_s'] - LEAD)
        self.tracks = next(tracks for a, b, tracks in source.spans if a <= self.start and self.end <= b)
        self.step, self.seen = source.step, source.seen[self.target]
        self.jumps = []
        track = self.tracks[self.target]
        for e in source.events:
            t = e['start_s']
            if e['kind'] != 'jump' or e['device'] != event['device'] or not self.start <= t <= self.end:
                continue
            # Jump times are rounded to milliseconds. A correction can take several poses.
            i = track.times.searchsorted(t - .0005)
            stop = source.landings.get((self.target, t), e['end_s'])
            j = track.times.searchsorted(stop + .0005, side='right') - 1
            if 0 < i < len(track.times) and track.times[i] <= t + FRESH:
                self.jumps.append((i, max(i, j)))

    def trail(self, t):
        """Keep the last second of movement still during a gap. Never join across missing poses."""
        track = self.tracks[self.target]
        i = track.times.searchsorted(t, side='right') - 1
        if i < 0 or (end := track.last[i]) < 0:
            return [], None, []
        start = track.times.searchsorted(max(self.start, track.times[end] - 1.))
        times = track.times[start:end+1]
        breaks = np.flatnonzero((np.diff(times) > FRESH) | (np.diff(track.last[start:end+1]) != 1))
        if len(breaks):
            start += breaks[-1] + 1
        xyz = track.xyz
        jump = max(((a, b) for a, b in self.jumps if start < a <= end), default=None)
        if not jump:
            return xyz[start:end+1].tolist(), None, []
        a, b = jump
        b = min(b, end)
        return xyz[start:a].tolist(), (xyz[a-1].tolist(), xyz[b].tolist()), xyz[b:end+1].tolist()

    def frame(self, t):
        points, ghosts = {}, {}
        for i, track in enumerate(self.tracks):
            point, direct = track.at(t)
            if point is not None:
                (points if direct else ghosts)[i] = point
        slot = math.floor(t / self.step + 1e-9)
        hits = self.seen[slot] if 0 <= slot < len(self.seen) else ()
        lit = tuple(name for name, hit in zip(self.bases, hits) if hit)
        return Frame(points, ghosts, lit, lit if self.target in points else (), bool(self.bases) and len(hits) > 0)


@dataclass
class Motion:
    devices: tuple
    bases: dict
    duration: float
    step: float
    seen: dict
    spans: list
    events: list
    landings: dict

    def clip(self, event):
        return Clip(self, event)


def _seek(stream, start):
    """The native trace is timestamp ordered. Seek near the start, then scan whole lines."""
    left, right = 0, stream.seek(0, 2)
    while right - left > 65536:
        middle = (left + right) // 2
        stream.seek(middle)
        stream.readline()
        line = stream.readline()
        if not line.strip() or 't' not in (row := json.loads(line)):
            break
        if row['t'] < start:
            left = middle
        else:
            right = middle
    stream.seek(left)
    if left:
        stream.readline()


def _recorded(stream, devices, origin, start, end, cancel):
    rows = {d: [] for d in devices}
    _seek(stream, origin + start)
    for index, line in enumerate(stream):
        if index % 1024 == 0:
            replay.check_cancel(cancel)
        if b'"state"' not in line:
            continue
        row = json.loads(line)
        t = round(row['t'] - origin, 6)
        if t > end:
            break
        if t < start or row.get('serial') not in rows:
            continue
        point = None
        if (row.get('state') == 'tracking' and row.get('valid') and row.get('ft', 0) > 0
                and -.005 <= row['pt'] - row['ft'] < extract.FRESH_LIGHT_S):
            point = row.get('position')
        rows[row['serial']].append((t, point))
    return [Track(values) for values in rows.values()]


def _demo(cache, start, end):
    """Sample the demo's continuous walk and the same freeze and jump as its verdict."""
    from walkthrough import demo

    times = np.arange(round(start * 100), round(end * 100) + 1) / 100
    pos = demo._body(times)[0]
    _, arrays = report.load(cache, 'kind', 'pos')
    ticks = np.arange(len(arrays['kind'])) * demo.BIN_S
    jump, place, _, frozen = demo._jump_path(ticks, arrays['pos'][:, -1], until=end+.01)
    inside = (times >= jump[0]) & (times <= jump[-1])
    indices = jump.searchsorted(times[inside])
    pos[inside, -1] = place[indices]
    pos[np.flatnonzero(inside)[frozen[indices]], -1] = np.nan
    kind = arrays['kind'][np.minimum(len(ticks)-1, (times / demo.BIN_S + 1e-8).astype(int))]
    pos[kind != 1] = np.nan
    return [Track(list(zip(times, points.tolist()))) for points in pos.transpose(1, 0, 2)]


def read(cache, trace, labels, activity, cancel=None):
    """Read once on the report worker. No private path or trace is kept in the report or shared copy."""
    try:
        duration = activity['duration_s']
        events = [e for clip in activity['clips'] for e in clip['evidence'] if e['kind'] in ('loss', 'jump')]
        if not events or duration <= 0:
            return None
        with np.load(cache, allow_pickle=False) as f:
            info = json.loads(str(f['info']))
            data = {k: f[k] for k in ('seen', 'base_pos')}
            jumps = json.loads(str(f['jumps'])) if 'jumps' in f else None
        devices = tuple(labels[d] if labels else d for d in info['devices'])
        landings = {}
        for i, d in enumerate(info['devices']):
            row = (jumps or {}).get(d)
            if row and row.get('path') and row.get('jumps'):
                t, _ = max(row['jumps'], key=lambda pair: pair[1])
                landings[i, t] = t + row['path_jump_s']
        events = [e for e in events if e['device'] in devices]
        targets = {devices.index(e['device']) for e in events}
        seen = {i: data['seen'][:, i] > 0 for i in targets}
        stations = report.base_labels(info['stations'], info['channels'])
        bases = {name.split()[-1]: tuple(p) for name, p in zip(stations.values(), data['base_pos'].tolist())}
        windows = []
        for start, end in sorted(_window(e['start_s'], duration) for e in events):
            # A long run of nearby losses should not build a recording's worth of Python lists at once.
            if windows and windows[-1][1] >= start and end - windows[-1][0] <= 60:
                windows[-1] = windows[-1][0], end
            else:
                windows.append((start, end))
        spans = []
        for start, end in windows:
            replay.check_cancel(cancel)
            if trace is None:
                tracks = _demo(cache, start, end)
            else:
                with trace.open('rb') as stream:
                    tracks = _recorded(stream, info['devices'], info['capture_start'], max(0, start - .1), end, cancel)
            spans.append((start, end, tracks))

        def playable(event):
            mark = event['start_s']
            start, end = _window(mark, duration)
            tracks = next(rows for a, b, rows in spans if a <= start and end <= b)
            return tracks[devices.index(event['device'])].playable(start, end, mark)

        events = [e for e in events if playable(e)]
        if events:
            return Motion(devices, bases, duration, info['bin_s'], seen, spans, events, landings)
        return None
    except (OSError, ValueError, KeyError, IndexError, TypeError, OverflowError, RecursionError):
        # An older trace may have no sample times. The report is still usable.
        return None
