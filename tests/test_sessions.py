"""Synthetic catalog, inventory and cross-session comparison regressions."""

from copy import deepcopy
import hashlib
import json
import re
import os
from pathlib import Path
import zipfile

import pytest

from fixtures.make_synthetic import DEVICES, STATION, replay_inputs
from test_cli import run_cli
from walkthrough import anonymize, catalog, cli, compare, inventory, replay, report


def pack(folder, recording, room):
    folder = folder / 'archives'
    folder.mkdir()
    path = folder / 'capture.zip'
    with zipfile.ZipFile(path, 'w') as archive:
        archive.write(recording, 'recording/recording-20010102-030405.lhraw')
        archive.writestr('config/roommap.json', room)
        archive.writestr('info.txt', 'openhouse 2.3.4-123abcd\nsystem: private\n')
    return path


@pytest.mark.parametrize('name, content', [
    ('sessions.json', '{"version":1,"sessions":{},"workspace":"personal"}'),
    ('sessions.json', '{"version":1,"sessions":{}}'),
])
def test_catalog_creation_refuses_occupied_names(tmp_path, name, content):
    source, _ = replay_inputs(tmp_path / 'source')
    folder = tmp_path / 'library'
    folder.mkdir()
    (folder / name).write_text(content)
    before = replay._room_snapshot(folder)
    with pytest.raises(replay.InputError, match=name):
        catalog.add(folder, source)
    assert replay._room_snapshot(folder) == before


def test_catalog_checks_nested_fields_and_versions(tmp_path):
    source, _ = replay_inputs(tmp_path / 'source')
    folder = tmp_path / 'library'
    key, _, _ = catalog.add(folder, source)
    path = folder / 'sessions.json'
    original = path.read_bytes()
    doc = json.loads(original)
    assert doc['format'] == 'walkthrough.catalog' and doc['version'] == 2
    entry = doc['sessions'][key]
    binding = entry['copies'][0]
    binding['worst_intervals'] = [dict(device='example', metric='tracking loss')]
    for part in (doc, entry, binding, binding['worst_intervals'][0]):
        part['workspace'] = 'keep'
        path.write_text(json.dumps(doc))
        before = replay._room_snapshot(folder)
        with pytest.raises(replay.InputError, match='sessions.json'):
            catalog.add(folder, source)
        assert replay._room_snapshot(folder) == before
        del part['workspace']
    for data in (original.replace(b'"format":', b'"format":"other","format":'),
                 original.replace(b'walkthrough.catalog', b'other'),
                 original.replace(b'"version": 2', b'"version": 1')):
        path.write_bytes(data)
        with pytest.raises(replay.InputError, match='sessions.json'):
            catalog.add(folder, source)
        assert path.read_bytes() == data


def test_catalog_refuses_overlap_in_both_directions(run_cli, tmp_path):
    run, _, scratch = run_cli
    (tmp_path / 'records').mkdir()
    source, _ = replay_inputs(tmp_path / 'records' / 'source')
    shared = tmp_path / 'reports' / 'shared'
    assert run(shared, '--anonymize', '--keep-scratch') == 0
    retained, = scratch.glob('walkthrough-*')
    legacy = tmp_path / 'old' / 'walkthrough-saved'
    (legacy / 'replay-saved').mkdir(parents=True)
    for protected in (source.parent, shared, retained, legacy):
        for target in (protected, protected / 'deep' / 'library', protected.parent):
            before = replay._room_snapshot(tmp_path)
            with pytest.raises(replay.InputError, match='separate catalog'):
                catalog.add(target, source)
            assert replay._room_snapshot(tmp_path) == before
    library = tmp_path / 'library'
    key, _, _ = catalog.add(library, source)
    assert run(library / 'nested' / 'report') == 0
    before = replay._room_snapshot(library)
    assert key in catalog.read(library)
    with pytest.raises(replay.InputError, match='separate catalog'):
        catalog.add(library, source)
    assert replay._room_snapshot(library) == before


@pytest.mark.parametrize('new', [True, False])
def test_catalog_refuses_a_late_collision(tmp_path, monkeypatch, new):
    source, _ = replay_inputs(tmp_path / 'source')
    folder = tmp_path / 'library'
    folder.mkdir()
    path = folder / 'sessions.json'
    if not new:
        catalog.add(folder, source)
    inspect = catalog.inspect

    def changed(*args):
        path.write_text('unrelated work')
        return inspect(*args)

    monkeypatch.setattr(catalog, 'inspect', changed)
    with pytest.raises(replay.InputError, match='sessions.json'):
        catalog.add(folder, source)
    # The lock file of the earlier writer may remain. It never holds catalog data.
    assert [p for p in folder.iterdir() if p.name != '.sessions.lock'] == [path]
    assert path.read_text() == 'unrelated work'


def test_catalog_rechecks_recording_folder_on_later_writes(tmp_path):
    source, _ = replay_inputs(tmp_path / 'source')
    library = tmp_path / 'library'
    key, _, _ = catalog.add(library, source)
    moved = source.parent / 'moved'
    moved.mkdir()
    for file in library.iterdir():
        (moved / file.name).write_bytes(file.read_bytes())
    before = replay._room_snapshot(moved)
    assert key in catalog.read(moved)
    with pytest.raises(replay.InputError, match='separate catalog'):
        catalog.add(moved, source)
    assert replay._room_snapshot(moved) == before


def directory_link(link, target):
    if os.name == 'nt':
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


@pytest.mark.parametrize('stem', ['loss_map', 'timeline'])
def test_partially_stamped_reports(run_cli, tmp_path, stem):
    run, source, _ = run_cli
    out = tmp_path / 'report'
    assert run(out) == 0
    key, entry, _ = catalog.add(tmp_path / 'library', source, report_dir=out)
    item = entry['copies'][0]
    path = out / f'{stem}.json'
    data = json.loads(path.read_bytes())
    del data['walkthrough_sha256']
    path.write_text(json.dumps(data))
    readable = inventory.report_set(out, stamps=False)
    with pytest.raises(report.OldReport, match='damaged'):
        inventory.check_stamps(out, dict(zip(report.REPORTS, readable)))
    with pytest.raises(report.OldReport, match='damaged'):
        inventory.report_set(out)
    assert catalog.linked_report(key, item) is None


def test_catalog_rejects_linked_paths(tmp_path):
    source, _ = replay_inputs(tmp_path / 'source')
    library = tmp_path / 'library'
    library.mkdir()
    link = library / 'linked'
    directory_link(link, source.parent)
    for folder in (library, link / 'nested'):
        with pytest.raises(replay.InputError, match='separate catalog'):
            catalog.add(folder, source)
    assert not (source.parent / 'nested').exists() and not (library / 'sessions.json').exists()


def test_reads_skip_placement_checks_and_inputs_follow_local_links(tmp_path, capsys):
    source, _ = replay_inputs(tmp_path / 'source')
    library = tmp_path / 'library'
    key, _, _ = catalog.add(library, source)
    alias, inputs = tmp_path / 'alias', tmp_path / 'inputs'
    directory_link(alias, library)
    directory_link(inputs, source.parent)
    before = replay._room_snapshot(library)
    # Reading through a link is not a write. Writing through it still refuses.
    assert key in catalog.read(alias)
    for args in (['list'], ['show', key], ['list', '--anonymize']):
        assert cli.main(['catalog', '--catalog', str(alias), *args]) == 0
    capsys.readouterr()
    with pytest.raises(replay.InputError, match='link'):
        catalog.add(alias, source)
    assert replay._room_snapshot(library) == before
    # An input link is followed to its local target, which is the path stored.
    again, entry, duplicate = catalog.add(library, inputs / source.name)
    assert again == key and duplicate
    assert {item['source'] for item in entry['copies']} == {str(source.resolve())}
    assert catalog.status(key, entry) == dict(copies=1, stale_sources=[], unverifiable_reports=[])


def test_leftover_lock_file_never_blocks_and_a_held_lock_times_out(tmp_path, monkeypatch):
    source, _ = replay_inputs(tmp_path / 'source')
    library = tmp_path / 'library'
    library.mkdir()
    (library / '.sessions.lock').write_bytes(b'left over')
    key, _, _ = catalog.add(library, source)
    clock = iter(range(0, 1000, 10))
    monkeypatch.setattr(catalog.time, 'monotonic', lambda: next(clock))
    with catalog.writer(library):
        with pytest.raises(replay.InputError, match='busy'):
            catalog.unlink(library, key, tmp_path / 'none')
    assert key in catalog.read(library)


def reject_writes(folder, library, source, kind, capsys):
    with pytest.raises(replay.InputError, match=kind):
        catalog.add(folder, source)
    data = compare.analyze(*room_pair(), roles=['left foot'])
    with pytest.raises(replay.InputError, match=kind):
        compare.write(data, folder)


@pytest.mark.parametrize('kind, name', [
    ('report folder', 'INDEX.HTML'), ('report folder', 'compare.json'),
    ('Walkthrough scratch', inventory.MARKER), ('Walkthrough scratch', inventory.MANIFEST),
    ('recording folder', 'copy.LHRAW'), ('recording folder', 'side.lhraw.GZ'),
    ('report ZIP', 'unlisted.ZIP'),
])
@pytest.mark.parametrize('relation', ['same', 'nested', 'parent'])
def test_private_writes_check_unlisted_neighbors(tmp_path, monkeypatch, capsys, kind, name, relation):
    monkeypatch.chdir(tmp_path)
    loose, _ = replay_inputs(tmp_path / 'source')
    archive = pack(tmp_path, loose, (loose.parent / 'roommap.json').read_bytes())
    protected = Path('local \u2603') / 'originals'
    folder = {'same': protected, 'nested': protected / 'more' / 'private', 'parent': protected.parent}[relation]
    library = tmp_path / 'valid'
    source, other = (loose, archive) if name.endswith('ZIP') else (archive, loose)
    key, _, _ = catalog.add(library, source)
    protected.mkdir(parents=True)
    (protected / name).write_bytes(other.read_bytes())
    before = replay._room_snapshot(tmp_path)
    reject_writes(folder, library, source, kind, capsys)
    assert replay._room_snapshot(tmp_path) == before

    # A previously valid catalog may acquire a new neighbor before the next edit.
    folder.mkdir(parents=True, exist_ok=True)
    for path in library.iterdir():
        (folder / path.name).write_bytes(path.read_bytes())
    before = replay._room_snapshot(tmp_path)
    assert key in catalog.read(folder)
    with pytest.raises(replay.InputError, match=kind):
        catalog.add(folder, source)
    assert replay._room_snapshot(tmp_path) == before


@pytest.mark.parametrize('kind', ['junction', 'symlink'])
def test_private_writes_reject_links_above_below_and_at_destination(tmp_path, capsys, kind):
    source, _ = replay_inputs(tmp_path / 'source')
    library = tmp_path / 'library'
    catalog.add(library, source)
    container = tmp_path / 'container'
    container.mkdir()
    link = container / 'alias'
    if kind == 'junction':
        directory_link(link, source.parent)
    else:
        try:
            link.symlink_to(source.parent, target_is_directory=True)
        except OSError as error:
            if getattr(error, 'winerror', None) != 1314:
                raise
            pytest.skip('Creating symlinks requires permission on this host')
    before = replay._room_snapshot(tmp_path)
    for path in (link, link / 'missing', container, container / 'absent' / '..' / 'alias'):
        reject_writes(path, library, source, 'link', capsys)
    assert replay._room_snapshot(tmp_path) == before


def test_private_writes_refuse_unc_without_probing(tmp_path, monkeypatch, capsys):
    source, _ = replay_inputs(tmp_path / 'source')
    library = tmp_path / 'library'
    catalog.add(library, source)
    remote = Path('//invalid.example/share/subdir')
    original = Path.lstat

    def local_only(path, *args, **kwargs):
        assert 'invalid.example' not in str(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'lstat', local_only)
    reject_writes(remote, library, source, 'UNC', capsys)


def test_dedicated_siblings_and_unrelated_zip_are_safe(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))
    source, _ = replay_inputs(tmp_path / 'source')
    key, _, _ = catalog.add(None, source)
    assert key in catalog.read(None)
    neighbor = Path('sibling \u2603')
    neighbor.mkdir()
    with zipfile.ZipFile(neighbor / 'unrelated.zip', 'w') as archive:
        archive.writestr('ordinary.txt', b'hello')
    catalog.add(neighbor, source)
    assert key in catalog.read(neighbor)


def test_duplicate_recording_and_conflicting_map(tmp_path, capsys):
    source, _ = replay_inputs(tmp_path / 'source')
    store = tmp_path / 'catalog'
    archive = pack(tmp_path, source, b'{"rooms":[]}')
    key, entry, duplicate = catalog.add(store, archive)
    assert not duplicate and entry['capture_time'] == '2001-01-02T03:04:05'
    assert entry['copies'][0]['map_source'] == 'embedded' and entry['copies'][0]['build'] == '2.3.4-123abcd'
    assert entry['devices'] == ['Tracker 1', 'Tracker 2']
    assert cli.main(['catalog', '--catalog', str(store), 'add', str(source)]) == 0
    message = capsys.readouterr().out
    assert 'Duplicate' in message and 'mismatch' in message
    entries = catalog.read(store)
    assert list(entries) == [key] and entries[key]['map_mismatch']
    assert entries[key]['copies'][1]['map_source'] == 'beside'
    assert cli.main(['catalog', 'show', key[:8], '--catalog', str(store)]) == 0
    assert key in capsys.readouterr().out
    assert cli.main(['catalog', 'list', '--catalog', str(store), '--anonymize']) == 0
    assert str(source) not in capsys.readouterr().out


def test_current_room(tmp_path, monkeypatch):
    source, _ = replay_inputs(tmp_path / 'source')
    saved = tmp_path / 'roaming' / 'lh'
    saved.mkdir(parents=True)
    monkeypatch.setenv('APPDATA', str(saved.parent))
    (saved / 'roommap.json').write_bytes((source.parent / 'roommap.json').read_bytes())
    loose_dir = tmp_path / 'loose'
    loose_dir.mkdir()
    loose = loose_dir / 'only.lhraw'
    loose.write_bytes(source.read_bytes())
    key, entry, _ = catalog.add(tmp_path / 'library', loose)
    assert entry['copies'][0]['map_source'] == 'current'
    assert key in catalog.read(tmp_path / 'library')


def test_missing_map_only_allows_cataloging_a_loose_capture(tmp_path, monkeypatch):
    monkeypatch.setenv('APPDATA', str(tmp_path / 'empty'))
    source, _ = replay_inputs(tmp_path / 'source')
    loose_dir = tmp_path / 'loose'
    loose_dir.mkdir()
    loose = loose_dir / 'loose.lhraw'
    loose.write_bytes(source.read_bytes())
    _, entry, _ = catalog.add(tmp_path / 'library', loose)
    assert entry['copies'][0]['map_source'] == 'missing'
    with pytest.raises(replay.MissingRoom):
        replay.intake(loose)
    with pytest.raises(replay.InputError):
        catalog.add(tmp_path / 'library', loose, room=tmp_path / 'missing.json')
    _, entry, duplicate = catalog.add(tmp_path / 'library', source)
    assert duplicate and not entry['map_mismatch']


def test_disk_is_dry_run_and_recognizes_packed_copies(tmp_path, capsys):
    recording, _ = replay_inputs(tmp_path / 'source')
    archive = pack(tmp_path, recording, b'{}')
    (tmp_path / 'second.lhraw').write_bytes(recording.read_bytes())
    (tmp_path / 'trace.jsonl').write_bytes(b'replay')
    (tmp_path / 'loss_map.json').write_bytes(b'report')

    def snapshot():
        return {p: (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None) for p in tmp_path.rglob('*')}

    before = snapshot()
    assert cli.main(['catalog', 'disk', str(tmp_path), str(recording.parent)]) == 0
    text = capsys.readouterr().out
    assert all(word in text for word in ('DRY-RUN', 'Never deletes', 'unknown / keep', 'unique file bytes', 'original'))
    rows = inventory.inventory([tmp_path])
    assert len({r[4] for r in rows if r[0] in (archive, recording)}) == 1
    assert next(r[4] for r in rows if r[0] == archive)
    assert text.count(str(recording)) == 1 and before == snapshot()


def test_inventory_needs_report_and_scratch_provenance(run_cli, tmp_path):
    run, _, scratch = run_cli
    personal = ('index.html', 'compare.json', 'compare.html', 'cache.npz', 'trace.jsonl', 'stdout.jsonl', 'stderr.txt')
    for name in personal:
        (tmp_path / name).write_text('my only original notes')
    folder = tmp_path / 'report'
    assert run(folder, '--keep-scratch') == 0
    replay_dir = next(scratch.glob('walkthrough-*/replay-*'))

    def kinds():
        return {p: kind for p, kind, *_ in inventory.inventory([tmp_path])}

    rows = kinds()
    assert all(rows[tmp_path / name] == 'unknown / keep' for name in personal)
    assert all(rows[folder / name] == 'report / regenerable' for name in cli.OUTPUT_FILES)
    assert all(rows[replay_dir / name] == 'scratch / regenerable' for name in inventory.SCRATCH)
    (replay_dir / 'capture.lhraw').unlink()
    assert kinds()[replay_dir / 'trace.jsonl'] == 'unknown / keep'
    (folder / 'index.html').write_text('Personal field notebook')
    assert kinds()[folder / 'index.html'] == 'unknown / keep'
    last = folder / 'driver_log.json'
    original = json.loads(last.read_bytes())
    for changes in (dict(schema_version=0), dict(session_id='different'), dict(session_id=None)):
        last.write_text(json.dumps({**original, **changes}))
        assert kinds()[folder / 'body_roles.json'] == 'unknown / keep'
    last.unlink()
    assert kinds()[folder / 'loss_map.html'] == 'unknown / keep'


def test_scratch_manifest_covers_full_run_and_refuses_edits(run_cli, tmp_path):
    run, source, scratch = run_cli
    archive = pack(tmp_path, source, (source.parent / 'roommap.json').read_bytes())
    with zipfile.ZipFile(archive, 'a') as bundle:
        for name in ('logs/openhouse.txt', 'logs/openhouse.previous.txt', 'steamvr/vrserver.previous.txt'):
            bundle.writestr(name, 'a log line\n')
    assert run(tmp_path / 'out', '--keep-scratch', source=archive) == 0
    root, = scratch.glob('walkthrough-*')
    replay_dir, = root.glob('replay-*')
    manifest = root / inventory.MANIFEST
    original = manifest.read_bytes()
    files = json.loads(original)['files']
    assert files == {p.relative_to(root).as_posix(): dict(size=p.stat().st_size,
                                                         sha256=hashlib.sha256(p.read_bytes()).hexdigest())
                     for p in root.rglob('*') if p.is_file() and p != manifest}

    def check(expected):
        before = replay._room_snapshot(root)
        rows = {path: kind for path, kind, *_ in inventory.inventory([root])}
        assert replay._room_snapshot(root) == before
        assert {rows[replay_dir / name] for name in inventory.SCRATCH} == {expected}
        if expected == 'unknown / keep':
            assert set(rows.values()) == {'unknown / keep'}

    check('scratch / regenerable')
    assert all('regenerable' not in kind for _, kind, *_ in inventory.inventory([replay_dir]))
    for path in [replay_dir / 'stderr.txt', replay_dir / 'trace.jsonl', root / inventory.MARKER,
                 next(root.glob('intake-*/roommap.json')), root / 'pages' / 'index.html', manifest]:
        data = path.read_bytes()
        path.write_bytes(b'personal notes' if not data else bytes([data[0] ^ 1]) + data[1:])
        check('unknown / keep')
        path.write_bytes(data)
    for parent in (root, replay_dir, replay_dir / 'temp'):
        extra = parent / 'notebook'
        extra.write_text('private')
        check('unknown / keep')
        extra.unlink()
    manifest.write_bytes(original + b' ')
    check('unknown / keep')
    manifest.unlink()
    check('unknown / keep')
    (root / inventory.MARKER).unlink()
    check('unknown / keep')


@pytest.mark.parametrize('problem', ['link', 'unreadable', 'preexisting', 'extra'])
def test_scratch_requires_a_complete_physical_run(run_cli, tmp_path, monkeypatch, problem):
    run, _, scratch = run_cli
    publish = cli._publish

    def insert(staged, out):
        publish(staged, out)
        if problem == 'extra':
            (staged.parent / 'extra.txt').write_bytes(b'private notes')
        if problem == 'preexisting':
            (staged.parent / inventory.MANIFEST).write_bytes(b'private manifest')

    monkeypatch.setattr(cli, '_publish', insert)
    assert run(tmp_path / 'result', '--keep-scratch') == 0
    root, = scratch.glob('walkthrough-*')
    if problem == 'link':
        directory_link(root / 'linked', tmp_path / 'source')
    elif problem == 'unreadable':
        digest = inventory.extract.sha256

        def locked(path):
            if path.name == 'stderr.txt':
                raise PermissionError('locked log')
            return digest(path)

        monkeypatch.setattr(inventory.extract, 'sha256', locked)
    elif problem == 'preexisting':
        assert (root / inventory.MANIFEST).read_bytes() == b'private manifest'
    else:
        assert not (root / inventory.MANIFEST).exists()
    before = replay._room_snapshot(root)
    rows = inventory.inventory([root])
    assert rows and all(kind == 'unknown / keep' for _, kind, *_ in rows)
    assert before == replay._room_snapshot(root)


def test_unreadable_page_keeps_entire_report(run_cli, tmp_path, monkeypatch, capsys):
    run, _, _ = run_cli
    folder = tmp_path / 'report'
    assert run(folder) == 0
    digest = inventory.extract.sha256

    def locked(path):
        if path.name == 'room3d.html':
            raise PermissionError('locked')
        return digest(path)

    monkeypatch.setattr(inventory.extract, 'sha256', locked)
    inventory.display([folder])
    text = capsys.readouterr().out
    assert 'unreadable' in text and text.count('unknown / keep') == len(cli.OUTPUT_FILES)


def test_direct_report_writer_stamps_both_files(tmp_path):
    session = 'a' * 16
    data = dict(recording='example', session_id=session)
    path = report.write_report(tmp_path, 'example', 'Example', data, '<p>example</p>')
    for output in (path, path.with_suffix('.html')):
        assert report.verifies(output, session)
        assert not report.verifies(output, 'b' * 16)
        output.write_bytes(output.read_bytes().replace(b'example', b'changed'))
        assert not report.verifies(output, session)


@pytest.mark.parametrize('anonymous', [False, True])
def test_inventory_requires_every_stamp_and_matching_session(run_cli, tmp_path, anonymous):
    run, _, _ = run_cli
    folder = tmp_path / 'report'
    assert run(folder, *(['--anonymize'] if anonymous else [])) == 0

    def check(expected):
        rows = inventory.inventory([folder])
        assert len(rows) == len(cli.OUTPUT_FILES)
        assert {kind for _, kind, *_ in rows} == {expected}

    check('report / regenerable')
    for name in cli.OUTPUT_FILES:
        path = folder / name
        original = path.read_bytes()
        # Even trailing whitespace in otherwise valid JSON is an edit.
        path.write_bytes(original + (b' ' if name.endswith('.json') else b'personal notebook'))
        check('unknown / keep')
        path.write_bytes(original)
    page = folder / 'room3d.html'
    original = page.read_bytes()
    page.unlink()
    assert all(kind == 'unknown / keep' for _, kind, *_ in inventory.inventory([folder]))
    report.write_page(page, original, '1' * 16)
    assert report.verifies(page, '1' * 16)
    check('unknown / keep')
    page.write_bytes(original)
    body = folder / 'body_roles.json'
    data = json.loads(body.read_bytes())
    data.pop('walkthrough_sha256')
    body.write_text(json.dumps(data))
    check('unknown / keep')
    report.write_json(body, data)
    check('report / regenerable')
    data['session_id'] = '1' * 16
    report.write_json(body, data)
    assert report.verifies(body, data['session_id'])
    check('unknown / keep')


def test_catalog_preserves_personal_index_and_can_unlink_stale_reports(run_cli, tmp_path):
    run, source, _ = run_cli
    library = tmp_path / 'catalog'
    auto = source.with_name(source.stem + '-walkthrough')
    assert run(auto) == 0
    (auto / 'index.html').write_text('Personal field notebook')
    before = replay._room_snapshot(auto)
    key, _, _ = catalog.add(library, source)
    fresh = tmp_path / 'fresh'
    assert run(fresh) == 0
    clean = replay._room_snapshot(fresh)
    catalog.add(library, source, report_dir=fresh)
    assert replay._room_snapshot(auto) == before and replay._room_snapshot(fresh) == clean
    (auto / 'body_roles.json').rename(auto / 'old.json')
    assert cli.main(['catalog', 'unlink', key[:10], '--catalog', str(library), '--report', str(auto)]) == 0
    catalog.add(library, source, report_dir=fresh)
    entry = catalog.read(library)[key]
    assert [item['report'] for item in entry['copies'] if 'report' in item] == [str(fresh)]
    assert all('worst_intervals' not in item for item in entry['copies'] if 'report' not in item)
    assert catalog.copy_status(key, entry) == (1, [])
    assert replay._room_snapshot(fresh) == clean


def test_locked_catalog_leaves_no_draft_and_retry_works(run_cli, tmp_path, monkeypatch):
    run, source, _ = run_cli
    folder, library = tmp_path / 'report', tmp_path / 'catalog'
    assert run(folder) == 0
    key, _, _ = catalog.add(library, source, report_dir=folder)
    before = replay._room_snapshot(tmp_path)
    replace = Path.replace

    def locked(path, target):
        if target == library / 'sessions.json':
            assert path.parent == library and 'report' not in json.loads(path.read_bytes())['sessions'][key]['copies'][0]
            raise PermissionError('locked catalog')
        return replace(path, target)

    args = ['catalog', 'unlink', key, '--catalog', str(library), '--report', str(folder)]
    with monkeypatch.context() as patch:
        patch.setattr(Path, 'replace', locked)
        assert cli.main(args) == 1
    assert replay._room_snapshot(tmp_path) == before
    assert cli.main(args) == 0
    assert 'report' not in catalog.read(library)[key]['copies'][0]


def test_unlinking_the_wrong_map_report_clears_the_mismatch(run_cli, tmp_path):
    run, source, _ = run_cli
    folder, library = tmp_path / 'report', tmp_path / 'catalog'
    assert run(folder) == 0
    key, _, _ = catalog.add(library, source, report_dir=folder)
    wrong = tmp_path / 'wrong'
    with catalog.edit(library) as entries:
        copy = entries[key]['copies'][0]
        entries[key]['copies'].append(dict(copy, map_sha256='0' * 64, report=str(wrong)))
        entries[key]['map_mismatch'] = True
    _, entry = catalog.unlink(library, key, wrong)
    assert not entry['map_mismatch'] and [item['report'] for item in entry['copies']] == [str(folder)]
    # The last link keeps its file and room map in the library.
    _, entry = catalog.unlink(library, key, folder)
    item, = entry['copies']
    assert 'report' not in item and item['source'] and item['map_sha256']


def test_copy_counts_follow_files_and_preserve_report_links(run_cli, tmp_path, capsys):
    run, source, _ = run_cli
    for name in ('first', 'second'):
        folder = tmp_path / name
        assert run(folder) == 0
        key, _, _ = catalog.add(tmp_path / 'library', source, report_dir=folder)

    def counts():
        row, = json.loads(catalog.summary(catalog.read(tmp_path / 'library')))
        return row['copies'], row['reports']

    assert counts() == (1, 2)
    moved = source.rename(source.with_name('new name \u2603.lhraw'))
    assert counts() == (0, 2)
    catalog.add(tmp_path / 'library', moved)
    assert counts() == (1, 2)
    capsys.readouterr()
    assert cli.main(['catalog', 'show', key, '--catalog', str(tmp_path / 'library')]) == 0
    detail = json.loads(capsys.readouterr().out)[key]
    assert detail['copies'] == 1 and detail['stale_sources'] == [str(source)]
    alias = moved.with_name('alias.lhraw')
    alias.hardlink_to(moved)
    catalog.add(tmp_path / 'library', alias)
    assert counts() == (1, 2)
    archive = pack(tmp_path, moved, (source.parent / 'roommap.json').read_bytes())
    catalog.add(tmp_path / 'library', archive)
    assert counts() == (2, 2)
    moved.write_bytes(b'other recording')
    assert counts() == (1, 2)


@pytest.mark.parametrize('data', [[], None, 'bad', {'version': True, 'sessions': {}},
                                  {'version': 1, 'sessions': []}, {'version': 1, 'sessions': {'a': None}}])
def test_bad_catalog_shape_is_a_readable_error(tmp_path, capsys, data):
    source, _ = replay_inputs(tmp_path / 'source')
    path = tmp_path / 'library' / 'sessions.json'
    path.parent.mkdir()
    original = json.dumps(data).encode()
    path.write_bytes(original)
    for args in (['list'], ['add', str(source)]):
        assert cli.main(['catalog', '--catalog', str(tmp_path / 'library'), *args]) == 1
        assert 'sessions.json' in capsys.readouterr().err
        assert path.read_bytes() == original


def test_damaged_catalog_entries_block_updates(tmp_path, capsys):
    source, _ = replay_inputs(tmp_path / 'source')
    key, entry, _ = catalog.add(tmp_path / 'library', source)
    path = tmp_path / 'library' / 'sessions.json'
    document = json.loads(path.read_bytes())
    for changes in (dict(copies=[None]), dict(duration_s='30'), dict(extra=True),
                    dict(devices={}), dict(map_mismatch='false'), dict(capture_time=0)):
        original = json.dumps({**document, 'sessions': {key: {**entry, **changes}}}).encode()
        path.write_bytes(original)
        assert cli.main(['catalog', 'add', str(source), '--catalog', str(tmp_path / 'library')]) == 1
        assert 'sessions.json' in capsys.readouterr().err
        assert path.read_bytes() == original


@pytest.mark.parametrize('room', [b'{', b'[]', b'{"rooms":"bad"}', b'{"rooms":[{"bases":[null]}]}'])
def test_invalid_embedded_map_adds_with_warning(tmp_path, capsys, room):
    source, _ = replay_inputs(tmp_path / 'source')
    archive = pack(tmp_path, source, room)
    assert cli.main(['catalog', 'add', str(archive), '--catalog', str(tmp_path / 'library'), '--anonymize']) == 0
    output = capsys.readouterr().out
    assert 'Added recording' in output and 'WARNING' in output and 'room map' in output
    assert str(tmp_path) not in output
    entry, = catalog.read(tmp_path / 'library').values()
    assert entry['copies'][0]['map_invalid'] is True


@pytest.mark.parametrize('field, values, expected', [
    ('orientation', [0, 0, 0, 0], 'unit quaternion'),
    ('orientation', [2, 0, 0, 0], 'unit quaternion'),
    ('orientation', [float('nan'), 0, 0, 0], 'finite components'),
    ('orientation', [0, 0, 0, float('inf')], 'finite components'),
    ('position', [float('-inf'), 0, 0], 'finite coordinates'),
    ('position', [0, float('nan'), 0], 'finite coordinates'),
    ('orientation', [.707107, 0, .707107, 0], None),
])
def test_map_pose_validation(tmp_path, capsys, field, values, expected):
    source, _ = replay_inputs(tmp_path / 'source')
    room = json.loads((source.parent / 'roommap.json').read_bytes())
    room['rooms'][0]['bases'][0]['pose'][field] = values
    archive = pack(tmp_path, source, json.dumps(room).encode())
    assert cli.main(['catalog', 'add', str(archive), '--catalog', str(tmp_path / 'library'), '--anonymize']) == 0
    output = capsys.readouterr().out
    entries = catalog.read(tmp_path / 'library')
    entry, = entries.values()
    row, = json.loads(catalog.summary(entries))
    assert row['map_invalid'] is bool(expected)
    if expected:
        assert expected in output and expected in entry['copies'][0]['map_invalid_reason']
        assert expected in row['map_invalid_reason']
    else:
        assert 'WARNING' not in output


def test_map_reasons_only_share_known_diagnostics(tmp_path):
    source, _ = replay_inputs(tmp_path / 'source')
    catalog.add(tmp_path / 'library', pack(tmp_path, source, b'{"rooms":[]}'))
    entries = catalog.read(tmp_path / 'library')
    entry, = entries.values()
    copy = entry['copies'][0]
    entry['copies'].extend([dict(copy, map_invalid_reason='private'),
                            dict(copy, map_invalid_reason=catalog.MAP_ERRORS['norm'])])
    shared = catalog.summary(entries)
    assert 'private' not in shared and 'unit quaternion' in shared and 'list of rooms' in shared


@pytest.mark.parametrize('kind', ['missing', 'junction', 'UNC', 'foreign', 'unreadable'])
def test_stored_paths_are_advisory(run_cli, tmp_path, monkeypatch, capsys, kind):
    run, source, _ = run_cli
    library, report_dir = tmp_path / 'library', tmp_path / 'report'
    assert run(report_dir) == 0
    key, _, _ = catalog.add(library, source, report_dir=report_dir)
    path = library / 'sessions.json'
    doc = json.loads(path.read_bytes())
    bad = dict(doc['sessions'][key]['copies'][0])
    root = tmp_path / 'old'
    if kind == 'junction':
        directory_link(root, source.parent)
    elif kind == 'UNC':
        root = Path('//invalid.example/share')
    elif kind == 'foreign':
        root = Path('relative')
    elif kind == 'unreadable':
        root.mkdir()
        (root / source.name).write_bytes(b'other capture')
        (root / report_dir.name).mkdir()
    bad.update(source=str(root / source.name), report=str(root / report_dir.name))
    doc['sessions'][key]['copies'].insert(0, bad)
    path.write_text(json.dumps(doc))
    original = Path.lstat

    def local_only(path, *args, **kwargs):
        if kind in ('junction', 'UNC', 'foreign'):
            assert root not in path.parents and 'invalid.example' not in str(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'lstat', local_only)
    capsys.readouterr()
    for args in (['list'], ['show', key], ['list', '--anonymize'], ['show', key, '--anonymize'],
                 ['add', str(source)]):
        assert cli.main(['catalog', '--catalog', str(library), *args]) == 0
        output = capsys.readouterr().out
        assert 'unverifiable' in output
        if '--anonymize' in args:
            assert str(root) not in output and key not in output
    state = catalog.status(key, catalog.read(library)[key])
    assert state == dict(copies=1, stale_sources=[bad['source']], unverifiable_reports=[bad['report']])
    catalog.unlink(library, key, bad['report'])
    assert not catalog.status(key, catalog.read(library)[key])['unverifiable_reports']


def test_hostile_stored_strings_stay_advisory_in_cli_and_desktop(run_cli, tmp_path, capsys):
    pytest.importorskip('imgui_bundle')
    from walkthrough.app.main import App, _run_window
    from walkthrough.app.sessions import Sessions

    run, source, scratch = run_cli
    library, report_dir = tmp_path / 'library', tmp_path / 'report'
    assert run(report_dir) == 0
    key, _, _ = catalog.add(library, source, report_dir=report_dir)
    junk = tmp_path / 'junk'
    junk.mkdir()
    (junk / 'fake.zip').write_bytes(b'not a zip')
    path = library / 'sessions.json'
    doc = json.loads(path.read_bytes())
    copies = doc['sessions'][key]['copies']
    plain = {k: v for k, v in copies[0].items() if k not in ('report', 'worst_intervals')}
    stored = [str(junk / 'fake.zip'), 'relative\\capture.lhraw', 'C:\\x\0y.lhraw', 'C:\\\ud800.lhraw',
              '\\\\?\\UNC\\invalid.example\\s\\c.lhraw', 'C:\\con\\nul.lhraw']
    copies.extend(dict(plain, source=value) for value in stored)
    copies.append(dict(copies[0], report='..\\..\\escape\ud800'))
    path.write_text(json.dumps(doc), encoding='utf-8')
    for args in (['list'], ['show', key], ['list', '--anonymize'], ['show', key, '--anonymize']):
        assert cli.main(['catalog', '--catalog', str(library), *args]) == 0
        assert 'unverifiable sources: 6, unverifiable reports: 1' in capsys.readouterr().out
    app = App(tmp_path / 'reports', scratch)
    app.sessions = Sessions(library)
    app.sessions.refresh()
    _run_window(app, smoke=True)
    assert not app.error and app.sessions.links == [str(report_dir)]


def test_catalog_only_links_matching_private_reports(run_cli, tmp_path):
    run, source, _ = run_cli
    folder = tmp_path / 'anonymous'
    assert run(folder, '--anonymize') == 0
    before = replay._room_snapshot(folder)
    with pytest.raises(replay.InputError):
        catalog.add(tmp_path / 'catalog', source, report_dir=folder)
    assert replay._room_snapshot(folder) == before


def synthetic(name, digest, seconds=90):
    station = dict(channel=1, base_xyz_m=[0, 0, 0], rotation=[[1, 0, 0], [0, 1, 0], [0, 0, 1]],
                   devices=[dict(device=name, adjusted_seen=210, adjusted_expected=300)])
    body = dict(inputs=dict(recording=dict(sha256=digest), source_room=dict(sha256='map')),
                devices={name: dict(guess='left foot', evidence=dict(pose_s=seconds))})
    radio = dict(duration_s=100, devices={name: dict(missing=4, received=96, missing_pct=4)})
    optical = dict(bases={STATION: station}, minimum_expected=140)
    planes = dict(pairs=[dict(device=name, base=STATION, verdict='no_finding')])
    driver = dict(replay=dict(timeline=[dict(device=name, kind='tracking')], losses=[],
                              rejections=dict(counts_match=True, groups=[])))
    return body, radio, optical, planes, driver


def test_no_silent_join_even_for_identical_ids_or_aliases():
    data = synthetic('Tracker 1', 'one')
    for mappings in ([], ['A:Tracker 1=B:missing'], ['A:Tracker 1=B:Tracker 1'] * 2):
        with pytest.raises(replay.InputError):
            compare.analyze(data, data, mappings)
    data[0]['devices']['second'] = data[0]['devices']['Tracker 1']
    with pytest.raises(replay.InputError, match='ambiguous'):
        compare.analyze(data, data, roles=['left foot'])


def test_deltas_roles_exposure_and_unsafe_labels():
    x, y = 'Tracker 987654', 'Private<device>'
    a, b = synthetic(x, 'one'), synthetic(y, 'two')
    for row in a:
        row.update(recording='Private<room>', anonymized=True)
    a[1]['devices'][x].update(missing=9, received=91, missing_pct=9)
    a[3]['pairs'][0]['verdict'] = 'plane_split'
    a[4]['replay']['losses'].append(dict(device=x, duration_s=2))
    a[4]['replay']['rejections']['groups'].append(dict(device=x, base=STATION, count=3))
    b[2]['bases'][STATION]['devices'][0]['adjusted_seen'] = 240
    result = compare.analyze(a, b, [f'A:{x}=B:{y}'])
    assert result['verdict'] == 'inconclusive' and result['summary']['caveats']
    pair = result['pairs'][0]
    assert pair['role'] == 'left foot' and pair['metrics']['pose_minutes']['a'] == 1.5
    assert result['role_minutes']['left foot']['a'] == 1.5
    assert [pair['metrics'][key]['delta'] for key in ('missing_samples', 'losses', 'loss_seconds',
                                                     'plane_split_pairs')] == [-5, -1, -2, -1]
    assert all(base['side'] != 'both' for base in pair['bases'])
    for row in a:
        row.pop('anonymized')
    private = compare.analyze(a, b, [f'A:{x}=B:{y}'])
    base = private['pairs'][0]['bases'][0]['metrics']
    assert base['coverage_pct']['delta'] == 10 and base['rejection_runs']['delta'] == -3
    for text in (json.dumps(result), compare.render(result), json.dumps(private), compare.render(private)):
        assert all(name not in text for name in (x, y, 'Private', 'secret', STATION))
    b[4]['replay']['losses'].append(dict(device=y, duration_s=None))
    b[3]['pairs'][0]['verdict'] = None
    values = compare.analyze(a, b, roles=['left foot'])['pairs'][0]['metrics']
    assert values['loss_seconds']['delta'] is None and values['plane_split_pairs']['delta'] is None


def room_pair():
    a, b = synthetic('first', 'one'), synthetic('second', 'two')
    for side in (a, b):
        bases = side[2]['bases']
        bases['LHB-11223344'] = dict(deepcopy(bases[STATION]), channel=2, base_xyz_m=[3, 0, 0])
    return a, b


def test_the_comparison_names_a_station_by_its_channel():
    a, b = room_pair()
    b[2]['bases']['LHB-11223344']['channel'] = 5  # changed in between
    for side in (a, b):
        side[2]['bases']['LHB-ABCDEF01'] = dict(deepcopy(side[2]['bases'][STATION]), channel=0)
        side[2]['bases'][STATION]['channel'] = 9
    result = compare.analyze(a, b, roles=['left foot'])
    assert station_rows(result) == [('Base ch 2 / Base ch 5', 'both'), ('Base ch 9', 'both'), ('Base K', 'both')]
    page = compare.render(result)
    for name in ('Base station 9', 'Base station 2 / Base station 5', 'Base station K'):
        assert f'>{name}</td>' in page
    assert 'LHB-' not in page + json.dumps(result)


def station_rows(result):
    return [(base['base'], base['side']) for base in result['pairs'][0]['bases']]


def more_stations(side, **channels):
    """Saved stations under serials ending in the given letters. None: the log names it, the room map lacks it."""
    for end, channel in channels.items():
        if channel is None:
            side[4]['replay']['timeline'].append(dict(device='first', kind='rejection', base=f'LHB-FFFFFF{end}'))
        else:
            side[2]['bases'][f'LHB-FFFFFF{end}'] = dict(deepcopy(side[2]['bases'][STATION]), channel=channel)


def test_the_comparison_tells_stations_without_a_channel_apart():
    a, b = synthetic('first', 'one'), synthetic('second', 'two')
    more_stations(a, AA=0, AB=0, AC=7, AD=0, AE=None)
    more_stations(b, AA=0, AB=0, AC=0, AD=6, AE=None, BA=0, BB=7, BC=3)
    more_stations(a, CA=0, CC=3)
    result = compare.analyze(a, b, roles=['left foot'])
    rows = dict(zip((s or t for s, t in compare.base_pairs(a, b)), station_rows(result)))
    assert len(rows) == 11 and len(set(rows.values())) == 11
    assert rows.pop(STATION) == ('Base ch 1', 'both')
    assert {key[-2:]: row for key, row in rows.items()} == {
        # The letters of recording A. AD had its channel in B only, so L is followed by N.
        'AA': ('Base K', 'both'), 'AB': ('Base L', 'both'), 'AD': ('Base ch 6', 'both'), 'AE': ('Base O', 'both'),
        # BB took over channel 7 from AC. Both are in the room map of B.
        'AC': ('Base ch 7a', 'both'), 'BB': ('Base ch 7b', 'B'),
        # Two stations of one recording each. The page says which recording, so each keeps the name it has there.
        'CC': ('Base ch 3', 'A'), 'BC': ('Base ch 3', 'B'),
        # B calls BA "Base N" too, but there it follows AC, which has no channel in B.
        'CA': ('Base N', 'A'), 'BA': ('Base N', 'B')}
    page = compare.render(result)
    assert all(f'>Base station {name}</td>' in page for name in ('K', 'L', 'N', 'O', '6', '7a', '7b', '3'))
    # In a report with hidden IDs a station that only the log names has its letter already.
    a[4]['replay']['timeline'][-1]['base'] = 'Base R'
    assert compare.own_labels(a)['Base R'] == 'Base R'
    a[4]['replay']['timeline'][-1]['base'] = 'Base K'
    assert compare.own_labels(a)['Base K'] == 'Base O'

    # BA is "Base M" in B, but that is AC here.
    a, b = synthetic('first', 'one'), synthetic('second', 'two')
    more_stations(a, AA=0, AB=0, AC=0)
    more_stations(b, AB=0, AC=0, BA=0)
    assert station_rows(compare.analyze(a, b, roles=['left foot'])) == [
        ('Base ch 1', 'both'), ('Base L', 'both'), ('Base M', 'both'), ('Base K', 'A'), ('Base N', 'B')]


def test_a_comparison_calls_a_station_what_its_report_calls_it_with_hidden_ids(run_cli, tmp_path):
    """The labels of the page, of compare.json and of the MCP answer mean the same stations as every other page."""
    from test_origin import zip_with_logs

    run, recording, _ = run_cli
    zip_with_logs(recording, tmp_path / 'session.zip', origin_seen=False)
    folders = [tmp_path / name for name in ('private', 'shared')]
    assert run(folders[0], source=tmp_path / 'session.zip') == 0
    assert run(folders[1], '--anonymize', source=tmp_path / 'session.zip') == 0
    private, shared = map(inventory.report_set, folders)
    place = lambda side: {tuple(row['base_xyz_m']): station for station, row in side[2]['bases'].items()}
    hidden = {station: place(shared)[xyz] for xyz, station in place(private).items()}
    assert sorted(hidden.values()) == ['Base K', 'Base ch 1']
    # A report of an older version called the same station "Base 2". Shared again, it is "Base K" there too.
    older = json.loads(json.dumps(shared).replace('Base K', 'Base 2'))
    hidden['Base 2'] = 'Base K'
    for side in (private, shared, older):
        device = list(side[0]['devices'])[0]
        result = compare.analyze(side, side, [f'A:{device}=B:{device}'])
        for (s, t), row in zip(compare.base_pairs(side, side), result['pairs'][0]['bases'], strict=True):
            assert row['base'] == hidden.get(s or t, s or t)


def hide_ids(side):
    side[0].pop('inputs')
    side[0]['anonymized'] = True
    if 'bases' in side[2]:
        side[2]['bases'] = {f'Base {i}': row for i, row in enumerate(reversed(side[2]['bases'].values()), 1)}
    side[3]['pairs'][0]['base'] = 'Base 2'


def check_room(a, b, expected, reason=None):
    for left, right in ((a, b), (b, a)):
        result = compare.analyze(left, right, roles=['left foot'])
        html = compare.render(result)
        room = result['room']
        assert room['status'] == expected and f'Room: {expected}.' in html
        assert bool(result['warnings']) == ('Room conditions differ.' in html) == (expected == 'differs')
        if expected == 'differs':
            assert reason in room['differences'] and reason in html and result['verdict'] == 'inconclusive'
        elif expected == 'unknown':
            assert not room['differences'] and any(reason in line and line in html for line in room['unknown'])
        else:
            assert not room['differences'] and not room['unknown']
        assert 'hashes' not in html and STATION not in html


@pytest.mark.parametrize('anonymous', [0, 1, 2])
@pytest.mark.parametrize('edit, status, reason', [
    ('reorder', 'same', None), ('retune', 'differs', 'channels'), ('swap', 'differs', 'channels'),
    ('jitter', 'same', None), ('move', 'differs', 'poses'), ('rotate', 'differs', 'poses'),
    ('partial', 'differs', 'channels'), ('boolean', 'unknown', 'channels'),
    ('bad-matrix', 'unknown', 'poses'), ('turn', 'differs', 'poses'),
    ('remove', 'differs', 'base count'), ('missing', 'unknown', 'stations'),
    ('invalid', 'unknown', 'poses'), ('older', 'unknown', 'poses'),
    ('unmeasured', 'unknown', 'channels'), ('ambiguous', 'unknown', 'channels'),
])
def test_room_signature_matrix(anonymous, edit, status, reason):
    a, b = room_pair()
    bases = b[2]['bases']
    first, second = bases.values()
    if edit == 'reorder':
        b[2]['bases'] = dict(reversed(bases.items()))
    elif edit == 'retune':
        first['channel'] = 3
    elif edit == 'swap':
        first['channel'], second['channel'] = second['channel'], first['channel']
    elif edit == 'partial':
        first['channel'] = 3
        second['channel'] = a[2]['bases']['LHB-11223344']['channel'] = 0
    elif edit == 'boolean':
        first['channel'] = True
    elif edit == 'bad-matrix':
        first['rotation'] = [[0, 0, 0]] * 3
    elif edit == 'turn':
        first['rotation'] = [[1, -.00051, 0], [.00051, 1, 0], [0, 0, 1]]
    elif edit == 'jitter':
        first['base_xyz_m'][0] = .0007
        first['rotation'][0][1] = .00023
        first['rotation'][1][0] = -.00023
    elif edit == 'move':
        first['base_xyz_m'][0] = .0035
    elif edit == 'rotate':
        first['rotation'] = [[0, -1, 0], [1, 0, 0], [0, 0, 1]]
    elif edit == 'remove':
        bases.pop('LHB-11223344')
    elif edit == 'missing':
        b[2].pop('bases')
    elif edit == 'invalid':
        first['base_xyz_m'][1] = float('nan')
    elif edit == 'older':
        first.pop('rotation')
    elif edit == 'unmeasured':
        first['channel'] = 0
    elif edit == 'ambiguous':
        second['channel'] = first['channel']
    if anonymous:
        hide_ids(b)
    if anonymous == 2:
        hide_ids(a)
    check_room(a, b, status, reason)


def test_retired_map_stations_do_not_block_a_comparison():
    a, b = room_pair()
    for i, side in enumerate((a, b)):
        row = deepcopy(side[2]['bases']['LHB-11223344'])
        side[2]['bases']['LHB-DEADBEEF'] = dict(row, channel=0, active_s=0.0, base_xyz_m=[9, i, 0])
    check_room(a, b, 'same')
    # Seen by one recording: the station counts again.
    b[2]['bases']['LHB-DEADBEEF'].update(channel=7, active_s=60.0)
    check_room(a, b, 'differs', 'poses')
    for side in (a, b):
        for row in side[2]['bases'].values():
            row.update(channel=0, active_s=0.0)
    b[2]['bases']['LHB-DEADBEEF']['base_xyz_m'] = [9, 0, 0]
    check_room(a, b, 'unknown', 'channels')


def test_physical_ids_only_with_two_private_maps():
    a, b = room_pair()
    b[2]['bases']['LHB-ABCDEF01'] = b[2]['bases'].pop('LHB-11223344')
    check_room(a, b, 'differs', 'IDs')
    a[0]['inputs']['current_room'] = True
    hide_ids(b)
    check_room(a, b, 'same')
    result = compare.analyze(a, b, roles=['left foot'])
    assert 'identity is unknown' in compare.render(result)
    assert any('Current saved room' in line for line in result['room_notes'])
    assert not result['room']['uses_ids']
    assert all(base['side'] != 'both' for base in result['pairs'][0]['bases'])


def test_room_formatting_and_single_base_exposure(run_cli, tmp_path):
    run, source, _ = run_cli
    first, second = tmp_path / 'first', tmp_path / 'second'
    assert run(first) == 0
    room = source.parent / 'roommap.json'
    room.write_text(json.dumps(json.loads(room.read_bytes()), indent=4, sort_keys=True) + '\n')
    assert run(second) == 0
    a, b = report.load_reports(first), report.load_reports(second)
    assert a[0]['inputs']['source_room'] != b[0]['inputs']['source_room']
    out = tmp_path / 'diff'
    archive = pack(tmp_path, source, room.read_bytes())
    assert cli.main(['compare', str(archive), str(second), '--report-a', str(first),
                     '--map', f'A:{DEVICES[0]}=B:{DEVICES[0]}', '--out', str(out)]) == 0
    result = json.loads((out / 'compare.json').read_bytes())
    assert result['room']['status'] == 'same' and not result['warnings']
    assert 'Room: same.' in (out / 'compare.html').read_text(encoding='utf-8')
    assert any('exposure' in w for w in result['reasons'])
    b[2]['bases'][STATION]['channel'] = 3
    assert compare.room_signature(a, b)['differences'] == ['channels']


def test_same_private_and_shared_recording_has_no_room_warning(run_cli, tmp_path, capsys):
    run, _, _ = run_cli
    a, b, out = tmp_path / 'private', tmp_path / 'anonymous', tmp_path / 'comparison'
    assert run(a) == run(b, '--anonymize') == 0
    capsys.readouterr()
    assert cli.main(['compare', str(a), str(b), '--map', f'A:{DEVICES[0]}=B:Tracker 1',
                     '--out', str(out)]) == 0
    result = json.loads((out / 'compare.json').read_bytes())
    console = capsys.readouterr()
    assert 'Warning:' not in console.err and 'identity is unknown' in console.out
    assert not result['warnings'] and 'Room conditions differ.' not in result['reasons']


def test_compare_zip_and_refuse_mixed_reports(run_cli, tmp_path, capsys):
    run, source, _ = run_cli
    a, b = tmp_path / 'one', tmp_path / 'two'
    assert run(a) == 0 and run(b) == 0
    archive = pack(tmp_path, source, (source.parent / 'roommap.json').read_bytes())
    result = tmp_path / 'output'
    args = ['compare', str(archive), str(b), '--report-a', str(a), '--out', str(result), '--anonymize']
    assert cli.main(args) == 1 and not result.exists()
    args.extend(['--map', f'A:{DEVICES[0]}=B:{DEVICES[0]}'])
    assert cli.main(args) == 0
    assert {p.name for p in result.iterdir()} == {'compare.json', 'compare.html'}
    for page in result.iterdir():
        assert not anonymize.SERIAL.search(page.read_text(encoding='utf-8'))
    path = b / 'driver_log.json'
    data = json.loads(path.read_bytes())
    data['session_id'] = 'different'
    path.write_text(json.dumps(data), encoding='utf-8')
    args[args.index('--out') + 1] = str(tmp_path / 'second output')
    assert cli.main(args) == 1 and not (tmp_path / 'second output').exists()
    assert 'different sessions' in capsys.readouterr().err


def test_matching_positions_and_title_do_not_prove_common_origin(run_cli, tmp_path):
    run, _, _ = run_cli
    a, b = tmp_path / 'planted', tmp_path / 'healthy'
    assert run(a) == run(b) == 0
    planted = json.loads((a / 'driver_log.json').read_bytes())
    planted['replay']['losses'] = [dict(device=DEVICES[0], duration_s=4)]
    (a / 'driver_log.json').write_text(json.dumps(planted))
    assert len(report.load_reports(a)[4]['replay']['losses']) == 1
    (a / 'driver_log.json').write_bytes((b / 'driver_log.json').read_bytes())
    assert report.load_reports(a)[4]['replay']['losses'] == []


def test_zip_replay_uses_private_pairs_and_hides_paths(run_cli, tmp_path, capsys, monkeypatch):
    _, source, _ = run_cli
    priorities = []
    run = cli.run_all

    def observe(*args, **kwargs):
        priorities.append(kwargs['replay_priority'])
        return run(*args, **kwargs)

    monkeypatch.setattr(cli, 'run_all', observe)
    archive = pack(tmp_path, source, (source.parent / 'roommap.json').read_bytes())
    out = tmp_path / 'comparison'
    args = ['compare', str(archive), str(archive), '--lhtool', str(source.with_name('fake_lhtool.py')),
            '--anonymize', '--map', f'A:{DEVICES[1]}=B:{DEVICES[1]}', '--out', str(out), '--replay-priority', 'fast']
    assert cli.main(args) == 0
    console = capsys.readouterr()
    assert priorities == ['fast', 'fast']
    assert console.err.count('Replaying recording (fast speed)') == 2
    for secret in (str(tmp_path), source.name, *DEVICES, STATION):
        assert secret not in console.out + console.err
    assert json.loads((out / 'compare.json').read_bytes())['verdict'] == 'inconclusive'


def test_forged_anonymous_flag_and_label_cannot_bypass_share(run_cli, tmp_path):
    run, _, _ = run_cli
    folder = tmp_path / 'shared'
    assert run(folder, '--anonymize') == 0
    forged = 'Tracker 777777'
    for page in folder.glob('*.json'):
        page.write_bytes(page.read_bytes().replace(b'Tracker 1', forged.encode()))
    (folder / 'index.html').write_text('private notes', encoding='utf-8')
    anonymize.apply(folder, {}, shared_recording='Shared session')
    for page in folder.iterdir():
        assert forged.encode() not in page.read_bytes() and b'private notes' not in page.read_bytes()


def test_forged_label_outside_the_roster_is_replaced(run_cli, tmp_path):
    run, _, _ = run_cli
    folder = tmp_path / 'shared'
    assert run(folder, '--anonymize') == 0
    path = folder / 'timeline.json'
    forged = 'Tracker 777777'
    path.write_bytes(path.read_bytes().replace(b'"Tracker 1"', f'"{forged}"'.encode()))
    assert forged in path.read_text(encoding='utf-8')
    anonymize.apply(folder, {}, shared_recording='Shared session')
    for page in folder.iterdir():
        assert forged.encode() not in page.read_bytes()


def test_report_set_checks_a_present_timeline(run_cli, tmp_path):
    run, _, _ = run_cli
    folder = tmp_path / 'report'
    assert run(folder) == 0
    assert len(inventory.report_set(folder)) == 5 and inventory.regenerable(folder)
    path = folder / 'timeline.json'
    original = path.read_bytes()
    data = json.loads(original)
    data['session_id'] = '1' * 16
    report.write_json(path, data)
    with pytest.raises(report.OldReport, match='different sessions'):
        inventory.report_set(folder)
    path.unlink()
    path.mkdir()
    with pytest.raises(report.OldReport):
        inventory.report_set(folder)
    path.rmdir()
    # A set from before the Timeline still reads but is no longer a complete, regenerable set.
    (folder / 'timeline.html').unlink()
    assert len(inventory.report_set(folder)) == 5 and not inventory.regenerable(folder)


def test_desktop_catalog_keeps_loaded_report_and_renders_controls(run_cli, tmp_path):
    pytest.importorskip('imgui_bundle')
    from walkthrough.app.main import App, _run_window
    from walkthrough.app.sessions import Sessions

    _, source, scratch = run_cli
    app = App(tmp_path / 'reports', scratch)
    app.sessions = Sessions(app.reports / 'catalog')
    for name in ('first', 'second'):
        result = cli.run_all(source, tmp_path / name, lhtool=source.with_name('fake_lhtool.py'), scratch_dir=scratch)
        app.load(result)
        catalog.add(app.sessions.folder, source, report_dir=result.out)
        app.sessions.refresh()
        assert app.result is result and not app.error
    assert len(app.sessions.links) == 2 and len(app.sessions.entries) == 1
    _run_window(app, smoke=True)
    assert len(app.sessions.devices) == 2 and not app.error


@pytest.mark.parametrize('devices', [None, [], {}, {'bad': None}, {'bad': {'guess': []}}])
def test_desktop_skips_unverifiable_link(run_cli, tmp_path, devices):
    pytest.importorskip('imgui_bundle')
    from walkthrough.app.main import App, _run_window
    from walkthrough.app.sessions import Sessions

    run, source, scratch = run_cli
    app = App(tmp_path / 'reports', scratch)
    app.sessions = Sessions(tmp_path / 'catalog')
    for name in ('first', 'second'):
        folder = tmp_path / name
        assert run(folder) == 0
        catalog.add(app.sessions.folder, source, report_dir=folder)
    path = folder / 'body_roles.json'
    body = json.loads(path.read_bytes())
    body['devices'] = devices
    path.write_text(json.dumps(body))
    app.sessions.refresh()
    _run_window(app, smoke=True)
    assert not app.error and app.sessions.output is None
    assert len(app.sessions.links) == 1
    assert app.sessions.states[app.sessions.key]['unverifiable_reports'] == [str(folder)]


@pytest.mark.parametrize('failure', ['choose', 'write', 'malformed'])
def test_desktop_comparison_error_balances_disabled_scopes(run_cli, tmp_path, monkeypatch, failure):
    pytest.importorskip('imgui_bundle')
    from test_app_safety import frames, press, wait
    from walkthrough.app.main import App
    from walkthrough.app.sessions import Sessions

    run, source, scratch = run_cli
    app = App(tmp_path / 'reports', scratch)
    app.sessions = Sessions(tmp_path / 'catalog')
    for name in ('first', 'second'):
        folder = tmp_path / name
        assert run(folder) == 0
        catalog.add(app.sessions.folder, source, report_dir=folder)
    app.sessions.refresh()
    app.tab = 'Sessions'

    def denied(*args):
        raise PermissionError('comparison output denied')

    message = 'Could not read the catalog or compare the reports.'
    if failure == 'choose':
        monkeypatch.setattr(app, '_report_output', denied)
    elif failure == 'write':
        monkeypatch.setattr(compare, 'write', denied)
    else:
        path = folder / 'loss_map.json'
        radio = json.loads(path.read_bytes())
        radio['devices'] = None
        report.write_json(path, radio)  # Valid file stamp, malformed readings.
        message = 'Malformed linked report'
    with frames(app) as render:
        press(render, 'Confirm pair and compare')
        wait(app)
        render()
        assert not app.draw_failures
    assert app.error and message in app.status and app.sessions.output is None
    assert 'comparison output denied' not in app.status
    if failure != 'malformed':
        from walkthrough.app.safety import folder

        assert 'comparison output denied' in (folder() / 'details.log').read_text(encoding='utf-8')


def test_shared_channel_bases_keep_distinct_anonymous_labels():
    from walkthrough import anonymize

    labels = anonymize.base_labels(['LHB-00000000', 'LHB-1A2B3C4D', 'LHB-11223344', 'LHB-12345678'], [1, 2, 2, None])
    assert labels == {'LHB-00000000': 'Base ch 1', 'LHB-1A2B3C4D': 'Base ch 2a', 'LHB-11223344': 'Base ch 2b',
                      'LHB-12345678': 'Base K'}
    assert len(set(labels.values())) == 4


def test_comparison_refuses_a_destination_in_or_around_a_catalog(tmp_path):
    from walkthrough import catalog, replay

    library = tmp_path / 'library'
    with catalog.edit(library):
        pass
    for destination in (library, library / 'cmp', tmp_path):
        with pytest.raises(replay.InputError, match='session catalog'):
            catalog.check_location(destination, forbid_catalog=True)
    catalog.check_location(tmp_path / 'elsewhere' / 'cmp', forbid_catalog=True)


def test_console_never_fails_on_names_the_code_page_cannot_show(monkeypatch, capsys):
    import io
    import sys
    from walkthrough import cli

    raw = io.BytesIO()
    stream = io.TextIOWrapper(raw, encoding='cp1252')
    monkeypatch.setattr(sys, 'stdout', stream)
    cli._safe_console()
    print('Recording \u2603 snowman')
    stream.flush()
    assert b'\\u2603' in raw.getvalue()


def test_recompressed_copy_with_identical_paths_is_not_independent(run_cli, tmp_path):
    run, _, _ = run_cli
    a, b = tmp_path / 'one', tmp_path / 'two'
    assert run(a) == 0 and run(b) == 0
    # A recompressed or renamed copy: different file hash, same tracked positions (same session id).
    path = b / 'body_roles.json'
    data = json.loads(path.read_bytes())
    data['inputs']['recording']['sha256'] = 'f' * 64
    report.write_json(path, data)
    out = tmp_path / 'cmp'
    assert cli.main(['compare', str(a), str(b), '--map', f'A:{DEVICES[0]}=B:{DEVICES[0]}', '--out', str(out)]) == 0
    text = (out / 'compare.json').read_text(encoding='utf-8')
    assert 'Identical tracked paths' in text and 'inconclusive' in text


def test_anonymized_summary_never_reuses_tracker_numbers(run_cli, tmp_path):
    # A report's anonymized tracker numbers come from its own roster. The shared catalog summary must not
    # print numbers that could name a different device there.
    run, source, _ = run_cli
    assert run(tmp_path / 'report') == 0
    key, _, _ = catalog.add(tmp_path / 'library', source, report_dir=tmp_path / 'report')
    entries = catalog.read(tmp_path / 'library')
    linked = next(item for item in entries[key]['copies'] if 'report' in item)
    stored = linked['worst_intervals'] = [
        dict(device='Tracker 2', role='right knee', metric='tracking loss', start_s=3., duration_s=.5),
        dict(device='Tracker 3', role='Private Name', metric='missing samples', start_s=7., duration_s=1., missing=3),
        dict(device='Tracker 2', role='right knee', metric='missing samples', start_s=2., duration_s=1., missing=1)]
    shared = catalog.summary(entries)
    row, = json.loads(shared)
    assert 'Tracker' not in shared
    refs = {r['device_ref'] for r in row['worst_intervals']}
    assert refs and all(re.fullmatch(r'session 1 device [A-Z]+', ref) for ref in refs)
    assert len(refs) == len({r['device'] for r in stored})
    assert [(r['device_ref'], r['role']) for r in row['worst_intervals']] == [
        ('session 1 device A', 'right knee'), ('session 1 device B', 'unknown role'),
        ('session 1 device A', 'right knee')]
    assert 'Private Name' not in shared
    # One entry shown alone keeps its number from the full list.
    alone, = json.loads(catalog.summary(entries, 2))
    assert alone['session'] == 2
    assert {r['device_ref'] for r in alone['worst_intervals']} == {'session 2 device A', 'session 2 device B'}


def test_sessions_stale_third_link_and_responsive_jobs(run_cli, tmp_path, monkeypatch):
    pytest.importorskip('imgui_bundle')
    from threading import Event, current_thread, main_thread
    from imgui_bundle import imgui
    from test_app_safety import frames, press, wait
    from walkthrough.app import sessions
    from walkthrough.app.main import App

    run, source, scratch = run_cli
    app = App(tmp_path / 'reports', scratch)
    app.tab = 'Sessions'
    library = app.reports / 'catalog'
    for name in ('first', 'second', 'third'):
        folder = tmp_path / name
        assert run(folder) == 0
        catalog.add(library, source, report_dir=folder)

    with frames(app) as render:
        def during(owner, method, label, cancel=False):
            started, release = Event(), Event()
            original = getattr(owner, method)

            def blocked(*args, **kwargs):
                assert current_thread() is not main_thread()
                started.set()
                assert release.wait(5)
                return original(*args, **kwargs)

            with monkeypatch.context() as patch:
                patch.setattr(owner, method, blocked)
                try:
                    press(render, label)
                    assert started.wait(3)
                    for _ in range(3):
                        render()
                        assert app.busy and app.fraction > 0 and not app.draw_failures
                    if cancel:
                        press(render, 'Cancel')
                finally:
                    release.set()
                wait(app)
                assert not app.draw_failures

        refresh = 'Open or update recording library'
        compare_pair = 'Confirm pair and compare'
        during(catalog, 'status', refresh)
        panel = app.sessions
        assert len(panel.links) == 3 and panel.links[2] not in panel.devices
        during(catalog.extract, 'sha256', refresh, cancel=True)
        assert app.sessions is panel and app.status == 'Cancelled'
        during(catalog, 'linked_report', compare_pair, cancel=True)
        assert panel.output is None and app.status == 'Cancelled'
        during(compare, 'write', compare_pair)
        assert panel.output.is_dir() and not app.error

        combo = imgui.combo
        linked = catalog.linked_report
        with monkeypatch.context() as patch:
            patch.setattr(catalog, 'linked_report', lambda key, item:
                          None if item.get('report') == panel.links[2] else linked(key, item))
            patch.setattr(imgui, 'combo', lambda label, *args:
                          (True, 2) if label == 'Report A' else combo(label, *args))
            render()
            wait(app)
        assert app.error and 'unavailable' in panel.notice and panel.reports == [0, 1]
        for _ in range(4):
            render()
        assert not app.draw_failures and not app.busy
        choose = []
        monkeypatch.setattr(sessions, '_pick_catalog', choose.append)
        press(render, 'Choose catalog folder')
        assert choose == [app]
        press(render, refresh)
        wait(app)
        assert not app.error and not app.sessions.notice


def test_runs_with_identical_positions_are_still_different_sessions(run_cli, tmp_path):
    # Two recordings can replay to the same tracked positions and still differ elsewhere, here in the
    # driver's receiver log. A data file from one must not pass inside the other's report.
    run, recording, _ = run_cli
    other = tmp_path / 'other-source'
    other.mkdir()
    for path in recording.parent.iterdir():
        (other / path.name).write_bytes(path.read_bytes())
    sidecar = other / 'synthetic-room.driver.jsonl.gz'
    import gzip
    with gzip.open(sidecar, 'wt', encoding='utf-8') as stream:
        stream.write(json.dumps({'t': 102., 'event': f'{DEVICES[1]}: connected on Doorman Dongle OHDG-DEADBEEF slot 3'})
                     + '\n')
    first, second = tmp_path / 'first', tmp_path / 'second'
    assert run(first) == 0 and run(second, source=other / recording.name, tool=other / 'fake_lhtool.py') == 0
    a, b = (json.loads((folder / 'loss_map.json').read_bytes()) for folder in (first, second))
    assert a['session_id'] == b['session_id'] and a['recording'] == b['recording'] and a['devices'] != b['devices']
    (first / 'loss_map.json').write_bytes((second / 'loss_map.json').read_bytes())
    with pytest.raises(report.OldReport, match='different sessions'):
        report.load_reports(first)
    # A repeated run of the same inputs still forms one consistent set.
    third = tmp_path / 'third'
    assert run(third) == 0
    (second / 'loss_map.json').write_bytes((third / 'loss_map.json').read_bytes())
    with pytest.raises(report.OldReport):
        report.load_reports(second)
    (third / 'driver_log.json').write_bytes(((tmp_path / 'first') / 'driver_log.json').read_bytes())
    assert len(report.load_reports(third)) == 5


def test_private_file_in_an_anonymized_folder_is_named_as_a_mix(run_cli, tmp_path):
    run, _, _ = run_cli
    private, shared = tmp_path / 'private', tmp_path / 'shared'
    assert run(private) == 0 and run(shared, '--anonymize') == 0
    (shared / 'driver_log.json').write_bytes((private / 'driver_log.json').read_bytes())
    with pytest.raises(report.OldReport) as failure:
        report.load_reports(shared)
    assert 'different sessions' not in str(failure.value)
    assert 'anonymized' in str(failure.value) and str(tmp_path) not in str(failure.value)


def test_missing_page_is_a_plain_report_error(run_cli, tmp_path):
    run, _, _ = run_cli
    folder = tmp_path / 'report'
    assert run(folder, '--anonymize') == 0
    (folder / 'timeline.html').unlink()
    with pytest.raises(report.OldReport) as failure:
        report.load_report_set(folder, pages=('index.html', *(name for name, _ in cli.PAGES)))
    assert 'timeline.html' in str(failure.value) and str(tmp_path) not in str(failure.value)


def test_run_id_covers_the_saved_room_flag(run_cli, tmp_path, monkeypatch):
    # The same room content beside the recording and as the saved-room fallback replays to the same
    # positions. Only body_roles' current_room differs, and that must change the run ID.
    from test_cli import use_saved_room

    run, recording, _ = run_cli
    beside, saved = tmp_path / 'beside', tmp_path / 'saved'
    assert run(beside) == 0
    use_saved_room(recording, tmp_path, monkeypatch)
    assert run(saved) == 0
    a, b = (json.loads((folder / 'body_roles.json').read_bytes()) for folder in (beside, saved))
    assert a['session_id'] == b['session_id'] and a['inputs']['current_room'] != b['inputs']['current_room']
    assert a['run_id'] != b['run_id']
    (beside / 'body_roles.json').write_bytes((saved / 'body_roles.json').read_bytes())
    with pytest.raises(report.OldReport, match='different sessions'):
        report.load_reports(beside)


@pytest.mark.parametrize('anonymous', [False, True])
def test_run_id_is_the_digest_of_the_final_documents(run_cli, tmp_path, anonymous):
    # One canonical order and the documents exactly as written, for private and anonymized reports alike.
    run, _, _ = run_cli
    folder = tmp_path / 'report'
    assert run(folder, *(['--anonymize'] if anonymous else [])) == 0
    documents = {stem: json.loads((folder / f'{stem}.json').read_bytes()) for stem in report.DATA_STEMS}
    runs = {data['run_id'] for data in documents.values()}
    assert len(runs) == 1
    assert runs.pop() == report.run_digest(documents['body_roles']['session_id'], documents)


def test_sessions_guide_counts_the_files_of_a_report_set():
    from walkthrough import inventory

    words = {5: 'five', 6: 'six', 7: 'seven', 8: 'eight', 9: 'nine', 10: 'ten'}
    guide = (Path(__file__).resolve().parents[1] / 'docs' / 'sessions.md').read_text(encoding='utf-8')
    json_files, pages = words[len(inventory.DATA)], words[len(inventory.PAGES)]
    assert f'all {json_files} JSON files' in guide and f'all {pages} HTML pages and {json_files} JSON files' in guide
    # The loader checks reused pages for the schema tag only, and the guide must not claim more.
    assert 'checked against the session ID only' not in guide
