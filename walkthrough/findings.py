"""One evidence summary for the offline index and desktop Overview."""
from collections import Counter
from dataclasses import dataclass, replace
from functools import partial
from html import escape

from . import (body_names, driver_sidecar, health, jump_verdict, log_stretch, loss_map, radio_link, role_map, room_origin,
               verdicts as v, wear)
from .body_roles import placement
from .light_planes import (LH2_REQUIRED, MIN_CLEAN_SWEEPS, MIN_PAIRS, MIN_SWEEPS, MIXED_WEAR, NO_WORN, OTHER_NEXT, UNDECIDED,
                           base_name, clean_text, open_reason, other_text, part_time_next, part_time_text, split_advice,
                           split_text, undecided)
from .occlusion_map import INCOMPLETE, MIN_EXPECTED, SHADOW_MAX, ranked_stations
from .report import (SCHEMA_TAG, STYLE, load_optional, load_report_set, load_reports, mapped_names, recording_time,
                     station_name, unused, write_page)
from .timeline_page import summary as timeline_summary


PAGES = (('body_roles.html', 'Tracker placement'), ('loss_map.html', 'Wireless details'),
         ('occlusion_map.html', 'Base-station coverage'), ('room3d.html', '3D room viewer'),
         ('light_planes.html', 'Laser timing'), ('driver_log.html', 'Driver log and tracking interruptions'),
         ('timeline.html', 'Timeline'), ('role_map.html', 'Body-part map'))

FINDING = 'Finding'
CLEAR = 'No finding'
UNKNOWN = 'Insufficient evidence'
CLOCKS = ('Recording time starts at the first captured report. Each live log starts at its own first minute. '
          'Do not align them without a shared marker. Replay cannot prove what a game saw.')
LIMITS = (f'Timing needs {MIN_SWEEPS} sweeps and {MIN_PAIRS} timed pairs per device and base, '
          f'or {MIN_CLEAN_SWEEPS:,} sweeps with next to no repeats.')
# What an entry of the live log has to do with the recording. The log holds the whole SteamVR session.
UNPLACED = ' This may be outside the recorded minutes.'
BEFORE, AFTER = ' That was before the recording began.', ' That was after the recording ended.'
PARTLY, AROUND = ' Only part of that is in the recording.', ' None of that is in the recording.'
ORIGIN_FIXED = 'openhouse always lists its origin with 0.0 mm and 1 keyframe. These are fixed values, not measurements.'
ORIGIN_NOT_SEEN = ' '.join(room_origin.ABSENT_STEPS[:2])
ANONYMOUS_COMPARISON = ('To compare, restart Walkthrough without --anonymize. Reopen your private original recordings '
                        'one at a time. For each, choose Advanced > Compare sessions > Add open recording to library.')


@dataclass(frozen=True)
class Finding:
    source: str
    observation: str
    test: str
    target: str
    device: str = ''
    state: str = FINDING


def role(body, device):
    row = body['devices'].get(device)
    if not row:
        return f'{device} (role unknown)', None
    confirmed = row.get('confirmed_role')
    name = placement(confirmed or row.get('guess'))
    if name == 'unknown':
        label = 'role unknown'
    else:
        label = f"{name}, {'confirmed' if confirmed else 'recognized'}" if confirmed or body_names.part(row) else ''
    index = list(body['devices']).index(device)
    return f'{device} ({label})' if label else body_names.possibly(name, device), f'body_roles.html#role-{index}'


def recovery_text(loss, plain=False, names=None):
    name = partial(room_origin.spoken, names=names) if plain else str
    text = ''
    if trigger := loss.get('trigger'):
        text = f" The driver announced a restart on {name(trigger['base'])}"
        if trigger.get('contradicting') == trigger['base'] and trigger.get('primary'):
            text += f", the contradicting base, after it disagreed with {name(trigger['primary'])}"
        text += '.'
    if station := loss.get('reacquired_base'):
        text += f" {'Tracking returned using' if plain else 'The device reacquired tracking on'} {name(station)}."
    return text


def clock(key, section, t, plain=False):
    if plain and t is not None:
        if key == 'replay' and section.get('recording_offset_s') is not None:
            return f"Recording {recording_time(section['recording_offset_s'] + t, 2)} (replay)"
        source = {'current': 'Live log', 'previous': 'Previous log', 'replay': 'Replay'}[key]
        return f'{source} +{recording_time(t, 2)}'
    if key == 'replay':
        offset = section.get('recording_offset_s')
        if offset is None:
            return 'Replay' if t is None else f'Replay +{t:.3f} s'
        return 'Replay' if t is None else f'Recording {offset+t:.3f} s (replay)'
    name = 'Live log' if key == 'current' else 'Previous log'
    return name if t is None else f'{name} +{t:.3f} s'


def beside_recording(key, section, times, *, moments=False):
    """One of the sentences above, for times from the live log. None among them: it went on to the end of the log.
    Empty when all of them are in the recording, and for a replay. moments: separate ones, not a start and an end."""
    known = [t for t in times if v._number(t)]
    if key != 'current' or not known:
        return ''
    window = section.get('recording_window')
    if not isinstance(window, dict) or not all(v._number(window.get(at)) for at in ('start_s', 'end_s')):
        return UNPLACED
    if min(known) >= window['end_s']:
        return AFTER
    if None not in times and max(known) <= window['start_s']:
        return BEFORE
    if moments and not any(window['start_s'] <= t <= window['end_s'] for t in known):
        return AROUND
    return PARTLY if min(known) < window['start_s'] or max(known) > window['end_s'] else ''


def tracking(key, section, plain=False, radio=(), names=None):
    """radio: devices whose slips out of tracking follow missing radio data in the replay."""
    target = f'driver_log.html#{key}'
    replay = key == 'replay'
    if not section:
        return Finding('Replay' if replay else 'Live log', 'No trace.' if replay else 'No logs/openhouse.txt.',
                       'Save a report with a recording and driver log just after the symptom.', target, state=UNKNOWN)
    if (not isinstance(section.get('losses'), list) or not all(map(v.valid_loss, section['losses']))
            or (plain and replay and v.tracking(section).rating == v.UNKNOWN)):
        return Finding(clock(key, section, None), 'Not enough data to verify the tracking intervals.',
                       'Check the original driver events and repeat the recording.', target, state=UNKNOWN)
    losses = wear.counted(section)
    if not losses:
        if not any(e['kind'] == 'tracking' for e in section['timeline']):
            return Finding(clock(key, section, None), 'No confirmed tracking interval in this stream.',
                           'Record the device tracking before repeating the movement.', target, state=UNKNOWN)
        if any(e['kind'] == 'lost' and e['t'] is None for e in section['timeline']):  # not a startup state
            return Finding(clock(key, section, None), 'Tracking interruptions appear without timestamps. '
                           'Insufficient timing evidence to measure them.',
                           'Save a report whose driver log has timestamps.', target, state=UNKNOWN)
        if idle := v.never_tracked(section):
            return Finding(clock(key, section, None), f'{idle[0]} never started tracking.',
                           v.if_worn(section, idle[0]), target, idle[0], state=UNKNOWN)
        return Finding(clock(key, section, None), 'No tracking interruptions while the trackers were worn.' if section['losses']
                       else 'No tracking interruptions were detected.' if plain else
                       'No timed transition from tracking into an interruption.',
                       'Check the recording covers the symptom and the device was connected.', target, state=CLEAR)

    i, loss = max(((i, loss) for i, loss in enumerate(wear.interruptions(section)) if wear.counts(loss)),
                  key=lambda item: v.lasted(item[1], section))
    source = clock(key, section, loss.get('start_s'), plain)
    ended = next((loss[at] for at in ('end_s', 'disconnected_s') if loss.get(at) is not None), None)
    beside = beside_recording(key, section, (loss.get('start_s'), ended))
    target += f'-loss-{i}'
    device = loss['device']
    if loss['duration_s'] is None:
        end = 'a disconnect' if 'disconnected_s' in loss else 'the end of the data'
        text = f'Tracking was lost before {end}. Recovery time is unknown.'
        # On the clock of the live log, "worn after 9:20" would name another moment.
        return Finding(source, ' '.join(filter(None, (text, wear.part(section, loss) if replay else ''))) + beside,
                       'Repeat while connected through recovery. A second interruption without disconnect rules out '
                       'disconnect as a necessary condition.', target, device)

    text = f"Tracking was lost for {loss['duration_s']:.3f} s."
    if plain:
        brief = ' briefly' if loss['duration_s'] < 1 else ''
        text = f"Tracking stopped{brief} and returned after {v.seconds(loss['duration_s'])}."
    if part := wear.part(section, loss):
        text += ' ' + part
    test = log_stretch.ADVICE if beside in (BEFORE, AFTER) else (
        'Repeat the same motion facing another way, then return to the first direction. '
        'A similar interruption in both directions weakens a viewing-angle explanation.')
    if replay:
        sweeps = loss.get('recorded_sweeps')
        if sweeps is None:
            text += ' Insufficient evidence to count light in this interval.'
        elif plain:
            unit = 'pass' if sweeps == 1 else 'passes'
            text += f' We counted {sweeps:,} laser {unit} during the gap, leaving out partial time intervals at the ends.'
        else:
            unit = 'sweep' if sweeps == 1 else 'sweeps'
            text += f' {sweeps:,} recorded {unit} in complete bins.'
    elif loss.get('full_windows'):
        text += f" The driver used about {loss['used']:,} of {loss['frames']:,} frames in fully contained windows."
    # Motion samples travel over the same radio link as the light. When too few arrived during the loss, or this
    # device's slips follow radio gaps, turning to face another way tests the wrong thing. One gap just before
    # a loss is said, and changes no advice.
    note = radio_link.loss_note(loss) if replay else ''
    if (replay and radio_link.starved(loss)) or device in radio:
        test = radio_link.ADVICE
    return Finding(source, text + beside + note + recovery_text(loss, plain, names), test, target, device)


def radio_findings(section):
    """One row for the pattern across the recording. A device can slip often without ever counting as lost."""
    listed = radio_link.listed(section)
    found = [(i, row) for i, row in enumerate(listed) if radio_link.follows(row)]
    if not found:
        return
    i, lead = max(found, key=lambda pair: pair[1]['events'])
    others = [row['device'] for _, row in found if row is not lead]
    text = radio_link.pattern(lead) + (f' The same holds for {radio_link.names(others)}.' if others else '')
    source = radio_link.SOURCE_WORN if radio_link.while_worn(lead) else radio_link.SOURCE
    yield Finding(source, f'{text} {radio_link.POINTS_TO}', radio_link.ADVICE,
                  f'driver_log.html#replay-radio-{i}', lead['device'])


def jump_findings(section):
    for device, text, test, target in jump_verdict.findings(section):
        yield Finding('Replay, position', text, test, target, device)


def light_use(key, section, plain=False, replay=None):
    if not section:
        return
    target = f'driver_log.html#{key}'
    r = section['rejections']
    if not r['counts_match']:
        yield Finding(clock(key, section, None), 'The rejection breakdown is incomplete.',
                      'Compare parsed runs with the raw warning count before ranking bases.', target, state=UNKNOWN)
    elif r['groups']:
        timing = section
        start = v._dict(section.get('recording_window')).get('start_s')
        if key == 'current' and replay and v._number(start):
            timing = dict(replay, recording_offset_s=-start)
        groups = [(i, g, wear.worn_runs(timing, g)) for i, g in enumerate(r['groups'])]
        counts = Counter()
        for _, group, runs in groups:
            counts[group['base']] += len(runs)
        if counts.total():
            base = max(counts, key=counts.get)
            i, group, runs = next(row for row in groups if row[1]['base'] == base and row[2])
            yield Finding(clock(key, section, runs[0]['t'], plain),
                          f"{base} accounts for {counts[base]} of {counts.total()} rejected-light runs. "
                          f"This device had {len(runs)} for {group['reason']} on that base."
                          + beside_recording(key, section, [run['t'] for run in runs if run['t'] is not None],
                                             moments=True),
                          'Compare the same turn on a second tracker. If rejections follow one tracker across bases, '
                          'that weakens a single-base explanation.', f'{target}-reject-{i}', group['device'])
        else:
            yield Finding(clock(key, section, None), 'The rejected light was from devices that were not worn.',
                          'Nothing to change here.', target, r['groups'][0]['device'], CLEAR)
    flags = [(i, w) for i, w in enumerate(section['light_windows']) if w['most_light_unused']]
    if flags:
        i, w = max(flags, key=lambda pair: pair[1]['unused_otherwise'])
        yield Finding(clock(key, section, w['t'], plain),
                      f"In the last {w['seconds']:g} seconds, the tracking software skipped {w['unused_otherwise']:,} "
                      f"of {w['frames']:,} sets of light readings for reasons other than arriving late."
                      + beside_recording(key, section, (w['t'], w['t'] and w['t'] - w['seconds'])),
                      'Compare this with a time when tracking was steady. If it skipped a similar share then, '
                      'the skipped readings are less likely to explain the problem.',
                      f'{target}-unused-{i}', w['device'])


def plane_findings(planes):
    pairs = planes['pairs']
    if pairs and all(p.get('no_worn_light') for p in pairs):
        yield Finding('Laser timing', NO_WORN, 'Record again with the trackers on.', 'light_planes.html', state=UNKNOWN)
        return
    if not pairs:
        yield Finding('Laser timing', 'No raw Lighthouse 2.0 sweeps.', LH2_REQUIRED, 'light_planes.html', state=UNKNOWN)
        return
    judged = [(i, p) for i, p in enumerate(pairs) if not p.get('includes_unworn')]
    if any(p.get('includes_unworn') and not p.get('no_worn_light') for p in pairs):
        yield Finding('Laser timing', MIXED_WEAR, 'Open the original recording again.', 'light_planes.html', state=UNKNOWN)

    def result(p):
        if part_time_text(p):
            return 'part_time'
        return 'no_repeats' if p.get('pair_verdict') == 'no_repeats' else p['verdict'] or undecided(p)
    known = ('plane_split', 'not_other_plane', 'spread_doubles', 'part_time', 'no_finding', 'no_repeats', *UNDECIDED, None)
    # A saved report can hold a result that this version has no text for. It still belongs in the summary.
    for verdict in known + tuple(sorted({result(p) for _, p in judged} - set(known))):
        group = [(i, p) for i, p in judged if result(p) == verdict]
        if not group:
            continue
        i, p = max(group, key=lambda pair: pair[1]['doubled_sweeps_pct'])
        prefix = (f"{base_name(p)} had {p['doubled_sweeps']:,} doubled sweeps out of {p['sweeps']:,} "
                  f"and {p['pairs']:,} timed pairs. ")
        count = f'{len(group)} device/base ' + ('pair' if len(group) == 1 else 'pairs')
        state = FINDING
        if verdict == 'plane_split':
            text = f'Plane split on {count}. Two distinct peaks fit both laser planes in one half turn.'
            test = 'Repeat at a different angle. If tracking also stops without a split, a split is not needed for that.'
            if split_text(p):
                text = f'Plane split on {count}. {split_text(p)}'
            test = split_advice(p) or test
        elif verdict == 'not_other_plane':
            text = f"A repeat that is not the station's other laser plane on {count}. {other_text(p) or ''}".strip()
            test = OTHER_NEXT
        elif verdict == 'spread_doubles':
            text = 'Frequent repeats, but the timing or peak evidence is inconclusive.'
            if open_reason(p):
                text += f' The replayed position did not settle it: {open_reason(p)}.'
            test = 'Repeat at a different angle. A broad spread again argues against a stable split.'
            state = UNKNOWN
        elif verdict in UNDECIDED:
            text = f'No result for {count}. {UNDECIDED[verdict][0]}'
            test = UNDECIDED[verdict][1]
            state = UNKNOWN
        elif verdict is None:
            text = f'Limited evidence for {count}. {LIMITS}'
            test = 'Try a longer recording in view of that base. Rare repeats can leave too few pairs.'
            state = UNKNOWN
        elif verdict == 'no_finding':
            text = f'{count} stayed below 10% doubled sweeps.'
            test = 'Check a shorter capture around the symptom for a brief burst.'
            state = CLEAR
        elif verdict == 'part_time':
            text = f'Frequent repeats in only some minutes on {count}. {part_time_text(p)}'
            test = part_time_next(p)
            state = UNKNOWN
        elif verdict == 'no_repeats':
            prefix = ''
            text = clean_text(sum(q['sweeps'] for _, q in group), sum(q['doubled_sweeps'] for _, q in group),
                              f' of {count}')
            test = 'Nothing to change here. For a very short problem, check a shorter capture around it.'
            state = CLEAR
        else:
            text = f'{count} with a result this version has no text for ({verdict}).'
            test = 'Analyze the recording again with this version of Walkthrough.'
            state = UNKNOWN
        source = 'Laser timing while worn' if planes.get('worn_only') else 'Laser timing, whole recording'
        yield Finding(source, prefix + text, test,
                      f'light_planes.html#plane-{i}', p['device'], state)


def coverage(optical, *, has_sweeps=True):
    rows = [(i, j, name, d) for i, (name, base) in enumerate(optical['bases'].items()) if not unused(base)
            for j, d in enumerate(base['devices']) if v.measured_passes(d)]
    source = 'Coverage while worn' if optical.get('worn_only') else 'Coverage, whole recording'
    if not rows:
        if not has_sweeps:
            return Finding(source, 'No raw Lighthouse 2.0 sweeps.', LH2_REQUIRED, 'occlusion_map.html', state=UNKNOWN)
        return Finding(source, f'No device/base combination reached {MIN_EXPECTED} adjusted expected sweeps.',
                       'Record more motion in view of the bases using the matching room map.',
                       'occlusion_map.html', state=UNKNOWN)
    i, j, name, row = min(rows, key=lambda x: x[3]['adjusted_seen']/x[3]['adjusted_expected'])
    seen, expected = row['adjusted_seen'], row['adjusted_expected']
    weak = seen / expected <= SHADOW_MAX
    rank, station_index, station, note = ranked_stations(optical)[0]
    if rank < INCOMPLETE and (not weak or i != station_index):
        return Finding(source, f'{station}. {note}.', 'Repeat the route facing the station and compare coverage.',
                       f'occlusion_map.html#station-{station_index}', state=FINDING)
    if not weak and rank == INCOMPLETE:
        return Finding(source, 'Not enough data to verify coverage at every station.',
                       'Record more movement in view of the stations.', 'occlusion_map.html', state=UNKNOWN)
    label = 'Low coverage' if weak else 'Lowest sampled coverage'
    return Finding(source, f'{label} on {name}. {seen:,} sweeps seen out of {expected:,} expected after adjustments. '
                   'Expected counts depend on poses and the room model.',
                   'Repeat the route facing the base. If coverage stays low, body blocking alone looks less likely.',
                   f'occlusion_map.html#base-{i}-{j}', row['device'], FINDING if weak else CLEAR)


def tracker_health(body):
    """Stored sensor layouts, and only when trackers were compared. Too few of a model add no row at all."""
    if not health.compared(body):
        return None
    result = health.layout_verdict(body)
    return Finding(health.SOURCE, f'{result.headline} {result.meaning}', result.attempt, health.ANCHOR,
                   result.device, FINDING if result.rating == v.CHECK else CLEAR)


def origin_name(optical):
    """Words for a stored station: "base station 9" when this recording knows its channel, else its name."""
    return partial(room_origin.spoken, names=mapped_names(optical.get('bases')))


def origin_rows(driver, optical):
    """Rows about the room origin. A report made before the origin facts has the info.txt lists alone."""
    target = 'driver_log.html#origin'
    name = origin_name(optical)
    facts = driver.get('room_origin')
    told = room_origin.notices(facts, name)
    found = [notice for notice in told if notice.check or notice.unsure]
    rows = [Finding('Room origin', notice.text, ' '.join(notice.steps), target,
                    state=UNKNOWN if notice.unsure else FINDING) for notice in found]
    # Never rate the origin as fine when it was not seen, whichever source says so.
    if (absent := driver.get('origin_not_seen')) and not room_origin.replay_saw_origin(facts) and not any(
            notice.code in ('origin-not-heard', 'origin-not-seen') for notice in found):
        rows.append(Finding('Room origin', f"openhouse did not see the origin base station of this room "
                            f"({', '.join(map(name, absent))}) in this session.", ORIGIN_NOT_SEEN, target))
    # These two are no warnings: the driver can take a station for bumped by mistake. But they bring a step to take.
    noted = [Finding('Room origin', notice.text, ' '.join(notice.steps), target, state=UNKNOWN)
             for notice in told if notice.code in ('origin-moved', 'room-reset')]
    if rows:
        return rows + noted
    replay = (facts or {}).get('replay') or {}
    if replay.get('heard') and replay.get('base'):
        station = name(replay['base'])
    elif origins := driver['origin_one_keyframe']:
        station = ', '.join(map(name, origins))
    else:
        return noted
    text = (f'{station[:1].upper()}{station[1:]} is the origin base station of this room. '
            f'openhouse measures the whole room from it. {ORIGIN_FIXED}')
    if noted:
        return [Finding('Room origin', ' '.join((text, *(row.observation for row in noted))),
                        ' '.join(row.test for row in noted), target, state=UNKNOWN)]
    return [Finding('Room origin', text, 'Nothing to do. Keep that station switched on when you play.', target,
                    state=CLEAR)]


LIVE_TEST = ('A small difference between live and replay means nothing: replays vary a little from run to run. If both '
             'show the problem, check what this device could see of the base stations, and its wireless link.')
AWAY_TEST = ('Nothing to do if you switched it off or put it away yourself. If not, the Driver log page shows which '
             'device and for how long. Check its battery, its wireless link and what it could see of the base '
             'stations.')
REST_TEST = 'The replay covers the whole recording. Use its results for the part that the driver log misses.'
LIVE_SHOWN = 3  # devices that get their own line. The table on the Driver log page has them all.


def while_recording(driver):
    """What the driver did live, from the driver log saved with the recording. Nothing without that log."""
    live = driver_sidecar.usable(driver.get('while_recording'))
    if not live:
        return
    target = 'driver_log.html#while-recording'
    worst = driver_sidecar.ranked(live)
    order, shown, more = list(live['devices']), worst[:LIVE_SHOWN], len(worst) - LIVE_SHOWN
    furthest = max(worst, key=lambda item: driver_sidecar.worn(item[1])['largest_jump_m'] or 0, default=None)
    if more > 0 and furthest not in shown and driver_sidecar.worn(furthest[1])['largest_jump_m']:
        shown[-1] = furthest  # Home can name this one
    for device, row in shown:
        text = driver_sidecar.statement(live, row) + driver_sidecar.replay_note(driver.get('replay'), device)
        if more > 0 and device == shown[-1][0]:
            text += f" {more} more device{'' if more == 1 else 's'} coasted, lost tracking or jumped too."
        yield Finding(driver_sidecar.TITLE, text, LIVE_TEST, f'{target}-{order.index(device)}', device)
    # A device that was off, out of reach or never found gets no clean bill. An affected one said it above.
    n = sum(driver_sidecar.away(live, row) and not driver_sidecar.affected(row) for row in live['devices'].values())
    clean = driver_sidecar.CLEAN
    if n or driver_sidecar.has_left_out(live):
        clean = f"{clean[:-1]} while it was {'worn' if driver_sidecar.has_left_out(live) else 'on'}."
    rest, clear = [] if worst else [clean], not worst and not n
    if n:
        what = f"{n}{' other' if worst else ''} device{' was' if n == 1 else 's were'}"
        rest.append(f"{what} off, out of wireless reach or searching for {'its' if n == 1 else 'their'} position for "
                    'some or all of the recording.')
    if driver_sidecar.gaps(live):
        clear = False
        rest.append('The driver log has gaps, so part of the recording is not known.')
    if early := driver_sidecar.stops_early(live):
        clear = False
        rest.append(driver_sidecar.STOPS_EARLY)
    if rest:
        tests = [AWAY_TEST] * bool(n) + [REST_TEST] * early
        yield Finding(driver_sidecar.TITLE, ' '.join(rest), ' '.join(tests) or
                      'Nothing to do. This is what the driver reported live while you recorded.',
                      target, state=CLEAR if clear else UNKNOWN)
    unseen = wear.not_received(driver.get('replay'))
    missing = {item.get('device') for item in v._rows(v._dict(driver.get('replay')).get('no_position'))
               if isinstance(item, dict) and isinstance(item.get('device'), str)}
    for row in live.get('not_received', ()):
        if row['device'] in unseen:
            note = 'This tracker got no position in the replay. ' if row['device'] in missing else ''
            yield Finding(driver_sidecar.TITLE, note + driver_sidecar.unseen(row), 'Nothing to do.', target, row['device'], state=CLEAR)


def summarize(body, radio, optical, planes, driver, *, plain=False):
    """Keep source clocks independent. Never assign a whole-session pattern to a timed loss.

    The radio link test changes only the advice of a timed loss, never what the loss is said to be."""
    radio_devices, names = radio_link.fired(driver['replay']), mapped_names(optical.get('bases'), planes['pairs'])
    rows = [tracking('replay', driver['replay'], plain, radio_devices, names),
            tracking('current', log_stretch.while_worn(driver['current'], driver['replay']), plain, radio_devices, names),
            *radio_findings(driver['replay']),
            *jump_findings(driver['replay']),
            *plane_findings(planes), coverage(optical, has_sweeps=bool(planes['pairs']))]
    if note := radio_link.group_note(radio, driver['replay']):
        rows.insert(3, Finding(radio_link.GROUP_SOURCE, note, radio_link.GROUP_ADVICE, 'loss_map.html'))
    if not driver['current'] and driver_sidecar.usable(driver.get('while_recording')):
        del rows[1]  # what the driver did live is in this list, so it does not ask for a driver log
    if thinned := radio_link.log_note(radio):
        rows.append(Finding(radio_link.LOG_SOURCE, thinned[1], radio_link.LOG_ADVICE, 'loss_map.html', thinned[0]))
    for key in ('replay', 'current'):
        rows.extend(light_use(key, driver[key], plain, driver['replay']))
    rows.extend(while_recording(driver))
    previous = driver['previous']
    if previous and not previous['rejections']['counts_match']:
        rows.append(Finding('Previous log', 'The previous rejection count is incomplete.',
                            'Compare with the raw warning count.', 'driver_log.html#previous', state=UNKNOWN))
    rows.extend(origin_rows(driver, optical))
    if driver['current'] and (slow := driver['current']['slow_runframe']):
        rows.append(Finding('Live log', f"Across {len(slow)} slow RunFrame calls, the stock display driver took "
                            f"{sum(s['stock_display_ms'] for s in slow):g} of {sum(s['total_ms'] for s in slow):g} ms."
                            + beside_recording('current', driver['current'], [s['t'] for s in slow if s['t'] is not None],
                                               moments=True),
                            'Compare tracking transitions separately from display cost.', 'driver_log.html#current-slow-0'))
    if layout := tracker_health(body):
        rows.append(layout)
    wireless = v._named_wireless(radio, body, driver['replay'])
    readings = (v._dict(row) for row in v._dict(radio.get('devices')).values())
    if wireless.device or (not wireless.detail_only and any(
            loss_map.exchange_percentage(row) is not None or
            (driver['replay'] and loss_map.percentage(row.get('missing_pct')) is not None)
            for row in readings)):
        target = 'loss_map.html'
        if wireless.device:
            target += f"#wireless-{list(radio['devices']).index(wireless.device)}"
        state = {v.GOOD: CLEAR, v.UNKNOWN: UNKNOWN}.get(wireless.rating, FINDING)
        rows.append(Finding('Wireless', f'{wireless.rating}. {wireless.headline} {wireless.meaning}',
                            wireless.attempt, target, wireless.device, state))
    for device, entry in body['devices'].items():
        if entry.get('demo_control'):
            message = (f'Demo example. {rows[0].observation} The left foot ({device}) was tracked the whole time. '
                       'Compare both feet on Laser timing.')
            rows[0] = replace(rows[0], observation=message)
    rows.sort(key=lambda f: (FINDING, UNKNOWN, CLEAR).index(f.state))
    if plain:
        labels = {FINDING: 'Worth checking', UNKNOWN: "Can't tell from this recording", CLEAR: 'No issue detected'}
        rows = [replace(row, state=labels[row.state], observation=station_name(row.observation, names)
                        .replace('Insufficient evidence to count light', 'Too little data to count light')
                        .replace('sweeps seen', 'laser passes detected')) for row in rows]
    return [(row, *role(body, row.device)) if row.device else (row, '', None) for row in rows]


def load_summary(folder):
    return summarize(*load_reports(folder))


def index_header(body):
    session = ''
    if body.get('inputs') and not body.get('anonymized') and body.get('session_id'):
        session = f'<meta name="walkthrough-session-id" content="{escape(body["session_id"])}">'
    return (f'<!doctype html>\n<html lang="en"><head><meta charset="utf-8">{SCHEMA_TAG}{session}'
            '<meta name="viewport" content="width=device-width, initial-scale=1">\n<title>Walkthrough</title>')


def notices(driver, planes, optical, roles):
    warnings = []
    live = driver.get('while_recording')
    if driver_sidecar.failed(live):
        warnings.append(driver_sidecar.UNREADABLE)
    elif not driver.get('current') and not driver_sidecar.usable(live):
        warnings.append('No live driver log was included. Only replay tracking is shown.')
    if not planes.get('pairs'):
        warnings.append(LH2_REQUIRED)
    elif sum(not unused(base) for base in optical.get('bases', {}).values()) == 1:
        warnings.append('With one base station, all measured time counts as limited coverage.')
    if any((driver.get(k) or {}).get('rejections', {}).get('counts_match') is False
           for k in ('current', 'previous', 'replay')):
        warnings.append('Some driver events could not be counted. See the driver log.')
    warnings.extend(notice.text for notice in room_origin.notices(driver.get('room_origin'), origin_name(optical))
                    if notice.check)
    if roles is not None:
        if not role_map.usable(roles):
            warnings.append('Not enough data to show the body map.')
        elif any('Does not match' in line for line in role_map.checks(roles)):
            warnings.append('The body map totals disagree. Check the map before using these positions.')
    return warnings


def _intro(result, timeline, body, roles=None, wireless=None, picture=''):
    symbol, color = {v.GOOD: ('&#10003;', 'var(--lit)'), v.CHECK: ('&#9888;', 'var(--hot)'),
                     v.PROBLEM: ('&#10006;', '#e34545'), v.UNKNOWN: ('&minus;', 'var(--muted)')}[result.rating]
    facts = ''.join(f'<div><dt>{escape(key)}</dt><dd>{escape(value)}</dd></div>' for key, value in result.facts)
    who = ''
    if result.device:
        link = role(body, result.device)[1]
        check = f' <a href="{link}">Check tracker placement</a>' if link else ''
        if result.radio and wireless:
            check = f' <a href="{wireless}">Check wireless details</a>'
        label = f' &middot; {escape(result.placement)}' if result.placement else ''
        who = f'<p><strong>{escape(result.device)}</strong>{label}{check}</p>'
    actions = []
    if timeline and not result.live:
        link = f'#clip-{result.clip}' if result.clip else ''
        actions.append(f'<a href="timeline.html{link}">Show on timeline</a>')
    if result.spot:
        target = role_map.spot_id(roles, result.device, result.moment) if roles else None
        actions.append(f'<a href="role_map.html#{target or "role-" + escape(result.spot)}">See last known spot</a>')
    warning = f'<p class="warn">{escape(result.warning)}</p>' if result.warning else ''
    if result.left_out:
        warning += f'<p class="sub">{escape(result.left_out)} <a href="driver_log.html#worn">Show what was left out</a></p>'
    also = f'<p>{escape(result.also)}</p>' if result.also else ''
    return f"""<section class="answer">
<span class="badge" style="color:{color}">{symbol} {result.rating}</span> &nbsp; {'Live log' if result.live else 'Replay tracking'}
<h1>{escape(result.headline)}</h1>{also}{who}{picture}<dl>{facts}</dl>{warning}
<h2>What this means</h2><p>{escape(' '.join(filter(None, (result.meaning, result.source))))}</p>
<h2>What to try</h2><p>{escape(result.attempt)}</p><div class="actions">{''.join(actions)}</div></section>"""


def write_index(path, recording, note=None, recording_note=None):
    from .glossary import annotate, section

    reports, timeline = load_report_set(path.parent)
    layer = load_optional(path.parent, 'role_map')
    body, radio, optical, planes, driver = reports
    if recording_note is None and body.get('cut_off') is True:
        from .replay import CUT_OFF_NOTE

        recording_note = CUT_OFF_NOTE  # the report says it itself, also after anonymizing
    usable = layer if role_map.usable(layer) else None
    result = v.overview(body, driver, timeline, usable)
    names = list(radio.get('devices') or ())
    wireless = f'loss_map.html#wireless-{names.index(result.device)}' if result.device in names else None
    line = f'<p>{timeline_summary(timeline)}</p>' if timeline else ''
    if usable:
        line += f'<p>{escape(role_map.summary(usable))}</p>'
    absent = {'timeline.html': timeline is None, 'role_map.html': layer is None}
    links = ''.join(f'<li><a href="{name}">{title}</a></li>' for name, title in PAGES if not absent.get(name))
    warning = ''.join(f'<p class="warn">{escape(text)}</p>\n' for text in (note, recording_note) if text)
    warning += ''.join(f'<p class="warn">{escape(w)}</p>' for w in notices(driver, planes, optical, layer))
    rows, said = [], set()  # several devices can have the same thing to try
    for finding, device, role_link in summarize(*reports, plain=True):
        who = f'<a href="{role_link}">{escape(device)}</a>' if role_link else escape(device)
        heading = f'{who} &middot; ' if who else ''
        test = f'<p class="sub"><b>What to try</b> &middot; {escape(finding.test)}</p>' if finding.test not in said else ''
        said.add(finding.test)
        rows.append(f'<article><strong>{heading}{escape(finding.source)}</strong>'
                    f'<p>{escape(finding.observation)} <a href="{finding.target}">Show what happened</a></p>{test}'
                    f'<p class="status">{escape(finding.state)}</p></article>')
    tests = ''.join(f'<details><summary>{escape(name)}</summary><ol>'
                    + ''.join(f'<li>{escape(step)}</li>' for step in steps)
                    + '</ol></details>' for name, steps in v.TESTS.items())
    comparison = (escape(ANONYMOUS_COMPARISON) if body.get('anonymized') else
                  'Open each recording in Walkthrough and choose <strong>Did my change help?</strong> '
                  'on Home to add it to your private library.')
    page = f'''{index_header(reports[0])}<style>{STYLE}
a{{color:var(--blue)}}nav ul{{display:flex;flex-wrap:wrap;gap:8px 24px;padding:0;list-style:none}}
article{{display:flex;flex-direction:column;gap:6px;border-top:1px solid var(--line);padding:16px 0}}
article p{{margin:0}}.status{{order:-1;font-weight:650;color:var(--muted);font-size:.9rem}}
.warn{{color:var(--hot)}}strong{{font-size:1.13rem}}
.answer{{padding:clamp(16px,4vw,36px)}}h1{{font-size:clamp(26px,4vw,36px)}}h2{{font-size:1.2rem;margin-bottom:0}}
.answer p{{margin:6px 0 19px}}.badge,.actions a{{display:inline-block;font-weight:bold;border-radius:10px;
border:1px solid;padding:7px 14px}}.actions{{display:flex;gap:12px;flex-wrap:wrap}}.actions a{{text-decoration:none}}
.actions a:first-child{{background:var(--blue);color:var(--card)}}dl{{display:grid;gap:18px;background:var(--bg);
grid-template-columns:repeat(auto-fit,minmax(min(100%,210px),1fr));padding:18px;border-radius:12px}}
dt{{color:var(--muted)}}dd{{font-size:1.4rem;font-weight:600;margin:0}}main{{overflow-wrap:anywhere}}
#glossary dl{{display:block}}#glossary dt{{font-weight:bold}}#glossary dd{{font-size:1rem;margin:0 0 12px}}
</style></head><body><main><header><p class="sub">{escape(recording)}</p></header>
{annotate(_intro(result, timeline, body, usable, wireless, jump_verdict.picture(driver.get('replay'), result)))}{warning}
<nav aria-label="Analysis pages"><ul>{links}</ul></nav>
<details><summary>Try this test</summary>
<p>Keep the same trackers and room map. {comparison}</p>{tests}</details>
<details><summary>Details &middot; Other checks and recording information</summary>
{line}<p>Missing motion samples are gaps in movement data. Failed radio exchanges are reported by the receiver.
Neither count measures tracking interruptions.</p>{annotate(''.join(rows))}</details>
<details><summary>Expert &middot; Driver events and laser timing</summary>
<p>{CLOCKS} Check guessed placements against what you wore.</p>
<p><a href="driver_log.html">Driver log and precise times</a> &middot;
<a href="light_planes.html">Laser timing by device</a></p></details>'''
    page += f'{section(page)}</main></body></html>\n'
    write_page(path, page, reports[0].get('session_id', ''))
