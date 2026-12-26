"""Jumps and freezes in the replay: a tracker that flies off or stands still without ever being "lost".

There is one jump rule, the one of the driver log page (driver_sidecar): the position ends up 5 cm or more from
where the tracker's own speed put it. It runs here on the poses of the replay, while they are read. A freeze is
found next to it: the driver used no light for the position and held it in place while the motion sensors of that
tracker were moving. That is no blocked view: often the recording has plenty of light for it then. So the share of
the usual light is stored with it. This module finds and stores both. jump_verdict says what they mean.
"""
from collections import deque
import json
import math

import numpy as np

from . import wear
from .driver_sidecar import COASTING, JUMP_M, LOST, MAX_DEVICES, OFF, SILENCE_S, STARTING, TRACKING, _Track
from .replay import interruptible, open_text

HEADLINE_M = .15     # a jump of this size is worth a headline and a clip. Smaller ones stay on the driver log page
STILL_MPS = .05      # slower than this, a position that the driver uses no light for stands still
FREEZE_S = .5        # and this long, a player can see it
MOVING_G = .10       # the motion sensors of that tracker moved: the timeline's limits for active movement
MOVING_DPS = 45.
AROUND_S = 1.        # of the path before and after the largest jump
RECENT = 260         # poses kept for that path, 100 a second
PATH_POINTS = 400    # no saved path is longer
LISTED = 20          # largest jumps and longest freezes kept per device in a report
KEPT = 2000          # jumps kept per device before they are judged
FAR = 1e4            # metres. No real pose is further away
STATES = dict(tracking=TRACKING, coasting=COASTING, lost=LOST, disconnected=OFF)


def large(size):
    """Worth a headline, by the whole centimetres that a page shows."""
    return round(size, 2) >= HEADLINE_M


class _Path(_Track):
    """The rule's running state for one device, with the path around its largest jump and the time it stood still."""
    __slots__ = ('recent', 'due', 'path', 'lasted', 'still', 'freezes')

    def __init__(self):
        super().__init__()
        self.recent = deque(maxlen=RECENT)
        self.due = None      # (time to draw the path at, start, end, direction) of the largest jump so far
        self.path, self.lasted = [], 0.  # and how many seconds the jump itself took
        self.still = None    # since when it stands still without light
        self.freezes = []    # (start, seconds)

    def heard(self, t):
        if self.last is not None and not 0 <= t - self.last <= SILENCE_S:
            self.still = None
        super().heard(t)

    def settle(self, t=None):
        burst, found = self.burst, len(self.jumps)
        super().settle(t)
        if len(self.jumps) > found:
            start, size = self.jumps[-1]
            if not size <= FAR:
                self.jumps.pop()
            elif size >= max(m for _, m in self.jumps):
                self.due = start + AROUND_S, start, burst[1], burst[2:5]

    def pose(self, t, state, when, x, y, z, vx, vy, vz):
        self.step(t, when, x, y, z, vx, vy, vz)
        if self.burst is not None:  # nothing else can settle. A long recording has millions of rows
            self.settle(t)
        self.recent.append((t, x, y, z))
        if self.due is not None and t >= self.due[0]:
            self.draw()
        if state == COASTING and vx * vx + vy * vy + vz * vz < STILL_MPS ** 2:
            if self.still is None:
                self.still = t
        elif self.still is not None:
            self.thawed(t)

    def thawed(self, t):
        """It moves again. A stretch that ends in lost tracking belongs to the interruption instead."""
        if t - self.still >= FREEZE_S:
            self.freezes.append((self.still, t - self.still))
        self.still = None

    def leave_poses(self):
        self.previous = self.still = None
        self.settle()
        if self.due is not None:
            self.draw()
        self.recent.clear()

    def draw(self):
        """The path as seen from the side: metres along the direction of the jump, and up, from where it started."""
        (_, start, end, (ux, uy, uz)), self.due = self.due, None
        flat = math.hypot(ux, uz)
        ux, uz = (ux / flat, uz / flat) if flat > .001 else (1., 0.)
        before = [row for row in self.recent if row[0] < start]
        if not before:
            return
        _, x0, y0, z0 = before[-1]
        rows = [(t - start, (x - x0) * ux + (z - z0) * uz, y - y0) for t, x, y, z in self.recent
                if abs(t - start) <= AROUND_S]
        self.lasted = round(end - start, 3)
        # Every pose of the jump itself, and every second one of the movement around it.
        rows = [row for i, row in enumerate(rows) if i % 2 == 0 or -.02 <= row[0] <= self.lasted + .02]
        self.path = [[round(value, 3) for value in row] for row in rows[:PATH_POINTS]]


class Watch:
    """Give it every row of a replay's trace in order, then ask for the result."""

    def __init__(self):
        self.tracks = {}
        self.measured = True  # False after a row the rule cannot use: an older replay tool wrote no speed

    def row(self, serial, t, state, valid, when, position, velocity):
        if not self.measured:
            return
        track = self.tracks.get(serial)
        if track is None:
            if len(self.tracks) >= MAX_DEVICES:
                return
            track = self.tracks[serial] = _Path()
        state = STATES.get(state, STARTING)
        try:
            last = track.last
            if last is not None and 0 <= t - last <= SILENCE_S:
                track.last = t  # all that heard() does without a silence
            else:
                track.heard(t)
            if state <= COASTING and not valid:
                state = STARTING
            if state != track.state:
                track.enter(state, t)
            if state <= COASTING:
                track.pose(t, state, when, *position, *velocity)
            else:
                track.leave_poses()
        except (TypeError, ValueError, OverflowError):
            self.measured = False

    def add(self, row):
        """The same for a row that json has read."""
        try:
            self.row(row['serial'], row['t'], row['state'], row['valid'], row['pt'] if row['valid'] else row['t'],
                     row.get('position'), row.get('velocity'))
        except (KeyError, TypeError):
            self.measured = False

    def result(self, start):
        """Per device, in seconds after start: every jump, every freeze and the path around the largest jump.
        None when the replay's rows do not allow it."""
        if not self.measured:
            return None
        found = {}
        for serial, track in self.tracks.items():
            track.leave_poses()
            jumps = sorted(track.jumps, key=lambda row: -row[1])[:KEPT]
            if jumps or track.freezes:
                found[serial] = dict(jumps=[[round(t - start, 3), round(size, 4)] for t, size in sorted(jumps)],
                                     freezes=[[round(t - start, 3), round(length, 3)] for t, length in track.freezes[:KEPT]],
                                     path=track.path, path_jump_s=track.lasted)
        return found


def read(trace, start):
    """The same from a finished trace, for an analysis that was saved before this was found while reading it."""
    watch = Watch()
    with open_text(trace) as stream:
        for line in interruptible(stream):
            if '"state"' in line:
                watch.add(json.loads(line))
    return watch.result(start)


def _bins(rows, start, length, step):
    """The bins of the analysis that lie completely in this stretch."""
    return max(0, math.ceil(start / step)), min(len(rows), math.floor((start + length) / step))


def _light(seen, start, length, step):
    """How much light the recording holds for a tracker in this stretch, as a share of its usual light. None when
    that cannot be said. seen: per bin, how often two or more of its sensors saw a station."""
    a, b = _bins(seen, start, length, step)
    lit = seen[seen > 0]
    return round(float(seen[a:b].mean() / np.median(lit)), 2) if b > a and len(lit) else None


def _moving(motion, start, length, step):
    """Whether the motion sensors moved in this stretch. None when too few samples arrived to say."""
    a, b = _bins(motion, start, length, step)
    if b <= a:
        return None
    count, accel, gyro = motion[a:b].sum(axis=0, dtype=float)
    if (motion[a:b, 0] > 0).mean() < .5:
        return None
    return math.sqrt(accel / count) >= MOVING_G or math.sqrt(gyro / count) >= MOVING_DPS


def summarize(found, info, motion, duration, skip=None, seen=None):
    """What a report keeps, or None. info, motion, seen: from the analysis cache, for telling a freeze from a rest and
    for the light that the recording has for it.
    skip(serial, t) is true for a moment that does not count, such as one while nobody wore the tracker. How many large
    jumps and freezes that leaves out stays beside the rest, for a comparison with a report that cannot tell."""
    if found is None:
        return None
    devices, left = {}, {}
    order = {serial: i for i, serial in enumerate(info['devices'])}

    def counts(serial, t):
        return 0 <= t <= duration and not (skip and skip(serial, t))

    def dropped(serial, t):
        return 0 <= t <= duration and bool(skip) and skip(serial, t)

    for serial, row in found.items():
        jumps = [(t, size) for t, size in row['jumps'] if counts(serial, t)]
        i = order.get(serial)
        moving = [] if i is None else [(t, length) for t, length in row['freezes']
                                       if _moving(motion[:, i], t, length, info['bin_s'])]
        freezes = [(t, length) for t, length in moving if counts(serial, t)]
        sizes = [size for t, size in row['jumps'] if dropped(serial, t) and large(size)]
        if sizes or any(dropped(serial, t) for t, _ in moving):
            left[serial] = dict(large_jumps=len(sizes), freezes=sum(dropped(serial, t) for t, _ in moving),
                                largest_jump_m=round(max(sizes), 3) if sizes else None)
        if not jumps and not freezes:
            continue
        largest = sorted(jumps, key=lambda jump: (-jump[1], jump[0]))
        longest = [dict(recording_s=t, duration_s=length)
                   for t, length in sorted(freezes, key=lambda freeze: (-freeze[1], freeze[0]))[:LISTED]]
        if seen is not None and longest:
            light = seen[:, i].sum(axis=1)
            for freeze in longest:
                share = _light(light, freeze['recording_s'], freeze['duration_s'], info['bin_s'])
                if share is not None:
                    freeze['light_share'] = share
        devices[serial] = dict(
            jumps=len(jumps), large_jumps=sum(large(size) for _, size in jumps),
            largest_jumps=[dict(recording_s=t, distance_m=round(size, 3)) for t, size in largest[:LISTED]],
            freezes=len(freezes),
            longest_freezes=longest,
            # The path belongs to the largest jump of all. That one can lie outside the recording.
            path=row['path'] if largest and largest[0][1] == max(size for _, size in row['jumps']) else [],
            path_jump_s=row['path_jump_s'])
    return dict(jump_m=JUMP_M, devices=devices, **(dict(left_out=dict(devices=left)) if left else {}))


def run(cache, info, stdout, duration, skip=None):
    """The summary for a report, from the open analysis cache."""
    if 'jumps' in cache:
        found = json.loads(str(cache['jumps']))
    else:
        trace = stdout.with_name('trace.jsonl')
        if not trace.is_file():
            return None
        found = read(trace, info['capture_start'])
    return summarize(found, info, cache['motion'], duration, skip, cache['seen'] if 'seen' in cache else None)


def _number(value, least=0.):
    return type(value) in (int, float) and math.isfinite(value) and least <= value <= 1e10


def _listed(rows, key):
    return isinstance(rows, list) and all(isinstance(row, dict) and _number(row.get('recording_s'))
                                          and _number(row.get(key)) for row in rows)


def _usable(serial, row):
    return (isinstance(serial, str) and bool(serial) and isinstance(row, dict)
            and all(type(row.get(key)) is int and row[key] >= 0 for key in ('jumps', 'large_jumps', 'freezes'))
            and _listed(row.get('largest_jumps'), 'distance_m') and _listed(row.get('longest_freezes'), 'duration_s')
            and all(_number(freeze.get('light_share', 0)) for freeze in row['longest_freezes'])
            and bool(row['jumps']) == bool(row['largest_jumps']) and bool(row['freezes']) == bool(row['longest_freezes'])
            and _number(row.get('path_jump_s')) and isinstance(row.get('path'), list) and len(row['path']) <= PATH_POINTS
            and all(isinstance(point, list) and len(point) == 3 and all(_number(x, -FAR) for x in point)
                    for point in row['path']))


def devices(section, *, every=False):
    """The jumping and freezing devices of a report's replay part. None: not measured, as in an older report. every: also
    those that SteamVR did not get."""
    found = section.get('jumps') if isinstance(section, dict) else None
    rows = found.get('devices') if isinstance(found, dict) else None
    if not isinstance(rows, dict) or not all(_usable(serial, row) for serial, row in rows.items()):
        return None
    unseen = frozenset() if every else wear.not_received(section)
    return {serial: row for serial, row in rows.items() if serial not in unseen}


def left_out(section, serial):
    """The large jumps and freezes of a device that are not among its numbers because it was not worn."""
    row = section.get('jumps') if isinstance(section, dict) else None
    for key in ('left_out', 'devices', serial):
        row = row.get(key) if isinstance(row, dict) else None
    if (not isinstance(row, dict) or not _number(row.get('largest_jump_m') or 0)
            or any(type(row.get(key)) is not int or row[key] < 0 for key in ('large_jumps', 'freezes'))):
        return dict(large_jumps=0, freezes=0, largest_jump_m=None)
    return row


def events(section):
    """Every large jump and every freeze that a report lists, as events for the timeline."""
    for device, row in (devices(section) or {}).items():
        for jump in row['largest_jumps']:
            if large(jump['distance_m']):
                yield dict(kind='jump', device=device, start_s=jump['recording_s'], end_s=jump['recording_s'],
                           distance_m=jump['distance_m'], severity=60 + min(39., jump['distance_m']))
        for freeze in row['longest_freezes']:
            yield dict(kind='freeze', device=device, start_s=freeze['recording_s'],
                       end_s=freeze['recording_s'] + freeze['duration_s'], duration_s=freeze['duration_s'],
                       severity=60 + min(.09, freeze['duration_s'] / 100))
