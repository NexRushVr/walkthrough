"""The app pages for a recording in which trackers lay on the floor first. Synthetic data only."""

import json
import shutil

import pytest

pytest.importorskip('imgui_bundle')

from test_app_safety import frames, press, wait
from test_tracker_health_app import texts  # noqa: F401
from test_wear import put_on
from test_worn_reports import build, repeat
from walkthrough import anonymize, catalog, cli, verdicts
from walkthrough.app import finding, home
from walkthrough.app.demo import make_result
from walkthrough.app.main import App
from walkthrough.app.sessions import Sessions
from worn_fixture import CHEST, FOOT, FOOT2, WAIST, Scene

SIZES = [((1200, 735), 1), ((820, 500), 1), ((820, 500), 2)]
FIRST = 'The first 5:40 minutes are not counted: the trackers were not worn yet.'


def result(folder, scene):
    out, mapping = build(folder, scene)
    anonymize.apply(out, mapping, shared_recording='Shared session')
    cli._write_index(out / 'index.html', 'Shared session')
    return cli.RunResult(out, out / 'index.html', None, anonymized=True)


@pytest.fixture(scope='module')
def session(tmp_path_factory):
    """Six minutes on the floor with two trackers dark, one real loss, a foot put down later."""
    scene = Scene(900)
    put_on(scene, 340, 8)
    scene.off(FOOT2, 700, 780)
    scene.dark(CHEST, 60, 180).dark(WAIST, 100, 130).dark(CHEST, 600, 604).dark(FOOT2, 730, 750)
    return result(tmp_path_factory.mktemp('app') / 'session', scene)


@pytest.fixture(scope='module')
def clean(tmp_path_factory):
    scene = Scene(900)
    put_on(scene, 340, 8)
    scene.dark(CHEST, 60, 180)
    return result(tmp_path_factory.mktemp('app') / 'clean', scene)


def opened(tmp_path, shown):
    app = App(tmp_path, tmp_path)
    app.load(shown)
    assert app.data and not app.error, app.status
    return app


@pytest.mark.parametrize('size, scale', SIZES)
def test_home_says_what_the_headline_leaves_out(tmp_path, session, texts, size, scale):  # noqa: F811
    app = opened(tmp_path, session)
    with frames(app, size, scale) as render:
        render()
        texts.clear()
        render()
        assert not app.draw_failures
    line = (FIRST + ' Tracker 7 was put down from 11:40 to 13:00. That time does not count for it. '
            'This leaves out 3 interruptions, 3 minutes without tracking.') if size[1] > 700 else (
        'Time when a tracker was not worn is left out: 3 interruptions, 3 minutes without tracking. See Overview.')
    assert 'Tracker 2 lost tracking for 4 seconds.' in texts and texts.count(line) == 1
    assert app.data.cards['Timeline'].headline.startswith('1 clip to review.')


def test_all_quiet_while_worn_is_good_and_says_why(tmp_path, clean, texts, monkeypatch):  # noqa: F811
    app = opened(tmp_path, clean)
    assert app.data.cards['Tracking'].rating == app.data.cards['Timeline'].rating == verdicts.GOOD
    assert app.data.cards['Timeline'].headline == 'No problem clips while the trackers were worn.'
    with frames(app, details=False) as render:
        for tab in ('Home', 'Overview'):
            app.tab = tab
            texts.clear()
            render()
            assert tab == 'Home' or 'No tracking interruptions while the trackers were worn.' in texts
            assert any(FIRST in line and 'This leaves out 1 interruption, 2 minutes' in line for line in texts)
        app.tab = 'Timeline'
        strip = []
        with monkeypatch.context() as patch:
            patch.setattr(finding.pictures, 'strip', lambda *args: strip.append(args[1:]))
            assert finding._timeline(app).headline == 'No problem clips while the trackers were worn.'
        assert strip == [([], 'Nothing marked while worn')]
        texts.clear()
        render()
        assert 'No problem clips while the trackers were worn.' in texts and not app.draw_failures
        assert any(line.startswith(FIRST + ' This leaves out 1 interruption') for line in texts)


def test_only_jumps_on_the_floor_still_name_the_time(tmp_path, texts):  # noqa: F811
    """No interruption is left out, but clips are. Home and Timeline say which time that was."""
    scene = Scene(900)
    put_on(scene, 340, 8)
    for at in (60, 150, 240):
        scene.pos[scene.cut(at, at + 5), scene.names.index(CHEST)] += (1.2, 0, 0)
    app = opened(tmp_path, result(tmp_path / 'jumps', scene))
    cards = app.data.cards
    assert (cards['Tracking'].headline, cards['Tracking'].left_out) == ('No tracking interruptions were detected.', '')
    assert (cards['Timeline'].headline, cards['Timeline'].left_out) == (
        'No problem clips while the trackers were worn.', FIRST)
    assert [e['kind'] for clip in app.data.activity['clips'] for e in clip['evidence']] == ['jump'] * 6
    with frames(app, details=False) as render:
        for tab in ('Home', 'Timeline'):
            app.tab = tab
            texts.clear()
            render()
            assert texts.count(FIRST) == 1, tab
    assert not app.draw_failures


def test_the_way_to_what_was_left_out(tmp_path, session, monkeypatch):
    app = opened(tmp_path, session)
    pages = []
    monkeypatch.setattr(app, 'open_report', pages.append)
    app.tab = 'Overview'
    with frames(app) as render:
        press(render, 'Show what was left out')
    assert pages == ['driver_log.html#worn']


def test_the_timeline_keeps_every_mark_and_starts_with_a_worn_one(tmp_path, session, texts):  # noqa: F811
    app = opened(tmp_path, session)
    app.tab = 'Timeline'
    with frames(app) as render:
        render()
        render()
        assert app.focus_time == pytest.approx(600, abs=.2) and not app.draw_failures
        assert any(line.endswith('Gray: not worn then.') for line in texts)
    clips = app.data.activity['clips']
    assert len(clips) == 3 and sum(map(verdicts.worn_clip, clips)) == 1
    app.clip_roll = 5., 5.
    assert home.timeline_check(app).headline == '1 clip with your current settings.'


@pytest.mark.parametrize('tab', ['Body map', 'Tracker map'])
def test_the_body_map_says_that_time_is_missing(tmp_path, session, texts, tab):  # noqa: F811
    app = opened(tmp_path, session)
    app.tab = tab
    with frames(app) as render:
        render()
        texts.clear()
        render()
    assert texts.count('Time when a tracker was not worn is not on this map. This leaves out 3 interruptions.') == 1
    assert not app.draw_failures


def test_health_says_which_time_its_table_leaves_out(tmp_path, session, texts):  # noqa: F811
    app = opened(tmp_path, session)
    app.tab = 'Tracker health'
    with frames(app) as render:
        render()
    assert (FIRST + ' Tracker 7 was put down from 11:40 to 13:00. That time does not count for it. '
            'Missing motion samples and radio exchanges cover the whole recording.') in texts
    assert '4 seconds in 1 interruption' in texts


def test_the_timeline_card_says_how_much_of_an_interruption_counts(tmp_path, texts):  # noqa: F811
    scene = Scene(420)
    on = put_on(scene, 80, 15)[CHEST]
    scene.dark(CHEST, 50, on + 63)
    app = opened(tmp_path, result(tmp_path / 'part', scene))
    app.tab = 'Timeline'
    with frames(app, details=False) as render:
        render()
    assert 'Tracker 2 lost tracking from 0:50 to 3:23.' in texts
    assert '63 seconds of it while the tracker was worn.' in texts


def test_compare_sessions_says_which_time_it_left_out(tmp_path, monkeypatch, texts):  # noqa: F811
    reports = {'one': repeat('one', 5, [(0., 25.)]), 'two': repeat('two', 3)}
    entries = {key: dict(capture_time=f'2000-01-0{i}', duration_s=data[1]['duration_s'], map_mismatch=False,
                         devices=['Tracker 1'], copies=[dict(report=key)])
               for i, (key, data) in enumerate(reports.items(), 1)}
    monkeypatch.setattr(catalog, 'read', lambda folder: entries)
    monkeypatch.setattr(catalog, 'linked_report', lambda key, item: reports[key])
    monkeypatch.setattr(catalog, 'copy_status', lambda *args: (1, []))
    app = App(tmp_path / 'reports', tmp_path)
    app.tab = 'Sessions'
    panel = app.sessions = Sessions(tmp_path / 'library')
    panel.refresh()
    with frames(app) as render:
        render()
        for key, side in (('one', 0), ('two', 1)):
            panel.pick(app, side, next(i for name, i in panel.cards if name == key))
            wait(app)
        press(render, 'Confirm pair and compare')
        wait(app)
        texts.clear()
        render()
    assert panel.summary['checks'] and not app.draw_failures and not app.error
    assert texts.count('Interruptions and tracked minutes count only while the tracker was worn. This leaves out 3 '
                       'interruptions in A and 0 in B. Everything else covers the full session.') == 1


def test_the_timeline_does_not_claim_that_a_silent_tracker_was_worn(tmp_path, texts):  # noqa: F811
    scene = Scene(600).off(FOOT, 250, 600).dark(FOOT, 280, 600).silent(FOOT, 330, 600)
    app = opened(tmp_path, result(tmp_path / 'silent', scene))
    app.tab = 'Timeline'
    with frames(app, details=False) as render:
        render()
    assert any(line.startswith("We can't tell whether it was worn after 5:") for line in texts)
    assert not any('while the tracker was worn' in line for line in texts) and not app.draw_failures


@pytest.mark.parametrize('worn', [None, 'missing', [], {'devices': 5}, {'devices': {'LHR-ABCDEF02': {'off': 'x'}}}])
def test_a_damaged_worn_block_does_not_stop_the_report(tmp_path, session, texts, worn):  # noqa: F811
    out = tmp_path / 'damaged'
    shutil.copytree(session.out, out)
    path = out / 'driver_log.json'
    data = json.loads(path.read_bytes())
    data['replay'].pop('worn')
    if worn != 'missing':
        data['replay']['worn'] = worn
    path.write_text(json.dumps(data), encoding='utf-8')
    app = opened(tmp_path, cli.RunResult(out, out / 'index.html', None, anonymized=True))
    with frames(app) as render:
        for tab in ('Home', 'Overview', 'Timeline', 'Tracker health', 'Body map'):
            app.tab = tab
            render()
            render()
    assert not app.draw_failures and app.data.cards['Tracking'].headline.startswith('4 tracking interruptions')
    assert app.data.cards['Tracking'].left_out == '' and not any('not counted' in line for line in texts)


def test_the_demo_has_nothing_to_leave_out(tmp_path, texts):  # noqa: F811
    app = opened(tmp_path, make_result(tmp_path / 'demo'))
    driver = json.loads((app.result.out / 'driver_log.json').read_bytes())['replay']
    with frames(app) as render:
        for tab in ('Home', 'Overview', 'Timeline', 'Tracker health'):
            app.tab = tab
            render()
    assert app.data.cards['Tracking'].left_out == '' and len(driver['worn']['devices']) >= 8
    assert not any(row['off'] for row in driver['worn']['devices'].values())
    assert not any('not counted' in line or 'Gray: not worn' in line for line in texts)
    assert 'Show what was left out' not in texts
