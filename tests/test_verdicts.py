"""Display rules use structured report data, never symptom wording. Live-log rules: test_log_stretch.py."""

import pytest

from walkthrough import driver_log, verdicts as v
from walkthrough.report import recording_time
from walkthrough.room3d import pack_reflections


def replay(*events):
    changes = [(0, d, 'tracking') for d in dict.fromkeys(d for d, _ in events)] or [(0, 'A', 'tracking')]
    for i, (device, duration) in enumerate(events):
        start = i * 3 + 1
        changes.append((start, device, 'lost'))
        if duration is not None:
            changes.append((start + duration, device, 'tracking'))
        elif i + 1 < len(events):
            changes.extend([(start + 1, device, 'disconnected'), (start + 2, device, 'tracking')])
    return dict(driver_log.breakdown([], changes), recording_offset_s=1)


@pytest.mark.parametrize('events,rating', [
    ([], v.GOOD), ([('A', .3)], v.CHECK), ([('A', .1), ('B', .2)], v.CHECK),
    ([('A', 1)], v.PROBLEM), ([('A', .1), ('A', .2)], v.PROBLEM),
    ([('A', None)], v.CHECK), ([('A', None), ('A', None)], v.PROBLEM),
])
def test_tracking(events, rating):
    section = replay(*events)
    result = v.tracking(section)
    assert result.rating == rating
    if any(t is None for _, t in events):
        assert 'Recovery time unknown' in result.warning
        assert result.facts[1][1] == 'Unknown'


def test_tracking_needs_timing_and_uses_the_last_known_position():
    section = replay(('A', .11))
    body = dict(devices={'A': dict(guess='right elbow')})
    roles = dict(losses=dict(placed=[dict(device='A', recording_s=2, last_known_s=.2, role='other')]))
    result = v.tracking(section, body, roles=roles)
    assert result.placement == 'Possibly your right elbow'
    assert [item[1] for item in result.facts] == ['0:02.00', '110 milliseconds', '1.8 seconds earlier']
    assert result.spot == 'other'
    assert recording_time(420.628, 2) == '7:00.63'
    assert recording_time(59.999, 2) == '1:00.00'
    assert recording_time(430.738) == '7:11'
    assert v.tracking(dict(section, timeline=[])).rating == v.UNKNOWN
    assert v.tracking(dict(section, recording_offset_s=None)).rating == v.UNKNOWN
    section['timeline'].append(dict(kind='lost', t=None))
    assert v.tracking(section).rating == v.UNKNOWN
    section['losses'][0]['duration_s'] = float('nan')
    assert v.tracking(dict(section, timeline=replay()['timeline'])).rating == v.UNKNOWN


def test_inconsistent_times_and_incomplete_reflections_are_unknown():
    section = replay(('A', .5))
    section['losses'][0]['recording_s'] = 3
    assert v.tracking(section).rating == v.UNKNOWN
    assert v.reflections(dict(aligned=True, complete=False, hits=[{}], surfaces=[])).rating == v.UNKNOWN


def test_overview_prioritizes_repeats_while_details_show_longest():
    from walkthrough import catalog, findings

    section = replay(('A', .75), ('B', .25), ('B', .25))
    body = dict(devices={'A': {}, 'B': {}}, inputs={'recording': {'sha256': 'c' * 64}})
    catalog.apply_roles(body, {'c' * 64: {'confirmed_roles': {'B': 'left foot'}}})
    lead = v.overview(body, {'replay': section}, None, None)
    assert lead.device == 'B' and lead.placement == 'Confirmed left foot'
    assert findings.tracking('replay', section, True).device == 'A'


def test_overview_facts_and_warning_survive_a_more_severe_event():
    driver = dict(replay=replay(('A', 4), ('B', None)))
    result = v.overview({}, driver, {}, {})
    assert result.device == 'A' and 'Recovery time unknown' in result.warning
    assert v.overview({}, dict(replay=replay()), {}, {}).facts[-1][1] == '0'
    assert v.overview({}, {}, {}, {}).facts[-1][1] == 'Unknown'


def test_timeline_requires_timed_evidence_and_ignores_highlights():
    data = dict(clips=[], duration_s=6, highlights=[{}], devices={'A': dict(bins=[dict(activity='fast')])})

    def check(section):
        return v.timeline(data, section, v.tracking(section, activity=data)).rating

    assert check(replay()) == v.GOOD
    assert check(None) == v.UNKNOWN
    event = dict(start_s=2, end_s=3, kind='jump', device='A')
    data['clips'].append(dict(evidence=[event]))
    assert check(replay()) == v.CHECK
    event.update(kind='loss', recovered=True)
    assert check(replay(('A', 1))) == v.PROBLEM
    assert v.tracking(replay(('A', 1)), activity=data).clip == 1
    event['end_s'] = 2.1
    assert check(replay(('A', .1))) == v.CHECK
    assert check(replay(('A', .1), ('A', .2))) == v.PROBLEM
    data['unplaced_problems'] = 1
    assert check(replay()) == v.UNKNOWN


def test_room_limits_and_probable_obstruction():
    row = dict(adjusted_expected=139, adjusted_seen=44)
    base = dict(devices=[row], blockers=[])
    room = dict(bases={'Station': base})
    assert v.coverage(room, True, True).rating == v.UNKNOWN
    row.update(adjusted_expected=140)
    assert v.coverage(room, False, True).rating == v.coverage(room, True, False).rating == v.UNKNOWN
    assert v.coverage(room, True, True).rating == v.GOOD
    base['blockers'].append(dict(confidence='probable'))
    assert v.coverage(room, True, True).rating == v.CHECK
    base['blockers'].clear()
    row.update(adjusted_expected=200)
    assert v.coverage(room, True, True).rating == v.CHECK
    row.update(adjusted_seen=0)
    assert v.coverage(room, True, True).rating == v.PROBLEM
    base['devices'].append(dict(adjusted_seen=180, adjusted_expected=200))
    assert v.coverage(room, True, True).rating == v.CHECK


def test_tracker_assignments_override_guesses():
    a, b = dict(guess='left elbow'), dict(guess='left elbow')
    body = dict(devices={'A': a, 'B': b})
    assert v.trackers(body).rating == v.CHECK
    b.update(confirmed_role='right foot')
    assert v.trackers(body).rating == v.GOOD
    a.update(confirmed_role='right foot')
    assert v.trackers(body).rating == v.PROBLEM
    assert v.trackers(dict(devices={'A': dict(guess='static / not worn')})).rating == v.UNKNOWN


@pytest.mark.parametrize('pct,rating', [(None, v.UNKNOWN), (0, v.GOOD), (.01, v.CHECK), (19.99, v.CHECK),
                                        (20, v.PROBLEM), (float('nan'), v.UNKNOWN)])
def test_motion_gaps_are_never_used_to_rate_wireless(pct, rating):
    radio = dict(devices={'A': dict(missing_pct=60, radio_exchange=dict(mean_loss_pct=pct))})
    assert v.wireless(radio).rating == rating
    radio['devices']['B'] = dict(missing_pct=0)
    assert v.wireless(radio).rating == (v.UNKNOWN if rating == v.GOOD else rating)


def test_reflections_require_alignment_and_a_complete_analysis():
    bases = {k: dict(position=p) for k, p in [('A', [0, 0, 0]), ('B', [1, 0, 0])]}
    source = dict(bases=[dict(serial=k, **row) for k, row in bases.items()])
    assert v.reflections(pack_reflections(source, bases)).rating == v.UNKNOWN
    source['surfaces'] = []
    assert v.reflections(pack_reflections(source, {})).rating == v.UNKNOWN
    layer = pack_reflections(source, bases)
    assert v.reflections(layer).rating == v.GOOD
    source['surfaces'].append(dict(points_sample=[[0, 0, 0]]))
    layer = pack_reflections(source, bases)
    assert v.reflections(layer).rating == v.CHECK
    layer['surfaces'].append(dict(hits=3))
    assert v.reflections(layer).rating == v.PROBLEM


@pytest.mark.parametrize('bad', [None, {}, [], 'unknown', {'devices': 7, 'replay': {'timeline': [None]}}])
def test_empty_checks_and_priority(bad):
    cards = v.checks(*[bad] * 8)
    assert list(cards) == list(v.CARDS)
    assert all(item.rating == v.UNKNOWN and item.meaning and item.attempt for item in cards.values())
    assert v.first(cards) is None
    cards['Timeline'] = cards['Tracking'] = v.tracking(replay(('A', .1)))
    assert v.first(cards) == 'Tracking'
    cards['Wireless'] = v.tracking(replay(('A', 1)))
    assert v.first(cards) == 'Wireless'


def test_every_tracker_with_one_placement_is_named():
    devices = {f'LHR-1122334{i}': dict(guess='right hand') for i in range(3)}
    card = v.trackers(dict(devices=devices))
    assert card.rating == v.CHECK and all(name in card.headline for name in devices)
    assert 'all fit right hand' in card.headline and card.meaning.startswith('3 devices')


def test_worst_station_leads_within_one_level():
    from walkthrough.occlusion_map import ranked_stations

    bases = {name: dict(channel=channel, devices=[dict(adjusted_expected=1000, adjusted_seen=seen),
                                                  dict(adjusted_expected=1000, adjusted_seen=900)])
             for name, channel, seen in (('A', 13, 195), ('B', 5, 210), ('C', 10, 0))}
    assert [row[2] for row in ranked_stations(dict(bases=bases))] == [f'Base station {n}' for n in (10, 13, 5)]


def test_seconds_hide_replay_precision():
    from walkthrough import verdicts

    texts = [verdicts.seconds(x) for x in (.248643, 4.000001, 1.004, 12.3456, .05)]
    assert texts == ['249 milliseconds', '4 seconds', '1 second', '12.35 seconds', '50 milliseconds']


def section_of(*changes):
    return dict(driver_log.breakdown([], list(changes)), recording_offset_s=0)


def test_a_tracker_that_never_tracked_is_not_good():
    from walkthrough import findings

    for kind in ('lost', 'acquiring'):
        section = section_of((0, 'A', 'tracking'), (1, 'B', kind))
        result = v.tracking(section, activity=dict(duration_s=60))
        assert result.rating == v.CHECK and result.device == 'B'
        assert result.headline == 'B never started tracking.'
        assert v.overview({}, dict(replay=section), dict(duration_s=60), {}).facts[-1][1] == '0'
        assert findings.tracking('replay', section, True).state == findings.UNKNOWN
    # Switched on at the very end, or switched off again: neither had a fair chance.
    assert v.tracking(section_of((0, 'A', 'tracking'), (57, 'B', 'lost')), activity=dict(duration_s=60)).rating == v.GOOD
    off = section_of((0, 'A', 'tracking'), (1, 'B', 'lost'), (9, 'B', 'disconnected'))
    assert v.tracking(off, activity=dict(duration_s=60)).rating == v.GOOD
    mixed = section_of((0, 'A', 'tracking'), (1, 'B', 'lost'), (5, 'A', 'lost'), (7, 'A', 'tracking'))
    result = v.tracking(mixed, activity=dict(duration_s=60))
    assert result.device == 'A' and 'B never started tracking.' in result.warning


def test_a_tracker_lost_for_good_leads_a_blip():
    from walkthrough import findings

    section = section_of((0, 'A', 'tracking'), (0, 'B', 'tracking'), (60, 'A', 'lost'),
                         (200, 'B', 'lost'), (200.1, 'B', 'tracking'))
    result = v.tracking(section, activity=dict(duration_s=300))
    assert (result.rating, result.device, result.moment) == (v.PROBLEM, 'A', 60)
    assert 'Recovery time unknown' in result.warning
    assert findings.tracking('replay', section, True).device == 'A'
    # Taking the trackers off in the last seconds is a normal end.
    ending = section_of((0, 'A', 'tracking'), (58, 'A', 'lost'))
    assert v.tracking(ending, activity=dict(duration_s=60)).rating == v.CHECK
    gone = section_of((0, 'A', 'tracking'), (10, 'A', 'lost'), (30, 'A', 'disconnected'))
    assert v.tracking(gone, activity=dict(duration_s=60)).rating == v.PROBLEM


def test_two_feet_without_a_side_are_not_a_duplicate():
    from walkthrough.body_roles import placements

    def body(role, count, confirmed=None):
        return dict(devices={f'Tracker {i}': dict(guess=role, confirmed_role=confirmed) for i in range(count)})

    for role in ('hand', 'foot', 'knee', 'elbow'):
        result = v.trackers(body(role, 2))
        assert (result.rating, result.headline) == (v.UNKNOWN, 'Left and right could not be told apart.')
        assert v.trackers(body(role, 2, role)).rating == v.UNKNOWN
        assert v.trackers(body(role, 3)).rating == v.CHECK
        assert not placements(body(role, 2))[1] and placements(body(role, 3))[1]
    assert v.trackers(body('left foot', 2)).rating == v.CHECK
    assert v.trackers(body('waist', 2)).rating == v.CHECK
    assert v.trackers(body('waist', 2, 'waist')).rating == v.PROBLEM


def test_only_a_normal_switch_off_is_ignored():
    section = section_of((0, 'A', 'tracking'), (58, 'A', 'disconnected'))
    assert v.disconnects(section) and not v.lasting_disconnects(section, 60)
    assert v.lasting_disconnects(section, 90) and v.lasting_disconnects(section, None)
    back = section_of((0, 'A', 'tracking'), (57, 'A', 'disconnected'), (58, 'A', 'tracking'))
    assert v.lasting_disconnects(back, 60)


def test_the_longest_disconnect_leads_with_its_length():
    """A replay has pauses of a tenth of a second that the worn driver never had. One of those must not hide a real one."""
    section = section_of((0, 'A', 'tracking'), (0, 'B', 'tracking'), (10, 'A', 'disconnected'), (10.12, 'A', 'tracking'),
                         (20, 'B', 'disconnected'), (20.3, 'B', 'disconnected'), (24.7, 'B', 'tracking'))
    result = v.tracking(section, None, dict(duration_s=60))
    assert result.device == 'B' and result.headline == 'B disconnected at 0:20 and had no tracking for 4.7 seconds.'
    assert dict(result.facts)['Time without tracking'] == '4.7 seconds'
    assert [event['device'] for event in v.stayed_away(section, 60)] == ['B', 'B']
    short = section_of((0, 'A', 'tracking'), (10, 'A', 'disconnected'), (10.12, 'A', 'tracking'))
    assert v.tracking(short, None, dict(duration_s=60)).headline == 'A disconnected at 0:10 and had no tracking for 120 milliseconds.'
    assert v.lasting_disconnects(short, 60) and not v.stayed_away(short, 60)
    for_good = section_of((0, 'A', 'tracking'), (0, 'B', 'tracking'), (10, 'B', 'disconnected'), (30, 'B', 'tracking'),
                          (40, 'A', 'disconnected'))
    assert v.tracking(for_good, None, dict(duration_s=60)).headline == 'A disconnected at 0:40 and did not come back.'
