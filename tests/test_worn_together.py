"""Time in which a tracker was not worn, on every page: no two of them may say what cannot both be true.
Synthetic data only."""

import json
import shutil

import numpy as np
import pytest

from walkthrough import (battery, body_roles, catalog, cli, compare, driver_sidecar, findings, health, jump_verdict,
                         jumps, log_stretch, radio_link, reach, timeline_page, try_version, verdicts, wear)
from test_battery import moving, movement, runs, told
from test_driver_sidecar import pose, write
from test_jump_verdict import row as jumping
from test_radio_link import TRACKER, session as counts
from test_wear import put_on
from test_worn_reports import build, data, text
from worn_fixture import BODY, CHEST, FOOT, FOOT2, HAND, HEAD, KNEE, KNEE2, WAIST, Scene

SPARE = 'LHR-ABCDEF99'


def reports(folder, scene):
    out, _ = build(folder, scene)
    return out, data(out, 'body_roles'), data(out, 'driver_log')['replay']


def spare(length=600, jumps=0.):
    """Everybody is worn but one tracker, which lies there all the time. jumps: metres its wrong position moves."""
    scene = Scene(length, names=(*BODY, HAND)).off(HAND, 0, length)
    scene.names[-1] = SPARE
    for t in range(5, length, 6):
        scene.pos[scene.cut(t, t + 1), -1] += jumps
    return scene


def test_the_body_part_is_guessed_from_the_time_it_was_worn(tmp_path):
    """Five of six trackers lay on the floor until late. There every one of them looks like a foot."""
    scene = Scene(900)
    put_on(scene, 700, 8)
    out, body, _ = reports(tmp_path / 'late', scene)
    guesses = {name: body['devices'][name]['guess'] for name in (CHEST, KNEE, FOOT, KNEE2, FOOT2)}
    assert guesses == {CHEST: 'chest', KNEE: 'left knee', FOOT: 'left foot', KNEE2: 'right knee', FOOT2: 'right foot'}
    said = text(out, 'body_roles.html')
    assert f'{CHEST} Possibly your chest' in said and 'Possible duplicate' not in said
    # The time with a known position stays that of the whole recording, as on the body map.
    assert body['devices'][CHEST]['evidence']['pose_s'] == pytest.approx(900, abs=1)
    assert 'Matches.' in text(out, 'role_map.html')


def test_a_spare_with_a_jumping_position_is_not_called_worn(tmp_path):
    """Home left its time out as not worn while the body page called it a foot."""
    out, body, section = reports(tmp_path / 'spare', spare(jumps=1.5).dark(SPARE, 300, 340))
    assert wear.wore(section, SPARE) is False
    assert body_roles.not_worn(body['devices'][SPARE])
    assert f'{SPARE} Possibly' not in text(out, 'body_roles.html')
    result = verdicts.tracking(section, body)
    assert result.left_out.startswith(f'{SPARE} was at rest for the whole recording, so that is not counted.')


def test_a_tracker_worn_for_a_short_time_is_not_called_not_worn(tmp_path):
    scene = Scene(900)
    out, _ = build(tmp_path / 'a', scene)
    path, section = out / 'body_roles.json', data(out, 'driver_log')['replay']
    page = json.loads(path.read_bytes())
    for name in (CHEST, WAIST):
        page['devices'][name]['guess'] = body_roles.NOT_WORN
    page['devices'][WAIST]['confirmed_role'] = 'waist'
    path.write_text(json.dumps(page))
    body_roles.settle(tmp_path / 'a' / 'cache.npz', out, section)
    page = json.loads(path.read_bytes())
    assert wear.wore(section, CHEST) is True and page['devices'][CHEST]['guess'] == 'chest'
    assert page['devices'][WAIST]['confirmed_role'] == 'waist'
    assert f'{CHEST} Possibly your chest' in text(out, 'body_roles.html')


@pytest.mark.parametrize('section', [None, {}, dict(worn=None), dict(worn=dict(devices={}))])
def test_a_report_without_worn_times_keeps_its_body_page(tmp_path, section):
    out, _ = build(tmp_path / 'a', Scene(120))
    before = (out / 'body_roles.json').read_bytes()
    body_roles.settle(tmp_path / 'a' / 'cache.npz', out, section)
    assert (out / 'body_roles.json').read_bytes() == before


def test_what_the_report_can_tell_about_a_tracker():
    def section(**row):
        return dict(worn=dict(duration_s=1000., devices={'A': dict(tracker=True, off=[], pose_s=1., **row)}))

    lay = [dict(start_s=0., end_s=980., when='between')]
    assert wear.wore(section(joint=True), 'A') is True
    assert wear.wore(section(joint=False), 'A') is None
    assert wear.wore(section(joint=False) | {}, 'B') is None and wear.wore(None, 'A') is None
    spare = section(joint=False)
    spare['worn']['devices']['A']['off'] = lay
    assert wear.wore(spare, 'A') is False
    lay[0]['end_s'] = 900.
    assert wear.wore(spare, 'A') is None
    assert wear.measured(section(judged=False), 'A') is False and wear.measured(section(judged=True), 'A')
    assert wear.measured(section(), 'A')  # a report from before the field


# Battery.
PACK = [(0, 1200, 80, 95, 1), (1200, 4800, 95, 80, 0)]


def with_off(devices, off, motion=None, length=None, **rows):
    """told(), for trackers that were not worn at these times."""
    body = told(devices, motion, length, **rows)
    block = battery.summarize(devices, dict.fromkeys(devices, 'VIVE Tracker 3.0 MV'), motion, length=length, off=off)
    return dict(body, battery=json.loads(json.dumps(block)))


def test_power_that_ends_on_the_floor_is_not_said_to_have_stopped_while_worn():
    motion = dict(A=moving(4800, 60))
    worn = with_off({'A': runs(PACK)}, {}, motion)
    assert battery.checks(worn)[0].headline.endswith('stopped charging at 20:00.')
    # It was taken off, unplugged by hand and put on again. The report says so on its first page.
    lay = with_off({'A': runs(PACK)}, dict(A=[[1100., 1260.]]), motion)
    assert battery.checks(lay)[0].rating == verdicts.GOOD
    # The last report with power came ten seconds before it was picked up.
    lay = with_off({'A': runs(PACK)}, dict(A=[[1100., 1192.]]), motion)
    assert battery.checks(lay)[0].rating == verdicts.GOOD


def test_movement_while_it_was_not_worn_does_not_count_as_worn():
    """Charged on a table that shakes, then worn: the cable was pulled by hand."""
    motion = dict(A=movement((4800, .3)))
    assert battery.readings(with_off({'A': runs(PACK)}, {}, motion))['A']['worn_power']
    row = battery.readings(with_off({'A': runs(PACK)}, dict(A=[[0., 1000.]]), motion))['A']
    assert not row['worn_power'] and row['worn_after']


OTHERS = {name: runs([(0, 7200, 90, 60, 0)]) for name in 'BC'}
GONE = {'A': runs([(0, 3600, 80, 60, 0)]), **OTHERS}


def test_a_tracker_that_was_put_away_is_no_battery_finding():
    lost = with_off(GONE, {}, length=7200., A=dict(confirmed_role='chest'))
    result, = battery.checks(lost)
    assert result.headline == 'Your chest tracker was last heard at 59:50.'
    assert 'It was at 61% then and not charging. No battery report' in result.meaning
    # Off the body from before it fell silent to the end: the first page calls it taken off.
    away = with_off(GONE, dict(A=[[3000., 7200.]]), length=7200., A=dict(confirmed_role='chest'))
    result, = battery.checks(away)
    assert result.rating == verdicts.GOOD
    assert 'Your chest tracker was last heard at 59:50, at 61%.' in result.meaning


def test_a_tracker_that_fell_silent_on_the_floor_says_that_it_was_not_worn_then():
    """Others went on. It can have been put on without a sign of life, so it stays a finding."""
    data = with_off(GONE, dict(A=[[3000., 3592.]]), length=7200., A=dict(confirmed_role='chest'))
    result, = battery.checks(data)
    assert result.meaning.startswith('It was at 61% then, not charging and not worn. No battery report came after that')


def test_a_tracker_that_still_sent_motion_was_heard():
    """Home names the time at which it disconnected. Battery may not say that nothing came for half an hour then."""
    motion = {name: moving(7200, 60) for name in 'ABC'}
    motion['A'][54000:] = 0
    row = battery.readings(with_off(GONE, {}, motion, 7200.))['A']
    assert (row['last_s'], row['heard_s'], row['gone_s']) == (3590, 5400, 1800)
    result, = battery.checks(with_off(GONE, {}, motion, 7200., A=dict(confirmed_role='chest')))
    assert result.headline == 'Your chest tracker was last heard at 90:00.'
    motion['A'] = moving(7200, 60)
    data = with_off(GONE, {}, motion, 7200.)
    assert battery.readings(data)['A']['gone_s'] == 0 and battery.checks(data)[0].rating == verdicts.GOOD
    strip = next(s for s in battery.strips(data) if s.end_pct == 61)
    assert strip.spans[-1] == (3590, 7200, battery.SILENT)


def test_a_battery_block_without_worn_times_reads_as_before():
    old = with_off(GONE, {}, length=7200.)
    for row in old['battery']['devices'].values():
        del row['off'], row['heard_s']
    assert battery.checks(old) == battery.checks(with_off(GONE, {}, length=7200.))


def test_the_report_gives_the_battery_page_the_same_times(tmp_path, monkeypatch):
    scene = Scene(900).off(CHEST, 500, 900)
    folder = tmp_path / 'a'
    folder.mkdir()
    cache = scene.cache(folder / 'cache.npz')
    with np.load(cache) as arrays:
        full = dict(arrays)
    devices = {CHEST: runs([(0, 520, 60, 55, 0)]), WAIST: runs([(0, 900, 60, 50, 0)])}
    np.savez_compressed(cache, **full, battery=json.dumps(devices))
    (folder / 'stdout.jsonl').write_text('')
    (folder / 'out').mkdir()
    cli._render_reports(cache, folder / 'out', None, None, lambda *_: None, stdout=folder / 'stdout.jsonl')
    section = data(folder / 'out', 'driver_log')['replay']
    row = data(folder / 'out', 'body_roles')['battery']['devices'][CHEST]
    assert row['off'] == [[start, end] for start, end, _ in wear.spans(section, CHEST)] != []
    assert data(folder / 'out', 'body_roles')['battery']['devices'][WAIST]['off'] == []


# Radio.
def test_slips_on_the_floor_do_not_make_a_wireless_finding():
    """Out of reach in the hall, then worn in the room: the advice would be about the wrong time."""
    info, received, missing, states = counts(range(5, 55, 5), background=2)
    every, = radio_link.measure(info, received, missing, states)
    assert radio_link.follows(every) and not radio_link.while_worn(every)
    row, = radio_link.measure(info, received, missing, states, {TRACKER: [(0., 42.)]})
    assert (row['events'], row['events_after_gap']) == (2, 2) and row['rest_pct'] == 8
    assert radio_link.while_worn(row) and not radio_link.follows(row)
    assert radio_link.measured(row) == f'{TRACKER} left tracking 2 times while it was worn, 2 of them right after missing radio data.'


def test_quiet_time_on_the_floor_does_not_hide_a_wireless_finding():
    info, received, missing, states = counts(range(5, 55, 5), background=2)
    more = 6000  # ten minutes on a table beside the receiver, with every sample there
    received = np.vstack([received, np.full((more, 1), 25, np.uint32)])
    missing = np.vstack([missing, np.zeros((more, 1), np.uint32)])
    hidden, = radio_link.measure(info, received, missing, states)
    assert not radio_link.follows(hidden)
    row, = radio_link.measure(info, received, missing, states, {TRACKER: [(60., 660.)]})
    assert radio_link.follows(row) and row['rest_pct'] == 8
    assert radio_link.pattern(row).endswith('In the rest of the time it was worn, 8% were missing.')
    found, = findings.radio_findings(dict(radio_link=[row]))
    assert found.source == radio_link.SOURCE_WORN and row['events'] == 10
    del row['worn_only']
    found, = findings.radio_findings(dict(radio_link=[row]))
    assert found.source == radio_link.SOURCE


def test_the_motion_of_an_interruption_is_counted_while_it_was_worn():
    info, received, missing, _ = counts([], background=0)
    received[100:200] = 0  # switched off on the floor, and on again when it was picked up
    loss = dict(device=TRACKER, start_s=10., end_s=30., duration_s=20., worn_s=10.)
    radio_link.loss_motion(info, received, missing, 100., [loss])
    assert radio_link.starved(dict(loss, motion_expected=5000, motion_received=100))
    assert (loss['motion_received'], loss['motion_expected']) == (2500, 5000)
    radio_link.loss_motion(info, received, missing, 100., [loss], {TRACKER: [(0., 20.)]})
    assert (loss['motion_received'], loss['motion_expected']) == (2500, 2500) and radio_link.loss_note(loss) == ''
    assert loss['motion_before_pct'] is None
    missing[200:300], received[200:300] = 25, 0
    radio_link.loss_motion(info, received, missing, 100., [loss], {TRACKER: [(0., 20.)]})
    assert radio_link.loss_note(loss).startswith(
        ' Only 0 of about 2,500 motion samples arrived in the part of it when it was worn.')


# The live driver log of the recording.
def live_log(path, scene, *, lost=(), jumps=()):
    """What the driver gave SteamVR in this scene, twenty times a second. lost: (device, start, end).
    jumps: (device, second, metres)."""
    rows = []
    for i in range(scene.n * 2):
        t = i * .05
        for name in scene.names:
            held = any(d == name and a <= t < b for d, a, b in lost)
            shift = sum(size for d, at, size in jumps if d == name and t >= at)
            rows.append(pose(100. + t, name, (shift, 1., 0.), held=int(held), result=201 if held else 200))
    return write(path, rows)


def with_log(folder, scene, **what):
    folder.mkdir()
    (folder / 'stdout.jsonl').write_text('')
    out = folder / 'out'
    out.mkdir()
    cli._render_reports(scene.cache(folder / 'cache.npz'), out, live_log(folder / 'a.driver.jsonl.gz', scene, **what),
                        None, lambda *_: None, stdout=folder / 'stdout.jsonl')
    return out, data(out, 'body_roles'), data(out, 'driver_log'), data(out, 'timeline')


@pytest.fixture(scope='module')
def logged(tmp_path_factory):
    """The chest is lost and jumps on the floor. Worn, the driver loses it for 8 seconds, which the replay does not
    show, and it jumps once. A foot only had trouble on the floor."""
    scene = Scene(300)
    put_on(scene, 80, 6)
    scene.dark(CHEST, 20, 50)
    return with_log(tmp_path_factory.mktemp('live') / 'a', scene, lost=[(CHEST, 20, 50), (CHEST, 200, 208), (FOOT, 10, 30)],
                    jumps=[(CHEST, 60, .3), (CHEST, 65, .4), (CHEST, 250, .2), (FOOT, 40, .5)])


def test_the_live_log_counts_what_happened_while_worn(logged):
    _, body, driver, activity = logged
    row = driver['while_recording']['devices'][CHEST]
    assert (row['lost_s'], row['lost_episodes'], row['jumps'], row['largest_jump_m']) == (38, 2, 3, .4)
    assert row['worn'] == dict(coasting_s=0, coasting_episodes=0, lost_s=8, lost_episodes=1, jumps=1, largest_jump_m=.2)
    assert 'worn' not in driver['while_recording']['devices'][WAIST]
    found, = findings.while_recording(driver)
    assert found.device == CHEST and found.observation == (
        'While you recorded, this device lost tracking for 8.0 seconds and jumped 1 time, by up to 20 cm. Time when it '
        'was not worn is left out: 30.0 seconds of lost tracking and 2 jumps. In the replay it does not coast or lose '
        'tracking while it was worn.')


def test_home_and_the_live_log_name_the_same_seconds(logged):
    """The replay lost it on the floor, which no headline counts. That may not hide the live loss while worn."""
    _, body, driver, activity = logged
    result = verdicts.overview(body, driver, activity, None)
    assert 'This leaves out 1 interruption, 30 seconds without tracking.' in result.left_out
    assert (f'While you recorded, {CHEST} lost tracking for 8.0 seconds. The replay does not show it. '
            'See While you recorded in Details.') in result.warning


def test_live_trouble_on_the_floor_alone_is_nothing_to_check(tmp_path):
    scene = Scene(300)
    put_on(scene, 80, 6)
    out, body, driver, activity = with_log(tmp_path / 'a', scene, lost=[(FOOT, 10, 30)], jumps=[(FOOT, 40, .5)])
    found, = findings.while_recording(driver)
    assert (found.device, found.state) == ('', findings.CLEAR)
    assert found.observation == 'No device jumped, or coasted or lost tracking for a second or more while it was worn.'
    assert 'While you recorded' not in verdicts.overview(body, driver, activity, None).warning
    live = driver['while_recording']
    (device, row), = driver_sidecar.notable(live)
    assert device == FOOT and driver_sidecar.statement(live, row) == (
        'While you recorded, this device did not coast, lose tracking or jump while it was worn. Time when it was not '
        'worn is left out: 20.0 seconds of lost tracking and 1 jump.')
    page = text(out, 'driver_log.html')
    assert driver_sidecar.WHOLE in page and 'Jump, not worn' in page and 'Lost, not worn' in page


def test_a_clip_counts_the_live_loss_only_while_worn():
    """A clip is shorter than its driver log, so the listed losses are cut to it."""
    row = dict(longest_lost=[dict(t=10., duration_s=30.), dict(t=100., duration_s=8.), dict(t=500., duration_s=9.)],
               lost_s=47., lost_episodes=3)
    section = dict(worn=dict(devices={CHEST: dict(off=[dict(start_s=0., end_s=35., when='before')])}))
    assert verdicts._lost_inside(section, CHEST, row, 0., 300.) == (13., True)
    assert verdicts._lost_inside({}, CHEST, row, 0., 300.) == (38., True)
    section['worn']['devices'][CHEST]['off'][0]['end_s'] = 60.
    assert verdicts._lost_inside(section, CHEST, row, 0., 300.) == (8., False)


@pytest.mark.parametrize('damage', [5, [], dict(jumps=1), dict(coasting_s='x')])
def test_a_damaged_worn_part_of_the_live_log_is_left_out(logged, damage):
    live = json.loads(json.dumps(logged[2]['while_recording']))
    assert driver_sidecar.usable(live)
    live['devices'][CHEST]['worn'] = damage
    assert driver_sidecar.usable(live) is None


def test_the_replay_note_counts_only_while_worn(logged):
    section = json.loads(json.dumps(logged[2]['replay']))
    assert driver_sidecar.replay_lost(section)[CHEST] == (30, 1)
    assert driver_sidecar.replay_lost(section, while_worn=True)[CHEST] == (0, 0)
    del section['worn']
    assert driver_sidecar.replay_lost(section, while_worn=True)[CHEST] == (30, 1)


# Another version.
def versions(a, b, off, **options):
    """One replay of 300 seconds each. a and b: the states of one tracker over time."""
    from test_try_version import NEW, OLD, WAIST as OTHER, tool_of

    steady = {OTHER: [(0., 'tracking')]}
    return try_version.evaluate(tool_of(OLD, [{CHEST: a, **steady}]), tool_of(NEW, [{CHEST: b, **steady}], 'b'),
                                unworn={CHEST: off}, seconds=300., **options)


FLOOR = [(0., 100.), (200., 240.)]
STEADY = [(0., 'tracking')]
LOST = [(0., 'tracking'), *(item for t in (5., 30., 55., 80., 210.) for item in ((t, 'lost'), (t + 15., 'tracking')))]


def test_two_versions_are_compared_only_while_the_tracker_was_worn():
    """The new version lost it five times on the floor. That is no reason against it."""
    every = versions(STEADY, LOST, [])
    assert every.state == try_version.WORSE and every.change == 75 and not every.unworn
    result = versions(STEADY, LOST, FLOOR)
    assert result.state == try_version.SAME and result.change == 0 and result.unworn
    assert not result.moments and result.rows[0].gaps_b == (0,)


def test_a_loss_that_goes_on_after_the_pickup_counts_from_there():
    result = versions(STEADY, [(0., 'tracking'), (90., 'lost'), (112., 'tracking')], FLOOR)
    assert result.change == pytest.approx(12) and result.rows[0].gaps_b == (1,)
    moment, = result.moments
    assert (moment.start, moment.end) == (100, 112)


def test_a_version_that_finds_a_tracker_late_on_the_floor_was_not_late():
    late = [(0., 'acquiring'), (70., 'tracking')]
    assert versions(STEADY, late, []).late == ((CHEST, 70, True),)
    result = versions(STEADY, late, FLOOR)
    assert result.late == () and result.change == 0
    # Not found until long after the pickup: missing from the pickup on.
    result = versions(STEADY, [(0., 'acquiring'), (150., 'tracking')], FLOOR)
    assert result.late == ((CHEST, 50, True),) and result.change == 50


def test_time_off_the_body_after_the_end_of_a_short_replay_is_not_said():
    assert not versions(STEADY, STEADY, [(400., 500.)]).unworn


def test_a_minute_of_tracking_has_to_be_worn():
    from test_try_version import NEW, OLD, tool_of

    sides = tool_of(OLD, [{CHEST: STEADY}]), tool_of(NEW, [{CHEST: STEADY}], 'b')
    assert try_version.evaluate(*sides, unworn={CHEST: [(50., 300.)]}, seconds=300.).problem
    assert not try_version.evaluate(*sides, unworn={CHEST: [(70., 300.)]}, seconds=300.).problem


# Timeline.
def test_the_worn_mark_leads_a_mixed_clip():
    floor = dict(kind='loss', device=CHEST, start_s=70., end_s=78., recovered=True, duration_s=8., severity=108., not_worn=True)
    worn = dict(kind='jump', device=WAIST, start_s=81., end_s=81., distance_m=.3, severity=60.3)
    assert max((floor, worn), key=timeline_page.weight) is worn
    page = timeline_page._clips(dict(pre_roll_s=5, post_roll_s=5), [dict(start_s=65, end_s=86, evidence=[floor, worn])], 1)
    assert page.index('jump (30 cm)') < page.index('tracking interruption')


def test_the_timeline_advice_starts_with_a_clip_that_counts(tmp_path):
    scene = Scene(420)
    put_on(scene, 80, 15)
    scene.dark(CHEST, 20, 60).dark(CHEST, 300, 303)
    out, _, section = reports(tmp_path / 'a', scene)
    activity = data(out, 'timeline')
    found = verdicts.timeline(activity, section, verdicts.tracking(section, activity=activity))
    assert found.attempt == ('Start with the most severe clip from when the trackers were worn, and check the movement '
                             'just before it.')
    del section['worn']
    for clip in activity['clips']:
        for event in clip['evidence']:
            event.pop('not_worn', None)
    found = verdicts.timeline(activity, section, verdicts.tracking(section, activity=activity))
    assert found.attempt == 'Start with the most severe clip and check the movement just before it.'


# Did my change help?
def jumpy(take, count, off=None, *, judged=True):
    """A repeat with large jumps every five seconds. off: when its tracker was not worn, or None when the report cannot
    tell. The report keeps what it leaves out."""
    from fixtures.make_synthetic import DEVICES
    from test_jumps import FOOT as SERIAL, info, moving as motion
    from test_worn_reports import repeat

    data = repeat(take, 0, off or ())
    section, device = data[4]['replay'], DEVICES[0]
    row = section['worn']['devices'][device]
    lying = sum(b - a for a, b in off or ())
    row.update(judged=judged and off is not None, joint=False, pose_s=120. - lying)
    data[0]['devices'][device]['evidence'] = dict(pose_s=120.)
    data[1]['duration_s'] = 120.
    found = {SERIAL: dict(jumps=[(5. * i + 1, .2) for i in range(count)], freezes=[], path=[], path_jump_s=0.)}
    block = jumps.summarize(found, info(), motion(120), 120., lambda _, t: wear.off_at(section, device, t))
    for part in (block, block.get('left_out', dict(devices={}))):
        part['devices'] = {device: value for value in part['devices'].values()}
    section['jumps'] = json.loads(json.dumps(block))
    return data


def compared(before, after):
    result = compare.analyze(before, after, roles=['right foot'])
    return result, result['pairs'][0]['metrics'], next((line['headline'] for line in result['summary']['checks']
                                                        if 'jumps' in line['headline']), None)


def test_jumps_follow_the_rule_of_the_interruptions():
    """One report can tell that the tracker lay on the floor for the first half, the other one cannot."""
    result, values, _ = compared(jumpy('one', 24, [(0., 60.)]), jumpy('two', 24))
    assert result['pairs'][0]['worn_time'] is False
    assert (values['large_jumps']['a'], values['large_jumps']['b'], values['pose_minutes']['a']) == (24, 24, 2)
    result, values, _ = compared(jumpy('one', 24, [(0., 60.)]), jumpy('two', 24, []))
    assert result['pairs'][0]['worn_time'] is True
    assert (values['large_jumps']['a'], values['large_jumps']['b'], values['pose_minutes']['a']) == (12, 24, 1)
    assert compare.covers(result['pairs']) == (
        'Interruptions, jumps and tracked minutes count only while the tracker was worn. This leaves out 12 large jumps '
        'in A and 0 in B. Everything else covers the full session.')


def test_a_tracker_that_cannot_be_judged_is_not_compared_by_worn_time():
    """Its report lists it with nothing left out. That is no proof that it was worn all the time."""
    result, values, _ = compared(jumpy('one', 24, [(0., 60.)]), jumpy('two', 24, [], judged=False))
    assert result['pairs'][0]['worn_time'] is False and values['large_jumps']['a'] == values['large_jumps']['b'] == 24


def test_half_the_worn_time_with_half_the_jumps_is_no_improvement():
    minutes = dict(a=20., b=10.)
    line, = jump_verdict.change('Waist', dict(a=60, b=30), minutes)
    assert line == dict(change='same', headline='Waist jumps of 15 cm or more in the replay: 60 in 20 minutes -> '
                                                '30 in 10 minutes, no clear change')
    line, = jump_verdict.change('Waist', dict(a=60, b=30), dict(a=20., b=19.))
    assert line['headline'].endswith('60 -> 30, better')
    line, = jump_verdict.change('Waist', dict(a=60, b=60), minutes)
    assert line['headline'].endswith('60 in 20 minutes -> 60 in 10 minutes, worse')
    line, = jump_verdict.change('Waist', dict(a=60, b=30), dict(a=None, b=10.))
    assert line['headline'].endswith('60 -> 30, better')


@pytest.mark.parametrize('damage', [None, [], dict(devices=5), dict(devices={'A': 5}),
                                    dict(devices={'A': dict(large_jumps=-1)})])
def test_a_damaged_list_of_left_out_jumps_leaves_out_nothing(damage):
    nothing = dict(large_jumps=0, freezes=0, largest_jump_m=None)
    assert jumps.left_out(dict(jumps=dict(left_out=damage)), 'A') == jumps.left_out(None, 'A') == nothing


def test_light_from_two_stations_is_compared_by_one_rule():
    from test_reach import side

    before, after = side('1' * 64, (1., 1., 1.), seconds=1800.), side('2' * 64, (1., 1., 1.), seconds=1800.)
    device = next(iter(before[0]['devices']))
    row = before[2]['two_stations']['devices'][device]
    row.update(counted_s=900., two_s=900., unworn_s=900., unworn_two_s=0.)
    after[2]['two_stations']['devices'][device].update(counted_s=1800., two_s=900.)
    worn = dict(devices={device: dict(tracker=True, judged=True, pose_s=900., off=[])})

    def shares():
        found = reach.compare(before, after)['rows'][0]
        return found['a_pct'], found['b_pct'], found['change']

    before[4]['replay']['worn'] = after[4]['replay']['worn'] = worn
    assert shares() == (100, 50, reach.LESS)
    # Only one report can tell. Both count all their time then, and nothing has changed.
    after[4]['replay'].pop('worn')
    assert shares() == (50, 50, reach.SAME)


# The live log of the whole session, the library and what is said about one disconnect.
def openhouse_log(tmp_path, *losses):
    """Its lines for these losses. The recording holds the seconds 5520 to 5760 of the session."""
    from test_log_stretch import section, session as stretch

    return section(tmp_path, stretch(*losses))


def test_the_live_log_finding_leaves_out_what_the_recording_shows_on_the_floor(tmp_path):
    from test_log_stretch import FOOT as LIVE

    replay = dict(worn=dict(devices={LIVE: dict(off=[dict(start_s=0., end_s=100., when='before')])}))
    live = openhouse_log(tmp_path, (LIVE, 5540, 50), (LIVE, 5700, 3), (LIVE, 60, 2))

    def told(replay):
        return findings.tracking('current', log_stretch.while_worn(live, replay))

    assert 'Tracking was lost for 50.000 s.' in told(None).observation
    assert 'Tracking was lost for 3.000 s.' in told(replay).observation and told(replay).target.endswith('-loss-2')
    # A loss that goes on after the pickup says how much of it counts.
    live = openhouse_log(tmp_path, (LIVE, 5600, 60))
    assert told(replay).observation.startswith('Tracking was lost for 60.000 s. 40 seconds of it while the tracker was '
                                               'worn.')
    # Outside the recording nobody knows whether it was worn.
    live = openhouse_log(tmp_path, (LIVE, 1000, 60), (LIVE, 5540, 50))
    assert 'Tracking was lost for 60.000 s.' in told(replay).observation
    live = openhouse_log(tmp_path, (LIVE, 5540, 50))
    assert told(replay).observation == 'No tracking interruptions while the trackers were worn.'


@pytest.mark.parametrize('section', [None, {}, dict(losses=[]), dict(losses=[], recording_window=dict(start_s='x', end_s=9)),
                                     dict(losses=5, recording_window=dict(start_s=0, end_s=9))])
def test_a_live_log_without_a_place_in_the_recording_stays_as_it_is(section):
    assert log_stretch.while_worn(section, dict(worn=dict(devices={}))) is section


def test_what_a_recording_leaves_out_is_not_said_about_the_live_log(tmp_path):
    from test_log_stretch import FOOT as LIVE

    scene = Scene(240)
    put_on(scene, 70, 2)
    scene.dark(CHEST, 20, 40)
    out, body, section = reports(tmp_path / 'a', scene)
    driver = dict(replay=section, current=openhouse_log(tmp_path, (LIVE, 631, 174)))
    result = verdicts.overview(body, driver, data(out, 'timeline'), None)
    assert result.live and result.left_out.startswith('In this recording: The first ')
    assert result.warning == 'In this recording: No tracking interruptions while the trackers were worn.'


def test_a_disconnect_right_after_it_lay_there_says_so(tmp_path):
    """The others went on, so it can have been worn. Battery says "not worn" about the same moment."""
    scene = Scene(600).off(FOOT, 250, 600).silent(FOOT, 330, 600)
    _, body, section = reports(tmp_path / 'a', scene)
    section['timeline'] = [e for e in section['timeline'] if not (e['device'] == FOOT and e['kind'] == 'lost')]
    section['timeline'].append(dict(device=FOOT, kind='disconnected', t=333.))
    section['losses'] = []
    result = verdicts.tracking(section, body, dict(duration_s=600.))
    assert result.headline.endswith('disconnected at 5:33 and did not come back.') and result.device == FOOT
    assert result.meaning.endswith('It was not worn just before that. If you had taken it off, ignore this.')
    section['timeline'][-1]['t'] = 420.
    assert 'not worn' not in verdicts.tracking(section, body, dict(duration_s=600.)).meaning


def gone(folder, *events, length=600):
    """Foot trackers that disconnect: FOOT lay on the floor until just before."""
    scene = Scene(length).off(FOOT, 20, 200)
    _, body, section = reports(folder, scene)
    section['timeline'] = [e for e in section['timeline'] if e['kind'] == 'tracking']
    section['timeline'] += [dict(device=device, kind='disconnected', t=t) for device, t in events]
    section['losses'] = []
    return body, section


def test_a_tracker_that_dropped_out_while_worn_goes_before_one_that_lay_there(tmp_path):
    body, section = gone(tmp_path / 'a', (FOOT, 203.), (KNEE, 400.))
    result = verdicts.tracking(section, body, dict(duration_s=600.))
    assert result.device == KNEE and 'not worn' not in result.meaning
    section['timeline'].pop()
    result = verdicts.tracking(section, body, dict(duration_s=600.))
    assert result.device == FOOT and 'not worn just before that' in result.meaning


def test_a_disconnect_that_comes_second_says_it_lay_there(tmp_path):
    body, section = gone(tmp_path / 'a', (FOOT, 203.))
    activity, lay = dict(duration_s=600.), 'disconnected at 3:23 and did not come back. It was not worn just before that.'
    section['losses'] = [dict(device=CHEST, start_s=50., end_s=50.4, duration_s=.4, recording_s=50.)]
    section['timeline'] += [dict(device=CHEST, kind=kind, t=t) for kind, t in (('lost', 50.), ('tracking', 50.4))]
    section['timeline'].sort(key=lambda e: e['t'])
    short = verdicts.tracking(section, body, activity)
    assert short.device == CHEST and short.warning.endswith(lay)
    # A lasting disconnect leads. Then the warning goes, with all of its sentences.
    section['jumps'] = dict(devices={})
    ahead = jump_verdict.lead(short, dict(replay=section), body, activity)
    assert ahead.headline.endswith('disconnected at 3:23 and did not come back.') and ahead.device == FOOT and not ahead.warning
    assert ahead.meaning.endswith(verdicts.PUT_AWAY)
    # A short one comes after a jump, in one sentence.
    section['losses'], section['jumps'] = [], dict(devices={CHEST: jumping([(300., .4)])})
    section['timeline'] = [e for e in section['timeline'] if e['device'] != CHEST or e['t'] < 50]
    section['timeline'].append(dict(device=FOOT, kind='tracking', t=203.5))
    behind = jump_verdict.lead(verdicts.tracking(section, body, activity), dict(replay=section), body, activity)
    assert behind.kind == 'jump' and behind.also.endswith(lay.replace('did not come back', 'had no tracking for 500 milliseconds'))


def test_a_headline_about_a_device_that_looks_not_worn_says_so():
    section = dict(losses=[dict(device=CHEST, start_s=10., end_s=20., duration_s=10., recording_s=10.)],
                   timeline=[dict(device=CHEST, kind=kind, t=t)
                             for t, kind in ((0., 'tracking'), (10., 'lost'), (20., 'tracking'))],
                   recording_offset_s=0.)
    body = dict(devices={CHEST: dict(guess=body_roles.NOT_WORN)})
    result = verdicts.tracking(section, body, dict(duration_s=60.))
    assert result.device == CHEST and result.meaning.endswith(verdicts.STILL)
    body['devices'][CHEST]['confirmed_role'] = 'chest'
    assert verdicts.STILL not in verdicts.tracking(section, body, dict(duration_s=60.)).meaning


def test_the_library_names_missing_samples_from_worn_time(tmp_path):
    scene = Scene(420)
    put_on(scene, 80, 15)
    out, _ = build(tmp_path / 'a', scene)
    sets = [data(out, stem) for stem in ('body_roles', 'loss_map', 'occlusion_map', 'light_planes', 'driver_log')]
    width = sets[1]['time_bin_s']
    sets[1]['devices'][CHEST] = dict(time_counts=[[2, 10, 500], [int(300 // width), 10, 40]])
    row, = (row for row in catalog.intervals(sets, {}) if row['metric'] == 'missing samples')
    assert row['missing'] == 40 and row['start_s'] == 300 // width * width
    sets[4]['replay'].pop('worn')
    row, = (row for row in catalog.intervals(sets, {}) if row['metric'] == 'missing samples')
    assert row['missing'] == 500


def test_the_assistant_tools_keep_every_field_about_worn_time(logged):
    mcp_server = pytest.importorskip('walkthrough.mcp_server')
    out, body, driver, _ = logged
    driver = json.loads(json.dumps(driver))
    driver['replay']['jumps'] = dict(jump_m=.05, devices={}, left_out=dict(devices={
        CHEST: dict(large_jumps=1, freezes=0, largest_jump_m=.2)}))
    driver['replay']['radio_link'] = [dict(device=CHEST, events=1, events_after_gap=0, before_pct=0., rest_pct=0.,
                                           missing_pct=0., worn_only=True)]
    kept = mcp_server._project(driver, mcp_server._SECTIONS['driver_log'])
    assert kept['while_recording'] == driver['while_recording']
    for block in ('worn', 'jumps', 'radio_link', 'losses'):
        assert kept['replay'][block] == driver['replay'][block], block
    coverage = data(out, 'occlusion_map')
    assert any('unworn_s' in row for row in coverage['two_stations']['devices'].values())
    fields = mcp_server._SECTIONS['occlusion_map']['two_stations']
    assert mcp_server._project(coverage['two_stations'], fields) == coverage['two_stations']


def test_a_shared_copy_keeps_the_worn_parts_and_no_name(logged, tmp_path):
    from walkthrough import anonymize

    out, *_ = logged
    copied = tmp_path / 'copy'
    shutil.copytree(out, copied)
    anonymize.apply(copied, {}, shared_recording='Shared session')
    text_ = (copied / 'driver_log.json').read_text(encoding='utf-8') + (copied / 'body_roles.json').read_text(encoding='utf-8')
    assert 'LHR-ABCDEF' not in text_
    live = data(copied, 'driver_log')['while_recording']
    row, = (row for row in live['devices'].values() if row.get('worn', {}).get('lost_s') == 8)
    assert driver_sidecar.usable(live) and row['worn']['jumps'] == 1


def test_the_wireless_card_tests_a_device_that_was_worn():
    """A spare in the next room has the worst link of all."""
    radio = dict(devices={name: dict(radio_exchange=dict(mean_loss_pct=rate))
                          for name, rate in ((SPARE, 40.), (WAIST, 3.))})
    body = dict(devices={SPARE: dict(guess='foot'), WAIST: dict(guess='waist')})
    first = verdicts._named_wireless(radio, body)
    assert first.device == SPARE and 'This is the highest rate measured.' in first.meaning
    body['devices'][SPARE]['guess'] = body_roles.NOT_WORN
    result = verdicts._named_wireless(radio, body)
    assert result.device == WAIST and 'This is the highest rate of the devices that were worn.' in result.meaning
    # With nothing else measured, its numbers are still shown.
    assert verdicts._named_wireless(dict(devices={SPARE: radio['devices'][SPARE]}), body).device == SPARE


def test_rejected_light_points_to_a_time_when_the_device_was_worn():
    def group(device, *times):
        return dict(device=device, base='LHB-12345678', reason='residual', count=len(times),
                    runs=[dict(t=t) for t in times])

    section = dict(recording_offset_s=0., light_windows=[], rejections=dict(
        counts_match=True, bases={'LHB-12345678': 5}, parsed=5,
        groups=[group(CHEST, 10., 20.), group(WAIST, 15., 90., 95.)]))
    found, = findings.light_use('replay', section)
    assert found.device == CHEST and '10.000 s' in found.source
    section['worn'] = dict(devices={name: dict(off=[dict(start_s=0., end_s=60., when='before')])
                                    for name in (CHEST, WAIST)})
    found, = findings.light_use('replay', section)
    assert found.device == WAIST and '90.000 s' in found.source and found.target.endswith('-reject-1')
    section['rejections']['groups'].pop()
    found, = findings.light_use('replay', section)
    assert found.device == CHEST


def test_a_tracker_without_a_position_is_not_counted_as_worn():
    devices = {name: dict(guess='waist', evidence=dict(pose_s=60.)) for name in (CHEST, WAIST, KNEE)}
    radio = dict(devices={name: dict(missing_pct=1.) for name in devices})
    assert health.usual(health.context(dict(devices=devices), radio)).startswith('Typical for your 3 worn trackers:')
    devices[KNEE].update(guess='unknown', evidence=dict(pose_s=0.))
    rows = health.context(dict(devices=devices), radio)
    assert health.usual(rows).startswith('Typical for your 2 worn trackers:')
    assert rows[KNEE]['worn_on'] == 'No position in the replay'
