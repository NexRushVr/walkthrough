"""LH2 phase and repeat-hit diagnostics from the recording's raw beam clock."""
from array import array
from html import escape
import json
import math
import re
from types import SimpleNamespace

import numpy as np

from .replay import open_text
from .report import fmt, quat_to_matrix, recording_time, station_name, table, write_report

TITLE = 'Laser timing'
MIXED_WEAR = ('Some saved counts include time when a device was not worn. '
              'We can’t separate those readings, so we left those devices out.')
WORN_ONLY = 'Time when a device was not worn is left out.'
NO_WORN = 'No light was recorded while these devices were worn.'
LH2_REQUIRED = ('Laser plane and coverage checks require Lighthouse 2.0 base stations. '
                'With 1.0 stations, use the driver log to check tracking interruptions.')
BINS = 100
PEAK_SEPARATION = 15  # bins, circular distance
CENTROID_RADIUS = 2  # bins on either side of the smoothed maximum
LOBE_TOLERANCE = (CENTROID_RADIUS + .5) / BINS
# LH2's nominal plane offset is 2*pi/3. Allow for tilt and viewing angle.
MIN_GAP_TURNS, MAX_GAP_TURNS = .25, .40
MIN_SWEEPS = 500
MIN_PAIRS = 51
DOUBLED_FLAG = 10.0  # percent of sweeps
# Plenty of light with next to no repeats. This many sweeps is about half a minute in view of the station, and
# the share allows 15 of them doubled, so a plane split of a third of a second already stays open.
MIN_CLEAN_SWEEPS, CLEAN_SHARE = 3000, .005
# Healthy light shows one plane in each half turn. With this share of the hits or more in the weaker half that is
# clear. Down to the smaller share the two highest peaks must also lie one in each half. A device that stays at
# two places can have both highest peaks from one plane, so the peaks alone do not decide.
EVEN_HALF, CLEAN_HALF = .3, .1
NEAR_HALF = 0.05     # turns
TIGHT_SPREAD_MS = 1.0  # p90 minus p10
# First hits held per device and station before half turns more than four revolutions old are dropped.
# A late repeat of an older half turn then counts as a first hit. 4096 gave the same result as 100000 on
# real recordings and 1024 did not, so do not go lower.
FIRST_LIMIT = 4096
# The check against the predicted planes. Tolerances are in turns of the rotor (0.01 turn is 3.6 degrees).
GAP_TOLERANCE = .03   # measured gap of a pair against the predicted distance between the planes
HIT_TOLERANCE = .05   # each hit against its own plane: a station a few degrees off in the room map still fits
NOT_PLANE_GAP = .10   # a repeat this far from the predicted gap is not the other plane
SAME_FLASH_GAP = .02  # a repeat closer than this says nothing: it can be one flash reported twice
# Planes closer than this look like an echo. Past half a turn they have swapped order.
MIN_PREDICTED_GAP, MAX_PREDICTED_GAP = .12, .5
FIT_SHARE = .8        # of the timed pairs that have a replayed position
STEADY = .03          # a predicted plane may move this far between neighbouring 0.1 s positions
ACROSS_EVERY = 8      # revolutions between samples of a sensor lit once in each half
TIMED_LIMIT, ACROSS_LIMIT = 1 << 18, 1 << 14  # samples kept per device and station
# openhouse include/lh/optical.hpp, ModelForHardware. Other versions are Lighthouse 1.0 timing.
MODEL_FOR_HARDWARE = {7: 2, 8: 2, 10: 3, 11: 4, 13: 5, 14: 5, 15: 5, 16: 5}
CURVE = (0.0076069798, 5.3685255e-06, 0.0028679863, -8.0108022e-06)  # kLh2Curve


class Samples:
    """Time bin, sensor and both phases of a sensor's two hits. When full, every second one is dropped.
    add() and extend() are the same rule for one sample and for many: change both. test_light_batch.py compares them."""

    def __init__(self, limit):
        self.bin, self.sensor, self.first, self.second = array('i'), array('b'), array('f'), array('f')
        self.limit, self.stride, self.wait = limit, 1, 0

    def add(self, now, sensor, first, second):
        if self.wait:
            self.wait -= 1
            return
        self.wait = self.stride - 1
        self.bin.append(now)
        self.sensor.append(sensor if 0 <= sensor < 127 else -1)
        self.first.append(first)
        self.second.append(second)
        if len(self.bin) >= self.limit:
            for values in (self.bin, self.sensor, self.first, self.second):
                del values[1::2]
            self.stride *= 2

    def extend(self, now, sensor, first, second):
        """add() for arrays of samples in order of arrival. The sensors are those of a light word, 0 to 31."""
        at = self.wait  # the next sample to keep
        while at < len(now):
            picked = np.arange(at, len(now), self.stride)[:self.limit - len(self.bin)]
            at = int(picked[-1]) + self.stride
            full = len(self.bin) + len(picked) >= self.limit
            for values, column in ((self.bin, now), (self.sensor, sensor), (self.first, first), (self.second, second)):
                values.extend(column[picked].tolist())
                if full:
                    del values[1::2]
            if full:
                self.stride *= 2
        self.wait = at - len(now)


class Phases:
    """Keep the first hit for each sensor in a half turn, including late arrivals.

    This is the plain form. A recording uses light_batch._Phases, the same rules for many hits at once: change both.
    test_light_batch.py compares them."""

    def __init__(self):
        self.all_hits = [0] * BINS
        self.first_hits = [0] * BINS
        self.second_hits = [0] * BINS
        self.gaps = array('d')
        # One small table per half turn: (revolution, half) -> {sensor: first hit}. Light arrives almost in
        # order, so the table of the last hit is kept at hand and most hits need no tuple of their own.
        self.open = {}
        self.held = 0
        self.last_key = self.seen = None
        # For the check against the predicted planes. The reader sets now to the 0.1 s bin of the report
        # it is decoding, or -1 when the hit has no place on the recording's clock.
        self.now = -1
        self.timed = Samples(TIMED_LIMIT)    # a sensor hit twice in one half turn
        self.across = Samples(ACROSS_LIMIT)  # a sensor hit once in each half of a turn: what healthy light looks like

    def hit(self, key, sensor, t, fraction, rev):
        i = min(int(fraction * BINS), BINS - 1)
        self.all_hits[i] += 1
        if key != self.last_key:
            seen = self.open.get(key)
            if seen is None:
                seen = self.open[key] = {}
            self.last_key, self.seen = key, seen
        else:
            seen = self.seen
        first = seen.get(sensor)
        if first is not None:
            self.first_hits[first[1]] += 1
            self.second_hits[i] += 1
            self.gaps.append(abs(t - first[0]) * 1000.)
            self.timed.add(self.now, sensor, first[2], fraction)
        else:
            seen[sensor] = t, i, fraction
            if key[1] and not key[0] % ACROSS_EVERY:
                other = self.open.get((key[0], 0))
                if other is not None and sensor in other:
                    self.across.add(self.now, sensor, other[sensor][2], fraction)
            self.held += 1
            if self.held > FIRST_LIMIT:
                self.open = {k: v for k, v in self.open.items() if k[0] >= rev - 4}
                self.held = sum(map(len, self.open.values()))
                self.last_key = None  # its table may be gone


def plane_phases(model, cal, local):
    """Turn fraction after the beam word at which each laser plane of a 2.0 station crosses points given in
    the station's frame (N x 3, the station looks down -z, y is the rotor axis). Port of Lh2Angle and
    BaseAngle in openhouse src/tracking/lighthouse_model.hpp; cal is the station's 14 calibration numbers.
    NaN where the model has no solution."""
    local = np.asarray(local, float)
    out = np.full((len(local), 2), np.nan)
    x, z = local[:, 0], -local[:, 2]
    b = np.arctan2(z, x)
    r2 = z * z + x * x
    for plane in (0, 1):
        tilt, phase, curve, gib_phase, gib_mag, ogee_phase, ogee_mag = (float(v) for v in cal[plane * 7:plane * 7 + 7])
        # Model types 3 and 5 sweep the +30 degree plane first. Every 2.0 station seen so far is type 5.
        side = 1 - plane if model in (3, 5) else plane
        tilt += -math.pi / 6 if side == 0 else math.pi / 6
        y = local[:, 1] - (.00914 if model == 3 and plane == 1 else .00925 if model >= 4 and plane == 0 else 0.)
        with np.errstate(invalid='ignore', divide='ignore'):
            s = math.tan(tilt) * y / np.sqrt(r2)
            e = np.arcsin(y / (np.sqrt(r2 + y * y) * math.cos(tilt)))
            p = ((CURVE[3] * e + CURVE[2]) * e + CURVE[1]) * e + CURVE[0]
            dp = (3 * CURVE[3] * e + 2 * CURVE[2]) * e + CURVE[1]
            ogee = np.sin(b + ogee_phase - np.arcsin(s)) * ogee_mag + curve
            a = b - np.arcsin(e * e * p * ogee / (math.cos(tilt) - ogee * (e * e * dp + 2 * e * p) * math.sin(tilt)) + s)
            a = a + np.sin(a + gib_phase) * gib_mag
        if plane:
            a = a + 2 * math.pi / 3 - phase
        out[:, plane] = (a + math.pi / 6) / (2 * math.pi)
    return out


def _station_id(value):
    return value if isinstance(value, int) else int(str(value).upper().removeprefix('LHB-'), 16)


class Geometry:
    """What the check against the predicted planes reads: the replayed poses on the analysis's 0.1 s bins,
    each device's sensor points, and the solved room's 2.0 stations with the calibration the room map
    keeps for them. A station without calibration, or of another kind, is left out and never predicted."""

    def __init__(self, room_path, stations, channels, devices, points, sensor_ids, pos, quat, kind):
        self.pos, self.quat, self.kind = pos, quat, kind
        self.devices = {device: i for i, device in enumerate(devices)}
        self.sensors = {}
        for device, model, ids in zip(devices, points, sensor_ids):
            table = np.full((32, 3), np.nan)
            for row, sensor in zip(model, ids):
                if isinstance(sensor, int) and 0 <= sensor < 32:
                    table[sensor] = row
            self.sensors[device] = table
        saved = {}
        try:
            with open(room_path, encoding='utf-8') as f:
                for base in json.load(f).get('baseStations') or []:
                    saved['LHB-%08X' % _station_id(base['serial'])] = base
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            saved = {}
        self.stations = {}
        for station, channel in zip(stations, channels):
            base = saved.get(station['name']) or {}
            cal = base.get('calibration')
            model = MODEL_FOR_HARDWARE.get(base.get('hardwareVersion'))
            if (channel and model and isinstance(cal, list) and len(cal) == 14
                    and all(isinstance(v, (int, float)) and math.isfinite(v) for v in cal)):
                self.stations[channel] = dict(pos=np.asarray(station['pos'], float), R=np.asarray(station['R'], float),
                                              model=model, cal=cal)


def _wrap(turns):
    return (turns + .5) % 1. - .5


def _predicted(geometry, device, station, bins, sensors):
    """Both plane phases for each sample from the replayed pose of its bin and the sensor's own position.
    Returns the phases (NaN without a fresh pose, a known sensor or a solution), the sensor in the station's
    frame, and which samples had a fresh pose and a known sensor."""
    i = geometry.devices[device]
    count = len(geometry.kind)
    at = np.clip(bins, 0, max(count - 1, 0))
    point = geometry.sensors[device][np.clip(sensors, 0, 31)]
    posed = (bins >= 0) & (bins < count) & (sensors >= 0) & (sensors < 32) & np.isfinite(point).all(1)
    if count:
        posed &= geometry.kind[at, i] == 1
        turn = quat_to_matrix(geometry.quat[at, i])
        world = geometry.pos[at, i] + np.einsum('nij,nj->ni', turn, np.nan_to_num(point))
    else:
        world = np.zeros((len(bins), 3))
    local = (world - station['pos']) @ station['R']
    phases = plane_phases(station['model'], station['cal'], local)
    phases[~posed] = np.nan
    return phases, local, posed


def _judge(samples, geometry, device, station):
    """Compare kept samples with the predicted planes. A sample is judged when it has a fresh pose, the
    model has a solution there and the prediction holds still across the neighbouring poses."""
    bins, sensors = np.asarray(samples.bin, np.int64), np.asarray(samples.sensor, np.int64)
    first, second = np.sort(np.array([samples.first, samples.second], float), axis=0)  # either can be reported first
    phases, local, posed = _predicted(geometry, device, station, bins, sensors)
    gap = (phases[:, 1] - phases[:, 0]) % 1.
    steady = np.isfinite(gap)
    for step in (-1, 1):
        near = _predicted(geometry, device, station, bins + step, sensors)[0]
        with np.errstate(invalid='ignore'):
            steady &= ~(np.abs(_wrap(near - phases)).max(1) > STEADY)  # no neighbouring pose: nothing to compare
    with np.errstate(invalid='ignore'):
        first_off = np.abs(_wrap(first[:, None] - phases))
        second_off = np.abs(_wrap(second[:, None] - phases))
        gap_off = np.abs(second - first - gap)
    return dict(posed=posed, solved=np.isfinite(gap), steady=steady, gap=gap, gap_off=gap_off,
                first_off=first_off, second_off=second_off, local=local)


def _map_check(samples, geometry, device, station):
    """Healthy light as a check of the room map: a sensor lit once in each half must show the predicted
    planes. 'fits', 'does not fit', or 'not checked' with too few such samples."""
    j = _judge(samples, geometry, device, station)
    use = j['steady']
    if use.sum() < MIN_PAIRS:
        return 'not checked'
    middle = [float(np.median(x[use])) for x in (j['gap_off'], j['first_off'][:, 0], j['second_off'][:, 1])]
    return 'fits' if middle[0] <= GAP_TOLERANCE and max(middle[1:]) <= HIT_TOLERANCE else 'does not fit'


def predict(phases, device, channel, geometry):
    """Ask the replayed pose whether the timed pairs are the station's two planes.

    result is 'plane_split' when the pairs sit where the room map, the station's calibration and the
    device's replayed position put both planes; 'not_other_plane' when the first hit is on a plane and the
    repeat is nowhere near the other one; None with a reason when the pose cannot tell. A wrong room map
    or pose leaves result None: it can fail to confirm, not confirm wrongly."""
    out = dict(result=None, reason=None, kept=len(phases.timed.bin), posed=0, judged=0, planes_pct=None,
               other_pct=None, map_check='not checked', elevation_deg=None, azimuth_deg=None,
               predicted_gap_turns=None, predicted_gap_ms=None, station_tilt_deg=None, station_roll_deg=None,
               station_upright=None)
    station = geometry.stations.get(channel)
    if station is None or device not in geometry.devices:
        out['reason'] = 'no_station' if station is None else 'no_sensors'
        return out
    j = _judge(phases.timed, geometry, device, station)
    with np.errstate(invalid='ignore'):
        in_range = (j['gap'] >= MIN_PREDICTED_GAP) & (j['gap'] <= MAX_PREDICTED_GAP)
    use = j['steady'] & in_range
    out.update(posed=int(j['posed'].sum()), judged=int(use.sum()))
    if out['judged'] < MIN_PAIRS:
        steep = int((j['posed'] & ~in_range).sum())
        moving = int((j['solved'] & ~j['steady']).sum())
        placed = np.isfinite(geometry.sensors[device][np.clip(phases.timed.sensor, 0, 31)]).all(1).sum()
        out['reason'] = ('no_sensors' if placed < MIN_PAIRS else 'no_pose' if out['posed'] < MIN_PAIRS
                         else 'too_steep' if steep >= moving else 'moving')
        return out
    planes = ((j['gap_off'] <= GAP_TOLERANCE) & (j['first_off'][:, 0] <= HIT_TOLERANCE)
              & (j['second_off'][:, 1] <= HIT_TOLERANCE))[use]
    close = (np.abs(np.asarray(phases.timed.second, float) - phases.timed.first) < SAME_FLASH_GAP)[use]
    other = ~planes & ~close & ((j['first_off'].min(1) <= HIT_TOLERANCE) & (j['gap_off'] > NOT_PLANE_GAP))[use]
    local = j['local'][use]
    out.update(planes_pct=round(100. * float(planes.mean()), 1), other_pct=round(100. * float(other.mean()), 1),
               map_check=_map_check(phases.across, geometry, device, station),
               elevation_deg=round(float(np.degrees(np.median(np.arctan2(local[:, 1], np.hypot(local[:, 0], local[:, 2]))))), 1),
               azimuth_deg=round(float(np.degrees(np.median(np.arctan2(local[:, 0], -local[:, 2])))), 1),
               predicted_gap_turns=round(float(np.median(j['gap'][use])), 4),
               # How far the station points below level, how far it is turned about its aim, and whether its rotor
               # axis points up (y is up in the room).
               station_tilt_deg=round(math.degrees(math.asin(max(-1., min(1., float(station['R'][1, 2]))))), 1),
               station_roll_deg=round(math.degrees(math.atan2(station['R'][1, 0], station['R'][1, 1])), 1),
               station_upright=bool(station['R'][1, 1] > 0))
    if out['map_check'] == 'does not fit':
        out['reason'] = 'map_misfit'
    elif planes.mean() >= FIT_SHARE:
        out['result'] = 'plane_split'
    elif other.mean() >= FIT_SHARE and out['map_check'] == 'fits':
        out['result'] = 'not_other_plane'
    else:
        out['reason'] = ('map_unchecked' if other.mean() >= FIT_SHARE else 'same_flash' if close.mean() >= FIT_SHARE
                         else 'mixed')
    return out


def peaks(histogram, count=2):
    """Find local maxima, then center each on the original hits across the wrap."""
    h = np.asarray(histogram, float)
    scores = np.roll(h, 1) + h + np.roll(h, -1)
    candidates = np.flatnonzero((scores > 0) & (scores >= np.roll(scores, 1)) &
                                (scores >= np.roll(scores, -1)))
    offsets = np.arange(-CENTROID_RADIUS, CENTROID_RADIUS + 1)
    found = []
    for i in sorted(candidates, key=lambda i: (-scores[i], -h[i])):
        # Average unwrapped offsets so bins 99 and 0 meet at the sync word.
        offset = np.average(offsets, weights=h[(i + offsets) % BINS])
        center = float((i + .5 + offset) % BINS)
        if all(min(abs(center - j), BINS - abs(center - j)) >= PEAK_SEPARATION for j in found):
            found.append(center)
            if len(found) == count:
                break
    return sorted(x / BINS for x in found)


def classify(sweeps, rate, gap, period_s, pair_lobes, lobes):
    if sweeps < MIN_SWEEPS:
        return None, None
    if not gap:
        return None, None
    if rate < DOUBLED_FLAG:
        return 'no_finding', 'no_finding'
    # Pairing already selects hits in a common half. Check the physical time
    # gap independently, then match the two peaks to different all-hit lobes.
    first, second = sorted(pair_lobes)
    # Subtracting large timestamps can move an exact endpoint just outside
    # the range. Round well below the resolution of one 48 MHz clock tick.
    turns = round(gap[1] / (1000 * period_s), 9)
    if (gap[2] - gap[0] >= TIGHT_SPREAD_MS or not MIN_GAP_TURNS <= turns <= MAX_GAP_TURNS
            or abs(second - first - turns) > LOBE_TOLERANCE or (first < .5) != (second < .5)):
        return 'spread_doubles', 'spread_doubles'
    aligned = len(lobes) == 2 and all((x < .5) == (peak < .5) and abs(x - peak) <= LOBE_TOLERANCE
                                      for x, peak in zip((first, second), lobes))
    return 'tight_pairs', 'plane_split' if aligned else 'spread_doubles'


def one_plane_per_half(hits, lobes):
    """Whether the light shows both planes where they belong: plenty of it in each half turn, or some of it with one
    peak in each."""
    halves = sum(hits[:BINS // 2]), sum(hits[BINS // 2:])
    weaker = min(halves) / max(sum(halves), 1)
    return weaker >= EVEN_HALF or weaker >= CLEAN_HALF and len(lobes) == 2 and lobes[0] < .5 <= lobes[1]


def no_repeats(sweeps, doubled, hits, lobes):
    """Clean light leaves too few timed pairs for a timing verdict, but the missing repeats are the evidence. Only
    with both planes in sight: a plane that is never seen, or that reaches other sensors, leaves no repeats either."""
    return sweeps >= MIN_CLEAN_SWEEPS and doubled <= CLEAN_SHARE * sweeps and one_plane_per_half(hits, lobes)


def plane_not_seen(verdict, sweeps, hits, lobes):
    """Whether few repeats say nothing about this pair although the timing check has a result: with plenty of light
    and no sign of both planes in it, the missing repeats can come from a plane that is not seen or that reaches
    other sensors."""
    return verdict == 'no_finding' and sweeps >= MIN_CLEAN_SWEEPS and not one_plane_per_half(hits, lobes)


def part_time(light, device, channel, geometry):
    """Minutes with frequent repeats in a recording that has few of them overall, or None. The same rule for a
    minute as the Timeline's split activity: enough sweeps, and the flagged share of them doubled. With geometry,
    position says what the check against the predicted planes finds on the repeats of those minutes."""
    minutes = {}
    for second, counts in light.bins.items():
        total = minutes.setdefault(second // 60, [0, 0])
        total[0] += counts[1]
        total[1] += counts[7]
    judged = {m: 100. * doubled / sweeps for m, (sweeps, doubled) in minutes.items() if sweeps >= MIN_SWEEPS}
    busy = {m: rate for m, rate in judged.items() if rate >= DOUBLED_FLAG}
    if not busy:
        return None
    worst = max(busy, key=lambda m: (busy[m], -m))
    position = None
    if geometry is not None:
        timed = light.phases.timed
        keep = np.isin(np.asarray(timed.bin, np.int64) // 600, list(busy))  # 0.1 s bins, 600 to the minute
        there = SimpleNamespace(**{name: np.asarray(getattr(timed, name))[keep]
                                   for name in ('bin', 'sensor', 'first', 'second')})
        position = predict(SimpleNamespace(timed=there, across=light.phases.across), device, channel, geometry)['result']
    return dict(minutes=len(busy), judged_minutes=len(judged), worst_minute=worst, worst_pct=busy[worst], position=position)


def summarize(channels, names, geometry=None):
    """One row per device and station. With geometry, a flagged pair that the timing rule leaves open is
    also checked against the planes predicted from the replayed pose; a verdict the timing rule reached
    is never changed by it."""
    rows = []
    for (device, channel), light in sorted(channels.items()):
        light.flush(None)
        _, sweeps, sensors, _, _, _, _, doubled, repeats = map(sum, zip(*light.bins.values()))
        if not sweeps:
            continue
        p = light.phases
        rate = 100. * doubled / sweeps
        lobes = peaks(p.all_hits)
        margins = [abs(x - .5) for x in lobes]
        pair_lobes = peaks(p.first_hits, 1) + peaks(p.second_hits, 1)
        gap = np.percentile(p.gaps, [10, 50, 90]).tolist() if len(p.gaps) >= MIN_PAIRS else None
        pair_verdict, verdict = classify(sweeps, rate, gap, light.nominal, pair_lobes, lobes)
        if plane_not_seen(verdict, sweeps, p.all_hits, lobes):
            pair_verdict = verdict = None
        some_minutes = part_time(light, device, channel + 1, geometry) if verdict in (None, 'no_finding') else None
        if verdict is None and no_repeats(sweeps, doubled, p.all_hits, lobes) and not some_minutes:
            pair_verdict, verdict = 'no_repeats', 'no_finding'
        predicted = None
        if geometry is not None and verdict in ('spread_doubles', 'plane_split'):
            predicted = predict(p, device, channel + 1, geometry)
            if predicted['predicted_gap_turns'] is not None:
                predicted['predicted_gap_ms'] = round(1000 * light.nominal * predicted['predicted_gap_turns'], 2)
            if verdict == 'spread_doubles' and predicted['result']:
                verdict = predicted['result']
                pair_verdict = 'predicted_pairs' if verdict == 'plane_split' else verdict
        # Sensor counts are distinct per sweep. For raw words count the first
        # and every repeat on a doubled sensor, including triples.
        hits = sum(p.all_hits)
        rows.append(dict(device=device, base=names.get(channel + 1), channel=channel + 1,
                         sweeps=sweeps, doubled_sweeps=doubled, doubled_sweeps_pct=rate,
                         sensors=sensors, doubled_sensors=repeats, doubled_sensors_pct=100. * repeats / sensors,
                         hits=hits, doubled_hits_pct=100. * (repeats + len(p.gaps)) / hits,
                         phase=dict(all=p.all_hits, first=p.first_hits, second=p.second_hits),
                         lobes=lobes, margins=margins, pair_lobes=pair_lobes, pairs=len(p.gaps),
                         gap_ms=gap, pair_verdict=pair_verdict, verdict=verdict,
                         near_half=any(m < NEAR_HALF for m in margins), predicted=predicted, part_time=some_minutes))
    return rows


def base_name(row):
    return row['base'] or f"Base station {row['channel']}"


# Why the check against the predicted planes left a result open.
REASONS = {
    'no_station': 'the room map holds no calibration for this station that the check can use',
    'no_sensors': 'the recording does not say where the sensors of this device are',
    'no_pose': 'too few of the repeats came while the device had a tracked position',
    'too_steep': 'the device was so far above or below this station that its two planes arrive too close together '
                 'to tell apart',
    'moving': 'the device moved too fast for its tracked positions to be compared with the light',
    'map_misfit': "the room map does not match this station's ordinary light",
    'map_unchecked': 'the repeats are away from the other plane, but there was too little ordinary light to check '
                     'the room map',
    'same_flash': 'the repeats follow the first reading so closely that they can be one flash reported twice',
    'mixed': 'the repeats neither clearly fit the two laser planes nor clearly miss them',
}
# Why a pair with plenty of light has no result, and what to do next.
UNDECIDED = {
    'few_repeats': ('Too many sweeps were doubled to call it clean, and too few to tell why.',
                    f'Record the same movement again for longer. The timing check needs {MIN_PAIRS} repeats to judge them.'),
    'one_half': ('There are few repeats, but the light does not clearly show one laser plane in each half of the turn. '
                 'One plane may not reach the device, or both may arrive in the same half.',
                 'Turn the device slowly in clear view of this station and record again. If it stays like this, compare '
                 'another device in the same place.'),
    'older_report': ('There are next to no repeats, but the version of Walkthrough that made this report gave no result '
                     'for that.', 'Analyze the recording again with this version of Walkthrough.'),
}
SPLIT_NEXT = 'Repeat at a different angle. If tracking also stops without a split, a split is not needed for that.'
OTHER_NEXT = ('Look for a mirror, a window or a glossy surface that this station and the device can both see. Cover it '
              'and record again. This points to a reflection but does not prove one, and it says nothing against '
              'the station.')


def position_checked(row):
    """The check's numbers for this row, when the replayed position could judge its repeats."""
    seen = row.get('predicted') or {}
    return seen if seen.get('planes_pct') is not None and seen.get('elevation_deg') is not None else None


def on_its_side(seen):
    """Up and down in the view of a station that neither stands nor hangs upright are not up and down in the room."""
    return 15 < abs(seen.get('station_roll_deg') or 0) < 165


def seen_from_station(seen):
    """Where the station saw the device, from its own aim: '44 degrees below its aim and 38 degrees to the side'."""
    if on_its_side(seen):
        away = math.acos(math.cos(math.radians(seen['elevation_deg'])) * math.cos(math.radians(seen['azimuth_deg'])))
        return f'{math.degrees(away):.0f} degrees away from its aim'
    below = (seen['elevation_deg'] < 0) == bool(seen.get('station_upright'))
    return (f"{abs(seen['elevation_deg']):.0f} degrees {'below' if below else 'above'} its aim and "
            f"{abs(seen['azimuth_deg']):.0f} degrees to the side")


def split_text(row):
    """What the position check saw on a split it confirmed, or None for a split the timing rule found."""
    seen = position_checked(row)
    if not seen or row.get('pair_verdict') != 'predicted_pairs':
        return None
    return (f"{seen['planes_pct']:.0f}% of the {seen['judged']:,} repeats with a tracked position arrive where the room "
            f"map puts this station's two laser planes, both in one half turn. The station saw the device "
            f"{seen_from_station(seen)}.")


def other_text(row):
    """What the position check saw on a repeat that is not the other plane."""
    seen = position_checked(row)
    if not seen:
        return None
    gap, away = row.get('gap_ms'), seen.get('predicted_gap_ms')
    return (f"On {seen['other_pct']:.0f}% of the {seen['judged']:,} repeats with a tracked position, the first reading "
            f"sits on one of this station's laser planes, but the second does not fit the other one. "
            + (f'It comes about {gap[1]:.1f} ms after the first, and the two planes are about {away:.1f} ms apart there. '
               if gap and away else '')
            + "This station's ordinary light matches the room map, so the positions look right.")


def split_advice(row):
    """What to change when the position check shows why a split happens, or None."""
    seen = position_checked(row)
    if not seen or row.get('verdict') != 'plane_split' or seen['planes_pct'] < 100 * FIT_SHARE or on_its_side(seen):
        return None
    if seen.get('station_upright') and seen['elevation_deg'] <= -30 and abs(seen.get('station_tilt_deg') or 0) <= 10:
        return (f"This station sits nearly level and saw the device {abs(seen['elevation_deg']):.0f} degrees below its "
                'aim. Tilt it down towards the middle of the play area, or mount it higher and tilt it down. '
                'Then record again.')
    if abs(seen['azimuth_deg']) >= 45:
        return (f"The device was {abs(seen['azimuth_deg']):.0f} degrees to the side of where this station points. "
                'Turn the station so the play area is nearer the middle of its view. Then record again.')
    return None


def open_reason(row):
    """Why frequent repeats stayed inconclusive although a room map was at hand, or None."""
    seen = row.get('predicted') or {}
    return REASONS.get(seen.get('reason')) if row.get('verdict') == 'spread_doubles' else None


def clean_text(sweeps, doubled, where=''):
    seen = 'No doubled sweeps' if not doubled else f"Only {doubled:,} doubled {'sweep' if doubled == 1 else 'sweeps'}"
    return f'{seen} in {sweeps:,} sweeps{where}: no sign of a plane problem.'


def undecided(row):
    """Why a pair with plenty of light has no result (a key of UNDECIDED). None with a result or too little light."""
    if row.get('verdict') or part_time_text(row) or (row.get('sweeps') or 0) < MIN_CLEAN_SWEEPS:
        return None
    if not one_plane_per_half(row['phase']['all'], row['lobes']):
        return 'one_half'  # first: a longer recording of the same light would not settle it
    return 'few_repeats' if row['doubled_sweeps'] > CLEAN_SHARE * row['sweeps'] else 'older_report'


def part_time_text(row):
    """What the minutes with frequent repeats showed, for a pair with few repeats over the whole recording."""
    seen = row.get('part_time')
    if not seen or row.get('verdict') not in ('no_finding', None) or row['doubled_sweeps_pct'] >= DOUBLED_FLAG:
        return None
    start = recording_time(60 * seen['worst_minute'])
    span = 'while worn' if row.get('worn_only') else 'over the whole recording'
    text = (f"Few sweeps were doubled {span}, but {seen['minutes']} of {seen['judged_minutes']} minutes "
            f"had {DOUBLED_FLAG:g}% or more: {seen['worst_pct']:.0f}% in the minute from {start}. ")
    return text + {
        'plane_split': "The repeats there arrive where the room map puts this station's two laser planes, so this looks "
                       'like a plane split for part of the time.',
        'not_other_plane': "The repeats there do not fit the station's other laser plane.",
    }.get(seen.get('position'), 'That can be a plane split for part of the time.')


def part_time_next(row):
    return (f"Look in the Timeline at what the device did in the minute from {recording_time(60 * row['part_time']['worst_minute'])}, "
            'then record a short capture of only that. A short capture can show whether it is a split.')


def strip(phase):
    bars = []
    for row, (field, color) in enumerate((('all', 'loss'), ('first', 'lit'), ('second', 'hot'))):
        counts = phase[field]
        peak = max(counts) or 1
        y = 19 + row * 21
        for i, n in enumerate(counts):
            if n:
                height = max(1, round(18 * n / peak))
                bars.append(f'<rect x="{3*i}" y="{y-height}" width="3" height="{height}" class="{color}">'
                            f'<title>{field} at {(i+.5)/BINS:.3f} turn: {n:,}</title></rect>')
    return ('<svg role="img" aria-label="Phase by hit type, half turn marked" viewBox="0 0 300 64" '
            'style="width:100%;max-width:360px;background:var(--bg)">' + ''.join(bars) +
            '<path d="M150 0v64" stroke="currentColor" stroke-dasharray="3 2"/></svg>')


def render(data):
    if not data['pairs']:
        return f'<p>We can’t tell from this recording. No raw Lighthouse 2.0 sweeps available for this session. {LH2_REQUIRED}</p>'
    judged = [(i, p) for i, p in enumerate(data['pairs']) if not p.get('includes_unworn')]
    rows = [p for _, p in judged]
    mixed = any(p.get('includes_unworn') and not p.get('no_worn_light') for p in data['pairs'])
    note = f'<p>{MIXED_WEAR}</p>' if mixed else ''
    if not rows:
        return note or f'<p>{NO_WORN}</p>'
    if data.get('worn_only'):
        note += f'<p>{WORN_ONLY}</p>'
    split = sum(row['verdict'] == 'plane_split' for row in rows)
    clear = sum(row['verdict'] == 'no_finding' and not part_time_text(row) for row in rows)
    other = sum(row['verdict'] == 'not_other_plane' for row in rows)
    some = sum(part_time_text(row) is not None for row in rows)
    others = f"{other} had a repeat that is not the station's other laser plane. " if other else ''
    parts = [f'<h2>Laser timing</h2><p>Of {len(rows)} device and station pairs, {split} showed a pattern '
             f'consistent with two laser planes arriving in one half turn. {others}{clear} had few or no repeated readings. '
             + (f'{some} had frequent repeats in only some minutes. ' if some else '') +
             f'For {len(rows) - split - clear - other - some}, the result was inconclusive.</p>', note,
             '<details><summary>Expert &middot; Reading the timing plots</summary>',
             f'<p>A sweep is a half turn with light. A doubled sweep has at least one sensor hit twice. '
             f'The timing check needs {MIN_SWEEPS} sweeps and {MIN_PAIRS} timed pairs. '
             f'Below {DOUBLED_FLAG:g}% doubled sweeps there is no flag. Short episodes can still occur. '
             f'With at least {MIN_CLEAN_SWEEPS:,} sweeps, at most {CLEAN_SHARE:.1%} of them doubled and both planes in '
             f'sight, no timed pairs are needed: the missing repeats show it. Both planes are in sight with '
             f'{EVEN_HALF:.0%} of the hits or more in each half turn, or with {CLEAN_HALF:.0%} and one of the two '
             f'highest peaks in each. From {MIN_CLEAN_SWEEPS:,} sweeps on, a pair without that and without a flag stays '
             'inconclusive. '
             'A sensor that only one plane reaches cannot show a repeat.</p>',
             '<p>Each strip spans one turn from the beam word. The dashed line marks half a turn. '
             'From top to bottom, the rows show all hits, first hits and repeat hits. '
             'Each row scales to its own peak. Hover for counts.</p>',
             '<p>A plane split requires a tight gap near a third of a turn and two matching peaks in one half. '
             'Spread doubles are inconclusive, including short repeats and single peaks. '
             'Neither result identifies a reflection.</p>'
             f'<p>When that leaves frequent repeats open and the replay used a room map with this station\'s '
             f'calibration, each repeat is compared with where the two planes should cross that sensor at the '
             f'device\'s replayed position. It is a plane split when {FIT_SHARE:.0%} of at least {MIN_PAIRS} such '
             f'repeats have their gap within {GAP_TOLERANCE:g} turn of the predicted one and both readings within '
             f'{HIT_TOLERANCE:g} turn of their planes. It is not the other plane when the first reading is on a '
             f'plane and the gap is more than {NOT_PLANE_GAP:g} turn off, and ordinary light agrees with the room '
             f'map. Planes predicted closer than {MIN_PREDICTED_GAP:g} turn are too close to tell apart. '
             'A split found by the timing alone is never changed by this.</p></details>']

    def positions(points):
        return ' / '.join(fmt(x, 3) for x in points) or '-'

    for i, r in sorted(judged, key=lambda item: -item[1]['doubled_sweeps_pct']):
        label = (r['verdict'] or 'Not enough data').replace('_', ' ')
        if not r['verdict']:
            label += f' (need {MIN_SWEEPS} sweeps and {MIN_PAIRS} timed pairs)'
        if undecided(r):
            label = 'inconclusive'
        if r['verdict'] == 'not_other_plane':
            label = 'repeat that is not the other laser plane'
        if part_time_text(r):
            label = f"few repeats overall | frequent in {r['part_time']['minutes']} of {r['part_time']['judged_minutes']} minutes"
        if r['pair_verdict'] == 'no_repeats':
            label = 'no sign of a plane problem'
        if r['pair_verdict'] == 'predicted_pairs':
            label += ' | confirmed from the replayed position'
        if r['pair_verdict'] == 'tight_pairs' and r['verdict'] == 'spread_doubles':
            label += ' | tight pairs, all-hit peaks disagree'
        if r['near_half']:
            label += ' | near half'
        # What was seen, how sure and what to do, for the results the position check adds.
        if r['verdict'] == 'not_other_plane':
            note = f'{other_text(r) or ""} {OTHER_NEXT}'
        elif r['verdict'] == 'plane_split' and (split_text(r) or split_advice(r)):
            note = ' '.join(filter(None, (
                split_text(r), split_text(r) and 'The room map, the station\'s calibration and the replayed '
                'position all have to agree for that, so a wrong room map is very unlikely to cause it.',
                split_advice(r) or SPLIT_NEXT)))
        elif r['pair_verdict'] == 'no_repeats':
            note = clean_text(r['sweeps'], r['doubled_sweeps'])
        elif part_time_text(r):
            note = f'{part_time_text(r)} {part_time_next(r)}'
        elif undecided(r):
            note = ' '.join(UNDECIDED[undecided(r)])
        elif not r['verdict']:
            note = f'Light from both planes without repeats counts as a good sign from {MIN_CLEAN_SWEEPS:,} sweeps on.'
        elif open_reason(r):
            note = f'The replayed position did not settle this: {open_reason(r)}.'
        else:
            note = ''
        gap = ' / '.join(fmt(x) for x in r['gap_ms']) if r['gap_ms'] else 'Too few pairs'
        station = station_name(base_name(r))
        if station.startswith('LHB-'):
            station = f'Base station {r["channel"]} ({station})'
        parts.append(f'<details><summary id="plane-{i}">{escape(r["device"])} &middot; {escape(station)} '
                     f'&middot; {escape(label)}</summary>'
                     f'<p><strong>{label}</strong> &middot; {r["sweeps"]:,} sweeps &middot; '
                     f'{r["pairs"]:,} timed pairs &middot; '
                     f'{r["doubled_sweeps_pct"]:.1f}% doubled sweeps &middot; '
                     f'{r["doubled_sensors_pct"]:.1f}% repeated sensors &middot; '
                     f'{r["doubled_hits_pct"]:.1f}% of hits on repeated sensors</p>'
                     + (f'<p>{escape(note.strip())}</p>' if note else ''))
        parts.append(strip(r['phase']))
        parts.append(table(['Lobes (turns)', 'Distance to half', 'First / repeat', 'Gap p10 / median / p90 (ms)'],
                           [[positions(r['lobes']), positions(r['margins']), positions(r['pair_lobes']), gap]]))
        parts.append('</details>')
    return ''.join(parts)


def _selected(f, section, field):
    """Use the recount only for the exact rest intervals it covered. Confirming a placement can change them."""
    from . import wear

    rows = json.loads(str(f[field])) if field in f else []
    if not section:
        return rows, False
    saved = json.loads(str(f['worn_light'])) if 'worn_light' in f else {}
    counted = {d for d, off in saved.get('off', {}).items() if off and
               [tuple(span) for span in off] == wear.spans(section, d)}
    if field == 'split_counts':
        return ([r for r in rows if not wear.spans(section, r['device'])] +
                [r for r in saved.get(field, []) if r['device'] in counted]), False
    by_pair = {(r['device'], r['channel']): r for r in saved.get(field, []) if r['device'] in counted}
    filtered = False
    for i, row in enumerate(rows):
        device = row['device']
        off = wear.spans(section, device)
        if not off:
            continue
        if device in counted or any(when == wear.WHOLE for _, _, when in off):
            filtered = True
            if worn := by_pair.get((device, row['channel'])):
                rows[i] = dict(worn, worn_only=True)
                continue
            row['no_worn_light'] = True
        # Keep the original channel for other pages that need to know the station was heard.
        row.update(includes_unworn=True, verdict=None, pair_verdict=None, predicted=None, part_time=None)
    return rows, filtered


def split_counts(cache, section):
    """The Timeline must use the same confirmed splits as Laser timing."""
    with np.load(cache, allow_pickle=False) as f:
        return _selected(f, section, 'split_counts')[0]


def run(cache, out, recording, info=None, *, section=None):
    with np.load(cache, allow_pickle=False) as f:
        pairs, worn = _selected(f, section, 'light_planes')
    # A cache from an older version can hold verdicts below today's evidence limits. Withhold them, and
    # tell clean light from too little light, as summarize() does now.
    for p in pairs:
        if p.get('includes_unworn'):
            continue
        if (p.get('pairs') or 0) < MIN_PAIRS:
            p['gap_ms'] = None
        if (p.get('sweeps') or 0) < MIN_SWEEPS or not p.get('gap_ms'):
            p['verdict'] = p['pair_verdict'] = None
            if (no_repeats(p.get('sweeps') or 0, p.get('doubled_sweeps', math.inf), p['phase']['all'], p['lobes'])
                    and not p.get('part_time')):
                p['pair_verdict'], p['verdict'] = 'no_repeats', 'no_finding'
        elif plane_not_seen(p['verdict'], p['sweeps'], p['phase']['all'], p['lobes']):
            p['verdict'] = p['pair_verdict'] = None
    # A channel received by the decoder may be absent from the solved room.
    if info and any(not p['base'] for p in pairs):
        with open_text(info) as stream:
            names = {int(ch): name.upper() for name, ch in
                     re.findall(r'(LHB-[0-9A-F]+) channel (\d+)', stream.read(), re.I)}
        for p in pairs:
            p['base'] = p['base'] or names.get(p['channel'])
    data = dict(recording=recording, pairs=pairs)
    if worn:
        data['worn_only'] = True
    return write_report(out, 'light_planes', TITLE, data, render(data))
