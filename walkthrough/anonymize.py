"""Replace device, base station and receiver identifiers in shareable reports."""

from itertools import count
import json
from pathlib import Path
import re

from . import (body_names, body_roles, driver_log, findings, light_planes, loss_map, occlusion_map, role_map, room3d,
               timeline_page, tool_identity)
from .verdicts import restore_recoveries
from .replay import interruptible
from .report import (OTHER_RUN_ROOM, REPORTS, STATION_SERIAL, OldReport, base_labels, html_page, letters, run_digest,
                     shared_session, unnumbered, verifies, write_json, write_page)

SERIAL = re.compile(r'LH[RB]-[0-9A-Z_-]+|OHDG-[0-9A-Z_-]*', re.IGNORECASE)
SLOT = re.compile(r'(?: slot |/)\d+$', re.IGNORECASE)
DATA_URI = re.compile(r'data:text/javascript;base64,[0-9A-Za-z+/=]+')
ROOM_DATA = re.compile(r'(<script id="room-data" type="application/json">)(.*?)(</script>)', re.DOTALL)
RECEIVER_FIELDS = {'receiver', 'dongle', 'receiver_slot'}
DEVICE_FIELDS = {'device', 'head_device', 'devices'}
NAME_MAPS = {'devices': 'Tracker', 'bases': 'Base', 'stations': 'Base'}
# Labels this module gives out. Outside the roster they are kept only in files this module stamped as
# anonymized whose digest still verifies, so an edited file or a label-shaped original name is replaced.
# "Base 2", the older label of a base station without a known channel, is not one of them: it gets a letter.
LABEL = re.compile(r'(?:Tracker \d+|Base ch \d+[a-z]*|(?-i:Base [A-Z]{1,2}\b)|Receiver [A-Z]+)', re.IGNORECASE)
RECEIVER_MAPS = {'doorman_receivers', 'receiver_curve_checks', 'receiver_directions'}
# Both fields come straight from the recording. Match the whole name, including any version or side.
HARDWARE = re.compile(r'hmd|controller|tracker|generic_tracker|tracking_reference', re.I | re.ASCII)
MODEL = re.compile(
    r'(?:HTC )?VIVE(?: Tracker(?: (?:[123]\.0|\([23]\.0\)|2018|\(2018\)|Pro|PVT|MV|Pro MV|3\.0 MV))?'
    r'| Controller(?: (?:MV|Pro|2018|\(2018\)))?| Wand| Pro(?: 2| MV)?| MV| Cosmos Elite)?'
    r'|Tundra Tracker|(?:Valve )?Index(?: HMD| Headset| Controller(?: (?:Left|Right|\(Left\)|\(Right\)))?)?|Utah MP'
    r'|Knuckles(?: (?:Left|Right)(?: EV3\.0)?)?|(?:Bigscreen )?Beyond(?: 2e?)?|(?:Meta |Oculus )?Quest(?: ?[23]S?| Pro)?'
    r'|Synthetic (?:headset|hand)|Demo (?:headset|wand|puck)|Sensor', re.I | re.ASCII)
UNKNOWN_MODEL = 'Unknown model'
# Fixed wording a shared 3D room may carry. Everything else in it is rebuilt from typed values.
ROOM_ROLES = body_roles.ROLES | {'unknown', 'static / not worn'}
NO_PATH = ' Not enough data to display a replay path.'
FLOOR_FALLBACK = 'Floor source not kept in this shared report.'
FLOOR_NOTES = frozenset(note + suffix for suffix in ('', NO_PATH) for note in (
    'Floor from the body-role analysis.', 'Floor field in the replay room solve.',
    'Lowest sustained foot-like tracker height.', 'Fallback: head 80th-percentile height minus 1.60 m.',
    'Floor could not be estimated.', 'Body-role floor unavailable. Display floor estimated from scene extents.',
    FLOOR_FALLBACK))
SIGNALS = {
    'samples': ('Missing motion samples',
                'Missing / (received + missing) motion samples with a position and gaps up to 0.2 s.'),
    'exchanges': ('Failed radio exchanges', 'Failed / attempted exchanges.'),
}
SIGNAL_NOTE = re.compile(
    r'(?:Missing / \(received \+ missing\) motion samples with a position and gaps up to 0\.2 s\.'
    r'|Failed / attempted exchanges, averaged over (?:\d{1,6}(?:\.\d{1,6})? s|rolling) windows by '
    r'(?:time on the simulated route|fresh pose time)\.)'
    r'(?: The demo maps wireless data along the simulated route, including the replay gap\.)?')
REFLECTION_NOTE = re.compile(
    r'(?:No confirmed surface\. Candidate locations are shown\. |No reflection candidates\. '
    r'|Incomplete reflection data\. )?(?:None found\. No reflections JSON supplied\.'
    r'|None found in the supplied reflections JSON\.'
    r'|Station alignment could not be verified\. Reflection coordinates are shown as supplied\.'
    r'|Too few station constraints to verify alignment\. Reflection coordinates are shown as supplied\.'
    r'|Reflection overlay unavailable because the station frames disagree\.'
    r'|Aligned using \d{1,4} shared stations \(max residual \d{1,6}\.\d cm\)\.)')
REFLECTION_FALLBACK = 'Reflection notes are not kept in this shared report.'
HIT_LABEL = re.compile(r'Surface \d{1,6} · estimated bounce point|Horizontal reflection candidate \d{1,6}'
                       r'|Contact candidate · sensor location \d{1,6}|Device location with reflected hits')
MISSING_LAYERS = ('Body roles', 'Optical coverage', 'Radio loss')


def device_labels(devices):
    return {serial: f'Tracker {i}' for i, serial in enumerate(dict.fromkeys(devices), 1)}


def build_mapping(info, loss):
    label = device_labels([*info.get('device_order', ()), *info['devices']])
    label.update(base_labels(info['stations'], info['channels']))
    return {**receiver_labels(loss), **label}


def receiver_labels(loss):
    label = {}
    receivers = set(loss['doorman_receivers'])
    for row in loss['devices'].values():
        receivers.update((row.get('receiver') or '').split(' / '))
        receivers.update(row['receiver_curve_checks'])
        later = row.get('later_receiver') or {}
        if later:
            receivers.add(later['dongle'])
            receivers.update(dongle for _, dongle in later.get('others', []))
    # Recognize both the driver's labeled slots and older serial/slot notation.
    receiver_ids = sorted({SLOT.sub('', name).upper() for name in receivers if name})
    for i, serial in enumerate(receiver_ids, 1):
        label.setdefault(serial, f'Receiver {letters(i)}')
    return label


def _serial_like(name):
    """Tell a name that can be searched for in text from an ordinary word or number."""
    return len(name) >= 6 and any(c.isdigit() for c in name) and not name.replace('.', '').isdecimal()


def _report_mapping(folder):
    """Derive fresh aliases from the device roster and measured channels on every export."""
    body = folder / 'body_roles.json'
    optical = folder / 'occlusion_map.json'
    radio = folder / 'loss_map.json'
    labels = receiver_labels(json.loads(radio.read_bytes())) if radio.exists() else {}
    if body.exists():
        def order(name):
            number = re.fullmatch(r'Tracker ([0-9]{1,9})', name)
            return (int(number[1]) if number else 0, name)

        labels.update(device_labels(sorted(json.loads(body.read_bytes())['devices'], key=order)))
    if optical.exists():
        bases = json.loads(optical.read_bytes())['bases']
        labels.update(base_labels(list(bases), [row.get('channel') for row in bases.values()]))
    return labels


def apply(out_dir, mapping, *, shared_recording=None, data=None):
    """Replace identifiers in the report data, then rebuild the pages from it.

    Names are replaced in the fields that hold them. Finished page text and scripts are never searched, so a
    device with an ordinary word as its name cannot change them.
    """
    # A comparison or a catalog summary is built in memory from selected report
    # fields. No private intermediate file or imported page enters its output.
    out = Path(out_dir) if out_dir is not None else None
    if out and not mapping:
        mapping = _report_mapping(out)
    labels = {serial.upper(): label for serial, label in mapping.items()}
    used = set(labels.values())
    documents, trusted = {}, [False]  # whether the document being redacted carries a verified stamp
    if data is None:
        for path in sorted(out.glob('*.json')):
            documents[path] = json.loads(path.read_bytes())
        session = documents.get(out / 'body_roles.json', {}).get('session_id', '')
        room_path = out / 'room3d.html'
        room = None
        runs = {item.get('run_id') for item in documents.values()}
        if room_path.exists():
            match = ROOM_DATA.search(room_path.read_text(encoding='utf-8'))
            room = json.loads(match[2]) if match else {}
            # The page must be this run's own, unedited. A page copied in from another run or edited by hand
            # is refused rather than shared. Files from several runs are refused by the report set check.
            if len(runs) == 1 and (None in runs or room.get('run_id') not in runs
                                   or not verifies(room_path, session)):
                raise OldReport(OTHER_RUN_ROOM)
        stamped = {path: _stamped(path, item, item.get('session_id', '')) for path, item in documents.items()}
        room_stamped = room is not None and _stamped(room_path, room, session)
        # Reserve the labels of stamped data, so new labels never collide with them.
        for item in [*(item for path, item in documents.items() if stamped[path]), *([room] if room_stamped else [])]:
            used.update(LABEL.findall(json.dumps(item, allow_nan=False)))
        # Reserve the replay's letters before a live log or the order of events can claim them.
        # Only actual serials go through this path. Label-shaped input still needs a verified stamp.
        from .compare import own_labels

        reports = [documents.get(out / f'{stem}.json', {}) for stem in REPORTS]
        for station, label in own_labels(reports).items():
            if STATION_SERIAL.fullmatch(station) and label not in used:
                labels.setdefault(station.upper(), label)
                used.add(label)
    names = sorted(filter(_serial_like, labels), key=len, reverse=True)
    embedded = re.compile('|'.join([*map(re.escape, names), SERIAL.pattern]), re.IGNORECASE)
    tracked = {name: label for name, label in labels.items() if not label.startswith('Receiver ')}
    generators = {
        'Tracker': (f'Tracker {i}' for i in count(1)),
        'Base': (f'Base {unnumbered(i)}' for i in count(1)),
        'Receiver': (f'Receiver {letters(i)}' for i in count(1)),
    }

    def label_name(name, kind):
        # Roster names always get fresh aliases. A label no roster name holds survives only in stamped data.
        if (trusted[0] and LABEL.fullmatch(name) and name.upper() not in labels
                and name.upper() not in {label.upper() for label in labels.values()}):
            return name
        name = name.upper()
        if name not in labels:
            labels[name] = next(label for label in generators[kind] if label not in used)
            used.add(labels[name])
        return labels[name]

    def label_match(match):
        kind = {'LHB': 'Base', 'OHD': 'Receiver'}.get(match[0][:3].upper(), 'Tracker')
        return label_name(match[0], kind)

    def plain(text):
        return tracked.get(text.upper()) or embedded.sub(label_match, text)

    def receiver(text):
        parts = []
        for part in text.split(' / '):
            slot = SLOT.search(part)
            serial = part[:slot.start()] if slot else part
            parts.append((label_name(serial, 'Receiver') if serial else '') + (slot[0] if slot else ''))
        return ' / '.join(parts)

    def redact(value, field=None):
        if field == 'model':
            return value if isinstance(value, str) and MODEL.fullmatch(value) else UNKNOWN_MODEL
        if field == 'hardware_class':
            return value if isinstance(value, str) and HARDWARE.fullmatch(value) else 'unknown'
        if field == 'role':
            if value in (*role_map.ROLES, 'unknown role'):
                return value
            return body_roles.placement(value)
        if field in ('guess', 'confirmed_role'):
            if field == 'confirmed_role' and value is None:
                return None
            return value if value == 'static / not worn' else body_roles.placement(value)
        if field == body_names.FIELD:
            return body_names.valid(value)
        if field == 'thirds':
            return [redact(item, 'guess') if item is not None else None for item in room3d.rows(value)]
        if field == 'alternatives':
            return [[body_roles.placement(pair[0]), room3d.number(pair[1])]
                    for pair in room3d.rows(value) if isinstance(pair, (list, tuple)) and len(pair) == 2]
        if isinstance(value, dict):
            if field == 'later_receiver':
                value = {key: item for key, item in value.items() if key != 'time'}
            if field == 'roles':
                return {key: redact(row, 'role_group') for key, row in value.items() if key in role_map.ROLES}
            if field == 'role_group':
                # Here the device map contains placement labels, not measurement records.
                return {key: redact(item, 'placements' if key == 'devices' else key) for key, item in value.items()}
            if field == 'placements':
                return {label_name(key, 'Tracker'): redact(label, 'guess') for key, label in value.items()}
            if field in NAME_MAPS:
                return {label_name(key, NAME_MAPS[field]): redact(item) for key, item in value.items()}
            # An invalid assignment must not silently turn into a guessed placement.
            if value.get('confirmed_role') is not None and body_roles.placement(value['confirmed_role']) == 'unknown':
                value = dict(value, confirmed_role=None, guess='unknown')
            return {receiver(key) if field in RECEIVER_MAPS else key: redact(item, key) for key, item in value.items()}
        if isinstance(value, list):
            if field == 'others':
                # Retain the pair shape for older reports and repeated exports, without the connection time.
                return [[None, redact(dongle, 'dongle')] for _, dongle in value]
            items = interruptible(value, 128) if len(value) >= 128 else value
            return [redact(item, field if isinstance(item, str) else None) for item in items]
        if isinstance(value, str):
            if field in DEVICE_FIELDS and value:
                return label_name(value, 'Tracker')
            if field == 'base' and value:
                return label_name(value, 'Base')
            return receiver(value) if field in RECEIVER_FIELDS else plain(value)
        return value

    def report_data(data):
        # Older reports without a replay start could store raw event timestamps.
        replay = data.get('replay')
        if replay and replay.get('recording_offset_s') is None:
            replay['events_per_minute'] = []
            for row in replay.get('timeline', []) + replay.get('slow_runframe', []):
                row['t'] = None
            for group in replay.get('rejections', {}).get('groups', []):
                for run in group.get('runs', []):
                    run['t'] = None
        if shared_recording is not None:
            data['recording'] = shared_recording
            for field in ('inputs', 'driver_sidecar', 'receiver_log'):
                data.pop(field, None)
        tool_identity.share(data)
        for log in ('current', 'previous'):
            if isinstance(data.get(log), dict):
                data[log].pop('clock_s', None)  # the time of day of the live log's first minute
        return redact(data)

    def shared_room(room, run):
        """Rebuild the 3D room from the fields the viewer draws: typed values, fresh labels and fixed wording.

        Every name in it is labelled as untrusted, so an ID no roster names gets a fresh label even in a
        stamped page. Path IDs come first, so a reflection hit on the same device gets the same label.
        """
        trusted[0] = False
        number, vector, obj, rows = room3d.number, room3d.vector, room3d.obj, room3d.rows

        def device(value):
            return label_name(str(value), 'Tracker') if value not in (None, '') else None

        def cell(row):
            return [value if type(value) is bool else number(value) for value in rows(row)]

        def count_of(value):
            return int(value) if number(value) is not None else 0

        paths = []
        for row in map(obj, rows(room.get('paths'))):
            role = row.get('role')
            paths.append({'id': label_name(str(row.get('id', '')), 'Tracker'),
                          'role': role if isinstance(role, str) and role in ROOM_ROLES else 'Unassigned',
                          'confidence': number(row.get('confidence')), 'samples': count_of(row.get('samples')),
                          'segments': [[number(value, 0.) for value in rows(segment)]
                                       for segment in rows(row.get('segments'))]})
        bases = {}
        for key, row in obj(room.get('bases')).items():
            row = obj(row)
            turn = [vector(line) for line in rows(row.get('rotation'))]
            channel = row.get('channel')
            bases[label_name(key, 'Base')] = {
                'position': vector(row.get('position')) or [0, 0, 0],
                'rotation': turn if len(turn) == 3 and None not in turn else [[1, 0, 0], [0, 1, 0], [0, 0, 1]],
                'channel': channel if type(channel) is int else 0}
        coverage = obj(room.get('coverage'))
        shaded = {}
        for key, row in obj(coverage.get('bases')).items():
            row = obj(row)
            blockers = []
            for blocker in map(obj, rows(row.get('blockers'))):
                if (position := vector(blocker.get('position'))) is None:
                    continue
                confidence = blocker.get('confidence')
                blockers.append({'position': position,
                                 'confidence': confidence if confidence in ('probable', 'weak') else 'weak',
                                 'shadow': number(blocker.get('shadow')), 'lit': number(blocker.get('lit')),
                                 'targetSeen': number(blocker.get('targetSeen')),
                                 'depth': vector(blocker.get('depth'), 2),
                                 'devices': [device(name) for name in rows(blocker.get('devices'))]})
            shaded[label_name(key, 'Base')] = {'cells': [cell(line) for line in rows(row.get('cells'))],
                                               'lit': count_of(row.get('lit')),
                                               'shadow': count_of(row.get('shadow')), 'blockers': blockers}
        radio = obj(room.get('radio'))
        signals = []
        for signal in map(obj, rows(radio.get('signals'))):
            if (kind := signal.get('id')) not in SIGNALS:
                continue
            label, fallback = SIGNALS[kind]
            note = signal.get('note')
            signals.append({'id': kind, 'label': label,
                            'devices': {device(name): [cell(line) for line in rows(cells)]
                                        for name, cells in obj(signal.get('devices')).items()},
                            'note': note if isinstance(note, str) and SIGNAL_NOTE.fullmatch(note) else fallback})
        layer = obj(room.get('reflections'))
        surfaces, hits, names = [], [], {}
        for i, surface in enumerate(map(obj, rows(layer.get('surfaces'))), 1):
            names.setdefault(str(surface.get('label')), f'Surface {i}')
            surfaces.append({'label': f'Surface {i}',
                             'hull': [point for raw in rows(surface.get('hull')) if (point := vector(raw)) is not None],
                             'looks': number(surface.get('looks')), 'hits': number(surface.get('hits')),
                             'facing': None})
        for hit in map(obj, rows(layer.get('hits'))):
            if (position := vector(hit.get('position'))) is None:
                continue
            label = str(hit.get('label'))
            origin, dot, kind = label.rpartition(' \u00b7 ')
            if dot and origin.startswith('Surface '):
                label = names.setdefault(origin, f'Surface {len(names) + 1}') + dot + kind
            shared = {'position': position, 'label': label if HIT_LABEL.fullmatch(label) else 'Reflection candidate'}
            if 'hits' in hit:
                shared['hits'] = number(hit.get('hits'), 0)
            if 'device' in hit:
                shared['device'] = device(hit.get('device'))
            hits.append(shared)
        bounds = [vector(corner) for corner in rows(room.get('bounds'))]
        floor_note, reflection_note = room.get('floorNote'), layer.get('note')
        recording = shared_recording if shared_recording is not None else plain(str(room.get('recording', '')))
        return {'schema_version': room3d.SCHEMA_VERSION, 'recording': recording,
                'duration': number(room.get('duration'), 0),
                'bounds': bounds if len(bounds) == 2 and None not in bounds else [[-1, 0, -1], [1, 2, 1]],
                'floorNote': floor_note if floor_note in FLOOR_NOTES else FLOOR_FALLBACK,
                'bases': bases, 'paths': paths,
                'coverage': {'size': number(coverage.get('size'), .2), 'bases': shaded},
                'radio': {'size': number(radio.get('size'), .25), 'signals': signals},
                'reflections': {'surfaces': surfaces, 'hits': hits,
                                'aligned': layer.get('aligned') is True,
                                'complete': layer.get('complete') is True and isinstance(layer.get('hits'), list)
                                and isinstance(layer.get('surfaces'), list) and len(hits) == len(layer['hits']),
                                'note': reflection_note if isinstance(reflection_note, str)
                                and REFLECTION_NOTE.fullmatch(reflection_note) else REFLECTION_FALLBACK},
                'missing': [name for name in MISSING_LAYERS if name in rows(room.get('missing'))],
                'anonymized': True, 'run_id': run}

    if data is not None:
        result = redact(data)
        if SERIAL.search(json.dumps(result, allow_nan=False)):
            raise RuntimeError('An identifier remains in the summary. Export stopped.')
        return result

    runs = {data.get('run_id') for data in documents.values()}
    for path, data in list(documents.items()):
        trusted[0] = stamped[path]
        private = data.get('anonymized') is not True
        data = report_data(data)
        data['anonymized'] = True
        # Stamps were checked above with the ID each file came with. A copy leaves with its own ID, so it
        # cannot be matched to the private report by that. A copy that is shared again keeps the ID it has.
        if private and isinstance(data.get('session_id'), str):
            data['session_id'] = shared_session(data['session_id'])
        documents[path] = data
    session = documents.get(out / 'body_roles.json', {}).get('session_id', '')
    restore_recoveries(documents.get(out / 'timeline.json'), documents.get(out / 'driver_log.json', {}).get('replay'))
    if len(runs) == 1 and None not in runs:
        # Recomputed from the redacted files, so the shared digest never depends on a replaced name.
        # Files from several runs keep their own digests, and the report set check still refuses them.
        run = run_digest(session, {path.stem: data for path, data in documents.items()})
        for data in documents.values():
            data['run_id'] = run
    for path, data in documents.items():
        write_json(path, data)
    documents = {path.stem: data for path, data in documents.items()}

    if (out / 'timeline.html').exists() and 'timeline' not in documents:
        raise ValueError('Timeline data missing. Rebuild the report before sharing.')
    if (out / 'role_map.html').exists() and 'role_map' not in documents:
        raise ValueError('Body-part map data missing. Rebuild the report before sharing.')
    _render_pages(out, documents)
    if room is not None:
        room = shared_room(room, documents.get('body_roles', {}).get('run_id'))
        write_page(room_path, room3d.render(room), documents.get('body_roles', {}).get('session_id', ''))

    if (out / 'index.html').exists() and 'driver_log' in documents:
        findings.write_index(out / 'index.html', documents['driver_log']['recording'])
    # Fresh labels can coincide with the previous export's identifiers.
    assigned = {label.upper() for label in used}
    originals = [name for name in names if name not in assigned]
    known = re.compile('|'.join(map(re.escape, originals)) or r'(?!)', re.IGNORECASE)
    # Regex searches hold the interpreter. Overlap by the longest literal or the
    # five characters sufficient to detect either serial prefix and its required suffix.
    overlap = max(5, max(map(len, originals), default=0))
    block = max(32768, overlap)
    for path in sorted((*out.glob('*.json'), *out.glob('*.html'))):
        text = DATA_URI.sub('', path.read_text(encoding='utf-8'))
        for start in interruptible(range(0, len(text), block), 1):
            end = start + block + overlap
            if known.search(text, start, end) or SERIAL.search(text, start, end):
                raise RuntimeError(f'An identifier is still in {path.name}. The report was not anonymized.')


def _stamped(path, data, session):
    return data.get('anonymized') is True and verifies(path, session)


def _render_pages(out, documents):
    renderers = {
        'timeline': (timeline_page.TITLE, timeline_page.render),
        'body_roles': (body_roles.TITLE, body_roles.render),
        'driver_log': (driver_log.TITLE, driver_log.render),
        'light_planes': (light_planes.TITLE, light_planes.render),
        'loss_map': (loss_map.TITLE, lambda data: loss_map.session_page(documents, short_stations=False)),
        'occlusion_map': (occlusion_map.TITLE, lambda data: occlusion_map.render(data, short_stations=False)),
        'role_map': (role_map.TITLE, lambda data: role_map.render(data, short_stations=False)),
    }
    for stem, (title, render) in renderers.items():
        path = out / f'{stem}.html'
        if path.exists() and stem in documents:
            data = documents[stem]
            write_page(path, html_page(title, data['recording'], render(data)), data.get('session_id', ''))
