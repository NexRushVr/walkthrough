"""Plain-language checks for a completed report. No file access or live measurements."""

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
import math

from . import driver_sidecar, log_stretch, radio_link
from .body_roles import not_worn, places, placement
from .report import recording_time


GOOD, CHECK, PROBLEM, UNKNOWN = 'Good', 'Check', 'Problem', 'Not enough data'
CARDS = ('Tracking', 'Timeline', 'Room coverage', 'Trackers', 'Wireless', 'Reflections')
SHUTDOWN_SECONDS = 5
LIVE_ONLY = ('The Driver log page shows when it happened. Check if something blocked the base stations at that time, '
             'and check the wireless link.')


# Short controlled repeats. Keep the movement and tracker fixed while changing one condition.
TESTS = {
    'Tracking': (
        'Record two minutes of the move that lost tracking. Start and finish with steady tracking.',
        'Turn to face another direction. Leave the stations and trackers in place.',
        'Record the same move for two minutes at the same pace.',
        'Compare interruptions and time without tracking for the affected body part.',
    ),
    'Room coverage': (
        'Record a two-minute route through the weak spot. Keep the tracker in view where you can.',
        'Move one object that may block the station. Leave the station in place.',
        'Record the same route, facing the same way, for two minutes.',
        'Compare coverage for the whole setup. Check interruptions for the same tracker.',
    ),
    'Reflections': (
        'Record two minutes of turns near the suspected shiny surface.',
        'Cover just that surface with a dull cloth. Keep the play area clear.',
        'Record the same turns in the same spot for two minutes.',
        'Compare tracking interruptions. Fewer interruptions alone cannot prove a reflection.',
    ),
    'Wireless': (
        'Record two minutes of the problem move. Include receiver logs for both recordings if available.',
        'Move just the receiver into clearer view of the tracker.',
        'Record the same move in the same spot for two minutes.',
        'Compare failed radio exchanges and missing motion samples separately. Check interruptions too.',
    ),
    'Trackers': (
        'Record two minutes of steps and turns. Check which tracker is on each foot.',
        'Secure one loose strap without moving the tracker to a different body part.',
        'Repeat the same steps and turns for two minutes. Confirm both placements.',
        'Compare interruptions for the tracker on that strap.',
    ),
}


@dataclass(frozen=True)
class Verdict:
    rating: str
    headline: str
    meaning: str
    attempt: str
    facts: tuple = ()
    device: str = ''
    placement: str = ''
    clip: int | None = None
    spot: str = ''
    warning: str = ''
    moment: float | None = None
    radio: bool = False  # radio data was missing before or during it: point to Wireless, not to placement
    live: bool = False  # from the live log, outside the recording: the timeline cannot show it
    standing: bool = False  # the same in every recording of this tracker, so it never leads Home


def first(cards):
    return next((name for level in (PROBLEM, CHECK) for name in CARDS
                 if cards[name].rating == level and not cards[name].standing), None)


def _dict(value):
    return value if isinstance(value, dict) else {}


def _rows(value):
    return value if isinstance(value, list) else []


def _number(value):
    return type(value) in (int, float) and abs(value) < 1e15 and math.isfinite(value)


def _valid(value):
    return _number(value) and value >= 0


def seconds(value):
    if value is None:
        return 'Unknown'
    if 0 < value < 1:
        ms = value * 1000
        text = f'{ms:.3g}' if ms < 100 else f'{ms:.0f}'
        if float(text) < 1000:  # 999.6 ms rounds to a full second: say "1 second" below
            return f'{text} millisecond' + ('' if float(text) == 1 else 's')
    value = round(value, 2)  # Replay times carry microseconds.
    return f'{value:g} second' + ('' if value == 1 else 's')


def _role(row):
    row = _dict(row)
    confirmed = row.get('confirmed_role')
    role = placement(confirmed or row.get('guess'))
    return (role, bool(confirmed)) if role != 'unknown' else ('', False)


def _time(loss, section):
    start = loss.get('start_s')
    offset = section.get('recording_offset_s')
    if _number(start) and _number(offset):
        reported = loss.get('recording_s')
        if reported is not None and (not _valid(reported) or abs(reported - start - offset) > .00001):
            return None
        return start + offset
    return loss.get('recording_s')


def _position(roles, device, moment):
    for item in _rows(_dict(_dict(roles).get('losses')).get('placed')):
        row = _dict(item)
        t, last = row.get('recording_s'), row.get('last_known_s')
        if (row.get('device') == device and _valid(t) and abs(t - moment) <= .00051
                and _valid(last) and last <= t):
            return seconds(round(t - last, 3)) + ' earlier', str(row.get('role') or '')
    return 'Unknown', ''


def _clips(activity):
    return _rows(_dict(activity).get('clips'))


def _events(clip):
    return [_dict(e) for e in _rows(_dict(clip).get('evidence'))]


def _repeated(losses):
    return {d for d, n in Counter(row['device'] for row in losses).items() if n > 1}


def lasted(row, section, length=None):
    """Seconds to rank and rate by. A loss without a return lasted at least until the disconnect or the end."""
    if row['duration_s'] is not None:
        return row['duration_s']
    start, end = row.get('start_s'), row.get('disconnected_s')
    if not _number(start):
        return 0
    if not _number(end):
        when = _time(row, _dict(section))
        if _valid(length) and _valid(when):
            left = length - when
            return left if left > SHUTDOWN_SECONDS else 0  # Taking the trackers off is not a problem.
        times = [e['t'] for e in map(_dict, _rows(_dict(section).get('timeline'))) if _number(e.get('t'))]
        end = max(times, default=start)
    return max(0, end - start)


def _problem(row, repeated, section, length):
    return row['device'] in repeated or lasted(row, section, length) >= 1


def valid_loss(row):
    """Fields shared by the verdict and the detailed recovery explanation."""
    if not isinstance(row, dict) or not isinstance(row.get('device'), str) or not row['device']:
        return False
    station, trigger = row.get('reacquired_base'), row.get('trigger')
    return ('duration_s' in row and (row['duration_s'] is None or _valid(row['duration_s']))
            and (station is None or isinstance(station, str))
            and (trigger is None or isinstance(_dict(trigger).get('base'), str))
            and all(row.get(key) is None or _valid(row[key]) for key in ('start_s', 'recorded_sweeps')))


def _transitions_match(timeline, losses):
    """Use the parser's startup and disconnect rules when checking the saved loss list."""
    from .driver_log import losses as intervals

    states = [e for e in timeline if e.get('kind') in ('tracking', 'lost', 'disconnected')]
    if not any(e['kind'] == 'tracking' for e in states) or any(not _valid(e.get('t')) for e in states):
        return False
    if any(a['t'] > b['t'] for a, b in zip(states, states[1:])):
        return False
    if any(not isinstance(e.get('device'), str) or not e['device'] for e in states):
        return False
    expected = intervals(states, [], trace=True)
    return len(expected) == len(losses) and all(
        a['device'] == b.get('device') and a['start_s'] == b.get('start_s')
        and a['duration_s'] == b.get('duration_s') for a, b in zip(expected, losses))


def _loss_index(section, losses):
    return {(row['device'], round(t, 6)): row for row in losses
            if valid_loss(row) and _valid(t := _time(row, section))}


def restore_recoveries(activity, section):
    """Fill older reports' missing recovery durations from the matching replay, never from clip bounds."""
    index = _loss_index(section, _rows(_dict(section).get('losses')))
    for clip in _clips(activity):
        for event in _events(clip):
            if (event.get('kind') == 'loss' and event.get('recovered') and 'duration_s' not in event
                    and isinstance(event.get('device'), str) and _valid(event.get('start_s'))):
                row = index.get((event['device'], round(event['start_s'], 6)))
                if row:
                    event['duration_s'] = row['duration_s']


def _timed_losses_match(activity, section, losses):
    expected = _loss_index(section, losses)
    for clip in _clips(activity):
        for event in _events(clip):
            if event.get('kind') != 'loss':
                continue
            if not isinstance(event.get('device'), str) or not _valid(event.get('start_s')):
                return False
            key = event['device'], round(event['start_s'], 6)
            loss = expected.pop(key, None)
            if loss is None or event.get('duration_s', loss['duration_s']) != loss['duration_s']:
                return False
            if event.get('recovered', loss['duration_s'] is not None) != (loss['duration_s'] is not None):
                return False
    # A missing clip should not erase an interruption observed by the driver.
    return True


def disconnects(section):
    """Disconnects after a device first tracked. Devices also start out disconnected, which is normal."""
    tracked, found = set(), []
    for event in map(_dict, _rows(_dict(section).get('timeline'))):
        kind, device = event.get('kind'), str(event.get('device'))
        if kind == 'tracking':
            tracked.add(device)
        elif kind == 'disconnected' and device in tracked:
            found.append(event)
    return found


def lasting_disconnects(section, length):
    """Disconnects without the normal shutdown, which can only be a device's final state change."""
    section = _dict(section)
    last, offset = _last_states(section), section.get('recording_offset_s')
    return [event for event in disconnects(section)
            if not (event is last.get(event.get('device')) and _valid(length) and _number(event.get('t')) and _number(offset)
                    and event['t'] + offset >= length - SHUTDOWN_SECONDS)]


def _last_states(section):
    return {e['device']: e for e in _rows(_dict(section).get('timeline')) if isinstance(e, dict)
            and e.get('kind') in ('tracking', 'lost', 'disconnected', 'coasting', 'acquiring')
            and isinstance(e.get('device'), str)}


def never_tracked(section, length=None):
    """Connected devices that looked for a position and never got one. The loss list leaves them out."""
    section = _dict(section)
    offset = section.get('recording_offset_s')
    tracked, since = set(), {}
    for event in map(_dict, _rows(section.get('timeline'))):
        kind, device = event.get('kind'), event.get('device')
        if not isinstance(device, str) or not device:
            continue
        if kind == 'tracking':
            tracked.add(device)
        elif kind in ('lost', 'acquiring', 'coasting') and _number(event.get('t')):
            since.setdefault(device, event['t'])
    last = _last_states(section)
    return [device for device, t in since.items() if device not in tracked and last[device]['kind'] != 'disconnected'
            and not (_valid(length) and _number(offset) and t + offset >= length - SHUTDOWN_SECONDS)]


def tracking(section, body=None, activity=None, roles=None):
    section = _dict(section)
    timeline = [_dict(e) for e in _rows(section.get('timeline'))]
    losses = section.get('losses')
    missing = Verdict(UNKNOWN, "We can't tell how well tracking worked.",
                      'The replay needs confirmed tracking and reliable interruption times.',
                      'Record a few seconds of steady tracking before repeating the movement.')
    if not isinstance(losses, list) or any(not e.get('kind') for e in timeline):
        return missing
    for loss in losses:
        if not valid_loss(loss) or not _valid(_time(loss, section)):
            return missing
        if 'end_s' in loss:
            end, duration = loss['end_s'], loss['duration_s']
            if (end is None) != (duration is None):
                return missing
            if end is not None and (not _number(end) or not _number(loss.get('start_s'))
                                    or abs(end - loss['start_s'] - duration) > .00001):
                return missing
    if not _transitions_match(timeline, losses) or not _timed_losses_match(activity, section, losses):
        return missing
    length = _dict(activity).get('duration_s')
    offset = section.get('recording_offset_s')
    disconnect = ''
    for event in lasting_disconnects(section, length):
        when = event['t'] + offset if _number(offset) else None
        disconnect = f"{event['device']} disconnected during the recording."
        if not losses:
            return Verdict(CHECK, disconnect, 'A disconnect is separate from a tracking interruption.',
                           'Keep the device connected until you finish recording.',
                           (('Disconnected at', recording_time(when, 2)), ('Tracking interruptions', '0')),
                           device=event['device'])
        break
    idle = never_tracked(section, length)
    silent = ''
    if idle:
        more = f' and {len(idle) - 1} more' if len(idle) > 1 else ''
        silent = f'{idle[0]}{more} never started tracking.'
    if not losses and idle:
        return Verdict(CHECK, silent, 'It was connected but never found its position in this recording. '
                       'The other devices had no interruptions.',
                       'If you wore it, check that it can see a base station. If it was a spare, switch it off.',
                       device=idle[0])
    if not losses:
        return Verdict(GOOD, 'No tracking interruptions were detected.',
                       'Tracking held during the measured part of this replay. Other checks cover light and wireless data.',
                       'If you saw a problem, check that the recording includes that move and device.')

    repeated = _repeated(losses)
    lead = max(losses, key=lambda x: (_problem(x, repeated, section, length), lasted(x, section, length)))
    rating = PROBLEM if _problem(lead, repeated, section, length) else CHECK
    device, duration = lead['device'], lead['duration_s']
    role, confirmed = _role(_dict(_dict(body).get('devices')).get(device))
    placement = f'Confirmed {role}' if confirmed else f'Possibly your {role}' if role else 'Placement unknown'
    subject = f'Your {role}' if confirmed else device
    moment = _time(lead, section)
    age, spot = _position(roles, device, moment)
    clip = next((i for i, c in enumerate(_clips(activity), 1)
                 if any(e.get('kind') == 'loss' and e.get('device') == device and _valid(e.get('start_s'))
                        and abs(e['start_s'] - moment) < .00001 for e in _events(c))), None)
    warning = ''
    if any(x['duration_s'] is None for x in losses):
        warning = 'Tracking stopped before a disconnect or the end of the recording. Recovery time unknown.'
    warning = ' '.join(filter(None, (warning, disconnect, silent)))
    if len(losses) > 1:
        headline = f'{len(losses)} tracking interruptions in replay.'
    elif duration is None:
        headline = f'{subject} lost tracking. Recovery time unknown.'
    else:
        headline = f'{subject} lost tracking for {seconds(duration)}.'
    meaning = 'The replay cannot tell what caused the interruption or what you saw in VR.'
    if len(losses) > 1:
        meaning = 'Affected devices include ' + ', '.join(dict.fromkeys(x['device'] for x in losses)) + '. ' + meaning
    elif duration is not None and duration < 1:
        meaning = 'Tracking came back quickly. ' + meaning
    attempt = ('Keep the device connected and record until tracking returns.' if duration is None else
               'Repeat the move facing another way, then face the original direction and try again.')
    facts = (('Time in recording', recording_time(moment, 2)), ('Time until tracking returned', seconds(duration)),
             ('Last known position', age))
    link = radio_link.rows(section)
    radio = radio_link.follows(link.get(device))
    if radio:
        # The device's slips out of tracking follow gaps in its radio data. Facing another way cannot test that.
        affected = list(dict.fromkeys(x['device'] for x in losses))
        others = [name for name in affected if name != device and radio_link.follows(link.get(name))]
        rest = [name for name in affected if name != device and name not in others]
        # The headline counts every interruption. Every device in it must show the pattern, and no interruption
        # may have counts that say otherwise.
        if not rest and not any(map(radio_link.heard, losses)):
            headline += ' Missing radio data comes first.'
        meaning = radio_link.pattern(link[device], device if len(losses) > 1 else 'this device')
        if len(losses) > 1:
            meaning = ('Affected devices include ' + ', '.join(affected) + '. ' + meaning
                       + (f' The same holds for {radio_link.names(others)}.' if others else ''))
        elif duration is not None and duration < 1:
            meaning = 'Tracking came back quickly. ' + meaning
        meaning += ' ' + radio_link.POINTS_TO
        meaning = ' '.join(filter(None, (meaning, *(radio_link.measured(link.get(name)) for name in rest))))
        attempt = radio_link.ADVICE
    elif radio_link.starved(lead):
        # Too few slips for the pattern, but the radio was silent during this one. Details says the same.
        meaning += radio_link.loss_note(lead, recording_time(moment, 2) if len(losses) > 1 else '')
        attempt, radio = radio_link.ADVICE, True
    return Verdict(rating, headline, meaning, attempt, facts, device, placement, clip, spot, warning, moment, radio)


def _rejections_match(section, events):
    rejections = _dict(_dict(section).get('rejections'))
    if rejections.get('counts_match') is not True or not isinstance(rejections.get('groups'), list):
        return False
    offset = section.get('recording_offset_s')
    expected = Counter()
    for group in rejections['groups']:
        runs = _dict(group).get('runs')
        if not isinstance(runs, list) or not isinstance(group.get('device'), str) or not _number(offset):
            return False
        for run in runs:
            if not _valid(_dict(run).get('t')):
                return False
            expected[group['device'], round(run['t'] + offset, 5)] += 1
    timed = Counter((e['device'], round(e['start_s'], 5)) for e in events if e.get('kind') == 'rejection')
    return rejections.get('raw') == rejections.get('parsed') == expected.total() and expected == timed


def timeline(activity, section, result):
    data = _dict(activity)
    clips = _clips(data)
    missing = Verdict(UNKNOWN, 'No reliable timeline for this replay.',
                      'Some events may have no time in the recording.',
                      'Use a recording with timed movement and replay events.')
    if (not isinstance(data.get('clips'), list) or data.get('unplaced_problems')
            or not _valid(data.get('duration_s')) or not data['duration_s']):
        return missing
    events = [e for c in clips for e in _events(c)]
    if (any(not _events(c) for c in clips) or
            any(not isinstance(e.get('device'), str) or not _valid(e.get('start_s'))
                or not _valid(e.get('end_s')) or e['end_s'] < e['start_s']
                or e['end_s'] > data['duration_s']
                for e in events) or not _rejections_match(section, events)):
        return missing
    if not clips:
        if result.rating == CHECK and not _dict(section).get('losses'):
            return result
        if result.rating != GOOD or not any(
                _dict(b).get('activity') in ('still', 'light', 'active', 'fast')
                for row in _dict(data.get('devices')).values() for b in _rows(_dict(row).get('bins'))):
            return missing
        return Verdict(GOOD, 'No problem clips were marked.', 'Fast movement is shown separately.',
                       'Review the move you remember on the timeline.')
    losses = _rows(_dict(section).get('losses'))
    if result.rating == UNKNOWN and (losses or any(e.get('kind') == 'loss' for e in events)):
        return missing
    if not _timed_losses_match(data, section, losses):
        return missing
    repeated = _repeated(losses)
    # Use the full recovery interval even when the timeline clipped the end to the recording.
    flags = {(row['device'], round(_time(row, section), 5)) for row in losses
             if _problem(row, repeated, section, data['duration_s'])}
    serious = any(e.get('kind') == 'loss' and isinstance(e.get('device'), str)
                  and (e['device'], round(e['start_s'], 5)) in flags for e in events)
    when = f' See {recording_time(result.moment, 2).removesuffix(".00")}.' if result.clip else ''
    return Verdict(PROBLEM if serious else CHECK, f'{len(clips)} clip{"s" if len(clips) != 1 else ""} to review.{when}',
                   'Each clip puts a marked event in context. Fast movement alone never counts as a problem.',
                   'Start with the most severe clip and check the movement just before it.')


def coverage(optical, supported, paired):
    from .occlusion_map import BLOCKED, DARK, INCOMPLETE, MIN_EXPECTED, ranked_stations

    if not paired:
        return Verdict(UNKNOWN, 'Room map may not match.', 'The station positions may have changed.',
                       'Open the recording with its original room map.')
    stations = ranked_stations(optical, supported=supported)
    rank, _, station, _ = stations[0] if stations else (INCOMPLETE, None, '', '')
    if rank == DARK:
        meaning = 'None of the devices with enough measurements detected its expected light.'
        blocked = next((name for level, _, name, _ in stations if level == BLOCKED), None)
        if blocked:
            meaning += f' {blocked} may be blocked.'
        return Verdict(PROBLEM, f'No light detected from {station.replace("Base station", "base station")}.',
                       meaning, 'Check that the station is on, facing the play area and in view.')
    if rank < INCOMPLETE:
        line = f'{station} may be blocked.' if rank == BLOCKED else f'Limited light from {station}.'
        return Verdict(CHECK, line, 'Limited light can come from your own body or an object in the room.',
                       'Repeat the route facing the station and compare coverage.')
    if not supported:
        return Verdict(UNKNOWN, 'No usable Lighthouse 2.0 light data.', 'This check needs Lighthouse 2.0 laser passes.',
                       'Check replay tracking instead.')
    if rank == INCOMPLETE:
        return Verdict(UNKNOWN, 'Some station measurements are missing or too short.',
                       f'Each check needs counts for at least {MIN_EXPECTED} expected passes.',
                       'Record more movement in view of the stations.')
    return Verdict(GOOD, 'No low coverage in measured areas.', 'Unvisited parts of the room are still unknown.',
                   'Include the spot where you noticed trouble in your next recording.')


def measured_passes(row):
    from .occlusion_map import MIN_EXPECTED

    expected, seen = _dict(row).get('adjusted_expected'), _dict(row).get('adjusted_seen')
    return (type(expected) is int and MIN_EXPECTED <= expected < 1e15
            and type(seen) is int and 0 <= seen <= expected)


NO_PLACEMENTS = 'No usable tracker placements.'


def trackers(body):
    result = _trackers(body)
    # A tracker that looks not worn has no placement to check. Say so instead of rating it.
    spare = sum(map(not_worn, _dict(_dict(body).get('devices')).values()))
    if not spare or result.headline == NO_PLACEMENTS:
        return result
    note = ('1 tracker hardly moved and looks not worn, so it is left out. If you wore it, confirm its placement.'
            if spare == 1 else
            f'{spare} trackers hardly moved and look not worn, so they are left out. '
            'If you wore one, confirm its placement.')
    return replace(result, meaning=f'{result.meaning} {note}')


def _trackers(body):
    by_role = defaultdict(list)
    missing = 0
    for device, row in _dict(_dict(body).get('devices')).items():
        if not_worn(row):
            continue
        role, confirmed = _role(row)
        if role:
            by_role[role].append((str(device), confirmed))
        else:
            missing += 1
    if not by_role:
        return Verdict(UNKNOWN, NO_PLACEMENTS, 'The recording has too little position data.',
                       'Record a few steps with the trackers visible.')
    for conflict in (True, False):
        for role, group in by_role.items():
            names = [name for name, confirmed in group if confirmed or not conflict]
            if len(names) > places(role):
                short = all(name.startswith('Tracker ') for name in names)
                listed = [name[8:] for name in names] if short else names
                subject = ('Trackers ' if short else '') + ', '.join(listed[:-1]) + ' and ' + listed[-1]
                verb = 'are assigned to' if conflict else 'both fit' if len(names) == 2 else 'all fit'
                return Verdict(PROBLEM if conflict else CHECK, f'{subject} {verb} {role}.',
                               f'{"Two" if len(names) == 2 else len(names)} devices have the same placement. '
                               'Guesses come from movement.',
                               'Check both placements against what you wore.')
    if missing:
        return Verdict(UNKNOWN, 'Some tracker placements are unknown.',
                       'A device without a placement could share a position with another tracker.',
                       'Check where each tracker was worn and record a few steps.')
    if any(places(role) == 2 and len(group) == 2 for role, group in by_role.items()):
        return Verdict(UNKNOWN, 'Left and right could not be told apart.',
                       'This is normal without a lighthouse headset or controllers in the recording.',
                       'Check which side you wore each tracker on.')
    return Verdict(GOOD, 'No duplicate placements found.', 'Each known body position has a different device.',
                   'Check guessed placements against what you wore.')


def tracker_card(body):
    """The Trackers card. It rates the placements, unless only a stored sensor layout is worth checking.

    The Trackers page and the saved report show that check too, so the card must not say Good beside it.
    """
    from . import health

    placed = trackers(body)
    layout = health.layout_verdict(body)
    if layout.rating != CHECK or placed.rating in (CHECK, PROBLEM):
        return placed
    return replace(layout, standing=True)


def wireless(radio):
    from . import loss_map, radio_page

    devices = _dict(_dict(radio).get('devices'))
    measured = {name: rate for name, row in devices.items()
                if (rate := loss_map.exchange_percentage(_dict(row))) is not None}
    device = max(measured, key=measured.get, default='')
    peak = measured.get(device, 0)
    if not measured or (peak == 0 and len(measured) != len(devices)):
        headline = 'Some receiver readings are missing.' if measured else 'No matching receiver readings.'
        return Verdict(UNKNOWN, headline,
                       'Missing motion samples cannot tell us how many radio exchanges failed.',
                       'Include receiver logs from this recording to check wireless communication.')
    rating = PROBLEM if peak >= radio_page.MAX_LOSS else CHECK if peak else GOOD
    shown = loss_map.display_percentage(peak, exchange=True)
    return Verdict(rating, f'{device} had {shown} failed radio exchanges.',
                   'This is the highest rate measured. A retry may still get through. '
                   'This alone cannot tell you if tracking stopped.',
                   'Repeat the move closer to the receiver and compare the failed exchanges.', device=device)


def reflections(layer):
    layer = _dict(layer)
    hits, surfaces = layer.get('hits'), layer.get('surfaces')
    if layer.get('aligned') is not True or not isinstance(hits, list) or not isinstance(surfaces, list):
        return Verdict(UNKNOWN, 'No verified reflection analysis.', 'Reflection data must match the room.',
                       'On Reflections, choose a file for this room and reopen the recording.')
    if layer.get('complete') is not True:
        return Verdict(UNKNOWN, 'Reflection analysis is incomplete.', 'No usable results were supplied.',
                       'Check the reflections file and repeat the analysis.')
    if any(_valid(_dict(s).get('hits')) and s['hits'] > 0 for s in surfaces):
        return Verdict(PROBLEM, 'A possible reflecting surface fits the hits.',
                       'Several light readings point to the same surface.',
                       'Cover the suspected surface and repeat the movement.')
    if hits:
        return Verdict(CHECK, 'Possible reflected light detected.', 'The hits alone cannot identify the surface.',
                       'Check nearby shiny surfaces in the 3D room.')
    if surfaces:
        return Verdict(UNKNOWN, 'Reflection analysis is incomplete.', 'The surface data lacks supporting readings.',
                       'Check the reflections file and repeat the analysis.')
    return Verdict(GOOD, 'No reflection candidates found.', 'This applies only to the areas checked.',
                   'Include the problem area when recording again.')


def _lost_inside(row, offset, length):
    """Seconds a device was lost live in the recorded time, and whether that was more than one loss. A clip or a
    cut-off recording is shorter than its log."""
    end = length if _valid(length) else math.inf
    spans = [(offset + loss['t'], offset + loss['t'] + loss['duration_s']) for loss in row['longest_lost']]
    if all(a >= 0 and b <= end for a, b in spans):
        return row['lost_s'], row['lost_episodes'] > 1  # with the short losses that the report does not list
    inside = [t for a, b in spans if (t := min(b, end) - max(a, 0)) > 0]
    return sum(inside), len(inside) > 1


def _live_only(result, driver, activity):
    """Say when the driver lost a device while recording and the replay did not. The rating stays the replay's.

    Nothing is said when the replay could not be judged, when it never found the device, or when the driver log has
    no place in the recording. A real replay lists a device that it never found only as disconnected, or not at all."""
    live, replay = driver_sidecar.usable(driver.get('while_recording')), _dict(driver.get('replay'))
    offset = live.get('recording_offset_s') if live else None
    if offset is None or result.rating == UNKNOWN:
        return result
    held = {event.get('device') for event in map(_dict, _rows(replay.get('timeline')))
            if event.get('kind') == 'tracking' and isinstance(event.get('device'), str)}
    held -= {row['device'] for row in replay['losses']}
    length = _dict(activity).get('duration_s')
    lost = {device: _lost_inside(row, offset, length) for device, row in live['devices'].items() if device in held}
    lost = {device: found for device, found in lost.items() if driver_sidecar._clearly(live, found[0])}
    if not lost:
        return result
    device, more = max(lost, key=lost.get), len(lost) - 1
    seconds_lost, several = lost[device]
    total = driver_sidecar._length(seconds_lost) + (' in all' if several else '')
    others = f" {more} more device{'' if more == 1 else 's'} lost tracking too." if more else ''
    line = (f'While you recorded, {device} lost tracking for {total}.{others} The replay does not show it. '
            f'See {driver_sidecar.TITLE} in Details.')
    # The recording does include such a moment, so do not ask for that.
    attempt = LIVE_ONLY if result.rating == GOOD else result.attempt
    return replace(result, attempt=attempt, warning=' '.join(filter(None, (result.warning, line))))


def _replay_overview(body, driver, activity, roles):
    result = tracking(_dict(driver).get('replay'), body, activity, roles)
    if result.facts:
        return _live_only(result, _dict(driver), activity)
    duration = _dict(activity).get('duration_s')
    devices = _dict(_dict(body).get('devices'))
    facts = (('Recording length', recording_time(duration) if _valid(duration) else 'Unknown'),
             ('Devices', str(len(devices)) if devices else 'Unknown'),
             ('Tracking interruptions', '0' if result.rating in (GOOD, CHECK) else 'Unknown'))
    return _live_only(replace(result, facts=facts), _dict(driver), activity)


def _placed(body, device):
    role, confirmed = _role(_dict(_dict(body).get('devices')).get(device))
    return f'Confirmed {role}' if confirmed else f'Possibly your {role}' if role else 'Placement unknown'


def _radio_lead(result, link, line, body):
    """A device that keeps slipping after radio gaps, in a replay without an interruption. The live-log line follows."""
    row = max((row for row in link.values() if radio_link.follows(row)), key=lambda row: row['events'], default=None)
    if row is None:
        return None
    device = row['device']
    own = 'In this recording: ' + result.headline if result.rating == CHECK else ''
    return replace(
        result, rating=CHECK, device=device, placement=_placed(body, device), radio=True, attempt=radio_link.ADVICE,
        headline=f"{device} left tracking {row['events']} times. Missing radio data comes first.",
        meaning='The driver bridged these moments, so they do not count as tracking interruptions. '
                f'{radio_link.pattern(row, device)} {radio_link.POINTS_TO}',
        facts=tuple(fact for fact in result.facts if fact[0] != 'Disconnected at' or device == result.device),
        warning=' '.join(filter(None, (own, result.warning, line))))


def outside_recording(result, section, body=None, replay=None):
    """Lead with long losses that the live log shows outside the recorded minutes: the replay cannot show them.

    A recording with an interruption of its own keeps its headline, time and advice and gets the note as a warning.
    So does a replay that could not be judged, which must stay marked as such, and any recording when no
    device lost a minute in that stretch. Missing radio data in the replay goes first too, also when the driver
    bridged every gap: it has a cause and something to try."""
    found = log_stretch.find(section)
    if not found:
        return result
    line = log_stretch.headline(found, own=result.moment is not None)
    if (result.rating in (PROBLEM, UNKNOWN) or result.moment is not None or result.radio
            or not log_stretch.leads(found)):
        return replace(result, warning=' '.join(filter(None, (result.warning, line))))
    if lead := _radio_lead(result, radio_link.rows(replay), line, body):
        return lead
    device = found['device']
    warning = ' '.join(filter(None, ('In this recording: ' + result.headline, result.warning)))
    return Verdict(CHECK, line, log_stretch.meaning(found), log_stretch.ADVICE, log_stretch.facts(found), device,
                   _placed(body, device), warning=warning, live=True)


def overview(body, driver, activity, roles):
    result = _replay_overview(body, driver, activity, roles)
    return outside_recording(result, _dict(driver).get('current'), body, _dict(driver).get('replay'))


def checks(body, radio, optical, planes, driver, activity, roles, layer, *, paired=True):
    section = _dict(driver).get('replay')
    result = _replay_overview(body, driver, activity or radio, roles)
    lead = outside_recording(result, _dict(driver).get('current'), body, section)
    paired = paired and not _dict(_dict(body).get('inputs')).get('current_room')
    room = coverage(optical, bool(_rows(_dict(planes).get('pairs'))), paired)
    return dict(zip(CARDS, (lead, timeline(activity, section, result),
                            room, tracker_card(body), wireless(radio), reflections(layer) if paired else room)))
