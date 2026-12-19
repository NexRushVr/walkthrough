"""Known faults sampled through the CSV format, without a live runtime."""
import csv
import ctypes
import sys
from types import SimpleNamespace

import numpy as np
import pytest

from walkthrough import ab, cli

SERIAL = 'LHR-1A2B3C4D'


@pytest.fixture(scope='module')
def runs(tmp_path_factory):
    root = tmp_path_factory.mktemp('runs')
    paths = {}
    hz = 250
    count = 120 * hz
    for name in ['spikes', 'steps', 'dropout', 'still']:
        path = root / f'{name}.csv'
        paths[name] = path
        with path.open('w', encoding='utf-8', newline='') as output:
            writer = csv.writer(output)
            writer.writerow(ab.COLUMNS)
            for i in range(count):
                t = i / hz
                # A small linear movement makes each sample fresh.
                x, y = i * .00001, 0.
                ok = True
                if name == 'spikes' and i % 3000 == 1000:
                    y = .03
                if name == 'steps':
                    y = .03 * ((i + 3000) // 7500)
                if name == 'dropout':
                    ok = not 1000 <= i < 1000 + hz
                if name == 'still':
                    x = .0003 * (-1 if i % 2 else 1)
                writer.writerow([t, SERIAL, 'controller', int(ok), 200 if ok else 201, x, y, 0, 1, 0, 0, 0])
    return paths


def score(path, fn=ab.motion_metrics):
    return fn(ab.load(path)[SERIAL, 'controller'])


def test_planted_spikes(runs):
    m = score(runs['spikes'])
    assert round(m['pos>2cm/min'], 2) == 5.00
    assert m['rot>5deg/min'] == 0


def test_planted_steps(runs):
    m = score(runs['steps'])
    assert [round(m[f'pos>{cm}cm/min'], 2) for cm in [1, 2, 5]] == [2., 2., 0.]


def test_dropout(runs):
    m = score(runs['dropout'])
    assert round(m['tracked %'], 2) == 99.17
    assert m['not-ok events'] == 1
    assert m['pos>1cm/min'] == 0


def motion(t, ok):
    p = np.column_stack([.01*t, t*0, t*0])
    q = np.tile([1., 0., 0., 0.], (len(t), 1))
    return dict(t=t, ok=ok, p=p, q=q)


@pytest.mark.parametrize('first', [100, 15999])  # 0.400 s and 63.996 s
@pytest.mark.parametrize('spacing, events', [(5, 1), (6, 2)])
def test_four_interval_boundary(first, spacing, events):
    t = np.arange(180 * 250 + 1) / 250.
    d = motion(t, np.ones(len(t), dtype=bool))
    # Each spike flags three predictions. Six polls apart leaves a gap of four.
    d['p'][[first, first + spacing], 1] = .03
    assert ab.motion_metrics(d)['pos>2cm/min'] == pytest.approx(events / 3)


@pytest.mark.parametrize('missing_polls', [False, True])
def test_separate_spikes_across_dropout(missing_polls):
    t = np.arange(15001) / 250.
    ok = (t <= 20) | (t >= 36)
    if missing_polls:
        t = t[ok]
        ok = ok[ok]
    d = motion(t, ok)
    spikes = (t == 20) | (t == 36)
    d['p'][spikes, 1] = .03
    d['q'][spikes] = [np.cos(.1), np.sin(.1), 0., 0.]
    metrics = ab.motion_metrics(d)
    assert metrics['pos>2cm/min'] == metrics['rot>5deg/min'] == 2
    assert metrics['not-ok events'] == int(not missing_polls)


@pytest.mark.parametrize('times, valid', [
    ([0, 1, 2, 3, 4], [True, True, False, True, True]),
    ([0, 1, 5], [True, True, True]),
    ([0, 1], [True, True]),
])
def test_no_usable_triples(times, valid):
    metrics = ab.motion_metrics(motion(np.array(times, float), np.array(valid)))
    assert metrics['tracked %'] == pytest.approx(100 * np.mean(valid))
    assert all(np.isnan(metrics[key]) for key in ('pos>1cm/min', 'pos>2cm/min', 'pos>5cm/min', 'rot>5deg/min'))


def test_still_noise(runs):
    assert score(runs['still'], ab.still_metrics)['pos RMS mm'] == pytest.approx(.30)


def test_rotation_prediction_and_invalid_poll():
    t = np.arange(15001) / 250.
    ok = np.ones(len(t), dtype=bool)
    p = np.column_stack([.01*t, t*0, t*0])
    q = np.tile([1., 0., 0., 0.], (len(t), 1))
    q[500] = [np.cos(.1), np.sin(.1), 0., 0.]
    q[800:] *= -1  # Equivalent quaternion.
    ok[1000] = False
    p[1001:, 1] = .1
    result = ab.motion_metrics(dict(t=t, ok=ok, p=p, q=q))
    assert result['rot>5deg/min'] == 1 and result['pos>1cm/min'] == 0
    assert result['not-ok events'] == 1


def test_compare_offline_and_anonymous(runs, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, 'openvr', None)
    assert cli.main(['ab', 'compare', str(runs['spikes']), str(runs['steps']), '--anonymize']) == 0
    text = capsys.readouterr().out
    assert '5.00' in text and '2.00' in text and '250.0 Hz' in text and 'WARNING' not in text
    assert SERIAL not in text and 'spikes' not in text and 'Tracker 1' in text
    assert cli.main(['ab', 'compare', '--still', str(runs['still'])]) == 0
    assert '0.30' in capsys.readouterr().out


def test_openvr_is_optional(tmp_path, monkeypatch, capsys):
    monkeypatch.setitem(sys.modules, 'openvr', None)
    assert cli.main(['ab', 'record', '--dir', str(tmp_path), '--label', 'test']) == 1
    assert 'requires openvr' in capsys.readouterr().err
    assert not list(tmp_path.iterdir())


def test_record_background_with_fake_clock(tmp_path, monkeypatch, capsys):
    calls = []
    pose = SimpleNamespace(bDeviceIsConnected=True, bPoseIsValid=True, eTrackingResult=200,
                           mDeviceToAbsoluteTracking=SimpleNamespace(m=np.eye(4)))
    runtime = SimpleNamespace(init=calls.append, shutdown=lambda: calls.append('shutdown'),
                              VRApplication_Background='background', VRSystem=lambda: runtime,
                              TrackedDevicePose_t=ctypes.c_int, k_unMaxTrackedDeviceCount=1,
                              TrackingUniverseStanding=1, Prop_SerialNumber_String=42,
                              getTrackedDeviceClass=lambda i: 2, getStringTrackedDeviceProperty=lambda i, p: SERIAL,
                              getDeviceToAbsoluteTrackingPose=lambda *args: [pose])
    monkeypatch.setitem(sys.modules, 'openvr', runtime)
    clock = iter(np.arange(0, 2, .0005))
    monkeypatch.setattr(ab, 'time', SimpleNamespace(perf_counter=lambda: next(clock), sleep=lambda _: None))
    if ab.os.name == 'nt':
        timer = SimpleNamespace(timeBeginPeriod=lambda ms: calls.append(('begin', ms)) or 0,
                                timeEndPeriod=lambda ms: calls.append(('end', ms)))
        monkeypatch.setattr(ctypes.windll, 'winmm', timer)
    args = ['ab', 'record', '--label', 'test', '--dir', str(tmp_path), '--anonymize', '--hz', '100', '--seconds', '.2']
    assert cli.main(args) == 0
    text = capsys.readouterr().out
    assert 'polls' in text and 'below 200 Hz' in text and SERIAL not in text and 'test.csv' not in text
    assert calls[0] == 'background' and calls[-1] == 'shutdown'
    if ab.os.name == 'nt':
        assert calls[1:3] == [('begin', 1), ('end', 1)]
    path = tmp_path / 'test.csv'
    assert set(ab.load(path)) == {('Tracker 1', 'controller')}
    assert cli.main(['ab', 'compare', str(path)]) == 0
    assert 'below 200 Hz' in capsys.readouterr().out
    assert cli.main(args) == 1
    assert calls.count('background') == 1
