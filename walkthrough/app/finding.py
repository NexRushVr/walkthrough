"""One answer, one picture and one next step for each detail page. Everything else stays under More detail."""

from collections import defaultdict
from dataclasses import dataclass, replace
import re
from time import monotonic
from typing import Callable

from imgui_bundle import IM_COL32, imgui

from walkthrough import body_names, jump_verdict, loss_clues, radio_link, verdicts as v, wear
from walkthrough.body_roles import places
from walkthrough.report import recording_time

from . import answers, battery, home, jump_pictures, moments, pictures, theme, tips


@dataclass(frozen=True)
class Action:
    label: str
    run: Callable
    enabled: bool = True
    keep: bool = False  # Stay beside the headline while More detail is open. Other actions are repeated there.


@dataclass(frozen=True)
class Finding:
    rating: str
    headline: str
    lines: tuple = ()
    actions: tuple = ()
    picture: Callable | None = None
    more: str = ''
    tag: str = ''
    notes: tuple = ()
    follow: bool = False  # The lines are live guidance, so they stay visible with More detail open.
    advice: str = ''  # What to try, below the lines.
    spare: tuple = ()  # (line, shorter line) in the order they give way when there is no room. More detail has them too.


def _expand(app, label, guide=None):
    def run():
        app.expanded.add(app.tab)
        app.guide = guide
        app.wake()
    return Action(label, run)


def _report(app, label, page):
    def run():
        app.open_report(page)
        app.wake()
    return Action(label, run)


def _clock(t):
    return recording_time(t, 2).removesuffix('.00')


def _spare(result):
    """What a card says shorter in a low window: where the body part comes from, then what the headline leaves out."""
    short = f'This is {result.device}.'
    return ((v.identity(result), short), (result.source, ''),
            (result.left_out, home.short_left(result.left_out, 'More detail')), (short, ''))


def _placements(app):
    """Each usable placement and the trackers that have it."""
    groups = defaultdict(list)
    for device, row in app.data.body['devices'].items():
        role, confirmed = v._role(row)
        if role and not row.get('not_received'):
            groups[role].append((device, confirmed))
    return groups


def _sides(role):
    """A placement without a side cannot choose one leg or arm."""
    return (role,) if role in pictures.JOINTS else ('left ' + role, 'right ' + role)


def loss_at(data, device, moment):
    """Match both parts of the selection. Two devices can lose tracking together."""
    if moment is None:
        return None
    return next((row for row in data.losses if row['device'] == device
                 and abs(v._time(row, data.replay) - moment) < .00001), None)


def focus_clue(app):
    kind = app.focus_evidence.get('kind') if app.focus_evidence else None
    lead = app.data.cards['Tracking']
    if (lead.clue and (app.focus_device, app.focus_time) == (lead.device, lead.moment)
            and kind in (None, lead.kind or 'loss')):
        return lead.clue, lead.attempt
    if kind in (None, 'loss') and (row := loss_at(app.data, app.focus_device, app.focus_time)):
        return loss_clues.text(row)
    if kind in (None, 'disconnect'):
        section = app.data.replay
        for event in v.disconnects(section):
            when = v._at(section, event)
            if when is not None and event['device'] == app.focus_device and abs(when - app.focus_time) < .00001:
                return loss_clues.group_text([event])


def _overview(app):
    data = app.data
    result = data.cards['Tracking']
    groups = _placements(app)
    marks = {side: 'guess' for role in groups for side in _sides(role)}
    callouts, notes, lines = (), [('Back view', home.MUTED)], []
    row = None if result.kind else loss_at(data, result.device, result.moment)
    if result.kind:
        for device in result.devices or (result.device,):
            role, confirmed = v._role(data.body['devices'].get(device))
            marks.update(dict.fromkeys(_sides(role) if role else (), 'bad'))
        if clock := moments.sentence(app, result.moment):
            lines.append(clock)
    elif row:
        role, confirmed = v._role(data.body['devices'].get(result.device))
        marks.update(dict.fromkeys(_sides(role) if role else (), 'bad'))  # The label names one moment, so mark one tracker.
        duration, when = row['duration_s'], _clock(result.moment)
        notes.append((f'At {when}', home.BLUE))
        clock = moments.sentence(app, result.moment)
        if len(data.losses) > 1:
            who = v._said(body_names.owners(data.body), [result.device])[0]
            lengths = [wear.lost_seconds(row) for row in data.losses]
            duration = wear.lost_seconds(row)
            which = 'longest' if None not in lengths and duration == max(lengths) else 'main one'
            length = f'{v.seconds(duration)} ' if duration is not None else ''
            part = wear.part(data.replay, row)
            told = (f'The {which} began at {when}, on {who}. {part}' if part else
                    f'The {which} was {length}at {when}, on {who}.'), clock
        else:
            told = (clock, f'Tracking returned at {_clock(result.moment + duration)}.' if duration is not None else '',
                    wear.part(data.replay, row))
        if line := ' '.join(filter(None, told)):
            lines.append(line)
        if role:
            sides = _sides(role)
            title = role.capitalize() if confirmed else body_names.possibly(role)
            callouts = ((sides[-1], title, result.device, pictures.RED),)
            if len(sides) > 1:
                notes.append(('Side unknown', home.INK))
        else:
            notes.append(('Placement unknown', home.INK))
    elif result.device and result.rating != v.GOOD:  # a device that disconnected, or one that the live log names
        role, confirmed = v._role(data.body['devices'].get(result.device))
        marks.update(dict.fromkeys(_sides(role) if role else (), 'bad'))
    action = (Action('Show on timeline', lambda: app.show_moment(result.device or None,
                                                                 result.moment if result.clip else None), keep=True)
              if data.activity and not result.live and (result.clip or result.kind != 'disconnect') else
              _report(app, 'Open full report', 'index.html'))
    jump = jump_pictures.row(data, result)
    # The picture has the ID next to the tracker that it marks.
    known = result.source if row else v.identity(result)
    named = re.split(r'(?<=[.]) ', result.meaning)[0] if result.live else ''  # only this sentence says which device it was
    copy = Action(answers.label(app), lambda: answers.copy(app), keep=True)
    meaning = result.clue or result.meaning
    return Finding(result.rating, result.headline, (*lines, meaning, *filter(None, (known, result.also, result.left_out))),
                   (action, copy),
                   jump_pictures.path(jump, _name(data, result.device)) if jump else pictures.figure(marks, callouts, notes),
                   'Tracker placement, tests and reports', advice=result.attempt,
                   spare=_spare(result) if result.clue else ((result.meaning, named), *_spare(result)))


def _name(data, device):
    role, confirmed = v._role(data.body['devices'].get(device))
    return f'Your {role}' if confirmed else body_names.possibly(role) if role else device


KINDS = {'tracking': 'tracked', 'lost': 'lost', 'coasting': 'coasting', 'disconnected': 'unknown', 'acquiring': 'unknown'}


def _spans(data, device, start, end):
    """What the replay knew about one tracker during this window. Unrecorded time stays unknown."""
    offset = data.replay.get('recording_offset_s')
    if not v._number(offset):
        return [(start, end, 'unknown')]
    state, since, spans = 'unknown', start, []
    for event in data.replay.get('timeline') or []:
        kind = KINDS.get(event.get('kind'))
        if event.get('device') != device or kind is None:
            continue
        if state == 'lost' and event['kind'] in ('coasting', 'acquiring'):
            continue  # Tracking has not returned yet.
        when = event['t'] + offset
        if when >= end:
            break
        if when > since and kind != state:
            spans.append((since, when, state))
            since = when
        state = kind
    return [*spans, (since, end, state)]


def _find_time(app):
    return (Action(moments.FIND + '...', lambda: moments.ask(app)),) if moments.can_find(app) else ()


def _timeline(app):
    from walkthrough import role_map
    from walkthrough.timeline_page import unplaced_warning

    data = app.data
    if not data.activity or not data.activity['duration_s']:
        return None
    duration = data.activity['duration_s']
    card, result, back = home.timeline_check(app), data.cards['Tracking'], ()
    if result.behind and (app.focus_device, app.focus_time) == result.second:  # chosen on Home, beside the headline
        lead, result = result, result.behind
        card = replace(card, rating=result.rating)
        if lead.clip:
            back = (Action('Show the disconnect' if lead.kind else 'Show the interruption',
                           lambda: app.show_moment(lead.device or None, lead.moment)),)
    checked = card.rating in (v.CHECK, v.PROBLEM)
    more = 'All clips, movement and timing'
    unplaced = data.activity.get('unplaced_problems')
    notes = ((theme.WARN, unplaced_warning(unplaced)),) if unplaced else ()
    row = None if result.kind else loss_at(data, result.device, result.moment)
    left = (card.left_out,) if card.left_out else ()
    spare = (*_spare(result), (card.left_out, home.short_left(card.left_out, 'More detail')))
    marked = [e for clip in data.activity['clips'] for e in clip['evidence']]
    events = [(e['start_s'], e['end_s'], e['kind'] == 'loss') for e in marked if not e.get('not_worn')]
    note = (f'{len(events)} marked {"event" if len(events) == 1 else "events"}' if events else
            'Nothing marked while worn' if marked else 'Nothing marked')
    if checked and result.clip and result.kind == 'disconnect':
        # The mark of a disconnect is one moment. The picture shows how long the device was away.
        away = [v.away_s(data.replay, event) for event in v.together(data.replay, duration)]
        gone = [(e['start_s'], e['end_s'], e['kind'] == 'loss') for e in marked if not e.get('not_worn')
                and e['kind'] != 'disconnect'] + [(result.moment, min(duration, result.moment + max(away)), True)]
        return Finding(card.rating, result.headline,
                       (*filter(None, (moments.sentence(app, result.moment), result.clue, v.identity(result))),
                        card.headline.partition(' See ')[0], *left),
                       (_expand(app, 'Show all clips'), *_find_time(app)), pictures.strip(duration, gone, note), more,
                       notes=notes, spare=spare, advice=result.attempt if result.clue else '')
    if checked and result.clip and (found := jump_verdict.shown_row(data.replay, result)):
        jump, before = jump_pictures.row(data, result), ''
        picture = pictures.strip(duration, events, note)
        if result.kind == 'jump':
            before = jump_verdict.before(found)
            if jump:
                picture = jump_pictures.travel(jump, _name(data, result.device),
                                               jump_verdict.froze_before(jump, jump['largest_jumps'][0]))
        return Finding(card.rating, jump_verdict.marked(result, found, data.body),
                       (*filter(None, (moments.sentence(app, result.moment), before, v.identity(result))),
                        card.headline.partition(' See ')[0], *left),
                       (_expand(app, 'Show all clips'), *back, *_find_time(app)), picture, more, notes=notes, spare=spare)
    if row is None or not checked:
        advice = (card.attempt,) if card.rating == v.UNKNOWN else ()
        return Finding(card.rating, card.headline, (card.meaning, *advice, *filter(None, (v.identity(card),)), *left),
                       (_expand(app, 'Show the recording'), *_find_time(app)),
                       pictures.strip(duration, events, note) if card.rating != v.UNKNOWN else None, more, notes=notes)
    length, lost = row['duration_s'], result.moment
    back = lost + length if length is not None else None
    reach = min(15., max(.5, length or 4.))
    start, end = max(0., lost - reach), (lost if back is None else back) + reach
    # A replay can run slightly past the recording, but the gap itself must stay in view.
    end = max(min(end, duration), lost + .5 if back is None else back)
    role, confirmed = v._role(data.body['devices'].get(result.device))
    who = body_names.owners(data.body).get(result.device, result.device)
    headline = f'{who} lost tracking ' + (f'at {_clock(lost)}.' if back is None else f'from {_clock(lost)} to {_clock(back)}.')
    rows = [(role.capitalize() if confirmed else result.device, _spans(data, result.device, start, end))]
    lines = list(filter(None, (moments.sentence(app, lost),
                               "The recording doesn't show when tracking returned." if back is None else '')))
    if part := wear.part(data.replay, row):
        lines.append(part)
    if result.clue:
        lines.append(result.clue)
    side, _, part = role.partition(' ')
    other = {'left': 'right ', 'right': 'left '}.get(side, '') + part
    match = _placements(app).get(other, []) if part else []
    if len(match) == 1:
        device, sure = match[0]
        spans = _spans(data, device, start, end)
        rows.append((other.capitalize() if sure else device, spans))
        if back is not None and all(kind == 'tracked' for a, b, kind in spans if a < back and b > lost):
            lines.append(f'{f"Your {other}" if sure else device} stayed tracked throughout the gap.')
    lines.extend((card.headline.partition(' See ')[0], *left))
    if data.roles and role_map.find_spot(data.placed, result.device, lost):
        action = Action('See last known spot', lambda: app.show_spot(result.device, lost))
    else:
        action = _expand(app, 'Show all clips')
    return Finding(card.rating, headline, tuple(lines), (action, *_find_time(app)),
                   pictures.gap(rows, start, end, [lost] if back is None else [lost, back],
                                'Return not recorded' if back is None else v.seconds(length)), more, notes=notes,
                   advice=result.attempt if result.clue else '', spare=spare)


def _floor(data):
    """Stations that the recording saw, or every mapped one when it has no Lighthouse 2.0 light."""
    bases = data.coverage['bases']
    used = any(base['active_s'] for base in bases.values())
    rows = [(i, str(base['channel'] or ''), (base['base_xyz_m'][0], base['base_xyz_m'][2]), base)
            for i, base in enumerate(bases.values()) if base['base_xyz_m'] and (base['active_s'] or not used)]
    return rows, used


def _trusted_room(app):
    return not app.result.room_note and not app.data.body.get('inputs', {}).get('current_room')


def _origin_notes(data):
    """What is worth checking about the room origin, as lines under the card. The steps are in More detail."""
    from walkthrough import room_origin
    from walkthrough.findings import origin_name

    return tuple((theme.WARN, notice.text) for notice in room_origin.notices(data.origin, origin_name(data.coverage))
                 if notice.check)


def _room(app):
    data = app.data
    result = data.cards['Room coverage']
    more = 'All stations, coverage, tests and 3D'
    rows, used = _floor(data)
    trusted = _trusted_room(app)
    check = app.station_check
    origin = _origin_notes(data)
    if check and not check.moved:
        origin = ((theme.WARN if check.problem else SOFT, check.summary), *origin)
    if check and check.moved:
        lead = max(check.moved, key=lambda station: station.cm).channel
        picture = pictures.plan([(name, p) for _, name, p, _ in rows], lead=lead, color=pictures.AMBER,
                                notes=(('Moved', pictures.AMBER, True), ('Top view', home.INK, False))
                                ) if trusted and any(lead == name for _, name, _, _ in rows) else None
        return Finding(v.CHECK, check.summary, tuple(station.text() for station in check.moved),
                       (_expand(app, 'What to do'),), picture, more, notes=origin)
    offered = app.can_check_stations and not check and not app.too_few_stations
    move = (Action('Did a station move?', app.check_stations, not app.busy),) if offered else ()
    if result.rating not in (v.CHECK, v.PROBLEM) or not trusted:
        notes = [('Top view', home.MUTED, False)]
        if not used:
            notes[:0] = [('No light', home.INK, True), ('measured', home.INK, True)]  # too wide for one line beside the map
        return Finding(result.rating, result.headline, (result.meaning,), (_expand(app, 'Show all stations'), *move),
                       pictures.plan([(name, p) for _, name, p, _ in rows], notes=notes) if rows and trusted else None, more,
                       notes=origin)
    index = data.ranked_stations[0][1]
    picture = None
    if row := next((row for row in rows if row[0] == index), None):
        dark = result.rating == v.PROBLEM
        spot = next((b['xyz_m'] for b in row[3]['blockers'] if b['confidence'] == 'probable'), None) if not dark else None
        color = pictures.RED if dark else pictures.AMBER
        title = ('No light',) if dark else ('Possible', 'blockage') if spot else ('Limited light',)
        picture = pictures.plan([(name, p) for _, name, p, _ in rows], lead=row[1], color=color,
                                cone=(spot[0], spot[2]) if spot else None,
                                notes=(*((line, color, True) for line in title), ('Top view', home.INK, False),
                                       ('While worn' if data.coverage.get('worn_only') else 'Whole recording',
                                        home.MUTED, False)))
    return Finding(result.rating, result.headline, (result.meaning, 'This check cannot explain an interruption.'),
                   (_report(app, 'Show area', f'occlusion_map.html#station-{index}'),
                    _report(app, 'Open 3D room', 'room3d.html#coverage'), *move), picture, more, notes=origin)


def _trackers(app):
    from .sessions import _can_save

    result = app.data.cards['Trackers']
    groups = _placements(app)
    marks, callouts, named = {}, [], set()
    for role, group in sorted(groups.items(), key=lambda item: item[0] in pictures.JOINTS):
        kind = 'warn' if len(group) > places(role) else 'good' if all(sure for _, sure in group) else 'guess'
        marks.update({side: kind for side in _sides(role)})
    # Name shared placements first, then trackers from the feet up. The headset and the controllers need no name.
    # One label fits on each side of the figure.
    def first(item):
        role = _sides(item[0])[-1]
        return len(item[1]) <= places(item[0]), role in ('head', 'left hand', 'right hand'), -pictures.JOINTS[role][1]

    for role, group in sorted(groups.items(), key=first):
        side = 'left' if role.startswith('left') else 'right'
        shared = len(group) > places(role)
        if side not in named and (shared or len(group) == 1 and group[0][1]):
            named.add(side)
            callouts.append((_sides(role)[-1], role.capitalize(), f'{len(group)} trackers' if shared else group[0][0],
                             pictures.AMBER if shared else pictures.GREEN))
    notes = [('Back view', home.MUTED)]
    if 'good' in marks.values():
        recognized = any(map(body_names.part, app.data.body['devices'].values()))
        notes.append(('Check: known part' if recognized else 'Check: confirmed', home.MUTED))
    if 'guess' in marks.values():
        notes.append(('Ring: estimate', home.MUTED))
    # A unit whose stored sensor layout differs is said here too, so nobody has to open More detail to learn it.
    layout = app.data.health[0]
    charge, low = battery.offer(app)
    review, lines, extra = _expand(app, 'Review placements'), (result.meaning,), ()
    if result.rating == v.UNKNOWN and _can_save(app):
        lines += (home.PLACEMENT_HELP,)
    actions = (review,)
    if layout.rating == v.CHECK:
        actions = (review, Action('See tracker health', lambda: app.navigate('Tracker health')))
        if result.standing:  # The layout is the headline. The placements are the last line, with what to do about them.
            own = 'It stores a different sensor layout. ' if result.device else ''
            placed = v.trackers(app.data.body)
            todo = placed.rating != v.GOOD or any(map(v.not_worn, app.data.body['devices'].values()))
            lines = (own + 'Tracker health shows the numbers and a test to try.',
                     f'{placed.headline} {placed.meaning}' if todo else placed.headline)
            actions = actions[::-1]
        else:
            extra = ((theme.WARN, layout.headline),)
    return Finding(result.rating, result.headline, lines, (*actions, *charge),
                   pictures.figure(marks, callouts, notes) if groups else None, 'All devices, placement and motion',
                   notes=(*extra, *low))


def _signal(row):
    """Place the mean receiver reading on a fixed display scale from -100 to -30 dBm. Never infer it from losses."""
    readings = [v._rows(v._dict(w).get('rssi_dbm')) for w in v._rows(v._dict(row.get('radio_exchange')).get('windows'))]
    values = [pair[0] for pair in readings if pair and v._number(pair[0])]
    return min(1., max(0., (sum(values)/len(values) + 100) / 70)) if values else None


def _wireless(app):
    data = app.data
    result = data.cards['Wireless']
    if not data.wireless_names:
        return None
    device = result.device or data.wireless_names[data.default_wireless]
    lines = (result.meaning,) if result.attempt == 'No change needed.' else (result.meaning, result.attempt)
    lines = (*lines, *filter(None, (result.source,)))  # the picture has the ID
    row = data.radio['devices'][device]
    if result.kind == 'gap' or result.rating == v.UNKNOWN and row.get('receiver_kind') != radio_link.DOORMAN:
        picture = None
    elif result.kind == 'motion':
        picture = pictures.signal(device, None, missing=radio_link.rows(data.replay)[device]['active_missing_pct'])
    else:
        picture = pictures.signal(device, _signal(row))
    return Finding(result.rating, result.headline, lines, (_expand(app, 'Show radio test', 'Wireless'),),
                   picture, 'All devices, motion samples and history')


def _reflections(app):
    data = app.data
    result = data.cards['Reflections']
    more = 'Surface checks, alignment and files'
    rows, _ = _floor(data)
    if not _trusted_room(app):
        pick = Action('Open recording', app.pick_recording, not app.busy and app.dialog is None)
        return Finding(result.rating, result.headline, (result.meaning, result.attempt), (pick,), None, more)
    if result.rating == v.UNKNOWN or not rows:
        pick = Action('Choose reflections file', app.pick_reflections, not app.busy and app.dialog is None)
        return Finding(result.rating, result.headline, (result.meaning, 'Choose a file made for this room, then reopen the recording.',
                                                        'You can skip this optional check.'),
                       (pick,), None, more)
    lead, notes = None, [('Top view', home.MUTED, False)]
    points = data.hits if result.rating != v.GOOD else []
    if points:
        x, z = (sum(p[j] for p in points)/len(points) for j in (0, 1))
        lead = min(rows, key=lambda row: (row[2][0]-x)**2 + (row[2][1]-z)**2)[1]
        notes = [(f'{len(points)} possible', pictures.AMBER, True),
                 ('bounce' if len(points) == 1 else 'bounces', pictures.AMBER, True),
                 *([('Closest:', home.INK, False), (f'Base station {lead}', home.INK, False)] if lead else []), *notes]
    return Finding(result.rating, result.headline, (result.meaning,),
                   (_report(app, 'See points in 3D' if points else 'Open 3D view', 'room3d.html#reflections'),),
                   pictures.plan([(name, p) for _, name, p, _ in rows], lead=lead or None, points=points, notes=notes), more)


def _history(app):
    from . import radio

    state = app.radio
    view = state.view
    ready = not app.busy and app.dialog is None and state.loading is None
    imports = Action('Import readings', lambda: radio.pick_import(app), ready)
    update = Action('Update from openhouse logs', lambda: radio.update(app), ready)
    watching = (Action('Stop watching', lambda: radio.toggle_watch(app)),) if state.watch is not None else ()
    notes = ((theme.BAD, state.error),) if state.error else ()
    notes += tuple((SOFT, line) for line in (view.lines[:3] if view else ()))
    if watching:
        notes += ((theme.GOOD, 'Watching for new receiver readings while Walkthrough is open.'),)
    more = 'All channels, readings, receivers and settings'
    if view is None or not view.events:
        loading = state.loading is not None or app.busy and app.worker_area == 'radio' and view is None
        lines = 'Read the openhouse logs on this PC, or import saved logs and channel scans.',
        if loading:
            headline, lines = 'Loading radio history...', ()
        elif state.saved_note or state.error:
            headline = 'Your radio charts are not ready.'
            lines = (state.saved_note,) if state.saved_note and not state.error else ()
        else:
            headline = 'No radio history yet.'
        return Finding(v.UNKNOWN, headline, lines, (*watching, update, imports), None, more,
                       'Loading' if loading else '', notes)
    scanners = sorted(view.ambient)
    if not scanners or view.clock and not state.ambient:
        names = view.receivers
        key = 'timeline_interpretations' if state.timeline else 'interpretations'
        lines = view.summary.get(key, {}).get(names[min(state.receiver, len(names)-1)], ()) if names else ()
        return Finding(v.UNKNOWN, 'Your radio history is ready.', tuple(lines[:2]),
                       (*watching, _expand(app, 'Show readings'), update), None, more, 'Saved readings', notes)
    supported, rise, values, ticks, span, spike = view.ambient[scanners[min(state.scanner, len(scanners)-1)]].trace
    if not any(value is not None for value in values):
        headline, lines, rating = 'No scan readings in this period.', (), v.UNKNOWN
    elif rise:
        headline, rating = f'Some channels got noisier {span}.', v.CHECK
        lines = ("This compares each channel with its usual level on this receiver.",)
    elif spike:
        headline, rating, supported = 'A few scans were noisier than usual.', v.UNKNOWN, False
        lines = ('Too few scans cover that time to be sure.',)
    else:
        headline, rating = 'No channel got much noisier than usual.', v.GOOD if supported else v.UNKNOWN
        lines = ('Short bursts between scans can be missed.',)
        if app.anonymize:  # Half-day averages flatten a rise of a few minutes.
            rating = v.UNKNOWN
            lines = ('Anonymous mode shows half-day averages, so it can hide a short rise.',)
    if not supported:
        lines += ('Readings are sparse. Import more scans to check again.',)
    return Finding(rating, headline, lines, (*watching, imports, _expand(app, 'Show all channels')),
                   pictures.noise(values, rise, ticks), more, '' if supported else 'Limited data', notes)


def _compare(app):
    from . import sessions

    if app.anonymize:
        return None
    panel = sessions._panel(app)
    count = len(panel.links)
    if count > 1:
        return None  # The comparison itself is the page.
    ready = not app.busy and app.dialog is None
    add = (Action('Add open recording to library', lambda: sessions.save_open(app), ready),) if sessions._can_save(app) else ()
    pick = Action('Open a recording', app.pick_recording, ready)
    library = () if panel.entries else ('Saved some already? Open your library.',)
    return Finding(v.UNKNOWN, 'You need one more recording to compare.' if count else
                   'You need two recordings to compare tracking.',
                   ('Repeat the same moves for at least a minute each time. Change one thing.', *library),
                   (*((pick, *add) if count else (*add, pick)),
                    Action('Open my library', lambda: sessions._refresh(app), ready)),
                   pictures.slots(count), 'Recording library and folders', '1 of 2 ready' if count else 'Get started',
                   ((theme.WARN, panel.notice),) if panel.notice else ())


def _check_picture(result):
    def draw_check(draw, x, y, w, h, k):
        import math

        pictures.frame(draw, x, y, w, h, k)
        cx, cy = x+w/2, y+h/2
        radius = min(w, h)*.35
        kind = result['kind']
        ink = {'ready': pictures.GREEN, 'fix': pictures.AMBER}.get(kind, home.BLUE)
        for i in range(20):
            angle = math.pi*i/10
            center = cx+radius*math.sin(angle), cy-radius*math.cos(angle)
            draw.add_circle_filled(center, radius*.05, ink if i < 20-result['remaining'] else home.LINE)
        if kind in ('ready', 'fix'):
            pictures.mark(draw, cx, cy, 'good' if kind == 'ready' else 'warn', radius*.035)
        else:
            text = f"{result['remaining']} s" if result['remaining'] else 'Waiting'
            pictures.label(draw, cx, cy-theme.emphasis().font_size/2, text, ink, big=True, anchor=.5)
    return draw_check


def _live(app):
    overlay = app.overlay
    state = overlay.status['state']
    stop = Action('Stop', overlay.request_stop, keep=True)
    copy = Action('Copy OBS address', overlay.copy_address, bool(overlay.url))
    floor = Action('Recalibrate floor', overlay.recalibrate, keep=True)
    check = Action('Check before stream', overlay.check, bool(overlay.url), keep=True)
    dock = Action('Copy private dock', lambda: overlay.copy_address(dock=True), bool(overlay.url))
    result = overlay.status.get('check')
    picture = None
    rating, lines, actions, tag = v.UNKNOWN, (), (), state
    if overlay.stopper is not None:
        headline = 'Your overlay is stopping.'
    elif not overlay.child:
        headline = 'Your overlay is off.'
        lines = ('Start SteamVR with openhouse first. The 20-second check starts the overlay too.',)
        actions = (check, Action('Start (live)', overlay.start, bool(overlay.url), keep=True),
                   Action('Start demo (no trackers needed)', lambda: overlay.start(demo=True), bool(overlay.url),
                          keep=True))
    elif result:
        kind = result['kind']
        rating = {'ready': v.GOOD, 'fix': v.CHECK}.get(kind, v.UNKNOWN)
        headline, lines = result['title'], tuple(result['lines'])
        tag = f"{result['remaining']} s" if result['remaining'] else 'Stream check'
        actions = (stop, dock) if kind == 'running' else (
            Action('Check again', overlay.check, keep=True), stop, dock, floor)
        picture = _check_picture(result)
    elif state == 'LIVE':
        status = overlay.status
        rating, headline = v.GOOD, 'Your overlay is live.'
        hint = ('Missing for floor fit: ' + ', '.join(status['missing']) + '.' if status['missing'] else
                status.get('guidance') or ('Floor fitted. Lift a knee to check the preview.' if status['calibrated'] else
                                           'Stand still with both feet flat until the floor fit is ready.'))
        lines = (f'{status["trackers"]} trackers, {status["stations"]} base stations.', hint)
        actions = check, stop, copy, floor
    elif state == 'Demo':
        rating, headline = v.GOOD, 'Your overlay is showing the demo.'
        lines = ('This is sample movement. Stop the demo before starting live.',)
        actions = Action('Open preview in browser', overlay.preview), stop, copy, floor
    elif state == 'Paused':
        rating, headline = v.CHECK, 'Your overlay lost its connection.'
        lines, actions = ('It reconnects when tracking data returns.',), (stop, copy, floor)
    elif state == 'Waiting for openhouse':
        rating, tag, headline = v.CHECK, 'Waiting', 'Your overlay is waiting for tracking data.'
        lines, actions = ('Start SteamVR with openhouse.',), (stop, copy, floor)
    elif state == 'Starting':
        headline, actions = 'Your overlay is starting.', (stop,)
    else:
        rating, headline, actions = v.PROBLEM, 'The overlay did not stop.', (stop,)
    notes = ((theme.WARN, overlay.notice),) if overlay.notice else ()
    if monotonic() < overlay.copied_until:
        message = ('Copied. Paste it in OBS under Docks > Custom Browser Docks.' if overlay.copied_dock else
                   'Copied. Paste it into a Browser source in OBS.')
        notes += ((theme.GOOD, message),)
    options = overlay.options
    return Finding(rating, headline, lines, actions,
                   picture or pictures.scene(options.layout, options.rotate, 'Bottom right' if options.layout == 'corner' else 'Portrait'),
                   'Layout, motion and OBS setup', tag, notes, follow=bool(overlay.child))


def _version(app):
    from . import try_version

    return try_version.card(app)


SOFT = (.69, .75, .84, 1.)
PAGES = {'Overview': _overview, 'Another version': _version, 'Timeline': _timeline, 'Base stations': _room, 'Body': _trackers,
         battery.ROUTE: battery.find,
         'Wireless loss': _wireless, 'Reflections': _reflections, 'Radio over time': _history,
         'Sessions': _compare, 'Live overlay': _live}
NO_RECORDING = ('Radio over time', 'Sessions', 'Live overlay')


def find(app):
    """The card for this page, or None when the plain page works better."""
    from .sessions import pending_placements

    if app.tab not in PAGES:
        return None
    space = imgui.get_content_region_avail()
    k = theme.scale()
    if space.x < 430*k or space.y < 300*k:
        return None  # Small windows keep the controls and go without the picture.
    if app.tab not in NO_RECORDING and (app.data is None or pending_placements(app)):
        return None
    found = PAGES[app.tab](app)
    if app.tab == 'Live overlay' and space.x < 700*k and space.y < 620*k:
        return replace(found, picture=None)
    return found


def _joined(text):
    """No line ends between 23 and cm. For measuring and for drawing, or the lines below lie on top of the headline."""
    return re.sub(r'(?<=\d) (?=cm\b)', '\u00a0', text)


def _height(text, font, width):
    text = _joined(text)
    imgui.push_font(font)
    height = imgui.calc_text_size(text, wrap_width=tips.whole(text, width)).y
    imgui.pop_font()
    return height


def _text(text, font, color, width):
    text = _joined(text)
    imgui.push_style_color(imgui.Col_.text, color)
    imgui.push_font(font)
    imgui.push_text_wrap_pos(imgui.get_cursor_pos_x() + tips.whole(text, width) + 1)
    tips.text(text)
    imgui.pop_text_wrap_pos()
    imgui.pop_font()
    imgui.pop_style_color()


def _buttons(actions, width, k):
    """Wrap the buttons into rows before drawing, so the card knows its height."""
    rows, used = [], 0
    for action in actions:
        size = min(width, imgui.calc_text_size(action.label).x + (36 if rows else 76)*k)
        if not rows or used + size > width:
            rows.append([])
            used = 0
        rows[-1].append((action, size))
        used += size + 10*k
    return rows


def _press(action, size, height, primary, k):
    if primary:
        imgui.push_style_color(imgui.Col_.button, (.53, .74, 1., 1.))
        imgui.push_style_color(imgui.Col_.button_hovered, (.65, .81, 1., 1.))
        imgui.push_style_color(imgui.Col_.button_active, (.46, .67, .94, 1.))
        imgui.push_style_color(imgui.Col_.text, (.04, .08, .14, 1.))
        imgui.push_style_var(imgui.StyleVar_.button_text_align, (.28, .5))
    imgui.begin_disabled(not action.enabled)
    pressed = tips.button(action.label, (size, height))
    imgui.end_disabled()
    if primary:
        imgui.pop_style_var()
        imgui.pop_style_color(4)
        low, high = imgui.get_item_rect_min(), imgui.get_item_rect_max()
        home.icon('arrow', imgui.get_window_draw_list(), high.x - 24*k, (low.y+high.y)/2, 16*k, IM_COL32(10, 20, 36, 255))
    return pressed and action.enabled


def _summary(app, found):
    """With More detail open, keep the answer in one slim row."""
    k = theme.scale()
    width = imgui.get_content_region_avail().x
    x, y = imgui.get_cursor_screen_pos()
    draw = imgui.get_window_draw_list()
    font = theme.emphasis()
    inside = home.badge_width(found.rating, found.tag) + 28*k
    room = width - inside - 14*k
    text = _height(found.headline, font, room)
    height = max(40*k, text) + 18*k
    draw.add_rect_filled((x, y), (x+width, y+height), IM_COL32(29, 32, 41, 255), 12*k)
    home.badge(draw, found.rating, x + 12*k, y + height/2, label=found.tag)
    imgui.set_cursor_screen_pos((x + inside, y + (height-text)/2))
    _text(found.headline, font, home.INK, room)
    imgui.set_cursor_screen_pos((x, y))
    imgui.dummy((width, height))
    if found.follow:
        for line in found.lines:
            tips.text(line)
    pressed = None
    for i, action in enumerate(action for action in found.actions if action.keep):
        if i:
            theme.continue_row(action.label, button=True)
        imgui.begin_disabled(not action.enabled)
        if tips.button(action.label):
            pressed = action
        imgui.end_disabled()
    return pressed


def _versions(found):
    """The card's lines, from all of them to the fewest. The spare ones give way first, then the end of the advice."""
    lines = list(found.lines)
    advice = 'What to try: ' + found.advice if found.advice else ''
    yield *lines, advice
    for line, shorter in found.spare:
        if line and line in lines:
            lines[lines.index(line)] = shorter
            yield *lines, advice
    sentences = re.split(r'(?<=[.!?]) ', advice)
    for n in range(len(sentences) - 1, 0, -1):
        yield *lines, ' '.join(sentences[:n])


def _below(app, found, width):
    """The height that the notes under the card take."""
    from .panels import PICK_ROOM, overview_lines

    notes = [*found.notes, *(overview_lines(app, brief=True) if app.tab == 'Overview' else ())]
    return sum(imgui.get_style().item_spacing.y + (
        imgui.get_frame_height() if note == PICK_ROOM else imgui.calc_text_size(note, wrap_width=width).y) for _, note in notes)


def _fit(found, column, room, k, snug):
    """As much of the card as there is room for: the texts, the rows of buttons and the height."""
    title, line, end = (10*k, 6*k, 14*k) if snug else (18*k, 10*k, 22*k)
    rows = _buttons(found.actions, column, k)
    for lines in _versions(found):
        parts = [(found.headline, theme.emphasis(column >= 330*k and not snug), home.INK, title),
                 *((text, imgui.get_font(), IM_COL32(204, 214, 231, 255), line) for text in lines if text)]
        content = 40*k + sum(gap + _height(text, face, column) for text, face, _, gap in parts)
        if rows:
            content += end + len(rows)*46*k + (len(rows)-1)*10*k
        if content <= room:
            break
    return parts, rows, content


def _card(app, found):
    k = theme.scale()
    space = imgui.get_content_region_avail()
    width = space.x
    x, y = imgui.get_cursor_screen_pos()
    # Fill a tall window like a page, but keep the notes and More detail in view.
    tall = space.y - 80*k - _below(app, found, width)
    side, low = 28*k, 14*k
    wide = found.picture is not None and width >= 700*k
    below = 254*k if found.picture and not wide else 0
    # In a low window the air around the text goes first and the picture last, so that the buttons stay in view.
    tries = [(False, pad, tall - 2*pad) for pad in (side, low)]
    if wide:
        tries = [(True, pad, max(min(tall - 2*pad, 520*k), 240*k)) for pad in (side, low)] + tries
    elif below:  # it can stay below the buttons
        tries = [(False, side, tall - 2*side - below), *((False, pad, space.y - pad - 6*k) for pad in (side, low))]
    for wide, pad, room in tries:
        column = width*.5 - side*1.5 if wide else width - 2*side
        parts, rows, content = _fit(found, column, room, k, snug=pad < side)
        if content <= room:
            break
    inner = max(content, room) if wide else content
    height = inner + 2*pad + below
    draw = imgui.get_window_draw_list()
    draw.add_rect_filled((x, y), (x+width, y+height), IM_COL32(29, 32, 41, 255), 16*k)
    draw.add_rect((x, y), (x+width, y+height), home.LINE, 16*k, thickness=1.4*k)
    top = y + pad + (inner-content)/2
    home.badge(draw, found.rating, x+side, top + 20*k, label=found.tag)
    top += 40*k
    for text, face, color, gap in parts:
        top += gap
        imgui.set_cursor_screen_pos((x+side, top))
        _text(text, face, color, column)
        top += _height(text, face, column)
    top += 14*k if pad < side else 22*k
    pressed = None
    for i, row in enumerate(rows):
        left = x + side
        for j, (action, size) in enumerate(row):
            imgui.set_cursor_screen_pos((left, top))
            if _press(action, size, 46*k, not (i or j), k):
                pressed = action
            left += size + 10*k
        top += 56*k
    if wide:
        left = x + width*.5 + side*.2
        found.picture(draw, left, y + pad*.8, x + width - side*.8 - left, height - pad*1.6, k)
    elif below:
        found.picture(draw, x+side, y + height - pad - 236*k, width - 2*side, 236*k, k)
    imgui.set_cursor_screen_pos((x, y))
    imgui.dummy((width, height))
    return pressed


def _more(app, found, expanded):
    k = theme.scale()
    x, y = imgui.get_cursor_screen_pos()
    width, height = imgui.get_content_region_avail().x, 50*k
    clicked, active = home._button('More detail', width, height, True)
    draw = imgui.get_window_draw_list()
    draw.add_rect_filled((x, y), (x+width, y+height), IM_COL32(28, 35, 48, 255), 12*k)
    draw.add_rect((x, y), (x+width, y+height), home.BLUE if active else home.LINE, 12*k)
    a, b, r = x + 24*k, y + height/2, 6*k
    chevron = [(a-r, b-r/2), (a, b+r/2), (a+r, b-r/2)] if expanded else [(a-r/2, b-r), (a+r/2, b), (a-r/2, b+r)]
    draw.add_polyline(chevron, home.BLUE, 0, 2.4*k)
    font = theme.emphasis()
    pictures.label(draw, x + 44*k, b - font.font_size/2, 'More detail', big=True)
    left = 68*k + home._width('More detail', font)
    if width - left > 140*k:
        pictures.label(draw, x + left, b - imgui.get_font_size()/2, found.more, home.MUTED, width=width - left - 16*k)
    if clicked:
        (app.expanded.discard if expanded else app.expanded.add)(app.tab)
        app.guide = None
        app.wake()


def draw(app, found, details):
    """Draw the finding and, when open, the full page below it."""
    from walkthrough import recalibration
    from .panels import overview_notes

    tab = app.tab
    expanded = tab in app.expanded
    imgui.push_id('finding')
    try:
        if tab == 'Overview' and (note := recalibration.before(app.data)):
            tips.colored(theme.ACCENT, note)
        if tab == 'Timeline' and not expanded and (note := recalibration.label(app.data.activity)):
            tips.colored(theme.ACCENT, note)
        pressed = (_summary if expanded else _card)(app, found)
        for color, text in found.notes:
            if not (expanded and color is SOFT):  # the open page says these itself
                tips.colored(color, text)
        if tab == 'Overview':
            overview_notes(app, brief=True)
        _more(app, found, expanded)
    finally:
        imgui.pop_id()
    if pressed:
        pressed.run()
    if expanded and app.tab == tab:
        imgui.spacing()
        details()
