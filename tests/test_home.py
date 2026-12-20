"""Exercise the real Home hit areas, including the disabled and missing-data states."""

from dataclasses import replace

import pytest

pytest.importorskip('imgui_bundle')
from imgui_bundle import imgui

from test_app_safety import frames, press
from walkthrough import verdicts
from walkthrough.app import home, panels
from walkthrough.app.main import App
from walkthrough.app.demo import make_result


def test_home_actions_and_routes(tmp_path, monkeypatch):
    app = App(tmp_path, tmp_path)
    assert app.tab == next(iter(panels.TABS)) == 'Home'
    opened = []
    monkeypatch.setattr(app, 'pick_recording', lambda: opened.append(True))
    button = imgui.button
    pressed = None

    def click(label, *args):
        button(label, *args)
        return label == '##' + pressed

    monkeypatch.setattr(imgui, 'button', click)
    with frames(app) as render:
        for pressed in home.DESTINATIONS:
            render()
            assert app.tab == 'Home' and not app.draw_failures
            assert not app.wake.take()
        pressed = 'Open recording'
        render()
        assert opened == [True]
        assert app.wake.take()
        pressed = 'Live overlay (OBS)'
        render()
        assert app.tab == 'Live overlay'
        assert app.wake.take()
        app.load(make_result(tmp_path / 'example'))
        assert app.tab == 'Home'
        assert app.wake.take()
        assert app.data.cards['Tracking'].headline == 'Your right foot lost tracking for 4 seconds.'
        assert app.data.cards['Tracking'].clip
        assert app.data.cards['Reflections'].rating == verdicts.CHECK
        app.tab = 'Overview'
        press(render, 'Show on timeline')
        assert app.tab == 'Timeline' and app.timeline_focus == 120
        assert app.wake.take()
        render()
        assert app.timeline_focus is None and not app.draw_failures
        app.tab = 'Overview'
        press(render, 'Check tracker placement')
        assert app.tab == 'Body'
        assert app.wake.take()
        for rating in (verdicts.GOOD, verdicts.CHECK, verdicts.PROBLEM, verdicts.UNKNOWN):
            app.data.cards = {key: replace(value, rating=rating) for key, value in app.data.cards.items()}
            for pressed, target in home.DESTINATIONS.items():
                app.tab = 'Home'
                render()
                assert app.tab == target and target in panels.TABS
                assert app.wake.take()
                assert not app.draw_failures and not app.error
        monkeypatch.setattr(home, 'navigate', lambda tab, selected: tab == 'Home')
        pressed = ''
        render()
        assert app.tab == 'Home' and app.wake.take()
        assert not app.draw_failures
