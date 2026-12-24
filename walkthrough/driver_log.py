"""Summarize driver events without copying free-form log text into a report."""
from collections import Counter, defaultdict
from datetime import datetime
from html import escape
import json
import math
import re
import zlib

import numpy as np

from . import driver_sidecar, log_stretch, radio_link, room_origin
from .recording import inflated
from .replay import interruptible, open_text
from .report import fmt, recording_time, table, write_report

TITLE = 'Driver log and tracking interruptions'
DEVICE = re.compile(r'\bLHR-[A-Z0-9_-]+', re.I)
BASE = r'(?:LHB-)?([0-9a-fA-F]{1,8})\b'
NUMBER = r'\d+(?:\.\d+)?'
MARKER = 'well-lit frames rejected in a row'
# RejectReasonName / RejectUnitsFor in openhouse's direct_filter.hpp.
# Keep the historical distance units too. Never accept "m" as a prefix.
REASON_UNITS = {
    'IMU rotation over limit': ('deg',),
    'gravity magnitude over limit': ('m/s2',),
    'gravity tilt over limit': ('deg',),
    'angular rate over limit': ('rad/s',),
    'alternate base position over limit': ('cm', 'mm', 'm'),
    'alternate base rotation over limit': ('deg',),
    'too few sensor rows': ('',),
    'non-finite correction': ('',),
    'unknown': ('',),
}
VALUE = rf'[+-]?(?:{NUMBER}|inf(?:inity)?|nan(?:\((?:ind|snan)\))?)'
REJECTION = re.compile(
    rf'base {BASE}: (\d+) {MARKER} \(([^,]+), (\d+) sensor rows?'
    rf'(?:; (?:{BASE}: )?correction ({VALUE}) (?P<unit>[^,\s]*), limit ({VALUE}) (?P=unit))?\)\s*$', re.I)
LIGHT = re.compile(rf'light diagnostics \(({NUMBER}) s\): (\d+) frames, (\d+) used.*?(\d+) not used otherwise'
                   r'(?:.*?; (\d+) IMU samples)?')
SLOW = re.compile(rf'slow RunFrame:?\s+({NUMBER}) ms \(stock driver ({NUMBER}) ms\)')
RESTART = re.compile(rf'reacquiring on {BASE}(?: \(attempt (\d+)\))?', re.I)
CONFLICT = re.compile(rf"base {BASE}'s light keeps contradicting the pose from {BASE}", re.I)
REACQUIRED = re.compile(rf'REACQUIRED base {BASE}')
TRANSITION = re.compile(r'\b(tracking|coasting|lost|disconnected|uninitialized(?= -> tracking\b))'
                        r' -> (tracking|coasting|lost|disconnected)\b')
DISCONNECT = re.compile(rf'(?:{DEVICE.pattern}:?\s+|^)disconnected\s*$', re.I)
STAMP = re.compile(r'^(?:(\d{4}-\d\d-\d\d)|\w{3} (\w{3}) +(\d{1,2}) (\d{4})) (\d\d:\d\d:\d\d(?:\.\d+)?)')
MONTHS = 'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split()
TRIGGER_S = 1.0  # maximum lead from a restart message to a loss on that device
FRAME_TOTALS_NOTE = 'Live frame totals are estimates from whole-second windows.'
OVERLAP_NOTE = 'may overlap the loss, so it may include frames from before or after it'


def base(serial):
    return 'LHB-' + serial.upper().zfill(8)


def correction_value(token):
    """Keep non-finite driver values readable in strict JSON. Null means no tail."""
    if token is None:
        return None
    if 'nan' in token.lower():
        return token.lower()
    value = float(token)
    return value if math.isfinite(value) else token.lower()


def parse_rejection(line, t):
    match = REJECTION.search(line)
    if not match:
        return None
    station, frames, reason, sensors, slot, correction, unit, limit = match.groups()
    if reason not in REASON_UNITS or (unit is not None and unit not in REASON_UNITS[reason]):
        return None
    run = dict(t=t, frames=int(frames), rows=int(sensors), correction_base=base(slot) if slot else None,
               correction=correction_value(correction), unit=unit, limit=correction_value(limit))
    return base(station), reason.removesuffix(' over limit'), run


def timestamp(line):
    if match := STAMP.match(line):
        date, month, day, year, clock = match.groups()
        try:
            date = date or f'{year}-{MONTHS.index(month)+1:02}-{int(day):02}'
            return datetime.fromisoformat(f'{date}T{clock}')
        except ValueError:
            pass
    return None


def log_rows(path, previous):
    start = None
    with open_text(path) as stream:
        for line in stream:
            if previous and 'lighthouse: [' not in line:
                continue
            stamp = timestamp(line)
            if start is None and stamp:
                start = stamp.replace(second=0, microsecond=0)
            yield (stamp - start).total_seconds() if stamp else None, None, line


def _relative(t, origin, span):
    # A timestamp on a different clock cannot be placed in this recording.
    if t is None or origin is None or abs(t - origin) > span:
        return None
    return round(t - origin, 6)


def replay_rows(path, origin, span=math.inf):
    with open_text(path) as stream:
        for line in stream:
            if not line.lstrip().startswith('{'):
                continue
            row = json.loads(line)
            if isinstance(row.get('event'), str):
                t = row.get('t')
                if t is not None and (type(t) not in (int, float) or not math.isfinite(t)):
                    raise ValueError('Cannot read a replay event time. Check the recording and replay tool.')
                yield _relative(t, origin or None, span), row.get('serial'), row['event']


def breakdown(rows, changes=None, *, span=math.inf):
    """Group each stream independently. Trace states take precedence over replay log transitions."""
    replay = changes is not None
    raw = 0
    by_base, minutes = Counter(), Counter()
    groups = defaultdict(list)
    timeline, windows, slow = [], [], []
    for t, serial, line in rows:
        markers = line.lower().count(MARKER)
        raw += markers
        if m := SLOW.search(line):
            slow.append(dict(t=t, total_ms=float(m[1]), stock_display_ms=float(m[2])))
        if m := DEVICE.search(line):
            serial = m[0].upper()
        if not serial:
            continue
        if markers and (parsed_run := parse_rejection(line, t)):
            station, reason, run = parsed_run
            by_base[station] += 1
            groups[serial, station, reason].append(run)
            if t is not None:
                minutes[int(t // 60)] += 1
        # DeviceTracker measures windows in wall seconds. Replay events are
        # timestamped in recording seconds, so even their start times are unknown.
        if not replay and (m := LIGHT.search(line)):
            seconds, frames, used, unused = float(m[1]), int(m[2]), int(m[3]), int(m[4])
            windows.append(dict(device=serial, t=t, seconds=seconds, frames=frames, used=used,
                                unused_otherwise=unused, most_light_unused=unused > frames / 2,
                                motion_samples=int(m[5]) if m[5] else None))
        event = dict(device=serial, t=t)
        if m := RESTART.search(line):
            event.update(kind='reacquiring on', base=base(m[1]), attempt=int(m[2]) if m[2] else None)
            if conflict := CONFLICT.search(line):
                event.update(contradicting=base(conflict[1]), primary=base(conflict[2]))
        elif m := REACQUIRED.search(line):
            event.update(kind='reacquired', base=base(m[1]))
        elif 'Resetting tracking' in line:
            event.update(kind='reset')
        elif 'none fits the pose' in line:
            event.update(kind='no matching light')
        elif not replay and (m := TRANSITION.search(line)):
            event.update(kind=m[2], previous=m[1])
        elif DISCONNECT.search(line):
            event.update(kind='disconnected')
        else:
            continue
        timeline.append(event)

    if changes:
        origin = changes[0][0]
        timeline.extend(dict(t=_relative(t, origin, span), device=d, kind=state) for t, d, state in changes
                        if state in ('tracking', 'coasting', 'lost', 'disconnected', 'acquiring'))
    timeline.sort(key=lambda event: event['t'] if event['t'] is not None else float('inf'))
    for event in timeline:
        if event['t'] is not None and event['kind'] in ('lost', 'reset', 'reacquiring on', 'no matching light'):
            minutes[int(event['t'] // 60)] += 1
    parsed = sum(by_base.values())
    return dict(rejections=dict(raw=raw, parsed=parsed, counts_match=parsed == raw,
                                bases=dict(by_base.most_common()),
                                groups=[dict(device=d, base=b, reason=r, count=len(runs), runs=runs)
                                        for (d, b, r), runs in sorted(groups.items(), key=lambda kv: -len(kv[1]))]),
                events_per_minute=[dict(minute=m, events=n) for m, n in sorted(minutes.items())],
                timeline=timeline, losses=losses(timeline, windows, replay),
                light_window_clock=None if replay else 'live wall clock', light_windows=windows, slow_runframe=slow)


def losses(timeline, windows, trace):
    """Time from lost to tracking. Never bridge disconnects or treat startup as a dropout."""
    fixed, active, restart = set(), {}, {}
    result = []
    by_device = defaultdict(list)
    for window in windows:
        if window['t'] is not None:
            by_device[window['device']].append(window)
    for event in timeline:
        d, kind, t = event['device'], event['kind'], event['t']
        if t is None:
            continue
        if kind == 'disconnected':
            if loss := active.pop(d, None):
                loss['disconnected_s'] = t
            restart.pop(d, None)
            fixed.discard(d)
        elif kind == 'reacquiring on':
            restart[d] = event
        elif kind == 'lost' and d not in active and (not trace or d in fixed):
            loss = dict(device=d, start_s=t, end_s=None, duration_s=None, trigger=None)
            trigger = restart.pop(d, None)
            if trigger and t - trigger['t'] <= TRIGGER_S:
                loss['trigger'] = trigger
            active[d] = loss
            result.append(loss)
        elif kind == 'reacquired' and d in active:
            active[d]['reacquired_base'] = event['base']
        elif kind == 'tracking':
            fixed.add(d)
            restart.pop(d, None)
            if loss := active.pop(d, None):
                start = loss['start_s']
                loss.update(end_s=t, duration_s=round(t - start, 6))
                if trace:
                    continue
                inside, overlaps = [], []
                for w in by_device[d]:
                    if w['t'] < start:
                        continue  # ended before the loss began
                    # The driver prints whole seconds. Allow a full extra second
                    # and compare at the microsecond precision of log timestamps.
                    earliest = round(w['t'] - w['seconds'] - 1, 6)
                    if earliest >= t:
                        continue  # cannot have started before recovery: unrelated
                    if earliest >= start and w['t'] <= t:
                        inside.append(w)  # certainly within the loss
                    else:
                        overlaps.append(dict(end_s=w['t'], note=OVERLAP_NOTE))
                loss.update(full_windows=len(inside), frame_totals_note=FRAME_TOTALS_NOTE,
                            overlapping_windows=overlaps,
                            frames=sum(w['frames'] for w in inside), used=sum(w['used'] for w in inside))
    return result


def origin_keyframes(inputs):
    """Origin stations of the room the session used, from a bug report: seen ones, and ones openhouse did not see.

    openhouse lists the origin of its room with one keyframe at 0.0 mm whether the station is there or not.
    """
    if not inputs.info:
        return [], []
    with open_text(inputs.info) as f:
        info = room_origin.read_info(f.read())
    with open_text(inputs.room) as f:
        rooms = json.load(f).get('rooms', [])
    if info['room'] is not None:  # older reports name no room: then any saved room's origin, as before
        rooms = [room for room in rooms if str(room.get('id')) == info['room']]
    origins = {f"LHB-{b['serial']:08X}" for room in rooms for b in room.get('bases', []) if b.get('origin')}
    rows = {name: row for name, row in info['bases'].items() if name in origins}
    return (sorted(name for name, row in rows.items() if row['seen'] and row['single']),
            sorted(name for name, row in rows.items() if not row['seen']))


def _sidecar_story(path):
    """Room messages in the driver log saved beside a recording. It covers the time of the recording only."""
    story = room_origin.Story()
    try:
        with path.open('rb') as file, inflated(file, least=0) as stream:
            for line in interruptible(stream):
                if b'"event"' in line and (b'oom' in line or b'rigin base' in line):
                    try:
                        row = json.loads(line)
                    except (ValueError, RecursionError):
                        continue  # the last line of a log that was cut off, or not a row of the driver
                    if isinstance(row, dict) and isinstance(row.get('event'), str):
                        story.read(row['event'])
    except (OSError, EOFError, zlib.error):
        return None  # a damaged log says nothing. The wireless page reports the damage.
    return story


def room_facts(inputs, heard, replay, live, *, length=None, mentioned=True):
    """What the room map as it came, the replay and the session's own log say about the room and its origin.

    length: seconds of the recording, when known. mentioned: the session's log names this recording.
    None when that cannot be worked out: a report is never held up by this summary.
    """
    try:
        with open_text(inputs.room) as f:
            saved = json.load(f)
        info = None
        if inputs.info:
            with open_text(inputs.info) as f:
                info = room_origin.read_info(f.read())
        log, own = inputs.driver_log, None
        beside = log is not None and log.name.lower().endswith('.driver.jsonl.gz')
        other_run = live is not None and not mentioned and not inputs.clip
        if live is None and beside:
            live = own = _sidecar_story(log)
        facts = room_origin.facts(saved, heard, replay, live, info, own_map=not inputs.room_note, length=length)
        if facts['same_room'] is False:
            # A bug report saved without a recording running holds the newest recording, next to the log and info.txt
            # of a later SteamVR run. These cannot say which room was in use while recording. Its own log can.
            if not other_run and beside:
                own = own or _sidecar_story(log)
                other_run = own is not None and replay.rooms[-1][0] in dict(own.rooms)
            if other_run:
                facts['same_room'] = None
        return facts
    except (OSError, ValueError, KeyError, TypeError, AttributeError, IndexError, OverflowError):
        return None


def recorded_light(cache, origin, intervals):
    """Count two-sensor sweeps in complete recording bins during each replay loss."""
    info = json.loads(str(cache['info']))
    seen = cache['seen']
    has_light = seen.any(axis=(0, 2))
    offset = origin - info['capture_start']
    for loss in intervals:
        loss['recording_s'] = round(offset + loss['start_s'], 6)
        if loss['end_s'] is None or loss['device'] not in info['devices']:
            continue
        # Use the replay interval itself. Rounding a displayed timestamp can admit an extra bin.
        start = max(0, math.ceil((offset + loss['start_s']) / info['bin_s']))
        stop = min(len(seen), math.floor((offset + loss['end_s']) / info['bin_s']))
        if start < stop:
            i = info['devices'].index(loss['device'])
            if has_light[i]:
                loss['recorded_sweeps'] = int(seen[start:stop, i].sum())


def run(cache, out, recording, *, inputs=None, stdout=None, current_log=None, sidecar=None):
    data = dict(recording=recording, current=None, previous=None, replay=None, origin_one_keyframe=[],
                origin_not_seen=[], room_origin=None)
    live = told = length = None
    heard = []
    if inputs:
        data['origin_one_keyframe'], data['origin_not_seen'] = origin_keyframes(inputs)
        current_log = inputs.openhouse_log
        if inputs.previous_log:
            data['previous'] = breakdown(log_rows(inputs.previous_log, True))
    if current_log:
        live = room_origin.Story()
        data['current'] = breakdown(live.watch(log_rows(current_log, False)))
    if stdout:
        with np.load(cache, allow_pickle=False) as f:
            changes = json.loads(str(f['states']))
            # Allow samples just outside the capture. Older caches may lack a duration.
            length = float(f['elapsed']) if 'elapsed' in f else None
            span = math.inf if length is None else length + 1
            origin = changes[0][0] if changes else None
            info = json.loads(str(f['info']))
            heard = ((info.get('inputs') or {}).get('replay_events') or {}).get('stations') or []
            if changes:
                start = info.get('capture_start')
                if (not all(type(t) in (int, float) and math.isfinite(t) and t > 0 for t in (start, origin))
                        or abs(origin - start) > span):
                    changes[0][0] = origin = None
            told = room_origin.Story()
            data['replay'] = breakdown(told.watch(replay_rows(stdout, origin, span)), changes, span=span)
            if origin is not None:
                data['replay']['recording_offset_s'] = round(origin - start, 6)
            if data['replay']['losses']:
                recorded_light(f, origin, data['replay']['losses'])
            if 'received' in f and 'missing' in f:
                counts = f['received'], f['missing']
                data['replay']['radio_link'] = radio_link.measure(info, *counts, changes)
                radio_link.loss_motion(info, *counts, origin, data['replay']['losses'])
    if current_log and inputs:
        log_stretch.place_recording(data['current'], current_log, cache, inputs)
    if inputs:
        data['room_origin'] = room_facts(inputs, heard, told, live, length=length,
                                         mentioned='recording_window' in (data['current'] or {}))
    if sidecar:
        # What the driver did live, from the driver log saved with the recording. Absent without usable rows.
        with np.load(cache, allow_pickle=False) as f:
            start = json.loads(str(f['info'])).get('capture_start')
            elapsed = float(f['elapsed']) if 'elapsed' in f else None
        if recorded := driver_sidecar.report(sidecar, start, elapsed):
            data['while_recording'] = recorded
    return write_report(out, 'driver_log', TITLE, data, render(data))


def correction_detail(run):
    if run['correction'] is None:
        return f"No correction reported / {run['rows']}"
    station = run['correction_base']
    prefix = f"{station} " if station else ''
    unit = f" {run['unit']}" if run['unit'] else ''
    return f"{prefix}{run['correction']}{unit} (limit {run['limit']}{unit}) / {run['rows']}"


def origin_section(data):
    """The room origin: what it is, the facts of this report and what is worth checking."""
    facts = data.get('room_origin')
    origins, absent = data.get('origin_one_keyframe'), data.get('origin_not_seen')
    if not (facts or origins or absent):
        return ''
    parts = [f'<section id="origin"><h2>Room origin</h2><p>{escape(room_origin.EXPLANATION)}</p>']
    found = room_origin.notices(facts)
    if facts:
        parts.append(table(['Room origin', 'In this report'], room_origin.rows(facts)))
        for notice in found:
            steps = ''.join(f'<li>{escape(step)}</li>' for step in notice.steps)
            parts.append(f'<p><strong>{escape(notice.text)}</strong></p><ul>{steps}</ul>')
    if origins:
        named = escape(', '.join(map(room_origin.spoken, origins)))
        parts.append(f'<p>The bug report lists the origin ({named}) with one keyframe at 0.0 mm.</p>')
    if absent and not room_origin.replay_saw_origin(facts) and not any(
            notice.code in ('origin-not-heard', 'origin-not-seen') for notice in found):
        named = escape(', '.join(map(room_origin.spoken, absent)))
        parts.append(f'<p>openhouse did not see the origin base station of this room ({named}) in this session.</p>')
    return ''.join(parts) + '</section>'


def render(data):
    sections = ['<p>A tracking interruption lasts from the moment tracking stops until the device is tracked again. '
                'It counts time without a tracked pose, separately from missing motion samples and failed radio exchanges. '
                'Logs can cover more time than the recording. Log seconds start at the first '
                'logged minute. Replay seconds start with the first trace sample. Compare devices '
                'within each section.</p>']
    sections.append(origin_section(data))
    live = data.get('while_recording')
    live = None if driver_sidecar.failed(live) else driver_sidecar.usable(live)
    for key, title in [('replay', 'Replay'), ('current', 'Current session'), ('previous', 'Previous session')]:
        section = data[key]
        if key == 'current' and not section and live:
            sections.append(f'<section id="{key}"><h2>{title}</h2><p>{escape(driver_sidecar.NO_SESSION_LOG)}</p>'
                            '</section>')
            continue
        if not section:
            sections.append(f'<section id="{key}"><h2>{title}</h2><p>We can’t tell from this recording. '
                            'Use a report zip with the recording and its driver logs.</p></section>')
            continue
        r = section['rejections']
        check = ('Counts match.' if r['counts_match'] else
                 '<strong>Counts differ. Some warnings or fields could not be parsed. The breakdown is incomplete.</strong>')
        sections.append(f'<section id="{key}"><h2>{title}</h2><p>{r["parsed"]:,} rejection runs parsed '
                        f'from {r["raw"]:,} matching messages. {check}</p>')
        window = section.get('recording_window')
        if isinstance(window, dict) and all(type(window.get(k)) in (int, float) for k in ('start_s', 'end_s')):
            sections.append(f"<p>The recording covers +{recording_time(window['start_s'])} to "
                            f"+{recording_time(window['end_s'])} of this log.</p>")
        if r['bases']:
            sections.append(table(['Reporting base', 'Rejection runs'], r['bases'].items()))
        if section['losses']:
            replay = key == 'replay'
            explanation = (
                'Recorded sweeps count two or more sensors in complete coverage bins. Replay diagnostic windows '
                'use wall time and cannot be aligned to recording time, so frame totals are omitted.' if replay else
                FRAME_TOTALS_NOTE + ' We count a window only if it ends by recovery and subtracting '
                'its printed span plus one second puts its start at or after the loss began.')
            sections.append('<h3>Tracking interruptions</h3>'
                            f'<p>{explanation} A restart is shown if logged within one second before the loss. '
                            'A disconnect interrupts the loss without a measured recovery. A dash means unknown.</p>')
            extra = ['Time in recording'] if replay else []
            sections.append(table(['Device', *extra, 'Lost (s)', 'Tracking (s)', 'Duration (s)', 'Announced restart base',
                                   'Reacquired base', 'Recorded sweeps' if replay else 'Estimated used / frames'],
                                  [[loss['device'], *([recording_time(loss.get('recording_s'), 3)] if replay else []),
                                    fmt(loss['start_s'], 3),
                                    'Disconnected' if 'disconnected_s' in loss else fmt(loss['end_s'], 3),
                                    fmt(loss['duration_s'], 3), (loss['trigger'] or {}).get('base', '-'),
                                    loss.get('reacquired_base', '-'),
                                    loss.get('recorded_sweeps', '-') if replay else
                                    (f"{loss['used']} / {loss['frames']}" if loss.get('full_windows') else '-')]
                                   for loss in section['losses']], f'{key}-loss'))

        def detail(label, header, rows, anchor=None):
            if rows:
                sections.append(f'<details><summary>{label}</summary>{table(header, rows, anchor)}</details>')

        detail('Missing motion samples before a device left tracking',
               ['Device', 'Times it left tracking', 'Of these, after missing samples', 'Missing just before (%)',
                'Missing otherwise (%)', 'Missing overall (%)', 'Follows missing radio data'],
               [[row['device'], row['events'], row['events_after_gap'], fmt(row['before_pct'], 1),
                 fmt(row['rest_pct'], 1), fmt(row['missing_pct'], 1), 'Yes' if radio_link.follows(row) else '']
                for row in radio_link.listed(section)], f'{key}-radio')

        detail('Light windows that may overlap a loss (excluded from totals)', ['Device', 'Lost (s)', 'Window end (s)', 'Reason'],
               [[loss['device'], fmt(loss['start_s'], 3), fmt(w['end_s'], 3), w['note']]
                for loss in section['losses'] for w in loss.get('overlapping_windows', [])])
        detail('Rejections by device and reason',
               ['Device', 'Reporting base', 'Reason', 'Runs', 'First (s)', 'Correction base and size (limit) / sensor rows'],
               [[g['device'], g['base'], g['reason'], g['count'], fmt(g['runs'][0]['t'], 3),
                 ', '.join(correction_detail(x) for x in g['runs'])]
                for g in r['groups']], f'{key}-reject')
        detail('Events per minute', ['Minute', 'Rejections, tracking interruptions, resets, restart warnings and no matching light'],
               [[m['minute'], m['events']] for m in section['events_per_minute']])
        detail('Tracking timeline', ['Time (s)', 'Device', 'State or event', 'Base', 'Prior primary', 'Attempt'],
               [[fmt(e['t'], 3), e['device'], e['kind'], e.get('base', ''), e.get('primary', ''), e.get('attempt') or '']
                for e in section['timeline']])
        windows = section['light_windows']
        flagged = sum(w['most_light_unused'] for w in windows)
        detail(f'Light diagnostics at live wall-clock window end ({flagged} flagged)',
               ['Time (s)', 'Device', 'Span (s)', 'Frames', 'Used', 'Unused otherwise', 'Flag'],
               [[fmt(w['t']), w['device'], w['seconds'], w['frames'], w['used'], w['unused_otherwise'],
                 'Most light unused' if w['most_light_unused'] else ''] for w in windows], f'{key}-unused')
        detail('Slow RunFrame calls', ['Time (s)', 'Total (ms)', 'Inside stock display driver (ms)'],
               [[fmt(e['t']), e['total_ms'], e['stock_display_ms']] for e in section['slow_runframe']], f'{key}-slow')
        sections.append('</section>')
    sections.append(driver_sidecar.render(data))
    return ''.join(sections)
