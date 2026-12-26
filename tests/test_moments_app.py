"""The time of day beside a moment on Home, Overview and Timeline, and the box that finds a typed time."""

from dataclasses import replace
from datetime import datetime

import pytest

pytest.importorskip('imgui_bundle')
from imgui_bundle import imgui

from test_app_safety import frames, press
from test_finding import card, replayed
from test_first_use import app, demo, widgets
from walkthrough import moment, replay
from walkthrough.app import home, moments, panels

SENTENCE = 'That was at 21:43:12, about 3 minutes before you saved.'


@pytest.fixture
def opened(app, demo):
    app.load(demo, panels.PanelData.load(demo))
    app.data.times = moments.Moments(moment.Clock(300., datetime(2026, 5, 6, 21, 41, 12), saved=True))
    return app


@pytest.fixture
def plain(app, demo):
    app.load(demo, panels.PanelData.load(demo))
    return app


def shown(widgets):
    return '\n'.join(widgets)


def test_home_says_when(opened, widgets):
    second = opened.data.cards['Tracking'].also
    assert second == 'Your right foot also jumped by 23 cm at 3:12 in the replay.'
    with frames(opened, (1920, 1080)) as render:
        render()
    assert {f'At 2:00, Tracker 11 stopped reporting a position. {SENTENCE}', second} <= set(widgets)
    widgets.clear()
    with frames(opened) as render:  # low: the details give way, but never what "That" is about
        render()
    said = ' '.join(widgets)
    assert f'At 2:00, Tracker 11 stopped reporting a position. {SENTENCE}' in said and second in said and not opened.draw_failures


def test_cards_say_when(opened):
    assert card(opened, 'Overview').lines[0] == SENTENCE + ' Tracking returned at 2:04.'
    assert card(opened, 'Timeline').lines[0] == SENTENCE
    states = [(0., 'Tracker 11', 'tracking'), (120., 'Tracker 11', 'lost')]
    replayed(opened, states)
    assert card(opened, 'Overview').lines[0] == SENTENCE
    replayed(opened, [*states, (124., 'Tracker 11', 'tracking'), (200., 'Tracker 11', 'lost'), (201., 'Tracker 11', 'tracking')])
    assert card(opened, 'Overview').lines[0] == f'The longest was 4 seconds at 2:00, on your right foot. {SENTENCE}'
    opened.data.times = moments.Moments(moment.Clock(300., None, saved=True))
    assert card(opened, 'Timeline').lines[0] == 'That was about 3 minutes before it was saved.'
    assert [action.label for action in card(opened, 'Timeline').actions][1:] == []


def test_nothing_without_a_clock(plain, widgets):
    """The demo has no real time of day. Every text stays as it was."""
    assert plain.data.times.clock is None
    assert card(plain, 'Overview').lines[0] == 'Tracking returned at 2:04.'
    assert card(plain, 'Timeline').lines[0] == 'Your left foot stayed tracked throughout the gap.'
    assert len(card(plain, 'Timeline').actions) == 1
    with frames(plain) as render:
        for tab in ('Home', 'Overview', 'Timeline'):
            plain.navigate(tab)
            render()
    assert not plain.draw_failures
    assert moments.FIND not in widgets and 'saved' not in shown(widgets).replace('saved report', '')


def test_never_with_hidden_ids(opened, widgets):
    opened.anonymize = True
    with frames(opened) as render:
        for tab in ('Home', 'Overview', 'Timeline'):
            opened.navigate(tab)
            render()
    assert not opened.draw_failures
    text = shown(widgets)
    assert '21:4' not in text and 'before you saved' not in text and moments.FIND not in widgets
    assert not moments.can_find(opened)


def test_the_clock_is_read_from_the_source(demo, tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(moment, 'read', lambda *args, **options: asked.append((args, options)) or moment.Clock(1.))
    source = tmp_path / 'recording-20260506-214608-last.lhraw'
    body = dict(recording=source.stem)
    activity = dict(duration_s=300.)
    result = replace(demo, synthetic=False, source=source)
    moments.Moments.read(result, body, activity)
    moments.Moments.read(replace(result, recording_note=replay.CUT_OFF_NOTE), body, activity)
    assert asked == [((source, source.stem, 300.), dict(cut_off=cut)) for cut in (False, True)]
    for quiet in (replace(result, anonymized=True), replace(result, source=None), replace(result, synthetic=True)):
        assert moments.Moments.read(quiet, body, activity).clock is None
    assert moments.Moments.read(result, {}, activity).clock is moments.Moments.read(result, body, None).clock is None
    assert len(asked) == 2


def test_find_a_typed_time(opened, widgets):
    opened.navigate('Timeline')
    with frames(opened, details=False) as render:
        render()
        press(render, 'Find a clock time...')
        assert opened.expanded == {'Timeline'}
        render()
        render()
        # Type into the box, which has the cursor.
        imgui.get_io().add_input_characters_utf8('21:43:40')
        render()
        render()
        assert opened.data.times.typed == '21:43:40'
        widgets.clear()
        press(render, moments.FIND)
        assert opened.focus_time == 148. and opened.focus_device is None and opened.tab == 'Timeline'
        widgets.clear()
        render()
        assert '21:43:40 is 2:28 in the recording.' in widgets
        near = next(text for text in widgets if text.startswith('Nearest marked problem: '))
        assert near.endswith('). That was at 21:43:42.')
        press(render, 'Show nearest problem')
        widgets.clear()
        render()
        assert opened.focus_device and not any(text.startswith('Nearest') for text in widgets)
        assert not opened.draw_failures


def test_find_a_typed_minute_shows_the_minute(opened):
    opened.navigate('Timeline')
    opened.data.times.typed = '21:43'
    with frames(opened) as render:
        press(render, moments.FIND)
        render()
        assert opened.focus_time == 108. and not opened.draw_failures
        assert moments.window(opened, 93., 123., 300.) == (108., 168.)
        opened.full_time = True
        assert moments.window(opened, 0., 300., 300.) == (0., 300.)


def marked(app, *events, unplaced=0):
    """Only these problems: (start, end, severity)."""
    rows = [dict(kind='loss', device=f'Tracker {n}', start_s=start, end_s=end, recovered=True, duration_s=end - start,
                 severity=severity) for n, (start, end, severity) in enumerate(events, 1)]
    clips = [dict(start_s=0., end_s=300., severity=0, evidence=rows)] if rows else []
    app.data.activity = dict(app.data.activity, clips=clips, unplaced_problems=unplaced)
    app.data._roll = None
    app.focus_time = app.focus_evidence = None


def page_for(app, widgets, text):
    """The lines that Timeline shows for a typed time."""
    app.navigate('Timeline')
    app.data.times.typed = text
    with frames(app) as render:
        press(render, moments.FIND)
        render()
        widgets.clear()
        render()
        assert not app.draw_failures
    return shown(widgets)


@pytest.mark.parametrize('text, events, found', [
    # 21:43 is 1:48 to 2:48 in the recording. The first problem ended 15 seconds before it.
    ('21:43', [(80., 93., 113), (146., 148., 102), (150., 158., 108), (164., 166., 102)], 'Tracker 3 at 2:30.00'),
    ('21:43', [(80., 93., 113), (150., 152., 102), (146., 148., 102)], 'Tracker 3 at 2:26.00'),  # equal: the first
    ('21:43', [(80., 107., 113), (170., 171., 101)], 'Tracker 1 at 1:20.00'),  # none inside: the nearest
    ('21:43', [(80., 93., 113), (170., 171., 101)], 'Tracker 2 at 2:50.00'),
    # The recording starts at 21:41:12, so that minute ends at 0:48.
    ('21:41', [(40., 41., 101), (55., 65., 110)], 'Tracker 1 at 0:40.00'),
    ('21:43:00', [(100., 107., 107), (112., 120., 108)], 'Tracker 1 at 1:40.00'),  # a second is a second
])
def test_nearest_problem_to_a_typed_minute(opened, widgets, text, events, found):
    marked(opened, *events)
    assert f'Nearest marked problem: {found}' in page_for(opened, widgets, text)


def event(kind, start, severity, device='Tracker 1', length=0.):
    more = dict(loss=dict(recovered=True, duration_s=length), jump=dict(distance_m=.23), freeze=dict(duration_s=length),
                rejection=dict(frames=30, base='Base station 1'))[kind]
    return dict(kind=kind, device=device, start_s=start, end_s=start + length, severity=severity, **more)


REJECTED = [event('rejection', float(t), 43) for t in range(100, 180, 4)]


@pytest.mark.parametrize('typed, kind', [
    ('21:43', 'jump'), ('21:43', 'freeze'),        # inside the minute, between many rejections
    ('21:43:20', 'jump'), ('21:43:20', 'freeze'),  # 21:43:20 is 2:08, and the jump was 12 seconds later
])
def test_a_typed_time_finds_the_jump_or_the_freeze_that_leads(opened, widgets, typed, kind):
    marked(opened)
    lead = event(kind, 140., 60.2, 'Tracker 11', 1.2 * (kind == 'freeze'))
    # A short interruption in the same minute is stronger on the timeline, but the headline names the other one.
    rows = [*REJECTED, *([event('loss', 150., 100.3, 'Tracker 3', .3)] if len(typed) == 5 else []), lead]
    opened.data.activity['clips'] = [dict(start_s=0., end_s=300., severity=0, evidence=rows)]
    opened.data.cards['Tracking'] = replace(opened.data.cards['Tracking'], device='Tracker 11', moment=140., kind=kind)
    assert f'Nearest marked problem: Tracker 11 at 2:20.00, {kind} (' in page_for(opened, widgets, typed)


def test_a_problem_that_is_far_away_does_not_hide_what_is_near(opened, widgets):
    marked(opened)
    rows = [*REJECTED, event('jump', 200., 60.2, 'Tracker 11')]
    opened.data.activity['clips'] = [dict(start_s=0., end_s=300., severity=0, evidence=rows)]
    assert 'Nearest marked problem: Tracker 1 at 2:28.00, rejection (' in page_for(opened, widgets, '21:43:40')


@pytest.mark.parametrize('unplaced, text', [
    (0, 'No problems were marked in this recording.'), (2, 'No problem with a time was marked in this recording.')])
def test_nothing_marked(opened, widgets, unplaced, text):
    marked(opened, unplaced=unplaced)
    page = page_for(opened, widgets, '21:43:40')
    assert text in page and page.count('marked in this recording') == 1


def test_a_time_that_is_not_found_replaces_the_one_before(opened, widgets):
    assert '21:43:40 is 2:28 in the recording.' in page_for(opened, widgets, '21:43:40')
    page = page_for(opened, widgets, '23:00')
    assert 'That is outside this recording.' in page
    assert '21:43:40' not in page and 'Nearest' not in page and 'No clip matches' not in page
    assert opened.focus_time == 148.
    assert '21:43:41 is 2:29 in the recording.' in page_for(opened, widgets, '21:43:41')


def test_time_that_is_not_in_the_recording(opened, widgets):
    opened.navigate('Timeline')
    with frames(opened) as render:
        for typed, answer in (('23:00', 'That is outside this recording. It runs from 21:41:12 to 21:46:12.'),
                              ('later', 'Type a time like 21:43 or 21:43:12.')):
            opened.data.times.typed = typed
            focus = opened.focus_time
            press(render, moments.FIND)
            widgets.clear()
            render()
            assert answer in widgets and opened.focus_time == focus


def test_a_new_report_forgets_the_typed_time(opened, demo):
    opened.data.times.typed = '21:43'
    moments.go(opened)
    assert opened.data.times.jump
    opened.load(demo, panels.PanelData.load(demo))
    assert opened.data.times.jump is None and opened.data.times.typed == ''


def test_the_next_time_replaces_the_typed_one(opened, monkeypatch):
    """A click into the box selects what is in it. Without that, 21:44 was typed into 21:43:30."""
    flags = []
    real = imgui.input_text_with_hint
    monkeypatch.setattr(imgui, 'input_text_with_hint', lambda *args: (flags.append(args[-1]), real(*args))[1])
    opened.navigate('Timeline')
    with frames(opened) as render:
        render()
    assert flags and all(flag & imgui.InputTextFlags_.auto_select_all for flag in flags)
