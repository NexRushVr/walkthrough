"""Privacy checks across the complete report folder and the interfaces that share it."""

import json
import re
import zipfile

import pytest

from fixtures.make_synthetic import DEVICES, replay_inputs
from test_cli import run_cli
from walkthrough import anonymize, catalog, cli, radio_page, replay


# Include compact capture names, formatted log stamps and epoch seconds through nanoseconds.
# Elapsed minutes:seconds in the Timeline are useful and must remain available.
CLOCK = re.compile(r'20\d\d-\d\d-\d\d|20\d{6}-\d{6}|May 08 2025|\d\d:\d\d:\d\d|'
                   r'(?<![\w.])[12]\d{9}(?:\d{3}){0,3}(?!\w)|07:17|22:37')


def check_files(*folders):
    files = {p.relative_to(folder.parent): p.read_text(encoding='utf-8')
             for folder in folders for p in folder.rglob('*') if p.is_file()}
    assert files
    assert not {name: CLOCK.findall(text) for name, text in files.items() if CLOCK.search(text)}


@pytest.fixture
def dated_zip(run_cli, tmp_path, request):
    log = getattr(request, 'param', 'vrserver.txt')
    raw, tool = replay_inputs(tmp_path / 'dated', start=1746728621.,
                              model='Sensor 2025-05-12' if log == 'sidecar' else 'Sensor')
    with tool.open('a', encoding='utf-8') as script:
        script.write(f'print(json.dumps(dict(t=1746728628.5, serial="{DEVICES[1]}", event="Resetting tracking")))\n')
    archive = raw.with_name('zqprivate-20250508-182341.zip')
    name = 'recording-20250508-182341'
    connections = ''.join(f'Thu May 08 2025 {time} [Info] - lighthouse: [INFO] '
                          f'{DEVICES[1]}: connected to receiver {receiver}\n'
                          for time, receiver in [('18:23:41.123', 'OHDG-11223344'), ('18:27:09.456', 'OHDG-DEADBEEF')])
    previous = f'Thu May 08 2025 16:14:32.789 [Info] - lighthouse: [INFO] {DEVICES[1]}: tracking -> lost\n'
    room = json.loads(raw.with_name('roommap.json').read_bytes())
    with zipfile.ZipFile(archive, 'x') as bundle:
        bundle.write(raw, f'recording/{name}.lhraw')
        bundle.writestr('config/roommap.json', json.dumps(dict(room, timestamp=1746728123456)))
        bundle.writestr('info.txt', 'recording: recording-20250508-165938-last.lhraw\n')
        bundle.writestr('logs/openhouse.txt', f'2025-05-08 17:53:19.876 [INFO] {DEVICES[1]}: tracking -> lost\n')
        bundle.writestr('steamvr/vrserver.previous.txt', previous + (connections if log == 'previous' else ''))
        if log != 'previous':
            bundle.writestr('steamvr/vrserver.txt', connections)
        if log == 'sidecar':
            bundle.write(raw.with_suffix('.driver.jsonl.gz'), f'recording/{name}.driver.jsonl.gz')
    return archive, tool, log


@pytest.mark.parametrize('dated_zip', ['vrserver.txt', 'previous', 'sidecar'], indirect=True)
def test_anonymous_files_have_no_wall_clock(dated_zip, run_cli, tmp_path, capsys):
    archive, tool, log = dated_zip
    run, _, _ = run_cli
    reflections = tmp_path / 'reflections.json'
    reflections.write_text(json.dumps(dict(marks=[dict(device_id='2025-05-09 19:44:53', place=[0, 1, -1],
                                                       reflected_hits=3)])))
    private = tmp_path / 'private'
    assert run(private, source=archive, tool=tool) == 0
    receiver = json.loads((private / 'loss_map.json').read_bytes())['devices'][DEVICES[1]]['later_receiver']
    assert (receiver is None) == (log == 'sidecar')
    if receiver:
        assert receiver['time'] == '2025-05-08 18:27:09.456'
        assert receiver['others'] == [['2025-05-08 18:23:41.123', 'OHDG-11223344']]
    library = tmp_path / 'library'
    catalog.add(library, archive, report_dir=private, confirmation=(DEVICES[1], 'right hand'))
    capsys.readouterr()
    for kind in ('fresh', 'reused'):
        out = tmp_path / kind
        assert run(out, '--anonymize', '--catalog', str(library), '--reflections', str(reflections),
                   source=archive, tool=tool) == 0
        console = capsys.readouterr()
        assert ('Using saved analysis' in console.err) == (kind == 'reused')
        assert not CLOCK.search(console.out + console.err)
    check_files(tmp_path / 'fresh', tmp_path / 'reused')
    for out in (tmp_path / 'fresh', tmp_path / 'reused'):
        assert set(cli.OUTPUT_FILES) <= {p.name for p in out.iterdir()}
        events = json.loads((out / 'driver_log.json').read_bytes())
        assert all(events[key]['timeline'] for key in ('previous', 'current', 'replay'))
        assert any(row['t'] == 7.45 for row in events['replay']['timeline'])
        row = json.loads((out / 'loss_map.json').read_bytes())['devices']['Tracker 2']
        if receiver:
            later = row['later_receiver']
            assert 'time' not in later and later['dongle'] == 'Receiver B'
            assert later['others'] == [[None, 'Receiver A']]
        else:
            assert 'Receiver' in row['receiver']


def test_old_model_metadata_cannot_reintroduce_dates_or_epochs():
    for value in ('Sensor 2025-05-12', 'Sensor 20250508-182341', 'Sensor 1746728621123'):
        data = anonymize.apply(None, {}, data={'model': value})
        assert data['model'] == anonymize.UNKNOWN_MODEL


def test_anonymous_app_and_copy_hide_clock(dated_zip, tmp_path, monkeypatch):
    pytest.importorskip('imgui_bundle')
    pytest.importorskip('websocket')
    from test_app_smoke import wait_for_worker
    from walkthrough.app import share
    from walkthrough.app.main import App

    archive, tool, _ = dated_zip
    monkeypatch.setattr(share, 'find_edge', lambda: None)
    app = App(tmp_path / 'reports', tmp_path / 'scratch', anonymize=True)
    app.lhtool = tool
    app.start_recording(archive)
    wait_for_worker(app)
    assert not app.error and app.result.anonymized
    check_files(app.result.out)
    app._start_share(tmp_path / 'copies')
    wait_for_worker(app)
    assert not app.error
    check_files(app.shared_path)


def test_mcp_snapshot_hides_receiver_clock(dated_zip, tmp_path):
    pytest.importorskip('mcp.server.mcpserver')
    from walkthrough import mcp_server

    archive, tool, _ = dated_zip
    result = cli.run_all(archive, tmp_path / 'private', lhtool=tool)
    assert '18:23:41' in json.dumps(mcp_server._snapshot(result.out, False).reports)
    snapshot = mcp_server._snapshot(result.out, True)
    assert not CLOCK.findall(json.dumps([snapshot.reports, snapshot.optional]))


def test_radio_report_hides_readings_and_period_times(run_cli, tmp_path, capsys):
    log = tmp_path / 'radio.txt'
    log.write_text('2025-05-08 18:23:41.123 [INFO] Doorman Dongle OHDG-DEADBEEF channels (30 s): '
                   'home 001F, mask 001F (5/5 on), avg loss%: 2404=5 2409=1 2414=3 2419=2 2424=1\n')
    out = tmp_path / 'radio'
    args = [str(log), '--morning', '07:17', '--evening', '22:37', '--anonymize']
    assert cli.main(['radio', 'report', *args, '--out', str(out)]) == 0
    assert json.loads((out / 'radio_history.json').read_bytes())['clock']
    check_files(out)
    assert cli.main(['radio', 'suggest', *args]) == 0
    assert not CLOCK.search(capsys.readouterr().out)


def contents(folder):
    return {p.relative_to(folder): p.read_bytes() if p.is_file() else None for p in folder.rglob('*')}


@pytest.mark.parametrize('kind', ['run', 'radio', 'compare', 'demo', 'copy'])
def test_library_first_refuses_before_writing(run_cli, tmp_path, capsys, monkeypatch, kind):
    _, source, _ = run_cli
    folder = tmp_path / 'library'
    catalog.add(folder, source)
    (folder / 'keep.txt').write_text('unchanged')
    before = contents(folder)
    if kind == 'copy':
        pytest.importorskip('websocket')
        from walkthrough.app import share, safety

        monkeypatch.setattr(share, 'find_edge', lambda: None)
        result = cli.run_all(source, tmp_path / 'private', lhtool=source.with_name('fake_lhtool.py'))
        with pytest.raises(replay.InputError) as failure:
            share.export(result, folder, tmp_path / 'work')
        assert not (tmp_path / 'work').exists()
        message = safety.failure('share', failure.value)
    else:
        def unexpected(*args, **kwargs):
            pytest.fail('The destination must be checked before replay or a history update')

        monkeypatch.setattr(replay, 'prepare', unexpected)
        monkeypatch.setattr(radio_page.radio_history, 'update_history', unexpected)
        args = {'run': ['run', str(source), '--anonymize'], 'demo': ['demo', '--no-cache'],
                'radio': ['radio', 'report', '--anonymize'],
                'compare': ['compare', str(source), str(source), '--anonymize']}
        assert cli.main([*args[kind], '--out', str(folder)]) == 1
        message = capsys.readouterr().err
    assert re.search('private library|session catalog', message, re.I)
    assert contents(folder) == before


@pytest.mark.parametrize('name', ['index.html', 'body_roles.json', 'radio_history.json', 'RADIO_HISTORY.HTML',
                                  'compare.json', 'compare.html', 'room3d.html'])
def test_report_first_refuses_library(run_cli, tmp_path, name):
    _, source, _ = run_cli
    out = tmp_path / 'report'
    out.mkdir()
    (out / name).write_text('existing report')
    before = contents(out)
    with pytest.raises(replay.InputError, match='report folder'):
        catalog.add(out, source)
    assert contents(out) == before


def test_radio_writer_rejects_library(tmp_path):
    (tmp_path / 'sessions.json').write_text('{}')
    before = contents(tmp_path)
    with pytest.raises(replay.InputError, match='private library|session catalog'):
        radio_page.write([], tmp_path, anonymous=True)
    assert contents(tmp_path) == before


@pytest.mark.parametrize('command', [
    ['ab', 'compare', 'zqprivate.csv'], ['ab', 'record', '--label', 'zqprivate', '--dir', 'blocked'],
    ['run', 'zqprivate.zip'], ['compare', 'zqprivate.zip', 'other.zip'],
    ['catalog', 'add', 'zqprivate.zip'], ['catalog', 'show', 'zqprivate'], ['catalog', 'list'],
    ['radio', 'report', 'zqprivate.txt', '--out', 'out'], ['radio', 'suggest', 'zqprivate.txt'],
    ['radio', 'import', 'zqprivate.txt'], ['radio', 'watch', '--log', 'zqprivate.txt'],
])
def test_anonymous_command_errors_hide_paths(run_cli, tmp_path, monkeypatch, capsys, command):
    from walkthrough import ab

    monkeypatch.chdir(tmp_path)
    missing = tmp_path / 'zqprivate.csv'

    def fail(*args):
        raise FileNotFoundError(2, 'File not found', str(missing))

    if command[:2] == ['ab', 'record']:
        monkeypatch.setattr(ab, 'local_path', fail)
    monkeypatch.setattr(catalog, 'read', fail)
    assert cli.main([*command, '--anonymize']) == 1
    output = capsys.readouterr()
    text = output.out + output.err
    assert 'walkthrough:' in text and 'zqprivate' not in text and str(tmp_path) not in text
    if command[0] == 'ab':
        assert 'CSV' in text


@pytest.mark.parametrize('x,code', [('zqprivate', 1), ('0', 0)])
def test_ab_compare_hides_bad_csv_values(tmp_path, capsys, x, code):
    from walkthrough import ab

    path = tmp_path / 'zqprivate.csv'
    path.write_text(','.join(ab.COLUMNS) + f'\n0,{DEVICES[1]},zqprivate,1,200,{x},0,1,1,0,0,0\n')
    assert cli.main(['ab', 'compare', str(path), '--anonymize']) == code
    output = capsys.readouterr()
    assert 'zqprivate' not in output.out + output.err
    assert 'CSV' in output.err if code else 'unknown Tracker 1' in output.out


def test_anonymous_default_is_generic_and_unique(dated_zip, tmp_path, monkeypatch, capsys):
    archive, tool, _ = dated_zip
    monkeypatch.chdir(tmp_path)
    args = ['run', str(archive), '--lhtool', str(tool)]
    for count in (1, 2):
        assert cli.main([*args, '--anonymize']) == 0
        outputs = list(tmp_path.glob('*/index.html'))
        assert len(outputs) == count
        assert all(re.fullmatch('walkthrough-[0-9a-f]+', page.parent.name) for page in outputs)
        console = capsys.readouterr()
        assert 'zqprivate' not in console.out + console.err
    assert cli.main(args) == 0
    assert (tmp_path / (archive.stem + '-walkthrough') / 'index.html').exists()


def test_anonymous_compare_hides_build_but_matches_private_ids(dated_zip, tmp_path, monkeypatch, capsys):
    source, tool, _ = dated_zip
    monkeypatch.setattr(replay, 'live_driver_build', lambda: replay.Build('2.1.7', 'ba5eba11'))
    monkeypatch.setattr(replay, '_lhtool_candidates', lambda: [])
    args = ['compare', str(source), str(source), '--map', f'A:{DEVICES[1]}=B:{DEVICES[1]}',
            '--out', str(tmp_path / 'comparison')]
    assert cli.main(args) == 1
    assert 'ba5eba1' in capsys.readouterr().err
    assert cli.main([*args, '--anonymize']) == 1
    output = capsys.readouterr()
    assert '2.1.7' in output.err and 'lhtool' in output.err and 'ba5eba1' not in output.err + output.out
    assert cli.main([*args, '--anonymize', '--lhtool', str(tool)]) == 0
    check_files(tmp_path / 'comparison')


def test_only_known_hardware_is_shared(run_cli, tmp_path):
    raw, tool = replay_inputs(tmp_path / 'models', model='Tracker 08-05-2025')
    # Same length as controller so the endpoint header stays intact.
    source = raw.with_name('zqprivate.lhraw')
    source.write_bytes(raw.read_bytes().replace(b'controller', b'D:/zqpriv/'))
    private = cli.run_all(source, tmp_path / 'private', lhtool=tool)
    assert 'D:/zqpriv/' in (private.out / 'body_roles.json').read_text()
    for name in ('fresh', 'cached'):
        out = tmp_path / name
        cli.run_all(source, out, True, lhtool=tool)
        row = json.loads((out / 'body_roles.json').read_bytes())['devices']['Tracker 2']
        assert (row['hardware_class'], row['model']) == ('unknown', anonymize.UNKNOWN_MODEL)
        assert all(b'zqpriv' not in text and b'08-05-2025' not in text for text in contents(out).values())
    anonymize.apply(private.out, private.share_labels, shared_recording='Shared session')
    assert all(b'zqpriv' not in text and b'08-05-2025' not in text for text in contents(private.out).values())


def test_product_names_are_matched_in_full():
    for model in ('VIVE Tracker 3.0', 'Tundra Tracker', 'Index Controller', 'Utah MP', 'VIVE Tracker 3.0 MV',
                  'Knuckles Left', 'Beyond', 'Bigscreen Beyond 2e', 'Quest 3S', 'Meta Quest Pro', 'Oculus Quest2',
                  'Synthetic headset', 'Synthetic hand', 'Demo headset', 'Demo wand', 'Demo puck'):
        data = dict(model=model, hardware_class='tracker')
        assert anonymize.apply(None, {}, data=data) == data
    for model in ('zqprivate.lhraw ba5eba11', 'VIVE Tracker 3.0 zqprivate', 'Beyond zqprivate', 'Tracker 08-05-2025'):
        data = anonymize.apply(None, {}, data=dict(model=model, hardware_class='zqprivate'))
        assert data == dict(model=anonymize.UNKNOWN_MODEL, hardware_class='unknown')


def test_anonymous_sections_omit_extra_fields(run_cli, tmp_path):
    pytest.importorskip('mcp.server.mcpserver')
    from walkthrough import mcp_server, report

    run, _, _ = run_cli
    folder = tmp_path / 'private'
    assert run(folder) == 0
    for stem in report.DATA_STEMS:
        path = folder / f'{stem}.json'
        data = json.loads(path.read_bytes())
        data['note'] = 'D:/zqprivate'
        if stem == 'body_roles':
            row = data['devices'][DEVICES[1]]
            row.update(note='zqprivate', model='zqprivate.lhraw ba5eba11', hardware_class='zqprivate')
            row['evidence']['path'] = 'zqprivate'
        if stem == 'timeline':
            data['devices'][DEVICES[0]]['bins'][0]['note'] = 'zqprivate'
        path.write_text(json.dumps(data))
    assert mcp_server._snapshot(folder, False).reports[0]['note'] == 'D:/zqprivate'
    shared = mcp_server._snapshot(folder, True)
    assert 'zqprivate' not in json.dumps([shared.reports, shared.optional])
    assert {row['hardware_class'] for row in shared.reports[0]['devices'].values()} == {'hmd', 'unknown'}


@pytest.mark.parametrize('origin', [None, 0., 100., 1746728621.])
def test_replay_event_without_origin_has_unknown_time(tmp_path, origin):
    import numpy as np
    from walkthrough import driver_log

    cache = tmp_path / 'cache.npz'
    states = [] if origin is None else [[origin, DEVICES[0], 'tracking']]
    np.savez(cache, states=json.dumps(states), info=json.dumps(dict(capture_start=100.)), elapsed=30.)
    events = tmp_path / 'stdout.jsonl'
    events.write_text(json.dumps(dict(t=1746728628.5, serial=DEVICES[0], event='Resetting tracking')))
    driver_log.run(cache, tmp_path, 'synthetic', stdout=events)
    section = json.loads((tmp_path / 'driver_log.json').read_bytes())['replay']
    assert next(row['t'] for row in section['timeline'] if row['kind'] == 'reset') is None
    assert section['events_per_minute'] == []
    assert '17467286' not in json.dumps(section)


def test_sharing_old_replay_without_origin_hides_absolute_time(tmp_path):
    from walkthrough import driver_log

    events = driver_log.breakdown([(1746728628.5, DEVICES[0], 'Resetting tracking')], [])
    path = tmp_path / 'driver_log.json'
    path.write_text(json.dumps(dict(replay=events)))
    anonymize.apply(tmp_path, {}, shared_recording='Shared session')
    section = json.loads(path.read_bytes())['replay']
    assert section['timeline'][0]['t'] is None and section['events_per_minute'] == []


@pytest.mark.parametrize('options', [(), ('--no-cache',), ('--keep-scratch',)])
def test_empty_replay_is_refused_with_or_without_cache(run_cli, tmp_path, options):
    run, source, _ = run_cli
    tool = source.with_name('empty.py')
    tool.write_text("import json\nopen('trace.jsonl', 'x').write('{}\\n')\n"
                    f"print(json.dumps(dict(t=1746728628.5, serial='{DEVICES[0]}', event='Resetting tracking')))\n")
    out = tmp_path / 'report'
    assert run(out, '--anonymize', *options, tool=tool) == 1
    assert not out.exists()


@pytest.mark.parametrize('kind', ['run', 'radio'])
@pytest.mark.parametrize('private', ['recording', 'library', 'report'])
def test_anonymous_destination_must_be_empty(run_cli, tmp_path, monkeypatch, capsys, kind, private):
    run, source, _ = run_cli
    out = tmp_path / 'out'
    out.mkdir()
    if private == 'library':
        catalog.add(out / 'library', source)
    elif private == 'recording':
        (out / 'zqprivate.lhraw').write_bytes(source.read_bytes())
    else:
        (out / ('body_roles.json' if kind == 'radio' else 'radio_history.json')).write_text('private')
    before = contents(out)

    def unexpected(*args, **kwargs):
        pytest.fail('Check the destination before replay or a history update')

    monkeypatch.setattr(replay, 'prepare', unexpected)
    monkeypatch.setattr(radio_page.radio_history, 'update_history', unexpected)
    code = (run(out, '--anonymize') if kind == 'run'
            else cli.main(['radio', 'report', '--anonymize', '--out', str(out)]))
    assert code == 1
    message = capsys.readouterr().err
    assert 'empty folder' in message and 'zqprivate' not in message
    assert contents(out) == before


@pytest.mark.parametrize('nested', [False, True])
def test_anonymous_output_refuses_kept_scratch_before_replay(run_cli, tmp_path, nested):
    run, _, _ = run_cli
    out = tmp_path / 'out'
    scratch = out / 'scratch' if nested else out
    assert run(out, '--anonymize', '--keep-scratch', '--scratch-dir', str(scratch)) == 1
    assert not out.exists()


@pytest.mark.parametrize('kind', ['run', 'radio'])
def test_anonymous_destination_rechecked_before_publication(run_cli, tmp_path, kind):
    _, source, _ = run_cli
    out = tmp_path / 'out'
    out.mkdir()

    def late_file():
        (out / 'private.txt').write_text('private')

    with pytest.raises(replay.InputError, match='empty folder'):
        if kind == 'run':
            cli.run_all(source, out, True, lhtool=source.with_name('fake_lhtool.py'),
                        on_progress=lambda stage, _: late_file() if stage == 'Writing reports' else None)
        else:
            radio_page.write([], out, anonymous=True, cancel=late_file)
    assert list(out.iterdir()) == [out / 'private.txt']


def test_unrelated_parent_sessions_allows_reports(run_cli, tmp_path):
    run, source, _ = run_cli
    parent = tmp_path / 'other'
    parent.mkdir()
    (parent / 'sessions.json').write_text('{"app":"music","sessions":[]}')
    assert run(parent / 'out', '--anonymize') == 0
    assert radio_page.write([], parent / 'radio', anonymous=True).exists()
    catalog.check_location(parent / 'comparison', forbid_catalog=True)
    with pytest.raises(replay.InputError, match='private library'):
        catalog.check_report_folder(parent)
    library = tmp_path / 'library'
    catalog.add(library, source)
    # Even a catalog larger than the header check is recognized.
    path = library / 'sessions.json'
    path.write_bytes(path.read_bytes() + b' ' * 8192)
    with pytest.raises(replay.InputError, match='private library'):
        radio_page.write([], library / 'report', anonymous=True)
    assert not (library / 'report').exists()


@pytest.mark.parametrize('stem', ['timeline', 'role_map'])
def test_mcp_optional_stamps_only_required_for_comparison(run_cli, tmp_path, stem):
    pytest.importorskip('mcp.server.mcpserver')
    from walkthrough import mcp_server, report

    run, _, _ = run_cli
    folder = tmp_path / 'private'
    assert run(folder) == 0
    with (folder / f'{stem}.json').open('ab') as stream:
        stream.write(b' ')
    assert mcp_server._snapshot(folder, True).optional[stem]
    with pytest.raises(report.OldReport, match='changed or is damaged'):
        mcp_server._snapshot(folder, True, verdict=True)
