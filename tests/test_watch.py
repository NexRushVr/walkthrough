"""Playback uses the original samples, including the gap between two good ones."""

import json

import numpy as np
import pytest

pytest.importorskip('imgui_bundle')
from test_app_safety import frames, press
from test_first_use import app, widgets
from walkthrough.app import motion, watch


def event(t, kind='loss', name='Tracker 1', end=None):
    return dict(device=name, start_s=t, end_s=end if end is not None else t, kind=kind)


def example(root, count=3):
    devices = [f'LHR-AAAA{i+1:04}' for i in range(count)]
    info = dict(devices=devices, bin_s=.1, capture_start=100., channels=[7, 2], stations=['A', 'B'])
    seen = np.zeros((200, count, 2), np.uint16)
    seen[:80, 0, 0] = 3
    seen[80:, 0, 1] = 1
    cache = root / 'cache.npz'
    np.savez(cache, info=json.dumps(info), seen=seen, base_pos=[[-1, 2, 1], [1, 2, 1]])
    labels = {d: f'Tracker {i+1}' for i, d in enumerate(devices)}
    clip = dict(evidence=[event(8., end=8.04), event(8.05, 'jump'), event(19.98, end=20.)])
    activity = dict(clips=[clip], duration_s=20.)
    trace = root / 'trace.jsonl'
    with trace.open('w') as file:
        for frame in range(2000):
            t = 100. + frame / 100
            for i, d in enumerate(devices):
                state = 'lost' if i == 0 and 800 <= frame < 804 else 'tracking'
                x = 3. if i == 0 and frame == 805 else 1.
                row = dict(t=t, serial=d, state=state, valid=int(state == 'tracking'), ft=t, pt=t,
                           position=[x if state == 'tracking' else 99., i / 10, 0.])
                print(json.dumps(row), file=file)
    return motion.read(cache, trace, labels, activity)


@pytest.mark.parametrize('count', [3, 6, 11])
def test_recorded_points_and_light_only(tmp_path, count):
    source = example(tmp_path, count)
    clip = source.clip(event(8., end=8.04))
    assert (clip.start, clip.end) == (6., 16.)
    assert len(clip.devices) == count
    assert all('LHR-' not in name for name in clip.devices)
    before = clip.frame(7.99)
    assert len(before.points) == count and before.lit == ('7',)
    assert before.points[0] == (1., 0., 0.)
    for t in (8., 8.01, 8.039):
        gap = clip.frame(t)
        assert 0 not in gap.points and gap.ghosts[0] == before.points[0]
        assert gap.lit == ('2',) and not gap.rays
    jump = source.clip(event(8.05, 'jump'))
    assert [jump.frame(t).points[0][0] for t in (8.04, 8.05, 8.06)] == [1., 3., 1.]
    assert jump.frame(8.05).rays == ('2',)


def test_no_fill_across_a_silence_or_invalid_pose():
    track = motion.Track([(2., None), (3., (1., 2., 3.)), (4., None), (5., (5., 6., 7.))])
    assert track.at(2.) == (None, False)
    assert track.at(3.) == ((1., 2., 3.), True)
    for t in (3.5, 4., 4.999):
        assert track.at(t) == ((1., 2., 3.), False)
    assert track.at(5.) == ((5., 6., 7.), True)


def test_clock_never_changes_the_event(tmp_path):
    clip = example(tmp_path).clip(event(8.05, 'jump'))
    player = watch.Player(clip, {}, now=0.)
    player.tick(1.)
    assert player.time == pytest.approx(7.05)
    player.slow = True
    player.tick(2.)
    assert player.time == pytest.approx(7.30)
    player.playing = False
    player.tick(12.)
    assert player.time == pytest.approx(7.30)
    player.playing, player.slow = True, False
    player.tick(21.)
    assert player.time == clip.end
    player.tick(22.)
    assert clip.start < player.time < clip.start + 1
    player.loop = False
    player.tick(32.)
    assert not player.playing and player.time == clip.end
    assert clip.event['start_s'] == 8.05


def test_an_unknown_side_never_picks_a_leg(tmp_path):
    source = example(tmp_path)
    body = dict(devices={'Tracker 1': dict(guess='foot'), 'Tracker 2': dict(confirmed_role='waist'),
                         'Tracker 3': dict(guess='right knee')})
    player = watch.Player(source.clip(event(8.)), body)
    assert player.name == 'Possibly your foot'
    assert player.links == [(1, 2, False)]
    assert watch.Player(player.clip, {}).name == 'Tracker 1'
    assert list(watch._links([('waist', True), ('left foot', True), ('left foot', False)])) == []


def test_invalid_stale_or_coasting_rows_stop_the_solid_point(tmp_path):
    path = tmp_path / 'samples'
    row = dict(t=1., serial='d', state='tracking', valid=1, position=[0., 1., 0.], ft=1., pt=1.)
    events = [row, dict(row, t=1.01, valid=0), dict(row, t=1.02, state='coasting'), dict(row, t=1.03, ft=.5)]
    path.write_text('\n'.join(map(json.dumps, events)))
    with path.open('rb') as stream:
        track, = motion._recorded(stream, ['d'], 1., 0., 1., None)
    assert track.at(0.) == ((0., 1., 0.), True)
    assert all(track.at(t) == ((0., 1., 0.), False) for t in (.01, .02, .03))


def test_edges_and_redraw(app):
    from walkthrough.app import redraw
    from types import SimpleNamespace

    assert motion._window(0., 6.) == (0., 6.)
    assert motion._window(.5, 60.) == (0., 10.)
    assert motion._window(59., 60.) == (50., 60.)
    policy = redraw.Redraw()
    policy.dirty = False
    app.player = SimpleNamespace(playing=True)
    assert 0 < policy.delay(0, app, False, False) < 1/30
    assert policy.delay(0, app, False, True) == policy.IDLE
    app.player.playing = False
    assert policy.delay(0, app, False, False) == policy.IDLE


@pytest.mark.parametrize('anonymous', [False, True])
def test_saved_and_unsaved_replays_keep_motion_off_disk(tmp_path, monkeypatch, anonymous):
    from fixtures.make_synthetic import replay_inputs
    from walkthrough import cli, replay

    monkeypatch.setattr(replay, '_vrserver_running', lambda: False)
    source, tool = replay_inputs(tmp_path / 'source')
    fake = tool.with_name('interrupted.py')
    fake.write_text(tool.read_text().replace("'state': 'tracking'",
                                             "'state': 'lost' if index and 80 <= i < 90 else 'tracking'"))
    for name in ('fresh', 'saved', 'unsaved'):
        result = cli.run_all(source, tmp_path / name, anonymize=anonymous, lhtool=fake,
                             scratch_dir=tmp_path / 'scratch', cache_root=tmp_path / 'store',
                             no_cache=name == 'unsaved', read_motion=motion.read)
        assert set(p.name for p in result.out.iterdir()) == set(cli.OUTPUT_FILES)
        assert result.scratch is None and result.motion
        assert all(('LHR-' in d) != anonymous for d in result.motion.devices)
        e, = result.motion.events
        clip = result.motion.clip(e)
        assert clip.target in clip.frame(e['start_s']).ghosts
        assert clip.target not in clip.frame(e['start_s'] + .5).points


@pytest.fixture(scope='module')
def demo(tmp_path_factory, isolated):
    from walkthrough import demo

    root = tmp_path_factory.mktemp('watch')
    with isolated(root):
        return demo.run(root / 'report', scratch_dir=root, no_cache=True, read_motion=motion.read)


def test_demo_does_not_jump_back_when_the_shorter_report_path_ends(demo):
    jump = next(e for e in demo.motion.events if e['kind'] == 'jump')
    clip = demo.motion.clip(jump)
    track = clip.tracks[clip.target]
    steps = np.diff(track.xyz[track.times > jump['start_s'] + .2], axis=0)
    assert np.linalg.norm(steps, axis=1).max() < .05


@pytest.mark.parametrize('size', [(1280, 860), (820, 500)])
def test_both_cards_and_timeline_selection(app, demo, widgets, size):
    app.load(demo)
    with frames(app, size, details=False) as render:
        for tab in ('Overview', 'Timeline'):
            app.navigate(tab)
            render()
            press(render, 'Watch it')
            render()
            assert app.player.clip.event['start_s'] == 120.
            assert app.player.clip.frame(120.).ghosts and not app.player.clip.frame(120.).rays
            press(render, 'Pause')
            assert not app.player.playing
            render()
            assert all(widgets[key][3] < size[1] for key in ('Play', 'Loop', 'Slow', 'Back'))
            press(render, 'Play')
            assert app.player.playing
            press(render, 'Back')
            assert app.player is None and app.tab == tab
        jump = next(e for c in app.data.activity['clips'] for e in c['evidence'] if e['kind'] == 'jump')
        app.show_moment(jump['device'], jump['start_s'], evidence=jump)
        app.expanded.add('Timeline')
        render()
        press(render, 'Watch it')
        render()
        assert app.player.clip.event == jump
        app.navigate('Home')
        assert app.player is None and not app.draw_failures


def test_mouse_turns_seeks_and_changes_speed(app, demo, widgets):
    from imgui_bundle import imgui

    app.load(demo)
    app.navigate('Overview')
    with frames(app, details=False) as render:
        render()
        press(render, 'Watch it')
        render()
        render()
        io = imgui.get_io()

        def drag(item, dx=0, dy=0):
            l, t, r, b, _ = widgets[item]
            x, y = (l+r)/2, (t+b)/2
            io.add_mouse_pos_event(x, y)
            render()
            io.add_mouse_button_event(0, True)
            render()
            io.add_mouse_pos_event(x+dx, y+dy)
            render()
            io.add_mouse_button_event(0, False)
            render()

        drag('Slow')
        drag('Loop')
        player = app.player
        assert player.slow and not player.loop
        l, _, r, _, _ = widgets['##watch-time']
        drag('##watch-time', -.3*(r-l))
        assert not player.playing and player.time == 120.
        angle = player.yaw, player.pitch
        drag('##turn', 70, -40)
        assert player.yaw != angle[0] and player.pitch != angle[1]
        assert not app.draw_failures


@pytest.mark.parametrize('contents', [None, '', 'unrelated', '{"state":', '{}', 'other', 'cut', 'bad point'])
def test_no_button_for_an_unusable_target(tmp_path, contents):
    source = example(tmp_path)
    path = tmp_path / 'damaged'
    if contents is not None:
        if contents in ('other', 'cut', 'bad point'):
            row = dict(serial='LHR-AAAA0002' if contents == 'other' else 'LHR-AAAA0001',
                       state='tracking', valid=1, ft=108., pt=108., t=107. if contents == 'cut' else 108.,
                       position=[1.] * (6 if contents == 'bad point' else 3))
            contents = json.dumps(row)
        path.write_text(contents)
    labels = {f'LHR-AAAA{i+1:04}': name for i, name in enumerate(source.devices)}
    assert motion.read(tmp_path / 'cache.npz', path, labels, dict(
        duration_s=20., clips=[dict(evidence=source.events)])) is None


def test_jump_trail_stops_in_a_gap_and_never_uses_future_points(tmp_path):
    source = example(tmp_path)
    clip = source.clip(event(8.05, 'jump'))
    assert clip.trail(8.03) == clip.trail(7.99)
    assert clip.trail(8.04)[1] is None
    before, jump, after = clip.trail(8.05)
    assert jump == ([1., 0., 0.], [3., 0., 0.])
    assert len(before) == 1 and len(after) <= 1
    assert clip.trail(9.06)[1] is None
    loss = source.clip(event(8., end=8.04))
    assert loss.trail(8.05)[1] == jump


def test_demo_jump_joins_the_held_point_to_the_landing_once(demo):
    jump = next(e for e in demo.motion.events if e['kind'] == 'jump')
    clip = demo.motion.clip(jump)
    when = jump['start_s']
    assert clip.trail(when - .1) == clip.trail(when - .8)
    assert clip.trail(when - .1)[1] is None
    _, (a, b), after = clip.trail(when + .2)
    assert a == pytest.approx(clip.frame(when - .1).ghosts[clip.target], abs=.02)
    assert np.linalg.norm(np.subtract(a, b)) == pytest.approx(.23, abs=.001)
    assert all(p == b for p in after)


def test_missing_knee_and_missing_chest_are_never_certain():
    roles = [('waist', True), ('left foot', True), ('head', True), ('right elbow', True)]
    assert set(watch._links(roles)) == {(0, 1, False), (2, 0, False), (2, 3, False)}


def test_player_holds_the_last_frame_even_at_quarter_speed(tmp_path):
    clip = example(tmp_path).clip(event(19.98))
    player = watch.Player(clip, {}, now=0.)
    assert player.playing and player.time == pytest.approx(17.98)
    player.slow = True
    player.tick(8.3)
    assert player.time == 20.
    player.tick(9.1)
    assert 10. < player.time < 10.3


def test_no_station_claim_beyond_last_bin_and_no_unqualified_guess(tmp_path):
    clip = example(tmp_path).clip(event(19.98))
    assert watch._light(clip.frame(20.), 'Your waist') == 'Station data unavailable.'
    assert watch._light(clip.frame(19.), 'Your waist') == 'Your waist saw station 2.'
    assert watch._light(motion.Frame({}, {}, ('13', '10'), ()), 'This tracker') == (
        'This tracker saw stations 13 and 10.')


def test_long_loss_two_devices_no_head_and_jump_inside_loss(tmp_path):
    source = example(tmp_path)
    tracks = [motion.Track([(6., (i, .5, 0.)), (6.01, None), (18., None)]) for i in range(2)]
    source.spans = [(0., 20., [*tracks, motion.Track([])])]
    clip = source.clip(event(6.01, end=19.))
    assert not clip.frame(0.).ghosts
    assert set(clip.frame(clip.end).ghosts) == {0, 1}
    assert clip.trail(9.)[1] is None
    assert clip.trail(clip.end) == clip.trail(6.)
    assert not watch.Player(clip, {}).links


@pytest.mark.parametrize('size, scale', [((820, 500), 1), ((820, 500), 1.5), ((1280, 860), 1.5)])
def test_bar_ends_and_reset(app, demo, widgets, size, scale):
    from imgui_bundle import imgui

    app.load(demo)
    app.navigate('Overview')
    with frames(app, size, scale, details=False) as render:
        io = imgui.get_io()
        io.config_flags |= imgui.ConfigFlags_.nav_enable_keyboard
        render()
        press(render, 'Watch it')
        for _ in range(4):
            render()
        player = app.player
        assert widgets['##watch-time'][3] < size[1] - 36*scale

        def click(x, y):
            io.add_mouse_pos_event(x, y)
            render()
            io.add_mouse_button_event(0, True)
            render()
            io.add_mouse_button_event(0, False)
            render()

        a, b, c, d, _ = widgets['##watch-time']
        click(a+1, b+10)
        assert not player.playing and player.time == player.clip.start
        click(c-1, b+10)
        assert player.time == player.clip.end
        a, b, c, d, _ = widgets['##turn']
        view = player.yaw, player.pitch
        player.yaw += 1
        player.pitch -= .3
        for _ in range(2):
            click((a+c)/2, (b+d)/2)
        assert (player.yaw, player.pitch) == view
        assert not app.draw_failures


def test_tab_and_enter_toggle_playback_twice(app, demo, widgets):
    from imgui_bundle import imgui

    app.load(demo)
    app.navigate('Overview')
    with frames(app, details=False) as render:
        io = imgui.get_io()
        io.config_flags |= imgui.ConfigFlags_.nav_enable_keyboard
        render()
        render()
        a, b, c, d, _ = widgets['Watch it']
        io.add_mouse_pos_event((a+c)/2, (b+d)/2)
        render()
        io.add_mouse_button_event(0, True)
        render()
        io.add_mouse_button_event(0, False)
        render()
        render()
        render()

        def key(k):
            io.add_key_event(k, True)
            render()
            io.add_key_event(k, False)
            render()
            render()

        key(imgui.Key.tab)
        key(imgui.Key.tab)
        key(imgui.Key.enter)
        assert app.player and not app.player.playing
        key(imgui.Key.enter)
        assert app.player.playing
