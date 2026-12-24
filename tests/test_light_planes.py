"""The laser-plane check on synthetic light: invented stations, devices and numbers only."""
import json
import math
import struct
from array import array

import numpy as np
import pytest

from walkthrough import extract, findings, light_planes, recording, saved
from walkthrough.replay import ReplayResult

DEVICE, STATION = 'LHR-ABCDEF01', 'LHB-ABCDEF02'


class FlatPhases:
    """The bookkeeping before the per-half-turn tables: one table keyed by (revolution, half, sensor)."""

    def __init__(self, limit):
        self.all_hits = [0] * light_planes.BINS
        self.first_hits = [0] * light_planes.BINS
        self.second_hits = [0] * light_planes.BINS
        self.gaps = array('d')
        self.first = {}
        self.limit = limit

    def hit(self, key, sensor, t, fraction, rev):
        i = min(int(fraction * light_planes.BINS), light_planes.BINS - 1)
        self.all_hits[i] += 1
        k = (*key, sensor)
        if k in self.first:
            start, j = self.first[k]
            self.first_hits[j] += 1
            self.second_hits[i] += 1
            self.gaps.append(abs(t - start) * 1000.)
        else:
            self.first[k] = t, i
            if len(self.first) > self.limit:
                self.first = {k: v for k, v in self.first.items() if k[0] >= rev - 4}


def feed(events, phases, channel=0):
    """events: (turn as a float, sensor) in arrival order; sensor -1 is a beam word."""
    light = extract.ChannelLight(channel, phases)
    for turn, sensor in events:
        t = turn * light.nominal
        if sensor < 0:
            light.beam(t, int(t))
        else:
            phases.now = int(t / extract.BIN)  # as the recording reader does
            light.hit(t, sensor, int(t))
    return light


def row_of(light, channel=0):
    row, = light_planes.summarize({(DEVICE, channel): light}, {channel + 1: STATION})
    return row


def busy_light(turns, late=False):
    """Twelve sensors, both planes, a doubled sensor on some turns, an echo, missing beam words and, with
    late, reports that arrive up to nine turns after their light."""
    events = []
    for turn in range(turns):
        if turn % 7:
            events.append((turn, turn, -1))
        for sensor in range(12):
            a = .31 + .004 * sensor + .0003 * (turn % 11)
            order = turn + a
            if late and (turn + sensor) % 97 == 0:
                order += 9  # written after nine more turns of light
            events.append((order, turn + a, sensor))
            if (turn + sensor) % 3:
                events.append((order + .33, turn + a + .33, sensor))
            if (turn * 5 + sensor) % 17 == 0:
                events.append((order + .1, turn + a + .1, sensor))  # same half as the first hit
            if turn % 50 == 0 and sensor == 3:
                events.append((order + .0004, turn + a + .0004, sensor))
    return [(when, sensor) for _, when, sensor in sorted(events)]


@pytest.mark.parametrize('late', [False, True])
def test_half_turn_tables_give_the_same_row_as_the_flat_table(late):
    events = busy_light(900, late)
    new = row_of(feed(events, light_planes.Phases()))
    assert new['pairs'] > 600 and new['sweeps'] > 1500
    same_limit = row_of(feed(events, FlatPhases(light_planes.FIRST_LIMIT)))
    assert json.dumps(new, sort_keys=True) == json.dumps(same_limit, sort_keys=True)
    if not late:
        # In-order light never needs more than the last few turns, so the old limit of 100000 agrees too.
        assert json.dumps(new, sort_keys=True) == json.dumps(row_of(feed(events, FlatPhases(100000))), sort_keys=True)


def test_first_hits_held_stay_bounded():
    phases = light_planes.Phases()
    feed(busy_light(900), phases)
    assert light_planes.FIRST_LIMIT == 4096
    assert phases.held == sum(map(len, phases.open.values())) <= light_planes.FIRST_LIMIT


@pytest.mark.parametrize('held, pairs', [(4000, 1), (5000, 0)])
def test_late_repeat_pairs_while_its_first_hit_is_held(held, pairs):
    # One hit in turn 0, then other light, then a repeat of that sensor reported for turn 0.
    # Up to 4096 first hits are held, so the first case still pairs. 1024 would lose it.
    events = [(0, -1), (.2, 0)]
    for turn in range(1, held // 20 + 1):  # twenty first hits a turn; a hit over ten seconds late is not placed
        events.append((turn, -1))
        events += [(turn + half + .2 + .01 * sensor, sensor) for half in (0, .5) for sensor in range(1, 11)]
    light = feed(events, light_planes.Phases())
    light.hit(.3 * light.nominal, 0, 0)
    assert len(light.phases.gaps) == pairs
    reference = feed(events, FlatPhases(light_planes.FIRST_LIMIT))
    reference.hit(.3 * reference.nominal, 0, 0)
    assert len(reference.phases.gaps) == pairs


# ---------------------------------------------------------------- the check against the predicted planes
# One invented room: a level station at the origin that looks along -z, and one device two metres away.

def spot(az, el, dist=2.):
    """A point az degrees to the side of the station's axis and el degrees above its level."""
    r = dist * math.cos(math.radians(el))
    return np.array([r * math.sin(math.radians(az)), dist * math.sin(math.radians(el)), -r * math.cos(math.radians(az))])


def planes_at(az, el, tilt=(0., 0.)):
    """Where both planes of a 2.0 station (hardware 14/15: the +30 degree plane first) cross that point,
    from the short form of the driver's model without its small curve terms."""
    b, t = math.radians(90 - az), math.tan(math.radians(el))
    first = b - math.asin(math.tan(math.pi / 6 + tilt[0]) * t) + math.pi / 6
    second = b - math.asin(math.tan(-math.pi / 6 + tilt[1]) * t) + 5 * math.pi / 6
    return first / (2 * math.pi), second / (2 * math.pi)


def turned(axis, degrees):
    c, s = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    return dict(yaw=np.array([[c, 0, s], [0, 1, 0], [-s, 0, c]]), pitch=np.array([[1, 0, 0], [0, c, -s], [0, s, c]]),
                roll=np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]]))[axis]


def scene(tmp_path, per_turn, where, turns=1500, hardware=15, tilt=(0., 0.), map_turn=np.eye(3), poses=True,
          in_room=True, pose_late=0):
    """per_turn(turn) -> [(sensor, phase)]; where(bin) -> the device in the room. Returns the row."""
    events = sorted([(turn, -1) for turn in range(turns)]
                    + [(turn + phase, sensor) for turn in range(turns) for sensor, phase in per_turn(turn)])
    light = feed(events, light_planes.Phases())
    bins = int(turns * light.nominal / extract.BIN) + 2
    calibration = [0.] * 14
    calibration[0], calibration[7] = tilt
    room = tmp_path / 'roommap.json'
    room.write_text(json.dumps(dict(baseStations=[dict(serial=STATION if in_room else 'LHB-ABCDEF03',
                                                       calibration=calibration, hardwareVersion=hardware)])))
    pos = np.array([[where(max(0, b - pose_late))] for b in range(bins)], np.float32)
    quat = np.zeros((bins, 1, 4), np.float32)
    quat[..., 0] = 1
    geometry = light_planes.Geometry(room, [dict(name=STATION, pos=np.zeros(3), R=map_turn)], [1], [DEVICE],
                                     [np.zeros((1, 3))], [[0]], pos, quat, np.full((bins, 1), int(poses), np.uint8))
    row, = light_planes.summarize({(DEVICE, 0): light}, {1: STATION}, geometry)
    without, = light_planes.summarize({(DEVICE, 0): light}, {1: STATION})
    return row, without


def split_light(az, el, share=5, tilt=(0., 0.)):
    """Plane 0 on every turn and plane 1 on 2 turns in `share`."""
    first, second = planes_at(az, el, tilt)
    return lambda turn: [(0, first)] + ([(0, second)] if turn % share < 2 else [])


def test_plane_model_uses_every_calibration_number():
    # Expected values from a separate port of the driver's Lh2Angle and BaseAngle. Leaving out any number moves one of
    # them by 0.00002 or more. The second number, plane 0's phase, is not in the driver's model.
    cal = [-.045, .03, .012, 1.1, .009, .7, .35, .038, -.021, -.015, 2.3, .011, -1.4, .28]
    places = [spot(-38, -44), spot(25, 18)]
    assert light_planes.plane_phases(5, cal, places) == pytest.approx(
        np.array([[.522245, .689016], [.238533, .627213]]), abs=2e-6)
    assert light_planes.plane_phases(3, cal, places) == pytest.approx(
        np.array([[.521631, .688399], [.238125, .626808]]), abs=2e-6)


def test_plane_model_matches_the_short_form_and_the_driver_comment():
    cal = [0.] * 14
    # disambiguator_sob.cpp: straight ahead the planes pass at 120 and 240 degrees.
    assert light_planes.plane_phases(5, cal, [spot(0, 0)])[0] == pytest.approx([1 / 3, 2 / 3], abs=.0005)
    for az, el, expected in [(-38, -44, (.5330, .6781)), (-55, -12, (.5057, .7999)), (64, -12, (.1751, .4693)),
                             (-12, 20, (.3330, .7337)), (-10, -55, (.5154, .5402))]:
        assert planes_at(az, el) == pytest.approx(expected, abs=.0001)
        assert light_planes.plane_phases(5, cal, [spot(az, el)])[0] == pytest.approx(expected, abs=.002)
    cal[0], cal[7] = -.04, .04
    assert light_planes.plane_phases(5, cal, [spot(-38, -44)])[0] == pytest.approx([.5235, .6876], abs=.002)
    # Model type 2 has the planes the other way round: the gap grows below the station instead of shrinking.
    below = light_planes.plane_phases(2, [0.] * 14, [spot(0, -44)])[0]
    assert below[1] - below[0] > .5 > .15 > .5725 - .4275
    # Below about 60 degrees the model has no solution. That must be NaN, not an error.
    assert np.isnan(light_planes.plane_phases(5, [0.] * 14, [spot(0, -75)])).all()
    assert light_planes.MODEL_FOR_HARDWARE.get(9) is None  # a 1.0 station has no planes to predict


@pytest.mark.parametrize('az, el, tilt', [(-38, -44, (0., 0.)), (-38, -44, (-.04, .04)), (-30, -50, (-.05, .045))])
def test_steep_split_is_confirmed_from_the_replayed_position(tmp_path, az, el, tilt):
    row, without = scene(tmp_path, split_light(az, el, tilt=tilt), lambda b: spot(az, el), tilt=tilt)
    assert without['verdict'] == 'spread_doubles' and without['predicted'] is None
    assert row['verdict'] == 'plane_split' and row['pair_verdict'] == 'predicted_pairs'
    seen = row['predicted']
    assert seen['planes_pct'] == 100 and seen['judged'] == seen['posed'] == row['pairs'] == 600
    assert seen['elevation_deg'] == pytest.approx(el, abs=.5) and seen['azimuth_deg'] == pytest.approx(az, abs=.5)
    assert seen['station_tilt_deg'] == 0 and seen['station_upright'] is True
    json.dumps(row, allow_nan=False)


def test_the_station_calibration_is_needed_at_steep_angles(tmp_path):
    # Light from planes that the calibration tilts by 2.9 and 2.6 degrees, predicted without those numbers:
    # the planes then seem too close together to tell them from an echo.
    light = split_light(-30, -50, tilt=(-.05, .045))
    row, _ = scene(tmp_path, light, lambda b: spot(-30, -50))
    assert row['verdict'] == 'spread_doubles' and row['predicted']['reason'] == 'too_steep'


def test_split_on_the_half_turn_line_is_confirmed(tmp_path):
    # Plane 0 sits on the half-turn line and jitters across it, so the peak of all hits centres below 0.5.
    first, second = planes_at(-52.6, -12)
    assert first == pytest.approx(.499, abs=.0005)

    def light(turn):
        return [(0, first + .008 * math.sin(turn)), (0, second)]
    row, without = scene(tmp_path, light, lambda b: spot(-52.6, -12))
    assert without['verdict'] == 'spread_doubles' and without['pair_verdict'] == 'tight_pairs'
    assert row['verdict'] == 'plane_split' and row['pair_verdict'] == 'predicted_pairs'


def test_split_found_by_timing_is_kept_whatever_the_room_map_says(tmp_path):
    for turn in (np.eye(3), turned('yaw', 40), turned('pitch', 25)):
        row, without = scene(tmp_path, split_light(64, -12, share=2), lambda b: spot(64, -12), map_turn=turn)
        assert without['verdict'] == row['verdict'] == 'plane_split' and row['pair_verdict'] == 'tight_pairs'
    assert row['predicted']['planes_pct'] == 0 and row['predicted']['result'] is None


def echo_light(az, el, delay=.06):
    """Both planes on every turn, and a second flash `delay` after plane 1 on four turns in five."""
    first, second = planes_at(az, el)
    return lambda turn: [(0, first), (0, second)] + ([(0, second + delay)] if turn % 5 else [])


def test_repeat_that_is_not_the_other_plane(tmp_path):
    row, without = scene(tmp_path, echo_light(-12, 20), lambda b: spot(-12, 20))
    assert without['verdict'] == 'spread_doubles'
    assert row['verdict'] == row['pair_verdict'] == 'not_other_plane'
    seen = row['predicted']
    assert seen['other_pct'] == 100 and seen['planes_pct'] == 0 and seen['map_check'] == 'fits'
    assert seen['predicted_gap_turns'] == pytest.approx(.4007, abs=.002)


def test_repeat_a_little_off_the_other_plane_is_not_called_a_reflection(tmp_path):
    # The first reading is on its plane and the repeat 0.06 turn short of the other one: too far to be that plane,
    # too close to rule it out.
    first, second = planes_at(49, 0)
    row, _ = scene(tmp_path, lambda turn: [(0, first), (0, second)] + ([(0, second - .06)] if turn % 5 else []),
                   lambda b: spot(49, 0))
    seen = row['predicted']
    assert seen['judged'] == 1200 and seen['map_check'] == 'fits' and seen['planes_pct'] == seen['other_pct'] == 0
    assert row['verdict'] == 'spread_doubles' and seen['reason'] == 'mixed'
    assert 'the repeats neither clearly fit the two laser planes nor clearly miss them' in finding(row).observation


def test_without_a_fresh_pose_the_timing_rule_stands(tmp_path):
    for light, at in ((echo_light(-12, 20), spot(-12, 20)), (split_light(-38, -44), spot(-38, -44))):
        for kind in (0, 2):  # none, or one filled in between two tracked moments
            row, without = scene(tmp_path, light, lambda b: at, poses=kind)
            assert row['verdict'] == without['verdict'] == 'spread_doubles'
            assert row['predicted']['reason'] == 'no_pose' and row['predicted']['posed'] == 0
    # A split the timing rule finds needs no pose.
    row, _ = scene(tmp_path, split_light(64, -12, share=2), lambda b: spot(64, -12), poses=False)
    assert row['verdict'] == 'plane_split'


@pytest.mark.parametrize('change', [dict(in_room=False), dict(hardware=9), dict(hardware=0)])
def test_station_outside_the_room_or_of_another_kind_is_not_predicted(tmp_path, change):
    row, _ = scene(tmp_path, split_light(-38, -44), lambda b: spot(-38, -44), **change)
    assert row['verdict'] == 'spread_doubles' and row['predicted']['reason'] == 'no_station'


def test_wrong_station_model_does_not_confirm(tmp_path):
    # The same light predicted with the planes the other way round (hardware 8 in the room map).
    row, _ = scene(tmp_path, split_light(-50, -30), lambda b: spot(-50, -30), hardware=8)
    assert row['verdict'] == 'spread_doubles'
    assert row['predicted']['planes_pct'] == row['predicted']['other_pct'] == 0
    assert scene(tmp_path, split_light(-50, -30), lambda b: spot(-50, -30))[0]['verdict'] == 'plane_split'


@pytest.mark.parametrize('axis, degrees, split', [('yaw', 9, True), ('yaw', -9, True), ('pitch', 3, True),
                                                  ('pitch', 9, False), ('pitch', -9, False), ('yaw', 25, False)])
def test_room_map_a_few_degrees_off_still_confirms_and_a_wrong_one_does_not(tmp_path, axis, degrees, split):
    row, _ = scene(tmp_path, split_light(-38, -44), lambda b: spot(-38, -44), map_turn=turned(axis, degrees))
    assert row['verdict'] == ('plane_split' if split else 'spread_doubles')


@pytest.mark.parametrize('pitch', [-25, -20, -15, -9, 9, 15, 20, 25])
@pytest.mark.parametrize('yaw', [-20, 0, 20])
@pytest.mark.parametrize('share', [2, 5])
def test_true_split_with_a_wrong_room_map_is_never_called_another_repeat(tmp_path, pitch, yaw, share):
    # share 2: lit only inside the split. share 5: healthy turns are missing too, as on a sensor that only
    # sees the station there. Either way a turned map must not send the user looking for a reflection.
    turn = turned('yaw', yaw) @ turned('pitch', pitch)
    row, _ = scene(tmp_path, split_light(-38, -44, share), lambda b: spot(-38, -44), map_turn=turn)
    assert row['verdict'] in ('spread_doubles', 'plane_split')
    assert row['predicted']['result'] != 'not_other_plane'


def test_split_seen_in_part_of_the_light_with_a_wrong_room_map(tmp_path):
    # The device swings in and out of the split, so healthy turns exist and show that the map is off.
    def where(b):
        return spot(-38 + 30 * (b % 20 >= 10), -44)

    def light(turn):
        first, second = planes_at(-38 + 30 * (int(turn * .01998 / .1) % 20 >= 10), -44)
        return [(0, first), (0, second)]
    good, _ = scene(tmp_path, light, where)
    assert good['verdict'] == 'plane_split' and good['predicted']['map_check'] == 'fits'
    for pitch in (-25, -15, -9):  # the map puts the device less steeply below the station than it is
        for yaw in (-20, 0, 20):
            row, _ = scene(tmp_path, light, where, map_turn=turned('yaw', yaw) @ turned('pitch', pitch))
            assert row['verdict'] == 'spread_doubles' and row['predicted']['map_check'] == 'does not fit'
            assert row['predicted']['reason'] == 'map_misfit'
    for pitch in (9, 25):  # or so steeply that nothing is judged
        row, _ = scene(tmp_path, light, where, map_turn=turned('pitch', pitch))
        assert row['verdict'] == 'spread_doubles' and row['predicted']['reason'] == 'too_steep'


def test_echo_is_not_called_while_healthy_light_cannot_check_the_map(tmp_path):
    # Repeats 0.3 turn off the predicted gap, but the sensor is never lit once in each half.
    first, second = planes_at(-38, -44)
    row, _ = scene(tmp_path, lambda turn: [(0, first), (0, first + .43)], lambda b: spot(-38, -44))
    assert row['verdict'] == 'spread_doubles'
    assert row['predicted']['other_pct'] == 100 and row['predicted']['reason'] == 'map_unchecked'


def reversed_scene(tmp_path, where, turns=1500, share=100):
    """Both planes on every turn. On `share` percent of the turns with a split, the second hit is reported first."""
    events = []
    for turn in range(turns):
        first, second = planes_at(*where(int(turn * .01998 / .1)))
        events.append((turn, turn, -1))
        reported = .99 if first > .5 and turn % 100 < share else first
        events += [(turn + reported, turn + first, 0), (turn + second, turn + second, 0)]
    light = feed([(at, sensor) for _, at, sensor in sorted(events)], light_planes.Phases())
    room = tmp_path / 'roommap.json'
    room.write_text(json.dumps(dict(baseStations=[dict(serial=STATION, calibration=[0.] * 14, hardwareVersion=15)])))
    pos = np.array([[spot(*where(b))] for b in range(302)], np.float32)
    geometry = light_planes.Geometry(room, [dict(name=STATION, pos=np.zeros(3), R=np.eye(3))], [1], [DEVICE],
                                     [np.zeros((1, 3))], [[0]], pos, np.tile(np.float32([1, 0, 0, 0]), (302, 1, 1)),
                                     np.ones((302, 1), np.uint8))
    row, = light_planes.summarize({(DEVICE, 0): light}, {1: STATION}, geometry)
    return row, light


@pytest.mark.parametrize('swinging, share', [(True, 100), (False, 30)])
def test_split_reported_in_reverse_order_is_still_a_split(tmp_path, swinging, share):
    # Swinging out of the split gives healthy turns, so the room map is checked and a mirror could be suspected.
    row, light = reversed_scene(tmp_path, lambda b: (-38 + 30 * (swinging and b % 20 >= 10), -44), share=share)
    timed = light.phases.timed
    assert sum(b < a for a, b in zip(timed.first, timed.second)) == pytest.approx(len(timed.first) * share / 100, abs=5)
    assert row['verdict'] == 'plane_split' and row['pair_verdict'] == 'predicted_pairs'
    assert row['predicted']['planes_pct'] == 100
    assert row['predicted']['map_check'] == ('fits' if swinging else 'not checked')
    assert 'mirror' not in finding(row).test


def test_too_steep_to_tell(tmp_path):
    # Planes 0.025 turn apart look like an echo; past about 59 degrees they swap order. Neither is judged.
    for az, el in ((-10, -55), (-20, -59.5)):
        first, second = sorted(planes_at(az, el))
        row, _ = scene(tmp_path, lambda turn: [(0, first), (0, second)], lambda b: spot(az, el))
        assert row['verdict'] == 'spread_doubles'
        assert row['predicted']['reason'] == 'too_steep' and row['predicted']['judged'] == 0
        json.dumps(row, allow_nan=False)
    # Where the model has no solution at all the pairs are not judged either.
    row, _ = scene(tmp_path, lambda turn: [(0, .52), (0, .54)], lambda b: spot(0, -75))
    assert row['predicted']['reason'] == 'too_steep'


def test_gap_fits_but_the_side_does_not(tmp_path):
    # The same height on the other side of the station: the gap agrees, both hits are far from their planes.
    row, _ = scene(tmp_path, split_light(-38, -44), lambda b: spot(38, -44))
    assert row['verdict'] == 'spread_doubles' and row['predicted']['planes_pct'] == 0


def test_split_with_some_echoes_is_confirmed_by_the_share_that_fits(tmp_path):
    first, second = planes_at(-38, -44)

    def light(turn):
        return [(0, first), (0, second)] + ([(0, first + .002)] if turn % 6 == 0 else [])
    row, _ = scene(tmp_path, light, lambda b: spot(-38, -44))
    assert row['verdict'] == 'plane_split' and 80 <= row['predicted']['planes_pct'] < 90
    # Half and half is neither.
    row, _ = scene(tmp_path, lambda turn: light(turn) + [(0, first + .003)], lambda b: spot(-38, -44))
    assert row['verdict'] == 'spread_doubles' and row['predicted']['reason'] == 'mixed'


def swing(b):
    """Up and down between 34 and 54 degrees below the station, once every four seconds."""
    return -44 + 10 * math.sin(2 * math.pi * b / 40)


def swing_light(turn):
    first, second = planes_at(-38, swing(turn * .01998 / .1))
    return [(0, first), (0, second)]


def test_moving_split_is_confirmed_with_poses_in_step(tmp_path):
    row, without = scene(tmp_path, swing_light, lambda b: spot(-38, swing(b + .5)))
    assert without['verdict'] == 'spread_doubles'  # the gap spreads over more than a millisecond
    assert row['verdict'] == 'plane_split'


def test_poses_a_second_late_do_not_confirm(tmp_path):
    row, _ = scene(tmp_path, swing_light, lambda b: spot(-38, swing(b + .5)), pose_late=10)
    assert row['verdict'] == 'spread_doubles' and row['predicted']['result'] is None


def test_fast_movement_is_left_out(tmp_path):
    # Three metres a second up and down: where the 0.1 s poses are too coarse the pairs are not judged.
    def height(b):
        return -.9 - 1.2 * abs((b % 8) / 4 - 1)

    def where(b):
        return np.array([-1., height(b + .5), -1.3])

    def light(turn):
        local = np.array([-1., height(turn * .01998 / .1), -1.3])
        first, second = light_planes.plane_phases(5, [0.] * 14, [local])[0]
        return [(0, first), (0, second)] if second < 1 and (first < .5) == (second < .5) else [(0, first)]
    row, _ = scene(tmp_path, light, where)
    seen = row['predicted']
    assert seen['judged'] < seen['posed'] and seen['result'] != 'not_other_plane'
    # Twice as fast, nothing is left to judge.
    row, _ = scene(tmp_path, light, lambda b: where(2 * b))
    assert row['verdict'] == 'spread_doubles' and row['predicted']['reason'] == 'moving'


def test_below_the_flag_nothing_is_predicted(tmp_path):
    row, without = scene(tmp_path, split_light(64, -12, share=25), lambda b: spot(64, -12))
    assert row['doubled_sweeps_pct'] == 8 and row['verdict'] == without['verdict'] == 'no_finding'
    assert row['predicted'] is None


def test_sensor_position_is_its_own_not_the_device_centre(tmp_path):
    # The sensor sits 20 cm above the device origin. At this angle that moves the gap by 0.04 turn.
    events = sorted([(turn, -1) for turn in range(1500)] + [(turn + phase, 3) for turn in range(1500)
                                                           for phase in planes_at(-38, -44)])
    light = feed(events, light_planes.Phases())
    room = tmp_path / 'roommap.json'
    room.write_text(json.dumps(dict(baseStations=[dict(serial=STATION, calibration=[0.] * 14, hardwareVersion=15)])))
    pos = np.tile(np.float32(spot(-38, -44) - [0, .2, 0]), (302, 1, 1))
    quat = np.tile(np.float32([1, 0, 0, 0]), (302, 1, 1))
    rows = []
    for points in (np.array([[9., 9., 9.], [0., .2, 0.]]), np.array([[9., 9., 9.], [0., 0., 0.]])):
        geometry = light_planes.Geometry(room, [dict(name=STATION, pos=np.zeros(3), R=np.eye(3))], [1], [DEVICE],
                                         [points], [[7, 3]], pos, quat, np.ones((302, 1), np.uint8))
        rows.append(light_planes.summarize({(DEVICE, 0): light}, {1: STATION}, geometry)[0])
    assert rows[0]['verdict'] == 'plane_split' and rows[1]['verdict'] == 'spread_doubles'
    # A sensor the device model does not list has no position, so its pairs are not judged.
    geometry = light_planes.Geometry(room, [dict(name=STATION, pos=np.zeros(3), R=np.eye(3))], [1], [DEVICE],
                                     [np.zeros((1, 3))], [[7]], pos, quat, np.ones((302, 1), np.uint8))
    row, = light_planes.summarize({(DEVICE, 0): light}, {1: STATION}, geometry)
    assert row['verdict'] == 'spread_doubles' and row['predicted']['reason'] == 'no_sensors'
    text = 'the recording does not say where the sensors of this device are'
    assert text in finding(row).observation and text in page(row)
    # The same for a device that sent light but nothing else, so that the analysis does not list it.
    geometry.devices.clear()
    row, = light_planes.summarize({(DEVICE, 0): light}, {1: STATION}, geometry)
    assert row['verdict'] == 'spread_doubles' and row['predicted']['reason'] == 'no_sensors'


def test_unreadable_room_map_means_no_prediction(tmp_path):
    for text in ('', '[]', '{"baseStations": [{"serial": "LHB-ABCDEF02", "calibration": [1, 2], "hardwareVersion": 15}]}',
                 '{"baseStations": [{"calibration": []}]}'):
        room = tmp_path / 'roommap.json'
        room.write_text(text)
        geometry = light_planes.Geometry(room, [dict(name=STATION, pos=np.zeros(3), R=np.eye(3))], [1], [DEVICE],
                                         [np.zeros((1, 3))], [[0]], np.zeros((1, 1, 3)), np.zeros((1, 1, 4)),
                                         np.zeros((1, 1), np.uint8))
        assert geometry.stations == {}
    assert light_planes.Geometry(tmp_path / 'missing.json', [], [], [], [], [], *[np.zeros((0, 0, 3))] * 3).stations == {}


def test_samples_stay_bounded_and_evenly_spread():
    samples = light_planes.Samples(64)
    for i in range(1000):
        samples.add(i, 1, .1, .2)
    assert len(samples.bin) < 64 and samples.stride == 16
    assert list(samples.bin) == list(range(0, 1000, 16))


def test_reader_gives_each_hit_the_bin_of_its_report():
    sink = extract.AnalysisSink()
    ticks = extract.SOB_PERIOD_TICKS[0]
    sink.on_lh2_beam(DEVICE, 0, 0., 0, 0, 0, 0)
    phases = sink.planes[DEVICE, 0].phases
    sink.on_lh2_sensor(DEVICE, 0, 0., .2 * ticks / 48e6, 0, 0)
    assert phases.now == -1  # before the recording's clock starts there is no pose to join
    sink.t0, sink.report_bin = 100., 57
    sink.on_lh2_sensor(DEVICE, 0, 99.9, .21 * ticks / 48e6, 0, 0)
    assert phases.now == -1 and list(phases.timed.bin) == [-1]
    sink.on_lh2_sensor(DEVICE, 0, 105.7, .22 * ticks / 48e6, 0, 0)
    assert phases.now == 57 and list(phases.timed.bin) == [-1, 57]
    assert list(phases.timed.first) == pytest.approx([.2, .2]) and list(phases.timed.second) == pytest.approx([.21, .22])


def test_saved_row_from_an_older_version_still_renders(tmp_path):
    row, _ = scene(tmp_path, split_light(-38, -44), lambda b: spot(-38, -44))
    del row['predicted']
    assert 'plane split' in light_planes.render(dict(pairs=[row]))
    assert list(findings.plane_findings(dict(pairs=[row])))


def test_saved_result_this_version_does_not_know_reaches_the_summary(tmp_path):
    row, _ = scene(tmp_path, split_light(-38, -44), lambda b: spot(-38, -44))
    row['verdict'] = 'some_later_name'
    finding, = findings.plane_findings(dict(pairs=[row]))
    assert finding.state == findings.UNKNOWN and 'some_later_name' in finding.observation
    assert 'Analyze the recording again' in finding.test


# ---------------------------------------------------------------- from the recording's files to the verdict

def rotation(axis, degrees):
    """A turn about an axis, as the quaternion the room map and the trace hold and as the matrix it stands for."""
    n, a = np.asarray(axis, float) / np.linalg.norm(axis), math.radians(degrees)
    k = np.array([[0, -n[2], n[1]], [n[2], 0, -n[0]], [-n[1], n[0], 0]])
    return [math.cos(a / 2), *(n * math.sin(a / 2))], np.eye(3) + math.sin(a) * k + (1 - math.cos(a)) * k @ k


def split_session(folder, turns=600):
    """A recording, its room map, trace and replay events: a turned device with three sensors, given out of order, at
    the edge of a station that is turned and away from the room's origin. Both planes reach every sensor in one half."""
    station_at, (station_turn, station) = np.array([1.5, 2.3, -.8]), rotation((.1, 1., -.05), 130)
    device_at, (device_turn, device) = station_at + station @ spot(-52, -42), rotation((1., .4, .2), 75)
    sensors = {9: (.3, 0., .1), 4: (-.25, .1, -.2), 17: (.05, -.25, .2)}
    calibration = [0.] * 14
    calibration[0], calibration[7], calibration[8] = -.045, .038, -.3  # both tilts and the second plane's phase
    hits = []
    for sensor, point in sensors.items():
        x, y, z = station.T @ (device_at + device @ np.array(point) - station_at)
        first, second = planes_at(math.degrees(math.atan2(x, -z)), math.degrees(math.atan2(y, math.hypot(x, z))),
                                  tilt=(calibration[0], calibration[7]))
        hits += [(first, sensor), (second - calibration[8] / (2 * math.pi), sensor)]
    folder.mkdir()
    source, trace, room, events = (folder / name for name in ('light.lhraw', 'trace.jsonl', 'roommap.json', 'events.jsonl'))
    config = json.dumps(dict(device_class='generic_tracker', lighthouse_config=dict(
        modelPoints=list(sensors.values()), modelNormals=[[0, 0, 1]] * 3, channelMap=list(sensors)))).encode()
    ticks, start = extract.SOB_PERIOD_TICKS[0], 100.
    with source.open('wb') as f:
        f.write(recording.MAGIC + struct.pack('<BHHHBBI', 1, 1, 0x28DE, 0, 0, recording.KIND_OPTICAL, len(DEVICE)))
        f.write(DEVICE.encode() + struct.pack('<bbI', -1, -1, len(config)) + config)
        for turn in range(turns):  # one report a turn: channel 1, its beam word and the hits in order
            words = [(turn * ticks & 0xffffff) << 2]
            words += [sensor << 27 | (round((turn + phase) * ticks) & 0xffffff) << 3 | 2 for phase, sensor in sorted(hits)]
            light = b'\x01' + struct.pack(f'<{len(words)}I', *words)
            recording.write_report_record(f, start + turn * ticks / 48e6, 1, 1, bytes([0x28, len(light)]) + light)
    trace.write_text(''.join(json.dumps(dict(
        serial=DEVICE, t=t, ft=t - .01, pt=t, position=device_at.tolist(), orientation=device_turn, valid=True,
        state='tracking')) + '\n' for t in (start + .05 + .1 * i for i in range(math.ceil(turns / 5)))))
    room.write_text(json.dumps(dict(
        rooms=[dict(id=1, bases=[dict(serial=STATION, pose=dict(position=station_at.tolist(), orientation=station_turn))])],
        baseStations=[dict(serial=STATION, calibration=calibration, hardwareVersion=15)])))
    events.write_text(json.dumps(dict(base=STATION, channel=1)) + '\n')
    return source, ReplayResult(trace, room, events)


def analyzed(folder, source, replay):
    with np.load(extract.build_cache(source, replay, folder / 'cache.npz')) as cache:
        row, = json.loads(str(cache['light_planes']))
    return row


def test_split_is_confirmed_from_the_files_of_a_session(tmp_path):
    # Fails when the analysis leaves the check out, or gives it wrong sensor numbers, poses, stations or calibration.
    row = analyzed(tmp_path, *split_session(tmp_path / 'session'))
    assert (row['device'], row['base'], row['channel']) == (DEVICE, STATION, 1)
    assert row['verdict'] == 'plane_split' and row['pair_verdict'] == 'predicted_pairs'
    seen = row['predicted']
    assert seen['planes_pct'] == 100 and seen['judged'] == seen['posed'] == row['pairs'] == 1800
    assert findings.FINDING == finding(row).state and 'arrive where the room map puts' in finding(row).observation


@pytest.mark.parametrize('change', ['calibration', 'station', 'sensors'])
def test_split_is_not_confirmed_when_a_file_of_the_session_is_wrong(tmp_path, change):
    # The other direction: each of these numbers matters in the scene above.
    source, replay = split_session(tmp_path / 'session')
    if change == 'sensors':
        source.write_bytes(source.read_bytes().replace(b'"channelMap": [9, 4, 17]', b'"channelMap": [4, 9, 17]'))
    else:
        room = json.loads(replay.roommap.read_text())
        if change == 'calibration':
            room['baseStations'][0]['calibration'] = [0.] * 14
        else:
            room['rooms'][0]['bases'][0]['pose']['orientation'] = [1, 0, 0, 0]
        replay.roommap.write_text(json.dumps(room))
    row = analyzed(tmp_path, source, replay)
    assert row['verdict'] == 'spread_doubles' and row['predicted']['result'] is None


def test_analyses_saved_before_the_position_check_are_not_reused():
    # Version 1 rows hold neither the check's numbers nor the busy minutes, and call clean light "not enough data".
    assert saved.ANALYSIS_VERSION >= 2


# ---------------------------------------------------------------- wording of the results the check adds

def finding(row):
    result, = findings.plane_findings(dict(pairs=[row]))
    return result


def page(row):
    return light_planes.render(dict(pairs=[row]))


def test_wording_of_a_split_below_a_level_station(tmp_path):
    row, _ = scene(tmp_path, split_light(-38, -44), lambda b: spot(-38, -44))
    result = finding(row)
    assert result.state == findings.FINDING
    assert ('Plane split on 1 device/base pair. 100% of the 600 repeats with a tracked position arrive where the room '
            "map puts this station's two laser planes, both in one half turn. The station saw the device 44 degrees "
            'below its aim and 38 degrees to the side.') in result.observation
    assert result.test == ('This station sits nearly level and saw the device 44 degrees below its aim. Tilt it down '
                           'towards the middle of the play area, or mount it higher and tilt it down. Then record again.')
    html = page(row)
    assert 'plane split | confirmed from the replayed position' in html
    assert 'so a wrong room map is very unlikely to cause it. This station sits nearly level' in html
    assert 'Of 1 device and station pairs, 1 showed a pattern' in html and 'For 0, the result was inconclusive.' in html


def test_wording_of_a_split_at_the_edge_of_the_view(tmp_path):
    # Found by the timing alone; the position check only adds where the device was and what to turn.
    row, without = scene(tmp_path, split_light(64, -12, share=2), lambda b: spot(64, -12))
    assert 'Two distinct peaks fit both laser planes in one half turn.' in finding(row).observation
    assert finding(row).test == ('The device was 64 degrees to the side of where this station points. Turn the station '
                                 'so the play area is nearer the middle of its view. Then record again.')
    assert finding(without).test.startswith('Repeat at a different angle.')
    assert 'confirmed from the replayed position' not in page(row) and 'Turn the station' in page(row)
    # With a room map that does not fit, the angles are not trusted and the old advice stays.
    row, _ = scene(tmp_path, split_light(64, -12, share=2), lambda b: spot(64, -12), map_turn=turned('yaw', 40))
    assert finding(row).test.startswith('Repeat at a different angle.') and 'Turn the station' not in page(row)


def test_wording_never_tells_a_tilted_or_hanging_station_to_tilt_down(tmp_path):
    # A station that already points 35 degrees down, and one mounted upside down: no tilt advice, and the
    # side the device is on is told from the room, not from the station's own axes.
    row, _ = scene(tmp_path, split_light(-38, -44), lambda b: spot(-38, -44) @ turned('pitch', -35).T,
                   map_turn=turned('pitch', -35))
    assert row['verdict'] == 'plane_split' and row['predicted']['station_tilt_deg'] == pytest.approx(35, abs=.1)
    assert finding(row).test.startswith('Repeat at a different angle.')
    flip = np.diag([-1., -1., 1.])
    row, _ = scene(tmp_path, split_light(-38, -44), lambda b: spot(-38, -44) @ flip.T, map_turn=flip)
    assert row['verdict'] == 'plane_split' and row['predicted']['station_upright'] is False
    assert '44 degrees above its aim' in finding(row).observation
    assert finding(row).test.startswith('Repeat at a different angle.')


@pytest.mark.parametrize('roll, on_its_side', [(10, False), (-10, False), (30, True), (-60, True), (80, True), (150, True),
                                               (180, False)])
def test_wording_for_a_station_on_its_side(tmp_path, roll, on_its_side):
    # Below in the view of such a station is not below in the room, so there is no advice to tilt it down.
    turn = turned('yaw', 40) @ turned('roll', roll)
    row, _ = scene(tmp_path, split_light(-38, -44), lambda b: turn @ spot(-38, -44), map_turn=turn)
    seen = row['predicted']
    assert row['verdict'] == 'plane_split' and seen['station_tilt_deg'] == 0 and abs(seen['station_roll_deg']) == abs(roll)
    text = finding(row).observation
    if on_its_side:
        assert text.endswith('both in one half turn. The station saw the device 55 degrees away from its aim.')
        assert 'below' not in text + page(row) and 'nearly level' not in page(row)
        assert finding(row).test.startswith('Repeat at a different angle.')
    else:
        assert f"44 degrees {'above' if roll == 180 else 'below'} its aim and 38 degrees to the side" in text
        assert finding(row).test.startswith('This station sits nearly level') == (roll != 180)
    # A split at the side of its view: the side is up or down in the room, too.
    row, _ = scene(tmp_path, split_light(64, -12, share=2), lambda b: turn @ spot(64, -12), map_turn=turn)
    assert ('64 degrees to the side' in finding(row).test) != on_its_side


def test_wording_of_a_repeat_that_is_not_the_other_plane(tmp_path):
    row, _ = scene(tmp_path, echo_light(-12, 20), lambda b: spot(-12, 20))
    result = finding(row)
    assert result.state == findings.FINDING
    assert ("A repeat that is not the station's other laser plane on 1 device/base pair. On 100% of the 1,200 repeats "
            "with a tracked position, the first reading sits on one of this station's laser planes, but the second does "
            'not fit the other one. It comes about 1.2 ms after the first, and the two planes are about 8.0 ms apart '
            "there. This station's ordinary light matches the room map, so the positions look right.") \
        in result.observation
    assert result.test == light_planes.OTHER_NEXT
    assert 'does not prove one' in result.test and 'says nothing against the station' in result.test
    html = page(row)
    assert 'repeat that is not the other laser plane' in html and 'Look for a mirror' in html
    assert "1 had a repeat that is not the station&#x27;s other laser plane." not in html  # the summary is not escaped twice
    assert "0 showed a pattern consistent with two laser planes arriving in one half turn. 1 had a repeat that is " \
           "not the station's other laser plane. 0 had few or no repeated readings. For 0, the result was inconclusive." in html
    assert 'not other plane' not in html and 'broken' not in html and 'faulty' not in html


def test_very_short_repeat_is_not_called_a_reflection(tmp_path):
    # Two reports of one flash also miss the other plane. That must not send anybody looking for a mirror.
    row, _ = scene(tmp_path, echo_light(-12, 20, delay=.002), lambda b: spot(-12, 20))
    assert row['verdict'] == 'spread_doubles' and row['predicted']['reason'] == 'same_flash'
    result = finding(row)
    assert result.state == findings.UNKNOWN and 'one flash reported twice' in result.observation
    assert 'mirror' not in result.test and 'mirror' not in page(row)
    row, _ = scene(tmp_path, echo_light(-12, 20, delay=.04), lambda b: spot(-12, 20))
    assert row['verdict'] == 'not_other_plane'


@pytest.mark.parametrize('change, reason', [
    (dict(poses=False), 'too few of the repeats came while the device had a tracked position'),
    (dict(in_room=False), 'the room map holds no calibration for this station that the check can use'),
    (dict(hardware=99), 'the room map holds no calibration for this station that the check can use'),
    (dict(map_turn=turned('pitch', 9)), 'too close together to tell apart')])
def test_wording_says_why_the_position_did_not_settle_it(tmp_path, change, reason):
    row, without = scene(tmp_path, split_light(-38, -44), lambda b: spot(-38, -44), **change)
    result = finding(row)
    assert result.state == findings.UNKNOWN
    assert 'Frequent repeats, but the timing or peak evidence is inconclusive. The replayed position did not settle it: ' \
        in result.observation and reason in result.observation
    assert reason in page(row) and 'spread doubles' in page(row)
    assert 'replayed position' not in finding(without).observation and 'replayed position did not' not in page(without)


# ---------------------------------------------------------------- plenty of light without repeats

def healthy(turns, repeats=0):
    """Each plane in its own half; the first `repeats` turns also show a second hit in the first half."""
    return [(turn + phase, sensor) for turn in range(turns) for phase, sensor in
            [(0, -1), (.335, 0)] + ([(.48, 0)] if turn < repeats else []) + [(.665, 0)]]


def test_plenty_of_light_without_repeats_reads_as_fine():
    row = row_of(feed(healthy(2500), light_planes.Phases()))
    assert row['sweeps'] == 5000 and row['pairs'] == 0
    assert row['verdict'] == 'no_finding' and row['pair_verdict'] == 'no_repeats'
    result = finding(row)
    assert result.state == findings.CLEAR
    assert result.observation == 'No doubled sweeps in 5,000 sweeps of 1 device/base pair: no sign of a plane problem.'
    html = page(row)
    assert 'No doubled sweeps in 5,000 sweeps: no sign of a plane problem.' in html and 'Not enough data' not in html
    assert '1 had few or no repeated readings. For 0, the result was inconclusive.' in html


@pytest.mark.parametrize('turns, repeats, clean', [
    (1499, 0, False), (1500, 0, True),    # 3000 sweeps
    (1500, 15, True), (1500, 16, False),  # 16 turns of a split are a third of a second
    (5000, 50, True), (3000, 50, False)])
def test_positive_line_needs_plenty_of_light_and_next_to_no_repeats(turns, repeats, clean):
    row = row_of(feed(healthy(turns, repeats), light_planes.Phases()))
    assert row['doubled_sweeps'] == row['pairs'] == repeats
    assert row['verdict'] == ('no_finding' if clean else None)
    assert row['pair_verdict'] == ('no_repeats' if clean else None)
    assert ('no sign of a plane problem' in finding(row).observation) == clean
    assert (finding(row).state == findings.CLEAR) == clean
    thin = 2 * turns < 3000  # the only case in which more light would help
    assert ('or 3,000 sweeps with next to no repeats' in finding(row).observation) == thin
    assert ('counts as a good sign from 3,000 sweeps on' in page(row)) == ('Not enough data' in page(row)) == thin
    if repeats == 15:
        assert 'Only 15 doubled sweeps in 3,000 sweeps: no sign' in page(row)


def one_plane_only(turns=4000):
    return [e for turn in range(turns) for e in ((turn, -1), (turn + .335, 0))]


def split_on_separate_sensors(turns=3500, other=()):
    """Both planes in one half on every turn, but each on its own sensors, so no sensor is hit twice."""
    first, second = planes_at(64, -12)
    return [e for turn in range(turns) for e in
            [(turn, -1)] + [(turn + phase + .002 * n, n + 3 * plane) for plane, phase in enumerate((first, second))
                            for n in range(3)] + [(turn + phase, 6) for phase in other]]


@pytest.mark.parametrize('light, lobes', [
    (one_plane_only, [.335]), (split_on_separate_sensors, [.175, .472]),
    (lambda: split_on_separate_sensors(other=(.8,)), [.175, .472])])  # a seventh of the hits in the second half
def test_light_in_one_half_of_the_turn_is_not_called_clean(tmp_path, light, lobes):
    row = row_of(feed(light(), light_planes.Phases()))
    assert row['sweeps'] >= 3000 and row['doubled_sweeps'] == 0 and row['lobes'] == pytest.approx(lobes, abs=.002)
    np.savez(tmp_path / 'cache.npz', light_planes=json.dumps([row]))  # the page judges the rows once more
    again, = json.loads(light_planes.run(tmp_path / 'cache.npz', tmp_path, 'Synthetic').read_bytes())['pairs']
    for r in (row, again):
        assert r['verdict'] is None and r['pair_verdict'] is None
        assert finding(r).state == findings.UNKNOWN
        assert 'no sign of a plane problem' not in finding(r).observation + page(r)


def test_plenty_of_light_without_a_result_says_why(tmp_path):
    def shown(row, reason, step):
        result, html = finding(row), page(row)
        assert result.state == findings.UNKNOWN and reason in result.observation and result.test == step
        assert reason in html and step in html
        assert '&middot; inconclusive' in html and 'For 1, the result was inconclusive.' in html
        for wrong in ('Not enough data', 'Limited evidence', 'Timing needs', 'counts as a good sign', 'Try a longer recording'):
            assert wrong not in html + result.observation + result.test

    row = row_of(feed(healthy(2500, 40), light_planes.Phases()))
    assert row['verdict'] is None and row['sweeps'] == 5000
    shown(row, 'Too many sweeps were doubled to call it clean, and too few to tell why.',
          'Record the same movement again for longer. The timing check needs 51 repeats to judge them.')
    assert finding(row).observation == (
        'LHB-ABCDEF02 had 40 doubled sweeps out of 5,000 and 40 timed pairs. No result for 1 device/base pair. '
        'Too many sweeps were doubled to call it clean, and too few to tell why.')
    for light in (one_plane_only, split_on_separate_sensors):
        shown(row_of(feed(light(), light_planes.Phases())),
              'There are few repeats, but the light does not clearly show one laser plane in each half of the turn. One '
              'plane may not reach the device, or both may arrive in the same half.',
              'Turn the device slowly in clear view of this station and record again. If it stays like this, compare '
              'another device in the same place.')
    # A report folder of an older version, shown again without its recording.
    old = row_of(feed(healthy(2500), light_planes.Phases()))
    old['verdict'] = old['pair_verdict'] = None
    del old['predicted'], old['part_time']
    shown(old, 'There are next to no repeats, but the version of Walkthrough that made this report gave no result for that.',
          'Analyze the recording again with this version of Walkthrough.')


def one_half_with_echoes(turns, every, both=False):
    """One plane only, or both in one half on separate sensors, with a short echo on one turn in `every`."""
    return [e for turn in range(turns) for e in [(turn, -1), (turn + .175, 0)]
            + ([(turn + .179, 0)] if turn % every == 0 else []) + ([(turn + .469, 3)] if both else [])]


@pytest.mark.parametrize('both', [False, True])
@pytest.mark.parametrize('turns, every, repeats', [(4000, 100, 40), (5000, 100, 50), (5100, 100, 51), (8000, 100, 80),
                                                   (8000, 12, 667)])  # 8.3%, just below the flag
def test_light_in_one_half_stays_open_when_the_recording_grows(tmp_path, both, turns, every, repeats):
    # From 51 repeats on the timing check has a result, but few repeats say nothing when one plane is not in sight.
    row = row_of(feed(one_half_with_echoes(turns, every, both), light_planes.Phases()))
    assert row['sweeps'] == turns and row['doubled_sweeps'] == row['pairs'] == repeats
    # The page judges the rows once more. An earlier version kept the pair as a result.
    np.savez(tmp_path / 'cache.npz', light_planes=json.dumps([row, dict(row, verdict='no_finding', pair_verdict='no_finding')]))
    saved_rows = json.loads(light_planes.run(tmp_path / 'cache.npz', tmp_path, 'Synthetic').read_bytes())['pairs']
    for r in (row, *saved_rows):
        assert r['verdict'] is None and r['pair_verdict'] is None and r['part_time'] is None
        result, html = finding(r), page(r)
        assert result.state == findings.UNKNOWN
        assert ('There are few repeats, but the light does not clearly show one laser plane in each half of the turn.'
                in result.observation)
        # A longer recording of the same movement would not settle it, so nothing asks for one.
        assert result.test.startswith('Turn the device slowly in clear view') and 'longer' not in result.test + html
        assert '0 had few or no repeated readings. For 1, the result was inconclusive.' in html
        assert '&middot; inconclusive' in html and 'no finding' not in html


@pytest.mark.parametrize('turns, kept', [(2999, True), (3000, False)])
def test_with_little_light_one_half_does_not_withhold_the_timing_result(turns, kept):
    # Below 3,000 sweeps there is not enough light to expect both planes, and the result says only what was counted.
    row = row_of(feed(one_half_with_echoes(turns, 50), light_planes.Phases()))
    assert row['pairs'] == 60 and row['verdict'] == ('no_finding' if kept else None)
    assert ('stayed below 10% doubled sweeps' in finding(row).observation) == kept


@pytest.mark.parametrize('second, verdict', [(.469, 'plane_split'), (.3, 'spread_doubles')])
def test_frequent_repeats_in_one_half_keep_their_result(tmp_path, second, verdict):
    # A real split puts all its light in one half of the turn. That is the result, not a reason to withhold it.
    events = [e for turn in range(4000) for e in ((turn, -1), (turn + .175, 0), (turn + second, 0))]
    row = row_of(feed(events, light_planes.Phases()))
    assert row['sweeps'] == row['pairs'] == 4000 and not light_planes.one_plane_per_half(row['phase']['all'], row['lobes'])
    np.savez(tmp_path / 'cache.npz', light_planes=json.dumps([row]))
    again, = json.loads(light_planes.run(tmp_path / 'cache.npz', tmp_path, 'Synthetic').read_bytes())['pairs']
    assert row['verdict'] == again['verdict'] == verdict


def test_light_in_both_halves_keeps_the_timing_result():
    row = row_of(feed(healthy(3000, 60), light_planes.Phases()))
    assert row['sweeps'] == 6000 and row['pairs'] == 60 and row['part_time'] is None
    assert row['verdict'] == row['pair_verdict'] == 'no_finding' and finding(row).state == findings.CLEAR


def test_a_single_minute_of_light_is_too_little_not_only_some_minutes():
    row = row_of(feed(healthy(250, 50), light_planes.Phases()))
    assert row['verdict'] is None and row['part_time']['minutes'] == row['part_time']['judged_minutes'] == 1
    assert 'Limited evidence for 1 device/base pair.' in finding(row).observation and 'Not enough data' in page(row)


def test_each_reason_for_no_result_gets_its_own_line():
    rows = [row_of(feed(light, light_planes.Phases())) for light in
            (healthy(2500, 40), healthy(2500, 30), one_plane_only(), healthy(100))]
    observations = [f.observation for f in findings.plane_findings(dict(pairs=rows))]
    assert ['No result for 2 device/base pairs. Too many sweeps' in observations[0], len(observations)] == [True, 3]
    assert 'No result for 1 device/base pair. There are few repeats' in observations[1]
    assert 'Limited evidence for 1 device/base pair.' in observations[2]


@pytest.mark.parametrize('every, clean', [(9, True), (10, False)])  # 10% and 9.1% of the light in the second half
def test_clean_light_needs_a_tenth_of_the_hits_in_each_half(every, clean):
    events = [e for turn in range(4500) for e in
              [(turn, -1), (turn + .335, 0)] + ([(turn + .665, 0)] if turn % every == 0 else [])]
    row = row_of(feed(events, light_planes.Phases()))
    assert row['lobes'] == pytest.approx([.335, .665], abs=.001) and row['doubled_sweeps'] == 0
    assert row['verdict'] == ('no_finding' if clean else None)


def two_spots(turns=4200, dark=0):
    """Healthy light from a device that stays at two places 60 degrees apart, where the second plane reaches it on
    three turns in seven: 30% of the light, less with `dark` of those turns gone. The two highest peaks are both
    the first plane."""
    events, seconds = [], 0
    for turn in range(turns):
        first, second = planes_at(-32 if turn < turns // 2 else 28, 0)
        events += [(turn, -1), (turn + first, 0)]
        if turn % 7 < 3:
            seconds += 1
            events += [(turn + second, 0)] if seconds > dark else []
    return events


@pytest.mark.parametrize('dark, clean', [(0, True), (1, False)])  # 30% and just below it
def test_clean_light_with_enough_in_each_half_needs_no_peak_in_each(dark, clean):
    row = row_of(feed(two_spots(dark=dark), light_planes.Phases()))
    assert row['sweeps'] == 6000 - dark and row['doubled_sweeps'] == 0
    assert row['lobes'] == pytest.approx([.255, .425], abs=.002)
    assert row['verdict'] == ('no_finding' if clean else None)
    assert (finding(row).state == findings.CLEAR) == ('no sign of a plane problem' in page(row)) == clean
    assert ('one laser plane in each half' in finding(row).observation + page(row)) != clean


def test_summary_counts_clean_pairs_apart_from_open_ones(tmp_path):
    split, _ = scene(tmp_path, split_light(-38, -44), lambda b: spot(-38, -44))
    clean = row_of(feed(healthy(2500), light_planes.Phases()))
    short = row_of(feed(healthy(100), light_planes.Phases()))
    pairs = [split] + [clean] * 39 + [short]
    rows = list(findings.plane_findings(dict(pairs=pairs)))
    assert [r.state for r in rows] == [findings.FINDING, findings.CLEAR, findings.UNKNOWN]
    assert '195,000 sweeps of 39 device/base pairs' in rows[1].observation and 'Limited evidence' in rows[2].observation
    html = light_planes.render(dict(pairs=pairs))
    assert 'Of 41 device and station pairs, 1 showed' in html
    assert '39 had few or no repeated readings. For 1, the result was inconclusive.' in html


def test_saved_analysis_from_an_older_version_gets_the_positive_line(tmp_path):
    clean, thin = (row_of(feed(healthy(turns), light_planes.Phases())) for turns in (2500, 400))
    for row in (clean, thin):
        row['verdict'] = row['pair_verdict'] = None  # as beta 11 saved it
        row.pop('predicted')
    np.savez(tmp_path / 'cache.npz', light_planes=json.dumps([clean, thin]))
    report = light_planes.run(tmp_path / 'cache.npz', tmp_path, 'Synthetic')
    assert [r['verdict'] for r in json.loads(report.read_bytes())['pairs']] == ['no_finding', None]


# ---------------------------------------------------------------- a split for part of the recording

MINUTE = round(60 / .01998)  # turns


def part_time_light(seconds, start=60, az=64, el=-12):
    """Healthy light straight ahead, and both planes in one half for some seconds while the device is far aside."""
    ahead, aside = planes_at(0, 0), planes_at(az, el)

    def light(turn):
        return [(0, phase) for phase in (aside if start <= turn * .01998 < start + seconds else ahead)]
    return light, lambda b: spot(az, el) if start <= b * .1 < start + seconds else spot(0, 0)


def test_split_in_one_minute_of_ten_is_not_called_clear(tmp_path):
    light, where = part_time_light(50)
    row, without = scene(tmp_path, light, where, turns=10 * MINUTE)
    assert 4 < row['doubled_sweeps_pct'] < 10 and row['verdict'] == without['verdict'] == 'no_finding'
    seen = row['part_time']
    assert (seen['minutes'], seen['judged_minutes'], seen['worst_minute'], seen['position']) == (1, 10, 1, 'plane_split')
    assert without['part_time']['position'] is None and without['part_time']['worst_pct'] == seen['worst_pct'] > 60
    result = finding(row)
    assert result.state == findings.UNKNOWN
    assert 'Frequent repeats in only some minutes on 1 device/base pair.' in result.observation
    assert '1 of 10 minutes had 10% or more: 71% in the minute from 1:00.' in result.observation
    assert 'looks like a plane split for part of the time' in result.observation
    assert 'can be a plane split for part of the time' in finding(without).observation
    assert 'in the minute from 1:00' in result.test
    html = page(row)
    assert 'few repeats overall | frequent in 1 of 10 minutes' in html
    assert '0 had few or no repeated readings. 1 had frequent repeats in only some minutes. For 0, the result' in html
    json.dumps(row, allow_nan=False)


@pytest.mark.parametrize('seconds, start, shown', [(9, 60, False), (12, 60, True),
                                                   (21, 49.5, False)])  # half in each minute: a limit the docs name
def test_part_time_split_needs_a_tenth_of_a_minutes_sweeps(tmp_path, seconds, start, shown):
    light, where = part_time_light(seconds, start)
    row, _ = scene(tmp_path, light, where, turns=5 * MINUTE)
    assert row['verdict'] == 'no_finding' and bool(row['part_time']) == shown
    assert (finding(row).state == findings.CLEAR) != shown


def test_repeats_spread_over_the_whole_recording_stay_clear():
    # Six in a hundred sweeps doubled all the time: no minute stands out, so nothing changes.
    events = [e for turn in range(3 * MINUTE) for e in
              [(turn, -1), (turn + .335, 0)] + ([(turn + .345, 0)] if turn % 8 == 0 else []) + [(turn + .665, 0)]]
    row = row_of(feed(events, light_planes.Phases()))
    assert row['verdict'] == 'no_finding' and 5 < row['doubled_sweeps_pct'] < 10 and row['part_time'] is None
    assert finding(row).state == findings.CLEAR


def test_a_minute_with_little_light_is_not_judged():
    # 60 of the 400 sweeps in the last minute are doubled, but a minute needs 500 sweeps to count.
    events = healthy(6000) + [(9000 + turn, sensor) for turn, sensor in healthy(200, 60)]
    row = row_of(feed(events, light_planes.Phases()))
    assert row['sweeps'] == 12400 and row['doubled_sweeps'] == row['pairs'] == 60
    assert row['part_time'] is None and finding(row).state == findings.CLEAR


def test_a_burst_in_a_long_recording_is_not_called_clean(tmp_path):
    # 50 doubled sweeps are next to nothing in 20000, but they are a tenth of a minute with little light.
    events = [e for turn in range(10000) for e in [(turn, -1), (turn + .335, 0), (turn + .665, 0)]]
    events += [e for turn in range(19000, 19250) for e in  # after three dark minutes, five seconds of light
               [(turn, -1), (turn + .335, 0)] + ([(turn + .48, 0)] if turn % 5 == 0 else []) + [(turn + .665, 0)]]
    row = row_of(feed(events, light_planes.Phases()))
    assert row['doubled_sweeps'] == row['pairs'] == 50
    assert light_planes.no_repeats(row['sweeps'], 50, row['phase']['all'], row['lobes'])
    assert row['part_time']['minutes'] == 1 and row['verdict'] is None
    result = finding(row)
    assert result.state == findings.UNKNOWN and 'in the minute from 6:00' in result.test
    assert result.observation == (
        'LHB-ABCDEF02 had 50 doubled sweeps out of 20,500 and 50 timed pairs. Frequent repeats in only some minutes on '
        '1 device/base pair. Few sweeps were doubled over the whole recording, but 1 of 5 minutes had 10% or more: 10% in '
        'the minute from 6:00. That can be a plane split for part of the time.')
    html = page(row)
    assert 'few repeats overall | frequent in 1 of 5 minutes' in html and '10% in the minute from 6:00' in html
    assert 'Not enough data' not in html and 'counts as a good sign' not in html
    assert '0 had few or no repeated readings. 1 had frequent repeats in only some minutes. For 0, the result' in html
    # The page reads the rows back from the analysis and must not decide otherwise.
    np.savez(tmp_path / 'cache.npz', light_planes=json.dumps([row]))
    report = light_planes.run(tmp_path / 'cache.npz', tmp_path, 'Synthetic')
    assert json.loads(report.read_bytes())['pairs'][0]['verdict'] is None
