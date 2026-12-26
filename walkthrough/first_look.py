"""The first look: what openhouse itself noted while you played, before or without a replay.

A bug report holds logs/openhouse.txt, the driver's own log of the whole SteamVR session. It names each time a device
lost tracking and came back, with the PC's time of day. Reading it takes a fraction of a second. It needs no lhtool
and does not care whether SteamVR runs. A recording made with Record session has the same events in the driver log
beside it.

It knows less than a replay: nothing about jumps, light, wireless or body parts. So its answer is always marked as
the live log, and the full report replaces it. The device it names is picked by the report's own rule.
"""
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from functools import lru_cache
import gzip
import json
import re
from time import monotonic
import zipfile
import zlib

from . import capture_scan, driver_log, log_stretch, moment, replay, verdicts as v
from .report import recording_time

LOGS = 'logs/openhouse.txt', 'logs/openhouse.previous.txt'
LOG_BYTES = 64 << 20   # a log beyond this is not read here. The largest seen has 4 MB
LINE_BYTES = 1 << 20   # a longer row of the driver log has lost its end
MOST_EVENTS = 200_000  # state changes that are read. A real session has a few thousand
# How long the first answer may take on a slow PC or with a long recording. It then says that it can change, and the
# whole answer follows. So the time never decides what the last word about a recording is.
SCAN_S = 3.            # to measure a recording when its log does not say when it ended
EVENTS_S = 20.         # to read the events beside a long recording. What was read until then is used, and said
AFTER_S = 60.          # a device that is not back this long after the recording did not come back
SPARE_S = 300.         # one that was gone this long before the recording, and all through it, was probably not in use
LATE_S = 20.           # a device that looks this long for its first position is worth a line
KEPT_S = 360.          # the last minutes are at most this long
WORDS = '->', 'REACQUIRED', 'disconnected'
WORD_BYTES = tuple(word.encode() for word in WORDS)
MARKS = log_stretch.SAVED, log_stretch.STARTED, log_stretch.STOPPED
CLIP = re.compile(rb'^(?:trimmed from|original recording) ', re.M)
TAKEN = re.compile(r'recording-(\d{8}-\d{6})(-last)?(?:[.-]|$)', re.I)
# openhouse sets a device up again after each new connection, without a position. A replay lists that as lost.
SETUP = re.compile(r'\b(tracking|coasting|lost|disconnected) -> uninitialized\b')
BEFORE = dict(tracking=('tracking',), coasting=('tracking',), lost=('tracking', 'lost'), uninitialized=('lost',))
HAND = re.compile(r'^ +(LHR-[A-Z0-9_-]{1,60}) controller [^\n:]{0,60}\b(left|right)\b[^\n:]{0,60}: ', re.I | re.M)
# Never RuntimeError itself: a cancelled job is one.
DAMAGE = OSError, EOFError, ValueError, NotImplementedError, zipfile.BadZipFile, zlib.error

RECORDED, MINUTES = 'while you recorded', 'in the minutes you saved'  # Record session, and Save last 5 minutes
SINCE, SESSION = 'after this recording began', 'in this SteamVR session'  # when it is not known where the recording ends
NEAR = 'around the time you recorded'  # it is all in there, and nobody knows where in it the recording begins
PART = {RECORDED: 'of the recording', MINUTES: 'of the minutes you saved', SINCE: 'after this recording began',
        SESSION: 'of this SteamVR session'}
SOURCE = 'From the live log that openhouse wrote while you played. It does not show jumps, weak light or wireless problems.'
AGAIN = ('The full check calculates tracking again from the recording. Its times can differ a little, and it can find '
         'short interruptions that the log does not have.')
DAMAGED = 'Part of the log could not be read, so this may not be all.'
SEES = 'check that it can see a base station. If it was a spare, switch it off.'
START_ONLY = 'This covers only the first {} of the recording. The rest takes longer to read.'
STILL = 'We are still reading the recording, so this answer can change.'
READ_PART = 'in the part of the log that could be read'


@dataclass(frozen=True)
class Look:
    rating: str
    headline: str
    lines: tuple
    more: tuple = ()       # for More detail
    device: str = ''       # the device in the headline, also when the text does not name it
    scope: str = RECORDED
    duration: float = 0.   # seconds that this covers
    events: tuple = ()     # (from, to, whether it is the device in the headline) of each loss in it, in seconds
    disconnects: tuple = ()  # the same for each disconnect, until the device tracks again


@dataclass
class _Log:
    section: dict          # driver_log.breakdown() of the state changes only
    last: float            # seconds from the start of the log to its last line
    first: datetime | None = None  # the time of day at zero
    marks: tuple = ()      # (seconds, which of MARKS, line)
    note: str = ''         # what to say when not all of it was read,
    part: str = ''         # and what a headline calls the part that was
    placed: bool = True    # whether zero is known to be where the recording begins, for a log beside a recording


def _states(rows, begin=0.):
    """driver_log's timeline and losses of a live log, with the rules it has for a replay: only a device that tracked can
    lose tracking, and after a disconnect it has to be found first. begin: the start of the log, in seconds."""
    rows = [(t, serial, SETUP.sub(r'\1 -> lost', line)) for t, serial, line in rows]
    timeline = driver_log._with_returns(driver_log.breakdown(rows)['timeline'])
    # A log that starts in the middle of a session: the first change of a device tells its state until then.
    before = {event['device']: event['previous'] for event in reversed(timeline) if 'previous' in event}
    timeline[:0] = [dict(device=device, kind=kind, t=min(0., begin))
                    for device, state in before.items() for kind in BEFORE.get(state, ())]
    return dict(timeline=timeline, losses=driver_log.losses(timeline, [], True))


def _read_log(path):
    """The state changes and recording marks in a live log. A damaged one counts up to the damage."""
    first, last, rows, marks, note = None, 0., [], [], ''
    try:
        with replay.open_text(path) as stream:
            for line in replay.interruptible(stream):
                stamp = driver_log.timestamp(line)
                if stamp is None:
                    continue
                if first is None:
                    first = stamp.replace(second=0, microsecond=0)  # as in driver_log.log_rows
                t = last = (stamp - first).total_seconds()
                if any(word in line for word in WORDS):
                    if len(rows) >= MOST_EVENTS:
                        note = DAMAGED
                        break
                    rows.append((t, None, line))
                elif mark := next((mark for mark in MARKS if mark in line), None):
                    marks.append((t, mark, line))
    except DAMAGE:
        note = DAMAGED
    return None if first is None else _Log(_states(rows), last, first, tuple(marks), note, READ_PART * bool(note))


def _event_lines(stream, late):
    """The rows with a state change in a driver log beside a recording, its first and its last whole row, and a note when
    that is not all of it. The poses between them, nearly the whole file, are never split into lines. late: see read."""
    lines, ends, rest, note, deadline = [], [], b'', '', monotonic() + EVENTS_S
    try:
        with gzip.GzipFile(fileobj=stream) as packed:
            while piece := packed.read1(1 << 20):
                replay.check_cancel(replay.worker_cancel.get())
                block = rest + piece
                cut = block.rfind(b'\n') + 1
                rest = block[cut:]
                if not cut:
                    if len(rest) > LINE_BYTES:
                        rest, note = b'', DAMAGED
                    continue
                if not ends:
                    ends = [block[:block.find(b'\n')]]
                ends[1:] = [block[block.rfind(b'\n', 0, cut - 1) + 1:cut]]
                at = block.find(b'"event"', 0, cut)
                while at >= 0:
                    end = block.find(b'\n', at)
                    line = block[block.rfind(b'\n', 0, at) + 1:end]
                    if any(word in line for word in WORD_BYTES):
                        lines.append(line)
                    at = block.find(b'"event"', end, cut)
                slow = late is not None and monotonic() > deadline
                if slow or len(lines) > MOST_EVENTS:
                    note = START_ONLY
                    if slow:
                        late.append(True)
                    break
    except DAMAGE:
        note = DAMAGED
    return lines, ends, note


def _row(line):
    try:
        row = json.loads(line)
        t = row['t']
        return (float(t), row.get('event')) if type(t) in (int, float) and abs(t) < 1e10 else None
    except (ValueError, KeyError, TypeError, AttributeError, OverflowError, RecursionError):
        return None


def _read_events(stream, recording, late=None):
    """The driver log beside a recording: a log of just that recording. None without a usable row.
    recording: its path, or the member of a zip. Nothing when it cannot be read here.

    Both have the same clock. The log can begin first, because a recording begins with the first device that is on."""
    lines, ends, note = _event_lines(stream, late)
    ends = [row[0] for row in map(_row, ends) if row]
    if not ends or not 0 <= ends[-1] - ends[0] < 1e6:
        return None
    first, last = ends[0], ends[-1]
    zero = _began(recording) if recording else None
    placed = zero is not None and first - log_stretch.EARLY_S <= zero < last
    if not placed:
        zero = first
    rows = [(row[0] - zero, None, row[1]) for row in map(_row, replay.interruptible(lines))
            if row and isinstance(row[1], str) and first - 1 <= row[0] <= last + 1 and any(word in row[1] for word in WORDS)]
    until = recording_time(last - zero)
    return _Log(_states(rows, first - zero), last - zero, note=note.format(until), placed=placed,
                part=READ_PART if note == DAMAGED else f'in the first {until} of the recording' if note else '')


def _began(recording):
    """The time of the first record in a recording, or None."""
    with suppress(*DAMAGE), recording.open('rb') as stream:
        found = _scan(stream, whole=False)
        return found and found.start
    return None


def _length(stream, late=None):
    """(seconds in a recording, whether it was cut off). Without seconds when the file is damaged, or when finding out
    takes too long for the first answer."""
    found = _scan(stream, late=late)
    if not found or found.start is None or found.last <= found.start:
        return None, False
    return found.last - found.start, found.cut_off


def _scan(stream, whole=True, late=None):
    """What the record headers of a recording say, or None. whole: read all of it, else up to the first record."""
    found = capture_scan.Scan()
    walker, deadline = capture_scan._Walker(found), monotonic() + SCAN_S
    try:
        head = stream.read(2)
        stream.seek(0)
        packed = gzip.GzipFile(fileobj=stream) if head == b'\x1f\x8b' else None
        read = packed.read1 if packed else stream.read
        while piece := read(1 << 20):
            replay.check_cancel(replay.worker_cancel.get())
            walker.feed(piece)
            if not whole and found.start is not None:
                break
            if late is not None and monotonic() > deadline:
                late.append(True)
                return None
    except EOFError:
        found.cut_off = True  # it ends here
    except DAMAGE:
        return None
    found.cut_off |= bool(walker.tail)
    return found


def _by_name(log, name, measure, info):
    """_window for a log that does not name the recording. The time in the name is when a session began or when the last
    minutes were saved. The report can be saved hours later, and the log goes on until then."""
    if not (taken := TAKEN.match(name)):
        return None
    try:
        t = (datetime.strptime(taken[1], '%Y%m%d-%H%M%S') - log.first).total_seconds()
    except ValueError:
        return None
    last = bool(taken[2])
    # The log can be quiet for a while before the last minutes are saved, but it has begun by then.
    earliest, latest = (0., log.last + KEPT_S) if last else (-log_stretch.EARLY_S, log.last)
    if not earliest <= t < latest:
        return None
    length, cut_off = measure()
    if length is None:
        return (0., log.last, SESSION) if last else (max(0., t), log.last, SINCE)
    timeline = log.section['timeline']
    begin = log_stretch.begun(name, length, info, timeline, log.first, cut_off=cut_off)  # as the full report has it
    if begin is not None:
        return (begin, begin + length, MINUTES if last else RECORDED) if -log_stretch.EARLY_S <= begin < log.last else None
    if last:
        return 0., log.last, SESSION
    # No device tracked at first. The recording began with the first one that was on, at the latest when one tracked. So it
    # cannot have ended later than this. While all of them were off, there was nothing to lose.
    first = log_stretch.tracked_from(timeline, t)
    lost = any(row['start_s'] <= t and (_end(row) is None or _end(row) > t) for row in log.section['losses'])
    return (max(0., t) if lost or first is None else first,
            log.last if first is None else min(first + length, log.last), NEAR)


def _window(log, name, measure, info=b''):
    """(from, to, scope) of the recording on the log's clock. None when the log is of another SteamVR run.

    name: the file name that openhouse gave the recording. measure() returns what _length does. It is only asked when
    the log does not say when the recording ended. info: the info.txt of the bug report."""
    begin = end = None
    taken = TAKEN.match(name)
    whole = MINUTES if taken and taken[2] else RECORDED
    for t, mark, line in log.marks:
        if not any(slash + name in line for slash in '/\\'):
            continue
        if mark == log_stretch.STOPPED:
            end = t if begin is not None else end
        else:
            begin, end = (None, t) if mark == log_stretch.SAVED else (t, None)
    if begin is None and end is None:
        if not (found := _by_name(log, name, measure, info)):
            return None
        begin, end, whole = found
    elif begin is None or end is None:
        length, _ = measure()
        if length is None:
            return (0., log.last, SESSION) if begin is None else (max(0., begin), log.last, SINCE)
        begin, end = (end - length, end) if begin is None else (begin, begin + length)
    begin = max(0., begin)
    if log.note:
        end = min(end, log.last + 1)  # nothing is known after the damage
    return (begin, end, whole) if end > begin else None


def _hands(info):
    """Which controller is for which hand, as openhouse lists them. A second pair makes that hand unknown."""
    sides = {}
    for device, side in HAND.findall(info.decode('utf-8', 'replace')):
        sides.setdefault(side.lower(), set()).add(device.upper())
    return {device: f'{side} controller' for side, devices in sides.items() if len(devices) == 1 for device in devices}


def _long(seconds):
    if seconds >= 90:
        return log_stretch.lasted(seconds)
    return v.seconds(round(seconds) if seconds >= 10 else round(seconds, 1) if seconds >= 1 else seconds)


def _end(row):
    """When a loss or a disconnect ended, or None."""
    return next((row[key] for key in ('end_s', 'disconnected_s') if row.get(key) is not None), None)


def _clipped(row, start, end):
    """A loss as a replay of just this time lists it: only the part from start to end, and one that ends later has no end.
    began: when it really began. whole_s: how long it really was."""
    began, first = row['start_s'] - start, max(0., row['start_s'] - start)
    known = {key: row[key] - start for key in ('end_s', 'disconnected_s') if row.get(key) is not None and row[key] <= end}
    return dict(known, device=row['device'], start_s=first, began=began, whole_s=row['duration_s'],
                duration_s=round(known['end_s'] - first, 6) if 'end_s' in known else None)


def _disconnects(timeline, length):
    """Each disconnect of a device that had tracked, until it tracks again: rows as from _clipped, end_s only when it did.
    The normal shutdown at the end is left out, as in verdicts.lasting_disconnects."""
    tracked, since, found = set(), {}, []
    for event in timeline:
        device, kind, t = event['device'], event['kind'], event['t']
        if kind == 'tracking':
            tracked.add(device)
            if device in since:
                found.append(dict(device=device, began=since.pop(device), end_s=t))
        elif kind == 'disconnected' and device in tracked:
            since.setdefault(device, t)
    found += [dict(device=device, began=t) for device, t in since.items() if t < length - v.SHUTDOWN_SECONDS]
    return [dict(row, start_s=max(0., row['began'])) for row in found if row.get('end_s', length) > 0]


def _late(timeline):
    """(device, when) of each one that looked for its first position for long after the start and then found it."""
    since, found = {}, []
    for event in timeline:
        device, kind, t = event['device'], event['kind'], event['t']
        if kind == 'tracking' and since.get(device) is not None and t - max(0., since[device]) >= LATE_S:
            found.append((device, t))
        if kind == 'lost':
            since.setdefault(device, t)
        elif kind == 'tracking':
            since[device] = None  # its first position. After that it can only lose tracking
        elif kind == 'disconnected' and since.get(device) is not None:
            del since[device]
    return found


def _describe(log, start, end, scope, *, hands=None, hidden=False):
    """The answer for the time from start to end, or None when the log knows no device that tracked before the end."""
    length, clock = end - start, None if hidden else log.first
    placed = log.placed and scope != NEAR
    timeline = [dict(event, t=event['t'] - start) for event in log.section['timeline'] if event['t'] <= end]
    if not any(event['kind'] in ('tracking', 'reacquired') for event in timeline):
        return None
    section = dict(timeline=timeline, recording_offset_s=0.)
    losses = [_clipped(row, start, end) for row in log.section['losses']
              if row['start_s'] < end and (_end(row) is None or _end(row) > start)]

    def always(row):
        return row['began'] <= -SPARE_S and _end(row) is None

    offs = _disconnects(timeline, length)
    lost, off = ([row for row in rows if not always(row)] for rows in (losses, offs))
    gone, dead = ([row['device'] for row in rows if always(row)] for rows in (losses, offs))

    def who(device, lead=None):
        hand = (hands or {}).get(device)
        return (f'your {hand}' if hand else device if not hidden else 'one device' if lead is None else
                'this device' if device == lead else 'another device')

    def when(t):
        """Time of day and place in the recording. With hidden IDs only the second. Nothing when it is not known."""
        place = recording_time(max(0., t)) + {SESSION: ' into the session', SINCE: ' after the recording began'}.get(
            scope, ' into the recording')
        time = f'at {clock + timedelta(seconds=start + t):%H:%M:%S}' if clock else ''
        return ', '.join(filter(None, (time, placed and place)))

    def others(count, did):
        return f"{count} more device{'s' if count > 1 else ''} {did} too." if count else ''

    def took(row):
        return (length if _end(row) is None else _end(row)) - row['start_s']

    def first(seconds):
        """How long something lasted that was already so at the start."""
        return f'the first {_long(seconds)} {PART[scope]}' if placed else f'{_long(seconds)} {scope}'

    def still(device, state):
        """What is known about a device that did not track at the end."""
        back = any(event['t'] > end and event['device'] == device and event['kind'] == 'tracking'
                   for event in log.section['timeline'])
        if log.note and end >= log.last:
            return '. We cannot tell for how long.'
        if not back and not log.note and log.last - end >= AFTER_S:
            return ' and did not come back.'
        if back and scope == NEAR:
            return '.'  # it may have come back while recording or after that
        return f" and was {state} when the {'recording' if scope in (RECORDED, MINUTES) and end <= log.last else 'log'} ended."

    def moment(row, times):
        """When the row in a sentence was, of so many of its device."""
        which = 'That' if times == 1 else 'The last one' if _end(row) is None else 'The longest'
        if not (placed or clock):
            return ''
        if row['began'] <= 0:
            at = f" at {clock + timedelta(seconds=start + row['began']):%H:%M:%S}," if clock else ''
            return f'{which} began{at} before the recording.'
        return f"{which} was {when(row['start_s'])}."

    def ignore(row, device):
        return f'If {device} was not in use then, ignore this.' if took(row) >= log_stretch.LONG_LOSS_S else ''

    # What else kept a device without tracking: (device, sentence about it, what more to say when it leads, and when not).
    notes = []

    def group(devices, did, advice):
        if devices:
            more = f' and {len(devices) - 1} more' if len(devices) > 1 else ''
            notes.append((devices[0], '{}' + f'{more} {did}', (advice,), ''))

    if off:
        row = max(off, key=took)
        device, times = row['device'], sum(other['device'] == row['device'] for other in off)
        more = others(len({other['device'] for other in off}) - 1, 'disconnected')
        if row['began'] <= 0 and _end(row) is None:
            text = f'{{}} was disconnected {scope}.'
        elif _end(row) is None or times > 1:
            text = '{} disconnected ' + (f'{times} times {scope}' if times > 1 else scope) + (
                still(device, 'not back') if _end(row) is None else f' and had no tracking for up to {_long(took(row))}.')
        else:
            text = (f'{{}} was disconnected and had no tracking for {first(took(row))}.' if row['began'] <= 0 else
                    f'{{}} disconnected {scope} and had no tracking for {_long(took(row))}.')
        notes.append((device, text, (' '.join(filter(None, (moment(row, times), more))), ignore(row, who(device))), more))
    group(gone, f'had no tracking {scope}.', f'It was lost before that. If you wore it, {SEES}')
    group(v.never_tracked(section, length), 'never started tracking.',
          f'It was connected but never found its position. If you wore it, {SEES}')
    if late := _late(timeline):
        device, t = max(late, key=lambda row: row[1])
        notes.append((device, f"{{}} started tracking {'only ' + when(t) if when(0) else 'late'}.", (),
                      others(len(late) - 1, 'started late')))
    group(dead, 'stayed disconnected the whole time.', '')

    def told(rest, lead=None):
        """The notes in one line, below another headline."""
        texts = [f'{text.format(who(device, lead))} {more}'.strip() for device, text, _, more in rest]
        return ' '.join(text[0].upper() + text[1:] for text in texts)

    def answer(rating, headline, *lines, device='', more=()):
        unsure = {SESSION: 'We cannot tell which part of this is in the recording.',
                  SINCE: 'This can include time after the recording ended.',
                  NEAR: 'We cannot tell exactly when the recording began.'}.get(scope)
        lines = *lines, unsure, log.note, SOURCE
        spans = [tuple((row['start_s'], row['start_s'] + took(row), row['device'] == device) for row in rows)
                 for rows in (losses if device in gone else lost, off)]
        return Look(rating, headline[0].upper() + headline[1:], tuple(filter(None, lines)), (*more, AGAIN), '' if hidden else device,
                    scope, length, *spans)

    outside = None
    if scope in (RECORDED, MINUTES) and log.first is not None:
        outside = log_stretch.find(dict(log.section, recording_window=dict(start_s=start, end_s=end),
                                        clock_s=clock and clock.hour * 3600 + clock.minute * 60))
    stretch = (log_stretch.headline(outside, own=True),) if outside else ()
    if lost:
        # The report's rule for the device it names.
        repeated = v._repeated(lost)
        lead = max(lost, key=lambda row: (v._problem(row, repeated, section, length), v.lasted(row, section, length)))
        device, name = lead['device'], who(lead['device'])
        times, long = sum(row['device'] == device for row in lost), _long(took(lead))
        then = ', then disconnected.' if 'disconnected_s' in lead else '.'
        if times > 1:
            headline = f'{name} lost tracking {times} times {scope}' + (
                still(device, 'still lost') if _end(lead) is None else f', the longest for {long}.')
        elif lead['began'] <= 0 and _end(lead) is None:
            headline = f'{name} had no tracking {scope}.'
        elif _end(lead) is None:
            headline = f'{name} lost tracking {scope}' + still(device, 'still lost')
        elif lead['began'] <= 0:
            headline = f'{name} had no tracking for {first(took(lead))}{then}'
        else:
            headline = f'{name} lost tracking for {long} {scope}{then}'
        came = f"It came back after {_long(lead['whole_s'])}." if _end(lead) is None and lead['whole_s'] else ''
        about = moment(lead, times), came, others(len({row['device'] for row in lost}) - 1, 'lost tracking')
        # A problem of this recording is one that is in it. For the other two nobody knows.
        problem = scope not in (SINCE, SESSION) and v._problem(lead, repeated, section, length)
        return answer(v.PROBLEM if problem else v.CHECK, headline,
                      ' '.join(filter(None, about)), ignore(lead, name), told(notes, device), device=device, more=stretch)
    if outside and log_stretch.leads(outside):
        found = dict(outside, device=who(outside['device']))
        return answer(v.CHECK, log_stretch.headline(found), log_stretch.meaning(found),
                      'In this recording: ' + told(notes, outside['device']) if notes else None, device=outside['device'])
    if notes and notes[0][0] not in dead:
        device, text, lines, _ = notes[0]
        return answer(v.CHECK, text.format(who(device)), *lines, told(notes[1:], device), device=device, more=stretch)
    if notes:
        return answer(v.UNKNOWN, f'No connected device lost tracking {log.part or scope}.',
                      f"{told(notes)} If you wore {'one' if len(dead) > 1 else 'it'}, check that it is switched on.", *stretch)
    return answer(v.UNKNOWN, f'No device lost tracking {log.part or scope}.', log_stretch.headline(outside) if outside else None)


def _usable(member, limit=None):
    """A member that zipfile can read here: not encrypted, and of a method that openhouse uses."""
    return (not member.flag_bits & 1 and member.compress_type in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
            and (limit is None or member.file_size <= limit))


def _in_zip(path, hidden, late):
    with zipfile.ZipFile(path) as archive:
        members = {member.filename: member for member in archive.infolist() if not member.is_dir()}
        captures = [name for name in members if name.startswith('recording/') and name.count('/') == 1
                    and replay._capture_stem(name.split('/')[1])]
        if len(captures) != 1:
            return None  # the full check says what is wrong with it
        capture, info = captures[0], b''
        if 'info.txt' in members and _usable(members['info.txt']):
            with suppress(*DAMAGE), archive.open('info.txt') as stream:
                info = stream.read(moment.INFO_BYTES)
        if CLIP.search(info):
            return None  # a cut made with Walkthrough: its log is of the whole session, and the cut is not placed in it
        stem = replay._capture_stem(capture.split('/')[1])
        name = stem + '.lhraw'
        if not TAKEN.match(name) and (original := moment.NAMED.search(info)):
            name = original[1].decode('ascii')

        @lru_cache(maxsize=None)
        def measure():
            if not _usable(members[capture]):
                return None, False
            with archive.open(capture) as stream:
                return _length(stream, late)

        for item in LOGS:
            if item in members and _usable(members[item], LOG_BYTES) and (log := _read_log(zipfile.Path(archive, item))):
                if ((window := _window(log, name, measure, info))
                        and (found := _describe(log, *window, hands=_hands(info), hidden=hidden))):
                    return found
        beside = f'recording/{stem}.driver.jsonl.gz'
        if beside in members and _usable(members[beside]):
            with archive.open(beside) as stream:
                log = _read_events(stream, _usable(members[capture]) and zipfile.Path(archive, capture), late)
            return log and _describe(log, 0., log.last, RECORDED, hands=_hands(info), hidden=hidden)
    return None


def _beside(path, hidden, late):
    found = replay._first_file([path.with_name(replay._capture_stem(path.name) + '.driver.jsonl.gz')])
    if found is None:
        return None
    with found.open('rb') as stream:
        log = _read_events(stream, path, late)
    return log and _describe(log, 0., log.last, RECORDED, hidden=hidden)


def read(source, *, hidden=False, late=None):
    """The first look at a bug report or a recording. None when nothing in it or beside it tells how tracking went.

    late: a list, for an answer within seconds. It gets an entry when that was too short to read everything. The answer
    then says so, and the same call without a list gives the whole one, however long it takes.
    Only a cancelled job raises. Whatever is wrong with a file, the full check says it better."""
    if isinstance(source, replay.Inputs):
        source = source.archive or source.recording
    paths = [source] if not isinstance(source, (list, tuple)) else source
    try:
        for path in map(replay.local_path, paths):
            if path.suffix.lower() == '.zip' and len(paths) == 1:
                found = _in_zip(path, hidden, late)
            elif replay._capture_stem(path.name):
                found = _beside(path, hidden, late)
            else:
                continue
            if found and late:
                *lines, source = found.lines
                found = replace(found, lines=(*lines, STILL, source))
            return found
    except DAMAGE:
        pass
    return None
