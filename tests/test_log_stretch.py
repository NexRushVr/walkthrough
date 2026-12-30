"""Long live-log losses outside the recorded minutes lead the report. Synthetic logs only."""

from dataclasses import replace
import json

import numpy as np
import pytest

from walkthrough import anonymize, driver_log, findings, log_stretch, radio_link, replay, verdicts as v

WAIST, FOOT, HAND = 'LHR-ABCDEF01', 'LHR-ABCDEF02', 'LHR-ABCDEF03'
NAME = 'recording-20260102-013236-last'


def stamp(seconds):
    """Wall clock of a session that starts at 23:56 and runs past midnight."""
    seconds += 23 * 3600 + 56 * 60
    whole = int(seconds)
    return f'2026-01-{1 + whole // 86400:02} {whole % 86400 // 3600:02}:{whole % 3600 // 60:02}:{seconds % 60:06.3f}'


def line(seconds, text):
    return f'{stamp(seconds)} [INFO] {text}\n'


def lost(device, start, length):
    return (line(start - .4, f'{device}: {device}: tracking -> coasting') + line(start, f'{device}: {device}: coasting -> lost')
            + line(start + length, f'{device}: {device}: lost -> tracking'))


def session(*losses, saved=5760., name=NAME, marks=None):
    """A live log: every device tracks from the first minute, then the given (device, start, length) losses.
    The last minutes are saved at 'saved' seconds, unless other marks are given."""
    rows = [line(1, 'openhouse 1.0.5: liblh session started')]
    rows += [line(2, f'{device}: {device}: uninitialized -> tracking') for device in (WAIST, FOOT, HAND)]
    rows += [lost(*loss) for loss in losses]
    if marks is None:
        marks = line(saved, f'saved the last minutes: C:/data/recordings/{name}.lhraw; saving the bug report')
    return ''.join(rows) + marks


def section(tmp_path, text, duration=240.):
    log = tmp_path / 'openhouse.txt'
    log.write_text(text, encoding='utf-8')
    found = driver_log.breakdown(driver_log.log_rows(log, False))
    if window := log_stretch.recorded_window(log, {NAME + '.lhraw'}, duration):
        found['recording_window'], found['clock_s'] = window
    return found


def test_the_recording_is_placed_on_the_live_log_clock(tmp_path):
    log = tmp_path / 'openhouse.txt'
    log.write_text(session(), encoding='utf-8')
    assert log_stretch.recorded_window(log, {NAME + '.lhraw'}, 240.) == (dict(start_s=5520., end_s=5760.), 86160)
    assert log_stretch.recorded_window(log, {'recording-20260102-000000.lhraw'}, 240.) is None
    assert log_stretch.recorded_window(log, {NAME[1:] + '.lhraw'}, 240.) is None  # a longer name is another recording
    marks = (line(600, 'recording to C:/data/recordings/other.lhraw') + line(660, 'recording stopped: C:/data/recordings/other.lhraw')
             + line(900, f'recording to C:/data/recordings/{NAME}.lhraw')
             + line(962.5, f'recording stopped: C:/data/recordings/{NAME}.lhraw; saving the bug report'))
    log.write_text(session(marks=marks), encoding='utf-8')
    assert log_stretch.recorded_window(log, {NAME + '.lhraw'}, 62.)[0] == dict(start_s=900., end_s=962.5)
    log.write_text(session(marks=line(900, f'recording to C:/data/recordings/{NAME}.lhraw')), encoding='utf-8')
    assert log_stretch.recorded_window(log, {NAME + '.lhraw'}, 62.)[0] == dict(start_s=900., end_s=962.)


@pytest.mark.parametrize('losses,expected', [
    ([(WAIST, 1000, 25)], (WAIST, 1000, 1025, 25, 1)),                          # one long loss
    ([(WAIST, 1000, 15)], None),                                                # one short loss
    ([(WAIST, 1000 + 40 * i, 16) for i in range(4)], (WAIST, 1000, 1136, 64, 4)),  # a minute in all
    ([(WAIST, 5600, 100)], None),                                               # inside the recording
    ([(WAIST, 5490, 60)], (WAIST, 5490, 5550, 60, 1)),                          # 30 s of it before the recording
    ([(WAIST, 5505, 45)], None),                                               # of which too little is outside
    ([(WAIST, 5300, 100), (WAIST, 5900, 120)], (WAIST, 5900, 6020, 120, 1)),    # never joined across the recording
    ([(FOOT, 600, .1), (WAIST, 1000, 95), (FOOT, 3000, 30)], (WAIST, 1000, 1095, 95, 1)),  # a blip widens no time
    ([(WAIST, 600, 30), (FOOT, 3000, 90), (WAIST, 3100, 50)], (FOOT, 3000, 3150, 90, 1)),  # the larger stretch
])
def test_long_losses_outside_the_recording(tmp_path, losses, expected):
    found = log_stretch.find(section(tmp_path, session(*losses)))
    if expected is None:
        assert found is None
        return
    assert (found['device'], found['start_s'], found['end_s'], found['lost_s'], found['losses']) == expected
    assert found['covered'] == (5520., 5760.) and found['clock_s'] == 86160


def test_nothing_is_claimed_without_a_placed_recording_or_a_finished_loss(tmp_path):
    long = (WAIST, 1000, 200)
    assert log_stretch.find(section(tmp_path, session(long, name='another-recording'))) is None
    never_back = session() + line(1000, f'{WAIST}: {WAIST}: tracking -> lost') + line(1300, f'{WAIST}: {WAIST} disconnected')
    assert log_stretch.find(section(tmp_path, never_back)) is None
    for odd in (None, [], {}, dict(recording_window=None), dict(recording_window=dict(start_s='0', end_s=5)),
                dict(recording_window=dict(start_s=0, end_s=5), losses=[None, dict(device=WAIST, start_s=1, end_s=None)])):
        assert log_stretch.find(odd) is None


PARTLY = 'A long tracking interruption is only partly in this recording. It happened at '
SOME = 'The recording covers only part of that time, so the replay cannot show all of it.'


@pytest.mark.parametrize('losses,headline,explanation', [
    ([(WAIST, 5400, 300)], PARTLY + '01:26-01:31.', SOME),   # runs into the recording
    ([(WAIST, 5700, 300)], PARTLY + '01:31-01:36.', SOME),   # still lost when it was saved
    ([(WAIST, 5400, 600)], PARTLY + '01:26-01:36.', SOME),   # covers all of it
    ([(WAIST, 5300, 70), (WAIST, 5450, 100)],
     'The long tracking interruptions are only partly in this recording. They happened at 01:24-01:28.', SOME),
    ([(WAIST, 5300, 100), (WAIST, 5900, 90)],                # before and after: the larger side
     'A long tracking interruption is not in this recording. It happened at 01:24-01:26.',
     'The recording was saved outside that time, so the replay cannot show what happened.'),
])
def test_a_loss_that_overlaps_the_recording_is_not_said_to_be_missing_from_it(tmp_path, losses, headline, explanation):
    driver = dict(replay=replay_section(), current=section(tmp_path, session(*losses)))
    result = v.overview({}, driver, dict(duration_s=240.), None)
    assert result.headline == f'{headline} The recording covers 01:28-01:32.'
    assert explanation in result.meaning
    if len(losses) == 1:
        assert f'without tracking for {log_stretch.lasted(losses[0][2])} in that time (one interruption).' in result.meaning


DAY = 86400


@pytest.mark.parametrize('loss,saved,when', [
    ((5400, 100), 5760, '01:26-01:27'),                              # the recording's own day
    ((5400, 100), 5760 + DAY, '01:26-01:27 the day before'),
    ((5400, 100), 5760 + 2 * DAY, '01:26-01:27 2 days before'),
    ((60, 1000), 5760, '23:57-00:13, starting the day before'),      # the log starts at 23:56
    ((60, 1000), 5760 + DAY, '23:57 2 days before to 00:13 the day before'),
    ((5800 + DAY, 100), 5760, '01:32-01:34 the day after'),
    ((85000, 2000), 5760, '23:32-00:06, ending the day after'),
])
def test_a_loss_on_another_day_says_so(tmp_path, loss, saved, when):
    live = section(tmp_path, session((WAIST, *loss), saved=saved))
    result = v.overview({}, dict(replay=replay_section(), current=live), dict(duration_s=240.), None)
    assert result.headline == (f'A long tracking interruption is not in this recording. It happened at {when}. '
                               'The recording covers 01:28-01:32.')
    assert result.facts[0] == ('Long interruptions in the live log', when)
    del live['clock_s']  # a shared report counts minutes, which cannot be misread
    assert ' day' not in v.overview({}, dict(replay=replay_section(), current=live), dict(duration_s=240.), None).headline


ASLEEP = 'No device was tracking for most of that time, so the base stations may have been off.'


def test_all_devices_dark_at_once_never_take_the_headline(tmp_path):
    night = [(WAIST, 1000, 25200), (FOOT, 1001, 25230), (HAND, 1040, 25100)]  # 7 h, not quite together
    good = dict(replay=replay_section())
    live = section(tmp_path, session(*night, saved=30960))
    result = v.overview({}, dict(good, current=live), dict(duration_s=240.), None)
    assert (result.rating, result.headline) == (v.GOOD, 'No tracking interruptions were detected.')
    assert result.warning == ('The long tracking interruptions are not in this recording. They happened at 00:12-07:13. '
                              f'The recording covers 08:28-08:32. {ASLEEP}')
    # A shorter loss of one device while the others tracked still leads, with its own time and length.
    live = section(tmp_path, session(*night, (WAIST, 26800, 90), saved=30960))
    result = v.overview({}, dict(good, current=live), dict(duration_s=240.), None)
    assert result.headline.startswith('A long tracking interruption is not in this recording. It happened at 07:22-07:24.')
    assert 'without tracking for 1 min 30 s in that time (one interruption)' in result.meaning and ASLEEP not in result.headline
    # The time all devices were dark does not count towards the minute that takes the headline.
    live = section(tmp_path, session((WAIST, 1000, 110), (FOOT, 1055, 55), (HAND, 1055, 55), saved=30960))
    assert v.overview({}, dict(good, current=live), dict(duration_s=240.), None).rating == v.GOOD


def test_a_disconnected_device_does_not_keep_the_others_awake(tmp_path):
    away = line(500, f'{HAND}: {HAND} disconnected')
    rows = session((WAIST, 1000, 7200), (FOOT, 1001, 7200), saved=30960)
    live = section(tmp_path, away.join(rows.partition(line(1000 - .4, f'{WAIST}: {WAIST}: tracking -> coasting'))[::2]))
    assert not log_stretch.leads(log_stretch.find(live))
    # One device on its own says nothing about the others.
    alone = ''.join(row for row in session((WAIST, 1000, 7200), saved=30960).splitlines(True)
                    if FOOT not in row and HAND not in row)
    assert log_stretch.leads(log_stretch.find(section(tmp_path, alone)))


def test_a_recording_that_runs_past_midnight_is_its_own_day(tmp_path):
    live = section(tmp_path, session((WAIST, 20, 70), saved=360))  # 23:58 to 00:02
    result = v.overview({}, dict(replay=replay_section(), current=live), dict(duration_s=240.), None)
    assert 'It happened at 23:56-23:57. The recording covers 23:58-00:02.' in result.headline


def test_long_times_are_in_hours():
    assert [log_stretch.lasted(t) for t in (89, 90, 3599, 3600, 25230)] == [
        '89 seconds', '1 min 30 s', '59 min 59 s', '1 h 0 min', '7 h 0 min']


def test_a_loss_of_the_replay_itself_is_not_called_missing(tmp_path):
    live = section(tmp_path, session((WAIST, 5700, 100)))
    driver = dict(replay=replay_section((180, WAIST, 'lost')), current=live)
    result = v.overview({}, driver, dict(duration_s=240.), None)
    assert result.headline == f'{WAIST} lost tracking. Recovery time unknown.'
    assert result.warning.endswith('The live log has a long tracking interruption that is only partly in this recording. '
                                   'It happened at 01:31-01:32. The recording covers 01:28-01:32.')


def replay_section(*changes):
    return dict(driver_log.breakdown([], [(0, WAIST, 'tracking'), (0, HAND, 'tracking'), *changes]), recording_offset_s=0.)


def test_the_report_leads_with_the_stretch_outside_the_recording(tmp_path):
    live = section(tmp_path, session((WAIST, 631, 174), (FOOT, 700, 20.5), (FOOT, 1000, 30), (FOOT, 1250, 40),
                                     (FOOT, 1500, 25), (WAIST, 1700, 86), (HAND, 4880, .034)))
    driver = dict(replay=replay_section((230, HAND, 'disconnected')), current=live)
    body = dict(devices={WAIST: dict(guess='waist')})
    timeline = dict(duration_s=240.)
    plain = v.overview(body, dict(driver, current=None), timeline, None)
    assert plain.headline == f'{HAND} disconnected at 3:50 and did not come back.'
    result = v.overview(body, driver, timeline, None)
    assert result.rating == v.CHECK and result.device == WAIST and result.placement == 'Possibly your waist'
    assert result.headline == ('The long tracking interruptions are not in this recording. They happened at 00:06-00:25. '
                               'The recording covers 01:28-01:32.')
    assert result.meaning == (
        f'The live log shows {WAIST} without tracking for 4 min 20 s in that time (2 interruptions, the longest 2 min 54 s). '
        '1 more device had long interruptions then too. The recording was saved outside that time, so the replay cannot '
        'show what happened. If the device was not worn then, ignore this.')
    assert result.attempt == log_stretch.ADVICE
    assert result.facts == (('Long interruptions in the live log', '00:06-00:25'), ('This recording covers', '01:28-01:32'),
                            ('Longest interruption', '2 min 54 s'))
    assert result.warning == f'In this recording: {HAND} disconnected at 3:50 and did not come back.'
    assert result.moment is None and result.clip is None and not result.radio
    # The cards get the same lead, and the timeline card still reads the replay alone.
    reports = (body, dict(devices={}), dict(bases={}), dict(pairs=[]), driver)
    cards = v.checks(*reports, timeline, None, None)
    assert cards['Tracking'] == result
    assert cards['Timeline'] == v.checks(body, *reports[1:4], dict(driver, current=None), timeline, None, None)['Timeline']


def test_a_recording_with_its_own_problem_keeps_its_headline(tmp_path):
    live = section(tmp_path, session((WAIST, 631, 174)))
    driver = dict(replay=replay_section((100, WAIST, 'lost'), (103, WAIST, 'tracking')), current=live)
    result = v.overview({}, driver, dict(duration_s=240.), None)
    assert result.rating == v.PROBLEM and result.headline == f'{WAIST} lost tracking for 3 seconds.'
    assert result.warning == ('The live log also has a long tracking interruption that is not in this recording. It happened at 00:06-00:09. '
                              'The recording covers 01:28-01:32.')


def slipping(*losses):
    """The replay of a tracker that keeps slipping after radio gaps, with the given losses (start, length)."""
    from test_radio_link import report

    found = report(devices=(WAIST,), lost=losses)
    assert radio_link.fired(found) == [WAIST]
    return found


OUTSIDE = 'The recording covers 01:28-01:32.'


@pytest.mark.parametrize('minute', [True, False])
@pytest.mark.parametrize('losses,rating,headline', [
    (((33, .3),), v.CHECK, f'{WAIST} lost tracking for 300 milliseconds. Missing radio data comes first.'),
    (((33, 1.1),), v.PROBLEM, f'{WAIST} lost tracking for 1.1 seconds. Missing radio data comes first.'),
    (((33, .3), (43, .2)), v.PROBLEM, '2 tracking interruptions in replay. Missing radio data comes first.'),
])
def test_a_radio_headline_stays_first_and_the_live_log_follows(tmp_path, losses, rating, headline, minute):
    live = section(tmp_path, session((FOOT, 631, 174 if minute else 25)))
    driver = dict(replay=slipping(*losses), current=live)
    alone = v.overview({}, dict(driver, current=None), dict(duration_s=240.), None)
    result = v.overview({}, driver, dict(duration_s=240.), None)
    assert (result.rating, result.headline, result.radio) == (rating, headline, True)
    assert result.attempt == radio_link.ADVICE and result.moment == alone.moment is not None
    assert result.warning.startswith('The live log also has a long tracking interruption that is not in this recording.') and OUTSIDE in result.warning
    assert replace(result, warning='') == alone


def test_a_radio_pattern_without_an_interruption_still_leads_the_live_log(tmp_path):
    replay_rows = slipping()
    driver = dict(replay=replay_rows, current=section(tmp_path, session((FOOT, 631, 174))))
    assert v.overview({}, dict(driver, current=None), dict(duration_s=240.), None).rating == v.GOOD
    result = v.overview({}, driver, dict(duration_s=240.), None)
    assert (result.rating, result.device, result.radio, result.moment) == (v.CHECK, WAIST, True, None)
    assert result.headline == f'{WAIST} left tracking 10 times. Missing radio data comes first.'
    assert result.meaning.startswith('The driver bridged these moments, so they do not count as tracking interruptions. '
                                     f'In the half second before {WAIST} started coasting or lost tracking (10 times), ')
    assert result.attempt == radio_link.ADVICE
    assert result.warning == f'A long tracking interruption is not in this recording. It happened at 00:06-00:09. {OUTSIDE}'
    # A device that disconnected keeps its own line.
    replay_rows['timeline'].append(dict(device=HAND, t=50., kind='tracking'))
    replay_rows['timeline'].append(dict(device=HAND, t=55., kind='disconnected'))
    replay_rows['timeline'].sort(key=lambda event: event['t'])
    result = v.overview({}, driver, dict(duration_s=240.), None)
    assert result.radio and result.warning.startswith(
        f'In this recording: {HAND} disconnected at 0:55 and did not come back. A long tracking interruption')
    assert result.device == WAIST and result.facts == (('Tracking interruptions', '0'),)  # the time was the hand's
    ours = slipping()
    ours['timeline'].append(dict(device=WAIST, t=58., kind='disconnected'))
    result = v.overview({}, dict(driver, replay=ours), dict(duration_s=240.), None)
    assert result.device == WAIST and result.facts[0] == ('Disconnected at', '0:58.00')
    # Under a minute lost outside, nothing takes the headline.
    driver['current'] = section(tmp_path, session((FOOT, 631, 25)))
    assert not v.overview({}, driver, dict(duration_s=240.), None).radio


def test_an_interruption_in_the_recording_keeps_its_headline_and_time(tmp_path):
    live = section(tmp_path, session((WAIST, 631, 174)))
    driver = dict(replay=replay_section((100, WAIST, 'lost'), (100.3, WAIST, 'tracking')), current=live)
    result = v.overview({}, driver, dict(duration_s=240.), None)
    assert (result.rating, result.moment) == (v.CHECK, 100.)
    assert result.headline == f'{WAIST} lost tracking for 300 milliseconds.'
    assert result.warning == f'The live log also has a long tracking interruption that is not in this recording. It happened at 00:06-00:09. {OUTSIDE}'


def test_under_a_minute_lost_gets_a_warning_line_and_no_headline(tmp_path):
    live = section(tmp_path, session((WAIST, 631, 25)))
    driver = dict(replay=replay_section(), current=live)
    result = v.overview({}, driver, dict(duration_s=240.), None)
    assert result.rating == v.GOOD and result.headline == 'No tracking interruptions were detected.'
    assert result.warning == ('A long tracking interruption is not in this recording. It happened at 00:06:31-00:06:56. '
                              'The recording covers 01:28-01:32.')
    live = section(tmp_path, session((WAIST, 631, 25), (WAIST, 700, 36)))
    assert v.overview({}, dict(driver, current=live), dict(duration_s=240.), None).headline.startswith(
        'The long tracking interruptions are not in this recording. They happened at 00:06-00:08.')


def test_quiet_when_the_live_log_has_no_long_loss_outside(tmp_path):
    live = section(tmp_path, session((WAIST, 631, 12), (FOOT, 5600, 90), (HAND, 4880, .034)))
    driver = dict(replay=replay_section(), current=live)
    result = v.overview({}, driver, dict(duration_s=240.), None)
    assert result.headline == 'No tracking interruptions were detected.' and not result.warning
    assert v.overview({}, dict(driver, current=None), dict(duration_s=240.), None) == result


def test_sessions_and_home_show_the_same_rating(tmp_path):
    pytest.importorskip('imgui_bundle')
    from test_verify_changes import routine
    from walkthrough.app.sessions import Sessions

    panel = Sessions(tmp_path)
    for name, losses, rating in (('long', [(WAIST, 631, 174)], v.CHECK), ('short', [(WAIST, 631, 25)], v.GOOD),
                                 ('none', [], v.GOOD)):
        data = list(routine(name, 0))
        data[4] = dict(data[4], current=section(tmp_path, session(*losses)))
        home = v.checks(*data, dict(duration_s=100, clips=[], devices={}), None, None)['Tracking']
        panel._remember(name, data)
        assert panel.badges[name][0] == home.rating == rating


def test_a_shared_report_drops_the_time_of_day(tmp_path):
    live = section(tmp_path, session((WAIST, 631, 174)))
    data = dict(replay=replay_section(), current=live, previous=None, recording='private name')
    (tmp_path / 'share').mkdir()
    (tmp_path / 'share' / 'driver_log.json').write_text(json.dumps(data), encoding='utf-8')
    anonymize.apply(tmp_path / 'share', {WAIST: 'Tracker 1', FOOT: 'Tracker 2', HAND: 'Tracker 3'},
                    shared_recording='Shared session')
    shared = json.loads((tmp_path / 'share' / 'driver_log.json').read_bytes())
    assert 'clock_s' not in shared['current'] and shared['current']['recording_window'] == live['recording_window']
    result = v.overview({}, shared, dict(duration_s=240.), None)
    assert result.headline == ('A long tracking interruption is not in this recording. '
                               'It ended 1 h 18 min before the recording began.')
    assert result.facts[:2] == (('Long interruptions in the live log', 'Ended 1 h 18 min before the recording began'),
                                ('This recording covers', '4 min 0 s'))
    assert result.device == 'Tracker 1' and 'ABCDEF' not in json.dumps(shared)


def test_driver_log_places_the_recording_from_a_bug_report(tmp_path):
    log = tmp_path / 'openhouse.txt'
    log.write_text(session((WAIST, 631, 174)), encoding='utf-8')
    cache = tmp_path / 'cache.npz'
    np.savez(cache, info=json.dumps(dict(recording=NAME, capture_start=100.)), states=json.dumps([]), elapsed=240.)
    (tmp_path / 'roommap.json').write_text('{}', encoding='utf-8')
    inputs = replay.Inputs(tmp_path / f'{NAME}.lhraw', tmp_path / 'roommap.json', openhouse_log=log)
    driver_log.run(cache, tmp_path, 'synthetic', inputs=inputs)
    current = json.loads((tmp_path / 'driver_log.json').read_bytes())['current']
    assert current['recording_window'] == dict(start_s=5520., end_s=5760.) and current['clock_s'] == 86160
    assert log_stretch.find(current)['device'] == WAIST
    assert 'The recording covers +92:00 to +96:00 of this log.' in (tmp_path / 'driver_log.html').read_text(encoding='utf-8')
    # A trimmed clip is a slice of the recording. Its place in the log is not known.
    out = tmp_path / 'clip'
    out.mkdir()
    driver_log.run(cache, out, 'synthetic', inputs=replay.Inputs(inputs.recording, inputs.room, openhouse_log=log,
                                                                 clip=dict(start_s=10, end_s=20)))
    assert 'recording_window' not in json.loads((out / 'driver_log.json').read_bytes())['current']


def placed(tmp_path, name, note, *, duration=240., cut_off=False, rows='', until=5759, **options):
    """The live log's part of a report whose log does not name the recording, as some test builds write it."""
    log, info, cache = (tmp_path / each for each in ('openhouse.txt', 'info.txt', 'cache.npz'))
    log.write_text(session((WAIST, 631, 174), marks=rows + line(until, 'light mode LH2')), encoding='utf-8')
    info.write_text(note, encoding='utf-8')
    known = dict(recording=name, capture_start=100., **(dict(cut_off=True) if cut_off else {}))
    np.savez(cache, info=json.dumps(known), states=json.dumps([]), elapsed=duration)
    (tmp_path / 'roommap.json').write_text('{}', encoding='utf-8')
    driver_log.run(cache, tmp_path, 'synthetic', inputs=replay.Inputs(
        tmp_path / f'{name}.lhraw', tmp_path / 'roommap.json', openhouse_log=log, info=info, **options))
    return json.loads((tmp_path / 'driver_log.json').read_bytes())['current']


BEGUN = 'recording-20260102-012800-123456789012'  # 01:28:00, 5520 seconds into this log
KEPT = 'recording-20260102-013200-last'
ON = '\ndevices:\n  LHR-ABCDEF01 tracker VIVE Tracker 3.0 MV: connected, tracking\n'


def off_from(t):
    return ''.join(line(t, f'{device}: {device} disconnected') for device in (WAIST, FOOT, HAND))


# No device is on when the recording begins. The first one tracks 40 seconds later.
LATE = off_from(5000) + line(5560, f'{FOOT}: {FOOT}: uninitialized -> tracking')


@pytest.mark.parametrize('name,saved,options', [
    (BEGUN, '01:32:01', {}),
    (BEGUN, '01:32:01', dict(cut_off=True)),  # all of it is there up to the save
    (BEGUN, '01:32:44', {}),                  # the report was saved some time after the recording
    (BEGUN, '01:52:01', dict(until=6960)),
    (BEGUN, '01:32:01', dict(rows=LATE)),     # its length says that it began with the time in its name
    (KEPT, '01:32:03', {}),
    (KEPT, '01:52:03', dict(until=6960)),
    ('dance', '01:32:01', {}),                # a repacked report: info.txt still has the name
])
def test_the_name_of_a_recording_places_it_in_a_log_that_does_not_name_it(tmp_path, name, saved, options):
    note = f'openhouse 1.0.5\nsaved 2026-01-02 {saved}\nrecording: {BEGUN}.lhraw\n{ON}'
    current = placed(tmp_path, name, note, **options)
    assert current['recording_window'] == dict(start_s=5520.5, end_s=5760.5) and current['clock_s'] == 86160
    result = v.overview({}, dict(replay=replay_section(), current=current), dict(duration_s=240.), None)
    assert result.headline == ('A long tracking interruption is not in this recording. It happened at 00:06-00:09. '
                               'The recording covers 01:28-01:32.')


@pytest.mark.parametrize('name,saved,options', [
    (BEGUN, '01:32:44', dict(rows=LATE)),     # it began with the first device
    (BEGUN, '01:52:01', dict(rows=LATE, until=6960)),
    (BEGUN, '01:31:01', {}),                  # saved before it can have ended
    (BEGUN, None, {}),
    (BEGUN, '01:32:01', dict(clip=dict(start_s=10, end_s=20))),
    (KEPT, '01:32:03', dict(cut_off=True)),   # its last report is not the moment of saving
    (KEPT, '01:52:03', dict(rows=off_from(5700), until=6960)),  # it ends with the last device
    ('dance', '01:32:01', {}),
    ('recording-20260101-235400', '23:58:01', {}),  # before this log began: another SteamVR run
    ('recording-20260102-033200', '03:36:01', {}),  # and after it
])
def test_a_recording_that_is_not_placed_for_certain_gets_no_minutes(tmp_path, name, saved, options):
    day = '2026-01-01' if saved and saved > '20' else '2026-01-02'
    note = 'openhouse 1.0.5\n' + (f'saved {day} {saved}\n' if saved else '') + ON
    current = placed(tmp_path, name, note, **options)
    assert 'recording_window' not in current and log_stretch.find(current) is None
    assert findings.tracking('current', current).observation.endswith('This may be outside the recorded minutes.')


def test_everything_off_at_the_save_leaves_the_last_minutes_unplaced(tmp_path):
    note = f'saved 2026-01-02 01:32:03\n{ON}'
    for folder, text, rows, known in (('on', note, '', True),
                                      ('off', note.replace(': connected', ': disconnected'), off_from(5700), False)):
        (tmp_path / folder).mkdir()
        assert ('recording_window' in placed(tmp_path / folder, KEPT, text, rows=rows)) == known


def test_when_a_device_tracks_in_the_log():
    def at(t, device, kind, previous=None):
        return dict(device=device, t=t, kind=kind, **(dict(previous=previous) if previous else {}))

    rows = [at(10, FOOT, 'lost', 'tracking'), at(12, FOOT, 'reacquiring on'), at(20, FOOT, 'reacquired'),
            at(30, FOOT, 'disconnected'), at(None, FOOT, 'tracking'), at(50, WAIST, 'tracking', 'uninitialized')]
    # The log began in the middle of a session: the first change tells the state before it.
    assert [log_stretch.tracked_from(rows, t) for t in (-5, 0, 9, 10, 15, 20, 29, 30, 50, 60)] == [
        20, 0, 9, 20, 20, 20, 29, 50, 50, 60]
    assert log_stretch.tracked_from(rows[:4], 30) is None and log_stretch.tracked_from([], 5) is None


SAID = findings.BEFORE, findings.AFTER, findings.PARTLY, findings.UNPLACED


@pytest.mark.parametrize('loss,said', [
    ((1000, 95), findings.BEFORE), ((5500, 20), findings.BEFORE), ((5510, 40), findings.PARTLY), ((5600, 40), ''),
    ((5700, 95), findings.PARTLY), ((5760, 9), findings.AFTER), ((5400, 900), findings.PARTLY)])
@pytest.mark.parametrize('plain', [True, False])
def test_a_finding_of_the_live_log_says_whether_the_recording_has_it(tmp_path, loss, said, plain):
    live = section(tmp_path, session((WAIST, *loss)))
    row = findings.tracking('current', live, plain)
    assert row.device == WAIST and [text for text in SAID if text in row.observation] == [said] * bool(said)
    assert (row.test == log_stretch.ADVICE) == (said in (findings.BEFORE, findings.AFTER))
    # The minutes are not known.
    del live['recording_window']
    assert findings.UNPLACED in findings.tracking('current', live, plain).observation


def test_a_device_that_never_came_back_was_lost_in_the_recording_too(tmp_path):
    gone = line(5000, f'{WAIST}: {WAIST}: tracking -> lost')
    assert findings.tracking('current', section(tmp_path, session() + gone)).observation.endswith(findings.PARTLY)
    off = section(tmp_path, session() + gone + line(5100, f'{WAIST}: {WAIST} disconnected'))
    assert findings.tracking('current', off).observation.endswith(findings.BEFORE)


def test_other_findings_of_the_live_log_say_it_too(tmp_path):
    rejected = f'{WAIST}: base ABCD0001: 12 well-lit frames rejected in a row (gravity tilt over limit, 5 sensor rows)'
    unused = f'{WAIST}: light diagnostics (60 s): 100 frames, 10 used, 0 too late, 80 not used otherwise'
    log = tmp_path / 'openhouse.txt'
    log.write_text(session(marks=line(1000, rejected) + line(1000, unused)), encoding='utf-8')
    live = driver_log.breakdown(driver_log.log_rows(log, False))
    skipped = list(findings.light_use('current', live, plain=True))[-1]
    assert 'skipped 80 of 100' in skipped.observation
    assert 'when tracking was steady' in skipped.test and 'less likely' in skipped.test
    for window, said in ((None, findings.UNPLACED), (dict(start_s=2000., end_s=3000.), findings.BEFORE),
                         (dict(start_s=500., end_s=3000.), ''), (dict(start_s=100., end_s=900.), findings.AFTER)):
        rows = list(findings.light_use('current', dict(live, recording_window=window)))
        assert len(rows) == 2
        for row in rows:
            assert [text for text in SAID if text in row.observation] == [said] * bool(said), row


@pytest.mark.parametrize('start,length,when', [
    (1000, 95, 'It ended 1 h 13 min before the recording began.'),
    (5460, 59.8, 'It ended right before the recording began.'),
    (5400, 200, 'It began 2 min 0 s before the recording did.'),
    (5400, 600, 'It began 2 min 0 s before the recording and went on for 4 min 0 s after it.'),
    (5700, 101, 'It went on for 41 seconds after the recording ended.'),
    (5761, 95, 'It began 1 second after the recording ended.'),
])
def test_without_the_time_of_day_it_says_how_far_from_the_recording(tmp_path, start, length, when):
    live = section(tmp_path, session((WAIST, start, length)))
    del live['clock_s']
    assert log_stretch.headline(log_stretch.find(live)).partition(' this recording. ')[2] == when


def test_a_time_shorter_than_a_minute_has_its_seconds(tmp_path):
    """It read 01:31-01:32, or even 01:31-01:31."""
    found = log_stretch.find(section(tmp_path, session((WAIST, 1000, 25)), duration=3.9))
    assert log_stretch.headline(found).endswith('It happened at 00:12:40-00:13:05. The recording covers 01:31:56-01:32:00.')


def test_a_replay_that_cannot_be_judged_stays_marked_and_gets_the_warning(tmp_path):
    live = section(tmp_path, session((WAIST, 631, 174)))
    result = v.overview({}, dict(replay=None, current=live), dict(duration_s=240.), None)
    assert result.rating == v.UNKNOWN and result.headline == "We can't tell how well tracking worked."
    assert result.warning.startswith('A long tracking interruption is not in this recording. It happened at 00:06-00:09.')


def test_app_draws_the_lead_on_home_and_overview(tmp_path):
    pytest.importorskip('imgui_bundle')
    from test_app_safety import frames
    from walkthrough.app import finding
    from walkthrough.app.demo import make_result
    from walkthrough.app.main import App

    app = App(tmp_path, tmp_path)
    with frames(app) as render:
        app.load(make_result(tmp_path / 'example'))
        live = section(tmp_path, session((WAIST, 631, 174), (WAIST, 900, 30)))
        own = replace(app.data.cards['Tracking'], rating=v.CHECK, moment=None, clip=None)
        lead = v.outside_recording(own, live, app.data.body)
        assert lead.headline.startswith('The long tracking interruptions are not in this recording.')
        assert lead.warning.startswith('In this recording: Your right foot lost tracking for 4 seconds.')
        app.data.cards['Tracking'] = lead
        for tab in ('Home', 'Overview'):
            app.tab = tab
            render()
            assert app.tab == tab and not app.draw_failures and not app.error
        # The timeline has no picture of a loss outside the recording.
        assert finding._overview(app).actions[0].label == 'Open full report'
        app.data.cards['Tracking'] = own
        assert finding._overview(app).actions[0].label == 'Show on timeline'


def test_the_maps_start_with_a_recorded_tracker_when_the_live_log_names_another(tmp_path, monkeypatch):
    """A tracker that was switched off before the last minutes were saved has no path and no positions."""
    pytest.importorskip('imgui_bundle')
    from test_app_safety import frames, press
    from walkthrough.app import tips
    from walkthrough.app.demo import make_result
    from walkthrough.app.main import App
    from walkthrough.app.panels import PanelData

    result = make_result(tmp_path / 'example')
    data = PanelData.load(result)
    own = replace(data.cards['Tracking'], rating=v.CHECK, moment=None, clip=None)
    lead = v.outside_recording(own, section(tmp_path, session((WAIST, 631, 174))), data.body)
    assert lead.live and lead.device == WAIST and WAIST not in data.body['devices']
    app, shown, opened = App(tmp_path, tmp_path), [], []
    text = tips.text
    monkeypatch.setattr(tips, 'text', lambda label: (shown.append(label), text(label)))
    monkeypatch.setattr(app, 'open_report', opened.append)
    for first in ('Tracker map', '3D room'):
        data.cards['Tracking'] = lead
        app.load(result, data)
        assert app.map_device is None and app.focus_device is None
        with frames(app) as render:
            app.navigate(first)
            render()
            if first == 'Tracker map':
                assert app.map_device in data.body['devices']
                app.navigate('3D room')
                render()
            press(render, 'My movement')
            assert not app.draw_failures and not app.error
    assert not [line for line in shown if 'unavailable' in line]
    assert len(opened) == 2 and not [page for page in opened if 'missing' in page]
    data.cards['Tracking'] = replace(own, device=next(iter(data.body['devices'])))
    app.load(result, data)
    assert app.map_device == app.focus_device == next(iter(data.body['devices']))  # a recorded one is still selected


def test_the_index_says_when_the_headline_comes_from_the_live_log(tmp_path):
    from walkthrough import findings

    live = section(tmp_path, session((WAIST, 631, 174)))
    replayed = v.overview({}, dict(replay=replay_section(), current=None), dict(duration_s=240.), None)
    lead = v.overview({}, dict(replay=replay_section(), current=live), dict(duration_s=240.), None)
    page = findings._intro(replayed, dict(clips=[]), dict(devices={}))
    assert '&nbsp; Replay tracking' in page and 'Show on timeline' in page
    page = findings._intro(lead, dict(clips=[]), dict(devices={}))
    assert '&nbsp; Live log' in page and 'Replay tracking' not in page and 'timeline.html' not in page


def held(device, start, length):
    """A return that openhouse holds in place first: it logs REACQUIRED, but no "lost -> tracking"."""
    return (line(start, f'{device}: {device}: coasting -> lost')
            + line(start + length, f'{device}: {device}: ----- REACQUIRED base ABCD0001 distance 2.00m (located) -----')
            + line(start + length, f'{device}: {device}: reacquire plausibility held (body, speed 0.02 m/s)')
            + line(start + length + .35, f'{device}: {device}: reacquire plausibility accepted at timeout; gliding'))


def test_a_held_return_ends_the_loss(tmp_path):
    rows = (held(WAIST, 1000, 25) + lost(FOOT, 1010, 5) + held(WAIST, 1100, 3) + lost(WAIST, 1200, 2)
            + line(1300, f'{WAIST}: {WAIST}: light keeps arriving but none fits the pose: reacquiring')
            + line(1301, f'{WAIST}: {WAIST}: ----- REACQUIRED base ABCD0001 distance 2.00m (located) -----')
            + held(HAND, 1400, 1) + line(1402, f'{HAND}: {HAND} disconnected')
            + line(1500, f'{FOOT}: {FOOT}: coasting -> lost') + line(1501, f'{FOOT}: {FOOT} disconnected'))
    found = section(tmp_path, session(marks=rows + line(5760, f'saved the last minutes: C:/data/recordings/{NAME}.lhraw')))
    assert [(row['device'], row['start_s'], row['duration_s']) for row in found['losses']] == [
        (WAIST, 1000, 25), (FOOT, 1010, 5), (WAIST, 1100, 3), (WAIST, 1200, 2), (HAND, 1400, 1), (FOOT, 1500, None)]
    assert 'disconnected_s' not in found['losses'][4] and found['losses'][5]['disconnected_s'] == 1501
    # The timeline shows what the log says, without the added ends.
    assert not any(row['kind'] == 'tracking' and row['t'] == 1025 for row in found['timeline'])
    assert log_stretch.find(found)['device'] == WAIST


def test_a_replay_loss_still_ends_only_at_tracking():
    rows = [dict(device=WAIST, t=1., kind='tracking'), dict(device=WAIST, t=2., kind='lost'),
            dict(device=WAIST, t=3., kind='reacquired', base='LHB-ABCDEF01'), dict(device=WAIST, t=5., kind='tracking')]
    assert [row['duration_s'] for row in driver_log.losses(rows, [], True)] == [3.]
    assert [row['duration_s'] for row in driver_log.losses(rows, [], False)] == [3.]
    assert [row['duration_s'] for row in driver_log.losses(rows[:-1], [], True)] == [None]
    assert [row['duration_s'] for row in driver_log.losses(rows[:-1], [], False)] == [1.]


def test_devices_held_on_return_are_not_dark(tmp_path):
    rows = held(WAIST, 1000, 5) + held(FOOT, 1000, 5) + held(HAND, 1000, 5) + line(1100, f'{HAND}: {HAND} disconnected')
    assert log_stretch._dark(section(tmp_path, session(marks=rows))) == [(1000, 1005)]


def test_separate_moments_on_both_sides_are_not_partly_in_the_recording():
    log = dict(recording_window=dict(start_s=100., end_s=200.))

    def said(*times, **options):
        return findings.beside_recording('current', log, times, **options)

    assert said(50., 250.) == findings.PARTLY  # one interruption from the first to the second
    assert said(50., 250., moments=True) == findings.AROUND
    assert said(50., 150., 250., moments=True) == findings.PARTLY
    assert said(120., 150., moments=True) == '' and said(20., 50., moments=True) == findings.BEFORE
