"""Replace device, base station and receiver identifiers in shareable reports."""

from itertools import count
import json
from pathlib import Path
import re

from . import body_roles, driver_log, findings, light_planes, loss_map, occlusion_map, room3d, timeline_page
from .report import html_page

SERIAL = re.compile(r'LH[RB]-[0-9A-Z_-]+|OHDG-[0-9A-Z_-]*', re.IGNORECASE)
SLOT = re.compile(r'(?: slot |/)\d+$', re.IGNORECASE)
DATA_URI = re.compile(r'data:text/javascript;base64,[0-9A-Za-z+/=]+')
ROOM_DATA = re.compile(r'(<script id="room-data" type="application/json">)(.*?)(</script>)', re.DOTALL)
RECEIVER_FIELDS = {'receiver', 'dongle', 'receiver_slot'}
DEVICE_FIELDS = {'device', 'head_device', 'devices'}
NAME_MAPS = {'devices': 'Tracker', 'bases': 'Base', 'stations': 'Base'}
# Labels this module gives out. They are kept only in data this module already stamped as anonymized,
# so anonymizing twice changes nothing while a label-shaped original name is still replaced.
LABEL = re.compile(r'(?:Tracker \d+|Base(?: ch)? \d+|Receiver [A-Z]+)', re.IGNORECASE)
RECEIVER_MAPS = {'doorman_receivers', 'receiver_curve_checks', 'receiver_directions'}


def _letters(index):
    chars = []
    while index:
        index, remainder = divmod(index - 1, 26)
        chars.append(chr(ord('A') + remainder))
    return ''.join(reversed(chars))


def device_labels(devices):
    return {serial: f'Tracker {i}' for i, serial in enumerate(dict.fromkeys(devices), 1)}


def build_mapping(info, loss):
    label = device_labels([*info.get('device_order', ()), *info['devices']])
    label.update({station: f'Base ch {channel}' if channel else f'Base {i}'
                  for i, (station, channel) in enumerate(zip(info['stations'], info['channels']), 1)})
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


def apply(out_dir, mapping, *, shared_recording=None):
    """Replace identifiers in the report data, then rebuild the pages from it.

    Names are replaced in the fields that hold them. Finished page text and scripts are never searched, so a
    device with an ordinary word as its name cannot change them.
    """
    out = Path(out_dir)
    labels = {serial.upper(): label for serial, label in mapping.items()}
    used = set(labels.values())
    # Reserve the labels of data anonymized before, so new labels never collide with them.
    for path in out.glob('*.json'):
        text = path.read_text(encoding='utf-8')
        if json.loads(text).get('anonymized') is True:
            used.update(LABEL.findall(text))
    trusted = [False]  # whether the document being redacted was stamped by this module
    names = sorted(filter(_serial_like, labels), key=len, reverse=True)
    embedded = re.compile('|'.join([*map(re.escape, names), SERIAL.pattern]), re.IGNORECASE)
    tracked = {name: label for name, label in labels.items() if not label.startswith('Receiver ')}
    generators = {
        'Tracker': (f'Tracker {i}' for i in count(1)),
        'Base': (f'Base {i}' for i in count(1)),
        'Receiver': (f'Receiver {_letters(i)}' for i in count(1)),
    }

    def label_name(name, kind):
        if trusted[0] and LABEL.fullmatch(name):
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

    documents = {}
    for path in sorted(out.glob('*.json')):
        data = json.loads(path.read_bytes())
        trusted[0] = data.get('anonymized') is True
        data = report_data(data)
        data['anonymized'] = True
        path.write_text(json.dumps(data, allow_nan=False, separators=(',', ':')) + '\n', encoding='utf-8')
        documents[path.stem] = data

    if (out / 'timeline.html').exists() and 'timeline' not in documents:
        raise ValueError('Timeline data missing. Rebuild the report before sharing.')
    _render_pages(out, documents)
    path = out / 'room3d.html'
    if path.exists():
        room = json.loads(ROOM_DATA.search(path.read_text(encoding='utf-8'))[2])
        trusted[0] = room.get('anonymized') is True
        if trusted[0]:
            used.update(LABEL.findall(json.dumps(room)))
        layer = reflection_data(room.pop('reflections'))
        room = report_data(room)
        room['anonymized'] = True
        room['reflections'] = layer
        path.write_bytes(room3d.render(room))

    if (out / 'index.html').exists() and 'driver_log' in documents:
        findings.write_index(out / 'index.html', documents['driver_log']['recording'])
    known = re.compile('|'.join(map(re.escape, names)) or r'(?!)', re.IGNORECASE)
    for path in sorted((*out.glob('*.json'), *out.glob('*.html'))):
        text = DATA_URI.sub('', path.read_text(encoding='utf-8'))
        if known.search(text) or SERIAL.search(text):
            raise RuntimeError(f'An identifier is still in {path.name}. The report was not anonymized.')


def _render_pages(out, documents):
    renderers = {
        'timeline': (timeline_page.TITLE, timeline_page.render),
        'body_roles': (body_roles.TITLE, body_roles.render),
        'driver_log': (driver_log.TITLE, driver_log.render),
        'light_planes': (light_planes.TITLE, light_planes.render),
        'loss_map': (loss_map.TITLE, lambda data: loss_map.render(data, short_stations=False)),
        'occlusion_map': (occlusion_map.TITLE, lambda data: occlusion_map.render(data, short_stations=False)),
    }
    for stem, (title, render) in renderers.items():
        path = out / f'{stem}.html'
        if path.exists() and stem in documents:
            data = documents[stem]
            path.write_text(html_page(title, data['recording'], render(data)), encoding='utf-8')
