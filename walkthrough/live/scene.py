"""Project the room into a list of anonymous canvas drawing commands."""
import math
from .legs import clamp, SIDES, mix, add, rotate

W = 760
HEIGHTS = {"corner": 552, "vertical": 626}
INK, MUTED, MINT, CYAN = "#e8f9ff", "#a8c5d6", "#76f6c8", "#89eaff"
GOLD, AMBER, RED = "#f7e2b8", "#ffbd66", "#ff8178"
GREY = "#b8b8b8"
RAY = "#548fa9"
FLOOR_HELP = ("Could not fit the floor.",
              "Stand with feet flat on the floor, hip-width apart.",
              "Check that knee trackers sit on or just above your knees.")
AXES = [((1, 0, 0), "#ff987c"), ((0, 1, 0), MINT), ((0, 0, 1), "#85baff")]


def panel(layout, rotation):
    """Rotate in canvas pixels, then pin the resulting rectangle in the page."""
    h = HEIGHTS[layout]
    # Canvas setTransform(a, b, c, d, e, f), with clockwise angles.
    matrix = {
        0: (1, 0, 0, 1, 0, 0),
        90: (0, 1, -1, 0, h, 0),
        180: (-1, 0, 0, -1, W, h),
        270: (0, -1, 1, 0, 0, W),
    }[rotation]
    width, height = (h, W) if rotation % 180 else (W, h)
    if layout == "corner":
        right, bottom, scale = 1.6, 2.8, 37 / W
    else:
        right, bottom, scale = 2, 2.2, 96 / width
    return dict(w=width, h=height, matrix=matrix, right=right, bottom=bottom,
                vw=width*scale, vh=(100-2*bottom)*width/height, roomHeight=h)


def tint(name):
    return MINT if name.startswith("Right") else CYAN if name.startswith("Left") else "#a5fff1"


class Scene:
    def __init__(self, layout, replay, turn=0):
        self.h = HEIGHTS[layout]
        self.replay = replay
        self.center = self.previous = None
        self.turn = turn
        self.paths = {}
        self.names = ()
        self.generation = None
        self.reframe = self.ground = None
        self.last_inputs = None
        angle = math.radians(turn)
        self.c, self.s = math.cos(angle), math.sin(angle)

    def inputs(self, pose):
        if not pose:
            return ()
        state = pose.state
        # Motion creates fresh poses. Ignore packet clocks, but preserve draw
        # order (including equal-depth markers) and the paths BEFORE this draw.
        return (tuple(pose.points.items()), tuple(pose.rotations.items()), tuple(pose.joints.items()), self.ground,
                tuple(pose.recovery.items()), pose.calibrated, pose.placement_help, pose.missing,
                tuple((k, m.rays) for k, m in state.marks.items()), tuple(state.bases),
                state.in_view, state.total, state.count, tuple(state.lost), tuple(state.weak),
                tuple(state.low), state.battery, state.warning, self.center, self.bounds, self.paths)

    def draw(self, pose):
        if (not pose or self.previous is None or pose.elapsed < self.previous
                or pose.state.generation != self.generation):
            self.center, self.bounds, self.paths = None, None, {}
            self.names, self.reframe = (), None
            if pose:
                self.generation = pose.state.generation
                # Even an identical first pose must seed the new trails.
                self.last_inputs = None
        if pose and self.names != pose.state.names:
            rename = dict(zip(self.names, pose.state.names))
            if any(k != v for k, v in rename.items()):
                self.paths = {rename[k]: path for k, path in self.paths.items() if k in rename}
                if self.center is not None:
                    self.reframe = pose.elapsed, rename, self.ground
            self.names = pose.state.names
        if pose and pose.points:
            self.aim(pose)
        self.previous = pose.elapsed if pose else None
        inputs = self.inputs(pose)
        if inputs == self.last_inputs:
            return self.ops
        self.last_inputs = inputs
        self.ops = []
        self.emit = self.ops.append
        if pose and pose.points:
            self.camera(pose)
            self.grid()
        if pose:
            self.stations(pose)
            if pose.points:
                self.figure(pose)
        self.hud(pose)
        return self.ops

    def line(self, a, b, color, width=1):
        self.emit(("l", *a[:2], *b[:2], color, width))

    def box(self, x, y, w, h, r, fill, edge=""):
        self.emit(("b", x, y, w, h, r, fill, edge))

    def text(self, x, y, s, size, color=INK, align="left"):
        self.emit(("t", x, y, s, size, color, align))

    def aim(self, pose):
        c, s = self.c, self.s
        points = pose.points
        torso = points.get("Waist") or points.get("Chest") or next(iter(points.values()))
        self.ground = pose.floor
        pad = self.padding = {"Head": .105}
        if self.reframe:
            # The camera follows the torso and leaves extra room for the
            # head. Ease both targets and the grid across a change of roles.
            start, rename, floor = self.reframe
            f = clamp((pose.elapsed-start)/.8, 0, 1)
            if f == 1:
                self.reframe = None
            else:
                f = f*f*(3-2*f)
                prior = (points.get(rename.get("Waist")) or points.get(rename.get("Chest"))
                         or next(iter(points.values())))
                torso = mix(prior, torso, f)
                self.ground = floor + (pose.floor-floor)*f
                if rename.get("Head") != "Head":
                    if "Head" in rename:
                        pad[rename["Head"]] = .105-.06*f
                    pad["Head"] = .045+.06*f
        side = [c*x-s*z for x, y, z in points.values()]
        bias = .70*((min(side)+max(side))*.5-(c*torso[0]-s*torso[2]))
        low = min(p[1]-pad.get(k, .045) for k, p in points.items())
        high = max(p[1]+pad.get(k, .045) for k, p in points.items())
        span = high-low
        goal = torso[0]+c*bias, (low+high)*.5+.04*span, torso[2]-s*bias
        dt = clamp(pose.elapsed-(self.previous or 0), .001, .2)
        # Smooth the target and zoom separately, without lookahead.
        bounds = span, max(side)-min(side)
        if self.center is not None:
            goal = mix(self.center, goal, 1-math.exp(-dt/.105))
            bounds = mix(self.bounds, bounds, 1-math.exp(-dt/.17))
        self.center, self.bounds = goal, bounds

    def camera(self, pose):
        h, c, s = self.h, self.c, self.s
        self.x, y0, self.z = self.center
        span, width = self.bounds
        tangent = math.tan(math.radians(21))
        focal = h/(2*tangent)
        radius = max(1.63, span/(2*tangent*.62)+.25, (width+.17)/(2*tangent*(W/h)*.65)+.21)
        rise = clamp(span*.26, .28, .53)
        distance = math.hypot(radius, rise)
        up, back = rise/distance, radius/distance

        def relative(p):
            x, y, z = p[0]-self.x, p[1]-y0, p[2]-self.z
            radial = x*s+z*c
            return x*c-z*s, back*y-up*radial, up*y+back*radial

        # A fast reach can outrun the causal average. Dolly back just enough
        # to keep the current markers out of the fixed status bars.
        markers = {k: relative(p) for k, p in pose.points.items()}
        for k, (x, y, z) in markers.items():
            pad = self.padding.get(k, .045)
            distance = max(distance, z+focal*max((abs(x)+pad)/(W/2-108),
                                                 (abs(y)+pad)/(h/2-72)))

        def screen(x, y, z):
            dist = distance-z
            k = focal/max(.35, dist)
            return round(W/2+x*k, 2), round(h/2-y*k, 2), k, dist

        def project(p):
            return screen(*relative(p))

        self.project = project
        self.xy = {name: screen(*xyz) for name, xyz in markers.items()}
        self.grid_camera = distance, focal, up, back, self.ground-y0

    def grid(self):
        distance, focal, up, back, y = self.grid_camera
        x, z, c, s = self.x, self.z, self.c, self.s
        half_h, bottom = self.h/2, self.h-70
        vertical, depth = back*y, up*y

        def segment(ax, az, bx, bz):
            # All endpoints share one floor height. Clip in world space
            # before projection, preserving the camera's rounding order.
            ar = (ax-x)*s+(az-z)*c
            br = (bx-x)*s+(bz-z)*c
            da = distance-(depth+back*ar)
            db = distance-(depth+back*br)
            if da < .5:
                if db < .5:
                    return
                f = (.5-da)/(db-da)
                ax += (bx-ax)*f
                az += (bz-az)*f
                ar = (ax-x)*s+(az-z)*c
                da = distance-(depth+back*ar)
            elif db < .5:
                f = (.5-db)/(da-db)
                bx += (ax-bx)*f
                bz += (az-bz)*f
                br = (bx-x)*s+(bz-z)*c
                db = distance-(depth+back*br)
            ka, kb = focal/da, focal/db
            px = round(W/2+((ax-x)*c-(az-z)*s)*ka, 2)
            qx = round(W/2+((bx-x)*c-(bz-z)*s)*kb, 2)
            if (px < 0 and qx < 0) or (px > W and qx > W):
                return
            py = round(half_h-(vertical-up*ar)*ka, 2)
            qy = round(half_h-(vertical-up*br)*kb, 2)
            if (py < 70 and qy < 70) or (py > bottom and qy > bottom):
                return
            # Clip the rounded projection to the space between the bars.
            dx, dy = qx-px, qy-py
            lo, hi = 0., 1.
            if dx:
                left, right = (0, W) if dx > 0 else (W, 0)
                lo, hi = max(lo, (left-px)/dx), min(hi, (right-px)/dx)
            if dy:
                top, end = (70, bottom) if dy > 0 else (bottom, 70)
                lo, hi = max(lo, (top-py)/dy), min(hi, (end-py)/dy)
            if lo < hi:
                self.emit(("l", round(px+dx*lo, 1), round(py+dy*lo, 1),
                           round(px+dx*hi, 1), round(py+dy*hi, 1), color, width))

        cx, cz = round(x), round(z)
        for i in range(-13, 14):
            color, width = ("#214057", .75) if i%2 else ("#2c5067", 1.1)
            u, v = cx+i/2, cz+i/2
            segment(u, z-7, u, z+7)
            segment(x-7, v, x+7, v)

    def stations(self, pose):
        stacks = [[], []]
        state = pose.state
        origins, labels = [], []
        for i, (p, ch, on) in enumerate(state.bases):
            if pose.points:
                x, y, _, d = self.project(p)
            else:
                # Still show the channels while the body camera has no target.
                x, y, d = W*(i%2), 0, 0
            # Keep icons out of the label columns and the status bars.
            visible = d > .5 and 120 <= x <= W-120 and 80 <= y <= self.h-114
            origins.append((x, y))
            stacks[int(x > W/2)].append((y, i, ch, on, visible))
        # Thirty-two placements can arrive in one packet. Spill a crowded
        # column onto the other side and tighten spacing before hiding a tag.
        for stack, other in (stacks, stacks[::-1]):
            while len(stack) > 10 and len(stack) > len(other)+1:
                other.append(stack.pop())
        for x, stack in zip((65, W-65), stacks):
            spacing = min(32, (self.h-200)/max(1, len(stack)-1))
            y = 89-spacing
            for j, (v, i, ch, on, visible) in enumerate(sorted(stack)):
                y = max(y+spacing, min(v, self.h-111-(len(stack)-j-1)*spacing))
                if not visible:
                    # Offscreen stations can clamp to the same corner. Route
                    # each fan to its own channel tag so it remains traceable.
                    origins[i] = (x+38 if x < W/2 else x-38, y)
                labels.append((x, y, i, ch, on, visible))
        # Draw the current pairs even when older rays still light a tag.
        for name, mark in state.marks.items():
            if mark.rays and name in pose.points:
                target = self.xy[name]
                for i in dict.fromkeys(mark.rays):
                    self.line(origins[i], target, RAY, 1.8)
        compact = max(map(len, stacks)) > 12
        for x, y, i, ch, on, visible in labels:
            u, v = origins[i]
            c = GOLD if on else GREY
            if visible:
                self.line((x, y), (u, v), "#756f63")
                self.box(u-14, v-13, 28, 26, 4, "#716f60", c)
                self.box(u-12, v-10, 23, 21, 3, "#12232f", "#a19882")
                self.emit(("d", u, v+1, 5, c))
                self.emit(("d", u-7, v-5, 1.7, MINT if on else RED))
            height = 20 if compact else 26
            self.box(x-38, y-height/2, 76, height, 5, "#0b1927", "#5d605b")
            self.box(x-28, y-3, 6, 6, 1, "", c)
            self.text(x-16, y, "Ch "+str(ch) if ch else "BS "+str(i+1), 16, c)

    def figure(self, pose):
        xy = self.xy
        joints = {name: xy[name] if p == pose.points.get(name) else self.project(p)
                  for name, p in pose.joints.items()}
        paths = {}
        for k, pt in xy.items():
            if k.endswith(("hand", "foot")):
                path = self.paths.get(k, [])
                prev = pt
                for i, p in enumerate(path):
                    nxt = self.project(p)
                    if math.dist(prev[:2], nxt[:2]) > 90:
                        break
                    self.line(prev, nxt, ("#528d9d", "#41798a", "#346077", "#284d62", "#203f57")[i], 2.5-i*.4)
                    prev = nxt
                paths[k] = [pose.points[k]]+path[:4]
        self.paths = paths
        chains = [("Head", "Chest", "Waist")]
        leg_fade = {}
        for side, _ in SIDES:
            chains.append(("Chest", side+" elbow", side+" hand"))
            hip = side+" hip"
            leg = ("Waist", *((hip,) if hip in joints else ()), side+" knee", side+" foot")
            fade = min(pose.recovery.get(k, 1) for k in leg)
            leg_fade.update((k, fade) for k in leg[1:])
            chains.append(leg)
        for chain in chains:
            for a, b in zip(chain, chain[1:]):
                fade = leg_fade.get(b, min(pose.recovery.get(k, 1) for k in (a, b)))
                # Canvas ignores lineWidth=0. Omit strokes until the fade starts.
                if fade > 0 and a in joints and b in joints:
                    p, q = joints[a], joints[b]
                    w = round(clamp((p[2]+q[2])*.010, 4.7, 7.8), 1)*fade
                    self.line(p, q, "#306577", w+3*fade)
                    self.line(p, q, tint(b), w)
                    self.line(p, q, "#eaffff", w*.5)
                    if b.endswith(("hip", "knee", "foot")):
                        self.emit(("d", *q[:2], w*.57, INK))
        for k in xy:
            if leg_fade.get(k) and math.dist(xy[k][:2], joints[k][:2]) > 8:
                self.line(xy[k], joints[k], "#64a7b6", 1.4*leg_fade[k])
        for k in sorted(xy, key=lambda n: xy[n][2]):
            x, y, scale, _ = xy[k]
            r = clamp(.099*scale, 18, 32) if k == "Head" else clamp(scale*(.04 if k.endswith(("hand", "foot")) else .03), 6, 12)
            if k in pose.recovery:
                r *= .3+.7*pose.recovery[k]
            color = RED if k in pose.state.lost else AMBER if k in pose.state.weak else tint(k)
            if k != "Head":
                for axis, c in AXES:
                    end = add(pose.points[k], rotate(pose.rotations[k], axis), .082)
                    self.line(xy[k], self.project(end), c, 1.3)
            self.emit(("s", x, y, round(r, 1), color))
            if color in (RED, AMBER):
                self.emit(("r", x, y, r+5, color))
            if k.startswith("Tracker "):
                u = x-98 if x > 590 else x+12
                self.box(u, y-11, 89, 22, 4, "#081725")
                self.text(u+6, y, k, 14)

    def hud(self, pose):
        h = self.h
        self.box(0, 0, W, 63, 0, "#091626")
        self.box(0, h-68, W, 68, 0, "#091626")
        for x in (12, W-12):
            for y in (12, h-12):
                self.line((x, y), (x+(14 if x == 12 else -14), y), "#82b8c6", 1.3)
                self.line((x, y), (x, y+(14 if y == 12 else -14)), "#82b8c6", 1.3)
        self.line((32, 24), (32, 46), MINT, 3)
        self.text(46, 34, "openhouse tracking", 24)
        self.line((30, h-65), (W-30, h-65), "#315068")
        status = ("DEMO" if self.replay else "LIVE") if pose else "OFFLINE"
        c = (CYAN if self.replay else MINT) if pose else MUTED
        self.emit(("d", 629, 35, 4.5, c))
        self.text(646, 34, status, 17, c)
        if not pose:
            self.text(380, h/2, "Waiting for tracking", 25, MUTED, "center")
            return
        s = pose.state
        if not pose.points:
            self.text(380, h/2, "Acquiring trackers", 24, MUTED, "center")
        if not pose.calibrated:
            missing = pose.missing
            if missing:
                upper = [name.lower() for name in ("Head", "Waist") if name in missing]
                lower = []
                for part, both in (("knee", "both knees"), ("foot", "both feet")):
                    names = [name.lower() for name in missing if name.endswith(part)]
                    lower.extend([both] if len(names) == 2 else names)
                # Keep the full list between the title and any driver warning.
                title = "Floor needs" + (" " + ", ".join(upper) if upper else "")
                self.text(375, 24 if lower else 35, title, 15, MUTED, "center")
                if lower:
                    self.text(375, 44, ("+ " if upper else "") + ", ".join(lower), 15, MUTED, "center")
            elif pose.placement_help:
                self.text(375, 35, FLOOR_HELP[0], 16, AMBER, "center")
                self.box(100, 68, 560, 54, 6, "#091626")
                self.text(380, 84, FLOOR_HELP[1], 17, INK, "center")
                self.text(380, 106, FLOOR_HELP[2], 17, INK, "center")
            else:
                self.text(375, 35, "Stand still to calibrate", 16, MUTED, "center")
        if s.warning:
            self.text(607, 35, s.warning, 16, AMBER if s.warning.endswith("warning") else RED, "right")
        y = h-37
        for i in range(4):
            self.box(31+i*6, y+5-i*4, 4, 4+i*4, 1, RED if s.lost else MINT)
        self.text(68, y, f"{len(s.marks)} / {s.count} tracked", 20, RED if s.lost else INK)
        self.text(380, y, f"{s.in_view} / {s.total} bases in view", 19, MUTED, "center")
        value = "--" if s.battery is None else str(s.battery)+"%"
        self.text(W-32, y, "Min battery   "+value, 18, AMBER if s.low else MUTED, "right")
        alerts = [(label, items, c) for label, items, c in
                  (("Lost", s.lost, RED), ("Low coverage", s.weak, AMBER), ("Low battery", s.low, AMBER)) if items]
        for i, (label, items, color) in enumerate(alerts):
            msg = label+" / "+items[0]+(" +"+str(len(items)-1) if len(items)>1 else "")
            x = W/2+(i-(len(alerts)-1)/2)*242
            self.box(x-117, h-100, 234, 29, 6, "#0a1724", color)
            self.text(x, h-86, msg, 14 if len(msg) > 25 else 16, color, "center")
