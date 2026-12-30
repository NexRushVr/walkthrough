"""FFmpeg composition and delivery formats for the tracking video."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from . import replay
from .video_sync import FPS, frame_grid, media_error, media_input, short_video, video_input


WIDTH, HEIGHT = 2160, 1920
ORANGE = '0xf5a64b'
COMMON = ['-hide_banner', '-loglevel', 'error', '-nostdin', '-n']
# Use a movie clock that represents both AAC samples and 30/60 Hz video
# frames exactly. Millisecond edit lists shift a delayed stream at each mux.
MP4 = ['-movie_timescale', '48000', '-movflags', '+faststart']
X_SECONDS = 140
SHARE = 'share-1080.mp4'
X_WEB = 'x-web.mp4'


def has_nvenc(ffmpeg):
    """An encoder listed in the build may not work on the installed GPU."""
    for codec in ('hevc_nvenc', 'h264_nvenc'):
        result = subprocess.run([ffmpeg, *COMMON, '-f', 'lavfi', *media_input('color=s=2160x3840:r=60'),
                                 '-frames:v', '1', '-c:v', codec, '-f', 'null', '-'],
                                capture_output=True, creationflags=replay.NO_WINDOW)
        if result.returncode:
            print('Using CPU encoding. A 4K render can take a while.', flush=True)
            return False
    return True


def hevc(hardware, *, panel=False):
    if hardware:
        codec = ['-c:v', 'hevc_nvenc', '-preset', 'p5' if panel else 'p6',
                 '-rc', 'vbr', '-cq', '17', '-b:v', '0']
    else:
        codec = ['-c:v', 'libx265', '-preset', 'fast', '-crf', '17',
                 '-x265-params', 'pools=4:log-level=error']
    return [*codec, '-tag:v', 'hvc1', '-pix_fmt', 'yuv420p', '-colorspace', 'bt709',
            '-color_trc', 'bt709', '-color_primaries', 'bt709', '-color_range', 'tv']


def source_audio(audio, start):
    """Trim the same preroll from embedded audio and retain any stream offset."""
    if not audio:
        return ['-an']
    lead = min(start, FPS)
    trim = ['-af', f'atrim=start={lead / FPS:.9f},asetpts=PTS-{lead}/({FPS}*TB)'] if lead else []
    return ['-map', '0:a:0', *trim]


def top_filter(rotate, zoom, start=0):
    turn = {'none': '', 'cw': 'transpose=1,', 'ccw': 'transpose=2,'}[rotate]
    height = round(HEIGHT * zoom / 2) * 2
    return (f'[0:v:0]{frame_grid(start)},{turn}scale=-2:{height}:flags=lanczos,'
            f'crop=min(iw\\,{WIDTH}):{HEIGHT}:(iw-ow)/2:(ih-oh)/2,'
            f'pad={WIDTH}:{HEIGHT}:(ow-iw)/2:0:black,setsar=1,setpts=PTS-STARTPTS[top]')


def graph(args, duration, logo_input, start=0):
    """Only fixed relative textfile names enter this graph. Text is literal."""
    w, h = WIDTH, HEIGHT
    font = r'C\:/Windows/Fonts/'
    card = bool(args.end_title) and not args.no_end_card and duration >= 12
    enable = f"enable='gte(t,{duration - 5.5:.6f})'"
    chains = [top_filter(args.rotate, args.top_zoom, start), '[1:v:0]setpts=PTS-STARTPTS[bottom]']
    stack = (f'[top][bottom]vstack=inputs=2,trim=duration={duration:.9f},'
             f'drawbox=x=0:y={h - 6}:w={w}:h=12:color={ORANGE}:t=fill')
    if args.label:
        stack += (f",drawtext=fontfile='{font}seguisb.ttf':textfile=label.txt:expansion=none:"
                  f'fontsize=46:fontcolor=white:box=1:boxcolor=0x10151e@0.72:boxborderw=22:x=60:y={h - 116}')
    if logo_input is not None:
        logo = f'[{logo_input}:v:0]format=rgba'
        if card:
            chains.append(logo + ',split[small][large]')
            chains.append('[large]scale=1000:-1:flags=lanczos[badge]')
            logo = '[small]'
        else:
            logo += ','
        chains.append(logo + 'scale=380:-1:flags=lanczos,colorchannelmixer=aa=0.92[logo]')
        chains.append(stack + '[stack]')
        stack = f'[stack][logo]overlay=x={w}-w-52:y=52'
        if card:
            chains.append(stack + '[marked]')
            stack = f'[marked][badge]overlay=x=({w}-w)/2:y={2*h - 658}-h:{enable}'
    if card:
        stack += (f",drawtext=fontfile='{font}segoeuib.ttf':textfile=title.txt:expansion=none:"
                  f'fontsize=74:fontcolor=white:box=1:boxcolor=0x10151e@0.85:boxborderw=34:'
                  f'x=(w-tw)/2:y={2*h - 560}:{enable}')
    chains.append(stack + ',format=yuv420p[v]')
    return ';'.join(chains)


def master_command(args, ffmpeg, hardware, panel, start, end, audio):
    duration = (end - start) / FPS
    seek = ['-ss', f'{start / FPS:.9f}', '-t', f'{duration:.9f}']
    command = [ffmpeg, *COMMON, *video_input(args.video, start, end), *media_input(panel)]
    amap = source_audio(audio, start)
    if args.audio:
        command += [*seek, *media_input(args.audio)]
        amap = ['-map', '2:a:0']
    logo_input = None
    if args.logo:
        logo_input = 3 if args.audio else 2
        command += media_input(args.logo)
    return [*command, '-filter_complex', graph(args, duration, logo_input, start), '-map', '[v]', *amap,
            *hevc(hardware), '-c:a', 'aac', '-b:a', '320k', '-ar', '48000', '-r', str(FPS),
            '-t', f'{duration:.9f}', '-map_metadata', '-1', '-map_chapters', '-1',
            *MP4, 'master.mp4']


def share_command(ffmpeg, hardware, name, frames):
    command = [ffmpeg, *COMMON, *media_input('master.mp4')]
    for target in (name,) if isinstance(name, str) else name:
        command += _share_output(hardware, target, frames)
    return command


def _share_output(hardware, name, frames):
    # The web guide lists a 1900 px portrait ceiling. 1062 x 1888 is
    # the largest even 9:16 frame within that limit. Keep the full HD
    # version for players and services that accept 1920 px.
    size = '1062:1888' if name == X_WEB else '1080:1920'
    codec = ['h264_nvenc', '-preset', 'p6', '-rc', 'vbr'] if hardware else ['libx264', '-preset', 'fast']
    return ['-vf', f'fps=30,scale={size}:flags=lanczos,setsar=1',
            '-c:v', *codec, '-profile:v', 'high', '-level', '4.1', '-b:v', '12M',
            '-maxrate', '16M', '-bufsize', '16M', '-pix_fmt', 'yuv420p', '-g', '60', '-bf', '2',
            '-c:a', 'aac', '-ac', '2', '-b:a', '192k', '-ar', '48000',
            # Discard decoded AAC padding, especially on a 140-second cut.
            '-t', f'{frames / FPS:.9f}', *MP4, name]


def check_output(out, paths):
    if (out.exists() and not out.is_dir()) or any(os.path.lexists(p) for p in paths):
        raise ValueError('This output already exists. Keep the original and run again with '
                         'a new folder, for example --out "second-cut".')


def outputs(out, tag, frames):
    targets = {'master.mp4': out / f'{tag}-master-hevc.mp4',
               SHARE: out / f'{tag}-{SHARE}', 'check.jpg': out / f'{tag}-check.jpg'}
    if frames <= X_SECONDS * FPS:
        targets[X_WEB] = out / f'{tag}-{X_WEB}'
    else:
        print(f'Warning: this cut exceeds the {X_SECONDS}-second X web limit. Keeping the full share copy. '
              'Use --start and --end for a shorter X copy.', file=sys.stderr)
    check_output(out, targets.values())
    return targets


def _check_space(folder, needed, purpose):
    free = shutil.disk_usage(folder).free
    if free < needed:
        raise replay.InsufficientSpace(f'{purpose} needs {needed / 1e9:.2f} GB '
                                       f'but only {free / 1e9:.2f} GB is free.')


def check_space(scratch, targets, frames):
    """Estimate variable-rate HEVC space, then check actual sizes at delivery."""
    out = targets[SHARE].parent
    volume = next(p for p in (out, *out.parents) if p.exists())
    # Budget 60 Mbit/s for the master, 24 for the panel, 17 per AVC copy.
    seconds = frames / FPS
    delivery = int((60 + 17 * (1 + (X_WEB in targets))) * 125000 * seconds) + 2_000_000
    working = delivery + int(24 * 125000 * seconds)
    if volume.stat().st_dev == scratch.stat().st_dev:
        _check_space(scratch, working + delivery, 'Video scratch and output')
    else:
        _check_space(scratch, working, 'Video scratch')
        _check_space(volume, delivery, 'Video output')


def _publish(staged, target):
    if os.name == 'nt':
        # Windows rename fails if the destination exists, even in a race.
        staged.rename(target)
    else:
        # POSIX rename overwrites. Creating a hard link is exclusive.
        os.link(staged, target)


def deliver(scratch, targets, *, verify=None):
    """Complete all copies on the output volume before exposing any final name."""
    out = next(iter(targets.values())).parent
    out.mkdir(parents=True, exist_ok=True)
    _check_space(out, sum((scratch / name).stat().st_size for name in targets), 'Video output')
    pending = {}
    try:
        for name, target in targets.items():
            with (scratch / name).open('rb') as reader, tempfile.NamedTemporaryFile(
                    dir=out, prefix='.walkthrough-', suffix='.part', delete=False) as writer:
                pending[target] = Path(writer.name)
                shutil.copyfileobj(reader, writer)
                writer.flush()
                os.fsync(writer.fileno())
        # Decoding, encoding and even staging large copies can take minutes.
        # Recheck once all bytes are ready, before exposing the first name.
        if verify is not None:
            verify()
        for target, staged in pending.items():
            _publish(staged, target)
    finally:
        for staged in pending.values():
            staged.unlink(missing_ok=True)


def encode(command, scratch):
    result = subprocess.run(command, cwd=scratch, capture_output=True, creationflags=replay.NO_WINDOW)
    if result.returncode:
        raise RuntimeError(media_error('FFmpeg', result.returncode, result.stderr, scratch.parent,
                                       Path(command[-1]).stem))
    if command[-1] == 'check.jpg':
        image = scratch / 'check.jpg'
        if not image.is_file() or not image.stat().st_size:
            raise RuntimeError(short_video(0, 1, result.stderr, scratch.parent, 'check'))


def compose(args, ffmpeg, hardware, scratch, panel, start, end, audio, targets, *, verify=None):
    print('Encoding the vertical HEVC master...', flush=True)
    (scratch / 'label.txt').write_text(args.label, encoding='utf-8')
    (scratch / 'title.txt').write_text(args.end_title, encoding='utf-8')
    encode(master_command(args, ffmpeg, hardware, panel, start, end, audio), scratch)
    finish(ffmpeg, hardware, scratch, end - start, targets, verify=verify)


def finish(ffmpeg, hardware, scratch, frames, targets, *, verify=None):
    """Share the same delivery encodes and staged publication between styles."""
    copies = [name for name in (SHARE, X_WEB) if name in targets]
    # One CPU decode feeds both sizes. Keep NVENC jobs separate so only
    # one hardware encoder session is required.
    if copies:
        jobs = [(name,) for name in copies] if hardware else [copies]
        for job in jobs:
            print(f'Encoding {" and ".join(job)} at 30 fps...', flush=True)
            encode(share_command(ffmpeg, hardware, job, frames), scratch)
        if X_WEB in copies and (scratch / X_WEB).stat().st_size > 512_000_000:
            raise ValueError('The X copy exceeds 512 MB. Choose a shorter cut.')

    # Seek directly to three frames, including the closing title when enabled.
    command = [ffmpeg, *COMMON]
    for fraction in (.05, .5, .95):
        frame = min(frames - 1, int(frames * fraction))
        command += ['-ss', f'{frame / FPS:.9f}', *media_input('master.mp4')]
    filters = ''.join(f'[{i}:v:0]scale=540:960[s{i}];' for i in range(3))
    encode([*command, '-filter_complex', filters + '[s0][s1][s2]hstack=inputs=3',
            '-frames:v', '1', '-q:v', '3', 'check.jpg'], scratch)
    deliver(scratch, targets, verify=verify)
