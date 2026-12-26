from html import escape
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import sys
import zipfile

import pytest

from fixtures.make_synthetic import replay_inputs


PAGES = ('body_roles.html', 'loss_map.html', 'occlusion_map.html', 'room3d.html',
         'light_planes.html', 'driver_log.html', 'timeline.html', 'role_map.html')


class Page(HTMLParser):
    def __init__(self, path):
        super().__init__()
        self.tags = set()
        self.links = []
        self.nav = []
        self.in_nav = False
        self.ids = set()
        self.feed(path.read_text(encoding='utf-8'))
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.add(tag)
        if tag == 'nav':
            self.in_nav = True
        if 'id' in dict(attrs):
            self.ids.add(dict(attrs)['id'])
        if tag == 'a':
            self.links.append(dict(attrs).get('href'))
            if self.in_nav:
                self.nav.append(self.links[-1])

    def handle_endtag(self, tag):
        if tag == 'nav':
            self.in_nav = False


def check_links(out):
    index = Page(out / 'index.html')
    assert index.nav == list(PAGES)
    targets = {}
    for link in index.links:
        name, marker, fragment = link.partition('#')
        assert name in PAGES
        if marker:
            if name not in targets:
                targets[name] = Page(out / name).ids
            assert fragment in targets[name], link


@pytest.fixture
def run_cli(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from walkthrough import cli, replay

    scratch = tmp_path / 'temp'
    scratch.mkdir()
    for name in ('TEMP', 'TMP', 'TMPDIR'):
        monkeypatch.setenv(name, str(scratch))
    monkeypatch.setattr(cli, 'gettempdir', lambda: str(scratch))
    monkeypatch.setattr(replay, '_vrserver_running', lambda: False)
    monkeypatch.setenv('APPDATA', str(tmp_path / 'unused-roaming'))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'unused-local'))
    recording, fake = replay_inputs(tmp_path / 'source')

    def run(out, *extra, source=recording, tool=fake):
        chosen = ['--lhtool', str(tool)] if tool is not None else []
        return cli.main(['run', str(source), *chosen, '--out', str(out), *extra])

    return run, recording, scratch


def test_a_tool_that_windows_cannot_start_is_said(run_cli, tmp_path, capsys):
    run, _, scratch = run_cli
    broken = tmp_path / 'lhtool.exe'
    broken.write_text('not a program')
    assert run(tmp_path / 'report', tool=broken) == 1
    assert 'Windows cannot start this lhtool.exe. The file may be damaged' in capsys.readouterr().err
    assert not (tmp_path / 'report').exists() and not list(scratch.iterdir())


@pytest.mark.skipif(os.name != 'nt', reason='Windows error boxes')
def test_a_replay_never_waits_for_input_or_an_error_box(run_cli, tmp_path, monkeypatch):
    import ctypes
    from walkthrough import replay

    launch, options = replay.subprocess.Popen, []
    monkeypatch.setattr(replay.subprocess, 'Popen', lambda command, **kwargs: (options.append(kwargs), launch(command, **kwargs))[1])
    kernel = ctypes.windll.kernel32
    before = kernel.SetErrorMode(0)  # as for a program that Explorer starts
    try:
        replay._run_session([sys.executable, '-c', 'import ctypes; print(ctypes.windll.kernel32.GetErrorMode() & 0x8001)'],
                            tmp_path, dict(os.environ), tmp_path / 'out', tmp_path / 'err', None)
    finally:
        kernel.SetErrorMode(before)
    assert (tmp_path / 'out').read_text().split() == ['32769'] and options[0]['stdin'] == replay.subprocess.DEVNULL


@pytest.mark.parametrize('priority,flag,threads', [
    (None, 'NORMAL_PRIORITY_CLASS', None),
    ('background', 'BELOW_NORMAL_PRIORITY_CLASS', '3'),
    ('normal', 'NORMAL_PRIORITY_CLASS', '12'),
    ('fast', 'ABOVE_NORMAL_PRIORITY_CLASS', None),
])
def test_replay_launch_options(run_cli, tmp_path, monkeypatch, capsys, priority, flag, threads):
    from walkthrough import replay

    run, _, _ = run_cli
    if threads is None:
        monkeypatch.delenv('LH_SOLVER_THREADS', raising=False)
    else:
        monkeypatch.setenv('LH_SOLVER_THREADS', threads)
    monkeypatch.setenv('LH_EVALUATE_ROOM', '1')
    launch = replay.subprocess.Popen
    calls = []

    def observe(command, **kwargs):
        calls.append((command, kwargs))
        return launch(command, **kwargs)

    monkeypatch.setattr(replay.subprocess, 'Popen', observe)
    speeds = []
    monkeypatch.setattr(replay, 'full_speed', lambda handle=None, on=True: speeds.append((handle, on)))
    options = ['--replay-priority', priority] if priority else []
    assert run(tmp_path / 'report', *options) == 0
    # This process, and then the replay unless it runs in the background.
    assert speeds[0] == (None, priority != 'background')
    assert [on for _, on in speeds[1:]] == ([] if priority == 'background' else [True])
    assert os.name != 'nt' or all(handle for handle, _ in speeds[1:])
    (command, kwargs), = calls
    assert command[command.index('--rate') + 1] == '20'
    assert kwargs['creationflags'] == replay.NO_WINDOW | getattr(replay.subprocess, flag, 0)
    assert kwargs['env']['LH_SOLVER_THREADS'] == (threads or '8')
    assert 'LH_EVALUATE_ROOM' not in kwargs['env']
    assert os.environ.get('LH_SOLVER_THREADS') == threads
    assert f"Replaying recording ({priority or 'normal'} speed)" in capsys.readouterr().err


def test_run_synthetic_end_to_end(run_cli, tmp_path):
    run, _, scratch = run_cli
    out = tmp_path / 'report'
    assert run(out) == 0
    assert {page.name for page in out.glob('*.html')} == {'index.html', *PAGES}
    assert 'Did my change help?' in (out / 'index.html').read_text(encoding='utf-8')
    check_links(out)
    for name in ('index.html', *PAGES):
        assert {'html', 'title', 'body'} <= Page(out / name).tags
    room = (out / 'room3d.html').read_text(encoding='utf-8')
    payload = json.loads(re.search(r'<script id="room-data" type="application/json">(.*?)</script>', room, re.S)[1])
    assert payload['missing'] == []
    assert len(payload['bases']) == 1
    assert payload['paths'][0]['samples'] > 0
    assert not list(scratch.iterdir())


def use_saved_room(recording, tmp_path, monkeypatch):
    roaming = tmp_path / 'saved-roaming'
    monkeypatch.setenv('APPDATA', str(roaming))
    saved = roaming / 'lh' / 'roommap.json'
    saved.parent.mkdir(parents=True)
    recording.with_name('roommap.json').rename(saved)
    return saved


def test_run_with_saved_room_fallback(run_cli, tmp_path, monkeypatch):
    from walkthrough import replay

    run, recording, _ = run_cli
    saved = use_saved_room(recording, tmp_path, monkeypatch)
    original_room = saved.read_bytes()
    out = tmp_path / 'report'

    assert run(out) == 0
    assert f'<p class="warn">{escape(replay.SAVED_ROOM_NOTE)}</p>' in (out / 'index.html').read_text(encoding='utf-8')
    assert saved.read_bytes() == original_room
    assert not recording.with_name('roommap.json').exists()


@pytest.mark.parametrize(('room_source', 'delta', 'warn'), [
    ('saved', 2, True), ('saved', 0, False), ('saved', -2, False),
    ('explicit saved', 2, True), ('explicit saved', -2, False),
    ('adjacent', 2, False), ('zip', 2, False),
])
def test_run_warns_once_only_for_newer_saved_room(run_cli, tmp_path, monkeypatch, capsys, room_source, delta, warn):
    run, recording, _ = run_cli
    room = recording.with_name('roommap.json')
    extra = ()
    if room_source.endswith('saved'):
        room = use_saved_room(recording, tmp_path, monkeypatch)
    if room_source == 'explicit saved':
        extra = ('--room', str(room))  # the current saved room, chosen by hand
    timestamp = 1_700_000_000
    os.utime(recording, (timestamp, timestamp))
    os.utime(room, (timestamp, timestamp + delta))
    source = recording
    if room_source == 'zip':
        source = tmp_path / 'report.zip'
        with zipfile.ZipFile(source, 'x') as bundle:
            bundle.write(recording, 'recording/' + recording.name)
            bundle.write(room, 'config/roommap.json')
    out = tmp_path / 'report'
    assert run(out, *extra, source=source) == 0 and (out / 'index.html').is_file()
    warning = ('Your saved room file is newer than this recording. '
               'If you moved a base station since then, its position in this report may be wrong.')
    lines = capsys.readouterr().err.splitlines()
    assert 'Replaying recording (normal speed)' in lines
    assert lines.count(warning) == int(warn)
    assert warning in (Path(__file__).resolve().parents[1] / 'docs/recordings-and-replay.md').read_text(encoding='ascii')


def test_run_result_carries_room_note(run_cli, tmp_path, monkeypatch):
    from walkthrough import cli, replay

    _, recording, _ = run_cli
    use_saved_room(recording, tmp_path, monkeypatch)
    result = cli.run_all(recording, tmp_path / 'report', anonymize=True,
                         lhtool=recording.with_name('fake_lhtool.py'))

    assert result.room_note == replay.SAVED_ROOM_NOTE
    assert f'<p class="warn">{escape(replay.SAVED_ROOM_NOTE)}</p>' in result.index.read_text(encoding='utf-8')


def test_deterministic(run_cli, tmp_path):
    run, _, _ = run_cli
    first, second = tmp_path / 'first', tmp_path / 'second'
    assert run(first, '--anonymize') == run(second, '--anonymize') == 0
    assert {file.name: file.read_bytes() for file in first.iterdir()} == {
        file.name: file.read_bytes() for file in second.iterdir()
    }


@pytest.mark.parametrize('keep', [False, True])
def test_run_failure_only_points_to_kept_logs(run_cli, tmp_path, capsys, keep):
    run, recording, scratch = run_cli
    recording.with_name('fake_lhtool.py').write_text("import sys\nsys.exit('cannot read capture my take.lhraw')")
    flags = ['--keep-scratch'] if keep else []
    assert run(tmp_path / 'report', *flags) == 1
    expected = ('walkthrough: lhtool could not open the recording. This lhtool may be older than the recording. '
                'Update openhouse, or pass --lhtool with a newer lhtool.exe.')
    expected += f" Used lhtool (version unknown) at {recording.with_name('fake_lhtool.py')}."
    if keep:
        log, = scratch.glob('walkthrough-*/replay-*/stderr.txt')
        assert log.read_text().strip() == 'cannot read capture my take.lhraw'
        expected += f' Its log is in {log} and stdout.jsonl if you used --keep-scratch.'
    else:
        assert not list(scratch.iterdir())
    errors = capsys.readouterr().err
    assert 'my take.lhraw' not in errors
    assert errors.split('Replaying recording (normal speed)\n', 1)[1] == expected + '\n'


def test_zip_run_keeps_scratch(run_cli, tmp_path):
    run, recording, scratch = run_cli
    archive = tmp_path / 'bug-report.zip'
    with zipfile.ZipFile(archive, 'w') as bundle:
        bundle.write(recording, 'recording/' + recording.name)
        bundle.write(recording.with_suffix('.driver.jsonl.gz'), 'recording/' + recording.with_suffix('.driver.jsonl.gz').name)
        bundle.write(recording.with_name('roommap.json'), 'config/roommap.json')
    out = tmp_path / 'report'
    assert run(out, '--keep-scratch', source=archive) == 0
    check_links(out)
    assert len(list(scratch.rglob('cache.npz'))) == 1
    assert len(list(scratch.rglob('trace.jsonl'))) == 1


def test_room_guard_leaves_no_pages(run_cli, tmp_path, monkeypatch, capsys):
    run, _, _ = run_cli
    from walkthrough import replay

    snapshots = iter(({}, {'roommap.json': 'changed'}))
    monkeypatch.setattr(replay, '_room_snapshot', lambda _, **kwargs: next(snapshots))
    out = tmp_path / 'report'
    assert run(out) == 1
    assert 'changed during the replay: stop and check' in capsys.readouterr().err
    assert not out.exists()


@pytest.mark.parametrize('problem,action', [
    ('map', 'missing config/roommap.json'),
    ('recording', 'missing recording/'),
    ('old', 'This lhtool (3.9.0'),
    ('space', 'GB free'),
    ('output', 'check-03'),
    ('steamvr', 'Exit SteamVR'),
])
def test_preflight_stops_before_replay(run_cli, tmp_path, monkeypatch, capsys, problem, action):
    from walkthrough import replay

    run, recording, scratch = run_cli
    source = tmp_path / 'report.zip'
    out = tmp_path / 'check'
    with zipfile.ZipFile(source, 'w') as z:
        if problem != 'recording':
            z.write(recording, 'recording/example.lhraw')
        if problem != 'map':
            z.write(recording.with_name('roommap.json'), 'config/roommap.json')
        z.writestr('info.txt', 'openhouse 3.10.0-abcdef0')
    tool = recording.with_name('fake_lhtool.py')
    if problem == 'old':
        # Found automatically and known older: the search had nothing newer, so preflight stops.
        monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path / 'home'))
        monkeypatch.setenv('PATH', '')
        for name in ('OPENHOUSE_HOME', 'ProgramFiles', 'ProgramFiles(x86)'):
            monkeypatch.delenv(name, raising=False)
        tool = tmp_path / 'unused-local' / 'openhouse' / 'package' / 'apps' / 'lhtool.exe'
        tool.parent.mkdir(parents=True)
        tool.touch()  # never launched: replay.run is replaced below
        tool.with_name('BUILD.json').write_text('{"version":"3.9.0-1a2b3c4-dirty"}')
        tool = None
    if problem == 'space':
        usage = replay.shutil.disk_usage(tmp_path)._replace(free=0)
        monkeypatch.setattr(replay.shutil, 'disk_usage', lambda path: usage)
    if problem == 'output':
        out.mkdir()
        (out / 'loss_map.json').write_text('{}')  # a folder holding report files is refused
        out.with_name('check-02').mkdir()
        (out.with_name('check-02') / 'loss_map.json').write_text('{}')
    if problem == 'steamvr':
        monkeypatch.setattr(replay, '_vrserver_running', lambda: True)
    monkeypatch.setattr(replay, 'run', lambda *a, **k: pytest.fail('replay started'))
    assert run(out, source=source, tool=tool) == 1
    error = capsys.readouterr().err
    assert action in error
    if problem == 'old':
        assert '3.9.0' in error and '3.10.0' in error and replay.RELEASES in error
        assert 'Every lhtool.exe found is older' in error
        assert f'select it with --lhtool or use {replay.TOOL_PICKER}' in error
        assert run(out, '--anonymize', source=source, tool=tool) == 1
        anonymous = capsys.readouterr().err
        assert action in anonymous and 'abcdef0' not in anonymous and str(tmp_path) not in anonymous
        assert '1a2b3c4' not in anonymous and '(3.9.0 (modified))' in anonymous
    assert not (out / 'index.html').exists() and not list(scratch.iterdir())


def test_preflight_success_order_and_explicit_room(run_cli, tmp_path, capsys, monkeypatch):
    from walkthrough import cli

    run, recording, _ = run_cli
    opened = []
    monkeypatch.setattr(cli.os, 'startfile', opened.append, raising=False)
    recording.with_name('BUILD.json').write_text('{"version":"3.10.0","source_commit":"abcdef0"}')
    folder = tmp_path / 'check'
    assert run(folder, '--room', str(recording.with_name('roommap.json')), '--open-index') == 0
    assert opened == [folder / 'index.html']
    output = capsys.readouterr()
    before, after = output.err.split('Replaying recording', 1)
    for field in ('SteamVR is closed', 'selected with recording', '3.10.0 (abcdef0)', 'Recording duration',
                  'GB free', 'replay copies'):
        assert field in before
    assert 'Checking motion samples and radio exchanges' in after
    assert 'Summarizing symptoms' in after and 'Open index' in output.out


def test_missing_tool_recovery(run_cli, tmp_path, capsys, monkeypatch):
    from walkthrough import replay

    run, recording, _ = run_cli
    monkeypatch.setattr(replay, 'run', lambda *a, **k: pytest.fail('replay started'))
    assert run(tmp_path / 'check', '--lhtool', str(tmp_path / 'absent.exe')) == 1
    error = capsys.readouterr().err
    assert 'at the path given with --lhtool' in error and replay.RELEASES in error


def test_anonymous_console_and_progress(run_cli, tmp_path, capsys, monkeypatch):
    from walkthrough import cli, replay

    private = tmp_path / 'PrivateName-LHR-ABCDEF01'
    recording, tool = replay_inputs(private)
    out = private / 'report'
    scratch = private / 'scratch'
    args = ['run', str(recording), '--out', str(out), '--scratch-dir', str(scratch), '--keep-scratch']
    monkeypatch.setattr(replay, '_downloaded_lhtools', lambda _: [tool])
    monkeypatch.setenv('PATH', '')
    monkeypatch.delenv('ProgramFiles', raising=False)
    monkeypatch.delenv('ProgramFiles(x86)', raising=False)
    monkeypatch.delenv('OPENHOUSE_HOME', raising=False)
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: private))
    opened = []
    monkeypatch.setattr(cli.os, 'startfile', opened.append, raising=False)
    assert cli.main([*args, '--anonymize', '--open-index']) == 0
    assert opened == [out / 'index.html']
    html = opened[0].read_text(encoding='utf-8')
    assert 'without --anonymize' in html and 'Did my change help?' not in html
    console = capsys.readouterr()
    assert 'index.html' in console.out
    assert 'beside recording' in console.err and 'Reports ready' in console.err
    assert str(tmp_path) not in console.out + console.err
    assert 'PrivateName' not in console.out + console.err and 'LHR-' not in console.out + console.err
    assert list(scratch.rglob('cache.npz'))
    assert cli.main([*args, '--anonymize']) == 1
    console = capsys.readouterr()
    assert '--out' in console.err and str(tmp_path) not in console.out + console.err
    assert cli.main([*args, '--out', str(private / 'local')]) == 0
    console = capsys.readouterr()
    assert str(tool) in console.err and str(private / 'local' / 'index.html') in console.out


def test_anonymous_errors_hide_external_diagnostics(run_cli, tmp_path, capsys):
    run, recording, _ = run_cli
    secret = 'PrivateName-OHDG-ABCDEF01'
    tool = recording.with_name('failure.py')
    tool.write_text(f'import sys\nsys.exit("{secret}")\n', encoding='utf-8')
    out = tmp_path / 'report'
    for options in (['--lhtool', str(tool)], ['--reflections', str(tmp_path / secret)]):
        assert run(out, '--anonymize', *options) == 1
        console = capsys.readouterr()
        assert 'walkthrough:' in console.err
        assert secret not in console.out + console.err and str(tmp_path) not in console.out + console.err
    assert run(out, '--lhtool', str(tool)) == 1
    console = capsys.readouterr()
    assert secret not in console.out + console.err
    assert 'walkthrough: lhtool stopped with an error (exit 1).' in console.err


def test_anonymous_argument_errors_hide_unexpected_paths(run_cli, tmp_path, capsys):
    run, _, _ = run_cli
    with pytest.raises(SystemExit) as stopped:
        run(tmp_path / 'report', '--anonymize', str(tmp_path / 'PrivateName'))
    assert stopped.value.code == 2 and 'PrivateName' not in capsys.readouterr().err


def test_source_checkout_commands():
    root = Path(__file__).resolve().parents[1]
    for path in (root / 'README.md', *(root / 'docs').glob('*.md')):
        text = path.read_text(encoding='utf-8')
        assert not re.findall(r'(?:^|\x60)walkthrough (?:run|trim|video|radio|catalog|compare|mcp)\b',
                              text, re.M), path.name


def test_readme_room_check_claims_only_what_preflight_checks(run_cli, tmp_path):
    # Preflight reads the room map as JSON. A readable map from another room still passes, so the guide
    # must not promise a match.
    run, recording, _ = run_cli
    room = recording.parent / 'roommap.json'
    data = json.loads(room.read_bytes())
    data['rooms'][0]['bases'][0]['pose']['position'] = [3, 2, 1]  # the base somewhere else entirely
    room.write_text(json.dumps(data), encoding='utf-8')
    assert run(tmp_path / 'report') == 0
    guide = (Path(__file__).resolve().parents[1] / 'docs/command-line.md').read_text(encoding='ascii')
    quick = guide.split('## Try the synthetic demo')[0]
    assert 'cannot tell whether a room map matches the recording' in quick


def test_preflight_failure_transcript_never_names_the_room_folder(run_cli, tmp_path, capsys):
    # A transcript of a failed check can be pasted somewhere public. The room map's folder stays out of it.
    run, recording, _ = run_cli
    assert run(tmp_path / 'report', tool=tmp_path / 'missing' / 'lhtool.exe') == 1
    from walkthrough import replay

    output = capsys.readouterr()
    assert output.err.endswith(f'walkthrough: {replay.WRONG_LHTOOL}\n')
    assert 'Room map beside recording' in output.err
    assert str(recording.parent) not in output.out + output.err
