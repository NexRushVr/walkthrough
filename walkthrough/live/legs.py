"""Standing estimate and continuous soft two-link knees. Metres, Y up."""
from collections import deque
import json
import math
from statistics import mean

from . import settings

UP = (0, 1, 0)
RIGHT = (1, 0, 0)
SIDES = (("Left", -1), ("Right", 1))
FEET = ("Left foot", "Right foot")
FOOT_HEIGHT = .065
STILL_SPEED = .15  # m/s after smoothing, with margin for 5 mm jitter on both axes
CALIBRATION_VERSION = 1
REQUIRED = ["Head", "Waist"]+[s+" "+k for s, _ in SIDES for k in ("knee", "foot")]


def add(a, b, k=1):
    return tuple(x+k*y for x, y in zip(a, b))


def sub(a, b):
    return add(a, b, -1)


def mix(a, b, f):
    return tuple(x+(y-x)*f for x, y in zip(a, b))


def dot(a, b):
    return sum(x*y for x, y in zip(a, b))


def unit(a, default=RIGHT):
    d = math.hypot(*a)
    return tuple(x/d for x in a) if d > 1e-6 else default


def cross(a, b):
    x, y, z = a
    u, v, w = b
    return y*w-z*v, z*u-x*w, x*v-y*u


def project(a, axis):
    return add(a, axis, -dot(a, axis))


def rotate(q, v, inverse=False):
    w, x, y, z = q
    r = (x, y, z)
    u = cross(r, v)
    return add(add(v, u, -2*w if inverse else 2*w), cross(r, u), 2)


def clamp(x, a, b):
    return min(b, max(x, a))


def same_layout(saved, current):
    """Match anonymous mounts independent of packet order and quaternion sign."""
    if saved is None or len(saved) != len(current):
        return False
    remaining = list(current)
    for p, q in saved:
        for i, (other, rotation) in enumerate(remaining):
            if math.dist(p, other) > .06 or (q is None) != (rotation is None):
                continue
            if q and abs(dot(unit(q), unit(rotation))) < math.cos(math.radians(6)/2):
                continue
            remaining.pop(i)
            break
        else:
            return False
    return True


def standing(p):
    if not all(k in p for k in REQUIRED):
        return False
    def span(part):
        return project(sub(p["Right "+part], p["Left "+part]), UP)
    knees, feet = span("knee"), span("foot")
    if not (.105 < math.hypot(*knees) < .65 and .10 < math.hypot(*feet) < .78):
        return False
    if dot(unit(knees), unit(feet)) < .6:
        return False
    if "Left elbow" in p and "Right elbow" in p and dot(span("elbow"), unit(knees)) < .08:
        return False
    if abs(p["Left foot"][1]-p["Right foot"][1]) > .035:
        return False
    floor, h, _, _, legs = geometry(p)
    belt = p["Waist"][1]-floor
    if not 1.15 < h < 2.45 or not .53*h < belt < .63*h:
        return False
    if math.hypot(*project(sub(p["Head"], p["Waist"]), UP)) > .24*h:
        return False
    for root, knee, ankle in legs.values():
        thigh, shin = sub(root, knee), sub(knee, ankle)
        reach = math.hypot(*thigh)+math.hypot(*shin)
        if not .46*h < reach < .58*h or min(thigh[1], shin[1]) < .17*h:
            return False
        # A low belt can shorten the estimated thigh, but should not also
        # compress the shin as lifting the feet onto a support would.
        if belt < .55*h and (thigh[1] < .20*h or shin[1] < .23*h):
            return False
        if (root[1]-ankle[1] < .96*reach or
                dot(unit(thigh), unit(shin)) < math.cos(math.radians(23))):
            return False
    return True


def same_legs(cal, current, tolerance):
    return all(abs(cal[s+" knee"][k]-current[s+" knee"][k]) < tolerance
               for s, _ in SIDES for k in ("thigh", "shin"))


def supports_cache(cal, state):
    if not same_layout(cal.get("layout"), state.layout):
        return False
    p = {k: m.p for k, m in state.marks.items() if not m.coast}
    if not standing(p):
        return False
    if any(abs(p[k][1]-FOOT_HEIGHT-cal["floor"]) > .045 for k in FEET):
        return False
    current = fit(p, state.marks, state.layout)
    if dot(cal["Waist"]["right"], current["Waist"]["right"]) < .94:
        return False
    # Similar leg lengths alone don't verify the strap axes. A swap can
    # leave a valid floor with the foot or knee offset pointing backwards.
    def offset(row, part):
        # Hip centring follows the knees as weight shifts between feet.
        if part == "Waist":
            return project(row["offset"], unit(row["right"]))
        return row["offset"]
    if any(math.dist(offset(cal[k], k), offset(current[k], k)) > .04 for k in REQUIRED if k != "Head"):
        return False
    return same_legs(cal, current, .05)


def smoothed_speed(points, span):
    """Mean speed of a 100 ms moving average over a steady-pose window."""
    # Consecutive means differ by (incoming - outgoing) / count. At 20
    # and 60 Hz even a full 10 mm jitter swing contributes at most 0.10 m/s.
    dt = span/(len(points)-1)
    count = max(1, round(.10/dt))
    travel = sum(map(math.dist, points, points[count:]))/count
    return travel/((len(points)-count)*dt)


class Stand:
    def __init__(self, reference=None):
        self.samples = []
        self.reference = reference
        self.contact = deque(maxlen=128)
        self.lows = deque(maxlen=1024)

    def observe_floor(self, t, p):
        # Keep evidence from either foot even when another tracker prevents
        # standing. Use the upper envelope over 250 ms to reject brief dips.
        if self.contact and t <= self.contact[-1][0]:
            self.contact.clear()
            self.lows.clear()
        while self.contact and t-self.contact[0][0] > .25:
            self.contact.popleft()
        while self.lows and t-self.lows[0][0] > 3:
            self.lows.popleft()
        feet = [p[k][1] for k in FEET if k in p]
        if feet:
            self.contact.append((t, min(feet)-FOOT_HEIGHT))
            # A dip on the very first packet has no preceding contact to
            # filter it. Require support before retaining a three-second low.
            if t-self.contact[0][0] >= .125:
                self.lows.append((t, max(y for _, y in self.contact)))

    def observe(self, state):
        p = {k: m.p for k, m in state.marks.items() if not m.coast}
        self.observe_floor(state.t, p)
        window = self.samples
        if not standing(p):
            window.clear()
            return
        if window and (not 0 < state.t-window[-1].t <= .13 or
                       not same_layout(window[0].layout, state.layout)):
            window.clear()
        window.append(state)
        while len(window) > 1 and state.t-window[1].t >= .50:
            window.pop(0)
        span = state.t-window[0].t
        if len(window) < 8 or span < .50:
            return
        speed = 0
        for k in REQUIRED:
            points = [s.marks[k].p for s in window]
            center = tuple(map(mean, zip(*points)))
            if max(math.dist(x, center) for x in points) > .075:
                return
            speed += smoothed_speed(points, span)
        if speed/len(REQUIRED) > STILL_SPEED:
            return
        mid = window[len(window)//2].marks
        pos = {k: tuple(map(mean, zip(*(s.marks[k].p for s in window))))
               for k in mid if all(k in s.marks for s in window)}
        # Both mounts must remain on the same plane throughout the window.
        plane = (pos["Left foot"][1]+pos["Right foot"][1])/2
        if any(abs(s.marks[side+" foot"].p[1]-plane) > .026
               for s in window for side, _ in SIDES):
            return
        if not standing(pos):
            return
        candidate = fit(pos, mid, state.layout)
        floor = candidate["floor"]
        if self.lows and floor > min(y for _, y in self.lows)+.045:
            return
        old = self.reference
        if old and floor > old["floor"]:
            if floor-old["floor"] <= .045:
                # Do not ratchet the floor upwards on small repeated refits.
                candidate["floor"] = old["floor"]
            elif (not same_legs(old, candidate, .035) or
                  abs(old["height"]-candidate["height"]) > .04):
                # A translated room moves the head and knees with the feet.
                return
        self.reference = candidate
        return candidate


def geometry(p):
    floor = (p["Left foot"][1]+p["Right foot"][1])/2-FOOT_HEIGHT
    h = p["Head"][1]-floor+.025
    span = project(sub(p["Right knee"], p["Left knee"]), UP)
    right = unit(span)
    if "Right elbow" in p and "Left elbow" in p:
        arms = project(sub(p["Right elbow"], p["Left elbow"]), UP)
        right = unit(mix(right, unit(arms), .55))
    forward = cross(UP, right)
    width = clamp(.73*math.hypot(*span), .127*h, .176*h)
    center = mix(p["Left knee"], p["Right knee"], .5)
    hip = add(p["Waist"], right, dot(sub(center, p["Waist"]), right))
    hip = add(add(hip, UP, -.028*h), forward, -.025*h)
    legs = {}
    for side, sign in SIDES:
        root = add(hip, right, sign*width/2)
        knee = add(add(p[side+" knee"], right, -sign*.024*h), UP, .027*h)
        ankle = add(add(p[side+" foot"], forward, -.027*h), UP, .022*h)
        legs[side] = root, knee, ankle
    return floor, h, right, (hip, width), legs


def fit(p, marks, layout=()):
    floor, h, right, (hip, width), legs = geometry(p)
    def local(k, vector):
        return rotate(marks[k].q, vector, True)
    cal = {"schema_version": CALIBRATION_VERSION, "floor": floor, "height": h, "layout": layout,
           "Waist": {"width": width, "right": local("Waist", right),
                     "offset": local("Waist", sub(hip, p["Waist"]))}}
    for side, (root, knee, ankle) in legs.items():
        k, f = side+" knee", side+" foot"
        thigh = clamp(.65*math.dist(root, knee)+.35*.245*h, .21*h, .285*h)
        shin = clamp(.65*math.dist(knee, ankle)+.35*.24*h, .2*h, .27*h)
        reach = max(1, (math.dist(root, ankle)+.006)/(thigh+shin))
        cal[k] = {"thigh": thigh*reach, "shin": shin*reach, "offset": local(k, sub(knee, p[k]))}
        cal[f] = {"offset": local(f, sub(ankle, p[f]))}
    return cal


def save(cal, folder=None):
    # A single verified stand is enough. Never archive a history of room layouts.
    folder = folder or settings.folder()
    folder.mkdir(parents=True, exist_ok=True)
    data = json.dumps(cal, allow_nan=False)
    (folder / "calibration.json").write_text(data, encoding="ascii")


def load(folder=None):
    try:
        path = (folder or settings.folder()) / "calibration.json"
        if path.is_symlink():
            return
        data = json.loads(path.read_text("ascii"))
        # An earlier fit may contain a provisional low even if its geometry
        # looks valid. Require a fresh stand instead of migrating that floor.
        version = data["schema_version"]
        if type(version) is not int or version != CALIBRATION_VERSION:
            return
        def check(x, lo, hi):
            if type(x) not in (int, float) or not lo <= x <= hi:
                raise ValueError()
            return x
        def vec(v, n=3, limit=1.1):
            if not isinstance(v, list) or len(v) != n:
                raise ValueError()
            return tuple(check(i, -limit, limit) for i in v)
        w = data["Waist"]
        if not isinstance(data["layout"], list) or len(data["layout"]) > 32:
            return
        result = {"schema_version": version, "floor": check(data["floor"], -100, 100),
                  "height": check(data["height"], 1.15, 2.45),
                  "layout": tuple((vec(p, 3, 100), vec(q, 4) if q is not None else None)
                                  for p, q in data["layout"]),
                  "Waist": {"width": check(w["width"], .09, .55),
                            "right": vec(w["right"]), "offset": vec(w["offset"])}}
        for side, _ in SIDES:
            k, f = side+" knee", side+" foot"
            result[k] = {key: check(data[k][key], .15, .9) for key in ("thigh", "shin")}
            result[k]["offset"] = vec(data[k]["offset"])
            result[f] = {"offset": vec(data[f]["offset"])}
        return result
    except (ValueError, OSError, KeyError, TypeError, RecursionError):
        return None


class Bend:
    """Parallel transport near extension. Soft reach avoids a square-root cusp."""
    def __init__(self):
        self.direction = None
        self.height = None

    def solve(self, root, tip, pole, a, b, forward, dt):
        axis = unit(sub(tip, root), (0, -1, 0))
        d = max(.001, math.dist(tip, root))
        fallback = unit(cross(axis, RIGHT if abs(axis[0]) < .9 else UP))
        front = unit(project(forward, axis), fallback)
        prev = unit(project(self.direction, axis), front) if self.direction else front
        hint = project(sub(pole, root), axis)
        radius = math.hypot(*hint)
        # Never choose a new plane from a collapsed or inverted bend hint.
        trust = clamp((radius-.025)/.105, 0, 1)
        if dot(hint, front) <= 0:
            trust = 0
        if dot(prev, front) < 0:
            prev = unit(project(prev, front), front)
        if d > .94*(a+b):
            trust *= clamp((a+b-d)/(.06*(a+b)), 0, 1)
        target = unit(mix(front, unit(hint, prev), trust), prev)
        angle = math.atan2(dot(axis, cross(prev, target)), dot(prev, target))
        turn = clamp(angle*(1-math.exp(-dt*(5+22*trust))), -dt*10, dt*10)
        if self.direction is None:
            turn = angle
        side = cross(axis, prev)
        self.direction = unit(add(tuple(v*math.cos(turn) for v in prev), side, math.sin(turn)))
        if dot(self.direction, front) < 0:
            self.direction = front
        # Permit a few percent of stretch and blend with the measured pole.
        along = clamp((d*d+a*a-b*b)/(2*d), .15*d, .85*d)
        along = .76*along+.24*clamp(dot(sub(pole, root), axis), .1*d, .9*d)
        sq = a*a-((d*d+a*a-b*b)/(2*d))**2
        bend = math.sqrt(.031**2 + .5*(sq+math.hypot(sq, .009)))
        height = .52*bend+.48*clamp(dot(self.direction, hint), .032, .53)
        if self.height is not None:
            height = self.height+clamp((height-self.height)*(1-math.exp(-dt*48)), -2.8*dt, 2.8*dt)
        self.height = height
        return add(add(root, axis, along), self.direction, height)
