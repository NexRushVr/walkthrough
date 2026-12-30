"""Small pictures for the finding cards. Each one draws saved measurements inside a given box."""

from imgui_bundle import IM_COL32, imgui

from walkthrough.report import recording_time

from . import home, theme

RED, GREEN, AMBER = (IM_COL32(*home.RATINGS[name], 255) for name in (home.v.PROBLEM, home.v.GOOD, home.v.CHECK))
NAVY = IM_COL32(20, 27, 39, 255)
FLOOR = IM_COL32(24, 34, 50, 255)
GRID = IM_COL32(44, 58, 80, 255)
PALE, MID, DEEP = IM_COL32(160, 183, 215, 255), IM_COL32(124, 144, 177, 255), IM_COL32(82, 98, 128, 255)

# A standing person seen from behind, so the player's right stays on the right. One unit is the figure's height.
JOINTS = {'head': (0, .085), 'chest': (0, .26), 'waist': (0, .45), 'right elbow': (.165, .36),
          'right hand': (.215, .51), 'right knee': (.068, .69), 'right foot': (.085, .91)}
JOINTS.update({name.replace('right', 'left'): (-x, y) for name, (x, y) in list(JOINTS.items()) if x})


def label(draw, x, y, text, color=home.INK, *, big=False, anchor=0., width=None, end=False):
    """Anchor 0 starts at x, .5 centres on it and 1 ends there. Long names are shortened to fit.

    end keeps the end of a device name, the part that tells two trackers apart.
    """
    font = theme.emphasis() if big else imgui.get_font()
    size = home._width(text, font)
    if width is not None and size > width:
        while len(text) > 1 and home._width(text + '...', font) > width:
            text = text[1:] if end else text[:-1]
        text = '...' + text if end else text + '...'
        size = home._width(text, font)
    draw.add_text(font, font.font_size, (x - size * anchor, y), color, text)


def frame(draw, x, y, w, h, k):
    draw.add_rect_filled((x, y), (x+w, y+h), NAVY, 14*k)
    draw.add_rect((x, y), (x+w, y+h), home.LINE, 14*k)


def hatch(draw, x0, y0, x1, y1, color, k):
    draw.push_clip_rect((x0, y0), (x1, y1), True)
    step = 9*k
    for i in range(int((x1-x0 + y1-y0) / step) + 1):
        draw.add_line((x0 + i*step, y0), (x0 + i*step - (y1-y0), y1), color, 2*k)
    draw.pop_clip_rect()


def mark(draw, x, y, kind, k, r=11):
    r *= k
    if kind == 'guess':
        draw.add_circle_filled((x, y), r*.72, NAVY)
        draw.add_circle((x, y), r*.72, home.BLUE, thickness=2.4*k)
        return
    color = {'bad': RED, 'good': GREEN, 'warn': AMBER}[kind]
    draw.add_circle_filled((x, y), r*1.45, IM_COL32(20, 27, 39, 170))
    draw.add_circle_filled((x, y), r, color)
    if kind == 'bad':
        for s in (-1, 1):
            draw.add_line((x-r*.4, y-s*r*.4), (x+r*.4, y+s*r*.4), NAVY, 2.4*k)
    elif kind == 'good':
        draw.add_polyline([(x-r*.5, y), (x-r*.12, y+r*.4), (x+r*.5, y-r*.38)], NAVY, 0, 2.4*k)
    else:
        draw.add_line((x, y-r*.55), (x, y+r*.12), NAVY, 2.6*k)
        draw.add_circle_filled((x, y+r*.5), 1.6*k, NAVY)


def figure(marks, callouts=(), notes=()):
    """Marks map a placement to a symbol. Callouts name a placement and its tracker beside the body."""
    def draw_figure(draw, x, y, w, h, k):
        frame(draw, x, y, w, h, k)
        sides = {-1 if role.startswith('left') else 1 for role, *_ in callouts}
        # Make room for a label that only needs one side.
        cx, size = x + w*(.5 - .08*sum(sides)), min(h - 40*k, w*1.3)
        for role, title, *_ in callouts:  # a taller figure is a wider one: a label still has to fit beside it
            beside = (cx-x if role.startswith('left') else x+w-cx) - 14*k
            beside -= home._width(title.rpartition(' your ')[2], imgui.get_font())
            size = max(.6*size, min(size, beside/.27))
        top = y + (h-size)/2

        def at(a, b):
            return cx + a*size, top + b*size

        def limb(a, b, thick, color):
            draw.add_line(at(*a), at(*b), color, thick*size)
            for point in (a, b):
                draw.add_circle_filled(at(*point), thick*size/2, color)

        draw.add_ellipse(at(0, .945), (.2*size, .032*size), home.LINE, thickness=1.5*k)
        for s in (-1, 1):
            limb((s*.05, .47), (s*.068, .69), .066, MID)
            limb((s*.068, .69), (s*.085, .88), .052, PALE)
            limb((s*.085, .922), (s*.105, .922), .032, PALE)
            limb((s*.105, .205), (s*.165, .36), .05, MID)
            limb((s*.165, .36), (s*.215, .51), .04, PALE)
        limb((0, .12), (0, .18), .04, MID)
        draw.add_convex_poly_filled([at(*p) for p in ((-.05, .165), (.05, .165), (.122, .195), (.078, .42),
                                                     (-.078, .42), (-.122, .195))], PALE)
        draw.add_convex_poly_filled([at(*p) for p in ((-.078, .41), (.078, .41), (.088, .49), (0, .535),
                                                     (-.088, .49))], DEEP)
        draw.add_circle_filled(at(0, .085), .062*size, PALE)
        draw.add_rect_filled(at(-.067, .07), at(.067, .104), DEEP, .012*size)
        for role, kind in marks.items():
            mark(draw, *at(*JOINTS[role]), kind, k, 9 if kind == 'guess' else 11)
        big = all(home._width(title, theme.emphasis()) <= (x+w-cx if not role.startswith('left') else cx-x) - .27*size - 14*k
                  for role, title, *_ in callouts)  # one size for all of them
        for role, title, device, color in callouts:
            side = -1 if role.startswith('left') else 1
            a, b = at(*JOINTS[role])
            edge = cx + side*.27*size
            room = (x+w-edge if side > 0 else edge-x) - 14*k
            above = ''
            if ' your ' in title and home._width(title, imgui.get_font()) > room:  # Possibly your / left elbow
                above, _, title = title.partition(' your ')
            line = min(max(b - 30*k, y + (38 if above else 14)*k), y + h - 66*k)
            points = [(a + side*15*k, b), (edge - side*16*k, b), (edge - side*4*k, line + 30*k)]
            if side*(points[1][0] - points[0][0]) <= 0:  # a hand is so far out that the line would run back
                del points[1]
            draw.add_polyline(points, color, 0, 2*k)
            anchor = 0 if side > 0 else 1
            if above:
                label(draw, edge, line - 24*k, f'{above} your', anchor=anchor, width=room)
            label(draw, edge, line - (4 if big else 0)*k, title, big=big, anchor=anchor, width=room)
            label(draw, edge, line + 25*k, device, color, anchor=anchor, width=room, end=True)
        for i, (text, color) in enumerate(notes):
            label(draw, x + 18*k, y + (14 + 27*i)*k, text, color, width=w*.36)
    return draw_figure


def gap(rows, start, end, ticks, title):
    """One bar per tracker over a short window. Each row is (name, [(from, to, kind)])."""
    def draw_gap(draw, x, y, w, h, k):
        frame(draw, x, y, w, h, k)
        left, right = x + 26*k, x + w - 26*k

        def at(t):
            return left + (right-left) * min(1, max(0, (t-start) / (end-start)))

        label(draw, (left+right)/2, y + 16*k, title, big=True, anchor=.5, width=right-left)
        step = min(128*k, (h - 106*k) / len(rows))
        bar = min(46*k, max(28*k, step - 50*k))
        base = y + 58*k
        bottom = y + h - 38*k
        for t in ticks:
            draw.add_line((at(t), base + 24*k), (at(t), bottom - 4*k), home.LINE, 1.4*k)
        for i, (name, spans) in enumerate(rows):
            a = base + i*step
            label(draw, left, a, name, width=right-left)
            a += 28*k
            for begin, until, kind in spans:
                p = min(at(begin), right - 4*k)
                q = max(at(until), p + 4*k)
                if kind == 'lost':
                    dark = IM_COL32(112, 44, 46, 255)
                    draw.add_rect_filled((p, a), (q, a+bar), dark)
                    hatch(draw, p, a, q, a+bar, IM_COL32(170, 72, 70, 255), k)
                    if q-p > 56*k:
                        half = home._width('Lost', imgui.get_font())/2 + 8*k
                        draw.add_rect_filled(((p+q)/2-half, a+2*k), ((p+q)/2+half, a+bar-2*k), dark, 5*k)
                        label(draw, (p+q)/2, a + bar/2 - 12*k, 'Lost', anchor=.5)
                elif kind == 'tracked':
                    draw.add_rect_filled((p, a), (q, a+bar), home.BLUE, 5*k)
                else:
                    draw.add_rect((p, a), (q, a+bar), home.MUTED, 5*k)
                    text = 'Coasting' if kind == 'coasting' else 'Unknown'
                    if q-p > 90*k:
                        label(draw, (p+q)/2, a + bar/2 - 12*k, text, home.MUTED, anchor=.5)
        shown = []
        for t in sorted({start, *ticks, end}, key=lambda t: t not in ticks):
            text = recording_time(t, 0 if abs(t - round(t)) < .005 else 2)
            size = home._width(text, imgui.get_font())
            p = min(max(at(t), left + size/2), right - size/2)
            if all(abs(p-q) > (size+other)/2 + 10*k for q, other in shown):
                shown.append((p, size))
                label(draw, p, bottom, text, home.INK if t in ticks else home.MUTED, anchor=.5)
    return draw_gap


def strip(duration, events, note):
    """The whole recording, with every marked event."""
    def draw_strip(draw, x, y, w, h, k):
        frame(draw, x, y, w, h, k)
        left, right, a = x + 26*k, x + w - 26*k, y + h/2 - 24*k
        big = home._width(note, theme.emphasis()) <= right-left
        label(draw, (left+right)/2, y + h/2 - 78*k, note, big=big, anchor=.5, width=right-left)
        draw.add_rect_filled((left, a), (right, a+48*k), IM_COL32(52, 78, 116, 255), 6*k)
        for start, end, lost in events:
            p = left + (right-left) * min(1, max(0, start/duration))
            q = left + (right-left) * min(1, max(0, end/duration))
            draw.add_rect_filled((min(p, right-5*k), a), (max(q, min(p, right-5*k)+5*k), a+48*k), RED if lost else AMBER, 2*k)
        label(draw, left, a + 60*k, recording_time(0), home.MUTED)
        label(draw, right, a + 60*k, recording_time(duration), home.MUTED, anchor=1)
    return draw_strip


def plan(stations, *, lead=None, color=AMBER, cone=None, points=(), notes=()):
    """Top view. X runs across and Z runs down, like the body map. Positions are in metres."""
    def draw_plan(draw, x, y, w, h, k):
        frame(draw, x, y, w, h, k)
        spots = [*(p for _, p in stations), *points, *([cone] if cone else [])]
        side_w, side_h = w * .6 - 30*k, h - 36*k
        lo = [min(p[j] for p in spots) - .7 for j in (0, 1)]
        hi = [max(p[j] for p in spots) + .7 for j in (0, 1)]
        unit = min(side_w / (hi[0]-lo[0]), side_h / (hi[1]-lo[1]))
        pw, ph = (hi[0]-lo[0])*unit, (hi[1]-lo[1])*unit
        left, top = x + 18*k + (side_w-pw)/2, y + (h-ph)/2

        def at(p):
            return left + (p[0]-lo[0])*unit, top + (p[1]-lo[1])*unit

        draw.add_rect_filled((left, top), (left+pw, top+ph), FLOOR, 8*k)
        for j, size in ((0, pw), (1, ph)):
            step = max(1, -(-(hi[j]-lo[j]) // 16))  # Keep the lines apart in a very large room.
            value = -(-lo[j] // step) * step
            while value < hi[j]:
                a = (value-lo[j]) * unit
                draw.add_line((left + a, top) if j == 0 else (left, top + a),
                              (left + a, top+ph) if j == 0 else (left+pw, top + a), GRID)
                value += step
        draw.add_rect((left, top), (left+pw, top+ph), home.LINE, 8*k)
        source = next((at(p) for name, p in stations if name == lead), None)
        if cone and source:
            # A schematic direction from the station past the suspected spot, not a measured shadow.
            tip = at(cone)
            dx, dy = tip[0]-source[0], tip[1]-source[1]
            size = (dx*dx + dy*dy) ** .5
            if size > 1:
                dx, dy = dx/size, dy/size
                reach = min(pw, ph) * .62
                draw.push_clip_rect((left, top), (left+pw, top+ph), True)
                draw.add_triangle_filled(source, (source[0] + reach*(dx-.3*dy), source[1] + reach*(dy+.3*dx)),
                                         (source[0] + reach*(dx+.3*dy), source[1] + reach*(dy-.3*dx)),
                                         IM_COL32(255, 199, 63, 42))
                draw.pop_clip_rect()
        for p in points:
            draw.add_circle_filled(at(p), 3.4*k, AMBER)
        tiles = []
        for name, p in sorted(stations, key=lambda row: (row[0] != '', row[0] != lead)):
            a, b = at(p)
            ink = color if name == lead else home.MUTED
            half, high = (max(13*k, home._width(name, imgui.get_font())/2 + 6*k), 13*k) if name else (6*k, 6*k)
            a, b = min(max(a, left + half), left + pw - half), min(max(b, top + high), top + ph - high)
            if name:  # Stations can share a corner. Keep both numbers readable, and on the map.
                rows = sorted((top + high + i*4*k for i in range(int((ph - 2*high) / (4*k)) + 1)), key=lambda row: abs(row - b))
                b = next((row for row in (b, *rows) if not any(abs(a-c) < half+other and abs(row-d) < 27*k
                                                               for c, d, other in tiles)), b)
                tiles.append((a, b, half))
            draw.add_rect_filled((a-half, b-high), (a+half, b+high), NAVY, high*.46)
            draw.add_rect((a-half, b-high), (a+half, b+high), ink, high*.46, thickness=(2.4 if name == lead else 1.4)*k)
            label(draw, a, b - imgui.get_font_size()/2, name, ink if name == lead else home.INK, anchor=.5)
        if cone and source:
            mark(draw, *at(cone), 'warn', k, 9)
        edge = x + w*.6 + 4*k
        for i, (text, ink, big) in enumerate(notes):
            label(draw, edge, y + 26*k + i*32*k, text, ink, big=big, width=x + w - 14*k - edge)
    return draw_plan


def signal(device, level, *, missing=None):
    """Level runs from 0 to 1. None means the recording has no receiver readings."""
    def draw_signal(draw, x, y, w, h, k):
        frame(draw, x, y, w, h, k)
        cy = y + h*.28
        a, b = x + w*.24, x + w*.76
        r = min(38*k, h*.15)
        for cx in (a, b):
            draw.add_circle_filled((cx, cy), r*1.25, IM_COL32(34, 50, 74, 255))
        draw.add_circle_filled((a, cy), r*.86, DEEP)
        draw.add_circle((a, cy), r*.86, home.BLUE, thickness=2*k)
        for dx, dy in ((-.45, -.28), (.45, -.28), (0, .5)):
            draw.add_circle_filled((a+dx*r, cy+dy*r), r*.17, home.BLUE)
        draw.add_rect_filled((b-r*.8, cy-r*.4), (b+r*.35, cy+r*.4), DEEP, 5*k)
        draw.add_rect((b-r*.8, cy-r*.4), (b+r*.35, cy+r*.4), home.BLUE, 5*k, thickness=2*k)
        draw.add_rect_filled((b+r*.35, cy-r*.26), (b+r*.85, cy+r*.26), PALE, 2*k)
        middle = (a+b)/2
        color = home.BLUE if level is not None else home.MUTED
        draw.add_circle_filled((middle-18*k, cy), 4*k, color)
        for n in (1, 2, 3):
            draw.path_arc_to((middle-18*k, cy), n*12*k, -.85, .85)
            draw.path_stroke(color, 0, 2.6*k)
        for p, q in ((a+r*1.4, middle-32*k), (middle+30*k, b-r*1.4)):
            while p < q:
                draw.add_line((p, cy), (min(p+7*k, q), cy), home.MUTED, 1.6*k)
                p += 14*k
        label(draw, a, cy + r*1.4, device, anchor=.5, width=w*.46, end=True)
        label(draw, b, cy + r*1.4, 'Receiver', anchor=.5)
        left, right, bar = x + 40*k, x + w - 40*k, y + h*.79
        draw.add_line((left, y + h*.58), (right, y + h*.58), home.LINE)
        if missing is not None:
            label(draw, middle, bar - 40*k, 'Motion samples', anchor=.5, width=right-left)
            mark = right - (right-left) * missing / 100
            draw.add_rect_filled((left, bar-4*k), (right, bar+4*k), AMBER, 4*k)
            draw.add_rect_filled((left, bar-4*k), (mark, bar+4*k), home.BLUE, 4*k)
            label(draw, left, bar + 12*k, 'Arrived', home.BLUE)
            label(draw, right, bar + 12*k, 'Missing', AMBER, anchor=1)
            return
        label(draw, (left+right)/2, bar - 40*k, 'Average signal at receiver', anchor=.5, width=right-left)
        draw.add_rect_filled((left, bar-4*k), (right, bar+4*k), home.LINE, 4*k)
        if level is None:
            label(draw, (left+right)/2, bar + 12*k, 'No receiver readings', home.MUTED, anchor=.5)
            return
        value = left + (right-left) * level
        draw.add_rect_filled((left, bar-4*k), (value, bar+4*k), home.BLUE, 4*k)
        draw.add_circle_filled((value, bar), 8*k, home.INK)
        label(draw, left, bar + 12*k, 'Weaker', home.MUTED)
        label(draw, right, bar + 12*k, 'Stronger', home.MUTED, anchor=1)
    return draw_signal


def noise(values, rise, ticks):
    """One channel band over time. None marks a column without readings and is never joined."""
    def draw_noise(draw, x, y, w, h, k):
        frame(draw, x, y, w, h, k)
        left, right, top, bottom = x + 26*k, x + w - 26*k, y + 88*k, y + h - 48*k
        known = [value for value in values if value is not None]
        low, high = min([*known, -2]), max([*known, 6])
        unit = (right-left) / len(values)

        def title(a, b, text, color):
            size = home._width(text, imgui.get_font())
            label(draw, min(max((a+b)/2, left+size/2), right-size/2), top - 34*k, text, color, anchor=.5)

        label(draw, left, y + 14*k, 'Radio noise', big=True)
        start, widest = None, (0, 0)
        for i, value in enumerate([*values, 0]):
            if value is None and start is None:
                start = i
            elif value is not None and start is not None:
                a, b = left + start*unit, left + i*unit
                draw.add_rect_filled((a, top), (max(b, a+2*k), bottom), IM_COL32(48, 55, 69, 255))
                hatch(draw, a, top, b, bottom, home.LINE, k)
                widest = max(widest, (a, b), key=lambda span: span[1]-span[0])
                start = None
        if rise:
            a, b = left + rise[0]*unit, left + rise[1]*unit
            draw.add_rect_filled((a, top), (b, bottom), IM_COL32(255, 199, 63, 40))
            draw.add_polyline([(a, top-2*k), (a, top-8*k), (b, top-8*k), (b, top-2*k)], AMBER, 0, 2*k)
            title(a, b, 'Noisier', AMBER)
        if widest[1]-widest[0] > 5*k and (not rise or abs(sum(widest)-a-b) > 340*k):
            title(*widest, 'No readings', home.MUTED)
        run = []
        for i, value in enumerate([*values, None]):
            if value is not None:
                run.append((left + (i+.5)*unit, bottom - (bottom-top) * (value-low) / (high-low)))
            elif run:
                if len(run) == 1:
                    draw.add_circle_filled(run[0], 2.4*k, home.BLUE)
                else:
                    draw.add_polyline(run, home.BLUE, 0, 2*k)
                run = []
        draw.add_line((left, bottom), (right, bottom), home.MUTED, 1.4*k)
        shown = []
        for column, text in ticks:
            size = home._width(text, imgui.get_font())
            p = min(max(left + column*unit, left + size/2), right - size/2)
            if all(abs(p-q) > (size+other)/2 + 10*k for q, other in shown):
                shown.append((p, size))
                label(draw, p, bottom + 10*k, text, home.MUTED, anchor=.5)
    return draw_noise


def slots(filled):
    """Two places for recordings. A filled one carries a check mark."""
    def draw_slots(draw, x, y, w, h, k):
        frame(draw, x, y, w, h, k)
        size = min(w*.3, h - 130*k)
        cy = y + h/2
        for i, (title, note) in enumerate((('Before', 'First recording'), ('After', 'Second recording'))):
            cx = x + w*(.27 if i == 0 else .73)
            ready = i < filled
            ink = GREEN if ready else home.BLUE if i == filled else home.MUTED
            a, b = cx-size/2, cy-size/2
            draw.add_rect_filled((a, b), (a+size, b+size), FLOOR, 10*k)
            draw.add_rect((a, b), (a+size, b+size), ink, 10*k, thickness=2*k)
            for n, height in enumerate((.1, .22, .34, .18, .28, .12)):
                p = cx + (n-2.5)*size*.09
                draw.add_line((p, cy-height*size/2), (p, cy+height*size/2), ink, 3*k)
            if ready:
                mark(draw, a+size-4*k, b+size-4*k, 'good', k)
            label(draw, cx, b - 38*k, title, big=True, anchor=.5)
            label(draw, cx, b + size + 10*k, 'Ready' if ready else note, ink, anchor=.5, width=w*.46)
        home.icon('arrow', draw, x + w/2, cy, 26*k, home.MUTED)
    return draw_slots


def scene(layout, rotate, note):
    """Where the overlay panel sits in an OBS scene, with a sample figure."""
    def draw_scene(draw, x, y, w, h, k):
        from walkthrough.live.scene import panel

        frame(draw, x, y, w, h, k)
        across, down = (16, 9) if layout == 'corner' else (9, 16)
        unit = min((w-48*k)/across, (h-78*k)/down)
        sw, sh = across*unit, down*unit
        a, b = x + (w-sw)/2, y + 54*k + (h-72*k-sh)/2
        label(draw, x + 24*k, y + 14*k, 'OBS scene', big=True)
        label(draw, x + w - 24*k, y + 18*k, note, home.MUTED, anchor=1)
        draw.add_rect_filled((a, b), (a+sw, b+sh), IM_COL32(36, 46, 66, 255), 6*k)
        draw.add_rect((a, b), (a+sw, b+sh), home.LINE, 6*k)
        box = panel(layout, rotate)
        pw = min(sw*box['vw'], sh*box['vh'])/100
        ph = pw*box['h']/box['w']
        right, bottom = a + sw*(1-box['right']/100), b + sh*(1-box['bottom']/100)
        draw.add_rect_filled((right-pw, bottom-ph), (right, bottom), IM_COL32(16, 24, 38, 255), 4*k)
        draw.add_rect((right-pw, bottom-ph), (right, bottom), IM_COL32(149, 154, 233, 255), 4*k, thickness=1.6*k)
        home._art(draw, right-pw/2, bottom-ph/2, min(pw/104, ph/96), True)
    return draw_scene
