"""Export the room and analysis layers as one offline HTML file."""

import argparse
import base64
from collections import defaultdict
from datetime import date
import json
import math
from pathlib import Path
import re
from shutil import copy2
from tempfile import NamedTemporaryFile
from time import sleep

import numpy as np

from . import body_names
from .report import SCHEMA_TAG, SCHEMA_VERSION, check_report, good_poses, load, lower_priority, room_stations


HERE = Path(__file__).resolve().parent
VOXELS_PER_BASE = 1100
POSES_PER_DEVICE = 1100
REFLECTION_POINTS_PER_GROUP = 240


def obj(value):
    return value if isinstance(value, dict) else {}


def rows(value):
    return value if isinstance(value, list) else []


def number(value, default=None):
    if isinstance(value, (float, int)) and not isinstance(value, bool) and math.isfinite(value):
        return value
    return default


def vector(value, length=3):
    values = rows(value)
    if len(values) == length and all(number(v) is not None for v in values):
        return values
    return None


def sample_indices(length, limit):
    count = min(length, limit)
    if count <= 1:
        return range(count)
    return (i * (length - 1) // (count - 1) for i in range(count))


def read_json(path):
    # Retry an incomplete read while another analysis is writing the report.
    error = None
    for attempt in range(4):
        try:
            value = json.loads(path.read_bytes())
        except (ValueError, FileNotFoundError) as exc:
            error = exc
            if attempt < 3:
                sleep(.1)
        else:
            if not isinstance(value, dict):
                raise ValueError(f'{path}: expected a JSON object')
            return value
    if isinstance(error, FileNotFoundError):
        return None
    raise ValueError(f'{path}: {error}') from error


def check_inputs(path, info, data):
    if data.get('recording') and data['recording'] != info['recording']:
        raise ValueError(f'{path}: recording differs from the cache')
    for key in ('recording', 'room'):
        expected = obj(obj(info.get('inputs')).get(key)).get('sha256')
        actual = obj(obj(data.get('inputs')).get(key)).get('sha256')
        if expected and actual and expected != actual:
            raise ValueError(f'{path}: {key} hash differs from the cache')


def pack_paths(info, arrays, bases, roles):
    pos = arrays['pos']
    if len(bases):
        valid = good_poses(pos, arrays['kind'], bases)
    else:
        valid = (arrays['kind'] == 1) & np.isfinite(pos).all(axis=-1)
    paths = []
    extents = []
    devices = obj(obj(roles).get('devices'))
    for i, serial in enumerate(info['devices']):
        selected = np.flatnonzero(valid[:, i])
        observed = pos[selected, i].astype(float)
        segments = []
        if len(observed):
            extents.extend(np.percentile(observed, [.5, 99.5], axis=0))
            # Keep gaps and discontinuous replay jumps as breaks when thinning.
            breaks = (np.diff(selected) > 1) | (np.linalg.norm(np.diff(observed, axis=0), axis=1) > .8)
            run = np.r_[0, np.cumsum(breaks)]
            previous = -1
            for index in sample_indices(len(observed), POSES_PER_DEVICE):
                if run[index] != previous:
                    segments.append([])
                    previous = run[index]
                segments[-1].extend(observed[index].round(3).tolist())
        role = obj(devices.get(serial))
        paths.append({'id': serial, 'role': role.get('confirmed_role') or role.get('guess') or 'Unassigned',
                      'confidence': (None if role.get('confirmed_role') or body_names.part(role)
                                     else number(role.get('confidence'))),
                      'samples': len(selected),
                      'segments': segments})
    return paths, extents


def pack_coverage(data, bases):
    data = obj(data)
    size = number(data.get('voxel_m'), .2)
    coverage = {}
    for serial, source in obj(data.get('bases')).items():
        if serial not in bases:
            continue
        source = obj(source)
        cells = defaultdict(list)
        for row in map(obj, rows(source.get('cells'))):
            category = row.get('classification')
            if category not in ('lit', 'shadow'):
                continue
            key = vector(row.get('ijk'))
            if key is None:
                position = vector(row.get('centre_xyz_m'))
                if position is None:
                    continue
                key = [math.floor(p / size) for p in position]
            cells[category].append([*key, category == 'shadow', number(row.get('seen')),
                                    number(row.get('expected')), number(row.get('adjusted_seen')),
                                    number(row.get('adjusted_expected'))])
        shadow = sorted(cells['shadow'], key=lambda row: row[:3])
        lit = sorted(cells['lit'], key=lambda row: row[:3])
        shadow_cap = min(len(shadow), VOXELS_PER_BASE - min(len(lit), VOXELS_PER_BASE // 2))
        kept = [shadow[i] for i in sample_indices(len(shadow), shadow_cap)]
        kept.extend(lit[i] for i in sample_indices(len(lit), VOXELS_PER_BASE - len(kept)))

        blockers = []
        for row in map(obj, rows(source.get('blockers'))):
            position = vector(row.get('xyz_m'))
            if position is None:
                continue
            blockers.append({'position': position, 'confidence': row.get('confidence') or 'weak',
                             'shadow': number(row.get('shadow_rays')), 'lit': number(row.get('lit_rays')),
                             'targetSeen': number(row.get('median_target_seen_pct')),
                             'depth': vector(row.get('compatible_depth_range_m'), 2),
                             'devices': rows(row.get('devices'))})
        coverage[serial] = {'cells': kept, 'lit': len(lit), 'shadow': len(shadow), 'blockers': blockers}
        if serial in bases and not bases[serial]['channel']:
            bases[serial]['channel'] = source.get('channel') or 0
    return {'size': size, 'bases': coverage}


def pack_radio(data):
    data = obj(data)
    return {'size': number(data.get('cell_m'), .25), 'signals': radio_signals(data)}


def radio_signals(data):
    devices = obj(data.get('devices'))
    sample_cells, exchange_cells, windows = {}, {}, set()
    for serial, device in devices.items():
        device = obj(device)
        cells = []
        for row in rows(device.get('floor_cells')):
            if not isinstance(row, list) or len(row) < 4:
                continue
            values = vector(row[:4], 4)
            if values is not None and min(values[2:]) >= 0 and sum(values[2:]) > 0:
                cells.append([*values, bool(row[4]) if len(row) > 4 else False])
        if cells:
            sample_cells[serial] = cells
        exchange = obj(device.get('radio_exchange'))
        cells = []
        for row in rows(exchange.get('floor_cells')):
            if not isinstance(row, list) or len(row) < 4:
                continue
            values = vector(row[:4], 4)
            if values is None:
                continue
            x, z, seconds, loss_pct = values
            if seconds <= 0 or not 0 <= loss_pct <= 100:
                continue
            lost_weight = seconds * loss_pct / 100
            reports = number(row[4], 0) if len(row) > 4 else 0
            cells.append([x, z, seconds - lost_weight, lost_weight,
                          bool(row[5]) if len(row) > 5 else False, reports])
        if cells:
            exchange_cells[serial] = cells
            if (window := number(exchange.get('window_s'))) is not None:
                windows.add(window)
    signals = []
    note = data.get('position_note')
    if sample_cells:
        signals.append({'id': 'samples', 'label': 'Missing motion samples', 'devices': sample_cells,
                        'note': 'Missing / (received + missing) motion samples with a position and gaps up to 0.2 s.'})
    if exchange_cells:
        interval = f'{next(iter(windows)):g} s' if len(windows) == 1 else 'rolling'
        weight = 'time on the simulated route' if note else 'fresh pose time'
        signals.append({'id': 'exchanges', 'label': 'Failed radio exchanges', 'devices': exchange_cells,
                        'note': f'Failed / attempted exchanges, averaged over {interval} windows by {weight}.'})
    if note:
        for signal in signals:
            signal['note'] += ' ' + note
    return signals


def station_key(serial):
    return str(serial).upper().removeprefix('LHB-').removeprefix('0X')


def reflection_transform(data, bases):
    """Fit yaw and translation using common station positions and facing in the two Y-up rooms."""
    targets = {station_key(k): v for k, v in bases.items()}
    source, target, bearings = [], [], []
    for row in map(obj, rows(data.get('bases'))):
        other = targets.get(station_key(row.get('serial')))
        position = vector(row.get('position'))
        if other is None or position is None:
            continue
        source.append(position)
        target.append(other['position'])
        facing = vector(row.get('facing'))
        if facing is not None:
            bearings.append((facing, -np.asarray(other['rotation'])[:, 2]))
    if not source:
        note = 'Station alignment could not be verified. Reflection coordinates are shown as supplied.'
        return np.eye(3), np.zeros(3), note, False
    a, b = np.asarray(source), np.asarray(target)
    aa, bb = a - a.mean(axis=0), b - b.mean(axis=0)
    if bearings:
        left, right = map(np.asarray, zip(*bearings))
        aa, bb = np.vstack([aa, left]), np.vstack([bb, right])
    dot = aa[:, 0] @ bb[:, 0] + aa[:, 2] @ bb[:, 2]
    cross = aa[:, 0] @ bb[:, 2] - aa[:, 2] @ bb[:, 0]
    if math.hypot(dot, cross) < 1e-8:
        note = 'Too few station constraints to verify alignment. Reflection coordinates are shown as supplied.'
        return np.eye(3), np.zeros(3), note, False
    yaw = math.atan2(cross, dot)
    c, s = math.cos(yaw), math.sin(yaw)
    rotation = np.array([[c, 0, -s], [0, 1, 0], [s, 0, c]])
    offset = b.mean(axis=0) - rotation @ a.mean(axis=0)
    error = np.linalg.norm(a @ rotation.T + offset - b, axis=1).max()
    bad_bearing = any(np.linalg.norm(rotation @ x - y) > .28 for x, y in bearings)
    if error > .15 or bad_bearing:
        return None, None, 'Reflection overlay unavailable because the station frames disagree.', False
    return rotation, offset, f'Aligned using {len(a)} shared stations (max residual {error * 100:.1f} cm).', True


def surface_outline(row):
    hull = [p for raw in rows(row.get('hull_world')) if (p := vector(raw)) is not None]
    if len(hull) >= 3:
        return hull
    c, u, v = (vector(row.get(key)) for key in ('centre_world', 'axis_u', 'axis_v'))
    eu, ev = (vector(row.get(key), 2) for key in ('extent_u', 'extent_v'))
    if any(value is None for value in (c, u, v, eu, ev)):
        return []
    c, u, v = np.asarray([c, u, v])
    return [c + eu[i] * u + ev[j] * v for i, j in ((0, 0), (1, 0), (1, 1), (0, 1))]


def _complete_analysis(data):
    """Check the unsampled results, including groups the viewer may not draw."""
    if data.get('complete', True) is not True or not isinstance(data.get('surfaces'), list):
        return False
    for key in ('surfaces', 'horizontal', 'contact', 'marks', 'trouble'):
        group = data.get(key, [])
        if not isinstance(group, list):
            return False
        for row in group:
            if not isinstance(row, dict):
                return False
            if key in ('marks', 'trouble'):
                count = row.get('reflected_hits' if key == 'marks' else 'reflection_hits')
                if type(count) is not int or count < 0 or vector(row.get('place')) is None:
                    return False
                continue
            samples = row.get('points_sample' if key == 'surfaces' else 'hits_sample_world', [])
            if not isinstance(samples, list) or any(vector(p) is None for p in samples):
                return False
            if key == 'surfaces':
                if 'hits' in row and (type(row['hits']) is not int or row['hits'] < 0):
                    return False
                hull = row.get('hull_world', [])
                if not isinstance(hull, list) or any(vector(p) is None for p in hull):
                    return False
                if surface_outline(row):
                    continue
            if not samples:
                return False
    return True


def pack_reflections(data, bases):
    if data is None:
        return {'surfaces': [], 'hits': [], 'note': 'None found. No reflections JSON supplied.'}
    data = obj(data)
    complete = _complete_analysis(data)
    rotation, offset, note, aligned = reflection_transform(data, bases)
    surfaces, hits = [], []
    if rotation is None:
        return {'surfaces': surfaces, 'hits': hits, 'note': note}

    def align(point):
        return (rotation @ point + offset).round(4).tolist()

    def hit_samples(row, key, label):
        points = [p for raw in rows(row.get(key)) if (p := vector(raw)) is not None]
        return [{'position': align(points[i]), 'label': label}
                for i in sample_indices(len(points), REFLECTION_POINTS_PER_GROUP)]

    for i, row in enumerate(map(obj, rows(data.get('surfaces'))), 1):
        label = f"Surface {row.get('id') or i}"
        hull = surface_outline(row)
        if hull:
            surfaces.append({'label': label, 'hull': [align(p) for p in hull],
                             'looks': number(row.get('looks')), 'hits': number(row.get('hits')),
                             'facing': row.get('facing')})
        hits.extend(hit_samples(row, 'points_sample', f'{label} · estimated bounce point'))
    for key, label in (('horizontal', 'Horizontal reflection candidate'), ('contact', 'Contact candidate · sensor location')):
        for i, row in enumerate(map(obj, rows(data.get(key))), 1):
            hits.extend(hit_samples(row, 'hits_sample_world', f'{label} {i}'))
    marks = []
    for key, count_key in (('marks', 'reflected_hits'), ('trouble', 'reflection_hits')):
        for row in map(obj, rows(data.get(key))):
            point, count = vector(row.get('place')), number(row.get(count_key), 0)
            if point is not None and count > 0:
                marks.append({'position': align(point), 'label': 'Device location with reflected hits',
                              'hits': count, 'device': row.get('device_id')})
        if marks:
            break  # Both tables can describe the same events.
    hits.extend(marks[i] for i in sample_indices(len(marks), REFLECTION_POINTS_PER_GROUP))
    if not complete:
        note = 'Incomplete reflection data. ' + note
    elif not surfaces and not hits:
        note = 'No reflection candidates. ' + note
    elif not surfaces:
        note = f'No confirmed surface. Candidate locations are shown. {note}'
    return {'surfaces': surfaces, 'hits': hits, 'note': note, 'aligned': aligned, 'complete': complete}


def room_payload(info, arrays, roles, optical, loss, reflections):
    base_positions = arrays['base_pos'].reshape(-1, 3)
    here = room_stations(info)
    bases = {serial: {'position': position.round(5).tolist(), 'rotation': rotation.round(7).tolist(),
                      'channel': channel}
             for serial, position, rotation, channel in
             zip(info['stations'], base_positions, arrays['base_rot'], info['channels']) if serial in here}
    paths, extents = pack_paths(info, arrays, base_positions, roles)
    extents.extend(base['position'] for base in bases.values())
    corners = np.asarray(extents) if extents else np.array([[-1, 0, -1], [1, 2, 1]])
    lo, hi = corners.min(axis=0), corners.max(axis=0)
    floor_info = obj(obj(roles).get('floor'))
    floor = number(floor_info.get('y_m'))
    floor_note = floor_info.get('evidence') or 'Floor from the body-role analysis.'
    if floor is None:
        floor = number(info.get('documented_floor_y_m'))
        floor_note = 'Floor field in the replay room solve.'
    if floor is None:
        floor = float(lo[1] - .1)
        floor_note = 'Body-role floor unavailable. Display floor estimated from scene extents.'
    if not any(path['samples'] for path in paths):
        floor_note += ' Not enough data to display a replay path.'
    low = (np.floor((lo - .25) * 2) / 2).tolist()
    high = (np.ceil((hi + .25) * 2) / 2).tolist()
    low[1], high[1] = round(floor, 4), max(high[1], floor + 1)
    return {'schema_version': SCHEMA_VERSION, 'recording': info['recording'],
            'duration': round(len(arrays['pos']) * info['bin_s'], 1),
            'bounds': [low, high], 'floorNote': floor_note, 'bases': bases, 'paths': paths,
            'coverage': pack_coverage(optical, bases), 'radio': pack_radio(loss),
            'reflections': pack_reflections(reflections, bases),
            'missing': [name for name, data in (('Body roles', roles), ('Optical coverage', optical),
                                                ('Radio loss', loss)) if data is None]}


def module_uri(path):
    return 'data:text/javascript;base64,' + base64.b64encode(path.read_bytes()).decode('ascii')


def script_json(payload):
    # JSON is embedded as script text. Escape HTML-significant bytes to keep input labels inert.
    data = json.dumps(payload, ensure_ascii=True, allow_nan=False, separators=(',', ':'))
    return data.replace('&', r'\u0026').replace('<', r'\u003c').replace('>', r'\u003e')


def render(payload):
    template = (HERE / 'room3d_template.html').read_text(encoding='utf-8')
    from .glossary import annotate

    template = annotate(template.replace('<head>', '<head>' + SCHEMA_TAG, 1))
    vendor = HERE / 'vendor'
    modules = {'imports': {'three': module_uri(vendor / 'three.module.min.js'),
                           'orbit-controls': module_uri(vendor / 'OrbitControls.js')}}
    values = {'LICENSE': (vendor / 'LICENSE-three.txt').read_text(encoding='utf-8'),
              'IMPORTS': json.dumps(modules, separators=(',', ':')), 'DATA': script_json(payload),
              'SCRIPT': (HERE / 'room3d.js').read_text(encoding='utf-8')}
    return re.sub(r'%%(LICENSE|IMPORTS|DATA|SCRIPT)%%', lambda token: values[token[1]], template).encode('utf-8')


def write_html(path, content, replace):
    if path.is_symlink():
        raise ValueError(f'{path}: output is a symbolic link')
    if path.exists():
        if path.read_bytes() == content:
            return 'Unchanged'
        if not replace:
            raise FileExistsError(f'{path} exists; pass --replace to update it')
        backup = path.with_name(f'{path.name}.bak-{date.today():%Y%m%d}')
        if not backup.exists() and not backup.is_symlink():
            copy2(path, backup)
    else:
        # Exclusive creation prevents clobbering an unrelated export.
        with path.open('xb') as output:
            output.write(content)
        return 'Wrote'
    with NamedTemporaryFile(dir=path.parent, prefix=path.name + '.', delete=False) as output:
        temporary = Path(output.name)
        output.write(content)
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return 'Wrote'


def run(cache, out=None, *, reflections=None, analysis_dir=None, replace=False, verbose=True):
    """Export the cache and its sibling layers and return the HTML path."""
    cache = Path(cache)
    output = Path(out) if out is not None else cache.with_name('room3d.html')
    if output.suffix.lower() != '.html':
        raise ValueError('--out must be an .html file')
    directory = Path(analysis_dir) if analysis_dir is not None else cache.parent
    names = ('body_roles.json', 'occlusion_map.json', 'loss_map.json')
    layers = [read_json(directory / name) for name in names]
    for data in layers:
        if data is not None:
            check_report(data)
    info, arrays = load(cache, 'pos', 'kind', 'base_pos', 'base_rot')
    for name, data in zip(names, layers):
        if data is not None:
            check_inputs(directory / name, info, data)
    roles, optical, loss = layers
    reflection_data = read_json(Path(reflections)) if reflections is not None else None
    if reflections is not None and reflection_data is None:
        raise FileNotFoundError(reflections)
    payload = room_payload(info, arrays, roles, optical, loss, reflection_data)
    content = render(payload)
    action = write_html(output, content, replace)
    if verbose:
        print(f'{action} {output} ({len(content):,} bytes)')
        if payload['missing']:
            print('Missing analysis layers: ' + ', '.join(payload['missing']))
    return output


def main(*, priority=lower_priority):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('cache', type=Path, help='cache.npz with analysis JSON files beside it')
    parser.add_argument('--reflections', type=Path, help='Optional reflection_map.py JSON for this room')
    parser.add_argument('--out', type=Path, help='HTML path (default: room3d.html beside cache.npz)')
    parser.add_argument('--replace', action='store_true', help='Update an existing HTML with a dated backup')
    args = parser.parse_args()
    if args.out is not None and args.out.suffix.lower() != '.html':
        parser.error('--out must be an .html file')
    priority()
    try:
        run(args.cache, args.out, reflections=args.reflections, replace=args.replace)
    except (OSError, ValueError) as error:
        parser.exit(1, f'{error}\n')


if __name__ == '__main__':
    main()
