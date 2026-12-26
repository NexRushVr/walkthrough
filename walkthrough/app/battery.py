"""The Battery view under Trackers: did the batteries last, which tracker had no power, and how long the rest runs on."""

from imgui_bundle import imgui

from walkthrough import battery, verdicts as v
from walkthrough.report import recording_time

from . import home, pictures, theme, tips

ROUTE = 'Tracker battery'
COLORS = {battery.POWER: pictures.GREEN, battery.OWN: home.BLUE}


def offer(app):
    """What the Trackers card says about batteries: a way in, and a line when something needs a look."""
    from .finding import Action

    checks, rows, _ = app.data.battery
    if not rows:
        return (), ()
    notes = ((theme.WARN, checks[0].headline),) if checks[0].rating == v.CHECK else ()
    return (Action('See battery', lambda: app.navigate(ROUTE)),), notes


def find(app):
    from .finding import Finding, _expand

    (first, *others), rows, strips = app.data.battery
    return Finding(first.rating, first.headline, (first.meaning, first.attempt),
                   (_expand(app, 'Show every device'),) if rows else (),
                   picture(strips, app.data.room['duration']) if strips else None,
                   'Every device, its charge, power and time left',
                   notes=tuple((theme.WARN, item.headline) for item in others))


def draw(app):
    checks, rows, _ = app.data.battery
    for index, result in enumerate(checks):
        if index or not app.brief:
            if not index:
                tips.colored(theme.WARN if result.rating == v.CHECK else theme.ACCENT, result.rating)
            imgui.push_font(theme.emphasis())
            tips.text(result.headline)
            imgui.pop_font()
        tips.text(result.meaning)
        tips.text(f'What to try - {result.attempt}')
        imgui.spacing()
    if not rows:
        return
    tips.separator('All devices')
    theme.table('battery', battery.COLUMNS, rows, (1.3, 1.3, 1., 1.5, .9, 1.2))
    tips.text(battery.HOW)
    tips.text(battery.LEFT)
    if tips.button('Open battery report'):
        app.open_report(battery.ANCHOR)
        app.wake()


def picture(strips, duration):
    """One bar per device over the whole recording: with power or on its own battery, and the charge at both ends."""
    def draw_strips(draw, x, y, w, h, k):
        pictures.frame(draw, x, y, w, h, k)
        font = imgui.get_font()
        percent = home._width('100%', font) + 10*k
        left, right = x + 22*k, x + w - 18*k
        names = min(max(home._width(row.name, font) for row in strips) + 16*k, w*.5)
        a, b = left + names + percent, right - percent
        flat = h < 300*k  # below the text in a narrow window: more devices, no times
        top, bottom = y + (48 if flat else 58)*k, y + h - (44 if flat else 74)*k
        pictures.label(draw, left, y + (12 if flat else 16)*k, 'Charge over the recording', big=True, width=right-left)
        room = max(1, int((bottom-top) / (24*k)))
        shown = strips if len(strips) <= room else strips[:room-1]
        step = min(44*k, (bottom-top) / max(1, len(shown) + (len(shown) < len(strips))))
        bar = min(20*k, step*.62)
        length = max(duration, max(row.spans[-1][1] for row in strips), 1.)

        def at(t):
            return a + (b-a) * min(1, max(0, t/length))

        for i, row in enumerate(shown):
            middle = top + (i+.5)*step
            text = middle - font.font_size/2
            ink = pictures.AMBER if row.look else home.INK
            pictures.label(draw, left, text, row.name, ink, width=names - 8*k, end=row.device)
            pictures.label(draw, a - 8*k, text, f'{row.start_pct}%', home.MUTED, anchor=1)
            for start, end, kind in row.spans:
                p = min(at(start), b - 2*k)
                q = max(at(end), p + 2*k)
                if kind in COLORS:
                    draw.add_rect_filled((p, middle-bar/2), (q, middle+bar/2), COLORS[kind], 3*k)
                else:
                    draw.add_rect((p, middle-bar/2), (q, middle+bar/2), home.LINE, 3*k)
            pictures.label(draw, b + 8*k, text, f'{row.end_pct}%', pictures.AMBER if row.end_pct <= battery.LOW else home.INK)
        if len(shown) < len(strips):
            pictures.label(draw, left, top + (len(shown)+.5)*step - font.font_size/2,
                           f'and {len(strips) - len(shown)} more', home.MUTED)
        if not flat:
            pictures.label(draw, a, bottom + 4*k, recording_time(0), home.MUTED)
            pictures.label(draw, b, bottom + 4*k, recording_time(duration), home.MUTED, anchor=1)
        p, q = left, y + h - (24 if flat else 30)*k
        for color, text in ((pictures.GREEN, 'Charging'), (home.BLUE, 'Own battery')):
            draw.add_rect_filled((p, q - 6*k), (p + 16*k, q + 6*k), color, 3*k)
            pictures.label(draw, p + 24*k, q - font.font_size/2, text, home.MUTED)
            p += 24*k + home._width(text, font) + 26*k
    return draw_strips
