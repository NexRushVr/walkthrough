"""The answer to paste in a chat: five plain lines that name nobody and nothing."""

from dataclasses import replace
import re

import pytest

pytest.importorskip('imgui_bundle')

from imgui_bundle import imgui

from test_app_safety import frames, press
from test_finding import opened, replayed
from test_first_use import app, demo, widgets
from walkthrough import anonymize, answer, log_stretch, radio_link, verdicts as v
from walkthrough.app import answers, safety

RIGHT, LEFT = 'Tracker 11', 'Tracker 10'
START = [(0., RIGHT, 'tracking'), (0., LEFT, 'tracking')]
REPEAT = 'What to try: Repeat the move facing another way, then face the original direction and try again.'
VERSION = 'Wireless: Check. Checked with Walkthrough 1.2.3.'
WARNED = ' Walkthrough also shows a warning.'


def lines(app):
    text = answer.text(app.data, '1.2.3')
    rows = text.split('\n')
    assert len(rows) == 5 and all(rows)
    assert rows[-1] == f"Wireless: {app.data.cards['Wireless'].rating}. Checked with Walkthrough 1.2.3."
    for private in (anonymize.SERIAL, re.compile(r'[\\/]|Tracker \d|Base station \d|receiver \w*\d', re.I)):
        assert not private.search(text.replace('USB 3', '')), text
    return rows


def test_the_demo(opened):
    assert lines(opened) == [
        'Tracking: Problem. There was 1 tracking interruption. A device also jumped by 23 cm at 3:12 in the replay.',
        'When: 2:00 into a recording of 5:00 minutes. It lasted 4 seconds.',
        'Body part: right foot.', REPEAT, VERSION]


def test_several_interruptions(opened):
    replayed(opened, START + [(60.5, LEFT, 'lost'), (60.9, LEFT, 'tracking'), (120., RIGHT, 'lost'), (124., RIGHT, 'tracking')])
    assert lines(opened)[:3] == [
        'Tracking: Problem. There were 2 tracking interruptions on 2 devices.',
        'When: The longest was 2:00 into a recording of 5:00 minutes. It lasted 4 seconds.',
        'Body part: right foot.']
    replayed(opened, START + [(10., RIGHT, 'lost'), (10.1, RIGHT, 'tracking'), (20.25, RIGHT, 'lost'), (20.4, RIGHT, 'tracking'),
                              (30., LEFT, 'lost'), (30.9, LEFT, 'tracking')])
    assert lines(opened)[1] == 'When: The main one was 0:20.25 into a recording of 5:00 minutes. It lasted 150 milliseconds.'


def test_tracking_that_never_returns(opened):
    replayed(opened, START + [(120., RIGHT, 'lost')])
    assert lines(opened)[1:4] == [
        'When: 2:00 into a recording of 5:00 minutes. The recording does not show when tracking returned.',
        'Body part: right foot.', 'What to try: Keep the device connected and record until tracking returns.']


def test_a_guess_is_called_a_guess(opened):
    rows = opened.data.body['devices']
    states = START + [(120., RIGHT, 'lost'), (124., RIGHT, 'tracking')]
    rows[RIGHT] = dict(rows[RIGHT], confirmed_role=None, guess='foot')
    replayed(opened, states)
    assert lines(opened)[2] == 'Body part: possibly foot.'
    rows[RIGHT]['guess'] = 'unknown'
    replayed(opened, states)
    assert lines(opened)[2] == 'Body part: not known.'


def test_answers_without_an_interruption(opened):
    replayed(opened, START)
    assert lines(opened)[:3] == ['Tracking: Good. No tracking interruptions in the replay.',
                                 'When: The whole recording of 5:00 minutes.',
                                 'Body part: no device lost tracking in the replay.']
    opened.data.cards['Tracking'] = replace(opened.data.cards['Tracking'], warning='The live log has long interruptions at 21:43.')
    assert lines(opened)[0] == 'Tracking: Good. No tracking interruptions in the replay. Walkthrough also shows a warning.'
    replayed(opened, START + [(200., RIGHT, 'disconnected')])
    assert lines(opened)[:3] == ['Tracking: Check. A device disconnected and did not come back.',
                                 'When: 3:20 into a recording of 5:00 minutes.', 'Body part: right foot.']
    replayed(opened, START + [(1., 'Tracker 4', 'acquiring'), (1., 'Tracker 5', 'acquiring')])
    assert lines(opened)[0] == 'Tracking: Check. 2 connected devices never started tracking.'
    replayed(opened, [])
    assert lines(opened)[:3] == ["Tracking: Not enough data. The recording can't show how well tracking worked.",
                                 'When: The whole recording of 5:00 minutes.', 'Body part: not known.']


def test_every_kind_of_answer_mentions_a_warning(opened):
    replayed(opened, START + [(120., RIGHT, 'lost'), (124., RIGHT, 'tracking'), (200., LEFT, 'disconnected'), (202., LEFT, 'tracking')])
    assert opened.data.cards['Tracking'].warning == f'Your left foot tracker ({LEFT}) disconnected at 3:20 and had no tracking for 2 seconds.'
    assert lines(opened)[0] == 'Tracking: Problem. There was 1 tracking interruption.' + WARNED
    replayed(opened, [])
    card = opened.data.cards['Tracking']
    assert not card.warning and WARNED not in lines(opened)[0]
    for change in (dict(), dict(rating=v.CHECK, radio=True), dict(rating=v.CHECK, headline=f'{RIGHT} never started tracking.')):
        opened.data.cards['Tracking'] = replace(card, warning='The live log also has long tracking interruptions.', **change)
        assert lines(opened)[0].endswith('.' + WARNED)


def test_good_minutes_next_to_long_losses_are_no_warning(opened):
    """With long losses outside the recording, the page also repeats what the recording itself showed."""
    replayed(opened, START)
    good = opened.data.cards['Tracking']
    for inside, more in ((good.headline, ''), (f'{RIGHT} disconnected at 3:20 and did not come back.', WARNED)):
        opened.data.cards['Tracking'] = replace(good, rating=v.CHECK, live=True, headline='They are not in this recording.',
                                                warning=f'In this recording: {inside}')
        assert lines(opened)[0] == 'Tracking: Check. There were long tracking interruptions outside the recorded minutes.' + more


def test_answers_from_the_log_and_the_radio(opened):
    replayed(opened, START)
    good = opened.data.cards['Tracking']
    lead = dict(rating=v.CHECK, device=RIGHT, placement='Confirmed right foot')
    opened.data.cards['Tracking'] = replace(
        good, **lead, live=True, attempt=log_stretch.ADVICE,
        headline='The long tracking interruptions are not in this recording. They happened at 21:43-21:50.')
    assert lines(opened)[:3] == ['Tracking: Check. There were long tracking interruptions outside the recorded minutes.',
                                 'When: Outside this recording of 5:00 minutes.', 'Body part: right foot.']
    assert '21:4' not in answer.text(opened.data, '')
    opened.data.cards['Tracking'] = replace(good, **lead, radio=True, attempt=radio_link.ADVICE,
                                            headline=f'{RIGHT} left tracking 9 times. Missing radio data comes first.')
    assert lines(opened)[0] == ('Tracking: Check. A device kept slipping out of tracking after its radio data went missing.')
    opened.data.cards['Tracking'] = replace(good, **lead, headline=f'{RIGHT} did something new.')
    assert lines(opened)[0] == 'Tracking: Check. The check found something to look at.'


def test_shown_and_hidden_ids_give_the_same_text(opened):
    """A private report names devices by serial, an anonymous one by label. Neither gets into the text."""
    states = START + [(120., RIGHT, 'lost'), (124., RIGHT, 'tracking')]
    replayed(opened, states)
    hidden = answer.text(opened.data, '1.2.3')
    serials = {RIGHT: 'LHR-ABCDEF01', LEFT: 'LHR-ABCDEF02'}
    opened.data.body['devices'] = {serials.get(name, name): row for name, row in opened.data.body['devices'].items()}
    opened.data.body['recording'] = 'recording-20260506-214608-last'
    replayed(opened, [(t, serials[name], kind) for t, name, kind in states])
    assert opened.data.cards['Tracking'].device == 'LHR-ABCDEF01'
    assert answer.text(opened.data, '1.2.3') == hidden
    # Even an advice that would name a device one day.
    opened.data.body['devices'].update({'Tracker 1': {}, RIGHT: {}})
    card = opened.data.cards['Tracking']
    for first, second in (('LHR-ABCDEF01', 'LHB-ABCDEF01'), (RIGHT, 'Tracker 1')):
        opened.data.cards['Tracking'] = replace(card, attempt=f'Move {first} away from {second}.')
        assert lines(opened)[3] == 'What to try: Move the device away from the device.'


def test_every_length(opened):
    replayed(opened, START, duration=0.)
    assert lines(opened)[1] in ('When: The whole recording.', 'When: The whole recording of 0:00 minutes.')
    opened.data.activity = None
    assert lines(opened)[1] == 'When: The whole recording.'


@pytest.fixture
def clipboard(monkeypatch):
    """Tests never touch the real clipboard."""
    copied = []
    monkeypatch.setattr(imgui, 'set_clipboard_text', copied.append)
    return copied


@pytest.mark.parametrize('expanded', [False, True])
@pytest.mark.parametrize('anonymous', [False, True])
def test_copy_button(opened, widgets, clipboard, monkeypatch, expanded, anonymous):
    now = [100.]
    monkeypatch.setattr(answers, 'monotonic', lambda: now[0])
    opened.anonymize = anonymous
    opened.navigate('Overview')
    with frames(opened, details=expanded) as render:
        render()
        widgets.clear()
        render()
        assert 'Copied' not in widgets
        assert widgets['Copy answer'][1] == widgets['Show on timeline'][1]  # one row
        press(render, 'Copy answer')
        assert clipboard == [answer.text(opened.data, safety.version_text() + ' from the demo recording')]
        widgets.clear()
        render()
        assert 'Copied' in widgets and 'Copy answer' not in widgets
        now[0] += answers.COPIED_S
        widgets.clear()
        render()
        assert 'Copy answer' in widgets and not opened.draw_failures


def test_copy_button_in_a_small_window(opened, widgets, clipboard):
    opened.result = replace(opened.result, synthetic=False)
    opened.navigate('Overview')
    with frames(opened, (820, 500), 2, details=False) as render:
        render()
        assert '##More detail' not in widgets
        press(render, 'Copy answer')
    assert clipboard[0].endswith(f'\nWireless: Check. Checked with Walkthrough {safety.version_text()}.')


def test_a_jump_or_a_freeze_leads(opened):
    from test_jump_app import replayed as moved

    move = 'What to try: Repeat the move and see if it jumps in the same place. Then try it facing another way.'
    assert moved(opened).kind == 'jump'
    assert lines(opened)[:4] == ['Tracking: Check. A device jumped by 23 cm at 3:12 in the replay.',
                                 'When: 3:12 into a recording of 5:00 minutes.', 'Body part: right foot.', move]
    moved(opened, (60., .3), (90., .2))
    assert lines(opened)[0] == ('Tracking: Problem. A device jumped by 23 cm at 3:12 in the replay. '
                                'There were 2 tracking interruptions on 1 device.')
    assert moved(opened, freeze=True).kind == 'freeze'
    assert re.match(r'Tracking: Check\. A device froze for \d\.\d seconds at 3:1\d in the replay\.$', lines(opened)[0])
    assert lines(opened)[3] == move.replace('jumps', 'freezes')


def test_several_jumps(opened):
    from test_jump_app import FOOT, replayed as moved

    moved(opened)
    found = opened.data.replay['jumps']['devices'][FOOT]
    first = found['largest_jumps'][0]
    found.update(jumps=3, large_jumps=2, largest_jumps=[first, dict(recording_s=20., distance_m=.2), dict(recording_s=30., distance_m=.06)])
    opened.data.cards['Tracking'] = v.overview(opened.data.body, dict(replay=opened.data.replay), opened.data.activity, None)
    assert lines(opened)[:2] == ['Tracking: Problem. A device jumped 3 times in the replay, by up to 23 cm.',
                                 'When: The worst was 3:12 into a recording of 5:00 minutes.']


def test_a_jump_behind_a_disconnect(opened):
    from test_jump_app import replayed as moved

    moved(opened, away=(100., 20.))
    assert lines(opened)[:3] == ['Tracking: Check. A device disconnected and had no tracking for 20 seconds. '
                                 'A device also jumped by 23 cm at 3:12 in the replay.',
                                 'When: 1:40 into a recording of 5:00 minutes.', 'Body part: right hand.']
