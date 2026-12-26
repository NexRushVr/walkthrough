"""An invented dancer with trackers that can lie on the floor. Synthetic data only."""

import json

import numpy as np

from walkthrough.report import quat_to_matrix

BIN = .1
HEAD, CHEST, WAIST, KNEE, FOOT, KNEE2, FOOT2, HAND = (f'LHR-ABCDEF{i:02d}' for i in range(1, 9))
BODY = (HEAD, CHEST, WAIST, KNEE, FOOT, KNEE2, FOOT2)
CLASSES = {HEAD: 'hmd', HAND: 'controller'}
# (parent, joint seen from the parent, joint seen from the tracker)
LINKS = {CHEST: (WAIST, (0, .22, 0), (0, -.18, 0)), HEAD: (CHEST, (0, .25, .02), (0, -.15, -.05)),
         KNEE: (WAIST, (-.1, -.5, .1), (0, 0, 0)), FOOT: (KNEE, (0, -.33, 0), (0, .08, -.1)),
         KNEE2: (WAIST, (.1, -.5, .1), (0, 0, 0)), FOOT2: (KNEE2, (0, -.33, 0), (0, .08, -.1))}
ROOM = np.array([[-3., 2.4, -3.], [4., 2.4, 3.]])
SPOT = {name: (1.2 + .25 * i, .03, -.8 + .3 * i) for i, name in enumerate((*BODY, HAND))}


def quaternions(angles):
    """Yaw, pitch and roll in radians (N x 3) as w, x, y, z."""
    c, s = np.cos(angles / 2).T, np.sin(angles / 2).T
    yaw = np.stack([c[0], 0 * c[0], s[0], 0 * c[0]], 1)
    pitch = np.stack([c[1], s[1], 0 * c[1], 0 * c[1]], 1)
    roll = np.stack([c[2], 0 * c[2], 0 * c[2], s[2]], 1)
    return _times(_times(yaw, pitch), roll)


def _times(a, b):
    w, x, y, z = a.T
    p, q, r, s = b.T
    return np.stack([w*p - x*q - y*r - z*s, w*q + x*p + y*s - z*r, w*r - x*s + y*p + z*q, w*s + x*r - y*q + z*p], 1)


def wave(rng, n, size, slowest=8.):
    """Smooth movement: a few sines between 0.12 and 0.8 per second."""
    t = np.arange(n) * BIN
    return sum(size / 2 * np.sin(2 * np.pi * t * rng.uniform(1 / slowest, .8) + rng.uniform(0, 7)) for _ in range(4))


class Scene:
    """seconds long, with everybody worn. off, dark and silent change parts of it."""

    def __init__(self, seconds, names=(*BODY, HAND), seed=1, still=()):
        self.rng = rng = np.random.default_rng(seed)
        self.names, self.n = list(names), int(round(seconds / BIN))
        n, count = self.n, len(self.names)
        calm = np.ones(n)
        for start, end in still:  # sitting or lying: far less movement, and never a frozen one
            calm[int(start / BIN):int(end / BIN)] = .02
        pose = {}
        walk = np.stack([wave(rng, n, .6, 20), .95 + 0 * calm, wave(rng, n, .6, 20)], 1)
        walk[:, 0] = np.cumsum(np.gradient(walk[:, 0]) * calm)
        walk[:, 2] = np.cumsum(np.gradient(walk[:, 2]) * calm)
        for name in (WAIST, *LINKS):
            size = .12 if name == WAIST else .5
            angles = np.stack([wave(rng, n, size) for _ in range(3)], 1)
            angles = np.cumsum(np.gradient(angles, axis=0) * calm[:, None], axis=0)
            quat = quaternions(angles)
            turn = quat_to_matrix(quat)
            if name == WAIST:
                pose[name] = walk, quat, turn
                continue
            parent, a, b = LINKS[name]
            at, _, around = pose[parent]
            pose[name] = at + around @ np.array(a) - turn @ np.array(b), quat, turn
        reach = np.stack([wave(rng, n, .7), .3 + wave(rng, n, .3), .4 + wave(rng, n, .3)], 1)
        pose[HAND] = pose[CHEST][0] + reach, quaternions(np.stack([wave(rng, n, 1.) for _ in range(3)], 1)), None
        self.pos = np.stack([pose[name][0] for name in self.names], 1) + rng.normal(0, .002, (n, count, 3))
        self.quat = np.stack([pose[name][1] for name in self.names], 1)
        self.kind = np.ones((n, count), np.uint8)
        self.motion = np.zeros((n, count, 3))
        self.motion[..., 0] = 25
        self.offset = rng.uniform(.7, 2., count)  # each motion sensor has its own error
        gyro = self.offset + abs(rng.normal(0, 25, (n, count))) * np.maximum(calm, .04)[:, None]
        self.motion[..., 1] = 25 * (.01 + abs(rng.normal(0, .1, (n, count))) * calm[:, None]) ** 2
        self.motion[..., 2] = 25 * gyro ** 2

    def cut(self, start, end):
        return slice(int(round(start / BIN)), min(self.n, int(round(end / BIN))))

    def off(self, name, start, end, spot=None, hand=3.):
        """Lying on the floor from start to end. hand: seconds it is carried there and back."""
        i, part = self.names.index(name), self.cut(start, end)
        spot = np.array(spot or SPOT[name])
        flat = quaternions(np.array([[.4 * i, 1.4, .1 * i]]))[0]
        for edge, toward in ((part.start, -1), (part.stop, 1)):
            for step in range(int(hand / BIN)):
                b = edge + toward * step - (toward < 0)
                if 0 <= b < self.n:
                    share = (step + 1) / (hand / BIN)
                    self.pos[b, i] = spot * (1 - share) + self.pos[b, i] * share + self.rng.normal(0, .01, 3)
        self.pos[part, i] = spot + self.rng.normal(0, .0005, (part.stop - part.start, 3))
        self.quat[part, i] = flat
        self.rest(name, start, end)
        return self

    def rest(self, name, start, end):
        i, part = self.names.index(name), self.cut(start, end)
        size = part.stop - part.start
        self.motion[part, i, 1] = 25 * (.01 + self.rng.normal(0, .0002, size)) ** 2
        self.motion[part, i, 2] = 25 * (self.offset[i] + self.rng.normal(0, .01, size)) ** 2
        return self

    def dark(self, name, start, end):
        self.kind[self.cut(start, end), self.names.index(name)] = 0
        return self

    def silent(self, name, start, end):
        self.motion[self.cut(start, end), self.names.index(name)] = 0
        return self.dark(name, start, end)

    @property
    def info(self):
        return dict(recording='synthetic', capture_start=100., bin_s=BIN, devices=self.names,
                    stations=['Base ch 1', 'Base ch 2'], channels=[1, 2], documented_floor_y_m=0.,
                    metadata=[{'model': '', 'class': CLASSES.get(name, ''), 'hardware_role': '',
                               'imu_forward': [0, 0, -1], 'endpoints': [], 'gap_check': {}} for name in self.names])

    @property
    def arrays(self):
        return dict(pos=self.pos.astype(np.float32), quat=self.quat.astype(np.float32), kind=self.kind,
                    motion=self.motion.astype(np.float32), base_pos=np.empty((0, 3)))

    def losses(self):
        """States as a replay trace gives them: lost while dark for longer than a second."""
        states = []
        for i, name in enumerate(self.names):
            states.append([100., name, 'tracking' if self.kind[0, i] else 'acquiring'])
            edges = np.flatnonzero(np.diff(self.kind[:, i].astype(int))) + 1
            for b in edges:
                states.append([100. + float(b) * BIN, name, 'tracking' if self.kind[b, i] else 'lost'])
        return sorted(states, key=lambda row: row[0])

    def cache(self, path):
        a = self.arrays
        shape = self.kind.shape
        np.savez_compressed(path, info=json.dumps(self.info), states=json.dumps(self.losses()), elapsed=self.n * BIN,
                            seen=np.zeros((*shape, 2), np.uint16), beams=np.zeros((*shape, 2), np.uint16),
                            received=np.full(shape, 25, np.uint32), missing=np.zeros(shape, np.uint32),
                            unplaced=np.zeros(shape, np.uint32), split_counts='[]', light_planes='[]',
                            points=np.zeros((shape[1], 0, 3)), normals=np.zeros((shape[1], 0, 3)),
                            base_rot=np.stack([np.eye(3)] * 2), **dict(a, base_pos=ROOM))
        return path
