"""Time with two or more base stations per body part: the measured number, and what a comparison says about it."""

from copy import deepcopy
import json

import numpy as np
import pytest

from test_sessions import synthetic
from walkthrough import anonymize, compare, inventory, reach, report

PARTS = {'LHR-ABCDEF01': 'chest', 'LHR-ABCDEF02': 'waist', 'LHR-ABCDEF03': 'left foot'}


def side(digest, shares, *, seconds=1200., counted=None, stations=4, parts=PARTS):
    """A report set with one tracker per share. counted: seconds that count, if not the whole recording."""
    body, radio, optical, planes, driver = synthetic('LHR-ABCDEF01', digest, seconds)
    body['devices'] = {name: dict(guess=role, evidence=dict(pose_s=seconds)) for name, role in parts.items()}
    radio['devices'] = {name: dict(missing=4, received=96, missing_pct=4) for name in parts}
    radio['duration_s'] = seconds
    driver['replay']['timeline'] = [dict(device=name, kind='tracking') for name in parts]
    counted = seconds if counted is None else counted
    optical['two_stations'] = dict(min_stations=2, stations=stations, devices={
        name: dict(counted_s=counted, two_s=round(counted * share, 1)) for name, share in zip(parts, shares)})
    return body, radio, optical, planes, driver


def confirm(*report_sets):
    for report_set in report_sets:
        for row in report_set[0]['devices'].values():
            row['confirmed_role'] = row['guess']


def changes(a, b):
    return {row['role']: row['why'] or row['change'] for row in reach.compare(a, b)['rows']}


def test_only_steady_light_from_two_stations_counts():
    n = 200
    info = dict(bin_s=.1, devices=['LHR-ABCDEF01', 'LHR-ABCDEF02'], channels=[1, 0, 5], stations=['a', 'b', 'c'])
    seen = np.zeros((n, 2, 3), np.uint16)
    seen[:120, 0, 0] = 10            # one station for 12 s
    seen[:100, 0, 2] = 10            # a second one for 10 s
    seen[100:120, 0, 2] = 4          # a few sweeps past an arm are not steady light
    seen[:, 0, 1] = 10               # a station of the map that the replay never heard has no channel
    received = np.full((n, 2), 100, np.uint32)
    received[:20, 0] = 50            # half of the motion samples are gone, so light can be missing too
    known = np.ones((n, 2), bool)
    known[:, 1] = False
    block = reach.measure(info, dict(seen=seen, received=received), known)
    assert block == dict(min_stations=2, stations=2, devices={
        'LHR-ABCDEF01': dict(counted_s=18., two_s=8.), 'LHR-ABCDEF02': dict(counted_s=0., two_s=0.)})
    # 0.1 s of channel 1 holds ten sweeps, so five are the first number that is at least 40% of them.
    seen[:, 0, 0] = seen[:, 0, 2] = 5
    assert reach.measure(info, dict(seen=seen, received=received), known)['devices']['LHR-ABCDEF01']['two_s'] == 18.


def test_time_in_the_dark_counts_as_time_without_two_stations():
    # A tracker loses its position mostly because the light is gone. Leaving that time out would hide it.
    n = 300
    info = dict(bin_s=.1, devices=['LHR-ABCDEF01'], channels=[1, 5], stations=['a', 'b'])
    seen = np.full((n, 1, 2), 10, np.uint16)
    received = np.full((n, 1), 100, np.uint32)
    known = np.ones((n, 1), bool)
    seen[100:200] = known[100:200] = 0       # dark for 10 s, and its motion samples still arrive
    known[:20] = known[290:] = False         # before the first and after the last position it may not be worn
    row = reach.measure(info, dict(seen=seen, received=received), known)['devices']['LHR-ABCDEF01']
    assert row == dict(counted_s=27., two_s=17.)
    received[100:200] = 0                    # switched off or out of radio range: nobody knows what light there was
    row = reach.measure(info, dict(seen=seen, received=received), known)['devices']['LHR-ABCDEF01']
    assert row == dict(counted_s=17., two_s=17.)


def test_time_in_which_a_tracker_was_not_worn_does_not_count():
    # Put away in the dark with its motion samples still coming in. That says nothing about a body part.
    n = 300
    info = dict(bin_s=.1, devices=['LHR-ABCDEF01', 'LHR-ABCDEF02'], channels=[1, 5], stations=['a', 'b'])
    seen = np.full((n, 2, 2), 10, np.uint16)
    seen[:100] = seen[150:200] = 0
    a, known = dict(seen=seen, received=np.full((n, 2), 100, np.uint32)), np.ones((n, 2), bool)
    section = dict(worn=dict(devices={'LHR-ABCDEF01': dict(off=[dict(start_s=0., end_s=10., when='before')])}))
    assert reach.measure(info, a, known, section)['devices'] == {
        'LHR-ABCDEF01': dict(counted_s=20., two_s=15., unworn_s=10., unworn_two_s=0.),
        'LHR-ABCDEF02': dict(counted_s=30., two_s=15.)}


def test_no_light_from_known_channels_is_measured_as_none():
    info = dict(bin_s=.1, devices=['LHR-ABCDEF01'], channels=[0], stations=['a'])
    block = reach.measure(info, dict(seen=np.ones((9, 1, 1), np.uint16), received=np.zeros((9, 1), np.uint32)),
                          np.ones((9, 1), bool))
    assert block['stations'] == 0 and block['devices']['LHR-ABCDEF01'] == dict(counted_s=0., two_s=0.)
    empty = dict(info, channels=[], stations=[])
    assert reach.measure(empty, dict(seen=np.zeros((9, 1, 0), np.uint16), received=np.ones((9, 1), np.uint32)),
                         np.ones((9, 1), bool))['stations'] == 0


def test_a_clear_change_names_the_body_part_and_both_numbers():
    a, b = side('one', [.55, .97, .995]), side('two', [.96, .98, .99])
    assert changes(a, b) == {'chest': 'more', 'waist': 'same', 'left foot': 'same'}
    result = reach.compare(a, b)
    assert result['headline'] == 'Two or more base stations reached your chest 96% of the time. Before, it was 55%.'
    assert reach.table_rows(result) == [
        ('Possibly your chest', '55%', '96%', 'More'), ('Possibly your waist', '97%', '98%', 'About the same'),
        ('Possibly your left foot', 'over 99%', '99%', 'About the same')]
    assert reach.detail_rows(result)[0] == ('Possibly your chest', '9:00', '0:48', '20:00', '20:00')
    confirm(a, b)
    assert reach.table_rows(reach.compare(a, b))[0][0] == reach.detail_rows(reach.compare(a, b))[0][0] == 'Chest'
    assert changes(b, a)['chest'] == 'less'


def test_several_changes_fit_in_one_sentence():
    low, high = [.55, .50, .99], [.99, .99, .55]
    assert reach.compare(side('one', low), side('two', high))['headline'] == (
        'Two or more base stations reached your chest and waist more of the time than before, and your left foot less.')
    assert reach.compare(side('one', [.99] * 3), side('two', [.55] * 3))['headline'] == (
        'Two or more base stations reached your chest, waist and left foot less of the time than before.')


def test_the_limit_lies_between_ordinary_days_and_a_changed_room():
    assert reach.apart(1., 1.) == reach.apart(0., 0.) == 0
    assert reach.apart(1., .70) == reach.apart(.70, 1.) < reach.LIMIT  # measured on two days, nothing moved
    assert reach.apart(.54, .98) > reach.LIMIT                         # measured with two stations, then six
    assert reach.apart(.5, .6) < reach.apart(.9, 1.)                   # ten points mean more near 100%


def test_only_a_really_small_difference_is_about_the_same():
    result = reach.compare(side('one', [.96, .98, .997]), side('two', [.94, .99, .994]))
    assert {row['change'] for row in result['rows']} == {'same'}
    assert result['headline'] == ('No clear change: two or more base stations reached each body part '
                                  'about as much of the time as before.')


def test_a_difference_below_the_limit_is_not_called_the_same():
    # Measured before and after two stations were added: far from equal, and no further apart than two ordinary days.
    a, b = side('one', [.99, .895, .851]), side('two', [.985, .981, .999])
    result = reach.compare(a, b)
    assert changes(a, b) == {'chest': 'same', 'waist': 'close', 'left foot': 'close'}
    assert reach.table_rows(result)[2] == ('Possibly your left foot', '85%', 'over 99%', 'Too close to call')
    assert result['headline'] == ('Too close to call for your waist and left foot. Two ordinary days in a room where '
                                  'nothing was moved can differ this much too.')
    b[0]['devices']['LHR-ABCDEF01']['guess'] = 'unknown'
    assert reach.compare(a, b)['headline'].endswith("too. Can't tell for your chest.")
    notes = ' '.join(reach.notes(result))
    assert 'at most 2 points apart' in notes and 'Even added stations can stay below that.' in notes


def test_nearly_all_of_the_time_is_not_all_of_it():
    a, b = side('one', [.55, 1., .004]), side('two', [.996, .9949, 0.])
    result = reach.compare(a, b)
    assert result['headline'] == 'Two or more base stations reached your chest over 99% of the time. Before, it was 55%.'
    assert [row[1:3] for row in reach.table_rows(result)] == [('55%', 'over 99%'), ('100%', '99%'), ('under 1%', '0%')]


@pytest.mark.parametrize('second, reasons, words', [
    (dict(seconds=599.), {'short'}, 'Record at least 15 minutes each time.'),
    (dict(seconds=599., counted=100.), {'short'}, 'Record at least 15 minutes each time.'),
    (dict(seconds=708., counted=591.), {'short'}, 'Record at least 15 minutes each time.'),
    (dict(counted=599.), {'away'}, 'Keep the trackers on, connected and worn for most of both recordings.'),
    # Longer than the advised length already, so another long recording is not what it needs.
    (dict(seconds=1140., counted=594.), {'away'}, 'Keep the trackers on, connected and worn for most of both recordings.'),
    (dict(parts=dict.fromkeys(PARTS, 'unknown')), {'placement'}, 'Check the tracker placements in both recordings.'),
])
def test_cannot_tell_says_what_is_missing(second, reasons, words):
    for a, b in ((side('one', [.55] * 3), side('two', [.99] * 3, **second)),):
        for left, right in ((a, b), (b, a)):
            result = reach.compare(left, right)
            assert {row['why'] for row in result['rows']} == reasons
            assert {row['change'] for row in result['rows']} == {'unknown'}
            assert result['headline'] == "Can't tell how much light reached your body parts. " + words
            assert all(row[3].startswith("Can't tell: ") for row in reach.table_rows(result))


def test_all_reasons_are_said_together():
    a, b = side('one', [.55] * 3), side('two', [.99] * 3, seconds=300.)
    b[0]['devices']['LHR-ABCDEF02']['guess'] = 'unknown'
    assert reach.compare(a, b)['headline'] == (
        "Can't tell how much light reached your body parts. Record at least 15 minutes each time. "
        'Check the tracker placements in both recordings.')


def test_the_advised_length_is_enough_for_any_tracker_that_was_there():
    for counted in (reach.MIN_S, reach.ADVISED_S):
        a, b = side('one', [.55] * 3, seconds=reach.ADVISED_S, counted=counted), side('two', [.99] * 3)
        assert set(changes(a, b).values()) == {'more'}


def test_one_unknown_part_does_not_hide_the_others():
    a, b = side('one', [.55, .97, .99]), side('two', [.99, .97, .99])
    b[0]['devices']['LHR-ABCDEF02']['guess'] = 'unknown'
    result = reach.compare(a, b)
    assert changes(a, b) == {'chest': 'more', 'waist': 'placement', 'left foot': 'same'}
    assert result['headline'].endswith("Before, it was 55%. Can't tell for your waist.")
    assert reach.table_rows(result)[1] == ('Possibly your waist', '97%', '-', "Can't tell: placement unclear")


def test_two_trackers_on_one_part_or_a_foot_without_a_side_are_unclear():
    a, b = side('one', [.55, .97, .99]), side('two', [.99, .97, .99])
    b[0]['devices']['LHR-ABCDEF02']['guess'] = 'chest'
    assert changes(a, b)['chest'] == 'placement'
    for report_set in (a, b):
        report_set[0]['devices']['LHR-ABCDEF01']['guess'] = 'foot'
        report_set[0]['devices']['LHR-ABCDEF02']['guess'] = 'waist'
    assert changes(a, b) == {'foot': 'placement', 'waist': 'same', 'left foot': 'same'}


def test_a_confirmed_placement_is_used_and_a_guess_is_said():
    a, b = side('one', [.55, .97, .99]), side('two', [.99, .97, .99])
    assert any('guesses' in line for line in reach.notes(reach.compare(a, b)))
    for report_set in (a, b):
        for name, role in {'LHR-ABCDEF01': 'waist', 'LHR-ABCDEF02': 'chest', 'LHR-ABCDEF03': 'left foot'}.items():
            report_set[0]['devices'][name]['confirmed_role'] = role
    result = reach.compare(a, b)
    assert changes(a, b) == {'chest': 'same', 'waist': 'more', 'left foot': 'same'}
    assert not any('guesses' in line for line in reach.notes(result))


def test_a_body_part_that_the_recording_shows_is_no_guess():
    a, b = side('one', [.55, .97, .995]), side('two', [.96, .98, .99])
    for report_set in (a, b):
        report_set[0]['devices']['LHR-ABCDEF01']['recognized'] = {'part': 'chest', 'from': 'movement', 'looks': 3}
    assert [row[0] for row in reach.table_rows(reach.compare(a, b))] == ['Chest', 'Possibly your waist', 'Possibly your left foot']


def test_the_page_marks_guesses_only():
    a, b = side('one', [.55, .97, .99]), side('two', [.99, .97, .99])
    for report_set in (a, b):
        report_set[0]['devices']['LHR-ABCDEF01']['confirmed_role'] = 'chest'
    result = compare.analyze(a, b, roles=['chest'])  # this also passes the numbers through the check for shared files
    light = result['summary']['two_stations']
    assert [row[0] for row in reach.table_rows(light)] == ['Chest', 'Possibly your waist', 'Possibly your left foot']
    assert '<td>Chest</td>' in compare.render(result)
    confirm(a, b)
    light = compare.analyze(a, b, roles=['chest'])['summary']['two_stations']
    assert not any('guess' in text for row in reach.table_rows(light) for text in row)
    assert not any('guesses' in line for line in reach.notes(light))


def test_a_guess_that_moves_a_tracker_to_another_body_part_is_unclear():
    a, b = side('one', [.55, .97, .99]), side('two', [.99, .97, .99])
    rows = b[0]['devices']
    rows['LHR-ABCDEF01']['guess'], rows['LHR-ABCDEF02']['guess'] = 'waist', 'chest'
    assert changes(a, b) == {'chest': 'placement', 'waist': 'placement', 'left foot': 'same'}
    confirm(a, b)  # the user swapped them and said so
    assert changes(a, b) == {'chest': 'more', 'waist': 'same', 'left foot': 'same'}


def test_a_guess_that_jumps_to_another_tracker_is_unclear():
    # The same two trackers with the same light. Only the guess for the chest went to the other one.
    a = side('one', [.55, .99, .99], parts=dict(PARTS, **{'LHR-ABCDEF02': 'unknown'}))
    b = side('two', [.55, .99, .99], parts=dict(PARTS, **{'LHR-ABCDEF01': 'unknown', 'LHR-ABCDEF02': 'chest'}))
    for left, right in ((a, b), (b, a)):
        assert changes(left, right) == {'chest': 'placement', 'left foot': 'same'}
    confirm(b)  # one confirmed side does not settle what the tracker was in the other recording
    assert changes(a, b)['chest'] == 'placement'
    confirm(a)
    assert changes(a, b)['chest'] == 'more'


def test_a_new_tracker_can_carry_the_body_part():
    others = {'LHR-ABCDEF11': 'chest', 'LHR-ABCDEF12': 'waist', 'LHR-ABCDEF13': 'left foot'}
    a, b = side('one', [.55, .97, .99]), side('two', [.99, .97, .99], parts=others)
    assert changes(a, b)['chest'] == 'more'


@pytest.mark.parametrize('shared', [(0, 1), (0,), (1,)])
def test_shared_reports_compare_confirmed_body_parts_only(shared):
    # Their labels do not say which tracker is which, so nothing can show that a guess went to another one.
    labels = {'Tracker 1': 'chest', 'Tracker 2': 'waist'}, {'Tracker 1': 'waist', 'Tracker 2': 'chest'}
    sides = [side(name, share, parts=parts) for name, share, parts in zip(('one', 'two'), ([.55, .97], [.97, .99]), labels)]
    for index in shared:
        sides[index][0]['anonymized'] = True
    assert set(changes(*sides).values()) == {'placement'}
    confirm(sides[0])
    assert set(changes(*sides).values()) == {'placement'}
    confirm(sides[1])
    assert changes(*sides) == {'chest': 'more', 'waist': 'same'}


def test_the_part_does_not_contradict_what_was_said_about_the_trackers():
    def page(a, b):
        return compare.render(compare.analyze(a, b, roles=['chest']))

    a, b = side('one', [.55, .97, .99]), side('two', [.99, .97, .99], seconds=1500.)
    for row in b[2]['bases'].values():
        row['base_xyz_m'] = [0, 0, 1]
    assert 'different lengths' in page(a, b) and reach.STILL in page(a, b)
    b[0]['devices']['LHR-ABCDEF02']['guess'] = 'unknown'
    assert 'Tracker placements differ' in page(a, b) and 'of the time. Before' in page(a, b)
    assert reach.STILL not in page(a, b)
    a, b = side('one', [.55, .97, .99]), side('two', [.99, .97, .99])
    confirm(a, b)
    a[0]['anonymized'] = b[0]['anonymized'] = True
    assert 'Anonymous labels cannot verify' in page(a, b) and 'of the time. Before' in page(a, b)
    assert reach.STILL not in page(a, b)


def test_two_replay_tools_do_not_change_the_light_but_can_miss_a_station():
    def page(a, b):
        return compare.render(compare.analyze(a, b, roles=['chest']))

    a, b = side('one', [.55, .97, .99]), side('two', [.99, .97, .99])
    a[0]['replay_tool'], b[0]['replay_tool'] = dict(version='1.0.4', file='0' * 8), dict(version='1.0.5', file='1' * 8)
    assert 'Two different replay tools' in page(a, b) and reach.STILL_TOOLS in page(a, b)
    b[2]['two_stations']['stations'] += 1
    assert reach.OTHER_STATIONS in page(a, b) and reach.STILL not in page(a, b)
    b[0]['replay_tool'] = a[0]['replay_tool']  # the same tool: a station was added
    assert 'Two different replay tools' not in page(a, b) and reach.OTHER_STATIONS not in page(a, b)


def test_a_tracker_that_was_not_worn_is_no_body_part():
    a, b = side('one', [.55, .97, .99]), side('two', [.55, .97, .99])
    for report_set in (a, b):
        report_set[0]['devices']['LHR-ABCDEF02']['guess'] = 'static / not worn'
    assert list(changes(a, b)) == ['chest', 'left foot']


def test_without_lighthouse_2_light_there_is_no_answer():
    a, b = side('one', [0.] * 3, stations=0), side('two', [.9] * 3)
    result = reach.compare(a, b)
    assert result['headline'].startswith("Can't tell how many base stations reached you.") and not result['rows']
    page = compare.render(compare.analyze(a, b, roles=['chest']))
    assert reach.TITLE in page and reach.DETAIL_HEAD[1] not in page


def test_lighthouse_2_is_only_asked_for_when_it_was_missing():
    a, b = side('one', [0.] * 3, stations=0, seconds=4.), side('two', [.9] * 3)
    for left, right in ((a, b), (b, a)):  # too short for the replay to name a channel
        result = reach.compare(left, right)
        assert not result['rows'] and result['headline'] == (
            "Can't tell how much light reached your body parts. Record at least 15 minutes each time.")
    a = side('one', [0.] * 3, stations=0)
    a[3]['pairs'].append(dict(device='LHR-ABCDEF01', base=None, channel=5, verdict=None))
    for left, right in ((a, b), (b, a)):  # long enough, and its own light data holds a 2.0 channel
        assert reach.compare(left, right)['headline'] == (
            "Can't tell how many base stations reached you. Too little light came from the stations in the room map. "
            'Use the original map from each recording.')


@pytest.mark.parametrize('damage', [
    lambda block: block.clear(),
    lambda block: block.update(devices=[]),
    lambda block: block.update(stations=None),
    lambda block: block.update(min_stations=3),
    lambda block: block['devices'].update(x=None),
    lambda block: block['devices']['LHR-ABCDEF01'].update(two_s=9999),
    lambda block: block['devices']['LHR-ABCDEF01'].update(counted_s='many'),
    lambda block: block['devices']['LHR-ABCDEF01'].pop('two_s'),
])
def test_reports_without_usable_numbers_compare_without_this_part(damage):
    a, b = side('one', [.55] * 3), side('two', [.99] * 3)
    damage(b[2]['two_stations'])
    for left, right in ((a, b), (b, a)):
        assert reach.compare(left, right) is None
        result = compare.analyze(left, right, roles=['chest'])
        assert 'two_stations' not in result['summary'] and reach.TITLE not in compare.render(result)
    old = a[:2] + (dict(b[2]),) + a[3:]
    old[2].pop('two_stations')
    assert reach.compare(old, a) is None


def test_the_comparison_page_answers_for_a_moved_station():
    a, b = side('one', [.55, .97, .99]), side('two', [.96, .97, .99])
    for row in b[2]['bases'].values():
        row['base_xyz_m'] = [0, 0, 1]
    result = compare.analyze(a, b, roles=['chest'])
    light = result['summary']['two_stations']
    assert result['room']['differences'] == ['poses']
    assert any(line.startswith('The room map changed.') for line in result['summary']['caveats'])
    page = compare.render(result)
    assert page.index('Not comparable yet') < page.index(reach.TITLE) < page.index(compare.REPEAT)
    assert light['headline'] in page and 'Base stations that gave light: 4 before, 4 after.' in page
    # Neither the sentence nor the numbers name a cause.
    text = json.dumps(light) + ' '.join(reach.notes(light))
    assert not any(word in text.lower() for word in ('because', 'helped', 'better', 'worse', 'thanks to'))
    assert 'does not show why' in text
    assert 'The Body-part map counts any light at all' in text  # its times for the same recording differ


def test_one_recording_twice_has_nothing_to_compare():
    a, b = side('one', [.55] * 3), side('one', [.55] * 3)
    assert 'two_stations' not in compare.analyze(a, b, roles=['chest'])['summary']


def test_a_comparison_holds_body_parts_and_numbers_only():
    a, b = side('one', [.55] * 3), side('two', [.99] * 3)
    data = compare.analyze(a, b, roles=['chest'])
    text = json.dumps(data) + compare.render(data)
    assert not any(name in text for name in PARTS) and 'LHB-' not in text
    # Base stations have the labels of a copy with hidden IDs, and those are all that is left to replace.
    stations = {base['base'] for pair in data['pairs'] for base in pair['bases']}
    assert stations == {'Base ch 1'} and all(anonymize.LABEL.fullmatch(name) for name in stations)
    before = deepcopy(data)
    assert anonymize.apply(None, {name: name for name in stations}, data=data) == before


def test_a_new_report_holds_the_numbers_and_its_shared_copy_only_labels(tmp_path, demo_copy):
    out = demo_copy(tmp_path / 'demo').out
    reports = inventory.report_set(out)
    block = reports[2]['two_stations']
    assert block['stations'] == sum(1 for base in reports[2]['bases'].values() if base['active_s'] >= 10)
    assert block['devices'].keys() == reports[0]['devices'].keys()
    for name, row in block['devices'].items():
        assert name.startswith('Tracker ') and 0 <= row['two_s'] <= row['counted_s'] <= reports[1]['duration_s'] + .1
    assert report.verifies(out / 'occlusion_map.json', reports[2]['session_id'])


def test_private_names_do_not_survive_in_a_shared_block(tmp_path):
    data = dict(anonymized=False, session_id='0' * 16, two_stations=dict(min_stations=2, stations=2, devices={
        'LHR-ABCDEF01': dict(counted_s=1., two_s=1.)}))
    shared = anonymize.apply(None, {'LHR-ABCDEF01': 'Tracker 1'}, data=data)
    assert shared['two_stations'] == dict(min_stations=2, stations=2, devices={
        'Tracker 1': dict(counted_s=1., two_s=1.)})
