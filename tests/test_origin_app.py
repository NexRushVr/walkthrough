"""The Room origin section on the Room map page, drawn offscreen."""
from dataclasses import replace
import json

import pytest

pytest.importorskip('imgui_bundle')

from fixtures.make_synthetic import replay_inputs
from test_app_safety import frames
from test_origin import A, B, C, NEW, OLD, START, USING, WAITING, base, info, names, room, story, two_rooms, zip_with_logs
from test_sidebar import places, rows as sidebar_rows  # noqa: F401  (a fixture)
from walkthrough import cli, glossary, room_origin
from walkthrough.app import finding, theme, tips
from walkthrough.app.demo import make_result
from walkthrough.app.main import App

NOT_SEEN = 'The origin base station of this room (LHB-ABCDEF01) was not seen in this recording.'


@pytest.fixture
def scratch(tmp_path, monkeypatch):
    folder = tmp_path / 'temp'
    folder.mkdir()
    for name in ('TEMP', 'TMP', 'TMPDIR'):
        monkeypatch.setenv(name, str(folder))
    monkeypatch.setenv('APPDATA', str(tmp_path / 'unused-roaming'))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'unused-local'))
    return folder


@pytest.fixture
def shown(monkeypatch):
    """Every text the page draws, and every table as name -> (columns, rows)."""
    texts, tables = [], {}
    for name in ('text', 'colored'):
        draw = getattr(tips, name)
        monkeypatch.setattr(tips, name, lambda *a, _draw=draw, **k: (texts.append(a[-1]), _draw(*a, **k))[1])
    table = theme.table

    def record(name, columns, rows, *args):
        rows = list(rows)
        tables[name] = columns, rows
        return table(name, columns, rows, *args)

    monkeypatch.setattr(theme, 'table', record)
    header = tips.header
    monkeypatch.setattr(tips, 'header', lambda label: (header(label), True)[1])  # every section open
    return texts, tables


def opened(tmp_path, scratch, source, tool, **options):
    app = App(tmp_path / 'reports', scratch)
    app._keep_tool_current = lambda: None
    app.lhtool = tool
    app.load(cli.run_all(source, tmp_path / 'report', lhtool=tool, scratch_dir=scratch, **options))
    assert app.data and not app.error, app.status
    return app


def test_room_map_page_says_that_the_origin_was_not_seen(tmp_path, scratch, shown):
    texts, tables = shown
    recording, tool = replay_inputs(tmp_path / 'source')
    zip_with_logs(recording, tmp_path / 'session.zip', origin_seen=False)
    app = opened(tmp_path, scratch, tmp_path / 'session.zip', tool)
    app.navigate('Base stations')
    with frames(app) as render:
        render()
        assert not app.draw_failures
        columns, rows = tables['origin']
        assert columns == ('Room origin', 'In this recording')
        assert dict(rows) == {'Origin station': 'LHB-ABCDEF01', 'Seen in this recording': 'No',
                              'Room in the replay': 'A saved room, copied from SteamVR',
                              'Room in your session': 'A saved room, loaded',
                              'Room settled in your session': 'Never in this session',
                              'Saved rooms': '2 in the room map, 1 of them with base stations of this recording'}
        assert NOT_SEEN in texts
        assert all(f'{number}. {step}' in texts for number, step in enumerate(room_origin.ABSENT_STEPS, 1))
        assert room_origin.EXPLANATION in texts
        assert texts.index(NOT_SEEN) < next(i for i, text in enumerate(texts)
                                             if text.startswith('This check needs three base stations'))
        columns, rows = tables['stations']
        assert columns[:4] == ('Base station', 'Role', 'Station channel', 'Serial number')
        assert [row[:4] for row in rows] == [('Base station 1', '', 1, 'LHB-12345678'), ('LHB-ABCDEF01', 'Origin', '-', '')]
        app.navigate('Overview')
        texts.clear()
        render()
        assert ('Room origin', 'LHB-ABCDEF01, not seen in this recording') in tables['session'][1]
        assert NOT_SEEN in texts                                       # with the other notices of the report
    with frames(app, details=False) as render:                          # the card alone names it too
        app.navigate('Base stations')
        app.expanded.clear()
        texts.clear()
        render()
        assert NOT_SEEN in texts and room_origin.EXPLANATION not in texts
        assert not app.draw_failures


@pytest.mark.parametrize('hidden', [False, True])
def test_room_map_page_names_the_origin_by_its_channel(tmp_path, scratch, shown, hidden):
    texts, tables = shown
    recording, tool = replay_inputs(tmp_path / 'source')
    stations = dict(rooms=[room(OLD, base(A, origin=True), base(B, 1), source='lh')])
    recording.with_name('roommap.json').write_text(json.dumps(stations), encoding='utf-8')
    tool.write_text(tool.read_text(encoding='utf-8')
                    + f"print(json.dumps({{'event': 'Using room {OLD} (base 12345678)', 't': 100., 'serial': ''}}))\n",
                    encoding='utf-8')
    app = opened(tmp_path, scratch, recording, tool, anonymize=hidden)
    app.navigate('Base stations')
    with frames(app) as render:
        render()
        assert not app.draw_failures
        found = dict(tables['origin'][1])
        assert found['Origin station'] == 'Base station 1' and found['Seen in this recording'] == 'Yes'
        assert found['Room in the replay'] == 'A saved room, learned by openhouse'
        assert found['Room in your session'] == "Can't tell"
        columns, rows = tables['stations']
        # The same names with IDs shown and hidden. The serial numbers stand once, in a column of their own.
        assert [row[:3] for row in rows] == [
            ('Base station 1', 'Origin', 1), ('Base station K' if hidden else 'LHB-ABCDEF01', '', '-')]
        assert ('Serial number' in columns) == (not hidden)
        assert hidden or [row[3] for row in rows] == ['LHB-12345678', '']
        assert not any('was not seen' in text for text in texts)
        assert finding._origin_notes(app.data) == ()
        app.navigate('Overview')
        render()
        assert ('Room origin', 'Base station 1') in tables['session'][1]


@pytest.fixture(scope='module')
def demo(tmp_path_factory):
    return make_result(tmp_path_factory.mktemp('demo'))


def test_a_report_without_origin_facts_still_opens(tmp_path, demo, shown):
    texts, tables = shown
    app = App(tmp_path, tmp_path)
    app.load(replace(demo))
    assert app.data.origin is None
    app.navigate('Base stations')
    with frames(app) as render:
        render()
        assert room_origin.NO_ROOM_MAP in texts and 'origin' not in tables
        assert all(row[1] == '' for row in tables['stations'][1])
        object.__setattr__(app.result, 'synthetic', False)             # a report from before this section
        texts.clear()
        render()
        assert room_origin.OLD_REPORT in texts
        app.navigate('Overview')
        render()
        assert not any(row[0] == 'Room origin' for row in tables['session'][1])
        assert not app.draw_failures


@pytest.mark.parametrize('size, scale', [((1200, 735), 1), ((820, 500), 1), ((1920, 1080), 1.5)])
def test_the_side_bar_does_not_move_for_an_origin_warning(tmp_path, demo, sidebar_rows, size, scale):
    app = App(tmp_path, tmp_path)
    app.load(replace(demo))
    app.navigate('Base stations')
    facts = room_origin.facts(two_rooms(), names(B, C), story(USING), story(START, USING, WAITING),
                              info(OLD, B, C, absent=[A], settled=False))
    assert len(finding._origin_notes(replace(app.data, origin=facts))) == 2
    for details in (False, True):
        with frames(app, size, scale, details=details) as render:
            app.data.origin = None
            before = places(sidebar_rows(render))
            app.data.origin = facts
            assert places(sidebar_rows(render)) == before and before
            assert not app.draw_failures


def test_glossary_explains_the_origin():
    assert 'base station' in glossary.DEFINITIONS['Room origin'] and '0.0 mm and 1 keyframe' in glossary.DEFINITIONS['Room origin']
    for label in ('Origin', 'Origin station', 'Room origin', 'What is the origin?', 'Origin base station'):
        assert glossary.terms(label) == ('Room origin',), label
    assert 'Saved room' in glossary.terms('Saved rooms') and 'several saved rooms' in glossary.DEFINITIONS['Room map']
    assert not glossary.terms('Choose the original room map') or 'Room origin' not in glossary.terms(
        'Choose the original room map')
    assert NEW not in room_origin.EXPLANATION and 'not a setting' in room_origin.EXPLANATION
