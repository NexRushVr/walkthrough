"""Doorman radio readings over time: openhouse driver logs, watch files and Walkthrough's own history.

openhouse keeps only its last two driver logs, so Walkthrough keeps a copy of every Doorman reading it has seen
in its own app-data folder. Reading openhouse logs is read-only and bounded. It follows links and junctions on
purpose: people move openhouse's folders to other drives with junctions, and a read changes nothing there.
The history file is never read or written through a link. New readings later than every saved one are appended;
anything else replaces the file in one step. It is kept below a fixed size and age and checked on every load.
"""

from collections import defaultdict, deque
from collections.abc import Iterable, Sequence
from contextlib import contextmanager, suppress
from copy import deepcopy
import ctypes
from dataclasses import dataclass
from datetime import datetime, time as clock_time, timedelta
from functools import lru_cache
from itertools import combinations
import json
import math
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import stat
from statistics import fmean
import threading
import time
import zipfile
import zlib

from . import replay, safe_tree


FREQUENCIES = tuple(range(2404, 2480, 5))
FREQUENCY_KEYS = frozenset(map(str, FREQUENCIES))
SCAN_ID = re.compile(r"(?:[0-9a-f]{16}|OHDG-[0-9a-f]{8}(?:[0-9a-f]{8})?)", re.I)
SCAN_TIMESTAMP = re.compile(
    r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d(?::\d\d(?:\.\d+)?)?(?:Z|[+-]\d\d:[0-5]\d)?", re.ASCII
)
VIEW_DAYS = 90
HOME_SIZE = 5
FLOOR = 3
SCHEMA = 1
MAX_COLUMNS = 2000
LINE_LIMIT = 64 * 1024  # longer lines are skipped: no Doorman row comes close
SOURCE_LIMIT = 32 * 2**20  # bytes read from one log (openhouse's are about 1 MB); a larger one: newest part
HISTORY_LIMIT = 32 * 2**20  # the history is trimmed, oldest readings first, to stay below this
HISTORY_READ_LIMIT = 48 * 2**20  # a larger history file is refused on load and never overwritten
KEEP_DAYS = 400  # readings older than this, counted back from the newest reading, are dropped
FUTURE_SLACK = timedelta(days=1)  # rows stamped later than this after the computer's clock are skipped
ZIP_MEMBERS = 8  # openhouse logs read from one bug-report zip
ZIP_SCAN_LIMIT = 256 * 2**20  # bytes unpacked from one bug-report zip at most, over all its openhouse logs
LOCK_SECONDS = 10
MIN_PERIOD_WINDOWS = 20  # reporting windows (30 s each) per receiver before a period gets a suggestion
LOG_NAMES = ('openhouse.previous.txt', 'openhouse.txt')
DRIVER_ROW = re.compile(
    r"^(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\.\d{3}) \[\w+\] "
    r"Doorman Dongle (\S+?)(?=[: ])[: ](.*)$"
)
CHANNEL_ROW = re.compile(
    r"channels \(30 s\): home ([\da-fA-F]{4}), mask ([\da-fA-F]{4}) "
    r"\(\d+/\d+ on\), avg loss%:(.*)"
)
SLOT = re.compile(
    r"\bslot (\d+): loss (-?\d+(?:\.\d+)?)%,[^;]*?rssi (-?\d+)/(-?\d+) dBm"
    r"(?:, (\d+) answers from a repeater \((\d+(?:\.\d+)?)%\))?"
)
SYNC = re.compile(r"sync \(30 s\): (leading|following)\b.*?, (\d+) sync losses, (\d+) cycle restarts")
REPEATERS = re.compile(r"^\s*(?:main, )?repeaters in use 0x([\da-fA-F]+)\b")

# Fixed text without paths, dates or identifiers: shown as is, also in anonymous mode.
DAMAGED = ('Your saved wireless history could not be read. Your file was left unchanged. '
           'In Radio history, choose Clear history only if you want to start over.')
TOO_LARGE = ('Your wireless history is too large to read. Your file was left unchanged. '
             'In Radio history, choose Clear history only if you want to start over.')
LINKED = ('The radio history file is a link, a junction or not a plain file. Walkthrough never reads or writes '
          'through links. Clear history removes the link itself, never what it points to, or move it away.')
LINKED_FOLDER = ('The radio history folder, or the Walkthrough folder above it, is a link or a junction. Walkthrough '
                 'never reads or writes through links, and Clear history cannot help here. Move the link away; '
                 'Walkthrough then makes a plain folder.')
LINKED_LOCK = ('The radio history lock file is a link or not a plain file. Move it away; '
               'Walkthrough then makes a new one.')
BUSY = 'Walkthrough is already updating the radio history in another window. Try again in a moment.'
IN_USE = 'Another program keeps the radio history open. Close it and try again.'
BAD_WATCH = 'Choose a radio watch file, all-channel scan or Walkthrough history in JSONL format.'
BAD_ZIP = 'Could not read a bug-report zip. Export the bug report again, or import its logs/openhouse.txt.'
SETTINGS = 'The channel settings file'
NOT_CLEARED = 'The radio history is not a plain file. Walkthrough did not remove it. Move it away yourself.'


class HistoryError(replay.InputError):
    """Fixed text about the history file. It names no path."""


class NoSplit(replay.InputError):
    """Fixed text: why the readings cannot give a day/evening suggestion. Not a failure."""


def _now():
    return _system_clock.now()


_system_clock = datetime


def stamp(value):
    return value.isoformat(timespec="milliseconds")


def local_datetime(value):
    result = datetime.fromisoformat(value)
    if result.tzinfo is not None:
        raise ValueError("Use local timestamps without an offset, as recorded by the driver.")
    return result


def scan_time(value):
    """Use the driver's local clock, including for scans that explicitly supply a UTC offset."""
    # fromisoformat alone accepts a bare date as midnight and arbitrary date/time separators.
    if not isinstance(value, str) or not SCAN_TIMESTAMP.fullmatch(value):
        raise ValueError("A scan needs an explicit date and time.")
    if value.endswith('Z'):
        value = value[:-1] + '+00:00'
    when = datetime.fromisoformat(value)
    if when.tzinfo is not None:
        try:
            when = when.astimezone().replace(tzinfo=None)
        except (OSError, OverflowError) as error:
            raise ValueError from error
    return when.replace(microsecond=when.microsecond // 1000 * 1000)


@lru_cache(maxsize=256)
def receiver_key(serial):
    """Use the same bare uppercase ID for all full spellings. Never infer a match from a short ID."""
    key = serial.upper()
    suffix = key.removeprefix("OHDG-")
    return suffix if len(suffix) == 16 and SCAN_ID.fullmatch(suffix) else serial


def _canonical_event(event):
    serial = receiver_key(event["dongle"])
    return event if serial == event["dongle"] else dict(event, dongle=serial)


@lru_cache(maxsize=256)
def mask_channels(mask):
    return tuple(freq for bit, freq in enumerate(FREQUENCIES) if mask & (1 << bit))


def parse_line(line: str) -> dict | None:
    match = DRIVER_ROW.match(line.rstrip("\r\n"))
    if not match:
        return None
    timestamp, dongle, message = match.groups()
    try:
        event = {"time": local_datetime(timestamp), "dongle": receiver_key(dongle)}
    except ValueError:
        return None
    if match := CHANNEL_ROW.fullmatch(message.rstrip()):
        home, mask = (int(value, 16) for value in match.groups()[:2])
        loss = {}
        for token in match[3].split():
            frequency, _, value = token.partition("=")
            if value == "off":
                loss[frequency] = None
            elif re.fullmatch(r"\d{1,3}(?:\.\d+)?", value):
                loss[frequency] = float(value) if "." in value else int(value)
            else:
                return None
        if _valid_loss(loss):
            return dict(event, type="channels", home=home, mask=mask, loss=loss)
    if message.startswith("link (30 s):"):
        slots = {}
        for slot, loss, dongle_rssi, tracker_rssi, taken, share in SLOT.findall(message):
            values = {"loss": float(loss), "rssi_dbm": [int(dongle_rssi), int(tracker_rssi)]}
            if not _percentage(values["loss"]):
                return None
            if taken:
                values.update(repeater_answers=int(taken), repeater_share_pct=float(share))
            slots[slot] = values
        if slots:
            return dict(event, type="link", slots=slots)
    if match := SYNC.match(message):
        return dict(event, type="sync", role=match[1], losses=int(match[2]), restarts=int(match[3]))
    if match := REPEATERS.match(message):
        state = next((value for value in ("relaying", "standby") if message.endswith(", " + value)), None)
        return dict(event, type="repeaters", mask=int(match[1], 16), state=state)
    return None


@dataclass
class Session:
    label: str
    since: datetime | None
    until: datetime | None
    events: list[dict]
    scan: bool = False
    malformed: int = 0


def encode_row(row):
    return json.dumps(row, default=stamp, allow_nan=False, ensure_ascii=True, separators=(",", ":")) + "\n"


def write_row(output, row):
    output.write(encode_row(row))


def write_header(output, label, since, until, source):
    write_row(output, {"type": "session", "schema": SCHEMA, "label": label,
                       "since": stamp(since), "until": stamp(until), "source": source})


def _percentage(value):
    return type(value) in (int, float) and 0 <= value <= 100


def _valid_loss(loss):
    return isinstance(loss, dict) and bool(loss) and all(
        key in FREQUENCY_KEYS and (value is None or _percentage(value)) for key, value in loss.items()
    )


def _valid_slot(slot):
    def number(value):
        return type(value) in (int, float)

    if not isinstance(slot, dict) or not _percentage(slot.get("loss")):
        return False
    rssi = slot.get("rssi_dbm")
    return (isinstance(rssi, list) and len(rssi) == 2 and all(map(number, rssi))
            and all(number(slot[key]) for key in ("repeater_answers", "repeater_share_pct") if key in slot))


def _valid_event(event):
    if not isinstance(event.get("type"), str) or not isinstance(event.get("dongle"), str):
        return False
    if event["type"] in ("scan", "miss"):
        if not SCAN_ID.fullmatch(event["dongle"]):
            return False
        if event["type"] == "miss":
            return True
        samples = event.get("rssi_dbm")
        # The scan format negates a byte. The all-ones byte denotes a missing sample.
        return (isinstance(samples, dict) and samples.keys() == FREQUENCY_KEYS
                and all(type(v) in (int, float) and -254 <= v <= 0 for v in samples.values()))
    if event["type"] == "link":
        slots = event.get("slots")
        return isinstance(slots, dict) and bool(slots) and all(
            key.isdecimal() and _valid_slot(slot) for key, slot in slots.items()
        )
    if event["type"] == "sync":
        return (isinstance(event.get("role"), str) and type(event.get("losses")) is int
                and type(event.get("restarts")) is int)
    if event["type"] == "repeaters":
        return (type(event.get("mask")) is int and "state" in event
                and (event["state"] is None or isinstance(event["state"], str)))
    if event["type"] != "channels":
        return True
    if type(event.get("home")) is not int or type(event.get("mask")) is not int:
        return False
    return _valid_loss(event.get("loss"))


def _finite_float(token):
    # JSON exponents can overflow even when the token itself is a valid number.
    value = float(token)
    if not math.isfinite(value):
        raise ValueError("Non-finite radio reading")
    return value


def _bounded_lines(stream, limit, cancel=None, *, count_bad=None):
    """Complete lines, at most limit bytes in all. A line longer than LINE_LIMIT is skipped. A last line without
    a newline is ignored: openhouse may still be writing it, and half a row can already look like a valid one."""
    read = count = 0
    skipping = False
    while (want := min(LINE_LIMIT + 1, limit - read)) > 0:
        line = stream.readline(want)
        if not line:
            break
        read += len(line)
        count += 1
        if count % 4096 == 0:
            replay.check_cancel(cancel)
        if line.endswith(b"\n"):
            if skipping:
                if count_bad is not None:
                    count_bad.malformed += 1
                skipping = False
            else:
                yield line
        elif len(line) == want == LINE_LIMIT + 1:
            skipping = True
        else:
            break


def _read_header(lines):
    line = next(lines, b"")
    try:
        header = json.loads(line)
        if not isinstance(header, dict) or header.get("type") != "session" or header.get("schema") != SCHEMA:
            raise ValueError
        parse = scan_time if header.get("source") == "scan" else local_datetime
        since = parse(header["since"]) if header.get("since") is not None else None
        until = parse(header["until"]) if header.get("until") is not None else None
        label = header.get("label", "")
    except (TypeError, ValueError, RecursionError) as exc:
        raise replay.InputError(BAD_WATCH) from exc
    return Session(label if isinstance(label, str) else "", since, until, [], header.get("source") == "scan")


def _decode_rows(lines):
    # Small batches share repeated JSON keys. Isolate damaged lines on failure.
    try:
        rows = json.loads(b"[" + b",".join(lines) + b"]", parse_float=_finite_float, parse_constant=_finite_float)
        if len(rows) == len(lines):
            return rows
    except (ValueError, RecursionError):
        pass
    rows = []
    for line in lines:
        with suppress(ValueError, RecursionError):
            rows.append(json.loads(line, parse_float=_finite_float, parse_constant=_finite_float))
    return rows


def _session_events(lines, session):
    batch = []

    def decoded():
        rows = _decode_rows(batch)
        session.malformed += len(batch) - len(rows)
        for event in rows:
            try:
                if not isinstance(event, dict):
                    raise ValueError
                kind = event["type"]
                if kind == "end":
                    session.until = (scan_time if session.scan else local_datetime)(event["time"])
                    continue
                if session.scan and kind not in ("scan", "miss"):
                    raise ValueError
                if kind == "session" or not _valid_event(event):
                    raise ValueError
                when = (scan_time if kind in ("scan", "miss") else local_datetime)(event["time"])
                if when.year <= 2 or when.year == datetime.max.year:
                    raise ValueError  # leave room for age cutoffs and bin edges
                if kind in ("scan", "miss"):
                    # Keep only the measurement. Never import labels, notes or a validation claim.
                    samples = event.get("rssi_dbm")
                    event = dict(type=kind, dongle=event["dongle"].upper())
                    if kind == "scan":
                        event["rssi_dbm"] = samples
                event["dongle"] = receiver_key(event["dongle"])
                event["time"] = when
                hash(_event_key(event))
            except (ValueError, KeyError, TypeError):
                session.malformed += 1
                continue
            yield event

    for line in lines:
        batch.append(line)
        if len(batch) == 512:
            yield from decoded()
            batch.clear()
    if batch:
        yield from decoded()


def read_session(path, cancel=None):
    """A watch file or history: the header, then every valid row. Damaged rows are skipped."""
    with path.open("rb") as source:
        session, lines, _ = _jsonl_lines(source, cancel)
        session.events.extend(_session_events(lines, session))
    return session


@contextmanager
def open_tailed_file(path):
    if os.name != "nt":
        with path.open("rb") as source:
            yield source
        return

    # Share delete: openhouse can rotate its log, and Walkthrough can replace its history, while this reads.
    import msvcrt
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    create.restype = wintypes.HANDLE
    handle = create(str(path), 0x80000000, 0x7, None, 3, 0x80, None)
    if handle == ctypes.c_void_p(-1).value:
        error = ctypes.get_last_error()
        if error in (2, 3):
            raise FileNotFoundError(str(path))
        raise ctypes.WinError(error)
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except OSError:
        kernel.CloseHandle(wintypes.HANDLE(handle))
        raise
    with os.fdopen(fd, "rb") as source:
        yield source


def _log_events(lines, cancel=None):
    for line in lines:
        event = parse_line(line.decode("utf-8-sig", errors="replace"))
        if event:
            yield event


def _jsonl_lines(source, cancel):
    # Read the header separately so a large scan can still use its newest complete rows.
    size = os.fstat(source.fileno()).st_size
    session = _read_header(_bounded_lines(source, min(size, LINE_LIMIT), cancel))
    partial = size > SOURCE_LIMIT
    if partial and size - SOURCE_LIMIT > source.tell():
        source.seek(size - SOURCE_LIMIT - 1)
        if source.read(1) != b"\n":
            while (piece := source.readline(LINE_LIMIT)) and not piece.endswith(b"\n"):
                pass
    return session, _bounded_lines(source, size - source.tell(), cancel, count_bad=session), partial


def _file_lines(source, cancel):
    """Lines of an open log up to its size when opened, from the newest SOURCE_LIMIT bytes. Returns (lines, partial)."""
    size = os.fstat(source.fileno()).st_size
    start = max(0, size - SOURCE_LIMIT)
    if start:
        source.seek(start - 1)
        # Drop the line the cut falls into, unless the cut is exactly at a line start.
        if source.read(1) != b"\n":
            while (piece := source.readline(LINE_LIMIT)) and not piece.endswith(b"\n"):
                pass
    return _bounded_lines(source, size - source.tell(), cancel), bool(start)


class _Counted:
    """A stream that counts every byte read from it, kept or not."""

    def __init__(self, stream):
        self.stream, self.count = stream, 0

    def readline(self, size=-1):
        line = self.stream.readline(size)
        self.count += len(line)
        return line

    def read(self, size=-1):
        data = self.stream.read(size)
        self.count += len(data)
        return data


def _tail_lines(stream, cancel=None, scan=None):
    """The newest SOURCE_LIMIT bytes of complete lines from a stream that cannot seek, such as a zip member.
    Returns (lines, partial, bytes unpacked). At most scan bytes (default ZIP_SCAN_LIMIT) are unpacked, plus one
    to tell whether more follow. Bytes unpacked counts every byte read, including skipped and unfinished lines."""
    scan = ZIP_SCAN_LIMIT if scan is None else scan
    stream = _Counted(stream)
    kept, size, partial = deque(), 0, False
    for line in _bounded_lines(stream, scan, cancel):
        kept.append(line)
        size += len(line)
        while size > SOURCE_LIMIT:
            size -= len(kept.popleft())
            partial = True
    if stream.read(1):
        partial = True  # longer than the scan budget: the newest part of what was unpacked
    return list(kept), partial, stream.count


class LogTail:
    """Follow the active file and drain its unread bytes after driver rotation. Each read is bounded."""

    CHUNK = 16 * 2**20

    def __init__(self, active):
        previous = active.with_name(active.stem + ".previous" + active.suffix)
        self.paths = (previous, active)
        self.positions = {}
        self.read(prime=True)

    def read(self, prime=False):
        events = []
        for path in self.paths:
            try:
                with open_tailed_file(path) as source:
                    info = os.fstat(source.fileno())
                    identity = info.st_dev, info.st_ino
                    offset, marker, pending = self.positions.get(identity, (0, b"", b""))
                    if prime:
                        offset = info.st_size
                    elif marker:
                        source.seek(offset - len(marker))
                        if source.read(len(marker)) != marker:
                            offset, pending = 0, b""
                    if offset > info.st_size:
                        offset, pending = 0, b""  # truncated and rewritten
                    source.seek(offset)
                    new = b"" if prime else source.read(self.CHUNK)
                    offset = source.tell()
                    source.seek(max(0, offset - 128))
                    marker = source.read(min(offset, 128))
                    lines = (pending + new).split(b"\n")
                    rest = lines.pop()
                    if len(rest) > LINE_LIMIT:
                        rest = b""  # an overlong unterminated line is never a Doorman row
                    self.positions[identity] = offset, marker, rest
                    for line in lines:
                        if len(line) > LINE_LIMIT:
                            continue
                        if event := parse_line(line.decode("utf-8-sig", errors="replace")):
                            events.append(event)
            except FileNotFoundError:
                continue
        return events


def watch(log: Path, output: Path, seconds: float, label: str, *, stop=None) -> int:
    """Record newly logged observations into a new watch file until the time is up, stop is set or Ctrl+C."""
    output = replay._scratch_location(output)
    tail = LogTail(log)
    since = datetime.now()
    deadline = time.monotonic() + seconds
    count = 0

    def drain(stream):
        nonlocal count
        for event in tail.read():
            if event["time"] >= since:
                write_row(stream, event)
                count += 1

    with output.open("x", encoding="utf-8", buffering=1) as stream:
        write_header(stream, label, since, since + timedelta(seconds=seconds), "log")
        try:
            with suppress(KeyboardInterrupt):
                while time.monotonic() < deadline and not (stop is not None and stop.is_set()):
                    drain(stream)
                    time.sleep(max(0, min(.5, deadline - time.monotonic())))
            drain(stream)
        finally:
            write_row(stream, {"type": "end", "time": stamp(datetime.now())})
    return count


def watch_history(log: Path | None = None, *, stop, seconds: float | None = None, flush_seconds: float = 60,
                  history: Path | None = None, on_flush=None, output: Path | None = None, label: str = "room") -> int:
    """Save newly logged observations into the history every flush_seconds and when stopped.

    Runs in the caller's thread until stop is set, the time is up or Ctrl+C. Returns the readings added.
    output also writes every new reading to a new watch file, as walkthrough radio watch -o does.
    """
    log = log or default_log_folder() / LOG_NAMES[1]
    if output is not None:
        output = replay._scratch_location(output)
        with output.open("x", encoding="utf-8", buffering=1) as stream:
            since = _now()
            write_header(stream, label, since, since + timedelta(seconds=seconds or 0), "log")
            try:
                return _watch_history(log, stop, seconds, flush_seconds, history, on_flush, stream)
            finally:
                write_row(stream, {"type": "end", "time": stamp(_now())})
    return _watch_history(log, stop, seconds, flush_seconds, history, on_flush, None)


def _watch_history(log, stop, seconds, flush_seconds, history, on_flush, stream):
    tail = LogTail(log)
    since = _now()
    deadline = None if seconds is None else time.monotonic() + seconds
    flushed = time.monotonic()
    pending, added = [], 0

    def read():
        new = [event for event in tail.read() if event["time"] >= since]
        if stream is not None:
            for event in new:
                write_row(stream, event)
        pending.extend(new)

    def flush():
        nonlocal added, flushed
        if pending:
            update = merge_history(pending, history=history)
            added += update.added
            pending.clear()
            if on_flush is not None:
                on_flush(update)
        flushed = time.monotonic()

    try:
        while not stop.is_set() and (deadline is None or time.monotonic() < deadline):
            read()
            if time.monotonic() - flushed >= flush_seconds:
                flush()
            stop.wait(.5 if deadline is None else max(0, min(.5, deadline - time.monotonic())))
    except KeyboardInterrupt:
        pass
    read()
    flush()
    return added


def default_log_folder() -> Path:
    return replay._local_appdata() / "openhouse" / "logs"


def _default_log_ids():
    folder = default_log_folder()
    identities = {}
    for name in LOG_NAMES:
        path = folder / name
        try:
            info = path.stat()
        except OSError:
            continue
        if stat.S_ISREG(info.st_mode):
            identities[path] = info.st_dev, info.st_ino
    return identities


def default_logs() -> list[Path]:
    return list(_default_log_ids())


def _default_log_paths():
    # Rotation between opens can move an unread current log to the previous path.
    before = _default_log_ids()
    for _ in range(3):
        yield from before
        after = _default_log_ids()
        if before == after:
            break
        before = after


def history_folder() -> Path:
    return replay._local_appdata() / "Walkthrough" / "radio"


def history_path() -> Path:
    return history_folder() / "history.jsonl"


def _event_key(event):
    key = event["type"], event["time"], event.get("dongle")
    if event["type"] == "channels":
        # Keep disagreements for unique_channel_events, including off (None) versus absent (-1).
        loss = event.get("loss", {})
        key += (event.get("home"), event.get("mask"), tuple(loss.get(f, -1) for f in FREQUENCY_KEYS))
    if event["type"] == "repeaters":
        key += (event.get("mask"), event.get("state"))
    if event["type"] == "sync":
        key += (event.get("role"), event.get("losses"), event.get("restarts"))
    return key


class _CanonicalEvents(tuple):
    """A batch whose identities and duplicate keys have already been resolved for all views."""


def canonical_events(events):
    """Collapse identical copies. Keep differing samples at one instant visible to charts and split checks."""
    if isinstance(events, _CanonicalEvents):
        return events
    first, conflicts, rows = {}, defaultdict(list), []
    sync = {}
    for event in events:
        event = _canonical_event(event)
        key = _event_key(event)
        if event["type"] == "sync":
            # Keep both readings on disk. In views count neither side of a disputed window.
            index = sync.setdefault((event["dongle"], event["time"]), len(rows))
            if index < len(rows):
                if _event_key(rows[index]) != key:
                    rows[index] = dict(type="sync_conflict", dongle=event["dongle"], time=event["time"])
                continue
        elif key not in first:
            first[key] = event
        elif first[key] == event or event in conflicts[key]:
            continue
        else:
            conflicts[key].append(event)
        rows.append(event)
    return _CanonicalEvents(rows)


@dataclass
class _Read:
    """What reading the sources found, besides the readings."""
    oldest: str | None = None  # file name of the source holding the oldest reading
    skipped: int = 0  # readings stamped in the future
    partial: int = 0  # sources read in part only (very large)
    malformed: int = 0


def _zip_events(path, read, cancel):
    try:
        with zipfile.ZipFile(path) as archive:
            members = [item for item in archive.infolist()
                       if not item.is_dir() and PurePosixPath(item.filename).name.lower() in LOG_NAMES]
            # The current log first: it holds the newest readings, and the budget below covers the whole zip.
            # Readings are merged by key, so the reading order does not change the result.
            members.sort(key=lambda item: (-LOG_NAMES.index(PurePosixPath(item.filename).name.lower()),
                                           item.filename))
            budget = ZIP_SCAN_LIMIT  # for the whole zip, so a zip of many large logs stays bounded too
            for item in members[:ZIP_MEMBERS]:
                replay.check_cancel(cancel)
                name = PurePosixPath(item.filename).name.lower()
                if budget <= 0:
                    read.partial += 1
                    continue
                with archive.open(item) as stream:
                    lines, partial, unpacked = _tail_lines(stream, cancel, budget)
                budget -= unpacked
                read.partial += partial
                for event in _log_events(lines):
                    yield name, event
    except replay.RunCancelled:
        raise
    except (zipfile.BadZipFile, zipfile.LargeZipFile, zlib.error, EOFError, RuntimeError, NotImplementedError,
            ValueError) as error:
        raise replay.InputError(BAD_ZIP) from error


def _source_events(path, read, *, missing_ok=False, cancel=None):
    """(source name, reading) pairs from one log, watch file, history or bug-report zip."""
    suffix = path.suffix.lower()
    try:
        if suffix == ".zip":
            yield from _zip_events(path, read, cancel)
            return
        with open_tailed_file(path) as source:
            if suffix == ".jsonl":
                session, lines, partial = _jsonl_lines(source, cancel)
                read.partial += partial
                for event in _session_events(lines, session):
                    yield path.name.lower(), event
                read.malformed += session.malformed
                return
            lines, partial = _file_lines(source, cancel)
            read.partial += partial
            for event in _log_events(lines):
                yield path.name.lower(), event
    except FileNotFoundError:
        if not missing_ok:
            raise


def _collect(paths, since=None, until=None, cancel=None, read=None, *, include_logs=False):
    def sources():
        if paths is None or include_logs:
            for path in _default_log_paths():
                yield path, True  # the current log can rotate between listing and opening
        for path in paths or ():
            yield path, False

    read = read if read is not None else _Read()
    events = {}
    oldest_time = None
    latest = _now() + FUTURE_SLACK
    for path, optional in sources():
        replay.check_cancel(cancel)
        for name, event in _source_events(Path(path), read, missing_ok=optional, cancel=cancel):
            when = event["time"]
            if when > latest:
                read.skipped += 1
                continue
            if (since is not None and when < since) or (until is not None and when >= until):
                continue
            events.setdefault(_event_key(event), event)
            if oldest_time is None or when < oldest_time:
                read.oldest, oldest_time = name, when
    replay.check_cancel(cancel)
    return sorted(events.values(), key=lambda event: event["time"]), read


def read_sources(paths: Sequence[Path], since: datetime | None = None,
                 until: datetime | None = None, *, cancel=None) -> list[dict]:
    """Merge observations in [since, until), keeping the first copy of each row."""
    events, _ = _collect(paths, since, until, cancel)
    return events


@dataclass(frozen=True)
class HistoryUpdate:
    added: int
    first: datetime | None
    last: datetime | None
    gap: tuple[datetime, datetime] | None
    total: int = 0
    skipped: int = 0  # readings stamped more than a day after the computer's clock
    partial: int = 0  # sources too large to read whole: only their newest part was read
    dropped: int = 0  # saved readings removed, oldest first, to keep the history within its size and age limits
    too_old: int = 0  # new readings not added: older than everything the size and age limits keep

    malformed: int = 0

    @property
    def limited(self):
        return self.first is not None and self.last - self.first > timedelta(days=VIEW_DAYS)


def _plain_file(path, message=LINKED):
    """lstat of a plain local file with one name, None if missing. Raises HistoryError for anything else."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if (not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or info.st_nlink != 1):
        raise HistoryError(message)
    return info


def _plain_folders(folder, create):
    """Check, and create if asked, the history folder and its parent without following links."""
    replay._scratch_location(folder)  # never inside openhouse's or SteamVR's own folders
    for part in (folder.parent, folder):
        if os.path.lexists(part):
            if not replay._physical_entry(part, stat.S_ISDIR):
                raise HistoryError(LINKED_FOLDER)
        elif create:
            part.mkdir(mode=0o700)
            if not replay._physical_entry(part, stat.S_ISDIR):
                raise HistoryError(LINKED_FOLDER)
        else:
            return False
    return True


def history_version(history=None):
    """Identify a plain history file, including replacements and appends by other windows."""
    path = history_path() if history is None else history
    if not _plain_folders(path.parent, create=False) or (info := _plain_file(path)) is None:
        return path, None
    return path, info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


@dataclass
class HistorySnapshot:
    """Optional handoff from a no-op merge to the immediately following view."""
    version: tuple | None = None
    events: list | None = None


def load_history(history: Path | None = None, *, since: datetime | None = None, cancel=None) -> list[dict]:
    """Every valid reading in the history, sorted. Missing or empty: []. Damaged, too large or linked: HistoryError."""
    history = history_path() if history is None else history
    if not _plain_folders(history.parent, create=False):
        return []
    info = _plain_file(history)
    if info is None or info.st_size == 0:
        return []
    if info.st_size > HISTORY_READ_LIMIT:
        raise HistoryError(TOO_LARGE)
    with open_tailed_file(history) as source:
        opened = os.fstat(source.fileno())
        if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino) or opened.st_size > HISTORY_READ_LIMIT:
            raise HistoryError(LINKED)
        lines = _bounded_lines(source, HISTORY_READ_LIMIT, cancel)
        try:
            session = _read_header(lines)
        except replay.InputError as error:
            raise HistoryError(DAMAGED) from error
        events = {}
        for event in _session_events(lines, session):
            if since is None or event["time"] >= since:
                events.setdefault(_event_key(event), event)
    replay.check_cancel(cancel)
    return sorted(events.values(), key=lambda event: event["time"])


_THREADS = threading.Lock()


@contextmanager
def _history_lock(folder, cancel=None):
    """One writer at a time: threads of this process, and other Walkthrough windows through a lock file."""
    deadline = time.monotonic() + LOCK_SECONDS
    while not _THREADS.acquire(timeout=.05):
        replay.check_cancel(cancel)
        if time.monotonic() >= deadline:
            raise HistoryError(BUSY)
    try:
        path = folder / "history.lock"
        _plain_file(path, LINKED_LOCK)
        with path.open("a+b") as handle:
            before = _plain_file(path, LINKED_LOCK)
            opened = os.fstat(handle.fileno())
            if before is None or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
                raise HistoryError(LINKED_LOCK)
            while True:
                replay.check_cancel(cancel)
                try:
                    _lock_byte(handle, True)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise HistoryError(BUSY) from None
                    time.sleep(.05)
            try:
                yield
            finally:
                _lock_byte(handle, False)
    finally:
        _THREADS.release()


def _lock_byte(handle, lock):
    handle.seek(0)
    if os.name == "nt":
        import msvcrt
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK if lock else msvcrt.LK_UNLCK, 1)
    else:
        import fcntl
        fcntl.flock(handle.fileno(), (fcntl.LOCK_EX | fcntl.LOCK_NB) if lock else fcntl.LOCK_UN)


def _bounded(events):
    """Encoded rows, newest kept: at most KEEP_DAYS back from the newest reading and HISTORY_LIMIT bytes."""
    if not events:
        return [], 0
    cutoff = events[-1]["time"] - timedelta(days=KEEP_DAYS)
    rows, size = [], 0
    for event in replay.interruptible(reversed(events)):
        if event["time"] < cutoff:
            break
        row = encode_row(event)
        if size + len(row) > HISTORY_LIMIT - 1024:
            # Receivers can be interleaved. Never keep just part of the boundary timestamp.
            while rows and events[-len(rows)]["time"] == event["time"]:
                rows.pop()
            break
        rows.append(row)
        size += len(row)
    rows.reverse()
    return rows, len(events) - len(rows)


def validated_receivers(history=None):
    """Trust checks only in this computer's own history. Never import them from a source file."""
    path = history if history is not None else history_path()
    if not _plain_folders(path.parent, create=False) or not (info := _plain_file(path)) or not info.st_size:
        return set()
    with open_tailed_file(path) as source:
        opened = os.fstat(source.fileno())
        if (opened.st_dev, opened.st_ino) != (info.st_dev, info.st_ino):
            raise HistoryError(LINKED)
        try:
            header = json.loads(source.readline(LINE_LIMIT))
            if isinstance(header, dict) and header.get("source") == "history" and header.get("schema") == SCHEMA:
                ids = header.get("validated", [])
                if isinstance(ids, list):
                    return {receiver_key(key) for key in ids if isinstance(key, str) and SCAN_ID.fullmatch(key)}
        except (ValueError, RecursionError):
            pass
    return set()


def _private_output(path):
    # Protect the file itself, including in a radio directory made by an older version.
    if os.name == "nt":
        import msvcrt
        with safe_tree.held(path.parent) as folder:
            handle = safe_tree._open_at(folder.handle, path.name, 0x40000000, 0, safe_tree._CREATE)
        try:
            fd = msvcrt.open_osfhandle(handle, os.O_WRONLY | os.O_BINARY)
        except OSError:
            safe_tree._close(handle)
            raise
    else:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    return os.fdopen(fd, "w", encoding="utf-8", newline="\n")


def _replace_history(history, events, rows, *, validated=None):
    """Write the history (events, already encoded as rows) beside itself, then replace it in one step."""
    folder = history.parent
    staged = folder / f"history.{os.getpid()}.{secrets.token_hex(4)}.new"
    try:
        if validated is None:
            validated = validated_receivers(history)
        with _private_output(staged) as output:
            first, last = (events[0]["time"], events[-1]["time"]) if events else (None, None)
            if validated or not events:
                header = encode_row(dict(type="session", schema=SCHEMA, label="History", source="history",
                                         since=first, until=last, validated=sorted(validated)))
                if len(header) > min(1024, LINE_LIMIT):
                    raise HistoryError("The history header has no room for another receiver check.")
                output.write(header)
            else:
                write_header(output, "History", first, last, "history")
            output.writelines(rows)
            output.flush()
            os.fsync(output.fileno())
        # Check again right before the swap: a link that appeared meanwhile is never replaced or written through.
        deadline = time.monotonic() + LOCK_SECONDS
        while True:
            _plain_folders(folder, create=False)
            _plain_file(history)
            try:
                os.replace(staged, history)
                break
            except PermissionError:
                # Windows refuses while a reader has the old file open. Readers are short; wait for them.
                if time.monotonic() >= deadline:
                    raise HistoryError(IN_USE) from None
                time.sleep(.05)
    finally:
        if replay._physical_entry(staged, stat.S_ISREG):
            staged.unlink()


STALE = re.compile(r"history\.\d+\.[0-9a-f]{8}\.new")


def _clean_stale(folder):
    """Remove staged files a closed or crashed writer left. Called with the lock held, so none is being written.
    Only Walkthrough's own name pattern, only plain files; a link is never followed or removed here."""
    with os.scandir(folder) as entries:
        for entry in entries:
            if STALE.fullmatch(entry.name) and replay._physical_entry(Path(entry.path), stat.S_ISREG):
                with suppress(OSError):
                    os.unlink(entry.path)


@dataclass(frozen=True)
class _Saved:
    first: datetime
    last: datetime
    last_keys: frozenset  # keys of the saved readings stamped exactly at last
    count: int
    info: os.stat_result


def _saved_state(history):
    """First and last reading time and row count of the saved history, read without decoding every row.
    None when the file is missing or its first or last line cannot be read cheaply: the caller then loads it."""
    info = _plain_file(history)
    if info is None or not 0 < info.st_size <= HISTORY_READ_LIMIT:
        return None
    with open_tailed_file(history) as source:
        opened = os.fstat(source.fileno())
        if (opened.st_dev, opened.st_ino, opened.st_size) != (info.st_dev, info.st_ino, info.st_size):
            return None
        try:
            header = json.loads(source.readline(LINE_LIMIT))
            first = local_datetime(header["since"])
            offset = max(0, info.st_size - LINE_LIMIT)
            source.seek(offset)
            tail = source.read()
            if not tail.endswith(b"\n"):
                return None
            last, last_keys, complete = None, set(), False
            # Readings from several receivers often share one timestamp: collect every saved key at the last one.
            # The chunk's first piece is the header or a cut line: never read as a reading.
            for line in reversed(tail[:-1].split(b"\n")[1:]):
                row = json.loads(line)
                if not (isinstance(row, dict) and _valid_event(row)):
                    return None
                row["time"] = (scan_time if row["type"] in ("scan", "miss") else local_datetime)(row["time"])
                if last is not None and row["time"] != last:
                    complete = True
                    break
                last = row["time"]
                last_keys.add(_event_key(_canonical_event(row)))
            if last is None or not (complete or offset == 0):
                return None
        except (ValueError, KeyError, TypeError, RecursionError):
            return None
        source.seek(0)
        count = sum(chunk.count(b"\n") for chunk in iter(lambda: source.read(1 << 20), b"")) - 1
    return _Saved(first, last, frozenset(last_keys), count, info)


def _append_history(history, rows, saved):
    """Append encoded rows to the saved file. Refuses unless it is still the same plain file at the same size."""
    expected = saved.info.st_dev, saved.info.st_ino, saved.info.st_size

    def same(info):
        return info is not None and (info.st_dev, info.st_ino, info.st_size) == expected and info.st_nlink == 1

    if not same(_plain_file(history)):
        raise HistoryError(LINKED)
    fd = os.open(history, os.O_WRONLY | os.O_APPEND | getattr(os, "O_BINARY", 0))
    with os.fdopen(fd, "ab") as output:
        # The name must still be that plain file, not a link to it: checked again after opening.
        if not (same(os.fstat(output.fileno())) and same(_plain_file(history))):
            raise HistoryError(LINKED)
        output.write("".join(rows).encode("ascii"))
        output.flush()
        os.fsync(output.fileno())


def merge_history(events: list[dict], *, history: Path | None = None, cancel=None, read: _Read | None = None,
                  snapshot: HistorySnapshot | None = None) -> HistoryUpdate:
    """Add readings the history does not have yet. Readings stamped in the future are never added, and readings
    the size and age limits would remove at once are not counted as added."""
    history = history_path() if history is None else history
    read = read or _Read()
    latest = _now() + FUTURE_SLACK
    fresh = {}
    for event in events:
        if event.get("type") in ("scan", "miss") and not _valid_event(event):
            read.malformed += 1
            continue
        if event["time"] > latest:
            read.skipped += 1
        else:
            event = _canonical_event(event)
            fresh.setdefault(_event_key(event), event)
    if not fresh and not os.path.lexists(history):
        if os.path.lexists(history.parent):
            _plain_folders(history.parent, create=False)
        return HistoryUpdate(0, None, None, None, skipped=read.skipped, partial=read.partial,
                             malformed=read.malformed)
    _plain_folders(history.parent, create=True)
    with _history_lock(history.parent, cancel):
        _clean_stale(history.parent)
        start = min((event["time"] for event in fresh.values()), default=None)

        def gap_after(last):
            if start is not None and start - last > timedelta(minutes=10) and read.oldest == LOG_NAMES[0]:
                return last, start
            return None

        # Only newer readings, within the limits: append them instead of rewriting the file.
        # Importing a scan into an older file also upgrades its permissions on replacement.
        scanning = any(row["type"] in ("scan", "miss") for row in fresh.values())
        saved = _saved_state(history) if fresh and not scanning else None
        if saved is not None and start >= saved.last:
            new = sorted((event for key, event in fresh.items() if key not in saved.last_keys),
                         key=lambda event: event["time"])
            rows = [encode_row(event) for event in new]
            if not new:
                return HistoryUpdate(0, saved.first, saved.last, gap_after(saved.last), saved.count, read.skipped,
                                     read.partial, malformed=read.malformed)
            if (saved.info.st_size + sum(map(len, rows)) <= HISTORY_LIMIT - 1024
                    and new[-1]["time"] - timedelta(days=KEEP_DAYS) <= saved.first):
                replay.check_cancel(cancel)
                _append_history(history, rows, saved)
                return HistoryUpdate(len(new), saved.first, new[-1]["time"], gap_after(saved.last),
                                     saved.count + len(new), read.skipped, read.partial, malformed=read.malformed)
        version = history_version(history) if snapshot is not None else None
        known = load_history(history, cancel=cancel)
        keys = {_event_key(event) for event in known} if fresh else set()
        new = {key: event for key, event in fresh.items() if key not in keys}
        if not new and snapshot is not None:
            snapshot.version, snapshot.events = version, known
        gap = gap_after(known[-1]["time"]) if known else None
        kept, dropped, too_old = known, 0, 0
        if new:
            replay.check_cancel(cancel)
            merged = sorted([*known, *new.values()], key=lambda event: event["time"])
            rows, removed = _bounded(merged)
            too_old = sum(1 for event in merged[:removed] if _event_key(event) in new)
            # A late conflict may drop a saved window even when none of the new rows fit.
            if too_old < len(new) or (removed > too_old and start <= known[-1]["time"]):
                # Once the replace starts it finishes: the counts below match what was saved.
                kept, dropped = merged[removed:], removed - too_old
                replay.check_cancel(cancel)
                _replace_history(history, kept, rows)
        return HistoryUpdate(len(new) - too_old, kept[0]["time"] if kept else None,
                             kept[-1]["time"] if kept else None, gap, len(kept), read.skipped, read.partial,
                             dropped, too_old, read.malformed)


def update_history(history: Path | None = None, sources: Sequence[Path] | None = None, *,
                   cancel=None, snapshot: HistorySnapshot | None = None, include_logs: bool = False) -> HistoryUpdate:
    """Read the chosen files into history. Include the current logs when requested or when no sources are given.

    A gap only means a span without readings: it cannot prove that a session was lost.
    """
    events, read = _collect(sources, cancel=cancel, include_logs=include_logs)
    return merge_history(events, history=history, cancel=cancel, read=read, snapshot=snapshot)


def clear_history(history: Path | None = None) -> bool:
    """Remove the history file (a link is removed as the link only). Returns whether there was one."""
    history = history_path() if history is None else history
    if not _plain_folders(history.parent, create=False):
        return False
    with _history_lock(history.parent):
        _clean_stale(history.parent)
        try:
            info = history.lstat()
        except FileNotFoundError:
            return False
        reparse = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        if stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
            history.unlink()  # a hard link or symlink loses this name only
        elif stat.S_ISDIR(info.st_mode) and reparse:
            os.rmdir(history)  # a junction: removes the link, never its target
        else:
            raise HistoryError(NOT_CLEARED)
    return True


def view_events(history: Path | None = None, *, since: datetime | None = None, days: int = VIEW_DAYS, cancel=None,
                snapshot: HistorySnapshot | None = None):
    """The history from since, or its newest days (counted back from the newest reading). Returns (events, limited)."""
    replay.check_cancel(cancel)
    if snapshot is not None and snapshot.events is not None and snapshot.version == history_version(history):
        events = snapshot.events
    else:
        events = load_history(history, cancel=cancel)
    limited = False
    if since is not None:
        events = [event for event in events if event["time"] >= since]
    elif events and events[-1]["time"] - events[0]["time"] > timedelta(days=days):
        cutoff = events[-1]["time"] - timedelta(days=days)
        events = [event for event in events if event["time"] >= cutoff]
        limited = True
    return events, limited


@dataclass(frozen=True)
class ChannelGrid:
    dongle: str
    starts: list[datetime]
    bin_minutes: int
    frequencies: tuple[int, ...]
    loss: list[list[float | None]]
    off_only: list[list[bool]]


@dataclass(frozen=True)
class ClockGrid:
    dongle: str
    frequencies: tuple[int, ...]
    loss: list[list[float | None]]
    windows: list[list[int]]
    days: int


def bucket_start(when, seconds):
    midnight = when.replace(hour=0, minute=0, second=0, microsecond=0)
    bins = (when - midnight) // timedelta(seconds=seconds)
    return midnight + timedelta(seconds=bins * seconds)


def _channel_groups(events):
    groups = defaultdict(list)
    for event in canonical_events(events):
        if event["type"] == "channels":
            groups[event["dongle"]].append(event)
    return groups


def _grid_cells(rows, column, width):
    """Collect numeric windows separately from explicit off readings."""
    totals = defaultdict(float)
    counts = defaultdict(int)
    off = set()
    for event in rows:
        index = column(event["time"])
        for frequency, value in event["loss"].items():
            key = int(frequency), index
            if value is None:
                off.add(key)
            else:
                totals[key] += value
                counts[key] += 1
    loss = [[totals[freq, i] / count if (count := counts.get((freq, i))) else None
             for i in range(width)] for freq in FREQUENCIES]
    return loss, counts, off


def channel_bins(rows, bin_minutes=None):
    """Choose starts and resolution for one receiver, without aggregating any values."""
    if bin_minutes is not None and bin_minutes <= 0:
        raise ValueError("Bin size must be positive.")
    first = min(row["time"] for row in rows)
    last = max(row["time"] for row in rows)
    sizes = (bin_minutes,) if bin_minutes is not None else (1, 5, 10, 30, 60)
    for minutes in sizes:
        start = bucket_start(first, minutes * 60)
        step = timedelta(minutes=minutes)
        width = (last - start) // step + 1
        if width <= 192:
            break
    if width > MAX_COLUMNS or last - bucket_start(first, 3600) >= timedelta(hours=MAX_COLUMNS):
        raise ValueError("Too many columns for this bin size. Use larger bins or narrow the date range.")
    return [start + i * step for i in range(width)], minutes


def channel_grids(events: list[dict], bin_minutes: int | None = None) -> dict[str, ChannelGrid]:
    """Bin each dongle's loss by local time, leaving gaps between readings."""
    if bin_minutes is not None and bin_minutes <= 0:
        raise ValueError("Bin size must be positive.")
    grids = {}
    for dongle, rows in _channel_groups(events).items():
        starts, minutes = channel_bins(rows, bin_minutes)
        start, step, width = starts[0], timedelta(minutes=minutes), len(starts)
        loss, numeric, off = _grid_cells(rows, lambda when: (when - start) // step, width)
        off_only = [[(freq, i) in off and (freq, i) not in numeric
                     for i in range(width)] for freq in FREQUENCIES]
        grids[dongle] = ChannelGrid(dongle, starts, minutes, FREQUENCIES, loss, off_only)
    return grids


def clock_grids(events: list[dict]) -> dict[str, ClockGrid]:
    """Average numeric loss by local hour across all dates for each dongle."""
    grids = {}
    for dongle, rows in _channel_groups(events).items():
        loss, counts, _ = _grid_cells(rows, lambda when: when.hour, 24)
        windows = [[counts[freq, hour] for hour in range(24)] for freq in FREQUENCIES]
        days = len({row["time"].date() for row in rows})
        grids[dongle] = ClockGrid(dongle, FREQUENCIES, loss, windows, days)
    return grids


def settings_path() -> Path | None:
    """Where openhouse keeps its settings, whether or not the file exists yet. Only ever read."""
    appdata = os.environ.get("APPDATA")
    return Path(appdata) / "lh" / "settings.json" if appdata else None


def default_settings() -> Path | None:
    path = settings_path()
    return path if path is not None and path.is_file() else None


def read_policy(path: Path | None) -> dict:
    if path is None:
        return {}

    def reject_constant(value):
        raise ValueError(f"Invalid JSON constant: {value}")

    def check_channels(field, values):
        if not isinstance(values, list) or any(type(value) is not int for value in values):
            raise replay.InputError(f"{SETTINGS}: {field} must be a list of whole numbers.")

    try:
        with path.open(encoding="utf-8-sig") as source:
            settings = json.load(source, parse_constant=reject_constant)
    except FileNotFoundError:
        return {}
    except ValueError as exc:
        raise replay.InputError(f"{SETTINGS} does not contain valid JSON.") from exc
    if not isinstance(settings, dict) or not isinstance(settings.get("doormanChannels", {}), dict):
        raise replay.InputError(f"{SETTINGS} must contain an object with an optional doormanChannels object.")
    policy = settings.get("doormanChannels", {})
    check_channels("blacklist", policy.get("blacklist", []))
    if not isinstance(policy.get("tuning", {}), dict):
        raise replay.InputError(f"{SETTINGS}: tuning must be an object.")
    rules = policy.get("dongles", {})
    if not isinstance(rules, dict):
        raise replay.InputError(f"{SETTINGS}: dongles must be an object.")
    for rule in rules.values():
        if not isinstance(rule, dict):
            raise replay.InputError(f"{SETTINGS}: a dongle rule must be an object.")
        if "mode" in rule and not isinstance(rule["mode"], str):
            raise replay.InputError(f"{SETTINGS}: mode in a dongle rule must be a string.")
        check_channels("channels in a dongle rule", rule.get("channels", []))
    return policy


def in_evening(when, morning, evening):
    return when.time() >= evening or when.time() < morning


def loss_evidence(events, start, evening, morning):
    samples, endpoints = defaultdict(list), defaultdict(list)
    for event in replay.interruptible(events):
        dongle, when = event["dongle"], event["time"]
        if in_evening(when, morning, evening) != (start == "evening"):
            continue
        active = mask_channels(event["mask"])
        for frequency, value in event["loss"].items():
            if value is not None:
                samples[dongle, int(frequency)].append(value)
        losses = [event["loss"].get(str(frequency)) for frequency in active]
        if losses and all(value is not None for value in losses):
            endpoints[dongle, event["home"]].append(fmean(losses))
    return samples, endpoints


@dataclass(frozen=True)
class HomeEstimate:
    loss: float | None
    floor_hops: tuple
    supported: int


def estimate_home(home, measured, floor_size):
    supported = sorted((measured[freq], freq) for freq in home if freq in measured)
    used = supported[:floor_size]
    if len(used) < floor_size:
        return HomeEstimate(None, (), len(supported))
    return HomeEstimate(fmean(loss for loss, _ in used), tuple(freq for _, freq in used), len(supported))


def best_split(dongles, available, measured, current, locked):
    """Search every disjoint partition for the lowest measured floor.

    Ties on the floor go to the home with more measured channels, so a channel that was never measured, or only
    ever switched off, counts against a home rather than for it; then to the lower mean over the measured
    channels; then to the fewest changes. When the estimate does not improve, the current homes stay, and a
    receiver whose own estimate does not improve keeps its home when no other proposed home needs its channels.
    """
    # When all usable measurements already belong to disjoint, allowed homes,
    # no reassignment can improve a score, and staying put wins every tie.
    in_use = {freq for d in dongles for freq in current[d]}
    if (len(in_use) == HOME_SIZE * len(dongles) and in_use.issubset(available)
            and all(len(current[d]) == HOME_SIZE and measured[d].keys() <= set(current[d]) for d in dongles)):
        return current

    homes = {}
    options = {}
    for indexes in replay.interruptible(combinations(range(len(available)), HOME_SIZE), 256):
        mask = sum(1 << i for i in indexes)
        homes[mask] = home = tuple(available[i] for i in indexes)
        for dongle in dongles:
            estimate = estimate_home(home, measured[dongle], HOME_SIZE if locked else FLOOR)
            overall = [measured[dongle][freq] for freq in home if freq in measured[dongle]]
            options[dongle, mask] = (int(estimate.loss is None), estimate.loss or 0, -estimate.supported,
                                     fmean(overall) if overall else 0, len(set(home) ^ set(current[dongle])))

    @lru_cache(maxsize=None)
    def solve(i, remaining):
        if i == len(dongles):
            return (0, 0.0, 0, 0.0, 0), ()
        best = None
        bits = [1 << index for index in range(len(available)) if remaining & (1 << index)]
        for selection in replay.interruptible(combinations(bits, HOME_SIZE)):
            mask = sum(selection)
            own = options[dongles[i], mask]
            rest, picked = solve(i + 1, remaining ^ mask)
            cost = tuple(mine + theirs for mine, theirs in zip(own, rest))
            if best is None or cost < best[0]:
                best = cost, (mask,) + picked
        return best

    cost, chosen = solve(0, (1 << len(available)) - 1)
    floor = HOME_SIZE if locked else FLOOR

    def score(dongle, home):  # rounded, so float noise in a sum never counts as a gain
        estimate = estimate_home(home, measured[dongle], floor)
        return int(estimate.loss is None), round(estimate.loss or 0, 9)

    proposed = {dongle: homes[mask] for dongle, mask in zip(dongles, chosen)}
    homes_now = {dongle: tuple(sorted(current[dongle])) for dongle in dongles}
    used = [freq for home in homes_now.values() for freq in home]
    if not (all(len(home) == HOME_SIZE for home in homes_now.values()) and len(set(used)) == len(used)
            and set(used) <= set(available)):
        return proposed
    # A move with no estimated gain is never suggested: when the whole split does not improve, everyone stays;
    # otherwise a receiver whose own estimate does not improve keeps its home if no other proposed home needs it.
    before = [score(dongle, homes_now[dongle]) for dongle in dongles]
    after = [score(dongle, proposed[dongle]) for dongle in dongles]
    if (sum(s[0] for s in after), round(sum(s[1] for s in after), 9)) >= (
            sum(s[0] for s in before), round(sum(s[1] for s in before), 9)):
        return {dongle: current[dongle] for dongle in dongles}
    changed = True
    while changed:
        changed = False
        for dongle in dongles:
            if proposed[dongle] == homes_now[dongle]:
                continue
            if score(dongle, proposed[dongle]) < score(dongle, homes_now[dongle]):
                continue
            taken = {freq for other in dongles if other != dongle for freq in proposed[other]}
            if taken.isdisjoint(homes_now[dongle]):
                proposed[dongle] = homes_now[dongle]
                changed = True
    return {dongle: current[dongle] if proposed[dongle] == homes_now[dongle] else proposed[dongle]
            for dongle in dongles}


def unique_channel_events(events):
    """Count overlapping copies once and reject conflicting loss windows."""
    unique = {}
    for event in events:
        if event["type"] == "channels":
            event = _canonical_event(event)
            key = event["time"], event["dongle"]
            if key in unique and unique[key] != event:
                raise NoSplit("Two readings for one receiver at the same time disagree, so there is no suggestion.")
            unique[key] = event
    return list(unique.values())


def recent_dongles(events: list[dict], days: int = 7) -> list[str]:
    """Use the newest channel observation as the reference, even for archived logs."""
    latest = {}
    for event in events:
        if event["type"] == "channels":
            dongle = receiver_key(event["dongle"])
            latest[dongle] = max(event["time"], latest.get(dongle, event["time"]))
    if not latest:
        return []
    cutoff = max(latest.values()) - timedelta(days=days)
    return sorted(dongle for dongle, when in latest.items() if when >= cutoff)


def _settings_reason(rows, samples, measured):
    """Return None only when this period supports a change for the whole split."""
    if not rows:
        return "No readings in this period."
    outside = [(d, freq) for d, freq in samples if d in rows and freq not in rows[d]["current"]]
    if not outside:
        return "Each receiver has only been measured on its own channels, so there is nothing to compare yet."
    if (not any(freq in measured[d] for d, freq in outside)
            or any(not row["proposed"] or row["proposed_pct"] is None for row in rows.values())):
        return "Not enough readings on other channels yet."
    changed = [row for row in rows.values() if row["proposed"] != row["current"]]
    if not changed:
        return "The current channels are already the best measured choice."
    if not any(row["current_pct"] is not None for row in changed):
        return "Not enough readings on other channels yet."
    return None


def suggest_split(events, policy: dict, *, morning: clock_time = clock_time(6),
                  evening: clock_time = clock_time(20), min_samples: int = 3,
                  exclude: Iterable[int] = (), dongles: Iterable[str] | None = None,
                  min_windows: int = MIN_PERIOD_WINDOWS) -> dict:
    """Score disjoint homes for daytime and overnight using only measured loss.

    A period whose receivers have fewer than min_windows reporting windows each says so instead of suggesting.
    """
    if morning >= evening:
        raise replay.InputError("The morning must come before the evening.")
    events = unique_channel_events(events)
    if not events:
        raise NoSplit("No channel-loss readings yet, so there is no suggestion.")

    rules = {}
    for spelling, rule in policy.get("dongles", {}).items():
        key = receiver_key(spelling)
        if key in rules and rules[key] != rule:
            raise NoSplit("Two settings for the same receiver disagree, so there is no suggestion.")
        rules[key] = rule
    configured = {dongle: tuple(sorted(set(rule.get("channels", ())) & set(FREQUENCIES)))
                  for dongle, rule in rules.items() if rule.get("mode") == "whitelist"}
    latest = {}
    for event in replay.interruptible(sorted(events, key=lambda row: row["time"])):
        latest[event["dongle"]] = mask_channels(event["home"])
    dongles = tuple(sorted({receiver_key(d) for d in dongles or ()} or latest.keys() | configured.keys()))
    current = {dongle: configured.get(dongle) or latest.get(dongle, ()) for dongle in dongles}
    reserved = {freq for dongle, home in configured.items() if dongle not in dongles for freq in home}
    excluded = set(policy.get("blacklist", ())) | set(exclude) | reserved
    available = tuple(freq for freq in FREQUENCIES if freq not in excluded)
    if HOME_SIZE * len(dongles) > len(available):
        raise NoSplit(f"{len(dongles)} receivers need {HOME_SIZE * len(dongles)} separate channels for a split, "
                      f"but only {len(available)} are available after exclusions, so there is no suggestion.")

    locked = policy.get("tuning", {}).get("lockManual") is True
    floor_size = HOME_SIZE if locked else FLOOR
    split = {"day": {}, "evening": {}, "excluded": sorted(excluded), "locked": locked,
             "reasons": {}, "current": current}
    for period in ("day", "evening"):
        samples, endpoints = loss_evidence(events, period, evening, morning)
        measured = {dongle: {freq: fmean(values) for (device, freq), values in samples.items()
                             if device == dongle and len(values) >= min_samples}
                    for dongle in dongles}
        chosen = (best_split(dongles, available, measured, current, locked)
                  if any(dongle in dongles for dongle, _ in samples) else {})
        for dongle in chosen:
            old, new = current[dongle], chosen[dongle]
            base = estimate_home(old, measured[dongle], len(old) if locked and old else floor_size)
            proposal = estimate_home(new, measured[dongle], floor_size)
            mask = sum(1 << FREQUENCIES.index(freq) for freq in old)
            observed = endpoints[dongle, mask]
            split[period][dongle] = {
                "current": list(old), "proposed": list(new),
                "current_pct": base.loss, "proposed_pct": proposal.loss,
                "current_measured": base.supported, "proposed_measured": proposal.supported,
                "observed_pct": fmean(observed) if observed else None, "windows": len(observed),
            }
        reason = _settings_reason(split[period], samples, measured)
        counts = [sum(1 for event in events if event["dongle"] == dongle
                      and in_evening(event["time"], morning, evening) == (period == "evening"))
                  for dongle in split[period]]
        counts = [count for count in counts if count]  # a receiver without readings is covered above
        if counts and min(counts) < min_windows:
            reason = (f"Too little data for {'a day' if period == 'day' else 'an evening'} suggestion yet: "
                      f"each receiver needs at least {min_windows} "
                      f"reporting windows in this period, and the fewest so far is {min(counts)}.")
        split["reasons"][period] = reason
    return split


def period_rows(split, period):
    """Keep the current channels visible even when a period has no samples."""
    return split[period] or {
        dongle: {"current": list(home), "current_pct": None, "current_measured": 0, "observed_pct": None, "windows": 0}
        for dongle, home in split["current"].items()
    }


def estimate_text(pct, measured, size=HOME_SIZE):
    """An estimate with how many of the home's channels were measured, as every view shows it."""
    count = f"{min(measured or 0, size)} of {size} channels measured"
    return f"insufficient data ({count})" if pct is None else f"{pct:.2f}% ({count})"


def settings_block(policy: dict, split: dict, period: str) -> dict:
    """Return a standalone settings fragment for the selected period."""
    if not split[period]:
        raise ValueError(f"No split for {period}. There is nothing to paste.")
    updated = deepcopy(policy)
    updated.setdefault("tuning", {})["minChannels"] = FLOOR
    rules = updated.setdefault("dongles", {})
    for dongle, result in split[period].items():
        # Keep existing settings keys intact, including the driver's prefix.
        spellings = [key for key in rules if receiver_key(key) == dongle]
        for key in spellings or [dongle]:
            rules[key] = {"mode": "whitelist", "channels": list(result["proposed"])}
    return {"doormanChannels": updated}


def period_day(when, morning=clock_time(6)):
    """The date a day/evening period belongs to: readings before morning count to the evening before."""
    return (when - timedelta(hours=morning.hour, minutes=morning.minute)).date()


def relative_days(events, morning=clock_time(6)):
    """Day 1, day 2, ...: period dates numbered from the first one with a reading. No calendar date is kept."""
    days = sorted({period_day(event["time"], morning) for event in replay.interruptible(events)})
    return {day: (day - days[0]).days + 1 for day in days}


def summary(events, *, morning=clock_time(6), evening=clock_time(20)) -> dict:
    """Sync health and day/evening coverage per receiver. Counts only: no dates, times or identifiers but the
    receiver keys, which the caller replaces in anonymous output."""
    events = canonical_events(events)
    receivers = defaultdict(lambda: dict(day_readings=0, evening_readings=0, days=set(), evenings=set(),
                                         scans=0, missed_scans=0,
                                         link_windows=0, sync_windows=0, leading_windows=0, following_windows=0,
                                         sync_losses=0, cycle_restarts=0, repeater_events=0))
    numbers = relative_days(events, morning) if events else {}
    for event in replay.interruptible(events):
        row = receivers[event["dongle"]]
        if event["type"] == "channels":
            day = numbers[period_day(event["time"], morning)]
            if in_evening(event["time"], morning, evening):
                row["evening_readings"] += 1
                row["evenings"].add(day)
            else:
                row["day_readings"] += 1
                row["days"].add(day)
        elif event["type"] == "scan":
            row["scans"] += 1
        elif event["type"] == "miss":
            row["missed_scans"] += 1
        elif event["type"] == "link":
            row["link_windows"] += 1
        elif event["type"] == "sync":
            row["sync_windows"] += 1
            if event["role"] in ("leading", "following"):
                row[f"{event['role']}_windows"] += 1
            row["sync_losses"] += event["losses"]
            row["cycle_restarts"] += event["restarts"]
        elif event["type"] == "repeaters":
            row["repeater_events"] += 1
    result = {}
    for dongle, row in sorted(receivers.items()):
        row["days"], row["evenings"] = len(row["days"]), len(row["evenings"])
        hours = row["sync_windows"] * 30 / 3600
        row["sync_losses_per_hour"] = round(row["sync_losses"] / hours, 2) if hours else None
        row["cycle_restarts_per_hour"] = round(row["cycle_restarts"] / hours, 2) if hours else None
        result[dongle] = row
    channel_rows = [event for event in events if event["type"] == "channels"]
    return dict(readings=len(events), channel_readings=len(channel_rows),
                days_with_readings=len(numbers), receivers=result)


def split_status(events, policy=None, *, morning=clock_time(6), evening=clock_time(20), exclude=(),
                 dongles=None) -> dict:
    """Whether suggest_split gives a suggestion for each period, with its reason when it does not. The same call
    as the app, the page and radio suggest: recent receivers unless dongles is given. Fixed text only."""
    try:
        split = suggest_split(events, policy or {}, morning=morning, evening=evening, exclude=exclude,
                              dongles=dongles or recent_dongles(events))
    except NoSplit as reason:
        return {period: dict(suggestion=False, reason=str(reason)) for period in ("day", "evening")}
    return {period: dict(suggestion=reason is None, reason=reason) for period, reason in split["reasons"].items()}
