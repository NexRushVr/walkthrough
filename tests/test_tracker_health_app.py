"""The Health view under Trackers: one verdict on stored sensor layouts, and the place numbers as context."""

from dataclasses import replace

import pytest

pytest.importorskip('imgui_bundle')
from imgui_bundle import imgui

from test_app_safety import frames, press
from walkthrough import anonymize, health
from walkthrough.app import finding, home, panels, tips
from walkthrough.app.demo import make_result
from walkthrough.app.main import App

SIZES = [((1200, 735), 1), ((820, 500), 1), ((1280, 720), 1.5), ((820, 500), 2)]
FOOT = 'Tracker 11'  # the demo's right foot, confirmed, with the planted four-second interruption


@pytest.fixture(scope='module')
def demo(tmp_path_factory):
    return make_result(tmp_path_factory.mktemp('demo'))


@pytest.fixture
def texts(monkeypatch):
    """Every text and button label drawn, in order."""
    seen = []

    def trace(fn, index):
        def draw(*args, **kwargs):
            seen.append(args[index])
            return fn(*args, **kwargs)
        return draw

    for name in ('text_wrapped', 'text_unformatted', 'text_colored', 'button', 'separator_text'):
        monkeypatch.setattr(imgui, name, trace(getattr(imgui, name), int(name == 'text_colored')))
    return seen


def layouts(body, odd=None, result=health.DIFFERS):
    """The demo's eight trackers as one judged model, with one of them 0.53 mm from the rest if asked."""
    pucks = [name for name, row in body['devices'].items() if row['model'] == 'Demo puck']
    return dict(min_units=4, devices={
        name: dict(model='Demo puck', sensors=24, units=len(pucks), limit_mm=.4, layout_max_mm=.8,
                   layout_mm=.53 if name == odd else .2, result=result if name == odd else health.IN_LINE)
        for name in pucks})


def table_rows(cells, columns):
    """The header and the rows of a drawn table. What does not fit a small window follows below, after the first column."""
    starts = [i for i, text in enumerate(cells) if text == columns[0]] + [len(cells)]
    assert not starts[0]
    rows, done = [], 1
    for start, end in zip(starts, starts[1:]):
        width = 1
        while done < len(columns) and cells[start + width] == columns[done]:
            width, done = width + 1, done + 1
        part = [cells[i:i + width] for i in range(start, end, width)]
        assert not rows or [row[0] for row in part] == [row[0] for row in rows]
        rows = [a + b[1:] for a, b in zip(rows, part, strict=True)] if rows else part
    return rows


def loaded(tmp_path, demo, monkeypatch, change):
    """The demo report as if its placement data held what change makes of it."""
    original = panels.validated_reports

    def changed(*args, **kwargs):
        reports, extras = original(*args, **kwargs)
        change(reports[0])
        return reports, extras

    monkeypatch.setattr(panels, 'validated_reports', changed)
    app = App(tmp_path, tmp_path)
    app.load(replace(demo))
    assert app.data and not app.error, app.status
    return app


def test_health_is_a_view_of_trackers_and_not_a_sidebar_row():
    assert list(home.TRACKERS.items())[:3] == [('Body', 'Placement'), ('Tracker map', 'By tracker'), ('Tracker health', 'Health')]
    assert 'Tracker health' not in home.PRIMARY + home.ADVANCED and 'Tracker health' in panels.TABS
    assert home.current('Tracker health') == 'Body' and home.title('Tracker health') == 'Trackers'
    assert len(home.PRIMARY) == 8 and len(home.ADVANCED) == 7


@pytest.mark.parametrize('size, scale', SIZES)
def test_demo_page_says_that_its_model_has_no_limit(tmp_path, demo, texts, size, scale):
    app = App(tmp_path, tmp_path)
    app.load(replace(demo))
    with frames(app, size, scale) as render:
        app.navigate('Body')
        render()
        press(render, 'Health')
        assert app.tab == 'Tracker health'
        texts.clear()
        render()
        render()
        assert not app.draw_failures
    assert 'Walkthrough has no layout limit for your tracker model yet.' in texts
    assert 'Not compared: no limit for this model yet' in texts
    assert health.UNIT in texts and health.CONTEXT in texts
    # The planted interruption is on the right foot. It is reported as the place, and nothing is said about the unit.
    note = next(text for text in texts if text.startswith('One tracker lost tracking more than the others'))
    assert note == (f'One tracker lost tracking more than the others: {FOOT} (Confirmed right foot), '
                    '4 seconds in 1 interruption. Most of your other trackers lost none. Left foot: none. '
                    'Where it is worn can explain this.')
    assert 'Check' not in texts and 'Check tracker placement' not in texts and 'Open health report' not in texts
    assert {'Placement', 'By tracker', 'Health'} <= set(texts)
    # Hidden IDs: the demo report holds labels, and the page shows nothing else.
    assert not [text for text in texts if anonymize.SERIAL.search(text)]
    assert not app.data.summary or not any(row.source == health.SOURCE for row, _, _ in app.data.summary)


@pytest.mark.parametrize('size, scale', SIZES)
def test_a_unit_that_differs_is_shown_with_the_swap_test(tmp_path, demo, texts, monkeypatch, size, scale):
    app = loaded(tmp_path, demo, monkeypatch, lambda body: body.update(health=layouts(body, FOOT)))
    opened, placed = [], []
    monkeypatch.setattr(app, 'open_report', opened.append)
    with frames(app, size, scale) as render:
        app.navigate('Tracker health')
        render()
        texts.clear()
        render()
        assert not app.draw_failures
        shown = list(texts)
        press(render, 'Open health report')
        assert opened == ['body_roles.html#health']
        monkeypatch.setattr(app, 'show_placement', placed.append)
        press(render, 'Check tracker placement')
        assert placed == [FOOT]
    headline = 'Your right foot tracker differs from your other trackers of the same model.'
    assert shown.index('Check') < shown.index(headline) < shown.index(f'What to try - {health.SWAP}')
    assert 'Differs from the others (0.53 mm)' in shown and shown.count('In line (0.20 mm)') == 7
    assert 'Problem' not in shown
    columns = ['Tracker', 'Worn on', 'Stored sensor layout', 'Time without tracking', 'Position jumps',
               'Missing motion samples', 'Failed radio exchanges', 'Other side']
    table = table_rows(shown[shown.index(health.UNIT) + 1:shown.index(health.CONTEXT) - 1], columns)
    assert shown[shown.index(health.CONTEXT) - 1].startswith('Typical for your 8 worn trackers: time without tracking none, ')
    assert table[0] == columns
    assert table[1][:4] == [FOOT, 'Confirmed right foot', 'Differs from the others (0.53 mm)',
                            '4 seconds in 1 interruption']  # the unit that differs comes first
    assert table[1][7] == 'Left foot: none' and [len(row) for row in table] == [8] * 9
    assert not [text for text in shown if anonymize.SERIAL.search(text)]


def test_the_trackers_card_and_the_details_row_lead_to_health(tmp_path, demo, texts, monkeypatch):
    app = loaded(tmp_path, demo, monkeypatch, lambda body: body.update(health=layouts(body, FOOT)))
    headline = 'Your right foot tracker differs from your other trackers of the same model.'
    row, who, _ = next(item for item in app.data.summary if item[0].source == health.SOURCE)
    assert (row.state, row.device, who) == ('Worth checking', FOOT, f'{FOOT} (right foot, confirmed)')
    # The placements alone are fine. The card must not say so while its page shows a check.
    from walkthrough import verdicts

    assert verdicts.trackers(app.data.body).rating == 'Good'
    card, found = app.data.cards['Trackers'], finding.PAGES['Body'](app)
    assert (card.rating, card.headline, found.rating, found.headline) == ('Check', headline) * 2
    assert found.lines == ('It stores a different sensor layout. Tracker health shows the numbers and a test to try.',
                           'No duplicate placements found.') and not found.notes
    assert [action.label for action in found.actions] == ['See tracker health', 'Review placements', 'See battery']
    with frames(app, details=False) as render:
        app.navigate('Body')
        render()
        texts.clear()
        render()
        assert texts.count(headline) == 1 and 'See tracker health' in texts and 'Review placements' in texts
        press(render, 'See tracker health')
        assert app.tab == 'Tracker health' and not app.draw_failures
    with frames(app) as render:
        app.navigate('Overview')
        with monkeypatch.context() as patch:
            patch.setattr(panels.tips, 'header', lambda label: label.startswith('Details'))
            render()
            texts.clear()
            render()
            assert f'{who} / Tracker health, whole recording' in texts and f'What to try - {health.SWAP}' in texts
            # A stored layout is no radio matter: this row offers the health page, not the wireless one.
            assert texts.count('Check wireless') == sum(
                item[0].device in app.data.wireless_names and item[0].source != health.SOURCE for item in app.data.summary)
            press(render, 'Check tracker health')
        assert app.tab == 'Tracker health' and not app.draw_failures
    # Home says the same on its card. It keeps its own headline: a layout is the same in every recording.
    assert len(app.data.cards) == 6 and verdicts.first(app.data.cards) not in (None, 'Trackers')
    app.data.cards = {name: replace(card, rating='Check' if name == 'Trackers' else 'Good')
                      for name, card in app.data.cards.items()}
    assert verdicts.first(app.data.cards) is None
    with frames(app) as render:
        app.navigate('Home')
        render()
        texts.clear()
        render()
        assert not app.draw_failures
        assert app.data.cards['Tracking'].headline in texts and headline not in texts
        assert 'All six checks look good.' not in texts


@pytest.mark.parametrize('scale', [1, 1.5, 2])
def test_home_card_has_room_for_the_whole_sentence(tmp_path, demo, monkeypatch, scale):
    app = loaded(tmp_path, demo, monkeypatch, lambda body: body.update(health=layouts(body, FOOT)))
    headline = app.data.cards['Trackers'].headline
    seen, add = [], imgui.ImDrawList.add_text

    def trace(*args, **kwargs):
        seen.extend(arg for arg in args if isinstance(arg, str))
        return add(*args, **kwargs)

    monkeypatch.setattr(imgui.ImDrawList, 'add_text', trace)
    app.navigate('Home')
    for width in 1000, 1200, 1400:  # two cards beside each other, then three
        with frames(app, (width * scale, 900 * scale), scale) as render:
            render()
            seen.clear()
            render()
        assert not app.draw_failures and headline in seen, width
    # The narrowest cards. What has no room there ends after a whole word.
    with frames(app, (1080 * scale, 900 * scale), scale) as render:
        render()
        seen.clear()
        render()
    cut = [text for text in seen if text.startswith('Your right foot tracker')]
    assert len(cut) == 1 and (cut[0] == headline or headline.startswith(cut[0].removesuffix('...') + ' ')), cut


@pytest.mark.parametrize('trackers, change, headline, meaning, attempt', [
    (['Tracker 5'], dict(guess='static / not worn'), 'No duplicate placements found.',
     'Each known body position has a different device. 1 tracker hardly moved and looks not worn, so it is left out. '
     'If you wore it, confirm its placement.', 'Check guessed placements against what you wore.'),
    (['Tracker 8', 'Tracker 9'], dict(guess='knee'), 'Left and right could not be told apart.',
     'This is normal without a lighthouse headset or controllers in the recording.',
     'Check which side you wore each tracker on.'),
    (['Tracker 5'], dict(guess='unknown'), 'Some tracker placements are unknown.',
     'A device without a placement could share a position with another tracker.',
     'Check where each tracker was worn and record a few steps.')])
def test_a_layout_that_differs_hides_no_advice_about_the_placements(tmp_path, demo, texts, monkeypatch, trackers, change,
                                                                    headline, meaning, attempt):
    """A layout is the same in every recording, so what it hides would stay hidden for good."""
    def altered(body):
        body['health'] = layouts(body, FOOT)
        for name in trackers:
            body['devices'][name].update(change)
            body['devices'][name].pop('confirmed_role', None)

    app = loaded(tmp_path, demo, monkeypatch, altered)
    differs = 'Your right foot tracker differs from your other trackers of the same model.'
    found = finding.PAGES['Body'](app)
    assert (found.rating, found.headline) == ('Check', differs)
    assert found.lines == ('It stores a different sensor layout. Tracker health shows the numbers and a test to try.',
                           f'{headline} {meaning}')
    with frames(app, details=False) as render:
        app.navigate('Body')
        render()
        texts.clear()
        render()
        assert f'{headline} {meaning}' in texts and not app.draw_failures
    monkeypatch.setattr(tips, 'header', lambda label: True)
    with frames(app) as render:  # More detail replaces the lines of the card, so it says both itself
        render()
        texts.clear()
        render()
        assert not app.draw_failures
    assert texts.index(health.SWAP) < texts.index(f'{headline} {meaning}') < texts.index(attempt)


def test_placements_that_need_a_check_come_before_the_layout(tmp_path, demo, texts, monkeypatch):
    def change(body):
        body['health'] = layouts(body, FOOT)
        body['devices']['Tracker 10']['confirmed_role'] = 'right foot'

    app = loaded(tmp_path, demo, monkeypatch, change)
    found = finding.PAGES['Body'](app)
    assert found.rating == app.data.cards['Trackers'].rating == 'Problem'
    assert found.headline == 'Trackers 10 and 11 are assigned to right foot.'
    assert [text for _, text in found.notes] == [
        'Your right foot tracker differs from your other trackers of the same model.']
    assert [action.label for action in found.actions] == ['Review placements', 'See tracker health', 'See battery']


def test_healthy_layouts_add_no_note_to_the_trackers_card(tmp_path, demo, texts, monkeypatch):
    app = loaded(tmp_path, demo, monkeypatch, lambda body: body.update(health=layouts(body)))
    with frames(app, details=False) as render:
        app.navigate('Body')
        render()
        texts.clear()
        render()
        assert 'See tracker health' not in texts and not [text for text in texts if 'sensor layout' in text]
        app.navigate('Tracker health')
        render()
        texts.clear()
        render()
        assert not app.draw_failures
    assert texts[texts.index('Good') + 1] == 'The stored sensor layouts of your 8 Demo puck trackers agree.'
    assert 'Check tracker placement' not in texts and 'Open health report' in texts
    row, who, link = next(item for item in app.data.summary if item[0].source == health.SOURCE)
    assert (row.state, row.device, who, link) == ('No issue detected', '', '', None)


def test_several_units_over_the_limit_name_nobody(tmp_path, demo, texts, monkeypatch):
    def change(body):
        body['health'] = layouts(body, FOOT, health.SEVERAL)
        body['health']['devices']['Tracker 10'].update(layout_mm=.47, result=health.SEVERAL)

    app = loaded(tmp_path, demo, monkeypatch, change)
    with frames(app, details=False) as render:
        app.navigate('Tracker health')
        render()
        texts.clear()
        render()
        assert not app.draw_failures
    assert '2 trackers store sensor layouts that differ from the rest.' in texts
    assert 'Check tracker placement' not in texts
    assert texts.count('Differs from the rest (0.53 mm)') == texts.count('Differs from the rest (0.47 mm)') == 1
    row, who, _ = next(item for item in app.data.summary if item[0].source == health.SOURCE)
    assert (row.state, row.device, who) == ('Worth checking', '', '')


@pytest.mark.parametrize('change', [lambda body: body.pop('health'), lambda body: body.update(health='x'),
                                    lambda body: body.update(health=dict(devices={FOOT: None}))])
def test_report_from_before_the_check_still_opens(tmp_path, demo, texts, monkeypatch, change):
    app = loaded(tmp_path, demo, monkeypatch, change)
    with frames(app) as render:
        for tab in ('Body', 'Overview', 'Tracker health'):
            app.navigate(tab)
            render()
            texts.clear()
            render()
            assert not app.draw_failures, tab
    assert not any(row.source == health.SOURCE for row, _, _ in app.data.summary)
    if 'Tracker health was not measured in this report.' in texts:
        assert 'Open the recording again to add it.' in ' '.join(texts) and texts.count('Not measured') == 8
    else:
        assert 'Not enough same-model trackers to compare.' in texts
    assert any(text.startswith('One tracker lost tracking more than the others') for text in texts)


def test_page_waits_for_a_recording(tmp_path, texts):
    app = App(tmp_path, tmp_path)
    with frames(app) as render:
        app.navigate('Tracker health')
        render()
        render()
        assert not app.draw_failures
    assert 'Open a recording on Home or Overview to see results.' in texts
