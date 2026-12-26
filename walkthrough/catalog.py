"""Opt-in local recording library. Linked reports are read-only."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta
import json
import math
import os
from pathlib import Path
import re
import stat
from tempfile import NamedTemporaryFile
import time
from uuid import uuid4
import zipfile

from . import anonymize, capture_scan, extract, inventory, jumps, replay, report, saved, verdicts, wear
from .body_roles import ROLES
from .safe_tree import TemporaryFolder


def default_folder():
    return replay._local_appdata() / 'Walkthrough' / 'Reports' / 'catalog'


def build_label(info):
    if info:
        with replay.open_text(info) as stream:
            match = re.search(r'^openhouse\s+v?(\d{1,6}\.\d{1,6}\.\d{1,6}(?:-[a-f0-9]{7,40})?)\b',
                              stream.read(4096), re.I | re.M)
            if match:
                return match[1]
    return None


def capture_start(name, duration):
    """Local time of the first report, from the name that openhouse gave the file."""
    # Some builds add a number that keeps two recordings started in the same second apart.
    stamp = re.search(r'recording-(\d{8}-\d{6})(?:-\d{1,20})?(-last)?\.', name, re.I)
    if stamp:
        try:
            value = datetime.strptime(stamp[1], '%Y%m%d-%H%M%S')
        except ValueError:
            return None
        return value - timedelta(seconds=duration if stamp[2] else 0)
    return None


def capture_time(name, duration):
    value = capture_start(name, duration)
    return value and value.isoformat(timespec='seconds')


def number(value):
    return type(value) in (int, float) and math.isfinite(value)


MAP_ERRORS = {
    'rooms': 'Expected a nonempty list of rooms.',
    'bases': 'Expected a list of base stations.',
    'serial': 'Expected an integer base station serial.',
    'position': 'A base position needs three finite coordinates.',
    'orientation': 'A base quaternion needs four finite components.',
    'norm': 'A base orientation must be a nonzero unit quaternion.',
    'structure': 'Invalid room or base station structure.',
}


def map_error(path):
    """Return a path-free diagnostic for the first invalid room or base pose."""
    def vector(value, length):
        return isinstance(value, list) and len(value) == length and all(map(number, value))

    try:
        rooms = json.loads(path.read_bytes())['rooms']
        if not isinstance(rooms, list) or not rooms:
            return MAP_ERRORS['rooms']
        for room in rooms:
            if not isinstance(room['bases'], list):
                return MAP_ERRORS['bases']
            for base in room['bases']:
                pose = base['pose']
                if type(base['serial']) is not int:
                    return MAP_ERRORS['serial']
                if not vector(pose.get('position'), 3):
                    return MAP_ERRORS['position']
                rotation = pose.get('orientation')
                if not vector(rotation, 4):
                    return MAP_ERRORS['orientation']
                # Allow rounding when a saved map serializes a unit quaternion.
                if not math.isclose(math.hypot(*rotation), 1.0, abs_tol=1e-5):
                    return MAP_ERRORS['norm']
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError):
        return MAP_ERRORS['structure']
    return None


def invalid_map(entry):
    return any(item.get('map_invalid') for item in entry['copies'])


def map_reason(entry):
    # Only fixed diagnostics may reach the anonymous list and export.
    reasons = {item.get('map_invalid_reason') for item in entry['copies'] if item.get('map_invalid')}
    return ' '.join(text for text in MAP_ERRORS.values() if text in reasons) or 'Check the saved map before replay.'


def inspect(source, room=None, cancel=None):
    """Use the replay intake rules. Never replay a recording just to catalog it."""
    source = replay.local_path(source)
    with TemporaryFolder(prefix='walkthrough-catalog-') as scratch:
        try:
            inputs = replay.intake(source, scratch=Path(scratch), room_override=room, cancel=cancel)
        except replay.MissingRoom:
            inputs = None
        path = inputs.recording if inputs else source
        before = path.stat()
        # One pass gives the device names, the times and the hash of the file.
        found = capture_scan.scan(path, (lambda: replay.check_cancel(cancel)) if cancel else None)
        if found.start is None:
            raise replay.InputError('No usable recording timestamps. Choose a finished recording.')
        # Match the report's first positive timestamp and inclusive final bin.
        duration = (max(0, int((found.last_positive - found.start) / extract.BIN)) + 1) * extract.BIN
        names = dict.fromkeys(found.serials)
        digest = found.sha256
        after = path.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise replay.InputError('The recording changed. Wait for it to close and try again.')
        origin = 'missing'
        if inputs:
            origin = 'embedded' if source.suffix.lower() == '.zip' else 'current' if inputs.room_note else 'beside'
        info = inputs and inputs.info
        if not info and (nearby := replay.local_path(path.with_name('info.txt'))).is_file():
            info = nearby
        binding = dict(source=str(source), map_sha256=extract.sha256(inputs.room) if inputs else None, map_source=origin,
                       build=build_label(info))
        if inputs and (reason := map_error(inputs.room)):
            binding.update(map_invalid=True, map_invalid_reason=reason)
        aliases = anonymize.device_labels(names)
        return digest, dict(capture_time=capture_time((inputs and inputs.original_name) or path.name, duration),
                            duration_s=round(duration, 6), devices=list(aliases.values())), binding, aliases


def valid_binding(item):
    if not (isinstance(item, dict) and isinstance(item.get('source'), str)
            and item.keys() <= {'source', 'map_source', 'map_sha256', 'build', 'map_invalid', 'map_invalid_reason',
                                'report', 'worst_intervals'}
            and item.get('map_source') in ('embedded', 'current', 'beside', 'missing')
            and isinstance(item.get('map_invalid', False), bool)
            and isinstance(item.get('map_invalid_reason', ''), str)
            and all(k in item and isinstance(item[k], (str, type(None))) for k in ('map_sha256', 'build'))
            and ('report' not in item or isinstance(item['report'], str))):
        return False
    rows = item.get('worst_intervals', [])
    return isinstance(rows, list) and all(
        isinstance(row, dict) and row.keys() <= {'device', 'role', 'metric', 'start_s', 'duration_s', 'missing'}
        and isinstance(row.get('role'), (str, type(None)))
        and isinstance(row.get('device'), str) and isinstance(row.get('metric'), str)
        and all(row.get(k) is None or number(row[k]) for k in ('start_s', 'duration_s', 'missing'))
        for row in rows)


def valid_entry(key, entry):
    return (re.fullmatch('[0-9a-f]{64}', key) and isinstance(entry, dict)
            and entry.keys() - {'confirmed_roles'} == {'capture_time', 'duration_s', 'map_mismatch', 'devices', 'copies'}
            and isinstance(entry.get('confirmed_roles', {}), dict)
            and all(device and isinstance(role, str) and role in ROLES
                    for device, role in entry.get('confirmed_roles', {}).items())
            and isinstance(entry['capture_time'], (str, type(None)))
            and number(entry.get('duration_s')) and isinstance(entry.get('map_mismatch'), bool)
            and isinstance(entry.get('devices'), list) and all(isinstance(x, str) for x in entry['devices'])
            and isinstance(entry.get('copies'), list) and all(map(valid_binding, entry['copies'])))


FORMAT = 'walkthrough.catalog'
VERSION = 2
REPORT_FILES = inventory.DATA | inventory.PAGES | {'compare.json', 'compare.html', 'radio_history.json',
                                                  'radio_history.html'}
LIBRARY_CONFLICT = 'Choose a report folder outside the private library (session catalog).'
REPORT_CONFLICT = 'This is a report folder. Choose a separate catalog folder for the private library.'
EMPTY_REPORT = 'Choose a new or empty folder so private files stay separate.'


def _library_header(path):
    """The library writer puts its format before the potentially large list of sessions."""
    if not replay._physical_entry(path, stat.S_ISREG):
        return False
    try:
        with path.open('rb') as stream:
            header = stream.read(4096)
    except OSError:
        return False
    return re.search(rb'"format"\s*:\s*"' + re.escape(FORMAT.encode()) + rb'"', header) is not None


def check_report_folder(folder, *, require_empty=False):
    """Comparison output already requires a new folder. Other writers can reuse an empty one."""
    folder = physical_path(folder)
    if os.path.lexists(folder / 'sessions.json') or any(_library_header(p / 'sessions.json') for p in folder.parents):
        raise replay.InputError(LIBRARY_CONFLICT)
    if not require_empty:
        return
    try:
        with os.scandir(folder) as entries:
            if next(entries, None) is not None:
                raise replay.InputError(EMPTY_REPORT)
    except FileNotFoundError:
        pass
    except OSError as error:
        raise replay.InputError(EMPTY_REPORT) from error


def conflict(kind):
    raise replay.InputError(f'Location conflict with {kind}. Choose a separate catalog or comparison folder.')


def physical_path(path):
    """Check every component before resolving, including ancestors of missing paths."""
    path = Path(path).expanduser().absolute()
    if not path.is_absolute() or replay._remote_drive(path) or str(path).startswith('//'):
        conflict('a network or UNC path')
    current = Path(path.anchor)
    for name in path.parts[1:]:
        if name == '..':
            current = current.parent
            continue
        if os.name == 'nt' and (':' in name or name.endswith((' ', '.')) or replay.reserved_name(name)):
            conflict('an ambiguous Windows path')
        current /= name
        try:
            info = current.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            conflict('a link or junction')
    return replay.local_path(current)


def recording_zip(path):
    """Read only the central directory. Even a partial report may hold an original."""
    try:
        with zipfile.ZipFile(path) as archive:
            return any(item.filename.lower().endswith(replay.CAPTURE_SUFFIXES) for item in archive.infolist())
    except (OSError, ValueError, zipfile.BadZipFile, NotImplementedError):
        conflict('an unreadable ZIP')


def check_contents(directory, *, descend, forbid_catalog=False):
    """Inspect direct evidence in ancestors and the entire destination tree, without following links."""
    if inventory.scratch_folder(directory):
        conflict('a Walkthrough scratch folder')
    try:
        children = list(directory.iterdir())
    except FileNotFoundError:
        return []
    pending = []
    for child in children:
        name = child.name.lower()
        if forbid_catalog and name == 'sessions.json' and (descend or _library_header(child)):
            raise replay.InputError(LIBRARY_CONFLICT)
        if name in inventory.SCRATCH_MARKERS:
            conflict('a Walkthrough scratch folder')
        if name in REPORT_FILES:
            if not forbid_catalog:
                raise replay.InputError(REPORT_CONFLICT)
            conflict('a report folder')
        if not descend and not name.endswith((*replay.CAPTURE_SUFFIXES, '.zip')):
            continue
        if replay._physical_entry(child, stat.S_ISDIR):
            if descend:
                pending.append(child)
        elif not replay._physical_entry(child, stat.S_ISREG):
            try:
                child.lstat()
            except FileNotFoundError:
                continue  # A concurrent publisher removed its temporary file.
            conflict('a link, junction or unreadable entry')
        elif name.endswith(replay.CAPTURE_SUFFIXES):
            conflict('a recording folder (.lhraw)')
        elif name.endswith('.zip') and recording_zip(child):
            conflict('a recording folder (report ZIP)')
    return pending


def check_location(folder, *, forbid_catalog=False):
    """Check only the actual write destination and its surroundings."""
    folder = physical_path(folder or default_folder())
    saved.check_output(folder)
    for parent in folder.parents:
        check_contents(parent, descend=False, forbid_catalog=forbid_catalog)
    pending = [folder]
    while pending:
        directory = pending.pop()
        pending.extend(check_contents(directory, descend=True, forbid_catalog=forbid_catalog))
    return folder


def check_library(folder):
    """A folder typed after --catalog must hold a library. Without one the run would quietly apply nothing."""
    if not (Path(folder) / 'sessions.json').is_file():
        raise replay.InputError('No private library in that folder. Check the path given with --catalog.')


def existing(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not replay._physical_entry(path, stat.S_ISREG) or info.st_nlink != 1:
        raise replay.InputError(f'Cannot safely replace {path.name}. Choose a new catalog folder.')
    return path.read_bytes()


def unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError('Duplicate JSON field.')
    return fields


def load_catalog(folder, *, writing=True):
    """Writers check the folder they replace. Readers only need a local, readable file."""
    message = 'Unverifiable sessions.json. Choose a supported catalog or rebuild in a new folder.'
    if writing:
        path = physical_path(folder or default_folder()) / 'sessions.json'
    else:
        path = replay.local_path(Path(folder or default_folder()) / 'sessions.json')
    # Windows briefly denies access while another writer replaces the file. Wait that out.
    for attempt in range(41):
        try:
            if writing:
                original = existing(path)
            else:
                original = path.read_bytes() if replay._physical_entry(path, stat.S_ISREG) else None
                if original is None and path.exists():
                    raise replay.InputError(message)
            break
        except PermissionError as error:
            if attempt == 40:
                raise replay.InputError('Unverifiable sessions.json. File locked or inaccessible. '
                                        'Retry when available.') from error
            time.sleep(.025)
    if original is None:
        return dict(format=FORMAT, version=VERSION, id=uuid4().hex, sessions={}), None
    return parse(original), original


def parse(original):
    """Validate the stored bytes of sessions.json."""
    message = 'Unverifiable sessions.json. Choose a supported catalog or rebuild in a new folder.'
    try:
        library = json.loads(original, object_pairs_hook=unique_fields)
        valid = (isinstance(library, dict) and library.keys() == {'format', 'version', 'id', 'sessions'}
                 and library['format'] == FORMAT and type(library['version']) is int and library['version'] == VERSION
                 and isinstance(library['id'], str) and re.fullmatch('[0-9a-f]{32}', library['id'])
                 and isinstance(library['sessions'], dict)
                 and all(valid_entry(k, v) for k, v in library['sessions'].items()))
    except (ValueError, RecursionError, OverflowError) as error:
        raise replay.InputError(message) from error
    if not valid:
        raise replay.InputError(message)
    return library


def read(folder):
    library, _ = load_catalog(folder, writing=False)
    return library['sessions']


@contextmanager
def writer(folder):
    """Serialize read-modify-replace. The OS releases ownership even if a writer exits early."""
    if os.name == 'nt':
        import msvcrt

        # A byte-range lock dies with its process. A leftover lock file never blocks the catalog.
        try:
            fd = os.open(folder / '.sessions.lock', os.O_CREAT | os.O_RDWR | os.O_BINARY | os.O_NOINHERIT)
        except OSError as error:
            raise replay.InputError('Cannot open the catalog lock file. Choose another catalog folder.') from error
        try:
            deadline = time.monotonic() + 5
            while True:
                try:
                    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                    break
                except OSError as error:
                    if time.monotonic() >= deadline:
                        raise replay.InputError('Catalog busy. Retry or choose another folder.') from error
                    time.sleep(.025)
            try:
                yield
            finally:
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        finally:
            os.close(fd)
    else:
        import fcntl

        fd = os.open(folder, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)


@contextmanager
def edit(folder):
    folder = check_location(folder)
    load_catalog(folder)  # Refuse a foreign or unsupported file before creating the lock.
    folder.mkdir(parents=True, exist_ok=True)
    with writer(folder):
        document, original = load_catalog(folder)
        yield document['sessions']
        text = json.dumps(document, indent=2, allow_nan=False)
        check_location(folder)
        publish(folder / 'sessions.json', (text + '\n').encode(), original)


def publish(path, data, original):
    """Create without clobbering a late arrival. Only replace the snapshot validated for this edit."""
    handle = NamedTemporaryFile('wb', dir=path.parent, delete=False)
    temporary = Path(handle.name)
    try:
        with handle:
            handle.write(data)
        if original is not None:
            if existing(path) != original:
                raise replay.InputError(f'{path.name} changed. Reload the catalog before saving.')
            # Windows readers may briefly deny replacement while copying a snapshot.
            for attempt in range(21):
                try:
                    temporary.replace(path)
                    break
                except PermissionError as error:
                    if attempt == 20 or getattr(error, 'winerror', None) not in (5, 32):
                        raise
                    time.sleep(.025)
                    if existing(path) != original:
                        raise replay.InputError('Catalog changed. Retry the operation.') from error
        else:
            try:
                if os.name == 'nt':
                    temporary.rename(path)  # Windows rename fails if the destination exists.
                else:
                    path.hardlink_to(temporary)
                    temporary.unlink()
            except FileExistsError as error:
                raise replay.InputError(f'{path.name} already exists. Reload the catalog before saving.') from error
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def select(entries, prefix):
    keys = [key for key in entries if prefix and key.startswith(prefix.lower())]
    if len(keys) != 1:
        raise replay.InputError('Choose a unique recording hash or prefix from catalog list.')
    return keys[0]


def input_hash(body, key):
    return ((body.get('inputs') or {}).get(key) or {}).get('sha256')


def check_recording(body, digest):
    if body.get('anonymized') or input_hash(body, 'recording') != digest:
        raise replay.InputError('The private report does not match this recording. Check its recording hash.')


def check_binding(body, digest, binding):
    # A catalog binding records exact input provenance, independent of A/B room comparison.
    check_recording(body, digest)
    if (room := input_hash(body, 'source_room')) and room != binding['map_sha256']:
        raise replay.InputError('The source map file does not match this report. Check the catalog binding.')


def report_devices(body):
    devices = body.get('devices')
    if not isinstance(devices, dict) or not all(
            name and isinstance(row, dict)
            and all(row.get(k) is None or isinstance(row[k], str) for k in ('confirmed_role', 'guess'))
            for name, row in devices.items()):
        raise report.OldReport('Invalid device list in the linked report. Check the Body report.')
    return devices


def intervals(reports, aliases):
    body, radio, _, _, driver = reports
    jumping = jumps.devices(driver['replay']) or {}
    worst = []
    for name, device in report_devices(body).items():
        label = aliases.setdefault(name, f'Tracker {len(aliases) + 1}')
        role = device.get('confirmed_role') or device.get('guess')
        losses = [row for row in wear.counted(driver['replay']) if row['device'] == name]
        if losses:
            loss = max(losses, key=lambda row: verdicts.lasted(row, driver['replay'], radio.get('duration_s')))
            worst.append(dict(device=label, role=role, metric='tracking loss',
                              start_s=wear.lost_from(driver['replay'], loss), duration_s=wear.lost_seconds(loss)))
        if name in jumping and jumping[name]['large_jumps']:
            # Without the size: a library that an older version still has to read takes no new field.
            worst.append(dict(device=label, role=role, metric='position jump',
                              start_s=jumping[name]['largest_jumps'][0]['recording_s'], duration_s=None))
        width, off = radio['time_bin_s'], wear.spans(driver['replay'], name)
        bins = [row for row in radio['devices'].get(name, {}).get('time_counts', [])
                if not any(a <= row[0] * width and (row[0] + 1) * width <= b for a, b, _ in off)]
        if bins and (peak := max(bins, key=lambda row: row[2]))[2]:
            start = peak[0] * width
            worst.append(dict(device=label, role=role, metric='missing samples', start_s=start,
                              duration_s=min(width, radio['duration_s'] - start), missing=peak[2]))
    return worst


def apply_roles(body, entries):
    """Apply only this recording's private confirmations to a newly built or verified in-memory report."""
    if body.get('anonymized') or not entries:
        return
    key = input_hash(body, 'recording')
    for device, role in entries.get(key, {}).get('confirmed_roles', {}).items():
        if device in body['devices'] and role in ROLES:
            body['devices'][device]['confirmed_role'] = role


def add(folder, source, *, room=None, report_dir=None, cancel=None, confirmation=None):
    check_location(folder)  # Refuse a report folder before extracting a ZIP. edit() rechecks before writing.
    # Inputs follow the replay intake rules: local disks only, links followed to their local target.
    source = replay._path_key(replay.local_path(source))
    key, metadata, binding, aliases = inspect(source, room, cancel)
    if not report_dir:
        stem = replay._capture_stem(source.name) or source.stem
        candidate = source.with_name(stem + '-walkthrough')
        if (replay._physical_entry(candidate, stat.S_ISDIR)
                and replay._physical_entry(candidate / 'body_roles.json', stat.S_ISREG)):
            report_dir = candidate
    if report_dir:
        report_dir = replay._path_key(replay.local_path(report_dir))
        reports = inventory.report_set(report_dir)
        try:
            check_binding(reports[0], key, binding)
            binding.update(report=str(report_dir), worst_intervals=intervals(reports, aliases))
            if not valid_binding(binding):
                raise report.OldReport('Invalid intervals in the linked report. Check the report and try again.')
        except (AttributeError, TypeError, KeyError, IndexError, ArithmeticError) as error:
            raise report.OldReport('Malformed linked report. Check the report and try again.') from error
    with edit(folder) as library:
        duplicate = key in library
        entry = library.setdefault(key, dict(**metadata, copies=[]))
        if confirmation is not None:
            device, role = confirmation
            if not report_dir or device not in report_devices(reports[0]) or device not in aliases or role not in ROLES:
                raise replay.InputError('Choose a tracker and a placement from this recording.')
            entry.setdefault('confirmed_roles', {})[device] = role
        copies = entry['copies']
        same = [item for item in copies if all(item[k] == binding[k] for k in ('source', 'map_sha256', 'build'))]
        existing = next((item for item in same if item.get('report') == binding.get('report')), None)
        if existing is None:
            existing = next((item for item in same if 'report' not in item), None)
        if existing is not None:
            existing.update(binding)
        elif not same or report_dir:
            copies.append(binding)
        # Interval labels use recording order, independent of the report's own display order.
        roles = {aliases[d]: role for d, role in entry.get('confirmed_roles', {}).items() if d in aliases}
        for item in copies:
            for row in item.get('worst_intervals', []):
                if row['device'] in roles:
                    row['role'] = roles[row['device']]
        if not entry['capture_time']:
            entry['capture_time'] = metadata['capture_time']
        entry['map_mismatch'] = _map_mismatch(copies)
        replay.check_cancel(cancel)
    return key, entry, duplicate


def _map_mismatch(copies):
    return len({item['map_sha256'] for item in copies if item['map_sha256']}) > 1


def unlink(folder, prefix, directory):
    """Forget every binding to this report without requiring it to exist."""
    target = Path(directory)
    with edit(folder) as library:
        key = select(library, prefix)
        entry = library[key]
        matches = [item for item in entry['copies'] if 'report' in item
                   and Path(item['report']) in (target, target.absolute())]
        if not matches:
            raise replay.InputError('No matching report link. Use the path shown by catalog list.')
        for item in matches:
            del item['report']
            item.pop('worst_intervals', None)
            # Another report of the same file stays linked, so this copy's room map no longer matters.
            if any(other['source'] == item['source'] and 'report' in other for other in entry['copies']):
                entry['copies'].remove(item)
        entry['map_mismatch'] = _map_mismatch(entry['copies'])
    return key, entry


def local_entry(value, kind):
    """Stored paths are hints. Never resolve them or traverse a reparse point or network share."""
    path = Path(value)
    if (not path.is_absolute() or str(path).startswith(('//', '\\\\')) or '..' in path.parts
            or (os.name == 'nt' and any(':' in part or part.endswith((' ', '.')) or replay.reserved_name(part)
                                       for part in path.parts[1:]))
            or replay._remote_drive(path)):
        return None
    if (all(replay._physical_entry(p, stat.S_ISDIR) for p in reversed(path.parents))
            and replay._physical_entry(path, kind)):
        return path
    return None


def linked_report(key, item):
    """A stale or malformed link never disables other entries."""
    try:
        folder = local_entry(item['report'], stat.S_ISDIR)
        if folder:
            reports = inventory.report_set(folder)
            check_binding(reports[0], key, item)
            if report_devices(reports[0]):
                return reports
    except (OSError, ValueError, TypeError, AttributeError, KeyError, IndexError, ArithmeticError, RecursionError):
        pass
    return None


QUIET_NS = 120 * 10**9  # a file changed in the last two minutes may still be written: never remember its hash


def copy_status(key, entry, cancel=None, known=None):
    """Count distinct physical copies with matching recording bytes.

    Every source is hashed on every call. A caller that asks again and again, like the app's library page, can
    pass one dict as known: the hash of a file is then remembered for as long as its place, size and
    modified time stay the same, and the file was not changed in the last two minutes. Only pass it for
    showing the list. What is exported or compared is always read again."""
    verified, stale = set(), []
    for path in sorted({Path(item['source']) for item in entry['copies']}):
        replay.check_cancel(cancel)
        try:
            if local_entry(path, stat.S_ISREG):
                file_id = inventory.identity(path)
                if file_id in verified:
                    continue
                info = path.stat()
                mark = str(path), replay.file_signature(info)
                if known is not None and mark in known:
                    digest = known[mark]
                elif path.suffix.lower() == '.zip':
                    digest = inventory.member_hash(path, cancel)
                elif replay._capture_stem(path.name):
                    digest = extract.sha256(path, cancel)
                else:
                    digest = None
                if (known is not None and digest and mark not in known
                        and time.time_ns() - info.st_mtime_ns > QUIET_NS
                        and replay.file_signature(path.stat()) == mark[1]):
                    known[mark] = digest
                if digest == key:
                    verified.add(file_id)
                    continue
        except (OSError, ValueError, OverflowError):
            pass
        stale.append(str(path))
    return len(verified), stale


def status(key, entry, cancel=None, *, on_report=None, known=None):
    """Check the copies and linked reports of one recording. cut_off is only there, and true, when a
    verified report says the recording was cut off: the library file itself does not store it.
    known: see copy_status."""
    count, stale = copy_status(key, entry, cancel, known)
    reports = {}
    cut = False
    for item in entry['copies']:
        if 'report' in item:
            replay.check_cancel(cancel)
            linked = linked_report(key, item)
            reports[item['report']] = linked is not None
            if linked is not None:
                cut = cut or linked[0].get('cut_off') is True
                if on_report:
                    on_report(item['report'], linked)
    state = dict(copies=count, stale_sources=stale,
                 unverifiable_reports=[path for path, valid in reports.items() if not valid])
    if cut:
        state['cut_off'] = True
    return state


def warning(state):
    sources, reports = len(state['stale_sources']), len(state['unverifiable_reports'])
    if sources or reports:
        return f'unverifiable sources: {sources}, unverifiable reports: {reports}'
    return ''


ROLE = re.compile(r'(?:(?:left|right) )?(?:foot|knee|waist|chest|elbow|hand|head)')


def summary(entries, first=1):
    """Project onto a text-only allowlist. Never copy catalog fields wholesale.

    Sessions are numbered from first, so one entry shown alone keeps its number from the full list."""
    rows = []
    for number, (key, entry) in enumerate(entries.items(), first):
        state = status(key, entry)
        row = dict(session=number, duration_s=float(entry['duration_s']), device_count=len(entry['devices']),
                   copies=state['copies'], stale_sources=len(state['stale_sources']),
                   unverifiable_reports=len(state['unverifiable_reports']), map_mismatch=entry['map_mismatch'],
                   map_invalid=invalid_map(entry), reports=len({c['report'] for c in entry['copies'] if 'report' in c}))
        if message := warning(state):
            row['warning'] = message
        if state.get('cut_off'):
            row['cut_off'] = True
        if row['map_invalid']:
            row['map_invalid_reason'] = map_reason(entry)
        row['map_sources'] = sorted({item['map_source'] for item in entry['copies']
                                     if item['map_source'] in ('embedded', 'beside', 'current', 'missing')})
        row['worst_intervals'] = []
        # Shared devices get a per-session letter and their body role, never a tracker number: a report's
        # anonymized tracker numbers come from its own roster, so a number here could name another device.
        letters = {}
        for item in entry['copies']:
            if item.get('report') in state['unverifiable_reports']:
                continue
            for interval in item.get('worst_intervals', []):
                if interval['metric'] in ('tracking loss', 'position jump', 'missing samples'):
                    letter = letters.setdefault(interval['device'], anonymize.letters(len(letters) + 1))
                    role = interval.get('role')
                    row['worst_intervals'].append(dict(
                        device_ref=f'session {number} device {letter}',
                        role=role if isinstance(role, str) and ROLE.fullmatch(role) else 'unknown role',
                        metric=interval['metric'],
                        **{key: float(interval[key]) for key in ('start_s', 'duration_s', 'missing')
                           if interval.get(key) is not None}))
        rows.append(row)
    return json.dumps(anonymize.apply(None, {}, data=rows), allow_nan=False, indent=2) + '\n'


def run(args):
    folder = args.catalog or default_folder()
    if args.operation == 'disk':
        inventory.display(args.paths)
    elif args.operation == 'add':
        key, entry, duplicate = add(folder, args.source, room=args.room, report_dir=args.report)
        print('Duplicate recording' if duplicate else 'Added recording', '' if args.anonymize else key)
        if entry['map_mismatch']:
            print('WARNING: map mismatch. This recording has been seen with different room maps.')
        if invalid_map(entry):
            print('WARNING: this recording has an invalid room map on file.', map_reason(entry))
        if any(item['map_source'] == 'missing' for item in entry['copies']):
            print('A copy lacks a matching room map. Supply one before replay.')
        state = status(key, entry)
        if message := warning(state):
            print(message)
        if state.get('cut_off'):
            print(replay.CUT_OFF_CARD)
    elif args.operation == 'unlink':
        key, entry = unlink(folder, args.hash, args.report)
        print('Removed report link from catalog.')
        if message := warning(status(key, entry)):
            print(message)
    else:
        entries = read(folder)
        if args.operation == 'show':
            key = select(entries, args.hash)
            if args.anonymize:
                print(summary({key: entries[key]}, list(entries).index(key) + 1))
            else:
                detail = entries[key].copy()
                state = status(key, detail)
                detail.update(state)
                if message := warning(state):
                    detail['warning'] = message
                detail['bindings'] = entries[key]['copies']
                print(json.dumps({key: detail}, indent=2))
        elif args.anonymize:
            print(summary(entries))
        else:
            print('Hash          Capture time          Seconds  Devices  Reports')
            for key, entry in sorted(entries.items(), key=lambda item: item[1]['capture_time'] or '', reverse=True):
                stamp = entry['capture_time'] or 'unknown'
                flags = ' MAP MISMATCH' if entry['map_mismatch'] else ''
                if invalid_map(entry):
                    flags += ' INVALID MAP'
                state = status(key, entry)
                if state.get('cut_off'):
                    flags += ' CUT OFF'
                if message := warning(state):
                    flags += ' ' + message
                links = ', '.join(c['report'] for c in entry['copies'] if 'report' in c)
                print(f"{key[:12]}  {stamp:19} {entry['duration_s']:8.2f}  {len(entry['devices']):7}  "
                      f"{links}{flags}")


def add_command(commands):
    parser = commands.add_parser('catalog', help='keep a private local recording catalog or inspect disk use')
    parser.set_defaults(action=run)
    parser.add_argument('--catalog', type=Path, metavar='DIR')
    operations = parser.add_subparsers(dest='operation', required=True)
    for name in ('add', 'list', 'show', 'unlink', 'disk'):
        command = operations.add_parser(name)
        command.add_argument('--catalog', type=Path, default=argparse.SUPPRESS, metavar='DIR')
        if name in ('show', 'unlink'):
            command.add_argument('hash', help='recording SHA-256 or unique prefix')
        if name in ('add', 'list', 'show'):
            command.add_argument('--anonymize', action='store_true', help='omit private details')
        if name == 'add':
            command.add_argument('source', type=Path)
            command.add_argument('--report', type=Path, help='link the matching private report folder')
            command.add_argument('--room', type=Path)
        elif name == 'unlink':
            command.add_argument('--report', required=True, type=Path, help='report path shown by catalog list')
        elif name == 'disk':
            command.add_argument('paths', type=Path, nargs='+')
