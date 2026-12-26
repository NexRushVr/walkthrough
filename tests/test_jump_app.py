"""Home, Overview and Timeline with a jump or a freeze. What the words are: test_jump_verdict.py."""

from dataclasses import replace
from datetime import datetime
from math import hypot

import pytest

pytest.importorskip('imgui_bundle')

from test_app_safety import frames, press
from test_finding import card, opened
from test_first_use import app, demo, widgets
from test_jump_verdict import recorded
from walkthrough import driver_log, jump_verdict, jumps, moment, timeline, verdicts as v
from walkthrough.app import jump_pictures, moments, pictures

FOOT, HAND = 'Tracker 11', 'Tracker 3'
SIZES = [((1920, 1080), 1), ((1200, 735), 1), ((1280, 720), 1.5), ((900, 560), 1), ((820, 500), 2)]


@pytest.fixture
def drawn(monkeypatch):
    seen = []
    for module, name in ((jump_pictures, 'path'), (jump_pictures, 'travel'), (pictures, 'figure')):
        build = getattr(module, name)

        def record(*args, _name=name, _build=build, **kwargs):
            seen.append((_name, args, kwargs))
            return _build(*args, **kwargs)
        monkeypatch.setattr(module, name, record)
    return seen


def replayed(app, *lost, freeze=False, live=None, away=None):
    """The demo's replay without its interruption, so that the planted jump leads. lost: (start, seconds).
    live: jumps of the live driver log, (time, metres). away: another device disconnected, (start, seconds)."""
    data, found = app.data, app.data.replay['jumps']
    if freeze:
        found = dict(found, devices={FOOT: dict(found['devices'][FOOT], jumps=0, large_jumps=0, largest_jumps=[], path=[])})
    states = [(0., FOOT, 'tracking')]
    for start, seconds in lost:
        states += [(start, FOOT, 'lost'), (start + seconds, FOOT, 'tracking')]
    if away:
        states += [(0., HAND, 'tracking'), (away[0], HAND, 'disconnected'), (sum(away), HAND, 'tracking')]
    replay = data.replay = dict(driver_log.breakdown([], sorted(states)), recording_offset_s=0., jumps=found)
    clips = timeline.suggestions([*timeline.problems(replay, 300.), *jumps.events(replay)], 300.)
    activity = data.activity = dict(data.activity, clips=clips, duration_s=300.)
    driver = dict(replay=replay) if live is None else dict(replay=replay, while_recording=recorded(*live, device=FOOT))
    result = data.cards['Tracking'] = v.overview(data.body, driver, activity, None)
    data.cards['Timeline'] = v.timeline(activity, replay, result)
    for name in ('losses', 'clips'):
        data.__dict__.pop(name, None)
    return result


def test_the_demo_leads_with_the_interruption_and_shows_the_jump_too(opened, widgets, drawn):
    opened.navigate('Home')
    with frames(opened, (1200, 735), 1, details=False) as render:
        render()
        widgets.clear()
        render()
        assert 'Your right foot lost tracking for 4 seconds.' in widgets
        assert 'Your right foot also jumped by 23 cm at 3:12 in the replay.' in widgets
        press(render, 'Show the jump')
        assert opened.tab == 'Timeline' and opened.timeline_focus == pytest.approx(192.7, abs=.1)
        assert 'Timeline' not in opened.expanded
        drawn.clear()
        render()
        assert [name for name, *_ in drawn] == ['travel']  # its own card, with the curve
        found = card(opened, 'Timeline')
        assert (found.rating, found.headline) == (v.CHECK, 'Your right foot jumped by 23 cm at 3:12 in the replay.')
        press(render, 'Show the interruption')
        assert opened.timeline_focus == 120. and 'Timeline' not in opened.expanded
        assert card(opened, 'Timeline').headline == 'Your right foot lost tracking from 2:00 to 2:04.'
        assert not opened.draw_failures


def test_the_curve_of_the_demo_ends_at_the_size_in_the_headline(opened):
    """A new player takes the height of the red part for the jump. In the demo they have to be the same."""
    found = opened.data.replay['jumps']['devices'][FOOT]
    before, during, after = jump_pictures._parts(found)
    size = found['largest_jumps'][0]['distance_m']
    assert jump_verdict.cm(size) == '23 cm' and jump_verdict.froze_before(found, found['largest_jumps'][0])
    assert {round(hypot(*point[1:]), 2) for point in before} == {0.}
    assert hypot(*during[-1][1:]) == pytest.approx(size, abs=.005)
    assert all(hypot(*point[1:]) == pytest.approx(size, abs=.005) for point in after)


def test_the_curve_has_a_scale_and_says_what_it_measures(opened, monkeypatch):
    replayed(opened)
    said, label = [], pictures.label
    monkeypatch.setattr(pictures, 'label', lambda draw, x, y, text, *args, **kwargs: (said.append(text),
                                                                                      label(draw, x, y, text, *args, **kwargs)))
    opened.navigate('Timeline')
    row = opened.data.replay['jumps']['devices'][FOOT]
    path = row['path']
    with frames(opened, (1200, 735), 1, details=False) as render:
        for scale, steps in ((1, ['10 cm', '20 cm']), (2, ['20 cm', '40 cm']), (20, ['2 m', '4 m'])):
            row['path'] = [[t, scale*along, scale*up] for t, along, up in path]
            render()
            said.clear()
            render()
            assert 'Your right foot: distance from where it froze' in said
            assert [text for text in said if text.endswith(('0 cm', ' m'))] == steps
        assert not opened.draw_failures


@pytest.mark.parametrize('size, scale', SIZES)
def test_home_leads_with_the_jump_in_every_window(opened, widgets, drawn, size, scale):
    result = replayed(opened, (60., .3))
    assert result.headline == 'Your right foot jumped by 23 cm at 3:12 in the replay.'
    opened.navigate('Home')
    with frames(opened, size, scale, details=False) as render:
        render()
        widgets.clear()
        drawn.clear()
        render()
        assert not opened.draw_failures
        assert {result.headline, result.also, 'Show on timeline', '##Tracking', '##Reflections'} <= set(widgets)
        assert widgets['Show on timeline'][3] < widgets['##Tracking'][1]
        assert [name for name, *_ in drawn] == (['path'] if size[0] >= 1200 and scale == 1 else [])
        press(render, 'Show on timeline')
        assert opened.tab == 'Timeline' and opened.timeline_focus == result.moment


@pytest.mark.parametrize('typed', [True, False])
@pytest.mark.parametrize('size, scale', SIZES)
def test_home_always_says_which_tracker_and_when(opened, widgets, size, scale, typed):
    """The headline counts the interruptions. The line with the tracker and the time gives way to nothing."""
    result = replayed(opened, (47.8, 3.), (60., .3))
    result = opened.data.cards['Tracking'] = replace(result, headline='2 tracking interruptions in replay.')
    if typed:
        opened.data.times = moments.Moments(moment.Clock(300., datetime(2026, 5, 6, 21, 41, 12), saved=True))
    opened.navigate('Home')
    with frames(opened, size, scale, details=False) as render:
        render()
        widgets.clear()
        render()
        line, = (text for text in widgets if text.startswith(f'At 0:47.80, {FOOT} stopped reporting a position.'))
        second, = (text for text in widgets if result.also in text)  # in one line with it where there is less room
        assert ('That was at ' in line) == typed and (second == line) == (size[1] < 735 or scale > 1)
        assert not opened.draw_failures and widgets[second][3] < widgets['##Tracking'][1]


def test_the_cards_show_the_way_of_the_tracker(opened, drawn, widgets):
    result = replayed(opened)
    found = card(opened, 'Overview')
    assert found.headline == result.headline and drawn[-1][:2] == ('path', (opened.data.replay['jumps']['devices'][FOOT], 'Your right foot'))
    found = card(opened, 'Timeline')
    assert found.headline == 'Your right foot jumped by 23 cm at 3:12 in the replay.'
    assert found.lines[0] == ('Just before that, it froze for 1.2 seconds: the driver used no light for its position and '
                              'held it still.')
    name, (_, who, freeze), _ = drawn[-1]
    assert (name, who, freeze['duration_s']) == ('travel', 'Your right foot', 1.2)
    with frames(opened, (1200, 735), 1, details=False) as render:
        for tab in ('Overview', 'Timeline'):
            opened.navigate(tab)
            for expanded in ((), {tab}):
                opened.expanded = set(expanded)
                render()
                render()
                assert not opened.draw_failures, (tab, opened.draw_failures)


@pytest.mark.parametrize('live,where', [([(192.7, .23)], ''), ([(62., .23)], ' in the replay, but not while you recorded'),
                                        ([(192.7, .23), (62., .06)], ' in the replay'),
                                        ([], ' in the replay, but not while you recorded')])
def test_the_timeline_says_in_the_replay_when_home_does(opened, live, where):
    result = replayed(opened, live=live)
    assert result.headline == card(opened, 'Timeline').headline == f'Your right foot jumped by 23 cm at 3:12{where}.'


LONG = ('Time before a tracker was put on is not counted: up to 0:20 for the first one, up to 1:23 for the last. Your waist '
        'tracker was put down from 3:30 to 4:20. That time does not count for it. This leaves out 2 interruptions, 40 '
        'seconds without tracking.')


def everything(app):
    """A jump that leads, with all that can be said beside it."""
    result = replayed(app, (60., .3), live=[(192.7, .23), (62., .4)])
    result = app.data.cards['Tracking'] = replace(
        result, left_out=LONG, source='Walkthrough knows the body part from how you stood and moved in this recording. Not '
        'right? Correct it in the app, under Trackers.', warning='While you recorded, your left foot (Tracker 10) lost '
        'tracking for 6.0 seconds. The replay does not show it. See While you recorded in Details.')
    app.data.cards['Timeline'] = replace(app.data.cards['Timeline'], left_out=LONG)
    app.data.times = moments.Moments(moment.Clock(300., datetime(2026, 5, 6, 21, 41, 12), saved=True))
    return result


@pytest.mark.parametrize('tab, step', [('Overview', 'Show on timeline'), ('Timeline', 'Show all clips')])
@pytest.mark.parametrize('size, scale', SIZES[:-1])  # the smallest window has no card
def test_the_next_step_stays_in_view_with_everything_to_say(opened, widgets, size, scale, tab, step):
    everything(opened)
    opened.navigate(tab)
    with frames(opened, size, scale, details=False) as render:
        render()
        widgets.clear()
        render()
        assert not opened.draw_failures
        assert widgets[step][3] < size[1] - 45*scale  # the status line is below the page
        if size[0] >= 1200 and scale == 1:
            assert widgets['##More detail'][3] < size[1] - 45*scale
        shown = [text for text in widgets if 'Time when a tracker was not worn' in text or text == LONG]
        assert len(shown) == 1  # in full or in short
        if tab == 'Overview':  # Nothing is lost: More detail says all of it. Timeline takes its own from the replay.
            opened.expanded = {tab}
            render()
            widgets.clear()
            render()
            assert LONG in widgets


@pytest.mark.parametrize('size, scale', SIZES[:-1])
def test_home_keeps_a_check_in_view_with_everything_to_say(opened, widgets, size, scale):
    everything(opened)
    opened.navigate('Home')
    with frames(opened, size, scale, details=False) as render:
        render()
        widgets.clear()
        render()
        assert not opened.draw_failures
        assert widgets['##Tracking'][1] < size[1] - 90*scale and widgets['Show on timeline'][3] < widgets['##Tracking'][1]
        assert (LONG in widgets) == (size[0] == 1920)
        short = 'Time when a tracker was not worn is left out: 2 interruptions, 40 seconds without tracking. See Overview.'
        assert (short in widgets) == (size[0] != 1920)


def test_the_map_asks_for_no_interruption_at_the_time_of_a_jump(opened, demo):
    replayed(opened, (60., .3))
    data = opened.data
    opened.load(demo, data)
    assert data.cards['Tracking'].kind == 'jump' and opened.focus_time == data.cards['Tracking'].moment
    assert opened.map_device == FOOT and opened.map_moment is None


def test_a_freeze_marks_the_tracker_on_the_figure(opened, drawn, widgets):
    result = replayed(opened, freeze=True)
    assert result.headline == 'Your right foot froze for 1.2 seconds at 3:11 in the replay.'
    found = card(opened, 'Overview')
    assert found.headline == result.headline and drawn[-1][0] == 'figure' and drawn[-1][1][0]['right foot'] == 'bad'
    found = card(opened, 'Timeline')
    assert found.headline == result.headline and '1 clip to review.' in found.lines
    opened.navigate('Home')
    with frames(opened, (1200, 735), 1, details=False) as render:
        render()
        render()
        assert not opened.draw_failures and 'Show on timeline' in widgets


def test_home_says_what_came_second_behind_a_disconnect(opened, widgets, drawn):
    """Each of the two has a mark on the timeline and its own button."""
    result = replayed(opened, (60., .3), away=(100., 20.))
    assert result.headline == 'Your right controller disconnected at 1:40 and had no tracking for 20 seconds.' and result.clip
    opened.navigate('Home')
    with frames(opened, (1200, 735), 1, details=False) as render:
        render()
        widgets.clear()
        render()
        assert {result.headline, result.also, 'Show the jump'} <= set(widgets) and 'jumped by 23 cm' in result.also
        assert widgets['Show on timeline'][0] < widgets['Show the jump'][0] < widgets['Check placement'][0]
        press(render, 'Show the jump')
        assert opened.tab == 'Timeline' and (FOOT, opened.timeline_focus) == result.second
        render()
        assert not opened.draw_failures
    card(opened, 'Overview')
    assert drawn[-1][0] == 'figure' and drawn[-1][1][0]['right hand'] == 'bad'


def test_the_jump_behind_the_live_log_has_its_card_too(opened, widgets):
    """The live log leads, a disconnect comes next and the jump behind it. Its button opens the card of the jump."""
    replayed(opened, away=(100., 20.))
    data = opened.data
    current = dict(losses=[dict(device='Tracker 5', start_s=600., end_s=700.)],
                   timeline=[dict(device='Tracker 5', kind='tracking', t=0.), dict(device=HAND, kind='tracking', t=0.)],
                   recording_window=dict(start_s=900., end_s=1200.))
    result = data.cards['Tracking'] = v.overview(data.body, dict(replay=data.replay, current=current), data.activity, None)
    assert result.live and result.second[0] == FOOT
    opened.navigate('Home')
    with frames(opened, (1200, 735), 1, details=False) as render:
        render()
        press(render, 'Show the jump')
        render()
        assert opened.tab == 'Timeline' and not opened.draw_failures
        assert card(opened, 'Timeline').headline == 'Your right foot jumped by 23 cm at 3:12 in the replay.'


@pytest.mark.parametrize('size', [(1200, 735), (1100, 735), (1024, 768), (900, 560)])
def test_a_headline_is_drawn_as_high_as_it_was_measured(opened, monkeypatch, size):
    """The space in "23 cm" does not break. Measured with an ordinary one, the last line lay on the text below."""
    from walkthrough.app import finding

    drawn, text = [], finding._text

    def draw(said, font, color, width):
        text(said, font, color, width)
        drawn.append((said, finding.imgui.get_item_rect_size().y, finding._height(said, font, width)))
    monkeypatch.setattr(finding, '_text', draw)
    replayed(opened)
    said = [f'Your {part} jumped {how} {much} cm{rest}' for part in ('waist', 'left foot', 'right elbow', 'right controller')
            for much in (18, 103) for how, rest in (('by', ' at 3:12 in the replay.'),
                                                    ('3 times in the replay, by up to', '. The worst was at 3:12.'))]
    opened.navigate('Overview')
    with frames(opened, size, 1, details=False) as render:
        for headline in said:
            opened.data.cards['Tracking'] = replace(opened.data.cards['Tracking'], headline=headline)
            render()
            render()
    assert not opened.draw_failures and set(said) <= {item[0] for item in drawn}
    assert [item for item in drawn if abs(item[1] - item[2]) > 1] == []


@pytest.mark.parametrize('width', [900, 1005, 1024, 1070, 1200])
def test_the_words_under_the_curve_never_touch(opened, monkeypatch, width):
    replayed(opened)
    drawn, label = [], pictures.label

    def record(draw, x, y, text, *args, anchor=0., **kwargs):
        room = pictures.home._width(text, pictures.imgui.get_font())
        drawn.append((round(y), x - anchor*room, x - anchor*room + room, text))
        return label(draw, x, y, text, *args, anchor=anchor, **kwargs)
    monkeypatch.setattr(pictures, 'label', record)
    opened.navigate('Timeline')
    with frames(opened, (width, 768), 1, details=False) as render:
        for moment in ('3:12', '12:34', '1:02:03'):
            monkeypatch.setattr(jump_verdict, 'when', lambda t: moment)
            render()
            drawn.clear()
            render()
            row = sorted(item for item in drawn if item[3] == moment or item[3].endswith((' before', ' after')))
            assert all(a[2] < b[1] for a, b in zip(row, row[1:])), row
    assert not opened.draw_failures


def test_what_came_second_is_said_with_the_details_open_too(opened, widgets):
    result = replayed(opened, (60., .3))
    opened.navigate('Overview')
    opened.expanded = {'Overview'}
    with frames(opened, (1200, 735), 1, details=False) as render:
        render()
        widgets.clear()
        render()
        assert result.also == 'There was also a tracking interruption of 300 milliseconds.' and result.also in widgets


@pytest.mark.parametrize('scale', [0., .001, 60.])
def test_a_tiny_and_a_huge_way_can_be_drawn(opened, scale):
    replayed(opened)
    row = opened.data.replay['jumps']['devices'][FOOT]
    row['path'] = [[t, scale * along, scale * up] for t, along, up in row['path']]
    with frames(opened, (1200, 735), 1, details=False) as render:
        for tab in ('Home', 'Overview', 'Timeline'):
            opened.navigate(tab)
            render()
            render()
            assert not opened.draw_failures, (tab, opened.draw_failures)


@pytest.mark.parametrize('size, scale', SIZES)
def test_a_warning_leaves_room_for_the_page(opened, widgets, size, scale):
    result = everything(opened)
    opened.navigate('Home')
    with frames(opened, size, scale, details=False) as render:
        render()
        widgets.clear()
        render()
        assert not opened.draw_failures
        shown = result.warning if size[0] != 820 else 'While you recorded, your left foot (Tracker 10) lost tracking for 6.0 seconds.'
        assert shown in widgets and widgets[shown][3] <= size[1]
        assert widgets[shown][1] > size[1] * .6
