from dataclasses import replace
import json
import os
from pathlib import Path
from threading import current_thread
from time import monotonic, sleep

import pytest

from fixtures.make_synthetic import replay_inputs


@pytest.fixture
def analysis(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from walkthrough import cli, replay

    scratch = tmp_path / 'scratch'
    scratch.mkdir()
    monkeypatch.setenv('APPDATA', str(tmp_path / 'roaming'))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))
    monkeypatch.setattr(replay, '_vrserver_running', lambda: False)
    source, tool = replay_inputs(tmp_path / 'source')
    return cli, replay, scratch, source, tool


def wait_for_worker(app):
    deadline = monotonic() + 30
    while app.busy and monotonic() < deadline:
        app.poll()
        sleep(.01)
    if app.busy:
        app.cancel.set()
        app.worker.join()
        pytest.fail('Analysis worker failed to return a result')


def test_app_smoke(tmp_path, capsys, analysis, monkeypatch):
    pytest.importorskip('imgui_bundle')
    from imgui_bundle import imgui
    from walkthrough.app import theme
    from walkthrough.app.demo import make_result
    from walkthrough.app.main import App, _run_window
    from walkthrough.app.panels import TABS

    _, replay, _, _, _ = analysis
    app = App(tmp_path, tmp_path)
    app.load(replace(make_result(tmp_path), room_note=replay.SAVED_ROOM_NOTE))
    app.status = 'Cancelled'
    wrapped = []
    text_wrapped = imgui.text_wrapped

    def record_wrapped(text):
        if text == replay.SAVED_ROOM_NOTE:
            wrapped.append(tuple(imgui.get_style_color_vec4(imgui.Col_.text)))
        text_wrapped(text)

    monkeypatch.setattr(imgui, 'text_wrapped', record_wrapped)
    assert 'Live overlay' in TABS
    _run_window(app, smoke=True)
    assert [line for line in capsys.readouterr().out.splitlines() if 'rendered 3 frames' in line] == [
        f'{name}: rendered 3 frames' for name in TABS
    ]
    assert app.status == 'Cancelled'
    assert wrapped == [pytest.approx(theme.WARN)] * 3


def test_advanced_replay_speed_control(tmp_path, analysis, monkeypatch):
    pytest.importorskip('imgui_bundle')
    from imgui_bundle import imgui
    from walkthrough.app.main import App, _run_window

    settings = tmp_path / 'settings.json'
    app = App(tmp_path, tmp_path, settings=settings)
    header, combo = imgui.collapsing_header, imgui.combo
    rendered = []

    def expanded(label, *args, **kwargs):
        if label == 'Advanced':
            imgui.set_next_item_open(True)
        return header(label, *args, **kwargs)

    def select(label, current, items, *args):
        result = combo(label, current, items, *args)
        if label != 'Replay speed':
            return result
        rendered.append((current, items))
        return current != 2, 2

    monkeypatch.setattr(imgui, 'collapsing_header', expanded)
    monkeypatch.setattr(imgui, 'combo', select)
    _run_window(app, smoke=True)
    assert rendered[0] == (1, ['Background', 'Normal', 'Fast'])
    assert rendered[-1][0] == 2
    assert App(tmp_path, tmp_path, settings=settings).replay_priority == 'fast'


def test_report_schema_gate_for_app_overview_share_and_room(tmp_path, analysis, monkeypatch, demo_copy):
    pytest.importorskip('imgui_bundle')
    from walkthrough import findings, report, room3d
    from walkthrough.app import share
    from walkthrough.app.main import App
    from walkthrough.app.panels import PanelData

    cli, _, scratch, _, _ = analysis
    result = demo_copy(tmp_path / 'synthetic-report')
    app = App(tmp_path, scratch, anonymize=True)
    app.load(result)
    assert app.data and app.data.timelines
    assert all(json.loads(path.read_bytes())['schema_version'] == report.SCHEMA_VERSION
               for path in result.out.glob('*.json'))
    path = result.out / 'loss_map.json'
    radio = json.loads(path.read_bytes())
    del radio['schema_version']
    path.write_text(json.dumps(radio), encoding='utf-8')
    message = 'Incompatible Walkthrough report. Run the report again.'
    app.load(result)
    assert app.error and app.status == message and app.result is app.data is None
    monkeypatch.setattr(share, 'find_edge', lambda: pytest.fail('started export'))
    dest = tmp_path / 'destination'
    page = tmp_path / 'rebuilt.html'
    calls = [lambda: PanelData.load(result), lambda: findings.load_summary(result.out),
             lambda: room3d.run(tmp_path / 'cache.npz', page, analysis_dir=result.out)]
    for synthetic, anonymous in [(False, False), (False, True), (True, False)]:
        saved = replace(result, synthetic=synthetic, anonymized=anonymous)
        calls.append(lambda saved=saved: share.export(saved, dest, scratch))
    for call in calls:
        with pytest.raises(report.OldReport) as caught:
            call()
        assert str(caught.value) == cli.error_message(caught.value, True, sharing=True) == message
    assert not dest.exists() and not page.exists()


def test_mixed_report_set_rejects_stale_copies(tmp_path, analysis, demo_copy):
    pytest.importorskip('imgui_bundle')
    from walkthrough import findings, report
    from walkthrough.app import share

    result = demo_copy(tmp_path / 'synthetic-report')
    result.index.write_text('<p>No finding</p>', encoding='utf-8')
    with pytest.raises(report.OldReport):
        share.export(result, tmp_path / 'dest', tmp_path)
    (result.out / 'driver_log.json').write_text('{}', encoding='utf-8')
    with pytest.raises(report.OldReport):
        findings.load_summary(result.out)


@pytest.mark.parametrize(('names', 'message', 'paired'), [
    (['a.lhraw', 'b.lhraw'], 'Drop one bug-report zip, or one recording together with its roommap.json.', True),
    # No name here can be a recording: answered at once, without a worker and without closing an open report.
    (['unsupported.txt'], 'Select an .lhraw, .lhraw.gz or bug-report .zip.', False),
])
def test_drop_pair_validation_runs_on_worker(tmp_path, analysis, monkeypatch, names, message, paired):
    pytest.importorskip('imgui_bundle')
    glfw = pytest.importorskip('glfw')
    from walkthrough.app.main import App, _run_window

    _, replay, scratch, _, _ = analysis
    app = App(tmp_path / 'results', scratch)
    threads = []
    pair_dropped = replay.pair_dropped

    def record_pair(paths):
        threads.append(current_thread().name)
        return pair_dropped(paths)

    def exercise_drop(window, callback):
        callback(window, [str(tmp_path / name) for name in names])
        wait_for_worker(app)

    monkeypatch.setattr(replay, 'pair_dropped', record_pair)
    monkeypatch.setattr(glfw, 'set_drop_callback', exercise_drop)
    _run_window(app, smoke=True)
    assert (app.status, app.error) == (message, True)
    assert threads == (['walkthrough-worker'] if paired else [])


@pytest.mark.parametrize('action', ['recording', 'demo', 'share'])
def test_app_rejects_reports_junction(tmp_path, analysis, monkeypatch, action, demo_copy):
    pytest.importorskip('imgui_bundle')
    from walkthrough.app.main import App

    _, _, scratch, source, tool = analysis
    protected = tmp_path / 'local' / 'openhouse'
    protected.mkdir(parents=True)
    reports = tmp_path / 'reports'
    if os.name == 'nt':
        import _winapi

        _winapi.CreateJunction(str(protected), str(reports))
    else:
        reports.symlink_to(protected, target_is_directory=True)
    app = App(reports, scratch)
    app.lhtool = tool
    if action == 'recording':
        app.start_recording(source)
    elif action == 'demo':
        app.start_demo()
    else:
        from walkthrough.app import share

        app.load(demo_copy(tmp_path / 'synthetic-report'))
        monkeypatch.setattr(share, 'find_edge', lambda: None)
        app._start_share(tmp_path / 'shared')

    wait_for_worker(app)
    assert not list(protected.iterdir())
    assert not (tmp_path / 'shared').exists()
    assert (app.status, app.error) == ('Choose a scratch folder outside the live openhouse and SteamVR data folders.',
                                      True)


def test_picker_starts_in_bug_reports(tmp_path, monkeypatch, analysis):
    from walkthrough.app.main import App

    _, _, scratch, _, _ = analysis
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path))
    app = App(tmp_path / 'results', scratch)
    selected = []
    monkeypatch.setattr(app, '_pick_file', lambda title, folder, filters, action: selected.append(folder))

    app.pick_recording()
    app.recordings.mkdir(parents=True)
    app.pick_recording()
    bug_reports = tmp_path / 'Documents' / 'openhouse reports'
    bug_reports.mkdir(parents=True)
    app.pick_recording()

    assert app.bug_reports == bug_reports
    assert selected == [tmp_path, app.recordings, bug_reports]


@pytest.mark.parametrize('room_source', ['adjacent', 'dropped', 'saved'])
def test_app_worker(tmp_path, analysis, room_source):
    pytest.importorskip('imgui_bundle')
    from walkthrough.app.main import App

    _, replay, scratch, source, tool = analysis
    room = source.with_name('roommap.json')
    note = None
    if room_source == 'dropped':
        explicit = tmp_path / 'roommap.json'
        dropped_room = json.loads(room.read_bytes())
        station = dropped_room['rooms'][0]['bases'][0]
        station['pose']['position'] = [.5, 2, 0]
        explicit.write_text(json.dumps(dropped_room), encoding='utf-8')
        source = [str(source), str(explicit)]
    elif room_source == 'saved':
        standalone = tmp_path / source.name
        standalone.write_bytes(source.read_bytes())
        source = standalone
        saved = tmp_path / 'roaming' / 'lh' / 'roommap.json'
        saved.parent.mkdir(parents=True)
        saved.write_bytes(room.read_bytes())
        note = replay.SAVED_ROOM_NOTE

    app = App(tmp_path / 'results', scratch)
    app.lhtool = tool
    app.start_recording([str(source)] if room_source == 'adjacent' else source)
    wait_for_worker(app)
    assert not app.error, app.status
    assert app.status == (note or 'Reports ready')
    assert app.fraction == 1
    assert app.result.index.is_file()
    assert any('Recording duration' in check for check in app.checks)
    assert any('GB free' in check for check in app.checks)
    assert any({'adjacent': 'beside', 'dropped': 'selected with', 'saved': 'Warning!'}[room_source]
               in check for check in app.checks)
    assert app.data.summary
    assert len(app.data.body['devices']) == 2
    if room_source == 'dropped':
        assert [base['position'] for base in app.data.room['bases'].values()] == [[.5, 2, 0]]


def test_failed_load_clears_previous_report(tmp_path, analysis):
    pytest.importorskip('imgui_bundle')
    from walkthrough.app.main import App

    _, _, scratch, source, tool = analysis
    app = App(tmp_path / 'results', scratch)
    app.lhtool = tool
    app.start_recording(source)
    wait_for_worker(app)
    assert app.data.summary and app.result.index.is_file()
    app.shared_path = tmp_path / 'previous'
    app.start_recording(tmp_path / 'missing.zip')
    wait_for_worker(app)
    assert app.error and 'not found' in app.status
    assert app.result is app.data is app.shared_path is None
    assert not any('Recording duration' in check for check in app.checks)


def test_anonymous_app_messages(tmp_path, analysis, capsys, monkeypatch):
    pytest.importorskip('imgui_bundle')
    pytest.importorskip('websocket')
    from walkthrough.app import share
    from walkthrough.app.main import App

    secret = 'PrivateName-LHR-ABCDEF01'
    private = tmp_path / secret
    source, tool = replay_inputs(private)
    app = App(private / 'reports', private / 'scratch', anonymize=True)
    app.lhtool = tool
    app.start_recording(source)
    wait_for_worker(app)
    assert not app.error and app.data.body['recording'] == 'Shared session'
    assert any('Recording duration' in check for check in app.checks)
    assert str(tmp_path) not in ' '.join(app.checks)
    assert not app.data.timelines['Tracker 2'][1].size
    assert all(not row.target.startswith('loss_map') for row, _, _ in app.data.summary)
    monkeypatch.setattr(share, 'find_edge', lambda: tool)

    def fail(*args):
        raise OSError(secret)

    monkeypatch.setattr(share, '_render_pngs', fail)
    app._start_share(private / 'share')
    wait_for_worker(app)
    assert 'PNG' in app.status and secret not in app.status
    assert app.shared_path.is_dir()
    monkeypatch.setattr(share, 'export', fail)
    app._start_share(private)
    wait_for_worker(app)
    assert app.error and secret not in app.status and app.result is not None
    app.open_folder(private / 'missing')
    assert app.error and secret not in app.status
    app.reflections = private / secret
    app.start_recording(source)
    wait_for_worker(app)
    assert app.error and secret not in app.status and app.data is None
    console = capsys.readouterr()
    assert str(tmp_path) not in console.out + console.err


def test_cancel_replay_subprocess(tmp_path, analysis):
    cli, replay, scratch, source, _ = analysis
    marker = tmp_path / 'started'
    tool = tmp_path / 'slow.py'
    tool.write_text(f'from pathlib import Path\nfrom time import sleep\nPath({str(marker)!r}).touch()\nsleep(30)\n',
                    encoding='utf-8')
    out = tmp_path / 'results'
    start = monotonic()
    with pytest.raises(replay.RunCancelled):
        cli.run_all(source, out, False, cancel=marker.exists, lhtool=tool, scratch_dir=scratch)
    assert monotonic() - start < 15
    assert marker.is_file() and not out.exists() and not list(scratch.iterdir())


def test_desktop_evidence_link(tmp_path, analysis, monkeypatch):
    pytest.importorskip('websocket')
    from walkthrough.app import share
    from walkthrough.app.main import App

    cli, _, scratch, _, _ = analysis
    app = App(tmp_path, scratch)
    app.result = cli.RunResult(tmp_path, tmp_path / 'index.html', None)
    opened = []
    monkeypatch.setattr(share, 'find_edge', lambda: tmp_path / 'example.exe')
    monkeypatch.setattr(share.subprocess, 'Popen', lambda args, **kwargs: opened.append(args[-1]))
    app.open_report('driver_log.html#replay-loss-0')
    assert opened == [(tmp_path / 'driver_log.html').as_uri() + '#replay-loss-0']


def test_progress_cancel_before_writing(tmp_path, analysis):
    cli, replay, scratch, source, tool = analysis
    seen = []

    def progress(stage, fraction):
        seen.append((stage, fraction))

    out = tmp_path / 'results'
    with pytest.raises(replay.RunCancelled):
        cli.run_all(source, out, False, progress, lambda: bool(seen and seen[-1][0] == 'Writing reports'),
                    lhtool=tool, scratch_dir=scratch)
    stages = [stage for stage, _ in seen]
    assert stages[0] == 'Opening recording'
    assert stages[stages.index('Replaying recording (normal speed)'):] == [
        'Replaying recording (normal speed)', 'Extracting tracking data', 'Analyzing body roles', 'Analyzing wireless loss',
        'Checking laser planes and driver events', 'Analyzing base station coverage', 'Building 3D room',
        'Summarizing symptoms', 'Writing reports']
    assert sorted({fraction for _, fraction in seen}) == [fraction for _, fraction in seen]
    assert not out.exists() and not list(scratch.iterdir())


def test_share_when_edge_missing(tmp_path, monkeypatch, analysis):
    pytest.importorskip('websocket')
    from walkthrough import anonymize
    from walkthrough.app import share

    cli, replay, scratch, source, tool = analysis
    result = replace(cli.run_all(source, tmp_path / 'private', lhtool=tool, scratch_dir=scratch),
                     room_note=replay.SAVED_ROOM_NOTE)
    before = {file.name: file.read_bytes() for file in result.out.iterdir()}
    monkeypatch.setattr(share, 'find_edge', lambda: None)
    exported = share.export(result, tmp_path / 'share', scratch)
    assert exported.png_count == 0 and 'Edge is unavailable' in exported.note
    assert {page.name for page in exported.out.iterdir()} == set(share.HTML)
    assert result.room_note in (exported.out / 'index.html').read_text(encoding='utf-8')
    for page in exported.out.iterdir():
        text = page.read_text(encoding='utf-8')
        assert not anonymize.SERIAL.search(text)
        assert 'synthetic-room' not in text and 'TEST-RADIO-A' not in text
        assert 'Shared session' in text
    assert {file.name: file.read_bytes() for file in result.out.iterdir()} == before


def test_share_rebuilds_a_copied_page_with_serials(tmp_path, monkeypatch, analysis):
    pytest.importorskip('websocket')
    from walkthrough import anonymize
    from walkthrough.app import share

    cli, replay, scratch, source, tool = analysis
    plain = cli.run_all(source, tmp_path / 'plain', lhtool=tool, scratch_dir=scratch)
    hidden = cli.run_all(source, tmp_path / 'hidden', True, lhtool=tool, scratch_dir=scratch)
    assert hidden.anonymized and anonymize.SERIAL.search((plain.out / 'body_roles.html').read_text(encoding='utf-8'))
    # A normal page copied into an anonymized report must not reach the bundle.
    (hidden.out / 'body_roles.html').write_bytes((plain.out / 'body_roles.html').read_bytes())
    monkeypatch.setattr(share, 'find_edge', lambda: None)
    exported = share.export(hidden, tmp_path / 'share', scratch)
    for page in exported.out.iterdir():
        assert not anonymize.SERIAL.search(page.read_text(encoding='utf-8')), page.name


def test_share_rebuilds_pages_so_a_copied_page_cannot_leak_the_recording_name(tmp_path, monkeypatch, analysis):
    pytest.importorskip('websocket')
    from walkthrough.app import share

    cli, replay, scratch, source, tool = analysis
    plain = cli.run_all(source, tmp_path / 'plain', lhtool=tool, scratch_dir=scratch)
    hidden = cli.run_all(source, tmp_path / 'hidden', True, lhtool=tool, scratch_dir=scratch)
    name = 'synthetic-room'
    assert name in (plain.out / 'light_planes.html').read_text(encoding='utf-8')
    # A normal page with no serials but the real recording name, copied into an anonymized report.
    (hidden.out / 'light_planes.html').write_bytes((plain.out / 'light_planes.html').read_bytes())
    monkeypatch.setattr(share, 'find_edge', lambda: None)
    exported = share.export(hidden, tmp_path / 'share', scratch)
    for page in exported.out.iterdir():
        text = page.read_text(encoding='utf-8')
        assert name not in text and 'Shared session' in text, page.name


def test_anonymizing_twice_changes_nothing(tmp_path, analysis):
    import shutil
    from walkthrough import anonymize

    cli, replay, scratch, source, tool = analysis
    hidden = cli.run_all(source, tmp_path / 'hidden', True, lhtool=tool, scratch_dir=scratch)
    again = tmp_path / 'again'
    shutil.copytree(hidden.out, again)
    anonymize.apply(again, {}, shared_recording='Shared session')
    for path in hidden.out.glob('*.json'):
        first, second = (json.loads(p.read_bytes()) for p in (path, again / path.name))
        first['recording'] = second['recording']
        for field in ('inputs', 'driver_sidecar', 'receiver_log'):
            first.pop(field, None)
        assert first == second, path.name


def test_share_refuses_report_files_from_different_sessions(tmp_path, monkeypatch, analysis, demo_copy):
    pytest.importorskip('websocket')
    from walkthrough.app import share
    from walkthrough.report import OldReport

    cli, replay, scratch, source, tool = analysis

    one = cli.run_all(source, tmp_path / 'one', True, lhtool=tool, scratch_dir=scratch)
    demo = demo_copy(tmp_path / 'demo' / 'synthetic-report')
    monkeypatch.setattr(share, 'find_edge', lambda: None)
    body = one.out / 'body_roles.json'
    original = body.read_bytes()
    # A file from another session (the demo), then the same file with only its session id changed.
    body.write_bytes((demo.out / 'body_roles.json').read_bytes())
    with pytest.raises(OldReport, match='different sessions'):
        share.export(one, tmp_path / 'share', scratch)
    data = json.loads(original)
    data['session_id'] = '0' * 16
    body.write_text(json.dumps(data), encoding='utf-8')
    with pytest.raises(OldReport, match='different sessions'):
        share.export(one, tmp_path / 'share', scratch)


def test_closed_edge_views_are_removed(tmp_path, monkeypatch):
    pytest.importorskip('websocket')
    from walkthrough.app import share

    launched = []
    monkeypatch.setattr(share, 'find_edge', lambda: tmp_path / 'example.exe')
    monkeypatch.setattr(share.subprocess, 'Popen', lambda args, **kwargs: launched.append(args))
    scratch = tmp_path / 'scratch'
    scratch.mkdir()
    page = tmp_path / 'index.html'
    page.write_text('<p>page</p>', encoding='utf-8')
    share.open_page(page, scratch)
    profile = Path(launched[0][1].split('=', 1)[1])
    assert '--disable-features=msEdgeStartupBoost' in launched[0]  # else Edge can add itself to the autostart
    (profile / 'Default').mkdir()
    (profile / 'Default' / 'Preferences').write_text('{}', encoding='utf-8')
    (profile / 'lockfile').write_bytes(b'')  # what Edge keeps while the window is open
    share.close_views(settle=0)
    assert (profile / 'Default' / 'Preferences').is_file()  # still in use: left alone
    (profile / 'lockfile').unlink()  # Edge closed
    share.close_views(settle=0)
    assert not profile.exists() and not list(scratch.iterdir())


def _edge_view(tmp_path, monkeypatch, process=None):
    """Open one stand-in Edge view and return (share module, its profile folder)."""
    pytest.importorskip('websocket')
    from walkthrough.app import share

    launched = []
    monkeypatch.setattr(share, '_views', [])
    monkeypatch.setattr(share, 'find_edge', lambda: tmp_path / 'example.exe')
    monkeypatch.setattr(share.subprocess, 'Popen', lambda args, **kwargs: launched.append(args) or process)
    monkeypatch.setattr(share, 'close_views_in_background', lambda: None, raising=False)
    scratch = tmp_path / 'scratch'
    scratch.mkdir(exist_ok=True)
    page = tmp_path / 'index.html'
    page.write_text('<p>page</p>', encoding='utf-8')
    share.open_page(page, scratch)
    return share, Path(launched[-1][1].split('=', 1)[1])


@pytest.mark.skipif(os.name != 'nt', reason='junctions are Windows only')
def test_edge_view_replaced_by_a_junction_is_left_alone(tmp_path, monkeypatch):
    import _winapi

    share, profile = _edge_view(tmp_path, monkeypatch)
    outside = tmp_path / 'outside'
    outside.mkdir()
    (outside / 'keep.txt').write_text('kept', encoding='utf-8')
    profile.rename(tmp_path / 'moved-profile')
    _winapi.CreateJunction(str(outside), str(profile))
    share.close_views(settle=0)
    assert (outside / 'keep.txt').read_text(encoding='utf-8') == 'kept'
    assert os.path.lexists(profile)  # the junction itself was not removed either
    assert not share._views  # a replacement is not ours: never retried
    os.rmdir(profile)  # the junction itself, for tmp cleanup


def test_edge_view_still_running_or_fresh_is_kept(tmp_path, monkeypatch):
    from types import SimpleNamespace

    running = SimpleNamespace(poll=lambda: None)
    share, profile = _edge_view(tmp_path, monkeypatch, process=running)
    share.close_views(settle=0)
    assert profile.is_dir()  # Edge still runs, even without a lockfile yet
    running.poll = lambda: 0
    share.close_views()  # the grace period applies at every sweep, shutdown included
    assert profile.is_dir()
    share.close_views(settle=0)
    assert not profile.exists()


def test_app_shutdown_keeps_the_grace_period(tmp_path, monkeypatch):
    from walkthrough.app.main import App

    share, profile = _edge_view(tmp_path, monkeypatch)
    App(tmp_path, tmp_path / 'scratch').shutdown()
    assert profile.is_dir()


def test_edge_view_cleanup_runs_off_the_ui_thread(tmp_path, monkeypatch):
    import threading

    pytest.importorskip('websocket')
    from walkthrough.app import share

    threads, done = [], threading.Event()
    monkeypatch.setattr(share, 'close_views', lambda *args, **kwargs: threads.append(threading.current_thread())
                        or done.set())
    monkeypatch.setattr(share, 'find_edge', lambda: tmp_path / 'example.exe')
    monkeypatch.setattr(share.subprocess, 'Popen', lambda args, **kwargs: None)
    monkeypatch.setattr(share, '_views', [])
    page = tmp_path / 'index.html'
    page.write_text('<p>page</p>', encoding='utf-8')
    share.open_page(page, tmp_path)
    assert done.wait(10) and threads[0] is not threading.main_thread()
