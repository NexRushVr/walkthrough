"""Battery per tracker: charge at the start and the end, charging or not, how fast it drains, how long it lasts.

Trackers and controllers report their charge about every ten seconds: whole percents, and a bit that is set while
they get power. The bit cannot tell a cable from a power pack. A tracker that moved while it charged was being
worn, so it carried its power with it.

The limits below were checked on 35 recordings of eleven VIVE Tracker 3.0 units, with 128 stretches of 40 minutes
or more on their own battery. A device that reports nothing is left out, and nothing is said about it.
"""
from collections import namedtuple
from html import escape
import json
import math
from statistics import median

import numpy as np

from . import body_names, recording as lhraw, wear
from .body_roles import not_worn, placements
from .replay import check_cancel
from .report import recording_time, table
from .verdicts import CHECK, GOOD, UNKNOWN, Verdict, _dict, _number, _role

LOW = 20            # percent. The live overlay calls a battery low from here too
SLIP = 5            # percent. Without power the charge never rises or falls by more between two reports
SILENT_S = 60.      # reports come every ten seconds: after a longer silence nothing is known about the device
REPORT_S = 10.      # the usual time between two reports
JOIN_S = 60.        # near a full battery the charging bit can blink many times a second. That is still charging
BLIP_S = 15.        # shorter than this is a touch of the plug, not charging
LASTED_S = 300.     # how long a tracker ran on its own battery before it counts as such
# Last heard longer than this before the end, so nobody knows its charge at the end. In 35 recordings three devices
# fell silent early, by 436 seconds or more. All others were heard within 30 seconds of the last report.
GONE_S = 300.
FULL = 95           # percent. Charging and at least this full: nothing left to do
STEPS = 5           # percent steps seen before a pace is given: 16 to 20 minutes on a tracker
STEADY = 1.5        # no step may take this many times longer or shorter than the middle one
# The gauge falls faster on the lower half, so a straight line promises too much. Drawn from the first moment a pace
# is given, 126 of 127 tracker stretches lasted at least this share of it (the other one .84), and all 16 controller
# stretches did. The line itself missed the last level by half a percent in the middle case and 5.6 at worst.
KEPT = .85
# Two trackers are compared over the levels both passed through, never by their overall pace, which depends on the
# level. In 84 comparisons the usual unit went .93 to 1.14 times as fast as the middle of the others. One unit was
# the fastest nearly every time and is the only one that went over the limit, once.
FASTER, COMMON, OTHERS = 1.2, 8, 3
MOVING_DPS = 45.    # as the timeline's "active", for a tracker
# Share of the seconds with power in which a tracker moved at least that fast. Worn ones had .10 to .31, ones that
# charged beside the player 0 to .05. Measured over at least LASTED_S: one that was plugged in for 70 seconds had .17
# from the hand that did it.
MOVED = .08


class Log:
    """The battery reports of one recording, as runs of equal ones: [first second, last second, percent, charging]."""

    def __init__(self):
        self.devices = {}

    def add(self, serial, t, raw):
        percent, charging = raw & 0x7f, raw >> 7 & 1
        if percent > 100 or not percent and not charging:
            return  # a device that does not know its charge yet sends 0. openhouse leaves that out too
        t = round(t, 2)
        runs = self.devices.setdefault(serial, [])
        if runs and runs[-1][2:] == [percent, charging] and t - runs[-1][1] <= SILENT_S:
            runs[-1][1] = max(t, runs[-1][1])
        else:
            runs.append([t, t, percent, charging])


def read(recording, start, cancel=None, *, pulls=None):
    """Battery reports and optionally trigger pairs for older analyses. start is the capture start.

    Only radio packets and button reports carry them, so all other reports are skipped."""
    log, kinds = Log(), {}

    class Sink(lhraw.Sink):
        def on_endpoint(self, e):
            if pulls is not None:
                pulls.reset(e.serial)

        def on_radio_reset(self, serial, ep, host, why):
            if pulls is not None:
                pulls.reset(serial)

        def on_trigger(self, serial, ep, host, value):
            if pulls is not None:
                pulls.add(serial, host - start, value)

        def on_battery(self, serial, ep, host, raw, millivolts=None):
            if serial.startswith('LHR-'):
                log.add(serial, host - start, raw)

    decoder = lhraw.Decoder(Sink())
    for index, item in enumerate(lhraw.read_records(recording, cut_off=lambda: None)):
        if index % 4096 == 0:
            check_cancel(cancel)
        if item[0] == 'endpoint':
            kinds[item[1].ep] = item[1].kind
            decoder.add_endpoint(item[1])
        elif kinds.get(item[2]) in (lhraw.KIND_WIRELESS, lhraw.KIND_BUTTONS):
            decoder.on_report(*item[1:])
    return log


def _segments(runs):
    """The runs, each stretched to the start of the next unless the device was silent in between."""
    out = []
    for i, (start, end, percent, charging) in enumerate(runs):
        after = runs[i + 1][0] if i + 1 < len(runs) else end
        out.append((start, after if 0 <= after - end <= SILENT_S else end, percent, charging))
    return out


def _power(segments):
    """When the device had power, with short breaks closed: [[from, to]]."""
    spans = []
    for start, end, _, charging in segments:
        if charging and spans and start - spans[-1][1] <= JOIN_S:
            spans[-1][1] = max(end, spans[-1][1])
        elif charging:
            spans.append([start, end])
    return [span for span in spans if span[1] - span[0] >= BLIP_S]


def _last_charge(power):
    """The charge that ended last. A loose plug or a blinking supply splits a charge, so stretches less than LASTED_S
    apart are added until there is enough to tell whether the device was worn."""
    spans = power[-1:]
    for start, end in reversed(power[:-1]):
        if spans[0][0] - end >= LASTED_S or sum(b - a for a, b in spans) >= LASTED_S:
            break
        spans.insert(0, [start, end])
    return spans


def _own(segments, power):
    """Stretches on its own battery, each a list of segments without a silence in it."""
    stretches, last = [], None
    for segment in segments:
        if any(start <= segment[0] < end for start, end in power):
            last = None
            continue
        if last is None or segment[0] - last > SILENT_S:
            stretches.append([])
        stretches[-1].append(segment)
        last = segment[1]
    return stretches


def _steps(stretch):
    """When the gauge first showed each lower percentage: [(second, percent)]. The level it began at is unknown
    to within a percent, so it is no step."""
    low, found = stretch[0][2], []
    for start, _, percent, _ in stretch[1:]:
        if percent < low:
            found.append((start, percent))
            low = percent
    return found


def pace(steps):
    """Percent lost per hour, or None for too few steps or uneven ones."""
    if len(steps) < STEPS:
        return None
    each = [(b[0] - a[0]) / (a[1] - b[1]) for a, b in zip(steps, steps[1:])]
    middle = median(each)
    if min(each) <= 0 or max(each) > STEADY * middle or middle > STEADY * min(each):
        return None
    return 3600 * (steps[0][1] - steps[-1][1]) / (steps[-1][0] - steps[0][0])


def _faster(steps, models):
    """How many times faster each device fell than the middle of the others of its model, over shared levels."""
    levels = {}
    for name, found in steps.items():
        seen = levels[name] = {}
        for (when, percent), above in zip(found, [None, *(p for _, p in found)]):
            for level in range(percent, percent + 1 if above is None else above):
                seen[level] = when
    ratios = {}
    for name, mine in levels.items():
        found = []
        for other, theirs in levels.items():
            shared = mine.keys() & theirs.keys() if other != name and models[name] and models[other] == models[name] else ()
            if shared and max(shared) - min(shared) >= COMMON:
                high, low = max(shared), min(shared)
                if mine[low] > mine[high]:
                    found.append((theirs[low] - theirs[high]) / (mine[low] - mine[high]))
        if len(found) >= OTHERS:
            ratios[name] = round(median(found), 2), len(found)
    return ratios


def _moved(motion, step, spans, off=()):
    """True when the device moved like a worn one during these spans, False also when that was not measured.
    off: times it was not worn, which do not count."""
    if not spans or motion is None or not len(motion):
        return False
    bins = max(1, round(1 / step))
    count = len(motion) // bins
    sums = np.asarray(motion[:count * bins], float).reshape(count, bins, 3).sum(axis=1)
    seconds = np.arange(count)
    inside = np.zeros(count, bool)
    for start, end in spans:
        inside |= (seconds >= start) & (seconds < end)
    for start, end in off:
        inside &= (seconds < start) | (seconds >= end)
    inside &= sums[:, 0] > 0
    if inside.sum() < LASTED_S:
        return False
    return bool((np.sqrt(sums[inside, 2] / sums[inside, 0]) >= MOVING_DPS).mean() >= MOVED)


def _heard_until(motion, step, last):
    """When a device was last heard: its last battery report or the last motion sample, whichever came later."""
    seen = np.flatnonzero(np.asarray(motion)[:, 0] > 0) if motion is not None and len(motion) else []
    return max(last, round(float((seen[-1] + 1) * step), 2)) if len(seen) else last


def _own_reports(runs):
    """The runs without a lone report that is far off the ones beside it. When a controller takes the place of another, the
    first report of the new one can still come under the name of the old one."""
    kept = []
    for i, run in enumerate(runs):
        beside = [runs[k] for k in (i - 1, i + 1) if 0 <= k < len(runs)]
        lone = run[0] == run[1] and any(start != end for start, end, *_ in beside)
        if not (lone and all(abs(run[2] - other[2]) > SLIP and not (run[3] or other[3]) for other in beside)):
            kept.append(run)
    return kept


def summarize(devices, models, motion=None, step=.1, length=None, off=None):
    """The battery block of a report from the runs of each device. motion maps a device to its motion bins, length is
    how many seconds the recording lasted, off maps a device to the times it was not worn."""
    rows, steps = {}, {}
    for name, runs in devices.items():
        if not runs:
            continue
        runs = _own_reports(runs)
        segments = _segments(runs)
        power = _power(segments)
        own = _own(segments, power)
        found = max(map(_steps, own), key=len, default=[])
        speed = pace(found)
        ends_on_own = own and own[-1][-1] == segments[-1]
        lasted = [stretch for stretch in own if stretch[-1][1] - stretch[0][0] >= LASTED_S
                  or ends_on_own and stretch is own[-1]]
        levels, silent = [], []
        for before, (start, _, percent, _) in zip([None, *segments], segments):
            if before and start - before[1] > SILENT_S:
                silent.append([before[1], start])
            if not levels or levels[-1][1] != percent:
                levels.append([start, percent])
        turned, lying = (motion or {}).get(name), (off or {}).get(name, [])
        ended = [[power[-1][1], segments[-1][1]]] if power else []
        rows[name] = dict(
            first_s=segments[0][0], last_s=segments[-1][1], start_pct=runs[0][2], end_pct=runs[-1][2],
            lowest_pct=min((part[2] for stretch in lasted for part in stretch), default=None),
            power=[[round(value, 2) for value in span] for span in power], silent=silent, levels=levels,
            worn_power=_moved(turned, step, _last_charge(power), lying), worn_after=_moved(turned, step, ended, lying),
            off=lying, heard_s=_heard_until(turned, step, segments[-1][1]),
            pace_pct_h=None if speed is None else round(speed, 1), faster=None, others=0)
        steps[name] = found
    for name, (ratio, others) in _faster(steps, models).items():
        rows[name].update(faster=ratio, others=others)
    return dict(duration_s=length, devices=rows)


def measure(cache, section=None):
    """The battery block of a report, or None for an analysis saved before battery reports were read. section: the
    driver report's replay part, which knows when each tracker was worn."""
    try:
        with np.load(cache, allow_pickle=False) as arrays:
            if 'battery' not in arrays:
                return None
            info, runs = json.loads(str(arrays['info'])), json.loads(str(arrays['battery']))
            motion = arrays['motion'] if any(runs.values()) else np.empty((0, 0, 3))
        index = {name: i for i, name in enumerate(info['devices'])}
        runs = {name: rows for name, rows in runs.items() if name in index}
        return summarize(runs, {name: info['metadata'][index[name]].get('model') for name in runs},
                         {name: motion[:, index[name]] for name in runs}, info['bin_s'],
                         round(len(motion) * info['bin_s'], 2),
                         {name: [[start, end] for start, end, _ in wear.spans(section, name)] for name in runs})
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        return None  # an extra: damaged values leave it out and never cost the report itself


# What a page says. Sentences are made here, when a page is shown, from the names the report holds, so a report with
# hidden IDs reads "Tracker 3".
ANCHOR = 'body_roles.html#battery'
NOT_READ = Verdict(UNKNOWN, 'The battery was not read in this report.',
                   'The report was made before Walkthrough read battery reports.', 'Open the recording again to add it.')
NO_REPORTS = Verdict(UNKNOWN, 'No battery reports in this recording.', 'No device in it sent its charge.', 'Nothing to do.')
HOW = ('Trackers and controllers report their charge about every ten seconds, in whole percents. Charging means that '
       'they get power. The report cannot tell a cable from a power pack.')
LEFT = (f'A drain needs about 20 minutes without power. The time left runs to {LOW}% and is a careful estimate, '
        'because the lower half of a battery goes faster than the upper half.')
COLUMNS = ['Device', 'Worn on', 'Charge', 'Power', 'Drain per hour', f'Time left to {LOW}%']
UNSURE = "Can't tell"
SOON = 'under an hour'
ALWAYS = 'Charging'


def _pairs(value):
    """Rows of two finite numbers in time order, or None if anything else is in there."""
    if not isinstance(value, list) or not all(isinstance(pair, list) and len(pair) == 2 and all(map(_number, pair))
                                              for pair in value):
        return None
    return value if all(a[0] <= b[0] for a, b in zip(value, value[1:])) else None


def readings(body):
    """Each device's row of the battery block, checked, or None for a report without the block. A damaged row is
    left out, so it says nothing about its device. gone_s: how long before the end of the recording a device was last
    heard, 0 for one that was still there."""
    body = _dict(body)
    rows, length = (_dict(body.get('battery')).get(field) for field in ('devices', 'duration_s'))
    if not isinstance(rows, dict):
        return None
    found = {}
    for name, row in rows.items():
        row = _dict(row)
        levels, power, silent = (_pairs(row.get(field)) for field in ('levels', 'power', 'silent'))
        off, heard = _pairs(row.get('off')), row.get('heard_s')  # neither is in an older report
        charge = [row.get('start_pct'), row.get('end_pct')]
        if (name not in _dict(body.get('devices')) or not levels or power is None or silent is None
                or not all(_number(value) and 0 <= value <= 100 for value in [*charge, *(p for _, p in levels)])
                or not (_number(row.get('first_s')) and _number(row.get('last_s')) and row['first_s'] <= row['last_s'])):
            continue
        speed, ratio, lowest = row.get('pace_pct_h'), row.get('faster'), row.get('lowest_pct')
        found[name] = dict(
            first_s=row['first_s'], last_s=row['last_s'], heard_s=max(row['last_s'], heard if _number(heard) else 0),
            start_pct=charge[0], end_pct=charge[1], levels=levels,
            power=_joined(power, silent), silent=silent, off=off or [],
            worn_power=row.get('worn_power') is True, worn_after=row.get('worn_after') is True,
            lowest_pct=lowest if _number(lowest) else None, pace_pct_h=speed if _number(speed) and speed > 0 else None,
            faster=ratio if _number(ratio) else None, others=row.get('others') if type(row.get('others')) is int else 0)
    end = max([length if _number(length) else 0, *(row['heard_s'] for row in found.values())])
    for row in found.values():
        row['gone_s'] = end - row['heard_s'] if end - row['heard_s'] > GONE_S else 0
    return found


def _joined(power, silent):
    """Power before and after a silence is one stretch for the reader: the device was off or out of reach."""
    spans = []
    for start, end in power:
        if spans and any(quiet - JOIN_S <= spans[-1][1] and start <= back + JOIN_S for quiet, back in silent):
            spans[-1] = [spans[-1][0], end]
        else:
            spans.append([start, end])
    return spans


def powered_at_end(row):
    return bool(row['power']) and row['last_s'] - row['power'][-1][1] <= SILENT_S


def _powered_s(row):
    return sum(end - start for start, end in row['power'])


def stopped(row):
    """When the power of a tracker stopped for good that was worn before and after it, with at least LASTED_S on its
    own battery then. One that was taken off or lay on a charger was unplugged by hand. So was one that lay there
    when its power stopped."""
    if not (row['worn_power'] and row['worn_after'] and row['power']) or powered_at_end(row):
        return None
    when = row['power'][-1][1]
    if _lay(row, when):
        return None
    return when if row['last_s'] - when - _silent_s(row, when) >= LASTED_S else None


def _lay(row, when):
    """The time off the body that holds this moment, or None. The reports come every ten seconds, so it may have ended
    just before one."""
    return next((span for span in row['off'] if span[0] <= when <= span[1] + REPORT_S), None)


def _left_lying(row):
    """True when it lay there from before it was last heard to the end of the recording: put away, not lost."""
    span = _lay(row, row['heard_s'])
    return span is not None and span[1] > row['heard_s'] + GONE_S


def _silent_s(row, when):
    return sum(back - quiet for quiet, back in row['silent'] if back > when)


def _back(row, when):
    """The end of the silence in which the power stopped, so nobody knows when. None if the reports went on."""
    return next((back for quiet, back in row['silent'] if quiet <= when < back), None)


def level_at(row, when):
    return next((percent for start, percent in reversed(row['levels']) if start <= when), row['start_pct'])


def lasting(value):
    minutes = int(value / 60 + .5)
    hours, minutes = divmod(minutes, 60)
    parts = [f'{number} {unit}' + ('' if number == 1 else 's') for number, unit in ((hours, 'hour'), (minutes, 'minute'))
             if number]
    return ' '.join(parts) or 'less than a minute'


def _hours(percent, speed):
    """At least this long, rounded down to half an hour."""
    half = math.floor(2 * KEPT * percent / speed + 1e-9) / 2
    if half < .5:
        return SOON
    return 'at least half an hour' if half == .5 else f'at least {half:g} hour' + ('' if half == 1 else 's')


def time_left(row):
    """How long the device would run on from its last report, or None if nothing can be said."""
    if powered_at_end(row) or row['pace_pct_h'] is None or row['end_pct'] <= LOW:
        return None
    return _hours(row['end_pct'] - LOW, row['pace_pct_h'])


def ran_low(row):
    """It went down to LOW without power, or would within the hour after its last report."""
    return row['lowest_pct'] is not None and (row['lowest_pct'] <= LOW or time_left(row) == SOON)


def _worn(body, rows):
    """The devices that somebody wore or held. All of them if nothing moved, as on a desk."""
    return {name: row for name, row in rows.items() if not not_worn(body['devices'][name])} or rows


def _trackers(body, worn):
    return {name: row for name, row in worn.items() if not _controller(body['devices'][name])
            and body['devices'][name].get('hardware_class') != 'hmd'}


def _vanished(body, rows):
    """Worn trackers that were last heard long before the others, by time. If all fell silent together, the session was
    over. Trackers that another answer is about are left to it, which says so too. One that was put away is no news."""
    worn = _worn(body, rows)
    latest = max(row['heard_s'] for row in worn.values())
    return sorted((name for name, row in _trackers(body, worn).items()
                   if row['gone_s'] and (len(worn) == 1 or latest - row['heard_s'] > GONE_S) and not _left_lying(row)
                   and not ran_low(row) and stopped(row) is None), key=lambda name: rows[name]['heard_s'])


def _heard(row):
    return recording_time(row['heard_s'])


def _state(row):
    power = 'charging' if powered_at_end(row) else 'not charging'
    return f'then, {power} and not worn.' if _lay(row, row['heard_s']) else f'then and {power}.'


def power_cell(row):
    if not row['power']:  # a charge that rose needs power, seen or not
        rose = any(b[1] - a[1] > SLIP for a, b in zip(row['levels'], row['levels'][1:]))
        return UNSURE if rose else 'Not charging'
    if len(row['power']) > 1:
        return f"Charging {len(row['power'])} times, {lasting(_powered_s(row))} in all"
    (start, end), = row['power']
    begins, ends = start - row['first_s'] <= SILENT_S, powered_at_end(row)
    if begins and ends:
        return ALWAYS
    if ends:
        return f'Charging from {recording_time(start)}'
    return f'Charging until {recording_time(end)}' if begins else f'Charging {recording_time(start)} to {recording_time(end)}'


def _controller(row):
    row = _dict(row)
    return row.get('hardware_class') == 'controller' or 'knuckles' in str(row.get('model') or '').lower()


def named(body, device):
    """The device as a sentence can say it. A body part is only a fact when the player confirmed it
    or the recording itself shows it."""
    row = _dict(_dict(_dict(body).get('devices')).get(device))
    role, confirmed = _role(row)
    if _controller(row) and role in ('left hand', 'right hand'):
        return f"your {role.split()[0]} controller"
    if confirmed:
        return f'your {role} tracker'
    return body_names.possibly(role, device, inside=True) if role else device


def _start(text):
    return text[:1].upper() + text[1:]


def _refill(rows):
    """What to do about batteries that ran low. Some may have charged since."""
    charging = [powered_at_end(row) for row in rows]
    which = 'it' if len(rows) == 1 else 'these'
    if all(charging) and min(row['end_pct'] for row in rows) >= FULL:
        return 'Nothing to do now.'
    if any(charging) and not all(charging):
        return 'Make sure these are full before the next session.'
    return f'Let {which} charge fully before the next session.' if all(charging) else f'Charge {which} before the next session.'


def _since(row):
    """What became of a low battery, for a list. Empty when it was still there and had no power."""
    if powered_at_end(row):
        when = f'when last heard at {_heard(row)}' if row['gone_s'] else 'at the end'
        return f", charging again {when}, at {row['end_pct']}%"
    return f', last heard at {_heard(row)}' if row['gone_s'] else ''


def checks(body):
    """What the batteries say, the most useful answer first. The other answers are worth a line each."""
    rows = readings(body)
    if rows is None:
        return [NOT_READ]
    if not rows:
        return [NO_REPORTS]
    worn = _worn(body, rows)
    trackers = _trackers(body, worn)
    found = []
    ended = {name: when for name, row in trackers.items() if (when := stopped(row)) is not None}
    advice = "If you did not switch the power off yourself, press the pack's button, check its cable and charge the pack."
    if len(ended) == 1:
        (name, when), = ended.items()
        row, back = rows[name], _back(rows[name], when)
        silent = _silent_s(row, back or when)
        found.append(Verdict(
            CHECK, _start(named(body, name)) + (
                f' was no longer charging when it came back at {recording_time(back)}.' if back
                else f' stopped charging at {recording_time(when)}.'),
            (f'It was last seen charging at {recording_time(when)}. ' if back else '')
            + 'It moved while it charged, so it was on a power pack or a cable you wore. After that it ran on its own '
            f"battery for {lasting(row['last_s'] - (back or when) - silent)}, from {level_at(row, back or when)}% to "
            f"{row['end_pct']}%" + (f', and sent nothing for another {lasting(silent)}.' if silent else '.')
            + (f' It was last heard at {_heard(row)}.' if row['gone_s'] else ''),
            advice, device=name))
    elif ended:
        # "by" when it stopped in a silence: it had stopped when the reports went on.
        seen = sorted((back or when, 'by' if back else 'at', name)
                      for name, when in ended.items() for back in [_back(rows[name], when)])
        each = [f"{_start(named(body, name))} {word} {recording_time(when)}, {rows[name]['end_pct']}% "
                + (f'when last heard at {_heard(rows[name])}.' if rows[name]['gone_s'] else 'at the end.')
                for when, word, name in seen]
        found.append(Verdict(
            CHECK, f'{len(ended)} trackers stopped charging while you wore them.',
            'They moved while they charged, so they were on power packs or cables you wore. ' + ' '.join(each), advice))
    low = sorted((row['lowest_pct'], name) for name, row in worn.items() if ran_low(row))
    if len(low) == 1:
        (percent, name), = low
        row = rows[name]
        found.append(Verdict(
            CHECK, f'The battery of {named(body, name)} was down to {percent}%.',
            (f"It was last heard at {_heard(row)}, at {row['end_pct']}%, and was "
             f"{'charging again' if powered_at_end(row) else 'not charging'} then. " if row['gone_s']
             else f"It was charging again at the end, at {row['end_pct']}%. " if powered_at_end(row)
             else 'It was not charging at the end of the recording. ')
            + 'The last part of a battery goes faster than the first.', _refill([row]), device=name))
    elif low:
        found.append(Verdict(
            CHECK, f'{len(low)} batteries ran low.',
            ' '.join(f'{_start(named(body, name))}: {percent}%{_since(rows[name])}.' for percent, name in low)
            + ' The last part of a battery goes faster than the first.', _refill([rows[name] for _, name in low])))
    gone = _vanished(body, rows)
    if len(gone) == 1:
        row = rows[gone[0]]
        found.append(Verdict(
            CHECK, f'{_start(named(body, gone[0]))} was last heard at {_heard(row)}.',
            f"It was at {row['end_pct']}% {_state(row)} No battery report came after that, for "
            f"{lasting(row['gone_s'])}. The recording does not show why.",
            'If you did not switch it off yourself, charge it and check that it turns on.', device=gone[0]))
    elif gone:
        found.append(Verdict(
            CHECK, f'{len(gone)} trackers were last heard long before the end.',
            ' '.join(f"{_start(named(body, name))} at {_heard(rows[name])}, at {rows[name]['end_pct']}%." for name in gone)
            + ' The recording does not show why.',
            'If you did not switch them off yourself, charge them and check that they turn on.'))
    fast = sorted(((row['faster'], name) for name, row in worn.items() if (row['faster'] or 0) >= FASTER), reverse=True)
    for ratio, name in fast[:1]:
        found.append(Verdict(
            CHECK, f'{_start(named(body, name))} drains faster than your others.',
            f"Over the same part of the battery it went {round(100 * (ratio - 1))}% faster than the middle of your "
            f"{rows[name]['others']} other trackers of this model. The recording does not show why.",
            'Look at it again in your next long recording. Until then, charge this one first.', device=name))
    return found or [_fine(body, rows, trackers or worn, bool(trackers), worn)]


def _fine(body, rows, pool, trackers, worn):
    """pool: what the headline counts, the trackers when there are any. worn: every device of the player."""
    noun = 'tracker' if trackers else 'controller' if all(_controller(body['devices'][name]) for name in pool) else 'device'
    total = len(pool)
    without = [name for name, row in pool.items() if _powered_s(row) < LASTED_S and not powered_at_end(row)]
    here = {name: row for name, row in pool.items() if not row['gone_s']}
    there = {name: row for name, row in worn.items() if not row['gone_s']} or worn  # the lowest can be a controller too
    resting = sorted((row['end_pct'], name) for name, row in there.items() if not powered_at_end(row))
    if not without:
        partly = any(power_cell(row) != ALWAYS for row in pool.values())
        headline = ((f'All {total} {noun}s were charging' if total > 1 else f'Your {noun} was charging')
                    + (' for part of the time.' if partly else '.'))
    elif len(without) == total:
        headline = f'No {noun} ran low. None was charging.' if total > 1 else f'Your {noun} did not run low.'
    else:
        headline = f'No {noun} ran low. {len(without)} of {total} ' + ('was' if len(without) == 1 else 'were') + ' not charging.'
    away = sorted((row['heard_s'], name) for name, row in pool.items() if row['gone_s'])
    if not here:
        after = lasting(min(row['gone_s'] for row in pool.values()))
        lines = [f'The recording ran on for {after} after the last battery report.']
    elif len(away) > 1:
        lines = [f'{len(away)} {noun}s were last heard long before the end. The table shows when.']
    else:
        lines = [f"{_start(named(body, name))} was last heard at {_heard(rows[name])}, at {rows[name]['end_pct']}%."
                 for _, name in away]
    end = not any(row['gone_s'] for row in there.values())
    when = 'at the end' if end else 'when last heard'
    if resting:
        percent, name = resting[0]
        lines.append(f'The lowest {when} was {named(body, name)} at {percent}%.')
        if end and (left := time_left(rows[name])):
            lines.append(f'At this pace it lasts {left} more, down to {LOW}%.')
    else:
        lines.append(f"The lowest {when} was at {min(row['end_pct'] for row in there.values())}%.")
    speeds = [row['pace_pct_h'] for row in pool.values() if row['pace_pct_h'] is not None]
    if speeds:
        lines.append(f'A full {noun} lasts {_hours(100 - LOW, median(speeds))}, down to {LOW}%.')
    if without and any(row['worn_power'] for row in pool.values()):
        attempt = "If one that was not charging wears a power pack, press the pack's button and check its cable."
    elif without:
        attempt = f"Nothing to do now. Charge {'them' if len(without) > 1 else 'it'} before the next session."
    else:
        attempt = 'Nothing to do.'
    return Verdict(GOOD, headline, ' '.join(lines), attempt)


def cells(body):
    """The table, the emptiest battery first and devices with power last."""
    rows, labels = readings(body) or {}, placements(body)[0]
    order = sorted(rows, key=lambda name: (powered_at_end(rows[name]), rows[name]['end_pct'], name))
    out = []
    for name in order:
        row = rows[name]
        speed = row['pace_pct_h']
        drain = f'{speed:.0f}%' if speed is not None else '-' if row['power'] and _powered_s(row) >= .9 * (
            row['last_s'] - row['first_s']) else UNSURE
        left = (f'Last heard {_heard(row)}' if row['gone_s'] else 'Charging' if powered_at_end(row)
                else 'Low' if row['end_pct'] <= LOW
                else _start(time_left(row)) if speed is not None else UNSURE)
        place = 'Did not move' if not_worn(body['devices'][name]) else labels[name]
        out.append([name, place, f"{row['start_pct']}% to {row['end_pct']}%", power_cell(row), drain, left])
    return out


POWER, OWN, SILENT = 'power', 'own battery', 'no reports'
# A device for the picture. device: the name is an ID, so its end tells it apart. look: one of the checks is about it.
Strip = namedtuple('Strip', 'name device start_pct end_pct spans look')


def strips(body):
    """One bar per device over the recording, as [(from, to, kind)]: the ones to look at, then the order of the table."""
    rows = readings(body) or {}
    look = {result.device for result in checks(body)} | {
        name for name, row in _worn(body, rows).items() if ran_low(row) or stopped(row) is not None} | {
        *(_vanished(body, rows) if rows else ())}
    out = []
    for name, *_ in cells(body):
        row = rows[name]
        role, confirmed = _role(body['devices'][name])
        if _controller(body['devices'][name]) and role:
            title = role.replace('hand', 'controller').capitalize()
        else:
            title = role.capitalize() if confirmed else body_names.possibly(role) if role else name
        last = row['heard_s'] + row['gone_s']
        silent = [*row['silent'], (row['last_s'], last)] if last - row['last_s'] > GONE_S else row['silent']
        power = row['power']
        if power and power[-1][1] >= row['last_s']:  # it still had power at its last report, some seconds before the end
            power = [*power[:-1], [power[-1][0], last]]
        marks = sorted({row['first_s'], last, *(value for pair in (*power, *silent)
                                                for value in pair if row['first_s'] <= value <= last)})
        spans = []
        for start, end in zip(marks, marks[1:]):
            middle = (start + end) / 2
            kind = (SILENT if any(a <= middle <= b for a, b in silent)
                    else POWER if any(a <= middle <= b for a, b in power) else OWN)
            if spans and spans[-1][2] == kind:
                spans[-1] = (spans[-1][0], end, kind)
            else:
                spans.append((start, end, kind))
        out.append(Strip(title, title == name, row['start_pct'], row['end_pct'],
                         spans or [(row['first_s'], row['last_s'], POWER if row['power'] else OWN)], name in look))
    return sorted(out, key=lambda strip: not strip.look)


def section(body):
    """The saved report's part on batteries. Left out when no device reported any."""
    rows = cells(body) if readings(body) else []
    if not rows:
        return ''
    found = checks(body)
    return (f'<section id="battery"><h2>Battery</h2><p><strong>{escape(found[0].headline)}</strong></p>'
            f'<p>{escape(found[0].meaning)}</p><p class="sub"><b>What to try</b> &middot; {escape(found[0].attempt)}</p>'
            + ''.join(f'<p>{escape(item.headline)}</p>' for item in found[1:]) + table(COLUMNS, rows)
            + f'<p class="sub">{escape(HOW)} {escape(LEFT)}</p></section>')
