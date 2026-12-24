"""Exercise the desktop controller and real ImGui frames with synthetic inputs only."""

from contextlib import contextmanager
import ctypes
import os
from pathlib import Path
import subprocess
import sys
import threading
from types import SimpleNamespace
from unittest.mock import MagicMock
from threading import Event
from time import monotonic, sleep
from zipfile import ZipFile

import pytest

pytest.importorskip('imgui_bundle')
from imgui_bundle import imgui, implot

from fixtures.make_synthetic import replay_inputs
from test_lhtool_pick import settle_tool
from walkthrough import demo, replay
from walkthrough.app import finding, main as desktop, panels, radio, safety, theme
from walkthrough.app.main import App


@pytest.fixture
def app(tmp_path, monkeypatch):
    for key in ('LOCALAPPDATA', 'APPDATA', 'LH_STEAM_CONFIG_DIR'):
        (tmp_path / key).mkdir()
        monkeypatch.setenv(key, str(tmp_path / key))
    monkeypatch.setattr(replay, '_vrserver_running', lambda: False)
    controller = App(tmp_path / 'reports', tmp_path)
    try:
        yield controller
    finally:
        controller.overlay.stop()
        if controller.worker:
            controller.cancel.set()
            controller.worker.join(10)


def wait(app, ready=None):
    deadline = monotonic() + 60  # it ends as soon as the condition holds; a busy PC has needed more than 20 s
    while True:
        app.poll()
        if (ready and ready()) or (ready is None and not app.busy):
            return
        assert monotonic() < deadline, app.status
        sleep(.01)


_button = imgui.button  # tests replace imgui.button
# A fresh interpreter that imports the whole app. On a busy PC that alone has taken more than 15 s.
CHILD_TIMEOUT = 60


@contextmanager
def frames(app, size=(1200, 735), scale=1, *, details=True):
    """Open More detail unless a test is about the cards themselves."""
    context = imgui.create_context()
    plots = implot.create_context()
    try:
        io = imgui.get_io()
        io.set_ini_filename('')
        io.display_size = size
        theme.apply(scale)
        title = theme.load_fonts(scale)
        io.fonts.get_tex_data_as_rgba32()

        def render():
            app.poll()
            if details:
                app.expanded.update(finding.PAGES)
            imgui.new_frame()
            app.render(title)
            imgui.render()
            assert imgui.get_draw_data().total_vtx_count > 0

        yield render
        # imgui_bundle's duplicate ID check outlives a context and compares only frame numbers. Move it past frame 1,
        # or the next context's first frame can look like a second copy of this one.
        imgui.new_frame()
        imgui.begin('end of test context')
        _button('end of test context')
        imgui.end()
        imgui.end_frame()
    finally:
        implot.destroy_context(plots)
        imgui.destroy_context(context)


def press(render, *labels):
    button = imgui.button
    clicked = []

    def click(label, *args):
        result = button(label, *args)
        if label in labels:
            clicked.append(label)
            return True
        return result

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(imgui, 'button', click)
        render()
    assert len(clicked) == 1, labels


@pytest.mark.parametrize('size', [(1200, 735), (820, 500)])
@pytest.mark.parametrize('scale', [1, 2])
def test_every_tab_in_every_state(app, tmp_path, monkeypatch, size, scale, demo_run_copy):
    # The tabs are the subject here. test_demo covers making the demo report.
    release = Event()
    run = demo_run_copy

    def pending(*args, **kwargs):
        assert release.wait(15)
        return run(*args, **kwargs)

    monkeypatch.setattr(demo, 'run', pending)
    with frames(app, size, scale) as render:
        def sweep():
            for tab in panels.TABS:
                app.tab = tab
                for _ in range(3):
                    render()
                    assert app.tab == tab
                    assert not app.draw_failures, (app.tab, app.draw_failures)

        sweep()
        app.tab = 'Overview'
        try:
            press(render, 'Try the demo')
            assert app.busy
            sweep()
        finally:
            release.set()
        wait(app)
        assert app.result and app.result.synthetic and app.data, app.status
        result = app.result
        sweep()
        app.drop([str(tmp_path / 'absent.zip')])
        wait(app)
        assert app.error
        sweep()
        release.clear()
        try:
            app.start_demo()
            press(render, 'Cancel')
        finally:
            release.set()
        wait(app)
        assert app.status == 'Cancelled'
        sweep()
        app.anonymize = True
        app.load(result)
        sweep()
        app.tab = 'Live overlay'
        for attempt in range(2):
            if attempt:
                press(render, 'Stop')
                wait(app, lambda: app.overlay.child is None)
                render()
            press(render, 'Start demo (no trackers needed)', 'Demo')
            wait(app, lambda: app.overlay.status['state'] == 'Demo')
        sweep()


@pytest.mark.parametrize('case', ['not a zip', 'empty', 'no recording', 'no tool', 'unreadable'])
@pytest.mark.parametrize('anonymous', [False, True])
def test_bad_inputs_leave_controls_usable(app, tmp_path, monkeypatch, case, anonymous):
    app.anonymize = anonymous
    path = tmp_path / 'private-name.zip'
    if case == 'not a zip':
        path.write_bytes(b'invalid')
    elif case == 'no tool':
        path, _ = replay_inputs(tmp_path / 'source')
        app.lhtool = tmp_path / 'missing' / 'lhtool.exe'
    elif case == 'unreadable':
        def denied(folder):
            raise PermissionError(str(path))

        monkeypatch.setattr('os.startfile', denied, raising=False)
        app.open_folder(tmp_path)
    else:
        with ZipFile(path, 'w') as archive:
            if case == 'no recording':
                archive.writestr('config/roommap.json', '{}')
    if case != 'unreadable':
        app.drop([str(path)])
        wait(app)
    assert app.error and app.status and 'private-name' not in app.status
    assert not app.busy and app.fraction == 0
    assert (safety.folder() / 'details.log').is_file()
    expected = {'no tool': 'lhtool.exe', 'not a zip': 'read the bug-report zip', 'unreadable': 'folder'}
    assert expected.get(case, 'no recording') in app.status
    with frames(app) as render:
        render()
        app.tab = 'Live overlay'
        render()


SECRET = 'PrivateName-LHR-ABCDEF01'


def broken(*args, **kwargs):
    raise RuntimeError(SECRET)


def details():
    return (safety.folder() / 'details.log').read_text(encoding='utf-8')


def test_tab_recovers_nested_stacks_pauses_and_retries(app, monkeypatch):
    calls, opened = [], []
    original = panels.TABS[app.tab]

    def fail(controller):
        calls.append(controller.tab)
        imgui.push_style_color(imgui.Col_.text, theme.BAD)
        imgui.push_style_var(imgui.StyleVar_.alpha, .5)
        imgui.push_font(imgui.get_font())
        imgui.push_id(3)
        imgui.begin_disabled()
        imgui.begin_group()
        imgui.push_text_wrap_pos(40)
        imgui.push_item_width(60)
        imgui.begin_child('inner')
        assert imgui.begin_table('table', 2)
        imgui.table_next_column()
        broken()

    monkeypatch.setitem(panels.TABS, app.tab, fail)
    monkeypatch.setattr('os.startfile', opened.append, raising=False)
    with frames(app, (820, 500), 2) as render:
        render()
        assert app.error and SECRET not in app.status
        ctx = imgui.get_current_context()
        assert not ctx.disabled_stack_size and not ctx.current_table
        assert all(len(stack) == 0 for stack in (ctx.color_stack, ctx.style_var_stack, ctx.font_stack,
                                                  ctx.group_stack, ctx.current_window_stack))
        render()
        render()
        press(render, 'Details')
        assert opened == [safety.folder()]
        assert calls == ['Home', 'Home']
        assert SECRET in details() and 'Home' in details()
        app.tab = 'Live overlay'
        render()
        assert app.draw_failures == {'Home': 2}
        app.tab = 'Home'
        monkeypatch.setitem(panels.TABS, app.tab, original)
        press(render, 'Retry')
        render()
        assert not app.draw_failures and not app.error


def test_pages_that_cannot_load_leave_the_sidebar_and_the_details(app, monkeypatch):
    """The window itself needs none of the page modules, so a broken install still shows what went wrong."""
    from walkthrough import app as package

    monkeypatch.delattr(package, 'sessions', raising=False)
    monkeypatch.setitem(sys.modules, 'walkthrough.app.sessions', None)  # its import fails
    buttons, button = [], imgui.button
    monkeypatch.setattr(imgui, 'button', lambda label, *args: (buttons.append(label), button(label, *args))[1])
    with frames(app) as render:
        for _ in range(3):
            buttons.clear()
            render()
    assert app.draw_failures == {'Home': 2} and app.status == safety.MESSAGES['tab']
    assert {'About', 'Retry', 'Details'} <= set(buttons)


@pytest.mark.parametrize('area', ['sidebar', 'status', 'about'])
def test_shell_recovers_on_next_frame(app, area, monkeypatch):
    def fail(*args):
        imgui.begin_disabled()
        imgui.push_style_color(imgui.Col_.text, theme.BAD)
        broken()

    with frames(app) as render:
        with monkeypatch.context() as patch:
            patch.setattr(app, '_' + area, fail)
            if area == 'about':
                press(render, 'About')
            else:
                render()
        assert app.draw_failures == {area: 1} and app.status == safety.MESSAGES[area]
        if area == 'about':
            assert not len(imgui.get_current_context().open_popup_stack)
            press(render, 'About')
            press(render, 'Close')
        else:
            render()
        assert not app.draw_failures


def test_interrupted_plot_is_closed(app, tmp_path, monkeypatch):
    from radio_fixture import TELEMETRY

    source = tmp_path / 'openhouse.txt'
    source.write_text(TELEMETRY)
    app.start_radio_update([source])
    wait(app)
    assert app.radio.view.clock
    app.tab = 'Radio over time'
    with frames(app) as render:
        with monkeypatch.context() as patch:
            patch.setattr(implot, 'plot_heatmap', broken)
            render()
        assert app.draw_failures == {app.tab: 1}
        render()
        assert not app.draw_failures


@pytest.mark.parametrize('failure', ['ready', 'result', 'callback'])
def test_failed_picker_detaches_and_worker_can_finish(app, failure):
    app.dialog = SimpleNamespace(ready=lambda _: True, result=lambda: ['example'])
    app.dialog_action = broken
    if failure != 'callback':
        setattr(app.dialog, failure, broken)
    app.poll()
    assert app.dialog is app.dialog_action is None
    assert app.status == safety.MESSAGES['picker']
    app._start(lambda progress, cancel: ('trimmed', 'Clip ready'))
    wait(app)
    assert not app.error


def test_thread_launch_failure_does_not_disable_controls(app, monkeypatch):
    monkeypatch.setattr(threading.Thread, 'start', broken)
    app.start_demo()
    assert app.error and not app.busy
    app.start_radio_update(background=True)
    assert app.radio.loading is None and app.error
    radio.toggle_watch(app)
    assert app.radio.watch is None and not app.radio.watch_note
    child = MagicMock()
    monkeypatch.setattr('walkthrough.app.live.subprocess.Popen', lambda *args, **kwargs: child)
    app.overlay.start(demo=True)
    child.stdin.close.assert_called_once()
    child.wait.assert_called_once()
    assert app.overlay.child is None and app.status == safety.MESSAGES['overlay']


def test_failed_watch_reader_and_unhandled_thread_report_to_ui(app, monkeypatch):
    monkeypatch.setattr(radio.radio_history, 'watch_history', broken)
    radio.toggle_watch(app)
    app.radio.watch.join(5)
    app.poll()
    assert app.radio.watch is None and app.status == safety.MESSAGES['watch']
    child = MagicMock()
    child.stdout.__iter__.side_effect = RuntimeError(SECRET)
    monkeypatch.setattr('walkthrough.app.live.subprocess.Popen', lambda *args, **kwargs: child)
    app.overlay.start(demo=True)
    app.overlay.reader.join(5)
    wait(app, lambda: app.overlay.child is None)
    assert not app.overlay.child and app.error and SECRET not in app.status
    hooks = safety.Hooks()
    hooks.app = app
    with hooks.installed():
        thread = threading.Thread(target=broken)
        thread.start()
        thread.join(5)
        app.poll()
    assert app.status == safety.MESSAGES['background']
    assert 'overlay reader' in details() and 'background thread' in details()


def test_partial_live_status_never_reaches_draw(app, monkeypatch):
    child = MagicMock()
    child.stdout.__iter__.return_value = [b'{"state":"LIVE"}', b'{"state":"Demo"}']
    monkeypatch.setattr('walkthrough.app.live.subprocess.Popen', lambda *args, **kwargs: child)
    app.overlay.start(demo=True)
    app.overlay.reader.join(5)
    app.tab = 'Live overlay'
    with frames(app) as render:
        render()
        assert app.error and 'Incomplete live status' in details()
        render()
        wait(app, lambda: app.overlay.child is None)
        assert not app.draw_failures


@pytest.mark.parametrize('anonymous', [False, True])
def test_failed_job_and_drop_do_not_disclose_error(app, monkeypatch, anonymous):
    app.anonymize = anonymous

    def fail(progress, cancel):
        progress('Processing', .7)
        broken()

    monkeypatch.setattr(app, 'start_recording', broken)
    hooks = safety.Hooks()  # as in the real app: the log follows its hide switch
    hooks.app = app
    with hooks.installed():
        app._start(fail, sharing=True, area='share')
        wait(app)
        assert (app.status, app.fraction, app.error) == (safety.MESSAGES['share'], 0, True)
        app.drop(['example.zip'])
        assert app.status == safety.MESSAGES['drop']
    log = details()
    assert log.count('Traceback') == 2 and safety.VERSION in log and 'in broken' in log
    if anonymous:
        assert SECRET not in log and log.count('builtins.RuntimeError\n') == 2
    else:
        assert log.count('RuntimeError: ' + SECRET) == 2


def test_log_limits_and_unavailable_disk(app, monkeypatch):
    for n in range(7):
        safety.record('rotation', ValueError(str(n) * safety._LIMIT))
    files = list(safety.folder().iterdir())
    assert len(files) == 3 and sum(p.stat().st_size for p in files) <= 1024 * 1024
    assert '66666' in details()
    monkeypatch.setattr(safety, 'folder', broken)
    app.open_details()
    assert app.error and SECRET not in app.status


def test_desktop_install_steps():
    root = Path(__file__).parents[1]
    readme, command, desktop = ((root / page).read_text(encoding='ascii')
                                for page in ('README.md', 'docs/command-line.md', 'docs/desktop-app.md'))
    quick = command.split('## Try the synthetic demo')[0]
    for section in (quick, desktop):
        assert '64-bit Python 3.12' in section and '3.10 to 3.12' in section
    assert '3.10 or later' in quick
    for page in (readme, desktop):
        assert '64-bit Python 3.12' in page
        assert 'py -3.12 -m pip install ".[app]"' in page and 'py -3.12 -m walkthrough.app' in page


@pytest.mark.parametrize('module', ['imgui_bundle', 'glfw', 'OpenGL', 'PIL', 'websocket', 'numpy'])
def test_missing_desktop_package(app, monkeypatch, module):
    error = ModuleNotFoundError(r'D:\zqprivate', name=module)
    messages = []
    monkeypatch.setattr(safety, '_message_box', lambda message=safety.FATAL: messages.append(message))
    safety.Hooks().fatal(type(error), error, None)
    for hint in (messages[0], safety.failure('report', error)):
        assert 'python -m pip install ".[app]"' in hint and 'zqprivate' not in hint


@pytest.mark.parametrize('page, expected', [('index.html', 'index.html'),
                                            ('driver_log.html#replay-loss-0', 'driver_log.html'),
                                            ('zqprivate.html', 'index.html')])
def test_missing_edge_names_only_the_page(app, monkeypatch, page, expected):
    from walkthrough.app import share

    monkeypatch.setattr(share, 'find_edge', lambda: None)
    app.anonymize = True
    app.result = SimpleNamespace(out=Path(r'D:\zqprivate'))
    app.open_report(page)
    assert app.error and 'Edge' in app.status and expected in app.status
    assert 'zqprivate' not in app.status and '#' not in app.status


@pytest.mark.parametrize('startup', [False, True])
def test_fatal_dialog_once_and_child_stopped(app, monkeypatch, startup):
    boxes = MagicMock()
    previous = sys.excepthook, threading.excepthook
    mock_win = SimpleNamespace(user32=SimpleNamespace(MessageBoxW=boxes))
    monkeypatch.setattr(ctypes, 'windll', mock_win, raising=False)
    monkeypatch.setattr(desktop.App, 'refresh_tool', lambda self: None)
    monkeypatch.setattr(desktop.App, 'start_tool_check', lambda self: None)
    monkeypatch.setattr(desktop.App, 'start_radio_update', lambda self, **kwargs: None)
    monkeypatch.setattr('walkthrough.report.lower_priority', lambda: None)
    child = MagicMock()

    def window(controller):
        controller.overlay.child = child
        controller.overlay.reader = MagicMock()
        broken()

    if startup:
        monkeypatch.setattr(desktop, 'App', broken)
    monkeypatch.setattr(desktop, '_run_window', window)
    assert desktop.main([]) == 1
    boxes.assert_called_once_with(None, 'Walkthrough hit a problem and has to close. Details were saved to the '
                                  'Walkthrough folder in your local app data.', 'Walkthrough', 0x10)
    assert SECRET in details()
    assert previous == (sys.excepthook, threading.excepthook)
    if not startup:
        child.stdin.close.assert_called_once()
        child.wait.assert_called_once()


def test_catalog_and_clipboard_actions_are_retryable(app, monkeypatch):
    from walkthrough import catalog

    with frames(app) as render:
        app.tab = 'Sessions'
        with monkeypatch.context() as patch:
            patch.setattr(catalog, 'read', broken)
            press(render, 'Open or update recording library')
            wait(app)
            assert app.status == safety.MESSAGES['sessions'] and not app.draw_failures
        app.tab = 'Live overlay'
        monkeypatch.setattr(imgui, 'set_clipboard_text', broken)
        press(render, 'Copy OBS address')
        assert app.status == safety.MESSAGES['overlay'] and not app.overlay.copied_until
        render()
        assert not app.draw_failures


def test_popup_failure_does_not_block_navigation(app, monkeypatch):
    def fail(controller):
        imgui.open_popup('Example')
        visible, _ = imgui.begin_popup_modal('Example')
        assert visible
        broken()

    monkeypatch.setitem(panels.TABS, app.tab, fail)
    with frames(app) as render:
        render()
        assert not len(imgui.get_current_context().open_popup_stack)
        app.tab = 'Sessions'
        render()
        assert app.draw_failures == {'Home': 1} and app.sessions


def test_cleanup_and_progress_keep_paths_out_of_status(app):
    from walkthrough import safe_tree

    release = Event()

    def task(progress, cancel):
        progress('New output folder ' + SECRET, .005)
        release.wait(5)
        return 'trimmed', 'Clip ready'

    app._start(task)
    try:
        wait(app, lambda: bool(app.checks))
        assert SECRET not in app.status
        app.cleanup_note(safe_tree.left_message(2, SECRET))
        app.poll()
    finally:
        release.set()
    wait(app)
    assert app.status == safe_tree.left_message(2) and SECRET in details()


def test_fatal_falls_back_while_writer_is_stalled_in_folder(app, monkeypatch):
    entered, release = Event(), Event()
    folder = safety.folder
    boxes = []

    def stalled():
        entered.set()
        release.wait(5)
        return folder()

    def box():
        fallback = folder() / 'details-fatal.log'
        boxes.append((fallback.read_text(encoding='utf-8'), app.cancel.is_set()))

    monkeypatch.setattr(safety, 'folder', stalled)
    monkeypatch.setattr(safety, '_message_box', box)
    hooks = safety.Hooks()
    hooks.app = app
    writer = threading.Thread(target=safety.record, args=('worker', RuntimeError('in progress')))
    writer.start()
    try:
        assert entered.wait(2)
        start = monotonic()
        hooks.fatal(RuntimeError, RuntimeError('fatal while busy'), None)
        assert monotonic() - start < 2 and writer.is_alive()
        (entry, cancelled), = boxes
        assert 'fatal while busy' in entry and 'startup or window loop' in entry
        assert not cancelled and app.cancel.is_set()
    finally:
        release.set()
        writer.join(5)
    assert 'in progress' in details() and 'fatal while busy' not in details()


def test_fatal_dialog_reports_failed_save(app, monkeypatch):
    boxes = MagicMock()
    monkeypatch.setattr(ctypes, 'windll', SimpleNamespace(user32=SimpleNamespace(MessageBoxW=boxes)), raising=False)
    monkeypatch.setattr(safety, 'folder', broken)
    safety.Hooks().fatal(RuntimeError, RuntimeError(SECRET), None)
    boxes.assert_called_once()
    message = boxes.call_args.args[1]
    assert 'Details could NOT be saved' in message and SECRET not in message


@pytest.mark.parametrize('missing', ['walkthrough.live.scene', 'walkthrough.safe_tree', ''])
def test_real_entry_point_reports_before_shutdown_and_exits(app, missing):
    # Exercise a fresh interpreter, including the GUI entry point's imports.
    program = r'''
import sys
import threading
from pathlib import Path
if sys.argv[1]:
    sys.modules[sys.argv[1]] = None
from walkthrough.app.main import main
from walkthrough.app import main as desktop, safety
assert 'walkthrough.replay' not in sys.modules
assert 'walkthrough.app.live' not in sys.modules

def box():
    log = (safety.folder() / 'details.log').read_text(encoding='utf-8')
    cause = sys.argv[1] or 'loop failed'
    assert cause in log
    print('record', 'box', flush=True)

def window(controller):
    started = threading.Event()
    def stuck(progress, cancel):
        started.set()
        threading.Event().wait()
    controller._start(stuck)
    assert started.wait(2) and controller.worker.daemon
    original = controller.worker.join
    def join(timeout=None):
        assert controller.cancel.is_set() and timeout is not None
        print('join', flush=True)
        original(timeout)
    controller.worker.join = join
    raise RuntimeError('loop failed')

safety._message_box = box
desktop.App.refresh_tool = lambda self: None
desktop.App.start_tool_check = lambda self: None
desktop.App.start_radio_update = lambda *args, **kwargs: None
desktop._run_window = window
raise SystemExit(main([]))
'''
    result = subprocess.run([sys.executable, '-B', '-c', program, missing],
                            capture_output=True, text=True, timeout=CHILD_TIMEOUT, creationflags=replay.NO_WINDOW)
    assert result.returncode == 1, result.stderr
    assert result.stdout.split() == (['record', 'box'] if missing else ['record', 'box', 'join']), result.stderr
    assert details().count('startup or window loop') == 1


@pytest.mark.skipif(os.name != 'nt', reason='Windows job objects')
def test_fatal_exit_owns_stalled_replay_and_share_children(app, tmp_path):
    # Run the real launch and cleanup paths. Substitute sleepers for both
    # executables, and stall the workers while the children are still alive.
    program = r'''
import os
from pathlib import Path
import subprocess
import sys
from threading import Event, Thread
from walkthrough.app import main as desktop, safety, share
from walkthrough import replay

root = Path(sys.argv[1])
children = []
started = Event()
blocked = Event()
popen = subprocess.Popen
def launch(command, **kwargs):
    assert kwargs['creationflags'] & replay.NO_WINDOW
    child = popen([sys.executable, '-B', '-c', 'import time; time.sleep(120)'], **kwargs)
    children.append(child)
    if len(children) == 2:
        started.set()
    return child

def window(app):
    def work(progress, cancel):
        Thread(target=share._render_pngs, args=('edge', root, root, progress, cancel), daemon=True).start()
        replay._run_session(['replay'], root, os.environ, root / 'stdout', root / 'stderr', cancel)
    app._start(work)
    assert started.wait(30)
    exit_process = os._exit
    def exit_after_join(code):
        assert app.cancel.is_set() and all(child.poll() is None for child in children)
        print('forced', flush=True)
        exit_process(code)
    os._exit = exit_after_join
    raise RuntimeError('fatal with children')

def box():
    assert 'fatal with children' in (safety.folder() / 'details.log').read_text(encoding='utf-8')
    assert len(children) == 2 and all(child.poll() is None for child in children)
    print('logged', 'box', *(child.pid for child in children), flush=True)

subprocess.Popen = launch
share._edge_target = lambda *args: blocked.wait()
replay._check_steamvr = lambda: blocked.wait() if children and started.is_set() else None
safety._message_box = box
desktop.App.refresh_tool = lambda self: None
desktop.App.start_tool_check = lambda self: None
desktop.App.start_radio_update = lambda *args, **kwargs: None
desktop._run_window = window
raise SystemExit(desktop.main([]))
'''
    result = subprocess.run([sys.executable, '-B', '-c', program, str(tmp_path)],
                            capture_output=True, text=True, timeout=CHILD_TIMEOUT, creationflags=replay.NO_WINDOW)
    assert result.returncode == 1, result.stderr
    logged, box, first, second, forced = result.stdout.split()
    assert (logged, box, forced) == ('logged', 'box', 'forced') and first != second
    from ctypes import wintypes

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    for pid in (first, second):
        handle = kernel.OpenProcess(0x100000, False, int(pid))  # SYNCHRONIZE
        if not handle:
            assert ctypes.get_last_error() == 87  # process no longer exists
        else:
            try:
                assert kernel.WaitForSingleObject(handle, 2000) == 0
            finally:
                kernel.CloseHandle(handle)


@pytest.mark.parametrize('interrupt', [KeyboardInterrupt(), SystemExit(23)])
def test_window_interrupt_cancels_and_stops_before_propagating(app, monkeypatch, interrupt):
    child = MagicMock()
    worker = MagicMock()

    def window(controller):
        assert controller is app
        controller.overlay.child = child
        controller.worker = worker
        raise interrupt

    monkeypatch.setattr(desktop, 'App', lambda *args, **kwargs: app)
    monkeypatch.setattr(app, 'refresh_tool', lambda: None)
    monkeypatch.setattr(app, 'start_tool_check', lambda: None)
    monkeypatch.setattr(app, 'start_radio_update', lambda **kwargs: None)
    monkeypatch.setattr(desktop, '_run_window', window)
    monkeypatch.setattr('walkthrough.report.lower_priority', lambda: None)
    with pytest.raises(type(interrupt)) as caught:
        desktop.main([])
    assert caught.value is interrupt and app.cancel.is_set()
    child.stdin.close.assert_called_once()
    for call in (child.wait, worker.join):
        call.assert_called_once()
        assert 0 < call.call_args.kwargs['timeout'] <= 10
    assert app.overlay.child is None


@pytest.mark.parametrize('close', [False, True])
def test_interrupted_comparison_never_exposes_first_file(app, monkeypatch, close):
    from walkthrough import compare
    from walkthrough.app.sessions import Sessions

    app.tab = 'Sessions'
    panel = app.sessions = Sessions(app.reports / 'catalog')
    monkeypatch.setitem(panels.TABS, app.tab, panel.comparison)
    monkeypatch.setattr(panel, 'choose_device', lambda app, side: (str(side), 'Tracker'))
    monkeypatch.setattr(panel, 'load_link', lambda path: ())
    monkeypatch.setattr(compare, 'analyze', lambda *_: {'verdict': 'ok'})
    monkeypatch.setattr(compare, 'render', lambda data: '<p>ok</p>')
    started, release = Event(), Event()
    original = Path.open

    def after_first_file(path, *args, **kwargs):
        if path.name == 'compare.html':
            assert path.with_name('compare.json').is_file()
            started.set()
            assert release.wait(5)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'open', after_first_file)
    with frames(app) as render:
        try:
            press(render, 'Confirm pair and compare')
            assert started.wait(3)
            pending, = app.reports.iterdir()
            assert pending.name.startswith('.pending-')
            if close:
                # Model expiry of the join deadline with the writer still blocked.
                join = MagicMock()
                monkeypatch.setattr(app.worker, 'join', join)
                app.shutdown()
                assert app.worker.is_alive() and join.call_args.kwargs['timeout'] > 0
            else:
                press(render, 'Cancel')
            assert app.cancel.is_set() and not list(app.reports.glob('comparison-*'))
        finally:
            release.set()
        wait(app)
    assert app.status == 'Cancelled' and panel.output is None
    assert not list(app.reports.iterdir())


@pytest.mark.parametrize('share_bundle', [False, True])
def test_cancel_inside_final_report_copy_does_not_publish(app, tmp_path, monkeypatch, share_bundle, demo_copy):
    from walkthrough import cli
    from walkthrough.app import share

    started, release = Event(), Event()
    if share_bundle:
        app.load(demo_copy(tmp_path / 'source'))
        monkeypatch.setattr(share, 'find_edge', lambda: None)
        owner, method, last = replay, '_copy', share.HTML[-1]
    else:
        owner, method, last = cli.shutil, 'copyfileobj', cli.OUTPUT_FILES[-1]
    copy = getattr(owner, method)

    def stall(reader, writer, *args, **kwargs):
        copy(reader, writer, *args, **kwargs)
        if Path(writer.name).name == last:
            started.set()
            assert release.wait(5)

    monkeypatch.setattr(owner, method, stall)
    try:
        if share_bundle:
            app._start_share(app.reports)
        else:
            app.start_demo()
        assert started.wait(60), app.status
        pending, = app.reports.iterdir()
        assert pending.name.startswith('.pending-')
        app.cancel.set()
    finally:
        release.set()
    wait(app)
    assert app.status == 'Cancelled' and app.shared_path is None
    assert not list(app.reports.iterdir())


def test_extract_cancels_during_decode(tmp_path):
    from walkthrough import extract

    source, _ = replay_inputs(tmp_path / 'input')
    result = replay.ReplayResult(tmp_path / 'trace', tmp_path / 'map', tmp_path / 'stdout')
    with pytest.raises(replay.RunCancelled):
        extract.build(source, result, MagicMock(side_effect=[False, True]))
    assert not (tmp_path / 'cache.npz').exists()


@pytest.mark.parametrize('anonymous', [False, True])
@pytest.mark.parametrize('failure, guidance', [
    (replay.RoomChanged, 'Stop and check'),
    (replay.InsufficientSpace, 'Not enough space'),
    (replay.LHToolError, 'matching or newer'),
    (replay.MissingLHTool, 'lhtool.exe was not found'),
    (replay.InputError, 'Unreadable or invalid input'),
    (PermissionError, 'Unreadable or invalid input'),
    (replay.RunCancelled, 'Cancelled'),
])
def test_fixed_guidance_by_cause(app, anonymous, failure, guidance):
    app.anonymize = anonymous

    def fail(progress, cancel):
        raise failure(SECRET)

    app._start(fail)
    wait(app)
    assert guidance in app.status and SECRET not in app.status
    assert app.error == (failure is not replay.RunCancelled)
    assert app.fraction == 0


@pytest.mark.parametrize('message', [
    'These report files mix an anonymized copy with a private one. '
    'Copy the whole report folder again, or run the report again.',
    'These report files come from different sessions. Run the report again.',
    'room3d.html is missing from the report folder. Run the report again.',
    'The 3D room page is not from this run. Run the report again.',
])
def test_share_keeps_the_fixed_report_set_messages(app, message):
    from walkthrough.report import OldReport

    def fail(progress, cancel):
        raise OldReport(message)

    app._start(fail, sharing=True, area='share')
    wait(app)
    assert app.status == message and app.error


def test_share_never_shows_a_path_from_a_report_set_message(app):
    from walkthrough.report import OldReport

    def fail(progress, cancel):
        raise OldReport(f'{SECRET} is missing from the report folder. Run the report again.')

    app._start(fail, sharing=True, area='share')
    wait(app)
    assert app.status == safety.MESSAGES['share']


@pytest.mark.parametrize('anonymous', [False, True])
def test_no_tool_for_detected_driver(app, tmp_path, monkeypatch, anonymous):
    app.anonymize = anonymous
    source, _ = replay_inputs(tmp_path / 'input')
    monkeypatch.setattr(replay, 'live_driver_build', lambda: replay.Build('1.2.3', 'abcdef0'))
    monkeypatch.setattr(replay, '_lhtool_candidates', lambda: [])
    app.start_recording(source)
    wait(app)
    assert 'Your SteamVR driver' in details()
    assert 'lhtool.exe was not found' in app.status and '1.2.3' not in app.status


@pytest.mark.parametrize('anonymous', [False, True])
def test_room_change_holds_queued_recording_until_explicit_start(app, monkeypatch, anonymous):
    app.anonymize = anonymous
    started, shown = [], []
    text = imgui.text_unformatted

    def changed(progress, cancel):
        raise replay.RoomChanged(SECRET)

    def start(paths):
        started.append(paths)
        app._start(lambda *_: ('trimmed', 'Clip ready'))

    monkeypatch.setattr(app, 'start_recording', start)
    monkeypatch.setattr(imgui, 'text_unformatted', lambda s: shown.append(s) or text(s))
    app._start(changed)
    app.drop(['next.zip'])
    wait(app)
    guidance = app.status
    assert app.error and 'Stop and check' in guidance and SECRET not in guidance
    with frames(app, (820, 500), 2) as render:
        render()
        assert guidance in shown and not started
        # A different task completing must not release the held recording.
        app._start(lambda *_: ('trimmed', 'Clip ready'))
        wait(app)
        shown.clear()
        render()
        assert not started and guidance in shown and not app.draw_failures
        press(render, 'Start next recording')
        wait(app)
        shown.clear()
        render()
        assert started == [['next.zip']] and app.queued is None
        assert guidance not in shown and app.status == 'Clip ready'


@pytest.mark.parametrize('anonymous', [False, True])
def test_queued_drop_preserves_failure_even_if_next_job_finishes(app, monkeypatch, anonymous):
    app.anonymize = anonymous
    second = Event()
    shown = []
    text = imgui.text_unformatted

    def fail(progress, cancel):
        raise replay.InsufficientSpace(SECRET)

    def follow_up(progress, cancel):
        progress('Processing', .4)
        assert second.wait(5)
        return 'trimmed', 'Clip ready'

    monkeypatch.setattr(app, 'start_recording', lambda paths: app._start(follow_up))
    monkeypatch.setattr(imgui, 'text_unformatted', lambda s: shown.append(s) or text(s))
    app._start(fail)
    app.drop(['next.zip'])
    with frames(app) as render:
        try:
            wait(app, lambda: app.fraction == .4)
            render()
            assert app.busy and app.previous_failure in shown and 'failed' in app.previous_failure
            assert 'Free disk space' in app.previous_failure and SECRET not in app.previous_failure
        finally:
            second.set()
        wait(app)
        shown.clear()
        render()
        assert app.previous_failure in shown and app.status == 'Clip ready'
        app._start(follow_up)
        wait(app)
        assert app.previous_failure is None


def test_tool_display_refresh_failure_is_separate(app, tmp_path, monkeypatch):
    app.tool_path, app.tool_info, app.driver_info = tmp_path / 'old', 'Old tool', 'Old driver'
    chosen = tmp_path / 'new' / 'lhtool.exe'
    with monkeypatch.context() as patch:
        patch.setattr(replay, 'live_driver_build', broken)
        app.choose_lhtool(chosen)
        settle_tool(app)
        assert app.lhtool == chosen
        assert app.tool_path is app.tool_info is app.driver_info is None
        app._start(lambda *_: ('trimmed', 'Clip ready'))
        wait(app)
        settle_tool(app)
        assert app.status == 'Clip ready' and app.tool_warning == safety.MESSAGES['tool']
        shown = []
        wrapped = imgui.text_wrapped
        patch.setattr(imgui, 'text_wrapped', lambda s: shown.append(s) or wrapped(s))
        with frames(app) as render:
            render()
        assert app.tool_warning in shown and 'Old driver' not in shown
    monkeypatch.setattr(replay, 'live_driver_build', lambda: None)
    app.refresh_tool()
    assert app.tool_path == chosen and not app.tool_warning and 'selected' in app.tool_info


def test_child_diagnostics_and_protocol_burst(app, monkeypatch, capsys):
    from queue import SimpleQueue
    from walkthrough import cli
    from walkthrough.live import server

    monkeypatch.setattr(cli, 'lower_priority', lambda: None)
    monkeypatch.setattr(server, 'run', broken)
    assert cli.main(['live', '--app-child', '--demo']) == 1
    assert 'overlay child' in details() and SECRET in details()
    assert SECRET not in capsys.readouterr().err
    overlay = app.overlay
    overlay.child = MagicMock()
    overlay.events = SimpleQueue()
    for _ in range(8):
        overlay.events.put({'state': 'LIVE'})
    overlay.events.put({'state': 'Paused'})
    overlay.poll()
    assert overlay.status == {'state': 'Paused'}
    assert details().count('| overlay | ValueError') == 1
    assert SECRET not in app.status and not overlay.notice


def test_stop_keeps_rendering_until_child_exits(app):
    from queue import SimpleQueue

    entered, release = Event(), Event()

    def blocked(timeout):
        assert threading.current_thread() is not threading.main_thread()
        entered.set()
        assert release.wait(5)

    app.tab = 'Live overlay'
    overlay = app.overlay
    overlay.child = child = MagicMock()
    child.wait.side_effect = blocked
    overlay.events = SimpleQueue()
    overlay.status = {'state': 'Demo'}
    with frames(app) as render:
        try:
            press(render, 'Stop')
            assert entered.wait(2)
            for _ in range(3):
                render()
                assert overlay.status['state'] == 'Stopping...' and not app.draw_failures
        finally:
            release.set()
        wait(app, lambda: overlay.child is None)
        assert overlay.status['state'] == 'Stopped'
        child.wait.assert_called_once()


def test_seven_failed_frames_record_once_and_retry(app, monkeypatch):
    app.tab = 'Live overlay'
    with frames(app) as render:
        with monkeypatch.context() as patch:
            patch.setattr(imgui, 'text_wrapped', broken)
            for _ in range(7):
                render()
            assert app.draw_failures == {app.tab: 2}
            assert details().count('| Live overlay |') == 1
            press(render, 'Retry')
            render()
            render()
            assert details().count('| Live overlay |') == 1
        press(render, 'Retry')
        render()
        assert not app.draw_failures
        monkeypatch.setitem(panels.TABS, app.tab, broken)
        render()
        assert details().count('| Live overlay |') == 2


@pytest.mark.parametrize('part', ['open', 'begin', 'button', 'close'])
def test_broken_about_is_dismissed(app, monkeypatch, part):
    with frames(app) as render:
        button = imgui.button

        def close(label, *args):
            if label == 'Close':
                if part == 'button':
                    broken()
                return True
            return button(label, *args)

        with monkeypatch.context() as patch:
            patch.setattr(imgui, 'button', close)
            if part != 'button':
                name = {'open': 'open_popup', 'begin': 'begin_popup_modal', 'close': 'close_current_popup'}[part]
                patch.setattr(imgui, name, broken)
            press(render, 'About')
            assert not len(imgui.get_current_context().open_popup_stack)
            assert app.draw_failures == {'about': 1}
        render()
        press(render, 'About')
        press(render, 'Close')
        assert not app.draw_failures and details().count('| about |') == 1


@pytest.mark.parametrize('finish_first', [False, True])
@pytest.mark.parametrize('other_warning', [None, 'picker', 'tab'])
def test_retry_during_job_removes_only_matching_notice(app, monkeypatch, other_warning, finish_first):
    release = Event()

    def clip(progress, cancel):
        assert release.wait(5)
        return 'trimmed', 'Clip ready'

    app._start(clip, keep_result=True)
    with frames(app) as render:
        try:
            with monkeypatch.context() as patch:
                patch.setitem(panels.TABS, app.tab, broken)
                render()
                render()
                if other_warning == 'picker':
                    app.show_error(safety.MESSAGES['picker'])
                if other_warning == 'tab':
                    app.pending_draw['Body'] = safety.MESSAGES['tab']
                press(render, 'Retry')
                assert app.tab not in app.pending_draw
            if finish_first:
                release.set()
                app.worker.join(3)
                assert not app.worker.is_alive()
            render()
            assert not app.draw_failures
        finally:
            release.set()
        wait(app)
        assert app.status == (safety.MESSAGES[other_warning] if other_warning else 'Clip ready')
        assert app.fraction == (0 if other_warning else 1.)


@pytest.mark.parametrize('area', ['Live overlay', 'Radio over time', 'status', 'sidebar'])
def test_compact_recovery_bounds_and_stop_lifecycle(app, monkeypatch, area):
    button = imgui.button
    bounds, tips = {}, []
    monkeypatch.setattr(imgui, 'set_tooltip', tips.append)

    def measure(label, *args):
        clicked = button(label, *args)
        if label in ('Retry', 'Details', 'Stop overlay', 'Stop watch'):
            draw = imgui.get_window_draw_list()
            lo, hi = draw.get_clip_rect_min(), draw.get_clip_rect_max()
            a, b = imgui.get_item_rect_min(), imgui.get_item_rect_max()
            bounds[label] = (lo.x, lo.y, a.x, a.y, b.x, b.y, hi.x, hi.y)
        return clicked

    monkeypatch.setattr(imgui, 'button', measure)
    actions = {'Retry', 'Details'}
    if area == 'Live overlay':
        app.overlay.start(demo=True)
        wait(app, lambda: app.overlay.status['state'] == 'Demo')
        actions.add('Stop overlay')
    if area == 'Radio over time':
        def watch(stop, **kwargs):
            assert stop.wait(10)
            return 3

        monkeypatch.setattr(radio.radio_history, 'watch_history', watch)
        radio.toggle_watch(app)
        actions.add('Stop watch')
    if area in panels.TABS:
        app.tab = area
        monkeypatch.setitem(panels.TABS, area, broken)
    else:
        monkeypatch.setattr(app, '_' + area, broken)

    with frames(app, (820, 500), 2) as render:
        for _ in range(7):
            bounds.clear()
            render()
        assert app.draw_failures == {area: 2}
        assert details().count('| ' + area + ' |') == 1
        assert bounds.keys() == actions
        for label, (left, top, x1, y1, x2, y2, right, bottom) in bounds.items():
            assert max(0, left) <= x1 < x2 <= min(right, 820), (label, bounds)
            assert max(0, top) <= y1 < y2 <= min(bottom, 500), (label, bounds)
        for label, tip in [('Retry', 'Try again'), ('Details', 'Open details folder')]:
            _, _, x1, y1, x2, y2, _, _ = bounds[label]
            imgui.get_io().add_mouse_pos_event((x1+x2)/2, (y1+y2)/2)
            render()
            assert tip in tips
        if area == 'Live overlay':
            assert app.overlay.child.poll() is None and app.overlay.status['state'] == 'Demo'
            press(render, 'Stop overlay')
            wait(app, lambda: app.overlay.child is None)
            assert app.overlay.status['state'] == 'Stopped'
        if area == 'Radio over time':
            assert app.radio.watch.is_alive() and not app.radio.watch_stop.is_set()
            press(render, 'Stop watch')
            wait(app, lambda: app.radio.watch is None)
            assert app.radio.watch_stop.is_set() and '3 new readings' in app.radio.watch_note
        bounds.clear()
        render()
        assert bounds.keys() == {'Retry', 'Details'}


def test_recovery_does_not_require_regular_buttons(app, monkeypatch):
    seen = []
    small = imgui.small_button
    monkeypatch.setattr(imgui, 'button', broken)
    monkeypatch.setattr(imgui, 'small_button', lambda label: seen.append(label) or small(label))
    with frames(app) as render:
        for _ in range(7):
            render()
    assert {'Retry', 'Details'} <= set(seen)
    assert details().count('| Home |') == 1
    assert app.draw_failures == {'Home': 2, 'sidebar': 2}


def test_interrupted_disabled_scope_allows_interpreter_exit(app):
    # An interrupted enabled button group could render again but hang at process exit.
    program = r'''
from pathlib import Path
import sys
sys.path.insert(0, sys.argv[1])
from test_app_safety import App, broken, frames, imgui
controller = App(Path.cwd(), Path.cwd())
imgui.button = broken
with frames(controller) as render:
    for _ in range(7):
        render()
    assert imgui.get_current_context().disabled_stack_size == 0
    assert controller.draw_failures == {'Home': 2, 'sidebar': 2}
'''
    result = subprocess.run([sys.executable, '-B', '-c', program, str(Path(__file__).resolve().parent)],
                            capture_output=True, text=True, timeout=CHILD_TIMEOUT, creationflags=replay.NO_WINDOW)
    assert result.returncode == 0, result.stderr


def test_job_denial_keeps_the_desktop_usable(app, monkeypatch):
    from walkthrough.app import jobs

    def denied():
        raise PermissionError(5, 'Access is denied')

    launched = []
    monkeypatch.setattr(jobs, 'start', denied)
    monkeypatch.setattr(desktop, '_launch', lambda argv, hooks: launched.append(argv) or 0)
    assert desktop.main([]) == 0
    assert launched == [[]] and 'process-job' in details()


def test_paused_page_scroll_resets_once_so_details_stay_reachable(app, monkeypatch):
    resets = []
    original = imgui.set_next_window_scroll
    monkeypatch.setattr(imgui, 'set_next_window_scroll', lambda pos: resets.append(pos) or original(pos))
    monkeypatch.setitem(panels.TABS, app.tab, broken)
    with frames(app, (820, 500), 2) as render:
        for _ in range(6):
            render()
    assert app.draw_failures == {'Home': 2} and resets == [(0, 0)]


def test_fatal_fallback_tail_is_valid_utf8(app):
    assert safety._lock.acquire(timeout=1)
    try:
        assert safety.record('tail', RuntimeError('\u3042' * 8000 + 'x'), fatal=True)
    finally:
        safety._lock.release()
    (safety.folder() / 'details-fatal.log').read_bytes().decode('utf-8')


def test_progress_names_the_final_folder_not_the_staging_folder(app, tmp_path):
    staged, final = tmp_path / '.pending-abc' / 'session-1', tmp_path / 'session-1'
    release = Event()

    def task(progress, cancel):
        app._staged_names = (str(staged), str(final))
        progress(f'New output folder {staged / "report"}', .005)
        release.wait(5)
        app._staged_names = None
        return 'trimmed', 'Clip ready'

    app._start(task)
    try:
        wait(app, lambda: bool(app.checks))
        assert app.checks[-1] == f'New output folder {final / "report"}'
    finally:
        release.set()
    wait(app)


@pytest.mark.parametrize('existing', [False, True])
def test_about_creates_the_start_menu_shortcut_after_confirming(app, tmp_path, monkeypatch, existing):
    from walkthrough.app import shell

    programs = tmp_path / 'Programs'
    programs.mkdir()
    if existing:
        (programs / shell.SHORTCUT).write_bytes(b'someone else')
    written = []

    def write(path, *target):
        written.append(target)
        path.write_bytes(b'L\0\0\0')

    monkeypatch.setattr(shell, 'available', lambda: True)
    monkeypatch.setattr(shell, 'programs_folder', lambda: programs)
    monkeypatch.setattr(shell, 'launch_target', lambda: ('pythonw.exe', '-m walkthrough.app', tmp_path, 'icon'))
    monkeypatch.setattr(shell, '_write_link', write)
    with frames(app) as render:
        press(render, 'About')
        press(render, 'Create Start menu shortcut')
        assert app.shortcut_confirm and not written and [p.name for p in programs.iterdir()] == (
            [shell.SHORTCUT] if existing else [])
        press(render, 'Create shortcut')
        render()
        press(render, 'Close')
    assert not app.shortcut_confirm and not app.draw_failures
    assert [p.name for p in programs.iterdir()] == [shell.SHORTCUT]
    if existing:
        assert app.shortcut_note == shell.EXISTS and not written
        assert (programs / shell.SHORTCUT).read_bytes() == b'someone else'
    else:
        assert app.shortcut_note.startswith('Added Walkthrough') and len(written) == 1


@pytest.mark.parametrize('kind', ['analyses', 'history'])
@pytest.mark.parametrize('early', [True, False])
def test_clear_only_offers_cancel_before_delete(app, monkeypatch, kind, early):
    from walkthrough import radio_history, saved

    started, release = Event(), Event()
    deleted = []
    buttons = []
    run = app._run_task

    def hold():
        started.set()
        assert release.wait(10)

    def pause(*args):
        if early:
            hold()
        return run(*args)

    def clear():
        deleted.append(True)
        if not early:
            hold()
        return True

    monkeypatch.setattr(saved, 'clear', clear)
    monkeypatch.setattr(radio_history, 'clear_history', clear)
    monkeypatch.setattr(app, '_run_task', pause)
    button = imgui.button

    def observe(label, *args, **kwargs):
        buttons.append(label)
        return button(label, *args, **kwargs)

    app.navigate('Replay settings' if kind == 'analyses' else 'Radio over time')
    with frames(app) as render:
        if kind == 'analyses':
            app.clear_analyses()
        else:
            radio.clear(app)
        try:
            assert started.wait(5)
            if early:
                press(render, 'Cancel')
            else:
                monkeypatch.setattr(imgui, 'button', observe)
                render()
                app.draw_failures['status'] = 2  # The fallback status bar has its own Cancel button.
                render()
                assert app.draw_failures.pop('status') == 2
        finally:
            release.set()
            wait(app)
    assert not app.draw_failures and 'Cancel' not in buttons
    assert deleted == ([] if early else [True])
    assert app.status == 'Cancelled' if early else 'cleared' in app.status


@pytest.mark.parametrize('blocked_by', ['picker', 'worker'])
def test_start_refuses_a_second_foreground_job(app, monkeypatch, blocked_by):
    started = []
    monkeypatch.setattr(desktop, 'Thread', lambda **kwargs: SimpleNamespace(start=lambda: started.append(True)))
    if blocked_by == 'picker':
        app.dialog = object()
    else:
        app._start(None, keep_result=True)
        started.clear()
    original = app.worker
    app.cancel.set()
    try:
        app._start(None, area='radio')
        assert not started and app.worker is original and app.cancel.is_set()
    finally:
        app.worker = None


def test_picker_disables_radio_options(app, monkeypatch):
    from walkthrough.app import tips

    app.navigate('Radio over time')
    app.radio.view = radio.demo_view(False)
    picker = SimpleNamespace(done=False, ready=lambda _: picker.done, result=lambda: 'clips')
    app.dialog = picker
    app.dialog_action = lambda path: app._start(lambda *_: ('trimmed', 'Clip ready'), area='clip')
    levels = {}
    combo = tips.combo

    def observe(label, *args, **kwargs):
        levels[label] = imgui.get_style().alpha
        result = combo(label, *args, **kwargs)
        # Even a late change from a control that was already active must not start another job.
        return (True, 1) if label == 'Timeline bins' else result

    monkeypatch.setattr(tips, 'combo', observe)
    with frames(app) as render:
        render()
        alpha = imgui.get_style().alpha
    assert not app.draw_failures
    assert levels['Timeline bins'] < alpha
    assert not app.busy and app.radio.bins == 0
    picker.done = True
    wait(app)
    assert app.status == 'Clip ready' and not app.error


def test_failed_shortcut_shows_only_the_fixed_message(app, tmp_path, monkeypatch):
    from walkthrough.app import shell

    monkeypatch.setattr(shell, 'available', lambda: True)
    monkeypatch.setattr(shell, 'programs_folder', lambda: tmp_path)
    monkeypatch.setattr(shell, 'launch_target', lambda: ('pythonw.exe', '', tmp_path, 'icon'))
    monkeypatch.setattr(shell, '_write_link', broken)
    app.create_shortcut()
    assert app.shortcut_note == safety.MESSAGES['shortcut'] and SECRET not in app.shortcut_note
    assert 'shortcut' in details() and not any(tmp_path.glob('Walkthrough.lnk*'))
