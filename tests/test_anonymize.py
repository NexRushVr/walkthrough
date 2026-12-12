import json
import re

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
