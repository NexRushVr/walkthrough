"""A recording openhouse was still writing when SteamVR closed. All names, times and samples here are invented."""

import gzip
import hashlib
from html import escape
import json
from random import Random
import struct
from time import monotonic, sleep
import zipfile
import zlib

import pytest

from fixtures.make_synthetic import DEVICES
from walkthrough import cli, extract, recording, replay, trim

SECRET = 'PrivateName-LHR-ABCDEF01'
REPORTS = 610
PAYLOAD = 37
# Stands in for lhtool session: like zlib's gzread it replays every complete record before the cut.
TOOL = """import json, struct, sys, zlib
from pathlib import Path
raw = Path(sys.argv[2]).read_bytes()
if raw.startswith(b'\\x1f\\x8b'):
    raw = zlib.decompressobj(31).decompress(raw)
off = 8
with open('trace.jsonl', 'w') as f:
    while off < len(raw):
        if raw[off] == 1:
            n, = struct.unpack_from('<I', raw, off+9)
            serial = raw[off+13:off+13+n].decode()
            off += 13+n
            size, = struct.unpack_from('<I', raw, off+2)
            off += size+6
            continue
        if off + 14 > len(raw):
            break
        t, ep, last, size = struct.unpack_from('<dHBH', raw, off+1)
        if off + 14 + size > len(raw):
            break
        p, = struct.unpack_from('<f', raw, off+15)
        row = dict(serial=serial, t=t+.05, ft=t, pt=t, position=[p,0,0], orientation=[1,0,0,0],
                   state='tracking', valid=True)
        print(json.dumps(row), file=f)
        off += 14+size
"""


def capture():
    """One device, 61 s at 10 Hz. The noise keeps gzip from folding the tail into a few bytes."""
    noise = Random(7)
    serial, config = DEVICES[0].encode(), b'{"device_class":"controller"}'
    head = recording.MAGIC + struct.pack('<BHHHBBI', 1, 1, 4, 5, 0, 3, len(serial))
    head += serial + struct.pack('<bbI', -1, -1, len(config)) + config
    rows = []
    for i in range(REPORTS):
        p = .3 * (i % 2) if 40 <= i < 120 or 310 <= i < 540 else 0
        data = struct.pack('<Bf', 1, p) + noise.randbytes(PAYLOAD - 5)
        rows.append(b'\x02' + struct.pack('<dHBH', 500 + i/10, 1, 1, len(data)) + data)
    return head, rows


def complete(head, usable):
    """Reports that are whole in the bytes a cut-off file still gives."""
    return (len(usable) - len(head)) // (14 + PAYLOAD)


@pytest.fixture
def crash(tmp_path, monkeypatch):
    """A gzip recording without its end, with its room map, its cut-off sidecar and a replay tool."""
    scratch = tmp_path / 'scratch'
    scratch.mkdir()
    for name in ('TEMP', 'TMP', 'TMPDIR'):
        monkeypatch.setenv(name, str(scratch))
    monkeypatch.setattr(cli, 'gettempdir', lambda: str(scratch))
    monkeypatch.setattr(replay, '_vrserver_running', lambda: False)
    monkeypatch.setenv('APPDATA', str(tmp_path / 'roaming'))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))
    folder = tmp_path / SECRET
    folder.mkdir()
    head, rows = capture()
    packed = gzip.compress(head + b''.join(rows), mtime=0)
    source = folder / 'recording-crash.lhraw'
    source.write_bytes(packed[:-700])
    usable = zlib.decompressobj(31).decompress(packed[:-700])
    kept = complete(head, usable)
    assert 500 < kept < REPORTS - 3 and (len(usable) - len(head)) % (14 + PAYLOAD)  # the cut is inside a record
    with pytest.raises(EOFError):
        gzip.decompress(source.read_bytes())
    room = dict(rooms=[dict(bases=[dict(serial=17, pose=dict(position=[0, 2, 0], orientation=[1, 0, 0, 0]))])])
    (folder / 'roommap.json').write_text(json.dumps(room))
    noise = Random(8)
    log = ''.join(json.dumps(dict(t=500 + i/10, event=f'synthetic {noise.randbytes(24).hex()}')) + '\n'
                  for i in range(REPORTS))
    sidecar = gzip.compress(log.encode(), mtime=0)[:-700]
    assert not zlib.decompressobj(31).decompress(sidecar).endswith(b'\n')  # it ends inside a line
    source.with_suffix('.driver.jsonl.gz').write_bytes(sidecar)
    tool = folder / 'fake.py'
    tool.write_text(TOOL)
    return source, tool, scratch, kept, packed


def broken_inside(body):
    """Gzip whose second half fails zlib's own check, after a first half that reads fine."""
    packer = zlib.compressobj(0, zlib.DEFLATED, 31)  # level 0 stores the bytes in blocks: length, its complement, data
    first = packer.compress(body[:len(body) // 2]) + packer.flush(zlib.Z_FULL_FLUSH)
    rest = bytearray(packer.compress(body[len(body) // 2:]) + packer.flush())
    rest[3] ^= 0xff  # the complement of the block length no longer matches
    return first + bytes(rest)


def run(source, tool, out, scratch, *extra):
    return cli.main(['run', str(source), '--lhtool', str(tool), '--out', str(out), '--scratch-dir', str(scratch),
                     *extra])


def test_reads_what_lhtool_reads(crash):
    source, _, _, kept, packed = crash
    head, rows = capture()
    reader = recording.open_lhraw(source)
    assert not reader.cut_off
    assert [bytes(row[4]) for row in reader if row[0] == 'report'] == [row[14:] for row in rows[:kept]]
    assert reader.cut_off
    assert replay.capture_duration(source) == pytest.approx((kept - 1) / 10)
    usable = zlib.decompressobj(31).decompress(source.read_bytes())
    digest = extract.sha256(source)
    assert extract.recording_content(source, digest) == hashlib.sha256(usable).hexdigest() != digest

    class Count(recording.Sink):
        seen = 0

        def on_report(self, serial, ep, host, report_id, length):
            self.seen += 1

    sink = Count()
    assert recording.decode_file(source, sink) == (500., None)
    assert sink.cut_off and sink.seen == kept
    # Only the end marker is missing: every record is there, and it is still a cut-off recording.
    source.write_bytes(packed[:-5])
    reader = recording.open_lhraw(source)
    assert sum(row[0] == 'report' for row in reader) == REPORTS and reader.cut_off
    # A complete recording says nothing.
    source.write_bytes(packed)
    reader = recording.open_lhraw(source)
    assert sum(row[0] == 'report' for row in reader) == REPORTS and not reader.cut_off
    sink = Count()
    assert recording.decode_file(source, sink) == (500., None) and not sink.cut_off
    assert replay.capture_duration(source) == pytest.approx(60.9)


def test_plain_file_that_ends_inside_a_record(crash):
    # lhtool session replays the complete records of such a file too: ReplayMain ignores what ReadAll returns.
    source, _, _, _, _ = crash
    head, rows = capture()
    source.write_bytes(head + b''.join(rows)[:-9])
    reader = recording.open_lhraw(source)
    assert sum(row[0] == 'report' for row in reader) == REPORTS - 1 and reader.cut_off
    assert replay.capture_duration(source) == pytest.approx(60.8)
    source.write_bytes(head + b''.join(rows))
    reader = recording.open_lhraw(source)
    assert sum(row[0] == 'report' for row in reader) == REPORTS and not reader.cut_off


def test_run_says_it_once(crash, tmp_path, capsys):
    source, tool, scratch, kept, _ = crash
    assert run(source, tool, tmp_path / 'first', scratch) == 0
    console = capsys.readouterr()
    assert console.err.splitlines().count(replay.CUT_OFF_NOTE) == 1 and replay.CUT_OFF_NOTE not in console.out
    assert 'Replaying recording (normal speed)' in console.err
    assert (tmp_path / 'first' / 'index.html').read_text(encoding='utf-8').count(escape(replay.CUT_OFF_NOTE)) == 1
    body = json.loads((tmp_path / 'first' / 'body_roles.json').read_bytes())
    assert body['inputs']['recording']['sha256'] == extract.sha256(source)  # still the bytes of the file
    # The saved analysis is opened without reading the recording again, and still says it.
    assert run(source, tool, tmp_path / 'second', scratch) == 0
    console = capsys.readouterr()
    assert 'Using saved analysis' in console.err and 'Replaying recording' not in console.err
    assert console.err.splitlines().count(replay.CUT_OFF_NOTE) == 1
    assert escape(replay.CUT_OFF_NOTE) in (tmp_path / 'second' / 'index.html').read_text(encoding='utf-8')
    result = cli.run_all(source, tmp_path / 'third', lhtool=tool, scratch_dir=scratch)
    assert result.recording_note == replay.CUT_OFF_NOTE and result.room_note is None


def test_complete_recording_has_no_notice(crash, tmp_path, capsys):
    source, tool, scratch, _, packed = crash
    source.write_bytes(packed)
    assert run(source, tool, tmp_path / 'report', scratch) == 0
    assert 'cut off' not in capsys.readouterr().err
    assert 'cut off' not in (tmp_path / 'report' / 'index.html').read_text(encoding='utf-8')
    assert cli.run_all(source, tmp_path / 'again', lhtool=tool, scratch_dir=scratch).recording_note is None


def test_anonymous_run_names_nothing(crash, tmp_path, capsys):
    source, tool, scratch, _, _ = crash
    out = tmp_path / 'shared'
    for _ in range(2):  # a fresh replay, then the saved analysis
        assert run(source, tool, out, scratch, '--anonymize') == 0
        console = capsys.readouterr()
        text = console.out + console.err
        assert console.err.splitlines().count(replay.CUT_OFF_NOTE) == 1
        for private in (str(tmp_path), SECRET, 'PrivateName', 'LHR-', source.name, source.stem, 'crash', DEVICES[0]):
            assert private not in text
        assert escape(replay.CUT_OFF_NOTE) in (out / 'index.html').read_text(encoding='utf-8')
        out = tmp_path / 'shared-again'
    assert 'Using saved analysis' in console.err
    for private in (SECRET, 'PrivateName', source.stem, 'crash'):
        assert private not in replay.CUT_OFF_NOTE


@pytest.mark.parametrize('damage', ['middle', 'checksum', 'not gzip', 'no header'])
def test_other_damage_is_still_refused(crash, tmp_path, capsys, damage):
    source, tool, scratch, _, packed = crash
    data, expected, python = {
        'middle': (broken_inside(gzip.decompress(packed)), recording.DAMAGED, zlib.error),
        'checksum': (packed[:-8] + bytes(4) + packed[-4:], recording.DAMAGED, gzip.BadGzipFile),
        'not gzip': (b'not a recording ' * 64, 'not an .lhraw file (bad magic)', gzip.BadGzipFile),
        # Cut before the first eight bytes: nothing to use, so it is refused, in plain words.
        'no header': (packed[:12], recording.CUT_AT_START, EOFError),
    }[damage]
    with pytest.raises(python):
        gzip.decompress(data)
    source.write_bytes(data)
    with pytest.raises(ValueError, match=expected.replace('(', r'\(').replace(')', r'\)')):
        list(recording.open_lhraw(source))
    assert run(source, tool, tmp_path / 'report', scratch) == 1
    error = capsys.readouterr().err.splitlines()[-1]
    assert error.startswith(f'walkthrough: {expected}')
    assert error.endswith('. Export a fresh report including a recording.') == (damage == 'not gzip')
    assert not (tmp_path / 'report').exists()
    with pytest.raises(ValueError, match='This recording is damaged|not an .lhraw file|cut off at the very start'):
        trim.trim(source, tmp_path / 'clip.zip', start=1, end=2, lhtool=tool, scratch_dir=scratch)
    assert not (tmp_path / 'clip.zip').exists()


def test_clip_of_a_cut_off_recording_is_complete(crash, tmp_path):
    source, tool, scratch, kept, _ = crash
    before = source.read_bytes()
    stages = []
    out = tmp_path / 'clip.zip'
    assert trim.trim(source, out, start=12., end=17., lhtool=tool, scratch_dir=scratch,
                     progress=lambda label, _: stages.append(label), announce=stages.append) == [out]
    assert stages.count(replay.CUT_OFF_NOTE) == 1
    assert any('Replay parity PASS' in line for line in stages)
    assert source.read_bytes() == before
    with zipfile.ZipFile(out) as archive:
        assert 'Replay parity PASS' in archive.read('validation.txt').decode()
        member = archive.read('recording/clip.lhraw')
        log = gzip.decompress(archive.read('recording/clip.driver.jsonl.gz'))  # complete as well
    # The clip starts at the recording's start: its warm-up is shorter than the shortest one that is tried.
    assert [json.loads(line)['t'] for line in log.splitlines()] == [500 + i/10 for i in range(170)]
    # A complete gzip stream holding exactly the selected records.
    clip = tmp_path / 'clip.lhraw'
    clip.write_bytes(gzip.decompress(member))
    reader = recording.open_lhraw(clip)
    rows = [row for row in reader if row[0] == 'report']
    assert not reader.cut_off
    assert rows == [row for row in recording.open_lhraw(source) if row[0] == 'report' and row[1] < 517]
    # The clip replays, and nothing about it is cut off.
    result = cli.run_all(out, tmp_path / 'clip-report', lhtool=tool, scratch_dir=scratch,
                         on_progress=lambda label, _: stages.append(label))
    assert result.recording_note is None and stages.count(replay.CUT_OFF_NOTE) == 1
    assert result.index.is_file()
    # The part that was never saved cannot be cut.
    last = (kept - 1) / 10
    with pytest.raises(ValueError, match='End exceeds the recording duration'):
        trim.trim(source, tmp_path / 'late.zip', start=last - 1, end=last + 1, no_validate=True, scratch_dir=scratch)
    assert not (tmp_path / 'late.zip').exists()
    # Up to the last saved sample it can, also when the sidecar has no rows there.
    assert trim.trim(source, tmp_path / 'tail.zip', start=last - 1, end=last, no_validate=True,
                     scratch_dir=scratch, announce=stages.append) == [tmp_path / 'tail.zip']


def test_other_commands_say_it_too(crash, tmp_path, monkeypatch):
    from walkthrough import station_check

    source, tool, scratch, _, _ = crash
    said = []
    assert replay.capture_duration(source, cut_off=lambda: said.append(True)) > 0 and said == [True]
    whole = tmp_path / 'whole.lhraw'
    whole.write_bytes(crash[4])
    assert replay.capture_duration(whole, cut_off=lambda: said.append(True)) > 0 and said == [True]
    # The station check scans the recording itself: the notice is one of its progress lines.
    stages = []
    monkeypatch.setattr(replay, 'run', lambda *args, **kwargs: (_ for _ in ()).throw(ValueError('stop here')))
    with pytest.raises(ValueError, match='stop here'):
        station_check.run(source, scratch, lhtool=tool, progress=lambda label, _: stages.append(label))
    assert stages.count(replay.CUT_OFF_NOTE) == 1


def test_compare_says_it_once(crash, tmp_path, capsys):
    source, tool, _, _, packed = crash
    whole = source.with_name('recording-whole.lhraw')
    whole.write_bytes(packed)
    for name, extra in (('private', ()), ('shared', ('--anonymize',))):
        assert cli.main(['compare', str(source), str(whole), '--map', f'A:{DEVICES[0]}=B:{DEVICES[0]}',
                         '--lhtool', str(tool), '--out', str(tmp_path / 'compared' / name), *extra]) == 0
        console = capsys.readouterr()
        said = [line for line in (console.out + console.err).splitlines() if 'cut off' in line]
        assert said == ['Warning: Recording A was cut off, probably because SteamVR closed while it was being saved. '
                        'The comparison uses the part that is there.']  # the side is named, and nothing repeats it
        if extra:
            for private in (str(tmp_path), SECRET, source.name, source.stem):
                assert private not in console.out + console.err


@pytest.mark.parametrize('saved_room', [False, True])
def test_app_status_line_with_a_room_note(crash, tmp_path, monkeypatch, saved_room):
    pytest.importorskip('imgui_bundle')
    from walkthrough.app.main import App

    source, tool, scratch, _, _ = crash
    if saved_room:  # no map beside the recording: the saved one is used, and its note has a banner of its own
        saved = tmp_path / 'roaming' / 'lh'
        saved.mkdir(parents=True)
        (source.parent / 'roommap.json').rename(saved / 'roommap.json')
    app = App(tmp_path / 'reports', scratch)
    monkeypatch.setattr(app, '_keep_tool_current', lambda: None)
    app.lhtool = tool
    app.start_recording(source)
    deadline = monotonic() + 90
    while app.busy:
        app.poll()
        assert monotonic() < deadline, app.status
        sleep(.01)
    assert not app.error, app.status
    assert bool(app.result.room_note) == saved_room
    assert app.status == replay.CUT_OFF_NOTE == app.result.recording_note


@pytest.mark.parametrize('size, scale', [((1200, 735), 1), ((1280, 720), 1.5), ((820, 500), 2)])
def test_app_status_line_is_never_cut(tmp_path, monkeypatch, size, scale):
    pytest.importorskip('imgui_bundle')
    from imgui_bundle import imgui

    from test_app_safety import frames
    from walkthrough.app.main import App

    app = App(tmp_path / 'reports', tmp_path / 'scratch')
    monkeypatch.setattr(app, '_keep_tool_current', lambda: None)
    app.status, seen, wrapped = replay.CUT_OFF_NOTE, {}, imgui.text_colored

    def draw(color, text):
        wrapped(color, text)
        seen[text] = tuple(imgui.get_item_rect_max())

    monkeypatch.setattr(imgui, 'text_colored', draw)
    with frames(app, size, scale) as render:
        app.navigate('Live overlay')
        render()
        render()
    assert not app.draw_failures
    (text, (right, bottom)), = ((text, box) for text, box in seen.items() if text.startswith(replay.CUT_OFF_CAUSE))
    assert text in (replay.CUT_OFF_CAUSE, replay.CUT_OFF_NOTE) and right <= size[0] and bottom <= size[1]


@pytest.mark.parametrize('anonymize', [False, True])
def test_app_shows_the_notice(crash, tmp_path, monkeypatch, anonymize):
    pytest.importorskip('imgui_bundle')
    from test_app_safety import frames
    from walkthrough.app import tips
    from walkthrough.app.main import App

    source, tool, scratch, _, _ = crash
    replays = []
    replayed = replay.run
    monkeypatch.setattr(replay, 'run', lambda *args, **kwargs: replays.append(True) or replayed(*args, **kwargs))
    app = App(tmp_path / 'reports', scratch, anonymize=anonymize)
    monkeypatch.setattr(app, '_keep_tool_current', lambda: None)
    app.lhtool = tool
    drawn = []
    colored = tips.colored
    monkeypatch.setattr(tips, 'colored', lambda color, label: drawn.append(label) or colored(color, label))
    for opened in (1, 2):  # the second time from the saved analysis
        app.start_recording(source)
        deadline = monotonic() + 90  # two full runs in one test: leave room on a busy PC
        while app.busy:
            app.poll()
            assert monotonic() < deadline, app.status
            sleep(.01)
        assert not app.error, app.status
        assert len(replays) == 1
        assert app.result.recording_note == replay.CUT_OFF_NOTE == app.status
        drawn.clear()
        app.navigate('Overview')
        with frames(app) as render:
            render()
            render()
        assert not app.draw_failures
        assert replay.CUT_OFF_NOTE in drawn
        if anonymize:
            shown = ' '.join([app.status, *app.checks, *drawn])
            for private in (str(tmp_path), SECRET, source.name, source.stem, DEVICES[0]):
                assert private not in shown
