"""Only the time that trackers were worn counts, and a real loss is never left out. Synthetic data only."""

import json

import numpy as np
import pytest

from walkthrough import driver_log, timeline, verdicts, wear
from worn_fixture import (BODY, CHEST, FOOT, FOOT2, HAND, HEAD, KNEE, KNEE2, SPOT, WAIST, Scene)

TRACKERS = (CHEST, WAIST, KNEE, FOOT, KNEE2, FOOT2)


def judge(scene, **kwargs):
    """The worn block, and each interruption as the driver page would list it."""
    section = dict(recording_offset_s=0., losses=[], timeline=[])
    length = scene.n * .1
    section['worn'] = wear.measure(scene.info, scene.arrays, length, **kwargs)
    section['losses'] = driver_log.losses(
        [dict(device=d, kind=state, t=round(t - 100, 3)) for t, d, state in scene.losses()], [], trace=True)
    for loss in section['losses']:
        loss['recording_s'] = loss['start_s']
    wear.mark(section, length)
    return section


def put_on(scene, start=60., step=12.):
    """Everything but the headset lies on the floor first. Returns when each tracker is picked up."""
    times = {name: start + i * step for i, name in enumerate((KNEE, FOOT, KNEE2, FOOT2, CHEST, WAIST))}
    for name, t in times.items():
        scene.off(name, 0, t)
    return times


def off(section, name):
    return [(start, end) for start, end, _ in wear.spans(section, name)]


def test_time_on_the_floor_before_a_session_is_found():
    scene = Scene(420)
    times = put_on(scene, 80, 15)
    section = judge(scene)
    for name, t in times.items():
        (start, end, when), = wear.spans(section, name)
        assert (start, when) == (0, 'before') and abs(end - t) <= 2
        assert wear.worn_seconds(section, name, 0, 420) == pytest.approx(420 - t, abs=2)
        assert section['worn']['devices'][name]['pose_s'] == pytest.approx(420 - t, abs=2)
    assert off(section, HEAD) == []


def test_time_on_the_floor_after_a_session_is_found():
    scene = Scene(420)
    for i, name in enumerate(TRACKERS):
        scene.off(name, 260 + 8 * i, 420)
    scene.dark(CHEST, 330, 350).dark(WAIST, 200, 206)
    section = judge(scene)
    for i, name in enumerate(TRACKERS):
        (start, end, when), = wear.spans(section, name)
        assert (end, when) == (420, 'after') and abs(start - 260 - 8 * i) <= 2
    chest, waist = (next(x for x in section['losses'] if x['device'] == name) for name in (CHEST, WAIST))
    assert chest['worn_s'] == 0 and 'worn_s' not in waist
    assert wear.counted(section) == [waist]


@pytest.mark.parametrize('length', [2, 9, 31, 90, 250])
@pytest.mark.parametrize('after', [0, .3, 1, 3, 10, 25])
@pytest.mark.parametrize('silent', [False, True])
def test_a_real_loss_right_after_putting_a_tracker_on_always_counts(length, after, silent):
    """The hardest case. The tracker lay on the floor for a minute, is strapped on, and goes dark at once."""
    for name in (FOOT, CHEST):
        scene = Scene(480)
        on = put_on(scene)[name] + 3  # carried for three seconds
        (scene.silent if silent else scene.dark)(name, on + after, on + after + length)
        section = judge(scene)
        (start, end), = off(section, name)  # the floor was found, so this is no empty test
        assert start == 0 and on - 5 <= end <= on
        loss, = (x for x in section['losses'] if x['device'] == name)
        assert loss['recording_s'] == pytest.approx(on + after, abs=.11)
        assert wear.counts(loss) and 'worn_s' not in loss and wear.counted(section) == [loss]
        assert verdicts.tracking(dict(section, timeline=timeline_of(scene))).rating != verdicts.GOOD


def timeline_of(scene):
    return [dict(device=d, kind=state, t=round(t - 100, 3)) for t, d, state in scene.losses()]


def put_on_dead(name):
    scene = Scene(600)
    put_on(scene, 200, 8)
    return judge(scene.silent(name, 150, 600))


@pytest.mark.parametrize('silent', [False, True])
def test_a_tracker_that_never_comes_back_after_it_was_put_on_counts(silent):
    scene = Scene(480)
    on = put_on(scene)[FOOT] + 3
    (scene.silent if silent else scene.dark)(FOOT, on + 1, 480)
    section = judge(scene)
    loss, = section['losses']
    assert loss['duration_s'] is None and wear.counts(loss)


@pytest.mark.parametrize('after', [0, 1, 6, 12])
@pytest.mark.parametrize('silent', [False, True])
def test_put_on_late_and_lost_for_good_at_once_counts(after, silent):
    """It lay there for most of the recording and was worn for seconds: too short for a joint, and yet it was worn."""
    scene = Scene(480)
    on = put_on(scene, 300, 8)[FOOT] + 3
    (scene.silent if silent else scene.dark)(FOOT, on + after, 480)
    section = judge(scene)
    loss, = section['losses']
    assert loss['duration_s'] is None and wear.counted(section) == [loss] and 'worn_s' not in loss


def spare(length=600):
    scene = Scene(length, names=(*BODY, HAND)).off(HAND, 0, length)
    scene.names[-1] = 'LHR-ABCDEF99'  # a tracker without a neighbour
    return scene


def test_a_spare_that_was_worn_for_a_moment_counts_then():
    """The minute it was picked up is less than a twentieth of the recording. What it lost in that minute counts."""
    scene = spare(1500)
    part, i = scene.cut(700, 760), scene.names.index('LHR-ABCDEF99')
    scene.motion[part, i] = scene.motion[part, 1]
    scene.dark('LHR-ABCDEF99', 720, 740).dark('LHR-ABCDEF99', 100, 130)
    section = judge(scene)
    assert off(section, 'LHR-ABCDEF99') == [(0, pytest.approx(700, abs=2)), (pytest.approx(760, abs=2), 1500)]
    assert [x['recording_s'] for x in wear.counted(section)] == [720]
    section = judge(scene, confirmed={'LHR-ABCDEF99'})
    assert off(section, 'LHR-ABCDEF99') == [] and len(wear.counted(section)) == 2


def test_a_spare_that_falls_silent_while_others_go_on_counts():
    scene = spare().dark('LHR-ABCDEF99', 380, 600).silent('LHR-ABCDEF99', 400, 600)
    section = judge(scene)
    assert off(section, 'LHR-ABCDEF99') == [(0, pytest.approx(400, abs=2))] and len(wear.counted(section)) == 1
    assert "can't tell whether it was worn after" in wear.part(section, section['losses'][0])


def test_a_wrong_position_after_a_loss_is_no_proof():
    """It comes back half a metre off for a while, as if it lay somewhere else. It moves, so it is worn."""
    scene = Scene(480)
    on = put_on(scene)[FOOT] + 3
    scene.dark(FOOT, on + 2, on + 30)
    scene.pos[scene.cut(on + 30, on + 75), scene.names.index(FOOT)] += (.5, .1, .3)
    scene.dark(FOOT, on + 75, on + 90)
    section = judge(scene)
    losses = [x for x in section['losses'] if x['device'] == FOOT]
    assert len(losses) == 2 and all('worn_s' not in x for x in losses)


def test_a_tracker_put_down_in_the_middle():
    scene = Scene(600).off(FOOT, 250, 360)
    scene.dark(FOOT, 120, 124).dark(FOOT, 290, 320).dark(FOOT, 400, 405)
    section = judge(scene)
    (start, end, when), = wear.spans(section, FOOT)
    assert when == 'between' and abs(start - 250) <= 2 and abs(end - 360) <= 2
    assert [x['recording_s'] for x in wear.counted(section)] == [120, 400]
    assert all(off(section, name) == [] for name in BODY if name != FOOT)  # its knee keeps counting
    assert wear.left_out(section, 600) == (f'{FOOT} was put down from 4:10 to 6:00. That time does not count for it. '
                                           'This leaves out 1 interruption, 30 seconds without tracking.')


def test_put_down_twice_within_seconds_is_one_time():
    scene = Scene(600).off(FOOT, 250, 300).off(FOOT, 312, 380, spot=(-1., .8, 1.))
    scene.dark(FOOT, 302, 310)
    section = judge(scene)
    (start, end, _), = wear.spans(section, FOOT)
    assert abs(start - 250) <= 2 and abs(end - 380) <= 2
    assert wear.counted(section) == []


@pytest.mark.parametrize('start, end, worn', [
    (99, 130, None), (99.5, 101, None), (98.5, 100.5, 0.), (97, 102, 0.), (90, 103, 3.), (90, 101, 0.), (20, 99, 0.),
    (100, 101, None), (100, 130, None), (199, 260, 0.), (199.5, 201.5, 0.), (150, 260, 50.), (150, None, 50.),
    (150, 200.0001, None)])
def test_the_limits_of_time_off_the_body(start, end, worn):
    """Lying from 0 to 100 and from 200 to 300. A second at the edge changes nothing."""
    rows = [dict(start_s=0., end_s=100., when='before'), dict(start_s=200., end_s=300., when='after')]
    loss = dict(device=FOOT, recording_s=start, start_s=start + 7, end_s=end and end + 7,
                duration_s=end and end - start)
    section = dict(worn=dict(devices={FOOT: dict(tracker=True, off=rows)}), losses=[loss])
    wear.mark(section, 300.)
    assert loss.get('worn_s') == (worn if worn is None else pytest.approx(worn, abs=.01))
    assert wear.counts(loss) == (worn != 0)
    # What is left out is said, and the timeline marks exactly those interruptions.
    for length in (300., None):
        said = wear.left_out(section, length)
        assert bool(said) == (worn is not None) and ('This leaves out 1 interruption' in said) == (worn == 0)
    replay = dict(section, recording_offset_s=-7., rejections=dict(groups=[]))
    events = list(timeline.problems(replay, 300.))
    wear.flag_events(replay, events)
    assert [event.get('not_worn', False) for event in events] == [worn == 0]


def test_worn_between_two_rests_counts():
    scene = Scene(600).off(FOOT, 150, 250).off(FOOT, 330, 430)
    scene.dark(FOOT, 270, 290)
    section = judge(scene)
    assert len(off(section, FOOT)) == 2
    loss, = section['losses']
    assert wear.counts(loss)


# The limits of the proof, one test for each. Beyond the limit, time counts.
@pytest.mark.parametrize('gyro, accel', [(.5, 0), (0, .03)])
def test_a_tracker_that_moves_gently_is_not_at_rest(gyro, accel):
    """Two minutes with a wrong position, and its motion sensor sways by one degree per second or a little more than
    the noise of a tracker on the floor."""
    scene = Scene(600, still=[(290, 430)]).rest(FOOT, 300, 420).dark(FOOT, 340, 350)
    part, i = scene.cut(300, 420), scene.names.index(FOOT)
    sway = np.sin(np.arange(part.stop - part.start) * .4)
    scene.pos[part, i] += (.5, .1, .3)
    scene.motion[part, i, 1] = 25 * (.05 + accel * sway) ** 2
    scene.motion[part, i, 2] = 25 * (2 + gyro * sway) ** 2
    section = judge(scene)
    assert off(section, FOOT) == [] and len(wear.counted(section)) == 1


def test_a_position_that_is_a_little_off_is_no_proof():
    """At rest for two minutes and ten centimetres from its joint: a strap that slipped, or a worse position."""
    scene = Scene(600, still=[(290, 430)]).rest(FOOT, 300, 420).dark(FOOT, 340, 350)
    scene.pos[scene.cut(300, 420), scene.names.index(FOOT)] += (.1, 0, 0)
    section = judge(scene)
    assert off(section, FOOT) == [] and len(wear.counted(section)) == 1


def test_a_rest_that_fits_its_joint_most_of_the_time_is_worn():
    """Its position jumps away for twenty seconds of those two minutes."""
    scene = Scene(600, still=[(290, 430)]).rest(FOOT, 300, 420).dark(FOOT, 380, 390)
    scene.pos[scene.cut(340, 360), scene.names.index(FOOT)] += (.5, .1, .3)
    section = judge(scene)
    assert off(section, FOOT) == [] and len(wear.counted(section)) == 1


def test_worn_for_a_moment_between_two_rests_counts():
    """Twenty seconds are too short to strap it on. But its joint fits, so it was on."""
    scene = Scene(600).off(FOOT, 200, 270).off(FOOT, 292, 370).dark(FOOT, 280, 284)
    section = judge(scene)
    assert len(off(section, FOOT)) == 2 and len(wear.counted(section)) == 1


def test_trackers_that_lie_there_for_less_than_a_minute_before_anybody_wears_one():
    scene = Scene(420)
    put_on(scene, 40, 2)
    section = judge(scene.dark(CHEST, 20, 30))
    assert off(section, CHEST) == [(0, pytest.approx(48, abs=2))] and wear.counted(section) == []


def test_a_controller_held_still_for_a_moment_counts():
    section = judge(Scene(600).off(HAND, 200, 220).dark(HAND, 205, 215))
    assert off(section, HAND) == [] and len(wear.counted(section)) == 1


def test_a_controller_that_is_used_between_two_short_rests_counts():
    section = judge(Scene(600).off(HAND, 200, 225).off(HAND, 237, 262).dark(HAND, 229, 233))
    assert off(section, HAND) == [] and len(wear.counted(section)) == 1


def test_a_controller_counts_while_nothing_else_moves():
    """Everybody holds still, or everything lies on a table: no sign that the controller alone was put down."""
    scene = Scene(600).off(HAND, 200, 300).dark(HAND, 230, 260)
    assert len(wear.counted(judge(scene))) == 0
    for name in BODY[1:]:
        scene.rest(name, 195, 305)
    section = judge(scene)
    assert off(section, HAND) == [] and len(wear.counted(section)) == 1


def test_lost_on_the_floor_and_found_when_picked_up_leaves_out_all_but_the_rest():
    scene = Scene(420)
    on = put_on(scene)[CHEST]
    scene.dark(CHEST, 40, on + 1)
    assert judge(scene)['losses'][0]['worn_s'] == 0  # a second of handling is not a loss of its own
    scene.dark(CHEST, 40, on + 60)
    loss, = judge(scene)['losses']
    assert loss['worn_s'] == pytest.approx(60, abs=2) and wear.counts(loss)
    assert loss['duration_s'] == pytest.approx(on + 20, abs=.2)
    assert verdicts.lasted(loss, None) == loss['worn_s']


def test_lost_while_worn_and_then_put_down():
    scene = Scene(420).off(FOOT, 200, 420).dark(FOOT, 150, 300)
    loss, = judge(scene)['losses']
    assert loss['worn_s'] == pytest.approx(50, abs=2)


@pytest.mark.parametrize('name', [FOOT, CHEST])
def test_sitting_or_lying_still_stays_worn(name):
    scene = Scene(900, still=[(300, 700)])
    scene.rest(name, 420, 445).dark(name, 430, 460)  # the longest rest measured on a worn tracker was 20 s
    section = judge(scene)
    assert all(off(section, d) == [] for d in BODY)
    assert wear.counts(section['losses'][0])


def test_asleep_with_every_sensor_at_rest_stays_worn():
    """The joints still fit, so nothing proves that the trackers are off."""
    scene = Scene(900)
    hold = scene.cut(300, 700)
    scene.pos[hold], scene.quat[hold] = scene.pos[hold.start], scene.quat[hold.start]
    for name in BODY:
        scene.rest(name, 300, 700)
    scene.dark(CHEST, 450, 520)
    section = judge(scene)
    assert all(off(section, d) == [] for d in BODY) and wear.counts(section['losses'][0])


def test_the_foot_stays_worn_while_its_knee_tracker_is_off():
    scene = Scene(600, still=[(290, 340)]).off(KNEE, 280, 400).rest(FOOT, 300, 340).dark(FOOT, 310, 330)
    section = judge(scene)
    assert len(off(section, KNEE)) == 1 and off(section, FOOT) == []
    assert wear.counts(section['losses'][0])


def test_several_trackers_that_fall_silent_at_once_still_count():
    """A receiver that stops takes its trackers with it. The wearer goes on dancing."""
    scene = Scene(600)
    for name in (CHEST, KNEE, FOOT2):
        scene.silent(name, 300, 600)
    section = judge(scene)
    assert all(off(section, d) == [] for d in BODY)
    assert len(wear.counted(section)) == 3


@pytest.mark.parametrize('names', [(HEAD, HAND, WAIST), (HEAD, HAND), (WAIST, FOOT, FOOT2, HEAD)])
def test_without_a_joint_nothing_is_left_out(names):
    scene = Scene(600, names=names)
    for name in names:
        if name not in (HEAD, HAND):
            scene.off(name, 0, 120).off(name, 400, 600).dark(name, 450, 470)
    section = judge(scene)
    assert all(off(section, name) == [] for name in names)
    assert not any('worn_s' in x for x in section['losses'])


def test_controllers_on_a_table():
    scene = Scene(600).off(HAND, 200, 260).dark(HAND, 220, 250).dark(HAND, 400, 410)
    section = judge(scene)
    assert off(section, HAND) == [(pytest.approx(200, abs=2), pytest.approx(260, abs=2))]
    assert [x['recording_s'] for x in wear.counted(section)] == [400]


@pytest.mark.parametrize('lead', [.5, 1.5, 1.9])
@pytest.mark.parametrize('name, back', [(HAND, None), (HAND, 570), (FOOT, 570)])
def test_lost_while_it_is_put_down_is_left_out_and_said(lead, name, back):
    """It goes dark in the hand, a moment before it lies there, and may never come back."""
    scene = Scene(600).off(name, 500, 600).dark(name, 500 - lead, back or 600)
    section = judge(scene)
    loss, = section['losses']
    assert loss['worn_s'] == 0 and (loss['duration_s'] is None) == (back is None)
    result = verdicts.tracking(dict(section, timeline=timeline_of(scene)), activity=dict(duration_s=600.))
    assert result.headline == 'No tracking interruptions while the trackers were worn.'
    assert name in result.left_out and 'This leaves out 1 interruption' in result.left_out


def test_a_tracker_that_is_never_seen_lying_there_counts():
    """It goes dark in the hand and stays dark. No position says that it is off the body."""
    scene = Scene(600).off(FOOT, 500, 600).dark(FOOT, 498.5, 600)
    section = judge(scene)
    assert off(section, FOOT) == [] and len(wear.counted(section)) == 1 and wear.left_out(section, 600) == ''


def test_a_spare_that_never_moved_and_a_confirmed_one():
    scene = Scene(400, names=(*BODY, HAND))
    scene.off(HAND, 0, 400)
    scene.names[-1] = 'LHR-ABCDEF99'  # a tracker, not a controller
    scene.dark('LHR-ABCDEF99', 100, 130)
    section = judge(scene)
    assert wear.spans(section, 'LHR-ABCDEF99') == [(0, 400, 'whole')] and wear.counted(section) == []
    assert wear.left_out(section, 400) == (
        'LHR-ABCDEF99 was at rest for the whole recording, so that is not counted. '
        'This leaves out 1 interruption, 30 seconds without tracking.')
    section = judge(scene, confirmed={'LHR-ABCDEF99'})
    assert wear.spans(section, 'LHR-ABCDEF99') == [] and len(wear.counted(section)) == 1


def test_a_recording_in_which_nobody_wore_anything_counts_everything():
    """Trackers left on a table to test the room. Then their losses are what the user wants to see."""
    scene = Scene(400, names=TRACKERS)
    for name in TRACKERS:
        scene.off(name, 0, 400)
    scene.dark(FOOT, 100, 130)
    section = judge(scene)
    assert all(off(section, name) == [] for name in TRACKERS) and len(wear.counted(section)) == 1


def test_trackers_side_by_side_that_happen_to_fit_a_joint():
    """On the floor in the very places they have when worn. Being at rest together proves no joint."""
    scene = Scene(420)
    at = scene.cut(200, 201).start
    knee, foot = scene.names.index(KNEE), scene.names.index(FOOT)
    for name in TRACKERS:
        if name not in (KNEE, FOOT):
            scene.off(name, 240, 420)
    for i, name in ((knee, KNEE), (foot, FOOT)):
        scene.off(name, 250, 300)
        part = scene.cut(310, 420)
        scene.pos[part, i], scene.quat[part, i] = scene.pos[at, i], scene.quat[at, i]
        scene.rest(name, 310, 420)
        scene.pos[scene.cut(300, 310), i] += (.4 * i, .2, 0)  # moved by hand, not worn
    scene.dark(FOOT, 350, 380)
    section = judge(scene)
    assert off(section, FOOT) == [(pytest.approx(250, abs=2), 420)]
    assert section['losses'][0]['worn_s'] == 0


def test_a_tracker_that_switches_off_on_the_floor():
    scene = Scene(600)
    for i, name in enumerate(TRACKERS):
        scene.off(name, 300 + 4 * i, 600)
    scene.silent(CHEST, 400, 600)
    section = judge(scene)
    assert off(section, CHEST)[0][1] == 600 and wear.counted(section) == []
    states = [*timeline_of(scene), dict(device=CHEST, kind='disconnected', t=430.)]
    assert verdicts.lasting_disconnects(dict(section, timeline=states), 600) == []
    states[-1] = dict(device=CHEST, kind='disconnected', t=250.)
    assert len(verdicts.lasting_disconnects(dict(section, timeline=states), 600)) == 1


def test_a_tracker_that_dies_on_the_floor_and_is_put_on_anyway_counts():
    """Put down for a while, it fell silent there and never came back. Nobody can tell when it was picked up."""
    scene = Scene(600).off(FOOT, 200, 300).silent(FOOT, 270, 600)
    section = judge(scene)
    assert off(section, FOOT) == [(pytest.approx(200, abs=2), pytest.approx(270, abs=2))]
    loss, = section['losses']
    assert loss['duration_s'] is None and wear.counts(loss)
    scene = put_on_dead(FOOT)  # and never worn alive: it has no joint, so all of its time counts
    assert off(scene, FOOT) == [] and len(wear.counted(scene)) == 1


@pytest.mark.parametrize('seconds', [.05, 3, 20, 61])
def test_short_recordings_and_empty_data(seconds):
    scene = Scene(seconds) if seconds > 1 else Scene(1)
    if seconds < 1:
        scene.n = 1
        for name in ('pos', 'quat', 'kind', 'motion'):
            setattr(scene, name, getattr(scene, name)[:1])
    block = wear.measure(scene.info, scene.arrays, seconds)
    assert not any(row['off'] for row in block['devices'].values())
    scene.kind[:] = 0
    scene.motion[:] = 0
    assert not any(row['off'] for row in wear.measure(scene.info, scene.arrays, seconds)['devices'].values())


@pytest.mark.parametrize('section', [None, {}, {'worn': None}, {'worn': {'devices': None}}, {'worn': {'devices': {FOOT: 3}}},
                                     {'worn': {'devices': {FOOT: {'off': [None, {'start_s': 'x', 'end_s': 3}]}}}}])
def test_a_report_without_worn_times_counts_everything(section):
    assert wear.spans(section, FOOT) == [] and wear.worn_seconds(section, FOOT, 10, 40) == 30
    assert wear.left_out(section, 600) == '' and wear.described(section, 600) == ''
    loss = dict(device=FOOT, duration_s=3.)
    assert wear.counted(dict(section or {}, losses=[loss])) == [loss]
    odd = dict(section or {}, losses=[None, 3, {}, dict(device=[], recording_s=2., worn_s=0.), dict(loss, recording_s='x')])
    assert wear.left_out(odd, 600) == wear.described(odd, 600) == '' and len(wear.counted(odd)) == 5
    odd = dict(odd, worn=dict(devices={FOOT: dict(tracker=True, off=[dict(start_s=0., end_s=60., when='before')])}))
    assert wear.described(odd, 600) == f'The first 60 seconds are not counted: {FOOT} was not worn yet.'


@pytest.mark.parametrize('block', [None, 3, {}, {'devices': None}, {'devices': {FOOT: None}}, {'devices': {FOOT: {'off': []}}},
                                   {'devices': {FOOT: {'off': [{'start_s': 200., 'end_s': 300., 'when': 'after'}]}}}])
def test_an_interruption_counts_when_the_time_it_was_left_out_for_is_gone(block):
    """A damaged report. Without the reason nothing may stay left out."""
    loss = dict(device=FOOT, recording_s=20., start_s=20., end_s=50., duration_s=30., worn_s=0.)
    states = [dict(device=FOOT, kind=kind, t=t) for kind, t in (('tracking', 0.), ('lost', 20.), ('tracking', 50.))]
    whole = {key: value for key, value in loss.items() if key != 'worn_s'}
    section = dict(recording_offset_s=0., timeline=states, losses=[loss])
    for damaged in (section, dict(section, worn=block)):
        assert wear.counted(damaged) == wear.interruptions(damaged) == [whole] and wear.lost_seconds(whole) == 30
        assert wear.left_out(damaged, 300.) == '' and isinstance(wear.described(damaged, 300.), str)
        result = verdicts.tracking(damaged, activity=dict(duration_s=300.))
        assert (result.rating, result.headline) == (verdicts.PROBLEM, f'{FOOT} lost tracking for 30 seconds.')


@pytest.mark.parametrize('when', [None, ['before'], {}, 3, 'soon'])
def test_an_unknown_kind_of_time_still_gets_its_sentence(when):
    rows = [dict(start_s=0., end_s=100., when=when)]
    section = dict(worn=dict(devices={FOOT: dict(tracker=True, off=rows)}),
                   losses=[dict(device=FOOT, recording_s=20., start_s=20., end_s=50., duration_s=30., worn_s=0.)])
    assert wear.described(section, 300.).startswith(f'{FOOT} was put down from 0:00 to 1:40.')
    assert wear.left_out(section, 300.).endswith('This leaves out 1 interruption, 30 seconds without tracking.')


def sentence(ends, *, when='before', length=1200, devices=TRACKERS, extra=(), gone=(0,), lost=()):
    """gone: trackers with an interruption on the floor. lost: (device, start, end) of others that count."""
    rows = {name: dict(tracker=True, off=[dict(start_s=0. if when == 'before' else end, when=when,
                                               end_s=end if when == 'before' else float(length))] if end else [])
            for name, end in zip(devices, ends)}
    rows |= {name: dict(tracker=False, off=[]) for name in extra}
    section = dict(worn=dict(devices=rows), losses=[
        dict(device=devices[i], recording_s=20. if when == 'before' else 1190., duration_s=4.5, worn_s=0.) for i in gone])
    section['losses'] += [dict(device=device, recording_s=a, duration_s=b - a) for device, a, b in lost]
    return wear.left_out(section, length), wear.described(section, length)


def test_the_sentences():
    """The time is the one in which all of them lay there, to the second."""
    left = ' This leaves out 1 interruption, 4 seconds without tracking.'
    text, everything = sentence([350, 355, 360, 362, 340, 370], extra=(HEAD, HAND))
    assert everything == 'The first 5:40 minutes are not counted: the trackers were not worn yet.'
    assert text == everything + left  # all of them lay there, also if only one of them lost tracking
    text, everything = sentence([350, 0, 360, 362, 340, 370])  # all five of them, also if one of them lost tracking
    assert text == everything + left and everything == (
        'The first 5:40 minutes are not counted: 5 trackers were not worn yet.')
    assert sentence([350, 0, 0, 0, 0, 0])[0] == (
        f'The first 5:50 minutes are not counted: {CHEST} was not worn yet.' + left)
    assert sentence([40, 44, 50, 41, 41, 41])[1] == 'The first 40 seconds are not counted: the trackers were not worn yet.'
    assert sentence([217, 224, 422, 449, 476, 507])[1] == (
        'Time before a tracker was put on is not counted: up to 3:37 for the first one, up to 8:27 for the last.')
    hands = {name: dict(tracker=False, off=[dict(start_s=60., end_s=150., when='between')]) for name in (HAND, FOOT)}
    assert wear.described(dict(worn=dict(devices=hands)), 600) == (
        '2 devices were put down for a while. That time does not count for them.')
    hands = {HAND: dict(tracker=False, off=[dict(start_s=0., end_s=44., when='before')])}
    assert wear.described(dict(worn=dict(devices=hands)), 600) == (
        f'{HAND} was put down from 0:00 to 0:44. That time does not count for it.')
    assert wear.described(dict(worn=dict(devices=hands)), 600, {HAND: 'your left controller'}.get).startswith(
        'Your left controller was put down')
    assert sentence([720, 722, 725, 726, 730, 731], when='after')[1] == (
        'The last 7:49 minutes are not counted: the trackers were no longer worn.')
    assert sentence([600, 722, 725, 726, 730, 731], when='after')[1] == (
        'Time after a tracker was taken off is not counted: from 10:00 for the first one, from 12:11 for the last.')


def test_the_first_and_the_last_are_those_of_all_trackers():
    """Two of the five lost tracking on the floor. The times are still the first and the last of all five."""
    text, everything = sentence([160, 80, 200, 220, 240, 0], gone=(0, 4))
    assert everything == (
        'Time before a tracker was put on is not counted: up to 1:20 for the first one, up to 4:00 for the last.')
    assert text == everything + ' This leaves out 2 interruptions, 9 seconds without tracking.'
    text, everything = sentence([1000, 900, 1010, 0, 0, 0], when='after', gone=(2,))
    assert text.startswith(everything) and everything == (
        'Time after a tracker was taken off is not counted: from 15:00 for the first one, from 16:50 for the last.')


@pytest.mark.parametrize('lost', [(HEAD, 120, 140), (HAND, 345, 380), (HEAD, 100, 700)])
def test_a_named_time_in_which_something_else_counts_says_whose_time_it_is(lost):
    """The headset is worn while the trackers still lie there. What it loses then counts."""
    left = ' This leaves out 1 interruption, 4 seconds without tracking.'
    text, everything = sentence([350, 355, 360, 362, 340, 370], lost=[lost])
    assert everything == 'The trackers do not count for the first 5:40 minutes: they were not worn yet.'
    assert text == everything + left
    assert sentence([350, 0, 0, 0, 0, 0], lost=[lost])[1] == (
        f'{CHEST} does not count for the first 5:50 minutes: it was not worn yet.')
    assert sentence([350, 0, 360, 362, 340, 370], lost=[lost])[1] == (
        '5 trackers do not count for the first 5:40 minutes: they were not worn yet.')
    assert sentence([720, 722, 725, 726, 730, 731], when='after', lost=[(HEAD, 1000, 1030)])[1] == (
        'The trackers do not count for the last 7:49 minutes: they were no longer worn.')
    assert sentence([720, 722, 725, 726, 730, 731], when='after', lost=[(HEAD, 300, 330)])[1] == (
        'The last 7:49 minutes are not counted: the trackers were no longer worn.')


@pytest.mark.parametrize('lost', [(KNEE2, 341, 344), (KNEE2, 300, 344), (CHEST, 351, 500)])
def test_a_tracker_that_loses_tracking_while_others_are_still_put_on(lost):
    """It was worn already. So no sentence may leave out the time up to when most of them were."""
    assert sentence([350, 355, 360, 362, 340, 370], lost=[lost])[1] == (
        'Time before a tracker was put on is not counted: up to 5:40 for the first one, up to 6:10 for the last.')


def test_a_named_time_never_reaches_into_what_counts():
    """Put on at 5:45. A rounded "first 6 minutes" would leave out what it lost at 5:50, and that counts."""
    assert sentence([345, 0, 0, 0, 0, 0], lost=[(CHEST, 350, 353)])[1] == (
        f'The first 5:45 minutes are not counted: {CHEST} was not worn yet.')
    assert sentence([360, 0, 0, 0, 0, 0], lost=[(CHEST, 300, 500)])[1] == (  # what it lost on the floor does not count
        f'The first 6 minutes are not counted: {CHEST} was not worn yet.')
    assert sentence([735.4, 0, 0, 0, 0, 0], when='after', lost=[(CHEST, 725, 728)])[1] == (
        f'The last 7:44 minutes are not counted: {CHEST} was no longer worn.')
    assert sentence([89.9, 0, 0, 0, 0, 0])[1] == f'The first 89 seconds are not counted: {CHEST} was not worn yet.'


@pytest.mark.parametrize('what', ['jump', 'freeze', 'disconnect'])
def test_a_jump_a_freeze_or_a_disconnect_counts_like_an_interruption(what):
    """The headline can name one of the headset at 2:00. Then the first minutes are not left out for everything."""
    def told(at, device=HEAD):
        rows = {CHEST: dict(tracker=True, off=[dict(start_s=0., end_s=231., when='before')])}
        moved = dict(jumps=0, large_jumps=0, freezes=0, largest_jumps=[], longest_freezes=[], path=[], path_jump_s=0.)
        states = [dict(device=name, kind='tracking', t=0.) for name in (HEAD, CHEST)]
        if what == 'jump':
            moved |= dict(jumps=1, large_jumps=1, largest_jumps=[dict(recording_s=at, distance_m=.3)])
        elif what == 'freeze':
            moved |= dict(freezes=1, longest_freezes=[dict(recording_s=at, duration_s=2.)])
        else:
            states += [dict(device=device, kind=kind, t=t) for kind, t in (('disconnected', at), ('tracking', at + 5))]
        section = dict(recording_offset_s=0., worn=dict(devices=rows), losses=[], timeline=states,
                       jumps=dict(devices={device: moved} if what != 'disconnect' else {}))
        return wear.described(section, 600.)

    assert told(120.) == f'{CHEST} does not count for the first 3:51 minutes: it was not worn yet.'
    # Right after it was put on, or later: outside the time that the sentence names.
    for at, device in ((232.4, CHEST), (231.6, CHEST), (300., HEAD)):
        assert told(at, device) == f'The first 3:51 minutes are not counted: {CHEST} was not worn yet.'


def test_the_driver_page_lists_what_was_left_out(tmp_path):
    scene = Scene(420)
    put_on(scene, 80, 15)
    scene.dark(CHEST, 30, 60).dark(CHEST, 300, 303)
    events = tmp_path / 'stdout.jsonl'
    events.write_text('')
    path = driver_log.run(scene.cache(tmp_path / 'cache.npz'), tmp_path, 'synthetic', stdout=events)
    section = json.loads(path.read_bytes())['replay']
    assert [x.get('worn_s') for x in section['losses']] == [0, None]
    result = verdicts.tracking(section, activity=dict(duration_s=420., clips=[]))
    assert result.headline == f'{CHEST} lost tracking for 3 seconds.' and result.rating == verdicts.PROBLEM
    assert result.left_out == (
        'Time before a tracker was put on is not counted: up to 1:20 for the first one, up to 2:35 for the last. '
        'This leaves out 1 interruption, 30 seconds without tracking.')
    page = (tmp_path / 'driver_log.html').read_text(encoding='utf-8')
    assert 'id="worn"' in page and 'No, not worn' in page and '>Counted</th>' in page
    assert page.count('0:00 to ') >= 6  # every tracker, also those that lost nothing


def test_everything_left_out_reads_as_good_and_says_so(tmp_path):
    scene = Scene(420)
    put_on(scene, 80, 15)
    scene.dark(CHEST, 30, 60)
    events = tmp_path / 'stdout.jsonl'
    events.write_text('')
    path = driver_log.run(scene.cache(tmp_path / 'cache.npz'), tmp_path, 'synthetic', stdout=events)
    result = verdicts.tracking(json.loads(path.read_bytes())['replay'], activity=dict(duration_s=420.))
    assert (result.rating, result.headline) == (
        verdicts.GOOD, 'No tracking interruptions while the trackers were worn.')
    assert 'This leaves out 1 interruption' in result.left_out


def test_a_short_session_after_a_long_time_on_the_floor_finds_its_joints():
    """Moved about on the floor and strapped on: that handling must not make a joint look like a wrong one."""
    scene = Scene(400)
    for name, t in put_on(scene, 180, 12).items():
        for at in (60, 100, 140):  # picked up and put aside for a few seconds
            part = scene.cut(at, at + 9)
            i = scene.names.index(name)
            scene.pos[part, i] += np.linspace(0, .5, part.stop - part.start)[:, None]
            scene.motion[part, i, 1:] *= np.random.default_rng(3).uniform(2, 60, (part.stop - part.start, 1))
        scene.dark(name, t + 6, t + 25)
    section = judge(scene)
    for name in TRACKERS:
        (start, end, when), = wear.spans(section, name)
        assert start == 0 and when == 'before' and end >= 170
    assert len(wear.counted(section)) == 6


def test_worn_beside_a_tracker_that_is_not_on_yet_counts():
    """A knee tracker is on. Its foot tracker still lies there, so their joint does not fit."""
    scene = Scene(600)
    for name in TRACKERS:
        scene.off(name, 0, 100 if name != FOOT else 260)
    scene.rest(KNEE, 180, 215).dark(KNEE, 110, 170)
    section = judge(scene)
    assert off(section, KNEE) == [(0, pytest.approx(100, abs=2))]
    assert [x['device'] for x in wear.counted(section)] == [KNEE]
