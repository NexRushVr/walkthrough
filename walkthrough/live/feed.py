"""The only boundary that handles private telemetry. Never retain raw records."""
import json
import math
import os
import re
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
import socket
import time

from ..replay import _local_appdata

HOST = "127.0.0.1"
SLOTS = ("Head", "Waist", "Chest", "Left hand", "Right hand", "Left elbow",
         "Right elbow", "Left knee", "Right knee", "Left foot", "Right foot")
NAMES = {name.lower(): name for name in SLOTS}
NAMES.update({"hmd": "Head", "waist / hip": "Waist", "hip": "Waist"})
for side in ("Left", "Right"):
    NAMES[side.lower()+" leg"] = side+" knee"
    NAMES[side.lower()+" arm"] = side+" elbow"
NAMES.update({key.replace(" ", ""): value for key, value in NAMES.items()})


def body_name(role):
    if isinstance(role, str):
        label = role.strip().lower().removeprefix("trackerrole_").replace("_", " ")
        return NAMES.get(label)


def steam_settings():
    if config := os.environ.get("LH_STEAM_CONFIG_DIR"):
        # openhouse normally points this override at config/lighthouse.
        folder = Path(config)
        if folder.name.lower() == "lighthouse":
            folder = folder.parent
        yield folder / "steamvr.vrsettings"
        return
    if root := os.environ.get("LH_STEAM_ROOT"):
        yield Path(root) / "config" / "steamvr.vrsettings"
        return
    try:
        paths = json.loads((_local_appdata() / "openvr" / "openvrpaths.vrpath").read_text("utf-8-sig"))
        for config in paths["config"]:
            if isinstance(config, str) and Path(config).is_absolute():
                yield Path(config) / "steamvr.vrsettings"
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        pass
    for name in ("ProgramFiles(x86)", "ProgramFiles"):
        if root := os.environ.get(name):
            yield Path(root) / "Steam" / "config" / "steamvr.vrsettings"


def roles(path=None):
    """Read only SteamVR tracker assignments. Never echo file contents or errors."""
    for candidate in ([path] if path else steam_settings()):
        try:
            data = json.loads(candidate.read_text(encoding="utf-8-sig"))
            mapping = {}
            for key, value in data["trackers"].items():
                # SteamVR uses paths such as /devices/lighthouse/<id> or
                # /devices/htc/vive_tracker<id>. Only match the hardware key.
                match = re.search(r"LHR-[A-F0-9]{8}$", key, re.I)
                name = body_name(value)
                if match and name:
                    mapping[match.group().upper()] = name
            return mapping
        except (ValueError, AttributeError, KeyError, TypeError, OSError, RecursionError):
            continue
    return {}


def number(x, limit=100):
    return type(x) in (int, float) and 0 <= x <= limit


def vector(v, n):
    if isinstance(v, list) and len(v) == n and all(type(x) in (int, float) and abs(x) < 100 for x in v):
        return tuple(v)


@dataclass
class Mark:
    p: tuple
    q: tuple
    coast: bool
    rays: tuple
    held: bool = False


@dataclass
class State:
    t: float
    rx: float
    marks: dict
    bases: list
    in_view: int
    total: int
    count: int
    lost: list
    weak: list
    low: list
    battery: int | None
    warning: str
    reset: bool
    layout: tuple = ()
    room_generation: int = 0


class Gate:
    """Time, not sample count. An interrupted transition starts over."""
    def __init__(self, value):
        self.value = self.pending = value
        self.since = 0

    def update(self, t, target, delay):
        if target != self.pending:
            self.pending, self.since = target, t
        if t-self.since >= delay:
            self.value = target
        return self.value


class Scrub:
    def __init__(self, mapping, *, show_all_stations=False):
        self.show_all_stations = show_all_stations
        self.seen_here = set()
        self.last_ray = OrderedDict()
        self.room = (None, None)
        self.room_generation = 0
        self.mapping = mapping
        self.last = self.space = None
        self.clear()

    def clear(self):
        self.ids, self.gates, self.good = {}, {}, {}
        self.message, self.until = "", 0
        self.ordinal = 0

    def log(self, packet, now):
        # Suppress the driver's connection backlog, even if the messages are recent.
        if self.last is None or packet.get("level") not in ("WARN", "ERR", "ERROR"):
            return
        if packet["level"] != "WARN":
            self.message = "Driver error"
        elif now >= self.until or self.message != "Driver error":
            self.message = "Driver warning"
        self.until = now+3

    def gate(self, key, t, value, enter=.18, leave=.6, initial=False):
        g = self.gates.setdefault(key, Gate(initial))
        return g.update(t, value, enter if value else leave)

    def stations(self, records, rays, now):
        # The driver can keep 'seen' true after power loss. Only a coverage
        # ray from a displayed tracker refreshes the one-second view window.
        while self.last_ray and now-next(iter(self.last_ray.values())) > 1:
            self.last_ray.popitem(last=False)
        active = {k for hits in rays.values() for k in hits}
        layout, placed, reported = [], {}, set()
        for b in records:
            key = b["serial"]
            if not isinstance(key, str) or not key:
                continue
            if b.get("seen"):
                self.seen_here.add(key)
                reported.add(key)
            p = vector(b.get("p"), 3)
            if not b.get("placed") or not p:
                continue
            # Keep the bounded calibration sample independent of visibility.
            if len(layout) < 32:
                q = vector(b.get("q"), 4)
                layout.append((p, q if q and .95 < math.hypot(*q) < 1.05 else None))
            if self.show_all_stations or key in self.seen_here:
                channel = str(b.get("channel", ""))
                if channel not in ("A", "b", "c"):
                    channel = int(channel) if len(channel) <= 2 and channel.isascii() and channel.isdecimal() else 0
                    if not 1 <= channel <= 16:
                        channel = 0
                placed[key] = (p, channel, key in active or key in self.last_ray)

        keys = list(placed)
        if len(keys) > 32:
            # Prefer current rays, then recent coverage, driver reports and
            # earlier sightings. Preserve packet order within each group.
            keys.sort(key=lambda k: (k not in active, k not in self.last_ray,
                                     k not in reported, k not in self.seen_here))
            keys = keys[:32]
        for key in keys:
            if key in active:
                self.last_ray[key] = now
                self.last_ray.move_to_end(key)
        while len(self.last_ray) > 64:
            self.last_ray.popitem(last=False)
        return [placed[k] for k in keys], {k: i for i, k in enumerate(keys)}, tuple(layout)

    def state(self, packet, now):
        t = packet["t"]
        if not number(t, 1e11):
            raise ValueError()
        room = packet.get("room") or {}
        # A gap, timestamp restart or TCP reconnect resets motion gates only.
        space = tuple(room.get(k, old) for k, old in zip(("id", "epoch"), self.room))
        if space != self.room:
            self.seen_here.clear()
            self.last_ray.clear()
            self.room = space
            self.room_generation += 1
        space += (room.get("resets"),)
        reset = self.last is None or not 0 < t-self.last < .45 or self.space != space
        if reset:
            self.clear()
        current = {}
        for d in packet["devices"][:64]:
            if d.get("role") == "base" or not d.get("enabled", True):
                continue
            key = d["serial"].upper()
            if key not in self.ids:
                if len(self.ids) >= 64:
                    continue
                name = body_name(d.get("role"))
                if d.get("role") == "controller":
                    name = body_name(d.get("hand"))
                name = name or self.mapping.get(key)
                if name not in SLOTS or name in self.ids.values():
                    self.ordinal += 1
                    name = "Tracker "+str(self.ordinal)
                self.ids[key] = name
            current[self.ids[key]] = d
        marks, lost, weak, low, levels = {}, [], [], [], []
        rays = {}
        for name in self.ids.values():
            d = current.get(name, {})
            p = vector(d.get("p"), 3)
            valid = bool(p and d.get("valid") and d.get("connected", True) and
                         d.get("state") not in ("lost", "disconnected", "acquiring", "uninitialized"))
            coast = d.get("state") == "coasting" or d.get("result") == "out of range"
            hits = [r["base"] for r in d.get("coverage", [])
                    if isinstance(r.get("base"), str) and r["base"] and r.get("frames", 0) > 0]
            self.seen_here.update(hits)
            n = d.get("basesSeen", len(hits) if "coverage" in d else None)
            bad = valid and (coast or (number(n, 32) and n < 2))
            # Do not expose a recovering pose until the same latch that
            # drives the alert has seen an uninterrupted run of good data.
            latch = self.gates.setdefault((name, "lost"), Gate(False))
            absent = not valid or (latch.value and coast)
            failed = latch.update(t, absent, .16 if absent else .36)
            if failed:
                lost.append(name)
            if self.gate((name, "weak"), t, bad, .25, .85) and not failed:
                weak.append(name)
            battery = d.get("battery")
            known = number(battery)
            if known:
                levels.append(int(battery))
            latch = self.gates.setdefault((name, "battery"), Gate(False))
            empty = known and not d.get("charging") and battery <= (23 if latch.value else 20)
            if latch.update(t, empty, .4 if empty else 1.2):
                low.append(name)
            if valid and not failed:
                q = vector(d.get("q"), 4)
                if not q or not .95 < math.hypot(*q) < 1.05:
                    q = (1, 0, 0, 0)
                rays[name] = hits
                marks[name] = Mark(p, q, coast, ())
                self.good[name] = (t, marks[name])
            elif not failed and name in self.good and t-self.good[name][0] < .30:
                m = self.good[name][1]
                marks[name] = Mark(m.p, m.q, True, (), held=True)
        bases, ix, layout = self.stations(packet.get("bases", []), rays, now)
        for name, hits in rays.items():
            marks[name].rays = tuple(ix[k] for k in hits if k in ix)
        in_view = sum(on for _, _, on in bases)
        minimum = min(levels, default=None)
        battery = self.gates.setdefault("minimum", Gate(minimum)).update(t, minimum, .35)
        self.last, self.space = t, space
        return State(t, now, marks, bases, in_view, len(bases), len(self.ids), lost, weak, low,
                     battery, self.message if now < self.until else "", reset, layout, self.room_generation)


def listen(port, scrub, publish, stop):
    """One receive-only client. Keep session sightings across reconnects."""
    while not stop.is_set():
        try:
            with socket.create_connection((HOST, port), timeout=.28) as sock:
                sock.settimeout(.8)
                scrub.last = None
                last = time.perf_counter()
                with sock.makefile("rb") as stream:
                    while not stop.is_set():
                        line = stream.readline(1 << 20)
                        now = time.perf_counter()
                        if not line.endswith(b"\n") or now-last > 1.2:
                            break
                        try:
                            packet = json.loads(line)
                            if packet.get("type") == "log":
                                scrub.log(packet, now)
                            elif packet.get("type") == "state":
                                state = scrub.state(packet, now)
                                publish(state)
                                last = now
                        except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RecursionError):
                            continue
        except OSError:
            pass
        publish(None)
        stop.wait(.2)
