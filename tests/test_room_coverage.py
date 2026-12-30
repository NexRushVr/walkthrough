"""The same station evidence in room coverage, comparisons and copies."""
import json

import numpy as np
import pytest

from walkthrough import (compare, findings, light_planes, loss_map, occlusion_map, reach, role_map, room3d, timeline,
                         verdicts)


FIRST, SPARE = 'LHR-ABCDEF01', 'LHR-ABCDEF02'
HERE, OLD = 'LHB-ABCDEF01', 'LHB-ABCDEF02'


def room():
    # Both trackers face the station. A spare on the charger never catches its light.
    n = 1000
    meta = dict(endpoints=[], model='Tracker', hardware_role='', **{'class': 'tracker'})
    info = dict(devices=[FIRST, SPARE], stations=[HERE], bin_s=.1, channels=[1], metadata=[meta, meta],
                recording='test', documented_floor_y_m=0.)
    a = dict(pos=np.tile([0., 1., -1.], (n, 2, 1)), quat=np.tile([1., 0., 0., 0.], (n, 2, 1)),
             motion=np.zeros((n, 2, 3)), kind=np.ones((n, 2)), received=np.ones((n, 2)), missing=np.zeros((n, 2)),
             base_pos=np.array([[0., 1., 0.]]), base_rot=np.eye(3)[None], normals=np.tile([0., 0., 1.], (2, 3, 1)),
             points=np.zeros((2, 3, 3)), beams=np.zeros((n, 2, 1)), seen=np.zeros((n, 2, 1)))
    a['pos'][:, 1, 0] = .5
    a['beams'][:, 0] = a['seen'][:, 0] = 12
    return info, a


def off(name, end):
    span = dict(start_s=0., end_s=end, when='whole' if end == 100 else 'before')
    return dict(worn=dict(duration_s=100., devices={name: dict(off=[span])}))


def card(data):
    return verdicts.coverage(data, supported=True, paired=True)


def side(data):
    return dict(devices={FIRST: {}, SPARE: {}}), {}, data, dict(pairs=[dict(base=HERE, channel=1)]), dict(replay={})


def test_spare_makes_neither_a_shadow_nor_a_missing_measurement():
    info, a = room()
    data = occlusion_map.analyze(info, a, 3, section=off(SPARE, 100))
    base = data['bases'][HERE]
    assert card(data).rating == compare.coverage_rating(side(data)) == verdicts.GOOD
    assert base['shadow_voxels'] == 0 and len(base['cells']) == 1
    assert all(d['pose_bins'] == 0 for d in base['devices'] if d['device'] == SPARE)
    assert findings.coverage(data).state == findings.CLEAR
    assert 'Very little light' not in occlusion_map.render(data)
    # Without proof that the second tracker was put aside, the very same gap matters.
    assert card(occlusion_map.analyze(info, a, 3)).rating == verdicts.CHECK


def test_only_the_worn_part_counts_even_when_a_tracker_was_dark_for_most_of_the_recording():
    info, a = room()
    a['seen'][900:, 1] = a['beams'][900:, 1] = 12
    data = occlusion_map.analyze(info, a, 3, section=off(SPARE, 90))
    base = data['bases'][HERE]
    assert card(data).rating == verdicts.GOOD
    assert [d['pose_bins'] for d in base['devices']] == [1000, 100]
    assert base['shadow_voxels'] == 0
    # Plant a real failure on the body.
    a['seen'][900:, 1] = 0
    bad = occlusion_map.analyze(info, a, 3, section=off(SPARE, 90))
    assert card(bad).rating == verdicts.CHECK
    assert findings.coverage(bad).device == SPARE


def test_only_an_unworn_tracker_saw_light():
    info, a = room()
    s = off(FIRST, 100)
    data = occlusion_map.analyze(info, a, 3, section=s)
    assert data['bases'][HERE]['active_s'] == 0
    assert card(data).rating == verdicts.UNKNOWN
    assert not role_map.analyze(info, a, side(data)[0], dict(replay=s))['coverage_measured']


def test_two_station_count_needs_a_worn_device():
    info, a = room()
    assert reach.measure(info, a, a['kind'] == 1, off(FIRST, 100))['stations'] == 0


def test_stored_stations_do_not_block_a_good_rating_or_renumber_links():
    info, a = room()
    a['seen'][:, 1] = 12
    data = occlusion_map.analyze(info, a, 3)
    base = data['bases'][HERE]
    old = dict(base, channel=0, active_s=0., devices=[dict(d, adjusted_expected=0, adjusted_seen=0)
                                                     for d in base['devices']])
    data['bases'] = {OLD: old, HERE: base}
    assert card(data).rating == compare.coverage_rating(side(data)) == verdicts.GOOD
    assert occlusion_map.ranked_stations(data) == [(occlusion_map.CLEAR, 1, 'Base station 1', 'No low coverage found')]
    assert findings.coverage(data).state == findings.CLEAR
    page = occlusion_map.render(data)
    assert 'href="#station-1"' in page and 'href="#station-0"' not in page
    assert 'not seen' in page.lower()
    # A known channel with too little light is still a real station to check.
    old['channel'] = 3
    assert card(data).rating == compare.coverage_rating(side(data)) == verdicts.UNKNOWN
    old['channel'] = 0
    del data['bases'][HERE]
    assert card(data).rating == verdicts.UNKNOWN


def test_body_map_cannot_establish_light_from_charger_time():
    info, a = room()
    a['seen'][900:] = 0
    data = role_map.analyze(info, a, side({})[0], dict(replay=off(FIRST, 90)))
    assert not data['coverage_measured']


def test_other_maps_do_not_draw_old_stations_as_part_of_this_room():
    info, a = room()
    info.update(stations=[HERE, OLD], channels=[1, 0])
    a.update(base_pos=np.array([[0., 1., 0.], [1., 1., 1.]]), base_rot=np.tile(np.eye(3), (2, 1, 1)))
    a['seen'] = np.pad(a['seen'], ((0, 0), (0, 0), (0, 1)))
    body = role_map.analyze(info, a, side({})[0], {})
    assert body['base_count'] == 1 and list(body['stations']) == [HERE]
    assert list(room3d.room_payload(info, a, {}, {}, {}, None)['bases']) == [HERE]
    assert list(loss_map.analyze(info, a)['stations']) == [HERE]


def test_worn_rejections_decide_which_station_to_check():
    def group(station, times):
        return dict(device=FIRST, base=station, reason='residual', count=len(times), runs=[dict(t=t) for t in times])

    r = dict(groups=[group(OLD, [2., 3., 4.]), group(HERE, [1., 60.])], counts_match=True,
             bases={OLD: 3, HERE: 2}, parsed=5)
    replay = dict(off(FIRST, 50), recording_offset_s=0, rejections=r, light_windows=[])
    found, = findings.light_use('replay', replay)
    assert found.observation.startswith(f'{HERE} accounts for 1 of 1') and found.target.endswith('reject-1')
    reports = side({})
    reports[4]['replay'] = replay
    assert compare.base_metrics(reports, FIRST, OLD)['rejection_runs'] == 0
    assert compare.base_metrics(reports, FIRST, HERE)['rejection_runs'] == 1


def test_report_and_room_map_lead_with_the_same_station():
    weak = dict(channel=1, devices=[dict(device=FIRST, adjusted_expected=1000, adjusted_seen=100)])
    blocked = dict(channel=2, devices=[dict(device=FIRST, adjusted_expected=1000, adjusted_seen=700)],
                   blockers=[dict(confidence='probable')])
    data = dict(bases={HERE: weak, OLD: blocked})
    assert 'station 2' in card(data).headline
    assert findings.coverage(data).target == 'occlusion_map.html#station-1'


def test_a_known_rest_stays_out_even_when_the_other_recording_lacks_wear():
    from test_reach import side as recording

    a, b = recording('one', [1., 1., 1.]), recording('two', [1., 1., 1.])
    a[2]['two_stations']['devices'][FIRST].update(counted_s=600., two_s=600., unworn_s=600., unworn_two_s=0.)
    a[4]['replay']['worn'] = dict(devices={FIRST: dict(off=[dict(start_s=0., end_s=600., when='before')])})
    row = reach.compare(a, b)['rows'][0]
    assert row['a_pct'] == row['b_pct'] == 100


def test_mixed_timing_does_not_blame_a_station(tmp_path):
    from test_diagnostics import pair

    cache = tmp_path / 'cache.npz'
    np.savez(cache, light_planes=json.dumps([dict(pair(), device=FIRST), dict(pair(), device=SPARE)]))
    path = light_planes.run(cache, tmp_path, 'test', section=off(SPARE, 50))
    data = json.loads(path.read_bytes())
    assert [p['device'] for p in data['pairs'] if p['verdict'] == 'plane_split'] == [FIRST]
    assert all(f.device != SPARE for f in findings.plane_findings(data))
    assert 'not worn' in path.with_suffix('.html').read_text(encoding='utf-8')


def test_split_activity_counts_worn_seconds_before_choosing_the_peak():
    pairs = [dict(device=FIRST, channel=1, counts=[[2, 500, 400], [55, 500, 0]])]
    assert list(timeline.split_activity(pairs, off(FIRST, 50))) == []
    pairs[0]['counts'][1][2] = 200
    event, = timeline.split_activity(pairs, off(FIRST, 50))
    assert event['start_s'] == 55 and event['sweeps'] == 500 and event['doubled'] == 200


def test_extra_saved_entry_on_one_side_does_not_change_rooms():
    from test_sessions import room_pair

    a, b = room_pair()
    b[2]['bases'][OLD] = dict(channel=0, active_s=0.)
    assert compare.room_signature(a, b)['status'] == 'same'


def test_idle_entries_are_not_rows_of_empty_differences():
    from test_sessions import room_pair

    a, b = room_pair()
    b[2]['bases'][OLD] = dict(channel=0, active_s=0.)
    assert (None, OLD) not in compare.base_pairs(a, b)


def test_comparison_explains_what_the_station_counts_leave_out():
    from test_sessions import room_pair

    a, b = room_pair()
    b[2]['worn_only'] = True
    result = compare.analyze(a, b, roles=['left foot'])
    assert 'not worn' in result['summary']['worn']
    assert 'Each row covers the full session' not in compare.render(result)


def test_worn_time_is_bounded_by_worn_positions():
    info, a = room()
    a['kind'][500:900, 0] = 0
    row = reach.measure(info, a, a['kind'] == 1, off(FIRST, 50))['devices'][FIRST]
    assert row['counted_s'] == 10


def test_saved_entry_does_not_hide_a_real_sighting_outside_the_other_map():
    from test_sessions import room_pair

    a, b = room_pair()
    b[2]['bases'][OLD] = dict(channel=0, active_s=0.)
    a[4]['replay']['timeline'] = [dict(base=OLD)]
    assert compare.room_signature(a, b)['status'] == 'unknown'


def test_no_channel_measurements_do_not_prove_the_station_was_never_seen():
    pytest.importorskip('imgui_bundle')
    from walkthrough.app.panels import PanelData

    base = dict(channel=0, active_s=0., devices=[], blockers=[], lit_voxels=0, shadow_voxels=0)
    data = PanelData({}, {}, dict(bases={OLD: base}), {}, {}, [], {}, {})
    assert 'Not measured' in data.station_table[1][0]
