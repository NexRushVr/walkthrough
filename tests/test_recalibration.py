"""Calibration is a pose with a pair of pulls, never a tracking fault."""
import json
import struct

import numpy as np
import pytest

from walkthrough import analysis, extract, recording, timeline

LEFT, RIGHT = 'LHR-ABCDEF01', 'LHR-ABCDEF02'
DEVICES = [LEFT, RIGHT, 'LHR-ABCDEF03', 'LHR-ABCDEF04', 'LHR-ABCDEF05']


def model(side):
    return dict(model='Knuckles ' + side.title(), hardware_role=side + '_hand', **{'class': 'controller'})


def scene():
    info = dict(metadata=[model('left'), model('right')] + [{'class': 'generic_tracker'}] * 3,
                devices=DEVICES, bin_s=.1, recording='made-up')
    pos = np.zeros((50, 5, 3), np.float32)
    pos[:, 0, 0], pos[:, 1, 0] = -.78, .78
    kind = np.ones((50, 5), np.uint8)
    return info, pos, kind


def slot(*payload):
    data = bytes([0, len(payload)+1, 0, *payload])
    return data.ljust(29, b'\0')


@pytest.fixture
def recording_path(tmp_path):
    # Announce Wv2, then optical 1, controller 0. Two reports can share one host time.
    raw = bytearray(recording.MAGIC)
    for ep, device in enumerate(DEVICES[:2]):
        serial = device.encode()
        raw.extend(b'\1' + struct.pack('<HHHBBI', ep, 0, 0, 0, 2, len(serial)) + serial + struct.pack('<bbI', 1, 1, 0))

    def send(t, ep, one, two=b''):
        data = bytes([0x24 if two else 0x23]) + one + two
        raw.extend(b'\2' + struct.pack('<dHBH', 100+t, ep, 1, len(data)) + data)

    for ep in range(2):
        send(0, ep, slot(0xe2, 1), slot(0x40, 0x30, 1, 0))
        send(.5, ep, slot(0x20, 0xf4, 0))
        send(1., ep, slot(0x20, 0xf1, 255), slot(0x20, 0xf4))  # other input, truncated trigger
    send(1.5, 0, slot(0x20, 0xf5, 0, 221))
    send(1.52, 1, slot(0x20, 0xf4, 215))
    send(1.65, 1, slot(0x20, 0xf4, 0))
    send(1.67, 0, slot(0x20, 0xf4, 0))
    path = tmp_path / 'pair.lhraw'
    path.write_bytes(raw)
    return path


def test_wireless_reports(recording_path):
    sink, start = extract.decode(recording_path)
    assert start == 100
    assert sink.pulls.marks(*scene()) == [1.52]


@pytest.mark.parametrize('has_battery', [True, False])
def test_older_analysis_adds_marks_once(recording_path, tmp_path, has_battery):
    info, pos, kind = scene()
    info['capture_start'] = 100.
    path = tmp_path / 'cache.npz'
    np.savez(path, info=json.dumps(info), pos=pos, kind=kind, jumps='{}',
             **({'battery': '{}'} if has_battery else {}))
    stages = []
    args = path, recording_path, None, lambda label, _: stages.append(label), None
    assert analysis._completed(*args) == path
    with np.load(path, allow_pickle=False) as arrays:
        assert json.loads(str(arrays['calibration_s'])) == [1.52]
        assert 'battery' in arrays.files
    assert analysis._completed(*args) is None
    assert len(stages) == 1


def pair(lag=.025):
    sink = extract.AnalysisSink()
    sink.t0 = 100.
    for ep, device in enumerate(DEVICES[:2]):
        sink.on_trigger(device, ep, 101., 0)
    sink.on_trigger(LEFT, 0, 102., 220)
    sink.on_trigger(RIGHT, 1, 102.+lag, 255)
    sink.on_trigger(RIGHT, 1, 102.25, 0)
    sink.on_trigger(LEFT, 0, 102.3, 0)
    return sink.pulls


@pytest.mark.parametrize('fault', ['near', 'unlevel', 'moving', 'gap', 'bridged', 'wand', 'wrong hand', 'no trackers'])
def test_rejects_planted_fault(fault):
    info, pos, kind = scene()
    pulls = pair()
    assert pulls.marks(info, pos, kind) == [2.025]
    if fault == 'near':
        pos[:, 0, 0] = .56
    elif fault == 'unlevel':
        pos[:, 0, 1] += .3
    elif fault == 'moving':
        pos[19, :, 2] += .08  # both hands move together, still level and just as far apart
    elif fault == 'gap':
        kind[21, 0] = 0
    elif fault == 'bridged':
        kind[20, 1] = 2
    elif fault == 'wand':
        info['metadata'][1]['model'] = 'VIVE Controller'
    elif fault == 'wrong hand':
        info['metadata'][0]['hardware_role'] = 'right_hand'
    else:
        kind[:, 2:] = 0
    assert not pulls.marks(info, pos, kind)


def test_needs_distinct_fresh_overlapping_pulls():
    assert not pair(.21).marks(*scene())
    sink = extract.AnalysisSink()
    sink.t0 = 0.
    for i, device in enumerate((LEFT, RIGHT)):
        sink.on_trigger(device, i, 1., 255)  # already held at recording start
        sink.on_trigger(device, i, 1.1, 0)
    sink.on_trigger(LEFT, 0, 2., 255)
    sink.on_trigger(LEFT, 0, 2.01, 0)
    sink.on_trigger(RIGHT, 1, 2.025, 255)
    sink.on_radio_reset(RIGHT, 1, 2.03, 'off')
    sink.on_trigger(LEFT, 0, 2.04, 255)
    sink.on_trigger(RIGHT, 1, 2.05, 255)
    assert not sink.pulls.marks(*scene())


def test_marks_do_not_create_problem_clips(tmp_path):
    info, pos, kind = scene()
    path = tmp_path / 'cache.npz'
    a = dict(pos=pos, kind=kind, quat=np.zeros((*kind.shape, 4)), base_pos=np.empty((0, 3)),
             motion=np.zeros_like(pos), received=kind, missing=np.zeros_like(kind))
    np.savez(path, info=json.dumps(info), **a)
    before = timeline.build(path, {})
    np.savez(path, info=json.dumps(info), calibration_s=json.dumps(pair().marks(info, pos, kind)), **a)
    after = timeline.build(path, {})
    assert after.pop('calibration_s') == [2.025]
    assert before == after
