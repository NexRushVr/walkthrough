"""Exercise desktop investigation routes and the matching self-contained reports."""

from datetime import datetime
from html import escape
import json
from pathlib import Path
import re
import shutil
import subprocess
from unittest.mock import Mock

import pytest

from walkthrough import (body_roles, glossary, loss_map, occlusion_map, radio_history,
                         radio_page, role_map, timeline_page, verdicts)


@pytest.fixture(scope='module')
def example(tmp_path_factory, demo_copy):
    return demo_copy(tmp_path_factory.mktemp('investigation') / 'reports')


def test_section_definitions_and_ui_aliases():
    assert len(glossary.GROUPS) == 5 and len(glossary.DEFINITIONS) >= 137
    for label, key in glossary.ALIASES.items():
        assert glossary.DEFINITIONS[key].strip()
        assert key in glossary.terms(label)
        assert glossary.DEFINITIONS[key] in glossary.tooltip(label)
    for phrase in ('Placement confidence', 'Laser passes detected', 'Failed radio exchanges',
                   'Missing motion samples (%)', 'Fitted surfaces', 'Replay speed', 'Home channels',
                   'Gyro RMS', 'P95 position spread', 'Position age', 'Timing interruptions',
                   'Per-channel loss', 'OBS Browser source', 'FOV', 'MHz', 'Doorman', 'Preflight'):
        assert glossary.tooltip(phrase), phrase
    assert glossary.terms('Gyro RMS') == ('Gyro RMS',)
    assert not glossary.terms('beginning of the running session')


def test_offline_help_and_two_direct_links(example):
    index = example.index.read_text(encoding='utf-8')
    page, words = index.split('<details id="glossary">')
    said = {term for term, copy in glossary.DEFINITIONS.items() if f'<dt>{escape(term)}</dt><dd>{escape(copy)}</dd>' in words}
    assert said == set(glossary.terms(re.sub(r'<style>.*?</style>|<[^>]*>', ' ', page, flags=re.S)))
    assert 'Tracking interruption' in said and 10 < len(said) < 60 and 'Doorman' not in said
    for page in example.out.glob('*.html'):
        html = page.read_text(encoding='utf-8')
        assert any(escape(copy) in html for copy in glossary.DEFINITIONS.values()), page.name
    assert '<abbr title=' in (example.out / 'room3d.html').read_text(encoding='utf-8')
    timeline = (example.out / 'timeline.html').read_text(encoding='utf-8')
    assert 'timeline.html#clip-1' in index and 'id="clip-1"' in timeline
    assert timeline.index('Suggested problem clips') < timeline.index('Motion by second')
    role = json.loads((example.out / 'role_map.json').read_bytes())
    spot = role['losses']['placed'][0]
    assert role_map.spot_id(role, spot['device'], spot['recording_s']) == 'spot-0'
    assert 'role_map.html#spot-0' in index
    html = (example.out / 'role_map.html').read_text(encoding='utf-8')
    assert 'id="spot-0"' in html and role_map.position_age(spot) + '</text>' in html
    assert sum(c[role_map.STARTS] for c in role['devices'][spot['device']]) == 1


def test_markup_preserves_data_and_code():
    data = '<script type="application/json">{"text":"<p>Tracker</p>"}</script>'
    code = '<code>walkthrough trim --pre-roll 3</code>'
    annotated = glossary.annotate(data + code + '<th>Gyro RMS</th>')
    assert annotated.startswith(data + code)
    assert '<abbr title=' in annotated and '>Gyro RMS</abbr>' in annotated


def test_all_conflicts_and_strongest_station_first():
    data = dict(devices={'A': dict(guess='left elbow'), 'B': dict(guess='left elbow'),
                         'C': dict(confirmed_role='waist'), 'D': dict(confirmed_role='waist')})
    labels, warnings = body_roles.placements(data)
    assert labels['A'].startswith('Possibly') and labels['C'].startswith('Confirmed')
    assert 'Possible duplicate' in warnings[0] and 'Conflicting assignments' in warnings[1]
    good = dict(channel=1, devices=[dict(adjusted_seen=180, adjusted_expected=200)],
                blockers=[], shadow_voxels=0)
    blocked = dict(good, channel=2, blockers=[dict(confidence='probable')])
    ranked = occlusion_map.ranked_stations(dict(bases={'A': good, 'B': blocked}))
    assert ranked[0][1:] == (1, 'Base station 2', 'Possible obstruction')


def test_measured_channels_only_and_missing_period():
    def event(hour, value):
        return dict(type='channels', dongle='A', time=datetime(2025, 1, 2, hour),
                    loss={'2404': value, '2409': None})

    names = {'A': 'Receiver A'}
    rows = [event(8, 0.), event(11, 10.)]
    assert 'too few' in radio_page.interpretations(rows, names)['Receiver A'][0]
    result = radio_page.interpretations(rows + [event(22, 20.)], names)['Receiver A']
    assert result[0].startswith('Evening')
    assert '5.00%' in result[1] and '20.00%' in result[2] and '3 switched-off' in result[3]


@pytest.mark.parametrize('size', [(820, 500), (1280, 860)])
def test_map_cells_start_below_the_axis_label(example, tmp_path, monkeypatch, size):
    pytest.importorskip('imgui_bundle')
    from test_app_safety import frames
    from walkthrough.app import tracker_map
    from walkthrough.app.main import App

    app = App(tmp_path, tmp_path)
    app.load(example)
    app.navigate('Body map')
    app.map_device, app.map_moment = 'Tracker 1', None
    draw = Mock()
    ui = tracker_map.imgui
    original = tracker_map._draw_grid
    bounds, heights = [], []

    def grid(*args):
        with monkeypatch.context() as patch:
            patch.setattr(ui, 'get_window_draw_list', lambda: draw)
            available = ui.get_content_region_avail().y
            original([[0, i, 1, 1, 0, 0] for i in range(3)], .1, .5, 1, None)
            corner, far = draw.add_rect_filled.call_args_list[0].args[:2]
            heights.append((far[1] - corner[1], available))
            label_bottom = draw.add_text.call_args.args[0][1] + ui.get_text_line_height()
            bounds.append((label_bottom, draw.add_rect_filled.call_args_list[-3].args[0][1]))

    monkeypatch.setattr(tracker_map, '_draw_grid', grid)
    with frames(app, size) as render:
        render()
    assert not app.draw_failures and bounds
    assert all(bottom < first for bottom, first in bounds), bounds
    assert all(height <= remaining for height, remaining in heights if remaining >= 180), heights


def test_demo_overview_to_moment_and_pin_in_two_clicks(example, tmp_path, monkeypatch):
    pytest.importorskip('imgui_bundle')
    from test_app_safety import frames, press
    from walkthrough.app import panels, tracker_map
    from walkthrough.app.main import App

    app = App(tmp_path, tmp_path)
    app.load(example)
    app.navigate('Overview')
    app.wake.take()
    app.full_time = app.all_devices = True
    app.map_device = app.focus_device = 'Tracker 1'
    movement = Mock(wraps=panels._movement)
    grid = Mock(wraps=tracker_map._draw_grid)
    monkeypatch.setattr(panels, '_movement', movement)
    monkeypatch.setattr(tracker_map, '_draw_grid', grid)
    with frames(app) as render:
        render()
        press(render, 'Show on timeline')
        assert app.tab == 'Timeline' and app.wake.take()
        render()
        movement.assert_called_with(app, 105., 135.)
        assert app.focus_device == 'Tracker 11' and not app.all_devices
        press(render, 'See last known spot')
        assert app.tab == 'Body map' and app.wake.take()
        render()
        event = grid.call_args.args[-1]
        assert event['device'] == 'Tracker 11' and event['recording_s'] == 120
        assert role_map.position_age(event) == '50 milliseconds earlier'
        app.navigate('Overview')
        press(render, 'See last known spot')
        render()
        assert grid.call_args.args[-1] == event
        assert not app.draw_failures


def test_navigation_groups_and_presets(example, tmp_path, monkeypatch):
    pytest.importorskip('imgui_bundle')
    from test_app_safety import frames, press
    from walkthrough.app import home, panels
    from walkthrough.app.main import App

    assert [home.title(key) for key in home.PRIMARY] == [
        'Home', 'Overview', 'Timeline', 'Room map', 'Trackers', 'Wireless', 'Live overlay', 'Save a copy']
    assert [home.LABELS.get(key, key) for key in home.ADVANCED] == [
        'Radio history', 'Compare sessions', 'Base station details', 'Reflections',
        'Laser timing', 'Driver events', 'Replay settings']
    assert set(panels.TABS) == {*home.PRIMARY, *home.ADVANCED, *home.VIEWS, home.HELP}
    app = App(tmp_path, tmp_path)
    app.load(example)
    opened = []
    monkeypatch.setattr(app, 'open_report', opened.append)
    with frames(app) as render:
        press(render, '>  ADVANCED')
        assert app.advanced
        press(render, 'v  ADVANCED')
        assert not app.advanced
        for group in (home.TRACKERS, home.WIRELESS, home.ROOM):
            for target, label in group.items():
                app.navigate(next(iter(group)))
                app.wake.take()
                press(render, label)
                assert app.tab == target and app.wake.take()
        app.navigate('3D room')
        for title in ('My movement', 'Tracking problems', 'Base station coverage'):
            press(render, title)
        assert opened == [f'room3d.html#{view}-10' for view in ('movement', 'problems', 'coverage')]
        assert not app.draw_failures


def test_real_hover_renders_definition(tmp_path, monkeypatch):
    pytest.importorskip('imgui_bundle')
    from imgui_bundle import imgui
    from test_app_safety import frames
    from walkthrough.app import panels, tips
    from walkthrough.app.main import App

    app = App(tmp_path, tmp_path)
    drawn = []
    original = imgui.text_unformatted

    def capture(value, *args):
        drawn.append(value)
        original(value, *args)

    def sample(_):
        tips.text('Gyro RMS')
        point = imgui.get_item_rect_min()
        imgui.get_io().add_mouse_pos_event(point.x + 4, point.y + 4)

    monkeypatch.setattr(imgui, 'text_unformatted', capture)
    monkeypatch.setitem(panels.TABS, 'Home', sample)
    with frames(app) as render:
        for _ in range(4):
            render()
        assert not app.draw_failures
        assert glossary.tooltip('Gyro RMS') in drawn


def test_shadow_areas_require_review():
    from walkthrough import findings

    station = dict(channel=1, devices=[dict(device='A', adjusted_seen=180, adjusted_expected=200)],
                   blockers=[], shadow_voxels=1)
    room = dict(bases={'A': station})
    assert 'little light' in occlusion_map.ranked_stations(room)[0][-1]
    assert verdicts.coverage(room, True, True).rating == verdicts.CHECK
    assert findings.coverage(room).state == findings.FINDING
    station['shadow_voxels'] = 0
    assert verdicts.coverage(room, True, True).rating == verdicts.GOOD


def channel_window(day, hour, value):
    return dict(type='channels', dongle='A', time=datetime(2025, 1, day, hour), home=31, mask=31,
                loss={str(freq): value for freq in radio_history.FREQUENCIES[:5]})


def test_frequency_measurements_and_reporting_windows():
    events = [channel_window(1, hour, 5.) for hour in range(8, 12)]
    split = radio_history.suggest_split(events, {})
    line = radio_page.interpretations(events, {'A': 'A'})['A'][1]
    assert '20 frequency measurements' in line and '4 reporting windows' in line
    assert '20 reporting windows' in split['reasons']['day'] and '4' in split['reasons']['day']
    assert radio_page.coverage_rows(events, {'A': 'A'})[0][1] == 4


def test_timeline_radio_uses_visible_windows(tmp_path, monkeypatch):
    pytest.importorskip('imgui_bundle')
    from test_app_safety import frames
    from walkthrough.app import radio
    from walkthrough.app.main import App

    app = App(tmp_path, tmp_path)
    app.navigate('Radio over time')
    rows = [channel_window(1, 8, 0.), channel_window(1, 21, 100.),
            channel_window(12, 8, 10.), channel_window(12, 21, 5.)]
    drawn = []
    monkeypatch.setattr(radio.tips, 'text', drawn.append)
    for anonymous in (False, True):
        app.anonymize = anonymous
        app.radio.view = radio.RadioView.build(rows, [], anonymous=anonymous,
                                              options=radio.Options(settings=tmp_path / 'absent'))
        with frames(app) as render:
            for timeline, lead in [(False, 'Evening'), (True, 'Daytime')]:
                drawn.clear()
                app.radio.timeline = timeline
                render()
                assert not app.draw_failures
                assert any(line.startswith(lead + ' readings had') for line in drawn), drawn
                if timeline:
                    assert any('10.00% failed' in line for line in drawn)
                    assert not any('52.50% failed' in line for line in drawn)


def test_preset_does_not_replace_empty_path():
    node = shutil.which('node')
    if not node:
        pytest.skip('Node is needed to exercise the offline viewer')
    js = Path(role_map.__file__).with_name('room3d.js').read_text(encoding='utf-8')
    preset = js[js.index('function startView('):js.index('function initialize(')]
    harness = """
        const data = {paths: [{id:'Tracker 1',samples:10}, {id:'Tracker 2',samples:0}]};
        const switches = [{dataset:{layer:'paths'}}], note = {};
        const byId = () => note, rebuild = () => {};
        const pathSelect = {value:'', options:['','Tracker 1','Tracker 2'],
          set selectedIndex(i) { this.value = this.options[i]; }};
        const results = [undefined, 1, 99].map(index => {
          startView('movement', index);
          return [pathSelect.value, switches[0].checked, note.textContent];
        });
        console.log(JSON.stringify(results));
    """
    result = subprocess.run([node, '-'], input=preset + harness, text=True, capture_output=True,
                            check=True, timeout=10, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    default, (selected, visible, note), missing = json.loads(result.stdout)
    assert default[:2] == ['Tracker 1', True]
    assert selected == 'Tracker 2'
    assert 'Tracker 2' in note and 'unavailable' in note
    assert not missing[1] and 'unavailable' in missing[2]


def test_map_rejects_broken_cells_and_missing_events(example, tmp_path, monkeypatch):
    data = json.loads((example.out / 'role_map.json').read_bytes())
    event = data['losses']['placed'][0]
    name = event['device']
    grid = data['devices'][name]
    cell = event.pop('cell')
    assert not role_map.usable(data)
    assert not role_map.spot_id(data, name, event['recording_s'])
    event['cell'] = [9999, 9999]
    assert not role_map.usable(data)
    event['cell'] = cell
    for invalid in (None, [[0]], [[0, 0, 1, 1, 2, 0]], []):
        data['devices'][name] = invalid
        assert not role_map.usable(data)
        assert 'spot-0' not in role_map.render(data)
    data['devices'][name] = grid
    assert role_map.usable(data)
    del data['devices']
    assert role_map.usable(data)  # Older combined grids remain supported.
    assert 'no usable recorded positions' in role_map.render(data)
    assert not role_map.older_than_interval(dict(recording_s=1.1, last_known_s=1.), .1)
    assert role_map.older_than_interval(dict(recording_s=1.101, last_known_s=1.), .1)

    pytest.importorskip('imgui_bundle')
    from test_app_safety import frames
    from walkthrough.app import tracker_map
    from walkthrough.app.main import App

    app = App(tmp_path, tmp_path)
    app.load(example)
    app.show_spot(name, 120.)
    app.data.roles['losses']['placed'][0]['recording_s'] = 121.
    drawn, grid = [], Mock()
    monkeypatch.setattr(tracker_map.tips, 'text', drawn.append)
    monkeypatch.setattr(tracker_map, '_draw_grid', grid)
    with frames(app) as render:
        render()
        assert app.map_moment == 120. and grid.call_args.args[-1] is None
        assert any('unavailable' in line for line in drawn)


def test_invalid_wireless_percentages_are_unavailable():
    for bad in ('n/a', True, -1, 101, float('inf'), float('nan'), None):
        rows = {'A': dict(missing_pct=bad), 'B': dict(missing_pct=0.)}
        assert loss_map.most_missing(dict(devices=rows)) == 'B'
        del rows['B']
        assert loss_map.most_missing(dict(devices=rows)) is None


def test_bad_optional_rates_still_open(example, tmp_path, monkeypatch):
    pytest.importorskip('imgui_bundle')
    from test_app_safety import frames
    from walkthrough.app import panels
    from walkthrough.app.main import App

    data = panels.PanelData.load(example)
    name = data.wireless_names[data.default_wireless]
    row = data.radio['devices'][name]
    row.update(missing_pct='n/a', radio_exchange={'mean_loss_pct': 'n/a'})
    del data.default_wireless
    app = App(tmp_path, tmp_path)
    app.load(example, data)
    assert app.data and data.wireless_names[app.radio_device] != name
    app.radio_device = data.wireless_names.index(name)
    assert data.wireless_rows[app.radio_device][4:6] == ('Unavailable', 'Unavailable')
    assert 'Receiver readings unavailable' in loss_map.render(data.radio)
    monkeypatch.setattr(panels.tips, 'header', lambda title: title.startswith('Details'))
    with frames(app, size=(820, 500), scale=2) as render:
        app.navigate('Wireless loss')
        render()
        assert not app.draw_failures


def test_unicode_glossary_preserves_model_text():
    assert glossary.terms('İMU') == ()
    text = glossary.annotate('<p>İMU and Gyro RMS</p>')
    assert 'İMU and Gyro RMS' in text and 'title=' in text


def test_replay_settings_shares_overview_warnings(tmp_path, monkeypatch):
    pytest.importorskip('imgui_bundle')
    from test_app_safety import frames
    from walkthrough.app import tips
    from walkthrough.app.main import App

    app = App(tmp_path, tmp_path)
    notices = ('Tool version', 'Driver mismatch', 'Could not save tool', 'Check this tool')
    app.tool_info, app.driver_info, app.tool_note, app.tool_warning = notices
    drawn = []
    monkeypatch.setattr(tips, 'text', drawn.append)
    with frames(app) as render:
        for page in ('Overview', 'Replay settings'):
            drawn.clear()
            app.navigate(page)
            render()
            assert all(drawn.count(line) == 1 for line in notices), (page, drawn)


def test_timeline_follows_marker_and_fast_clip(example, tmp_path, monkeypatch):
    pytest.importorskip('imgui_bundle')
    from test_app_safety import frames, press
    from walkthrough.app import tips
    from walkthrough.app.main import App

    app = App(tmp_path, tmp_path)
    app.load(example)
    problems, highlights = app.data.clips(app.clip_roll)
    marker = next(e for e in problems[2][0][2]['evidence']
                  if e['device'] == 'Tracker 7' and e['start_s'] == 129)
    drawn = Mock(wraps=tips.text)
    monkeypatch.setattr(tips, 'text', drawn)
    monkeypatch.setattr(tips, 'header', lambda title: title.startswith('Fast movement'))

    def selected():
        return next(call.args[0] for call in drawn.call_args_list if call.args[0].startswith('#'))

    with frames(app) as render:
        app.show_moment(marker['device'], marker['start_s'])
        render()
        assert timeline_page.evidence(marker) in selected() and 'Tracker 11' not in selected()
        number, label, _, _ = highlights[2][0]
        press(render, f'Focus clip #{number}')
        drawn.reset_mock()
        render()
        assert selected() == label
        assert not app.draw_failures


def test_finding_help_and_precise_definitions(example):
    articles = re.findall(r'<article>(.*?)</article>', example.index.read_text(encoding='utf-8'), re.S)
    assert articles and all('title=' in article and 'href=' in article for article in articles)
    link = '<a href="tracker.html#imu">Show what happened</a>'
    assert 'title=' not in glossary.annotate(f'<p>Go here {link}</p>')
    result = glossary.annotate(f'<p><b>Check</b> Gyro RMS {link}</p>')
    assert 'title=' in result and link in result and 'Gyro RMS' in result
    assert 'time' in glossary.tooltip('Laser timing').lower()
    assert 'did not' in glossary.tooltip('Failed radio exchanges').lower()


def test_wireless_selection_and_scaled_headings(example, tmp_path, monkeypatch):
    pytest.importorskip('imgui_bundle')
    from imgui_bundle import imgui
    from test_app_safety import frames, press
    from walkthrough.app import tips
    from walkthrough.app.main import App

    app = App(tmp_path, tmp_path)
    app.load(example)
    app.radio_device = app.data.wireless_names.index('Tracker 11')
    opened, clipped = [], []
    monkeypatch.setattr(app, 'open_report', opened.append)
    header = tips.header

    def measure(label):
        width = imgui.calc_text_size(label.split('##')[0]).x + imgui.get_frame_height()
        if width > imgui.get_content_region_avail().x:
            clipped.append(label)
        return header(label)

    monkeypatch.setattr(tips, 'header', measure)
    for size, scale in [((1000, 650), 1.5), ((820, 500), 2)]:
        with frames(app, size, scale) as render:
            app.navigate('Overview')
            render()
            app.navigate('Wireless loss')
            app.wake.take()
            press(render, 'Open wireless details')
            assert not app.draw_failures and app.wake.take()
            assert opened[-1] == f'loss_map.html#wireless-{app.radio_device}'
    assert not clipped
    html = (example.out / 'loss_map.html').read_text(encoding='utf-8')
    assert re.search(fr'id="wireless-{app.radio_device}"><summary[^>]*>Tracker 11\b', html)
    assert 'hashchange' in html and '.open' in html


def test_empty_history_retains_chart_controls(tmp_path, monkeypatch):
    pytest.importorskip('imgui_bundle')
    from test_app_safety import frames
    from walkthrough.app import radio
    from walkthrough.app.main import App

    app = App(tmp_path, tmp_path)
    app.navigate('Radio over time')
    options = Mock(wraps=radio._options)
    monkeypatch.setattr(radio, '_options', options)
    with frames(app) as render:
        for view in (None, radio.RadioView.build([], [])):
            options.reset_mock()
            app.radio.view = view
            render()
            options.assert_called_once_with(app)
            assert not app.draw_failures
