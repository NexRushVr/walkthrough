"""Generated motion only. Distances are in the upright reference view."""

import json

import numpy as np
import pytest

from walkthrough import overlay_fit as fit, video_sync as sync


def test_wrong_repeated_peak_has_recoverable_alternative():
    rng = np.random.default_rng(81)
    motif = rng.random(100)
    signal = np.tile(motif, 35) + .02 * rng.normal(size=3500)
    # The video resembles the next repeat more closely than its true interval.
    video = .8 * signal[900:2100] + .2 * signal[800:2000]
    ranked = sync.candidates(video, signal, 800, 10)
    assert ranked[0].offset == 100 and ranked[0].weak
    assert 0 in [m.offset for m in ranked[1:]]
    assert all(a.score >= b.score for a, b in zip(ranked, ranked[1:]))


def test_no_weak_scripted_bypass(monkeypatch):
    from types import SimpleNamespace
    args = SimpleNamespace(style='overlay', video=None, accept_sync=True, sync_offset=None)
    monkeypatch.setattr(sync, 'motion', lambda *a: np.zeros(600))
    inputs = (args, None, 0, 600, 400, np.zeros((2, 1600, 3)), 0, 600)
    with pytest.raises(ValueError, match='Review'):
        sync.align(*inputs)
    args.sync_offset = -.5
    assert sync.align(*inputs) == 370


CAMERA = [0., 0., 300., 300., 360., 640., 0., 0.]
NAMES = ['head', 'waist']


def poses(repeat=False):
    t = np.arange(480) / 60
    w = t * (4 * np.pi if repeat else 3.3)
    head = np.array([.4*np.sin(w), .45+.26*np.cos(2*w), .3*np.cos(w if repeat else t*1.74)]).T
    waist = np.array([.425*np.cos(2*np.pi*t), -.2+.15*np.cos(t*4), .2*np.sin(t*5)]).T
    return np.stack([head, waist], axis=1)


def points(p, lag=0., n=2, step=11):
    at = 60 + np.arange(0, 360, step)
    xyz = fit.interpolate(p, (at + lag)[:, None], np.arange(n))
    xy, _ = fit.project(xyz, CAMERA, np.zeros(3))
    return [[int(f-60), NAMES[j], *pixel] for f, frame in zip(at, xy) for j, pixel in enumerate(frame)]


def solve(p, rows, valid=None, **options):
    pytest.importorskip('scipy')
    if valid is None:
        valid = np.ones(p.shape[:2], bool)
    return fit.fit(rows, NAMES, p, valid, 60, 360, **options)


def test_repeated_head_fits_at_half_second_but_waist_misses():
    p = poses(True)
    xy, _ = fit.project(p, CAMERA, np.zeros(3))
    assert np.allclose(xy[60:420, 0], xy[90:450, 0])
    assert abs(xy[60, 1, 0] - xy[90, 1, 0]) == pytest.approx(255)
    with pytest.raises(ValueError, match='Tied timing'):
        solve(p, points(p, n=1))


def test_condition_and_boundary():
    p = poses()
    with pytest.raises(ValueError, match='boundary'):
        solve(p, points(p, lag=60))
    p[:, :, 2] = 0
    with pytest.raises(ValueError, match='3D spread'):
        solve(p, points(p))


def test_independent_holdout_checks_whole_poses():
    p = poses()
    rows = points(p)
    clean = solve(p, rows)
    assert clean['held_out_px'] < 1 and clean['held_out_points'] == 2 * len(clean['held_out_frames'])
    for r in rows:
        if r[0] in clean['held_out_frames']:
            r[2] += 95
    with pytest.raises(ValueError, match='Held-out error'):
        solve(p, rows)


def test_one_of_fourteen_validation_clicks_cannot_pass():
    p = poses()
    rows = points(p)
    valid = np.ones(p.shape[:2], bool)
    held = sorted({r[0] for r in rows})[2::5]
    assert len(held) == 7
    for f in held:
        valid[60+f, :] = False
    valid[60+held[0], 0] = True
    model = solve(p, rows, valid, review=True)
    assert model['held_out_frames'] == held[:1]
    assert model['held_out_points'] == 1 and len(model['held_out_skipped']) == 13
    assert model['held_out_marks'][0][:2] == [held[0], 'head']
    assert [held[0], 'waist'] in model['held_out_skipped']
    assert any('4 tracked clicks' in s for s in model['issues'])
    with pytest.raises(ValueError, match='4 tracked clicks'):
        solve(p, rows, valid)


def test_six_poses_can_supply_two_whole_validation_frames():
    p = poses()
    result = solve(p, points(p, step=60))
    assert result['held_out_frames'] == [120, 300]
    assert result['held_out_points'] == 4
    assert {r[1] for r in result['held_out_marks']} == set(NAMES)


def test_even_perfect_head_only_alignment_needs_other_joints():
    p = poses()
    result = solve(p, points(p, n=1), review=True)
    assert result['median_px'] < 1 and result['held_out_px'] < 1
    assert any('hands or feet' in s for s in result['issues'])
    with pytest.raises(ValueError, match='One joint'):
        solve(p, points(p, n=1))


def test_head_cannot_mask_repeated_bad_joint_on_validation_frames():
    p = poses()
    rows = points(p)
    for r in rows:
        if r[0] in (22, 77):
            if r[1] == 'waist':
                r[2] += 75
    rows = [r for r in rows if r[1] != 'waist' or r[0] not in (132, 187, 242, 297, 352)]
    result = solve(p, rows, review=True)
    assert result['held_out_px'] < 1
    assert any('waist on the held-out' in s for s in result['issues'])


def test_lost_endpoint_excluded_and_minimum_rechecked():
    p = poses()
    valid = np.ones(p.shape[:2], bool)
    rows = points(p, .25)
    valid[61, 0] = False
    p[61, 0] = np.nan
    result = solve(p, rows, valid)
    assert result['excluded'] == rows[:1] and result['errors_px'][0] is None
    assert result['points'] == len(rows)-1 and result['median_px'] < 1
    with pytest.raises(ValueError, match='12 distinct.*Replace head on frame 0'):
        solve(p, points(poses(), .25, step=60), valid)


def test_smoothing_does_not_hide_lost_raw_endpoint():
    from walkthrough.video_tracking import _sample
    grid = np.arange(18) / 60
    raw = np.array([[t, i != 8, t, 1, 1, 1, 0, 0, 0] for i, t in enumerate(grid)])
    _, _, valid = _sample(raw, grid, strict=True)
    assert not valid[6:11].any() and valid[5] and valid[11]


@pytest.mark.parametrize('loss', ['invalid', 'disconnected', 'missing', 'zero_quaternion', 'duplicate'])
def test_trace_loss_is_an_interpolation_barrier(tmp_path, loss):
    from walkthrough.video_tracking import _poses, _sample

    grid = np.arange(18) / 60
    rows = [dict(serial='device', t=t, valid=True, state='tracking',
                 position=[t, 1, 1], orientation=[1, 0, 0, 0]) for t in grid]
    if loss == 'duplicate':
        rows.insert(9, dict(rows[8], valid=False))
    elif loss == 'disconnected':
        rows[8]['state'] = loss
    elif loss == 'zero_quaternion':
        rows[8]['orientation'] = [0] * 4
    else:
        rows[8]['valid'] = False
        if loss == 'missing':
            del rows[8]['position']
    path = tmp_path / 'trace.jsonl'
    path.write_text(''.join(json.dumps(r) + '\n' for r in rows))
    raw = _poses(path, 0)['device']
    for strict in (True, False):
        xyz, _, valid = _sample(raw, grid, strict=strict)
        assert not valid[8] and valid[5] and valid[11]
        assert xyz[8, 0] == pytest.approx(grid[8])
        assert not _sample(raw, grid + .5/60, strict=strict)[2][7:9].any()
        if strict:
            assert not valid[6:11].any()


@pytest.mark.parametrize('state, old_pose', [('lost', 0.), ('disconnected', .1)])
@pytest.mark.parametrize('strict', [False, True])
def test_invalid_pose_clock_does_not_move_dropout(tmp_path, state, old_pose, strict):
    from walkthrough.video_tracking import _poses, _sample

    # A 100 Hz replay sampled for 60 fps video. A disconnected device can
    # retain an old pose time, even while reports arrive on schedule.
    rows = [dict(serial='device', t=t, pt=t, valid=True, state='tracking',
                 position=[t, 1, 1], orientation=[1, 0, 0, 0]) for t in np.arange(41) / 100]
    rows[20].update(valid=False, state=state, pt=old_pose, position=[99, 99, 99])
    path = tmp_path / 'trace.jsonl'
    path.write_text(''.join(json.dumps(r) + '\n' for r in rows))
    raw = _poses(path, 0)['device']
    grid = np.arange(25) / 60
    xyz, _, lit = _sample(raw, grid, strict=strict)
    assert not lit[12]  # 0.2 s, the missing position
    assert lit[0] and lit[6] and lit[18]  # earlier positions and recovery remain measured
    assert xyz[12, 0] == pytest.approx(.2)
    assert not _sample(raw, grid + .5/60, strict=strict)[2][11:13].any()
    if strict:
        assert not lit[10:15].any()  # no camera fitting across this smoothing window


@pytest.mark.parametrize('origin', [0., 100.])
def test_split_panel_does_not_light_interpolated_edges_of_a_silence(origin):
    from walkthrough.video_tracking import _sample

    grid = np.arange(37) / 60
    rows = np.array([[origin + t - origin, 1, t, 1, 1, 1, 0, 0, 0] for t in grid if t <= .1 or t >= .5])
    xyz, _, lit = _sample(rows, grid)
    assert not lit[7:30].any()
    assert lit[:7].all() and lit[30:].all()
    assert xyz[18, 0] == pytest.approx(.3)  # keep the orange path for drawing


def test_split_panel_marks_extrapolation_outside_pose_times(tmp_path):
    from walkthrough.video_tracking import _poses, _sample

    grid = np.arange(15) / 60
    rows = [dict(serial='device', t=t + .01, pt=t, valid=True, state='tracking',
                 position=[t, 1, 1], orientation=[1, 0, 0, 0]) for t in grid[1:-1]]
    path = tmp_path / 'trace.jsonl'
    path.write_text(''.join(json.dumps(r) + '\n' for r in rows))
    raw = _poses(path, 0)['device']
    assert np.array_equal(raw[:, 0], grid[1:-1])
    _, _, lit = _sample(raw, grid)
    assert not lit[0] and not lit[-1]
    assert lit[1:-1].all()


def test_nonconvergence_is_not_approvable(monkeypatch):
    opt = pytest.importorskip('scipy.optimize')
    real = opt.least_squares

    def stopped(*a, **kw):
        result = real(*a, **kw)
        result.success = False
        return result

    monkeypatch.setattr(opt, 'least_squares', stopped)
    with pytest.raises(ValueError, match='did not converge'):
        solve(poses(), points(poses()))

def test_poorly_tracked_lags_do_not_displace_well_observed_match():
    p = poses()
    rows = points(p, 43.25, step=13)
    valid = np.random.default_rng(13).random(p.shape[:2]) < .22
    for f, *_ in rows:
        valid[f+103:f+105] = True
    result = solve(p, rows, valid)
    assert result['correction_seconds'] == pytest.approx(43.25/60, abs=.002)
    assert not result['excluded']
