"""Only make claims about the half second we can actually measure."""
import json

import numpy as np
import pytest

from walkthrough import driver_log, loss_clues, radio_link, wear

DEVICE = 'LHR-ABCDEF01'


def sample():
    meta = dict(endpoints=[['doorman', 1, 1]], gap_check=dict(period_ticks=192000, missing=0), **{'class': 'generic_tracker'})
    info = dict(devices=[DEVICE], metadata=[meta], channels=[2, 5, 11], capture_start=100., bin_s=.1)
    seen = np.full((60, 1, 3), 10, dtype=np.uint16)
    got = np.full((60, 1), 25, dtype=np.uint32)
    kind = np.ones_like(got)
    kind[25:30] = 2  # interpolated positions are not fresh fixes
    return info, seen, kind, got, np.zeros_like(got)


def classify(info, seen, kind, got, missing, **extra):
    row = dict(device=DEVICE, recording_s=3.09, start_s=2.09, end_s=2.15, duration_s=.06)
    section = dict(losses=[row], **extra)
    radio_link.loss_motion(info, got, missing, 101., [row])
    loss_clues.measure(info, seen, kind, got, missing, section)
    return row


def test_remove_light_from_only_two_stations(tmp_path):
    info, seen, kind, got, missing = sample()
    seen[25:30, 0, :2] = 0
    # Both bordering bins are bright. The replay starts a second later than the recording.
    states = [[101., DEVICE, 'tracking'], [102.5, DEVICE, 'coasting'],
              [103.09, DEVICE, 'lost'], [103.15, DEVICE, 'tracking']]
    cache, events = tmp_path / 'cache.npz', tmp_path / 'stdout.jsonl'
    np.savez(cache, info=json.dumps(info), states=json.dumps(states), elapsed=6., seen=seen,
             received=got, missing=missing, kind=kind)
    events.write_text('')
    driver_log.run(cache, tmp_path, 'synthetic', stdout=events)
    row, = json.loads((tmp_path / 'driver_log.json').read_bytes())['replay']['losses']
    assert row['before_loss'] == 'one' and row['only_channel'] == 11
    assert 'base station 11' in loss_clues.text(row)[0]
    assert 'recorded_sweeps' not in row  # too short to count during the interruption


def test_missing_radio_data_takes_priority_over_darkness():
    info, seen, kind, got, missing = sample()
    seen[25:30] = 0
    got[25:29] = 0
    missing[29] = 100
    assert classify(info, seen, kind, got, missing)['before_loss'] == 'radio'
    missing[29] = 0  # silence without confirmed missing samples could be a power switch
    assert classify(info, seen, kind, got, missing)['before_loss'] == 'unknown'


def test_weak_light_requires_motion_and_a_working_light_counter():
    info, seen, kind, got, missing = sample()
    seen[25:30] = 0
    seen[26, 0, 2] = 2  # a glimpse
    assert classify(info, seen, kind, got, missing)['before_loss'] == 'weak'
    got[28] = 0
    assert classify(info, seen, kind, got, missing)['before_loss'] == 'unknown'
    got[28] = 25
    seen[:] = 0
    assert classify(info, seen, kind, got, missing)['before_loss'] == 'unknown'


def test_light_with_no_fresh_position_and_normal_tracking_controls():
    args = sample()
    assert classify(*args)['before_loss'] == 'light'
    args[2][27] = 1
    assert classify(*args)['before_loss'] == 'unknown'
    args[2][27] = 2
    args[1][25:28] = 0
    assert classify(*args)['before_loss'] == 'unknown'  # light returned just before recovery


def test_no_observation_from_the_floor_or_a_conflicting_radio_pattern():
    args = sample()
    worn = dict(devices={DEVICE: dict(off=[dict(start_s=0., end_s=2.75, when=wear.BEFORE)])})
    assert classify(*args, worn=worn)['before_loss'] == 'unknown'
    link = dict(device=DEVICE, events=6, events_after_gap=6, before_pct=60, rest_pct=5, missing_pct=10)
    assert 'before_loss' not in classify(*args, radio_link=[link])


@pytest.mark.parametrize('bad', [0, 1000, 'LHR-ABCDEF01', True, {}])
def test_a_saved_note_cannot_print_an_identifier_or_an_arbitrary_station(bad):
    assert not loss_clues.text(dict(before_loss='one', only_channel=bad))
    assert not loss_clues.text(dict(before_loss=bad))


def test_driver_mismatch_has_to_belong_to_this_loss():
    info, seen, kind, got, missing = sample()
    seen[25:28] = 0
    mismatch = dict(t=1.95, device=DEVICE, kind='no matching light')

    def result(*events):
        return classify(info, seen, kind, got, missing, timeline=list(events))['before_loss']

    assert result(mismatch) == 'mismatch'
    assert result(dict(mismatch, device='LHR-AAAA0002')) == 'unknown'
    assert result(mismatch, dict(mismatch, t=2., kind='tracking')) == 'unknown'
    assert result(dict(mismatch, t=2.1)) == 'unknown'
    assert result(dict(mismatch, t=.5)) == 'unknown'


def test_a_brief_disconnect_needs_an_actual_pause_for_its_own_mark():
    from walkthrough import timeline

    info, _, _, got, _ = sample()
    changes = [(1., DEVICE, 'tracking'), (4.09, DEVICE, 'disconnected'), (4.2, DEVICE, 'tracking')]
    section = dict(driver_log.breakdown([], changes), recording_offset_s=1.)
    assert not list(timeline.problems(section, 60.))
    got[30:35] = 0
    info['devices'].append('LHR-AAAA0003')
    loss_clues.disconnects(info, np.c_[got, got], section)
    assert not list(timeline.problems(section, 60.))
    got[35:40] = 0
    loss_clues.disconnects(info, np.c_[got, np.ones_like(got)], section)
    assert section['timeline'][1]['before_loss'] == 'data_gap'
    assert [e['kind'] for e in timeline.problems(section, 60.)] == ['disconnect']
