"""Control a local overlay independently of the current report."""
import json
from queue import Empty, SimpleQueue
import subprocess
import sys
from threading import Thread
from time import monotonic
import webbrowser

from walkthrough.live.scene import panel
from walkthrough.live.settings import address, LAYOUTS, PORT_ERROR, ROTATIONS, Settings


class Overlay:
    def __init__(self):
        self.options = Settings.load()
        self.child = None
        self.status = {"state": "Stopped"}
        self.notice = ""
        self.copied_until = 0
        try:
            self.url = address()
        except ValueError:
            self.url = ""
            self.notice = PORT_ERROR

    def start(self, demo=False):
        if self.child or not self.url:
            return
        command = [sys.executable, "-m", "walkthrough", "live", "--app-child", *self.options.arguments()]
        if demo:
            command.append("--demo")
        try:
            self.child = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                          stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except OSError:
            self.notice = "Could not start the overlay. Check your Walkthrough installation."
            return
        self.notice = ""
        self.status = {"state": "Starting"}
        self.events = SimpleQueue()
        self.reader = Thread(target=self.read, args=(self.child, self.events), daemon=True)
        self.reader.start()

    @staticmethod
    def read(child, events):
        try:
            with child.stdout:
                for line in child.stdout:
                    try:
                        row = json.loads(line)
                        if isinstance(row, dict) and "state" in row:
                            events.put(row)
                    except ValueError:
                        continue
        except OSError:
            pass
        finally:
            events.put(None)

    def poll(self):
        while self.child:
            try:
                row = self.events.get_nowait()
            except Empty:
                return
            if row is None:
                if self.status["state"] != "Stopped":
                    self.notice = "The overlay stopped unexpectedly. Try starting it again."
                self.stop()
                return
            self.status = row
            if "error" in row:
                self.notice = row["error"]

    def stop(self):
        if self.child:
            # Closing the writer is also the child's parent-death signal.
            try:
                self.child.stdin.close()
            except OSError:
                # close() can retry a buffered write after a failed flush.
                pass
            try:
                self.child.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.child.terminate()
                self.child.wait()
            self.reader.join()
            self.child = None
        self.status = {"state": "Stopped"}

    def send(self, message):
        try:
            self.child.stdin.write(message + b"\n")
            self.child.stdin.flush()
            return True
        except (OSError, ValueError):
            return False

    def recalibrate(self):
        if self.child and not self.send(b"c"):
            self.notice = "Could not request calibration. Check that the overlay is running."

    def forget_floor(self):
        if self.child and self.status["state"] != "Demo":
            self.notice = "" if self.send(b"forget") else "Could not request a fresh floor fit."

    def configure(self, options):
        if options == self.options:
            return
        if self.child and not self.send(options.encode()):
            self.notice = "Could not update the overlay. Check that it is running."
            return
        self.options = options
        try:
            options.save()
        except OSError:
            self.notice = "Could not save the overlay settings. Check your local app data folder."

    def preview(self):
        try:
            if webbrowser.open(self.url):
                return
        except (OSError, webbrowser.Error):
            pass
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
        imgui.set_next_item_width(width)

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
    imgui.pop_text_wrap_pos()
    toggle = "Hide base stations not seen this session"
    if imgui.calc_text_size(toggle).x + imgui.get_frame_height() + imgui.get_style().item_inner_spacing.x > available:
        toggle = "Hide base stations\nnot seen this session"
    _, hide = imgui.checkbox(toggle, options.hide_unseen)
    imgui.end_group()
    overlay.configure(Settings(LAYOUTS[layout], ROTATIONS[rotation], step*15 if changed else options.turn, hide))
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


def _continue_row(text, *, button=False):
    """Only join the previous item if this whole item fits before the scrollbar."""
    from imgui_bundle import imgui

    style = imgui.get_style()
    width = imgui.calc_text_size(text).x + (2*style.frame_padding.x if button else 0)
    right = imgui.get_cursor_screen_pos().x + imgui.get_content_region_avail().x
    if imgui.get_item_rect_max().x + style.item_spacing.x + width <= right:
        imgui.same_line()


def _action(label, short, *, join=False):
    from imgui_bundle import imgui

    width = imgui.calc_text_size(label).x + 2*imgui.get_style().frame_padding.x
    shown = label if width <= imgui.get_content_region_avail().x else short
    if join:
        _continue_row(shown, button=True)
    clicked = imgui.button(shown)
    if shown != label and imgui.is_item_hovered(imgui.HoveredFlags_.allow_when_disabled):
        imgui.set_tooltip(label)
    return clicked


def draw(app):
    from imgui_bundle import imgui
    from . import theme

    overlay = app.overlay
    intro = "Show your trackers and base stations live over your stream or recording in OBS."
    # Keep the running actions above the fold even when the introduction
    # and status details would each wrap to several lines.
    compact = imgui.get_content_region_avail().x < 14*imgui.get_font_size()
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
            _continue_row(details)
            imgui.text_wrapped(details)
    elif state in ("Waiting for openhouse", "Paused", "Demo"):
        details = {"Waiting for openhouse": "No telemetry yet. Start SteamVR with openhouse.",
                   "Paused": "Telemetry dropped. Waiting to reconnect.",
                   "Demo": "Synthetic walk. Stop the demo before starting live."}[state]
        if not compact:
            imgui.same_line()
            imgui.text_wrapped(details)
    if overlay.child:
        if imgui.button("Stop"):
            overlay.stop()
            return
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
        return
    if compact and details:
        imgui.text_wrapped(details)
    if overlay.notice:
        imgui.push_text_wrap_pos(0)
        imgui.text_colored(theme.WARN, overlay.notice)
        imgui.pop_text_wrap_pos()
    if state == "LIVE":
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
    imgui.spacing()
    imgui.separator_text("Panel settings")
    _controls(overlay)
    imgui.spacing()
    imgui.separator_text("OBS Browser source")
    dimensions = "1920 x 1080" if overlay.options.layout == "corner" else "1080 x 1920"
    imgui.text_colored(theme.ACCENT, overlay.url)
    details = f"{dimensions}  /  30 FPS"
    _continue_row(details)
    imgui.text_unformatted(details)
    imgui.begin_disabled(not overlay.url)
    if _action("Copy OBS address", "Copy address"):
        imgui.set_clipboard_text(overlay.url)
        overlay.copied_until = monotonic()+2
    imgui.end_disabled()
    imgui.begin_disabled(not ready)
    if _action("Open preview in browser", "Preview", join=True):
        overlay.preview()
    imgui.end_disabled()
    if monotonic() < overlay.copied_until:
        _continue_row("Copied")
        imgui.text_colored(theme.GOOD, "Copied")
    imgui.spacing()
    if imgui.collapsing_header("Step by step: add it to OBS"):
        _instructions()
