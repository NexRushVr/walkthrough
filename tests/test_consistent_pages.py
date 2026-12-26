"""One thing has one name, one colour and one place on every page of the app and the saved report."""

from dataclasses import replace
import json
from pathlib import Path
import re
import zipfile

import pytest

pytest.importorskip('imgui_bundle')
from imgui_bundle import imgui

from test_app_safety import frames, press
from test_cli import run_cli
from walkthrough import anonymize, findings, loss_map, report, station_check as sc
from walkthrough.app import finding, home, main, panels, theme, tips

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


@pytest.mark.parametrize('check', [
    sc.Check((sc.Station('9', sc.UNKNOWN),), sc.DISAGREE),
    sc.Check((sc.Station('9', sc.SAME, .2, .1), sc.Station('4', sc.SAME, .1, .1)))])
def test_the_room_card_says_what_the_station_check_found(app, check):
    """The status line goes with the next message. Then the card was as if nobody had asked."""
    before = finding._room(app)
    app.station_check = check
    after = finding._room(app)
    assert after.headline == before.headline and not any(text == check.summary for _, text in before.notes)
    assert after.notes == ((theme.WARN if check.problem else finding.SOFT, check.summary), *before.notes)


def test_the_second_finding_comes_after_what_belongs_to_the_headline(app):
    """"Its position moved away" was about the tracker of the headline, and stood below a sentence about another one."""
    card = app.data.cards['Tracking']
    second = 'The replay never found a position for Tracker 4, but it did track while you recorded.'
    app.data.cards['Tracking'] = replace(card, also=second)
    lines = finding._overview(app).lines
    assert lines.index(card.meaning) < lines.index(second) and lines[-1] == second


# ---- names ---------------------------------------------------------------------------------------------------

def test_station_names():
    for name, shown in (('Base ch 9', 'Base station 9'), ('Base ch 2a', 'Base station 2a'), ('Base K', 'Base station K'),
                        ('Base 3', 'Base station M'),  # the third station of the list, in a copy of an older version
                        ('LHB-ABCDEF01', 'LHB-ABCDEF01'), ('Database ch 9', 'Database ch 9'),
                        ('Base ch 1 accounts for 2. Base ch 13 too.', 'Base station 1 accounts for 2. Base station 13 too.')):
        assert report.station_name(name) == shown
    assert sc.Station('9', sc.SAME).text() == 'Base station 9: where the map says'
    assert sc.Station('', sc.UNKNOWN).text() == 'Base station with an unknown channel: could not tell'


def test_a_station_without_a_channel_is_not_called_by_a_number_it_does_not_have():
    # With hidden IDs "Base L" is the second station without a known channel: no number, and none of A, b and c, which are
    # the channels of 1.0 stations. "Base ch 2" is channel 2: another station.
    # Copies of older versions hold "Base 2" for it.
    for stored in ('Base L', 'Base 2'):
        loss = dict(trigger=dict(base=stored, contradicting=stored, primary='Base ch 2'), reacquired_base='Base ch 2')
        assert findings.recovery_text(loss, True) == (
            ' The driver announced a restart on base station L, the contradicting base, after it disagreed with base station 2. '
            'Tracking returned using base station 2.')
        assert findings.recovery_text(dict(reacquired_base=stored), True) == ' Tracking returned using base station L.'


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


SERIAL = 'LHB-000000{:02X}'


@pytest.fixture
def private(tmp_path, result, monkeypatch):
    """The demo as a report with IDs shown stores it: serial numbers, and one saved station that was never seen."""
    checked = panels.validated_reports

    def with_serials(*args, **kwargs):
        reports, extras = json.loads(re.sub(r'Base ch (\d+)', lambda found: SERIAL.format(int(found[1])),
                                            json.dumps(checked(*args, **kwargs))))
        bases, pair = reports[2]['bases'], reports[3]['pairs'][0]
        bases[SERIAL.format(99)] = dict(bases[SERIAL.format(1)], channel=0, active_s=0., devices=[], blockers=[])
        pair['base'] = SERIAL.format(pair['channel'])
        clip = extras['timeline']['clips'][0]
        clip['evidence'].append(dict(kind='rejection', device='Tracker 11', base=SERIAL.format(4), frames=30, severity=200.,
                                     start_s=clip['start_s'], end_s=clip['start_s'] + 1))
        reports[4]['replay']['rejections'] = dict(raw=1, parsed=1, counts_match=True, bases={SERIAL.format(9): 1}, groups=[
            dict(device='Tracker 11', base=SERIAL.format(9), reason='unknown', count=1, runs=[dict(t=10., frames=30)])])
        return reports, extras

    monkeypatch.setattr(panels, 'validated_reports', with_serials)
    app = main.App(tmp_path, tmp_path)
    app.load(replace(result))
    assert app.data and not app.error, app.status
    return app


def test_every_page_of_the_app_names_a_station_by_its_channel(private, drawn, monkeypatch):
    tables, table = {}, theme.table
    monkeypatch.setattr(theme, 'table', lambda name, columns, rows, *args: (
        tables.update({name: (columns, rows)}), table(name, columns, rows, *args))[1])
    monkeypatch.setattr(imgui, 'collapsing_header', lambda label, _draw=imgui.collapsing_header: (_draw(label), True)[1])
    seen = {}
    with frames(private) as render:
        for tab in ('Overview', 'Timeline', 'Base stations', 'Base station details', 'Laser timing', 'Driver events'):
            private.navigate(tab)
            render()
            drawn.clear()
            render()
            seen[tab] = [text for text in drawn if 'LHB-' in text or re.search(r'[Bb]ase station \d', text)]
            assert not private.draw_failures
    assert set(tables['stations'][1][0]) >= {'Base station 1', SERIAL.format(1)}
    assert 'Serial number' in tables['stations'][0]
    unknown, serials = SERIAL.format(99), {SERIAL.format(n) for n in (1, 4, 9, 13, 99)}
    for tab, texts in seen.items():
        assert any('ase station ' in text for text in texts), tab
        # Serial numbers stand in one table only. A station without a known channel has no other name.
        shown = {text for text in texts if 'LHB-' in text and not text.startswith(unknown)}
        assert shown == (serials - {unknown} if tab.startswith('Base station') else set()), tab
    assert any('Base station 9 accounts for 1 of 1 rejected-light runs.' in text for text in seen['Driver events'])
    assert any('Tracking returned using base station ' in text for text in seen['Driver events'])
    assert any('30 frames, Base station 4' in text for text in seen['Timeline'])


def test_saved_pages_of_a_private_report_name_the_station_by_its_channel(run_cli, tmp_path):
    from fixtures.make_synthetic import STATION
    from test_diagnostics import DEVICE, TRIGGER, rejection

    run, recording, _ = run_cli
    room = json.loads(recording.with_name('roommap.json').read_bytes())
    room['rooms'][0]['bases'][0]['origin'] = True
    archive = tmp_path / 'session.zip'
    with zipfile.ZipFile(archive, 'w') as z:
        z.write(recording, 'recording/' + recording.name)
        z.writestr('config/roommap.json', json.dumps(room))
        z.writestr('info.txt', f'{STATION} channel 1 2.0: seen, 0.0 mm, 1 keyframes')
        z.writestr('logs/openhouse.txt', '2025-01-04 04:00:00.000 [INFO] ' + rejection())
    pages = {}
    for name, options in (('private', ()), ('shared', ('--anonymize',))):
        assert run(tmp_path / name, *options, source=archive) == 0
        for page in (tmp_path / name).glob('*.html'):
            text = re.sub(r'<script\b.*?</script>|<style\b.*?</style>', '', page.read_text(encoding='utf-8'), flags=re.S)
            pages[name, page.stem] = re.sub(r'<[^>]+>', ' ', text)
    for stem in ('index', 'driver_log', 'occlusion_map', 'role_map'):
        private, shared = pages['private', stem], pages['shared', stem]
        assert 'Base station 1' in private and 'Base station 1' in shared, stem
        # The serial number stands once beside the name, where that page lists the stations.
        assert private.count(STATION) == (stem in ('driver_log', 'occlusion_map')), stem
        assert STATION[-4:] not in private.replace(STATION, '') and STATION[-4:] not in shared, stem


def test_two_stations_on_one_channel_keep_apart():
    bases = {SERIAL.format(n): dict(channel=channel) for n, channel in ((7, 2), (8, 2), (9, 0), (10, 5), (11, None))}
    names = report.mapped_names(bases)
    assert list(names.values()) == ['Base station 2a', 'Base station 2b', SERIAL.format(9), 'Base station 5', SERIAL.format(11)]
    # A shared copy says the same, and a letter where the channel is not known.
    labels = report.base_labels(bases, [row['channel'] for row in bases.values()])
    shared = report.mapped_names({labels[key]: row for key, row in bases.items()})
    assert list(shared.values()) == ['Base station 2a', 'Base station 2b', 'Base station K', 'Base station 5', 'Base station L']
    assert report.mapped_names(None) == report.mapped_names([]) == {} and report.mapped_names({'X': 3}) == {'X': 'X'}


def test_the_laser_timing_row_names_the_station_as_the_laser_timing_page_does(result):
    """The room map can lack a station, and a replay of a few seconds names no channel. The light itself still does."""
    from walkthrough import light_planes

    body, radio, optical, planes, driver = panels.validated_reports(result.out)[0]
    del planes['pairs'][1:]
    planes['pairs'][0].update(base=SERIAL.format(77), channel=11)
    page = light_planes.render(planes)
    assert f'Base station 11 ({SERIAL.format(77)})' in page
    known = next(iter(optical['bases'].values()))
    for bases in ({}, {SERIAL.format(77): dict(known, channel=0)}):
        rows = findings.summarize(body, radio, dict(optical, bases=dict(optical['bases'], **bases)), planes, driver, plain=True)
        said, = [row.observation for row, *_ in rows if 'aser timing' in row.source]
        assert 'Base station 11 ' in said and 'LHB-' not in said
    # A channel that the room map knows stays, and so does the letter of a copy with hidden IDs.
    assert report.mapped_names({SERIAL.format(7): dict(channel=2), 'Base K': dict(channel=0)}, [
        dict(base=SERIAL.format(7), channel=3), dict(base='Base K', channel=11), dict(base=None, channel=4)]) == {
            SERIAL.format(7): 'Base station 2', 'Base K': 'Base station K'}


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
