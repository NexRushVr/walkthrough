"""What the live driver gave SteamVR while a session was recorded.

openhouse writes recording-<date>-<time>.driver.jsonl.gz next to a recording and into a Record session zip: the
poses it published (at most 100 a second for most devices, each one for the main tracker of a pair, and every change
of state), its log events and, in newer builds, poll, tracker-group and haptic rows. A replay is a new calculation
from the recording. This file shows what the driver reported at the time.

Pose rows are printed by the driver with a fixed key order and 0/1 flags (recorder.hpp). The pose of a tracker
group's primary and, since the middle of December 2026, the events are printed with sorted keys and true/false.
Both are read here by key, never by position.
"""

from array import array
from dataclasses import dataclass, field, replace
import gzip
from html import escape
from itertools import chain
import json
import math
from pathlib import Path
import re
import zlib

import numpy as np

from . import wear
from .recording import inflated
from .replay import RunCancelled, check_cancel, worker_cancel
from .report import recording_time, table

STATES = ('tracking', 'coasting', 'lost', 'starting', 'off')
TRACKING, COASTING, LOST, STARTING, OFF = range(5)
OUT_OF_RANGE = 201   # TrackingResult::RunningOutOfRange. With a valid pose that is not held: coasting.
# A jump is a move of the published position that the published speed does not explain.
MAX_STEP_S = .25     # two poses further apart are a silence in the log, not a step
LIMB_ACCEL = 50.     # m/s2, about 5 g: how much the speed may change between two poses and still be motion
STEP_M = .01         # one step this far from where the speed put it starts or continues a jump
JUMP_M = .05         # how far the position must end up, or flicker, from where the motion led
GLIDE_S = .1         # the driver spreads a correction over a few poses: steps this close together are one jump
SETTLE_S = 1.        # after a device is found, the driver settles its pose and the room: that is no jump either
SILENCE_S = 2.       # a tracked device is logged many times a second. After this long, what it did is not known
FRAME_STEP = 2e-5    # metres or quaternion units: a smaller difference between two host frames is print rounding
LISTED = 20          # longest episodes and largest jumps kept per device in a report
NOTICEABLE_S = 1.    # coasting or lost time in a session below this is not worth a finding
AWAY_S, AWAY_SHARE = 5., .1  # clearly part of the session: this long, or this share of a short one
STEADY = .9  # tracked for this share of the time it was on: nearly all the while
SLACK_S = 60.        # a log that ends this long before its recording, or starts this long after, is on another clock
# The log is optional and can be damaged or edited. What no driver writes is dropped, and the rest still counts.
FAR = 1e4            # metres, m/s or seconds of offset. No real pose holds a larger number
LATEST = 1e10        # seconds: the host clock counts from the start of the PC, or at most from 1970
STRAY_S = 60.        # a row this far from the one before it needs the next row to go on from there
ALONE_S = 3600.      # or, when everything was off and few rows were written, to follow within this time
MAX_DEVICES = 64     # as many as SteamVR tracks
MAX_NAME = 64        # characters of a serial
MAX_LINE = 1 << 20   # bytes. A longer line has lost its end
ROOM = re.compile(r'(?:using )?room\b', re.I)
COUNT, NUMBER = r'(\d{1,9})', r'(\d{1,9}(?:\.\d+)?)'  # a longer number is damage
SOLVE = re.compile(rf'room solve: {COUNT} keyframes \({COUNT} rejected\), {COUNT} samples, rms {NUMBER} urad')
MOVED = re.compile(rf'room solve: moved {NUMBER} mm {NUMBER} deg')
CHANGE = re.compile(r'(\S+): (tracking|coasting|lost|disconnected|uninitialized|acquiring) -> '
                    r'(tracking|coasting|lost|disconnected|uninitialized|acquiring)\s*$')
OFFLINE = re.compile(r'(\S+?):? disconnected\s*$')
DETACHED = re.compile(r'(LHR-[0-9A-F]{8}): disconnected from Doorman Dongle \S+ slot \d+\s*$')
PAIR = re.compile(rb'"pair":\["([^"\\]{1,64})","([^"\\]{1,64})"\]')  # two trackers as one. SteamVR gets the first
TITLE = 'While you recorded'
DIFFERENCE = ('This is what the driver reported live while you recorded. The replay is a new calculation from the '
              'same recording. Replays vary a little from run to run, so a small difference means nothing. Another '
              'driver version or room map can change the replay more.')
CLEAN = 'No device jumped, or coasted or lost tracking for a second or more.'
WHOLE = 'The table covers the whole recording, also time in which a tracker was not worn.'
STOPS_EARLY = 'The driver log stops early, so the rest of the recording is not known.'
NO_SESSION_LOG = ('No log of the whole session. What the driver did during the recording is under While you '
                  'recorded.')
UNREADABLE = ('The driver log saved with this recording could not be read, so what the driver did live is not '
              'shown.')


@dataclass
class Device:
    """One device as SteamVR was given it. Times are on the driver's host clock, as in the file."""
    rows: int = 0
    first: float = 0.          # its first row
    seconds: dict = field(default_factory=lambda: dict.fromkeys(STATES, 0.))
    coasting: list = field(default_factory=list)   # (start, seconds)
    lost: list = field(default_factory=list)       # (start, seconds): held in place, or hidden
    jumps: list = field(default_factory=list)      # (time, metres)
    runs: list = field(default_factory=list)       # (index into STATES, start, end), all of its time
    t: np.ndarray = None       # the published poses at a reduced rate: time,
    pos: np.ndarray = None     # position in SteamVR's frame (NaN while the pose was not valid)
    state: np.ndarray = None   # and the index into STATES


@dataclass
class Sidecar:
    path: Path
    devices: dict = field(default_factory=dict)   # by serial, in the order they first appear
    room: list = field(default_factory=list)      # (time, level, text) of every room line, as logged
    solves: list = field(default_factory=list)    # the room solver's own numbers, one row per solve
    world: list = field(default_factory=list)     # (time, x, y, z, qw, qx, qy, qz): each new host frame
    first_t: float = None
    last_t: float = None
    complete: bool = True      # False: the file was cut off or damaged, and this is what came before
    pose_rows: int = 0
    events: int = 0
    skipped: int = 0           # pose and event rows that could not be read
    from_events: bool = False  # no poses in the file: coasting and lost come from the state events
    pairs: dict = field(default_factory=dict)  # second tracker of a pair -> the main one
    detached: list = field(default_factory=list)  # (device, time), no receiver IDs

    @property
    def span_s(self):
        return self.last_t - self.first_t


class _Track:
    """Running state for one device."""
    __slots__ = ('rows', 'first', 'last', 'state', 'since', 'seconds', 'coasting', 'lost', 'jumps', 'found',
                 'runs', 'previous', 'burst', 'mark', 't', 'xyz', 'states')

    def __init__(self):
        self.rows = 0
        self.first = self.last = self.state = self.since = None
        self.found = self.previous = self.burst = self.mark = None
        self.seconds = [0.] * len(STATES)
        self.coasting, self.lost, self.jumps, self.runs = [], [], [], []
        self.t, self.xyz, self.states = array('d'), array('f'), bytearray()

    def enter(self, state, t):
        if self.state is not None:
            length = max(0., t - self.since)
            self.seconds[self.state] += length
            if length:
                self.runs.append((self.state, self.since, self.since + length))
            if length and self.state in (COASTING, LOST):
                (self.coasting if self.state == COASTING else self.lost).append((self.since, length))
        self.state, self.since = state, t

    def heard(self, t):
        """Note a pose row. What a device did before a long silence, or a step of the clock, is not guessed on."""
        last, self.last = self.last, t
        if last is None:
            self.first = t
        elif t - last < -SILENCE_S or t - last > SILENCE_S and self.state <= COASTING:
            self.first = min(self.first, t)
            self.leave(last, t)
            self.previous = None
            self.settle()

    def leave(self, last, t):
        """End the state of the last row at t, or earlier when the log fell silent."""
        if last is not None:
            if t < last:
                t = last
            elif self.state <= COASTING:
                t = min(t, last + SILENCE_S)
        self.enter(None, t)

    def step(self, t, when, x, y, z, vx, vy, vz):
        """Compare a tracked pose with the one before it. `when` is the time the pose is for."""
        previous = self.previous
        if previous is None:
            self.found = t
        elif t - self.found >= SETTLE_S:
            dt = when - previous[0]
            if dt <= 0:
                return  # published again, or out of order: keep the earlier pose
            if dt <= MAX_STEP_S:
                # Where the last pose and the mean of both speeds put it, against where it is.
                ux = x - previous[1] - .5 * (vx + previous[4]) * dt
                uy = y - previous[2] - .5 * (vy + previous[5]) * dt
                uz = z - previous[3] - .5 * (vz + previous[6]) * dt
                allowed = STEP_M + .5 * LIMB_ACCEL * dt * dt
                over = ux * ux + uy * uy + uz * uz > allowed * allowed
                burst = self.burst
                if burst is not None:
                    burst[1] = t if over else burst[1]
                    burst[2] += ux
                    burst[3] += uy
                    burst[4] += uz
                    burst[5] = max(burst[5], math.sqrt(burst[2] ** 2 + burst[3] ** 2 + burst[4] ** 2))
                elif over:
                    self.burst = [t, t, ux, uy, uz, math.sqrt(ux * ux + uy * uy + uz * uz)]
        self.previous = (when, x, y, z, vx, vy, vz)

    def settle(self, t=None):
        """Close a jump once the driver has stopped correcting. Without a time: now."""
        burst = self.burst
        if burst is not None and (t is None or t - burst[1] > GLIDE_S):
            if burst[5] >= JUMP_M:
                self.jumps.append((burst[0], burst[5]))
            self.burst = None

    def result(self, end):
        self.leave(self.last, end)
        self.settle()
        return Device(self.rows, self.first, dict(zip(STATES, self.seconds)), self.coasting, self.lost, self.jumps,
                      self.runs, np.asarray(self.t), np.asarray(self.xyz, np.float32).reshape(-1, 3),
                      np.frombuffer(bytes(self.states), np.uint8))


def _frame(world):
    """SteamVR's frame from the driver's: the translation and the rows of the rotation."""
    x, y, z, qw, qx, qy, qz = world
    n = math.sqrt(qw * qw + qx * qx + qy * qy + qz * qz) or 1.
    qw, qx, qy, qz = qw / n, qx / n, qy / n, qz / n
    return (x, y, z,
            1 - 2 * (qy * qy + qz * qz), 2 * (qx * qy - qw * qz), 2 * (qx * qz + qw * qy),
            2 * (qx * qy + qw * qz), 1 - 2 * (qx * qx + qz * qz), 2 * (qy * qz - qw * qx),
            2 * (qx * qz - qw * qy), 2 * (qy * qz + qw * qx), 1 - 2 * (qx * qx + qy * qy))


def _rows(path, cancel, log):
    """Lists of the lines that hold a pose or an event, up to the end of the file or to where a cut-off or
    damaged file stops. Poll, tracker-group and haptic rows, most of a newer file, are dropped here."""
    try:
        with open(path, 'rb') as file, inflated(file, least=0) as stream:
            rest, endless = b'', False
            while block := stream.read(1 << 20):
                check_cancel(cancel)
                lines = (rest + block).split(b'\n')
                rest = lines.pop()
                if endless:  # still inside a line that was given up
                    if not lines:
                        rest = b''
                        continue
                    del lines[0]
                if endless := len(rest) > MAX_LINE:
                    rest, log.complete = b'', False
                for names in set(PAIR.findall(block)):
                    main, second = (name.decode('ascii', 'replace') for name in names)
                    if _named(main) and _named(second) and len(log.pairs) < MAX_DEVICES:
                        log.pairs[second] = main
                yield [line for line in lines if b'"pose"' in line or b'"event"' in line]
            if stream.raw.cut is not None:
                log.complete = False  # a cut-off recording's driver log is cut off too, inside its last line
            elif rest:
                yield [rest]
    except (EOFError, gzip.BadGzipFile, zlib.error, OSError):
        log.complete = False


def _named(serial):
    """Whether this can be a device's name. It ends up on pages, so it has to be plain text."""
    return type(serial) is str and 0 < len(serial) <= MAX_NAME and serial.isascii() and serial.isprintable()


def _parsed(lines, log):
    """(time, row) of every usable pose and event row. The others are counted: cut or joined lines, a wrong type,
    or a number that no driver writes."""
    for line in lines:
        try:
            row = json.loads(line)
            t = row['t']
            if 'pose' in row:
                (x, y, z), (vx, vy, vz), world = row['p'], row['v'], row['world']
                largest = (abs(x) + abs(y) + abs(z) + abs(vx) + abs(vy) + abs(vz) + sum(map(abs, world))
                           + abs(row['result']) + abs(row.get('offset', 0.)))
                # A comparison with NaN is false, so this refuses it too.
                usable = (largest <= FAR and type(world) is list and len(world) == 7 and _named(row['pose'])
                          and 'valid' in row and 'held' in row and 'connected' in row)
            else:
                usable = type(row['event']) is str
            if not (usable and -LATEST < t < LATEST):
                raise ValueError
        except (ValueError, KeyError, TypeError, OverflowError, RecursionError):
            log.skipped += 1
            continue
        yield t, row


def _one_clock(rows, log):
    """Drop a lone row whose time fits neither the row before nor the row after it. One damaged number must not
    stretch the session. Where the rows go on from the new time, the log has a gap and both sides are kept."""
    last = held = None
    for item in rows:
        t = item[0]
        if held is not None:
            step = t - held[0]
            if -STRAY_S <= step <= (STRAY_S if last is None or held[0] < last else ALONE_S):
                last = held[0]
                yield held
            else:
                log.skipped += 1
            held = None
        if last is None or not -STRAY_S <= t - last <= STRAY_S:
            held = item
        else:
            last = t
            yield item
    if held is not None:
        if last is None or 0 < held[0] - last <= ALONE_S:
            yield held
        else:
            log.skipped += 1


def read(path, *, pose_hz=10., cancel=None):
    """Read a recording's driver log. None if it has no pose or event row that can be used.

    pose_hz is the rate of each device's pose timeline. 0 keeps none. Jumps are always found at the full rate.
    """
    log = _read(path, pose_hz, cancel)
    return None if log.first_t is None else log


def _read(path, pose_hz, cancel):
    """As read(), but a log without a usable row comes back too, to tell an empty one from a damaged one."""
    if cancel is None:
        cancel = worker_cancel.get()  # a desktop worker can stop a long read, as in the other report loops
    log = Sidecar(Path(path))
    tracks, changes = {}, {}
    last_world = frame = other_world = other_frame = None
    base = None
    for t, row in _one_clock(_parsed(chain.from_iterable(_rows(log.path, cancel, log)), log), log):
        if base is None:
            base = log.first_t = log.last_t = t
        elif t > log.last_t:
            log.last_t = t
        elif t < log.first_t:
            log.first_t = t  # events are queued from another thread and can land a little out of order
        if 'pose' not in row:
            log.events += 1
            text = row['event']
            if ROOM.match(text):
                log.room.append((t, row.get('level') if type(row.get('level')) is str else None, text))
                if match := SOLVE.match(text):
                    log.solves.append(dict(t=t, keyframes=int(match[1]), rejected=int(match[2]),
                                           samples=int(match[3]), rms_urad=float(match[4]), moved_mm=None,
                                           moved_deg=None))
                elif match := MOVED.match(text):
                    if not log.solves or log.solves[-1]['moved_mm'] is not None or t - log.solves[-1]['t'] > 1:
                        log.solves.append(dict(t=t, keyframes=None, rejected=None, samples=None, rms_urad=None))
                    log.solves[-1].update(moved_mm=float(match[1]), moved_deg=float(match[2]))
            elif match := DETACHED.match(text):
                log.detached.append((match[1], t))
            elif match := CHANGE.match(text) or OFFLINE.match(text):
                if _named(match[1]) and (match[1] in changes or len(changes) < MAX_DEVICES):
                    # Without a new state it was switched off, and is no longer lost.
                    changes.setdefault(match[1], []).append((t, match[3] if match.re is CHANGE else 'disconnected'))
            continue
        serial, world, result = row['pose'], row['world'], row['result']
        track = tracks.get(serial)
        if track is None:
            if len(tracks) >= MAX_DEVICES:
                log.skipped += 1
                continue
            track = tracks[serial] = _Track()
        log.pose_rows += 1
        if world != last_world:
            if world == other_world:
                # Two row styles print the same frame with different digits. Keep both at hand.
                last_world, frame, other_world, other_frame = other_world, other_frame, last_world, frame
            else:
                other_world, other_frame, last_world, frame = last_world, frame, world, _frame(world)
                if not log.world or max(abs(a - b) for a, b in zip(world, log.world[-1][1:])) > FRAME_STEP:
                    log.world.append((t, *map(float, world)))
        ox, oy, oz, a, b, c, d, e, f, g, h, i = frame
        (x, y, z), (vx, vy, vz) = row['p'], row['v']
        x, y, z = ox + a * x + b * y + c * z, oy + d * x + e * y + f * z, oz + g * x + h * y + i * z
        track.rows += 1
        track.heard(t)
        if not row['connected']:
            state = OFF
        elif row['held']:
            state = LOST
        elif row['valid']:
            state = COASTING if result == OUT_OF_RANGE else TRACKING
        else:
            state = LOST if result == OUT_OF_RANGE else STARTING
        if state != track.state:
            track.enter(state, t)
        if state <= COASTING:
            track.step(t, t + row.get('offset', 0.), x, y, z, a * vx + b * vy + c * vz, d * vx + e * vy + f * vz,
                       g * vx + h * vy + i * vz)
            track.settle(t)
        else:
            # Held, hidden or off. Finding the device again after that is no jump.
            track.previous = None
            track.settle()
        if pose_hz:
            mark = int((t - base) * pose_hz + 1e-6)
            if mark != track.mark:
                track.mark = mark
                track.t.append(t)
                track.xyz.extend((x, y, z) if row['valid'] else (math.nan, math.nan, math.nan))
                track.states.append(state)
    if not tracks:
        # A build that wrote its events without poses. Its state changes still tell coasting from lost.
        log.from_events = True
        names = {'tracking': TRACKING, 'coasting': COASTING, 'lost': LOST, 'disconnected': OFF}
        for serial, rows in changes.items():
            track = tracks[serial] = _Track()
            track.first = min(t for t, _ in rows)
            for t, state in rows:
                track.enter(names.get(state, STARTING), t)
    log.devices = {serial: track.result(log.last_t) for serial, track in tracks.items()}
    return log


def _seconds(value):
    return round(value, 3)


def _longest(episodes, origin):
    rows = sorted(episodes, key=lambda row: (-row[1], row[0]))[:LISTED]
    return [dict(t=_seconds(start - origin), duration_s=_seconds(length)) for start, length in rows]


def _recorded(log, start, end):
    """The log as if it held the recorded time only. It can begin minutes before a recording that was cut shorter, and
    what the driver did then did not happen while recording."""
    first, last = max(log.first_t, start), min(log.last_t, end)
    if last <= first or (first, last) == (log.first_t, log.last_t):
        return log
    devices = {}
    for serial, device in log.devices.items():
        runs = [(state, max(a, first), min(b, last)) for state, a, b in device.runs if max(a, first) < min(b, last)]
        coasting, lost = ([(a, b - a) for kind, a, b in runs if kind == state] for state in (COASTING, LOST))
        devices[serial] = replace(
            device, first=min(max(device.first, first), last), runs=runs, coasting=coasting, lost=lost,
            seconds={name: sum(b - a for kind, a, b in runs if kind == i) for i, name in enumerate(STATES)},
            jumps=[(t, size) for t, size in device.jumps if first <= t <= last])
    return replace(log, first_t=first, last_t=last, devices=devices,
                   solves=[row for row in log.solves if first <= row['t'] <= last],
                   world=log.world[:1] + [row for row in log.world[1:] if first < row[0] <= last])


def summarize(log, recording_start=None, duration=None, not_worn=None):
    """The numbers a report keeps: no log text, no file name. None when the log shows no device.
    not_received lists devices that SteamVR did not get in the whole recording, and the main tracker of their pair.

    Times count from the first row of the log. recording_offset_s is that row's time in the recording, or None
    when the recording's start cannot be placed on the log's clock. What lies outside the recording is left out when
    its length is known. Without that, the offset is negative when the log starts earlier. uncovered_s is the part of the recording after the log's last row, or None like the
    offset or without the recording's length.

    not_worn: device -> [(start, end)] in recording seconds. A device that did something then gets its numbers
    without that time too, under worn.
    """
    if log is None or not log.devices:
        return None
    offset = uncovered = None
    if type(recording_start) in (int, float) and math.isfinite(recording_start) and recording_start > 0:
        # The log opens with the recording. The recording's own clock starts at its first report, which can be
        # much later when the devices were still off. So the two only have to overlap.
        known = type(duration) in (int, float) and math.isfinite(duration) and duration > 0
        end = recording_start + (duration if known else 0)
        if log.first_t <= end + SLACK_S and log.last_t >= recording_start - SLACK_S:
            log = _recorded(log, recording_start, end) if known else log
            offset = _seconds(log.first_t - recording_start)
            uncovered = _seconds(max(0., end - log.last_t)) if known else None
    devices, never = {}, []
    for serial, device in log.devices.items():
        found = device.seconds['tracking'] + device.seconds['coasting'] + device.seconds['lost']
        starting, off = device.seconds['starting'], device.seconds['off']
        if not found and starting < NOTICEABLE_S:
            if not log.from_events:
                never.append(dict(device=serial, main=log.pairs.get(serial)))
            continue  # never on, such as the second tracker of a pair
        if not log.from_events:
            off += device.first - log.first_t  # the driver had no contact with it yet
        jumps = sorted(device.jumps, key=lambda row: (-row[1], row[0]))
        devices[serial] = dict(
            pose_rows=device.rows, tracking_s=_seconds(device.seconds['tracking']),
            coasting_s=_seconds(device.seconds['coasting']), coasting_episodes=len(device.coasting),
            longest_coasting_s=_seconds(max((length for _, length in device.coasting), default=0.)),
            lost_s=_seconds(device.seconds['lost']), lost_episodes=len(device.lost),
            # On but not found yet, not connected, and time the log says nothing about: all six add up to span_s.
            starting_s=_seconds(starting), off_s=_seconds(off),
            unknown_s=_seconds(max(0., log.span_s - found - starting - off)),
            # Without poses the jumps were not measured. That is not the same as none.
            jumps=None if log.from_events else len(jumps),
            largest_jump_m=_seconds(jumps[0][1]) if jumps else None,
            longest_coasting=_longest(device.coasting, log.first_t), longest_lost=_longest(device.lost, log.first_t),
            largest_jumps=[dict(t=_seconds(t - log.first_t), distance_m=_seconds(size)) for t, size in jumps[:LISTED]])
        spans = [(recording_start + a, recording_start + b) for a, b in (not_worn or {}).get(serial, ())]
        if offset is not None and spans:
            row, part = devices[serial], _worn_part(device, spans, log.from_events)
            if any(row[key] != value for key, value in part.items()):
                row['worn'] = part
    moves = [row['moved_mm'] for row in log.solves if row['moved_mm'] is not None]
    turns = [row['moved_deg'] for row in log.solves if row['moved_deg'] is not None]
    rms = [row['rms_urad'] for row in log.solves if row['rms_urad'] is not None]
    room = dict(solves=len(log.solves), largest_move_mm=max(moves, default=None),
                largest_turn_deg=max(turns, default=None), largest_rms_urad=max(rms, default=None),
                frame_changes=max(0, len(log.world) - 1))
    if not devices:
        return None
    # Some builds log the pair but write poses only for its main tracker.
    if not log.from_events:
        never.extend(dict(device=second, main=main) for second, main in log.pairs.items()
                     if second not in log.devices and main in devices)
    live = dict(span_s=_seconds(log.span_s), recording_offset_s=offset, uncovered_s=uncovered,
                complete=log.complete, pose_rows=log.pose_rows, devices=devices, room=room)
    # Only a log of the whole recording can tell that.
    if never and covers(live):
        live['not_received'] = never
    return live


def covers(live):
    """Whether the log covers the whole recording, but for a moment."""
    return live.get('uncovered_s') is not None and not _clearly(live, max(0., live['recording_offset_s']) + live['uncovered_s'])


def _worn_part(device, spans, from_events):
    """The same numbers without the time in which the device was not worn: [(start, end)] on the clock of the log."""
    def left(episodes):
        return [counts for start, length in episodes if (counts := wear.counted_part(length, max(0., length - sum(
            max(0., min(start + length, b) - max(start, a)) for a, b in spans))))]

    coasting, lost = left(device.coasting), left(device.lost)
    jumps = [size for t, size in device.jumps if not any(a <= t <= b for a, b in spans)]
    return dict(coasting_s=_seconds(sum(coasting)), coasting_episodes=len(coasting),
                lost_s=_seconds(sum(lost)), lost_episodes=len(lost), jumps=None if from_events else len(jumps),
                largest_jump_m=_seconds(max(jumps)) if jumps else None)


def report(path, recording_start=None, duration=None, cancel=None, not_worn=None, *, detached=None):
    """Read the driver log of a recording for its report. None: nothing to show, as without the file.
    not_worn: device -> [(start, end)] in recording seconds.

    The log is optional. Whatever goes wrong with it costs this section and never the report.
    """
    try:
        log = path if isinstance(path, Sidecar) else _read(path, 0, cancel)
        if log.first_t is None:
            if log.skipped or not log.complete:
                raise ValueError
            return None
        live = summarize(log, recording_start, duration, not_worn)
        if live is not None:
            # Everything the report says about it later is tried here, where a failure still has a way out.
            json.dumps(live, allow_nan=False)
            if not usable(live):
                raise ValueError
            for row in live['devices'].values():
                statement(live, row)
            _page(live, None)
            if detached is not None and live['recording_offset_s'] is not None:
                detached.extend((name, t - recording_start) for name, t in log.detached
                                if name in live['devices'] and t >= recording_start)
        return live
    except RunCancelled:
        raise
    except Exception:
        return dict(failed=True)


def failed(live):
    """Whether a report says that the driver log of its recording could not be read."""
    return isinstance(live, dict) and live.get('failed') is True


def usable(live):
    """A report's while_recording section, or None when it is missing or not as summarize() writes it.

    Report files can be older, or edited. Everything that shows the section asks here first.
    """
    def number(value, *, optional=False, signed=False):
        if value is None:
            return optional
        return type(value) in (int, float) and (-LATEST if signed else 0) <= value < 2 * LATEST

    def count(value, *, optional=False):
        return optional if value is None else type(value) is int and 0 <= value < 2 * LATEST

    def rows(value, size):
        return isinstance(value, list) and all(isinstance(row, dict) and number(row.get('t'), signed=True)
                                               and number(row.get(size)) for row in value)

    if not isinstance(live, dict) or not number(live.get('span_s')):
        return None
    devices, room, never = live.get('devices'), live.get('room', {}), live.get('not_received', [])
    if not isinstance(never, list) or not all(isinstance(row, dict) and _named(row.get('device')) and
                                              (row.get('main') is None or _named(row['main'])) for row in never):
        return None
    if (not isinstance(devices, dict) or not devices or not isinstance(room, dict)
            or not number(live.get('recording_offset_s'), optional=True, signed=True)
            or not number(live.get('uncovered_s'), optional=True)
            or not count(room.get('solves'), optional=True) or not number(room.get('largest_move_mm'), optional=True)):
        return None
    for row in devices.values():
        part = row.get('worn', {}) if isinstance(row, dict) else None
        if not isinstance(part, dict) or part and not (
                number(part.get('coasting_s')) and number(part.get('lost_s'))
                and count(part.get('coasting_episodes')) and count(part.get('lost_episodes'))
                and count(part.get('jumps'), optional=True) and number(part.get('largest_jump_m'), optional=True)):
            return None
        if not (isinstance(row, dict)
                and all(number(row.get(key)) for key in ('tracking_s', 'coasting_s', 'lost_s', 'starting_s', 'off_s',
                                                         'unknown_s', 'longest_coasting_s'))
                and all(count(row.get(key)) for key in ('coasting_episodes', 'lost_episodes'))
                and count(row.get('jumps'), optional=True) and number(row.get('largest_jump_m'), optional=True)
                and rows(row.get('longest_coasting'), 'duration_s') and rows(row.get('longest_lost'), 'duration_s')
                and rows(row.get('largest_jumps'), 'distance_m')):
            return None
    return live


def worn(row):
    """A device's row of a usable section with only the numbers from while it was worn, as far as the report can
    tell. The lists of its longest episodes and largest jumps keep them all."""
    return dict(row, **row.get('worn', {}))


def replay_coasting(section, *, while_worn=False):
    """Seconds and episodes of coasting per device in a report's replay section. None where a time is unknown."""
    states = ('tracking', 'coasting', 'lost', 'disconnected', 'acquiring')
    totals, current, unknown = {}, {}, set()
    timeline = section.get('timeline') if isinstance(section, dict) else None
    offset = section.get('recording_offset_s') if while_worn and isinstance(section, dict) else None
    offset = offset if type(offset) in (int, float) and math.isfinite(offset) else None
    for event in timeline if isinstance(timeline, list) else ():
        if not isinstance(event, dict):
            continue
        device, kind, t = event.get('device'), event.get('kind'), event.get('t')
        if type(kind) is not str or kind not in states or type(device) is not str:
            continue
        if type(t) not in (int, float) or not math.isfinite(t):
            unknown.add(device)
            continue
        total = totals.setdefault(device, [0., 0])
        if (start := current.pop(device, None)) is not None:
            length = counts = max(0., t - start)
            if offset is not None:
                counts = wear.counted_part(length, wear.worn_seconds(section, device, start + offset, t + offset))
            total[0] += counts
            total[1] -= length > 0 and not counts
        if kind == 'coasting':
            current[device] = t
            total[1] += 1
    unknown.update(current)  # still in that state when the replay ended: nothing says for how long
    return {device: None if device in unknown else (_seconds(total[0]), total[1]) for device, total in totals.items()}


def replay_lost(section, *, while_worn=False):
    """Use the same interruptions as Overview. Coasting after a loss is still waiting for tracking to return."""
    from . import verdicts

    if not isinstance(section, dict) or not isinstance(section.get('timeline'), list):
        return {}
    totals = {}
    for event in section['timeline']:
        if isinstance(event, dict) and isinstance(device := event.get('device'), str):
            totals.setdefault(device, None)
            if event.get('kind') == 'tracking':
                totals[device] = (0., 0)
    if not isinstance(section.get('losses'), list):
        return {}
    for loss in wear.interruptions(section):
        if not verdicts.valid_loss(loss):
            return {}
        device = loss['device']
        if not totals.get(device):
            continue
        length = wear.lost_seconds(loss) if while_worn else loss['duration_s']
        if length is None:
            totals[device] = None
        elif length:
            seconds, count = totals[device]
            totals[device] = (seconds + length, count + 1)
    return totals


def affected(row):
    """Whether a device's live numbers are worth a line: a jump, or a second or more without light, while worn."""
    row = worn(row)
    return bool(row['jumps']) or max(row['coasting_s'], row['lost_s']) >= NOTICEABLE_S


def ranked(live):
    """Affected devices of a usable section, the worst first: lost for clearly part of the session, then by jumps.
    Being found again after a loss is no jump, so the jumps alone would put a long loss last."""
    def rank(item):
        row = worn(item[1])
        lost = row['lost_s'] if _clearly(live, row['lost_s']) else 0.
        return -lost, -(row['jumps'] or 0), -(row['coasting_s'] + row['lost_s'])

    return sorted(((serial, row) for serial, row in live['devices'].items() if affected(row)), key=rank)


def _clearly(live, seconds):
    """Whether this much of the session is worth a word: 5 seconds, or a tenth of a short session."""
    return seconds >= max(NOTICEABLE_S, min(AWAY_S, AWAY_SHARE * live['span_s']))


def away(live, row):
    """Whether a device was off, out of reach or not found yet for clearly part of the session. People switch
    trackers off, so this is no fault. But nothing can be said about its tracking in that time."""
    return _clearly(live, row['off_s'] + row['starting_s'])


def has_left_out(live):
    """Whether some device did something while it was not worn, which only the table counts."""
    return any(row.get('worn') for row in live['devices'].values())


def gaps(live):
    """Whether the log says nothing about some device for clearly part of the session."""
    return any(_clearly(live, row['unknown_s']) for row in live['devices'].values())


def stops_early(live):
    """Whether a cut-off or damaged log misses clearly part of the recording, or nobody can tell. A log that was only
    cut as the recording ended misses nothing."""
    if live.get('complete', True) is True:
        return False
    missing = live.get('uncovered_s')
    return missing is None or _clearly(live, missing)


def notable(live):
    """Devices of a usable section that need a sentence: the affected ones, then those that were away or have
    something left out."""
    rest = [(serial, row) for serial, row in live['devices'].items()
            if not affected(row) and (away(live, row) or _clearly(live, row['unknown_s'])
                                      or affected(dict(row, worn={})))]
    return ranked(live) + rest


def _count(n, word):
    return f'{n:,} {word}' if n == 1 else f'{n:,} {word}s'


def _length(seconds):
    """A length of time in plain words."""
    if seconds < 120:
        return f'{seconds:.1f} seconds'
    return f'{seconds / 60:.1f} minutes' if seconds < 7200 else f'{seconds / 3600:.1f} hours'


def _share(seconds, span, *, on=False):
    """13.8 of 62 seconds, 3.2 seconds of 8.9 minutes, or 3.9 of the 38 seconds it was on."""
    part, total = _length(seconds), _length(span)
    if 10 <= span < 120:
        total = f'{span:.0f} seconds'
    if part.split()[1] == total.split()[1]:
        part = part.split()[0]
    return f'{part} of the {total} it was on' if on else f'{part} of {total}'


def statement(live, row):
    """What one device of a usable section did, in plain words, such as: While you recorded, this device was
    coasting for 13.8 of 62 seconds and jumped 35 times, by up to 42 cm."""
    whole, row = row, worn(row)
    found = whole['tracking_s'] + whole['coasting_s'] + whole['lost_s']
    # Coasting counts against the time the device was on. Only then does a short session on it show as one.
    short = _clearly(live, row['off_s'] + row['unknown_s'])
    parts = []
    if row['coasting_s'] >= .05:
        # How long it was on is no measure for a part of that time.
        parts.append('was coasting for ' + (_length(row['coasting_s']) if row.get('worn') else
                                            _share(row['coasting_s'], found + row['starting_s'], on=short)))
    if row['lost_s'] >= .05:
        times = row['lost_episodes']
        parts.append(f"lost tracking {_count(times, 'time')} ({_length(row['lost_s'])} in all)" if times > 1 else
                     f"lost tracking for {_length(row['lost_s'])}")
    if row['jumps']:
        size = row['largest_jump_m']
        far = f", by up to {size * 100:.0f} cm" if size else ''
        parts.append(f"jumped {_count(row['jumps'], 'time')}{far}")
    if not found:
        text = f"was on for {_length(row['starting_s'])}, but the driver did not find its position"
    elif not parts:
        text = 'did not coast or lose tracking' if row['jumps'] is None else 'did not coast, lose tracking or jump'
        text += ' while it was worn' if row.get('worn') else ' while it was on' if short else ''
    else:
        text = ' and '.join(parts) if len(parts) < 3 else f'{parts[0]}, {parts[1]} and {parts[2]}'
    if found and row['jumps'] is None:
        text += '. This driver log has no poses, so jumps could not be counted'
    text = f'While you recorded, this device {text}.{_left_out(whole, row)}'
    if away(live, row):
        rest = []
        if row['off_s'] >= NOTICEABLE_S:
            rest.append(f"off or out of wireless reach for {_share(row['off_s'], live['span_s'])}")
        if found and row['starting_s'] >= NOTICEABLE_S:
            rest.append(f"searching for its position for {_length(row['starting_s'])}")
        text += f" It was {' and '.join(rest)}." if rest else ''
    if _clearly(live, row['unknown_s']):
        text += f" The driver log has nothing about it for {_length(row['unknown_s'])}."
    return text


def unseen(row):
    """The one line about a tracker that SteamVR did not get."""
    pair = f"openhouse used it as the second tracker of a pair with {row['main']}. " if row.get('main') else ''
    return f'{pair}SteamVR did not get this tracker while you recorded. So its jumps and interruptions are left out.'


def _left_out(whole, row):
    """What the sentence does not count: it happened while the device was not worn."""
    parts = [f'{_length(gone)} {what}' for key, what in (('coasting_s', 'of coasting'), ('lost_s', 'of lost tracking'))
             if (gone := whole[key] - row[key]) >= .05]
    if gone := (whole['jumps'] or 0) - (row['jumps'] or 0):
        parts.append(_count(gone, 'jump'))
    if not parts:
        return ''
    text = ' and '.join(parts) if len(parts) < 3 else f'{parts[0]}, {parts[1]} and {parts[2]}'
    return f' Time when it was not worn is left out: {text}.'


def replay_note(replay, device):
    """The replay's numbers for the same device, to read next to the live ones. Both count only while it was worn."""
    from .verdicts import seconds

    coasting = replay_coasting(replay, while_worn=True).get(device)
    lost = replay_lost(replay, while_worn=True).get(device)
    if coasting is None or lost is None:
        return ''
    parts = []
    if coasting[1]:
        parts.append(f"coasts for {_length(coasting[0]) if coasting[0] >= .1 else 'less than 0.1 seconds'}")
    if lost[1]:
        parts.append(f"loses tracking for {seconds(lost[0])}" + (' in all' if lost[1] > 1 else ''))
    # A second or so without light on the floor is no reason to speak of being worn.
    left = any((whole := total(replay).get(device)) and whole[0] - counts[0] >= NOTICEABLE_S
               for total, counts in ((replay_coasting, coasting), (replay_lost, lost)))
    text = f" In the replay it {' and '.join(parts) or 'does not coast or lose tracking'}{' while it was worn' * left}."
    if coasting[1] and lost[1]:
        # A return to coasting is still part of the interruption. The live log times the lost state alone.
        waiting = False
        for event in replay['timeline']:
            if not isinstance(event, dict) or event.get('device') != device:
                continue
            kind = event.get('kind')
            if kind in ('lost', 'tracking', 'disconnected'):
                waiting = kind == 'lost'
            elif waiting and kind == 'coasting':
                return text + ' The replay counts the gap until full tracking returns, even if an estimated position comes back first.'
    return text


def render(data):
    """The section of the Driver log page. Empty for a report without the driver log of its recording."""
    live = data.get('while_recording')
    if failed(live):
        return f'<section id="while-recording"><h2>{TITLE}</h2><p>{escape(UNREADABLE)}</p></section>'
    return _page(live, data.get('replay')) if usable(live) else ''


def _page(live, replay):
    section, replay = replay, replay_coasting(replay)
    offset = live.get('recording_offset_s')

    def cell(value, places=1, scale=1.):
        return '-' if value is None else f'{value * scale:,.{places}f}'

    def at(t):
        return f'Recording {recording_time(offset + t, 1)}' if offset is not None else f'Log +{t:.1f} s'

    def off(device, t, length=0.):
        """', not worn' for what the sentences leave out."""
        if offset is None or not live['devices'][device].get('worn'):
            return ''
        if not length:
            return ', not worn' if wear.off_at(section, device, offset + t) else ''
        there = wear.worn_seconds(section, device, offset + t, offset + t + length)
        return '' if wear.counted_part(length, there) else ', not worn'

    rows, moments = [], []
    for device, row in live['devices'].items():
        again = replay.get(device)
        rows.append([device, cell(row['tracking_s']), cell(row['coasting_s']), row['coasting_episodes'],
                     cell(row['longest_coasting_s'], 2), cell(row['lost_s']), cell(row['starting_s']),
                     cell(row['off_s']), 'Not measured' if row['jumps'] is None else row['jumps'],
                     cell(row['largest_jump_m'], 0, 100.), cell(again[0]) if again else '-'])
        for jump in row['largest_jumps']:
            moments.append([device, at(jump['t']), 'Jump' + off(device, jump['t']),
                            f"{jump['distance_m'] * 100:.0f} cm"])
        for kind, name in (('longest_coasting', 'Coasting'), ('longest_lost', 'Lost')):
            for episode in row[kind]:
                moments.append([device, at(episode['t']), name + off(device, episode['t'], episode['duration_s']),
                                f"{episode['duration_s']:.2f} s"])
    cut = '' if live.get('complete', True) is True else (' The driver log is cut off or damaged, so part of the '
                                                         'session can be missing here.')
    silent = ' The driver log has gaps. Time it says nothing about is not in the table.' if gaps(live) else ''
    room = live.get('room', {})
    solved = ''
    if room.get('solves'):
        move = room.get('largest_move_mm')
        solved = (f"<p>The room solver ran {_count(room['solves'], 'time')} while you recorded."
                  + (f' Its result moved by up to {move:g} mm from one run to the next.' if move is not None else '')
                  + '</p>')
    html = [f'<section id="while-recording"><h2>{TITLE}</h2><p>{escape(DIFFERENCE)}</p>'
            f'<p>The driver log saved with this recording covers {_length(live["span_s"])}.{cut} Coasting: the '
            'driver had no fresh light and estimated the pose. Lost: it held the pose in place or hid the device. '
            f'A jump: the position moved {JUMP_M * 100:.0f} cm or more from where its own speed put it.</p>'
            '<p>Searching: the device was on, but the driver had not found its position yet. Off or out of reach: it '
            'was switched off, out of wireless reach or turned off in openhouse. That is no fault if you did it '
            f'yourself.{silent}</p>' + (f'<p>{WHOLE}</p>' if has_left_out(live) else ''),
            table(['Device', 'Tracked (s)', 'Coasting (s)', 'Coasting episodes', 'Longest coasting (s)', 'Lost (s)',
                   'Searching (s)', 'Off or out of reach (s)', 'Jumps', 'Largest jump (cm)', 'Replay: coasting (s)'],
                  rows, 'while-recording'), solved]
    if moments:
        html.append(f'<details><summary>Largest jumps and longest episodes (up to {LISTED} of each per device)'
                    '</summary>' + table(['Device', 'When', 'What', 'Size'], moments) + '</details>')
    html.append('</section>')
    return ''.join(html)
