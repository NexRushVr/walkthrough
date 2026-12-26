"""Shared desktop UI styles for Walkthrough."""

import os
from pathlib import Path

from imgui_bundle import IM_COL32, imgui

from . import tips

# Palette, sizing, and sidebar selection treatment adapted from openhouse (MIT),
# Copyright (c) 2026 YusufOzmen01. See NOTICE for the openhouse license.
ACCENT = (110 / 255, 168 / 255, 1, 1)
GOOD = (0.36, 0.80, 0.45, 1)
WARN = (1, 0.78, 0.30, 1)
BAD = (1, 0.42, 0.40, 1)
TITLE_SIZE = 27
TEXT_SIZE = 21  # Segoe UI's visible text is about 16 px at this atlas height.
TABLE_FLAGS = (imgui.TableFlags_.row_bg | imgui.TableFlags_.borders_inner_h |
               imgui.TableFlags_.sizing_stretch_prop | imgui.TableFlags_.pad_outer_x)


def continue_row(label, *, button=False, extra=0):
    """Join the last item only when the next control fits before the scrollbar."""
    style = imgui.get_style()
    width = imgui.calc_text_size(label).x + (2 * style.frame_padding.x if button else extra)
    right = imgui.get_cursor_screen_pos().x + imgui.get_content_region_avail().x
    if imgui.get_item_rect_max().x + style.item_spacing.x + width <= right:
        imgui.same_line()


def _blocks(columns, rows, weights):
    """[(column numbers, their widths)]. By weight, but never narrower than the longest word, so no name or number breaks.

    Columns that do not fit beside each other follow in a second table, which repeats the first one.
    """
    space, gap = imgui.get_content_region_avail().x, 2 * imgui.get_style().cell_padding.x
    words = [{word for item in column for word in str(item).split()} for column in zip(columns, *rows)]
    need = [min(space / 2 - gap, max((imgui.calc_text_size(word).x for word in found), default=0) + 2) for found in words]
    blocks = [[0]]
    for i in range(1, len(columns)):
        if len(blocks[-1]) > 1 and sum(need[j] + gap for j in (*blocks[-1], i)) > space:
            blocks.append([0])
        blocks[-1].append(i)
    for block in blocks:
        free, room, total = list(block), space - gap * len(block), sum(weights[i] for i in block)
        while tight := [i for i in free if need[i] > room * weights[i] / total]:
            free = [i for i in free if i not in tight]
            room, total = room - sum(need[i] for i in tight), sum(weights[i] for i in free)
        yield block, [max(1., room * weights[i] / total) if i in free else need[i] for i in block]


def table(name, columns, rows, weights=None):
    """Use wrapped headers as well as wrapped cells so long labels stay legible."""
    rows = [tuple(row) for row in rows]
    for number, (block, widths) in enumerate(_blocks(columns, rows, weights or [1.] * len(columns))):
        if number:
            imgui.spacing()
        if not imgui.begin_table(f'{name}-{number + 1}' if number else name, len(block), TABLE_FLAGS):
            continue
        try:
            for i, width in zip(block, widths):
                imgui.table_setup_column(columns[i], imgui.TableColumnFlags_.width_stretch, width)

            def cells(row):
                for i in block:
                    imgui.table_next_column()
                    tips.wrap(str(row[i]))
                    imgui.text_unformatted(str(row[i]))
                    imgui.pop_text_wrap_pos()
                    tips.hint(str(row[i]))

            imgui.table_next_row(imgui.TableRowFlags_.headers)
            cells(columns)
            for row in rows:
                imgui.table_next_row()
                cells(row)
        finally:
            imgui.end_table()


def apply(scale=1.0):
    imgui.style_colors_dark()
    style = imgui.get_style()
    style.window_rounding = 0
    style.frame_padding = (8, 6)
    style.item_spacing = (10, 8)
    style.window_padding = (12, 12)
    style.frame_rounding = 6
    style.child_rounding = 8
    style.grab_rounding = 6
    style.popup_rounding = 8
    style.scrollbar_rounding = 8
    style.tab_rounding = 6
    style.scale_all_sizes(scale)
    colors = {
        'window_bg': (.067, .075, .098, 1),
        'child_bg': (.11, .122, .157, .92),
        'popup_bg': (.10, .11, .14, 1),  # solid: text of the page behind must not show through a dialog
        'modal_window_dim_bg': (.02, .02, .04, .6),
        'border': (.25, .27, .33, .6),
        'separator': (.22, .24, .30, 1),
        'frame_bg': (.14, .16, .20, 1),
        'frame_bg_hovered': (.19, .22, .28, 1),
        'frame_bg_active': (.22, .26, .34, 1),
        'button': (.20, .33, .55, 1),
        'button_hovered': (.26, .42, .68, 1),
        'button_active': (.17, .28, .48, 1),
        'header': (.20, .33, .55, .55),
        'header_hovered': (.26, .42, .68, .7),
        'header_active': (.26, .42, .68, .9),
        'tab': (.14, .16, .20, 1),
        'tab_hovered': (.26, .42, .68, 1),
        'tab_selected': (.20, .33, .55, 1),
        'check_mark': (.45, .68, 1, 1),
        'slider_grab': (.36, .58, .95, 1),
        'slider_grab_active': (.45, .68, 1, 1),
        'plot_histogram': (.36, .62, 1, 1),
        'plot_lines': (.45, .68, 1, 1),
        'table_header_bg': (.12, .14, .18, 1),
        'table_border_strong': (.25, .27, .33, .8),
        'table_border_light': (.20, .22, .27, .8),
        'table_row_bg_alt': (1, 1, 1, .025),
        'scrollbar_bg': (0, 0, 0, 0),
    }
    for name, color in colors.items():
        style.set_color_(getattr(imgui.Col_, name), color)


def load_fonts(scale=1.0):
    atlas = imgui.get_io().fonts
    folder = Path(os.environ.get('WINDIR', '')) / 'Fonts'

    def add(size, bold=False):
        path = folder / ('seguisb.ttf' if bold else 'segoeui.ttf')
        if path.is_file():
            try:
                return atlas.add_font_from_file_ttf(str(path), size * scale)
            except (OSError, RuntimeError):
                pass
        config = imgui.ImFontConfig()
        config.size_pixels = round(size * scale * .85)
        return atlas.add_font_default(config)

    add(TEXT_SIZE)
    add(27, True)
    add(40, True)
    return add(TITLE_SIZE, True)


def emphasis(large=False):
    fonts = imgui.get_io().fonts.fonts
    return fonts[2 if large else 1] if len(fonts) >= 3 else imgui.get_font()


def scale():
    return imgui.get_io().fonts.fonts[0].font_size / TEXT_SIZE


def heading(label, font):
    imgui.push_font(font)
    imgui.text_unformatted(label)
    imgui.pop_font()
    tips.hint(label)


def beside_heading(label, font):
    """A short note after the heading just drawn in this font. Where it fits on that line, on the same baseline."""
    below = imgui.get_cursor_pos_y()
    continue_row(label)
    if imgui.get_cursor_pos_y() < below:
        imgui.set_cursor_pos_y(imgui.get_cursor_pos_y() + font.ascent - imgui.get_font().ascent)
    tips.colored(ACCENT, label)


def _row(start, width, height, selected):
    """Background shared by every sidebar row, for the item just submitted."""
    font = imgui.get_font_size()
    draw = imgui.get_window_draw_list()
    end = (start.x + width, start.y + height)
    hovered = imgui.is_item_hovered()
    if selected:
        draw.add_rect_filled(start, end, IM_COL32(110, 168, 255, 48), font * .5)
        draw.add_rect_filled((start.x, start.y + height * .22), (start.x + font * .22, end[1] - height * .22),
                             IM_COL32(110, 168, 255, 255), font * .11)
    elif hovered or imgui.is_item_focused():
        draw.add_rect_filled(start, end, IM_COL32(255, 255, 255, 14), font * .5)
    if hovered:
        imgui.set_mouse_cursor(imgui.MouseCursor_.hand)


def quiet_button(label, selected, width, height, color, indent, text=None):
    """A button that looks like the sidebar rows around it. Its text is drawn apart, so a new label cannot move it."""
    start = imgui.get_cursor_screen_pos()
    for name in ('button', 'button_hovered', 'button_active', 'text'):
        imgui.push_style_color(getattr(imgui.Col_, name), (0, 0, 0, 0))
    pressed = imgui.button(label, (width, height))
    imgui.pop_style_color(4)
    _row(start, width, height, selected)
    draw = imgui.get_window_draw_list()
    draw.add_text((start.x + indent, start.y + (height - imgui.get_font_size()) / 2), color, text or label)
    return pressed


def chevron(x, y, size, opened, color):
    half = size / 2
    points = [(-1, -.5), (0, .5), (1, -.5)] if opened else [(-.5, -1), (.5, 0), (-.5, 1)]
    imgui.get_window_draw_list().add_polyline([imgui.ImVec2(x + a * half, y + b * half) for a, b in points],
                                              color, 0, max(1.4, size * .16))


def navigation(label, selected, icon, width, height):
    start = imgui.get_cursor_screen_pos()
    font = imgui.get_font_size()
    pressed = imgui.invisible_button(label, (width, height))
    _row(start, width, height, selected)
    draw = imgui.get_window_draw_list()
    color = IM_COL32(240, 243, 248, 255) if selected else IM_COL32(190, 195, 205, 255)
    if icon:
        icon(draw, start.x + font, start.y + height / 2, font * .84, color)
    draw.add_text((start.x + font * 2.1, start.y + (height - font) / 2), color, label)
    return pressed


def mark(size):
    """Draw the app icon beside the product name, from the same shapes make_icon renders into walkthrough.ico."""
    from . import make_icon as icon

    p = imgui.get_cursor_screen_pos()
    draw = imgui.get_window_draw_list()
    x0, y0, x1, _, radius = icon.TILE
    k = size / (x1 - x0)

    def at(x, y):
        return p.x + (x - x0) * k, p.y + (y - y0) * k

    def disc(centre, r, color):
        draw.add_circle_filled(at(*centre), r * k, IM_COL32(*color))

    draw.add_rect_filled(p, (p.x + size, p.y + size), IM_COL32(*icon.NAVY), radius * k)
    draw.add_convex_poly_filled([at(*point) for point in icon.beam_on_tile()], IM_COL32(*icon.LIGHT))
    cx, cy, w, h, corner = icon.STATION
    draw.add_rect_filled(at(cx - w / 2, cy - h / 2), at(cx + w / 2, cy + h / 2), IM_COL32(*icon.DARK), corner * k)
    disc((cx, cy), icon.LENS, icon.GREEN)
    head, head_radius, capsules = icon.figure_parts(*icon.FIGURE)
    disc(head, head_radius, icon.PALE)
    for start, end, width in capsules:
        draw.add_line(at(*start), at(*end), IM_COL32(*icon.PALE), width * k)
        disc(start, width / 2, icon.PALE)
        disc(end, width / 2, icon.PALE)
    for point in icon.POINTS:
        disc(point, icon.POINT, icon.GREEN)
    imgui.dummy((size, size))
    imgui.same_line()
