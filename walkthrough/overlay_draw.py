"""Optical ray strengths and a native-resolution, black-backed RGB layer."""

import json
import math

import cv2
import numpy as np
from scipy.optimize import linear_sum_assignment

from . import recording
from .overlay_fit import WIDTH, HEIGHT, project
from .video_sync import FPS
from .video_tracking import _key


def strengths(path, events, context, stations, times, valid):
    """Count sensor hits +/-100 ms around each frame. Never light a lost pose."""
    print('Reading optical coverage...', flush=True)
    devices = {d: i for i, d in enumerate(context['devices'])}
    channels = {}
    fallback = {}
    for i, station in enumerate(stations):
        ch = station['label'].removeprefix('Ch ')
        if ch.isdigit():
            channels[int(ch) - 1] = i
        else:
            fallback[context['station_ids'][i]] = i
    epoch = context['epoch']
    light = np.zeros((len(times), len(stations), len(devices)), np.float32)

    # The outer boundaries of successive 200 ms windows lie on one grid.
    # Accumulate into bins directly instead of storing all sensor reports.
    left = times[0] - .1
    bins = np.zeros((len(times) + 12, len(stations), len(devices)), np.int32)

    class Hits(recording.Sink):
        def on_lh2_sensor(self, serial, ep, host, time_s, channel, sensor):
            if serial in devices and channel in channels:
                k = math.floor((host - epoch - left) * FPS)
                if 0 <= k < len(bins):
                    bins[k, channels[channel], devices[serial]] += 1

    if channels:
        decoder = recording.Decoder(Hits())
        for entry in recording.open_lhraw(path):
            if entry[0] == 'endpoint':
                decoder.add_endpoint(entry[1])
                continue
            elapsed = entry[1] - epoch
            if elapsed > times[-1] + 1:
                break
            if elapsed <= 10 or elapsed >= left - 5:
                decoder.on_report(*entry[1:])
        sums = np.cumsum(bins, axis=0, dtype=np.int32)
        counts = sums[11:-1].copy()
        counts[1:] -= sums[:-13]
        light[:] = np.sqrt(np.clip(counts / 70., 0, 1))

    # No unique numeric channel (including Lighthouse 1): use only the
    # stations actually listed on valid replay poses near this frame.
    if fallback:
        with events.open('rb') as stream:
            for line in stream:
                if b'"bases"' not in line:
                    continue
                row = json.loads(line)
                if not row.get('valid') or row.get('serial') not in devices:
                    continue
                frame = round((row['t'] - epoch - times[0]) * FPS)
                if -2 <= frame < len(times) + 2:
                    for key in row['bases']:
                        index = fallback.get(_key(key))
                        if index is not None:
                            light[max(0, frame-2):frame+3, index, devices[row['serial']]] = .65
    light *= valid[:, None, :]
    if not light.any():
        print('Warning: no matching optical coverage. Drawing trackers without rays.')
    return light


def layout(stations, fit, xy):
    """Keep the fitted anchors. Allocate non-overlapping perimeter labels once per cut."""
    pixels, z = project([s['position'] for s in stations], fit['camera'], fit['center'])
    # Each slot has room for the longest fallback label plus the station glyph.
    slots = np.array([(x, y) for x in (62, WIDTH - 62) for y in range(64, HEIGHT - 40, 96)] +
                     [(x, y) for y in (64, HEIGHT - 64) for x in range(180, WIDTH - 100, 120)])
    center = np.array([WIDTH, HEIGHT]) / 2
    direction = pixels - center
    edge = center + direction / np.maximum(1, np.max(abs(direction) / (center - 42), axis=1, keepdims=True))
    # Blend the border intersection with the nearest point on the image.
    # This keeps high and low stations apart even for narrow portrait crops.
    edge = .35 * edge + .65 * np.clip(pixels, 0, [WIDTH, HEIGHT])
    costs = np.linalg.norm(edge[:, None] - slots, axis=2)
    # Prefer empty margins over the path of a head, foot or passing hand.
    samples = xy[::max(1, len(xy) // 240)].reshape(-1, 2)
    for k, slot in enumerate(slots):
        near = np.linalg.norm(samples - slot, axis=1)
        costs[:, k] += 420 * np.mean(near < 110) * xy.shape[1] + max(0, 100 - near.min()) * 2
    order, selected = linear_sum_assignment(costs)
    if len(order) != len(stations):
        raise ValueError('Too many stations for the overlay. Check the room map.')
    layout = []
    for i, label in zip(order, slots[selected]):
        x, y = pixels[i]
        visible = z[i] > .05 and 21 <= x <= WIDTH - 21 and 21 <= y <= HEIGHT - 21
        anchor = pixels[i] if visible else label - [0, 13]
        layout.append((anchor, label + [0, 21], visible))
    return layout


def _pixel(point):
    return tuple(round(float(c) * 3) for c in point)


def _line(image, a, b, color, width):
    cv2.line(image, _pixel(a), _pixel(b), color, width, cv2.LINE_AA)


def _tag(label, title):
    (w, h), _ = cv2.getTextSize(title, cv2.FONT_HERSHEY_DUPLEX, 1.42, 2)
    x, y = _pixel(label)
    return (x-w//2-20, y-34), (x+w//2+20, y+34), (x-w//2, y+h//2)


def backings(stations, bases):
    """Dim only the station badges. Screen alone cannot cover a white background."""
    for station, (anchor, label, visible) in zip(stations, bases):
        a, b, _ = _tag(label, station['label'])
        if visible:
            yield (*a, b[0]-a[0], b[1]-a[1])
        else:
            top = _pixel(anchor)[1] - 60
            yield (a[0], top, b[0]-a[0], b[1]-top)


def _station(image, anchor, label, visible, title):
    """Bevelled base, optical window and a compact channel tag."""
    if visible:
        _line(image, anchor, label, (78, 86, 95), 2)
    x, y = _pixel(anchor)
    def face(points, color):
        poly = np.int32(points) * 3 + [x, y]
        cv2.fillConvexPoly(image, poly.astype(np.int32), color, cv2.LINE_AA)
    face([(-17, -11), (9, -14), (17, -8), (-10, -4)], (180, 222, 225))
    face([(-17, -11), (-10, -4), (-9, 15), (-16, 8)], (83, 107, 113))
    face([(-10, -4), (17, -8), (16, 11), (-9, 15)], (116, 141, 148))
    face([(-8, -3), (15, -6), (14, 9), (-7, 13)], (24, 31, 32))
    cv2.circle(image, (x+10, y+10), 13, (139, 180, 184), 2, cv2.LINE_AA)
    cv2.circle(image, (x+10, y+10), 6, (196, 244, 215), -1, cv2.LINE_AA)
    a, b, origin = _tag(label, title)
    cv2.rectangle(image, a, b, (15, 16, 11), -1)
    cv2.rectangle(image, a, b, (91, 107, 105), 2, cv2.LINE_AA)
    cv2.putText(image, title, origin, cv2.FONT_HERSHEY_DUPLEX, 1.42, (203, 231, 240), 2, cv2.LINE_AA)


def _glow(image, center, kernel):
    r = len(kernel) // 2
    x, y = center
    x0, y0 = max(0, x-r), max(0, y-r)
    x1, y1 = min(image.shape[1], x+r+1), min(image.shape[0], y+r+1)
    if x1 > x0 and y1 > y0:
        patch = image[y0:y1, x0:x1]
        cv2.add(patch, kernel[y0-y+r:y1-y+r, x0-x+r:x1-x+r], dst=patch)


def layers(payload, bases, xy, valid, strength, *, labels=False):
    """Yield one 4K BGR layer at a time. Screen blending leaves black transparent."""
    tracks = payload['tracks']
    stations = payload['stations']
    grid = np.arange(-96, 97) ** 2
    kernel = np.uint8(np.exp(-(grid[:, None] + grid) / 2500)[..., None] * [47, 68, 27])
    mint, cyan, amber = (192, 255, 110), (255, 245, 153), (64, 151, 255)
    xy = np.clip(xy, -10000, 10000)
    for f, points in enumerate(xy):
        image = np.zeros((HEIGHT * 3, WIDTH * 3, 3), np.uint8)
        for i, j in zip(*np.nonzero(strength[f])):
            anchor = bases[i][0]
            end = points[j]
            phase = (f / FPS * 1.2 + i * .37 + j * .61) % 1
            power = float(strength[f, i, j]) ** .56 * (.28 if tracks[j]['part'] != 'head' else .16)
            tint = cyan if i % 2 else mint
            _line(image, anchor, end, tuple(v * power for v in tint), 2)
            _line(image, anchor + (end-anchor) * phase, anchor + (end-anchor) * min(1, phase+.046),
                  tuple(v * power * 1.85 for v in tint), 3)
        for s, (anchor, label, visible) in zip(stations, bases):
            _station(image, anchor, label, visible, s['label'])
        for a, b in payload['links']:
            first, last = points[a], points[b]
            if tracks[a]['part'] == 'head':
                first = first + (last-first) * min(1., 31 / max(1., np.linalg.norm(last-first)))
            color = (217, 250, 192) if valid[f, a] and valid[f, b] else amber
            _line(image, first, last, color, 6)
        for j, track in enumerate(tracks):
            color = (mint if track['side'] <= 0 else cyan) if valid[f, j] else amber
            dot = _pixel(points[j])
            if labels and 0 <= dot[0] < image.shape[1] and 0 <= dot[1] < image.shape[0]:
                title = track['name']
                font = cv2.FONT_HERSHEY_DUPLEX
                width = cv2.getTextSize(title, font, 1.15, 2)[0][0]
                x = dot[0] + 36 if dot[0] + width + 44 < image.shape[1] else dot[0] - width - 36
                pos = (x, min(image.shape[0]-14, max(36, dot[1]-18)))
                cv2.putText(image, title, pos, font, 1.15, color, 2, cv2.LINE_AA)
            if track['part'] == 'head':
                cv2.circle(image, dot, 93, color, 3, cv2.LINE_AA)
                cv2.circle(image, dot, 85, (74, 100, 65), 1, cv2.LINE_AA)
                continue
            if track['part'] == 'foot':
                for k in range(min(22, f), 0, -1):
                    if valid[f-k:f-k+2, j].all():
                        _line(image, xy[f-k, j], xy[f-k+1, j], tuple(c*(23-k)/56 for c in color), 2)
            _glow(image, dot, kernel)
            cv2.circle(image, dot, 26, color, -1, cv2.LINE_AA)
            cv2.circle(image, dot, 26, (230, 255, 236), 3, cv2.LINE_AA)
            cv2.circle(image, (dot[0]-7, dot[1]-8), 7, (240, 255, 240), -1, cv2.LINE_AA)
        yield image
