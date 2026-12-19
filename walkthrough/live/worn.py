"""Recognize a standing set in the driver's Y-up room. Keep poses private."""
from collections import Counter, deque
import math

from .feed import HANDS, body_name, vector
from .legs import RIGHT, UP, cross, dot, mix, project, rotate, sub, unit

STEP = .1
WINDOW = 10.
FIRST, CHANGE = 16, 32  # agreeing observations, at most ten per second


def level(v):
    return project(v, UP)


def distance(a, b):
    return math.hypot(a[0]-b[0], a[2]-b[2])


def tracked(d):
    return (d.get("valid") and d.get("enabled", True) and d.get("connected", True)
            and d.get("state") not in ("lost", "disconnected", "acquiring", "uninitialized", "coasting")
            and d.get("result") != "out of range" and vector(d.get("p"), 3))


def controller_hands(devices, previous):
    """Prefer a tracked incumbent. Conflicting live positions give no side cue."""
    choices = {}
    conflict = False
    for d in devices:
        if d.get("role") != "controller" or not d.get("enabled", True):
            continue
        hand = body_name(d.get("hand"))
        if hand not in HANDS:
            continue
        key, point = d["serial"].upper(), tracked(d)
        rank = (not point, previous.get(key) != hand, key)
        if hand in choices:
            best, other = choices[hand]
            if point and other and math.dist(point, other) > .12:
                conflict = True
            if best <= rank:
                continue
        choices[hand] = rank, point
    return {rank[2]: hand for hand, (rank, _) in choices.items()}, conflict


def right_axis(axis, centre, origin, hands, rotation):
    """Return the lateral axis and whether a second cue supports its sign."""
    forward = dot(sub(origin, centre), cross(UP, axis))
    offsets = {k: dot(axis, sub(v, centre)) for k, v in hands.items()
               if distance(v, centre) < 1.1}
    a, b = (offsets.get(k, 0) for k in HANDS)
    spread = a*b < 0 and min(abs(a), abs(b)) >= .08 and abs(b-a) >= .4
    single = len(offsets) == 1 and abs(b-a) >= .32 and abs(forward) >= .1 and (b-a)*forward > 0
    if rotation:
        # Only a headset or a caller-supplied reference has a known mount.
        sign = dot(axis, rotate(unit(rotation), RIGHT))
        if abs(sign) < .5 or ((spread or single) and sign*(b-a) < 0):
            return None, False
    else:
        # Even a wide pair can be crossed or lying on a table. A lone
        # controller needs more reach and a larger forward displacement.
        sign = b-a
        if not single and not (spread and sign*forward > 0 and abs(forward) >= .04):
            return None, False
    right = axis if sign > 0 else tuple(-x for x in axis)
    return right, spread or (sign*forward > 0 and abs(forward) >= .04)


def assign(height, across):
    """Use paired heights and lateral separation, never the order of devices."""
    names = {}

    def pair(keys, part):
        a, b = sorted(keys, key=across.get)
        names[a], names[b] = "Left " + part, "Right " + part

    feet = [k for k in height if height[k] < .17]
    knees = [k for k in height if .17 <= height[k] < .42]
    pair(feet, "foot")
    if len(knees) == 2:
        pair(knees, "knee")
    upper = [k for k in height if .42 <= height[k] < .9]
    if len(upper) > 4:
        return names
    # Reserve a wide pair of arms before considering a low elbow for the
    # belt. An off-centre hip mount needs arms on both sides to support it.
    reach = .18
    if len(upper) >= 2:
        a, b = min(upper, key=across.get), max(upper, key=across.get)
        if across[a] < -.07 and across[b] > .07 and across[b]-across[a] > .3:
            pair((a, b), "elbow")
            upper.remove(a)
            upper.remove(b)
            reach = .34
    belt = [k for k in upper if .48 < height[k] < .67 and abs(across[k]) < reach]
    if len(belt) == 1:
        key = belt[0]
        names[key] = "Waist"
        upper.remove(key)
    if len(upper) == 1:
        key = upper[0]
        if .65 < height[key] < .87 and abs(across[key]) < .18:
            names[key] = "Chest"
    return names


def floor_candidates(poses):
    """Only a low marker with a possible head nearby can be a foot."""
    points = [p for p in poses.values() if any(
        1.25 < q[1]-p[1] < 2.25 and distance(p, q) < .8 for q in poses.values())]
    floor = min((p[1] for p in points), default=0)
    return [p for p in points if p[1]-floor <= .12]


def competing_stances(poses, feet):
    # Kneeling can put all four leg markers on the floor under one head.
    if len(feet) < 4:
        return False
    tops = [p for p in poses.values() if sum(
        1.25 < p[1]-f[1] < 2.25 and distance(p, f) < .8 for f in feet) >= 2]
    return any(distance(a, b) > .6 for a in tops for b in tops)


def standing(poses, feet, fixed, hints, known):
    """Look up from a single pair of level feet."""
    if len(feet) != 2 or not .10 < distance(*feet) < .75:
        return
    low, other = sorted(feet, key=lambda p: p[1])
    centre = mix(low, other, .5)
    near = {k: p for k, p in poses.items() if distance(p, centre) < .75}
    head = fixed
    if not head:
        top = max(p[1] for p in near.values())
        high = [k for k, p in near.items() if top-p[1] < .28]
        if len(high) > 1:
            if any(top-near[k][1] >= .04 for k in high):
                return
            high = [k for k in high if k in hints]
        if len(high) != 1:
            return
        head = high[0]
    origin = poses[head]
    tall = origin[1]-low[1]+.1
    if not 1.35 < tall < 2.35 or distance(origin, centre) > .42:
        return
    height = {k: 1+(p[1]-origin[1])/tall for k, p in near.items() if k != head}
    # A raised arm may leave another plausible head above chest height.
    if head != known and any(.82 < h < .97 and distance(near[k], centre) < .42
                             for k, h in height.items()):
        return
    knees = [near[k] for k, h in height.items() if .17 <= h < .42]
    if sum(h < .17 for h in height.values()) != 2 or len(knees) > 2:
        return
    legs_only = len(knees) == 2 and len(height) == 4
    if not fixed and not legs_only and not any(.48 < h < .67 for h in height.values()):
        return
    axis = unit(level(sub(other, low)))
    if len(knees) == 2:
        if not .1 < distance(*knees) < .65:
            return
        line = unit(level(sub(*knees)))
        if abs(dot(axis, line)) < .7:
            return
        axis, centre = line, mix(*knees, .5)
    return head, height, axis, centre, distance(low, other)/tall


def moved(window, key):
    # Compare disjoint pairs so one bad reading on a fixed mount cannot
    # account for both displacements.
    points = [poses[key] for _, _, poses, _ in window if key in poses]
    half = len(points)//2
    return sum(math.dist(a, b) > .02 for a, b in zip(points[:half], points[-half:])) >= 2


def reversed_sides(paired, vote):
    shared = paired.keys() & vote.keys()
    return bool(shared) and all(paired[k].split()[0] != vote[k].split()[0] for k in shared)


def merge(current, changes):
    """Keep independent swaps. A missing device still owns its part."""
    while changes:
        reserved = {v for k, v in current.items() if k not in changes}
        safe = {k: v for k, v in changes.items() if v not in reserved
                and (k not in current or current[k] in changes.values())}
        if safe == changes:
            return current | safe
        changes = safe
    return current


class Worn:
    def __init__(self, mapping=None):
        self.mapping = mapping or {}
        self.clear_samples()
        self.head = self.fixed = None
        self.seen = -math.inf
        self.names = {}

    def clear_samples(self):
        self.samples = deque(maxlen=100)
        self.next = -math.inf

    def update(self, t, devices, head=None, selection=None):
        """Return settled assignments. A caller providing head already owns its label."""
        if math.isfinite(self.next) and (t < self.next - 2*STEP or t > self.next + WINDOW):
            self.__init__(self.mapping)
        # Headset arrival and loss take priority even between samples.
        hmd = next((d["serial"].upper() for d in devices[:64]
                    if str(d.get("role")).lower() == "hmd" and tracked(d)), None)
        fixed = hmd or head
        if fixed != self.fixed:
            self.fixed = self.head = fixed
            self.names = {k: v for k, v in self.names.items() if v != "Head" and k != fixed}
            if hmd and not head:
                self.names[hmd] = "Head"
            self.samples.clear()
        elif t+1e-9 < self.next:
            return self.names
        self.next = t + STEP
        controllers, conflict = selection or controller_hands(devices[:64], {})
        poses, hands, hints = {}, {}, set()
        rotation = None
        for d in devices[:64]:
            role = str(d.get("role")).lower()
            p = tracked(d)
            if role == "base" or not p:
                continue
            k = d["serial"].upper()
            name = controllers.get(k) if role == "controller" else body_name(role) or self.mapping.get(k)
            if name in HANDS:
                if not conflict and (role == "controller" or name not in hands):
                    hands[name] = p
            elif role != "controller":
                poses[k] = p
                if name == "Head":
                    hints.add(k)
                if k == fixed:
                    rotation = vector(d.get("q"), 4)
        if self.head in poses:
            self.seen = t
        elif self.head and not fixed and t-self.seen > WINDOW:
            self.head, self.names = None, {}
            self.samples.clear()
        if fixed and fixed not in poses:
            return self.names
        feet = floor_candidates(poses)
        if competing_stances(poses, feet):
            # Competing stances cannot safely share a set of controllers.
            self.samples.clear()
            self.head = fixed
            self.names = {hmd: "Head"} if hmd and not head else {}
            return self.names
        sample = standing(poses, feet, fixed, hints, self.head)
        if not sample:
            return self.names
        key, height, axis, centre, stance = sample
        if not fixed and key != self.head and (
                (key in self.names and self.head not in poses) or height.get(self.head, 0) > .75):
            return self.names
        origin = poses[key]
        if rotation and not .95 < math.hypot(*rotation) < 1.05:
            rotation = None
        right, supported = right_axis(axis, centre, origin, hands, rotation)
        found = {}
        if right and stance >= .12:
            found = assign(height, {k: dot(sub(poses[k], centre), right) for k in height})
        self.observe(t, key, poses, found, supported)
        return self.names

    def observe(self, t, key, poses, found, supported):
        paired = {k: v for k, v in self.names.items() if " " in v}
        reversal = reversed_sides(paired, found)
        if reversal and not supported:
            return  # Looking back can reverse every visible pair.
        window = self.samples
        if window and window[-1][1] != key:
            window.clear()
        while window and t-window[0][0] > WINDOW:
            window.popleft()
        window.append((t, key, poses, tuple(found.items())))
        if len(window) < FIRST:
            return
        if not self.fixed and key != self.head:
            # A nearby fixed camera can have a plausible standing height.
            if not moved(window, key) or (self.head and len(window) < CHANGE):
                return
            self.head, self.names, self.seen = key, {key: "Head"}, t
        if not found or all(self.names.get(k) == v for k, v in found.items()):
            return
        votes = [names for _, _, _, names in window if names]
        if reversal:
            # Consensus concerns the sign, even if a limb comes and goes.
            if len(votes) >= CHANGE and all(reversed_sides(paired, dict(v)) for v in votes[-CHANGE:]):
                self.names = {k: v for k, v in self.names.items() if k not in paired}
                window.clear()
            return
        counts = Counter(item for vote in votes for item in vote)
        changes = {k: v for k, v in found.items()
                   if counts[k, v] >= max(.7*len(votes), CHANGE if k in self.names else FIRST)
                   and (v != "Waist" or moved(window, k))}
        self.names = merge(self.names, changes)
