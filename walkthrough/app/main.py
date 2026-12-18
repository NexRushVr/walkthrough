"""Walkthrough desktop controller, frame loop and Windows entry point."""

import json
import os
from pathlib import Path
from queue import Empty, SimpleQueue
import stat
import sys
from tempfile import gettempdir, mkdtemp
from threading import Event, Thread

from walkthrough import cli, replay
from walkthrough import safe_tree
from walkthrough.safe_tree import TemporaryFolder
from walkthrough.report import OldReport, check_report, lower_priority

from .live import Overlay


def main(argv=None):
    parser = cli.argument_parser(argv, prog='walkthrough-app', description=__doc__)
    parser.add_argument('--anonymize', action='store_true', help='replace identifiers and hide local paths')
    parser.add_argument('--smoke', action='store_true', help='render each tab offscreen using a synthetic room')
    parser.add_argument('--screenshots', type=Path, metavar='DIR', help='save PNGs of the synthetic tabs with --smoke')
    args = parser.parse_args(argv)
    if args.screenshots and not args.smoke:
        parser.error('--screenshots requires --smoke')
    try:
        from imgui_bundle import portable_file_dialogs
    except ImportError as error:
        detail = '' if args.anonymize else f': {error}'
        parser.exit(1, f'Install walkthrough[app] for the desktop app{detail}\n')
    try:
        lower_priority()
        if args.smoke:
            from .demo import make_result

            with TemporaryFolder(prefix='walkthrough-smoke-', anonymize=args.anonymize) as temporary:
                root = Path(temporary)
                app = App(root, root, anonymize=args.anonymize)
                app.load(make_result(root))
                _run_window(app, args.screenshots, smoke=True)
        else:
            reports = replay._local_appdata() / 'Walkthrough' / 'Reports'
            scratch = replay._scratch_location(gettempdir())
            app = App(reports, scratch, anonymize=args.anonymize, settings=settings_path())
            app.refresh_tool()
            # openhouse keeps only two logs, so save them at every start. On its own thread: the worker stays free.
            app.start_radio_update(background=True)
            # No console in the installed app: temporary-folder cleanup notes go to the status line.
            previous = safe_tree.set_reporter(app.cleanup_note)
            try:
                _run_window(app)
            finally:
                safe_tree.set_reporter(previous)
    except Exception as error:
        if not args.anonymize and not isinstance(error, (OSError, RuntimeError)):
            raise
        message = cli.error_message(error, args.anonymize)
        if sys.stderr is not None:
            print(f'Walkthrough: {message}', file=sys.stderr)
        elif not args.smoke:
            portable_file_dialogs.message('Walkthrough', message).result()
        return 1
    return 0


SETTINGS_BYTES = 64 * 1024
# Must match replay._rank for a known recording version. The Overview names the pick for an unknown version.
ZIP_PICK = ('A bug-report zip prefers an exact build match, then the newest unmodified and then the newest '
            'modified tool at least as new as its recording, then a tool of unknown version, and stops only '
            'if every found tool is older.')


def settings_path():
    """Walkthrough's own settings, beside its Reports folder."""
    return replay._local_appdata() / 'Walkthrough' / 'settings.json'


def _linked(path):
    """True if any existing part of the path is a symlink or junction. Links are inspected, never followed."""
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except OSError:
            return True
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            return True
    return False


def stored_lhtool(value):
    """A remembered lhtool path, only if it is still a regular local file named lhtool.exe reached without links."""
    if not isinstance(value, str) or not 0 < len(value) < 32768 or '\0' in value:
        return None
    path = Path(value)
    if not path.is_absolute() or path.name.lower() != 'lhtool.exe':
        return None
    try:
        # Rejects network and UNC paths before anything below is probed. A link or '..' changes the result.
        if os.path.normcase(str(replay.local_path(path))) != os.path.normcase(str(path)) or _linked(path):
            return None
    except (OSError, ValueError, RuntimeError):
        return None
    return path if replay._physical_entry(path, stat.S_ISREG) else None


def load_settings(path):
    if not (replay._physical_entry(path.parent, stat.S_ISDIR) and replay._physical_entry(path, stat.S_ISREG)):
        return {}
    try:
        with path.open('rb') as stream:
            data = stream.read(SETTINGS_BYTES + 1)
        data = json.loads(data) if len(data) <= SETTINGS_BYTES else None
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def save_settings(path, data):
    """Replace the settings file in one step. Refuse a linked folder or file rather than write through it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if not replay._physical_entry(path.parent, stat.S_ISDIR):
        raise OSError('The settings folder is not a plain local folder.')
    if os.path.lexists(path) and not replay._physical_entry(path, stat.S_ISREG):
        raise OSError('The settings file is not a plain file.')
    staged = path.with_name(f'{path.name}.{os.getpid()}.new')
    try:
        with staged.open('x', encoding='utf-8') as stream:
            json.dump(data, stream)
        os.replace(staged, path)
    except BaseException:
        if replay._physical_entry(staged, stat.S_ISREG):
            staged.unlink()
        raise


class App:
    def __init__(self, reports, scratch, *, anonymize=False, settings=None):
        self.anonymize = anonymize
        self.reports = reports
        self.scratch = scratch
        self.recordings = replay._local_appdata() / 'openhouse' / 'recordings'
        self.bug_reports = Path.home() / 'Documents' / 'openhouse reports'
        # Only the desktop launch passes a settings file. Smoke runs and tests remember nothing.
        self.settings = settings
        self.lhtool = None
        self.lhtool_remembered = False  # loaded from settings rather than browsed in this session
        self.tool_path = None  # the tool the Overview names
        self.tool_info = None
        self.driver_info = None  # the live SteamVR driver's build and whether the tool matches it
        self.tool_note = None
        if settings is not None:
            remembered = load_settings(settings).get('lhtool')
            self.lhtool = stored_lhtool(remembered)
            self.lhtool_remembered = self.lhtool is not None
            if remembered is not None and self.lhtool is None:
                self.tool_note = ('The remembered lhtool.exe is no longer usable. '
                                  'Walkthrough searches for one until you browse again.')
        self.reflections = None
        self.tab = 'Overview'
        self.result = None
        self.data = None
        self.radio_device = 0
        self.status = 'Ready'
        self.error = False
        self.fraction = 0.
        self.shared_path = None
        self.dialog = None
        self.dialog_action = None
        self.events = SimpleQueue()
        self.note = None
        self.cancel = Event()
        self.worker = None
        self.checks = []
        self.clip_roll = (15., 10.)
        self.sessions = None
        self.overlay = Overlay()
        self._radio = None
        self.queued = None  # a drop that waits for the running job

    @property
    def radio(self):
        """State of the Radio over time tab, made when first used."""
        if self._radio is None:
            from .radio import RadioState

            self._radio = RadioState()
        return self._radio

    def start_radio_update(self, imports=None, *, background=False):
        from . import radio

        if background:
            radio.update_in_background(self)
        else:
            radio.update(self, imports)

    def drop(self, paths):
        """A file dropped on the window. Busy: it waits for the current job and the status line says so."""
        if self.dialog is not None:
            self.status, self.error = 'Close the open file dialog, then drop the file again.', True
        elif self.busy:
            self.queued = paths  # shown beside the progress bar and opened by poll() when the job ends
        else:
            self.start_recording(paths)

    @property
    def busy(self):
        return self.worker is not None

    def cleanup_note(self, message):
        self.events.put(('cleanup', message))  # from the worker thread; shown by poll()

    def load(self, result, data=None):
        from .panels import PanelData

        self.radio_device = 0
        self.shared_path = None
        self.tab = 'Overview'
        try:
            if data is None:
                data = PanelData.load(result)
            else:
                check_report(data.radio)
        except OldReport as error:
            self.result = self.data = None
            self.status, self.error = str(error), True
            return
        self.result, self.data = result, data
        self.clip_roll = data.activity['pre_roll_s'], data.activity['post_roll_s']
        self.status, self.error = 'Reports ready', False

    def _start(self, task, *, sharing=False, keep_result=False):
        self.shared_path = None
        if not sharing and not keep_result:
            # A new analysis owns the whole view, even if it fails or is cancelled.
            self.tab = 'Overview'
            self.checks.clear()
            self.result = self.data = None
            self.radio_device = 0
        self.cancel.clear()
        self.error = False
        self.fraction = 0.
        self.status = 'Starting'

        def progress(stage, fraction):
            self.events.put(('progress', (stage, fraction)))

        def work():
            try:
                self.events.put(task(progress, self.cancel.is_set))
            except replay.RunCancelled:
                self.events.put(('cancelled', 'Cancelled'))
            except Exception as error:
                self.events.put(('error', cli.error_message(error, self.anonymize, sharing=sharing)))

        self.worker = Thread(target=work, name='walkthrough-worker')
        self.worker.start()

    def _report_output(self, prefix):
        if prefix == 'comparison-':
            from uuid import uuid4

            # compare.write checks and creates this folder. A refusal leaves nothing behind.
            return replay._scratch_location(self.reports) / (prefix + uuid4().hex)
        reports = replay._scratch_location(self.reports)
        reports.mkdir(parents=True, exist_ok=True)
        return Path(mkdtemp(prefix=prefix, dir=reports)) / 'report'

    def start_recording(self, source: Path | replay.Inputs | list[str]):
        if self.busy:
            return
        self._keep_tool_current()  # a release extracted since the last look is named before the run
        lhtool, reflections = self.lhtool, self.reflections
        remembered = lhtool is not None and self.lhtool_remembered

        def analyze(progress, cancel):
            from .panels import PanelData

            recording = replay.pair_dropped([Path(path) for path in source]) if isinstance(source, list) else source
            if (isinstance(recording, Path) and replay._capture_stem(recording.name) is None
                    and recording.suffix.lower() != '.zip'):
                raise replay.InputError('Select an .lhraw, .lhraw.gz or bug-report .zip.')
            out = self._report_output('session-')
            result = cli.run_all(recording, out, self.anonymize, progress, cancel, lhtool=lhtool,
                                 reflections=reflections, scratch_dir=self.scratch, remembered_lhtool=remembered)
            return 'loaded', (result, PanelData.load(result))

        self._start(analyze)

    def start_demo(self):
        if self.busy:
            return

        def analyze(progress, cancel):
            from walkthrough.demo import run
            from .panels import PanelData

            out = self._report_output('demo-')
            result = run(out, progress, cancel, scratch_dir=self.scratch)
            return 'loaded', (result, PanelData.load(result))

        self._start(analyze)

    def pick_trim(self, clip, number):
        from imgui_bundle import portable_file_dialogs
        from walkthrough.trim import trim

        if self.busy or not self.result or not self.result.source or self.anonymize or self.result.synthetic:
            return
        result, tool = self.result, self.lhtool
        expected = self.data.body['inputs']['recording']['sha256']

        def selected(folder):
            def work(progress, cancel):
                target = folder / f'clip-{number}.zip'
                messages = []
                trim(result.source, target, start=clip['start_s'], end=clip['end_s'],
                     lhtool=tool, progress=progress, cancel=cancel, scratch_dir=self.scratch,
                     expected_recording=expected, clip_number=number, announce=messages.append)
                return 'trimmed', messages[0]

            self._start(work, keep_result=True)

        self.dialog = portable_file_dialogs.select_folder('Save private recording in a folder', str(self.reports))
        self.dialog_action = selected

    def _start_share(self, parent):
        if self.result is None or self.busy:
            return
        result = self.result

        def write_share(progress, cancel):
            from .share import export

            replay._scratch_location(self.reports)
            return 'shared', export(result, parent, self.scratch, progress, cancel)

        self._start(write_share, sharing=True)

    def _pick_file(self, title, folder, filters, action):
        from imgui_bundle import portable_file_dialogs

        self.dialog = portable_file_dialogs.open_file(title, str(folder), filters)
        self.dialog_action = action

    def pick_recording(self):
        folder = self.bug_reports
        if not folder.is_dir():
            folder = self.recordings if self.recordings.is_dir() else Path.home()
        self._pick_file('Open an openhouse recording', folder,
                        ['Recordings and bug reports', '*.lhraw *.lhraw.gz *.zip'], self.start_recording)

    def pick_lhtool(self):
        self._pick_file('Choose lhtool.exe', Path.home(), ['Replay tool', 'lhtool.exe'], self.choose_lhtool)

    def choose_lhtool(self, path):
        """Use a browsed tool now, and remember it when it is a plain lhtool.exe."""
        self.lhtool = path
        self.lhtool_remembered = False
        self.tool_note = None
        if self.settings is not None:
            stored = stored_lhtool(str(path))
            if stored is None:
                self.tool_note = 'Using this tool until Walkthrough closes. Only a plain lhtool.exe is remembered.'
            try:
                save_settings(self.settings, {'lhtool': str(stored)} if stored else {})
            except OSError:
                self.tool_note = 'Using this tool until Walkthrough closes. Could not save the choice.'
        self.refresh_tool()

    def forget_lhtool(self):
        """Go back to the automatic search and forget the remembered tool."""
        self.lhtool = None
        self.lhtool_remembered = False
        self.tool_note = None
        if self.settings is not None:
            try:
                save_settings(self.settings, {})
            except OSError:
                self.tool_note = 'Could not clear the remembered lhtool.exe.'
        self.refresh_tool()

    def refresh_tool(self):
        """Name the tool the next replay will use. Reads release metadata only and never launches it.

        The automatic pick comes from the same function as preflight, for a recording of unknown version:
        the live SteamVR driver's build is the guess when it is an openhouse driver.
        """
        private = not self.anonymize
        self.tool_path = None
        # The live SteamVR driver, shown beside the tool. It is also the guessed build for a recording
        # without a version, so the automatic pick here is the one preflight makes for such a recording.
        driver = replay.live_driver_build()
        self.driver_info = None
        if self.lhtool is not None:
            kind = 'remembered' if self.lhtool_remembered else 'selected'
            try:
                # Refuse network paths before reading any metadata beside the tool.
                name = replay.lhtool_build(replay.local_path(self.lhtool)).name(anonymize=not private)
            except (OSError, ValueError, RuntimeError):
                name = replay.Build().name()
            self.tool_path = self.lhtool
            self.tool_info = f'Replay tool ({kind}): {name}' + (f' at {self.lhtool}' if private else '')
            self.driver_info = replay.driver_note(self.lhtool, driver, anonymize=not private, origin=kind)
            return
        try:
            count = len(replay._lhtool_candidates())
            tool = replay.find_lhtool(anonymize=True, driver=driver)
        except FileNotFoundError:
            self.tool_info = 'Replay tool: no lhtool.exe found. Browse for lhtool.exe from an openhouse release.'
            self.driver_info = replay.driver_note(None, driver, anonymize=not private)
            return
        except (OSError, ValueError, RuntimeError):
            self.tool_info = 'Replay tool: the search failed. Browse for lhtool.exe from an openhouse release.'
            return
        self.tool_path = tool
        self.driver_info = replay.driver_note(tool, driver, anonymize=not private)
        name = replay.lhtool_build(tool).name(anonymize=not private)
        found = 'found' if count == 1 else f'1 of {count} found'
        self.tool_info = (f'Replay tool ({found}): {name}' + (f' at {tool}' if private else '') +
                          f'. {ZIP_PICK}')

    def _keep_tool_current(self):
        """Refresh the Overview line once it is shown, when a recording opens and when a job ends.

        Reads release metadata only, a few small files, and never launches a tool.
        """
        if self.tool_info is not None:
            self.refresh_tool()

    def pick_reflections(self):
        self._pick_file('Choose reflections JSON', Path.home(), ['Reflections report', '*.json'],
                        lambda path: setattr(self, 'reflections', path))

    def pick_scratch(self):
        from imgui_bundle import portable_file_dialogs

        self.dialog = portable_file_dialogs.select_folder('Choose a local folder for temporary files', str(self.scratch))
        self.dialog_action = lambda path: setattr(self, 'scratch', replay._scratch_location(path))

    def pick_share_folder(self):
        from imgui_bundle import portable_file_dialogs

        self.dialog = portable_file_dialogs.select_folder('Choose a folder for the share bundle', str(Path.home()))
        self.dialog_action = self._start_share

    def open_folder(self, folder):
        try:
            if not folder.is_dir():
                raise FileNotFoundError(f'Folder unavailable: {folder}')
            os.startfile(folder)
        except OSError as error:
            private = self.anonymize or folder == self.shared_path
            self.status, self.error = cli.error_message(error, private), True

    def open_report(self, name):
        from .share import open_page

        try:
            page, _, anchor = name.partition('#')
            open_page(self.result.out / page, self.scratch, anchor)
        except OSError as error:
            self.status, self.error = cli.error_message(error, self.anonymize), True

    def poll(self):
        self.overlay.poll()
        if self.dialog is not None and self.dialog.ready(0):
            path = self.dialog.result()
            action = self.dialog_action
            self.dialog = self.dialog_action = None
            if path:
                try:
                    if getattr(action, 'multiple', False):
                        action([Path(item) for item in (path if isinstance(path, list) else [path])])
                    else:
                        action(Path(path[0] if isinstance(path, list) else path))
                except (OSError, ValueError) as error:
                    self.status, self.error = cli.error_message(error, self.anonymize), True
        while True:
            try:
                event, value = self.events.get_nowait()
            except Empty:
                return
            if event == 'cleanup':
                # Shown in place of the finished job's status (never its error), or at once when idle.
                self.note = f'{self.note} {value}' if self.note else value
                if self.worker is None:
                    self.status, self.error, self.note = self.note, True, None
                continue
            if event == 'radio_background' or event.startswith('radio_watch'):
                from . import radio

                radio.handle(self, event, value)  # from the startup or watch thread, not the worker
                continue
            if event == 'progress':
                if not self.cancel.is_set():
                    self.status, self.fraction = value
                    if 0 < self.fraction < .08 and not self.status.startswith('Generating'):
                        self.checks.append(self.status)
                continue
            self.worker.join()
            self.worker = None
            self._keep_tool_current()
            if event == 'loaded':
                self.load(*value)
                if self.result and self.result.room_note:
                    self.status, self.error = self.result.room_note, False
            elif event == 'trimmed':
                self.status, self.fraction = value, 1.
            elif event.startswith('radio'):
                from . import radio

                radio.handle(self, event, value)
            elif event == 'shared':
                self.shared_path = value.out
                self.status = value.note or f'Share bundle ready ({value.png_count} PNGs)'
            else:
                self.status, self.error = value, event == 'error'
            if self.note and not self.error:
                self.status, self.error = self.note, True
            self.note = None
            if self.queued is not None and not self.busy:
                paths, self.queued = self.queued, None
                self.start_recording(paths)

    def render(self, title_font):
        from imgui_bundle import imgui

        from . import panels, theme

        self.poll()
        viewport = imgui.get_main_viewport()
        imgui.set_next_window_pos(viewport.work_pos)
        imgui.set_next_window_size(viewport.work_size)
        imgui.begin('##walkthrough', flags=(imgui.WindowFlags_.no_decoration | imgui.WindowFlags_.no_move |
                                            imgui.WindowFlags_.no_saved_settings | imgui.WindowFlags_.no_scrollbar))
        style = imgui.get_style()
        height = imgui.get_content_region_avail().y - imgui.get_frame_height_with_spacing() - 6
        mark_size = imgui.get_font_size() * 2
        imgui.push_font(title_font)
        title_width = imgui.calc_text_size('Walkthrough').x
        imgui.pop_font()
        sidebar_width = max(imgui.get_font_size() * 15,
                            mark_size + title_width + style.item_spacing.x + 2 * style.window_padding.x + 4)
        imgui.begin_child('sidebar', (sidebar_width, height), imgui.ChildFlags_.border)
        theme.mark(mark_size)
        theme.heading('Walkthrough', title_font)
        imgui.spacing()
        imgui.separator()
        imgui.spacing()
        imgui.push_style_var(imgui.StyleVar_.item_spacing, (style.item_spacing.x, 4))
        for tab in panels.TABS:
            if theme.navigation(tab, self.tab == tab):
                self.tab = tab
        imgui.pop_style_var()
        imgui.set_cursor_pos_y(max(imgui.get_cursor_pos_y(), height - imgui.get_frame_height_with_spacing() - 9))
        about = imgui.button('About')
        imgui.end_child()
        imgui.same_line()
        imgui.push_style_color(imgui.Col_.child_bg, (0, 0, 0, 0))
        imgui.begin_child('page', (0, height), imgui.ChildFlags_.always_use_window_padding)
        imgui.pop_style_color()
        theme.heading(self.tab, title_font)
        imgui.spacing()
        if self.tab not in ('Live overlay', 'Radio over time') and self.result is not None and self.result.synthetic:
            from walkthrough.demo import LABEL

            imgui.text_colored(theme.ACCENT, LABEL)
            imgui.spacing()
        panels.draw(self)
        imgui.end_child()
        imgui.separator()
        if self.busy:
            width = max(1, imgui.get_content_region_avail().x - imgui.get_font_size() * 10)
            queued = ' - the dropped file opens next' if self.queued is not None else ''
            imgui.progress_bar(self.fraction, (width, 0), self.status + queued)
            imgui.same_line()
            imgui.begin_disabled(self.cancel.is_set())
            if imgui.button('Cancel'):
                self.cancel.set()
                self.status = 'Cancelling...'
            imgui.end_disabled()
        else:
            warning = self.result is not None and self.status == self.result.room_note
            color = theme.WARN if warning else theme.GOOD
            imgui.text_colored(theme.BAD if self.error else color, self.status.split('\n')[0])
            if self.error or warning or self.status.startswith(('PNG', 'Clip ')):
                if imgui.is_item_hovered():
                    imgui.set_tooltip(self.status)
        if about:
            imgui.open_popup('About Walkthrough')
        visible, _ = imgui.begin_popup_modal('About Walkthrough', flags=imgui.WindowFlags_.always_auto_resize)
        if visible:
            theme.heading('Walkthrough', title_font)
            imgui.text_unformatted('A walkthrough of your openhouse sessions.')
            imgui.text_unformatted('for openhouse, not affiliated')
            if imgui.button('Close'):
                imgui.close_current_popup()
            imgui.end_popup()
        imgui.end()


def _save_frame(path, width, height):
    from OpenGL import GL
    from PIL import Image

    GL.glPixelStorei(GL.GL_PACK_ALIGNMENT, 1)
    pixels = GL.glReadPixels(0, 0, width, height, GL.GL_RGB, GL.GL_UNSIGNED_BYTE)
    image = Image.frombytes('RGB', (width, height), pixels).transpose(Image.Transpose.FLIP_TOP_BOTTOM)
    with path.open('xb') as stream:
        image.save(stream, format='PNG')


def _run_window(app, screenshots=None, *, smoke=False, capture_scale=1, capture_size=(1200, 735)):
    from imgui_bundle import imgui, implot
    from imgui_bundle.python_backends.glfw_backend import GlfwRenderer
    import glfw
    from OpenGL import GL
    from PIL import Image

    from . import panels, theme

    if not glfw.init():
        raise RuntimeError('Could not initialize the desktop graphics backend.')
    window = context = plot_context = renderer = None
    try:
        glfw.window_hint(glfw.VISIBLE, not smoke)
        glfw.window_hint(glfw.CONTEXT_VERSION_MAJOR, 3)
        glfw.window_hint(glfw.CONTEXT_VERSION_MINOR, 3)
        glfw.window_hint(glfw.OPENGL_PROFILE, glfw.OPENGL_CORE_PROFILE)
        width, height = (dimension * capture_scale for dimension in capture_size)
        window = glfw.create_window(width, height, 'Walkthrough', None, None)
        if window is None or not window:
            raise RuntimeError('Walkthrough needs a desktop graphics driver with OpenGL 3.3.')
        glfw.set_window_size_limits(window, 820, 500, glfw.DONT_CARE, glfw.DONT_CARE)
        with Image.open(Path(__file__).with_name('walkthrough.ico')) as icon:
            glfw.set_window_icon(window, 1, icon.convert('RGBA'))
        glfw.make_context_current(window)
        glfw.swap_interval(0 if smoke else 1)
        context = imgui.create_context()
        plot_context = implot.create_context()
        io = imgui.get_io()
        io.set_ini_filename('')
        io.config_flags |= imgui.ConfigFlags_.nav_enable_keyboard
        scale = capture_scale if smoke else max(1.0, min(2.0, glfw.get_window_content_scale(window)[0]))
        theme.apply(scale)
        title = theme.load_fonts(scale)
        renderer = GlfwRenderer(window)

        def drop(_window, paths):
            app.drop(paths)

        glfw.set_drop_callback(window, drop)

        def frame(save_to=None):
            renderer.process_inputs()
            imgui.new_frame()
            app.render(title)
            imgui.render()
            width, height = glfw.get_framebuffer_size(window)
            GL.glViewport(0, 0, width, height)
            GL.glClearColor(.067, .075, .098, 1)
            GL.glClear(GL.GL_COLOR_BUFFER_BIT)
            draw = imgui.get_draw_data()
            renderer.render(draw)
            if smoke and draw.total_vtx_count == 0:
                raise RuntimeError(f'{app.tab} did not produce draw data.')
            if save_to is not None:
                _save_frame(save_to, width, height)
            glfw.swap_buffers(window)

        if smoke:
            if screenshots is not None:
                screenshots.mkdir(parents=True, exist_ok=True)
            for number, tab in enumerate(panels.TABS, 1):
                app.tab = tab
                glfw.poll_events()
                for _ in range(2):
                    frame()
                name = tab.lower().replace('/', '-').replace(' ', '-')
                frame(screenshots / f'{number:02d}-{name}.png' if screenshots is not None else None)
                print(f'{tab}: rendered 3 frames')
        else:
            while not glfw.window_should_close(window):
                glfw.wait_events_timeout(1 / (30 if app.busy else 60))
                if not glfw.get_window_attrib(window, glfw.ICONIFIED):
                    frame()
    finally:
        app.overlay.stop()
        if app._radio is not None:
            from . import radio

            radio.stop(app)
        if app.worker is not None:
            app.cancel.set()
            app.worker.join()
        if renderer is not None:
            renderer.shutdown()
        if plot_context is not None:
            implot.destroy_context(plot_context)
        if context is not None:
            imgui.destroy_context(context)
        if window:
            glfw.destroy_window(window)
        glfw.terminate()
