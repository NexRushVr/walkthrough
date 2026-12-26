"""Attach glossary help to the actual ImGui item without changing its hit area."""

import re

from imgui_bundle import imgui

from walkthrough import glossary


def tooltip(copy):
    imgui.begin_tooltip()
    try:
        imgui.push_text_wrap_pos(min(imgui.get_font_size() * 21, imgui.get_io().display_size.x * .8))
        imgui.text_unformatted(copy)
        imgui.pop_text_wrap_pos()
    finally:
        imgui.end_tooltip()


def hint(label):
    # A click with the mouse leaves the focus on the button. The help for it is for somebody who uses the keyboard.
    if (imgui.is_item_hovered(imgui.HoveredFlags_.allow_when_disabled)
            or imgui.is_item_focused() and imgui.get_io().nav_visible):
        copy = glossary.tooltip(label.split('##', 1)[0])
        if copy:
            tooltip(copy)


NUMBER = re.compile(r'\d\.\d')


def whole(text, width):
    """ImGui may end a line after any point, also inside 1.0.5 or 4.31%. This is a width at which no number is cut."""
    if not NUMBER.search(text) or imgui.calc_text_size(text).x <= width:
        return width
    line = ''
    for word in text.split(' '):
        longer = f'{line} {word}' if line else word
        if imgui.calc_text_size(longer).x <= width:
            line = longer
            continue
        point = longer[:len(longer) - len(word) + word.find('.') + 1]
        if line and NUMBER.search(word) and imgui.calc_text_size(point).x <= width + 1:  # the size is rounded up
            shorter = imgui.calc_text_size(line).x
            return whole(text, shorter) if shorter > width/3 else width
        line = word
    return width


def wrap(label):
    """Set where this text wraps: at the width that is set already or at the end of the space, and never inside a number."""
    begin, end = imgui.get_cursor_pos_x(), imgui.internal.get_current_window().dc.text_wrap_pos
    width = end - begin if end > 0 else imgui.get_content_region_avail().x
    imgui.push_text_wrap_pos(max(begin + 1, begin + whole(label, width)))


def text(label):
    wrap(label)
    imgui.text_wrapped(label)
    imgui.pop_text_wrap_pos()
    hint(label)


def colored(color, label):
    imgui.push_style_color(imgui.Col_.text, color)
    text(label)
    imgui.pop_style_color()


def button(label, *args):
    pressed = imgui.button(label, *args)
    hint(label)
    return pressed


def header(label):
    expanded = imgui.collapsing_header(label)
    hint(label)
    return expanded


def separator(label):
    imgui.separator_text(label)
    hint(label)


def combo(label, index, choices):
    changed, index = imgui.combo(label, index, choices)
    hint(label)
    return changed, index


def draw(app):
    imgui.text_wrapped('Hover over a technical label for its meaning, or search the terms and definitions below.')
    imgui.set_next_item_width(-1)
    _, app.search = imgui.input_text_with_hint('##glossary', 'Search terms and definitions', app.search)
    matches = glossary.search(app.search)
    found = False
    for name, group in glossary.GROUPS.items():
        rows = [(term, copy) for term, copy in group.items() if term in matches]
        if rows:
            found = True
            imgui.spacing()
            imgui.text_wrapped(name)
            imgui.separator()
            for term, copy in rows:
                imgui.text_colored((.53, .74, 1., 1.), term)
                imgui.text_wrapped(copy)
    if not found:
        imgui.text_wrapped('No matching terms. Try a shorter word.')
