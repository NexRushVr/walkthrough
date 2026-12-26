"""Exercise desktop controls at a small window size and high display scale."""

from dataclasses import replace
import sys
from types import SimpleNamespace

import pytest

pytest.importorskip('imgui_bundle')
from imgui_bundle import imgui, portable_file_dialogs

from test_app_safety import press
from test_app_smoke import wait_for_worker
from test_first_use import app, demo, screen, widgets
from walkthrough import trim


@pytest.fixture
def expanded(monkeypatch):
    header = imgui.collapsing_header

    def expand(*args, **kwargs):
        imgui.set_next_item_open(True)
        return header(*args, **kwargs)

    monkeypatch.setattr(imgui, 'collapsing_header', expand)


@pytest.fixture
def timeline(app, demo, tmp_path, expanded):
    app.load(replace(demo, source=tmp_path / 'dance.lhraw', synthetic=False, anonymized=False))
    app.data.body['inputs'] = {'recording': {'sha256': 'a' * 64}, 'source_room': {'sha256': 'b' * 64}}
    app.navigate('Timeline')
    return app


def dialog(value):
    return SimpleNamespace(ready=lambda _: True, result=lambda: value)


def test_custom_clip(timeline, tmp_path, monkeypatch, widgets):
    app = timeline
    result = app.result
    calls = []

    def save(source, target, **kwargs):
        calls.append((source, kwargs))
        target.write_bytes(b'clip')
        kwargs['announce']('Clip checked\nPrivate recording')
        return [target]

    monkeypatch.setattr(trim, 'trim', save)
    choices = iter(['', str(tmp_path)])
    monkeypatch.setattr(portable_file_dialogs, 'select_folder', lambda *_: dialog(next(choices)))
    with screen(app, (1280, 720), 1.5) as render:
        app.focus_time = 10.25
        press(render, 'Use this moment##start')
        app.focus_time = 9.
        press(render, 'Use this moment##end')
        render()
        assert widgets['Save custom clip'][4] < 1
        app.focus_time = 24.75
        press(render, 'Use this moment##end')
        press(render, 'Save custom clip')
        render()
        assert app.dialog is None and not app.busy and not calls
        assert not app.draw_failures
        for label in ('Use this moment##start', 'Use this moment##end', 'Save custom clip'):
            assert widgets[label][2] < 1280
        press(render, 'Save custom clip')
        render()
        wait_for_worker(app)
    (source, args), = calls
    assert app.result is result and source == result.source
    assert (args['start'], args['end']) == (10.25, 24.75)
    assert args['expected_recording'] == 'a' * 64 and args['expected_room'] == 'b' * 64 and not args['cancel']()
    assert not app.error and app.status == 'Saved clip-10.250-24.750.zip (0:10.25 to 0:24.75).'
    assert len(list(tmp_path.glob('*.zip'))) == 1
    app.load(result)
    assert app.clip_range is None


def test_displayed_end_and_untracked_range(timeline, tmp_path, monkeypatch, widgets):
    app = timeline
    app.data.activity['duration_s'] = 60.4327
    ends = []

    def save(source, target, **kwargs):
        ends.append(kwargs['end'])
        raise trim.NoTracking('private detail')

    monkeypatch.setattr(trim, 'trim', save)
    monkeypatch.setattr(portable_file_dialogs, 'select_folder', lambda *_: dialog(str(tmp_path)))
    with screen(app, (1280, 720), 1.5) as render:
        app.clip_range = 30., 60.44
        render()
        assert widgets['Save custom clip'][4] < 1
        app.clip_range = 30., 60.433
        press(render, 'Save custom clip')
        render()
        wait_for_worker(app)
    assert ends == [60.4327]
    assert app.error and app.status == 'No tracked positions in this range. Choose a longer clip.'
    assert not list(tmp_path.glob('clip-*'))


@pytest.mark.parametrize('outcome', ['ok', 'skipped', 'empty', 'cancel', 'error'])
def test_active_parts(timeline, tmp_path, monkeypatch, widgets, outcome):
    from walkthrough import replay

    app = timeline
    result = app.result
    app.replay_priority, app.use_saved = 'background', False
    calls = []

    def save(source, target, **kwargs):
        calls.append((source, kwargs))
        if outcome == 'empty':
            return []
        target.mkdir()
        part = target / 'active-001.zip'
        part.write_bytes(b'clip')
        if outcome == 'cancel':
            app.cancel.set()
            replay.check_cancel(kwargs['cancel'])
        if outcome == 'error':
            raise OSError('private detail')
        if outcome == 'skipped':
            kwargs['announce']('WARNING: 1 problem has no time.')
            kwargs['announce']('Skipped 1 part without tracked positions.')
        kwargs['announce']('Clip checked\nPrivate recording')
        return [part]

    monkeypatch.setattr(trim, 'trim', save)
    monkeypatch.setattr(portable_file_dialogs, 'select_folder', lambda *_: dialog(str(tmp_path)))
    with screen(app, (1280, 720), 1.5) as render:
        press(render, 'Save only the active parts')
        assert widgets['Save only the active parts'][2] < 1280 and not app.draw_failures
        render()
        wait_for_worker(app)
    (source, args), = calls
    assert source is result.source and args['active_only']
    assert args.get('start') is args.get('end') is None
    assert args['no_cache'] and args['replay_priority'] == 'background'
    assert args['expected_recording'] == 'a' * 64 and args['expected_room'] == 'b' * 64
    assert app.result is result and 'private detail' not in app.status
    assert (tmp_path / 'active-parts').exists() == (outcome in ('ok', 'skipped'))
    if outcome == 'skipped':
        assert app.status == ('Saved 1 private ZIP in active-parts. Some problems have no time on the recording. '
                              'Skipped 1 part without tracked positions.')
    elif outcome == 'ok':
        assert (tmp_path / 'active-parts' / 'active-001.zip').read_bytes() == b'clip'
        assert '1 private ZIP' in app.status
    elif outcome == 'empty':
        assert 'No active parts' in app.status
    elif outcome == 'cancel':
        assert app.status == 'Cancelled'
    else:
        assert app.error




@pytest.mark.parametrize('outcome', ['ok', 'locked', 'refresh_failed'])
def test_remove_report_link(app, expanded, tmp_path, widgets, monkeypatch, outcome):
    from walkthrough import catalog
    from walkthrough.app.sessions import Sessions

    folder = tmp_path / 'library'
    recording = tmp_path / 'recordings' / 'dance.lhraw'
    recording.parent.mkdir()
    recording.write_bytes(b'original')
    report = tmp_path / 'report'
    report.mkdir()
    page = report / 'notes.txt'
    page.write_bytes(b'keep')
    key = 'a' * 64
    copy = dict(source=str(recording), report=str(report), map_source='missing', map_sha256=None, build=None)
    with catalog.edit(folder) as entries:
        entries[key] = dict(capture_time=None, duration_s=60., devices=[], copies=[copy], map_mismatch=False)
    app.sessions = Sessions(folder)
    app.sessions.refresh()
    app.navigate('Sessions')

    def failed(*args, **kwargs):
        raise PermissionError('private detail')

    with screen(app, (1280, 720), 1.5) as render:
        press(render, 'Remove report link')
        render()
        assert any('Nothing is deleted from disk.' in label for label in widgets)
        press(render, 'Keep link')
        assert not app.busy and catalog.read(folder)[key]['copies'] == [copy]
        if outcome == 'locked':
            monkeypatch.setattr(catalog, 'unlink', failed)
        elif outcome == 'refresh_failed':
            monkeypatch.setattr(Sessions, '_read', failed)
        press(render, 'Remove report link')
        render()
        press(render, 'Remove link##confirm')
        for label in ('Keep link', 'Remove link##confirm'):
            x, y, right, bottom, _ = widgets[label]
            assert 0 <= x < right <= 1280 and 0 <= y < bottom <= 720
        wait_for_worker(app)
        assert not app.draw_failures
    assert recording.read_bytes() == b'original' and page.read_bytes() == b'keep'
    linked = 'report' in catalog.read(folder)[key]['copies'][0]
    assert linked == (outcome == 'locked')
    assert 'private detail' not in app.status
    if outcome == 'ok':
        assert not app.error and app.sessions.entries == catalog.read(folder)
        assert 'removed' in app.status
    elif outcome == 'locked':
        assert app.error and app.sessions.entries == catalog.read(folder)
    else:
        assert 'removed' in app.status and not app.sessions.entries and app.sessions.notice


def test_storage_totals(app, expanded, widgets, tmp_path, monkeypatch):
    from walkthrough import inventory, saved

    app.recordings = tmp_path / 'recordings'
    app.reports = tmp_path / 'reports'
    analyses = tmp_path / 'analyses'
    monkeypatch.setattr(saved, 'location', lambda: analyses)
    original = app.recordings / 'dance.lhraw'
    page = app.reports / 'session' / 'index.html'
    cache = analyses / 'entry' / 'cache.npz'
    for path, size in ((original, 2048), (page, 128), (cache, 4096)):
        path.parent.mkdir(parents=True)
        path.write_bytes(b'x' * size)
    seen = []
    files = inventory.files

    def observe(roots):
        seen.extend(roots)
        yield from files(roots)

    monkeypatch.setattr(inventory, 'files', observe)
    app.navigate('Replay settings')
    with screen(app, (1280, 720), 1.5) as render:
        assert not seen
        press(render, 'Check storage')
        wait_for_worker(app)
        render()
        assert seen == [app.recordings, app.reports, analyses]
        for text, size in [('Recordings', '2.0 KiB'), ('Reports', '128 B'), ('Saved analyses', '4.0 KiB')]:
            label = next(s for s in widgets if s.startswith(text) and size in s)
            assert widgets[label][2] < 1280 and str(tmp_path) not in label
        assert not app.draw_failures and not app.error
    assert [p.stat().st_size for p in (original, page, cache)] == [2048, 128, 4096]


@pytest.mark.parametrize('cancel', [True, False])
def test_storage_cancel_or_unreadable(app, expanded, widgets, tmp_path, monkeypatch, cancel):
    from walkthrough import inventory, saved

    app.reports = tmp_path / 'reports'
    app.recordings = tmp_path / 'missing'
    app.reports.mkdir()
    monkeypatch.setattr(saved, 'location', lambda: tmp_path / 'empty')

    def failed(roots):
        if cancel:
            app.cancel.set()
            return []
        raise PermissionError('private detail')

    monkeypatch.setattr(inventory, 'files', failed)
    app.navigate('Replay settings')
    with screen(app, (1280, 720), 1.5) as render:
        press(render, 'Check storage')
        wait_for_worker(app)
        render()
        if cancel:
            assert app.status == 'Cancelled' and app.storage is None
        else:
            assert app.error and 'private detail' not in app.status
            assert any(s.startswith('Reports') and 'Unavailable' in s for s in widgets)
            assert any(s.startswith('Recordings') and '0 B' in s for s in widgets)
        assert not app.draw_failures


@pytest.fixture
def no_report_windows(monkeypatch):
    # Other desktop tests may have left a simulated browser window in the process.
    if share := sys.modules.get('walkthrough.app.share'):
        monkeypatch.setattr(share, '_views', [])


def test_restart_view_in_both_directions(monkeypatch, widgets, demo, tmp_path, no_report_windows):
    from walkthrough import report
    from walkthrough.app import main, safety

    secret = 'LHR-ABCDEF01'
    original = replace(demo, synthetic=False, source=tmp_path / secret)
    launched = []
    hooks = safety.Hooks()

    def run_view(controller):
        assert controller is hooks.app
        assert len(launched) < 3
        assert controller.anonymize == (len(launched) == 1)
        assert controller.result is controller.data is controller.sessions is None
        assert controller._radio is controller.shared_path is None
        assert not controller.search and not controller.checks and controller.tab == 'Home'
        if launched:
            assert controller.reflections == tmp_path / secret and controller.scratch == tmp_path / 'fast'
            assert controller.lhtool == tmp_path / 'other.exe'
            old = launched[-1]
            assert old.cancel.is_set() and old.result is old.data is None
            old.events.put(('background', secret))
            assert old.events is not controller.events
        launched.append(controller)
        if len(launched) == 3:
            return
        if not controller.anonymize:
            controller.load(original)
            controller.tool_info = controller.search = controller.status = secret
            controller.reflections = controller.shared_path = tmp_path / secret
            controller.scratch, controller.lhtool = tmp_path / 'fast', tmp_path / 'other.exe'
            controller.checks.append(secret)
            controller.radio.error = secret
        else:
            controller.load(original)
            assert controller.error and controller.result is controller.data is None
        widgets.clear()
        controller.navigate('Replay settings')
        with screen(controller, (1280, 720), 1.5) as render:
            render()
            label = 'Hide device IDs and locations'
            x, y, right, bottom, _ = widgets[label]
            assert 0 <= x < right <= 1280 and 0 <= y < bottom <= 720
            press(render, label)
            render()
            press(render, 'Cancel##privacy')
            assert controller.restart_anonymous is None
            if not controller.anonymize:
                assert controller.result is original
            else:
                assert secret not in ' '.join(widgets)
            press(render, label)
            render()
            action = 'Restart with IDs visible' if controller.anonymize else 'Restart in anonymous mode'
            press(render, action)
            assert controller.restart_anonymous == (not controller.anonymize)
            assert controller.result is controller.data is None and not controller.draw_failures
            assert widgets[action][2] <= 1280 and widgets[action][3] <= 720

    monkeypatch.setattr(report, 'lower_priority', lambda: None)
    monkeypatch.setattr(main.App, 'start_tool_check', lambda self: None)
    monkeypatch.setattr(main, '_run_window', run_view)
    assert main._launch([], hooks) == 0
    assert len(launched) == 3


def test_privacy_waits_for_open_report_and_workers(app, widgets, monkeypatch):
    pytest.importorskip('websocket')
    from walkthrough.app import share

    checked = []
    monkeypatch.setattr(share, 'close_views_in_background', lambda: checked.append(True))
    monkeypatch.setattr(share, '_views', [object()])
    app.navigate('Replay settings')
    with screen(app, (1280, 720), 1.5) as render:
        press(render, 'Hide device IDs and locations')
        render()
        assert any('Close the report' in label for label in widgets)
        assert 'Restart in anonymous mode' not in widgets
        press(render, 'Check again')
        assert checked and app.restart_anonymous is None
        share._views.clear()
        app.queued = ['dance.lhraw']
        render()
        assert app.restart_anonymous is None and 'Restart in anonymous mode' not in widgets
        app.queued = None
        app.radio.watch = object()
        render()
        assert 'Restart in anonymous mode' not in widgets
        app.radio.watch = None
        press(render, 'Cancel##privacy')
        assert not app.anonymize and not app.draw_failures


@pytest.mark.parametrize('anonymous', [False, True])
def test_original_room_map_button(app, demo, widgets, tmp_path, monkeypatch, anonymous):
    from walkthrough import replay

    recording, room = tmp_path / 'dance.lhraw.gz', tmp_path / 'dance-room.json'
    room.write_text('{"rooms": [{"bases": []}]}')
    choices, opened = iter([[], [str(room)], [str(room)]]), []
    monkeypatch.setattr(portable_file_dialogs, 'open_file', lambda *_: dialog(next(choices)))
    monkeypatch.setattr(app, 'start_recording', lambda path, **options: opened.append((path, options)))
    own = replace(demo, source=None if anonymous else recording, synthetic=False, anonymized=anonymous)
    label = 'Choose the original room map'

    def show(result):
        app.load(result)
        app.navigate('Overview')
        widgets.clear()
        render()

    app.anonymize = anonymous
    with screen(app, (1280, 720), 1.5) as render:
        show(own)
        assert label not in widgets
        show(replace(own, room_note=replay.SAVED_ROOM_NOTE))
        assert (label in widgets) == (not anonymous)
        if not anonymous:
            x, y, right, bottom, _ = widgets[label]
            assert 0 <= x < right <= 1280 and 0 <= y < bottom <= 720
            press(render, label)
            render()
            assert not opened and app.dialog is None
            press(render, label)
            render()
            # A clip's ZIP has its own room map.
            show(replace(own, source=tmp_path / 'clip.zip', room_note=replay.CLIP_ROOM_NOTE))
            assert label not in widgets
            # A pair chosen earlier still leads to the same recording.
            show(replace(own, source=replay.Inputs(recording, room, None), room_note=replay.SAVED_ROOM_NOTE))
            press(render, label)
            render()
        assert not app.draw_failures
    assert opened == ([] if anonymous else [(recording, {'room': room})] * 2)


@pytest.mark.parametrize('content', ['[1]', '{"hello": 1}', 'text', None])
def test_wrong_room_map_keeps_the_report(app, demo, tmp_path, monkeypatch, content):
    from walkthrough import replay

    room = tmp_path / 'other.json'
    if content is not None:
        room.write_text(content)
    monkeypatch.setattr(app, 'start_recording', lambda *_, **__: pytest.fail('The open report would close.'))
    app.load(replace(demo, source=tmp_path / 'dance.lhraw', synthetic=False, anonymized=False,
                     room_note=replay.SAVED_ROOM_NOTE))
    result = app.result
    monkeypatch.setattr(portable_file_dialogs, 'open_file', lambda *_: dialog([str(room)]))
    app.pick_room()
    app.dialog_action(room)
    assert app.result is result and app.error
    assert app.status.startswith('Not a usable room map.') and str(tmp_path) not in app.status


def test_chosen_room_map_is_replayed(app, tmp_path, monkeypatch):
    from walkthrough import cli, replay

    recording, room = tmp_path / 'dance.lhraw', tmp_path / 'dance-room.json'
    recording.touch()
    room.touch()
    calls = []

    def analyze(inputs, *args, **kwargs):
        calls.append(inputs)
        raise replay.RunCancelled()

    monkeypatch.setattr(cli, 'run_all', analyze)
    app.start_recording(recording, room=room)
    wait_for_worker(app)
    pair, = calls
    assert pair.recording == recording and pair.room == room and pair.room_note is None
    app.start_recording(recording, room=tmp_path / 'missing.json')
    wait_for_worker(app)
    assert app.error and len(calls) == 1 and 'room map' in app.status


def test_hidden_view_can_still_choose_files(app, tmp_path, monkeypatch):
    app.anonymize = True
    app.bug_reports = tmp_path
    shown = []
    monkeypatch.setattr(portable_file_dialogs, 'open_file', lambda *args: shown.append(args) or dialog([]))
    app.pick_recording()
    assert shown and not app.error
