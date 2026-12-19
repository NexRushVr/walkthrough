"""Load real reports and measure the desktop controls after ImGui layout."""

import pytest

pytest.importorskip('imgui_bundle')
from imgui_bundle import imgui

from test_app_safety import frames, press
from test_report_evidence import clipped_recovery
from walkthrough import verdicts as v
from walkthrough.app import panels
from walkthrough.app.demo import make_result
from walkthrough.app.main import App


@pytest.fixture(scope='module')
def report(tmp_path_factory):
    return make_result(tmp_path_factory.mktemp('report'))


@pytest.mark.parametrize('field', ['reacquired_base', 'duration_s', 'roles', 'adjusted_seen'])
def test_malformed_optional_section_still_opens(report, tmp_path, field, monkeypatch):
    original = panels.validated_reports

    def damaged(*args, **kwargs):
        reports, extras = original(*args, **kwargs)
        loss = reports[-1]['replay']['losses'][0]
        if field == 'roles':
            del extras['role_map']['roles']
        elif field == 'reacquired_base':
            loss[field] = 7
        elif field == 'adjusted_seen':
            del next(iter(reports[2]['bases'].values()))['devices'][0][field]
        else:
            del loss[field]
        return reports, extras

    monkeypatch.setattr(panels, 'validated_reports', damaged)
    app = App(tmp_path, tmp_path)
    app.load(report)
    assert app.data and not app.error, app.status
    assert app.data.cards['Reflections'].rating == v.CHECK
    if field == 'roles':
        assert any('map' in w and v.UNKNOWN in w for w in app.data.warnings)
        assert not app.data.cards['Tracking'].spot
    elif field == 'adjusted_seen':
        assert app.data.cards['Room coverage'].rating != v.GOOD
    else:
        assert app.data.cards['Tracking'].rating == v.UNKNOWN
    with frames(app) as render:
        for app.tab in ('Overview', 'Timeline', 'Body map', 'Base stations'):
            render()
            assert not app.draw_failures


def test_desktop_clipped_recovery_matches_overview(tmp_path):
    data, result = clipped_recovery(tmp_path)
    panel = panels.PanelData({}, {}, {}, {}, {}, [], data, {}, {'Tracking': result})
    label = panel.clips((0, 0))[0][2][0][1]
    assert '0:02.80 - 0:03.00' in label and '1.4 seconds' in label


def test_older_timeline_uses_matching_replay_recovery(report, monkeypatch):
    original = panels.validated_reports

    def older(*args, **kwargs):
        reports, extras = original(*args, **kwargs)
        for clip in extras['timeline']['clips']:
            for event in clip['evidence']:
                if event['kind'] == 'loss':
                    event.pop('duration_s', None)
        return reports, extras

    monkeypatch.setattr(panels, 'validated_reports', older)
    panel = panels.PanelData.load(report)
    assert any('tracking interruption (4 seconds)' in label for _, label, _, _ in panel.clips((0, 0))[0][2])


@pytest.mark.parametrize('size,scale', [((1200, 735), 1.5), ((820, 500), 2)])
def test_scaled_controls_fit_content(report, tmp_path, monkeypatch, size, scale):
    from radio_fixture import TELEMETRY
    from walkthrough.app import radio

    app = App(tmp_path, tmp_path)
    monkeypatch.setattr(radio.radio_history, 'default_settings', lambda: tmp_path / 'settings.json')
    events = [radio.radio_history.parse_line(line) for line in TELEMETRY.splitlines()]
    app.radio.view = radio.RadioView.build(events, [])
    monkeypatch.setattr(imgui, 'collapsing_header', lambda *args: True)
    overflow, drawn = set(), set()

    def measure(widget):
        def draw(label, *args, **kwargs):
            right = imgui.get_cursor_screen_pos().x + imgui.get_content_region_avail().x
            clicked = widget(label, *args, **kwargs)
            end = imgui.get_item_rect_max().x
            drawn.add(label)
            if end > right + 1:
                overflow.add((app.tab, label, round(end - right)))
            return clicked
        return draw

    for widget in ('button', 'input_int', 'slider_int', 'slider_float', 'combo', 'checkbox', 'radio_button'):
        monkeypatch.setattr(imgui, widget, measure(getattr(imgui, widget)))
    with frames(app, size, scale) as render:
        for _ in range(3):
            render()
            assert not app.draw_failures
        assert {'##Open recording', '##Live overlay (OBS)'} <= drawn
        drawn.clear()
        app.load(report)
        assert app.data
        for app.tab in panels.TABS:
            for _ in range(3):
                render()
                assert not app.draw_failures
            if app.tab == 'Home':
                assert {'##Tracking', 'Open recording', 'Live overlay (OBS)'} <= drawn
                assert '##Open recording' not in drawn
    assert {'Clear history', 'Open full report', 'Receiver'} <= drawn
    assert not overflow, sorted(overflow)


def test_overview_clicks_wake_loop(report, tmp_path, monkeypatch):
    app = App(tmp_path, tmp_path)
    app.load(report)
    app.tab = 'Overview'
    monkeypatch.setattr(app, 'pick_recording', lambda: None)
    monkeypatch.setattr(app, 'open_report', lambda name: None)
    with frames(app) as render:
        for label in ('Open recording', 'See last known spot', 'Open full report'):
            app.wake.take()
            press(render, label)
            assert app.wake.take(), label
