"""Compare live drawing commands with the frozen beta 5 builder."""
from contextlib import ExitStack
from http.client import HTTPConnection
import json
import threading
import time

import pytest

from walkthrough.live.demo import Demo
from walkthrough.live.feed import Scrub
from walkthrough.live.motion import Motion
from walkthrough.live.page import HEARTBEAT, Page
from walkthrough.live.scene import Scene, panel
from live_scene_beta5 import Scene as Original


@pytest.mark.parametrize("layout, turn", [("corner", 0), ("vertical", 137), ("corner", 270)])
def test_equal_at_every_output_frame(layout, turn):
    demo, scrub, motion = Demo(), Scrub({}), Motion()
    before, after = Original(layout, False, turn), Scene(layout, False, turn)
    offline = active = calibrated = 0
    tick = 0
    for i in range(360):
        if tick*3 <= i*2:
            t = tick/20
            if not (60 <= tick < 80 or 155 <= tick < 180):
                # Each reconnect starts with the demo's standing fit.
                start = 180 if tick >= 180 else 80 if tick >= 80 else 0
                packet = demo.packet(tick-start, t)
                if 105 <= tick < 115:
                    packet["devices"][1]["valid"] = False
                motion.push(scrub.state(packet, t))
            tick += 1
        pose = motion.draw(i/30)
        if pose:
            active += 1
            assert len(pose.state.bases) == 4
            calibrated += int(pose.calibrated and len(pose.points) == 11)
        else:
            offline += 1
        assert before.draw(pose) == after.draw(pose), i
    assert active > 300 and offline > 30 and calibrated > 200


def test_equal_at_every_output_frame_after_room_reset():
    demo, scrub, motion = Demo(), Scrub({}), Motion()
    before, after = Original("corner", False), Scene("corner", False)
    tick = 0
    for i in range(12):
        now = .025 + i/30
        if tick/20 <= now:
            packet = demo.packet(0, tick/20)
            packet["room"] = {"id": "a" if tick == 0 else "b"}
            if tick >= 2:
                packet["devices"][1]["p"][0] += .1
            motion.push(scrub.state(packet, tick/20))
            tick += 1
        pose = motion.draw(now)
        if i == 1:
            assert pose.elapsed == pytest.approx(.025 + 1/30 - .05)
        assert before.draw(pose) == after.draw(pose), i


def test_stationary_camera_and_trails_settle_before_reuse():
    demo, scrub, motion = Demo(), Scrub({}), Motion()
    before, after = Original("corner", False), Scene("corner", False)
    motion.push(scrub.state(demo.packet(26, 0), 0))
    pose = motion.draw(0)
    last = None
    for i in range(240):
        if i == 10:
            pose.points["Head"] = (.4, 1.4, .2)
        pose.elapsed = i/30
        commands = after.draw(pose)
        assert commands == before.draw(pose)
        if i == 239:
            assert commands is last
        last = commands
    # Even an unchanged position can acquire a new ray or warning.
    pose.state.marks["Head"].rays = (3,)
    assert after.draw(pose) == before.draw(pose) != last
    pose.state.warning = "Driver warning"
    assert after.draw(pose) == before.draw(pose)
    pose.elapsed = 0
    assert after.draw(pose) == before.draw(pose)


def test_idle_frames_reuse_commands_and_bytes(monkeypatch):
    scene = Scene("corner", False)
    spec = panel("corner", 0)
    motion, scrub = Motion(), Scrub({})
    calls = []
    encode = json.dumps

    def count(*args, **kwargs):
        calls.append(1)
        return encode(*args, **kwargs)

    with Page(0) as page:
        monkeypatch.setattr(json, "dumps", count)
        for tracking in (False, True):
            for i in range(90):
                if tracking:
                    motion.push(scrub.state(dict(t=i/20, devices=[]), i/20))
                commands = scene.draw(motion.draw(i/20))
                page.send((spec, commands))
                if i == 0:
                    first, data = commands, page.frame
                assert commands is first and page.frame is data
            assert (b"Acquiring" in data) == tracking
        page.send((spec, list(first)))
        assert len(calls) == 2
        page.send((panel("corner", 180), first))
        assert len(calls) == 3


@pytest.fixture
def viewers():
    with Page(0) as page, ExitStack() as stack:
        worker = threading.Thread(target=page.serve_forever, args=(.02,), daemon=True)
        worker.start()
        stack.callback(worker.join)
        stack.callback(page.shutdown)

        def connect(path="/frames?heartbeat=1"):
            conn = HTTPConnection(*page.server_address, timeout=3)
            stack.callback(conn.close)
            conn.request("GET", path)
            stream = stack.enter_context(conn.getresponse())
            assert stream.readline() == b"retry: 500\n" and stream.readline() == b"\n"
            return stream

        yield page, connect


def test_heartbeat_and_late_viewer(viewers):
    page, connect = viewers
    frame = panel("corner", 0), Scene("corner", False).draw(None)
    first = connect()
    page.send(frame)
    clients = first, connect()
    for stream in clients:
        assert stream.readline() + stream.readline() == page.frame
    # Keep publishing the same input through the timeout.
    for _ in range(12):
        time.sleep(.1)
        page.send(frame)
    for stream in clients:
        assert b"".join(stream.readline() for _ in range(3)) == HEARTBEAT


def test_beta5_viewer_receives_plain_snapshots_while_fresh(viewers, monkeypatch):
    from unittest.mock import Mock

    page, connect = viewers
    now = 0
    monkeypatch.setattr("walkthrough.live.page.monotonic", lambda: now)
    waits = Mock(wraps=page.lock.wait_for)
    monkeypatch.setattr(page.lock, "wait_for", waits)
    stream = connect("/frames")
    frame = panel("corner", 0), [["t", 10, 10, "LIVE", 10, "white", "left"]]
    page.send(frame)
    assert stream.readline() + stream.readline() == page.frame
    # The old viewer only handles ordinary messages and expires at 850 ms.
    now = .5
    page.send(frame)
    assert stream.readline() + stream.readline() == page.frame
    assert waits.call_args.kwargs["timeout"] < .85
    now = 2
    assert stream.readline() == b""
    assert connect("/frames").readline() == b""


@pytest.mark.parametrize("healthy", [False, True])
def test_overlapping_retries_with_unchanged_scene(viewers, monkeypatch, healthy):
    page, connect = viewers
    now = 0
    monkeypatch.setattr("walkthrough.live.page.monotonic", lambda: now, raising=False)
    frame = panel("corner", 0), [["t", 10, 10, "LIVE", 10, "white", "left"]]
    first = connect()
    page.send(frame)
    snapshot = page.frame
    assert first.readline() + first.readline() == snapshot
    # Advance producer time independently of socket waits to keep handlers
    # overlapping. B joins 730 ms later. Each retries after 1 s plus 500 ms.
    now = .73
    second = connect()
    assert second.readline() + second.readline() == snapshot
    for now in (1.50, 2.23, 3.00, 3.73):
        if healthy:
            page.send(frame)
            assert page.frame is snapshot
        stream = connect()
        if healthy:
            assert stream.readline() + stream.readline() == snapshot
        else:
            assert stream.readline() == b""
    for stream in first, second:
        if healthy:
            assert b"".join(stream.readline() for _ in range(3)) == HEARTBEAT
        else:
            assert stream.readline() == b""
