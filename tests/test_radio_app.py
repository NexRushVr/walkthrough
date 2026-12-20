"""Radio over time tab: every control, the worker, the watch thread and anonymous text."""

import json
from pathlib import Path
import re
from threading import Event, current_thread
from time import monotonic, sleep
import zipfile

import pytest

from radio_fixture import A, B, C, TELEMETRY

pytest.importorskip('imgui_bundle')

LINES = TELEMETRY.splitlines(keepends=True)
PRIVATE = re.compile(r'OHDG-|DEADBEEF|20\d\d-\d\d-\d\d|\d\d:\d\d:\d\d|[A-Za-z]:\\|pytest-of')


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from walkthrough.app.main import App

    monkeypatch.setenv('APPDATA', str(tmp_path / 'roaming'))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path / 'home'))
    (tmp_path / 'local').mkdir()
    (tmp_path / 'scratch').mkdir()
    app = App(tmp_path / 'reports', tmp_path / 'scratch')
    app.tab = 'Radio over time'
    app.expanded.add(app.tab)  # these tests read the full page
    yield app
    from walkthrough.app import radio

    radio.stop_watch(app)


def openhouse_log(tmp_path, text=TELEMETRY):
    folder = tmp_path / 'local' / 'openhouse' / 'logs'
    folder.mkdir(parents=True, exist_ok=True)
    (folder / 'openhouse.txt').write_text(text)
    return folder / 'openhouse.txt'


def busy_rows(count=25):
    """Enough day and evening readings for a suggestion: A measured on its own and one other channel."""
    row = LINES[1].replace('2449=off', '2429=0')
    return ''.join(row.replace('19:59:45', f'{hour}:{minute:02}:11') for hour in (12, 21) for minute in range(count))


def wait(app):
    deadline = monotonic() + 30
    while app.busy and monotonic() < deadline:
        app.poll()
        sleep(.01)
    assert not app.busy, 'the radio job did not finish'


def test_update_runs_on_the_worker_and_keeps_the_tab(tmp_path, app, monkeypatch):
    from walkthrough import radio_history

    openhouse_log(tmp_path)
    threads = []
    update = radio_history.update_history

    def record(*args, **kwargs):
        threads.append(current_thread().name)
        return update(*args, **kwargs)

    monkeypatch.setattr(radio_history, 'update_history', record)
    app.start_radio_update()
    assert app.busy
    wait(app)
    assert threads == ['walkthrough-worker']
    assert app.tab == 'Radio over time' and not app.error and app.status == 'Radio history ready'
    view = app.radio.view
    assert sorted(view.clock) == [A, B, C] and sorted(view.timeline) == [A, B, C]
    assert view.lines[0].startswith('Added 10 readings')
    assert radio_history.history_path().is_file()
    assert view.summary['receivers'][B]['sync_windows'] == 1


def test_update_failure_is_status_text_not_a_crash(tmp_path, app):
    from walkthrough import radio_history

    history = radio_history.history_path()
    history.parent.mkdir(parents=True)
    history.write_text('damaged\n')
    app.start_radio_update()
    wait(app)
    assert (app.status, app.error) == (radio_history.DAMAGED, True)
    assert app.radio.error == radio_history.DAMAGED and app.radio.view is None
    assert history.read_text() == 'damaged\n'


class Dialog:
    def __init__(self, paths):
        self.paths = paths

    def ready(self, _):
        return True

    def result(self):
        return [str(path) for path in self.paths]


def test_import_picks_several_logs_zips_and_watch_files(tmp_path, app, monkeypatch):
    from imgui_bundle import portable_file_dialogs
    from walkthrough import radio_history
    from walkthrough.app import radio

    report = tmp_path / 'report.zip'
    with zipfile.ZipFile(report, 'w') as archive:
        archive.writestr('logs/openhouse.txt', TELEMETRY)
    watch = tmp_path / 'watch.jsonl'
    with watch.open('w') as output:
        radio_history.write_header(output, 'room', radio_history.parse_line(LINES[0])['time'],
                                   radio_history.parse_line(LINES[-1])['time'], 'log')
        radio_history.write_row(output, radio_history.parse_line(LINES[1]))
    opened = []

    def open_file(title, folder, filters, options):
        opened.append((folder, filters, options))
        return Dialog([report, watch])

    monkeypatch.setattr(portable_file_dialogs, 'open_file', open_file)
    radio.pick_import(app)
    assert opened[0][1] == ['Logs, bug reports and watch files', '*.txt *.zip *.jsonl']
    assert opened[0][2] == portable_file_dialogs.opt.multiselect
    app.poll()  # the dialog answers: the import starts on the worker
    wait(app)
    assert app.radio.view.lines[0] == 'Imported 2 files.'
    assert len(radio_history.load_history()) == len(LINES)
    radio.pick_import(app)
    app.poll()
    wait(app)
    assert app.radio.view.lines[1].startswith('Added 0 readings')


@pytest.mark.parametrize('existing', ['empty', 'logs', 'older', 'newer'])
def test_cancel_during_import_encoding_saves_nothing(tmp_path, app, monkeypatch, existing):
    from walkthrough import radio_history

    if existing == 'logs':
        openhouse_log(tmp_path, LINES[1].replace('2026-01-05', '2026-01-01'))
    if existing in ('older', 'newer'):
        day = '2026-01-01' if existing == 'older' else '2026-01-10'
        radio_history.merge_history([radio_history.parse_line(LINES[1].replace('2026-01-05', day))])
    history = radio_history.history_path()
    before = history.read_bytes() if history.exists() else None
    log = tmp_path / 'import.txt'
    log.write_text(busy_rows())
    encode = radio_history.encode_row

    def cancel_in_last_batch(row):
        if row['type'] == 'channels' and row['time'].day == 5:
            app.cancel.set()
        return encode(row)

    monkeypatch.setattr(radio_history, 'encode_row', cancel_in_last_batch)
    app.start_radio_update([log])
    wait(app)
    assert app.status == 'Cancelled'
    assert (history.read_bytes() if history.exists() else None) == before


@pytest.mark.parametrize('write', ['_replace_history', '_append_history'])
@pytest.mark.parametrize('outcome', ['cancel', 'chart error'])
def test_import_reports_saved_count_after_write(tmp_path, app, monkeypatch, write, outcome):
    from walkthrough import radio_history

    app.anonymize = True
    if write == '_append_history':
        radio_history.merge_history([radio_history.parse_line(LINES[1].replace('2026-01-05', '2026-01-01'))])
    log = tmp_path / 'import.txt'
    log.write_text(busy_rows())
    save = getattr(radio_history, write)

    def finish(*args, **kwargs):
        if outcome == 'cancel':
            app.cancel.set()
        return save(*args, **kwargs)

    def fail(**kwargs):
        raise OSError()

    monkeypatch.setattr(radio_history, write, finish)
    if outcome == 'chart error':
        monkeypatch.setattr(radio_history, 'view_events', fail)
    app.start_radio_update([log])
    wait(app)
    assert len(radio_history.load_history()) == 50 + (write == '_append_history')
    assert 'Saved 50 new readings' in app.status and not PRIVATE.search(app.status)
    assert app.error == (outcome == 'chart error')
    assert app.radio.view is None and app.radio.saved_note == app.status


def test_bad_import_is_a_status_message(tmp_path, app, monkeypatch):
    from imgui_bundle import portable_file_dialogs
    from walkthrough import radio_history
    from walkthrough.app import radio

    bad = tmp_path / 'private-name.zip'
    bad.write_bytes(b'not a zip')
    monkeypatch.setattr(portable_file_dialogs, 'open_file', lambda *args: Dialog([bad]))
    radio.pick_import(app)
    app.poll()
    wait(app)
    assert (app.status, app.error) == (radio_history.BAD_ZIP, True)


def test_watch_toggle_saves_rows_and_stops(tmp_path, app, monkeypatch):
    from walkthrough import radio_history
    from walkthrough.app import radio

    log = openhouse_log(tmp_path, '')
    monkeypatch.setattr(radio, 'FLUSH_SECONDS', 0)
    monkeypatch.setattr(radio_history, '_now', lambda: radio_history.parse_line(LINES[0])['time'])
    primed = []
    tail = radio_history.LogTail

    class Primed(tail):
        def __init__(self, active):
            super().__init__(active)
            primed.append(True)

    monkeypatch.setattr(radio_history, 'LogTail', Primed)
    radio.toggle_watch(app)
    thread = app.radio.watch
    assert thread.is_alive() and thread.name == 'walkthrough-radio-watch' and not app.busy
    deadline = monotonic() + 10
    while not primed and monotonic() < deadline:
        sleep(.01)
    log.write_text(TELEMETRY)
    while app.radio.watch_added < len(LINES) and monotonic() < deadline:
        app.poll()
        sleep(.02)
    assert app.radio.watch_added == len(LINES) and 'saved so far' in app.radio.watch_note
    radio.toggle_watch(app)
    thread.join(5)
    assert not thread.is_alive()
    app.poll()
    assert app.radio.watch is None and app.radio.watch_note.startswith('Watch stopped.')
    assert len(radio_history.load_history()) == len(LINES)


def test_closing_the_app_stops_the_watch(tmp_path, app):
    pytest.importorskip('glfw')
    from walkthrough.app import radio
    from walkthrough.app.main import _run_window

    openhouse_log(tmp_path, '')
    radio.toggle_watch(app)
    thread = app.radio.watch
    _run_window(app, smoke=True)
    assert not thread.is_alive()


def test_report_button_writes_and_opens_the_page(tmp_path, app, monkeypatch):
    from walkthrough.app import radio, share

    openhouse_log(tmp_path)
    app.start_radio_update()
    wait(app)
    opened = []
    monkeypatch.setattr(share, 'open_page', lambda page, scratch, anchor='': opened.append(page))
    radio.open_report(app)
    wait(app)
    page, = opened
    assert page.name == 'radio_history.html' and page.is_relative_to(tmp_path / 'reports')
    assert A in page.read_text(encoding='utf-8') and app.status == 'Radio report opened'


def test_options_rebuild_the_charts(tmp_path, app):
    from walkthrough.app import radio

    openhouse_log(tmp_path)
    app.start_radio_update()
    wait(app)
    assert app.radio.view.timeline[B].data['bin_minutes'] == 5
    app.radio.bins = radio.BIN_LABELS.index('30 min')
    radio.rebuild(app)
    wait(app)
    assert app.radio.view.timeline[B].data['bin_minutes'] == 30
    app.radio.morning, app.radio.evening = 21, 20
    radio.rebuild(app)
    assert not app.busy and app.error and 'morning must come before the evening' in app.status
    app.radio.morning, app.radio.evening = 5, 22
    radio.rebuild(app)
    wait(app)
    assert not app.error and app.radio.view.summary['receivers'][B]['evening_readings'] == 0


def test_suggestion_and_copy_settings(tmp_path, app):
    from walkthrough.app import radio

    openhouse_log(tmp_path, busy_rows(3))
    app.start_radio_update()
    wait(app)
    reasons = app.radio.view.split['reasons']
    assert reasons['day'].startswith('Too little data') and reasons['evening'].startswith('Too little data')
    assert app.radio.view.settings == {}
    copied = []
    radio.copy_settings(app, 'day', copied.append)
    assert copied == []
    openhouse_log(tmp_path, busy_rows())
    radio.update(app)
    wait(app)
    assert set(app.radio.view.settings) == {'day', 'evening'}
    radio.copy_settings(app, 'day', copied.append)
    assert A in json.loads(copied[0])['doormanChannels']['dongles']
    assert 'keep them private' in app.status


def test_clear_needs_the_in_app_confirmation(tmp_path, app):
    from walkthrough import radio_history
    from walkthrough.app import radio

    openhouse_log(tmp_path)
    app.start_radio_update()
    wait(app)
    radio.request_clear(app)
    assert app.radio.confirm_clear and radio_history.history_path().exists() and not app.busy
    radio.clear(app)
    wait(app)
    assert not radio_history.history_path().exists() and app.radio.view is None
    assert app.status == 'Radio history cleared.' and not app.radio.confirm_clear


def _render(app, monkeypatch):
    """Render every tab offscreen and return the text the Radio over time tab drew."""
    pytest.importorskip('glfw')
    from imgui_bundle import imgui
    from walkthrough.app.main import _run_window

    texts = []
    for name in ('text_wrapped', 'text_unformatted', 'text_colored', 'text_disabled', 'set_tooltip',
                 'separator_text', 'button', 'radio_button'):
        original = getattr(imgui, name)

        def record(*args, _original=original, **kwargs):
            if app.tab == 'Radio over time':
                texts.extend(str(arg) for arg in args if isinstance(arg, str))
            return _original(*args, **kwargs)

        monkeypatch.setattr(imgui, name, record)
    combo = imgui.combo

    def record_combo(label, current, items, *args):
        if app.tab == 'Radio over time':
            texts.extend(items)
        return combo(label, current, items, *args)

    monkeypatch.setattr(imgui, 'combo', record_combo)
    _run_window(app, smoke=True)
    return '\n'.join(texts)


@pytest.mark.parametrize('anonymous', [False, True])
@pytest.mark.parametrize('timeline', [False, True])
def test_tab_draws_charts_health_and_suggestions(tmp_path, app, monkeypatch, anonymous, timeline):
    openhouse_log(tmp_path, busy_rows() + LINES[3])
    app.anonymize = anonymous
    app.start_radio_update()
    wait(app)
    app.radio.timeline = timeline
    text = _render(app, monkeypatch)
    assert not app.draw_failures
    assert 'Receiver history and timing problems' in text and 'Suggested channels' in text and 'Watch while playing' in text
    if anonymous:
        assert not PRIVATE.search(text), PRIVATE.search(text)
        assert 'Receiver A' in text and 'hidden in anonymous mode' in text
        assert 'Day 1 evening' in app.radio.view.timeline['Receiver A'].data['columns']
    else:
        assert A in text and 'Copy day settings' in text and '2026-01-05' in text


def test_tab_without_history_or_channel_rows(tmp_path, app, monkeypatch):
    text = _render(app, monkeypatch)
    assert 'Use Update from openhouse logs' in text and 'openhouse keeps only its last two logs' in text
    openhouse_log(tmp_path, LINES[0] + LINES[3])  # link and sync rows only: an older openhouse
    app.start_radio_update()
    wait(app)
    text = _render(app, monkeypatch)
    assert 'No Doorman channel rows in these logs' in text and 'Older and stock openhouse logs have none' in text
    assert 'No suggestion' in text


def test_desktop_launch_updates_the_history_on_its_own_thread(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import glfw

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from walkthrough import radio_history
    from walkthrough.app import main as desktop

    monkeypatch.setenv('APPDATA', str(tmp_path / 'roaming'))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))
    monkeypatch.setenv('TEMP', str(tmp_path))
    monkeypatch.setenv('TMP', str(tmp_path))
    monkeypatch.setattr(desktop.App, 'refresh_tool', lambda self: None)
    monkeypatch.setattr(desktop.App, 'start_tool_check', lambda self: None)
    openhouse_log(tmp_path)
    release, threads, seen = Event(), [], []
    update = radio_history.update_history

    def slow(*args, **kwargs):
        threads.append(current_thread().name)
        release.wait(10)
        return update(*args, **kwargs)

    monkeypatch.setattr(radio_history, 'update_history', slow)

    hint, swap = glfw.window_hint, glfw.swap_buffers
    monkeypatch.setattr(glfw, 'window_hint', lambda key, value: hint(key, False if key == glfw.VISIBLE else value))
    order = []
    start = desktop.App.start_radio_update

    def present(window):
        swap(window)
        order.append('frame')

    def launch(app, **kwargs):
        order.append('history')
        start(app, **kwargs)

    def loop(glfw, window, app, frame, active):
        frame()
        frame()
        # While the startup update runs, the worker is free: a recording or the demo can start at once.
        assert app.radio.loading is not None and not app.busy
        release.set()
        deadline = monotonic() + 30
        while app.radio.loading is not None and monotonic() < deadline:
            app.poll()
            sleep(.01)
        seen.append(app.radio.view)

    monkeypatch.setattr(glfw, 'swap_buffers', present)
    monkeypatch.setattr(desktop.App, 'start_radio_update', launch)
    monkeypatch.setattr(desktop.redraw, 'run', loop)
    assert desktop._launch([], SimpleNamespace()) == 0
    assert order == ['frame', 'history', 'frame']
    view, = seen
    assert sorted(view.clock) == [A, B, C] and threads == ['walkthrough-radio-startup']


@pytest.mark.parametrize('repeat_log', [False, True])
def test_unchanged_history_loaded_once(tmp_path, app, monkeypatch, repeat_log):
    from walkthrough import radio_history

    path = openhouse_log(tmp_path)
    radio_history.update_history()
    if not repeat_log:
        path.write_text('')
    reads = []
    load = radio_history.load_history

    def count(*args, **kwargs):
        reads.append(1)
        return load(*args, **kwargs)

    monkeypatch.setattr(radio_history, 'load_history', count)
    app.start_radio_update()
    wait(app)
    assert not app.error and len(app.radio.view.events) == 10
    assert len(reads) == 1


def test_a_drop_while_busy_waits_and_opens_next(tmp_path, app, monkeypatch):
    release = Event()
    started = []
    app._start(lambda progress, cancel: (release.wait(10), ('trimmed', 'done'))[1], keep_result=True)
    monkeypatch.setattr(app, 'start_recording', lambda paths: started.append(paths))
    app.drop(['recording.lhraw'])
    assert app.queued == ['recording.lhraw'] and started == []
    release.set()
    wait(app)
    assert started == [['recording.lhraw']] and app.queued is None
    app.dialog = object()
    app.drop(['other.lhraw'])
    assert app.error and 'Close the open file dialog' in app.status and started == [['recording.lhraw']]
    app.dialog = None


def test_update_refuses_morning_after_evening_and_headings_follow_the_data(tmp_path, app):
    from datetime import time

    openhouse_log(tmp_path, busy_rows())
    app.radio.morning, app.radio.evening = 7, 19
    app.start_radio_update()
    wait(app)
    assert (app.radio.view.morning, app.radio.view.evening) == (time(7), time(19))
    app.radio.morning, app.radio.evening = 20, 8  # sliders moved, nothing rebuilt yet
    app.start_radio_update()
    assert not app.busy and app.error and 'morning must come before the evening' in app.status
    assert (app.radio.view.morning, app.radio.view.evening) == (time(7), time(19))


def _receiver_rows(old=A):
    from test_radio_ambient import scan

    for index, serial in enumerate((A, B, C)):
        day = 0 if serial == old else 4
        row = scan(day * 86400, dongle=serial)
        yield row
        home = 31 << (5 * index)
        yield dict(type='channels', time=row['time'], dongle=serial, home=home, mask=home,
                   loss={str(2404 + index * 25): 5})


@pytest.mark.parametrize('anonymous', [False, True])
@pytest.mark.parametrize('field, charts', [('receiver', 'clock'), ('scanner', 'ambient')])
def test_period_keeps_selected_receiver(app, anonymous, field, charts):
    from walkthrough import radio_history
    from walkthrough.app import radio

    app.anonymize = anonymous
    radio_history.merge_history(list(_receiver_rows()))
    app.start_radio_update()
    wait(app)
    state = app.radio
    original = state.view.names.copy()
    setattr(state, field, 1)
    for days in (1, 90):
        state.days = days
        radio.rebuild(app)
        wait(app)
        assert not app.error
        label = sorted(getattr(state.view, charts))[getattr(state, field)]
        assert label == state.view.names[B] == original[B]
        assert state.view.names[C] == original[C]
        assert (A in state.view.names) == (days == 90)


@pytest.mark.parametrize('anonymous', [False, True])
def test_missing_receiver_returns_with_its_period(app, anonymous):
    from walkthrough import radio_history
    from walkthrough.app import radio

    app.anonymize = anonymous
    radio_history.merge_history(list(_receiver_rows(old=C)))
    app.start_radio_update()
    wait(app)
    state = app.radio
    state.receiver = state.scanner = 2
    for days in (1, 90):
        state.days = days
        radio.rebuild(app)
        wait(app)
        assert not app.error
    assert state.view.receivers[state.receiver] == state.view.names[C]
    assert sorted(state.view.ambient)[state.scanner] == state.view.names[C]


def test_anonymous_report_keeps_receiver_labels_after_period_change(app, monkeypatch):
    from walkthrough import radio_history
    from walkthrough.app import radio, share

    app.anonymize = True
    radio_history.merge_history(list(_receiver_rows()))
    app.start_radio_update()
    wait(app)
    original = app.radio.view.names.copy()
    app.radio.days = 1
    radio.rebuild(app)
    wait(app)
    pages = []
    monkeypatch.setattr(share, 'open_page', lambda page, scratch: pages.append(page))
    radio.open_report(app)
    wait(app)
    report = json.loads(pages[0].with_suffix('.json').read_text(encoding='utf-8'))
    for key in ('clock', 'ambient'):
        assert {chart['dongle'] for chart in report[key]} == {original[B], original[C]}


@pytest.mark.parametrize('anonymous', [False, True])
@pytest.mark.parametrize('days, label', [(1, '1 day'), (2, '2 days')])
def test_radio_report_uses_selected_period(app, monkeypatch, anonymous, days, label):
    from walkthrough import radio_history
    from walkthrough.app import radio, share

    app.anonymize = anonymous
    radio_history.merge_history(list(_receiver_rows()))
    app.radio.days = days
    app.start_radio_update()
    wait(app)
    assert app.radio.view.limited
    opened = []
    monkeypatch.setattr(share, 'open_page', lambda page, scratch: opened.append(page))
    radio.open_report(app)
    wait(app)
    page, = opened
    html = page.read_text(encoding='utf-8')
    assert f'Showing the newest {label}.' in html and 'newest 90 days' not in html
    if anonymous:
        assert B not in html and C not in html


@pytest.mark.parametrize('anonymous', [False, True])
def test_rebin_drops_summary_after_history_changes(tmp_path, app, anonymous):
    from walkthrough import radio_history
    from walkthrough.app import radio

    app.anonymize = anonymous
    openhouse_log(tmp_path, busy_rows())
    app.start_radio_update()
    wait(app)
    old = app.radio.view.lines[0]
    assert '50 readings' in old
    extra = radio_history.parse_line(LINES[1].replace('2026-01-05', '2026-01-15'))
    radio_history.merge_history([extra])
    app.radio.bins = 1
    radio.rebuild(app)
    wait(app)
    assert app.radio.view.events[-1] == extra
    assert old not in app.radio.view.lines


def test_days_shown_matches_since(tmp_path, app):
    from walkthrough import radio_history

    old = LINES[1].replace('2026-01-05', '2025-10-01')
    openhouse_log(tmp_path, old + TELEMETRY)
    app.start_radio_update()
    wait(app)
    assert app.radio.view.limited and len(app.radio.view.events) == len(LINES)
    app.radio.days = radio_history.KEEP_DAYS
    from walkthrough.app import radio
    radio.rebuild(app)
    wait(app)
    assert not app.radio.view.limited and len(app.radio.view.events) == len(LINES) + 1
    app.radio.days = 1
    radio.rebuild(app)
    wait(app)
    assert [event['time'].date().day for event in app.radio.view.events if event['type'] == 'channels'][0] == 5


def test_suggestion_options_receivers_exclude_and_settings(tmp_path, app, monkeypatch):
    from imgui_bundle import portable_file_dialogs
    from walkthrough.app import radio

    openhouse_log(tmp_path, busy_rows() + LINES[2])
    app.start_radio_update()
    wait(app)
    assert set(app.radio.view.split['day']) == {A, C}
    app.radio.receivers = {A}  # suggest --dongle
    radio.rebuild(app)
    wait(app)
    assert set(app.radio.view.split['day']) == {A}
    app.radio.exclude = {2429}  # suggest --exclude
    radio.rebuild(app)
    wait(app)
    assert 2429 in app.radio.view.split['excluded'] and 2429 not in app.radio.view.split['day'][A]['proposed']
    settings = tmp_path / 'chosen.json'
    settings.write_text(json.dumps({'doormanChannels': {'blacklist': [2479]}}))
    monkeypatch.setattr(portable_file_dialogs, 'open_file', lambda *args: Dialog([settings]))
    radio.pick_settings(app)  # suggest --settings
    app.poll()
    wait(app)
    assert app.radio.settings == settings and 2479 in app.radio.view.split['excluded']
    assert settings.read_text() == json.dumps({'doormanChannels': {'blacklist': [2479]}})
    radio.use_openhouse_settings(app)
    wait(app)
    assert app.radio.settings is None and 2479 not in app.radio.view.split['excluded']


def test_watch_duration_and_watch_file(tmp_path, app, monkeypatch):
    from imgui_bundle import portable_file_dialogs
    from walkthrough import radio_history
    from walkthrough.app import radio

    openhouse_log(tmp_path, '')
    calls = []

    def watch_history(**kwargs):
        calls.append(kwargs)
        return 0

    monkeypatch.setattr(radio_history, 'watch_history', watch_history)
    target = tmp_path / 'reports' / 'tonight'
    monkeypatch.setattr(portable_file_dialogs, 'save_file', lambda *args: Dialog([target]))
    radio.pick_watch_file(app)  # watch -o
    app.poll()
    assert app.radio.watch_file == target.with_name('tonight.jsonl')
    app.radio.watch_minutes = 90  # watch --minutes
    radio.toggle_watch(app)
    app.radio.watch.join(5)
    app.poll()
    assert calls[0]['seconds'] == 5400 and calls[0]['output'] == target.with_name('tonight.jsonl')
    assert app.radio.watch_file is None  # one file per watch


def test_watch_history_writes_the_watch_file_too(tmp_path, monkeypatch):
    from threading import Event as Stop
    from walkthrough import radio_history

    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))
    (tmp_path / 'local').mkdir()
    log = openhouse_log(tmp_path, '')
    monkeypatch.setattr(radio_history, '_now', lambda: radio_history.parse_line(LINES[0])['time'])
    reads = iter([[radio_history.parse_line(LINES[1])], [radio_history.parse_line(LINES[2])]])
    monkeypatch.setattr(radio_history.LogTail, 'read', lambda self, prime=False: [] if prime else next(reads, []))
    stop = Stop()
    output = tmp_path / 'tonight.jsonl'
    assert radio_history.watch_history(log, stop=stop, seconds=.6, flush_seconds=3600, output=output) == 2
    assert [event['dongle'] for event in radio_history.read_session(output).events] == [A, C]
    with pytest.raises(FileExistsError):
        radio_history.watch_history(log, stop=stop, seconds=1, output=output)


def test_suggestion_options_draw(tmp_path, app, monkeypatch):
    from imgui_bundle import imgui

    openhouse_log(tmp_path, busy_rows())
    app.start_radio_update()
    wait(app)
    monkeypatch.setattr(imgui, 'collapsing_header', lambda *args: True)
    text = _render(app, monkeypatch)
    assert 'Channels to leave out (MHz):' in text and 'Choose channel settings file' in text
    assert 'Also save a watch file' in text


def test_cancel_is_reported_as_cancelled_not_as_a_failure(tmp_path, app, monkeypatch):
    from walkthrough import radio_history

    openhouse_log(tmp_path)
    for anonymous in (False, True):
        app.anonymize = anonymous
        app.start_radio_update()
        app.cancel.set()
        wait(app)
        assert (app.status, app.error) == ('Cancelled', False)
        assert app.radio.error is None


@pytest.mark.parametrize('anonymous', [False, True])
def test_too_many_receivers_shows_why_there_is_no_split(tmp_path, app, anonymous):
    serials = ('OHDG-00000000', 'OHDG-11223344', 'OHDG-1A2B3C4D', 'OHDG-ABCDEF01')
    openhouse_log(tmp_path, ''.join(LINES[1].replace(A, serial) for serial in serials))
    app.anonymize = anonymous
    app.start_radio_update()
    wait(app)
    assert app.radio.view.split is None and not app.error
    assert app.radio.view.split_error.startswith('4 receivers need 20 separate channels for a split')


def test_clear_confirmation_popup_draws(tmp_path, app, monkeypatch):
    openhouse_log(tmp_path)
    app.start_radio_update()
    wait(app)
    app.radio.confirm_clear = True
    text = _render(app, monkeypatch)
    assert 'Remove every saved radio reading? This cannot be undone.' in text and 'Keep it' in text


def test_a_failing_startup_update_is_status_text_and_frees_the_tab(tmp_path, app, monkeypatch):
    from walkthrough import radio_history
    from walkthrough.app import radio

    def broken(*args, **kwargs):
        raise KeyError('unexpected')

    monkeypatch.setattr(radio_history, 'update_history', broken)
    radio.update_in_background(app)
    app.radio.loading.join(10)
    app.poll()
    assert app.radio.loading is None and app.error and app.radio.error == app.status
    radio.update(app)  # the tab works again
    assert app.busy
    wait(app)


def test_app_split_shows_measured_channel_counts(tmp_path, app, monkeypatch):
    openhouse_log(tmp_path, busy_rows())
    app.start_radio_update()
    wait(app)
    text = _render(app, monkeypatch)
    assert 'of 5 channels measured)' in text


@pytest.mark.parametrize('anonymous', [False, True])
def test_app_split_says_in_words_when_a_receiver_gets_worse(tmp_path, app, monkeypatch, anonymous):
    from dataclasses import replace
    from test_radio_cli import hand_split

    openhouse_log(tmp_path)
    app.anonymize = anonymous
    app.start_radio_update()
    wait(app)
    view = app.radio.view
    app.radio.view = replace(view, split=hand_split((A, B)), split_error=None, settings={'day': '{}'})
    text = _render(app, monkeypatch)
    assert f'{view.names[A]} gets worse: its estimated loss goes from 1.00% to 2.50%' in text
    assert 'best three channels of each home' in text


@pytest.mark.parametrize('anonymous', [False, True])
def test_drop_scan_draws_cached_layer_and_check(tmp_path, app, monkeypatch, anonymous):
    from imgui_bundle import imgui
    from walkthrough.app import radio
    from test_radio_ambient import A as receiver, DATE, TIMES, experiment, write_scan

    app.anonymize = anonymous
    app.tab = 'Home'
    app.drop([str(write_scan(tmp_path / 'one.jsonl', experiment()))])
    wait(app)
    assert app.tab == 'Radio over time' and not app.error and app.radio.ambient
    name = 'Receiver A' if anonymous else receiver
    chart = app.radio.view.ambient[name]
    assert chart.image is chart.image and chart.image.height == 16 and chart.image.width in (2, 5)
    assert 'dB from usual' in chart.tooltip(2, 0)
    assert chart.data['status'] == 'unvalidated'
    app.radio.check_date, app.radio.check_times, app.radio.check_channels = DATE, TIMES, '2414'
    radio.check_scan(app, name)
    wait(app)
    assert chart.data['status'] == ('unvalidated' if anonymous else 'validated')
    monkeypatch.setattr(imgui, 'collapsing_header', lambda *args: True)
    text = _render(app, monkeypatch)
    assert not app.draw_failures and 'Ambient noise, all channels' in text and name in text
    if anonymous:
        assert not PRIVATE.search(text) and DATE not in text and 'Run scan check' not in text
    else:
        assert 'Run scan check' in text and 'Changes in the two on phases' in text


def test_anonymous_chart_keeps_both_full_receiver_spellings(app):
    from walkthrough import radio_history
    from walkthrough.app import radio

    serial = 'ABCDEF01' * 2
    first = radio_history.parse_line(LINES[1].replace(A, 'OHDG-' + serial))
    second = radio_history.parse_line(LINES[1].replace(A, serial.lower()).replace('19:59:45', '19:59:55'))
    view = radio.RadioView.build([first, second], [], anonymous=True)
    assert view.summary['receivers']['Receiver A']['day_readings'] == 2
    assert view.clock['Receiver A'].data['measured'][0] == [2, 0]
    assert view.timeline['Receiver A'].data['measured'][0] == [2, 0]
    assert list(view.split['current']) == [serial]
    assert radio_history.canonical_events(view.events) is view.events
    duplicate = radio_history.parse_line(LINES[1].replace(A, serial))
    repeated = radio.RadioView.build([first, duplicate, second], [], anonymous=True)
    assert repeated.summary == view.summary
    assert repeated.clock['Receiver A'].data == view.clock['Receiver A'].data
    changed = dict(duplicate, mask=0)
    conflict = radio.RadioView.build([first, changed, changed], [], anonymous=True)
    assert len(conflict.events) == 2
    assert conflict.split is None and 'disagree' in conflict.split_error


@pytest.mark.parametrize('scale', [1, 1.5])
def test_missed_hour_survives_1800_column_render(app, monkeypatch, scale):
    glfw = pytest.importorskip('glfw')
    from imgui_bundle import implot
    from OpenGL import GL
    from walkthrough.app import main, panels, radio
    from test_radio_ambient import scan

    gap = 900
    events = [scan(hour * 3600) for hour in range(1800)]
    events[gap] = dict(type='miss', time=events[gap]['time'], dongle=events[gap]['dongle'])
    app.radio.view = radio.RadioView.build(events, [])
    chart, = app.radio.view.ambient.values()
    assert chart.image.width == 1800 and chart.data['bin_minutes'] == 60
    assert chart.data['misses'][gap] == 1 and chart.data['measured'][gap] == 0

    # Read the actual framebuffer after texture sampling, before the offscreen window swaps buffers.
    monkeypatch.setattr(panels, 'TABS', {app.tab: radio.draw})
    end_plot, swap = implot.end_plot, glfw.swap_buffers
    bounds, strips = [], []

    def remember_plot():
        pos, size = implot.get_plot_pos(), implot.get_plot_size()
        bounds.append((pos.x + (gap + .5) * size.x / 1800, pos.y + size.y / 2))
        end_plot()

    def sample(window):
        x, y = bounds[-1]
        height = glfw.get_framebuffer_size(window)[1]
        strips.append(GL.glReadPixels(int(x) - 4, height - int(y), 9, 1, GL.GL_RGBA, GL.GL_UNSIGNED_BYTE))
        swap(window)

    monkeypatch.setattr(implot, 'end_plot', remember_plot)
    monkeypatch.setattr(glfw, 'swap_buffers', sample)
    main._run_window(app, smoke=True, capture_scale=scale, capture_size=(1200 / scale, 960))
    assert not app.draw_failures
    pixels = [strips[-1][i:i + 4] for i in range(0, 36, 4)]
    assert pixels[0] == pixels[-1] == radio._RGBA[radio._AMBIENT + 3].tobytes()
    assert radio._RGBA[radio._MISSING].tobytes() in pixels[3:6]


def test_reduced_chart_caches_pixels_and_keeps_gap_tooltips():
    from walkthrough.app import radio
    from test_radio_ambient import scan

    events = [scan(i * 60) for i in range(9)]
    events[4] = dict(type='miss', time=events[4]['time'], dongle=events[4]['dongle'])
    chart, = radio.RadioView.build(events, []).ambient.values()
    for width in (1, 2, 3, 7, 8, 9):
        display = chart.for_width(width)
        assert display.image is chart.for_width(width).image
        assert display.image.width == width
        assert (display.colors == radio._MISSING).sum() == 16
        assert display.tooltip(0, width // 2) == chart.tooltip(0, 4)
    assert chart.for_width(100) is chart


def test_picker_scan_with_logs_and_startup_drop(tmp_path, app, monkeypatch):
    from imgui_bundle import portable_file_dialogs
    from walkthrough.app import radio
    from test_radio_ambient import experiment, write_scan

    first = write_scan(tmp_path / 'one.jsonl', experiment())
    second = write_scan(tmp_path / 'two.jsonl', experiment('OHDG-12345678'))
    radio.update_in_background(app)
    app.drop([str(first)])
    assert app.queued
    app.radio.loading.join(10)
    app.poll()
    wait(app)
    assert not app.queued and len(app.radio.view.ambient) == 1
    monkeypatch.setattr(portable_file_dialogs, 'open_file', lambda *args: Dialog([second, openhouse_log(
        tmp_path, TELEMETRY.replace('2026-01-05', '2024-04-03').replace('2026-01-06', '2024-04-04'))]))
    radio.pick_import(app)
    app.poll()
    wait(app)
    assert len(app.radio.view.ambient) == 2 and app.radio.view.clock
