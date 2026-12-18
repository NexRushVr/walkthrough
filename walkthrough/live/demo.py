"""Feed the existing synthetic Walkthrough walk through the live pipeline."""
import numpy as np

from ..demo import _body
from .legs import FOOT_HEIGHT, rotate

NAMES = ("Head", "Left hand", "Right hand", "Waist", "Chest", "Left elbow",
         "Right elbow", "Left knee", "Right knee", "Left foot", "Right foot")


class Demo:
    def __init__(self):
        # Start with a second standing still so the real floor fit runs too.
        self.positions, self.rotations, _, _ = _body(np.arange(0, 60, .05))
        self.stand = self.positions[0].copy()
        self.stand[3, 1] = 1
        right = np.array(rotate(self.rotations[0, 3], (1, 0, 0)))
        for index, sign in enumerate((-1, 1)):
            leg = self.stand[3] + right * sign * .15
            self.stand[7+index] = self.stand[9+index] = leg
            self.stand[7+index, 1] = .5
            self.stand[9+index, 1] = FOOT_HEIGHT
        self.bases = [
            dict(serial=str(i), channel=i, p=[x, 2.5, z], seen=True, placed=True)
            for i, (x, z) in enumerate(((-3, -3), (3, -3), (3, 3), (-3, 3)), 1)
        ]

    def packet(self, tick, now):
        index = max(0, tick % (len(self.positions)+20) - 20)
        blend = min(1, index / 6)
        points = (1-blend)*self.stand + blend*self.positions[index]
        devices = []
        for i, name in enumerate(NAMES):
            # Illustrative coverage, two or three stations per marker.
            hits = [dict(base=b["serial"], frames=2) for j, b in enumerate(self.bases)
                    if (j+i+index//40) % 4 < 2+i%2]
            devices.append(dict(serial=str(i), role=name, valid=True, p=points[i].tolist(),
                                q=self.rotations[index, i].tolist(), coverage=hits, battery=80))
        return dict(t=now, bases=self.bases, devices=devices)
