"""How a recording is read: in small pieces, without mapping it, and in one pass where one is enough.
All names, times and samples here are invented."""

from collections import Counter
import gzip
import hashlib
import json
import math
import mmap
import os
from pathlib import Path
from random import Random
import re
import struct
import time
import zipfile
import zlib

import pytest

from test_cutoff_recording import REPORTS, capture, crash, run  # noqa: F401 (crash is a fixture)
from walkthrough import capture_scan, catalog, extract, inventory, recording, replay


def rows_of(path):
    reader = recording.open_lhraw(path)
    return [(row[0], *(bytes(x) if isinstance(x, (bytes, bytearray, memoryview)) else x for x in row[1:]))
            for row in reader if row[0] == 'report'], reader.cut_off


def test_gzip_is_asked_for_small_pieces(tmp_path, monkeypatch):
    # read1(n) allocates n bytes before it shrinks them to what gzip has: a megabyte per call was most of the
    # cost of reading cut-off recordings.
    head, rows = capture()
    source = tmp_path / 'recording.lhraw'
    source.write_bytes(gzip.compress(head + b''.join(rows), mtime=0))
    asked = []
    read1 = gzip.GzipFile.read1
    monkeypatch.setattr(gzip.GzipFile, 'read1', lambda self, size=-1: asked.append(size) or read1(self, size))
    found, cut = rows_of(source)
    assert len(found) == REPORTS and not cut
    assert asked and 0 < max(asked) <= 1 << 16 and min(asked) > 0
    assert [row[4] for row in found] == [row[14:] for row in rows]


def mapped(path, raw_endpoints=False):
    """The plain reader of beta 11, which mapped the whole file, with what came later: unwritten space is left out."""
    cut = []
    rows = []
    with open(path, 'rb') as f:
        end = recording._plain_header(f.read(8), f)
        unwritten = end < f.seek(0, 2)
        try:
            with mmap.mmap(f.fileno(), end, access=mmap.ACCESS_READ) as stream:
                for row in recording._read_records(stream, raw_endpoints):
                    rows.append(row)
        except recording._CutOff:
            cut.append(True)
        except ValueError as error:
            return rows, str(error)
    return rows, bool(cut or unwritten)


def buffered(path, raw_endpoints=False):
    cut = []
    rows = []
    try:
        for row in recording.read_records(path, raw_endpoints=raw_endpoints, cut_off=lambda: cut.append(True)):
            rows.append(row)
    except ValueError as error:
        return rows, str(error)
    return rows, bool(cut)


def plain(row):
    """Endpoints compare by their fields."""
    if isinstance(row[1], recording.Endpoint):
        return row[0], {name: getattr(row[1], name) for name in recording.Endpoint.__slots__}
    return row


def test_plain_recording_is_read_without_mapping_it(tmp_path, monkeypatch):
    head, rows = capture()
    body = head + b''.join(rows)
    joined = body + head + b''.join(rows[:50])
    files = [body, body[:-9], body[:len(head) + 3], body + bytes(4096), body[:-9] + bytes(4096), joined,
             body[:5000] + b'\x07' + body[5000:], body[:len(head)] + b'\x02' + bytes(8) + b'\x01\x00\x09\x05\x00' + body,
             body + b'LHRAW00', body + b'LHRAW002', *(body[:cut] for cut in range(len(head) - 20, len(head) + 120, 7))]
    source = tmp_path / 'recording.lhraw'
    expected = []
    for data in files:
        source.write_bytes(data)
        expected.append([(list(map(plain, found)), end) for found, end in (mapped(source), mapped(source, True))])
    assert sum(isinstance(end, str) for (_, end), _ in expected) >= 3  # refusals with a byte position are compared too
    assert any('at byte' in end for (_, end), _ in expected if isinstance(end, str))

    def refuse(*args, **kwargs):
        raise AssertionError('mapped')

    monkeypatch.setattr(mmap, 'mmap', refuse)
    for data, old in zip(files, expected):
        source.write_bytes(data)
        new = [(list(map(plain, found)), end) for found, end in (buffered(source), buffered(source, True))]
        assert new == old


# One pass instead of three. The old ways are kept here, on the record reader, as the reference.
def outcome(compute):
    """A value, or the kind and text of the refusal: both ways must agree on either."""
    try:
        return 'ok', compute()
    except Exception as error:  # compared, not hidden
        return 'refused', type(error).__name__, str(error)


def old_duration(path):
    """replay.capture_duration as it was: a pass over every record."""
    start, end = math.inf, -math.inf
    reader = recording.open_lhraw(path)
    for event in reader:
        if event[0] == 'report':
            start, end = min(start, event[1]), max(end, event[1])
    if start == math.inf:
        if reader.cut_off:
            raise recording.Unusable(recording.CUT_AT_START)
        raise ValueError('The recording contains no reports. Select a recording with captured tracking data.')
    duration = end - start
    if not math.isfinite(duration):
        raise ValueError('The recording timestamps do not give a valid duration.')
    return duration, reader.cut_off


def old_library_fields(path):
    """catalog.inspect as it was: another pass, then a hash of the file."""
    start, last_bin, names = None, 0, {}
    for kind, value, *_ in recording.open_lhraw(path):
        if kind == 'endpoint' and value.serial:
            names.setdefault(value.serial, None)
        if kind == 'report' and value > 0:
            if start is None:
                start = value
            last_bin = max(last_bin, int((value - start) / extract.BIN))
    if start is None:
        raise replay.InputError('No usable recording timestamps. Choose a finished recording.')
    return round((last_bin + 1) * extract.BIN, 6), list(names), hashlib.sha256(path.read_bytes()).hexdigest()


def old_content(path):
    """extract.recording_content as it was: a pass that inflates the file once more."""
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    with path.open('rb') as stream:
        if stream.read(2) != b'\x1f\x8b':
            return digest
        stream.seek(0)
        h = hashlib.sha256()
        try:
            with recording.inflated(stream) as inside:
                for chunk in iter(lambda: inside.read(1 << 20), b''):
                    h.update(chunk)
        except (EOFError, gzip.BadGzipFile, zlib.error) as error:
            raise recording._refused(error) from error
        return h.hexdigest()


def new_duration(path):
    said = []
    return replay.capture_duration(path, cut_off=lambda: said.append(True)), bool(said)


def new_library_fields(path):
    digest, entry, _, aliases = catalog.inspect(path)
    return entry['duration_s'], list(aliases), digest


def endpoint(number, serial, config=b'{"device_class":"controller"}', ranges=(-1, -1)):
    return (struct.pack('<BHHHBBI', 1, number, 4, 5, 0, 3, len(serial)) + serial
            + struct.pack('<bbI', *ranges, len(config)) + config)


def report(time, number=1, size=23, last=1, noise=Random(3)):
    return b'\x02' + struct.pack('<dHBH', time, number, last, size) + noise.randbytes(size)


def flushed(data, level=6):
    packer = zlib.compressobj(level, zlib.DEFLATED, 31)
    return packer.compress(data) + packer.flush(zlib.Z_SYNC_FLUSH)


def odd_files():
    """Recordings that are whole, cut off, padded, joined or damaged in every way the reader knows. Name, bytes."""
    noise = Random(11)
    head, rows = capture()
    body = head + b''.join(rows)
    packed = gzip.compress(body, mtime=0)
    two = recording.MAGIC + endpoint(1, b'LHR-ABCDEF01') + endpoint(2, b'') + endpoint(3, b'LHR-ABCDEF02')
    mixed = two + b''.join(report(0. if i < 3 else 900 + (i * 7 % 40) / 10, 1 + i % 3) for i in range(200))
    files = {'plain': body, 'gzip': packed, 'two devices and one without a name, times out of order': mixed,
             'the same, gzip': gzip.compress(mixed, mtime=0)}
    for at in [*range(0, len(head) + 60), *range(len(body) - 60, len(body)),
               *(noise.randrange(len(body)) for _ in range(20))]:
        files[f'plain, first {at} bytes'] = body[:at]
    for at in [*range(0, 30), *range(len(packed) - 12, len(packed)), *(noise.randrange(len(packed)) for _ in range(30))]:
        files[f'gzip, first {at} bytes'] = packed[:at]
    for zeros in (1, 15, 16, 511, 512, 4096):
        files[f'gzip cut, {zeros} zeros'] = packed[:-700] + bytes(zeros)
        files[f'gzip whole, {zeros} zeros'] = packed + bytes(zeros)
        files[f'plain cut, {zeros} zeros'] = body[:-9] + bytes(zeros)
        files[f'plain whole, {zeros} zeros'] = body + bytes(zeros)
        files[f'plain header, {zeros} zeros'] = recording.MAGIC + bytes(zeros)
        files[f'{zeros} zeros'] = bytes(zeros)
        files[f'gzip header, {zeros} zeros'] = packed[:10] + bytes(zeros)
    for count in (0, 1, 2, 300):
        part = head + b''.join(rows[:count])
        files[f'gzip flushed after {count} reports'] = flushed(part)
        files[f'gzip flushed inside report {count}'] = flushed(part + rows[count][:20])
        files[f'gzip stored, flushed after {count} reports'] = flushed(part, 0)
        files[f'plain, {count} reports'] = part
        files[f'gzip, {count} reports'] = gzip.compress(part, mtime=0)
    files['gzip, two members'] = gzip.compress(body[:9000], mtime=0) + gzip.compress(body[9000:], mtime=0)
    files['gzip, a member and a cut one'] = gzip.compress(body[:9000], mtime=0) + gzip.compress(body[9000:], mtime=0)[:-300]
    files['gzip, then one stray byte'] = packed + b'x'
    files['gzip, then other bytes'] = packed + noise.randbytes(300)
    files['gzip, cut, then other bytes'] = packed[:-700] + noise.randbytes(300)
    files['gzip, wrong checksum'] = packed[:-8] + bytes(4) + packed[-4:]
    files['gzip, wrong length'] = packed[:-4] + struct.pack('<I', len(body) + 1)
    other = gzip.compress(body[:5000] + b'\x07' + body[5000:], mtime=0)
    files['gzip, unknown record and wrong checksum'] = other[:-8] + bytes(4) + other[-4:]
    other = gzip.compress(b'LHRAW002' + body[8:], mtime=0)
    files['gzip, other version and wrong checksum'] = other[:-8] + bytes(4) + other[-4:]
    files['gzip, unknown method'] = packed[:2] + b'\x07' + packed[3:]
    for seed in range(12):
        at = Random(seed).randrange(20, len(packed) - 8)
        files[f'gzip, bit flipped at {at}'] = packed[:at] + bytes([packed[at] ^ 1 << seed % 8]) + packed[at + 1:]
    joined = body + head + b''.join(rows[:50])
    damaged = {
        'joined': joined,
        'joined, second header cut': body + recording.MAGIC[:5],
        'joined, other version': body + b'LHRAW002' + b''.join(rows[:5]),
        'joined, not a header': body + b'LHRAWxyz',
        'unknown record': body[:5000] + b'\x07' + body[5000:],
        'report flag 2': head + rows[0][:11] + b'\x02' + rows[0][12:] + b''.join(rows[1:]),
        'time is not a number': head + b''.join(rows[:9]) + report(math.nan) + b''.join(rows[9:]),
        'time is infinite': head + report(math.inf) + b''.join(rows),
        'one time below zero': head + report(-5.) + b''.join(rows),
        'all times zero': head + b''.join(report(0.) for _ in range(5)),
        'bad ranges': recording.MAGIC + endpoint(1, b'LHR-ABCDEF01', ranges=(4, -1)) + b''.join(rows),
        'serial length over the limit': recording.MAGIC + struct.pack('<BHHHBBI', 1, 1, 4, 5, 0, 3, (64 << 20) + 1) + body,
        'config length over the limit': (recording.MAGIC + struct.pack('<BHHHBBI', 1, 1, 4, 5, 0, 3, 2) + b'ab'
                                         + struct.pack('<bbI', -1, -1, (64 << 20) + 1) + body),
        'serial length past the end': recording.MAGIC + struct.pack('<BHHHBBI', 1, 1, 4, 5, 0, 3, 48 << 20) + body[8:],
        'report length past the end': b''.join((head, *rows[:-4], rows[-4][:12], struct.pack('<H', 60000), rows[-4][14:],
                                                *rows[-3:])),
        'report length wrong in the middle': b''.join((head, *rows[:200], rows[200][:12], struct.pack('<H', 60000),
                                                       rows[200][14:], *rows[201:])),
        'config length past the end at a join': body[:9000] + head[:-33] + struct.pack('<I', 4 << 20) + head[-29:] + body[9000:],
        'other version': b'LHRAW002' + body[8:],
        'not a recording': b'not a recording ' * 64,
        'empty': b'',
    }
    for name, data in damaged.items():
        files[f'plain, {name}'] = data
        files[f'gzip, {name}'] = gzip.compress(data, mtime=0)
        files[f'gzip without its end, {name}'] = gzip.compress(data, mtime=0)[:-8]
    return files


def test_one_pass_gives_what_three_gave(tmp_path):
    files = odd_files()
    kinds = Counter()
    for number, (name, data) in enumerate(files.items()):
        path = tmp_path / f'recording-{number}.lhraw'
        path.write_bytes(data)
        capture_scan._content.clear()
        length, fields, inside = outcome(lambda: old_duration(path)), outcome(lambda: old_library_fields(path)), \
            outcome(lambda: old_content(path))
        assert outcome(lambda: new_duration(path)) == length, name
        assert outcome(lambda: new_library_fields(path)) == fields, name
        digest = hashlib.sha256(data).hexdigest()
        # The answer the scan left, and the one computed without it: both are the old one.
        assert outcome(lambda: extract.recording_content(path, digest)) == inside, name
        capture_scan._content.clear()
        assert outcome(lambda: extract.recording_content(path, digest)) == inside, name
        found = outcome(lambda: capture_scan.scan(path))
        if found[0] == 'ok':
            assert (found[1].sha256, found[1].content_sha256) == (digest, inside[1]), name
            assert length[0] == 'refused' or found[1].cut_off == length[1][1], name
        else:
            assert found == length, name
        kinds[length[0] if length[0] == 'refused' else ('cut off' if length[1][1] else 'whole'),
              fields[0], re.sub(r'\d+', 'N', length[2]) if length[0] == 'refused' else ''] += 1
        path.unlink()
    # The files really cover the ground: whole, cut off and refused, in many different words.
    results = Counter()
    for (kind, *_), count in kinds.items():
        results[kind] += count
    assert results['whole'] > 20 and results['cut off'] > 60 and results['refused'] > 100, results
    assert len({text for _, _, text in kinds}) > 12, kinds
    assert sum(results.values()) == len(files) > 400


def test_fresh_analysis_inflates_the_recording_twice_not_four_times(crash, tmp_path, monkeypatch):
    # Once for its length, its cut-off state and the hash of the capture, and once to decode it.
    # Before: the header check, the length, the decode and the capture hash each opened it.
    source, tool, scratch, kept, _ = crash
    opened = Counter()
    start = recording._Inflated.__init__

    def counted(self, stream, *args, **kwargs):
        opened[Path(stream.name).name] += 1
        start(self, stream, *args, **kwargs)

    monkeypatch.setattr(recording._Inflated, '__init__', counted)
    capture_scan._content.clear()
    assert run(source, tool, tmp_path / 'report', scratch, '--no-cache') == 0
    assert opened[source.name] == 2
    # The driver log has three readers: receivers and radio, the room, and what the driver did while recording.
    assert opened[source.with_suffix('.driver.jsonl.gz').name] == 3
    body = json.loads((tmp_path / 'report' / 'body_roles.json').read_bytes())
    usable = zlib.decompressobj(31).decompress(source.read_bytes())
    assert body['inputs']['recording']['content_sha256'] == hashlib.sha256(usable).hexdigest()
    assert body['inputs']['recording']['sha256'] == hashlib.sha256(source.read_bytes()).hexdigest()
    # Adding it to the library reads it once more, not twice, and hashes the file on the way.
    opened.clear()
    hashed = []
    digest = extract.sha256
    monkeypatch.setattr(extract, 'sha256', lambda path, *args: hashed.append(Path(path).name) or digest(path, *args))
    key, entry, _, _ = catalog.inspect(source)
    assert opened[source.name] == 1 and source.name not in hashed
    assert key == body['inputs']['recording']['sha256'] and abs(entry['duration_s'] - kept / 10) < .11


def test_library_refresh_hashes_an_unchanged_source_once(crash, tmp_path, monkeypatch):
    source, _, _, _, packed = crash
    older = source.with_name('recording-older.lhraw')
    older.write_bytes(packed)
    packed_zip = source.with_name('report.zip')
    with zipfile.ZipFile(packed_zip, 'w') as archive:
        archive.writestr('recording/recording-zipped.lhraw', packed[:-300])
        archive.writestr('config/roommap.json', source.with_name('roommap.json').read_bytes())
    library = tmp_path / 'library'
    keys = [catalog.add(library, path)[0] for path in (source, older, packed_zip)]
    long_ago = time.time() - 3600
    for path in (older, packed_zip):
        os.utime(path, (long_ago, long_ago))  # the first one was written just now, like a session still running
    entries = catalog.read(library)
    read = []
    digest, member = extract.sha256, inventory.member_hash
    monkeypatch.setattr(extract, 'sha256', lambda path, *args: read.append(Path(path).name) or digest(path, *args))
    monkeypatch.setattr(inventory, 'member_hash', lambda path, *args: read.append(Path(path).name) or member(path, *args))

    def refresh(known):
        read.clear()
        states = [catalog.status(key, entries[key], known=known) for key in keys]
        return sorted(read), [(state['copies'], state['stale_sources']) for state in states]

    everything = sorted(path.name for path in (source, older, packed_zip))
    fine = [(1, [])] * 3
    # Asked without a memory, as the command line and the MCP tools ask: every source is read every time.
    assert refresh(None) == refresh(None) == (everything, fine)
    known = {}
    assert refresh(known) == (everything, fine)
    # Again: only the file that was changed in the last two minutes is read. It may still be growing.
    assert refresh(known) == ([source.name], fine) and len(known) == 2
    # A source that grows or shrinks is read again and no longer counts, whatever its date says.
    with older.open('ab') as stream:
        stream.write(b'more')
    os.utime(older, (long_ago, long_ago))
    assert refresh(known) == (sorted([source.name, older.name]), [(1, []), (0, [str(older)]), (1, [])])
    # So is one with another date and the same size.
    older.write_bytes(packed)
    os.utime(older, (long_ago + 5, long_ago + 5))
    assert refresh(known) == (sorted([source.name, older.name]), fine)
    assert refresh(known) == ([source.name], fine)
    # The app's library page keeps one memory while it runs.
    pytest.importorskip('imgui_bundle')
    from walkthrough.app import sessions

    monkeypatch.setattr(sessions, '_HASHED', {})
    for expected in (everything, [source.name]):
        read.clear()
        panel = sessions.Sessions(library)
        panel.refresh()
        assert sorted(read) == expected and [panel.states[key]['copies'] for key in keys] == [1, 1, 1]
