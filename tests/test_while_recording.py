"""The report's "While you recorded" numbers: data, page, findings, sharing, the desktop app and MCP."""

import copy
import gzip
import json
from pathlib import Path

import numpy as np
import pytest

from fixtures.make_synthetic import DEVICES, cache_arrays, save_cache
from test_cli import check_links, run_cli  # noqa: F401
from test_driver_sidecar import HUGE, event, moving, odd, pose, write
from walkthrough import anonymize, driver_log, driver_sidecar as ds, findings

HEAD, HAND = DEVICES
PRIVATE_FOLDER = '\\'.join(('C:', 'Users', 'someone', 'AppData', 'Local'))  # as the driver logs its own paths
START = 100.  # the synthetic cache and capture start here


def session(seconds=60., start=START):
    """A hand that coasts twice and jumps once, next to a head that stays tracked."""
    rows = []
    for i in range(round(seconds * 100)):
        t = start + i / 100
        rows.append(pose(t, HEAD, (0, 1.7, 0)))
        coasting = 1000 <= i < 1300 or 2000 <= i < 2080
        rows.append(pose(t, HAND, (.3 + (.25 if i >= 4000 else 0), 1.1, 0), result=201 if coasting else 200))
    rows.append(event(start + 5, 'room solve: 20 keyframes (0 rejected), 900 samples, rms 210 urad, 5 iterations, '
                                 '40 ms'))
    rows.append(event(start + 5, 'room solve: moved 1.5 mm 0.02 deg since last; next in 1.0 s'))
    rows.append(event(start + 6, f'read stamp trace to {PRIVATE_FOLDER}/openhouse/recordings/x.gz', 'INFO'))
    return rows


def cache(tmp_path, *, elapsed=60.):
    info, arrays = cache_arrays(10)
    return save_cache(tmp_path / 'cache.npz', info, dict(arrays, states=json.dumps([]), elapsed=elapsed))


def built(tmp_path, rows=None, **options):
    sidecar = write(tmp_path / 'recording.driver.jsonl.gz', session() if rows is None else rows)
    out = tmp_path / 'out'
    driver_log.run(cache(tmp_path, **options), out, 'synthetic', sidecar=sidecar)
    return json.loads((out / 'driver_log.json').read_bytes()), (out / 'driver_log.html').read_text(encoding='utf-8')


def test_report_keeps_the_live_numbers(tmp_path):
    data, page = built(tmp_path)
    live = data['while_recording']
    assert live['span_s'] == 59.99 and live['recording_offset_s'] == 0. and live['complete'] is True
    assert live['uncovered_s'] == .01
    assert live['pose_rows'] == 12000 and list(live['devices']) == [HEAD, HAND]
    hand = live['devices'][HAND]
    assert hand['coasting_s'] == 3.8 and hand['coasting_episodes'] == 2 and hand['longest_coasting_s'] == 3.
    assert hand['jumps'] == 1 and hand['largest_jump_m'] == .25 and hand['lost_s'] == 0. and hand['lost_episodes'] == 0
    assert hand['longest_coasting'] == [dict(t=10., duration_s=3.), dict(t=20., duration_s=.8)]
    assert hand['largest_jumps'] == [dict(t=40., distance_m=.25)]
    assert live['devices'][HEAD]['coasting_s'] == 0. and live['devices'][HEAD]['jumps'] == 0
    assert hand['tracking_s'] == 56.19 and hand['starting_s'] == hand['off_s'] == hand['unknown_s'] == 0.
    assert live['room'] == dict(solves=1, largest_move_mm=1.5, largest_turn_deg=.02, largest_rms_urad=210.,
                                frame_changes=0)
    assert ds.usable(live) is live
    assert 'someone' not in json.dumps(data) and 'someone' not in page
    assert 'id="while-recording"' in page and 'id="while-recording-1"' in page
    assert ds.DIFFERENCE in page and 'Recording 0:40.0' in page and '25 cm' in page
    assert ('The room solver ran 1 time while you recorded. Its result moved by up to 1.5 mm from one run to the '
            'next.') in page


def test_without_the_driver_log_nothing_changes(tmp_path):
    plain = tmp_path / 'plain'
    driver_log.run(cache(tmp_path), plain, 'synthetic')
    before = json.loads((plain / 'driver_log.json').read_bytes())
    assert 'while_recording' not in before
    page = (plain / 'driver_log.html').read_text(encoding='utf-8')
    assert 'while-recording' not in page and ds.TITLE not in page
    # A log without a pose or a state change, as the demo and older tests write it, shows nothing either.
    radio_only = [event(START + 1, f'{HAND}: connected to receiver TEST-RADIO-A', 'INFO')]
    for name, rows in (('radio', radio_only), ('empty', [])):
        folder = tmp_path / name
        folder.mkdir()
        data, text = built(folder, rows)
        assert {key: value for key, value in data.items() if key != 'walkthrough_sha256'} == \
               {key: value for key, value in before.items() if key != 'walkthrough_sha256'}
        assert text == page
    driver = dict(replay=None, current=None, previous=None, origin_one_keyframe=[])
    assert list(findings.while_recording(driver)) == [] and ds.render(driver) == ''


@pytest.mark.parametrize('line', [
    odd(t=START + 30, p=[1e200, 1, 0]), odd(t=HUGE), odd(t=START + 30, result=HUGE),
    odd(t=START + 30, pose='LHR-\ud800'), event(START + 30, f'room solve: moved {"9" * 400} mm 0.1 deg since last'),
])
def test_one_odd_row_costs_only_itself(tmp_path, line):
    for name in ('good', 'odd'):
        (tmp_path / name).mkdir()
    good, page = built(tmp_path / 'good')
    rows = session()
    data, text = built(tmp_path / 'odd', rows[:6000] + [line] + rows[6000:])
    assert data['while_recording'] == good['while_recording'] and text == page


@pytest.mark.parametrize('content', [b'not gzip', gzip.compress(b'{"poll":true,"t":1.5}\n' * 9)[:-12],
                                     gzip.compress(b'x' * (3 << 20))])
def test_a_log_that_cannot_be_read_is_not_called_missing(tmp_path, content):
    path = tmp_path / 'recording.driver.jsonl.gz'
    path.write_bytes(content)
    driver_log.run(cache(tmp_path), tmp_path / 'out', 'synthetic', sidecar=path)
    data = json.loads((tmp_path / 'out' / 'driver_log.json').read_bytes())
    assert data['while_recording'] == dict(failed=True) and ds.read(path) is None
    assert findings.notices(data, dict(pairs=[1]), {}, None) == [ds.UNREADABLE]


@pytest.mark.parametrize('step', ['_read', 'summarize', 'usable', 'statement', '_page'])
def test_whatever_fails_in_the_driver_log_the_report_goes_on(tmp_path, monkeypatch, step):
    def fail(*args, **kwargs):
        raise RuntimeError('zqprivate')

    monkeypatch.setattr(ds, step, fail)
    data, page = built(tmp_path)
    monkeypatch.undo()
    # The section is left out, and one sentence says so. The replay's part of the page is as without the log.
    assert data['while_recording'] == dict(failed=True)
    assert ds.usable(data['while_recording']) is None and ds.failed(data['while_recording'])
    assert page.count(ds.UNREADABLE) == 1 and page.count('while-recording') == 1 and 'zqprivate' not in page
    section = f'<section id="while-recording"><h2>While you recorded</h2><p>{ds.UNREADABLE}</p></section>'
    assert driver_log.render(data) == driver_log.render(dict(data, while_recording=None)) + section
    driver = dict(data, current=None)
    assert list(findings.while_recording(driver)) == []
    assert findings.notices(driver, dict(pairs=[1]), {}, None) == [ds.UNREADABLE]


def test_cancel_is_no_failure(tmp_path):
    from walkthrough import replay

    path = write(tmp_path / 'recording.driver.jsonl.gz', moving(1.))
    with pytest.raises(replay.RunCancelled):
        ds.report(path, START, cancel=lambda: True)


def test_log_on_another_clock_keeps_its_own_times(tmp_path):
    data, page = built(tmp_path, session(start=START + 90000))
    assert data['while_recording']['recording_offset_s'] is None
    assert 'Log +40.0 s' in page and 'Recording 0:40' not in page


def test_the_page_places_the_log_in_the_recording_and_says_when_it_is_cut_off(tmp_path):
    _, page = built(tmp_path, session(start=START + 5))
    assert 'Recording 0:45.0' in page and 'cut off' not in page  # 40 s into a log that starts 5 s late
    rows = session()
    path = write(tmp_path / 'cut.driver.jsonl.gz', rows, cut=40)
    driver_log.run(cache(tmp_path), tmp_path / 'cut', 'synthetic', sidecar=path)
    page = (tmp_path / 'cut' / 'driver_log.html').read_text(encoding='utf-8')
    assert 'The driver log is cut off or damaged, so part of the session can be missing here.' in page


def calm(seconds, **options):
    """A log in which nothing went wrong. The gzip file of a cut one has lost its end."""
    return [pose(START + i / 100, HEAD, (0, 1.7, 0)) for i in range(round(seconds * 100))], options


@pytest.mark.parametrize('log,elapsed,early', [
    (calm(57., cut=40), 1200., True),      # a log damaged after its first minute
    (calm(3., cut=40), 30., True),
    (calm(57., cut=40), 57., False),       # cut as the recording ended, as in a report saved while recording
    (calm(57.), 1200., False),             # whole: nothing was given to SteamVR after its last row
    (calm(57.), 57., False),
])
def test_a_log_that_stops_early_gets_no_clean_bill(tmp_path, log, elapsed, early):
    rows, options = log
    path = write(tmp_path / 'recording.driver.jsonl.gz', rows, **options)
    driver_log.run(cache(tmp_path, elapsed=elapsed), tmp_path / 'out', 'synthetic', sidecar=path)
    data = json.loads((tmp_path / 'out' / 'driver_log.json').read_bytes())
    live = data['while_recording']
    assert live['complete'] is not bool(options) and 1 < live['span_s'] < 57
    assert live['uncovered_s'] == pytest.approx(elapsed - live['span_s'], abs=.02) and ds.usable(live) is live
    row, = findings.while_recording(data)
    if early:
        assert row.state == findings.UNKNOWN and row.observation == f'{ds.CLEAN} {ds.STOPS_EARLY}'
        assert row.test == findings.REST_TEST and 'Nothing to do' not in row.test
    else:
        assert row.state == findings.CLEAR and row.observation == ds.CLEAN
        assert row.test == 'Nothing to do. This is what the driver reported live while you recorded.'


def test_a_log_that_stops_early_is_said_next_to_other_rows_and_when_nobody_can_tell(tmp_path):
    live = dict(away_for({HEAD: on(30.), HAND: on(26., coasting_s=4., coasting_episodes=1)}), complete=False)
    for unknown in (live, dict(live, uncovered_s=None), dict(live, uncovered_s=3.)):  # the first is an older section
        assert ds.usable(unknown) is unknown and ds.stops_early(unknown)
        first, second = lines(unknown)
        assert first[1] == HAND and second == (findings.UNKNOWN, '', ds.STOPS_EARLY)
    assert not ds.stops_early(dict(live, uncovered_s=2.9)) and len(lines(dict(live, uncovered_s=2.9))) == 1
    assert not ds.stops_early(dict(live, complete=True, uncovered_s=900.))
    # A device that was off has its own advice. The missing part still needs one.
    row, = findings.while_recording(dict(while_recording=dict(live, devices={HEAD: on(30.), HAND: on(10., off_s=20.)}),
                                         replay=None))
    assert row.observation.endswith(ds.STOPS_EARLY) and row.test == f'{findings.AWAY_TEST} {findings.REST_TEST}'
    # The clocks do not match, so the end of the recording cannot be found in the log.
    path = write(tmp_path / 'recording.driver.jsonl.gz', calm(57.)[0], cut=40)
    found = ds.report(path, START + 90000, 57.)
    assert found['uncovered_s'] is None and ds.stops_early(found)
    assert ds.report(path, START)['uncovered_s'] is None


def replay_section(*changes):
    return driver_log.breakdown([], [[START + t, device, state] for t, device, state in changes])


def test_one_statement_for_each_affected_tracker(tmp_path):
    data, _ = built(tmp_path)
    driver = dict(replay=None, current=None, previous=None, origin_one_keyframe=[],
                  while_recording=data['while_recording'])
    row, = findings.while_recording(driver)
    assert row.device == HAND and row.state == findings.FINDING and row.source == 'While you recorded'
    assert row.observation == ('While you recorded, this device was coasting for 3.8 of 60 seconds and jumped '
                               '1 time, by up to 25 cm.')
    assert row.test == findings.LIVE_TEST
    assert row.target == 'driver_log.html#while-recording-1'
    # Next to the replay's number for the same tracker.
    driver['replay'] = replay_section((0, HEAD, 'tracking'), (0, HAND, 'tracking'), (10, HAND, 'coasting'),
                                      (11.5, HAND, 'tracking'), (30, HEAD, 'tracking'))
    row, = findings.while_recording(driver)
    assert row.observation.endswith('by up to 25 cm. In the replay it coasts for 1.5 seconds.')
    driver['replay'] = replay_section((0, HEAD, 'tracking'), (0, HAND, 'tracking'))
    assert next(findings.while_recording(driver)).observation.endswith(
        'In the replay it does not coast or lose tracking.')
    # In the overview list, in plain words, with the tracker named by the row.
    body = dict(devices={HEAD: dict(guess='head'), HAND: dict(guess='right hand')})
    listed = findings.summarize(body, dict(devices={}), dict(bases={}), dict(pairs=[]), driver, plain=True)
    shown = [(finding, who) for finding, who, _ in listed if finding.source == 'While you recorded']
    assert len(shown) == 1 and shown[0][0].state == 'Worth checking' and shown[0][1] == f'Possibly your right hand ({HAND})'


def test_a_clean_session_says_so_and_many_trackers_stay_short(tmp_path):
    rows = [pose(START + i / 100, HEAD, (0, 1.7, 0)) for i in range(3000)]
    data, _ = built(tmp_path, rows)
    driver = dict(replay=None, while_recording=data['while_recording'])
    row, = findings.while_recording(driver)
    assert row.state == findings.CLEAR and not row.device
    assert row.observation == ds.CLEAN
    live = copy.deepcopy(data['while_recording'])
    hand = dict(live['devices'][HEAD], coasting_s=4., coasting_episodes=2, longest_coasting_s=3.)
    live['devices'] = {f'LHR-ABCDEF{i:02}': dict(hand, jumps=i, largest_jump_m=.1 if i else None) for i in range(6)}
    rows = list(findings.while_recording(dict(replay=None, while_recording=live)))
    assert [row.device for row in rows] == [f'LHR-ABCDEF{i:02}' for i in (5, 4, 3)]  # the most jumps first
    assert rows[-1].observation.endswith('3 more devices coasted, lost tracking or jumped too.')
    assert 'more device' not in rows[0].observation


def test_a_long_loss_is_named_before_trackers_with_a_small_jump():
    small = [f'LHR-ABCDEF{i:02}' for i in range(4)]
    rows = {serial: on(3599.8, coasting_s=.2, coasting_episodes=1, jumps=1, largest_jump_m=.06) for serial in small}
    live = dict(away_for({**rows, HAND: on(3000., lost_s=600., lost_episodes=1),
                          'LHR-1A2B3C4D': on(3580., lost_s=20., lost_episodes=1)}), span_s=3600.)
    assert [device for _, device, _ in lines(live)] == [HAND, 'LHR-1A2B3C4D', small[0]]
    assert 'lost tracking for 10.0 minutes' in lines(live)[0][2]
    assert lines(live)[2][2].endswith('3 more devices coasted, lost tracking or jumped too.')
    # A short loss is no reason to go first.
    live['devices']['LHR-1A2B3C4D'] = on(3595.1, lost_s=4.9, lost_episodes=1)
    assert [device for _, device, _ in lines(live)] == [HAND, *small[:2]]


def on(tracking, **fields):
    """The live numbers of one device, as summarize() writes them."""
    return dict(dict(pose_rows=100, tracking_s=tracking, coasting_s=0., coasting_episodes=0, longest_coasting_s=0.,
                     lost_s=0., lost_episodes=0, starting_s=0., off_s=0., unknown_s=0., jumps=0, largest_jump_m=None,
                     longest_coasting=[], longest_lost=[], largest_jumps=[]), **fields)


def lines(live, replay=None):
    return [(row.state, row.device, row.observation)
            for row in findings.while_recording(dict(replay=replay, while_recording=live))]


def away_for(rows):
    return dict(span_s=30., recording_offset_s=0., complete=True, pose_rows=9, room={}, devices=rows)


def test_time_off_is_said_without_blame(tmp_path):
    # Nothing was heard of the hand for 20 of 30 seconds. That is no clean bill, and no fault either.
    rows = (moving(29.99, serial=HEAD, start=START) + moving(5., serial=HAND, start=START)
            + [pose(START + 5, HAND, valid=0, connected=0, result=1)] + moving(5., serial=HAND, start=START + 25))
    data, page = built(tmp_path, rows)
    live = data['while_recording']
    assert lines(live) == [(findings.UNKNOWN, '', (
        'No device jumped, or coasted or lost tracking for a second or more while it was on. 1 device was off, out of '
        'wireless reach or searching for its position for some or all of the recording.'))]
    row, = findings.while_recording(data)
    assert row.test == findings.AWAY_TEST and row.test.startswith('Nothing to do if you switched it off')
    assert row.target == 'driver_log.html#while-recording'
    assert ds.statement(live, live['devices'][HAND]) == (
        'While you recorded, this device did not coast, lose tracking or jump while it was on. It was off or out of '
        'wireless reach for 20.0 of 30 seconds.')
    cells = page[page.index('id="while-recording-1"'):]
    cells = cells[:cells.index('</tr>')]
    assert cells.count('<td>') == 11 and '<td>10.0</td>' in cells and '<td>20.0</td>' in cells
    for word in ('Tracked (s)', 'Searching (s)', 'Off or out of reach (s)'):
        assert f'>{word}</th>' in page
    assert 'turned off in openhouse' in page and 'no fault' in page


def test_a_device_that_was_never_found_is_shown(tmp_path):
    data, page = built(tmp_path, moving(30., serial=HEAD, start=START)
                       + moving(30., serial=HAND, start=START, valid=0, result=1))
    (state, _, text), = lines(data['while_recording'])
    assert state == findings.UNKNOWN and '1 device was off, out of wireless reach or searching' in text
    assert 'id="while-recording-1"' in page
    live = data['while_recording']
    assert ds.statement(live, live['devices'][HAND]) == (
        'While you recorded, this device was on for 30.0 seconds, but the driver did not find its position.')


def test_coasting_counts_against_the_time_the_device_was_on():
    live = dict(span_s=2520.5)
    row = on(10.1, coasting_s=3.9, coasting_episodes=4, lost_s=15., lost_episodes=1, starting_s=8.8, off_s=2482.7,
             jumps=1, largest_jump_m=.057)
    assert ds.statement(live, row) == (
        'While you recorded, this device was coasting for 3.9 of the 38 seconds it was on, lost tracking for 15.0 '
        'seconds and jumped 1 time, by up to 6 cm. It was off or out of wireless reach for 41.4 of 42.0 minutes '
        'and searching for its position for 8.8 seconds.')
    # Searching is time on.
    row = on(1200., coasting_s=30., coasting_episodes=9, starting_s=490.5, off_s=800.)
    assert ds.statement(live, row) == (
        'While you recorded, this device was coasting for 30.0 seconds of the 28.7 minutes it was on. It was off or '
        'out of wireless reach for 13.3 of 42.0 minutes and searching for its position for 8.2 minutes.')
    # A few seconds at the start are normal, and not worth words.
    assert ds.statement(live, on(2516.6, coasting_s=2., off_s=.9, starting_s=1.)) == (
        'While you recorded, this device was coasting for 2.0 seconds of 42.0 minutes.')
    # The log can be silent too. That is said as it is.
    assert ds.statement(live, on(520.5, unknown_s=2000.)) == (
        'While you recorded, this device did not coast, lose tracking or jump while it was on. The driver log has '
        'nothing about it for 33.3 minutes.')


@pytest.mark.parametrize('span,seconds,said', [(3600., 4.9, False), (3600., 5., True), (30., 2.9, False),
                                               (30., 3., True), (4., .9, False), (4., 1., True)])
@pytest.mark.parametrize('key', ['off_s', 'starting_s', 'unknown_s'])
def test_when_a_device_was_away_for_clearly_part_of_the_session(key, span, seconds, said):
    live = dict(away_for({HEAD: on(span), HAND: on(span - seconds, **{key: seconds})}), span_s=span)
    (state, _, text), = lines(live)
    assert (state != findings.CLEAR) == said and (text != ds.CLEAN) == said
    assert ('The driver log has gaps, so part of the recording is not known.' in text) == (
        said and key == 'unknown_s')
    page = ds.render(dict(while_recording=live))
    assert ('Time it says nothing about is not in the table' in page) == (said and key == 'unknown_s')
    assert ('1 device was off' in text) == (said and key != 'unknown_s')


def test_devices_that_were_off_are_named_next_to_the_affected_ones():
    names = [f'LHR-ABCDEF{i:02}' for i in range(4)]
    live = away_for({names[0]: on(26., coasting_s=4., coasting_episodes=1), names[1]: on(10., off_s=20.),
                     names[2]: on(8., starting_s=2., off_s=20.), names[3]: on(29., off_s=1.)})
    first, second = lines(live)
    assert first[:2] == (findings.FINDING, names[0])
    assert second == (findings.UNKNOWN, '', '2 other devices were off, out of wireless reach or searching for their '
                                            'position for some or all of the recording.')
    # An affected device tells its own time away, and is not counted again.
    live['devices'][names[0]].update(tracking_s=6., off_s=20.)
    first, second = lines(live)
    assert first[2].endswith('It was off or out of wireless reach for 20.0 of 30 seconds.')
    assert second[2].startswith('2 other devices')
    assert [serial for serial, _ in ds.notable(live)] == names[:3]


def test_wording():
    live = dict(span_s=62.)
    row = on(48.2, coasting_s=13.8, coasting_episodes=54, longest_coasting_s=1.3, jumps=35, largest_jump_m=.42)
    assert ds.statement(live, row) == ('While you recorded, this device was coasting for 13.8 of 62 seconds and '
                                       'jumped 35 times, by up to 42 cm.')
    assert ds.statement(live, dict(row, tracking_s=45.7, lost_s=2.5, lost_episodes=3)) == (
        'While you recorded, this device was coasting for 13.8 of 62 seconds, lost tracking 3 times (2.5 seconds '
        'in all) and jumped 35 times, by up to 42 cm.')
    quiet = on(62.)
    assert ds.statement(live, quiet) == 'While you recorded, this device did not coast, lose tracking or jump.'
    assert ds.statement(dict(span_s=534.), on(530.8, coasting_s=3.2)) == (
        'While you recorded, this device was coasting for 3.2 seconds of 8.9 minutes.')
    assert ds.statement(dict(span_s=19551.), on(10551., lost_s=9000., lost_episodes=1, jumps=None)) == (
        'While you recorded, this device lost tracking for 2.5 hours. This driver log has no poses, so jumps could '
        'not be counted.')
    assert ds.statement(dict(span_s=19551.), on(19532.76, coasting_s=18.24)) == (
        'While you recorded, this device was coasting for 18.2 seconds of 5.4 hours.')
    assert not ds.affected(dict(quiet, coasting_s=.9)) and ds.affected(dict(quiet, coasting_s=1.))
    assert ds.affected(dict(quiet, jumps=1)) and ds.affected(dict(quiet, lost_s=1.2))
    assert not ds.affected(dict(quiet, jumps=None))


OLD_ADVICE = 'If you saw a problem, check that the recording includes that move and device.'


def lost(*spans, **fields):
    """The live numbers of a device that was lost at the given (start, seconds) of the log."""
    total = sum(length for _, length in spans)
    return on(60. - total, lost_s=total, lost_episodes=len(spans),
              longest_lost=[dict(t=t, duration_s=length) for t, length in spans], **fields)


def headline(devices, *changes, offset=0., length=60., replay=True, span=60.):
    """The answer on Home and Overview for a replay with the given changes and these live numbers."""
    from walkthrough import verdicts as v

    states = [[0., HEAD, 'tracking'], [0., HAND, 'tracking'], *map(list, changes)]
    section = dict(driver_log.breakdown([], states), recording_offset_s=0.) if replay else None
    live = dict(away_for(devices), span_s=span, recording_offset_s=offset)
    driver = dict(replay=section, current=None, while_recording=live)
    timeline = dict(duration_s=length)
    result = v.overview({}, driver, timeline, None)
    cards = v.checks({}, dict(devices={}), dict(bases={}), dict(pairs=[]), driver, timeline, None, None)
    assert cards['Tracking'] == result
    return result


def test_a_live_loss_missing_from_the_replay_is_said_with_the_headline(tmp_path):
    from walkthrough import verdicts as v

    rows = (moving(59.99, serial=HEAD, start=START) + moving(10., serial=HAND, start=START)
            + moving(8., serial=HAND, start=START + 10, held=1, result=201)
            + moving(41.99, serial=HAND, start=START + 18))
    data, _ = built(tmp_path, rows)
    quiet = headline({HEAD: on(60.), HAND: on(60.)})
    assert (quiet.rating, quiet.warning, quiet.attempt) == (v.GOOD, '', OLD_ADVICE)
    result = headline(data['while_recording']['devices'])
    assert result.warning == (f'While you recorded, {HAND} lost tracking for 8.0 seconds. The replay does not show it. '
                              'See While you recorded in Details.')
    assert result.attempt == ('The Driver log page shows when it happened. Check if something blocked the base stations '
                              'at that time, and check the wireless link.')
    # Rating, headline and facts stay the replay's.
    assert (result.rating, result.headline, result.facts) == (quiet.rating, quiet.headline, quiet.facts)
    page = findings._intro(result, None, dict(devices={}))
    assert f'<p class="warn">{result.warning}</p>' in page and OLD_ADVICE not in page
    several = headline({HEAD: lost((5., 6.)), HAND: lost((10., 8.), (30., 4.5))})
    assert several.warning.startswith(f'While you recorded, {HAND} lost tracking for 12.5 seconds in all. 1 more device '
                                      'lost tracking too. The replay does not show it.')


def test_a_live_loss_next_to_what_the_replay_shows():
    from walkthrough import verdicts as v

    other = 'LHR-1A2B3C4D'
    devices = {HEAD: on(60.), HAND: lost((10., 8.))}
    # The replay has the loss too, or never found the device at all.
    again = (10., HAND, 'lost'), (18., HAND, 'tracking')
    result = headline(devices, *again)
    assert result.rating == v.PROBLEM and not result.warning
    result = headline(devices | {other: lost((10., 8.))}, (1., other, 'lost'), *again)
    assert result.warning == f'{other} never started tracking.'
    # A real replay lists a device that it never found, such as a covered spare, only as disconnected or not at all.
    for listed in ((0., other, 'disconnected'),), ():
        result = headline(devices | {other: lost((5., 50.))}, *listed)
        assert result.rating == v.GOOD and result.warning.startswith(
            f'While you recorded, {HAND} lost tracking for 8.0 seconds. The replay does not show it.')
        assert headline({HEAD: on(60.), other: lost((5., 50.))}, *listed).attempt == OLD_ADVICE
    # Another device leads. Its advice stays, and the line follows.
    line = f'While you recorded, {HAND} lost tracking for 8.0 seconds.'
    result = headline(devices, (30., HEAD, 'lost'), (32., HEAD, 'tracking'))
    assert result.headline == f'{HEAD} lost tracking for 2 seconds.' and result.warning.startswith(line)
    assert result.attempt.startswith('Repeat the move facing another way')
    result = headline(devices, (30., HEAD, 'disconnected'))
    assert result.rating == v.CHECK and result.warning.startswith(line)
    assert result.attempt == 'If you did not switch it off yourself, check its battery and its wireless link.'
    # The body part is named as everywhere else, with the ID that the log page lists.
    from walkthrough import driver_log
    replay = dict(driver_log.breakdown([], [(0., HAND, 'tracking')]), recording_offset_s=0.)
    live = dict(span_s=60., complete=True, pose_rows=1, recording_offset_s=0., uncovered_s=0., room={}, devices=devices)
    named = v.overview(dict(devices={HAND: dict(confirmed_role='left foot')}), dict(replay=replay, while_recording=live),
                       dict(duration_s=60.), None)
    assert named.warning.startswith(f'While you recorded, your left foot ({HAND}) lost tracking for 8.0 seconds.')
    # A replay that could not be judged is not compared with anything.
    result = headline(devices, replay=False)
    assert result.rating == v.UNKNOWN and not result.warning


@pytest.mark.parametrize('spans,options,said', [
    ([(10., 5.)], {}, '5.0 seconds'), ([(10., 4.9)], {}, None),           # clearly part of the session, or not
    ([(10., 2.9), (20., 2.9)], {}, '5.8 seconds in all'),
    ([(2., 3.)], dict(span=30.), '3.0 seconds'),                          # a tenth of a short session
    ([(40., 8.)], dict(length=30.), None),                                # after the end of a cut-off recording
    ([(28., 8.)], dict(length=30.), None), ([(23., 8.)], dict(length=30.), '7.0 seconds'),  # partly
    ([(10., 8.)], dict(offset=-40., length=20.), None),                   # a clip from later in the session
    ([(2., 3.), (30., 8.)], dict(offset=-25., length=20.), '8.0 seconds'),  # one of the two is in the clip
    ([(10., 8.)], dict(offset=None), None),                               # no place in the recording
    ([(10., 8.)], dict(length=None), '8.0 seconds'),
])
def test_only_clear_live_losses_in_the_recorded_time_reach_the_headline(spans, options, said):
    result = headline({HEAD: on(60.), HAND: lost(*spans)}, **options)
    assert (result.attempt == OLD_ADVICE) == (result.warning == '') == (said is None)
    assert said is None or f'lost tracking for {said}. The replay does not show it.' in result.warning


def test_a_live_loss_is_also_said_when_a_longer_one_outside_the_recording_leads(tmp_path):
    from test_log_stretch import FOOT, section, session as stretch
    from walkthrough import verdicts as v

    replay = dict(driver_log.breakdown([], [[0., HAND, 'tracking']]), recording_offset_s=0.)
    live = dict(away_for({HAND: lost((10., 8.))}), span_s=60., recording_offset_s=0.)
    driver = dict(replay=replay, current=section(tmp_path, stretch((FOOT, 631, 174))), while_recording=live)
    result = v.overview({}, driver, dict(duration_s=60.), None)
    assert result.live and result.device == FOOT and result.attempt != v.LIVE_ONLY
    assert result.warning.startswith('In this recording: No tracking interruptions were detected. '
                                     f'While you recorded, {HAND} lost tracking for 8.0 seconds.')


def test_live_losses_too_short_to_be_listed_count_too():
    row = lost(*((i * 2., .2) for i in range(ds.LISTED)))
    result = headline({HAND: dict(row, lost_s=6., lost_episodes=30)})
    assert f'{HAND} lost tracking for 6.0 seconds in all.' in result.warning
    assert not headline({HAND: dict(row, lost_s='long')}).warning  # an edited section is left out


@pytest.mark.parametrize('damage', [
    lambda live: live.update(span_s='long'), lambda live: live.update(devices=[]), lambda live: live.update(devices={}),
    lambda live: live.update(recording_offset_s='soon'), lambda live: live.update(room=[1]),
    lambda live: live['devices'].update({HAND: 7}), lambda live: live['devices'][HAND].update(coasting_s=None),
    lambda live: live['devices'][HAND].update(coasting_s=float('nan')),
    lambda live: live['devices'][HAND].update(jumps='many'), lambda live: live['devices'][HAND].update(jumps=True),
    lambda live: live['devices'][HAND].update(largest_jump_m='far'),
    lambda live: live['devices'][HAND].pop('tracking_s'), lambda live: live['devices'][HAND].update(off_s='all'),
    lambda live: live['devices'][HAND].pop('starting_s'), lambda live: live['devices'][HAND].update(unknown_s=-1.),
    lambda live: live['devices'][HAND].pop('lost_s'), lambda live: live['devices'][HAND].update(largest_jumps=[3]),
    lambda live: live['devices'][HAND].update(longest_coasting=[dict(t=1.)]),
    lambda live: live['devices'][HAND].pop('longest_lost'),
    lambda live: live['devices'][HAND].update(coasting_s=HUGE), lambda live: live['devices'][HAND].update(jumps=HUGE),
    lambda live: live.update(uncovered_s='much'), lambda live: live.update(uncovered_s=-1.),
    lambda live: live.update(span_s=HUGE), lambda live: live['room'].update(solves=HUGE),
])
def test_an_edited_or_older_section_is_left_out(tmp_path, damage):
    data, _ = built(tmp_path)
    live = data['while_recording']
    assert ds.usable(live) is live
    damage(live)
    assert ds.usable(live) is None
    assert ds.render(data) == '' and list(findings.while_recording(data)) == []
    for value in (None, 3, 'x', [], {}):
        assert ds.usable(value) is None


def test_the_texts_claim_no_more_than_a_replay_can_show():
    # Two replays of one recording differ a little. So a small difference is no sign of another driver or room.
    assert ds.DIFFERENCE == (
        'This is what the driver reported live while you recorded. The replay is a new calculation from the same '
        'recording. Replays vary a little from run to run, so a small difference means nothing. Another driver '
        'version or room map can change the replay more.')
    assert findings.LIVE_TEST == (
        'A small difference between live and replay means nothing: replays vary a little from run to run. If both '
        'show the problem, check what this device could see of the base stations, and its wireless link.')
    docs = Path(__file__).resolve().parents[1] / 'docs' / 'diagnostics.md'
    part = ' '.join(docs.read_text(encoding='utf-8').split('### While you recorded')[1].split('\n##')[0].split())
    assert 'vary a little from run to run' in part and 'what the driver reported' in part
    for text in (ds.DIFFERENCE, findings.LIVE_TEST, part, ds.__doc__):
        assert 'you saw' not in text and 'player saw' not in text


def test_no_overview_says_the_log_is_missing_above_its_numbers(tmp_path):
    data, _ = built(tmp_path)
    missing = 'No live driver log was included. Only replay tracking is shown.'
    assert missing not in findings.notices(data, dict(pairs=[1]), {}, None)
    for other in (None, dict(span_s=1.)):  # without the log, or with a section this version cannot read
        assert missing in findings.notices(dict(data, while_recording=other), dict(pairs=[1]), {}, None)


def test_the_list_does_not_ask_for_a_driver_log_it_already_shows(tmp_path):
    data, _ = built(tmp_path)
    section = f'<section id="current"><h2>Current session</h2><p>{ds.NO_SESSION_LOG}</p></section>'
    assert section in driver_log.render(data)
    assert section not in driver_log.render(dict(data, while_recording=None))
    body = dict(devices={HEAD: dict(guess='head'), HAND: dict(guess='right hand')})

    def sources(driver):
        listed = findings.summarize(body, dict(devices={}), dict(bases={}), dict(pairs=[]), driver, plain=True)
        return [row.source for row, _, _ in listed]

    data['replay'] = replay_section((0, HEAD, 'tracking'), (0, HAND, 'tracking'))
    assert sources(data) == ['While you recorded', 'Laser timing', 'Coverage, whole recording', 'Replay']
    for other in (None, dict(failed=True)):
        assert 'Live log' in sources(dict(data, while_recording=other))
    # With the log of the whole session the row is about that log.
    current = driver_log.breakdown([(0., HAND, 'uninitialized -> tracking')])
    assert 'Live log' in sources(dict(data, current=current))


def test_the_replay_note_says_lost_tracking_too():
    start = (0, HEAD, 'tracking'), (0, HAND, 'lost'), (1, HAND, 'tracking')  # it starts out lost: no loss
    section = replay_section(*start, (10, HAND, 'coasting'), (10.5, HAND, 'lost'), (18.5, HAND, 'tracking'))
    assert ds.replay_lost(section) == {HEAD: (0., 0), HAND: (8., 1)}
    assert ds.replay_note(section, HAND) == (
        ' In the replay it coasts for 0.5 seconds and loses tracking for 8 seconds.')
    assert ds.replay_note(section, HEAD) == ' In the replay it does not coast or lose tracking.'
    section = replay_section(*start, (10, HAND, 'lost'), (18, HAND, 'tracking'))
    assert ds.replay_note(section, HAND) == ' In the replay it loses tracking for 8 seconds.'
    # Switched off and on again: it starts out lost once more.
    section = replay_section(*start, (10, HAND, 'disconnected'), (12, HAND, 'lost'), (15, HAND, 'tracking'))
    assert ds.replay_note(section, HAND) == ' In the replay it does not coast or lose tracking.'
    # Still lost when the replay ends, or never found: nothing to compare with.
    section = replay_section(*start, (10, HAND, 'lost'))
    assert ds.replay_lost(section)[HAND] is None and ds.replay_note(section, HAND) == ''
    section = replay_section((0, HEAD, 'tracking'), (0, HAND, 'lost'))
    assert ds.replay_note(section, HAND) == ''


def test_replay_loss_includes_estimated_positions_until_tracking_returns():
    section = replay_section((0, HAND, 'tracking'), (3, HAND, 'lost'), (5, HAND, 'coasting'),
                             (5.1, HAND, 'lost'), (5.5, HAND, 'acquiring'), (5.8598, HAND, 'tracking'))
    assert ds.replay_lost(section)[HAND] == (section['losses'][0]['duration_s'], 1)
    assert '2.86 seconds' in ds.replay_note(section, HAND)
    assert 'estimated position' in ds.replay_note(section, HAND)
    section = replay_section((0, HAND, 'tracking'), (1, HAND, 'lost'), (2, HAND, 'disconnected'))
    assert ds.replay_lost(section)[HAND] is None


def test_replay_coasting_from_the_report():
    section = replay_section((0, HEAD, 'tracking'), (0, HAND, 'tracking'), (2, HAND, 'coasting'), (2.5, HAND, 'lost'),
                             (4, HAND, 'tracking'), (5, HAND, 'coasting'), (6, HAND, 'tracking'))
    assert ds.replay_coasting(section) == {HEAD: (0., 0), HAND: (1.5, 2)}
    assert ds.replay_coasting(None) == {} and ds.replay_coasting({}) == {}
    for odd in (7, [], dict(timeline=7), dict(timeline=[3, dict(kind=[]), dict(kind='coasting', device=4, t=1.)])):
        assert ds.replay_coasting(odd) == {}
    section['timeline'][2]['t'] = None  # a time that could not be placed: say nothing rather than guess
    assert ds.replay_coasting(section)[HAND] is None and ds.replay_note(section, HAND) == ''
    assert ds.replay_note(section, 'LHR-00000000') == ''
    # Still coasting when the replay ends: the timeline does not say for how long.
    section = replay_section((0, HEAD, 'tracking'), (0, HAND, 'tracking'), (10, HAND, 'coasting'))
    assert ds.replay_coasting(section) == {HEAD: (0., 0), HAND: None} and ds.replay_note(section, HAND) == ''
    section = replay_section((0, HAND, 'tracking'), (1, HAND, 'coasting'), (1.02, HAND, 'tracking'))
    assert ds.replay_note(section, HAND) == ' In the replay it coasts for less than 0.1 seconds.'


def test_full_run_and_shared_copy(run_cli, tmp_path):  # noqa: F811
    run, recording, _ = run_cli
    rows = session(30.)
    rows[3000:3000] = [odd(t=START + 15, p=[1e200, 1, 0]), odd(t=HUGE), odd(t=START + 15, pose='LHR-\ud800')]
    write(recording.with_suffix('.driver.jsonl.gz'), rows)
    out = tmp_path / 'report'
    assert run(out) == 0
    check_links(out)
    data = json.loads((out / 'driver_log.json').read_bytes())
    live = data['while_recording']
    assert live['recording_offset_s'] == 0. and live['devices'][HAND]['coasting_s'] == 3.8
    index = (out / 'index.html').read_text(encoding='utf-8')
    assert 'While you recorded' in index and 'was coasting for 3.8 of 30 seconds' in index
    assert 'driver_log.html#while-recording-1' in index
    shared = tmp_path / 'shared'
    assert run(shared, '--anonymize') == 0
    check_links(shared)
    live = json.loads((shared / 'driver_log.json').read_bytes())['while_recording']
    assert list(live['devices']) == ['Tracker 1', 'Tracker 2'] and live['devices']['Tracker 2']['jumps'] == 0
    for path in shared.iterdir():
        text = path.read_text(encoding='utf-8')
        assert not anonymize.SERIAL.search(text) and 'someone' not in text, path.name
    page = (shared / 'driver_log.html').read_text(encoding='utf-8')
    assert 'id="while-recording-1"' in page and 'Tracker 2' in page
    assert 'was coasting for 3.8 of 30 seconds' in (shared / 'index.html').read_text(encoding='utf-8')


def test_a_log_serial_the_replay_never_saw_gets_a_label_too(tmp_path):
    data, _ = built(tmp_path, session() + moving(5., serial='LHR-1A2B3C4D', start=START, result=201))
    out = tmp_path / 'out'
    anonymize.apply(out, {HEAD: 'Tracker 1', HAND: 'Tracker 2'}, shared_recording='Shared session')
    for path in out.iterdir():
        text = path.read_text(encoding='utf-8')
        assert not anonymize.SERIAL.search(text) and '1A2B3C4D' not in text
    live = json.loads((out / 'driver_log.json').read_bytes())['while_recording']
    assert list(live['devices']) == ['Tracker 1', 'Tracker 2', 'Tracker 3']
    assert ds.usable(live) and live['devices']['Tracker 3']['coasting_s'] > 4


def test_trackers_page_shows_it(tmp_path, monkeypatch):
    pytest.importorskip('imgui_bundle')
    from test_app_safety import frames
    from walkthrough.app import panels, tips
    from walkthrough.app.demo import make_result
    from walkthrough.app.main import App

    report = make_result(tmp_path / 'report')
    original = panels.validated_reports
    live = {}

    def with_log(*args, **kwargs):
        reports, extras = original(*args, **kwargs)
        if live:
            reports[-1]['while_recording'] = copy.deepcopy(live)
        return reports, extras

    monkeypatch.setattr(panels, 'validated_reports', with_log)
    app = App(tmp_path, tmp_path)
    app.load(report)
    assert app.data and app.data.live == {} and app.data.live_rows == [] and app.data.live_lines == []
    drawn, headers = [], []
    monkeypatch.setattr(tips, 'text', drawn.append)
    monkeypatch.setattr(tips, 'header', lambda label: headers.append(label) or 'While you recorded' in label)
    with frames(app) as render:
        app.navigate('Body')
        render()
        assert not app.draw_failures and not any('While you recorded' in label for label in headers)
        names = list(app.data.body['devices'])
        live.update(span_s=62., recording_offset_s=0., complete=True, pose_rows=200, room={},
                    devices={names[0]: on(62.), names[1]: on(48.2, coasting_s=13.8, coasting_episodes=54, jumps=35,
                                                             largest_jump_m=.42)})
        app.load(report)
        app.navigate('Body')
        drawn.clear()
        render()
        assert not app.draw_failures and 'Details   /   While you recorded' in headers
        assert ds.DIFFERENCE in drawn
        line, = [text for text in drawn if 'While you recorded, this device' in text]
        who, _ = findings.role(app.data.body, names[1])
        assert who.startswith(names[1]) and line.startswith(f'{who}   /   While you recorded, this device was ')
        assert 'coasting for 13.8 of 62 seconds and jumped 35 times, by up to 42 cm.' in line
        assert app.data.live_rows[1][:9] == (names[1], '48.2 s', '13.8 s', 54, '0.0 s', '0.0 s', '0.0 s', 35, '42 cm')
        assert app.data.live_rows[0][7:9] == (0, '-') and ds.CLEAN not in drawn
        # A tracker that was off most of the time gets a line too, and the page gives no clean bill.
        live['devices'][names[1]] = on(10., starting_s=12., off_s=40.)
        app.load(report)
        app.navigate('Body')
        drawn.clear()
        render()
        assert not app.draw_failures and ds.CLEAN not in drawn
        line, = [text for text in drawn if 'While you recorded, this device' in text]
        assert ('did not coast, lose tracking or jump while it was on. It was off or out of wireless reach for 40.0 of '
                '62 seconds and searching for its position for 12.0 seconds.') in line
        assert app.data.live_rows[1][1:7] == ('10.0 s', '0.0 s', 0, '0.0 s', '12.0 s', '40.0 s')
        live['devices'][names[1]] = on(62.)
        app.load(report)
        app.navigate('Body')
        drawn.clear()
        render()
        assert not app.draw_failures and ds.CLEAN in drawn and ds.STOPS_EARLY not in drawn
        # The log ends long before the recording does: said above the clean line, which is about the log.
        live.update(complete=False, uncovered_s=900.)
        app.load(report)
        app.navigate('Body')
        drawn.clear()
        render()
        assert not app.draw_failures and drawn.index(ds.STOPS_EARLY) < drawn.index(ds.CLEAN)
        # A section this version cannot read is left out, and the page still draws.
        live['devices'][names[1]]['coasting_s'] = 'a lot'
        app.load(report)
        app.navigate('Body')
        headers.clear()
        render()
        assert not app.draw_failures and app.data.live == {}
        assert not any('While you recorded' in label for label in headers)


def test_mcp_keeps_the_fields_and_drops_the_rest(tmp_path):
    pytest.importorskip('mcp.server.mcpserver')
    from walkthrough import mcp_server

    data, _ = built(tmp_path)
    live = data['while_recording']
    fields = mcp_server._SECTIONS['driver_log']
    assert mcp_server._project(data, mcp_server._HEADER | fields)['while_recording'] == live
    live['note'] = 'D:/zqprivate'
    live['room']['note'] = 'zqprivate'
    live['devices'][HAND]['note'] = 'zqprivate'
    live['devices'][HAND]['largest_jumps'][0]['note'] = 'zqprivate'
    live['devices'][HAND]['longest_coasting'][0]['note'] = 'zqprivate'
    projected = mcp_server._project(data, mcp_server._HEADER | fields)
    assert 'zqprivate' not in json.dumps(projected)
    assert projected['while_recording']['devices'][HAND]['coasting_s'] == 3.8
    assert projected['while_recording']['uncovered_s'] == .01
    projected = mcp_server._project(dict(data, while_recording=dict(failed=True)), mcp_server._HEADER | fields)
    assert projected['while_recording'] == dict(failed=True)


def test_only_the_recorded_time_counts(tmp_path):
    """The log of a recording that was cut shorter covers the time before and after it too."""
    for name in ('late', 'inside', 'gone'):
        (tmp_path / name).mkdir()
    data, page = built(tmp_path / 'late', session(start=START - 30), elapsed=20.)
    live = data['while_recording']
    assert (live['span_s'], live['recording_offset_s'], live['uncovered_s']) == (20., 0., 0.)
    hand = live['devices'][HAND]
    assert hand['coasting_episodes'] == 0 and hand['tracking_s'] == 20. and hand['off_s'] == 0.  # 13 and 10 seconds before
    assert hand['largest_jumps'] == [dict(t=10., distance_m=.25)] and 'Recording 0:10.0' in page
    assert ds.statement(live, hand) == 'While you recorded, this device jumped 1 time, by up to 25 cm.'
    assert 'covers 20.0 seconds' in page and live['room']['solves'] == 0
    # An interruption that began before the recording counts from its start.
    data, _ = built(tmp_path / 'inside', session(start=START - 11), elapsed=20.)
    assert data['while_recording']['devices'][HAND]['longest_coasting'] == [dict(t=0., duration_s=2.), dict(t=9., duration_s=.8)]
    # A device that was only on before it was not there.
    rows = moving(10., serial=HAND, start=START - 20) + [pose(START - 10, HAND, valid=0, connected=0, result=1)]
    data, _ = built(tmp_path / 'gone', moving(60., serial=HEAD, start=START - 20) + rows, elapsed=20.)
    assert list(data['while_recording']['devices']) == [HEAD]


def test_the_largest_live_jump_gets_its_own_line():
    """Home can name that device, so Details do not fold it into "more devices"."""
    names = [f'LHR-ABCDEF{i:02d}' for i in range(5)]
    rows = {name: on(30., jumps=9 - i, largest_jump_m=.06, largest_jumps=[dict(t=1., distance_m=.06)]) for i, name in enumerate(names)}
    rows[names[4]].update(jumps=1, largest_jump_m=1.54, largest_jumps=[dict(t=9., distance_m=1.54)])
    found = lines(away_for(rows))
    assert [device for _, device, _ in found] == [names[0], names[1], names[4]]
    assert 'by up to 154 cm.' in found[-1][2] and found[-1][2].endswith('2 more devices coasted, lost tracking or jumped too.')
