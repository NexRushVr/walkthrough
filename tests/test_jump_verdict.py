"""What a report says about jumps and freezes, and which headline comes first. Finding them: test_jumps.py."""

from dataclasses import replace
import json
import re

import pytest

from walkthrough import driver_log, driver_sidecar, findings, jump_verdict, jumps, timeline, verdicts as v, wear

FOOT, HAND, WAIST = 'LHR-ABCDEF01', 'LHR-ABCDEF02', 'LHR-ABCDEF03'
BODY = dict(devices={FOOT: dict(confirmed_role='left foot'), HAND: dict(guess='right hand', confidence=.6),
                     WAIST: dict(confirmed_role='waist')})


def row(sizes=(), freezes=()):
    """sizes: (time, metres). freezes: (time, seconds) or (time, seconds, share of the usual light)."""
    largest = sorted(sizes, key=lambda jump: -jump[1])
    longest = sorted(freezes, key=lambda freeze: -freeze[1])
    return dict(jumps=len(sizes), large_jumps=sum(jumps.large(size) for _, size in sizes),
                largest_jumps=[dict(recording_s=t, distance_m=size) for t, size in largest[:jumps.LISTED]],
                freezes=len(freezes), longest_freezes=[
                    dict(zip(('recording_s', 'duration_s', 'light_share'), freeze)) for freeze in longest],
                path=[[-.02, -.01, 0.], [-.01, 0., 0.], [0., .2, .05], [.02, .24, .05], [.5, .3, .1]] if sizes else [],
                path_jump_s=.02)


ELEVEN = [(12. * i, .06) for i in range(1, 11)] + [(192.4, .243)]


def session(found, *lost, duration=300., also=(), radio=None, live=None):
    """A driver report and its timeline. lost: (device, start, seconds or None)."""
    states = [(0, device, 'tracking') for device in (FOOT, HAND, WAIST)] + list(also)
    for device, start, seconds in lost:
        states.append((start, device, 'lost'))
        if seconds is not None:
            states.append((start + seconds, device, 'tracking'))
    section = dict(driver_log.breakdown([], sorted(states)), recording_offset_s=0.)
    if found is not None:
        section['jumps'] = dict(jump_m=.05, devices=found)
    if radio:
        section['radio_link'] = [dict(device=radio, events=12, events_after_gap=11, before_pct=60., rest_pct=8., missing_pct=11.)]
    events = [*timeline.problems(section, duration), *jumps.events(section)]
    activity = dict(duration_s=duration, clips=timeline.suggestions(events, duration), devices={})
    driver = dict(replay=section, current=None, previous=None)
    if live is not None:
        driver['while_recording'] = live
    return driver, activity


def overview(found, *lost, body=BODY, **options):
    driver, activity = session(found, *lost, **options)
    return v.overview(body, driver, activity, None)


def recorded(*sizes, offset=0., device=FOOT):
    """The live driver log's section with these jumps: (time in the log, metres)."""
    kept = dict(pose_rows=1, tracking_s=300., coasting_s=0., coasting_episodes=0, longest_coasting_s=0., lost_s=0.,
                  lost_episodes=0, starting_s=0., off_s=0., unknown_s=0., jumps=len(sizes),
                  largest_jump_m=max((size for _, size in sizes), default=None), longest_coasting=[], longest_lost=[],
                  largest_jumps=[dict(t=t, distance_m=size) for t, size in sizes])
    live = dict(span_s=300., recording_offset_s=offset, uncovered_s=0., complete=True, pose_rows=1, room={}, devices={device: kept})
    assert driver_sidecar.usable(live)
    return live


def test_the_headline_names_the_tracker_the_count_the_size_and_the_time():
    result = overview({FOOT: row(ELEVEN)})
    assert result.headline == 'Your left foot jumped 11 times in the replay, by up to 24 cm. The worst was at 3:12.'
    assert result.kind == 'jump' and result.device == FOOT and result.moment == 192.4
    assert result.facts == (('Time in recording', '3:12.40'), ('Largest jump', '24 cm'), ('Jumps of 5 cm or more', '11'))
    assert result.placement == 'Confirmed left foot' and result.clip == 1 and not result.also
    assert 'The replay cannot tell what caused it' in result.meaning
    assert 'The tracker appeared to jump to a spot its movement could not explain.' in result.meaning


def test_a_single_jump():
    result = overview({FOOT: row([(192.4, .243)])})
    assert result.headline == 'Your left foot jumped by 24 cm at 3:12 in the replay.'
    assert result.rating == v.CHECK
    assert overview({FOOT: row([(192.4, .243), (20., .15)])}).rating == v.PROBLEM  # again and again is a problem
    assert overview({FOOT: row([(192.4, .243), (20., .07)])}).rating == v.CHECK


def test_a_guessed_placement_is_not_called_yours():
    result = overview({HAND: row([(192.4, .243)])})
    assert result.headline == f'{HAND} jumped by 24 cm at 3:12 in the replay.'
    assert result.placement == 'Possibly your right hand'


def test_small_jumps_stay_under_details():
    found = {FOOT: row([(20., .144), (40., .06)])}
    result = overview(found)
    assert result.rating == v.GOOD and result.headline == 'No tracking interruptions were detected.'
    assert result.meaning.endswith('No tracker jumped by 15 cm or more in the replay.')
    driver, _ = session(found)
    (device, text, test, target), = jump_verdict.findings(driver['replay'])
    assert text == 'It jumped 2 times in the replay, by up to 14 cm. The worst was at 0:20.'
    assert device == FOOT and 'Nothing to do' in test and target == 'driver_log.html#replay-jumps-0'


def test_a_report_without_the_measurement_claims_nothing():
    result = overview(None)
    assert result.rating == v.GOOD and 'jump' not in result.meaning
    assert not list(jump_verdict.findings(session(None)[0]['replay'])) and jump_verdict.render({}) == ''


def test_a_freeze_just_before_a_jump_is_said_with_it():
    found = row([(192.4, .243), (20., .16)], [(190.8, 1.4), (60., 1.9)])
    result = overview({FOOT: found})
    assert result.line == ('Just before the worst one, it froze for 1.4 seconds: the driver used no light for its '
                           'position and held it still.')
    assert result.line in result.meaning
    alone = overview({FOOT: row([(192.4, .243)], [(190.8, 1.4)])})
    assert alone.line == ('Just before that, it froze for 1.4 seconds: the driver used no light for its position and '
                          'held it still.')
    # A page that shows the largest jump alone does not call it the worst one.
    assert jump_verdict.before(found) == alone.line and jump_verdict.before(row(ELEVEN)) == ''


@pytest.mark.parametrize('sizes', [[(192.4, .243)], []])
@pytest.mark.parametrize('light,little', [((), False), ((1.,), False), ((.21,), False), ((.19,), True), ((0.,), True)])
def test_only_little_recorded_light_points_at_something_in_the_way(sizes, light, little):
    """A driver that uses no light is not a view that was blocked: often the recording is full of light then."""
    found = {FOOT: row(sizes, [(190.8, 1.4, *light), (60., 1.2, 0.)])}
    result = overview(found)
    assert (result.attempt == jump_verdict.LOOK) == little and ('between' in result.attempt) == little
    assert ('does have light' in result.meaning) == (bool(light) and not little)
    if not little:
        assert result.attempt == (jump_verdict.REPEAT if sizes else jump_verdict.REPEAT_FREEZE)
    (_, _, details, _), = jump_verdict.findings(session(found)[0]['replay'])
    assert details == result.attempt  # Home and Details give the same advice
    assert 'fresh light' not in result.meaning + result.line + jump_verdict.render(session(found)[0]['replay'])


def test_a_jump_without_a_stand_still_hints_at_nothing_in_the_way():
    found = {FOOT: row([(192.4, .243), (20., .16)], [(60., 1.9, 0.)])}
    (_, _, details, _), = jump_verdict.findings(session(found)[0]['replay'])
    assert details == overview(found).attempt == jump_verdict.REPEAT
    slipping = session(found, radio=FOOT)[0]['replay']
    assert next(jump_verdict.findings(slipping))[2] == overview(found, radio=FOOT).attempt == jump_verdict.radio_link.ADVICE


@pytest.mark.parametrize('start,said', [(192.4 - 1.4 - .49, True), (192.4 - 1.4 - .51, False), (192.5, False)])
def test_only_a_freeze_that_ends_at_the_jump_belongs_to_it(start, said):
    result = overview({FOOT: row([(192.4, .243)], [(round(start, 3), 1.4)])})
    assert bool(result.line) == said


def test_a_freeze_alone_has_its_own_headline():
    result = overview({FOOT: row([(20., .06)], [(192.4, 1.8), (60., .7), (80., .6)])})
    assert result.headline == 'Your left foot froze 3 times in the replay, for up to 1.8 seconds. The longest was at 3:12.'
    assert result.kind == 'freeze' and result.rating == v.PROBLEM and result.moment == 192.4 and result.clip
    one = overview({FOOT: row([], [(192.4, 1.8)])})
    assert one.headline == 'Your left foot froze for 1.8 seconds at 3:12 in the replay.' and one.rating == v.CHECK


# The order of headlines. Each pair is (what else is there, what leads).
JUMP, FREEZE = {FOOT: row([(192.4, .243)])}, {FOOT: row([], [(192.4, 1.8)])}


@pytest.mark.parametrize('found', [JUMP, FREEZE])
@pytest.mark.parametrize('seconds,leads', [(.99, False), (1., True), (4., True), (None, True)])
def test_lost_for_a_second_goes_before_a_jump_or_freeze(found, seconds, leads):
    result = overview(found, (HAND, 60., seconds))
    assert (result.kind == '') == leads
    if leads:
        assert 'lost tracking' in result.headline
        assert result.also.startswith('Your left foot also ') and result.second == (FOOT, 192.4)
    else:
        assert result.headline.startswith('Your left foot ') and result.also == 'There was also a tracking interruption of 990 milliseconds.'
        assert not result.second


def test_short_interruptions_come_after_a_jump_even_when_they_repeat():
    result = overview(JUMP, (HAND, 60., .2), (HAND, 70., .3))
    assert result.kind == 'jump' and result.also == 'There were also 2 short tracking interruptions, 500 milliseconds in all.'
    assert result.rating == v.PROBLEM  # what the interruptions alone would have been


def worn_from(driver, **trackers):
    """These trackers lay there from the start until this time."""
    names = dict(foot=FOOT, hand=HAND, waist=WAIST)
    driver['replay']['worn'] = dict(duration_s=300., devices={
        names[name]: dict(tracker=True, off=[dict(start_s=0., end_s=end, when='before')]) for name, end in trackers.items()})
    return driver


@pytest.mark.parametrize('found,at', [(row([(192.4, .243)]), 192.4), (row([], [(190.5, 2.)]), 190.5)])
def test_a_jump_right_after_a_tracker_was_put_on_says_so(found, at):
    """In the words that an interruption at the same time gets."""
    for worn, note in ((dict(foot=at - 1), v.LAY_THERE), (dict(foot=at - 30, waist=at + 40), v.PUTTING_ON), (dict(foot=at - 30), '')):
        driver, activity = session({FOOT: found})
        jump = v.overview(BODY, worn_from(driver, **worn), activity, None)
        driver, activity = session(None, (FOOT, at, .5))
        lost = v.overview(BODY, worn_from(driver, **worn), activity, None)
        assert jump.kind and not lost.kind and jump.line == lost.line == note
        assert jump.meaning.endswith(note or jump_verdict.UNKNOWN_CAUSE) and note in lost.meaning


def test_a_jump_right_after_putting_on_says_so_as_the_second_finding_too():
    driver, activity = session(JUMP, (HAND, 60., 4.))
    result = v.overview(BODY, worn_from(driver, foot=191.4), activity, None)
    assert result.also == f'Your left foot also jumped by 24 cm at 3:12 in the replay. {v.LAY_THERE}'
    assert result.behind.line == v.LAY_THERE


def test_a_longer_interruption_while_trackers_were_put_on_is_not_dropped():
    """The first look names the longest one. The report leads with a shorter, later one: it says where the other went."""
    driver, activity = session(JUMP, (HAND, 20., 22.2), (WAIST, 100., 3.3))
    result = v.overview(BODY, worn_from(driver, foot=60.), activity, None)
    assert result.device == WAIST and result.moment == 100.
    assert result.also == (f'Your left foot also jumped by 24 cm at 3:12 in the replay. A longer interruption, 22.2 seconds on {HAND} '
                           'at 0:20, came while trackers were being put on.')
    assert result.second == (FOOT, 192.4)
    for losses in (((HAND, 20., 22.2),), ((HAND, 20., 3.4), (WAIST, 100., 3.3)), ((HAND, 20., 2.), (WAIST, 100., 3.3))):
        driver, activity = session(None, *losses)  # it leads itself, as long as the other one, or shorter
        assert v.overview(BODY, worn_from(driver, foot=60.), activity, None).also == ''
    driver, activity = session(None, (HAND, 20., 22.237), (WAIST, 100., 3.3))
    lost = wear.counted(worn_from(driver, foot=60.)['replay'])
    assert v.passed_over(lost, driver['replay'], 300.) == 'A longer interruption, 22.24 seconds, came while trackers were being put on.'


def test_a_freeze_before_the_jump_and_the_note_share_the_line():
    driver, activity = session({FOOT: row([(192.4, .243)], [(190., 2.3)])})
    line = v.overview(BODY, worn_from(driver, foot=189.), activity, None).line
    assert line.startswith('Just before that, it froze for 2.3 seconds:') and line.endswith(f' {v.LAY_THERE}')


def test_the_order_of_a_jump_and_a_freeze():
    result = overview({HAND: row([], [(20., 5.)]), FOOT: row([(192.4, .16)])})
    assert result.kind == 'jump' and result.device == FOOT


def test_a_disconnect_goes_first_and_a_silent_spare_does_not():
    result = overview(JUMP, also=[(100., HAND, 'disconnected')])
    assert result.headline == f'{HAND} disconnected at 1:40 and did not come back.' and 'also jumped' in result.also
    assert result.rating == v.CHECK
    again = overview({FOOT: row([(192.4, .243), (20., .2)])}, also=[(100., HAND, 'disconnected')])
    assert again.rating == v.PROBLEM and again.headline == result.headline
    spare = overview(JUMP, also=[(1., 'LHR-ABCDEF09', 'acquiring')])
    assert spare.kind == 'jump' and spare.also == 'LHR-ABCDEF09 never started tracking.'


@pytest.mark.parametrize('events,leads,lasted', [
    ([(100., 'disconnected'), (100.9, 'tracking')], False, 'had no tracking for 900 milliseconds'),
    ([(100., 'disconnected'), (101., 'tracking')], True, 'had no tracking for 1 second'),
    ([(100., 'disconnected')], True, 'did not come back')])
def test_only_a_device_that_stayed_away_goes_before_a_jump(events, leads, lasted):
    result = overview(JUMP, also=[(t, HAND, kind) for t, kind in events])
    assert result.kind == ('disconnect' if leads else 'jump')
    assert f'{HAND} disconnected at 1:40 and {lasted}.' == (result.headline if leads else result.also)


def test_switching_off_at_the_end_is_normal_also_when_it_is_reported_twice():
    twice = [(299.6, HAND, 'disconnected'), (299.7, HAND, 'disconnected')]
    assert not overview(JUMP, also=twice).also and overview({}, also=twice).rating == v.GOOD
    # It came back in between, so the first one was no switching off.
    assert 'no tracking for 200 milliseconds' in overview({}, also=[twice[0], (299.8, HAND, 'tracking')]).headline


AWAY = [(100., HAND, 'disconnected'), (220., HAND, 'tracking')]
GONE = f'{HAND} disconnected at 1:40 and had no tracking for 120 seconds.'


def test_a_long_disconnect_goes_first_also_beside_short_interruptions():
    result = overview(JUMP, (FOOT, 60., .2), also=AWAY)
    assert result.headline == GONE and result.rating == v.CHECK
    assert result.also == ('Your left foot also jumped by 24 cm at 3:12 in the replay. '
                           'There was also a tracking interruption of 200 milliseconds.')
    assert result.second == (FOOT, 192.4) and not result.warning and result.device == HAND
    assert result.facts == (('Disconnected at', '1:40.00'), ('Time without tracking', '120 seconds'), ('Tracking interruptions', '1'))
    # The same order without a jump, and the rating of what comes second still counts.
    result = overview({}, (FOOT, 60., .2), (FOOT, 70., .3), also=AWAY)
    assert result.headline == GONE and result.rating == v.PROBLEM
    assert result.also == 'There were also 2 short tracking interruptions, 500 milliseconds in all.' and not result.second
    # A long interruption still goes before it, and a short disconnect stays behind the jump.
    assert 'lost tracking for 4 seconds' in overview(JUMP, (FOOT, 60., 4.), also=AWAY).headline
    short = overview(JUMP, (FOOT, 60., .2), also=[(100., HAND, 'disconnected'), (100.5, HAND, 'tracking')])
    assert short.kind == 'jump' and short.warning == f'{HAND} disconnected at 1:40 and had no tracking for 500 milliseconds.'
    # An older report has no jumps. Its answer stays as it was.
    assert 'lost tracking' in overview(None, (FOOT, 60., .2), also=AWAY).headline


def test_the_device_that_stayed_away_is_named_not_the_first_that_dropped_out():
    dropped = [(50., WAIST, 'disconnected'), (50.4, WAIST, 'tracking')]
    result = overview(JUMP, also=[*dropped, *AWAY])
    assert result.headline == GONE and result.also.startswith('Your left foot also')
    beside = overview(JUMP, (FOOT, 60., .2), also=[*dropped, *AWAY])
    assert beside.headline == GONE and not beside.warning  # the longest of them, so the short one is not named
    # A name in the headline is not said again below it.
    mine = overview(JUMP, also=[(100., WAIST, 'disconnected'), (120., WAIST, 'tracking')])
    assert mine.headline == 'Your waist tracker disconnected at 1:40 and had no tracking for 20 seconds.' and not mine.warning


# A tracker that is gone for good.
KNEE, CHEST = 'LHR-ABCDEF04', 'LHR-ABCDEF05'
CREW = dict(devices={**BODY['devices'], KNEE: dict(confirmed_role='right knee'), CHEST: dict(guess='chest')})
ON = [(0., KNEE, 'tracking'), (0., CHEST, 'tracking')]
LEFT_AT_160 = [*ON, (160., WAIST, 'disconnected'), (160.4, KNEE, 'disconnected'), (161.9, CHEST, 'disconnected')]
THREE = '3 trackers disconnected at 2:40 and did not come back: your waist, right knee and LHR-ABCDEF05.'


def test_trackers_that_left_together_for_good_go_before_a_shorter_interruption():
    result = overview({}, (HAND, 60., 33.84), (FOOT, 20., .2), body=CREW, also=LEFT_AT_160)
    assert result.headline == THREE and result.kind == 'disconnect' and result.devices == (WAIST, KNEE, CHEST)
    assert result.also == 'There were also 2 tracking interruptions, the longest 33.84 seconds.' and result.rating == v.PROBLEM
    assert dict(result.facts)['Time without tracking'] == 'Until the end' and f'These are {WAIST}, {KNEE} and {CHEST}.' in result.meaning
    # It has a mark on the timeline, and the button beside the headline goes there.
    driver, activity = session({}, (HAND, 60., 33.84), also=LEFT_AT_160)
    mark = activity['clips'][result.clip - 1]
    assert result.moment == 160. and [e['device'] for e in mark['evidence']] == [WAIST, KNEE, CHEST]
    assert v.checks(CREW, {}, {}, {}, driver, activity, None, {}, paired=False)['Timeline'].headline == '2 clips to review. See 2:40.'
    from walkthrough.timeline_page import evidence
    assert evidence(mark['evidence'][0]) == f'{WAIST} at 2:40.00, disconnected (did not come back)'
    # Without the jumps of an older report too.
    assert overview(None, (HAND, 60., 33.84), body=CREW, also=LEFT_AT_160).headline == THREE


def test_a_longer_interruption_and_the_end_of_a_session_keep_their_place():
    longer = overview({}, (HAND, 1., 141.), body=CREW, also=LEFT_AT_160)  # missed for longer than the 140 s after 2:40
    assert longer.headline == f'{HAND} lost tracking for 141 seconds.' and longer.warning == (
        f'3 trackers disconnected at 2:40 and did not come back: your waist ({WAIST}), right knee ({KNEE}) and {CHEST}.')
    # Most trackers are off at the end: the player was switching them off.
    ending = [*LEFT_AT_160, (200., FOOT, 'disconnected')]
    assert overview({}, (HAND, 60., 4.), body=CREW, also=ending).headline == f'{HAND} lost tracking for 4 seconds.'
    assert overview({}, body=CREW, also=ending).headline == THREE  # with nothing else to say
    # One that came back does not go before an interruption of a second.
    assert overview({}, (FOOT, 60., 4.), body=CREW, also=AWAY).headline == 'Your left foot lost tracking for 4 seconds.'


def test_several_that_came_back_and_more_than_three():
    together = [(100., WAIST, 'disconnected'), (100.5, FOOT, 'disconnected'), (103., WAIST, 'tracking'), (104.7, FOOT, 'tracking')]
    assert overview({}, also=together).headline == (
        '2 trackers disconnected at 1:40 and had no tracking for up to 4.2 seconds: your waist and left foot.')
    apart = [(100., WAIST, 'disconnected'), (103., FOOT, 'disconnected')]
    assert overview({}, also=apart).headline == 'Your waist tracker disconnected at 1:40 and did not come back.'
    many = [(100. + i / 10, name, 'disconnected') for i, name in enumerate((HAND, CHEST, FOOT, WAIST, KNEE))]
    assert overview({}, body=CREW, also=[*ON, *many]).headline == (
        '5 trackers disconnected at 1:40 and did not come back: your left foot, waist, right knee and 2 more.')
    held = dict(CREW, devices={**CREW['devices'], HAND: dict(confirmed_role='right hand', hardware_class='controller')})
    assert overview({}, body=held, also=[*ON, *many]).headline.startswith('5 devices disconnected')


def test_nothing_is_said_when_the_replay_cannot_be_judged():
    driver, activity = session(JUMP)
    driver['replay']['timeline'] = []
    assert v.overview(BODY, driver, activity, None).rating == v.UNKNOWN


def test_missing_radio_data_is_the_cause_of_whichever_leads():
    result = overview(JUMP, radio=FOOT)
    assert result.headline == 'Your left foot jumped by 24 cm at 3:12 in the replay. Missing radio data comes first.'
    assert result.radio and result.attempt == jump_verdict.radio_link.ADVICE
    assert 'This points to the wireless link' in result.meaning and 'cannot tell what caused' not in result.meaning
    other = overview(JUMP, radio=HAND)
    assert not other.radio and 'radio' not in other.headline
    lost = overview(JUMP, (HAND, 60., 4.), radio=HAND)
    assert lost.headline.endswith('Missing radio data comes first.') and lost.also.startswith('Your left foot also jumped')


def test_the_live_log_stretch_keeps_a_jump_in_front():
    driver, activity = session(JUMP)
    lost = [dict(device=HAND, start_s=t, end_s=t + 90., duration_s=90., trigger=None) for t in (1000., 2000.)]
    states = [dict(device=HAND, t=t, kind=kind) for t, kind in ((0., 'tracking'), (1000., 'lost'), (1090., 'tracking'),
                                                                (2000., 'lost'), (2090., 'tracking'))]
    current = dict(losses=lost, timeline=states, recording_window=dict(start_s=100., end_s=400.), clock_s=0.)
    result = v.outside_recording(v._replay_overview(BODY, driver, activity, None), current, BODY, driver['replay'])
    assert result.kind == 'jump' and 'not in this recording' in result.warning


def test_the_worst_tracker_is_the_one_that_was_furthest_off_in_all():
    found = {HAND: row([(20., .16), (30., .17)]), FOOT: row([(192.4, .4)]), WAIST: row([(50., .14)] * 9)}
    result = overview(found)
    assert result.device == FOOT and result.meaning.count(f'{HAND} jumped by 15 cm or more too.') == 1
    assert 'waist' not in result.meaning


@pytest.mark.parametrize('n,text', [
    (1, 'LHR-ABCDEFA0 jumped'), (2, 'LHR-ABCDEFA0 and LHR-ABCDEFA1 jumped'),
    (3, 'LHR-ABCDEFA0, LHR-ABCDEFA1 and 1 more tracker jumped'), (6, 'LHR-ABCDEFA0, LHR-ABCDEFA1 and 4 more trackers jumped')])
def test_at_most_two_other_trackers_are_named(n, text):
    found = {f'LHR-ABCDEFA{i}': row([(20., .3 - i / 100)]) for i in range(n)}
    assert f'explain. {text} by 15 cm or more too.' in overview({FOOT: row([(192.4, .4)]), **found}).meaning


# Live and replay.
def test_live_and_replay_that_agree_need_no_word_about_the_replay():
    found = {FOOT: row([(192.4, .243), (20., .07)])}
    result = overview(found, live=recorded((194.4, .25), (22., .06), offset=-2.))
    assert result.headline == 'Your left foot jumped 2 times, by up to 24 cm. The worst was at 3:12.'
    assert 'While you recorded' not in result.meaning and result.same_live


@pytest.mark.parametrize('sizes,text', [
    ([(192.4, .27), (30., .06)], 'While you recorded, it jumped 2 times, by up to 27 cm. The worst was at 3:12.'),
    # The same number, size and time have to match, all three.
    ([(192.4, .243)], 'While you recorded, it jumped once, by 24 cm at 3:12.')])
def test_live_and_replay_that_differ_are_both_said(sizes, text):
    result = overview({FOOT: row([(192.4, .243), (20., .07)])}, live=recorded(*sizes))
    assert ' in the replay, ' in result.headline and text in result.meaning and not result.same_live and not result.also


NOT_LIVE = 'Your left foot jumped 2 times in the replay, by up to 24 cm. The worst was at 3:12, but not while you recorded.'


@pytest.mark.parametrize('sizes,text', [
    ([], ''), ([(30., .06)], ''),
    ([(62., .243), (20., .07)], 'jumped 2 times, by up to 24 cm. The worst was at 1:02. The replay does not show that one.'),
    ([(20., .31)], 'jumped by 31 cm at 0:20.'),  # the replay has one there of 7 cm
    ([(20., .31), (30., .2)], 'jumped 2 times, by up to 31 cm. The worst was at 0:20.')])
def test_a_jump_that_the_player_did_not_have_is_no_problem(sizes, text):
    """The player looks at that second of the video and sees nothing. So the headline has to say it, and is not red."""
    found = {FOOT: row([(192.4, .243), (20., .07)])}
    result = overview(found, live=recorded(*sizes))
    assert result.headline == NOT_LIVE and result.only_replay and result.rating == v.CHECK
    assert result.also == (f'While you recorded, your left foot {text}' if text else '')
    assert ('While you recorded, it ' in result.meaning) == (not text)
    once = overview({FOOT: row([(192.4, .243)])}, live=recorded(*sizes))
    assert once.headline == 'Your left foot jumped by 24 cm at 3:12 in the replay, but not while you recorded.'
    many = overview({FOOT: row([(192.4, .243), (30., .4)])}, live=recorded(*sizes[:1]))
    assert many.rating == v.CHECK  # twice in the replay, never in VR
    # Behind an interruption, the same words.
    behind = overview(found, (HAND, 60., 4.), live=recorded(*sizes))
    assert behind.also.startswith(NOT_LIVE.replace(' jumped', ' also jumped')) and behind.rating == v.PROBLEM


@pytest.mark.parametrize('live', [
    recorded((192.4 + 1.9, .06)), recorded((190.5, .5)),  # a jump of any size near it
    dict(recorded(), span_s=194.), recorded(offset=191.), dict(recorded(), recording_offset_s=None),  # not covered
    recorded(device=WAIST), dict(recorded(), devices={FOOT: dict(recorded()['devices'][FOOT], jumps=None)}),
    dict(recorded(), devices={FOOT: dict(recorded()['devices'][FOOT], longest_lost=[dict(t=180., duration_s=11.)])}),
    dict(recorded(), devices={FOOT: dict(recorded((20., .2))['devices'][FOOT], jumps=2)})])
def test_nothing_is_denied_that_the_live_log_cannot_rule_out(live):
    result = overview({FOOT: row([(192.4, .243), (20., .2)])}, live=live)
    assert 'but not' not in result.headline.partition('3:12')[2] and result.moment == 192.4


def test_a_jump_that_both_have_goes_before_a_larger_one_of_the_replay_alone():
    live = live_log({FOOT: [], WAIST: [(62., .17)]})
    result = overview({FOOT: row([(192.4, 1.8), (30., 1.7)]), WAIST: row([(62.5, .16)])}, live=live)
    assert result.device == WAIST and result.headline == 'Your waist jumped by 16 cm at 1:02.' and result.rating == v.CHECK
    # Within one tracker too. Its picture would show the other jump, so there is none.
    driver, activity = session({FOOT: row([(192.4, 1.8), (30., .2), (40., .07)])}, live=recorded((30.5, .21)))
    result = v.overview(BODY, driver, activity, None)
    assert result.headline == 'Your left foot jumped 2 times in the replay, by up to 20 cm. The worst was at 0:30.'
    assert result.moment == 30. and result.clip and not jump_verdict.picture(driver['replay'], result)
    assert 'The replay has one more of 15 cm or more that did not happen while you recorded.' in result.meaning
    assert jump_verdict.marked(result, jump_verdict.shown_row(driver['replay'], result), BODY).startswith(
        'Your left foot jumped by 20 cm at 0:30')
    assert overview({FOOT: row([(192.4, 1.8), (30., .2)])}).moment == 192.4  # without a live log, as before


@pytest.mark.parametrize('live,same', [(191.41, True), (193.39, True), (191.39, False), (193.41, False)])
def test_the_same_jump_lies_within_a_second_in_both(live, same):
    result = overview({FOOT: row([(192.4, .243)])}, live=recorded((live, .25)))
    assert result.headline == f"Your left foot jumped by 24 cm at 3:12{'' if same else ' in the replay'}."
    assert result.same_live == same


def test_live_jumps_outside_the_recording_do_not_count():
    live = recorded((194.4, .25), (3000., .9), (-5., .8))
    assert jump_verdict.live_row(dict(while_recording=live), FOOT, 300.) == (1, False, .25, 194.4)
    assert jump_verdict.live_row(dict(while_recording=live), HAND, 300.) is None
    assert jump_verdict.live_row(dict(while_recording=dict(live, recording_offset_s=None)), FOOT, 300.) is None
    assert jump_verdict.live_row({}, FOOT, 300.) is None


def listed_only(live):
    """What a report keeps of it: the largest jumps of each device."""
    for device in live['devices'].values():
        device['largest_jumps'] = sorted(device['largest_jumps'], key=lambda jump: -jump['distance_m'])[:driver_sidecar.LISTED]
    return live


def test_a_live_count_that_cannot_be_exact_says_at_least():
    """The report lists the 20 largest live jumps. With one of them outside the recording, the others are unknown."""
    jumped = [(10. * i, .2 + .001 * i) for i in range(1, 31)]
    live = listed_only(recorded(*jumped))
    assert jump_verdict.live_row(dict(while_recording=live), FOOT, 295.) == (19, True, .229, 290.)
    found = {FOOT: row([(290., .229), *((5. * i, .06) for i in range(1, 19))])}
    result = overview(found, live=live, duration=295.)
    assert 'in the replay' in result.headline  # 19 here and at least 19 there is not the same number
    assert result.also == ('While you recorded, your left foot jumped at least 19 times, by up to 23 cm. '
                           'The replay does not show the one of 23 cm at 4:40.')
    assert overview(found, live=live, duration=115.).also == (
        'While you recorded, your left foot jumped at least once, by up to 21 cm. The worst was at 1:50. '
        'The replay does not show that one.')
    # None of the listed ones lies in this time. Smaller ones can.
    assert jump_verdict.live_row(dict(while_recording=live), FOOT, 60.) is None
    assert 'While you recorded' not in overview({FOOT: row([(50., .3)])}, live=live, duration=60.).meaning
    # All listed ones lie in it: then the others count too.
    assert jump_verdict.live_row(dict(while_recording=live), FOOT, 300.)[:2] == (30, False)
    waist = listed_only(live_log({FOOT: [], WAIST: jumped}))
    assert overview({FOOT: row([(290., .229)])}, live=waist, duration=295.).also == (
        'While you recorded, your waist jumped at least 19 times, by up to 23 cm. The worst was at 4:50. '
        'The replay does not show that one.')


def live_log(sizes, offset=0.):
    """As recorded(), for several devices: {device: [(time in the log, metres)]}."""
    live = recorded(offset=offset)
    return dict(live, devices={device: recorded(*rows)['devices'][FOOT] for device, rows in sizes.items()})


@pytest.mark.parametrize('rows,text', [
    ([(65., .79), (80., .07)], 'While you recorded, your waist jumped 2 times, by up to 79 cm. The worst was at 1:02. '
     'The replay does not show that one.'),
    ([(65., .38)], 'While you recorded, your waist jumped by 38 cm at 1:02. The replay does not show it.')])
def test_another_worst_tracker_while_recording_is_named_too(rows, text):
    live = live_log({FOOT: [(195.4, .25)], WAIST: rows}, offset=-3.)
    result = overview({FOOT: row([(192.4, .243)])}, live=live)
    assert result.headline == 'Your left foot jumped by 24 cm at 3:12.'  # the same in both, for this tracker
    assert result.also == text
    both = overview({FOOT: row([(192.4, .243)])}, (HAND, 60., .2), live=live)
    assert both.also == f'{text} There was also a tracking interruption of 200 milliseconds.'


def test_the_largest_jump_while_recording_is_the_one_that_is_named():
    """By its size, not by a sum: "jumped most: 2 times, by up to 48 cm" stood beside a tracker with 7 times, 50 cm."""
    live = live_log({WAIST: [(65., .48), (70., .26)], FOOT: [(80., .5)]})
    result = overview({HAND: row([(192.4, .243)])}, live=live)
    assert result.also == 'While you recorded, your left foot jumped by 50 cm at 1:20. The replay does not show it.'


def test_a_jump_much_larger_while_recording_is_said_too():
    result = overview({FOOT: row([(192.4, .85)])}, (HAND, 60., 4.), live=recorded((193., 2.06)))
    assert result.also == ('Your left foot also jumped by 85 cm at 3:12 in the replay. '
                           'While you recorded, your left foot jumped by 206 cm at 3:13.')
    assert overview({FOOT: row([(192.4, .85)])}, live=recorded((193., 1.))).also == ''


def test_a_jump_only_while_recording_is_something_to_check():
    live = live_log({FOOT: [], WAIST: [(62., .38)]})
    result = overview({}, live=live)
    assert result.rating == v.CHECK and result.headline == 'No tracking interruptions were detected.'
    assert result.also == 'While you recorded, your waist jumped by 38 cm at 1:02. The replay does not show it.'
    assert result.attempt == jump_verdict.REPEAT and not result.warning
    assert result.meaning.endswith('No tracker jumped by 15 cm or more in the replay.')
    small = overview({}, live=live_log({FOOT: [], WAIST: [(62., .14), (500., .9)]}))
    assert small.rating == v.GOOD and not small.also
    froze = overview({WAIST: row([], [(192.4, 1.8)])}, live=live)
    assert froze.kind == 'freeze' and froze.also == result.also


@pytest.mark.parametrize('lost,found', [
    ([(HAND, 60., .2)], {}), ([(HAND, 60., 4.)], {}), ([(HAND, 60., .2), (HAND, 70., .2)], {}),
    ([(HAND, 60., 4.)], {FOOT: row([(20., .06)], [(192.4, 1.8)])})])
def test_a_jump_only_while_recording_is_said_with_every_rating(lost, found):
    live = live_log({FOOT: [], WAIST: [(62., .38)]})
    alone, result = overview(found, *lost), overview(found, *lost, live=live)
    said = 'While you recorded, your waist jumped by 38 cm at 1:02. The replay does not show it.'
    assert result == replace(alone, also=f'{alone.also} {said}'.strip())
    assert result.rating != v.GOOD and 'lost tracking' in result.headline or 'interruptions' in result.headline
    # Behind an interruption, what the player had is said after what the replay has.
    both = overview(JUMP, (HAND, 60., 4.), live=live)
    assert both.also.endswith(f'but not while you recorded. {said}') and both.second == (FOOT, 192.4)


# The other places that repeat the answer.
def test_the_timeline_marks_what_the_headline_names():
    driver, activity = session({FOOT: row(ELEVEN, [(60., .8)])})
    evidence = [event for clip in activity['clips'] for event in clip['evidence']]
    assert [(e['kind'], e['start_s']) for e in evidence] == [('jump', 192.4), ('freeze', 60.)]
    cards = v.checks(BODY, {}, {}, {}, driver, activity, None, {}, paired=False)
    assert cards['Timeline'].rating == v.CHECK and cards['Timeline'].headline == '2 clips to review. See 3:12.'
    from walkthrough.timeline_page import evidence as text
    assert [text(event) for event in evidence] == [f'{FOOT} at 3:12.40, jump (24 cm)',
                                                   f'{FOOT} at 1:00.00, freeze (800 milliseconds)']


@pytest.mark.parametrize('found', [row([(192.4, .243), (20., .2)]), row([(192.4, .243)]), row([], [(60., .8), (90., .6)]),
                                   row([], [(60., .8)])])
def test_the_timeline_rates_a_jump_and_a_freeze_like_the_headline(found):
    driver, activity = session({FOOT: found})
    cards = v.checks(BODY, {}, {}, {}, driver, activity, None, {}, paired=False)
    assert cards['Tracking'].kind and cards['Timeline'].rating == cards['Tracking'].rating
    assert cards['Timeline'].headline.endswith(f" See {'3:12' if found['jumps'] else '1:00'}.")


def test_what_came_second_stays_behind_long_interruptions_outside_the_recording():
    """The live log leads then. The jump behind the disconnect keeps its sentence and its button on Home."""
    kept = overview(JUMP, also=AWAY)
    assert kept.rating == v.CHECK and kept.kind == 'disconnect' and kept.second == (FOOT, 192.4)
    rows = [dict(device=WAIST, start_s=600., end_s=700.)]
    current = dict(losses=rows, timeline=[dict(device=WAIST, kind='tracking', t=0.), dict(device=HAND, kind='tracking', t=0.)],
                   recording_window=dict(start_s=900., end_s=1200.))
    driver, activity = session(JUMP, also=AWAY)
    result = v.overview(BODY, dict(driver, current=current), activity, None)
    assert result.live and result.headline.startswith('A long tracking interruption is not in this recording.')
    assert (result.also, result.second, result.behind) == (kept.also, kept.second, kept.behind) and kept.behind
    assert result.warning == f'In this recording: {GONE}'


def test_the_three_worst_get_a_line_in_the_details():
    found = {name: row([(20., size)]) for name, size in
             ((FOOT, .06), (HAND, .2), (WAIST, .3), ('LHR-ABCDEF04', .07), ('LHR-ABCDEF05', .08))}
    driver, _ = session(found)
    listed = list(jump_verdict.findings(driver['replay']))
    assert [device for device, *_ in listed] == [WAIST, HAND, 'LHR-ABCDEF05']
    assert listed[-1][1].endswith('2 more trackers jumped or froze too.')
    assert [target for *_, target in listed] == [f'driver_log.html#replay-jumps-{i}' for i in (2, 1, 4)]
    rows = list(findings.jump_findings(driver['replay']))
    assert rows[0].source == 'Replay, position' and rows[0].state == findings.FINDING


def test_the_driver_log_page_lists_all():
    driver, _ = session({FOOT: row(ELEVEN, [(60., .8)]), HAND: row([], [(70., 2.)])})
    page = driver_log.render(dict(driver, origin_one_keyframe=[], origin_not_seen=[]))
    text = ' '.join(re.sub(r'<[^>]+>', ' ', page).split())
    assert 'Jumps in the replay' in text and 'Fast movement is not a jump.' in text
    assert f'{FOOT} 11 1 24 3:12.4 1 0.8 1:00.0' in text and f'{HAND} 0 0 - - 1 2.0 1:10.0' in text
    assert 'id="replay-jumps-0"' in page and page.count('24 cm') == 1
    assert 'No tracker jumped or froze.' in jump_verdict.render(session({})[0]['replay'])


def test_the_picture_shows_before_the_jump_and_after():
    found = row([(192.4, .243)])
    before, during, after = jump_verdict.split(found)
    assert before == found['path'][:2] and during == found['path'][1:4] and after == found['path'][3:]
    driver, activity = session({FOOT: found})
    result = v.overview(BODY, driver, activity, None)
    svg = jump_verdict.picture(driver['replay'], result)
    assert svg.count('<polyline') == 3 and svg.count('<circle') == 2 and 'jump of 24 cm' in svg and 'nan' not in svg
    assert jump_verdict.picture(driver['replay'], replace(result, kind='')) == ''
    found['path'] = []
    assert jump_verdict.picture(dict(jumps=dict(devices={FOOT: found})), result) == ''


@pytest.mark.parametrize('path', [[[0., 0., 0.]], [[-.5, 0., 0.], [-.4, 0., 0.]], [[.1, 0., 0.], [.2, .1, 0.]],
                                  [[-.01, 0., 0.], [0., .1, 0.]]])
def test_an_odd_path_never_stops_a_page(path):
    found = dict(row([(192.4, .243)]), path=path)
    parts = jump_verdict.split(found)
    assert all(isinstance(part, list) for part in parts) and parts[1]
    driver, activity = session({FOOT: found})
    jump_verdict.picture(driver['replay'], v.overview(BODY, driver, activity, None))


def test_the_index_page_gives_the_same_answer(tmp_path, demo_copy):
    out = demo_copy(tmp_path / 'demo' / 'synthetic-report')
    driver = json.loads((out.out / 'driver_log.json').read_bytes())
    assert driver['replay']['jumps']['devices']['Tracker 11']['large_jumps'] == 1
    page = (out.out / 'index.html').read_text(encoding='utf-8')
    assert 'Your right foot lost tracking for 4 seconds.' in page
    assert 'Your right foot also jumped by 23 cm at 3:12 in the replay.' in page
    assert 'It also froze for 1.2 seconds at 3:11 in the replay.' in page
    freeze, = driver['replay']['jumps']['devices']['Tracker 11']['longest_freezes']
    assert jump_verdict.LITTLE_LIGHT < freeze['light_share'] < 1 and jump_verdict.REPEAT in page and 'Check what was between it' not in page


def test_the_library_names_the_moment_and_the_card_has_the_rating_of_home(tmp_path):
    from walkthrough import catalog

    driver, activity = session({FOOT: row(ELEVEN + [(30., .16)]), HAND: row([(20., .06)])}, (HAND, 60., .2))
    radio = dict(duration_s=300., time_bin_s=1., devices={})
    worst = catalog.intervals((BODY, radio, {}, {}, driver), {})
    assert [(item['metric'], item['start_s'], item['duration_s']) for item in worst] == [
        ('position jump', 192.4, None), ('tracking loss', None, .2)]
    binding = dict(source='a', map_source='embedded', map_sha256=None, build=None, worst_intervals=worst)
    assert catalog.valid_binding(json.loads(json.dumps(binding)))

    pytest.importorskip('imgui_bundle')
    from walkthrough.app.sessions import Sessions

    library = Sessions(tmp_path)
    library._remember('report', (BODY, radio, {}, {}, driver))
    assert library.badges['report'][0] == v.PROBLEM == v.overview(BODY, driver, radio, None).rating
    assert library.priority['report'] == FOOT  # the tracker of the headline is offered first for a comparison


def repeats(*found):
    """Two controlled repeats with a tracker that never was lost. found: its jumps in each, None for an older report."""
    from test_verify_changes import DEVICES, compare_feet, routine

    sides = [routine(take, 1) for take, _ in zip(('one', 'two'), found)]
    for side, rows in zip(sides, found):
        if rows is not None:
            side[4]['replay']['jumps'] = dict(jump_m=.05, devices={DEVICES[0]: rows} if rows else {})
    result = compare_feet(*sides)
    assert result['verdict'] == 'descriptive'
    return result, [line for line in result['summary']['checks'] if 'jumps' in line['headline']]


def big(n):
    return row([(float(i), .2) for i in range(n)], [(90., .8)])


@pytest.mark.parametrize('before,after,change,said', [
    (12, 2, 'better', '12 -> 2, better'), (2, 12, 'worse', '2 -> 12, worse'), (3, 3, 'same', '3 -> 3, same'),
    # The spread of two replays of the same recording is no change.
    (11, 14, 'same', '11 -> 14, no clear change'), (0, 4, 'same', '0 -> 4, no clear change'), (0, 5, 'worse', '0 -> 5, worse')])
def test_a_comparison_calls_only_a_clear_difference_a_change(before, after, change, said):
    result, lines = repeats(big(before) if before else {}, big(after))
    assert lines == [dict(change=change, headline=f'Right foot jumps of 15 cm or more in the replay: {said}')]
    values = result['pairs'][0]['metrics']
    assert values['large_jumps'] == dict(a=before, b=after, delta=after - before)
    assert values['largest_jump_cm']['b'] == 20 and values['freezes']['b'] == 1
    from walkthrough import compare
    assert 'Largest jump in the replay (cm)' in compare.render(result)


def test_a_comparison_without_jumps_or_with_an_older_report_says_nothing_about_them():
    assert repeats({}, {})[1] == [] and repeats({}, {})[0]['pairs'][0]['metrics']['large_jumps']['delta'] == 0
    result, lines = repeats(None, big(9))
    assert lines == [] and result['pairs'][0]['metrics']['large_jumps'] == dict(a=None, b=9, delta=None)


def test_shared_copies_and_mcp_keep_the_numbers_and_no_name(tmp_path):
    from walkthrough import anonymize

    driver, _ = session({FOOT: row(ELEVEN, [(60., .8, .3)])})
    data = dict(driver, recording='private', origin_one_keyframe=[], origin_not_seen=[])
    shared = anonymize.apply(None, {}, data=json.loads(json.dumps(data)))
    (label, kept), = shared['replay']['jumps']['devices'].items()
    assert label.startswith('Tracker ') and kept == driver['replay']['jumps']['devices'][FOOT]
    assert FOOT not in json.dumps(shared)

    pytest.importorskip('mcp.server.mcpserver')
    from walkthrough import mcp_server

    data['replay']['jumps']['devices'][FOOT]['note'] = 'zqprivate'
    data['replay']['jumps']['devices'][FOOT]['largest_jumps'][0]['note'] = 'zqprivate'
    projected = mcp_server._project(data, mcp_server._HEADER | mcp_server._SECTIONS['driver_log'])
    assert 'zqprivate' not in json.dumps(projected)
    assert projected['replay']['jumps']['devices'][FOOT] == kept


# Time when a tracker was not worn, and body parts that the recording shows by itself.

def floor(*rows):
    """The worn-time block: (device, start, end) off the body."""
    return dict(devices={device: dict(tracker=True, pose_s=100., off=[
        dict(start_s=start, end_s=end, when='between' if start else 'before')]) for device, start, end in rows})


def judged(found, *lost, off, **options):
    driver, activity = session(found, *lost, **options)
    section = driver['replay']
    section['worn'] = floor(*off)
    for loss in section['losses']:
        loss['recording_s'] = loss['start_s']
    wear.mark(section, activity['duration_s'])
    return v.overview(BODY, driver, activity, None)


def test_interruptions_on_the_floor_neither_lead_nor_come_second():
    result = judged(JUMP, (HAND, 10., 5.), off=[(HAND, 0., 30.)])
    assert result.kind == 'jump' and not result.also
    assert 'not worn yet' in result.left_out and '1 interruption, 5 seconds' in result.left_out
    beside = judged(JUMP, (HAND, 10., 5.), (WAIST, 100., .3), off=[(HAND, 0., 30.)])
    assert beside.also == 'There was also a tracking interruption of 300 milliseconds.'
    worn = judged(JUMP, (HAND, 10., 5.), off=[(HAND, 20., 30.)])
    assert not worn.kind and worn.also.startswith('Your left foot also jumped') and not worn.left_out


def test_an_interruption_while_trackers_are_put_on_does_not_lead_over_a_later_one():
    putting = [(HAND, 0., 50.), (WAIST, 0., 90.)]
    result = judged({}, (FOOT, 60., 22.2), (WAIST, 200., .3), off=putting)
    assert result.device == WAIST and result.rating == v.CHECK and result.headline.endswith('2 interruptions on 2 devices.')
    assert not result.line  # that one was while everything was worn
    alone = judged({}, (FOOT, 60., 22.2), off=putting)
    assert alone.headline == 'Your left foot lost tracking for 22.2 seconds.' and alone.rating == v.PROBLEM
    assert alone.line == 'You were still putting trackers on then.' and alone.meaning.endswith(alone.line)
    # The one that was just picked up.
    picked = judged({}, (WAIST, 90.9, .39), off=putting)
    assert picked.line == v.LAY_THERE and picked.meaning.endswith(v.LAY_THERE)
    # Lost until long after it was put on: that is no strapping on.
    assert judged({}, (WAIST, 95., 80.), (FOOT, 200., 1.), off=putting).device == WAIST
    # A tracker that joins much later says nothing about the time before.
    assert judged({}, (FOOT, 20., 4.), (WAIST, 230., .3), off=[(HAND, 0., 220.)]).device == FOOT
    # With a jump, the later one decides which comes first.
    assert judged(JUMP, (FOOT, 60., 22.2), (WAIST, 200., .3), off=putting).kind == 'jump'


def test_what_was_not_counted_is_said_behind_a_disconnect_too():
    result = judged(JUMP, (WAIST, 10., 5.), off=[(WAIST, 0., 30.)], also=AWAY)
    assert result.headline == GONE and '1 interruption' in result.left_out
    assert dict(result.facts)['Tracking interruptions'] == '0' and 'interruption of' not in result.also


def test_a_good_recording_with_time_off_the_body_says_which_jumps_it_looked_at():
    result = judged({}, (HAND, 10., 5.), off=[(HAND, 0., 30.)])
    assert result.rating == v.GOOD and result.meaning.endswith('No tracker jumped by 15 cm or more in the replay while it was worn.')


def test_live_jumps_on_the_floor_do_not_count():
    live = recorded((10., .5), (192.4, .24))
    found = {FOOT: row([(192.4, .243)])}
    assert 'While you recorded, your left foot jumped 2 times' in overview(found, live=live).also
    result = judged(found, live=live, off=[(FOOT, 0., 30.)])
    assert result.headline == 'Your left foot jumped by 24 cm at 3:12.' and 'While you recorded' not in result.meaning + result.also
    only = judged({}, live=recorded((10., .5)), off=[(FOOT, 0., 30.)])
    assert not only.also and 'jumped by 50 cm' in overview({}, live=recorded((10., .5))).also


def test_a_body_part_that_the_recording_shows_is_named_and_its_source_is_said():
    known = dict(BODY, devices=dict(BODY['devices'], **{HAND: {
        'guess': 'right knee', 'recognized': {'part': 'right knee', 'from': 'movement', 'looks': 4}}}))
    result = overview({HAND: row([(192.4, .243)])}, body=known)
    assert result.headline == 'Your right knee jumped by 24 cm at 3:12 in the replay.'
    assert result.source.startswith('Walkthrough knows the body part') and result.placement == 'Your right knee'
    assert v.identity(result).startswith(f'This is {HAND}. Walkthrough knows')
    page = findings._intro(result, None, known)
    assert 'Walkthrough knows the body part' in page and HAND in page
    assert not overview(JUMP, body=known).source  # confirmed by the player, so nothing to explain
