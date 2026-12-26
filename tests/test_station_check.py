"""Did a base station move? The saved room map against a room learned from the recording alone."""

import json

import numpy as np
import pytest

from test_cli import run_cli
from test_origin import reset_is_explained
from walkthrough import replay, station_check as sc

IDS = [0xA0000001 + i for i in range(6)]
SPOTS = np.array([[0, 2.2, 0], [3, 2.3, .2], [3.1, .4, 4], [-.2, 2.4, 3.8], [1.5, 2.5, 4.1], [-.3, .5, 2]])


def quaternion(axis, degrees):
    axis = np.array(axis, float) / np.linalg.norm(axis)
    half = np.radians(degrees) / 2
    return np.array([np.cos(half), *np.sin(half) * axis])


def times(a, b):
    w, x, y, z = a
    return np.array([[w, -x, -y, -z], [x, w, -z, y], [y, z, w, -x], [z, -y, x, w]]) @ b


def room(count=6, *, moved=None, turned=None, observations=5000, frame=None, name='room'):
    """A room map. moved gives metres and turned degrees per station; frame is a different room origin."""
    bases = []
    for i in range(count):
        position = SPOTS[i] + np.array((moved or {}).get(i, (0, 0, 0)))
        turn = quaternion((.3, 1, i), 40 * i)
        if turned and i in turned:
            turn = times(quaternion((0, 1, .2), turned[i]), turn)
        if frame:
            q, shift = frame
            position = sc.extract.quat_to_matrix(q) @ position + shift
            turn = times(q, turn)
        seen = observations[i] if isinstance(observations, dict) else observations
        bases.append(dict(serial=IDS[i], observations=seen,
                          pose=dict(position=position.tolist(), orientation=turn.tolist())))
    return dict(id=name, bases=bases)


FRAME = quaternion((.1, 1, -.2), 131), np.array([4., -1., 2.])


def events(tmp_path, count=6, rows=0):
    path = tmp_path / 'events.jsonl'
    path.write_text(''.join(json.dumps(dict(base=f'LHB-{IDS[i]:08X}', channel=str(i + 1), t=1.)) + '\n'
                            for i in range(count)) + rows * (json.dumps(dict(bases=[IDS[0]], t=2.)) + '\n'),
                    encoding='utf-8')
    return path


def check(tmp_path, saved, learned, count=6):
    return sc.evaluate(dict(rooms=saved if isinstance(saved, list) else [saved]), dict(rooms=[learned]),
                       events(tmp_path, count))


def test_unchanged_room_in_another_frame(tmp_path):
    result = check(tmp_path, room(), room(frame=FRAME))
    assert [s.state for s in result.stations] == ['same'] * 6
    assert result.summary == 'No station moved. All 6 stations are where the map says.'
    assert result.lines()[1] == 'Base station 1: where the map says'
    assert sc.RELEARN not in result.lines()


def test_normal_scatter_is_not_a_move(tmp_path):
    scatter = {i: np.random.default_rng(i).normal(0, .003, 3) for i in range(6)}
    result = check(tmp_path, room(), room(frame=FRAME, moved=scatter, turned={i: .3 for i in range(6)}))
    assert not result.moved


@pytest.mark.parametrize('change,text', [
    (dict(moved={2: (.03, 0, .04)}), 'Base station 3: moved about 5 cm'),
    (dict(moved={2: (1.1, 0, 0)}), 'Base station 3: moved about 110 cm'),
    (dict(turned={2: 2.4}), 'Base station 3: turned about 2 degrees'),
    (dict(turned={2: 25}, moved={2: (.03, 0, .04)}),
     'Base station 3: moved about 5 cm and turned about 25 degrees'),
])
def test_one_moved_station_does_not_blame_the_others(tmp_path, change, text):
    result = check(tmp_path, room(), room(frame=FRAME, **change))
    assert [s.text() for s in result.moved] == [text]
    assert result.summary == '1 of 6 checked stations is not where the map says.'
    assert result.lines()[-1] == sc.RELEARN


def test_two_moved_stations(tmp_path):
    result = check(tmp_path, room(), room(frame=FRAME, moved={0: (.02, 0, 0), 4: (0, .2, 0)}))
    assert [s.channel for s in result.moved] == ['1', '5']
    assert result.summary == '2 of 6 checked stations are not where the map says.'


def test_no_majority_names_no_station(tmp_path):
    moved = {0: (.2, 0, 0), 1: (0, .3, 0), 2: (0, 0, .4)}
    result = check(tmp_path, room(), room(frame=FRAME, moved=moved))
    assert result.summary == sc.DISAGREE and not result.moved
    assert {s.state for s in result.stations} == {'unknown'}


def test_little_light_is_not_a_move(tmp_path):
    seen = {i: 5000 for i in range(6)} | {3: 200}
    result = check(tmp_path, room(), room(frame=FRAME, observations=seen, moved={3: (.5, 0, 0)}))
    assert [s.state for s in result.stations].count('unknown') == 1 and not result.moved
    assert 'Base station 4: not enough light to tell' in result.lines()
    assert result.summary == '5 stations are where the map says. 1 could not be checked.'


@pytest.mark.parametrize('count', [1, 2])
def test_too_few_stations(tmp_path, count):
    result = check(tmp_path, room(count), room(count, moved={0: (.5, 0, 0)}), count)
    assert result.summary == sc.FEW and not result.moved


def test_older_rooms_in_the_saved_map_are_ignored(tmp_path):
    old = room(2, moved={0: (2, 0, 0)}, name='old')
    assert not check(tmp_path, [old, room()], room(frame=FRAME)).moved


@pytest.mark.parametrize('rows,state', [(sc.ORIGIN_ROWS, 'same'), (sc.ORIGIN_ROWS - 1, 'unknown')])
def test_origin_of_the_learned_room_needs_light_too(tmp_path, rows, state):
    learned = room(4, frame=FRAME)
    learned['bases'][0].update(origin=True, observations=1)
    result = sc.evaluate(dict(rooms=[room(4)]), dict(rooms=[learned]), events(tmp_path, 4, rows))
    assert not result.problem and [s.state for s in result.stations] == [state, 'same', 'same', 'same']


def test_three_stations_need_a_clearer_move(tmp_path):
    small = check(tmp_path, room(3), room(3, frame=FRAME, turned={1: 1.8}), 3)
    assert not small.moved and not small.problem
    large = check(tmp_path, room(3), room(3, frame=FRAME, moved={1: (.3, 0, .4)}), 3)
    assert large.problem == sc.THREE and not large.moved


def test_three_stations_never_name_a_culprit(tmp_path):
    """One station moved, or the other two moved together: the same picture when only three are on."""
    shift = (.06, 0, .08)
    one = check(tmp_path, room(3), room(3, frame=FRAME, moved={1: shift}), 3)
    pair = check(tmp_path, room(3), room(3, frame=FRAME, moved={0: shift, 2: shift}), 3)
    for result in (one, pair):
        assert result.summary == sc.THREE and not result.moved
        assert result.lines() == [
            sc.THREE, 'Base station 1: fits one other station, which is too few to tell',
            'Base station 2: does not fit the other two: about 10 cm and 0 degrees off',
            'Base station 3: fits one other station, which is too few to tell', sc.MORE_STATIONS]
        assert sc.RELEARN not in result.lines() and 'Reset room' not in ' '.join(result.lines())
    assert 'whether it moved or the other two did' in sc.THREE
    # A room with more stations of which only three are well measured on both sides is the same case.
    seen = {i: 5000 for i in range(4)} | {3: 200}
    thin = check(tmp_path, room(4), room(4, frame=FRAME, observations=seen, moved={1: shift}), 4)
    assert thin.summary == sc.THREE and not thin.moved
    assert 'Base station 4: not enough light to tell' in thin.lines()
    # Three stations that agree are still a clean answer.
    assert check(tmp_path, room(3), room(3, frame=FRAME), 3).summary == 'No station moved. All 3 stations are where the map says.'


@pytest.mark.parametrize('moved', [
    {1: (.06, 0, .08), 2: (.06, 0, .08)},      # two of four moved together: two pairs, no majority
    {1: (.06, 0, .08), 2: (0, .2, 0)},         # two of four moved each their own way
])
def test_two_of_four_moved_names_no_single_station(tmp_path, moved):
    result = check(tmp_path, room(4), room(4, frame=FRAME, moved=moved), 4)
    assert result.summary == sc.DISAGREE and not result.moved
    assert result.lines() == [sc.DISAGREE, *(f'Base station {n}: could not tell' for n in (1, 2, 3, 4)), sc.RESET]
    assert 'do not agree with each other' in sc.DISAGREE and 'Reset room' not in sc.DISAGREE


def test_one_of_four_is_named_because_three_agree(tmp_path):
    result = check(tmp_path, room(4), room(4, frame=FRAME, moved={1: (.06, 0, .08)}), 4)
    assert [s.text() for s in result.moved] == ['Base station 2: moved about 10 cm'] and not result.problem


def test_reset_room_is_never_named_without_a_reason_a_copy_and_its_cost():
    for text in (sc.RELEARN, sc.RESET):
        assert reset_is_explained(text), text
    assert sc.RESET.startswith('Only if tracking stays off after you restart SteamVR: first save a bug report')
    assert sc.RELEARN.startswith('openhouse usually relearns a moved station by itself. Only if tracking is still off '
                                 'next time: first save a bug report')
    for text in (sc.DISAGREE, sc.THREE, sc.FEW, sc.THIN_MAP, sc.AMBIGUOUS, sc.MORE_STATIONS, sc.ORIGIN_ABSENT):
        assert 'Reset room' not in text


def test_saved_origin_that_was_not_seen_is_said_to_be_unchecked(tmp_path):
    saved = room(5)
    saved['bases'][4].update(origin=True, observations=1)
    result = check(tmp_path, saved, room(4, frame=FRAME), 4)       # the recording has four of the five
    assert result.summary == 'No station moved. All 4 stations are where the map says.'
    assert result.notes == (sc.ORIGIN_ABSENT,) and result.lines()[-1] == sc.ORIGIN_ABSENT
    assert all('(origin)' not in line for line in result.lines())
    moved = check(tmp_path, saved, room(4, frame=FRAME, moved={1: (.06, 0, .08)}), 4)
    assert moved.lines()[-2:] == [sc.ORIGIN_ABSENT, sc.RELEARN]


def test_saved_origin_is_marked_when_it_was_checked(tmp_path):
    saved = room(4)
    saved['bases'][1].update(origin=True, observations=1)
    learned = room(4, frame=FRAME, moved={1: (.06, 0, .08)})
    result = check(tmp_path, saved, learned, 4)
    assert [s.text() for s in result.moved] == ['Base station 2 (origin): moved about 10 cm']
    assert result.notes == () and [s.origin for s in result.stations] == [False, True, False, False]
    assert check(tmp_path, saved, room(4, frame=FRAME), 4).lines()[2] == 'Base station 2 (origin): where the map says'


def test_unmeasured_saved_position_is_not_a_move(tmp_path):
    for count in (1, sc.MEASURED - 1):
        saved = room()
        saved['bases'][2]['observations'] = count
        result = check(tmp_path, saved, room(frame=FRAME, moved={2: (.12, 0, 0)}))
        assert not result.moved
        assert 'Base station 3: the map has no settled position to compare with' in result.lines()
    saved = room()
    for base in saved['bases']:
        base['observations'] = sc.MEASURED  # just enough: compared
    result = check(tmp_path, saved, room(frame=FRAME, moved={2: (.12, 0, 0)}))
    assert [s.text() for s in result.moved] == ['Base station 3: moved about 12 cm']


def test_thin_map_says_it_is_the_map(tmp_path):
    saved = room(4)
    for base in saved['bases'][1:]:
        base['observations'] = sc.MEASURED // 2
    result = check(tmp_path, saved, room(4, frame=FRAME, moved={2: (.12, 0, 0)}), 4)
    assert result.summary == sc.THIN_MAP and not result.moved
    assert result.lines().count('Base station 3: the map has no settled position to compare with') == 1


def test_station_without_a_channel_is_still_listed(tmp_path):
    result = check(tmp_path, room(), room(frame=FRAME, moved={5: (.5, 0, 0)}), 5)
    assert [s.text() for s in result.moved] == ['Base station with an unknown channel: moved about 50 cm']


def test_no_answer_is_not_blamed_on_light(tmp_path):
    result = check(tmp_path, room(), room(frame=FRAME, moved={0: (.2, 0, 0), 1: (0, .3, 0), 2: (0, 0, .4)}))
    assert result.lines()[1] == 'Base station 1: could not tell'


def test_a_move_must_not_depend_on_which_saved_layout_is_right(tmp_path):
    now, stale = room() | dict(updated=5), room(moved={1: (1, 0, 0)}) | dict(updated=9)
    result = check(tmp_path, [now, stale], room(frame=FRAME))
    assert result.summary == sc.AMBIGUOUS and not result.moved
    assert not check(tmp_path, [now, stale | dict(updated=1)], room(frame=FRAME)).problem


def test_three_stations_that_do_not_fit_one_saved_layout_may_fit_another(tmp_path):
    older, newer = room(3) | dict(updated=1), room(3, moved={1: (.12, 0, 0)}) | dict(updated=5)
    result = check(tmp_path, [older, newer], room(3, frame=FRAME), 3)
    assert result.lines() == [sc.AMBIGUOUS, *(f'Base station {n}: could not tell' for n in (1, 2, 3))]
    assert check(tmp_path, [newer], room(3, frame=FRAME), 3).problem == sc.THREE


@pytest.fixture
def recorded(run_cli, tmp_path):
    """The synthetic recording with a three-station map and a tool that learns a room of its own."""
    _, source, scratch = run_cli
    source.with_name('roommap.json').write_text(json.dumps(dict(rooms=[room(4)])), encoding='utf-8')
    learned = room(4, frame=FRAME, moved={1: (.06, 0, .08)})
    tool = source.with_name('learning_lhtool.py')
    lines = events(tmp_path, 4).read_text(encoding='utf-8')
    tool.write_text(f'''\
from pathlib import Path
import sys
args = sys.argv[1:]
assert args[args.index('--room') + 1] == 'roommap.json'
assert not Path('roommap.json').exists(), 'started with a map'
assert args[args.index('--to') + 1] == '600.0'
Path('trace.jsonl').write_text('{{}}\\n')
Path('roommap.json').write_text({json.dumps(json.dumps(dict(rooms=[learned])))})
print({lines!r})
''', encoding='utf-8')
    return source, scratch, tool


def test_replays_without_the_saved_map(recorded):
    source, scratch, tool = recorded
    before = {path: path.read_bytes() for path in source.parent.iterdir() if path.is_file()}
    stages = []
    result = sc.run(source, scratch, lhtool=tool, progress=lambda *stage: stages.append(stage))
    assert [s.text() for s in result.moved] == ['Base station 2: moved about 10 cm']
    assert {path: path.read_bytes() for path in before} == before
    assert not list(scratch.iterdir())
    assert stages[-1] == ('Comparing the base stations', .9)


def test_command(recorded, capsys):
    from walkthrough import cli

    source, scratch, tool = recorded
    args = ['stations', str(source), '--lhtool', str(tool), '--scratch-dir', str(scratch), '--anonymize']
    assert cli.main(args) == 0
    out, err = capsys.readouterr()
    assert out.splitlines()[0] == '1 of 4 checked stations is not where the map says.'
    assert source.name not in out + err and 'LHB-' not in out + err


def test_changed_inputs_are_refused(recorded):
    source, scratch, tool = recorded
    with pytest.raises(replay.InputError, match='changed'):
        sc.run(source, scratch, lhtool=tool, expected_room='0' * 64)
    with pytest.raises(replay.InputError, match='changed'):
        sc.run(source, scratch, lhtool=tool, expected_recording='0' * 64)


def test_no_room_learned(recorded):
    source, scratch, tool = recorded
    text = tool.read_text(encoding='utf-8')
    tool.write_text(''.join(line for line in text.splitlines(True) if not line.startswith("Path('roommap.json')")),
                    encoding='utf-8')
    assert sc.run(source, scratch, lhtool=tool).summary == sc.FEW
    tool.write_text(tool.read_text(encoding='utf-8') + 'sys.exit(3)\n', encoding='utf-8')
    with pytest.raises(replay.LHToolError):
        sc.run(source, scratch, lhtool=tool)


def test_old_tool_is_named(recorded):
    source, scratch, tool = recorded
    tool.with_name('VERSION.txt').write_text('1.0.2\n', encoding='utf-8')
    assert sc.run(source, scratch, lhtool=tool).summary == sc.OLD_TOOL


def test_unusable_learned_room(recorded):
    source, scratch, tool = recorded
    tool.write_text(tool.read_text(encoding='utf-8').replace('"rooms\\"', '"nothing\\"').replace('rooms', 'nothing'),
                    encoding='utf-8')
    assert sc.run(source, scratch, lhtool=tool).summary == sc.FEW


@pytest.fixture
def opened(recorded, tmp_path, monkeypatch):
    pytest.importorskip('imgui_bundle')
    from walkthrough import cli
    from walkthrough.app.main import App

    source, scratch, tool = recorded
    app = App(tmp_path / 'reports', scratch)
    monkeypatch.setattr(app, '_keep_tool_current', lambda: None)
    app.lhtool = source.with_name('fake_lhtool.py')
    app.load(cli.run_all(source, tmp_path / 'original', lhtool=app.lhtool, scratch_dir=scratch))
    app.lhtool = tool
    return app


def test_app_check(opened, monkeypatch):
    from test_app_safety import frames, press
    from walkthrough.app import tips

    shown = []
    for name in ('text', 'colored'):
        draw = getattr(tips, name)
        monkeypatch.setattr(tips, name, lambda *a, _draw=draw, **k: (shown.append(a[-1]), _draw(*a, **k))[1])
    opened.navigate('Base stations')
    checks = list(opened.checks)
    with frames(opened) as render:
        press(render, 'Check for moved stations')
        assert opened.worker_area == 'stations'
        opened.worker.join(30)
        opened.poll()
        assert not opened.error, opened.status
        assert opened.checks == checks
        assert opened.status == '1 of 4 checked stations is not where the map says.'
        assert opened.tab == 'Base stations' and opened.data is not None
        shown.clear()
        render()
        assert 'Base station 2: moved about 10 cm' in shown and sc.RELEARN in shown
    assert not opened.draw_failures
    opened.load(opened.result, opened.data)
    assert opened.station_check is None
    opened.station_check = sc.Check(())
    opened._start(lambda *_: 1 / 0)
    assert opened.station_check is None
    opened.worker.join(30)


def test_app_shows_that_the_check_still_runs(opened, monkeypatch):
    shown, start = [], opened._start

    def slow(*args, progress, **options):
        for text, fraction in (('Checking the recording', .01), (replay.CUT_OFF_NOTE, .06), ('Replaying recording (normal speed)', .08),
                               ('Replaying recording (10 s elapsed)', .08), ('Replaying recording (20 s elapsed)', .08),
                               ('Comparing the base stations', .9)):
            progress(text, fraction)
        return sc.Check((), sc.FEW)

    def watched(task, **options):
        start(lambda progress, cancel: task(lambda *step: (shown.append(step), progress(*step)), cancel), **options)

    monkeypatch.setattr(sc, 'run', slow)
    monkeypatch.setattr(opened, '_start', watched)
    checks = list(opened.checks)
    opened.check_stations()
    opened.worker.join(30)
    opened.poll()
    assert shown == [('Checking the recording and replay tool', .08)] * 2 + [
        ('Checking the base stations (normal speed)', .08), ('Checking the base stations (10 s elapsed)', .08),
        ('Checking the base stations (20 s elapsed)', .08), ('Comparing the base stations', .9)]
    assert opened.status == sc.FEW and not opened.error and opened.checks == checks


def test_app_shows_what_the_check_could_not_tell(opened, monkeypatch):
    from test_app_safety import frames
    from walkthrough.app import tips

    shown = []
    for name in ('text', 'colored'):
        draw = getattr(tips, name)
        monkeypatch.setattr(tips, name, lambda *a, _draw=draw, **k: (shown.append(a[-1]), _draw(*a, **k))[1])
    opened.navigate('Base stations')
    odd = sc.Station('2', sc.UNKNOWN, 10., 0., f'{sc.ODD}: about 10 cm and 0 degrees off')
    opened.station_check = sc.Check((odd,), sc.THREE, (sc.MORE_STATIONS, sc.ORIGIN_ABSENT))
    with frames(opened) as render:
        render()
        for line in (sc.THREE, odd.text(), sc.MORE_STATIONS, sc.ORIGIN_ABSENT):
            assert line in shown, line
        assert sc.RELEARN not in shown
    assert not opened.draw_failures


def test_app_offers_no_check_without_the_recording(opened):
    from dataclasses import replace

    assert opened.can_check_stations
    for change in (dict(source=None), dict(anonymized=True), dict(synthetic=True)):
        result, opened.result = opened.result, replace(opened.result, **change)
        assert not opened.can_check_stations
        opened.check_stations()
        assert not opened.busy
        opened.result = result
    opened.anonymize = True
    assert not opened.can_check_stations
