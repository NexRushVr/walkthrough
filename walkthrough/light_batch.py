"""The light of one base station on one device, worked off in batches.

extract.ChannelLight and light_planes.Phases are the plain form of these rules: one sensor hit at a time. A session
with eleven devices has 25,000 hits a second, and that loop was most of an analysis. So the analysis only notes each
beam word and hit, and Light applies the same rules to some thousands of them at once with numpy.
tests/test_light_batch.py gives both forms the same light and compares everything the analysis reads.
"""
from array import array
from collections import defaultdict
import math

import numpy as np

from . import light_planes
from .light_planes import BINS, Samples

BATCH = 8192     # events of one station on one device that are worked off together
SENSORS = 32     # a light word has five bits for the sensor
REANCHOR_S = 10.0
# An event is a time and a mark: the 0.1 s bin of its report << 8, plus these flags or the sensor of a hit.
PLACED, BEAM, RESET = 1 << 5, 1 << 6, 1 << 7


class Rotor:
    """Which revolution a time belongs to, from the beam words that start each one (SobDisambiguator::OnBeamWord)."""

    def __init__(self, nominal):
        self.nominal = self.period = nominal
        self.last_beam = None
        self.rev = 0
        self.anchors = 0  # how often the count started anew: at first, after a reset, or beam words over 10 s apart

    def turn(self, t):
        """Take the beam word at t. False if it repeats or precedes the last one."""
        if self.last_beam is not None and abs(t - self.last_beam) > REANCHOR_S:
            self.last_beam = None
        if self.last_beam is None:
            self.rev += 1000  # a new anchor never shares revolution ids with the old one
            self.anchors += 1
        else:
            d = t - self.last_beam
            revs = round(d / self.period) if d > 0 else 0
            if revs <= 0:
                return False
            if revs == 1 and 0.995 * self.period < d < 1.005 * self.period:
                self.period += (d - self.period) * 0.03
            self.rev += revs
        self.last_beam = t
        return True


class _Phases:
    """light_planes.Phases for many hits at once. The first hits it holds are arrays, not a table per half turn."""

    def __init__(self):
        self.all_hits, self.first_hits, self.second_hits = [0] * BINS, [0] * BINS, [0] * BINS
        self.gaps = array('d')
        self.timed, self.across = Samples(light_planes.TIMED_LIMIT), Samples(light_planes.ACROSS_LIMIT)
        self.held = np.empty(0, np.int64), np.empty(0), np.empty(0)  # code, time and turn fraction of first hits

    @staticmethod
    def _count(histogram, fractions):
        cells = np.minimum((fractions * BINS).astype(np.int64), BINS - 1)
        histogram[:] = (np.bincount(cells, minlength=BINS) + histogram).tolist()

    def add(self, half_turn, sensor, t, fraction, rev, now):
        """Hits in order of arrival: half turn (revolution * 2 + half), sensor, time, turn fraction, the rotor's
        revolution when it arrived, and the 0.1 s bin of its report or -1."""
        self._count(self.all_hits, fraction)
        code = half_turn * SENSORS + sensor
        start = 0
        while start < len(code):
            part = slice(start, start + light_planes.FIRST_LIMIT + 1)
            start += self._pair(code[part], t[part], fraction[part], rev[part], now[part])

    def _pair(self, code, t, fraction, rev, now):
        """Pair each hit with the first one of the same sensor in the same half turn. Stops behind a hit that takes
        the first hits held over the limit, because old ones are dropped there. -> number of hits done"""
        old = len(self.held[0])
        code, t, fraction = (np.concatenate(both) for both in zip(self.held, (code, t, fraction)))
        codes, at, which = np.unique(code, return_index=True, return_inverse=True)
        first = at[which]
        is_first = first == np.arange(len(code))
        turn, half = code // (2 * SENSORS), code // SENSORS % 2
        full = is_first & (np.cumsum(is_first) > light_planes.FIRST_LIMIT)
        if full.any():
            # Over the limit, every first hit drops what is over four revolutions old. Stop where there is any.
            oldest = np.minimum.accumulate(np.where(is_first, turn, turn.max()))
            full[:old] = False
            full[old:] &= oldest[old:] < rev - 4
        full = np.flatnonzero(full)
        end = full[0] + 1 if len(full) else len(code)

        repeat = np.flatnonzero(~is_first[:end])
        start = first[repeat]
        self._count(self.first_hits, fraction[start])
        self._count(self.second_hits, fraction[repeat])
        self.gaps.extend((np.abs(t[repeat] - t[start]) * 1000.).tolist())
        self.timed.extend(now[repeat - old], code[repeat] % SENSORS, fraction[start], fraction[repeat])

        # A sensor's first hit in the second half, on every eighth revolution: was it lit in the first half too?
        second = np.flatnonzero(is_first[:end] & (half[:end] == 1) & (turn[:end] % light_planes.ACROSS_EVERY == 0))
        second = second[second >= old]
        place = np.searchsorted(codes, code[second] - SENSORS)  # never past the end: the hit's own code is larger
        lit = (codes[place] == code[second] - SENSORS) & (at[place] < second)
        second, start = second[lit], at[place][lit]
        self.across.extend(now[second - old], code[second] % SENSORS, fraction[start], fraction[second])

        keep = is_first[:end]
        if len(full):
            keep = keep & (turn[:end] >= rev[end - 1 - old] - 4)
        self.held = tuple(values[:end][keep] for values in (code, t, fraction))
        return end - old


class _Sweeps:
    """Puts hits into sweeps: all hits of one half turn, until a later beam word closes it."""

    def __init__(self, nominal):
        self.rotor = Rotor(nominal)
        self.open = (np.empty(0, np.int64),) * 3  # half turn, sensor and bin of the hits in sweeps still open

    def add(self, t, marks, bins, final):
        """Take a batch of events. -> three results:
        the bins of the beam words that count;
        index, half turn, turn fraction and rotor revolution of each hit that has a beam word to count from;
        bin of the first hit, sensors, and sensors hit twice of each sweep that is closed now."""
        control = marks & (BEAM | RESET) != 0
        rotor = self.rotor
        beams, revs, anchors = [], [], []  # of beam words that count: bin, revolution, places where the count started anew
        # Behind each beam word or reset: last beam word, period, revolution, and how many beam words counted so far.
        states = [(math.nan if rotor.last_beam is None else rotor.last_beam, rotor.period, rotor.rev, 0)]
        for reset, at, b in zip((marks[control] & RESET).tolist(), t[control].tolist(), bins[control].tolist()):
            anchor = rotor.anchors
            if reset:
                rotor.last_beam = None
                states.append((math.nan, *states[-1][1:]))
            elif rotor.turn(at):
                if rotor.anchors != anchor:
                    anchors.append(len(revs))
                revs.append(rotor.rev)
                beams.append(b)
                states.append((at, rotor.period, rotor.rev, len(revs)))
            else:
                states.append(states[-1])

        hits = np.flatnonzero(~control)
        last, period, rev, before = np.array(states).T[:, np.cumsum(control)[hits]]
        placed = np.abs(t[hits] - last) <= REANCHOR_S  # false without a beam word
        hits, last, period, rev, before = (values[placed] for values in (hits, last, period, rev, before))
        phase = (t[hits] - last) / period
        turns = np.floor(phase)
        fraction = phase - turns
        rev = rev.astype(np.int64)
        half_turn = (rev + turns.astype(np.int64)) * 2 + (fraction >= .5)
        closed = self._close(half_turn, marks[hits] % SENSORS, bins[hits], before.astype(np.int64), revs, anchors, final)
        return beams, (hits, half_turn, fraction, rev), closed

    def _close(self, half_turn, sensor, bins, before, revs, anchors, final):
        """before: how many of the batch's beam words came before the hit."""
        half_turn, sensor, bins = (np.concatenate(both) for both in zip(self.open, (half_turn, sensor, bins)))
        before = np.concatenate((np.zeros(len(half_turn) - len(before), np.int64), before))
        # Which beam word closes a hit's sweep: the first one more than two revolutions on, or the next one for a
        # hit that came later than that. A new anchor closes everything.
        closing = np.maximum(np.searchsorted(revs, half_turn // 2 + 2, 'right'), before)
        closing = np.minimum(closing, np.array([*anchors, len(revs)])[np.searchsorted(anchors, before)])
        waiting = np.zeros(len(closing), bool) if final else closing == len(revs)
        held = np.flatnonzero(waiting)
        if len(held) > BATCH:
            # Hardly any beam words. Two hits of a sensor in a half turn say all that is read: once, or more often.
            code = half_turn[held] * SENSORS + sensor[held]
            order = np.argsort(code, kind='stable')
            third = np.zeros(len(held), bool)
            third[order[2:]] = code[order[2:]] == code[order[:-2]]
            held = held[~third]
        self.open = tuple(values[held] for values in (half_turn, sensor, bins))
        sweep, sensor, bins = (half_turn * (len(revs) + 1) + closing)[~waiting], sensor[~waiting], bins[~waiting]
        if not len(sweep):
            return sweep, sweep, sweep
        # Light comes nearly in order, so number the runs of equal sweeps, not every hit.
        run = np.flatnonzero(np.diff(sweep, prepend=sweep[0] - 1))
        _, first, number = np.unique(sweep[run], return_index=True, return_inverse=True)
        number = np.repeat(number, np.diff(run, append=len(sweep)))
        hits = np.bincount(number * SENSORS + sensor, minlength=len(first) * SENSORS).reshape(-1, SENSORS)
        return bins[run[first]], (hits > 0).sum(1), (hits > 1).sum(1)


class Light:
    """Notes what one station sent to one device. After flush() it holds what light_planes.summarize reads of a
    ChannelLight (bins, phases, nominal) and, for the coverage map, the 0.1 s bin of every beam word (beams) and of
    every sweep on two or more sensors of the device's model (seen)."""

    def __init__(self, nominal, save=None):
        self.nominal = nominal
        self.save = save
        self.times, self.marks = array('d'), array('q')
        self.raw, self.placed = _Sweeps(nominal), _Sweeps(nominal)
        # The columns of ChannelLight.bins that are read: 0 beam words, 1 sweeps, 2 sensors, 7 sweeps with a sensor
        # hit twice, 8 sensors hit twice. The others stay 0.
        self.bins = defaultdict(lambda: [0] * 9)
        self.phases = _Phases()
        self.sensor_mask = 0  # the sensors of the device's model, once it is known
        self.seen, self.beams = array('i'), array('i')

    def beam(self, t, report_bin, placed):
        """placed: the report has a place on the recording's clock."""
        self.times.append(t)
        self.marks.append(report_bin << 8 | BEAM | (PLACED if placed and self.sensor_mask else 0))
        if len(self.times) >= BATCH:
            self._work()

    def hits(self, times, sensors, report_bin, placed):
        """Sensor hits of one report, in order."""
        mark = report_bin << 8 | (PLACED if placed else 0)
        self.times.extend(times)
        self.marks.extend([mark | sensor for sensor in sensors])
        if len(self.times) >= BATCH:
            self._work()

    def reset(self):
        """The radio link started anew: the coverage map counts again from the next beam word."""
        if self.marks and self.marks[-1] == RESET:
            return  # a second one in a row changes nothing
        self.times.append(0.)
        self.marks.append(RESET)

    def flush(self, before=None):
        """Finish the light noted so far."""
        self._work(final=True)

    def _work(self, final=False):
        t, marks = np.array(self.times), np.array(self.marks)
        del self.times[:], self.marks[:]
        bins, reset = marks >> 8, marks & RESET != 0

        # Radio resets apply only to coverage. Laser timing follows the rotor across them.
        times, words = t[~reset], marks[~reset]
        if self.save is not None and len(times):
            self.save(times, words)
        self.count(times, words, final)

        # Coverage map: from the start of the recording's clock on, with the sensors of the device's model.
        in_model = (self.sensor_mask >> marks % SENSORS) & 1 == 1
        use = reset | (marks & PLACED != 0) & (in_model | (marks & BEAM != 0))
        beams, _, (at, sensors, _) = self.placed.add(t[use], marks[use], bins[use], final)
        self.beams.extend(beams)
        self.seen.extend(at[sensors >= 2].tolist())

    def count(self, t, marks, final=False):
        """Laser timing only, with every beam word and the selected hits."""
        bins = marks >> 8
        beams, (hits, half_turn, fraction, rev), (at, sensors, doubled) = self.raw.add(t, marks, bins // 10, final)
        for second in beams:
            self.bins[second][0] += 1
        seconds, which = np.unique(at, return_inverse=True)
        counts = [np.bincount(which, weights, len(seconds)).astype(int).tolist()
                  for weights in (None, sensors, doubled > 0, doubled)]
        for second, *row in zip(seconds.tolist(), *counts):
            for column, count in zip((1, 2, 7, 8), row):
                self.bins[second][column] += count
        now = np.where(marks & PLACED, bins, -1)
        self.phases.add(half_turn, marks[hits] % SENSORS, t[hits], fraction, rev, now[hits])
