"""Make a vertical 4K video from OBS footage and openhouse tracking (beta)."""

from contextlib import contextmanager
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from . import replay, safe_tree, saved, video_encode, video_sync, video_tracking
from .video_sync import FPS


def add_command(commands):
    parser = commands.add_parser('video', help=__doc__, description=__doc__)
    parser.add_argument('video', type=Path, metavar='VIDEO', help='OBS video with its original timestamp')
    parser.add_argument('--recording', required=True, type=Path, help='openhouse report zip or .lhraw capture')
    parser.add_argument('--lhtool', type=Path, help='lhtool.exe from the openhouse release zip')
    replay.add_priority_argument(parser)
    parser.add_argument('--ffmpeg', type=Path, help='ffmpeg.exe with ffprobe.exe beside it')
    parser.add_argument('--out', type=Path, help='new output directory (default: VIDEO-walkthrough-video)')
    parser.add_argument('--style', choices=('split', 'overlay'), default='split',
                        help='split panel (default) or fixed-camera overlay')
    parser.add_argument('--guided', action='store_true', help='open the local overlay guide (beta)')
    parser.add_argument('--no-browser', action='store_true', help='print the guide URL without opening it')
    parser.add_argument('--tracker-labels', action='store_true', help='show tracker names on the overlay')
    parser.add_argument('--sync-offset', type=float, help='reviewed overlay offset from the clock guess, seconds')
    parser.add_argument('--points', type=Path, help='overlay JSON rows [frame, role, x, y] at 60 Hz, 720x1280')
    parser.add_argument('--fit-only', action='store_true', help='save the overlay camera and alignment sheet only')
    parser.add_argument('--fit-offsets', action='store_true', help='estimate local offsets for well-marked roles')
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
                        help='keep private replay and panel files inside the output folder')
    parser.add_argument('--no-cache', action='store_true', help='run without reading or saving private analyses')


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


def probe(executable, path, kind='video', *, out):
    path = replay.local_path(path)
    check_format(path, kind)
    result = subprocess.run([executable, '-v', 'error', '-show_entries',
                             'stream=codec_type,duration:format=duration', '-of', 'json',
                             *video_sync.media_options(path), path],
                            capture_output=True, creationflags=replay.NO_WINDOW)
    if result.returncode:
        message = video_sync.media_error('FFprobe', result.returncode, result.stderr, out, kind)
        raise ValueError(f'{message} Playlists are not supported.')
    try:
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
    if last - first < 2 * FPS and not args.guided:
        raise ValueError('Choose a longer motion interval with --sync-from and --sync-to.')
    return start, end, first, last


def _clear_scratch(folder, temporary):
    """Only remove this run's private directory, held until now, without following any link inside it."""
    temporary.cleanup()


@contextmanager
def scratch_folder(out, keep):
    # gettempdir() writes test files before it returns a candidate for validation.
    parent = replay._scratch_location(replay.local_path(out))
    parent.mkdir(parents=True, exist_ok=True)
    temporary = safe_tree.TemporaryFolder(prefix='.scratch-', dir=parent, delete=not keep)
    folder = Path(temporary.name)
    try:
        yield folder
    finally:
        if keep:
            temporary.cleanup()  # releases the hold and keeps every file
        else:
            _clear_scratch(folder, temporary)


INPUT_CHANGED = 'An input file changed during the export. Close any program editing it and run again.'


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as f:
        while chunk := f.read(4 * 1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def change_time(path):
    """When the file's data or attributes last changed. Unlike the write time, editors do not set it back.

    POSIX stat has it as st_ctime. On Windows st_ctime is the creation time, so ask the file system.
    """
    if os.name != 'nt':
        return path.stat().st_ctime_ns
    import ctypes
    from ctypes import wintypes

    class BasicInfo(ctypes.Structure):
        _fields_ = [('created', ctypes.c_longlong), ('accessed', ctypes.c_longlong),
                    ('written', ctypes.c_longlong), ('changed', ctypes.c_longlong), ('attributes', wintypes.DWORD)]

    kernel32 = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                                     wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    kernel32.GetFileInformationByHandleEx.argtypes = (wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD)
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    # Attributes only, sharing everything, so no other program is ever blocked by the check.
    handle = kernel32.CreateFileW(str(path), 0x80, 0x7, None, 3, 0x02000000, None)
    if handle in (None, ctypes.c_void_p(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        info = BasicInfo()
        if not kernel32.GetFileInformationByHandleEx(handle, 0, ctypes.byref(info), ctypes.sizeof(info)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel32.CloseHandle(handle)
    return info.changed


def _signature(path):
    return replay.file_signature(path.stat()) + (change_time(path),)


class Sources:
    """Watch both styles from before probing through the last output copy."""

    def __init__(self, **files):
        self.paths = {}
        self._signatures = {}
        self.verify_hit = None
        self._digests = {}
        self.hashes = {}
        self.add(**files)

    def add(self, **files):
        for key, path in files.items():
            if path is not None:
                self.paths[key] = path
                if path not in self._signatures:
                    self._signatures[path] = _signature(path)

    def hash_inputs(self):
        # A raw recording is also the capture. Only overlays need camera hashes.
        for key, path in self.paths.items():
            signature = self._signatures[path]
            identity, size = signature[:2], signature[2]
            if identity not in self._digests:
                if key == 'video' and size > replay.GB:
                    print(f'Hashing the video ({size / replay.GB:.1f} GB) for the camera file...', flush=True)
                self._digests[identity] = digest(path)
            self.hashes[key] = self._digests[identity]

    def verify(self):
        if self.verify_hit:
            self.verify_hit()
        for path, original in self._signatures.items():
            try:
                current = _signature(path)
            except OSError as error:
                raise ValueError(INPUT_CHANGED) from error
            if current[:-1] != original[:-1]:
                raise ValueError(INPUT_CHANGED)
            if current[-1] != original[-1]:
                # Only the change time moved, as a timestamp or attribute change also does. Compare the bytes with
                # the baseline where one was hashed. Without one, identity, size and write time decide as before.
                baseline = self._digests.get(original[:2])
                if baseline is not None:
                    try:
                        same = digest(path) == baseline
                    except OSError as error:
                        raise ValueError(INPUT_CHANGED) from error
                    if not same:
                        raise ValueError(INPUT_CHANGED)


def run(args):
    try:
        return _run(args)
    except replay.InsufficientSpace:
        raise
    except OSError as error:
        # Native file errors can include absolute input and executable paths.
        raise ValueError('Could not access a file. Check the inputs, tools and output folder.') from error


def _run(args):
    replay._check_steamvr()
    for name in ('video', 'recording', 'audio', 'logo', 'lhtool', 'out', 'points'):
        path = getattr(args, name)
        if path is not None:
            setattr(args, name, replay.local_path(path))
    check_format(args.video, 'video')
    if args.audio:
        check_format(args.audio, 'audio')
    overlay = args.style == 'overlay'
    if overlay:
        if bool(args.points) == args.guided:
            raise ValueError('--style overlay requires --points points.json or --guided. Choose just one.')
        if args.sync_offset is not None and (args.guided or not -15 <= args.sync_offset <= 15):
            raise ValueError('Use --sync-offset with --points, within 15 seconds of the clock estimate.')
        if args.no_browser and not args.guided:
            raise ValueError('--no-browser requires --guided.')
        if args.logo or args.top_zoom != 1:
            raise ValueError('--logo and --top-zoom apply only to --style split.')
    elif (args.points or args.fit_only or args.fit_offsets or args.guided or args.no_browser
          or args.tracker_labels or args.sync_offset is not None):
        raise ValueError('Camera options and tracker labels require --style overlay.')
    ffmpeg, ffprobe = tools(args.ffmpeg)
    try:
        import cv2  # noqa: F401
        if overlay:
            import scipy.optimize  # noqa: F401
        else:
            import playwright.sync_api  # noqa: F401
    except ImportError as error:
        raise ValueError('Missing video packages. In the Walkthrough folder run python -m pip install ".[video]".') from error
    for name in ('video', 'recording', 'audio', 'logo', 'points'):
        path = getattr(args, name)
        if path is not None and not path.is_file():
            if name == 'recording' and path.suffix.lower() == '.zip':
                raise ValueError('Cannot find the bug-report zip. Check its path.')
            raise ValueError(f'Cannot find the {name} file. Check its path.')
    sources = Sources(video=args.video, recording=args.recording, audio=args.audio, logo=args.logo,
                      points=args.points, ffmpeg=ffmpeg, ffprobe=ffprobe)
    out = args.out = replay._scratch_location(args.out or replay.local_path(args.video.stem + '-walkthrough-video'))
    saved.check_output(out)
    total, audio = probe(ffprobe, args.video, out=out)
    if args.audio:
        probe(ffprobe, args.audio, 'audio', out=out)
    # As in preflight: a zip's own version ranks the tools. Without one, the live driver's build is the guess.
    # Video does not compare versions or stop on an older tool.
    recorded = replay.source_build(args.recording)
    driver = replay.live_driver_build() if recorded.number is None else None
    if driver is not None:
        print(replay.driver_guess_text(driver), flush=True)
    try:
        lhtool = replay.find_lhtool(args.lhtool, recorded=recorded, driver=driver)
    except FileNotFoundError as error:
        if driver is not None and args.lhtool is None:
            raise ValueError(replay.driver_note(None, driver)) from error
        raise ValueError(replay.WRONG_LHTOOL if args.lhtool is not None else replay.MISSING_LHTOOL) from error
    if driver is not None:
        print(replay.driver_note(lhtool, driver, origin='found' if args.lhtool is None else 'selected'), flush=True)
    sources.add(lhtool=lhtool)
    start, end, first, last = ranges(args, total)
    video_time = video_sync.clock(args.video, args.video_start, 'video')
    tag = 'preview' if args.preview else args.style
    targets = {} if args.fit_only else video_encode.outputs(out, tag, end - start)
    context = None
    if overlay:
        from . import video_overlay, overlay_fit, overlay_guide

        context = {}
        targets.update(video_overlay.fit_targets(out, tag))
        if args.guided:
            marks_path = out / f'{tag}-marks.json'
            video_encode.check_output(out, [marks_path])
        rows = None if args.guided else overlay_fit.read_points(args.points, end - start)
    with scratch_folder(out, args.keep_scratch) as folder:
        scratch = Path(folder)
        if args.keep_scratch:
            print(f'Keeping private scratch at {scratch}', flush=True)
        inputs = replay.intake(args.recording, scratch=scratch)
        # Once replay has copied the live map, only the replay process window
        # matters. Hash that copy as it is made, before lhtool can update it.
        saved_room = replay.is_saved_room(inputs.room)
        room_digest = hashlib.sha256() if saved_room and overlay else None
        sources.add(room=None if saved_room else inputs.room, capture=inputs.recording)
        print('Reading recording timestamps...', flush=True)
        duration = replay.capture_duration(
            inputs.recording, cut_off=lambda: print(replay.CUT_OFF_NOTE, file=sys.stderr, flush=True))
        capture_time = video_sync.clock(Path(inputs.original_name or inputs.recording),
                                        args.recording_start, 'recording', duration=duration)
        # OBS starts writing frames shortly after naming the file. Motion
        # matching refines this estimate, independent of the output cut.
        guess = round(((video_time - capture_time).total_seconds() + .7) * FPS)
        # Roles need more evidence than a brief sync interval. Keep their
        # calibration window stable when changing cuts or refining sync.
        left = max(0, guess - 15 * FPS)
        right = guess + total + 15 * FPS
        # Sync can shift the cut, but cannot make it shorter.
        if (right <= left or left >= duration * FPS or end - start > duration * FPS
                or guess + start + video_sync.SEARCH < 0
                or guess + end - video_sync.SEARCH > duration * FPS):
            raise ValueError(video_sync.COVERAGE)
        if overlay:
            sources.hash_inputs()
        print(f'Preparing offline tracking. A new replay ({args.replay_priority} speed) can take several minutes...',
              flush=True)
        try:
            result = replay.run(inputs, scratch, lhtool=lhtool, video_window=(left / FPS, right / FPS),
                                duration=duration, room_digest=room_digest, keep_scratch=args.keep_scratch,
                                reuse_replay=not args.no_cache, replay_priority=args.replay_priority)
        except replay.LHToolError as error:
            print(f'walkthrough: {error}', file=sys.stderr, flush=True)
            return 1
        sources.verify_hit = result.verify_hit
        if room_digest is not None:
            sources.hashes['room'] = room_digest.hexdigest()
        try:
            payload, positions, origin = video_tracking.panel(inputs.recording, result, left / FPS, right / FPS,
                                                               overlay=context)
        except (KeyError, TypeError, IndexError, OverflowError, json.JSONDecodeError) as error:
            raise ValueError('Cannot read the replay poses or room map. Check the openhouse report.') from error
        nominal = guess - origin
        # Avoid decoding footage far outside a partially covering recording.
        first = max(first, -nominal)
        last = min(last, payload['frames'] - nominal)
        approved = None
        if args.guided:
            approved = overlay_guide.Guide(args, ffmpeg, sources, payload, context, positions,
                                           origin, nominal, start, end, total, first, last, marks_path=marks_path)
            approved.open()
        else:
            payload['firstFrame'] = video_sync.align(args, ffmpeg, first, last, nominal, positions, start, end)
        print(f'Video zero at recording second {(origin + payload["firstFrame"]) / FPS:.3f}', flush=True)

        replay._check_steamvr()
        if overlay:
            video_overlay.run(args, ffmpeg, scratch, start, end, audio, targets, payload,
                              origin, context, rows, inputs.recording, result.stdout,
                              approved=approved, sources=sources)
        else:
            from . import video_render

            video_encode.check_space(scratch, targets, end - start)
            hardware = video_encode.has_nvenc(ffmpeg)
            panel = video_render.render(ffmpeg, hardware, scratch, payload, start, end)
            video_encode.compose(args, ffmpeg, hardware, scratch, panel, start, end, audio, targets,
                                 verify=sources.verify)
    for path in targets.values():
        print(path)
