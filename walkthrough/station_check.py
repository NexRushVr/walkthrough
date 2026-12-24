"""Compare the room map a recording used with the room its own light measurements describe.

The recording is replayed once more without any map, so lhtool has to learn where the base stations are.
A station that was bumped or remounted since the map was saved then stands out against the others.
"""
from dataclasses import dataclass
import json
from pathlib import Path
import sys
from tempfile import gettempdir

import numpy as np

from . import extract, replay, room_origin, safe_tree

# In past sessions five minutes of moving around already gave the same answer as the whole evening.
LIMIT_S = 600.
# Below this the learned position still changes from replay to replay.
OBSERVATIONS = 1000
# The first learned station has no count of its own: its place is the room's origin. In past sessions a station
# was in about six replayed device positions (20 a second) per observation.
ORIGIN_ROWS = 6 * OBSERVATIONS
# The saved side needs as much. Positions copied from a SteamVR room (count 1) can be off by many centimetres, and
# in tests with windows of one session a station saved after 75 to 400 observations was 1.5 to 2.3 cm from its
# settled place: a false alarm. With 1000 on both sides there was none in 258 comparisons.
MEASURED = OBSERVATIONS
# Older versions stop counting once a station is settled, so nothing would ever look well measured.
OLDEST_TOOL = 1, 0, 3
# Fresh maps of an unchanged room agree within about 1 cm and 0.7 degrees.
MOVED_CM, TURNED_DEG = 1.5, 1.5
# With three stations each one is judged against only two others, which doubles the scatter.
FEW_STATIONS, FEW_FACTOR = 3, 2.
# Learned positions scatter by about 3 mm and directions by about 0.2 degrees (3.5 mrad): (.003 / .0035) ** 2.
TURN_WEIGHT = .73
SAME, MOVED, UNKNOWN = 'same', 'moved', 'unknown'
FEW = 'Could not check the base stations. This needs three stations that several trackers saw while you moved around.'
DISAGREE = 'Could not tell which station moved. The stations do not agree with each other.'
# One station against two fits "it moved" and "the other two moved together" equally well. Only a third station
# that agrees with one side can decide.
THREE = ('Could not tell which station moved. One station does not fit the other two, and with three stations '
         'nothing shows whether it moved or the other two did.')
ODD, PAIR = 'does not fit the other two', 'fits one other station, which is too few to tell'
MORE_STATIONS = 'If you have more base stations, record with all of them switched on and check again.'
RESET = 'Only if tracking stays off after you restart SteamVR: ' + room_origin.RESET_ROOM_STEP
ORIGIN_ABSENT = 'The origin station of the saved room was not seen in this recording, so it could not be checked.'
AMBIGUOUS = 'Could not tell. The room map holds different layouts of the same stations.'
OLD_TOOL = 'This check needs lhtool 1.0.3 or newer. Choose a newer openhouse release and try again.'
LITTLE_LIGHT = 'not enough light to tell'
NOT_MEASURED = 'the map has no settled position to compare with'
THIN_MAP = 'Could not check the base stations. The room map has a settled position for fewer than three of them.'
NO_ANSWER = 'could not tell'
RELEARN = ('openhouse usually relearns a moved station by itself. Only if tracking is still off next time: '
           + room_origin.RESET_ROOM_STEP)


@dataclass(frozen=True)
class Station:
    channel: str
    state: str
    cm: float | None = None
    degrees: float | None = None
    reason: str = NO_ANSWER
    origin: bool = False  # the origin of the saved room

    def text(self):
        name = f'Base station {self.channel}' if self.channel else 'Base station with an unknown channel'
        if self.origin:
            name += ' (origin)'
        if self.state == UNKNOWN:
            return f'{name}: {self.reason}'
        if self.state == SAME:
            return f'{name}: where the map says'
        parts = []
        if self.cm >= MOVED_CM:
            parts.append(f'moved about {self.cm:.0f} cm')
        if self.degrees >= TURNED_DEG:
            parts.append(f'turned about {self.degrees:.0f} degrees')
        return f'{name}: ' + ' and '.join(parts)


@dataclass(frozen=True)
class Check:
    stations: tuple
    problem: str | None = None
    notes: tuple = ()  # what else to know or do, after the stations

    @property
    def moved(self):
        return [station for station in self.stations if station.state == MOVED]

    @property
    def warns(self):
        return bool(self.moved or self.problem)

    @property
    def summary(self):
        if self.problem:
            return self.problem
        moved, checked = len(self.moved), sum(station.state != UNKNOWN for station in self.stations)
        if not moved and checked < len(self.stations):
            return (f'{checked} stations are where the map says. {len(self.stations) - checked} could not be checked.')
        if not moved:
            return f'No station moved. All {checked} stations are where the map says.'
        return f"{moved} of {checked} checked stations {'is' if moved == 1 else 'are'} not where the map says."

    def lines(self):
        return [self.summary, *(station.text() for station in self.stations), *self.notes,
                *([RELEARN] if self.moved else [])]


def _layout(room, enough, origin=True):
    """Well measured station poses as {id: (position, rotation)}. The room's origin has no useful count."""
    layout = {}
    for base in room['bases']:
        if not (origin if base.get('origin') else base.get('observations', 0) >= enough):
            continue
        position = np.array(base['pose']['position'], float)
        rotation = extract.quat_to_matrix(base['pose']['orientation'])
        if position.shape == (3,) and np.isfinite(position).all() and np.isfinite(rotation).all():
            layout[extract.station_id(base['serial'])] = position, rotation
    return layout


def _angle(rotation):
    return np.degrees(np.arccos(np.clip((np.trace(rotation, axis1=-2, axis2=-1) - 1) / 2, -1, 1)))


def _fit(saved, learned, use):
    """Turn and shift that put the learned stations in use onto their saved poses."""
    # Fit positions and directions together. Directions alone put a far station off by centimetres.
    here, there = saved[0][use], learned[0][use]
    joint = (here - here.mean(0)).T @ (there - there.mean(0))
    joint += (saved[1][use] @ np.swapaxes(learned[1][use], 1, 2)).sum(0) * TURN_WEIGHT
    u, _, vt = np.linalg.svd(joint)
    turn = u @ np.diag([1, 1, np.sign(np.linalg.det(u @ vt))]) @ vt
    return turn, here.mean(0) - turn @ there.mean(0)


def _errors(saved, learned, turn, shift):
    cm = 100 * np.linalg.norm(learned[0] @ turn.T + shift - saved[0], axis=1)
    return cm, _angle(np.swapaxes(saved[1], 1, 2) @ turn @ learned[1])


def _limits(count):
    factor = FEW_FACTOR if count <= FEW_STATIONS else 1.
    return factor * MOVED_CM, factor * TURNED_DEG


def _against_others(saved, learned, stayed):
    """Each station's error against the other unmoved ones, so a small move cannot hide in its own fit."""
    cm, degrees = np.empty(len(stayed)), np.empty(len(stayed))
    for i in range(len(stayed)):
        others = stayed.copy()
        others[i] = False
        errors = _errors(saved, learned, *_fit(saved, learned, others))
        cm[i], degrees[i] = errors[0][i], errors[1][i]
    return cm, degrees


def compare(saved, learned):
    """Per-station (cm, degrees, moved) after moving the learned room onto the stations that stayed, or None.

    Both layouts have their own origin. Every station proposes how the rooms line up, and the proposal that
    most stations agree with wins. Without a clear majority nobody can say which stations moved: {}.
    """
    ids = sorted(saved.keys() & learned.keys())
    if len(ids) < 3:
        return None
    a, b = (tuple(np.array([layout[i][part] for i in ids]) for part in (0, 1)) for layout in (saved, learned))
    best = None
    most_cm, most_degrees = _limits(len(ids))
    for i in range(len(ids)):
        stayed = np.arange(len(ids)) == i
        for limit in (3., 2., 1.):  # its own direction is a rough start for a station across the room
            cm, degrees = _errors(a, b, *_fit(a, b, stayed))
            stayed = (cm < limit * most_cm) & (degrees < limit * most_degrees)
            if stayed.sum() < 2:
                break
        while stayed.sum() >= 2:
            cm, degrees = _against_others(a, b, stayed)
            worst = np.where(stayed, np.maximum(cm / most_cm, degrees / most_degrees), 0)
            if worst.max() < 1:
                break
            stayed[worst.argmax()] = False
        else:
            continue
        rank = stayed.sum(), -worst.sum()
        if best is None or rank > best[0]:
            best = rank, cm, degrees
    if best is None or best[0][0] * 2 <= len(ids):
        return {}
    return {i: (float(cm), float(degrees), bool(cm >= most_cm or degrees >= most_degrees))
            for i, cm, degrees in zip(ids, *best[1:])}


def _heard_rows(stdout, station):
    """How many replayed device positions had light from this station."""
    count = 0
    with replay.open_text(stdout) as events:
        for line in events:
            if '"bases"' in line:
                row = json.loads(line)
                count += station in (extract.station_id(base) for base in row.get('bases') or ())
    return count


def _saved_rooms(saved_map, channels, learned):
    """The saved rooms that may be this one, newest first: those with the most stations from the recording."""
    rooms = [room for room in saved_map.get('rooms', []) if room.get('bases')]
    ids = [{extract.station_id(base['serial']) for base in room['bases']} for room in rooms]
    here = channels.keys() | learned.keys()
    most = max((len(keys & here) for keys in ids), default=0)
    if not most:
        raise ValueError('No saved room has the stations of this recording.')
    return sorted((room for room, keys in zip(rooms, ids) if len(keys & here) == most),
                  key=lambda room: room.get('updated', 0), reverse=True)


def _check(room, channels, learned, seen):
    saved = _layout(room, MEASURED)
    mapped = {extract.station_id(base['serial']) for base in room['bases']}
    origin = next((extract.station_id(base['serial']) for base in room['bases'] if base.get('origin')), None)
    found = compare(saved, learned)
    # Three compared stations: an outlier is seen, but not which side of it moved.
    three = bool(found) and len(found) == FEW_STATIONS and any(moved for _, _, moved in found.values())
    stations = []
    order = {name: i for i, name in enumerate(extract.CHANNELS)}
    for key in sorted(mapped & seen, key=lambda i: (order.get(channels.get(i), len(order)), i)):
        channel = channels.get(key, '')
        first = key == origin
        if key not in saved or key not in learned:
            stations.append(Station(channel, UNKNOWN, reason=NOT_MEASURED if key in learned else LITTLE_LIGHT,
                                    origin=first))
        elif not found:
            stations.append(Station(channel, UNKNOWN, origin=first))
        else:
            cm, degrees, moved = found[key]
            if three:
                reason = f'{ODD}: about {cm:.0f} cm and {degrees:.0f} degrees off' if moved else PAIR
                stations.append(Station(channel, UNKNOWN, round(cm, 1), round(degrees, 1), reason, first))
            else:
                stations.append(Station(channel, MOVED if moved else SAME, round(cm, 1), round(degrees, 1),
                                        origin=first))
    few = THIN_MAP if len(learned.keys() & mapped) >= FEW_STATIONS else FEW  # which side saw too little
    problem = few if found is None else DISAGREE if not found else THREE if three else None
    notes = [RESET] if problem == DISAGREE else [MORE_STATIONS] if three else []
    if origin is not None and origin not in seen:
        notes.append(ORIGIN_ABSENT)  # it is not among the stations above
    return Check(tuple(stations), problem, tuple(notes))


def evaluate(saved_map, learned_map, stdout):
    """Compare two roommap.json contents, using the stations the replay heard."""
    with replay.open_text(stdout) as events:
        room, channels, _, _ = extract.select_room(learned_map, events)
    origin = next((extract.station_id(base['serial']) for base in room['bases'] if base.get('origin')), None)
    learned = _layout(room, OBSERVATIONS, origin is not None and _heard_rows(stdout, origin) >= ORIGIN_ROWS)
    seen = channels.keys() | {extract.station_id(base['serial']) for base in room['bases']}
    # The file can hold several layouts of the same stations. Report a move or a misfit only if it does not depend on
    # the choice.
    checks = [_check(saved, channels, learned, seen) for saved in _saved_rooms(saved_map, channels, learned)]
    first = checks[0]
    if (first.moved or first.problem == THREE) and any(check.stations != first.stations for check in checks):
        return Check(tuple(Station(station.channel, UNKNOWN, origin=station.origin) for station in first.stations),
                     AMBIGUOUS)
    return first


def run(source, scratch_dir=None, *, lhtool=None, room=None, progress=lambda *_: None, cancel=None,
        anonymize=False, remembered=False, replay_priority='normal', expected_recording=None, expected_room=None):
    """Replay the start of a recording without a room map and compare what it learns with its saved map."""
    replay.full_speed(on=replay_priority != 'background')
    if not isinstance(source, replay.Inputs) and not replay.local_path(source).is_file():
        raise FileNotFoundError(replay.NOT_FOUND)
    parent = replay._scratch_location(scratch_dir or gettempdir())
    parent.mkdir(parents=True, exist_ok=True)
    with safe_tree.TemporaryFolder(prefix='stations-', dir=parent, anonymize=anonymize) as folder:
        scratch = Path(folder)
        inputs, tool = replay.prepare(source, scratch, lhtool, progress, cancel, room, anonymize=anonymize,
                                      remembered=remembered)
        version = replay.lhtool_build(tool).number
        if version is not None and version < OLDEST_TOOL:
            return Check((), OLD_TOOL)
        raw = inputs.room.read_bytes()
        if ((expected_recording and extract.sha256(inputs.recording, cancel) != expected_recording)
                or (expected_room and extract.sha256(inputs.room, cancel) != expected_room)):
            raise replay.InputError(replay.INPUT_CHANGED)
        seconds = replay.measure(inputs, scratch, progress, cancel, lambda: progress(replay.CUT_OFF_NOTE, .06))
        result = replay.run(inputs, scratch, lhtool=tool, cancel=cancel, duration=seconds, progress=progress,
                            anonymize=anonymize, replay_priority=replay_priority, learn_room=LIMIT_S)
        progress('Comparing the base stations', .9)
        if not result.roommap.is_file():
            return Check((), FEW)  # it never saw enough light to start a room
        try:
            return evaluate(json.loads(raw.decode('utf-8-sig')),
                            json.loads(result.roommap.read_text(encoding='utf-8')), result.stdout)
        except (ValueError, KeyError, TypeError, AttributeError, IndexError, OverflowError):
            return Check((), FEW)


def add_command(commands):
    cmd = commands.add_parser('stations', help='check whether base stations moved since the room map was saved')
    cmd.add_argument('source', type=Path, metavar='recording|bug-report.zip')
    cmd.add_argument('--room', type=Path, help='matching roommap.json for a loose recording')
    cmd.add_argument('--lhtool', type=Path, metavar='PATH', help='path to lhtool.exe from an openhouse release')
    replay.add_priority_argument(cmd)
    cmd.add_argument('--scratch-dir', type=Path, help='local folder for temporary replay files')
    cmd.add_argument('--anonymize', action='store_true', help='keep paths and names out of the messages')
    cmd.set_defaults(action=_command)


def _command(args):
    from .cli import progress_label

    check = run(args.source, args.scratch_dir, lhtool=args.lhtool, room=args.room, anonymize=args.anonymize,
                replay_priority=args.replay_priority,
                progress=lambda stage, _: print(progress_label(stage), file=sys.stderr, flush=True))
    print('\n'.join(check.lines()))
    return 1 if check.problem else 0
