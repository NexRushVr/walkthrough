"""Offline tests for the video beta. The Edge smoke test uses the video extra."""

import argparse
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import subprocess
import sys
import zipfile

import numpy as np
import pytest

from fixtures.make_synthetic import DEVICES, STATION, replay_inputs


@pytest.fixture(autouse=True)
def local_package(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    monkeypatch.setenv('APPDATA', str(tmp_path / 'roaming'))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))


def args_for(*extras):
    from walkthrough import video

    parser = argparse.ArgumentParser()
    video.add_command(parser.add_subparsers())
    return parser.parse_args(['video', 'movie.mp4', '--recording', 'session.zip', *extras])


def test_cli_video_options(monkeypatch, capsys):
    from walkthrough import cli, video

    with pytest.raises(SystemExit) as help_exit:
        cli.main(['video', '--help'])
    assert help_exit.value.code == 0 and '(beta)' in capsys.readouterr().out
    received = []
    monkeypatch.setattr(video, 'run', received.append)
    assert cli.main(['video', 'obs.mp4', '--recording', 'report.zip', '--lhtool', 'apps/lhtool.exe',
                     '--preview', '--start', '2.5', '--end', '19', '--rotate', 'cw', '--top-zoom', '1.2',
                     '--sync-from', '1', '--sync-to', '21', '--audio', 'sound.wav', '--label', 'Test',
                     '--end-title', 'Closing', '--no-end-card', '--accept-sync']) == 0
    args, = received
    assert args.lhtool == Path('apps/lhtool.exe') and args.recording == Path('report.zip')
    assert args.accept_sync and args.no_end_card and args.logo is None
    assert (args.audio, args.label, args.end_title) == (Path('sound.wav'), 'Test', 'Closing')
    assert args.rotate == 'cw' and args.top_zoom == 1.2
    assert video.ranges(args, 1800) == (150, 750, 60, 1260)


def test_cli_no_private_options():
    for flag in ('--allow-steamvr', '--roles'):
        with pytest.raises(SystemExit):
            args_for(flag)


def test_beta_release_and_guided_video_instructions():
    root = Path(__file__).resolve().parents[1]
    project = (root/'pyproject.toml').read_text(encoding='ascii')
    assert 'version = "0.2.0b14"' in project.split('[project]')[1].split('[project.optional-dependencies]')[0]
    docs = (root/'docs/video.md').read_text(encoding='ascii')
    steps = docs.split('## Guided overlay (beta)')[1].split('\n## ')[0]
    assert '--style overlay --guided' in steps and 'fixed camera' in steps
    assert all(f'{i}. **{name}**' in steps for i, name in enumerate(('Sync', 'Landmarks', 'Check', 'Approve'), 1))
    assert '.scratch-' in docs and '--keep-scratch' in docs and 'Keep the output folder private' in docs


def test_video_saved_analysis_privacy():
    docs = (Path(__file__).resolve().parents[1] / 'docs/video.md').read_text(encoding='ascii')
    privacy = docs.split('## Before sharing')[1]
    assert r'%LOCALAPPDATA%\Walkthrough\Analyses' in privacy
    assert '--no-cache' in privacy and 'identifiers' in privacy
    assert 'Advanced > Replay settings > Clear saved analyses' in privacy


def test_cancel_video_returns_one_line(monkeypatch, capsys):
    from walkthrough import cli, video

    def cancel(args):
        raise KeyboardInterrupt

    monkeypatch.setattr(video, 'run', cancel)
    assert cli.main(['video', 'take.mp4', '--recording', 'report.zip']) == 130
    message = capsys.readouterr().err
    assert len(message.splitlines()) == 1 and 'Cancelled' in message and 'Traceback' not in message


@pytest.mark.parametrize('name', ['overlay-camera.json', 'overlay-marks.json', 'overlay-master-hevc.mp4'])
def test_repeat_export_gives_new_folder_example_before_replay(tmp_path, name, monkeypatch, capsys):
    pytest.importorskip('scipy')
    pytest.importorskip('cv2')
    from walkthrough import cli, video

    out = tmp_path / 'output'
    out.mkdir()
    for file in ('take.mp4', 'report.zip'):
        (tmp_path/file).write_bytes(b'original')
    (out / name).write_bytes(b'original')
    monkeypatch.setattr(video.replay, '_check_steamvr', lambda: None)
    monkeypatch.setattr(video, 'tools', lambda _: (None, None))
    monkeypatch.setattr(video, 'probe', lambda *a, **kw: (600, True))
    monkeypatch.setattr(video.replay, 'find_lhtool', lambda *a, **kw: None)
    monkeypatch.setattr(video.replay, 'intake', lambda *a, **kw: pytest.fail('unexpected replay'))
    assert cli.main(['video', str(tmp_path/'take.mp4'), '--recording', str(tmp_path/'report.zip'),
                     '--style', 'overlay', '--guided', '--out', str(out),
                     '--video-start', '2026-01-01 00:00:00']) == 1
    message = capsys.readouterr().err
    assert len(message.splitlines()) == 1 and 'already exists' in message and '--out "second-cut"' in message
    assert (out / name).read_bytes() == b'original'


@pytest.mark.parametrize('below', [True, False])
def test_video_refuses_private_output_before_probe(tmp_path, monkeypatch, below):
    import sys
    from walkthrough import replay, saved, video

    for package in ('cv2', 'playwright', 'playwright.sync_api'):
        monkeypatch.setitem(sys.modules, package, argparse.Namespace())
    out = saved.location() / 'video' if below else saved.location().parent
    args = args_for('--out', str(out), '--no-cache')
    args.video = tmp_path / 'take.mp4'
    args.recording = tmp_path / 'report.zip'
    args.video.touch()
    args.recording.touch()
    monkeypatch.setattr(replay, '_check_steamvr', lambda: None)
    monkeypatch.setattr(video, 'tools', lambda _: (None, None))
    monkeypatch.setattr(video, 'probe', lambda *a, **kw: pytest.fail('probe can write a log'))
    with pytest.raises(replay.InputError, match='private'):
        video.run(args)
    assert not out.exists()


@pytest.mark.parametrize('args, message', [
    (['--start', '5', '--end', '2'], '--end'),
    (['--sync-from', '9'], 'longer motion'),
    (['--start', 'nan'], 'within the video'),
    (['--top-zoom', '.5'], '--top-zoom'),
])
def test_invalid_range(args, message):
    from walkthrough.video import ranges

    with pytest.raises(ValueError, match=message):
        ranges(args_for(*args), 600)


@pytest.mark.parametrize('running, message', [(True, 'Exit SteamVR'), (False, '--ffmpeg')])
def test_preflight_reports_one_line(running, message, monkeypatch, capsys):
    from walkthrough import cli, replay

    monkeypatch.setattr(replay, '_vrserver_running', lambda: running)
    assert cli.main(['video', 'video.mp4', '--recording', 'in.zip', '--ffmpeg', 'missing.exe']) == 1
    lines = capsys.readouterr().err.splitlines()
    assert len(lines) == 1 and message in lines[0]


@pytest.mark.parametrize('name, value', [
    ('video', 'https://example.invalid/take.mp4'),
    ('recording', r'\\server\reports\take.zip'),
    ('audio', 'ftp://example.invalid/audio.wav'),
    ('logo', '//server/share/logo.png'),
    ('lhtool', r'\\?\UNC\server\tool.exe'),
    ('ffmpeg', 'file://server/ffmpeg.exe'),
    ('out', r'\\server\share\output'),
])
def test_reject_remote_arguments(name, value, monkeypatch):
    from walkthrough import replay, video

    args = args_for()
    setattr(args, name, Path(value))
    monkeypatch.setattr(replay, '_vrserver_running', lambda: False)
    monkeypatch.setattr(Path, 'is_file', lambda _: pytest.fail('unexpected file probe'))
    with pytest.raises(ValueError, match='local disk'):
        video.run(args)


def test_reject_mapped_drive_before_resolution(tmp_path, monkeypatch):
    from walkthrough import replay

    monkeypatch.setattr(replay, '_remote_drive', lambda p: True)
    monkeypatch.setattr(Path, 'resolve', lambda _: pytest.fail('unexpected lookup'))
    with pytest.raises(ValueError, match='Network drives'):
        replay.local_path(tmp_path / 'file.mp4')


@pytest.mark.skipif(os.name != 'nt', reason='Windows path namespaces')
def test_local_extended_paths(tmp_path, monkeypatch):
    import ctypes
    import stat
    from walkthrough import replay

    movie = tmp_path / 'take.mp4'
    movie.touch()
    assert replay.local_path('\\\\?\\' + str(movie)).samefile(movie)
    long_path = Path('\\\\?\\' + str(tmp_path)) / ('a' * 130) / ('b' * 130) / movie.name
    assert replay.local_path(long_path) == long_path
    volume = ctypes.create_unicode_buffer(64)
    assert ctypes.windll.kernel32.GetVolumeNameForVolumeMountPointW(tmp_path.anchor, volume, len(volume))
    folder = volume.value + str(tmp_path.relative_to(tmp_path.anchor))
    assert replay.local_path(Path(folder) / movie.name).samefile(movie)

    # A junction can return the volume name directly, even for a drive with a letter.
    link = tmp_path / 'mount'
    lstat = Path.lstat
    monkeypatch.setattr(Path, 'lstat', lambda p: argparse.Namespace(st_reparse_tag=stat.IO_REPARSE_TAG_MOUNT_POINT)
                        if p == link else lstat(p))
    monkeypatch.setattr(os, 'readlink', lambda _: folder)
    assert replay.local_path(link / movie.name).samefile(movie)


@pytest.mark.skipif(os.name != 'nt', reason='Windows path namespaces')
def test_extended_paths_preserve_exclusions(tmp_path, monkeypatch):
    from walkthrough import replay, video

    live = tmp_path / 'local' / 'openhouse'
    with pytest.raises(ValueError, match='outside the live'):
        replay._scratch_location(replay.local_path('\\\\?\\' + str(live / 'out')))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('PATH', '\\\\?\\' + str(tmp_path))
    for name in ('ffmpeg.exe', 'ffprobe.exe'):
        (tmp_path / name).touch()
    with pytest.raises(ValueError, match='--ffmpeg'):
        video.tools(None)


@pytest.mark.skipif(os.name != 'nt', reason='Windows path namespaces')
def test_extended_drive_still_checks_mapping(monkeypatch):
    from walkthrough import replay

    roots = []
    monkeypatch.setattr(replay.ctypes.windll.kernel32, 'GetDriveTypeW', lambda root: roots.append(root) or 4)
    monkeypatch.setattr(Path, 'lstat', lambda _: pytest.fail('unexpected file probe'))
    with pytest.raises(ValueError, match='Network drives'):
        replay.local_path(r'\\?\Z:\take.mp4')
    assert roots == ['Z:\\']


@pytest.mark.parametrize('path', [r'\\server\share\take.mp4', r'\\?\UNC\server\share\take.mp4',
                                  r'\\?\Volume{bad}\take.mp4', r'\\?\GLOBALROOT\Device\Mup\take.mp4'])
def test_reject_network_and_device_paths_before_lookup(path, monkeypatch):
    from walkthrough import replay

    def unexpected(*args):
        pytest.fail('unexpected network or device lookup')

    if os.name == 'nt':
        monkeypatch.setattr(replay.ctypes.windll.kernel32, 'GetDriveTypeW', unexpected)
    monkeypatch.setattr(Path, 'lstat', unexpected)
    monkeypatch.setattr(Path, 'resolve', unexpected)
    with pytest.raises(ValueError, match='local disk'):
        replay.local_path(path)


@pytest.mark.skipif(os.name != 'nt', reason='Windows reparse point')
def test_remote_link_rejected_before_following(tmp_path, monkeypatch):
    import stat
    from walkthrough import replay

    link = tmp_path / 'link'
    lstat = Path.lstat

    def inspect(path):
        if path == link:
            return argparse.Namespace(st_reparse_tag=stat.IO_REPARSE_TAG_SYMLINK)
        assert link not in path.parents
        return lstat(path)

    monkeypatch.setattr(Path, 'lstat', inspect)
    monkeypatch.setattr(os, 'readlink', lambda _: r'\\?\UNC\server\media')
    monkeypatch.setattr(Path, 'resolve', lambda _: pytest.fail('unexpected lookup'))
    with pytest.raises(ValueError, match='local disk'):
        replay.local_path(link / 'take.mp4')


def test_ffmpeg_search(tmp_path, monkeypatch):
    from walkthrough import video

    monkeypatch.chdir(tmp_path)
    ext = '.exe' if os.name == 'nt' else ''
    names = ['ffmpeg' + ext, 'ffprobe' + ext]
    relative, installed = tmp_path / 'bin', tmp_path / 'installed'
    relative.mkdir()
    installed.mkdir()
    for folder in (tmp_path, relative):
        for name in names:
            (folder / name).touch()
    path = os.pathsep.join(['', '.', 'bin', str(tmp_path), ''])
    monkeypatch.setenv('PATH', path)
    with pytest.raises(ValueError, match='--ffmpeg'):
        video.tools(None)
    assert video.tools(Path('bin') / names[0]) == tuple(relative / name for name in names)
    monkeypatch.setenv('PATH', path + '"' + str(installed) + '"')
    (installed / names[0]).touch()
    with pytest.raises(ValueError, match='--ffmpeg'):
        video.tools(None)
    (installed / names[1]).touch()
    assert video.tools(None) == tuple(installed / name for name in names)


def test_ffprobe_local_only(tmp_path, monkeypatch):
    from walkthrough import video

    def run(cmd, **kwargs):
        assert cmd[-3:] == ['-protocol_whitelist', 'file,pipe', tmp_path / 'take.mp4']
        assert cmd[cmd.index('-format_whitelist') + 1] == 'mov'
        assert cmd[cmd.index('-enable_drefs') + 1] == '0'
        return argparse.Namespace(returncode=0, stdout=b'{"streams":[{"codec_type":"video","duration":2}]}')

    monkeypatch.setattr(video.subprocess, 'run', run)
    assert video.probe('ffprobe', tmp_path / 'take.mp4', out=tmp_path / 'out') == (120, False)


@pytest.mark.parametrize('kind, suffix', [('video', '.m3u8'), ('video', '.wav'), ('video', '.avi'),
                                          ('audio', '.mp4'), ('audio', '.pls'), ('audio', '.m3u')])
def test_only_self_contained_inputs(kind, suffix, monkeypatch):
    from walkthrough import replay, video

    args = args_for()
    setattr(args, kind, Path('take' + suffix))
    monkeypatch.setattr(replay, '_vrserver_running', lambda: False)
    monkeypatch.setattr(video, 'tools', lambda _: pytest.fail('unexpected media tool lookup'))
    with pytest.raises(ValueError, match=f'self-contained {kind} file'):
        video.run(args)


@pytest.mark.parametrize('suffix, demuxer', [
    ('.MP4', 'mov'), ('.m4v', 'mov'), ('.mov', 'mov'), ('.mkv', 'matroska'), ('.webm', 'matroska'),
    ('.wav', 'wav'), ('.m4a', 'mov'), ('.mp3', 'mp3'), ('.FLAC', 'flac'),
])
def test_matching_demuxers(suffix, demuxer):
    from walkthrough.video_sync import media_input

    source = Path('take' + suffix)
    cmd = media_input(source)
    assert cmd[cmd.index('-format_whitelist') + 1] == demuxer
    assert cmd[-4:] == ['-protocol_whitelist', 'file,pipe', '-i', source]


def test_mp4_and_renamed_playlist(tmp_path):
    from walkthrough import video, video_sync

    try:
        ffmpeg, ffprobe = video.tools(None)
    except ValueError:
        pytest.skip('FFmpeg and FFprobe are required for the media smoke test')
    movie = tmp_path / 'take.mp4'
    subprocess.run([ffmpeg, '-nostdin', '-v', 'error', '-n', '-f', 'lavfi',
                    *video_sync.media_input('color=s=16x16:r=1'), '-frames:v', '2', '-c:v', 'mpeg4', movie],
                   check=True, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    out = tmp_path / 'out'
    assert video.probe(ffprobe, movie, out=out) == (120, False)
    playlist = '#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXT-X-MEDIA-SEQUENCE:0\n#EXTINF:2,\ntake.mp4\n#EXT-X-ENDLIST\n'
    # Some FFmpeg versions also reject HLS by extension. Concat would open take.mp4
    # regardless of the extension if the demuxer allowlist were missing.
    for name, kind, content in [('renamed.mp4', 'video', playlist), ('renamed.m4a', 'audio', playlist),
                                ('concat.mp4', 'video', 'ffconcat version 1.0\nfile take.mp4\n')]:
        path = tmp_path / name
        path.write_text(content, encoding='ascii')
        with pytest.raises(ValueError, match='Playlists') as failure:
            video.probe(ffprobe, path, kind, out=out)
        assert str(tmp_path) not in str(failure.value)
        assert 'FFprobe failed (exit ' in str(failure.value)
        result = subprocess.run([ffmpeg, '-nostdin', '-v', 'error', *video_sync.media_input(path), '-f', 'null', '-'],
                                capture_output=True, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        assert result.returncode != 0
    assert len(list(out.glob('*.ffmpeg-log.txt'))) == 3


@pytest.mark.parametrize('failure', ['zip', 'probe', 'file', 'tool'])
def test_video_cli_errors_keep_input_directory_private(tmp_path, monkeypatch, capsys, failure):
    import sys
    from walkthrough import cli, replay, video

    folder, out = tmp_path / 'private input', tmp_path / 'export'
    folder.mkdir()
    movie, report = folder / 'take.mp4', folder / 'damaged.zip'
    movie.touch()
    report.write_bytes(b'not a zip')
    tool = folder / 'lhtool.exe'
    if failure != 'tool':
        tool.touch()
    raw = str(movie).encode() + b'\r\nbad header\xff\n'

    def probe(*args, **kwargs):
        if failure == 'file':
            raise PermissionError(13, 'Access denied', str(movie))
        return argparse.Namespace(returncode=5 if failure == 'probe' else 0, stderr=raw,
                                  stdout=b'{"streams":[{"codec_type":"video","duration":10}]}')

    for package in ('cv2', 'playwright', 'playwright.sync_api'):
        monkeypatch.setitem(sys.modules, package, argparse.Namespace())
    monkeypatch.setattr(replay, '_vrserver_running', lambda: False)
    monkeypatch.setattr(video, 'tools', lambda _: (None, None))
    monkeypatch.setattr(video.subprocess, 'run', probe)
    assert cli.main(['video', str(movie), '--recording', str(report), '--lhtool', str(tool),
                     '--out', str(out), '--video-start', '2026-01-01 00:00:00']) == 1
    output = capsys.readouterr()
    assert str(tmp_path) not in output.out + output.err
    if failure == 'probe':
        assert output.err == ('walkthrough: FFprobe failed (exit 5). See video.ffmpeg-log.txt. '
                              'Playlists are not supported.\n')
        assert (out / 'video.ffmpeg-log.txt').read_bytes() == raw
    elif failure == 'zip':
        assert output.err == 'walkthrough: Could not read the bug-report zip. Export it again and retry.\n'
        assert not list(out.iterdir())
    elif failure == 'tool':
        assert output.err == f'walkthrough: {replay.WRONG_LHTOOL}\n'
    else:
        assert 'Could not access a file' in output.err


@pytest.mark.parametrize(('stage', 'name'), [
    ('split', 'master'), ('overlay', 'master'), ('alignment', 'alignment'),
    ('motion', 'motion'), ('panel', 'panel'),
])
def test_ffmpeg_failures_keep_raw_stderr_only_in_output(tmp_path, monkeypatch, capsys, stage, name):
    from contextlib import contextmanager
    from walkthrough import video, video_encode, video_render, video_sync

    if stage in ('overlay', 'alignment', 'motion'):
        pytest.importorskip('cv2')
        from walkthrough import video_overlay
    out = tmp_path / 'output'
    out.mkdir()
    existing = out / f'{name}.ffmpeg-log.txt'
    existing.write_bytes(b'first error')
    args = args_for('--out', str(out))
    args.video = tmp_path / 'private' / 'obs.mp4'
    args.audio = tmp_path / 'private' / 'my mix.wav'
    raw = f'{args.video}\r\n{args.audio}'.encode() + b'\xff' * 500

    @contextmanager
    def pipe(command, *, stderr, **kwargs):
        stderr.write(raw)
        yield argparse.Namespace(stdin=BytesIO(), stdout=BytesIO(), wait=lambda: 9)

    monkeypatch.setattr(subprocess, 'Popen', pipe)
    monkeypatch.setattr(subprocess, 'run', lambda *a, **kw: argparse.Namespace(returncode=9, stderr=raw))

    def panel_error(*args, **kwargs):
        raise BrokenPipeError('The panel could not send frames.')

    monkeypatch.setattr(video_render, 'draw', panel_error)
    with video.scratch_folder(out, False) as scratch, pytest.raises(RuntimeError) as failure:
        if stage == 'split':
            video_encode.encode(['ffmpeg', args.video, args.audio, 'master.mp4'], scratch)
        elif stage == 'overlay':
            video_overlay.encode(['ffmpeg', args.video, args.audio, 'master.mp4'], scratch, [])
        elif stage == 'alignment':
            video_overlay.upright_frame(args, 'ffmpeg', 0, 1)
        elif stage == 'motion':
            video_sync.motion('ffmpeg', args, 0, 60)
        else:
            video_render.render('ffmpeg', False, scratch, {}, 0, 60)
    log = out / f'{name}-2.ffmpeg-log.txt'
    assert str(failure.value) == f'FFmpeg failed (exit 9). See {log.name}.'
    assert log.read_bytes() == raw
    assert existing.read_bytes() == b'first error'
    assert set(out.iterdir()) == {log, existing}
    output = capsys.readouterr()
    assert str(tmp_path) not in output.out + output.err


def test_panel_render_failure_precedes_ffmpeg_error(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from walkthrough import video, video_render

    raw = b'Invalid buffer size for frame'

    @contextmanager
    def pipe(command, *, stderr, **kwargs):
        stderr.write(raw)
        yield argparse.Namespace(stdin=BytesIO(), wait=lambda: 69)

    def disconnect(payload, stream, *args, **kwargs):
        stream.write(b'partial frame')
        raise RuntimeError(f'Edge disconnected: {tmp_path}')

    monkeypatch.setattr(subprocess, 'Popen', pipe)
    monkeypatch.setattr(video_render, 'draw', disconnect)
    with video.scratch_folder(tmp_path, False) as scratch, pytest.raises(RuntimeError) as failure:
        video_render.render('ffmpeg', False, scratch, {}, 0, 60)
    assert str(failure.value) == ('The panel renderer (Edge) stopped while rendering. '
                                  'FFmpeg failed (exit 69). See panel.ffmpeg-log.txt.')
    assert (tmp_path / 'panel.ffmpeg-log.txt').read_bytes() == raw


@pytest.mark.parametrize(('stage', 'size', 'got', 'requested'), [
    ('motion', 480 * 270, 1, 2),
    ('motion', 480 * 270 + 5, 1, 100),
    ('alignment', 5, 0, 1),
    ('check', 0, 0, 1),
])
def test_ffmpeg_exit_zero_short_saves_stderr(tmp_path, monkeypatch, stage, size, got, requested):
    import sys
    from walkthrough import video, video_encode, video_sync

    if stage != 'check':
        pytest.importorskip('cv2')
        from walkthrough import video_overlay
    args = args_for('--out', str(tmp_path))
    raw = str(tmp_path / 'private.mp4').encode() + b': File ended prematurely\xff'
    popen = subprocess.Popen

    def short_decode(command, **options):
        assert command[command.index('-frames:v') + 1] == str(requested)
        script = f'import sys\nsys.stderr.buffer.write({raw!r})\nsys.stdout.buffer.write(bytes({size}))'
        return popen([sys.executable, '-B', '-c', script], **options)

    monkeypatch.setattr(subprocess, 'Popen', short_decode)
    with video.scratch_folder(tmp_path, False) as scratch, pytest.raises(RuntimeError) as failure:
        if stage == 'motion':
            video_sync.motion('ffmpeg', args, 0, requested)
        elif stage == 'alignment':
            video_overlay.upright_frame(args, 'ffmpeg', 0, 1)
        else:
            video_encode.finish('ffmpeg', False, scratch, 60, {'check.jpg': tmp_path / 'preview-check.jpg'})
    log = tmp_path / f'{stage}.ffmpeg-log.txt'
    assert str(failure.value) == (f'FFmpeg stopped early (got {got} of {requested} frames); '
                                  f'the video file may be incomplete. Details: {log.name}.')
    assert log.read_bytes() == raw


@pytest.mark.parametrize(('got', 'diagnostic', 'stopped'), [
    (181, b'', False),
    (180, b'', False),
    (181, b'Warning: using default frame rate\n', False),
    (179, b'', True),
    (150, b'', True),
    (181, b'File ended prematurely', True),
    (180, b'frame 180\n[error] Invalid data found\xff', True),
    (182, b'File ended prematurely', False),
])
def test_motion_exit_zero_duration_rounding(tmp_path, monkeypatch, got, diagnostic, stopped):
    from contextlib import contextmanager
    from walkthrough import video_sync

    cv2 = pytest.importorskip('cv2')
    monkeypatch.setattr(cv2, 'calcOpticalFlowFarneback', lambda *args: np.zeros((1, 1, 2)))

    @contextmanager
    def decode(command, *, stderr, **kwargs):
        assert command[command.index('-frames:v') + 1] == '182'
        stderr.write(diagnostic)
        yield argparse.Namespace(stdout=BytesIO(bytes(got * 480 * 270)), wait=lambda: 0)

    monkeypatch.setattr(subprocess, 'Popen', decode)
    args = args_for('--out', str(tmp_path))
    if stopped:
        with pytest.raises(RuntimeError) as failure:
            video_sync.motion('ffmpeg', args, 0, 182)
        log = tmp_path / 'motion.ffmpeg-log.txt'
        assert str(failure.value) == (f'FFmpeg stopped early (got {got} of 182 frames); '
                                      f'the video file may be incomplete. Details: {log.name}.')
        assert log.read_bytes() == diagnostic
    else:
        assert len(video_sync.motion('ffmpeg', args, 0, 182)) == got
        assert not list(tmp_path.glob('*.ffmpeg-log.txt'))


def test_unwritable_log_still_hides_paths_and_reports_exit(tmp_path):
    from walkthrough import video_sync

    blocked = tmp_path / 'file'
    blocked.write_bytes(b'existing')
    message = video_sync.media_error('FFmpeg', 3, str(tmp_path).encode(), blocked, 'master')
    assert message == 'FFmpeg failed (exit 3). Could not save the log in the output folder.'
    assert blocked.read_bytes() == b'existing'


@pytest.mark.parametrize('keep', [False, True])
def test_scratch_ignores_network_temp(tmp_path, monkeypatch, keep):
    from walkthrough import video

    for key in ('TEMP', 'TMP', 'TMPDIR'):
        monkeypatch.setenv(key, r'\\server\share\temp')
    monkeypatch.setattr(video.tempfile, 'gettempdir', lambda: pytest.fail('unexpected temp probe'))
    out = tmp_path / 'subfolder' / 'output'
    with video.scratch_folder(out, keep) as folder:
        assert folder.is_dir() and folder.parent == out and folder.name.startswith('.scratch-')
        (folder/'replay').mkdir()
        for name in ('capture.lhraw', 'roommap.json', 'trace.jsonl'):
            (folder/'replay'/name).write_bytes(b'private')
        (out/'mine').write_bytes(b'existing')
    assert Path(folder).exists() == keep
    assert (out/'mine').read_bytes() == b'existing'
    assert list(out.parent.iterdir()) == [out]


def test_failed_run_discards_only_its_scratch(tmp_path):
    from walkthrough import video
    out = tmp_path/'output'
    with video.scratch_folder(out, True) as kept:
        with pytest.raises(RuntimeError):
            with video.scratch_folder(out, False) as scratch:
                (scratch/'roommap.json').write_bytes(b'private')
                raise RuntimeError
    assert list(out.iterdir()) == [kept]


@pytest.mark.parametrize('fail', [False, True])
def test_local_temp_before_playwright_starts(tmp_path, monkeypatch, fail):
    from contextlib import nullcontext
    from walkthrough.video_render import _driver
    api = pytest.importorskip('playwright.sync_api')
    original = r'\\server\share\temp'
    monkeypatch.setenv('TEMP', original)
    monkeypatch.setenv('TMP', original)
    monkeypatch.delenv('TMPDIR', raising=False)

    def start():
        assert all(os.environ[k] == str(tmp_path) for k in ('TEMP', 'TMP', 'TMPDIR'))
        if fail:
            raise RuntimeError('startup')
        return nullcontext('driver')

    monkeypatch.setattr(api, 'sync_playwright', start)
    if fail:
        with pytest.raises(RuntimeError, match='startup'), _driver(tmp_path):
            pytest.fail('unexpected driver')
    else:
        with _driver(tmp_path) as driver:
            assert driver == 'driver'
    assert os.environ['TEMP'] == os.environ['TMP'] == original and 'TMPDIR' not in os.environ


def test_clock_crosses_midnight():
    from walkthrough.video_sync import clock

    start = clock(Path('recording-20260101-235958.lhraw.gz'), None, 'recording')
    video = clock(Path('2026-01-02 00-00-05.mp4'), None, 'video')
    assert (video - start).total_seconds() == 7
    assert clock(Path('sample.lhraw'), '2026-01-01 23:59:58', 'recording') == start
    with pytest.raises(ValueError, match='--video-start'):
        clock(Path('renamed.mp4'), None, 'video')


@pytest.mark.parametrize('suffix', ['-last.lhraw', '-LAST.lhraw.gz'])
def test_recent_capture_clock_uses_actual_span(suffix):
    from walkthrough.video_sync import clock

    path = Path('recording-20260102-000010' + suffix)
    video = clock(Path('2026-01-01 23-59-59.mp4'), None, 'video')
    start = clock(path, None, 'recording', duration=30.25)
    assert (video - start).total_seconds() == 19.25
    assert clock(path, '2026-01-01 23:59:59', 'recording', duration=30.25) == video
    with pytest.raises(ValueError, match='--recording-start'):
        clock(path, None, 'recording', duration=0)


def test_recent_capture_report_metadata(tmp_path):
    from walkthrough import replay, video_sync

    source, _ = replay_inputs(tmp_path / 'source')
    report = tmp_path / 'renamed.zip'
    with zipfile.ZipFile(report, 'x') as archive:
        archive.write(source, 'recording/renamed.lhraw')
        archive.write(source.parent / 'roommap.json', 'config/roommap.json')
        archive.writestr('info.txt', 'saved 2026-01-02 00:02:00\r\nrecording: recording-20260102-000010-last.lhraw\r\n')
    inputs = replay.intake(report, scratch=tmp_path)
    assert inputs.recording.name == 'renamed.lhraw'
    start = video_sync.clock(Path(inputs.original_name), None, 'recording',
                             duration=replay.capture_duration(inputs.recording))
    assert str(start) == '2026-01-01 23:59:40'


@pytest.mark.parametrize('change', ['size', 'mtime', 'identity', 'missing'])
def test_verify_input_metadata(tmp_path, change):
    from walkthrough import video

    movie = tmp_path / 'take.mp4'
    movie.write_bytes(b'original')
    before = movie.stat().st_mtime_ns
    sources = video.Sources(video=movie)
    if change == 'size':
        movie.write_bytes(b'longer than before')
        os.utime(movie, ns=(before, before))
    elif change == 'mtime':
        os.utime(movie, ns=(before, before + 2_000_000_000))
    elif change == 'identity':
        replacement = tmp_path / 'replacement.mp4'
        replacement.write_bytes(b'replaced')
        os.utime(replacement, ns=(before, before))
        replacement.replace(movie)
    else:
        movie.unlink()
    with pytest.raises(ValueError, match='An input file changed during the export'):
        sources.verify()


def test_approval_checks_never_reopen_inputs(tmp_path, monkeypatch):
    from walkthrough import video

    recording = tmp_path / 'take.lhraw'
    recording.write_bytes(b'capture')
    sources = video.Sources(recording=recording, capture=recording)
    reads = []
    original = Path.open

    def count_reads(path, *args, **kwargs):
        reads.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, 'open', count_reads)
    sources.hash_inputs()
    sources.verify()
    sources.hash_inputs()
    sources.verify()
    assert reads == [recording]
    assert sources.hashes['recording'] == sources.hashes['capture'] == hashlib.sha256(b'capture').hexdigest()


@pytest.mark.parametrize(('failure', 'message'), [
    ('coverage', 'does not cover'), ('zero duration', 'does not cover'),
    ('long cut', 'does not cover'),
    ('cut', '--end must be after'), ('output', 'already exists'),
])
def test_invalid_overlay_stops_before_hashing(tmp_path, monkeypatch, failure, message):
    pytest.importorskip('cv2')
    pytest.importorskip('scipy')
    from walkthrough import replay, video

    capture, tool = replay_inputs(tmp_path / 'source')
    out = tmp_path / 'output'
    args = args_for('--style', 'overlay', '--preview', '--guided', '--out', str(out), '--lhtool', str(tool),
                    '--video-start', '2026-01-01 00:00:00', '--recording-start', '2026-01-01 00:00:00')
    args.recording = capture
    args.video = tmp_path / 'movie.mp4'
    args.video.touch()
    total = 600
    if failure == 'coverage':
        args.video_start = '2026-01-01 01:00:00'
    elif failure == 'long cut':
        args.preview = False
        total = 70 * video.FPS
        args.recording_start = '2026-01-01 00:00:05.700'  # -5 s after the OBS adjustment
        monkeypatch.setattr(replay, 'capture_duration', lambda _, **__: 60)
    elif failure == 'zero duration':
        args.end = 3
        monkeypatch.setattr(replay, 'capture_duration', lambda _, **__: 0)
    elif failure == 'cut':
        args.start, args.end = 5, 2
    else:
        out.mkdir()
        (out / 'preview-marks.json').touch()
    monkeypatch.setattr(replay, '_vrserver_running', lambda: False)
    monkeypatch.setattr(video, 'tools', lambda _: (None, None))
    monkeypatch.setattr(video, 'probe', lambda *a, **kw: (total, False))
    monkeypatch.setattr(video, 'digest', lambda path: pytest.fail('unexpected input hash'))
    monkeypatch.setattr(replay, 'run', lambda *a, **kw: pytest.fail('unexpected replay'))
    with pytest.raises(ValueError, match=message):
        video.run(args)


@pytest.mark.parametrize(('end', 'fits'), [(64, False), (60 + 1 / 60, False), (60, True), (59, True)])
def test_overlay_cut_length_before_hashing(tmp_path, monkeypatch, end, fits):
    from unittest.mock import Mock
    pytest.importorskip('cv2')
    pytest.importorskip('scipy')
    from walkthrough import replay, video, video_sync

    capture, tool = replay_inputs(tmp_path / 'source')
    # The clock guess is -2 s after the OBS adjustment, within the endpoint tolerance.
    args = args_for('--style', 'overlay', '--guided', '--end', str(end),
                    '--out', str(tmp_path / 'output'), '--lhtool', str(tool),
                    '--video-start', '2026-01-01 00:00:00', '--recording-start', '2026-01-01 00:00:02.700')
    args.recording = capture
    args.video = tmp_path / 'movie.mp4'
    args.video.touch()
    digest = Mock(wraps=video.digest)
    run = Mock(side_effect=RuntimeError('reached replay'))
    monkeypatch.setattr(replay, '_vrserver_running', lambda: False)
    monkeypatch.setattr(video, 'tools', lambda _: (None, None))
    monkeypatch.setattr(video, 'probe', lambda *a, **kw: (64 * video.FPS, False))
    monkeypatch.setattr(replay, 'capture_duration', lambda _, **__: 60)
    monkeypatch.setattr(video, 'digest', digest)
    monkeypatch.setattr(replay, 'run', run)
    if fits:
        with pytest.raises(RuntimeError, match='reached replay'):
            video.run(args)
        digest.assert_any_call(args.video)
    else:
        with pytest.raises(ValueError) as failure:
            video.run(args)
        assert str(failure.value) == video_sync.COVERAGE
        digest.assert_not_called()
        run.assert_not_called()


@pytest.mark.parametrize(('size', 'expected'), [
    (1_000_000_000, ''),
    (1_000_000_001, 'Hashing the video (1.0 GB) for the camera file...\n'),
    (12_500_000_000, 'Hashing the video (12.5 GB) for the camera file...\n'),
])
def test_large_video_progress_precedes_single_hash(tmp_path, monkeypatch, capsys, size, expected):
    from walkthrough import replay, video

    movie = tmp_path / 'private.mp4'
    movie.touch()
    monkeypatch.setattr(replay, 'file_signature', lambda info: (info.st_dev, info.st_ino, size, info.st_mtime_ns))
    reads = []

    def digest(path):
        assert capsys.readouterr().out == expected
        reads.append(path)
        return 'hash'

    monkeypatch.setattr(video, 'digest', digest)
    sources = video.Sources(video=movie)
    sources.hash_inputs()
    sources.hash_inputs()
    assert reads == [movie]
    assert capsys.readouterr().out == ''


@pytest.mark.parametrize('kind', ['adjacent', 'saved', 'linked', 'zip'])
def test_overlay_hashes_each_source_once_and_runs_original_tools(tmp_path, monkeypatch, kind):
    pytest.importorskip('cv2')
    pytest.importorskip('scipy')
    from walkthrough import replay, video, video_overlay, video_sync

    capture, tool = replay_inputs(tmp_path / 'source')
    room = capture.with_name('roommap.json')
    source = capture
    live = kind in ('saved', 'linked')
    if live:
        source = tmp_path / 'session.lhraw'
        source.write_bytes(capture.read_bytes())
        capture = source
        saved = replay._real_room() / 'roommap.json'
        saved.parent.mkdir(parents=True)
        saved.write_bytes(room.read_bytes())
        if kind == 'linked':
            source.with_name('roommap.json').hardlink_to(saved)
            assert replay.intake(source).room_note is None
        room = saved
    elif kind == 'zip':
        source = tmp_path / 'take.zip'
        with zipfile.ZipFile(source, 'x') as archive:
            archive.write(capture, 'recording/' + capture.name)
            archive.write(room, 'config/roommap.json')
    movie, sound = tmp_path / 'take.mp4', tmp_path / 'sound.wav'
    movie.write_bytes(b'original video')
    sound.write_bytes(b'original audio')
    points = tmp_path / 'points.json'
    points.write_text(json.dumps([[i, 'head', 1, 2] for i in range(12)]))
    ffmpeg = tmp_path / 'ffmpeg.exe'
    ffmpeg.write_bytes(b'fake')
    ffprobe = tmp_path / 'ffprobe.exe'
    ffprobe.write_bytes(b'probe')
    files = dict(video=movie, audio=sound, recording=source, capture=capture, room=room,
                 points=points, ffmpeg=ffmpeg, ffprobe=ffprobe, lhtool=tool)
    expected = {k: hashlib.sha256(p.read_bytes()).hexdigest() for k, p in files.items()}
    hashes, probes, commands = [], [], []
    digest, run_session = video.digest, replay._run_session
    room_reads = []
    original_open = Path.open

    def count_room_reads(path, mode='r', *args, **kwargs):
        if live and 'r' in mode and path.name == room.name and path.samefile(room):
            room_reads.append(path)
        return original_open(path, mode, *args, **kwargs)

    def count_hash(path):
        hashes.append(path)
        return digest(path)

    def check_command(command, *args):
        commands.append(command)
        return run_session(command, *args)

    def probe(executable, path, kind='video', *, out):
        probes.append((executable, path))
        return 600, False

    def alignment(args, executable, *unused):
        assert (executable, args.video, args.audio) == (ffmpeg, movie, sound)
        if live:
            # An unrelated edit after replay must not invalidate the copied map.
            room.write_bytes(b'changed after replay')
        return b'picture'

    monkeypatch.setattr(Path, 'open', count_room_reads)
    monkeypatch.setattr(video, 'digest', count_hash)
    monkeypatch.setattr(replay, '_run_session', check_command)
    monkeypatch.setattr(replay, '_vrserver_running', lambda: False)
    monkeypatch.setattr(video, 'probe', probe)
    monkeypatch.setattr(video.video_tracking, 'panel', lambda *a, **kw: (dict(frames=1000, tracks=[]), None, 0))
    monkeypatch.setattr(video_sync, 'align', lambda *args: 0)
    fit = dict(excluded=[], held_out_px=1., per_role_px={}, median_px=1., p90_px=2., correction_seconds=0.)
    monkeypatch.setattr(video_overlay, 'projected', lambda *a: (fit, None, None))
    monkeypatch.setattr(video_overlay, 'alignment', alignment)
    out = tmp_path / 'out'
    args = args_for('--style', 'overlay', '--points', str(points), '--fit-only', '--audio', str(sound),
                    '--ffmpeg', str(ffmpeg), '--lhtool', str(tool), '--out', str(out),
                    '--video-start', '2026-01-01 00:00:00', '--recording-start', '2026-01-01 00:00:00')
    args.video, args.recording = movie, source
    video.run(args)
    assert len(room_reads) == int(live)
    assert len(hashes) == len(set(hashes)) == len(set(files.values())) - len(room_reads)
    assert probes == [(ffprobe, movie), (ffprobe, sound)]
    assert len(commands) == 1 and commands[0][1] == str(tool)
    assert (out / 'overlay-alignment.jpg').read_bytes() == b'picture'
    assert json.loads((out / 'overlay-camera.json').read_bytes())['inputs_sha256'] == expected


@pytest.mark.parametrize('change', ['probe', 'encode'])
def test_split_checks_inputs_before_delivery(tmp_path, monkeypatch, change):
    import sys
    from walkthrough import replay, video, video_encode, video_render

    # All media work is stubbed. Keep this test usable without the video extra.
    for package in ('cv2', 'playwright', 'playwright.sync_api'):
        monkeypatch.setitem(sys.modules, package, argparse.Namespace())
    capture, tool = replay_inputs(tmp_path / 'source')
    movie, out = tmp_path / 'take.mp4', tmp_path / 'out'
    movie.write_bytes(b'video')
    ffmpeg, ffprobe = tmp_path / 'ffmpeg.exe', tmp_path / 'ffprobe.exe'
    ffmpeg.touch()
    ffprobe.touch()
    args = args_for('--ffmpeg', str(ffmpeg), '--lhtool', str(tool), '--out', str(out),
                    '--video-start', '2026-01-01 00:00:00', '--recording-start', '2026-01-01 00:00:00')
    args.video, args.recording = movie, capture
    monkeypatch.setattr(replay, '_vrserver_running', lambda: False)

    def probe(executable, path, *, out):
        assert executable == ffprobe and path == movie
        if change == 'probe':
            executable.write_bytes(b'updated')
        return 600, False

    monkeypatch.setattr(video, 'probe', probe)
    monkeypatch.setattr(video.video_tracking, 'panel', lambda *a, **kw: (dict(frames=1000), None, 0))
    monkeypatch.setattr(video.video_sync, 'align', lambda *a: 0)
    monkeypatch.setattr(video_render, 'render', lambda *a: 'panel.mp4')
    monkeypatch.setattr(video_encode, 'has_nvenc', lambda *a: False)

    def encode(command, scratch):
        assert command[0] == ffmpeg
        if video_encode.SHARE in command:
            (scratch / video_encode.SHARE).write_bytes(b'encoded')
        (scratch / command[-1]).write_bytes(b'encoded')
        if change == 'encode' and command[-1] == 'check.jpg':
            movie.write_bytes(b'changed')

    monkeypatch.setattr(video_encode, 'encode', encode)
    with pytest.raises(ValueError, match='An input file changed during the export'):
        video.run(args)
    assert not list(out.iterdir())


@pytest.mark.parametrize('delta', [-2, 0, 2])
def test_video_replay_compares_original_saved_room_time(tmp_path, monkeypatch, capsys, delta):
    from walkthrough import replay, video

    monkeypatch.setattr(replay, '_vrserver_running', lambda: False)
    original, tool = replay_inputs(tmp_path / 'source')
    capture = tmp_path / 'session.lhraw'
    capture.write_bytes(original.read_bytes())
    room = replay._real_room() / 'roommap.json'
    room.parent.mkdir(parents=True)
    room.write_bytes(original.with_name('roommap.json').read_bytes())
    timestamp = 1_700_000_000
    os.utime(capture, (timestamp, timestamp))
    os.utime(room, (timestamp, timestamp + delta))
    with video.scratch_folder(tmp_path / 'out', False) as scratch:
        inputs = replay.intake(capture, scratch=scratch)
        result = replay.run(inputs, scratch, lhtool=tool, video_window=(1., 25.))
        assert result.trace.is_file()
    output = capsys.readouterr()
    assert output.err.splitlines() == ([replay.NEWER_ROOM_WARNING] if delta > 0 else [])
    assert (replay.SAVED_ROOM_NOTE in output.out) == (delta <= 0)


def test_cli_reports_tool_error_before_cleanup(tmp_path, monkeypatch, capsys):
    import sys
    from walkthrough import cli, replay, video

    capture, tool = replay_inputs(tmp_path / 'source')
    movie = tmp_path / '2026-01-01 23-59-50.mp4'
    movie.touch()
    report = tmp_path / 'session.zip'
    with zipfile.ZipFile(report, 'x') as archive:
        archive.write(capture, 'recording/recording-20260102-000010-last.lhraw')
        archive.write(capture.parent / 'roommap.json', 'config/roommap.json')
    errors = []

    clear = video._clear_scratch

    def observe_cleanup(folder, temporary):
        assert folder.parent == tmp_path/'out'
        assert list(folder.glob('intake-*/roommap.json'))
        errors.append(capsys.readouterr().err)
        clear(folder, temporary)
        assert not folder.exists()

    def fail(*args, **kwargs):
        assert kwargs['duration'] == 30
        assert kwargs['replay_priority'] == 'fast'
        assert kwargs['video_window'] == (0, 35.7)
        assert not kwargs['keep_scratch']
        raise replay.LHToolError('lhtool stopped with an error (exit 1). '
                                 'Check the recording, room map and openhouse version.')

    for package in ('cv2', 'playwright', 'playwright.sync_api'):
        monkeypatch.setitem(sys.modules, package, argparse.Namespace())
    monkeypatch.setattr(replay, '_vrserver_running', lambda: False)
    monkeypatch.setattr(video, '_clear_scratch', observe_cleanup)
    monkeypatch.setattr(video, 'tools', lambda _: (None, None))
    monkeypatch.setattr(video, 'probe', lambda *a, **kw: (600, False))
    monkeypatch.setattr(replay, 'run', fail)
    assert cli.main(['video', str(movie), '--recording', str(report), '--lhtool', str(tool),
                     '--out', str(tmp_path / 'out'), '--replay-priority', 'fast']) == 1
    assert errors == ['walkthrough: lhtool stopped with an error (exit 1). '
                      'Check the recording, room map and openhouse version.\n']
    assert not capsys.readouterr().err


@pytest.mark.parametrize('lag', [-127, 0, 65])
def test_synthetic_sync(lag):
    from walkthrough.video_sync import correlate

    rng = np.random.default_rng(7)
    speed = rng.uniform(size=3500)
    motion = speed[800 + lag:2600 + lag] + rng.normal(0, .02, 1800)
    match = correlate(motion, speed, 800)
    # The two signals include independent noise and different filter edges.
    assert match.offset == lag and match.score > .95 and not match.weak


def test_ambiguous_and_edge_sync():
    from walkthrough.video_sync import correlate

    signal = np.tile(np.arange(30.), 100)
    assert correlate(signal[600:2400], signal, 600).weak
    signal = np.random.default_rng(8).uniform(size=3000)
    assert correlate(signal[950:2750], signal, 600).weak


def test_accept_sync_cannot_override_coverage(monkeypatch):
    from walkthrough import video_sync

    args = args_for()
    monkeypatch.setattr(video_sync, 'motion', lambda *a: np.zeros(800))
    positions = np.zeros((2, 1600, 3))

    def align(end):
        return video_sync.align(args, 'ffmpeg', 0, 800, 400, positions, 0, end)

    with pytest.raises(ValueError, match='--accept-sync'):
        align(800)
    args.accept_sync = True
    assert align(800) == 400
    with pytest.raises(ValueError, match='does not cover'):
        align(1201)


def test_role_fallback_and_partial_links(capsys):
    from walkthrough.video_tracking import labels, links

    roles = {'a': dict(guess='waist', confidence=.9), 'b': dict(guess='waist', confidence=.1),
             'c': dict(guess='unknown', confidence=.05), 'd': dict(guess='left foot', confidence=.6)}
    result = labels(roles)
    assert result == {'a': 'waist', 'b': 'Tracker 1', 'c': 'Tracker 2', 'd': 'left foot'}
    assert links(list(result.values())) == [(0, 1)]
    errors = capsys.readouterr().err.splitlines()
    assert len(errors) == 2 and 'without a unique body role' in errors[0] and 'Tracker 1' in errors[0]


def test_competing_joint_guesses():
    from walkthrough.video_tracking import _resolve_pairs

    def row(name, down, right):
        return dict(guess=name, evidence=dict(below_head_m=down, right_m=right))

    roles = {0: row('foot', 1.45, .2), 1: row('left foot', 1.4, -.1),
             2: row('foot', 1., .1), 3: row('left foot', 1.06, -.2),
             4: row('elbow', .26, 0), 5: row('left elbow', .36, -.2),
             6: row('right elbow', .35, .25), 7: row('left elbow', .6, -.1)}
    _resolve_pairs(roles)
    assert [r['guess'] for r in roles.values()] == [
        'right foot', 'left foot', 'right knee', 'left knee', 'chest', 'left elbow', 'right elbow', 'waist']


@pytest.mark.parametrize('bluetooth', [[], [dict(serial=1), dict(serial=2)]])
def test_channel_or_number(bluetooth):
    from walkthrough.video_tracking import stations

    pose = dict(position=[1, 2, 1], orientation=[1, 0, 0, 0])
    room = dict(rooms=[dict(bases=[dict(serial=1, pose=pose), dict(serial=2, pose=pose)])],
                bluetooth=bluetooth)
    bases, _ = stations(room, [b'{"base":1,"channel":7}'])
    assert [b['label'] for b in bases] == ['Ch 7', 'Station 2']
    assert 'serial' not in json.dumps(bases)
    repeated, _ = stations(room, [b'{"base":1,"channel":7}', b'{"base":2,"channel":7}'])
    assert [b['label'] for b in repeated] == ['Station 1', 'Station 2']


def test_mixed_letter_numeric_and_unknown_channels():
    from walkthrough.video_tracking import stations

    pose = dict(position=[1, 2, 1], orientation=[1, 0, 0, 0])
    values = ['c', 'A', 'b', '12', 3, 'unknown', {}, 17]
    room = dict(rooms=[dict(bases=[dict(serial=i, pose=pose) for i in range(len(values))])])
    events = [json.dumps(dict(base=i, channel=ch)).encode() for i, ch in enumerate(values)]
    bases, _ = stations(room, events)
    assert [b['label'] for b in bases] == [
        'Ch 3', 'Ch 12', 'Ch A', 'Ch b', 'Ch c', 'Station 6', 'Station 7', 'Station 8']


def test_loss_uses_pose_clock_and_keeps_missing_light_orange():
    from walkthrough.video_tracking import _sample

    poses = np.array([[t, t != .05, t, 1, 1, 1, 0, 0, 0] for t in [0., .05, .15]])
    positions, _, lit = _sample(poses, np.arange(10) / 60)
    assert lit[0] and not lit[3] and not lit[6] and lit[-1]
    assert positions[6, 0] == pytest.approx(.1)


def test_zip_replay_to_anonymous_panel(tmp_path, monkeypatch):
    from walkthrough import replay, video_tracking

    monkeypatch.setattr(replay, '_vrserver_running', lambda: False)
    capture, tool = replay_inputs(tmp_path / 'source')
    report = tmp_path / 'report.zip'
    with zipfile.ZipFile(report, 'x') as archive:
        archive.write(capture, 'recording/recording-20260101-010000.lhraw')
        archive.write(capture.parent / 'roommap.json', 'config/roommap.json')
    inputs = replay.intake(report, scratch=tmp_path)
    result = replay.run(inputs, tmp_path, lhtool=tool, video_window=(1., 25.))
    data, positions, origin = video_tracking.panel(inputs.recording, result, 1., 25.)
    assert origin == 60 and positions.shape == (2, 1440, 3)
    assert data['stations'][0]['label'] == 'Ch 1'
    assert not any(name in json.dumps(data) for name in (*DEVICES, STATION, 'serial'))
    with pytest.raises(ValueError, match='does not cover'):
        replay.run(inputs, tmp_path, lhtool=tool, video_window=(45., 60.))


@pytest.mark.installed_programs
@pytest.mark.parametrize('start', [17, 91])
def test_odd_cut_uses_same_source_image_as_full_video(tmp_path, start):
    """A held 30 fps frame must survive a cut halfway into its display time."""
    import shutil
    from walkthrough import video_sync

    pytest.importorskip('cv2')
    from walkthrough import video_overlay

    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg:
        pytest.skip('FFmpeg unavailable')
    args = args_for('--rotate', 'none')
    args.video = tmp_path / 'clock.mp4'
    source = np.zeros((60, 32, 18), np.uint8)
    source[1::2] = 220
    subprocess.run([ffmpeg, '-nostdin', '-n', '-loglevel', 'error', '-f', 'rawvideo', '-pixel_format', 'gray',
                    '-video_size', '18x32', '-framerate', '30', '-i', 'pipe:0', '-c:v', 'mpeg4', args.video],
                   input=source.tobytes(), check=True, creationflags=video_sync.NO_WINDOW)
    expected = video_overlay.upright_frame(args, ffmpeg, 0, start)
    actual = video_overlay.upright_frame(args, ffmpeg, start, 0)
    assert np.array_equal(expected, actual)
    assert not np.array_equal(actual, video_overlay.upright_frame(args, ffmpeg, start, 1))


@pytest.mark.installed_programs
@pytest.mark.parametrize('start', [0, 17, 91])
def test_embedded_audio_discards_video_preroll(start):
    import shutil
    from walkthrough import video_encode, video_sync

    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg:
        pytest.skip('FFmpeg unavailable')
    # Sample index 800 is exactly one 60 Hz tick after the selected cut.
    pcm = np.zeros(96000, dtype='<i2')
    pcm[800 * (min(start, 60) + 1)] = 123
    command = [ffmpeg, '-nostdin', '-loglevel', 'error', '-f', 's16le', '-ar', '48000',
               '-ac', '1', '-i', 'pipe:0', *video_encode.source_audio(True, start), '-f', 's16le', 'pipe:1']
    result = subprocess.check_output(command, input=pcm.tobytes(), creationflags=video_sync.NO_WINDOW)
    assert np.flatnonzero(np.frombuffer(result, dtype='<i2')).tolist() == [800]


def test_master_command():
    from walkthrough.video_encode import master_command

    args = args_for('--logo', 'logo.png', '--audio', 'track.wav', '--rotate', 'ccw',
                    '--top-zoom', '1.25', '--label', "100%: it's a test")
    cmd = master_command(args, 'ffmpeg', False, 'panel.mp4', 120, 1020, True)
    assert cmd[cmd.index('-movie_timescale') + 1] == '48000'
    assert cmd.count('-i') == 4
    formats = [cmd[i + 1] for i, arg in enumerate(cmd) if arg == '-format_whitelist']
    assert formats[:3] == ['mov', 'mov', 'wav'] and 'png_pipe' in formats[3].split(',')
    for index, arg in enumerate(cmd):
        if arg == '-i':
            assert cmd[index - 2:index] == ['-protocol_whitelist', 'file,pipe']
    graph = cmd[cmd.index('-filter_complex') + 1]
    assert 'vstack' in graph and 'transpose=2' in graph and 'scale=-2:2400' in graph
    assert 'title.txt' in graph and '[3:v:0]' in graph and 'badge' in graph
    assert 'expansion=none' in graph and args.label not in graph
    assert '2:a:0' in cmd and cmd.count('-ss') == 2 and 'libx265' in cmd and '-n' in cmd
    assert cmd[cmd.index('-r') + 1] == '60' and '2160:1920' in graph
    cmd = master_command(args_for(), 'ffmpeg', True, 'panel.mp4', 0, 600, False)
    assert '-an' in cmd and 'hevc_nvenc' in cmd
    graph = cmd[cmd.index('-filter_complex') + 1]
    assert 'overlay' not in graph and 'title.txt' not in graph


@pytest.mark.parametrize('style', ['split', 'overlay'])
@pytest.mark.parametrize('start, seek, frames, sound', [(0, 0., 0, None), (17, 0., 17, .283333333), (91, 31 / 60, 60, 1.)])
def test_exported_video_drops_the_extra_second_everywhere(style, start, seek, frames, sound):
    """Reading starts up to a second early. Picture and sound must both leave out exactly that part again."""
    args = args_for()
    if style == 'split':
        from walkthrough.video_encode import master_command
        cmd = master_command(args, 'ffmpeg', False, 'panel.mp4', start, start + 600, True)
    else:
        pytest.importorskip('cv2')
        from walkthrough.video_overlay import master_command
        cmd = master_command(args, 'ffmpeg', False, start, start + 600, True)
    assert float(cmd[cmd.index('-ss') + 1]) == pytest.approx(seek, abs=1e-6)
    graph = cmd[cmd.index('-filter_complex') + 1]
    assert graph.startswith(f'[0:v:0]fps=60,trim=start_pts={frames},') and graph.count('trim=start_pts') == 1
    assert ('-af' in cmd) == (sound is not None)
    if sound is not None:
        assert cmd[cmd.index('-af') + 1] == f'atrim=start={sound:.9f},asetpts=PTS-{frames}/(60*TB)'


@pytest.mark.installed_programs
@pytest.mark.parametrize('start', [17, 91])
def test_sync_measures_the_same_seconds_as_the_cut(tmp_path, start):
    """The picture moves from one moment on. A cut must find that moment just as much earlier as the cut starts."""
    import shutil
    from walkthrough import video_sync

    pytest.importorskip('cv2')
    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg:
        pytest.skip('FFmpeg unavailable')
    args = args_for()
    args.video, args.out, args.cancel = tmp_path / 'move.mp4', tmp_path, None
    y, x = np.mgrid[:270, :480]
    still = np.where((x // 40 + y // 40) % 2, 200, 40).astype(np.uint8)
    source = np.repeat(still[None], 240, 0)
    for i in range(150, 240):  # one part moves, the rest of the room stands still
        source[i, 60:200, 100:380] = np.roll(still, 6 * (i - 149), 1)[60:200, 100:380]
    subprocess.run([ffmpeg, '-nostdin', '-n', '-loglevel', 'error', '-f', 'rawvideo', '-pixel_format', 'gray',
                    '-video_size', '480x270', '-framerate', '60', '-i', 'pipe:0', '-c:v', 'mpeg4', '-q:v', '2', args.video],
                   input=source.tobytes(), check=True, creationflags=video_sync.NO_WINDOW)
    begins = [int(np.argmax(np.asarray(video_sync.motion(ffmpeg, args, first, 240 - first)) > 1)) for first in (0, start)]
    assert begins[0] == 150 and begins[1] == 150 - start


@pytest.mark.parametrize('hardware, codec', [(True, 'h264_nvenc'), (False, 'libx264')])
@pytest.mark.parametrize('name, size', [('share-1080.mp4', '1080:1920'), ('x-web.mp4', '1062:1888')])
def test_share_command(hardware, codec, name, size):
    from walkthrough.video_encode import share_command

    cmd = share_command('ffmpeg', hardware, name, 140 * 60)
    assert float(cmd[cmd.index('-t') + 1]) == 140.
    assert cmd[-1] == name and '-n' in cmd
    assert cmd[cmd.index('-i') - 2:cmd.index('-i') + 2] == ['-protocol_whitelist', 'file,pipe', '-i', 'master.mp4']
    assert f'fps=30,scale={size}:' in cmd[cmd.index('-vf') + 1]
    for key, expected in [('-c:v', codec), ('-maxrate', '16M'), ('-b:v', '12M'), ('-bufsize', '16M'),
                          ('-pix_fmt', 'yuv420p'), ('-c:a', 'aac'), ('-b:a', '192k'), ('-ac', '2')]:
        assert cmd[cmd.index(key) + 1] == expected


@pytest.mark.installed_programs
def test_early_audio_offset_survives_a_share_encode(tmp_path):
    import shutil
    from walkthrough import video_encode, video_sync

    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg:
        pytest.skip('FFmpeg unavailable')
    # Quarter-second stream offset, one test impulse 800 samples into the stream.
    pcm = np.zeros(12000, dtype='<i2')
    pcm[800] = 29000
    subprocess.run([ffmpeg, *video_encode.COMMON, '-f', 'lavfi', '-i', 'color=s=32x32:r=60:d=0.5',
                    '-itsoffset', '0.25', '-f', 's16le', '-ar', '48000', '-ac', '1', '-i', 'pipe:0',
                    '-c:v', 'mpeg4', '-c:a', 'aac', '-movie_timescale', '48000', 'master.mp4'],
                   input=pcm.tobytes(), check=True, cwd=tmp_path, creationflags=video_sync.NO_WINDOW)
    video_encode.encode(video_encode.share_command(ffmpeg, False, video_encode.SHARE, 30), tmp_path)
    audio = subprocess.check_output([ffmpeg, *video_encode.COMMON, '-i', video_encode.SHARE, '-vn',
                                     '-af', 'aresample=async=1:first_pts=0', '-ac', '1', '-f', 's16le', 'pipe:1'],
                                    cwd=tmp_path, creationflags=video_sync.NO_WINDOW)
    assert np.argmax(np.abs(np.frombuffer(audio, dtype='<i2'))) == 12800


@pytest.mark.parametrize('hardware, jobs', [(False, 1), (True, 2)])
def test_two_share_copies_decode_once_on_cpu(tmp_path, monkeypatch, hardware, jobs):
    from walkthrough import video_encode as ve

    calls = []

    def encode(cmd, scratch):
        if cmd[-1] == 'check.jpg':
            return
        calls.append(cmd)
        for name in (ve.SHARE, ve.X_WEB):
            if name in cmd:
                (scratch / name).write_bytes(b'encoded')

    monkeypatch.setattr(ve, 'encode', encode)
    monkeypatch.setattr(ve, 'deliver', lambda *a, **kw: None)
    ve.finish('ffmpeg', hardware, tmp_path, 60, ve.outputs(tmp_path / 'out', 'split', 60))
    assert len(calls) == jobs
    assert all(cmd.count('master.mp4') == 1 for cmd in calls)
    assert all(sum(cmd.count(name) for cmd in calls) == 1 for name in (ve.SHARE, ve.X_WEB))
    assert sum(cmd.count('-t') for cmd in calls) == 2


def test_x_duration_boundary(tmp_path, capsys):
    from walkthrough.video_encode import outputs

    short = outputs(tmp_path, 'preview', 140 * 60)
    assert short['x-web.mp4'].name == 'preview-x-web.mp4'
    assert not capsys.readouterr().err
    long = outputs(tmp_path, 'split', 140 * 60 + 1)
    assert 'x-web.mp4' not in long and long['share-1080.mp4'].name == 'split-share-1080.mp4'
    assert '140-second' in capsys.readouterr().err


@pytest.fixture
def delivery(tmp_path):
    from walkthrough import video_encode

    scratch = tmp_path / 'scratch'
    scratch.mkdir()
    targets = video_encode.outputs(tmp_path / 'out', 'split', 600)
    for name in targets:
        (scratch / name).write_bytes(name.encode())
    return scratch, targets


def test_delivery_low_space(delivery, monkeypatch):
    from walkthrough import replay, video_encode

    scratch, targets = delivery
    monkeypatch.setattr(video_encode.shutil, 'disk_usage', lambda _: argparse.Namespace(free=1))
    with pytest.raises(replay.InsufficientSpace, match='scratch'):
        video_encode.check_space(scratch, targets, 600)
    with pytest.raises(replay.InsufficientSpace, match='Video output'):
        video_encode.deliver(scratch, targets)
    assert not list(targets['master.mp4'].parent.iterdir())


def test_copy_interrupted_then_retry(delivery, monkeypatch):
    from walkthrough import video_encode

    scratch, targets = delivery
    out = targets['master.mp4'].parent

    def fail_late(reader, writer):
        assert Path(writer.name).parent == out
        writer.write(reader.read(3))
        if Path(reader.name).name == 'check.jpg':
            raise OSError('disk full')

    with monkeypatch.context() as patch:
        patch.setattr(video_encode.shutil, 'copyfileobj', fail_late)
        with pytest.raises(OSError, match='disk full'):
            video_encode.deliver(scratch, targets)
    assert not list(out.iterdir())
    video_encode.deliver(scratch, targets)
    assert set(out.iterdir()) == set(targets.values())
    for name, path in targets.items():
        assert path.read_bytes() == (scratch / name).read_bytes()


def test_delivery_race_never_replaces_file(delivery, monkeypatch):
    from walkthrough import video_encode

    scratch, targets = delivery
    winner = targets['master.mp4']
    publish = video_encode._publish

    def race(staged, target):
        assert staged.parent == target.parent and staged.read_bytes() == b'master.mp4'
        with target.open('xb') as other:
            other.write(b'already here')
        publish(staged, target)

    monkeypatch.setattr(video_encode, '_publish', race)
    with pytest.raises(FileExistsError):
        video_encode.deliver(scratch, targets)
    assert winner.read_bytes() == b'already here'
    assert list(winner.parent.iterdir()) == [winner]
    with pytest.raises(ValueError, match='already exists'):
        video_encode.outputs(winner.parent, 'split', 600)


def test_panel_assets_bundled():
    from walkthrough import video_render

    root = Path(video_render.__file__).parent
    for file, _ in video_render.ASSETS.values():
        assert (root / file).is_file()
    assert (root / 'vendor/LICENSE-three.txt').is_file()
    js = (root / 'panel.js').read_text(encoding='ascii')
    assert "from './vendor/three.module.min.js'" in js and 'https://' not in js


@pytest.mark.skipif(os.name != 'nt', reason='The video beta uses Edge on Windows')
@pytest.mark.installed_programs
def test_edge_offline_panel(tmp_path):
    pytest.importorskip('playwright.sync_api')
    from walkthrough.video_render import draw

    payload = dict(rate=60, frames=2, floor=0, links=[], firstFrame=0,
                   tracks=[dict(name='Tracker 1', part='tracker', side=0, p=[0, 1, 0] * 2, flags='01')],
                   stations=[dict(label='Station 1', position=[1, 2, 1], orientation=[1, 0, 0, 0])])
    buf = BytesIO()
    draw(payload, buf, 0, 2, 432, 384, scratch=tmp_path)
    pixels = buf.getvalue()
    n = 432 * 384 * 3 // 2
    assert len(pixels) == 2 * n and len(set(pixels)) > 32 and pixels[:n] != pixels[n:]


def test_same_size_edit_with_restored_write_time_is_a_change(tmp_path):
    from time import sleep
    from walkthrough import video

    path = tmp_path / 'points.json'
    path.write_bytes(b'a' * 100)
    sources = video.Sources(points=path)
    # What an export does with an input never counts as a change: reading, hashing, another process reading it.
    path.read_bytes()
    sources.hash_inputs()
    subprocess.run([sys.executable, '-c', f'open({str(path)!r}, "rb").read()'], check=True,
                   creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    sources.verify()
    before = path.stat()
    sleep(.05)
    with path.open('r+b') as stream:
        stream.write(b'b' * 100)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))  # an editor that puts the time back
    assert path.stat().st_size == before.st_size and path.stat().st_mtime_ns == before.st_mtime_ns
    with pytest.raises(ValueError, match='changed during the export'):
        sources.verify()
    video.Sources(points=path).verify()  # an untouched file passes


def test_encoder_failing_first_is_not_blamed_on_edge(tmp_path, monkeypatch):
    # FFmpeg stops taking frames. The frame sink answers HTTP 500 and the page throws, but Edge did nothing
    # wrong: draw must report a pipe failure so the encoder's own error is shown without the Edge prefix.
    import http.client
    import sys
    import types
    from urllib.parse import urlsplit
    from walkthrough import video_render

    class Error(Exception):
        pass

    class Page:
        def goto(self, address, **kwargs):
            self.address = urlsplit(address)

        def wait_for_function(self, *args):
            pass

        def evaluate(self, script, options=None):
            if options is None:
                return None  # window.panelError
            connection = http.client.HTTPConnection(self.address.hostname, self.address.port, timeout=5)
            connection.request('POST', self.address.path + 'frames', body=b'\0' * (4 * 4 * 3 // 2),
                               headers={'Origin': f'http://{self.address.netloc}'})
            status = connection.getresponse().status
            connection.close()
            if status != 200:
                raise Error('Error: Could not pass the frame to FFmpeg.')

    browser = types.SimpleNamespace(new_page=lambda **kwargs: Page(), close=lambda: None)
    driver = types.SimpleNamespace(chromium=types.SimpleNamespace(launch=lambda **kwargs: browser))

    class Session:
        def __enter__(self):
            return driver

        def __exit__(self, *args):
            return False

    sync_api = types.SimpleNamespace(Error=Error, sync_playwright=Session)
    monkeypatch.setitem(sys.modules, 'playwright', types.SimpleNamespace(sync_api=sync_api))
    monkeypatch.setitem(sys.modules, 'playwright.sync_api', sync_api)

    class Closed:
        def write(self, data):
            raise BrokenPipeError('FFmpeg exited')

    with pytest.raises(OSError):
        video_render.draw({}, Closed(), 0, 1, 4, 4, scratch=tmp_path)


def test_metadata_only_change_checks_content_instead_of_stopping(tmp_path):
    # Touching only the timestamps moves the change time, but the bytes are the same: no abort.
    from time import sleep
    from walkthrough import video

    path = tmp_path / 'points.json'
    path.write_bytes(b'a' * 100)
    hashed = video.Sources(points=path)
    hashed.hash_inputs()  # a content baseline
    plain = video.Sources(points=path)  # no baseline: the identity, size and write time check alone
    before = path.stat()
    sleep(.05)
    os.utime(path, ns=(before.st_atime_ns + 10**9, before.st_mtime_ns))
    hashed.verify()
    plain.verify()
    # A same-size edit with the write time put back is caught where a baseline exists.
    with path.open('r+b') as stream:
        stream.write(b'b' * 100)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
    with pytest.raises(ValueError, match='changed during the export'):
        hashed.verify()
