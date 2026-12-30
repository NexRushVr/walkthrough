"""Map wireless motion-sample gaps and Doorman radio-exchange loss."""
import argparse
from collections import defaultdict
from datetime import datetime, timedelta
from html import escape
import json
from pathlib import Path
import re
import zlib

import numpy as np

from .body_roles import frame
from . import radio_link
from .gaps import LINK_STOCK, LINK_WIRED, motion_measured
from .report import (angle, deg, fmt, groups, load, lower_priority, map_svg, pct, recording_time, room_stations,
                     station_marker, station_names, table, wrap, write_report)
from .radio_log import DEVICE, LOG_INTERVAL, RESET_DONGLE, dongle_mapping, parse_driver_log, parse_logs
from .recording import inflated
from .replay import interruptible

CELL = .25
SECTORS = 12
RADIO_WINDOW = LOG_INTERVAL.total_seconds()
RADIO_PATCH = 1.
HOST_EPOCH = datetime(2000, 1, 1)
TITLE = 'Missing motion samples and failed radio exchanges'
UNMEASURED = 'We can’t tell from this recording how many motion samples were missing.'


def counts(bins, r, m, length):
    n = np.bincount(bins, weights=r, minlength=length).astype(int)
    g = np.bincount(bins, weights=m, minlength=length).astype(int)
    return [[i, int(x), int(y)] for i, (x, y) in enumerate(zip(n, g))]


def sector_ids(a):
    return np.floor((a % (2*np.pi)) / (2*np.pi/SECTORS) + .5).astype(int) % SECTORS


def sectors(a, r, m):
    return counts(sector_ids(a), r, m, SECTORS)


def solve(xx, xy):
    if np.linalg.eigvalsh(xx)[0] < 1e-4 * np.trace(xx) or np.trace(xx) <= 0:
        return None
    coef = np.linalg.solve(xx, xy)
    return np.arctan2(-coef[1], -coef[0]), float(np.linalg.norm(coef))


def fit_direction(t, p, a, received, missing, *, midpoint):
    """Fit loss = background - amplitude*cos(tracker bearing - receiver bearing).

    midpoint is the middle of the session in seconds. The split check compares the session's two halves.
    """
    if len(t) < 300:
        return {'confidence': 'insufficient', 'reason': 'Fewer than 300 usable pose bins.'}
    # Compare in the same half-metre patch and five-minute window. A patch visited only
    # while facing one way contributes little information about blockage by the player.
    patch = np.column_stack((np.floor(p / .5).astype(int), t.astype(int) // 300))
    _, g = np.unique(patch, axis=0, return_inverse=True)
    exposure = received + missing
    weight = exposure.astype(float)
    exposure_group = np.bincount(g, weights=weight)
    x = np.column_stack((np.cos(a), np.sin(a)))
    y = missing / exposure
    positive = exposure_group[g] >= 500
    for i in range(2):
        x[:, i] -= np.bincount(g, weights=weight*x[:, i])[g] / exposure_group[g]
    y -= np.bincount(g, weights=missing)[g] / exposure_group[g]
    weight *= positive
    coverage = sum(r+m >= 500 for _, r, m in sectors(a, received, missing))
    return fit_residuals(t, x, y, weight, coverage, midpoint)


FLAT_PP = .01  # fitted best-to-worst loss below this many percentage points has no meaningful bearing


def fit_residuals(t, x, y, weight, coverage, midpoint):
    block, blk = np.unique(t.astype(int) // 60, return_inverse=True)
    gram = np.empty((len(block), 2, 2))
    cov = np.empty((len(block), 2))
    for i in range(2):
        cov[:, i] = np.bincount(blk, weights=weight*x[:, i]*y, minlength=len(block))
        for j in range(2):
            gram[:, i, j] = np.bincount(blk, weights=weight*x[:, i]*x[:, j], minlength=len(block))
    fit = solve(gram.sum(axis=0), cov.sum(axis=0))
    if fit is None:
        return {'confidence': 'insufficient', 'reason': 'Too little bearing variation within the same area and time.'}
    bearing, amplitude = fit
    if 200 * amplitude < FLAT_PP:
        return {'confidence': 'insufficient', 'reason': 'Loss did not change with bearing.'}
    informative = np.trace(gram, axis1=1, axis2=2) > .001
    available = len(gram[informative])
    # Session halves, not halves of the observed data, split at the exact midpoint rather than by minute
    # block: data from one half alone must not check itself. Minute blocks stay for the bootstrap.
    first = t < midpoint
    halves = []
    for keep in (first, ~first):
        part = weight[keep][:, None] * x[keep]
        halves.append(solve(part.T @ x[keep], part.T @ y[keep]))
    half_deg = [deg(h[0]) if h is not None else None for h in halves]
    split_error = abs(float(np.degrees(wrap(halves[0][0] - halves[1][0])))) if all(h is not None for h in halves) else None
    rng = np.random.default_rng(316)
    boot = []
    boot_gram, boot_cov = gram[informative], cov[informative]
    if available >= 4:
        for k in rng.integers(0, available, size=(200, available)):
            f = solve(boot_gram[k].sum(axis=0), boot_cov[k].sum(axis=0))
            if f is not None:
                boot.append(f[0])
    errors = np.degrees(wrap(np.asarray(boot) - bearing))
    uncertainty = round(float(np.quantile(abs(errors), .9)), 1) if len(errors) >= 100 else None
    best_worst = 200 * amplitude
    support = (available >= 8 and coverage >= 6 and split_error is not None and uncertainty is not None)
    if support and split_error <= 45 and uncertainty <= 35 and best_worst >= .5:
        confidence = 'moderate'
    elif support and split_error <= 90 and uncertainty <= 65 and best_worst >= .25:
        confidence = 'low'
    else:
        confidence = 'weak'
    return {'confidence': confidence, 'bearing_deg': deg(bearing), 'opposite_deg': deg(bearing + np.pi),
            'fitted_best_to_worst_pp': round(best_worst, 3),
            'split_bearings_deg': half_deg, 'split_difference_deg': round(split_error, 1) if split_error is not None else None,
            'bootstrap_90_abs_deg': uncertainty, 'informative_minutes': available, 'covered_sectors': coverage,
            'usable_bins': int(len(t))}


def recorded_receivers(path, incomplete=None):
    """Receiver links and radio reports from the driver log beside a recording.

    The log is optional, and a crash that cuts a recording off cuts or damages its log too. A log that stops
    early or is damaged never fails the report: its rows up to there are used, and incomplete() is called."""
    links = defaultdict(set)
    slots = defaultdict(list)
    if not path:
        return {}, {}
    stock = re.compile(r'(LHR-[A-F0-9]{8}): connected to receiver (\S+)')
    changes = defaultdict(list)

    def driver_lines(stream):
        # The sidecar and pose cache share a monotonic host clock. Adapt it to the
        # telemetry parser's timestamp syntax without assigning a wall-clock time.
        lines = interruptible(stream)
        while True:
            try:
                line = next(lines, None)
                if line is None or stream.raw.cut is not None and not line.endswith(b'\n'):
                    break  # a cut-off recording's sidecar is cut off too, inside its last line
                if b'"event"' not in line:
                    continue
                row = json.loads(line)
                event, at = row['event'], row['t']
                stamp = HOST_EPOCH + timedelta(seconds=at)
                text = f'{stamp.isoformat(sep=" ", timespec="microseconds")} [INFO] {event}'
                found = stock.match(event), DEVICE.fullmatch(event), RESET_DONGLE.fullmatch(event)
            except (OSError, EOFError, zlib.error, ValueError, LookupError, TypeError, AttributeError, OverflowError,
                    RecursionError):
                damaged.append(True)  # not gzip any more, or not a row of the log: the rows before it stand
                break
            if match := found[0]:
                links[match[1]].add(match[2])
            if match := found[1]:
                device, action, receiver, number = match.groups()
                link = f'{receiver.upper()} slot {int(number)}'
                changes[link].append(at)
                if action.lower() == 'connected on':
                    links[device.upper()].add(link)
            elif match := found[2]:
                changes[match[1].upper()].append(at)
            yield text

    damaged = []
    with open(path, 'rb') as file, inflated(file, least=0) as stream:
        logs = parse_logs(driver_lines(stream))
        # An empty log, or one that is all unwritten space, stopped before its first row.
        if incomplete is not None and (damaged or stream.raw.cut is not None or not stream.raw.sent):
            incomplete()
    for report in logs.links:
        end = (report.timestamp - HOST_EPOCH).total_seconds()
        for sample in report.slots:
            name = f'{report.dongle} slot {sample.slot}'
            if not 0 <= sample.loss <= 100:
                continue
            if any(end - RADIO_WINDOW < at <= end for key in (name, report.dongle) for at in changes.get(key, ())):
                continue
            if sample.tracker is None and any(at <= end for at in changes.get(name, ())):
                continue
            slots[name].append((end, sample))
    slots = {name: sorted(rows, key=lambda row: row[0]) for name, rows in slots.items()}
    return {d: sorted(v) for d, v in links.items()}, slots


def match_slot_curves(info, meta, received, missing, diagnostics):
    """Compare 30-second RF diagnostics with motion-gap rates on the recorded slot."""
    slot_ids = {s for link, _, s in meta['endpoints'] if link == 'doorman'}
    cumul = None
    results = {}
    for name, rows in diagnostics.items():
        if int(name.rsplit(' ', 1)[1]) not in slot_ids:
            continue
        # Scan the full recording once, only if the device has matching diagnostics.
        if cumul is None:
            cumul = [np.r_[0, np.cumsum(v, dtype=np.int64)] for v in (received, missing)]
        when = np.array([end for end, _ in rows])
        rf = np.array([sample.loss for _, sample in rows])
        end = (when - info['capture_start']) / info['bin_s']
        hi = np.clip(end.astype(int), 0, len(missing))
        lo = np.clip((end - RADIO_WINDOW / info['bin_s']).astype(int), 0, len(missing))
        r, m = (a[hi] - a[lo] for a in cumul)
        ok = (hi - lo >= 290) & ((r + m) >= 1000)
        if ok.sum() < 20:
            continue
        x, y = rf[ok], m[ok] / (r[ok] + m[ok])
        corr = np.corrcoef(x, y)[0, 1] if x.std() > 0 and y.std() > 0 else 0.
        results[name] = {'correlation': round(float(corr), 3), 'windows': int(ok.sum())}
    return results


def fit_radio(by_device, midpoint):
    """Fit one observation per slot report, sharing time blocks across trackers. midpoint as in fit_direction."""
    rows = [row for series in by_device.values() for row in series]
    device = np.repeat(np.arange(len(by_device)), [len(series) for series in by_device.values()])
    if len(rows) < 30:
        return {'confidence': 'insufficient', 'usable_windows': len(rows),
                'reason': 'Fewer than 30 full radio windows with usable tracker-to-head bearings.'}
    t, loss = np.asarray([row[:2] for row in rows]).T
    position = np.asarray([row[2] for row in rows])
    x = np.asarray([row[3] for row in rows])
    sectors_by_window = np.asarray([row[4] for row in rows])
    patch = np.column_stack((device, np.floor(position / RADIO_PATCH).astype(int), t.astype(int) // 300))
    _, group, size = np.unique(patch, axis=0, return_inverse=True, return_counts=True)
    keep = size[group] >= 3
    usable = int(keep.sum())
    if usable < 30:
        return {'confidence': 'insufficient', 'usable_windows': usable,
                'reason': 'Fewer than 30 radio windows shared a room patch and period with two similar windows.'}
    for i in range(x.shape[1]):
        x[:, i] -= np.bincount(group, weights=x[:, i])[group] / size[group]
    y = loss / 100
    y -= np.bincount(group, weights=y)[group] / size[group]
    coverage = int((sectors_by_window[keep].sum(axis=0) >= 3).sum())
    result = fit_residuals(t[keep], x[keep], y[keep], np.ones(usable), coverage, midpoint)
    result['usable_windows'] = result.pop('usable_bins', usable)
    return result


def align_radio(info, device, t, loc, position, bearing, angle_good, links, diagnostics, owners):
    reports = []
    floor = defaultdict(lambda: [0., 0., 0])
    fit_rows = defaultdict(list)
    step = info['bin_s']
    bin_centers = t + step / 2
    for link, samples in diagnostics.items():
        receiver = link.rsplit(' slot ', 1)[0]
        fallback = link in links and owners.get(link, {device}) == {device}
        for timestamp, sample in samples:
            if sample.tracker != device and (sample.tracker is not None or not fallback):
                continue
            end = timestamp - info['capture_start']
            if not 0 < end <= len(t) * step:
                continue
            start = end - RADIO_WINDOW
            lo, hi = bin_centers.searchsorted([start, end])
            in_window = slice(lo, hi)
            visited = loc[in_window][position[in_window]]
            cells, periods = np.unique(np.floor(visited / CELL).astype(int), axis=0, return_counts=True)
            for cell, periods_in_cell in zip(cells, periods):
                weight = periods_in_cell * step
                totals = floor[tuple(cell)]
                totals[0] += weight
                totals[1] += weight * sample.loss
                totals[2] += 1
            reports.append({'start_s': round(start, 6), 'end_s': round(end, 6), 'receiver_slot': link,
                            'loss_pct': sample.loss, 'rssi_dbm': [sample.dongle_hears, sample.tracker_hears],
                            'repeater_share_pct': sample.repeater_pct, 'pose_s': round(len(visited) * step, 3),
                            'floor_cells_visited': len(cells)})
            good = angle_good[in_window]
            if start >= 0 and good.sum() * step >= RADIO_WINDOW / 2:
                angles = bearing[in_window][good]
                fit_rows[receiver].append((end - RADIO_WINDOW / 2, sample.loss,
                                           loc[in_window][good].mean(axis=0),
                                           [np.cos(angles).mean(), np.sin(angles).mean()],
                                           np.bincount(sector_ids(angles), minlength=SECTORS) / len(angles)))
    if not reports:
        return None, fit_rows
    reports.sort(key=lambda row: (row['end_s'], row['receiver_slot']))
    by_slot = defaultdict(list)
    for row in reports:
        by_slot[row['receiver_slot']].append(row['end_s'])
        fit_rows.setdefault(row['receiver_slot'].rsplit(' slot ', 1)[0], [])
    cadence = [delta for times in by_slot.values() for delta in np.diff(times) if delta > 0]
    result = {'window_s': RADIO_WINDOW, 'median_cadence_s': round(float(np.median(cadence)), 3) if cadence else None,
              'mean_loss_pct': round(float(np.mean([row['loss_pct'] for row in reports])), 4),
              'windows': reports,
              'floor_cells': [[int(x), int(z), round(seconds, 3), round(loss / seconds, 4), n]
                              for (x, z), (seconds, loss, n) in sorted(floor.items())],
              'receiver_directions': {receiver: fit_radio({device: rows}, t[-1] / 2)
                                      for receiver, rows in sorted(fit_rows.items())}}
    return result, fit_rows


def analyze(info, a, reference=None, receivers=None, diagnostics=None, later=None, stock=None):
    valid, static, head, _, _, yaw, yaw_good, yaw_info = frame(info, a)
    t = np.arange(len(valid)) * info['bin_s']
    diagnostics = diagnostics or {}
    owners = defaultdict(set)
    for device, names in (receivers or {}).items():
        for name in names:
            owners[name].add(device)
    for name, rows in diagnostics.items():
        owners[name].update(sample.tracker for _, sample in rows if sample.tracker)
        if not owners[name]:
            del owners[name]
    radio_fits = defaultdict(dict)
    radio_devices = {}
    data = {'recording': info['recording'], 'inputs': info.get('inputs'), 'cell_m': CELL,
            'bearing_step_deg': 360 // SECTORS,
            'time_bin_s': 10, 'duration_s': round(len(t) * info['bin_s'], 6), 'head_yaw': yaw_info, 'devices': {},
            'motion_signal': 'missing_motion_samples', 'doorman_signal': 'failed_radio_exchanges'}
    if info.get('demo_route'):
        data['position_note'] = 'The demo maps wireless data along the simulated route, including the replay gap.'
    for i, (d, meta) in interruptible(enumerate(zip(info['devices'], info['metadata'])), 1):
        if not any(link != 'wired' for link, _, _ in meta['endpoints']):
            continue
        r, m, long = (a[k][:, i] for k in ('received', 'missing', 'unplaced'))
        measured = motion_measured(meta)
        prev = (reference or {}).get('devices', {}).get(d, {})
        ref_imu = prev.get('radio', {}).get('imu', {})
        head_delta = a['pos'][:, i, [0, 2]] - a['pos'][:, head, [0, 2]] if head is not None else np.zeros((len(t), 2))
        position = valid[:, i] & (long == 0) & ((r + m) > 0) & measured
        loc = a['pos'][:, i, [0, 2]]
        xy, (n, g) = groups(np.floor(loc[position] / CELL).astype(int), r[position], m[position])
        eligible = n + g >= 500
        median = float(np.median(g[eligible] / (n[eligible] + g[eligible]))) if eligible.any() else 0.
        mad = float(np.median(abs(g[eligible] / (n[eligible] + g[eligible]) - median))) if eligible.any() else 0.
        threshold = median + max(.025, 3 * 1.4826 * mad)
        hotspots = eligible & (g / np.maximum(1, n+g) > threshold)
        cells = [[int(x), int(z), int(v), int(w), bool(h)] for (x, z), v, w, h in zip(xy, n, g, hotspots)]
        geometry = valid[:, i] & (np.linalg.norm(head_delta, axis=1) >= .10) & (not static[i])
        if head is not None:
            geometry &= valid[:, head]
        angle_good = position & geometry
        bearing = angle(head_delta)
        body = angle_good & yaw_good
        absolute = sectors(bearing[angle_good], r[angle_good], m[angle_good])
        relative = sectors(wrap(bearing[body] - yaw[body]), r[body], m[body])
        direction = fit_direction(t[angle_good], loc[angle_good], bearing[angle_good], r[angle_good], m[angle_good],
                                  midpoint=t[-1] / 2)
        if head == i:
            direction = {'confidence': 'insufficient', 'reason': 'The reference tracker has no displacement from itself.'}
        key = (t / 10).astype(int)
        by_time = counts(key, r, m, key[-1] + 1)
        minutes = (t / 60).astype(int)
        by_minute = counts(minutes, r, m, minutes[-1] + 1)
        start = t < t[-1] / 2
        dongle = prev.get('dongle')
        if isinstance(dongle, dict):
            dongle = dongle.get('dongle')
        receiver_source = 'session report' if dongle else None
        comparisons = match_slot_curves(info, meta, r, m, diagnostics) if measured else {}
        later_receiver = (later or {}).get(d)
        later_name = re.sub(r'^(OHDG-\w+)/(\d+)$', r'\1 slot \2', later_receiver['dongle']) if later_receiver else None
        if seen_in_log := (receivers or {}).get(d):
            dongle = ' / '.join(seen_in_log)
            receiver_source = 'recording driver log'
        captured_slots = {slot for link, _, slot in meta['endpoints'] if link == 'doorman'}
        candidates = [name for name in diagnostics if int(name.rsplit(' ', 1)[1]) in captured_slots
                      and owners.get(name, {d}) == {d}]
        if not seen_in_log and dongle not in candidates and candidates:
            ranked = sorted((name for name in candidates if name in comparisons),
                            key=lambda name: -comparisons[name]['correlation'])
            if len(candidates) == 1:
                dongle = candidates[0]
                receiver_source = 'inferred from recorded slot and 30-second radio diagnostics'
            elif later_name in candidates:
                dongle = later_name
                receiver_source = 'inferred from recorded slot and later driver log'
            elif len(ranked) >= 2:
                top, second = (comparisons[name]['correlation'] for name in ranked[:2])
                if len(ranked) == len(candidates) and top >= .65 and top - second >= .12:
                    dongle = ranked[0]
                    receiver_source = 'inferred from recorded slot and 30-second radio diagnostics'
        if captured_slots and diagnostics:
            assigned = set(seen_in_log or ([dongle] if dongle in candidates else []))
            radio_devices[d] = (i, loc, bearing, geometry, assigned)
        if not dongle and {link for link, _, _ in meta['endpoints']} - {LINK_WIRED} == {LINK_STOCK}:
            # A stock receiver sends no slot reports to match. The logs say which one the device connected to.
            if named := (stock or {}).get(d):
                dongle, receiver_source = named
            elif later_receiver and str(later_receiver.get('source', '')).endswith('connected to receiver'):
                dongle, receiver_source = later_receiver['dongle'], 'later driver log'
        data['devices'][d] = {'model': meta['model'], 'receiver': dongle,
                              'receiver_source': receiver_source,
                              'receiver_kind': radio_link.receiver_kind(meta['endpoints'], dongle),
                              'receiver_curve_checks': comparisons,
                              'later_receiver': later_receiver,
                              'recorded_endpoints': meta['endpoints'],
                              'motion_measured': measured, 'received': int(r.sum()),
                              'missing': int(m.sum()) if measured else None,
                              'missing_pct': pct(m.sum(), r.sum()+m.sum()) if measured else None,
                              'first_half_pct': pct(m[start].sum(), (r[start]+m[start]).sum()) if measured else None,
                              'second_half_pct': pct(m[~start].sum(), (r[~start]+m[~start]).sum()) if measured else None,
                              'mapped_missing': int(g.sum()) if measured else None,
                              'long_gap_missing': int(long.sum()) if measured else None,
                              'room_bearing_counts': absolute if measured else [],
                              'body_bearing_counts': relative if measured else [],
                              'time_counts': by_time if measured else [], 'minute_counts': by_minute if measured else [],
                              'floor_cells': cells,
                              'cell_median_pct': round(100*median, 3) if eligible.any() else None,
                              'hotspot_threshold_pct': round(100*threshold, 3) if measured else None,
                              'reference_missing': ref_imu.get('missing'),
                              'reference_received': ref_imu.get('samples'), 'direction': direction,
                              'radio_exchange': None}
        assert int(m.sum()) == sum(row[2] for row in by_time) == sum(row[2] for row in by_minute)
        assert sum(row[3] for row in cells) <= int(m.sum())
    for device, (_, _, _, _, assigned) in radio_devices.items():
        for name in assigned:
            owners[name].add(device)
    for device, (i, loc, bearing, geometry, assigned) in radio_devices.items():
        radio, fits = align_radio(info, device, t, loc, valid[:, i], bearing, geometry, assigned, diagnostics, owners)
        data['devices'][device]['radio_exchange'] = radio
        if head == i and radio:
            for result in radio['receiver_directions'].values():
                result['reason'] = 'The reference tracker has no displacement from itself.'
        for receiver, fit in fits.items():
            radio_fits[receiver][device] = fit
    here = room_stations(info)
    data['stations'] = {s: p for s, p in zip(info['stations'], a['base_pos'].tolist()) if s in here}
    data['doorman_receivers'] = {receiver: {'trackers': list(fits),
                                          'trackers_with_bearings': [device for device, rows in fits.items() if rows],
                                          'direction': fit_radio(fits, t[-1] / 2)}
                                 for receiver, fits in sorted(radio_fits.items())}
    return data


def timeline_svg(rows):
    x = 540 / max(1, len(rows))
    ymax = max((100*m/(m+r) for _, r, m in rows if m+r), default=0)
    scale = 85 / max(.01, ymax)
    rects = ''.join(f'<rect class="loss" x="{72+i*x:.2f}" y="{105-100*m/(m+r)*scale:.2f}" '
                    f'width="{x:.2f}" height="{100*m/(m+r)*scale:.2f}"><title>{i}:00, {m:,} missing '
                    f'of {m+r:,} ({pct(m, m+r):.2f}%)</title></rect>' for i, r, m in rows if m+r)
    return (f'<svg class="map" role="img" aria-label="Minute by minute missing sample percentage" viewBox="0 0 639 144">'
            f'<path d="M72,105 h540 M72,105 v-85"/><text x="65" y="24" text-anchor="end">{ymax:.3g}%</text>'
            f'<text x="64" y="122">0</text><text x="574" y="122">{len(rows)}:00</text>{rects}</svg>')


def radio_timeline(rows, duration, *, rssi=False):
    series = ([('Dongle hears tracker', 0, 'blue'), ('Tracker hears dongle', 1, 'hot')] if rssi
              else [('Failed radio exchanges', None, 'blue')])
    values = [value for row in rows for value in (row['rssi_dbm'] if rssi else [row['loss_pct']]) if value is not None]
    if not values:
        return '<p>No signal strength readings were present in these reports.</p>'
    low, high = (min(values), max(values)) if rssi else (0, max(values))
    high = max(high, low + 1)
    unit = ' dBm' if rssi else '%'
    label = 'Doorman signal strength' if rssi else 'Doorman failed radio exchanges'
    lines = []
    for name, index, color in series:
        for row in rows:
            value = row['rssi_dbm'][index] if rssi else row['loss_pct']
            if value is None:
                continue
            start = 84 + 528 * max(0, row['start_s']) / duration
            end = 84 + 528 * row['end_s'] / duration
            y = 105 - 85 * (value - low) / (high - low)
            tooltip = escape(f'{name}: {value:g}{unit}, report at {recording_time(row["end_s"], 2)} ({row["receiver_slot"]})')
            lines.append(f'<path d="M{start:.2f},{y:.2f} H{end:.2f}" '
                         f'style="stroke:var(--{color});stroke-width:2"><title>{tooltip}</title></path>')
    return (f'<svg class="map" role="img" aria-label="{label}" viewBox="0 0 649 144">'
            f'<path d="M84,105 h528 M84,105 v-85"/><text x="77" y="24" text-anchor="end">{high:g}{unit}</text>'
            f'<text x="77" y="108" text-anchor="end">{low:g}{unit}</text><text x="79" y="124">0</text>'
            f'<text x="612" y="124" text-anchor="end">{recording_time(duration)}</text>' + ''.join(lines) + '</svg>')


def shown_bearing(fit):
    return fmt(fit['bearing_deg'], 0) + '°' if 'bearing_deg' in fit else '—'


def radio_fit_row(fit):
    return (shown_bearing(fit), fit['confidence'], fmt(fit.get('fitted_best_to_worst_pp')),
            fmt(fit.get('split_difference_deg'), 1), fmt(fit.get('bootstrap_90_abs_deg'), 1),
            fit.get('informative_minutes', '—'), fit['usable_windows'], fit.get('reason', ''))


RADIO_FIT_COLUMNS = ['Bearing', 'Confidence', 'Fitted range (pp)', 'Split gap (°)', '90% spread (°)',
                     'Informative minutes', 'Fit windows', 'Notes']


def render_radio(row, markers, duration):
    if not row['radio_exchange']:
        if any(link == 'doorman' for link, _, _ in row['recorded_endpoints']):
            return '<p>No Doorman radio-exchange reports could be assigned to this tracker during the capture.</p>'
        return ''
    radio = row['radio_exchange']
    mean = exchange_percentage(row)
    if mean is None:
        return '<p>Receiver readings unavailable for this device.</p>'
    cap = max(1., mean * 2)
    dots = [((x+.5)*CELL, (z+.5)*CELL, CELL, .12 + .88 * min(1., loss/cap),
             f'({(x+.5)*CELL:.2f}, {(z+.5)*CELL:.2f}) m: {display_percentage(loss, exchange=True)} failed radio exchanges on average, '
             f'{seconds:.1f} s of poses across {n} reports') for x, z, seconds, loss, n in radio['floor_cells']]
    fits = [(receiver, *radio_fit_row(fit)) for receiver, fit in radio['receiver_directions'].items()]
    windows = radio['windows']
    cadence = radio['median_cadence_s']
    cadence_text = (f'Median interval between same-slot reports {cadence:.3f} s.' if cadence is not None else
                    'The capture has no consecutive reports on a slot for a cadence estimate.')
    return ('<h3>Doorman failed radio exchanges</h3>'
            f'<p>Mean share of failed radio exchanges {escape(display_percentage(mean, exchange=True))} across {len(windows)} slot reports. '
            f'{cadence_text}</p>'
            '<div class="maps"><div><h3>Floor grid</h3>' +
            (map_svg([('loss', dots)], markers, ['Across the room (m)', 'Along the room (m)']) if dots else
             '<p>No fresh poses overlapped the assigned radio windows.</p>') +
            '</div><div><h3>Failed radio exchanges over time</h3>' + radio_timeline(windows, duration) +
            '<h3>Signal strength (dBm)</h3><p><span class="key" style="background:var(--blue)"></span> Dongle hears tracker '
            '<span class="key" style="background:var(--hot)"></span> Tracker hears dongle</p>' +
            radio_timeline(windows, duration, rssi=True) + '</div></div><h3>Receiver directions estimated from failed radio exchanges</h3>' +
            table(['Receiver', *RADIO_FIT_COLUMNS], fits))


def percentage(value):
    """Only measured, finite percentages are comparable. Exclude booleans too."""
    return value if type(value) in (int, float) and 0 <= value <= 100 else None


def exchange_percentage(row):
    radio = row.get('radio_exchange')
    return percentage(radio.get('mean_loss_pct')) if isinstance(radio, dict) else None


def display_percentage(value, *, exchange=False):
    """Keep rounding from implying zero loss or crossing the receiver warning threshold."""
    from .radio_page import MAX_LOSS

    if percentage(value) is None:
        return 'Unavailable'
    if 0 < value < .01:
        return '<0.01%'
    shown = f'{value:.2f}'
    if exchange:
        for limit in (radio_link.CHECK_EXCHANGE_PCT, MAX_LOSS):
            if value < limit <= float(shown):
                return f'<{limit}%'
    return shown.rstrip('0').rstrip('.') + '%'


def most_missing(data):
    rows = data['devices'].items()
    measured = [(name, value) for name, row in rows
                if row.get('motion_measured', True) and (value := percentage(row.get('missing_pct'))) is not None]
    return max(measured, key=lambda pair: pair[1])[0] if measured else None


DEVICE_LINKS = """
<script>
{
  function showDevice() {
    const id = location.hash.slice(1);
    if (!id.startsWith('wireless-')) return;
    const selected = document.getElementById(id);
    if (!selected) return;
    document.querySelectorAll('details[id^="wireless-"]').forEach(section => {
      section.open = section === selected;
    });
    selected.scrollIntoView();
  }
  addEventListener('hashchange', showDevice);
  showDevice();
}
</script>
"""


def session_page(documents, **options):
    """Render after the driver and placements are known, including when rebuilding a shared copy."""
    from . import verdicts

    data = documents['loss_map']
    section = documents.get('driver_log', {}).get('replay')
    card = verdicts._named_wireless(data, documents.get('body_roles'), section)
    return render(data, card=card, **options)


def render(data, *, short_stations=True, names=None, card=None):
    lead = most_missing(data)
    summary = []
    parts = []
    markers = [(p[0], p[2], station_marker(s, names, short_stations)) for s, p in data['stations'].items()]
    for d, row in data['devices'].items():
        if not row.get('motion_measured', True):
            summary.append((d, row['receiver'] or '-', f'{row["received"]:,}', '-', 'Not measured',
                            '-', '-', '-', '-'))
            parts.append(f'<details id="wireless-{len(parts)}"><summary>{escape(d)} · {escape(row["model"])}</summary><p>{UNMEASURED}</p>'
                         + render_radio(row, markers, data['duration_s']) + '</details>')
            continue
        dr = row['direction']
        shown = shown_bearing(dr)
        missing = percentage(row.get('missing_pct'))
        summary.append((d, row['receiver'] or '—', f'{row["received"]:,}', f'{row["missing"]:,}',
                        fmt(missing, 4), fmt(percentage(row.get('first_half_pct')), 4),
                        fmt(percentage(row.get('second_half_pct')), 4),
                        shown, dr['confidence']))
        dots = {'loss': [], 'hot': []}
        cap = max(percentage(row.get('hotspot_threshold_pct')) or 0., 2*(missing or 0.), 1.)
        for x, z, r, m, hot in row['floor_cells']:
            color = 'hot' if hot else 'loss'
            share = pct(m, r+m)
            dots[color].append(((x+.5)*CELL, (z+.5)*CELL, CELL, .12+.88*min(1., share/cap),
                                f'({(x+.5)*CELL:.2f}, {(z+.5)*CELL:.2f}) m: {m:,} of {r+m:,} missing ({share:.2f}%)'))
        hotspots = sorted((c for c in row['floor_cells'] if c[-1]), key=lambda c: -c[3]/(c[2]+c[3]))[:8]
        hot_rows = [(fmt((x+.5)*CELL), fmt((z+.5)*CELL), fmt(pct(m, r+m)), f'{m:,}', f'{r+m:,}') for x,z,r,m,_ in hotspots]
        details = dr.get('reason') or (f'{fmt(dr["fitted_best_to_worst_pp"])} percentage points from '
                   f'best to worst. Split-half difference {fmt(dr["split_difference_deg"], 0)}°. '
                   f'90% bootstrap absolute spread {fmt(dr["bootstrap_90_abs_deg"], 0)}°. '
                   f'{dr["covered_sectors"]} of 12 sectors covered, {dr["informative_minutes"]} informative minutes.')
        cross = ''
        if row['reference_missing'] is not None:
            agrees = row['reference_missing'] == row['missing'] and row['reference_received'] == row['received']
            cross = (f'<p>Session-report cross-check {"agrees" if agrees else "differs"} on the sample counts. '
                     f'Session report counted {row["reference_received"]:,} received and '
                     f'{row["reference_missing"]:,} missing.</p>')
        if row['receiver_source']:
            cross += f'<p>Receiver identity: {escape(row["receiver_source"])}.</p>'
        angular = [(i*30, f'{mr:,}', fmt(pct(mr, rr+mr)), f'{mb:,}', fmt(pct(mb, rb+mb)))
                   for (i, rr, mr), (_, rb, mb) in zip(row['room_bearing_counts'], row['body_bearing_counts'])]
        parts.append(f'<details{" open" if d == lead else ""} id="wireless-{len(parts)}">'
                     f'<summary>{escape(d)} · {escape(row["model"])}</summary>'
                     '<h3>Missing motion samples</h3><div class="maps"><div><h3>Floor grid</h3>'
                     + map_svg(list(dots.items()), markers, ['Across the room (m)', 'Along the room (m)'])
                     + '</div><div><h3>Missing motion samples over time</h3>' + timeline_svg(row['minute_counts'])
                     + f'<p>{row["mapped_missing"]:,} of {row["missing"]:,} missing samples mapped. '
                     f'{row["long_gap_missing"]:,} were in gaps longer than 0.2 s.</p>{cross}</div></div>'
                     f'<details><summary>Expert · Receiver direction and counts</summary><h3>Inferred receiver bearing {shown} · {escape(dr["confidence"])}</h3><p>{escape(details)}</p>'
                     '<h3>Bearing counts</h3>'
                     + table(['Bearing °', 'Room missing', 'Room samples missing (%)', 'Body missing', 'Body samples missing (%)'], angular)
                     + '<h3>Areas with more missing motion samples</h3>'
                     + (table(['x m', 'z m', 'Missing motion samples (%)', 'Missing', 'Expected'], hot_rows) if hot_rows else
                        '<p>No cells passed the threshold for missing samples.</p>')
                     + '</details>' + render_radio(row, markers, data['duration_s']) + '</details>')
    radio_section = ''
    if data['doorman_receivers']:
        radio_summary = [(receiver, ', '.join(row['trackers']), *radio_fit_row(row['direction']))
                         for receiver, row in data['doorman_receivers'].items()]
        radio_section = (
            '<section><h2>Doorman failed radio exchanges by receiver</h2><p>A failed exchange can still be followed by '
            'sample delivery. The driver reports one percentage for the previous 30 seconds. Each floor cell shows the '
            'average of the report percentages, weighted by the time spent in that cell with a usable position. A window '
            'can cover many cells. Colors therefore show coarse associations across a path through the room.</p>'
            '<p>The direction fit uses one observation per full slot report with at least 15 seconds of usable poses. '
            'It averages the bearing vectors within the window, compares windows for the same tracker in a 1 m patch '
            'and five-minute period, and resamples whole minute blocks across the receiver’s trackers.</p>' +
            table(['Receiver', 'Trackers with reports', *RADIO_FIT_COLUMNS], radio_summary) + '</section>')
    note = ''
    if not summary:
        note = '<p>Not enough data for radio analysis. No wireless devices were recorded.</p>'
    elif all(row['direction']['confidence'] == 'insufficient' for row in data['devices'].values()):
        note = '<p>Not enough data to fit a receiver bearing from motion samples.</p>'
    positions = escape(data.get('position_note', 'Position comes from fresh replay poses.'))
    if lead is not None:
        value = data['devices'][lead]['missing_pct']
        note = f'<p>{escape(lead)} had the highest share of missing motion samples ({escape(display_percentage(value))}).</p>' + note
        parts.insert(0, parts.pop(list(data['devices']).index(lead)))
    if card:
        note = (f'<p><strong>Wireless: {escape(card.rating)}</strong> &middot; {escape(card.headline)}</p>'
                f'<p>{escape(card.meaning)} {escape(card.attempt)}</p>') + note
    return ('<section><h2>Wireless motion samples</h2>' + note +
            '<p>Missing motion samples are counted as a share of expected samples (received plus missing). '
            'Failed radio exchanges are counted as a share of attempts in each reported window. '
            'A failed exchange can still deliver a sample later. Neither percentage measures tracking interruptions. '
            'Only gaps up to 0.2 s with a position are mapped. '
            f'{positions} Darker squares show a higher missing share. '
            'Orange squares are inferred candidates above the device’s own median. The counts alone cannot '
            'identify a desk, phone, PC or other source. Time starts at the first recorded report.</p>'
            + ''.join(parts) + DEVICE_LINKS + '<details><summary>Details · All devices</summary>'
            + table(['Device', 'Receiver', 'Received', 'Missing', 'Missing motion samples (%)', 'First half %', 'Second half %',
                     'Fit bearing', 'Fit confidence'], summary)
            + '</details>' + radio_link.log_table(data)
            + '</section><details><summary>Expert · Receiver measurements</summary>'
            + radio_section + '<section><h2>How to read the bearings</h2><p>Both bearings point from the head '
            'toward the device. Room 0° is −z and 90° is +x. Body 0° is forward and 90° is to the player’s right. '
            'The fit looks for fewer missing samples when the device is on the receiver-facing side of the player. '
            'It compares similar places and times, then resamples minute blocks and compares session halves. '
            'Weak estimates are too uncertain to recommend moving a receiver.</p></section></details>')


def main(*, priority=lower_priority):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('cache', type=Path)
    ap.add_argument('--reference', type=Path, help='Existing session_report .data.json for counts and receiver labels')
    ap.add_argument('--driver-sidecar', type=Path, help='Recording .driver.jsonl.gz for failed radio exchanges and signal strength')
    ap.add_argument('--receiver-log', type=Path, help='Optional later vrserver.txt to corroborate receiver and slot')
    ap.add_argument('--out', type=Path, required=True)
    args = ap.parse_args()
    priority()
    run(args.cache, args.out, args.driver_sidecar, reference=args.reference, receiver_log=args.receiver_log)


def run(cache, out, driver_log=None, *, reference=None, receiver_log=None, live_log=None, summary=None,
        previous_log=None, incomplete=None, recorded=None, defer_page=False):
    """live_log: the session's openhouse.txt. summary: the bug report's info.txt. Both name stock receivers.
    live_log and previous_log, the session before, also count the motion samples of their whole session."""
    info, arrays = load(cache, 'pos', 'quat', 'kind', 'motion', 'base_pos', 'received', 'missing', 'unplaced')
    ref = json.loads(Path(reference).read_bytes()) if reference else None
    receivers, diagnostics = recorded if recorded is not None else recorded_receivers(driver_log, incomplete)
    logs = parse_driver_log([receiver_log], info['recording']) if receiver_log else {}
    data = analyze(info, arrays, ref, receivers, diagnostics, dongle_mapping(logs, None),
                   radio_link.stock_receivers(live_log, summary))
    radio_link.add_log_motion(data, info, live_log, previous_log)
    data['driver_sidecar'] = Path(driver_log).name if driver_log else None
    data['receiver_log'] = Path(receiver_log).name if receiver_log else None
    if defer_page:
        from .report import SCHEMA_VERSION, write_json

        path = Path(out) / 'loss_map.json'
        write_json(path, dict(data, schema_version=SCHEMA_VERSION), mode='xb')
        return path
    return write_report(Path(out), 'loss_map', TITLE, data, render(data, names=station_names(info['stations'], info['channels'])))


if __name__ == '__main__':
    main()
