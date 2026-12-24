"""One pass over a recording for everything that needs no decoding.

A fresh analysis used to read a recording three times before and after the replay: once for its length and
whether it was cut off, once for the hash of the capture inside it, and the library once more for the device
names. scan() gives all of that, and the hash of the file, from one pass. It looks at record headers in
pieces of the capture: no tuple per record and no copy of a report's data.

recording._read_records stays the only reader that hands records out. scan() must agree with it on every file,
value for value and refusal for refusal. tests/test_recording_reads.py compares the two on damaged and odd files.
"""
from dataclasses import dataclass, field
import gzip
import hashlib
import io
import math
from threading import Lock
import zlib

from . import recording as lhraw

MAGIC = lhraw.MAGIC
_REPORT, _ENDPOINT, _RANGES, _LIMIT = lhraw._REPORT, lhraw._ENDPOINT, lhraw._RANGES, lhraw._MAX_CAPTURE_STRING
_CHUNK = 1 << 20
_KEPT = 16
_content = {}  # file hash -> capture hash, of the last recordings scanned
_lock = Lock()  # the app and the MCP server scan on worker threads


@dataclass
class Scan:
    sha256: str = ''              # of the file bytes, as extract.sha256
    content_sha256: str = ''      # of the capture inside a gzip file, as extract.recording_content
    cut_off: bool = False
    reports: int = 0
    first: float = math.inf       # smallest report time
    last: float = -math.inf       # largest report time
    start: float | None = None    # first report time above zero, in file order
    last_positive: float = -math.inf
    serials: list = field(default_factory=list)  # named devices, in order of first appearance


class _Walker:
    """Walk record headers in pieces of the capture. Mirrors recording._read_records, with its refusals."""

    def __init__(self, result):
        self.result, self.tail, self.offset, self.magic, self.seen = result, b'', 0, False, set()

    def feed(self, data):
        r = self.result
        buf = self.tail + data if self.tail else data
        end = len(buf)
        pos = 0
        if not self.magic:
            if end < len(MAGIC):
                self.tail = buf
                return
            lhraw._version_of(bytes(buf[:len(MAGIC)]))
            self.magic, pos = True, len(MAGIC)
        unpack, isfinite = _REPORT.unpack_from, math.isfinite
        first, last, start, last_positive, count = r.first, r.last, r.start, r.last_positive, r.reports
        base = self.offset
        try:
            while pos < end:
                kind = buf[pos]
                if kind == 2:
                    if pos + 14 > end:
                        break
                    host, _, flag, size = unpack(buf, pos + 1)
                    if flag > 1 or not isfinite(host):
                        raise ValueError('bad report record at byte %d' % (base + pos + 14))
                    after = pos + 14 + size
                    if after > end:
                        break
                    if host < first:
                        first = host
                    if host > last:
                        last = host
                    if host > 0:
                        if start is None:
                            start = host
                        if host > last_positive:
                            last_positive = host
                    count += 1
                    pos = after
                elif kind == 1:
                    if pos + 13 > end:
                        break
                    size = _ENDPOINT.unpack_from(buf, pos + 1)[5]
                    if size > _LIMIT:
                        raise ValueError('invalid endpoint serial length at byte %d' % (base + pos + 13))
                    at = pos + 13 + size
                    if at + 6 > end:
                        break
                    gyro, accel, size = _RANGES.unpack_from(buf, at)
                    if not (-1 <= gyro <= 3 and -1 <= accel <= 3):
                        raise ValueError('bad endpoint record')
                    if size > _LIMIT:
                        raise ValueError('invalid endpoint config length at byte %d' % (base + at + 6))
                    after = at + 6 + size
                    if after > end:
                        break
                    serial = bytes(buf[pos + 13:at]).decode('latin-1')
                    if serial and serial not in self.seen:
                        self.seen.add(serial)
                        r.serials.append(serial)
                    pos = after
                elif kind == MAGIC[0]:
                    if pos + len(MAGIC) > end:
                        break
                    lhraw._version_of(bytes(buf[pos:pos + len(MAGIC)]),
                                      'bad joined capture header at byte %d' % (base + pos))
                    pos += len(MAGIC)
                else:
                    raise ValueError('unknown record type %d at byte %d' % (kind, base + pos))
        finally:
            r.first, r.last, r.start, r.last_positive, r.reports = first, last, start, last_positive, count
        self.tail = bytes(buf[pos:]) if pos < end else b''
        self.offset = base + pos

    def finish(self):
        """At the end of the capture. Bytes are left: it ends inside a record, or before its header is whole.
        The reader itself says what that is, a refusal or recording._CutOff."""
        if not self.magic:
            lhraw._version_of(self.tail)
        if not self.tail:
            return
        offset = self.offset

        class Rest(io.BytesIO):
            def tell(self):
                return offset - len(MAGIC) + super().tell()

        for _ in lhraw._read_records(Rest(MAGIC + self.tail)):
            raise AssertionError('a whole record was left unread')


def scan(path, checkpoint=None):
    """Read the recording once. Raises what recording.read_records raises for it, after reading as far.

    checkpoint() is called for every piece read, so a caller can cancel."""
    result = Scan()
    walker = _Walker(result)
    whole = hashlib.sha256()
    content = None
    with open(path, 'rb') as f:
        prefix = f.read(len(MAGIC))
        raw = None
        unwritten = False
        done = 0  # file bytes that are in the file hash already
        try:
            if prefix.startswith(b'\x1f\x8b'):
                f.seek(0)
                content = hashlib.sha256()
                try:
                    with lhraw.inflated(f, digest=whole) as stream:
                        raw = stream.raw
                        # read1: one call into gzip. A longer read that hits damage drops what it had collected.
                        try:
                            while piece := stream.read1(lhraw._PIECE):
                                if checkpoint is not None:
                                    checkpoint()
                                content.update(piece)
                                walker.feed(piece)
                            walker.finish()
                        except ValueError:
                            if walker.magic:
                                lhraw._check_rest(stream, checkpoint)
                            raise
                except (EOFError, gzip.BadGzipFile, zlib.error) as ex:
                    raise lhraw._refused(ex) from ex
            else:
                end = lhraw._plain_header(prefix, f)
                unwritten = end < f.seek(0, 2)
                f.seek(0)
                while done < end:
                    if checkpoint is not None:
                        checkpoint()
                    piece = f.read(min(_CHUNK, end - done))
                    if not piece:
                        break  # the file shrank while it was read
                    done += len(piece)
                    whole.update(piece)
                    walker.feed(piece)
                walker.finish()
        except lhraw._CutOff as stop:
            if damaged := stop.damage(raw):
                raise damaged from None
            result.cut_off = True
        else:
            result.cut_off = unwritten or raw is not None and raw.cut is not None
        if raw is not None:
            done = raw.source.served
        # The file hash covers every byte, also unwritten space and whatever gzip did not ask for.
        f.seek(done)
        while piece := f.read(_CHUNK):
            if checkpoint is not None:
                checkpoint()
            whole.update(piece)
    result.sha256 = whole.hexdigest()
    result.content_sha256 = result.sha256 if content is None else content.hexdigest()
    if content is not None:
        with _lock:
            _content[result.sha256] = result.content_sha256
            while len(_content) > _KEPT:
                _content.pop(next(iter(_content)))
    return result


def content_of(digest):
    """The capture hash of a gzip recording scanned in this process, by the hash of its file. None if unknown.
    Both are hashes of the same bytes, so the answer cannot be stale."""
    with _lock:
        return _content.get(digest)
