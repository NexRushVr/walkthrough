"""Long tracking losses in the live log that the recording does not cover.

A "last minutes" save keeps a few minutes. The live log keeps the whole session. When a device was lost for a long
time before or after the saved minutes, the replay cannot show it, and the report has to say so first.
"""
import json
import math
from typing import NamedTuple
import numpy as np

from . import wear
from .replay import open_text

LONG_LOSS_S = 20.   # one loss this long, outside the recording, counts
LONG_TOTAL_S = 60.  # or this much lost time in all, for one device
JOIN_S = 600.       # losses closer together than this are one stretch
LEAD_S = 60.        # lost time of one device in the stretch before it takes the headline; less is a warning line
EARLY_S = 60.       # a recording may begin this long before the first line of its log
ON = 'tracking', 'coasting', 'reacquired'  # a held return logs no "tracking"
SAVED, STARTED, STOPPED = 'saved the last minutes: ', 'recording to ', 'recording stopped: '

ADVICE = ('Next time, save the last minutes right after the problem, before doing anything else. '
          'Or start a recording before you begin, so the whole session is kept.')


def _number(value):
    return type(value) in (int, float) and math.isfinite(value) and abs(value) < 1e15


def named(line, names):
    """Whether a log line names one of these recordings. A longer name that ends the same way is another recording."""
    return any(slash + name in line for name in names for slash in '/\\')


def tracked_from(timeline, t):
    """The first moment from t on at which this live log shows a device tracking: t itself when one already was.
    None when there is none. Nothing is known about a time before the log."""
    on, later = {}, []
    for event in timeline:
        device, kind, at = event['device'], event['kind'], event['t']
        if at is None or kind not in ON and kind not in ('lost', 'disconnected'):
            continue
        if at <= t:
            on[device] = kind in ON
            continue
        on.setdefault(device, event.get('previous') in ON)  # the first change of a device tells its state until then
        if kind in ON:
            later.append(at)
    return t if t >= 0 and any(on.values()) else min(later, default=None)


def begun(name, duration, note, timeline, first, *, cut_off=False):
    """When a recording began that the log does not name, in seconds from the first minute of the log, or None.
    note: the info.txt of the bug report. timeline: the events of the log."""
    from . import moment

    def on(time):
        t = (time - first).total_seconds()
        return tracked_from(timeline, t) == t

    start = moment.start_in_report(name, duration, note, on, cut_off=cut_off)
    return None if start is None else (start - first).total_seconds()


def recorded_window(path, names, duration, began=None):
    """Where the recording sits on the live log's clock: ({start_s, end_s}, the log's first minute as seconds
    after midnight), or nothing when that is not known.

    began(first minute): for a log that does not mention the recording, as some test builds write it, what begun() says.
    It only counts when this log is of the same SteamVR run."""
    from .driver_log import timestamp

    first = last = begin = end = None
    with open_text(path) as stream:
        for line in stream:
            if not (stamp := timestamp(line)):
                continue
            if first is None:
                first = stamp.replace(second=0, microsecond=0)
            t = last = (stamp - first).total_seconds()
            mark = next((mark for mark in (SAVED, STARTED, STOPPED) if mark in line), None)
            if not mark or not named(line, names):
                continue
            if mark == SAVED:
                begin, end = t - duration, t
            elif mark == STARTED:
                begin, end = t, t + duration
            elif begin is not None:
                end = t
    if begin is None and first is not None and began is not None:
        t = began(first)
        if t is not None and -EARLY_S <= t < last:
            begin, end = t, t + duration
    if begin is None or end <= begin:
        return None
    return dict(start_s=round(begin, 3), end_s=round(end, 3)), first.hour * 3600 + first.minute * 60


def place_recording(section, log, cache, inputs=None):
    """Note in the live-log section which part of it the recording covers. A trimmed clip is not placed."""
    from . import moment

    if inputs is not None and inputs.clip:
        return
    with np.load(cache, allow_pickle=False) as f:
        info = json.loads(str(f['info']))
        name = info.get('recording')
        duration = float(f['elapsed']) if 'elapsed' in f else None
    names = {f'{stem}.lhraw' for stem in (name,) if isinstance(stem, str) and stem}
    if inputs is not None and inputs.original_name:
        names.add(inputs.original_name)
    if not names or not _number(duration) or duration <= 0:
        return
    began = None
    if inputs is not None and inputs.info:
        with open(inputs.info, 'rb') as f:
            note = f.read(moment.INFO_BYTES)
        # A repacked report can have a recording with another name. info.txt still has the one that openhouse gave it.
        own = moment.NAMED.search(note)
        known = (*names, own[1].decode('ascii')) if own else tuple(names)

        def began(first):
            starts = (begun(each, duration, note, section['timeline'], first, cut_off=bool(info.get('cut_off')))
                      for each in known)
            return next((t for t in starts if t is not None), None)
    if found := recorded_window(log, names, duration, began):
        section['recording_window'], section['clock_s'] = found


def _dark(section):
    """Times when two or more devices were lost and none was tracking: stations off or asleep, or nobody playing."""
    tracking, lost, spans, since = set(), set(), [], None
    events = section.get('timeline')
    for row in events if isinstance(events, list) else ():
        row = row if isinstance(row, dict) else {}
        device, kind, t = row.get('device'), row.get('kind'), row.get('t')
        if kind not in ('tracking', 'coasting', 'reacquired', 'lost', 'disconnected') or not _number(t):
            continue
        # A device that has not tracked yet starts out lost. It is not a tracking loss.
        known = device in tracking or device in lost
        tracking.discard(device)
        lost.discard(device)
        if kind in ON:
            tracking.add(device)
        elif kind == 'lost' and known:
            lost.add(device)
        dark = len(lost) > 1 and not tracking
        if dark and since is None:
            since = t
        elif not dark and since is not None:
            spans.append((since, t))
            since = None
    return spans


class Loss(NamedTuple):
    start_s: float
    end_s: float
    device: str
    outside: float  # seconds on this side of the recording
    partly: bool    # the recording covers some of it
    dark: float     # seconds of the outside part when no device was tracking


def _outside(losses):
    return sum(loss.outside for loss in losses)


def _long(losses):
    """device -> its losses, for each device with one long loss or enough lost time in all."""
    devices = {}
    for loss in losses:
        devices.setdefault(loss.device, []).append(loss)
    return {device: own for device, own in devices.items()
            if max(loss.outside for loss in own) >= LONG_LOSS_S or _outside(own) >= LONG_TOTAL_S}


def _stretches(losses):
    """Lists of losses less than JOIN_S apart, of the devices that lost a long time on this side."""
    found, end = [], None
    for loss in sorted(loss for own in _long(losses).values() for loss in own):
        if end is None or loss.start_s - end > JOIN_S:
            found.append([])
            end = loss.end_s
        found[-1].append(loss)
        end = max(end, loss.end_s)
    return found


def find(section):
    """The stretch of long losses outside the recorded window, or nothing.

    Only losses that ended count: a device that was switched off or never came back was not being tracked at all.
    A loss that runs into the recording counts with its part outside, and the text says that it overlaps. Losses
    before and after the recording are separate stretches, so the stated time never spans a recording between them.
    A time when no device was tracking is reported only when there is nothing else, and never leads."""
    section = section if isinstance(section, dict) else {}
    window = section.get('recording_window')
    if not isinstance(window, dict) or not all(_number(window.get(key)) for key in ('start_s', 'end_s')):
        return None
    covered = window['start_s'], window['end_s']
    dark = _dark(section)
    before, after = [], []
    for row in section.get('losses') if isinstance(section.get('losses'), list) else ():
        if not isinstance(row, dict) or not isinstance(row.get('device'), str):
            continue
        start, end = row.get('start_s'), row.get('end_s')
        if not _number(start) or not _number(end) or end <= start:
            continue
        for side, a, b in ((before, start, min(end, covered[0])), (after, max(start, covered[1]), end)):
            if b > a:
                side.append(Loss(start, end, row['device'], b - a, end > covered[0] and start < covered[1],
                                 sum(max(0., min(b, off) - max(a, on)) for on, off in dark)))

    for asleep in (False, True):
        stretches = [devices for side in (before, after)
                     for losses in _stretches([loss for loss in side if (loss.dark >= loss.outside / 2) == asleep])
                     if (devices := _long(losses))]
        if stretches:
            break
    else:
        return None
    devices = max(stretches, key=lambda devices: sum(map(_outside, devices.values())))
    lead = max(devices, key=lambda device: _outside(devices[device]))
    own, every = devices[lead], [loss for losses in devices.values() for loss in losses]
    clock = section.get('clock_s')
    return dict(start_s=min(loss.start_s for loss in every), end_s=max(loss.end_s for loss in every), device=lead,
                lost_s=sum(loss.end_s - loss.start_s for loss in own), losses=len(own), asleep=asleep,
                alone_s=sum(loss.outside - loss.dark for loss in own),  # outside, while something else tracked
                longest_s=max(loss.end_s - loss.start_s for loss in own),
                others=[device for device in devices if device != lead], partly=any(loss.partly for loss in every),
                covered=covered, clock_s=clock if _number(clock) and 0 <= clock < 86400 else None)


def while_worn(section, replay):
    """The live log's part of a report, with what the recording knows about time off the body: its interruptions then
    say how much of them counts, as those of the replay do. Outside the recording nobody knows, so all of it counts."""
    window = section.get('recording_window') if isinstance(section, dict) else None
    losses = section.get('losses') if isinstance(section, dict) else None
    if (not isinstance(window, dict) or not all(_number(window.get(key)) for key in ('start_s', 'end_s'))
            or not isinstance(losses, list) or not all(isinstance(loss, dict) and 'device' in loss for loss in losses)):
        return section
    begin, end = window['start_s'], window['end_s']
    off = {device: dict(off=[dict(start_s=begin + a, end_s=min(begin + b, end), when=when)
                             for a, b, when in wear.spans(replay, device)])
           for device in {loss['device'] for loss in losses}}
    # Interruptions of the live log have only its own clock.
    found = dict(section, worn=dict(devices=off),
                 losses=[dict(loss, recording_s=loss.get('start_s')) for loss in losses])
    wear.mark(found, end)
    return found


def _clock(found, t, exact):
    seconds = int((found['clock_s'] + t) // 1) % 86400
    return f'{seconds // 3600:02}:{seconds // 60 % 60:02}' + (f':{seconds % 60:02}' if exact else '')


def _day(found, t):
    """The day of a moment when the nearest edge of the recording is on another day, else nothing."""
    begin, end = found['covered']
    days = int((found['clock_s'] + t) // 86400 - (found['clock_s'] + min(max(t, begin), end)) // 86400)
    side = 'before' if days < 0 else 'after'
    return '' if not days else f'the day {side}' if abs(days) == 1 else f'{abs(days)} days {side}'


def span(found, start, end):
    """A time as the PC's clock had it, with seconds when it is shorter than a minute."""
    first, last = (_clock(found, t, exact=end - start < 60) for t in (start, end))
    began, ended = _day(found, start), _day(found, end)
    if began and ended and began != ended:
        return f'{first} {began} to {last} {ended}'
    if began == ended:
        return f'{first}-{last}' + (f' {began}' if began else '')
    return f'{first}-{last}, ' + (f'starting {began}' if began else f'ending {ended}')


def _apart(found):
    """The same without the time of day, which a report with hidden IDs does not have: how far it is from the recording.
    Minutes since the log began would look like a time of day."""
    start, end, (begin, stop) = found['start_s'], found['end_s'], found['covered']

    def away(seconds):
        return lasted(seconds) if round(seconds) else 'right'

    if end <= begin:
        return f'ended {away(begin - end)} before the recording began'
    if start >= stop:
        return f'began {away(start - stop)} after the recording ended'
    if start >= begin:
        return f'went on for {lasted(end - stop)} after the recording ended'
    return f'began {away(begin - start)} before the recording' + (
        f' and went on for {lasted(end - stop)} after it' if round(end - stop) > 0 else ' did')


def lasted(seconds):
    seconds = round(seconds)
    if seconds >= 3600:
        return f'{seconds // 3600} h {seconds % 3600 // 60} min'
    return f"{seconds} second{'s' * (seconds != 1)}" if seconds < 90 else f'{seconds // 60} min {seconds % 60} s'


def leads(found):
    return not found['asleep'] and found['alone_s'] >= LEAD_S


def headline(found, own=False):
    """own: the recording has an interruption itself, so these are not 'the' long losses."""
    one = found['losses'] == 1 and not found['others']
    where = 'only partly in' if found['partly'] else 'not in'
    if own:
        also = '' if found['partly'] else 'also '  # the replay's interruption can be a part of this one
        what = f"The live log {also}has {'a long tracking interruption that is' if one else 'long tracking interruptions that are'}"
    else:
        what = 'A long tracking interruption is' if one else 'The long tracking interruptions are'
    when = (f"{_apart(found)}." if found['clock_s'] is None else
            f"happened at {span(found, found['start_s'], found['end_s'])}. "
            f"The recording covers {span(found, *found['covered'])}.")
    return (f"{what} {where} this recording. {'It' if one else 'They'} {when}"
            + (' No device was tracking for most of that time, so the base stations may have been off.'
               if found['asleep'] else ''))


def meaning(found):
    count = found['losses']
    detail = f"{count} interruptions, the longest {lasted(found['longest_s'])}" if count > 1 else 'one interruption'
    others = found['others']
    more = (f" {len(others)} more device{'s' if len(others) > 1 else ''} had long interruptions then too." if others else '')
    shown = ('The recording covers only part of that time, so the replay cannot show all of it.' if found['partly'] else
             'The recording was saved outside that time, so the replay cannot show what happened.')
    return (f"The live log shows {found['device']} without tracking for {lasted(found['lost_s'])} in that time "
            f"({detail}).{more} {shown} If the device was not worn then, ignore this.")


def facts(found):
    begin, end = found['covered']
    when, covers = ((_apart(found).capitalize(), lasted(end - begin)) if found['clock_s'] is None else
                    (span(found, found['start_s'], found['end_s']), span(found, begin, end)))
    return (('Long interruptions in the live log', when),
            ('This recording covers', covers),
            ('Longest interruption', lasted(found['longest_s'])))
