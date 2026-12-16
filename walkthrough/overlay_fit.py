"""Fixed-camera calibration in an upright 720 x 1280 preview."""

from collections import Counter
import json
import math

import numpy as np

from .video_sync import COVERAGE, FPS


WIDTH, HEIGHT = 720, 1280
MAX_MEDIAN = 30.
MINIMUM = 'Use at least 12 distinct points across at least 6 frames with varied poses.'


def read_points(path, frames):
    try:
        rows = json.loads(path.read_bytes())
    except ValueError as error:
        raise ValueError('Cannot read points JSON. Use an array of [frame, role, x, y] rows.') from error
    return validate(rows, frames)


def validate(rows, frames, *, draft=False):
    if not isinstance(rows, list):
        raise ValueError('Expected a JSON array of [frame, role, x, y] rows.')
    seen = set()
    for i, row in enumerate(rows, 1):
        if not isinstance(row, list) or len(row) != 4:
            raise ValueError(f'Point {i}: expected [frame, role, x, y].')
        f, role, x, y = row
        if type(f) is not int or not 0 <= f < frames:
            raise ValueError(f'Point {i}: frame must be a zero-based 60 Hz integer within the cut.')
        if not isinstance(role, str) or not role.strip():
            raise ValueError(f'Point {i}: missing role.')
        if not all(type(a) in (int, float) and 0 <= a < limit
                   for a, limit in ((x, WIDTH), (y, HEIGHT))):
            raise ValueError(f'Point {i}: use coordinates inside the upright 720 x 1280 view.')
        row[1] = role.strip().lower()
        if (f, row[1]) in seen:
            raise ValueError(f'Point {i}: duplicate role in one frame.')
        seen.add((f, row[1]))
    if not draft and (len(rows) < 12 or len({r[0] for r in rows}) < 6):
        raise ValueError(MINIMUM)
    return rows


def project(xyz, camera, center):
    """Return pixels and signed projection denominator, including for off-screen stations."""
    a, b, sx, sy, cx, cy, perspective, shear = camera
    u, y, w = np.moveaxis(np.asarray(xyz) - center, -1, 0)
    h = u * np.cos(a) + w * np.sin(a)
    depth = -u * np.sin(a) + w * np.cos(a)
    vertical = y * np.cos(b) + depth * np.sin(b)
    z = 1 + perspective * (-y * np.sin(b) + depth * np.cos(b))
    divisor = np.maximum(.01, z)
    return np.stack((cx + (-sx * h + shear * vertical) / divisor,
                     cy - sy * vertical / divisor), axis=-1), z


def interpolate(values, frames, indices):
    lo = np.floor(frames).astype(int)
    hi = np.ceil(frames).astype(int)
    return values[lo, indices] + (values[hi, indices] - values[lo, indices]) * (frames - lo)[..., None]


def rotations(q):
    from scipy.spatial.transform import Rotation

    return Rotation.from_quat(q[..., [1, 2, 3, 0]].reshape(-1, 4)).as_matrix().reshape(*q.shape[:-1], 3, 3)


def tracked(valid, times, indices):
    """Integer samples use one endpoint, fractional samples require both."""
    return valid[np.floor(times).astype(int), indices] & valid[np.ceil(times).astype(int), indices]


def _solve(rows, names, positions, valid, first, count, orientations, center):
    """Search from independent timing basins. Never reward dropping a mark."""
    from scipy.optimize import least_squares

    roles = [n.lower() for n in names]
    idx = np.array([roles.index(r[1]) for r in rows])
    frames = first + np.array([r[0] for r in rows])
    target = np.array([r[2:] for r in rows], float)
    low = max(-1., -first / FPS)
    high = min(1., (len(positions) - first - count) / FPS)
    if low > high:
        raise ValueError(COVERAGE)
    adjustable = []
    if orientations is not None:
        for i in np.unique(idx):
            at = frames[(idx == i) & valid[frames, idx]]
            if len(at) >= 6:
                q = orientations[at, i]
                if np.abs(q @ q[0]).min() < .96:
                    adjustable.append(i)
    if adjustable:
        start = max(0, frames.min() - FPS)
        stop = frames.max() + FPS + 1
        matrices = rotations(orientations[start:stop, adjustable])
        mask = np.isin(idx, adjustable)
        columns = np.searchsorted(adjustable, idx[mask])

    def sample(v):
        t = frames + np.clip(v[8], low, high) * FPS
        good = tracked(valid, t, idx)
        p = np.zeros((len(idx), 3))
        p[good] = interpolate(positions, t[good], idx[good])
        if adjustable:
            t = t[mask] - start
            lo = np.floor(t).astype(int)
            hi = np.ceil(t).astype(int)
            offsets = v[9:].reshape(-1, 3)[columns]
            a = matrices[lo, columns] @ offsets[..., None]
            b = matrices[hi, columns] @ offsets[..., None]
            p[mask] += (a + (b - a) * (t - lo)[:, None, None])[:, :, 0]
        return p, good

    def residual(v):
        p, good = sample(v)
        pixels, z = project(p, v[:8], center)
        # Constant cost, no gradient or geometry from lost samples.
        z[~good] = 1.
        return np.where(good[:, None], pixels - target, 0.), z

    def objective(v):
        err, z = residual(v)
        scale = (v[2] + v[3]) / 2
        prior = [v[1] / .45, (v[2] - v[3]) / (.2 * scale), v[6] / .22, v[7] / (.1 * scale)]
        return np.r_[err.ravel(), 1000 * np.minimum(z - .1, 0), 8 * np.array(prior), 12 * v[9:] / .08]

    support = max(5, .6 * len(rows))
    guesses = []
    extra = np.zeros(3 * len(adjustable))
    for lag in range(round(low * FPS), round(high * FPS) + 1):
        at = frames + lag
        ok = valid[at, idx]
        if ok.sum() < 5:
            continue
        u, y, w = (positions[at[ok], idx[ok]] - center).T
        x1, x2, cx = np.linalg.lstsq(np.c_[u, w, np.ones(len(y))], target[ok, 0], rcond=None)[0]
        scale = np.clip(np.hypot(x1, x2), 40, 2400)
        cy = np.median(target[ok, 1] + scale * y)
        v = np.r_[np.arctan2(-x2, -x1), 0., scale, scale, cx, cy, 0., 0., lag / FPS, extra]
        # Zeroed residuals keep the optimizer dimension stable. They are
        # missing data, never evidence that a coarse clock guess fits.
        error = np.median(np.linalg.norm(residual(v)[0][ok], axis=1))
        guesses.append(((ok.sum() < support, error), v))
    if not guesses:
        raise ValueError('Too much lost tracking. Replace marks on tracked frames. ' + MINIMUM)
    lower = np.r_[-np.inf, -1.2, 20, 20, -3000, -3000, -.5, -300, low, extra - .18]
    upper = np.r_[np.inf, 1.2, 3000, 3000, 4000, 4000, .5, 300, max(high, low + 1e-9), extra + .18]
    results = []
    for _, guess in sorted(guesses, key=lambda pair: pair[0]):
        if any(abs(guess[8] - t) < .09 for t, _ in results):
            continue
        result = least_squares(objective, np.clip(guess, lower, upper), bounds=(lower, upper),
                               loss='soft_l1', f_scale=12, x_scale='jac', max_nfev=160)
        results.append((guess[8], result))
        if len(results) == 9:
            break

    def score(result):
        # Compare solutions per contributing mark. Keep the number of
        # residuals fixed but don't pull the clock toward a gap boundary.
        _, ok = sample(result.x)
        if ok.sum() < support:
            return float('inf')
        return result.cost / ok.sum()

    best = min((r for _, r in results), key=score)
    v = best.x
    v[8] = np.clip(v[8], low, high)
    p, good = sample(v)
    err, z = residual(v)
    distance = np.linalg.norm(err, axis=1)
    if not good.any():
        raise ValueError('Lost tracking on all marks. Choose other frames.')
    median, p90 = np.percentile(distance[good], [50, 90])
    issues = []
    if not math.isfinite(score(best)):
        issues.append('Too many marks lost tracking. Replace missing points on nearby frames.')
    if median > MAX_MEDIAN or np.any(z <= .05) or not np.isfinite(distance).all():
        issues.append(f'median {median:.1f} px (limit {MAX_MEDIAN:g} px), p90 {p90:.1f} px. '
                      'Check the rotation, roles and timing. Use a stationary camera.')
    if not best.success:
        issues.append('The camera search did not converge. Add more turns and reaches.')
    if min(high - v[8], v[8] - low) <= 1 / FPS:
        issues.append('Timing reached the search boundary. Pair a distinct event in Sync.')
    ties = [float(r.x[8]) for _, r in results if abs(r.x[8] - v[8]) >= .08
            and math.isfinite(score(r)) and score(r) <= score(best) * 1.08 + 2]
    if ties:
        issues.append('Tied timing matches. Mark a unique move between repeated poses or change the cut.')
    cloud = p[good] - p[good].mean(axis=0)
    spread = np.linalg.svd(cloud, compute_uv=False) / math.sqrt(len(cloud))
    ratio = float(spread[-1] / max(spread[0], 1e-9))
    if len(spread) < 3 or spread[-1] < .035 or ratio < .07:
        issues.append('Poor 3D spread. Add hands reaching toward the camera and a low or sideways pose.')
    if np.linalg.norm(np.ptp(target[good], axis=0)) < 40:
        issues.append('Mark a wider range of motion.')
    used = np.unique(frames[good])
    # Many joints in a static pose can span 3D but cannot establish time.
    moving = any(np.linalg.norm(np.ptp(p[good & (idx == i)], axis=0)) > .12
                 for i in np.unique(idx[good]))
    if not moving:
        issues.append('Too little movement. Add an extended hand at the top and bottom of a reach.')
    excluded = [row for row, ok in zip(rows, good) if not ok]
    if good.sum() < 12 or len(used) < 6:
        issues.append(MINIMUM + ' Replace lost tracking marks on nearby frames.')
    by_role = {}
    for i in np.unique(idx):
        keep = good & (idx == i)
        if keep.any():
            error = float(np.median(distance[keep]))
            by_role[names[i]] = error
            if error > MAX_MEDIAN:
                worst = np.argmax(np.where(keep, distance, -1))
                issues.append(f'Check {names[i]} at frame {rows[worst][0]} and mark it in more poses.')
        if i in adjustable:
            at = np.rint(frames[keep] + v[8] * FPS).astype(int)
            if len(at) < 6 or np.abs(orientations[at, i] @ orientations[at[0], i]).min() >= .96:
                issues.append(f'Add tracked turns for {names[i]} or turn off mount offsets.')
    return dict(camera=v[:8].tolist(), center=center.tolist(), correction_seconds=float(v[8]),
                offsets_m={names[i]: xyz.tolist() for i, xyz in zip(adjustable, v[9:].reshape(-1, 3))},
                median_px=float(median), p90_px=float(p90), per_role_px=by_role,
                errors_px=[float(e) if ok else None for e, ok in zip(distance, good)],
                excluded=excluded, issues=issues, converged=bool(best.success), timing_rivals=ties,
                spread_ratio=ratio, reference=[WIDTH, HEIGHT], points=int(good.sum()), frames=len(used))


def _holdout(rows, names, positions, valid, first, count, orientations, center):
    # Hold whole frames out before the timing search or offset selection.
    frames = sorted({r[0] for r in rows})
    held = set(frames[2::5])
    if len(held) < 2:
        held.add(frames[-1])
    train = [r for r in rows if r[0] not in held]
    test = [r for r in rows if r[0] in held]
    model = _solve(train, names, positions, valid, first, count, orientations, center)
    if not model['converged']:
        raise ValueError('The held-out camera search did not converge. Add more poses.')
    roles = [n.lower() for n in names]
    evaluated = []
    skipped = []
    for f, name, x, y in test:
        i = roles.index(name)
        t = first + f + FPS * model['correction_seconds']
        if not tracked(valid, np.asarray(t), i):
            skipped.append([f, names[i]])
            continue
        a, b = math.floor(t), math.ceil(t)
        pair = positions[[a, b], i].copy()
        if names[i] in model['offsets_m']:
            pair += rotations(orientations[[a, b], i]) @ model['offsets_m'][names[i]]
        point = pair[0] + (t - a) * (pair[1] - pair[0])
        xy, z = project(point, model['camera'], center)
        if z <= .05:
            raise ValueError('Held-out point behind the camera. Add more depth changes.')
        evaluated.append([f, names[i], float(np.linalg.norm(xy - [x, y]))])
    return evaluated, skipped


def fit(rows, names, positions, valid, first, count, orientations=None, *, review=False):
    """Return diagnostics for review. Scripted callers fail closed on the same issues."""
    if any(r[1] not in [n.lower() for n in names] for r in rows):
        raise ValueError('Unknown point role. Use one of: ' + ', '.join(names))
    valid = valid & np.isfinite(positions).all(axis=-1)
    if orientations is not None:
        valid &= np.isfinite(orientations).all(axis=-1) & (np.linalg.norm(orientations, axis=-1) > .5)
        orientations = np.where(valid[..., None], orientations, [1., 0., 0., 0.])
    cloud = positions[first:first + count][valid[first:first + count]]
    if not len(cloud):
        raise ValueError('Lost tracking throughout this cut. Pick another interval.')
    center = np.median(cloud, axis=0)
    inputs = names, positions, valid, first, count, orientations, center
    result = _solve(rows, *inputs)
    result.update(held_out_px=None, held_out_frames=[], held_out_points=0,
                  held_out_marks=[], held_out_skipped=[])
    if len(result['per_role_px']) < 2:
        result['issues'].append('One joint cannot check the whole body. Mark hands or feet in several poses.')
    if result['points'] >= 12 and result['frames'] >= 6:
        try:
            evaluated, skipped = _holdout(rows, *inputs)
            frames = sorted({f for f, _, _ in evaluated})
            counts = Counter(name for _, name, _ in evaluated)
            error = float(np.median([d for _, _, d in evaluated])) if evaluated else None
            result.update(held_out_px=error, held_out_frames=frames, held_out_points=len(evaluated),
                          held_out_marks=evaluated, held_out_skipped=skipped)
            if len(frames) < 2 or len(evaluated) < 4 or sum(n >= 2 for n in counts.values()) < 2:
                result['issues'].append('Need at least 4 tracked clicks across 2 held-out frames. '
                                        'Mark the same two joints in at least two of those poses. '
                                        'Try hands or feet and replace lost marks.')
            if error is not None and error > MAX_MEDIAN:
                result['issues'].append(f'Held-out error {error:.1f} px. Check frames {frames} and add other poses.')
            for role, n in counts.items():
                misses = [d for _, name, d in evaluated if name == role]
                if n >= 2 and np.median(misses) > MAX_MEDIAN:
                    result['issues'].append(f'Check {role} on the held-out frames. Its median miss exceeds '
                                            f'{MAX_MEDIAN:g} px.')
        except ValueError as error:
            result['issues'].append(str(error))
    if result['issues'] and not review:
        raise ValueError('Weak camera fit: ' + ' '.join(result['issues']) + replacements(result))
    return result


def replacements(result):
    return ''.join(f' Replace {name} on frame {f} (lost tracking).' for f, name, *_ in result['excluded'])
