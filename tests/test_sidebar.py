"""The sidebar stays put. Only the window size may change where its rows are."""
from dataclasses import replace

import pytest

pytest.importorskip('imgui_bundle')
from imgui_bundle import imgui

from test_app_safety import frames, press
from walkthrough.app import home, main, panels, theme
from walkthrough.app.demo import make_result

SIZES = [((1200, 735), 1), ((1280, 720), 1.5), ((820, 500), 1), ((1920, 1080), 1), ((1920, 1080), 1.5)]
NAMES = [home.LABELS.get(tab, tab) for tab in home.PRIMARY]
MORE = [home.LABELS.get(tab, tab) for tab in home.ADVANCED]


@pytest.fixture(scope='module')
def result(tmp_path_factory):
    return make_result(tmp_path_factory.mktemp('demo'))


@pytest.fixture
def app(tmp_path, result):
    app = main.App(tmp_path, tmp_path)
    app.load(replace(result))
    return app


@pytest.fixture
def rows(monkeypatch):
    """Row name to rectangle, with the highlighted names under None."""
    seen, navigation, button = {None: []}, theme.navigation, theme.quiet_button

    def record(label, selected):
        low, high = imgui.get_item_rect_min(), imgui.get_item_rect_max()
        seen[label.lstrip('v> ')] = tuple(round(value, 1) for value in (low.x, low.y, high.x, high.y))
        if selected:
            seen[None].append(label.lstrip('v> '))

    def row(label, selected, *args, **kwargs):
        pressed = navigation(label, selected, *args, **kwargs)
        record(label, selected)
        return pressed

    def quiet(label, selected, *args, **kwargs):
        pressed = button(label, selected, *args, **kwargs)
        record(label, selected)
        return pressed

    monkeypatch.setattr(theme, 'navigation', row)
    monkeypatch.setattr(theme, 'quiet_button', quiet)

    def draw(render, times=2):
        for _ in range(times):
            seen.clear()
            seen[None] = []
            render()
        return dict(seen)
    return draw


def places(found):
    return {name: place for name, place in found.items() if name}


@pytest.mark.parametrize('size, scale', SIZES)
def test_rows_stay_put_on_every_page(app, rows, size, scale):
    with frames(app, size, scale, details=False) as render:
        first = places(rows(render))
        assert list(first) == [*NAMES, 'ADVANCED', home.HELP, 'About']
        for status, note in (('Reports ready', None), ('Copied. Paste it into OBS.', None),
                             ('Reports ready', 'The room file is newer than this recording.')):
            app.status = status
            object.__setattr__(app.result, 'room_note', note)
            # Every page once, then the pages with different warnings and footers.
            every = [tab for tab in (*home.PRIMARY, *home.VIEWS, home.HELP) if tab not in home.ADVANCED]
            for tab in every if status == 'Reports ready' and not note else ('Home', 'Base stations', 'Live overlay'):
                app.navigate(tab)
                assert places(rows(render)) == first, (tab, status, note)
        assert not app.draw_failures


@pytest.fixture
def children(monkeypatch):
    """Child window name to (largest scroll, top, bottom)."""
    seen, end = {}, imgui.end_child

    def capture():
        name = imgui.internal.get_current_window().name.split('/')[-1].rsplit('_', 1)[0]
        top = imgui.get_window_pos().y
        seen[name] = imgui.get_scroll_max_y(), top, top + imgui.get_window_height()
        end()
    monkeypatch.setattr(imgui, 'end_child', capture)
    return seen


@pytest.mark.parametrize('size, scale', SIZES)
def test_jobs_errors_and_banners_leave_the_sidebar_alone(app, rows, children, monkeypatch, size, scale):
    with frames(app, size, scale, details=False) as render:
        first = places(rows(render))

        def check(state):
            for tab in ('Home', 'Base stations'):
                app.navigate(tab)
                assert places(rows(render)) == first, (state, tab)
                assert children['beside-sidebar'][0] == 0, (state, tab)  # no second scrollbar beside the page

        check('ready')
        app.status, app.error = 'Could not read the recording.', True
        check('error')
        app.error = False
        app.previous_failure = 'The previous recording could not be opened. Check the file and try again.'
        check('previous failure')
        app.room_check = 'Check the room map before the next recording starts.'
        drawn, button = [], imgui.button
        with monkeypatch.context() as patch:
            patch.setattr(imgui, 'button', lambda label, *args: drawn.append(label) or button(label, *args))
            check('room check')
        assert 'Start next recording' in drawn
        app.room_check = app.previous_failure = ''
        monkeypatch.setattr(main.App, 'busy', True)
        app.status = 'Replaying recording'
        check('busy')
        assert not app.draw_failures


def test_advanced_pages_keep_the_footer_and_show_their_row(app, rows, children):
    app.advanced = True
    with frames(app, (820, 500), 1, details=False) as render:
        first = places(rows(render))
        for tab in (*home.ADVANCED, 'Home', *reversed(home.ADVANCED), 'Home'):
            app.navigate(tab)
            app.wake.take()
            before = rows(render, 1)
            found = rows(render)
            _, top, bottom = children['sidebar-rows']
            row = before[home.title(tab)]
            if row[1] < top or row[3] > bottom:
                # The scroll needs one more frame, so this one must ask for it.
                app.navigate('Home' if tab != 'Home' else home.ADVANCED[-1])
                rows(render)
                app.navigate(tab)
                app.wake.take()
                rows(render, 1)
                assert app.wake.take(), tab
                found = rows(render)
            assert top <= found[home.title(tab)][1] and found[home.title(tab)][3] <= bottom, tab
            assert (found[home.HELP], found['About']) == (first[home.HELP], first['About']), tab


def test_arrow_keys_reach_help_and_about(app, rows, monkeypatch):
    focused, row = [], theme._row

    def capture(*args):
        if imgui.is_item_focused():
            focused.append(round(imgui.get_item_rect_min().y, 1))
        row(*args)

    monkeypatch.setattr(theme, '_row', capture)
    with frames(app, details=False) as render:
        io = imgui.get_io()
        io.config_flags |= imgui.ConfigFlags_.nav_enable_keyboard
        names = {place[1]: name for name, place in places(rows(render)).items()}
        sidebar = [window for window in imgui.get_current_context().windows if '/sidebar' in window.name][-1]
        imgui.internal.focus_window(sidebar)
        render()
        order = []
        for _ in range(14):
            for down in (True, False):
                io.add_key_event(imgui.Key.down_arrow, down)
                focused.clear()
                render()
            if focused and focused[-1:] != order[-1:]:
                order.append(focused[-1])
        assert [names[y] for y in order][-3:] == ['ADVANCED', home.HELP, 'About']


@pytest.mark.parametrize('size, scale', SIZES)
def test_opening_advanced_only_adds_rows(app, rows, size, scale):
    with frames(app, size, scale, details=False) as render:
        closed = places(rows(render))
        press(render, '>  ADVANCED')
        found = places(rows(render))
        assert list(found) == [*NAMES, 'ADVANCED', *MORE, home.HELP, 'About']
        # A short window scrolls the list as one piece. The footer and every width and height stay the same.
        shift = found['Home'][1] - closed['Home'][1]
        assert shift == 0 if size in ((1200, 735), (1920, 1080)) else shift < 0
        for name, (left, top, right, bottom) in closed.items():
            move = 0 if name in (home.HELP, 'About') else shift
            assert found[name] == pytest.approx((left, top + move, right, bottom + move), abs=.2), name
        assert len({round(right - left) for left, _, right, _ in found.values()}) == 1
        assert len({round(bottom - top) for _, top, _, bottom in found.values()}) == 1


@pytest.mark.parametrize('size, scale', SIZES)
def test_highlight_matches_the_page_title(app, rows, size, scale):
    with frames(app, size, scale, details=False) as render:
        for tab in panels.TABS:
            app.advanced = False
            app.navigate(tab)
            found = rows(render)
            assert found[None] == [home.title(tab)], tab
            # The current row is on screen, above the pinned footer.
            assert found[found[None][0]][3] <= found[home.HELP][1] or tab == home.HELP
            if tab in home.ADVANCED:
                press(render, 'v  ADVANCED')
                assert rows(render)[None] == ['ADVANCED']


def test_narrow_window_lists_the_same_pages(app, monkeypatch):
    shown = []
    combo = imgui.combo

    def capture(label, current, items, *args):
        if label == '##Page':
            shown.append((items[current], list(items)))
        return combo(label, current, items, *args)

    monkeypatch.setattr(imgui, 'combo', capture)
    with frames(app, (820, 900), 2, details=False) as render:
        for tab in panels.TABS:
            app.navigate(tab)
            render()
            assert shown[-1] == (home.title(tab), [*NAMES, *MORE, home.HELP]), tab
