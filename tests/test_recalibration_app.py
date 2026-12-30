"""Labels for a possible calibration belong to the recording clock, outside the problem clips."""
from types import SimpleNamespace

import pytest

pytest.importorskip('imgui_bundle')

from walkthrough import recalibration, verdicts
from walkthrough.app import panels

LEG, FOOT, HIP = 'LHR-ABCDEF11', 'LHR-ABCDEF12', 'LHR-ABCDEF13'


def session():
    worn = {d: dict(tracker=True, joint=True, off=[]) for d in (LEG, FOOT, HIP)}
    body = dict(devices={LEG: dict(confirmed_role='left knee')})
    activity = dict(duration_s=1800., calibration_s=[75., 1200.])
    # 1 s inside the window on the way in, 2.4 s inside on the way out.
    losses = [dict(device=LEG, start_s=a-5, duration_s=b-a) for a, b in
              [(10., 500.), (959., 961.), (1197.6, 1205.), (1200., 1201.)]]
    losses += [dict(device=FOOT, start_s=980., duration_s=20., not_received=True)]
    replay = dict(worn=dict(devices=worn), losses=losses, recording_offset_s=5.)
    return panels.PanelData(body, {}, {}, {}, {}, [], activity, {}, replay=replay,
                            cards={'Tracking': SimpleNamespace(rating=verdicts.CHECK)})


def test_context_is_observed_loss_on_one_body_part():
    data = session()
    assert recalibration.before(data) == (
        'Possible recalibration at 20:00. In the 4 minutes before, your left knee lost tracking for 3.4 seconds in the replay.')
    data.body['devices'][LEG] = {'guess': 'left knee'}
    assert 'one tracker lost tracking' in recalibration.before(data)
    assert 'LHR-' not in recalibration.before(data)


@pytest.mark.parametrize('setup', ['start', 'recent', 'not worn', 'unknown', 'old'])
def test_setup_has_no_overview_line(setup):
    data = session()
    if setup == 'start':
        data.activity['calibration_s'] = [75., 542.]
    elif setup in ('recent', 'not worn'):
        data.replay['worn']['devices'][LEG]['off'] = [
            dict(start_s=0., end_s=1100. if setup == 'recent' else 1500., when='before')]
    elif setup == 'unknown':
        data.replay.pop('worn')
    else:
        data.activity.pop('calibration_s')
    assert not recalibration.before(data)
    assert bool(recalibration.times(data.activity)) == (setup != 'old')


def test_time_list_excludes_bad_entries():
    data = session()
    data.activity['calibration_s'] += [75., -2, 'hidden', {}, True, 1800., float('nan')]
    assert recalibration.times(data.activity) == (75., 1200.)
    assert recalibration.label(data.activity) == '2 possible calibrations at 1:15 and 20:00'
    data.activity['calibration_s'] = [75.]
    assert recalibration.label(data.activity) == 'Possible calibration at 1:15'
