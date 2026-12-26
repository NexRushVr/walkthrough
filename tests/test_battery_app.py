"""The Battery view under Trackers: one answer, one picture of when each tracker had power, and the table below it."""

import pytest

pytest.importorskip('imgui_bundle')

from test_app_safety import frames, press
from test_battery import HOUR, STOPPED, moving, runs
from test_tracker_health_app import SIZES, demo, loaded, table_rows, texts  # noqa: F401 (fixtures)
from walkthrough import anonymize, battery
from walkthrough.app import home, panels, pictures
from walkthrough.app.main import App

FOOT, KNEE = 'Tracker 11', 'Tracker 9'  # the demo's right foot (confirmed) and right knee (a guess)


def charged(change):
    """The demo report with the charge of an invented evening: change maps a device to its runs."""
    def apply(body):
        pucks = [name for name, row in body['devices'].items() if row['model'] == 'Demo puck']
        devices = {name: runs([(0, HOUR, 100, 100, 1)]) for name in pucks} | change
        motion = {name: moving(4800, 60) for name in devices}
        for name, rows in devices.items():
            motion[name][round(10 * rows[-1][1]):] = 0  # nothing at all is heard after its last report
        body['battery'] = battery.summarize(devices, dict.fromkeys(devices, 'Demo puck'), motion)
    return apply


def shown(app, texts, size=(1200, 735), scale=1, *, details=True, tab='Tracker battery'):
    with frames(app, size, scale, details=details) as render:
        app.navigate(tab)
        render()
        texts.clear()
        render()
        assert not app.draw_failures
        return list(texts)


def test_battery_is_a_view_of_trackers_and_not_a_sidebar_row():
    assert home.TRACKERS['Tracker battery'] == 'Battery' and 'Tracker battery' in panels.TABS
    assert 'Tracker battery' not in home.PRIMARY + home.ADVANCED
    assert home.current('Tracker battery') == 'Body' and home.title('Tracker battery') == 'Trackers'


@pytest.mark.parametrize('size, scale', SIZES)
def test_demo_page(tmp_path, demo, texts, monkeypatch, size, scale):
    app = loaded(tmp_path, demo, monkeypatch, lambda body: None)
    with frames(app, size, scale) as render:
        app.navigate('Body')
        render()
        press(render, 'Battery')
        assert app.tab == 'Tracker battery'
        texts.clear()
        render()
        render()
        assert not app.draw_failures
    assert 'No tracker ran low. 3 of 8 were not charging.' in texts
    assert battery.HOW in texts and battery.LEFT in texts
    assert texts.count(battery.UNSURE) == 2 * 2 * 5  # five minutes are too short for a pace, and that is said
    assert not [text for text in texts if anonymize.SERIAL.search(text)]


@pytest.mark.parametrize('size, scale', SIZES)
def test_power_that_stopped_is_the_answer_and_has_a_next_step(tmp_path, demo, texts, monkeypatch, size, scale):
    app = loaded(tmp_path, demo, monkeypatch, charged({FOOT: runs(STOPPED), KNEE: runs([(0, HOUR, 30, 14, 0)])}))
    opened = []
    monkeypatch.setattr(app, 'open_report', opened.append)
    lines = shown(app, texts, size, scale)
    assert 'Your right foot tracker stopped charging at 20:00.' in lines
    assert any("press the pack's button" in line for line in lines)
    assert any('ran on its own battery for 1 hour, from 95% to 81%' in line for line in lines)
    assert any(line.endswith('was down to 15%.') and KNEE in line for line in lines)  # the second answer has its place
    table = table_rows(lines[lines.index('Device'):lines.index(battery.HOW)], battery.COLUMNS)
    assert table[0] == battery.COLUMNS and [len(row) for row in table] == [6] * 9  # eight trackers
    assert 'Charging until 20:00' in lines
    with frames(app, size, scale) as render:
        app.navigate('Tracker battery')
        render()
        press(render, 'Open battery report')
    assert opened == ['body_roles.html#battery']


def test_the_card_alone_holds_the_answer(tmp_path, demo, texts, monkeypatch):
    app = loaded(tmp_path, demo, monkeypatch, charged({FOOT: runs(STOPPED)}))
    drawn = []
    label = pictures.label
    monkeypatch.setattr(pictures, 'label', lambda draw, x, y, text, *args, **kwargs: (
        drawn.append(text), label(draw, x, y, text, *args, **kwargs))[1])
    lines = shown(app, texts, details=False)
    assert 'Your right foot tracker stopped charging at 20:00.' in lines and 'Show every device' in lines
    assert battery.HOW not in lines
    assert {'Charge over the recording', 'Charging', 'Own battery', 'Right foot', '80%', '81%'} <= set(drawn)
    with frames(app, details=False) as render:
        app.navigate('Tracker battery')
        render()
        press(render, 'Show every device')
        render()
        assert 'Tracker battery' in app.expanded and not app.draw_failures


def test_the_trackers_card_leads_to_the_battery(tmp_path, demo, texts, monkeypatch):
    app = loaded(tmp_path, demo, monkeypatch, charged({FOOT: runs(STOPPED)}))
    lines = shown(app, texts, details=False, tab='Body')
    assert 'See battery' in lines and 'Your right foot tracker stopped charging at 20:00.' in lines
    with frames(app, details=False) as render:
        app.navigate('Body')
        render()
        press(render, 'See battery')
        assert app.tab == 'Tracker battery'


@pytest.mark.parametrize('size, scale', SIZES)
def test_a_tracker_that_vanished_is_said_on_both_pages_and_in_the_table(tmp_path, demo, texts, monkeypatch, size, scale):
    app = loaded(tmp_path, demo, monkeypatch, charged({FOOT: runs([(0, 600, 54, 52, 0)])}))
    lines = shown(app, texts, size, scale)
    assert 'Your right foot tracker was last heard at 9:50.' in lines and 'Last heard 9:50' in lines
    assert 'Your right foot tracker was last heard at 9:50.' in shown(app, texts, details=False, tab='Body')


def test_a_good_battery_adds_the_way_in_and_no_note(tmp_path, demo, texts, monkeypatch):
    app = loaded(tmp_path, demo, monkeypatch, charged({}))
    lines = shown(app, texts, details=False, tab='Body')
    assert 'See battery' in lines and 'All 8 trackers were charging.' not in lines


@pytest.mark.parametrize('change, headline', [
    (lambda body: body.pop('battery'), battery.NOT_READ.headline),
    (lambda body: body.update(battery='x'), battery.NOT_READ.headline),
    (lambda body: body.update(battery=dict(devices={})), battery.NO_REPORTS.headline)])
def test_reports_without_batteries_still_open(tmp_path, demo, texts, monkeypatch, change, headline):
    app = loaded(tmp_path, demo, monkeypatch, change)
    lines = shown(app, texts)
    assert headline in lines and 'All devices' not in lines
    assert 'See battery' not in shown(app, texts, details=False, tab='Body')


def test_more_devices_than_fit_are_counted(tmp_path, demo, texts, monkeypatch):
    app = loaded(tmp_path, demo, monkeypatch, charged({}))
    drawn = []
    strips = app.data.battery[2] * 6
    app.data.__dict__['battery'] = (*app.data.battery[:2], strips)
    label = pictures.label
    monkeypatch.setattr(pictures, 'label', lambda draw, x, y, text, *args, **kwargs: (
        drawn.append(text), label(draw, x, y, text, *args, **kwargs))[1])
    shown(app, texts, details=False)
    more, = {text for text in drawn if text.startswith('and ')}
    assert 0 < int(more.split()[1]) < len(strips)


def test_page_waits_for_a_recording(tmp_path, texts):
    app = App(tmp_path, tmp_path)
    assert 'Open a recording on Home or Overview to see results.' in shown(app, texts)
