"""Take in an openhouse capture and run lhtool in an isolated scratch folder."""

import ctypes
from ctypes import wintypes
from dataclasses import dataclass, replace
import hashlib
import json
import math
import os
from pathlib import Path, PureWindowsPath
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
import zlib

from . import safe_tree
from .recording import open_lhraw


CAPTURE_SUFFIXES = ('.lhraw', '.lhraw.gz')
GB = 10 ** 9
SCRATCH_BYTES_PER_HOUR = 2.2 * GB
BELOW_NORMAL = 0x00004000 if os.name == 'nt' else 0
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
RELEASES = 'https://github.com/YusufOzmen01/openhouse/releases'
REMEMBERED_ALTERNATIVE = 'Choose Search for lhtool automatically to use it.'
SELECTED_ALTERNATIVE = 'Omit --lhtool, or choose Search for lhtool automatically in the app, to use it.'
TOOL_HELP = (r'Extract a matching or newer Windows release ZIP and select apps\lhtool.exe '
             f'with --lhtool or Browse. {RELEASES}')
STEAMVR_MESSAGE = 'SteamVR is running (vrserver.exe). Exit SteamVR before replaying.'
ZIP_READ_ERROR = 'Could not read the bug-report zip. Export it again and retry.'
MISSING_LHTOOL = f'lhtool.exe was not found. The openhouse installer may not include it. {TOOL_HELP}'
CAPTURE_MESSAGE = ('lhtool could not open the recording. This lhtool may be older than the recording. '
                   'Update openhouse, or pass --lhtool with a newer lhtool.exe.')
SAVED_ROOM_NOTE = ('Room map: your current saved room, not one stored with this recording. '
                   'If you ran room setup again since, positions may not match.')
NEWER_ROOM_WARNING = ('Your saved room file is newer than this recording. '
                      'If you moved a base station since then, its position in this report may be wrong.')
EXTENDED_DRIVE = re.compile(r'^\\\\\?\\[a-z]:\\', re.I | re.ASCII)
VOLUME_ROOT = re.compile(r'^\\\\\?\\Volume\{[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\}(?=\\|$)', re.I)


class RoomChanged(RuntimeError):
    """The real room changed while the offline replay was running."""


class SteamVRRunning(RuntimeError):
    """SteamVR is active, so an offline replay cannot continue."""


class LHToolError(RuntimeError):
    """A replay failure with fixed recovery advice safe for anonymous reports."""

    def __init__(self, message, *, recovery=None):
        super().__init__(message)
        # Recovery text is written here, never taken from the tool's logs.
        self.recovery = recovery or f'Replay failed. Check the recording and room map. {TOOL_HELP}'


class InsufficientSpace(OSError):
    """The scratch volume has less than the estimated space needed."""


class RunCancelled(RuntimeError):
    """The caller cancelled before the reports were published."""


class InputError(ValueError):
    """Recovery advice containing only fixed text safe for anonymous reports."""


class MissingRoom(InputError):
    """A loose recording can still be inventoried, but cannot be replayed."""


def check_cancel(cancel):
    if cancel is not None and cancel():
        raise RunCancelled('Cancelled')


@dataclass(frozen=True)
class Inputs:
    recording: Path
    room: Path
    driver_log: Path | None = None
    room_note: str | None = None
    original_name: str | None = None
    openhouse_log: Path | None = None
    previous_log: Path | None = None
    info: Path | None = None


@dataclass(frozen=True)
class ReplayResult:
    trace: Path
    roommap: Path
    stdout: Path


def open_text(path):
    """Open driver output, including PowerShell's BOM-prefixed UTF-16 redirects."""
    with path.open('rb') as f:
        utf16 = f.read(2) in (b'\xff\xfe', b'\xfe\xff')
    return path.open(encoding='utf-16' if utf16 else 'utf-8-sig', errors='replace')


def _local_appdata():
    return Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData' / 'Local')


def _real_room():
    return Path(os.environ.get('APPDATA') or Path.home() / 'AppData' / 'Roaming') / 'lh'


def _path_key(path):
    """Compare resolved paths without dropping the extended prefix for file access."""
    return Path(str(path)[4:]) if EXTENDED_DRIVE.match(str(path)) else path


def _remote_drive(path):
    root = path.anchor
    if root.startswith('\\\\'):
        if EXTENDED_DRIVE.match(root):
            root = root[4:]  # Check the underlying drive letter for a network mapping.
        elif volume := VOLUME_ROOT.match(str(path)):
            root = volume.group() + '\\'
        else:
            return True  # UNC or another device namespace. Never query the share.
    return os.name == 'nt' and ctypes.windll.kernel32.GetDriveTypeW(root) == 4  # DRIVE_REMOTE


def local_path(path, *, _links=0):
    """Reject network paths before probing them, including mapped Windows drives."""
    message = 'Use a local disk path. Network drives, UNC paths and URLs are not supported.'
    path = Path(path).expanduser()
    name = str(path).replace('\\', '/')
    if ((os.name != 'nt' and name.startswith('//')) or
            (re.match(r'^[a-z][a-z0-9+.-]*:', name, re.I) and not re.match(r'^[a-z]:/', name, re.I))):
        raise ValueError(message)
    full = path.absolute()
    if _remote_drive(full):
        raise ValueError(message)
    # resolve() itself can open a share through a local symlink. Inspect
    # each Windows link before descending through it, including junctions.
    if os.name == 'nt':
        for part in (*reversed(full.parents), full):
            if str(part) == '\\\\?\\':  # Python 3.10 splits this from a volume GUID.
                continue
            try:
                tag = part.lstat().st_reparse_tag
            except FileNotFoundError:
                break
            if tag in (stat.IO_REPARSE_TAG_SYMLINK, stat.IO_REPARSE_TAG_MOUNT_POINT):
                if _links >= 40:
                    raise ValueError('Too many links in the local path.')
                link = os.readlink(part)
                return local_path(part.parent / link / full.relative_to(part), _links=_links + 1)
    resolved = full.resolve()
    if _remote_drive(resolved):
        raise ValueError(message)
    return resolved


def _physical_entry(path, kind):
    try:
        info = path.lstat()
    except OSError:
        return None
    if kind(info.st_mode) and not getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        return info
    return None


def _lhtool_in(folder):
    apps = folder / 'apps'
    candidate = apps / 'lhtool.exe'
    if _physical_entry(apps, stat.S_ISDIR) and _physical_entry(candidate, stat.S_ISREG):
        return candidate.resolve()
    return None


def _downloaded_lhtools(downloads):
    """Every unpacked release in Downloads, newest folder first, without following links."""
    if not _physical_entry(downloads, stat.S_ISDIR):
        return []
    releases = []
    try:
        for folder in downloads.glob('openhouse*'):
            if info := _physical_entry(folder, stat.S_ISDIR):
                releases.append((info.st_mtime_ns, folder))
    except OSError:
        return []
    found = []
    for _, folder in sorted(releases, reverse=True):
        if candidate := _lhtool_in(folder):
            found.append(candidate)
        extracts = []
        try:
            for nested in folder.iterdir():
                if info := _physical_entry(nested, stat.S_ISDIR):
                    extracts.append((info.st_mtime_ns, nested.name, nested))
        except OSError:
            continue
        for _, _, nested in sorted(extracts, reverse=True):
            if candidate := _lhtool_in(nested):
                found.append(candidate)
    return found


def _lhtool_candidates():
    """Install locations, then PATH, then unpacked Downloads releases. Nothing is launched."""
    local = _local_appdata()
    installs = [local / 'openhouse' / 'package', local / 'openhouse', local / 'Programs' / 'openhouse']
    if home := os.environ.get('OPENHOUSE_HOME'):
        installs.insert(0, Path(home))
    installs.extend(Path(os.environ[key]) / 'openhouse'
                    for key in ('ProgramFiles', 'ProgramFiles(x86)') if os.environ.get(key))
    candidates = [root / 'apps' / 'lhtool.exe' for root in installs]
    path = os.environ.get('PATH', '')
    entries = [Path(entry.strip('"')) for entry in path.split(os.pathsep) if entry.strip('"')]
    found = []
    # Python 3.10's shutil.which implicitly adds the current directory on Windows.
    for item in candidates + [entry / 'lhtool.exe' for entry in entries if entry.is_absolute()]:
        try:
            candidate = local_path(item)
        except (OSError, ValueError):
            continue
        if candidate.is_file():
            found.append((candidate, False))
    try:
        downloads = local_path(Path.home() / 'Downloads')
    except (OSError, ValueError, RuntimeError):
        downloads = None  # an unusable Downloads folder must not hide an installed tool
    if downloads is not None:
        found.extend((candidate, True) for candidate in _downloaded_lhtools(downloads))
    unique, seen = [], set()
    for candidate, downloaded in found:
        key = os.path.normcase(str(candidate))
        if key not in seen:
            seen.add(key)
            unique.append((candidate, downloaded))
    return unique


def _rank(index, build, recorded, downloaded):
    """One order for the automatic search, also shown on the app's Overview.

    Known recording version:
      0. new enough: an exact version and commit match, then clean builds newest first, then modified newest first;
      1. unknown versions, in search order;
      2. known older, newest first. Preflight stops only when this group is picked, so every candidate is older.
    Unknown recording version (loose recordings, video):
      0. install locations and PATH, in search order, as before versions were read;
      1. unpacked Downloads releases with a known version, newest first, clean first;
      2. unpacked Downloads releases of unknown version, in search order.
    """
    newest = tuple(-part for part in build.number) if build.number is not None else ()
    if recorded.number is None:
        if not downloaded:
            return 0, index
        if build.number is None:
            return 2, index
        return 1, newest, int(build.dirty), index
    if build.number is None:
        return 1, index
    if build.number >= recorded.number:
        exact = (build.number == recorded.number and build.commit and recorded.commit and build.dirty == recorded.dirty
                 and build.commit[:7].lower() == recorded.commit[:7].lower())
        return 0, (0 if exact else 1 + build.dirty), newest, index
    return 2, newest, int(build.dirty), index


def select_lhtool(candidates, recorded=None):
    """Pick from (path, downloaded) candidates without launching any. recorded is a Build or None."""
    recorded = recorded or Build()
    ranked = min((_rank(index, lhtool_build(tool), recorded, downloaded), tool, downloaded)
                 for index, (tool, downloaded) in enumerate(candidates))
    return ranked[1], ranked[2]


def find_lhtool(explicit: Path | None = None, *, anonymize=False, recorded=None) -> Path:
    """Use an explicit file, or pick among install locations, PATH and unpacked Downloads.

    recorded is the recording's Build (or its X.Y.Z version). See _rank for the order.
    """
    if explicit is not None:
        candidate = local_path(explicit)
        if candidate.is_file():
            return candidate
        raise FileNotFoundError(MISSING_LHTOOL)

    candidates = _lhtool_candidates()
    if not candidates:
        raise FileNotFoundError(MISSING_LHTOOL)
    if isinstance(recorded, str):
        recorded = Build(recorded)
    candidate, downloaded = select_lhtool(candidates, recorded)
    if downloaded and not anonymize:
        print(f'Using lhtool.exe from the unpacked openhouse release at {candidate}', file=sys.stderr)
    return candidate


def _capture_stem(name):
    for suffix in reversed(CAPTURE_SUFFIXES):
        if name.lower().endswith(suffix):
            return name[:-len(suffix)]
    return None


def _first_file(candidates):
    for candidate in candidates:
        path = local_path(candidate)
        if path.is_file():
            return path
    return None


def pair_dropped(paths: list[Path]) -> Path | Inputs:
    """Pass through a single drop or pair a recording with its explicit room map."""
    if len(paths) == 1:
        return paths[0]

    message = 'Drop one bug-report zip, or one recording together with its roommap.json.'
    if len(paths) == 2:
        try:
            recording, room = (path.resolve(strict=True) for path in paths)
        except (OSError, RuntimeError) as error:
            raise ValueError(message) from error
        if recording.name.lower() == 'roommap.json':
            recording, room = room, recording
        stem = _capture_stem(recording.name)
        if stem is not None and room.name.lower() == 'roommap.json' and recording.is_file() and room.is_file():
            sidecar = recording.with_name(stem + '.driver.jsonl.gz')
            return Inputs(recording, room, driver_log=_first_file([sidecar]))
    raise ValueError(message)


def intake(path, *, scratch: Path | None = None, cancel=None, room_override=None) -> Inputs:
    """Locate a capture and room map, or extract the selected bug-report members."""
    path = local_path(path)
    if not path.is_file():
        raise FileNotFoundError('Recording or report zip not found. Select the closed file on your local disk.')
    if path.suffix.lower() == '.zip':
        if room_override is not None:
            raise InputError('A zip uses its embedded room. Use --room only with a loose recording.')
        try:
            with zipfile.ZipFile(path) as archive:
                return _intake_zip(archive, scratch, cancel)
        except (InsufficientSpace, RunCancelled):
            raise
        except (zipfile.BadZipFile, OSError, EOFError, RuntimeError, zlib.error) as error:
            raise InputError(ZIP_READ_ERROR) from error

    stem = _capture_stem(path.name)
    if stem is None:
        raise InputError('Select an .lhraw recording or an openhouse bug-report zip.')
    folder = path.parent
    rooms = [folder / 'roommap.json', folder / 'config' / 'roommap.json']
    logs = [folder / (stem + '.driver.jsonl.gz'), folder / 'vrserver.txt', folder / 'steamvr' / 'vrserver.txt']
    if folder.name.lower() == 'recording':
        rooms.append(folder.parent / 'config' / 'roommap.json')
        logs.append(folder.parent / 'steamvr' / 'vrserver.txt')
    room = _first_file([room_override] if room_override else rooms)
    if room_override and room is None:
        raise InputError('Missing room override. Select the matching roommap.json with --room.')
    room_note = None
    if room is None:
        saved = _real_room() / 'roommap.json'
        local_path(saved)  # check the original entries for links below
        if not (_physical_entry(saved.parent, stat.S_ISDIR) and _physical_entry(saved, stat.S_ISREG)):
            raise MissingRoom('Missing roommap.json beside the recording and no usable saved room map. '
                              'Put the matching roommap.json beside the recording '
                              'or select a bug-report zip that includes config/roommap.json.')
        room = saved.resolve()
        room_note = SAVED_ROOM_NOTE
    return Inputs(path, room, _first_file(logs), room_note=room_note)


def _copy(reader, writer, cancel, digest=None):
    if cancel is None and digest is None:
        shutil.copyfileobj(reader, writer)
        return
    for chunk in iter(lambda: reader.read(1 << 20), b''):
        check_cancel(cancel)
        writer.write(chunk)
        if digest is not None:
            digest.update(chunk)


def _zip_chunks(archive, member):
    # Separate archive I/O from destination errors, including buffered writes on close.
    try:
        with archive.open(member) as reader:
            while chunk := reader.read(1 << 20):
                yield chunk
    except OSError as error:
        raise InputError(ZIP_READ_ERROR) from error


def _intake_zip(archive, scratch, cancel):
    files = [item for item in archive.infolist() if not item.is_dir()]
    names = [item.filename for item in files]
    members = dict(zip(names, files))
    captures = [item for item in names if item.startswith('recording/') and item.count('/') == 1
                and _capture_stem(item.split('/')[1])]
    if not captures:
        raise InputError('The bug-report zip is missing recording/*.lhraw. Export a bug report with a recording included.')
    if len(captures) > 1:
        raise InputError('The bug-report zip contains several recordings. Extract the intended recording and its room map.')
    room = 'config/roommap.json'
    if names.count(room) > 1:
        raise InputError('Multiple room maps in this zip. Export one report with its matching room map.')
    if room not in members:
        raise InputError('The bug-report zip is missing config/roommap.json. Export a bug report with its saved room map.')

    capture = captures[0]
    filename = capture.split('/')[1]
    if not re.fullmatch(r'[A-Za-z0-9_-][A-Za-z0-9_.-]*', filename) or PureWindowsPath(filename).is_reserved():
        raise ValueError('The recording name in the bug-report zip is invalid. Export a new report.')
    sidecar = _capture_stem(filename) + '.driver.jsonl.gz'
    logs = [(f'recording/{sidecar}', sidecar), ('steamvr/vrserver.txt', 'vrserver.txt'),
            ('steamvr/vrserver.previous.txt', 'vrserver.previous.txt')]
    log = next(((source, name) for source, name in logs if source in members), None)
    selected = [(capture, filename), (room, 'roommap.json')]
    if log is not None:
        selected.append(log)
    diagnostics = {'openhouse_log': 'logs/openhouse.txt', 'previous_log': 'steamvr/vrserver.previous.txt',
                   'info': 'info.txt'}
    extra = {field: source.split('/')[-1] for field, source in diagnostics.items() if source in members}
    selected.extend((diagnostics[field], name) for field, name in extra.items() if (diagnostics[field], name) != log)
    try:
        parent = _scratch_location(scratch)
        _require_space(parent, sum(members[name].file_size for name, _ in selected))
        target = _new_scratch(parent, 'intake-')
        for source, name in selected:
            with (target / name).open('xb') as writer:
                for chunk in _zip_chunks(archive, members[source]):
                    check_cancel(cancel)
                    writer.write(chunk)
    except InsufficientSpace:
        raise
    except OSError as error:
        raise InputError('Could not write the extracted files to the scratch folder (is the disk full?).') from error
    # A repacked report can retain the original recent-capture name only
    # in info.txt. Treat it as clock metadata, never an extraction path.
    original_name = None
    if 'info.txt' in members and not _capture_stem(filename).lower().endswith('-last'):
        with archive.open(members['info.txt']) as info:
            match = re.search(rb'^recording: (recording-\d{8}-\d{6}-last\.lhraw(?:\.gz)?)\r?$',
                              info.read(4096), re.M | re.I)
            if match:
                original_name = match[1].decode('ascii')
    return Inputs(target / filename, target / 'roommap.json', target / log[1] if log else None,
                  original_name=original_name, **{field: target / name for field, name in extra.items()})


def estimate_scratch_bytes(seconds: float) -> int:
    """Estimate replay output space, with recording and room copies counted separately."""
    return math.ceil(seconds / 3600 * SCRATCH_BYTES_PER_HOUR)


def capture_duration(path, cancel=None):
    start, end = math.inf, -math.inf
    for index, event in enumerate(open_lhraw(path)):
        if cancel is not None and index % 4096 == 0:
            check_cancel(cancel)
        if event[0] == 'report':
            timestamp = event[1]
            start, end = min(start, timestamp), max(end, timestamp)
    if start == math.inf:
        raise ValueError('The recording contains no reports. Select a recording with captured tracking data.')
    duration = end - start
    if not math.isfinite(duration):
        raise ValueError('The recording timestamps do not give a valid duration.')
    return duration


def _scratch_location(scratch):
    location = Path(scratch if scratch is not None else tempfile.gettempdir()).expanduser().resolve()
    local = _local_appdata()
    protected = [_real_room(), local / 'openhouse', local / 'openvr']
    protected.extend(Path(os.environ[key]) / 'Steam' / 'config'
                     for key in ('ProgramFiles', 'ProgramFiles(x86)') if os.environ.get(key))
    protected.extend(Path(os.environ[key]) / suffix for key, suffix in (
        ('LH_STEAM_ROOT', 'config'), ('LH_STEAM_CONFIG_DIR', ''), ('STEAMVR_PATH', 'config')) if os.environ.get(key))
    try:
        vrpaths = json.loads((local / 'openvr' / 'openvrpaths.vrpath').read_text(encoding='utf-8-sig'))
        if isinstance(vrpaths, dict) and isinstance(vrpaths.get('config'), list):
            protected.extend(Path(path) for path in vrpaths['config'] if isinstance(path, str) and path)
    except (OSError, ValueError):
        pass
    key = _path_key(location)
    if any(key.is_relative_to(_path_key(root.resolve())) for root in protected):
        raise InputError('Choose a scratch folder outside the live openhouse and SteamVR data folders.')
    return location


def _require_space(location, needed):
    existing = next(path for path in (location, *location.parents) if path.exists())
    free = shutil.disk_usage(existing).free
    if free < needed:
        raise InsufficientSpace(f'Scratch needs {needed / GB:.2f} GB but has {free / GB:.2f} GB free. '
                                'Select a drive with more space using --scratch-dir or Advanced > Choose scratch folder.')
    return free


def _new_scratch(parent, prefix):
    parent.mkdir(parents=True, exist_ok=True)
    # Inside a held Walkthrough temporary folder, the new work folder is held too.
    return Path(safe_tree.mkdtemp(prefix=prefix, dir=parent))


def _offline_env(directory):
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith(('LH_', 'OPENHOUSE_'))}
    for key, sub in (('APPDATA', 'appdata'), ('LOCALAPPDATA', 'localappdata'),
                     ('TEMP', 'temp'), ('TMP', 'temp'), ('TMPDIR', 'temp'),
                     ('LH_STEAM_ROOT', 'steam'), ('LH_STEAM_CONFIG_DIR', 'steam/config'),
                     ('STEAMVR_PATH', 'no-steamvr')):
        path = safe_tree.make_dir(directory / sub)
        env[key] = str(path)
    env.update(LH_NO_STOCK_HMD='1', LH_TELEMETRY_PORT='0', LH_NO_BASESTATION_POWER='1')
    return env


def file_signature(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns


def is_saved_room(path):
    # Intake can also find this file through a linked sidecar without a room note.
    root = _real_room()
    if not _physical_entry(root, stat.S_ISDIR):
        return False
    saved = _physical_entry(root / 'roommap.json', stat.S_ISREG)
    return saved is not None and os.path.samestat(path.stat(), saved)


def _room_snapshot(root, *, copied_room=None):
    """Guard the live files without following links or rehashing a video input."""
    snapshot = {}
    pending = [root]
    while pending:
        path = pending.pop()
        try:
            info = path.lstat()
        except FileNotFoundError:
            if path != root:
                raise
            return {}
        rel = path.relative_to(root)
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            if path == root:
                raise OSError(f'Cannot verify the real room folder through a link: {root}')
            snapshot[rel] = ('link', info.st_mtime_ns)
        elif stat.S_ISDIR(info.st_mode):
            snapshot[rel] = ('directory',)
            pending.extend(path.iterdir())
        elif stat.S_ISREG(info.st_mode):
            if copied_room is not None and os.path.samestat(info, copied_room):
                snapshot[rel] = file_signature(info)
                continue
            digest = hashlib.sha256()
            with path.open('rb') as stream:
                for chunk in iter(lambda: stream.read(1 << 20), b''):
                    digest.update(chunk)
            snapshot[rel] = (digest.hexdigest(), info.st_size, info.st_mtime_ns)
        else:
            raise OSError(f'Cannot verify the real room entry: {path}')
    return snapshot


def _vrserver_running():
    if os.name != 'nt':
        return False

    class ProcessEntry(ctypes.Structure):
        _fields_ = [('size', wintypes.DWORD), ('usage', wintypes.DWORD), ('pid', wintypes.DWORD),
                    ('heap', ctypes.c_size_t), ('module', wintypes.DWORD), ('threads', wintypes.DWORD),
                    ('parent', wintypes.DWORD), ('priority', wintypes.LONG), ('flags', wintypes.DWORD),
                    ('exe', wintypes.WCHAR * 260)]

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    snapshot = kernel.CreateToolhelp32Snapshot
    snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    snapshot.restype = wintypes.HANDLE
    first, advance = kernel.Process32FirstW, kernel.Process32NextW
    for function in (first, advance):
        function.argtypes = (wintypes.HANDLE, ctypes.POINTER(ProcessEntry))
        function.restype = wintypes.BOOL
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    close.restype = wintypes.BOOL

    handle = snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        entry = ProcessEntry(size=ctypes.sizeof(ProcessEntry))
        found = first(handle, ctypes.byref(entry))
        while found:
            if entry.exe.casefold() == 'vrserver.exe':
                return True
            found = advance(handle, ctypes.byref(entry))
        if ctypes.get_last_error() != 18:  # ERROR_NO_MORE_FILES
            raise ctypes.WinError(ctypes.get_last_error())
        return False
    finally:
        close(handle)


def _check_steamvr():
    if _vrserver_running():
        raise SteamVRRunning(STEAMVR_MESSAGE)


VERSION = r'v?(\d{1,6}\.\d{1,6}\.\d{1,6})(?:-([a-f0-9]{7,40}))?(-dirty)?'
BUILD_BYTES = 1_000_000
VERSION_TEXT_BYTES = 4096


@dataclass(frozen=True)
class Build:
    """Release metadata. A dirty build was compiled from modified sources."""
    version: str | None = None
    commit: str | None = None
    dirty: bool = False

    @property
    def number(self):
        return _version_number(self.version)

    def label(self, *, anonymize=False):
        details = [self.commit[:7]] if self.commit and not anonymize else []
        if self.dirty:
            details.append('modified')
        return (self.version or 'unknown') + (f' ({", ".join(details)})' if details else '')

    def name(self, *, anonymize=False):
        return f'lhtool {self.label(anonymize=anonymize)}' if self.version else 'lhtool (version unknown)'


def _version_number(version):
    return tuple(map(int, version.split('.'))) if version else None


def _read_small(path, limit):
    """Read a regular file that is not a link, or None when it is missing, linked or larger than limit."""
    info = _physical_entry(path, stat.S_ISREG)
    if not info or info.st_size > limit:
        return None
    try:
        with path.open('rb') as stream:
            data = stream.read(limit + 1)
    except OSError:
        return None
    return data if len(data) <= limit else None


def _parse_build(text, commit=None):
    match = re.fullmatch(VERSION, text.strip(), re.I) if isinstance(text, str) else None
    if not match:
        return None
    if not (isinstance(commit, str) and re.fullmatch('[a-f0-9]{7,40}', commit, re.I)):
        commit = match[2]
    return Build(match[1], commit, bool(match[3]))


def lhtool_build(tool):
    """Read release metadata without launching a tool or guessing from folder names.

    BUILD.json beside the tool or above its apps folder comes first. VERSION.txt in the same
    folders is the fallback when BUILD.json is missing, unreadable or has no usable version.
    """
    folders = [tool.parent]
    if tool.parent.name.lower() == 'apps':
        folders.append(tool.parent.parent)
    for folder in folders:
        data = _read_small(folder / 'BUILD.json', BUILD_BYTES)
        try:
            data = json.loads(data) if data is not None else None
        except (ValueError, RecursionError):
            continue
        if isinstance(data, dict) and (build := _parse_build(data.get('version'), data.get('source_commit'))):
            return build
    for folder in folders:
        data = _read_small(folder / 'VERSION.txt', VERSION_TEXT_BYTES)
        try:
            lines = data.decode('utf-8-sig').splitlines() if data is not None else []
        except UnicodeDecodeError:
            continue
        first = next((line for line in lines if line.strip()), None)
        if build := _parse_build(first):
            return build
    return Build()


def recorded_build(info):
    """The openhouse version named in a bug report's info.txt, if any."""
    if info:
        with open_text(info) as stream:
            match = re.search(r'^openhouse\s+v?(\d{1,6}\.\d{1,6}\.\d{1,6})(?:-([a-f0-9]{7,40}))?(-dirty)?\b',
                              stream.read(4096), re.I | re.M)
            if match:
                return Build(match[1], match[2], bool(match[3]))
    return Build()


def _automatic_alternative(recorded):
    """What the automatic search would pick for this recording, or None."""
    try:
        candidates = _lhtool_candidates()
    except (OSError, ValueError, RuntimeError):
        return None
    return select_lhtool(candidates, recorded)[0] if candidates else None


def _compare_versions(tool, recorded, *, anonymize=False, origin='selected'):
    """Say before replay whether this tool can be expected to read the recording.

    origin is 'found' (automatic search), 'selected' (--lhtool or Browse) or 'remembered' (the app's stored choice).
    A tool found automatically that is known to be older stops here: the search already preferred a newer one.
    One chosen by the person may still read the recording, so it continues with a warning.
    """
    build = lhtool_build(tool)
    description = (f'lhtool {build.label(anonymize=anonymize)} vs recording '
                   f'{recorded.label(anonymize=anonymize)}')
    if build.number is None or recorded.number is None:
        return f'{description}. Cannot compare versions. If capture fails, use a matching release. {RELEASES}'
    if build.number < recorded.number:
        older = (f'This lhtool ({build.label(anonymize=True)}) is older than the recording '
                 f'({recorded.label(anonymize=True)}).')
        if origin != 'found':
            why = 'it is the remembered lhtool' if origin == 'remembered' else 'you selected it'
            text = f'{description}. Warning! {older} Replaying anyway because {why}.'
            alternative = _automatic_alternative(recorded)
            other = lhtool_build(alternative) if alternative is not None else Build()
            # The search picks a new enough tool, else one of unknown version, before any older one.
            if alternative is not None and (other.number is None or other.number >= recorded.number):
                where = '' if anonymize else f' at {alternative}'
                use = (REMEMBERED_ALTERNATIVE if origin == 'remembered' else SELECTED_ALTERNATIVE)
                return f'{text} The automatic search would use {other.name(anonymize=anonymize)}{where}. {use}'
            return f'{text} If it cannot open the capture, choose a newer one. {TOOL_HELP}'
        # The search ranks every new enough and every unknown version first, so all found tools are older.
        recovery = (f'{older} Every lhtool.exe found is older. {TOOL_HELP} '
                    'To try this one anyway, select it with --lhtool or Browse.')
        message = recovery if anonymize else f'{description}. {recovery} Found: {tool}'
        raise LHToolError(message, recovery=recovery)
    if build.commit and recorded.commit and build.commit[:7].lower() != recorded.commit[:7].lower():
        return f'{description}. Different builds. Check compatibility if replay fails. {RELEASES}'
    return description


def preflight(source, scratch, tool, stage, cancel=None, room_override=None, *, anonymize=False, remembered=False):
    """Check the selected copies once and pass the measured duration to the replay."""
    _check_steamvr()
    stage('SteamVR is closed. Checking recording and room map', .01)
    paired = isinstance(source, Inputs)
    zipped = not paired and Path(source).suffix.lower() == '.zip'
    inputs = source if paired else intake(source, scratch=scratch, cancel=cancel, room_override=room_override)
    if zipped:
        stage('Zip contains one recording and embedded config/roommap.json', .02)
    elif inputs.room_note:
        if anonymize:
            inputs = replace(inputs, room_note=SAVED_ROOM_NOTE)
        stage(f'Warning! {inputs.room_note} Use a paired map for spatial checks.', .02)
    else:
        origin = 'selected with recording' if paired or room_override else 'beside recording'
        stage(f'Room map {origin}' if anonymize else f'Room map {origin} ({inputs.room})', .02)
    try:
        with open_text(inputs.room) as stream:
            if not isinstance(json.load(stream), dict):
                raise ValueError()
    except ValueError as error:
        raise InputError('Invalid room map. Supply the matching roommap.json from a fresh report.') from error
    recorded = recorded_build(inputs.info)
    origin = 'found' if tool is None else 'remembered' if remembered else 'selected'
    try:
        tool = find_lhtool(tool, anonymize=anonymize, recorded=recorded)
    except FileNotFoundError as error:
        raise InputError(MISSING_LHTOOL) from error
    stage(f'Replay tool {origin}' if anonymize else f'Replay tool {origin}: {tool}', .03)
    stage(_compare_versions(tool, recorded, anonymize=anonymize, origin=origin), .04)
    stage('Measuring recording duration', .05)
    try:
        duration = capture_duration(inputs.recording, cancel)
    except (ValueError, EOFError) as error:
        raise ValueError(f'{str(error).rstrip(".")}. Export a fresh report including a recording.') from error
    stage(f'Recording duration {duration:.2f} s ({duration / 60:.2f} min)', .06)
    # The extracted zip members are already on disk and deducted from free space.
    needed = scratch_needed(inputs, duration)
    free = _require_space(scratch, needed)
    stage(f'Scratch {free / GB:.2f} GB free, ~{needed / GB:.3f} GB more needed '
          '(2.2 GB/hour plus replay copies)', .07)
    return inputs, tool, duration


def scratch_needed(inputs, duration):
    return estimate_scratch_bytes(duration) + inputs.recording.stat().st_size + inputs.room.stat().st_size


def _tool_command(lhtool):
    # Explicit Python stand-ins let the runner be tested with the same subprocess path.
    return [sys.executable, str(lhtool)] if lhtool.suffix.lower() == '.py' else [str(lhtool)]


def _run_session(command, directory, env, stdout, stderr, cancel, progress=None):
    with stdout.open('xb') as out, stderr.open('xb') as err:
        _check_steamvr()
        check_cancel(cancel)
        with subprocess.Popen(command, cwd=directory, env=env, stdout=out, stderr=err,
                              creationflags=BELOW_NORMAL | NO_WINDOW) as process:
            elapsed = 0
            try:
                while True:
                    try:
                        return process.wait(timeout=1)
                    except subprocess.TimeoutExpired:
                        _check_steamvr()
                        check_cancel(cancel)
                        elapsed += 1
                        if progress and elapsed % 10 == 0:
                            progress(f'Replaying recording ({elapsed} s elapsed)', .08)
            except BaseException:
                if process.poll() is None:
                    process.terminate()
                raise


def _last_nonblank(lines):
    last = ''
    for line in lines:
        if line.strip():
            last = line
    return last


def _last_error_event(stdout):
    """Some releases mix JSON with plain text, including progress separated by CR."""
    if not stdout.is_file():
        return ''
    last = ''
    with open_text(stdout) as stream:
        for line in stream:
            try:
                row = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if not isinstance(row, dict) or row.get('level') != 'ERR':
                continue
            text = row.get('event') or row.get('message') or row.get('msg')
            if isinstance(text, str) and text.strip():
                last = _last_nonblank(text.splitlines())
    return last


def _failure_message(stderr, stdout, exit_code, keep_scratch, used=None):
    # Universal newlines handle CR progress updates as well as LF and CRLF.
    # Only classify the diagnostic. Even fragments can contain private data.
    # lhtool may put a routine line on stderr and the real error as an ERR event on stdout, so check both.
    with open_text(stderr) as stream:
        texts = (_last_nonblank(stream).casefold(), _last_error_event(stdout).casefold())
    # Match lhtool's own phrase ("cannot open capture", "cannot read the capture", "cannot open file for capture"),
    # not a folder name such as Captures and not another failure that mentions a capture later on.
    # Neither end may touch a path: no slash, backslash, colon or word character next to the phrase.
    phrase = r'(?<![\\/:\w])cannot (?:open|read)(?: (?:the|a|file|for))* capture(?![\\/:\w])'
    if any(re.search(phrase, text) for text in texts):
        message = CAPTURE_MESSAGE
    else:
        message = (f'lhtool stopped with an error (exit {exit_code}). '
                   'Check the recording, room map and openhouse version.')
    if used:
        message += f' Used {used}.'
    if keep_scratch:
        message += f' Its log is in {stderr} and stdout.jsonl if you used --keep-scratch.'
    return message


def run(inputs: Inputs, scratch, *, lhtool: Path | None = None, cancel=None, progress=None, keep_scratch=False,
        video_window: tuple[float, float] | None = None, duration=None, room_digest=None,
        anonymize=False) -> ReplayResult:
    """Replay a capture and return its scratch outputs only after the guard passes."""
    _check_steamvr()
    check_cancel(cancel)
    tool = find_lhtool(lhtool)
    location = _scratch_location(scratch)
    if duration is None:
        duration = capture_duration(inputs.recording, cancel)
    options = ['--smoothing', '0.06']
    if video_window is not None:
        start, end = video_window
        if not 0 <= start < end or start >= duration:
            raise ValueError('The recording does not cover the video. Check the capture and OBS times.')
        # Give the solver a warm-up before the requested poses. Filter offline
        # so that the panel does not add the live driver's smoothing delay.
        first, last = max(0., start - 25), min(duration + 1, end + 3)
        options = ['--smoothing', '0', '--from', f'{first:.1f}', '--to', f'{last:.1f}']
        duration = last - first
    _require_space(location, scratch_needed(inputs, duration))

    directory = _new_scratch(location, 'replay-')
    # The released tool uses narrow argv and trace paths on Windows. Python
    # sets a Unicode working directory and passes only ASCII leaf names.
    capture = directory / 'capture.lhraw'  # lhtool detects gzip by content
    result = ReplayResult(directory / 'trace.jsonl', directory / 'roommap.json', directory / 'stdout.jsonl')
    stderr = directory / 'stderr.txt'
    if cancel is None:
        shutil.copyfile(inputs.recording, capture)
    else:
        with inputs.recording.open('rb') as reader, capture.open('xb') as writer:
            _copy(reader, writer, cancel)
    if room_digest is None:
        shutil.copyfile(inputs.room, result.roommap)
    else:
        with inputs.room.open('rb') as reader, result.roommap.open('xb') as writer:
            _copy(reader, writer, cancel, room_digest)
    room = None
    if inputs.room_note or video_window is not None:
        # Sample the saved map immediately after copying it. A missing timestamp
        # should not prevent replay of the completed copy.
        try:
            room = inputs.room.stat()
            newer = inputs.room_note and room.st_mtime_ns > inputs.recording.stat().st_mtime_ns
        except OSError:
            pass
        else:
            if newer:
                print(NEWER_ROOM_WARNING, file=sys.stderr, flush=True)
            elif inputs.room_note and video_window is not None:
                print(inputs.room_note)
    if progress:
        progress('Replaying recording', .08)
    command = _tool_command(tool) + ['session', capture.name, '--rate', '20', '--trace', result.trace.name,
                                    '--room', result.roommap.name, '--steam-db', '-', '--preinit', '-',
                                    *options]
    env = _offline_env(directory)
    real_room = _real_room()
    copied_room = room if video_window is not None else None
    before = _room_snapshot(real_room, copied_room=copied_room)
    guard_message = 'The real room folder changed during the replay: stop and check'
    try:
        exit_code = _run_session(command, directory, env, result.stdout, stderr, cancel, progress)
    finally:
        try:
            after = _room_snapshot(real_room, copied_room=copied_room)
        except OSError as error:
            raise RoomChanged(guard_message) from error
        if before != after:
            raise RoomChanged(guard_message)
    _check_steamvr()
    check_cancel(cancel)
    if exit_code or not result.trace.is_file() or not result.trace.stat().st_size or not result.roommap.is_file():
        build = lhtool_build(tool)
        # The recovery text is shown in anonymous mode: version only, never the hash or the path.
        used = build.name(anonymize=anonymize) + ('' if anonymize else f' at {tool}')
        message = _failure_message(stderr, result.stdout, exit_code, keep_scratch, used)
        recovery = None
        if message.startswith(CAPTURE_MESSAGE):
            recovery = (f'Cannot open capture with {build.name(anonymize=True)}. If lhtool is older, '
                        f'use a version at least as new as the recording. {TOOL_HELP}')
        raise LHToolError(message, recovery=recovery)
    return result


def capabilities(lhtool: Path, *, scratch: Path | None = None) -> set[str]:
    """Read the optional capability response, with stock lhtool's usage as a fallback."""
    tool = Path(lhtool).expanduser().resolve(strict=True)
    directory = _new_scratch(_scratch_location(scratch), 'capabilities-')
    result = subprocess.run(_tool_command(tool) + ['capabilities'], cwd=directory, env=_offline_env(directory),
                            capture_output=True, text=True, errors='replace', timeout=30,
                            creationflags=BELOW_NORMAL | NO_WINDOW)
    if result.returncode == 0:
        try:
            response = json.loads(result.stdout)
        except ValueError:
            response = None
        features = response.get('capabilities') if isinstance(response, dict) else response
        if isinstance(features, list) and all(isinstance(feature, str) for feature in features):
            return set(features)
    if 'lhtool session' in result.stdout + result.stderr:
        return {'replay'}
    raise RuntimeError(f'Could not determine replay capabilities for {tool}.')
