"""Home and Wireless when there are no receiver diagnostics."""
from types import SimpleNamespace

import numpy as np
import pytest

from walkthrough import radio_link, verdicts as v


def session(missing=0, duration=90):
    info = dict(devices=['Tracker 1'], bin_s=.1, capture_start=100.,
                metadata=[dict(endpoints=[['stock receiver', 0x2101, 0]],
                               gap_check=dict(period_ticks=192000, missing=missing))])
    gone = np.full((duration * 10, 1), missing, dtype=int)
    return info, 25 - gone, gone, [(100., 'Tracker 1', 'tracking')]


def check(data, off=None, **fields):
    info, got, gone, states = data
    section = dict(radio_link=radio_link.measure(*data, off=off))
    row = dict(motion_measured=True, missing_pct=100 * int(gone.sum()) / int((got + gone).sum()))
    radio = dict(devices={'Tracker 1': dict(row, **fields)})
    return v.checks({}, radio, {}, {}, dict(replay=section), {}, {}, {})['Wireless']


@pytest.mark.parametrize('lost, level', [(0, v.GOOD), (1, v.CHECK)])
def test_no_receiver_log_rates_only_measured_motion(lost, level):
    result = check(session(lost))
    assert (result.rating, result.device) == (level, 'Tracker 1')
    assert f'{4 * lost}% missing motion samples' in result.headline
    assert '2%' in result.meaning and 'failed radio exchanges' not in result.headline


def test_partial_or_unmeasured_motion_cannot_pass():
    for result in (check(session(duration=30)), check(session(2), motion_measured=False),
                   check(session(), missing_pct=float('nan'))):
        assert result.rating == v.UNKNOWN and 'receiver logs' not in result.attempt
        assert 'minute' in result.attempt


def test_off_restart_and_unworn_gaps_do_not_blame_wireless():
    data = session()
    _, received, missing, states = data
    received[100:350] = 0
    missing[350] = 6000
    states.extend([(110., 'Tracker 1', 'disconnected'), (135., 'Tracker 1', 'tracking')])
    missing[450:510] = 20
    assert check(data, {'Tracker 1': [(45, 51)]}).rating == v.GOOD
    assert check(data).rating == v.CHECK
    missing[450:510] = 0
    states.pop()
    states.pop()  # power cycle without a disconnect event
    assert check(data).rating == v.GOOD


def test_motion_cannot_cancel_a_severe_receiver_reading_or_vice_versa():
    for pct, expected in [(0, v.CHECK), (2, v.CHECK), (20, v.PROBLEM)]:
        card = check(session(5), radio_exchange=dict(mean_loss_pct=pct))
        assert card.rating == expected
        assert ('failed radio exchanges' if pct == 20 else 'missing motion samples') in card.headline
    assert 'receiver logs' not in ' '.join(v.TESTS['Wireless'])


def test_only_applicable_home_cards_in_the_original_order():
    pytest.importorskip('imgui_bundle')
    from walkthrough.app import home

    body = dict(devices={'A': dict(guess='foot'), 'B': dict(guess='foot')})
    app = SimpleNamespace(result=SimpleNamespace(synthetic=False), data=SimpleNamespace(body=body))
    radio = dict(devices={'A': {}})
    cards = v.checks(body, radio, {}, {}, {}, {}, {}, {})
    assert home.visible_cards(app, cards) == ('Tracking', 'Timeline', 'Wireless')
    assert 'Reflections' in home.ADVANCED and 'Body' in home.PRIMARY
    assert home.visible_cards(app, {}) == v.CARDS
    app.result.synthetic = True
    assert home.visible_cards(app, cards) == v.CARDS
    app.result.synthetic = False
    body['devices']['A']['confirmed_role'] = 'left foot'
    body['devices']['B']['confirmed_role'] = 'right foot'
    layer = dict(aligned=True, complete=True, hits=[], surfaces=[])
    cards = v.checks(body, {}, {}, dict(pairs=[{}]), {}, {}, {}, layer)
    assert home.visible_cards(app, cards) == ('Tracking', 'Timeline', 'Room coverage', 'Trackers', 'Reflections')
    assert 'record' in cards['Room coverage'].headline.lower()
    assert home.visible_cards(app, v.checks(body, radio, {}, {}, {}, {}, {}, layer, paired=False)) == (
        'Tracking', 'Timeline', 'Room coverage', 'Trackers', 'Wireless')


def test_motion_card_selects_the_worn_device_even_with_a_noisy_spare():
    pytest.importorskip('imgui_bundle')
    from walkthrough.app.panels import PanelData

    radio = dict(devices={'A': dict(missing_pct=35), 'B': dict(missing_pct=4)})
    body = dict(devices={'A': dict(guess='static / not worn'), 'B': dict(confirmed_role='waist')})
    rows = [dict(device=d, active_missing_pct=pct) for d, pct in [('A', 35), ('B', 4)]]
    driver = dict(replay=dict(radio_link=rows))
    cards = v.checks(body, radio, {}, {}, driver, {}, {}, {})
    assert cards['Wireless'].device == 'B' and 'waist' in cards['Wireless'].headline
    data = SimpleNamespace(cards=cards, radio=radio, wireless_names=['A', 'B'])
    assert PanelData.default_wireless.func(data) == 1
    rows.pop()
    assert v.checks(body, radio, {}, {}, driver, {}, {}, {})['Wireless'].rating == v.UNKNOWN
