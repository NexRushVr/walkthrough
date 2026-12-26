"""Pictures of a jump: where the tracker went, seen from the side, and when. Both draw the poses that were saved."""

from math import atan2, cos, hypot, pi, sin

from imgui_bundle import IM_COL32

from walkthrough import jump_verdict, jumps

from . import home, pictures

SCALE_CM = (5, 10, 20, 50, 100, 200, 500)
AFTER_S = .5  # of the movement after a jump: more of it would make the jump itself small


def row(data, result):
    """The saved path behind a headline about a jump, or None."""
    found = jump_verdict.shown_row(data.replay, result) if result.kind == 'jump' else None
    return found if found and len(found['path']) > 1 else None


def _parts(found):
    before, during, after = jump_verdict.split(found)
    return before, during, [point for point in after if point[0] <= found['path_jump_s'] + AFTER_S]


def _line(draw, points, color, width, *, dashed=False):
    if not dashed:
        draw.add_polyline(points, color, 0, width)
        return
    left, on = 0., True
    for (ax, ay), (bx, by) in zip(points, points[1:]):
        size = hypot(bx - ax, by - ay)
        at = 0.
        while size and at < size:
            step = min(size - at, 3*width - left)
            if on:
                draw.add_line((ax + (bx-ax)*at/size, ay + (by-ay)*at/size),
                              (ax + (bx-ax)*(at+step)/size, ay + (by-ay)*(at+step)/size), color, width)
            at, left = at + step, left + step
            if left >= 3*width - 1e-6:
                left, on = 0., not on


def _arrow(draw, a, b, color, size):
    angle = atan2(b[1] - a[1], b[0] - a[0])
    draw.add_triangle_filled(b, *((b[0] - size*cos(angle + s*pi/7), b[1] - size*sin(angle + s*pi/7)) for s in (-1, 1)), color)


def path(found, name, *, small=False):
    """From the side: the way before the jump, the jump itself and the way after it. All directions have one scale."""
    before, during, after = _parts(found)
    size = jump_verdict.cm(found['largest_jumps'][0]['distance_m'])
    seen = [*before, *during, *after]

    def draw_path(draw, x, y, w, h, k):
        pictures.frame(draw, x, y, w, h, k)
        top, foot = (30*k, 14*k) if small else (92*k, 62*k)
        left, right, high, low = x + 24*k, x + w - 24*k, y + top, y + h - foot
        xs, ys = [p[1] for p in seen], [p[2] for p in seen]
        unit = min((right-left) / max(.2, max(xs)-min(xs)), (low-high) / max(.12, max(ys)-min(ys)))
        cx = (left+right)/2 - unit*(max(xs)+min(xs))/2
        cy = (high+low)/2 + unit*(max(ys)+min(ys))/2

        def at(point):
            return cx + unit*point[1], cy - unit*point[2]

        thick = (2.4 if small else 3.4)*k
        _line(draw, [at(p) for p in before], home.BLUE, thick)
        _line(draw, [at(p) for p in after], pictures.GREEN, thick)
        a, b = at(during[0]), at(during[-1])
        _line(draw, [at(p) for p in during], pictures.RED, thick, dashed=True)
        if hypot(b[0]-a[0], b[1]-a[1]) > 24*k:
            _arrow(draw, a, b, pictures.RED, 13*k)
        draw.add_circle_filled(a, 4.5*k, home.BLUE)
        draw.add_circle_filled(b, 4.5*k, pictures.GREEN)
        if small:
            pictures.label(draw, x + 14*k, y + 6*k, f'Jump of {size}', pictures.RED, width=w - 28*k)
            return
        pictures.label(draw, left, y + 14*k, f'Jump of {size}', pictures.RED, big=True, width=w - 48*k)
        pictures.label(draw, left, y + 44*k, f'{name}, seen from the side', home.MUTED, width=w - 48*k)
        bar = next((n for n in reversed(SCALE_CM) if n*unit/100 <= (right-left)*.3), SCALE_CM[0])
        edge, line = right - bar*unit/100, y + h - 24*k
        draw.add_line((edge, line), (right, line), home.INK, 2*k)
        for end in (edge, right):
            draw.add_line((end, line-5*k), (end, line+5*k), home.INK, 2*k)
        text = f'{bar} cm' if bar < 100 else f'{bar//100} m'
        pictures.label(draw, right, line - 32*k, text, anchor=1)
        offset = left
        for text, color in (('Before', home.BLUE), ('After', pictures.GREEN)):
            draw.add_circle_filled((offset + 5*k, line), 5*k, color)
            pictures.label(draw, offset + 16*k, line - 11*k, text, home.MUTED)
            offset += 34*k + home._width(text, home.imgui.get_font())
    return draw_path


def travel(found, name, freeze=None):
    """Over time: how far the tracker is from where the jump began. A freeze is the flat part before it.

    The size in the title is how far it ended from where its own movement led. While it moves, the curve can end elsewhere,
    so the curve has a scale of its own."""
    jump = found['largest_jumps'][0]
    before, during, after = _parts(found)
    size = jump_verdict.cm(jump['distance_m'])
    first, last = -jumps.AROUND_S, found['path_jump_s'] + AFTER_S

    def draw_travel(draw, x, y, w, h, k):
        pictures.frame(draw, x, y, w, h, k)
        edge, left, right, high, low = x + 26*k, x + 84*k, x + w - 26*k, y + 96*k, y + h - 52*k
        font = home.imgui.get_font()
        reach = max(.2, max(hypot(p[1], p[2]) for part in (before, during, after) for p in part))
        unit = (low-high) / reach
        step = next((n for n in SCALE_CM if 100*reach <= 3.5*n), None)

        def at(point):
            t = min(last, max(first, point[0]))
            return left + (right-left)*(t-first)/(last-first), low - unit*hypot(point[1], point[2])

        pictures.label(draw, edge, y + 14*k, f'Jump of {size}', pictures.RED, big=True, width=w - 52*k)
        measured = f"istance from where it {'froze' if freeze else 'was'}"
        full = f'{name}: d{measured}'
        pictures.label(draw, edge, y + 44*k, full if home._width(full, font) <= w - 52*k else f'D{measured}', home.MUTED,
                       width=w - 52*k)
        for n in range(1, int(100*reach/step + 1e-6) + 1) if step else ():
            line = low - unit*n*step/100
            draw.add_line((left, line), (right, line), home.LINE, k)
            text = f'{n*step} cm' if step < 100 else f'{n*step//100} m'
            pictures.label(draw, left - 8*k, line - 11*k, text, home.MUTED, anchor=1)
        if freeze:
            start = freeze['recording_s'] - jump['recording_s']
            a, b = at((start, 0, 0))[0], at((start + freeze['duration_s'], 0, 0))[0]
            if b > a:
                draw.add_rect_filled((a, high), (b, low), IM_COL32(255, 199, 63, 34), 4*k)
                pictures.label(draw, (a+b)/2, high + 6*k, 'Froze', pictures.AMBER, anchor=.5, width=b - a - 8*k)
        draw.add_line((left, low), (right, low), home.MUTED, 1.4*k)
        for part, color in ((before, home.BLUE), (after, pictures.GREEN), (during, pictures.RED)):
            _line(draw, [at(p) for p in part], color, 3.2*k)
        middle = at((0, 0, 0))[0]
        moment, end = jump_verdict.when(jump['recording_s']), f'{last:.1f} s after'
        pictures.label(draw, middle, low + 12*k, moment, anchor=.5)
        pictures.label(draw, edge, low + 12*k, f'{-first:.0f} s before', home.MUTED)
        if middle + home._width(moment, font)/2 + 10*k <= right - home._width(end, font):  # not in a narrow card
            pictures.label(draw, right, low + 12*k, end, home.MUTED, anchor=1)
    return draw_travel
