"""One thing has one name, one colour and one place on every page of the app and the saved report."""

from dataclasses import replace
import json
from pathlib import Path
import re

import pytest

pytest.importorskip('imgui_bundle')
from imgui_bundle import imgui

from test_app_safety import frames, press
from walkthrough import anonymize, findings, loss_map, report, station_check as sc
from walkthrough.app import home, main, panels, theme, tips

SCALES = (1, 1.5, 2)


@pytest.fixture(scope='module')
def result(tmp_path_factory, demo_copy):
    return demo_copy(tmp_path_factory.mktemp('demo') / 'synthetic-report')


@pytest.fixture
def app(tmp_path, result):
    app = main.App(tmp_path, tmp_path)
    app.load(replace(result))
    return app


@pytest.fixture
def drawn(monkeypatch):
    """Where every text and control was drawn: its label to (left, line). The line of a text is what its letters
    stand on, that of a control is its top."""
    seen = {}

    def trace(name, index):
        draw = getattr(imgui, name)

        def record(*args, **kwargs):
            done = draw(*args, **kwargs)
            low = imgui.get_item_rect_min()
            seen[args[index]] = low.x, low.y + (imgui.get_font().ascent if name.startswith('text') else 0)
            return done
        monkeypatch.setattr(imgui, name, record)

    for name in ('text_wrapped', 'text_unformatted', 'button', 'combo', 'separator_text'):
        trace(name, 0)
    trace('text_colored', 1)
    return seen


# ---- places --------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('long_names', [False, True])
@pytest.mark.parametrize('scale', SCALES)
def test_before_and_after_line_up(app, drawn, monkeypatch, scale, long_names):
    from walkthrough.app.sessions import Sessions

    panel = app.sessions = Sessions(app.reports / 'catalog')
    panel.links = ['one', 'two']
    panel.link_labels = ['#1   first evening', '#2   second evening']
    # A name too long for its list is written below the list instead.
    name = 'Right foot (confirmed) / Tracker 11' + ' with a very long name' * 5 * long_names
    panel.device_labels = {link: (['Tracker 11'], [name]) for link in panel.links}
    panel.reports, panel.trackers = [0, 1], [0, 0]
    monkeypatch.setattr(panel, '_placement', lambda folder, device: 'Right foot in ' + folder)
    monkeypatch.setitem(panels.TABS, 'Sessions', panel.comparison)
    app.navigate('Sessions')
    with frames(app, (1200 * scale, 900 * scale), scale) as render:
        render()
        drawn.clear()
        render()
    assert not app.draw_failures
    pairs = [('Before', 'After'), ('Report A', 'Report B'), ('Tracker A', 'Tracker B')]
    pairs += [('Right foot in one', 'Right foot in two')] * long_names
    for left, right in pairs:
        assert drawn[left][0] < drawn[right][0] and drawn[left][1] == drawn[right][1], (left, right)


@pytest.mark.parametrize('scale', SCALES)
def test_demo_tag_stands_on_the_line_of_the_title(app, drawn, scale):
    with frames(app, (1200 * scale, 735 * scale), scale, details=False) as render:
        for tab in ('Body', 'Overview', 'Export/Share'):
            for app.expanded in (set(), set(panels.TABS)):
                app.navigate(tab)
                render()
                drawn.clear()
                render()
                assert not app.draw_failures
                assert drawn['Demo recording'][1] == pytest.approx(drawn[home.title(tab)][1], abs=1), tab


def test_overview_tag_without_a_card(app, drawn, monkeypatch):
    from walkthrough.app import finding

    monkeypatch.setattr(finding, 'find', lambda app: None)  # as in a small window
    with frames(app) as render:
        app.navigate('Overview')
        render()
        for synthetic, tag in ((True, 'Demo recording'), (False, app.data.body['recording'] + '   /   Replay')):
            object.__setattr__(app.result, 'synthetic', synthetic)
            drawn.clear()
            render()
            assert not app.draw_failures
            assert drawn[tag][1] == pytest.approx(drawn['Overview'][1], abs=1)


def test_demo_tag_stays_away_from_help(app, drawn):
    with frames(app) as render:
        app.navigate(home.HELP)
        render()
        drawn.clear()
        render()
        assert home.HELP in drawn and 'Demo recording' not in drawn
        app.navigate('Body')
        drawn.clear()
        render()
        assert 'Demo recording' in drawn


def _axis_labels(svg):
    """(x, text, drawn to the left of x) for each label beside the axis, and where the axis is."""
    axis = float(re.search(r'<path d="M(\d+),105 h', svg)[1])
    labels = [(float(x), text, 'text-anchor="end"' in rest)
              for x, y, rest, text in re.findall(r'<text x="([\d.]+)" y="(\d+)"([^>]*)>([^<]*)</text>', svg) if int(y) < 115]
    return axis, labels


@pytest.mark.parametrize('chart', [
    lambda: loss_map.timeline_svg([(0, 956, 44), (1, 1000, 1)]),
    lambda: loss_map.timeline_svg([(0, 10**6, 13)]),
    lambda: loss_map.timeline_svg([(0, 0, 5)]),
    lambda: loss_map.radio_timeline([_radio(-59.25, -71.5)], 60, rssi=True),
    lambda: loss_map.radio_timeline([_radio(-100, -100.5)], 60, rssi=True),
    lambda: loss_map.radio_timeline([_radio(-59, -71)], 60),
])
def test_chart_values_keep_clear_of_their_chart(chart):
    svg = chart()
    axis, labels = _axis_labels(svg)
    assert labels
    for x, text, left in labels:
        assert left and x <= axis - 6, text
        assert x - 7.2 * len(text) >= 0, text  # the widest letters of this 12 px font are the digits, about 7 px


def _radio(*rssi):
    return dict(start_s=0, end_s=30, loss_pct=12.34, rssi_dbm=rssi, receiver_slot='Receiver A/1')


def test_nothing_shines_through_a_dialog():
    context = imgui.create_context()
    try:
        theme.apply(1)
        assert imgui.get_style().color_(imgui.Col_.popup_bg).w == 1
    finally:
        imgui.destroy_context(context)


# ---- colours -------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('check, color', [
    (sc.Check((sc.Station('9', sc.MOVED, 6., 3.), sc.Station('4', sc.SAME, .1, .1))), theme.WARN),
    (sc.Check((sc.Station('9', sc.UNKNOWN),), sc.DISAGREE), theme.WARN),
    (sc.Check((sc.Station('9', sc.SAME, .2, .1), sc.Station('4', sc.SAME, .1, .1))), theme.GOOD)])
def test_status_line_of_the_station_check(app, monkeypatch, check, color):
    colors = {}
    draw = imgui.text_colored
    monkeypatch.setattr(imgui, 'text_colored', lambda ink, text: colors.update({text: ink}) or draw(ink, text))
    app.events.put(('stations', check))
    app.worker = type('Done', (), dict(join=lambda self, timeout: None, is_alive=lambda self: False))()
    with frames(app) as render:
        render()
        colors.clear()
        render()
        assert app.tab == 'Base stations' and not app.draw_failures
        line, = [text for text in colors if check.summary.startswith(text)]
        assert colors[line] == color
        # A later message is not about the stations.
        app.status = 'Storage checked'
        render()
        assert colors['Storage checked'] == theme.GOOD


# ---- names ---------------------------------------------------------------------------------------------------

def test_station_names():
    for name, shown in (('Base ch 9', 'Base station 9'), ('Base ch 2a', 'Base station 2a'), ('Base 3', 'Base 3'),
                        ('LHB-ABCDEF01', 'LHB-ABCDEF01'), ('Database ch 9', 'Database ch 9'),
                        ('Base ch 1 accounts for 2. Base ch 13 too.', 'Base station 1 accounts for 2. Base station 13 too.')):
        assert report.station_name(name) == shown
    assert sc.Station('9', sc.SAME).text() == 'Base station 9: where the map says'
    assert sc.Station('', sc.UNKNOWN).text() == 'Base station with an unknown channel: could not tell'


def test_a_station_without_a_channel_is_not_called_by_a_number_it_does_not_have():
    # With hidden IDs "Base 2" is only the second station of the list. "Base ch 2" is channel 2: another station.
    loss = dict(trigger=dict(base='Base 2', contradicting='Base 2', primary='Base ch 2'), reacquired_base='Base ch 2')
    assert findings.recovery_text(loss, True) == (
        ' The driver announced a restart on Base 2, the contradicting base, after it disagreed with base station 2. '
        'Tracking returned using base station 2.')
    assert findings.recovery_text(dict(reacquired_base='Base 2'), True) == ' Tracking returned using Base 2.'


OLD_NAMES = re.compile(r'\bBase ch \d|[Ss]tation on channel|\bchannel 1\b|\bLaser planes\b')


def test_saved_pages_use_one_name(result):
    pages = list(result.out.glob('*.html'))
    assert len(pages) >= 9
    named = 0
    for page in pages:
        text = page.read_text(encoding='utf-8')
        visible = re.sub(r'<script\b.*?</script>|<style\b.*?</style>', '', text, flags=re.S)
        assert not OLD_NAMES.search(visible), (page.name, OLD_NAMES.search(visible))
        named += 'Base station 1' in visible
    assert named >= 6
    # The data keeps its labels: other programs read them.
    assert 'Base ch 1' in json.loads((result.out / 'occlusion_map.json').read_bytes())['bases']
    assert 'Base ch 1' in json.loads((result.out / 'loss_map.json').read_bytes())['stations']
    room = (result.out / 'room3d.html').read_text(encoding='utf-8')
    assert 'Base station ${' in room and '`Ch ${' not in room


def test_guides_use_one_name():
    root = Path(__file__).parents[1]
    guides = [root / 'README.md', *(path for path in (root / 'docs').glob('*.md') if path.name != 'whats-new.md')]
    assert len(guides) > 5
    old = re.compile(r'\bBase ch \d|[Ss]tation on channel|\bLaser planes\b|\b[Ss]isters?\b')
    assert not [(path.name, name) for path in guides for name in old.findall(path.read_text(encoding='utf-8'))]


def test_station_names_stay_inside_the_map():
    # The room is wide here, so the last label would run out of the picture on the right.
    svg = report.map_svg([], [(-4., 0., 'Base ch 1'), (4., 1., 'Base ch 13')], ['x', 'y'])
    width = float(re.search(r'viewBox="0 0 ([\d.]+)', svg)[1])
    labels = re.findall(r'<text class="base-label" x="([\d.]+)"([^>]*)>([^<]*)<', svg)
    assert [text for _, _, text in labels] == ['Base station 1', 'Base station 13']
    for x, rest, text in labels:
        size = 7.2 * len(text)
        left = float(x) - (size if 'end' in rest else 0)
        assert 0 <= left and left + size <= width, text


def test_app_pages_use_one_name(app, drawn, monkeypatch):
    app.station_check = sc.Check((sc.Station('9', sc.MOVED, 6., 3.), sc.Station('4', sc.SAME, .1, .1)))
    monkeypatch.setattr(tips, 'header', lambda label: True)
    named = set()
    with frames(app, (1200, 5000)) as render:
        for tab in panels.TABS:
            app.navigate(tab)
            render()
            drawn.clear()
            render()
            assert not app.draw_failures, tab
            for text in drawn:
                assert not OLD_NAMES.search(text), (tab, text)
                if re.search(r'\bBase station \d', text):
                    named.add(tab)
    assert {'Base stations', 'Base station details', 'Laser timing', 'Driver events'} <= named


# ---- words ---------------------------------------------------------------------------------------------------

def test_demo_row_says_what_to_compare(app):
    row, = [row for row, *_ in app.data.summary if 'left foot' in row.observation]
    assert row.observation.startswith('Demo example. Tracking stopped and returned after 4 seconds.')
    assert 'The driver announced a restart on base station 1. Tracking returned using base station 1.' in row.observation
    assert row.observation.endswith(
        'The left foot (Tracker 10) was tracked the whole time. Compare both feet on Laser timing.')


def test_about_says_who_made_it(app, drawn):
    with frames(app) as render:
        render()
        press(render, 'About')
        render()
    assert not app.draw_failures
    assert 'Made for openhouse. Not an official openhouse project.' in drawn
    assert not [text for text in drawn if 'affiliated' in text]


def test_reports_with_hidden_ids_keep_their_labels(result, tmp_path):
    """Hiding a report twice changes nothing, so the data labels must stay what they were."""
    import shutil

    copy = tmp_path / 'copy'
    shutil.copytree(result.out, copy)
    anonymize.apply(copy, {}, shared_recording='Shared session')
    for page in ('occlusion_map', 'light_planes', 'driver_log', 'loss_map', 'role_map'):
        visible = (copy / f'{page}.html').read_text(encoding='utf-8')
        assert 'Base station 1' in visible and not OLD_NAMES.search(visible), page
