"""Use the first read for a new report, even when a sweep crosses a rest."""
import json

import pytest

from fixtures.make_synthetic import replay_inputs
from test_light_capture import WIRED, beam, capture, endpoint, hit, report
from test_worn_laser import put_down, session  # noqa: F401
from walkthrough import cli, extract, recording, replay, saved, wear


@pytest.fixture
def check(session, tmp_path, monkeypatch):
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'private'))
    monkeypatch.setenv('APPDATA', str(tmp_path / 'roaming'))
    monkeypatch.setattr(replay, '_vrserver_running', lambda: False)
    source, tool = replay_inputs(tmp_path / 'source', start=1000.)
    source.write_bytes(session.inputs.recording.read_bytes())
    reads = []
    original = recording.decode_file

    def decode(*args, **kwargs):
        reads.append(args[0])
        return original(*args, **kwargs)

    monkeypatch.setattr(recording, 'decode_file', decode)
    scratch = tmp_path / 'scratch'

    def run(name, off, stop=False, **options):
        reads.clear()
        labels = []
        monkeypatch.setattr(wear, 'measure', lambda *_a, **_kw: off['worn'])
        out = tmp_path / name

        def cancel():
            return stop and 'Checking laser timing while worn' in labels

        try:
            cli.run_all(source, out, lhtool=tool, scratch_dir=scratch, cancel=cancel,
                        on_progress=lambda label, _: labels.append(label), **options)
        finally:
            assert not list(scratch.iterdir())
        row, = json.loads((out / 'light_planes.json').read_bytes())['pairs']
        return row, len(reads), labels

    return run


@pytest.mark.parametrize('no_cache', [False, True])
def test_fresh_report_decodes_once(check, no_cache):
    row, reads, labels = check('new', put_down(0., 40., 'before'), no_cache=no_cache)
    assert row['sweeps'] == 3200 and row['pairs'] == 0
    assert reads == 1
    assert not any('Counting laser readings' in text for text in labels)
    assert 'Checking laser timing while worn' in labels
    assert saved.location().exists() != no_cache


def test_changed_rest_recounts_once_without_replay(check, monkeypatch):
    first = put_down(0., 40., 'before')
    other = put_down(34., 80., 'after')
    assert check('new', first)[0]['sweeps'] == 3200
    monkeypatch.setattr(replay, 'run', lambda *a, **kw: pytest.fail('unexpected replay'))
    row, reads, labels = check('changed', other)
    assert reads == 1 and 'Counting laser readings while worn' in labels
    assert row['sweeps'] == row['pairs'] == 1700 and row['verdict'] == 'plane_split'
    assert check('again', other)[:2] == (row, 0)
    full, reads, _ = check('whole', dict(worn=dict(devices={})))
    assert reads == 0 and full['sweeps'] == 4900
    assert check('back', first)[0]['sweeps'] == 3200


def test_cancel_first_count_releases_scratch(check):
    with pytest.raises(replay.RunCancelled):
        check('cancelled', put_down(0., 40., 'before'), stop=True)
    assert not saved.location().exists()


def test_exhausted_scratch_discards_the_partial_read(check, monkeypatch):
    monkeypatch.setattr(extract.LaserReadings, 'LIMIT', 1)
    row, reads, labels = check('small', put_down(0., 40., 'before'))
    assert row['sweeps'] == 3200 and row['pairs'] == 0
    assert reads == 2 and 'Counting laser readings while worn' in labels


@pytest.mark.parametrize('edge', [False, True])
def test_every_field_matches_the_raw_pass(session, tmp_path, edge):
    raw = session.inputs.recording
    if edge:
        # Only the second of these two hits in one half turn is worn. Its beam is in the rest too.
        def packet(host, words):
            light = b'\x01' + words
            return report(host, 1, bytes([0x28, len(light)]) + light.ljust(62, b'\0'))

        raw.write_bytes(recording.MAGIC + endpoint(1, recording.KIND_OPTICAL, WIRED)
                        + packet(1000., beam(10) + hit(90000, 1))
                        + packet(1000.11, hit(300000, 1, 1)))
    else:
        raw.write_bytes(capture(3, 36.))
    off = put_down(0., .1 if edge else 13.7, 'before')
    with extract.LaserReadings(tmp_path) as readings:
        decoded = extract.decode(raw, None, readings)
        result = session.result
        cache = extract.build_cache(raw, result, tmp_path / 'first.npz', decoded=lambda: decoded)
        args = raw, result.roommap, cache, off, {WIRED}, lambda *_: None, None
        expected = extract.worn_light(*args)
        # No recording is available for the fast path.
        actual = extract.worn_light(None, *args[1:], readings=readings)
        # A batch with a stale digest cannot contribute even one sweep.
        blocks = readings.blocks[WIRED, 0]
        at, size, _ = blocks[0]
        blocks[0] = at, size, bytes(32)
        with pytest.raises(ValueError, match='Could not match'):
            extract.worn_light(None, *args[1:], readings=readings)
    assert expected['light_planes'] and expected == actual
    if edge:
        row, = actual['light_planes']
        assert row['sweeps'] == row['hits'] == 1 and row['pairs'] == 0
