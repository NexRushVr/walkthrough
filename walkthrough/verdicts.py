"""Plain-language checks for a completed report. No file access or live measurements."""

from collections import Counter, defaultdict
from dataclasses import dataclass, replace
import math

from . import body_names, driver_sidecar, log_stretch, loss_clues, radio_link, wear
from .body_roles import no_position, not_worn, places, placement
from .report import recording_time


GOOD, CHECK, PROBLEM, UNKNOWN = 'Good', 'Check', 'Problem', 'Not enough data'
CARDS = ('Tracking', 'Timeline', 'Room coverage', 'Trackers', 'Wireless', 'Reflections')
SHUTDOWN_SECONDS = 5
AWAY_S = 1.  # a device without tracking for less was not away: a replay has pauses of a tenth of a second of its own
TOGETHER_S = 2.  # devices that disconnected within this time share one sentence
NAMED = 3  # of them. The others are counted
LIVE_ONLY = ('The Driver log page shows when it happened. Check if something blocked the base stations at that time, '
             'and check the wireless link.')


# Short controlled repeats. Keep the movement and tracker fixed while changing one condition.
TESTS = {
    'Tracking': (
        'Record two minutes of the move that gave you trouble. Start and finish with steady tracking.',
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
        'Record two minutes of the problem move with the trackers switched on.',
        'Move just the receiver into clearer view of the tracker.',
        'Record the same move in the same spot for two minutes.',
        'Compare missing motion samples and tracking interruptions. If both show failed exchanges, compare those too.',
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
    left_out: str = ''  # what the headline does not count, because the trackers were not worn
    source: str = ''  # where the body part in the headline comes from, when nobody confirmed it
    kind: str = ''  # Tracking: jump, freeze or disconnect. Wireless: motion (active rate) or gap (other delivery evidence).
    line: str = ''  # what Home says about it below the headline
    devices: tuple = ()  # all devices of a headline about several that disconnected together
    same_live: bool = False  # the live driver log shows the same jump, so nothing needs to say "in the replay"
    only_replay: bool = False  # the live driver log covers that moment and has no such jump
    also: str = ''  # what came second, in one sentence
    second: tuple = ()  # the device and moment of a jump or freeze that came second
    behind: 'Verdict | None' = None  # and what its own card says
    clue: str = ''  # The observation that belongs on both cards for this moment.
    detail_only: bool = False  # the page is still available from the sidebar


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
    """The body part, and whether it is a fact: confirmed by the player, or shown by the recording itself."""
    row = _dict(row)
    known = row.get('confirmed_role') or body_names.part(row)
    role = placement(known or row.get('guess'))
    return (role, bool(known)) if role != 'unknown' else ('', False)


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
    if _number(row.get('worn_s')):
        return row['worn_s']  # the rest of it lies outside the time the tracker was worn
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
            and all(row.get(key) is None or _valid(row[key]) for key in ('start_s', 'recorded_sweeps', 'worn_s')))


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
    """Disconnects without the normal shutdown, after which a device never comes back. The longest comes first.
    A tracker that was taken off may switch off. One that lay there until just before comes after the others."""
    section = _dict(section)
    offset = section.get('recording_offset_s')
    unseen = wear.not_received(section)
    rows = [event for event in disconnects(section)
            if event.get('device') not in unseen and not (_number(event.get('t')) and _number(offset)
                    and wear.off_at(section, event.get('device'), event['t'] + offset))
            and not (_valid(length) and _number(event.get('t')) and _number(offset)
                    and event['t'] + offset >= length - SHUTDOWN_SECONDS and _switched_off(section, event))]
    return sorted(rows, key=lambda event: (away_s(section, event) < AWAY_S, _lay_there(section, event), -away_s(section, event)))


def _switched_off(section, event):
    """No state but disconnected follows. A log can say that twice."""
    return not any(row.get('device') == event.get('device') and _number(row.get('t')) and row['t'] >= event['t']
                   and row.get('kind') in ('tracking', 'lost', 'coasting', 'acquiring') for row in _states(section))


def away_s(section, event):
    """Seconds until the device tracked again after a disconnect, or infinity."""
    if not _number(event.get('t')):
        return math.inf
    return min((row['t'] - event['t'] for row in _states(section) if row.get('kind') == 'tracking'
                and row.get('device') == event.get('device') and _number(row.get('t')) and row['t'] >= event['t']),
               default=math.inf)


def stayed_away(section, length):
    """The disconnects of AWAY_S or more."""
    return [event for event in lasting_disconnects(section, length) if away_s(section, event) >= AWAY_S]


def together(section, length):
    """The disconnects that share a headline: the one that leads, and other devices that left at about the same time with
    the same end, back or gone for good. The earliest comes first."""
    rows = lasting_disconnects(section, length)
    if not rows or not _number(rows[0].get('t')):
        return rows[:1]
    lead, same = rows[0], {}
    for event in rows:
        if (_number(event.get('t')) and abs(event['t'] - lead['t']) <= TOGETHER_S
                and gone_for_good(section, event) == gone_for_good(section, lead)):
            same.setdefault(event['device'], event)
    return sorted(same.values(), key=lambda event: event['t'])


def gone_for_good(section, event):
    return away_s(section, event) == math.inf


def _went_on(section, body, group):
    """Whether more trackers stayed on to the end than went later. Else the player was switching them off."""
    devices = _dict(_dict(body).get('devices'))
    tracked = {row['device'] for row in _states(section) if row.get('kind') == 'tracking' and isinstance(row.get('device'), str)}
    trackers = {name for name in tracked if _dict(devices.get(name)).get('hardware_class') not in ('hmd', 'controller')}
    last = _last_states(section)
    later = trackers - {event['device'] for event in group}
    on = {name for name in later if last[name]['kind'] != 'disconnected'}
    return 2 * len(on) > len(later)


def _goes_first(section, body, group, loss, length):
    """Whether a tracker that is gone for good was missed for longer than the main interruption."""
    offset = section.get('recording_offset_s')
    return (gone_for_good(section, group[0]) and _valid(length) and _number(offset) and _number(group[0].get('t'))
            and not _lay_there(section, group[0]) and length - group[0]['t'] - offset > lasted(loss, section, length)
            and _went_on(section, body, group))


def _states(section):
    return [row for row in _rows(_dict(section).get('timeline')) if isinstance(row, dict)]


def _lay_there(section, event):
    t, offset = event.get('t'), section.get('recording_offset_s')
    return _number(t) and _number(offset) and wear.lay_before(section, event.get('device'), t + offset)


def _last_states(section):
    return {e['device']: e for e in _rows(_dict(section).get('timeline')) if isinstance(e, dict)
            and e.get('kind') in ('tracking', 'lost', 'disconnected', 'coasting', 'acquiring')
            and isinstance(e.get('device'), str)}


def _without_position(section):
    """The report's rows about devices that the replay never found although it should have. None when it cannot tell: an
    older report, a live log or a recording without light."""
    rows = _dict(section).get('no_position')
    unseen = wear.not_received(section)
    return [row for row in rows if isinstance(row, dict) and isinstance(row.get('device'), str) and row['device']
            and row['device'] not in unseen
            ] if isinstance(rows, list) else None


def _live_part(row):
    """How much of its time such a device tracked while recording. None when no driver log says."""
    held, on = row.get('live_s'), row.get('live_on_s')
    return min(1., held / on) if _valid(held) and _valid(on) and on else None


def unplaced(section, body=None, lost=()):
    """What to say about devices that the replay never found and that did track while recording, and whether that is bad
    news: one tracked for less than half of its time, or it clearly lost tracking. The player had no trouble with one that
    tracked all the while. lost: the devices that lost tracking then."""
    rows = [row for row in _without_position(section) or () if _live_part(row)]
    if not rows:
        return '', False
    broke = any(row['device'] in lost for row in rows)
    named = _some(_said(body_names.owners(body), [row['device'] for row in rows]))
    text, least = f'The replay never found a position for {radio_link.names(named)}', min(map(_live_part, rows))
    it = 'they' if len(rows) > 1 else 'it'
    steady = least >= driver_sidecar.STEADY
    if steady and not broke:
        return f'{text}, but {it} did track while you recorded.', False
    part = ('most of the time' if steady else 'some of the time' if len(rows) > 1 else
            driver_sidecar._share(rows[0]['live_s'], rows[0]['live_on_s']))
    return f'{text}. While you recorded, {it} tracked for {part}.', broke or least < .5


def never_tracked(section, length=None):
    """Connected devices that looked for a position and never got one. The loss list leaves them out."""
    section = _dict(section)
    if (rows := _without_position(section)) is not None:
        return [row['device'] for row in rows if not _live_part(row)]
    offset = section.get('recording_offset_s')
    tracked, since = set(wear.not_received(section)), {}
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


def _silent(section, length):
    """The sentence about the devices that never started tracking, or nothing."""
    idle = never_tracked(section, length)
    return f"{idle[0]}{f' and {len(idle) - 1} more' if len(idle) > 1 else ''} never started tracking." if idle else ''


def _had_light(section, device):
    return any(row['device'] == device and row.get('light_s') for row in _without_position(section) or ())


def if_worn(section, device):
    """What to do about a device that never started tracking. Where the recording has light for it, asking for that would
    send the player to the wrong place."""
    return ('If you wore it, record again and first stand still for a few seconds in full view of the base stations.'
            if _had_light(section, device) else 'If you wore it, check that it can see a base station.')


STILL = 'This device hardly moved and looks not worn. If nobody wore it, ignore this.'
LAY_THERE = 'It was not worn just before that.'
PUT_AWAY = f'{LAY_THERE} If you had taken it off, ignore this.'


PUTTING_ON = 'You were still putting trackers on then.'


def just_put_on(section, device, start, end):
    """What to say about something that happened while trackers were put on or picked up, or nothing."""
    return (LAY_THERE if wear.lay_before(section, device, start) else
            PUTTING_ON if wear.putting_on(section, start, end) else '')


def _putting_on(loss, section, length):
    """True for an interruption while trackers were put on or picked up."""
    start = _time(loss, _dict(section))
    end = start + (loss['duration_s'] or lasted(loss, section, length)) if _valid(start) else None
    return end is not None and (wear.picked_up(section, loss['device'], start, end) or wear.putting_on(section, start, end))


def main_loss(losses, section, length):
    """The interruption that a headline names. One while trackers were put on leads only when there is no other."""
    repeated = _repeated(losses)
    return max(losses, key=lambda loss: (not _putting_on(loss, section, length), _problem(loss, repeated, section, length),
                                         lasted(loss, section, length)))


def passed_over(losses, section, length, body=None):
    """The longest interruption in one sentence when the headline names a shorter one, or nothing. The live log names that
    longer one too, so without a word the two would contradict each other. Without body parts: no device, no time."""
    lead, longest = main_loss(losses, section, length), max(losses, key=lambda loss: lasted(loss, section, length))
    lost, start = seconds(lasted(longest, section, length)), _time(longest, _dict(section))
    if lasted(longest, section, length) < lasted(lead, section, length) + .5 or not _putting_on(longest, section, length):
        return ''
    where = ''
    if body is not None:
        who = body_names.owners(body).get(longest['device'], longest['device']).replace('Your ', 'your ', 1)
        where = f" on {who} at {recording_time(start, 2).partition('.')[0]}"
    return f'A longer interruption, {lost}{where}, came while trackers were being put on.'


def _at(section, event):
    """When a device disconnected, in the recording, or None."""
    t, offset = event.get('t'), _dict(section).get('recording_offset_s')
    return t + offset if _number(t) and _number(offset) else None


def _lay(section, group):
    return f' {LAY_THERE}' if _lay_there(section, group[0]) else ''


def told_disconnect(section, body, group, *, ids=False, hidden=False):
    """Your left foot tracker disconnected at 1:40 and had no tracking for 4.7 seconds. Or that several did, and which.
    ids: add the device ID to a body part. hidden: name no device and no time."""
    when, away = _at(section, group[0]), max(away_s(section, event) for event in group)
    at = f" at {recording_time(when, 2).partition('.')[0]}" if _valid(when) else ''
    end = ' and did not come back' if away == math.inf else (
        f" and had no tracking for {'up to ' if len(group) > 1 else ''}{seconds(away)}")
    names = [event['device'] for event in group]
    if hidden:
        return f"{'A device' if len(names) == 1 else f'{len(names)} devices'} disconnected{end}."
    if len(names) == 1:
        who = body_names.unit(body, names[0])
        return f"{who}{f' ({names[0]})' if ids and who != names[0] else ''} disconnected{at}{end}."
    rows = _dict(_dict(body).get('devices'))
    noun = 'devices' if any(_dict(rows.get(name)).get('hardware_class') in ('hmd', 'controller') for name in names) else 'trackers'
    who = body_names.owners(body)
    shown = sorted(names, key=lambda name: name not in who)[:NAMED]  # the known body parts first
    said, first = [], True
    for name in shown:
        part = who.get(name, name)
        if name in who:
            part = part.replace('Your ', 'your ' if first else '', 1) + (f' ({name})' if ids else '')
            first = False
        said.append(part)
    if len(names) > NAMED:
        said.append(f'{len(names) - NAMED} more')
    return f'{len(names)} {noun} disconnected{at}{end}: {radio_link.names(said)}.'


def disconnect(section, body, activity, group):
    """The verdict on devices that disconnected. What else was lost comes second."""
    section, length = _dict(section), _dict(activity).get('duration_s')
    losses, event = wear.counted(section), group[0]
    device, when, many = event['device'], _at(section, event), len(group) > 1
    away = max(away_s(section, row) for row in group)
    ever = away < math.inf
    meaning = 'A disconnect is separate from a tracking interruption.' if ever else 'The recording does not show why.'
    attempt = ('Keep the device connected until you finish recording.' if ever else
               'If you did not switch them off yourself, check their batteries and their wireless link.' if many else
               'If you did not switch it off yourself, check its battery and its wireless link.')
    if clue := loss_clues.group_text(group):
        meaning, attempt = clue
    if _lay_there(section, event):
        meaning += f' {PUT_AWAY}'
    if many and (len(group) > NAMED or body_names.owners(body).keys() & {row['device'] for row in group}):
        meaning = f"These are {radio_link.names([row['device'] for row in group])}. {meaning}"
    clip = next((i for i, c in enumerate(_clips(activity), 1) if any(
        e.get('kind') == 'disconnect' and e.get('device') == device and _valid(e.get('start_s')) and _valid(when)
        and abs(e['start_s'] - when) < .001 for e in _events(c))), None)
    rating = CHECK
    if losses and _problem(main_loss(losses, section, length), _repeated(losses), section, length):
        rating = PROBLEM
    return Verdict(rating, told_disconnect(section, body, group), meaning, attempt,
                   (('Disconnected at', recording_time(when, 2) if _valid(when) else 'Unknown'),
                    ('Time without tracking', seconds(away) if ever else 'Until the end'),
                    ('Tracking interruptions', f'{len(losses):,}')),
                   device, _placed(body, device), clip, moment=when if clip else None, kind='disconnect',
                   source=body_names.source(body, device), also=other_losses(section, length),
                   devices=tuple(row['device'] for row in group) if many else (), clue=clue[0] if clue else '')


def other_losses(section, length):
    """The second sentence about the interruptions, when something else leads."""
    lost = [value for value in (lasted(row, section, length) for row in wear.counted(section)) if value]
    if not lost:
        return ''
    if len(lost) == 1:
        return f'There was also a tracking interruption of {seconds(round(lost[0], 2))}.'
    if max(lost) >= AWAY_S:
        return f'There were also {len(lost)} tracking interruptions, the longest {seconds(round(max(lost), 2))}.'
    return f'There were also {len(lost)} short tracking interruptions, {seconds(round(sum(lost), 2))} in all.'


def tracking(section, body=None, activity=None, roles=None):
    """The verdict on the interruptions while the trackers were worn, and what it leaves out."""
    result = _tracking(section, body, activity, roles)
    if result.rating == UNKNOWN:
        return result
    if not_worn(_dict(_dict(body).get('devices')).get(result.device)):
        result = replace(result, meaning=f'{result.meaning} {STILL}')  # Trackers says the same about it
    left = wear.left_out(section, _dict(activity).get('duration_s'), body_names.inside(body))
    if left and result.rating == GOOD:
        result = replace(result, headline='No tracking interruptions while the trackers were worn.')
    return replace(result, left_out=left) if left else result


def _tracking(section, body, activity, roles):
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
    losses = wear.counted(section)
    length = _dict(activity).get('duration_s')
    group = together(section, length)
    main = main_loss(losses, section, length) if losses else None
    if group and (not losses or _goes_first(section, body, group, main, length)):
        return disconnect(section, body, activity, group)
    # As a warning, only this text can say which devices it was.
    gone = f'{told_disconnect(section, body, group, ids=True)}{_lay(section, group)}' if group else ''
    silent = _silent(section, length)
    if not losses and silent:
        idle = never_tracked(section, length)[0]
        unsure = any(row['device'] == idle and _live_part(row) is None for row in _without_position(section) or ())
        known = ('It was connected and the recording has light from a base station for it, but it never found its position. '
                 if _had_light(section, idle) else 'It was connected but never found its position in this recording. ')
        return Verdict(CHECK, silent, known + 'The replay cannot tell whether it tracked while you recorded. ' * unsure
                       + 'The other devices had no interruptions.',
                       f'{if_worn(section, idle)} If it was a spare, switch it off.', device=idle)
    if not losses:
        return Verdict(GOOD, 'No tracking interruptions were detected.',
                       'Tracking held during the measured part of this replay. Other checks cover light and wireless data.',
                       'If you saw a problem, check that the recording includes that move and device.')

    lead, rating = main, PROBLEM if _problem(main, _repeated(losses), section, length) else CHECK
    device, duration = lead['device'], wear.lost_seconds(lead)
    who = body_names.owners(body)
    placement, source = _placed(body, device), body_names.source(body, device)
    moment = _time(lead, section)
    age, spot = _position(roles, device, moment)
    clip = next((i for i, c in enumerate(_clips(activity), 1)
                 if any(e.get('kind') == 'loss' and e.get('device') == device and _valid(e.get('start_s'))
                        and abs(e['start_s'] - moment) < .00001 for e in _events(c))), None)
    warning = ''
    if any(wear.lost_seconds(x) is None for x in losses):
        warning = 'Tracking stopped before a disconnect or the end of the recording. Recovery time unknown.'
    warning = ' '.join(filter(None, (warning, gone, silent)))
    if len(losses) > 1 and device not in who:
        headline = f'{len(losses)} tracking interruptions in replay.'
    else:
        headline = (f'{who.get(device, device)} lost tracking'
                    + ('. Recovery time unknown.' if duration is None else f' for {seconds(duration)}.'))
        if len(losses) > 1:
            devices = len({x['device'] for x in losses})
            headline += f' {len(losses)} interruptions ' + (f'on {devices} devices.' if devices > 1 else 'in all.')
    meaning = 'The replay cannot tell what caused the interruption or what you saw in VR.'
    if len(losses) > 1:
        meaning = 'Affected devices include ' + ', '.join(_said(who, dict.fromkeys(x['device'] for x in losses))) + '. ' + meaning
    elif duration is not None and duration < 1:
        meaning = 'Tracking came back quickly. ' + meaning
    attempt = ('Keep the device connected and record until tracking returns.' if duration is None else
               'Repeat the move facing another way, then face the original direction and try again.')
    # Part of a long one can lie before the tracker was put on. Then it did not take that long to return.
    lost = 'Time until tracking returned' if duration == lead['duration_s'] else 'Time lost while worn'
    facts = (('Time in recording', recording_time(moment, 2)), (lost, seconds(duration)),
             ('Last known position', age))
    link = radio_link.rows(section)
    radio = radio_link.follows(link.get(device))
    clue = None
    if radio:
        # The device's slips out of tracking follow gaps in its radio data. Facing another way cannot test that.
        affected = list(dict.fromkeys(x['device'] for x in losses))
        others = [name for name in affected if name != device and radio_link.follows(link.get(name))]
        rest = [name for name in affected if name != device and name not in others]
        # The headline counts every interruption. Every device in it must show the pattern, and no interruption
        # may have counts that say otherwise.
        if not rest and not any(map(radio_link.heard, losses)):
            headline += ' Missing radio data comes first.'
        meaning = radio_link.pattern(link[device], *_said(who, [device]) if len(losses) > 1 else ['this device'])
        if len(losses) > 1:
            meaning = ('Affected devices include ' + ', '.join(_said(who, affected)) + '. ' + meaning
                       + (f' The same holds for {radio_link.names(_said(who, others))}.' if others else ''))
        elif duration is not None and duration < 1:
            meaning = 'Tracking came back quickly. ' + meaning
        meaning += ' ' + radio_link.POINTS_TO
        meaning = ' '.join(filter(None, (meaning, *(radio_link.measured(link.get(name), who.get(name)) for name in rest))))
        attempt = radio_link.ADVICE
    elif clue := loss_clues.text(lead):
        meaning, attempt = clue
        radio = lead['before_loss'] == 'radio' or radio_link.starved(lead)
        if radio_link.starved(lead):
            meaning += radio_link.loss_note(lead)
    elif radio_link.starved(lead):
        # Too few slips for the pattern, but the radio was silent during this one. Details says the same.
        meaning += radio_link.loss_note(lead, recording_time(moment, 2) if len(losses) > 1 else '')
        attempt, radio = radio_link.ADVICE, True
    early = just_put_on(section, device, moment, moment + (lead['duration_s'] or lasted(lead, section, length)))
    return Verdict(rating, headline, ' '.join(filter(None, (meaning, early))), attempt, facts, device, placement, clip, spot,
                   warning, moment, radio, source=source, line=early, also=passed_over(losses, section, length, _dict(body)),
                   clue=clue[0] if clue else '')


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


def timeline(activity, section, result, body=None):
    """The verdict on the clips from the time the trackers were worn, and which time it leaves out."""
    found = _timeline(activity, section, result)
    dropped = [e for clip in _clips(activity) if not worn_clip(clip) for e in _events(clip)]
    if found.rating == UNKNOWN or not dropped:
        return found
    return replace(found, left_out=wear.left_out(section, activity['duration_s'], body_names.inside(body), events=dropped))


def _timeline(activity, section, result):
    data = _dict(activity)
    clips = _clips(data)
    missing = Verdict(UNKNOWN, 'No reliable timeline for this replay.',
                      'Some events may have no time in the recording.',
                      'Open the original recording. Start tracking before repeating the move.')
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
    seen, clips = clips, [clip for clip in clips if worn_clip(clip)]
    if not clips:
        if result.rating == CHECK and not wear.counted(section):
            return result
        if result.rating != GOOD or not any(
                _dict(b).get('activity') in ('still', 'light', 'active', 'fast')
                for row in _dict(data.get('devices')).values() for b in _rows(_dict(row).get('bins'))):
            return missing
        return Verdict(GOOD, 'No problem clips while the trackers were worn.' if seen else 'No problem clips were marked.',
                       'Fast movement is shown separately.',
                       'Review the move you remember on the timeline.')
    losses = _rows(_dict(section).get('losses'))
    if result.rating == UNKNOWN and (losses or any(e.get('kind') == 'loss' for e in events)):
        return missing
    if not _timed_losses_match(data, section, losses):
        return missing
    losses = wear.counted(section)
    repeated = _repeated(losses)
    # Use the full recovery interval even when the timeline clipped the end to the recording.
    flags = {(row['device'], round(_time(row, section), 5)) for row in losses
             if _problem(row, repeated, section, data['duration_s'])}
    serious = any(e.get('kind') == 'loss' and isinstance(e.get('device'), str)
                  and (e['device'], round(e['start_s'], 5)) in flags for e in events)
    if result.clip and result.kind:  # the headline says when it jumped or froze to the second
        serious = serious or result.rating == PROBLEM
        when = f' See {recording_time(result.moment, 2).partition(".")[0]}.'
    else:
        when = f' See {recording_time(result.moment, 2).removesuffix(".00")}.' if result.clip else ''
    first = 'the most severe clip' + (' from when the trackers were worn,' if len(seen) > len(clips) else '')
    return Verdict(PROBLEM if serious else CHECK, f'{len(clips)} clip{"s" if len(clips) != 1 else ""} to review.{when}',
                   'Each clip puts a marked event in context. Fast movement alone never counts as a problem.',
                   f'Start with {first} and check the movement just before it.')


def worn_clip(clip):
    """False when everything in this clip happened off the body."""
    return any(not event.get('not_worn') for event in _events(clip))


def coverage(optical, supported, paired):
    from .occlusion_map import BLOCKED, DARK, INCOMPLETE, MIN_EXPECTED, SHADOWED, ranked_stations

    if not paired:
        return Verdict(UNKNOWN, 'Room map may not match.', 'Open the recording and its original roommap.json together.',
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
        if rank == SHADOWED:
            line = f'Some areas got little light from {station.replace("Base station", "base station")}.'
        return Verdict(CHECK, line, 'Limited light can come from your own body or an object in the room.',
                       'Repeat the route facing the station and compare coverage.')
    if not supported:
        return Verdict(UNKNOWN, 'No usable Lighthouse 2.0 light data.', 'This check needs Lighthouse 2.0 laser passes.',
                       'Check replay tracking instead.', detail_only=True)
    if rank == INCOMPLETE:
        return Verdict(UNKNOWN, 'Record more movement in view of the stations.',
                       f'Each check needs counts for at least {MIN_EXPECTED} expected passes.',
                       'Walk through the area again with the trackers facing each station in turn.')
    return Verdict(GOOD, 'No low coverage in measured areas.', 'Unvisited parts of the room are still unknown.',
                   'Include the spot where you noticed trouble in your next recording.')


def measured_passes(row):
    from .occlusion_map import MIN_EXPECTED

    expected, seen = _dict(row).get('adjusted_expected'), _dict(row).get('adjusted_seen')
    return (_dict(row).get('not_worn') is not True and type(expected) is int and MIN_EXPECTED <= expected < 1e15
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
    missing = []
    for device, row in _dict(_dict(body).get('devices')).items():
        if not_worn(row) or _dict(row).get('not_received'):
            continue
        role, confirmed = _role(row)
        if role:
            by_role[role].append((str(device), confirmed))
        else:
            missing.append(device)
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
        nowhere = [device for device in missing if no_position(body['devices'][device])]
        told = f'The replay has no position for {radio_link.names(_some(nowhere))}. ' if nowhere else ''
        return Verdict(UNKNOWN, 'Some tracker placements are unknown.',
                       f'{told}A device without a placement could share a position with another tracker.',
                       'Check where each tracker was worn and record a few steps.')
    if any(places(role) == 2 and len(group) == 2 for role, group in by_role.items()):
        return Verdict(UNKNOWN, 'Left and right could not be told apart.',
                       'This is normal without a lighthouse headset or controllers in the recording.',
                       'Check which side you wore each tracker on.', detail_only=True)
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


_TRY_LINK = 'Repeat the move closer to the receiver and compare missing samples.'


_LOOKS_OFF = 'A device that was switched off looks the same.'


def _long(value):
    return seconds(value) if value < 120 else f'{value / 60:.0f} minutes'


def _dropouts(worn, rows):
    """The radio of one device went away and came back, again and again. No average shows that."""
    found = {name: times for name, row in rows.items() if name in worn
             and len(times := radio_link.dropouts(row)) >= radio_link.MIN_DROPOUTS}
    if found:
        device = max(found, key=lambda name: (len(found[name]), sum(s for _, s in found[name])))
        start, longest = max(found[device], key=lambda x: x[1])
        return Verdict(CHECK, f'{device} lost its radio link {len(found[device])} times.',
                       f'The longest time was about {_long(longest)}, at {recording_time(start)}. '
                       + (_LOOKS_OFF if longest >= radio_link.SWITCHED_OFF_S else
                          'Without data the device stands still, and it can jump when it is back.'),
                       'Repeat the move closer to the receiver and see if it happens again.', device=device, kind='gap')


def _pauses(devices, rows):
    """The times when every device stopped, from the worn device that has most of them."""
    return max((radio_link.dropouts(row, 'pauses') for name, row in rows.items() if name in devices), key=len, default=[])


def _all_stopped(worn, rows):
    """Nothing came from any device, again and again. That is not the radio of one of them."""
    if len(times := _pauses(worn, rows)) >= radio_link.MIN_DROPOUTS:
        start, longest = max(times, key=lambda x: x[1])
        return Verdict(CHECK, f'All devices stopped sending at the same time, {len(times)} times.',
                       f'The longest time was about {_long(longest)}, at {recording_time(start)}. '
                       'That points to the PC or a receiver, not to one tracker.'
                       + (f' {_LOOKS_OFF}' if longest >= radio_link.SWITCHED_OFF_S else ''),
                       'Close programs you do not need, try other USB ports for the receivers and record again.', kind='gap')


def _bad_stretch(worn, rows):
    """Half a minute with many gaps disappears in the average of an evening."""
    from . import loss_map

    found = {name: tuple(x) for name, row in rows.items() if name in worn
             and isinstance(x := row.get('worst_stretch'), (list, tuple)) and len(x) == 2
             and _number(x[0]) and (loss_map.percentage(x[1]) or 0) >= radio_link.CHECK_STRETCH_PCT}
    if found:
        device = max(found, key=lambda name: found[name][1])
        start, share = found[device]
        return Verdict(CHECK, f'{device} missed {loss_map.display_percentage(share)} of its motion samples for half a minute.',
                       f'That was at {recording_time(start)}. A short bad time can be easy to miss in the average.',
                       _TRY_LINK, device=device, kind='gap')


def _left_out(result, devices, section, body):
    """A Good card says which time it does not cover."""
    who = body_names.inside(body)
    rows = radio_link.rows(section)
    found = {name: sum(radio_link.silences(rows.get(name)), []) for name in devices}
    found = {name: silent for name, silent in found.items() if silent}
    alone = sum(found.values(), [])
    together = max((sum(radio_link.silences(rows.get(name), 'pauses'), []) for name in devices), key=len, default=[])
    meaning, attempt = result.meaning, result.attempt
    for times, what, test in [
            (alone, f'no data came from {radio_link.names(_some(list(map(who, found))))}.',
             'If you did not switch it off, repeat the move closer to the receiver.'),
            (together, 'all devices stopped at the same time. That points to the PC or a receiver.',
             'If you did not switch them off, check the PC and the receivers.')]:
        if times:
            total = _long(sum(s for _, s in times))
            when = f'at {recording_time(times[0][0])}' if len(times) == 1 else f'in all, {len(times)} times,'
            meaning += f' This leaves out about {total} {when} when {what}'
            if max(s for _, s in times) >= radio_link.SWITCHED_OFF_S:
                meaning, attempt = f'{meaning} {_LOOKS_OFF}', test
    return replace(result, meaning=meaning, attempt=attempt)


def _motion_gap(worn, section, rows):
    """A brief outage matters even when the average is low. One gap does not establish a cause."""
    if dropouts := _dropouts(worn, rows):
        return dropouts
    if stopped := _all_stopped(worn, rows):
        return stopped
    for loss in wear.counted(section):
        device = _dict(loss).get('device')
        if isinstance(device, str) and device in worn and (radio_link.gap_before(loss) or radio_link.starved(loss)):
            return Verdict(CHECK, f'{device} had missing motion samples around a tracking interruption.',
                           'The gap is worth checking even when the average looks low.', _TRY_LINK,
                           device=device, kind='gap')
    slips = {name: row['events_after_gap'] for name, row in rows.items() if name in worn
             and type(row.get('events_after_gap')) is int and type(row.get('events')) is int
             and 0 < row['events_after_gap'] <= row['events']}
    if slips:
        device = max(slips, key=slips.get)
        return Verdict(CHECK, radio_link.measured(rows[device]),
                       'Motion data was missing in the half second before tracking slipped. '
                       'This alone cannot tell us why.', _TRY_LINK, device=device, kind='gap')


def _motion_card(devices, section, body, measured):
    """Check delivery on all devices. A receiver can cover a missing measurement, never a warning."""
    from . import loss_map

    people = _dict(_dict(body).get('devices'))
    worn = {name: _dict(row) for name, row in devices.items()
            if not not_worn(people.get(name)) and not _dict(people.get(name)).get('not_received')}
    if not worn:
        return Verdict(UNKNOWN, 'No wireless devices to check.', 'No wireless device was in use.',
                       'Open a recording made with wireless trackers or controllers.', detail_only=True)
    rows = radio_link.rows(section)
    if slip := _motion_gap(worn, section, rows):
        return slip

    rates = {}
    limit = radio_link.CHECK_MISSING_PCT
    legacy = measured and not any('active_missing_pct' in row for row in rows.values())
    for name, row in worn.items():
        if row.get('motion_measured', True) is not True:
            continue
        link = rows.get(name, {})
        whole = loss_map.percentage(row.get('missing_pct'))
        active = loss_map.percentage(link.get('active_missing_pct'))
        if active is not None and (whole is not None or measured and active >= limit):
            rates[name] = active
        elif measured:
            # Even a modern report can lack an active rate on one device. Keep its warning.
            share = loss_map.percentage(link.get('missing_pct'))
            rate = max(share or 0, whole or 0)
            if (legacy and share is not None and whole is not None) or rate >= limit:
                rates[name] = rate
    device = max(rates, key=rates.get, default='')
    peak = rates.get(device, 0)
    if peak >= limit:
        if loss_map.percentage(rows.get(device, {}).get('active_missing_pct')) is None:
            return Verdict(CHECK, f'{device} had {loss_map.display_percentage(peak)} missing motion samples.',
                           'This count can include pauses. Try again with the device on throughout.',
                           _TRY_LINK, device=device, kind='gap')
        return Verdict(CHECK, f'{device} had {radio_link.active_share(peak)} missing motion samples.',
                       f'We flag {limit:g}% or more missing while the device was sending.', _TRY_LINK,
                       device=device, kind='motion')
    if stretch := _bad_stretch(worn, rows):
        return stretch
    if missing := [name for name in worn if name not in rates and name not in measured]:
        who = body_names.inside(body)
        missing = radio_link.names(_some([who(name) for name in missing]))
        return Verdict(UNKNOWN, 'Record a minute with the trackers on.',
                       f'We need {radio_link.MIN_ACTIVE_S} usable seconds of motion samples from {missing} '
                       'after tracking starts.',
                       'Open the full recording or record a minute with the trackers on and in view.')
    if measured:
        return None
    return Verdict(GOOD, f'{device} had {radio_link.active_share(peak)} missing motion samples.',
                   f'We flag {limit:g}% or more missing while the device was sending. '
                   'A retry can still deliver a sample. This check cannot count failed exchanges.',
                   'No change needed.', device=device, kind='motion')


def wireless(radio, section=None, body=None):
    from . import loss_map, radio_page

    devices = _dict(_dict(radio).get('devices'))
    measured = {name: rate for name, row in devices.items()
                if (rate := loss_map.exchange_percentage(_dict(row))) is not None}
    device = max(measured, key=measured.get, default='')
    peak = measured.get(device, 0)
    limit = radio_link.CHECK_EXCHANGE_PCT
    attempt = 'Repeat the move closer to the receiver and compare the failed exchanges.'
    if peak < limit:
        bursts = ((loss_map.percentage(_dict(w).get('loss_pct')) or 0, name) for name in measured
                  for w in _rows(devices[name]['radio_exchange'].get('windows')))
        worst, name = max(bursts, default=(0, ''))
        if worst >= radio_page.MAX_LOSS:
            shown = loss_map.display_percentage(worst, exchange=True)
            return Verdict(CHECK, f'{name} reached {shown} failed radio exchanges in one reading.',
                           'A short burst can be easy to miss in the average. A retry may still get through.',
                           attempt, device=name)
        if motion := _motion_card(devices, section, body, measured):
            return motion
    rating = PROBLEM if peak >= radio_page.MAX_LOSS else CHECK if peak >= limit else GOOD
    shown = loss_map.display_percentage(peak, exchange=True)
    normal = ' That is normal.' if rating == GOOD else ''
    return Verdict(rating, f'{device} had {shown} failed radio exchanges.{normal}',
                   f'This is the highest rate measured. We flag averages of {limit}% or more. '
                   'A retry may still get through. This alone cannot tell you if tracking stopped.',
                   'No change needed.' if rating == GOOD else attempt, device=device)


def _named_wireless(radio, body, section=None):
    """The Wireless card. A device that nobody wore can be out of reach, so it is not the one to test."""
    devices = _dict(_dict(radio).get('devices'))
    people = _dict(_dict(body).get('devices'))
    received = {name: row for name, row in devices.items() if not _dict(people.get(name)).get('not_received')}
    worn = {name: row for name, row in received.items() if not not_worn(people.get(name))}
    result = wireless(dict(devices=worn or received), section, body)
    if worn and len(worn) < len(received):
        result = replace(result, meaning=result.meaning.replace('the highest rate measured',
                                                               'the highest rate of the devices that were worn'))
    if result.rating == GOOD:
        result = _left_out(result, worn or received, section, body)
    if not result.device or (name := body_names.unit(body, result.device)) == result.device:
        return result
    return replace(result, headline=result.headline.replace(result.device, name, 1),
                   source=body_names.source(body, result.device))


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


def _lost_inside(section, device, row, offset, length):
    """Seconds a device was lost live in the recorded time while it was worn, and whether that was more than one
    loss. A clip or a cut-off recording is shorter than its log."""
    end = length if _valid(length) else math.inf
    spans = [(offset + loss['t'], offset + loss['t'] + loss['duration_s']) for loss in row['longest_lost']]
    if all(a >= 0 and b <= end for a, b in spans):
        row = driver_sidecar.worn(row)
        return row['lost_s'], row['lost_episodes'] > 1  # with the short losses that the report does not list
    spans = [(max(a, 0), min(b, end)) for a, b in spans]
    inside = [t for a, b in spans if (t := wear.counted_part(b - a, wear.worn_seconds(section, device, a, b))) > 0]
    return sum(inside), len(inside) > 1


def _lost_live(driver, activity):
    """What the driver clearly lost while recording and the replay did not: device -> _lost_inside().

    Empty when the driver log has no place in the recording. A device that the replay never found is in it only when
    the report says that it should have been. A real replay lists a covered spare only as disconnected, or not at all."""
    live, replay = driver_sidecar.usable(driver.get('while_recording')), _dict(driver.get('replay'))
    offset = live.get('recording_offset_s') if live else None
    if offset is None:
        return {}
    held = {event.get('device') for event in map(_dict, _rows(replay.get('timeline')))
            if event.get('kind') == 'tracking' and isinstance(event.get('device'), str)}
    held -= {row['device'] for row in wear.counted(replay)}
    held |= {row['device'] for row in _without_position(replay) or () if _live_part(row)}
    length = _dict(activity).get('duration_s')
    lost = {device: _lost_inside(replay, device, row, offset, length)
            for device, row in live['devices'].items() if device in held}
    return {device: found for device, found in lost.items() if driver_sidecar._clearly(live, found[0])}


def _live_only(result, lost, body):
    """Say when the driver lost a device while recording and the replay did not. The rating stays the replay's."""
    if not lost:
        return result
    device, more = max(lost, key=lost.get), len(lost) - 1
    seconds_lost, several = lost[device]
    total = driver_sidecar._length(seconds_lost) + (' in all' if several else '')
    others = f" {more} more device{'' if more == 1 else 's'} lost tracking too." if more else ''
    who = _said(body_names.owners(body), [device])[0]
    who = device if who == device else f'{who} ({device})'
    line = (f'While you recorded, {who} lost tracking for {total}.{others} The replay does not show it. '
            f'See {driver_sidecar.TITLE} in Details.')
    # The recording does include such a moment, so do not ask for that.
    attempt = LIVE_ONLY if result.rating == GOOD else result.attempt
    return replace(result, attempt=attempt, warning=' '.join(filter(None, (result.warning, line))))


def _with_unplaced(result, section, length, body, lost):
    """Say which devices this replay says nothing about. That is a fault of the replay when they tracked live. A replay
    without any trouble is no good news about one that had trouble then."""
    if result.rating == UNKNOWN:
        return result
    silent, (text, bad) = _silent(section, length), unplaced(section, body, lost)
    if silent in ' '.join((result.headline, result.also, result.warning)):  # a disconnect leads without it
        silent = ''
    result = replace(result, also=' '.join(filter(None, (result.also, silent, text))))
    return replace(result, rating=CHECK, attempt=LIVE_ONLY) if bad and result.rating == GOOD else result


def _replay_overview(body, driver, activity, roles):
    from . import jump_verdict

    section, duration = _dict(driver).get('replay'), _dict(activity).get('duration_s')
    result = jump_verdict.lead(tracking(section, body, activity, roles), driver, body, activity)
    lost = {} if result.rating == UNKNOWN else _lost_live(_dict(driver), activity)  # nothing to compare it with
    result = _with_unplaced(result, section, duration, body, lost)
    if result.facts:
        return _live_only(result, lost, body)
    devices = _dict(_dict(body).get('devices'))
    facts = (('Recording length', recording_time(duration) if _valid(duration) else 'Unknown'),
             ('Devices', str(len(devices)) if devices else 'Unknown'),
             ('Tracking interruptions', '0' if result.rating in (GOOD, CHECK) else 'Unknown'))
    return _live_only(replace(result, facts=facts), lost, body)


def _placed(body, device):
    row = _dict(_dict(_dict(body).get('devices')).get(device))
    if body_names.part(row):
        return body_names.owners(body)[device]
    role, confirmed = _role(row)
    return f'Confirmed {role}' if confirmed else body_names.possibly(role) if role else 'Placement unknown'


def _said(who, devices):
    """Name devices inside a sentence: 'your left foot' where that is a fact, else the device ID."""
    return [who[device].replace('Your', 'your', 1) if device in who else device for device in devices]


def _some(names):
    """The first few of these names. The others are counted."""
    return names if len(names) <= NAMED else [*names[:NAMED], f'{len(names) - NAMED} more']


def identity(result):
    """The device ID that a headline with a body part leaves out, and where that part comes from."""
    if not result.device or not result.headline.startswith('Your '):
        return ''
    return ' '.join(filter(None, (f'This is {result.device}.', result.source)))


def _own(result):
    """What the replay itself shows, as a note next to a headline about something else."""
    return ' '.join(filter(None, ('In this recording: ' + result.headline, identity(replace(result, source='')))))


def _radio_lead(result, link, line, body):
    """A device that keeps slipping after radio gaps, in a replay without an interruption. The live-log line follows."""
    row = max((row for row in link.values() if radio_link.follows(row)), key=lambda row: row['events'], default=None)
    if row is None:
        return None
    device, who = row['device'], body_names.owners(body)
    own = _own(result) if result.rating == CHECK else ''
    return replace(
        result, rating=CHECK, device=device, placement=_placed(body, device), radio=True, attempt=radio_link.ADVICE,
        source=body_names.source(body, device),
        headline=f"{who.get(device, device)} left tracking {row['events']} times. Missing radio data comes first.",
        meaning='The driver bridged these moments, so they do not count as tracking interruptions. '
                f'{radio_link.pattern(row, *_said(who, [device]))} {radio_link.POINTS_TO}',
        facts=tuple(fact for fact in result.facts if fact[0] not in ('Disconnected at', 'Time without tracking')
                    or device == result.device), kind='', clip=None, moment=None, devices=(),
        warning=' '.join(filter(None, (own, result.warning, line))))


def in_recording(text):
    """Beside a headline from the live log, what is left out is still about the recording only."""
    return f'In this recording: {text}' if text and not text.startswith('In this recording: ') else text


def outside_recording(result, section, body=None, replay=None):
    """Lead with long losses that the live log shows outside the recorded minutes: the replay cannot show them.

    A recording with an interruption of its own keeps its headline, time and advice and gets the note as a warning.
    So does a replay that could not be judged, which must stay marked as such, and any recording when no
    device lost a minute in that stretch. Missing radio data in the replay goes first too, also when the driver
    bridged every gap: it has a cause and something to try."""
    found = log_stretch.find(section)
    if not found:
        return result
    own = result.moment is not None and result.kind != 'disconnect'
    line = log_stretch.headline(found, own=own)
    if (result.rating in (PROBLEM, UNKNOWN) or own or result.radio
            or not log_stretch.leads(found)):
        return replace(result, warning=' '.join(filter(None, (result.warning, line))))
    if lead := _radio_lead(result, radio_link.rows(replay), line, body):
        return lead
    device = found['device']
    warning = ' '.join(filter(None, (_own(result), result.warning)))
    named = f' ({said} in this recording)' if (said := _said(body_names.owners(body), [device])[0]) != device else ''
    return Verdict(CHECK, line, log_stretch.meaning(dict(found, device=device + named)), log_stretch.ADVICE,
                   log_stretch.facts(found), device, _placed(body, device), warning=warning, live=True,
                   also=result.also, second=result.second, behind=result.behind,
                   left_out=in_recording(result.left_out))


def overview(body, driver, activity, roles):
    result = _replay_overview(body, driver, activity, roles)
    return outside_recording(result, _dict(driver).get('current'), body, _dict(driver).get('replay'))


def checks(body, radio, optical, planes, driver, activity, roles, layer, *, paired=True):
    section = _dict(driver).get('replay')
    result = _replay_overview(body, driver, activity or radio, roles)
    lead = outside_recording(result, _dict(driver).get('current'), body, section)
    paired = paired and not _dict(_dict(body).get('inputs')).get('current_room')
    room = coverage(optical, bool(_rows(_dict(planes).get('pairs'))), paired)
    return dict(zip(CARDS, (lead, timeline(activity, section, result, body),
                            room, tracker_card(body), _named_wireless(radio, body, section),
                            reflections(layer) if paired else room)))
