"""The measured explanation belongs to one device at one time."""
import pytest

pytest.importorskip('imgui_bundle')

from test_app_safety import frames
from test_finding import card, opened, replayed
from test_first_use import app, demo, widgets
from walkthrough import loss_clues, verdicts as v


def interruptions(opened):
    data = opened.data
    states = [(0., name, 'tracking') for name in ('Tracker 10', 'Tracker 11')]
    replayed(opened, states + [(5., 'Tracker 10', 'lost'), (5.5, 'Tracker 10', 'tracking'),
                               (8., 'Tracker 11', 'lost'), (10., 'Tracker 11', 'tracking')])
    other, main = data.replay['losses']
    other.update(before_loss='one', only_channel=5)
    main.update(before_loss='weak')
    data.cards['Tracking'] = v.overview(data.body, dict(replay=data.replay), data.activity, None)
    return other, main


def test_same_moment_same_explanation_on_both_cards(opened):
    other, main = interruptions(opened)
    sentence, attempt = loss_clues.text(main)
    for tab in ('Overview', 'Timeline'):
        found = card(opened, tab)
        assert sentence in found.lines and found.advice == attempt
        assert loss_clues.text(other)[0] not in found.lines
    assert sentence in opened.data.cards['Tracking'].meaning


def test_focus_another_clip_shows_only_its_own_explanation(opened, widgets):
    other, main = interruptions(opened)
    opened.show_moment(other['device'], other['start_s'])
    with frames(opened, details=False) as render:
        render()
        widgets.clear()
        render()
    assert not opened.draw_failures
    said = ' '.join(widgets)
    assert all(text in said for text in loss_clues.text(other))
    assert loss_clues.text(main)[0] not in said


def test_shared_pause_on_both_cards(opened):
    from walkthrough import driver_log, timeline

    data = opened.data
    names = ['Tracker 10', 'Tracker 11']
    states = [(t, name, kind) for t, kind in [(0., 'tracking'), (5., 'disconnected'), (8., 'tracking')] for name in names]
    data.replay = dict(driver_log.breakdown([], states), recording_offset_s=0.)
    for event in v.disconnects(data.replay):
        event['before_loss'] = 'shared_pause'
    data.activity['clips'] = timeline.suggestions(timeline.problems(data.replay, 300.), 300.)
    result = data.cards['Tracking'] = v.overview(data.body, dict(replay=data.replay), data.activity, None)
    data.cards['Timeline'] = v.timeline(data.activity, data.replay, result)
    sentence, advice = loss_clues.text(v.disconnects(data.replay)[0])
    for tab in ('Overview', 'Timeline'):
        found = card(opened, tab)
        assert sentence in ' '.join(found.lines) and found.advice == advice
