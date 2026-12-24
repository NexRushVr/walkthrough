"""Long tracking losses in the live log that the recording does not cover.

A "last minutes" save keeps a few minutes. The live log keeps the whole session. When a device was lost for a long
time before or after the saved minutes, the replay cannot show it, and the report has to say so first.
"""
import json
import math
from typing import NamedTuple
import numpy as np

from .replay import open_text
from .report import recording_time

LONG_LOSS_S = 20.   # one loss this long, outside the recording, counts
LONG_TOTAL_S = 60.  # or this much lost time in all, for one device
JOIN_S = 600.       # losses closer together than this are one stretch
LEAD_S = 60.        # lost time of one device in the stretch before it takes the headline; less is a warning line
SAVED, STARTED, STOPPED = 'saved the last minutes: ', 'recording to ', 'recording stopped: '

ADVICE = ('Next time, save the last minutes right after the problem, before doing anything else. '
          'Or start a recording before you begin, so the whole session is kept.')


def _number(value):
    return type(value) in (int, float) and math.isfinite(value) and abs(value) < 1e15


def recorded_window(path, names, duration):
    """Where the recording sits on the live log's clock: ({start_s, end_s}, the log's first minute as seconds
    after midnight), or nothing when the log does not mention this recording."""
    from .driver_log import timestamp

    first = begin = end = None
    with open_text(path) as stream:
        for line in stream:
            if first is None:
                if not (stamp := timestamp(line)):
                    continue
                first = stamp.replace(second=0, microsecond=0)
            mark = next((mark for mark in (SAVED, STARTED, STOPPED) if mark in line), None)
            if not mark or not any(name in line for name in names) or not (stamp := timestamp(line)):
                continue
            t = (stamp - first).total_seconds()
            if mark == SAVED:
                begin, end = t - duration, t
            elif mark == STARTED:
                begin, end = t, t + duration
            elif begin is not None:
                end = t
    if begin is None or end <= begin:
        return None
    return dict(start_s=round(begin, 3), end_s=round(end, 3)), first.hour * 3600 + first.minute * 60


def place_recording(section, log, cache, inputs=None):
    """Note in the live-log section which part of it the recording covers. A trimmed clip is not placed."""
    if inputs is not None and inputs.clip:
        return
    with np.load(cache, allow_pickle=False) as f:
        name = json.loads(str(f['info'])).get('recording')
        duration = float(f['elapsed']) if 'elapsed' in f else None
    names = {f'{stem}.lhraw' for stem in (name,) if isinstance(stem, str) and stem}
    if inputs is not None and inputs.original_name:
        names.add(inputs.original_name)
    if not names or not _number(duration) or duration <= 0:
        return
    if found := recorded_window(log, names, duration):
        section['recording_window'], section['clock_s'] = found


def _dark(section):
    """Times when two or more devices were lost and none was tracking: stations off or asleep, or nobody playing."""
    tracking, lost, spans, since = set(), set(), [], None
    events = section.get('timeline')
    for row in events if isinstance(events, list) else ():
        row = row if isinstance(row, dict) else {}
        device, kind, t = row.get('device'), row.get('kind'), row.get('t')
        if kind not in ('tracking', 'coasting', 'lost', 'disconnected') or not _number(t):
            continue
        # A device that has not tracked yet starts out lost. It is not a tracking loss.
        known = device in tracking or device in lost
        tracking.discard(device)
        lost.discard(device)
        if kind in ('tracking', 'coasting'):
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


def moment(found, t):
    """Time of day when the report still has the log's clock, else minutes into the live log."""
    if found['clock_s'] is None:
        return '+' + recording_time(max(0, t))
    minutes = int((found['clock_s'] + t) // 60) % 1440
    return f'{minutes // 60:02}:{minutes % 60:02}'


def _day(found, t):
    """The day of a moment when the nearest edge of the recording is on another day, else nothing."""
    begin, end = found['covered']
    days = int((found['clock_s'] + t) // 86400 - (found['clock_s'] + min(max(t, begin), end)) // 86400)
    side = 'before' if days < 0 else 'after'
    return '' if not days else f'the day {side}' if abs(days) == 1 else f'{abs(days)} days {side}'


def span(found, start, end):
    first, last = moment(found, start), moment(found, end)
    if found['clock_s'] is None:
        return f'{first}-{last} in the live log'
    began, ended = _day(found, start), _day(found, end)
    if began and ended and began != ended:
        return f'{first} {began} to {last} {ended}'
    if began == ended:
        return f'{first}-{last}' + (f' {began}' if began else '')
    return f'{first}-{last}, ' + (f'starting {began}' if began else f'ending {ended}')


def lasted(seconds):
    seconds = round(seconds)
    if seconds >= 3600:
        return f'{seconds // 3600} h {seconds % 3600 // 60} min'
    return f'{seconds} seconds' if seconds < 90 else f'{seconds // 60} min {seconds % 60} s'


def leads(found):
    return not found['asleep'] and found['alone_s'] >= LEAD_S


def headline(found, own=False):
    """own: the recording has an interruption itself, so these are not 'the' long losses."""
    one = found['losses'] == 1 and not found['others']
    where = 'only partly in' if found['partly'] else 'not in'
    if own:
        also = '' if found['partly'] else 'also '  # the replay's interruption can be a part of this one
        what = f"The live log {also}has {'a long tracking loss that is' if one else 'long tracking losses that are'}"
    else:
        what = 'A long tracking loss is' if one else 'The long tracking losses are'
    return (f"{what} {where} this recording. "
            f"{'It' if one else 'They'} happened at {span(found, found['start_s'], found['end_s'])}. "
            f"The recording covers {span(found, *found['covered'])}."
            + (' No device was tracking for most of that time, so the base stations may have been off.'
               if found['asleep'] else ''))


def meaning(found):
    count = found['losses']
    detail = f"{count} losses, the longest {lasted(found['longest_s'])}" if count > 1 else 'one loss'
    others = found['others']
    more = (f" {len(others)} more device{'s' if len(others) > 1 else ''} had long losses then too." if others else '')
    shown = ('The recording covers only part of that time, so the replay cannot show all of it.' if found['partly'] else
             'The recording was saved outside that time, so the replay cannot show what happened.')
    return (f"The live log shows {found['device']} without tracking for {lasted(found['lost_s'])} in that time "
            f"({detail}).{more} {shown} If the device was not worn then, ignore this.")


def facts(found):
    return (('Long losses in the live log', span(found, found['start_s'], found['end_s'])),
            ('This recording covers', span(found, *found['covered'])),
            ('Longest loss', lasted(found['longest_s'])))
