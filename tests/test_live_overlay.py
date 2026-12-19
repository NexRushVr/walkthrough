"""Public labels, visibility across reconnects, projection and page controls."""
import argparse
import http.client
import json
from pathlib import Path
import threading

import pytest

from walkthrough import cli
from walkthrough.live import legs, server, settings
from walkthrough.live.demo import Demo
from walkthrough.live.feed import Scrub, roles
from walkthrough.live.motion import Motion
from walkthrough.live.page import Page
from walkthrough.live.scene import GOLD, GREY, HEIGHTS, RAY, Scene, W, panel
from walkthrough.live.settings import Settings
from test_live_core import sample


def options(*args):
    parser = argparse.ArgumentParser()
    server.add_command(parser.add_subparsers())
    return parser.parse_args(["live", *args])


@pytest.mark.parametrize("subfolder", ["", "lighthouse"])
def test_roles_from_telemetry_and_steam(tmp_path, monkeypatch, subfolder):
    monkeypatch.setenv("LH_STEAM_CONFIG_DIR", str(tmp_path / subfolder))
    path = tmp_path / "steamvr.vrsettings"
    keys = ["LHR-00000000", "LHR-1A2B3C4D", "LHR-11223344", "LHR-12345678", "LHR-ABCDEF01", "LHR-DEADBEEF"]
    path.write_text(json.dumps({"trackers": {
        "/devices/htc/vive_tracker"+keys[2]: "TrackerRole_LeftFoot",
        "/devices/lighthouse/"+keys[3].lower(): "TrackerRole_Right_Knee",
        keys[4]: "TrackerRole_Waist", keys[5]: "OHDG-12345678"}}))
    row = sample()
    row["devices"] = [dict(serial=key, role="tracker", valid=True, p=[0, 1, 0]) for key in keys]
    row["devices"][0].update(role="hmd")
    row["devices"][1].update(role="controller", hand="right_hand")
    state = Scrub(roles()).state(row, 0)
    assert list(state.marks) == ["Head", "Right hand", "Left foot", "Right knee", "Waist", "Tracker 1"]
    assert all(key not in repr(state) for key in keys)
    path.write_text("{")
    assert roles() == {}


def stations(t, seen=(False, True, False, True), **room):
    row = sample(t)
    row["room"] = {"id": "a", "epoch": 1, **room}
    row["bases"] = [dict(serial=str(i), channel=i, seen=on, placed=True, p=[i-2, 2, -1])
                    for i, on in enumerate(seen, 1)]
    row["devices"][0].update(role="hmd", coverage=[dict(base=str(i), frames=2) for i in (4, 2)
                                                if i <= len(seen) and seen[i-1]])
    return row


@pytest.mark.parametrize("flags", [[], ["--show-all-stations"]])
def test_shown_bases_count_labels_and_ray_indices(flags):
    scrub = Scrub({}, show_all_stations=options(*flags).show_all_stations)
    state = scrub.state(stations(0), 0)
    assert len(state.layout) == 4
    assert (state.in_view, state.total) == (2, 4 if flags else 2)
    assert state.marks["Head"].rays == ((3, 1) if flags else (1, 0))
    assert [ch for _, ch, _ in state.bases] == ([1, 2, 3, 4] if flags else [2, 4])
    model = Motion()
    model.push(state)
    for layout in HEIGHTS:
        view = Scene(layout, False)
        ops = view.draw(model.draw(0))
        assert ("Ch 1" in str(ops)) == bool(flags)
        assert f"2 / {state.total} bases in view" in str(ops)
        rays = [op for op in ops if op[0] == "l" and op[-2] == RAY]
        assert len(rays) == 2
        assert all(op[3:5] == view.project(state.marks["Head"].p)[:2] for op in rays)
        assert len({op[1:3] for op in rays}) == len(rays)


@pytest.mark.parametrize("change", [{"epoch": 2}, {"id": "b"}])
def test_seen_before_placement_and_session_reset(change):
    scrub = Scrub({})
    row = stations(0, [True])
    row["bases"][0]["placed"] = False
    assert not scrub.state(row, 0).bases
    for t in (1, 0, 10):
        state = scrub.state(stations(t, [False], resets=2), t)
        assert (state.in_view, state.total) == (0, 1)
    assert not scrub.state(stations(11, [False], **change), 11).bases
    assert not Scrub({}).state(stations(0, [False]), 0).bases


def test_filter_change_does_not_forget_sightings():
    scrub = Scrub({}, show_all_stations=True)
    assert scrub.state(stations(0), 0).total == 4
    scrub.show_all_stations = False
    assert scrub.state(stations(.1, [False]*4), .1).total == 2
    for i in range(2, 13):
        dark = scrub.state(stations(i/10, [False]*4), i/10)
    assert (dark.in_view, dark.total) == (0, 2)


def test_driver_seen_stays_true_when_coverage_stops():
    scrub, model = Scrub({}), Motion()
    for i in range(14):
        t = i/10
        row = stations(t, [True, True])
        # Two trackers reporting the same station count only once. Both
        # stations stay reported seen after the first stops supplying rays.
        row["devices"][0]["coverage"].append(dict(base="1", frames=0 if i else 2))
        row["devices"][1]["coverage"] = [dict(base="2", frames=2)]
        state = scrub.state(row, t)
        model.push(state)
        ops = Scene("corner", False).draw(model.draw(t))
        labels = {op[3]: op[5] for op in ops if op[0] == "t"}
        assert labels["Ch 1"] == (GOLD if t <= 1 else GREY)
        assert labels["Ch 2"] == GOLD
        assert f"{2 if t <= 1 else 1} / 2 bases in view" in labels
        assert len([op for op in ops if op[0] == "l" and op[-2] == RAY]) == (2 if i else 3)


@pytest.mark.parametrize("show_all", [False, True])
@pytest.mark.parametrize("reported,frames", [(True, 2), (False, 2), (True, 0)])
def test_active_station_last_after_32_saved_placements(show_all, reported, frames):
    scrub = Scrub({}, show_all_stations=show_all)
    row = stations(0, [False]*32 + [reported])
    row["bases"][-1]["channel"] = "b"
    row["devices"][0]["coverage"] = [dict(base="33", frames=frames)]
    state = scrub.state(row, 0)
    assert state.total == (32 if show_all else 1)
    assert state.in_view == bool(frames)
    assert state.bases[0][1] == "b"
    assert state.marks["Head"].rays == ((0,) if frames else ())
    scrub.show_all_stations = False
    assert scrub.state(stations(.1, [False]*33), .1).total == 1


def test_first_generation_channel_allowlist():
    row = stations(0, [True]*6)
    for station, label in zip(row["bases"], ("A", "b", "c", "B", "LHB-12345678", "17")):
        station["channel"] = label
    model = Motion()
    model.push(Scrub({}).state(row, 0))
    ops = Scene("corner", False).draw(model.draw(0))
    tags = {op[3] for op in ops if op[0] == "t" and op[3].startswith(("Ch ", "BS "))}
    assert tags == {"Ch A", "Ch b", "Ch c", "BS 4", "BS 5", "BS 6"}
    assert "LHB-" not in str(ops)


@pytest.mark.parametrize("angle", settings.ROTATIONS)
@pytest.mark.parametrize("layout,w,h", [("corner", 1920, 1080), ("vertical", 1080, 1920)])
def test_panel_bounds(layout, w, h, angle):
    frame = panel(layout, angle)
    a, b, c, d, e, f = frame["matrix"]
    assert {(a*x+c*y+e, b*x+d*y+f) for x in (0, W) for y in (0, HEIGHTS[layout])} == {
        (x, y) for x in (0, frame["w"]) for y in (0, frame["h"])}
    width = min(w*frame["vw"], h*frame["vh"])/100
    height = width*frame["h"]/frame["w"]
    right, bottom = w*(1-frame["right"]/100), h*(1-frame["bottom"]/100)
    assert 0 < right-width < right < w and 0 < bottom-height < bottom < h
    if layout == "corner":
        assert right-width > w/2
        assert (right, bottom) == pytest.approx((w*.984, h*.972))


def test_fixed_room_view_turn():
    motion = Motion()
    motion.push(Scrub({}).state(stations(0), 0))
    pose = motion.draw(0)
    for turn, right in [(0, (1, 0, 0)), (90, (0, 0, -1)), (180, (-1, 0, 0)), (270, (0, 0, 1))]:
        view = Scene("corner", False, turn)
        view.draw(pose)
        p = legs.add(view.center, right)
        target = view.project(p)
        assert target[0] > W/2
        pose.elapsed += 10
        view.draw(pose)
        assert view.project(p) == target


def test_settings_persist_and_validate(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert Settings.load() == Settings()
    chosen = Settings("vertical", 270, 345, False)
    chosen.save()
    assert Settings.load() == chosen
    args = options(*chosen.arguments())
    assert (args.layout, args.rotate, args.turn, args.show_all_stations) == ("vertical", 270, 345, True)
    (settings.folder()/"settings.json").write_text('{"layout":"bad"}')
    assert Settings.load() == Settings()
    assert Settings.load(chosen) == chosen


@pytest.mark.parametrize("failure", [OSError(), b'{"layout":', b'{"layout":"corner"}'])
def test_startup_retries_failed_read_without_another_write(tmp_path, monkeypatch, failure):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    saved = Settings("vertical", 90, 45, False)
    saved.save()
    path = settings.folder() / "settings.json"
    original = Path.read_bytes
    stamp = path.stat().st_mtime_ns
    reads = []

    def transient(file):
        reads.append(file)
        if len(reads) == 1:
            if isinstance(failure, OSError):
                raise failure
            return failure
        return original(file)

    monkeypatch.setattr(Path, "read_bytes", transient)
    assert server.launch_options(options("--demo")) == saved
    assert reads == [path, path] and path.stat().st_mtime_ns == stamp
    assert server.launch_options(options("--rotate", "0", "--turn", "0")) == Settings("vertical", 0, 0, False)
    assert server.launch_options(options("--app-child", *Settings().arguments())) == Settings()
    assert len(reads) == 3


def test_atomic_defaults_survive_failed_replace(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    Settings().save()
    changed = Settings("vertical")

    def fail(source, dest):
        assert Path(source).parent == dest.parent == settings.folder()
        assert Settings.decode(Path(source).read_bytes()) == changed
        assert Settings.load() == Settings()
        raise OSError()

    monkeypatch.setattr(settings.os, "replace", fail)
    with pytest.raises(OSError):
        changed.save()
    assert Settings.load() == Settings()
    assert list(settings.folder().iterdir()) == [settings.folder() / "settings.json"]


def test_parent_commands_handle_partial_and_combined_lines(monkeypatch):
    from collections import deque

    stop, redo, forget = threading.Event(), threading.Event(), threading.Event()
    updates = deque(maxlen=1)
    chosen = Settings("vertical", 270, 45, False)
    data = chosen.encode()
    chunks = iter([b"c\nfor", b"get\n" + data[:10], data[10:] + b"\n{}\n", b""])
    monkeypatch.setattr(server.sys, "stdin", type("Input", (), {"fileno": lambda self: 0})())
    monkeypatch.setattr(server.os, "read", lambda fd, size: next(chunks))
    server.watch_parent(stop, redo, forget, updates)
    assert redo.is_set() and forget.is_set() and stop.is_set()
    assert list(updates) == [(chosen, 0)]


def test_calibration_is_bounded_and_anonymous(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    motion = Motion(persist=True)
    scrub = Scrub({})
    for i in range(60):
        if i%15 == 0:
            motion.redo()
        row = sample(i/20)
        row["bases"][0]["serial"] = "LHB-00000000"
        for j, d in enumerate(row["devices"]):
            d.update(role=d["serial"], serial="LHR-11223344" if j == 0 else str(j))
        motion.push(scrub.state(row, i/20))
    files = list((tmp_path/"Walkthrough"/"live").iterdir())
    assert len(files) == 1 and motion.cal and legs.load() == motion.cal
    assert "LHR-" not in files[0].read_text() and "LHB-" not in files[0].read_text()


def test_status_transitions_and_demo(capsys):
    status = server.Status()
    status.send("Starting")
    demo, model, scrub = Demo(), Motion(), Scrub({})
    status.update(None, False)
    status.update(None, False)
    for i in range(60):
        model.push(scrub.state(demo.packet(i, i/20), i/20))
        pose = model.draw(i/20)
        status.update(pose, False)
    assert pose.calibrated
    status.update(None, False)
    status.update(pose, True)
    status.send("Stopped")
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [row["state"] for row in lines] == [
        "Starting", "Waiting for openhouse", "LIVE", "LIVE", "Paused", "Demo", "Stopped"]
    assert lines[2] == dict(state="LIVE", trackers=11, stations=4, missing=[], calibrated=False)
    assert lines[3] == dict(lines[2], calibrated=True)


def test_still_unfitted_rig_gets_placement_help_on_panel_and_status(capsys):
    from test_live_core import reader
    from test_live_motion import feed

    model, scrub, status = Motion(), reader(), server.Status()
    for i in range(201):
        pose = feed(model, scrub, i, knee=-.20)
        assert not pose.calibrated
        assert pose.placement_help == (i == 200)
        status.update(pose, False)
    before, after = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert "guidance" not in before
    for layout in ("corner", "vertical"):
        hud = str(Scene(layout, False).draw(pose))
        for msg in ("Could not fit the floor", "hip-width apart", "on or just above your knees"):
            assert msg in hud and msg in after["guidance"]
        assert "Stand still" not in hud
    for i in range(201, 221):
        pose = feed(model, scrub, i)
    status.update(pose, False)
    assert pose.calibrated and not pose.placement_help
    assert "guidance" not in json.loads(capsys.readouterr().out)


@pytest.mark.parametrize("interruption", ["missing", "motion", "coasting", "redo"])
def test_placement_timer_requires_uninterrupted_still_tracking(interruption):
    from test_live_core import reader
    from test_live_motion import packet

    model, scrub = Motion(), reader()
    for i in range(240):
        row = packet(i/20, knee=-.20)
        if 120 <= i < 140:
            if interruption == "missing":
                row["devices"].pop(0)
            elif interruption == "motion":
                row["devices"][0]["p"][0] += (i-120)*.03
            elif interruption == "coasting":
                row["devices"][0]["state"] = "coasting"
            elif i == 120:
                model.redo()
        model.push(scrub.state(row, i/20))
        assert not model.draw(i/20).placement_help


def test_partial_rig_names_missing_roles_instead_of_waiting(capsys):
    row = sample()
    row["devices"] = [dict(d, role=d["serial"]) for d in row["devices"] if not d["serial"].endswith("knee")]
    model = Motion()
    model.push(Scrub({}).state(row, 0))
    pose = model.draw(0)
    server.Status().update(pose, False)
    assert json.loads(capsys.readouterr().out)["missing"] == ["Left knee", "Right knee"]
    hud = str(Scene("corner", False).draw(pose))
    assert "7 / 7 tracked" in hud and "both knees" in hud and "Stand still" not in hud
    pose.state.marks["Left foot"].coast = True
    assert "left foot" in str(Scene("corner", False).draw(pose))


@pytest.mark.parametrize("args", [
    ["--turn", "LHR-11223344"], ["--rotate", "LHB-12345678"],
    ["private/config.json"], ["calibrate", "private/config.json"], ["--private=OHDG-00000000"],
])
def test_live_arguments_do_not_echo_input(args, capsys):
    with pytest.raises(SystemExit) as error:
        cli.main(["live", *args])
    assert error.value.code == 2
    output = capsys.readouterr()
    assert args[-1] not in output.err + output.out
    assert "--turn 0 to 359" in output.err and "--rotate 0|90|180|270" in output.err


def test_live_runtime_error_is_private(monkeypatch, capsys):
    def fail(args):
        raise OSError("private/config.json LHR-00000000")

    monkeypatch.setattr(server, "run", fail)
    assert cli.main(["live"]) == 1
    output = capsys.readouterr()
    assert "live overlay" in output.err
    assert "private" not in output.err + output.out and "LHR-" not in output.err + output.out


@pytest.mark.parametrize("port", ["80", "1023", "0", "65536", "invalid"])
def test_page_port_range(port, monkeypatch, tmp_path, capsys):
    from walkthrough.app.live import Overlay

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setenv("WALKTHROUGH_LIVE_PORT", port)
    app = Overlay()
    assert not app.url and "1024 to 65535" in app.notice
    assert server.run(options("--demo")) == 1
    assert json.loads(capsys.readouterr().out)["error"] == app.notice
    monkeypatch.setenv("WALKTHROUGH_LIVE_PORT", "1024")
    assert settings.port() == 1024


def test_calibration_control_is_local_and_explicit():
    with Page(0) as page:
        worker = threading.Thread(target=page.serve_forever, args=(.02,), daemon=True)
        worker.start()
        try:
            for headers in ({}, {"X-Walkthrough-Live": "calibrate", "Origin": "http://example.invalid"},
                            {"X-Walkthrough-Live": "calibrate", "Host": "example.invalid"}):
                conn = http.client.HTTPConnection(*page.server_address, timeout=2)
                conn.request("POST", "/calibrate", headers=headers)
                assert conn.getresponse().status == 403
                conn.close()
                assert not page.redo.is_set()
            assert server.calibrate(page.server_port) == 0 and page.redo.is_set()
        finally:
            page.shutdown()
            worker.join()


def test_channel_labels_stay_clear_of_station_icons():
    row = stations(0, [True]*16)
    state = Scrub({}).state(row, 0)
    model = Motion()
    model.push(state)
    pose = model.draw(0)
    view = Scene("corner", False)
    view.draw(pose)
    # Put stations over the left label column and in the middle of the room.
    view.ops.clear()
    view.project = lambda p: (65 if p[0] < 5 else 200, 110, 1, 2)
    view.stations(pose)
    icons = [op for op in view.ops if op[0] == "b" and op[3] == 28]
    assert icons and all(op[1] > 103 for op in icons)
    assert len([op for op in view.ops if op[0] == "t"]) == 16
    pose.points.clear()
    assert len([op for op in view.draw(pose) if op[0] == "t" and op[3].startswith("Ch ")]) == 16


def test_beta5_defaults_and_parent_updates(tmp_path, monkeypatch):
    from collections import deque

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    old = b'{"layout":"vertical","rotate":90,"turn":15,"hide_unseen":false}'
    settings.folder().mkdir(parents=True)
    (settings.folder() / "settings.json").write_bytes(old)
    expected = Settings("vertical", 90, 15, False)
    assert Settings.load() == expected
    assert expected.motion == "balanced"
    for bad in (dict(extra=True), dict(motion=None), dict(motion="quick"), dict(motion=[])):
        with pytest.raises(ValueError):
            Settings.decode(json.dumps(dict(json.loads(old), **bad)))
    stop, redo, forget = threading.Event(), threading.Event(), threading.Event()
    updates = deque()
    chunks = iter([old + b"\nc\n", b""])
    monkeypatch.setattr(server.sys, "stdin", type("Input", (), {"fileno": lambda self: 0})())
    monkeypatch.setattr(server.os, "read", lambda fd, size: next(chunks))
    server.watch_parent(stop, redo, forget, updates)
    assert stop.is_set() and redo.is_set() and list(updates) == [(expected, 0)]


def test_motion_defaults_and_cli_override(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert server.launch_options(options()).motion == "balanced"
    saved = Settings(motion="smooth")
    saved.save()
    assert Settings.load() == server.launch_options(options()) == saved
    assert server.launch_options(options("--knees", "fast")).motion == "fast"
    assert server.launch_options(options("--app-child")).motion == "balanced"
    assert server.launch_options(options("--app-child", *saved.arguments())) == saved
    assert set(settings.MOTIONS) == set(server.DELAYS)


def test_stream_ramps_motion_without_reversing_or_jumping(monkeypatch):
    from collections import deque
    from types import SimpleNamespace

    updates, stop = deque(), threading.Event()
    samples = []
    page = SimpleNamespace(redo=threading.Event(), clients=0)
    draw = Motion.draw
    stand = Demo.packet

    def moving_hand(self, tick, now):
        t = tick/20
        packet = stand(self, 0, t)
        packet["devices"][1]["p"][0] = 2 * (t - 1)
        return packet

    def capture(self, now):
        pose = draw(self, now)
        samples.append((pose.points["Left hand"][0], self.delay))
        if len(samples) == 30:
            updates.append((Settings(motion="smooth"), 0))
        if len(samples) == 33:
            updates.append((Settings(motion="fast"), 0))
        if len(samples) == 40:
            stop.set()
        return pose

    monkeypatch.setattr(Demo, "packet", moving_hand)
    monkeypatch.setattr(Motion, "draw", capture)
    monkeypatch.setattr(server, "time", SimpleNamespace(perf_counter=lambda: len(samples)/30))
    monkeypatch.setattr(stop, "wait", lambda delay: None)
    args = options("--app-child", "--demo", "--knees", "fast")
    server.stream(args, page, None, stop, server.Status(), threading.Event(), updates)
    positions, delays = zip(*samples)
    steps = [b-a for a, b in zip(positions[27:], positions[28:])]
    assert min(steps) >= 0, steps
    assert max(steps) <= 1.5 * (2/30) + 1e-9, steps
    assert delays[29] == 0 < delays[30] < delays[31] < delays[32] == .05
    assert 0 == delays[35] < delays[34] < delays[33] < .05
