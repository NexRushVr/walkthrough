"""Would another openhouse version have tracked this recording better? Two replays of one recording, compared."""

import json
import math
from pathlib import Path
import struct

import pytest

from fixtures.make_synthetic import DEVICES
from test_cli import run_cli
from walkthrough import compare, replay, tool_identity, try_version as tv

FOOT, HAND, WAIST = 'LHR-ABCDEF01', 'LHR-ABCDEF02', 'LHR-ABCDEF03'
OLD, NEW = replay.Build('1.0.4', 'a' * 40), replay.Build('1.0.5', 'b' * 40)


def one(states, end=300.):
    """A replay from {device: [(since, state), ...]}. With pairs of numbers instead: lost in between, else tracked."""
    spans = {}
    for device, changes in states.items():
        if changes and not isinstance(changes[0][1], str):
            changes = [(0., 'tracking'), *(item for a, b in changes for item in ((a, 'lost'), (b, 'tracking')))]
        spans[device] = tuple(changes or [(0., 'tracking')])
    return tv.Run(end, spans)


def tool_of(build, runs=(), code='a', version=None):
    return tv.Side(build, Path('lhtool.exe'), tuple(map(one, runs)), code * 64, version)


def check(a, b, *, sides=None, **options):
    """Compare two lists of replays, 1.0.4 (A) with 1.0.5 (B)."""
    a, b = sides(a, b) if sides else (tool_of(OLD, a), tool_of(NEW, b, 'b'))
    return tv.evaluate(a, b, seconds=300., **options)


def gaps(seconds, count=4, start=10):
    """That many seconds without tracking, in moments of one length that are far apart."""
    return [(start + 40 * i, start + 40 * i + seconds / count) for i in range(count)]


MUCH, LITTLE = {FOOT: gaps(32), HAND: []}, {FOOT: gaps(4), HAND: []}


def test_better_worse_and_the_same():
    result = check([MUCH], [LITTLE])
    assert result.state == tv.BETTER and not result.repeat
    assert result.summary == 'In replay, openhouse 1.0.5 did better: 28 seconds less without tracking.'
    result = check([LITTLE], [MUCH])
    assert result.state == tv.WORSE
    assert result.summary == 'In replay, openhouse 1.0.5 did worse: 28 seconds more without tracking.'
    result = check([MUCH], [MUCH])
    assert result.state == tv.SAME and not result.repeat and not result.moments
    assert result.summary == 'In replay, openhouse 1.0.4 and openhouse 1.0.5 did about the same.'
    assert result.totals == ((32.,), (32.,))


def test_moments_where_only_one_version_tracked():
    result = check([{FOOT: [(10, 40), (100, 101)], HAND: [(50, 55)]}], [{FOOT: [(10, 12), (100, 101)], HAND: []}])
    assert [(m.device, m.start, m.end, m.by_other) for m in result.moments] == [(FOOT, 12, 40, True), (HAND, 50, 55, True)]
    result = check([{FOOT: []}], [{FOOT: [(20, 20.1), (30, 30.5), (30.6, 40)]}])
    # Too short to list, and two pieces that belong together.
    assert [(m.start, m.end, m.by_other) for m in result.moments] == [(30, 40, False)]


def test_a_small_difference_counts_for_nobody():
    def more(seconds):
        return check([{FOOT: gaps(8), HAND: []}], [{FOOT: gaps(8 + seconds), HAND: []}])

    results = [more(s) for s in (2, 4, 8, 12)]
    assert [r.state for r in results] == [tv.SAME, tv.SAME, tv.UNKNOWN, tv.WORSE]
    assert [r.repeat for r in results] == [False, True, True, False] and results[0].limit == tv.SPREAD_S
    assert results[2].summary == "Can't tell yet. In replay, openhouse 1.0.5 had 8 seconds more without tracking."
    assert results[2].doubt == tv.CLOSE and not results[3].doubt
    # One replay against itself, started 0.7 s later, differed by 4.1 s in two minutes.
    short = check([{FOOT: []}], [{FOOT: gaps(4.1, 3)}])
    assert short.state == tv.SAME


def test_too_few_moments_are_no_answer_and_a_repeat_does_not_make_them_one():
    def state(a, b, runs=1):
        result = check([a] * runs, [b] * runs)
        assert (result.doubt == tv.FEW) == (result.state == tv.UNKNOWN) and not result.repeat
        return result.state

    for runs in (1, 2):
        for count, answer in ((1, tv.UNKNOWN), (2, tv.UNKNOWN), (3, tv.WORSE), (5, tv.WORSE)):
            assert state({FOOT: [], HAND: []}, {FOOT: gaps(30, count), HAND: []}, runs) == answer, count
        # Nearly all of it is one moment, whatever the small ones say.
        assert state({FOOT: []}, {FOOT: [(10, 70), *gaps(4, 4, 100)]}, runs) == tv.UNKNOWN
        # Three moments of 10 s for one version and two for the other can be a coin that was thrown five times.
        assert state({FOOT: gaps(20, 2, 200), HAND: []}, {FOOT: gaps(40, 4), HAND: []}, runs) == tv.UNKNOWN
    result = check([{FOOT: []}], [{FOOT: gaps(30, 1)}])
    assert result.summary == "Can't tell yet. In replay, openhouse 1.0.5 had 30 seconds more without tracking."


def test_several_trackers_dark_in_one_span_are_one_moment():
    base, dark = {FOOT: [], HAND: [], WAIST: []}, {FOOT: [(100, 130)], HAND: [(101, 131)], WAIST: [(134, 164)]}
    for a, b in ((base, dark), (dark, base)):
        result = check([a], [b])
        assert result.state == tv.UNKNOWN and result.doubt == tv.FEW and abs(result.change) == 90
    apart = {FOOT: [(100, 130)], HAND: [(140, 170)], WAIST: [(200, 230)]}
    assert check([base], [apart]).state == tv.WORSE


def test_a_long_gap_of_both_does_not_hide_a_loss():
    drawer = [(60, 1560)]  # two controllers put away for 25 minutes
    lost = {FOOT: [(100 + 200 * i, 120 + 200 * i) for i in range(7)], HAND: drawer, WAIST: drawer}
    a, b = ([one(side, 1800.)] for side in ({FOOT: [], HAND: drawer, WAIST: drawer}, lost))
    sides = [tv.Side(build, Path('lhtool.exe'), tuple(runs), code * 64) for build, runs, code in ((OLD, a, 'a'), (NEW, b, 'b'))]
    result = tv.evaluate(*sides, seconds=1800.)
    assert result.state == tv.WORSE and result.change == 140
    assert result.limit == pytest.approx(9)  # one second for each of the two long gaps, and 5 % of the foot's
    assert result.rows[0].limit == pytest.approx(7)


def test_repeats_settle_a_close_call_or_show_the_versions_own_spread():
    a, b = {FOOT: gaps(8)}, {FOOT: gaps(16)}
    assert check([a], [b]).repeat and check([a, a], [b]).repeat
    settled = check([a, a], [b, b])
    assert settled.state == tv.WORSE and not settled.repeat
    # The same version was as far apart from itself as the two versions are.
    own = check([a, {FOOT: gaps(24)}], [b, {FOOT: gaps(32)}])
    assert own.state == tv.UNKNOWN and own.repeat and own.change == 8 and own.limit == 16
    assert own.summary.endswith('had 8 seconds more without tracking.') and own.doubt == tv.OWN


def test_repeated_replays_must_agree_on_a_moment():
    result = check([{FOOT: [(10, 40)]}, {FOOT: [(10, 30)]}], [{FOOT: []}, {FOOT: [(15, 20)]}])
    assert [(m.start, m.end) for m in result.moments] == [(20, 30), (10, 15)]  # longest first


def test_a_gap_counts_the_same_whatever_a_version_calls_it():
    lost = [(0, 'uninitialized'), (5, 'tracking'), (50, 'coasting'), (52, 'lost'), (60, 'acquiring'), (61, 'tracking')]
    held = [(0, 'tracking'), (50, 'coasting'), (61, 'tracking')]
    result = check([{FOOT: lost}], [{FOOT: held}])
    assert result.state == tv.SAME and result.totals == ((11.,), (11.,)) and not result.moments
    assert result.rows[0].gaps_a == result.rows[0].gaps_b == (1,)


def test_a_gap_that_began_before_the_other_version_started_is_an_interruption():
    early = [(0, 'uninitialized'), (5, 'tracking'), (12, 'lost'), (30, 'tracking')]
    row, = check([{FOOT: early}], [{FOOT: [(0, 'uninitialized'), (20, 'tracking')]}]).rows
    assert (row.a, row.gaps_a, row.b, row.gaps_b) == ((10.,), (1,), (0.,), (0,))


def test_a_tracker_found_much_later_was_missing_until_then():
    def at(second):
        return {FOOT: [(0, 'uninitialized'), *([(second, 'tracking')] if second < 300 else [])], HAND: []}

    same = check([at(20)], [at(20)])
    assert same.totals == ((0.,), (0.,)) and not same.late and same.summary.endswith(' did about the same.')
    # Two real versions started 8 seconds apart on every tracker. That is said, but it is not a loss.
    for a, b in ((20, 28.3), (28.3, 20)):
        short = check([at(a)], [at(b)])
        assert short.totals == ((0.,), (0.,)) and short.late == ((FOOT, pytest.approx(b - a), False),)
        assert short.summary == 'In replay, openhouse 1.0.4 and openhouse 1.0.5 did about the same, but not at the start.'
    for second, late in ((290, 270.), (300, math.inf)):  # one second of tracking at the end does not hide it
        for a, b, sign in ((20, second, 1), (second, 20, -1)):
            result = check([at(a)], [at(b)])
            assert result.state == tv.UNKNOWN and result.doubt == tv.FEW  # it is one moment
            assert result.late == ((FOOT, sign * late, True),) and result.change == sign * (min(second, 300) - 20)
            assert [(m.start, m.end) for m in result.moments] == [(20, min(second, 300))]
            assert result.rows[0].gaps_a == result.rows[0].gaps_b == (0,)  # not an interruption


def test_a_device_switched_off_counts_for_neither():
    off = [(0, 'tracking'), (100, 'lost'), (101, 'disconnected')]
    result = check([{FOOT: off, HAND: []}], [{FOOT: off, HAND: []}])
    assert result.totals == ((1.,), (1.,))
    # Only one version called it disconnected: the other one lost it.
    result = check([{FOOT: off, HAND: []}], [{FOOT: [(0, 'tracking'), (100, 'lost')], HAND: []}])
    assert result.totals == ((200.,), (200.,)) and 'sent nothing' in tv.COUNTED


def test_unworn_trackers_are_left_out():
    result = check([{FOOT: [], WAIST: [(10, 200)]}], [{FOOT: [], WAIST: []}], skip={WAIST})
    assert result.state == tv.SAME and [row.device for row in result.rows] == [FOOT]


def test_what_cannot_be_compared_is_said():
    nothing = {FOOT: [(0, 'uninitialized')]}
    result = check([{FOOT: []}], [nothing])
    assert result.state == tv.UNKNOWN and not result.repeat
    assert result.summary == ("Can't tell. openhouse 1.0.5 tracked nothing in this recording. "
                              'It may not know its room map or your trackers.')
    assert check([nothing], [{FOOT: []}]).problem.startswith('openhouse 1.0.4 tracked nothing')
    assert check([{FOOT: []}], [{HAND: []}]).problem == tv.OTHER_TRACKERS
    short = [(0, 'tracking'), (compare.MIN_POSE_S - 1, 'lost')]
    assert check([{FOOT: short}], [{FOOT: short}]).problem == compare.LITTLE_TRACKING
    assert check([{FOOT: []}], [{FOOT: []}], skip={FOOT}).problem == compare.LITTLE_TRACKING


def test_a_tracker_that_only_one_version_knows_does_not_stop_the_comparison():
    result = check([{FOOT: MUCH[FOOT]}], [{FOOT: LITTLE[FOOT], HAND: []}])
    assert result.state == tv.BETTER and result.only == ((HAND, True),) and [row.device for row in result.rows] == [FOOT]
    assert check([{FOOT: [], HAND: []}], [{FOOT: []}]).only == ((HAND, False),)
    assert check([{FOOT: [], HAND: []}], [{FOOT: []}], skip={HAND}).only == ()


BOTH = 'your replay tool (aaaaaaaa)', 'the other lhtool (bbbbbbbb)'


@pytest.mark.parametrize('a, b, expected, said', [
    # (version file beside it, version in the file itself)
    ((OLD, None), (NEW, None), ('openhouse 1.0.4', 'openhouse 1.0.5'), None),
    ((OLD, '1.0.4'), (replay.Build(), '1.0.5'), ('openhouse 1.0.4', 'openhouse 1.0.5'), None),
    # One version, two builds: other commits, or only other compile options. The files alone do not tell which.
    ((replay.Build('1.0.5', 'c' * 40), '1.0.5'), (NEW, '1.0.5'), BOTH, 'Both files say version 1.0.5'),
    ((NEW, '1.0.5'), (NEW, '1.0.5'), BOTH, 'Both files say version 1.0.5'),
    # A version file that lies beside another build is not believed.
    ((OLD, '1.0.5'), (NEW, '1.0.5'), BOTH, 'Both files say version 1.0.5'),
    ((replay.Build(), None), (NEW, '1.0.5'), BOTH, 'Walkthrough cannot read a version from your replay tool,'),
    ((replay.Build(), None), (replay.Build(), None), BOTH, 'from your replay tool and the other lhtool,'),
])
def test_versions_are_only_named_when_the_files_tell_them_apart(a, b, expected, said):
    result = check([MUCH], [LITTLE], sides=lambda x, y: (tool_of(a[0], x, 'a', a[1]), tool_of(b[0], y, 'b', b[1])))
    assert result.names == expected
    assert result.summary.startswith(f'In replay, {expected[1]} did better: ')
    assert said in result.alike if said else result.alike is None


def exe(path, *versions):
    """A file with Windows version details like those of lhtool.exe."""
    def text(value):
        data = value.encode('utf-16le') + b'\0\0'
        return data + b'\0' * (-len(data) % 4)

    path.parent.mkdir(exist_ok=True)
    path.write_bytes(b'MZ' + bytes(200) + text('VS_VERSION_INFO') + b''.join(
        bytes([1, 0]) + text(key) + text(value) + b'\x20\0' for key, value in versions) + bytes(50))
    return path


def test_the_version_in_the_file_is_read_without_starting_it(tmp_path, monkeypatch):
    monkeypatch.setattr(replay.subprocess, 'Popen', lambda *_, **__: pytest.fail('started'))
    good = exe(tmp_path / 'lhtool.exe', ('CompanyName', 'openhouse project'), ('FileVersion', '1.0.5'), ('ProductVersion', '1.0.5'))
    assert tool_identity.file_version(good) == '1.0.5'
    assert tool_identity.file_version(exe(tmp_path / 'lhtool.exe', ('FileVersion', '1.0.4'), ('ProductVersion', '1.0.5'))) is None
    assert tool_identity.file_version(exe(tmp_path / 'lhtool.exe', ('FileVersion', 'one'))) is None
    assert tool_identity.file_version(exe(tmp_path / 'lhtool.exe')) is None and tool_identity.file_version(tmp_path / 'none.exe') is None


def test_amounts():
    assert [tv.amount(s) for s in (.4, 1, 1.04, 9.96, 28.3, 89, 90, 125.2)] == [
        '0.4 seconds', '1 second', '1 second', '10 seconds', '28 seconds', '89 seconds', '1:30 minutes', '2:05 minutes']


def rows(tmp_path, *lines):
    path = tmp_path / 'trace.jsonl'
    path.write_text(''.join((line if isinstance(line, str) else json.dumps(line)) + '\n' for line in lines), encoding='utf-8')
    return path


def test_read_keeps_the_changes_on_the_recording_clock(tmp_path):
    trace = rows(tmp_path, dict(t=105., serial=FOOT, state='uninitialized'), dict(t=105.05, serial=FOOT, state='tracking', new=1),
                 dict(t=106., serial=FOOT, state='tracking'), dict(t=106., event='no state here'), dict(t=107., serial=FOOT, state='lost'),
                 dict(t=107.5, serial=HAND, state='tracking'))
    run = tv.read(trace, 100.)
    assert run.states == {FOOT: ((5., 'uninitialized'), (pytest.approx(5.05), 'tracking'), (7., 'lost')), HAND: ((7.5, 'tracking'),)}
    assert run.end == 7.5


@pytest.mark.parametrize('line', [
    dict(t=1., serial=FOOT, state='occluded'), dict(t=1., state='tracking'), dict(serial=FOOT, state='tracking'),
    dict(t='1', serial=FOOT, state='tracking'), dict(t=1., serial=3, state='tracking'), '{"state": ', '["state"]', '{}'])
def test_a_trace_that_is_not_understood_is_never_guessed(tmp_path, line):
    with pytest.raises(tv.UnknownTrace):
        tv.read(rows(tmp_path, line), 0.)


def test_every_known_state_is_one_the_report_knows_or_startup():
    from walkthrough.app import finding

    assert tv.STATES == {*finding.KINDS, 'uninitialized'}


TOOL = '''\
import json, os, sys
from pathlib import Path
args = sys.argv[1:]
assert args[:2] == ['session', 'capture.lhraw']
assert Path('roommap.json').read_text() == Path({room!r}).read_text()
def option(name, default):
    return float(args[args.index(name) + 1]) if name in args else default
later, to = option('--from', 0.), option('--to', 200.)
with open({log!r}, 'a') as log:
    log.write({name!r} + (f' from {{later}}' if later else '') + (f' to {{to}}' if '--to' in args else '') + '\\n')
count = Path({log!r}).read_text().count({name!r})
part = {lost!r}[min(count, len({lost!r})) - 1] / 8
with open('trace.jsonl', 'x') as trace:
    for i in range(int(later * 10), int(min(to, {end!r}) * 10)):
        for device in {devices!r}:
            dark = any(since <= i / 10 < since + part for since in range(20, 180, 22))
            state = {state!r} if device == {devices!r}[1] and dark else 'tracking'
            trace.write(json.dumps(dict(t=100. + i / 10, serial=device, state=state)) + '\\n')
print('{{}}')
'''


@pytest.fixture
def recorded(run_cli, tmp_path):
    """A 200-second recording and stand-in tools of three versions, each in a release folder of its own.

    A tool gets the seconds it loses one device in its first, second, ... replay, in eight moments of the same length."""
    _, source, scratch = run_cli
    with source.open('ab') as capture:
        for endpoint in (1, 2):
            capture.write(struct.pack('<BdHBHB', 2, 300., endpoint, 1, 1, 1))
    log = tmp_path / 'replays.txt'
    log.write_text('')

    def tool(version, *lost, state='lost', end=200.):
        folder = tmp_path / f'openhouse-{version}'
        folder.mkdir()
        (folder / 'VERSION.txt').write_text(version + '\n')
        path = folder / 'lhtool.py'
        path.write_text(TOOL.format(room=str(source.with_name('roommap.json')), log=str(log), name=version, lost=lost,
                                    devices=DEVICES, state=state, end=end))
        return path

    return source, scratch, tool, lambda: log.read_text().splitlines()


def test_both_versions_replay_the_same_recording(recorded):
    source, scratch, tool, ran = recorded
    before = {path: path.read_bytes() for path in source.parent.iterdir()}
    stages = []
    result = tv.run(source, tool('1.0.5', 5.), scratch, lhtool=tool('1.0.4', 45.),
                    progress=lambda *stage: stages.append(stage))
    assert result.state == tv.BETTER, result.summary
    assert result.summary == 'In replay, openhouse 1.0.5 did better: 40 seconds less without tracking.'
    assert ran() == ['1.0.5', '1.0.4']
    assert len(result.moments) == 8 and {m.device for m in result.moments} == {DEVICES[1]}
    assert min((round(m.start, 3), round(m.end, 3)) for m in result.moments) == (20.7, 25.7)
    assert {path: path.read_bytes() for path in before} == before and not list(scratch.iterdir())
    labels = [label for label, _ in stages]
    assert list(dict.fromkeys(labels)) == [
        'Checking the recording and both replay tools', 'Replay 1 of 2, openhouse 1.0.5', 'Replay 2 of 2, openhouse 1.0.4',
        'Comparing the two versions']
    assert [f for _, f in stages] == sorted(f for _, f in stages)


def test_a_repeat_is_a_real_replay_and_versions_are_never_mixed(recorded, monkeypatch):
    from walkthrough import saved

    source, scratch, tool, ran = recorded
    for name in ('restore', 'save'):
        monkeypatch.setattr(saved, name, lambda *_, **__: pytest.fail('saved analyses are for reports'))
    old, new, third = tool('1.0.4', 40.), tool('1.0.5', 48., 47.2), tool('1.0.6', 41.6)
    kept = {}
    first = tv.run(source, new, scratch, lhtool=old, kept=kept)
    assert first.state == tv.UNKNOWN and first.repeat
    again = tv.run(source, new, scratch, lhtool=old, kept=kept, repeat=True)
    # The same start would give the same numbers again, also where they are chance.
    assert ran() == ['1.0.5', '1.0.4', '1.0.5 from 0.7', '1.0.4 from 0.7']
    assert [[round(x, 3) for x in total] for total in again.totals] == [[40, 40], [48, 47.2]]
    assert again.state == tv.WORSE
    # Another version needs only its own replay. The other way round, each side keeps its own numbers.
    other = tv.run(source, third, scratch, lhtool=old, kept=kept)
    assert ran()[4:] == ['1.0.6'] and other.state == tv.SAME
    assert [len(total) for total in other.totals] == [2, 1]
    turned = tv.run(source, old, scratch, lhtool=new, kept=kept)
    assert len(ran()) == 5 and turned.totals == again.totals[::-1] and turned.state == tv.BETTER
    # A tool file that was replaced is another version, also under the same name.
    new.write_text(new.read_text().replace('(48.0, 47.2)', '(4.0,)'))
    newer = tv.run(source, new, scratch, lhtool=old, kept=kept)
    assert ran()[5:] == ['1.0.5'] and newer.state == tv.BETTER


def test_only_reuse_replays_with_the_same_size_corrections(recorded, monkeypatch):
    from walkthrough import model_scale

    source, scratch, tool, ran = recorded
    old, new, kept = tool('1.0.4', 40.), tool('1.0.5', 48.), {}
    for files, pairs in [({}, 1), ({'a': b'{}'}, 2), ({'a': b'{"scale":1.01}'}, 3),
                         ({'b': b'{}', 'a': b'{}'}, 4), ({'a': b'{}', 'b': b'{}'}, 4), ({}, 4)]:
        monkeypatch.setattr(model_scale, 'read', lambda: files)
        tv.run(source, new, scratch, lhtool=old, kept=kept)
        assert len(ran()) == 2 * pairs


def test_progress_moves_inside_each_version(recorded, monkeypatch):
    source, scratch, tool, ran = recorded
    stages, run = [], replay.run

    def measured(*args, progress, **options):
        for fraction in (.2, .4):
            progress('Replaying recording (5 s elapsed)', fraction)
        return run(*args, **options, progress=None)

    monkeypatch.setattr(replay, 'run', measured)
    tv.run(source, tool('1.0.5', 5.), scratch, lhtool=tool('1.0.4', 45.), progress=lambda *step: stages.append(step))
    a, b, c, d = [f for text, f in stages if 'elapsed' in text]
    assert .08 < a < b < .53 < c < d < .98


def test_only_the_start_of_a_long_recording(recorded):
    source, scratch, tool, ran = recorded
    old, new, kept = tool('1.0.4', 8.), tool('1.0.5', 80.), {}
    result = tv.run(source, new, scratch, lhtool=old, first=120., kept=kept)
    assert ran() == ['1.0.5 to 120.0', '1.0.4 to 120.0']
    assert result.summary == 'In replay of the first 2 minutes, openhouse 1.0.5 did worse: 45 seconds more without tracking.'
    assert result.seconds == result.first == 120 and [round(sum(t)) for t in result.totals] == [5, 50]
    whole = tv.run(source, new, scratch, lhtool=old, kept=kept)
    assert ran()[2:] == ['1.0.5', '1.0.4'] and [round(sum(t)) for t in whole.totals] == [8, 80]
    assert tv.run(source, new, scratch, lhtool=old, first=600., kept=kept).first is None and len(ran()) == 4
    tv.run(source, new, scratch, lhtool=old, first=120., kept=kept, repeat=True)
    assert ran()[4:] == ['1.0.5 from 0.7 to 120.0', '1.0.4 from 0.7 to 120.0']


@pytest.mark.parametrize('first, whole', [(None, '3:20'), (120., '2:00')])
def test_a_replay_that_ends_early_is_not_compared(recorded, first, whole):
    source, scratch, tool, ran = recorded
    old, new, kept = tool('1.0.4', 80., end=70.), tool('1.0.5', 5.), {}
    for lhtool, other, runs in ((new, old, 0), (old, new, 1)):  # it also says so as the usual tool, after the other one
        kept.clear()
        result = tv.run(source, other, scratch, lhtool=lhtool, first=first, kept=kept)
        assert result.summary == (f"Can't tell. openhouse 1.0.4 stopped after 1:10 of {whole} minutes. "
                                  'It may be older than the recording, or the disk is full.')
        assert sum(map(len, kept.values())) == runs and not result.rows
    # Within the rounding of the last rows it is whole.
    assert not tv.run(source, tool('1.0.6', 5., end=196.), scratch, lhtool=new).problem


def test_a_last_line_that_was_cut_is_not_an_unknown_trace(tmp_path):
    trace = rows(tmp_path, dict(t=1., serial=FOOT, state='tracking'))
    with trace.open('a') as stream:
        stream.write('{"t": 2.0, "serial": "LHR-ABCDEF01", "state": "tra')
    assert tv.read(trace, 0.).end == 1.


def test_the_same_tool_twice_is_refused_before_a_replay(recorded):
    source, scratch, tool, ran = recorded
    old = tool('1.0.4', 5.)
    copy = old.with_name('copy.py')
    copy.write_bytes(old.read_bytes())
    for other in (old, copy):
        result = tv.run(source, other, scratch, lhtool=old)
        assert result.state == tv.IDENTICAL and result.summary == (
            f'Both files are the same (file {result.a.code}), so there is nothing to compare. '
            'Choose the lhtool.exe of another openhouse version.')
    assert ran() == []


def test_two_builds_of_one_version_are_named_by_their_files(recorded, tmp_path):
    source, scratch, tool, _ = recorded
    usual, other = tool('1.0.5', 45.), tool('1.0.6', 5.)
    other.with_name('VERSION.txt').write_text('1.0.5\n')
    stages = []
    result = tv.run(source, other, scratch, lhtool=usual, progress=lambda text, _: stages.append(text))
    code = replay.hashlib.sha256(other.read_bytes()).hexdigest()[:8]
    assert result.b.code == code and result.a.code != code
    assert result.summary == f'In replay, the other lhtool ({code}) did better: 40 seconds less without tracking.'
    assert result.alike == tv.SAME_VERSION.format(version='1.0.5')
    assert f'Replay 1 of 2, the other lhtool ({code})' in stages


def test_a_version_that_cannot_replay_is_named(recorded):
    source, scratch, tool, ran = recorded
    old, new = tool('1.0.4', 5.), tool('1.0.5', 5., state='occluded')
    assert tv.run(source, new, scratch, lhtool=old).summary == (
        "Can't tell. openhouse 1.0.5 writes its results in a way this Walkthrough does not know.")
    broken = new.with_name('lhtool.exe')
    broken.write_text('not a program')
    assert tv.run(source, broken, scratch, lhtool=old).summary == (
        "Can't tell. Windows cannot start openhouse 1.0.5. The file may be damaged or in a folder with a very long path. "
        'Extract the release zip again to a short folder and choose its lhtool.exe.')
    new.write_text('raise SystemExit("cannot open capture")')
    assert tv.run(source, new, scratch, lhtool=old).summary == (
        "Can't tell. openhouse 1.0.5 could not replay this recording. It may be older than the recording, "
        'or its file may be damaged.')
    new.write_text('open("trace.jsonl", "x")')
    assert tv.run(source, new, scratch, lhtool=old).problem.startswith('openhouse 1.0.5 tracked nothing')
    assert '1.0.4' not in ran()  # said at once, before the usual tool replays the whole recording for nothing
    assert not list(scratch.iterdir())


def test_the_recording_and_room_must_be_those_of_the_report(recorded):
    source, scratch, tool, ran = recorded
    options = dict(lhtool=tool('1.0.4', 5.))
    other = tool('1.0.5', 5.)
    for name in ('expected_recording', 'expected_room'):
        with pytest.raises(replay.InputError, match='changed'):
            tv.run(source, other, scratch, **options, **{name: '0' * 64})
    with pytest.raises(replay.PickedToolMissing):
        tv.run(source, other.with_name('gone.exe'), scratch, **options)
    with pytest.raises(ValueError, match='Network'):
        tv.run(source, Path('//server/share/lhtool.exe'), scratch, **options)
    assert ran() == []


def test_a_room_map_or_tool_that_changes_between_the_replays_is_refused(recorded):
    source, scratch, tool, ran = recorded
    old, new = tool('1.0.4', 5.), tool('1.0.5', 5.)
    room = source.with_name('roommap.json')
    kept, text = {}, room.read_text()

    def change(path):
        todo = [path]
        return lambda stage, _: todo.pop().write_text(path.read_text() + ' ') if stage.startswith('Replay 2') and todo else None

    for path in (old, room):  # the usual tool replays second
        kept.clear()
        with pytest.raises(replay.InputError, match='changed'):
            tv.run(source, new, scratch, lhtool=old, kept=kept, progress=change(path))
        assert sum(map(len, kept.values())) == 1 and not list(scratch.iterdir())
        room.write_text(text)


def test_a_short_recording_is_not_judged(recorded, monkeypatch):
    source, scratch, tool, ran = recorded
    monkeypatch.setattr(compare, 'MIN_POSE_S', 201)
    assert tv.run(source, tool('1.0.5', 5.), scratch, lhtool=tool('1.0.4', 5.)).problem == compare.TOO_SHORT
    assert ran() == []


def test_cancel_ends_the_running_replay(recorded):
    source, scratch, tool, _ = recorded
    old, new = tool('1.0.4', 5.), tool('1.0.5', 5.)
    ended = scratch.parent / 'ended'
    new.write_text(f'import time, pathlib\ntime.sleep(20)\npathlib.Path({str(ended)!r}).touch()')
    asked = []
    with pytest.raises(replay.RunCancelled):
        tv.run(source, new, scratch, lhtool=old, progress=lambda text, _: asked.append(text),
               cancel=lambda: any(text.startswith('Replay ') for text in asked) and len(asked.append('?') or asked) > 12)
    assert not ended.exists() and not list(scratch.iterdir())


def test_no_console_window(recorded, monkeypatch):
    source, scratch, tool, _ = recorded
    flags, popen = [], replay.subprocess.Popen
    monkeypatch.setattr(replay.subprocess, 'Popen', lambda *a, **k: (flags.append(k['creationflags']), popen(*a, **k))[1])
    tv.run(source, tool('1.0.5', 5.), scratch, lhtool=tool('1.0.4', 5.), replay_priority='background')
    assert len(flags) == 2 and all(f & replay.NO_WINDOW and f & replay.BELOW_NORMAL for f in flags)
