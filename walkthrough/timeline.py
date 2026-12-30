"""Recording-clock motion and clip suggestions. No wall-clock alignment guesses."""

from collections import defaultdict
import json
import math

import numpy as np

from . import gaps, light_planes, verdicts, wear
from .jumps import events as jump_events
from .report import good_poses, pct

PRE, POST = 15., 10.
REPLAY_SAMPLE_S = .01  # One tick of the 100 Hz replay trace.
CLASSES = ('still', 'light', 'active', 'fast', 'unknown')
# Lower bounds for light, active, fast. Columns: g, deg/s, m/s, deg/s.
LIMITS = {
    'head': ((.025, 8, .06, 8), (.08, 40, .35, 40), (.23, 130, 1.2, 130)),
    'hand': ((.035, 12, .10, 12), (.12, 65, .55, 65), (.35, 220, 2., 220)),
    'tracker': ((.04, 10, .08, 10), (.10, 45, .4, 45), (.28, 150, 1.5, 150)),
}


def classify(kind, values):
    measured = [(i, x) for i, x in enumerate(values) if x is not None]
    if not measured:
        return 'unknown', None
    level = sum(any(x >= row[i] for i, x in measured) for row in LIMITS[kind])
    return CLASSES[level], max(x / LIMITS[kind][-1][i] for i, x in measured)


def spans(mask, duration):
    """Maximal true runs of one-second bins, including a partial last bin."""
    edges = np.flatnonzero(np.diff(np.r_[False, mask, False]))
    return [(int(a), min(int(b), duration)) for a, b in edges.reshape(-1, 2) if a < duration]


def motion_bins(a, i, step, n):
    # Sum squared magnitudes and sample counts before taking roots, so
    # lightly populated 100 ms bins don't acquire disproportionate weight.
    sec = np.minimum(n - 1, np.floor(np.arange(len(a['kind'])) * step + 1e-8).astype(int))
    sums = np.zeros((n, 3))
    np.add.at(sums, sec, a['motion'][:, i])
    energy = np.sqrt(np.divide(sums[:, 1:], sums[:, :1], out=np.full((n, 2), np.nan),
                               where=sums[:, :1] > 0))
    pos, q = a['pos'][:, i].astype(float), a['quat'][:, i].astype(float)
    direct = good_poses(pos, a['kind'][:, i], a['base_pos'])
    adjacent = direct[1:] & direct[:-1]
    distance = np.linalg.norm(np.diff(pos, axis=0), axis=1)
    jump = adjacent & (distance > .8)  # same break as the 3D room
    norm = np.linalg.norm(q, axis=1)
    dot = np.abs((q[:-1] * q[1:]).sum(axis=1))
    with np.errstate(invalid='ignore', divide='ignore'):
        angle = np.degrees(2 * np.arccos(np.clip(dot / (norm[1:] * norm[:-1]), 0, 1)))
    rates = []
    for delta in (distance, angle):
        keep = adjacent & ~jump & np.isfinite(delta)
        idx = sec[1:][keep]
        total = np.bincount(idx, weights=(delta[keep] / step)**2, minlength=n)
        counts = np.bincount(idx, minlength=n)
        rates.append(np.sqrt(np.divide(total, counts, out=np.full(n, np.nan), where=counts > 0)))
    return np.column_stack((energy, *rates)), sec, np.flatnonzero(jump) + 1, distance


def problems(section, duration):
    """A parsed rejection run already denotes a burst of consecutive frames."""
    if not section or section.get('recording_offset_s') is None:
        return
    offset = section['recording_offset_s']
    for row in section['losses']:
        if row['start_s'] is None or row.get('not_received'):
            continue
        start = row['start_s'] + offset
        end = row['end_s'] if row['end_s'] is not None else row.get('disconnected_s')
        stop = end + offset if end is not None else duration
        # build() clips the display interval to the recording, even if recovery came later.
        recovery = round(end - row['start_s'], 6) if row['end_s'] is not None else None
        yield dict(kind='loss', device=row['device'], start_s=start, end_s=stop,
                   recovered=recovery is not None, duration_s=recovery, severity=100 + max(0, stop - start),
                   **({} if wear.counts(row) else dict(not_worn=True)))  # the headline leaves it out
    for row in verdicts.lasting_disconnects(section, duration):
        away = verdicts.away_s(section, row)
        if away < verdicts.AWAY_S and row.get('before_loss') not in ('shared_pause', 'data_gap', 'receiver'):
            continue  # A short replay disconnect alone need not be an interruption.
        # A mark where it disconnected. One as long as the absence would hide everything else in that time.
        start = row['t'] + offset
        if 0 <= start < duration:
            yield dict(kind='disconnect', device=row['device'], start_s=start, end_s=start, recovered=away < math.inf,
                       duration_s=round(away, 6) if away < math.inf else None, severity=100 + min(away, duration - start))
    for group in section['rejections']['groups']:
        for run in group['runs']:
            if run['t'] is not None:
                t = run['t'] + offset
                yield dict(kind='rejection', device=group['device'], base=group['base'],
                           start_s=t, end_s=t, frames=run['frames'], severity=40 + min(19, run['frames'] / 10))


def unplaced(section):
    """Problems the driver log reports without a time on the recording clock."""
    if not section:
        return 0
    rejections = section['rejections']
    runs = [run for group in rejections['groups'] for run in group['runs']]
    unparsed = max(0, rejections.get('raw', len(runs)) - len(runs))
    if section.get('recording_offset_s') is None:
        return unparsed + len(section['losses']) + len(runs)
    return unparsed + sum(row['start_s'] is None for row in section['losses']) + sum(run['t'] is None for run in runs)


def split_activity(pairs, section=None):
    for pair in pairs:
        off = wear.spans(section, pair['device'])
        minutes = defaultdict(list)
        for second, sweeps, doubled in pair['counts']:
            if any(start <= second < end for start, end, _ in off):
                continue
            minutes[second // 60].append((second, sweeps, doubled))
        for minute, bins in sorted(minutes.items()):
            total = sum(x[1] for x in bins)
            doubles = sum(x[2] for x in bins)
            if total >= light_planes.MIN_SWEEPS and 100 * doubles >= light_planes.DOUBLED_FLAG * total:
                # Mark the peak second, not a fabricated onset at a minute boundary.
                peak = max(bins, key=lambda x: (x[2], -x[0]))[0]
                yield dict(kind='split activity', device=pair['device'], channel=pair['channel'],
                           start_s=peak, end_s=peak + 1, minute=minute, sweeps=total, doubled=doubles,
                           severity=10 + 10 * doubles / total)


def check_buffer(*seconds):
    if not all(math.isfinite(x) and x >= 0 for x in seconds):
        raise ValueError('Roll times must be finite, non-negative seconds.')


def suggestions(events, duration, pre=PRE, post=POST):
    check_buffer(pre, post)
    merged = []
    for event in sorted(events, key=lambda x: (x['start_s'], x['end_s'], x['kind'], x['device'])):
        start = max(0., event['start_s'] - pre)
        # The cut is half-open. Include the marker itself, even with zero post-roll.
        end = min(duration, event['end_s'] + max(post, REPLAY_SAMPLE_S))
        if not merged or start > merged[-1]['end_s']:
            merged.append(dict(start_s=start, end_s=end, severity=0, evidence=[]))
        clip = merged[-1]
        clip['end_s'] = max(end, clip['end_s'])
        clip['severity'] = max(clip['severity'], event['severity'])
        clip['evidence'].append(event)
    return sorted(merged, key=lambda c: (-c['severity'], -len(c['evidence']), c['start_s']))


def build(cache, replay_section, pre=PRE, post=POST):
    with np.load(cache, allow_pickle=False) as f:
        info = json.loads(str(f['info']))
        a = {k: f[k] for k in ('motion', 'pos', 'quat', 'kind', 'base_pos', 'received', 'missing')}
        step = info['bin_s']
        duration = float(f['elapsed']) if 'elapsed' in f else len(a['kind']) * step
        marks = json.loads(str(f['calibration_s'])) if 'calibration_s' in f else []
    splits = light_planes.split_counts(cache, replay_section)
    n = max(1, math.ceil(duration))
    lengths = np.minimum(1., duration - np.arange(n))
    devices, fastest, highlights = {}, [], []
    quiet = np.ones(n, bool)
    observed = np.zeros(n, bool)
    events = [*problems(replay_section, duration), *split_activity(splits, replay_section)]
    for i, (device, meta) in enumerate(zip(info['devices'], info['metadata'])):
        kind = {'hmd': 'head', 'controller': 'hand'}.get(str(meta.get('class', '')).lower(), 'tracker')
        values, sec, jumps, distances = motion_bins(a, i, step, n)
        bins = []
        for t, measurements in enumerate(values):
            v = [float(x) if math.isfinite(x) else None for x in measurements]
            level, score = classify(kind, v)
            bins.append(dict(activity=level, accel_g=v[0], gyro_dps=v[1], speed_mps=v[2], angular_dps=v[3]))
            if score is not None:
                fastest.append(dict(device=device, start_s=t, end_s=min(duration, t+1), score=score))
            if level == 'fast':
                highlights.append(dict(kind='fast', device=device, start_s=t, end_s=min(duration, t+1),
                                       severity=score))
        levels = np.array([b['activity'] for b in bins])
        if (levels != 'unknown').any():
            observed |= levels != 'unknown'
            quiet &= (levels == 'still') | ((kind == 'head') & (levels == 'light'))
        shares = {level: pct(lengths[levels == level].sum(), duration) for level in CLASSES}
        devices[device] = dict(kind=kind, bins=bins, share_pct=shares)
        for j in jumps:
            events.append(dict(kind='jump', device=device, start_s=(int(j)-1)*step, end_s=int(j)*step,
                               distance_m=float(distances[j-1]), severity=60 + min(39., float(distances[j-1]))))
        if gaps.motion_measured(meta):
            missing = np.bincount(sec, weights=a['missing'][:, i], minlength=n)
            total = missing + np.bincount(sec, weights=a['received'][:, i], minlength=n)
            for start, end in spans((missing >= 5) & (missing >= total * .05), duration):
                sl = slice(start, math.ceil(end))
                rate = missing[sl].sum() / total[sl].sum()
                events.append(dict(kind='sample gap', device=device, start_s=start, end_s=end,
                                   missing=int(missing[sl].sum()), expected=int(total[sl].sum()),
                                   severity=20 + 19 * rate))
    quiet &= observed
    # The jumps of the driver log's rule. It sees far smaller ones than the breaks of the 3D room above.
    found = list(jump_events(replay_section))
    events = [e for e in events if e['kind'] != 'jump' or not any(
        f['device'] == e['device'] and abs(f['start_s'] - e['start_s']) <= .5 for f in found)] + found
    events = [e for e in events if e['end_s'] >= 0 and e['start_s'] < duration]
    for event in events:
        event['start_s'] = max(0., event['start_s'])
        event['end_s'] = min(duration, event['end_s'])
        # A second with problem evidence is never skippable, even at rest.
        first = int(math.floor(event['start_s']))
        quiet[first:max(first + 1, math.ceil(event['end_s']))] = False
    wear.flag_events(replay_section, events)
    clips = suggestions(events, duration, pre, post)
    fast = suggestions(highlights, duration, pre, post)
    return dict(recording=info['recording'], duration_s=duration, pre_roll_s=pre, post_roll_s=post,
                devices=devices, unplaced_problems=unplaced(replay_section), quiet_pct=pct(lengths[quiet].sum(), duration) or 0.,
                quiet=sorted(spans(quiet, duration), key=lambda s: (s[0]-s[1], s[0])),
                active=spans(~quiet, duration), clips=clips, highlights=fast,
                **(dict(calibration_s=marks) if marks else {}),
                fastest=sorted(fastest, key=lambda x: (-x['score'], x['start_s'], x['device']))[:10])
