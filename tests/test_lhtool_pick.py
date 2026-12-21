"""Choosing and naming the replay tool. Every lhtool.exe here is an empty file that is never launched."""

import json
import os
from pathlib import Path
import zipfile

import pytest

from fixtures.make_synthetic import replay_inputs


@pytest.fixture
def replay(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from walkthrough import replay

    monkeypatch.setenv('APPDATA', str(tmp_path / 'roaming'))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))
    monkeypatch.setenv('PATH', '')
    for name in ('OPENHOUSE_HOME', 'ProgramFiles', 'ProgramFiles(x86)'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path / 'home'))
    monkeypatch.setattr(replay, '_vrserver_running', lambda: False)
    return replay


@pytest.fixture
def junctions():
    """Junctions made by a test, each pointing inside its own tmp folder. Removed as links."""
    made = []

    def make(target, link):
        if os.name == 'nt':
            import _winapi

            _winapi.CreateJunction(str(target), str(link))
        else:
            link.symlink_to(target, target_is_directory=True)
        made.append(link)
        return link

    yield make
    for link in reversed(made):
        if os.name == 'nt':
            os.rmdir(link)
        else:
            link.unlink()


def settle_tool(app):
    """Wait for the Overview's tool line, which the app works out on a worker thread."""
    from time import monotonic, sleep

    deadline = monotonic() + 20
    while app.tool_pending and monotonic() < deadline:
        app.poll()
        sleep(.01)
    assert not app.tool_pending


def tool_at(folder, build=None, version_txt=None):
    tool = folder / 'apps' / 'lhtool.exe'
    tool.parent.mkdir(parents=True, exist_ok=True)
    tool.touch()
    if build is not None:
        (folder / 'BUILD.json').write_bytes(build if isinstance(build, bytes) else json.dumps(build).encode())
    if version_txt is not None:
        (folder / 'VERSION.txt').write_bytes(version_txt if isinstance(version_txt, bytes) else version_txt.encode())
    return tool


# Release metadata

@pytest.mark.parametrize(('version', 'commit', 'expected', 'label', 'anonymous'), [
    ('1.2.3-1a2b3c4-dirty', None, ('1.2.3', '1a2b3c4', True), '1.2.3 (1a2b3c4, modified)', '1.2.3 (modified)'),
    ('9.9.9-dirty', None, ('9.9.9', None, True), '9.9.9 (modified)', '9.9.9 (modified)'),
    ('v1.2.3-1A2B3C4-DIRTY', None, ('1.2.3', '1A2B3C4', True), '1.2.3 (1A2B3C4, modified)', '1.2.3 (modified)'),
    ('1.2.3-1a2b3c4', None, ('1.2.3', '1a2b3c4', False), '1.2.3 (1a2b3c4)', '1.2.3'),
    ('1.2.3-dirty', 'deadbeef', ('1.2.3', 'deadbeef', True), '1.2.3 (deadbee, modified)', '1.2.3 (modified)'),
    ('1.2.3', 'not a hash', ('1.2.3', None, False), '1.2.3', '1.2.3'),
])
def test_build_json_versions(replay, tmp_path, version, commit, expected, label, anonymous):
    tool = tool_at(tmp_path / 'release', {'version': version, **({'source_commit': commit} if commit else {})})
    build = replay.lhtool_build(tool)
    assert (build.version, build.commit, build.dirty) == expected
    assert build.label() == label and build.label(anonymize=True) == anonymous


@pytest.mark.parametrize('build', [
    None,                                       # missing
    b'{"version": "1.2.3-1a2b3c4-dirty"',       # truncated
    b'\xff\xfe\x00binary\x00\x9c',              # binary
    b'[' * 200_000 + b']' * 200_000,            # nested deeper than the parser allows
    b' ' * 1_000_001,                           # over the size cap
    {'version': 123},                           # wrong types
    {'version': ['1.2.3']},
    {'version': {'number': '1.2.3'}},
    {'version': None, 'source_commit': 1234567},
    ['1.2.3'],
    {'version': '1.2.3-dirty-extra'},
    {'version': '1.2.3-xyz'},
    {'version': '1.2'},
])
def test_version_txt_is_the_fallback(replay, tmp_path, build):
    tool = tool_at(tmp_path / 'release', build, version_txt='\ufeff\n  \r\nv2.3.4-1a2b3c4-dirty\r\nignored 9.9.9\n')
    assert replay.lhtool_build(tool) == replay.Build('2.3.4', '1a2b3c4', True)
    (tmp_path / 'release' / 'VERSION.txt').unlink()
    assert replay.lhtool_build(tool) == replay.Build()


def test_version_txt_beside_the_tool(replay, tmp_path):
    tool = tool_at(tmp_path / 'release')
    (tool.parent / 'VERSION.txt').write_text('9.9.9-dirty\n')
    assert replay.lhtool_build(tool) == replay.Build('9.9.9', None, True)
    # BUILD.json in either folder wins over VERSION.txt.
    (tmp_path / 'release' / 'BUILD.json').write_text('{"version": "1.2.3"}')
    assert replay.lhtool_build(tool) == replay.Build('1.2.3')


@pytest.mark.parametrize('text', [
    b'x' * 5000 + b'\n1.2.3',     # over the VERSION.txt cap
    b'\xff\xfe1\x002\x00',       # binary
    b'version 1.2.3',            # not a bare version
    b'',
    b'1.2.3 9.9.9',
])
def test_unusable_version_txt(replay, tmp_path, text):
    tool = tool_at(tmp_path / 'release', version_txt=text)
    assert replay.lhtool_build(tool) == replay.Build()


def test_metadata_through_links_is_ignored(replay, tmp_path, junctions):
    tool = tool_at(tmp_path / 'release')
    elsewhere = tmp_path / 'elsewhere'
    elsewhere.mkdir()
    # A junction named like the metadata file is not a regular file and is never followed.
    junctions(elsewhere, tmp_path / 'release' / 'BUILD.json')
    junctions(elsewhere, tool.parent / 'VERSION.txt')
    assert replay.lhtool_build(tool) == replay.Build()
    (tmp_path / 'release' / 'VERSION.txt').mkdir()
    assert replay.lhtool_build(tool) == replay.Build()


def test_metadata_file_symlink_is_ignored(replay, tmp_path):
    tool = tool_at(tmp_path / 'release')
    target = tmp_path / 'target.json'
    target.write_text('{"version": "1.2.3"}')
    try:
        (tmp_path / 'release' / 'BUILD.json').symlink_to(target)
    except OSError:
        pytest.skip('file symlinks need extra rights on this system')
    assert replay.lhtool_build(tool) == replay.Build()


def test_recording_version_from_info(replay, tmp_path):
    info = tmp_path / 'info.txt'
    for text, expected in (('openhouse 1.2.3-1a2b3c4-dirty\n', replay.Build('1.2.3', '1a2b3c4', True)),
                           ('openhouse v9.9.9-dirty\n', replay.Build('9.9.9', None, True)),
                           ('openhouse 1.2.3-1a2b3c4\n', replay.Build('1.2.3', '1a2b3c4')),
                           ('no version here\n', replay.Build())):
        info.write_text(text)
        assert replay.recorded_build(info) == expected
    assert replay.recorded_build(None) == replay.Build()


# Choosing among candidates

def downloads_release(tmp_path, name, stamp, build=None, version_txt=None):
    folder = tmp_path / 'home' / 'Downloads' / name
    tool = tool_at(folder, build, version_txt)
    os.utime(folder, (stamp, stamp))
    return tool.resolve()


def test_prefers_newest_tool_at_least_as_new_as_the_recording(replay, tmp_path, capsys):
    installed = tool_at(tmp_path / 'local' / 'openhouse' / 'package')            # version unknown
    old = downloads_release(tmp_path, 'openhouse-a', 4000, {'version': '1.2.2-1a2b3c4'})
    newest = downloads_release(tmp_path, 'openhouse-b', 1000, {'version': '1.2.4'})
    same = downloads_release(tmp_path, 'openhouse-c', 3000, version_txt='1.2.3-1a2b3c4-dirty\n')
    assert replay.find_lhtool(recorded='1.2.3') == newest
    assert str(newest) in capsys.readouterr().err
    assert replay.find_lhtool(recorded='1.2.4') == newest
    # Nothing new enough: a tool of unknown version comes before a known older one.
    assert replay.find_lhtool(recorded='2.0.0') == installed
    # Unknown recording version: install locations and PATH keep their priority.
    assert replay.find_lhtool() == installed
    assert replay.find_lhtool(recorded=None) == installed
    installed.unlink()
    # Then Downloads releases with known versions, newest first.
    assert replay.find_lhtool() == newest
    assert replay.find_lhtool(recorded='2.0.0') == newest
    newest.unlink()
    assert replay.find_lhtool() == same
    capsys.readouterr()
    # New enough for 1.2.2: the clean 1.2.2 build beats the newer modified 1.2.3 build.
    assert replay.find_lhtool(anonymize=True, recorded='1.2.2') == old
    assert str(tmp_path) not in capsys.readouterr().err


def test_unknown_recording_keeps_install_and_path_order(replay, tmp_path, monkeypatch):
    on_path = tool_at(tmp_path / 'bin-root', {'version': '1.2.2'})
    monkeypatch.setenv('PATH', str(on_path.parent))
    unknown_download = downloads_release(tmp_path, 'openhouse-u', 9000)
    known_download = downloads_release(tmp_path, 'openhouse-n', 1000, {'version': '9.9.9'})
    assert replay.find_lhtool() == on_path
    installed = tool_at(tmp_path / 'local' / 'openhouse' / 'package')
    assert replay.find_lhtool() == installed
    installed.unlink()
    on_path.unlink()
    assert replay.find_lhtool() == known_download
    known_download.unlink()
    assert replay.find_lhtool() == unknown_download


def test_new_enough_order_exact_then_clean_then_modified(replay, tmp_path, monkeypatch):
    exact = tool_at(tmp_path / 'local' / 'openhouse' / 'package', {'version': '1.2.3-1a2b3c4'})
    on_path = tool_at(tmp_path / 'bin-root', {'version': '1.2.3-11223344'})
    monkeypatch.setenv('PATH', str(on_path.parent))
    modified = downloads_release(tmp_path, 'openhouse-x', 5000, {'version': '1.2.9-1a2b3c4-dirty'})
    clean_new = downloads_release(tmp_path, 'openhouse-y', 4000, {'version': '1.2.5'})
    recorded = replay.Build('1.2.3', '1a2b3c4')
    # An exact version and commit match beats newer builds, including a modified Downloads build.
    assert replay.find_lhtool(recorded=recorded) == exact
    exact.unlink()
    # Then clean builds newest first, even when a modified build is newer.
    assert replay.find_lhtool(recorded=recorded) == clean_new
    clean_new.unlink()
    assert replay.find_lhtool(recorded=recorded) == on_path
    on_path.unlink()
    assert replay.find_lhtool(recorded=recorded) == modified
    # A modified build is not an exact match for a clean recording of the same commit.
    dirty_same = tool_at(tmp_path / 'local' / 'Programs' / 'openhouse', {'version': '1.2.3-1a2b3c4-dirty'})
    assert replay.find_lhtool(recorded=recorded) == modified
    assert replay.find_lhtool(recorded=replay.Build('1.2.3', '1a2b3c4', True)) == dirty_same


def test_tie_keeps_search_order(replay, tmp_path, monkeypatch):
    installed = tool_at(tmp_path / 'local' / 'openhouse' / 'package', {'version': '1.2.3'})
    on_path = tool_at(tmp_path / 'bin-root', {'version': '1.2.3-1a2b3c4'})
    monkeypatch.setenv('PATH', str(on_path.parent))
    later = downloads_release(tmp_path, 'openhouse-x', 5000, {'version': '1.2.3'})
    for recorded in ('1.2.3', None, '1.0.0', '9.0.0'):
        assert replay.find_lhtool(recorded=recorded) == installed
    installed.unlink()
    assert replay.find_lhtool(recorded='1.2.3') == on_path
    on_path.unlink()
    assert replay.find_lhtool(recorded='1.2.3') == later


def test_many_mixed_candidates(replay, tmp_path):
    versions = ['0.9.9', None, '1.10.0-dirty', '1.9.9', '1.2.3-1a2b3c4', None, '1.10.0-1a2b3c4', '1.0.0', '10.0.0']
    tools = [downloads_release(tmp_path, f'openhouse-{index:02d}', 10_000 - index,
                               {'version': version} if version else b'not json')
             for index, version in enumerate(versions)]
    for recorded in ('1.2.3', None):
        assert replay.find_lhtool(recorded=recorded) == tools[8]
    # Nothing new enough: unknown versions in search order.
    assert replay.find_lhtool(recorded='99.0.0') == tools[1]
    tools[8].unlink()
    # 1.10.0 is newer than 1.9.9: numbers, not text. A clean build beats a modified one.
    for recorded in ('1.2.3', None):
        assert replay.find_lhtool(recorded=recorded) == tools[6]
    for index in (1, 5):
        tools[index].unlink()
    # Only older tools left: the newest of them.
    assert replay.find_lhtool(recorded='99.0.0') == tools[6]
    for index in (6, 2, 3, 4, 7, 0):
        tools[index].unlink()
    with pytest.raises(FileNotFoundError):
        replay.find_lhtool(recorded='1.2.3')


def test_unusable_downloads_does_not_hide_an_installed_tool(replay, tmp_path, monkeypatch):
    installed = tool_at(tmp_path / 'local' / 'openhouse' / 'package', {'version': '1.2.2'})

    def no_home(cls):
        raise RuntimeError('no home')

    monkeypatch.setattr(Path, 'home', classmethod(no_home))
    assert replay.find_lhtool(recorded='1.2.3') == installed
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: Path('//server/share/user')))
    assert replay.find_lhtool(recorded='1.2.3') == installed


def test_duplicates_are_read_once(replay, tmp_path, monkeypatch):
    installed = tool_at(tmp_path / 'local' / 'openhouse' / 'package', {'version': '1.2.3'})
    monkeypatch.setenv('PATH', os.pathsep.join([str(installed.parent)] * 3))
    assert [tool for tool, _ in replay._lhtool_candidates()] == [installed]


def test_search_never_launches(replay, tmp_path, monkeypatch):
    def refuse(*args, **kwargs):
        pytest.fail('a candidate was launched')

    monkeypatch.setattr(replay.subprocess, 'Popen', refuse)
    monkeypatch.setattr(replay.subprocess, 'run', refuse)
    downloads_release(tmp_path, 'openhouse-a', 1000, {'version': '1.2.3'})
    replay.find_lhtool(recorded='1.2.3')


# Preflight: say so before replay, stop or continue

def report_zip(tmp_path, version='1.2.3-1a2b3c4'):
    tmp_path.mkdir(parents=True, exist_ok=True)
    recording, _ = replay_inputs(tmp_path / 'source')
    source = tmp_path / 'report.zip'
    with zipfile.ZipFile(source, 'w') as z:
        z.write(recording, 'recording/example.lhraw')
        z.write(recording.with_name('roommap.json'), 'config/roommap.json')
        if version is not None:
            z.writestr('info.txt', f'openhouse {version}\n')
    return source


@pytest.fixture
def cli_run(replay, tmp_path, monkeypatch):
    from walkthrough import cli

    scratch = tmp_path / 'temp'
    scratch.mkdir()
    monkeypatch.setattr(cli, 'gettempdir', lambda: str(scratch))
    started = []

    def fake_run(inputs, scratch, *, lhtool, **kwargs):
        started.append(lhtool)
        raise replay.LHToolError('stopped by the test', recovery='stopped by the test')

    monkeypatch.setattr(replay, 'run', fake_run)

    def run(source, *extra):
        return cli.main(['run', str(source), '--out', str(tmp_path / 'out'), *extra])

    return run, started


def test_explicit_older_tool_warns_before_replay_and_continues(cli_run, tmp_path, capsys):
    run, started = cli_run
    tool = tool_at(tmp_path / 'chosen', {'version': '1.2.2-deadbeef-dirty'})
    assert run(report_zip(tmp_path), '--lhtool', str(tool)) == 1
    error = capsys.readouterr().err
    assert started == [tool]
    warning = ('Warning! This lhtool (1.2.2 (modified)) is older than the recording (1.2.3). '
               'Replaying anyway because you selected it.')
    assert warning in error and error.index(warning) < error.index('Measuring recording duration')
    assert 'lhtool 1.2.2 (deadbee, modified) vs recording 1.2.3 (1a2b3c4)' in error
    assert 'automatic search found' not in error

    assert run(report_zip(tmp_path / 'again'), '--lhtool', str(tool), '--anonymize') == 1
    anonymous = capsys.readouterr().err
    assert warning in anonymous and 'deadbee' not in anonymous and '1a2b3c4' not in anonymous
    assert str(tmp_path) not in anonymous and len(started) == 2


def test_chosen_older_tool_names_a_newer_automatic_one(cli_run, tmp_path, capsys, replay):
    from walkthrough import cli

    run, started = cli_run
    tool = tool_at(tmp_path / 'chosen', {'version': '1.2.2'})
    newer = downloads_release(tmp_path, 'openhouse-new', 1000, {'version': '1.2.4-deadbeef'})
    assert run(report_zip(tmp_path), '--lhtool', str(tool)) == 1
    error = capsys.readouterr().err
    assert started == [tool]
    assert (f'Replaying anyway because you selected it. The automatic search would use lhtool 1.2.4 (deadbee) at '
            f'{newer}. Omit --lhtool, or choose Search for lhtool automatically in the app, to use it.') in error

    # The app's stored choice says remembered and points to the button.
    with pytest.raises(replay.LHToolError):
        cli.run_all(report_zip(tmp_path / 'again'), tmp_path / 'out2', True, lambda stage, _: print(stage),
                    lhtool=tool, remembered_lhtool=True)
    shown = capsys.readouterr().out
    assert ('Warning! This lhtool (1.2.2) is older than the recording (1.2.3). Replaying anyway because it is '
            'the remembered lhtool. The automatic search would use lhtool 1.2.4. '
            'Choose Search for lhtool automatically to use it.') in shown
    assert str(tmp_path) not in shown and 'deadbee' not in shown


def test_automatic_pick_skips_older_tool(cli_run, tmp_path, capsys):
    run, started = cli_run
    downloads_release(tmp_path, 'openhouse-old', 9000, {'version': '1.2.2'})
    newer = downloads_release(tmp_path, 'openhouse-new', 1000, version_txt='1.2.3-1a2b3c4-dirty')
    assert run(report_zip(tmp_path)) == 1
    error = capsys.readouterr().err
    assert started == [newer]
    assert f'Replay tool found: {newer}' in error and 'Warning!' not in error
    assert 'lhtool 1.2.3 (1a2b3c4, modified) vs recording 1.2.3 (1a2b3c4)' in error


def test_automatic_older_tool_stops_before_replay(cli_run, tmp_path, capsys):
    run, started = cli_run
    old = downloads_release(tmp_path, 'openhouse-old', 9000, {'version': '1.2.2-deadbeef'})
    downloads_release(tmp_path, 'openhouse-older', 1000, {'version': '1.0.0'})
    assert run(report_zip(tmp_path)) == 1
    error = capsys.readouterr().err
    assert started == []
    assert 'This lhtool (1.2.2) is older than the recording (1.2.3). Every lhtool.exe found is older.' in error
    assert ('To try this one anyway, select it with --lhtool or use '
            'Advanced > Replay settings > Choose replay tool...') in error
    assert str(old) in error
    assert 'Measuring recording duration' not in error
    assert run(report_zip(tmp_path / 'again'), '--anonymize') == 1
    anonymous = capsys.readouterr().err
    assert 'This lhtool (1.2.2) is older than the recording (1.2.3).' in anonymous
    assert str(tmp_path) not in anonymous and 'deadbee' not in anonymous and started == []
    # The explicit override replays the same tool.
    assert run(report_zip(tmp_path / 'third'), '--lhtool', str(old)) == 1
    assert started == [old]


def test_chosen_older_tool_names_an_unknown_automatic_one(cli_run, tmp_path, capsys):
    run, started = cli_run
    tool = tool_at(tmp_path / 'chosen', {'version': '1.2.2'})
    installed = tool_at(tmp_path / 'local' / 'openhouse' / 'package')
    assert run(report_zip(tmp_path), '--lhtool', str(tool)) == 1
    assert (f'The automatic search would use lhtool (version unknown) at {installed}.'
            in capsys.readouterr().err)
    assert run(report_zip(tmp_path / 'again'), '--lhtool', str(tool), '--anonymize') == 1
    anonymous = capsys.readouterr().err
    assert 'The automatic search would use lhtool (version unknown). Omit --lhtool' in anonymous
    assert str(tmp_path) not in anonymous and started == [tool, tool]


# Regression shapes. Before this change, Walkthrough took the first tool in search order for every recording.

@pytest.mark.parametrize('kind', ['zip', 'loose'])
def test_bare_installed_tool_still_wins_over_an_older_download(cli_run, tmp_path, capsys, kind):
    # Base used the bare installed tool for both. The zip must not stop on the older Downloads build.
    run, started = cli_run
    installed = tool_at(tmp_path / 'local' / 'openhouse' / 'package')
    downloads_release(tmp_path, 'openhouse-old', 9000, {'version': '1.2.2-1a2b3c4-dirty'})
    source = report_zip(tmp_path) if kind == 'zip' else loose_recording(tmp_path)
    assert run(source) == 1
    error = capsys.readouterr().err
    assert started == [installed]
    assert f'Replay tool found: {installed}' in error and 'Cannot compare versions' in error


@pytest.mark.parametrize('kind', ['zip', 'loose'])
def test_incident_older_dirty_download_listed_first(cli_run, tmp_path, capsys, kind):
    # Base picked the old modified build because its folder was newer. Both shapes now take the newer release.
    run, started = cli_run
    downloads_release(tmp_path, 'openhouse-old', 9000, {'version': '1.2.2-1a2b3c4-dirty'})
    newer = downloads_release(tmp_path, 'openhouse-new', 1000, {'version': '1.2.3-1a2b3c4'})
    source = report_zip(tmp_path) if kind == 'zip' else loose_recording(tmp_path)
    assert run(source) == 1
    assert started == [newer] and 'Warning!' not in capsys.readouterr().err


@pytest.mark.parametrize('version', [None, 'unreleased'])
def test_unknown_recording_version_ranks_downloads_only(cli_run, tmp_path, capsys, version):
    run, started = cli_run
    newest = downloads_release(tmp_path, 'openhouse-new', 1000, {'version': '9.9.9'})
    downloads_release(tmp_path, 'openhouse-old', 5000, {'version': '1.2.2-dirty'})
    assert run(report_zip(tmp_path, version)) == 1
    error = capsys.readouterr().err
    assert started == [newest]
    assert 'lhtool 9.9.9 vs recording unknown. Cannot compare versions.' in error


# The failure names the tool used

def test_capture_failure_names_version_and_path(replay, tmp_path, monkeypatch):
    source = tmp_path / 'source'
    recording, _ = replay_inputs(source)
    (tmp_path / 'roaming' / 'lh').mkdir(parents=True)
    tool = tool_at(tmp_path / 'release', {'version': '1.2.3-1a2b3c4-dirty'})

    def fake(command, directory, env, stdout, stderr, cancel, progress, replay_priority):
        assert command == [str(tool), *command[1:]]
        stderr.write_bytes(b'cannot open capture\n')
        stdout.write_bytes(b'')
        return 3

    monkeypatch.setattr(replay, '_run_session', fake)
    inputs = replay.intake(recording)
    with pytest.raises(replay.LHToolError) as failure:
        replay.run(inputs, tmp_path / 'scratch', lhtool=tool)
    assert str(failure.value) == (replay.CAPTURE_MESSAGE + f' Used lhtool 1.2.3 (1a2b3c4, modified) at {tool}.')
    recovery = failure.value.recovery
    assert recovery.startswith('Cannot open capture with lhtool 1.2.3 (modified).')
    assert str(tmp_path) not in recovery and '1a2b3c4' not in recovery and replay.TOOL_HELP in recovery

    with pytest.raises(replay.LHToolError) as failure:
        replay.run(inputs, tmp_path / 'scratch', lhtool=tool, anonymize=True)
    assert str(failure.value) == replay.CAPTURE_MESSAGE + ' Used lhtool 1.2.3 (modified).'
    (tmp_path / 'release' / 'BUILD.json').unlink()
    with pytest.raises(replay.LHToolError) as failure:
        replay.run(inputs, tmp_path / 'scratch', lhtool=tool, anonymize=True)
    assert str(failure.value).endswith(' Used lhtool (version unknown).')
    assert failure.value.recovery.startswith('Cannot open capture with lhtool (version unknown).')


def test_anonymous_cli_failure_shows_version_without_path(replay, tmp_path):
    from walkthrough import cli

    tool = tool_at(tmp_path / 'release', {'version': '1.2.3-1a2b3c4'})
    error = replay.LHToolError(replay.CAPTURE_MESSAGE + f' Used lhtool 1.2.3 (1a2b3c4) at {tool}.',
                               recovery='Cannot open capture with lhtool 1.2.3. ' + replay.TOOL_HELP)
    assert cli.error_message(error, True) == error.recovery
    assert str(tool) in cli.error_message(error, False)


# The desktop app remembers a browsed tool

@pytest.fixture
def app_module(replay):
    from walkthrough.app import main

    return main


def test_app_remembers_browsed_tool(app_module, tmp_path):
    settings = tmp_path / 'local' / 'Walkthrough' / 'settings.json'
    tool = tool_at(tmp_path / 'Tools' / 'openhouse', {'version': '1.2.3-1a2b3c4-dirty'})
    app = app_module.App(tmp_path / 'reports', tmp_path / 'scratch', settings=settings)
    assert app.lhtool is None and app.tool_note is None
    app.choose_lhtool(tool)
    settle_tool(app)
    assert json.loads(settings.read_text()) == {'lhtool': str(tool)}
    assert app.tool_info == f'Replay tool (selected): lhtool 1.2.3 (1a2b3c4, modified) at {tool}'

    again = app_module.App(tmp_path / 'reports', tmp_path / 'scratch', settings=settings)
    assert again.lhtool == tool and again.tool_note is None and again.lhtool_remembered
    hidden = app_module.App(tmp_path / 'reports', tmp_path / 'scratch', anonymize=True, settings=settings)
    hidden.refresh_tool()
    assert hidden.tool_info == 'Replay tool (remembered): lhtool 1.2.3 (modified)'
    hidden.choose_lhtool(tool)
    settle_tool(hidden)
    assert not hidden.lhtool_remembered and hidden.tool_info.startswith('Replay tool (selected)')

    again.forget_lhtool()
    settle_tool(again)
    assert json.loads(settings.read_text()) == {} and again.lhtool is None
    assert again.tool_info.startswith('Replay tool: lhtool.exe was not found: extract the openhouse Windows release zip in Downloads.')
    assert app_module.App(tmp_path / 'r', tmp_path / 's', settings=settings).lhtool is None


def test_replay_speed_and_tool_are_remembered_independently(app_module, tmp_path):
    settings = tmp_path / 'settings.json'
    tool = tool_at(tmp_path / 'Tools' / 'openhouse')

    def launch():
        return app_module.App(tmp_path / 'reports', tmp_path / 'scratch', settings=settings)

    settings.write_text(json.dumps({'replay_priority': ['fast']}))
    app = launch()
    assert app.replay_priority == 'normal' and app.use_saved
    app.choose_use_saved(False)
    app.choose_replay_priority('background')
    app.choose_lhtool(tool)
    settle_tool(app)
    again = launch()
    assert again.replay_priority == 'background' and again.lhtool == tool and not again.use_saved
    again.choose_replay_priority('fast')
    assert launch().lhtool == tool
    again.forget_lhtool()
    settle_tool(again)
    assert json.loads(settings.read_text()) == {'replay_priority': 'fast', 'use_saved': False}
    again.choose_use_saved(True)
    assert launch().replay_priority == 'fast' and launch().use_saved
    again.choose_replay_priority('normal')
    assert launch().replay_priority == 'normal'


def test_settings_drop_invalid_choices_and_keep_unicode(app_module, tmp_path):
    settings = tmp_path / 'settings.json'
    extra = '\u00e9' * 11000
    settings.write_text(json.dumps({'lhtool': [], 'use_saved': 0, 'replay_priority': ['fast'], 'extra': extra},
                                   ensure_ascii=False), encoding='utf-8')
    app = app_module.App(tmp_path, tmp_path, settings=settings)
    assert app.use_saved and app.replay_priority == 'normal' and app.lhtool is None
    app.choose_use_saved(False)
    assert app_module.load_settings(settings) == {'use_saved': False, 'extra': extra}
    app.choose_replay_priority('fast')
    again = app_module.App(tmp_path, tmp_path, settings=settings)
    assert not again.use_saved and again.replay_priority == 'fast'


def test_oversized_settings_leave_previous_file_intact(app_module, tmp_path):
    settings = tmp_path / 'settings.json'
    # The updated JSON fits in characters but exceeds the limit in UTF-8 bytes.
    extra = '\u00e9' * ((app_module.SETTINGS_BYTES - 16) // 2)
    original = json.dumps({'extra': extra}, ensure_ascii=False).encode('utf-8')
    settings.write_bytes(original)
    with pytest.raises(OSError, match='too large'):
        app_module.update_setting(settings, 'replay_priority', 'fast')
    assert settings.read_bytes() == original
    assert not list(tmp_path.glob('*.new'))


def test_app_without_settings_remembers_nothing(app_module, tmp_path):
    tool = tool_at(tmp_path / 'Tools' / 'openhouse')
    app = app_module.App(tmp_path / 'reports', tmp_path / 'scratch')
    app.choose_lhtool(tool)
    assert app.lhtool == tool
    assert not (tmp_path / 'local' / 'Walkthrough').exists()


def test_app_shows_automatic_tool(app_module, tmp_path):
    found = downloads_release(tmp_path, 'openhouse-new', 1000, {'version': '1.2.3-1a2b3c4'})
    app = app_module.App(tmp_path / 'reports', tmp_path / 'scratch')
    app.refresh_tool()
    assert app.tool_info == f'Replay tool (found): lhtool 1.2.3 (1a2b3c4) at {found}. {app_module.ZIP_PICK}'
    hidden = app_module.App(tmp_path / 'reports', tmp_path / 'scratch', anonymize=True)
    hidden.refresh_tool()
    assert hidden.tool_info.startswith('Replay tool (found): lhtool 1.2.3. A bug-report zip')
    assert str(tmp_path) not in hidden.tool_info and hidden.tool_path == found


def _overview_and_preflight(app_module, replay, tmp_path, source):
    app = app_module.App(tmp_path / 'reports', tmp_path / 'scratch')
    app.refresh_tool()
    scratch = tmp_path / 'preflight'
    scratch.mkdir(exist_ok=True)
    stages = []
    _, tool, _ = replay.preflight(source, scratch, None, lambda stage, _: stages.append(stage))
    return app.tool_path, tool, stages


def loose_recording(tmp_path):
    tmp_path.mkdir(parents=True, exist_ok=True)
    recording, _ = replay_inputs(tmp_path / 'loose')
    return recording


def test_overview_matches_preflight_for_a_loose_recording(app_module, replay, tmp_path):
    # The incident: an older modified Downloads build listed before a newer one.
    downloads_release(tmp_path, 'openhouse-old', 9000, {'version': '1.2.2-1a2b3c4-dirty'})
    newer = downloads_release(tmp_path, 'openhouse-new', 1000, {'version': '1.2.4'})
    shown, used, _ = _overview_and_preflight(app_module, replay, tmp_path, loose_recording(tmp_path))
    assert shown == used == newer
    # A bare installed tool keeps its priority, as before versions were read.
    installed = tool_at(tmp_path / 'local' / 'openhouse' / 'package')
    shown, used, _ = _overview_and_preflight(app_module, replay, tmp_path, loose_recording(tmp_path / 'again'))
    assert shown == used == installed


def test_overview_matches_preflight_for_zip_with_unknown_and_older_tools(app_module, replay, tmp_path):
    installed = tool_at(tmp_path / 'local' / 'openhouse' / 'package')
    downloads_release(tmp_path, 'openhouse-old', 9000, {'version': '1.2.2'})
    shown, used, stages = _overview_and_preflight(app_module, replay, tmp_path, report_zip(tmp_path / 'zip'))
    assert shown == used == installed
    assert any('lhtool unknown vs recording 1.2.3' in stage for stage in stages)


def test_overview_matches_preflight_for_zip_with_new_enough_tool(app_module, replay, tmp_path):
    downloads_release(tmp_path, 'openhouse-old', 9000, {'version': '1.2.2'})
    newer = downloads_release(tmp_path, 'openhouse-new', 1000, {'version': '1.2.4-1a2b3c4'})
    shown, used, _ = _overview_and_preflight(app_module, replay, tmp_path, report_zip(tmp_path / 'zip'))
    assert shown == used == newer


def test_overview_follows_new_releases(app_module, replay, tmp_path, monkeypatch):
    from threading import Thread

    old = downloads_release(tmp_path, 'openhouse-old', 9000, {'version': '1.2.2'})
    app = app_module.App(tmp_path / 'reports', tmp_path / 'scratch')
    app.refresh_tool()
    assert app.tool_path == old
    # Opening a recording names a release extracted since then, before the run starts.
    newer = downloads_release(tmp_path, 'openhouse-new', 1000, {'version': '1.2.4'})
    monkeypatch.setattr(app, '_start', lambda task, **kwargs: None)
    app.start_recording(tmp_path / 'any.lhraw')
    settle_tool(app)
    assert app.tool_path == newer
    # So does the end of a job.
    newer.unlink()
    app.worker = Thread(target=lambda: None)
    app.worker.start()
    app.events.put(('cancelled', 'Cancelled'))
    app.poll()
    settle_tool(app)
    assert app.tool_path == old and app.worker is None


def test_overview_never_searches_unless_shown(app_module, replay, tmp_path, monkeypatch):
    monkeypatch.setattr(replay, 'find_lhtool', lambda *a, **k: pytest.fail('searched'))
    app = app_module.App(tmp_path / 'reports', tmp_path / 'scratch')
    monkeypatch.setattr(app, '_start', lambda task, **kwargs: None)
    app.start_recording(tmp_path / 'any.lhraw')
    assert app.tool_info is None


def test_mcp_wording_for_lhtool_warnings(replay):
    pytest.importorskip('mcp.server.mcpserver')
    from walkthrough import mcp_server

    text = (f'Warning! Replaying anyway because you selected it. The automatic search would use lhtool 1.2.4. '
            f'{replay.SELECTED_ALTERNATIVE}')
    worded = mcp_server._wording(text, 'preflight')
    assert 'Choose replay tool' not in worded and 'in the app' not in worded and '--lhtool set to that tool' in worded
    assert 'because the server was started with it' in worded
    assert mcp_server._wording(replay.TOOL_HELP, 'preflight').startswith('Ask the person running the server')


def test_overview_does_not_read_metadata_beside_a_network_tool(app_module, replay, tmp_path, monkeypatch):
    read = []
    build = replay.lhtool_build
    monkeypatch.setattr(replay, 'lhtool_build', lambda tool: read.append(tool) or build(tool))
    app = app_module.App(tmp_path / 'reports', tmp_path / 'scratch')
    app.lhtool = Path('//server/share/apps/lhtool.exe')
    app.refresh_tool()
    assert app.tool_info == 'Replay tool (selected): lhtool (version unknown) at \\\\server\\share\\apps\\lhtool.exe'
    assert read == []


@pytest.mark.parametrize('stored', [
    None, 7, ['x'], '', 'lhtool.exe', 'relative/apps/lhtool.exe', 'MISSING',
    '//server/share/apps/lhtool.exe', 'nul\0/lhtool.exe', 'x' * 40_000,
])
def test_app_rejects_bad_stored_values(app_module, tmp_path, stored):
    settings = tmp_path / 'settings.json'
    if stored == 'MISSING':
        stored = str(tmp_path / 'missing' / 'apps' / 'lhtool.exe')
    settings.write_text(json.dumps({'lhtool': stored}))
    app = app_module.App(tmp_path / 'reports', tmp_path / 'scratch', settings=settings)
    assert app.lhtool is None
    assert (app.tool_note is not None) == (stored is not None)


def test_app_rejects_changed_or_linked_tool(app_module, tmp_path, junctions):
    settings = tmp_path / 'settings.json'
    tool = tool_at(tmp_path / 'Tools' / 'openhouse')

    def load(path):
        settings.write_text(json.dumps({'lhtool': str(path)}))
        return app_module.App(tmp_path / 'reports', tmp_path / 'scratch', settings=settings).lhtool

    assert load(tool) == tool
    renamed = tool.with_name('other.exe')
    renamed.touch()
    assert load(renamed) is None
    folder = tool.parent / 'sub' / 'lhtool.exe'
    folder.mkdir(parents=True)
    assert load(folder) is None
    linked = junctions(tmp_path / 'Tools', tmp_path / 'linked-tools')
    assert load(linked / 'openhouse' / 'apps' / 'lhtool.exe') is None
    assert load(tmp_path / 'Tools' / 'openhouse' / 'apps' / '..' / 'apps' / 'lhtool.exe') is None
    tool.unlink()
    assert load(tool) is None


@pytest.mark.parametrize('content', [b'x' * 70_000, b'\xff\xfe\x00', b'[' * 100_000, b'[]', b'"text"', b'null'])
def test_app_ignores_broken_settings(app_module, tmp_path, content):
    settings = tmp_path / 'settings.json'
    settings.write_bytes(content)
    app = app_module.App(tmp_path / 'reports', tmp_path / 'scratch', settings=settings)
    assert app.lhtool is None and app.tool_note is None


def test_app_never_reads_or_writes_settings_through_links(app_module, tmp_path, junctions):
    tool = tool_at(tmp_path / 'Tools' / 'openhouse')
    real = tmp_path / 'real'
    real.mkdir()
    (real / 'settings.json').write_text(json.dumps({'lhtool': str(tool)}))
    folder = junctions(real, tmp_path / 'linked')
    app = app_module.App(tmp_path / 'reports', tmp_path / 'scratch', settings=folder / 'settings.json')
    assert app.lhtool is None
    app.choose_lhtool(tool)
    assert app.lhtool == tool and 'Could not save' in app.tool_note
    assert json.loads((real / 'settings.json').read_text()) == {'lhtool': str(tool)}

    target = tmp_path / 'target'
    target.mkdir()
    direct = tmp_path / 'direct'
    direct.mkdir()
    junctions(target, direct / 'settings.json')
    app = app_module.App(tmp_path / 'reports', tmp_path / 'scratch', settings=direct / 'settings.json')
    app.choose_lhtool(tool)
    assert 'Could not save' in app.tool_note and not list(target.iterdir())


def test_app_keeps_unremembered_choice_for_the_session(app_module, tmp_path):
    settings = tmp_path / 'settings.json'
    other = tmp_path / 'Tools' / 'my-lhtool.exe'
    other.parent.mkdir(parents=True)
    other.touch()
    app = app_module.App(tmp_path / 'reports', tmp_path / 'scratch', settings=settings)
    app.choose_lhtool(other)
    assert app.lhtool == other and 'Only a plain lhtool.exe is remembered' in app.tool_note
    assert json.loads(settings.read_text()) == {}


def test_overview_shows_tool_and_note(tmp_path, monkeypatch):
    pytest.importorskip('imgui_bundle')
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path / 'home'))
    from imgui_bundle import imgui
    from walkthrough.app import main as app_module
    from walkthrough.app.demo import make_result

    app = app_module.App(tmp_path, tmp_path)
    app.load(make_result(tmp_path))
    app.lhtool = tmp_path / 'lhtool.exe'
    app.tool_info = 'Replay tool (selected): lhtool 1.2.3 (modified)'
    app.tool_note = 'Using this tool until Walkthrough closes. Could not save the choice.'
    shown = []
    text_wrapped = imgui.text_wrapped
    monkeypatch.setattr(imgui, 'text_wrapped', lambda text: (shown.append(text), text_wrapped(text)))
    app_module._run_window(app, smoke=True)
    assert app.tool_info in shown and app.tool_note in shown
