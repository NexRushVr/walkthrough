import http.client
import json
import math
from pathlib import Path
from queue import Queue
import socket
import threading
import unittest

from walkthrough.live.feed import roles, listen, Scrub, HOST
from walkthrough.live.legs import Bend, Stand, load, unit, project, sub, dot
from walkthrough.live.motion import Motion
from walkthrough.live.page import Page
from walkthrough.live.scene import Scene


def sample(t=0):
    points = {"Head": [0, 1.73, 0], "Chest": [0, 1.35, 0], "Waist": [0, 1., 0]}
    for side, sign in (("Left", -1), ("Right", 1)):
        points[side+" knee"] = [.15*sign, .49, -.035]
        points[side+" foot"] = [.15*sign, .065, -.02]
        points[side+" elbow"] = [.26*sign, 1.23, 0]
    return dict(type="state", t=t, devices=[
        dict(serial=k, valid=True, p=p, basesSeen=4, battery=78, q=[1, 0, 0, 0]) for k, p in points.items()],
        bases=[dict(serial="station", channel="2", p=[1, 2, 3], placed=True, seen=True)])


def reader():
    return Scrub({d["serial"].upper(): d["serial"] for d in sample()["devices"]})


class Privacy(unittest.TestCase):
    def test_no_private_labels(self):
        for token in ("LHR-00000000", "LHB-11223344", "OHDG-12345678", "Test Person", "<script>example</script>",
                      "Head\nHost", "Left knee / name", "Tracker 7 / user"):
            s = Scrub({"HEAD": token})
            r = sample()
            r["devices"][0].update(model=token, role=token, name=token, state=token, result=token)
            r["room"] = {"id": token}
            r["bases"][0].update(serial=token, channel=token)
            r["devices"][1].update(serial=token, coverage=[dict(base=token, frames=3)])
            s.state(r, 0)
            s.log(dict(level="WARN", text=token, serial=token), 0)
            r["t"] = .05
            clean = s.state(r, .05)
            motion = Motion()
            motion.push(clean)
            frame = Scene("corner", False).draw(motion.draw(.05))
            self.assertTrue(token not in repr(clean) and token not in json.dumps(frame))
            self.assertEqual(clean.warning, "Driver warning")
            self.assertEqual(clean.bases[0][1], 0)

    def test_fallback_and_duplicate(self):
        s = Scrub({"HEAD": "Head", "CHEST": "Head"})
        first = s.state(sample(), 0)
        self.assertIn("Head", first.marks)
        self.assertIn("Tracker 1", first.marks)
        self.assertEqual(len(first.marks), len(sample()["devices"]))
        self.assertEqual(roles(path=Path("absent.json")), {})
        r = sample(.1)
        r["devices"].reverse()
        self.assertEqual(first.marks, s.state(r, .1).marks)

    def test_error_backlog_and_expiration(self):
        s = reader()
        s.log({"level": "WARN"}, 0)
        self.assertFalse(s.state(sample(), 0).warning)
        s.log({"level": "ERR"}, .1)
        s.log({"level": "WARN"}, .2)
        self.assertEqual(s.state(sample(.1), .3).warning, "Driver error")
        self.assertFalse(s.state(sample(.2), 4).warning)

    def test_bad_pose(self):
        r = sample()
        r["devices"][0]["p"][0] = float("nan")
        self.assertNotIn("Head", reader().state(r, 0).marks)


class Health(unittest.TestCase):
    def setUp(self):
        self.s = reader()
        self.s.state(sample(), 0)

    def test_lost_missing_recovery(self):
        for i in range(1, 6):
            r = sample(i*.05)
            del r["devices"][0]
            state = self.s.state(r, r["t"])
            self.assertEqual(bool(state.lost), i == 5)
            self.assertEqual("Head" in state.marks, i < 5)
        self.assertTrue(self.s.state(sample(.3), .3).lost)
        self.assertFalse(self.s.state(sample(.68), .68).lost)

    def test_short_dips(self):
        for i in range(1, 30):
            r = sample(.05*i)
            if i%3:
                r["devices"][0].update(battery=5, basesSeen=1)
                r["bases"][0]["seen"] = False
                r["devices"][1]["valid"] = False
            if i == 1 or not i%3:
                r["devices"][0]["coverage"] = [dict(base="station", frames=2)]
            state = self.s.state(r, r["t"])
            self.assertFalse(state.low or state.lost or state.weak)
            self.assertEqual(state.in_view, 1)
            self.assertEqual(state.battery, 78)

    def test_low_and_charging(self):
        for i in range(1, 35):
            r = sample(.1*i)
            r["devices"][0].update(battery=20 if i < 10 else 22, charging=i >= 17, basesSeen=1 if i < 8 else 3)
            r["bases"][0]["seen"] = False
            state = self.s.state(r, r["t"])
            if i == 10:
                self.assertTrue(state.low and state.weak)
                self.assertEqual(state.in_view, 0)
        self.assertFalse(state.low or state.weak)

    def test_epoch_reset(self):
        s = self.s
        self.assertFalse(s.state(sample(.1), .1).reset)
        self.assertTrue(s.state(sample(.09), .2).reset)
        self.assertTrue(s.state(dict(sample(.14), room={"epoch": 2}), .25).reset)


class Legs(unittest.TestCase):
    def test_standing_and_redo(self):
        s, m = reader(), Motion()
        for i in range(14):
            m.push(s.state(sample(i*.05), i*.05))
        self.assertAlmostEqual(m.cal["floor"], 0)
        for side in ("Left", "Right"):
            for length in ("thigh", "shin"):
                self.assertTrue(.32 < m.cal[side+" knee"][length] < .56)
        self.assertIn("Left hip", m.draw(.66).joints)
        m.redo()
        self.assertFalse(m.cal)
        self.assertEqual(m.draw(.7).joints, m.draw(.7).points)

    def test_reject_crossed_sitting_moving(self):
        for fault in ("cross", "sit", "move"):
            s, stand = reader(), Stand()
            for i in range(22):
                r = sample(i*.05)
                for d in r["devices"]:
                    if fault == "cross" and d["serial"].endswith("foot"):
                        d["p"][0] *= -1
                    if fault == "sit" and d["serial"] == "Waist":
                        d["p"][1] = .64
                    if fault == "move":
                        d["p"][2] = i*.03
                self.assertIsNone(stand.observe(s.state(r, r["t"])))

    def test_extension_pass(self):
        solver = Bend()
        prior = direction = None
        root = (0, 1, 0)
        for i in range(-45, 46):
            u = i/45
            tip = (.07*u, .045+.16*u*u, .04*u)
            pole = (.04*u, .5, .013*(-1)**i-.18*u*u)
            mid = solver.solve(root, tip, pole, .45, .45, (0, 0, -1), 1/30)
            bend = project(sub(mid, root), unit(sub(tip, root)))
            self.assertGreater(math.hypot(*bend), .03)
            if prior:
                self.assertLess(math.dist(prior, mid), .025)
                self.assertGreater(dot(direction, unit(bend)), .94)
            prior, direction = mid, unit(bend)

    def test_calibration_roundtrip(self):
        from unittest.mock import Mock
        s, m = reader(), Motion()
        for i in range(14):
            m.push(s.state(sample(i*.05), i*.05))
        folder = Mock()
        file = Mock()
        folder.__truediv__ = Mock(return_value=file)
        file.is_symlink.return_value = False
        file.read_text.return_value = json.dumps(m.cal)
        self.assertEqual(load(folder), m.cal)
        file.read_text.return_value = '{"floor": "invalid"}'
        self.assertIsNone(load(folder))

    def test_cached_refresh_stays_on_solved_joints(self):
        s, m = reader(), Motion()
        for i in range(15):
            m.push(s.state(sample(i*.05), i*.05))
        warm = Motion(cached=m.cal)
        s = reader()
        prior = None
        for i in range(26):
            t = i*.05
            warm.push(s.state(sample(t), t))
            joints = warm.draw(t).joints
            hip = joints["Left hip"]
            self.assertGreater(math.dist(joints["Waist"], hip), .09)
            if prior:
                self.assertLess(math.dist(hip, prior), .001)
            prior = hip

    def test_silent_feed(self):
        m = Motion()
        m.push(reader().state(sample(), 1))
        self.assertIsNotNone(m.draw(1.3))
        self.assertIsNone(m.draw(1.5))


class Output(unittest.TestCase):
    def test_loopback_page(self):
        with Page(0) as page:
            host, port = page.server_address
            self.assertEqual(host, "127.0.0.1")
            threading.Thread(target=page.serve_forever, daemon=True).start()
            try:
                for path, headers, expected in (("/", {}, 200), ("/view.js", {}, 200),
                    ("/", {"Host": "example.invalid"}, 403), ("/", {"Origin": "http://example.invalid"}, 403),
                    ("/frames", {"Host": "example.invalid"}, 403),
                    ("/frames", {"Origin": "http://example.invalid"}, 403),
                    ("/calibration.json", {}, 404), ("/../overlay.py", {}, 404)):
                    conn = http.client.HTTPConnection(host, port, timeout=2)
                    conn.request("GET", path, headers=headers)
                    res = conn.getresponse()
                    self.assertEqual(res.status, expected)
                    res.read()
                    conn.close()
            finally:
                page.shutdown()

    def test_loopback_reconnect(self):
        updates, stop = Queue(), threading.Event()
        with socket.socket() as reserve:
            reserve.bind((HOST, 0))
            port = reserve.getsockname()[1]
        worker = threading.Thread(target=listen, args=(port, Scrub({}), updates.put, stop), daemon=True)
        worker.start()
        try:
            self.assertIsNone(updates.get(timeout=2))
            for seen in (True, False):
                with socket.socket() as server:
                    server.bind((HOST, port))
                    server.listen(1)
                    server.settimeout(3)
                    conn, _ = server.accept()
                    with conn:
                        row = sample()
                        row["bases"][0]["seen"] = seen
                        conn.sendall(b'bad json\n'+json.dumps(row).encode()+b'\n')
                        while (state := updates.get(timeout=2)) is None:
                            pass
                        self.assertTrue(state.reset)
                        self.assertEqual(state.total, 1)
                        self.assertEqual(state.in_view, 0)
                self.assertIsNone(updates.get(timeout=2))
        finally:
            stop.set()
            worker.join(2)
