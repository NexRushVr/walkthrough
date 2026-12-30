"""Coordinate GLFW wakeups with the desktop event loop and window lifetime."""

from contextlib import suppress
from queue import SimpleQueue
from threading import Lock
from time import monotonic


class Wake:
    """Coalesce notifications. Detaching waits for any in-flight post before GLFW teardown."""

    def __init__(self):
        self._lock = Lock()
        self._post = None
        self._pending = False

    def attach(self, post):
        with self._lock:
            self._post = post

    def __call__(self):
        with self._lock:
            if not self._pending and self._post:
                # The periodic poll still delivers the message if GLFW cannot post.
                with suppress(Exception):
                    self._post()
            self._pending = True

    def take(self):
        with self._lock:
            pending, self._pending = self._pending, False
            return pending


class EventQueue(SimpleQueue):
    def __init__(self, wake):
        super().__init__()
        self.wake = wake

    def put(self, item):
        super().put(item)
        if self.wake:
            self.wake()


class Redraw:
    IDLE = .25
    ACTIVE = 1 / 60

    def __init__(self):
        self.dirty = True
        self.until = 0
        self.last = 0

    def input(self, now):
        self.dirty = True
        # Finish queued ImGui input, keyboard navigation, hover delays and popup fades.
        self.until = now + .5

    def delay(self, now, app, active, minimized):
        if minimized:
            return self.IDLE
        if self.dirty:
            return 0
        working = (app.busy or app.dialog is not None or app.overlay.stopper is not None
                   or (app._radio is not None and app._radio.loading is not None))
        interval = self.ACTIVE if working or active or now < self.until else self.IDLE
        if getattr(app, 'player', None) and app.player.playing:
            # A 16 ms wait can take two Windows timer ticks. Allow for that and the next buffer swap.
            interval = 1 / 90
        deadline = self.last + interval
        if app.tab == 'Live overlay' and self.last < app.overlay.copied_until:
            deadline = min(deadline, app.overlay.copied_until)
        return max(0, deadline - now)

    def listen(self, glfw, window):
        def hook(set_callback):
            def on_input(*args):
                self.input(monotonic())
                if previous:
                    previous(*args)

            previous = set_callback(window, on_input)

        for callback in (glfw.set_key_callback, glfw.set_char_callback, glfw.set_mouse_button_callback,
                         glfw.set_cursor_pos_callback, glfw.set_scroll_callback, glfw.set_window_size_callback,
                         glfw.set_window_refresh_callback, glfw.set_window_focus_callback,
                         glfw.set_window_iconify_callback):
            hook(callback)
        # Not the drop callback: pyGLFW returns its own (window, count, c_paths) adapter as the
        # previous drop callback, so chaining it fails. The app's drop handler wakes the loop.


def run(glfw, window, app, frame, active):
    policy = Redraw()
    policy.listen(glfw, window)
    app.wake.attach(glfw.post_empty_event)
    try:
        while not glfw.window_should_close(window):
            minimized = glfw.get_window_attrib(window, glfw.ICONIFIED)
            now = monotonic()
            delay = policy.delay(now, app, active(), minimized)
            deadline = now + delay
            if delay > 0:
                glfw.wait_events_timeout(delay)
            else:
                glfw.poll_events()
            if glfw.window_should_close(window):
                break  # Do not start a queued job on close.
            notified = app.wake.take()
            app.poll()
            if glfw.get_window_attrib(window, glfw.ICONIFIED):
                continue
            # Unrelated OS events should not continuously repaint an idle window.
            now = monotonic()
            if notified or policy.dirty or now >= deadline:
                policy.last, policy.dirty = now, False
                frame()
    finally:
        app.wake.attach(None)
