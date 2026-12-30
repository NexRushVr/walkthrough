"""Take in an openhouse capture and run lhtool in an isolated scratch folder."""

from contextvars import ContextVar
import ctypes
from ctypes import wintypes
from dataclasses import dataclass, field, replace
from functools import partial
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
import time
from typing import Callable
import zipfile
import zlib

from . import known_folders, safe_tree
from .capture_scan import scan
from .recording import CUT_AT_START, Unusable, open_lhraw


CAPTURE_SUFFIXES = ('.lhraw', '.lhraw.gz')
CLIP_NAMES = ('clip.lhraw', 'clip.lhraw.gz')
GB = 10 ** 9
SCRATCH_BYTES_PER_HOUR = 2.2 * GB
BELOW_NORMAL = getattr(subprocess, 'BELOW_NORMAL_PRIORITY_CLASS', 0)
PRIORITY_FLAGS = {
    'background': BELOW_NORMAL,
    'normal': getattr(subprocess, 'NORMAL_PRIORITY_CLASS', 0),
    'fast': getattr(subprocess, 'ABOVE_NORMAL_PRIORITY_CLASS', 0),
}
REPLAY_PRIORITIES = tuple(PRIORITY_FLAGS)
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
# Overlays use sampled stdout poses when a station has no unique numeric channel.
# Priority and solver thread count are launch settings, outside the saved replay key.
SESSION_OPTIONS = ('--rate', '20', '--trace', 'trace.jsonl', '--room', 'roommap.json',
                   '--steam-db', '-', '--preinit', '-')
FULL_OPTIONS = ('--smoothing', '0.06')
REPLAY_START, REPLAY_END = .08, .55  # before extraction in a full check
RELEASES = 'https://github.com/YusufOzmen01/openhouse/releases'
REMEMBERED_ALTERNATIVE = 'Choose Search for lhtool automatically to use it.'
SELECTED_ALTERNATIVE = 'Omit --lhtool, or choose Search for lhtool automatically in the app, to use it.'
TOOL_PICKER = 'Advanced > Replay settings > Choose replay tool...'
TOOL_HELP = (r'Extract a matching or newer Windows release ZIP and select apps\lhtool.exe '
             f'with --lhtool or use {TOOL_PICKER} {RELEASES}')
# The first sentence alone must get a new player unstuck: the status line keeps only that when space is short.
APP_MISSING_LHTOOL = ('lhtool.exe was not found: extract the openhouse Windows release zip in Downloads. '
                      f'The openhouse installer leaves it out. Download the zip from {RELEASES} and choose '
                      f'Extract All, or pick lhtool.exe in {TOOL_PICKER}')
PICKED_MISSING = ('The lhtool.exe you chose is no longer there: choose it again, or choose Search for lhtool '
                  f'automatically. Both are in {TOOL_PICKER[:-len(" > Choose replay tool...")]}.')
WRONG_LHTOOL = ('No lhtool.exe at the path given with --lhtool. Check the path, or leave --lhtool out to search Downloads. '
                f'It comes in the openhouse Windows release ZIP: {RELEASES}')
NETWORK_PATH = 'Use a local disk path. Network drives, UNC paths and URLs are not supported.'
MISSING_ROOM = ('Missing roommap.json beside the recording and no usable saved room map. '
                'Put the matching roommap.json beside the recording '
                'or select a bug-report zip that includes config/roommap.json.')
NOT_FOUND = 'Recording or report zip not found. Select the closed file on your local disk.'
STEAMVR_MESSAGE = 'SteamVR is running (vrserver.exe). Exit SteamVR before replaying.'
ZIP_READ_ERROR = 'Could not read the bug-report zip. Export it again and retry.'
INPUT_CHANGED = 'The recording, room map or replay tool changed. Open the recording again.'
ZIP_NAME_ERROR = ('Invalid recording name inside the zip. Use A-Z, a-z, 0-9, hyphens, underscores and dots. '
                  'Avoid spaces, leading dots and Windows device names. Export a new report.')
MISSING_LHTOOL = f'lhtool.exe was not found. The openhouse installer may not include it. {TOOL_HELP}'
DRIVER_HELP = (r'Select the lhtool.exe built with it, or set OPENHOUSE_HOME to a folder that has '
               r'apps\lhtool.exe and the BUILD.json or VERSION.txt from that build.')
# In the app: what to click, and no environment variables or command-line options.
APP_DRIVER_HELP = ('For the best match, extract the openhouse Windows release zip of that version in Downloads. '
                   'If you built the driver yourself, use Choose replay tool... to pick the lhtool.exe from that build.')
DRIVER_MATCH = 'This lhtool is from that build.'
DRIVER_SAME_VERSION = ('This lhtool is the same version. The driver names no build hash, '
                       'so Walkthrough cannot tell whether it is the same build.')
DRIVER_NO_VERSION = 'This lhtool has no version file, so Walkthrough cannot tell whether it matches your driver.'
VERSION_FILE_HELP = ('Put the BUILD.json or VERSION.txt from the same build beside lhtool.exe, '
                     'or in the folder above its apps folder.')
CAPTURE_MESSAGE = ('lhtool could not open the recording. This lhtool may be older than the recording. '
                   'Update openhouse, or pass --lhtool with a newer lhtool.exe.')
MARKED_ROOM = ('The room map is not plain UTF-8 text. Save roommap.json as UTF-8 without a byte order mark (BOM), '
               'or use the roommap.json from a fresh report.')
NO_TRACKING_MESSAGE = ('The replay finished without tracking data. The recording may be too short, or no device '
                       'was tracked in it. Record for longer with the trackers in view of a base station.')
SAVED_ROOM_NOTE = ('Room map: your current saved room, not one stored with this recording. '
                   'If you ran room setup again since, positions may not match.')
CLIP_ROOM_MARKER = 'Current saved room used. Check it matches this recording.'
CLIP_ROOM_NOTE = 'Room map may not match. This clip uses a map saved separately from the original recording.'
NEWER_ROOM_WARNING = ('Your saved room file is newer than this recording. '
                      'If you moved a base station since then, its position in this report may be wrong.')
# Fixed text, with no name or path: it is shown in anonymous mode too.
CUT_OFF_CAUSE = 'This recording was cut off, probably because SteamVR closed while it was being saved.'
CUT_OFF_NOTE = CUT_OFF_CAUSE + ' Walkthrough uses the part that is there.'
# A saved report keeps the fact as "cut_off": true in body_roles.json. Whatever reads the report says it from there.
CUT_OFF_CARD = 'This recording was cut off. The report uses the part that is there.'
# Fixed text as well. Said while the report is built, unless the recording itself was cut off: then that is why.
DRIVER_LOG_NOTE = ('The driver log beside this recording is incomplete. '
                   'Walkthrough uses the part of it that can be read.')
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


class EmptyReplay(LHToolError):
    """The replay tool ran to its end, reported no error and placed no device."""


EXTRACT_AGAIN = 'Extract the openhouse release zip again to a short folder and choose its lhtool.exe.'


class ToolNotStarted(LHToolError):
    """Windows did not start the replay tool: a damaged file, another kind of file or a path that is too long."""

    def __init__(self):
        text = f'Windows cannot start this lhtool.exe. The file may be damaged or in a folder with a very long path. {EXTRACT_AGAIN}'
        super().__init__(text, recovery=text)


class InsufficientSpace(OSError):
    """The scratch volume has less than the estimated space needed."""


class RunCancelled(RuntimeError):
    """The caller cancelled before the reports were published."""


class InputError(ValueError):
    """Recovery advice containing only fixed text safe for anonymous reports."""


class PickedToolMissing(FileNotFoundError):
    """The tool chosen by hand or with --lhtool is gone. The automatic search never ran."""


class MissingLHTool(InputError):
    """No usable replay tool was found, with or without a detected driver."""

    def __init__(self, message, *, driver=None):
        super().__init__(message)
        # Comparisons match private device IDs even when the outer command hides diagnostics.
        self.recovery = driver_note(None, driver, anonymize=True) if driver else WRONG_LHTOOL if message == WRONG_LHTOOL else MISSING_LHTOOL


class MissingRoom(InputError):
    """A loose recording can still be inventoried, but cannot be replayed."""


def check_cancel(cancel):
    if cancel is not None and cancel():
        raise RunCancelled('Cancelled')


# Long inner loops are shared with the CLI. Only desktop workers install a callback.
worker_cancel = ContextVar('worker_cancel', default=None)


def interruptible(items, batch=1024):
    """Give the worker a cancellation point between batches without changing iteration order."""
    cancel = worker_cancel.get()
    if cancel is None:
        yield from items
        return
    for i, item in enumerate(items):
        if i % batch == 0:
            check_cancel(cancel)
        yield item


@dataclass(frozen=True)
class Inputs:
    recording: Path
    room: Path
    driver_log: Path | None = None
    room_note: str | None = None
    recording_note: str | None = None  # CUT_OFF_NOTE once an analysis has read a recording that was cut off
    original_name: str | None = None
    openhouse_log: Path | None = None
    previous_log: Path | None = None
    openhouse_previous_log: Path | None = None  # of the session before openhouse_log
    info: Path | None = None
    archive: Path | None = None
    clip: dict | None = None
    archive_hash: str | None = None
    room_hash: str | None = None
    recording_signature: tuple | None = None
    # SteamVR's size corrections by driver folder, read once per analysis (see model_scale). None: not read yet.
    model_scale: dict | None = None


@dataclass(frozen=True)
class ReplayResult:
    trace: Path
    roommap: Path
    stdout: Path
    verify_hit: Callable | None = None
    # extract.read_poses parses every row of the trace. When all of them pass check_row it leaves the file's
    # signature here, and validate_result need not read an unchanged trace a second time.
    checked_trace: list = field(default_factory=list, compare=False)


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
    message = NETWORK_PATH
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
        downloads = local_path(known_folders.downloads())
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
    Unknown recording version (loose recordings or zips without a version):
      0. install locations and PATH, in search order, as before versions were read;
      1. unpacked Downloads releases with a known version, newest first, clean first;
      2. unpacked Downloads releases of unknown version, in search order.
    With an openhouse driver, select_lhtool puts a tool from exactly the driver's build before this order.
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
        return 0, (0 if same_build(build, recorded) else 1 + build.dirty), newest, index
    return 2, newest, int(build.dirty), index


def same_build(build, other):
    """The same version and commit, both clean or both modified. Never true without a commit on both sides."""
    return bool(build.number is not None and build.number == other.number and build.commit and other.commit
                and build.dirty == other.dirty and build.commit[:7].lower() == other.commit[:7].lower())


def select_lhtool(candidates, recorded=None, *, driver=None):
    """Pick from (path, downloaded) candidates without launching any. recorded and driver are Builds or None.

    driver counts only for a recording without a version. Then a tool from exactly the driver's build
    (same version and commit) comes first, and every other tool keeps the order for an unknown version:
    a version number alone cannot tell builds apart, and a tool without a version file in OPENHOUSE_HOME,
    an install folder or on PATH may well be the one built with the driver.
    """
    recorded = recorded or Build()
    guess = driver if recorded.number is None and driver is not None else None
    ranked = min(((0 if guess is not None and same_build(build, guess) else 1,
                   _rank(index, build, recorded, downloaded)), tool, downloaded)
                 for index, (tool, downloaded) in enumerate(candidates)
                 for build in (lhtool_build(tool),))
    return ranked[1], ranked[2]


def find_lhtool(explicit: Path | None = None, *, anonymize=False, recorded=None, driver=None) -> Path:
    """Use an explicit file, or pick among install locations, PATH and unpacked Downloads.

    recorded is the recording's Build (or its X.Y.Z version). driver is the live SteamVR driver's Build,
    used as a guess only when the recording has no version. See _rank for the order.
    """
    if explicit is not None:
        candidate = local_path(explicit)
        if candidate.is_file():
            return candidate
        raise PickedToolMissing(MISSING_LHTOOL)

    candidates = _lhtool_candidates()
    if not candidates:
        raise FileNotFoundError(MISSING_LHTOOL)
    if isinstance(recorded, str):
        recorded = Build(recorded)
    candidate, downloaded = select_lhtool(candidates, recorded, driver=driver)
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
            return Inputs(recording, room, driver_log=_first_file([sidecar]),
                          room_note=SAVED_ROOM_NOTE if is_saved_room(room) else None)
    raise ValueError(message)


def intake(path, *, scratch: Path | None = None, cancel=None, room_override=None, metadata_only=False) -> Inputs:
    """Locate a capture and room map, or extract the selected bug-report members."""
    path = local_path(path)
    if not path.is_file():
        raise FileNotFoundError(NOT_FOUND)
    if path.suffix.lower() == '.zip':
        if room_override is not None:
            raise InputError('A zip uses its embedded room. Use --room only with a loose recording.')
        try:
            with zipfile.ZipFile(path) as archive:
                return _intake_zip(archive, scratch, cancel, metadata_only=metadata_only)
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
            raise MissingRoom(MISSING_ROOM)
        room = saved.resolve()
        room_note = SAVED_ROOM_NOTE
    elif room_override and is_saved_room(room):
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


def reserved_name(name):
    """Check one Windows filename, including ZIP members on other platforms."""
    if hasattr(os.path, 'isreserved'):
        return os.path.isreserved(name)
    # Older Python treats device names as reserved even with an extension.
    stem = name.partition('.')[0].partition(':')[0].rstrip(' ').upper()
    return (stem in {'CON', 'PRN', 'AUX', 'NUL', 'CONIN$', 'CONOUT$'}
            or re.fullmatch(r'(COM|LPT)[1-9\xb9\xb2\xb3]', stem) is not None)


def _intake_zip(archive, scratch, cancel, *, metadata_only=False):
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
    if not re.fullmatch(r'[A-Za-z0-9_-][A-Za-z0-9_.-]*', filename) or reserved_name(filename):
        raise InputError(ZIP_NAME_ERROR)
    sidecar = _capture_stem(filename) + '.driver.jsonl.gz'
    logs = [(f'recording/{sidecar}', sidecar), ('steamvr/vrserver.txt', 'vrserver.txt'),
            ('steamvr/vrserver.previous.txt', 'vrserver.previous.txt')]
    log = next(((source, name) for source, name in logs if source in members), None)
    selected = [(capture, filename), (room, 'roommap.json')]
    if log is not None:
        selected.append(log)
    diagnostics = {'openhouse_log': 'logs/openhouse.txt', 'previous_log': 'steamvr/vrserver.previous.txt',
                   'openhouse_previous_log': 'logs/openhouse.previous.txt', 'info': 'info.txt'}
    extra = {field: source.split('/')[-1] for field, source in diagnostics.items() if source in members}
    selected.extend((diagnostics[field], name) for field, name in extra.items() if (diagnostics[field], name) != log)
    if metadata_only:
        # A candidate page set needs the usual preflight, but the whole archive will be
        # verified as one file. Never hand the resulting paths to replay or rendering.
        selected = [(source, name) for source, name in selected if source in (room, 'info.txt')]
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
    original_name = clip = room_note = None
    if 'info.txt' in members:
        with (target / 'info.txt').open('rb') as info:
            note = info.read(4096)
        if CLIP_ROOM_MARKER.encode() in note.splitlines():
            room_note = CLIP_ROOM_NOTE
        match = re.search(rb'^recording: (recording-\d{8}-\d{6}-last\.lhraw(?:\.gz)?)\r?$', note, re.M | re.I)
        if match and not _capture_stem(filename).lower().endswith('-last'):
            original_name = match[1].decode('ascii')
        # Only carry the fixed fields written by trim. Older clips have just the immediate source.
        spans = {}
        for label, digest, start, end in re.findall(
                rb'^(trimmed from|original recording) ([0-9a-f]{64}) at (\d{1,12}\.\d{6}) to (\d{1,12}\.\d{6}) s\.\r?$',
                note, re.M):
            if float(start) < float(end):
                spans[label] = dict(sha256=digest.decode('ascii'), start_s=float(start), end_s=float(end))
        clip = spans.get(b'original recording') or spans.get(b'trimmed from')
        if clip:
            if len(spans) == 2:
                clip['parent'] = spans[b'trimmed from']
            for label, key in ((b'original archive', 'archive_sha256'), (b'recording content', 'content_sha256')):
                if match := re.search(rb'^' + label + rb' ([0-9a-f]{64})\r?$', note, re.M):
                    clip[key] = match[1].decode('ascii')
        elif re.search(rb'^(?:trimmed from|original recording) ', note, re.M):
            clip = dict(unknown=True)
    return Inputs(target / filename, target / 'roommap.json', target / log[1] if log else None,
                  original_name=original_name, archive=Path(archive.filename), clip=clip, room_note=room_note,
                  **{field: target / name for field, name in extra.items()})


def estimate_scratch_bytes(seconds: float) -> int:
    """Estimate replay output space, with recording and room copies counted separately."""
    return math.ceil(seconds / 3600 * SCRATCH_BYTES_PER_HOUR)


def capture_duration(path, cancel=None, cut_off=None):
    """Seconds between the first and the last report. Of a cut-off recording: the last one that is there,
    and cut_off() is called if one was given."""
    # One pass, which also leaves the hash of the capture for the report (see capture_scan).
    found = scan(path, None if cancel is None else lambda: check_cancel(cancel))
    if not found.reports:
        if found.cut_off:
            raise Unusable(CUT_AT_START)
        raise ValueError('The recording contains no reports. Select a recording with captured tracking data.')
    duration = found.last - found.first
    if not math.isfinite(duration):
        raise ValueError('The recording timestamps do not give a valid duration.')
    if found.cut_off and cut_off is not None:
        cut_off()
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


def _offline_env(directory, scales=None):
    """The surroundings of a replay: private folders only. Of the real SteamVR it gets the correction files in scales."""
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith(('LH_', 'OPENHOUSE_'))}
    for key, sub in (('APPDATA', 'appdata'), ('LOCALAPPDATA', 'localappdata'),
                     ('TEMP', 'temp'), ('TMP', 'temp'), ('TMPDIR', 'temp'),
                     ('LH_STEAM_ROOT', 'steam'), ('LH_STEAM_CONFIG_DIR', 'steam/config'),
                     ('STEAMVR_PATH', 'no-steamvr')):
        path = safe_tree.make_dir(directory / sub)
        env[key] = str(path)
    if scales:
        from . import model_scale

        model_scale.put(scales, Path(env['STEAMVR_PATH']))
    env.update(LH_NO_STOCK_HMD='1', LH_TELEMETRY_PORT='0', LH_NO_BASESTATION_POWER='1',
               LH_SOLVER_THREADS=os.environ.get('LH_SOLVER_THREADS', '8'))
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
    suffix: str = field(default='', compare=False)  # what its version text says after the release number: not a release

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
    return Build(match[1], commit, bool(match[3]), match[0][match.end(1):].lower())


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


def _info_build(text):
    match = re.search(r'^openhouse\s+v?(\d{1,6}\.\d{1,6}\.\d{1,6})(?:-([a-f0-9]{7,40}))?(-dirty)?\b',
                      text, re.I | re.M)
    return Build(match[1], match[2], bool(match[3])) if match else Build()


def recorded_build(info):
    """The openhouse version named in a bug report's info.txt, if any."""
    if info:
        with open_text(info) as stream:
            return _info_build(stream.read(4096))
    return Build()


def source_build(source):
    """The version a recording source names without extracting it: a bug-report zip's info.txt, else unknown.

    For callers that pick a tool before intake, such as video. Reads at most 4096 bytes of one member.
    An unreadable zip gives unknown here; intake reports it properly later.
    """
    if not isinstance(source, Path) or source.suffix.lower() != '.zip':
        return Build()
    try:
        with zipfile.ZipFile(source) as archive:
            members = [item for item in archive.infolist() if item.filename == 'info.txt' and not item.is_dir()]
            if len(members) != 1:
                return Build()
            with archive.open(members[0]) as stream:
                data = stream.read(4096)
    except (zipfile.BadZipFile, OSError, EOFError, RuntimeError, ValueError, zlib.error):
        return Build()
    utf16 = data[:2] in (b'\xff\xfe', b'\xfe\xff')
    return _info_build(data.decode('utf-16' if utf16 else 'utf-8-sig', errors='replace'))


# The live SteamVR lighthouse driver. openhouse drivers since 1.0.4 carry "openhouse-version:<version>;" as a
# plain string, the marker openhouse's own installer reads. Other X.Y.Z-<hex> text in the file belongs to
# vendored libraries and is never used. A driver built with debug information can be about 150 MB.
DRIVER_MARKER = b'openhouse-version:'
DRIVER_STAMP = re.compile(re.escape(DRIVER_MARKER) + rb'([^;\x00]{1,31});')
DRIVER_BYTES = 512 * 2 ** 20
DRIVER_CHUNK = 1 << 20
VRPATHS_BYTES = 1_000_000
DRIVER_FILE = ('bin', 'win64', 'driver_lighthouse.dll')
_driver_cache = {}


def _steam_default():
    """SteamVR's default install folder, used only when openvrpaths.vrpath is missing."""
    base = os.environ.get('ProgramFiles(x86)')
    return Path(base) / 'Steam' / 'steamapps' / 'common' / 'SteamVR' if base else None


def _vrpaths():
    """The runtime and external_drivers lists of openvrpaths.vrpath, or None when that file is missing.

    A linked, oversized, unreadable or malformed file gives empty lists: it exists, so the default
    Steam folder is not tried instead.
    """
    path = _local_appdata() / 'openvr' / 'openvrpaths.vrpath'
    try:
        local_path(path)  # refuse a network LOCALAPPDATA before probing it
        path.lstat()
    except FileNotFoundError:
        return None
    except (OSError, ValueError, RuntimeError):
        return [], []
    data = _read_small(path, VRPATHS_BYTES)
    try:
        data = json.loads(data.decode('utf-8-sig')) if data is not None else None
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        return [], []

    def strings(key):
        items = data.get(key)
        return [item for item in items if isinstance(item, str) and item][:64] if isinstance(items, list) else []

    return strings('runtime'), strings('external_drivers')


def _driver_in(root, parts):
    """root/parts as a plain file below a local absolute root, with no link below the root, or None."""
    absolute = PureWindowsPath(root).is_absolute() if os.name == 'nt' else Path(root).is_absolute()
    if '\0' in root or not absolute:
        return None  # relative or drive-relative: never resolved against the current folder
    try:
        folder = local_path(root)  # refuses UNC and mapped network drives before any probe
    except (OSError, ValueError, RuntimeError):
        return None
    if not _physical_entry(folder, stat.S_ISDIR):
        return None
    for part in parts[:-1]:
        folder = folder / part
        if not _physical_entry(folder, stat.S_ISDIR):
            return None
    path = folder / parts[-1]
    return path if _physical_entry(path, stat.S_ISREG) else None


def _driver_files():
    """Lighthouse driver files SteamVR may load. Never launches or loads anything.

    Links inside the SteamVR folder or at the driver file are refused. A linked SteamVR or openvr folder
    on a local disk is followed, as for any other local path; network paths are refused before any probe.

    The first runtime folder in openvrpaths.vrpath that holds the driver, as openhouse's installer looks,
    then every registered external driver folder that holds one. The default Steam folder only when
    openvrpaths.vrpath is missing.
    """
    found = _vrpaths()
    if found is None:
        default = _steam_default()
        runtimes, externals = ([str(default)] if default else []), []
    else:
        runtimes, externals = found
    files = []
    for root in runtimes:
        if path := _driver_in(root, ('drivers', 'lighthouse', *DRIVER_FILE)):
            files.append(path)
            break
    files.extend(path for root in externals if (path := _driver_in(root, DRIVER_FILE)))
    return files


def _driver_stamps(path):
    """The distinct openhouse version markers in one driver file, or None when it cannot be read in full."""
    info = _physical_entry(path, stat.S_ISREG)
    if not info or info.st_size > DRIVER_BYTES:
        return None
    key = (os.path.normcase(str(path)), file_signature(info))
    if key in _driver_cache:
        return _driver_cache[key]
    stamps, tail, total = set(), b'', 0
    try:
        with path.open('rb') as stream:
            while chunk := stream.read(DRIVER_CHUNK):
                total += len(chunk)
                if total > DRIVER_BYTES:
                    return None
                data = tail + chunk
                at = data.find(DRIVER_MARKER)
                while at != -1:
                    if match := DRIVER_STAMP.match(data, at):
                        stamps.add(match[1])
                    at = data.find(DRIVER_MARKER, at + 1)
                # Keep enough to find a marker and value that straddle two chunks.
                tail = data[-(len(DRIVER_MARKER) + 32):]
    except OSError:
        return None
    if len(_driver_cache) > 16:
        _driver_cache.clear()
    _driver_cache[key] = frozenset(stamps)
    return _driver_cache[key]


def _parse_driver_stamp(raw):
    try:
        text = raw.decode('ascii')
    except UnicodeDecodeError:
        return None
    match = re.fullmatch(VERSION, text)  # lower-case hex, as openhouse writes it; no v prefix
    return Build(match[1], match[2], bool(match[3])) if match and not text.startswith('v') else None


def live_driver_build():
    """The openhouse build of the live SteamVR lighthouse driver, or None.

    None for a stock (non-openhouse) driver, an openhouse driver older than the marker, no driver, or
    any doubt: a marker that is not a plain version, or several drivers or markers naming different builds.
    """
    builds = set()
    try:
        files = _driver_files()
    except (OSError, ValueError, RuntimeError):
        return None
    for path in files:
        stamps = _driver_stamps(path)
        for raw in stamps or ():
            build = _parse_driver_stamp(raw)
            if build is None:
                return None
            builds.add(build)
    return builds.pop() if len(builds) == 1 else None


def driver_guess_text(driver, *, anonymize=False):
    return f'Your SteamVR driver is {driver.label(anonymize=anonymize)}; guessing the recording was made with it.'


def driver_note(tool, driver, *, anonymize=False, origin='found'):
    """Whether the tool is from the live driver's build, and what to do if not. None without an openhouse driver.

    origin is 'found', 'selected' or 'remembered', as in _compare_versions. A build match needs a commit on
    both sides (same_build). A driver stamp without a commit (a release) can only be the same version. A tool
    without a version file cannot be compared at all, and the note says how to add one. An automatic pick
    that is not from the driver's build means no found tool is: select_lhtool puts such a tool first.
    Anonymous text has versions only: no hashes, no paths.
    """
    if driver is None:
        return None
    head = f'Your SteamVR driver is {driver.label(anonymize=anonymize)}.'
    if tool is None:
        return f'{head} No lhtool.exe was found. {DRIVER_HELP} {TOOL_HELP}'
    try:
        build = lhtool_build(local_path(tool))
    except (OSError, ValueError, RuntimeError):
        build = Build()
    if same_build(build, driver):
        return f'{head} {DRIVER_MATCH}'
    if not driver.commit:
        if build.number is not None and build.number == driver.number:
            if build.dirty == driver.dirty:
                return f'{head} {DRIVER_SAME_VERSION}'
            modified = 'the driver' if driver.dirty else 'this lhtool'
            return f'{head} This lhtool is the same version, but only {modified} is modified. {DRIVER_HELP}'
        if build.number is not None:
            return f'{head} This lhtool is another version. {DRIVER_HELP}'
        return f'{head} {DRIVER_NO_VERSION} {VERSION_FILE_HELP}'
    alternative = ''
    try:
        found = _lhtool_candidates()
    except (OSError, ValueError, RuntimeError):
        found = []
    if origin != 'found':
        match = select_lhtool(found, driver=driver)[0] if found else None
        if match is not None and same_build(lhtool_build(match), driver):
            name = lhtool_build(match).name(anonymize=anonymize) + ('' if anonymize else f' at {match}')
            use = REMEMBERED_ALTERNATIVE if origin == 'remembered' else SELECTED_ALTERNATIVE
            alternative = f' The automatic search would use {name}, built with it. {use}'
    if build.number is None:
        return f'{head} {DRIVER_NO_VERSION} {VERSION_FILE_HELP}{alternative}'
    if alternative:
        return f'{head} This lhtool is not from that build.{alternative}'

    def candidate_build(tool):
        try:
            return lhtool_build(tool)
        except (OSError, ValueError, RuntimeError):
            return Build()

    builds = [candidate_build(candidate) for candidate, _ in found]
    if any(other.number is None for other in builds):
        # Its build cannot be read, so it may be the one built with the driver.
        return (f'{head} No lhtool.exe known to be from that build was found; '
                f'one without a version file might be. {DRIVER_HELP}')
    if any(other.number == driver.number and not other.commit for other in builds):
        # The same version with no commit to compare: it may be the one built with the driver.
        return (f'{head} No lhtool.exe known to be from that build was found; '
                f'one of the same version without a commit in its version file might be. {DRIVER_HELP}')
    return f'{head} No lhtool.exe from that build was found. {DRIVER_HELP}'


def app_driver_note(note):
    """driver_note's text for the app's own window."""
    if note is None:
        return None
    # The app's line about the missing tool already says where to download it.
    return (note.replace(f' {TOOL_HELP}', '').replace(DRIVER_HELP, APP_DRIVER_HELP)
            .replace(SELECTED_ALTERNATIVE, REMEMBERED_ALTERNATIVE))


def _automatic_alternative(recorded):
    """What the automatic search would pick for this recording, or None."""
    try:
        candidates = _lhtool_candidates()
    except (OSError, ValueError, RuntimeError):
        return None
    return select_lhtool(candidates, recorded)[0] if candidates else None


def _compare_versions(tool, recorded, *, anonymize=False, origin='selected'):
    """Say before replay whether this tool can be expected to read the recording.

    origin is 'found' (automatic search), 'selected' (--lhtool or the picker) or 'remembered' (the app's stored choice).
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
                    f'To try this one anyway, select it with --lhtool or use {TOOL_PICKER}')
        message = recovery if anonymize else f'{description}. {recovery} Found: {tool}'
        raise LHToolError(message, recovery=recovery)
    if build.commit and recorded.commit and build.commit[:7].lower() != recorded.commit[:7].lower():
        return f'{description}. Different builds. Check compatibility if replay fails. {RELEASES}'
    return description


def preflight(source, scratch, tool, stage, cancel=None, room_override=None, *, anonymize=False, remembered=False):
    """Check the selected copies once and pass the measured duration to the replay."""
    inputs, tool = prepare(source, scratch, tool, stage, cancel, room_override, anonymize=anonymize,
                           remembered=remembered)
    return inputs, tool, measure(inputs, scratch, stage, cancel, lambda: stage(CUT_OFF_NOTE, .06))


def prepare(source, scratch, tool, stage, cancel=None, room_override=None, *, anonymize=False, remembered=False,
            metadata_only=False):
    """Validate inputs and choose the tool even if a previous analysis is available."""
    _check_steamvr()
    stage('SteamVR is closed. Checking recording and room map', .01)
    paired = isinstance(source, Inputs)
    zipped = not paired and Path(source).suffix.lower() == '.zip'
    inputs = source if paired else intake(source, scratch=scratch, cancel=cancel, room_override=room_override,
                                          metadata_only=metadata_only)
    if zipped:
        stage('Zip contains one recording and embedded config/roommap.json', .02)
    elif not inputs.room_note and is_saved_room(inputs.room):
        inputs = replace(inputs, room_note=SAVED_ROOM_NOTE)
    if inputs.room_note:
        if anonymize and inputs.room_note != CLIP_ROOM_NOTE:
            inputs = replace(inputs, room_note=SAVED_ROOM_NOTE)
        stage(f'Warning! {inputs.room_note} Use a paired map for spatial checks.', .02)
    elif not zipped:
        origin = 'selected with recording' if paired or room_override else 'beside recording'
        # The file name only: a transcript of a failed check that follows may be pasted somewhere public.
        stage(f'Room map {origin}' if anonymize else f'Room map {origin} ({inputs.room.name})', .02)
    with inputs.room.open('rb') as stream:
        # The report reads the replay's copy of the map as plain UTF-8. Find a marked file now, not after the replay.
        if stream.read(3).startswith((b'\xef\xbb\xbf', b'\xff\xfe', b'\xfe\xff')):
            raise InputError(MARKED_ROOM)
    try:
        with open_text(inputs.room) as stream:
            if not isinstance(json.load(stream), dict):
                raise ValueError()
    except ValueError as error:
        raise InputError('Invalid room map. Supply the matching roommap.json from a fresh report.') from error
    recorded = recorded_build(inputs.info)
    origin = 'found' if tool is None else 'remembered' if remembered else 'selected'
    # Only a recording without a version reads the live driver. Its build is a guess, so it ranks the
    # tools but never stops the replay the way a known recording version can.
    driver = live_driver_build() if recorded.number is None else None
    if driver is not None:
        stage(driver_guess_text(driver, anonymize=anonymize), .03)
    try:
        tool = find_lhtool(tool, anonymize=anonymize, recorded=recorded, driver=driver)
    except FileNotFoundError as error:
        if driver is not None and tool is None:
            raise MissingLHTool(driver_note(None, driver, anonymize=anonymize), driver=driver) from error
        raise MissingLHTool(WRONG_LHTOOL if isinstance(error, PickedToolMissing) else MISSING_LHTOOL) from error
    stage(f'Replay tool {origin}' if anonymize else f'Replay tool {origin}: {tool}', .03)
    stage(_compare_versions(tool, recorded, anonymize=anonymize, origin=origin), .04)
    if driver is not None:
        stage(driver_note(tool, driver, anonymize=anonymize, origin=origin), .04)
    return with_scales(inputs), tool


def with_scales(inputs):
    """The inputs with SteamVR's size corrections as they are now. The replay and the name of its saved copy use these."""
    from . import model_scale

    return replace(inputs, model_scale=model_scale.read())


def measure(inputs, scratch, stage, cancel, cut_off=None):
    """Only a fresh replay needs the duration scan and space for a new capture copy."""
    stage('Measuring recording duration', .05)
    try:
        duration = capture_duration(inputs.recording, cancel, cut_off)
    except Unusable:
        raise  # says what to do by itself. A fresh export of the same file would not help
    except (ValueError, EOFError) as error:
        raise ValueError(f'{str(error).rstrip(".")}. Export a fresh report including a recording.') from error
    stage(f'Recording duration {duration:.2f} s ({duration / 60:.2f} min)', .06)
    # The extracted zip members are already on disk and deducted from free space.
    needed = scratch_needed(inputs, duration)
    free = _require_space(scratch, needed)
    stage(f'Scratch {free / GB:.2f} GB free, ~{needed / GB:.3f} GB more needed '
          '(2.2 GB/hour plus replay copies)', .07)
    return duration


def scratch_needed(inputs, duration):
    return estimate_scratch_bytes(duration) + inputs.recording.stat().st_size + inputs.room.stat().st_size


def _tool_command(lhtool):
    # Explicit Python stand-ins let the runner be tested with the same subprocess path.
    return [sys.executable, str(lhtool)] if lhtool.suffix.lower() == '.py' else [str(lhtool)]


def add_priority_argument(parser):
    parser.add_argument('--replay-priority', choices=REPLAY_PRIORITIES, default='normal',
                        help='Windows process priority for offline replay (default: normal)')


def full_speed(handle=None, on=True):
    """Let Windows use the fast cores for a process (default: this one), or decide again. True if it agreed.

    Windows runs work without a window at an energy-saving speed. On a CPU with efficiency
    cores that made a replay take about twice as long. Older versions keep their default.
    """
    if os.name != 'nt':
        return False

    class PowerThrottling(ctypes.Structure):
        _fields_ = [('Version', wintypes.ULONG), ('ControlMask', wintypes.ULONG), ('StateMask', wintypes.ULONG)]

    try:
        kernel = ctypes.WinDLL('kernel32', use_last_error=True)
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        kernel.SetProcessInformation.argtypes = wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD
        state = PowerThrottling(1, 1 if on else 0, 0)  # Control the execution speed: no saving. Or no control.
        return bool(kernel.SetProcessInformation(handle or kernel.GetCurrentProcess(), 4,  # ProcessPowerThrottling
                                                 ctypes.byref(state), ctypes.sizeof(state)))
    except (AttributeError, OSError, ctypes.ArgumentError):
        return False


def _no_error_boxes():
    """A replay has no window, so Windows must not open an error box for it and wait. Child programs inherit this."""
    if os.name == 'nt':
        kernel = ctypes.windll.kernel32
        kernel.SetErrorMode(kernel.GetErrorMode() | 0x8001)  # SEM_FAILCRITICALERRORS | SEM_NOOPENFILEERRORBOX


def _trace_seconds(path):
    """How much recording time the tool has written. Ignore its unfinished last line and never read the whole trace."""
    if not _physical_entry(path, stat.S_ISREG):
        return None
    try:
        with path.open('rb') as stream:
            first = stream.readline(16384)
            size = stream.seek(0, os.SEEK_END)
            stream.seek(max(0, size - 16384))
            tail = stream.read(16384).split(b'\n')[:-1]
        if not tail:
            return None
        start, end = (json.loads(line)['t'] for line in (first, tail[-1]))
        if all(type(t) in (int, float) and math.isfinite(t) for t in (start, end)):
            return end - start
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
        return None  # old tool, busy file or incomplete row: progress is optional


def replay_fraction(fraction):
    """Progress within a normal replay, for a clip or one side of a comparison."""
    return max(0., min(1., (fraction - REPLAY_START) / (REPLAY_END - REPLAY_START)))


def _run_session(command, directory, env, stdout, stderr, cancel, progress=None, replay_priority='normal'):
    with stdout.open('xb') as out, stderr.open('xb') as err:
        _check_steamvr()
        check_cancel(cancel)
        _no_error_boxes()
        try:
            process = subprocess.Popen(command, cwd=directory, env=env, stdin=subprocess.DEVNULL, stdout=out, stderr=err,
                                       creationflags=PRIORITY_FLAGS[replay_priority] | NO_WINDOW)
        except OSError as error:
            raise ToolNotStarted() from error
        with process:
            if replay_priority != 'background':
                full_speed(getattr(process, '_handle', None))
            started = time.monotonic()
            try:
                while True:
                    try:
                        return process.wait(timeout=1)
                    except subprocess.TimeoutExpired:
                        _check_steamvr()
                        check_cancel(cancel)
                        if progress:
                            elapsed = int(time.monotonic() - started)
                            progress(f'Replaying recording ({elapsed} s elapsed)', REPLAY_START)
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


def _failure_message(stderr, stdout, exit_code, keep_scratch, used=None, *, empty=False):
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
    elif empty and not exit_code and not texts[1]:
        # Exit 0 and no error event: the tool did its work. "Stopped with an error (exit 0)" would send
        # the user after versions when the recording simply holds nothing to place.
        message = NO_TRACKING_MESSAGE
    else:
        message = (f'lhtool stopped with an error (exit {exit_code}). '
                   'Check the recording, room map and openhouse version.')
    if used:
        message += f' Used {used}.'
    if keep_scratch:
        message += f' Its log is in {stderr} and stdout.jsonl if you used --keep-scratch.'
    return message


UNREADABLE = (ValueError, TypeError, AttributeError, KeyError, IndexError, OverflowError, RecursionError)


def check_row(row, video=False):
    """Refuse a trace row that a report could not use. True for a device's row, False for one of another kind."""
    if not isinstance(row, dict):
        raise ValueError
    if 'state' not in row:
        return False
    if (not isinstance(row['serial'], str) or not isinstance(row['state'], str)
            or not math.isfinite(row['t']) or row['valid'] not in (True, False)):
        raise ValueError
    if row['valid']:
        if len(row['position']) != 3 or not all(map(math.isfinite, row['position'])):
            raise ValueError
        if len(row['orientation']) != 4 or not all(map(math.isfinite, row['orientation'])):
            raise ValueError
        if not video and row['state'] == 'tracking':
            if not math.isfinite(row['ft']) or not math.isfinite(row['pt']):
                raise ValueError
    return True


def validate_result(result, cancel, *, video=False):
    """Parse the entire replay before reuse, independently of any clip's parity window."""
    from . import driver_log, extract

    try:
        if video:
            from . import video_tracking

            with result.stdout.open('rb') as events:
                video_tracking.stations(json.loads(result.roommap.read_bytes()), events)
        else:
            extract.room_data(result.roommap, result.stdout)
        for _ in driver_log.replay_rows(result.stdout, 0., every=True):
            check_cancel(cancel)
        if file_signature(result.trace.stat()) in result.checked_trace:
            return
        samples = 0
        with open_text(result.trace) as stream:
            for index, line in enumerate(stream):
                if index % 4096 == 0:
                    check_cancel(cancel)
                if not line.strip():
                    continue
                samples += check_row(json.loads(line), video)
        if not samples:
            raise ValueError
    except UNREADABLE as error:
        raise ValueError('Cannot read replay poses, events or room map. Check the recording and replay tool.') from error


def restore_result(root, identity, names, scratch, cancel, *, video=False):
    """A rejected snapshot falls through to the caller's single normal replay."""
    from . import saved

    folder = saved.restore(root, identity, names, scratch, cancel)
    if folder:
        result = ReplayResult(*(folder / name for name in saved.REPLAY_FILES))
        # The digests just matched, and a recording's replay is parsed in full before it is saved
        # (Analysis.save). Video windows are checked again: their station rules depend on the caller.
        if video:
            try:
                validate_result(result, cancel, video=True)
            except (ValueError, OSError):
                return None
        return result
    return None


def run(inputs: Inputs, scratch, *, lhtool: Path | None = None, cancel=None, progress=None, keep_scratch=False,
        video_window: tuple[float, float] | None = None, duration=None, room_digest=None,
        anonymize=False, reuse_replay=False, cache_root=None, replay_priority='normal',
        learn_room: float | None = None, first_seconds: float | None = None, skip_seconds: float = 0.,
        check_trace=None) -> ReplayResult:
    """Replay a capture and return its scratch outputs only after the guard passes.

    With learn_room, replay at most that many seconds without a room map, so lhtool learns the room.
    With first_seconds, replay only that many seconds, with the room map. With skip_seconds, tracking starts that much later.
    check_trace(path) may reject a running clip at a cancellation point. Partial output is never returned or cached.
    """
    if replay_priority not in REPLAY_PRIORITIES:
        raise ValueError('Choose background, normal or fast replay speed.')
    _check_steamvr()
    check_cancel(cancel)
    if inputs.model_scale is None:
        inputs = with_scales(inputs)
    tool = find_lhtool(lhtool)
    location = _scratch_location(scratch)
    if duration is None:
        duration = capture_duration(inputs.recording, cancel)
    options = FULL_OPTIONS
    if video_window is not None:
        start, end = video_window
        if not 0 <= start < end or start >= duration:
            raise ValueError('The recording does not cover the video. Check the capture and OBS times.')
        # Give the solver a warm-up before the requested poses. Filter offline
        # so that the panel does not add the live driver's smoothing delay.
        first, last = max(0., start - 25), min(duration + 1, end + 3)
        options = ['--smoothing', '0', '--from', f'{first:.1f}', '--to', f'{last:.1f}']
        duration = last - first
    elif learn_room is not None:
        duration = min(duration, learn_room)
        options = [*FULL_OPTIONS, '--to', f'{learn_room:.1f}']
    elif first_seconds is not None:
        duration = min(duration, first_seconds)
        options = [*FULL_OPTIONS, '--to', f'{first_seconds:.1f}']
    if skip_seconds:
        options = [*options, '--from', f'{skip_seconds:.1f}']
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
    if learn_room is not None:
        pass  # lhtool writes the room it learned to this name
    elif room_digest is None:
        shutil.copyfile(inputs.room, result.roommap)
    else:
        with inputs.room.open('rb') as reader, result.roommap.open('xb') as writer:
            _copy(reader, writer, cancel, room_digest)
    room = None
    saved = bool(inputs.room_note) and not inputs.archive and learn_room is None
    if not saved and learn_room is None:
        try:
            saved = is_saved_room(inputs.room)  # --room can name the current saved room as well
        except OSError:
            pass
    if saved or video_window is not None:
        # Sample the saved map immediately after copying it. A missing timestamp
        # should not prevent replay of the completed copy.
        try:
            room = inputs.room.stat()
            newer = saved and room.st_mtime_ns > inputs.recording.stat().st_mtime_ns
        except OSError:
            pass
        else:
            if newer:
                print(NEWER_ROOM_WARNING, file=sys.stderr, flush=True)
            elif inputs.room_note and video_window is not None:
                print(inputs.room_note)
    # Validation replays and video windows have no decoded arrays. Key the actual copies,
    # including physical warm-up and the exact rounded video bounds passed to the solver.
    identity = None
    if reuse_replay and not keep_scratch and learn_room is None:
        from . import extract, saved

        root = cache_root or saved.location()
        executable = extract.sha256(tool, cancel)
        identity = saved.replay_key(extract.sha256(capture, cancel), extract.sha256(result.roommap, cancel),
                                    tool, executable, options, anonymize, inputs.model_scale)
        hit = restore_result(root, identity, saved.REPLAY_FILES, location, cancel, video=video_window is not None)
        if hit:
            verify = partial(saved.verify_replay, identity, inputs, tool, options, anonymize, cancel)
            verify()
            _check_steamvr()
            check_cancel(cancel)
            return replace(hit, verify_hit=verify)
    fraction = REPLAY_START
    span = duration - skip_seconds
    end = .9 if learn_room is not None else REPLAY_END

    def tick(label, _):
        nonlocal fraction
        seconds = _trace_seconds(result.trace)
        if seconds is not None and 0 < seconds <= span:
            fraction = max(fraction, REPLAY_START + (end - REPLAY_START) * seconds / span)
        progress(label, fraction)

    if progress:
        progress(f'Replaying recording ({replay_priority} speed)', fraction)
    command = _tool_command(tool) + ['session', capture.name, *SESSION_OPTIONS, *options]
    env = _offline_env(directory, inputs.model_scale)
    real_room = _real_room()
    copied_room = room if video_window is not None else None
    before = _room_snapshot(real_room, copied_room=copied_room)
    guard_message = 'The real room folder changed during the replay: stop and check'

    def poll():
        check_cancel(cancel)
        check_trace(result.trace)

    try:
        exit_code = _run_session(command, directory, env, result.stdout, stderr, poll if check_trace else cancel,
                                 tick if progress else None, replay_priority)
    finally:
        try:
            after = _room_snapshot(real_room, copied_room=copied_room)
        except OSError as error:
            raise RoomChanged(guard_message) from error
        if before != after:
            raise RoomChanged(guard_message)
    _check_steamvr()
    check_cancel(cancel)
    if exit_code or not result.trace.is_file() or not result.trace.stat().st_size or (
            learn_room is None and not result.roommap.is_file()):
        build = lhtool_build(tool)
        # The recovery text is shown in anonymous mode: version only, never the hash or the path.
        used = build.name(anonymize=anonymize) + ('' if anonymize else f' at {tool}')
        empty = not (result.trace.is_file() and result.trace.stat().st_size)
        message = _failure_message(stderr, result.stdout, exit_code, keep_scratch, used, empty=empty)
        if message.startswith(NO_TRACKING_MESSAGE):
            raise EmptyReplay(message, recovery=NO_TRACKING_MESSAGE)
        recovery = None
        if message.startswith(CAPTURE_MESSAGE):
            recovery = (f'Cannot open capture with {build.name(anonymize=True)}. If lhtool is older, '
                        f'use a version at least as new as the recording. {TOOL_HELP}')
        raise LHToolError(message, recovery=recovery)
    if identity:
        validate_result(result, cancel, video=video_window is not None)
        if extract.sha256(tool, cancel) == executable:
            saved.save(root, identity, directory, saved.REPLAY_FILES, cancel)
    return result


def capabilities(lhtool: Path, *, scratch: Path | None = None) -> set[str]:
    """Read the optional capability response, with stock lhtool's usage as a fallback."""
    tool = Path(lhtool).expanduser().resolve(strict=True)
    parent = _scratch_location(scratch)
    parent.mkdir(parents=True, exist_ok=True)
    # Removed afterwards, without following links, like every other work folder.
    with safe_tree.TemporaryFolder(prefix='capabilities-', dir=parent) as folder:
        directory = Path(folder)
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
