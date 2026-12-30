"""Home page, its navigation and shared verdict badges."""

from dataclasses import replace
from functools import lru_cache, partial
from math import ceil, floor

from imgui_bundle import IM_COL32, imgui

from walkthrough import glossary, verdicts as v
from walkthrough.report import recording_time
from . import moments, theme, tips

DESTINATIONS = dict(zip(v.CARDS, ('Overview', 'Timeline', 'Base stations', 'Body', 'Wireless loss', 'Reflections')))
# Internal route names also identify saved panel state and drawing failures.
LABELS = {'Base stations': 'Room map', 'Body': 'Trackers', 'Wireless loss': 'Wireless',
          'Radio over time': 'Radio history', 'Sessions': 'Compare sessions', 'Export/Share': 'Save a copy'}
GROUPS = {'Overview': 'RECORDING', 'Live overlay': 'TOOLS'}
PRIMARY = ('Home', 'Overview', 'Timeline', 'Base stations', 'Body', 'Wireless loss', 'Live overlay', 'Export/Share')
ADVANCED = ('Radio over time', 'Sessions', 'Base station details', 'Reflections', 'Laser timing',
            'Driver events', 'Replay settings')
HELP = 'Help & glossary'
ROOM = {'Base stations': 'Coverage', 'Body map': 'By tracker', '3D room': '3D', 'Reflections': 'Reflections'}
TRACKERS = {'Body': 'Placement', 'Tracker map': 'By tracker', 'Tracker health': 'Health', 'Tracker battery': 'Battery'}
WIRELESS = {'Wireless loss': 'This recording', 'Radio over time': 'History'}
OVERVIEW = {'Overview': 'This session', 'Another version': 'Another version'}
VIEWS = {tab: group for group in (OVERVIEW, ROOM, TRACKERS, WIRELESS) for tab in group}


def parent(tab):
    return next(iter(VIEWS[tab])) if tab in VIEWS else tab


def title(tab):
    # These two answer their own question, with the neighbouring views under More detail.
    root = tab if tab in ('Reflections', 'Radio over time') else parent(tab)
    return LABELS.get(root, root)


CARDS_H = 368  # two rows of cards
INK = IM_COL32(245, 247, 255, 255)
MUTED = IM_COL32(177, 191, 213, 255)
BLUE = IM_COL32(139, 191, 255, 255)
LINE = IM_COL32(63, 70, 87, 255)
RATINGS = {v.GOOD: (86, 211, 122), v.CHECK: (255, 199, 63), v.PROBLEM: (255, 111, 102),
           v.UNKNOWN: (194, 202, 217)}

# Paths in a 24-unit square, reused at sidebar and card sizes.
PATHS = {
    'Home': [[(2, 11), (12, 2), (22, 11)], [(5, 9), (5, 21), (10, 21), (10, 14),
                                            (14, 14), (14, 21), (19, 21), (19, 9)]],
    'Tracking': [[(3, 8), (3, 3), (8, 3)], [(16, 3), (21, 3), (21, 8)],
                 [(3, 16), (3, 21), (8, 21)], [(16, 21), (21, 21), (21, 16)]],
    'Timeline': [[(3, 6), (21, 6)], [(3, 12), (21, 12)], [(3, 18), (21, 18)],
                 [(14, 3), (14, 21)], [(11, 2), (14, 5), (17, 2), (11, 2)]],
    'Room coverage': [[(12, 2), (21, 7), (21, 17), (12, 22), (3, 17), (3, 7), (12, 2),
                       (12, 12), (3, 17)], [(12, 12), (21, 17)]],
    'Trackers': [[(3, 9), (12, 11), (21, 9)], [(12, 11), (12, 15), (7, 21)], [(12, 15), (17, 21)]],
    'Wireless': [[(2, 9), (6, 6), (12, 5), (18, 6), (22, 9)], [(5, 12), (9, 10), (15, 10), (19, 12)],
                 [(8, 15), (12, 14), (16, 15)]],
    'Reflections': [[(2, 20), (22, 20)], [(3, 4), (12, 16), (21, 4)], [(15, 4), (21, 4), (21, 10)]],
    'Open recording': [[(2, 19), (2, 5), (9, 5), (12, 8), (21, 8)], [(2, 19), (6, 11), (23, 11), (20, 19), (2, 19)]],
    'Live overlay': [[(2, 4), (22, 4), (22, 17), (2, 17), (2, 4)], [(12, 17), (12, 21)],
                     [(7, 21), (17, 21)], [(5, 11), (8, 11), (10, 8), (13, 13), (15, 10), (19, 10)]],
    'Save a copy': [[(9, 9), (21, 9), (21, 21), (9, 21), (9, 9)], [(6, 15), (3, 15), (3, 3), (15, 3), (15, 6)]],
    'lock': [[(5, 10), (19, 10), (19, 21), (5, 21), (5, 10)], [(8, 10), (8, 5), (12, 3), (16, 5), (16, 10)]],
    'arrow': [[(2, 12), (22, 12)], [(14, 4), (22, 12), (14, 20)]],
    'Help & glossary': [[(9, 9), (9, 7.5), (10.5, 6), (13.5, 6), (15, 7.5), (15, 9.5), (12, 12), (12, 14)]],
    'About': [[(12, 11), (12, 18)]],
    'flag': [[(4, 22), (4, 3), (12, 3), (13, 6), (20, 6), (20, 14), (12, 14), (11, 11), (4, 11)]],
}


@lru_cache(maxsize=128)
def _paths(label, x, y, unit):
    # Navigation and cards use the same geometry across frames. Only cache points, never a draw list.
    return [[imgui.ImVec2(x + (a - 12) * unit, y + (b - 12) * unit) for a, b in path]
            for path in PATHS.get(label, ())]


def icon(label, draw, x, y, size, color):
    label = {'Overview': 'Tracking', 'Body map': 'Trackers', '3D room': 'Room coverage',
             'Room map': 'Room coverage', 'Radio history': 'Wireless', 'Compare sessions': 'Open recording',
             'Base station details': 'Room coverage', 'Driver events': 'Timeline', 'Laser timing': 'Tracking',
             'Replay settings': 'Save a copy'}.get(label, label)
    unit = size / 24
    for path in _paths(label, x, y, unit):
        draw.add_polyline(path, color, 0, max(1.4, unit * 1.6))
    if label == 'Tracking':
        draw.add_circle((x, y), 5 * unit, color, thickness=1.6 * unit)
        draw.add_circle_filled((x, y), 1.8 * unit, color)
    elif label in (HELP, 'About'):
        draw.add_circle((x, y), 10.5 * unit, color, thickness=1.6 * unit)
        draw.add_circle_filled((x, y + (5.5 if label == HELP else -5) * unit), 1.4 * unit, color)
    elif label == 'Trackers':
        draw.add_circle((x, y - 7 * unit), 2.6 * unit, color, thickness=1.6 * unit)
    elif label == 'Wireless':
        draw.add_circle_filled((x, y + 7 * unit), 1.7 * unit, color)


def current(tab):
    """The sidebar row for a page. It has the same name as the page title."""
    return tab if tab in ADVANCED else parent(tab)


def row_height(space, usual, gap, text):
    """Height of every sidebar row: the usual one, or a lower one so that the whole list fits without scrolling.

    space is the height left for the list and the two footer rows. The answer comes from the window height and
    the display scaling alone, never from the page, its warnings or whether ADVANCED is open, so a row has the
    same size on every page. Rows never get lower than their text. A window too short even for that scrolls.
    """
    rows = len(PRIMARY) + 1 + len(ADVANCED)  # the list with ADVANCED open
    items = rows + 2 * len(GROUPS)  # each group name has a small gap above it
    fixed = len(GROUPS) * (gap + ceil(text)) + (items - 1) * gap  # inside the list
    fixed += 4 * gap + 1  # around the two footer rows, as App._sidebar lays them out
    fitted = (floor(space) - fixed) // (rows + 2)
    return max(min(usual, fitted), min(usual, ceil(text)))


def navigate(tab, selected, width, height):
    label = LABELS.get(tab, tab)
    pressed = theme.navigation(label, selected, partial(icon, label), width, height)
    tips.hint(label)
    return pressed


def _width(text, font):
    imgui.push_font(font)
    width = imgui.calc_text_size(text).x
    imgui.pop_font()
    return width


def badge_width(rating, label='', *, small=False):
    font = imgui.get_font() if small or rating == v.UNKNOWN else theme.emphasis()
    return _width(label or rating, font) + (26 if small else 50) * theme.scale()


def badge(draw, rating, x, y, *, right=False, small=False, label=''):
    k = theme.scale()
    font = imgui.get_font() if small or rating == v.UNKNOWN else theme.emphasis()
    color = IM_COL32(*RATINGS[rating], 255)
    width = badge_width(rating, label, small=small)
    if right:
        x -= width
    r = (7 if small else 10) * k
    if not small:
        draw.add_rect_filled((x, y - 20*k), (x + width, y + 20*k), IM_COL32(*RATINGS[rating], 32), 12*k)
        draw.add_rect((x, y - 20*k), (x + width, y + 20*k), IM_COL32(*RATINGS[rating], 65), 12*k)
        x += 11*k
    x += r
    dark = IM_COL32(23, 26, 34, 255)
    if rating == v.CHECK:
        draw.add_triangle_filled((x, y-r), (x+r, y+r*.8), (x-r, y+r*.8), color)
        draw.add_line((x, y-r*.4), (x, y+r*.16), dark, 2*k)
        draw.add_circle_filled((x, y+r*.48), 1.1*k, dark)
    else:
        draw.add_circle_filled((x, y), r, color)
        if rating == v.PROBLEM:
            for s in (-.4, .4):
                draw.add_line((x-r*.4, y-r*s), (x+r*.4, y+r*s), dark, 2*k)
        elif rating == v.GOOD:
            draw.add_polyline([(x-r*.6, y), (x-r*.18, y+r*.45), (x+r*.58, y-r*.45)], dark, 0, 2*k)
        else:
            draw.add_line((x-r*.5, y), (x+r*.5, y), dark, 2*k)
    draw.add_text(font, font.font_size, (x+r+7*k, y-font.font_size/2), INK if small else color, label or rating)
    return width


def _art(draw, x, y, k, live):
    if live:
        pale = IM_COL32(216, 220, 255, 255)
        green = IM_COL32(66, 235, 140, 255)
        for a in (-1, 1):
            for b in (-1, 1):
                draw.add_polyline([(x+a*35*k, y+b*39*k), (x+a*46*k, y+b*39*k),
                                   (x+a*46*k, y+b*28*k)], IM_COL32(149, 154, 233, 255), 0, 1.8*k)
        draw.add_ellipse((x, y+28*k), (35*k, 6*k), IM_COL32(112, 116, 180, 255))
        for path in [[(-25, -5), (-14, -13), (15, -14), (24, -24)], [(0, -18), (-2, 4)],
                     [(-15, 28), (-10, 13), (-2, 4), (10, 13), (15, 28)]]:
            draw.add_polyline([(x+a*k, y+b*k) for a, b in path], pale, 0, 4*k)
        draw.add_circle((x, y-27*k), 6*k, pale, thickness=1.5*k)
        for a, b in [(-25, -5), (24, -24), (0, -27), (-2, 4), (-15, 28), (15, 28)]:
            draw.add_circle_filled((x+a*k, y+b*k), 3.5*k, green)
    else:
        for i in range(-4, 5):
            draw.add_line((x+10*i*k, y-36*k), (x+10*i*k, y+36*k), IM_COL32(126, 184, 255, 46))
        for i, h in enumerate((5, 9, 5, 11, 8, 16, 25, 10, 19, 14, 8, 23, 29, 13, 18, 15, 7, 12, 8, 4)):
            a = x + (i-10)*4.5*k
            draw.add_line((a, y-h*k), (a, y+h*k), IM_COL32(137, 193, 255, 230-abs(i-9)*11), 2.6*k)
        draw.add_line((x, y-34*k), (x, y+34*k), INK, 1.5*k)
        draw.add_triangle_filled((x-5*k, y-35*k), (x+5*k, y-35*k), (x, y-27*k), INK)


def _button(label, width, height, enabled):
    imgui.begin_disabled(not enabled)
    for state in (imgui.Col_.button, imgui.Col_.button_hovered, imgui.Col_.button_active):
        imgui.push_style_color(state, (0, 0, 0, 0))
    clicked = imgui.button('##' + label, (width, height))
    imgui.pop_style_color(3)
    active = enabled and (imgui.is_item_hovered() or imgui.is_item_focused())
    if active:
        imgui.set_mouse_cursor(imgui.MouseCursor_.hand)
    imgui.end_disabled()
    return clicked and enabled, active


def _action(app, live, width):
    k = theme.scale()
    x, y = imgui.get_cursor_screen_pos()
    title = 'Live overlay (OBS)' if live else 'Open recording'
    note = 'Show your tracking on stream' if live else 'Choose a file or bug-report ZIP.'
    enabled = live or not (app.busy or app.dialog is not None)
    h = 128*k
    clicked, active = _button(title, width, h, enabled)
    tips.hint(note)
    draw = imgui.get_window_draw_list()
    color = IM_COL32(192, 172, 255, 255) if live else BLUE
    fill = (36, 39, 68) if live else (29, 51, 84)
    draw.add_rect_filled((x, y), (x+width, y+h), IM_COL32(*fill, 255), 16*k)
    draw.add_rect((x, y), (x+width, y+h), color if active else IM_COL32(*[c*2+22 for c in fill], 255), 16*k)
    draw.add_circle_filled((x+49*k, y+h/2), 30*k, IM_COL32(255, 255, 255, 24))
    icon('Live overlay' if live else title, draw, x+49*k, y+h/2, 31*k, color)
    font = imgui.get_io().fonts.fonts[3]
    draw.add_text(font, font.font_size, (x+96*k, y+32*k), INK, title)
    draw.add_text((x+96*k, y+73*k), INK, note)
    if width >= 448*k:
        _art(draw, x+width-67*k, y+h/2, k, live)
    arrow = x + 106*k + _width(title, font)
    icon('arrow', draw, arrow, y + 47*k, 14*k, color)
    if clicked:
        if live:
            app.navigate('Live overlay')
        else:
            app.pick_recording()
            app.wake()


def _check(app, name, result, first, width):
    k = theme.scale()
    x, y = imgui.get_cursor_screen_pos()
    h = 169*k
    clicked, active = _button(name, width, h, result is not None)
    if result is None and not imgui.is_item_visible():
        return
    draw = imgui.get_window_draw_list()
    color = IM_COL32(*RATINGS[result.rating], 255) if first else BLUE if active else LINE
    fill = (41, 39, 36) if first else (29, 32, 41) if result else (25, 28, 36)
    draw.add_rect_filled((x, y), (x+width, y+h), IM_COL32(*fill, 255), 15*k)
    draw.add_rect((x, y), (x+width, y+h), color, 15*k, thickness=(1.6 if first or active else 1)*k)
    draw.add_circle_filled((x+42*k, y+42*k), 24*k, IM_COL32(37, 54, 82, 255) if result else LINE)
    icon(name, draw, x+42*k, y+42*k, 26*k, BLUE if result else MUTED)
    if result:
        badge(draw, result.rating, x+width-16*k, y+42*k, right=True)
        icon('arrow', draw, x+width-29*k, y+97*k, 18*k, color if first else MUTED)
        if active:
            details = result.headline + '\n' + result.meaning + '\n' + result.attempt
            tips.tooltip((details + '\n\n' + glossary.tooltip(name + ' ' + details)).strip())
    else:
        icon('lock', draw, x+width-29*k, y+42*k, 20*k, MUTED)
    font = theme.emphasis()
    draw.add_text(font, font.font_size, (x+19*k, y+84*k), INK if result else MUTED, name)
    text = result.headline if result else 'Open a recording to check this'
    font = imgui.get_font()
    # Keep short messages on one line. Longer explanations remain available on focus and on the section.
    available = width-36*k
    size = max(.9, min(1., available / max(1, imgui.calc_text_size(text).x))) * font.font_size
    room = available * font.font_size / size  # text is measured at full size and drawn at this one
    if imgui.calc_text_size(text, wrap_width=room).y > 2*font.font_size:
        while text and imgui.calc_text_size(text + '...', wrap_width=room).y > 2*font.font_size:
            text = text.rpartition(' ')[0] or text[:-1]
        text += '...'
    draw.add_text(font, size, (x+19*k, y+118*k), IM_COL32(214, 223, 238, 255) if result else MUTED,
                  text, None, available)
    if clicked:
        app.navigate(DESTINATIONS[name])


def _compare(app):
    if tips.button('Did my change help?'):
        app.advanced = True
        app.navigate('Sessions')


def timeline_check(app):
    """Use the same cached groups as Timeline, without changing the saved report."""
    data = app.data
    check = data.cards['Timeline']
    activity = data.activity
    # A disconnect can give Timeline a Check even when there are no clips.
    if not activity or not activity.get('clips') or check.rating not in (v.CHECK, v.PROBLEM):
        return check
    original = activity.get('pre_roll_s', 15.), activity.get('post_roll_s', 10.)
    if app.clip_roll == original:
        return check
    count = sum(v.worn_clip(clip) for _, _, clip, _ in data.clips(app.clip_roll)[0][2])
    return replace(check, headline=f'{count} {"clip" if count == 1 else "clips"} with your current settings.')


def short_left(text, page):
    """What the headline does not count, without the times, for a low window. The page has all of it."""
    count = text.rpartition('This leaves out ')
    return f"Time when a tracker was not worn is left out{': ' + count[2] if count[1] else '.'} See {page}." if text else ''


def _texts(full, short, width):
    """The lines below the headline. Where the cards would not fit below all of it, the first finding loses its details."""
    full, short = ([line for texts in lines if (line := ' '.join(filter(None, texts)))] for lines in (full, short))
    space = imgui.get_style().item_spacing.y
    taken = sum(imgui.calc_text_size(line, wrap_width=width).y + space for line in full) + imgui.get_frame_height() + space
    for line in full if imgui.get_content_region_avail().y - taken >= CARDS_H*theme.scale() else short:
        tips.text(line)


def _second(app, result):
    """The button for the jump or freeze that came second, beside the one for the headline."""
    if result.second:
        label = 'Show the jump' if ' jumped ' in result.also.partition('. ')[0] else 'Show the freeze'
        theme.continue_row(label, button=True)
        if tips.button(label):
            app.show_moment(*result.second)


def _results(app, cards, priority, width):
    from . import jump_pictures
    from .sessions import pending_placements, rebuild_placements
    from . import first_look

    k = theme.scale()
    name = 'Demo recording' if app.result.synthetic else str(app.data.body.get('recording') or 'Recording')
    if not app.result.synthetic and (app.anonymize or imgui.calc_text_size(name).x > width - 340*k):
        name = 'Recording'
    imgui.align_text_to_frame_padding()
    tips.colored(theme.ACCENT, name)
    theme.continue_row('Open recording', button=True)
    imgui.begin_disabled(app.busy or app.dialog is not None)
    if tips.button('Open recording'):
        app.pick_recording()
        app.wake()
    imgui.end_disabled()
    theme.continue_row('Live overlay (OBS)', button=True)
    if tips.button('Live overlay (OBS)'):
        app.navigate('Live overlay')
    first_look.newest_button(app)
    if not app.anonymize and width >= 760*k:
        theme.continue_row('Did my change help?', button=True)
        _compare(app)
    imgui.separator()
    if pending_placements(app):
        rebuild_placements(app)
        return True
    lead = priority or 'Tracking'
    result = cards[lead]
    headline = result.headline
    if not priority and all(card.rating == v.GOOD for card in cards.values()):
        headline = 'All six checks look good.'
    jump = jump_pictures.row(app.data, result) if lead == 'Tracking' and width >= 760*k else None
    top = imgui.get_cursor_screen_pos()
    if jump:
        imgui.begin_group()
        imgui.push_text_wrap_pos(imgui.get_cursor_pos_x() + width - 262*k)
    imgui.push_font(theme.emphasis(imgui.get_content_region_avail().y >= 300*k))  # else it alone would fill the window
    tips.text(headline)
    imgui.pop_font()
    text_width = width - 262*k if jump else width
    if lead == 'Tracking' and result.clip and result.moment is not None:
        when = recording_time(result.moment, 2).removesuffix('.00')
        clock, known = moments.sentence(app, result.moment), v.identity(result) if result.kind else result.source
        # The headline about interruptions has no time, and "That was at 21:43" has to say what. So this line always stays.
        said = '' if result.kind else f'At {when}, {result.device} stopped reporting a position.'
        _texts(((said, clock, result.line, known), (result.also,)), ((said, clock, result.also),), text_width)
        if tips.button('Show on timeline'):
            app.show_moment(result.device, result.moment)
        _second(app, result)
        if result.radio and result.device in app.data.wireless_names:
            theme.continue_row('Check wireless', button=True)
            if tips.button('Check wireless'):
                app.show_wireless(result.device)
        elif result.device in app.data.body['devices']:
            theme.continue_row('Check placement', button=True)
            if tips.button('Check placement'):
                app.show_placement(result.device)
    else:
        known, also = v.identity(result), result.also if lead == 'Tracking' else ''
        _texts(((known,), (also,)), ((also or known,),), text_width)
        label = title(DESTINATIONS[lead]) if lead != 'Reflections' else lead
        if tips.button('View ' + label):
            app.navigate(DESTINATIONS[lead])
        if also:
            _second(app, result)
        if known and result.device in app.data.body['devices']:
            theme.continue_row('Check placement', button=True)
            if tips.button('Check placement'):
                app.show_placement(result.device)
    if jump:
        imgui.pop_text_wrap_pos()
        imgui.end_group()
        height = max(118*k, imgui.get_item_rect_size().y)
        jump_pictures.path(jump, '', small=True)(imgui.get_window_draw_list(), top.x + width - 244*k, top.y, 244*k, height, k)
        imgui.set_cursor_screen_pos((top.x, top.y + height))
        imgui.dummy((1, 1))
    # Clips can be left out without an interruption, such as position jumps on the floor.
    if left := cards['Timeline'].left_out or cards['Tracking'].left_out:
        # Two rows of cards come first. The pages behind them say it in full.
        said = v.in_recording if cards['Tracking'].live else str
        room = imgui.get_content_region_avail().y - imgui.calc_text_size(said(left), wrap_width=width).y >= CARDS_H*k
        tips.text(said(left if room else short_left(left, 'Overview' if cards['Tracking'].left_out else 'Timeline')))
    if imgui.get_content_region_avail().y >= CARDS_H*k:  # in a low window the first row of cards needs this space
        imgui.spacing()
    return False


def _start(app, width, gap):
    from . import first_look

    k = theme.scale()
    if app.checking_recording:
        theme.heading('Checking your recording...', theme.emphasis())
        tips.text('Your results will appear here when the replay finishes.')
        imgui.spacing()
        first_look.brief(app)
        _action(app, True, width)
        return
    imgui.push_font(theme.emphasis(True))
    heading = 'What would you like to do?'
    imgui.text_wrapped(heading)
    imgui.pop_font()
    theme.continue_row('Try the demo', button=True)
    imgui.begin_disabled(app.busy or app.dialog is not None)
    if tips.button('Try the demo'):
        app.start_demo()
    imgui.end_disabled()
    if app.error:
        tips.colored(theme.BAD, app.status)
    else:
        tips.text('Open an openhouse bug-report ZIP with your recording and room map.')
    first_look.brief(app)
    first_look.newest_tile(app, width)
    columns = 2 if width >= 692*k else 1
    for i in range(2):
        if i % columns:
            imgui.same_line(spacing=gap)
        _action(app, bool(i), min(imgui.get_content_region_avail().x, (width-gap*(columns-1))/columns))
    imgui.begin_disabled(app.busy or app.dialog is not None)
    label = 'Save a private analysis on this PC'
    if width >= 460*k:
        label += ' for faster replays'
    changed, save = imgui.checkbox(label, app.use_saved)
    if changed:
        app.choose_use_saved(save)
    imgui.end_disabled()
    if app.error:
        tips.text('You can also drop a recording and its matching roommap.json together.')
    if not app.anonymize:
        imgui.dummy((1, 11*k))
        _compare(app)
    imgui.dummy((1, 11*k))
    x, y = imgui.get_cursor_screen_pos()
    theme.heading('Recording checks', theme.emphasis())
    if width > 540*k:
        right = x+width
        for level in (v.PROBLEM, v.CHECK, v.GOOD):
            right -= badge(imgui.get_window_draw_list(), level, right, y+13*k, right=True, small=True) + 18*k
    imgui.dummy((1, 8*k))


PLACEMENT_HELP = 'Open Review placements. Set Worn on and choose Save placement privately.'


def visible_cards(app, cards):
    """Keep every destination. Only the Home shortcuts depend on what the recording can show."""
    if not cards or app.result.synthetic:
        return v.CARDS
    skip = {name for name, card in cards.items() if card.detail_only}
    if cards['Reflections'].rating == v.UNKNOWN:
        skip.add('Reflections')
    if cards['Trackers'].rating in (v.GOOD, v.UNKNOWN) and not any(
            row.get('hardware_class') not in ('controller', 'hmd') for row in app.data.body['devices'].values()):
        skip.add('Trackers')
    return tuple(name for name in v.CARDS if name not in skip)


def draw(app):
    from .sessions import _can_save

    k = theme.scale()
    width = imgui.get_content_region_avail().x
    gap = 16*k
    cards = app.data.cards if app.data else {}
    priority = v.first(cards) if cards else None
    if cards:
        timeline = timeline_check(app)
        if timeline is not cards['Timeline']:
            cards = dict(cards, Timeline=timeline)
        if cards['Trackers'].rating == v.UNKNOWN and _can_save(app):
            cards = dict(cards, Trackers=replace(cards['Trackers'], headline='Choose where you wore each tracker.',
                                                attempt=PLACEMENT_HELP))
        if _results(app, cards, priority, width):
            if not app.data:
                return
            priority = None
            cards = dict(cards)
            for section in ('Tracking', 'Trackers'):
                cards[section] = replace(cards[section], rating=v.UNKNOWN, headline='Placements changed.',
                                         meaning='These results are outdated.', attempt='Rebuild the report.')
    else:
        _start(app, width, gap)
        if app.checking_recording:
            return
    columns = min(3, max(1, int((width+gap)/(248*k+gap))))
    for i, name in enumerate(visible_cards(app, cards)):
        if i % columns:
            imgui.same_line(spacing=gap)
        elif i:
            imgui.dummy((1, 1))
        card_width = min(imgui.get_content_region_avail().x, (width-gap*(columns-1))/columns)
        _check(app, name, cards.get(name), name == priority, card_width)
    if cards and not app.anonymize and width < 760*k:
        _compare(app)


def footer(app):
    data = app.data
    if data:
        text = 'Demo recording' if app.result.synthetic else 'Recording checks'
        end = f'{recording_time(data.room.get("duration"))} replay   /   {len(data.body["devices"])} devices'
    else:
        text, end = 'No recording open', 'Drop a bug-report ZIP here, or a recording with its roommap.json.'
    width = imgui.get_content_region_avail().x
    imgui.text_unformatted(text)
    if width > imgui.calc_text_size(text+end).x + 32:
        imgui.same_line(imgui.get_window_width() - imgui.calc_text_size(end).x - 12)
        imgui.text_colored(theme.ACCENT, end)
