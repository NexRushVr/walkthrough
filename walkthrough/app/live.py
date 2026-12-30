"""Control a local overlay independently of the current report."""
import json
import os
from queue import Empty
import subprocess
import sys
from threading import Thread
from time import monotonic
import webbrowser

from walkthrough.live.scene import panel
from walkthrough.live.settings import address, LAYOUTS, MOTIONS, PORT_ERROR, ROTATIONS, Settings

from . import safety
from .redraw import EventQueue


class Overlay:
    def __init__(self, notify=None, *, wake=None):
        self.notify = notify
        self.wake = wake
        self.notice = ""
        self.options = safety.guard(self, "overlay", Settings.load) or Settings()
        self.launch_options = self.options
        self.child = self.reader = self.diagnostics = self.stopper = None
        self.bad_rows = 0
        self.status = {"state": "Stopped"}
        self.copied_until = 0
        self.copied_dock = False
        try:
            self.url = address()
        except ValueError as error:
            self.show_error(safety.failure("overlay", error))
            self.url = ""
            self.notice = PORT_ERROR

    def show_error(self, message):
        self.notice = message
        if self.notify:
            self.notify(message)

    @safety.action("overlay")
    def start(self, demo=False):
        if self.child or not self.url:
            return
        # The overlay's own entry point: the same arguments as `walkthrough live`, without the report commands.
        command = [sys.executable, "-m", "walkthrough.live", "--app-child", *self.options.arguments(child=True)]
        if demo:
            command.append("--demo")
        # Older children ignore this launch choice and still accept the
        # existing command line. Later controls use the negotiated pipe.
        # The hide switch is for the child's own log entries. It cannot change while an overlay runs.
        env = dict(os.environ, WALKTHROUGH_LIVE_DETECT="1" if self.options.detect else "0",
                   **{safety.HIDE_VARIABLE: "1" if safety.ids_hidden() else "0"})
        try:
            self.child = subprocess.Popen(command, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                          stderr=subprocess.PIPE, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError as error:
            self.show_error(safety.failure("overlay", error))
            self.notice = "Could not start the overlay. Check your Walkthrough installation."
            return
        self.notice = ""
        self.status = {"state": "Starting"}
        self.launch_options = self.options
        self.bad_rows = 0
        self.reader = self.diagnostics = None
        try:
            self.events = EventQueue(self.wake)
            reader = Thread(target=self.read, args=(self.child, self.events), daemon=True)
            reader.start()
            self.reader = reader
            diagnostics = Thread(target=self._stderr, args=(self.child,), daemon=True)
            diagnostics.start()
            self.diagnostics = diagnostics
        except (Exception, SystemExit):
            self.stop()
            raise

    @staticmethod
    def _stderr(child):
        # Also retain interpreter errors that happen before the child's CLI loads.
        tail = b""
        with child.stderr:
            for chunk in child.stderr:
                tail = (tail + chunk)[-65536:]
        if tail:
            safety.record("overlay child stderr", RuntimeError(tail.decode("utf-8", "replace")))

    @staticmethod
    def read(child, events):
        try:
            with child.stdout:
                for line in child.stdout:
                    try:
                        row = json.loads(line)
                        if not isinstance(row, dict) or "state" not in row:
                            raise ValueError("Invalid overlay status")
                        events.put(row)
                    except ValueError as error:
                        events.put(error)
        except (Exception, SystemExit) as error:
            safety.record("overlay reader", error)
        finally:
            events.put(None)

    @staticmethod
    def _validate(row):
        if isinstance(row, ValueError):
            raise row
        state = row["state"]
        if state not in ("Starting", "Stopped", "Demo", "LIVE", "Paused", "Waiting for openhouse"):
            raise ValueError("Unknown overlay state")
        if "check" in row:
            check = row["check"]
            if not (isinstance(check, dict) and check.get("kind") in ("running", "ready", "fix", "unknown")
                    and isinstance(check.get("title"), str) and type(check.get("remaining")) is int
                    and 0 <= check["remaining"] <= 20 and isinstance(check.get("lines"), list)
                    and len(check["lines"]) <= 3 and all(isinstance(x, str) for x in check["lines"])):
                raise ValueError("Incomplete stream check")
        if state == "LIVE" and not (
                type(row.get("trackers")) is int and type(row.get("stations")) is int
                and isinstance(row.get("missing"), list) and all(isinstance(x, str) for x in row["missing"])
                and isinstance(row.get("calibrated"), bool) and isinstance(row.get("guidance", ""), str)):
            raise ValueError("Incomplete live status")

    @safety.action("overlay")
    def poll(self):
        if self.stopper is not None:
            if not self.stopper.is_alive():
                self.stopper = None
                self._finish_stop()
                if self.stopped and self.restart_demo is not None:
                    self.start(demo=self.restart_demo)
            return
        while self.child:
            try:
                row = self.events.get_nowait()
            except Empty:
                return
            if row is None:
                self.show_error("The overlay stopped unexpectedly. Try starting it again.")
                safety.record("overlay", RuntimeError("Unexpected end of status stream"))
                self.request_stop()
                return
            try:
                self._validate(row)
            except ValueError as error:
                self.bad_rows += 1
                if self.bad_rows == 1:
                    self.show_error(safety.failure("overlay", error))
                continue
            if self.bad_rows and self.notice == safety.MESSAGES["overlay"]:
                self.notice = ""
            self.bad_rows = 0
            if "error" in row:
                self.show_error(safety.failure("overlay", RuntimeError(row["error"])))
                # The child's port conflict notice is useful beside the OBS address.
                port = self.url.rsplit(":", 1)[-1].strip("/")
                busy = f"Port {port} is busy. Another overlay may already be running."
                if row["error"] == busy:
                    self.notice = busy
            if row["state"] == "Stopped":
                self.request_stop()
                return
            starting = self.status["state"] == "Starting"
            self.status = row
            if starting and row["state"] != "Starting" and (
                    self.options != self.launch_options or row.get("detect", self.options.detect) != self.options.detect):
                self._apply(self.options)
                if self.stopper is not None:
                    return

    def _close_child(self):
        # Only this worker touches the pipes during Stop. The frame thread
        # keeps ownership of the child and publishes the outcome in poll.
        child = self.child
        self.stop_error = None
        self.stopped = False
        try:
            try:
                child.stdin.close()
                child.wait(timeout=3)
            except Exception as error:
                if not isinstance(error, subprocess.TimeoutExpired):
                    self.stop_error = safety.failure("overlay", error)
                child.terminate()
                child.wait(timeout=15)  # over at once, except on a very busy PC
            self.stopped = True
            for thread in (self.reader, self.diagnostics):
                if thread is not None:
                    thread.join(timeout=1)
        except (Exception, SystemExit) as error:
            self.stop_error = safety.failure("overlay", error)

    def _finish_stop(self):
        if self.stopped:
            self.child = None
            self.status = {"state": "Stopped"}
        else:
            self.status = {"state": "Stop failed"}
        if self.stop_error:
            self.show_error(self.stop_error)

    @safety.action("overlay")
    def request_stop(self, *, restart=False):
        if self.child and self.stopper is None:
            worker = Thread(target=self._close_child, name="walkthrough-overlay-stop", daemon=True)
            worker.start()
            self.stopper = worker
            self.restart_demo = (self.status["state"] == "Demo") if restart else None
            self.status = {"state": "Stopping..."}

    @safety.action("overlay")
    def stop(self):
        """Bounded shutdown or launch rollback. Frame handlers use request_stop."""
        if not self.child:
            return
        if self.stopper is None:
            self._close_child()
        else:
            self.stopper.join(timeout=4)
            if self.stopper.is_alive():
                self.child.terminate()
                return
            self.stopper = None
        self._finish_stop()

    @safety.action("overlay")
    def send(self, message):
        if self.stopper is not None:
            return False
        self.child.stdin.write(message + b"\n")
        self.child.stdin.flush()
        return True

    @safety.action("overlay")
    def check(self):
        if not self.child:
            self.start()
        if self.child and self.status["state"] != "Demo" and not self.send(b"check"):
            self.notice = "Could not start the check. Try restarting the overlay."

    @safety.action("overlay")
    def recalibrate(self):
        if self.child and not self.send(b"c"):
            self.notice = "Could not request calibration. Check that the overlay is running."

    @safety.action("overlay")
    def forget_floor(self):
        if self.child and self.status["state"] != "Demo":
            self.notice = "" if self.send(b"forget") else "Could not request a fresh floor fit."

    def _apply(self, options):
        # Older children accept --knees at launch but only four display
        # fields over the pipe. New children report their active mode.
        legacy = "motion" not in self.status
        if legacy and options.motion != self.launch_options.motion:
            self.request_stop(restart=True)
            return self.stopper is not None
        if self.send(options.encode(legacy=legacy, include_detect="detect" in self.status)):
            return True
        self.notice = "Could not update the overlay. Check that it is running."
        return False

    @safety.action("overlay")
    def configure(self, options):
        if options == self.options or self.stopper is not None:
            return
        # While Starting, keep only the latest choices. The first ready
        # status tells poll which settings the child can read.
        if self.child and self.status["state"] != "Starting" and not self._apply(options):
            return
        self.options = options
        try:
            options.save()
        except OSError as error:
            self.show_error(safety.failure("overlay", error))
            self.notice = "Could not save the overlay settings. Check your local app data folder."

    @safety.action("overlay")
    def copy_address(self, *, dock=False):
        from imgui_bundle import imgui

        imgui.set_clipboard_text(self.url + ("dock" if dock else ""))
        self.copied_dock = dock
        self.copied_until = monotonic()+2

    @safety.action("overlay")
    def preview(self):
        try:
            if not webbrowser.open(self.url):
                raise webbrowser.Error("No browser available")
        except (OSError, webbrowser.Error) as error:
            self.show_error(safety.failure("overlay", error))
            self.notice = "Could not open the preview. Copy the OBS address into your browser."


def _placement(options):
    """A scaled scene outline shows the part of the picture the panel will cover."""
    from imgui_bundle import IM_COL32, imgui

    size = imgui.get_font_size()
    w, h = (16, 9) if options.layout == "corner" else (9, 16)
    scale = min(imgui.get_content_region_avail().x/w, 9*size/h)
    frame = panel(options.layout, options.rotate)
    p = imgui.get_cursor_screen_pos()
    width, height = w*scale, h*scale
    right = p.x + width*(1-frame["right"]/100)
    bottom = p.y + height*(1-frame["bottom"]/100)
    pw = min(width*frame["vw"], height*frame["vh"])/100
    ph = pw*frame["h"]/frame["w"]
    draw = imgui.get_window_draw_list()
    draw.add_rect_filled(p, (p.x+width, p.y+height), IM_COL32(29, 37, 53, 255), 4)
    draw.add_rect(p, (p.x+width, p.y+height), IM_COL32(76, 91, 116, 255), 4)
    draw.add_rect_filled((right-pw, bottom-ph), (right, bottom), IM_COL32(110, 168, 255, 210), 3)
    imgui.dummy((width, height))


def _controls(overlay):
    from imgui_bundle import imgui

    options = overlay.options
    size = imgui.get_font_size()
    available = imgui.get_content_region_avail().x
    wide = available > 55*size
    imgui.begin_group()
    inline = available >= 20*size
    width = min(24*size, available - (9*size if inline else 0))

    def label(text):
        imgui.align_text_to_frame_padding()
        imgui.text_unformatted(text)
        if inline:
            imgui.same_line(9*size + imgui.get_style().window_padding.x)
        imgui.set_next_item_width(min(width, imgui.get_content_region_avail().x))

    label("Layout")
    _, layout = imgui.combo("##layout", LAYOUTS.index(options.layout),
                            ["Corner, bottom right", "Vertical, for portrait scenes"])
    label("Rotate panel")
    _, rotation = imgui.combo("##rotation", ROTATIONS.index(options.rotate), ["0", "90", "180", "270"])
    imgui.push_text_wrap_pos(0)
    imgui.text_disabled("Use 90 or 270 if your camera is turned sideways.")
    label("View turn")
    changed, step = imgui.slider_int("##turn", round(options.turn/15) % 24, 0, 23, f"{options.turn} degrees",
                                     imgui.SliderFlags_.no_input)
    imgui.text_disabled("Turn the room to match your camera. The text stays put.")
    label("Motion")
    _, motion = imgui.combo("##motion", MOTIONS.index(options.motion), [m.title() for m in MOTIONS])
    imgui.text_disabled("Fast lags least but can jitter. Balanced is the default. Smooth is steadiest, about 50 ms behind.")
    imgui.pop_text_wrap_pos()

    def checkbox(first, second, value):
        text = first + " " + second
        if imgui.calc_text_size(text).x + imgui.get_frame_height() + imgui.get_style().item_inner_spacing.x > available:
            text = first + "\n" + second
        return imgui.checkbox(text, value)[1]

    hide = checkbox("Hide base stations", "not seen this session", options.hide_unseen)
    detect = checkbox("Find body parts from", "how trackers are worn", options.detect)
    imgui.push_text_wrap_pos(0)
    imgui.text_disabled("Face forward with your feet and hands apart.")
    imgui.pop_text_wrap_pos()
    imgui.end_group()
    overlay.configure(Settings(LAYOUTS[layout], ROTATIONS[rotation], step*15 if changed else options.turn,
                               hide, MOTIONS[motion], detect))
    if wide:
        imgui.same_line(38*size)
        _placement(overlay.options)


def _instructions():
    from imgui_bundle import imgui

    steps = (
        "Start SteamVR with openhouse and turn on your trackers. For a demo, skip this step.",
        "Press Start (live) or Start demo. Wait for LIVE or Demo, then press Copy OBS address.",
        "In OBS choose Sources > + > Browser > Create new. Name it Room tracking.",
        "Untick Local file. Paste the copied address into URL.",
        "Set Width and Height to 1920 x 1080 for Corner or 1080 x 1920 for Vertical.",
        "Enable Use custom frame rate and set FPS to 30. Turn on Shutdown source when not visible. Click OK.",
        "Move Room tracking above your game or camera capture. Right-click it and choose Transform > Fit to Screen.",
        "A floor fit needs your head, waist, both knees and both feet. With fewer trackers you still see "
        "dots and coverage lines. Move a tracked hand or foot to check the picture and skip the fit.",
        "With all six roles tracked, stand still with both feet flat until the prompt clears. Lift one knee "
        "and check that it moves in OBS.",
    )
    for number, step in enumerate(steps, 1):
        imgui.text_wrapped(f"{number}. {step}")
    imgui.spacing()
    imgui.text_wrapped("If the page is blank, refresh the Browser source once.")
    imgui.text_wrapped("Before you record without it, hide the source or switch scenes.")


def _compact():
    from imgui_bundle import imgui

    return imgui.get_main_viewport().work_size.y < 13 * imgui.get_font_size()


def _action(label, short, *, join=False):
    from imgui_bundle import imgui
    from . import theme

    width = imgui.calc_text_size(label).x + 2*imgui.get_style().frame_padding.x
    shown = label if not _compact() and width <= imgui.get_content_region_avail().x else short
    if join:
        theme.continue_row(shown, button=True)
    clicked = imgui.button(shown)
    if shown != label and imgui.is_item_hovered(imgui.HoveredFlags_.allow_when_disabled):
        imgui.set_tooltip(label)
    return clicked


def draw(app):
    if app.brief or _status(app):  # The card already shows the state with its buttons.
        _setup(app)


def _status(app):
    """State, start and stop. Returns whether the settings below still match that state."""
    from imgui_bundle import imgui
    from . import theme

    overlay = app.overlay
    intro = "Show your trackers and base stations live over your stream or recording in OBS."
    # Keep the running actions above the fold even when the introduction
    # and status details would each wrap to several lines.
    compact = _compact() or imgui.get_content_region_avail().x < 14*imgui.get_font_size()
    if not compact:
        imgui.text_wrapped(intro)
        imgui.spacing()
    state = overlay.status["state"]
    ready = state in ("LIVE", "Demo", "Waiting for openhouse", "Paused")
    color = {"LIVE": theme.GOOD, "Demo": theme.ACCENT, "Paused": theme.WARN,
             "Waiting for openhouse": theme.WARN}.get(state, (.7, .74, .82, 1))
    p = imgui.get_cursor_screen_pos()
    r = imgui.get_font_size()*.35
    imgui.get_window_draw_list().add_circle_filled((p.x+r, p.y+1.5*r), r, imgui.get_color_u32(color))
    imgui.dummy((2*r, 2*r))
    imgui.same_line()
    imgui.push_text_wrap_pos(0)
    imgui.text_colored(color, state)
    imgui.pop_text_wrap_pos()
    details = ""
    if state == "LIVE":
        details = f'{overlay.status["trackers"]} trackers, {overlay.status["stations"]} base stations'
        if not compact:
            theme.continue_row(details)
            imgui.text_wrapped(details)
    elif state in ("Waiting for openhouse", "Paused", "Demo"):
        details = {"Waiting for openhouse": "No telemetry yet. Start SteamVR with openhouse.",
                   "Paused": "Telemetry dropped. Waiting to reconnect.",
                   "Demo": "Synthetic walk. Stop the demo before starting live."}[state]
        if not compact:
            imgui.same_line()
            imgui.text_wrapped(details)
    if overlay.stopper is not None:
        return False
    if overlay.child:
        if imgui.button("Stop"):
            overlay.request_stop()
            return False
        imgui.begin_disabled(not ready)
        if _action("Recalibrate floor", "Recalibrate", join=True):
            overlay.recalibrate()
        imgui.end_disabled()
        imgui.begin_disabled(not ready or state == "Demo")
        if _action("Forget saved floor", "Forget floor", join=True):
            overlay.forget_floor()
        imgui.end_disabled()
    else:
        imgui.begin_disabled(not overlay.url)
        if _action("Start (live)", "Start live"):
            overlay.start()
        if _action("Start demo (no trackers needed)", "Demo", join=True):
            overlay.start(demo=True)
        imgui.end_disabled()
    if overlay.status["state"] != state:
        return False
    if compact and details:
        imgui.text_wrapped(details)
    if overlay.notice:
        imgui.push_text_wrap_pos(0)
        imgui.text_colored(theme.WARN, overlay.notice)
        imgui.pop_text_wrap_pos()
    check = overlay.status.get("check")
    if check:
        imgui.separator_text(check["title"])
        for line in check["lines"]:
            imgui.text_wrapped(line)
        if check["remaining"]:
            imgui.progress_bar(1-check["remaining"]/20, (-1, 0), f'{check["remaining"]} s')
    elif state == "LIVE":
        if overlay.status["missing"]:
            imgui.text_wrapped("Missing for floor fit - " + ", ".join(overlay.status["missing"]))
        elif overlay.status.get("guidance"):
            imgui.text_wrapped(overlay.status["guidance"])
        elif not overlay.status["calibrated"]:
            imgui.text_wrapped("Stand still with both feet flat until the floor fit is ready.")
        else:
            imgui.text_wrapped("Floor fitted. Lift a knee to check the preview.")
    if compact:
        imgui.text_wrapped(intro)
    if state in ("Stopped", "LIVE", "Paused", "Waiting for openhouse") and not (check and check["remaining"]):
        if _action("Check before stream", "Check now"):
            overlay.check()
    return True


def _setup(app):
    from imgui_bundle import imgui
    from . import theme

    overlay = app.overlay
    state = overlay.status["state"]
    ready = state in ("LIVE", "Demo", "Waiting for openhouse", "Paused")
    if app.brief and overlay.child and overlay.stopper is None:
        imgui.begin_disabled(not ready or state == "Demo")
        if _action("Forget saved floor", "Forget floor"):
            overlay.forget_floor()
        imgui.end_disabled()
    imgui.spacing()
    imgui.separator_text("Private check")
    imgui.text_wrapped("The check takes 20 seconds. Count your trackers too. Only those the overlay has seen can be checked.")
    imgui.text_wrapped("In OBS, paste this address in Docks > Custom Browser Docks. Keep the dock out of your capture.")
    imgui.begin_disabled(not overlay.url)
    if _action("Copy private dock address", "Copy dock"):
        overlay.copy_address(dock=True)
    imgui.end_disabled()
    if overlay.copied_dock and monotonic() < overlay.copied_until:
        theme.continue_row("Copied")
        imgui.text_colored(theme.GOOD, "Copied")
    imgui.spacing()
    imgui.separator_text("Panel settings")
    _controls(overlay)
    imgui.spacing()
    imgui.separator_text("OBS Browser source")
    dimensions = "1920 x 1080" if overlay.options.layout == "corner" else "1080 x 1920"
    imgui.text_colored(theme.ACCENT, overlay.url)
    details = f"{dimensions}  /  30 FPS"
    theme.continue_row(details)
    imgui.text_unformatted(details)
    imgui.begin_disabled(not overlay.url)
    if _action("Copy OBS address", "Copy address"):
        overlay.copy_address()
    imgui.end_disabled()
    imgui.begin_disabled(not ready)
    if _action("Open preview in browser", "Preview", join=True):
        overlay.preview()
    imgui.end_disabled()
    if not overlay.copied_dock and monotonic() < overlay.copied_until:
        theme.continue_row("Copied")
        imgui.text_colored(theme.GOOD, "Copied")
    imgui.spacing()
    if imgui.collapsing_header("Step by step: add it to OBS"):
        _instructions()
