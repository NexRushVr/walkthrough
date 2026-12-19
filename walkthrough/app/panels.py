"""Render a completed Walkthrough report in the desktop tabs."""

from dataclasses import dataclass
from functools import cached_property
import json

from imgui_bundle import IM_COL32, imgui, implot
import numpy as np

from walkthrough import replay
from walkthrough.report import check_report, pct, validated_reports

from . import live, radio as radio_over_time, theme, view3d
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
    return dict(duration=room['duration'], path_count=len(room['paths']),
                bases={key: dict(position=base['position']) for key, base in room['bases'].items()},
                reflections=dict(note=reflections['note'], surface_count=len(reflections['surfaces']),
                                 hit_count=len(reflections['hits'])))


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
    _roll: tuple | None = None
    _clips: tuple = ()

    @cached_property
    def activity_image(self):
        return activity_image(self.activity['devices'])

    def clips(self, roll):
        if roll != self._roll:
            from walkthrough import timeline, timeline_page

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
                    label = (f"#{number}  {clip['start_s']:.2f} to {clip['end_s']:.2f} s. "
                             + timeline_page.evidence(strongest))
                    rows.append((number, label, clip))
                groups.append((summary, f'{title} ({len(clips)})', rows))
            self._clips, self._roll = tuple(groups), roll
        return self._clips

    @cached_property
    def role_scores(self):
        return [
            (serial, row['guess'], f'{row["confidence"]:.0%}', _number(ev['pose_s'], ' s'),
             _number(ev['height_m'], ' m', 2), _number(ev['gyro_rms_dps'], ' deg/s'))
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
             _number(row['missing_pct'], '%', 2) if row.get('motion_measured', True) else 'Insufficient evidence',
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
        from walkthrough.findings import PAGES, summarize

        pages = ['index.html', *(name for name, _ in PAGES)]
        reports, extras = validated_reports(result.out, pages=pages)
        body, radio, coverage, planes, driver = reports
        room = room_summary(result.out / 'room3d.html')
        timelines = {}
        for serial, row in radio['devices'].items():
            bins = row['time_counts'] if row.get('motion_measured', True) else []
            seconds = np.array([i * radio['time_bin_s'] for i, _, _ in bins], dtype=float)
            loss = np.array([float('nan') if not received + missing else pct(missing, received + missing)
                             for _, received, missing in bins], dtype=float)
            timelines[serial] = seconds, loss
        summary = summarize(body, radio, coverage, planes, driver)
        return cls(body, radio, coverage, room, timelines, summary, extras['timeline'], extras['role_map'])


def _table(name, columns, rows):
    if imgui.begin_table(name, len(columns), theme.TABLE_FLAGS):
        for column in columns:
            imgui.table_setup_column(column)
        imgui.table_headers_row()
        for row in rows:
            imgui.table_next_row()
            for item in row:
                imgui.table_next_column()
                imgui.text_unformatted(str(item))
        imgui.end_table()


def _number(value, unit='', digits=1):
    return f'{value:.{digits}f}{unit}' if value is not None else '-'


def overview(app):
    imgui.begin_disabled(app.busy or app.dialog is not None)
    if imgui.button('Open recording or bug report'):
        app.pick_recording()
    imgui.same_line()
    if imgui.button('Try the demo'):
        app.start_demo()
    imgui.same_line()
    if imgui.button('Browse for lhtool.exe'):
        app.pick_lhtool()
    if app.lhtool:
        imgui.same_line()
        if imgui.button('Search for lhtool automatically'):
            app.forget_lhtool()
    if app.result:
        if imgui.button('Open index'):
            app.open_report('index.html')
        imgui.same_line()
        if imgui.button('Driver log and tracking losses'):
            app.open_report('driver_log.html')
        imgui.same_line()
        if imgui.button('Laser planes'):
            app.open_report('light_planes.html')
    if imgui.button('Open bug reports folder'):
        app.open_folder(app.bug_reports if app.bug_reports.is_dir() else app.recordings)
    if imgui.radio_button('Use saved analysis', app.use_saved):
        app.choose_use_saved(True)
    imgui.same_line()
    if imgui.radio_button('Re-run from scratch', not app.use_saved):
        app.choose_use_saved(False)
    if imgui.button('Clear saved analyses'):
        app.clear_analyses()
    imgui.text_wrapped('Saved analyses include private tracking data, even for anonymous reports. '
                       'Re-running skips both reading and saving.')
    if imgui.collapsing_header('Advanced'):
        priorities = replay.REPLAY_PRIORITIES
        changed, index = imgui.combo('Replay speed', priorities.index(app.replay_priority),
                                     [name.title() for name in priorities])
        if changed:
            app.choose_replay_priority(priorities[index])
        imgui.text_wrapped('Background gives other apps priority. Fast gives replay more CPU time when busy.')
        if imgui.button('Choose scratch folder'):
            app.pick_scratch()
        imgui.same_line()
        if imgui.button('Choose reflections JSON'):
            app.pick_reflections()
        imgui.text_wrapped('Scratch folder selected' if app.anonymize else f'Temporary files: {app.scratch}')
    imgui.end_disabled()
    if app.tool_info:
        imgui.text_wrapped(app.tool_info)
        if app.driver_info:
            # The live SteamVR driver beside the tool. A mismatch is a warning, never a stop.
            matched = app.driver_info.endswith(replay.DRIVER_MATCH)
            if not matched:
                imgui.push_style_color(imgui.Col_.text, theme.WARN)
            imgui.text_wrapped(app.driver_info)
            if not matched:
                imgui.pop_style_color()
    elif app.lhtool:
        imgui.text_wrapped('Replay tool selected' if app.anonymize else f'Replay tool: {app.lhtool}')
    for note in (app.tool_note, app.tool_warning):
        if note:
            imgui.push_style_color(imgui.Col_.text, theme.WARN)
            imgui.text_wrapped(note)
            imgui.pop_style_color()
    if app.reflections:
        imgui.text_wrapped('Reflections selected' if app.anonymize else f'Reflections for next run: {app.reflections.name}')
    if app.error:
        imgui.push_style_color(imgui.Col_.text, theme.BAD)
        imgui.text_wrapped(app.status)
        imgui.pop_style_color()
    if app.checks and (app.busy or app.error or imgui.collapsing_header('Preflight')):
        for check in app.checks:
            imgui.text_wrapped(check)
    if app.busy:
        imgui.text_wrapped(app.status)
        return
    if app.data is None:
        imgui.text_wrapped('Open a bug-report zip with its recording and room map, open a single .lhraw recording '
                           '(Walkthrough uses your saved room map and shows a warning if there is no map beside it), '
                           'or drop a recording together with its roommap.json.')
        return
    from walkthrough.findings import CLOCKS, FINDING

    data = app.data
    imgui.spacing()
    imgui.separator_text('What went wrong?')
    if app.result.room_note:
        imgui.push_style_color(imgui.Col_.text, theme.WARN)
        imgui.text_wrapped(app.result.room_note)
        imgui.pop_style_color()
    imgui.text_wrapped(CLOCKS)
    for i, (row, who, role_link) in enumerate(data.summary):
        if i == 1 and not imgui.collapsing_header('Other checks'):
            break
        imgui.push_id(i)
        imgui.text_colored(theme.WARN if row.state == FINDING else theme.ACCENT, row.state)
        imgui.text_wrapped(' / '.join(filter(None, (who, row.source))))
        imgui.text_wrapped(row.observation)
        imgui.text_wrapped(f'Next test - {row.test}')
        if imgui.button('See evidence'):
            app.open_report(row.target)
        if role_link:
            imgui.same_line()
            if imgui.button('Check body role'):
                app.open_report(role_link)
        imgui.pop_id()
        imgui.spacing()
    imgui.separator_text('Session')
    duration = float(data.room['duration'])
    _table('session', ('Field', 'Value'), (
        ('Recording', data.body['recording']), ('Duration', f'{duration / 60:.1f} min ({duration:g} s)'),
        ('Tracked devices', len(data.body['devices'])), ('Wireless devices', len(data.radio['devices'])),
        ('Base stations', len(data.coverage['bases'])),
        ('Floor', _number(data.coverage['floor']['y_m'], ' m', 2)),
    ))
    imgui.spacing()
    if len(data.coverage['bases']) == 1:
        imgui.text_colored(theme.WARN, 'One base station in this session')


def body(app):
    devices = app.data.body['devices']
    if not any(row['evidence']['pose_s'] for row in devices.values()):
        imgui.text_disabled('Not enough valid poses to infer body roles.')
    else:
        imgui.text_wrapped('Body roles and confidence scores are inferred from recorded motion and replay poses.')
        _table('roles', ('Device', 'Likely role', 'Score', 'Pose time', 'Height', 'Gyro RMS'), app.data.role_scores)
        imgui.spacing()
        imgui.separator_text('Motion evidence')
        _table('motion', ('Device', 'Model', 'Below head', 'Horizontal swing', 'P95 position spread'),
               app.data.motion_rows)
    if imgui.button('Open body report'):
        app.open_report('body_roles.html')


def body_map(app):
    data = app.data.roles
    imgui.text_wrapped('Per body role: seconds with a known position, seconds with fewer than two contributing base '
                       'stations, and replay tracking-loss starts placed by last known position. Cells never visited '
                       'are unknown. Roles are guesses unless confirmed. Times for a role add up over all of its devices, '
                       'so they can exceed the session length, and rates are per occupied device-minute.')
    if not data['coverage_measured']:
        from walkthrough.light_planes import LH2_REQUIRED

        imgui.text_wrapped(f'Coverage was not measured: no recorded light. {LH2_REQUIRED}')
    elif data['base_count'] == 1:
        imgui.text_colored(theme.WARN, 'One base station: every measured second counts as weak coverage.')
    _table('body-map', ('Role', 'Devices', 'Dwell (s)', 'Cells', 'Weak (s) of measured', 'Loss starts', 'Per device-minute'),
           app.data.map_rows)
    imgui.spacing()
    imgui.separator_text('Totals check')
    for line in app.data.map_checks:
        imgui.text_wrapped(line)
    if imgui.button('Open body-part map'):
        app.open_report('role_map.html')


def radio(app):
    devices = app.data.radio['devices']
    if not devices:
        imgui.text_disabled('No wireless devices in this recording.')
    else:
        imgui.text_wrapped('Motion loss is missing / (received + missing) samples. Radio loss is failed / attempted '
                           'exchanges. Only gaps up to 0.2 s with a position appear on the map.')
        if note := app.data.radio.get('position_note'):
            imgui.text_wrapped(note)
        _table('wireless', ('Device', 'Receiver', 'Samples', 'Missing', 'Loss', 'Hot spots'), app.data.wireless_rows)
        imgui.spacing()
        imgui.separator_text('Loss over time')
        names = app.data.wireless_names
        imgui.set_next_item_width(imgui.get_font_size() * 22)
        _, app.radio_device = imgui.combo('Device', app.radio_device, names)
        serial = names[app.radio_device]
        row = devices[serial]
        seconds, loss = app.data.timelines[serial]
        maximum = app.data.loss_maxima[serial]
        if maximum is not None and implot.begin_plot('##wireless-timeline', (-1, imgui.get_font_size() * 15),
                                                     implot.Flags_.no_legend):
            try:
                implot.setup_axes('Session time (s)', 'Missing (%)')
                implot.setup_axes_limits(0, max(seconds[-1], app.data.radio['time_bin_s']),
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
            imgui.text_disabled('Not enough motion samples to plot loss.')
        bearing = row['direction'].get('bearing_deg')
        if bearing is not None:
            imgui.text_unformatted(f'Estimated receiver bearing: {bearing:.0f} deg')
        else:
            imgui.text_wrapped(row['direction'].get('reason') or 'Not enough data to estimate receiver bearing.')
    if imgui.button('Open radio report'):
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
        _table('stations', ('Base station', 'Channel', 'Sweeps seen', 'Expected', 'Lit voxels', 'Shadow voxels'), app.data.station_rows)
        if not any(base['lit_voxels'] or base['shadow_voxels'] for base in bases.values()):
            imgui.text_disabled('Not enough data to classify any voxels as lit or shadowed.')
        imgui.spacing()
        imgui.separator_text('Inferred blockers')
        if app.data.blocker_rows:
            _table('blockers', ('Base', 'Confidence', 'Room position (m)', 'Shadow rays', 'Clear rays'),
                   app.data.blocker_rows)
        else:
            imgui.text_disabled('No blocker passed the clearance checks.')
    if imgui.button('Open coverage report'):
        app.open_report('occlusion_map.html')


def reflections(app):
    layer = app.data.room['reflections'] if app.data is not None else None
    if layer and layer['note'] != 'None found. No reflections JSON supplied.':
        imgui.text_wrapped(layer['note'])
        _table('reflected', ('Layer', 'Count'), (('Fitted surfaces', layer['surface_count']),
                                                 ('Sampled hit locations', layer['hit_count'])))
        if imgui.button('Open reflections in 3D view'):
            app.open_report('room3d.html')
    else:
        imgui.text_colored(theme.WARN, 'No reflections layer loaded')
        imgui.text_wrapped('Walkthrough displays a reflections JSON made by a separate analyzer. Load one on Overview before opening a recording.')


def activity(app):
    data = app.data.activity
    if imgui.button('Open Timeline report'):
        app.open_report('timeline.html')
    imgui.text_wrapped('Still (slate), light (green), active (blue), fast (orange), unknown (gray)')
    duration = data['duration_s'] or 1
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
            imgui.set_tooltip(f"{t} s, {row['bins'][min(t, len(row['bins'])-1)]['activity']}")
    imgui.text_wrapped('Longest quiet stretches (seconds)')
    if data.get('unplaced_problems'):
        imgui.text_colored(theme.WARN, timeline_page.unplaced_warning(data['unplaced_problems']))
    imgui.text_wrapped(', '.join(f'{a:g} to {b:g}' for a, b in data['quiet'][:5]) or 'None')
    pre, post = app.clip_roll
    _, pre = imgui.slider_float('Pre-roll (s)', pre, 0., 120., '%.1f')
    _, post = imgui.slider_float('Post-roll (s)', post, 0., 120., '%.1f')
    app.clip_roll = pre, post
    allowed = app.result.source is not None and not (app.anonymize or app.result.synthetic)
    imgui.text_wrapped('Private ZIPs include extra replay warm-up, starting at 15 s and extending back to '
                       'the recording start if needed. The entire displayed range must pass parity.'
                       if allowed else 'Open the original in private mode to trim.')
    for summary, title, clips in app.data.clips(app.clip_roll):
        if summary:
            imgui.text_wrapped(summary)
        imgui.separator_text(title)
        for number, label, clip in clips:
            imgui.text_wrapped(label)
            if allowed:
                imgui.begin_disabled(app.busy or app.dialog is not None)
                if imgui.button(f'Trim this clip##{number}'):
                    app.pick_trim(clip, number)
                imgui.end_disabled()


def share(app):
    imgui.text_wrapped('Share creates a local HTML bundle and PNGs with tracker, base and receiver identifiers replaced.')
    imgui.text_wrapped('The pages still show room geometry and device paths. Review them before sharing.')
    imgui.begin_disabled(app.result is None or app.busy or app.dialog is not None)
    if imgui.button('Share'):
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
    'Overview': overview,
    'Live overlay': live.draw,
    'Timeline': activity,
    'Body': body,
    'Body map': body_map,
    'Wireless loss': radio,
    'Radio over time': radio_over_time.draw,
    'Base stations': base_stations,
    '3D room': view3d.draw,
    'Reflections': reflections,
    'Sessions': sessions,
    'Export/Share': share,
}


def draw(app):
    if app.data is None and app.tab in {'Timeline', 'Body', 'Body map', 'Wireless loss', 'Base stations', '3D room'}:
        imgui.text_disabled('Open a recording or bug report on Overview to see results.')
    else:
        TABS[app.tab](app)
