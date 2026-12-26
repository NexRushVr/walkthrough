"""Jumps and freezes found in the replay. The jump rule itself: test_driver_sidecar.py."""

import gzip
import json
import math

import numpy as np
import pytest

from walkthrough import driver_sidecar, extract, jumps

FOOT, HAND = 'LHR-ABCDEF01', 'LHR-ABCDEF02'
START = 5000.


def row(t, p=(0., 1., 0.), v=(0., 0., 0.), state='tracking', *, serial=FOOT, valid=1, **fields):
    light = t - (.2 if state == 'coasting' else .01)
    return dict(t=t, serial=serial, valid=valid, state=state, result=200 if state == 'tracking' else 201,
                position=list(p), orientation=[1., 0., 0., 0.], velocity=list(v), acceleration=[0., 0., 0.],
                ft=light, fp=[0., 0., 0.], pt=t, **fields)


def ticks(start, seconds):
    return [START + start + i / 100 for i in range(round(100 * seconds))]


def rest(start, seconds, p=(0., 1., 0.), state='tracking', **fields):
    return [row(t, p, state=state, **fields) for t in ticks(start, seconds)]


def found(rows, start=START):
    watch = jumps.Watch()
    for item in rows:
        watch.add(item)
    return watch.result(start)


def info(*devices):
    return dict(devices=list(devices) or [FOOT], bin_s=.1)


def moving(seconds, *, accel=0., gyro=0., samples=100):
    """Motion sums for one device, as in the analysis cache: count, squared g and squared degrees a second."""
    n = round(10 * seconds)
    return np.tile(np.array([samples, samples * accel ** 2, samples * gyro ** 2], np.float32), (n, 1, 1))


def report(rows, seconds, **motion):
    return jumps.summarize(found(rows), info(), moving(seconds, **motion), seconds)


def test_a_step_in_the_replay_is_a_jump_with_its_time_and_size():
    result = found(rest(0, 3) + rest(3, 2, (.24, 1., 0.)))
    assert list(result) == [FOOT]
    assert result[FOOT]['jumps'] == [[3., .24]]
    assert result[FOOT]['freezes'] == []


def test_the_rule_is_the_one_of_the_driver_log(tmp_path):
    """The same poses, once as a replay's trace and once as the live driver's log, give the same jumps."""
    rng = np.random.default_rng(7)
    poses, p, v = [], np.array([0., 1., 0.]), np.zeros(3)
    for i, t in enumerate(ticks(0, 30)):
        speed = np.array([math.sin(t), .5 * math.cos(3 * t), math.sin(2 * t)])
        p = p + (v + speed) / 200
        v = speed
        if i % 370 == 250:
            p = p + rng.normal(0, .1, 3)
        state = 'coasting' if i % 500 > 460 else 'lost' if 1200 < i < 1230 else 'tracking'
        poses.append(row(t, map(float, p), map(float, v), state))
    lines = [json.dumps(dict(t=r['t'], pose=FOOT, valid=1, held=int(r['state'] == 'lost'), connected=1,
                             result=r['result'], p=r['position'], q=[1, 0, 0, 0], v=r['velocity'], w=[0, 0, 0],
                             offset=0., world=[0, 0, 0, 1, 0, 0, 0])) for r in poses]
    log = tmp_path / 'made.driver.jsonl.gz'
    log.write_bytes(gzip.compress('\n'.join(lines).encode()))
    live = driver_sidecar.read(log, pose_hz=0).devices[FOOT].jumps
    assert len(live) >= 5
    assert found(poses)[FOOT]['jumps'] == [[round(t - START, 3), round(size, 4)] for t, size in live]


def test_nothing_to_say_about_a_quiet_replay():
    assert found(rest(0, 5)) == {}
    assert report(rest(0, 5), 5) == dict(jump_m=.05, devices={})


@pytest.mark.parametrize('size,counts', [(.144, 0), (.146, 1), (.15, 1)])
def test_the_limit_goes_by_the_centimetres_a_page_shows(size, counts):
    row_ = report(rest(0, 3) + rest(3, 2, (size, 1., 0.)), 5)['devices'][FOOT]
    assert row_['large_jumps'] == counts == (f'{100 * size:.0f}' == '15')


def test_a_replay_without_speeds_is_not_measured():
    rows = rest(0, 3) + rest(3, 2, (.24, 1., 0.))
    for item in rows:
        del item['velocity']
    assert found(rows) is None
    assert jumps.summarize(None, info(), moving(5), 5) is None


@pytest.mark.parametrize('field,value', [('velocity', None), ('velocity', [1, 2]), ('position', 'x'), ('velocity', ['a', 'b', 'c'])])
def test_an_odd_row_ends_the_measuring_and_nothing_else(field, value):
    rows = rest(0, 3)
    rows[150][field] = value
    assert found(rows) is None


def test_a_size_no_room_has_is_dropped():
    assert found(rest(0, 3) + rest(3, 2, (1e5, 1., 0.))) == {}
    assert found(rest(0, 3) + rest(3, 2, (1e200, 1., 0.))) is None


def test_the_path_is_seen_from_the_side_and_starts_at_the_jump():
    # It walks along x, then jumps 18 cm across, 24 cm along z and 10 cm down.
    walk = [row(t, (.5 * (t - START), 1., 0.), (.5, 0., 0.)) for t in ticks(0, 3)]
    after = [row(t, (.5 * (t - START) + .18, .9, .24), (.5, 0., 0.)) for t in ticks(3, 2)]
    result = found(walk + after)[FOOT]
    path = {t: (along, up) for t, along, up in result['path']}
    assert result['jumps'] == [[3., .3162]]
    assert min(path) >= -1. and max(path) <= 1. and len(path) < 150
    assert path[-.01] == (0., 0.)
    along, up = path[0.]
    assert along == pytest.approx(.3 + .6 * .005, abs=.002) and up == -.1
    # Before the jump it came from behind, by the share of its walk that lies in this direction.
    first = min(path)
    assert first < -.97 and path[first][0] == pytest.approx(.6 * .5 * (first + .01), abs=.002)


def test_a_jump_straight_up_has_a_path_too():
    result = found(rest(0, 3) + rest(3, 2, (0., 1.3, 0.)))[FOOT]
    assert [point for point in result['path'] if point[0] == 0.] == [[0., 0., .3]]


def test_the_path_belongs_to_the_largest_jump():
    result = found(rest(0, 3) + rest(3, 3, (.3, 1., 0.)) + rest(6, .3, (.4, 1., 0.)) + rest(6.3, 3, (.2, 1., 0.)))[FOOT]
    assert [size for _, size in result['jumps']] == [.3, .1, .2]
    assert max(along for _, along, _ in result['path']) == .3


def test_a_later_largest_jump_takes_the_path_over():
    result = found(rest(0, 3) + rest(3, .4, (.1, 1., 0.)) + rest(3.4, 3, (.5, 1., 0.)))[FOOT]
    assert max(along for _, along, _ in result['path']) == .4


def test_a_path_ends_where_tracking_was_lost():
    rows = rest(0, 3) + rest(3, .5, (.3, 1., 0.)) + rest(3.5, 1, (0., 0., 0.), 'lost', valid=0)
    result = found(rows)[FOOT]
    assert result['jumps'] == [[3., .3]]
    assert max(t for t, _, _ in result['path']) < .5


def test_standing_still_without_light_while_the_sensors_move_is_a_freeze():
    rows = rest(0, 3) + rest(3, 1.8, state='coasting') + rest(4.8, 2, (.3, 1., 0.))
    result = report(rows, 7, accel=.3)['devices'][FOOT]
    assert result['longest_freezes'] == [dict(recording_s=3., duration_s=1.8)]
    assert result['freezes'] == 1 and result['jumps'] == 1 and result['large_jumps'] == 1


@pytest.mark.parametrize('motion,freezes', [
    (dict(accel=.11), 1), (dict(accel=.09), 0), (dict(gyro=46), 1), (dict(gyro=44), 0), (dict(accel=.3, samples=0), 0)])
def test_only_moving_sensors_tell_a_freeze_from_a_rest(motion, freezes):
    rows = rest(0, 3) + rest(3, 1.8, state='coasting') + rest(4.8, 2, (.3, 1., 0.))
    assert report(rows, 7, **motion)['devices'][FOOT]['freezes'] == freezes


@pytest.mark.parametrize('seconds,freezes', [(.48, 0), (.52, 1)])
def test_a_freeze_lasts_half_a_second(seconds, freezes):
    rows = rest(0, 3) + rest(3, seconds, state='coasting') + rest(3 + seconds, 2)
    found_here = report(rows, 6, accel=.3)['devices']
    assert found_here.get(FOOT, {}).get('freezes', 0) == freezes


def test_a_position_that_goes_on_moving_did_not_freeze():
    slow = [row(t, (.06 * (t - START), 1., 0.), (.06, 0., 0.), 'coasting') for t in ticks(3, 1)]
    assert report(rest(0, 3, (.18, 1., 0.)) + slow + rest(4, 2, (.24, 1., 0.)), 6, accel=.3)['devices'] == {}


def test_a_freeze_that_ends_in_lost_tracking_is_part_of_the_interruption():
    rows = rest(0, 3) + rest(3, 1.8, state='coasting') + rest(4.8, 1, state='lost', valid=0) + rest(5.8, 2)
    assert report(rows, 8, accel=.3)['devices'] == {}


def light(seconds, *stretches, usual=33, step=.1):
    """Recorded sweeps per bin for one device and two stations: (start, end, sweeps) set apart from the usual."""
    seen = np.zeros((round(seconds / step), 1, 2), np.uint16)
    seen[:, 0] = usual - usual // 3, usual // 3
    for start, end, sweeps in stretches:
        seen[round(start / step):round(end / step), 0] = sweeps, 0
    return seen


@pytest.mark.parametrize('stretches,share', [
    ((), 1.), ([(3, 4.8, 0)], 0.), ([(3, 4.8, 11)], .33), ([(3, 3.9, 0)], .5),
    ([(2.8, 5., 0)], 0.),    # the time around it does not change what is said about the stretch itself
    ([(0, 7, 0)], None)])    # it never had light in this recording: there is no usual to compare with
def test_a_freeze_knows_how_much_light_the_recording_has_for_it(stretches, share):
    rows = rest(0, 3) + rest(3, 1.8, state='coasting') + rest(4.8, 2, (.3, 1., 0.))
    cache = dict(motion=moving(7, accel=.3), seen=light(7, *stretches), jumps=np.asarray(json.dumps(found(rows))))
    data = jumps.run(cache, info(), None, 7)
    freeze, = data['devices'][FOOT]['longest_freezes']
    # Only bins that lie completely in the stretch count, so half of it can be one bin more or less.
    assert freeze.get('light_share') == (share if share is None else pytest.approx(share, abs=.04))
    assert ('light_share' in freeze) == (share is not None)
    assert jumps.devices(dict(jumps=json.loads(json.dumps(data))))
    del cache['seen']
    assert 'light_share' not in jumps.run(cache, info(), None, 7)['devices'][FOOT]['longest_freezes'][0]


def test_rows_that_are_missing_are_no_freeze():
    rows = rest(0, 3) + rest(3, .1, state='coasting') + rest(9, .1, state='coasting') + rest(9.1, 2)
    assert report(rows, 12, accel=.3)['devices'] == {}


def test_a_rest_with_light_is_no_freeze():
    assert report(rest(0, 8), 8, accel=.3)['devices'] == {}


def test_only_the_time_of_the_recording_counts():
    rows = rest(0, 3) + rest(3, 5, (.24, 1., 0.)) + rest(8, 2, (.5, 1., 0.))
    row_ = jumps.summarize(found(rows), info(), moving(6), 6)['devices'][FOOT]
    assert row_['jumps'] == 1 and row_['largest_jumps'] == [dict(recording_s=3., distance_m=.24)]
    assert row_['path'] == []  # it shows the larger one that came later
    assert jumps.summarize(found(rows, START + 5), info(), moving(6), 6)['devices'][FOOT]['jumps'] == 1


def test_a_moment_that_does_not_count_is_left_out():
    rows = rest(0, 3) + rest(3, 1.8, state='coasting') + rest(4.8, 2, (.3, 1., 0.)) + rest(6.8, 2, (.5, 1., 0.))
    motion = moving(9, accel=.3)
    row_ = jumps.summarize(found(rows), info(), motion, 9, lambda serial, t: serial == FOOT and t < 6)['devices'][FOOT]
    assert row_['freezes'] == 0 and row_['largest_jumps'] == [dict(recording_s=6.8, distance_m=.2)]
    assert jumps.summarize(found(rows), info(), motion, 9, lambda *_: True)['devices'] == {}


def test_a_report_counts_all_and_lists_the_largest():
    rows, x = rest(0, 3), 0.
    for i in range(30):
        x += .06 + .005 * i
        rows += rest(3 + i, 1, (x, 1., 0.))
    row_ = report(rows, 33)['devices'][FOOT]
    assert row_['jumps'] == 30 and row_['large_jumps'] == 12 and len(row_['largest_jumps']) == jumps.LISTED
    assert row_['largest_jumps'][0] == dict(recording_s=32., distance_m=.205)
    sizes = [jump['distance_m'] for jump in row_['largest_jumps']]
    assert sizes == sorted(sizes, reverse=True)


def test_devices_do_not_mix():
    rows = rest(0, 3) + rest(3, 2, (.24, 1., 0.))
    other = rest(0, 5, (2., 1., 0.), serial=HAND)
    both = sorted(rows + other, key=lambda item: item['t'])
    assert found(both) == found(rows)


def test_a_finished_trace_gives_the_same(tmp_path):
    rows = rest(0, 3) + rest(3, 1.8, state='coasting') + rest(4.8, 2, (.3, 1., 0.))
    trace = tmp_path / 'trace.jsonl'
    # Written as lhtool does, without spaces: a faster reader for such rows must feed the watch too.
    trace.write_text('{"solve":1}\n' + ''.join(json.dumps(item, separators=(',', ':')) + '\n' for item in rows), encoding='utf-8')
    watch = jumps.Watch()
    extract.read_poses(trace, START, [FOOT], 70, watch=watch)
    assert watch.result(START) == jumps.read(trace, START) == found(rows)
    assert found(rows)[FOOT]['jumps']


def test_a_report_has_the_jump_at_its_time_in_the_recording(tmp_path):
    """The whole way: a small recording and its trace, the saved analysis, and what the driver log page keeps of it."""
    from test_light_planes import split_session
    from walkthrough import driver_log

    source, replay = split_session(tmp_path / 'session')
    start = 100.  # of the recording. The trace begins later, as a replay has no position at first
    rows = [row(start + i / 100, (.24 if i >= 480 else 0., 1., 0.), state='coasting' if 300 <= i < 480 else 'tracking')
            for i in range(50, 1000)]
    replay.trace.write_text(''.join(json.dumps(item) + '\n' for item in rows), encoding='utf-8')
    cache = extract.build_cache(source, replay, tmp_path / 'cache.npz')
    with np.load(cache) as data:
        assert json.loads(str(data['info']))['capture_start'] == start
        saved = json.loads(str(data['jumps']))[FOOT]
    assert (saved['jumps'], saved['freezes']) == ([[4.8, .24]], [[3., 1.8]])
    replay.trace.unlink()  # nothing has to be read again
    driver_log.run(cache, tmp_path, 'made', stdout=replay.stdout)
    kept = json.loads((tmp_path / 'driver_log.json').read_bytes())['replay']['jumps']['devices'][FOOT]
    assert kept['jumps'] == 1 and kept['largest_jumps'] == [dict(recording_s=4.8, distance_m=.24)] and kept['path']


def test_an_older_analysis_is_read_from_its_trace(tmp_path):
    rows = rest(0, 3) + rest(3, 1.8, state='coasting') + rest(4.8, 2, (.3, 1., 0.))
    stdout = tmp_path / 'stdout.jsonl'
    header = dict(info(), capture_start=START)
    cache = dict(motion=moving(7, accel=.3))
    assert jumps.run(cache, header, stdout, 7) is None
    (tmp_path / 'trace.jsonl').write_text(''.join(json.dumps(item) + '\n' for item in rows), encoding='utf-8')
    fresh = dict(cache, jumps=np.asarray(json.dumps(found(rows))))
    assert jumps.run(cache, header, stdout, 7) == jumps.run(fresh, header, stdout, 7)
    assert jumps.run(cache, header, stdout, 7)['devices'][FOOT]['freezes'] == 1


def section(**changes):
    rows = rest(0, 3) + rest(3, 1.8, state='coasting') + rest(4.8, 2, (.3, 1., 0.)) + rest(6.8, 2, (.36, 1., 0.))
    data = json.loads(json.dumps(report(rows, 9, accel=.3)))
    data['devices'][FOOT].update(changes)
    return dict(jumps=data)


def test_events_for_the_timeline_are_the_large_jumps_and_the_freezes():
    assert list(jumps.events(section())) == [
        dict(kind='jump', device=FOOT, start_s=4.8, end_s=4.8, distance_m=.3, severity=60.3),
        dict(kind='freeze', device=FOOT, start_s=3., end_s=4.8, duration_s=1.8, severity=60.018)]
    assert not list(jumps.events(None)) and not list(jumps.events(dict(losses=[])))


@pytest.mark.parametrize('changes', [
    dict(jumps=-1), dict(jumps=True), dict(large_jumps=None), dict(largest_jumps=[]), dict(largest_jumps=[dict(recording_s=1)]),
    dict(largest_jumps=[dict(recording_s=float('nan'), distance_m=1)]), dict(longest_freezes='x'), dict(path=None),
    dict(longest_freezes=[dict(recording_s=3., duration_s=1.8, light_share='x')]), dict(path=[[1, 2]]), dict(path=[[0, 0, float('inf')]]), dict(path=[[0, 0, 0]] * 401), dict(freezes=0)])
def test_a_damaged_section_counts_as_not_measured(changes):
    assert jumps.devices(section()) and jumps.devices(section(**changes)) is None
    assert not list(jumps.events(section(**changes)))


@pytest.mark.parametrize('value', [None, 3, [], {}, dict(jumps=None), dict(jumps=dict(devices=[])), dict(jumps=dict(devices={'': {}}))])
def test_a_report_without_the_section_is_not_measured(value):
    assert jumps.devices(value) is None


def test_a_jump_while_nobody_wore_the_tracker_does_not_count(tmp_path, monkeypatch):
    """The driver log page finds out when a tracker was worn and hands it to the jump rule."""
    from test_light_planes import split_session
    from walkthrough import driver_log, wear

    source, replay = split_session(tmp_path / 'session')
    rows = [row(100. + i / 100, (.24*(i >= 300) + .3*(i >= 700), 1., 0.)) for i in range(50, 1000)]
    replay.trace.write_text(''.join(json.dumps(item) + '\n' for item in rows), encoding='utf-8')
    cache = extract.build_cache(source, replay, tmp_path / 'cache.npz')

    def kept(folder, *off):
        found = dict(devices={FOOT: dict(tracker=True, pose_s=5., off=[dict(start_s=a, end_s=b, when='before') for a, b in off])})
        monkeypatch.setattr(wear, 'measure', lambda *args, **options: found)
        out = tmp_path / folder
        out.mkdir()
        driver_log.run(cache, out, 'made', stdout=replay.stdout)
        jumped = json.loads((out / 'driver_log.json').read_bytes())['replay']['jumps']['devices']
        return [jump['recording_s'] for jump in jumped[FOOT]['largest_jumps']] if jumped else []

    assert kept('worn') == [7., 3.] and kept('floor', (0., 5.)) == [7.] and kept('never', (0., 10.)) == []
