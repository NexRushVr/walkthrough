"""More ways a recording can end early or be damaged. All names, times and samples here are invented."""

import gzip
from html import escape
import json
from pathlib import Path
from random import Random
import struct
import zlib

import pytest

from fixtures.make_synthetic import DEVICES
from test_cutoff_recording import PAYLOAD, REPORTS, TOOL, capture, crash, run  # noqa: F401 (crash is a fixture)
from test_driver_sidecar import pose, write
from walkthrough import capture_scan, cli, driver_sidecar, extract, loss_map, radio_log, recording, replay

# lhtool stops at the first record it cannot read (ReadAll returns false) and replays what came before.
STOPS = TOOL.replace('        if off + 14 > len(raw):', '        if raw[off] != 2 or off + 14 > len(raw):')
assert STOPS != TOOL


def reports(source):
    reader = recording.open_lhraw(source)
    return [bytes(row[4]) for row in reader if row[0] == 'report'], reader.cut_off


# The PC crashed or lost power while openhouse recorded: the file ends in zero bytes that were never written.
@pytest.mark.parametrize('zeros', [16, 64, 512, 4096, 98304])
def test_zeros_after_the_cut_read_like_the_clean_cut(crash, zeros):
    source, _, _, kept, packed = crash
    clean, cut = reports(source)
    assert cut and len(clean) == kept
    content = extract.recording_content(source, extract.sha256(source))
    source.write_bytes(packed[:-700] + bytes(zeros))
    assert reports(source) == (clean, True)
    assert replay.capture_duration(source) == pytest.approx((kept - 1) / 10)
    assert extract.recording_content(source, extract.sha256(source)) == content  # the same recording as the clean cut


@pytest.mark.parametrize('zeros', [1, 15, 16, 511, 512, 4096])
@pytest.mark.parametrize('size', [REPORTS, 5, 0])
def test_complete_gzip_followed_by_zeros_is_complete(crash, zeros, size):
    # A padded or preallocated file, not a crash. The end marker of a gzip stream can end in zero bytes itself.
    source, _, _, _, _ = crash
    head, rows = capture()
    packed = gzip.compress(head + b''.join(rows[:size]), mtime=0)
    assert packed[-2:] == bytes(2)  # under 64 KiB a marker ends in zeros, and they look unwritten with the rest
    source.write_bytes(packed + bytes(zeros))
    found, cut = reports(source)
    assert len(found) == size and not cut
    assert extract.recording_content(source, 'file') == extract.hashlib.sha256(gzip.decompress(packed)).hexdigest()


@pytest.mark.parametrize('zeros', [1, 13, 14, 16, 512, 4096])
def test_joined_recording_followed_by_zeros_is_complete(crash, zeros):
    # openhouse's ring save joins several gzip parts. Only the last part's end marker is next to the zeros.
    source, _, _, _, _ = crash
    head, rows = capture()
    parts = [gzip.compress(part, mtime=0) for part in (head, b''.join(rows[:300]), b''.join(rows[300:]))]
    source.write_bytes(b''.join(parts) + bytes(zeros))
    found, cut = reports(source)
    assert len(found) == REPORTS and not cut and not capture_scan.scan(source).cut_off
    # Cut inside the last part, or inside its header, it is still a cut-off recording.
    for last, whole in ((parts[2][:-700], 300), (parts[2][:3], 300)):
        source.write_bytes(parts[0] + parts[1] + last + bytes(max(zeros, 16)))
        found, cut = reports(source)
        assert len(found) >= whole and cut and capture_scan.scan(source).cut_off


def test_complete_gzip_with_a_wrong_checksum_and_zeros_is_not_called_complete(crash):
    # Without zeros behind it this file is refused (CRC check failed). With them nothing proves it whole or broken:
    # every record is read, as lhtool reads them, and it is called cut off.
    source, _, _, _, packed = crash
    source.write_bytes(packed[:-8] + bytes([packed[-8] ^ 1]) + packed[-7:] + bytes(4096))
    found, cut = reports(source)
    assert len(found) == REPORTS and cut


def test_gzip_header_followed_by_zeros_is_not_an_empty_recording(crash):
    source, _, _, _, packed = crash
    assert packed[9] and not any(packed[4:8])
    source.write_bytes(packed[:10] + bytes(4096))
    with pytest.raises(recording.Unusable, match='cut off at the very start'):
        list(recording.open_lhraw(source))


def test_plain_file_that_ends_in_zeros(crash):
    source, _, _, _, _ = crash
    head, rows = capture()
    body = head + b''.join(rows)
    for data, whole in ((body[:-9] + bytes(4096), REPORTS - 1),   # the zeros start inside a record
                        (body + bytes(4096), REPORTS)):          # or right after one
        source.write_bytes(data)
        found, cut = reports(source)
        assert len(found) == whole and cut
        assert replay.capture_duration(source) == pytest.approx((whole - 1) / 10)
    # Zero bytes that are a report's own data stay data: fewer than a sector, and the recording is complete.
    source.write_bytes(head + b''.join(rows[:-1]) + rows[-1][:14] + bytes(PAYLOAD))
    found, cut = reports(source)
    assert len(found) == REPORTS and found[-1] == bytes(PAYLOAD) and not cut
    for nothing, why in ((bytes(4096), recording.EMPTY), (head[:8] + bytes(4096), recording.CUT_AT_START)):
        source.write_bytes(nothing)
        with pytest.raises(recording.Unusable) as refused:
            replay.capture_duration(source)
        assert str(refused.value) == why
    source.write_bytes(packed_zeros := gzip.compress(head, mtime=0)[:12] + bytes(4096))
    with pytest.raises(ValueError, match='cut off at the very start'):
        list(recording.open_lhraw(source))
    assert source.read_bytes() == packed_zeros


def test_run_with_recording_and_sidecar_both_ending_in_zeros(crash, tmp_path, capsys):
    source, tool, scratch, kept, packed = crash
    tool.write_text(STOPS)
    sidecar = source.with_suffix('.driver.jsonl.gz')
    whole = loss_map.recorded_receivers(sidecar)
    source.write_bytes(packed[:-700] + bytes(8192))
    sidecar.write_bytes(sidecar.read_bytes() + bytes(8192))
    assert loss_map.recorded_receivers(sidecar) == whole
    assert run(source, tool, tmp_path / 'report', scratch) == 0
    console = capsys.readouterr()
    assert console.err.splitlines().count(replay.CUT_OFF_NOTE) == 1
    assert escape(replay.CUT_OFF_NOTE) in (tmp_path / 'report' / 'index.html').read_text(encoding='utf-8')


# Cut off at the end, or damaged in the middle? A gzip file that was closed properly can still end inside its last
# record: when one write of openhouse fails, for example on a full disk, and the file is closed afterwards.
def test_closed_gzip_that_ends_inside_its_last_record_is_cut_off(crash):
    source, _, _, _, _ = crash
    head, rows = capture()
    largest = b'\x02' + struct.pack('<dHBH', 600, 1, 1, 65535)
    for last in (rows[-1][:-9], rows[-1][:5], largest, largest + bytes(65534)):
        source.write_bytes(gzip.compress(head + b''.join(rows[:-1]) + last, mtime=0))
        found, cut = reports(source)
        assert len(found) == REPORTS - 1 and cut
        scanned = capture_scan.scan(source)
        assert scanned.reports == REPORTS - 1 and scanned.cut_off


def wrong_serial_length():
    """Two captures joined. The device description of the second claims a name of 4 MiB.
    Returns the capture, its whole reports and the share read."""
    head, rows = capture()
    size = len(recording.MAGIC) + 13
    again = head[:size - 4] + struct.pack('<I', 4 << 20) + head[size:]
    body = head + b''.join(rows[:300]) + again + b''.join(rows * 3)
    return body, 300, int(100 * (len(head) + 300 * (14 + PAYLOAD) + size) / len(body))


def wrong_config_length():
    """Two captures joined. The device description of the second claims 4 MiB of text."""
    head, rows = capture()
    serial = len(head) - len(recording.MAGIC) - 14 - 6 - len(b'{"device_class":"controller"}')
    size = len(recording.MAGIC) + 14 + serial + 2
    again = head[:size] + struct.pack('<I', 4 << 20) + head[size + 4:]
    body = head + b''.join(rows[:300]) + again + b''.join(rows * 3)
    return body, 300, int(100 * (len(head) + 300 * (14 + PAYLOAD) + size + 4) / len(body))


@pytest.mark.parametrize('damage', [wrong_serial_length, wrong_config_length])
def test_wrong_length_in_a_closed_gzip_is_damage_not_a_cut(crash, tmp_path, capsys, damage):
    source, tool, scratch, _, _ = crash
    body, whole, share = damage()
    assert 0 < share < 100
    sentence = ('This recording is damaged partway through, not just cut off at the end, so Walkthrough cannot use it. '
                f'Only about the first {share} percent of it can be read. '
                'Copy it again from the PC that recorded it, or use another recording.')
    source.write_bytes(gzip.compress(body, mtime=0))
    reader = recording.open_lhraw(source)
    seen = []
    with pytest.raises(recording.Damaged) as failure:
        for row in reader:
            seen.append(row[0])
    assert str(failure.value) == sentence and failure.value.args == (sentence,)
    assert seen.count('report') == whole and not reader.cut_off  # the records before it came out first
    for extra in ((), ('--anonymize',)):
        assert run(source, tool, tmp_path / 'report', scratch, *extra) == 1
        console = capsys.readouterr()
        assert console.err.splitlines()[-1] == f'walkthrough: {sentence}'
        assert replay.CUT_OFF_NOTE not in console.err + console.out and 'Export a fresh report' not in console.err
        assert not (tmp_path / 'report').exists()
    # Without its end marker the same file was not closed properly. Nothing tells the two apart: cut off, as before.
    source.write_bytes(gzip.compress(body, mtime=0)[:-8])
    found, cut = reports(source)
    assert len(found) == whole and cut
    # A plain file has no end marker and no checksum at all. It keeps the cautious reading too.
    source.write_bytes(body)
    found, cut = reports(source)
    assert len(found) == whole and cut


def test_damage_at_the_start_and_in_the_app():
    assert str(recording.Damaged(20, 4 << 20)) == (
        'This recording is damaged partway through, not just cut off at the end, so Walkthrough cannot use it. '
        'Almost none of it can be read. Copy it again from the PC that recorded it, or use another recording.')
    pytest.importorskip('imgui_bundle')
    from walkthrough.app import safety

    error = recording.Damaged(1, 2)
    assert safety.failure('replay', error) == str(error) and '50 percent' in str(error)
    assert safety.failure('replay', ValueError('unknown record type 32 at byte 5')) == (
        'Unreadable or invalid input. Check the recording and room map.')


def other_record():
    """A capture with a record of an unknown type after 300 reports, and where that record starts."""
    head, rows = capture()
    at = len(head) + 300 * len(rows[0])
    body = head + b''.join(rows * 10)  # more than one piece of the file, so there is a rest to read
    return body, body[:at] + b'\x20' + body[at + 1:], at


def test_damaged_gzip_is_named_and_an_unknown_record_is_not(crash, tmp_path, capsys):
    source, tool, scratch, _, _ = crash
    body, other, at = other_record()
    stored = bytearray(gzip.compress(body, 0, mtime=0))  # stored, not packed: one wrong byte stays one wrong byte
    where = stored.index(body[at:at + 40])
    stored[where] = 0x20
    unknown = f'unknown record type 32 at byte {at}. Export a fresh report including a recording.'
    # The same wrong record. Only a broken checksum makes it damage: a newer format can have such a record too.
    for data, sentence in ((bytes(stored), recording.DAMAGED), (gzip.compress(other, mtime=0), unknown),
                           (gzip.compress(other, mtime=0)[:-8], unknown), (other, unknown)):
        source.write_bytes(data)
        seen = []
        with pytest.raises(ValueError) as failure:
            for row in recording.open_lhraw(source):
                seen.append(row[0])
        assert seen.count('report') == 300 and str(failure.value) == sentence.partition('. Export')[0]
        assert isinstance(failure.value, recording.Unusable) == (sentence == recording.DAMAGED)
        assert run(source, tool, tmp_path / 'report', scratch) == 1
        assert capsys.readouterr().err.splitlines()[-1] == f'walkthrough: {sentence}'
        assert not (tmp_path / 'report').exists()
    source.write_bytes(stored)
    assert run(source, tool, tmp_path / 'report', scratch, '--anonymize') == 1
    assert capsys.readouterr().err.splitlines()[-1] == f'walkthrough: {recording.DAMAGED}'
    # Reading the rest for its checksum can be cancelled too.
    asked = []
    with pytest.raises(replay.RunCancelled):
        replay.capture_duration(source, cancel=lambda: asked.append(True) or len(asked) > 2)
    pytest.importorskip('imgui_bundle')
    from walkthrough.app import safety

    with pytest.raises(recording.Unusable) as failure:
        replay.capture_duration(source)
    assert safety.failure('replay', failure.value) == recording.DAMAGED


def test_guide_says_what_happens_with_damage():
    guide = (Path(__file__).resolve().parents[1] / 'docs' / 'recordings-and-replay.md').read_text(encoding='utf-8')
    damage, = (line for line in guide.splitlines() if line.startswith('- The recording is damaged partway through'))
    assert 'says that it is damaged' in damage and 'in some cases about how much' in damage
    assert 'Copy it again from the PC that recorded it' in damage and 'Copy it again from the PC' in recording.DAMAGED
    log, = (line for line in guide.splitlines() if line.startswith('The driver log beside a recording'))
    for part in ('the command line says that it is incomplete', '`messages` of a finished', 'gone after a moment',
                 f'**Driver log** page of the report says it too, under **{driver_sidecar.TITLE}**'):
        assert part in log
    tools = (Path(__file__).resolve().parents[1] / 'docs' / 'mcp.md').read_text(encoding='utf-8')
    assert 'such as that it was cut off or that its driver log is incomplete' in tools


@pytest.mark.parametrize('extra', [(), ('--anonymize',)])
def test_driver_log_page_keeps_that_the_log_is_incomplete(crash, tmp_path, capsys, extra):
    # The guide sends the reader there: the line on the console is gone when the report opens.
    source, tool, scratch, _, packed = crash
    source.write_bytes(packed)
    rows = [pose(500 + i / 100, DEVICES[0]) for i in range(3000)]
    for cut in (0, 700):
        write(source.with_suffix('.driver.jsonl.gz'), rows, cut=cut)
        out = tmp_path / f'report-{cut}'
        assert run(source, tool, out, scratch, *extra) == 0
        assert (replay.DRIVER_LOG_NOTE in capsys.readouterr().err) == bool(cut)
        section = (out / 'driver_log.html').read_text(encoding='utf-8').split('id="while-recording"')[1]
        assert ('The driver log is cut off or damaged' in section) == bool(cut)


@pytest.mark.parametrize('size', [1, 512])
def test_most_damaged_copies_are_called_damaged(crash, size):
    # A flipped bit or a lost sector in the middle of the file, as a bad copy or a bad disk leaves it.
    source, _, _, _, packed = crash
    said = []
    for seed in range(40):
        at = Random(seed).randrange(1000, len(packed) - 1000)
        lost = bytes(size) if size > 1 else bytes([packed[at] ^ 1 << seed % 8])
        source.write_bytes(packed[:at] + lost + packed[at + size:])
        with pytest.raises(ValueError) as failure:
            replay.capture_duration(source)
        said.append(str(failure.value))
    assert said.count(recording.DAMAGED) >= 36, said


# The driver log beside a recording is optional. A crash that cuts the recording off can cut or damage the log.
LINK = 'LHR-ABCDEF01: connected on Doorman Dongle OHDG-TEST-A slot 3'


def driver_log(rows=REPORTS, first=LINK):
    noise = Random(8)
    events = [first, *(f'synthetic {noise.randbytes(24).hex()}' for _ in range(rows - 1))]
    return ''.join(json.dumps(dict(t=500 + i/10, event=event)) + '\n' for i, event in enumerate(events)).encode()


def flipped(data):
    data = bytearray(data)
    data[len(data) // 2] ^= 0x10
    return bytes(data)


DAMAGED_LOGS = {
    'flipped bit': lambda: flipped(gzip.compress(driver_log(), mtime=0)),
    'wrong checksum': lambda: gzip.compress(driver_log(), mtime=0)[:-8] + bytes(4) + gzip.compress(driver_log(), mtime=0)[-4:],
    'bytes after the end': lambda: gzip.compress(driver_log(), mtime=0) + Random(9).randbytes(300),
    'broken line': lambda: gzip.compress(driver_log(300) + b'{"t": 530.0, "event": "broken\n' + driver_log(300, 'x'), mtime=0),
    'no time': lambda: gzip.compress(driver_log(300) + b'{"event": "synthetic"}\n', mtime=0),
    'not a row': lambda: gzip.compress(driver_log(300) + b'["event"]\n' + driver_log(300, 'x'), mtime=0),
    'cut': lambda: gzip.compress(driver_log(), mtime=0)[:-700],
    'cut and zero-filled': lambda: gzip.compress(driver_log(), mtime=0)[:-700] + bytes(4096),
    'cut, then other bytes': lambda: gzip.compress(driver_log(), mtime=0)[:-700] + Random(9).randbytes(8192),
    'not gzip': lambda: driver_log(50),
    'only zeros': lambda: bytes(4096),
    'empty': lambda: b'',
}


@pytest.mark.parametrize('damage', DAMAGED_LOGS)
def test_damaged_driver_log_does_not_stop_the_report(crash, tmp_path, capsys, damage):
    source, tool, scratch, _, packed = crash
    source.write_bytes(packed)  # the recording itself is complete
    sidecar = source.with_suffix('.driver.jsonl.gz')
    sidecar.write_bytes(DAMAGED_LOGS[damage]())
    said = []
    links, _ = loss_map.recorded_receivers(sidecar, lambda: said.append(True))
    assert said == [True]
    # The rows before the damage are used. A file that was never a driver log has none.
    assert links == ({} if damage in ('not gzip', 'only zeros', 'empty') else {'LHR-ABCDEF01': ['OHDG-TEST-A slot 3']})
    assert run(source, tool, tmp_path / 'report', scratch) == 0
    console = capsys.readouterr()
    assert console.err.splitlines().count(replay.DRIVER_LOG_NOTE) == 1 and replay.DRIVER_LOG_NOTE not in console.out
    assert 'cut off' not in console.err  # the recording is whole: its notice is not for the log
    for raw in ('CRC check failed', 'Not a gzipped file', 'Invalid control character', 'Error -3', 'Expecting'):
        assert raw not in console.err


def test_radio_numbers_no_driver_prints_are_left_out(tmp_path):
    # float() makes infinity of 400 digits. From Python 3.11 on, int() refuses 5000 and the report would stop.
    long, longer, link = '9' * 400, '9' * 5000, 'Doorman Dongle OHDG-TEST-A link (30 s): '
    whole = '20.0 kB/s, drops 0.1/s, rssi -40/-50 dBm'
    events = [LINK, f'LHR-11223344: connected on Doorman Dongle OHDG-TEST-A slot {longer}',
              f'Doorman Dongle OHDG-TEST-A: repeaters in use 0x3, repeater {longer} (TEST-B) joined',
              f'{link}slot {longer}: loss 1.5%, {whole}; slot 3: loss 2.5%, {whole}, 5 answers from a repeater (1.5%)',
              f'{link}slot 3: loss {long}%, {whole}', f'{link}slot 3: loss 3.5%, {long} kB/s, drops {long}/s',
              f'{link}slot 3: loss 4.5%, 20.0 kB/s, drops 0.1/s, rssi -{longer}/-{longer} dBm',
              f'{link}slot 3: loss 5.5%, {whole}, {longer} answers from a repeater (1.5%)',
              f'{link}slot 3: loss 6.5%, {whole}, 5 answers from a repeater ({long}%)']
    sidecar = tmp_path / 'capture.driver.jsonl.gz'
    sidecar.write_bytes(gzip.compress(''.join(json.dumps(dict(t=500 + 40*i, event=event)) + '\n'
                                              for i, event in enumerate(events)).encode()))
    links, slots = loss_map.recorded_receivers(sidecar)
    assert links == {'LHR-ABCDEF01': ['OHDG-TEST-A slot 3']} and list(slots) == ['OHDG-TEST-A slot 3']
    assert [(s.loss, s.kbps, s.dongle_hears, s.repeater_pct) for _, s in slots['OHDG-TEST-A slot 3']] == [
        (2.5, 20., -40, 1.5), (3.5, None, None, None), (4.5, 20., None, None), (5.5, 20., -40, None),
        (6.5, 20., -40, None)]
    assert not radio_log.REPEATER.fullmatch(f'repeater {longer} (TEST-B) joined')
    server = tmp_path / 'vrserver.txt'
    server.write_text(''.join(f'Thu Jan {day} 2025 00:00:01.000 [Info] - lighthouse: [INFO] LHR-ABCDEF01: connected to '
                              f'receiver {name}\n' for day, name in ((long, 'TEST-1'), ('2', 'TEST-2'))), encoding='utf-8')
    assert [c['dongle'] for c in radio_log.parse_driver_log([server], 'synthetic')['connections']] == ['TEST-2']


def test_a_long_driver_log_can_be_cancelled_while_the_radio_reports_are_read(tmp_path):
    sidecar = tmp_path / 'capture.driver.jsonl.gz'
    sidecar.write_bytes(gzip.compress(b'{"poll":true,"t":500.0}\n' * 5000 + driver_log(1)))
    asked = []
    token = replay.worker_cancel.set(lambda: asked.append(True) or len(asked) > 2)
    try:
        with pytest.raises(replay.RunCancelled):
            loss_map.recorded_receivers(sidecar)
    finally:
        replay.worker_cancel.reset(token)
    assert len(asked) == 3 and loss_map.recorded_receivers(sidecar)[0]


def test_whole_driver_log_and_cut_off_recording_say_nothing_about_the_log(crash, tmp_path, capsys):
    source, tool, scratch, _, packed = crash
    sidecar = source.with_suffix('.driver.jsonl.gz')
    said = []
    loss_map.recorded_receivers(sidecar, lambda: said.append(True))
    assert said == [True]  # the fixture's log is cut off, like its recording
    assert run(source, tool, tmp_path / 'cut', scratch) == 0
    console = capsys.readouterr()
    assert replay.DRIVER_LOG_NOTE not in console.err and console.err.splitlines().count(replay.CUT_OFF_NOTE) == 1
    source.write_bytes(packed)
    sidecar.write_bytes(gzip.compress(driver_log(), mtime=0))
    assert loss_map.recorded_receivers(sidecar, lambda: said.append(True))[0] == {'LHR-ABCDEF01': ['OHDG-TEST-A slot 3']}
    assert said == [True]
    assert run(source, tool, tmp_path / 'whole', scratch, '--anonymize') == 0
    console = capsys.readouterr()
    assert replay.DRIVER_LOG_NOTE not in console.err and 'cut off' not in console.err
    for private in ('LHR-', 'OHDG', 'PrivateName'):
        assert private not in replay.DRIVER_LOG_NOTE


# Nothing to analyze: say why in one plain sentence, on the command line and in the app.
def flushed(data):
    """A gzip stream that stops right after these bytes, without its end."""
    packer = zlib.compressobj(6, zlib.DEFLATED, 31)
    return packer.compress(data) + packer.flush(zlib.Z_SYNC_FLUSH)


def head_only():
    return capture()[0]


NOTHING = {
    'empty file': (lambda: b'', recording.EMPTY),
    'only unwritten space': (lambda: bytes(4096), recording.EMPTY),
    'plain, cut inside the header': (lambda: recording.MAGIC[:5], recording.CUT_AT_START),
    'plain, cut inside the header, then zeros': (lambda: recording.MAGIC[:5] + bytes(4096), recording.CUT_AT_START),
    'plain, cut inside the device description': (lambda: head_only()[:-9], recording.CUT_AT_START),
    'plain, cut inside the first report': (lambda: head_only() + capture()[1][0][:-9], recording.CUT_AT_START),
    'gzip, cut inside its own header': (lambda: gzip.compress(head_only(), mtime=0)[:5], recording.CUT_AT_START),
    'gzip, cut before eight bytes come out': (lambda: flushed(recording.MAGIC[:5]), recording.CUT_AT_START),
    'gzip header, then zeros': (lambda: gzip.compress(head_only(), mtime=0)[:10] + bytes(4096), recording.CUT_AT_START),
    'gzip, cut before the first report': (lambda: flushed(head_only()), recording.CUT_AT_START),
    'gzip, cut inside the first report': (lambda: flushed(head_only() + capture()[1][0][:-9]), recording.CUT_AT_START),
}


@pytest.mark.parametrize('kind', NOTHING)
def test_nothing_saved_says_why(crash, tmp_path, capsys, kind):
    source, tool, scratch, _, _ = crash
    data, sentence = NOTHING[kind]
    source.write_bytes(data())
    for extra in ((), ('--anonymize',)):
        assert run(source, tool, tmp_path / 'report', scratch, *extra) == 1
        console = capsys.readouterr()
        assert console.err.splitlines()[-1] == f'walkthrough: {sentence}'
        assert replay.CUT_OFF_NOTE not in console.err + console.out and not (tmp_path / 'report').exists()
    try:
        replay.capture_duration(source)
    except recording.Unusable as error:
        pytest.importorskip('imgui_bundle')
        from walkthrough.app import safety

        assert safety.failure('replay', error) == sentence  # what the app shows
    else:
        raise AssertionError('opened')


@pytest.mark.parametrize('data', [lambda: gzip.compress(head_only(), mtime=0), head_only, lambda: recording.MAGIC])
def test_complete_recording_without_reports_keeps_its_text(crash, tmp_path, capsys, data):
    # Closed properly, or a plain file that stops between two records: nothing says it was cut off.
    source, tool, scratch, _, _ = crash
    source.write_bytes(data())
    assert run(source, tool, tmp_path / 'report', scratch) == 1
    assert capsys.readouterr().err.splitlines()[-1] == (
        'walkthrough: The recording contains no reports. Select a recording with captured tracking data. '
        'Export a fresh report including a recording.')


# Cutting without the replay check reads the recording by another road. No traceback there either.
def clip(source, scratch, out):
    return cli.main(['trim', str(source), '--from', '1', '--to', '2', '--out', str(out), '--no-validate',
                     '--scratch-dir', str(scratch)])


@pytest.mark.parametrize('kind', NOTHING)
def test_trim_without_validation_says_why_nothing_was_saved(crash, tmp_path, capsys, kind):
    source, _, scratch, _, _ = crash
    data, sentence = NOTHING[kind]
    source.write_bytes(data())
    assert clip(source, scratch, tmp_path / 'clip.zip') == 1
    error = capsys.readouterr().err.splitlines()
    assert error[-1] in (f'walkthrough: {sentence}', 'walkthrough: No recording samples in this interval.')
    assert 'Traceback' not in ' '.join(error) and not (tmp_path / 'clip.zip').exists()


@pytest.mark.parametrize('data', [lambda: gzip.compress(head_only(), mtime=0)[:10] + b'\xff' * 64,
                                  lambda: gzip.compress(capture()[0] + b''.join(capture()[1]), mtime=0)[:-8] + bytes(8)])
def test_trim_without_validation_refuses_damaged_gzip_cleanly(crash, tmp_path, capsys, data):
    source, _, scratch, _, _ = crash
    source.write_bytes(data())
    assert clip(source, scratch, tmp_path / 'clip.zip') == 1
    assert capsys.readouterr().err.splitlines()[-1] == f'walkthrough: {recording.DAMAGED}'
    assert not (tmp_path / 'clip.zip').exists()
