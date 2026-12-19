"""Cancellation inside the expensive parts of analysis and radio reports."""

from datetime import datetime, timedelta

import pytest

pytest.importorskip('imgui_bundle')


@pytest.mark.parametrize('job', ['coverage', 'radio'])
def test_worker_cancels_within_batch(tmp_path, monkeypatch, job):
    from walkthrough import occlusion_map, radio_page
    from walkthrough.app.main import App

    app = App(tmp_path / 'reports', tmp_path)
    count = 0

    def visited():
        nonlocal count
        count += 1
        app.cancel.set()

    def ray(*args):
        visited()
        return ()

    class Loss(dict):
        def items(self):
            visited()
            return super().items()

    monkeypatch.setattr(occlusion_map, 'walk_voxels', ray)

    def task(progress, cancel):
        if job == 'coverage':
            cell = dict(classification='lit', centre_xyz_m=[0., 1., 0.])
            occlusion_map.carve(None, [cell] * 1000, set(), None)
        else:
            start = datetime(2026, 1, 1)
            events = [dict(type='channels', dongle='OHDG-00000000', time=start + timedelta(seconds=i),
                           loss=Loss({'2404': 7}), mask=1, home=1) for i in range(10000)]
            radio_page.write(events, tmp_path / 'output', cancel=cancel)
        return 'trimmed', 'done'

    app._start(task, keep_result=True)
    app.worker.join(10)
    app.poll()
    assert app.status == 'Cancelled'
    assert 0 < count < 5000
    assert not (tmp_path / 'output').exists()


def test_cancel_during_frame_handoff(tmp_path, monkeypatch):
    from walkthrough import replay
    from walkthrough.app.main import App

    app = App(tmp_path, tmp_path)
    app._frame_done.clear()
    monkeypatch.setattr(app._frame_done, 'wait', lambda timeout: app.cancel.set())

    def task(progress, cancel):
        list(replay.interruptible(range(10)))
        pytest.fail('work resumed after cancellation')

    with pytest.raises(replay.RunCancelled):
        app._run_task(task, None, app.cancel.is_set)
    assert replay.worker_cancel.get() is None


def test_identifier_across_scan_boundary_is_still_rejected(tmp_path):
    from walkthrough import anonymize

    page = tmp_path / 'extra.html'
    page.write_text(' ' * (32768 - 2) + 'LHR-ABCDEF01', encoding='utf-8')
    with pytest.raises(RuntimeError, match='identifier is still in'):
        anonymize.apply(tmp_path, {})
