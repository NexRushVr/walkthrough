"""What each report says about time in which a tracker was not worn. Synthetic data only."""

import json
import re

import pytest

from walkthrough import anonymize, body_names, catalog, cli, compare, health, report, timeline_page, verdicts, wear
from fixtures.make_synthetic import DEVICES
from test_verify_changes import routine
from test_wear import put_on
from worn_fixture import CHEST, FOOT, FOOT2, HAND, KNEE, WAIST, Scene

LEFT_OUT = ('Time before a tracker was put on is not counted: up to 1:20 for the first one, up to 2:35 for the last. '
            '{foot} was put down from 5:40 to 6:40. That time does not count for it. This leaves out 2 interruptions, 40 seconds without tracking.')


def build(folder, scene):
    """The report pages of an invented recording, as the app and the command line write them."""
    folder.mkdir()
    events = folder / 'stdout.jsonl'
    events.write_text('')
    out = folder / 'out'
    out.mkdir()
    mapping = cli._render_reports(scene.cache(folder / 'cache.npz'), out, None, None, lambda *_: None, stdout=events)
    return out, mapping


def data(out, stem):
    return json.loads((out / f'{stem}.json').read_bytes())


def text(out, page):
    return re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', (out / page).read_text(encoding='utf-8')))


@pytest.fixture(scope='module')
def session(tmp_path_factory):
    """Put on one by one, chest lost on the floor and for real, a foot put down for a minute."""
    scene = Scene(420)
    put_on(scene, 80, 15)
    scene.off(FOOT2, 340, 400)
    scene.dark(CHEST, 30, 60).dark(CHEST, 300, 303).dark(FOOT2, 360, 370)
    return build(tmp_path_factory.mktemp('worn') / 'session', scene)


def test_the_first_page_says_what_is_left_out_and_links_to_it(session):
    out, _ = session
    said = text(out, 'index.html')
    assert f'{CHEST} lost tracking for 3 seconds.' in said
    assert LEFT_OUT.format(foot='Your right foot tracker') in said
    page = (out / 'index.html').read_text(encoding='utf-8')
    assert '<a href="driver_log.html#worn">Show what was left out</a>' in page
    assert 'id="worn"' in (out / 'driver_log.html').read_text(encoding='utf-8')


def test_nothing_is_missing_from_the_details(session):
    """Every interruption stays in the driver page, the timeline and the data, with its reason."""
    out, _ = session
    rows = data(out, 'driver_log')['replay']['losses']
    assert [(r['device'], r['recording_s'], r.get('worn_s')) for r in rows] == [
        (CHEST, 30, 0), (CHEST, 300, None), (FOOT2, 360, 0)]
    clips = data(out, 'timeline')['clips']
    events = [e for clip in clips for e in clip['evidence'] if e['kind'] == 'loss']
    assert sorted((e['start_s'], e.get('not_worn', False)) for e in events) == [(30, True), (300, False), (360, True)]
    assert [verdicts.worn_clip(clip) for clip in clips].count(True) == 1
    said = text(out, 'timeline.html')
    assert 'are from time when the tracker was not worn.' in said and ', not worn)' in said
    assert text(out, 'driver_log.html').count('No, not worn') == 2


def test_the_timeline_leaves_out_the_same_interruptions_as_the_headline(tmp_path):
    """A foot tracker and a controller go dark in the hand, just before they lie there for good."""
    scene = Scene(600).off(FOOT, 400, 600).off(HAND, 500, 600)
    scene.dark(FOOT, 399.5, 470).dark(HAND, 498.5, 600)
    out, _ = build(tmp_path / 'down', scene)
    section, activity = data(out, 'driver_log')['replay'], data(out, 'timeline')
    assert [loss['worn_s'] for loss in section['losses']] == [0, 0]
    events = [e for clip in activity['clips'] for e in clip['evidence'] if e['kind'] == 'loss']
    assert len(events) == 2 and all(e['not_worn'] for e in events)
    result = verdicts.tracking(section, activity=activity)
    assert (result.rating, result.headline) == (
        verdicts.GOOD, 'No tracking interruptions while the trackers were worn.')
    assert FOOT in result.left_out and HAND in result.left_out and 'This leaves out 2 interruptions' in result.left_out
    clips = verdicts.timeline(activity, section, result)
    assert (clips.rating, clips.headline) == (verdicts.GOOD, 'No problem clips while the trackers were worn.')


def test_a_clip_with_one_worn_event_counts():
    clip = dict(start_s=0, end_s=9, evidence=[dict(not_worn=True), dict(kind='loss')])
    assert verdicts.worn_clip(clip) and not verdicts.worn_clip(dict(clip, evidence=[dict(not_worn=True)]))
    page = timeline_page.summary(dict(quiet_pct=0, clips=[dict(clip, evidence=[dict(not_worn=True)])]))
    assert page.endswith('1 of them is from time when the tracker was not worn.')


def test_the_body_map_and_tracker_health_count_the_same_interruptions(session):
    out, _ = session
    losses = data(out, 'role_map')['losses']
    assert losses['total'] == 1 and len(losses['placed']) + len(losses['unplaced']) == 1
    assert 'driver_log.json counts 1 replay tracking interruption. Matches.' in text(out, 'role_map.html')
    body, radio, driver, activity = (data(out, stem) for stem in ('body_roles', 'loss_map', 'driver_log', 'timeline'))
    rows = health.context(body, radio, driver['replay'], activity)
    assert {name: row['interruptions'] for name, row in rows.items() if row['interruptions']} == {CHEST: 1}


def test_the_sentence_names_a_body_part_only_when_it_is_known(session):
    out, _ = session
    body, section, activity = (data(out, stem) for stem in ('body_roles', 'driver_log', 'timeline'))
    section = section['replay']
    assert verdicts.tracking(section, body, activity).left_out == LEFT_OUT.format(foot='Your right foot tracker')
    assert FOOT2 not in wear.described(section, 420, body_names.inside(body))
    del body['devices'][FOOT2]['recognized']
    assert verdicts.tracking(section, body, activity).left_out == LEFT_OUT.format(foot=FOOT2)


def test_station_coverage_per_body_part_counts_only_worn_time(session):
    out, _ = session
    counted = data(out, 'occlusion_map')['two_stations']['devices']
    section = data(out, 'driver_log')['replay']
    for name in (CHEST, FOOT, FOOT2):
        off = sum(end - start for start, end, _ in wear.spans(section, name))
        assert off > 60 and counted[name]['counted_s'] == pytest.approx(420 - off, abs=.3)


def test_the_library_keeps_the_worn_part_of_an_interruption(tmp_path):
    scene = Scene(420)
    on = put_on(scene, 80, 15)[CHEST]
    scene.dark(CHEST, 50, on + 63)
    out, _ = build(tmp_path / 'part', scene)
    reports = [data(out, stem) for stem in ('body_roles', 'loss_map', 'occlusion_map', 'light_planes', 'driver_log')]
    row, = (row for row in catalog.intervals(reports, {}) if row['metric'] == 'tracking loss')
    assert row['duration_s'] == reports[4]['replay']['losses'][0]['worn_s'] == pytest.approx(63, abs=2)
    assert row['start_s'] == pytest.approx(on, abs=2)  # so that start and length name the part that counts
    reports[4]['replay']['losses'][0].pop('worn_s')
    row, = (row for row in catalog.intervals(reports, {}) if row['metric'] == 'tracking loss')
    assert (row['start_s'], row['duration_s']) == (50, 153)


def test_an_anonymous_report_keeps_the_block_and_no_name(session, tmp_path):
    out, mapping = session
    copy = tmp_path / 'shared'
    copy.mkdir()
    for path in out.iterdir():
        (copy / path.name).write_bytes(path.read_bytes())
    anonymize.apply(copy, mapping, shared_recording='Shared session')
    for path in copy.iterdir():
        assert 'LHR-' not in path.read_text(encoding='utf-8'), path.name
    section = data(copy, 'driver_log')['replay']
    chest, foot = mapping[CHEST], mapping[FOOT2]
    assert wear.spans(section, chest) and wear.spans(section, foot)
    assert wear.left_out(section, 420) == LEFT_OUT.format(foot=foot)
    assert f'{chest} at ' in text(copy, 'timeline.html')


def test_a_comparison_counts_worn_time_only_when_both_reports_can(session, tmp_path):
    out, _ = session
    side = [data(out, stem) for stem in ('body_roles', 'loss_map', 'occlusion_map', 'light_planes', 'driver_log')]
    worn, everything = (compare.metrics(side, CHEST, worn=flag) for flag in (True, False))
    rate = next(key for key in worn if 'per' in key and 'loss' in key)
    assert worn[rate] == pytest.approx(1 / (side[4]['replay']['worn']['devices'][CHEST]['pose_s'] / 60), rel=.01)
    assert everything[rate] > worn[rate]
    old = json.loads(json.dumps(side))
    del old[4]['replay']['worn']
    for loss in old[4]['replay']['losses']:
        loss.pop('worn_s', None)
    same = [f'A:{CHEST}=B:{CHEST}']
    row, = compare.analyze(side, old, same)['pairs']
    assert row['metrics'][rate]['a'] == row['metrics'][rate]['b'] == pytest.approx(everything[rate], abs=1e-5)
    row, = compare.analyze(side, side, same)['pairs']
    assert row['metrics'][rate]['a'] == row['metrics'][rate]['b'] == pytest.approx(worn[rate], abs=1e-5)


FULL = 'Each row covers the full session.'
WORN = 'nterruptions and tracked minutes count only while the tracker was worn.'


def repeat(take, count, off=(), pose_s=80.):
    """A repeat for the comparison, with one tracker that lost tracking every ten seconds and lay down in off."""
    data = routine(take, count)
    section, device = data[4]['replay'], DEVICES[0]
    for loss in section['losses']:
        loss['recording_s'] = loss['start_s']
    section['worn'] = dict(devices={device: dict(tracker=True, pose_s=pose_s, off=[
        dict(start_s=a, end_s=b, when='between') for a, b in off])})
    wear.mark(section, 120.)
    return data


def test_a_comparison_says_which_time_it_left_out(session, tmp_path):
    before, after = repeat('one', 5, [(0., 25.)]), repeat('two', 3)
    result = compare.analyze(before, after, roles=['right foot'])
    row, = result['pairs']
    assert row['worn_time'] is True and row['left_out'] == dict(a=3, b=0)
    assert row['metrics']['losses'] == dict(a=2, b=3, delta=1)
    note = result['summary']['worn']
    assert note == ('Interruptions and tracked minutes count only while the tracker was worn. '
                    'This leaves out 3 interruptions in A and 0 in B. Everything else covers the full session.')
    page = compare.render(result)
    assert note in page and FULL not in page and page.index(note) < page.index('<details>')
    compare.write(result, tmp_path / 'compared')
    saved = json.loads((tmp_path / 'compared' / 'compare.json').read_bytes())
    assert saved['pairs'][0]['worn_time'] is True and saved['summary']['worn'] == note
    # One report that cannot tell: both sides count everything, and the page says so.
    before[4]['replay'].pop('worn')
    result = compare.analyze(before, after, roles=['right foot'])
    assert result['pairs'][0]['worn_time'] is False and 'left_out' not in result['pairs'][0]
    assert result['pairs'][0]['metrics']['losses']['a'] == 5 and result['summary']['worn'] == ''
    assert FULL in compare.render(result) and WORN not in compare.render(result)
    # The same recording twice is refused. The measurements below that still say what they count.
    out, _ = session
    side = [data(out, stem) for stem in ('body_roles', 'loss_map', 'occlusion_map', 'light_planes', 'driver_log')]
    page = compare.render(compare.analyze(side, side, [f'A:{CHEST}=B:{CHEST}']))
    assert WORN in page and 'This leaves out 1 interruption in A and 1 in B.' in page and FULL not in page


def test_a_comparison_of_some_trackers_by_worn_time_names_them():
    pairs = [dict(role='right foot', device='pair-1', worn_time=True, left_out=dict(a=1, b=0)),
             dict(role='unknown', device='pair-2', worn_time=False)]
    assert compare.covers(pairs).startswith('For right foot, i' + WORN) and compare.covers(pairs[1:]) == FULL
    assert compare.covers([dict(pairs[1], worn_time=True, left_out=dict(a=0, b=0)), pairs[1]]) == (
        f'For pair-2, i{WORN} Everything else covers the full session.')


def test_a_comparison_needs_a_minute_of_worn_time():
    before, after = repeat('one', 5, [(0., 25.)], pose_s=30.), repeat('two', 3)
    result = compare.analyze(before, after, roles=['right foot'])
    assert not result['summary']['checks'] and result['summary']['caveats'] == [
        'Too little tracking time. Record at least 60 seconds of tracked movement each time.']


def test_a_receiver_that_stops_after_a_session_starts_is_still_the_first_thing_said(tmp_path):
    """Three trackers go dark at the same moment while the wearer moves on, right after two were put on."""
    scene = Scene(420)
    put_on(scene, 80, 15)
    for name in (CHEST, WAIST, KNEE):
        scene.silent(name, 163, 420)
    out, _ = build(tmp_path / 'stop', scene)
    section = data(out, 'driver_log')['replay']
    assert len(wear.counted(section)) == 3
    result = verdicts.tracking(section, activity=data(out, 'timeline'))
    assert result.rating == verdicts.PROBLEM and result.left_out == ''


def test_an_interruption_that_began_on_the_floor_says_how_much_of_it_counts(tmp_path):
    scene = Scene(420)
    on = put_on(scene, 80, 15)[CHEST]
    scene.dark(CHEST, 50, on + 63)
    out, _ = build(tmp_path / 'part', scene)
    section = data(out, 'driver_log')['replay']
    loss, = section['losses']
    assert wear.part(section, loss) == '63 seconds of it while the tracker was worn.'
    assert not wear.part(section, dict(loss, worn_s=0)) and wear.cell(section, loss) == '63 s of it'
    said = text(out, 'index.html')
    assert f'{CHEST} lost tracking for 63 seconds.' in said and 'Time lost while worn' in said
    assert 'and returned after 153 seconds. 63 seconds of it while the tracker was worn.' in said
    assert LEFT_OUT.split(' {foot}')[0] in said and 'This leaves out' not in said


def test_a_tracker_switched_off_on_the_floor_is_not_said_to_have_been_worn(tmp_path):
    """The others go on, so its time counts. Nobody can know that it was worn."""
    scene = Scene(600).off(FOOT, 250, 600).dark(FOOT, 280, 600).silent(FOOT, 330, 600)
    out, _ = build(tmp_path / 'off', scene)
    section = data(out, 'driver_log')['replay']
    loss, = section['losses']
    (_, end, _), = wear.spans(section, FOOT)
    assert loss['worn_s'] == pytest.approx(600 - end) and end == pytest.approx(330, abs=2)
    unknown = f"We can't tell whether it was worn after {report.recording_time(end)}, so that time counts."
    assert wear.part(section, loss) == unknown and unknown in text(out, 'index.html').replace('&#x27;', "'")
    assert wear.cell(section, loss) == f"{loss['worn_s']:g} s of it, can't tell if worn"
    assert 'while the tracker was worn' not in text(out, 'index.html')
    # Lost while worn and put down later, it was never seen again: the rest of the recording is not counted.
    loss = dict(device=FOOT, recording_s=150., start_s=150., end_s=None, duration_s=None, worn_s=50.)
    rows = [dict(start_s=200., end_s=300., when='after')]
    section = dict(worn=dict(devices={FOOT: dict(tracker=True, off=rows)}), losses=[loss])
    assert wear.part(section, loss) == '' and wear.cell(section, loss) == '50 s of it'
    rows[0]['when'] = 'between'  # it disconnected there
    assert wear.part(section, dict(loss, disconnected_s=300.)) == ''


def test_reports_from_before_this_say_nothing_new(session):
    out, _ = session
    driver, activity = data(out, 'driver_log'), data(out, 'timeline')
    del driver['replay']['worn']
    for loss in driver['replay']['losses']:
        loss.pop('worn_s', None)
    result = verdicts.tracking(driver['replay'], activity=activity)
    assert result.left_out == '' and result.headline == '3 tracking interruptions in replay.'
    assert wear.section(driver['replay']) == '' and wear.described(driver['replay'], 420) == ''
