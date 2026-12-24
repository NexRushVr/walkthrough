"""A capture with any devices, stations, length and replay rows, for command-line tests."""

import gzip
import json
import struct
import zipfile

HMD, HAND, TRACKER, SPARE = 'LHR-ABCDEF01', 'LHR-11223344', 'LHR-AAAA0001', 'LHR-AAAA0002'
STATION, OTHER_STATION = 'LHB-12345678', 'LHB-ABCDEF02'

FAKE = '''\
import json
import sys
from pathlib import Path

args = sys.argv[1:]
spec = json.loads(Path(__file__).with_name('spec.json').read_text(encoding='utf-8'))
if spec['exit']:
    sys.stderr.write('stopped\\n')
    sys.exit(spec['exit'])
used = None
if spec['room_dependent']:
    # Like the driver: the saved room that holds a station heard in the recording places every pose.
    heard = {int(event['base'].split('-')[1], 16) for event in spec['events']}
    saved = json.loads(Path(args[args.index('--room') + 1]).read_text(encoding='utf-8'))
    used = next(room for room in saved['rooms'] if heard & {base['serial'] for base in room['bases']})
with Path(args[args.index('--trace') + 1]).open('x', encoding='utf-8') as trace:
    for row in spec['rows']:
        if used and row.get('position'):
            row['position'][1] += used['bases'][0]['pose']['position'][1]
        trace.write(json.dumps(row) + '\\n')
for line in spec['events']:
    print(json.dumps(line))
'''


def station_number(name):
    return int(name.split('-')[1], 16)


def trace_rows(devices, start, seconds, *, rate=10, state=None):
    """state(serial, seconds from the start) gives 'tracking', 'lost' or None for no row."""
    rows = []
    for i in range(int(seconds * rate)):
        for index, serial in enumerate(devices):
            elapsed = .05 + i / rate
            value = state(serial, elapsed) if state else 'tracking'
            if value is None:
                continue
            host = start + elapsed
            rows.append({'serial': serial, 't': host, 'ft': host - .02, 'pt': host,
                         'position': [index * .3 + (i % 30) / 100, 1.6 - index * .4, -1],
                         'orientation': [1, 0, 0, 0], 'valid': value == 'tracking', 'state': value})
    return rows


def room_map(stations=(STATION,)):
    return {'rooms': [{'id': 1, 'floorAligned': True, 'bases': [
        {'serial': station_number(name), 'pose': {'position': [i * 2, 2, 0], 'orientation': [1, 0, 0, 0]}}
        for i, name in enumerate(stations)]}]}


def make(folder, *, devices=(HMD, HAND), start=100., seconds=30., stations=(STATION,), heard=((STATION, 1),),
         rows=None, state=None, report_step=None, tool_exit=0, room=None, room_dependent=False):
    """Write the capture, its room map, a sidecar and an offline lhtool stand-in. -> (recording, tool)"""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / 'synthetic-room.lhraw'
    with path.open('xb') as capture:
        capture.write(b'LHRAW001')
        for endpoint, serial in enumerate(devices, 1):
            ident = serial.encode('ascii')
            kind = 'hmd' if endpoint == 1 else 'controller' if endpoint == 2 else 'generic_tracker'
            config = json.dumps({'device_class': kind}).encode()
            capture.write(struct.pack('<BHHHBBI', 1, endpoint, 0x28DE, 0, 0, 3 if endpoint == 1 else 2, len(ident)))
            capture.write(ident + struct.pack('<bbI', -1, -1, len(config)) + config)
        times = ([start + k * report_step for k in range(int(round(seconds / report_step)) + 1)]
                 if report_step else (start, start + seconds))
        for host in times:
            for endpoint in range(1, len(devices) + 1):
                capture.write(struct.pack('<BdHBHB', 2, host, endpoint, 1, 1, 1))
    (folder / 'roommap.json').write_text(json.dumps(room or room_map(stations)), encoding='utf-8')
    with gzip.open(path.with_suffix('.driver.jsonl.gz'), 'wt', encoding='utf-8') as sidecar:
        for i, serial in enumerate(devices[1:]):
            event = {'t': start + 1. + i, 'event': f'{serial}: connected to receiver TEST-RADIO-A'}
            sidecar.write(json.dumps(event) + '\n')
    spec = {'rows': trace_rows(devices, start, seconds, state=state) if rows is None else rows,
            'events': [{'base': name, 'channel': channel} for name, channel in heard],
            'exit': tool_exit, 'room_dependent': room_dependent}
    (folder / 'spec.json').write_text(json.dumps(spec), encoding='utf-8')
    fake = folder / 'fake_lhtool.py'
    fake.write_text(FAKE, encoding='utf-8')
    return path, fake


def report_zip(recording, name='openhouse-report-20000101-120000-1.zip'):
    target = recording.parent / name
    with zipfile.ZipFile(target, 'x') as archive:
        archive.write(recording, 'recording/' + recording.name)
        archive.write(recording.with_suffix('.driver.jsonl.gz'), 'recording/' + recording.stem + '.driver.jsonl.gz')
        archive.write(recording.with_name('roommap.json'), 'config/roommap.json')
    return target
