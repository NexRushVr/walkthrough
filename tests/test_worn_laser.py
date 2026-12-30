"""One station looks different on the floor. Only the light while worn can decide."""
import json

import numpy as np
import pytest

from test_light_capture import WIRED, beam, endpoint, hit, report
from walkthrough import analysis, extract, findings, light_planes, recording, replay, timeline


def put_down(start, end, when):
    return dict(worn=dict(duration_s=80., devices={WIRED: dict(off=[dict(start_s=start, end_s=end, when=when)])}))


@pytest.fixture
def session(tmp_path):
    # First, both laser planes hit sensor 0 in the same half turn. Then one in each half.
    raw = tmp_path / 'capture.lhraw'
    period = extract.SOB_PERIOD_TICKS[0]
    words = [recording.MAGIC, endpoint(1, recording.KIND_OPTICAL, WIRED)]
    for i in range(3300):
        tick = (i + 1) * period
        second = .43 if i < 1700 else .62
        light = b'\x01' + beam(tick) + hit(tick + int(period * .1), 0) + hit(tick + int(period * second), 0)
        host = 1000. + i * .02 + (6. if i >= 1700 else 0.)
        words.append(report(host, 1, bytes([0x28, len(light)]) + light.ljust(62, b'\0')))
    raw.write_bytes(b''.join(words))
    room, log, trace = (tmp_path / name for name in ('roommap.json', 'stdout.jsonl', 'trace.jsonl'))
    base = dict(serial=0xAAAA0001, pose=dict(position=[1, 2, 3], orientation=[1, 0, 0, 0]))
    room.write_text(json.dumps(dict(rooms=[dict(bases=[base])])), encoding='utf-8')
    log.write_text(json.dumps(dict(event='base', base='LHB-AAAA0001', channel=1)), encoding='utf-8')
    trace.write_text(json.dumps(dict(t=1000., serial=WIRED, state='lost', valid=0)) + '\n', encoding='utf-8')
    result = replay.ReplayResult(trace, room, log)
    cache = extract.build(raw, result)
    return analysis.Analysis(replay.Inputs(recording=raw, room=room), None, result, cache, None, None)


def read(run, section, folder='report'):
    path = light_planes.run(run.cache, run.cache.parent / folder, 'Synthetic', section=section)
    data = json.loads(path.read_bytes())
    return data, path.with_suffix('.html').read_text(encoding='utf-8')


def test_rest_can_create_a_split(session, monkeypatch):
    off = put_down(0., 40., 'before')
    with np.load(session.cache) as f:
        row, = json.loads(str(f['light_planes']))
    assert row['verdict'] == 'plane_split'
    session.prepare_laser(off, lambda *_: None, None)
    data, html = read(session, off)
    row, = data['pairs']
    assert row['verdict'] == 'no_finding' and row['sweeps'] == 3200
    assert row['doubled_sweeps'] == row['pairs'] == sum(row['phase']['first']) == 0
    assert row['hits'] == sum(row['phase']['all']) == 3200
    assert row['predicted'] is row['part_time'] is None
    assert 'not worn' in html and 'no sign of a plane problem' in html
    finding, = findings.plane_findings(data)
    assert 'while worn' in finding.source and '3,200' in finding.observation
    assert not list(timeline.split_activity(light_planes.split_counts(session.cache, off), off))
    monkeypatch.setattr(recording, 'decode_file', lambda *_a, **_kw: pytest.fail('read the capture again'))
    session.prepare_laser(off, lambda *_: None, None)
    # A changed placement can remove the rest, or the wear evidence may no longer match.
    assert read(session, None, 'all')[0]['pairs'][0]['verdict'] == 'plane_split'
    assert read(session, put_down(0., 12., 'before'), 'changed')[0]['pairs'][0]['verdict'] is None


def test_real_split_is_kept_even_if_the_device_was_put_down(session):
    off = put_down(34., 80., 'after')
    session.prepare_laser(off, lambda *_: None, None)
    data, _ = read(session, off)
    row, = data['pairs']
    assert row['verdict'] == 'plane_split'
    assert row['sweeps'] == row['doubled_sweeps'] == row['pairs'] == 1700
    assert sum(row['phase']['all']) == 3400 and row['predicted']['kept'] == 1700
    event, = timeline.split_activity(light_planes.split_counts(session.cache, off), off)
    assert event['doubled'] == event['sweeps'] == 1700


def test_spare_has_no_laser_verdict_and_needs_no_reread(session, monkeypatch):
    off = put_down(0., 80., 'whole')
    monkeypatch.setattr(recording, 'decode_file', lambda *_a, **_kw: pytest.fail('nothing to count'))
    session.prepare_laser(off, lambda *_: None, None)
    data, html = read(session, off)
    assert 'No light was recorded while' in html
    assert not any(p['verdict'] for p in data['pairs'])
    assert not any(f.device for f in findings.plane_findings(data))


def test_cancel_recount_leaves_saved_counts_alone(session):
    before = session.cache.read_bytes()
    with pytest.raises(replay.RunCancelled):
        session.prepare_laser(put_down(0., 40., 'before'), lambda *_: None, lambda: True)
    assert before == session.cache.read_bytes()


def test_no_light_in_the_worn_part_is_not_a_clean_result(session):
    off = put_down(0., 72., 'before')
    session.prepare_laser(off, lambda *_: None, None)
    data, html = read(session, off)
    assert data['pairs'][0]['verdict'] is None and 'No light was recorded while' in html
    assert 'No raw Lighthouse' not in html


def test_sweep_straddling_a_rest_cannot_create_a_repeat():
    sink = extract._WornLight({WIRED: np.array([False, True])})
    sink.on_report(WIRED, 1, 100., 0, 1)
    sink.on_lh2_beam(WIRED, 1, 100., 0, 0, 0, 0)
    sink.on_lh2_hits(WIRED, 1, 100., [.002], 0, [1])
    sink.on_report(WIRED, 1, 100.11, 0, 1)
    sink.on_lh2_hits(WIRED, 1, 100.11, [.008], 0, [1])
    row, = light_planes.summarize(sink.planes, {})
    assert row['hits'] == row['sweeps'] == 1
    assert row['pairs'] == row['doubled_sweeps'] == 0


def test_spare_only_is_not_reported_as_mixed_counts(session):
    data, html = read(session, put_down(0., 80., 'whole'))
    # Other pages need to know that this really was a Lighthouse 2.0 recording.
    assert light_planes.LH2_REQUIRED not in findings.notices({}, data, {}, None)
    assert data['pairs'][0]['no_worn_light']
    assert 'No light was recorded while' in html


def test_saved_report_gains_worn_counts_once_without_replaying(session, monkeypatch, tmp_path):
    from fixtures.make_synthetic import replay_inputs
    from walkthrough import cli, wear

    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'private'))
    monkeypatch.setenv('APPDATA', str(tmp_path / 'roaming'))
    monkeypatch.setattr(replay, '_vrserver_running', lambda: False)
    source, tool = replay_inputs(tmp_path / 'source', start=1000.)
    source.write_bytes(session.inputs.recording.read_bytes())
    options = dict(lhtool=tool, scratch_dir=tmp_path)
    cli.run_all(source, tmp_path / 'original', **options)
    monkeypatch.setattr(replay, 'run', lambda *_a, **_kw: pytest.fail('unexpected replay'))
    monkeypatch.setattr(wear, 'measure', lambda *_a, **_kw: put_down(0., 40., 'before')['worn'])
    for name in ('upgraded', 'restored'):
        out = tmp_path / name
        cli.run_all(source, out, **options)
        row, = json.loads((out / 'light_planes.json').read_bytes())['pairs']
        assert row['verdict'] == 'no_finding' and row['sweeps'] == 3200
        monkeypatch.setattr(recording, 'decode_file', lambda *_a, **_kw: pytest.fail('unexpected reread'))
