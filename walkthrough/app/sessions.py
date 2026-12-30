"""Private Sessions tab. Reading the library requires an explicit action."""

from pathlib import PureWindowsPath

from imgui_bundle import imgui, portable_file_dialogs

from walkthrough import body_names, body_roles, catalog, compare, radio_link, reach, replay, report, verdicts

from . import home, safety, theme, tips
from .output import staged_output


def shown(value):
    """Display any stored text. Unpaired surrogates and NUL characters are escaped, never passed to ImGui."""
    return str(value).encode('utf-8', 'backslashreplace').decode('utf-8').replace('\0', '\\0')


def _location(label, path, stale):
    tips.colored(theme.WARN if stale else theme.ACCENT, label + (' (unverifiable)' if stale else ''))
    imgui.push_text_wrap_pos(0.)
    imgui.text_unformatted(shown(PureWindowsPath(path).name or path))
    imgui.pop_text_wrap_pos()
    if tips.button('Copy location'):
        imgui.set_clipboard_text(shown(path))
    theme.continue_row('Show full location', extra=imgui.get_frame_height())
    if imgui.tree_node('Show full location'):
        imgui.push_text_wrap_pos(0.)
        imgui.text_unformatted(shown(path))
        imgui.pop_text_wrap_pos()
        imgui.tree_pop()


# Hashes of library sources that have not changed since they were read, kept while the app runs. Without it
# every refresh and every save read every recording of the library again, about a second per gigabyte.
_HASHED = {}


class Sessions:
    def __init__(self, folder):
        self.folder = folder
        self.entries = {}
        self.labels = []
        self.link_labels = []
        self.device_labels = {}
        self.selection = 0
        self.states = {}
        self.bindings = {}
        self.links = []
        self.devices = {}
        self.reports = [0, 0]
        self.trackers = [0, 0]
        self.output = self.summary = self.notice = None
        self.badges = {}
        self.confirmed, self.recognized = {}, {}
        self.sort = 0
        self.cards = []
        self._layout = None
        self._focused_card = None
        self.edit_device = self.edit_role = 0
        self.edit_result = None
        self.priority = {}
        self.picked = False  # chosen in the folder dialog and not yet remembered

    def refresh(self, folder=None):
        # Publish a complete snapshot. A bad entry must not leave half a catalog in details().
        fresh = Sessions(folder or self.folder)
        fresh._read()
        self.__dict__.update(vars(fresh))

    def _remember(self, path, reports):
        body, radio, _, _, driver = reports
        catalog.apply_roles(body, self.entries)
        self.confirmed[path] = {name for name, row in body['devices'].items() if row.get('confirmed_role')}
        self.recognized[path] = {name for name, row in body['devices'].items() if body_names.part(row)}
        tracking = verdicts.tracking(driver.get('replay'), activity=radio)
        # The rating Home shows, which also covers jumps and long losses outside the recording.
        shown = verdicts.overview(body, driver, radio, None)
        self.priority[path] = shown.device if shown.kind else tracking.device
        wireless = verdicts._named_wireless(radio, body, driver.get('replay')).rating
        if wireless == verdicts.GOOD and radio_link.older(driver.get('replay')):
            wireless = verdicts.CHECK  # as it was, until opening the recording looks for dropouts
        self.badges[path] = shown.rating, wireless

    def _read(self, progress=None, cancel=None, preferred=None):
        self.entries = catalog.read(self.folder)
        for index, (key, entry) in enumerate(self.entries.items()):
            replay.check_cancel(cancel)
            if progress:
                progress('Verifying catalog links', .1 + .8 * index / len(self.entries))
            self.states[key] = state = catalog.status(key, entry, cancel, on_report=self._remember, known=_HASHED)
            for item in entry['copies']:
                path = item.get('report')
                if path and path not in state['unverifiable_reports']:
                    self.bindings[path] = key, item
        self.links = list(self.bindings)
        self._make_cards()
        self.labels = self._labels()
        if self.entries:
            self.select(0)
        if len(self.links) > 1:
            # Prefer a different recording over another report of the same recording.
            if preferred in self.links:
                self.reports[1] = self.links.index(preferred)
                self.reports[0] = self._other(self.reports[1])
            else:
                self.reports[1] = self._other(0)
            # Better and worse read from the older one to the newer one, in whichever order they were added.
            times = [self.entries[self.bindings[self.links[i]][0]]['capture_time'] for i in self.reports]
            if all(times) and times[0] > times[1]:
                self.reports.reverse()
            for path in (self.links[i] for i in self.reports):
                replay.check_cancel(cancel)
                self._cache_devices(path, self._devices(path))
            for side, index in enumerate(self.reports):
                self.trackers[side] = self._suggest(index)
            # Prefill the same private device if present. The player still confirms the pair.
            first, second = (self.device_labels[self.links[i]][0] for i in self.reports)
            device = first[self.trackers[0]]
            if device.startswith('LHR-') and device in second:
                self.trackers[1] = second.index(device)

    def _suggest(self, index):
        path = self.links[index]
        devices = self.device_labels[path][0]
        lead = self.priority.get(path)
        return devices.index(lead) if lead in devices else 0

    def _other(self, index):
        key = self.bindings[self.links[index]][0]
        return next((i for i, path in enumerate(self.links) if self.bindings[path][0] != key), int(index == 0))

    def _make_cards(self):
        self.link_labels = []
        self.cards = []
        linked = set()
        for index, path in enumerate(self.links):
            key = self.bindings[path][0]
            linked.add(key)
            self.cards.append((key, index))
            self.link_labels.append(self._title(key, index))
        self.cards.extend((key, None) for key in self.entries if key not in linked)
        self.sort_cards()

    def _title(self, key, index):
        entry = self.entries[key]
        date = (entry['capture_time'] or 'Unknown date').replace('T', ' ')
        number = f'#{index + 1}   ' if index is not None else ''
        return shown(f"{number}{date}   /   {report.recording_time(entry['duration_s'])}")

    def sort_cards(self):
        self._layout = None
        field = 'capture_time' if self.sort < 2 else 'duration_s'
        self.cards.sort(key=lambda card: self.entries[card[0]][field] or ('' if self.sort < 2 else 0),
                        reverse=self.sort in (0, 2))

    def select(self, index):
        self.selection = index
        self.key = list(self.entries)[index]

    def _labels(self):
        labels = []
        for key, entry in self.entries.items():
            label = f"{key[:12]}   {entry['capture_time'] or 'Unknown time'}   {report.recording_time(entry['duration_s'])}"
            if entry['map_mismatch']:
                label += '   Map mismatch'
            if catalog.invalid_map(entry):
                label += '   Invalid map'
            if catalog.warning(self.states[key]):
                label += '   unverifiable links'
            labels.append(shown(label))
        return labels

    def details(self, app=None):
        changed, index = tips.combo('Recording', self.selection, self.labels)
        if changed:
            self.select(index)
        entry, state = self.entries[self.key], self.states[self.key]
        imgui.text_unformatted(f"Verified copies: {state['copies']}   Devices: {len(entry['devices'])}")
        if catalog.invalid_map(entry):
            tips.text(catalog.map_reason(entry))
        for index, item in enumerate(entry['copies']):
            for field, label, stale in [('source', 'Recording file', 'stale_sources'),
                                        ('report', 'Report folder', 'unverifiable_reports')]:
                if field in item:
                    imgui.push_id(f'{index}-{field}')
                    try:
                        _location(label, item[field], item[field] in state[stale])
                        if field == 'report' and app is not None:
                            from . import report_link

                            report_link.draw(app, self.key, item[field])
                    finally:
                        imgui.pop_id()
            imgui.text_unformatted(shown(f"Map: {item['map_source']}   Build: {item['build'] or 'unknown'}"))
            if item.get('report') not in state['unverifiable_reports']:
                for row in item.get('worst_intervals', []):
                    label = {'tracking loss': 'Tracking interruption',
                             'position jump': 'Position jump',
                             'missing samples': 'Missing motion samples'}.get(row['metric'], row['metric'])
                    when = report.recording_time(row.get('start_s'), 2)
                    tips.text(shown(f"{row['device']}   {label}   {when}"))

    def load_link(self, path):
        reports = catalog.linked_report(*self.bindings[path])
        if reports is None:
            raise report.OldReport('Report link unverifiable. Refresh the catalog or select another report.')
        # A placement can change while this library stays open.
        catalog.apply_roles(reports[0], catalog.read(self.folder))
        return reports

    def _devices(self, path):
        rows = catalog.report_devices(self.load_link(path)[0])
        if not rows:
            raise report.OldReport('No devices in this linked report.')
        return {key: compare.role(row) for key, row in rows.items()}

    def _placement(self, path, name):
        role = self.devices[path][name]
        if role not in body_roles.ROLES:
            return 'Placement unknown'
        fact = 'confirmed' if name in self.confirmed[path] else 'recognized' if name in self.recognized.get(path, ()) else ''
        return f'{role.capitalize()} ({fact})' if fact else body_names.possibly(role)

    def _cache_devices(self, path, devices):
        if self.devices.get(path) is not devices:
            self.devices[path] = devices
            labels = [shown(f'{self._placement(path, name)} / {name}') for name in devices]
            self.device_labels[path] = list(devices), labels

    def _select_report(self, side, index, devices):
        self._cache_devices(self.links[index], devices)
        other = 1 - side
        if index == self.reports[other]:
            self.reports[other], self.trackers[other] = self.reports[side], self.trackers[side]
        self.reports[side], self.trackers[side] = index, self._suggest(index)
        self.output = self.summary = self.notice = None

    def pick(self, app, side, index):
        if app.busy:
            return
        path = self.links[index]
        if path in self.devices:
            self._select_report(side, index, self.devices[path])
        else:
            def load(progress, cancel):
                progress('Checking linked report', .2)
                devices = self._devices(path)
                replay.check_cancel(cancel)
                return 'sessions_devices', (side, index, devices)

            _start(app, load)

    def choose_device(self, app, side):
        label = 'AB'[side]
        # ImGui moves the second heading down to the text line that the first column ended on, which is lower after a
        # list. Both headings use that line, so they match.
        imgui.align_text_to_frame_padding()
        tips.colored(theme.ACCENT, ('Before', 'After')[side])
        changed, index = tips.combo('Report ' + label, self.reports[side], self.link_labels)
        if changed:
            self.pick(app, side, index)
        folder = self.links[self.reports[side]]
        devices, labels = self.device_labels[folder]
        space = imgui.calc_item_width() - imgui.get_frame_height() - 2 * imgui.get_style().frame_padding.x
        separate = any(imgui.calc_text_size(text).x > space for i in self.reports
                       for text in self.device_labels[self.links[i]][1])
        if separate:
            labels = [shown(device) for device in devices]
        changed, self.trackers[side] = tips.combo('Tracker ' + label, self.trackers[side], labels)
        if changed:
            self.output = self.summary = None
        device = devices[self.trackers[side]]
        if separate:
            tips.text(self._placement(folder, device))
        return folder, device

    def comparison(self, app):
        tips.text('Choose the same tracker and placement both times. Check any guesses against what you wore.')
        available = imgui.get_content_region_avail().x
        columns = 2 if available >= 820 * theme.scale() else 1
        # Share the narrower column's layout so both tracker IDs line up.
        style = imgui.get_style()
        width = max(80, int(available / columns - 2 * style.cell_padding.x - 94 * theme.scale()))

        def column(side):
            imgui.table_next_column()
            imgui.push_item_width(width)
            try:
                return self.choose_device(app, side)
            finally:
                imgui.pop_item_width()

        if not imgui.begin_table('before-after', columns):
            return
        try:
            a, x = column(0)
            b, y = column(1)
        finally:
            imgui.end_table()
        imgui.begin_disabled(a == b)
        try:
            confirmed = tips.button('Confirm pair and compare')
        finally:
            imgui.end_disabled()
        if confirmed and not app.busy:
            self.output = self.summary = None

            def compare_pair(progress, cancel):
                progress('Checking linked reports', .1)
                first = self.load_link(a)
                replay.check_cancel(cancel)
                second = self.load_link(b)
                replay.check_cancel(cancel)
                progress('Comparing reports', .5)
                try:
                    result = compare.analyze(first, second, [f'A:{x}=B:{y}'])
                except (AttributeError, TypeError, KeyError, IndexError, ArithmeticError) as error:
                    raise report.OldReport('Malformed linked report. Check both reports and try again.') from error
                replay.check_cancel(cancel)
                progress('Writing comparison', .9)
                output = catalog.check_location(app._report_output('comparison-'), forbid_catalog=True)
                with staged_output(output, cancel) as staged:
                    compare.write(result, staged)
                return 'sessions_compared', (output, result['summary'])

            _start(app, compare_pair)
        if self.summary:
            theme.continue_row('Open comparison folder', button=True)
            if tips.button('Open comparison folder'):
                app.open_folder(self.output)
            self.show_summary()

    def show_summary(self):
        if self.summary['caveats']:
            tips.colored(theme.WARN, safety.NOT_YET)
            for line in self.summary['caveats']:
                tips.text(line)
        else:
            colors = {'better': theme.GOOD, 'worse': theme.BAD, 'same': theme.ACCENT}
            for index, check in enumerate(self.summary['checks']):
                if index == 0:
                    imgui.push_font(theme.emphasis())
                tips.colored(colors.get(check['change'], theme.WARN), check['headline'])
                if index == 0:
                    imgui.pop_font()
            if self.summary.get('worn'):
                tips.text(self.summary['worn'])
        if light := self.summary.get('two_stations'):
            show_light(light, compare.about_light(self.summary))
        tips.text(compare.REPEAT)

    def _card_runs(self, width, columns):
        """Group consecutive rows with the same layout. Let ImGui measure each kind once."""
        layout = width, columns, imgui.get_font_size(), tuple(self.reports), len(self.cards)
        if layout != self._layout:
            # Stretch columns split the space between the borders, with any spare pixel on the right.
            space = int(width) - columns - 1
            padding = 2 * imgui.get_style().cell_padding.x
            self._runs, self._heights, self._linked = [], {}, {}
            for start in range(0, len(self.cards), columns):
                row = []
                for col, (key, index) in enumerate(self.cards[start:start + columns]):
                    entry = self.entries[key]
                    warning = entry['map_mismatch'] or catalog.invalid_map(entry)
                    cut = bool(self.states.get(key, {}).get('cut_off'))
                    title = self.link_labels[index] if index is not None else self._title(key, index)
                    wrap = (space + col) // columns - padding
                    height = imgui.calc_text_size(title, wrap_width=wrap).y
                    ratings = self.badges[self.links[index]] if index is not None else None
                    if index is not None:
                        self._linked[index] = start + col
                    side = self.reports.index(index) if index in self.reports else None
                    row.append((height, warning, cut, ratings, side))
                kind = tuple(row)
                if self._runs and self._runs[-1][0] == kind:
                    self._runs[-1][2] += 1
                else:
                    self._runs.append([kind, start, 1])
            self._layout = layout
        return self._runs

    def _draw_cards(self, app, width, columns):
        runs = self._card_runs(width, columns)
        context = imgui.get_current_context()
        draw = imgui.get_window_draw_list()
        top, bottom = draw.get_clip_rect_min().y, draw.get_clip_rect_max().y
        # Keep the focused control alive after wheel scrolling. Tab may cross any number
        # of recordings without a usable report, so include the adjacent linked cards.
        keep = []
        if self._focused_card and self._focused_card[0] == context.nav_id:
            index = self._focused_card[1]
            keep = [self._linked[index]]
            if context.nav_move_scoring_items:
                linked = list(self._linked)
                pos = linked.index(index)
                keep = [self._linked[i] for i in linked[max(0, pos - 1):pos + 2]]

        clipper = imgui.ListClipper()
        for kind, start, rows in runs:
            height = self._heights.get(kind, -1)
            clipper.begin(rows, height)
            needed = False
            for number in keep:
                row = (number - start) // columns
                if 0 <= row < rows:
                    clipper.include_item_by_index(row)
                    needed = True
            y = clipper.start_pos_y
            end = y + rows * height
            if context.nav_move_scoring_items:
                target = context.nav_scoring_no_clip_rect
                needed |= y < target.max.y and end > target.min.y
                needed |= y < bottom + height and end > top - height
            while clipper.step():
                # Step includes at least one row even for a wholly clipped run.
                if height > 0 and not needed and (y >= bottom or end <= top):
                    clipper.end()
                    break
                first = start + columns * clipper.display_start
                stop = min(len(self.cards), start + columns * clipper.display_end)
                for number in range(first, stop):
                    key, index = self.cards[number]
                    imgui.table_next_column()
                    imgui.push_id(index if index is not None else key)
                    try:
                        self.card(app, key, index)
                    finally:
                        imgui.pop_id()
            self._heights[kind] = clipper.items_height

    def library(self, app):
        tips.separator('Private recordings')
        imgui.set_next_item_width(min(210 * theme.scale(), imgui.get_content_region_avail().x * .6))
        changed, self.sort = tips.combo('Sort by', self.sort, ['Newest', 'Oldest', 'Longest', 'Shortest'])
        if changed:
            self.sort_cards()
        width = imgui.get_content_region_avail().x
        columns = 2 if width >= 850 * theme.scale() else 1
        if imgui.begin_table('library', columns, imgui.TableFlags_.borders | imgui.TableFlags_.row_bg):
            try:
                self._draw_cards(app, width, columns)
            finally:
                imgui.end_table()
        if tips.header('Private file links and recording details'):
            self.details(app)

    def card(self, app, key, index):
        imgui.spacing()
        tips.text(self._title(key, index))
        entry = self.entries[key]
        if entry['map_mismatch'] or catalog.invalid_map(entry):
            tips.colored(theme.WARN, 'Check the room map in recording details.')
        if self.states.get(key, {}).get('cut_off'):
            tips.colored(theme.WARN, replay.CUT_OFF_CARD)
        if index is None:
            tips.text('No verified report. Open this recording and add it again.')
            return
        path = self.links[index]
        for label, level in zip(('Tracking', 'Wireless'), self.badges[path]):
            if label == 'Wireless':
                theme.continue_row(label + level, extra=60 * theme.scale())
            imgui.text_unformatted(label)
            theme.continue_row(level, extra=30 * theme.scale())
            x, y = imgui.get_cursor_screen_pos()
            w = home.badge(imgui.get_window_draw_list(), level, x, y + imgui.get_font_size()/2, small=True)
            imgui.dummy((w, imgui.get_font_size()))
        if len(self.links) > 1:
            for side, name in enumerate(('Before', 'After')):
                selected = index == self.reports[side]
                label = (name + ' selected') if selected else ('Use as ' + name)
                if side:
                    theme.continue_row(label, button=True)
                imgui.begin_disabled(selected)
                try:
                    if tips.button(label) and not selected:
                        self.pick(app, side, index)
                        app.navigate('Sessions')
                    if imgui.is_item_focused():
                        self._focused_card = imgui.get_item_id(), index
                finally:
                    imgui.end_disabled()
        imgui.spacing()


def show_light(light, still=''):
    """Time with two or more base stations per body part: one sentence, a small table, and the numbers behind it."""
    tips.separator(reach.TITLE)
    if still and reach.known(light):
        tips.text(still)
    imgui.push_font(theme.emphasis())
    tips.text(light['headline'])
    imgui.pop_font()
    if not light['rows']:
        return
    if reach.known(light):  # otherwise the sentence has said it for all of them
        theme.table('two-stations', reach.HEAD, reach.table_rows(light), (1.2, .8, .8, 1.8))
    if tips.header('More detail##two-stations'):
        for line in reach.notes(light):
            tips.text(line)
        theme.table('two-stations-time', reach.DETAIL_HEAD, reach.detail_rows(light))


def _start(app, task):
    def work(progress, cancel):
        try:
            return task(progress, cancel)
        except report.OldReport as error:
            message = safety.failure('sessions', error)
            if message == safety.MESSAGES['sessions']:
                message = 'Linked report unavailable. Refresh the catalog or choose another report.'
            return 'sessions_unavailable', message

    if not app.busy:
        app._start(work, keep_result=True, area='sessions')


def handle(app, event, value):
    """Publish complete results. Failed selections keep both previous devices."""
    panel = app.sessions
    if event == 'sessions_rebuild':
        if not app.cancel.is_set() and app.result is value.edit_result:
            app.sessions = value
            _rebuild(app)
            return
        event = 'sessions_confirmed'  # The save finished before cancellation.
    if event == 'sessions_unavailable':
        panel.notice = value
        app.show_error(value)
        return
    if event == 'sessions_unlinked':
        app.sessions = value
        message = value.notice or 'Report link removed. Nothing was deleted from disk.'
    elif event in ('sessions_loaded', 'sessions_added', 'sessions_confirmed'):
        app.sessions = value
        message = {'sessions_loaded': 'Library ready', 'sessions_added': 'Recording saved in private library',
                   'sessions_confirmed': 'Placement saved in private library'}[event]
    elif event == 'sessions_devices':
        panel._select_report(*value)
        message = 'Linked report ready'
    else:
        panel.output, panel.summary = value
        panel.notice = None
        message = safety.NOT_YET if panel.summary['caveats'] else 'Comparison ready'
    app.status, app.fraction, app.error = message, 1., False
    if event == 'sessions_loaded' and value.picked:
        value.picked = False
        app.remember_library(value.folder)  # Read without a problem, so the next start opens it. May replace the status.


@safety.action('sessions')
def _refresh(app, folder=None):
    fresh = Sessions(folder or app.sessions.folder)
    fresh.picked = folder is not None

    def read(progress, cancel):
        progress('Reading catalog', .08)
        fresh._read(progress, cancel)
        replay.check_cancel(cancel)
        return 'sessions_loaded', fresh

    _start(app, read)


@safety.action('picker')
def _pick_catalog(app):
    app.dialog = portable_file_dialogs.select_folder('Choose a local catalog folder', str(app.sessions.folder))
    app.dialog_action = lambda folder: _refresh(app, folder)


def _panel(app):
    if app.sessions is None:
        app.sessions = Sessions(app.catalog_folder or app.reports / 'catalog')
    return app.sessions


def _can_save(app):
    return (not app.anonymize and app.result and app.result.source and not app.result.synthetic
            and not app.result.anonymized)


PLACEMENT_NOTICE = 'Your report still uses the old placements. These results are outdated.'


def placements_changed(body, entries):
    key = catalog.input_hash(body, 'recording')
    saved = entries.get(key, {}).get('confirmed_roles', {})
    return any(body['devices'].get(device, {}).get('confirmed_role') != role for device, role in saved.items())


def pending_placements(app):
    return bool(_can_save(app) and app.sessions and placements_changed(app.data.body, app.sessions.entries))


def _rebuild(app):
    app.start_recording(app.result.source, expected_recording=catalog.input_hash(app.data.body, 'recording'),
                        expected_room=catalog.input_hash(app.data.body, 'source_room'))


def _edited_placement(app):
    panel = app.sessions
    if panel.edit_result is not app.result or not panel.edit_role:
        return None
    body = app.data.body
    device = list(body['devices'])[panel.edit_device]
    role = sorted(body_roles.ROLES)[panel.edit_role - 1]
    saved = panel.entries.get(catalog.input_hash(body, 'recording'), {}).get('confirmed_roles', {})
    # An untouched suggestion in Worn on is not a private confirmation.
    if role != saved.get(device, compare.role(body['devices'][device])):
        return device, role
    return None


def rebuild_placements(app):
    tips.colored(theme.WARN, PLACEMENT_NOTICE)
    imgui.begin_disabled(app.busy or app.dialog is not None)
    if tips.button('Save and rebuild report'):
        if choice := _edited_placement(app):
            save_open(app, choice, rebuild=True)
        else:
            _rebuild(app)
    imgui.end_disabled()


@safety.action('sessions')
def save_open(app, confirmation=None, *, rebuild=False):
    if not _can_save(app) or app.busy:
        return
    panel, result = _panel(app), app.result
    source, room = result.source, None
    if isinstance(source, replay.Inputs):
        source, room = source.recording, source.room

    def write(progress, cancel):
        progress('Checking recording and report', .1)
        key, _, _ = catalog.add(panel.folder, source, room=room, report_dir=result.out,
                                cancel=cancel, confirmation=confirmation)
        fresh = Sessions(panel.folder)
        fresh.sort = panel.sort
        path = str(replay._path_key(result.out))
        # A written placement is final. Finish refreshing so Cancel cannot hide that save.
        fresh._read(progress, None if confirmation else cancel, preferred=path)
        fresh.select(list(fresh.entries).index(key))
        if confirmation:
            fresh.edit_result = result
            fresh.edit_device = panel.edit_device
            fresh.edit_role = panel.edit_role
            if rebuild:
                return 'sessions_rebuild', fresh
        return ('sessions_confirmed' if confirmation else 'sessions_added'), fresh

    _start(app, write)


def placement_editor(app):
    if not _can_save(app) or not app.data.body['devices']:
        return
    panel = _panel(app)
    rows = app.data.body['devices']
    key = catalog.input_hash(app.data.body, 'recording')
    saved = panel.entries.get(key, {}).get('confirmed_roles', {})
    choices = sorted(body_roles.ROLES)
    devices = list(rows)
    if app.placement_device or panel.edit_result is not app.result:
        target = app.placement_device or app.focus_device
        panel.edit_device = devices.index(target) if target in rows else 0
        app.placement_device = None
        panel.edit_result = app.result
        panel.edit_role = None
    tips.separator('Confirm or correct a placement')
    imgui.begin_disabled(app.busy or app.dialog is not None)
    try:
        width = min(imgui.get_content_region_avail().x * .65, 330 * theme.scale())
        imgui.set_next_item_width(width)
        changed, panel.edit_device = tips.combo('Tracker', panel.edit_device, [shown(d) for d in devices])
        device = devices[panel.edit_device]
        if changed or panel.edit_role is None:
            role = saved.get(device, compare.role(rows[device]))
            panel.edit_role = choices.index(role) + 1 if role in choices else 0
        imgui.set_next_item_width(width)
        _, panel.edit_role = tips.combo('Worn on', panel.edit_role, ['Choose a placement', *choices])
        duplicate = False
        if panel.edit_role:
            role = choices[panel.edit_role - 1]
            other = next((d for d, r in rows.items() if d != device and saved.get(d, compare.role(r)) == role), None)
            duplicate = other is not None
            if duplicate:
                tips.colored(theme.WARN, f'{shown(other)} also has this placement. Check both trackers.')
            if saved.get(device) != role and tips.button('Save placement privately'):
                save_open(app, (device, role))
        if device in saved:
            tips.text(f'{shown(device)} is saved as {saved[device]} in your private library.')
        tips.text('To reuse saved placements, open your library in Compare sessions before opening the recording.')
        return duplicate
    finally:
        imgui.end_disabled()


def draw(app):
    if app.anonymize:
        tips.text('Private sessions are hidden in anonymous mode.')
        return
    panel = _panel(app)
    if not app.brief:
        theme.heading('Did my change help?', theme.emphasis(True))
    imgui.begin_disabled(app.busy or app.dialog is not None)
    try:
        if len(panel.links) < 2 and not app.brief:
            tips.text('Record the same routine twice for at least a minute each. Change one thing between recordings.')
            tips.text('Open each recording, then come back here to add it. Or open a library you already have.')
        if _can_save(app):
            if tips.button('Add open recording to library'):
                save_open(app)
            theme.continue_row('Check placements', button=True)
            if tips.button('Check placements'):
                app.expanded.add('Body')
                app.navigate('Body')
            theme.continue_row('Open another recording', button=True)
            if tips.button('Open another recording'):
                app.pick_recording()
                app.wake()
        elif tips.button('Open a recording'):
            app.pick_recording()
            app.wake()
        if panel.notice:
            tips.colored(theme.WARN, panel.notice)
        if len(panel.links) > 1:
            panel.comparison(app)
        compact = imgui.get_content_region_avail().x < 29 * imgui.get_font_size()
        if tips.button('Refresh' if compact else 'Open or update recording library'):
            _refresh(app)
        theme.continue_row('Choose catalog folder', button=True)
        if tips.button('Choose folder' if compact else 'Choose catalog folder'):
            _pick_catalog(app)
        if compact and imgui.is_item_hovered():
            imgui.set_tooltip('Choose catalog folder')
        if panel.entries:
            panel.library(app)
        if not app.capturing:
            tips.text(shown(panel.folder))
    finally:
        imgui.end_disabled()
