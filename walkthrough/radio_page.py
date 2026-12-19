"""Self-contained radio history page with a matching data file.

Private pages show receiver serials, dates and local times. Anonymous pages show receiver aliases and numbered
days split into day and evening only: no serial, calendar date or clock time.
"""

from collections import defaultdict
from datetime import time as clock_time, timedelta
from html import escape
import json
from pathlib import Path
import re
from statistics import fmean

from . import anonymize, catalog, radio_ambient, radio_history, replay, saved
from .report import STYLE


MAX_LOSS = 20
GREEN_HUE = 120
SATURATION = 70
LIGHTNESS = 72
FAINT_OPACITY = 28
FAINT_BELOW = 10
TIMELINE_DAYS = 3
BIN_CHOICES = (1, 5, 10, 30, 60)
BIAS = ('openhouse switches channels off when they get bad, so a channel that is often switched off '
        'can look better here than it really is.')
FAINT_NOTE = f'Faint means fewer than {FAINT_BELOW} readings.'
EMPTY_NOTE = 'Empty squares mean no reading.'
LIMIT_NOTE = f'Showing the newest {radio_history.VIEW_DAYS} days.'
NO_ROWS = 'No Doorman channel rows in these logs'
NO_ROWS_HELP = ('Channel rows need Doorman receivers, an openhouse version that logs failed radio exchanges per channel, and trackers '
                'that were switched on. Older and stock openhouse logs have none.')
SETTINGS_UNREADABLE = 'The openhouse channel settings could not be read, so there is no suggestion.'
DATE = re.compile(r'\d{4}-\d\d-\d\d|\d\d:\d\d')


def loss_hue(value):
    return round(GREEN_HUE * (1 - min(1, value / MAX_LOSS)))


def trim_note(start):
    return (f'Showing the newest part only, from {start}. '
            'Earlier readings are still in the hour-of-day view.')


def period_labels(morning, evening, anonymous):
    if anonymous:
        return 'Day', 'Evening'
    return f'Day ({morning:%H:%M}-{evening:%H:%M} local)', f'Evening ({evening:%H:%M}-{morning:%H:%M} local)'


HEAT_STYLE = """
.heat{table-layout:fixed;font:12px/1.3 system-ui,sans-serif}
.heat th,.heat td{padding:0;height:20px;text-align:center;border:1px solid var(--card)}
.heat th:first-child{position:sticky;left:0;width:48px;background:var(--card)}
.heat td{print-color-adjust:exact;color:#15221e;font-variant-numeric:tabular-nums}
.missing{background:#84958d1a}
.key.missing{border:1px solid var(--line)}
.off{background:repeating-linear-gradient(135deg,#84958d66 0 2px,#84958d1a 2px 5px)}
.measured{background:hsl(var(--hue) %(tone)s)}
.heat td.faint{background:hsl(var(--hue) %(tone)s / %(opacity)d%%);color:var(--ink)}
.low{background:hsl(%(low)d %(tone)s)}.mid{background:hsl(%(mid)d %(tone)s)}.high{background:hsl(0 %(tone)s)}
.heat th.range{text-align:left}
.legend{font-size:.9rem;margin:8px 0 12px;color:var(--muted)}
.legend .key:first-child{margin-left:0}
""" % dict(tone=f'{SATURATION}% {LIGHTNESS}%', opacity=FAINT_OPACITY, low=GREEN_HUE, mid=GREEN_HUE // 2)

LEGEND = f"""<p class="legend"><span class="key low"></span> Green means 0% failed radio exchanges.
<span class="key mid"></span> Yellow means about {MAX_LOSS // 2}%. <span class="key high"></span> Red means {MAX_LOSS}% or more.
<span class="key missing"></span> {EMPTY_NOTE}
<span class="key off"></span> Stripes mean channel switched off. {{faint}}Hover for details.</p>"""


def aliases(events, known=None) -> dict[str, str]:
    """Keep existing labels and assign new ones in serial order, only returning receivers in this view."""
    ids = {e['dongle']: radio_history.receiver_key(e['dongle']) for e in events}
    known = known or {}
    serials = set(ids.values())
    labels = {serial: known[serial] for serial in sorted(serials) if serial in known}
    for index, serial in enumerate(sorted(serials - known.keys()), len(known) + 1):
        labels[serial] = f'Receiver {anonymize._letters(index)}'
    labels.update({key: labels[serial] for key, serial in ids.items() if key != serial})
    return labels


def names_for(events, anonymous, known_aliases=None):
    if anonymous:
        return aliases(events, known_aliases)
    return {serial: serial for serial in sorted({radio_history.receiver_key(e['dongle']) for e in events})}


def _cells(rows, column_of, width):
    """Mean loss, numeric readings and off readings per channel and column."""
    totals, measured, off = defaultdict(float), defaultdict(int), defaultdict(int)
    for event in replay.interruptible(rows):
        index = column_of(event['time'])
        if index is None or not 0 <= index < width:
            continue
        for frequency, value in event['loss'].items():
            key = int(frequency), index
            if value is None:
                off[key] += 1
            else:
                totals[key] += value
                measured[key] += 1
    loss = [[totals[freq, i] / measured[freq, i] if measured[freq, i] else None for i in range(width)]
            for freq in radio_history.FREQUENCIES]
    counts = [[measured[freq, i] for i in range(width)] for freq in radio_history.FREQUENCIES]
    offs = [[off[freq, i] for i in range(width)] for freq in radio_history.FREQUENCIES]
    return loss, counts, offs


def _map(name, columns, rows, column_of, **extra):
    loss, measured, off = _cells(rows, column_of, len(columns))
    return dict(dongle=name, frequencies=radio_history.FREQUENCIES, columns=columns, loss=loss, measured=measured,
                off=off, **extra)


def clock_maps(events, names, *, anonymous=False, morning=clock_time(6), evening=clock_time(20)):
    """Hour of day (private) or day and evening (anonymous), averaged over every day with readings."""
    maps = []
    for serial, rows in sorted(radio_history._channel_groups(events).items()):
        if anonymous:
            days = len({radio_history.period_day(row['time'], morning) for row in rows})
            maps.append(_map(names[serial], ['Day', 'Evening'], rows,
                             lambda when: int(radio_history.in_evening(when, morning, evening)), days=days))
        else:
            days = len({row['time'].date() for row in rows})
            maps.append(_map(names[serial], [f'{hour:02}:00' for hour in range(24)], rows,
                             lambda when: when.hour, days=days))
    return maps


def timeline_events(events, days=TIMELINE_DAYS):
    if not events or days is None:
        return events
    cutoff = max(event['time'] for event in events).date() - timedelta(days=days - 1)
    return [event for event in events if event['time'].date() >= cutoff]


def timeline_maps(events, names, bin_minutes=None, *, visible=None):
    """Trim per receiver and optionally collect the exact rows used in the chart."""
    data, trimmed = [], set()
    # Automatic grids can grow to hourly bins. Keep that resolution after
    # trimming even if only a few recent readings survive a long gap.
    minutes = bin_minutes if bin_minutes is not None else 60
    span = timedelta(minutes=minutes * (radio_history.MAX_COLUMNS - 1))
    for serial, rows in sorted(radio_history._channel_groups(events).items()):
        size = bin_minutes
        last = max(row['time'] for row in rows)
        end = radio_history.bucket_start(last, minutes * 60)
        if end - min(row['time'] for row in rows) > span:
            cutoff = end - span
            rows = [row for row in rows if row['time'] >= cutoff]
            size = minutes
            trimmed.add(names[serial])
        if visible is not None:
            visible.extend(rows)
        starts, size = radio_history.channel_bins(rows, size)
        start, step = starts[0], timedelta(minutes=size)
        data.append(_map(names[serial], [when.isoformat(' ', timespec='minutes') for when in starts], rows,
                         lambda when: (when - start) // step, bin_minutes=size))
    return data, trimmed


def period_timeline_maps(events, names, *, days=7, morning=clock_time(6), evening=clock_time(20), visible=None):
    """Anonymous timeline: a day and an evening column for each of the newest numbered days."""
    numbers = radio_history.relative_days(events, morning) if events else {}
    if not numbers:
        return []
    last = max(numbers.values())
    first = max(1, last - days + 1)
    columns = [label for n in range(first, last + 1) for label in (f'Day {n} day', f'Day {n} evening')]

    def column(when):
        n = numbers[radio_history.period_day(when, morning)]
        return None if n < first else 2 * (n - first) + int(radio_history.in_evening(when, morning, evening))

    maps = []
    for serial, rows in sorted(radio_history._channel_groups(events).items()):
        rows = [row for row in rows if column(row['time']) is not None]
        if visible is not None:
            visible.extend(rows)
        maps.append(_map(names[serial], columns, rows, column, periods=True))
    return maps


def days_label(count):
    return f"{count} day" if count == 1 else f"{count} days"


def _size_label(data):
    if 'days' in data:
        return days_label(data['days'])
    if 'bin_minutes' in data:
        return f"{data['bin_minutes']} min per column"
    return 'day and evening per column'


def scan_guide(anonymous):
    steps = ''.join(f'<li>{escape(step)}</li>' for step in radio_ambient.GUIDE)
    command = ('' if anonymous else
               '<p>Or use the local command after importing the scan. Replace each field with your notes.</p>'
               '<code>python -m walkthrough radio check --dongle SERIAL --date YYYY-MM-DD '
               '--times START ON OFF ON OFF END --channels MHZ [MHZ ...]</code>'
               '<p>Use HH:MM:SS for each time. Generate the report again to see the saved result.</p>')
    return (f'<details><summary>{radio_ambient.CHECK_TITLE}</summary><ol>{steps}</ol>{command}</details>')


def _scan_legend(data):
    keys = ' '.join(f'<span class="key" style="background:{radio_ambient.COLORS[i]}"></span> {label}'
                    for i, label in radio_ambient.LEGEND)
    trim = ' Showing the newest columns only.' if data['trimmed'] else ''
    return (f'<p><strong>{data["status"]}</strong> &middot; {sum(data["measured"]):,} scans, '
            f'{sum(data["misses"]):,} missed replies.{trim}</p>'
            f'<p>{escape(data["summary"])}</p><p>{escape(data["overlap"])}</p>'
            f'<p class="legend">{keys} &middot; {radio_ambient.GAPS} Hover for details.</p>')


def heatmap(data, *, trimmed=False):
    clock = 'days' in data
    columns = data['columns']
    width = len(columns)
    dated = 'bin_minutes' in data
    # Keep dates legible as columns narrow, including the last group of bins.
    ticks = min(width, 9) if dated else width
    min_width = 48 + max(ticks * (40 if not dated else 40), width * 7, 640 if width > ticks else 0)
    ambient = 'delta_db' in data
    legend = _scan_legend(data) if ambient else LEGEND.format(faint=FAINT_NOTE + ' ' if clock else '')
    cells = [f"<section><h3>{escape(data['dongle'])} &middot; {_size_label(data)}</h3>", legend,
             f'<div class="scroll"><table class="heat" style="min-width:{min_width}px">',
             '<thead><tr><th scope="col">MHz</th>']
    for tick in range(ticks):
        index = tick * width // ticks
        when = escape(columns[index])
        if dated:
            span = (tick + 1) * width // ticks - index
            cells.append(f'<th class="range" colspan="{span}" title="{when}">{when[5:10]}<br>{when[11:]}</th>')
        elif len(columns[index]) == 5:
            cells.append(f'<th scope="col" title="{when}">{when[:2]}</th>')
        else:
            cells.append(f'<th scope="col" title="{when}">{when}</th>')
    cells.append('</tr></thead><tbody>')
    for row, freq in enumerate(data['frequencies']):
        cells.append(f'<tr><th scope="row">{freq}</th>')
        for i, when in enumerate(columns):
            if ambient:
                value = data['delta_db'][row][i]
                style = 'class="missing"'
                text = ''
                if value is not None:
                    color = radio_ambient.COLORS[radio_ambient.shade(value)]
                    style = f'style="background:{color}"'
                    if not dated or width <= ticks:
                        text = f'{value:+.1f}'
                reading = radio_ambient.reading(data, row, i)
                cells.append(f'<td {style} title="{escape(when)} &middot; {freq} MHz &middot; {reading}">{text}</td>')
                continue
            value = data['loss'][row][i]
            count = data['measured'][row][i]
            off = data['off'][row][i]
            text = ''
            if value is not None:
                hue = loss_hue(value)
                classes = 'measured faint' if clock and count < FAINT_BELOW else 'measured'
                style = f'class="{classes}" style="--hue:{hue}"'
                unit = 'reading' if count == 1 else 'readings'
                reading = f'{value:.1f}% failed radio exchanges, {count} {unit}, {off} off'
                if not dated or width <= ticks:
                    text = f'{value:g}%' if value.is_integer() else f'{value:.1f}%'
            elif off:
                style = 'class="off"'
                reading = f"off in {off} logged window{'s' if off != 1 else ''}"
            else:
                style = 'class="missing"'
                reading = 'no data'
            cells.append(f'<td {style} title="{escape(when)} &middot; {freq} MHz &middot; {reading}">{text}</td>')
        cells.append('</tr>')
    cells.append('</tbody></table></div>')
    if trimmed:
        cells.append(f'<p>{escape(trim_note(columns[0]))}</p>')
    cells.append('</section>')
    return ''.join(cells)


def summary_rows(events, names):
    slots, sync, repeaters = defaultdict(list), defaultdict(list), defaultdict(list)
    for event in events:
        dongle = event['dongle']
        if event['type'] == 'link':
            for slot, stats in event['slots'].items():
                slots[dongle, int(slot)].append(stats)
        elif event['type'] == 'sync':
            sync[dongle].append(event)
        elif event['type'] == 'repeaters':
            repeaters[dongle].append(event)
    links = []
    for (dongle, slot), rows in sorted(slots.items()):
        shares = [row['repeater_share_pct'] for row in rows if 'repeater_share_pct' in row]
        loss = [row['loss'] for row in rows]
        rssi = [fmean(row['rssi_dbm'][side] for row in rows) for side in range(2)]
        links.append((names[dongle], slot, len(rows), f'{fmean(loss):.2f}%', f'{max(loss):.1f}%',
                      f'{rssi[0]:.1f} / {rssi[1]:.1f}', f'{fmean(shares):.1f}% ({len(shares)})' if shares else '-'))
    sync_rows = []
    for dongle in sorted(sync.keys() | repeaters.keys()):
        masks = sorted({row['mask'] for row in repeaters[dongle]})
        sync_rows.append((names[dongle], len(sync[dongle]), sum(row['losses'] for row in sync[dongle]),
                          sum(row['restarts'] for row in sync[dongle]), len(repeaters[dongle]),
                          ' / '.join(f'0x{mask:X}' for mask in masks) or '-'))
    return links, sync_rows


def interpretations(events, names, morning=clock_time(6), evening=clock_time(20)):
    """Compare measured channel percentages with equal weight, like the heatmap."""
    result = {}
    for serial, rows in radio_history._channel_groups(events).items():
        totals, counts, windows, dates = [0., 0.], [0, 0], [0, 0], [set(), set()]
        off = 0
        for row in replay.interruptible(rows):
            period = int(radio_history.in_evening(row['time'], morning, evening))
            windows[period] += 1
            dates[period].add(radio_history.period_day(row['time'], morning))
            for value in row['loss'].values():
                if value is None:
                    off += 1
                else:
                    totals[period] += value
                    counts[period] += 1
        means = [round(total / count, 2) if count else None for total, count in zip(totals, counts)]
        if None in means:
            lead = 'There are too few readings to compare day and evening.'
        elif means[0] == means[1]:
            lead = 'Day and evening had the same average to two decimal places.'
        else:
            higher = 'Daytime' if means[0] > means[1] else 'Evening'
            lead = f'{higher} readings had a higher share of failed radio exchanges.'
        lines = [lead]
        for title, mean, count, reports, days in zip(('Day', 'Evening'), means, counts, windows, dates):
            value = 'No readings' if mean is None else f'{mean:.2f}% failed'
            lines.append(f"{title}   {value}   /   {count:,} frequency measurement{'s' if count != 1 else ''} "
                         f"in {reports:,} reporting window{'s' if reports != 1 else ''} across {days_label(len(days))}")
        lines.append(f'{off:,} switched-off readings excluded. Compare the same hours on several days.')
        result[names[serial]] = lines
    return result


def coverage_rows(events, names, morning=clock_time(6), evening=clock_time(20)):
    """Day/evening coverage and sync health per receiver, from radio_history.summary."""
    rows = []
    for serial, row in radio_history.summary(events, morning=morning, evening=evening)['receivers'].items():
        rate = row['sync_losses_per_hour']
        rows.append((names[serial], row['day_readings'], row['days'], row['evening_readings'], row['evenings'],
                     row['sync_windows'], row['sync_losses'], '-' if rate is None else f'{rate:.2f}',
                     row['cycle_restarts']))
    return rows


def suggestion(events, policy_path=None, *, morning=clock_time(6), evening=clock_time(20), exclude=(), dongles=None):
    """(split, reason) as radio suggest gives it: the split, or None and the fixed-text reason there is none."""
    if not any(event['type'] == 'channels' for event in events):
        return None, None
    try:
        policy = radio_history.read_policy(policy_path or radio_history.default_settings())  # missing file: {}
        return radio_history.suggest_split(events, policy, morning=morning, evening=evening, exclude=exclude,
                                           dongles=dongles or radio_history.recent_dongles(events)), None
    except replay.InputError as error:
        return None, str(error)
    except OSError:
        return None, SETTINGS_UNREADABLE


def _count(number):
    return {1: 'one', 2: 'two', 3: 'three', 4: 'four', 5: 'five'}.get(number, str(number))


def estimate_note(split):
    """How the estimates were scored: the best FLOOR channels of a home, or all of them with manual channels
    locked, as radio_history.suggest_split scored them."""
    if split.get('locked'):
        used = f'all {_count(radio_history.HOME_SIZE)} channels of each home (manual channels locked)'
    else:
        used = f'the best {_count(radio_history.FLOOR)} channels of each home'
    return f'Estimates use past readings and {used}. A suggestion has not been tested.'


def split_names(split, names):
    """Display names for every receiver in a split. A receiver the readings did not name, for example one only in
    the settings file, gets a placeholder: never its serial, which anonymous names must not show."""
    shown = {}
    for period in ('day', 'evening'):
        for serial in radio_history.period_rows(split, period):
            if serial not in shown:
                shown[serial] = names.get(serial) or f'Unlisted receiver {sum(1 for s in shown if s not in names) + 1}'
    return shown


def worse_notes(split, period, names):
    """Receivers whose own estimate rises with the suggested channels, in words, then the measured total over the
    receivers with both estimates. Nothing beyond those numbers is claimed: exclusions can force a move that
    raises the total too."""
    if split['reasons'][period] is not None:
        return []
    shown = split_names(split, names)
    notes, before, after = [], 0., 0.
    for serial, row in radio_history.period_rows(split, period).items():
        now, then = row.get('current_pct'), row.get('proposed_pct')
        if now is None or then is None:
            continue
        before, after = before + now, after + then
        if round(then, 2) > round(now, 2):
            notes.append(f'{shown[serial]} gets worse: its estimated loss goes from {now:.2f}% to {then:.2f}%.')
    if notes:
        notes.append(f'The estimated total over these receivers goes from {before:.2f}% to {after:.2f}%.')
    return notes


def split_details(split, names):
    """Per period: the reason there is no suggestion, or none, and per receiver its channels and estimates with how
    many of the home's channels were measured. Receiver names as given; no serial unless names holds them."""
    details = {}
    shown = split_names(split, names)
    for period in ('day', 'evening'):
        reason = split['reasons'][period]
        rows = {}
        for serial, row in radio_history.period_rows(split, period).items():
            item = dict(current=row['current'],
                        current_estimate=radio_history.estimate_text(row['current_pct'], row['current_measured']),
                        current_measured=min(row['current_measured'], radio_history.HOME_SIZE),
                        observed_pct=row['observed_pct'], windows=row['windows'])
            if reason is None:
                item.update(proposed=row['proposed'],
                            proposed_estimate=radio_history.estimate_text(row['proposed_pct'],
                                                                          row['proposed_measured']),
                            proposed_measured=min(row['proposed_measured'], radio_history.HOME_SIZE))
            rows[shown[serial]] = item
        details[period] = dict(reason=reason, receivers=rows, notes=worse_notes(split, period, names))
    details['estimate_note'] = estimate_note(split)
    return details


def split_section(details, error, morning, evening, *, anonymous=False):
    body = ['<section><h2>Suggested channels</h2>']
    if error:
        body.append(f'<p>{escape(error)}</p></section>')
        return ''.join(body)
    body.append(f"<p>{escape(details.get('estimate_note') or estimate_note({}))}</p>")
    for period, label in zip(('day', 'evening'), period_labels(morning, evening, anonymous)):
        part = details[period]
        body.append(f'<h3>{label}</h3>')
        if part['reason']:
            body.append(f"<p>{escape(part['reason'])}</p>")
        headings = ['Receiver', 'Current MHz', 'Estimated failed radio exchanges', 'Observed failed radio exchanges (windows)']
        if not part['reason']:
            headings += ['Suggested MHz', 'Estimated failed radio exchanges']
        rows = []
        for name, row in part['receivers'].items():
            observed = '-' if row['observed_pct'] is None else f"{row['observed_pct']:.2f}%"
            cells = [name, ', '.join(map(str, row['current'])) or '-', row['current_estimate'],
                     f"{observed} ({row['windows']})"]
            if not part['reason']:
                cells += [', '.join(map(str, row['proposed'])), row['proposed_estimate']]
            rows.append(cells)
        body.append(table(headings, rows))
        body.extend(f'<p>{escape(note)}</p>' for note in part.get('notes', ()))
    body.append('</section>')
    return ''.join(body)


def table(headings, rows):
    if not rows:
        return '<p>No readings in this period.</p>'
    return ('<div class="scroll"><table><thead><tr>'
            + ''.join(f'<th scope="col">{escape(heading)}</th>' for heading in headings)
            + '</tr></thead><tbody>' + ''.join(
                '<tr>' + ''.join(f'<td>{escape(str(cell))}</td>' for cell in row) + '</tr>'
                for row in rows) + '</tbody></table></div>')


def span_text(events, anonymous):
    if not events:
        return ''
    dates = {event['time'].date() for event in events}
    if anonymous:
        return f'{days_label(len(dates))} with readings'
    first = min(event['time'] for event in events)
    last = max(event['time'] for event in events)
    return f'{first:%Y-%m-%d %H:%M:%S} to {last:%Y-%m-%d %H:%M:%S} local time, {days_label(len(dates))} with readings'


def check_anonymous(text, serials):
    """Refuse anonymous output that still holds a serial, a calendar date or a clock time."""
    from . import anonymize

    lowered = text.lower()
    if (anonymize.SERIAL.search(text) or DATE.search(text)
            or any(serial.lower() in lowered for serial in serials if len(serial) >= 3)):
        raise RuntimeError('An identifier or date remains in the anonymous radio page. Nothing was written.')


def _report(events, bin_minutes, anonymous, timeline_days, limited, notes, morning, evening, split=None,
            split_error=None, days=None, known_aliases=None):
    events = radio_history.canonical_events(events)
    names = names_for(events, anonymous, known_aliases)
    span = span_text(events, anonymous)
    clocks = clock_maps(events, names, anonymous=anonymous, morning=morning, evening=evening)
    if anonymous:
        timelines, trimmed = period_timeline_maps(events, names, morning=morning, evening=evening), set()
        timeline = events
    else:
        timeline = timeline_events(events, timeline_days)
        timelines, trimmed = timeline_maps(timeline, names, bin_minutes)
    checked = radio_history.validated_receivers() if any(e['type'] == 'scan' for e in events) else ()
    ambient = radio_ambient.maps(events, names, anonymous=anonymous, minutes=bin_minutes,
                                 morning=morning, evening=evening, validated=checked)
    links, sync = summary_rows(events, names)
    coverage = coverage_rows(events, names, morning, evening)
    details = split_details(split, names) if split is not None else None
    data = dict(span=span, anonymized=anonymous, clock=clocks, timeline=timelines, links=links, sync=sync,
                coverage=coverage, notes=list(notes), split=details, split_error=split_error, ambient=ambient)
    body = [f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Radio history</title><style>{STYLE}{HEAT_STYLE}</style></head>
<body><main><h1>Radio history</h1><p class="sub">{escape(span)}</p>"""]
    if clocks:
        body.append('<p>The percentages show failed radio exchanges on each channel. Radio interference is one '
                    'possible explanation. These logs cannot identify the cause.</p>')
    body.extend(f'<p>{escape(note)}</p>' for note in notes)
    if days is not None:
        body.append(f'<p>Showing the newest {days_label(days)}.</p>')
    elif limited:
        body.append(f'<p>{LIMIT_NOTE}</p>')
    if clocks:
        body.append('<h2>Comparison across all days in this report</h2>')
        for name, lines in interpretations(events, names, morning, evening).items():
            body.append(f'<section><h2>{escape(name)}</h2><p>' + '<br>'.join(map(escape, lines)) + '</p></section>')
        if anonymous:
            body.append('<h2>Day and evening</h2><p>Each column averages all days. Each reading counts equally. '
                        f'Switched-off channels and gaps are skipped. {BIAS}</p>')
        else:
            body.append('<h2>Hour of day</h2><p>Each column averages the same hour across dates. '
                        'Each reading counts equally. Switched-off channels and gaps are skipped. '
                        f'{BIAS}</p>')
        body.extend(map(heatmap, clocks))
        body.append('<h2>Timeline</h2>')
        if anonymous:
            body.append('<p>Days are numbered from the first day with readings. Each day has a day and an evening '
                        'column; readings before the morning count to the evening before.</p>')
        elif len(timeline) < len(events):
            body.append(f'<p>Showing the newest {days_label(timeline_days)}.</p>')
        if not timelines:
            body.append('<p>No channel readings in this period.</p>')
        body.extend(heatmap(grid, trimmed=grid['dongle'] in trimmed) for grid in timelines)
    elif not ambient:
        body.append(f'<p>{NO_ROWS}.</p><p>{NO_ROWS_HELP}</p>')
    if ambient:
        body.append(f'<h2>{radio_ambient.TITLE}</h2><p>{radio_ambient.EXPLANATION}</p>')
    body.append(scan_guide(anonymous))
    body.extend(map(heatmap, ambient))
    if details is not None or split_error:
        body.append('<details><summary>Advanced · Suggested radio channels</summary>'
                    + split_section(details, split_error, morning, evening, anonymous=anonymous) + '</details>')
    if not ambient or clocks or links or sync:
        body.extend([
            '<section><h2>Receiver history and timing problems</h2>',
            table(('Receiver', 'Day reporting windows', 'Days', 'Evening reporting windows', 'Evenings', 'Sync windows',
                   'Timing interruptions', 'Timing interruptions per monitored hour', 'Cycle restarts'), coverage),
            '</section><section><h2>Tracker links</h2>',
            table(('Receiver', 'Slot', 'Windows', 'Mean failed radio exchanges', 'Peak failed radio exchanges',
                   'Signal at receiver / tracker (dBm)', 'Mean repeater share (windows)'), links),
            '</section><section><h2>Sync and repeaters</h2>',
            table(('Receiver', 'Sync windows', 'Timing interruptions', 'Cycle restarts', 'Repeater events',
                   'Repeater masks'), sync), '</section>'])
    body.append('</main></body></html>')
    from .glossary import annotate

    contents = annotate('\n'.join(body)), json.dumps(data, allow_nan=False)
    if anonymous:
        for content in contents:
            check_anonymous(content, names)
    return contents


def write(events: list[dict], out: Path, *, bin_minutes: int | None = None, anonymous: bool = False,
          timeline_days: int | None = TIMELINE_DAYS, limited: bool = False, days: int | None = None,
          notes=(), known_aliases=None,
          morning=clock_time(6), evening=clock_time(20), split=None, split_error=None, cancel=None) -> Path:
    if bin_minutes is not None and (type(bin_minutes) is not int or bin_minutes not in BIN_CHOICES):
        raise ValueError('Bin size must be positive. Choose 1, 5, 10, 30 or 60 minutes.')
    if morning >= evening:
        raise ValueError('The morning must come before the evening.')
    out = replay._scratch_location(out)
    saved.check_output(out)
    if anonymous:
        catalog.check_report_folder(out, require_empty=True)
    paths = out / 'radio_history.html', out / 'radio_history.json'
    if out.exists() and not out.is_dir():
        raise FileExistsError(f'Choose an output directory: {out}')
    if any(path.exists() or path.is_symlink() for path in paths):
        raise FileExistsError(f'Walkthrough outputs already exist in {out}. Choose a different --out directory.')
    contents = _report(events, bin_minutes, anonymous, timeline_days, limited, notes, morning, evening, split,
                       split_error, days, known_aliases)
    replay.check_cancel(cancel)
    if anonymous:
        catalog.check_report_folder(out, require_empty=True)
    out.mkdir(parents=True, exist_ok=True)
    created = []
    try:
        for path, content in zip(paths, contents):
            replay.check_cancel(cancel)
            with path.open('x', encoding='utf-8') as output:
                created.append(path)
                output.write(content)
    except BaseException:
        for path in created:
            path.unlink(missing_ok=True)
        raise
    return paths[0]
