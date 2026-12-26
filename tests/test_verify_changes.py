"""Controlled repeats, private role decisions and the player-facing recording library."""

from copy import deepcopy
from html import unescape
import json
from types import SimpleNamespace

import pytest

from fixtures.make_synthetic import DEVICES, STATION
from test_cli import run_cli
from test_sessions import synthetic
from walkthrough import body_roles, catalog, cli, compare, driver_log, inventory, replay, verdicts


def routine(take, count):
    device = DEVICES[0]
    data = synthetic(device, take)
    data[0]['devices'][device]['confirmed_role'] = 'right foot'
    data[0]['recording'] = 'private-routine'
    states = [(0, device, 'tracking')]
    for i in range(count):
        states.extend([(10*i + 2, device, 'lost'), (10*i + 3, device, 'tracking')])
    data[4]['replay'] = dict(driver_log.breakdown([], states), recording_offset_s=0)
    return data


def compare_feet(before, after):
    return compare.analyze(before, after, roles=['right foot'])


def assert_withheld(result):
    assert not result['summary']['checks']
    assert result['summary']['caveats'] and result['verdict'] == 'inconclusive'
    html = compare.render(result)
    assert 'Not comparable yet' in html and ', better' not in html and ', worse' not in html


@pytest.mark.parametrize('second', ['left knee', 'right foot', 'foot', None])
def test_other_tracker_placement_blocks_verdict(second):
    a, b = routine('one', 6), routine('two', 1)
    for side, position in ((a, 'left foot'), (b, second)):
        side[0]['devices'][DEVICES[1]] = dict(guess='unknown', confirmed_role=position)
    device = DEVICES[0]
    result = compare.analyze(a, b, mappings=[f'A:{device}=B:{device}'])
    assert_withheld(result)
    assert 'placement' in ' '.join(result['summary']['caveats']).lower()


@pytest.mark.parametrize('position', ['foot', 'unknown', 'right foot', 'left foot'])
def test_unchanged_placements_still_need_unique_sides(position):
    a, b = routine('one', 6), routine('two', 1)
    for side in (a, b):
        side[0]['devices'][DEVICES[1]] = dict(guess=position)
    device = DEVICES[0]
    result = compare.analyze(a, b, mappings=[f'A:{device}=B:{device}'])
    if position == 'left foot':
        assert result['verdict'] == 'descriptive' and result['summary']['checks'][0]['change'] == 'better'
    else:
        assert_withheld(result)


@pytest.mark.parametrize('remaining', [139, None])
def test_dark_tracker_losing_measurements_is_not_better(remaining):
    a, b = routine('one', 6), routine('two', 1)
    for side in (a, b):
        side[0]['devices'][DEVICES[1]] = dict(guess='left foot')
        rows = side[2]['bases'][STATION]['devices']
        rows[0]['adjusted_seen'] = 0
        rows.append(dict(device=DEVICES[1], adjusted_seen=0, adjusted_expected=300))
    if remaining is None:
        rows.pop()
    else:
        rows[-1]['adjusted_expected'] = remaining
    result = compare_feet(a, b)
    coverage = result['summary']['checks'][-2]
    assert coverage['change'] == 'not comparable'
    assert 'Room coverage: not comparable' in compare.render(result)


def test_coverage_needs_every_station_but_keeps_measured_changes():
    a, b = routine('one', 6), routine('two', 1)
    for side in (a, b):
        bases = side[2]['bases']
        bases['LHB-11223344'] = dict(deepcopy(bases[STATION]), channel=2, base_xyz_m=[2, 0, 0])
    a[2]['bases'][STATION]['devices'][0]['adjusted_seen'] = 0
    assert compare_feet(a, b)['summary']['checks'][-2]['change'] == 'better'
    rows = bases['LHB-11223344']['devices']
    rows.append(dict(rows[0]))
    assert compare_feet(a, b)['summary']['checks'][-2]['change'] == 'not comparable'


@pytest.mark.parametrize('seconds, disconnect', [(60, True), (60, False), (110, True)])
def test_early_disconnect_and_shorter_exposure(seconds, disconnect):
    a, b = routine('one', 3), routine('two', 2)
    for side, tracked in ((a, 115), (b, seconds)):
        side[1]['duration_s'] = 120
        side[0]['devices'][DEVICES[0]]['evidence']['pose_s'] = tracked
    if disconnect:
        b[4]['replay']['timeline'].append(dict(device=DEVICES[0], t=seconds, kind='disconnected'))
    result = compare_feet(a, b)
    rates = result['pairs'][0]['metrics']['losses_per_pose_minute']
    if seconds == 60:
        assert round(rates['a'], 2) == 1.57 and rates['b'] == 2
    assert_withheld(result)


def test_switching_off_at_the_end_is_normal():
    a, b = routine('one', 3), routine('two', 2)
    for side in (a, b):
        side[1]['duration_s'] = 120
        side[0]['devices'][DEVICES[0]]['evidence']['pose_s'] = 115
    plain = compare_feet(a, b)['summary']
    b[4]['replay']['timeline'].append(dict(device=DEVICES[0], t=118, kind='disconnected'))
    assert compare_feet(a, b)['summary'] == plain and plain['checks']


def test_devices_may_start_disconnected():
    a, b = routine('one', 3), routine('two', 2)
    plain = compare_feet(a, b)['summary']
    for side in (a, b):
        side[4]['replay']['timeline'].insert(0, dict(device=DEVICES[0], t=0, kind='disconnected'))
    assert compare_feet(a, b)['summary'] == plain and plain['checks']


def test_equal_length_repeats_compare_rates_only():
    a, b = routine('one', 12), routine('two', 11)
    for side, tracked in ((a, 110), (b, 100)):
        side[1]['duration_s'] = 125
        side[0]['devices'][DEVICES[0]]['evidence']['pose_s'] = tracked
    checks = compare_feet(a, b)['summary']['checks']
    assert [item['change'] for item in checks[:2]] == ['worse', 'worse']
    assert all('per tracked minute' in item['headline'] for item in checks[:2])
    assert not any(item['change'] == 'better' for item in checks)


def test_same_displayed_recovery_rate_has_no_direction():
    a, b = routine('one', 1), routine('two', 1)
    for side, end in ((a, 5.000001), (b, 5)):
        states = [(0, DEVICES[0], 'tracking'), (2, DEVICES[0], 'lost'), (end, DEVICES[0], 'tracking')]
        side[4]['replay'] = dict(driver_log.breakdown([], states), recording_offset_s=0)
    recovery = compare_feet(a, b)['summary']['checks'][1]
    assert recovery['change'] == 'same' and '2 s -> 2 s, same' in recovery['headline']


@pytest.mark.parametrize('replace', [True, False])
def test_partial_station_identity_blocks_verdict(replace):
    a, b = routine('one', 6), routine('two', 1)
    for side in (a, b):
        bases = side[2]['bases']
        bases['LHB-11223344'] = dict(deepcopy(bases[STATION]), channel=2, base_xyz_m=[2, 0, 0])
        bases['LHB-00000000'] = dict(deepcopy(bases[STATION]), channel=3, base_xyz_m=[3, 0, 0])
    if replace:
        bases['LHB-ABCDEF01'] = bases.pop(STATION)
        bases['LHB-DEADBEEF'] = bases.pop('LHB-11223344')
        b[3]['pairs'][0]['base'] = 'LHB-ABCDEF01'
    result = compare_feet(a, b)
    assert result['room']['status'] == ('differs' if replace else 'unknown')
    assert ('IDs' in result['room']['differences']) == replace
    if not replace:
        assert [row['side'] for row in result['pairs'][0]['bases']].count('both') == 2
    assert_withheld(result)


@pytest.mark.parametrize('evidence', ['event', 'channel', 'rooms'])
def test_replay_station_evidence(run_cli, tmp_path, evidence):
    from walkthrough import video_tracking

    run, source, _ = run_cli
    tool = source.with_name('fake_lhtool.py')
    extra = 'LHB-1A2B3C4D'
    if evidence == 'rooms':
        path = source.with_name('roommap.json')
        model = json.loads(path.read_bytes())
        newer = dict(deepcopy(model['rooms'][0]), id=2, updated=2)
        newer['bases'][0]['pose']['position'][0] = 2
        model['rooms'].append(newer)
        path.write_text(json.dumps(model))
    else:
        row = (dict(t=110, serial=DEVICES[0], event=f'REACQUIRED base {extra}')
               if evidence == 'event' else dict(base=extra, channel=2))
        with tool.open('a') as f:
            f.write(f'print(json.dumps({row!r}))\n')
    out = tmp_path / 'report'
    assert run(out) == 0
    actual = inventory.report_set(out)
    a, b = routine('one', 3), routine('two', 1)
    b[0]['inputs'] = actual[0]['inputs']
    b[2].update(actual[2])
    b[4].update(actual[4])
    a[2]['bases'][STATION]['base_xyz_m'] = b[2]['bases'][STATION]['base_xyz_m']
    if evidence == 'rooms':
        stations, _ = video_tracking.stations(model, [json.dumps(dict(base=STATION, channel=1)).encode()])
        assert stations[0]['position'] == b[2]['bases'][STATION]['base_xyz_m']
        # Room maps keep older layouts. The same ones in both recordings are no reason to withhold a verdict.
        a[0]['inputs'] = deepcopy(b[0]['inputs'])
        assert a[0]['inputs']['room']['ambiguous']
        assert compare_feet(a, b)['room']['status'] == 'same'
        a[0]['inputs']['room']['ambiguous'] = None
    result = compare_feet(a, b)
    assert result['room']['status'] == 'unknown'
    if evidence != 'rooms':
        assert 'extra base station' in ' '.join(result['room']['unknown'])
    assert extra not in json.dumps(result)
    assert_withheld(result)


def test_missing_station_label_alone_does_not_prove_replacement():
    a, b = routine('one', 6), routine('two', 1)
    bases = b[2]['bases']
    bases['LHB-00000000'] = bases.pop(STATION)
    b[3]['pairs'][0]['base'] = 'LHB-00000000'
    result = compare_feet(a, b)
    assert result['room']['status'] == 'unknown' and not result['room']['differences']
    assert_withheld(result)


def receiver(rate, starts=(0, 30, 60)):
    return dict(window_s=30, mean_loss_pct=rate,
                windows=[dict(start_s=t, end_s=t+30, loss_pct=rate, pose_s=30) for t in starts])


@pytest.mark.parametrize('starts', [(-29,), (0,), (0, 30, 75), (0, 0, 0), ()])
def test_receiver_windows_must_be_comparable(starts):
    a, b = routine('one', 6), routine('two', 1)
    a[1]['devices'][DEVICES[0]]['radio_exchange'] = receiver(3)
    b[1]['devices'][DEVICES[0]]['radio_exchange'] = receiver(0, starts)
    check = compare_feet(a, b)['summary']['checks'][3]
    assert check['change'] == 'not comparable'


@pytest.mark.parametrize('change', ['partial', 'shifted', 'invalid', 'untracked', 'average only'])
def test_receiver_evidence_is_checked_on_both_sides(change):
    a, b = routine('one', 6), routine('two', 1)
    a[1]['devices'][DEVICES[0]]['radio_exchange'] = receiver(3, (0, 30))
    b[1]['devices'][DEVICES[0]]['radio_exchange'] = radio = receiver(3, (0, 30))
    if change == 'partial':
        radio['windows'].insert(0, receiver(0, (-29,))['windows'][0])
        radio['mean_loss_pct'] = 2
    elif change == 'shifted':
        radio.update(receiver(0, (30, 60)))
    elif change == 'invalid':
        radio['windows'][0]['loss_pct'] = False
    elif change == 'untracked':
        radio['windows'][1]['pose_s'] = 0
    else:
        radio.pop('windows')
    for pair in ((a, b), (b, a)):
        check = compare_feet(*pair)['summary']['checks'][3]
        assert check['change'] == ('same' if change == 'partial' else 'not comparable')


def test_unmeasured_motion_is_not_zero_loss():
    a, b = routine('one', 6), routine('two', 1)
    b[1]['devices'][DEVICES[0]].update(motion_measured=False, missing=0, missing_pct=0)
    result = compare_feet(a, b)
    assert result['summary']['checks'][2]['change'] == 'not comparable'
    assert result['pairs'][0]['metrics']['missing_pct']['b'] is None


def test_pending_placement_blocks_share_until_rebuilt(run_cli, tmp_path, monkeypatch):
    pytest.importorskip('imgui_bundle')
    from test_app_safety import frames, press, wait
    from walkthrough.app import sessions, share
    from walkthrough.app.main import App

    _, source, scratch = run_cli
    app = App(tmp_path / 'reports', scratch)
    app.lhtool = source.with_name('fake_lhtool.py')
    app.start_recording(source)
    wait(app)
    old = app.result
    sessions.save_open(app, (DEVICES[0], 'right foot'))
    wait(app)
    assert app.sessions._devices(app.sessions.links[0])[DEVICES[0]] == 'right foot'
    exported = []

    def capture(result, parent, *args):
        exported.append(result)
        return SimpleNamespace(out=parent, note='', png_count=0)

    monkeypatch.setattr(share, 'export', capture)
    app._start_share(tmp_path)
    wait(app)
    assert not exported and app.result is old and 'placement' in app.status.lower()
    app.navigate('Export/Share')
    with frames(app) as render:
        press(render, 'Save and rebuild report')
        wait(app)
    assert app.result is not old and not app.draw_failures
    assert app.data.body['devices'][DEVICES[0]]['confirmed_role'] == 'right foot'
    app._start_share(tmp_path)
    wait(app)
    assert exported == [app.result]
    catalog.add(app.sessions.folder, source, report_dir=app.result.out, confirmation=(DEVICES[0], 'left foot'))
    app._start_share(tmp_path)
    wait(app)
    assert exported == [app.result] and app.error and 'Refresh' in app.status


def test_did_my_change_help(tmp_path):
    before, after = routine('one', 6), routine('two', 1)
    for side, rate in [(before, .3), (after, 2)]:
        side[1]['devices'][DEVICES[0]]['radio_exchange'] = receiver(rate)
    result = compare_feet(before, after)
    checks = result['summary']['checks']
    assert not result['summary']['caveats']
    assert checks[0] == dict(change='better', headline='Right foot interruptions per tracked minute: 4 -> 0.667, better')
    assert [row['change'] for row in checks[1:4]] == ['better', 'same', 'worse']
    assert compare_feet(after, before)['summary']['checks'][0]['change'] == 'worse'
    out = tmp_path / 'comparison'
    compare.write(result, out)
    html = unescape((out / 'compare.html').read_text(encoding='utf-8'))
    assert html.index(checks[0]['headline']) < html.index('<table')
    for text in (html, (out / 'compare.json').read_text(encoding='utf-8')):
        assert all(token not in text for token in (*DEVICES, 'private-routine', str(tmp_path)))


@pytest.mark.parametrize('case, hint', [
    ('short', 'tracking time'), ('length', 'different lengths'), ('room', 'room map changed'),
    ('no map', 'verify the room'), ('extra tracker', 'trackers differ'), ('copy', 'two copies'),
    ('missing', 'incomplete'), ('alias', 'private originals'), ('bad times', 'incomplete'),
    ('missing exposure', 'tracking time'), ('impossible exposure', 'exceeds'),
])
def test_unfair_repeat_has_guidance_instead_of_a_verdict(case, hint):
    a, b = routine('one', 6), routine('two', 1)
    if case == 'short':
        b[0]['devices'][DEVICES[0]]['evidence']['pose_s'] = 59
    elif case == 'missing exposure':
        b[0]['devices'][DEVICES[0]].pop('evidence')
    elif case == 'impossible exposure':
        for side in (a, b):
            side[0]['devices'][DEVICES[0]]['evidence']['pose_s'] = 110
    elif case == 'length':
        b[1]['duration_s'] = 160
    elif case == 'room':
        next(iter(b[2]['bases'].values()))['channel'] = 2
    elif case == 'no map':
        b[2]['bases'] = {}
    elif case == 'extra tracker':
        b[0]['devices'][DEVICES[1]] = dict(guess='hand')
    elif case == 'copy':
        b = a
    elif case == 'missing':
        b[4]['replay'] = None
    elif case == 'alias':
        b[0]['anonymized'] = True
    elif case == 'bad times':
        b[4]['replay']['losses'].clear()
    result = compare_feet(a, b)
    assert_withheld(result)
    assert hint in ' '.join(result['summary']['caveats']).lower()


@pytest.mark.parametrize('away,said', [(.12, False), (1.5, True), (None, True)])
def test_only_a_device_that_stayed_away_stops_the_comparison(away, said):
    """A replay has pauses of a tenth of a second of its own."""
    a, b = routine('one', 6), routine('two', 1)
    states = [(0, DEVICES[0], 'tracking'), (2, DEVICES[0], 'lost'), (3, DEVICES[0], 'tracking'), (30, DEVICES[0], 'disconnected')]
    states += [] if away is None else [(30 + away, DEVICES[0], 'tracking')]
    b[4]['replay'] = dict(driver_log.breakdown([], states), recording_offset_s=0)
    told = [line for line in compare_feet(a, b)['summary']['caveats'] if line.startswith('A device disconnected.')]
    assert bool(told) == said


def test_unavailable_measurements_are_not_success():
    a, b = routine('one', 1), routine('two', 1)
    b[4]['replay'] = dict(driver_log.breakdown([], [(0, DEVICES[0], 'tracking'), (10, DEVICES[0], 'lost')]),
                          recording_offset_s=0)
    checks = compare_feet(a, b)['summary']['checks']
    assert [row['change'] for row in checks[:4]] == ['same', 'not comparable', 'same', 'not comparable']


def test_private_correction_is_recording_specific_and_survives_saved_analysis(run_cli, tmp_path):
    run, source, _ = run_cli
    old, library = tmp_path / 'first', tmp_path / 'library'
    assert run(old) == 0
    key, _, _ = catalog.add(library, source, report_dir=old)
    assert 'confirmed_roles' not in catalog.read(library)[key]
    original = (old / 'body_roles.json').read_bytes()
    for role in ('left foot', 'right foot'):
        catalog.add(library, source, report_dir=old, confirmation=(DEVICES[0], role))
        assert catalog.read(library)[key]['confirmed_roles'] == {DEVICES[0]: role}
    with pytest.raises(replay.InputError):
        catalog.add(library, source, report_dir=old, confirmation=(DEVICES[0], 'private-label'))
    with pytest.raises(replay.InputError):
        catalog.add(library, source, report_dir=old, confirmation=('other device', 'head'))
    entries = catalog.read(library)
    body = synthetic(DEVICES[0], 'different')[0]
    catalog.apply_roles(body, entries)
    assert not body['devices'][DEVICES[0]].get('confirmed_role')
    assert all(d not in catalog.summary(entries) for d in DEVICES)
    for anonymous in (False, True):
        out = tmp_path / ('shared' if anonymous else 'second')
        flags = ['--anonymize'] if anonymous else []
        assert run(out, '--catalog', str(library), *flags) == 0
        body = inventory.report_set(out)[0]
        assert 'right foot' in [row['confirmed_role'] for row in body['devices'].values()]
        assert 'Confirmed right foot' in (out / 'body_roles.html').read_text(encoding='utf-8')
        roles = json.loads((out / 'role_map.json').read_bytes())
        assert 'right foot' in roles['roles']['feet']['devices'].values()
        if anonymous:
            for path in out.iterdir():
                text = path.read_text(encoding='utf-8')
                assert all(token not in text for token in (*DEVICES, key, str(tmp_path), 'confirmed_roles'))
    assert (old / 'body_roles.json').read_bytes() == original
    assert cli.main(['compare', str(old), str(old), '--catalog', str(library), '--confirm-role', 'right foot',
                     '--out', str(tmp_path / 'check')]) == 0


def test_private_correction_with_fresh_analysis(run_cli, tmp_path):
    run, source, scratch = run_cli
    old, library = tmp_path / 'first', tmp_path / 'library'
    assert run(old) == 0
    catalog.add(library, source, report_dir=old, confirmation=(DEVICES[0], 'right foot'))
    stages = []
    result = cli.run_all(source, tmp_path / 'fresh', lhtool=source.with_name('fake_lhtool.py'),
                         placement_catalog=library, no_cache=True, scratch_dir=scratch,
                         on_progress=lambda label, _: stages.append(label))
    assert 'Using saved analysis' not in stages
    assert inventory.report_set(result.out)[0]['devices'][DEVICES[0]]['confirmed_role'] == 'right foot'


def test_role_field_rejects_untrusted_assignments(run_cli, tmp_path):
    _, source, _ = run_cli
    library = tmp_path / 'library'
    key, _, _ = catalog.add(library, source)
    doc = json.loads((library / 'sessions.json').read_bytes())
    for value in ([], {'device': 'private-label'}, {'device': ['right foot']}, {'': 'head'}):
        doc['sessions'][key]['confirmed_roles'] = value
        with pytest.raises(replay.InputError):
            catalog.parse(json.dumps(doc).encode())


def test_home_library_and_placement_editor(run_cli, tmp_path, monkeypatch):
    pytest.importorskip('imgui_bundle')
    from imgui_bundle import imgui
    from test_app_safety import frames, press, wait
    from walkthrough.app.main import App

    _, source, scratch = run_cli
    app = App(tmp_path / 'reports', scratch)
    app.lhtool = source.with_name('fake_lhtool.py')
    app.start_recording(source)
    wait(app)
    assert app.result
    with frames(app) as render:
        press(render, 'Did my change help?')
        assert app.tab == 'Sessions' and app.wake.take()
        press(render, 'Add open recording to library')
        wait(app)
        panel = app.sessions
        assert len(panel.cards) == len(panel.links) == 1
        press(render, 'Check placements')
        assert app.tab == 'Body'
        combo = imgui.combo
        with monkeypatch.context() as patch:
            patch.setattr(imgui, 'combo', lambda label, *args:
                          (True, args[1].index(DEVICES[0])) if label == 'Tracker' else
                          (True, 1 + sorted(body_roles.ROLES).index('right foot')) if label == 'Worn on'
                          else combo(label, *args))
            press(render, 'Save placement privately')
        wait(app)
        panel = app.sessions
        assert panel._devices(panel.links[0])[DEVICES[0]] == 'right foot'
        press(render, 'Save and rebuild report')
        wait(app)
        assert app.data.body['devices'][DEVICES[0]]['confirmed_role'] == 'right foot'
        assert not app.error and not app.draw_failures


def test_cards_sort_select_and_compare_without_replaying(tmp_path, monkeypatch):
    pytest.importorskip('imgui_bundle')
    from test_app_safety import frames, press, wait
    from walkthrough.app.main import App
    from walkthrough.app.sessions import Sessions

    a, b, c = routine('one', 6), routine('two', 1), routine('three', 0)
    c[1]['duration_s'] = 240
    reports = {'one': a, 'two': b, 'three': c}
    entries = {key: dict(capture_time=f'2000-01-0{index}', duration_s=data[1]['duration_s'],
                         map_mismatch=False, devices=['Tracker 1'], copies=[dict(report=key)])
               for index, (key, data) in enumerate(reports.items(), 1)}
    monkeypatch.setattr(catalog, 'read', lambda folder: entries)
    monkeypatch.setattr(catalog, 'linked_report', lambda key, item: reports[key])
    monkeypatch.setattr(catalog, 'copy_status', lambda *args: (1, []))
    app = App(tmp_path / 'reports', tmp_path)
    app.tab = 'Sessions'
    panel = app.sessions = Sessions(tmp_path / 'library')
    panel.refresh()
    assert panel.cards[0] == ('three', 2)
    panel.sort = 1
    panel.sort_cards()
    assert panel.cards[0] == ('one', 0)
    with frames(app) as render:
        press(render, 'Confirm pair and compare')
        wait(app)
        render()
        assert panel.summary['checks'][0]['change'] == 'better'
        assert panel.summary == json.loads((panel.output / 'compare.json').read_bytes())['summary']
        panel.pick(app, 1, 2)
        wait(app)
        assert panel.summary is panel.output is None
        press(render, 'Confirm pair and compare')
        wait(app)
        render()
        assert panel.summary['caveats'] and not panel.summary['checks']
        assert not app.draw_failures and not app.error


def test_guides_cover_one_change_and_a_repeat():
    assert 'whole setup' in verdicts.TESTS['Room coverage'][-1]
    for name in ('Tracking', 'Room coverage', 'Wireless', 'Reflections', 'Trackers'):
        steps = verdicts.TESTS[name]
        assert 3 <= len(steps) <= 5
        assert 'Record' in steps[0] and 'Compare' in steps[-1]


@pytest.mark.parametrize('size,scale', [((1300, 800), 1.5), ((1760, 1000), 2),
                                       ((1150, 735), 1), ((1725, 1102), 1.5)])
def test_heading_and_tracker_labels_fit(tmp_path, monkeypatch, size, scale):
    pytest.importorskip('imgui_bundle')
    from imgui_bundle import imgui
    from test_app_safety import frames
    from walkthrough.app.main import App
    from walkthrough.app.sessions import Sessions

    app = App(tmp_path, tmp_path)
    panel = app.sessions = Sessions(tmp_path)
    panel.reports = [0, 1]
    panel.links = panel.link_labels = ['one', 'two']
    for path in panel.links:
        panel.confirmed[path] = {DEVICES[0]}
        panel._cache_devices(path, {DEVICES[0]: 'right elbow'})
    wrapped, button, combo = imgui.text_wrapped, imgui.button, imgui.combo
    bounds, labels = {}, []

    def heading(label, *args):
        wrapped(label, *args)
        if label == 'What would you like to do?':
            bounds['end'] = tuple(imgui.get_item_rect_max())

    def action(label, *args):
        result = button(label, *args)
        if label == 'Did my change help?':
            bounds['start'] = tuple(imgui.get_item_rect_min())
        return result

    def selector(label, index, choices):
        if label in ('Tracker A', 'Tracker B'):
            available = imgui.calc_item_width() - imgui.get_frame_height() - 2 * imgui.get_style().frame_padding.x
            labels.append((choices[index], imgui.calc_text_size(choices[index]).x, available))
        return combo(label, index, choices)

    monkeypatch.setattr(imgui, 'text_wrapped', heading)
    monkeypatch.setattr(imgui, 'button', action)
    monkeypatch.setattr(imgui, 'combo', selector)
    with frames(app, size, scale) as render:
        render()
        render()
        app.navigate('Sessions')
        render()
        render()
    assert not app.draw_failures
    assert any(start >= end for start, end in zip(bounds['start'], bounds['end']))
    assert labels and all(DEVICES[0] in label and width <= available for label, width, available in labels)
