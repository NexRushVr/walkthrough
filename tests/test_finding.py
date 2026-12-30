"""The answer card on each detail page: what it claims, what it draws and what stays reachable."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

pytest.importorskip('imgui_bundle')
from imgui_bundle import imgui

from test_app_safety import frames, press
from test_first_use import app, demo, widgets
from walkthrough import driver_log, verdicts as v
from walkthrough.app import finding, home, panels, pictures, radio, theme, tips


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


def test_clip_and_wireless_explanations_use_everyday_words(opened, monkeypatch):
    lines = []
    monkeypatch.setattr(panels, '_header', lambda *_: True)
    monkeypatch.setattr(tips, 'text', lines.append)
    with frames(opened) as render:
        opened.navigate('Timeline')
        render()
        opened.navigate('Wireless loss')
        for reason in ('Fewer than 300 usable pose bins.', 'Loss did not change with bearing.'):
            for device in opened.data.radio['devices'].values():
                device['direction'] = dict(reason=reason)
            render()
    assert not opened.draw_failures
    for words in ('15 seconds before the clip', 'matches the full replay', 'too few positions', 'direction from your head'):
        assert any(words in line for line in lines), words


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
    ([(121., 'Tracker 10', 'disconnected'), (123., 'Tracker 10', 'tracking')], False),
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


def test_the_figure_names_both_feet_first(opened, drawn):
    card(opened, 'Body')
    _, callouts, _ = drawn['figure'][0]
    assert {(role, title) for role, title, *_ in callouts} == {('left foot', 'Left foot'), ('right foot', 'Right foot')}


def test_guesses_and_shared_placements(opened, drawn):
    rows = opened.data.body['devices']
    rows['Tracker 11'] = dict(rows['Tracker 11'], confirmed_role=None, guess='foot')
    for name in ('Tracker 2', 'Tracker 3', 'Tracker 4'):
        rows[name] = dict(rows[name], guess='right hand')
    replayed(opened, [(0., 'Tracker 11', 'tracking'), (120., 'Tracker 11', 'lost'), (124., 'Tracker 11', 'tracking')])
    found = card(opened, 'Overview')
    (marks, callouts, notes), _ = drawn['figure']
    assert found.headline.startswith('Tracker 11 ') and callouts[0][1] == 'Possibly your foot'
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


def test_every_station_stays_on_the_map(monkeypatch):
    """A saved room can hold many stations close together. Their boxes went down past the edge of the map."""
    boxes = []

    class Draw:
        def __getattr__(self, name):
            return lambda *args, **options: boxes.append(args[:2]) if name == 'add_rect' else None

    with frames(None):
        for _ in range(2):  # see frames: its own last frame must not look like a copy of the first one
            imgui.new_frame()
            imgui.end_frame()
        for names in ([''] * 19, [str(n) for n in range(1, 13)]):
            # Four corners of a room. The last corner is the lowest one on the map.
            spots = [((n % 2) * 4 + n * .02, (n % 4 > 1) * 5 + n * .02) for n in range(len(names))]
            for w, h, k in ((419, 390, 1), (700, 480, 1), (640, 420, 1.5)):
                boxes.clear()
                imgui.new_frame()
                pictures.plan(list(zip(names, spots)))(Draw(), 20, 30, w, h, k)
                imgui.end_frame()
                _, (low, high), *tiles = boxes  # the frame, the map and one box per station
                assert len(tiles) == len(names)
                for (a, b), (c, d) in tiles:
                    assert low[0] <= a < c <= high[0] + .01 and low[1] <= b < d <= high[1] + .01
                if all(names):  # the numbers can be read
                    middles = [((a+c)/2, (b+d)/2) for (a, b), (c, d) in tiles]
                    assert not any(abs(p[0]-q[0]) < 26*k and abs(p[1]-q[1]) < 26*k
                                   for i, p in enumerate(middles) for q in middles[:i])


@pytest.mark.parametrize('size, scale', [((1200, 735), 1), ((820, 500), 1), ((1920, 1080), 1), ((1280, 720), 1.5)])
def test_a_map_without_light_is_not_cut(opened, monkeypatch, size, scale):
    """"No light meas..." stood beside it."""
    for base in opened.data.coverage['bases'].values():
        base.update(channel=0, active_s=0., blockers=[], shadow_voxels=0)
    opened.data.cards['Room coverage'] = v.coverage(opened.data.coverage, False, True)
    said, label = [], pictures.label

    def fits(draw, x, y, text, *args, big=False, width=None, **options):
        said.append(text)
        assert width is None or home._width(text, theme.emphasis() if big else imgui.get_font()) <= width, text
        return label(draw, x, y, text, *args, big=big, width=width, **options)

    monkeypatch.setattr(pictures, 'label', fits)
    opened.navigate('Base stations')
    with frames(opened, size, scale, details=False) as render:
        opened.expanded.clear()
        render()
        render()
    assert not opened.draw_failures and {'No light', 'measured', 'Top view'} <= set(said)


def test_unmatched_room_makes_no_location_claim(opened, drawn):
    opened.result = replace(opened.result, room_note='Current saved room used.')
    opened.data.cards['Room coverage'] = v.coverage(opened.data.coverage, True, False)
    assert card(opened, 'Base stations').picture is None
    opened.data.cards['Reflections'] = opened.data.cards['Room coverage']
    found = card(opened, 'Reflections')
    assert 'Open the recording with its original room map.' in found.lines and 'plan' not in drawn
    assert [action.label for action in found.actions] == ['Open recording']


def recognized(app, device, part):
    """As in a first recording: the body part comes from the movement, and nobody confirmed it."""
    row = app.data.body['devices'][device]
    row.update(confirmed_role=None, guess=part, recognized={'part': part, 'from': 'movement', 'looks': 4})


def test_a_disconnect_says_which_tracker_and_where_the_name_comes_from(opened, widgets):
    recognized(opened, 'Tracker 11', 'right foot')
    replayed(opened, [(0., 'Tracker 11', 'tracking'), (121., 'Tracker 11', 'disconnected')])
    result = opened.data.cards['Tracking']
    assert result.headline == 'Your right foot tracker disconnected at 2:01 and did not come back.' and not result.clip
    line = f'This is Tracker 11. {result.source}'
    assert line in card(opened, 'Overview').lines and line in card(opened, 'Timeline').lines
    opened.data.cards.update({name: replace(row, rating=v.GOOD) for name, row in opened.data.cards.items() if name != 'Tracking'})
    opened.navigate('Home')
    with frames(opened, (1200, 735), 1, details=False) as render:
        widgets.clear()
        render()
        assert not opened.draw_failures and line in widgets
        press(render, 'Check placement')
    assert opened.tab == 'Body'


def test_the_wireless_page_says_where_the_name_comes_from(opened):
    recognized(opened, 'Tracker 4', 'waist')
    for row in opened.data.radio['devices'].values():
        row['missing_pct'] = 0
    result = opened.data.cards['Wireless'] = v._named_wireless(opened.data.radio, opened.data.body)
    assert result.headline.startswith('Your waist tracker had ') and result.source
    assert result.source in card(opened, 'Wireless loss').lines


def test_signal_needs_receiver_readings(opened, drawn):
    for row in opened.data.radio['devices'].values():
        row['missing_pct'] = 0
    opened.data.cards['Wireless'] = v.wireless(opened.data.radio)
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


def test_an_open_page_says_nothing_twice(opened, monkeypatch):
    """The card's notes and the page below it are drawn together. The radio page has its notes itself."""
    said, wrapped = [], imgui.text_wrapped
    monkeypatch.setattr(imgui, 'text_wrapped', lambda text: said.append(text) or wrapped(text))
    for tab, details in (('Radio over time', False), ('Radio over time', True), ('Timeline', True), ('Overview', True)):
        opened.navigate(tab)
        opened.expanded = {tab} if details else set()
        with frames(opened, details=False) as render:
            render()
            said.clear()
            render()
        assert not opened.draw_failures
        long = [text for text in said if text.count(' ') > 3 and text[0] != '#']  # the open clip is in the list too
        assert len(long) == len(set(long)), sorted(text for text in long if long.count(text) > 1)
        assert tab != 'Radio over time' or 'Example scan with a gap in coverage.' in said


def test_several_devices_share_one_thing_to_try(opened, monkeypatch):
    row, who, link = next(item for item in opened.data.summary if item[0].target.startswith('driver_log.html'))
    more = [(replace(row, observation=f'Tracker {n} did this.'), f'Tracker {n}', link) for n in (4, 5)]
    opened.data.__dict__['summary'] = [(row, who, link), *more]
    said, wrapped = [], imgui.text_wrapped
    monkeypatch.setattr(imgui, 'text_wrapped', lambda text: said.append(text) or wrapped(text))
    opened.navigate('Driver events')
    with frames(opened) as render:
        render()
        said.clear()
        render()
    assert not opened.draw_failures and 'Tracker 5 did this.' in said and said.count(row.test) == 1


def test_the_report_says_what_to_try_once_too(demo):
    details = demo.index.read_text(encoding='utf-8').partition('Other checks and recording information')[2]
    assert details.count('Tracking stopped') > 1 and details.count('A similar interruption in both directions') == 1


def test_the_movement_strip_says_which_body_part_it_is(opened, widgets):
    opened.navigate('Timeline')
    opened.all_devices = True
    with frames(opened) as render:
        render()
    assert {'Tracker 11 (right foot)', 'Tracker 1 (headset)', 'Tracker 4 (tracker)'} <= set(widgets)


@pytest.mark.parametrize('size, scale', [((1920, 1080), 1), ((1200, 735), 1)])
def test_notes_under_a_card_leave_more_detail_in_view(opened, widgets, monkeypatch, size, scale):
    build = finding.PAGES['Body']
    notes = tuple((finding.theme.WARN, f'{part} tracker needs a look.') for part in ('Left foot', 'Right foot'))
    monkeypatch.setitem(finding.PAGES, 'Body', lambda app: replace(build(app), notes=notes))
    opened.navigate('Body')
    with frames(opened, size, scale, details=False) as render:
        render()
        widgets.clear()
        render()
    assert not opened.draw_failures and all(text in widgets for _, text in notes)
    assert widgets['##More detail'][3] < size[1] - 45*scale


def test_a_number_is_never_cut_at_its_point():
    text = 'In replay, openhouse 1.0.5 had 8 seconds more than openhouse 1.0.4, and 4.31% of 3.5 minutes.'
    with frames(None):
        for _ in range(2):  # see frames: its own last frame must not look like a copy of the first one
            imgui.new_frame()
            imgui.end_frame()
        imgui.new_frame()
        cut = 0
        for width in range(150, 900):
            whole = tips.whole(text, width)
            assert width/3 < whole <= width
            for number in ('1.0.5', '1.0.4', '4.31%', '3.5'):
                # The height grows with every line: the text up to the number, with and without its end.
                before = text[:text.index(number)]
                lines = [imgui.calc_text_size(before + part, wrap_width=whole).y for part in (number[:number.index('.') + 1], number)]
                assert lines[0] == lines[1], (width, number)
                cut += len({imgui.calc_text_size(before + part, wrap_width=width).y for part in (number[:2], number)}) > 1
        assert cut  # without it, some widths do cut one
        assert tips.whole('No number here.', 100) == 100
        imgui.end_frame()


@pytest.mark.parametrize('draw', ['note', 'header'])
def test_no_page_cuts_a_number_at_its_point(monkeypatch, draw):
    """The notes under a card and the head of the version table: "26.29" and "openhouse 1.0.4" stay in one piece."""
    text = 'The longest was 26.29 seconds, in the replay of openhouse 1.0.4.' if draw == 'note' else 'openhouse 1.0.4'
    said = []
    for name in ('text_wrapped', 'text_unformatted'):
        real = getattr(imgui, name)
        monkeypatch.setattr(imgui, name, lambda label, real=real: (said.append(
            (label, imgui.internal.get_current_window().dc.text_wrap_pos - imgui.get_cursor_pos_x())), real(label))[1])
    cut = 0
    with frames(None):
        for _ in range(2):
            imgui.new_frame()
            imgui.end_frame()
        for width in range(100, 520, 3 if draw == 'note' else 4):  # as in frames(): no two tests in a row end on the same frame
            imgui.new_frame()
            imgui.set_next_window_size((width, 400))
            imgui.begin('narrow')
            room = imgui.get_content_region_avail().x
            said.clear()
            if draw == 'note':
                tips.colored(theme.WARN, text)
            else:
                theme.table('versions', (text, 'Tracker'), [('1', '2')])
            (label, wrap), = [row for row in said if row[0] == text]
            for number in ('26.29', '1.0.4'):
                if number in text:
                    before = text[:text.index(number)]
                    lines = {imgui.calc_text_size(before + part, wrap_width=wrap).y for part in (number[:number.index('.') + 1], number)}
                    cut += len({imgui.calc_text_size(before + part, wrap_width=room if draw == 'note' else wrap + 9).y
                                for part in (number[:number.index('.') + 1], number)}) > 1
                    if width > (120 if draw == 'note' else 250):  # a column that has no room for the number itself
                        assert len(lines) == 1, (width, number)
            imgui.end()
            imgui.end_frame()
    assert cut  # without the fix, some of these widths cut one


def test_a_table_breaks_no_name_or_number(monkeypatch):
    """Ten equal columns broke every serial number in two. What does not fit follows in a second table."""
    columns = ('Device', 'Tracked, live', 'Coasting, live', 'Coasting episodes', 'Lost, live', 'Searching, live',
               'Off or out of reach, live', 'Jumps, live', 'Largest jump', 'Coasting, replay')
    rows = [(f'LHR-{n}{n}ABCD{n}{n}', '466.5 s', '0.5 s', 3, '0.0 s', '0.0 s', '1200.0 s', 1, '13 cm', '0.5 s') for n in range(1, 9)]
    cells, tables = [], []
    text, begin = imgui.text_unformatted, imgui.begin_table
    monkeypatch.setattr(imgui, 'text_unformatted', lambda label: (cells.append(
        (label, imgui.get_content_region_avail().x)), text(label))[1])
    monkeypatch.setattr(imgui, 'begin_table', lambda name, count, *args: (tables.append(count), begin(name, count, *args))[1])
    parts = {}
    with frames(None):
        for _ in range(2):  # see frames: its own last frame must not look like a copy of the first one
            imgui.new_frame()
            imgui.end_frame()
        for width in (1700, 900, 700, 540, 400, 900):  # one window that is resized
            for _ in range(2):
                cells.clear()
                tables.clear()
                imgui.new_frame()
                imgui.set_next_window_size((width, 700))
                imgui.begin('table')
                theme.table('while-recording', columns, rows)
                imgui.end()
                imgui.end_frame()
            parts[width] = len(tables)
            assert sum(tables) == 10 + len(tables) - 1  # only the first column is repeated
            assert {str(item) for row in (columns, *rows) for item in row} == {label for label, _ in cells}
            for label, room in cells:
                for word in label.split():
                    assert imgui.calc_text_size(word).x <= room, (width, word)
            # Without a long word the columns stay as they were asked for.
            if width == 1700:
                assert len({round(room) for _, room in cells}) <= 2
    assert parts == {1700: 1, 900: 1, 700: 2, 540: 2, 400: 3}


@pytest.mark.parametrize('size, scale', [((820, 500), 1), ((1280, 720), 1.5)])
def test_the_session_table_does_not_break_the_name_of_the_recording(opened, monkeypatch, size, scale):
    """Openhouse gives a recording a name that is longer than half of a small window."""
    name, rooms, text = 'recording-20260102-030405-123456789012', [], imgui.text_unformatted
    opened.data.body['recording'] = name
    monkeypatch.setattr(imgui, 'collapsing_header', lambda label, _draw=imgui.collapsing_header: (_draw(label), True)[1])
    monkeypatch.setattr(imgui, 'text_unformatted', lambda label: (label == name and rooms.append(
        imgui.get_content_region_avail().x - imgui.calc_text_size(name).x), text(label))[1])
    opened.navigate('Overview')
    with frames(opened, size, scale) as render:
        render()
        render()
    assert not opened.draw_failures and rooms and min(rooms) >= 0


def test_help_for_a_focused_button_is_for_the_keyboard(monkeypatch):
    """A click leaves the focus on the button. Its explanation then hid the text beside it."""
    shown = []
    monkeypatch.setattr(tips, 'tooltip', shown.append)
    monkeypatch.setattr(imgui, 'is_item_hovered', lambda *args: False)
    monkeypatch.setattr(imgui, 'is_item_focused', lambda: True)
    for keys in (False, True):
        monkeypatch.setattr(imgui, 'get_io', lambda keys=keys: SimpleNamespace(nav_visible=keys))
        tips.hint('Coasting')
        assert bool(shown) == keys
