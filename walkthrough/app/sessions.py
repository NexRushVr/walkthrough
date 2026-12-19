"""Private Sessions tab. Reading the library requires an explicit action."""

from imgui_bundle import imgui, portable_file_dialogs

from walkthrough import catalog, compare, replay, report

from . import safety, tips
from .output import staged_output


def shown(value):
    """Display any stored text. Unpaired surrogates and NUL characters are escaped, never passed to ImGui."""
    return str(value).encode('utf-8', 'backslashreplace').decode('utf-8').replace('\0', '\\0')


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
        self.output = None
        self.notice = None

    def refresh(self, folder=None):
        # Publish a complete snapshot. A bad entry must not leave half a catalog in details().
        fresh = Sessions(folder or self.folder)
        fresh._read()
        self.__dict__.update(vars(fresh))

    def _read(self, progress=None, cancel=None):
        self.entries = catalog.read(self.folder)
        for index, (key, entry) in enumerate(self.entries.items()):
            replay.check_cancel(cancel)
            if progress:
                progress('Verifying catalog links', .1 + .8 * index / len(self.entries))
            self.states[key] = state = catalog.status(key, entry, cancel)
            for item in entry['copies']:
                path = item.get('report')
                if path and path not in state['unverifiable_reports']:
                    self.bindings[path] = key, item
        self.links = list(self.bindings)
        self.link_labels = [shown(link) for link in self.links]
        self.labels = self._labels()
        if self.entries:
            self.select(0)
        if len(self.links) > 1:
            self.reports[1] = 1
            for path in self.links[:2]:
                replay.check_cancel(cancel)
                self._cache_devices(path, self._devices(path))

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

    def details(self):
        changed, index = tips.combo('Recording', self.selection, self.labels)
        if changed:
            self.select(index)
        entry, state = self.entries[self.key], self.states[self.key]
        imgui.text_unformatted(f"Verified copies: {state['copies']}   Devices: {len(entry['devices'])}")
        if catalog.invalid_map(entry):
            tips.text(catalog.map_reason(entry))
        for item in entry['copies']:
            for field, stale in [('source', 'stale_sources'), ('report', 'unverifiable_reports')]:
                if field in item:
                    flag = ' (unverifiable)' if item[field] in state[stale] else ''
                    imgui.text_unformatted(shown(f"{field.title()}{flag}: {item[field]}"))
            imgui.text_unformatted(shown(f"Map: {item['map_source']}   Build: {item['build'] or 'unknown'}"))
            if item.get('report') not in state['unverifiable_reports']:
                for row in item.get('worst_intervals', []):
                    label = {'tracking loss': 'Tracking interruption',
                             'missing samples': 'Missing motion samples'}.get(row['metric'], row['metric'])
                    when = report.recording_time(row.get('start_s'), 2)
                    tips.text(shown(f"{row['device']}   {label}   {when}"))

    def load_link(self, path):
        reports = catalog.linked_report(*self.bindings[path])
        if reports is None:
            raise report.OldReport('Report link unverifiable. Refresh the catalog or select another report.')
        return reports

    def _devices(self, path):
        rows = catalog.report_devices(self.load_link(path)[0])
        if not rows:
            raise report.OldReport('No devices in this linked report.')
        return {key: compare.role(row) for key, row in rows.items()}

    def _cache_devices(self, path, devices):
        if self.devices.get(path) is not devices:
            labels = [shown(f'{name} ({role})') for name, role in devices.items()]
            self.device_labels[path] = list(devices), labels
            self.devices[path] = devices

    def _select_report(self, side, index, devices):
        self._cache_devices(self.links[index], devices)
        self.reports[side], self.trackers[side] = index, 0
        self.output = self.notice = None

    def choose_device(self, app, side):
        label = 'AB'[side]
        changed, index = tips.combo('Report ' + label, self.reports[side], self.link_labels)
        if changed and not app.busy:
            path = self.links[index]
            if path in self.devices:
                self._select_report(side, index, self.devices[path])
            else:
                # Commit the selection only after this link has been read successfully.
                def load(progress, cancel):
                    progress('Checking linked report', .2)
                    devices = self._devices(path)
                    replay.check_cancel(cancel)
                    return 'sessions_devices', (side, index, devices)

                _start(app, load)
        folder = self.links[self.reports[side]]
        devices, labels = self.device_labels[folder]
        changed, self.trackers[side] = tips.combo('Device ' + label, self.trackers[side], labels)
        if changed:
            self.output = None
        return folder, devices[self.trackers[side]]

    def comparison(self, app):
        imgui.separator()
        imgui.text_unformatted('Compare two linked reports')
        tips.text('Check both devices against what you wore. Roles can be guesses.')
        a, x = self.choose_device(app, 0)
        b, y = self.choose_device(app, 1)
        imgui.begin_disabled(a == b)
        try:
            confirmed = tips.button('Confirm pair and compare')
        finally:
            imgui.end_disabled()
        if confirmed and not app.busy:
            self.output = None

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
                return 'sessions_compared', (output, result['verdict'])

            _start(app, compare_pair)
        if self.output:
            imgui.same_line()
            if tips.button('Open comparison folder'):
                app.open_folder(self.output)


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
    if event == 'sessions_unavailable':
        panel.notice = value
        app.show_error(value)
        return
    if event == 'sessions_loaded':
        app.sessions = value
        message = 'Catalog ready'
    elif event == 'sessions_devices':
        panel._select_report(*value)
        message = 'Linked report ready'
    else:
        panel.output, verdict = value
        panel.notice = None
        message = 'Comparison ready - ' + verdict
    app.status, app.fraction, app.error = message, 1., False


@safety.action('sessions')
def _refresh(app, folder=None):
    fresh = Sessions(folder or app.sessions.folder)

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


def draw(app):
    if app.anonymize:
        tips.text('Private sessions are hidden in anonymous mode.')
        return
    if app.sessions is None:
        app.sessions = Sessions(app.reports / 'catalog')
    panel = app.sessions
    tips.text('Compare a recording from before a change with one from afterwards. Open a local recording '
                       'library created with catalog add. Update it to check the linked files again.')
    tips.text(shown(panel.folder))
    imgui.begin_disabled(app.busy or app.dialog is not None)
    try:
        compact = imgui.get_content_region_avail().x < 29 * imgui.get_font_size()
        if tips.button('Refresh' if compact else 'Open or update recording library'):
            _refresh(app)
        if not compact:
            imgui.same_line()
        if tips.button('Choose folder' if compact else 'Choose catalog folder'):
            _pick_catalog(app)
        if compact and imgui.is_item_hovered():
            imgui.set_tooltip('Choose catalog folder')
        if panel.notice:
            tips.text(panel.notice)
        if panel.entries:
            panel.details()
            if len(panel.links) > 1:
                panel.comparison(app)
    finally:
        imgui.end_disabled()
