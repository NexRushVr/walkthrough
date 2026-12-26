"""What to try is on the first card. It never makes the card taller than its picture."""

from dataclasses import replace
from datetime import datetime

import pytest

pytest.importorskip('imgui_bundle')

from test_app_safety import frames, press
from test_finding import card, opened, replayed
from test_first_use import app, demo, widgets
from walkthrough import log_stretch, moment, radio_link, verdicts as v
from walkthrough.app import finding, moments

SHORT = 'What to try: Repeat the move facing another way, then face the original direction and try again.'
RADIO = 'What to try: ' + radio_link.ADVICE
MANY = 'Affected devices include ' + ', '.join(f'Tracker {i}' for i in range(4, 12)) + '. '


def more_at(app, widgets, size=(1200, 735), scale=1):
    """Draw the Overview card. Where More detail starts is where the card ends."""
    app.navigate('Overview')
    with frames(app, size, scale, details=False) as render:
        render()
        widgets.clear()
        render()
    assert not app.draw_failures
    return widgets['##More detail'][1]


@pytest.fixture
def before(opened, widgets, monkeypatch):
    """The same window with the card as it was: without the advice."""
    def measure(*args):
        with monkeypatch.context() as patch:
            build = finding.PAGES['Overview']
            patch.setitem(finding.PAGES, 'Overview', lambda app: replace(build(app), advice=''))
            return more_at(opened, widgets, *args)
    return measure


def test_advice_is_on_the_card(opened, widgets):
    more_at(opened, widgets)
    result = opened.data.cards['Tracking']
    assert SHORT in widgets and result.meaning in widgets
    top, bottom = (widgets[text][1] for text in (result.meaning, SHORT))
    assert top < bottom < widgets['Show on timeline'][1]


@pytest.mark.parametrize('attempt', [None, radio_link.ADVICE, log_stretch.ADVICE])
@pytest.mark.parametrize('meaning', ['Tracking came back quickly. ', MANY, MANY * 3])
@pytest.mark.parametrize('size, scale', [((1200, 735), 1), ((1800, 1102), 1.5), ((1920, 1080), 1)])
def test_card_keeps_the_height_of_its_picture(opened, widgets, before, size, scale, attempt, meaning):
    opened.data.times = moments.Moments(moment.Clock(300., datetime(2026, 5, 6, 21, 41, 12), saved=True))
    replayed(opened, [(0., 'Tracker 11', 'tracking')] + [
        (t + d, 'Tracker 11', kind) for t in range(10, 200, 5) for d, kind in ((0., 'lost'), (.2, 'tracking'))])
    result = opened.data.cards['Tracking']
    opened.data.cards['Tracking'] = replace(result, attempt=attempt or result.attempt, meaning='Short.')
    height = before(size, scale)
    opened.data.cards['Tracking'] = replace(
        result, headline='38 tracking interruptions in replay. Missing radio data comes first.',
        attempt=attempt or result.attempt, meaning=meaning + result.meaning)
    assert more_at(opened, widgets, size, scale) == height
    shown = [text for text in widgets if text.startswith('What to try: ')]
    assert len(shown) == 1 and shown[0].endswith('.')
    assert ('What to try: ' + (attempt or result.attempt)).startswith(shown[0])


def test_long_text_gives_way_to_the_advice(opened, widgets):
    result = opened.data.cards['Tracking']
    long = MANY * 4 + result.meaning
    opened.data.cards['Tracking'] = replace(result, meaning=long)
    more_at(opened, widgets)
    assert SHORT in widgets and long not in widgets
    opened.navigate('Overview')
    with frames(opened, details=False) as render:
        render()
        press(render, '##More detail')
        widgets.clear()
        render()
        assert long in widgets and result.attempt in widgets  # nothing is lost
        assert SHORT not in widgets


def test_long_advice_ends_at_a_sentence(opened, widgets):
    result = opened.data.cards['Tracking']
    opened.data.cards['Tracking'] = replace(result, attempt='First step. ' * 80 + 'Last step.')
    more_at(opened, widgets)
    shown = next(text for text in widgets if text.startswith('What to try: '))
    assert shown.startswith('What to try: First step.') and shown.endswith('step.') and 'Last' not in shown


@pytest.mark.parametrize('rating', [v.GOOD, v.UNKNOWN])
def test_other_answers_have_advice_too(opened, widgets, rating):
    replayed(opened, [(0., 'Tracker 11', 'tracking')] if rating == v.GOOD else [])
    result = opened.data.cards['Tracking']
    assert result.rating == rating
    more_at(opened, widgets)
    assert 'What to try: ' + result.attempt in widgets and result.meaning in widgets


def test_other_cards_are_unchanged(opened):
    assert all(not card(opened, tab).advice for tab in finding.PAGES if tab != 'Overview')
