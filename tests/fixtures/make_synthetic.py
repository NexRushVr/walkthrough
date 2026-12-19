"""Small deterministic rooms and a planted wireless loss pattern."""

import gzip
import json
import struct

import numpy as np


DEVICES = ('LHR-ABCDEF01', 'LHR-11223344')
STATION = 'LHB-12345678'
BOX = np.array([-.03, .9, -.55])


def cache_arrays(bins, *, wireless=False):
    shape = (bins, len(DEVICES))
    info = {'recording': 'synthetic-room', 'capture_start': 100., 'bin_s': .1,
            'devices': list(DEVICES), 'stations': [STATION], 'channels': [1],
            'documented_floor_y_m': 0., 'metadata': [
                {'model': 'Synthetic headset', 'class': 'hmd', 'hardware_role': '',
                 'imu_forward': [0., 0., -1.], 'endpoints': [['wired', 0, 0]]},
                {'model': 'Synthetic hand', 'class': 'controller', 'hardware_role': 'right',
                 'imu_forward': [0., 0., -1.],
                 'endpoints': [['stock receiver' if wireless else 'wired', 0, 0]]},
            ]}
    arrays = {'pos': np.zeros((*shape, 3), np.float32), 'quat': np.zeros((*shape, 4), np.float32),
              'kind': np.zeros(shape, np.uint8), 'motion': np.zeros((*shape, 3), np.float32),
              'base_pos': np.array([[.1, 1.1, .1]]), 'base_rot': np.eye(3)[None],
              'normals': np.tile([0., 0., 1.], (len(DEVICES), 3, 1)),
              'points': np.zeros((len(DEVICES), 3, 3))}
    arrays.update({field: np.zeros(shape, np.uint32) for field in ('received', 'missing', 'unplaced')})
    arrays.update({field: np.zeros((*shape, 1), np.uint16) for field in ('seen', 'beams')})
    arrays['quat'][..., 0] = 1
    return info, arrays


def save_cache(path, info, arrays):
    np.savez_compressed(path, info=json.dumps(info), **arrays)
    return path


def one_base_short_room(path):
    return save_cache(path, *cache_arrays(300))


def blocker_room(path):
    # A 0.5 m cube between the base and a plane of sampled endpoints.
    # Calculate shadow from ray-box intersection, independently of the voxel carver.
    # Two wired controllers sample each endpoint so a shadow can recur across devices.
    points = np.array([[x, y, -1.7] for x in np.arange(-1.7, 2., .2)
                       for y in np.arange(.3, 2., .2)])
    points = np.repeat(points, 10, axis=0)
    info, arrays = cache_arrays(len(points))
    info['metadata'][0].update({'class': 'controller', 'hardware_role': 'left'})
    base = arrays['base_pos'][0]
    ray = points - base
    # The base lies in the cube's x/y slabs. It only crosses the cube if both
    # coordinates are still within those slabs upon reaching the front face.
    entry = (BOX[2] + .25 - base[2]) / ray[:, 2]
    blocked = (abs(base + entry[:, None] * ray - BOX)[:, :2] <= .25).all(axis=1)
    arrays['pos'][:] = points[:, None, :]
    arrays['kind'][:] = 1
    arrays['beams'][:] = 6
    arrays['seen'][:, :, 0] = np.where(blocked, 0, 11)[:, None]
    return save_cache(path, info, arrays)


def receiver_room(path, bearing=113.):
    # The receiver fit sees repeated headings within each position and time group.
    # Missing sample probability has a 4 percentage point peak-to-peak contrast.
    bins = 6000
    info, arrays = cache_arrays(bins, wireless=True)
    angle = np.arange(bins) * (2 * np.pi / 80)
    x, z = .16 * np.sin(angle), -.16 * np.cos(angle)
    arrays['pos'][:, 0] = np.column_stack((x + .25, np.full(bins, 1.6), z - 1.25))
    arrays['pos'][:, 1] = np.column_stack((2*x + .25, np.full(bins, 1.2), 2*z - 1.25))
    arrays['kind'][:] = 1
    missing = np.rint(1000 * (.03 - .02 * np.cos(angle - np.radians(bearing)))).astype(int)
    arrays['missing'][:, 1] = missing
    arrays['received'][:, 1] = 1000 - missing
    return save_cache(path, info, arrays)


def replay_inputs(folder, *, start=100., model=None):
    """A capture with endpoints, its saved room, a sidecar and an offline lhtool stand-in."""
    folder.mkdir()
    path = folder / 'synthetic-room.lhraw'
    with path.open('xb') as capture:
        capture.write(b'LHRAW001')
        for endpoint, serial in enumerate(DEVICES, 1):
            ident = serial.encode('ascii')
            fields = {'device_class': 'hmd' if endpoint == 1 else 'controller'}
            if model:
                fields['model_number'] = model
            config = json.dumps(fields).encode()
            # Wired buttons for the headset, stock receiver for the controller.
            capture.write(struct.pack('<BHHHBBI', 1, endpoint, 0x28DE, 0, 0, 3 if endpoint == 1 else 2, len(ident)))
            capture.write(ident + struct.pack('<bbI', -1, -1, len(config)) + config)
        for host in (start, start + 30.):
            for endpoint in (1, 2):
                capture.write(struct.pack('<BdHBHB', 2, host, endpoint, 1, 1, 1))
    room = {'rooms': [{'id': 1, 'floorAligned': True, 'bases': [
        {'serial': int(STATION.split('-')[1], 16), 'pose': {'position': [0, 2, 0], 'orientation': [1, 0, 0, 0]}}
    ]}]}
    (folder / 'roommap.json').write_text(json.dumps(room), encoding='utf-8')
    with gzip.open(path.with_suffix('.driver.jsonl.gz'), 'wt', encoding='utf-8') as sidecar:
        event = {'t': start + 1., 'event': f'{DEVICES[1]}: connected to receiver TEST-RADIO-A'}
        sidecar.write(json.dumps(event) + '\n')
        event = {'t': start + 2., 'event': f'{DEVICES[1]}: connected on Doorman Dongle OHDG-DEADBEEF slot 2'}
        sidecar.write(json.dumps(event) + '\n')
    fake = folder / 'fake_lhtool.py'
    fake.write_text('''\
import json
import os
from pathlib import Path
import sys

args = sys.argv[1:]
assert args[0] == 'session'
assert args[1] == 'capture.lhraw' and Path(args[1]).is_file()
assert args[args.index('--room') + 1] == 'roommap.json'
assert args[args.index('--trace') + 1] == 'trace.jsonl'
assert Path(os.environ['APPDATA']).parent == Path.cwd()
assert Path(os.environ['LOCALAPPDATA']).parent == Path.cwd()
assert Path(os.environ['TEMP']).parent == Path.cwd()
with Path(args[args.index('--trace') + 1]).open('x', encoding='utf-8') as trace:
    for i in range(300):
        for index, serial in enumerate(''' + repr(DEVICES) + '''):
            host = ''' + repr(start + .05) + ''' + i / 10
            row = {'serial': serial, 't': host, 'ft': host - .02, 'pt': host,
                   'position': [index*.3 + (i % 30)/100, 1.6 - index*.4, -1],
                   'orientation': [1, 0, 0, 0], 'valid': True, 'state': 'tracking'}
            trace.write(json.dumps(row) + '\\n')
print(json.dumps({'base': ''' + repr(STATION) + ''', 'channel': 1}))
''', encoding='utf-8')
    return path, fake
