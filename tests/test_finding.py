"""The answer card on each detail page: what it claims, what it draws and what stays reachable."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

pytest.importorskip('imgui_bundle')

from test_app_safety import frames, press
from test_first_use import app, demo, widgets
from walkthrough import driver_log, verdicts as v
from walkthrough.app import finding, home, panels, pictures, radio


@pytest.fixture
def opened(app, demo):
    app.load(demo, panels.PanelData.load(demo))
    app.radio.view = radio.demo_view(False)
    return app


@pytest.fixture
def drawn(monkeypatch):
    """Keep the arguments of each picture."""
    seen = {}
    for name in ('figure', 'gap', 'strip', 'plan', 'signal', 'noise', 'slots', 'scene'):
        build = getattr(pictures, name)

        def record(*args, _name=name, _build=build, **kwargs):
            seen[_name] = args, kwargs
            return _build(*args, **kwargs)
        monkeypatch.setattr(pictures, name, record)
    return seen


def card(app, tab):
    app.tab = tab
    return finding.PAGES[tab](app)


def replayed(app, states, duration=300.):
    """Replace the replay and rebuild the cards that depend on it."""
    data = app.data
    data.replay = dict(driver_log.breakdown([], states), recording_offset_s=0)
    activity = data.activity = dict(data.activity, clips=[], duration_s=duration)
    for row in data.replay['losses']:
        event = dict(kind='loss', device=row['device'], start_s=row['start_s'], severity=1,
                     end_s=duration if row['end_s'] is None else row['end_s'], recovered=row['end_s'] is not None,
                     duration_s=row['duration_s'])
        activity['clips'].append(dict(start_s=0, end_s=duration, evidence=[event]))
    result = data.cards['Tracking'] = v.overview(data.body, dict(replay=data.replay), activity, None)
    data.cards['Timeline'] = v.timeline(activity, data.replay, result)
    data.__dict__.pop('losses', None)
    data.roles = None


@pytest.mark.parametrize('size, scale', [((1920, 1080), 1), ((1200, 735), 1), ((1280, 720), 1.5), ((820, 500), 2)])
def test_pages_draw_closed_and_open(opened, widgets, size, scale):
    with frames(opened, size, scale, details=False) as render:
        for tab in finding.PAGES:
            opened.navigate(tab)
            opened.expanded.clear()
            for _ in range(2):
                widgets.clear()
                render()
                assert not opened.draw_failures, (tab, opened.draw_failures)
            if '##More detail' not in widgets:
                assert scale == 2 or size[1] == 720  # A small window keeps the plain page.
                continue
            closed = set(widgets)
            press(render, '##More detail')
            assert opened.expanded == {tab}
            widgets.clear()
            render()
            assert not opened.draw_failures and set(widgets) - closed, tab
            press(render, '##More detail')
            assert not opened.expanded


def test_cards_agree_with_home(opened):
    for name, tab in home.DESTINATIONS.items():
        found = card(opened, tab)
        assert found.rating == opened.data.cards[name].rating
        if name != 'Timeline':
            assert found.headline == opened.data.cards[name].headline
    found = card(opened, 'Timeline')
    assert found.headline == 'Your right foot lost tracking from 2:00 to 2:04.'
    assert found.lines == ('Your left foot stayed tracked throughout the gap.', '4 clips to review.')


def test_links_to_other_evidence_open_the_details(opened):
    opened.show_moment('Tracker 11', 120.)
    assert opened.tab == 'Timeline' and not opened.expanded
    opened.show_moment('Tracker 4', 248.)
    assert opened.expanded == {'Timeline'}
    opened.show_placement('Tracker 4')
    assert opened.tab == 'Body' and 'Body' in opened.expanded


def test_radio_test_opens_unfolded(opened, widgets):
    opened.navigate('Wireless loss')
    with frames(opened, details=False) as render:
        render()
        press(render, 'Show radio test')
        widgets.clear()
        render()
        assert '1. ' + v.TESTS['Wireless'][0] in widgets and opened.guide is None


@pytest.mark.parametrize('other, stays', [
    ([], True),
    ([(121., 'Tracker 10', 'lost'), (122., 'Tracker 10', 'tracking')], False),
    ([(119., 'Tracker 10', 'coasting')], False),
    ([(121., 'Tracker 10', 'disconnected')], False),
])
def test_other_foot_claim_needs_evidence(opened, drawn, other, stays):
    start = [(0., d, 'tracking') for d in ('Tracker 10', 'Tracker 11')]
    replayed(opened, sorted(start + [(120., 'Tracker 11', 'lost'), (124., 'Tracker 11', 'tracking')] + other,
                            key=lambda row: row[0]))
    found = card(opened, 'Timeline')
    assert any('stayed tracked' in line for line in found.lines) == stays
    (rows, begin, end, ticks, title), _ = drawn['gap']
    assert [name for name, _ in rows] == ['Right foot', 'Left foot'] and title == '4 seconds' and ticks == [120, 124]
    for _, spans in rows:
        assert spans[0][0] == begin and spans[-1][1] == end
        assert all(a[1] == b[0] for a, b in zip(spans, spans[1:]))


def test_other_foot_without_states_stays_unknown(opened, drawn):
    replayed(opened, [(0., 'Tracker 11', 'tracking'), (120., 'Tracker 11', 'lost'), (124., 'Tracker 11', 'tracking')])
    found = card(opened, 'Timeline')
    assert not any('stayed tracked' in line for line in found.lines)
    assert [kind for _, _, kind in drawn['gap'][0][0][1][1]] == ['unknown']


def test_tracking_that_never_returns(opened, drawn):
    replayed(opened, [(0., 'Tracker 11', 'tracking'), (120., 'Tracker 11', 'lost')])
    found = card(opened, 'Timeline')
    assert found.headline == 'Your right foot lost tracking at 2:00.'
    assert "The recording doesn't show when tracking returned." in found.lines
    assert drawn['gap'][0][3:] == ([120.], 'Return not recorded')
    assert not any('returned at' in line for line in card(opened, 'Overview').lines)


def test_guesses_and_shared_placements(opened, drawn):
    rows = opened.data.body['devices']
    rows['Tracker 11'] = dict(rows['Tracker 11'], confirmed_role=None, guess='foot')
    for name in ('Tracker 2', 'Tracker 3', 'Tracker 4'):
        rows[name] = dict(rows[name], guess='right hand')
    replayed(opened, [(0., 'Tracker 11', 'tracking'), (120., 'Tracker 11', 'lost'), (124., 'Tracker 11', 'tracking')])
    found = card(opened, 'Overview')
    (marks, callouts, notes), _ = drawn['figure']
    assert found.headline.startswith('Tracker 11 ') and callouts[0][1] == 'Maybe foot'
    assert marks['left foot'] == marks['right foot'] == 'bad' and any('Side unknown' in text for text, _ in notes)
    opened.data.cards['Trackers'] = v.trackers(opened.data.body)
    card(opened, 'Body')
    marks, callouts, _ = drawn['figure'][0]
    assert marks['right hand'] == 'warn' and callouts[0][1:3] == ('Right hand', '3 trackers')
    rows['Tracker 11']['guess'] = 'unknown'
    card(opened, 'Overview')
    assert drawn['figure'][0][1] == () and ('Placement unknown', home.INK) in drawn['figure'][0][2]


def test_one_moment_marks_one_tracker(opened, drawn):
    rows = opened.data.body['devices']
    rows['Tracker 4'] = dict(rows['Tracker 4'], guess='foot')
    states = [(0., d, 'tracking') for d in ('Tracker 4', 'Tracker 11')]
    states += [(10., 'Tracker 4', 'lost'), (10.1, 'Tracker 4', 'tracking'),
               (120., 'Tracker 11', 'lost'), (124., 'Tracker 11', 'tracking')]
    replayed(opened, states)
    found = card(opened, 'Overview')
    marks = drawn['figure'][0][0]
    assert marks['right foot'] == 'bad' and marks['left foot'] == 'guess'
    assert found.lines[0] == 'The longest was 4 seconds at 2:00, on your right foot.'


@pytest.mark.parametrize('when, states', [
    # Two short losses outrank one longer loss. An open loss leads, but has no length to call the longest.
    ('0:10', [(10., 'Tracker 11', 'lost'), (10.1, 'Tracker 11', 'tracking'), (20., 'Tracker 11', 'lost'),
     (20.1, 'Tracker 11', 'tracking'), (30., 'Tracker 10', 'lost'), (30.9, 'Tracker 10', 'tracking')]),
    ('3:20', [(10., 'Tracker 11', 'lost'), (14., 'Tracker 11', 'tracking'), (200., 'Tracker 10', 'lost')]),
])
def test_longest_needs_every_length(opened, when, states):
    replayed(opened, [(0., d, 'tracking') for d in ('Tracker 10', 'Tracker 11')] + states)
    line = card(opened, 'Overview').lines[0]
    assert line.startswith('The main one was ') and f'at {when}' in line


def test_confirmed_foot_keeps_its_mark(opened, drawn):
    rows = opened.data.body['devices']
    rows['Tracker 4'] = dict(rows['Tracker 4'], guess='foot')
    card(opened, 'Body')
    assert drawn['figure'][0][0]['left foot'] == drawn['figure'][0][0]['right foot'] == 'good'


def test_timeline_without_a_card_still_shows_the_moment(opened):
    opened.data.cards['Timeline'] = replace(opened.data.cards['Timeline'], rating=v.UNKNOWN)
    opened.show_moment('Tracker 11', 120.)
    assert 'Timeline' in opened.expanded


def test_room_plan_skips_stations_the_recording_never_saw(opened, drawn):
    bases = opened.data.coverage['bases']
    bases['Retired'] = dict(next(iter(bases.values())), channel=0, active_s=0., blockers=[])
    card(opened, 'Base stations')
    assert [name for name, _ in drawn['plan'][0][0]] == ['1', '4', '9', '13']
    assert drawn['plan'][1]['lead'] == '1' and drawn['plan'][1]['cone']
    # Without Lighthouse 2.0 light, the mapped places are known but their channels are not.
    for base in bases.values():
        base.update(channel=0, active_s=0., blockers=[], shadow_voxels=0)
    opened.data.cards['Room coverage'] = v.coverage(opened.data.coverage, False, True)
    found = card(opened, 'Base stations')
    assert found.rating == v.UNKNOWN and drawn['plan'][1].get('lead') is None
    assert {name for name, _ in drawn['plan'][0][0]} == {''}


def test_unmatched_room_makes_no_location_claim(opened, drawn):
    opened.result = replace(opened.result, room_note='Current saved room used.')
    opened.data.cards['Room coverage'] = v.coverage(opened.data.coverage, True, False)
    assert card(opened, 'Base stations').picture is None
    opened.data.cards['Reflections'] = opened.data.cards['Room coverage']
    found = card(opened, 'Reflections')
    assert 'Open the recording with its original room map.' in found.lines and 'plan' not in drawn
    assert [action.label for action in found.actions] == ['Open recording']


def test_signal_needs_receiver_readings(opened, drawn):
    card(opened, 'Wireless loss')
    assert drawn['signal'][0][0] == 'Tracker 4' and .6 < drawn['signal'][0][1] < .7
    for row in opened.data.radio['devices'].values():
        row['radio_exchange'] = None
    opened.data.cards['Wireless'] = v.wireless(opened.data.radio)
    found = card(opened, 'Wireless loss')
    assert drawn['signal'][0][1] is None and found.rating == v.UNKNOWN


def test_radio_gap_is_never_joined(opened, drawn):
    found = card(opened, 'Radio over time')
    (values, rise, ticks), _ = drawn['noise']
    assert found.headline == 'Some channels got noisier from 09:16 to 09:31.' and found.tag == 'Limited data'
    assert values[48:54] == [None] * 6 and rise[:2] == (16, 31) and ticks[-1] == (80, '10:20')


def test_thin_spike_is_not_called_quiet(opened):
    chart = next(iter(opened.radio.view.ambient.values()))
    width = len(chart.data['columns'])
    chart.data.update(measured=[5] * width, delta_db=[[0.] * width for _ in chart.data['delta_db']])
    chart.__dict__.pop('trace', None)
    assert card(opened, 'Radio over time').rating == v.GOOD
    chart.data['measured'][3] = 1
    chart.data['delta_db'][2][3] = 25.
    chart.__dict__.pop('trace')
    found = card(opened, 'Radio over time')
    assert found.rating == v.UNKNOWN and found.tag == 'Limited data' and 'noisier' in found.headline


@pytest.mark.parametrize('failed', [False, True])
def test_saved_readings_are_not_called_missing(opened, failed):
    radio.handle(opened, 'radio_saved', (1234, failed))
    found = card(opened, 'Radio over time')
    text = ' '.join([*found.lines, *(line for _, line in found.notes)])
    assert found.headline == 'Your radio charts are not ready.' and text.count('Saved 1,234 new readings') == 1


def test_opening_the_overlay_page_starts_nothing(opened, widgets, monkeypatch):
    started = []
    monkeypatch.setattr(opened.overlay, 'start', lambda **kwargs: started.append(kwargs))
    opened.navigate('Live overlay')
    with frames(opened, details=False) as render:
        render()
        assert not started and 'Your overlay is off.' in widgets
        press(render, 'Start (live)')
        assert started == [{}]


@pytest.mark.parametrize('expanded', [False, True])
@pytest.mark.parametrize('state', ['Starting', 'LIVE', 'Demo', 'Paused', 'Waiting for openhouse', 'Stop failed'])
def test_running_overlay_always_shows_stop(opened, widgets, monkeypatch, state, expanded):
    stopped = []
    overlay = opened.overlay
    overlay.child = SimpleNamespace()
    overlay.status = dict(state=state, trackers=9, stations=4, calibrated=False, missing=[], motion='balanced')
    monkeypatch.setattr(overlay, 'poll', lambda: None)
    monkeypatch.setattr(overlay, 'request_stop', lambda: stopped.append(True))
    opened.navigate('Live overlay')
    try:
        with frames(opened, (1280, 720), details=expanded) as render:
            render()
            widgets.clear()
            render()
            assert not opened.draw_failures and 'Your overlay is off.' not in widgets
            assert widgets['Stop'][3] < 560
            assert state != 'LIVE' or 'Stand still with both feet flat until the floor fit is ready.' in widgets
            press(render, 'Stop')
            assert stopped == [True]
    finally:
        overlay.child = None
