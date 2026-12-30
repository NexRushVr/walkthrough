"""Reopening the desktop report must reproduce every page, including private confirmations."""
import os
from threading import Event
import zipfile

import pytest

pytest.importorskip('imgui_bundle')

from fixtures.make_synthetic import DEVICES, replay_inputs
from test_app_safety import wait
from test_saved import published
from test_sessions import pack
from walkthrough import catalog, cli, extract, model_scale, replay, saved
from walkthrough.app import reopen, safety
from walkthrough.app.main import App


@pytest.fixture
def session(tmp_path, monkeypatch):
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))
    monkeypatch.setattr(replay, '_vrserver_running', lambda: False)
    source, tool = replay_inputs(tmp_path / 'input')
    app = App(tmp_path / 'reports', tmp_path / 'scratch')
    app.lhtool = tool
    return app, source


def opened(app, source):
    app.start_recording(source)
    wait(app)
    assert not app.error and app.result, app.status
    return published(app.result.out), app.data.cards, app.result.share_labels


def archive(source):
    path = pack(source.parent, source, source.with_name('roommap.json').read_bytes())
    with zipfile.ZipFile(path, 'a') as output:
        output.comment = b'original comment'
    return path


@pytest.mark.parametrize('zipped', [True, False])
@pytest.mark.parametrize('hidden', [True, False])
def test_reopen_uses_finished_pages(session, zipped, hidden, monkeypatch):
    app, source = session
    app.anonymize = hidden
    if zipped:
        source = archive(source)
    # Start with the old saved analysis only. The first native replay has additional duration checks.
    cli.run_all(source, source.parent / 'seed', hidden, lhtool=app.lhtool, scratch_dir=app.scratch)
    first = opened(app, source)
    checks = list(app.checks)
    original = app.result.out
    monkeypatch.setattr(cli, '_render_reports', lambda *a, **kw: pytest.fail('rendered twice'))
    monkeypatch.setattr(replay, 'run', lambda *a, **kw: pytest.fail('replayed twice'))
    assert opened(app, source) == first
    assert app.checks == checks
    assert app.result.out == original and len(list(app.reports.iterdir())) == 1
    entry, = saved.location().iterdir()
    assert {p.name for p in entry.iterdir()} == {*saved.ANALYSIS_FILES, saved._MANIFEST, saved._OWNER, 'answer.json'}
    assert saved.clear() and not any(saved.location().iterdir())
    assert published(original) == first[0]


def replace_same_size(path, old, new):
    stamp = path.stat()
    data = path.read_bytes()
    assert old in data and len(old) == len(new)
    path.write_bytes(data.replace(old, new))
    os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))


@pytest.mark.parametrize('change', [
    'recording', 'zip', 'room', 'driver', 'size', 'names', 'version', 'tool', 'build', 'options',
    'privacy', 'reflections', 'live log', 'rename', 'code', 'answer.json', 'index.html', 'timeline.json',
    'manifest.json', 'cache.npz', 'trace.jsonl', 'stdout.jsonl',
])
def test_changed_input_never_reuses_pages(session, monkeypatch, change):
    app, source = session
    if change == 'zip':
        source = archive(source)
    first = opened(app, source)
    if change == 'recording':
        replace_same_size(source, b'controller', b'Controller')
    elif change == 'zip':
        replace_same_size(source, b'original comment', b'modified comment')
    elif change == 'driver':
        path = source.with_suffix('.driver.jsonl.gz')
        replace_same_size(path, path.read_bytes(), bytes(path.stat().st_size))
    elif change == 'room':
        path = source.with_name('roommap.json')
        path.write_bytes(path.read_bytes() + b' ')
    elif change == 'size':
        monkeypatch.setattr(model_scale, 'read', lambda: {'lighthouse': b'{}'})
    elif change == 'names':
        from walkthrough.app.sessions import Sessions
        app.sessions = Sessions(source.parent / 'library')
        key = extract.sha256(source)
        entries = {key: {'confirmed_roles': {DEVICES[1]: 'left foot'}}}
        monkeypatch.setattr(catalog, 'read', lambda *_: entries)
    elif change == 'version':
        monkeypatch.setattr(safety, 'VERSION', '2.0')
    elif change == 'code':
        monkeypatch.setattr(reopen, 'build', lambda: 'same version, new viewer')
    elif change == 'tool':
        app.lhtool.write_bytes(app.lhtool.read_bytes() + b'\n')
    elif change == 'build':
        app.lhtool.with_name('VERSION.txt').write_text('1.2.3')
    elif change == 'options':
        monkeypatch.setattr(replay, 'FULL_OPTIONS', (*replay.FULL_OPTIONS, '--extra'))
    elif change == 'privacy':
        app.anonymize = True
    elif change == 'reflections':
        app.reflections = source.parent / 'reflection.json'
        app.reflections.write_bytes(b'{}')
    elif change == 'live log':
        path = replay._local_appdata() / 'openhouse' / 'logs' / 'openhouse.txt'
        path.parent.mkdir(parents=True)
        path.write_bytes(b'another log')
    elif change == 'rename':
        other = source.with_name('another.lhraw')
        other.write_bytes(source.read_bytes())
        source = other
    else:
        entry, = saved.location().iterdir()
        path = (app.result.out if change in cli.OUTPUT_FILES else entry) / change
        replace_same_size(path, path.read_bytes(), bytes(path.stat().st_size))
    rendered = []
    render = cli._render_reports
    changed = change in ('recording', 'zip')
    resume = Event()

    def observe(*a, **kw):
        if changed:
            assert resume.wait(30)
        rendered.append(True)
        return render(*a, **kw)

    monkeypatch.setattr(cli, '_render_reports', observe)
    if changed:
        app.start_recording(source)
        try:
            wait(app, lambda: app.preview_changed or not app.busy)
            assert app.preview_changed and app.preview is app.result is app.data is None
        finally:
            resume.set()
            wait(app)
        assert not app.error
    else:
        second = opened(app, source)
        if change in ('names', 'room', 'rename', 'privacy'):
            assert first[0] != second[0]
    assert rendered == [True]
    if change == 'zip':
        assert first[0] != published(app.result.out)
    assert not app.preview_changed


def test_change_during_render_cannot_poison_later_open(session, monkeypatch):
    app, source = session
    side = source.with_suffix('.driver.jsonl.gz')
    original = side.read_bytes()
    render = cli._render_reports

    def interrupted(*args, **kw):
        side.write_bytes(b'damaged')
        try:
            return render(*args, **kw)
        finally:
            side.write_bytes(original)

    with monkeypatch.context() as patch:
        patch.setattr(cli, '_render_reports', interrupted)
        damaged = opened(app, source)
    assert opened(app, source)[0]['loss_map.json'] != damaged[0]['loss_map.json']


@pytest.mark.parametrize('phase', ['cancel', 'cancel before poll', 'publish', 'failure'])
def test_preview_only_while_the_recording_is_being_checked(session, monkeypatch, phase):
    app, source = session
    _, cards, _ = opened(app, source)
    started, resume = Event(), Event()
    module, name = (replay, 'with_scales') if phase == 'publish' else (reopen, '_verify')
    real = getattr(module, name)

    def hold(*args):
        if phase != 'publish' or args[0].model_scale is not None:
            started.set()
            assert resume.wait(30)
        if phase == 'failure':
            raise replay.InputError(replay.INPUT_CHANGED)
        return real(*args)

    monkeypatch.setattr(module, name, hold)
    app.start_recording(source)
    try:
        assert started.wait(30)
        if phase != 'cancel before poll':
            app.poll()
        if phase.startswith('cancel'):
            app._cancel_job()
        app.poll()
        assert app.busy and app.data is app.result is None
        assert app.preview == (cards['Tracking'].headline if phase == 'failure' else None)
        assert not app.preview_changed
    finally:
        resume.set()
        wait(app)
    assert app.preview is None
    assert app.status == {'publish': 'Reports ready', 'failure': replay.INPUT_CHANGED}.get(phase, 'Cancelled')
    if phase == 'failure':
        assert app.error and app.result is app.data is None


@pytest.mark.parametrize('paired', [False, True])
def test_driver_log_arrives_during_verification(session, monkeypatch, paired):
    app, source = session
    loose = source.with_name('another.lhraw')
    loose.write_bytes(source.read_bytes())
    chosen = [loose, source.with_name('roommap.json')] if paired else loose
    opened(app, chosen)
    verify = reopen._verify

    def arrived(*args):
        loose.with_suffix('.driver.jsonl.gz').write_bytes(source.with_suffix('.driver.jsonl.gz').read_bytes())
        return verify(*args)

    monkeypatch.setattr(reopen, '_verify', arrived)
    app.start_recording(chosen)
    wait(app)
    assert app.error and app.status == replay.INPUT_CHANGED
    assert app.preview is app.data is app.result is None
