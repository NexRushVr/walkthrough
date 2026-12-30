"""Would another openhouse version have tracked this recording better?

lhtool replays a recording with the tracking code of its own version. Two versions replay the same recording here,
with the same room map and the same options, and only the time without tracking is compared.

A replay from the same start usually gives the same numbers again, but one that starts a moment later can lose a
tracker somewhere else. That is chance, so a difference counts only when several separate moments point the same way,
and every repeat starts a little later. Both versions are replayed for this, also the one that made the open report:
a report counts what a version itself calls lost, and that is not comparable between versions. Saved analyses are
neither read nor written, because a repeat must be a real replay.
"""
from dataclasses import dataclass, replace as dataclass_replace
import hashlib
import json
import math
from pathlib import Path
from tempfile import gettempdir

from . import capture_scan, compare, extract, model_scale, replay, safe_tree, tool_identity
from .report import recording_time

# Every state name openhouse has written to a trace, from release 1.0 to this one.
STATES = {'disconnected', 'uninitialized', 'acquiring', 'tracking', 'coasting', 'lost'}
# In all of them this means that light from a base station was used within the last quarter of a second.
# "coasting" is without tracking here, unlike on Overview: how long a version bridges a gap before it says "lost"
# differs, and a newer one can hold a covered tracker still and call that coasting. It would look better for free.
TRACKED = 'tracking'
OFF = {None, 'disconnected'}

# A difference up to this counts as none. 72 pairs of real two-minute replays of one version, started 0.7 or 1.4 seconds
# apart, differed by up to 4.1 seconds. The share is of the time without tracking, but a gap counts there only up to GAP_S:
# a controller that lies in a drawer for 25 minutes is one gap, and must not hide what happened to a foot.
SPREAD_S, SPREAD_SHARE, GAP_S = 5., .05, 20.
# One replay of each version is enough only when the difference is this many times larger.
CLEAR = 2.
# What happens at nearly the same time is one event, also on several trackers: somebody stood in the way.
EVENT_S = 5.
# If each event favoured one of the two by chance, they would add up to about the root of the sum of their squares.
# Three equal events that all point the same way are just above this many times that.
CHANCE = 1.7
# Versions differ in how long all trackers take to start: 8 seconds between two real ones, and a single
# tracker by up to 10 more by chance. Such a start is said but not counted. A tracker found later than this was missing, and
# that time counts.
LATE_S = 30.
LATER_S = .7  # how much later each repeat starts
EARLY_S = 5.  # a replay that ends this much before the recording was cut short
OWN = 'One of the two differed that much from itself.'
CLOSE = 'A replay can vary a little. This is too close to be sure after one replay each.'
FEW = ('Too few separate moments point the same way, so this can be chance. Try another recording: '
       'a repeat usually gives the same again.')
# Shorter differences are not listed as moments.
MOMENT_S = .2
FIRST_S = 600.  # the short choice for a long recording
BETTER, WORSE, SAME, UNKNOWN = 'better', 'worse', 'same', 'unknown'
IDENTICAL = 'identical'  # the two files, so nothing was replayed

SAME_FILE = ('Both files are the same (file {code}), so there is nothing to compare. '
             'Choose the lhtool.exe of another openhouse version.')
SAME_VERSION = tool_identity.SAME_VERSION + ' Walkthrough cannot tell which, so it names them by their file codes.'
NO_VERSION = ('Walkthrough cannot read a version from {files}, so it cannot say which versions these are. '
              'It names both by their file codes.')
CODES = ('A file code is the start of the SHA-256 of that lhtool.exe: the same code means the same file. Two builds of one '
         'version can still differ in their options, so a difference does not always come from the version.')
UNREADABLE = '{name} writes its results in a way this Walkthrough does not know.'
FAILED = '{name} could not replay this recording. It may be older than the recording, or its file may be damaged.'
NOT_STARTED = ('Windows cannot start {name}. The file may be damaged or in a folder with a very long path. '
               'Extract the release zip again to a short folder and choose its lhtool.exe.')
STOPPED = '{name} stopped after {end} of {whole} minutes. It may be older than the recording, or the disk is full.'
NOTHING = '{name} tracked nothing in this recording. It may not know its room map or your trackers.'
OTHER_TRACKERS = 'The two versions found different trackers in this recording.'
COUNTED = ('Counted here is all time in which a version used no base station light for a quarter of a second or longer. '
           'Overview counts only what a version itself calls lost, and versions differ in how long they bridge a gap first. '
           f'Counting starts when both versions have found the tracker. A version that needs more than {LATE_S:g} seconds longer '
           'than the other one, or never finds it, was without it for that time. '
           'Time in which a tracker sent nothing (switched off or out of radio reach) is left out for both.')
NOT_WORN = 'Time when a tracker was not worn is left out for both.'
LIMITS = (
    'The comparison uses the same recording and room map for both versions. The lights, the base stations and the radio are '
    'those of that session, so this cannot show what a version changes there.',
    'A replay is not the live session. SteamVR, a busy PC and settings of the other version are not part of it.',
    'It compares time without tracking. It does not tell how steady or exact the positions were.')


class UnknownTrace(ValueError):
    """A trace with rows or states this version of Walkthrough cannot read."""


@dataclass(frozen=True)
class Run:
    """What one replay did: the state of every device over time, in recording seconds. Nothing else is kept."""
    end: float
    states: dict  # device -> ((since, state), ...)

    def first_tracked(self, device):
        return next((t for t, state in self.states.get(device, ()) if state == TRACKED), None)


@dataclass(frozen=True)
class Side:
    build: replay.Build  # from the version file beside the tool, which can belong to another build
    tool: Path
    runs: tuple = ()
    digest: str = ''
    version: str | None = None  # from the lhtool.exe itself

    @property
    def code(self):
        return self.digest[:8]

    @property
    def said(self):
        return self.version or self.build.version


@dataclass(frozen=True)
class Row:
    """One tracker: seconds without tracking and interruptions, for each replay of A and of B."""
    device: str
    a: tuple
    b: tuple
    gaps_a: tuple
    gaps_b: tuple
    share: float = 0.  # what a replay may vary by because of these gaps

    @property
    def change(self):
        return mean(self.b) - mean(self.a)

    @property
    def limit(self):
        return max(SPREAD_S, self.share, own_spread(self.a, self.b))


@dataclass(frozen=True)
class Moment:
    """One version tracked this device here and the other did not, in every replay."""
    device: str
    start: float
    end: float
    by_other: bool  # tracked by the other version, B


@dataclass(frozen=True)
class Check:
    a: Side
    b: Side
    state: str = UNKNOWN
    problem: str | None = None
    rows: tuple = ()
    moments: tuple = ()
    seconds: float = 0.
    first: float | None = None
    notes: tuple = ()
    doubt: str = ''  # why it is unsure
    repeat: bool = False  # another replay of both could settle it
    # (device, seconds B found it later than A, whether that time counts), when it is more than the spread. Infinite: never.
    late: tuple = ()
    only: tuple = ()  # (device, whether B is the one that knows it): trackers that cannot be compared
    unworn: bool = False  # time off the body is left out
    never: tuple = ()  # devices that were on and that neither version found

    @property
    def names(self):
        return names(self.a, self.b)

    @property
    def warns(self):
        """Nothing was compared, or the other version did worse."""
        return self.problem is not None or self.state == WORSE

    @property
    def alike(self):
        """Why the two files are not named by their versions, or None."""
        if self.state == IDENTICAL or _told_apart(self.a, self.b):
            return None
        if self.a.said and self.b.said:
            return SAME_VERSION.format(version=self.a.said)
        silent = [name for name, side in (('your replay tool', self.a), ('the other lhtool', self.b)) if not side.said]
        return NO_VERSION.format(files=' and '.join(silent))

    @property
    def totals(self):
        """Seconds without tracking of all compared trackers together, per replay of A and of B."""
        return tuple(tuple(map(sum, zip(*(getattr(row, side) for row in self.rows)))) for side in 'ab')

    @property
    def change(self):
        a, b = self.totals
        return mean(b) - mean(a)

    @property
    def known(self):
        """What two replays of one version may differ by, for gaps like these."""
        return max(SPREAD_S, sum(row.share for row in self.rows))

    @property
    def limit(self):
        """The largest difference that the replay itself can explain. What these repeats showed can only raise it."""
        return max(self.known, own_spread(*self.totals))

    @property
    def part(self):
        return f'In replay of the first {self.first / 60:g} minutes, ' if self.first else 'In replay, '

    @property
    def summary(self):
        a, b = self.names
        if self.state == IDENTICAL:
            return self.problem
        if self.problem:
            return f"Can't tell. {self.problem}"
        more = f'{amount(abs(self.change))} {"less" if self.change < 0 else "more"} without tracking'
        if self.state == BETTER:
            return f'{self.part}{b} did better: {more}.'
        if self.state == WORSE:
            return f'{self.part}{b} did worse: {more}.'
        if self.state == SAME:
            return f'{self.part}{a} and {b} did about the same{", but not at the start" if self.late else ""}.'
        return f"Can't tell yet. {self.part}{b} had {more}."


def mean(values):
    return sum(values) / len(values)


def own_spread(*sides):
    """How much one of the two versions differed from itself."""
    return max(max(side) - min(side) for side in sides)


def amount(seconds):
    """A duration for a sentence. Tenths say nothing here once it is longer than a few seconds."""
    if seconds >= 90:
        return f'{recording_time(seconds)} minutes'
    value = f'{seconds:.1f}' if seconds < 10 else f'{seconds:.0f}'
    value = value.removesuffix('.0')
    return f'{value} second' + ('' if value == '1' else 's')


def _told_apart(a, b):
    numbers = [replay._version_number(side.said) for side in (a, b)]
    return None not in numbers and numbers[0] != numbers[1]


def names(a, b):
    """What to call the two sides. Two builds can say the same version, and then only their file codes are certain."""
    if _told_apart(a, b):
        return f'openhouse {a.said}', f'openhouse {b.said}'
    return f'your replay tool ({a.code})', f'the other lhtool ({b.code})'


def capital(text):
    """openhouse is written like that at the start of a sentence as well."""
    return text if text.startswith('openhouse') else text[:1].upper() + text[1:]


def read(trace, start, cancel=None):
    """The state changes in a replay trace, on the recording's clock."""
    states, end = {}, -math.inf
    with replay.open_text(trace) as stream:
        for index, line in enumerate(stream):
            if index % 4096 == 0:
                replay.check_cancel(cancel)
            if '"state"' not in line or line[-1] != '\n':
                continue  # the disk was full in the middle of the last line: the time where it ends says so
            try:
                row = json.loads(line)
                t, device, state = row['t'] - start, row['serial'], row['state']
                if state not in STATES or not isinstance(device, str) or not math.isfinite(t):
                    raise ValueError
            except (ValueError, KeyError, TypeError, RecursionError) as error:
                raise UnknownTrace from error
            end = max(end, t)
            changes = states.setdefault(device, [])
            if not changes or changes[-1][1] != state:
                changes.append((t, state))
    if not states:
        raise UnknownTrace
    return Run(end, {device: tuple(changes) for device, changes in states.items()})


def _pieces(runs, device, start, end):
    """(from, to, state in each run) between any two changes of any run."""
    changes = sorted((t, i, state) for i, run in enumerate(runs) for t, state in run.states.get(device, ()))
    now, since = [None] * len(runs), start
    for t, i, state in changes:
        if t >= end:
            break
        if t > since:
            yield since, t, tuple(now)
            since = t
        now[i] = state
    if end > since:
        yield since, end, tuple(now)


def _worn(pieces, off):
    """(piece, whether it was worn) for the same pieces, cut where a time off the body begins or ends."""
    for since, until, states in pieces:
        cuts = sorted({since, until, *(t for span in off for t in span if since < t < until)})
        for start, end in zip(cuts, cuts[1:]):
            yield (start, end, states), not any(a <= start and end <= b for a, b in off)


def _put_on(t, off):
    """A tracker that was found where it lay counts from the moment it was picked up."""
    for start, end in sorted(off):
        t = end if t is not None and start <= t < end else t
    return t


def _row(device, a, b, off=()):
    """Row, moments, (from, to, seconds B lost more) and (seconds B found it later, counted). None if no replay
    tracked it. off: [(start, end)] when it was not worn."""
    runs, n = (*a, *b), len(a)
    begun = [_put_on(run.first_tracked(device), off) for run in runs]
    if all(t is None for t in begun):
        return None
    # Start-up is not an interruption, as everywhere in Walkthrough. A replay that finds the tracker much later than another
    # one, or never, was without it from the moment the other one had it.
    end, had = min(run.end for run in runs), [t for t in begun if t is not None]
    missing = len(had) < len(runs) or max(had) - min(had) > LATE_S
    start = min(had) if missing else max(had)
    # A replay that has not found it yet is still starting. That is no interruption.
    lost, gaps, dark = [0.] * len(runs), [0] * len(runs), [t is None or t > start for t in begun]
    length, short = [0.] * len(runs), [0.] * len(runs)  # of the gap so far, and of all gaps with none above GAP_S
    moments, apart = [], []
    for (since, until, states), worn in _worn(_pieces(runs, device, start, end), off):
        if not worn or all(state in OFF for state in states):
            dark, length = [False] * len(runs), [0.] * len(runs)
            continue  # not worn or switched off, for every replay alike
        tracked = [state == TRACKED for state in states]
        for i, good in enumerate(tracked):
            if good:
                length[i] = 0.
            else:
                lost[i] += until - since
                gaps[i] += not dark[i]
                short[i] += min(until - since, max(0., GAP_S - length[i]))
                length[i] += until - since
            dark[i] = not good
        first, second = tracked[:n], tracked[n:]
        if more := (until - since) * (mean(first) - mean(second)):
            apart.append((since, until, more))
        if all(first) and not any(second) or all(second) and not any(first):
            by_other = all(second)
            last = moments[-1] if moments else None
            if last and last.by_other == by_other and since - last.end < MOMENT_S:
                moments[-1] = Moment(device, last.start, until, by_other)
            else:
                moments.append(Moment(device, since, until, by_other))
    row = Row(device, tuple(lost[:n]), tuple(lost[n:]), tuple(gaps[:n]), tuple(gaps[n:]),
              SPREAD_SHARE * max(mean(short[:n]), mean(short[n:])))
    first, second = (math.inf if all(t is None for t in part) else mean([end if t is None else t for t in part])
                     for part in (begun[:n], begun[n:]))
    return row, [moment for moment in moments if moment.end - moment.start >= MOMENT_S], apart, (second - first, missing)


def events(apart):
    """The seconds that B lost more, or less, in each separate event of all trackers together."""
    found, last = [], -math.inf
    for since, until, more in sorted(apart):
        if since - last < EVENT_S:
            found[-1] += more
        else:
            found.append(more)
        last = max(last, until)
    return found


def judge(check, apart):
    """(verdict, what makes it unsure, whether a repeat could settle it). A repeat adds no separate moments."""
    size, known = abs(check.change), check.known
    once = min(len(side.runs) for side in (check.a, check.b)) == 1
    if size <= known:
        return SAME, '', once and size > known / 2
    if size <= CHANCE * math.hypot(*events(apart)):
        return UNKNOWN, FEW, False
    if size <= check.limit:
        return UNKNOWN, OWN, True
    if once and size <= CLEAR * known:
        return UNKNOWN, CLOSE, True
    return BETTER if check.change < 0 else WORSE, '', False


def evaluate(a, b, *, skip=(), unworn=None, seconds=0., first=None, notes=()):
    """Compare the replays of two sides. skip holds trackers that were not worn, unworn the times when the others were
    not: device -> [(start, end)] in recording seconds."""
    unworn = unworn or {}
    known = dict(seconds=seconds, first=first, notes=notes)
    name = dict(zip('ab', names(a, b)))
    tracked = [{device for run in side.runs for device in run.states if run.first_tracked(device) is not None}
               for side in (a, b)]
    for key, found in zip('ab', tracked):
        if not found:
            return Check(a, b, problem=NOTHING.format(name=capital(name[key])), **known)
    seen = [set().union(*(run.states for run in side.runs)) for side in (a, b)]
    worn = (tracked[0] | tracked[1]) - set(skip)
    devices = worn & seen[0] & seen[1]
    only = tuple((device, device in seen[1]) for device in sorted(worn - devices))
    if only and not devices:
        return Check(a, b, problem=OTHER_TRACKERS, **known)
    found = [item for device in sorted(devices) if (item := _row(device, a.runs, b.runs, unworn.get(device, ())))]
    rows = tuple(row for row, *_ in found)
    longest = max((_tracked_seconds(run, devices, unworn) for side in (a, b) for run in side.runs), default=0)
    if not rows or longest < compare.MIN_POSE_S:
        return Check(a, b, problem=compare.LITTLE_TRACKING, **known)
    end = min(run.end for side in (a, b) for run in side.runs)
    never = tuple(sorted(device for device in (seen[0] | seen[1]) - tracked[0] - tracked[1] - set(skip)
                         if any(state not in OFF for side in (a, b) for run in side.runs
                                for _, state in run.states.get(device, ()))))
    check = Check(a, b, rows=rows, only=only, never=never, **known,
                  unworn=any(start < end for row in rows for start, _ in unworn.get(row.device, ())),
                  moments=tuple(sorted((m for _, group, *_ in found for m in group), key=lambda m: m.start - m.end)),
                  late=tuple((row.device, *late) for row, *_, late in found if abs(late[0]) > SPREAD_S))
    state, doubt, repeat = judge(check, [item for *_, apart, _ in found for item in apart])
    return dataclass_replace(check, state=state, doubt=doubt, repeat=repeat)


def _tracked_seconds(run, devices, unworn):
    """The longest any one of these trackers was tracked while worn."""
    longest = 0.
    for device in devices:
        changes = run.states.get(device, ())
        ends = [t for t, _ in changes[1:]] + [run.end]
        spans = [(t, end) for (t, state), end in zip(changes, ends) if state == TRACKED]
        lying = sum(max(0., min(end, b) - max(t, a)) for t, end in spans for a, b in unworn.get(device, ()))
        longest = max(longest, sum(end - t for t, end in spans) - lying)
    return longest


def run(source, other, scratch_dir=None, *, lhtool=None, remembered=False, room=None, first=None, repeat=False,
        skip=(), unworn=None, kept=None, progress=lambda *_: None, cancel=None, replay_priority='normal',
        expected_recording=None, expected_room=None):
    """Replay a recording with the usual replay tool (A) and with another one (B), and compare them.

    first limits both replays to the start of the recording. kept is the caller's dict for the replays of this
    recording, by tool: a repeat adds one to each side, and a third version replays only itself. Each repeat starts a
    little later than the one before, because the same start usually gives the same numbers again.
    """
    replay.full_speed(on=replay_priority != 'background')
    if not isinstance(source, replay.Inputs) and not replay.local_path(source).is_file():
        raise FileNotFoundError(replay.NOT_FOUND)
    kept = {} if kept is None else kept
    parent = replay._scratch_location(scratch_dir or gettempdir())
    parent.mkdir(parents=True, exist_ok=True)
    with safe_tree.TemporaryFolder(prefix='versions-', dir=parent) as folder:
        scratch = Path(folder)

        def checking(*_):
            # The usual checks speak about one replay tool. What matters for the comparison is in Check.notes.
            replay.check_cancel(cancel)
            progress('Checking the recording and both replay tools', .02)

        inputs, tool = replay.prepare(source, scratch, lhtool, checking, cancel, room, remembered=remembered)
        rival = replay.find_lhtool(other)
        hashes = [extract.sha256(path, cancel) for path in (tool, rival)]
        sides = [Side(replay.lhtool_build(path), path, (), digest, tool_identity.file_version(path))
                 for path, digest in zip((tool, rival), hashes)]
        if hashes[0] == hashes[1]:
            return Check(*sides, IDENTICAL, SAME_FILE.format(code=sides[0].code))
        found = capture_scan.scan(inputs.recording, lambda: replay.check_cancel(cancel))
        room_hash = extract.sha256(inputs.room, cancel)
        if expected_recording and found.sha256 != expected_recording or expected_room and room_hash != expected_room:
            raise replay.InputError(replay.INPUT_CHANGED)
        notes = tuple(filter(None, (inputs.room_note, replay.CUT_OFF_NOTE if found.cut_off else None)))
        seconds = found.last - found.first if found.reports else 0.
        if not seconds >= compare.MIN_POSE_S:  # also a recording without a usable length
            return Check(*sides, problem=compare.TOO_SHORT, notes=notes)
        first = first if first and first < seconds else None
        scales = tuple(map(tuple, model_scale.digests(inputs.model_scale)))
        keys = [(found.sha256, room_hash, digest, first, scales) for digest in hashes]
        have = [len(kept.get(key, ())) for key in keys]
        want = min(have) + 1 if repeat else 1
        # The other tool first: one that cannot read this recording says so at once, before the usual one replays it all.
        jobs = [i for number in range(want) for i in (1, 0) if have[i] <= number]
        label = names(*sides)
        for number, i in enumerate(jobs):
            title, done = f'Replay {number + 1} of {len(jobs)}, {label[i]}', .08 + .9 * number / len(jobs)

            def stage(text, fraction):
                part = .9 * replay.replay_fraction(fraction) / len(jobs)
                progress(title + (' (' + text.partition('(')[2] if 'elapsed' in text else ''), done + part)

            stage('', 0)
            done_before = kept.get(keys[i], ())
            try:
                result = _replay(inputs, scratch, sides[i].tool, hashes[i], found, room_hash, first,
                                 len(done_before) * LATER_S, stage, cancel, replay_priority)
            except replay.ToolNotStarted:
                return Check(*sides, problem=NOT_STARTED.format(name=label[i]), notes=notes)
            except replay.EmptyReplay:
                return Check(*sides, problem=NOTHING.format(name=capital(label[i])), notes=notes)
            except replay.LHToolError:
                return Check(*sides, problem=FAILED.format(name=capital(label[i])), notes=notes)
            except UnknownTrace:
                return Check(*sides, problem=UNREADABLE.format(name=capital(label[i])), notes=notes)
            # openhouse replays end without an error where they cannot read on.
            whole = min(first or math.inf, found.last - (found.start or 0.))
            if result.end < whole - EARLY_S:
                return Check(*sides, problem=STOPPED.format(name=capital(label[i]), end=recording_time(result.end),
                                                            whole=recording_time(whole)), notes=notes)
            kept[keys[i]] = (*done_before, result)
        progress('Comparing the two versions', .98)
        a, b = (dataclass_replace(side, runs=kept[key]) for side, key in zip(sides, keys))
        return evaluate(a, b, skip=skip, unworn=unworn, seconds=first or seconds, first=first, notes=notes)


def _replay(inputs, scratch, tool, digest, found, room_hash, first, later, progress, cancel, priority):
    """One replay in a folder of its own, removed again before the next one needs the space."""
    room = hashlib.sha256()  # of the bytes copied: a saved room map can be rewritten between two replays
    with safe_tree.TemporaryFolder(prefix='version-', dir=scratch) as folder:
        result = replay.run(inputs, Path(folder), lhtool=tool, cancel=cancel, duration=found.last - found.first,
                            progress=progress, replay_priority=priority, first_seconds=first, skip_seconds=later,
                            room_digest=room)
        if (extract.sha256(tool, cancel) != digest or room.hexdigest() != room_hash
                or extract.sha256(result.trace.with_name('capture.lhraw'), cancel) != found.sha256):
            raise replay.InputError(replay.INPUT_CHANGED)
        return read(result.trace, found.start or 0., cancel)
