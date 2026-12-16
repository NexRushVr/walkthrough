"""Make a vertical 4K video from OBS footage and openhouse tracking (beta)."""

from contextlib import nullcontext
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from . import replay, video_encode, video_sync, video_tracking
from .video_sync import FPS


def add_command(commands):
    parser = commands.add_parser('video', help=__doc__, description=__doc__)
    parser.add_argument('video', type=Path, metavar='VIDEO', help='OBS video with its original timestamp')
    parser.add_argument('--recording', required=True, type=Path, help='openhouse report zip or .lhraw capture')
    parser.add_argument('--lhtool', type=Path, help='lhtool.exe from the openhouse release zip')
    parser.add_argument('--ffmpeg', type=Path, help='ffmpeg.exe with ffprobe.exe beside it')
    parser.add_argument('--out', type=Path, help='new output directory (default: VIDEO-walkthrough-video)')
    parser.add_argument('--preview', action='store_true', help='make up to ten seconds starting at --start')
    parser.add_argument('--start', type=float, default=0., help='first video second (default: 0)')
    parser.add_argument('--end', type=float, help='stop before this video second (default: end of video)')
    parser.add_argument('--rotate', choices=('cw', 'ccw', 'none'), default='none', help='turn the video 90 degrees')
    parser.add_argument('--top-zoom', type=float, default=1., help='zoom the top half from 1 to 4')
    parser.add_argument('--sync-from', type=float, default=0., help='start measuring motion at this video second')
    parser.add_argument('--sync-to', type=float, help='stop measuring motion at this video second')
    parser.add_argument('--accept-sync', action='store_true', help='allow an uncertain motion match')
    parser.add_argument('--video-start', help='override OBS filename time (YYYY-MM-DD HH:MM:SS)')
    parser.add_argument('--recording-start', help='override capture filename time (YYYY-MM-DD HH:MM:SS)')
    parser.add_argument('--audio', type=Path, help='replacement audio file on the same timeline as VIDEO')
    parser.add_argument('--label', default='IN VRCHAT', help='caption on the top half')
    parser.add_argument('--logo', type=Path, help='optional logo image for the corner and end card')
    parser.add_argument('--end-title', default='Real tracking, replayed with Walkthrough',
                        help='end card text for clips of 12 seconds or longer')
    parser.add_argument('--no-end-card', action='store_true', help='omit the closing title')
    parser.add_argument('--keep-scratch', action='store_true',
                        help='keep private replay and panel files beside the output folder')


def tools(explicit):
    # Never rely on Windows executable search, even for the probe.
    if explicit is not None:
        candidates = [explicit]
    else:
        binary = 'ffmpeg.exe' if os.name == 'nt' else 'ffmpeg'
        entries = (Path(s.strip('"')) for s in os.environ.get('PATH', '').split(os.pathsep))
        candidates = [entry / binary for entry in entries if entry.is_absolute()]
    cwd = replay._path_key(Path.cwd().resolve())
    for candidate in candidates:
        if explicit is None and replay._path_key(candidate.parent) == cwd:
            continue
        try:
            ffmpeg = replay.local_path(candidate)
            probe = replay.local_path(ffmpeg.with_name('ffprobe' + ffmpeg.suffix))
        except (ValueError, OSError):
            if explicit is not None:
                raise
            continue
        if explicit is None and cwd in (replay._path_key(ffmpeg.parent), replay._path_key(probe.parent)):
            continue
        if ffmpeg.is_file() and probe.is_file():
            return ffmpeg, probe
    raise ValueError('FFmpeg or ffprobe missing. Pass --ffmpeg pointing to ffmpeg.exe with ffprobe.exe beside it.')


def check_format(path, kind):
    formats = video_sync.VIDEO_FORMATS if kind == 'video' else video_sync.AUDIO_FORMATS
    if path.suffix.lower() not in formats:
        raise ValueError(f'Use a self-contained {kind} file ({", ".join(formats)}). Playlists are not supported.')


def probe(executable, path, kind='video'):
    path = replay.local_path(path)
    check_format(path, kind)
    result = subprocess.run([executable, '-v', 'error', '-show_entries',
                             'stream=codec_type,duration:format=duration', '-of', 'json',
                             *video_sync.media_options(path), path],
                            capture_output=True)
    try:
        if result.returncode:
            raise ValueError
        info = json.loads(result.stdout)
        stream = next(s for s in info['streams'] if s['codec_type'] == kind)
        if kind == 'audio':
            return
        duration = float(stream.get('duration') or info['format']['duration'])
        if not 0 < duration < math.inf:
            raise ValueError
        return round(duration * FPS), any(s['codec_type'] == 'audio' for s in info['streams'])
    except (KeyError, ValueError, StopIteration) as error:
        raise ValueError(f'Cannot read the {kind}. Use a self-contained file. Playlists are not supported.') from error


def ranges(args, total):
    if not 1 <= args.top_zoom <= 4:
        raise ValueError('--top-zoom must be between 1 and 4.')
    if any(t is not None and (not math.isfinite(t) or t < 0 or t > total / FPS + .01)
           for t in (args.start, args.end, args.sync_from, args.sync_to)):
        raise ValueError('Choose cut and sync times within the video, in seconds.')
    start = round(args.start * FPS)
    end = min(total, round(args.end * FPS)) if args.end is not None else total
    if args.preview:
        end = min(end, start + 10 * FPS)
    first = round(args.sync_from * FPS)
    last = min(total, round(args.sync_to * FPS)) if args.sync_to is not None else total
    if start >= end:
        raise ValueError('--end must be after --start.')
    if last - first < 2 * FPS:
        raise ValueError('Choose a longer motion interval with --sync-from and --sync-to.')
    return start, end, first, last


def scratch_folder(out, keep):
    # gettempdir() writes test files before it returns a candidate for validation.
    parent = replay._scratch_location(replay.local_path(out.parent))
    parent.mkdir(parents=True, exist_ok=True)
    options = dict(prefix='walkthrough-video-', dir=parent)
    return nullcontext(tempfile.mkdtemp(**options)) if keep else tempfile.TemporaryDirectory(**options)


def run(args):
    replay._check_steamvr()
    for name in ('video', 'recording', 'audio', 'logo', 'lhtool', 'out'):
        path = getattr(args, name)
        if path is not None:
            setattr(args, name, replay.local_path(path))
    check_format(args.video, 'video')
    if args.audio:
        check_format(args.audio, 'audio')
    ffmpeg, ffprobe = tools(args.ffmpeg)
    try:
        import cv2  # noqa: F401
        import playwright.sync_api  # noqa: F401
    except ImportError as error:
        raise ValueError('Missing video packages. In the Walkthrough folder run python -m pip install ".[video]".') from error
    for name in ('video', 'recording', 'audio', 'logo'):
        path = getattr(args, name)
        if path is not None and not path.is_file():
            raise ValueError(f'Cannot find the {name} file. Check its path.')
    total, audio = probe(ffprobe, args.video)
    if args.audio:
        probe(ffprobe, args.audio, 'audio')
    lhtool = replay.find_lhtool(args.lhtool)
    start, end, first, last = ranges(args, total)
    video_time = video_sync.clock(args.video, args.video_start, 'video')
    out = replay._scratch_location(args.out or replay.local_path(args.video.stem + '-walkthrough-video'))
    tag = 'preview' if args.preview else 'split'
    targets = video_encode.outputs(out, tag, end - start)
    with scratch_folder(out, args.keep_scratch) as folder:
        scratch = Path(folder)
        if args.keep_scratch:
            print(f'Keeping private scratch at {scratch}', flush=True)
        inputs = replay.intake(args.recording, scratch=scratch)
        if inputs.room_note:
            print(inputs.room_note)
        print('Reading recording timestamps...', flush=True)
        duration = replay.capture_duration(inputs.recording)
        capture_time = video_sync.clock(Path(inputs.original_name or inputs.recording),
                                        args.recording_start, 'recording', duration=duration)
        # OBS starts writing frames shortly after naming the file. Motion
        # matching refines this estimate, independent of the output cut.
        guess = round(((video_time - capture_time).total_seconds() + .7) * FPS)
        # Roles need more evidence than a brief sync interval. Keep their
        # calibration window stable when changing cuts or refining sync.
        left = max(0, guess - 15 * FPS)
        right = guess + total + 15 * FPS
        if (right <= left or guess + start + video_sync.SEARCH < 0
                or guess + end - video_sync.SEARCH > duration * FPS):
            raise ValueError(video_sync.COVERAGE)
        print('Replaying the recording offline. This can take several minutes...', flush=True)
        try:
            result = replay.run(inputs, scratch, lhtool=lhtool, video_window=(left / FPS, right / FPS),
                                duration=duration)
        except replay.LHToolError as error:
            print(f'walkthrough: {error}', file=sys.stderr, flush=True)
            return 1
        try:
            payload, positions, origin = video_tracking.panel(inputs.recording, result, left / FPS, right / FPS)
        except (KeyError, TypeError, IndexError, OverflowError, json.JSONDecodeError) as error:
            raise ValueError('Cannot read the replay poses or room map. Check the openhouse report.') from error
        nominal = guess - origin
        # Avoid decoding footage far outside a partially covering recording.
        first = max(first, -nominal)
        last = min(last, payload['frames'] - nominal)
        payload['firstFrame'] = video_sync.align(args, ffmpeg, first, last, nominal, positions, start, end)
        print(f'Video zero at recording second {(origin + payload["firstFrame"]) / FPS:.3f}', flush=True)

        from . import video_render

        replay._check_steamvr()
        video_encode.check_space(scratch, targets, end - start)
        hardware = video_encode.has_nvenc(ffmpeg)
        panel = video_render.render(ffmpeg, hardware, scratch, payload, start, end)
        video_encode.compose(args, ffmpeg, hardware, scratch, panel, start, end, audio, targets)
    for path in targets.values():
        print(path)
