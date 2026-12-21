"""A cache hit replaces replay and decode, never page generation or validation of a cut."""

import json
import os
from pathlib import Path

import pytest

from fixtures.make_synthetic import replay_inputs
from test_safe_tree import links
from walkthrough import cli, extract, replay, saved


@pytest.fixture
def session(tmp_path, monkeypatch):
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'private'))
    monkeypatch.setenv('APPDATA', str(tmp_path / 'roaming'))
    monkeypatch.setattr(replay, '_vrserver_running', lambda: False)
    source, tool = replay_inputs(tmp_path / 'source')
    return source, tool


@pytest.mark.parametrize('mode', ['fresh', 'no cache', 'upgrade'])
def test_decoded_recording_hash(session, tmp_path, monkeypatch, mode):
    from walkthrough import analysis

    source, tool = session
    if mode == 'upgrade':
        run = analysis.analyze(source, tmp_path, tool, lambda *_: None, None, None, need_arrays=False)
        run.save(None)
        monkeypatch.setattr(replay, 'run', lambda *a, **kw: pytest.fail('unexpected replay'))
    build = extract.build

    def swap(path, result, cancel, decoded=None):
        data = decoded() if decoded else extract.decode(path, cancel)
        original, info = path.read_bytes(), path.stat()
        try:
            path.write_bytes(original.replace(b'controller', b'Controller'))
            return build(path, result, cancel, lambda: data)
        finally:
            path.write_bytes(original)
            os.utime(path, ns=(info.st_atime_ns, info.st_mtime_ns))

    monkeypatch.setattr(extract, 'build', swap)
    out = tmp_path / 'report'
    with pytest.raises(replay.InputError, match='changed'):
        cli.run_all(source, out, lhtool=tool, scratch_dir=tmp_path, no_cache=mode == 'no cache')
    assert not out.exists()


def published(out):
    assert {path.name for path in out.iterdir()} == set(cli.OUTPUT_FILES)
    return {name: (out / name).read_bytes() for name in cli.OUTPUT_FILES}


@pytest.mark.parametrize('anonymous', [False, True])
def test_restore_rebuilds_all_pages(session, tmp_path, monkeypatch, capsys, anonymous):
    source, tool = session
    options = dict(lhtool=tool, anonymize=anonymous, scratch_dir=tmp_path)
    cli.run_all(source, tmp_path / 'original', **options)
    expected = published(tmp_path / 'original')
    cli.run_all(source, tmp_path / 'fresh', pre_roll=4, post_roll=6, no_cache=True, **options)
    changed = published(tmp_path / 'fresh')
    assert changed['timeline.json'] != expected['timeline.json']

    def unexpected(*args, **kwargs):
        pytest.fail('A hit must skip the duration scan, decoder and replay')

    for module, name in [(replay, 'run'), (replay, 'capture_duration'), (extract, 'decode')]:
        monkeypatch.setattr(module, name, unexpected)
    stages = []
    monkeypatch.setenv('LH_SOLVER_THREADS', '3')
    cli.run_all(source, tmp_path / 'restored', on_progress=lambda label, _: stages.append(label),
                replay_priority='fast', **options)
    assert 'Using saved analysis' in stages
    assert published(tmp_path / 'restored') == expected
    cli.run_all(source, tmp_path / 'edited', pre_roll=4, post_roll=6, **options)
    assert published(tmp_path / 'edited') == changed
    entry, = saved.location().iterdir()
    identity, _ = json.loads((entry / 'manifest.json').read_bytes())
    output = capsys.readouterr()
    for secret in (identity, entry.name, str(saved.location())):
        assert secret not in output.out + output.err
        assert all(secret.encode() not in data for data in expected.values())


@pytest.mark.parametrize('change', ['room', 'tool', 'build', 'recording', 'schema', 'version', 'privacy',
                                    'options', 'manifest.json', 'cache.npz', 'trace.jsonl', 'stdout.jsonl', 'roommap.json'])
def test_changed_inputs_or_bad_entry_replay(session, tmp_path, monkeypatch, change):
    from walkthrough import report

    source, tool = session
    cli.run_all(source, tmp_path / 'first', lhtool=tool, scratch_dir=tmp_path)
    entry, = saved.location().iterdir()
    if change == 'room':
        room = source.with_name('roommap.json')
        room.write_bytes(room.read_bytes() + b' ')
    elif change == 'tool':
        tool.write_bytes(tool.read_bytes() + b'\n')
    elif change == 'build':
        tool.with_name('VERSION.txt').write_text('1.0.0')
    elif change == 'recording':
        source.write_bytes(source.read_bytes() + b' ')
    elif change == 'schema':
        monkeypatch.setattr(report, 'SCHEMA_VERSION', report.SCHEMA_VERSION + 1)
    elif change == 'version':
        monkeypatch.setattr(saved, 'ANALYSIS_VERSION', saved.ANALYSIS_VERSION + 1)
    elif change == 'options':
        monkeypatch.setattr(replay, 'FULL_OPTIONS', ('--smoothing', '0.1'))
    elif change != 'privacy':
        (entry / change).write_bytes(b'broken')

    def fresh(*args):
        raise replay.RunCancelled('miss')

    monkeypatch.setattr(replay, 'measure', fresh)
    with pytest.raises(replay.RunCancelled, match='miss'):
        cli.run_all(source, tmp_path / 'second', change == 'privacy', lhtool=tool, scratch_dir=tmp_path)


def payload(tmp_path):
    for name in saved.REPLAY_FILES:
        (tmp_path / name).write_bytes(b'x' * 500)
    return saved.key(1)


@pytest.mark.parametrize('operation', ['clear', 'prune'])
@pytest.mark.parametrize('foreign', ['unrelated', 'extra', 'unmarked', 'malformed', 'unknown', 'wrong-key'])
def test_only_remove_owned_entries(session, tmp_path, operation, foreign):
    root = saved.location()
    identity = payload(tmp_path)
    saved.save(root, identity, tmp_path, saved.REPLAY_FILES)
    entry, = root.iterdir()
    manifest = entry / 'manifest.json'
    if foreign == 'unrelated':
        entry = root / ('a' * 20 + '-12345678')
        entry.mkdir()
        (entry / 'keep.txt').write_bytes(b'keep')
    elif foreign == 'extra':
        (entry / 'index.html').write_bytes(b'published')
    elif foreign == 'unmarked':
        for path in entry.iterdir():
            if path.name not in (*saved.REPLAY_FILES, 'manifest.json'):
                path.unlink()
    elif foreign == 'malformed':
        manifest.write_text('[]')
    else:
        key, digests = json.loads(manifest.read_bytes())
        if foreign == 'unknown':
            (entry / 'trace.jsonl').rename(entry / 'keep.txt')
            digests['keep.txt'] = digests.pop('trace.jsonl')
        else:
            key = saved.key(2)
        manifest.write_bytes(saved._manifest(key, digests))
    if foreign in ('malformed', 'unknown', 'wrong-key'):
        # A matching stamp cannot authorize an unknown format or a different key.
        (entry / saved._OWNER).write_bytes(saved._marker(entry.name, manifest.read_bytes()))
    before = {p.name: p.read_bytes() for p in entry.iterdir()}
    if operation == 'clear':
        saved.clear()
    else:
        with saved._directory(root):
            saved._prune(root, 1)
    assert entry.is_dir() and {p.name: p.read_bytes() for p in entry.iterdir()} == before


def test_failed_candidate_released(session, tmp_path):
    root = saved.location()
    identity = payload(tmp_path)
    saved.save(root, identity, tmp_path, saved.REPLAY_FILES)
    entry, = root.iterdir()
    (entry / 'trace.jsonl').write_bytes(b'bad')
    from walkthrough.safe_tree import TemporaryFolder

    with TemporaryFolder(dir=tmp_path) as work:
        scratch = Path(work)
        assert not saved.restore(root, identity, saved.REPLAY_FILES, scratch)
        assert not list(scratch.iterdir())


def test_dedupe_concurrent_writers(session, tmp_path, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    root = saved.location()
    identity = payload(tmp_path)
    barrier = Barrier(2, timeout=10)
    copy = saved._copy

    def together(*args):
        data = copy(*args)
        barrier.wait()
        return data

    with monkeypatch.context() as patch:
        patch.setattr(saved, '_copy', together)
        with ThreadPoolExecutor(2) as pool:
            jobs = [pool.submit(saved.save, root, identity, tmp_path, saved.REPLAY_FILES) for _ in range(2)]
            for job in jobs:
                job.result()
    assert len(list(root.iterdir())) == 1
    assert saved.restore(root, identity, saved.REPLAY_FILES, tmp_path)


@pytest.mark.parametrize('foreign', [True, False])
def test_interrupted_write_only_cleans_its_files(session, tmp_path, monkeypatch, foreign):
    root = saved.location()
    identity = payload(tmp_path)

    def interrupt(reader, writer, *args):
        writer.write(b'partial')
        if foreign:
            Path(writer.name).with_name('keep.txt').write_bytes(b'keep')
        raise replay.RunCancelled()

    monkeypatch.setattr(replay, '_copy', interrupt)
    with pytest.raises(replay.RunCancelled):
        saved.save(root, identity, tmp_path, saved.REPLAY_FILES)
    if foreign:
        entry, = root.iterdir()
        assert not saved.clear()
        assert (entry / 'keep.txt').read_bytes() == b'keep'
    else:
        assert not list(root.iterdir())


def test_late_addition_stops_clear(session, tmp_path, monkeypatch):
    root = saved.location()
    identity = payload(tmp_path)
    saved.save(root, identity, tmp_path, saved.REPLAY_FILES)
    entry, = root.iterdir()
    remove = saved.safe_tree.remove_files

    def insert(path, *args):
        (path / 'keep.txt').write_bytes(b'keep')
        return remove(path, *args)

    monkeypatch.setattr(saved.safe_tree, 'remove_files', insert)
    assert not saved.clear()
    assert (entry / 'keep.txt').read_bytes() == b'keep'
    assert (entry / 'trace.jsonl').read_bytes() == b'x' * 500


def test_cap_clear_and_foreign_files(session, tmp_path, monkeypatch):
    payload(tmp_path)
    root = saved.location()
    names = saved.REPLAY_FILES
    saved.save(root, saved.key(1), tmp_path, names)
    first, = root.iterdir()
    os.utime(first, (1, 1))
    (root / 'unrelated.txt').write_text('keep')
    monkeypatch.setattr(saved, 'MAX_BYTES', 2500)
    saved.save(root, saved.key(2), tmp_path, names)
    assert not first.exists()
    assert saved.restore(root, saved.key(2), names, tmp_path)
    saved.save(root, saved.key(3), tmp_path, ['unknown'])
    assert saved.clear()
    assert [p.name for p in root.iterdir()] == ['unrelated.txt']


def test_links_are_never_read_or_pruned(session, tmp_path):
    root = saved.location()
    source, _ = session
    identity = payload(tmp_path)
    saved.save(root, identity, tmp_path, saved.REPLAY_FILES)
    entry, = root.iterdir()
    path = entry / 'trace.jsonl'
    path.unlink()
    path.hardlink_to(source)
    original = source.read_bytes()
    assert saved.restore(root, identity, saved.REPLAY_FILES, tmp_path) is None
    assert not saved.clear()
    assert source.read_bytes() == original


@pytest.mark.parametrize('level', ['parent', 'root', 'entry', 'child'])
def test_never_descend_into_a_link(session, tmp_path, links, level):
    root = saved.location()
    identity = payload(tmp_path)
    entry = root / (identity[:20] + '-12345678')
    target = dict(parent=root.parent, root=root, entry=entry, child=entry / 'unexpected')[level]
    target.parent.mkdir(parents=True)
    outside = tmp_path / 'outside'
    outside.mkdir()
    sentinel = outside / 'unrelated'
    sentinel.write_bytes(b'keep')
    links(outside, target, 'junction' if os.name == 'nt' else 'symlink')
    assert saved.restore(root, identity, saved.REPLAY_FILES, tmp_path) is None
    saved.save(root, identity, tmp_path, saved.REPLAY_FILES)
    assert not saved.clear()
    assert list(outside.iterdir()) == [sentinel] and sentinel.read_bytes() == b'keep'


def test_demo_regenerates_identical_pages(tmp_path, monkeypatch):
    from walkthrough import demo

    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'private'))
    demo.run(tmp_path / 'first', scratch_dir=tmp_path)
    monkeypatch.setattr(demo, '_make_inputs', lambda *_: pytest.fail('regenerated demo'))
    demo.run(tmp_path / 'again', scratch_dir=tmp_path)
    assert published(tmp_path / 'again') == published(tmp_path / 'first')


def test_never_save_inside_output(session, tmp_path, monkeypatch):
    source, tool = session
    out = tmp_path / 'out'
    monkeypatch.setenv('LOCALAPPDATA', str(out / 'private'))
    with pytest.raises(replay.InputError, match='private'):
        cli.run_all(source, out, True, lhtool=tool, scratch_dir=tmp_path)
    assert not out.exists()


@pytest.mark.parametrize('mode', ['run', 'demo', 'trim', 'desktop', 'mcp'])
@pytest.mark.parametrize('below', [True, False])
def test_refuse_overlapping_outputs_without_cache(session, tmp_path, mode, below):
    from types import SimpleNamespace
    from walkthrough import demo, trim
    from walkthrough.app.output import staged_output

    source, tool = session
    root = saved.location()
    out = root / 'export' if below else root.parent
    if mode == 'mcp':
        pytest.importorskip('mcp.server.mcpserver')
        from walkthrough.mcp_server import Paths

    with pytest.raises(replay.InputError, match='private'):
        if mode == 'run':
            cli.run_all(source, out, True, lhtool=tool, no_cache=True)
        elif mode == 'demo':
            demo.run(out, no_cache=True)
        elif mode == 'trim':
            trim.trim(source, out, active_only=True, lhtool=tool, no_cache=True)
        elif mode == 'desktop':
            with staged_output(out, None) as stage:
                stage.mkdir()
        else:
            Paths(SimpleNamespace(output_root=out, root=[], lhtool=None, no_cache=True))
    assert not out.exists()


@pytest.mark.parametrize('marker', ['index.html', 'body_roles.json', 'compare.html', 'radio_history.html',
                                     'active-001.zip', 'overlay-camera.json'])
def test_store_refuses_existing_export_ancestor(session, tmp_path, monkeypatch, marker):
    source, tool = session
    out = tmp_path / 'published'
    out.mkdir()
    (out / marker).write_bytes(b'keep')
    monkeypatch.setenv('LOCALAPPDATA', str(out / 'nested'))
    cli.run_all(source, tmp_path / 'elsewhere', lhtool=tool)
    assert list(out.iterdir()) == [out / marker]


@pytest.mark.parametrize('flag', ['--anonymize', '--no-cache'])
def test_compare_bypasses_private_reuse(session, tmp_path, flag):
    from fixtures.make_synthetic import DEVICES

    source, tool = session
    out = tmp_path / 'comparison'
    assert cli.main(['compare', str(source), str(source), '--lhtool', str(tool), '--out', str(out),
                     '--map', f'A:{DEVICES[0]}=B:{DEVICES[0]}', flag]) == 0
    assert json.loads((out / 'compare.json').read_bytes())['pairs']
    assert not saved.location().exists()


def test_no_cache_and_renamed_input(session, tmp_path, monkeypatch):
    source, tool = session
    other = source.with_name('renamed.lhraw')
    other.write_bytes(source.read_bytes())
    args = ['run', str(other), '--lhtool', str(tool), '--out', str(tmp_path / 'fresh'), '--no-cache']
    assert cli.main(args) == 0
    assert not saved.location().exists()
    cli.run_all(source, tmp_path / 'original', lhtool=tool, scratch_dir=tmp_path)
    monkeypatch.setattr(replay, 'run', lambda *a, **kw: pytest.fail('unnecessary replay'))
    cli.run_all(other, tmp_path / 'again', lhtool=tool, scratch_dir=tmp_path)
    assert published(tmp_path / 'fresh') == published(tmp_path / 'again')


def test_desktop_reuse_bypass_and_clear(session, tmp_path, monkeypatch):
    pytest.importorskip('imgui_bundle')
    from walkthrough.app.main import App
    from test_app_smoke import wait_for_worker

    source, tool = session
    app = App(tmp_path / 'reports', tmp_path / 'scratch')
    app.lhtool = tool
    run, calls = replay.run, []

    def counted(*args, **kwargs):
        calls.append(kwargs['replay_priority'])
        return run(*args, **kwargs)

    monkeypatch.setattr(replay, 'run', counted)
    for use, priority, expected in [(True, 'fast', 1), (True, 'normal', 1), (False, 'background', 2)]:
        app.choose_use_saved(use)
        app.choose_replay_priority(priority)
        app.start_recording(source)
        wait_for_worker(app)
        assert not app.error and len(calls) == expected
    assert calls == ['fast', 'background']
    result = app.result
    assert any(saved.location().iterdir())
    app.clear_analyses()
    wait_for_worker(app)
    assert not app.error and not any(saved.location().iterdir())
    assert app.result is result and result.index.is_file() and source.is_file()


def test_video_cuts_share_one_unsmoothed_calibration_window(session, tmp_path, monkeypatch):
    source, tool = session
    calls = []
    run = replay._run_session

    def counted(command, *args):
        calls.append(command[command.index('--smoothing') + 1:])
        return run(command, *args)

    monkeypatch.setattr(replay, '_run_session', counted)
    cli.run_all(source, tmp_path / 'report', lhtool=tool, scratch_dir=tmp_path)
    inputs = replay.intake(source)

    def window(start, end, reuse=True, priority='normal'):
        result = replay.run(inputs, tmp_path, lhtool=tool, video_window=(start, end), reuse_replay=reuse,
                            replay_priority=priority)
        return [path.read_bytes() for path in (result.trace, result.roommap, result.stdout)]

    first = window(1, 20)
    monkeypatch.setenv('LH_SOLVER_THREADS', '3')
    assert first == window(2, 20, priority='fast')  # Both windows start at zero after adding warm-up.
    assert calls == [['0.06'], ['0', '--from', '0.0', '--to', '23.0']]
    window(1, 21)
    assert calls[-1][-1] == '24.0' and len(calls) == 3
    assert first == window(1, 20, reuse=False) and len(calls) == 4


@pytest.mark.parametrize('when', ['restore', 'publish'])
@pytest.mark.parametrize('changed', ['recording', 'room', 'tool', 'build'])
def test_recheck_hit_inputs(session, tmp_path, monkeypatch, when, changed):
    source, tool = session
    cli.run_all(source, tmp_path / 'first', lhtool=tool)
    original = saved.restore

    def mutate():
        path = {'recording': source, 'room': source.with_name('roommap.json'), 'tool': tool,
                'build': tool.with_name('VERSION.txt')}[changed]
        path.write_bytes(b'1.0.0' if changed == 'build' else path.read_bytes() + b' ')

    def restore(*args):
        result = original(*args)
        assert result
        if when == 'restore':
            mutate()
        return result

    def progress(label, fraction):
        if when == 'restore':
            assert label != 'Using saved analysis'
        elif label == 'Writing reports':
            mutate()

    monkeypatch.setattr(saved, 'restore', restore)
    out = tmp_path / 'second'
    with pytest.raises(ValueError, match='changed'):
        cli.run_all(source, out, lhtool=tool, on_progress=progress)
    assert not out.exists()


def test_saved_recording_is_parsed_once(session, tmp_path, monkeypatch):
    """A replay is checked in full before it is saved. Its digests are enough when it comes back."""
    source, tool = session
    checked, native = [], []
    validate, run = replay.validate_result, replay._run_session
    monkeypatch.setattr(replay, 'validate_result', lambda *a, **k: checked.append(a) or validate(*a, **k))
    monkeypatch.setattr(replay, '_run_session', lambda *a: native.append(a) or run(*a))
    cli.run_all(source, tmp_path / 'first', lhtool=tool)
    assert len(checked) == len(native) == 1
    cli.run_all(source, tmp_path / 'second', lhtool=tool)
    assert len(checked) == len(native) == 1
    # A damaged copy no longer matches its digest, so the recording is replayed and checked again.
    entry, = saved.location().iterdir()
    trace = entry / 'trace.jsonl'
    trace.write_bytes(trace.read_bytes()[:-2])
    cli.run_all(source, tmp_path / 'third', lhtool=tool)
    assert len(checked) == len(native) == 2


def test_video_retries_invalid_saved_poses(session, tmp_path, monkeypatch):
    source, tool = session
    inputs = replay.intake(source)
    options = dict(lhtool=tool, video_window=(1, 20), reuse_replay=True)
    first = replay.run(inputs, tmp_path, **options)
    original, native = saved.restore, replay._run_session
    calls = []

    def broken(*args):
        folder = original(*args)
        (folder / 'trace.jsonl').write_bytes(b'{"state":')
        return folder

    def counted(*args):
        calls.append((args[-1], args[2]['LH_SOLVER_THREADS']))
        return native(*args)

    monkeypatch.setattr(saved, 'restore', broken)
    monkeypatch.setattr(replay, '_run_session', counted)
    monkeypatch.setenv('LH_SOLVER_THREADS', '4')
    again = replay.run(inputs, tmp_path, replay_priority='background', **options)
    assert again.trace.read_bytes() == first.trace.read_bytes()
    assert calls == [('background', '4')]
