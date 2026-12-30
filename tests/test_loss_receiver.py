"""Corroborate a data gap with a time and device from the live log, never with a receiver name."""
from test_driver_sidecar import FOOT, HEAD, START, event, moving, write
from walkthrough import driver_sidecar, loss_clues


def test_live_receiver_event_is_specific_to_one_gap(tmp_path):
    p = write(tmp_path / 'synthetic.gz', moving(2.) + [
        event(START + 2.04, FOOT + ': disconnected from Doorman Dongle EXAMPLE slot 1')])
    events = []
    driver_sidecar.report(p, START, 3., detached=events)
    assert len(events) == 1 and 'EXAMPLE' not in str(events)
    rows = [dict(device=name, kind='disconnected', t=t, before_loss='data_gap')
            for name, t in [(HEAD, 1.), (FOOT, 1.), (FOOT, 1.6)]]
    section = dict(timeline=rows, recording_offset_s=1., losses=[])
    loss_clues.detached(section, events)
    assert [e['before_loss'] for e in rows] == ['data_gap', 'receiver', 'data_gap']
    assert 'receiver' in loss_clues.text(rows[1])[0]
    assert loss_clues.group_text(rows) == loss_clues.text(rows[0])
    assert not loss_clues.group_text([*rows, {}])
