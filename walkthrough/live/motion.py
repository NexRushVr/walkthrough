"""Smooth live poses and recover from tracking gaps."""
from collections import deque
from dataclasses import dataclass
import math
from statistics import mean
import sys

from .legs import (Stand, Bend, SIDES, UP, RIGHT, FEET, REQUIRED, FOOT_HEIGHT, STILL_SPEED,
                   save, dot, mix, rotate, cross, add, sub, unit, clamp, same_layout,
                   supports_cache, smoothed_speed)

DELAYS = {"balanced": .026, "smooth": .050, "fast": 0.}


@dataclass
class Sample:
    t: float
    p: tuple
    v: tuple
    q: tuple
    coast: bool


@dataclass
class Return:
    anchor: tuple | None
    visibility: float
    start: float | None = None
    duration: float = .24


@dataclass
class Pose:
    state: object
    points: dict
    rotations: dict
    joints: dict
    floor: float
    calibrated: bool
    elapsed: float
    recovery: dict
    placement_help: bool = False

    @property
    def missing(self):
        marks = self.state.marks
        return [k for k in REQUIRED if k not in marks or marks[k].coast]


class PlacementTimer:
    """Time still tracking for guidance, independent of stand and layout checks."""
    def __init__(self):
        self.samples = deque()
        self.still_since = None

    def observe(self, state):
        window = self.samples
        tracked = all(k in state.marks and not state.marks[k].coast for k in REQUIRED)
        if not tracked or (window and not 0 < state.t-window[-1].t <= .13):
            window.clear()
            self.still_since = None
        if not tracked:
            return
        window.append(state)
        while len(window) > 1 and state.t-window[1].t >= .50:
            window.popleft()
        span = state.t-window[0].t
        if span < .50:
            return
        for k in REQUIRED:
            points = [s.marks[k].p for s in window]
            center = tuple(map(mean, zip(*points)))
            if (max(math.dist(x, center) for x in points) > .075 or
                    smoothed_speed(points, span) > STILL_SPEED):
                self.still_since = None
                return
        if self.still_since is None:
            self.still_since = window[0].t


def blend_rotation(a, b, f):
    return unit(mix(a, b if dot(a, b) >= 0 else tuple(-x for x in b), f))


def filter_mark(t, m, old):
    p, v = m.p, (0, 0, 0)
    if old and .005 < t-old.t < .20 and math.dist(p, old.p) < .5 and not m.coast:
        dt = t-old.t
        tau = .033/(1+.55*math.dist(p, old.p)/dt)
        p = mix(old.p, p, 1-math.exp(-dt/tau))
        v = tuple((x-y)/dt for x, y in zip(p, old.p))
        scale = max(1, math.hypot(*v)/3.5)
        v = tuple(x/scale for x in v)
    return Sample(t, p, v, unit(m.q), m.coast)


def evaluate(history, t):
    newest = history[-1]
    for a, b in zip(history, list(history)[1:]):
        if t <= b.t:
            f = clamp((t-a.t)/(b.t-a.t), 0, 1)
            return mix(a.p, b.p, f), blend_rotation(a.q, b.q, f)
    return add(newest.p, newest.v, clamp(t-newest.t, 0, .045)), newest.q


def blend_fit(old, new, f):
    def blend(a, b):
        return mix(a, b, f) if isinstance(a, tuple) else a+(b-a)*f
    cal = dict(new, floor=blend(old["floor"], new["floor"]))
    for name, row in new.items():
        if isinstance(row, dict):
            cal[name] = {k: blend(old[name][k], value) for k, value in row.items()}
    return cal


class FootContacts:
    """One window of live feet for both grid recovery and floor changes."""
    def __init__(self):
        self.samples = deque(maxlen=256)
        self.low = self.target = None
        self.dt = 0

    def observe(self, state):
        feet = [state.marks[k].p for k in FEET if k in state.marks and not state.marks[k].coast]
        self.low = min((p[1]-FOOT_HEIGHT for p in feet), default=None)
        self.target = None
        window = self.samples
        if len(feet) != 2:
            window.clear()
            return
        if window:
            self.dt = state.t-window[-1][0]
            # A 25 mm envelope allows mount jitter and slight sway. A step,
            # slide or packet gap starts a new observation window.
            drift = max(map(math.dist, feet, window[0][1:]))
            if not 0 < self.dt <= .13 or drift > .025:
                window.clear()
        window.append((state.t, *feet))
        while state.t-window[0][0] > .50:
            window.popleft()
        span = state.t-window[0][0]
        if len(window) < 5 or span < .25:
            return
        _, left, right = zip(*window)
        if max(smoothed_speed(left, span), smoothed_speed(right, span)) <= STILL_SPEED:
            lows = sorted(min(a[1], b[1])-FOOT_HEIGHT for a, b in zip(left, right))
            self.target = lows[len(lows)//5]

    def shifted(self, floor):
        return self.target is not None and all(
            abs(a[1]-b[1]) <= .035 and abs((a[1]+b[1])/2-FOOT_HEIGHT-floor) > .055
            for _, a, b in self.samples)

    def display(self, floor, reference):
        if self.low is None:
            return floor
        ceiling = min(reference["floor"], self.low) if reference else self.low
        if floor is None or ceiling <= floor:
            return ceiling
        if self.target is not None:
            floor += clamp(min(ceiling, self.target)-floor, 0, .12*self.dt)
        return floor


class Motion:
    def __init__(self, mode="balanced", cached=None, persist=False):
        self.delay = self.target_delay = DELAYS[mode]
        self.persist = persist
        self.cal, self.cached = None, cached
        # Only a verified stand can replace this fit. The active cal also
        # carries the live grid height, which may be provisionally lower.
        self.reference = cached
        self.reset()

    def reset(self):
        self.history = {}
        self.returning = {}
        self.last_mark = {}
        self.joint_offsets = {}
        self.fade = None
        self.state = self.last_draw = self.origin = self.floor = None
        self.contacts = FootContacts()
        self.offset = None
        if self.cal:
            self.cached = self.reference
        self.redo(keep=True)

    def redo(self, keep=False):
        if not keep:
            self.cached = None
        self.cal = self.layout_changed = None
        self.stand = Stand(self.reference)
        self.placement = PlacementTimer()
        self.bends = {s: Bend() for s, _ in SIDES}
        self.cal_time = self.previous_cal = None

    def clear_room(self):
        """Forget the saved floor and all samples from before the request."""
        self.cal = self.cached = self.reference = None
        self.reset()

    def changed_room(self, state):
        if same_layout(self.cal["layout"], state.layout):
            self.layout_changed = None
            return False
        if not self.layout_changed or not same_layout(self.layout_changed[1], state.layout):
            self.layout_changed = state.t, state.layout
            return False
        return state.t-self.layout_changed[0] >= .25

    def relabel(self, state):
        if self.state and state and self.state.names != state.names:
            rename = {a: b for a, b in zip(self.state.names, state.names) if a != b}
            if rename:
                # Preserve the filtered sample, velocity and recovery of each
                # physical marker. Never interpolate between two devices.
                def relabel(data):
                    return {rename.get(k, k): v for k, v in data.items()}
                self.history = relabel(self.history)
                self.returning = relabel(self.returning)
                self.last_mark = relabel(self.last_mark)
                if any(k in REQUIRED for k in (*rename, *rename.values())):
                    # Only the displayed displacement follows each marker.
                    # A fit must pass validation under the new names first.
                    if "Waist" in rename:
                        for side, _ in SIDES:
                            self.joint_offsets.pop(side+" hip", None)
                    self.joint_offsets = relabel(self.joint_offsets)
                    self.fade = state.t, self.joint_offsets
                    if self.cal:
                        self.cached = self.reference
                    self.reference = self.floor = None
                    self.contacts = FootContacts()
                    self.redo(keep=True)
        self.state = state

    def push(self, state):
        # The reset packet itself can fall out of the bounded input queue.
        if not state or state.reset or (self.state and self.state.generation != state.generation):
            self.reset()
        if not state:
            return
        self.relabel(state)
        if self.cached and supports_cache(self.cached, state):
            self.cal = self.reference = self.stand.reference = self.cached
            self.cached = None
        if self.cal and self.changed_room(state):
            # Stop using a stale fit, but keep it available for revalidation
            # if a complete packet restores the original station geometry.
            self.cached = self.reference
            self.redo(keep=True)
            self.history.clear()
            self.returning.clear()
            self.last_mark.clear()
            self.floor = None
            self.contacts = FootContacts()
        self.contacts.observe(state)
        if self.cal and self.contacts.shifted(self.reference["floor"]):
            self.redo()
        if self.origin is None:
            self.origin = state.t
        # Driver and receiver may use different monotonic clock origins.
        delta = state.rx-state.t
        self.offset = 0 if 0 <= delta < .2 else min(delta, self.offset if self.offset is not None else delta)
        for key in (self.history.keys()-state.marks.keys()) | set(state.lost):
            self.history.pop(key, None)
            self.returning[key] = Return(self.last_mark.get(key), 0.)
        for key, m in state.marks.items():
            history = self.history.setdefault(key, deque(maxlen=5))
            if m.coast:
                # Both held samples and driver coasting can precede a large
                # correction. Freeze exactly what was drawn, even mid-fade.
                anchor = self.last_mark.get(key)
                self.returning[key] = Return(anchor, anchor[2] if anchor else 1.)
                if anchor:
                    history.clear()
                    history.append(Sample(state.t, anchor[0], (0, 0, 0), anchor[1], True))
                    continue
            elif key in self.returning:
                ret = self.returning[key]
                if ret.start is None:
                    ret.start = state.t
                    if ret.anchor:
                        # Smoothstep peaks at 1.5 times the mean speed. Give
                        # large corrections enough time to stay near 1.8 m/s.
                        gap = math.dist(ret.anchor[0], m.p)
                        ret.duration = clamp(1.5*gap/1.8, .24, .8)
                    history.clear()
                elif state.t-ret.start > ret.duration+self.delay:
                    del self.returning[key]
            history.append(filter_mark(state.t, m, history[-1] if history else None))
        if not self.cal:
            self.placement.observe(state)
        if self.stand and not self.layout_changed:
            new = self.stand.observe(state)
            if new:
                self.previous_cal = self.cal
                self.cal, self.stand, self.cal_time = new, None, state.t
                self.floor = new["floor"]
                self.reference, self.cached = new, None
                if self.persist:
                    try:
                        save(new)
                    except OSError:
                        print("Calibration active in memory. Could not save.", file=sys.stderr, flush=True)
        self.floor = self.contacts.display(self.floor, self.reference)
        if self.cal and self.floor != self.cal["floor"]:
            # Detach once. Grid motion must never edit the verified fit.
            if self.cal is self.reference:
                self.cal = self.cal.copy()
            self.cal["floor"] = self.floor

    def draw(self, now):
        s = self.state
        if not s or now-s.rx > .45:
            return
        dt = clamp(now-self.last_draw, .001, .06) if self.last_draw is not None else 1/30
        if self.last_draw is None:
            self.delay = self.target_delay
        elif self.delay != self.target_delay:
            # Advance sample time by 0.5 to 1.5 draw intervals during a
            # switch. Cap long intervals at half a nominal 30 Hz frame.
            step = min(1/60, max(0., now-self.last_draw)/2)
            delta = self.target_delay-self.delay
            if abs(delta) <= step + 1e-12:
                self.delay = self.target_delay
            else:
                self.delay += math.copysign(step, delta)
        self.last_draw = now
        t = now-self.offset-self.delay
        p, q, recovery = {}, {}, {}
        for k, hist in self.history.items():
            p[k], q[k] = evaluate(hist, t)
            if k in self.returning:
                ret = self.returning[k]
                u = 0 if ret.start is None else clamp((min(t, s.t+.05)-ret.start)/ret.duration, 0, 1)
                f = u*u*(3-2*u)
                if ret.visibility < 1:
                    recovery[k] = ret.visibility+(1-ret.visibility)*f
                if ret.anchor:
                    p[k] = mix(ret.anchor[0], p[k], f)
                    q[k] = blend_rotation(ret.anchor[1], q[k], f)
            self.last_mark[k] = (p[k], q[k], recovery.get(k, 1.))
        j = p.copy()
        floor = self.floor if self.floor is not None else min((v[1] for v in p.values()), default=0)-.1
        if self.reference:
            floor = min(floor, self.reference["floor"])
        if self.cal:
            f = clamp((t-self.cal_time)/.36, 0, 1) if self.cal_time is not None else 1
            cal = self.cal
            if self.previous_cal and f < 1:
                # A fresh fit with a saved calibration must not jump back to marker links.
                cal = blend_fit(self.previous_cal, self.cal, f)
                f = 1
            else:
                self.previous_cal = None
            if "Waist" in p:
                self.legs(p, q, j, dt, cal, f, recovery)
        if self.fade:
            start, old = self.fade
            f = clamp((t-start)/.36, 0, 1)
            if f == 1:
                self.fade = None
            else:
                for k in old.keys() | j.keys():
                    anchor = p.get("Waist" if k.endswith(" hip") else k)
                    if anchor:
                        prior = add(anchor, old[k]) if k in old else anchor
                        j[k] = mix(prior, j.get(k, anchor), f)
        self.joint_offsets = {k: sub(v, p["Waist" if k.endswith(" hip") else k])
                              for k, v in j.items() if v != p.get(k)}
        still = self.placement.still_since if not self.cal else None
        return Pose(s, p, q, j, floor, bool(self.cal), now-self.offset-self.origin, recovery,
                    placement_help=still is not None and s.t-still >= 10)

    def legs(self, p, q, j, dt, cal, f, recovery):
        w = cal["Waist"]
        right = unit(rotate(q["Waist"], w["right"]), RIGHT)
        forward = unit(cross(UP, right), (0, 0, -1))
        center = add(p["Waist"], rotate(q["Waist"], w["offset"]))
        for side, sign in SIDES:
            k, a = side+" knee", side+" foot"
            if k not in p or a not in p:
                continue
            root = add(center, right, sign*.5*w["width"])
            tip = add(p[a], rotate(q[a], cal[a]["offset"]))
            pole = add(p[k], rotate(q[k], cal[k]["offset"]))
            mid = self.bends[side].solve(root, tip, pole, cal[k]["thigh"], cal[k]["shin"], forward, dt)
            weight = min(f, *(recovery.get(part, 1) for part in ("Waist", k, a)))
            j[side+" hip"] = mix(p["Waist"], root, weight)
            j[k] = mix(p[k], mid, weight)
            j[a] = mix(p[a], tip, weight)
