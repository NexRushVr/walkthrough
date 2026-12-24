"""The sidebar list fits a normal window without scrolling, and a window too short for it stays predictable."""
from dataclasses import replace
from math import ceil
from types import SimpleNamespace

import pytest

pytest.importorskip('imgui_bundle')
from imgui_bundle import imgui

from test_app_safety import frames, press
from walkthrough.app import home, main, panels, theme
from walkthrough.app.demo import make_result

NAMES = [home.LABELS.get(tab, tab) for tab in home.PRIMARY]
MORE = [home.LABELS.get(tab, tab) for tab in home.ADVANCED]
FOOTER = (home.HELP, 'About')
STATES = ('no recording', 'report', 'error', 'loading')


def first_window(width, height, scale, taskbar):
    """The window main._window_box opens on a display of this size and scaling. taskbar is its height at 100 %."""
    glfw = SimpleNamespace(get_primary_monitor=lambda: 'display',
                           get_monitor_content_scale=lambda _: (scale, scale),
                           get_monitor_workarea=lambda _: (0, 0, width, height - round(taskbar * scale)))
    return main._window_box(glfw, (1200, 735))[0]


# 48 px is the Windows 11 taskbar at 100 %. The maximized sizes take 31 px more for the title bar. Both are estimates.
FITS = [
    (first_window(1920, 1080, 1.5, 48), 1.5),  # the 1800 x 948 window where the list used to scroll
    ((1920, 1080 - round(79 * 1.5)), 1.5),  # the same display, maximized
    (first_window(2560, 1440, 2, 48), 2),
    ((1366, 768 - 79), 1),  # a small laptop display, maximized
    ((1200, 735), 1), ((1920, 1080), 1), ((1920, 1080), 1.5),  # these fitted before, with the usual rows
]
SHORT = [((820, 500), 1), ((820, 500), 1.25), ((1280, 720), 1.5)]  # 820 x 500 is the smallest window allowed


def test_the_first_window_sizes_are_the_ones_the_app_opens():
    assert FITS[0][0] == (1800, 948) and FITS[2][0] == (2400, 1264)


@pytest.fixture(scope='module')
def result(tmp_path_factory):
    return make_result(tmp_path_factory.mktemp('demo'))


@pytest.fixture
def seen(monkeypatch):
    """What the last frame drew: row name to rectangle, the sidebar's two child windows, and the page list."""
    found = SimpleNamespace(rows={}, boxes={}, pages=None)
    navigation, button, end, combo = theme.navigation, theme.quiet_button, imgui.end_child, imgui.combo

    def record(label):
        low, high = imgui.get_item_rect_min(), imgui.get_item_rect_max()
        found.rows[label.lstrip('v> ')] = tuple(round(value, 1) for value in (low.x, low.y, high.x, high.y))

    def row(label, *args, **kwargs):
        pressed = navigation(label, *args, **kwargs)
        record(label)
        return pressed

    def quiet(label, *args, **kwargs):
        pressed = button(label, *args, **kwargs)
        record(label)
        return pressed

    def child():
        name = imgui.internal.get_current_window().name.split('/')[-1].rsplit('_', 1)[0]
        if name in ('sidebar', 'sidebar-rows'):
            low, size = imgui.get_window_pos(), imgui.get_window_size()
            found.boxes[name] = (round(low.x, 1), round(low.y, 1), round(low.x + size.x, 1), round(low.y + size.y, 1),
                                 imgui.get_scroll_max_y(), imgui.get_scroll_y())
        end()

    def pages(label, current, items, *args):
        if label == '##Page':
            found.pages = items[current], list(items)
        return combo(label, current, items, *args)

    monkeypatch.setattr(theme, 'navigation', row)
    monkeypatch.setattr(theme, 'quiet_button', quiet)
    monkeypatch.setattr(imgui, 'end_child', child)
    monkeypatch.setattr(imgui, 'combo', pages)

    def draw(render, times=2):
        for _ in range(times):
            found.rows, found.boxes, found.pages = {}, {}, None
            render()
        return dict(found.rows)
    found.draw = draw
    return found


def states(app, result, monkeypatch):
    """Put the app into each state in turn: nothing opened, a report, an error and a running job."""
    for state in STATES:
        with monkeypatch.context() as patch:
            if state == 'report':
                app.load(replace(result))
            elif state == 'error':
                app.status, app.error = 'Could not read the recording.', True
            elif state == 'loading':
                app.error = False
                app.status = 'Replaying recording'
                patch.setattr(main.App, 'busy', True)
            yield state


def heights():
    """The lowest and the usual row height at the current scaling: the text height and 27 px at 100 %."""
    return ceil(imgui.get_io().fonts.fonts[0].font_size), round(27 * theme.scale())


def hidden(seen):
    """Rows of the list that are not completely inside its window."""
    _, top, _, bottom, _, _ = seen.boxes['sidebar-rows']
    return [name for name, (_, low, _, high) in seen.rows.items() if name not in FOOTER and (low < top or high > bottom)]


@pytest.mark.parametrize('size, scale', FITS)
def test_the_open_list_fits_and_never_moves(tmp_path, result, seen, monkeypatch, size, scale):
    app = main.App(tmp_path, tmp_path)
    with frames(app, size, scale, details=False) as render:
        closed = seen.draw(render)
        assert list(closed) == [*NAMES, 'ADVANCED', *FOOTER]
        press(render, '>  ADVANCED')
        first = seen.draw(render)
        sidebar, box = seen.boxes['sidebar'], seen.boxes['sidebar-rows']
        assert list(first) == [*NAMES, 'ADVANCED', *MORE, *FOOTER]
        assert {name: first[name] for name in closed} == closed  # opening the group only adds rows
        assert box[4] == 0 and not hidden(seen)  # nothing to scroll: every row is on screen at once
        assert len({(round(right - left), round(bottom - top)) for left, top, right, bottom in first.values()}) == 1
        lowest, usual = heights()
        assert lowest <= first['Home'][3] - first['Home'][1] <= usual  # never lower than the text
        for state in states(app, result, monkeypatch):
            for tab in panels.TABS:
                app.navigate(tab)
                assert seen.draw(render) == first, (state, tab)
                assert (seen.boxes['sidebar'], seen.boxes['sidebar-rows']) == (sidebar, box), (state, tab)
        # In-page routes that used to scroll the list: a button to an advanced page and the way back.
        for tab in ('Driver events', 'Home', 'Replay settings', 'Overview', 'Radio over time'):
            app.navigate(tab)
            assert seen.draw(render, 1) == first and seen.draw(render) == first, tab
        press(render, 'v  ADVANCED')
        assert seen.draw(render) == closed
        assert not app.draw_failures


@pytest.mark.parametrize('size, scale', FITS[4:])
def test_windows_that_fitted_before_keep_the_usual_rows(tmp_path, seen, size, scale):
    app = main.App(tmp_path, tmp_path)
    app.advanced = True
    with frames(app, size, scale, details=False) as render:
        rows = seen.draw(render)
        assert {round(bottom - top) for _, top, _, bottom in rows.values()} == {heights()[1]}


@pytest.mark.parametrize('size, scale', SHORT)
def test_a_short_window_scrolls_only_to_show_the_page_it_arrives_on(tmp_path, result, seen, monkeypatch, size, scale):
    app = main.App(tmp_path, tmp_path)
    app.advanced = True
    with frames(app, size, scale, details=False) as render:
        first = seen.draw(render)
        sidebar = seen.boxes['sidebar']
        assert seen.boxes['sidebar-rows'][4] > 0  # too short even for the lowest rows: this list has to scroll
        sizes = {(round(right - left), round(bottom - top)) for left, top, right, bottom in first.values()}
        assert sizes == {(round(first['Home'][2] - first['Home'][0]), heights()[0])}  # the lowest rows
        for state in states(app, result, monkeypatch):
            for tab in (*panels.TABS, *reversed(panels.TABS)):
                before, box = seen.draw(render, 1), seen.boxes['sidebar-rows']
                shown = home.title(tab) not in hidden(seen)
                app.navigate(tab)
                seen.draw(render, 1)
                after = seen.draw(render)
                assert home.title(tab) not in hidden(seen), (state, tab)  # the page's own row is on screen
                if shown:
                    # Its row was already on screen, so nothing moves at all.
                    assert after == before and seen.boxes['sidebar-rows'] == box, (state, tab)
                shift = after['Home'][1] - first['Home'][1]
                for name, (left, top, right, bottom) in first.items():
                    move = 0 if name in FOOTER else shift  # the list moves as one piece, the footer never
                    assert after[name] == pytest.approx((left, top + move, right, bottom + move), abs=.2), (state, tab)
                assert seen.boxes['sidebar'] == sidebar, (state, tab)
            # The state itself moves nothing: the same page drawn again is where it was.
            assert seen.draw(render) == after, state
        assert not app.draw_failures


@pytest.mark.parametrize('scale', [1.5, 2])
def test_the_smallest_window_at_high_scaling_lists_the_same_pages_in_every_state(tmp_path, result, seen, monkeypatch,
                                                                                 scale):
    app = main.App(tmp_path, tmp_path)
    with frames(app, (820, 500), scale, details=False) as render:
        for state in states(app, result, monkeypatch):
            for tab in panels.TABS:
                app.navigate(tab)
                assert not seen.draw(render) and 'sidebar-rows' not in seen.boxes  # no list that could scroll
                assert seen.pages == (home.title(tab), [*NAMES, *MORE, home.HELP]), (state, tab)
        assert not app.draw_failures
