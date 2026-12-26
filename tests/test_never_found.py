"""A device that got no position in the whole replay: when it is named, and what each page says. Synthetic data only."""

import json

import numpy as np
import pytest

from test_driver_sidecar import moving, write
from test_jump_verdict import BODY, ELEVEN, FOOT as LEFT, row, session as jumped
from test_try_version import HAND as OTHER, MUCH, check, FOOT as WORN
from test_worn_reports import build, data, text
from walkthrough import anonymize, body_roles, driver_log, driver_sidecar as ds, findings, verdicts as v, wear
from worn_fixture import CHEST, FOOT, HEAD, KNEE, WAIST, Scene

SPARE, MORE = 'LHR-ABCDEF09', ('LHR-ABCDEF05', 'LHR-ABCDEF06', 'LHR-ABCDEF07')
START = 100.  # where the invented recording begins


class Unfound(Scene):
    """An invented recording in which the replay finds every tracker but one. lit: the share of time with light for it,
    from the second after on. locked: when the replay took up its light, which gives the state "acquiring"."""

    def __init__(self, seconds=120, device=FOOT, *, lit=1., after=0., state='uninitialized', locked=None, more=(), **options):
        super().__init__(seconds, **options)
        self.device, self.lit, self.after, self.state = device, lit, after, state
        self.more = [*([(locked, 'acquiring')] if locked is not None else []), *more]
        self.kind[:, self.names.index(device)] = 0

    def losses(self):
        rows = [row for row in super().losses() if row[1] != self.device]
        rows += [[START + t, self.device, state] for t, state in self.more]
        return [[START, self.device, 'disconnected'], *([[START, self.device, self.state]] if self.state else []),
                *sorted(rows, key=lambda row: row[0])]

    @property
    def seen(self):
        seen = np.zeros((*self.kind.shape, 2), np.uint16)
        seen[..., 0] = 20
        missing = (np.arange(self.n) % 10 >= 10 * self.lit) | (np.arange(self.n) < 10 * self.after)
        seen[missing, self.names.index(self.device)] = 0
        return seen

    def cache(self, path):
        with np.load(super().cache(path), allow_pickle=False) as f:
            fields = {**f, 'seen': self.seen}
        np.savez_compressed(path, **fields)
        return path


def live(span=120., uncovered=0., **devices):
    """The live driver log's section: device -> (seconds tracked, seconds searching, lengths of each loss)."""
    rows = {name.replace('_', '-'): dict(
        tracking_s=held, coasting_s=0., coasting_episodes=0, longest_coasting_s=0., lost_s=sum(lost), lost_episodes=len(lost),
        starting_s=searched, off_s=span - held - searched - sum(lost), unknown_s=0., jumps=0, largest_jump_m=None,
        longest_coasting=[], longest_lost=[dict(t=20. * i, duration_s=length) for i, length in enumerate(lost, 1)],
        largest_jumps=[]) for name, (held, searched, *lost) in devices.items()}
    found = dict(span_s=span, recording_offset_s=0., uncovered_s=uncovered, complete=True, pose_rows=9, devices=rows, room={})
    assert ds.usable(found)
    return found


OTHERS = {HEAD.replace('-', '_'): (120., 0.)}


def named(scene, log=None, **options):
    arrays = dict(scene.arrays, seen=scene.seen)
    found = driver_log.no_position(arrays, scene.info, scene.losses(), log, **options)
    return found and [(entry['device'], entry['live_s'], entry['live_on_s']) for entry in found]


def test_a_worn_tracker_that_the_replay_never_found_is_named():
    assert named(Unfound()) == [(FOOT, None, None)]
    assert named(Unfound(), live(**OTHERS, **{FOOT.replace('-', '_'): (0., 118.)})) == [(FOOT, 0., 118.)]
    assert named(Unfound(), live(**OTHERS, **{FOOT.replace('-', '_'): (119., 1.)})) == [(FOOT, 119., 120.)]
    assert named(Unfound(), live(uncovered=60., **OTHERS)) == [(FOOT, None, None)]  # the log cannot tell
    # Light for two fifths of each second, 48 seconds in all.
    assert named(Unfound(lit=.4), live(**OTHERS, **{FOOT.replace('-', '_'): (0., 118.)})) == [(FOOT, 0., 118.)]


@pytest.mark.parametrize('scene', [
    Unfound(28, locked=3.),                     # a short recording, with light all the while
    Unfound(180, after=155., locked=156.),      # light for the last 25 seconds only
    Unfound(60, lit=.4, locked=20.),            # 24 seconds of light in all
], ids=['short', 'late', 'now and then'])
def test_one_whose_light_the_replay_took_up_needs_less_light(scene):
    """In real replays the position came at most 3.2 seconds after that."""
    assert named(scene) == [(FOOT, None, None)]
    assert named(Unfound(28)) == []


@pytest.mark.parametrize('scene, log', [
    (Unfound(state=None).silent(FOOT, 0, 120), None),        # switched off
    (Unfound().rest(FOOT, 0, 120), None),                    # a spare on a shelf
    (Unfound().rest(FOOT, 0, 120), live(**OTHERS, **{FOOT.replace('-', '_'): (0., 118.)})),
    (Unfound(lit=0.), None),                                 # in another room, or in a drawer
    (Unfound(lit=.2), None),                                 # a glimpse of light now and then
    (Unfound(seconds=20), None),                             # too short to find it in
    (Unfound(), live(**OTHERS)),                             # SteamVR did not get it: the second tracker of a pair
    (Unfound().rest(FOOT, 0, 120), live(**OTHERS, **{FOOT.replace('-', '_'): (100., 0., 10., 10.)})),  # a spare in poor light
    (Unfound().rest(FOOT, 0, 120), live(**OTHERS, **{FOOT.replace('-', '_'): (40., 78.)})),
    (Unfound(after=116., locked=117.), None),                            # switched on just before the end
    (Unfound(locked=8.).rest(FOOT, 0, 120), None),           # a spare again
    (Unfound(20, lit=0., locked=8.), None),
    (Unfound(20, locked=8., more=[(16., 'disconnected')]), None),  # switched off again
    (Unfound(locked=8.), live(**OTHERS)),
], ids=['off', 'spare', 'searching spare', 'dark', 'glimpses', 'short', 'second of a pair', 'spare that was lost',
        'spare found late', 'at the end', 'acquiring spare', 'acquiring in the dark', 'off again', 'acquiring second of a pair'])
def test_no_false_alarm(scene, log):
    assert named(scene, log) == []


def test_knocks_and_missing_readings_do_not_make_a_spare_one_that_was_worn():
    scene = Unfound(1200).rest(FOOT, 0, 1200)
    i, step = scene.names.index(FOOT), len(scene.motion) // 1200
    for second in range(20, 1200, 30):  # 40 knocks on the floor
        scene.motion[second * step:(second + 1) * step:2, i, 2] = 25 * 60. ** 2
    assert (wear.at_rest(scene.info, scene.motion, 1200)[:, i] == 0).sum() >= driver_log.FOUND_S
    assert named(scene) == []
    scene = Unfound(300).rest(FOOT, 0, 300)
    scene.motion[np.arange(len(scene.motion)) % (10 * step) >= 4 * step, i] = 0  # a weak wireless link
    assert named(scene) == []


def test_what_shows_that_a_tracker_at_rest_should_have_been_found():
    """The driver tracked it all the while, or the player says that he wore it."""
    scene = Unfound().rest(FOOT, 0, 120)
    assert named(scene, live(**OTHERS, **{FOOT.replace('-', '_'): (120., 0.)})) == [(FOOT, 120., 120.)]
    assert named(scene, confirmed={FOOT}) == [(FOOT, None, None)]
    arrays = dict(scene.arrays, seen=0 * scene.seen)
    assert driver_log.no_position(arrays, scene.info, scene.losses(), None) is None  # no Lighthouse 2.0 light at all


def driver(rows, *lost, found=None, also=(), light=290):
    """A replay with these no_position rows: (device, seconds tracked live, seconds on)."""
    made, activity = jumped(found, *lost, also=also)
    made['replay']['no_position'] = [dict(device=device, light_s=light, live_s=held, live_on_s=on) for device, held, on in rows]
    return made, activity


def overview(rows, *lost, body=BODY, log=None, **options):
    made, activity = driver(rows, *lost, **options)
    return v.overview(body, made | (dict(while_recording=log) if log else {}), activity, None)


def test_the_replay_is_at_fault_when_the_tracker_tracked_live():
    """The player had no trouble with it, so the rating stays, and the headline goes to what else happened."""
    said = f'The replay never found a position for {SPARE}, but it did track while you recorded.'
    good = overview([(SPARE, 299.5, 300.)])
    assert (good.rating, good.headline, good.also) == (v.GOOD, 'No tracking interruptions were detected.', said)
    jump = overview([(SPARE, 299.5, 300.)], found={LEFT: row(ELEVEN)})
    assert jump.kind == 'jump' and jump.also == said and not jump.warning
    lost = overview([(SPARE, 299.5, 300.)], (LEFT, 100., 4.))
    assert lost.headline == 'Your left foot lost tracking for 4 seconds.' and lost.also == said and lost.rating == v.PROBLEM
    assert overview([(LEFT, 300., 300.)]).also.startswith('The replay never found a position for your left foot, but it did')


def test_several_of_them_share_a_sentence():
    assert overview([(name, 300., 300.) for name in (SPARE, MORE[0])]).also == (
        f'The replay never found a position for {SPARE} and {MORE[0]}, but they did track while you recorded.')
    assert overview([(name, 300., 300.) for name in (SPARE, *MORE)]).also == (
        f'The replay never found a position for {SPARE}, {MORE[0]}, {MORE[1]} and 1 more, but they did track while you recorded.')
    assert overview([(SPARE, 300., 300.), (MORE[0], 200., 300.)]).also.endswith(
        'While you recorded, they tracked for some of the time.')


def test_one_that_hardly_tracked_live_is_no_good_news():
    part = overview([(SPARE, 200., 300.)])
    assert part.rating == v.GOOD and part.also == (
        f'The replay never found a position for {SPARE}. While you recorded, it tracked for 3.3 of 5.0 minutes.')
    little = overview([(SPARE, 40., 300.)])
    assert little.rating == v.CHECK and little.attempt == v.LIVE_ONLY
    assert little.also.endswith('While you recorded, it tracked for 40.0 seconds of 5.0 minutes.')


def test_one_that_lost_tracking_live_did_not_track_all_the_while():
    """It gets the warning of any other tracker that lost tracking while recording, and nothing speaks for a Good."""
    def lost(*lengths, device=SPARE, **more):
        rows = {LEFT: (300., 0.), device: (300. - sum(lengths), 0., *lengths)} | more
        return live(300., **{name.replace('-', '_'): row for name, row in rows.items()})

    result = overview([(SPARE, 272., 300.)], log=lost(10., 9., 9.))
    assert result.also == f'The replay never found a position for {SPARE}. While you recorded, it tracked for most of the time.'
    assert result.warning.startswith(f'While you recorded, {SPARE} lost tracking for 28.0 seconds in all. The replay does not show it.')
    assert result.rating == v.CHECK and result.attempt == v.LIVE_ONLY
    half = overview([(SPARE, 160., 300.)], log=lost(70., 70.))
    assert half.also.endswith('While you recorded, it tracked for 2.7 of 5.0 minutes.')
    assert half.rating == v.CHECK and f'{SPARE} lost tracking for 2.3 minutes in all.' in half.warning
    # A moment of it is no news, and neither is one that the recording does not hold.
    good = overview([(SPARE, 298., 300.)], log=lost(2.))
    assert good.rating == v.GOOD and good.also.endswith('but it did track while you recorded.') and not good.warning
    # Another tracker lost it: that says nothing about this one.
    other = overview([(SPARE, 300., 300.)], log=lost(20., device=LEFT, **{SPARE: (300., 0.)}))
    assert other.rating == v.GOOD and other.also.endswith('but it did track while you recorded.') and 'your left foot' in other.warning
    both = overview([(SPARE, 300., 300.), (MORE[0], 280., 300.)], log=lost(20., device=MORE[0], **{SPARE: (300., 0.)}))
    assert both.also.endswith(f'{SPARE} and {MORE[0]}. While you recorded, they tracked for most of the time.')


def test_one_that_never_started_tracking_is_named_beside_a_disconnect():
    """A disconnect is the headline then, and it used to be all that was said."""
    silent, gone = f'{SPARE} never started tracking.', [(100., MORE[0], 'tracking'), (120., MORE[0], 'disconnected')]
    for held in (0., None):
        short = overview([(SPARE, held, 290.)], also=[*gone, (124., MORE[0], 'tracking')])
        assert short.headline.startswith(f'{MORE[0]} disconnected at 2:00') and short.also == silent
        assert overview([(SPARE, held, 290.)], also=gone).also == silent
    more = overview([(SPARE, 0., 290.)], (LEFT, 50., 2.), also=gone)
    assert more.kind == 'disconnect' and more.also == f'There was also a tracking interruption of 2 seconds. {silent}'
    several = overview([(name, 0., 290.) for name in (SPARE, *MORE[1:])], also=gone)
    assert several.also == f'{SPARE} and 2 more never started tracking.'
    # With a jump in the headline, a short disconnect comes second and this third.
    jump = overview([(SPARE, 0., 290.)], found={LEFT: row(ELEVEN)}, also=[*gone, (120.4, MORE[0], 'tracking')])
    assert jump.kind == 'jump' and jump.also.startswith(f'{MORE[0]} disconnected') and jump.also.endswith(silent)
    # Once is enough, wherever it stands.
    for result in (overview([(SPARE, 0., 290.)]), overview([(SPARE, 0., 290.)], (LEFT, 100., 4.)),
                   overview([(SPARE, 0., 290.)], (LEFT, 100., .3), also=gone),
                   overview([(SPARE, 0., 290.)], found={LEFT: row(ELEVEN)})):
        assert f'{result.headline} {result.also} {result.warning}'.count('never started tracking') == 1
    # An older report has only the states to tell by.
    made, activity = jumped(None, also=[*gone, (1., SPARE, 'acquiring')])
    assert v.overview(BODY, made, activity, None).also == silent


def test_the_advice_does_not_ask_for_light_that_the_recording_has():
    result = overview([(SPARE, 0., 290.)])
    assert result.meaning.startswith('It was connected and the recording has light from a base station for it, but it never found its position.')
    advice = 'If you wore it, record again and first stand still for a few seconds in full view of the base stations.'
    assert result.attempt == f'{advice} If it was a spare, switch it off.'
    assert findings.tracking('replay', driver([(SPARE, 0., 290.)])[0]['replay'], True).test == advice
    # An older report cannot tell.
    made, activity = jumped(None, also=[(1., SPARE, 'acquiring')])
    old = v.overview(BODY, made, activity, None)
    assert old.attempt == 'If you wore it, check that it can see a base station. If it was a spare, switch it off.'
    assert old.meaning.startswith('It was connected but never found its position in this recording. The other')
    assert findings.tracking('replay', made['replay'], True).test == 'If you wore it, check that it can see a base station.'


def test_one_that_did_not_track_live_either_never_started_tracking():
    result = overview([(SPARE, 0., 290.)])
    assert (result.rating, result.headline, result.device, result.also) == (
        v.CHECK, f'{SPARE} never started tracking.', SPARE, '')
    assert 'cannot tell' not in result.meaning
    unknown = overview([(SPARE, None, None)])
    assert unknown.headline == result.headline and 'cannot tell whether it tracked while you recorded.' in unknown.meaning
    assert overview([(SPARE, None, None)], found={LEFT: row(ELEVEN)}).also == f'{SPARE} never started tracking.'
    assert f'{SPARE} never started tracking.' in overview([(SPARE, None, None)], (LEFT, 100., 4.)).warning


def test_the_report_rows_decide_when_there_are_any():
    """A spare that looked for a position in the dark was named by its states alone."""
    states = [(1., SPARE, 'acquiring')]
    assert overview([], also=states).rating == v.GOOD
    made, activity = jumped(None, also=states)  # an older report
    assert v.overview(BODY, made, activity, None).headline == f'{SPARE} never started tracking.'


@pytest.mark.parametrize('rows', [None, 3, {}, [None, 3, {}, dict(device=3), dict(device='')],
                                  [dict(device=SPARE, live_s='x', live_on_s=[])]])
def test_damaged_rows_do_no_harm(rows):
    made, activity = jumped(None)
    made['replay']['no_position'] = rows
    result = v.overview(BODY, made, activity, None)
    assert result.headline in ('No tracking interruptions were detected.', f'{SPARE} never started tracking.')


@pytest.fixture(scope='module')
def report(tmp_path_factory):
    """The pages of a recording whose left foot the replay never found."""
    return build(tmp_path_factory.mktemp('unfound') / 'session', Unfound(180))


def test_every_page_says_it(report):
    out, _ = report
    assert data(out, 'driver_log')['replay']['no_position'] == [dict(device=FOOT, light_s=180, live_s=None, live_on_s=None)]
    assert f'{FOOT} never started tracking.' in text(out, 'index.html')
    assert f'{FOOT} {body_roles.NO_POSITION}' in text(out, 'body_roles.html')
    assert findings.tracking('replay', data(out, 'driver_log')['replay'], True).observation == f'{FOOT} never started tracking.'


def test_tracker_placement_names_what_has_no_position(report):
    body = data(report[0], 'body_roles')
    assert body_roles.placements(body)[0][FOOT] == 'No position in the replay'
    for name, entry in body['devices'].items():  # the others are known, so that this one is what the card is about
        entry.update(confirmed_role=None if name == FOOT else 'left hand' if name == list(body['devices'])[-1] else
                     {HEAD: 'head', CHEST: 'chest', WAIST: 'waist', KNEE: 'left knee'}.get(name, f'right {entry["guess"].split()[-1]}'))
    card = v.trackers(body)
    assert card.headline == 'Some tracker placements are unknown.'
    assert card.meaning.startswith(f'The replay has no position for {FOOT}. A device without a placement could share')
    body['devices'][FOOT]['evidence']['pose_s'] = 20.
    assert body_roles.placements(body)[0][FOOT] == 'Placement unknown'
    assert 'no position' not in v.trackers(body).meaning


def from_log(tmp_path, scene, rows):
    """The verdict on a recording that was saved with this driver log, and its report data."""
    log = write(tmp_path / 'recording.driver.jsonl.gz', rows)
    (tmp_path / 'events.jsonl').write_text('')
    path = driver_log.run(scene.cache(tmp_path / 'cache.npz'), tmp_path, 'synthetic', stdout=tmp_path / 'events.jsonl', sidecar=log)
    made = json.loads(path.read_bytes())
    return v.overview({}, made, dict(duration_s=scene.n / 10, clips=[]), None), made


def test_a_driver_log_with_the_recording_changes_what_is_said(tmp_path):
    rows = [line for name in (HEAD, FOOT) for line in moving(120., start=START, serial=name, rate=10)]
    result, made = from_log(tmp_path, Unfound(), rows)
    assert [entry['device'] for entry in made['replay']['no_position']] == [FOOT]
    assert result.also == f'The replay never found a position for {FOOT}, but it did track while you recorded.'
    assert result.rating == v.GOOD


def test_what_the_driver_log_shows_as_lost_is_not_called_fine(tmp_path):
    """Lost for 5 seconds, six times in 5 minutes."""
    rows = moving(300., start=START, serial=HEAD, rate=10)
    for start in range(100, 400, 50):
        rows += moving(45., start=start, serial=FOOT, rate=10)
        rows += moving(5., start=start + 45, serial=FOOT, rate=10, held=True, result=201)
    result, _ = from_log(tmp_path, Unfound(300), rows)
    assert result.rating == v.CHECK and 'but it did track' not in result.also
    assert result.warning.startswith(f'While you recorded, {FOOT} lost tracking for 29.9 seconds in all.')


def test_a_shared_copy_names_it_by_its_label(tmp_path):
    out, mapping = build(tmp_path / 'session', Unfound(180))
    anonymize.apply(out, mapping, shared_recording='Shared session')
    label = anonymize.device_labels(sorted(Unfound().names))[FOOT]
    assert [entry['device'] for entry in data(out, 'driver_log')['replay']['no_position']] == [label]
    assert all(FOOT not in path.read_text(encoding='utf-8') for path in out.glob('*.*'))


def test_another_version_names_what_neither_version_found():
    nothing = {SPARE: [(0., 'disconnected'), (.1, 'uninitialized')], 'LHR-ABCDEF08': [(0., 'disconnected')]}
    result = check([MUCH | nothing], [MUCH | nothing])
    assert result.never == (SPARE,) and {entry.device for entry in result.rows} == {WORN, OTHER}  # one was off all the time
    assert check([MUCH | nothing], [MUCH | nothing], skip={SPARE}).never == ()
    assert check([MUCH | nothing], [MUCH | {SPARE: [(0., 'uninitialized'), (9., 'tracking')]}]).never == ()


def test_mcp_lists_the_rows():
    pytest.importorskip('mcp')
    from walkthrough import mcp_server

    made = dict(replay=dict(no_position=[dict(device=SPARE, light_s=300, live_s=299.5, live_on_s=300., more='x')]))
    shown = mcp_server._project(made, mcp_server._SECTIONS['driver_log'])
    assert shown['replay']['no_position'] == [dict(device=SPARE, light_s=300, live_s=299.5, live_on_s=300.)]
