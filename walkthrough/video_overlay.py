"""Calibrate the fixed camera and screen blend a tracking layer over the video."""

import json
import subprocess

import cv2
import numpy as np

from . import overlay_fit, replay, video_encode
from .overlay_fit import WIDTH, HEIGHT
from .video_sync import FPS, ffmpeg_pipe, frame_grid, media_error, media_input, short_video, video_input


def fit_targets(out, tag):
    paths = {'camera.json': out / f'{tag}-camera.json', 'alignment.jpg': out / f'{tag}-alignment.jpg'}
    video_encode.check_output(out, paths.values())
    return paths


def upright(rotate, scale, start=0, frame=None):
    turn = {'none': '', 'cw': 'transpose=1,', 'ccw': 'transpose=2,'}[rotate]
    w, h = WIDTH * scale, HEIGHT * scale
    select = f'select=eq(n\\,{frame}),' if frame is not None else ''
    return (f'{frame_grid(start)},{select}{turn}scale=-2:{h}:flags=lanczos,crop=min(iw\\,{w}):{h},'
            f'pad={w}:{h}:(ow-iw)/2:0:black,setsar=1,setpts=PTS-STARTPTS')


def master_command(args, ffmpeg, hardware, start, end, audio, backings=()):
    duration = (end - start) / FPS
    seek = ['-ss', f'{start / FPS:.9f}', '-t', f'{duration:.9f}']
    command = [ffmpeg, *video_encode.COMMON, *video_input(args.video, start, end),
               '-f', 'rawvideo', '-pixel_format', 'bgr24', '-video_size', f'{3*WIDTH}x{3*HEIGHT}',
               '-framerate', str(FPS), *media_input('pipe:0')]
    amap = video_encode.source_audio(audio, start)
    if args.audio:
        command += [*seek, *media_input(args.audio)]
        amap = ['-map', '2:a:0']
    # Screen needs full-range RGB. Blending YUV chroma would tint even empty pixels.
    badges = ''.join(f'drawbox={x}:{y}:{w}:{h}:color=black@0.84:t=fill,' for x, y, w, h in backings)
    graph = (f'[0:v:0]{upright(args.rotate, 3, start)},{badges}scale=out_range=pc,format=gbrp[obs];'
             '[1:v:0]format=gbrp[layer];[obs][layer]blend=all_mode=screen:shortest=1,'
             'scale=in_range=pc:out_range=tv:out_color_matrix=bt709,format=yuv420p[v]')
    return [*command, '-filter_complex_threads', '6', '-filter_complex', graph, '-map', '[v]', *amap,
            *video_encode.hevc(hardware), '-c:a', 'aac', '-b:a', '320k', '-ar', '48000', '-r', str(FPS),
            '-t', f'{duration:.9f}', '-map_metadata', '-1', '-map_chapters', '-1',
            *video_encode.MP4, 'master.mp4']


def projected(payload, context, rows, start, count, offsets, *, review=False):
    """Use identical device order and subframe sampling for fitting, checking and drawing."""
    tracks = payload['tracks']
    names = [t['name'] for t in tracks]
    xyz = np.stack([np.reshape(t['p'], (-1, 3)) for t in tracks], axis=1)
    valid = np.stack([np.frombuffer(t['flags'].encode('ascii'), np.uint8) == ord('0') for t in tracks], axis=1)
    q = context['orientations']
    first = payload['firstFrame'] + start
    fit = overlay_fit.fit(rows, names, xyz, valid, first, count, q if offsets else None, review=review)
    for name, delta in fit['offsets_m'].items():
        j = names.index(name)
        xyz[:, j] += overlay_fit.rotations(q[:, j]) @ delta
    t = first + np.arange(count) + FPS * fit['correction_seconds']
    points = overlay_fit.interpolate(xyz, t[:, None], np.arange(len(names)))
    xy, z = overlay_fit.project(points, fit['camera'], fit['center'])
    if np.any(z <= .05) or not np.isfinite(xy).all():
        raise ValueError('Weak camera fit: trackers cross the camera plane. Mark more poses or use --style split.')
    return fit, xy, overlay_fit.tracked(valid, t[:, None], np.arange(len(names)))


def preview_command(args, ffmpeg, start, count, frame=None):
    """Apply the master's seek, 60 Hz grid and native crop before downscaling."""
    graph = upright(args.rotate, 3, start, frame)
    return [ffmpeg, *video_encode.COMMON, *video_input(args.video, start),
            '-vf', graph + f',scale={WIDTH}:{HEIGHT}:flags=area', '-frames:v', str(count),
            '-an', '-f', 'rawvideo', '-pix_fmt', 'bgr24', 'pipe:1']


def upright_frame(args, ffmpeg, start, f):
    result = subprocess.run(preview_command(args, ffmpeg, start, 1, f), capture_output=True,
                            creationflags=replay.NO_WINDOW)
    if result.returncode:
        raise RuntimeError(media_error('FFmpeg', result.returncode, result.stderr, args.out, 'alignment'))
    if len(result.stdout) < WIDTH * HEIGHT * 3:
        raise RuntimeError(short_video(0, 1, result.stderr, args.out, 'alignment'))
    if len(result.stdout) > WIDTH * HEIGHT * 3:
        raise ValueError(f'Could not decode upright frame {f}. Check the video and rotation.')
    return np.frombuffer(result.stdout, np.uint8).reshape(HEIGHT, WIDTH, 3).copy()


def alignment(args, ffmpeg, start, rows, tracks, valid, xy):
    """Six marked moments. A lost position has no measured error against a click."""
    names = [t['name'].lower() for t in tracks]
    frames = sorted({r[0] for r in rows})
    tiles = []
    lost = (72, 97, 255)
    for i in np.linspace(0, len(frames) - 1, 6).round().astype(int):
        f = frames[i]
        image = upright_frame(args, ffmpeg, start, f)
        dots = np.clip(xy[f], -10000, 10000).round().astype(int)
        for j, dot in enumerate(dots):
            if valid[f, j]:
                cv2.circle(image, dot, 6, (60, 60, 60), 4, cv2.LINE_AA)
                cv2.circle(image, dot, 6, (216, 248, 135), 2, cv2.LINE_AA)
            else:
                cv2.drawMarker(image, dot, (40, 40, 40), cv2.MARKER_TILTED_CROSS, 25, 7, cv2.LINE_AA)
                cv2.drawMarker(image, dot, lost, cv2.MARKER_TILTED_CROSS, 25, 4, cv2.LINE_AA)
        for frame, name, x, y in rows:
            if frame != f:
                continue
            mark = (round(x), round(y))
            j = names.index(name)
            if valid[f, j]:
                cv2.line(image, mark, dots[j], (250, 250, 250), 2, cv2.LINE_AA)
                cv2.drawMarker(image, dots[j], (255, 255, 40), cv2.MARKER_CROSS, 27, 4, cv2.LINE_AA)
            cv2.circle(image, mark, 18, (0, 174, 255), 4, cv2.LINE_AA)
        bar = np.full((64, WIDTH, 3), (30, 24, 16), np.uint8)
        legend = [(20, f'Frame {f}', (242, 242, 242)), (264, 'O Click', (0, 174, 255)),
                  (398, '+ Tracked', (255, 255, 40)), (587, 'x Lost', lost)]
        for x, text, color in legend:
            cv2.putText(bar, text, (x, 42), cv2.FONT_HERSHEY_SIMPLEX, .88, color, 2, cv2.LINE_AA)
        tiles.append(np.vstack((bar, image)))
    sheet = np.vstack((np.hstack(tiles[:3]), np.hstack(tiles[3:])))
    return cv2.imencode('.jpg', sheet, [cv2.IMWRITE_JPEG_QUALITY, 94])[1]


def encode(command, scratch, layers):
    with ffmpeg_pipe(command, scratch.parent, 'master', stdin=subprocess.PIPE, cwd=scratch) as proc:
        with proc.stdin:
            for i, image in enumerate(layers, 1):
                proc.stdin.write(memoryview(image).cast('B'))
                if i % 120 == 0:
                    print(f'Overlay: {i} frames', flush=True)


def run(args, ffmpeg, scratch, start, end, audio, targets, payload, origin, context, rows, recording, events,
        *, approved=None, sources=None):
    count = end - start
    verify = None
    if approved is None:
        fit, xy, valid = projected(payload, context, rows, start, count, args.fit_offsets)
        if sources is not None:
            fit['inputs_sha256'] = sources.hashes
            verify = sources.verify
        zero = (origin + payload['firstFrame']) / FPS
        fit.update(start_frame=start, frame_count=count, rotate=args.rotate, sync_seconds=zero,
                   recording_at_video_zero=zero + fit['correction_seconds'])
    else:
        fit, xy, valid = approved.checked()
        verify = approved.checked
        rows = fit['marks']
    if fit['excluded']:
        print('Lost tracking.' + overlay_fit.replacements(fit))
    print(f"Held-out error: {fit['held_out_px']:.2f} px. By role: {fit['per_role_px']}")
    for frame, name, miss in fit.get('held_out_marks', []):
        print(f'Held-out frame {frame}, {name}: {miss:.2f} px')
    print(f"Camera error: median {fit['median_px']:.2f} px, p90 {fit['p90_px']:.2f} px at {WIDTH}x{HEIGHT}. "
          f"Fine timing {fit['correction_seconds']:+.4f} s.", flush=True)
    with (scratch / 'camera.json').open('x', encoding='ascii', newline='\n') as output:
        print(json.dumps(fit, indent=2, allow_nan=False), file=output)
    with (scratch / 'alignment.jpg').open('xb') as output:
        output.write(alignment(args, ffmpeg, start, rows, payload['tracks'], valid, xy))
    if args.fit_only:
        video_encode.deliver(scratch, targets, verify=verify)
        return

    from . import overlay_draw

    replay._check_steamvr()
    video_encode.check_space(scratch, targets, count)
    hardware = video_encode.has_nvenc(ffmpeg)
    times = fit['recording_at_video_zero'] + (start + np.arange(count)) / FPS
    strength = overlay_draw.strengths(recording, events, context, payload['stations'], times, valid)
    if args.keep_scratch:
        np.savez(scratch / 'projection.npz', xy=xy, valid=valid, strength=strength,
                 names=[t['name'] for t in payload['tracks']])
    print('Drawing the overlay and encoding the vertical HEVC master...', flush=True)
    bases = overlay_draw.layout(payload['stations'], fit, xy)
    backings = overlay_draw.backings(payload['stations'], bases)
    layers = overlay_draw.layers(payload, bases, xy, valid, strength, labels=args.tracker_labels)
    if approved is not None:
        approved.verify_inputs()
    encode(master_command(args, ffmpeg, hardware, start, end, audio, backings), scratch, layers)
    video_encode.finish(ffmpeg, hardware, scratch, count, targets, verify=verify)
