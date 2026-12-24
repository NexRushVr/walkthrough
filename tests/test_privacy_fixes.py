"""Privacy gaps found in the beta 11 audit: the details log, trimmed zips and the session ID of a shared copy."""

import os
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest


@pytest.fixture
def log(tmp_path, monkeypatch):
    """The details log in a temporary profile. -> read()"""
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))
    (tmp_path / 'local').mkdir()
    from walkthrough.app import safety

    return lambda: (safety.folder() / 'details.log').read_text(encoding='utf-8')


def failing(message, error=ValueError):
    try:
        try:
            raise OSError(message)
        except OSError as first:
            raise error(message) from first
    except error as caught:
        return caught


# The details log never stores the Windows user name through a path.

def test_details_log_replaces_the_home_program_and_python_folders(log, tmp_path, monkeypatch):
    from walkthrough.app import safety

    home = tmp_path / 'Users' / 'Some Person'
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: home))
    inside = home / 'Documents' / 'take one' / 'reflections.json'
    doubled = str(inside).replace('\\', '\\\\')
    stdlib = Path(os.__file__)
    message = (f'{inside}: bad value | {doubled} | {str(inside).replace(os.sep, "/")} | {str(inside).upper()} | '
               f'{stdlib} | C:\\Users\\other.name\\Desktop\\x.json | /home/third/x | tracker LHR-ABCDEF01 at LHB-12345678')
    assert safety.record('test', failing(message))
    text = log()
    assert 'Some Person' not in text and 'SOME PERSON' not in text and str(tmp_path) not in text
    assert 'other.name' not in text and 'third' not in text
    assert text.count('<home>') >= 8 and '<home>\\Documents\\take one\\reflections.json: bad value' in text
    # The program's own frames and the standard library keep their relative place and line.
    assert f'File "<walkthrough>{os.sep}tests{os.sep}test_privacy_fixes.py", line ' in text
    assert f'<python>{os.sep}' in text and str(stdlib.parent) not in text
    assert str(Path(sys.prefix)) not in text and str(Path(__file__).resolve().parents[1]) not in text
    # Type and message stay, so the entry is still useful. With IDs shown that includes a serial, as in the report.
    assert 'ValueError: ' in text and 'OSError: ' in text and 'bad value' in text
    assert 'tracker LHR-ABCDEF01 at LHB-12345678' in text


@pytest.mark.parametrize('text, cleaned', [
    # Python writes a letter that the code page lacks as an escape, for example on the overlay's error pipe.
    (r'File "C:\Users\Zo\u0142a Quill\app\boot.py", line 1', r'File "C:\Users\<user>\app\boot.py", line 1'),
    (r'C:\\Users\\Zo\xebla \u0141\\app\\boot.py', r'C:\\Users\\<user>\\app\\boot.py'),
    (r'C:\Users\Zo\U0001d41a Quill\x', r'C:\Users\<user>\x'),
    ("[Errno 2] No such file: 'C:\\Users\\Zo\\u0142a Quill'", "[Errno 2] No such file: 'C:\\Users\\<user>"),
    ('/home/zo\\u0142a quill/x', '/home/<user>/x'),
])
def test_details_log_replaces_a_user_name_with_escaped_letters(log, text, cleaned):
    from walkthrough.app import safety

    assert safety.record('test', failing(text))
    entry = log()
    assert 'Quill' not in entry and 'quill' not in entry and 'u0141' not in entry and cleaned in entry


def test_details_log_replaces_an_escaped_user_name_from_another_program(log, tmp_path):
    """The overlay's way: a program of its own writes its error to a pipe, and the app records the text."""
    import subprocess
    from walkthrough import replay
    from walkthrough.app import safety

    script = tmp_path / 'Users' / 'Zo\u0142a Quill' / 'app' / 'boot.py'
    script.parent.mkdir(parents=True)
    script.write_text('raise ValueError("x")\n', encoding='utf-8')
    env = dict(os.environ, PYTHONIOENCODING='cp1252')
    child = subprocess.run([sys.executable, '-B', str(script)], stderr=subprocess.PIPE, env=env,
                           creationflags=replay.NO_WINDOW)
    text = child.stderr.decode('utf-8', 'replace')
    assert '\\u0142a Quill' in text
    assert safety.record('overlay child stderr', RuntimeError(text))
    assert 'Quill' not in log() and '<user>' in log() and 'ValueError: x' in log()


def test_details_log_does_not_take_a_longer_user_name_for_the_home_folder(log, monkeypatch):
    from walkthrough.app import safety

    home = 'C:\\Users\\zo'
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: Path(home)))
    monkeypatch.setenv('USERPROFILE', home)
    assert safety.record('test', failing(
        f"{home} bert\\one | {home}'bert\\one | {home}, bert\\two | {home}\\three | '{home}' | \"{home}\" | {home}: four | {home}"))
    message = next(line for line in log().splitlines() if line.startswith('ValueError: '))
    assert message == ('ValueError: C:\\Users\\<user>\\one | C:\\Users\\<user>\\one | C:\\Users\\<user>\\two | <home>\\three | '
                       "'<home>' | \"<home>\" | <home>: four | <home>")


def test_details_log_still_replaces_a_home_folder_outside_users_before_a_space(log, monkeypatch):
    from walkthrough.app import safety

    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: Path('D:/Profiles/quill')))
    monkeypatch.setenv('USERPROFILE', 'D:\\Profiles\\quill')
    assert safety.record('test', failing('D:\\Profiles\\quill is missing'))
    assert 'quill' not in log() and '<home> is missing' in log()


def test_details_log_time_is_utc_without_an_offset(log):
    import re
    from walkthrough.app import safety

    assert safety.record('test', failing('x'))
    assert re.match(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ Walkthrough \S+ \| test \| ValueError\n', log())


def test_details_log_does_not_go_on_in_the_files_of_an_older_version(log):
    """Beta 11 kept user names, serials and local times in errors.log. New entries must not share a file with them."""
    from walkthrough.app import safety

    old = '2026-01-02T10:00:00+01:00 Walkthrough 0.2.0b11 | replay | ValueError\nC:\\Users\\Zo Quill\\x LHR-ABCDEF01\n\n'
    names = ('errors.log', 'errors.log.1', 'errors.log.2', 'errors-fatal.log')
    for name in names:
        (safety.folder() / name).write_text(old, encoding='utf-8')
    assert safety.record('test', failing('new entry'))
    assert safety._lock.acquire(timeout=1)
    try:
        assert safety.record('test', failing('new fatal entry'), fatal=True)
    finally:
        safety._lock.release()
    fatal = (safety.folder() / 'details-fatal.log').read_text(encoding='utf-8')
    assert 'new entry' in log() and 'new fatal entry' in fatal and 'Quill' not in log() + fatal
    # The old files belong to the user: they stay as they are.
    assert all((safety.folder() / name).read_text(encoding='utf-8') == old for name in names)


# With IDs hidden the log keeps the error type and the code location, never the message.

def test_hidden_details_log_keeps_no_message(log, tmp_path):
    from walkthrough.app import safety

    private = r'D:\Captures\Smith, Alice\take.lhraw tracker_LHR-ABCDEF01 my take'
    assert safety.record('replay', failing(private), hidden=True)
    text = log()
    assert 'Smith' not in text and 'Captures' not in text and 'LHR-ABCDEF01' not in text and 'my take' not in text
    assert 'builtins.ValueError' in text and 'builtins.OSError' in text
    assert f'File "<walkthrough>{os.sep}tests{os.sep}test_privacy_fixes.py", line ' in text and 'in failing' in text
    assert 'raise error(message) from first' in text
    # A failure without a traceback names where it was reported from, the same way.
    assert safety.record('overlay', RuntimeError(private), hidden=True)
    text = log()
    assert 'Smith' not in text and text.count('builtins.RuntimeError') == 1 and 'Reported from:' in text


@pytest.mark.parametrize('inside_home', [False, True])
def test_hidden_details_log_names_no_folder_outside_the_program(log, tmp_path, monkeypatch, inside_home):
    from walkthrough.app import safety

    if inside_home:
        monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path))
    script = tmp_path / 'Smith, Alice' / 'plugin.py'
    script.parent.mkdir()
    script.write_text('def run():\n    raise RuntimeError("x")\n', encoding='utf-8')
    scope = {}
    exec(compile(script.read_text(encoding='utf-8'), str(script), 'exec'), scope)
    try:
        scope['run']()
    except RuntimeError as error:
        assert safety.record('test', error, hidden=True)
    text = log()
    assert 'Smith' not in text and str(tmp_path) not in text and 'File "<other>/plugin.py", line 2, in run' in text


@pytest.mark.parametrize('hidden', [False, True])
def test_details_log_follows_the_hide_switch_of_the_running_app(log, hidden):
    from walkthrough.app import safety

    hooks = safety.Hooks()
    hooks.app = SimpleNamespace(anonymize=hidden)
    with hooks.installed():
        assert safety.failure('demo', failing('zq-private-words')) == safety.MESSAGES['demo']
    assert ('zq-private-words' in log()) is not hidden
    # Outside a running app nothing is hidden by a switch that is not there.
    assert safety.record('test', failing('later-words'))
    assert 'later-words' in log()


@pytest.mark.parametrize('hidden', [False, True])
def test_the_overlay_follows_the_hide_switch_in_its_own_entries(log, monkeypatch, hidden):
    """The overlay is a program of its own. Run it with what the app hands over, and with an error in it."""
    import subprocess
    from walkthrough import cli
    from walkthrough.app import live, safety
    from walkthrough.live import server

    started = {}

    def launch(command, env, **kwargs):
        started.update(env)
        raise OSError('not started here')

    monkeypatch.setattr(subprocess, 'Popen', launch)
    monkeypatch.setenv('WALKTHROUGH_HIDE_IDS', '0' if hidden else '1')  # the app's own switch decides
    hooks = safety.Hooks()
    hooks.app = SimpleNamespace(anonymize=hidden)
    with hooks.installed():
        live.Overlay().start(demo=True)
    (safety.folder() / safety.LOG).unlink()

    message = 'zq-private-words LHR-ABCDEF01'  # not in the raise line, which an entry may quote

    def broken(*args, **kwargs):
        raise RuntimeError(message)

    # The child has no hooks: it knows the switch only from what the app gave it.
    monkeypatch.setattr(cli, 'lower_priority', lambda: None)
    monkeypatch.setattr(server, 'run', broken)
    monkeypatch.setattr(os, 'environ', started)
    assert cli.main(['live', '--app-child', '--demo']) == 1
    text = log()
    assert '| overlay child | RuntimeError' in text
    assert ('zq-private-words' in text) is not hidden and ('LHR-ABCDEF01' in text) is not hidden


def test_details_log_falls_back_to_the_type_when_cleaning_fails(log, monkeypatch):
    from walkthrough.app import safety

    def broken(*_):
        raise RuntimeError('scrub failed')

    monkeypatch.setattr(safety, '_clean', broken)
    assert safety.record('test', failing(r'C:\Users\zq-person\x'))
    text = log()
    assert 'zq-person' not in text and 'ValueError' in text and 'could not be cleaned' in text

# A shared copy has its own session ID, so it cannot be matched to the private report by that ID.

from test_core_fixes import command  # noqa: E402,F401  (the command-line fixture)
from fixtures import make_capture  # noqa: E402


def session_ids(folder):
    import json
    from walkthrough import report

    return {json.loads((folder / f'{stem}.json').read_bytes())['session_id'] for stem in report.DATA_STEMS}


def test_anonymized_copy_has_its_own_session_id(command, tmp_path):
    import shutil
    from walkthrough import anonymize, inventory, report

    recording, tool = make_capture.make(tmp_path / 'source')
    private, hidden, again, shared = (tmp_path / name for name in ('private', 'hidden', 'again', 'shared'))
    assert command('run', recording, '--lhtool', tool, '--out', private)[0] == 0
    for out in (hidden, again):
        assert command('run', recording, '--lhtool', tool, '--out', out, '--anonymize')[0] == 0
    (own,), (other,) = session_ids(private), session_ids(hidden)
    assert other != own and len(other) == 16 and other == report.shared_session(own)
    assert own not in ''.join(path.read_text(encoding='utf-8') for path in hidden.iterdir())
    # The same inputs still give the same shared report, and every file in it still verifies.
    assert session_ids(again) == {other}
    assert inventory.regenerable(private) and inventory.regenerable(hidden)
    # Save a shareable copy does the same, from the private report and from an already hidden one alike.
    shutil.copytree(private, shared)
    anonymize.apply(shared, {}, shared_recording='Shared session')
    assert session_ids(shared) == {other} and inventory.regenerable(shared)
    anonymize.apply(shared, {}, shared_recording='Shared session')
    assert session_ids(shared) == {other} and inventory.regenerable(shared)


def test_private_and_shared_copy_of_one_session_are_still_known_as_one(command, tmp_path):
    from walkthrough import compare, inventory, report

    recording, tool = make_capture.make(tmp_path / 'source', seconds=90.)
    private, hidden = tmp_path / 'private', tmp_path / 'hidden'
    assert command('run', recording, '--lhtool', tool, '--out', private)[0] == 0
    assert command('run', recording, '--lhtool', tool, '--out', hidden, '--anonymize')[0] == 0
    a, b = inventory.report_set(private), inventory.report_set(hidden)
    assert report.same_session(a[0], b[0]) and report.same_session(b[0], a[0]) and report.same_session(b[0], b[0])
    assert not report.same_session(a[0], dict(a[0], session_id='0' * 16))
    assert not report.same_session(dict(session_id=None), dict(session_id=None))
    result = compare.analyze(a, b, [f'A:{make_capture.HMD}=B:{next(iter(b[0]["devices"]))}'])
    assert 'Identical tracked paths. Cannot establish independent recordings.' in result['reasons']
    # A private file copied into the shared folder is still named as a mix, not as another session.
    (hidden / 'driver_log.json').write_bytes((private / 'driver_log.json').read_bytes())
    with pytest.raises(report.OldReport, match='mix an anonymized copy with a private one'):
        report.load_reports(hidden)


# A trimmed zip carries the saved rooms that hold this recording's base stations, not the other places.

def travelled_map():
    """A room map like a real one: two layouts of this room, another place, every station and Bluetooth entry."""
    here, away = (make_capture.station_number(name) for name in (make_capture.STATION, make_capture.OTHER_STATION))

    def room(name, station, height, updated):
        return {'id': name, 'source': 'lh', 'updated': updated, 'modelScale': 3, 'bases': [
            {'serial': station, 'pose': {'position': [.125, height, -.5], 'orientation': [1, 0, 0, 0]},
             'observations': 4000, 'origin': True}]}

    return {'version': 1,
            'rooms': [room('room-100001', here, 2.25, 300.), room('room-535382', away, 3.125, 400.),
                      room('room-100002', here, 2.5, 200.)],
            'baseStations': [{'serial': serial, 'calibration': [.001 * n for n in range(14)], 'resetCount': 2}
                             for serial in (here, away)],
            'bluetooth': [{'serial': here, 'name': 'LHB-HERE0001', 'id': 'AA:BB:CC:00:00:01'},
                          {'serial': away, 'name': 'LHB-AWAY0002', 'id': 'AA:BB:CC:00:00:02'}]}


def clip_members(path):
    import zipfile

    with zipfile.ZipFile(path) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


def test_trimmed_zip_leaves_out_the_rooms_of_other_places(command, tmp_path):
    import json
    from walkthrough import extract

    source = travelled_map()
    recording, tool = make_capture.make(tmp_path / 'source', seconds=90., report_step=.5, room=source,
                                        room_dependent=True)
    out = tmp_path / 'clip.zip'
    code, text, err = command('trim', recording, '--from', 30, '--to', 60, '--out', out, '--lhtool', tool,
                              '--no-cache')
    assert code == 0, err
    # The stand-in places every pose by the saved room it uses, so a clip with another room would not match.
    assert 'Replay parity PASS' in text and 'max 0.000000 m' in text
    members = clip_members(out)
    kept = json.loads(members['config/roommap.json'])
    assert kept['rooms'] == [source['rooms'][0], source['rooms'][2]]  # both layouts of this room, unchanged
    assert kept['baseStations'] == source['baseStations'] and kept['version'] == 1
    assert kept['bluetooth'] == [{'serial': source['bluetooth'][0]['serial']}]
    packed = members['config/roommap.json'].decode()
    for private in ('room-535382', '3.125', 'AA:BB:CC', 'LHB-HERE0001', 'LHB-AWAY0002'):
        assert private not in packed
    note = members['info.txt'].decode()
    assert 'Room map: 1 other saved room left out, with the Bluetooth names. The station list is whole.' in note
    # Walkthrough reads the same room, and the same choice between its layouts, from the clip as from the original.
    heard = [json.dumps({'base': make_capture.STATION, 'channel': 1})]
    whole, cut = (extract.select_room(saved, heard) for saved in (source, kept))
    assert whole[0] == cut[0] and whole[3] == cut[3] and whole[3] is not None
    # The clip replays to a report on its own.
    code, _, err = command('run', out, '--lhtool', tool, '--out', tmp_path / 'clip-report', '--no-cache')
    assert code == 0, err


def test_clip_room_keeps_a_room_the_replay_said_it_used(tmp_path):
    import json
    from walkthrough import trim

    source = travelled_map()
    room, stdout = tmp_path / 'roommap.json', tmp_path / 'stdout.jsonl'
    room.write_text(json.dumps(source), encoding='utf-8')
    here = source['rooms'][0]['bases'][0]['serial']
    lines = [{'event': 'Using room room-535382 (base ABCDEF02)', 'level': 'INFO', 'serial': '', 't': 1.},
             {'serial': make_capture.TRACKER, 'state': 'tracking', 'primaryBase': make_capture.STATION, 't': 2.}]
    stdout.write_text(''.join(json.dumps(line) + '\n' for line in lines), encoding='utf-8')
    packed, left_out = trim.clip_room(room, stdout)
    assert left_out == 0 and json.loads(packed)['rooms'] == source['rooms']  # one named by the tool, two by a station
    stdout.write_text(json.dumps({'base': here, 'channel': 'b'}) + '\n', encoding='utf-8')
    packed, left_out = trim.clip_room(room, stdout)
    assert left_out == 1 and [entry['id'] for entry in json.loads(packed)['rooms']] == ['room-100001', 'room-100002']
    # A map this reader cannot follow is copied as it is.
    room.write_text(json.dumps(dict(source, bluetooth=['odd'])), encoding='utf-8')
    assert trim.clip_room(room, stdout) == (room.read_bytes(), None)
    # So is any map when the replay's output is not there to read.
    room.write_text(json.dumps(source), encoding='utf-8')
    assert trim.clip_room(room, tmp_path / 'missing.jsonl') == (room.read_bytes(), None)


def test_trim_without_a_replay_copies_the_room_map_whole(command, tmp_path):
    source = travelled_map()
    recording, tool = make_capture.make(tmp_path / 'source', seconds=90., report_step=.5, room=source)
    out = tmp_path / 'clip.zip'
    code, _, err = command('trim', recording, '--from', 30, '--to', 60, '--out', out, '--no-validate')
    assert code == 0, err
    members = clip_members(out)
    assert members['config/roommap.json'] == recording.with_name('roommap.json').read_bytes()
    assert 'Room map copied whole.' in members['info.txt'].decode()


def test_trim_keeps_the_whole_map_when_no_saved_room_holds_a_heard_station(command, tmp_path):
    source = travelled_map()
    recording, tool = make_capture.make(tmp_path / 'source', seconds=90., report_step=.5, room=source,
                                        heard=(('LHB-0BADF00D', 1),))
    out = tmp_path / 'clip.zip'
    code, _, err = command('trim', recording, '--from', 30, '--to', 60, '--out', out, '--lhtool', tool, '--no-cache')
    assert code == 0, err
    assert clip_members(out)['config/roommap.json'] == recording.with_name('roommap.json').read_bytes()


# One table says what is inside each thing a player can send.

def test_reports_guide_says_what_is_inside_each_thing_you_can_send():
    root = Path(__file__).resolve().parents[1]
    page = (root / 'docs' / 'reports.md').read_text(encoding='utf-8')
    section = page.split('### What is inside each thing you can send')[1].split('\n## ')[0]
    rows = [line for line in section.splitlines() if line.startswith('| **')]
    assert [line.split('**')[1] for line in rows] == [
        'Report folder, IDs shown', 'Report with IDs hidden', 'Trimmed clip', 'openhouse bug-report zip',
        'Details log']
    assert all(line.count('|') == 7 for line in rows)
    # The statements that the code in this folder makes true.
    assert 'its own session ID, which differs from the private report' in section
    assert "the saved rooms that hold this recording's base stations" in section
    assert '`<home>`, `<walkthrough>` and `<python>`' in section
    # What this version cannot clean is named where people look before they send something.
    assert 'An `errors.log` from beta 11 or earlier is not cleaned: do not send it.' in section
    assert "Hidden reports from beta 11 or earlier carry the private report's session ID" in section
    assert 'Not through your user folder' in section and 'keeps its messages' not in section
    guide = (root / 'docs' / 'desktop-app.md').read_text(encoding='utf-8')
    assert 'logs\\details.log`' in guide and '`details-fatal.log`' in guide
    assert 'written by beta 11 or earlier. They are not cleaned' in guide
    trim = (root / 'docs' / 'timeline-and-trim.md').read_text(encoding='utf-8')
    assert 'copied\nunchanged' not in trim and 'Rooms saved in other places' in trim
