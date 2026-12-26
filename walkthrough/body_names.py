"""Name the body part each device was on without a click, where the recording itself shows it.

live/worn.py recognizes body parts for the live overlay from one stretch of standing. A report can do more: it starts
that recognizer again and again on separate stretches of the recording, checks each answer against the proportions of
a body and the movement of the whole recording, and compares the answers. A part is stored only when separate starts
agreed, no checked start gave the device another part, and no other device got that part.
Everything else stays a guess. A stored part is never a confirmation: a click still corrects it, and comparisons
keep asking for one. Nothing here reads this PC's settings, so a recording from another PC gets the same answer.
"""
from collections import Counter, defaultdict
from typing import NamedTuple

import numpy as np

from .body_roles import known_poses, placement, places
from .replay import interruptible

SETTLED_S = 5.   # one look ends when its names have not changed for this long
LOOK_S = 120.    # or after this much of the recording
CHUNK = 1024     # time bins turned into plain lists at once
APART_S = 20.    # from the first look that gave a device its part to the last, so one look or one odd pose is not enough
MOST = .75       # of the looks that gave the device this part, or another one that did not fit
# Heights are shares of the distance from the feet to the head, standing. Measured on three people: the waist at 0.54 to
# 0.59, the chest at 0.76 to 0.80, the elbows 0.33 apart, a chest tracker 0.17 to 0.22 from an elbow.
WAIST_AT = .5, .66  # measured from a knee instead of a foot, the waist is near 0.4
ELBOWS_APART = .27
ELBOWS_ABOVE_WAIST = .02
CHEST_ABOVE_WAIST = .1
UPRIGHT = .15    # m below the standing height of the look
BODY_MOVES = .1  # m/s
# While the body moves, each foot is slower than STILL of its speed for 27 to 53% of the time in a whole recording, and a
# knee for up to 5%. In a minute or two a knee can come to 28%, but with 20 seconds of such movement never above 17%.
STILL, OFTEN = .15, .2
ENOUGH_S = 15.   # of such movement
# How much the distance to a controller changes, as a share of how much that hand moves from the head: mostly 0.16 to 0.37
# for the elbow of that arm, 0.4 to 0.9 for the waist and 0.6 to 0.9 for the chest.
LOOSE = {'waist': .4, 'chest': .6}
HAND_MOVES = .2  # m
REACH = 1.2      # m from the head to a hand
WORN = 1.        # m from the head to the chest, waist or elbow
NEAR_S = 30.     # both that close together, so that one gesture cannot decide
# A headset on a stand or a spare on the floor can be pushed once, or its position can jump for a moment. So the middle
# 80% of the positions count, 10 seconds at a time. What lies somewhere stays within 3 mm in 91 to 100% of these blocks.
# A standing foot does so in up to 43%. A worn headset moves by more than 3 cm in 63 to 81%, one on a stand in 0 to 4%.
BLOCK_S, LIES, MOVES = 10., .003, .03  # seconds, m, m
FEWEST = 3       # blocks in which a headset must move
SIDES = 'left', 'right'
FIELD = 'recognized'
MOVEMENT, CONTROLLER, HEADSET = SOURCES = 'movement', 'controller', 'headset'
FROM = {MOVEMENT: 'from your movement', CONTROLLER: 'from the controller', HEADSET: 'from the headset'}
SAYS = {MOVEMENT: 'Walkthrough knows the body part from how you stood and moved in this recording.',
        CONTROLLER: 'The controller itself says which hand it is for.',
        HEADSET: 'This is the only headset that kept moving in this recording.'}
CORRECT = 'Not right? Correct it in the app, under Trackers.'
LEGEND = ('A body part without "Possibly" was recognized: separate stretches of this recording gave the same answer, '
          'or the device says it itself.')


def _side(meta):
    from .body_roles import hardware_side

    return hardware_side(meta) if meta['class'] == 'controller' or 'knuckles' in str(meta['model']).lower() else None


def _facing(quat, meta):
    """Level headset rotation whose right-hand axis points to the wearer's right, or None when it looks up or down."""
    from .report import angle, quat_to_matrix

    forward = (quat_to_matrix(quat) @ np.asarray(meta['imu_forward'], float))[:, [0, 2]]
    half = -angle(forward) / 2
    level = np.stack((np.cos(half), np.zeros(len(half)), np.sin(half), np.zeros(len(half))), axis=1)
    level[np.linalg.norm(forward, axis=1) <= .3] = np.nan
    return level


def tracked(info, a):
    """Device -> its position in every time bin, NaN where the recording has no fresh one. IDs in capital letters."""
    pos = np.where(known_poses(a)[..., None], a['pos'], np.nan).astype(float)
    return {str(device).upper(): pos[:, i] for i, device in enumerate(info['devices'])}


def put_down(kind, track, bin_s):
    """Whether a tracker lay still, or a headset did not move, for at least half of the time with a known position."""
    size = max(1, round(BLOCK_S / bin_s))
    blocks = [block[np.isfinite(block[:, 0])] for block in np.split(track, range(size, len(track), size))]
    ranges = np.array([np.ptp(np.quantile(block, (.1, .9), axis=0), axis=0).max() for block in blocks if len(block) > size / 2])
    if kind == 'hmd':
        return (ranges > MOVES).sum() < max(FEWEST, len(ranges) / 2)
    return len(ranges) > 0 and (ranges < LIES).sum() >= len(ranges) / 2


def packets(info, a, tracks, static=()):
    """One list of devices per time bin, in the shape that the live recognizer reads."""
    columns = []
    for i, (device, meta) in enumerate(zip(info['devices'], info['metadata'])):
        kind = str(meta['class']).lower()
        side = _side(meta)
        if device in static and not side:
            continue  # A headset on a stand or a spare on the floor says nothing about the wearer.
        serial = str(device).upper()
        row = dict(serial=serial, valid=True, role=kind if kind == 'hmd' else 'tracker')
        if side:
            row.update(role='controller', hand=f'{side} hand')
        elif kind == 'controller':
            continue  # Without a side it can tell neither hand.
        columns.append((row, tracks[serial], _facing(a['quat'][:, i], meta) if kind == 'hmd' else None))
    n = len(a['pos'])
    for start in interruptible(range(0, n, CHUNK), 1):  # Python lists of a whole evening would need hundreds of megabytes
        part = slice(start, start + CHUNK)
        block = [(row, track[part].tolist(), turned[part].tolist() if turned is not None else None)
                 for row, track, turned in columns]
        for step in range(min(CHUNK, n - start)):
            found = []
            for row, positions, turned in block:
                p = positions[step]
                if p[0] == p[0]:
                    row = dict(row, p=p)
                    if turned and turned[step][0] == turned[step][0]:
                        row['q'] = turned[step]
                    found.append(row)
            yield found


class Look(NamedTuple):
    """One fresh start of the recognizer. sure and doubted hold (device, part)."""
    ended_s: float
    head: str      # the devices it took for the head, the feet and the waist, or ''
    feet: tuple
    waist: str
    tall: float    # from the lower foot to the head while standing, in metres
    sure: set      # parts that fit the proportions of a body
    doubted: set   # the rest: no evidence for a part, but evidence against another part of the same device


def looks(steps, bin_s):
    """Start again and again. Every part counts that a look gave to a device, however briefly."""
    from .live.worn import Worn

    steps = iter(steps)
    longest, settled = round(LOOK_S / bin_s), round(SETTLED_S / bin_s)
    found, begin, done = [], 0, False
    while not done:
        worn, given, names, since, seen, headset = Worn(), set(), {}, 0, [], False
        for at in range(longest):
            step = next(steps, None)
            if step is None:
                done = True
                break
            seen.append({row['serial']: row['p'] for row in step if row['role'] != 'controller'})
            headset = headset or any(row['role'] == 'hmd' for row in step)
            current = worn.update(at * bin_s, step)
            if current != names:
                names, since = dict(current), at
                given.update((device, name.lower()) for device, name in names.items())
            elif len(names) > 1 and at - since >= settled:
                break
        begin += len(seen)
        where = {name.lower(): device for device, name in names.items()}
        if len(where) < 2:
            continue
        fits, tall = fitting(where, seen)
        if not headset and 'waist' not in fits:
            fits.discard('head')  # Without a headset the highest tracker could be the one on the chest.
        sure = {(device, name) for device, name in given if name in fits}
        found.append(Look(begin * bin_s, where.get('head', ''), tuple(where.get(f'{side} foot', '') for side in SIDES),
                          where.get('waist', ''), tall, sure, given - sure))
    return found


def fitting(where, seen):
    """The parts of one look that fit a standing body, and its height. where: part -> device, seen: device -> position.

    The recognizer calls the two outermost trackers elbows. With an arm at the back, or with a tracker on one arm
    only, one of them can be the tracker on the waist or the chest. Parts of the upper body need the waist to
    measure from.
    """
    feet, legs = [where.get(f'{side} foot') for side in SIDES], {f'{side} {part}' for side in SIDES for part in ('foot', 'knee')}
    knees = {f'{side} knee' for side in SIDES} <= where.keys()
    if 'head' not in where or None in feet or 'waist' not in where and not knees:
        return set(), 0.
    rows = [step for step in seen if where['head'] in step and all(foot in step for foot in feet)]
    if not rows:
        return set(), 0.

    def column(device, axis=1):
        return np.array([step[device][axis] if device in step else np.nan for step in rows])

    low = np.minimum(*map(column, feet))
    tall = np.maximum(column(where['head']) - low, .01)
    upright = tall >= np.quantile(tall, .9) - .12

    def middle(values):
        values = values[upright & np.isfinite(values)]
        return float(np.median(values)) if len(values) else 0.

    def share(part):
        return middle((column(where[part]) - low) / tall)

    fits = (legs | {'head', 'waist'}) & where.keys()
    if 'waist' not in where:
        return fits, middle(tall)
    if 'chest' in where and share('chest') >= share('waist') + CHEST_ABOVE_WAIST:
        fits.add('chest')
    elbows = [f'{side} elbow' for side in SIDES]
    if where.keys() >= set(elbows):
        apart = [column(where[elbows[0]], axis) - column(where[elbows[1]], axis) for axis in range(3)]
        if (middle(np.sqrt(sum(d * d for d in apart)) / tall) >= ELBOWS_APART
                and min(map(share, elbows)) >= share('waist') + ELBOWS_ABOVE_WAIST):
            fits.update(elbows)
    return fits, middle(tall)


def planted(look, tracks, bin_s):
    """While the body moves, each foot stands still part of the time. A knee under a moving body hardly ever does.

    Without foot trackers the recognizer takes the knees for feet, and then every other height starts at a wrong floor.
    """
    head, *feet = (tracks.get(device) for device in (look.head, *look.feet))
    if head is None or any(foot is None for foot in feet):
        return False
    step = max(1, round(.3 / bin_s))

    def speed(track):
        return np.linalg.norm(track[step:] - track[:-step], axis=1) / (step * bin_s)

    body = speed(head)
    if look.waist:
        body = np.minimum(body, speed(tracks[look.waist]))
    low = np.fmin(*(foot[step:, 1] for foot in feet))
    tall = head[step:, 1] - low
    moving = (body > BODY_MOVES) & (tall >= look.tall - UPRIGHT)
    if look.waist:
        at = (tracks[look.waist][step:, 1] - low)[moving] / tall[moving]
        at = at[np.isfinite(at)]
        if not len(at) or not WAIST_AT[0] <= np.median(at) <= WAIST_AT[1]:
            return False
    for foot in feet:
        share = speed(foot)[moving] / body[moving]
        share = share[np.isfinite(share)]
        if len(share) * bin_s < ENOUGH_S or np.mean(share < STILL) < OFTEN:
            return False
    return True


def on_an_arm(device, part, head, hands, tracks, bin_s):
    """Whether this could be an arm: it keeps its distance to a controller while that hand moves. hands: side -> devices.

    An elbow held at the belly looks like the waist or the chest from its place alone. Without a moving controller for
    each hand the question stays open, and the answer is yes.
    """
    worn = np.linalg.norm(tracks[head] - tracks[device], axis=1) < WORN  # not on the desk or on the charger
    for side in SIDES:
        if not hands.get(side):
            return True
        for hand in hands[side]:
            from_head = np.linalg.norm(tracks[head] - tracks[hand], axis=1)
            near = worn & (from_head < REACH)
            if near.sum() * bin_s < NEAR_S:
                return True
            moves, changes = (np.ptp(np.quantile(apart[near], (.1, .9))) for apart in (
                from_head, np.linalg.norm(tracks[device] - tracks[hand], axis=1)))
            if moves < HAND_MOVES or changes < LOOSE[part] * moves:
                return True
    return False


def checked(found, tracks, hands, bin_s):
    """The same looks with every part doubted that the movement of the whole recording does not support."""
    stands, arms = {}, {}

    def torso(look, device, part):
        """Two elbows on both sides show what is between them. With fewer, an elbow could have taken the place."""
        if {f'{side} elbow' for side in SIDES} <= {part for _, part in look.sure}:
            return True
        key = device, part, look.head
        if key not in arms:
            arms[key] = on_an_arm(*key, hands, tracks, bin_s)
        return not arms[key]

    def supported(look):
        if not look.sure or look.waist and not torso(look, look.waist, 'waist'):
            return set()
        key = look.head, look.feet, look.waist, round(look.tall, 1)
        if key not in stands:
            stands[key] = planted(look, tracks, bin_s)
        return {(device, part) for device, part in look.sure
                if part not in LOOSE or torso(look, device, part)} if stands[key] else set()

    return [look._replace(sure=sure, doubted=look.doubted | look.sure - sure)
            for look in found for sure in [supported(look)]]


def agreed(found):
    """Device -> (part, looks) where the looks agree."""
    parts, owners, doubts = defaultdict(lambda: defaultdict(list)), defaultdict(set), defaultdict(Counter)
    for look in found:
        for device, part in look.sure:
            parts[device][part].append(look.ended_s)
            owners[part].add(device)
        for device, part in look.doubted:
            doubts[device][part] += 1
    facts = {}
    for device, names in parts.items():
        (part, times), *others = names.items()
        against = sum(count for other, count in doubts[device].items() if other != part)
        if (not others and len(owners[part]) == 1 and times[-1] - times[0] >= APART_S
                and len(times) >= MOST * (len(times) + against)):
            facts[device] = part, len(times)
    return facts


def recognize(info, a, static=()):
    """The parts this recording shows by itself: device -> its stored fact. static: devices that never moved."""
    tracks, bin_s = tracked(info, a), info['bin_s']
    # A controller says itself which hand it is for, also when it lies on the desk most of the time.
    static = {*static, *(device for device, meta in zip(info['devices'], info['metadata'])
                         if not _side(meta) and put_down(str(meta['class']).lower(), tracks[str(device).upper()], bin_s))}
    names = {str(device).upper(): device for device in info['devices']}
    hands = {side: [str(device).upper() for device, meta in zip(info['devices'], info['metadata'])
                    if device not in static and _side(meta) == side] for side in SIDES}
    found = agreed(checked(looks(packets(info, a, tracks, static), bin_s), tracks, hands, bin_s))
    facts = {names[device]: {'part': part, 'from': MOVEMENT, 'looks': count} for device, (part, count) in found.items()}
    enough = [np.isfinite(track[:, 0]).sum() * bin_s >= 5 for track in tracks.values()]
    says = defaultdict(list)
    for device, meta, long in zip(info['devices'], info['metadata'], enough):
        if device in static or not long:
            continue
        if str(meta['class']).lower() == 'hmd':
            says['head', HEADSET].append(device)
        elif side := _side(meta):
            says[f'{side} hand', CONTROLLER].append(device)
    for (part, source), devices in says.items():
        for device in devices:
            facts.pop(device, None)
        if len(devices) == 1:  # with a second pair or headset in the recording, only the player knows
            facts = {device: fact for device, fact in facts.items() if fact['part'] != part}
            facts[devices[0]] = {'part': part, 'from': source, 'looks': 0}
    return facts


def _same(part, other):
    """The player can say "foot" without a side. That agrees with "left foot"."""
    return part == other or part in other.split() or other in part.split()


def contradicted(confirmed, facts):
    """Whether what the player confirmed shows that a fact is wrong, for its own device or for another one."""
    if any(device in facts and not _same(part, facts[device]['part']) for device, part in confirmed.items()):
        return True
    moved = {device: fact['part'] for device, fact in facts.items() if fact['from'] == MOVEMENT and device not in confirmed}
    return any(any(_same(part, other) for other in moved.values())
               and sum(_same(part, other) for other in (*confirmed.values(), *moved.values())) > places(part)
               for part in confirmed.values())


def store(devices, facts):
    """Keep the facts with their rows, after the player's own confirmations. Those always win."""
    confirmed = {device: placement(row['confirmed_role']) for device, row in devices.items() if row.get('confirmed_role')}
    if contradicted(confirmed, facts):
        # The movement in this recording fooled the recognizer. The other names are guesses then too.
        facts = {device: fact for device, fact in facts.items() if fact['from'] != MOVEMENT}
    facts = {device: fact for device, fact in facts.items()
             if device not in confirmed and fact['part'] not in confirmed.values()}
    taken = {fact['part'] for fact in facts.values()}
    for device, row in devices.items():
        if fact := facts.get(device):
            row[FIELD], row['guess'] = fact, fact['part']
        elif device not in confirmed and row.get('guess') in taken:
            # Movement alone said the same part for another device, and only one of the two can be right.
            row['guess'] = next((part for part, _ in row.get('alternatives') or ()
                                 if part not in taken and part not in confirmed.values()), 'unknown')


def valid(value):
    """The stored fact, or nothing when a report was edited or damaged."""
    if (isinstance(value, dict) and isinstance(value.get('part'), str) and placement(value['part']) == value['part']
            and value['part'] != 'unknown' and value.get('from') in SOURCES
            and type(value.get('looks')) is int and 0 <= value['looks'] < 1e6):
        return {key: value[key] for key in ('part', 'from', 'looks')}
    return None


def part(row):
    """The body part that the recording showed by itself, or '' when this row holds a guess or a confirmation."""
    fact = valid(row.get(FIELD)) if isinstance(row, dict) and not row.get('confirmed_role') else None
    return fact['part'] if fact and fact['part'] == row.get('guess') else ''


def _rows(body):
    devices = body.get('devices') if isinstance(body, dict) else None
    return {device: row for device, row in devices.items() if isinstance(row, dict)} if isinstance(devices, dict) else {}


def _kind(row):
    return str(row.get('hardware_class') or '').lower()


def owners(body):
    """Device -> 'Your left foot' for every part that is a fact: confirmed by the player or shown by the recording."""
    rows = _rows(body)
    facts = {device: placement(row.get('confirmed_role')) if row.get('confirmed_role') else part(row)
             for device, row in rows.items()}
    return {device: 'Your headset' if _kind(rows[device]) == 'hmd' else f'Your {name}'
            for device, name in facts.items() if name and name != 'unknown'}


def unit(body, device):
    """The device itself as the start of a sentence: 'Your left foot tracker', 'Your right controller', or its ID while
    the part is a guess."""
    who, kind = owners(body).get(device), _kind(_rows(body).get(device, {}))
    if not who or kind == 'hmd':
        return who or device
    return who.removesuffix(' hand') + ' controller' if kind == 'controller' else f'{who} tracker'


def inside(body):
    """device -> how to name it inside a sentence: 'your left foot tracker', or its ID while the part is a guess."""
    return lambda device: unit(body, device).replace('Your', 'your', 1)


def label(row):
    """The placement column for a part that the recording shows by itself, or nothing."""
    name = part(row)
    return f'{name.capitalize()}, {FROM[row[FIELD]["from"]]}' if name else ''


def possibly(role, device='', *, inside=False):
    """A guess is named in one way everywhere: Possibly your left foot (LHR-ABCDEF01). inside: a sentence."""
    return f"{'possibly' if inside else 'Possibly'} your {role}" + (f' ({device})' if device else '')


def legend(body):
    """What a placement without "Possibly" means, when the list has both kinds."""
    rows = _rows(body).values()
    if not any(map(part, rows)) or not any(placement(row.get('guess')) != 'unknown' and not row.get('confirmed_role')
                                           and not part(row) for row in rows if isinstance(row, dict)):
        return ''
    return LEGEND + ('' if body.get('anonymized') else ' You can still correct it.')


def source(body, device):
    """One sentence that says where the shown part comes from. Nothing for a guess or a confirmation."""
    row = _rows(body).get(device)
    if not part(row):
        return ''
    # An anonymized copy goes to somebody else, who cannot correct it.
    return SAYS[row[FIELD]['from']] + ('' if body.get('anonymized') else ' ' + CORRECT)
