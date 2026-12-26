"""The replay's outputs are read once: the poses and the check before a save come from the same pass."""
from array import array
import json
import math
import os

import numpy as np
import pytest

from walkthrough import driver_log, extract, replay

DEVICES = ['LHR-ABCDEF01', 'LHR-ABCDEF02']


def row(t, serial=DEVICES[0], valid='1', state='tracking', x='1.000000', ft=None, pt=None):
    """A trace row as lhtool 1.0.5 writes it."""
    return (f'{{"t":{t},"serial":"{serial}","valid":{valid},"state":"{state}","result":1,"position":[{x},0.250000,-1.500000],'
            '"orientation":[0.7071068,0.0000000,0.7071068,0.0000000],"velocity":[0.00000,0.00000,0.00000],'
            f'"acceleration":[0.000,0.000,0.000],"ft":{ft or t},"fp":[0.000000,0.000000,0.000000],"pt":{pt or t}}}')


ROWS = [row('100.000000', state='disconnected', valid='0')] + [
    row(f'{100 + i * .01:.6f}', x=f'{i * .001:.6f}') for i in range(1, 400)]
ODD = {
    'nothing odd': [],
    'second device': [row('101.005000', DEVICES[1])],
    'unknown device': [row('101.005000', 'LHR-00000000')],
    'state change': [row('102.000000', state='uninitialized', valid='0'), row('102.010000')],
    'true and false': [row('102.5', valid='true'), row('102.6', valid='false')],
    'old light': [row('103.000000', ft='102.000000', pt='103.000000')],
    'no light': [row('103.000000', ft='0.000000', pt='0.000000')],
    'exponent': [row('1.0305e2')],
    'extra key': [row('103.5')[:-1] + ',"new":[1,2]}'],
    'no state': ['{"note":"x"}'],
    'no position': ['{"t":103.1,"serial":"LHR-ABCDEF01","state":"lost","valid":0}'],
    'blank lines': ['', '   '],
    'leading zero': [row('0103.7')],
    'time is not a number': [row('NaN')],
    'position without end': [row('104.0', x='Infinity')],
    'valid is 2': [row('104.1', valid='2')],
    'short position': [row('104.2').replace('[1.000000,0.250000,-1.500000]', '[1.0,2.0]')],
    'no orientation': [row('100.5').replace('"orientation":[0.7071068,0.0000000,0.7071068,0.0000000],', '')],
    'serial is a number': [row('104.3').replace('"LHR-ABCDEF01"', '7')],
    'escaped serial': [row('104.4', serial='LHR-ABCDEF0\\u0031')],
    'row is a list': ['[1,2,3]'],
    'not JSON': ['{oops'],
    'not JSON, with a state': ['{"state":oops'],
    'huge number': [row('104.5', x='1' + '0' * 400)],
    'whole seconds': [row('105', state='lost', valid='0'), row('106')],
    'digits of another script': [row('10\u0664.6')],
    'spaces': [row('104.7').replace(',"serial"', ', "serial"')],
    'tab in a name': [row('104.8', serial='LHR-ABCDEF\t1')],
    'quote in a name': [row('104.9', serial='LHR-ABCDEF\\"1')],
    'cut off': [row('105.0')[:-40]],
}


@pytest.fixture
def result(tmp_path):
    room = {'rooms': [{'bases': [{'serial': 'LHB-ABCDEF03', 'pose': {'position': [0, 2, 0], 'orientation': [1, 0, 0, 0]}}]}]}
    (tmp_path / 'roommap.json').write_text(json.dumps(room), encoding='utf-8')
    (tmp_path / 'stdout.jsonl').write_text('{"event":"x","t":0.0}\n', encoding='utf-8')
    return replay.ReplayResult(tmp_path / 'trace.jsonl', tmp_path / 'roommap.json', tmp_path / 'stdout.jsonl')


def outcome(compute):
    try:
        return 'done', compute()
    except Exception as error:
        return type(error).__name__, str(error)


def two_pass_poses(trace, t0, devices, n, *, changes=None, cancel=None):
    """extract.read_poses as it was when the check read the trace again: every row through json."""
    rows = {d: (array('d'), array('f'), array('f')) for d in devices}
    last = {}
    states = {}
    with replay.open_text(trace) as f:
        for index, line in enumerate(f):
            if index % 4096 == 0:
                replay.check_cancel(cancel)
            if '"state"' not in line:
                continue
            j = json.loads(line)
            d = j['serial']
            if changes is not None and states.get(d) != j['state']:
                states[d] = j['state']
                changes.append([j['t'], d, j['state']])
            if 'position' not in j:
                continue
            if d not in rows or j['state'] != 'tracking' or not j['valid'] or j['ft'] <= 0:
                continue
            if not -0.005 <= j['pt'] - j['ft'] < extract.FRESH_LIGHT_S:
                continue
            rt = j['t'] - t0
            mark = math.floor(rt / 0.025)
            if d in last and mark <= last[d]:
                continue
            last[d] = mark
            t, p, q = rows[d]
            t.append(rt)
            p.extend(j['position'])
            q.extend(j['orientation'])
    pos = np.empty((n, len(devices), 3), np.float32)
    quat = np.empty((n, len(devices), 4), np.float32)
    kind = np.empty((n, len(devices)), np.uint8)
    for i, d in enumerate(devices):
        t, p, q = map(np.asarray, rows[d])
        data = t, np.ones(len(t), bool), p.reshape(-1, 3), q.reshape(-1, 4)
        pos[:, i], quat[:, i], kind[:, i] = extract.poses_on_bins(data, n, extract.BIN)
    return pos, quat, kind


def poses(read, result, **more):
    changes = []
    arrays = read(result.trace, 100., DEVICES, 60, changes=changes, **more)
    return [a.tobytes() for a in arrays], json.dumps(changes)


@pytest.mark.parametrize('place', [0, 200, 400])
@pytest.mark.parametrize('odd', ODD)
def test_one_pass_decides_like_two(result, odd, place):
    result.trace.write_text('\n'.join(ROWS[:place] + ODD[odd] + ROWS[place:]) + '\n', encoding='utf-8')
    plain = outcome(lambda: poses(two_pass_poses, result))
    assert outcome(lambda: poses(extract.read_poses, result)) == plain
    assert outcome(lambda: poses(extract.read_poses, result, checked=result.checked_trace)) == plain
    full = outcome(lambda: replay.validate_result(replay.ReplayResult(result.trace, result.roommap, result.stdout), None))
    assert outcome(lambda: replay.validate_result(result, None)) == full
    if plain[0] == 'done':
        # A trace that would be refused is read again, by the check itself. It then says why.
        assert bool(result.checked_trace) == (full[0] == 'done')


@pytest.mark.parametrize('rows', [[], ['{"note":"x"}']])
def test_trace_without_a_device_is_refused(result, rows):
    result.trace.write_text('\n'.join(rows), encoding='utf-8')
    poses(extract.read_poses, result, checked=result.checked_trace)
    assert not result.checked_trace
    with pytest.raises(ValueError, match='Cannot read replay poses'):
        replay.validate_result(result, None)


def test_checked_trace_is_not_read_again_unless_it_changed(result, monkeypatch):
    result.trace.write_text('\n'.join(ROWS) + '\n', encoding='utf-8')
    poses(extract.read_poses, result, checked=result.checked_trace)
    opened, real = [], replay.open_text
    monkeypatch.setattr(replay, 'open_text', lambda path: opened.append(path) or real(path))
    replay.validate_result(result, None)
    assert result.trace not in opened
    with result.trace.open('a', encoding='utf-8') as f:
        f.write('{oops')
    with pytest.raises(ValueError, match='Cannot read replay poses'):
        replay.validate_result(result, None)
    assert result.trace in opened
    os.utime(result.trace, ns=(1, 1))  # the same length with another time counts as changed too
    assert replay.file_signature(result.trace.stat()) not in result.checked_trace


def test_events_are_found_without_parsing_telemetry(tmp_path):
    path = tmp_path / 'stdout.jsonl'
    path.write_text('\n'.join([
        'lhtool 1.0.5', '', '{"event":"LHR-ABCDEF01: attached","serial":"LHR-ABCDEF01","t":101.5}',
        '{"fps":100,"t":102.0}', '  {"t":103.0,"event":"later"}', '{"event":7,"t":104.0}', '{"event":"no time"}',
        '{"note":"\\"event\\"","t":105.0}']), encoding='utf-8')
    found = list(driver_log.replay_rows(path, 100.))
    assert found == list(driver_log.replay_rows(path, 100., every=True))
    assert found == [(1.5, 'LHR-ABCDEF01', 'LHR-ABCDEF01: attached'), (3., None, 'later'), (None, None, 'no time')]
    path.write_text('{"event":"x","t":"soon"}', encoding='utf-8')
    for every in (False, True):
        with pytest.raises(ValueError, match='replay event time'):
            list(driver_log.replay_rows(path, 100., every=every))
    # The check of a new replay still parses everything.
    path.write_text('{"event":"x","t":1.0}\n{"fps":oops}\n', encoding='utf-8')
    assert len(list(driver_log.replay_rows(path, 0.))) == 1
    with pytest.raises(ValueError):
        list(driver_log.replay_rows(path, 0., every=True))


def test_rows_of_lhtool_take_the_short_way():
    assert all(extract.LHTOOL_ROW.fullmatch(line + '\n') for line in ROWS)
    short = [name for name, rows in ODD.items() if rows and all(extract.LHTOOL_ROW.fullmatch(line) for line in rows)]
    assert short == ['second device', 'unknown device', 'state change', 'old light', 'no light']
