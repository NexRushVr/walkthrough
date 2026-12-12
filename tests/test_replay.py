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


def test_intake_zip_missing_recording(replay, tmp_path):
    bug_report = tmp_path / 'report.zip'
    with zipfile.ZipFile(bug_report, 'w') as archive:
        archive.writestr('config/roommap.json', '{}')
    with pytest.raises(ValueError, match=r'recording/\*\.lhraw'):
        replay.intake(bug_report, scratch=tmp_path)


def test_intake_recording_missing_room(replay, tmp_path):
    recording = tmp_path / 'session.lhraw'
    recording.write_bytes(capture())
    with pytest.raises(ValueError, match=r'roommap\.json.*beside.*bug-report zip'):
        replay.intake(recording)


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
    for item in (installed, on_path.parent, downloads / 'openhouse*' / 'apps' / 'lhtool.exe'):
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
assert args[0] == 'session' and Path(args[1]).parent == Path.cwd()
assert args[args.index('--steam-db') + 1] == args[args.index('--preinit') + 1] == '-'
room = Path(args[args.index('--room') + 1])
assert room.parent == Path.cwd() and room.read_text() == '{}'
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
