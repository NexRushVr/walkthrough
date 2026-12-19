"""Exercise the real library layout without a window or a recording."""

from types import SimpleNamespace

import pytest

pytest.importorskip('imgui_bundle')
from imgui_bundle import imgui


@pytest.mark.parametrize('width', [640, 1000])
def test_library_draws_visible_rows_and_keeps_choices(tmp_path, monkeypatch, width):
    from walkthrough import verdicts
    from walkthrough.app import theme, tips
    from walkthrough.app.sessions import Sessions

    library = Sessions(tmp_path)
    for i in range(1000):
        path = f'report-{i}'
        library.entries[path] = dict(capture_time=None, duration_s=60 + i, map_mismatch=i % 3 == 0, copies=[])
        library.bindings[path] = path, {}
        library.links.append(path)
        library.badges[path] = verdicts.GOOD, verdicts.CHECK
        library.confirmed[path] = set()
    library._make_cards()
    library.reports = [0, 1]
    app = SimpleNamespace(busy=False)
    calls = []
    focused = []
    request = []
    card = library.card
    button = tips.button

    def control(label):
        if request == [calls[-1][0]] and label == 'Use as After':
            imgui.set_keyboard_focus_here()
            request.clear()
        pressed = button(label)
        if imgui.is_item_focused():
            focused.append((calls[-1][0], label))
        return pressed

    def record(app, key, index):
        calls.append((index, imgui.get_cursor_screen_pos().y))
        card(app, key, index)

    monkeypatch.setattr(library, 'card', record)
    monkeypatch.setattr(tips, 'button', control)
    context = imgui.create_context()
    try:
        io = imgui.get_io()
        io.set_ini_filename('')
        io.display_size = width, 500
        io.config_flags |= imgui.ConfigFlags_.nav_enable_keyboard
        theme.apply()
        theme.load_fonts()
        io.fonts.get_tex_data_as_rgba32()

        def render(scroll=None):
            calls.clear()
            focused.clear()
            imgui.new_frame()
            imgui.set_next_window_size(io.display_size)
            imgui.set_next_window_pos((0, 0))
            if scroll is not None:
                imgui.set_next_window_scroll((0, scroll))
            imgui.begin(f'library test {width}')
            library.library(app)
            extent = imgui.get_scroll_max_y()
            imgui.end()
            imgui.render()
            assert 0 < len(calls) < 24
            return extent

        render()
        render()
        extent = render()
        assert calls[0][0] == 0 and extent > 10000
        render(extent / 2)
        assert 300 < calls[0][0] < 700
        positions = calls.copy()
        render()
        assert calls == positions
        render(extent)
        assert calls[-1][0] == 999
        assert len(library.link_labels) == len(library.links) == 1000
        library._select_report(0, 999, {'Tracker 1': 'left foot'})
        render()
        assert library.reports == [999, 1] and calls[-1][0] == 999
        render(0)
        assert calls[0][0] == 0
        render()
        last = calls[-1][0]
        request.append(last)
        render()
        render()
        assert focused == [(last, 'Use as After')]
        imgui.get_current_context().nav_disable_highlight = False
        io.add_key_event(imgui.Key.tab, True)
        render()
        io.add_key_event(imgui.Key.tab, False)
        render()
        assert focused == [(last + 1, 'Use as Before')]
        render(extent)
        assert focused == [(last + 1, 'Use as Before')] and calls[-1][0] == 999
        library.entries['unlinked'] = dict(capture_time=None, duration_s=2000, map_mismatch=True, copies=[])
        library.sort = 2
        library._make_cards()
        render(0)
        assert calls[0][0] is None and calls[1][0] == 999
        assert library.reports == [999, 1] and len(library.link_labels) == 1000
    finally:
        imgui.destroy_context(context)
