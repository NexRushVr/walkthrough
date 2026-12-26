"""Light in batches gives exactly what the plain form of the rules gives. Invented light and serials only."""
import array
from collections import Counter
import json
import math
from random import Random

import numpy as np
import pytest

from walkthrough import extract, light_batch, light_planes

DEVICE, STATION = 'LHR-ABCDEF01', 'LHB-ABCDEF02'
MASK = 0x00ffffff
PERIOD = extract.SOB_PERIOD_TICKS[0] / 48e6


class Sweeps(extract.ChannelLight):
    """The plain form of the coverage map's light: sweeps on two or more sensors of the device's model."""

    def __init__(self, channel):
        super().__init__(channel)
        self.seen = array.array('i')

    def flush(self, before):
        for key in [k for k in self.open if before is None or k[0] < before]:
            mask, b, _ = self.open.pop(key)
            if mask.bit_count() >= 2:
                self.seen.append(b)


class PlainLight:
    """light_batch.Light, one event at a time, as the analysis did it before."""

    def __init__(self, channel=0):
        self.planes = extract.ChannelLight(channel, light_planes.Phases())
        self.coverage = Sweeps(channel)
        self.sensor_mask = 0
        self.started = False

    def beam(self, t, report_bin, placed):
        self.planes.beam(t, report_bin // 10)
        if placed and self.sensor_mask:
            self.started = True
            self.coverage.beam(t, report_bin)

    def hits(self, times, sensors, report_bin, placed):
        (t,), (sensor,) = times, sensors
        self.planes.phases.now = report_bin if placed else -1
        self.planes.hit(t, sensor, report_bin // 10)
        if self.started and placed and self.sensor_mask >> sensor & 1:
            self.coverage.hit(t, sensor, report_bin)

    def reset(self):
        self.coverage.reset()


def bins_of(light):
    """The columns that are read: beam words, sweeps, sensors, sweeps with a sensor hit twice, sensors hit twice.
    The plain form also has a row for a second in which only hits came that belong to no revolution. It adds 0."""
    rows = {b: [c[i] for i in (0, 1, 2, 7, 8)] for b, c in sorted(light.bins.items())}
    return {b: row for b, row in rows.items() if any(row)}


def read(planes, seen, beams):
    """Everything the analysis reads of one light."""
    p = planes.phases
    samples = {name: [s.stride, *(getattr(s, field).tobytes() for field in ('bin', 'sensor', 'first', 'second'))]
               for name, s in (('timed', p.timed), ('across', p.across))}
    return dict(bins=bins_of(planes), all=p.all_hits, first=p.first_hits, second=p.second_hits, gaps=p.gaps.tobytes(),
                seen=sorted(seen), beams=dict(beams), rows=json.dumps(light_planes.summarize({(DEVICE, 0): planes}, {1: STATION})),
                **samples)


def read_plain(light):
    light.planes.flush(None)
    light.coverage.flush(None)
    return read(light.planes, light.coverage.seen, {b: c[0] for b, c in light.coverage.bins.items() if c[0]})


def read_batch(light):
    light.flush(None)
    return read(light, light.seen, Counter(light.beams))


def random_light(seed, turns, wild=True):
    """(method, arguments) in order of arrival: both planes, repeats in the same half turn, late hits, missing,
    repeated and reversed beam words, breaks of over ten seconds, a clock that jumps, radio resets."""
    rng = Random(seed)
    t, report_bin, start = 5., 0, rng.randrange(40)
    for turn in range(turns):
        if turn == turns // 8:
            yield 'mask', ()
        report_bin = max(report_bin, int((t - 5) * 10))
        placed = turn >= start
        roll = rng.random() if wild else 1.
        if roll > .06:
            yield 'beam', (t + rng.gauss(0, 2e-6), report_bin, placed)
        if .06 < roll < .09:
            yield 'beam', (t - rng.choice((0., 1., 2.5)) * PERIOD, report_bin, placed)
        for half in (0, 1):
            if rng.random() < .15:
                continue
            centre = t + PERIOD * (half * .5 + rng.uniform(.05, .3))
            for sensor in rng.sample(range(32 if wild else 24), rng.randint(1, 9)):
                at = centre + rng.gauss(0, 2e-5)
                yield 'hits', ((at,), (sensor,), report_bin, placed)
                if rng.random() < .15:
                    again = at + rng.choice((.15, .33, .0003, .6)) * PERIOD
                    yield 'hits', ((again,), (sensor,), report_bin, placed)
        if wild and rng.random() < .03:
            late = rng.choice((1.2, 3.7, 4.4, 6.1, 40., 600.)) * PERIOD
            for sensor in rng.sample(range(24), 3):
                yield 'hits', ((t - late,), (sensor,), report_bin, placed)
        if wild and rng.random() < .01:
            yield 'reset', ()
        t += PERIOD * (1 if rng.random() < .96 else rng.choice((2, 3, 7)))
        if wild and rng.random() < .004:
            t += rng.choice((10.5, 30., -12., -.2, 9.7))


def feed(light, events):
    for name, arguments in events:
        if name == 'mask':
            light.sensor_mask = MASK
        else:
            getattr(light, name)(*arguments)
    return light


def compare(events):
    plain, batch = read_plain(feed(PlainLight(), events)), read_batch(feed(light_batch.Light(PERIOD), events))
    assert [name for name in plain if plain[name] != batch[name]] == []
    return plain


@pytest.mark.parametrize('batch', [1, 7, 100, 1000, 8192])
@pytest.mark.parametrize('seed', range(8))
def test_random_light_in_batches_of_any_size(monkeypatch, seed, batch):
    monkeypatch.setattr(light_batch, 'BATCH', batch)
    seen = compare(list(random_light(seed, 60 if batch == 1 else 900)))
    assert len(seen['gaps']) and len(seen['seen']) and seen['timed'][1] and (batch == 1 or seen['across'][1])


@pytest.mark.parametrize('first, timed, across', [(1, 5, 2), (30, 16, 8), (90, 64, 33), (300, 1 << 18, 1 << 14)])
@pytest.mark.parametrize('batch', [64, 1500])
def test_limits_drop_the_same_hits_and_samples(monkeypatch, first, timed, across, batch):
    # Far lower limits than in use, so first hits are dropped and samples thinned out many times.
    monkeypatch.setattr(light_planes, 'FIRST_LIMIT', first)
    monkeypatch.setattr(light_planes, 'TIMED_LIMIT', timed)
    monkeypatch.setattr(light_planes, 'ACROSS_LIMIT', across)
    monkeypatch.setattr(light_batch, 'BATCH', batch)
    for seed in range(3):
        seen = compare(list(random_light(100 + seed, 500)))
        assert timed > 64 or seen['timed'][0] > 1


def test_light_that_fills_the_table_of_first_hits():
    events = list(random_light(7, 4000, wild=False))
    assert sum(name == 'hits' for name, _ in events) > 8 * light_planes.FIRST_LIMIT
    # A late repeat finds its first hit only while that is still held.
    late = [e for n, e in enumerate(events) if n % 997 == 0 and e[0] == 'hits']
    for n, (_, ((t,), sensors, report_bin, placed)) in enumerate(late):
        events.insert(997 * (n + 2 + n % 3), ('hits', ((t + .02 * PERIOD,), sensors, report_bin, placed)))
    compare(events)


@pytest.mark.parametrize('events', [
    [('beam', (1., 0, True))],
    # Light before any beam word belongs to no revolution.
    [('hits', ((1.,), (0,), 0, True)), ('beam', (1.1, 1, True)), ('hits', ((1.101,), (0,), 1, True))],
    [('reset', ()), ('beam', (1., 0, True)), ('reset', ()), ('hits', ((1.001,), (3,), 0, True))],
    [('mask', ()), ('beam', (1., 0, True)), ('hits', ((1.001,), (0,), 0, True)), ('hits', ((1.001,), (31,), 0, True))],
    [('mask', ()), ('beam', (1., 3, False)), ('hits', ((1.002,), (0,), 3, False)), ('hits', ((1.002,), (1,), 3, True))],
    # No beam word for nine seconds: the hits still count, half a thousand revolutions on.
    [('mask', ()), ('beam', (1., 0, True)), *(('hits', ((1. + n / 500,), (n % 24,), n // 50, True)) for n in range(5500))],
])
def test_little_or_odd_light(events):
    compare(events)


def test_light_with_hardly_any_beam_words(monkeypatch):
    # The table of first hits is over its limit for seconds, with nothing old enough to drop.
    rng = Random(9)
    events = [('mask', ())]
    for n in range(24000):
        if n % 8000 == 0:
            events.append(('beam', (5. + n / 8000 * 9.9, n // 81, True)))
        late = 30 * PERIOD if n % 500 == 499 else 0
        events.append(('hits', ((5. + n / 8000 * 9.9 - late,), (rng.randrange(32),), n // 81, True)))
    monkeypatch.setattr(light_planes, 'FIRST_LIMIT', 1000)
    calls, pair = [], light_batch._Phases._pair
    monkeypatch.setattr(light_batch._Phases, '_pair', lambda *a: calls.append(1) or pair(*a))
    compare(events)
    assert len(calls) < 200


def test_radio_resets_in_a_row_take_no_memory():
    sweep = [('beam', (1., 0, True)), *(('hits', ((1.001,), (n,), 0, True)) for n in range(3))]
    start, resets = [('mask', ()), *sweep], [('reset', ())] * 5000
    light = feed(light_batch.Light(PERIOD), start + resets)
    assert len(light.marks) == len(light.times) == len(sweep) + 1
    lost = [('hits', ((1.002,), (n,), 0, True)) for n in range(3)]  # no beam word since the reset
    assert compare(start + resets + lost + sweep + resets + lost + resets + sweep)['seen'] == [0, 0, 0]


@pytest.mark.parametrize('seed', range(4))
def test_hits_that_wait_for_a_beam_word_are_not_all_kept(monkeypatch, seed):
    # After one beam word the same half turns come again and again, the far ones once or twice. Nothing closes them.
    monkeypatch.setattr(light_batch, 'BATCH', 300)
    rng = Random(seed)
    hits = [('hits', ((1. + PERIOD * rng.choice((-1, 1)) * rng.expovariate(.5),), (rng.randrange(28),), n // 900, True))
            for n in range(20_000)]
    start = [('mask', ()), ('beam', (1., 0, True)), *hits]
    light = feed(light_batch.Light(PERIOD), start)
    waiting = Counter(zip(*(light.raw.open[i].tolist() for i in (0, 1))))
    assert max(waiting.values()) == 2 and min(waiting.values()) == 1 and len(light.raw.open[0]) < 3000
    seen = compare([*start, ('beam', (1. + PERIOD, 30, True)), *hits[:500], ('beam', (1. + 9 * PERIOD, 31, True))])
    assert len(seen['seen']) > 20 and any(row[3] for row in seen['bins'].values())


def test_beam_words_count_revolutions():
    """Rotor, which the plain form and the batches share. Expected values worked out by hand."""
    rotor = light_batch.Rotor(.02)
    steps = [  # beam word, counts, revolution, period, times the count started anew
        (100., True, 1000, .02, 1),
        (100.02, True, 1001, .02, 1),
        (100.04008, True, 1002, .0200024, 1),      # 0.4 percent long: the period follows by 3 percent of it
        (100.0602024, True, 1003, .0200024, 1),    # 0.6 percent long: too far off to learn from
        (100.0602024, False, 1003, .0200024, 1),   # repeated
        (100.05, False, 1003, .0200024, 1),        # from before the last one
        (100.065, False, 1003, .0200024, 1),       # a quarter turn on
        (100.1002072, True, 1005, .0200024, 1),    # two turns on
        (109.9613904, True, 1498, .0200024, 1),    # 9.86 s, 493 turns
        (99.9713904, False, 1498, .0200024, 1),    # back by 9.99 s
        (120.0613904, True, 2498, .0200024, 2),    # 10.1 s: the count starts anew
        (109.9613904, True, 3498, .0200024, 3),    # back by 10.1 s, too
    ]
    for n, (t, counts, rev, period, anchors) in enumerate(steps):
        assert rotor.turn(t) is counts, n
        assert (rotor.rev, rotor.anchors, rotor.period) == (rev, anchors, pytest.approx(period, abs=1e-10)), n
    assert rotor.nominal == .02


def test_flush_twice_adds_nothing():
    light = feed(light_batch.Light(PERIOD), random_light(3, 300))
    once = read_batch(light)
    assert read_batch(light) == once


def test_samples_extend_keeps_what_add_keeps():
    rng = Random(5)
    one, many = light_planes.Samples(40), light_planes.Samples(40)
    count = 0
    for size in (0, 1, 3, 39, 40, 41, 0, 200, 7, 7, 1000):
        rows = [(count + n, rng.randrange(32), rng.random(), rng.random()) for n in range(size)]
        count += size
        for row in rows:
            one.add(*row)
        many.extend(*(np.array([row[i] for row in rows], float if i > 1 else np.int64) for i in range(4)))
        assert (one.stride, one.wait) == (many.stride, many.wait)
        assert (one.bin, one.sensor, one.first, one.second) == (many.bin, many.sensor, many.first, many.second)
    assert math.log2(one.stride) >= 4
