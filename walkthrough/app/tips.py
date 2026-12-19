"""Attach glossary help to the actual ImGui item without changing its hit area."""

from imgui_bundle import imgui

from walkthrough import glossary


def hint(label):
    if imgui.is_item_hovered(imgui.HoveredFlags_.allow_when_disabled) or imgui.is_item_focused():
        copy = glossary.tooltip(label.split('##', 1)[0])
        if copy:
            imgui.begin_tooltip()
            try:
                imgui.push_text_wrap_pos(min(imgui.get_font_size() * 21, imgui.get_io().display_size.x * .8))
                imgui.text_unformatted(copy)
                imgui.pop_text_wrap_pos()
            finally:
                imgui.end_tooltip()


def text(label):
    imgui.text_wrapped(label)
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
    query = app.search.strip().casefold()
    found = False
    for name, group in glossary.GROUPS.items():
        rows = [(term, copy) for term, copy in group.items() if query in (term + ' ' + copy).casefold()]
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
