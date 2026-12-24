"""Defects found in the desktop app, each pinned by an offscreen run with synthetic inputs only."""
from pathlib import Path
from time import monotonic, sleep

import pytest

pytest.importorskip('imgui_bundle')
from imgui_bundle import portable_file_dialogs

from fixtures.make_synthetic import replay_inputs
from test_desktop_controls import dialog
from walkthrough import replay
from walkthrough.app.main import App


def wait(app, seconds=60):
    deadline = monotonic() + seconds
    while app.busy and monotonic() < deadline:
        app.poll()
        sleep(.01)
    assert not app.busy, app.status
    app.poll()


@pytest.fixture
def home(tmp_path, monkeypatch):
    for key in ('LOCALAPPDATA', 'APPDATA', 'USERPROFILE'):
        (tmp_path / key).mkdir()
        monkeypatch.setenv(key, str(tmp_path / key))
    monkeypatch.setattr(replay, '_vrserver_running', lambda: False)
    return tmp_path


@pytest.fixture(scope='module')
def demo(tmp_path_factory):
    from walkthrough.app.demo import make_result

    return make_result(tmp_path_factory.mktemp('demo'))


@pytest.fixture
def opened(home):
    """An app with a synthetic recording and the suite's stand-in replay tool, nothing opened yet."""
    scratch = home / 'scratch'
    scratch.mkdir()
    source, tool = replay_inputs(home / 'source')
    app = App(home / 'reports', scratch)
    app.lhtool = tool
    yield app, source
    app.cancel.set()
    if app.worker:
        app.worker.join(10)


def test_trimming_a_clip_adds_no_preflight_lines(opened, home, monkeypatch):
    app, source = opened
    app.start_recording(source)
    wait(app)
    assert app.result is not None and not app.error, app.status
    before = list(app.checks)
    assert before
    out = home / 'clips'
    out.mkdir()
    monkeypatch.setattr(portable_file_dialogs, 'select_folder', lambda *_: dialog(str(out)))
    shown = []
    for attempt in (1, 2):
        app.pick_trim(dict(start_s=1. * attempt, end_s=10. + attempt))
        app.poll()  # the folder dialog answers and the job starts
        assert app.busy
        deadline = monotonic() + 60
        while app.busy and monotonic() < deadline:
            app.poll()
            shown.append(app.status)
            sleep(.005)
        app.poll()
        assert not app.error, app.status
    assert app.checks == before  # Overview > Expert > Preflight still lists the recording's own checks only
    assert 'Preparing the clip (normal speed)' in shown
    assert 'Checking the recording and replay tool' not in shown


def test_bug_reports_button_says_when_there_is_no_folder_yet(home, monkeypatch):
    import os

    from test_app_safety import frames, press

    app = App(home / 'reports', home / 'scratch')
    assert not app.bug_reports.is_dir() and not app.recordings.is_dir()  # openhouse has saved nothing on this PC
    opened = []
    monkeypatch.setattr(os, 'startfile', opened.append, raising=False)
    app.navigate('Replay settings')
    with frames(app) as render:
        press(render, 'Open bug reports folder')
        assert not opened and app.error and not app.draw_failures
        assert app.status == ('There is no bug reports folder yet. Choose Save last 5 minutes in the openhouse '
                              'overlay, then try again.')
        app.recordings.mkdir(parents=True)
        press(render, 'Open bug reports folder')
        assert opened == [app.recordings]
        app.bug_reports.mkdir(parents=True)
        press(render, 'Open bug reports folder')
        assert opened == [app.recordings, app.bug_reports]


@pytest.mark.parametrize('count', [1, 2])
def test_station_check_is_not_started_below_three_stations(home, demo, monkeypatch, count):
    from dataclasses import replace as changed

    from imgui_bundle import imgui

    from test_app_safety import frames
    from walkthrough.app import finding, tips

    app = App(home / 'reports', home / 'scratch')
    app.load(changed(demo, synthetic=False, source=home / 'session.lhraw'))
    bases = app.data.coverage['bases']
    assert len(bases) == 4 and app.can_check_stations and app.too_few_stations is None
    assert any(action.label == 'Did a station move?' for action in finding._room(app).actions)
    for name in list(bases)[count:]:
        del bases[name]  # the same report for a room with one or two base stations
    sentence = f'This check needs three base stations. The room map of this recording has {count}.'
    assert app.too_few_stations == sentence
    started = []
    monkeypatch.setattr(app, '_start', lambda *args, **kwargs: started.append(kwargs))
    shown, buttons = [], []
    text, button = tips.text, imgui.button
    monkeypatch.setattr(tips, 'text', lambda value, *args, **kwargs: (shown.append(value), text(value, *args, **kwargs))[1])
    monkeypatch.setattr(imgui, 'button', lambda label, *args: (buttons.append(label), button(label, *args))[1])
    app.navigate('Base stations')
    with frames(app) as render:
        render()
        render()
    assert not app.draw_failures
    assert sentence in shown and not any('replays up to 10 minutes' in value for value in shown)
    assert 'Check for moved stations' not in buttons and 'Did a station move?' not in buttons
    assert not any(action.label == 'Did a station move?' for action in finding._room(app).actions)
    app.check_stations()  # no route starts the extra replay
    assert not started and not app.busy and (app.status, app.error) == (sentence, False)


@pytest.fixture
def report(home, demo):
    from dataclasses import replace as changed

    app = App(home / 'reports', home / 'scratch')
    app.load(changed(demo))
    assert app.result is not None and app.status == 'Reports ready'
    yield app
    app.cancel.set()
    if app.worker:
        app.worker.join(10)


@pytest.mark.parametrize('names', [['holiday.png'], ['roommap.json'], ['vrserver.txt'], ['notes.docx'],
                                   ['holiday.png', 'roommap.json'], []])
def test_a_wrong_file_dropped_on_the_window_keeps_the_open_report(report, home, names):
    app = report
    for name in names:
        (home / name).write_text('{}', encoding='utf-8')
    app.navigate('Timeline')
    result, data = app.result, app.data
    app.drop([str(home / name) for name in names])
    assert not app.busy  # the names alone say that none of these is a recording
    assert (app.status, app.error) == ('Select an .lhraw, .lhraw.gz or bug-report .zip.', True)
    assert app.result is result and app.data is data and app.tab == 'Timeline'


def test_a_dropped_log_waits_for_an_open_file_dialog_too(home, monkeypatch):
    from threading import Event
    from types import SimpleNamespace

    from walkthrough.app import radio

    app = App(home / 'reports', home / 'scratch')
    release, ran = Event(), []
    view = radio.demo_view(False)

    def build(app, options, imports, update_logs):
        def task(progress, cancel):
            ran.append(imports)
            release.wait(10)
            return 'radio', view
        return task

    monkeypatch.setattr(radio, '_view_task', build)
    radio.update_in_background(app)  # what the desktop launch does
    assert app.radio.loading is not None
    scan = home / 'scan.jsonl'
    scan.write_text('', encoding='utf-8')
    app.drop([str(scan)])
    assert app.queued and app.status == 'Waiting for radio history before importing the dropped files.'
    # A picker that is still open when the history is ready, for example Open recording.
    answered = []
    app.dialog, app.dialog_action = SimpleNamespace(ready=lambda _: bool(answered), result=lambda: ''), None
    release.set()
    app.radio.loading.join(10)
    app.poll()
    try:
        assert app.queued == [str(scan)] and not app.busy and ran == [None]  # kept, not started and not forgotten
        assert (app.status, app.error) == ('Close the open file dialog to import the dropped files.', False)
        app.poll()
        assert app.queued and not app.busy
        answered.append(True)  # the user closes the picker without choosing a file
        app.poll()
        wait(app)  # the import can finish within that same poll
        assert app.queued is None and ran == [None, [scan]]
        assert (app.status, app.error, app.tab) == ('Radio history ready', False, 'Radio over time')
    finally:
        release.set()
        app.cancel.set()
        if app.worker:
            app.worker.join(10)


@pytest.mark.parametrize('cut_off', [True, False])
@pytest.mark.parametrize('order', ['failure during the replay', 'failure after the replay'])
def test_a_startup_radio_failure_leaves_the_cut_off_note_in_the_status_line(home, demo, order, cut_off):
    from dataclasses import replace as changed
    from threading import Event

    from walkthrough.app.panels import PanelData

    app = App(home / 'reports', home / 'scratch')
    result = changed(demo, recording_note=replay.CUT_OFF_NOTE if cut_off else None)
    release = Event()

    def job(progress, cancel):
        release.wait(10)
        return 'loaded', (result, PanelData.load(result))

    failed = 'radio_background', ('radio_failed', 'Could not update radio history.')
    app._start(job)  # a recording opened right after launch, while the startup radio update still runs
    if order == 'failure during the replay':
        app.events.put(failed)
        app.poll()
    release.set()
    wait(app)
    if order == 'failure after the replay':
        app.events.put(failed)
        app.poll()
    assert app.result is not None
    if cut_off:
        assert (app.status, app.error) == (replay.CUT_OFF_NOTE, False)
    else:
        assert (app.status, app.error) == ('Could not update radio history.', True)  # as before
    assert app.radio.error == 'Could not update radio history.'  # the Radio history page shows it either way


def test_the_cut_off_note_stands_once_on_overview(home, demo, monkeypatch):
    from dataclasses import replace as changed

    from imgui_bundle import imgui

    from test_app_safety import frames
    from walkthrough.app import sessions

    app = App(home / 'reports', home / 'scratch')
    app.load(changed(demo, recording_note=replay.CUT_OFF_NOTE))
    first = replay.CUT_OFF_NOTE.partition('. ')[0]  # the status line keeps one sentence where the note does not fit
    drawn = []
    wrapped, colored = imgui.text_wrapped, imgui.text_colored
    monkeypatch.setattr(imgui, 'text_wrapped', lambda label: (drawn.append(label), wrapped(label)))
    monkeypatch.setattr(imgui, 'text_colored', lambda color, label: (drawn.append(label), colored(color, label)))

    def notes(tab):
        app.navigate(tab)
        render()
        drawn.clear()
        render()
        assert not app.draw_failures
        return [label for label in drawn if label.startswith(first)]

    app.status = replay.CUT_OFF_NOTE  # what poll() sets once the recording is open
    for details in (True, False):
        with frames(app, details=details) as render:
            app.expanded.clear()
            assert notes('Overview') == [replay.CUT_OFF_NOTE]  # on the page, in full
            assert len(notes('Home')) == len(notes('Timeline')) == 1  # only the status line has it there
    assert app.status == replay.CUT_OFF_NOTE
    app.status = 'Storage checked'
    with frames(app) as render:
        assert notes('Overview') == [replay.CUT_OFF_NOTE] and 'Storage checked' in drawn
    # With changed placements the page asks for a rebuild and leaves the note out, so the status line keeps it.
    monkeypatch.setattr(sessions, 'pending_placements', lambda app: True)
    app.status = replay.CUT_OFF_NOTE
    with frames(app) as render:
        assert len(notes('Overview')) == 1 and sessions.PLACEMENT_NOTICE in drawn


@pytest.mark.parametrize('kind', ['missing', 'not json', 'a list', 'a folder'])
def test_a_bad_reflections_file_stops_before_the_replay_and_says_how_to_clear_it(opened, home, monkeypatch, kind):
    app, source = opened
    chosen = home / 'reflections.json'
    if kind == 'not json':
        chosen.write_text('not json', encoding='utf-8')
    elif kind == 'a list':
        chosen.write_text('[1, 2, 3]', encoding='utf-8')
    elif kind == 'a folder':
        chosen.mkdir()
    monkeypatch.setattr(portable_file_dialogs, 'open_file', lambda *_: dialog(str(chosen)))
    app.pick_reflections()
    app.poll()
    assert app.reflections == chosen
    stages = []
    put = app.events.put
    monkeypatch.setattr(app.events, 'put', lambda item: (stages.append(item), put(item))[1])
    message = ('The reflections file is missing or not usable. On the Reflections page, choose another file or '
               'choose Remove selected file. Then open the recording again.')
    for _ in range(2):  # the choice stays, and every run says the same until the user changes it
        stages.clear()
        app.start_recording(source)
        wait(app)
        assert (app.status, app.error) == (message, True) and app.result is None
        assert not [value for event, value in stages if event == 'progress']  # nothing was replayed or even opened
    assert app.reflections == chosen
    app.reflections = None  # what Remove selected file does
    app.start_recording(source)
    wait(app)
    assert not app.error and app.result is not None, app.status


def test_a_usable_reflections_file_is_still_used(opened, home):
    app, source = opened
    app.reflections = home / 'reflections.json'
    app.reflections.write_text('{}', encoding='utf-8')
    app.start_recording(source)
    wait(app)
    assert not app.error and app.result is not None, app.status
    assert app.data.room['reflections']['note'] != 'None found. No reflections JSON supplied.'


def test_hide_ids_says_that_report_windows_can_show_the_folder(home, demo, monkeypatch):
    """A report opens in Edge from its own folder, so the address holds the local path. The switch says so."""
    from dataclasses import replace as changed
    from pathlib import Path

    pytest.importorskip('websocket')
    from walkthrough.app import privacy, share
    from walkthrough.app.panels import PanelData

    account = home / 'Users' / 'PrivateName' / 'AppData' / 'Local' / 'Walkthrough' / 'Reports'
    app = App(account, home / 'scratch', anonymize=True)
    out = account / 'demo-0123456789abcdef' / 'report'
    app.load(changed(demo, out=out, index=out / 'index.html'), PanelData.load(demo))  # where the app puts a report
    assert app.result is not None and not app.error
    launched = []
    monkeypatch.setattr(share, '_views', [])
    monkeypatch.setattr(share, 'find_edge', lambda: home / 'example.exe')
    monkeypatch.setattr(share.subprocess, 'Popen', lambda args, **kwargs: launched.append(args))
    monkeypatch.setattr(share, 'close_views_in_background', lambda: None)
    (home / 'scratch').mkdir()
    app.open_report('index.html')
    assert not app.error, app.status
    # If this ever stops being true, take the sentence out of the switch and the guide again.
    assert '/Users/PrivateName/AppData/Local/Walkthrough/Reports/' in launched[0][-1]
    assert privacy.STILL_VISIBLE == 'Windows file pickers, folders you open and report windows can still show paths.'
    guide = (Path(__file__).resolve().parents[1] / 'docs' / 'desktop-app.md').read_text(encoding='utf-8')
    bullet = next(line for line in guide.splitlines() if line.startswith('- **Hide device IDs and locations**'))
    assert 'report window' in bullet and 'address bar' in bullet and 'Windows account name' in bullet


def test_scratch_reflections_and_library_folder_are_remembered(home, monkeypatch):
    import json

    from walkthrough.app import main, sessions

    settings = main.settings_path()
    first = App(home / 'reports', home / 'scratch', settings=settings)
    other = home / 'big-disk'
    other.mkdir()
    monkeypatch.setattr(portable_file_dialogs, 'select_folder', lambda *_: dialog(str(other)))
    first.pick_scratch()
    first.poll()
    chosen = home / 'reflections.json'
    chosen.write_text('{}', encoding='utf-8')
    monkeypatch.setattr(portable_file_dialogs, 'open_file', lambda *_: dialog(str(chosen)))
    first.pick_reflections()
    first.poll()
    library = home / 'my-library'
    library.mkdir()
    sessions._panel(first)
    monkeypatch.setattr(portable_file_dialogs, 'select_folder', lambda *_: dialog(str(library)))
    sessions._pick_catalog(first)
    first.poll()
    wait(first)
    assert (first.scratch, first.reflections, first.sessions.folder) == (other, chosen, library) and not first.error
    assert json.loads(settings.read_text(encoding='utf-8')) == {
        'scratch': str(other), 'reflections': str(chosen), 'catalog': str(library)}

    second = App(home / 'reports', home / 'scratch', settings=settings)  # the next launch
    assert (second.scratch, second.reflections) == (other, chosen) and second.status == 'Ready'
    assert sessions._panel(second).folder == library
    hidden = App(home / 'reports', home / 'scratch', anonymize=True, settings=settings)
    assert (hidden.scratch, hidden.reflections) == (other, chosen)

    # Removing the file and going back to the default library are remembered too.
    second.choose_reflections(None)
    default = second.reports / 'catalog'
    default.mkdir(parents=True)
    monkeypatch.setattr(portable_file_dialogs, 'select_folder', lambda *_: dialog(str(default)))
    sessions._pick_catalog(second)
    second.poll()
    wait(second)
    assert second.sessions.folder == default and not second.error, second.status
    assert json.loads(settings.read_text(encoding='utf-8')) == {'scratch': str(other)}
    third = App(home / 'reports', home / 'scratch', settings=settings)
    assert third.reflections is None and sessions._panel(third).folder == default
    # A file on a network share is used now, but never looked for at a later start.
    shared = Path('//server/share/reflections.json')
    third.choose_reflections(shared)
    assert third.reflections == shared and not third.error
    assert third.status == ('Using this reflections file until Walkthrough closes. '
                            'Only a file or folder on a local disk is remembered.')
    assert json.loads(settings.read_text(encoding='utf-8')) == {'scratch': str(other)}
    assert App(home / 'reports', home / 'scratch').scratch == home / 'scratch'  # without a settings file: nothing


def test_remembered_choices_that_are_gone_fall_back_with_a_note(home, monkeypatch):
    import json

    from walkthrough.app import main, sessions

    settings = main.settings_path()
    settings.parent.mkdir(parents=True)
    private = home / 'PrivateName'
    stored = {'scratch': str(private / 'scratch'), 'reflections': str(private / 'reflections.json'),
              'catalog': str(private / 'library'), 'replay_priority': 'fast'}
    settings.write_text(json.dumps(stored), encoding='utf-8')
    app = App(home / 'reports', home / 'scratch', settings=settings)
    # The file's name stays, so that the Reflections page can show it with its Remove selected file button.
    assert (app.scratch, app.reflections) == (home / 'scratch', private / 'reflections.json')
    assert sessions._panel(app).folder == app.reports / 'catalog'
    assert app.error and 'PrivateName' not in app.status
    assert app.status == (
        'The remembered scratch folder is not available. Temporary files go to the default folder until you choose '
        'another in Replay settings. '
        'The remembered reflections file is not available. Choose another one or choose Remove selected file on the '
        'Reflections page. '
        'The remembered library folder is not available. Compare sessions shows the default library until you '
        'choose a folder there.')
    # A drive that is only unplugged today is not forgotten: saving another choice keeps all three.
    app.choose_replay_priority('normal')
    assert json.loads(settings.read_text(encoding='utf-8')) == {**stored, 'replay_priority': 'normal'}
    # Each note goes away once the user chooses again, also when the choice is the default.
    scratch, _, library = app.status.replace(' The remembered', '|The remembered').split('|')
    app.choose_reflections(None)
    assert (app.status, app.error) == (f'{scratch} {library}', True)
    (home / 'scratch').mkdir()
    app.choose_scratch(home / 'scratch')
    assert (app.status, app.error) == (library, True)
    default = app.reports / 'catalog'
    default.mkdir(parents=True)
    monkeypatch.setattr(portable_file_dialogs, 'select_folder', lambda *_: dialog(str(default)))
    sessions._pick_catalog(app)
    app.poll()
    wait(app)
    assert json.loads(settings.read_text(encoding='utf-8')) == {'scratch': str(home / 'scratch'),
                                                                 'replay_priority': 'normal'}
    again = App(home / 'reports', home / 'scratch', settings=settings)
    assert (again.status, again.error, again.reflections) == ('Ready', False, None)
    for value in (7, ['x'], '', 'relative/folder', '//server/share/folder'):
        settings.write_text(json.dumps({'scratch': value, 'reflections': value, 'catalog': value}), encoding='utf-8')
        app = App(home / 'reports', home / 'scratch', settings=settings)
        assert (app.scratch, app.reflections, app.catalog_folder) == (home / 'scratch', None, None), value


def test_the_note_about_a_gone_folder_leaves_once_the_user_chose_again(home):
    import json

    from walkthrough.app import main

    settings = main.settings_path()
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({'scratch': str(home / 'gone'), 'reflections': str(home / 'gone.json')}),
                        encoding='utf-8')

    def launch(anonymize=False):
        return App(home / 'reports', home / 'scratch', anonymize=anonymize, settings=settings)

    other = home / 'other'
    other.mkdir()
    both = launch().status
    file_only = both[both.index('The remembered reflections file'):]
    # Turning Hide device IDs off or on starts a new view, which reads the old entry again.
    hidden = launch(anonymize=True)
    visible = launch()
    visible.keep_choices(hidden)
    assert (visible.status, visible.error) == (both, True)  # nothing was chosen, so it is still true
    hidden.choose_scratch(other)
    visible = launch()
    visible.keep_choices(hidden)
    assert visible.scratch == other and (visible.status, visible.error) == (file_only, True)
    # Both chosen: nothing is left to say. A message that came later stays.
    app = launch()
    app.choose_scratch(other)
    assert (app.status, app.error) == (file_only, True)
    app.choose_reflections(None)
    assert (app.scratch, app.reflections, app.status, app.error) == (other, None, 'Ready', False)
    settings.write_text(json.dumps({'scratch': str(home / 'gone')}), encoding='utf-8')
    app = launch()
    app.status, app.error = 'Storage checked', False
    app.choose_scratch(other)
    assert (app.status, app.error) == ('Storage checked', False)


def test_the_guide_says_what_is_remembered_while_ids_are_hidden(tmp_path, monkeypatch):
    import json

    settings = tmp_path / 'settings.json'
    app = App(tmp_path / 'reports', tmp_path / 'scratch', anonymize=True, settings=settings)
    monkeypatch.setattr(app, 'start_tool_check', lambda: None)
    tool = tmp_path / 'lhtool.exe'
    tool.write_bytes(b'')
    (tmp_path / 'other').mkdir()
    app.choose_scratch(tmp_path / 'other')
    app.choose_reflections(tmp_path / 'reflections.json')
    app.choose_lhtool(tool)
    assert json.loads(settings.read_text(encoding='utf-8')) == {'lhtool': str(tool)}
    guide = (Path(__file__).resolve().parents[1] / 'docs' / 'desktop-app.md').read_text(encoding='utf-8')
    assert ('While IDs are hidden, Walkthrough does not remember a new scratch folder or reflections file, but it '
            'still remembers the replay tool you choose.') in guide
    assert 'none that you choose while IDs are hidden' not in guide


def test_folders_chosen_while_ids_are_hidden_are_not_stored(tmp_path):
    import json

    settings = tmp_path / 'settings.json'
    before = {'scratch': str(tmp_path / 'older'), 'replay_priority': 'normal'}
    settings.write_text(json.dumps(before), encoding='utf-8')
    app = App(tmp_path / 'reports', tmp_path / 'scratch', anonymize=True, settings=settings)
    (tmp_path / 'PrivateName').mkdir()
    app.choose_scratch(tmp_path / 'PrivateName')
    assert app.scratch == tmp_path / 'PrivateName'
    assert app.status == 'Using this scratch folder until Walkthrough closes. Folders are not remembered while IDs are hidden.'
    app.choose_reflections(tmp_path / 'PrivateName' / 'r.json')
    assert json.loads(settings.read_text(encoding='utf-8')) == before
    # Removing a choice is still remembered: it stores nothing private.
    settings.write_text(json.dumps({**before, 'reflections': str(tmp_path / 'r.json')}), encoding='utf-8')
    app.choose_reflections(None)
    assert json.loads(settings.read_text(encoding='utf-8')) == before


def test_a_library_folder_that_cannot_be_saved_says_so(tmp_path, monkeypatch):
    from walkthrough.app import main, sessions

    app = App(tmp_path / 'reports', tmp_path / 'scratch', settings=tmp_path / 'settings.json')
    monkeypatch.setattr(main, 'update_setting', lambda *_: (_ for _ in ()).throw(OSError('full')))
    folder = tmp_path / 'library'
    panel = sessions.Sessions(folder)
    panel.picked = True
    sessions.handle(app, 'sessions_loaded', panel)
    assert app.catalog_folder == folder and app.error
    assert app.status == 'Could not save the library folder. This choice applies until Walkthrough closes.'
