"""Render a completed Walkthrough report in the desktop tabs."""

from dataclasses import dataclass, field, replace
from functools import cached_property
import json

from imgui_bundle import IM_COL32, imgui, implot
import numpy as np

from walkthrough import body_names, loss_map, model_scale, radio_link, recalibration, replay, tool_identity
from walkthrough.report import check_report, mapped_names, pct, recording_time, station_name, unused, validated_reports

from . import (answers, battery, finding, home, live, moments, radio as radio_over_time, theme, tips, tracker_map, try_version,
               view3d, watch)
from .textures import Image


ACTIVITY_COLORS = {
    'still': bytes((66, 78, 91, 255)),
    'light': bytes((87, 191, 132, 255)),
    'active': bytes((110, 168, 255, 255)),
    'fast': bytes((255, 145, 60, 255)),
    'unknown': bytes((160, 160, 160, 255)),
}


def activity_image(devices):
    """One row per device, one texel per second including the partial last second."""
    width = len(next(iter(devices.values()))['bins'])
    pixels = b''.join(ACTIVITY_COLORS[b['activity']] for row in devices.values() for b in row['bins'])
    if not width or any(len(row['bins']) != width for row in devices.values()):
        raise ValueError('Inconsistent Timeline bins.')
    return Image(width, len(devices), pixels)


def room_summary(path):
    """The standalone viewer reads geometry from disk. Keep only the desktop fields."""
    from walkthrough.anonymize import ROOM_DATA

    embedded = ROOM_DATA.search(path.read_text(encoding='utf-8'))
    if embedded is None:
        raise ValueError('The 3D report is missing its room data.')
    room = check_report(json.loads(embedded[2]))
    reflections = room['reflections']
    summary = dict(duration=room['duration'], path_count=len(room['paths']),
                   path_ids=[p['id'] for p in room['paths']],
                   empty_paths={p['id'] for p in room['paths'] if not p['samples']},
                   bases={key: dict(position=base['position']) for key, base in room['bases'].items()},
                   reflections=dict(note=reflections['note'], surface_count=len(reflections['surfaces']),
                                    hit_count=len(reflections['hits'])))
    return summary, reflections


def _clip_label(number, clip, event, names=None):
    from walkthrough import timeline_page

    start, end = timeline_page.clip_times(clip['start_s'], clip['end_s'])
    return f"#{number}  {start} - {end}    " + timeline_page.evidence(event, names)


@dataclass
class PanelData:
    body: dict
    radio: dict
    coverage: dict
    room: dict
    timelines: dict
    summary: list
    activity: dict
    roles: dict
    cards: dict = field(default_factory=dict)
    warnings: list = field(default_factory=list)
    replay: dict = field(default_factory=dict)
    hits: list = field(default_factory=list)
    live: dict = field(default_factory=dict)  # what the driver did while recording, if the recording has its log
    times: moments.Moments = field(default_factory=moments.Moments)
    copied_until: float = 0.
    _roll: tuple | None = None
    _clips: tuple = ()
    origin: dict | None = None  # the room origin facts of the driver log report. Older reports have none.
    take_list: object | None = None

    @cached_property
    def activity_image(self):
        return activity_image(self.activity['devices'])

    @cached_property
    def losses(self):
        """Interruptions while worn that have a usable time, once the Tracking card has accepted the replay."""
        from walkthrough import verdicts, wear

        if not self.cards or self.cards['Tracking'].rating == verdicts.UNKNOWN:
            return []
        return [row for row in wear.counted(self.replay) if verdicts.valid_loss(row)
                and verdicts._valid(verdicts._time(row, self.replay))]

    def clips(self, roll):
        if roll != self._roll:
            from walkthrough import timeline, timeline_page

            tracking = self.cards.get('Tracking')
            duration = self.activity['duration_s'] or 1
            groups = []
            number = 0
            for field, title in [('clips', 'Problems'), ('highlights', 'Fast movement')]:
                events = [e for clip in self.activity[field] for e in clip['evidence']]
                clips = timeline.suggestions(events, duration, *roll)
                summary = timeline_page.summary(dict(self.activity, clips=clips)) if field == 'clips' else None
                rows = []
                for clip in clips:
                    number += 1
                    strongest = max(clip['evidence'], key=timeline_page.weight)
                    label = _clip_label(number, clip, strongest, self.station_names)
                    # Keep the Overview interruption visible even when another event is stronger.
                    moment = None
                    if field == 'clips' and tracking and tracking.clip and tracking.moment is not None:
                        match = next((e for e in clip['evidence'] if e['kind'] == (tracking.kind or 'loss')
                                      and e['device'] == tracking.device
                                      and abs(e['start_s'] - tracking.moment) < .00001), None)
                        if match:
                            moment = tracking.moment
                            if match is not strongest:
                                label += '\n' + timeline_page.evidence(match, self.station_names)
                    rows.append((number, label, clip, moment))
                groups.append((summary, f'{title} ({len(clips)})', rows))
            self._clips, self._roll = tuple(groups), roll
        return self._clips

    @cached_property
    def role_scores(self):
        return [
            (serial, row.get('confirmed_role') or row['guess'],
             'Confirmed' if row.get('confirmed_role') else 'Recognized' if body_names.part(row) else
             f'{row["confidence"]:.0%} guess',
             _number(ev['pose_s'], ' s'),
             _number(ev['height_m'], ' m', 2), _number(ev['gyro_rms_dps'], ' \u00b0/s'))
            for serial, row in self.body['devices'].items() if (ev := row['evidence'])
        ]

    @cached_property
    def motion_rows(self):
        return [
            (serial, row['model'] or '-', _number(ev['below_head_m'], ' m', 2),
             _number(ev['horizontal_swing_p80_m'], ' m', 2), _number(ev['position_spread_p95_m'], ' m', 2))
            for serial, row in self.body['devices'].items() if (ev := row['evidence'])
        ]

    @cached_property
    def wireless_rows(self):
        return [
            (serial, row['receiver'] or '-', f'{row["received"]:,}',
             f'{row["missing"]:,}' if row['missing'] is not None else '-',
             loss_map.display_percentage(row.get('missing_pct')) if row.get('motion_measured', True) else 'Not measured',
             loss_map.display_percentage(loss_map.exchange_percentage(row), exchange=True),
             sum(int(cell[4]) for cell in row['floor_cells']) if row.get('motion_measured', True) else '-')
            for serial, row in self.radio['devices'].items()
        ]

    @cached_property
    def live_rows(self):
        """How each device spent the session, and its live jumps, next to the replay's coasting."""
        from walkthrough import driver_sidecar

        again = driver_sidecar.replay_coasting(self.replay)
        return [
            (serial, _number(row['tracking_s'], ' s'), _number(row['coasting_s'], ' s'), row['coasting_episodes'],
             _number(row['lost_s'], ' s'), _number(row['starting_s'], ' s'), _number(row['off_s'], ' s'),
             'Not measured' if row['jumps'] is None else row['jumps'],
             _number(row['largest_jump_m'] and row['largest_jump_m'] * 100, ' cm', 0),
             _number(again[serial][0], ' s') if again.get(serial) else '-')
            for serial, row in self.live.get('devices', {}).items()
        ]

    @cached_property
    def live_lines(self):
        """What each device did that coasted, lost tracking, jumped or was away while recording."""
        from walkthrough import driver_sidecar
        from walkthrough.findings import role

        if not self.live:
            return []
        return [(role(self.body, serial)[0],
                 driver_sidecar.statement(self.live, row) + driver_sidecar.replay_note(self.replay, serial))
                for serial, row in driver_sidecar.notable(self.live)]

    @cached_property
    def station_names(self):
        """{stored station: its name}. A private report stores serials, and every page says "Base station 9"."""
        return mapped_names(self.coverage.get('bases'))

    @cached_property
    def station_table(self):
        """(columns, rows). The one place that has the serial numbers beside the names, unless IDs are hidden."""
        names, origin = self.station_names, ((self.origin or {}).get('replay') or {}).get('base')
        serials = any(station_name(station) != name for station, name in names.items())
        missing = 'Not seen' if self.ranked_stations else 'Not measured'
        rows = []
        for station, base in self.coverage['bases'].items():
            serial = [station if names[station] != station else ''] if serials else []
            counts = (missing, '-', '-', '-') if unused(base) else (
                f'{sum(d["seen"] for d in base["devices"]):,}', f'{sum(d["expected"] for d in base["devices"]):,}',
                base['lit_voxels'], base['shadow_voxels'])
            rows.append((names[station], 'Origin' if station == origin else '', base['channel'] or '-', *serial, *counts))
        return ('Base station', 'Role', 'Station channel', *(['Serial number'] if serials else []), 'Laser passes detected',
                'Expected passes', 'Well-lit areas', 'Areas with very little detected light'), rows

    @cached_property
    def placed(self):
        # load() already validated the grids and their event memberships.
        return list(enumerate(self.roles['losses']['placed'])) if self.roles else []

    @cached_property
    def map_rows(self):
        from walkthrough import role_map

        return [[str(item).replace('\u2014', '-') for item in row] for row in role_map.role_rows(self.roles)]

    @cached_property
    def map_checks(self):
        from walkthrough import role_map

        return [line.replace('<strong>', '').replace('</strong>', '') for line in role_map.checks(self.roles)]

    @cached_property
    def wireless_names(self):
        return list(self.radio['devices'])

    @cached_property
    def health(self):
        from walkthrough import health

        return health.view(self.body, self.radio, self.replay, self.activity)

    @cached_property
    def not_worn(self):
        from walkthrough import wear

        return wear.described(self.replay, (self.activity or {}).get('duration_s'), body_names.inside(self.body))

    @cached_property
    def battery(self):
        from walkthrough import battery

        return battery.checks(self.body), battery.cells(self.body), battery.strips(self.body)

    @cached_property
    def default_wireless(self):
        card = self.cards['Wireless']
        lead = card.device
        row = self.radio['devices'].get(lead, {})
        if not lead or (loss_map.exchange_percentage(row) is None and
                        (card.kind not in ('motion', 'gap') or loss_map.percentage(row.get('missing_pct')) is None)):
            lead = loss_map.most_missing(self.radio)
        return self.wireless_names.index(lead) if lead else 0

    @cached_property
    def ranked_stations(self):
        from walkthrough.occlusion_map import ranked_stations

        return ranked_stations(self.coverage)

    @cached_property
    def loss_maxima(self):
        maxima = {}
        for name, (_, loss) in self.timelines.items():
            observed = loss[np.isfinite(loss)]
            maxima[name] = observed.max() if observed.size else None
        return maxima

    @cached_property
    def blocker_rows(self):
        return [(self.station_names[name], b['confidence'], ', '.join(f'{v:.2f}' for v in b['xyz_m']), b['shadow_rays'], b['lit_rays'])
                for name, base in self.coverage['bases'].items() for b in base['blockers']]

    @classmethod
    def load(cls, result):
        from walkthrough import role_map, verdicts
        from walkthrough.findings import PAGES, notices, summarize

        pages = ['index.html', *(name for name, _ in PAGES)]
        reports, extras = validated_reports(result.out, pages=pages)
        body, radio, coverage, planes, driver = reports
        room, layer = room_summary(result.out / 'room3d.html')
        timelines = {}
        for serial, row in radio['devices'].items():
            bins = row['time_counts'] if row.get('motion_measured', True) else []
            seconds = np.array([i * radio['time_bin_s'] for i, _, _ in bins], dtype=float)
            loss = np.array([float('nan') if not received + missing else pct(missing, received + missing)
                             for _, received, missing in bins], dtype=float)
            timelines[serial] = seconds, loss
        summary = summarize(*reports, plain=True)
        activity, roles = extras['timeline'], extras['role_map']
        warnings = notices(driver, planes, coverage, roles)
        if not role_map.usable(roles):
            roles = None
        if activity and not verdicts._valid(activity.get('duration_s')):
            activity = None
            warnings.append('Not enough data to show the timeline.')
        verdicts.restore_recoveries(activity, driver.get('replay'))
        cards = verdicts.checks(*reports, activity, roles, layer, paired=not result.room_note)
        hits = [(hit['position'][0], hit['position'][2]) for hit in layer['hits']]
        from walkthrough import driver_sidecar

        return cls(body, radio, coverage, room, timelines, summary, activity, roles, cards, warnings,
                   driver.get('replay') or {}, hits, live=driver_sidecar.usable(driver.get('while_recording')) or {},
                   origin=driver.get('room_origin'), times=moments.Moments.read(result, body, activity))


def _number(value, unit='', digits=1):
    return f'{value:.{digits}f}{unit}' if value is not None else '-'


def _facts(facts):
    k = theme.scale()
    width = max(1, imgui.get_content_region_avail().x)
    if width < 740*k:
        for label, value in facts:
            tips.text(f'{label}   {value}')
        return
    draw = imgui.get_window_draw_list()
    x, y = imgui.get_cursor_screen_pos()
    draw.add_rect_filled((x, y), (x+width, y+99*k), IM_COL32(28, 39, 57, 255), 13*k)
    for i, (label, value) in enumerate(facts):
        left = x + width * i/3
        if i:
            draw.add_line((left, y+20*k), (left, y+79*k), home.LINE)
        draw.add_text((left+20*k, y+17*k), home.MUTED, label)
        font = theme.emphasis()
        draw.add_text(font, font.font_size, (left+20*k, y+46*k), home.INK, value, None, width/3-24*k)
    imgui.dummy((width, 99*k))
    tips.hint(' '.join(label for label, _ in facts))


def _guide(app, name):
    from walkthrough.verdicts import TESTS

    if name in TESTS and app.guide == name:
        imgui.set_next_item_open(True)
        app.guide = None
    if name in TESTS and tips.header('Try this test'):
        for step, line in enumerate(TESTS[name], 1):
            tips.text(f'{step}. {line}')
        if not app.anonymize and tips.button('Did my change help?'):
            app.advanced = True
            app.navigate('Sessions')


def _answer(app, result, *, brief=False):
    from walkthrough import role_map

    k = theme.scale()
    if not brief:
        draw = imgui.get_window_draw_list()
        x, y = imgui.get_cursor_screen_pos()
        width = home.badge(draw, result.rating, x, y+21*k)
        imgui.dummy((width, 42*k))
        imgui.same_line()
        imgui.align_text_to_frame_padding()
        tips.colored(theme.ACCENT, 'Live log' if result.live else 'Replay tracking')
        imgui.push_font(theme.emphasis(imgui.get_content_region_avail().y >= 300*k))  # as on Home
        tips.text(result.headline)
        imgui.pop_font()
    if result.also:
        tips.text(result.also)
    if result.device:
        imgui.align_text_to_frame_padding()
        tips.text(f'{result.device}     {result.placement}')
        if result.radio and result.device in app.data.wireless_names:
            # The interruptions follow missing radio data: lead to the wireless page, not to placement.
            theme.continue_row('Check wireless', button=True)
            if tips.button('Check wireless'):
                app.show_wireless(result.device)
        elif result.device in app.data.body['devices']:
            theme.continue_row('Check tracker placement', button=True)
            if tips.button('Check tracker placement'):
                app.show_placement(result.device)
    _facts(result.facts)
    left_out(app, result)
    means = ' '.join(filter(None, (result.meaning, result.source)))
    for heading, text in [('What this means', means), ('What to try', result.attempt)]:
        imgui.spacing()
        theme.heading(heading, theme.emphasis())
        tips.text(text)
    imgui.spacing()
    wide = imgui.get_content_region_avail().x >= 650*k
    if app.data.activity and not brief and not result.live:
        imgui.push_style_color(imgui.Col_.button, (.53, .74, 1., 1.))
        imgui.push_style_color(imgui.Col_.text, (.04, .08, .14, 1.))
        if tips.button('Show on timeline', (194*k, 40*k)):
            app.show_moment(result.device, result.moment if result.clip else None)
        imgui.pop_style_color(2)
        if wide:
            imgui.same_line()
    if result.spot in role_map.ROLES:
        if tips.button('See last known spot', (208*k, 40*k)):
            app.show_spot(result.device, result.moment)
        if wide:
            imgui.same_line()
    if tips.button('Open full report', (176*k, 40*k)):
        app.open_report('index.html')
        app.wake()
    if not brief and tips.button(answers.label(app), (176*k, 40*k)):
        answers.copy(app)
    # Turning around cannot test the radio link, so its advice gets the test that moves the receiver.
    _guide(app, 'Wireless' if result.radio else 'Tracking')


def left_out(app, result):
    """What the headline does not count, with the way to all of it."""
    if not result.left_out:
        return
    tips.text(result.left_out)
    if tips.button('Show what was left out'):
        app.open_report('driver_log.html#worn')
        app.wake()


def _reflection_file(app):
    imgui.begin_disabled(app.busy or app.dialog is not None)
    if tips.button('Choose reflections file'):
        app.pick_reflections()
    if app.reflections:
        theme.continue_row('Remove selected file', button=True)
        if tips.button('Remove selected file'):
            app.choose_reflections(None)
            app.wake()
    imgui.end_disabled()
    if app.reflections:
        label = 'Selected file' if app.anonymize or app.capturing else app.reflections.name
        tips.text(f'{label} will be used for new recordings until you remove it.')


def _clear_analyses(app):
    title = 'Clear all saved analyses?'
    if tips.button('Clear saved analyses'):
        imgui.open_popup(title)
    if not imgui.is_popup_open(title):
        return
    imgui.set_next_window_size((min(440 * theme.scale(), imgui.get_io().display_size.x * .9), 0))
    visible, _ = imgui.begin_popup_modal(title, flags=imgui.WindowFlags_.always_auto_resize)
    if visible:
        tips.text('Your recordings and finished reports will stay on this PC. '
                  'Opening a recording again may take longer.')
        if tips.button('Keep analyses'):
            imgui.close_current_popup()
        theme.continue_row('Clear saved analyses', button=True)
        if tips.button('Clear saved analyses##confirm'):
            imgui.close_current_popup()
            app.clear_analyses()
        imgui.end_popup()


def _setup(app):
    imgui.begin_disabled(app.busy or app.dialog is not None)
    if tips.button('Try the demo'):
        app.start_demo()
    if imgui.get_content_region_avail().x > 380*theme.scale():
        imgui.same_line()
    if tips.button('Choose replay tool...'):
        app.pick_lhtool()
    if app.lhtool:
        if tips.button('Search for lhtool automatically'):
            app.forget_lhtool()
    if tips.button('Open bug reports folder'):
        app.open_bug_reports()
    if imgui.radio_button('Use saved analysis', app.use_saved):
        app.choose_use_saved(True)
    if imgui.get_content_region_avail().x > 380*theme.scale():
        imgui.same_line()
    if imgui.radio_button('Re-run from scratch', not app.use_saved):
        app.choose_use_saved(False)
    _clear_analyses(app)
    tips.text('Saved analyses include private tracking data, even for anonymous reports. '
                       'Re-running skips both reading and saving.')
    priorities = replay.REPLAY_PRIORITIES
    imgui.set_next_item_width(min(imgui.get_content_region_avail().x, 220*theme.scale()))
    changed, index = tips.combo('Replay speed', priorities.index(app.replay_priority),
                                 [name.title() for name in priorities])
    if changed:
        app.choose_replay_priority(priorities[index])
    tips.text('Background gives other apps priority and can take twice as long. '
              'Fast gives replay more CPU time when busy.')
    if tips.button('Choose scratch folder'):
        app.pick_scratch()
    _reflection_file(app)
    tips.text('Scratch folder selected' if app.anonymize or app.capturing else f'Temporary files: {app.scratch}')
    imgui.end_disabled()
    if app.tool_info and not (app.tool_note or app.tool_warning):
        tips.text(app.tool_info)
    elif app.lhtool and not app.tool_info:
        tips.text('Replay tool selected' if app.anonymize else f'Replay tool: {app.lhtool}')


def _replay_lines(app):
    """What to know about the replay tool: (color, text). No color is plain text."""
    if app.tool_info and app.driver_info:
        yield theme.ACCENT if app.driver_info.endswith(replay.DRIVER_MATCH) else theme.WARN, app.driver_info
    if app.tool_info and (app.tool_note or app.tool_warning):
        yield None, app.tool_info
    yield from ((theme.WARN, note) for note in (app.tool_note, app.tool_warning) if note)


def _draw_lines(lines):
    for color, text in lines:
        if color is None:
            tips.text(text)
        else:
            tips.colored(color, text)


def replay_settings(app):
    from . import storage

    _draw_lines(_replay_lines(app))
    storage.draw(app)
    _setup(app)


def _header(label, short):
    width = imgui.get_content_region_avail().x - imgui.get_frame_height() - imgui.get_style().frame_padding.x * 2
    if imgui.calc_text_size(label).x > width:
        label = short + '###' + label
    return tips.header(label)


def overview(app):
    from .sessions import pending_placements, rebuild_placements

    if app.brief:
        _overview_details(app)
        return
    data = app.data
    k = theme.scale()
    width = imgui.get_content_region_avail().x
    theme.heading('Overview', theme.emphasis())
    if data and app.result.synthetic:
        theme.beside_heading('Demo recording', theme.emphasis())
    elif data and width > 640*k:
        name = str(data.body.get('recording') or 'Recording')
        if app.anonymize or imgui.calc_text_size(name).x > width - 340*k:
            name = 'Recording'
        theme.beside_heading(name + '   /   Replay', theme.emphasis())
    if width > (520 if data and app.result.synthetic else 350)*k:
        imgui.same_line(imgui.get_cursor_pos_x() + width - 172*k)
    imgui.begin_disabled(app.busy or app.dialog is not None)
    if tips.button('Open recording', (172*k, 36*k)):
        app.pick_recording()
        app.wake()
    imgui.end_disabled()
    imgui.separator()
    if data and pending_placements(app):
        rebuild_placements(app)
        return
    if data:
        watch.button(app)
        _answer(app, data.cards['Tracking'])
    overview_notes(app)
    _overview_rest(app)


PICK_ROOM = 'Choose the original room map'


def overview_lines(app, *, brief=False):
    """Warnings and job messages: (color, text). A brief list leaves the report's standing notices to More detail."""
    data, lines = app.data, []
    if data:
        if not brief and (observation := recalibration.before(data)):
            lines.append((theme.ACCENT, observation))
        # The full clip warning is already pinned below the page.
        room_note = None if app.result.room_note == replay.CLIP_ROOM_NOTE else app.result.room_note
        lines += [(theme.WARN, note) for note in (data.cards['Tracking'].warning, room_note, app.result.recording_note,
                                                  *(() if brief else data.warnings)) if note]
        if app.loose_recording() is not None:
            lines.append((None, PICK_ROOM))  # a button
    lines += _replay_lines(app)
    if app.error or app.busy:
        lines.append((theme.BAD if app.error else theme.ACCENT, app.status))
    return lines


def overview_notes(app, *, brief=False):
    for line in overview_lines(app, brief=brief):
        if line == (None, PICK_ROOM):
            imgui.begin_disabled(app.busy or app.dialog is not None)
            if tips.button(PICK_ROOM):
                app.pick_room()
            imgui.end_disabled()
        else:
            _draw_lines([line])


def _overview_rest(app):
    data = app.data
    if data:
        imgui.spacing()
        if tips.button('Driver events'):
            app.navigate('Driver events')
        theme.continue_row('Laser timing', button=True)
        if tips.button('Laser timing'):
            app.navigate('Laser timing')
        theme.continue_row('Base station details', button=True)
        if tips.button('Base station details'):
            app.navigate('Base station details')
        if _header('Details   /   Other checks, recording length and devices', 'Details   /   Recording'):
            _details(app)
        for made in (tool_identity.line(data.body), model_scale.line(data.replay)):
            if made:
                tips.colored(home.MUTED, made)
    elif not app.checking_recording:
        tips.text('Open a bug-report ZIP with its recording and room map, or drop a recording with '
                           'roommap.json. For a recording alone, Walkthrough may use the current room map.')
    expert = not data or _header('Expert   /   Recording clocks and replay settings', 'Expert   /   Replay settings')
    if expert:
        if data:
            from walkthrough.findings import CLOCKS

            tips.text(CLOCKS)
        _setup(app)
    if app.checks and (app.busy or app.error or (expert and tips.header('Preflight'))):
        for check in app.checks:
            tips.text(check)


def _details(app):
    from walkthrough import health

    data = app.data
    tips.text('Missing motion samples are gaps in movement data. Failed radio exchanges are reported '
                       'by the receiver. Neither count measures tracking interruptions.')
    said = set()  # several devices can have the same thing to try
    for i, (row, who, role_link) in enumerate(data.summary):
        imgui.push_id(i)
        tips.colored(theme.WARN if row.state == 'Worth checking' else theme.ACCENT, row.state)
        tips.text(' / '.join(filter(None, (who, row.source))))
        tips.text(row.observation)
        if row.test not in said:
            tips.text(f'What to try - {row.test}')
        said.add(row.test)
        if tips.button('Show what happened'):
            app.open_report(row.target)
            app.wake()
        if row.source == health.SOURCE:
            theme.continue_row('Check tracker health', button=True)
            if tips.button('Check tracker health'):
                app.navigate('Tracker health')
        elif row.device in data.wireless_names:
            theme.continue_row('Check wireless', button=True)
            if tips.button('Check wireless'):
                app.show_wireless(row.device)
        if role_link:
            if imgui.get_content_region_avail().x >= 440*theme.scale():
                imgui.same_line()
            if tips.button('Check tracker placement'):
                app.show_placement(row.device)
        imgui.pop_id()
        imgui.spacing()
    stations = data.coverage['bases'].values()
    seen = sum(bool(base.get('active_s')) for base in stations)
    tips.separator('Session')
    theme.table('session', ('Field', 'Value'), (
        ('Recording', data.body['recording']), ('Duration', recording_time(data.room['duration'])),
        ('Tracked devices', len(data.body['devices'])), ('Wireless devices', len(data.radio['devices'])),
        ('Base stations', f'{seen} seen, {len(stations)} in the room map' if seen < len(stations) else seen),
        *_origin_line(data),
        ('Floor', _number(data.coverage['floor']['y_m'], ' m', 2)),
    ), (1, 3))  # room for the name of the recording


def _origin_line(data):
    """One row for the session table: the station the room is measured from."""
    from walkthrough import room_origin
    from walkthrough.findings import origin_name

    if not data.origin:
        return ()
    rows = dict(room_origin.rows(data.origin, origin_name(data.coverage)))
    station = rows['Origin station']
    if rows['Seen in this recording'] == 'No':
        station += ', not seen in this recording'
    return (('Room origin', station),)


def body(app):
    from .sessions import pending_placements, placement_editor, rebuild_placements

    outdated = pending_placements(app)
    if outdated:
        rebuild_placements(app)
        if app.data is None:  # Rebuilding the report cleared this view.
            return
    duplicate = placement_editor(app)
    if outdated:
        tips.separator('Previous report')
    elif not duplicate:
        _check_summary(app, 'Trackers')
    devices = app.data.body['devices']
    if not any(row['evidence']['pose_s'] for row in devices.values()):
        tips.text('Too few known positions to guess where you wore the trackers.')
    else:
        tips.text('Placement guesses come from movement and replay positions. Check them against what you wore.')
        from walkthrough.body_roles import placements

        if legend := body_names.legend(app.data.body):
            tips.text(legend)
        labels, warnings = placements(app.data.body)
        for warning in warnings:
            tips.colored(theme.WARN, warning)
        rows = labels.items()
        if app.placement_device:  # Read-only reports have no editor to select the tracker.
            rows = sorted(rows, key=lambda row: row[0] != app.placement_device)
        theme.table('placement', ('Tracker', 'Body placement'), rows)
    if tips.header('Details   /   Placement evidence'):
        tips.text('Placement confidence is a matching score. It does not give the probability of a correct guess.')
        theme.table('roles', ('Device', 'Placement', 'Placement confidence', 'Time with a known position',
                              'Height', 'Typical rotation speed (°/s)'), app.data.role_scores)
        imgui.spacing()
    if tips.header('Details   /   Motion evidence'):
        theme.table('motion', ('Device', 'Model', 'Distance below head', 'Movement relative to head',
                               'Movement range covering 95% of positions (m)'), app.data.motion_rows)
    if app.data.live_rows and tips.header('Details   /   While you recorded'):
        from walkthrough.driver_sidecar import CLEAN, DIFFERENCE, STOPS_EARLY, WHOLE, has_left_out, stops_early

        tips.text(DIFFERENCE)
        if stops_early(app.data.live):
            tips.text(STOPS_EARLY)
        if not app.data.live_lines:
            tips.text(CLEAN)
        for who, line in app.data.live_lines:
            tips.text(f'{who}   /   {line}')
        theme.table('while-recording', ('Device', 'Tracked, live', 'Coasting, live', 'Coasting episodes', 'Lost, live',
                                        'Searching, live', 'Off or out of reach, live', 'Jumps, live', 'Largest jump',
                                        'Coasting, replay'), app.data.live_rows)
        if has_left_out(app.data.live):
            tips.text(WHOLE)
        if tips.button('Show in the driver log'):
            app.open_report('driver_log.html#while-recording')
            app.wake()
    if tips.button('Open placement report'):
        app.open_report('body_roles.html')
        app.wake()


def body_map(app):
    data = app.data.roles
    if not data:
        tips.text('Not enough data to show the body map.')
        return
    tracker_map.draw(app, data)
    if not data['coverage_measured']:
        from walkthrough.light_planes import LH2_REQUIRED

        tips.text(f'Coverage was not measured: no recorded light. {LH2_REQUIRED}')
    elif data['base_count'] == 1:
        tips.colored(theme.WARN, 'With one base station, all measured time counts as limited coverage.')
    if tips.header('Details   /   All body groups'):
        tips.text('Roles are guesses unless confirmed. Times add up across devices in each group.')
        theme.table('body-map', ('Role', 'Devices', 'Time spent here (seconds)', 'Cells', 'Time with limited coverage',
                                 'Tracking interruptions', 'Interruptions per tracked minute'),
                    app.data.map_rows, (.8, 2.1, 1., .55, 1.1, 1.1, 1.2))
    checks = app.data.map_checks
    if any('Does not match' in line for line in checks) or tips.header('Expert   /   Totals check'):
        for line in checks:
            tips.text(line)
    if tips.button('Open body-part map'):
        from walkthrough.role_map import find_spot

        anchor = find_spot(app.data.placed, app.map_device, app.map_moment)
        if not anchor and app.map_moment is not None:
            anchor = 'spot-unavailable'
        app.open_report('role_map.html' + ('#' + anchor if anchor else ''))
        app.wake()
    theme.continue_row('Open full report', button=True)
    if tips.button('Open full report'):
        app.open_report('index.html')
        app.wake()


def tracker_health(app):
    """Is one tracker different from the rest, and is it the tracker or where it is worn?"""
    from walkthrough import health

    result, note, columns, rows, usual = app.data.health
    tips.colored(theme.WARN if result.rating == 'Check' else theme.ACCENT, result.rating)
    imgui.push_font(theme.emphasis())
    tips.text(result.headline)
    imgui.pop_font()
    tips.text(result.meaning)
    tips.text(f'What to try - {result.attempt}')
    if result.device in app.data.body['devices']:
        if tips.button('Check tracker placement'):
            app.show_placement(result.device)
    if note:
        imgui.spacing()
        tips.text(note)
    if not rows:
        tips.text('No trackers in this recording.')
        return
    tips.separator('All trackers')
    tips.text(health.UNIT)
    theme.table('health', columns, rows, (1.3, 1.2, 1.5, 1.3, .7, .8, *([.8] * (len(columns) - 7)), 1.2))
    if usual:
        tips.text(usual)
    if off := app.data.not_worn:
        tips.text(f'{off} Missing motion samples and radio exchanges cover the whole recording.')
    tips.text(health.CONTEXT)
    if health.compared(app.data.body) and tips.button('Open health report'):
        app.open_report(health.ANCHOR)
        app.wake()


def radio(app):
    devices = app.data.radio['devices']

    def open_details():
        if tips.button('Open wireless details'):
            anchor = f'#wireless-{app.radio_device}' if devices else ''
            app.open_report('loss_map.html' + anchor)
            app.wake()

    inline = bool(devices) and imgui.get_content_region_avail().x >= 36 * imgui.get_font_size()
    if not devices:
        tips.text('No wireless devices in this recording.')
    else:
        names = app.data.wireless_names
        imgui.set_next_item_width(min(imgui.get_font_size() * 22, imgui.get_content_region_avail().x * .7))
        _, app.radio_device = tips.combo('Device', app.radio_device, names)
        if inline:
            imgui.same_line()
            open_details()
        serial = names[app.radio_device]
        row = devices[serial]
        value = loss_map.exchange_percentage(row)
        motion = app.data.cards and app.data.cards['Wireless'].kind == 'motion'
        if motion and value is None:
            tips.text('This check uses motion samples. It leaves out power changes and long silences.')
        else:
            tips.text('Failed radio exchanges   ' + loss_map.display_percentage(value, exchange=True) if value is not None
                      else 'Receiver readings unavailable for this device.')
        if row.get('motion_measured', True):
            if motion:
                active = radio_link.rows(app.data.replay).get(serial, {}).get('active_missing_pct')
                tips.text('Missing while sending   ' + radio_link.active_share(active))
            label = 'Missing in the whole recording' if motion else 'Missing motion samples'
            tips.text(label + '   ' + loss_map.display_percentage(row.get('missing_pct')))
            tips.separator('Missing motion samples over time')
            tips.text(f"{app.data.radio['time_bin_s']:g} seconds per point. Higher means more missing samples.")
        seconds, loss = app.data.timelines[serial]
        maximum = app.data.loss_maxima[serial]
        if maximum is None:
            app.wireless_plot_device = None
        if maximum is not None and implot.begin_plot('##wireless-timeline', (-1, imgui.get_font_size() * 12),
                                                     implot.Flags_.no_legend):
            try:
                end = max(seconds[-1], app.data.radio['time_bin_s'])
                implot.setup_axes('Time in recording (min:sec)', 'Missing motion samples (%)')
                implot.setup_axis_ticks(implot.ImAxis_.x1, 0., float(end), 6,
                                        [recording_time(i * end / 5) for i in range(6)], False)
                # ImPlot remembers zoom across frames. Fit both axes on the first frame of a new series.
                same = app.wireless_plot_device == serial
                implot.setup_axes_limits(0, end, 0, max(1, maximum * 1.2),
                                         implot.Cond_.once if same else implot.Cond_.always)
                app.wireless_plot_device = serial
                implot.set_next_line_style(theme.ACCENT, 2)
                implot.set_next_marker_style(implot.Marker_.circle, 2)
                implot.plot_line('Missing motion samples', seconds, loss)
            finally:
                implot.end_plot()
        if not row.get('motion_measured', True):
            from walkthrough.loss_map import UNMEASURED

            tips.text(UNMEASURED)
        elif maximum is None:
            tips.text('Too few motion samples to draw this graph.')
        bearing = row['direction'].get('bearing_deg')
        if bearing is not None:
            if row['direction'].get('confidence') in ('moderate', 'high'):
                tips.text(f"Possible receiver direction {bearing:.0f}° ({row['direction']['confidence']} confidence).")
            else:
                tips.text('Possible receiver direction is too uncertain to recommend moving it.')
                if tips.header('Expert   /   Direction estimate'):
                    imgui.text_unformatted(f'{bearing:.0f}°')
        else:
            reason = row['direction'].get('reason')
            tips.text({
                'Fewer than 300 usable pose bins.': 'There are too few positions to tell where the receiver might be.',
                'Loss did not change with bearing.': 'The tracker missed about the same share of movement readings '
                                                     'in each direction from your head.',
            }.get(reason, reason or 'Not enough data to estimate receiver bearing.'))
        tips.text('Missing motion samples are gaps in recorded movement. Receivers report failed radio '
                           'exchanges separately. Neither percentage measures tracking interruptions.')
        if _header('Details   /   Motion samples and radio exchanges by device', 'Details   /   By device'):
            tips.text('The map includes gaps up to 0.2 seconds with a known position.')
            if note := app.data.radio.get('position_note'):
                tips.text(note)
            theme.table('wireless', ('Device', 'Receiver', 'Received samples', 'Missing motion samples (Count)',
                                     'Missing motion samples (%)', 'Failed radio exchanges (%)', 'Hot spots'),
                        app.data.wireless_rows)
    if not inline:
        open_details()


def _room_origin(app):
    """Which base station the room is measured from, whether it was there, and what is worth checking."""
    from walkthrough import room_origin
    from walkthrough.findings import origin_name

    tips.separator('Room origin')
    facts = app.data.origin
    if facts:
        name = origin_name(app.data.coverage)
        theme.table('origin', ('Room origin', 'In this recording'), room_origin.rows(facts, name), (1, 2))
        for notice in room_origin.notices(facts, name):
            if notice.check:
                tips.colored(theme.WARN, notice.text)
            else:
                tips.text(notice.text)
            for number, step in enumerate(notice.steps, 1):
                tips.text(f'{number}. {step}')
    elif app.result.synthetic:
        tips.text(room_origin.NO_ROOM_MAP)
    else:
        tips.text(room_origin.OLD_REPORT)
    if tips.header('What is the origin?'):
        tips.text(room_origin.EXPLANATION)


def _moved_stations(app):
    """An extra replay that starts without the room map, so it runs only when asked for."""
    from walkthrough import station_check

    check = app.station_check
    if check is None and not app.can_check_stations:
        return
    tips.separator('Did a base station move?')
    if check is None and app.too_few_stations:
        tips.text(app.too_few_stations)
        tips.separator('Coverage')
        return
    if check is None:
        tips.text('Compares the room map with what this recording measured. A bumped or remounted station stands out. '
                  'This replays up to 10 minutes of the recording once more.')
    else:
        tips.colored(theme.WARN if check.warns else theme.ACCENT, check.summary)
        for station in check.stations:
            if station.state == station_check.MOVED:
                tips.colored(theme.WARN, station.text())
            else:
                tips.text(station.text())
        for note in check.notes:
            tips.text(note)
        if check.moved:
            tips.text(station_check.RELEARN)
    imgui.begin_disabled(app.busy or app.dialog is not None or not app.can_check_stations)
    if tips.button('Check again' if check else 'Check for moved stations'):
        app.check_stations()
    imgui.end_disabled()
    tips.separator('Coverage')


def base_stations(app):
    from walkthrough.occlusion_map import coverage_note

    if app.tab == 'Base stations':
        _room_origin(app)
        _moved_stations(app)
    bases = app.data.coverage['bases']
    if not any(base['active_s'] for base in bases.values()):
        from walkthrough.light_planes import LH2_REQUIRED

        tips.text(LH2_REQUIRED)
    if not bases:
        tips.text('No placed base stations in the saved room.')
    else:
        ranked = app.data.ranked_stations
        if len(ranked) == 1:
            tips.colored(theme.WARN, 'Coverage is from one base station.')
        if note := coverage_note(app.data.coverage):
            tips.text(note)
        tips.text('These checks cannot identify the cause of an interruption.')
        detailed = app.tab == 'Base station details'
        for rank, i, name, note in ranked if detailed else ranked[:3]:
            imgui.push_id(i)
            if tips.button('Show area'):
                app.open_report(f'occlusion_map.html#station-{i}')
                app.wake()
            theme.continue_row(name + '   /   ' + note)
            tips.colored(theme.WARN if rank < 4 else theme.ACCENT, name + '   /   ' + note)
            imgui.pop_id()
        if not detailed and tips.button('Base station details'):
            app.navigate('Base station details')
        if not any(base['lit_voxels'] or base['shadow_voxels'] for base in bases.values()):
            tips.text('Too little data to tell which areas were lit or shadowed.')
        if _header('Details   /   Station counts and obstructions', 'Details   /   Stations'):
            tips.text('A sweep is a half turn. Seeing it requires light on two sensors. '
                      'Expected sweeps, shadows and blockers are inferred.')
            theme.table('stations', *app.data.station_table)
            if app.data.blocker_rows:
                theme.table('blockers', ('Base station', 'Confidence', 'Room position (m)', 'Shadow rays', 'Clear rays'),
                            app.data.blocker_rows)
            else:
                tips.text('No possible obstructions passed the clearance checks.')
    if tips.button('Open coverage report'):
        app.open_report('occlusion_map.html')
        app.wake()


def reflections(app):
    tips.text('Optional reflection check. This needs a separate reflections report made for this room. '
              'You can skip it and still check tracking.')
    _reflection_file(app)
    layer = app.data.room['reflections'] if app.data is not None else None
    if layer:
        tips.separator('This recording')
    if layer and layer['note'] != 'None found. No reflections JSON supplied.':
        tips.text(layer['note'])
        theme.table('reflected', ('Layer', 'Count'), (('Fitted surfaces', layer['surface_count']),
                                                      ('Sampled hit locations', layer['hit_count'])))
        if tips.button('Open reflections in 3D view'):
            app.open_report('room3d.html#reflections')
            app.wake()
    elif layer:
        tips.text('To check reflections, choose a file and reopen this recording.')


def _ruler(app, clips, start, end):
    from walkthrough.timeline_page import evidence

    k = theme.scale()
    x, y = imgui.get_cursor_screen_pos()
    width = max(1, imgui.get_content_region_avail().x)
    imgui.invisible_button('##problem-markers', (width, 57*k))
    draw = imgui.get_window_draw_list()
    draw.add_rect_filled((x, y+26*k), (x+width, y+55*k), IM_COL32(28, 39, 57, 255), 5*k)
    for i in range(5):
        t = start + i * (end-start) / 4
        label = recording_time(t, 1 if end-start < 4 else 0)
        offset = (width - imgui.calc_text_size(label).x) * i / 4
        draw.add_text((x+offset, y), home.MUTED, label)
    mouse = imgui.get_mouse_pos().x
    closest = None
    for _, _, clip, _ in clips:
        for row in clip['evidence']:
            if row['end_s'] < start or row['start_s'] > end:
                continue
            left = x + width * max(0, (row['start_s']-start)/(end-start))
            right = x + width * min(1, (row['end_s']-start)/(end-start))
            color = IM_COL32(255, 111, 102, 255) if row['kind'] == 'loss' else IM_COL32(255, 199, 63, 255)
            if row.get('not_worn'):
                color = IM_COL32(120, 134, 158, 255)
            left = min(left, x + width - 5*k)
            draw.add_rect_filled((left, y+29*k), (max(left+5*k, right), y+52*k), color, 2*k)
            if right - left > 15*k:
                draw.add_text((left+4*k, y+29*k), IM_COL32(28, 39, 57, 255), '!')
            if imgui.is_item_hovered() and left-4*k <= mouse <= max(left+8*k, right):
                closest = row
    for t in recalibration.times(app.data.activity):
        if start <= t <= end:
            at = x + width * (t-start)/(end-start)
            draw.add_line((at, y+26*k), (at, y+55*k), home.BLUE, 3*k)
            draw.add_triangle_filled((at-6*k, y+24*k), (at+6*k, y+24*k), (at, y+32*k), home.BLUE)
    if closest:
        imgui.set_tooltip('\n'.join(filter(None, (evidence(closest, app.data.station_names), moments.when(app, closest['start_s'])))))
        if imgui.is_item_clicked():
            app.show_moment(closest['device'], closest['start_s'], evidence=closest)


def _movement(app, start_time, end_time):
    data = app.data.activity
    duration = end_time - start_time
    parts = body_names.owners(app.data.body)  # the headline says the part, the clips say the ID
    for index, (name, row) in enumerate(data['devices'].items()):
        if not app.all_devices and app.focus_device in data['devices'] and name != app.focus_device:
            continue
        tips.text(f"{name} ({parts[name].removeprefix('Your ') if name in parts else row['kind']})")
        start = imgui.get_cursor_screen_pos()
        width = max(1, imgui.get_content_region_avail().x)
        height = imgui.get_font_size() * .8
        imgui.dummy((width, height))
        if not imgui.is_item_visible() or not row['bins']:
            continue
        draw = imgui.get_window_draw_list()
        image = app.data.activity_image
        texture = app.textures.get(image) if app.textures else None
        if texture:
            v = (index + .5) / image.height
            draw.add_image(texture, start, (start.x + width, start.y + height),
                           (start_time / image.width, v), (end_time / image.width, v))
        else:
            for i in range(int(start_time), min(len(row['bins']), int(end_time)+1)):
                left = start.x + width * max(0, i-start_time) / duration
                right = start.x + width * min(duration, i+1-start_time) / duration
                draw.add_rect_filled((left, start.y), (right, start.y + height),
                                     IM_COL32(*ACTIVITY_COLORS[row['bins'][i]['activity']]))
        if imgui.is_item_hovered():
            t = int(start_time + (imgui.get_mouse_pos().x - start.x) / width * duration)
            imgui.set_tooltip(f"{recording_time(t)}, {row['bins'][min(t, len(row['bins'])-1)]['activity']}")


def _focused_label(app, rows):
    # The same evidence objects survive regrouping when pre/post-roll changes.
    # Overview and map links carry only a device and time, and refer to a loss.
    match = None
    for number, _, clip, _ in rows:
        for event in clip['evidence']:
            if app.focus_evidence is not None:
                if event is app.focus_evidence:
                    return _clip_label(number, clip, event, app.data.station_names)
            elif event['device'] == app.focus_device and abs(event['start_s'] - app.focus_time) < .001:
                if event['kind'] == 'loss':
                    return _clip_label(number, clip, event, app.data.station_names)
                match = _clip_label(number, clip, event, app.data.station_names)
    return match


def activity(app):
    from walkthrough import role_map, timeline_page

    data = app.data.activity
    if not data:
        tips.text('Not enough data to show the timeline.')
        return
    problems, highlights = app.data.clips(app.clip_roll)
    clips = problems[2]
    app.timeline_focus = None
    duration = data['duration_s'] or 1
    if app.focus_time is None and clips:
        from walkthrough.verdicts import worn_clip

        lead = next((clip for _, _, clip, _ in clips if worn_clip(clip)), clips[0][2])
        first = max(lead['evidence'], key=timeline_page.weight)
        app.focus_time, app.focus_device = first['start_s'], first['device']
        app.focus_evidence, app.focus_group = first, 'clips'
    focus = app.focus_time
    start, end = 0., duration
    if focus is not None and not app.full_time and duration > 30:
        start = max(0., min(focus-15, duration-30))
        end = start + 30
    start, end = moments.window(app, start, end, duration)
    moments.box(app)
    marks = recalibration.times(data)
    if marks:
        tips.colored(theme.ACCENT, 'Blue marks show possible calibrations. You pulled both triggers with your arms out.')
        for i, t in enumerate(marks):
            label = recording_time(t)
            if i:
                theme.continue_row(label, button=True)
            if tips.button(label):
                app.show_moment(None, t)
    if data.get('unplaced_problems'):
        tips.colored(theme.WARN, timeline_page.unplaced_warning(data['unplaced_problems']))
    fast = app.focus_group == 'highlights'
    tips.separator(highlights[1] if fast else f'Problem clips ({len(clips)})')
    if focus in marks and app.focus_device is None:
        tips.text(f'Possible calibration at {recording_time(focus)}.')
    elif focus is not None and not moments.describe(app, clips):
        label = _focused_label(app, highlights[2] if fast else clips)
        tips.text(label or 'No clip matches the selected moment.')
        if label and not fast and (clue := finding.focus_clue(app)):
            tips.text(clue[0])
            tips.text('What to try: ' + clue[1])
        watch.button(app)
        if clock := moments.sentence(app, focus):
            tips.text(clock)
    tips.text('Time in recording (min:sec)    /    Red marks tracking interruptions. Amber marks other problems.'
              + (' Gray: not worn then.' if any(e.get('not_worn') for _, _, clip, _ in clips for e in clip['evidence']) else ''))
    _ruler(app, clips, start, end)
    moments.mark(app, start, end)
    if app.data.roles and role_map.find_spot(app.data.placed, app.focus_device, focus):
        if tips.button('See last known spot'):
            app.show_spot(app.focus_device, focus)
        theme.continue_row('Show full recording', button=True)
    if focus is not None and tips.button('Focus on selection' if app.full_time else 'Show full recording'):
        app.full_time = not app.full_time
        app.wake()
    if app.focus_device in data['devices']:
        theme.continue_row('Show selected device', button=True)
        if tips.button('Show selected device' if app.all_devices else 'Show all devices'):
            app.all_devices = not app.all_devices
            app.wake()
    _movement(app, start, end)
    tips.text('Movement each second - still (slate), light (green), active (blue), fast (orange), unknown (gray).')
    if tips.button('Open Timeline report'):
        app.open_report('timeline.html')
        app.wake()
    if _header('Details   /   Clip length and replay checks', 'Details   /   Clips'):
        for i, label in enumerate(('Seconds to include before', 'Seconds to include after')):
            imgui.set_next_item_width(imgui.get_content_region_avail().x * .4)
            values = list(app.clip_roll)
            values[i] = imgui.slider_float(label, values[i], 0., 120., '%.1f')[1]
            app.clip_roll = tuple(values)
        tips.text('To get tracking started, the private ZIP includes up to 15 seconds before the clip, or more if needed. '
                  'Walkthrough saves the clip only if tracking throughout it matches the full replay.')
    anonymous = app.anonymize or app.result.anonymized
    allowed = app.result.source is not None and not (anonymous or app.result.synthetic)
    if app.result.synthetic:
        tips.text('Trimming is available with your own recording. Open a recording to save a shorter clip.')
    if anonymous:
        tips.text('To trim a clip, turn off Hide device IDs and locations in Replay settings. '
                  'Then open the original recording and return to Timeline.')
    elif not app.result.synthetic and not allowed:
        tips.text('Open the original recording to trim a clip.')
    if allowed:
        from . import clips as clip_controls

        clip_controls.draw(app)
    for group, (summary, title, rows) in (('clips', problems), ('highlights', highlights)):
        if summary:
            tips.text(summary)
        elif not tips.header(title):
            continue
        for number, label, clip, moment in rows:
            tips.text(label)
            if tips.button(f'Focus clip #{number}'):
                event = max(clip['evidence'], key=timeline_page.weight)
                if moment is not None:
                    app.show_moment(app.data.cards['Tracking'].device, moment)
                else:
                    app.show_moment(event['device'], event['start_s'], evidence=event, group=group)
            if allowed:
                theme.continue_row('Trim this clip', button=True)
                imgui.begin_disabled(app.busy or app.dialog is not None)
                if tips.button(f'Trim this clip##{number}'):
                    app.pick_trim(clip, number)
                imgui.end_disabled()
    if tips.header('Longest quiet stretches (min:sec)'):
        tips.text(', '.join(f'{recording_time(a)} to {recording_time(b)}' for a, b in data['quiet'][:5]) or 'None')


def share(app):
    from .sessions import pending_placements, rebuild_placements

    if app.result is None:
        tips.text('Open a recording first. Then you can save a copy with device identifiers replaced.')
        imgui.begin_disabled(app.busy or app.dialog is not None)
        if tips.button('Open recording'):
            app.pick_recording()
            app.wake()
        imgui.end_disabled()
        return
    tips.text('Save HTML pages and PNG images on this computer with tracker, station and receiver identifiers replaced.')
    tips.text('The pages still show room geometry and device paths. Review them before sharing.')
    imgui.begin_disabled(app.busy or app.dialog is not None)
    try:
        if pending_placements(app):
            rebuild_placements(app)
            return
        if tips.button('Save a shareable copy'):
            app.pick_share_folder()
    finally:
        imgui.end_disabled()
    if app.shared_path:
        imgui.spacing()
        if tips.button('Open export folder'):
            app.open_folder(app.shared_path)


def sessions(app):
    from .sessions import draw

    draw(app)


def diagnostic(app):
    laser = app.tab == 'Laser timing'
    page = 'light_planes.html' if laser else 'driver_log.html'
    tips.text('Check whether repeated laser readings followed a consistent timing pattern.' if laser else
              'Review tracking interruptions, recovery and rejected light. Live logs and replay use different clocks.')
    if tips.button('Open full evidence'):
        app.open_report(page)
        app.wake()
    said = set()  # several devices can have the same thing to try
    for i, (row, who, _) in enumerate(app.data.summary):
        if row.target.partition('#')[0] == page:
            imgui.separator()
            tips.text(' / '.join(filter(None, (who, row.source))))
            tips.text(row.observation)
            if row.test not in said:
                tips.text(row.test)
            said.add(row.test)
            if tips.button(f'Show what happened##{i}'):
                app.open_report(row.target)
                app.wake()


TABS = {
    'Home': home.draw,
    'Overview': overview,
    'Timeline': activity,
    'Base stations': base_stations,
    'Body map': body_map,
    '3D room': view3d.draw,
    'Body': body,
    'Tracker map': body_map,
    'Tracker health': tracker_health,
    'Tracker battery': battery.draw,
    'Wireless loss': radio,
    'Live overlay': live.draw,
    'Export/Share': share,
    'Radio over time': radio_over_time.draw,
    'Sessions': sessions,
    'Base station details': base_stations,
    'Reflections': reflections,
    'Laser timing': diagnostic,
    'Driver events': diagnostic,
    'Replay settings': replay_settings,
    home.HELP: tips.draw,
    'Another version': try_version.page,
}


def _check_summary(app, name):
    check = home.timeline_check(app) if name == 'Timeline' else app.data.cards[name]
    if not app.brief or name == 'Timeline' and check is not app.data.cards[name]:
        tips.text(f'{check.rating}   /   {check.headline}')
    if name == 'Timeline' and check is not app.data.cards[name]:
        saved = len(app.data.activity['clips'])
        unit = 'clip' if saved == 1 else 'clips'
        tips.text(f'The saved report contains {saved} {unit} using the original settings.')
    if tips.header('What this means and what to try'):
        tips.text(check.meaning)
        tips.text(check.attempt)
        if check.standing:  # A stored layout leads this card. What the placements need is said here as well.
            from walkthrough.verdicts import trackers

            placed = trackers(app.data.body)
            tips.text(f'{placed.headline} {placed.meaning}')
            tips.text(placed.attempt)
    _guide(app, name)


def _overview_details(app):
    imgui.begin_disabled(app.busy or app.dialog is not None)
    if tips.button('Open recording'):
        app.pick_recording()
        app.wake()
    imgui.end_disabled()
    for note in app.data.warnings:
        tips.colored(theme.WARN, note)
    _answer(app, app.data.cards['Tracking'], brief=True)
    _overview_rest(app)


def draw(app):
    from . import first_look

    if app.player is not None:
        watch.draw(app)
        return
    if app.tab == 'Overview' and first_look.draw(app):
        return
    if (app.tab == 'Timeline' and app.data and app.result and not app.anonymize
            and not app.result.synthetic and not app.result.anonymized):
        from . import takes

        if takes.draw(app):
            return
    found = finding.find(app)
    if found is None:
        page(app)
        return
    if app.tab == 'Overview':
        name = 'Demo recording' if app.result.synthetic else str(app.data.body.get('recording') or 'Recording')
        theme.heading('Overview', theme.emphasis())
        if (app.anonymize and not app.result.synthetic
                or imgui.calc_text_size(name).x > imgui.get_content_region_avail().x - 170*theme.scale()):
            name = 'Recording'
        theme.beside_heading(name, theme.emphasis())
        imgui.spacing()
    if app.tab == 'Overview' or (app.tab == 'Timeline' and app.tab not in app.expanded):
        if event := watch.selection(app):
            action = finding.Action('Watch it', lambda: watch.open_clip(app, event), keep=True)
            found = replace(found, actions=(action, *found.actions))
    finding.draw(app, found, lambda: page(app, brief=True))


def page(app, *, brief=False):
    """The full page. A brief one leaves out the answer that its card already shows."""
    from . import first_look
    from .sessions import pending_placements, rebuild_placements

    app.brief = brief
    tab = app.tab
    views = home.VIEWS.get(tab, {})
    if tab == 'Overview' and not (brief and app.can_try_version):
        views = {}  # nothing to choose from: no recording to replay, or a window too small for the card
    for index, (target, label) in enumerate(views.items()):
        if index:
            theme.continue_row(label, button=True)
        if tab == target:
            imgui.push_style_color(imgui.Col_.button, (.21, .44, .38, 1.))
        if tips.button(label):
            app.navigate(target)
        if tab == target:
            imgui.pop_style_color()
    needs_data = tab in {'Timeline', 'Body', 'Body map', 'Tracker map', 'Wireless loss', 'Base stations',
                         'Base station details', '3D room', 'Laser timing', 'Driver events', 'Tracker health',
                         'Tracker battery', 'Another version'}
    if app.data is None and app.checking_recording and (needs_data or tab == 'Export/Share'):
        tips.text('Your results will appear here when the replay finishes.')
        return
    if app.data is None and needs_data:
        if not first_look.instead(app):
            tips.text('Open a recording on Home or Overview to see results.')
        return
    # The maps group by body part and both diagnostic pages include placement labels.
    if tab in ('Body map', 'Tracker map', 'Driver events', 'Laser timing', 'Tracker health', 'Tracker battery',
               'Another version') and pending_placements(app):
        rebuild_placements(app)
        return
    if app.data and tab not in ('Home', 'Overview', 'Body'):
        for name, route in home.DESTINATIONS.items():
            if route == tab:
                _check_summary(app, name)
    TABS[tab](app)
