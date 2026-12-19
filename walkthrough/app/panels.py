"""Render a completed Walkthrough report in the desktop tabs."""

from dataclasses import dataclass, field
from functools import cached_property
import json

from imgui_bundle import IM_COL32, imgui, implot
import numpy as np

from walkthrough import replay
from walkthrough.report import check_report, pct, recording_time, validated_reports

from . import home, live, radio as radio_over_time, theme, view3d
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
                   bases={key: dict(position=base['position']) for key, base in room['bases'].items()},
                   reflections=dict(note=reflections['note'], surface_count=len(reflections['surfaces']),
                                    hit_count=len(reflections['hits'])))
    return summary, reflections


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
    _roll: tuple | None = None
    _clips: tuple = ()

    @cached_property
    def activity_image(self):
        return activity_image(self.activity['devices'])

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
                    strongest = max(clip['evidence'], key=lambda e: e['severity'])
                    start, end = timeline_page.clip_times(clip['start_s'], clip['end_s'])
                    label = f"#{number}  {start} - {end}    " + timeline_page.evidence(strongest)
                    # Keep the Overview interruption visible even when another event is stronger.
                    moment = None
                    if field == 'clips' and tracking and tracking.clip and tracking.moment is not None:
                        match = next((e for e in clip['evidence'] if e['kind'] == 'loss'
                                      and e['device'] == tracking.device
                                      and abs(e['start_s'] - tracking.moment) < .00001), None)
                        if match:
                            moment = tracking.moment
                            if match is not strongest:
                                label += '\n' + timeline_page.evidence(match)
                    rows.append((number, label, clip, moment))
                groups.append((summary, f'{title} ({len(clips)})', rows))
            self._clips, self._roll = tuple(groups), roll
        return self._clips

    @cached_property
    def role_scores(self):
        return [
            (serial, row.get('confirmed_role') or row['guess'],
             'Confirmed' if row.get('confirmed_role') else f'{row["confidence"]:.0%} guess',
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
             _number(row['missing_pct'], '%', 2) if row.get('motion_measured', True) else 'Not measured',
             _number(row['radio_exchange'].get('mean_loss_pct'), '%', 2) if row.get('radio_exchange')
             else 'Not measured',
             sum(int(cell[4]) for cell in row['floor_cells']) if row.get('motion_measured', True) else '-')
            for serial, row in self.radio['devices'].items()
        ]

    @cached_property
    def station_rows(self):
        return [
            (name, base['channel'] or '-', f'{sum(d["seen"] for d in base["devices"]):,}',
             f'{sum(d["expected"] for d in base["devices"]):,}', base['lit_voxels'], base['shadow_voxels'])
            for name, base in self.coverage['bases'].items()
        ]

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
    def loss_maxima(self):
        maxima = {}
        for name, (_, loss) in self.timelines.items():
            observed = loss[np.isfinite(loss)]
            maxima[name] = observed.max() if observed.size else None
        return maxima

    @cached_property
    def blocker_rows(self):
        return [(name, b['confidence'], ', '.join(f'{v:.2f}' for v in b['xyz_m']), b['shadow_rays'], b['lit_rays'])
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
        return cls(body, radio, coverage, room, timelines, summary, activity, roles, cards, warnings)


def _number(value, unit='', digits=1):
    return f'{value:.{digits}f}{unit}' if value is not None else '-'


def _facts(facts):
    k = theme.scale()
    width = max(1, imgui.get_content_region_avail().x)
    if width < 740*k:
        for label, value in facts:
            imgui.text_wrapped(f'{label}   {value}')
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


def _answer(app, result):
    from walkthrough import role_map

    k = theme.scale()
    draw = imgui.get_window_draw_list()
    x, y = imgui.get_cursor_screen_pos()
    width = home.badge(draw, result.rating, x, y+21*k)
    imgui.dummy((width, 42*k))
    imgui.same_line()
    imgui.align_text_to_frame_padding()
    imgui.text_colored(theme.ACCENT, 'Replay tracking')
    imgui.push_font(theme.emphasis(True))
    imgui.text_wrapped(result.headline)
    imgui.pop_font()
    if result.device:
        imgui.align_text_to_frame_padding()
        imgui.text_wrapped(f'{result.device}     {result.placement}')
        if imgui.get_content_region_avail().x > 600*k:
            imgui.same_line()
        if imgui.button('Check tracker placement'):
            app.navigate('Body')
    _facts(result.facts)
    for heading, text in [('What this means', result.meaning), ('What to try', result.attempt)]:
        imgui.spacing()
        theme.heading(heading, theme.emphasis())
        imgui.text_wrapped(text)
    imgui.spacing()
    wide = imgui.get_content_region_avail().x >= 650*k
    if app.data.activity:
        imgui.push_style_color(imgui.Col_.button, (.53, .74, 1., 1.))
        imgui.push_style_color(imgui.Col_.text, (.04, .08, .14, 1.))
        if imgui.button('Show on timeline', (194*k, 40*k)):
            app.timeline_focus = result.moment if result.clip else None
            app.navigate('Timeline')
        imgui.pop_style_color(2)
        if wide:
            imgui.same_line()
    if result.spot in role_map.ROLES:
        if imgui.button('See last known spot', (208*k, 40*k)):
            app.open_report(f'role_map.html#role-{result.spot}')
            app.wake()
        if wide:
            imgui.same_line()
    if imgui.button('Open full report', (176*k, 40*k)):
        app.open_report('index.html')
        app.wake()


def _setup(app):
    imgui.begin_disabled(app.busy or app.dialog is not None)
    if imgui.button('Try the demo'):
        app.start_demo()
    if imgui.get_content_region_avail().x > 380*theme.scale():
        imgui.same_line()
    if imgui.button('Choose replay tool...'):
        app.pick_lhtool()
    if app.lhtool:
        if imgui.button('Search for lhtool automatically'):
            app.forget_lhtool()
    if app.result:
        if imgui.button('Driver log and tracking interruptions'):
            app.open_report('driver_log.html')
        if imgui.button('Laser timing'):
            app.open_report('light_planes.html')
    if imgui.button('Open bug reports folder'):
        app.open_folder(app.bug_reports if app.bug_reports.is_dir() else app.recordings)
    if imgui.radio_button('Use saved analysis', app.use_saved):
        app.choose_use_saved(True)
    if imgui.get_content_region_avail().x > 380*theme.scale():
        imgui.same_line()
    if imgui.radio_button('Re-run from scratch', not app.use_saved):
        app.choose_use_saved(False)
    if imgui.button('Clear saved analyses'):
        app.clear_analyses()
    imgui.text_wrapped('Saved analyses include private tracking data, even for anonymous reports. '
                       'Re-running skips both reading and saving.')
    priorities = replay.REPLAY_PRIORITIES
    imgui.set_next_item_width(min(imgui.get_content_region_avail().x, 220*theme.scale()))
    changed, index = imgui.combo('Replay speed', priorities.index(app.replay_priority),
                                 [name.title() for name in priorities])
    if changed:
        app.choose_replay_priority(priorities[index])
    imgui.text_wrapped('Background gives other apps priority. Fast gives replay more CPU time when busy.')
    if imgui.button('Choose scratch folder'):
        app.pick_scratch()
    if imgui.button('Choose reflections JSON'):
        app.pick_reflections()
    imgui.text_wrapped('Scratch folder selected' if app.anonymize else f'Temporary files: {app.scratch}')
    imgui.end_disabled()
    if app.tool_info and not (app.tool_note or app.tool_warning):
        imgui.text_wrapped(app.tool_info)
    elif app.lhtool and not app.tool_info:
        imgui.text_wrapped('Replay tool selected' if app.anonymize else f'Replay tool: {app.lhtool}')
    if app.reflections:
        imgui.text_wrapped('Reflections selected' if app.anonymize else f'Reflections for next run: {app.reflections.name}')


def overview(app):
    data = app.data
    k = theme.scale()
    width = imgui.get_content_region_avail().x
    theme.heading('Overview', theme.emphasis())
    if data and width > 640*k:
        imgui.same_line()
        name = str(data.body.get('recording') or 'Recording')
        if imgui.calc_text_size(name).x > width - 340*k:
            name = 'Recording'
        imgui.text_colored(theme.ACCENT, name + '   /   Replay')
    if width > 350*k:
        imgui.same_line(imgui.get_cursor_pos_x() + width - 172*k)
    imgui.begin_disabled(app.busy or app.dialog is not None)
    if imgui.button('Open recording', (172*k, 36*k)):
        app.pick_recording()
        app.wake()
    imgui.end_disabled()
    imgui.separator()
    if data:
        result = data.cards['Tracking']
        _answer(app, result)
        for note in (result.warning, app.result.room_note, *data.warnings):
            if note:
                imgui.push_style_color(imgui.Col_.text, theme.WARN)
                imgui.text_wrapped(note)
                imgui.pop_style_color()
    if app.tool_info and app.driver_info:
        matched = app.driver_info.endswith(replay.DRIVER_MATCH)
        imgui.push_style_color(imgui.Col_.text, theme.ACCENT if matched else theme.WARN)
        imgui.text_wrapped(app.driver_info)
        imgui.pop_style_color()
    if app.tool_info and (app.tool_note or app.tool_warning):
        imgui.text_wrapped(app.tool_info)
    for note in (app.tool_note, app.tool_warning):
        if note:
            imgui.push_style_color(imgui.Col_.text, theme.WARN)
            imgui.text_wrapped(note)
            imgui.pop_style_color()
    if app.error or app.busy:
        imgui.push_style_color(imgui.Col_.text, theme.BAD if app.error else theme.ACCENT)
        imgui.text_wrapped(app.status)
        imgui.pop_style_color()
    if data:
        imgui.spacing()
        if imgui.collapsing_header('Details     /     Other checks, recording length and devices'):
            _details(app)
    else:
        imgui.text_wrapped('Open a bug-report ZIP with its recording and room map, or drop a recording with '
                           'roommap.json. For a recording alone, Walkthrough may use the current room map.')
    expert = not data or imgui.collapsing_header('Expert     /     Driver events, laser timing and setup')
    if expert:
        if data:
            from walkthrough.findings import CLOCKS

            imgui.text_wrapped(CLOCKS)
        _setup(app)
    if app.checks and (app.busy or app.error or (expert and imgui.collapsing_header('Preflight'))):
        for check in app.checks:
            imgui.text_wrapped(check)


def _details(app):
    data = app.data
    imgui.text_wrapped('Missing motion samples are gaps in movement data. Failed radio exchanges are reported '
                       'by the receiver. Neither count measures tracking interruptions.')
    for i, (row, who, role_link) in enumerate(data.summary):
        imgui.push_id(i)
        imgui.text_colored(theme.WARN if row.state == 'Worth checking' else theme.ACCENT, row.state)
        imgui.text_wrapped(' / '.join(filter(None, (who, row.source))))
        imgui.text_wrapped(row.observation)
        imgui.text_wrapped(f'What to try - {row.test}')
        if imgui.button('Show what happened'):
            app.open_report(row.target)
        if role_link:
            if imgui.get_content_region_avail().x >= 440*theme.scale():
                imgui.same_line()
            if imgui.button('Check tracker placement'):
                app.open_report(role_link)
        imgui.pop_id()
        imgui.spacing()
    imgui.separator_text('Session')
    theme.table('session', ('Field', 'Value'), (
        ('Recording', data.body['recording']), ('Duration', recording_time(data.room['duration'])),
        ('Tracked devices', len(data.body['devices'])), ('Wireless devices', len(data.radio['devices'])),
        ('Base stations', len(data.coverage['bases'])),
        ('Floor', _number(data.coverage['floor']['y_m'], ' m', 2)),
    ))


def body(app):
    devices = app.data.body['devices']
    if not any(row['evidence']['pose_s'] for row in devices.values()):
        imgui.text_disabled('Too few known positions to guess where you wore the trackers.')
    else:
        imgui.text_wrapped('Placement guesses come from movement and replay positions. Check them against what you wore.')
        theme.table('roles', ('Device', 'Placement', 'Placement confidence', 'Time with a known position',
                              'Height', 'Typical rotation speed (°/s)'), app.data.role_scores)
        imgui.spacing()
    if imgui.collapsing_header('Details   /   Motion evidence'):
        theme.table('motion', ('Device', 'Model', 'Distance below head', 'Movement relative to head',
                               'Movement range covering 95% of positions (m)'), app.data.motion_rows)
    if imgui.button('Open placement report'):
        app.open_report('body_roles.html')


def body_map(app):
    data = app.data.roles
    if not data:
        imgui.text_wrapped('Not enough data to show the body map.')
        return
    imgui.text_wrapped('Each row shows time with a known position, time with light from fewer than two base '
                       'stations, and tracking interruptions placed by last known position. Cells never visited '
                       'are unknown. Roles are guesses unless confirmed. Times for a role add up over all of its devices, '
                       'so they can exceed the recording length.')
    if not data['coverage_measured']:
        from walkthrough.light_planes import LH2_REQUIRED

        imgui.text_wrapped(f'Coverage was not measured: no recorded light. {LH2_REQUIRED}')
    elif data['base_count'] == 1:
        imgui.text_colored(theme.WARN, 'With one base station, all measured time counts as limited coverage.')
    theme.table('body-map', ('Role', 'Devices', 'Time spent here (seconds)', 'Cells', 'Time with limited coverage',
                             'Tracking interruptions', 'Interruptions per tracked minute'),
                app.data.map_rows, (.8, 2.1, 1., .55, 1.1, 1.1, 1.2))
    imgui.spacing()
    checks = app.data.map_checks
    if any('Does not match' in line for line in checks) or imgui.collapsing_header('Expert   /   Totals check'):
        for line in checks:
            imgui.text_wrapped(line)
    if imgui.button('Open body-part map'):
        app.open_report('role_map.html')


def radio(app):
    devices = app.data.radio['devices']
    inline = bool(devices) and imgui.get_content_region_avail().x >= 36 * imgui.get_font_size()
    if not devices:
        imgui.text_disabled('No wireless devices in this recording.')
    else:
        imgui.text_wrapped('Missing motion samples are gaps in recorded movement. Receivers report failed radio '
                           'exchanges separately. Neither percentage measures tracking interruptions.')
        if imgui.collapsing_header('Details   /   Motion samples and radio exchanges by device'):
            imgui.text_wrapped('The map includes gaps up to 0.2 seconds with a known position.')
            if note := app.data.radio.get('position_note'):
                imgui.text_wrapped(note)
            theme.table('wireless', ('Device', 'Receiver', 'Received samples', 'Missing motion samples (Count)',
                                     'Missing motion samples (%)', 'Failed radio exchanges (%)', 'Hot spots'),
                        app.data.wireless_rows)
        interval = f"{app.data.radio['time_bin_s']:g} seconds per point"
        imgui.separator_text('Missing motion samples over time' + ('   /   ' + interval if inline else ''))
        if not inline:
            imgui.text_wrapped(interval)
        names = app.data.wireless_names
        imgui.set_next_item_width(min(imgui.get_font_size() * 22, imgui.get_content_region_avail().x * .7))
        _, app.radio_device = imgui.combo('Device', app.radio_device, names)
        if inline:
            imgui.same_line()
            if imgui.button('Open wireless details'):
                app.open_report('loss_map.html')
        serial = names[app.radio_device]
        row = devices[serial]
        seconds, loss = app.data.timelines[serial]
        maximum = app.data.loss_maxima[serial]
        if maximum is not None and implot.begin_plot('##wireless-timeline', (-1, imgui.get_font_size() * 12),
                                                     implot.Flags_.no_legend):
            try:
                end = max(seconds[-1], app.data.radio['time_bin_s'])
                implot.setup_axes('Time in recording (min:sec)', 'Missing motion samples (%)')
                implot.setup_axis_ticks(implot.ImAxis_.x1, 0., float(end), 6,
                                        [recording_time(i * end / 5) for i in range(6)], False)
                implot.setup_axes_limits(0, end,
                                         0, max(1, maximum * 1.2))
                implot.set_next_line_style(theme.ACCENT, 2)
                implot.set_next_marker_style(implot.Marker_.circle, 2)
                implot.plot_line('Missing motion samples', seconds, loss)
            finally:
                implot.end_plot()
        if not row.get('motion_measured', True):
            from walkthrough.loss_map import UNMEASURED

            imgui.text_wrapped(UNMEASURED)
        elif maximum is None:
            imgui.text_disabled('Too few motion samples to draw this graph.')
        bearing = row['direction'].get('bearing_deg')
        if bearing is not None:
            if row['direction'].get('confidence') in ('moderate', 'high'):
                imgui.text_wrapped(f"Possible receiver direction {bearing:.0f}° ({row['direction']['confidence']} confidence).")
            else:
                imgui.text_wrapped('Possible receiver direction is too uncertain to recommend moving it.')
                if imgui.collapsing_header('Expert   /   Direction estimate'):
                    imgui.text_unformatted(f'{bearing:.0f}°')
        else:
            imgui.text_wrapped(row['direction'].get('reason') or 'Not enough data to estimate receiver bearing.')
    if not inline and imgui.button('Open wireless details'):
        app.open_report('loss_map.html')


def base_stations(app):
    bases = app.data.coverage['bases']
    if not any(base['active_s'] for base in bases.values()):
        from walkthrough.light_planes import LH2_REQUIRED

        imgui.text_wrapped(LH2_REQUIRED)
    if not bases:
        imgui.text_disabled('No placed base stations in the saved room.')
    else:
        if len(bases) == 1:
            imgui.text_colored(theme.WARN, 'Coverage is from one base station.')
        imgui.text_wrapped('A sweep is a half turn. Seeing it requires light on two sensors. '
                           'Expected sweeps, shadows and blockers are inferred.')
        theme.table('stations', ('Base station', 'Channel', 'Laser passes detected', 'Expected passes',
                                  'Well-lit areas', 'Areas with very little detected light'), app.data.station_rows)
        if not any(base['lit_voxels'] or base['shadow_voxels'] for base in bases.values()):
            imgui.text_disabled('Too little data to tell which areas were lit or shadowed.')
        imgui.spacing()
        imgui.separator_text('Possible obstructions')
        if app.data.blocker_rows:
            theme.table('blockers', ('Base', 'Confidence', 'Room position (m)', 'Shadow rays', 'Clear rays'),
                        app.data.blocker_rows)
        else:
            imgui.text_disabled('No possible obstructions passed the clearance checks.')
    if imgui.button('Open coverage report'):
        app.open_report('occlusion_map.html')


def reflections(app):
    layer = app.data.room['reflections'] if app.data is not None else None
    if layer and layer['note'] != 'None found. No reflections JSON supplied.':
        imgui.text_wrapped(layer['note'])
        theme.table('reflected', ('Layer', 'Count'), (('Fitted surfaces', layer['surface_count']),
                                                      ('Sampled hit locations', layer['hit_count'])))
        if imgui.button('Open reflections in 3D view'):
            app.open_report('room3d.html')
    else:
        imgui.text_colored(theme.WARN, "Reflections haven't been checked")
        imgui.text_wrapped('Choose a reflections JSON from a separate analyzer in Overview under Expert before opening a recording.')


def activity(app):
    data = app.data.activity
    if not data:
        imgui.text_wrapped('Not enough data to show the timeline.')
        return
    if imgui.button('Open Timeline report'):
        app.open_report('timeline.html')
    duration = data['duration_s'] or 1

    def roll(label, value):
        width = imgui.get_content_region_avail().x
        if width < 25 * imgui.get_font_size():
            imgui.text_wrapped(label)
            label = '##' + label
        else:
            width *= .55
        imgui.set_next_item_width(width)
        return imgui.slider_float(label, value, 0., 120., '%.1f')[1]

    pre, post = app.clip_roll
    app.clip_roll = roll('Seconds to include before', pre), roll('Seconds to include after', post)
    allowed = app.result.source is not None and not (app.anonymize or app.result.synthetic)
    imgui.text_wrapped('Private ZIPs include extra replay warm-up, starting at 15 s and extending back to '
                       'the recording start if needed. The entire displayed range must pass parity.'
                       if allowed else 'Open the original in private mode to trim.')
    for summary, title, clips in app.data.clips(app.clip_roll):
        if summary:
            imgui.text_wrapped(summary)
        imgui.separator_text(title)
        for number, label, clip, moment in clips:
            imgui.text_wrapped(label)
            if moment is not None and moment == app.timeline_focus:
                imgui.set_scroll_here_y(.35)
                app.timeline_focus = None
            if allowed:
                imgui.begin_disabled(app.busy or app.dialog is not None)
                if imgui.button(f'Trim this clip##{number}'):
                    app.pick_trim(clip, number)
                imgui.end_disabled()

    if data.get('unplaced_problems'):
        from walkthrough.timeline_page import unplaced_warning

        imgui.push_style_color(imgui.Col_.text, theme.WARN)
        imgui.text_wrapped(unplaced_warning(data['unplaced_problems']))
        imgui.pop_style_color()
    if not imgui.collapsing_header('Movement by device and quiet stretches'):
        return
    imgui.text_wrapped('Still (slate), light (green), active (blue), fast (orange), unknown (gray)')
    for index, (name, row) in enumerate(data['devices'].items()):
        imgui.text_unformatted(f"{name} ({row['kind']})")
        start = imgui.get_cursor_screen_pos()
        width = max(1, imgui.get_content_region_avail().x)
        height = imgui.get_font_size() * .8
        imgui.dummy((width, height))
        if not imgui.is_item_visible():
            continue
        draw = imgui.get_window_draw_list()
        image = app.data.activity_image
        texture = app.textures.get(image) if app.textures else None
        if texture:
            v = (index + .5) / image.height
            draw.add_image(texture, start, (start.x + width, start.y + height),
                           (0, v), (duration / image.width, v))
        else:
            for i, b in enumerate(row['bins']):
                left = start.x + width * i / duration
                right = start.x + width * min(duration, i + 1) / duration
                draw.add_rect_filled((left, start.y), (right, start.y + height),
                                     IM_COL32(*ACTIVITY_COLORS[b['activity']]))
        if imgui.is_item_hovered() and row['bins']:
            t = int((imgui.get_mouse_pos().x - start.x) / width * duration)
            imgui.set_tooltip(f"{recording_time(t)}, {row['bins'][min(t, len(row['bins'])-1)]['activity']}")
    imgui.text_wrapped('Longest quiet stretches (min:sec)')
    imgui.text_wrapped(', '.join(f'{recording_time(a)} to {recording_time(b)}' for a, b in data['quiet'][:5]) or 'None')


def share(app):
    imgui.text_wrapped('Save HTML pages and PNG images on this computer with tracker, station and receiver identifiers replaced.')
    imgui.text_wrapped('The pages still show room geometry and device paths. Review them before sharing.')
    imgui.begin_disabled(app.result is None or app.busy or app.dialog is not None)
    if imgui.button('Save a shareable copy'):
        app.pick_share_folder()
    imgui.end_disabled()
    if app.shared_path:
        imgui.spacing()
        if imgui.button('Open export folder'):
            app.open_folder(app.shared_path)


def sessions(app):
    from .sessions import draw

    draw(app)


TABS = {
    'Home': home.draw,
    'Overview': overview,
    'Timeline': activity,
    'Base stations': base_stations,
    '3D room': view3d.draw,
    'Reflections': reflections,
    'Body': body,
    'Body map': body_map,
    'Wireless loss': radio,
    'Live overlay': live.draw,
    'Radio over time': radio_over_time.draw,
    'Sessions': sessions,
    'Export/Share': share,
}


def draw(app):
    if app.data is None and app.tab in {'Timeline', 'Body', 'Body map', 'Wireless loss', 'Base stations', '3D room'}:
        imgui.text_disabled('Open a recording on Home or Overview to see results.')
    else:
        if app.data and app.tab not in ('Home', 'Overview'):
            for name, tab in home.DESTINATIONS.items():
                if app.tab == tab:
                    check = app.data.cards[name]
                    imgui.text_wrapped(f'{check.rating}   /   {check.headline}')
                    if imgui.collapsing_header('What this means and what to try'):
                        imgui.text_wrapped(check.meaning)
                        imgui.text_wrapped(check.attempt)
        TABS[app.tab](app)
