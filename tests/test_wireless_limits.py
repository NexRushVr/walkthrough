"""A failed exchange and a missing motion sample are different evidence."""
import pytest

from walkthrough import findings, loss_map, verdicts as v


def receiver(mean, *windows):
    return dict(radio_exchange=dict(mean_loss_pct=mean, windows=[dict(loss_pct=x) for x in windows]))


def card(devices, **section):
    return v.checks({}, dict(devices=devices), {}, {}, dict(replay=section), {}, {}, {})['Wireless']


def test_ordinary_retries_need_no_action_even_on_an_old_report():
    result = card({'A': receiver(1.8)})
    assert result.rating == v.GOOD and '1.8%' in result.headline and 'normal' in result.headline
    assert 'retry' in result.meaning and 'closer' not in result.attempt
    assert card({'A': receiver(11.999)}).rating == v.GOOD
    assert loss_map.display_percentage(11.999, exchange=True) == '<12%'
    for rate, expected in [(12, v.CHECK), (19.999, v.CHECK), (20, v.PROBLEM)]:
        result = card({'A': receiver(rate)})
        assert result.rating == expected and 'closer' in result.attempt


def test_a_bad_window_cannot_hide_in_the_average():
    result = card({'A': receiver(9), 'B': receiver(5, 0, 20, 0, 0)})
    assert result.rating == v.CHECK and result.device == 'B' and '20%' in result.headline
    assert 'closer' in result.attempt
    assert card({'A': receiver(20), 'B': receiver(5, 20)}).rating == v.PROBLEM


def test_no_green_from_partial_receiver_evidence():
    devices = {'A': receiver(1), 'B': dict(missing_pct=.3)}
    assert card(devices).rating == v.UNKNOWN
    # The old driver table has no active percentage, but still records observed delivery after tracking began.
    row = dict(device='B', missing_pct=.3, events=0, events_after_gap=0)
    assert card(devices, radio_link=[row]).rating == v.GOOD
    row['missing_pct'] = 3
    result = card(devices, radio_link=[row])
    assert result.rating == v.CHECK and result.device == 'B' and '3%' in result.headline
    assert card({'A': receiver(1), 'B': receiver(float('nan'))}).rating == v.UNKNOWN
    devices = {'A': dict(receiver(1), missing_pct=3), 'B': dict(missing_pct=.1)}
    assert card(devices, radio_link=[dict(device='B', active_missing_pct=.1)]).rating == v.CHECK


def test_good_receiver_cannot_mask_missing_motion_on_either_link():
    devices = {'A': dict(receiver(1), missing_pct=.1), 'B': dict(missing_pct=.1)}
    rows = [dict(device=k, active_missing_pct=0) for k in devices]
    assert card(devices, radio_link=rows).rating == v.GOOD
    for row in rows:
        row['active_missing_pct'] = 2
        result = card(devices, radio_link=rows)
        assert result.rating == v.CHECK and result.device == row['device']
        assert '2% missing motion samples' in result.headline and 'closer' in result.attempt
        row['active_missing_pct'] = 0


def test_slips_after_gaps_still_count_even_without_exchange_readings():
    devices = {'A': dict(missing_pct=.1)}
    row = dict(device='A', events=1, events_after_gap=1, active_missing_pct=.1)
    result = card(devices, radio_link=[row])
    assert result.rating == v.CHECK and 'tracking' in result.headline
    assert 'closer' in result.attempt
    for fields in [dict(motion_before_pct=20), dict(motion_received=24, motion_expected=50)]:
        loss = dict(device='A', duration_s=.5, **fields)
        assert card({'A': receiver(0)}, losses=[loss]).rating == v.CHECK
        assert card({'A': receiver(1)}, losses=[dict(loss, not_received=True)]).rating == v.GOOD


def test_comparison_and_shared_findings_use_the_card_rating():
    from test_verify_changes import DEVICES, compare_feet, routine

    left, right = routine('one', 1), routine('two', 1)
    for side, rate in [(left, 12), (right, 1.8)]:
        side[1]['devices'][DEVICES[0]].update(receiver(rate), missing_pct=.1)
    summary = compare_feet(left, right)['summary']
    assert any('Wireless: Check -> Good' in x['headline'] for x in summary['checks'])
    for side, level, state in [(left, v.CHECK, findings.FINDING), (right, v.GOOD, findings.CLEAR)]:
        side[3]['pairs'] = []
        side[4].update(current=None, previous=None, origin_one_keyframe=[])
        row, = [f for f, _, _ in findings.summarize(*side) if f.source == 'Wireless']
        assert level in row.observation and row.state == state and row.target.startswith('loss_map.html')
    right[1]['devices'][DEVICES[1]] = {}
    row, = [f for f, _, _ in findings.summarize(*right) if f.source == 'Wireless']
    assert row.state == findings.UNKNOWN and row.observation.startswith(v.UNKNOWN)
    del right[1]['devices'][DEVICES[0]]['radio_exchange']
    row, = [f for f, _, _ in findings.summarize(*right) if f.source == 'Wireless']
    assert row.state == findings.UNKNOWN


def test_the_radio_page_and_index_show_the_same_check(demo_copy, tmp_path):
    from walkthrough import report

    folder = demo_copy(tmp_path / 'report').out
    data, _ = report.validated_reports(folder)
    body, radio, _, _, driver = data
    result = v._named_wireless(radio, body, driver['replay'])
    assert result.rating == v.CHECK
    assert 'Wireless: Check' in (folder / 'loss_map.html').read_text(encoding='utf-8')
    for page in ('index.html', 'loss_map.html'):
        assert result.attempt in (folder / page).read_text(encoding='utf-8')
