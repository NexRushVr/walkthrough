"""Private edit notes. Offset is the recording time of video frame zero, also for partial takes."""
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
import hashlib
import json
import math
from pathlib import Path
import stat
import subprocess
from types import SimpleNamespace
import zipfile

import numpy as np

from . import body_names, catalog, jumps, replay, report, safe_tree, saved, timeline, video, video_sync
from .video_sync import FPS

OBS_DELAY = .7  # Same first-frame estimate as walkthrough video.
MIN_RUN = 10.
WINDOW = 30
LABELS = dict(jump='jumped', freeze='froze', loss='lost tracking', disconnect='disconnected')
RUN = 'Movement without a marked glitch'


@dataclass(frozen=True)
class Cue:
    start: float
    end: float
    text: str
    glitch: bool = True
    point: bool = False


@dataclass(frozen=True)
class Recording:
    name: str
    session: str
    start: datetime
    duration: float
    active: list
    marks: list
    incomplete: bool


def recording(body, activity, section):
    """Keep just what the list needs from an opened Timeline or a saved one."""
    name = body['recording']
    duration = activity['duration_s']
    if (body.get('anonymized') or not 0 < duration < math.inf
            or body.get('cut_off') and name.lower().endswith('-last')):
        return None
    start = catalog.capture_start(name + '.lhraw', duration)
    if not start:
        return None
    names = body_names.owners(body)
    labels = {key: names.get(key, f'Device {i}').removeprefix('Your ').capitalize()
              for i, key in enumerate(body['devices'], 1)}
    marks = []
    for clip in activity['clips']:
        for event in clip['evidence']:
            kind = event['kind']
            if event.get('not_worn') or kind not in LABELS:
                continue
            a, b = event['start_s'], event['end_s']
            if kind == 'disconnect':
                b = a + event['duration_s'] if event.get('duration_s') is not None else duration
            # Hold point marks for a second so they can be read. Never call that second clear.
            point = kind == 'jump' or a == b
            end = min(duration, max(b, a + 1) if point else b)
            marks.append(Cue(a, end, labels.get(event['device'], 'Device') + ' ' + LABELS[kind], point=point))
    rows = jumps.devices(section)
    incomplete = bool(activity.get('unplaced_problems') or rows is None or any(
        row['large_jumps'] > len(row['largest_jumps']) or row['freezes'] > len(row['longest_freezes'])
        for row in rows.values()))
    # Timeline also keeps unknown seconds and seconds with a warning in "active".
    moving = np.zeros(math.ceil(duration), bool)
    for device in activity['devices'].values():
        bins = device['bins']
        moving[:len(bins)] |= [b['activity'] in ('light', 'active', 'fast') for b in bins]
    active = [(a + l, a + r) for a, b in activity['active']
              for l, r in timeline.spans(moving[int(a):math.ceil(b)], b-a)]
    return Recording(name, body['session_id'], start, duration, active, marks, incomplete)


@dataclass(frozen=True)
class Part:
    rec: Recording
    offset: float
    note: str = 'Estimated from file names'

    def bounds(self, length):
        return max(0., -self.offset), min(length, self.rec.duration - self.offset)


@dataclass(frozen=True)
class Take:
    path: Path
    signature: tuple
    length: float
    parts: list


@dataclass
class ListResult:
    videos: list
    unnamed: int = 0
    outside: int = 0
    unreadable: int = 0


def probe(executable, path):
    """Read durations only. No frames, thumbnails, audio analysis or log files in the folder."""
    run = subprocess.run([executable, '-v', 'error', '-probesize', '32768', '-analyzeduration', '1',
                          '-select_streams', 'v:0', '-show_entries', 'stream=duration:format=duration',
                          '-of', 'json', *video_sync.media_options(path), path],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                         timeout=5, creationflags=replay.NO_WINDOW, check=True)
    info = json.loads(run.stdout)
    length = float(info['streams'][0].get('duration') or info['format']['duration'])
    if not 0 < length < math.inf:
        raise ValueError
    return length


def _signature(path):
    info = replay._physical_entry(path, stat.S_ISREG)
    if not info or replay.local_path(path) != path:
        raise ValueError
    return replay.file_signature(info)


def _check_video(take):
    if _signature(take.path) != take.signature:
        raise ValueError


def scan(folder, records, progress=None, cancel=None):
    folder = replay.local_path(folder)
    records = sorted(records, key=lambda r: r.start)
    files = sorted(p for p in folder.iterdir() if p.suffix.lower() in video_sync.VIDEO_FORMATS)
    result = ListResult([])
    last = max(r.start + timedelta(seconds=r.duration) for r in records)
    tool = None
    for i, path in enumerate(files):
        replay.check_cancel(cancel)
        if progress:
            progress(f'Checking video times ({i+1} of {len(files)})', .1 + .85*i/len(files))
        try:
            start = video_sync.clock(path, None, 'video') + timedelta(seconds=OBS_DELAY)
        except (ValueError, OverflowError):
            result.unnamed += 1
            continue
        if start >= last:
            result.outside += 1
            continue
        if tool is None:
            _, tool = video.tools(None)
        try:
            before = _signature(path)
            length = probe(tool, path)
            if _signature(path) != before:
                raise ValueError
        except (ValueError, OSError, KeyError, IndexError, TypeError, subprocess.SubprocessError):
            result.unreadable += 1
            continue
        parts = [Part(r, (start - r.start).total_seconds()) for r in records]
        parts = [p for p in parts if -length < p.offset < p.rec.duration]
        if parts:
            result.videos.append(Take(path, before, length, parts))
        else:
            result.outside += 1
    return result


def cues(take):
    """Clip before testing the minimum length. A mark from either replay breaks a shared stretch."""
    marks, spans = [], []
    for part in take.parts:
        lo, hi = part.bounds(take.length)

        def clip(a, b):
            return round(max(lo, a - part.offset), 3), round(min(hi, b - part.offset), 3)

        for row in part.rec.marks:
            if row.point and row.start < part.offset:
                continue
            a, b = clip(row.start, row.end)
            if a < b:
                marks.append(replace(row, start=a, end=b))
        if not part.rec.incomplete:
            spans.extend(clip(*pair) for pair in part.rec.active)
    marks.sort(key=lambda c: c.start)
    # Keep different recordings separate, including when their endpoints touch.
    runs = []
    for a, b in sorted(spans):
        if runs:
            a = max(a, runs[-1].end)
        for row in marks:
            if row.start >= b:
                break
            if round(row.start - a, 3) >= MIN_RUN:
                runs.append(Cue(a, row.start, RUN, False))
            a = max(a, row.end)
        if round(b - a, 3) >= MIN_RUN:
            runs.append(Cue(a, b, RUN, False))
    return sorted(marks + runs, key=lambda c: c.start)


def time(t):
    return report.recording_time(t, 3).rstrip('0').rstrip('.')


def line(cue):
    if cue.point:
        return f'{time(cue.start)}   {cue.text}'
    return f'{time(cue.start)} to {time(cue.end)}   {cue.text}'


def copy_times(take):
    text = '\n'.join(['Video times (estimated from the replay)', *(line(c) for c in cues(take))])
    _check_video(take)
    return text


def _stamp(t):
    minutes, ms = divmod(round(1000*t), 60000)
    return f'{minutes//60:02}:{minutes%60:02}:{ms//1000:02},{ms%1000:03}'


def subtitles(take):
    """Split overlapping marks at each change so a player with one subtitle line keeps both."""
    changes = {}
    for i, cue in enumerate(cues(take)):
        changes.setdefault(cue.start, []).append((i, cue.text))
        changes.setdefault(cue.end, []).append((i, None))
    active, blocks = {}, []
    start = 0.
    for end, changes_at_end in sorted(changes.items()):
        if active:
            text = '\n'.join(dict.fromkeys(active.values()))
            blocks.append(f'{len(blocks)+1}\n{_stamp(start)} --> {_stamp(end)}\n{text}\n')
        for i, text in changes_at_end:
            if text is None:
                del active[i]
            else:
                active[i] = text
        start = end
    return '\n'.join(blocks)


def save(take, folder):
    target = replay._scratch_location(replay.local_path(folder)) / take.path.with_suffix('.srt').name
    saved.check_output(target)
    text = subtitles(take)
    if not text:
        raise ValueError
    _check_video(take)
    with target.open('x', encoding='utf-8') as stream:
        stream.write(text)


def _signal(pos, step):
    """The replay's summed speed on the video clock. Never measure across gaps or large jumps."""
    distance = np.linalg.norm(np.diff(pos, axis=0), axis=2)
    speed = np.where(distance <= .8, distance / step, 0.).clip(0, 6).sum(axis=1)
    # Positions are averages within a bin. Their difference belongs between the two bin centres.
    return np.interp(np.arange(round(len(pos)*step*FPS)) / FPS, (np.arange(len(speed)) + 1)*step, speed)


def speed(session, cancel):
    """Use only an intact saved grid with the report's exact positions. Never start a replay."""
    root = saved.location()
    try:
        with saved._directory(root):
            for path in root.iterdir():
                if not saved._ENTRY.fullmatch(path.name):
                    continue
                replay.check_cancel(cancel)
                try:
                    with safe_tree.held(path):
                        _, digests, _ = saved._inspect(path)
                        if 'cache.npz' not in digests:
                            continue
                        with saved._reader(path / 'cache.npz') as stream:
                            digest = hashlib.sha256()
                            for chunk in iter(lambda: stream.read(1 << 20), b''):
                                replay.check_cancel(cancel)
                                digest.update(chunk)
                            if digest.hexdigest() != digests['cache.npz']:
                                continue
                            stream.seek(0)
                            info, data = report.load(stream, 'pos', 'kind')
                        pos = data['pos']
                        if hashlib.sha256(np.ascontiguousarray(pos)).hexdigest()[:16] == session:
                            return _signal(np.where((data['kind'] == 1)[..., None], pos, np.nan), info['bin_s'])
                except (OSError, ValueError, TypeError, KeyError, EOFError, zipfile.BadZipFile):
                    continue
    except OSError:
        pass
    return None


def _check(take, part, ffmpeg, cancel):
    lo, hi = part.bounds(take.length)
    intervals = [(max(lo, a - part.offset), min(hi, b - part.offset)) for a, b in part.rec.active]
    a, b = max(intervals, key=lambda pair: pair[1] - pair[0], default=(lo, lo))
    if b - a < MIN_RUN:
        return replace(part, note='Too little movement. Kept the file times.')
    signal = speed(part.rec.session, cancel)
    if signal is None:
        return replace(part, note='No saved positions. Kept the file times.')
    first = math.ceil(max(a, (a + b - WINDOW) / 2) * FPS)
    count = min(WINDOW * FPS, math.floor(b * FPS) - first)
    replay.check_cancel(cancel)
    with safe_tree.TemporaryFolder(prefix='walkthrough-motion-') as scratch:
        args = SimpleNamespace(video=take.path, out=Path(scratch), cancel=cancel)
        movement = video_sync.motion(ffmpeg, args, first, count)
    replay.check_cancel(cancel)
    match = video_sync.correlate(movement, signal, round(part.offset * FPS) + first)
    if match.weak:
        return replace(part, note='Movement was unclear. Kept the file times.')
    change = match.offset / FPS
    return replace(part, offset=part.offset + change, note=f'Matched movement ({change:+.2f} s)')


def refine(take, cancel=None):
    """Only on request, once per recording. Always start with the original estimate on a retry."""
    replay.check_cancel(cancel)
    _check_video(take)
    ffmpeg, _ = video.tools(None)
    start = video_sync.clock(take.path, None, 'video') + timedelta(seconds=OBS_DELAY)
    parts = [_check(take, Part(p.rec, (start - p.rec.start).total_seconds()), ffmpeg, cancel) for p in take.parts]
    _check_video(take)
    return replace(take, parts=parts)
