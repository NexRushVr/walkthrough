"""What the live driver published while a session was recorded: synthetic driver logs only."""

import gzip
import json
import math
import tracemalloc

import numpy as np
import pytest

from walkthrough import driver_sidecar as ds

HEAD, FOOT = 'LHR-ABCDEF01', 'LHR-11223344'
IDENTITY = (0, 0, 0, 1, 0, 0, 0)
START = 5000.


def pose(t, serial=FOOT, p=(0, 1, 0), v=(0, 0, 0), *, valid=1, held=0, connected=1, result=200, offset=0.,
         world=IDENTITY):
    """One pose row as the driver prints it (recorder.hpp): fixed key order, flags as 0 and 1."""
    return ('{"t":%.6f,"pose":%s,"valid":%d,"held":%d,"connected":%d,"result":%d,"p":[%.5f,%.5f,%.5f],'
            '"q":[1.000000,0.000000,0.000000,0.000000],"v":[%.4f,%.4f,%.4f],"w":[0.0000,0.0000,0.0000],'
            '"offset":%.4f,"world":[%.5f,%.5f,%.5f,%.6f,%.6f,%.6f,%.6f]}'
            % (t, json.dumps(serial), valid, held, connected, result, *p, *v, offset, *world))


def event(t, text, level='DEBUG', *, sorted_keys=True):
    """A log row. Builds since the middle of December sort the keys; older ones start with the time."""
    row = {'event': text, 'level': level, 't': t} if sorted_keys else {'t': t, 'level': level, 'event': text}
    return json.dumps(row)


def write(path, lines, *, cut=0):
    data = gzip.compress(('\n'.join(lines) + '\n').encode())
    path.write_bytes(data[:len(data) - cut] if cut else data)
    return path


def moving(seconds, *, speed=(0., 0., 0.), start=START, origin=(0., 1., 0.), serial=FOOT, rate=100, **fields):
    """Poses along a straight line at a steady speed."""
    rows = []
    for i in range(round(seconds * rate)):
        dt = i / rate
        rows.append(pose(start + dt, serial, [o + s * dt for o, s in zip(origin, speed)], speed, **fields))
    return rows


def read(tmp_path, lines, *, cut=0, **options):
    return ds.read(write(tmp_path / 'recording-20000101-120000.driver.jsonl.gz', lines, cut=cut), **options)


def test_coasting_comes_from_the_published_poses(tmp_path):
    rows = (moving(2.) + moving(1.5, start=START + 2, result=201) + moving(1., start=START + 3.5)
            + moving(.5, start=START + 4.5, result=201) + moving(1., start=START + 5))
    log = read(tmp_path, rows)
    foot = log.devices[FOOT]
    assert [(round(a - START, 2), round(b, 2)) for a, b in foot.coasting] == [(2., 1.5), (4.5, .5)]
    assert foot.seconds['coasting'] == pytest.approx(2.)
    assert foot.seconds['tracking'] == pytest.approx(3.99)
    assert foot.lost == [] and foot.jumps == []
    assert log.span_s == pytest.approx(5.99) and log.complete and log.pose_rows == 600
    summary = ds.summarize(log, START)
    row = summary['devices'][FOOT]
    assert row['coasting_s'] == 2. and row['coasting_episodes'] == 2 and row['longest_coasting_s'] == 1.5
    assert row['jumps'] == 0 and row['largest_jump_m'] is None and row['lost_episodes'] == 0
    assert summary['recording_offset_s'] == 0. and summary['span_s'] == 5.99


def test_a_held_pose_is_lost_time_and_its_return_is_no_jump(tmp_path):
    # Lost: the driver holds the pose where it last saw the device, then light finds it a metre away.
    rows = (moving(1.) + moving(2., start=START + 1, held=1, result=201)
            + moving(1., start=START + 3, origin=(1., 1., 0.)))
    # SteamVR hides a lost tracker: an invalid pose at the origin, still out of range.
    rows += (moving(1., start=START + 4, valid=0, result=201, origin=(0., 0., 0.))
             + moving(1., start=START + 5, origin=(1., 1., 0.)))
    foot = read(tmp_path, rows).devices[FOOT]
    assert foot.coasting == [] and foot.jumps == []
    assert [(round(a - START, 2), round(b, 2)) for a, b in foot.lost] == [(1., 2.), (4., 1.)]
    assert foot.seconds['lost'] == pytest.approx(3.)


def test_settling_after_a_device_is_found_is_no_jump(tmp_path):
    # Start-up: the pose and the room fall into place within the first second.
    rows = moving(.5, valid=0, result=1) + moving(.3, start=START + .5) + moving(3., start=START + .8,
                                                                               origin=(1.5, 1., 0.))
    assert read(tmp_path, rows).devices[FOOT].jumps == []
    # Found again after a loss, the driver glides to the new place. Later the same move is a jump.
    rows = moving(2.) + moving(1., start=START + 2, held=1, result=201)
    rows += [pose(START + 3 + i * .01, p=(.1 * min(i, 5), 1, 0)) for i in range(150)]
    rows += moving(1., start=START + 4.5, origin=(1., 1., 0.))
    (t, size), = read(tmp_path, rows).devices[FOOT].jumps
    assert t - START == pytest.approx(4.5) and size == pytest.approx(.5, abs=.002)


def test_fast_motion_is_not_a_jump(tmp_path):
    # 6 cm between poses at 6 m/s: a rule on distance and speed alone would call every step a jump.
    foot = read(tmp_path, moving(3., speed=(6., 0., 0.))).devices[FOOT]
    assert foot.jumps == []
    # The same steps without the speed that explains them are one long jump.
    rows = [pose(START + i * .01, p=(.06 * max(0, i - 150), 1, 0)) for i in range(200)]
    assert len(read(tmp_path, rows).devices[FOOT].jumps) == 1


def test_a_step_the_speed_does_not_explain_is_a_jump(tmp_path):
    rows = moving(1., speed=(1., 0., 0.)) + moving(1., speed=(1., 0., 0.), start=START + 1, origin=(1.2, 1., 0.))
    foot = read(tmp_path, rows).devices[FOOT]
    (t, size), = foot.jumps
    assert t - START == pytest.approx(1.) and size == pytest.approx(.2, abs=.002)
    row = ds.summarize(read(tmp_path, rows), START - 3.)['devices'][FOOT]
    assert row['jumps'] == 1 and row['largest_jump_m'] == pytest.approx(.2, abs=.002)
    # Times count from the start of the log. The offset places them in the recording.
    assert row['largest_jumps'] == [dict(t=1., distance_m=row['largest_jump_m'])]
    assert row['longest_coasting'] == row['longest_lost'] == []


def test_a_correction_spread_over_a_few_poses_is_one_jump(tmp_path):
    # The driver glides to the corrected place: eight steps of 5 cm that the speed does not explain.
    rows = moving(1.)
    for i in range(8):
        rows.append(pose(START + 1 + i * .012, p=(.05 * (i + 1), 1, 0)))
    rows += moving(1., start=START + 1.1, origin=(.4, 1., 0.))
    foot = read(tmp_path, rows).devices[FOOT]
    (t, size), = foot.jumps
    assert t - START == pytest.approx(1.) and size == pytest.approx(.4, abs=.002)


def test_a_flicker_out_and_back_is_a_jump(tmp_path):
    rows = moving(1.) + [pose(START + 1., p=(.3, 1, 0))] + moving(1., start=START + 1.01)
    (t, size), = read(tmp_path, rows).devices[FOOT].jumps
    assert size == pytest.approx(.3, abs=.002)


def jumps(tmp_path, places, *, still=2.):
    """The jumps after two quiet seconds, as (seconds after them, cm). places: (time, x) of poses at rest."""
    rows = moving(still) + [pose(START + still + t, p=(x, 1, 0)) for t, x in places]
    # Quiet poses up to the end, so that the last jump is over.
    t, x = places[-1]
    rows += moving(1., start=START + still + t + .01, origin=(x, 1., 0.))
    found = read(tmp_path, rows).devices[FOOT].jumps
    return [(round(t - START - still, 2), round(size * 100, 1)) for t, size in found]


def test_a_jump_is_five_centimetres_or_more(tmp_path):
    assert jumps(tmp_path, [(0., .049)]) == []
    assert jumps(tmp_path, [(0., .051)]) == [(0., 5.1)]


def test_only_steps_of_more_than_a_centimetre_make_a_jump(tmp_path):
    # At 100 poses a second a step may be 1.25 cm: noise, or motion that speeds up. Ten small steps are drift.
    assert jumps(tmp_path, [(i * .01, .012 * (i + 1)) for i in range(10)]) == []
    assert jumps(tmp_path, [(i * .01, .013 * (i + 1)) for i in range(10)]) == [(0., 13.)]
    assert jumps(tmp_path, [(i * .01, .004 * (i % 2)) for i in range(100)]) == []


def test_steps_within_a_tenth_of_a_second_are_one_jump(tmp_path):
    def glide(apart):
        """A correction of 9 cm in three steps, with quiet poses between them."""
        return [(i * .01, .03 * (1 + min(2, i * 10 // round(apart * 1000)))) for i in range(40)]

    assert jumps(tmp_path, glide(.09)) == [(0., 9.)]
    assert jumps(tmp_path, glide(.12)) == []  # three moves of 3 cm, each on its own


def test_a_limb_may_speed_up_and_slow_down_between_two_poses(tmp_path):
    # At rest in both poses, 100 ms apart. 5 g makes 25 cm of that possible, and 1 cm is noise.
    assert jumps(tmp_path, [(.09, .25)]) == []
    assert jumps(tmp_path, [(.09, .27)]) == [(.09, 27.)]


def test_poses_further_apart_than_a_quarter_second_are_not_compared(tmp_path):
    assert jumps(tmp_path, [(.23, 2.)]) == [(.23, 200.)]
    assert jumps(tmp_path, [(.25, 9.)]) == []  # 260 ms after the last quiet pose
    # After the silence the poses are compared again.
    assert jumps(tmp_path, [(.25, 9.), (.26, 9.2)]) == [(.26, 20.)]


def test_the_first_second_after_a_device_is_found_does_not_count(tmp_path):
    assert jumps(tmp_path, [(0., .3)], still=.99) == []
    assert jumps(tmp_path, [(0., .3)], still=1.01) == [(0., 30.)]


@pytest.mark.parametrize('axis', range(3))
def test_the_mean_of_both_speeds_explains_a_hard_start(tmp_path, axis):
    # 8 g for 50 ms: from rest to 4 m/s. Either speed alone would leave 10 cm unexplained.
    rows = moving(2.)
    for i in range(20):
        t = i * .05
        place, speed = [0., 1., 0.], [0., 0., 0.]
        place[axis] += .5 * 80 * min(t, .05) ** 2 + 4 * max(0., t - .05)
        speed[axis] = 80 * min(t, .05)
        rows.append(pose(START + 2 + t, p=place, v=speed))
    assert read(tmp_path, rows).devices[FOOT].jumps == []


def test_a_pose_is_for_the_row_time_plus_its_offset(tmp_path):
    # From the third second on, poses are published 12 ms late while the tracker moves at 6 m/s. By the row times
    # it would seem to stop for 7 cm.
    rows = []
    for i in range(400):
        late = .012 if i >= 250 else 0.
        rows.append(pose(START + i * .01 + late, p=(.06 * i, 1, 0), v=(6., 0, 0), offset=-late))
    assert read(tmp_path, rows).devices[FOOT].jumps == []
    # The other way round: rows at a steady pace, but the poses are for a time 12 ms earlier than before.
    rows = [pose(START + i * .01, p=(.06 * i, 1, 0), v=(6., 0, 0), offset=-.012 if i >= 250 else 0.)
            for i in range(400)]
    assert len(read(tmp_path, rows).devices[FOOT].jumps) == 1


def test_a_pose_for_an_earlier_moment_is_not_compared(tmp_path):
    rows = moving(2.) + [pose(START + 2, p=(.3, 1, 0), offset=-.02)] + moving(1., start=START + 2.01)
    assert read(tmp_path, rows).devices[FOOT].jumps == []


def test_the_host_frame_is_applied(tmp_path):
    # The room moves under the pose and the host frame takes it back: what SteamVR shows stays put.
    rows = moving(1.) + moving(1., start=START + 1, origin=(.3, 1., 0.), world=(-.3, 0, 0, 1, 0, 0, 0))
    log = read(tmp_path, rows)
    assert log.devices[FOOT].jumps == []
    assert [round(t - START, 2) for t, *_ in log.world] == [0., 1.]
    # The frame alone moves: SteamVR shows the tracker 30 cm away.
    rows = moving(1.) + moving(1., start=START + 1, world=(.3, 0, 0, 1, 0, 0, 0))
    (t, size), = read(tmp_path, rows).devices[FOOT].jumps
    assert size == pytest.approx(.3, abs=.002)
    # A quarter turn about the vertical axis takes +x to -z, for the speed too.
    turn = (0, 0, 0, math.sqrt(.5), 0, math.sqrt(.5), 0)
    assert read(tmp_path, moving(3., speed=(6., 0., 0.), world=turn)).devices[FOOT].jumps == []
    log = read(tmp_path, moving(1., origin=(1., 1., 0.), world=turn))
    assert log.devices[FOOT].pos[0] == pytest.approx([0., 1., -1.], abs=1e-4)


def test_each_device_is_counted_on_its_own(tmp_path):
    rows = []
    for i in range(300):
        t = START + i * .01
        rows.append(pose(t, HEAD, (0, 1.7, 0)))
        rows.append(pose(t, FOOT, (.3, .1, 0), result=201 if 100 <= i < 150 else 200))
    log = read(tmp_path, rows)
    assert list(log.devices) == [HEAD, FOOT]
    assert log.devices[HEAD].coasting == [] and len(log.devices[FOOT].coasting) == 1
    assert log.devices[FOOT].seconds['coasting'] == pytest.approx(.5)


def test_reduced_rate_timeline(tmp_path):
    log = read(tmp_path, moving(2., speed=(1., 0., 0.)) + moving(1., start=START + 2, result=201,
                                                               origin=(2., 1., 0.)))
    foot = log.devices[FOOT]
    assert len(foot.t) == 30 and foot.pos.shape == (30, 3) and foot.state.shape == (30,)
    assert np.allclose(np.diff(foot.t), .1)
    assert foot.pos[10] == pytest.approx([1., 1., 0.], abs=1e-4)
    assert [ds.STATES[s] for s in foot.state[[0, 19, 20, 29]]] == ['tracking', 'tracking', 'coasting', 'coasting']
    slow = read(tmp_path, moving(2.), pose_hz=2).devices[FOOT]
    assert len(slow.t) == 4
    none = read(tmp_path, moving(2.), pose_hz=0).devices[FOOT]
    assert len(none.t) == 0 and none.rows == 200


def test_both_row_styles_and_the_other_row_kinds(tmp_path):
    callback = {'acceleration': [0, 0, 0], 'angularAcceleration': [0, 0, 0], 'callback': True, 'connected': True,
                'drift': False, 'headModel': False, 'headP': [0, 0, 0], 'headQ': [1, 0, 0, 0], 'held': False,
                'offset': -.004, 'p': [0, 1, 0], 'pose': HEAD, 'q': [1, 0, 0, 0], 'result': 201, 't': START + .5,
                'v': [0, 0, 0], 'valid': True, 'w': [0, 0, 0], 'world': list(IDENTITY)}
    rows = [
        json.dumps({'poll': True, 'revision': 3, 't': START}),
        json.dumps({'haptic': {'device': 1, 'duration': 0}, 'routed': FOOT, 't': START}),
        # A tracker-group row has a position and a pair, but it is not what SteamVR was given.
        json.dumps({'age': 0., 'connected': True, 'mode': 'shadow', 'p': [9, 9, 9], 'pair': [HEAD, FOOT],
                    'pt': START, 'q': [1, 0, 0, 0], 'source': HEAD, 't': START, 'valid': True}),
        json.dumps(dict(callback, result=200, t=START)), json.dumps(callback),
        json.dumps(dict(callback, result=200, t=START + 1)),
        event(START + .2, 'room solve: 179 keyframes (1 rejected), 8432 samples, rms 159 urad, 7 iterations, 133 ms'),
        event(START + .2, 'room solve: moved 0.4 mm 0.02 deg since last; next in 1.0 s', sorted_keys=False),
        event(START + .3, 'Using room steamvr1 (base 12345678)', 'INFO'),
        event(START + .4, f'{FOOT}: light diagnostics (10 s): 2952 frames, 2645 used', 'INFO'),
    ]
    log = read(tmp_path, rows)
    assert list(log.devices) == [HEAD] and log.pose_rows == 3 and log.skipped == 0
    assert [(round(a - START, 2), round(b, 2)) for a, b in log.devices[HEAD].coasting] == [(.5, .5)]
    assert [text.split(':')[0] for _, _, text in log.room] == ['room solve', 'room solve',
                                                               'Using room steamvr1 (base 12345678)']
    assert log.room[0][:2] == (START + .2, 'DEBUG')
    assert log.solves == [dict(t=START + .2, keyframes=179, rejected=1, samples=8432, rms_urad=159., moved_mm=.4,
                               moved_deg=.02)]
    assert log.events == 4


def test_print_rounding_is_not_a_new_host_frame(tmp_path):
    # One row style prints the host frame with five digits, the other with all of them.
    exact = [.1234567891, -.2, .3, math.sqrt(.5), 0., math.sqrt(.5), 0.]
    rows = []
    for i in range(200):
        t = START + i * .01
        rows.append(pose(t, FOOT, world=exact))
        rows.append(json.dumps({'callback': True, 'connected': True, 'held': False, 'offset': 0., 'p': [0, 1.7, 0],
                                'pose': HEAD, 'result': 200, 't': t, 'v': [0, 0, 0], 'valid': True, 'world': exact}))
    rows += moving(1., start=START + 2, world=[.5, -.2, .3, math.sqrt(.5), 0., math.sqrt(.5), 0.])
    log = read(tmp_path, rows)
    assert [round(t - START, 2) for t, *_ in log.world] == [0., 2.]
    assert ds.summarize(log, START)['room']['frame_changes'] == 1
    assert log.devices[HEAD].jumps == [] and len(log.devices[FOOT].jumps) == 1


def test_a_device_steamvr_never_saw_is_left_out_of_the_report(tmp_path):
    # The second tracker of a pair is published as switched off for the whole session.
    rows = moving(2.) + moving(2., serial=HEAD, connected=0, valid=0, result=1, origin=(0., 0., 0.))
    log = read(tmp_path, rows)
    assert log.devices[HEAD].seconds['off'] == pytest.approx(1.99) and log.devices[HEAD].rows == 200
    assert list(ds.summarize(log, START)['devices']) == [FOOT]
    only = read(tmp_path, moving(2., serial=HEAD, connected=0, valid=0, result=1))
    assert only.pose_rows == 200 and ds.summarize(only, START) is None


def times(row):
    """Every second of the session, by what the device did."""
    return [row[f'{key}_s'] for key in ('tracking', 'coasting', 'lost', 'starting', 'off', 'unknown')]


def test_the_times_of_a_device_add_up_to_the_session(tmp_path):
    # The headset is on all the time. The foot is switched on after 5 s, searches for 3 s, coasts for 1 s, has no
    # radio data for 20 s and is lost for 1 s.
    rows = (moving(40., serial=HEAD) + moving(3., start=START + 5, valid=0, result=1) + moving(5., start=START + 8)
            + moving(1., start=START + 13, result=201) + [pose(START + 14, valid=0, connected=0, result=1)]
            + moving(1., start=START + 34, held=1, result=201) + moving(5., start=START + 35))
    summary = ds.summarize(read(tmp_path, rows), START)
    assert times(summary['devices'][FOOT]) == [9.99, 1., 1., 3., 25., 0.]
    assert times(summary['devices'][HEAD]) == [39.99, 0., 0., 0., 0., 0.] and summary['span_s'] == 39.99


def test_a_device_that_was_on_but_never_found_stays_in_the_report(tmp_path):
    rows = moving(30., serial=HEAD) + moving(30., valid=0, result=1)
    row = ds.summarize(read(tmp_path, rows), START)['devices'][FOOT]
    assert times(row) == [0., 0., 0., 29.99, 0., 0.] and row['jumps'] == 0
    # The second tracker of a pair can search for a moment before the driver switches it off.
    rows = moving(30., serial=HEAD) + moving(.5, valid=0, result=1) + [pose(START + .5, valid=0, connected=0, result=1)]
    assert list(ds.summarize(read(tmp_path, rows), START)['devices']) == [HEAD]


def test_a_silence_in_the_log_is_unknown_time(tmp_path):
    # Coasting, then no row for a thousand seconds: the log does not say what the tracker did.
    rows = moving(3., result=201) + moving(3., start=START + 1000, origin=(1., 1., 0.))
    foot = read(tmp_path, rows).devices[FOOT]
    assert [(round(t - START, 2), round(length, 2)) for t, length in foot.coasting] == [(0., 4.99)]
    assert foot.jumps == []
    row = ds.summarize(read(tmp_path, rows), START)['devices'][FOOT]
    assert times(row) == [2.99, 4.99, 0., 0., 0., 995.01]
    # A second without a row is normal. The same at the end, when the other devices go on.
    rows = moving(1.) + moving(1., start=START + 2.5) + moving(10., serial=HEAD)
    row = ds.summarize(read(tmp_path, rows), START)['devices'][FOOT]
    assert times(row) == [pytest.approx(5.49), 0., 0., 0., 0., pytest.approx(4.5)]
    # After that silence the device counts as found again: its first second is no jump.
    rows = moving(3.) + [pose(START + 6 + i * .01, p=(.3 * (i >= 50), 1, 0)) for i in range(200)]
    assert read(tmp_path, rows).devices[FOOT].jumps == []
    # Lost stays lost, in one piece, until a row says otherwise.
    rows = moving(3.)
    for at in (3, 8):
        rows += moving(1., start=START + at, held=1, result=201)
    (_, length), = read(tmp_path, rows).devices[FOOT].lost
    assert length == pytest.approx(5.99)
    # A device that was switched off, or found nothing yet, is only logged when that changes.
    rows = moving(1.) + [pose(START + 1, valid=0, connected=0, result=1)] + moving(10., serial=HEAD)
    assert times(ds.summarize(read(tmp_path, rows), START)['devices'][FOOT]) == [1., 0., 0., 0., 8.99, 0.]


def test_a_clock_step_in_the_log_makes_no_time_up(tmp_path):
    # The clock goes back and stays there, as when two logs were joined.
    rows = moving(3., result=201) + moving(3., start=START - 1000, result=201, origin=(1., 1., 0.))
    summary = ds.summarize(read(tmp_path, rows), START)
    row = summary['devices'][FOOT]
    assert summary['span_s'] == 1002.99 and sum(times(row)) == pytest.approx(1002.99, abs=.01)
    assert row['coasting_s'] == pytest.approx(7.98) and row['coasting_episodes'] == 2 and row['jumps'] == 0
    # Two rows that change places are no step.
    rows = moving(3., result=201)
    rows[100], rows[101] = rows[101], rows[100]
    row = ds.summarize(read(tmp_path, rows), START)['devices'][FOOT]
    assert row['coasting_s'] == 2.99 and row['coasting_episodes'] == 1


@pytest.mark.parametrize('at', [0, 150, 300], ids=['first', 'middle', 'last'])
@pytest.mark.parametrize('t', [1e9, START + 5000, 0., START - 3000])
def test_one_wrong_time_does_not_stretch_the_session(tmp_path, t, at):
    rows = moving(3.)
    log = read(tmp_path, rows[:at] + [pose(t)] + rows[at:])
    assert log.skipped == 1 and ds.summarize(log, START) == ds.summarize(read(tmp_path, rows), START)


def test_rows_far_apart_can_still_be_right(tmp_path):
    # Everything was switched off for ten minutes, and the log had nothing to write.
    rows = moving(2.) + [pose(START + 2, valid=0, connected=0, result=1)] + moving(3., start=START + 600)
    log = read(tmp_path, rows)
    assert log.skipped == 0 and times(ds.summarize(log, START)['devices'][FOOT]) == [4.99, 0., 0., 0., 598., 0.]
    # Lone rows, a few minutes apart, in a log without poses.
    rows = [event(START, f'{FOOT}: uninitialized -> tracking'), event(START + 1, 'room solve: moved 1.0 mm 0.1 deg'),
            event(START + 300, f'{FOOT}: tracking -> lost'), event(START + 700, f'{FOOT}: lost -> tracking'),
            event(START + 1000, 'room solve: moved 1.0 mm 0.1 deg')]
    log = read(tmp_path, rows)
    assert log.skipped == 0 and times(ds.summarize(log, START)['devices'][FOOT]) == [600., 0., 400., 0., 0., 0.]
    # One row is a log too.
    assert read(tmp_path, [pose(START)]).pose_rows == 1


def test_only_parsed_numbers_reach_the_report(tmp_path):
    rows = moving(1.) + [
        event(START + .1, 'read stamp trace to ' + '\\'.join(('C:', 'Users', 'someone', 'x.stamps.gz')), 'INFO'),
        event(START + .2, 'room solve: 20 keyframes (0 rejected), 900 samples, rms 210 urad, 5 iterations, 40 ms'),
        event(START + .2, 'room solve: moved 12.5 mm 0.30 deg since last; next in 1.0 s'),
        event(START + .3, 'room solve: 21 keyframes (0 rejected), 950 samples, rms 190 urad, 5 iterations, 41 ms'),
        event(START + .3, 'room solve: moved 0.5 mm 0.01 deg since last; next in 1.0 s'),
        event(START + .4, 'Using room someone-private-name (base 12345678)', 'INFO'),
    ]
    summary = ds.summarize(read(tmp_path, rows), START)
    assert summary['room'] == dict(solves=2, largest_move_mm=12.5, largest_turn_deg=.3, largest_rms_urad=210.,
                                   frame_changes=0)
    text = json.dumps(summary)
    assert 'someone' not in text and 'Users' not in text and 'room solve' not in text
    json.dumps(summary, allow_nan=False)


def test_a_cut_off_file_is_read_up_to_the_cut(tmp_path):
    rows = moving(4., result=201)
    whole = read(tmp_path, rows)
    assert whole.complete and whole.pose_rows == 400
    cut = read(tmp_path, rows, cut=40)  # SteamVR closed first: no end marker, and the last line stops midway
    assert not cut.complete and 0 < cut.pose_rows < 400 and cut.skipped == 0
    assert cut.devices[FOOT].seconds['coasting'] == pytest.approx((cut.pose_rows - 1) / 100)
    assert ds.summarize(cut, START)['complete'] is False


@pytest.mark.parametrize('content,damaged', [
    (b'', False), (b'not a gzip file at all', True), (gzip.compress(b''), False), (gzip.compress(b'\n\n'), False),
    (gzip.compress(b'{"poll":true,"revision":0,"t":1.5}\n'), False),
    (gzip.compress(b'\x00\xff binary \x00\n{"pose": 3}\n[1, 2]\n"pose"\n'), True)])
def test_files_without_usable_rows_give_nothing(tmp_path, content, damaged):
    path = tmp_path / 'recording.driver.jsonl.gz'
    path.write_bytes(content)
    assert ds.read(path) is None
    assert ds.read(tmp_path / 'missing.driver.jsonl.gz') is None
    # A log with nothing to show is no news. One that cannot be read is said to be there.
    assert ds.report(path, START) == (dict(failed=True) if damaged else None)


def test_damage_in_the_middle_keeps_the_rows_before_it(tmp_path):
    # Long enough for several megabytes of text: the last one before the damage can be lost.
    rows = [pose(START + i * .01, p=(i * .003, 1, i % 97 * .01)) for i in range(20000)]
    path = write(tmp_path / 'recording.driver.jsonl.gz', rows)
    data = bytearray(path.read_bytes())
    middle = len(data) // 2
    data[middle:middle + 64] = bytes(64)
    path.write_bytes(bytes(data))
    log = ds.read(path)
    assert not log.complete and 4000 < log.pose_rows <= 10500
    assert ds.summarize(log, START)['complete'] is False


def test_the_last_line_may_lack_its_line_end(tmp_path):
    path = tmp_path / 'recording.driver.jsonl.gz'
    path.write_bytes(gzip.compress('\n'.join(moving(1.)).encode()))
    log = ds.read(path)
    assert log.pose_rows == 100 and log.complete


def test_an_event_can_be_written_after_a_later_pose(tmp_path):
    log = read(tmp_path, moving(3.)[:200] + [event(START - .5, 'room solve: moved 1.0 mm 0.10 deg')])
    assert log.first_t == START - .5 and log.span_s == pytest.approx(2.49)
    row = ds.summarize(log, START)['devices'][FOOT]
    assert times(row) == [1.99, 0., 0., 0., .5, 0.]


def test_a_move_belongs_to_the_solve_just_before_it(tmp_path):
    solve = 'room solve: 20 keyframes (0 rejected), 900 samples, rms 210 urad, 5 iterations, 40 ms'
    moved = 'room solve: moved 3.0 mm 0.10 deg since last; next in 1.0 s'
    log = read(tmp_path, moving(6.) + [event(START + 1, solve), event(START + 1.2, moved),
                                       event(START + 2, solve), event(START + 4, moved)])
    assert [(row['keyframes'], row['moved_mm']) for row in log.solves] == [(20, 3.), (20, None), (None, 3.)]


def test_odd_rows_are_skipped_and_counted(tmp_path):
    rows = moving(1.)
    rows[10:10] = ['{"t":5000.1,"pose":"LHR-11223344","valid":1,"held":0', '{"t":"soon","pose":"LHR-11223344"}',
                   pose(START + .1, p=(float('inf'), 1, 0)).replace('inf', 'Infinity'),
                   '{"t":5000.1,"pose":["LHR-11223344"],"valid":1,"held":0,"connected":1,"result":200,'
                   '"p":[0,1,0],"v":[0,0,0],"offset":0,"world":[0,0,0,1,0,0,0]}',
                   '{"t":5000.1,"pose":"LHR-11223344","valid":1,"held":0,"connected":1,"result":200,'
                   '"p":[0,1],"v":[0,0,0],"offset":0,"world":[0,0,0,1,0,0,0]}',
                   '{"event":17,"t":5000.1}', '{"event":"room solve: moved x mm","t":null}']
    log = read(tmp_path, rows)
    assert log.pose_rows == 100 and log.skipped == 7
    assert log.devices[FOOT].jumps == [] and log.devices[FOOT].seconds['tracking'] == pytest.approx(.99)


HUGE = 10 ** 400  # JSON allows an integer that no float can hold


def odd(**fields):
    """A pose row, half a second into the log, with something in it that no driver writes."""
    row = json.loads(pose(START + .505))
    row.update(fields)
    return json.dumps(row)


ODD_ROWS = {
    'a place beyond every room': odd(p=[1e200, 1, 0]), 'its square is not finite': odd(p=[1e160, 1, 0]),
    'just too far': odd(p=[0, -2e4, 0]), 'an impossible speed': odd(v=[0, 1e9, 0]),
    'a frame far away': odd(world=[1e200, 0, 0, 1, 0, 0, 0]), 'a huge position': odd(p=[HUGE, 1, 0]),
    'a huge time': odd(t=HUGE), 'a time in the far future': odd(t=1e300), 'a huge offset': odd(offset=HUGE),
    'an offset of days': odd(offset=1e6), 'a huge result': odd(result=HUGE), 'no result': odd(result='lost'),
    'a name that cannot be written': odd(pose='LHR-\ud800'), 'a name with a line end': odd(pose='LHR-1\n2'),
    'an endless name': odd(pose='L' * 5000), 'no name': odd(pose=''),
    'nested too deep': '{"pose":' + '[' * 100000 + '}',
    'an event at a huge time': event(HUGE, 'room'), 'an event in the far future': event(1e300, 'room'),
}


@pytest.mark.parametrize('line', ODD_ROWS.values(), ids=ODD_ROWS)
def test_a_row_no_driver_writes_is_dropped_and_the_rest_counts(tmp_path, line):
    rows = moving(1.)
    log = read(tmp_path, rows[:51] + [line] + rows[51:])
    assert log.skipped == 1 and log.pose_rows == 100 and list(log.devices) == [FOOT]
    assert log.span_s == pytest.approx(.99) and log.devices[FOOT].jumps == []
    assert ds.summarize(log, START) == ds.summarize(read(tmp_path, rows), START)


def test_a_whole_run_of_impossible_times_is_dropped(tmp_path):
    log = read(tmp_path, moving(1.) + [event(1e300 + i, 'room') for i in range(5)])
    assert log.skipped == 5 and log.span_s == pytest.approx(.99)


@pytest.mark.parametrize('text', [f'room solve: moved {"9" * 400} mm 0.10 deg since last; next in 1.0 s',
                                  f'room solve: moved 1.0 mm {"9" * 400} deg since last; next in 1.0 s',
                                  f'room solve: {"9" * 5000} keyframes (0 rejected), 900 samples, rms 210 urad',
                                  f'room solve: 20 keyframes (0 rejected), 900 samples, rms {"9" * 400} urad'])
def test_a_room_number_nothing_can_hold_is_no_room_solve(tmp_path, text):
    log = read(tmp_path, moving(1.) + [event(START + .5, text)])
    assert log.solves == [] and log.room[0][2] == text
    room = ds.summarize(log, START)['room']
    assert room['solves'] == 0 and room['largest_move_mm'] is None and room['largest_rms_urad'] is None


def test_a_line_without_an_end_is_dropped_and_not_collected(tmp_path):
    # Joined again for every megabyte, such a line would take memory and time out of all proportion.
    path = write(tmp_path / 'recording.driver.jsonl.gz',
                 moving(1.) + ['x' * (40 << 20) + pose(START + .5)] + moving(1., start=START + 1))
    tracemalloc.start()
    try:
        log = ds.read(path)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert log.pose_rows == 200 and log.devices[FOOT].seconds['tracking'] == pytest.approx(1.99)
    assert not log.complete and log.skipped == 0 and peak < 12 << 20
    # The same at the end of the file, where the line never ends.
    path.write_bytes(gzip.compress(('\n'.join(moving(1.)) + '\n').encode() + b'{"pose":' * (1 << 20)))
    log = ds.read(path)
    assert log.pose_rows == 100 and not log.complete and log.skipped == 0


def test_more_devices_than_steamvr_has_are_damage(tmp_path):
    names = [f'LHR-ABCDEF{i:02X}' for i in range(70)]
    log = read(tmp_path, [pose(START + i * .001, name) for i, name in enumerate(names)] + [pose(START + 1, names[0])])
    assert list(log.devices) == names[:64] and log.skipped == 6
    log = read(tmp_path, [event(START + i * .001, f'{name}: tracking -> lost') for i, name in enumerate(names)])
    assert list(log.devices) == names[:64]


def test_events_alone_give_coasting_but_no_jump_count(tmp_path):
    # One driver build wrote its events but no poses. Jumps are then unknown, not zero.
    rows = [event(START, f'{FOOT}: uninitialized -> tracking', 'INFO'),
            event(START + 2, f'{FOOT}: tracking -> coasting'), event(START + 2.5, f'{FOOT}: coasting -> tracking'),
            event(START + 4, f'{FOOT}: tracking -> coasting'), event(START + 5, f'{FOOT}: coasting -> lost', 'WARN'),
            event(START + 7, f'{FOOT}: lost -> tracking', 'INFO'), event(START + 9, f'{HEAD}: light mode LH2')]
    log = read(tmp_path, rows)
    assert log.pose_rows == 0 and log.from_events
    foot = log.devices[FOOT]
    assert [(round(a - START, 2), round(b, 2)) for a, b in foot.coasting] == [(2., .5), (4., 1.)]
    assert [(round(a - START, 2), round(b, 2)) for a, b in foot.lost] == [(5., 2.)]
    row = ds.summarize(log, START)['devices'][FOOT]
    assert row['coasting_s'] == 1.5 and row['lost_s'] == 2. and row['jumps'] is None and row['largest_jump_m'] is None
    assert HEAD not in log.devices
    assert times(row) == [5.5, 1.5, 2., 0., 0., 0.]
    # Switched off while lost: the lost time ends there, it does not run to the end of the log.
    off = [event(START, f'{FOOT}: tracking -> lost', 'WARN'), event(START + 3, f'{FOOT} disconnected', 'INFO'),
           event(START + 4, f'{HEAD}: tracking -> lost', 'WARN'), event(START + 6, f'{HEAD}: disconnected', 'INFO'),
           event(START + 7, f'{HEAD} disconnected from Doorman Dongle OHDG-DEADBEEF slot 3', 'INFO'),
           event(START + 100, 'room solve: moved 0.1 mm 0.00 deg since last; next in 1.0 s')]
    log = read(tmp_path, off)
    assert [round(length, 2) for _, length in log.devices[FOOT].lost] == [3.]
    assert [round(length, 2) for _, length in log.devices[HEAD].lost] == [2.]
    assert log.devices[FOOT].seconds['off'] == pytest.approx(97.)
    # Without poses, nothing is known of a device before its first change of state.
    assert times(ds.summarize(log, START)['devices'][HEAD]) == [0., 0., 2., 0., 94., 4.]
    # With poses in the file, the poses decide and the events are only log lines.
    log = read(tmp_path, rows + moving(9.))
    assert not log.from_events and log.devices[FOOT].coasting == []


def test_the_report_lists_the_longest_and_caps_the_list(tmp_path):
    rows = []
    for i in range(80):  # 80 coasting episodes, each a little longer than the one before
        begin = START + i * 2
        rows += moving(1., start=begin) + moving(.1 + i * .01, start=begin + 1, result=201)
        rows.append(pose(begin + 1.1 + i * .01))  # a state lasts until the next pose says otherwise
    log = read(tmp_path, rows + moving(1., start=START + 160))
    row = ds.summarize(log, START - 10.)['devices'][FOOT]
    listed = row['longest_coasting']
    assert row['coasting_episodes'] == 80 and len(listed) == ds.LISTED
    assert listed[0] == dict(t=159., duration_s=.89) and row['longest_coasting_s'] == .89
    assert all(a['duration_s'] >= b['duration_s'] for a, b in zip(listed, listed[1:]))
    # And the largest jumps: 30 of them, each a centimetre larger than the one before.
    rows, x = moving(2.), 0.
    for i in range(30):
        x += .06 + i * .01
        rows += moving(.5, start=START + 2 + i * .5, origin=(x, 1., 0.))
    row = ds.summarize(read(tmp_path, rows), START)['devices'][FOOT]
    assert row['jumps'] == 30 and [jump['distance_m'] for jump in row['largest_jumps']] == [
        pytest.approx(.35 - i * .01) for i in range(ds.LISTED)]


def test_recording_clock(tmp_path):
    log = read(tmp_path, moving(1.))
    assert ds.summarize(log, START - 2.5)['recording_offset_s'] == 2.5
    # A recording start on another clock cannot place the log. Times then count from the start of the log.
    for start in (None, 0., float('nan'), START + 1e6, 'soon'):
        summary = ds.summarize(log, start)
        assert summary['recording_offset_s'] is None
    assert ds.report(log.path, START - 2.5)['recording_offset_s'] == 2.5
    # The log opens with the recording, but the first report can come much later: the trackers were still off.
    assert ds.summarize(log, START + 95.)['recording_offset_s'] is None  # by then this one-second log is over
    long = read(tmp_path, moving(100.))
    assert ds.summarize(long, START + 95.)['recording_offset_s'] == -95.
    assert ds.summarize(long, START - 200., 150.)['recording_offset_s'] == 200.
    assert ds.summarize(long, START - 200., 100.)['recording_offset_s'] is None  # the recording ended long before


def test_cancel_stops_the_read(tmp_path):
    path = write(tmp_path / 'recording.driver.jsonl.gz', moving(100.))
    calls = []

    def cancel():
        calls.append(1)
        return len(calls) > 1

    from walkthrough import replay

    with pytest.raises(replay.RunCancelled):
        ds.read(path, cancel=cancel)
