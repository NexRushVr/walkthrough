"""An invented evening for the first look: the live log, the recording and the driver log beside it. No real data."""

from datetime import datetime, timedelta
import gzip
import json
import struct
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile

FOOT, WAIST, CHEST, SPARE = (f'LHR-ABCDEF0{i}' for i in range(1, 5))
RIGHT, LEFT = 'LHR-ABCDEF11', 'LHR-ABCDEF12'
STARTED = datetime(2000, 1, 2, 21, 0)  # the first line of the log
ROOM = '{"rooms": []}'
ZERO = 5000.  # the first record of a recording, on the clock that its driver log shares


def line(t, text, level='INFO'):
    return f'{STARTED + timedelta(seconds=t):%Y-%m-%d %H:%M:%S}.{round(t % 1 * 1000):03} [{level}] {text}\n'


def state(t, device, change):
    return line(t, f'{device}: {device}: {change}')


def lost(device, t, length):
    return (state(t, device, 'coasting -> lost')
            + state(t + length, device, '----- REACQUIRED base ABCD0001 distance 2.00m (located) -----')
            + state(t + length, device, 'lost -> tracking'))


def off(device, t, length):
    """A disconnect in the order of a real log. The device is set up again when it is back, and tracks 3 seconds later."""
    return (line(t, f'{device}: {device} disconnected') + line(t, f'{device}: disconnected from the dongle, slot 0')
            + line(t + length - 3, f'{device}: connected on the dongle, slot 0')
            + state(t + length - 3, device, 'tracking -> uninitialized') + state(t + length, device, 'uninitialized -> tracking'))


def session(*rows, devices=(FOOT, WAIST, CHEST, RIGHT, LEFT), until=3000.):
    """A live log. Every device tracks from the start."""
    found = [line(0, 'openhouse 1.0.5-abcdef1: liblh session started (live USB)')]
    found += [state(5 + i, device, 'uninitialized -> tracking') for i, device in enumerate(devices)]
    return ''.join(sorted((*''.join((*found, *rows)).splitlines(True), line(until, 'light mode LH2'))))


def name(t, last=False):
    return f"recording-{STARTED + timedelta(seconds=t):%Y%m%d-%H%M%S}{'-last' if last else ''}.lhraw"


def recorded(start, end):
    path = 'C:/data/recordings/' + name(start)
    return line(start, 'recording to ' + path) + line(end, f'recording stopped: {path}; saving the bug report')


def saved(t):
    return line(t, f'saved the last minutes: C:/data/recordings/{name(t, True)}; saving the bug report')


def capture(seconds, rate=10):
    """A recording of this length: reports with one byte each."""
    rows = [b'\x02' + struct.pack('<dHBH', ZERO + i / rate, 1, 0, 1) + b'x' for i in range(int(seconds * rate) + 1)]
    return b'LHRAW001' + b''.join(rows)


def info(t=3000., recording=None):
    return (f'openhouse 1.0.5-abcdef1\nsaved {STARTED + timedelta(seconds=t):%Y-%m-%d %H:%M:%S}\nsystem: Windows\n'
            + (f'recording: {recording}\n' if recording else '') + '\ndevices:\n'
            f'  {FOOT} tracker VIVE Tracker 3.0 MV: connected, tracking\n'
            f'  {RIGHT} controller Knuckles Right: connected, tracking\n'
            f'  {LEFT} controller Knuckles Left: connected, tracking\n')


def report(path, log=None, *, recording=None, data=None, previous=None, driver=None, notes=None, room=ROOM, extra=()):
    """A bug report as openhouse writes it."""
    recording = recording or name(600)
    members = {'info.txt': info(recording=recording) if notes is None else notes, 'config/roommap.json': room,
               'logs/openhouse.txt': log, 'logs/openhouse.previous.txt': previous, **dict(extra)}
    path.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(path, 'w', ZIP_DEFLATED) as archive:
        archive.writestr('recording/' + recording, capture(5) if data is None else data, ZIP_STORED)
        if driver is not None:
            archive.writestr(f"recording/{recording.partition('.lhraw')[0]}.driver.jsonl.gz", driver, ZIP_STORED)
        for member, text in members.items():
            if text is not None:
                archive.writestr(member, text)
    return path


def driver_log(*rows, seconds=120., zero=ZERO):
    """The driver log beside a recording: a pose every second and these (t, event) rows."""
    poses = [(t, json.dumps(dict(t=zero + t, pose=FOOT, p=[0, 1, 0]))) for t in range(int(seconds) + 1)]
    events = [(t, json.dumps(dict(event=text, level='INFO', t=zero + t))) for t, text in rows]
    return gzip.compress('\n'.join(text for _, text in sorted(poses + events, key=lambda row: row[0])).encode() + b'\n')
