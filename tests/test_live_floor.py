"""Standing, floor recovery and noise regressions for synthetic poses."""
import json
from random import Random
import unittest
from unittest.mock import Mock, patch

from walkthrough.live.legs import load
from walkthrough.live.motion import Motion
from test_live_core import reader
from test_live_motion import calibrated, feed, modified, packet


class Floor(unittest.TestCase):
    @patch("walkthrough.live.motion.save")
    def test_flat_stand_with_lower_knee_trackers(self, save):
        for mode in ("cold", "recalibrate"):
            with self.subTest(mode=mode):
                save.reset_mock()
                model, scrub = Motion(), reader()
                if mode == "recalibrate":
                    model, scrub = calibrated()
                    model.redo()
                model.persist = True
                for i in range(21, 141):
                    row = packet(i/20)
                    for d in row["devices"]:
                        if d["serial"].endswith("knee"):
                            d["p"][1] = .415
                        if d["serial"].endswith("foot"):
                            self.assertEqual(d["p"][1], .065)
                    model.push(scrub.state(row, i/20))
                self.assertTrue(model.draw(7).calibrated)
                save.assert_called_once()
                self.assertAlmostEqual(save.call_args.args[0]["floor"], 0)

    @patch("walkthrough.live.motion.save")
    def test_cold_footrest_with_higher_knees(self, save):
        model, scrub = Motion(persist=True), reader()
        for i in range(81):
            row = packet(i/20)
            for d in row["devices"]:
                if d["serial"].endswith("foot"):
                    d["p"][1] += .10
                if d["serial"].endswith("knee"):
                    d["p"][1] += .035
            model.push(scrub.state(row, i/20))
            self.assertFalse(model.draw(i/20).calibrated)
        save.assert_not_called()

    @patch("walkthrough.live.motion.save")
    def test_cold_lower_belt_saves_real_floor(self, save):
        model, scrub = Motion(persist=True), reader()
        for i in range(10):
            self.assertFalse(modified(model, scrub, i, belt=-.05).calibrated)
        self.assertTrue(modified(model, scrub, 10, belt=-.05).calibrated)
        save.assert_called_once()
        self.assertAlmostEqual(save.call_args.args[0]["floor"], 0)

    @patch("walkthrough.live.motion.save")
    def test_one_lower_foot_corrects_provisional_floor(self, save):
        model, scrub = Motion(persist=True), reader()
        # A complete upright translation is indistinguishable from a new floor.
        for i in range(11):
            pose = feed(model, scrub, i, floor=.10)
        self.assertTrue(pose.calibrated)
        self.assertAlmostEqual(pose.floor, .10)
        for i, coast in ((11, True), (12, False)):
            row = packet(i/20, floor=.10)
            foot = next(d for d in row["devices"] if d["serial"] == "Left foot")
            foot["p"][1] -= .10
            if coast:
                foot["state"] = "coasting"
            model.push(scrub.state(row, i/20))
            self.assertAlmostEqual(model.draw(i/20).floor, .10 if coast else 0)
        self.assertAlmostEqual(model.cal["floor"], 0)
        # No upward creep when the foot lifts again. A new steady stand
        # on the lower plane should replace the saved estimate.
        for i in range(13, 17):
            self.assertAlmostEqual(feed(model, scrub, i, floor=.10).floor, 0)
        for i in range(17, 36):
            self.assertAlmostEqual(feed(model, scrub, i).floor, 0)
        self.assertAlmostEqual(save.call_args.args[0]["floor"], 0)

    def test_incompatible_rise_keeps_reference(self):
        for mode in ("startup", "layout", "id", "epoch", "manual", "same"):
            with self.subTest(mode=mode):
                model, scrub = calibrated()
                original = model.reference
                if mode == "startup":
                    model, scrub = Motion(cached=model.reference), reader()
                station = .60 if mode in ("layout", "startup", "manual") else 0
                for i in range(21, 141):
                    row = packet(i/20, station=station, floor=.12)
                    next(d for d in row["devices"] if d["serial"] == "Head")["p"][1] += .06
                    if mode in ("id", "epoch"):
                        row["room"] = {mode: 2}
                    if mode == "manual" and i == 21:
                        model.redo()
                        self.assertIsNotNone(model.reference)
                        self.assertIsNone(model.cached)
                    model.push(scrub.state(row, i/20))
                    pose = model.draw(i/20)
                    self.assertAlmostEqual(pose.floor, 0)
                self.assertFalse(pose.calibrated)
                self.assertIs(model.reference, original)

    @patch("walkthrough.live.motion.save")
    def test_foot_lift_never_raises_saved_floor(self, save):
        for lift in (.03, .07):
            for missing in (False, True):
                for mode in ("auto", "manual", "startup"):
                    with self.subTest(lift=lift, missing=missing, mode=mode):
                        save.reset_mock()
                        model, scrub = calibrated()
                        if mode == "startup":
                            model, scrub = Motion(cached=model.reference), reader()
                        if mode == "manual":
                            model.redo()
                        model.persist = True
                        for i in range(21, 141):
                            pose = modified(model, scrub, i, feet=lift, missing=missing)
                            self.assertAlmostEqual(pose.floor, 0)
                        # Small lifts can refit the legs at the old floor.
                        for call in save.call_args_list:
                            self.assertAlmostEqual(call.args[0]["floor"], 0)
                        if lift == .07:
                            save.assert_not_called()
                        self.assertAlmostEqual(model.reference["floor"], 0)
                        for i in range(141, 161):
                            pose = feed(model, scrub, i)
                        self.assertTrue(pose.calibrated)
                        self.assertAlmostEqual(pose.floor, 0)

    def test_rise_waits_for_full_standing_window(self):
        model, scrub = Motion(), reader()
        for i in range(21):
            feed(model, scrub, i)
        for i in range(21, 36):
            self.assertAlmostEqual(feed(model, scrub, i, floor=.10).floor, 0)
        pose = feed(model, scrub, 36, floor=.10)
        self.assertTrue(pose.calibrated)
        self.assertAlmostEqual(pose.floor, .10)

    @patch("walkthrough.live.motion.save")
    def test_forget_starts_fresh_in_moved_room(self, save):
        model, scrub = calibrated()
        model.persist = True
        model.clear_room()
        self.assertIsNone(model.reference)
        self.assertIsNone(model.cached)
        self.assertIsNone(model.stand.reference)
        for i in range(21, 32):
            pose = feed(model, scrub, i, station=.60, floor=.12)
            self.assertAlmostEqual(pose.floor, .12)
            self.assertEqual(pose.calibrated, i == 31)
        save.assert_called_once()
        self.assertAlmostEqual(save.call_args.args[0]["floor"], .12)

    def test_partial_station_packets_and_reconnect_reject_foot_lift(self):
        model, scrub = Motion(), reader()
        for i in range(141):
            row = packet(i/20)
            if i > 20:
                for d in row["devices"]:
                    if d["serial"].endswith("foot"):
                        d["p"][1] += .07
            if i == 21:
                model.push(None)
                model.redo()
            if i <= 20 or i >= 100:
                row["bases"].append(dict(serial="second", placed=True, p=[-1, 2, -3]))
            model.push(scrub.state(row, i/20))
            self.assertAlmostEqual(model.draw(i/20).floor, 0)
        self.assertEqual(len(model.reference["layout"]), 2)
        self.assertFalse(model.cal)

    def test_lower_floor_with_missing_stations(self):
        for manual in (False, True):
            model, scrub = calibrated()
            if manual:
                model.redo()
            for i in range(21, 61):
                pose = modified(model, scrub, i, floor=-.03, missing=True)
            self.assertTrue(pose.calibrated)
            self.assertAlmostEqual(model.reference["floor"], -.03)
            self.assertEqual(model.reference["layout"], pose.state.layout)
            for i in range(61, 101):
                pose = feed(model, scrub, i)
            self.assertTrue(pose.calibrated)
            self.assertAlmostEqual(pose.floor, -.03)


def station_frame(model, scrub, i, visible, **pose):
    row = packet(i/20, **pose)
    row["room"] = dict(id="a", epoch=1)
    row["bases"].append(dict(serial="second", placed=True, p=[-1, 2, -3]))
    row["bases"] = [b for name, b in zip("AB", row["bases"]) if name in visible]
    model.push(scrub.state(row, i/20))
    return model.draw(i/20)


class PartialStations(unittest.TestCase):
    def setUp(self):
        self.model, self.scrub = Motion(), reader()
        for i in range(21):
            pose = station_frame(self.model, self.scrub, i, "AB")
        self.assertTrue(pose.calibrated)
        self.assertAlmostEqual(pose.floor, 0)
        self.model.persist = True

    @patch("walkthrough.live.motion.save")
    def test_alternating_packets_keep_fit(self, save):
        original = self.model.reference
        for i in range(21, 281):
            visible = ("A", "B", "AB")[i%3]
            pose = station_frame(self.model, self.scrub, i, visible)
            self.assertTrue(pose.calibrated)
            self.assertAlmostEqual(pose.floor, 0)
            self.assertIs(self.model.reference, original)
        save.assert_not_called()

    @patch("walkthrough.live.motion.save")
    def test_small_drop_with_alternating_stations_stays_provisional(self, save):
        for i in range(21, 281):
            pose = station_frame(self.model, self.scrub, i, "A" if i%2 else "B", floor=-.02)
            self.assertTrue(pose.calibrated)
            self.assertAlmostEqual(pose.floor, -.02)
            self.assertAlmostEqual(self.model.reference["floor"], 0)
        save.assert_not_called()

    @patch("walkthrough.live.motion.save")
    def test_placement_help_with_alternating_moved_station(self, save):
        self.model.redo()
        for i in range(21, 281):
            pose = station_frame(self.model, self.scrub, i, "A" if i%2 else "AB",
                                 station=.60, floor=.12)
            self.assertFalse(pose.missing)
            self.assertFalse(pose.calibrated)
            self.assertEqual(pose.placement_help, i >= 221)
        save.assert_not_called()

    @patch("walkthrough.live.motion.save")
    def test_placement_help_while_layout_check_blocks_stand(self, save):
        self.model.redo()
        # Hold the layout guard pending even though the pose could fit.
        self.model.layout_changed = (1.05, self.model.reference["layout"])
        for i in range(21, 222):
            pose = station_frame(self.model, self.scrub, i, "AB")
            self.assertFalse(pose.calibrated)
            self.assertEqual(pose.placement_help, i == 221)
        save.assert_not_called()
        self.model.layout_changed = None
        for i in range(222, 234):
            pose = station_frame(self.model, self.scrub, i, "AB")
        self.assertTrue(pose.calibrated)
        self.assertFalse(pose.placement_help)


def dip(model, scrub, i, depth):
    row = packet(i/20)
    foot = next(d for d in row["devices"] if d["serial"] == "Left foot")
    foot["p"][1] -= depth
    model.push(scrub.state(row, i/20))
    return model.draw(i/20)


class Grid(unittest.TestCase):
    def check_recovery(self, depth):
        model, scrub = calibrated()
        model.persist = True
        with patch("walkthrough.live.motion.save") as save:
            self.assertAlmostEqual(dip(model, scrub, 21, depth).floor, -depth)
            heights = [feed(model, scrub, i).floor for i in range(22, 122)]
            save.assert_not_called()
        self.assertAlmostEqual(heights[3], -depth)
        self.assertTrue(any(-depth < y < 0 for y in heights))
        self.assertEqual(heights, sorted(heights))
        self.assertAlmostEqual(heights[-1], 0)
        self.assertAlmostEqual(model.reference["floor"], 0)

    def test_single_three_cm_dip(self):
        self.check_recovery(.03)

    @patch("walkthrough.live.motion.save")
    def test_one_low_foot_does_not_change_saved_floor(self, save):
        model, scrub = calibrated()
        model.persist = True
        for i in range(21, 281):
            pose = dip(model, scrub, i, .03) if i <= 65 else feed(model, scrub, i)
            self.assertTrue(pose.calibrated)
            self.assertAlmostEqual(model.reference["floor"], 0)
            if i <= 65:
                self.assertAlmostEqual(pose.floor, -.03)
        self.assertAlmostEqual(pose.floor, 0)
        save.assert_not_called()

    @patch("walkthrough.live.motion.save")
    def test_crouch_with_two_mm_drift_keeps_solved_legs(self, save):
        model, scrub = calibrated()
        model.persist = True
        for i in range(21, 281):
            row = packet(i/20, drop=.18, knee=-.14)
            for d in row["devices"]:
                if d["serial"].endswith("foot"):
                    d["p"][1] -= .002
            model.push(scrub.state(row, i/20))
            pose = model.draw(i/20)
            self.assertTrue(pose.calibrated)
            self.assertIn("Left hip", pose.joints)
            self.assertIn("Right hip", pose.joints)
            self.assertFalse(pose.placement_help)
        save.assert_not_called()

    def test_single_twelve_cm_dip(self):
        self.check_recovery(.12)

    def test_recovery_uses_planted_contacts(self):
        model, scrub = calibrated()
        dip(model, scrub, 21, .03)
        # Sliding feet at 40 cm/s cannot establish a new contact plane.
        for i in range(22, 42):
            row = packet(i/20)
            for d in row["devices"]:
                if d["serial"].endswith("foot"):
                    d["p"][0] += .02*(i-21)
            model.push(scrub.state(row, i/20))
            self.assertAlmostEqual(model.draw(i/20).floor, -.03)
        # Recover only to the supported height. A brief lift cannot erase
        # the lower contacts from the rolling window.
        for i in range(42, 54):
            pose = modified(model, scrub, i, feet=-.02)
        self.assertAlmostEqual(pose.floor, -.02)
        for i in range(54, 60):
            self.assertAlmostEqual(feed(model, scrub, i).floor, -.02)
        for i in range(60, 75):
            pose = feed(model, scrub, i)
        self.assertAlmostEqual(pose.floor, 0)

    def test_redo_after_dip(self):
        for depth in (.03, .12):
            for delay in (0, 100):
                with self.subTest(depth=depth, delay=delay), patch("walkthrough.live.motion.save") as save:
                    model, scrub = calibrated()
                    model.persist = True
                    dip(model, scrub, 21, depth)
                    for i in range(22, 22+delay):
                        feed(model, scrub, i)
                    model.redo()
                    for i in range(22+delay, 32+delay):
                        feed(model, scrub, i)
                    save.assert_not_called()
                    pose = feed(model, scrub, 32+delay)
                    save.assert_called_once()
                    self.assertAlmostEqual(save.call_args.args[0]["floor"], 0)
                    self.assertAlmostEqual(pose.floor, 0)

    def test_sustained_ten_cm_lower_floor(self):
        for change in (dict(feet=-.10), dict(floor=-.10)):
            with self.subTest(change=change), patch("walkthrough.live.motion.save") as save:
                model, scrub = calibrated()
                model.persist = True
                for i in range(21, 36):
                    pose = modified(model, scrub, i, **change)
                    self.assertAlmostEqual(pose.floor, -.10)
                    self.assertAlmostEqual(model.reference["floor"], 0)
                    save.assert_not_called()
                pose = modified(model, scrub, 36, **change)
                self.assertTrue(pose.calibrated)
                save.assert_called_once()
                self.assertAlmostEqual(save.call_args.args[0]["floor"], -.10)
                self.assertAlmostEqual(model.reference["floor"], -.10)

    def test_reset_does_not_cache_a_dip(self):
        model, scrub = calibrated()
        dip(model, scrub, 21, .03)
        model.push(None)
        pose = feed(model, scrub, 22)
        self.assertTrue(pose.calibrated)
        self.assertAlmostEqual(pose.floor, 0)

    @patch("walkthrough.live.motion.save")
    def test_dip_on_first_packet_of_redo(self, save):
        model, scrub = calibrated()
        model.persist = True
        model.redo()
        dip(model, scrub, 21, .12)
        for i in range(22, 33):
            feed(model, scrub, i)
        save.assert_called_once()
        self.assertAlmostEqual(save.call_args.args[0]["floor"], 0)


def step(model, scrub, i, hz, *, dip=0., jitter=0., missing=None, feet_only=False):
    t = i/hz
    row = packet(t, missing=missing)
    feet = [d for d in row["devices"] if d["serial"].endswith("foot")]
    if feet_only:
        row["devices"] = feet
    for d in feet:
        d["p"][0] += jitter if i % 2 else -jitter
        if d["serial"] == "Left foot":
            d["p"][1] -= dip
    model.push(scrub.state(row, t))
    return model.draw(t)


class Noise(unittest.TestCase):
    def test_stale_round_three_floor_requires_fresh_stand(self):
        old = dict(calibrated()[0].reference, floor=-.03)
        old.pop("schema_version", None)
        folder, file = Mock(), Mock()
        folder.__truediv__ = Mock(return_value=file)
        file.is_symlink.return_value = False
        for schema in ({}, {"schema_version": 0}):
            with self.subTest(schema=schema), patch("walkthrough.live.motion.save") as save:
                file.read_text.return_value = json.dumps(dict(old, **schema))
                model, scrub = Motion(cached=load(folder), persist=True), reader()
                self.assertIsNone(model.reference)
                for i in range(10):
                    self.assertFalse(feed(model, scrub, i).calibrated)
                save.assert_not_called()
                pose = feed(model, scrub, 10)
                self.assertTrue(pose.calibrated)
                self.assertAlmostEqual(pose.floor, 0)
                save.assert_called_once()
                saved = save.call_args.args[0]
                self.assertAlmostEqual(saved["floor"], 0)
                self.assertGreater(saved["schema_version"], 0)
                file.read_text.return_value = json.dumps(saved)
                self.assertEqual(load(folder), saved)
                model.redo()
                for i in range(11, 22):
                    feed(model, scrub, i)
                self.assertEqual(save.call_count, 2)
                self.assertAlmostEqual(save.call_args.args[0]["floor"], 0)

    @patch("walkthrough.live.motion.save")
    def test_missing_knee_during_recalibration(self, save):
        model, scrub = calibrated()
        model.persist = True
        self.assertAlmostEqual(step(model, scrub, 21, 20, dip=.12).floor, -.12)
        model.redo()
        for i in range(22, 122):
            pose = feed(model, scrub, i, missing="Left knee")
            self.assertFalse(pose.calibrated)
            if i >= 61:
                self.assertAlmostEqual(pose.floor, 0)
        self.assertAlmostEqual(model.reference["floor"], 0)
        save.assert_not_called()
        for i in range(122, 147):
            pose = feed(model, scrub, i)
        self.assertTrue(pose.calibrated)
        save.assert_called_once()
        self.assertAlmostEqual(save.call_args.args[0]["floor"], 0)

    @patch("walkthrough.live.motion.save")
    def test_only_feet_without_any_fit(self, save):
        model, scrub = Motion(persist=True), reader()
        noise = Random(5)
        for i in range(21):
            step(model, scrub, i, 20, feet_only=True)
        self.assertAlmostEqual(step(model, scrub, 21, 20, dip=.12, feet_only=True).floor, -.12)
        for i in range(22, 62):
            pose = step(model, scrub, i, 20, feet_only=True, jitter=noise.uniform(-.005, .005))
        self.assertAlmostEqual(pose.floor, 0)
        self.assertIsNone(model.reference)
        save.assert_not_called()

    def test_missing_foot_or_large_oscillation_cannot_lift_grid(self):
        # A moving average alone would cancel even a 40 mm alternating step.
        for change in (dict(missing="Left foot"), dict(jitter=.020)):
            with self.subTest(change=change):
                model, scrub = calibrated()
                step(model, scrub, 21, 20, dip=.12)
                for i in range(22, 62):
                    pose = step(model, scrub, i, 20, **change)
                    self.assertAlmostEqual(pose.floor, -.12)

    def test_planted_jitter_after_both_dips(self):
        for hz in (20, 60):
            for jitter in (.0015, .005):
                for depth in (.03, .12):
                    with self.subTest(hz=hz, jitter=jitter, depth=depth):
                        model, scrub = calibrated()
                        start = hz+1
                        pose = step(model, scrub, start, hz, dip=depth, jitter=jitter)
                        self.assertAlmostEqual(pose.floor, -depth)
                        heights = [step(model, scrub, i, hz, jitter=jitter).floor
                                   for i in range(start+1, start+5*hz+1)]
                        self.assertAlmostEqual(heights[hz//5-1], -depth)
                        self.assertAlmostEqual(heights[2*hz-1], 0)
                        self.assertEqual(heights, sorted(heights))
                        self.assertLessEqual(max(b-a for a, b in zip(heights, heights[1:])),
                                             .12/hz+1e-9)
                        self.assertAlmostEqual(heights[-1], 0)
                        self.assertAlmostEqual(model.reference["floor"], 0)

    def test_fresh_stand_with_noisy_feet(self):
        for hz in (20, 60):
            with self.subTest(hz=hz):
                model, scrub = Motion(), reader()
                for i in range(hz//2+1):
                    pose = step(model, scrub, i, hz, jitter=.005)
                self.assertTrue(pose.calibrated)
                self.assertAlmostEqual(model.reference["floor"], 0)
