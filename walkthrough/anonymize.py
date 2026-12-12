"""Replace device, base station and receiver identifiers in shareable reports."""

from itertools import count
import json
from pathlib import Path
import re

from . import body_roles, loss_map, occlusion_map, room3d
from .report import html_page

SERIAL = re.compile(r'LH[RB]-[0-9A-F]{8}|OHDG-[0-9A-Z_-]*', re.IGNORECASE)
SLOT = re.compile(r'(?: slot |/)\d+$', re.IGNORECASE)
ROOM_DATA = re.compile(r'(<script id="room-data" type="application/json">)(.*?)(</script>)', re.DOTALL)
RECEIVER_FIELDS = {'receiver', 'dongle', 'receiver_slot'}
RECEIVER_MAPS = {'doorman_receivers', 'receiver_curve_checks', 'receiver_directions'}


def _letters(index):
    chars = []
    while index:
        index, remainder = divmod(index - 1, 26)
        chars.append(chr(ord('A') + remainder))
    return ''.join(reversed(chars))


def build_mapping(info, loss):
    devices = info.get('device_order', info['devices'])
    label = {serial: f'Tracker {i}' for i, serial in enumerate(devices, 1)}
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


def apply(out_dir, mapping, *, shared_recording=None):
    """Redact identifiers in the report bundle's UTF-8 JSON and HTML files."""
    out = Path(out_dir)
    labels = {serial.upper(): label for serial, label in mapping.items()}
    used = set(labels.values())
    generators = {
        'LHR': (f'Tracker {i}' for i in count(1)),
        'LHB': (f'Base {i}' for i in count(1)),
        'OHD': (f'Receiver {_letters(i)}' for i in count(1)),
    }

    def label_serial(match):
        serial = match[0].upper()
        if serial not in labels:
            labels[serial] = next(label for label in generators[serial[:3]] if label not in used)
            used.add(labels[serial])
        return labels[serial]

    def receiver(text):
        parts = []
        for part in text.split(' / '):
            slot = SLOT.search(part)
            serial = part[:slot.start()] if slot else part
            label = labels.get(serial.upper()) or SERIAL.sub(label_serial, serial)
            parts.append(label + (slot[0] if slot else ''))
        return ' / '.join(parts)

    def redact(value, field=None):
        if isinstance(value, dict):
            key_label = receiver if field in RECEIVER_MAPS else lambda key: SERIAL.sub(label_serial, key)
            return {key_label(key): redact(item, key) for key, item in value.items()}
        if isinstance(value, list):
            if field == 'others':
                return [[redact(at), redact(dongle, 'dongle')] for at, dongle in value]
            return [redact(item, field) for item in value]
        if isinstance(value, str):
            return receiver(value) if field in RECEIVER_FIELDS else SERIAL.sub(label_serial, value)
        return value

    def report_data(data):
        if shared_recording is not None:
            data['recording'] = shared_recording
            for field in ('inputs', 'driver_sidecar', 'receiver_log'):
                data.pop(field, None)
        return redact(data)

    documents = {}
    for path in sorted(out.glob('*.json')):
        data = report_data(json.loads(path.read_bytes()))
        path.write_text(json.dumps(data, allow_nan=False, separators=(',', ':')) + '\n', encoding='utf-8')
        documents[path.stem] = data

    renderers = {
        'body_roles': (body_roles.TITLE, body_roles.render),
        'loss_map': (loss_map.TITLE, lambda data: loss_map.render(data, short_stations=False)),
        'occlusion_map': (occlusion_map.TITLE, lambda data: occlusion_map.render(data, short_stations=False)),
    }
    for path in sorted(out.glob('*.html')):
        if path.stem in renderers and path.stem in documents:
            title, render = renderers[path.stem]
            data = documents[path.stem]
            path.write_text(html_page(title, data['recording'], render(data)), encoding='utf-8')
        else:
            text = path.read_bytes().decode('utf-8')
            if path.name == 'room3d.html':
                text = ROOM_DATA.sub(lambda match: match[1] + room3d.script_json(report_data(json.loads(match[2])))
                                     + match[3], text)
            path.write_bytes(SERIAL.sub(label_serial, text).encode('utf-8'))
