"""Another version, the view of Overview that replays the open recording with two openhouse versions."""

from dataclasses import replace as changed
from pathlib import Path

import pytest

pytest.importorskip('imgui_bundle')
from imgui_bundle import imgui

from test_app_safety import frames, press
from test_cli import run_cli
from test_try_version import recorded
from walkthrough import body_roles, replay, try_version as tv
from walkthrough.app import home, main, panels, tips, try_version as view
from walkthrough.app.demo import make_result

SIZES = [((1200, 735), 1), ((820, 500), 1), ((1280, 720), 1.5), ((820, 500), 2)]
OLD, NEW, THIRD = (replay.Build(f'1.0.{n}', str(n) * 40) for n in (4, 5, 6))
FOOT = 'Tracker 11'  # the demo's confirmed right foot


@pytest.fixture(scope='module')
def demo(tmp_path_factory):
    return make_result(tmp_path_factory.mktemp('demo'))


@pytest.fixture
def texts(monkeypatch):
    seen = []

    def trace(fn, index):
        def draw(*args, **kwargs):
            seen.append(args[index])
            return fn(*args, **kwargs)
        return draw

    for name in ('text_wrapped', 'text_unformatted', 'text_colored', 'button', 'separator_text', 'radio_button'):
        monkeypatch.setattr(imgui, name, trace(getattr(imgui, name), int(name == 'text_colored')))
    return seen


@pytest.fixture
def app(tmp_path, demo):
    """The demo's numbers as if they came from a recording of the user's own."""
    app = main.App(tmp_path, tmp_path)
    app.load(changed(demo, synthetic=False, source=Path('dance.lhraw')))
    assert app.data and not app.error, app.status
    return app


def result(a, b, *, builds=(OLD, NEW), **options):
    """A check from the seconds that the right foot lost, per replay, in four moments of the same length."""
    def side(build, lost):
        runs = tuple(tv.Run(300., {FOOT: ((0., 'tracking'), *(item for start in (60., 100., 140., 180.)
                                                              for item in ((start, 'lost'), (start + s/4, 'tracking')))),
                                   'Tracker 10': ((0., 'tracking'),)}) for s in lost)
        return tv.Side(build, Path(f'C:/tools {build.version}/apps/lhtool.exe'), runs, build.commit + 'a' * 24, build.version)

    return tv.evaluate(side(builds[0], a), side(builds[1], b), seconds=300., **options)


def test_it_is_a_view_of_overview_and_not_a_sidebar_row():
    assert view.TAB in panels.TABS and view.TAB not in home.PRIMARY + home.ADVANCED
    assert home.current(view.TAB) == home.title(view.TAB) == 'Overview' == home.title('Overview')
    assert len(home.PRIMARY) == 8 and len(home.ADVANCED) == 7


@pytest.mark.parametrize('size, scale', SIZES)
def test_from_overview_to_the_question(app, texts, monkeypatch, size, scale):
    picked = []
    monkeypatch.setattr(app, 'pick_version', lambda: picked.append(True))
    with frames(app, size, scale) as render:
        app.navigate('Overview')
        render()
        render()
        if app.brief:
            press(render, 'Another version')
        else:
            assert 'This session' not in texts
            app.navigate(view.TAB)
        texts.clear()
        render()
        assert app.tab == view.TAB and not app.draw_failures
        assert view.QUESTION in texts and set(tv.LIMITS) <= set(texts)
        assert not any('Both versions replayed' in line for line in texts)
        press(render, view.CHOOSE)
        assert picked == [True]
        press(render, 'This session')
        assert app.tab == 'Overview'


@pytest.mark.parametrize('size, scale', SIZES)
@pytest.mark.parametrize('a, b, tag', [((30.,), (2.,), 'Better'), ((2.,), (30.,), 'Worse'), ((30.,), (30.5,), 'About the same'),
                                       ((30.,), (38.,), "Can't tell"), ((30., 30.2), (38., 38.1), 'Worse')])
def test_every_answer(app, texts, size, scale, a, b, tag):
    app.version_check = check = result(a, b)
    app.navigate(view.TAB)
    found = view.card(app)
    assert found.tag == tag and found.headline == check.summary and found.picture
    assert (found.lines[-1] == check.doubt) == (tag == "Can't tell")
    assert [action.label for action in found.actions][0] == (view.AGAIN if check.repeat else
                                                             'Choose another version' if tag == 'About the same' else
                                                             'Show on timeline')
    with frames(app, size, scale) as render:
        render()
        texts.clear()
        render()
        assert not app.draw_failures
        assert check.summary in texts and 'Right foot' in texts
        assert any(text.startswith('Your replay tool: version 1.0.4, file 44444444, ') for text in texts)
        assert tv.CODES in texts and check.alike is None
        assert texts.count(view.AGAIN) == 1
    with frames(app, size, scale, details=False) as render:
        app.expanded.clear()
        render()
        assert not app.draw_failures


def test_the_answer_in_words(app):
    app.version_check = result((30.,), (2.,))
    found = view.card(app)
    assert found.headline == 'In replay, openhouse 1.0.5 did better: 28 seconds less without tracking.'
    assert found.lines == ('All trackers together: 30 seconds without tracking with openhouse 1.0.4, 2 seconds with openhouse 1.0.5.',
                           'A difference up to 5 seconds counts as none, because a replay can vary a little.')


def answer(app, a, b, end=1800., **options):
    """The card for one replay each. a and b give the state changes of a tracker, or the starts of 10 seconds without tracking."""
    def side(build, trackers):
        states = {device: tuple(changes) if changes and isinstance(changes[0], tuple) else
                  ((0., 'tracking'), *(item for t in changes for item in ((t, 'lost'), (t + 10., 'tracking'))))
                  for device, changes in trackers.items()}
        return tv.Side(build, Path('lhtool.exe'), (tv.Run(end, states),), build.commit + 'a' * 24, build.version)

    app.version_check = tv.evaluate(side(OLD, a), side(NEW, b), seconds=end, **options)
    return view.card(app)


def test_trackers_that_went_the_other_way_are_named(app):
    left = view.label(app, 'Tracker 10')
    few, many = [100., 200., 300.], [float(t) for t in range(400, 1800, 100)]
    # The same overall, but one tracker gained what another one lost.
    found = answer(app, {FOOT: few, 'Tracker 10': []}, {FOOT: [], 'Tracker 10': [t + 50 for t in few]})
    assert found.tag == 'About the same'
    assert found.lines[1] == f'Not for every tracker: {left}, 0 s and 30 s. Right foot, 30 s and 0 s.'
    for a, b, tag, numbers in ((many, [], 'Better', '0 s and 30 s'), ([], many, 'Worse', '30 s and 0 s')):
        ours, theirs = ([], few) if a else (few, [])
        found = answer(app, {FOOT: ours, 'Tracker 10': a}, {FOOT: theirs, 'Tracker 10': b})
        assert found.tag == tag and found.lines[1] == f'Not for every tracker: Right foot, {numbers}.'
    # A controller that both versions lost for 25 minutes does not hide the foot.
    drawer = [(0., 'tracking'), (60., 'lost'), (1560., 'tracking')]
    found = answer(app, {FOOT: [], 'Tracker 10': drawer}, {FOOT: [100., 300., 500., 700.], 'Tracker 10': drawer})
    assert found.headline == 'In replay, openhouse 1.0.5 did worse: 40 seconds more without tracking.'


@pytest.mark.parametrize('second, said', [(1500., 'openhouse 1.0.5 found it 25:00 minutes later.'),
                                          (1799., 'openhouse 1.0.5 found it 29:59 minutes later.'), (None, 'openhouse 1.0.5 never found it.')])
def test_a_tracker_found_much_later_is_on_the_card(app, texts, second, said):
    late = [(0., 'uninitialized'), *([(second, 'tracking')] if second else [])]
    found = answer(app, {FOOT: [], 'Tracker 10': []}, {FOOT: late, 'Tracker 10': []})
    time = tv.amount(second or 1800.)
    assert found.tag == "Can't tell" and found.headline == f"Can't tell yet. In replay, openhouse 1.0.5 had {time} more without tracking."
    assert found.lines == (f'All trackers together: 0 seconds without tracking with openhouse 1.0.4, {time} with openhouse 1.0.5.',
                           f'Right foot: {said}', tv.FEW)
    # The other way round it is the version in use that was late.
    assert f'Right foot: {said.replace("1.0.5", "1.0.4")}' in answer(app, {FOOT: late, 'Tracker 10': []}, {FOOT: [], 'Tracker 10': []}).lines
    app.navigate(view.TAB)
    with frames(app) as render:
        render()
        render()
        assert not app.draw_failures and any(said.replace('1.0.5', '1.0.4') in text for text in texts)


def test_a_slower_start_of_all_trackers_is_one_line(app):
    def at(second):
        return {device: [(0., 'uninitialized'), (second, 'tracking')] for device in (FOOT, 'Tracker 10')}

    found = answer(app, at(10.), at(18.3))
    assert found.headline == 'In replay, openhouse 1.0.4 and openhouse 1.0.5 did about the same, but not at the start.'
    assert found.lines[1] == 'At the start, openhouse 1.0.5 found 2 trackers later, by up to 8.3 seconds. That is not counted.'
    found = answer(app, at(18.3), {**at(18.3), FOOT: [(0., 'uninitialized'), (10., 'tracking')]})
    assert found.lines[1] == 'At the start, openhouse 1.0.4 found 1 tracker later, by up to 8.3 seconds. That is not counted.'


def test_more_than_two_of_these_are_counted_on_the_card(app):
    never = [(0., 'uninitialized')]
    found = answer(app, {FOOT: [], **{name: [] for name in 'abc'}}, {FOOT: [], **{name: never for name in 'abc'}})
    assert found.lines[1:4] == ('a: openhouse 1.0.5 never found it.', 'b: openhouse 1.0.5 never found it.',
                                '1 more like this under More detail.')


def test_a_tracker_that_one_version_does_not_know_is_named(app):
    found = answer(app, {'Tracker 10': []}, {FOOT: [], 'Tracker 10': []})
    assert found.tag == 'About the same'
    assert found.lines[1] == 'Right foot: only openhouse 1.0.5 knows this tracker, so it is not compared.'


def test_a_tracker_that_neither_version_found_is_named(app, texts):
    never = [(0., 'disconnected'), (.1, 'uninitialized')]
    found = answer(app, {FOOT: never, 'Tracker 10': []}, {FOOT: never, 'Tracker 10': []})
    assert found.tag == 'About the same'
    line = 'Neither version found a position for your right foot, so it is not compared.'
    assert found.lines[1] == line
    app.navigate(view.TAB)
    with frames(app) as render:
        render()
        render()
        assert not app.draw_failures and line in texts  # below the table under More detail too
    found = answer(app, {'a': never, 'b': never, 'Tracker 10': []}, {'a': never, 'b': never, 'Tracker 10': []})
    assert found.lines[1] == 'Neither version found a position for a and b, so they are not compared.'


def test_two_builds_that_say_one_version_are_not_called_versions(app, texts):
    app.version_check = check = result((30.,), (2.,), builds=(replay.Build('1.0.5', 'c' * 40), replay.Build('1.0.5', 'd' * 40)))
    found = view.card(app)
    assert found.headline == 'In replay, the other lhtool (dddddddd) did better: 28 seconds less without tracking.'
    assert found.notes[0][1] == check.alike == tv.SAME_VERSION.format(version='1.0.5')
    assert view._legend(check) == ('Your replay tool (cccccccc)', 'The other lhtool (dddddddd)')
    app.navigate(view.TAB)
    with frames(app) as render:
        render()
        render()
        assert not app.draw_failures
    assert check.alike in texts and not any('openhouse 1.0.5' in text for text in texts)
    app.version_check = tv.Check(check.a, check.a, tv.IDENTICAL, tv.SAME_FILE.format(code=check.a.code))
    found = view.card(app)
    assert found.tag == 'Same file' and found.headline.startswith('Both files are the same (file cccccccc)')
    assert found.notes == () and [action.label for action in found.actions] == ['Choose another version']


def test_moments_open_the_timeline(app, texts):
    app.version_check = result((30.,), (2.,))
    app.navigate(view.TAB)
    with frames(app) as render:
        render()
        assert '1:00.5 to 1:07.5   Right foot: only openhouse 1.0.5 tracked it.' in texts
        press(render, 'Show on timeline##0')
        assert app.tab == 'Timeline' and app.focus_device == FOOT and app.focus_time == 60.5
        render()
        assert not app.draw_failures


def test_an_older_version_and_a_borrowed_room_are_said(app):
    app.version_check = result((30.,), (2.,), notes=(replay.SAVED_ROOM_NOTE,))
    app.data.body['inputs'] = {'build': '1.0.6-abcdef0'}
    notes = [text for _, text in view.card(app).notes]
    older = 'openhouse 1.0.5 is older than openhouse 1.0.6, which {}, so it may not read everything in it.'
    assert notes == [replay.SAVED_ROOM_NOTE, older.format('saved this bug report')]
    app.data.body['live_openhouse'] = '1.0.6-abcdef0'
    assert view.card(app).notes[1][1] == older.format('made this recording')
    for version in ('1.0.4-1234567', '1.0.5'):  # the driver log of that session is surer than the report zip
        app.data.body['live_openhouse'] = version
        assert len(view.card(app).notes) == 1
    app.data.body['live_openhouse'] = '1.0.3'
    assert view.card(app).notes[1][1] == 'openhouse 1.0.3 ran live in this session. Neither of these two files is that version.'
    # The version that saved the bug report is not said to have run live.
    app.data.body.update(live_openhouse=None, inputs={'build': '1.0.3'})
    assert len(view.card(app).notes) == 1


@pytest.mark.parametrize('minutes, offered', [(12, False), (40, True)])
def test_only_the_start_of_a_long_recording_is_offered(app, texts, minutes, offered):
    app.data.activity = dict(app.data.activity, duration_s=minutes * 60)
    app.navigate(view.TAB)
    with frames(app) as render:
        render()
    assert ('First 10 minutes' in texts) == offered
    assert any('first 10 minutes' in line for line in view.card(app).lines) == offered


def test_not_offered_without_the_recording(app, demo, texts, monkeypatch):
    monkeypatch.setattr(app, '_start', lambda *a, **k: pytest.fail('nothing to replay'))
    for change in (dict(source=None), dict(anonymized=True), dict(synthetic=True)):
        app.result, kept = changed(app.result, **change), app.result
        assert not app.can_try_version and view.card(app).lines == (view.ONLY_OWN,)
        app.try_version(Path('lhtool.exe'))
        with frames(app) as render:
            app.navigate('Overview')
            render()
            app.navigate(view.TAB)
            render()
            assert not app.draw_failures
        app.result = kept
    assert view.CHOOSE not in texts and texts.count('This session') == 3  # only on the view itself


@pytest.mark.parametrize('name', ['driver.exe', 'missing/lhtool.exe', '//server/share/lhtool.exe'])
def test_only_a_plain_local_lhtool_is_started(app, tmp_path, monkeypatch, name):
    (tmp_path / 'driver.exe').write_bytes(b'x')
    monkeypatch.setattr(app, '_start', lambda *a, **k: pytest.fail('must not run'))
    app.try_version(name if name.startswith('//') else tmp_path / name)
    assert app.error and app.status == 'Choose a file named lhtool.exe on a local disk, not a link to one.'
    assert app.version_check is None


def test_the_picker_asks_for_lhtool_only(app, monkeypatch):
    asked = []
    monkeypatch.setattr(app, '_pick_file', lambda *args: asked.append(args))
    app.pick_version()
    title, _, filters, action = asked[0]
    assert title == 'Choose the lhtool.exe of another openhouse version' and filters == ['Replay tool', 'lhtool.exe']
    assert action == app.try_version


@pytest.fixture
def opened(recorded, tmp_path, monkeypatch):
    """A report of the 200-second recording, with stand-ins that the app accepts as plain tools."""
    from walkthrough import cli

    source, scratch, tool, ran = recorded
    app = main.App(tmp_path / 'reports', scratch)
    monkeypatch.setattr(app, '_keep_tool_current', lambda: None)
    monkeypatch.setattr(main, 'stored_lhtool', Path)
    app.lhtool = source.with_name('fake_lhtool.py')
    app.load(cli.run_all(source, tmp_path / 'original', lhtool=app.lhtool, scratch_dir=scratch))
    assert not app.error, app.status
    return app, tool, ran


def finish(app):
    assert app.worker_area == 'versions' and app.busy, app.status
    app.worker.join(60)
    app.poll()
    assert not app.busy


def test_the_whole_way_in_the_app(opened, texts):
    app, tool, ran = opened
    usual = app.lhtool = tool('1.0.4', 40.)
    checks, report = list(app.checks), app.result
    with frames(app) as render:
        app.navigate(view.TAB)
        app.try_version(tool('1.0.5', 48., 47.2))
        assert view.card(app).lines == (view.BUSY,) and app.result is report
        render()
        finish(app)
        assert not app.error, app.status
        assert app.tab == view.TAB and app.status == app.version_check.summary and app.checks == checks
        assert app.version_check.repeat
        press(render, view.AGAIN)
        finish(app)
        assert ran() == ['1.0.5', '1.0.4', '1.0.5 from 0.7', '1.0.4 from 0.7'] and app.version_check.state == tv.WORSE
        texts.clear()
        render()
        assert '40 s' in texts and '48 s, 47 s' in texts and not app.draw_failures
    # The usual replay tool and the open report stay as they were.
    assert app.lhtool == usual and app.result is report and app.data is not None
    app.load(app.result, app.data)
    assert app.version_check is None and app.version_runs == {}


def test_cancel_keeps_the_last_answer_and_what_its_button_repeats(opened):
    app, tool, ran = opened
    usual = app.lhtool = tool('1.0.4', 40.)
    app.try_version(tool('1.0.5', 48.))
    finish(app)
    last = app.version_check
    assert last.state == tv.UNKNOWN and last.repeat
    slow = tool('1.0.6', 5.)
    slow.write_text('import time\ntime.sleep(30)')
    app.try_version(slow)
    app._cancel_job()
    finish(app)
    assert app.status == 'Cancelled' and app.version_check is last and len(ran()) == 2
    # Another usual tool, chosen in the meantime, is not part of this answer either.
    app.lhtool = tool('1.0.3', 5.)
    repeat, *_ = view.card(app).actions
    assert repeat.label == view.AGAIN
    repeat.run()
    finish(app)
    assert ran()[2:] == ['1.0.5 from 0.7', '1.0.4 from 0.7'] and app.version_check.names == last.names
    assert app.version_check.a.tool == usual and app.version_check.state == tv.WORSE


def test_a_failure_does_not_blame_the_usual_tool(opened, texts, monkeypatch):
    from walkthrough.app import theme

    app, tool, _ = opened
    app.lhtool = tool('1.0.4', 40.)
    new = tool('1.0.5', 5.)
    new.write_text('raise SystemExit("no")')
    app.try_version(new)
    finish(app)
    assert not app.error and app.status.startswith("Can't tell. openhouse 1.0.5 could not replay this recording.")
    colors, real = {}, imgui.text_colored
    monkeypatch.setattr(imgui, 'text_colored', lambda color, text: (colors.update({text: color}), real(color, text))[1])
    with frames(app) as render:
        render()
        texts.clear()
        render()
        assert not app.draw_failures
    # Nothing was compared: that is no good news, and no replay is counted.
    assert colors['Can\'t tell. openhouse 1.0.5 could not replay this recording. It may be older than the recording, or its '
                  'file may be damaged.'] == theme.WARN
    tools = [text for text in texts if text.startswith(('Your replay tool: ', 'The other one: '))]
    assert len(tools) == 2 and not any('replay' in text.partition(': ')[2] for text in tools)


def test_unworn_trackers_and_the_chosen_length_reach_the_check(app, tmp_path, monkeypatch):
    tool = tmp_path / 'lhtool.exe'
    tool.write_bytes(b'x')
    app.data.body['inputs'] = {'recording': {'sha256': '1' * 64}}
    app.data.body['devices'][FOOT] = dict(guess=body_roles.NOT_WORN)
    calls = []
    monkeypatch.setattr(tv, 'run', lambda *args, **options: calls.append((args, options)) or result((3.,), (3.,)))
    app.version_first = True
    app.try_version(tool)
    finish(app)
    (source, other, _), options = calls[0]
    assert (source, other) == (app.result.source, tool) and options['skip'] == {FOOT}
    assert options['first'] == tv.FIRST_S and options['expected_recording'] == '1' * 64 and not options['repeat']
    # A repeat replays the same part again, whatever is chosen for the next one.
    shown = result((3.,), (3.,))
    app.version_check, app.version_first = changed(shown, a=changed(shown.a, tool=tmp_path / 'usual.exe'), b=changed(shown.b, tool=tool)), True
    app.try_version(repeat=True)
    finish(app)
    assert calls[1][1]['first'] is None and calls[1][1]['repeat'] and calls[1][0][1] == tool
    assert calls[1][1]['lhtool'] == tmp_path / 'usual.exe'


def test_the_line_for_a_worse_version_is_not_green(app, monkeypatch):
    from walkthrough.app import theme

    colors = {}
    real = imgui.text_colored
    monkeypatch.setattr(imgui, 'text_colored', lambda color, text: (colors.update({text: color}), real(color, text))[1])
    with frames(app) as render:
        app.navigate(view.TAB)
        for a, b, color in (((2.,), (30.,), theme.WARN), ((30.,), (2.,), theme.GOOD)):
            app.version_check = result(a, b)
            app.status, app.error = app.version_check.summary, False
            colors.clear()
            render()
            line, = (text for text in colors if app.status.startswith(text.rstrip('.')))
            assert colors[line] == color
