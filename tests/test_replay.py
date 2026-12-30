import ctypes
import errno
import hashlib
import json
import os
from pathlib import Path
from shutil import disk_usage
import struct
import subprocess
import sys
import zipfile

import pytest


@pytest.fixture
def replay(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from walkthrough import replay

    monkeypatch.setenv('APPDATA', str(tmp_path / 'real-roaming'))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'real-local'))
    # The lhtool search reads every candidate. Keep it out of the real Downloads folder.
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path / 'home'))
    return replay


def capture(duration=30):
    report = struct.Struct('<dHBH')
    return b'LHRAW001' + b''.join(b'\x02' + report.pack(host, 1, 1, 0) for host in (1, 1 + duration))


@pytest.mark.parametrize('room_name', ['roommap.json', 'RoomMap.JSON'])
def test_pair_dropped_recording_and_room(replay, tmp_path, room_name):
    cap = tmp_path / 'a.lhraw'
    cap.write_bytes(capture())
    room = tmp_path / 'x' / room_name
    room.parent.mkdir()
    room.write_text('{}')

    inputs = replay.pair_dropped([room, cap])
    assert (inputs.recording, inputs.room) == (cap.resolve(), room.resolve())
    assert inputs.driver_log is None
    assert inputs.room_note is None

    sidecar = cap.with_suffix('.driver.jsonl.gz')
    sidecar.touch()
    assert replay.pair_dropped([cap, room]).driver_log == sidecar.resolve()


def test_pair_dropped_rejects_two_recordings(replay, tmp_path):
    a_lhraw, b_lhraw = tmp_path / 'a.lhraw', tmp_path / 'b.lhraw'
    for path in (a_lhraw, b_lhraw):
        path.write_bytes(capture())
    with pytest.raises(ValueError) as failure:
        replay.pair_dropped([a_lhraw, b_lhraw])
    assert str(failure.value) == 'Drop one bug-report zip, or one recording together with its roommap.json.'


def test_pair_dropped_single_path_passthrough(replay):
    zip_path = Path('report.zip')
    assert replay.pair_dropped([zip_path]) == zip_path


@pytest.mark.parametrize('modern', [False, True])
def test_reserved_windows_names(replay, tmp_path, monkeypatch, modern):
    from pathlib import PurePath
    from walkthrough import catalog

    if modern:
        monkeypatch.delattr(PurePath, 'is_reserved', raising=False)
        monkeypatch.setattr(os.path, 'isreserved', lambda name: name == 'future.lhraw', raising=False)
        blocked = 'future.lhraw'
    else:
        monkeypatch.delattr(os.path, 'isreserved', raising=False)
        for name in ('aux', 'CON .txt', 'prn.gz', 'NUL', 'CONIN$', 'CONOUT$', 'COM1', 'lpt9', 'COM\xb2.txt'):
            assert replay.reserved_name(name)
        blocked = 'Nul.lhraw'

    def report(name, filename):
        path = tmp_path / name
        with zipfile.ZipFile(path, 'w') as archive:
            archive.writestr('recording/' + filename, capture())
            archive.writestr('config/roommap.json', '{}')
        return replay.intake(path, scratch=tmp_path)

    with pytest.raises(ValueError, match='recording name'):
        report('blocked.zip', blocked)
    allowed = 'COM10.test-1.lhraw.gz'
    assert report('allowed.zip', allowed).recording.name == allowed
    if os.name == 'nt':
        with pytest.raises(ValueError, match='ambiguous Windows path'):
            catalog.physical_path(tmp_path / blocked)
        assert catalog.physical_path(tmp_path) == tmp_path


@pytest.mark.parametrize('filename', ['two words.lhraw', '\xe9t\xe9.lhraw', '.hidden.lhraw', 'con.lhraw.gz'])
def test_zip_recording_name_guidance(replay, tmp_path, filename):
    from walkthrough.app import safety

    path = tmp_path / 'report with spaces.zip'
    with zipfile.ZipFile(path, 'w') as archive:
        archive.writestr('recording/' + filename, capture())
        archive.writestr('config/roommap.json', '{}')
    with pytest.raises(ValueError) as error:
        replay.intake(path, scratch=tmp_path)
    hint = safety.failure('replay', error.value)
    assert 'recording name' in hint and 'zip' in hint and 'spaces' in hint
    assert filename not in hint and str(tmp_path) not in hint


def test_intake_zip_missing_recording(replay, tmp_path):
    bug_report = tmp_path / 'report.zip'
    with zipfile.ZipFile(bug_report, 'w') as archive:
        archive.writestr('config/roommap.json', '{}')
    with pytest.raises(ValueError, match=r'recording/\*\.lhraw'):
        replay.intake(bug_report, scratch=tmp_path)


def test_intake_recording_missing_room(replay, tmp_path):
    recording = tmp_path / 'session.lhraw'
    recording.write_bytes(capture())
    with pytest.raises(ValueError, match=r'roommap\.json.*beside.*no usable saved room map.*bug-report zip'):
        replay.intake(recording)


def test_fallback_uses_saved_room(replay, tmp_path):
    recording = tmp_path / 'rec' / 'session.lhraw'
    recording.parent.mkdir()
    recording.write_bytes(capture())
    saved = tmp_path / 'real-roaming' / 'lh' / 'roommap.json'
    saved.parent.mkdir(parents=True)
    saved.write_text('{}')
    inputs = replay.intake(recording)
    assert inputs.room == saved.resolve()
    assert inputs.room_note == replay.SAVED_ROOM_NOTE


@pytest.mark.parametrize('link', ['lh', 'roommap.json'])
def test_saved_room_fallback_rejects_links(replay, tmp_path, link):
    recording = tmp_path / 'session.lhraw'
    recording.write_bytes(capture())
    other_room = tmp_path / 'other' / 'roommap.json'
    other_room.parent.mkdir()
    other_room.write_text('{}', encoding='utf-8')
    lh = tmp_path / 'real-roaming' / 'lh'
    lh.parent.mkdir()
    if link == 'lh':
        if os.name == 'nt':
            import _winapi

            _winapi.CreateJunction(str(other_room.parent), str(lh))
        else:
            lh.symlink_to(other_room.parent, target_is_directory=True)
    else:
        lh.mkdir()
        try:
            (lh / 'roommap.json').symlink_to(other_room)
        except OSError as error:
            if getattr(error, 'winerror', None) in (5, 1314):
                pytest.skip(f'File symlinks are unavailable: {error.strerror}')
            raise

    assert (lh / 'roommap.json').is_file()
    with pytest.raises(ValueError, match=r'roommap\.json.*beside.*no usable saved room map.*bug-report zip'):
        replay.intake(recording)


def test_room_beside_recording_wins_over_saved_room(replay, tmp_path):
    recording = tmp_path / 'rec' / 'session.lhraw'
    recording.parent.mkdir()
    recording.write_bytes(capture())
    beside = recording.with_name('roommap.json')
    beside.write_text('{}')
    saved = tmp_path / 'real-roaming' / 'lh' / 'roommap.json'
    saved.parent.mkdir(parents=True)
    saved.write_text('{}')

    inputs = replay.intake(recording)
    assert inputs.room == beside.resolve()
    assert inputs.room_note is None


def test_intake_zip_extracts_only_known_members(replay, tmp_path):
    bug_report = tmp_path / 'report.zip'
    with zipfile.ZipFile(bug_report, 'w') as archive:
        archive.writestr('recording/first.lhraw', capture())
        archive.writestr('config/roommap.json', '{}')
        archive.writestr('steamvr/vrserver.txt', 'synthetic log')
        archive.writestr('../outside.txt', 'ignore this member')
    inputs = replay.intake(bug_report, scratch=tmp_path / 'intake')
    assert inputs.recording.read_bytes() == capture()
    assert inputs.room.read_text() == '{}'
    assert inputs.driver_log.read_text() == 'synthetic log'
    assert not list(tmp_path.rglob('outside.txt'))


@pytest.mark.parametrize('failure', ['create', 'write', 'read'])
def test_intake_zip_distinguishes_scratch_errors(replay, tmp_path, monkeypatch, failure):
    report = tmp_path / 'private.zip'
    with zipfile.ZipFile(report, 'w') as archive:
        archive.writestr('recording/session.lhraw', capture())
        archive.writestr('config/roommap.json', '{}')

    def full(*args, **kwargs):
        raise OSError(errno.ENOSPC, 'No space left', str(tmp_path))

    if failure == 'create':
        monkeypatch.setattr(replay, '_new_scratch', full)
    elif failure == 'write':
        original = Path.open

        def open_file(path, mode='r', *args, **kwargs):
            stream = original(path, mode, *args, **kwargs)
            if mode == 'xb':
                stream.write = full
            return stream

        monkeypatch.setattr(Path, 'open', open_file)
    else:
        def fail_read(*args):
            raise OSError(errno.EIO, 'Read error', str(report))

        monkeypatch.setattr(zipfile.ZipExtFile, 'read', fail_read)
    with pytest.raises(ValueError) as error:
        replay.intake(report, scratch=tmp_path)
    if failure == 'read':
        assert str(error.value) == 'Could not read the bug-report zip. Export it again and retry.'
    else:
        assert str(error.value) == 'Could not write the extracted files to the scratch folder (is the disk full?).'


MISSING_LHTOOL = ('lhtool.exe was not found. The openhouse installer may not include it. '
                  r'Extract a matching or newer Windows release ZIP and select apps\lhtool.exe '
                  'with --lhtool or use Advanced > Replay settings > Choose replay tool... '
                  'https://github.com/YusufOzmen01/openhouse/releases')


def test_find_lhtool_hides_searched_paths(replay, tmp_path, monkeypatch, capsys):
    local = tmp_path / 'real-local'
    monkeypatch.setenv('PATH', str(tmp_path / 'path-bin'))
    monkeypatch.setenv('ProgramFiles', str(tmp_path / 'programs'))
    monkeypatch.setenv('ProgramFiles(x86)', str(tmp_path / 'programs-x86'))
    monkeypatch.delenv('OPENHOUSE_HOME', raising=False)
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path))
    monkeypatch.chdir(tmp_path)
    (tmp_path / 'lhtool.exe').touch()
    with pytest.raises(FileNotFoundError) as failure:
        replay.find_lhtool()
    installed = local / 'openhouse' / 'package' / 'apps' / 'lhtool.exe'
    on_path = tmp_path / 'path-bin' / 'lhtool.exe'
    downloads = tmp_path / 'Downloads'
    assert str(failure.value) == MISSING_LHTOOL
    assert str(tmp_path) not in capsys.readouterr().err
    for stamp, name in ((1000, 'openhouse-older'), (2000, 'openhouse-newer'), (3000, 'unrelated')):
        release = downloads / name
        candidate = release / 'apps' / 'lhtool.exe'
        candidate.parent.mkdir(parents=True)
        candidate.touch()
        os.utime(release, (stamp, stamp))
    newest = downloads / 'openhouse-newer' / 'apps' / 'lhtool.exe'
    assert replay.find_lhtool(None) == newest
    assert str(newest) in capsys.readouterr().err
    on_path.parent.mkdir()
    on_path.touch()
    assert replay.find_lhtool(None) == on_path
    installed.parent.mkdir(parents=True)
    installed.touch()
    assert replay.find_lhtool(None) == installed


def test_find_lhtool_nested_extract_folder(replay, tmp_path, monkeypatch):
    for name in ('PATH', 'LOCALAPPDATA', 'ProgramFiles', 'ProgramFiles(x86)', 'OPENHOUSE_HOME'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path))
    downloads = tmp_path / 'Downloads'
    release = downloads / 'openhouse-release-copy'
    nested = release / 'a-extract' / 'apps' / 'lhtool.exe'
    newer = release / 'z-extract' / 'apps' / 'lhtool.exe'
    older = downloads / 'openhouse-older' / 'apps' / 'lhtool.exe'
    external = tmp_path / 'elsewhere' / 'apps' / 'lhtool.exe'
    for tool in (nested, older, external):
        tool.parent.mkdir(parents=True)
        tool.touch()
    linked = release / 'linked-extract'
    if os.name == 'nt':
        import _winapi

        _winapi.CreateJunction(str(external.parent.parent), str(linked))
    else:
        linked.symlink_to(external.parent.parent, target_is_directory=True)

    iterdir = Path.iterdir
    extracts = [linked, nested.parent.parent]
    monkeypatch.setattr(Path, 'iterdir', lambda folder: iter(extracts) if folder == release else iterdir(folder))
    os.utime(older.parent.parent, (1000, 1000))
    os.utime(release, (2000, 2000))

    assert replay.find_lhtool() == nested.resolve()

    newer.parent.mkdir(parents=True)
    newer.touch()
    extracts.append(newer.parent.parent)
    os.utime(nested.parent.parent, (1000, 1000))
    os.utime(newer.parent.parent, (2000, 2000))
    assert replay.find_lhtool() == newer.resolve()

    os.utime(nested.parent.parent, (2000, 2000))
    assert replay.find_lhtool() == newer.resolve()

    direct = release / 'apps' / 'lhtool.exe'
    direct.parent.mkdir()
    direct.touch()
    assert replay.find_lhtool() == direct.resolve()


def test_find_lhtool_requires_explicit_file(replay, tmp_path, monkeypatch):
    monkeypatch.delenv('OPENHOUSE_HOME', raising=False)
    installed = tmp_path / 'real-local' / 'openhouse' / 'package' / 'apps' / 'lhtool.exe'
    installed.parent.mkdir(parents=True)
    installed.touch()
    assert replay.find_lhtool() == installed

    explicit = tmp_path / 'missing.exe'
    with pytest.raises(FileNotFoundError) as failure:
        replay.find_lhtool(explicit)
    assert str(failure.value) == MISSING_LHTOOL
    explicit.touch()
    assert replay.find_lhtool(explicit) == explicit


@pytest.fixture
def session(replay, tmp_path, monkeypatch):
    monkeypatch.setattr(replay, '_vrserver_running', lambda: False)
    source = tmp_path / 'source'
    source.mkdir()
    recording = source / 'session.lhraw'
    recording.write_bytes(capture())
    (source / 'roommap.json').write_text('{}', encoding='utf-8')

    real_room = tmp_path / 'real-roaming' / 'lh' / 'roommap.json'
    real_room.parent.mkdir(parents=True)
    real_room.write_text('{}', encoding='utf-8')
    return replay.intake(recording), real_room


def fake_lhtool(tmp_path, change_room=None):
    fake = tmp_path / 'fake_lhtool.py'
    fake.write_text('''\
import json
import os
from pathlib import Path
import sys

args = sys.argv[1:]
for name in ('APPDATA', 'LOCALAPPDATA', 'TEMP', 'TMP', 'LH_STEAM_ROOT', 'LH_STEAM_CONFIG_DIR'):
    assert Path(os.environ[name]).is_relative_to(Path.cwd()), name
assert os.environ['LH_NO_STOCK_HMD'] == '1'
assert os.environ['LH_NO_BASESTATION_POWER'] == '1'
assert os.environ['LH_TELEMETRY_PORT'] == '0'
assert 'LH_HITLOG' not in os.environ
if args == ['capabilities']:
    print(json.dumps({'capabilities': ['replay', 'hitlog']}))
    sys.exit(0)
assert args[:2] == ['session', 'capture.lhraw'] and Path(args[1]).read_bytes().startswith(b'LHRAW001')
assert args[args.index('--trace') + 1] == 'trace.jsonl'
assert args[args.index('--steam-db') + 1] == args[args.index('--preinit') + 1] == '-'
room = Path(args[args.index('--room') + 1])
assert room == Path('roommap.json') and room.read_text() == '{}'
room.write_text('{"updated": true}')
Path(args[args.index('--trace') + 1]).write_text('{}\\n')
print('synthetic replay')
''' + (f'\nguarded = Path({str(change_room)!r})\n'
       'timestamp = guarded.stat().st_mtime_ns\n'
       'os.utime(guarded, ns=(timestamp, timestamp + 2_000_000_000))\n' if change_room else ''), encoding='utf-8')
    return fake


@pytest.mark.parametrize('learn, end', [(None, .55), (10., .9)])
def test_progress_follows_complete_trace_rows_not_wall_time(replay, session, tmp_path, monkeypatch, learn, end):
    stages = []

    def replaying(command, directory, env, stdout, stderr, cancel, progress, priority):
        trace = directory / 'trace.jsonl'
        for i, t in enumerate([None, 101., 106., 106., 104., 110.], 1):
            if t is not None:
                trace.write_bytes(b'{"t":101}\n' + json.dumps(dict(t=t)).encode() + b'\n{"t":200')
            progress(f'Replaying recording ({i} s elapsed)', .08)
        return 0

    monkeypatch.setattr(replay, '_run_session', replaying)
    replay.run(session[0], tmp_path, lhtool=fake_lhtool(tmp_path), learn_room=learn,
               progress=lambda *stage: stages.append(stage))
    fractions = [f for _, f in stages]
    assert fractions == sorted(fractions) and max(fractions) < end
    assert fractions[:3] == [.08] * 3
    assert fractions[3:6] == pytest.approx([.08 + (end - .08) * 5 / (learn or 30)] * 3)
    assert fractions[-1] > fractions[3]
    assert all('left' not in label and 'remaining' not in label for label, _ in stages)


def test_guard_aborts_on_room_change(replay, session, tmp_path):
    inputs, real_room = session
    scratch = tmp_path / 'scratch'
    with pytest.raises(replay.RoomChanged, match=r'changed during the replay: stop and check'):
        replay.run(inputs, scratch, lhtool=fake_lhtool(tmp_path, real_room))
    assert not list(scratch.rglob('*.html'))


@pytest.mark.parametrize('linked', [False, True])
def test_video_saved_room_still_guards_live_changes(replay, session, tmp_path, linked):
    from walkthrough import video

    inputs, real_room = session
    source = tmp_path / 'standalone.lhraw'
    source.write_bytes(inputs.recording.read_bytes())
    if linked:
        source.with_name('roommap.json').hardlink_to(real_room)
    with video.scratch_folder(tmp_path / 'out', False) as scratch:
        saved = replay.intake(source, scratch=scratch)
        assert saved.room.samefile(real_room) and bool(saved.room_note) != linked
        with pytest.raises(replay.RoomChanged, match='changed during the replay'):
            replay.run(saved, scratch, lhtool=fake_lhtool(tmp_path, real_room), video_window=(1., 20.))


@pytest.mark.parametrize('mode', ['run', 'split', 'overlay'])
@pytest.mark.parametrize(('before', 'at_copy', 'warn'), [(10, 30, True), (30, 10, False)])
def test_saved_room_time_is_sampled_after_copy(replay, session, tmp_path, monkeypatch, capsys,
                                              mode, before, at_copy, warn):
    inputs, saved = session
    recording = tmp_path / 'standalone.lhraw'
    recording.write_bytes(inputs.recording.read_bytes())
    os.utime(recording, (20, 20))
    os.utime(saved, (before, before))
    selected = replay.intake(recording)
    assert selected.room == saved and selected.room_note
    window = None if mode == 'run' else (1., 20.)
    digest = hashlib.sha256() if mode == 'overlay' else None
    owner, method = (replay, '_copy') if mode == 'overlay' else (replay.shutil, 'copyfile')
    copy = getattr(owner, method)

    def update_on_room_copy(source, target, *args):
        if mode == 'overlay' or source == saved:
            os.utime(saved, (at_copy, at_copy))
        return copy(source, target, *args)

    monkeypatch.setattr(owner, method, update_on_room_copy)
    replay.run(selected, tmp_path / 'scratch', lhtool=fake_lhtool(tmp_path), video_window=window,
               room_digest=digest)
    assert saved.stat().st_mtime == at_copy
    output = capsys.readouterr()
    assert output.err.splitlines() == ([replay.NEWER_ROOM_WARNING] if warn else [])
    assert (replay.SAVED_ROOM_NOTE in output.out) == (not warn and mode != 'run')


@pytest.mark.parametrize('window', [None, (1., 20.)])
def test_saved_room_removed_after_copy(replay, session, tmp_path, monkeypatch, capsys, window):
    inputs, saved = session
    recording = tmp_path / 'standalone.lhraw'
    recording.write_bytes(inputs.recording.read_bytes())
    os.utime(recording, (20, 20))
    copy = replay.shutil.copyfile

    def remove_after_copy(source, target):
        copy(source, target)
        if source == saved:
            saved.unlink()

    monkeypatch.setattr(replay.shutil, 'copyfile', remove_after_copy)
    result = replay.run(replay.intake(recording), tmp_path / 'scratch', lhtool=fake_lhtool(tmp_path),
                        video_window=window)
    assert not saved.exists() and result.stdout.read_text() == 'synthetic replay\n'
    output = capsys.readouterr()
    assert output.err == output.out == ''


def test_room_guard_starts_after_copy(replay, session, tmp_path, monkeypatch):
    inputs, real_room = session
    source = tmp_path / 'standalone.lhraw'
    source.write_bytes(inputs.recording.read_bytes())
    try:
        source.with_name('roommap.json').symlink_to(real_room)
    except OSError as error:
        if getattr(error, 'winerror', None) in (5, 1314):
            pytest.skip(f'File symlinks are unavailable: {error.strerror}')
        raise
    saved = replay.intake(source)
    assert saved.room_note is None and replay.is_saved_room(saved.room)
    prepare = replay._offline_env

    def edit_before_launch(directory, *scales):
        assert (directory / 'roommap.json').read_bytes() == b'{}'
        real_room.write_bytes(b'changed before replay')
        return prepare(directory, *scales)

    monkeypatch.setattr(replay, '_offline_env', edit_before_launch)
    result = replay.run(saved, tmp_path / 'scratch', lhtool=fake_lhtool(tmp_path), video_window=(1., 20.))
    assert json.loads(result.roommap.read_bytes()) == {'updated': True}
    assert real_room.read_bytes() == b'changed before replay'


def test_replay_outputs_and_capabilities(replay, session, tmp_path, monkeypatch):
    inputs, real_room = session
    monkeypatch.setenv('LH_HITLOG', 'ignored')
    fake = fake_lhtool(tmp_path)
    result = replay.run(inputs, tmp_path / 'scratch', lhtool=fake)
    assert result.trace.read_text() == '{}\n'
    assert json.loads(result.roommap.read_text()) == {'updated': True}
    assert result.stdout.read_text() == 'synthetic replay\n'
    assert inputs.room.read_text() == real_room.read_text() == '{}'
    assert replay.capabilities(fake) == {'replay', 'hitlog'}


def test_unicode_replay_paths(replay, tmp_path, monkeypatch):
    monkeypatch.setattr(replay, '_vrserver_running', lambda: False)
    folder = tmp_path / 'Jos\u00e9 \u96ea $ take'
    folder.mkdir()
    source = folder / '\u96ea & dance.lhraw'
    source.write_bytes(capture())
    (folder / 'roommap.json').write_text('{}')
    result = replay.run(replay.intake(source), folder, lhtool=fake_lhtool(folder))
    assert result.trace.parent.parent == folder
    assert result.trace.read_text() == '{}\n'
    assert source.read_bytes() == capture()


CAPTURE_MESSAGE = ('lhtool could not open the recording. This lhtool may be older than the recording. '
                   'Update openhouse, or pass --lhtool with a newer lhtool.exe.')
OTHER_MESSAGE = ('lhtool stopped with an error (exit {}). '
                 'Check the recording, room map and openhouse version.')


def test_failure_reports_fixed_diagnostic(replay, session, tmp_path):
    tool = tmp_path / 'failure.py'
    tool.write_text("import sys\nprint('starting', file=sys.stderr)\nsys.exit('Cannot read room')\n")
    with pytest.raises(replay.LHToolError) as failure:
        replay.run(session[0], tmp_path, lhtool=tool)
    assert str(failure.value) == OTHER_MESSAGE.format(1) + f' Used lhtool (version unknown) at {tool}.'


@pytest.mark.parametrize('channel', ['stderr', 'event'])
@pytest.mark.parametrize('keep', [False, True])
@pytest.mark.parametrize(('line', 'code', 'trace', 'expected'), [
    ('cannot OPEN file for CAPTURE', 7, b'partial', CAPTURE_MESSAGE),
    ('Cannot read the capture', 0, None, CAPTURE_MESSAGE),
    ('cannot read room', 0, b'', OTHER_MESSAGE.format(0)),
    ('failed to read capture', 2, None, OTHER_MESSAGE.format(2)),
])
def test_replay_failure_never_echoes_tool_text(replay, session, tmp_path, monkeypatch,
                                               channel, keep, line, code, trace, expected):
    private = r'D:\Captures\Smith, Alice\take.lhraw tracker_LHR-12345678 my take.lhraw'
    earlier = 'starting' if expected == CAPTURE_MESSAGE else 'cannot open capture'
    diagnostic = 'progress ' + 'x' * 300 + '\r' + line + ' ' + private + '\r \n'

    def fake(command, directory, env, stdout, stderr, cancel, progress, replay_priority):
        stderr.write_bytes((diagnostic if channel == 'stderr' else ' \r\n').encode())
        event = diagnostic if channel == 'event' else 'cannot read room'
        stdout.write_bytes(json.dumps(dict(level='ERR', event=earlier)).encode() + b'\rprogress\r'
                           + json.dumps(dict(level='ERR', event=event)).encode()
                           + b'\n{"level":"INFO","event":"done"}\nnull\n{')
        if trace is not None:
            (directory / 'trace.jsonl').write_bytes(trace)
        return code

    monkeypatch.setattr(replay, '_run_session', fake)
    tool = fake_lhtool(tmp_path)
    with pytest.raises(replay.LHToolError) as error:
        replay.run(session[0], tmp_path, lhtool=tool, keep_scratch=keep)
    assert ('Cannot open capture' in error.value.recovery) == (expected == CAPTURE_MESSAGE)
    assert replay.TOOL_HELP in error.value.recovery
    assert str(tmp_path) not in error.value.recovery and private not in error.value.recovery
    expected += f' Used lhtool (version unknown) at {tool}.'
    if keep:
        log, = tmp_path.glob('replay-*/stderr.txt')
        expected += f' Its log is in {log} and stdout.jsonl if you used --keep-scratch.'
    assert str(error.value) == expected


@pytest.mark.parametrize(('stderr', 'event'), [
    ('cannot open capture\rlast stderr\n', None),
    ('cannot open\rcapture', None),
    ('', 'cannot read capture\rroom error'),
    ('', None),
])
def test_replay_uses_only_last_nonblank_line_or_last_error(replay, tmp_path, stderr, event):
    err, log = tmp_path / 'stderr.txt', tmp_path / 'stdout.jsonl'
    err.write_bytes(stderr.encode())
    log.write_bytes(b'not JSON\n\xff\n{"level":"WARN","event":"cannot read capture"}\n')
    if event is not None:
        with log.open('ab') as stream:
            stream.write(json.dumps(dict(level='ERR', event=event)).encode())
    assert replay._failure_message(err, log, 3, False) == OTHER_MESSAGE.format(3)



@pytest.mark.parametrize(('event', 'expected'), [
    ('cannot open capture', CAPTURE_MESSAGE),
    ('cannot open room map, capture replay aborted', OTHER_MESSAGE.format(3)),
    (r'cannot open D:\Captures\take.lhraw', OTHER_MESSAGE.format(3)),
    (r'cannot open capture\roommap.json', OTHER_MESSAGE.format(3)),
    (r'cannot open D:\Replay\cannot read capture\roommap.json', OTHER_MESSAGE.format(3)),
    ('Cannot read the capture.', CAPTURE_MESSAGE),
])
def test_replay_reads_stdout_error_when_stderr_has_routine_line(replay, tmp_path, event, expected):
    err, log = tmp_path / 'stderr.txt', tmp_path / 'stdout.jsonl'
    err.write_bytes(b'starting replay\n')
    log.write_bytes(json.dumps(dict(level='ERR', event=event)).encode() + b'\n')
    assert replay._failure_message(err, log, 3, False) == expected

def test_steamvr_blocks_replay(replay, session, tmp_path, monkeypatch):
    inputs, _ = session
    scratch = tmp_path / 'scratch'
    monkeypatch.setattr(replay, '_vrserver_running', lambda: True)
    with pytest.raises(replay.SteamVRRunning, match='vrserver.exe'):
        replay.run(inputs, scratch, lhtool=fake_lhtool(tmp_path))
    assert not scratch.exists()


def test_replay_rejects_live_scratch(replay, session, tmp_path):
    inputs, real_room = session
    scratch = real_room.parent / 'unsafe-scratch'
    with pytest.raises(ValueError, match='outside the live openhouse and SteamVR data folders'):
        replay.run(inputs, scratch, lhtool=fake_lhtool(tmp_path))
    assert not scratch.exists()


def test_free_space(replay, session, tmp_path, monkeypatch):
    seconds = 3.7 * 3600
    expected = 2.2e9 * 3.7
    assert replay.estimate_scratch_bytes(seconds) == pytest.approx(expected)
    inputs, _ = session
    inputs.recording.write_bytes(capture(seconds))
    remaining = disk_usage(tmp_path)._replace(free=6_650_000_000)
    monkeypatch.setattr(replay.shutil, 'disk_usage', lambda _: remaining)
    scratch = tmp_path / 'scratch'
    with pytest.raises(replay.InsufficientSpace, match=r'8\.14 GB.*6\.65 GB'):
        replay.run(inputs, scratch, lhtool=fake_lhtool(tmp_path))
    assert not list(scratch.rglob('trace.jsonl'))


def test_capabilities_leaves_no_folder_behind(replay, tmp_path):
    fake = fake_lhtool(tmp_path)
    scratch = tmp_path / 'capability-scratch'
    assert replay.capabilities(fake, scratch=scratch) == {'replay', 'hitlog'}
    assert not list(scratch.iterdir())


@pytest.mark.skipif(os.name != 'nt', reason='Windows power throttling')
def test_full_speed_reaches_windows(replay):
    class State(ctypes.Structure):
        _fields_ = [('Version', ctypes.c_ulong), ('ControlMask', ctypes.c_ulong), ('StateMask', ctypes.c_ulong)]

    query = ctypes.WinDLL('kernel32').GetProcessInformation
    query.argtypes = ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong
    with subprocess.Popen([sys.executable, '-c', 'input()'], stdin=subprocess.PIPE,
                          creationflags=replay.NO_WINDOW) as child:
        if not replay.full_speed(child._handle):
            pytest.skip('this Windows has no power throttling setting')
        state = State(1)
        if query(int(child._handle), 4, ctypes.byref(state), ctypes.sizeof(state)):
            assert (state.ControlMask, state.StateMask) == (1, 0)
            assert replay.full_speed(child._handle, on=False)
            query(int(child._handle), 4, ctypes.byref(state), ctypes.sizeof(state))
            assert (state.ControlMask, state.StateMask) == (0, 0)
    # A process that is gone, or an older Windows, is not an error.
    assert replay.full_speed(0x7ffffff0) is False
