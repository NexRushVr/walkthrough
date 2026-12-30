"""First-use checks against the desktop widgets, without native windows or file dialogs."""

from contextlib import contextmanager
from dataclasses import replace

import pytest

pytest.importorskip('imgui_bundle')
from imgui_bundle import imgui

from test_app_safety import frames, press
from walkthrough import verdicts
from walkthrough.app import home
from walkthrough.app.main import App


@contextmanager
def screen(app, *args):
    # Let ImGui settle the layout and scrollbars before measuring or pressing.
    with frames(app, *args) as render:
        render()
        yield render


@pytest.fixture(scope='module')
def demo(tmp_path_factory, demo_copy):
    return demo_copy(tmp_path_factory.mktemp('demo') / 'synthetic-report')


@pytest.fixture
def app(tmp_path):
    return App(tmp_path, tmp_path)


@pytest.fixture
def widgets(monkeypatch):
    """Capture real labels, rectangles and disabled styles in drawing order."""
    seen = {}

    def trace(fn, index):
        def draw(*args, **kwargs):
            result = fn(*args, **kwargs)
            seen[args[index]] = (*imgui.get_item_rect_min(), *imgui.get_item_rect_max(), imgui.get_style().alpha)
            return result
        return draw

    for name in ('text_wrapped', 'text_unformatted', 'text_colored', 'button', 'invisible_button',
                 'separator_text', 'checkbox'):
        monkeypatch.setattr(imgui, name, trace(getattr(imgui, name), int(name == 'text_colored')))
    return seen


def test_home_results_above_fold(app, demo, widgets, monkeypatch):
    app.load(demo)
    badges = []
    badge = home.badge

    def record(draw, rating, *args, **kwargs):
        if not kwargs.get('small'):
            badges.append(rating)
        return badge(draw, rating, *args, **kwargs)

    monkeypatch.setattr(home, 'badge', record)
    with screen(app, (1280, 720), 1.5) as render:
        render()
        widgets.clear()
        badges.clear()
        render()
        assert not app.draw_failures
        assert widgets['##Tracking'][3] < 635
        assert widgets[home.HELP][3] < 720  # pinned at the bottom of the window
        assert 'Demo recording' in widgets
        assert widgets[app.data.cards['Tracking'].headline][1] < widgets['##Tracking'][1]
        assert widgets['Show on timeline'][3] < widgets['##Tracking'][1]
        assert all('##' + name in widgets for name in verdicts.CARDS)
        assert badges[-6:] == [app.data.cards[name].rating for name in verdicts.CARDS]
        assert widgets['Open recording'][3] - widgets['Open recording'][1] < 75
        press(render, 'Show on timeline')
        assert app.tab == 'Timeline' and app.timeline_focus == 120
        app.navigate('Home')
        app.data.cards = {name: replace(card, rating=verdicts.GOOD) for name, card in app.data.cards.items()}
        render()
        assert 'All six checks look good.' in widgets and not app.draw_failures


@pytest.mark.parametrize('rate,shown', [(27, '27%'), (.004, '<0.01%'), (19.999, '<20%'), (20, '20%')])
def test_wireless_follows_receiver_peak(app, demo, widgets, rate, shown):
    from walkthrough.app.panels import PanelData

    data = PanelData.load(demo)
    for name, row in data.radio['devices'].items():
        row['missing_pct'] = 0  # isolate the receiver reading from the demo's missing samples
        row['radio_exchange']['windows'] = []
        row['radio_exchange']['mean_loss_pct'] = rate if name == 'Tracker 11' else 0
    card = data.cards['Wireless'] = verdicts.wireless(data.radio)
    app.load(demo, data)
    assert data.wireless_names[app.radio_device] == 'Tracker 11'
    app.radio_device = data.wireless_names.index('Tracker 4')
    app.navigate('Wireless loss')
    with screen(app) as render:
        render()
        assert data.wireless_names[app.radio_device] == 'Tracker 11'
        assert 'Tracker 11' in card.headline and shown in card.headline
        assert 'Failed radio exchanges   ' + shown in widgets
        assert data.wireless_rows[app.radio_device][5] == shown
        assert not app.draw_failures


@pytest.mark.parametrize('source', ['Home', 'Overview', 'Details'])
def test_placement_follows_finding(app, demo, monkeypatch, source):
    from pathlib import Path
    from walkthrough import body_roles, compare
    from walkthrough.app import panels

    app.load(replace(demo, synthetic=False, source=Path('dance.lhraw')))
    target = app.data.cards['Tracking'].device
    opened = []
    monkeypatch.setattr(app, 'open_report', opened.append)
    with screen(app, (1280, 720), 1.5) as render:
        app.navigate('Timeline')
        press(render, 'Focus clip #3')  # the second one is the jump of the same foot
        other = app.focus_device
        assert other != target
        if source == 'Details':
            # Follow a different row than the main answer.
            row = next(item for item in app.data.summary if item[2] and item[0].device != target)
            app.data.summary = [row]
            target = row[0].device
            monkeypatch.setitem(panels.TABS, 'Overview', panels._details)
        devices = list(app.data.body['devices'])
        if source != 'Home':
            app.navigate('Body')
            render()
            app.sessions.edit_device = devices.index(other)
            app.sessions.edit_role = 0
        app.navigate('Overview' if source == 'Details' else source)
        press(render, 'Check placement' if source == 'Home' else 'Check tracker placement')
        render()
        assert not app.draw_failures and not opened and app.tab == 'Body'
        assert devices[app.sessions.edit_device] == target
        role = compare.role(app.data.body['devices'][target])
        assert app.sessions.edit_role == sorted(body_roles.ROLES).index(role) + 1
        assert app.focus_device == other


def test_placement_link_targets_device(app, demo):
    app.load(demo)
    device = app.data.cards['Tracking'].device
    index = list(app.data.body['devices']).index(device)
    page = demo.index.read_text(encoding='utf-8')
    assert f'href="body_roles.html#role-{index}">Check tracker placement</a>' in page
    placements = (demo.out / 'body_roles.html').read_text(encoding='utf-8').split('</table>')[0]
    row = placements.partition(f'id="role-{index}"')[2].partition('</tr>')[0]
    assert f'>{device}</td>' in row


def test_read_only_placement_follows_finding(app, demo, widgets):
    app.load(demo)
    with screen(app) as render:
        press(render, 'Check placement')
        widgets.clear()
        render()
        assert not app.draw_failures and app.tab == 'Body' and app.sessions is None
        first = next(label for label in widgets if label in app.data.body['devices'])
        assert first == app.data.cards['Tracking'].device


def test_first_open_and_zip_help(app, widgets, monkeypatch):
    import io
    import zipfile
    from walkthrough import replay
    from walkthrough.app import radio, safety

    app.events.put(('radio_background', ('radio', radio.RadioView.build([], []))))
    app.poll()
    started = []
    monkeypatch.setattr(app, 'start_demo', lambda: started.append(True))
    with screen(app, (1280, 720), 1.5) as render:
        render()
        assert 'Try the demo' in widgets and widgets['Try the demo'][3] < 635
        assert app.status == 'Ready' and 'No channel readings found' not in widgets
        press(render, 'Try the demo')
        assert started and not app.draw_failures
    monkeypatch.setattr(safety, 'record', lambda *args: None)
    with zipfile.ZipFile(io.BytesIO(), 'w') as archive:
        for name, expected in [('dance', 'This ZIP is missing the room map.'),
                               ('turn', 'This ZIP contains several recordings.')]:
            archive.writestr('recording/' + name + '.lhraw', b'example')
            with pytest.raises(replay.InputError) as caught:
                replay._intake_zip(archive, None, None)
            message = safety.failure('replay', caught.value)
            assert message.startswith(expected) and name not in message
            private = replay.InputError(str(caught.value) + r' D:\zqprivate')
            assert 'zqprivate' not in safety.failure('replay', private)


def test_outdated_placements(app, demo, widgets, monkeypatch):
    from pathlib import Path
    from walkthrough.app import sessions

    app.load(replace(demo, synthetic=False, source=Path('dance.lhraw')))
    app.data.body['inputs'] = {'recording': {'sha256': '1' * 64}}
    panel = sessions.Sessions(app.reports / 'library')
    panel.entries['1' * 64] = {'confirmed_roles': {'Tracker 11': 'left foot'}}
    sessions.handle(app, 'sessions_confirmed', panel)
    rebuilt = []
    monkeypatch.setattr(app, 'start_recording', lambda source, **expected: rebuilt.append((source, expected)))
    with screen(app, (1280, 720), 1.5) as render:
        for tab in ('Home', 'Body'):
            app.navigate(tab)
            widgets.clear()
            render()
            assert not app.draw_failures
            assert any('old placements' in s for s in widgets)
            assert not any('No duplicate placements' in s for s in widgets)
            assert widgets['Save and rebuild report'][3] < 635
            press(render, 'Save and rebuild report')
        assert rebuilt == [(app.result.source, dict(expected_recording='1' * 64, expected_room=None))] * 2
        assert any('also has this placement' in s for s in widgets)


@pytest.mark.parametrize('tab', ['Overview', 'Driver events', 'Laser timing', 'Body map', 'Tracker map',
                                 'Tracker health'])
def test_stale_placement_pages(app, demo, widgets, monkeypatch, tab):
    from pathlib import Path
    from walkthrough.app import sessions, tips

    app.load(replace(demo, synthetic=False, source=Path('dance.lhraw')))
    app.data.body['inputs'] = {'recording': {'sha256': '1' * 64}}
    app.sessions = sessions.Sessions(app.reports / 'library')
    app.sessions.entries['1' * 64] = {'confirmed_roles': {app.data.cards['Tracking'].device: 'left foot'}}
    monkeypatch.setattr(tips, 'header', lambda label: label.startswith('Details'))
    rebuilt = []
    monkeypatch.setattr(app, 'start_recording', lambda source, **kw: rebuilt.append(source))
    with screen(app, (1280, 720), 1.5) as render:
        if tab == 'Overview':
            press(render, '##Tracking')
        else:
            app.navigate(tab)
        widgets.clear()
        render()
        assert app.tab == tab and not app.draw_failures
        assert sessions.PLACEMENT_NOTICE in widgets
        assert not any('right foot' in label.lower() for label in widgets)
        press(render, 'Save and rebuild report')
        assert rebuilt == [app.result.source]


def test_room_warning_survives_updates(app, demo, widgets):
    from walkthrough import replay
    from walkthrough.app import radio

    app.load(replace(demo, room_note=replay.SAVED_ROOM_NOTE))
    app.status = app.result.room_note
    app.events.put(('radio_background', ('radio', radio.RadioView.build([], []))))
    app.poll()
    assert app.status == app.result.room_note
    app.status = 'Cancelled'
    with screen(app, (1280, 720), 1.5) as render:
        for tab in ('Home', 'Overview', 'Timeline', 'Body', 'Body map', 'Tracker map', 'Tracker health',
                    'Base stations', 'Base station details', '3D room', 'Reflections'):
            app.navigate(tab)
            widgets.clear()
            render()
            assert not app.draw_failures
            warning = next(s for s in widgets if 'These positions may be wrong.' in s)
            assert widgets[warning][2] <= 1280 and widgets[warning][3] <= 720


def test_clip_room_warning(app, demo, widgets):
    from walkthrough import replay

    app.load(replace(demo, room_note=replay.CLIP_ROOM_NOTE))
    with screen(app, (1280, 720), 1.5) as render:
        for tab in ('Home', 'Overview', 'Base stations'):
            app.navigate(tab)
            widgets.clear()
            render()
            assert not app.draw_failures
            assert any('saved separately' in s for s in widgets)
            assert not any('current room map' in s for s in widgets)


def test_shared_clip_room_warning(demo, tmp_path, monkeypatch):
    from walkthrough import replay
    from walkthrough.app import share

    # Check the rebuilt page in staging, before screenshots or publication.
    class Checked(Exception):
        pass

    write = share.cli._write_index

    def check(page, *args, **kwargs):
        write(page, *args, **kwargs)
        text = page.read_text(encoding='utf-8')
        assert replay.CLIP_ROOM_NOTE in text and replay.SAVED_ROOM_NOTE not in text
        raise Checked

    monkeypatch.setattr(share.cli, '_write_index', check)
    with pytest.raises(Checked):
        share.export(replace(demo, room_note=replay.CLIP_ROOM_NOTE), tmp_path, tmp_path)


def test_busy_and_empty_actions(app, widgets, monkeypatch):
    opened = []
    monkeypatch.setattr(app, 'pick_recording', lambda: opened.append(True))
    with screen(app) as render:
        widgets.clear()
        app.worker = object()
        render()
        assert any('Checking your recording' in s for s in widgets)
        assert '##Tracking' not in widgets and '##Open recording' not in widgets
        app.navigate('Timeline')
        render()
        assert 'Your results will appear here when the replay finishes.' in widgets
        app.worker = None
        app.navigate('Export/Share')
        widgets.clear()
        press(render, 'Open recording')
        assert opened and 'Save a shareable copy' not in widgets and not app.draw_failures


def test_history_recovery(app, widgets):
    from walkthrough import radio_history
    from walkthrough.app import radio

    app.navigate('Radio over time')
    radio.handle(app, 'radio_failed', radio_history.DAMAGED)
    with screen(app, (1280, 720), 1.5) as render:
        render()
        assert widgets['Open wireless details'][-1] < 1
        assert not any('Radio over time' in s or '--yes' in s or 'No wireless history yet' in s for s in widgets)
        assert any('left unchanged' in s and 'Clear history' in s for s in widgets)
        app.error, app.radio.error, app.status = False, None, 'Ready'
        render()
        assert any('No wireless history yet' in s for s in widgets) and not app.draw_failures


def test_current_and_saved_clip_counts(app, demo, widgets):
    app.load(demo)
    app.navigate('Timeline')
    with screen(app) as render:
        for roll, count in [((60, 60), 1), ((0, 0), 11)]:
            widgets.clear()
            app.clip_roll = roll
            render()
            assert not app.draw_failures and f'Problem clips ({count})' in widgets
            noun = 'clip' if count == 1 else 'clips'
            assert any(f'{count} {noun} with your current settings' in s for s in widgets)
            assert any('saved report contains 4 clips' in s for s in widgets)
            assert not any('4 clips to review' in s for s in widgets)
        assert len(app.data.activity['clips']) == 4


def test_disconnect_survives_clip_sliders(app, demo, widgets):
    from walkthrough import driver_log

    app.load(demo)
    section = dict(driver_log.breakdown([], [(0, 'Tracker 4', 'tracking'), (21, 'Tracker 4', 'disconnected')]),
                   recording_offset_s=0)
    activity = app.data.activity
    activity.update(clips=[], duration_s=30)
    tracking = app.data.cards['Tracking'] = verdicts.tracking(section, activity=activity)
    app.data.cards['Timeline'] = verdicts.timeline(activity, section, tracking)
    app.navigate('Timeline')
    with screen(app) as render:
        for roll in ((12., 10.), (15., 20.)):
            app.clip_roll = roll
            widgets.clear()
            render()
            assert not app.draw_failures
            assert any(tracking.headline in s and 'disconnected' in s for s in widgets)
            assert home.timeline_check(app).headline == tracking.headline
            assert not any('with your current settings' in s for s in widgets)


def test_home_wraps_disconnect_warning(app, demo, widgets):
    from walkthrough import driver_log, replay

    device = 'LHR-11223344'
    events = [(0, device, 'tracking'), (10, device, 'lost'), (18, device, 'disconnected')]
    section = dict(driver_log.breakdown([], events), recording_offset_s=0)
    card = verdicts.tracking(section, activity=dict(duration_s=30))
    assert 'Recovery time unknown' in card.warning and 'disconnected' in card.warning
    with screen(app, (1280, 720), 1.5) as render:
        for note in (None, replay.SAVED_ROOM_NOTE):
            app.load(replace(demo, room_note=note))
            app.data.cards['Tracking'] = card
            widgets.clear()
            render()
            assert not app.draw_failures
            x, y, right, bottom, _ = widgets[card.warning]
            assert 0 <= x < right <= 1280 and 0 <= y < bottom <= 720
            if note:
                room = next(rect for s, rect in widgets.items() if 'These positions may be wrong.' in s)
                assert bottom <= room[1] or room[3] <= y


def test_help_finds_display_labels(app, widgets, demo, monkeypatch):
    from walkthrough import glossary
    from walkthrough.app import tips

    app.navigate(home.HELP)
    with screen(app, (1280, 720), 1.5) as render:
        for label in ('Missing motion samples', 'Room coverage', 'JSONL'):
            widgets.clear()
            app.search = label
            render()
            assert glossary.terms(label) and glossary.terms(label)[0] in widgets
        app.load(demo)
        button = home._button
        monkeypatch.setattr(home, '_button', lambda name, *args: (button(name, *args)[0], name == 'Wireless'))
        hints = []
        monkeypatch.setattr(tips, 'tooltip', hints.append)
        render()
        assert any(app.data.cards['Wireless'].headline in hint for hint in hints)
        assert not app.draw_failures


def test_private_file_locations(app, widgets, monkeypatch):
    from walkthrough.app import sessions, panels

    panel = sessions.Sessions(app.reports)
    path = 'D:\\zqprivate\\' + 'practice\\' * 15 + 'dance.lhraw'
    panel.key, panel.labels = 'key', ['Practice']
    panel.entries['key'] = dict(devices=[], copies=[dict(source=path, map_source='adjacent', build='1')])
    panel.states['key'] = dict(copies=1, stale_sources=[], unverifiable_reports=[])
    monkeypatch.setitem(panels.TABS, 'Sessions', lambda _: panel.details())
    copied = []
    monkeypatch.setattr(imgui, 'set_clipboard_text', copied.append)
    tree_node = imgui.tree_node

    def expand(label):
        imgui.set_next_item_open(True)
        return tree_node(label)

    monkeypatch.setattr(imgui, 'tree_node', expand)
    app.navigate('Sessions')
    with screen(app, (1280, 720), 1.5) as render:
        render()
        assert not app.draw_failures and 'dance.lhraw' in widgets
        assert widgets['dance.lhraw'][2] < 1280
        assert widgets[path][2] < 1280 and widgets[path][3] - widgets[path][1] > 32
        press(render, 'Copy location')
        assert copied == [path]


def test_reflections_file_controls(app, widgets, monkeypatch):
    from pathlib import Path

    app.navigate('Reflections')
    monkeypatch.setattr(app, '_pick_file', lambda title, folder, filters, action: action(Path('room.json')))
    with screen(app) as render:
        press(render, 'Choose reflections file')
        assert app.reflections == Path('room.json')
        assert any('separate reflections report' in s for s in widgets)
        press(render, 'Remove selected file')
        assert app.reflections is None and not app.draw_failures


def test_clear_analyses_requires_confirmation(app, widgets, monkeypatch):
    cleared = []
    monkeypatch.setattr(app, 'clear_analyses', lambda: cleared.append(True))
    with screen(app) as render:
        render()
        assert any('private analysis' in s for s in widgets)
        app.navigate('Replay settings')
        press(render, 'Clear saved analyses')
        assert not cleared
        press(render, 'Keep analyses')
        assert not cleared
        press(render, 'Clear saved analyses')
        press(render, 'Clear saved analyses##confirm')
        assert cleared == [True] and not app.draw_failures


def test_anonymous_trim_guidance(app, demo, widgets):
    app.anonymize = True
    app.load(replace(demo, synthetic=False, anonymized=True))
    app.navigate('Timeline')
    with screen(app, (1280, 720), 1.5) as render:
        render()
        assert not app.draw_failures
        assert any('turn off Hide device IDs and locations in Replay settings' in s and 'original' in s for s in widgets)
        assert not any(s.startswith('Trim this clip') for s in widgets)


def test_demo_trim_guidance(app, demo, widgets):
    app.load(demo)
    app.navigate('Timeline')
    with screen(app) as render:
        render()
        assert not app.draw_failures
        assert any('Trimming is available with your own recording.' in s for s in widgets)
        assert not any('private mode' in s for s in widgets)
