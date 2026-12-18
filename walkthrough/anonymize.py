"""Replace device, base station and receiver identifiers in shareable reports."""

from itertools import count
import json
from pathlib import Path
import re

from . import body_roles, driver_log, findings, light_planes, loss_map, occlusion_map, role_map, room3d, timeline_page
from .report import html_page, verifies, write_json, write_page

SERIAL = re.compile(r'LH[RB]-[0-9A-Z_-]+|OHDG-[0-9A-Z_-]*', re.IGNORECASE)
SLOT = re.compile(r'(?: slot |/)\d+$', re.IGNORECASE)
DATA_URI = re.compile(r'data:text/javascript;base64,[0-9A-Za-z+/=]+')
ROOM_DATA = re.compile(r'(<script id="room-data" type="application/json">)(.*?)(</script>)', re.DOTALL)
RECEIVER_FIELDS = {'receiver', 'dongle', 'receiver_slot'}
DEVICE_FIELDS = {'device', 'head_device', 'devices'}
NAME_MAPS = {'devices': 'Tracker', 'bases': 'Base', 'stations': 'Base'}
# Labels this module gives out. Outside the roster they are kept only in files this module stamped as
# anonymized whose digest still verifies, so an edited file or a label-shaped original name is replaced.
LABEL = re.compile(r'(?:Tracker \d+|Base(?: ch)? \d+[a-z]*|Receiver [A-Z]+)', re.IGNORECASE)
RECEIVER_MAPS = {'doorman_receivers', 'receiver_curve_checks', 'receiver_directions'}


def _letters(index):
    chars = []
    while index:
        index, remainder = divmod(index - 1, 26)
        chars.append(chr(ord('A') + remainder))
    return ''.join(reversed(chars))


def device_labels(devices):
    return {serial: f'Tracker {i}' for i, serial in enumerate(dict.fromkeys(devices), 1)}


def base_labels(stations, channels):
    """Base labels by channel, kept distinct when bases share a channel (a, b, ...)."""
    names = [f'Base ch {ch}' if type(ch) is int and ch > 0 else f'Base {i}'
             for i, ch in enumerate(channels, 1)]
    counts = {name: names.count(name) for name in names}
    seen = {}
    for i, name in enumerate(names):
        if counts[name] > 1:
            seen[name] = seen.get(name, 0) + 1
            names[i] = f'{name}{_letters(seen[name]).lower()}'
    return dict(zip(stations, names))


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
        label.setdefault(serial, f'Receiver {_letters(i)}')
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
        if room_path.exists():
            room = json.loads(ROOM_DATA.search(room_path.read_text(encoding='utf-8'))[2])
        stamped = {path: _stamped(path, item, item.get('session_id', '')) for path, item in documents.items()}
        room_stamped = room is not None and _stamped(room_path, room, session)
        # Reserve the labels of stamped data, so new labels never collide with them.
        for item in [*(item for path, item in documents.items() if stamped[path]), *([room] if room_stamped else [])]:
            used.update(LABEL.findall(json.dumps(item, allow_nan=False)))
    names = sorted(filter(_serial_like, labels), key=len, reverse=True)
    embedded = re.compile('|'.join([*map(re.escape, names), SERIAL.pattern]), re.IGNORECASE)
    tracked = {name: label for name, label in labels.items() if not label.startswith('Receiver ')}
    generators = {
        'Tracker': (f'Tracker {i}' for i in count(1)),
        'Base': (f'Base {i}' for i in count(1)),
        'Receiver': (f'Receiver {_letters(i)}' for i in count(1)),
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
        if isinstance(value, dict):
            if field in NAME_MAPS:
                return {label_name(key, NAME_MAPS[field]): redact(item) for key, item in value.items()}
            return {receiver(key) if field in RECEIVER_MAPS else key: redact(item, key) for key, item in value.items()}
        if isinstance(value, list):
            if field == 'others':
                return [[redact(at), redact(dongle, 'dongle')] for at, dongle in value]
            return [redact(item, field if isinstance(item, str) else None) for item in value]
        if isinstance(value, str):
            if field in DEVICE_FIELDS and value:
                return label_name(value, 'Tracker')
            if field == 'base' and value:
                return label_name(value, 'Base')
            return receiver(value) if field in RECEIVER_FIELDS else plain(value)
        return value

    def report_data(data):
        if shared_recording is not None:
            data['recording'] = shared_recording
            for field in ('inputs', 'driver_sidecar', 'receiver_log'):
                data.pop(field, None)
        return redact(data)

    def reflection_data(layer):
        # The reflections layer comes from another program, so none of its own text is kept.
        surfaces = {}
        for i, surface in enumerate(layer['surfaces'], 1):
            surfaces.setdefault(surface['label'], f'Surface {i}')
            surface.update(label=f'Surface {i}', facing=None)
        for hit in layer['hits']:
            origin, dot, kind = hit['label'].rpartition(' \u00b7 ')
            if dot and origin.startswith('Surface '):
                hit['label'] = surfaces.setdefault(origin, f'Surface {len(surfaces) + 1}') + dot + kind
            if hit.get('device') is not None:
                hit['device'] = label_name(str(hit['device']), 'Tracker')
        return layer

    if data is not None:
        result = redact(data)
        if SERIAL.search(json.dumps(result, allow_nan=False)):
            raise RuntimeError('An identifier remains in the summary. Export stopped.')
        return result

    for path, data in list(documents.items()):
        trusted[0] = stamped[path]
        data = report_data(data)
        data['anonymized'] = True
        write_json(path, data)
        documents[path] = data
    documents = {path.stem: data for path, data in documents.items()}

    if (out / 'timeline.html').exists() and 'timeline' not in documents:
        raise ValueError('Timeline data missing. Rebuild the report before sharing.')
    if (out / 'role_map.html').exists() and 'role_map' not in documents:
        raise ValueError('Body-part map data missing. Rebuild the report before sharing.')
    _render_pages(out, documents)
    path = room_path
    if room is not None:
        trusted[0] = room_stamped
        layer = reflection_data(room.pop('reflections'))
        # Path IDs are device names, even when absent from the body roster.
        path_ids = [label_name(row['id'], 'Tracker') for row in room['paths']]
        room = report_data(room)
        for row, label in zip(room['paths'], path_ids):
            row['id'] = label
        room['anonymized'] = True
        room['reflections'] = layer
        write_page(path, room3d.render(room), documents.get('body_roles', {}).get('session_id', ''))

    if (out / 'index.html').exists() and 'driver_log' in documents:
        findings.write_index(out / 'index.html', documents['driver_log']['recording'])
    # Fresh labels can coincide with the previous export's identifiers.
    assigned = {label.upper() for label in used}
    originals = [name for name in names if name not in assigned]
    known = re.compile('|'.join(map(re.escape, originals)) or r'(?!)', re.IGNORECASE)
    for path in sorted((*out.glob('*.json'), *out.glob('*.html'))):
        text = DATA_URI.sub('', path.read_text(encoding='utf-8'))
        if known.search(text) or SERIAL.search(text):
            raise RuntimeError(f'An identifier is still in {path.name}. The report was not anonymized.')


def _stamped(path, data, session):
    return data.get('anonymized') is True and verifies(path, session)


def _render_pages(out, documents):
    renderers = {
        'timeline': (timeline_page.TITLE, timeline_page.render),
        'body_roles': (body_roles.TITLE, body_roles.render),
        'driver_log': (driver_log.TITLE, driver_log.render),
        'light_planes': (light_planes.TITLE, light_planes.render),
        'loss_map': (loss_map.TITLE, lambda data: loss_map.render(data, short_stations=False)),
        'occlusion_map': (occlusion_map.TITLE, lambda data: occlusion_map.render(data, short_stations=False)),
        'role_map': (role_map.TITLE, lambda data: role_map.render(data, short_stations=False)),
    }
    for stem, (title, render) in renderers.items():
        path = out / f'{stem}.html'
        if path.exists() and stem in documents:
            data = documents[stem]
            write_page(path, html_page(title, data['recording'], render(data)), data.get('session_id', ''))
