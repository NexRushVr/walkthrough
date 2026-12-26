"""The app pages for time in which a tracker was not worn: what one page leaves out, no other page counts.
Synthetic data only."""

from datetime import datetime

import pytest

pytest.importorskip('imgui_bundle')

from test_app_safety import frames, press, wait
from test_tracker_health_app import texts  # noqa: F401
from test_wear import put_on
from test_worn_app import opened, result
from walkthrough import answer, moment
from walkthrough.app import finding, moments
from worn_fixture import CHEST, FOOT2, WAIST, Scene

LEFT_OUT = ' Time when a tracker was not worn does not count.'


@pytest.fixture(scope='module')
def partly(tmp_path_factory):
    """The chest was lost on the floor and for the first minute after it was put on, and once more later."""
    scene = Scene(420)
    on = put_on(scene, 80, 15)[CHEST]
    scene.dark(CHEST, 50, on + 63).dark(CHEST, 300, 303)
    return result(tmp_path_factory.mktemp('partly') / 'a', scene)


@pytest.fixture(scope='module')
def calm(tmp_path_factory):
    """Lost on the floor only."""
    scene = Scene(420)
    put_on(scene, 80, 15)
    scene.dark(CHEST, 20, 50).dark(WAIST, 25, 45)
    return result(tmp_path_factory.mktemp('calm') / 'a', scene)


def clocked(app):
    """An own recording that began at 21:00:00."""
    app.data.times = moments.Moments(moment.Clock(420., datetime(2000, 1, 1, 21)))
    app.anonymize = False
    return app


def test_the_copied_answer_says_that_time_is_left_out(tmp_path, partly, calm):
    app = opened(tmp_path, calm)
    lines = answer.text(app.data, '1.2.3').split('\n')
    assert lines[0] == 'Tracking: Good. No tracking interruptions while the trackers were worn.'
    assert lines[2] == 'Body part: no device lost tracking while it was worn.'
    app = opened(tmp_path, partly)
    lines = answer.text(app.data, '1.2.3').split('\n')
    assert lines[0] == 'Tracking: Problem. There were 2 tracking interruptions on 1 device.' + LEFT_OUT
    assert lines[1] == ('When: The longest was 0:50 into a recording of 7:00 minutes. It lasted 153 seconds, 63 seconds of it '
                        'while the tracker was worn.')


def test_good_minutes_next_to_long_losses_are_still_no_warning():
    assert answer._warned('live', 'In this recording: No tracking interruptions while the trackers were worn.') == ''
    assert answer._warned('live', 'In this recording: Tracker 1 disconnected during the recording.')


def test_overview_says_when_a_partly_worn_interruption_began(tmp_path, partly):
    """"The longest was 63 seconds at 0:50" and "from 0:50 to 3:23" on Timeline cannot both be true."""
    app = opened(tmp_path, partly)
    found = finding._overview(app)
    assert any(line.startswith('The longest began at 0:50, on Tracker 2') and
               line.endswith('63 seconds of it while the tracker was worn.') for line in found.lines), found.lines


def test_overview_says_it_of_a_single_interruption(tmp_path):
    scene = Scene(420)
    on = put_on(scene, 80, 15)[CHEST]
    app = opened(tmp_path, result(tmp_path / 'a', scene.dark(CHEST, 50, on + 63)))
    line = finding._overview(app).lines[0]
    assert line == 'Tracking returned at 3:23. 63 seconds of it while the tracker was worn.'


def test_find_a_clock_time_names_no_problem_on_the_floor(tmp_path, partly, calm, texts):  # noqa: F811
    app = clocked(opened(tmp_path, calm))
    app.tab = 'Timeline'
    app.data.times.typed = '21:00:30'
    with frames(app) as render:
        moments.go(app)
        render()
        assert 'No problems were marked while the trackers were worn.' in texts and not app.draw_failures
        assert not any(line.startswith('Nearest marked problem') for line in texts)
    app = clocked(opened(tmp_path, partly))
    app.data.activity['clips'][:] = [dict(clip, evidence=[dict(e, not_worn=True) if e['start_s'] < 200 else e
                                                          for e in clip['evidence']]) for clip in app.data.activity['clips']]
    app.tab = 'Timeline'
    app.data.times.typed = '21:00:51'
    with frames(app) as render:
        moments.go(app)
        texts.clear()
        render()
        assert any(line.startswith('Nearest marked problem: Tracker 2 at 5:00') for line in texts)


def test_another_version_gets_the_times_off_the_body(tmp_path, calm, monkeypatch):
    from test_try_version_app import finish, result as answered
    from walkthrough import try_version as tv, wear

    tool = tmp_path / 'lhtool.exe'
    tool.write_bytes(b'x')
    app = opened(tmp_path, calm)
    monkeypatch.setattr(type(app), 'can_try_version', True)
    app.data.body['inputs'] = {'recording': {'sha256': '1' * 64}}
    calls = []
    monkeypatch.setattr(tv, 'run', lambda *args, **options: calls.append(options) or answered((3.,), (3.,)))
    app.try_version(tool)
    finish(app)
    assert calls[0]['unworn']['Tracker 2'] == [(a, b) for a, b, _ in wear.spans(app.data.replay, 'Tracker 2')] != []


def test_another_version_says_what_it_left_out(tmp_path, calm):
    from dataclasses import replace

    from test_try_version_app import result as answered
    from walkthrough import try_version as tv
    from walkthrough.app import try_version as view

    app = opened(tmp_path, calm)
    app.version_check = answered((30.,), (2.,))
    assert tv.NOT_WORN not in view._lines(app, app.version_check)
    assert tv.NOT_WORN in view._lines(app, replace(app.version_check, unworn=True))
