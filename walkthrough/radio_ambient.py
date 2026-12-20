"""All-channel radio scans. Compare each receiver only with its own readings."""

from bisect import bisect_right
from collections import defaultdict
from datetime import datetime, time, timedelta
from statistics import fmean, median

from . import radio_history as history, replay


TITLE = 'Ambient noise, all channels'
CHECK_TITLE = 'Check the scan readings'
RISE_DB = 6
MIN_SCANS = 3
GUIDE = (
    'Keep the scanning receiver still. Use a known 2.4 GHz source nearby, such as a phone hotspot on a fixed '
    'channel. Choose the MHz centres inside its band before the test. Start an all-channel scan with your '
    'scan tool. Walkthrough reads the saved file.',
    'Use the computer clock. Note the date and six local times in order. Start with the source off, turn it on '
    'with traffic, turn it off, repeat on and off, then note the end. Keep each phase long enough for several scans.',
    'Open Advanced > Radio history and import the scan JSONL. Select the receiver and enter the times and frequencies '
    'under Check the scan readings. Run the check in the private app. Use six HH:MM:SS times separated by spaces.',
    f'Each phase needs at least {MIN_SCANS} scans. Each selected channel must rise by at least {RISE_DB} dB '
    'in both on phases compared with both adjacent off phases, using medians. A pass checks response only. '
    'It does not calibrate absolute power. The last complete check is saved privately per receiver.',
)


class CheckError(replay.InputError):
    """Fixed instructions that can also be shown in the app."""


def protocol(date, times, channels):
    """Parse six local clock readings, including a possible midnight rollover."""
    try:
        frequencies = sorted({int(item) for item in channels.replace(',', ' ').split()})
        if not frequencies or not set(frequencies).issubset(history.FREQUENCIES):
            raise ValueError
    except ValueError:
        raise CheckError('Enter expected scan centres in MHz, separated by spaces.') from None
    try:
        edges = []
        for item in times.replace(',', ' ').split():
            when = datetime.strptime(f'{date.strip()} {item}', '%Y-%m-%d %H:%M:%S')
            if edges and when < edges[-1]:
                when += timedelta(days=1)
            if edges and (when <= edges[-1] or when - edges[0] >= timedelta(days=1)):
                raise ValueError
            edges.append(when)
        if len(edges) != 6:
            raise ValueError
    except (OverflowError, ValueError):
        raise CheckError('Use YYYY-MM-DD and six increasing HH:MM:SS times covering less than a day.') from None
    return edges, frequencies


def check_response(events, serial, edges, frequencies):
    """Use half-open phases and the less favourable of the two neighbouring off medians."""
    phases = [[] for _ in range(5)]
    seen = set()
    for event in events:
        if event['dongle'] != serial or event['type'] != 'scan' or event['time'] in seen:
            continue
        for i, (start, end) in enumerate(zip(edges, edges[1:])):
            if start <= event['time'] < end:
                phases[i].append(event['rssi_dbm'])
                seen.add(event['time'])
                break
    counts = ', '.join(str(len(phase)) for phase in phases)
    if any(len(phase) < MIN_SCANS for phase in phases):
        raise CheckError(f'Insufficient coverage. Scans in each phase were {counts}. '
                         f'Each needs at least {MIN_SCANS}. The previous result is unchanged.')
    passed, details = True, []
    for freq in frequencies:
        levels = [median(scan[str(freq)] for scan in phase) for phase in phases]
        rises = [levels[i] - max(levels[i - 1], levels[i + 1]) for i in (1, 3)]
        passed &= min(rises) >= RISE_DB
        details.append(f'{freq} MHz ({rises[0]:+.2f}, {rises[1]:+.2f} dB)')
    status = 'validated' if passed else 'unvalidated'
    return passed, f'{status}. Changes in the two on phases were ' + ', '.join(details) + '.'


def run_check(serial, date, times, channels, *, cancel=None):
    edges, frequencies = protocol(date, times, channels)
    serial = history.receiver_key(serial)
    path = history.history_path()
    if not history._plain_folders(path.parent, create=False):
        raise CheckError('Import the scan into radio history first.')
    with history._history_lock(path.parent, cancel):
        events = history.load_history(path, cancel=cancel)
        passed, answer = check_response(events, serial, edges, frequencies)
        validated = history.validated_receivers(path)
        if (serial in validated) != passed:
            if passed:
                validated.add(serial)
            else:
                validated.discard(serial)
            rows, removed = history._bounded(events)
            replay.check_cancel(cancel)
            if not rows or removed:
                raise CheckError('Update radio history before saving this check.')
            history._replace_history(path, events, rows, validated=validated)
        return answer


EXPLANATION = ('Each square compares the median scan reading in that column with the median for this receiver '
               'on that channel across the chart. Compare changes within one receiver only.')
GAPS = 'Blank means no scan. Missed replies never count as quiet.'
# Diverging shades around the receiver's own median. Shared by HTML and the cached desktop image.
COLORS = ('#418ad4', '#66b3df', '#87c5ce', '#94abae', '#d7c784', '#f1ad53', '#f57c49', '#e84e47')
LEGEND = ((0, '-6 dB or less'), (3, 'Usual'), (5, '+3 dB'), (6, '+6 dB'), (7, '+12 dB or more'))


def shade(value):
    if value < 0:
        return 3 - bisect_right((1, 3, 6), -value)
    return 3 + bisect_right((1, 3, RISE_DB, 12), value)


def reading(chart, row, col):
    value = chart['delta_db'][row][col]
    count = chart['measured'][col]
    misses = chart['misses'][col]
    text = 'no scan' if value is None else f'{value:+.1f} dB from usual, {count} scan{"s" if count != 1 else ""}'
    return text + (f', {misses} missed' if misses else '')


def _intervals(events, minutes, anonymous, morning, evening):
    """One time axis across receivers, including leading and trailing gaps."""
    if anonymous:
        numbers = history.relative_days(events, morning)
        last = max(numbers.values())
        first = max(1, last - history.MAX_COLUMNS // 2 + 1)
        columns = [f'Day {n} {part}' for n in range(first, last + 1) for part in ('day', 'evening')]

        def column(when):
            day = numbers[history.period_day(when, morning)]
            return 2 * (day - first) + int(history.in_evening(when, morning, evening))

        return columns, column, dict(periods=True, trimmed=first > 1)

    step = timedelta(minutes=minutes or 60)
    last = max(row['time'] for row in events)
    cutoff = history.bucket_start(last, step.total_seconds()) - step * (history.MAX_COLUMNS - 1)
    start = min(row['time'] for row in events)
    trimmed = start < cutoff
    if trimmed:
        minutes = minutes or 60
        start = cutoff
    starts, size = history.channel_bins([dict(time=start), dict(time=last)], minutes)
    step = timedelta(minutes=size)
    columns = [when.isoformat(' ', timespec='minutes') for when in starts]
    return columns, lambda when: (when - starts[0]) // step, dict(bin_minutes=size, trimmed=trimmed)


def strongest_rise(chart):
    """Prefer sustained changes supported by several scans. Never bridge a blank column."""
    runs = defaultdict(list)
    peak = None
    counts = chart['measured']
    supported = any(count >= MIN_SCANS for count in counts)
    for freq, values in zip(chart['frequencies'], chart['delta_db']):
        start = None
        for i, value in enumerate([*values, None]):
            if value is not None and supported and counts[i] < MIN_SCANS:
                value = None
            if value is not None and (peak is None or value > peak[0]):
                peak = value, freq, i
            if value is not None and value >= RISE_DB:
                if start is None:
                    start = i
            elif start is not None:
                runs[start, i].append(freq)
                start = None
    if not runs:
        return supported, peak, None
    start, end = max(runs, key=lambda pair: (pair[1] - pair[0], len(runs[pair])))
    freqs = runs[start, end]
    low = high = freqs[0]
    for freq in freqs[1:]:
        if freq != high + 5:
            break
        high = freq
    return supported, peak, (start, end, low, high)


def _highlight(chart):
    columns, counts = chart['columns'], chart['measured']
    supported, peak, rise = strongest_rise(chart)
    if peak is None:
        return 'No scan readings for this receiver in the displayed period.'
    note = ''
    if not supported:
        note = ' Coverage is sparse. Check again with more scans.'
    elif any(0 < count < MIN_SCANS for count in counts):
        note = (f' Columns with fewer than {MIN_SCANS} scans still contribute to the baseline. '
                'Only highlight selection excludes them.')
    if rise is None:
        value, freq, col = peak
        if value <= 0:
            return 'No rise above the channel baseline stood out.' + note
        return (f'The largest rise was {value:+.1f} dB at {freq} MHz ({columns[col]}). '
                f'No rise reached +{RISE_DB} dB.' + note)
    start, end, low, high = rise
    band = f'Channel {low} MHz was' if low == high else f'Channels {low}-{high} MHz were'
    if chart.get('periods'):
        span = columns[start] if start == end - 1 else f'{columns[start]} through {columns[end - 1]}'
    else:
        stop = datetime.fromisoformat(columns[end - 1]) + timedelta(minutes=chart['bin_minutes'])
        until = stop.isoformat(' ', timespec='minutes')
        span = f"{columns[start]} to {until[11:] if until[:10] == columns[start][:10] else until}"
    return f'{band} at least {RISE_DB} dB noisier than usual in the readings for {span}.' + note


def _overlap(scans, baseline, reports):
    """Match driver windows (end - 30 s, end] before coarser display or anonymous aggregation."""
    times = [row['time'] for row in scans]
    losses, sync = ([], []), ([], [])
    for report in replay.interruptible(reports):
        end = report['time']
        rows = scans[bisect_right(times, end - timedelta(seconds=30)):bisect_right(times, end)]
        if not rows:
            continue

        def elevated(freq):
            return median(row['rssi_dbm'][freq] for row in rows) - baseline[freq] >= RISE_DB

        if report['type'] == 'channels':
            for freq, value in report['loss'].items():
                if value is not None:
                    losses[elevated(freq)].append(value)
        else:
            sync[any(elevated(freq) for freq in baseline)].append(report['losses'])
    if not any(losses) and not any(sync):
        return 'No overlapping loss or sync readings for this receiver.'
    parts = []
    for groups, label, unit, fmt in (
            (losses, 'Failed exchanges', 'channel', '{:.1f}%'),
            (sync, 'Sync losses', 'receiver', '{:.2f}')):
        if any(groups):
            values = []
            for group, level in zip(reversed(groups), ('elevated', 'other')):
                if group:
                    avg = fmt.format(fmean(group))
                    windows = 'window' if len(group) == 1 else 'windows'
                    values.append(f'{avg} in {len(group)} {level} {unit} {windows}')
            parts.append(f'{label} averaged ' + ' and '.join(values) + '.')
    return (' '.join(parts) + f' Elevated means at least +{RISE_DB} dB on the same channel, or any channel for sync, '
            'in the matching 30 seconds. Overlap cannot establish cause.')


def maps(events, names, *, anonymous=False, minutes=None, morning=time(6), evening=time(20), validated=()):
    events = history.canonical_events(events)
    sweeps = [e for e in events if e['type'] in ('scan', 'miss')]
    if not sweeps:
        return []
    columns, column, options = _intervals(events if anonymous else sweeps, minutes, anonymous, morning, evening)
    width = len(columns)
    receivers, reports = defaultdict(list), defaultdict(list)
    for event in sweeps:
        receivers[event['dongle']].append(event)
    for event in events:
        if event['type'] in ('channels', 'sync'):
            reports[event['dongle']].append(event)
    charts = []
    for serial, events_for_receiver in sorted(receivers.items()):
        bins, misses = [[] for _ in columns], [0] * width
        scans = []
        for event in replay.interruptible(sorted(events_for_receiver, key=lambda e: e['time'])):
            i = column(event['time'])
            if 0 <= i < width:
                if event['type'] == 'miss':
                    misses[i] += 1
                else:
                    bins[i].append(event['rssi_dbm'])
                    scans.append(event)
        baseline, deltas = {}, []
        for freq in replay.interruptible(map(str, history.FREQUENCIES), 1):
            if scans:
                baseline[freq] = median(row['rssi_dbm'][freq] for row in scans)
            deltas.append([median(sample[freq] for sample in group) - baseline[freq] if group else None
                           for group in bins])
        chart = dict(dongle=names[serial], columns=columns, frequencies=history.FREQUENCIES, delta_db=deltas,
                     measured=list(map(len, bins)), misses=misses, **options,
                     status='validated' if serial in validated else 'unvalidated')
        chart['summary'] = _highlight(chart)
        chart['overlap'] = _overlap(scans, baseline, reports[serial])
        charts.append(chart)
    return charts
