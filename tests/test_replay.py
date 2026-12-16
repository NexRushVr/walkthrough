import json
import os
from pathlib import Path
from shutil import disk_usage
import struct
import zipfile

import pytest


@pytest.fixture
def replay(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from walkthrough import replay

    monkeypatch.setenv('APPDATA', str(tmp_path / 'real-roaming'))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'real-local'))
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


def test_find_lhtool_reports_searched_paths(replay, tmp_path, monkeypatch, capsys):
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
    for item in (installed, on_path.parent, downloads / 'openhouse*' / 'apps' / 'lhtool.exe',
                 downloads / 'openhouse*' / '*' / 'apps' / 'lhtool.exe'):
        assert str(item) in str(failure.value)
    assert ("openhouse's installer does not keep lhtool.exe; it is in the release zip (apps\\lhtool.exe). "
            "Unzip it and pass --lhtool PATH.") in str(failure.value)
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
    release = downloads / 'openhouse-windows-x64v2'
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
    assert str(explicit) in str(failure.value)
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


def test_guard_aborts_on_room_change(replay, session, tmp_path):
    inputs, real_room = session
    scratch = tmp_path / 'scratch'
    with pytest.raises(replay.RoomChanged, match=r'changed during the replay: stop and check'):
        replay.run(inputs, scratch, lhtool=fake_lhtool(tmp_path, real_room))
    assert not list(scratch.rglob('*.html'))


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


def test_failure_reports_short_diagnostic(replay, session, tmp_path):
    tool = tmp_path / 'failure.py'
    tool.write_text("import sys\nprint('starting', file=sys.stderr)\nsys.exit('Cannot read room')\n")
    with pytest.raises(RuntimeError) as failure:
        replay.run(session[0], tmp_path, lhtool=tool)
    assert str(failure.value) == 'lhtool exited with 1: Cannot read room'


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
