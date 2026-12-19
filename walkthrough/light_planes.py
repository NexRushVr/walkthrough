"""LH2 phase and repeat-hit diagnostics from the recording's raw beam clock."""
from array import array
from html import escape
import json
import re

import numpy as np

from .replay import open_text
from .report import fmt, table, write_report

TITLE = 'Laser planes'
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
NEAR_HALF = 0.05     # turns
TIGHT_SPREAD_MS = 1.0  # p90 minus p10


class Phases:
    """Keep the first hit for each sensor in a half turn, including late arrivals."""

    def __init__(self):
        self.all_hits = [0] * BINS
        self.first_hits = [0] * BINS
        self.second_hits = [0] * BINS
        self.gaps = array('d')
        self.first = {}

    def hit(self, key, sensor, t, fraction, rev):
        i = min(int(fraction * BINS), BINS - 1)
        self.all_hits[i] += 1
        k = (*key, sensor)
        if k in self.first:
            start, j = self.first[k]
            self.first_hits[j] += 1
            self.second_hits[i] += 1
            self.gaps.append(abs(t - start) * 1000.)
        else:
            self.first[k] = t, i
            if len(self.first) > 100000:
                self.first = {k: v for k, v in self.first.items() if k[0] >= rev - 4}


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


def summarize(channels, names):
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
                         near_half=any(m < NEAR_HALF for m in margins)))
    return rows


def base_name(row):
    return row['base'] or f"Channel {row['channel']}"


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
    rows = data['pairs']
    if not rows:
        return f'<p>We can’t tell from this recording. No raw Lighthouse 2.0 sweeps available for this session. {LH2_REQUIRED}</p>'
    split = sum(row['verdict'] == 'plane_split' for row in rows)
    clear = sum(row['verdict'] == 'no_finding' for row in rows)
    parts = [f'<h2>Laser timing</h2><p>Of {len(rows)} device and station pairs, {split} showed a pattern '
             f'consistent with two laser planes arriving in one half turn. {clear} had few repeated readings. '
             f'For {len(rows) - split - clear}, the result was inconclusive.</p>',
             '<details><summary>Expert &middot; Reading the timing plots</summary>',
             f'<p>A sweep is a half turn with light. A doubled sweep has at least one sensor hit twice. '
             f'The timing check needs {MIN_SWEEPS} sweeps and {MIN_PAIRS} timed pairs. '
             f'Below {DOUBLED_FLAG:g}% doubled sweeps there is no flag. Short episodes can still occur.</p>',
             '<p>Each strip spans one turn from the beam word. The dashed line marks half a turn. '
             'From top to bottom, the rows show all hits, first hits and repeat hits. '
             'Each row scales to its own peak. Hover for counts.</p>',
             '<p>A plane split requires a tight gap near a third of a turn and two matching peaks in one half. '
             'Spread doubles are inconclusive, including short repeats and single peaks. '
             'Neither result identifies a reflection.</p></details>']

    def positions(points):
        return ' / '.join(fmt(x, 3) for x in points) or '-'

    for i, r in sorted(enumerate(rows), key=lambda item: -item[1]['doubled_sweeps_pct']):
        label = (r['verdict'] or 'Not enough data').replace('_', ' ')
        if not r['verdict']:
            label += f' (need {MIN_SWEEPS} sweeps and {MIN_PAIRS} timed pairs)'
        if r['pair_verdict'] == 'tight_pairs' and r['verdict'] == 'spread_doubles':
            label += ' | tight pairs, all-hit peaks disagree'
        if r['near_half']:
            label += ' | near half'
        gap = ' / '.join(fmt(x) for x in r['gap_ms']) if r['gap_ms'] else 'Too few pairs'
        station = base_name(r)
        if station.startswith('LHB-'):
            station += f' (channel {r["channel"]})'
        parts.append(f'<details><summary id="plane-{i}">{escape(r["device"])} &middot; {escape(station)} '
                     f'&middot; {escape(label)}</summary>'
                     f'<p><strong>{label}</strong> &middot; {r["sweeps"]:,} sweeps &middot; '
                     f'{r["pairs"]:,} timed pairs &middot; '
                     f'{r["doubled_sweeps_pct"]:.1f}% doubled sweeps &middot; '
                     f'{r["doubled_sensors_pct"]:.1f}% repeated sensors &middot; '
                     f'{r["doubled_hits_pct"]:.1f}% of hits on repeated sensors</p>')
        parts.append(strip(r['phase']))
        parts.append(table(['Lobes (turns)', 'Distance to half', 'First / repeat', 'Gap p10 / median / p90 (ms)'],
                           [[positions(r['lobes']), positions(r['margins']), positions(r['pair_lobes']), gap]]))
        parts.append('</details>')
    return ''.join(parts)


def run(cache, out, recording, info=None):
    with np.load(cache, allow_pickle=False) as f:
        pairs = json.loads(str(f['light_planes'])) if 'light_planes' in f else []
    # A cache from an older version can hold verdicts below today's evidence limits. Withhold them as
    # summarize() does now.
    for p in pairs:
        if (p.get('pairs') or 0) < MIN_PAIRS:
            p['gap_ms'] = None
        if (p.get('sweeps') or 0) < MIN_SWEEPS or not p.get('gap_ms'):
            p['verdict'] = p['pair_verdict'] = None
    # A channel received by the decoder may be absent from the solved room.
    if info and any(not p['base'] for p in pairs):
        with open_text(info) as stream:
            names = {int(ch): name.upper() for name, ch in
                     re.findall(r'(LHB-[0-9A-F]+) channel (\d+)', stream.read(), re.I)}
        for p in pairs:
            p['base'] = p['base'] or names.get(p['channel'])
    data = dict(recording=recording, pairs=pairs)
    return write_report(out, 'light_planes', TITLE, data, render(data))
