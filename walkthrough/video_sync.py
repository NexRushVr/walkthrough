"""Match OBS optical flow to replay speed, in 60 Hz video frames."""

from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import count
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

import numpy as np

from . import replay


FPS = 60
NO_WINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)  # no console flash under pythonw
LOCAL_PROTOCOLS = ('-protocol_whitelist', 'file,pipe')
VIDEO_FORMATS = {'.mp4': 'mov', '.m4v': 'mov', '.mov': 'mov', '.mkv': 'matroska', '.webm': 'matroska'}
AUDIO_FORMATS = {'.wav': 'wav', '.m4a': 'mov', '.mp3': 'mp3', '.flac': 'flac'}
SEARCH = 6 * FPS
COVERAGE = ('The recording does not cover the video at those times. Check the capture start, '
            'choose a shorter cut with --start and --end or film again using Record session.')
WEAK = ('The video and tracking do not line up clearly. Pick visible movement with '
        '--sync-from and --sync-to or use --accept-sync to preview the estimate.')


def clock(path, override, kind, *, duration=None):
    """Read local start times, including the date for takes across midnight."""
    try:
        if override:
            value = datetime.fromisoformat(override)
            if value.tzinfo is None:
                return value
        else:
            match = re.search(r'(\d{4})-?(\d\d)-?(\d\d)[ _-](\d\d)-?(\d\d)-?(\d\d)', path.name)
            if match:
                stamp = datetime(*map(int, match.groups()))
                if kind == 'recording' and re.search(r'-last\.lhraw(?:\.gz)?$', path.name, re.I):
                    # Save last N minutes stamps the save, not the first report.
                    # The steady-clock span may be shorter than the buffer.
                    if duration is None or duration <= 0:
                        raise ValueError
                    stamp -= timedelta(seconds=duration)
                return stamp
    except (ValueError, OverflowError):
        pass
    raise ValueError(f'Cannot read the {kind} start time. Pass --{kind}-start "YYYY-MM-DD HH:MM:SS".')


def media_options(source):
    # Only the generated panel and encoder test use non-file inputs.
    if source == 'pipe:0':
        demuxer = 'rawvideo'
    elif isinstance(source, str) and source.startswith('color='):
        demuxer = 'lavfi'
    else:
        suffix = Path(source).suffix.lower()
        demuxer = VIDEO_FORMATS.get(suffix) or AUDIO_FORMATS.get(suffix)
        if demuxer is None:
            # The remaining file input is the optional logo. No playlists or image sequences.
            demuxer = 'png_pipe,jpeg_pipe,webp_pipe,bmp_pipe,tiff_pipe,gif,apng'
    options = ['-format_whitelist', demuxer]
    if demuxer == 'mov':
        # QuickTime tracks can refer to media stored outside the container.
        options += ['-enable_drefs', '0', '-use_absolute_path', '0']
    return [*options, *LOCAL_PROTOCOLS]


def media_input(source):
    # FFmpeg resets input options after each -i.
    return [*media_options(source), '-i', source]


def media_error(tool, code, errors, out, name):
    return _with_log(f'{tool} failed (exit {code}).', 'See', errors, out, name)


def short_video(got, requested, errors, out, name):
    message = (f'FFmpeg stopped early (got {got} of {requested} frames); '
               'the video file may be incomplete.')
    return _with_log(message, 'Details:', errors, out, name)


def _with_log(message, label, errors, out, name):
    """Keep raw diagnostics in the output folder. Only use fixed stage names."""
    try:
        out.mkdir(parents=True, exist_ok=True)
        for index in count(1):
            stem = name if index == 1 else f'{name}-{index}'
            log = out / f'{stem}.ffmpeg-log.txt'
            try:
                writer = log.open('xb')
            except FileExistsError:
                continue
            with writer:
                if isinstance(errors, bytes):
                    writer.write(errors)
                else:
                    errors.seek(0)
                    shutil.copyfileobj(errors, writer)
            return f'{message} {label} {log.name}.'
    except OSError:
        return f'{message} Could not save the log in the output folder.'


def _decode_error(errors):
    # Ask FFmpeg for severity labels, but also recognize unlabelled diagnostics.
    errors.seek(0)
    return any(re.search(rb'\b(error|fatal|panic|failed|invalid data|corrupt(?:ed)?|truncated|ended prematurely)\b',
                         line, re.I) for line in errors)


@contextmanager
def ffmpeg_pipe(command, out, name, *, frame_counts=None, render_error=None, **options):
    # A second pipe can fill up while Python is busy sending or reading frames.
    with tempfile.TemporaryFile(dir=options.get('cwd', out)) as errors:
        # stderr goes to the log file and FFmpeg writes its outputs to files or pipes, so no console is needed.
        options.setdefault('creationflags', NO_WINDOW)
        with subprocess.Popen(command, stderr=errors, **options) as proc:
            prefix = ''
            try:
                yield proc
            except replay.RunCancelled:
                raise  # The reader closed its pipe. Let Popen wait without reporting a decode error.
            except (OSError, RuntimeError) as error:
                code = proc.wait()
                if not code:
                    raise
                # A renderer can leave a partial frame. A broken pipe alone is an encoder error.
                if render_error and isinstance(error, RuntimeError):
                    prefix = render_error + ' '
            else:
                code = proc.wait()
            if code:
                raise RuntimeError(prefix + media_error('FFmpeg', code, errors, out, name))
            if frame_counts is not None:
                got, requested = frame_counts()
                # FFprobe's rounded container duration can overstate video by a frame or two.
                missing = requested - got
                if missing > 2 or (missing > 0 and _decode_error(errors)):
                    raise RuntimeError(short_video(got, requested, errors, out, name))


def video_input(path, first, end=None):
    """Seek up to a second early so a source frame spanning the cut survives decoding."""
    seek = max(0, first - FPS)
    limit = ['-t', f'{(end - seek) / FPS:.9f}'] if end is not None else []
    return ['-ss', f'{seek / FPS:.9f}', *limit, *media_input(path)]


def frame_grid(first):
    """Convert to the replay clock before trimming, even for cuts between source frames."""
    # Use the requested timestamp even when the first decoded frame starts later.
    return f'fps={FPS},trim=start_pts={min(first, FPS)}'


def motion(ffmpeg, args, first, count):
    """95th percentile flow after removing camera pan, one sample per frame."""
    import cv2

    width, height = 480, 270
    cancel = getattr(args, 'cancel', None)
    command = [ffmpeg, '-nostdin', '-v', 'level+error', *video_input(args.video, first),
               '-vf', f'{frame_grid(first)},setpts=PTS-STARTPTS,scale={width}:{height},format=gray', '-frames:v', str(count),
               '-an', '-f', 'rawvideo', 'pipe:1']
    signal = []
    previous = None
    with ffmpeg_pipe(command, args.out, 'motion', stdout=subprocess.PIPE,
                     frame_counts=lambda: (len(signal), count)) as proc:
        with proc.stdout:
            while raw := proc.stdout.read(width * height):
                replay.check_cancel(cancel)
                if len(raw) != width * height:
                    break
                frame = np.frombuffer(raw, np.uint8).reshape(height, width)
                if previous is None:
                    signal.append(0.)
                else:
                    flow = cv2.calcOpticalFlowFarneback(previous, frame, None, .5, 3, 15, 3, 5, 1.2, 0)
                    flow = flow.reshape(-1, 2)
                    residual = flow - np.median(flow, axis=0)
                    signal.append(np.percentile(np.linalg.norm(residual, axis=1), 95))
                previous = frame
    return np.asarray(signal)


def _filtered(values):
    # Smooth frame noise and subtract a two-second moving average.
    def average(x, n):
        return np.convolve(np.pad(x, (n // 2, (n - 1) // 2), mode='edge'),
                           np.full(n, 1 / n), mode='valid')

    smooth = average(np.asarray(values, float), 6)
    return smooth - average(smooth, 2 * FPS)


@dataclass(frozen=True)
class Match:
    offset: int
    score: float
    runner_up: float

    @property
    def weak(self):
        return self.score < .30 or self.runner_up > .6 * self.score or abs(self.offset) >= SEARCH - 30


def candidates(video, speed, nominal, limit=4):
    """Compare equal spans at each lag. Positive offsets mean later tracking."""
    start = max(0, SEARCH - nominal)
    stop = min(len(video), len(speed) - nominal - SEARCH)
    if stop - start < FPS * 3:
        # Short sessions may have very little lead-in or tail.
        start = max(0, -nominal)
        stop = min(len(video), len(speed) - nominal)
        margin = min(SEARCH, max(0, (stop - start - 3 * FPS) // 2))
        start += margin
        stop -= margin
    if stop - start < 2 * FPS:
        raise ValueError(COVERAGE)
    ref = _filtered(video)[start:stop]
    ref -= ref.mean()
    ref /= np.linalg.norm(ref) + 1e-9
    track = _filtered(speed)
    low = max(-SEARCH, -nominal - start)
    high = min(SEARCH, len(track) - nominal - stop)
    lags = np.arange(low, high + 1)
    span = track[nominal + start + low:nominal + stop + high]
    # Energy of each overlapping slice, without materializing a windows matrix.
    def sums(values):
        total = np.cumsum(np.r_[0., values])
        return total[len(ref):] - total[:-len(ref)]

    energy = sums(span ** 2) - sums(span) ** 2 / len(ref)
    scores = np.correlate(span, ref, 'valid') / np.sqrt(np.maximum(energy, 1e-12))
    # Keep distinct local peaks, including rivals far outside the fine fit.
    peaks = np.flatnonzero((scores >= np.r_[-np.inf, scores[:-1]]) &
                           (scores >= np.r_[scores[1:], -np.inf]))
    ranked = []
    for k in peaks[np.argsort(-scores[peaks])]:
        lag = int(lags[k])
        if scores[k] <= 0 or any(abs(m.offset - lag) <= .3 * FPS for m in ranked):
            continue
        other = scores[abs(lags - lag) > .3 * FPS]
        ranked.append(Match(lag, float(scores[k]), float(other.max(initial=0))))
        if len(ranked) >= limit:
            break
    return ranked or [Match(0, 0., 0.)]


def correlate(video, speed, nominal):
    return candidates(video, speed, nominal, 1)[0]


def measure(args, ffmpeg, first, last, nominal, positions, cut_start, cut_end):
    speed = np.linalg.norm(np.diff(positions, axis=1), axis=2) * FPS
    signal = speed.clip(0, 6).sum(axis=0)
    if first >= last or cut_start + nominal + SEARCH < 0 or cut_end + nominal - SEARCH > positions.shape[1]:
        raise ValueError(COVERAGE)
    print(f'Measuring video motion from {first / FPS:g} to {last / FPS:g} s...', flush=True)
    measured = motion(ffmpeg, args, first, last - first)
    return candidates(measured, signal, nominal + first)


def align(args, ffmpeg, first, last, nominal, positions, cut_start, cut_end):
    matches = measure(args, ffmpeg, first, last, nominal, positions, cut_start, cut_end)
    match = matches[0]
    print(f'Sync {match.offset / FPS:+.3f} s, correlation {match.score:.3f}, '
          f'next peak {match.runner_up:.3f}', flush=True)
    zero = nominal + match.offset
    if getattr(args, 'style', None) == 'overlay':
        if getattr(args, 'sync_offset', None) is not None:
            zero = nominal + round(args.sync_offset * FPS)
        elif match.weak:
            choices = ', '.join(f'{m.offset / FPS:+.4f}' for m in matches)
            raise ValueError('Unclear sync. Review with --guided or supply a reviewed --sync-offset '
                             f'in seconds from the clock estimate. Candidates: {choices}.')
        if cut_start + zero < 0 or cut_end + zero > positions.shape[1]:
            raise ValueError(COVERAGE)
        return zero
    if cut_start + zero < 0 or cut_end + zero > positions.shape[1]:
        raise ValueError(COVERAGE)
    if match.weak and not args.accept_sync:
        raise ValueError(WEAK)
    if match.weak:
        print('Warning: using a weak match. Check the claps in the preview.')
    return zero
