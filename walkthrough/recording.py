"""Reader and decoder for openhouse .lhraw recordings (pure Python, standard library).

This is a line-by-line port of the parts of openhouse's C++ transport that turn raw HID
reports into device data, so that the numbers can be cross-checked against
`lhtool stats` (which runs the C++ on the same file):

  src/transport/usb/raw_capture.cpp     file format (LHRAW001, endpoint and report records)
  src/transport/usb/usb_transport.cpp   ReportDecoder::OnReport / ResetWireless
  src/transport/usb/report_parser.cpp   WirelessReportParser, ImuReportParser, OpticalReportParser
  src/transport/usb/wireless_decoder.cpp LegacyDecoder, Wv2Decoder
  src/transport/usb/tick_unwrapper.hpp  48 MHz tick unwrapping (shared per device)

Ported from openhouse 9167d6c and updated against 73fc4ea, including gzip and joined capture
segments. Of the wired buttons reports only the battery report is decoded (see _ButtonsParser).
Devices on upstream's Doorman Dongle (USB 6767:0727, upstream doorman_dongle.cpp) are recorded as wired-kind
endpoints (IMU 0x20, light 0x21/0x28, buttons) with interface = slot and the device's own serial; they decode
like wired devices. For them only, the IMU parser also hands the 8-bit sample sequence byte to Sink.on_imu_seq.
Dongle packet ages and radio preambles are consumed before these HID reports are captured.

Instead of tracking, the decoder hands every decoded item to a sink object with the
host time of the HID report that carried it, so analyses can use both clocks:
  device time  = unwrapped 48 MHz device ticks (when the device stamped the sample)
  host time    = when the PC read the HID report (steady clock, seconds)

openhouse source license

MIT License

Copyright (c) 2026 YusufOzmen01

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
"""
import gzip
import io
import math
from pathlib import Path
import struct
import zlib

MAGIC = b'LHRAW001'
SUPPORTED_VERSIONS = frozenset({1})
KIND_IMU, KIND_OPTICAL, KIND_WIRELESS, KIND_BUTTONS = 0, 1, 2, 3
DOORMAN_VID, DOORMAN_PID = 0x6767, 0x0727   # upstream's Doorman Dongle (doorman_dongle.cpp kVid / kPid)
KIND_NAMES = {0: 'wired IMU', 1: 'wired optical', 2: 'wireless', 3: 'wired buttons'}
TICK = 1.0 / 48e6
HALF_TICK = 1.0 / 96e6
# report_parser.cpp: full-scale per range index (0..3)
ACCEL_FULL_SCALE_G = (2.0, 4.0, 8.0, 16.0)
GYRO_FULL_SCALE_DPS = (250.0, 500.0, 1000.0, 2000.0)

_U32 = struct.Struct('<I')
_IMU6 = struct.Struct('<6h')
_REPORT = struct.Struct('<dHBH')
_ENDPOINT = struct.Struct('<HHHBBI')
_RANGES = struct.Struct('<bbI')
_MAX_CAPTURE_STRING = 64 << 20  # RawCaptureReader's string bound
_PIECE = 1 << 16
_LARGEST_REPORT = 0xffff  # a report's length has two bytes
_UNWRITTEN = 512  # one disk sector: this many zero bytes at the end of a plain file were never written
_UNWRITTEN_GZIP = 16  # a gzip stream ends in a checksum and a length, eight bytes: it cannot end in this many zeros


class UnsupportedRecording(ValueError):
    """The input is an LHRAW capture from an unsupported format version."""


class Unusable(ValueError):
    """A recording that holds nothing Walkthrough can use. The text is fixed, with one whole number at most, and
    says what to do, so anonymous output and the app show it as it is."""


EMPTY = 'This recording file is empty. Nothing was saved to it. Choose another recording.'
CUT_AT_START = ('This recording was cut off at the very start, before any tracking data was saved. '
                'Choose another recording.')
DAMAGED = ('This recording is damaged, so Walkthrough cannot use it. '
           'Copy it again from the PC that recorded it, or use another recording.')


def _refused(error):
    """What a gzip error means: the stream stops before its first bytes come out, or it is damaged."""
    return Unusable(CUT_AT_START if isinstance(error, EOFError) else DAMAGED)


def _check_rest(stream, checkpoint=None):
    """Read a gzip capture to its end after a record in it was refused. gzip raises if the stream or its checksum is
    broken: then the file is damaged. Otherwise the refusal of the record stands, for example of a newer format."""
    while stream.read1(_PIECE):
        if checkpoint is not None:
            checkpoint()


def _version_of(header, bad_magic='not an .lhraw file (bad magic)'):
    if len(header) < len(MAGIC):
        raise ValueError('not an .lhraw file (too short)')
    if header == MAGIC:
        return 1
    version = header[5:]
    if header.startswith(b'LHRAW') and version.isdigit():
        raise UnsupportedRecording(f'unsupported recording version {version.decode("ascii")}')
    raise ValueError(bad_magic)


def _written(stream, least=_UNWRITTEN):
    """Where the written part of an open file ends. Leaves the file at its start.

    When the PC itself crashes or loses power while openhouse records, Windows can keep the end of the file
    allocated but never written. It reads as zero bytes. No recording ends in a sector of zeros and no gzip
    stream in sixteen, so such a file is read as if it ended where the zeros begin: a cut-off recording.
    A report's own data can be zeros, so a plain file needs the longer run."""
    size = end = stream.seek(0, 2)
    while end:
        start = max(0, end - (1 << 16))
        stream.seek(start)
        kept = len(stream.read(end - start).rstrip(b'\0'))
        end = start + kept
        if kept:
            break
    stream.seek(0)
    return end if size - end >= least else size


def _plain_header(header, stream):
    """Where the written part of a plain file ends. Without a whole header in it the file is refused,
    saying why: empty, cut inside the header, or not a recording."""
    end = _written(stream)
    header = header[:end]
    if not header:
        raise Unusable(EMPTY)  # no bytes, or only space the PC never wrote
    if len(header) < len(MAGIC):
        if MAGIC.startswith(header):
            raise Unusable(CUT_AT_START)
        raise ValueError('not an .lhraw file (too short)')
    return end


class _Before(io.RawIOBase):
    """The first `end` bytes of an open file, read from its start."""

    def __init__(self, stream, end, digest=None):
        self.stream, self.end, self.digest, self.served = stream, end, digest, 0

    def readable(self):
        return True

    def tell(self):
        return self.stream.tell()

    def readinto(self, buffer):
        room = self.end - self.stream.tell()
        # 8 KB at a time. Python 3.12 asks for 128 KB, and one damaged byte in there would cost all of it.
        data = self.stream.read(min(len(buffer), room, 1 << 13)) if room > 0 else b''
        if self.digest is not None:
            self.digest.update(data)  # a hash of the file, taken on the way (see capture_scan)
        self.served += len(data)
        buffer[:len(data)] = data
        return len(data)


class _Inflated(io.RawIOBase):
    """A gzip capture that ends where its file ends, as zlib's gzread gives it to lhtool.

    openhouse compresses a recording while it writes it. If SteamVR closes or crashes first, the stream has no
    end marker. Everything before the cut is still good. `cut` then holds gzip's error. Other damage raises.
    Zero bytes the PC never wrote (see _written) are not part of the stream.
    """

    def __init__(self, stream, least, digest=None):
        size = stream.seek(0, 2)
        self.file, self.end = stream, _written(stream, _UNWRITTEN_GZIP)
        self.source = _Before(stream, self.end, digest)
        self.gz = gzip.GzipFile(fileobj=self.source)
        self.cut, self.sent, self.least = None, 0, least
        self.zeros = self.end < size  # the file ends in zeros: see _closed
        self.ended = False

    def readable(self):
        return True

    def tell(self):
        return self.sent

    def close(self):
        self.gz.close()
        super().close()

    def readinto(self, buffer):
        # read1 asks gzip once. A longer read that fails at the cut would drop the bytes it had already collected.
        # It first allocates what it is asked for, so ask for no more than gzip has ready after one piece of file.
        try:
            data = self.gz.read1(min(len(buffer), _PIECE)) if self.cut is None and not self.ended else b''
        except EOFError as ex:
            data = b''
            if self._closed():
                self.ended = True  # complete after all: the end of the stream, not a cut
            elif self.sent < self.least:
                raise  # not even a header: nothing to use
            else:
                self.cut = ex
        buffer[:len(data)] = data
        self.sent += len(data)
        return len(data)

    def _closed(self):
        """True for a complete stream with zeros behind it (a padded or preallocated file, not a crash).

        Its end marker, a checksum and a length, can end in zero bytes of its own. They were taken for unwritten
        space with the rest, so gzip missed the marker. Look for the whole marker where the written part ends.
        openhouse joins several gzip parts when it saves the last minutes. Each part has its own marker, so this
        takes the checksum and length gzip keeps for the part it is in. No bytes in that part yet: its marker would
        be zeros only, which proves nothing, so it counts as cut off. So does a Python that keeps them elsewhere."""
        part = getattr(getattr(self.gz, '_buffer', None), 'raw', None)
        crc, size = getattr(part, '_crc', None), getattr(part, '_stream_size', 0)
        if not self.zeros or crc is None or not size:
            return False
        self.file.seek(max(0, self.end - 8))
        return struct.pack('<II', crc, size & 0xffffffff) in self.file.read(16)


def inflated(stream, size=1 << 20, least=len(MAGIC), digest=None):
    """Read a gzip stream up to its end, or up to where a cut-off file stops. .raw.cut tells which.
    A file that stops before `least` bytes are out is refused like any other damage.
    digest, a hashlib object, is fed the file bytes as they are read (.raw.source.served says how many)."""
    return io.BufferedReader(_Inflated(stream, least, digest), size)


class _CutOff(Exception):
    """The capture ends inside a record. Arguments: the field that ran out, and how many of its bytes are there."""

    def damage(self, raw):
        """Damaged if the capture is not cut off but damaged in the middle, else None. raw: its gzip stream, or None.

        A stream with its end marker was closed properly. It can still end inside its last record: if one write
        fails, for example on a full disk, openhouse stops recording and then closes the file. What is left over
        is then shorter than the largest report. More than that means a length in the middle is wrong."""
        left = self.args[1]
        if raw is not None and raw.cut is None and left > _LARGEST_REPORT:
            return Damaged(raw.sent - left, raw.sent)
        return None


class Damaged(Unusable):
    """A record of a properly closed capture runs far past its end. A length in it is wrong: the capture is damaged
    partway through, not cut off. See _CutOff.damage."""

    def __init__(self, readable, size):
        share = int(100 * readable / size) if size else 0
        part = f'Only about the first {share} percent of it can be read.' if share else 'Almost none of it can be read.'
        super().__init__('This recording is damaged partway through, not just cut off at the end, so Walkthrough '
                         f'cannot use it. {part} Copy it again from the PC that recorded it, or use another recording.')
        self.readable, self.size = readable, size


class Reader:
    """Repeatably reads a capture as raw records or decodes it into a Sink."""

    def __init__(self, path: Path, version: int):
        self.path = path
        self.version = version
        self.cut_off = False  # after reading to the end: the capture stopped early (see read_records)

    def __iter__(self):
        return read_records(self.path, cut_off=self._cut)

    def _cut(self):
        self.cut_off = True

    def decode(self, sink):
        """Return (capture start time, error or None) after decoding into sink."""
        return decode_file(self.path, sink)


def open_lhraw(path) -> Reader:
    """Validate a plain or gzip-compressed capture header before reading records."""
    path = Path(path)
    with path.open('rb') as stream:
        header = stream.read(len(MAGIC))
        if header.startswith(b'\x1f\x8b'):
            stream.seek(0)
            try:
                with inflated(stream) as capture:
                    header = capture.read(len(MAGIC))
            except (EOFError, gzip.BadGzipFile, zlib.error) as ex:
                raise _refused(ex) from ex
        else:
            _plain_header(header, stream)
    return Reader(path, _version_of(header))


class Endpoint:
    __slots__ = ('ep', 'vid', 'pid', 'iface', 'kind', 'serial', 'gyro_range', 'accel_range', 'config_json')

    def __init__(self, ep, vid, pid, iface, kind, serial, gyro_range, accel_range, config_json):
        self.ep, self.vid, self.pid, self.iface, self.kind = ep, vid, pid, iface, kind
        self.serial, self.gyro_range, self.accel_range, self.config_json = serial, gyro_range, accel_range, config_json


def is_doorman(e):
    """True for an endpoint the driver opened for a device on a Doorman Dongle (USB 6767:0727)."""
    return e.vid == DOORMAN_VID and e.pid == DOORMAN_PID


def read_records(path, *, raw_endpoints=False, cut_off=None):
    """Yields ('endpoint', Endpoint) and ('report', host_time, ep, last_in_batch, bytes)
    in file order, as RawCaptureReader::ReadAll. Raises ValueError on a malformed file
    (after yielding everything before the error). Unlike the C++, an endpoint of a kind
    newer than KIND_BUTTONS is yielded rather than refused (the record carries its own
    lengths); Decoder skips it and its reports. With raw_endpoints, return every
    endpoint as ('endpoint', number, original_record_bytes) for lossless cuts.

    A capture that was cut off (SteamVR closed while openhouse wrote it) ends without the gzip end
    marker, inside a record, or both. lhtool session replays every complete record of such a file
    (ReplayMain ignores what ReadAll returns), so it is read the same way here: the complete records
    are yielded, then cut_off() is called if one was given. A plain file that ends inside a record
    counts too, and so does a file that ends in zero bytes the PC never wrote (see _written): it is
    read up to where they start. Gzip that is damaged in any other way still raises.

    Cut off at the end or damaged in the middle? A gzip stream that has its end marker and passed its
    checksum was closed properly. If more is left at its end than one record can hold, a length is wrong: that
    raises Damaged (after the records before it), not the cut-off notice. A record that makes no sense counts as
    damage only if the checksum or the stream is broken too (see _check_rest). A plain file has no end marker and no
    checksum. There a record that runs past the end still counts as cut off, whatever the reason."""
    with open(path, 'rb') as f:
        prefix = f.read(len(MAGIC))
        raw = None
        unwritten = False  # a plain file that ends in space the PC never wrote
        try:
            if prefix.startswith(b'\x1f\x8b'):
                f.seek(0)
                try:
                    with inflated(f) as stream:
                        raw = stream.raw
                        try:
                            yield from _read_records(stream, raw_endpoints)
                        except ValueError:
                            if stream.tell() > len(MAGIC):  # a wrong file header needs no second opinion
                                _check_rest(stream)
                            raise
                except (EOFError, gzip.BadGzipFile, zlib.error) as ex:
                    raise _refused(ex) from ex
            else:
                end = _plain_header(prefix, f)
                unwritten = end < f.seek(0, 2)
                f.seek(0)
                # Not mapped: every page of a mapped file stays in the process until the pass ends, 7 GB for
                # a 7 GB recording, and a mapping blocks whoever still writes the file.
                with io.BufferedReader(_Before(f, end), 1 << 20) as stream:
                    yield from _read_records(stream, raw_endpoints)
        except _CutOff as stop:
            if damaged := stop.damage(raw):
                raise damaged from None
        else:
            if not unwritten and (raw is None or raw.cut is None):
                return
    if cut_off is not None:
        cut_off()


def _read_records(stream, raw_endpoints=False):
    read = stream.read

    def read_exact(size, field):
        data = read(size)
        if len(data) != size:
            raise _CutOff(field, len(data))
        return data

    _version_of(read(len(MAGIC)))

    seen = {}
    while rtype := read(1):
        if rtype == b'\x02':
            host, ep, last, n = _REPORT.unpack(read_exact(_REPORT.size, 'report record'))
            if last > 1 or not math.isfinite(host):
                raise ValueError('bad report record at byte %d' % stream.tell())
            yield ('report', host, ep, last == 1, read_exact(n, 'report data'))
        elif rtype == b'\x01':
            fields = read_exact(_ENDPOINT.size, 'endpoint record')
            ep, vid, pid, iface, kind, n = _ENDPOINT.unpack(fields)
            if n > _MAX_CAPTURE_STRING:
                raise ValueError('invalid endpoint serial length at byte %d' % stream.tell())
            serial = read_exact(n, 'endpoint serial')
            ranges = read_exact(_RANGES.size, 'endpoint ranges')
            gyro, accel, n = _RANGES.unpack(ranges)
            if not (-1 <= gyro <= 3 and -1 <= accel <= 3):
                raise ValueError('bad endpoint record')
            if n > _MAX_CAPTURE_STRING:
                raise ValueError('invalid endpoint config length at byte %d' % stream.tell())
            config = read_exact(n, 'endpoint config')
            record = fields, serial, ranges, config
            if raw_endpoints:
                yield ('endpoint', ep, rtype + b''.join(record))
            elif seen.get(ep) != record:
                seen[ep] = record
                yield ('endpoint', Endpoint(ep, vid, pid, iface, kind, serial.decode('latin-1'), gyro, accel,
                                            config.decode('utf-8', 'replace')))
        elif rtype == MAGIC[:1]:
            offset = stream.tell() - 1
            header = rtype + read_exact(len(MAGIC) - 1, 'joined capture header')
            _version_of(header, 'bad joined capture header at byte %d' % offset)
        else:
            raise ValueError('unknown record type %d at byte %d' % (rtype[0], stream.tell() - 1))


def write_report_record(stream, host, ep, last, data):
    stream.write(b'\x02' + _REPORT.pack(host, ep, last, len(data)) + data)


class TickUnwrapper:
    """tick_unwrapper.hpp"""
    __slots__ = ('last',)

    def __init__(self):
        self.last = 0

    def unwrap(self, raw, bits):
        span = 1 << bits
        half = 1 << (bits - 1)
        v = (self.last & -span) | (raw & (span - 1))
        if v < self.last - half:
            v += span
        if self.last + half < v:
            v -= span
        if bits == 32 or self.last < v:
            self.last = v
        return v


class DeviceState:
    __slots__ = ('id', 'ticks', 'gyro_range', 'accel_range')

    def __init__(self, ident):
        self.id = ident
        self.ticks = TickUnwrapper()
        self.gyro_range = -1
        self.accel_range = -1


class Packet:
    """WirelessPacket (only the fields the analyses use are kept, offsets as the C++)."""
    __slots__ = ('pulses', 'lh2', 'has_imu', 'imu_raw', 'imu_ts', 'has_battery', 'battery', 'version_change',
                 'new_version', 'has_event', 'event_value', 'event_ts', 'has_input', 'trigger')

    def __init__(self):
        self.clear()

    def clear(self):
        self.pulses = []          # (sensor, ts32, width) in chronological order
        self.lh2 = []             # (channel, light words of it in order), see _light
        self.has_imu = False
        self.imu_raw = None
        self.imu_ts = 0
        self.has_battery = False
        self.battery = 0
        self.version_change = False
        self.new_version = 0
        self.has_event = False
        self.event_value = 0
        self.event_ts = 0
        self.has_input = False
        self.trigger = None


def _reconstruct_ts(msb, ref, ts):
    # wireless_decoder.cpp LegacyDecoder::ReconstructTs
    ts &= 0xffffff
    a = (((msb - 1) & 0xff) << 24) | ts
    b = ((msb & 0xff) << 24) | ts
    c = (((msb + 1) & 0xff) << 24) | ts

    def dist(x):
        d = (x - ref) & 0xffffffff if ref < x else (ref - x) & 0xffffffff
        if 0x80000000 < d:
            d = (-d) & 0xffffffff
        return d

    da, db, dc = dist(a), dist(b), dist(c)
    if da < db:
        return a if da < dc else c
    return b if db < dc else c


def _decode_lightcap(p, off, n, out):
    """LegacyDecoder::DecodeLightcap on p[off:off+n]; appends to out.pulses."""
    out.pulses = []
    if n == 0:
        return True
    if n < 5:
        return False
    try:
        times = [[(p[off + n - 1] << 16) | p[off + n - 3] | (p[off + n - 2] << 8), False]]
        state = {'back': n - 4}

        def read_varint():
            acc = 0
            idx = state['back'] - 1
            while True:
                c = p[off + idx + 1]
                state['back'] = idx
                acc = ((acc << 7) | (c & 0x7f)) & 0xffffffff
                if c & 0x80:
                    break
                idx -= 1
                if idx == -2:
                    return None
            if state['back'] == -1:
                return None
            return acc

        pulses = []
        k = 1
        while True:
            b = p[off + k - 1]
            it = 0
            while it < len(times) and times[it][1]:
                it += 1
            if it == len(times):
                v = read_varint()
                if v is None:
                    return False
                times.append([(times[-1][0] - v) & 0xffffffff, False])
                it = len(times) - 1
            need = it + 1 + (b & 7)
            while len(times) <= need:
                v = read_varint()
                if v is None:
                    return False
                times.append([(times[-1][0] - v) & 0xffffffff, False])
            start, end = times[it], times[need]
            if start[1] or end[1]:
                return False
            start[1] = end[1] = True
            width = (start[0] - end[0]) & 0xffffffff
            if 0xffff < width:
                return False
            pulses.insert(0, (b >> 3, end[0], width & 0xffff))
            if state['back'] <= k and len(times) <= k * 2:
                break
            k += 1
        out.pulses = pulses
        return k - 1 == state['back']
    except IndexError:
        return False


def legacy_decode(msb, p, off, n, out):
    """LegacyDecoder::Decode. p[off] = time LSB, n = packet length byte."""
    out.clear()
    end = off + n
    q = off + 1
    if end == q:
        return True
    try:
        lsb = p[off]
        b1 = p[off + 1]
        if (b1 >> 3) == 0x1c:  # 0xe0..0xe7 status header
            if (b1 & 1) == 0:
                q = off + 2
            else:
                out.has_battery = True
                out.battery = p[off + 2]
                q = off + 3
            if b1 & 2:
                out.version_change = True
                out.new_version = p[q]
                q += 1
            q += 1 if (b1 & 4) else 0
            if q == end:
                return True
        b = p[q]
        t = b >> 3
        r = q
        imu = False
        if t == 0x1e or t == 0x1f:
            out.has_input = True
            if (b & 7) == 0:
                r = q + 9
            else:
                r = q + 1
                if b & 1:
                    r = q + 2
                if b & 4:
                    out.trigger = p[r]
                    r += 1
                if b & 2:
                    r += 4
            imu = t == 0x1f
        elif t == 0x1c:
            return False
        elif t == 0x1d:
            r = q + 1
            imu = True
        if imu:
            out.imu_ts = ((msb << 24) | (lsb << 16) | (p[r] << 8)) & 0xffffffff
            out.imu_raw = bytes(p[r + 1:r + 13])
            if len(out.imu_raw) != 12:
                return False
            out.has_imu = True
            r += 0xd
    except IndexError:
        return False
    if not _decode_lightcap(p, r, end - r, out):
        return False
    ref = (((msb << 24) | (lsb << 16)) - 0x744800) & 0xffffffff
    out.pulses = [(s, _reconstruct_ts(msb, ref, ts), w) for (s, ts, w) in out.pulses]
    return True


class Wv2Decoder:
    """Wv2Decoder::Decode with its sub-protocol state."""
    __slots__ = ('optical_sub', 'controller_sub')

    def __init__(self, optical_sub=0xff, controller_sub=0xff):
        self.optical_sub = optical_sub
        self.controller_sub = controller_sub

    def copy(self):
        return Wv2Decoder(self.optical_sub, self.controller_sub)

    def decode(self, msb, p, off, n, out):
        out.clear()
        if n < 2:
            return False
        try:
            f = p[off + 1]
            if (f & 0x80) and n < 15:
                if f == 0xe2 and n == 3:
                    out.version_change = True
                    out.new_version = p[off + 2]
                return True
            light, inp, meta = f & 0x10, f & 0x20, f & 0x40
            if not meta:
                sections = (1 if inp else 0) + (1 if light else 0)
            elif not inp:
                sections = 2 if light else 1
            else:
                if light:
                    return False
                sections = 2
            lsb = p[off]
            q = 2
            if f & 0x80:
                q = 0xf
                out.imu_ts = ((p[off + 2] << 8) | (lsb << 16) | (msb << 24)) & 0xffffffff
                out.imu_raw = bytes(p[off + 3:off + 15])
                out.has_imu = True
            ln = (f & 0xf) + 1
            if meta:
                if sections != 2:
                    ln = n - q
                    if ln <= 0:
                        return False
                if q + ln > n:
                    return False
                m = p[off + q]
                if 1 + (m & 0xf0).bit_count() > ln:
                    return False
                r = q + 1
                if m & 0x40:
                    out.has_event = True
                    out.event_value = p[off + q + 1]
                    r = q + 2
                    out.event_ts = out.imu_ts if out.has_imu else (((msb << 24) | (lsb << 16)) & 0xffffffff)
                if m & 0x80:
                    out.has_battery = True
                    out.battery = p[off + r]
                    r += 1
                if m & 0x20:
                    self.optical_sub = p[off + r]
                    r += 1
                if m & 0x10:
                    self.controller_sub = p[off + r]
                    r += 1
                q += ln
                if r > q:
                    return False
                if inp:
                    ln = n - q
                    if ln < 1:
                        return False
            elif inp and sections != 2:
                ln = n - q
                if ln < 1:
                    return False
            if inp:
                if ln > n - q:
                    return False
                cs = self.controller_sub
                if cs == 2:
                    if ln > 4:
                        out.has_input = True
                elif cs < 3:
                    if cs == 0:
                        if ln >= 0x1c:
                            return False
                        buf = bytes([lsb]) + bytes(p[off + q:off + q + ln]) + bytes(0x20)
                        tmp = Packet()
                        if not legacy_decode(msb, buf, 0, ln + 1, tmp):
                            return False
                        out.has_input = tmp.has_input
                        out.trigger = tmp.trigger
                    else:
                        out.has_input = True
                elif cs == 0xff:
                    return False
                q += ln
            if not light:
                return self.controller_sub != 0xff and self.optical_sub != 0xff
            if self.optical_sub == 1:
                e = n
                words = None
                while q < e:
                    b = p[off + q]
                    if (b & 1) == 0:
                        if q + 4 > e:
                            break
                        (w,) = _U32.unpack_from(p, off + q)
                        if words is None:
                            return False
                        words.append(w)
                        q += 4
                    else:
                        if (b & 0xf) == 1:
                            words = []
                            out.lh2.append((b >> 4, words))
                        q += 1
                if q != e:
                    return False
                return self.controller_sub != 0xff
            if self.optical_sub == 0xff:
                return False
            if self.optical_sub == 0:
                ll = n - q
                if not 0 <= ll < 0x1c:
                    return False
                buf = bytes([lsb]) + bytes(p[off + q:off + q + ll]) + bytes(0x20)
                tmp = Packet()
                if not legacy_decode(msb, buf, 0, ll + 1, tmp):
                    return False
                out.pulses = tmp.pulses
                return self.controller_sub != 0xff
            return self.controller_sub != 0xff
        except (IndexError, struct.error):
            return False


class Sink:
    """Receives decoded data. Every method gets the endpoint id and the report host time."""
    cut_off = False  # decode_file sets it when the capture stopped early (see read_records)

    def on_endpoint(self, e): pass
    def on_attach(self, serial, ep, host): pass
    def on_radio_reset(self, serial, ep, host, why): pass
    def on_trigger(self, serial, ep, host, value): pass
    def on_report(self, serial, ep, host, report_id, length): pass
    # slot 0/1 of a report; ok = decoded; imu_ticks = None or unwrapped ticks of this packet's IMU
    # version = the decoder's protocol state when the packet arrived (0 legacy/probing, 1 Wv2, 2 waiting)
    def on_packet(self, serial, ep, host, slot, ok, header_ticks, length_byte, version): pass
    def on_imu(self, serial, ep, host, ticks, raw6, new, ranges_known): pass
    # Doorman Dongle endpoints only: the sample's 8-bit sequence byte (byte 16 of the 17-byte wired sample, upstream
    # ohcodec.h "acc[3], gyro[3] s16, t u32, seq u8"), called just before on_imu for the same new sample
    def on_imu_seq(self, serial, ep, host, ticks, seq): pass
    # raw = the device's battery byte: percent in the low seven bits, 0x80 while it charges. The wired report also
    # carries the battery voltage in millivolts, the radio packet does not (None)
    def on_battery(self, serial, ep, host, raw, millivolts=None): pass
    def on_lh2_beam(self, serial, ep, host, ticks, channel, bit26, bit27): pass
    def on_lh2_sensor(self, serial, ep, host, time_s, channel, sensor): pass

    # the sensor hits between two beam words, in order. A sink that wants many of them at once takes them here
    def on_lh2_hits(self, serial, ep, host, times_s, channel, sensors):
        for time_s, sensor in zip(times_s, sensors):
            self.on_lh2_sensor(serial, ep, host, time_s, channel, sensor)

    def on_pulse(self, serial, ep, host, ticks, width, sensor): pass
    def on_aux(self, serial, ep, host): pass
    # something the decoder read but did not decode: an endpoint of unknown kind, a report on one,
    # or a wired buttons report (what = a short description; ep = the endpoint id)
    def on_skipped(self, what, ep, host): pass


def _light(parser, host, channel, words):
    """Unwrap the 24-bit times of one station's light words and hand them to the sink."""
    ticks, sink = parser.dev.ticks, parser.sink
    last = ticks.last
    times, sensors = [], []
    for w in words:
        # As TickUnwrapper.unwrap(raw, 24), without a call for each of 25,000 words a second.
        t = last & -0x1000000 | (w >> 3 if w & 2 else w >> 2) & 0xffffff
        if t < last - 0x800000:
            t += 0x1000000
        elif last + 0x800000 < t:
            t -= 0x1000000
        if last < t:
            last = t
        if w & 2:
            times.append(t * TICK + (HALF_TICK if w & 4 else 0.0))
            sensors.append(w >> 27)
        else:
            if times:
                sink.on_lh2_hits(parser.serial, parser.ep, host, times, channel, sensors)
                times, sensors = [], []
            sink.on_lh2_beam(parser.serial, parser.ep, host, t, channel, (w >> 26) & 1, (w >> 27) & 1)
    ticks.last = last
    if times:
        sink.on_lh2_hits(parser.serial, parser.ep, host, times, channel, sensors)


class _WirelessParser:
    """WirelessReportParser (report_parser.cpp)."""

    def __init__(self, dev, sink, serial, ep, known=(0xff, 0xff)):
        self.dev, self.sink, self.serial, self.ep = dev, sink, serial, ep
        self.version = 0
        self.known = known
        optical, controller = known
        self.wv2 = Wv2Decoder(optical, controller)
        self.probe = [Wv2Decoder(k, 0 if controller == 0xff else controller) for k in (1, 0)]
        self.probe_decoded = [0, 0]
        self.pkt = Packet()
        self.last_imu_ticks = None  # ImuEmitter::lastTicks_ (INT64_MIN)

    def decode_packet(self, data, off, host, slot):
        """DecodePacket on data[off:off+29]. Returns (ok, imu_ticks or None)."""
        msb = data[off]
        length = data[off + 1]
        header_ticks = None
        if length < 1 or length > 27:
            self.sink.on_packet(self.serial, self.ep, host, slot, False, None, length, self.version)
            return False, None
        pkt = self.pkt
        version_before = self.version
        if self.version == 0:
            ok = legacy_decode(msb, data, off + 2, length, pkt)
            if ok:
                self.probe_decoded[0] = self.probe_decoded[1] = 0
            else:
                for k in range(2):
                    probed = Packet()
                    if not self.probe[k].decode(msb, data, off + 2, length, probed):
                        self.probe_decoded[k] = 0
                        continue
                    self.probe_decoded[k] += 1
                    if self.probe_decoded[k] < 20:
                        continue
                    self.version = 1
                    self.wv2 = self.probe[k].copy()
                    self.pkt = pkt = probed
                    ok = True
                    break
        elif self.version == 1:
            ok = self.wv2.decode(msb, data, off + 2, length, pkt)
        else:
            if length == 3 and data[off + 3] == 0xe2:
                self.version = data[off + 4]
                self.sink.on_packet(self.serial, self.ep, host, slot, True, None, length, 2)
                return True, None
            self.sink.on_packet(self.serial, self.ep, host, slot, False, None, length, self.version)
            return False, None
        self.sink.on_packet(self.serial, self.ep, host, slot, ok, ((msb << 24) | (data[off + 2] << 16)), length, version_before)
        if not ok:
            return False, None
        if self.version == 1:
            self.known = self.wv2.optical_sub, self.wv2.controller_sub
        if pkt.version_change and self.version != pkt.new_version:
            self.version = pkt.new_version
            return True, None
        ticks = self.dev.ticks
        imu_ticks = None
        if pkt.has_imu:
            t = ticks.unwrap(pkt.imu_ts, 32)
            imu_ticks = t
            new = self.last_imu_ticks is None or t > self.last_imu_ticks
            known = self.dev.accel_range >= 0 and self.dev.gyro_range >= 0
            if new:
                self.last_imu_ticks = t
            self.sink.on_imu(self.serial, self.ep, host, t, _IMU6.unpack(pkt.imu_raw), new, known)
        if pkt.trigger is not None and self.version == 1 and self.known == (1, 0):
            self.sink.on_trigger(self.serial, self.ep, host, pkt.trigger)
        if pkt.has_battery:
            self.sink.on_battery(self.serial, self.ep, host, pkt.battery)
        if pkt.has_event:
            ticks.unwrap(pkt.event_ts, 32)
            self.sink.on_aux(self.serial, self.ep, host)
        for channel, words in pkt.lh2:
            _light(self, host, channel, words)
        for (sensor, ts, width) in pkt.pulses:
            t = ticks.unwrap(ts, 32)
            if sensor < 0xf7:
                self.sink.on_pulse(self.serial, self.ep, host, t, width, sensor & 0x1f)
            else:
                self.sink.on_aux(self.serial, self.ep, host)
        return True, imu_ticks

    def parse(self, host, data, last):
        n = len(data)
        if n < 1 or (data[0] != 0x23 and data[0] != 0x24):
            return
        if n < 30:
            return
        self.decode_packet(data, 1, host, 0)
        if data[0] == 0x24 and n >= 59:
            self.decode_packet(data, 0x1e, host, 1)


class _ImuParser:
    """ImuReportParser (wired report 0x20)."""

    def __init__(self, dev, sink, serial, ep, seq=False):
        self.dev, self.sink, self.serial, self.ep = dev, sink, serial, ep
        self.last_imu_ticks = None
        self.seq = seq    # Doorman Dongle endpoint: also report each sample's sequence byte

    def parse(self, host, data, last):
        if len(data) < 1 + 3 * 17 or data[0] != 0x20:
            return
        unwrap = self.dev.ticks.unwrap
        raw = [_U32.unpack_from(data, at)[0] for at in (13, 30, 47)]
        stamps = [unwrap(stamp, 32) for stamp in raw]
        oldest = stamps.index(min(stamps))
        for i in ((0, 1, 2), (1, 2, 0), (2, 0, 1))[oldest]:
            t = unwrap(raw[i], 32)
            new = self.last_imu_ticks is None or t > self.last_imu_ticks
            if not new:
                continue
            self.last_imu_ticks = t
            known = self.dev.accel_range >= 0 and self.dev.gyro_range >= 0
            if self.seq:
                self.sink.on_imu_seq(self.serial, self.ep, host, t, data[1 + 17 * i + 16])
            self.sink.on_imu(self.serial, self.ep, host, t, _IMU6.unpack_from(data, 1 + 17 * i), True, known)


class _OpticalParser:
    """OpticalReportParser (wired): LH1 pulses (0x21, 0x25) and the LH2 stream (0x28)."""

    def __init__(self, dev, sink, serial, ep):
        self.dev, self.sink, self.serial, self.ep = dev, sink, serial, ep

    def parse(self, host, data, last):
        if not data:
            return
        rid = data[0]
        ticks = self.dev.ticks
        if rid == 0x21 and len(data) >= 0x39:
            for p in range(1, 0x39, 8):
                if data[p] == 0xff:
                    continue
                (raw,) = _U32.unpack_from(data, p + 4)
                t = ticks.unwrap(raw, 28)
                (w,) = struct.unpack_from('<H', data, p + 2)
                if w != 0xffff:
                    self._pulse(host, t, w, data[p])
        elif rid == 0x25 and len(data) >= 0x40:
            for p in range(1, 0x40, 7):
                (w,) = struct.unpack_from('<H', data, p + 1)
                if w == 0xffff:
                    continue
                (raw,) = _U32.unpack_from(data, p + 3)
                t = ticks.unwrap(raw, 28)
                self._pulse(host, t, w, data[p])
        elif rid == 0x28 and len(data) >= 2:
            p = 2
            end = p + min(data[1], len(data) - 2)
            channel, words = -1, []
            while p < end:
                b = data[p]
                if not b & 1:
                    if channel == -1 or p + 4 > end:
                        break
                    words.append(_U32.unpack_from(data, p)[0])
                    p += 4
                    continue
                if (b & 0xf) == 3:
                    if p + 4 > end:
                        break
                    _light(self, host, channel, words)
                    words = []
                    ticks.unwrap((_U32.unpack_from(data, p)[0] >> 4) & 0xffffff, 24)
                    self.sink.on_aux(self.serial, self.ep, host)
                    p += 4
                    continue
                if (b & 0xf) == 1:
                    if words:
                        _light(self, host, channel, words)
                        words = []
                    channel = b >> 4
                p += 1
            if words:
                _light(self, host, channel, words)

    def _pulse(self, host, t, w, sensor):
        if sensor < 0xf7:
            self.sink.on_pulse(self.serial, self.ep, host, t, w, sensor & 0x1f)
        else:
            self.sink.on_aux(self.serial, self.ep, host)


class _ButtonsParser:
    """ButtonsReportParser (wired buttons interface, report 0x01): buttons, trigger, axes and a
    battery byte. Only the battery report (type 0x0400) is ported: no analysis here uses the others. The C++
    only reads the device clock (ticks.Last()) and never advances it, so skipping them changes no other data.

    Bytes 12-13 of the battery report hold the voltage, which the C++ does not read. Known from recordings:
    it follows the percentage and steps up when the charging bit is set."""

    def __init__(self, sink, serial, ep):
        self.sink, self.serial, self.ep = sink, serial, ep

    def parse(self, host, data, last):
        if len(data) > 14 and data[0] == 0x01 and data[1] | data[2] << 8 == 0x0400:
            self.sink.on_battery(self.serial, self.ep, host, data[14], data[12] | data[13] << 8)
            return
        self.sink.on_skipped('wired buttons report (not decoded)', self.ep, host)


class Decoder:
    """ReportDecoder (usb_transport.cpp), feeding a Sink."""

    def __init__(self, sink):
        self.sink = sink
        self.devices = {}   # serial -> DeviceState
        self.eps = {}       # ep -> dict
        self.unknown_eps = set()  # endpoint ids last announced with a kind this decoder does not know

    def add_endpoint(self, e):
        if e.kind not in KIND_NAMES:  # newer than this port: skip it and, later, its reports
            self.eps.pop(e.ep, None)
            self.unknown_eps.add(e.ep)
            self.sink.on_skipped('endpoint of unknown kind %d' % e.kind, e.ep, None)
            return
        self.unknown_eps.discard(e.ep)
        dev = self.devices.get(e.serial)
        if dev is None:
            dev = self.devices[e.serial] = DeviceState(e.serial)
        if e.gyro_range >= 0:
            dev.gyro_range = e.gyro_range
        if e.accel_range >= 0:
            dev.accel_range = e.accel_range
        st = {'info': e, 'last_wireless': 0.0, 'connected': True}
        if e.kind == KIND_IMU:
            st['parser'] = _ImuParser(dev, self.sink, e.serial, e.ep, seq=is_doorman(e))
        elif e.kind == KIND_OPTICAL:
            st['parser'] = _OpticalParser(dev, self.sink, e.serial, e.ep)
        elif e.kind == KIND_BUTTONS:
            st['parser'] = _ButtonsParser(self.sink, e.serial, e.ep)
        else:
            st['parser'] = _WirelessParser(dev, self.sink, e.serial, e.ep)
        self.eps[e.ep] = st
        self.sink.on_endpoint(e)

    def _reset_wireless(self, st, host, why, same_device=False):
        e = st['info']
        dev = DeviceState(e.serial)
        dev.gyro_range, dev.accel_range = e.gyro_range, e.accel_range
        self.devices[e.serial] = dev
        known = st['parser'].known if same_device else (0xff, 0xff)
        st['parser'] = _WirelessParser(dev, self.sink, e.serial, e.ep, known)
        st['connected'] = False
        st['last_wireless'] = 0.0
        self.sink.on_radio_reset(e.serial, e.ep, host, why)

    def on_report(self, host, ep, last, data):
        st = self.eps.get(ep)
        if st is None:
            if ep in self.unknown_eps:
                self.sink.on_skipped('report on an endpoint of unknown kind', ep, host)
            return
        e = st['info']
        n = len(data)
        if n:
            self.sink.on_report(e.serial, ep, host, data[0], n)
        if e.kind != KIND_WIRELESS:
            st['parser'].parse(host, data, last)
            return
        if not n:
            return
        if data[0] == 0x26:
            self._reset_wireless(st, host, 'off notification (report 0x26)')
            return
        if data[0] != 0x23 and data[0] != 0x24:
            return
        if st['last_wireless'] and host - st['last_wireless'] > 1.0:
            self._reset_wireless(st, host, 'radio gap > 1 s', same_device=True)
        if not st['connected']:
            st['connected'] = True
            self.sink.on_attach(e.serial, ep, host)
        st['last_wireless'] = host
        st['parser'].parse(host, data, last)


def decode_file(path, sink, *, checkpoint=None):
    """Decodes a whole recording into `sink`. Returns (capture_start_host_time, error or None).
    A cut-off capture is no error: sink.cut_off says so."""
    dec = Decoder(sink)
    start = None
    error = None
    try:
        for index, rec in enumerate(read_records(path, cut_off=lambda: setattr(sink, 'cut_off', True))):
            if checkpoint is not None and index % 4096 == 0:
                checkpoint()
            if rec[0] == 'report':
                _, host, ep, last, data = rec
                if start is None and host > 0:
                    start = host
                dec.on_report(host, ep, last, data)
            else:
                dec.add_endpoint(rec[1])
    except ValueError as ex:
        error = str(ex)
    return start, error


class StatsSink(Sink):
    """Mirror of lhtool's StatsSink (apps/lhtool/main.cpp), for the cross-check."""

    def __init__(self):
        self.devs = {}

    def _d(self, serial):
        d = self.devs.get(serial)
        if d is None:
            d = self.devs[serial] = {'imu': 0, 'pulses': 0, 'beam': 0, 'sensor_words': 0, 'first': 0.0, 'last': 0.0,
                                     'channels': {}, 'sensors': {}}
        return d

    def on_endpoint(self, e):
        self._d(e.serial)

    def on_imu(self, serial, ep, host, ticks, raw6, new, ranges_known):
        if not (new and ranges_known):
            return
        d = self._d(serial)
        d['imu'] += 1
        t = ticks * TICK
        if d['first'] == 0:
            d['first'] = t
        d['last'] = t

    def on_lh2_beam(self, serial, ep, host, ticks, channel, bit26, bit27):
        d = self._d(serial)
        d['beam'] += 1
        d['channels'][channel] = d['channels'].get(channel, 0) + 1

    def on_lh2_sensor(self, serial, ep, host, time_s, channel, sensor):
        d = self._d(serial)
        d['sensor_words'] += 1
        d['sensors'][sensor] = d['sensors'].get(sensor, 0) + 1

    def on_pulse(self, serial, ep, host, ticks, width, sensor):
        d = self._d(serial)
        d['pulses'] += 1
        d['sensors'][sensor] = d['sensors'].get(sensor, 0) + 1

    def lines(self):
        out = []
        for serial in sorted(self.devs):
            d = self.devs[serial]
            span = d['last'] - d['first']
            out.append('%s: imu=%d (%.0f Hz) pulses=%d lh2beam=%d lh2sensor=%d' % (
                serial, d['imu'], d['imu'] / span if span > 0 else 0.0, d['pulses'], d['beam'], d['sensor_words']))
            if d['channels']:
                out.append('  lh2 channels: ' + ' '.join('%d:%d' % kv for kv in sorted(d['channels'].items())))
        return out


def _main():
    import sys
    s = StatsSink()
    start, err = decode_file(sys.argv[1], s)
    print('\n'.join(s.lines()))
    if err:
        print('decode error:', err)
