"""Draw the Walkthrough app icon and write walkthrough.ico. Needs Pillow only.

The artwork is a dark rounded tile with one base station in the top-left corner, its pale-blue light fan, and a
pale stick figure with green tracking points on the head, hands, hip and feet. Everything is drawn in 512-unit
coordinates at RENDER px and each icon size is downsampled from that one render, so the icon can be rebuilt at any
time:

    python -m walkthrough.app.make_icon [OUT.ico]

Without OUT it rewrites walkthrough.ico beside this file. OUT must be a new file: it never replaces another. theme.mark draws the same shapes for the sidebar.
"""

import os
from pathlib import Path
import stat
import sys

RENDER = 1024
K = RENDER / 512
SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
ICO = Path(__file__).with_name('walkthrough.ico')

# Palette: the sidebar tile and accents from theme.py, plus the tracking green.
NAVY = (33, 47, 69, 255)
PALE = (214, 230, 255, 255)
GREEN = (80, 230, 140, 255)
DARK = (14, 20, 30, 255)
LIGHT = (140, 200, 255, 95)

# Shapes in 512 units. The tile is inset by 8 units on every side.
TILE = (8, 8, 504, 504, 104)
BEAM = ((96, 96), (520, 170), (300, 520))  # runs off the tile and is clipped to it
STATION = (96, 96, 104, 84, 22)  # centre x, centre y, width, height, corner radius
LENS = 22
FIGURE = (300, 120, 1.05)  # centre x, top of the head, scale
POINTS = ((300, 166), (222, 340), (378, 340), (245, 452), (355, 452), (300, 300))
POINT = 24


def _s(value):
    return value * K


def _box(x0, y0, x1, y1):
    return [_s(x0), _s(y0), _s(x1), _s(y1)]


def figure_parts(cx, top, scale):
    """The stick figure as (head centre, head radius) and a list of (start, end, width) capsules."""
    head = 44 * scale
    neck = top + 2 * head + 14 * scale
    hip = neck + 110 * scale
    width = 40 * scale
    shoulder = neck + 18 * scale
    capsules = [((cx, neck), (cx, hip), width),
                ((cx, shoulder), (cx - 74 * scale, shoulder + 64 * scale), width * .9),
                ((cx, shoulder), (cx + 74 * scale, shoulder + 64 * scale), width * .9),
                ((cx, hip), (cx - 52 * scale, hip + 100 * scale), width),
                ((cx, hip), (cx + 52 * scale, hip + 100 * scale), width)]
    return (cx, top + head), head, capsules


def beam_on_tile():
    """The light fan clipped to the tile's square bounds, for drawing it as one convex polygon.

    The fan stays clear of the tile's rounded corners, so the square bounds clip it the same way the rounded tile
    mask does in render().
    """
    x0, y0, x1, y1, _ = TILE
    points = list(BEAM)
    for axis, limit, keep in ((0, x0, 1), (0, x1, -1), (1, y0, 1), (1, y1, -1)):
        inside = [(point[axis] - limit) * keep >= 0 for point in points]
        clipped = []
        for i, point in enumerate(points):
            previous = points[i - 1]
            if inside[i] != inside[i - 1]:
                t = (limit - previous[axis]) / (point[axis] - previous[axis])
                clipped.append(tuple(a + (b - a) * t for a, b in zip(previous, point)))
            if inside[i]:
                clipped.append(point)
        points = clipped
    return points


def _tile_mask(size):
    from PIL import Image, ImageDraw

    mask = Image.new('L', size, 0)
    x0, y0, x1, y1, radius = TILE
    ImageDraw.Draw(mask).rounded_rectangle(_box(x0, y0, x1, y1), radius=_s(radius), fill=255)
    return mask


def _capsule(draw, p0, p1, width, fill):
    """Thick line with round caps, in 512 units."""
    draw.line([(_s(p0[0]), _s(p0[1])), (_s(p1[0]), _s(p1[1]))], fill=fill, width=round(_s(width)))
    for x, y in (p0, p1):
        r = width / 2
        draw.ellipse(_box(x - r, y - r, x + r, y + r), fill=fill)


def render():
    """The icon at RENDER x RENDER px, RGBA."""
    from PIL import Image, ImageDraw

    img = Image.new('RGBA', (RENDER, RENDER), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    x0, y0, x1, y1, radius = TILE
    draw.rounded_rectangle(_box(x0, y0, x1, y1), radius=_s(radius), fill=NAVY)

    light = Image.new('RGBA', img.size, (0, 0, 0, 0))
    ImageDraw.Draw(light).polygon([(_s(x), _s(y)) for x, y in BEAM], fill=LIGHT)
    clipped = Image.new('RGBA', img.size, (0, 0, 0, 0))
    clipped.paste(light, (0, 0), _tile_mask(img.size))
    img.alpha_composite(clipped)

    draw = ImageDraw.Draw(img)
    cx, cy, w, h, corner = STATION
    draw.rounded_rectangle(_box(cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2), radius=_s(corner), fill=DARK)
    draw.ellipse(_box(cx - LENS, cy - LENS, cx + LENS, cy + LENS), fill=GREEN)

    (hx, hy), head, capsules = figure_parts(*FIGURE)
    draw.ellipse(_box(hx - head, hy - head, hx + head, hy + head), fill=PALE)
    for start, end, width in capsules:
        _capsule(draw, start, end, width, PALE)
    for x, y in POINTS:
        draw.ellipse(_box(x - POINT, y - POINT, x + POINT, y + POINT), fill=GREEN)
    return img


def frames(sizes=SIZES):
    """{size: RGBA image}, each downsampled straight from the full render."""
    from PIL import Image

    art = render()
    return {size: art.resize((size, size), Image.LANCZOS) for size in sizes}


def write_ico(path=ICO, sizes=SIZES):
    images = frames(sizes)
    largest = images[max(sizes)]
    # Pass every frame so Pillow keeps the hand-downsampled images instead of resizing the largest itself.
    largest.save(path, format='ICO', sizes=[(size, size) for size in sizes],
                 append_images=[images[size] for size in sizes if size != max(sizes)])
    return path


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) > 1:
        print('usage: python -m walkthrough.app.make_icon [OUT.ico]', file=sys.stderr)
        return 2
    out = Path(argv[0]) if argv else ICO
    if os.path.normcase(os.path.abspath(out)) == os.path.normcase(str(ICO)):
        print(write_ico(ICO))  # the shipped icon is the one file it rebuilds in place
        return 0
    try:
        stream = open(out, 'xb')  # a new file only: never another file, and never through a link
    except FileExistsError:
        print('OUT.ico already exists. Choose a new file name.', file=sys.stderr)
        return 1
    made = os.fstat(stream.fileno())
    try:
        with stream:
            write_ico(stream)
    except BaseException:
        # Remove the file this call made, never one that has taken its name since.
        try:
            now = os.lstat(out)
        except OSError:
            now = None
        if now is not None and stat.S_ISREG(now.st_mode) and (now.st_dev, now.st_ino) == (made.st_dev, made.st_ino):
            out.unlink()
        raise
    print(out)
    return 0


if __name__ == '__main__':
    sys.exit(main())
