from html import escape
import json
import re

import numpy as np
import pytest

from walkthrough import anonymize, cli, inventory, loss_map, report, room3d
from fixtures.make_synthetic import DEVICES, STATION
from test_cli import run_cli


def test_anonymized_has_no_serials(run_cli, tmp_path):
    run, recording, _ = run_cli
    out = tmp_path / 'share'
    reflections = tmp_path / 'reflections.json'
    reflections.write_text(json.dumps({'marks': [
        {'place': [0., 1., -1.], 'reflected_hits': 3, 'device_id': 'LHR-DEADBEEF'}
    ]}), encoding='utf-8')
    assert run(out, '--anonymize', '--reflections', str(reflections)) == 0
    for path in out.iterdir():
        content = path.read_bytes()
        assert recording.stem.encode('utf-8') not in content, path.name
        assert not re.search(rb'LH[RB]-[0-9A-F]{8}|OHDG-', content, re.I), path.name
        assert b'TEST-RADIO-A' not in content, path.name
        if path.suffix == '.json':
            analysis = json.loads(content)
            assert analysis['recording'] == 'Shared session', path.name
            assert {'inputs', 'driver_sidecar', 'receiver_log'}.isdisjoint(analysis), path.name
    assert '<p class="sub">Shared session</p>' in (out / 'index.html').read_text(encoding='utf-8')
    roles = json.loads((out / 'body_roles.json').read_bytes())
    assert roles['head_device'] == 'Tracker 1'
    assert set(roles['devices']) == {'Tracker 1', 'Tracker 2'}
    loss = json.loads((out / 'loss_map.json').read_bytes())
    assert set(loss['stations']) == {'Base ch 1'}
    assert loss['devices']['Tracker 2']['receiver'] == 'Receiver A slot 2 / Receiver B'
    assert STATION[-4:] not in (out / 'loss_map.html').read_text(encoding='utf-8')
    room = (out / 'room3d.html').read_text(encoding='utf-8')
    assert all(serial not in room for serial in DEVICES)
    assert '"device":"Tracker 3"' in room


def test_a_shared_copy_of_an_older_version_is_shared_again_with_todays_names(run_cli, tmp_path):
    """It holds "Base 2" for its second station without a known channel, next to "Base ch 1" for channel 1."""
    from test_origin import zip_with_logs

    run, recording, _ = run_cli
    zip_with_logs(recording, tmp_path / 'session.zip', origin_seen=False)
    out = tmp_path / 'share'
    assert run(out, '--anonymize', source=tmp_path / 'session.zip') == 0
    data = {path: json.loads(path.read_bytes()) for path in out.glob('*.json')}
    assert set(data[out / 'occlusion_map.json']['bases']) == {'Base ch 1', 'Base K'}

    def names():
        origin = json.loads((out / 'driver_log.json').read_bytes())['room_origin']['replay']['base']
        page = (out / 'index.html').read_text(encoding='utf-8')
        return origin, 'this room (base station K) was not seen' in page, 'Base ' in page.replace('Base station', '')

    assert names() == ('Base K', True, False)
    anonymize.apply(out, {})  # shared again, a copy of this version keeps its names
    assert names() == ('Base K', True, False)
    older = {path: json.loads(json.dumps(item).replace('Base K', 'Base 2')) for path, item in data.items()}
    run_id = report.run_digest(older[out / 'body_roles.json']['session_id'], {path.stem: item for path, item in older.items()})
    for path, item in older.items():
        report.write_json(path, dict(item, run_id=run_id))
    restamp_room(out, lambda room: room.update(json.loads(json.dumps(room).replace('Base K', 'Base 2')), run_id=run_id))
    assert names()[0] == 'Base 2'
    anonymize.apply(out, {})
    assert names() == ('Base K', True, False)
    assert 'Base 2' not in ''.join(path.read_text(encoding='utf-8') for path in out.glob('*.*'))

    # A log can name a station that is not in the room. The older version called it "Base 1".
    for name, today in (('Base 1', 'Base L'), ('Base M', 'Base M')):
        path = out / 'driver_log.json'
        item = json.loads(path.read_bytes())
        item['room_origin']['replay']['base'] = name
        report.write_json(path, item)
        anonymize.apply(out, {})
        assert names()[0] == today


def test_numeric_receiver_label_preserves_report_numbers(run_cli, tmp_path):
    import gzip

    run, recording, _ = run_cli
    sidecar = recording.with_suffix('.driver.jsonl.gz')
    event = {'t': 101., 'event': f'{DEVICES[1]}: connected to receiver 0'}
    with gzip.open(sidecar, 'wt', encoding='utf-8') as stream:
        stream.write(json.dumps(event) + '\n')
    out = tmp_path / 'share'
    assert run(out, '--anonymize') == 0
    loss = json.loads((out / 'loss_map.json').read_bytes())
    assert loss['devices']['Tracker 2']['receiver'] == 'Receiver A'
    assert loss['devices']['Tracker 2']['received'] == 0
    room = (out / 'room3d.html').read_text(encoding='utf-8')
    assert 'const all = \'\';' in room
    assert '"channel":1' in room


def rename(monkeypatch, device=None, receiver=None):
    """Give the synthetic session a different device or receiver name before the reports are built."""
    build = cli.extract.build

    def renamed(*args):
        cache = build(*args)
        with np.load(cache) as source:
            arrays = {name: source[name] for name in source.files}
        info = json.loads(str(arrays['info']))
        if device is not None:
            for field in ('devices', 'device_order'):
                info[field] = [device if name == DEVICES[1] else name for name in info.get(field, info['devices'])]
        arrays['info'] = np.array(json.dumps(info))
        with open(cache, 'wb') as stream:
            np.savez_compressed(stream, **arrays)
        return cache

    monkeypatch.setattr(cli.extract, 'build', renamed)
    if receiver is not None:
        render = loss_map.run

        def run(cache, out, *args, **kwargs):
            result = render(cache, out, *args, **kwargs)
            path = out / 'loss_map.json'
            path.write_text(path.read_text(encoding='utf-8').replace('TEST-RADIO-A', receiver), encoding='utf-8')
            return result

        monkeypatch.setattr(loss_map, 'run', run)


def room_data(out):
    return json.loads(anonymize.ROOM_DATA.search((out / 'room3d.html').read_text(encoding='utf-8'))[2])


@pytest.mark.parametrize('name', ['LHR-ZZTRACKER', 'lhr-lower_case-9', 'VENDOR_puck.7', 'A&B<tracker>9', '31415926',
                                  'Tracker 834921', 'Base ch 99', 'Receiver Willow'])
def test_unusual_device_names_do_not_reach_the_reports(run_cli, tmp_path, monkeypatch, name):
    run, _, _ = run_cli
    rename(monkeypatch, device=name)
    out = tmp_path / 'share'
    assert run(out, '--anonymize') == 0
    for path in out.iterdir():
        content = path.read_text(encoding='utf-8').lower()
        assert name.lower() not in content and escape(name.lower()) not in content, path.name
    assert {row['id'] for row in room_data(out)['paths']} == {'Tracker 1', 'Tracker 2'}


@pytest.mark.parametrize('name', ['import', 'const', 'Room', 'Fewer', '0.29', 'devices'])
@pytest.mark.parametrize('kind', ['device', 'receiver'])
def test_ordinary_words_as_names_leave_pages_intact(run_cli, tmp_path, monkeypatch, kind, name):
    run, _, _ = run_cli
    baseline, out = tmp_path / 'baseline', tmp_path / 'share'
    with monkeypatch.context() as patch:
        rename(patch, **{kind: 'LHR-00000000' if kind == 'device' else 'TEST-RADIO-A'})
        assert run(baseline, '--anonymize') == 0
    rename(monkeypatch, **{kind: name})
    assert run(out, '--anonymize') == 0
    assert inventory.regenerable(baseline) and inventory.regenerable(out)
    for folder in (baseline, out):
        # The published run ID is the digest of the redacted documents, checked before it is normalized away.
        documents = {stem: json.loads((folder / f'{stem}.json').read_bytes()) for stem in report.DATA_STEMS}
        session = documents['body_roles']['session_id']
        assert {data['run_id'] for data in documents.values()} == {report.run_digest(session, documents)}
    for path in baseline.iterdir():
        # A different receiver letter also changes the digest. Check both before normalizing.
        pages = []
        for folder in (baseline, out):
            text = (folder / path.name).read_text(encoding='utf-8')
            text = re.sub(r'("walkthrough_sha256":"|name="walkthrough-sha256" content=")[0-9a-f]{64}', r'\1', text)
            text = re.sub(r'("run_id":")[0-9a-f]{16}', r'\1', text)  # a digest of the redacted files
            pages.append(re.sub(r'Receiver [A-Z]\b', 'Receiver', text))
        assert pages[0] == pages[1], path.name


def test_reflections_text_is_not_kept(run_cli, tmp_path):
    run, _, _ = run_cli
    reflections = tmp_path / 'reflections.json'
    reflections.write_text(json.dumps({
        'surfaces': [{'id': 'my wall', 'facing': 'secret', 'hull_world': [[0, 0, 0], [1, 0, 0], [0, 1, 0]],
                      'points_sample': [[0, 0, 0]]}],
        'marks': [{'place': [0., 1., -1.], 'reflected_hits': 3, 'device_id': '<my puck>'}]}), encoding='utf-8')
    out = tmp_path / 'share'
    assert run(out, '--anonymize', '--reflections', str(reflections)) == 0
    layer = room_data(out)['reflections']
    assert [row['label'] for row in layer['surfaces']] == ['Surface 1']
    assert layer['hits'][0]['label'].startswith('Surface 1 ') and layer['hits'][-1]['device'] == 'Tracker 3'
    assert not {'my wall', 'secret', 'my puck'} & {w for w in ('my wall', 'secret', 'my puck')
                                                  if w in json.dumps(layer)}


def test_leftover_identifier_stops_the_report(run_cli, tmp_path, monkeypatch):
    run, _, _ = run_cli
    monkeypatch.setattr(anonymize.occlusion_map, 'render', lambda *_, **__: f'<p>{STATION}</p>')
    out = tmp_path / 'share'
    assert run(out, '--anonymize') == 1
    assert not out.exists()


@pytest.mark.parametrize('name', ['Receiver Willow', 'Tracker 834921'])
def test_label_shaped_receiver_names_do_not_reach_the_reports(run_cli, tmp_path, monkeypatch, name):
    run, _, _ = run_cli
    rename(monkeypatch, receiver=name)
    out = tmp_path / 'share'
    assert run(out, '--anonymize') == 0
    for path in out.iterdir():
        content = path.read_text(encoding='utf-8').lower()
        assert name.lower() not in content, path.name


@pytest.mark.parametrize('device_id', ['Tracker 834921', 'Receiver Willow'])
def test_label_shaped_reflection_ids_are_replaced_and_survive_share(run_cli, tmp_path, monkeypatch, device_id):
    pytest.importorskip('websocket')
    from walkthrough.app import share

    run, _, _ = run_cli
    reflections = tmp_path / 'reflections.json'
    reflections.write_text(json.dumps({
        'surfaces': [{'id': 'wall', 'facing': None, 'hull_world': [[0, 0, 0], [1, 0, 0], [0, 1, 0]],
                      'points_sample': [[0, 0, 0]]}],
        'marks': [{'place': [0., 1., -1.], 'reflected_hits': 3, 'device_id': device_id}]}), encoding='utf-8')
    out = tmp_path / 'share'
    assert run(out, '--anonymize', '--reflections', str(reflections)) == 0
    assert device_id not in (out / 'room3d.html').read_text(encoding='utf-8')
    # Sharing anonymizes again. A reflection ID no roster names is labelled afresh, never kept as it is.
    monkeypatch.setattr(share, 'find_edge', lambda: None)
    exported = share.export(cli.RunResult(out, out / 'index.html', None, anonymized=True), tmp_path / 'b', tmp_path)
    assert device_id not in (exported.out / 'room3d.html').read_text(encoding='utf-8')
    assert re.fullmatch(r'Tracker \d+', room_data(exported.out)['reflections']['hits'][-1]['device'])


@pytest.mark.parametrize('swapped', ['private', 'anonymized'])
def test_swapped_room_never_keeps_its_own_path_ids(run_cli, tmp_path, monkeypatch, swapped):
    # A 3D room page copied in from another run carries path IDs that neither this report's roster nor a
    # label map knows. Label-shaped names among them are original names, not labels.
    run, _, _ = run_cli
    other, target = tmp_path / 'other', tmp_path / 'target'
    # Two real runs: without --no-cache the second would reuse the first run's saved analysis,
    # and an identical run's page is legitimately the same page.
    with monkeypatch.context() as patch:
        rename(patch, device='Tracker 834921')
        assert run(other, '--no-cache', *(['--anonymize'] if swapped == 'anonymized' else [])) == 0
    assert run(target, '--no-cache') == 0
    if swapped == 'anonymized':
        # Fake a page that a stamped anonymized run left with an unknown label-shaped path ID.
        room = room_data(other)
        room['paths'][-1]['id'] = 'Tracker 834921'
        page = room3d.render(room)
        session = json.loads((other / 'body_roles.json').read_bytes())['session_id']
        report.write_page(other / 'room3d.html', page, session)
    (target / 'room3d.html').write_bytes((other / 'room3d.html').read_bytes())
    # The page is from another run, so Share refuses it rather than relabel it.
    with pytest.raises(report.OldReport, match='3D room page is not from this run'):
        anonymize.apply(target, {}, shared_recording='Shared session')
    assert json.loads((target / 'body_roles.json').read_bytes()).get('anonymized') is not True


def restamp_room(out, change):
    """Edit the 3D room data the way a person with a text editor could, then stamp the page again."""
    room = room_data(out)
    change(room)
    session = json.loads((out / 'body_roles.json').read_bytes())['session_id']
    report.write_page(out / 'room3d.html', room3d.render(room), session)


def test_share_refuses_a_room_page_from_another_run(run_cli, tmp_path, monkeypatch):
    # A stamped anonymized page from another run of the same recording, with a name left in a reflection.
    run, _, _ = run_cli
    other, target = tmp_path / 'other', tmp_path / 'target'
    assert run(other, '--anonymize') == 0
    assert run(target) == 0

    def willow(room):
        room['reflections']['hits'].append({'position': [0, 1, 0], 'label': 'Device location with reflected hits',
                                            'hits': 1, 'device': 'Receiver Willow'})

    restamp_room(other, willow)
    (target / 'room3d.html').write_bytes((other / 'room3d.html').read_bytes())
    with pytest.raises(report.OldReport, match='3D room page is not from this run'):
        anonymize.apply(target, {}, shared_recording='Shared session')
    # Refused before anything was written.
    assert json.loads((target / 'body_roles.json').read_bytes()).get('anonymized') is not True


def test_room_page_carries_the_run_id(run_cli, tmp_path):
    run, _, _ = run_cli
    for anonymized in (False, True):
        out = tmp_path / f'out-{anonymized}'
        assert run(out, *(['--anonymize'] if anonymized else [])) == 0
        assert room_data(out)['run_id'] == json.loads((out / 'body_roles.json').read_bytes())['run_id']


def test_stamped_room_of_this_run_never_keeps_an_unknown_reflection_id(run_cli, tmp_path):
    run, _, _ = run_cli
    out = tmp_path / 'share'
    assert run(out, '--anonymize') == 0

    def willow(room):
        room['reflections']['hits'].append({'position': [0, 1, 0], 'label': 'Device location with reflected hits',
                                            'hits': 1, 'device': 'Receiver Willow'})

    restamp_room(out, willow)
    anonymize.apply(out, {}, shared_recording='Shared session')
    page = (out / 'room3d.html').read_text(encoding='utf-8')
    assert 'Willow' not in page
    assert re.fullmatch(r'Tracker \d+', room_data(out)['reflections']['hits'][-1]['device'])


def test_edited_room_text_never_reaches_a_shared_room(run_cli, tmp_path):
    # Only fields the viewer draws are rebuilt, from typed values and fixed wording.
    run, _, _ = run_cli
    out = tmp_path / 'share'
    assert run(out, '--anonymize') == 0
    private = r'D:\zqprivate\walk\notes.txt'

    def edit(room):
        room['floorNote'] = f'Floor from {private}'
        room['notes'] = private
        room['bases'][next(iter(room['bases']))]['owner'] = private
        room['paths'][0]['role'] = private
        room['paths'][0]['segments'] = [[0, 1, private]]
        room['missing'] = [private]
        room['radio']['signals'].append({'id': 'samples', 'label': private, 'devices': {}, 'note': private})
        room['reflections']['note'] = private
        room['reflections']['aligned'] = private
        room['reflections']['complete'] = 1
        room['reflections']['hits'].append({'position': [0, 1, 0], 'label': private, 'device': None})

    restamp_room(out, edit)
    anonymize.apply(out, {}, shared_recording='Shared session')
    room = room_data(out)
    assert 'zqprivate' not in (out / 'room3d.html').read_text(encoding='utf-8')
    assert 'notes' not in room and room['paths'][0]['role'] == 'Unassigned'
    assert room['floorNote'] in anonymize.FLOOR_NOTES
    assert room['reflections']['aligned'] is False and room['reflections']['complete'] is False


def test_hardware_model_with_a_path_is_not_shared(run_cli, tmp_path, monkeypatch):
    run, _, _ = run_cli
    build = cli.extract.build

    def odd_model(*args):
        cache = build(*args)
        with np.load(cache) as source:
            arrays = {name: source[name] for name in source.files}
        info = json.loads(str(arrays['info']))
        info['metadata'][1]['model'] = r'D:\zqprivate\tracker'
        arrays['info'] = np.array(json.dumps(info))
        with open(cache, 'wb') as stream:
            np.savez_compressed(stream, **arrays)
        return cache

    monkeypatch.setattr(cli.extract, 'build', odd_model)
    out = tmp_path / 'share'
    assert run(out, '--anonymize') == 0
    for path in out.iterdir():
        assert 'zqprivate' not in path.read_text(encoding='utf-8'), path.name
    models = {row['model'] for row in json.loads((out / 'body_roles.json').read_bytes())['devices'].values()}
    assert anonymize.UNKNOWN_MODEL in models
