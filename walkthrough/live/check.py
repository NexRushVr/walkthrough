"""One private, time-limited check of the live overlay's anonymous observations."""
from collections import Counter, defaultdict
import math

from .feed import SLOTS
from .legs import rotate

SECONDS = 20
DIRECTIONS = ("forward", "right", "back", "left")


def answer(kind, title, *lines, remaining=0):
    return dict(kind=kind, title=title, lines=list(lines), remaining=remaining)


WAITING = answer("unknown", "No tracking data", "Start SteamVR with openhouse and check that telemetry is on.")
INTERRUPTED = answer("unknown", "Tracking data stopped", "Check SteamVR and run the check again.")


class Check:
    def __init__(self):
        self.start = self.result = None
        self.channels, self.lit = set(), set()
        self.clear = defaultdict(set)
        self.dark, self.shade, self.lost = {}, {}, {}
        self.head = None
        self.facing = set()
        self.floor_help = False

    def direction(self, state):
        # A head tracker may be strapped on at any angle. Measure from
        # the first pose, not from the room axes or the camera rotation.
        mark = state.marks.get("Head")
        if not mark or mark.coast:
            return
        slot = state.names.index("Head")
        if self.head != slot:
            self.head = slot
            self.forward = rotate(mark.q, (0, 0, -1), inverse=True)
            self.facing.clear()
            self.dark.clear()
            self.shade.clear()
            self.clear.clear()
        x, _, z = rotate(mark.q, self.forward)
        if math.hypot(x, z) > .5:
            side = round(math.atan2(x, -z) * 2/math.pi) % 4
            self.facing.add(side)
            return side

    def update(self, pose, motion=None):
        if not pose:
            if self.start is None:
                return WAITING
            self.result = INTERRUPTED
            return self.result
        state = pose.state
        if self.start is None:
            self.start = state.rx
            self.generation = state.generation
        if self.generation != state.generation:
            self.result = INTERRUPTED
        if self.result:
            return self.result
        elapsed = state.rx-self.start
        for channel, active in state.channels:
            self.channels.add(channel)
            if active:
                self.lit.add(channel)
        if pose.calibrated:
            self.floor_help = False
        elif pose.placement_help:
            self.floor_help = True
        elif motion and motion.reference and motion.placement.still_since is not None:
            # The automatic fit can repair a translated room during the stand.
            # Only keep the shift if the fit is still unusable at the end.
            if motion.contacts.shifted(motion.reference["floor"]):
                self.floor_help = True
        side = self.direction(state)
        for tracker in state.trackers:
            i = tracker.slot
            name = state.names[i]
            if name in state.lost:
                self.lost.setdefault(i, elapsed)
            else:
                self.lost.pop(i, None)
            if side is not None and tracker.light == 0 and (name in state.weak or name in state.lost):
                if i not in self.dark or self.dark[i][0] != side:
                    self.dark[i] = side, elapsed
                if elapsed-self.dark[i][1] >= 1:
                    self.shade[i] = side
            else:
                self.dark.pop(i, None)
                if side is not None and tracker.light and name in state.marks and name not in state.weak:
                    self.clear[i].add(side)
        if elapsed < SECONDS:
            hint = ("Stand still with both feet flat. Face forward." if elapsed < 5
                    else "Turn slowly all the way around once.")
            return answer("running", "Ready to go live?", hint, remaining=math.ceil(SECONDS-elapsed))
        self.result = self.finish(pose, elapsed)
        return self.result

    def finish(self, pose, elapsed):
        state = pose.state
        if not state.trackers:
            return answer("unknown", "No trackers found", "Turn on your trackers and try again.")
        fixes = []
        for i, since in self.lost.items():
            if elapsed-since >= 10:
                fixes.append(f"{state.names[i]} isn't tracking. Check power and visibility.")
        roles = Counter(t.assignment for t in state.trackers if t.assignment)
        for name, count in roles.items():
            if count > 1:
                fixes.append(f"{count} trackers share {name}. Check their roles in SteamVR.")
        # Require reciprocal assignments from the settled worn detector.
        # A missing role or one reassigned spare is not a swap.
        worn = dict(zip(state.defaults, state.names))
        for a, b in worn.items():
            if a in SLOTS and b in SLOTS and a < b and worn.get(b) == a and a in state.marks and b in state.marks:
                fixes.append(f"{a} and {b} look swapped. Check their roles in SteamVR.")
        if self.lit:
            for ch in sorted(self.channels-self.lit, key=str):
                fixes.append(f"Base station {ch} wasn't seen. Check its power and view.")
        for i, side in self.shade.items():
            if i not in self.lost and self.clear[i]-{side}:
                fixes.append(f"{state.names[i]} lost light facing {DIRECTIONS[side]}. Check the strap.")
        for t in state.trackers:
            name = state.names[t.slot]
            if t.unpowered and name in state.low and t.slot not in self.lost:
                fixes.append(f"{name} is low and not charging. Check its power pack.")
        if self.floor_help and not pose.missing:
            fixes.append("The floor didn't fit. Stand flat and recalibrate.")
        if fixes:
            return answer("fix", "Check before going live", *fixes[:3])
        if self.lost or any(state.names[t.slot] not in state.marks for t in state.trackers):
            return answer("unknown", "Tracking is still settling", "Wait for your trackers and try again.")
        n = len(state.trackers)
        line = f"{n} tracker{'s' if n != 1 else ''} checked."
        if len(self.facing) < 4:
            line += " Full turn not seen."
        if not pose.calibrated:
            line += " Floor not checked."
        return answer("ready", "Ready", line)
