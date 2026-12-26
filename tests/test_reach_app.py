"""The part of the compare page about light from two or more base stations."""

import pytest

pytest.importorskip('imgui_bundle')
from imgui_bundle import imgui

from test_app_safety import frames
from test_reach import side
from walkthrough import compare, reach, verdicts
from walkthrough.app import home, tips
from walkthrough.app.main import App
from walkthrough.app.sessions import Sessions

SIZES = [((1200, 735), 1), ((820, 500), 1), ((1280, 720), 1.5), ((820, 500), 2)]


@pytest.fixture
def texts(monkeypatch):
    """Every text, heading and button label drawn, in order."""
    seen = []

    def trace(fn, index):
        def draw(*args, **kwargs):
            seen.append(args[index])
            return fn(*args, **kwargs)
        return draw

    for name in ('text_wrapped', 'text_unformatted', 'text_colored', 'button', 'separator_text', 'collapsing_header'):
        monkeypatch.setattr(imgui, name, trace(getattr(imgui, name), int(name == 'text_colored')))
    return seen


def compared(tmp_path, a, b):
    """The compare page right after two reports of the library were compared."""
    app = App(tmp_path, tmp_path)
    panel = app.sessions = Sessions(app.reports / 'catalog')
    panel.links = ['one', 'two']
    panel.entries = {key: dict(capture_time='2001-02-03T04:05:06', duration_s=1200, map_mismatch=False, copies=[], devices={})
                     for key in ('first', 'second')}
    panel.bindings = {'one': ('first', {}), 'two': ('second', {})}
    panel.states = {key: dict(copies=1, stale_sources=[], unverifiable_reports=[]) for key in panel.entries}
    panel.badges = {link: (verdicts.GOOD, verdicts.GOOD) for link in panel.links}
    panel.device_labels = {link: (['LHR-ABCDEF01'], ['Chest (confirmed) / LHR-ABCDEF01']) for link in panel.links}
    panel.devices = {link: {'LHR-ABCDEF01': 'chest'} for link in panel.links}
    panel.confirmed = {link: {'LHR-ABCDEF01'} for link in panel.links}
    panel.reports, panel.trackers, panel.key = [0, 1], [0, 0], 'first'
    panel._make_cards()
    panel.labels = ['#1', '#2']
    panel.output, panel.summary = tmp_path, compare.analyze(a, b, roles=['chest'])['summary']
    return app


def drawn(app, texts, size=(1200, 735), scale=1):
    with frames(app, size, scale, details=False) as render:
        app.navigate('Sessions')
        render()
        texts.clear()
        render()
        assert not app.draw_failures
    return list(texts)


@pytest.mark.parametrize('size, scale', SIZES)
def test_a_moved_station_gets_its_answer_under_not_comparable_yet(tmp_path, texts, size, scale):
    a, b = side('one', [.55, .97, .995]), side('two', [.96, .97, .99])
    for row in b[2]['bases'].values():
        row['base_xyz_m'] = [0, 0, 1]
    seen = drawn(compared(tmp_path, a, b), texts, size, scale)
    answer = 'Two or more base stations reached your chest 96% of the time. Before, it was 55%.'
    order = [seen.index(text) for text in ('Not comparable yet', reach.TITLE, reach.STILL, answer, 'More detail##two-stations',
                                           compare.REPEAT)]
    assert order == sorted(order)
    table = seen[seen.index(answer) + 1:order[-2]]
    assert table == ['Body part', 'Before', 'After', 'Change', 'Possibly your chest', '55%', '96%', 'More',
                     'Possibly your waist', '97%', '97%', 'About the same', 'Possibly your left foot', 'over 99%', '99%', 'About the same']
    assert not any('sweeps' in text for text in seen)  # the numbers behind it stay closed


def test_more_detail_shows_the_seconds_and_what_they_mean(tmp_path, texts, monkeypatch):
    header = tips.header

    def opened(label):
        if label.startswith('More detail##'):
            imgui.set_next_item_open(True)
        return header(label)

    monkeypatch.setattr(tips, 'header', opened)
    a, b = side('one', [.55, .97, .995]), side('two', [.96, .97, .99])
    seen = drawn(compared(tmp_path, a, b), texts)
    light = reach.compare(a, b)
    assert all(line in seen for line in reach.notes(light))
    start = seen.index('Fewer than two, before')
    assert seen[start + 4:start + 9] == ['Possibly your chest', '9:00', '0:48', '20:00', '20:00']


def test_no_answer_asks_for_what_is_missing_and_promises_nothing(tmp_path, texts):
    seen = drawn(compared(tmp_path, side('one', [.55] * 3, seconds=100.), side('two', [.9] * 3, seconds=100.)), texts)
    assert any(text.startswith("Can't tell how much light reached your body parts. Record at least") for text in seen)
    assert reach.STILL not in seen and 'Change' not in seen and 'More detail##two-stations' in seen


def test_shared_reports_do_not_promise_a_comparison(tmp_path, texts):
    a, b = side('one', [.55, .97, .99]), side('two', [.96, .97, .99])
    for report_set in (a, b):
        report_set[0]['anonymized'] = True
        report_set[0]['devices']['LHR-ABCDEF01']['confirmed_role'] = 'chest'
    seen = drawn(compared(tmp_path, a, b), texts)
    assert any(text.startswith('Anonymous labels cannot verify') for text in seen) and reach.STILL not in seen
    row = seen.index('Possibly your waist')
    assert seen[row:row + 4] == ['Possibly your waist', '97%', '97%', "Can't tell: placement unclear"]


def test_older_reports_compare_without_this_part(tmp_path, texts):
    a, b = side('one', [.55] * 3), side('two', [.9] * 3)
    del a[2]['two_stations']
    seen = drawn(compared(tmp_path, a, b), texts)
    assert compare.REPEAT in seen and reach.TITLE not in seen and 'More detail##two-stations' not in seen


def test_the_side_bar_is_the_same_as_before():
    assert len(home.PRIMARY) == 8 and len(home.ADVANCED) == 7
    assert home.title('Sessions') == 'Compare sessions'
