"""The first look in the app: before the replay, without lhtool.exe and while SteamVR runs."""

from dataclasses import replace as changed
from datetime import datetime
from threading import Event

import pytest

pytest.importorskip('imgui_bundle')
from imgui_bundle import imgui

import look_fixture as made
from look_fixture import FOOT, WAIST, lost, name, off, recorded, session
from test_app_safety import app, details, frames, press, wait  # noqa: F401 (app is a fixture)
from walkthrough import cli, first_look as core, newest, replay, verdicts as v
from walkthrough.app import finding, first_look, panels
from walkthrough.app.main import App

HEADLINE = f'{FOOT} lost tracking for 12 seconds while you recorded.'


@pytest.fixture
def report(tmp_path):
    return made.report(tmp_path / 'openhouse-report-20000102-214312-1.zip',
                       session(recorded(600, 1200), lost(FOOT, 700, 12), lost(WAIST, 800, 2)))


def shown(monkeypatch):
    """Every text that a page draws."""
    seen = []
    for draw in ('text_wrapped', 'text_unformatted'):
        real = getattr(imgui, draw)
        monkeypatch.setattr(imgui, draw, lambda text, *args, real=real: (seen.append(text), real(text, *args))[1])
    return seen


def test_with_steamvr_open_the_first_look_stays_and_the_replay_is_refused(app, report, monkeypatch):
    running = [True]
    monkeypatch.setattr(replay, '_vrserver_running', lambda: running[0])
    monkeypatch.setattr(replay, '_run_session', lambda *args, **kwargs: pytest.fail('replayed'))
    app.start_recording(report)
    wait(app)
    assert (app.status, app.error, app.data) == (replay.STEAMVR_MESSAGE, True, None)
    look, _ = app.first_look
    assert look.headline == HEADLINE and app.tab == 'Overview'
    found = first_look.card(app)
    assert found.tag == 'First look' and found.rating == v.PROBLEM and 'Exit SteamVR, then run it' in found.lines[-1]
    assert [action.label for action in found.actions] == ['Run the full check']
    texts = shown(monkeypatch)
    with frames(app, details=False) as render:
        render()
        assert HEADLINE in texts and not app.draw_failures
        # SteamVR is closed and the button runs the same recording again. Now lhtool.exe is missing.
        running[0] = False
        monkeypatch.setattr(replay, '_lhtool_candidates', lambda: [])
        press(render, 'Run the full check')
        assert app.busy and app.first_look[0] == look  # the page keeps its answer
        wait(app)
        assert app.status == replay.APP_MISSING_LHTOOL and app.first_look[0] == look
        picked = []
        monkeypatch.setattr(app, 'pick_lhtool', lambda: picked.append(1))
        press(render, 'Choose replay tool...')
        assert picked and not app.draw_failures
        app.tab = 'Home'
        texts.clear()
        render()
        assert 'First look, from the live log: ' + HEADLINE in texts
        press(render, 'Show the first look')
        assert app.tab == 'Overview'


def test_the_first_look_shows_during_the_replay_and_the_report_replaces_it(app, report, monkeypatch, demo_run_copy):
    ready, release = Event(), Event()

    def run_all(source, out, *args, **kwargs):
        ready.set()
        assert release.wait(30)
        return demo_run_copy(out)

    monkeypatch.setattr(cli, 'run_all', run_all)
    app.start_recording(report)
    assert ready.wait(30)
    try:
        assert app.first_look[0].headline == HEADLINE and app.busy
        found = first_look.card(app)
        assert found.actions == () and found.lines[-1] == first_look.RUNNING
        with frames(app, details=False) as render:
            for app.tab in ('Overview', 'Home', 'Timeline'):
                render()
            assert not app.draw_failures
    finally:
        release.set()
    wait(app)
    assert app.data and app.first_look is None and app.status == 'Reports ready'


def test_cancel_keeps_the_first_look(app, report, monkeypatch):
    ready = Event()

    def run_all(source, out, anonymize, progress, cancel, **kwargs):
        ready.set()
        while True:
            replay.check_cancel(cancel)

    monkeypatch.setattr(cli, 'run_all', run_all)
    app.start_recording(report)
    assert ready.wait(30)
    app._cancel_job()
    wait(app)
    assert app.status == 'Cancelled' and app.first_look[0].headline == HEADLINE
    assert first_look.card(app).lines[-1].startswith('You cancelled the full check.')


def test_a_full_check_that_failed_is_not_one_that_waits(app, report, monkeypatch):
    def run_all(*args, **kwargs):
        raise ValueError('damaged')

    monkeypatch.setattr(cli, 'run_all', run_all)
    app.start_recording(report)
    wait(app)
    assert app.error and app.status not in first_look.NEXT and app.first_look[0].headline == HEADLINE
    assert first_look.card(app).lines[-1] == 'The full check did not finish. The reason is below.'
    texts = shown(monkeypatch)
    for size in ((1200, 735), (420, 300)):
        for more in (False, True):
            texts.clear()
            with frames(app, size, details=more) as render:
                app.tab = 'Overview'
                render()
            assert app.status in texts and not app.draw_failures
    app.status, app.error = 'Ready', False
    assert first_look.card(app).lines[-1] == first_look.WAITING


def test_the_picture_shows_losses_and_disconnects(tmp_path, monkeypatch):
    strips = []
    monkeypatch.setattr(first_look.pictures, 'strip', lambda *args: strips.append(args))
    for rows, events, note in (
            ((), [], 'No interruptions'),
            ((off(FOOT, 700, 57),), [(100, 157, True)], '1 disconnect'),
            ((lost(FOOT, 800, 2), lost(FOOT, 700, 1), lost(WAIST, 650, 1), off(FOOT, 900, 9), off(WAIST, 1000, 9)),
             [(50, 51, False), (400, 409, False), (100, 101, True), (200, 202, True), (300, 309, True)],
             '3 interruptions, 2 disconnects'),
            ((lost(FOOT, 800, 2), lost(WAIST, 650, .5)), [(50, 50.5, False), (200, 202, True)],
             '1 interruption, and 1 on another device'),
            ((lost(FOOT, 800, 2), lost(WAIST, 650, .5), lost(WAIST, 700, .5)), [(50, 50.5, False), (100, 100.5, False), (200, 202, True)],
             '1 interruption, and 2 on other devices')):
        first_look._picture(core.read(made.report(tmp_path / 'a.zip', session(recorded(600, 1200), *rows))))
        assert strips.pop() == (600., events, note)


def test_cancel_during_the_first_look_shows_none(app, report, monkeypatch):
    def slow(source, **options):
        app.cancel.set()
        replay.check_cancel(replay.worker_cancel.get())

    noted = []
    monkeypatch.setattr(first_look.safety, 'record', lambda *args: noted.append(args))
    monkeypatch.setattr(core, 'read', slow)
    monkeypatch.setattr(cli, 'run_all', lambda *args, **kwargs: pytest.fail('started after Cancel'))
    app.start_recording(report)
    wait(app)
    assert app.status == 'Cancelled' and app.first_look is None and noted == []


def test_cancel_while_the_log_is_read_again_keeps_the_first_look(app, report, monkeypatch):
    monkeypatch.setattr(replay, '_vrserver_running', lambda: True)
    app.start_recording(report)
    wait(app)
    before = app.first_look
    assert before[0].headline == HEADLINE

    def slow(source, **options):
        app._cancel_job()
        replay.check_cancel(replay.worker_cancel.get())

    monkeypatch.setattr(core, 'read', slow)
    with frames(app, details=False) as render:
        press(render, 'Run the full check')
        wait(app)
        assert app.status == 'Cancelled' and app.first_look is before
        started = []
        app.first_look = before[0], lambda: started.append(1)
        press(render, 'Run the full check')  # and there is still a way on
    assert started == [1] and not app.draw_failures


@pytest.fixture
def unnamed(tmp_path):
    """A report whose log does not say when it was recorded. A long interruption came before that."""
    recording = name(720, True)
    return made.report(tmp_path / 'openhouse-report-20000102-211201-1.zip', session(lost(FOOT, 450, 95)),
                       recording=recording, data=made.capture(120), notes=made.info(721, recording))


OUTSIDE = ('A long tracking interruption is not in this recording. It happened at 21:07-21:09. '
           'The recording covers 21:10-21:12.')


@pytest.mark.parametrize('ending', ['replaying', 'cancelled', 'refused'])
def test_a_first_look_that_was_too_quick_is_replaced_by_the_whole_one(app, unnamed, monkeypatch, ending):
    """On a busy PC the recording is not measured in time. That may change when the answer comes, never the answer."""
    ready, release, read, later = Event(), Event(), core.read, Event()

    def run_all(source, out, anonymize, progress, cancel, **kwargs):
        ready.set()
        while not release.wait(.01):
            replay.check_cancel(cancel)
        raise ValueError('damaged')

    def whole(source, *, late=None, **options):
        if late is None:
            assert later.wait(30)
        return read(source, late=late, **options)

    monkeypatch.setattr(core, 'SCAN_S', -1)
    monkeypatch.setattr(core, 'read', whole)
    if ending == 'refused':
        monkeypatch.setattr(replay, '_vrserver_running', lambda: True)
    else:
        monkeypatch.setattr(cli, 'run_all', run_all)
    app.start_recording(unnamed)
    if ending == 'refused':
        wait(app)
    else:
        assert ready.wait(30)
    try:
        assert app.first_look[0].headline == f'{FOOT} lost tracking for 1 min 35 s in this SteamVR session.'
        assert core.STILL in first_look.card(app).lines
        if ending == 'cancelled':
            app._cancel_job()
            wait(app)
        later.set()
        wait(app, lambda: app.first_look[0].headline == OUTSIDE)
        assert core.STILL not in first_look.card(app).lines and app.looking is None
        assert [action.label for action in first_look.card(app).actions] == (
            [] if ending == 'replaying' else ['Run the full check'])
    finally:
        later.set()
        release.set()
    wait(app)


@pytest.mark.parametrize('reading', ['done', 'running'])
def test_another_full_check_keeps_the_answer_that_is_there(app, unnamed, monkeypatch, reading):
    """The normal way after "Exit SteamVR, then run it". The headline went back to the unfinished one."""
    read, whole_reads, later = core.read, [], Event()

    def whole(source, *, late=None, **options):
        if late is None:
            whole_reads.append(source)
            assert later.wait(30)
        return read(source, late=late, **options)

    monkeypatch.setattr(core, 'SCAN_S', -1)
    monkeypatch.setattr(core, 'read', whole)
    monkeypatch.setattr(replay, '_vrserver_running', lambda: True)
    app.start_recording(unnamed)
    wait(app)
    quick = app.first_look
    assert core.STILL in quick[0].lines
    if reading == 'done':
        later.set()
        wait(app, lambda: app.first_look[0].headline == OUTSIDE)
    before = app.first_look
    with frames(app, details=False) as render:
        press(render, 'Run the full check')
        assert app.first_look is before
        wait(app)
        assert app.first_look is before and app.status == replay.STEAMVR_MESSAGE
        later.set()
        wait(app, lambda: app.first_look[0].headline == OUTSIDE)
        assert len(whole_reads) == 1 and app.looking is None and not app.draw_failures
    # Another recording still gets its own.
    monkeypatch.setattr(core, 'read', read)
    app.start_recording(unnamed)
    wait(app)
    assert app.first_look is not before
    wait(app, lambda: app.first_look[0].headline == OUTSIDE)


def test_a_late_answer_never_comes_back_over_a_report(app, unnamed, monkeypatch, demo_run_copy):
    read, later, stopped = core.read, Event(), []

    def whole(source, *, late=None, **options):
        if late is None:
            assert later.wait(30)
            try:
                replay.check_cancel(replay.worker_cancel.get())
            except replay.RunCancelled:
                stopped.append(1)
                raise
        return read(source, late=late, **options)

    monkeypatch.setattr(core, 'SCAN_S', -1)
    monkeypatch.setattr(core, 'read', whole)
    monkeypatch.setattr(cli, 'run_all', lambda source, out, *args, **kwargs: demo_run_copy(out))
    app.start_recording(unnamed)
    wait(app)
    assert app.data and app.first_look is None
    late = object()
    app.events.put(('first_look', (late, ('look', None), unnamed)))  # one that was finished as the report came
    app.poll()
    later.set()
    wait(app, lambda: stopped)
    app.poll()
    assert app.first_look is None and app.data and app.status == 'Reports ready'


def test_a_failing_first_look_never_stops_the_full_check(app, report, monkeypatch, demo_run_copy):
    monkeypatch.setattr(core, 'read', lambda *args, **options: 1 / 0)
    monkeypatch.setattr(cli, 'run_all', lambda source, out, *args, **kwargs: demo_run_copy(out))
    app.start_recording(report)
    wait(app)
    assert app.data and not app.error and app.first_look is None
    assert 'first look' in details()


def test_another_recording_takes_the_first_look_away(app, report, tmp_path, monkeypatch):
    monkeypatch.setattr(replay, '_vrserver_running', lambda: True)
    app.start_recording(report)
    wait(app)
    assert app.first_look
    app.start_recording(made.report(tmp_path / 'other.zip'))  # no log in it
    wait(app)
    assert app.first_look is None and app.status == replay.STEAMVR_MESSAGE


def test_hidden_ids_stay_hidden(app, report, monkeypatch):
    app.anonymize = True
    monkeypatch.setattr(replay, '_vrserver_running', lambda: True)
    app.start_recording(report)
    wait(app)
    app.newest = newest.Newest(report.with_name('openhouse-report-20000102-215500-1.zip'), datetime(2000, 1, 2, 21, 55))
    texts = shown(monkeypatch)
    labels = []
    monkeypatch.setattr(first_look.pictures, 'label', lambda draw, x, y, text, *args, **kwargs: labels.append(text))
    for more in (False, True):
        with frames(app, details=more) as render:
            for app.tab in ('Overview', 'Home'):
                render()
    text = ' '.join((*texts, *labels, app.status))
    assert 'One device lost tracking' in text and 'Your newest recording' in text
    assert 'LHR-' not in text and '21:' not in text and 'openhouse-report-2000' not in text


@pytest.mark.parametrize('size,scale', [((1200, 735), 1), ((820, 500), 1), ((820, 500), 2), ((2400, 1470), 2)])
@pytest.mark.parametrize('more', [False, True])
def test_every_window_size(app, report, size, scale, more):
    look = core.read(report)
    app.newest = newest.Newest(report, datetime(2000, 1, 2, 21, 43, 12))
    with frames(app, size, scale, details=more) as render:
        for found in (look, changed(look, events=(), headline='No device lost tracking while you recorded.', duration=0.)):
            app.first_look = found, lambda: None
            for app.status, app.error in ((replay.STEAMVR_MESSAGE, True), (replay.APP_MISSING_LHTOOL, True), ('Other', True),
                                          ('Cancelled', False)):
                for app.tab in ('Overview', 'Home'):
                    render()
                    assert not app.draw_failures


def tile(monkeypatch, render, app):
    """Click the offer on the start page."""
    real = imgui.button
    monkeypatch.setattr(imgui, 'button', lambda label, *args: real(label, *args) or label == '##Newest recording')
    render()
    monkeypatch.setattr(imgui, 'button', real)


def test_home_offers_the_newest_recording_and_only_a_click_opens_it(tmp_path, app, report, monkeypatch):
    started = []
    monkeypatch.setattr(app, 'start_recording', started.append)
    app.bug_reports = tmp_path
    with frames(app) as render:
        render()
        assert app.newest is None and app.newest_due == 0  # a test or a demo never looks into the folder
        app.settings = tmp_path / 'settings.json'
        render()
        wait(app, lambda: app.newest is not None)
        assert app.newest.path == report and first_look._said(app).startswith('Your newest recording, saved ')
        for _ in range(3):
            render()
        assert started == []
        app.dialog = type('Dialog', (), dict(ready=lambda self, _: False))()
        tile(monkeypatch, render, app)
        assert started == []  # not beside an open file dialog
        app.dialog = None
        tile(monkeypatch, render, app)
        assert started == [report] and not app.draw_failures


def test_home_waits_for_a_recording_that_is_still_being_saved(app, report, monkeypatch):
    app.newest = newest.Newest(report, datetime(2000, 1, 2, 21, 43), ready=False)
    monkeypatch.setattr(app, 'start_recording', lambda path: pytest.fail('opened too early'))
    texts = shown(monkeypatch)
    with frames(app) as render:
        tile(monkeypatch, render, app)
    assert any(text.startswith('openhouse is still saving your newest recording.') for text in texts)


def test_an_open_report_offers_only_another_file(tmp_path, app, report, monkeypatch, demo_copy):
    app.load(demo_copy(tmp_path / 'demo'))
    app.newest = newest.Newest(report, datetime(2000, 1, 2, 21, 43, 12))
    label = first_look._said(app)
    started = []
    monkeypatch.setattr(app, 'start_recording', started.append)
    app.tab = 'Home'
    with frames(app) as render:
        app.result = changed(app.result, synthetic=False, source=report.with_name('older.zip'))
        press(render, label)
        assert started == [report]
        for source in (report, replay.Inputs(tmp_path / 'x.lhraw', tmp_path / 'roommap.json', archive=report)):
            app.result = changed(app.result, source=source)
            with pytest.raises(AssertionError, match='newest'):
                press(render, label)
        app.result = changed(app.result, synthetic=True, source=None)  # the guide says to try the demo first
        press(render, label)
        assert started == [report, report]
        assert not app.draw_failures


def test_opening_the_newest_recording_beside_a_report(tmp_path, app, report, monkeypatch, demo_copy):
    """With the real start_recording. The page was in the middle of drawing the report that this closes."""
    monkeypatch.setattr(replay, '_vrserver_running', lambda: True)
    app.load(demo_copy(tmp_path / 'demo'))
    app.newest = newest.Newest(report, datetime(2000, 1, 2, 21, 43, 12))
    with frames(app) as render:
        app.tab = 'Home'
        press(render, first_look._said(app))
        assert app.busy and app.data is None and app.tab == 'Overview' and not app.error
        render()
        wait(app)
        render()
    assert not app.draw_failures and app.first_look[0].headline == HEADLINE and app.looked_at == report
    assert 'AttributeError' not in details()


def test_a_page_keeps_its_report_until_it_is_drawn(tmp_path, app, report, monkeypatch, demo_copy):
    """Any button of any page may start an analysis. Here the first one of each page does."""
    monkeypatch.setattr(replay, '_vrserver_running', lambda: True)
    result = demo_copy(tmp_path / 'demo')
    button, tried = imgui.button, set()
    with frames(app) as render:
        for start in (lambda: app.start_recording(report), app.start_demo):
            for tab in panels.TABS:
                app.load(result)
                app.tab, pressed = tab, []

                def first(label, *args):
                    if not pressed and imgui.get_current_context().current_window.name.find('page-') >= 0:
                        pressed.append(app.data)
                        start()
                        assert app.data is pressed[0] and app.data
                    return button(label, *args)

                with monkeypatch.context() as patch:
                    patch.setattr(imgui, 'button', first)
                    render()
                assert not app.draw_failures, tab
                assert app.busy == (app.data is None) == bool(pressed), tab
                tried.update([tab] * len(pressed))
                app.cancel.set()
                wait(app)
                assert not app.draw_failures, tab
    assert tried >= {'Home', 'Overview', 'Timeline', 'Base stations', 'Body', 'Wireless loss', 'Another version', 'Replay settings'}


def test_a_folder_that_cannot_be_read_is_no_error_on_home(app, tmp_path, monkeypatch):
    app.settings, app.bug_reports = tmp_path / 'settings.json', tmp_path
    called = Event()

    def broken(*args):
        called.set()
        raise RuntimeError('PrivateName')

    monkeypatch.setattr(newest, 'find', broken)
    with frames(app) as render:
        render()
        assert called.wait(10)
        render()
    assert not app.error and app.newest is None


def test_the_first_look_page_has_no_name_in_the_side_bar_or_tabs():
    assert 'First look' not in panels.TABS and 'First look' not in finding.PAGES
    assert name(600).startswith('recording-2000') and isinstance(App, type)


@pytest.mark.parametrize('found_by', ['choosing', 'searching'])
def test_a_replay_tool_ends_the_message_that_there_was_none(tmp_path, app, report, monkeypatch, found_by):
    from walkthrough import app as package  # noqa: F401

    monkeypatch.setattr(replay, '_vrserver_running', lambda: False)
    monkeypatch.setattr(replay, '_lhtool_candidates', lambda: [])
    app.start_recording(report)
    wait(app)
    wait(app, lambda: not app.tool_pending)
    assert app.status == replay.APP_MISSING_LHTOOL and app.error
    tool = tmp_path / 'lhtool.exe'
    tool.write_bytes(b'MZ')
    if found_by == 'choosing':
        app.choose_lhtool(tool)
    else:
        app._apply_tool((True, (None, 'Replay tool: none', None)))
        assert app.status == replay.APP_MISSING_LHTOOL  # still none
        app._apply_tool((True, (tool, 'Replay tool (found): 1.0', None)))
    assert app.status == 'Ready' and not app.error
    card = first_look.card(app)
    assert card.lines[-1] == first_look.WAITING and [action.label for action in card.actions] == ['Run the full check']


def test_choosing_a_tool_keeps_another_message(tmp_path, app, report, monkeypatch):
    monkeypatch.setattr(replay, '_vrserver_running', lambda: True)
    app.start_recording(report)
    wait(app)
    tool = tmp_path / 'lhtool.exe'
    tool.write_bytes(b'MZ')
    app.choose_lhtool(tool)
    assert app.status == replay.STEAMVR_MESSAGE and app.error


def test_a_page_that_needs_the_report_offers_the_full_check(app, report, monkeypatch):
    monkeypatch.setattr(replay, '_vrserver_running', lambda: True)
    app.start_recording(report)
    wait(app)
    started = []
    app.first_look = app.first_look[0], lambda: started.append(1)
    texts = shown(monkeypatch)
    with frames(app) as render:
        app.tab = 'Base stations'
        render()
        assert 'Run the full check to see this page.' in texts and not any('Open a recording on Home' in text for text in texts)
        press(render, 'Run the full check')
    assert started == [1] and not app.draw_failures


def test_home_does_not_offer_the_recording_that_is_open(app, report, monkeypatch):
    monkeypatch.setattr(replay, '_vrserver_running', lambda: True)
    labels = []
    monkeypatch.setattr(first_look.pictures, 'label', lambda draw, x, y, text, *args, **kwargs: labels.append(text))
    app.newest = newest.Newest(report, datetime(2000, 1, 2, 21, 43, 12))
    with frames(app) as render:
        app.tab = 'Home'
        render()
        assert any('Your newest recording' in text for text in labels)
        app.start_recording(report)
        wait(app)
        for source in (report, [report], str(report)):
            app.looked_at, app.tab = source, 'Home'
            labels.clear()
            render()
            assert app.first_look and not any('Your newest recording' in text for text in labels)
        app.newest = newest.Newest(report.with_name('openhouse-report-20000102-220000-1.zip'), datetime(2000, 1, 2, 22))
        render()
        assert any('Your newest recording' in text for text in labels)
