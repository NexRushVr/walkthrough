"""Exercise the GUI's actual hidden child with loopback-only fake telemetry."""
from contextlib import contextmanager
import http.client
import io
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time

import pytest

from walkthrough.app.live import Overlay
from walkthrough.live.feed import HOST
from walkthrough.live.settings import Settings
from test_live_overlay import stations


@pytest.fixture
def overlay(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("LH_STEAM_CONFIG_DIR", str(tmp_path))
    monkeypatch.setenv("PYTHONPATH", str(Path(__file__).resolve().parents[1]))
    with socket.socket() as reserve:
        reserve.bind((HOST, 0))
        port = reserve.getsockname()[1]
        monkeypatch.setenv("WALKTHROUGH_LIVE_PORT", str(port))
    app = Overlay()
    try:
        yield app, port
    finally:
        app.stop()


# Every wait below ends as soon as its condition holds. The limits only bound a failure, so they are
# generous: on a busy PC a child start alone has taken more than ten seconds.
PATIENCE = 60


def wait(app, state, **details):
    until = time.monotonic()+PATIENCE
    while time.monotonic() < until:
        app.poll()
        if app.status["state"] == state and details.items() <= app.status.items():
            return
        assert app.child, app.notice
        time.sleep(.02)
    pytest.fail(f"Expected {state} {details}, got {app.status}")


class Viewer:
    """A Browser source. Like the page script, it connects again when the page ends a stream."""
    def __init__(self, port):
        self.port = port
        self.conn = self.stream = None

    def __enter__(self):
        return self

    def __exit__(self, *error):
        self.close()

    def close(self):
        for item in (self.stream, self.conn):
            if item is not None:
                item.close()
        self.conn = self.stream = None

    def lines(self, until):
        while time.monotonic() < until:
            try:
                if self.stream is None:
                    self.conn = http.client.HTTPConnection(HOST, self.port, timeout=10)
                    self.conn.request("GET", "/frames")
                    self.stream = self.conn.getresponse()
                if line := self.stream.readline():
                    yield line
                    continue
            except (OSError, http.client.HTTPException):
                pass
            # The page ends a stream whose picture is older than a second, and a busy child can be late.
            self.close()
            time.sleep(.05)

    def frame(self, match):
        for line in self.lines(time.monotonic()+PATIENCE):
            if line.startswith(b"data: "):
                geometry, commands = json.loads(line[6:])
                if match(geometry, commands):
                    return geometry, commands
        pytest.fail("No matching frame")


class FakeDriver:
    """Like openhouse: about 20 state lines a second to the newest client, stamped with the driver's own clock.

    While `line` is unset a connected client is dropped, like a driver that went away. The overlay is
    built for this stream: a single line is live for under half a second, and a client that hears nothing
    hangs up and dials again, so a test that sends one line races both.
    """
    def __init__(self):
        self.listener = socket.socket()
        self.listener.bind((HOST, 0))
        self.listener.listen()
        self.listener.settimeout(.05)
        self.port = self.listener.getsockname()[1]
        self.line = None
        self.sent = 0
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)
        self.thread.start()

    def __enter__(self):
        return self

    def __exit__(self, *error):
        self.stop.set()
        self.thread.join(10)

    def run(self):
        conn, start = None, time.perf_counter()
        while not self.stop.is_set():
            try:
                fresh, _ = self.listener.accept()  # also the pause between two lines
            except OSError:
                fresh = None
            if fresh is not None:
                if conn is not None:
                    conn.close()
                conn = fresh
            line = self.line
            if conn is not None:
                try:
                    if line is None:
                        raise ConnectionAbortedError()
                    conn.sendall(json.dumps(line(time.perf_counter()-start)).encode()+b"\n")
                    self.sent += 1
                except OSError:
                    conn.close()
                    conn = None
        if conn is not None:
            conn.close()
        self.listener.close()

    def wait_sent(self, lines):
        until, goal = time.monotonic()+PATIENCE, self.sent+lines
        while self.sent < goal:
            assert time.monotonic() < until, "The fake driver has no client"
            time.sleep(.02)


def test_demo_live_changes_busy_and_parent_eof(overlay, tmp_path):
    app, port = overlay
    app.start(demo=True)
    child = app.child
    wait(app, "Demo")
    second = Overlay()
    try:
        second.start(demo=True)
        wait(second, "Stopped")
        assert "busy" in second.notice and str(port) in second.notice
    finally:
        second.stop()
    with Viewer(port) as viewer:
        viewer.frame(lambda g, ops: "DEMO" in str(ops) and g["h"] == 552)
        app.configure(Settings("vertical", 90, 45, False))
        viewer.frame(lambda g, ops: g["h"] == 760 and g["w"] == 626)
        viewer.frame(lambda g, ops: "Stand still" not in str(ops))
        app.recalibrate()
        viewer.frame(lambda g, ops: "Stand still" in str(ops))
    assert not (tmp_path/"Walkthrough"/"live"/"calibration.json").exists()
    child.stdin.close()
    # The test closed the pipe itself, so the child must leave by its own way out, however long a busy PC takes.
    assert child.wait(timeout=PATIENCE) == 0
    wait(app, "Stopped")
    assert Overlay().options == app.options


def test_only_owner_controls_running_child(overlay, monkeypatch):
    owner, port = overlay
    other = Overlay()
    owner.start(demo=True)
    wait(owner, "Demo")
    try:
        with Viewer(port) as viewer:
            for busy in (False, True):
                if busy:
                    other.start(demo=True)
                    wait(other, "Stopped")
                    assert "busy" in other.notice
                    other.stop()
                other.configure(Settings("vertical", 90 if busy else 0))
                assert Settings.load() == other.options
                for _ in range(10):
                    geometry, _ = viewer.frame(lambda g, ops: True)
                    assert (geometry["w"], geometry["h"]) == (760, 552)
            # Even a failed disk write must not interrupt owner controls.
            def fail(self):
                raise OSError()

            monkeypatch.setattr(Settings, "save", fail)
            owner.configure(Settings("vertical", 0, 30))
            viewer.frame(lambda g, ops: g["h"] == 626)
            assert "save" in owner.notice and Settings.load() == other.options
    finally:
        other.stop()


def test_browser_alpha_and_live_switches(overlay, tmp_path):
    edge = os.environ.get("WALKTHROUGH_TEST_EDGE")
    if not edge:
        pytest.skip("Set WALKTHROUGH_TEST_EDGE to an Edge executable for the browser check")
    api = pytest.importorskip("playwright.sync_api")
    image = pytest.importorskip("PIL.Image")
    from walkthrough.live.scene import panel

    app, _ = overlay
    app.start(demo=True)
    wait(app, "Demo")
    with api.sync_playwright() as playwright:
        browser = playwright.chromium.launch_persistent_context(
            tmp_path / "edge", executable_path=edge, headless=True,
            args=["--disable-background-networking", "--no-first-run",
                  "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1"])
        try:
            page = browser.pages[0]
            page.goto(app.url)
            for layout, width, height in (("corner", 1920, 1080), ("vertical", 1080, 1920)):
                page.set_viewport_size(dict(width=width, height=height))
                for angle in (0, 90, 180, 270):
                    app.configure(Settings(layout, angle))
                    spec = panel(layout, angle)
                    page.wait_for_function("""spec => {
                        const canvas = document.querySelector("canvas");
                        const ctx = canvas.getContext("2d");
                        const m = ctx.getTransform();
                        return canvas.width === spec.w && canvas.height === spec.h &&
                            [m.a,m.b,m.c,m.d,m.e,m.f].every((x,i) => x === spec.matrix[i]) &&
                            ctx.getImageData(20,20,1,1).data[3] > 0;
                    }""", arg=spec, timeout=5000)
                    png = image.open(io.BytesIO(page.screenshot(omit_background=True)))
                    assert png.size == (width, height)
                    alpha = png.getchannel("A")
                    w = min(width*spec["vw"], height*spec["vh"])/100
                    h = w*spec["h"]/spec["w"]
                    right = width*(1-spec["right"]/100)
                    bottom = height*(1-spec["bottom"]/100)
                    expected = (right-w, bottom-h, right, bottom)
                    assert alpha.getbbox() == pytest.approx(expected, abs=1)
                    assert alpha.getpixel((0, 0)) == 0
        finally:
            browser.close()


def test_broken_recalibration_pipe_allows_restart(overlay):
    app, _ = overlay
    app.start(demo=True)
    wait(app, "Demo")
    child, reader = app.child, app.reader
    # Leave the GUI writer open across a real child exit, as on a crash
    # between the last poll and the recalibration click.
    child.terminate()
    child.wait(timeout=PATIENCE)
    # In a virtual environment the child is a launcher. Its Python process
    # can outlive it briefly and still accept a click before the pipe breaks.
    until = time.monotonic()+PATIENCE
    app.recalibrate()
    while not app.notice and time.monotonic() < until:
        time.sleep(.01)
        app.recalibrate()
    assert "calibration" in app.notice
    wait(app, "Stopped")
    assert app.child is None and not reader.is_alive()
    app.start(demo=True)
    wait(app, "Demo")


def test_reader_error_signals_eof():
    from queue import SimpleQueue
    from unittest.mock import MagicMock

    child, events = MagicMock(), SimpleQueue()
    child.stdout.__iter__.side_effect = OSError()
    Overlay.read(child, events)
    assert events.get_nowait() is None


def test_parent_exit_releases_page(overlay):
    app, _ = overlay
    parent = """
import os, time
from walkthrough.app.live import Overlay
app = Overlay()
app.start(demo=True)
end = time.monotonic() + 60
while time.monotonic() < end:
    app.poll()
    if app.status["state"] == "Demo":
        os._exit(0)
    time.sleep(.02)
os._exit(1)
"""
    subprocess.run([sys.executable, "-B", "-c", parent], check=True, timeout=90,
                   creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    # A second process must be able to own this exact address after EOF.
    end = time.monotonic() + PATIENCE
    while time.monotonic() < end:
        app.start(demo=True)
        while app.status["state"] == "Starting" and time.monotonic() < end:
            app.poll()
            time.sleep(.02)
        if app.status["state"] == "Demo":
            return
        app.stop()
    pytest.fail("Child retained the port after its parent exited")


@contextmanager
def live_window(tmp_path, width=1200, height=735, scale=1):
    pytest.importorskip("imgui_bundle")
    from imgui_bundle import imgui
    from walkthrough.app import theme
    from walkthrough.app.main import App

    app = App(tmp_path, tmp_path)
    app.tab = "Live overlay"
    context = imgui.create_context()
    try:
        io = imgui.get_io()
        io.set_ini_filename("")
        io.display_size = (width, height)
        theme.apply(scale)
        title = theme.load_fonts(scale)
        io.fonts.get_tex_data_as_rgba32()

        def render():
            app.expanded.add("Live overlay")
            imgui.new_frame()
            app.render(title)
            imgui.render()

        yield app, render
    finally:
        imgui.destroy_context(context)


def test_live_status_replaces_stillness_prompt_with_placement_help(overlay, tmp_path, monkeypatch):
    from walkthrough.live.scene import FLOOR_HELP

    with live_window(tmp_path) as (app, render):
        from imgui_bundle import imgui

        app.overlay.child = True
        monkeypatch.setattr(app.overlay, "poll", lambda: None)
        app.overlay.status = dict(state="LIVE", trackers=9, stations=1, calibrated=False, missing=[])
        lines = []
        text = imgui.text_wrapped

        def capture(line):
            lines.append(line)
            text(line)

        monkeypatch.setattr(imgui, "text_wrapped", capture)
        render()
        assert any("Stand still" in line for line in lines)
        app.overlay.status["guidance"] = " ".join(FLOOR_HELP)
        lines.clear()
        render()
        assert app.overlay.status["guidance"] in lines
        assert all("Stand still" not in line for line in lines)


@pytest.mark.parametrize("missing", [[], ["Right knee"]])
def test_stop_click_in_live_and_next_frame(overlay, tmp_path, monkeypatch, missing):
    from queue import SimpleQueue
    from unittest.mock import MagicMock

    with live_window(tmp_path) as (app, render):
        from imgui_bundle import imgui

        app.overlay.status = dict(state="LIVE", trackers=9-len(missing), stations=1,
                                  missing=missing, calibrated=not missing)
        app.overlay.child = child = MagicMock()
        app.overlay.reader = MagicMock()
        app.overlay.events = SimpleQueue()
        button = imgui.button
        centers = {}

        def locate(label, *args):
            clicked = button(label, *args)
            low, high = imgui.get_item_rect_min(), imgui.get_item_rect_max()
            centers[label] = ((low.x+high.x)/2, (low.y+high.y)/2)
            return clicked

        monkeypatch.setattr(imgui, "button", locate)
        render()
        io = imgui.get_io()
        io.add_mouse_pos_event(*centers["Stop"])
        render()
        io.add_mouse_button_event(0, True)
        render()
        io.add_mouse_button_event(0, False)
        render()
        wait(app.overlay, "Stopped")
        child.wait.assert_called_once()
        assert app.overlay.child is None and app.overlay.status == {"state": "Stopped"}
        centers.clear()
        render()
        assert "Start (live)" in centers and "Stop" not in centers


@pytest.mark.parametrize("width,height,scale", [(1200, 735, 2), (820, 500, 1.5), (820, 500, 2)])
@pytest.mark.parametrize("state", ["Stopped", "Demo", "LIVE"])
def test_live_button_bounds(overlay, tmp_path, monkeypatch, width, height, scale, state):
    pytest.importorskip("imgui_bundle")
    from imgui_bundle import imgui

    button = imgui.button
    bounds = {}
    full_labels = {"Start live": "Start (live)", "Demo": "Start demo (no trackers needed)",
                   "Recalibrate": "Recalibrate floor", "Forget floor": "Forget saved floor",
                   "Copy address": "Copy OBS address", "Preview": "Open preview in browser"}
    tooltips = []
    monkeypatch.setattr(imgui, "set_tooltip", tooltips.append)

    def measure(label, *args):
        result = button(label, *args)
        if label != "About":
            draw = imgui.get_window_draw_list()
            low, high = draw.get_clip_rect_min(), draw.get_clip_rect_max()
            a, b = imgui.get_item_rect_min(), imgui.get_item_rect_max()
            bounds[label] = (a.x, a.y, b.x, b.y)
            assert low.x <= a.x < b.x <= high.x
            if imgui.is_item_visible() and low.y <= a.y < b.y <= high.y:
                visible.add(full_labels.get(label, label))
            if scroll:
                imgui.set_scroll_y(imgui.get_scroll_max_y())
        return result

    monkeypatch.setattr(imgui, "button", measure)
    with live_window(tmp_path, width, height, scale) as (app, render):
        app.overlay.status = dict(state=state, trackers=11, stations=4, missing=[], calibrated=True)
        app.overlay.child = state != "Stopped"
        monkeypatch.setattr(app.overlay, "poll", lambda: None)
        for index, scroll in enumerate((False, False, True, True)):
            bounds.clear()
            visible = set()
            render()
            if not scroll:
                actions = ({"Start (live)", "Start demo (no trackers needed)"} if state == "Stopped"
                           else {"Stop", "Recalibrate floor", "Forget saved floor"})
                assert actions <= visible, bounds
            if index == 3:
                assert {"Copy OBS address", "Open preview in browser"} <= visible, bounds
            if (width, scale) == (820, 2) and index in (1, 3):
                short = ["Demo"] if state == "Stopped" else ["Recalibrate", "Forget floor"]
                for label in (["Copy address", "Preview"] if scroll else short):
                    left, top, right, bottom = bounds[label]
                    imgui.get_io().add_mouse_pos_event((left+right)/2, (top+bottom)/2)
                    tooltips.clear()
                    render()
                    assert full_labels[label] in tooltips


def test_forget_saved_floor_then_raised_stand(overlay, tmp_path, monkeypatch):
    from walkthrough.live import legs, settings
    from test_live_motion import calibrated, packet

    app, _ = overlay
    legs.save(calibrated()[0].reference)
    path = settings.folder() / "calibration.json"
    assert path.is_relative_to(tmp_path)
    original = path.read_bytes()

    def stand(t):
        # A rigid translation alone can pass the original stand
        # checks. Make this fit incompatible until Forget.
        row = packet(t, station=.60, floor=.12)
        for d in row["devices"]:
            if d["serial"] == "Head":
                d["p"][1] += .06
            d["role"] = d["serial"]
        return row

    with FakeDriver() as driver:
        monkeypatch.setenv("LH_TELEMETRY_PORT", str(driver.port))
        app.start()
        wait(app, "Waiting for openhouse")
        driver.line = stand
        wait(app, "LIVE", calibrated=False)
        driver.wait_sent(30)  # three times the half second a stand takes to fit
        wait(app, "LIVE", calibrated=False)
        assert path.read_bytes() == original
        # Forget while the driver is quiet, so the file stays away until the next stand.
        driver.line = None
        wait(app, "Paused")
        app.forget_floor()
        until = time.monotonic()+PATIENCE
        while path.exists() and time.monotonic() < until:
            time.sleep(.02)
        assert not path.exists()
        driver.line = stand
        wait(app, "LIVE", calibrated=True)
        assert legs.load()["floor"] == pytest.approx(.12)

    app.stop()
    saved = path.read_bytes()
    app.start(demo=True)
    wait(app, "Demo")
    assert app.send(b"forget")
    app.recalibrate()
    time.sleep(.15)
    app.stop()
    assert path.read_bytes() == saved


def lit_row(lit):
    def line(t):
        row = stations(t, [lit, False])
        row["devices"][0]["serial"] = "LHR-ABCDEF01"
        row["bases"][0]["serial"] = "LHB-ABCDEF01"
        row["devices"][0]["coverage"] = [dict(base="LHB-ABCDEF01", frames=int(lit))]
        return row
    return line


def test_fake_telemetry_drop_reconnect_and_stop(overlay, monkeypatch):
    app, port = overlay
    # A stream of standing poses lets the overlay find body parts after a moment. Keep the labels fixed.
    app.configure(Settings(detect=False))
    live = dict(state="LIVE", trackers=9, stations=1, calibrated=False, motion="balanced", detect=False,
                missing=["Waist", "Left knee", "Left foot", "Right knee", "Right foot"])
    with FakeDriver() as driver:
        monkeypatch.setenv("LH_TELEMETRY_PORT", str(driver.port))
        app.start()
        wait(app, "Waiting for openhouse")
        for lit in (True, False):
            if not lit:
                # A station counts as in view for one second after its last ray.
                time.sleep(1.1)
            driver.line = lit_row(lit)
            wait(app, "LIVE")
            assert app.status == live
            with Viewer(port) as viewer:
                _, ops = viewer.frame(lambda g, ops: f"{int(lit)} / 1 bases in view" in str(ops))
            assert "LHR-" not in str(ops) and "LHB-" not in str(ops)
            app.poll()
            assert app.status == live  # the stream keeps one LIVE row, whatever the test's own pace
            driver.line = None
            wait(app, "Paused")
        child = app.child
        app.stop()
        # The app ends a child that needs more than three seconds to leave, so the exit code is not checked here.
        assert child.poll() is not None and app.status["state"] == "Stopped"


def test_live_child_leaves_by_itself_when_its_owner_closes_the_pipe(overlay, monkeypatch):
    app, _ = overlay
    app.configure(Settings(detect=False))
    with FakeDriver() as driver:
        monkeypatch.setenv("LH_TELEMETRY_PORT", str(driver.port))
        app.start()
        driver.line = lit_row(True)
        wait(app, "LIVE")
        child = app.child
        child.stdin.close()
        assert child.wait(timeout=PATIENCE) == 0
        wait(app, "Stopped")


@pytest.mark.parametrize("legacy", [True, False])
def test_starting_keeps_latest_controls_until_child_ready(overlay, legacy):
    from queue import SimpleQueue
    from unittest.mock import Mock

    app, _ = overlay
    app.child = Mock()
    app.events = SimpleQueue()
    app.status = {"state": "Starting"}
    app.configure(Settings(turn=15))
    latest = Settings("vertical", 90, 30, False, "balanced" if legacy else "smooth")
    app.configure(latest)
    app.events.put({"state": "Starting"})
    app.poll()
    app.child.stdin.write.assert_not_called()
    ready = {"state": "Demo"}
    if not legacy:
        ready["motion"] = "balanced"
    app.events.put(ready)
    app.events.put(ready)
    app.poll()
    app.child.stdin.write.assert_called_once_with(latest.encode(legacy=legacy, include_detect=False) + b"\n")
    assert app.options == Settings.load() == latest


@pytest.mark.parametrize("demo, starting", [(True, True), (False, False)])
def test_beta5_motion_restarts_after_exit_with_latest_options(overlay, monkeypatch, demo, starting):
    from unittest.mock import MagicMock

    app, _ = overlay
    children = []
    app.wake = MagicMock()

    def launch(command, **kwargs):
        if children:
            children[0].stdin.close.assert_called_once()
            children[0].wait.assert_called_once()
        child = MagicMock(args=command)
        children.append(child)
        return child

    def read(child, events):
        events.put({"state": "Starting"})
        events.put({"state": "Demo" if demo else "Waiting for openhouse"})

    monkeypatch.setattr(subprocess, "Popen", launch)
    monkeypatch.setattr(app, "read", read)
    app.start(demo=demo)
    app.reader.join(timeout=2)
    original_queue = app.events
    if not starting:
        app.poll()
    latest = Settings("vertical", 90, 30, False, "smooth") if starting else Settings(motion="smooth")
    app.configure(latest)
    if starting:
        children[0].stdin.write.assert_not_called()
        app.poll()
    assert app.stopper is not None
    app.stopper.join(timeout=2)
    app.poll()
    assert len(children) == 2
    assert app.child is children[1]
    assert app.child.args[4:] == latest.arguments() + (["--demo"] if demo else [])
    assert app.child.args[app.child.args.index("--knees")+1] == "smooth"
    app.reader.join(timeout=2)
    assert app.events is not original_queue and app.wake.call_count == 4
    assert Settings.load() == latest
    children[0].terminate.assert_not_called()
    children[0].stdin.write.assert_not_called()


def test_new_controls_with_beta5_child(overlay):
    from unittest.mock import Mock

    app, _ = overlay
    app.child = Mock()
    app.status = {"state": "Demo"}
    try:
        app.configure(Settings("vertical", 90, 30, False))
        data = app.child.stdin.write.call_args.args[0]
        # The old decoder requires exactly these four fields.
        assert json.loads(data) == dict(layout="vertical", rotate=90, turn=30, hide_unseen=False)
        assert Settings.load() == app.options
        assert app.options.arguments()[-3:] == ["--knees", "balanced", "--show-all-stations"]
    finally:
        app.child = None


def test_motion_switch_keeps_same_child(overlay):
    app, _ = overlay
    app.start(demo=True)
    child = app.child
    wait(app, "Demo", motion="balanced")
    for mode in ("fast", "smooth", "balanced"):
        app.configure(Settings(motion=mode))
        wait(app, "Demo", motion=mode)
        assert app.child is child and Settings.load().motion == mode


def test_motion_combo_applies_and_remembers_choice(overlay, tmp_path, monkeypatch):
    with live_window(tmp_path) as (app, render):
        from imgui_bundle import imgui

        combo = imgui.combo
        selected = []

        def choose(label, index, items):
            result = combo(label, index, items)
            if label != "##motion":
                return result
            assert items == ["Fast", "Balanced", "Smooth"]
            selected.append(items[index])
            return True, 2

        monkeypatch.setattr(imgui, "combo", choose)
        render()
        render()
        assert selected == ["Balanced", "Smooth"]
        assert app.overlay.options.motion == Settings.load().motion == "smooth"


def test_settings_upgrade_and_cli(tmp_path, monkeypatch):
    from walkthrough.live import server
    from test_live_overlay import options

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    old = dict(layout="vertical", rotate=90, turn=30, hide_unseen=False)
    for row in (old, dict(old, motion="smooth")):
        decoded = Settings.decode(json.dumps(row))
        assert decoded.detect and decoded.turn == 30 and decoded.motion == row.get("motion", "balanced")
    for bad in [0, "yes", None]:
        with pytest.raises(ValueError):
            Settings.decode(json.dumps(dict(old, detect=bad)))
    assert not server.launch_options(options("--no-detect")).detect
    chosen = Settings(detect=False)
    chosen.save()
    assert Settings.load() == server.launch_options(options()) == chosen
    assert server.launch_options(options("--app-child", *chosen.arguments())) == chosen
    assert "--no-detect" not in chosen.arguments(child=True)


def test_detection_switch_keeps_the_running_overlay(overlay, monkeypatch):
    from test_live_worn import packet

    app, _ = overlay
    app.configure(Settings(detect=False))
    with FakeDriver() as driver:
        monkeypatch.setenv("LH_TELEMETRY_PORT", str(driver.port))
        app.start()
        child = app.child
        wait(app, "Waiting for openhouse", detect=False)
        driver.line = lambda t: dict(packet(t), type="state")
        wait(app, "LIVE", detect=False)
        missing = app.status["missing"]
        assert "Head" in missing
        app.configure(Settings())
        wait(app, "LIVE", detect=True)
        wait(app, "LIVE", missing=[])
        app.configure(Settings(detect=False))
        wait(app, "LIVE", detect=False)
        wait(app, "LIVE", missing=missing)
        assert app.child is child and not Settings.load().detect


def test_detection_checkbox_applies_and_saves(overlay, tmp_path, monkeypatch):
    with live_window(tmp_path) as (app, render):
        from imgui_bundle import imgui

        checkbox = imgui.checkbox
        values = []
        hints = []
        text_disabled = imgui.text_disabled

        def hint(text):
            hints.append(text)
            text_disabled(text)

        def choose(text, value):
            result = checkbox(text, value)
            if text == "Find body parts from how trackers are worn":
                values.append(value)
                return True, False
            return result

        monkeypatch.setattr(imgui, "checkbox", choose)
        monkeypatch.setattr(imgui, "text_disabled", hint)
        render()
        render()
        assert values == [True, False]
        assert not app.overlay.options.detect and not Settings.load().detect
        assert any("Face forward" in line and len(line) < 60 for line in hints)


def test_tracker_instructions_explain_how_to_retry():
    guide = (Path(__file__).resolve().parents[1] / "docs/live-overlay.md").read_text(encoding="utf-8").lower()
    assert "off and back on" in guide and "lift each foot" in guide


def test_saved_off_precedes_first_child_frame_and_owner_poll(overlay, monkeypatch):
    app, _ = overlay
    app.configure(Settings(detect=False))
    assert Settings.load() == app.options
    # A silent fake driver. Without it the child would dial whatever the machine has on the telemetry port.
    with socket.socket() as driver:
        driver.bind((HOST, 0))
        driver.listen()
        driver.settimeout(60)
        monkeypatch.setenv("LH_TELEMETRY_PORT", str(driver.getsockname()[1]))
        app.start()
        assert app.events.get(timeout=60)["state"] == "Starting"
        first = app.events.get(timeout=60)
        assert first["state"] == "Waiting for openhouse"
        assert not first["detect"]
        driver.accept()[0].close()  # the child listens to this test's driver and to no other


def test_an_ended_overlay_may_take_its_time_on_a_busy_pc(overlay):
    """Windows can need several seconds to finish a process that was ended. That is no failed stop."""
    app, _ = overlay

    class Child:
        """Never closes on its own, and is gone five seconds after it was ended."""
        stdin = io.BytesIO()
        ended = False

        def wait(self, timeout):
            if not self.ended or timeout < 5:
                raise subprocess.TimeoutExpired('overlay', timeout)

        def terminate(self):
            self.ended = True

    app.child, app.reader, app.diagnostics = Child(), None, None
    app.stop()
    assert app.child is None and app.status == {'state': 'Stopped'} and not app.notice
