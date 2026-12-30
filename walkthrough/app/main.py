"""Walkthrough desktop controller, frame loop and Windows entry point."""

from contextlib import suppress
from dataclasses import replace
from functools import partial
import json
import os
from pathlib import Path
from queue import Empty
import re
import stat
import sys
from tempfile import gettempdir
from threading import Event, Lock, Thread

from . import redraw, safety


def main(argv=None):
    from . import shell

    shell.set_app_id()  # first, so even a startup failure's message box groups under Walkthrough's own icon
    hooks = safety.Hooks()
    with hooks.installed():
        try:
            from . import jobs

            try:
                jobs.start()
            except OSError as error:
                # Windows may refuse the job (for example inside a restricted parent job). Keep the app usable;
                # each worker still stops its own child processes.
                safety.record('process-job', error)
            return _launch(argv, hooks)
        except (KeyboardInterrupt, SystemExit):
            if hooks.app is not None:
                with suppress(Exception):
                    hooks.app.shutdown()
            raise
        except Exception:
            sys.excepthook(*sys.exc_info())
            return 1


def _launch(argv, hooks):
    # Match the CLI before the GUI backend or report helpers load NumPy.
    os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')
    from walkthrough import replay, safe_tree
    from walkthrough.arguments import argument_parser
    from walkthrough.report import lower_priority

    parser = argument_parser(argv, prog='walkthrough-app', description=__doc__)
    parser.add_argument('--anonymize', action='store_true', help='replace identifiers and hide local paths')
    parser.add_argument('--smoke', action='store_true', help='render each tab offscreen using a synthetic room')
    parser.add_argument('--screenshots', type=Path, metavar='DIR', help='save PNGs of the synthetic tabs with --smoke')
    parser.add_argument('--smoke-scale', type=float, choices=(1., 1.5, 2.), default=1.,
                        help='UI scale for offscreen screenshots')
    args = parser.parse_args(argv)
    if args.screenshots and not args.smoke:
        parser.error('--screenshots requires --smoke')
    lower_priority()
    if args.smoke:
        from .demo import make_result
        from .radio import demo_view

        with safe_tree.TemporaryFolder(prefix='walkthrough-smoke-', anonymize=args.anonymize) as temporary:
            root = Path(temporary)
            app = hooks.app = App(root, root, anonymize=args.anonymize)
            app.load(make_result(root))
            app.radio.view = demo_view(args.anonymize)
            _run_window(app, args.screenshots, smoke=True, capture_scale=args.smoke_scale)
    else:
        reports = replay._local_appdata() / 'Walkthrough' / 'Reports'
        scratch = replay._scratch_location(gettempdir())
        anonymous, last = args.anonymize, None
        while True:
            # Each view owns its event queue, report, history, workers and ImGui context.
            app = hooks.app = App(reports, scratch, anonymize=anonymous, settings=settings_path())
            if last is not None:
                app.keep_choices(last)
            app.start_tool_check()
            previous = safe_tree.set_reporter(app.cleanup_note)
            try:
                _run_window(app)
                app.shutdown()
            finally:
                safe_tree.set_reporter(previous)
            if app.restart_anonymous is None:
                break
            anonymous, last = app.restart_anonymous, app
    return 0


SETTINGS_BYTES = 64 * 1024
# Must match replay._rank for a known recording version. The Overview names the pick for an unknown version.
ZIP_PICK = ('A bug-report zip prefers an exact build match, then the newest unmodified and then the newest '
            'modified tool at least as new as its recording, then a tool of unknown version, and stops only '
            'if every found tool is older.')
NO_BUG_REPORTS = ('There is no bug reports folder yet. Choose Save last 5 minutes in the openhouse overlay, '
                  'then try again.')
BAD_REFLECTIONS = ('The reflections file is missing or not usable. On the Reflections page, choose another file or '
                   'choose Remove selected file. Then open the recording again.')


def _reflections_usable(path):
    """True if the 3D room can read this reflections file: an existing JSON object. Read on a worker."""
    from walkthrough import room3d

    try:
        return room3d.read_json(Path(path)) is not None
    except (OSError, ValueError, RecursionError):
        return False


def settings_path():
    """Walkthrough's own settings, beside its Reports folder."""
    from walkthrough import replay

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
    from walkthrough import replay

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


PATH_CHOICES = ('scratch', 'reflections', 'catalog')  # remembered as plain text, checked again at every start


def stored_path(value):
    """A remembered folder or file as a local absolute path, or None. Never probes a network path."""
    from walkthrough import replay

    if not isinstance(value, str) or not 0 < len(value) < 32768 or '\0' in value:
        return None
    path = Path(value)
    try:
        if not path.is_absolute():
            return None
        replay.local_path(path)
    except (OSError, ValueError, RuntimeError):
        return None
    return path


def load_settings(path):
    from walkthrough import replay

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
    from walkthrough import replay

    # Preserve unknown preferences, but never carry a broken choice into the next save.
    data = data.copy()
    if stored_lhtool(data.get('lhtool')) is None:
        data.pop('lhtool', None)
    if data.get('replay_priority') not in replay.REPLAY_PRIORITIES:
        data.pop('replay_priority', None)
    if not isinstance(data.get('use_saved'), bool):
        data.pop('use_saved', None)
    for key in PATH_CHOICES:
        # Kept even while it is missing: a drive that is unplugged today is not a broken choice.
        if not isinstance(data.get(key), str):
            data.pop(key, None)
    try:
        payload = json.dumps(data, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')
    except (ValueError, RecursionError) as error:
        raise OSError('Could not encode the settings.') from error
    if len(payload) > SETTINGS_BYTES:
        raise OSError('The settings file would be too large.')
    path.parent.mkdir(parents=True, exist_ok=True)
    if not replay._physical_entry(path.parent, stat.S_ISDIR):
        raise OSError('The settings folder is not a plain local folder.')
    if os.path.lexists(path) and not replay._physical_entry(path, stat.S_ISREG):
        raise OSError('The settings file is not a plain file.')
    staged = path.with_name(f'{path.name}.{os.getpid()}.new')
    try:
        with staged.open('xb') as stream:
            stream.write(payload)
        os.replace(staged, path)
    except BaseException:
        if replay._physical_entry(staged, stat.S_ISREG):
            staged.unlink()
        raise


def update_setting(path, key, value):
    data = load_settings(path)
    if value is None:
        data.pop(key, None)
    else:
        data[key] = value
    save_settings(path, data)


class App:
    def __init__(self, reports, scratch, *, anonymize=False, settings=None):
        from walkthrough import known_folders, replay
        from .live import Overlay

        self.anonymize = anonymize
        self.restart_anonymous = None
        self.use_saved = True
        self.preview = None  # Only a headline. The report and its actions wait for the full content check.
        self.preview_changed = False
        self.motion_worker = None
        self.reports = reports
        self.storage = None
        self.scratch = scratch
        self.first_look = None  # what the live log says until the report is there, and how to run the full check
        self.looked_at = None   # and which file that was
        self.looking = None     # who may still replace it, because reading all of the recording takes longer
        self.newest = None  # the newest recording that openhouse saved, for Home
        self.newest_due = 0.
        self.recordings = replay._local_appdata() / 'openhouse' / 'recordings'
        self.bug_reports = known_folders.documents() / 'openhouse reports'  # where openhouse saves them
        # Only the desktop launch passes a settings file. Smoke runs and tests remember nothing.
        self.settings = settings
        self.replay_priority = 'normal'
        self.lhtool = None
        self.lhtool_remembered = False  # loaded from settings rather than browsed in this session
        self.tool_path = None  # the tool the Overview names
        self.tool_info = None
        self.driver_info = None  # the live SteamVR driver's build and whether the tool matches it
        self.tool_note = None
        self.tool_warning = None
        self.tool_pending = False  # a check is running on a worker
        self._tool_check = 0  # number of the newest check; older results are dropped
        if settings is not None:
            preferences = load_settings(settings)
            if isinstance(preferences.get('use_saved'), bool):
                self.use_saved = preferences['use_saved']
            if preferences.get('replay_priority') in replay.REPLAY_PRIORITIES:
                self.replay_priority = preferences['replay_priority']
            remembered = preferences.get('lhtool')
            self.lhtool = stored_lhtool(remembered)
            self.lhtool_remembered = self.lhtool is not None
            if remembered is not None and self.lhtool is None:
                self.tool_note = ('The remembered lhtool.exe is no longer usable. '
                                  'Walkthrough searches for one until you choose another in Replay settings.')
        self.reflections = None
        self.tab = 'Home'
        self.advanced = False
        self._sidebar_tab = None
        self.expanded = set()  # pages with More detail open
        self.station_check = None
        self.version_check = None  # this recording replayed by two openhouse versions
        self.version_runs = {}  # those replays by tool, for a repeat or a third version
        self.version_first = False  # replay only the start of a long recording
        self.brief = False  # the page is drawn below its card
        self.guide = None  # a repeat test to show unfolded
        self.capturing = False
        self.reset_scroll = False
        self.search = ''
        self.map_device = None
        self.map_moment = None
        self.map_mode = 0
        self.placement_device = None
        self.focus_device = None
        self.focus_time = None
        self.player = None
        self.focus_evidence = None
        self.focus_group = 'clips'
        self.full_time = False
        self.all_devices = False
        self.result = None
        self.data = None
        self.textures = None  # owned by the current window, never by a worker
        self.radio_device = 0
        self.wireless_plot_device = None
        self.status = 'Ready'
        self.error = False
        self.fraction = 0.
        self.shared_path = None
        self.dialog = None
        self.dialog_action = None
        self.wake = redraw.Wake()
        self.events = redraw.EventQueue(self.wake)
        self.note = None
        self.cancel = Event()
        self._cancel_lock = Lock()
        self._clear_started = False
        self._frame_done = Event()
        self._frame_done.set()
        self._drawing = False
        self._after_frame = None  # an analysis that was started from a page that is still being drawn
        self.worker = None
        self.worker_area = 'replay'
        self.checks = []
        self.clip_roll = (15., 10.)
        self.timeline_focus = None
        self.sessions = None
        self.draw_failures = {}
        self._paused_scrolled = None
        self._staged_names = None
        self.pending_draw = {}
        self.draw_notice = None
        self.overlay = Overlay(self.show_error, wake=self.wake)
        self._radio = None
        self.previous_failure = None
        self.queued = None  # a drop that waits for the running job
        self.room_check = None  # hold the queued recording until the user continues
        self.shortcut_confirm = False  # About asks once more before writing to the Start menu
        self.shortcut_note = None
        self.catalog_folder = None  # the library folder chosen in Compare sessions, if not the default
        self._missing = {}  # what the start-up message says about each remembered choice that is gone
        self._restore_paths()

    def _restore_paths(self):
        """Use the scratch folder, reflections file and library folder chosen in an earlier run, if still there."""
        from walkthrough import replay

        if self.settings is None:
            return
        preferences, missing = load_settings(self.settings), self._missing
        if (value := preferences.get('scratch')) is not None:
            folder = stored_path(value)
            try:
                folder = replay._scratch_location(folder) if folder is not None and folder.is_dir() else None
            except (OSError, ValueError, RuntimeError):
                folder = None
            if folder is not None:
                self.scratch = folder
            else:
                missing['scratch'] = ('The remembered scratch folder is not available. Temporary files go to the '
                                      'default folder until you choose another in Replay settings.')
        if (value := preferences.get('reflections')) is not None:
            # Kept while its file is missing, so that the Reflections page names it and offers to remove it.
            self.reflections = stored_path(value)
            if self.reflections is None:
                missing['reflections'] = ('The remembered reflections file is not available. '
                                          'No reflections file is used.')
            elif not self.reflections.is_file():
                missing['reflections'] = ('The remembered reflections file is not available. Choose another one or '
                                          'choose Remove selected file on the Reflections page.')
        if (value := preferences.get('catalog')) is not None:
            folder = stored_path(value)
            if folder is not None and folder.is_dir():
                self.catalog_folder = folder
            elif not self.anonymize:  # Compare sessions is not shown while IDs are hidden
                missing['catalog'] = ('The remembered library folder is not available. Compare sessions shows the '
                                      'default library until you choose a folder there.')
        if missing:
            self.status, self.error = ' '.join(missing.values()), True

    def _chosen(self, key):
        """The user chose again: take that sentence out of the start-up message, if it still shows."""
        note = ' '.join(self._missing.values())
        if self._missing.pop(key, None) and self.status == note:
            self.status, self.error = ' '.join(self._missing.values()) or 'Ready', bool(self._missing)

    def _remember(self, key, value, what):
        """Store a chosen path for the next start, or forget it. Only a path on a local disk is stored."""
        if self.settings is None:
            return
        self._chosen(key)
        if self.anonymize and value is not None:  # a path can hold a name; an entry stored earlier stays as it is
            self.status, self.error = (f'Using this {what} until Walkthrough closes. '
                                       'Folders are not remembered while IDs are hidden.'), False
            return
        kept = None if value is None or stored_path(str(value)) is None else str(value)
        try:
            update_setting(self.settings, key, kept)
        except OSError as error:
            safety.record(what, error)
            self.show_error(f'Could not save the {what}. This choice applies until Walkthrough closes.')
        else:
            if value is not None and kept is None:
                self.status, self.error = (f'Using this {what} until Walkthrough closes. '
                                           'Only a file or folder on a local disk is remembered.'), False

    @safety.action('picker')
    def choose_scratch(self, folder):
        from walkthrough import replay

        self.scratch = replay._scratch_location(folder)
        self._remember('scratch', self.scratch, 'scratch folder')

    @safety.action('picker')
    def choose_reflections(self, path):
        """Use this reflections file for new recordings, or none, and remember that."""
        self.reflections = path
        self._remember('reflections', path, 'reflections file')

    @safety.action('sessions')
    def remember_library(self, folder):
        """The library folder just chosen in Compare sessions. The default one needs no entry."""
        self.catalog_folder = None if folder == self.reports / 'catalog' else folder
        self._remember('catalog', self.catalog_folder, 'library folder')

    def show_error(self, message):
        self.status, self.error = message, True
        if self.busy:
            # Keep a concurrent failure visible after the next progress update.
            self.note = message
        else:
            self.fraction = 0.

    def shutdown(self, *, fatal=False):
        # Replay checks for cancellation at least once per second while its child runs.
        self.cancel.set()
        self.looking = None
        safety.guard(self, 'overlay', self.overlay.stop)
        if (share := sys.modules.get('walkthrough.app.share')) is not None:
            safety.guard(self, 'background', share.close_views)  # closed Edge windows, with the same grace period
        if self._radio is not None:
            from . import radio

            safety.guard(self, 'radio', radio.stop, self, timeout=.5 if fatal else 10)
        if self.worker is not None:
            safety.guard(self, 'background', self.worker.join, timeout=1.5 if fatal else 10)
            if fatal and self.worker.is_alive():
                # The fatal log and dialog are complete. Avoid interpreter teardown
                # racing a stalled native read or a worker holding an I/O lock.
                os._exit(1)

    @property
    def radio(self):
        """State of the Radio over time tab, made when first used."""
        if self._radio is None:
            from .radio import RadioState

            self._radio = RadioState()
        return self._radio

    @safety.action('radio')
    def start_radio_update(self, imports=None, *, background=False):
        from . import radio

        if background:
            radio.update_in_background(self)
        else:
            radio.update(self, imports)

    @safety.action('drop')
    def drop(self, paths):
        """A file dropped on the window. Busy: it waits for the current job and the status line says so."""
        if self.dialog is not None:
            self.status, self.error = 'Close the open file dialog, then drop the file again.', True
        elif self.busy or self.room_check:
            self.queued = paths
        else:
            self._open_drop(paths)

    def _open_drop(self, paths):
        suffixes = {Path(path).suffix.lower() for path in paths}
        if '.jsonl' in suffixes and suffixes <= {'.jsonl', '.txt', '.zip'}:
            self.navigate('Radio over time')
            if self.radio.loading is not None:
                self.queued = paths
                self.status = 'Waiting for radio history before importing the dropped files.'
            else:
                self.start_radio_update([Path(path) for path in paths])
        else:
            from walkthrough import replay

            names = [Path(path).name.lower() for path in paths]
            if not any(replay._capture_stem(name) is not None or name.endswith('.zip') for name in names):
                # None of these names can be a recording. Say so here: starting an analysis closes the open report.
                self.show_error('Select an .lhraw, .lhraw.gz or bug-report .zip.')
                return
            self.start_recording(paths)

    def _start_queued(self):
        paths, self.queued = self.queued, None
        self.room_check = None
        self._open_drop(paths)

    @property
    def busy(self):
        return self.worker is not None

    @property
    def checking_recording(self):
        return self.busy and self.worker_area in ('replay', 'demo')

    def navigate(self, tab):
        """A route selected during drawing needs another frame for the new page."""
        self.player = None
        if tab == 'Wireless loss' and self.tab == 'Home' and self.data:
            self.radio_device = self.data.default_wireless
        self.tab = tab
        self.reset_scroll = True
        self.wake()

    def show_moment(self, device, moment, *, evidence=None, group='clips'):
        lead = self.data.cards.get('Tracking') if self.data else None
        shown = lead and ((lead.device or None, lead.moment if lead.clip else None), lead.second)
        if lead is None or (device or None, moment) not in shown:
            self.expanded.add('Timeline')  # The card only shows the main interruption, or the jump that came second.
        elif moment is not None and self.data.cards['Timeline'].rating == 'Not enough data':
            self.expanded.add('Timeline')  # No card for this moment, but its clip is still listed.
        self.timeline_focus = self.focus_time = moment
        self.focus_device = device
        self.focus_evidence, self.focus_group = evidence, group
        self.full_time = self.all_devices = False
        self.navigate('Timeline')

    def show_spot(self, device, moment):
        self.map_device, self.map_moment = device, moment
        self.map_mode = 0
        self.navigate('Body map')

    def show_placement(self, device):
        self.placement_device = device
        self.expanded.add('Body')
        self.navigate('Body')

    def show_wireless(self, device):
        self.expanded.add('Wireless loss')
        self.navigate('Wireless loss')
        self.radio_device = self.data.wireless_names.index(device)  # from Home, navigate picks another one

    def cleanup_note(self, message):
        from walkthrough import safe_tree

        # The CLI can include a private folder path. Rebuild its notice without that path.
        if message not in (safe_tree.LINK_REMOVED, safe_tree.REPLACED):
            safety.record('temporary folder', OSError(message))
            count = re.match(r'Could not remove (\d{1,12}) temporary items?\.', message)
            message = safe_tree.left_message(int(count[1])) if count else 'Could not clean up temporary files.'
        self.events.put(('cleanup', message))

    @safety.action('report')
    def load(self, result, data=None, read_motion=None):
        from walkthrough.report import check_report
        from .panels import PanelData

        self.radio_device = 0
        self.shared_path = self.station_check = None
        self._forget_versions()
        self.navigate('Home')
        self.result = self.data = None
        if self.anonymize and (result.source is not None or not (result.synthetic or result.anonymized)):
            self.show_error('Reopen the recording to build an anonymous report.')
            return
        if data is None:
            data = PanelData.load(result)
        else:
            check_report(data.radio)
        self.timeline_focus = None
        self.expanded.clear()
        self.placement_device = None
        lead = data.cards.get('Tracking')
        # The live log can name a tracker that was off while these minutes were recorded. The maps have no path for it.
        self.focus_device = self.map_device = lead.device if lead and lead.device in data.body['devices'] else None
        self.focus_time = lead.moment if lead else None
        self.map_moment = None if lead and lead.kind else self.focus_time  # The map has a pin for each interruption.
        self.focus_evidence, self.focus_group = None, 'clips'
        self.map_mode = 0
        self.full_time = self.all_devices = False
        self.radio_device = data.default_wireless
        self.wireless_plot_device = None
        self.clip_range = self.station_check = None
        self.clip_roll = (data.activity or {}).get('pre_roll_s', 15.), (data.activity or {}).get('post_roll_s', 10.)
        self.result, self.data = result, data
        self.first_look = self.looking = None
        self.status, self.error = 'Reports ready', False
        data.motion = getattr(result, 'motion', None)
        if read_motion and data.activity and data.activity['clips']:
            def read():
                from walkthrough import replay
                with suppress(OSError, replay.RunCancelled):
                    data.motion = read_motion(data, lambda: self.data is not data or self.cancel.is_set())
                    self.wake()

            self.motion_worker = Thread(target=read, name='walkthrough-motion', daemon=True)
            self.motion_worker.start()

    def _run_task(self, task, progress, cancel):
        from walkthrough import replay

        def checkpoint():
            # Each tiny OpenGL call releases the GIL. Let the renderer finish its batch
            # instead of making it wait for another Python timeslice after every call.
            if not self._frame_done.is_set() and not cancel():
                self._frame_done.wait(.05)
            return cancel()

        token = replay.worker_cancel.set(checkpoint)
        try:
            return task(progress, checkpoint)
        finally:
            replay.worker_cancel.reset(token)

    @safety.action('background')
    def _start(self, task, *, sharing=False, keep_result=False, area='replay', keep_look=False):
        from walkthrough import replay

        if self.busy or self.dialog is not None:
            return
        if self._drawing and not sharing and not keep_result:
            # A button on a page. The rest of that page still shows the open report, so it closes after this frame.
            if self._after_frame is None:
                self._after_frame = partial(self._start, task, area=area, keep_look=keep_look)
            return
        self.shared_path = None
        if area in ('replay', 'clip', 'demo', 'stations', 'versions'):
            self.storage = None
        if not sharing and not keep_result:
            # A new analysis owns the whole view, even if it fails or is cancelled. Only the first look at the same
            # recording stays, with its button to run the check, until there is a new one.
            if not keep_look:
                self.first_look = self.looking = None
            self.navigate('Overview')
            self.checks.clear()
            self.result = self.data = self.station_check = None
            self._forget_versions()
            self.radio_device = 0
        self.previous_failure = None
        self._clear_started = False
        self.cancel.clear()
        self.error = False
        self.fraction = 0.
        self.status = 'Starting'

        def progress(stage, fraction):
            if self._staged_names:
                stage = stage.replace(*self._staged_names)
            self.events.put(('progress', (stage, fraction)))

        def work():
            try:
                event, result = self._run_task(task, progress, self.cancel.is_set)
                self.events.put((event, result))
            except replay.RunCancelled:
                self.events.put(('cancelled', 'Cancelled'))
            except replay.RoomChanged as error:
                self.events.put(('room_changed', safety.failure(area, error)))
            except BaseException as error:  # every worker exit must release the controls
                self.events.put(('error', safety.failure(area, error)))

        # Publish only started threads. A failed start must not strand the Cancel button.
        worker = Thread(target=work, name='walkthrough-worker', daemon=True)
        worker.start()
        self.worker_area = area
        self.worker = worker

    def _report_output(self, prefix):
        from .output import destination

        return destination(self.reports, prefix)

    def _build_report(self, prefix, cancel, build, pages=None):
        from .output import staged_output
        from .panels import PanelData

        target = self._report_output(prefix)
        remember = None
        with staged_output(target, cancel) as staged:
            # Progress text names the final folder, not the private staging folder that disappears on publish.
            self._staged_names = (str(staged), str(target))
            try:
                result = build(staged / 'report')
                data = PanelData.load(result)
                with suppress(OSError, ValueError):
                    remember = pages and pages.prepare(result, data, target, cancel)
            finally:
                self._staged_names = None
        if remember and not cancel():
            with suppress(OSError):
                remember()
        out = target / 'report'
        return 'loaded', (replace(result, out=out, index=out / 'index.html'), data)

    @safety.action('replay')
    def start_recording(self, source, *, room=None, expected_recording=None, expected_room=None, keep_look=False):
        if self.busy:
            return
        self._keep_tool_current()  # a release extracted since the last look is named before the run
        lhtool, reflections = self.lhtool, self.reflections
        no_cache = not self.use_saved
        priority = self.replay_priority
        library = self.sessions.folder if not self.anonymize and self.sessions else None
        remembered = lhtool is not None and self.lhtool_remembered
        again = partial(self.start_recording, source, room=room, expected_recording=expected_recording,
                        expected_room=expected_room, keep_look=True)

        def analyze(progress, cancel):
            from walkthrough import cli, replay
            from . import first_look, motion, reopen

            recording = replay.pair_dropped([Path(path) for path in source]) if isinstance(source, list) else source
            if (isinstance(recording, Path) and replay._capture_stem(recording.name) is None
                    and recording.suffix.lower() != '.zip'):
                raise replay.InputError('Select an .lhraw, .lhraw.gz or bug-report .zip.')
            if reflections is not None and not _reflections_usable(reflections):
                # Otherwise the whole replay runs first and the 3D room fails at the end, for every recording.
                return 'error', BAD_REFLECTIONS
            if room is not None:
                # Keep the explicit pair in RunResult.source for later trims and rebuilds.
                recording = replay.intake(recording, cancel=cancel, room_override=room)

            pages = reopen.Pages(self, recording, library, remembered) if not no_cache and reopen.build() else None
            if pages and not expected_recording and not expected_room and (hit := pages.restore(progress, cancel, again)):
                return 'loaded', hit

            def build(out):
                progress('Reading the live log', 0.)
                first_look.publish(self, recording, again)
                replay.check_cancel(cancel)
                return cli.run_all(recording, out, self.anonymize, progress, cancel, lhtool=lhtool,
                                   reflections=reflections, scratch_dir=self.scratch, remembered_lhtool=remembered,
                                   no_cache=no_cache, replay_priority=priority, placement_catalog=library,
                                   expected_recording=expected_recording, expected_room=expected_room,
                                   read_motion=motion.read, page_cache=pages)

            return self._build_report('session-', cancel, build, pages)

        self._start(analyze, keep_look=keep_look)

    def _cancel_job(self):
        with self._cancel_lock:
            if not self._clear_started:
                self.cancel.set()
                self.preview, self.preview_changed = None, False
                self.status = 'Cancelling...'

    def _begin_clear(self, cancel):
        from walkthrough import replay

        # Stop accepting clicks before the last check, including a click from a frame already drawing.
        with self._cancel_lock:
            self._clear_started = True
        replay.check_cancel(cancel)

    @safety.action('background')
    def clear_analyses(self):
        if self.busy:
            return

        def clear(progress, cancel):
            from walkthrough import saved

            progress('Clearing saved analyses', .5)
            if self.motion_worker:
                self.motion_worker.join()
            self._begin_clear(cancel)
            if not saved.clear():
                return 'error', 'Some saved analyses could not be cleared. Check access and close other analyses.'
            return 'cleared', 'Saved analyses cleared. Reports and recordings were kept.'

        self._start(clear, keep_result=True, area='background')

    @safety.action('demo')
    def start_demo(self):
        if self.busy:
            return
        no_cache = not self.use_saved

        def analyze(progress, cancel):
            from walkthrough.demo import run
            from . import motion

            return self._build_report('demo-', cancel,
                                      lambda out: run(out, progress, cancel, scratch_dir=self.scratch,
                                                      no_cache=no_cache, read_motion=motion.read))

        self._start(analyze, area='demo')

    @safety.action('picker')
    def pick_trim(self, clip=None, number=None, *, active_only=False):
        from .clips import pick

        pick(self, clip, number, active_only)

    @property
    def can_check_stations(self):
        return bool(self.result and self.result.source and not self.anonymize and not self.result.anonymized
                    and not self.result.synthetic)

    @property
    def too_few_stations(self):
        """The sentence to show in place of the moved-station check, or None when the room has enough stations.

        The check lines the stations up against each other and needs three for that. The open report already
        lists the stations of its room map, so the extra replay is not started just to find that out.
        """
        from walkthrough.report import unused
        from walkthrough.station_check import FEW_STATIONS

        if not self.data:
            return None
        bases = self.data.coverage['bases']
        count = sum(not unused(base) for base in bases.values()) or len(bases)
        if count >= FEW_STATIONS:
            return None
        if count < len(bases):
            return f'This check needs three base stations. This recording saw {count} from the room map.'
        return f'This check needs three base stations. The room map of this recording has {count}.'

    @safety.action('stations')
    def check_stations(self):
        if self.busy or self.dialog is not None or not self.can_check_stations:
            return
        if few := self.too_few_stations:
            self.status, self.error = few, False
            return
        self._keep_tool_current()
        source, priority, tool = self.result.source, self.replay_priority, self.lhtool
        remembered = tool is not None and self.lhtool_remembered
        inputs = self.data.body['inputs']
        expected, expected_room = inputs['recording']['sha256'], inputs.get('source_room', {}).get('sha256')

        def told(text, fraction):
            # As in a full check: one line for the first steps, then the seconds of the replay, which show that it runs.
            return ('Checking the recording and replay tool' if fraction < .08 else
                    text.replace('Replaying recording', 'Checking the base stations'))

        def check(progress, cancel):
            from walkthrough import station_check

            return 'stations', station_check.run(
                source, self.scratch, lhtool=tool, remembered=remembered, cancel=cancel, replay_priority=priority,
                expected_recording=expected, expected_room=expected_room,
                progress=lambda text, fraction: progress(told(text, fraction), max(fraction, .08)))

        self.station_check = None
        self._start(check, keep_result=True, area='stations')

    def _forget_versions(self):
        """Another recording, or a new report of this one: nothing that two versions did with the last one counts."""
        self.version_check = None
        self.version_runs = {}
        self.version_first = False

    @property
    def can_try_version(self):
        return self.can_check_stations

    @safety.action('picker')
    def pick_version(self):
        from walkthrough import known_folders

        downloads = known_folders.downloads()
        self._pick_file('Choose the lhtool.exe of another openhouse version',
                        downloads if downloads.is_dir() else Path.home(), ['Replay tool', 'lhtool.exe'], self.try_version)

    @safety.action('versions')
    def try_version(self, path=None, *, repeat=False):
        """Replay the open recording with the usual replay tool and with this one. Does not change the usual one.

        A repeat replays the two tools of the answer on the page, whatever was chosen or cancelled since."""
        from walkthrough import wear
        from walkthrough.body_roles import not_worn
        from walkthrough.try_version import FIRST_S

        if self.busy or self.dialog is not None or not self.can_try_version:
            return
        shown = self.version_check if repeat else None
        other = stored_lhtool(str(shown.b.tool if shown else path))
        if other is None:
            self.show_error('Choose a file named lhtool.exe on a local disk, not a link to one.')
            return
        self._keep_tool_current()
        source, priority, kept = self.result.source, self.replay_priority, self.version_runs
        tool = shown.a.tool if shown else self.lhtool
        remembered = tool is not None and tool == self.lhtool and self.lhtool_remembered
        first = shown.first if shown else FIRST_S if self.version_first else None
        inputs = self.data.body['inputs']
        expected, expected_room = inputs['recording']['sha256'], inputs.get('source_room', {}).get('sha256')
        skip = {device for device, row in self.data.body['devices'].items() if not_worn(row)}
        unworn = {device: [(a, b) for a, b, _ in wear.spans(self.data.replay, device)]
                  for device in self.data.body['devices']}

        def compare(progress, cancel):
            from walkthrough import try_version

            return 'versions', try_version.run(
                source, other, self.scratch, lhtool=tool, remembered=remembered, first=first, repeat=repeat, skip=skip,
                unworn=unworn, kept=kept, cancel=cancel, replay_priority=priority, expected_recording=expected,
                expected_room=expected_room, progress=lambda text, fraction: progress(text, max(fraction, .08)))

        self._start(compare, keep_result=True, area='versions')

    @safety.action('share')
    def _start_share(self, parent):
        from .sessions import PLACEMENT_NOTICE, pending_placements, placements_changed

        if self.result is None or self.busy:
            return
        if pending_placements(self):
            self.show_error(PLACEMENT_NOTICE)
            return
        result = self.result
        library = self.sessions.folder if not self.anonymize and self.sessions else None
        body = self.data.body if library and result.source and not result.anonymized else None

        def write_share(progress, cancel):
            from walkthrough import catalog, replay
            from .share import export

            replay._scratch_location(self.reports)
            # A correction may have been saved since the library was opened.
            if body and placements_changed(body, catalog.read(library)):
                return 'error', 'Saved placements changed. Refresh the recording library and rebuild before sharing.'
            return 'shared', export(result, parent, self.scratch, progress, cancel)

        self._start(write_share, sharing=True, area='share')

    def keep_choices(self, last):
        """Carry this run's Replay settings into the view that replaces the last one."""
        for key in ('scratch', 'reflections'):
            if getattr(last, key) != getattr(self, key):
                self._chosen(key)  # chosen in the last view, so this view's start-up message is wrong about it
        for name in ('scratch', 'reflections', 'use_saved', 'replay_priority',
                     'lhtool', 'lhtool_remembered', 'tool_note'):
            setattr(self, name, getattr(last, name))

    def _pick_file(self, title, folder, filters, action):
        from imgui_bundle import portable_file_dialogs

        self.dialog = portable_file_dialogs.open_file(title, str(folder), filters)
        self.dialog_action = action

    @safety.action('picker')
    def pick_recording(self):
        folder = self.bug_reports
        if not folder.is_dir():
            folder = self.recordings if self.recordings.is_dir() else Path.home()
        self._pick_file('Open an openhouse recording', folder,
                        ['Recordings and bug reports', '*.lhraw *.lhraw.gz *.zip'], self.start_recording)

    def loose_recording(self):
        """The open report's recording file if it came without its own room map, or None."""
        from walkthrough import replay

        source = self.result.source if self.result and self.result.room_note else None
        path = source.recording if isinstance(source, replay.Inputs) else source
        return path if path is not None and replay._capture_stem(path.name) is not None else None

    @safety.action('picker')
    def pick_room(self):
        from walkthrough import catalog

        path = self.loose_recording()

        def chosen(room):
            try:
                error = catalog.map_error(room)
            except OSError:
                error = 'Could not read the file.'
            if error:
                # Keep the open report. Starting a replay would close it first.
                self.show_error(f'Not a usable room map. {error} Choose another file.')
            else:
                self.start_recording(path, room=room)

        if path is not None:
            self._pick_file('Choose the room map saved with this recording', path.parent, ['Room map', '*.json'],
                            chosen)

    @safety.action('picker')
    def pick_lhtool(self):
        from walkthrough import known_folders

        # Where the README tells players to extract the openhouse release.
        downloads = known_folders.downloads()
        self._pick_file('Choose lhtool.exe', downloads if downloads.is_dir() else Path.home(),
                        ['Replay tool', 'lhtool.exe'], self.choose_lhtool)

    @safety.action('tool')
    def choose_use_saved(self, enabled):
        if not isinstance(enabled, bool) or enabled == self.use_saved:
            return
        self.use_saved = enabled
        if self.settings is not None:
            try:
                update_setting(self.settings, 'use_saved', enabled)
            except OSError as error:
                safety.record('saved analyses', error)
                self.show_error('Could not save the analysis choice. It applies until Walkthrough closes.')

    @safety.action('tool')
    def choose_replay_priority(self, priority):
        from walkthrough import replay

        if priority not in replay.REPLAY_PRIORITIES:
            return
        self.replay_priority = priority
        if self.settings is not None:
            try:
                update_setting(self.settings, 'replay_priority', priority)
            except OSError as error:
                safety.record('replay speed', error)
                self.show_error('Could not save replay speed. This choice applies until Walkthrough closes.')

    @safety.action('tool')
    def choose_lhtool(self, path):
        """Use a browsed tool now, and remember it when it is a plain lhtool.exe."""
        self.lhtool = path
        self.lhtool_remembered = False
        self.tool_note = None
        self._has_tool()
        if self.settings is not None:
            stored = stored_lhtool(str(path))
            if stored is None:
                self.tool_note = 'Using this tool until Walkthrough closes. Only a plain lhtool.exe is remembered.'
            try:
                update_setting(self.settings, 'lhtool', str(stored) if stored else None)
            except OSError as error:
                self.show_error(safety.failure('tool', error))
                self.tool_note = 'Using this tool until Walkthrough closes. Could not save the choice.'
        self.start_tool_check()

    def _has_tool(self):
        """A replay tool was chosen or found, so the message that there was none is over."""
        from walkthrough import replay

        if self.status in (replay.APP_MISSING_LHTOOL, replay.PICKED_MISSING):
            self.status, self.error = 'Ready', False

    @safety.action('tool')
    def forget_lhtool(self):
        """Go back to the automatic search and forget the remembered tool."""
        self.lhtool = None
        self.lhtool_remembered = False
        self.tool_note = None
        if self.settings is not None:
            try:
                update_setting(self.settings, 'lhtool', None)
            except OSError as error:
                self.show_error(safety.failure('tool', error))
                self.tool_note = 'Could not clear the remembered lhtool.exe.'
        self.start_tool_check()

    def start_tool_check(self, *, announce=True):
        """Name the tool the next replay will use, worked out on a worker thread.

        The driver read, the tool search and the driver note all run there; the UI thread only applies the
        result. Each check has a number, and a result older than the newest check is dropped. A failure always
        shows on the Overview; with announce=False it leaves the status line to the job that just ended.
        """
        self._tool_check += 1
        check, self.tool_pending = self._tool_check, True
        lhtool, remembered, anonymize = self.lhtool, self.lhtool_remembered, self.anonymize

        def work():
            try:
                result = (True, self._tool_display(lhtool, remembered, anonymize))
            except (Exception, SystemExit) as error:
                result = (False, error)
            self.events.put(('tool_ready', (check, result, announce)))

        Thread(target=work, name='walkthrough-tool', daemon=True).start()

    def refresh_tool(self):
        """Name the tool the next replay will use, here and now. Reads release metadata only and never launches it.

        The automatic pick comes from the same function as preflight, for a recording of unknown version:
        the live SteamVR driver's build is the guess when it is an openhouse driver. A check still running on
        a worker is superseded.
        """
        self._tool_check += 1
        self.tool_pending = False
        try:
            result = (True, self._tool_display(self.lhtool, self.lhtool_remembered, self.anonymize))
        except (Exception, SystemExit) as error:
            result = (False, error)
        self._apply_tool(result)

    def _apply_tool(self, result, announce=True):
        ok, value = result
        if ok:
            self.tool_path, self.tool_info, self.driver_info = value
            self.tool_warning = None
            if self.lhtool is None and self.tool_path is not None:
                self._has_tool()
        else:
            self.tool_path = self.tool_info = self.driver_info = None
            self.tool_warning = safety.failure('tool', value)
            if announce:
                self.show_error(self.tool_warning)

    @staticmethod
    def _tool_display(lhtool, remembered, anonymize):
        from walkthrough import replay

        private = not anonymize
        # The live SteamVR driver, shown beside the tool. It is also the guessed build for a recording
        # without a version, so the automatic pick here is the one preflight makes for such a recording.
        driver = replay.live_driver_build()
        if lhtool is not None:
            kind = 'remembered' if remembered else 'selected'
            try:
                # Refuse network paths before reading any metadata beside the tool.
                name = replay.lhtool_build(replay.local_path(lhtool)).name(anonymize=not private)
            except (OSError, ValueError, RuntimeError):
                name = replay.Build().name()
            info = f'Replay tool ({kind}): {name}' + (f' at {lhtool}' if private else '')
            return lhtool, info, replay.app_driver_note(replay.driver_note(lhtool, driver, anonymize=not private, origin=kind))
        try:
            count = len(replay._lhtool_candidates())
            tool = replay.find_lhtool(anonymize=True, driver=driver)
        except FileNotFoundError:
            info = 'Replay tool: ' + replay.APP_MISSING_LHTOOL.replace(f', or pick lhtool.exe in {replay.TOOL_PICKER}', f', or use Choose replay tool... ({replay.TOOL_PICKER[:-len(" > Choose replay tool...")]}).')
            return None, info, replay.app_driver_note(replay.driver_note(None, driver, anonymize=not private))
        name = replay.lhtool_build(tool).name(anonymize=not private)
        found = 'found' if count == 1 else f'1 of {count} found'
        info = f'Replay tool ({found}): {name}' + (f' at {tool}' if private else '') + f'. {ZIP_PICK}'
        return tool, info, replay.app_driver_note(replay.driver_note(tool, driver, anonymize=not private))

    @safety.action('tool')
    def _keep_tool_current(self):
        """Refresh the Overview line once it is shown, when a recording opens and when a job ends.

        Reads release metadata only, a few small files, and never launches a tool.
        """
        if self.tool_info is not None or self.tool_warning:
            self.start_tool_check(announce=False)

    @safety.action('picker')
    def pick_reflections(self):
        self._pick_file('Choose reflections file', Path.home(), ['Reflections report', '*.json'],
                        self.choose_reflections)

    @safety.action('picker')
    def pick_scratch(self):
        from imgui_bundle import portable_file_dialogs

        self.dialog = portable_file_dialogs.select_folder('Choose a local folder for temporary files', str(self.scratch))
        self.dialog_action = self.choose_scratch

    @safety.action('picker')
    def pick_share_folder(self):
        from imgui_bundle import portable_file_dialogs

        self.dialog = portable_file_dialogs.select_folder('Choose a folder for the share bundle', str(Path.home()))
        self.dialog_action = self._start_share

    @safety.action('folder')
    def open_folder(self, folder):
        if not folder.is_dir():
            raise FileNotFoundError(f'Folder unavailable: {folder}')
        os.startfile(folder)

    @safety.action('folder')
    def open_bug_reports(self):
        """The bug reports folder, or the recordings folder. Neither exists before openhouse has saved something."""
        folder = next((folder for folder in (self.bug_reports, self.recordings) if folder.is_dir()), None)
        if folder is None:
            self.show_error(NO_BUG_REPORTS)
        else:
            self.open_folder(folder)

    def create_shortcut(self):
        """Add Walkthrough to the user's Start menu Programs folder. Never replaces an existing file."""
        from . import shell

        self.shortcut_confirm = False
        try:
            shell.create_shortcut(shell.programs_folder())
        except shell.Refused as refusal:
            self.shortcut_note = str(refusal)
        except (Exception, SystemExit) as error:
            self.shortcut_note = safety.failure('shortcut', error)
        else:
            self.shortcut_note = ('Added Walkthrough to the Start menu. Pin it from there to keep its icon. '
                                  'It starts this copy of Walkthrough, so keep the folder it is in.')

    @safety.action('folder')
    def open_start_menu(self):
        """Show where an older Walkthrough shortcut is, so the player can delete it. Walkthrough never does."""
        from . import shell

        folder = shell.programs_folder()
        if folder is None:
            raise FileNotFoundError(shell.NO_FOLDER)
        self.open_folder(folder)

    @safety.action('folder')
    def open_details(self):
        self.open_folder(safety.folder())

    @safety.action('report')
    def open_report(self, name):
        from .share import open_page

        page, _, anchor = name.partition('#')
        open_page(self.result.out / page, self.scratch, anchor)

    @safety.action('picker')
    def _poll_dialog(self):
        if self.dialog is None:
            return
        # Detach before calling native code. Only a healthy, pending dialog is retained.
        dialog, action = self.dialog, self.dialog_action
        self.dialog = self.dialog_action = None
        if not dialog.ready(0):
            self.dialog, self.dialog_action = dialog, action
            return
        path = dialog.result()
        if path:
            paths = path if isinstance(path, list) else [path]
            action([Path(item) for item in paths] if getattr(action, 'multiple', False) else Path(paths[0]))

    @safety.action('background')
    def poll(self):
        safety.guard(self, 'overlay', self.overlay.poll)
        waited = self.dialog is not None
        self._poll_dialog()
        if (waited and self.dialog is None and self.queued is not None and not self.busy and not self.room_check
                and (self._radio is None or self._radio.loading is None)):
            self._start_queued()  # a drop that waited for radio history and then for this file dialog
        while True:
            try:
                event, value = self.events.get_nowait()
            except Empty:
                return
            if event == 'background':
                self.show_error(value)
                continue
            if event == 'tool_ready':
                check, result, announce = value
                if check == self._tool_check:  # a newer check supersedes this result
                    self.tool_pending = False
                    safety.guard(self, 'tool', lambda: self._apply_tool(result, announce))
                continue
            if event == 'cleanup':
                # Shown in place of the finished job's status (never its error), or at once when idle.
                self.note = f'{self.note} {value}' if self.note else value
                if self.worker is None:
                    self.status, self.error, self.note = self.note, True, None
                continue
            if event == 'preview':
                if not self.cancel.is_set():
                    self.preview = value
                    self.preview_changed = value is None  # The file didn't match. Drop the headline while we recalculate.
                continue
            if event == 'first_look':
                reader, found, source = value
                if reader is self.looking:  # not when another recording or the report is there by now
                    self.first_look, self.looked_at, self.looking = found, source, None
                continue
            if event == 'radio_background' or event.startswith('radio_watch'):
                from . import radio

                safety.guard(self, 'radio', radio.handle, self, event, value)
                if event == 'radio_background' and self.queued is not None and not self.busy and not self.room_check:
                    if self.dialog is None:
                        self._start_queued()
                    else:
                        # No job starts beside an open file dialog. The drop waits for it too.
                        self.status, self.error = 'Close the open file dialog to import the dropped files.', False
                continue
            if event == 'progress':
                self.preview = None  # A saved headline belongs only to the check that sent it.
                if not self.cancel.is_set():
                    from walkthrough.cli import progress_label
                    stage, self.fraction = value
                    stage = progress_label(stage)
                    if 0 < self.fraction < .08 and not stage.startswith('Generating'):
                        if stage.startswith('Your SteamVR driver is'):
                            from walkthrough import replay

                            stage = replay.app_driver_note(stage)
                        self.checks.append(stage)
                        stage = 'Checking the recording and replay tool'
                    self.status = stage
                continue
            worker, self.worker = self.worker, None
            self.preview, self.preview_changed = None, False
            if self.worker_area == 'radio' and event in ('cancelled', 'error'):
                self.radio.restore_options()
            if event == 'cancelled':
                self.fraction = 0.
            worker.join(timeout=0)  # terminal event published, never wait in a frame
            self._keep_tool_current()
            if event == 'loaded':
                self.load(*value)
                if self.result and (self.result.room_note or self.result.recording_note):
                    # The room note has its own banner, which hides a status line that repeats it.
                    self.status, self.error = self.result.recording_note or self.result.room_note, False
            elif event == 'storage':
                self.storage = value
                self.error = None in value.values()
                self.status = 'Some folders could not be read. Check access and retry.' if self.error else 'Storage checked'
                self.fraction = 1.
            elif event in ('trimmed', 'cleared'):
                if event == 'cleared':
                    self.storage = None
                self.status, self.fraction, self.error = value, 1., False
            elif event == 'stations':
                self.station_check = value
                self.status, self.fraction, self.error = value.summary, 1., False
                self.navigate('Base stations')
                self.expanded.add('Base stations')
            elif event == 'versions':
                self.version_check = value
                self.status, self.fraction, self.error = value.summary, 1., False
                self.navigate('Another version')
            elif event.startswith('sessions_'):
                from . import sessions

                sessions.handle(self, event, value)
            elif event.startswith('radio'):
                from . import radio

                radio.handle(self, event, value)
            elif event == 'shared':
                self.shared_path, self.error = value.out, False
                self.status = value.note or f'Share bundle ready ({value.png_count} PNGs)'
            else:
                self.status, self.error = value, event in ('error', 'room_changed')
            failure = self.status if self.error else None
            self.draw_notice = None if self.note or self.error else next(iter(self.pending_draw), None)
            notice = self.note or self.pending_draw.get(self.draw_notice)
            if (notice and event == 'loaded' and self.result and self.result.recording_note
                    and self._radio is not None and notice == self._radio.error):
                notice = None  # The cut-off note stays. The Radio history page shows its own failure.
            self.pending_draw.clear()
            if notice and not self.error:
                self.status, self.error = notice, True
            if self.error:
                self.fraction = 0.
            self.note = None
            if self.queued is not None and not self.busy:
                if event == 'room_changed':
                    self.room_check = value
                elif not self.room_check:
                    self._start_queued()
                    if failure:
                        # Even a very short queued job can finish in this same poll.
                        self.previous_failure = f'The previous job failed. {failure}'

    def render(self, title_font):
        from imgui_bundle import imgui

        viewport = imgui.get_main_viewport()
        imgui.set_next_window_pos(viewport.work_pos)
        imgui.set_next_window_size(viewport.work_size)
        # Keep the stop and recovery controls visible in short, high-DPI windows.
        compact = viewport.work_size.y < 20 * imgui.get_font_size()
        if compact:
            style = imgui.get_style()
            imgui.push_style_var(imgui.StyleVar_.frame_padding, (style.frame_padding.x, 4))
            imgui.push_style_var(imgui.StyleVar_.item_spacing, (style.item_spacing.x, 6))
        imgui.begin('##walkthrough', flags=(imgui.WindowFlags_.no_decoration | imgui.WindowFlags_.no_move |
                                            imgui.WindowFlags_.no_saved_settings | imgui.WindowFlags_.no_scrollbar))
        self._drawing = True
        try:
            self._layout(title_font)
        except (Exception, SystemExit) as error:
            self._draw_error('window layout', 'window layout', error)
            imgui.internal.error_check_end_frame_recover(lambda message: None)
        else:
            self._recovered('window layout', 'window layout')
            imgui.end()
        finally:
            self._drawing = False
            if compact:
                imgui.pop_style_var(2)
        start, self._after_frame = self._after_frame, None
        if start is not None:
            start()

    def _layout(self, title_font):
        from imgui_bundle import imgui
        from . import theme, tips

        style = imgui.get_style()
        # Reserve space for each wrapped warning outside the page and transient job messages.
        warnings = []
        if self.tab == 'Home' and self.data and self.data.cards['Tracking'].warning:
            warnings.append(self.data.cards['Tracking'].warning)
        if self.result and self.result.room_note and self.tab in (
            'Home', 'Overview', 'Timeline', 'Base stations', 'Base station details', '3D room', 'Reflections',
            'Body', 'Body map', 'Tracker map', 'Wireless loss', 'Laser timing', 'Driver events', 'Export/Share',
            'Tracker health', 'Another version'
        ):
            from walkthrough.replay import CLIP_ROOM_NOTE

            if self.result.room_note == CLIP_ROOM_NOTE:
                warnings.append(CLIP_ROOM_NOTE)
            else:
                warnings.append('These positions may be wrong. This replay uses your current room map. '
                                'If you moved a base station or ran room setup again, use the original map '
                                'before judging coverage.')
        status = not warnings or self.busy or self.error or self.status not in (
            'Ready', 'Reports ready', self.result.room_note)
        # On Live, the generic green footer could be mistaken for a stream check.
        if self.tab == 'Live overlay' and self.status == 'Ready' and not self.busy and not self.error:
            status = False
        if (self.tab == 'Overview' and self.data and self.status == self.result.recording_note and not self.busy
                and not self.error and self.tab not in self.draw_failures):
            # Imported only here: a page module that cannot load stops its own page, not the whole window.
            from .sessions import pending_placements

            status = pending_placements(self)  # The page shows this note itself, except when it asks for a rebuild.
        mark_size = imgui.get_font_size() * 2
        imgui.push_font(title_font)
        title_width = imgui.calc_text_size('Walkthrough').x
        imgui.pop_font()
        sidebar_width = max(imgui.get_font_size() * 11.8,
                            mark_size + title_width + style.item_spacing.x + 2 * style.window_padding.x + 4)
        page_width = (imgui.get_content_region_avail().x - sidebar_width - style.item_spacing.x
                      - 2 * style.window_padding.x - style.scrollbar_size)
        beside = False
        if page_width < 16 * imgui.get_font_size() and self.draw_failures.get('sidebar', 0) < 2:
            # Leave the full width for controls in small windows at high DPI.
            self._banner()
            about = self._region('sidebar', self._sidebar, title_font, mark_size, None)
        else:
            if self.draw_failures.get('sidebar', 0) >= 2:
                imgui.set_next_window_scroll((0, 0))
            # The whole window height, so the warnings and status of one page cannot move the sidebar.
            full = imgui.get_content_region_avail().y
            imgui.begin_child('sidebar', (sidebar_width, full), imgui.ChildFlags_.border, imgui.WindowFlags_.no_scrollbar)
            about = self._region('sidebar', self._sidebar, title_font, mark_size, full)
            imgui.end_child()
            imgui.same_line()
            # Its own window, so a failed page or status line is unwound without touching the sidebar.
            # Flattened, so the arrow keys and Tab still cross from the sidebar to the page.
            imgui.begin_child('beside-sidebar', (0, 0), imgui.ChildFlags_.nav_flattened,
                              imgui.WindowFlags_.no_background | imgui.WindowFlags_.no_scrollbar
                              | imgui.WindowFlags_.no_scroll_with_mouse)
            beside = True
            self._banner()
        reserved = imgui.get_frame_height_with_spacing() + style.item_spacing.y if status else 0
        if status and not self.busy and not self._home_footer():
            width = imgui.get_content_region_avail().x
            reserved += imgui.calc_text_size(self._status_line(), wrap_width=width).y - imgui.get_font_size()
        # The smallest window has room for a page or for whole warnings. It gets their first sentence and the rest as a hint.
        short = imgui.get_content_region_avail().y < 300 * theme.scale()
        warnings = [(message.partition('. ')[0].removesuffix('.') + '.' if short else message, message) for message in warnings]
        # Measured here, where the width is the one the warnings are drawn in.
        for message, _ in warnings:
            lines = imgui.calc_text_size(message, wrap_width=imgui.get_content_region_avail().x)
            reserved += lines.y + 2 * style.item_spacing.y + 1
        height = imgui.get_content_region_avail().y - reserved
        if self.reset_scroll:
            imgui.set_next_window_scroll((0, 0))
            self.reset_scroll = False
        flags = imgui.ChildFlags_.always_use_window_padding
        if self.draw_failures.get(self.tab, 0) >= 2:
            flags |= imgui.ChildFlags_.border
            if self._paused_scrolled != self.tab:
                # Start the paused page at the top once, then let the wheel reach Retry and Details.
                imgui.set_next_window_scroll((0, 0))
                self._paused_scrolled = self.tab
        elif self._paused_scrolled == self.tab:
            self._paused_scrolled = None
        imgui.begin_child('page-' + self.tab, (0, height), flags, imgui.WindowFlags_.no_background)
        self._region('tab', self._page, title_font)
        imgui.end_child()
        for message, whole in warnings:
            imgui.separator()
            tips.colored(theme.WARN, message)
            if message != whole and imgui.is_item_hovered():
                tips.tooltip(whole)
        if status:
            self._region('status', self._status)
        if beside:
            imgui.end_child()
        self._region('about', self._modal, about, title_font)

    def _banner(self):
        from imgui_bundle import imgui

        if self.room_check or self.previous_failure:
            imgui.push_text_wrap_pos(0.)
            imgui.text_unformatted(self.room_check or self.previous_failure)
            imgui.pop_text_wrap_pos()
        if self.room_check and not self.busy and self.dialog is None:
            if imgui.button('Start next recording'):
                self._start_queued()

    def _modal(self, requested, title_font):
        from imgui_bundle import imgui

        if requested:
            imgui.open_popup('About Walkthrough')
        elif not imgui.is_popup_open('About Walkthrough'):
            return False
        visible, _ = imgui.begin_popup_modal('About Walkthrough', flags=imgui.WindowFlags_.always_auto_resize)
        if visible:
            self._about(title_font)
            if imgui.button('Close'):
                imgui.close_current_popup()
            imgui.end_popup()
        return visible

    def _draw_error(self, area, key, error):
        # A retry is still part of this streak until a draw succeeds.
        if key not in self.draw_failures:
            safety.record(key, error)
        self.draw_failures[key] = self.draw_failures.get(key, 0) + 1
        message = safety.MESSAGES[area]
        self.draw_notice = key
        self.status, self.error = message, True
        if self.busy:
            self.pending_draw[key] = message
        else:
            self.fraction = 0.

    def _recovered(self, area, key):
        if key not in self.draw_failures:
            return
        del self.draw_failures[key]
        self.pending_draw.pop(key, None)
        if self.draw_notice == key and self.status == safety.MESSAGES[area]:
            self.draw_notice = None
            self.status, self.error = 'Ready', False

    def _region(self, area, draw, *args):
        from imgui_bundle import imgui

        key = self.tab if area == 'tab' else area
        context = imgui.get_current_context()
        depth = len(context.current_window_stack)
        try:
            if area != 'about' and self.draw_failures.get(key, 0) >= 2:
                self._paused(area, key)
                return
            result = draw(*args)
        except (Exception, SystemExit) as error:
            self._draw_error(area, key, error)
            safety.recover(depth)
            # Opening may have succeeded without entering the modal window.
            if area == 'about' and imgui.is_popup_open('About Walkthrough'):
                imgui.internal.close_popup_to_level(len(context.begin_popup_stack), False)
        else:
            if area != 'about' or result:
                self._recovered(area, key)
            return result

    def _paused(self, area, key):
        """Use the page's own border and plain draw commands, independent of the panel and status renderers."""
        from imgui_bundle import imgui

        def line(text):
            pos = imgui.get_cursor_screen_pos()
            size = imgui.calc_text_size(text)
            imgui.get_window_draw_list().add_text(pos, imgui.get_color_u32(imgui.Col_.text), text)
            imgui.dummy(size)

        def button(label, tip=None):
            try:
                pressed = imgui.button(label)
            except (Exception, SystemExit):
                # The regular button binding can itself be what failed.
                pressed = imgui.small_button(label)
            if tip and imgui.is_item_hovered():
                imgui.set_tooltip(tip)
            return pressed

        inline = area == 'status'
        compact = not inline and imgui.get_content_region_avail().y < imgui.get_font_size() * 10
        if compact:
            imgui.push_style_var(imgui.StyleVar_.frame_padding, (6, 3))
            imgui.push_style_var(imgui.StyleVar_.item_spacing, (6, 4))
        narrow = imgui.get_content_region_avail().x < 32 * imgui.get_font_size()
        if inline:
            line('Status paused.')
            imgui.same_line()
        elif area == 'tab':
            line('Tab paused.\nDetails saved.' if narrow else
                 'This tab hit a problem and was paused. Details were saved.')
            if key == 'Live overlay':
                overlay = self.overlay
                state = overlay.status.get('state')
                if state == 'Waiting for openhouse':
                    state = 'Waiting'
                line(state if state in ('LIVE', 'Demo', 'Paused', 'Starting', 'Stopping...', 'Stopped',
                                        'Waiting', 'Stop failed') else 'Unknown')
                if overlay.child and overlay.stopper is None and button('Stop overlay'):
                    overlay.request_stop()
            elif key == 'Radio over time':
                state = self._radio
                running = state is not None and state.watch is not None
                stopping = running and state.watch_stop.is_set()
                line('Stopping...' if stopping else 'Watching' if running else 'Watch stopped')
                if running and not stopping and button('Stop watch'):
                    state.watch_stop.set()
        else:
            line('Sidebar paused.')
        if button('Retry', 'Try again'):
            self.draw_failures[key] = 0
            # Poll can consume a job completion before this region draws again.
            self.pending_draw.pop(key, None)
        if inline or not narrow:
            imgui.same_line()
        if button('Details', 'Open details folder'):
            self.open_details()
        if compact:
            imgui.pop_style_var(2)
        if inline and self.busy and not self._clear_started and not self.cancel.is_set():
            imgui.same_line()
            if button('Cancel'):
                self._cancel_job()

    def _sidebar(self, title_font, mark_size, height):
        from imgui_bundle import imgui
        from . import panels, theme

        style = imgui.get_style()
        home = panels.home
        label = home.current(self.tab)
        if height is None:
            tabs = [*home.PRIMARY, *home.ADVANCED, home.HELP]
            labels = [home.LABELS.get(tab, tab) for tab in tabs]
            space = imgui.calc_text_size('About').x + 2 * style.frame_padding.x + style.item_spacing.x
            imgui.set_next_item_width(max(1, imgui.get_content_region_avail().x - space))
            changed, page = imgui.combo('##Page', tabs.index(label), labels)
            if changed:
                self.navigate(tabs[page])
            imgui.same_line()
            return imgui.button('About')
        arrived, self._sidebar_tab = self._sidebar_tab != self.tab, self.tab
        if arrived and self.tab in home.ADVANCED:
            self.advanced = True
        theme.mark(mark_size)
        theme.heading('Walkthrough', title_font)
        imgui.spacing()
        imgui.separator()
        imgui.spacing()
        # Every row has one size on every page. Only the window's height decides whether the list scrolls, and the
        # scrollbar has its own place in the right padding so it never takes width from the rows.
        k = theme.scale()
        font = imgui.get_font_size()
        row, gap = round(27 * k), round(2 * k)
        # Lower rows where the window is too short for the open list, so it does not have to scroll.
        row = home.row_height(imgui.get_content_region_avail().y, row, gap, imgui.get_text_line_height())
        width = imgui.get_content_region_avail().x
        gutter = style.window_padding.x - 2
        muted = imgui.IM_COL32(163, 181, 209, 255)
        imgui.push_style_var(imgui.StyleVar_.item_spacing, (style.item_spacing.x, gap))
        imgui.push_style_var(imgui.StyleVar_.scrollbar_size, gutter)
        footer = 2 * (row + gap) + gap + 1
        imgui.begin_child('sidebar-rows', (width + gutter, imgui.get_content_region_avail().y - footer - gap),
                          imgui.ChildFlags_.nav_flattened)

        def show(tab):
            selected = label == tab
            if home.navigate(tab, selected, width, row):
                self.navigate(tab)
            if selected and arrived:
                top, bottom = imgui.get_window_pos().y, imgui.get_window_pos().y + imgui.get_window_height()
                if imgui.get_item_rect_min().y < top or imgui.get_item_rect_max().y > bottom:
                    imgui.set_scroll_here_y(.5)
                    self.wake()

        for tab in home.PRIMARY:
            if tab in home.GROUPS:
                imgui.dummy((1, gap))
                imgui.text_colored((.64, .71, .82, 1), home.GROUPS[tab])
            show(tab)
        start = imgui.get_cursor_screen_pos()
        opened = self.advanced
        pressed = theme.quiet_button(('v' if opened else '>') + '  ADVANCED', not opened and label in home.ADVANCED,
                                     width, row, muted, 0, 'ADVANCED')
        theme.chevron(start.x + width - font * .7, start.y + row / 2, font * .5, opened, muted)
        if pressed:
            self.advanced = not self.advanced
            if self.advanced:
                imgui.set_scroll_here_y(0)  # Bring the new rows into view where the list has to scroll.
            self.wake()
        if self.advanced:
            for tab in home.ADVANCED:
                show(tab)
        imgui.end_child()
        imgui.separator()
        show(home.HELP)
        start = imgui.get_cursor_screen_pos()
        about = theme.quiet_button('About', False, width, row, imgui.IM_COL32(190, 195, 205, 255), font * 2.1)
        home.icon('About', imgui.get_window_draw_list(), start.x + font, start.y + row / 2, font * .84,
                  imgui.IM_COL32(190, 195, 205, 255))
        imgui.pop_style_var(2)
        return about

    def _page(self, title_font):
        from imgui_bundle import imgui
        from . import panels, theme

        if self.tab not in ('Home', 'Overview'):
            theme.heading(panels.home.title(self.tab), title_font)
            if (self.tab not in ('Live overlay', 'Radio over time', panels.home.HELP)
                    and self.result is not None and self.result.synthetic):
                theme.beside_heading('Demo recording', title_font)
            imgui.spacing()
        if self.tab == 'Replay settings':
            from . import privacy

            privacy.draw(self)
            if self.restart_anonymous is not None:
                return
        panels.draw(self)
        if self.anonymize and self.tab in ('Home', 'Sessions'):
            from walkthrough.findings import ANONYMOUS_COMPARISON

            imgui.text_wrapped(ANONYMOUS_COMPARISON.replace(
                'restart Walkthrough without --anonymize', 'turn off Hide device IDs and locations in Replay settings'))

    def _home_footer(self):
        """With nothing else to say, the line below Home is about the recording."""
        return self.tab == 'Home' and not self.error and self.status in (
            'Ready', 'Reports ready', 'Radio history ready', 'No channel readings found')

    def _status_line(self):
        """The first line of the status, or its first sentence where the line is too long for the window."""
        from imgui_bundle import imgui

        line = self.status.split('\n')[0]
        if imgui.calc_text_size(line).x > imgui.get_content_region_avail().x and '. ' in line:
            line = line.partition('. ')[0] + '.'
        return line

    def _status(self):
        from imgui_bundle import imgui
        from . import theme

        imgui.separator()
        if self.busy:
            width = max(1, imgui.get_content_region_avail().x - imgui.get_font_size() * 10)
            queued = ' - the dropped file opens next' if self.queued is not None and not self.room_check else ''
            imgui.progress_bar(self.fraction, (width, 0), self.status + queued)
            if self._clear_started:
                return
            imgui.same_line()
            imgui.begin_disabled(self.cancel.is_set())
            if imgui.button('Cancel'):
                self._cancel_job()
            imgui.end_disabled()
        elif self._home_footer():
            from .home import footer
            footer(self)
        else:
            check, tried = self.station_check, self.version_check
            warning = (self.result is not None and self.status in (self.result.room_note, self.result.recording_note)
                       or check is not None and check.warns and self.status == check.summary
                       or tried is not None and tried.warns and self.status == tried.summary
                       or self.status == safety.NOT_YET)
            color = theme.WARN if warning else theme.GOOD
            imgui.push_text_wrap_pos(0.)
            imgui.text_colored(theme.BAD if self.error else color, self._status_line())
            imgui.pop_text_wrap_pos()
            if self.error or warning or self.status.startswith(('PNG', 'Clip ')):
                if imgui.is_item_hovered():
                    imgui.set_tooltip(self.status)

    def _about(self, title_font):
        from imgui_bundle import imgui
        from . import shell, theme

        theme.heading('Walkthrough', title_font)
        imgui.text_unformatted('A walkthrough of your openhouse sessions.')
        imgui.text_unformatted('Made for openhouse. Not an official openhouse project.')
        imgui.text_unformatted(f'Version {safety.version_text()}')
        if imgui.button('Open details folder'):
            self.open_details()
        if shell.available():
            imgui.spacing()
            if self.shortcut_confirm:
                imgui.text_unformatted('Add Walkthrough to Start menu > Programs?')
                if imgui.button('Create shortcut'):
                    self.create_shortcut()
                imgui.same_line()
                if imgui.button('Cancel##shortcut'):
                    self.shortcut_confirm = False
            elif imgui.button('Create Start menu shortcut'):
                self.shortcut_confirm, self.shortcut_note = True, None
            if imgui.is_item_hovered() and not self.shortcut_confirm:
                imgui.set_tooltip('Adds a Walkthrough shortcut with this icon, so pinned copies keep it.')
            if self.shortcut_note:
                imgui.push_text_wrap_pos(imgui.get_font_size() * 24)
                imgui.text_unformatted(self.shortcut_note)
                imgui.pop_text_wrap_pos()
                if self.shortcut_note == shell.EXISTS and imgui.button('Open Start menu folder'):
                    self.open_start_menu()


def _save_frame(path, width, height):
    from OpenGL import GL
    from PIL import Image

    GL.glPixelStorei(GL.GL_PACK_ALIGNMENT, 1)
    pixels = GL.glReadPixels(0, 0, width, height, GL.GL_RGB, GL.GL_UNSIGNED_BYTE)
    image = Image.frombytes('RGB', (width, height), pixels).transpose(Image.Transpose.FLIP_TOP_BOTTOM)
    with path.open('xb') as stream:
        image.save(stream, format='PNG')


def _window_icon(glfw, window):
    """Hand every .ico frame to the window so the title bar and taskbar each get a drawn size."""
    from . import shell

    images = shell.icon_images()
    glfw.set_window_icon(window, len(images), images)


def _window_box(glfw, size):
    """The first window at this display's scaling, centred when it had to grow, and never larger than the screen."""
    monitor = glfw.get_primary_monitor()
    scale = max(1., min(2., glfw.get_monitor_content_scale(monitor)[0])) if monitor else 1.
    if scale == 1:
        return size, None
    x, y, width, height = glfw.get_monitor_workarea(monitor)
    # The work area includes the title bar and borders of the window.
    room = width - round(16 * scale), height - round(40 * scale)
    fitted = tuple(max(least, min(round(want * scale), space)) for want, space, least in zip(size, room, (820, 500)))
    return fitted, (x + max(0, width - fitted[0]) // 2, y + max(round(32 * scale), (height - fitted[1]) // 2))


def _run_window(app, screenshots=None, *, smoke=False, capture_scale=1, capture_size=(1200, 735)):
    from imgui_bundle import imgui, implot
    from imgui_bundle.python_backends.glfw_backend import GlfwRenderer
    import glfw
    from OpenGL import GL

    from . import panels, shell, theme, textures

    shell.set_app_id()  # before any window, so the taskbar groups Walkthrough under its own icon
    if not glfw.init():
        raise RuntimeError('Could not initialize the desktop graphics backend.')
    window = context = plot_context = renderer = None
    try:
        glfw.window_hint(glfw.VISIBLE, not smoke)
        glfw.window_hint(glfw.CONTEXT_VERSION_MAJOR, 3)
        glfw.window_hint(glfw.CONTEXT_VERSION_MINOR, 3)
        glfw.window_hint(glfw.OPENGL_PROFILE, glfw.OPENGL_CORE_PROFILE)
        width, height = (round(dimension * capture_scale) for dimension in capture_size)
        position = None
        if not smoke:
            (width, height), position = _window_box(glfw, (width, height))
            glfw.window_hint(glfw.VISIBLE, position is None)  # Place it before it shows.
        window = glfw.create_window(width, height, 'Walkthrough', None, None)
        if window is None or not window:
            raise RuntimeError('Walkthrough needs a desktop graphics driver with OpenGL 3.3.')
        glfw.set_window_size_limits(window, 820, 500, glfw.DONT_CARE, glfw.DONT_CARE)
        _window_icon(glfw, window)
        if position:
            glfw.set_window_pos(window, *position)
            glfw.show_window(window)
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
        app.textures = textures.Textures(GL)

        def drop(_window, paths):
            safety.guard(app, 'drop', app.drop, paths)
            app.wake()  # draw the new status at once; the redraw hook does not chain drops

        glfw.set_drop_callback(window, drop)
        start_history = not smoke

        def draw_frame(save_to):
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
            app.textures.collect()
            if smoke and draw.total_vtx_count == 0:
                raise RuntimeError(f'{app.tab} did not produce draw data.')
            if save_to is not None:
                _save_frame(save_to, width, height)

        def frame(save_to=None):
            nonlocal start_history
            app._frame_done.clear()
            try:
                draw_frame(save_to)
            finally:
                app._frame_done.set()
            if not smoke and app.restart_anonymous is not None:
                glfw.set_window_should_close(window, True)
                return
            glfw.swap_buffers(window)
            if start_history:
                start_history = False
                app.start_radio_update(background=True)

        if smoke:
            if screenshots is not None:
                from .sessions import Sessions

                screenshots.mkdir(parents=True, exist_ok=True)
                # The empty demo library should not show a local temporary path in screenshots.
                app.capturing = True
                app.sessions = Sessions(Path('Demo') / 'catalog')
                result, data, status = app.result, app.data, app.status
                app.result, app.data, app.status, app.tab = None, None, 'Ready', 'Home'
                frame()
                frame(screenshots / '00-home-empty.png')
                app.result, app.data, app.status = result, data, status
            for number, tab in enumerate(panels.TABS, 1):
                app.advanced = tab in panels.home.ADVANCED
                app.navigate(tab)
                glfw.poll_events()
                app.poll()
                for _ in range(2):
                    frame()
                label = panels.home.LABELS.get(tab, tab)
                name = label.lower().replace('/', '-').replace(' & ', '-').replace(' ', '-')
                frame(screenshots / f'{number:02d}-{name}.png' if screenshots is not None else None)
                print(f'{tab}: rendered 3 frames')
        else:
            redraw.run(glfw, window, app, frame, lambda: imgui.is_any_item_active() or io.want_text_input)
            app.cancel.set()  # Signal before graphics teardown, even for a slow window close.
    finally:
        if smoke and sys.exc_info()[0] is None:
            app.shutdown()
        if app.textures is not None:
            app.textures.collect(closing=True)
            app.textures = None
        if renderer is not None:
            renderer.shutdown()
        if plot_context is not None:
            implot.destroy_context(plot_context)
        if context is not None:
            imgui.destroy_context(context)
        if window:
            glfw.destroy_window(window)
        glfw.terminate()
