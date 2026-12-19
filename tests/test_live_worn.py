"""Synthetic standing, mounting and reassignment cases for live tracking."""
import math

import pytest

from walkthrough.live import legs
from walkthrough.live.feed import Scrub
from walkthrough.live.motion import Motion
from walkthrough.live.scene import Scene


POINTS = {
    "CROWN": (0, 1.74, -.13), "BELT": (0, 1., 0), "TOP": (0, 1.36, 0),
    "OAK": (-.15, .08, 0), "PINE": (.15, .08, 0),
    "ASH": (-.15, .48, -.02), "ELM": (.15, .48, -.02),
    "RED": (-.28, 1.2, 0), "BLUE": (.28, 1.2, 0),
}
PARTS = dict(CROWN="Head", BELT="Waist", TOP="Chest", OAK="Left foot", PINE="Right foot",
             ASH="Left knee", ELM="Right knee", RED="Left elbow", BLUE="Right elbow")
HANDS = {"A": "Left hand", "B": "Right hand"}
STALE = dict(CROWN="Waist", ASH="Left foot", OAK="Chest", BELT="Right knee")


def packet(t, places=POINTS, angle=0, hands=True, turn=0):
    c, s = math.cos(turn), math.sin(turn)
    devices = []
    for k, (x, y, z) in {**places, **({"A": (-.4, 1., -.2), "B": (.4, 1., -.2)} if hands else {})}.items():
        yaw = turn + (math.radians(angle) if k == "CROWN" else 0)
        role = "controller" if k in HANDS else "tracker"
        devices.append(dict(serial=k, valid=True, role=role, hand=HANDS.get(k),
                            p=[c*x+s*z+.04*math.sin(t), y, c*z-s*x],
                            q=[math.cos(yaw/2), 0, math.sin(yaw/2), 0]))
    return dict(t=t, devices=devices)


def run(scrub, start=0, seconds=8, **kwargs):
    for i in range(10*seconds):
        t = start+i/10
        state = scrub.state(packet(t, **kwargs), t)
    return state


@pytest.mark.parametrize("angle", [0, 90, 180])
def test_worn_overrides_stale_roles_after_standing(angle):
    scrub = Scrub(STALE)
    run(scrub, seconds=1, angle=angle)
    assert STALE.items() <= scrub.ids.items()
    for i in range(10, 80):
        t = i/10
        scrub.state(packet(t, angle=angle, turn=t), t)
    assert scrub.ids == {**PARTS, **HANDS}


def test_partial_and_uncertain_sides():
    places = {k: POINTS[k] for k in ("CROWN", "BELT", "OAK", "PINE")}
    scrub = Scrub({})
    run(scrub, places=places)
    assert scrub.ids == {**HANDS, **{k: PARTS[k] for k in places}}
    scrub = Scrub({"OAK": "Left knee"})
    run(scrub, places=places, hands=False, angle=180)
    assert scrub.ids["CROWN"] == "Head"
    assert scrub.ids["OAK"] == "Left knee" and "Right foot" not in scrub.ids.values()


def test_hmd_priority_and_controller_higher_than_head():
    scrub = Scrub({"CROWN": "Head"})
    for i in range(80):
        row = packet(i/10)
        row["devices"][-1]["p"][1] = 2.1
        if i >= 40:
            row["devices"].append(dict(serial="MASK", role="hmd", valid=True, p=[0, 1.7, 0], q=[1, 0, 0, 0]))
        scrub.state(row, i/10)
        assert scrub.ids["CROWN" if i < 40 else "MASK"] == "Head"
    assert scrub.ids["B"] == "Right hand"


def test_ignore_spare_and_raised_elbow():
    scrub = Scrub({"SPARE": "Head"})
    run(scrub, places=dict(POINTS, SPARE=(3, 2.1, 1)))
    assert PARTS.items() <= scrub.ids.items()
    run(scrub, 8, 15, places=dict(POINTS, RED=(-.22, 1.96, 0), SPARE=(3, 2.1, 1)))
    assert PARTS.items() <= scrub.ids.items()


def test_unclear_stands_do_not_name_trackers():
    for places in (dict(POINTS, CROWN=(0, 1.25, -.2), BELT=(0, .52, 0), TOP=(0, .84, 0)),
                   {k: (x, z, y) for k, (x, y, z) in POINTS.items()},
                   dict(POINTS, OTHER=(0, 1.75, .15))):
        scrub = Scrub(STALE)
        run(scrub, places=places)
        assert STALE.items() <= scrub.ids.items()
        assert "Head" not in scrub.ids.values()


def test_swap_after_tracking_loss_and_return():
    scrub = Scrub({})
    run(scrub)
    missing = {k: p for k, p in POINTS.items() if k != "ASH"}
    assert run(scrub, 8, 2, places=missing).lost == ["Left knee"]
    assert run(scrub, 10, 2).lost == []
    assert PARTS.items() <= scrub.ids.items()
    swapped = dict(POINTS, ASH=POINTS["OAK"], OAK=POINTS["ASH"])
    state = run(scrub, 12, 18, places=swapped)
    assert scrub.ids == {**PARTS, **HANDS, "OAK": "Left knee", "ASH": "Left foot"}
    assert not state.lost


def test_supplied_reference_keeps_callers_head_label():
    from walkthrough.live.worn import Worn

    worn = Worn()
    for i in range(80):
        row = packet(i/10, hands=False, turn=i/10)
        found = worn.update(i/10, row["devices"], "CROWN")
    assert found == {k: v for k, v in PARTS.items() if k != "CROWN"}
    assert worn.update(0, row["devices"], "CROWN") == {}


def test_camera_role_and_crossed_hands_wait_for_a_clear_side():
    scrub = Scrub({})
    for i in range(90):
        row = packet(i/10, angle=180)
        row["devices"][0]["role"] = "TrackerRole_Camera"
        if i < 45:
            for d in row["devices"][-2:]:
                d["p"][0] *= -1
        scrub.state(row, i/10)
        if i == 44:
            assert scrub.found == {"CROWN": "Head"}
    assert PARTS.items() <= scrub.ids.items()


def test_hmd_supplies_sides_without_controllers_and_yields_on_loss():
    scrub = Scrub({"OTHER": "Head"})
    for i in range(60):
        row = packet(i/10, hands=False, places=dict(POINTS, OTHER=(2, 2, 2)))
        row["devices"][0]["role"] = "hmd"
        row["devices"].reverse()
        scrub.state(row, i/10)
    assert PARTS.items() <= scrub.ids.items()
    row["devices"][-1]["valid"] = False
    row["t"] += .01
    scrub.state(row, row["t"])
    assert scrub.ids["OTHER"] == "Head"


def test_head_hint_only_breaks_a_close_tie_and_fixed_camera_never_wins():
    scrub = Scrub({})
    for i in range(70):
        row = packet(i/10, places=dict(POINTS, OTHER=(.08, 1.76, 0)))
        row["devices"][0]["role"] = "TrackerRole_Head"
        scrub.state(row, i/10)
    assert scrub.found["CROWN"] == "Head"
    scrub = Scrub({})
    for i in range(80):
        row = packet(i/10)
        row["devices"][0]["p"][0] = 0
        scrub.state(row, i/10)
    assert not scrub.found


def test_raised_arm_does_not_become_a_new_head():
    scrub = Scrub({})
    run(scrub)
    run(scrub, 8, 12, places=dict(POINTS, BLUE=(.12, 2.06, 0)))
    assert PARTS.items() <= scrub.ids.items()


def test_relabel_keeps_physical_motion_trails_and_alerts():
    wrong = dict(PARTS, OAK="Right foot", PINE="Left foot", CROWN="Waist", BELT="Head")
    scrub, control = Scrub(wrong), Scrub(wrong, detect=False)
    model, baseline = Motion(), Motion()
    view, original = Scene("corner", False), Scene("corner", False)
    switched = False
    for i in range(181):
        t = i/30
        row = packet(t)
        if i == 10:
            scrub.log(dict(level="WARN"), t)
        previous = scrub.ids.copy()
        state = scrub.state(row, t)
        baseline.push(control.state(row, t))
        model.push(state)
        pose, before = model.draw(t), baseline.draw(t)
        view.draw(pose)
        original.draw(before)
        assert not state.lost
        for key, name in scrub.ids.items():
            assert pose.points[name] == before.points[control.ids[key]]
        if previous and previous != scrub.ids:
            switched = True
            assert not state.reset and state.warning == "Driver warning"
            assert view.xy["Left foot"] == original.xy["Right foot"]
            assert view.paths["Left foot"] == original.paths["Right foot"]
    assert switched and model.cal
    latch = scrub.gates["Left foot", "lost"]
    held = model.state.marks["Left foot"].p
    scrub.detect = False
    row = packet(6.04)
    next(d for d in row["devices"] if d["serial"] == "OAK")["valid"] = False
    state = scrub.state(row, 6.04)
    model.push(state)
    assert scrub.ids == {**wrong, **HANDS}
    assert scrub.gates["Right foot", "lost"] is latch and not state.lost
    assert state.marks["Right foot"].held and state.marks["Right foot"].p == held
    assert model.cal is model.reference is model.stand.reference is None
    assert model.cached and not legs.supports_cache(model.cached, state)
    assert model.origin == 0 and len(model.history["Left hand"]) == 5


def test_matching_room_and_lengths_do_not_validate_wrong_strap_offsets():
    scrub = Scrub(PARTS)
    state = scrub.state(packet(0), 0)
    fit = legs.fit({k: m.p for k, m in state.marks.items()}, state.marks)
    assert legs.supports_cache(fit, state)
    state.marks["Left foot"].q = (0, 0, 1, 0)
    assert not legs.supports_cache(fit, state)


@pytest.mark.parametrize("event, gap, keep", [
    ("gap", .5, True), ("gap", 2.999, True), ("gap", 3, True), ("gap", 3.001, False),
    ("reconnect", .1, True), ("reconnect", 3, True), ("reconnect", 3.001, False),
    ("reconnect", -1, False), ("id", .1, False), ("clock", 0, False), ("clock", -2, False),
    ("epoch", .1, True), ("epoch", 3.001, False), ("resets", .1, True),
])
def test_session_change_always_clears_votes_and_only_keeps_recent_names(event, gap, keep):
    scrub = Scrub({})
    run(scrub, start=.1)
    assert scrub.last == 8 and scrub.found == PARTS
    swapped = dict(POINTS, ASH=POINTS["OAK"], OAK=POINTS["ASH"])
    t = 8+gap
    if event == "reconnect":
        scrub.last = None
    room = {event: 1} if event in ("id", "epoch", "resets") else {}
    for i in range(34):
        row = dict(packet(t+i/10, places=swapped), room=room)
        state = scrub.state(row, row["t"])
        assert state.reset == (i == 0)
        if not i:
            assert len(scrub.worn.samples) == 1
        if keep and i < 31:
            assert scrub.found == PARTS
        elif not keep and i < 10:
            assert not scrub.found
    assert scrub.ids["ASH"] == "Left foot"


def test_kept_names_do_not_restore_old_headset_or_hands():
    scrub = Scrub({})
    for i in range(40):
        row = packet(i/10)
        row["devices"][0]["role"] = "hmd"
        scrub.state(row, i/10)
    row = packet(5)
    row["devices"][0].update(role="hmd", serial="MASK")
    row["devices"][-1]["hand"], row["devices"][-2]["hand"] = HANDS["A"], HANDS["B"]
    scrub.state(row, 5)
    assert "CROWN" not in scrub.found
    assert scrub.ids["B"] == "Left hand" and scrub.ids["A"] == "Right hand"
    assert scrub.found["MASK"] == "Head" and scrub.found.get("OAK") == "Left foot"
    scrub.detect = False
    scrub.detect = True
    scrub.state(packet(6), 6)
    assert not scrub.found


@pytest.mark.parametrize("detect", [True, False])
def test_late_controller_hands(detect):
    scrub = Scrub({}, detect=detect)
    row = packet(0)
    for d in row["devices"][-2:]:
        d.pop("hand")
    scrub.state(row, 0)
    scrub.state(packet(.1), .1)
    assert HANDS.items() <= scrub.ids.items()


@pytest.mark.parametrize("detect", [True, False])
def test_swapped_controller_hands(detect):
    scrub = Scrub({}, detect=detect)
    scrub.state(packet(0), 0)
    row = packet(.2)
    for d in row["devices"][-2:]:
        d["hand"] = HANDS["A" if d["serial"] == "B" else "B"]
    state = scrub.state(row, .2)
    assert scrub.ids["A"] == "Right hand" and scrub.ids["B"] == "Left hand"
    assert len(state.marks) == state.count and not state.lost


def test_new_controller_role_overrules_an_already_detected_elbow():
    scrub = Scrub({})
    run(scrub)
    assert scrub.ids["RED"] == "Left elbow"
    row = packet(8)
    row["devices"] = [d for d in row["devices"] if d["serial"] != "A"]
    next(d for d in row["devices"] if d["serial"] == "RED").update(role="controller", hand="Left hand")
    scrub.state(row, 8)
    assert scrub.ids["RED"] == "Left hand"
    row["t"] = 8.1
    next(d for d in row["devices"] if d["serial"] == "RED").pop("hand")
    scrub.state(row, 8.1)
    assert scrub.ids["RED"] == "Left hand"


@pytest.mark.parametrize("reverse", [True, False])
@pytest.mark.parametrize("detect", [True, False])
def test_explicit_hand_beats_stale_tracker_role(reverse, detect):
    scrub = Scrub({"RED": "Left hand"}, detect=detect)
    for i in range(60):
        row = packet(i/10)
        if reverse:
            row["devices"].reverse()
        scrub.state(row, i/10)
    assert HANDS.items() <= scrub.ids.items()
    assert scrub.ids["RED"].startswith("Tracker ")
    assert len(set(scrub.ids.values())) == len(scrub.ids)


def test_off_swap_on_requires_fresh_observations():
    scrub = Scrub({})
    run(scrub)
    scrub.detect = False
    swapped = dict(POINTS, ASH=POINTS["OAK"], OAK=POINTS["ASH"])
    assert "Left knee" not in run(scrub, 8, 1, places=swapped).marks
    scrub.detect = True
    assert "Left knee" not in run(scrub, 9, 1, places=swapped).marks
    run(scrub, 10, 6, places=swapped)
    assert scrub.ids["ASH"] == "Left foot"


def test_late_result_cannot_cross_two_switches(monkeypatch):
    scrub = Scrub({})
    run(scrub)
    update = scrub.worn.update

    def change_mid_packet(*args):
        scrub.detect = False
        scrub.detect = True
        return update(*args)

    monkeypatch.setattr(scrub.worn, "update", change_mid_packet)
    late = scrub.state(packet(8), 8)
    assert "Left knee" not in scrub.for_display(late).marks
    assert "Left knee" not in scrub.state(packet(8.1), 8.1).marks


@pytest.mark.parametrize("late", [False, True])
@pytest.mark.parametrize("burst", [False, True])
def test_toggle_off_with_a_drawn_or_queued_result(monkeypatch, late, burst):
    from collections import deque
    from threading import Event
    from types import SimpleNamespace
    from test_live_overlay import options
    from walkthrough.live import server
    from walkthrough.live.settings import Settings

    updates, stop, drawn = deque(maxlen=32), Event(), []
    page = SimpleNamespace(redo=Event(), clients=0)
    pending = []

    def fake_worker(target, port, scrub, publish, stopped):
        publish(run(scrub))
        swapped = dict(POINTS, OAK=POINTS["ASH"], ASH=POINTS["OAK"])
        pending.extend([publish, scrub.state(packet(8, places=swapped), 8)])

    def capture(pose, demo, **kwargs):
        drawn.append(tuple(pose.points))
        if len(drawn) == 1:
            commands = [Settings(detect=False)]
            if burst:
                commands.extend(Settings(turn=i) for i in range(32))
            data = iter([item.encode()+b"\n" for item in commands]+[b""])
            monkeypatch.setattr(server.sys, "stdin", SimpleNamespace(fileno=lambda: 0))
            monkeypatch.setattr(server.os, "read", lambda fd, count: next(data))
            server.watch_parent(Event(), Event(), Event(), updates)
            if late:
                pending[0](pending[1])
        else:
            assert kwargs["detect"] == burst
            stop.set()

    monkeypatch.setattr(server, "worker", fake_worker)
    monkeypatch.setattr(server, "roles", dict)
    monkeypatch.setattr(server, "time", SimpleNamespace(perf_counter=lambda: 7.9+len(drawn)/30))
    monkeypatch.setattr(stop, "wait", lambda delay: None)
    server.stream(options("--app-child"), page, None, stop, SimpleNamespace(update=capture), Event(), updates)
    assert "Left knee" in drawn[0] and "Left knee" not in drawn[1]
    assert len(drawn[0]) == len(drawn[1])


@pytest.mark.parametrize("bad", [dict(valid=False), dict(connected=False), dict(p=None), dict(state="lost")])
def test_unusable_headset_yields_to_valid_tracker(bad):
    scrub = Scrub({"CROWN": "Head"})
    row = packet(0)
    row["devices"].insert(0, dict(dict(serial="MASK", role="hmd", valid=True, p=[0, 1.7, 0]), **bad))
    scrub.state(row, 0)
    assert scrub.ids["CROWN"] == "Head"


def test_bad_headset_rotation_does_not_supply_a_side():
    scrub = Scrub({})
    for i in range(60):
        row = packet(i/10, hands=False)
        row["devices"][0].update(role="hmd", q=[0]*4)
        scrub.state(row, i/10)
    assert scrub.found == {"CROWN": "Head"}


def test_short_head_dropout_and_unrelated_alert_latch():
    scrub = Scrub({})
    run(scrub)
    latch = scrub.gates["Right hand", "lost"]
    names = scrub.ids.copy()
    row = packet(8)
    row["devices"][0]["valid"] = False
    state = scrub.state(row, 8)
    assert state.marks["Head"].held and scrub.ids == names
    assert not scrub.state(packet(8.1), 8.1).lost
    scrub.detect = False
    state = scrub.state(packet(8.2), 8.2)
    assert not state.lost and scrub.gates["Right hand", "lost"] is latch


def test_uneven_arm_straps_and_belt_on_hip():
    scrub = Scrub({})
    places = dict(POINTS, BELT=(-.14, 1.04, 0), RED=(-.34, 1.03, .1), BLUE=(.29, 1.39, -.1))
    run(scrub, places=places)
    assert PARTS.items() <= scrub.ids.items()


def test_narrow_crossing_waits_for_a_clear_foot_swap():
    scrub = Scrub({})
    run(scrub)
    crossed = dict(POINTS, OAK=(.08, .08, 0), PINE=(-.08, .08, 0))
    run(scrub, 8, 15, places=crossed)
    assert PARTS.items() <= scrub.ids.items()
    swapped = dict(POINTS, OAK=POINTS["PINE"], PINE=POINTS["OAK"])
    run(scrub, 23, 6, places=swapped)
    assert scrub.ids["OAK"] == "Right foot"


def test_looking_back_with_a_headset_cannot_reverse_every_pair():
    scrub = Scrub({})
    for i in range(240):
        row = packet(i/10, angle=0 if i < 70 else 180, hands=False)
        row["devices"][0]["role"] = "hmd"
        scrub.state(row, i/10)
    assert scrub.ids == PARTS


@pytest.mark.parametrize("table", [False, True])
def test_reversed_hands_alone_cannot_set_sides(table):
    scrub = Scrub(PARTS)
    neutral = dict(POINTS, CROWN=(0, 1.74, -.04))
    for i in range(50):
        row = packet(i/10, places=neutral)
        for hand, x in zip(row["devices"][-2:], (.26, -.26)):
            if table:
                hand["p"] = [x, .85, -.58]
            else:
                hand["p"][0] = x+.04*math.sin(i/10)
        scrub.state(row, i/10)
    assert scrub.found == {"CROWN": "Head"}
    run(scrub, 5)
    assert scrub.found == PARTS


@pytest.mark.parametrize("headset", [False, True])
def test_sustained_reversal_rechecks_all_sides(headset):
    scrub = Scrub({})
    reversed_pairs = {k: (-x, y, z) for k, (x, y, z) in POINTS.items()}
    run(scrub, seconds=4, places=reversed_pairs)
    assert scrub.found["OAK"] == "Right foot"
    for i in range(40, 160):
        row = packet(i/10)
        if headset:
            row["devices"][0].update(role="hmd", serial="MASK")
        scrub.state(row, i/10)
        if i < 60:
            assert scrub.found["OAK"] == "Right foot"
    assert all(scrub.found.get(k) == part for k, part in PARTS.items() if " " in part)


def test_narrow_crossing_before_first_stance():
    scrub = Scrub({})
    run(scrub, places=dict(POINTS, OAK=(.08, .08, 0), PINE=(-.08, .08, 0)))
    assert scrub.found == {"CROWN": "Head"}


@pytest.mark.parametrize("hands", [True, False])
def test_looking_back_with_only_feet(hands):
    scrub = Scrub({})
    feet = {k: POINTS[k] for k in ("CROWN", "OAK", "PINE")}
    for i in range(160):
        row = packet(i/10, places=feet, angle=130 if i >= 40 else 0, hands=hands)
        row["devices"][0]["role"] = "hmd"
        scrub.state(row, i/10)
        if i >= 40:
            assert scrub.found.get("OAK") == "Left foot"


def test_headset_facing_against_clear_hands_at_start():
    scrub = Scrub({})
    for i in range(50):
        row = packet(i/10, angle=130)
        row["devices"][0]["role"] = "hmd"
        scrub.state(row, i/10)
    assert scrub.found == {"CROWN": "Head"}


def test_high_elbow_at_start_keeps_head_uncertain():
    scrub = Scrub({})
    run(scrub, places=dict(POINTS, BLUE=(.12, 2.06, 0)))
    assert not scrub.found


def test_raised_elbow_during_head_loss():
    scrub = Scrub({})
    run(scrub, seconds=5)
    for i in range(50, 120):
        row = packet(i/10, places=dict(POINTS, BLUE=(.17, 1.91, -.07)))
        row["devices"][0]["valid"] = False
        state = scrub.state(row, i/10)
        assert scrub.found == PARTS
    assert state.lost == ["Head"]


def test_missing_elbow_does_not_block_a_leg_swap():
    scrub = Scrub({})
    run(scrub)
    latch = scrub.gates["Right elbow", "lost"]
    swapped = dict(POINTS, ASH=POINTS["OAK"], OAK=POINTS["ASH"])
    del swapped["BLUE"]
    state = run(scrub, 8, 15, places=swapped)
    assert scrub.found == dict(PARTS, ASH="Left foot", OAK="Left knee")
    assert state.lost == ["Right elbow"]
    assert scrub.gates["Right elbow", "lost"] is latch


def test_known_elbow_cannot_replace_a_departed_headset():
    scrub = Scrub({})
    for i in range(100):
        row = packet(i/10, places=POINTS if i < 40 else dict(POINTS, BLUE=(.17, 1.91, -.07)))
        row["devices"][0].update(role="hmd", valid=i < 40)
        scrub.state(row, i/10)
    assert scrub.found.get("BLUE") == "Right elbow"
    assert "Head" not in scrub.found.values()


@pytest.mark.parametrize("backlog", [1, 32, 33])
def test_new_discovery_order_never_joins_trails_across_a_reset(backlog):
    from collections import deque

    scrub = Scrub(PARTS)
    motion, scene = Motion(), Scene("corner", False)
    motion.push(scrub.state(packet(0), 0))
    scene.draw(motion.draw(0))
    pending = deque(maxlen=32)
    for i in range(1, backlog+1):
        t = i/20
        row = packet(t)
        row["devices"][3:5] = reversed(row["devices"][3:5])
        row["room"] = {"epoch": 1}
        pending.append(scrub.state(row, t))
    for state in pending:
        motion.push(state)
    scene.draw(motion.draw(t))
    assert len(scene.paths["Left foot"]) == 1
    assert motion.origin == pending[0].t


@pytest.mark.parametrize("height, depth", [(.9, .58), (.9, .08), (2.06, .35)])
def test_one_bad_position_does_not_make_a_fixed_mount_wearable(height, depth):
    places = {k: p for k, p in POINTS.items() if k != "TOP"}
    scrub = Scrub({})
    for i in range(200):
        row = packet(i/10, places=places)
        row["devices"].append(dict(serial="MOUNT", role="tracker", valid=True,
                                   p=[.026 if not i else 0, height, depth]))
        scrub.state(row, i/10)
        assert scrub.found.get("MOUNT") not in ("Head", "Waist")


def test_distant_tracker_on_floor_does_not_block_stance():
    scrub = Scrub({})
    run(scrub, places=dict(POINTS, EXTRA=(3, .04, 2)))
    assert scrub.found == PARTS


@pytest.mark.parametrize("dx, dz", [(0, -.82), (0, .84), (1.7, 0)])
def test_two_stances_give_no_answer(dx, dz):
    places = {k: p for k, p in POINTS.items() if k not in ("RED", "BLUE", "TOP")}
    other = {"OTHER"+k: (x+dx, y-.025, z+dz) for k, (x, y, z) in places.items()}
    scrub = Scrub({})
    run(scrub, places=places | other)
    assert not scrub.found


@pytest.mark.parametrize("both", [False, True])
def test_low_elbows_without_a_belt(both):
    places = {k: p for k, p in POINTS.items() if k not in ("BELT", "TOP", "BLUE")}
    places["RED"] = (-.26, 1.12, 0)
    if both:
        places["BLUE"] = (.28, 1.12, 0)
    scrub = Scrub({})
    run(scrub, places=places)
    assert "Waist" not in scrub.found.values()
    assert scrub.found["OAK"] == "Left foot"
    if both:
        assert scrub.found["RED"] == "Left elbow" and scrub.found["BLUE"] == "Right elbow"


@pytest.mark.parametrize("detect", [True, False])
def test_working_controller_replaces_disconnected_hand(detect):
    scrub = Scrub({}, detect=detect)
    for i in range(40):
        row = packet(i/10)
        left = row["devices"][-2]
        row["devices"].insert(0, dict(left, serial="OLD", valid=False, connected=False))
        state = scrub.state(row, i/10)
    assert scrub.ids["A"] == "Left hand" and "Left hand" not in state.lost
    assert state.marks["Left hand"].p == tuple(left["p"])
    if detect:
        assert scrub.found == PARTS


@pytest.mark.parametrize("first", [True, False])
@pytest.mark.parametrize("x", [.29, -.78])
def test_disagreeing_controllers_keep_the_incumbent_but_cannot_supply_sides(first, x):
    scrub = Scrub({})
    scrub.state(packet(0), 0)
    for i in range(1, 60):
        row = packet(i/10)
        devices = row["devices"]
        left = devices[-2]
        other = dict(left, serial="OTHER", p=[x, 1., -.15])
        devices.insert(0 if first else len(devices), other)
        state = scrub.state(row, i/10)
        assert state.marks["Left hand"].p == tuple(left["p"])
    assert scrub.found == {"CROWN": "Head"}
    run(scrub, 6)
    assert scrub.found == PARTS


def test_four_low_markers_only_clear_names_with_two_distinct_bodies():
    scrub = Scrub({})
    run(scrub)
    low = dict(POINTS, ASH=(-.2, .1, -.3), ELM=(.2, .1, -.3))
    run(scrub, 8, 2, places=low)
    assert scrub.found == PARTS
    other = {"OTHER"+k: (x+2, y, z) for k, (x, y, z) in POINTS.items()}
    run(scrub, 10, 2, places=POINTS | other)
    assert not scrub.found


def still_packet(t):
    row = dict(packet(0), t=t)
    row["devices"][0]["role"] = "hmd"
    return row


def test_elbow_rename_keeps_calibrated_knees_still():
    scrub = Scrub({k: v for k, v in PARTS.items() if not v.endswith(" elbow")})
    motion = Motion()
    for i in range(31):
        t = i/20
        motion.push(scrub.state(still_packet(t), t))
        pose = motion.draw(t)
        if i == 29:
            assert pose.calibrated and "Right elbow" not in pose.points
            knee = pose.joints["Right knee"]
            fit = motion.cal
    assert "Right elbow" in pose.points
    assert pose.joints["Right knee"] == pytest.approx(knee)
    assert pose.calibrated and motion.cal is fit


def test_saved_fit_is_checked_as_soon_as_names_settle():
    state = Scrub(PARTS).state(packet(0), 0)
    fit = legs.fit({k: m.p for k, m in state.marks.items()}, state.marks)
    motion, scrub = Motion(cached=fit), Scrub({})
    for i in range(31):
        t = i/20
        state = scrub.state(packet(t), t)
        motion.push(state)
        if i < 30:
            assert not motion.cal
    assert legs.supports_cache(fit, state)
    assert motion.cal is fit and motion.reference is fit


def test_incompatible_rename_fades_old_joints_on_the_same_devices():
    scrub = Scrub(dict(PARTS, OAK="Right foot", PINE="Left foot"))
    motion = Motion()
    for i in range(61):
        t = i/20
        motion.push(scrub.state(still_packet(t), t))
        before = motion.draw(t)
    assert before.calibrated
    scrub.detect = False
    motion.push(scrub.state(still_packet(3.05), 3.05))
    after = motion.draw(3.05)
    assert not after.calibrated
    for part, old in (("Right foot", "Left foot"), ("Left knee", "Left knee")):
        assert after.joints[part] == pytest.approx(before.joints[old])
        assert after.joints[part] != after.points[part]
    later = motion.draw(3.45)
    assert later.joints == later.points


def test_sideways_weight_shift_does_not_invalidate_straps():
    scrub = Scrub(PARTS)
    state = scrub.state(packet(0), 0)
    fit = legs.fit({k: m.p for k, m in state.marks.items()}, state.marks)
    shifted = {k: (x+.05, y, z) if y >= 1 else (x, y, z) for k, (x, y, z) in POINTS.items()}
    state = scrub.state(packet(.1, shifted), .1)
    assert legs.supports_cache(fit, state)
    state.marks["Left foot"].q = (0, 0, 1, 0)
    assert not legs.supports_cache(fit, state)
    state.marks["Left foot"].q = (1, 0, 0, 0)
    state.marks["Left foot"], state.marks["Right foot"] = state.marks["Right foot"], state.marks["Left foot"]
    assert not legs.supports_cache(fit, state)


def test_missing_arm_cannot_block_a_swap_with_an_off_centre_belt():
    scrub = Scrub({})
    run(scrub)
    places = dict(POINTS, ASH=POINTS["OAK"], OAK=POINTS["ASH"], BELT=(.14, 1., 0))
    del places["BLUE"]
    run(scrub, 8, 15, places=places)
    assert scrub.found == dict(PARTS, ASH="Left foot", OAK="Left knee")


def test_one_clear_controller_and_forward_lean_can_veto_a_turned_headset():
    scrub = Scrub({})
    for i in range(50):
        row = packet(i/10, angle=180)
        row["devices"][0]["role"] = "hmd"
        row["devices"].pop()
        scrub.state(row, i/10)
    assert scrub.found == {"CROWN": "Head"}


def test_reversal_after_a_kept_gap_with_intermittent_arm_tracking():
    scrub = Scrub({})
    reversed_pairs = {k: (-x, y, z) for k, (x, y, z) in POINTS.items()}
    run(scrub, seconds=4, places=reversed_pairs)
    for i in range(100):
        t = 5+i/10
        row = packet(t)
        if i % 3 == 0:
            next(d for d in row["devices"] if d["serial"] == "BLUE")["valid"] = False
        scrub.state(row, t)
        if i == 0:
            assert scrub.ids["OAK"] == "Right foot"
    assert scrub.found["OAK"] == "Left foot"
