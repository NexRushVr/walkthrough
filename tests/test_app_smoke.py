from pathlib import Path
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


def test_app_smoke(tmp_path, capsys, analysis):
    pytest.importorskip('imgui_bundle')
    from walkthrough.app.demo import make_result
    from walkthrough.app.main import App, _run_window
    from walkthrough.app.panels import TABS

    app = App(tmp_path, tmp_path)
    app.load(make_result(tmp_path))
    _run_window(app, smoke=True)
    assert [line for line in capsys.readouterr().out.splitlines() if 'rendered 3 frames' in line] == [
        f'{name}: rendered 3 frames' for name in TABS
    ]


def test_app_worker(tmp_path, analysis):
    pytest.importorskip('imgui_bundle')
    from walkthrough.app.main import App

    _, _, scratch, source, tool = analysis
    app = App(tmp_path / 'results', scratch)
    app.lhtool = tool
    app.start_recording(source)
    deadline = monotonic() + 30
    while app.busy and monotonic() < deadline:
        app.poll()
        sleep(.01)
    if app.busy:
        app.cancel.set()
        app.worker.join()
        pytest.fail('Analysis worker failed to return a result')
    assert not app.error, app.status
    assert app.fraction == 1
    assert app.result.index.is_file()
    assert len(app.data.body['devices']) == 2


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

    cli, _, scratch, source, tool = analysis
    result = cli.run_all(source, tmp_path / 'private', lhtool=tool, scratch_dir=scratch)
    before = {file.name: file.read_bytes() for file in result.out.iterdir()}
    monkeypatch.setattr(share, 'find_edge', lambda: None)
    exported = share.export(result, tmp_path / 'share', scratch)
    assert exported.png_count == 0 and 'Edge is unavailable' in exported.note
    assert {page.name for page in exported.out.iterdir()} == set(share.HTML)
    for page in exported.out.iterdir():
        text = page.read_text(encoding='utf-8')
        assert not anonymize.SERIAL.search(text)
        assert 'synthetic-room' not in text and 'TEST-RADIO-A' not in text
        assert 'Shared session' in text
    assert {file.name: file.read_bytes() for file in result.out.iterdir()} == before
