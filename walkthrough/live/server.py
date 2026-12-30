"""Run a single local OBS overlay or request a fresh standing fit."""
import argparse
from collections import deque
import http.client
import json
import os
import sys
import threading
import time

from . import legs, settings
from .check import Check, INTERRUPTED, WAITING, answer
from .feed import HOST, Scrub, listen, roles
from .motion import DELAYS, Motion
from .page import Page
from .scene import FLOOR_HELP, Scene, panel
from .settings import LAYOUTS, ROTATIONS, Settings


def add_command(commands):
    parser = commands.add_parser("live", help="show room tracking in OBS through a local Browser source")
    parser.add_argument("operation", nargs="?", choices=["calibrate"], help="refit the running overlay's floor")
    parser.add_argument("--layout", choices=LAYOUTS)
    parser.add_argument("--rotate", type=int, choices=ROTATIONS, help="turn the entire panel clockwise")
    parser.add_argument("--turn", type=int, choices=range(360), metavar="DEG",
                        help="turn the room inside the panel (0 to 359 degrees)")
    parser.add_argument("--show-all-stations", action="store_true", help="include stations unseen this session")
    parser.add_argument("--no-detect", action="store_true", help="use only SteamVR roles for body parts")
    parser.add_argument("--demo", action="store_true", help="loop a synthetic walk without a driver")
    parser.add_argument("--knees", choices=DELAYS, help="override the saved motion delay")
    parser.add_argument("--app-child", action="store_true", help=argparse.SUPPRESS)


def calibrate(port):
    conn = http.client.HTTPConnection(HOST, port, timeout=1)
    try:
        conn.request("POST", "/calibrate", headers={"X-Walkthrough-Live": "calibrate"})
        if conn.getresponse().status == 204:
            print("Stand still with both feet flat until the prompt clears.")
            return 0
    except (OSError, http.client.HTTPException):
        pass
    finally:
        conn.close()
    print("No running Walkthrough overlay found. Start it first.", file=sys.stderr)
    return 1


class Status:
    def __init__(self):
        self.last = None
        self.received = False

    def send(self, state, **details):
        row = dict(state=state, **details)
        if row != self.last:
            print(json.dumps(row), flush=True)
            self.last = row

    def update(self, pose, demo, **details):
        if demo:
            self.send("Demo", **details)
        elif pose:
            self.received = True
            if pose.placement_help:
                details["guidance"] = " ".join(FLOOR_HELP)
            self.send("LIVE", trackers=len(pose.state.marks), stations=pose.state.total,
                      missing=pose.missing, calibrated=pose.calibrated, **details)
        else:
            self.send("Paused" if self.received else "Waiting for openhouse", **details)


def watch_parent(stop, redo, forget, updates, check=None):
    # The GUI owns the only writer. EOF also covers a crash or forced close.
    # Use raw reads so a daemon waiting on stdin never holds a buffered lock
    # during interpreter shutdown. Pipe writes can be split or combined.
    pending = b""
    detect, resets = True, 0
    try:
        while chunk := os.read(sys.stdin.fileno(), 512):
            *lines, pending = (pending + chunk).split(b"\n")
            for line in lines:
                if line == b"c":
                    redo.set()
                elif line == b"forget":
                    forget.set()
                elif line == b"check" and check is not None:
                    check.set()
                else:
                    try:
                        options = Settings.decode(line)
                    except (ValueError, TypeError, RecursionError):
                        continue
                    # Only the last slider value matters. Remember every
                    # switch off, even when the next line switches back on.
                    if detect and not options.detect:
                        resets += 1
                    detect = options.detect
                    updates.append((options, resets))
            if len(pending) > 512:
                break
    except (OSError, AttributeError, ValueError):
        pass
    finally:
        stop.set()


def worker(target, *args):
    thread = threading.Thread(target=target, args=args, daemon=True)
    thread.start()
    return thread


def launch_options(args):
    # A child takes its entire initial state from its owner. Only standalone
    # commands inherit saved defaults, with explicit CLI flags taking priority.
    defaults = (Settings(detect=os.environ.get("WALKTHROUGH_LIVE_DETECT") != "0")
                if args.app_child else Settings.load())
    return Settings(args.layout or defaults.layout,
                    defaults.rotate if args.rotate is None else args.rotate,
                    defaults.turn if args.turn is None else args.turn,
                    defaults.hide_unseen and not args.show_all_stations,
                    args.knees or defaults.motion,
                    defaults.detect and not args.no_detect)


def stream(args, page, telemetry_port, stop, status, forget, updates):
    options = launch_options(args)
    check = None
    requested = getattr(page, "check", None)
    idle = (answer("unknown", "Demo", "Stop the demo before starting live.") if args.demo else
            answer("idle", "Ready to go live?", "Start the check in Walkthrough."))
    received = False
    resets = 0
    scrub = Scrub({} if args.demo else roles(), show_all_stations=not options.hide_unseen,
                  detect=options.detect and not args.demo)
    motion = Motion(options.motion, None if args.demo else legs.load(), persist=not args.demo)
    pending = deque(maxlen=32)
    if args.demo:
        from .demo import Demo
        demo = Demo()
        tick = -1
        start = time.perf_counter()
    else:
        worker(listen, telemetry_port, scrub, pending.append, stop)
    scene = Scene(options.layout, args.demo, options.turn)
    geometry = panel(options.layout, options.rotate)
    due = time.perf_counter()
    while not stop.is_set():
        while updates:
            updated, count = updates.popleft()
            if updated != options or count != resets:
                if (updated.layout, updated.turn) != (options.layout, options.turn):
                    scene = Scene(updated.layout, args.demo, updated.turn)
                geometry = panel(updated.layout, updated.rotate)
                scrub.show_all_stations = not updated.hide_unseen
                if count != resets:
                    scrub.detect = False
                    resets = count
                scrub.detect = updated.detect and not args.demo
                motion.relabel(scrub.for_display(motion.state))
                motion.target_delay = DELAYS[updated.motion]
                options = updated
        details = {"motion": options.motion, "detect": options.detect} if args.app_child else {}
        if forget.is_set() and not args.demo:
            forget.clear()
            try:
                (settings.folder() / "calibration.json").unlink(missing_ok=True)
            except OSError:
                details["error"] = "Could not forget the saved floor. Check your local app data folder."
            else:
                # Discard queued poses so only a new stand can replace the file.
                pending.clear()
                motion.clear_room()
        if page.redo.is_set():
            page.redo.clear()
            motion.redo()
            if args.demo:
                start, tick = time.perf_counter(), -1
                motion.reset()
        now = time.perf_counter()
        if args.demo:
            current = int((now-start)*20)
            if current != tick:
                tick = current
                motion.push(scrub.state(demo.packet(tick, now), now))
        while pending:
            motion.push(scrub.for_display(pending.popleft()))
        pose = motion.draw(now)
        if requested and requested.is_set() and not args.demo:
            requested.clear()
            check = Check()
        if check:
            result = details["check"] = check.update(pose, motion)
        elif args.demo or pose:
            result = idle
        else:
            result = INTERRUPTED if received else WAITING
        received = received or bool(pose)
        page.dock = now, result
        status.update(pose, args.demo, **details)
        if page.clients:
            page.send((geometry, scene.draw(pose)))
        due = max(due + 1/30, time.perf_counter())
        stop.wait(due - time.perf_counter())


def run(args):
    status = Status()
    try:
        port = settings.port()
    except ValueError:
        status.send("Stopped", error=settings.PORT_ERROR)
        return 1
    if args.operation:
        return calibrate(port)
    try:
        telemetry = None if args.demo else int(os.environ.get("LH_TELEMETRY_PORT", "36840"))
        if not args.demo and (not 0 < telemetry < 65536 or telemetry == port):
            raise ValueError()
    except ValueError:
        status.send("Stopped", error="Use a telemetry port from 1 to 65535 different from the page port.")
        return 1
    status.send("Starting")
    try:
        page = Page(port)
    except OSError:
        status.send("Stopped", error=f"Port {port} is busy. Another overlay may already be running.")
        return 1
    stop = threading.Event()
    forget = threading.Event()
    updates = deque(maxlen=1)
    with page:
        if args.app_child:
            worker(watch_parent, stop, page.redo, forget, updates, page.check)
        else:
            print(f"OBS Browser source {settings.address()}  |  Ctrl+C to stop", file=sys.stderr)
        server = worker(page.serve_forever, .05)
        try:
            stream(args, page, telemetry, stop, status, forget, updates)
        except KeyboardInterrupt:
            pass
        finally:
            stop.set()
            page.shutdown()
            server.join()
    status.send("Stopped")
    return 0
