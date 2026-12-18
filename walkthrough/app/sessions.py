"""Private Sessions tab. Reading the library requires an explicit action."""

from imgui_bundle import imgui, portable_file_dialogs

from walkthrough import catalog, compare, report


def shown(value):
    """Display any stored text. Unpaired surrogates and NUL characters are escaped, never passed to ImGui."""
    return str(value).encode('utf-8', 'backslashreplace').decode('utf-8').replace('\0', '\\0')


class Sessions:
    def __init__(self, folder):
        self.folder = folder
        self.entries = {}
        self.selection = 0
        self.states = {}
        self.bindings = {}
        self.error = None
        self.links = []
        self.devices = {}
        self.reports = [0, 0]
        self.trackers = [0, 0]
        self.output = None

    def refresh(self, folder=None):
        self.__init__(folder or self.folder)
        try:
            self.entries = catalog.read(self.folder)
        except (OSError, ValueError) as error:
            self.error = str(error)
            return
        for key, entry in self.entries.items():
            state = self.states[key] = catalog.status(key, entry)
            for item in entry['copies']:
                path = item.get('report')
                if path and path not in state['unverifiable_reports']:
                    self.bindings[path] = key, item
        self.links = list(self.bindings)
        if self.entries:
            self.select(0)
        if len(self.links) > 1:
            self.reports[1] = 1

    def select(self, index):
        self.selection = index
        self.key = list(self.entries)[index]

    def details(self):
        labels = []
        for key, entry in self.entries.items():
            label = f"{key[:12]}   {entry['capture_time'] or 'Unknown time'}   {entry['duration_s']:g} s"
            if entry['map_mismatch']:
                label += '   Map mismatch'
            if catalog.invalid_map(entry):
                label += '   Invalid map'
            if catalog.warning(self.states[key]):
                label += '   unverifiable links'
            labels.append(shown(label))
        changed, index = imgui.combo('Recording', self.selection, labels)
        if changed:
            self.select(index)
        entry, state = self.entries[self.key], self.states[self.key]
        imgui.text_unformatted(f"Verified copies: {state['copies']}   Devices: {len(entry['devices'])}")
        if catalog.invalid_map(entry):
            imgui.text_wrapped(catalog.map_reason(entry))
        for item in entry['copies']:
            for field, stale in [('source', 'stale_sources'), ('report', 'unverifiable_reports')]:
                if field in item:
                    flag = ' (unverifiable)' if item[field] in state[stale] else ''
                    imgui.text_unformatted(shown(f"{field.title()}{flag}: {item[field]}"))
            imgui.text_unformatted(shown(f"Map: {item['map_source']}   Build: {item['build'] or 'unknown'}"))
            if item.get('report') not in state['unverifiable_reports']:
                for row in item.get('worst_intervals', []):
                    imgui.text_unformatted(shown(f"{row['device']}   {row['metric']}   {row.get('start_s')} s"))

    def load_link(self, path):
        reports = catalog.linked_report(*self.bindings[path])
        if reports is None:
            raise report.OldReport('Report link unverifiable. Refresh the catalog or select another report.')
        return reports

    def choose_device(self, side):
        label = 'AB'[side]
        changed, self.reports[side] = imgui.combo('Report ' + label, self.reports[side], [shown(link) for link in self.links])
        if changed:
            self.trackers[side] = 0
            self.output = None
        folder = self.links[self.reports[side]]
        if folder not in self.devices:
            body = self.load_link(folder)[0]
            rows = catalog.report_devices(body)
            if not rows:
                raise report.OldReport('No devices in this linked report. Choose another report.')
            self.devices[folder] = {key: compare.role(row) for key, row in rows.items()}
        devices = self.devices[folder]
        labels = [shown(f'{name} ({role})') for name, role in devices.items()]
        changed, self.trackers[side] = imgui.combo('Device ' + label, self.trackers[side], labels)
        if changed:
            self.output = None
        return folder, list(devices)[self.trackers[side]]

    def comparison(self, app):
        imgui.separator()
        imgui.text_unformatted('Compare two linked reports')
        imgui.text_wrapped('Check both devices against what you wore. Roles can be guesses.')
        a, x = self.choose_device(0)
        b, y = self.choose_device(1)
        imgui.begin_disabled(a == b)
        try:
            confirmed = imgui.button('Confirm pair and compare')
        finally:
            imgui.end_disabled()
        if confirmed:
            self.output = None
            try:
                result = compare.analyze(self.load_link(a), self.load_link(b), [f'A:{x}=B:{y}'])
            except (AttributeError, TypeError, KeyError, IndexError, ArithmeticError) as error:
                raise report.OldReport('Malformed linked report. Check both reports and try again.') from error
            output = app._report_output('comparison-')
            compare.write(result, output)
            self.output = output
            app.status, app.error = 'Comparison ready - ' + result['verdict'], False
        if self.output:
            imgui.same_line()
            if imgui.button('Open comparison folder'):
                app.open_folder(self.output)


def draw(app):
    if app.anonymize:
        imgui.text_wrapped('Private sessions are hidden in anonymous mode.')
        return
    if app.sessions is None:
        app.sessions = Sessions(app.reports / 'catalog')
    panel = app.sessions
    imgui.text_wrapped('Read a local catalog created with catalog add. Refresh to check the linked files again.')
    imgui.text_unformatted(shown(panel.folder))
    imgui.begin_disabled(app.busy or app.dialog is not None)
    try:
        if imgui.button('Load or refresh catalog'):
            panel.refresh()
        imgui.same_line()
        if imgui.button('Choose catalog folder'):
            app.dialog = portable_file_dialogs.select_folder('Choose a local catalog folder', str(panel.folder))
            app.dialog_action = panel.refresh
        if panel.error:
            imgui.text_wrapped(shown(panel.error))
        if panel.entries:
            panel.details()
            if len(panel.links) > 1:
                panel.comparison(app)
    except (OSError, ValueError, RuntimeError, KeyError, IndexError) as error:
        app.status, app.error = str(error), True
    finally:
        imgui.end_disabled()
