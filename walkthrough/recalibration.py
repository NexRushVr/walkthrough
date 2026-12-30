"""Pairs of trigger pulls in the full-body calibration pose. No game events are recorded."""

import numpy as np


def controllers(info):
    """Only an unambiguous Index pair and a full-body setup have been checked."""
    meta = info.get('metadata', [])
    hands = [i for i, row in enumerate(meta) if row.get('class') == 'controller']
    trackers = [i for i, row in enumerate(meta) if row.get('class') == 'generic_tracker']
    pair = [(meta[i].get('model'), meta[i].get('hardware_role')) for i in hands]
    if (len(pair) == 2 and len(trackers) >= 3 and ('Knuckles Left', 'left_hand') in pair
            and ('Knuckles Right', 'right_hand') in pair):
        return hands, trackers


class Pulls:
    """Keep just simultaneous presses. A held trigger needs a release before it can count again."""

    def __init__(self):
        self.down = {}
        self.pairs = []

    def reset(self, device):
        self.down.pop(device, None)

    def add(self, device, time, value):
        if value <= 64:
            self.down[device] = None
        elif value >= 180 and device in self.down and self.down[device] is None:
            for other, start in self.down.items():
                if start is not None and abs(time - start) <= .10:
                    self.pairs.append((max(time, start), device, other))
            self.down[device] = time

    def marks(self, info, pos, kind):
        """Recording seconds. Only the wireless Index pair and the pose seen in full-body recordings."""
        if not self.pairs or not (columns := controllers(info)):
            return []
        hands, trackers = columns
        names = {info['devices'][i] for i in hands}
        step = info['bin_s']
        marks = []
        for time, a, b in sorted(self.pairs):
            if {a, b} != names or (marks and time - marks[-1] < 3):
                continue
            i = int(time / step)
            if i < 2 or i+2 >= len(pos) or (kind[i, trackers] == 1).sum() < 3:
                continue
            # Use five direct positions per hand. An interpolated or frozen hand can look very still.
            if not (kind[i-2:i+3, hands] == 1).all():
                continue
            p = pos[i-2:i+3, hands]
            gap = p[2, 0] - p[2, 1]
            if (1.25 <= np.linalg.norm(gap) <= 2.2 and abs(gap[1]) <= .10
                    and np.linalg.norm(np.diff(p, axis=0), axis=2).max() <= .20 * step):
                marks.append(round(time, 3))
        return marks


def times(activity):
    """An old, incomplete or edited report need not have usable marks."""
    rows = (activity or {}).get('calibration_s')
    if not isinstance(rows, list):
        return ()
    return tuple(sorted({t for t in rows if type(t) in (int, float) and 0 <= t < activity['duration_s']}))


def label(activity):
    from .report import recording_time

    marks = times(activity)
    if not marks:
        return ''
    if len(marks) == 1:
        return f'Possible calibration at {recording_time(marks[0])}'
    title = f'{len(marks)} possible calibrations'
    if len(marks) == 2:
        return f'{title} at {recording_time(marks[0])} and {recording_time(marks[1])}'
    return f'{title}, last at {recording_time(marks[-1])}'


def before(data):
    """One observation on the recording clock. The gesture gives no reason for calibrating."""
    from . import body_names, verdicts, wear
    from .report import recording_time

    marks = times(data.activity)
    if not marks:
        return ''
    section = data.replay
    worn = section.get('worn')
    devices = worn.get('devices') if isinstance(worn, dict) else None
    if not isinstance(devices, dict):
        return ''
    omitted = wear.not_received(section)
    trackers = [d for d, row in devices.items() if isinstance(row, dict) and row.get('tracker')
                and d not in omitted and wear.wore(section, d)]
    if len(trackers) < 3:
        return ''
    for t in reversed(marks):
        if t < 600:
            break
        start = t - 240
        # Leave setup and recent pickups on Timeline. Require evidence the trackers were worn.
        if any(wear.worn_seconds(section, d, start, t) < t - start for d in trackers):
            continue
        lost = {}
        for row in data.losses:
            device = row['device']
            if device not in trackers:
                continue
            a = verdicts._time(row, section)
            if row['duration_s'] is None:
                continue  # The recording did not show a return.
            b = a + row['duration_s']
            length = min(t, b) - max(start, a)
            if length > 0:
                lost[device] = lost.get(device, 0.) + length
        mark = f'Possible recalibration at {recording_time(t)}.'
        if not lost:
            return mark
        device = max(lost, key=lost.get)
        part = body_names.owners(data.body).get(device, 'One tracker').lower()
        duration = verdicts.seconds(lost[device])
        return f'{mark} In the 4 minutes before, {part} lost tracking for {duration} in the replay.'
    return ''
