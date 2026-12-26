"""Regression checks for recording reports, saved placements and repeat comparisons."""

import json

import pytest

from fixtures.make_synthetic import DEVICES
from test_cli import run_cli
from walkthrough import cli, verdicts


@pytest.fixture
def opened(run_cli, tmp_path, monkeypatch):
    pytest.importorskip('imgui_bundle')
    from walkthrough.app.main import App

    _, source, scratch = run_cli
    app = App(tmp_path / 'reports', scratch)
    monkeypatch.setattr(app, '_keep_tool_current', lambda: None)
    app.lhtool = source.with_name('fake_lhtool.py')
    app.load(cli.run_all(source, tmp_path / 'original', lhtool=app.lhtool, scratch_dir=scratch))
    assert app.data.cards['Tracking'].rating == verdicts.GOOD
    return app


def test_first_report_placement_link(run_cli, tmp_path):
    from pathlib import Path
    import re

    run, _, _ = run_cli
    out = tmp_path / 'healthy'
    assert run(out) == 0
    page = (out / 'index.html').read_text(encoding='utf-8')
    assert 'Good</span>' in page
    guide = (Path(__file__).resolve().parents[1] / 'docs/command-line.md').read_text(encoding='utf-8')
    step = next(line for line in guide.splitlines() if 'check-01\\index.html' in line)
    link, = re.findall(r'\*\*([^*]*placement)\*\*', step)
    assert f'href="body_roles.html">{link}</a>' in page


@pytest.mark.parametrize('page', ['Body map', 'Tracker map', 'Body', 'Wireless loss'])
def test_healthy_tracker_selection(opened, monkeypatch, page):
    from test_app_safety import frames
    from walkthrough.app import tips

    selected = []
    combo = tips.combo

    def capture(label, current, choices, *args, **kwargs):
        if label in ('Tracker', 'Device'):
            selected.append((choices[current], choices))
        return combo(label, current, choices, *args, **kwargs)

    monkeypatch.setattr(tips, 'combo', capture)
    opened.navigate(page)
    with frames(opened) as render:
        render()
        render()
    assert not opened.draw_failures
    assert selected
    for device, choices in selected:
        assert device in DEVICES and '' not in choices


@pytest.mark.parametrize('remaining, rating', [(5.1, verdicts.CHECK), (5, verdicts.GOOD), (1, verdicts.GOOD)])
def test_disconnect_before_shutdown(tmp_path, remaining, rating):
    from test_verify_changes import routine

    pytest.importorskip('imgui_bundle')
    from walkthrough.app.sessions import Sessions

    data = routine('take', 0)
    section = data[4]['replay']
    section['recording_offset_s'] = 2
    section['timeline'].append(dict(t=98 - remaining, device=DEVICES[0], kind='disconnected'))
    activity = dict(duration_s=100, clips=[], devices={DEVICES[0]: dict(bins=[dict(activity='light')])})
    cards = verdicts.checks(*data, activity, None, None)
    for key in ('Tracking', 'Timeline'):
        assert cards[key].rating == rating
        if rating == verdicts.CHECK:
            assert 'disconnect' in cards[key].headline.lower()
    panel = Sessions(tmp_path)
    panel._remember('take', data)
    assert panel.badges['take'][0] == rating
    assert section['losses'] == [] and activity['clips'] == []


def test_late_reconnect_is_not_shutdown(run_cli, tmp_path):
    from walkthrough import inventory

    run, source, _ = run_cli
    tool = tmp_path / 'reconnect.py'
    tool.write_text(source.with_name('fake_lhtool.py').read_text().replace(
        "'state': 'tracking'", "'state': 'disconnected' if index and 255 <= i < 270 else 'tracking'"))
    out = tmp_path / 'report'
    assert run(out, tool=tool) == 0
    reports = inventory.report_set(out)
    activity = json.loads((out / 'timeline.json').read_bytes())
    section = reports[4]['replay']
    assert [(e['t'], e['kind']) for e in section['timeline'] if e['device'] == DEVICES[1]] == [
        (0, 'tracking'), (25.5, 'disconnected'), (27, 'tracking')]
    cards = verdicts.checks(*reports, activity, None, None)
    assert cards['Tracking'].rating == cards['Timeline'].rating == verdicts.CHECK
    assert 'disconnected at 0:25' in cards['Tracking'].headline
    assert cards['Timeline'].headline == '1 clip to review. See 0:25.'  # the moment has a mark
    assert [(e['kind'], e['start_s'], e['duration_s']) for e in activity['clips'][0]['evidence']] == [
        ('disconnect', 25.55, 1.5)]  # recording time, half a tenth after the replay's clock
    assert cards['Tracking'].headline in (out / 'index.html').read_text(encoding='utf-8')

    # A second, terminal disconnect cannot excuse the earlier one.
    section['timeline'].append(dict(t=29, device=DEVICES[1], kind='disconnected'))
    assert verdicts.tracking(section, activity=activity).rating == verdicts.CHECK
    # Only the same device resuming tracking rules out shutdown.
    section['timeline'].pop()
    section['timeline'][-1]['device'] = DEVICES[0]
    assert verdicts.tracking(section, activity=activity).rating == verdicts.GOOD


def test_disconnect_preserves_measured_loss():
    from test_verify_changes import routine

    data = routine('take', 1)
    section = data[4]['replay']
    section['timeline'].append(dict(t=80, device=DEVICES[0], kind='disconnected'))
    card = verdicts.checks(*data, None, None, None)['Tracking']
    assert card.rating == verdicts.PROBLEM and '1 second' in card.headline
    assert 'disconnect' in card.warning.lower() and len(section['losses']) == 1


@pytest.mark.parametrize('loaded', [False, True])
def test_cancel_after_placement_write(opened, tmp_path, monkeypatch, loaded):
    from test_app_safety import wait
    from walkthrough import catalog
    from walkthrough.app import sessions, share

    app = opened
    app.sessions = sessions.Sessions(tmp_path / 'library')
    if loaded:
        catalog.add(app.sessions.folder, app.result.source, report_dir=app.result.out)
        app.sessions.refresh()
    status = catalog.status

    def cancel(*args, **kwargs):
        app.cancel.set()
        return status(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(catalog, 'status', cancel)
        sessions.save_open(app, (DEVICES[0], 'left foot'))
        wait(app)
    assert app.cancel.is_set()
    assert sessions.pending_placements(app)
    assert app.sessions._devices(app.sessions.links[0])[DEVICES[0]] == 'left foot'
    exported = []
    monkeypatch.setattr(share, 'export', lambda *args: exported.append(True))
    app._start_share(tmp_path)
    wait(app)
    assert not exported and 'placement' in app.status.lower()


@pytest.mark.parametrize('outcome', ['saved', 'failed', 'cancelled', 'unchanged'])
def test_rebuild_saves_editor_choice(opened, monkeypatch, outcome):
    from test_app_safety import frames, press, wait
    from walkthrough import catalog
    from walkthrough.app import sessions, tips

    app, device = opened, DEVICES[1]
    sessions.save_open(app, (device, 'left foot'))
    wait(app)
    original = app.result
    add = catalog.add

    def save(*args, **kwargs):
        if outcome == 'failed':
            raise OSError('Cannot write placement')
        result = add(*args, **kwargs)
        if outcome == 'cancelled':
            app.cancel.set()
        return result

    monkeypatch.setattr(catalog, 'add', save)
    app.navigate('Body')
    combo = tips.combo

    def choose(label, index, choices):
        if label == 'Tracker':
            return True, choices.index(DEVICES[0] if outcome == 'unchanged' else device)
        if label == 'Worn on' and outcome != 'unchanged':
            return True, choices.index('left knee')
        return combo(label, index, choices)

    with frames(app, (1280, 720), 1.5) as render:
        with monkeypatch.context() as patch:
            patch.setattr(tips, 'combo', choose)
            render()
        press(render, 'Save and rebuild report')
    wait(app)
    assert not app.draw_failures
    expected = 'left foot' if outcome in ('failed', 'unchanged') else 'left knee'
    if outcome in ('failed', 'cancelled'):
        assert app.result is original and sessions.pending_placements(app)
        assert app.error == (outcome == 'failed')
    else:
        assert not app.error and not sessions.pending_placements(app)
        assert app.data.body['devices'][device]['confirmed_role'] == expected
    key = catalog.input_hash(app.data.body, 'recording')
    assert catalog.read(app.sessions.folder)[key]['confirmed_roles'] == {device: expected}


@pytest.mark.parametrize('loaded', [False, True])
def test_current_placements_before_share_and_compare(opened, tmp_path, monkeypatch, loaded):
    from test_app_safety import wait
    from walkthrough import catalog
    from walkthrough.app import sessions, share

    app = opened
    panel = app.sessions = sessions.Sessions(tmp_path / 'library')
    if loaded:
        catalog.add(panel.folder, app.result.source, report_dir=app.result.out)
        panel.refresh()
    catalog.add(panel.folder, app.result.source, report_dir=app.result.out, confirmation=(DEVICES[0], 'left foot'))
    exported = []
    monkeypatch.setattr(share, 'export', lambda *args: exported.append(True))
    app._start_share(tmp_path)
    wait(app)
    assert not exported and 'placement' in app.status.lower()
    if loaded:
        assert panel.load_link(panel.links[0])[0]['devices'][DEVICES[0]]['confirmed_role'] == 'left foot'


def test_overlapping_clips(run_cli, tmp_path):
    from test_sessions import pack
    from test_verify_changes import assert_withheld, compare_feet, routine
    from walkthrough import extract, inventory, recording, replay, trim

    _, source, scratch = run_cli
    with source.open('ab') as stream:
        for t in range(131, 201):
            recording.write_report_record(stream, float(t), 1, True, b'\x01')
    parent = replay.intake(source)
    digest = extract.sha256(source)

    def measurements(name, path):
        out = tmp_path / name
        cli.run_all(path, out, lhtool=source.with_name('fake_lhtool.py'), scratch_dir=scratch)
        # Keep all comparison measurements controlled. Use the real clip's private input metadata.
        result = routine(name, 1)
        result[0]['inputs'] = inventory.report_set(out)[0]['inputs']
        return result

    def clip(name, start, end):
        path = tmp_path / f'{name}.zip'
        trim.package(parent, path, start, end, digest)
        return measurements(name, path)

    full = routine(digest, 3)
    archive = pack(tmp_path, source, parent.room.read_bytes())
    packed = measurements('packed', archive)
    legacy = tmp_path / 'legacy.zip'
    trim.package(replay.intake(archive, scratch=scratch), legacy, 0, 50, extract.sha256(archive))
    assert_withheld(compare_feet(packed, measurements('legacy', legacy)))
    first, second, adjacent = clip('first', 0, 50), clip('second', 0, 70), clip('last', 50, 100)
    nested = tmp_path / 'nested.zip'
    trim.trim(tmp_path / 'last.zip', nested, start=1, end=15, no_validate=True, scratch_dir=scratch)
    inner = measurements('inner', nested)
    assert compare_feet(first, inner)['summary']['checks']
    assert compare_feet(first, adjacent)['summary']['checks']
    for a, b in ((full, first), (first, second), (second, first), (first, full), (inner, full), (inner, second)):
        result = compare_feet(a, b)
        assert_withheld(result)
        assert any('clip' in line.lower() for line in result['summary']['caveats'])
        assert digest not in json.dumps(result)


@pytest.mark.parametrize('case', ['old zip', 'recompressed', 'loose cut', 'old report', 'unknown source'])
def test_clip_origins(run_cli, tmp_path, case):
    import gzip
    import zipfile
    from test_sessions import pack
    from test_verify_changes import assert_withheld, compare_feet, routine
    from walkthrough import extract, inventory, recording, trim

    run, source, scratch = run_cli
    with source.open('ab') as stream:
        for t in range(131, 141):
            recording.write_report_record(stream, float(t), 1, True, b'\x01')
    archive = pack(tmp_path, source, source.with_name('roommap.json').read_bytes())
    cut = tmp_path / 'cut.zip'
    trim.trim(archive, cut, start=0, end=34, no_validate=True, scratch_dir=scratch)

    def measurements(label, path):
        out = tmp_path / label
        assert run(out, source=path) == 0
        sample = routine(label, 1)
        sample[0]['inputs'] = inventory.report_set(out)[0]['inputs']
        return sample

    b = measurements('new', cut)
    if case in ('recompressed', 'loose cut'):
        compressed = source.with_suffix('.lhraw.gz')
        compressed.write_bytes(gzip.compress(source.read_bytes(), mtime=0))
        if case == 'loose cut':
            loose = tmp_path / 'loose.zip'
            trim.trim(compressed, loose, start=0, end=39, no_validate=True, scratch_dir=scratch)
            a = measurements('loose', loose)
        else:
            a = measurements('compressed', compressed)
    else:
        old = tmp_path / 'old.zip'
        longer = tmp_path / 'longer.zip'
        trim.trim(archive, longer, start=0, end=39, no_validate=True, scratch_dir=scratch)
        with zipfile.ZipFile(longer) as z, zipfile.ZipFile(old, 'x') as writer:
            for name in ('recording/clip.lhraw', 'config/roommap.json'):
                writer.writestr(name, z.read(name))
            # Older clips recorded just the immediate archive hash.
            origin = extract.sha256(archive) if case != 'unknown source' else 'a' * 64
            writer.writestr('info.txt', f'recording: clip.lhraw\nPrivate recording.\n'
                                       f'trimmed from {origin} at 0.000000 to 39.000000 s.\n')
        a = measurements('old', old)
        if case == 'old report':
            # Older private reports stored the member name but no clip or archive fields.
            a[0]['inputs'] = dict(recording=a[0]['inputs']['recording'])
            b = routine('full', 2)
    for result in (compare_feet(a, b), compare_feet(b, a)):
        assert_withheld(result)
        reason = ' '.join(result['summary']['caveats']).lower()
        assert 'clip' in reason and ('cannot' if case in ('old report', 'unknown source') else 'overlap') in reason


def test_full_recordings_need_no_clip_origin():
    from test_verify_changes import compare_feet, routine

    a, b = routine('one', 3), routine('two', 1)
    for sample in (a, b):
        sample[0]['inputs']['recording']['file'] = 'practice-clip.lhraw'
    assert compare_feet(a, b)['summary']['checks']


@pytest.mark.parametrize('route', ['drop', 'override', 'trim'])
def test_saved_room_warning(run_cli, tmp_path, monkeypatch, route):
    from walkthrough import extract, inventory, replay, trim

    _, source, scratch = run_cli
    room = source.with_name('roommap.json')
    monkeypatch.setattr(replay, '_real_room', lambda: room.parent)
    loose = tmp_path / 'take.lhraw'
    loose.write_bytes(source.read_bytes())
    options = dict(lhtool=source.with_name('fake_lhtool.py'), scratch_dir=scratch)
    original = cli.run_all(loose, tmp_path / 'auto', **options)
    assert original.room_note
    if route == 'trim':
        path = tmp_path / 'clip.zip'
        trim.package(replay.intake(loose), path, 0, 20, extract.sha256(loose))
        assert replay.intake(path, scratch=scratch).room_note
        return
    selection = replay.pair_dropped([room, loose]) if route == 'drop' else loose
    stages = []
    result = cli.run_all(selection, tmp_path / route, room=room if route == 'override' else None,
                         on_progress=lambda label, _: stages.append(label), **options)
    assert 'Using saved analysis' in stages
    assert result.room_note and result.room_note in result.index.read_text(encoding='utf-8')
    assert inventory.report_set(result.out)[0]['inputs']['current_room']


def test_clip_room_note_in_comparison():
    from test_verify_changes import routine
    from walkthrough import compare, replay

    a, b = routine('one', 1), routine('two', 1)
    a[0]['inputs'].update(current_room=True, clip=dict(sha256='1' * 64, start_s=0, end_s=100))
    notes = compare.analyze(a, b, roles=['right foot'])['room_notes']
    assert replay.CLIP_ROOM_NOTE in notes
    assert not any('Current saved room' in line for line in notes)


def test_room_ratings_require_matching_map():
    from test_verify_changes import routine

    layer = dict(aligned=True, complete=True, hits=[], surfaces=[])
    data = routine('take', 0)
    data[0]['inputs']['current_room'] = True
    for paired in (False, True):
        cards = verdicts.checks(*data, None, None, layer, paired=paired)
        for key in ('Room coverage', 'Reflections'):
            assert cards[key].rating == verdicts.UNKNOWN and 'may not match' in cards[key].headline


@pytest.mark.parametrize('no_cache', [True, False])
def test_replay_checks_copied_map(run_cli, tmp_path, monkeypatch, no_cache):
    from walkthrough import replay

    _, source, scratch = run_cli
    run = replay.run

    def swap(inputs, *args, **kwargs):
        original = inputs.room.read_bytes()
        inputs.room.write_bytes(original + b' ')
        try:
            return run(inputs, *args, **kwargs)
        finally:
            inputs.room.write_bytes(original)

    monkeypatch.setattr(replay, 'run', swap)
    out = tmp_path / 'report'
    with pytest.raises(replay.InputError, match=r'changed.*[Oo]pen .*again'):
        cli.run_all(source, out, lhtool=source.with_name('fake_lhtool.py'), scratch_dir=scratch, no_cache=no_cache)
    assert not out.exists()


def test_recording_changes_while_building_cache(run_cli, tmp_path, monkeypatch):
    from walkthrough import extract, replay

    _, source, scratch = run_cli
    build = extract.build

    def swap(*args):
        original = source.read_bytes()
        source.write_bytes(original.replace(b'controller', b'Controller'))
        try:
            return build(*args)
        finally:
            source.write_bytes(original)

    monkeypatch.setattr(extract, 'build', swap)
    with pytest.raises(replay.InputError, match='changed'):
        cli.run_all(source, tmp_path / 'report', lhtool=source.with_name('fake_lhtool.py'), scratch_dir=scratch)
    assert not (tmp_path / 'report').exists()


@pytest.mark.parametrize('mode', ['fresh', 'saved', 'retained'])
@pytest.mark.parametrize('change', ['recording', 'room', 'archive'])
def test_changed_input_stops_publication(run_cli, tmp_path, mode, change):
    from test_sessions import pack
    from walkthrough import replay

    _, source, scratch = run_cli
    options = dict(scratch_dir=scratch, lhtool=source.with_name('fake_lhtool.py'))
    if change == 'archive':
        source = pack(tmp_path, source, source.with_name('roommap.json').read_bytes())
    if mode == 'saved':
        cli.run_all(source, tmp_path / 'initial', **options)

    def replace_input(label, fraction):
        if label == 'Writing reports':
            path = source.with_name('roommap.json') if change == 'room' else source
            path.write_bytes(path.read_bytes() + b' ')

    out = tmp_path / 'report'
    with pytest.raises(replay.InputError, match=r'changed.*[Oo]pen .*again'):
        cli.run_all(source, out, no_cache=mode == 'fresh', keep_scratch=mode == 'retained',
                    on_progress=replace_input, **options)
    assert not out.exists()


@pytest.mark.parametrize('use_saved', [True, False])
@pytest.mark.parametrize('change', ['recording', 'room'])
def test_rebuild_requires_original_inputs(opened, monkeypatch, change, use_saved):
    from test_app_safety import wait
    from walkthrough.app import sessions

    app = opened
    app.use_saved = use_saved
    sessions.save_open(app, (DEVICES[0], 'left foot'))
    wait(app)
    assert sessions.pending_placements(app)
    source = app.result.source
    path = source if change == 'recording' else source.with_name('roommap.json')
    path.write_bytes(path.read_bytes().replace(b'controller', b'Controller') if change == 'recording'
                     else path.read_bytes() + b' ')
    monkeypatch.setattr(sessions.tips, 'colored', lambda *args: None)
    monkeypatch.setattr(sessions.tips, 'button', lambda label: True)
    # No window is open here, so skip the drawing calls around the button.
    for name in ('begin_disabled', 'end_disabled'):
        monkeypatch.setattr(sessions.imgui, name, lambda *args: None)
    sessions.rebuild_placements(app)
    wait(app)
    assert app.error and 'changed' in app.status and 'open' in app.status.lower() and 'again' in app.status


@pytest.mark.parametrize('evidence', ['replay', 'planes', 'groups'])
def test_extra_station_makes_room_uncertain(evidence):
    from test_verify_changes import assert_withheld, compare_feet, routine

    a, b = routine('first', 3), routine('second', 1)
    station = 'LHB-1A2B3C4D'
    if evidence == 'replay':
        b[4]['replay']['rejections']['bases'][station] = 1
    elif evidence == 'groups':
        b[4]['replay']['rejections']['groups'].append(dict(device=DEVICES[0], base=station, count=1))
    else:
        b[3]['pairs'].append(dict(b[3]['pairs'][0], base=station))
    for left, right in ((a, b), (b, a)):
        result = compare_feet(left, right)
        assert result['room']['status'] == 'unknown'
        assert 'extra base station' in ' '.join(result['room']['unknown'])
        assert_withheld(result)
        assert station not in json.dumps(result)


@pytest.mark.parametrize('reverse', [False, True])
@pytest.mark.parametrize('route', ['legacy', 'merge', 'append'])
def test_conflicting_channel_history(tmp_path, route, reverse):
    from datetime import datetime, timedelta
    from walkthrough import radio_history as radio

    path = tmp_path / 'history.jsonl'
    rows = []
    for index in range(20):
        when = datetime(2020, 1, 1, 10) + timedelta(seconds=30 * index)
        for shift in ((5, 0) if reverse else (0, 5)):
            loss = {str(f): 1 if 5 + shift <= i < 10 + shift else 30 for i, f in enumerate(radio.FREQUENCIES)}
            rows.append(dict(type='channels', time=when, dongle='OHDG-DEADBEEF', home=31, mask=65535, loss=loss))
    if route == 'legacy':
        radio._replace_history(path, rows, radio._bounded(rows)[0])
    elif route == 'merge':
        radio.merge_history(rows[::2], history=path)
        radio.merge_history(rows, history=path)
    else:
        radio.merge_history(rows[::2], history=path)
        radio.merge_history(rows[-2:], history=path)
    loaded, _ = radio.view_events(path)
    with pytest.raises(radio.NoSplit, match='disagree'):
        radio.suggest_split(loaded, {})
    assert len(loaded) == (21 if route == 'append' else 40)
    assert radio.read_sources([path, path]) == loaded


@pytest.mark.parametrize('damage', [True, False])
def test_linked_report_stamp(run_cli, tmp_path, damage):
    from walkthrough import catalog, inventory

    run, source, _ = run_cli
    out = tmp_path / 'report'
    assert run(out) == 0
    key, entry, _ = catalog.add(tmp_path / 'library', source, report_dir=out)
    item = entry['copies'][0]
    assert catalog.linked_report(key, item)
    if damage:
        path = out / 'loss_map.json'
        original = path.read_bytes()
        damaged = original.replace(b'"received":0', b'"received":1', 1)
        assert damaged != original
        path.write_bytes(damaged)
        assert catalog.linked_report(key, item) is None
    else:
        for name in inventory.DATA:
            path = out / name
            data = json.loads(path.read_bytes())
            data.pop('walkthrough_sha256')
            path.write_text(json.dumps(data))
        assert catalog.linked_report(key, item)
