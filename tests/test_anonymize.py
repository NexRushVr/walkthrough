import json
import re

import numpy as np

from walkthrough import anonymize, cli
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


def test_identifiers_in_any_format_are_replaced(tmp_path):
    names = {'LHR-QWERTYUIOP': 'Tracker 1', 'VENDOR_puck.7': 'Tracker 2', '31415926': 'Tracker 3',
             'LHB-XYZ99': 'Base ch 1', 'RADIO-Z': 'Receiver A'}
    data = {'recording': 'private', 'devices': {name: {'missing': 31415926} for name in names},
            'note': 'lhr-qwertyuiop near VENDOR_puck.7, then LHR-OTHERUNIT', 'device': '31415926'}
    (tmp_path / 'extra.json').write_text(json.dumps(data), encoding='utf-8')
    (tmp_path / 'index.html').write_text('<p>VENDOR_puck.7 LHB-XYZ99 radio-z 31415926 rows</p>', encoding='utf-8')
    anonymize.apply(tmp_path, names, shared_recording='Shared session')
    shared = json.loads((tmp_path / 'extra.json').read_bytes())
    assert set(shared['devices']) == set(names.values())
    assert shared['devices']['Tracker 1']['missing'] == 31415926
    assert shared['device'] == 'Tracker 3'
    assert shared['note'] == 'Tracker 1 near Tracker 2, then Tracker 4'
    # A numeric serial cannot be told from a count in free text, so numbers there stay as they are.
    assert (tmp_path / 'index.html').read_text(encoding='utf-8') == '<p>Tracker 2 Base ch 1 Receiver A 31415926 rows</p>'


def test_unusual_serial_does_not_reach_the_reports(run_cli, tmp_path, monkeypatch):
    run, recording, _ = run_cli
    build = cli.extract.build

    def renamed(*args):
        cache = build(*args)
        with np.load(cache) as source:
            arrays = {name: source[name] for name in source.files}
        arrays['info'] = np.array(str(arrays['info']).replace(DEVICES[1], 'LHR-ZZTRACKER'))
        with open(cache, 'wb') as stream:
            np.savez_compressed(stream, **arrays)
        return cache

    monkeypatch.setattr(cli.extract, 'build', renamed)
    out = tmp_path / 'share'
    assert run(out, '--anonymize') == 0
    for path in out.iterdir():
        assert b'zztracker' not in path.read_bytes().lower(), path.name
