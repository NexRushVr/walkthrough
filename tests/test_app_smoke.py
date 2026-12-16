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
    _run_window(app, smoke=True)
    assert [line for line in capsys.readouterr().out.splitlines() if 'rendered 3 frames' in line] == [
        f'{name}: rendered 3 frames' for name in TABS
    ]
    assert app.status == 'Cancelled'
    assert wrapped == [pytest.approx(theme.WARN)] * 3


@pytest.mark.parametrize(('names', 'message'), [
    (['a.lhraw', 'b.lhraw'], 'Drop one bug-report zip, or one recording together with its roommap.json.'),
    (['unsupported.txt'], 'Select an .lhraw, .lhraw.gz or bug-report .zip.'),
])
def test_drop_pair_validation_runs_on_worker(tmp_path, analysis, monkeypatch, names, message):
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
    assert threads == ['walkthrough-worker']


@pytest.mark.parametrize('action', ['recording', 'demo', 'share'])
def test_app_rejects_reports_junction(tmp_path, analysis, monkeypatch, action):
    pytest.importorskip('imgui_bundle')
    from walkthrough.app.demo import make_result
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

        app.load(make_result(tmp_path))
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
    assert len(app.data.body['devices']) == 2
    if room_source == 'dropped':
        assert [base['position'] for base in app.data.room['bases'].values()] == [[.5, 2, 0]]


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


def test_progress_cancel_before_writing(tmp_path, analysis):
    cli, replay, scratch, source, tool = analysis
    seen = []

    def progress(stage, fraction):
        seen.append((stage, fraction))

    out = tmp_path / 'results'
    with pytest.raises(replay.RunCancelled):
        cli.run_all(source, out, False, progress, lambda: bool(seen and seen[-1][0] == 'Writing reports'),
                    lhtool=tool, scratch_dir=scratch)
    assert [stage for stage, _ in seen] == ['Opening recording', 'Replaying recording', 'Extracting tracking data',
                                           'Analyzing body roles', 'Analyzing wireless loss',
                                           'Analyzing base station coverage', 'Building 3D room', 'Writing reports']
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
