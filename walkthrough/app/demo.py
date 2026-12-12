"""Generate a synthetic room for offscreen smoke tests and screenshots."""

import json

import numpy as np

from walkthrough.cli import RunResult, _render_reports


def make_result(root):
    folder = root / 'synthetic-report'
    cache = root / 'synthetic-cache.npz'
    # Two devices visit a wall behind a half-metre cube. Counts for the wireless
    # device have a repeatable time-varying loss pattern.
    points = np.array([(x, y, -1.7) for x in np.arange(-1.7, 2, .2) for y in np.arange(.3, 2, .2)])
    points = np.repeat(points, 10, axis=0)
    bins = len(points)
    base = np.array([.1, 1.1, .1])
    box = np.array([-.03, .9, -.55])
    ray = points - base
    crossing = base + ((box[2] + .25 - base[2]) / ray[:, 2, None]) * ray
    blocked = (np.abs(crossing[:, :2] - box[:2]) <= .25).all(axis=1)
    seen = np.repeat(np.where(blocked, 0, 11).astype(np.uint16)[:, None, None], 2, axis=1)
    shape = (bins, 2)
    received = np.zeros(shape, np.uint32)
    missing = received.copy()
    t = np.arange(bins) / 10
    missing[:, 1] = np.rint(3 + 2 * np.sin(t / 9) + 1.5 * np.sin(t / 5) ** 2)
    received[:, 1] = 150 - missing[:, 1]
    orientations = np.zeros((*shape, 4), np.float32)
    orientations[..., 0] = 1
    info = {
        'recording': 'Synthetic room', 'capture_start': 100., 'bin_s': .1,
        'devices': ['LHR-ABCDEF01', 'LHR-11223344'], 'stations': ['LHB-12345678'], 'channels': [1],
        'documented_floor_y_m': 0., 'metadata': [
            {'model': 'Synthetic left hand', 'class': 'controller', 'hardware_role': 'left',
             'imu_forward': [0., 0., -1.], 'endpoints': [['wired', 0, 0]]},
            {'model': 'Synthetic right hand', 'class': 'controller', 'hardware_role': 'right',
             'imu_forward': [0., 0., -1.], 'endpoints': [['stock receiver', 0, 0]]},
        ],
    }
    with cache.open('xb') as stream:
        np.savez_compressed(stream, info=json.dumps(info), pos=np.repeat(points[:, None, :], 2, axis=1),
                            quat=orientations, kind=np.ones(shape, np.uint8),
                            motion=np.zeros((*shape, 3), np.float32), received=received, missing=missing,
                            unplaced=np.zeros_like(missing), seen=seen, beams=np.full_like(seen, 6),
                            base_pos=base[None], base_rot=np.eye(3)[None],
                            normals=np.tile([0., 0., 1.], (2, 3, 1)), points=np.zeros((2, 3, 3)))
    labels = _render_reports(cache, folder, None, None, lambda *_: None)
    return RunResult(folder, folder / 'index.html', None, labels)
