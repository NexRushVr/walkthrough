"""Synthetic fixed-camera and overlay tests."""

import argparse
import json

import numpy as np
import pytest

from walkthrough import overlay_fit as fit
from walkthrough import video


def marks(tmp_path, rows):
    path = tmp_path / 'points.json'
    path.write_text(json.dumps(rows), encoding='ascii')
    return fit.read_points(path, 120)


ROWS = [[f, role, 10.5, 1279] for f in range(6) for role in ('head', 'Left Hand')]


def test_read_points(tmp_path):
    assert marks(tmp_path, ROWS)[1] == [0, 'left hand', 10.5, 1279]


@pytest.mark.parametrize('row', [
    [0, 'HEAD', 0, 0], [False, 'head', 0, 0], [120, 'head', 0, 0], [-1, 'head', 0, 0],
    [1.5, 'head', 9, 8], [9, '', 0, 0], [8, 0, 1, 2], [6, 'head', False, 5],
    [8, 'head', -1, 0], [9, 'head', 720, 0], [9, 'head', 0, 1280],
    [6, 'head', 1, float('nan')], [7, 'head', 0], {},
])
def test_invalid_point(tmp_path, row):
    with pytest.raises(ValueError, match='Point 13'):
        marks(tmp_path, ROWS + [row])


@pytest.mark.parametrize('rows', [ROWS[:-1], ROWS[:10] + [[0, 'waist', 1, 1], [2, 'waist', 2, 2]]])
def test_too_few(tmp_path, rows):
    with pytest.raises(ValueError, match='12 distinct points across at least 6 frames'):
        marks(tmp_path, rows)


def motion():
    t = np.arange(480) / 60
    p = np.stack((.41 * np.cos(2.9*t), .23 * np.sin(3*t), .38 * np.sin(1.4*t)), axis=1)
    hand = np.stack((.2 * np.sin(9*t), -.44 + .23 * np.sin(t*7), .27 * np.cos(5*t)), axis=1)
    return np.stack((p, p + hand), axis=1)


def test_projection_round_trip():
    pytest.importorskip('scipy')
    p = motion()
    camera = [.94, -.16, 365., 380., 324., 630., .14, -6.]
    center = np.median(p[60:420], axis=(0, 1))
    names = ['head', 'left hand']
    # Fractional lag near the edge of the +/-1 second search.
    ref, _ = fit.project(.75*p[113:473] + .25*p[114:474], camera, center)
    rows = [[f, name, *ref[f, i]] for f in range(0, 360, 13) for i, name in enumerate(names)]
    rows[0][2] += 170  # one bad click
    result = fit.fit(rows, names, p, np.ones(p.shape[:2], bool), 60, 360)
    assert result['correction_seconds'] == pytest.approx(53.25/60, abs=.005)
    assert result['median_px'] < 2 and result['p90_px'] < 4
    # All frames, including the unseen ones.
    predicted, _ = fit.project(p[113:473], result['camera'], result['center'])
    assert np.percentile(np.linalg.norm(ref-predicted, axis=2), 95) < 5


def test_refuse_bad_camera():
    pytest.importorskip('scipy')
    p = motion()
    rng = np.random.default_rng(42)
    rows = [[i, 'head', *rng.uniform([0, 0], [720, 1280])] for i in range(0, 360, 6)]
    with pytest.raises(ValueError, match='Weak camera fit: median .* px'):
        fit.fit(rows, ['head', 'waist'], p, np.ones(p.shape[:2], bool), 60, 360)


def test_rotating_mount_and_fractional_clock():
    pytest.importorskip('scipy')
    pytest.importorskip('cv2')
    from walkthrough.video_overlay import projected

    p = motion()
    names = ['head', 'left hand']
    tracks = [dict(name=name, p=p[:, j].ravel(), flags='0'*480) for j, name in enumerate(names)]
    theta = np.linspace(0, 7*np.pi, len(p))
    q = np.zeros((480, 2, 4))
    q[:, 0, 0] = np.cos(theta/2)
    q[:, 0, 2] = np.sin(theta/2)
    q[:, 1, 0] = 1.
    moved = p.copy()
    moved[:, 0, 0] += .11*np.sin(theta)
    moved[:, 0, 2] += .11*np.cos(theta)
    center = np.median(p[60:420], axis=(0, 1))
    ref, _ = fit.project(.4*moved[34:394] + .6*moved[35:395], [.47, -.1, 320, 320, 350, 590, .13, 4], center)
    rows = [[i, name, *ref[i, j]] for i in range(0, 360, 9) for j, name in enumerate(names)]
    result, xy, valid = projected(dict(firstFrame=20, tracks=tracks), dict(orientations=q), rows, 40, 360, True)
    assert valid.all() and result['correction_seconds'] == pytest.approx(-25.4/60, abs=.003)
    assert abs(result['offsets_m']['head'][2] - .11) < .01
    assert np.median(np.linalg.norm(ref - xy, axis=2)) < 1.


def parse(*flags):
    parser = argparse.ArgumentParser()
    video.add_command(parser.add_subparsers())
    return parser.parse_args(['video', 'movie.mp4', '--recording', 'capture.zip', *flags])


def test_overlay_command():
    pytest.importorskip('cv2')
    from walkthrough import video_overlay

    assert parse().style == 'split'
    args = parse('--style', 'overlay', '--points', 'marks.json', '--fit-offsets', '--rotate', 'ccw',
                 '--audio', 'replacement.wav')
    cmd = video_overlay.master_command(args, 'ffmpeg', False, 120, 240, True, [(20, 10, 40, 50)])
    assert cmd[cmd.index('-movie_timescale') + 1] == '48000'
    assert cmd.count('-i') == cmd.count('-protocol_whitelist') == 3
    assert cmd.count('-ss') == 2 and '2:a:0' in cmd and 'pipe:0' in cmd and '-n' in cmd
    graph = cmd[cmd.index('-filter_complex') + 1]
    assert 'drawbox=20:10:40:50' in graph
    assert 'transpose=2' in graph and 'blend=all_mode=screen' in graph and 'format=gbrp' in graph
    assert all(name not in graph for name in ('drawtext', 'vstack', 'title', 'logo'))
    assert '2160x3840' in cmd and 'libx265' in cmd and '60' in cmd


@pytest.mark.parametrize('flags, message', [
    (['--fit-only'], 'require --style overlay'),
    (['--style', 'overlay'], 'requires --points'),
    (['--points', 'https://example.invalid/a.json', '--style', 'overlay'], 'local disk'),
])
def test_overlay_preflight(monkeypatch, flags, message):
    monkeypatch.setattr(video.replay, '_vrserver_running', lambda: False)
    with pytest.raises(ValueError, match=message):
        video.run(parse(*flags))


def test_fit_only_exclusive(tmp_path, monkeypatch):
    pytest.importorskip('cv2')
    pytest.importorskip('scipy')
    from walkthrough import video_overlay

    out = tmp_path / 'fit'
    scratch = tmp_path / 'scratch'
    scratch.mkdir()
    args = parse('--style', 'overlay', '--points', 'm.json', '--fit-only')
    p = motion()
    names = ['head', 'left hand']
    center = np.median(p[60:420], axis=(0, 1))
    pixels, _ = fit.project(p[60:420], [1, .1, 330, 320, 360, 640, .11, 0], center)
    rows = [[f, name, *pixels[f, i]] for f in range(0, 360, 24) for i, name in enumerate(names)]
    tracks = [dict(p=p[:, i].ravel().tolist(), name=name, flags='0'*480) for i, name in enumerate(names)]
    payload = dict(firstFrame=60, tracks=tracks)
    monkeypatch.setattr(video_overlay, 'alignment', lambda *a: b'picture')
    targets = video_overlay.fit_targets(out, 'overlay')
    video_overlay.run(args, None, scratch, 0, 360, False, targets, payload, 0,
                      dict(orientations=None), rows, None, None)
    assert set(out.iterdir()) == set(targets.values())
    assert json.loads(targets['camera.json'].read_bytes())['median_px'] < 1
    assert targets['alignment.jpg'].read_bytes() == b'picture'
    with pytest.raises(ValueError, match='already exists'):
        video_overlay.fit_targets(out, 'overlay')


def test_alignment_sheet_flags_lost_positions(tmp_path, monkeypatch):
    cv2 = pytest.importorskip('cv2')
    from walkthrough import video_overlay

    # Render the actual fit-only JPEG with one excluded click, one unmarked
    # interruption, and the same positions tracked again on the next tile.
    tracks = [dict(name=n) for n in ('head', 'waist', 'left hand')]
    xy = np.tile([[200., 300.], [240., 680.], [500., 900.]], (6, 1, 1))
    valid = np.ones((6, 3), bool)
    valid[2, [0, 2]] = False
    rows = [[f, name, 420, y] for f in range(6) for name, y in [('head', 300), ('waist', 680)]]
    model = dict(excluded=[rows[4]], held_out_px=1., per_role_px={}, median_px=1., p90_px=2.,
                 correction_seconds=0.)
    monkeypatch.setattr(video_overlay, 'projected', lambda *a: (model, xy, valid))
    monkeypatch.setattr(video_overlay, 'upright_frame', lambda *a: np.zeros((1280, 720, 3), np.uint8))
    args = parse('--style', 'overlay', '--points', 'marks.json', '--fit-only')
    targets = video_overlay.fit_targets(tmp_path / 'fit', 'overlay')
    video_overlay.run(args, None, tmp_path, 0, 6, False, targets, dict(firstFrame=0, tracks=tracks),
                      0, {}, rows, None, None)
    image = cv2.imdecode(np.frombuffer(targets['alignment.jpg'].read_bytes(), np.uint8), cv2.IMREAD_COLOR)
    tiles = [image[y:y+1280, x:x+720] for y in (64, 1408) for x in (0, 720, 1440)]

    def red(tile, x, y):
        b, g, r = np.moveaxis(tiles[tile][y-14:y+15, x-14:x+15].astype(int), -1, 0)
        return ((r > g + 100) & (r > b + 60)).any()

    for x, y in ((200, 300), (500, 900)):
        assert red(2, x, y) and not red(3, x, y)
    assert not red(2, 240, 680)
    # Do not show a calibration error line from a missing position to its click.
    assert tiles[2][298:303, 275:325].max() < 20
    assert tiles[3][298:303, 275:325].max() > 100


@pytest.mark.parametrize('n,m', [(1, 1), (3, 8), (19, 16)])
def test_draw_and_layout(n, m):
    pytest.importorskip('cv2')
    pytest.importorskip('scipy')
    from walkthrough import overlay_draw

    data = dict(tracks=[dict(name=f'Tracker {i+1}', side=0, part='tracker') for i in range(n)],
                stations=[dict(label=f'Station {i+1}', position=[i*2, .5, 0]) for i in range(m)], links=[])
    calibration = dict(camera=[0, 0, 300, 300, 360, 640, .1, 0], center=[0, 0, 0])
    xy = np.array([[[360., 640. + i * 14] for i in range(n)]])
    locations = overlay_draw.layout(data['stations'], calibration, xy)
    assert len({tuple(label) for _, label, _ in locations}) == m
    assert np.allclose(locations[0][0], [360, 490])
    boxes = list(overlay_draw.backings(data['stations'], locations))
    assert len(boxes) == m
    assert all(0 <= x < x+w <= 2160 and 0 <= y < y+h <= 3840 for x, y, w, h in boxes)
    layer = next(overlay_draw.layers(data, locations, xy, np.ones((1, n), bool), np.ones((1, m, n))))
    assert layer.shape == (3840, 2160, 3)
    assert layer[1920, 1080].max() > 200


def test_rays_follow_optical_hits_and_flags(monkeypatch, tmp_path):
    pytest.importorskip('cv2')
    pytest.importorskip('scipy')
    from walkthrough import overlay_draw

    class FakeDecoder:
        def __init__(self, sink):
            self.sink = sink

        def on_report(self, t):
            self.sink.on_lh2_sensor('device', None, t, None, 15, None)

    monkeypatch.setattr(overlay_draw.recording, 'Decoder', FakeDecoder)
    monkeypatch.setattr(overlay_draw.recording, 'open_lhraw', lambda _: [('report', 1.001)] * 35)
    events = tmp_path / 'samples.jsonl'
    events.write_text(json.dumps(dict(t=1, serial='device', valid=True, bases=[9])), encoding='ascii')
    valid = np.ones((20, 1), bool)
    valid[1] = False
    result = overlay_draw.strengths(None, events, dict(epoch=0, devices=['device'], station_ids=[8, 9]),
                                   [dict(label='Ch 16'), dict(label='Ch b')], 1 + np.arange(20)/60, valid)
    assert result[0, 0, 0] == pytest.approx(np.sqrt(.5))
    assert result[0, 1, 0] > 0 and not result[1].any() and not result[7:].any()
