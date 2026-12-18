"""Regression cases from the v1 stream review. Synthetic role names only."""
import math
import socket
import threading
import unittest
from unittest.mock import patch

from walkthrough.live.legs import Bend, dot, project, same_layout, sub, unit
from walkthrough.live.motion import DELAYS, Motion
from walkthrough.live.page import Handler, Page
from walkthrough.live.scene import Scene
from test_live_core import reader, sample


def packet(t, *, drop=0., knee=-.035, missing=None, floor=0., station=0., yaw=0.):
    row = sample(t)
    row["devices"] = [d for d in row["devices"] if d["serial"] != missing]
    for d in row["devices"]:
        d["p"][1] += floor
        if d["serial"] in ("Waist", "Chest", "Head"):
            d["p"][1] -= drop
        if d["serial"].endswith("knee"):
            d["p"][2] = knee
    b = row["bases"][0]
    b["p"][0] += station
    b["q"] = [math.cos(yaw/2), 0, math.sin(yaw/2), 0]
    return row


def feed(model, scrub, i, **kw):
    t = i/20
    model.push(scrub.state(packet(t, **kw), t))
    return model.draw(t)


def calibrated():
    model, scrub = Motion(), reader()
    for i in range(21):
        feed(model, scrub, i)
    assert model.cal
    return model, scrub


class Standing(unittest.TestCase):
    def check_links(self, pose):
        self.assertFalse(pose.calibrated)
        self.assertEqual(pose.points, pose.joints)
        hud = str(Scene("corner", False).draw(pose))
        if pose.missing:
            self.assertIn("Floor needs", hud)
            self.assertNotIn("Stand still", hud)
        else:
            self.assertIn("Stand still to calibrate", hud)

    def reject(self, **kw):
        for cached in (None, calibrated()[0].cal):
            model, scrub = Motion(cached=cached), reader()
            for i in range(20):
                self.check_links(feed(model, scrub, i, **kw))

    def test_fifteen_cm_crouch(self):
        self.reject(drop=.15, knee=-.20)
        self.reject(drop=.15)

    def test_high_seat_feet_under(self):
        self.reject(drop=.18, knee=-.14)

    def test_low_seat(self):
        self.reject(drop=.39, knee=-.33)

    def test_flexion_even_at_normal_height(self):
        self.reject(knee=-.19)

    def test_missing_knee(self):
        self.reject(missing="Left knee")

    def test_raised_foot(self):
        model, scrub = Motion(), reader()
        for i in range(20):
            row = packet(i/20)
            next(d for d in row["devices"] if d["serial"] == "Left foot")["p"][1] += .055
            model.push(scrub.state(row, i/20))
        self.check_links(model.draw(.95))

    def test_cache_startup(self):
        saved = calibrated()[0].cal
        self.assertTrue(feed(Motion(cached=saved), reader(), 0).calibrated)
        for change in (dict(floor=.18), dict(station=.28), dict(yaw=.4)):
            self.check_links(feed(Motion(cached=saved), reader(), 0, **change))

    def test_room_change_without_epoch(self):
        for change in (dict(floor=.15), dict(station=.28), dict(yaw=.4)):
            model, scrub = calibrated()
            for i in range(21, 28):
                pose = feed(model, scrub, i, **change)
            self.check_links(pose)
            for i in range(28, 42):
                pose = feed(model, scrub, i, **change)
            self.assertTrue(pose.calibrated)
            self.assertAlmostEqual(pose.floor, change.get("floor", 0))

    def test_reset_seated_and_missing(self):
        for change in (dict(drop=.15), dict(missing="Waist"), dict(floor=.16)):
            model, scrub = calibrated()
            row = packet(1.05, **change)
            row["room"] = {"epoch": 4}
            model.push(scrub.state(row, 1.05))
            self.check_links(model.draw(1.05))

    def test_floor_shift_seated_without_reset(self):
        model, scrub = calibrated()
        for i in range(21, 35):
            pose = feed(model, scrub, i, drop=.18, floor=-.12)
        self.check_links(pose)

    def test_jump_keeps_fit(self):
        model, scrub = calibrated()
        for i, dy in enumerate((.08, .15, .20, .24, .25, .22, .17, .11, .05, 0), 21):
            self.assertTrue(feed(model, scrub, i, floor=dy).calibrated)

    def test_order_noise_and_quaternion_sign(self):
        a, b = ((0, 1, 0), (1, 0, 0, 0)), ((2, 1, 2), None)
        self.assertTrue(same_layout((a, b), (b, ((.002, 1, 0), (-1, 0, 0, 0)))))


class Recovery(unittest.TestCase):
    def test_invalid_from_first_packet(self):
        model, scrub = Motion(), reader()
        for i in range(6):
            row = sample(i/20)
            next(d for d in row["devices"] if d["serial"] == "Left knee")["valid"] = False
            model.push(scrub.state(row, i/20))
            pose = model.draw(i/20)
            self.assertEqual(pose.state.count, 9)
        self.assertEqual(pose.state.lost, ["Left knee"])
        self.assertIn("8 / 9 tracked", str(Scene("corner", False).draw(pose)))
        for i in range(6, 15):
            pose = feed(model, scrub, i)
        self.assertFalse(pose.state.lost)
        self.assertLess(pose.recovery["Left knee"], .1)

    def test_latched_return_and_leg_blend(self):
        model, scrub = calibrated()
        for i in range(21, 28):
            pose = feed(model, scrub, i, missing="Left knee")
        self.assertNotIn("Left hip", pose.joints)
        for i in range(28, 36):
            pose = feed(model, scrub, i, knee=-.29)
            self.assertIn("Left knee", pose.state.lost)
            self.assertNotIn("Left knee", pose.points)
            self.assertNotIn("Left hip", pose.joints)
        dots, offsets = [], []
        for i in range(36, 44):
            pose = feed(model, scrub, i, knee=-.29)
            self.assertFalse(pose.state.lost)
            dots.append(pose.points["Left knee"][2])
            offsets.append(math.dist(pose.joints["Left hip"], pose.points["Waist"]))
        self.assertAlmostEqual(dots[0], -.035)
        self.assertAlmostEqual(dots[-1], -.29)
        self.assertLess(max(abs(a-b) for a, b in zip(dots, dots[1:])), .085)
        self.assertEqual(offsets, sorted(offsets))
        self.assertEqual(offsets[0], 0)
        self.assertGreater(offsets[-1], .09)

    def test_interrupted_recovery(self):
        model, scrub = calibrated()
        for i in range(21, 28):
            feed(model, scrub, i, missing="Waist")
        for i in range(28, 48):
            row = packet(i/20)
            if i in (34, 41):
                row["devices"][2]["state"] = "coasting" if i == 34 else "lost"
            model.push(scrub.state(row, i/20))
            pose = model.draw(i/20)
            self.assertIn("Waist", pose.state.lost)
            self.assertNotIn("Waist", pose.points)
            self.assertNotIn("Right hip", pose.joints)

    def test_short_hold_return(self):
        model, scrub = calibrated()
        feed(model, scrub, 21, missing="Left knee")
        pose = feed(model, scrub, 22, knee=-.32)
        self.assertFalse(pose.state.lost)
        self.assertAlmostEqual(pose.points["Left knee"][2], -.035)
        self.assertGreater(math.dist(pose.joints["Left hip"], pose.points["Waist"]), .09)

    def test_inverted_pole_is_never_accepted(self):
        for warm in (False, True):
            solver = Bend()
            root, tip = (0, 1, 0), (0, .3, .12)
            forward = (0, 0, -1)
            if warm:
                solver.solve(root, tip, (.08, .6, -.2), .45, .45, forward, 1/30)
            for i in range(100):
                mid = solver.solve(root, tip, (.03, .62, .4), .45, .45, forward, 1/30)
                bend = project(sub(mid, root), unit(sub(tip, root)))
                self.assertGreater(dot(bend, forward), .03)


class Limits(unittest.TestCase):
    def test_station_expiry_and_cap(self):
        scrub = reader()
        for i in range(100):
            row = sample(i/100)
            row["bases"][0]["serial"] = str(i)
            row["devices"][0]["coverage"] = [dict(base=str(i), frames=1)]
            scrub.state(row, row["t"])
        self.assertEqual(len(scrub.last_ray), 64)
        self.assertNotIn("0", scrub.last_ray)
        for i in range(10):
            row = sample(1+i*.25)
            row["devices"][0]["coverage"] = [dict(base="station", frames=1)]
            scrub.state(row, row["t"])
        self.assertEqual(list(scrub.last_ray), ["station"])
        self.assertIn("0", scrub.seen_here)
        self.assertIn("99", scrub.seen_here)

    def test_headers_and_admission(self):
        with patch.object(Page, "capacity", 1), patch.object(Handler, "timeout", .35), Page(0) as page:
            worker = threading.Thread(target=page.serve_forever, args=(.02,), daemon=True)
            worker.start()
            try:
                with socket.create_connection(page.server_address, 2) as first:
                    first.sendall(b"GET / HTTP/1.1\r\nHost: ")
                    with socket.create_connection(page.server_address, 2) as excess:
                        self.assertEqual(excess.recv(1), b"")
                    self.assertEqual(first.recv(1), b"")
                self.assertTrue(page.slots.acquire(timeout=1))
                page.slots.release()
            finally:
                page.shutdown()
                worker.join(1)


class Camera(unittest.TestCase):
    def test_elevated_look_at(self):
        pose = feed(Motion(), reader(), 0)
        for layout in ("corner", "vertical"):
            view = Scene(layout, False)
            view.draw(pose)
            x, y, z = view.center
            cx, cy, scale, d = view.project((x, y, z))
            self.assertEqual((cx, cy), (380, view.h/2))
            self.assertAlmostEqual(scale*d, view.h/(2*math.tan(math.radians(21))))
            # An object on the near side of the target appears lower.
            self.assertGreater(view.project((x, y, z+.3))[1], cy)


def modified(model, scrub, i, *, feet=0., belt=0., missing=False, station=0.,
             knee=None, state=None, floor=0.):
    row = packet(i/20, station=station, floor=floor)
    if missing:
        row["bases"] = []
    for d in row["devices"]:
        if d["serial"].endswith("foot"):
            d["p"][1] += feet
        if d["serial"] == "Waist":
            d["p"][1] += belt
        if d["serial"] == "Left knee":
            if knee is not None:
                d["p"][2] = knee
            if state:
                d["state"] = state
    model.push(scrub.state(row, i/20))
    return model.draw(i/20)


class Calibration(unittest.TestCase):
    def test_low_waist_mount(self):
        model, scrub = Motion(), reader()
        for i in range(16):
            pose = modified(model, scrub, i, belt=-.05)
        self.assertTrue(pose.calibrated)
        self.assertAlmostEqual(pose.floor, 0)

    def test_feet_on_rest_without_history(self):
        model, scrub = Motion(), reader()
        for i in range(40):
            self.assertFalse(modified(model, scrub, i, feet=.10).calibrated)

    def test_recent_lower_contact_outlasts_standing_window(self):
        model, scrub = Motion(), reader()
        for i in range(6):
            feed(model, scrub, i, missing="Left knee")
        # Even a plausible upright pose on a higher plane needs evidence.
        for i in range(6, 46):
            self.assertFalse(modified(model, scrub, i, floor=.10).calibrated)
        for i in range(46, 61):
            pose = feed(model, scrub, i)
        self.assertTrue(pose.calibrated)
        self.assertAlmostEqual(pose.floor, 0)

    @patch("walkthrough.live.motion.save")
    def test_footrest_cannot_replace_accepted_floor(self, save):
        for mode in ("running", "startup", "redo"):
            model, scrub = calibrated()
            if mode == "startup":
                model, scrub = Motion(cached=model.cal), reader()
            if mode == "redo":
                model.redo()
            model.persist = True
            # Both mounts rise 10 cm. A slightly higher belt also makes
            # this pose pass a plain waist-to-stature ratio check.
            for i in range(21, 111):
                pose = modified(model, scrub, i, feet=.10, belt=.035)
                if pose.calibrated:
                    self.assertAlmostEqual(pose.floor, 0)
            save.assert_not_called()
            for i in range(111, 127):
                pose = feed(model, scrub, i)
            self.assertTrue(pose.calibrated)
            self.assertAlmostEqual(pose.floor, 0)
            save.reset_mock()


class Layout(unittest.TestCase):
    def test_one_omission_or_outlier_keeps_solved_leg(self):
        for change in (dict(missing=True), dict(station=1.2)):
            model, scrub = calibrated()
            old = model.cal
            for i in range(21, 31):
                pose = modified(model, scrub, i, **(change if i%2 else {}))
                self.assertIs(model.cal, old)
                self.assertIn("Left hip", pose.joints)

    def test_incomplete_first_packet_retries_cached_fit(self):
        old = calibrated()[0].cal
        model, scrub = Motion(cached=old), reader()
        self.assertFalse(modified(model, scrub, 0, missing=True).calibrated)
        self.assertTrue(feed(model, scrub, 1).calibrated)
        self.assertIs(model.cal, old)

    def test_persistent_omission_then_matching_layout(self):
        model, scrub = calibrated()
        for i in range(21, 29):
            pose = modified(model, scrub, i, missing=True)
        self.assertFalse(pose.calibrated)
        self.assertTrue(feed(model, scrub, 29).calibrated)


def recovery_steps(mode, calibrated_leg, transition):
    model, scrub = Motion(mode), reader()
    samples = []
    for i in range(50):
        # The same displacement at 20 Hz input, observed on the 30 Hz clock.
        row = packet(i/20, missing=None if calibrated_leg else "Right knee")
        d = next(d for d in row["devices"] if d["serial"] == "Left knee")
        if i >= 21:
            if i < 25 and transition == "coast":
                d.update(state="coasting")
            elif i < 23 and transition == "dip":
                d.update(valid=False)
            elif i < 27 and transition == "lost":
                d.update(valid=False)
            elif i < 30 and transition == "lost":
                d.update(state="coasting")
            else:
                d["p"][2] -= .41
        model.push(scrub.state(row, i/20))
        for tick in range(math.ceil(i*1.5), math.ceil((i+1)*1.5)):
            pose = model.draw(tick/30)
            if i >= 20 and "Left knee" in pose.points:
                samples.append((pose.points["Left knee"], pose.joints["Left knee"]))
    assert pose.calibrated == calibrated_leg
    assert abs(samples[-1][0][2]+.445) < .001
    return tuple(max(map(math.dist, path, path[1:])) for path in zip(*samples))


class Smoothing(unittest.TestCase):
    def test_max_knee_step_through_loss_coast_and_return(self):
        for mode in DELAYS:
            for solved in (True, False):
                for transition in ("coast", "dip", "lost"):
                    with self.subTest(mode=mode, solved=solved, transition=transition):
                        self.assertLess(max(recovery_steps(mode, solved, transition)), .080)

    def test_coasting_prediction_cannot_move_the_anchor(self):
        model, scrub = calibrated()
        for i in range(21, 28):
            pose = modified(model, scrub, i, knee=-.445, state="coasting")
            self.assertAlmostEqual(pose.points["Left knee"][2], -.035)
        self.assertIn("Left knee", pose.state.weak)
        pose = modified(model, scrub, 28, knee=-.445)
        self.assertAlmostEqual(pose.points["Left knee"][2], -.035)

    def test_leg_strokes_start_hidden_then_grow(self):
        model, scrub = calibrated()
        view = Scene("corner", False)
        for i in range(21, 28):
            feed(model, scrub, i, missing="Left knee")
        widths = []
        for i in range(28, 45):
            pose = modified(model, scrub, i, knee=-.29)
            if "Left hip" not in pose.joints:
                continue
            ops = view.draw(pose)
            edges = [(view.project(pose.joints[k])[:2]+view.project(pose.joints[j])[:2])
                     for k, j in (("Waist", "Left hip"), ("Left hip", "Left knee"),
                                  ("Left knee", "Left foot"))]
            strokes = [op[-1] for op in ops if op[0] == "l" and op[1:5] in edges]
            widths.append(max(strokes, default=0))
            if pose.recovery.get("Left knee") == 0:
                self.assertEqual(strokes, [])
        self.assertEqual(widths[0], 0)
        self.assertTrue(0 < widths[1] < widths[-1]/3)
        self.assertGreater(widths[-1], 7)
