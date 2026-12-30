"""When was each tracker worn? Lost tracking while it lay on the floor is not lost tracking of the wearer.

The rule goes one way. Time counts, unless there is proof that the tracker was off the body:

1. The proof starts where a tracker lies at rest, by its own motion sensor, away from its joint. Two trackers on
   neighbouring body parts turn about one joint. Worn, that joint fits within a few centimetres, also when sitting,
   lying down or dancing. A wrong or jumping position alone is never proof.
2. It ends the moment the tracker is picked up. Only between two such rests less than half a minute apart it goes
   on, as nobody can have strapped it on and taken it off again. So a tracker that is put on and lost right away
   always counts, and so does losing it in the hand while strapping it on. Lying away from its joint is no proof
   while it moves: then the tracker next to it can be the one that is not worn yet.
3. Everything else counts, also when unsure. A tracker without a joint, as with two or three trackers, is never
   left out, unless it lay at rest for nearly all of the recording while others moved. Then too, the time in which
   it was picked up counts, and so does all of it from the moment it fell silent while others were worn.
"""
from functools import partial
import math

import numpy as np

from .body_roles import known_poses
from .replay import interruptible
from .report import quat_to_matrix

# Fitting a joint. Lengths in metres.
RATE_S = .2                     # one pose sample per tracker
WINDOW_S, HOP_S = 30, 10        # a joint is learned from one window and tried on the whole recording
FITS_M = .03                    # RMS in that window
TURN = .03                      # squared radians the two must turn against each other, about 7 degrees. Two
                                # trackers lying on a table fit any joint, so they can teach none.
ARM_M = .65                     # furthest a joint can be from either tracker
TRIES = 24
# Judging a second by the joint. In between nothing is said.
HOLDS_M, BROKEN_M = .08, .15
MIN_HOLD_S = 60                 # a joint must hold this long in the recording
MOSTLY = .9                     # and nearly all the time that both move. Real joints: .94 to 1. Knee and hip: .8
# The motion sensor of a tracker at rest repeats one reading. Its size is no guide, as each one has its own offset.
# In 74 tracker-hours of worn time the longest rest was 20 s, a foot that stayed planted. On the floor: minutes.
REST_DPS, REST_G, REST_S = .3, .02, 5
LIES_S = 30                     # at rest this long, and away from its joint. Controllers: not held in a hand
LONG_S = 60                     # at rest this long while others are worn
KNOCK_S = 5                     # a knock on the floor beside it
SHOWN_S = 5                     # seconds that must show it away from its joint
BETWEEN_S = 30                  # nobody straps a tracker on and takes it off again faster
HANDLED_S = 20                  # it is carried or strapped on this close to such a rest
WHOLE_S = 120

BEFORE, BETWEEN, AFTER, WHOLE = 'before', 'between', 'after', 'whole'


def _runs(mask):
    """Start and end (exclusive) of each run of true values."""
    edges = np.flatnonzero(np.diff(np.r_[False, mask, False].astype(np.int8)))
    return [(int(a), int(b)) for a, b in edges.reshape(-1, 2)]


def _within(mask, seconds):
    """True where the mask is true at most this many seconds away."""
    total = np.r_[0, np.cumsum(mask)]
    i = np.arange(len(mask))
    return total[np.minimum(i + seconds + 1, len(mask))] > total[np.maximum(i - seconds, 0)]


class _Poses:
    """Poses at RATE_S, and the seconds with a known one."""

    def __init__(self, info, a):
        step = info['bin_s']
        self.every = max(1, round(RATE_S / step))
        self.per = max(1, round(1 / (self.every * step)))  # samples in a second
        good = known_poses(a)[::self.every]
        self.seconds = max(1, math.ceil(len(good) / self.per))
        self.good = good
        self.pos = np.where(good[..., None], a['pos'][::self.every], 0).astype(np.float64)
        quat = np.where(good[..., None], a['quat'][::self.every], (1., 0., 0., 0.))
        self.turn = quat_to_matrix(quat).astype(np.float32)
        count = good.shape[1]
        self.lit = np.zeros((self.seconds, count), bool)
        for i in range(count):
            seen = np.bincount(np.arange(len(good)) // self.per, weights=good[:, i], minlength=self.seconds)
            self.lit[:, i] = seen >= min(2, self.per)

    def second_median(self, values):
        """Middle of the samples in each second. NaN where fewer than two exist."""
        padded = np.full(self.seconds * self.per, np.nan)
        padded[:len(values)] = values
        rows = np.sort(padded.reshape(self.seconds, self.per), axis=1)
        found = np.isfinite(rows).sum(axis=1)
        middle = rows[np.arange(self.seconds), np.maximum(found - 1, 0) // 2]
        return np.where(found >= min(2, self.per), middle, np.nan)


def _solve(mean, u, v):
    """The joint seen from both trackers, for stacked windows, from the mean products of their rotations."""
    eye = np.broadcast_to(np.eye(3), mean.shape)
    h = np.block([[eye, -mean], [-np.swapaxes(mean, -1, -2), eye]]) + 1e-4 * np.eye(6)
    g = np.concatenate([u, -v], axis=-1)
    return h, g, np.linalg.solve(h, g[..., None])[..., 0]


def _joint(poses, x, k, both):
    """The one point both trackers turn about, as (from k, from x), or None without a window that shows it."""
    if both.sum() * RATE_S < MIN_HOLD_S:
        return None
    rx, rk = poses.turn[:, x].astype(float), poses.turn[:, k].astype(float)
    apart = poses.pos[:, x] - poses.pos[:, k]
    product = np.einsum('nji,njk->nik', rk, rx)
    u, v = np.einsum('nji,nj->ni', rk, apart), np.einsum('nji,nj->ni', rx, apart)
    parts = np.column_stack([both, product.reshape(-1, 9), u, v, (apart**2).sum(axis=1)]) * both[:, None]
    size, hop = round(WINDOW_S / RATE_S), round(HOP_S / RATE_S)
    starts = np.arange(0, max(1, len(both) - size + 1), hop)
    total = np.vstack([np.zeros(parts.shape[1]), np.cumsum(parts, axis=0)])
    window = total[np.minimum(starts + size, len(both))] - total[starts]
    window = window[window[:, 0] >= .6 * size]
    if not len(window):
        return None
    mean = window[:, 1:] / window[:, :1]
    m = mean[:, :9].reshape(-1, 3, 3)
    h, g, s = _solve(m, mean[:, 9:12], mean[:, 12:15])
    error = np.einsum('ni,nij,nj->n', s, h, s) - 2 * (s * g).sum(axis=1) + mean[:, 15]
    arms = np.maximum(np.linalg.norm(s[:, :3], axis=1), np.linalg.norm(s[:, 3:], axis=1))
    found = np.flatnonzero((error < FITS_M**2) & (3 - (m**2).sum(axis=(1, 2)) > TURN) & (arms < ARM_M))
    if not len(found):
        return None
    tries = s[found[np.unique(np.linspace(0, len(found) - 1, TRIES).round().astype(int))]]
    sample = np.flatnonzero(both)[::poses.per]
    miss = np.linalg.norm(np.einsum('nij,tj->tni', rk[sample], tries[:, :3])
                          - np.einsum('nij,tj->tni', rx[sample], tries[:, 3:]) - apart[sample], axis=2)
    best = tries[np.argmax((miss < 2 * FITS_M).sum(axis=1))]
    for _ in range(2):
        near = both & (_miss(rk, rx, apart, best) < 2 * FITS_M)
        if near.sum() * RATE_S < MIN_HOLD_S / 2:
            return None
        mean = parts[near].mean(axis=0)
        best = _solve(mean[1:10].reshape(3, 3), mean[10:13], mean[13:16])[2]
    return best


def _miss(rk, rx, apart, joint):
    return np.linalg.norm(rk @ joint[:3] - rx @ joint[3:] - apart, axis=1)


def joints(poses, rest):
    """{(x, k): distance in metres between the joint seen from x and from k, per second}, for real joints only."""
    found = {}
    # Trackers at rest side by side keep any joint, and one in the hand keeps none. Learn and test it in between.
    use = (rest != 1) & ~np.column_stack([_handled(rest[:, i]) for i in range(rest.shape[1])])
    moving = np.repeat(use, poses.per, axis=0)[:len(poses.good)] & poses.good
    for x in range(poses.good.shape[1]):
        for k in interruptible(range(x + 1, poses.good.shape[1]), 1):
            joint = _joint(poses, x, k, moving[:, x] & moving[:, k])
            if joint is None:
                continue
            both = poses.good[:, x] & poses.good[:, k]
            miss = _miss(poses.turn[:, k], poses.turn[:, x], poses.pos[:, x] - poses.pos[:, k], joint)
            miss = poses.second_median(np.where(both, miss, np.nan))
            tested = miss[np.isfinite(miss) & use[:, x] & use[:, k]]
            holds = (tested < HOLDS_M).sum()
            if holds >= MIN_HOLD_S and holds >= MOSTLY * len(tested):
                found[x, k] = miss
    return found


def _handled(rest):
    """True near the times a tracker lies at rest: carried, moved aside, strapped on or taken off."""
    lying = np.zeros(len(rest), bool)
    before = None
    for start, end in _lying(rest, LIES_S):
        lying[before if before is not None and start - before <= BETWEEN_S else start:end] = True
        before = end
    return _within(lying, HANDLED_S)


def at_rest(info, motion, seconds):
    """Per second and device: 1 the motion sensor is at rest, 0 it moves, -1 no readings."""
    per = max(1, round(1 / info['bin_s']))
    count = motion.shape[1]
    out = np.full((seconds, count), -1, np.int8)
    whole = min(seconds, len(motion) // per)
    if not whole:
        return out
    rows = np.asarray(motion[:whole * per], float).reshape(whole, per, count, 3)
    read = rows[..., 0] > 0
    with np.errstate(invalid='ignore', divide='ignore'):
        size = np.sqrt(np.where(read[..., None], rows[..., 1:] / rows[..., :1], np.nan))
    enough = read.sum(axis=1) >= per / 2
    low = np.where(read[..., None], size, np.inf).min(axis=1)
    high = np.where(read[..., None], size, -np.inf).max(axis=1)
    low, high, known = _over(low, np.minimum), _over(high, np.maximum), _over(enough, np.logical_and)
    with np.errstate(invalid='ignore'):
        steady = known & ((high - low) < (REST_G, REST_DPS)).all(axis=-1)
    # A second is at rest when any steady window holds it.
    steady = _over(steady[::-1], np.logical_or)[::-1]
    out[:whole] = np.where(enough, steady, -1)
    return out


def surely_moved(rest):
    """The seconds of at_rest() in which a device surely moved. Beside a gap in its readings nothing tells rest from movement."""
    whole = _over(rest != -1, np.logical_and)
    return (rest == 0) & _over(whole[::-1], np.logical_or)[::-1]


def _over(values, join):
    """join over REST_S seconds from each second on. A window that passes the end uses what is there."""
    out = values.copy()
    for shift in range(1, REST_S):
        out[:-shift] = join(out[:-shift], values[shift:])
    return out


def _lying(rest, shortest):
    """Times at rest, with knocks and short times without readings bridged."""
    joined = []
    for start, end in _runs(rest == 1):
        if joined and start - joined[-1][1] <= KNOCK_S:
            joined[-1][1] = end
        else:
            joined.append([start, end])
    return [(a, b) for a, b in joined if b - a >= shortest]


def detect(info, a, rest=None, *, confirmed=()):
    """{device index: [(start, end)]} in whole seconds off the body. A device that cannot be judged is missing.
    confirmed: names of devices that were worn, so that lying still is no sign of a spare."""
    return _detect(info, a, rest, confirmed)[0]


def _detect(info, a, rest, confirmed):
    """detect(), and the devices with a joint: they were worn for some of the time."""
    poses = _Poses(info, a)
    seconds, count = poses.lit.shape
    if rest is None:
        rest = at_rest(info, a['motion'], seconds)
    pairs = joints(poses, rest)
    # Two trackers at rest can lie as if they were worn. Only movement shows that a joint holds.
    for (x, k), miss in pairs.items():
        miss[(rest[:, x] == 1) & (rest[:, k] == 1) & (miss <= BROKEN_M)] = np.nan
    fits, broken, on = {}, {}, np.zeros((seconds, count), bool)
    for i in sorted({i for pair in pairs for i in pair}):
        misses = np.array([miss for pair, miss in pairs.items() if i in pair])
        with np.errstate(invalid='ignore'):
            fits[i] = (misses < HOLDS_M).any(axis=0)
            broken[i] = np.isfinite(misses).any(axis=0) & ~(misses <= BROKEN_M).any(axis=0)
        on[:, i] = _within(fits[i], 3)
    nobody = ~_within(on.any(axis=1), KNOCK_S)
    moving = (rest == 0)
    off = {}
    for i in range(count):
        lit = poses.lit[:, i]
        spans = []
        if i in fits:
            for rests in _chains(_lying(rest[:, i], LIES_S), _settled(fits[i], lit)):
                at = np.concatenate([np.arange(start, end) for start, end in rests])
                if broken[i][at].sum() < SHOWN_S or fits[i][at].sum() > .05 * lit[at].sum():
                    continue
                # Its neighbour could be the one that was taken off. Then the foot of someone sitting still looks
                # the same for a few seconds. Time tells them apart, or that nobody has a pair of trackers on.
                if max(end - start for start, end in rests) >= LONG_S or nobody[at].mean() >= .5:
                    spans.append((rests[0][0], rests[-1][1]))
        elif str(info['metadata'][i].get('class', '')).lower() == 'controller':
            spans = [(start, end) for start, end in _lying(rest[:, i], LIES_S) if _others(moving, i, start, end) >= 2]
        elif lit.any() and seconds >= WHOLE_S:
            read = rest[:, i] >= 0
            if ((rest[:, i] == 1).sum() >= .95 * max(read.sum(), .5 * seconds) and _others(moving, i, 0, seconds) >= 2
                    and info['devices'][i] not in confirmed):
                # Put on for the last seconds it may have been worn, too short for a joint. So only the rests go.
                spans = [(rests[0][0], rests[-1][1])
                         for rests in _chains(_lying(rest[:, i], LIES_S), np.zeros(seconds, bool))]
        else:
            continue
        light = np.flatnonzero(lit)
        if spans and len(light):
            # Before the first position nothing can be lost.
            if spans[0][0] <= light[0] + 2 * REST_S:
                spans[0] = 0, spans[0][1]
            # At rest until it fell silent, never heard or seen again, and nobody went on. While others are worn it
            # can have been picked up and put on without a sign of life, and that is a real loss.
            start, end = spans[-1]
            if (light[-1] < end and end >= np.flatnonzero(rest[:, i] >= 0)[-1]
                    and on[end:].any(axis=1).sum() < LONG_S):
                spans[-1] = start, seconds
        off[i] = spans
    return off, set(fits)


def _chains(rests, settled):
    """Put down, picked up and put down again: rests between which the tracker cannot have been worn."""
    chains = []
    for start, end in rests:
        before = chains[-1][-1][1] if chains else None
        if chains and start - before <= BETWEEN_S and not settled[before:start].any():
            chains[-1].append((start, end))
        else:
            chains.append([(start, end)])
    return chains


def _others(moving, i, start, end):
    """How many other devices moved for most of this time."""
    share = moving[start:end].mean(axis=0)
    share[i] = 0
    return int((share >= .8).sum())


def _settled(fits, lit):
    """The joint fits in most of the seconds around this one. One lucky second proves nothing."""
    out = np.zeros(len(fits), bool)
    index = np.flatnonzero(lit)
    if len(index) >= 5:
        total = np.r_[0, np.cumsum(fits[index])]
        most = total[5:] - total[:-5] >= 3
        for shift in range(5):
            out[index[shift:shift + len(most)]] |= most
    return out & fits


# What a report keeps, and how other code reads it.
FIELDS = 'pos', 'quat', 'kind', 'base_pos', 'motion'
EDGE_S = 2.       # the limits are whole seconds, found from the rest that ends or begins there
TOGETHER_S = 60.  # trackers put on within this time share one sentence
SILENT_S = 15.    # a tracker that fell silent counts as disconnected within this time
PUT_ON_S = 180.   # the player puts one tracker on after the other, with no longer than this in between
STRAP_S = 60.     # and straps one on within this time after picking it up
SPARE = .05       # a tracker without a joint that was handled for no more than this share of the recording


def measure(info, a, duration, *, confirmed=()):
    """The worn-time block of a report: per device that can be judged, the times off the body and the seconds
    with a known position while worn. confirmed: devices whose placement the user confirmed, so they were worn."""
    good = known_poses(a)
    second = np.minimum(np.arange(len(good)) * info['bin_s'], duration)
    devices = {}
    found, joined = _detect(info, a, None, confirmed)
    for i, spans in found.items():
        name = info['devices'][i]
        rows, worn = [], good[:, i].copy()
        for start, end in spans:
            end = duration if duration - end <= REST_S else float(end)
            when = (WHOLE if not start and end == duration else BEFORE if not start
                    else AFTER if end == duration else BETWEEN)
            if when == WHOLE and name in confirmed:
                continue
            rows.append(dict(start_s=float(start), end_s=end, when=when))
            worn &= (second < start) | (second >= end)
        kind = str(info['metadata'][i].get('class', '')).lower()
        devices[name] = dict(tracker=kind not in ('hmd', 'controller'), off=rows,
                             pose_s=round(float(worn.sum() * info['bin_s']), 1), joint=i in joined,
                             # Without a joint, lying on the floor for a while looks like being worn.
                             judged=i in joined or bool(rows) or kind == 'controller' and good.shape[1] > 2)
    return dict(duration_s=round(float(duration), 3), devices=devices)


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _row(section, device):
    block = section.get('worn') if isinstance(section, dict) else None
    devices = block.get('devices') if isinstance(block, dict) else None
    row = devices.get(device) if isinstance(devices, dict) and isinstance(device, str) else None
    return row if isinstance(row, dict) else {}


def worn_pose_seconds(section, device):
    """Seconds with a known position while worn. None when the report cannot tell."""
    value = _row(section, device).get('pose_s')
    return value if _number(value) and value >= 0 else None


def spans(section, device):
    """[(start, end, when)] in recording seconds in which this device was off the body. section is the replay part
    of a driver report. Empty when it was worn throughout, and also when nobody can tell."""
    rows = _row(section, device).get('off')
    known = BEFORE, BETWEEN, AFTER, WHOLE
    return [(r['start_s'], r['end_s'], r['when'] if r.get('when') in known else BETWEEN) for r in rows
            if isinstance(r, dict) and _number(r.get('start_s')) and _number(r.get('end_s'))
            and r['start_s'] < r['end_s']] if isinstance(rows, list) else []


def worn_seconds(section, device, start, end):
    """How many seconds of this stretch of the recording count for this device. All of them when unsure.

    For any other code: worn_seconds(driver['replay'], name, 0, duration) is the time a tracker was worn, and
    the same call with the limits of an interruption tells how much of it counts."""
    return max(0., end - start - sum(max(0., min(end, b) - max(start, a)) for a, b, _ in spans(section, device)))


def worn_at(section, device, times):
    """For each of these times, whether it counts for this device."""
    times = np.asarray(times)
    out = np.ones(len(times), bool)
    for start, end, _ in spans(section, device):
        out &= (times < start) | (times >= end)
    return out


def off_at(section, device, t):
    return any(start <= t <= end for start, end, _ in spans(section, device))


def worn_runs(section, group):
    """Rejected light while worn. Keep runs without a recording time, as for interruptions."""
    offset = section.get('recording_offset_s')
    off = spans(section, group['device'])
    return [run for run in group['runs'] if not _number(run.get('t')) or not _number(offset)
            or not any(start <= run['t'] + offset < end for start, end, _ in off)]


def lay_before(section, device, t):
    """True when it was off the body until shortly before this moment. A driver notices a silence after some seconds."""
    return any(end <= t <= end + SILENT_S for _, end, _ in spans(section, device))


def putting_on(section, start, end):
    """True when another tracker that had not been worn yet was put on in the minutes after this stretch began, and the
    stretch was over by then."""
    block = section.get('worn') if isinstance(section, dict) else None
    devices = block.get('devices') if isinstance(block, dict) else None
    return any(when == BEFORE and end <= on <= start + PUT_ON_S
               for name in (devices if isinstance(devices, dict) else ()) if _row(section, name).get('tracker')
               for _, on, when in spans(section, name))


def picked_up(section, device, start, end):
    """True when this one was picked up at most a minute before the end of this stretch, or in it."""
    return any(start - SILENT_S <= on <= end <= on + STRAP_S for _, on, _ in spans(section, device))


def measured(section, device):
    """True when the report could judge this device. False is no sign that it was not worn."""
    row = _row(section, device)
    return bool(row) and device not in not_received(section) and row.get('judged', True) is True


def wore(section, device):
    """True when this tracker was worn for some of the recording: it held the joint with its neighbour. False when it
    was a spare, at rest for practically all of it. None when nobody can tell."""
    row = _row(section, device)
    if row.get('joint') is True:
        return True
    duration = section['worn'].get('duration_s') if row else None
    if not row.get('tracker') or not spans(section, device) or not _number(duration):
        return None
    return False if worn_seconds(section, device, 0, duration) <= SPARE * duration else None


def _extent(loss, duration):
    """Start and end of an interruption in the recording. Without a return: up to the disconnect, or to the end."""
    start, lasted = loss.get('recording_s'), loss.get('duration_s')
    if not _number(start):
        return math.inf, -math.inf
    if not _number(lasted) and _number(loss.get('disconnected_s')) and _number(loss.get('start_s')):
        lasted = loss['disconnected_s'] - loss['start_s']
    return start, start + lasted if _number(lasted) else duration if _number(duration) else math.inf


def _off(section, loss, duration=None):
    """The times off the body that an interruption reaches into."""
    start, end = _extent(loss, duration)
    return [row for row in spans(section, loss.get('device')) if max(start, row[0]) < min(end, row[1])]


def counted_part(length, worn):
    """How many seconds of an interruption count, of which so many were worn. A second or two at the limits decides
    nothing: the larger part does."""
    gone = length - worn
    if gone > EDGE_S or gone >= max(worn, 1e-6):
        return worn if worn > min(EDGE_S, gone) else 0.
    return length


def mark(section, duration):
    """Write worn_s into each interruption that lies in time off the body, wholly (0) or partly."""
    for loss in section['losses']:
        start, end = _extent(loss, duration)
        counts = counted_part(end - start, worn_seconds(section, loss['device'], start, end))
        if counts != end - start:
            loss['worn_s'] = round(counts, 3)


def not_received(section):
    """Devices that SteamVR did not get while recording, such as the second tracker of a pair. Nothing that the replay
    says about their tracking is what the player had."""
    names = section.get('not_received') if isinstance(section, dict) else None
    return frozenset(name for name in names if isinstance(name, str)) if isinstance(names, list) else frozenset()


def leave_out(section, live):
    """Note them in a report's replay part, from its while_recording part."""
    tracked = {event['device'] for event in section['timeline'] if event['kind'] == 'tracking'} if section else set()
    names = {row['device'] for row in live.get('not_received', ()) if row.get('main') or row['device'] in tracked}
    if names and section:
        section['not_received'] = sorted(names)
        for loss in section['losses']:
            if loss['device'] in names:
                loss['not_received'] = True


def counts(loss):
    """False for an interruption that happened entirely off the body, or of a device that SteamVR did not get."""
    return loss.get('worn_s') != 0 and loss.get('not_received') is not True


def interruptions(section):
    """Every interruption, in order. worn_s stays only where the report still has the time off the body behind it:
    from a damaged report, everything counts."""
    losses = section.get('losses') if isinstance(section, dict) else None
    return [loss if not isinstance(loss, dict) or 'worn_s' not in loss or _off(section, loss) else
            {key: value for key, value in loss.items() if key != 'worn_s'}
            for loss in losses] if isinstance(losses, list) else []


def counted(section):
    """The interruptions that count."""
    return [loss for loss in interruptions(section) if not isinstance(loss, dict) or counts(loss)]


def lost_seconds(loss):
    """How long an interruption lasted while worn. None when tracking did not return."""
    return loss['duration_s'] if loss['duration_s'] is None or not _number(loss.get('worn_s')) else loss['worn_s']


def lost_from(section, loss):
    """When the part of an interruption that counts begins, in recording seconds."""
    start = loss.get('recording_s')
    for a, b, _ in sorted(_off(section, loss)) if _number(loss.get('worn_s')) else ():
        start = b if a <= start < b else start
    return start


def part(section, loss):
    """A sentence for an interruption that lies partly in time off the body. Empty for any other."""
    if not counts(loss) or not _number(loss.get('worn_s')):
        return ''
    if loss['duration_s'] is not None:
        return f"{_length(loss['worn_s'])} of it while the tracker was worn."
    if (since := _unknown_since(section, loss)) is None:
        return ''
    from .report import recording_time as clock

    return f"We can't tell whether it was worn after {clock(since)}, so that time counts."


def _unknown_since(section, loss):
    """When a tracker that lay there fell silent for good. Nobody can see whether it was put on after that."""
    _, end, when = max(_off(section, loss), default=(0, math.inf, ''))
    gone = _extent(loss, None)[1]
    return end if end < gone and when not in (AFTER, WHOLE) else None


def flag_events(section, events):
    """Mark timeline events of a device that was off the body all the while. An interruption brings its own mark."""
    for event in events:
        if event['kind'] != 'loss' and any(a <= event['start_s'] and event['end_s'] <= b
                                           for a, b, _ in spans(section, event['device'])):
            event['not_worn'] = True


def _length(seconds):
    if seconds < 90:
        value = max(1, round(seconds))
        return f'{value} second' + ('' if value == 1 else 's')
    return f'{round(seconds / 60)} minutes'


def _exactly(seconds):
    """As _length, but to the second and never more than it was. The headline can name the moment right after it."""
    from .report import recording_time as clock

    seconds = math.floor(seconds)
    return _length(seconds) if seconds < 90 or not seconds % 60 else f'{clock(seconds)} minutes'


def _moments(section, duration):
    """(device, time) of each jump, freeze and disconnect that a headline can name."""
    from . import jumps, verdicts

    for device, row in (jumps.devices(section) or {}).items():
        for event in (*row['largest_jumps'], *row['longest_freezes']):
            yield device, event['recording_s']
    offset = section.get('recording_offset_s')
    for event in verdicts.lasting_disconnects(section, duration):
        if _number(event.get('t')) and _number(offset):
            yield event['device'], event['t'] + offset


def _lost_in(section, duration, start, end):
    """Devices with something in this part of the recording that counts: an interruption, a jump, a freeze or a
    disconnect."""
    found = {device for device, t in _moments(section, duration)
             if isinstance(device, str) and start <= t < end and not off_at(section, device, t)}
    for loss in counted(section):
        device = loss.get('device') if isinstance(loss, dict) else None
        if isinstance(device, str):
            a, b = _extent(loss, duration)
            a, b = max(a, start), min(b, end)
            if a < b and worn_seconds(section, device, a, b) > 0:
                found.add(device)
    return found


def _sentence(when, rows, trackers, called, lost_in):
    """rows: [(device, start, end)] of one kind. trackers: every tracker that could be judged. lost_in: _lost_in."""
    from .report import recording_time as clock

    names = {name for name, _, _ in rows}
    many = len(names) > 1
    who = (called(min(names)) if not many else 'the trackers' if trackers and trackers <= names else
           f"{len(names)} {'trackers' if names <= trackers else 'devices'}")
    subject = who[0].upper() + who[1:]
    was, does, it = ('were', 'do', 'they') if many else ('was', 'does', 'it')
    if when == WHOLE:
        return f'{subject} {was} at rest for the whole recording, so that is not counted.'
    if when == BETWEEN:
        time = f'from {clock(rows[0][1])} to {clock(rows[0][2])}' if len(rows) == 1 else 'for a while'
        return f"{subject} {was} put down {time}. That time does not count for {'them' if many else 'it'}."
    first = when == BEFORE
    edge = [end if first else start for _, start, end in rows]
    low, high, end = min(edge), max(edge), rows[0][2]
    # The time in which all of them lay there. When some were put on earlier, theirs counts from then on.
    length = _exactly(low if first else end - high)
    # What counts until the last one was put on: of the others, or of these when some were worn already.
    lost = lost_in(0, high) if first else lost_in(low, end)
    if high - low > TOGETHER_S or low < high and lost & names:
        return (f'Time before a tracker was put on is not counted: up to {clock(low)} for the first one, '
                f'up to {clock(high)} for the last.' if first else
                f'Time after a tracker was taken off is not counted: from {clock(low)} for the first one, '
                f'from {clock(high)} for the last.')
    state = 'not worn yet' if first else 'no longer worn'
    if not lost:
        return f"The {'first' if first else 'last'} {length} are not counted: {who} {was} {state}."
    return f"{subject} {does} not count for the {'first' if first else 'last'} {length}: {it} {was} {state}."


def _sentences(section, duration, wanted, called):
    kinds = {when: [] for when in (BEFORE, BETWEEN, AFTER, WHOLE)}
    block = section.get('worn') if isinstance(section, dict) else None
    devices = block.get('devices') if isinstance(block, dict) else None
    devices = devices if isinstance(devices, dict) else {}
    trackers = {name for name in devices if _row(section, name).get('tracker')}
    for name in devices:
        for start, end, when in spans(section, name):
            if when in (BEFORE, AFTER) and name not in trackers:
                when = BETWEEN  # a controller is not worn, it lies there
            kinds[when].append((name, start, end))
    text = []
    for when, rows in kinds.items():
        needed = [row for row in rows if wanted(*row)]
        if needed and when in (BEFORE, AFTER):
            needed = rows  # the first one and the last one are those of all trackers that lay there
        if needed:
            text.append(_sentence(when, needed, trackers, called, partial(_lost_in, section, duration)))
    return ' '.join(text)


def left_out(section, duration, called=str, *, events=()):
    """What a headline leaves out, in one or two sentences with the numbers. Empty when it leaves nothing out.
    called turns a device name into what the page calls it. events: marked timeline events that are left out too."""
    rows = [loss for loss in interruptions(section) if isinstance(loss, dict) and _number(loss.get('worn_s'))]
    # The very times that mark() took from these interruptions, so that none is left out without a word.
    named = {(loss['device'], start, end) for loss in rows for start, end, _ in _off(section, loss, duration)}
    named |= {(e['device'], start, end) for e in events for start, end, _ in spans(section, e['device'])
              if start <= e['start_s'] and e['end_s'] <= end}
    if not named:
        return ''
    text = _sentences(section, duration, lambda *row: row in named, called)
    gone = [loss for loss in rows if not counts(loss)]
    if not gone:
        return text
    known = [loss['duration_s'] for loss in gone if _number(loss.get('duration_s'))]
    lasted = f', {_length(sum(known))} without tracking' if len(known) == len(gone) and sum(known) >= 1 else ''
    return f"{text} This leaves out {len(gone)} interruption{'' if len(gone) == 1 else 's'}{lasted}."


def described(section, duration, called=str):
    """Every time off the body in sentences, whether or not tracking was lost in it."""
    return _sentences(section, duration, lambda *_: True, called)


def table_rows(section):
    """(device, not worn, interruptions left out) for each device that was off the body at some time."""
    from .report import recording_time as clock

    block = section.get('worn') if isinstance(section, dict) else None
    out = []
    for name in (block or {}).get('devices') or {}:
        found = spans(section, name)
        if found:
            gone = sum(loss['device'] == name and not counts(loss) for loss in section.get('losses') or [])
            out.append((name, ', '.join('Whole recording' if when == WHOLE else f'{clock(a)} to {clock(b)}'
                                        for a, b, when in found), gone))
    return out


def cell(section, loss):
    """The last column of the interruption table."""
    if not counts(loss):
        return 'No, SteamVR did not get it' if loss.get('not_received') else 'No, not worn'
    if not _number(loss.get('worn_s')):
        return 'Yes'
    unknown = loss['duration_s'] is None and _unknown_since(section, loss) is not None
    return f"{loss['worn_s']:g} s of it" + (", can't tell if worn" if unknown else '')


UNSURE = ('Time counts unless there is proof that a tracker was off the body: its motion sensor was at rest while its '
          'position did not fit the tracker next to it. Without such a neighbour, all of its time counts.')


def section(data):
    """The driver page's list of times that are not counted."""
    from .report import table

    if not isinstance(data.get('worn'), dict):
        return ''
    rows = table_rows(data)
    body = (table(['Device', 'Not worn', 'Interruptions left out'], rows) if rows
            else '<p>No time was found in which a tracker was not worn.</p>')
    return f'<section id="worn"><h3>When a tracker was not worn</h3><p>{UNSURE}</p>{body}</section>'
