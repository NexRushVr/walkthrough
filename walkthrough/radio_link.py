"""Tell missing radio data from blocked light. Does a device slip out of tracking right after motion samples go missing?

A tracker sends its light and motion samples over the same radio link. When something blocks the light, motion
samples keep arriving. When the link drops, both stop. So the share of motion samples missing just before a device
starts coasting or loses tracking, set against the rest of the recording, separates the two.
"""
import math
import re

import numpy as np

from .gaps import LINK_DOORMAN, LINK_STOCK, LINK_WIRED, motion_measured
from .replay import open_text

WINDOW_S = .5            # looked at before each time a device leaves tracking
MIN_ACTIVE_S = 30        # one receiver reporting interval of usable motion data
CHECK_MISSING_PCT = 2.   # next whole percent above the largest calm recording peak (1.47%, 14 clips)
DROPOUT_S = .9           # no motion sample at all for this long: the radio was gone, or the device was off
SWITCHED_OFF_S = 8.      # in 51 real recordings one tracker alone was silent for up to 5.6 s, or for 9.4 s and more
MIN_DROPOUTS = 2         # one can be anything
MIN_LONG_DROPOUTS = 3    # nobody switches a tracker off and on that often
CHECK_STRETCH_PCT = 20.  # in the worst half minute; the highest real recording had 14.2%
CHECK_EXCHANGE_PCT = 12  # next whole percent above the highest device mean in seven calm 90 s samples (11.57%)
MIN_EVENTS = 5           # times a device left tracking; fewer cannot show a pattern
MIN_MISSING_PCT = 5.     # overall missing motion samples; below this the link is not a lead
EVENT_GAP_PCT = 20.      # missing in one event's window for the event to count as following a gap
MIN_EVENT_SHARE = 2 / 3  # of the events must follow a gap
MIN_DIFFERENCE_PP = 15.  # before minus rest, in percentage points
LOSS_MIN_EXPECTED = 50   # motion samples expected inside a loss before its count is judged
LOSS_LOW_SHARE = .5      # fewer arrived than this share of the expected ones: radio data was missing
LOG_BUCKET_S = 600       # the live log is compared in ten-minute steps
LOG_MIN_S = 60           # of usable windows before a device gets a rate at all
LOG_STEP_DROP = .8       # worst ten minutes at or under this share of the best: the rate changed a lot
LOG_SESSION_DROP = .85   # this session at or under this share of the previous one: the same

LOG_SOURCE = 'Live log, whole session'
LOG_ADVICE = ('The live log covers the whole session, not only the recording. Think about what was different at '
              'those times: where you were, where the receivers were and what else was switched on.')

SOURCE = 'Wireless, whole recording'
SOURCE_WORN = 'Wireless, while it was worn'
ADVICE = ('Check the radio link first. If this device uses a dongle, move the dongle closer and into clear view '
          'on a USB extension cable, away from the PC, USB 3 devices and Wi-Fi routers. '
          "If it uses the headset's own radio, switch off Bluetooth and Wi-Fi devices you do not need. "
          'Then record the same move again and compare the missing motion samples.')
POINTS_TO = ('This points to the wireless link between the device and its receiver. '
             'Your body in between and a long distance both weaken that link.')
GROUP_SOURCE = 'Wireless, by receiver'
GROUP_ADVICE = ('Look at what differs between these receivers: where they sit, what they are plugged into and what '
                'is near them. Change one thing, then record the same move again.')

CONNECTED = re.compile(r'\b(LHR-[0-9A-F]{8}): connected to receiver (\S+)\s*$', re.I)
# The bug report's own list: "  <receiver> <kind>: <device, or nothing connected>, ...". A Doorman slot is not listed here.
SUMMARY = re.compile(r'^\s+(\S+) \w+: (LHR-[0-9A-F]{8}),', re.I)
# openhouse radio_mode.hpp: the serial of a headset's built-in receiver ends in "-<side><?><kind>".
BUILT_IN = re.compile(r'-[LR][0-9A-Z][0-9A-Z]$')
HEADSET_PID = 0x2102
HEADSET, STOCK, DOORMAN = 'headset radio', 'stock receiver', 'Doorman Dongle'
KIND_TEXT = {HEADSET: "the headset's own radios", STOCK: 'stock receivers', DOORMAN: 'a Doorman Dongle'}
LIVE_LOG, REPORT_LIST = 'live driver log', "bug report's receiver list"


def _number(value):
    return type(value) in (int, float) and math.isfinite(value) and abs(value) < 1e15


def _pct(part, whole):
    return round(100 * part / whole, 2) if whole else None


def nominal_hz(meta):
    """Motion samples a second the device sends, from its own median sample step."""
    period = (meta.get('gap_check') or {}).get('period_ticks')
    return 48e6 / period if _number(period) and period > 0 else None


def _wireless(meta):
    return any(link != 'wired' for link, *_ in meta.get('endpoints') or ()) and motion_measured(meta)


def departures(states, device):
    """When the device first tracked, and each later time it left tracking for coasting or lost."""
    first, state, times = None, None, []
    for t, name, kind in states:
        if name != device or not _number(t):
            continue
        if kind == 'tracking':
            first = t if first is None else first
        elif kind in ('coasting', 'lost') and state == 'tracking':
            times.append(t)
        state = kind
    return first, times


def silence(got, gone, meta, step):
    """Missing samples in the bins where they went missing: (moved, with uncounted silences filled in).

    A gap is counted in the bin where the next sample arrived, so the bins of a total silence are empty: nothing
    received, nothing missing. The first result moves those samples back and keeps their number. A silence may also
    never be counted, for example after more than a second on a Doorman Dongle. The second result gives such bins
    what the device sends. It is for judging a short window only: a device that is switched off is silent too."""
    rate, moved = nominal_hz(meta), gone.copy()
    full = int(round(rate * step)) if rate else 0
    if full < 1:
        return moved, moved
    empty = (got == 0) & (gone == 0)
    for end in np.flatnonzero((gone[1:] > 0) & empty[:-1]) + 1:
        i = end - 1
        while i >= 0 and empty[i] and moved[end] > 0:
            part = min(full, moved[end])
            moved[i] += part
            moved[end] -= part
            i -= 1
    return moved, np.where(empty & (moved == 0), full, moved)


def _worn(count, step, off):
    """Which bins of the recording lie in time that counts. off: [(start, end)] in recording seconds."""
    middle, keep = (np.arange(count) + .5) * step, np.ones(count, bool)
    for start, end in off:
        keep &= (middle < start) | (middle >= end)
    return keep


def _silences(received, i, live, worn, step):
    """[[start, seconds]] of each time this device sent nothing at all while worn, and later did again. A device that
    never does was perhaps switched off for the night: listed only when that leaves out half a minute or more.

    A device can come back for a moment and go again, so parts less than a second apart are one. When all other
    devices stopped too, it was the PC or the receivers and not the radio of this one: those are the second list."""
    second = round(1 / step)
    edges = np.flatnonzero(np.diff(np.r_[False, received[:, i] == 0, False])).reshape(-1, 2)
    found = []
    for first, last in edges[(edges[:, 1] - edges[:, 0]) * 2 >= second].tolist():
        if first < live or last >= len(received) and (last - first) * step < MIN_ACTIVE_S:
            continue
        begun = found[-1][0] if found else 0
        if found and first - found[-1][1] < second and (
                (last - begun) * step < SWITCHED_OFF_S or (found[-1][1] - begun) * step >= SWITCHED_OFF_S):
            found[-1][1] = last
        else:
            found.append([first, last])
    others = np.delete(received, i, axis=1).any(axis=1)
    alone, together = [], []
    for first, last in found:
        if (last - first) * step >= DROPOUT_S - step / 2 and worn[max(0, first - second):last + second].all():
            everything = others[max(0, first - 10 * second):first].any() and 2 * others[first:last].sum() < last - first
            (together if everything else alone).append([round(first * step, 1), round((last - first) * step, 1)])
    return alone, together


def _active(got, gone, rate, step, worn, live, states, device, start):
    """Count real gaps only, away from power changes. A silence can be a device switched off.
    The share missing in all of that time, and [start, share] of its worst half minute."""
    width = round(1 / step)
    if not rate or width < 1 or len(got) < width * MIN_ACTIVE_S:
        return {}
    keep = worn.copy()
    keep[:live] = False
    away = None
    for t, name, kind in states:
        if name != device or not _number(t):
            continue
        i = max(0, int((t - start) / step))
        if kind == 'disconnected' and away is None:
            away = i
        if kind == 'tracking' and away is not None:
            keep[away:i+1] = False
            away = None
    if away is not None:
        keep[away:] = False

    def seconds(a):
        return a[:len(a) // width * width].reshape(-1, width)

    received = seconds(got).sum(axis=1)
    missing = seconds(gone).sum(axis=1)
    # Gaps are booked on arrival. Omit the second on either side of a silence or a restart too.
    ok = seconds(keep).all(axis=1) & (received > 0) & (seconds(gone).max(axis=1) < rate)
    stable = np.convolve(ok.astype(int), [1, 1, 1], 'same') == 3
    lost = int(missing[stable].sum())
    total = lost + int(received[stable].sum())
    if stable.sum() < MIN_ACTIVE_S or total < MIN_ACTIVE_S * rate / 2:
        return {}
    window = np.ones(MIN_ACTIVE_S)
    gaps, sent = (np.convolve(a[stable], window, 'valid') for a in (missing, missing + received))
    worst = int((gaps / sent).argmax())
    return dict(active_missing_pct=100 * lost / total,
                worst_stretch=[int(np.flatnonzero(stable)[worst]), round(float(100 * gaps[worst] / sent[worst]), 2)])


def active_share(value):
    """Keep a Good just below the limit from rounding up to it on either page."""
    from .loss_map import display_percentage, percentage

    if percentage(value) is not None and value < CHECK_MISSING_PCT <= round(value, 2):
        return f'<{CHECK_MISSING_PCT:g}%'
    return display_percentage(value)


def measure(info, received, missing, states, off=None):
    """One row per wireless device that tracked: missing motion samples before it left tracking and otherwise.
    off: device -> [(start, end)] in recording seconds, when it was not worn. Nothing from then counts, and the row
    says so (worn_only)."""
    start, step = info.get('capture_start'), info.get('bin_s')
    if not _number(start) or not _number(step) or step <= 0:
        return []
    width = int(round(WINDOW_S / step))
    rows = []
    for i, (device, meta) in enumerate(zip(info.get('devices') or (), info.get('metadata') or ())):
        if not _wireless(meta):
            continue
        first, times = departures(states, device)
        if first is None:
            continue
        got, gone = (np.asarray(a)[:, i].astype(np.int64) for a in (received, missing))
        live = max(0, int((first - start) / step) + 1)
        before = np.zeros(len(got), bool)
        after_gap = 0
        spans = (off or {}).get(device) or ()
        worn = _worn(len(got), step, spans)
        active = _active(got, gone, nominal_hz(meta), step, worn, live, states, device, start)
        silences, pauses = _silences(received, i, live, worn, step)
        gone, silent = silence(got, gone, meta, step)
        times = [t for t in times if int((t - start) / step) < len(got)  # nothing was recorded around later ones
                 and not any(a <= t - start <= b for a, b in spans)]
        for t in times:
            end = int((t - start) / step)
            window = np.arange(max(live, end - width), max(live, end + 1))
            window = window[worn[window]]
            before[window] = True
            expected = int(got[window].sum() + silent[window].sum())
            after_gap += expected > 0 and 100 * int(silent[window].sum()) >= EVENT_GAP_PCT * expected
        rest = ~before & worn
        rest[:live] = False
        lost, expected = int(silent[before].sum()), int(got[before].sum() + silent[before].sum())
        rest_lost, rest_expected = int(gone[rest].sum()), int(got[rest].sum() + gone[rest].sum())
        rows.append(dict(device=device, events=len(times), events_after_gap=int(after_gap),
                         before_pct=_pct(lost, expected), rest_pct=_pct(rest_lost, rest_expected),
                         missing_pct=_pct(lost + rest_lost, expected + rest_expected),
                         **active,
                         silences=silences, **(dict(pauses=pauses) if pauses else {}),
                         **(dict(worn_only=True) if spans else {})))
    return rows


def silences(row, kind='silences'):
    """(short, long): [(start, seconds)] without any motion sample. A long one can be a device that was switched off.
    kind: 'pauses' for the times when every device stopped."""
    found = row.get(kind) if isinstance(row, dict) else None
    found = [tuple(x) for x in found if isinstance(x, (list, tuple)) and len(x) == 2 and all(map(_number, x)) and x[1] > 0] \
        if isinstance(found, list) else []
    return [x for x in found if x[1] < SWITCHED_OFF_S], [x for x in found if x[1] >= SWITCHED_OFF_S]


def dropouts(row, kind='silences'):
    """The silences that are the radio and not somebody switching the device off."""
    short, long = silences(row, kind)
    return short + long if len(long) >= MIN_LONG_DROPOUTS else short


def older(section):
    """Whether these rows were saved before Walkthrough looked for silences."""
    return any('silences' not in row for row in rows(section).values())


def follows(row):
    """The cautious rule. True when this device's slips out of tracking follow missing radio data."""
    if not isinstance(row, dict):
        return False
    events, after_gap = row.get('events'), row.get('events_after_gap')
    shares = [row.get(key) for key in ('before_pct', 'rest_pct', 'missing_pct')]
    if type(events) is not int or type(after_gap) is not int or not all(_number(v) and 0 <= v <= 100 for v in shares):
        return False
    before, rest, overall = shares
    return (events >= MIN_EVENTS and 0 <= after_gap <= events and after_gap >= MIN_EVENT_SHARE * events
            and overall >= MIN_MISSING_PCT and before - rest >= MIN_DIFFERENCE_PP)


def rows(section):
    """The saved rows by device. Older reports have none."""
    found = section.get('radio_link') if isinstance(section, dict) else None
    return {row['device']: row for row in found if isinstance(row, dict) and isinstance(row.get('device'), str)} \
        if isinstance(found, list) else {}


def listed(section):
    """Rows for devices that left tracking at least once, in the order of the driver log's table."""
    return [row for row in rows(section).values() if type(row.get('events')) is int and row['events'] > 0]


def fired(section):
    return [device for device, row in rows(section).items() if follows(row)]


def while_worn(row):
    """Whether the numbers of this row leave out time when the device was not worn."""
    return isinstance(row, dict) and row.get('worn_only') is True


def names(devices):
    devices = list(devices)
    return ' and '.join(filter(None, (', '.join(devices[:-1]), devices[-1]))) if devices else ''


def shares(row):
    """'46% ... 8%' as shown to the user. Whole percentages are enough for two shares this far apart."""
    return f"{row['before_pct']:.0f}%", f"{row['rest_pct']:.0f}%"


def pattern(row, subject='it'):
    before, rest = shares(row)
    return (f"In the half second before {subject} started coasting or lost tracking ({row['events']} times), "
            f"{before} of its motion samples were missing. In the rest of the "
            f"{'time it was worn' if while_worn(row) else 'recording'}, {rest} were missing.")


def measured(row, subject=None):
    """What was counted for a device below the rule, or nothing. It may show the pattern weakly, so no claim."""
    events, after_gap = (row.get('events'), row.get('events_after_gap')) if isinstance(row, dict) else (0, 0)
    if type(events) is not int or type(after_gap) is not int or not 0 <= after_gap <= events or not events:
        return ''
    subject, then = subject or row['device'], ' while it was worn' if while_worn(row) else ''
    if events == 1:
        return f"{subject} left tracking once{then}, {'' if after_gap else 'not '}right after missing radio data."
    return (f"{subject} left tracking {events} times{then}, "
            f"{f'{after_gap} of them' if after_gap else 'never'} right after missing radio data.")


def loss_motion(info, received, missing, origin, losses, off=None):
    """Motion samples around each replay loss: the share missing just before it and how many arrived during it.
    off: as for measure(). A device that lay there may have been switched off."""
    start, step = info.get('capture_start'), info.get('bin_s')
    if not _number(start) or not _number(origin) or not _number(step) or step <= 0:
        return
    offset = origin - start
    width = int(round(WINDOW_S / step))
    kinds = dict(zip(info.get('devices') or (), info.get('metadata') or ()))
    for loss in losses:
        meta = kinds.get(loss['device'])
        if meta is None or not _wireless(meta) or not _number(loss.get('start_s')):
            continue
        i = info['devices'].index(loss['device'])
        worn = _worn(len(received), step, (off or {}).get(loss['device']) or ())
        end = int((offset + loss['start_s']) / step)
        window = np.arange(max(0, end - width), min(len(received), max(0, end + 1)))
        window = window[worn[window]]
        got, gone = (np.asarray(a)[:, i].astype(np.int64) for a in (received, missing))
        gone, got = int(silence(got, gone, meta, step)[1][window].sum()), int(got[window].sum())
        loss['motion_before_pct'] = _pct(gone, gone + got)
        rate = nominal_hz(meta)
        if rate is None or not _number(loss.get('end_s')):
            continue
        # Complete bins only, as for the recorded sweeps of the same loss.
        first = max(0, math.ceil((offset + loss['start_s']) / step))
        last = min(len(received), math.floor((offset + loss['end_s']) / step))
        if first < last and (count := int(worn[first:last].sum())):
            loss['motion_received'] = int(received[first:last, i][worn[first:last]].sum())
            loss['motion_expected'] = int(round(rate * count * step))


def starved(loss):
    """Too few motion samples arrived during this loss for blocked light to explain it."""
    got, expected = loss.get('motion_received'), loss.get('motion_expected')
    return (type(got) is int and type(expected) is int and got >= 0 and expected >= LOSS_MIN_EXPECTED
            and got < LOSS_LOW_SHARE * expected)


def gap_before(loss):
    share = loss.get('motion_before_pct')
    return _number(share) and EVENT_GAP_PCT <= share <= 100


def heard(loss):
    """The counts show a working radio just before and during this loss. False when too little was counted."""
    share, got, expected = (loss.get(key) for key in ('motion_before_pct', 'motion_received', 'motion_expected'))
    return (_number(share) and 0 <= share < EVENT_GAP_PCT and type(got) is int and type(expected) is int
            and expected >= LOSS_MIN_EXPECTED and got >= LOSS_LOW_SHARE * expected)


def loss_note(loss, when=''):
    """What the motion samples around one loss say, or nothing when they look normal or were not measured.
    when: the time of the loss, for a text about more than one."""
    if starved(loss):
        only = f'At {when}, only' if when else 'Only'
        part = 'the part of it when it was worn' if _number(loss.get('worn_s')) else 'this interval'
        return (f" {only} {loss['motion_received']:,} of about {loss['motion_expected']:,} motion samples arrived "
                f'in {part}. Radio data was missing too, or the device was switched off. '
                'Blocked light alone does not explain it.')
    if gap_before(loss):
        return f" {loss['motion_before_pct']:.0f}% of motion samples were missing in the half second before it."
    return ''


def stock_receivers(live_log=None, summary=None):
    """device -> (receiver, source) for stock receivers. The newest connection in the live log wins. The bug
    report's own list fills in the rest: it can show a busy receiver as empty, so the log comes first."""
    found = {}
    if summary:
        with open_text(summary) as stream:
            listed_here = False
            for line in stream:
                if not line.strip():
                    listed_here = False
                elif line.strip() == 'receivers:':
                    listed_here = True
                elif listed_here and (match := SUMMARY.match(line)):
                    found[match[2].upper()] = match[1], REPORT_LIST
    if live_log:
        with open_text(live_log) as stream:
            for line in stream:
                if 'connected to receiver' in line and (match := CONNECTED.search(line)):
                    found[match[1].upper()] = match[2], LIVE_LOG
    return found


def log_motion(path, previous=False):
    """device -> motion samples a second over a whole driver log, with its lowest and highest ten minutes.

    The driver prints how many motion samples each device delivered, every 10 to 60 seconds. A window with a
    connect, a disconnect or a radio restart in it is left out, and so is a device's first: the device was not
    sending for all of it."""
    from .driver_log import DEVICE, LIGHT, log_rows

    windows, changes = {}, {}
    for t, _, line in log_rows(path, previous):
        if t is None or not (device := DEVICE.search(line)):
            continue
        if 'light diagnostics' in line:
            if (match := LIGHT.search(line)) and match[5]:
                windows.setdefault(device[0].upper(), []).append((t, float(match[1]), int(match[5])))
        elif 'connected' in line or 'radio epoch changed' in line:
            changes.setdefault(device[0].upper(), []).append(t)
    result = {}
    for device, rows_ in windows.items():
        marks = changes.get(device, ())
        kept = [(t, span, count) for t, span, count in rows_[1:]
                if span > 0 and not any(t - span - 1 <= mark <= t for mark in marks)]
        seconds = sum(span for _, span, _ in kept)
        if seconds < LOG_MIN_S:
            continue
        buckets = {}
        for t, span, count in kept:
            total = buckets.setdefault(int((t - span / 2) // LOG_BUCKET_S), [0., 0])
            total[0] += span
            total[1] += count
        rates = {start: count / span for start, (span, count) in buckets.items() if span >= LOG_BUCKET_S / 2}
        row = dict(seconds=round(seconds), rate=round(sum(count for _, _, count in kept) / seconds, 1))
        if rates:
            low, high = min(rates, key=rates.get), max(rates, key=rates.get)
            row.update(low_rate=round(rates[low], 1), low_start_s=low * LOG_BUCKET_S,
                       high_rate=round(rates[high], 1), high_start_s=high * LOG_BUCKET_S)
        result[device] = row
    return result


def add_log_motion(data, info, live_log=None, previous_log=None):
    """Give each wireless device its motion-sample rate over the whole live log, next to what it sends."""
    logs = {key: log_motion(path, key == 'previous')
            for key, path in (('current', live_log), ('previous', previous_log)) if path}
    sends = dict(zip(info.get('devices') or (), map(nominal_hz, info.get('metadata') or ())))
    for device, row in data['devices'].items():
        rate = sends.get(device)
        row['motion_rate_hz'] = round(rate, 1) if rate else None
        row['log_motion'] = {key: found.get(device) for key, found in logs.items()} or None


def _log_row(row, key):
    found = row.get('log_motion') if isinstance(row, dict) else None
    found = found.get(key) if isinstance(found, dict) else None
    return found if isinstance(found, dict) and _number(found.get('rate')) and found['rate'] >= 0 else None


def _steps(found):
    """(lowest, highest) ten-minute rates when the log is long enough to compare them."""
    low, high = found.get('low_rate'), found.get('high_rate')
    times = found.get('low_start_s'), found.get('high_start_s')
    return (low, high) if all(_number(v) and v >= 0 for v in (low, high, *times)) and high > 0 else None


def log_table(data):
    """The live-log rows of Wireless details, or nothing for a report without a live log."""
    from .report import recording_time, table

    lines = []
    for device, row in data['devices'].items():
        now, before = _log_row(row, 'current'), _log_row(row, 'previous')
        if not now and not before:
            continue
        sends = row.get('motion_rate_hz') if _number(row.get('motion_rate_hz')) and row['motion_rate_hz'] > 0 else None
        steps = _steps(now) if now else None
        lines.append((device, row.get('receiver') or '-', f'{sends:.0f}' if sends else '-',
                      f"{now['rate']:.0f}" if now else '-',
                      f"{100 * now['rate'] / sends:.0f}" if now and sends else '-',
                      f"{steps[0]:.0f} from +{recording_time(now['low_start_s'])}" if steps else '-',
                      f"{steps[1]:.0f} from +{recording_time(now['high_start_s'])}" if steps else '-',
                      f"{before['rate']:.0f}" if before else '-'))
    if not lines:
        return ''
    return ('<details><summary>Details · Motion samples over the whole live log</summary>'
            '<p>The driver counts the motion samples each device delivered during the whole session. '
            'The recording covers only part of it. All numbers are samples per second. '
            'Ten-minute steps start at the first logged minute.</p>'
            + table(['Device', 'Receiver', 'The device sends', 'This session', 'Share that arrived (%)',
                     'Lowest ten minutes', 'Highest ten minutes', 'Previous session'], lines) + '</details>')


def log_note(radio):
    """(device, sentence) for the device whose motion data thinned out most within the live log or since the
    previous session, or nothing. One sentence is enough: the table has the rest."""
    from .report import recording_time

    devices = radio.get('devices') if isinstance(radio, dict) else None
    worst = None
    for device, row in (devices.items() if isinstance(devices, dict) else ()):
        now, before = _log_row(row, 'current'), _log_row(row, 'previous')
        if not now:
            continue
        steps = _steps(now)
        within = steps[0] / steps[1] if steps else 1.
        since = now['rate'] / before['rate'] if before and before['rate'] > 0 else 1.
        if within > LOG_STEP_DROP and since > LOG_SESSION_DROP:
            continue
        if within <= LOG_STEP_DROP:
            text = (f"{device} delivered {steps[1]:.0f} motion samples a second in its best ten minutes of the live "
                    f"log (from +{recording_time(now['high_start_s'])}) and {steps[0]:.0f} in its worst "
                    f"(from +{recording_time(now['low_start_s'])}).")
        else:
            text = (f"{device} delivered {before['rate']:.0f} motion samples a second in the previous session and "
                    f"{now['rate']:.0f} in this one.")
        if worst is None or min(within, since) < worst[0]:
            worst = min(within, since), device, text
    return worst[1:] if worst else None


def receiver_kind(endpoints, receiver):
    """The type of radio a device talked through. Kept apart from the receiver's name, which a shared report
    replaces. A stock receiver without a known name stays unknown: its name tells a headset's radio from a dongle."""
    rows_ = [tuple(row) for row in endpoints or () if tuple(row)[0] != LINK_WIRED]
    links = {row[0] for row in rows_}
    if links == {LINK_DOORMAN}:
        return DOORMAN
    if links != {LINK_STOCK} or not receiver or ' / ' in receiver:
        return None
    return HEADSET if BUILT_IN.search(receiver) and all(row[1] == HEADSET_PID for row in rows_) else STOCK


def group_note(radio, section):
    """One line when the receiver type separates the affected devices from the fine ones, else nothing.

    Affected: the link test fired. Fine: measured, under the missing-sample floor and not fired. Anything in
    between, or a device whose receiver type is unknown, stops the claim."""
    devices = radio.get('devices') if isinstance(radio, dict) else None
    hit = set(fired(section))
    if not isinstance(devices, dict) or not hit or hit - set(devices):
        return None
    affected, fine = {}, {}
    for name, row in devices.items():
        kind = row.get('receiver_kind') if isinstance(row, dict) else None
        if kind not in KIND_TEXT:
            return None
        share = row.get('missing_pct')
        if name in hit:
            affected.setdefault(kind, []).append(name)
        elif row.get('motion_measured', True) and _number(share) and 0 <= share < MIN_MISSING_PCT:
            fine.setdefault(kind, []).append(name)
        else:
            return None
    if not fine or set(affected) & set(fine):
        return None
    bad = [name for group in affected.values() for name in group]
    good = [name for group in fine.values() for name in group]
    if set(affected) == {STOCK} and set(fine) == {HEADSET}:
        return (f'Every device on a separate dongle is affected ({names(bad)}). '
                f"Every device on the headset's own radios is fine ({names(good)}).")
    if len(affected) == 1:
        return (f'Every affected device uses {KIND_TEXT[next(iter(affected))]} ({names(bad)}). '
                f'Every device on {names(KIND_TEXT[kind] for kind in fine)} is fine ({names(good)}).')
    if set(fine) == {HEADSET}:
        return (f"Every device on the headset's own radios is fine ({names(good)}). "
                f'Every other wireless device is affected ({names(bad)}).')
    return None
