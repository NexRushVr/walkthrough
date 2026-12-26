"""Body-part map tests. All positions, times, counts and identifiers here are invented."""

import json

import numpy as np
import pytest

from walkthrough import anonymize, inventory, report, role_map

HEAD, HAND, FOOT = 'LHR-00000000', 'LHR-11223344', 'LHR-12345678'
BASES = ['LHB-ABCDEF01', 'LHB-DEADBEEF']


def session(devices=(HEAD, HAND), bins=100, bases=2, roles=('head', 'left hand')):
    """Ten seconds at 10 Hz. Every device stands at x = 1, z = 1 and sees every base."""
    info = {'recording': 'Synthetic', 'bin_s': .1, 'devices': list(devices), 'stations': BASES[:bases],
            'metadata': [{'endpoints': [['wired', 0, 0]]} for _ in devices]}
    shape = (bins, len(devices))
    pos = np.zeros((*shape, 3))
    pos[..., [0, 2]] = 1.
    pos[..., 1] = 1.
    quat = np.zeros((*shape, 4))
    quat[..., 0] = 1.
    arrays = dict(pos=pos, quat=quat, kind=np.ones(shape, np.uint8),
                  base_pos=np.array([[2., 2., 2.], [-2., 2., -2.]])[:bases],
                  seen=np.full((*shape, bases), 10, np.uint16),
                  received=np.full(shape, 100), missing=np.zeros(shape, int))
    body = {'devices': {d: {'guess': role, 'confirmed_role': None, 'evidence': {'pose_s': bins / 10}}
                        for d, role in zip(devices, roles)}}
    return info, arrays, body


def replay(*losses, offset=0.):
    return {'replay': {'recording_offset_s': offset, 'losses': [dict(device=d, start_s=t) for d, t in losses]}}


def build(tmp_path, info, arrays, body, driver):
    data = role_map.analyze(info, arrays, body, driver)
    path = report.write_report(tmp_path, 'role_map', role_map.TITLE, data, role_map.render(data))
    saved = json.loads(path.read_bytes())  # strict JSON: no NaN or infinity
    html = (tmp_path / 'role_map.html').read_text(encoding='utf-8')
    assert 'Does not match' not in html
    return saved, html


def test_dwell_and_loss_starts_reconcile(tmp_path):
    info, a, body = session()
    a['pos'][50:, 0, [0, 2]] = 2.  # the head moves to a second cell halfway through
    a['seen'][:20, 1, 1] = 0  # the hand sees one base for two seconds
    data, html = build(tmp_path, info, a, body, replay((HEAD, 8.), (HAND, 3.)))
    head, hands = data['roles']['head'], data['roles']['hands']
    assert head['cells'] == [[4, 4, 50, 50, 0, 0], [8, 8, 50, 50, 0, 1]]
    assert hands['cells'] == [[4, 4, 100, 100, 20, 1]]
    assert head['known_bins'] == 100 and hands['devices'] == {HAND: 'left hand'}
    assert [row['cell'] for row in data['losses']['placed']] == [[8, 8], [4, 4]]
    assert role_map.reconcile(data) == (2, 0, 2, True)
    assert data['roles']['feet']['cells'] == [] and 'No device was assigned this role' in html
    assert html.count('Matches.') == 6
    assert role_map.summary(data) == 'Body-part map: 2 of 2 replay tracking interruptions placed by last known position.'
    t = role_map.totals(data, 'hands')
    assert t['weak_s'] == pytest.approx(2.) and t['rate'] == pytest.approx(6.)


def test_loss_is_placed_only_by_a_pose_from_before_it(tmp_path):
    # Bin 30 covers 3.0-3.1 s. Its pose is the sample nearest 3.05 s, up to 30 ms later. A loss at 3.02 s
    # or 3.06 s must use bin 29; one at 3.09 s may use bin 30.
    info, a, body = session()
    a['pos'][30:, 1, [0, 2]] = 2.  # the hand reaches a new cell in bin 30
    data, html = build(tmp_path, info, a, body, replay((HAND, 3.02), (HAND, 3.06), (HAND, 3.09)))
    early, middle, late = data['losses']['placed']
    assert early['cell'] == middle['cell'] == [4, 4] and middle['last_known_s'] == pytest.approx(2.95)
    assert late['cell'] == [8, 8] and late['last_known_s'] == pytest.approx(3.05)
    assert all(row['recording_s'] >= row['last_known_s'] for row in data['losses']['placed'])
    a['kind'][:, 1] = 0
    a['kind'][31:, 1] = 1  # no known position before 3.1 s
    (tmp_path / 'later').mkdir()
    data, _ = build(tmp_path / 'later', info, a, body, replay((HAND, 3.12)))
    assert data['losses']['unplaced'][0]['reason'] == 'No known position before the loss.'


def test_unknown_coverage_is_not_weak(tmp_path):
    info, a, body = session(devices=(HEAD, HAND, FOOT), roles=('head', 'left hand', 'left foot'))
    a['seen'][:, 2] = 0  # no light recorded for the foot at all
    info['metadata'][1]['endpoints'] = [['doorman', 0, 0]]
    a['received'][:40, 1] = 0  # a radio dropout says nothing about light
    a['seen'][:, 1, 1] = 0  # otherwise the hand sees one base
    data, html = build(tmp_path, info, a, body, replay())
    assert data['roles']['feet']['cells'] == [[4, 4, 100, 0, 0, 0]]
    assert data['roles']['hands']['cells'] == [[4, 4, 100, 60, 60, 0]]
    assert 'coverage not measured' in html and 'No replay tracking interruptions' in html
    assert role_map.summary(data) == 'Body-part map: no replay tracking interruptions to place.'


def test_unplaced_losses_are_counted_once(tmp_path):
    info, a, body = session()
    a['kind'][:60, 1] = 0  # the hand has no fresh pose for its first six seconds
    driver = replay((HAND, 5.), ('LHR-DEADBEEF', 2.), (HEAD, 30.), (HEAD, 2.), (HEAD, -1.))
    data, html = build(tmp_path, info, a, body, driver)
    reasons = [row['reason'] for row in data['losses']['unplaced']]
    assert reasons == ['No known position before the loss.', 'Device not in the recording.',
                       'Outside the recording.', 'Outside the recording.']
    assert role_map.reconcile(data) == (1, 4, 5, True)
    assert 'Unplaced tracking interruptions' in html


def off_body(driver, device, *spans, gone=()):
    """device was not worn in these times, and the interruptions with these numbers are left out."""
    section = driver['replay']
    for i, loss in enumerate(section['losses']):
        loss.update(recording_s=loss['start_s'], duration_s=.5)
        if i in gone:
            loss['worn_s'] = 0
    section['worn'] = {'devices': {device: dict(tracker=True, off=[dict(start_s=a, end_s=b, when='between') for a, b in spans])}}
    return driver


def test_time_not_worn_is_on_no_map_and_in_no_rate(tmp_path):
    info, a, body = session(bins=300, devices=(HEAD, FOOT), roles=('head', 'left foot'))
    a['pos'][100:200, 1, [0, 2]] = 2.  # the foot tracker lies ten seconds in a corner
    driver = off_body(replay((FOOT, 5.), (FOOT, 12.), (FOOT, 20.05)), FOOT, (10., 20.), gone=[1])
    data, html = build(tmp_path, info, a, body, driver)
    assert data['not_worn'] == dict(losses=1, seconds=10.)
    assert data['roles']['feet']['cells'] == [[4, 4, 200, 200, 0, 1]] and data['roles']['feet']['known_bins'] == 200
    assert data['devices'][FOOT] == [[4, 4, 200, 200, 0, 1]] and data['roles']['head']['known_bins'] == 300
    assert role_map.totals(data, 'feet')['rate'] == pytest.approx(3)  # one in twenty seconds, not in thirty
    # Its last known position is from the corner, so nobody knows where the wearer lost it.
    assert [row['reason'] for row in data['losses']['unplaced']] == [
        'Its last known position is from time when it was not worn.']
    line = 'Time when a tracker was not worn is not on this map. This leaves out 1 interruption.'
    assert role_map.left_out(data) == line and role_map.usable(data)
    assert f'{line} <a href="driver_log.html#worn">Show what was left out</a>' in html
    assert 'without the time when a tracker was not worn' in html


def test_only_interruptions_while_not_worn(tmp_path):
    info, a, body = session(bins=300)
    data, html = build(tmp_path, info, a, body, off_body(replay((HAND, 12.)), HAND, (10., 20.), gone=[0]))
    assert data['losses']['total'] == 0 and 'No tracking interruptions while the trackers were worn.' in html
    assert 'No replay tracking interruptions' not in html
    assert role_map.summary(data) == 'Body-part map: no tracking interruptions while the trackers were worn.'
    data, html = build(tmp_path / 'none', info, a, body, off_body(replay(), HAND, (10., 20.)))
    assert role_map.left_out(data) == 'Time when a tracker was not worn is not on this map.'
    assert 'No replay tracking interruptions to place' in html
    data, html = build(tmp_path / 'worn', info, a, body, off_body(replay(), HAND))
    assert 'not_worn' not in data and role_map.left_out(data) == '' and 'not worn' not in html
    for odd in (None, 3, {}, dict(losses='x'), dict(losses=-1)):
        assert role_map.left_out(dict(data, not_worn=odd)) == '' and role_map.render(dict(data, not_worn=odd)) == role_map.render(data)


def test_untimed_losses_and_no_replay(tmp_path):
    info, a, body = session()
    data, _ = build(tmp_path, info, a, body, replay((HEAD, 2.), offset=None))
    assert data['losses']['unplaced'][0]['reason'] == 'No time on the recording clock.'
    assert role_map.reconcile(data) == (0, 1, 1, True)
    data, html = build(tmp_path / 'none', info, a, body, {'replay': None})
    assert data['losses'] == {'total': 0, 'placed': [], 'unplaced': []}


def test_role_without_positions_and_bad_orientation(tmp_path):
    info, a, body = session(devices=(HEAD, HAND, FOOT), roles=('head', 'right hand', 'right foot'))
    a['kind'][:, 2] = 0
    a['quat'][:30, 0] = 0.  # zero quaternion
    a['quat'][30:40, 0] = np.nan
    a['pos'][90:, 1] = np.nan
    data, html = build(tmp_path, info, a, body, replay((FOOT, 4.), (HEAD, 2.)))
    assert data['roles']['feet']['known_bins'] == 0 and data['roles']['feet']['cells'] == []
    assert 'No known positions, so every cell is unknown' in html
    assert data['roles']['head']['known_bins'] == 60 and data['roles']['hands']['known_bins'] == 90
    assert [row['reason'] for row in data['losses']['unplaced']] == [
        'No known position before the loss.', 'No known position before the loss.']


def test_one_base_tiny_room_and_no_light(tmp_path):
    info, a, body = session(bases=1)
    data, html = build(tmp_path, info, a, body, replay())
    assert data['roles']['head']['cells'] == [[4, 4, 100, 100, 100, 0]]
    assert 'One base station in this session' in html and html.count('<svg') == 6
    a['seen'][:] = 0
    data, html = build(tmp_path / 'dark', info, a, body, replay())
    assert not data['coverage_measured'] and 'Coverage was not measured' in html
    info, a, body = session(bases=0)
    data, html = build(tmp_path / 'none', info, a, body, replay())
    assert data['stations'] == {} and not data['coverage_measured']


def test_anonymize_rebuilds_from_data(tmp_path):
    info, a, body = session()
    build(tmp_path, info, a, body, replay((HAND, 3.)))
    anonymize.apply(tmp_path, {HEAD: 'Tracker 1', HAND: 'Tracker 2', BASES[0]: 'Base ch 1', BASES[1]: 'Base ch 2'},
                    shared_recording='Shared session')
    data = json.loads((tmp_path / 'role_map.json').read_bytes())
    html = (tmp_path / 'role_map.html').read_text(encoding='utf-8')
    assert data['roles']['hands']['devices'] == {'Tracker 2': 'left hand'}
    assert data['losses']['placed'][0]['device'] == 'Tracker 2' and list(data['stations']) == ['Base ch 1', 'Base ch 2']
    assert 'Base station 2' in html and not anonymize.SERIAL.search(html + json.dumps(data))
    (tmp_path / 'role_map.json').unlink()
    with pytest.raises(ValueError, match='Body-part map data missing'):
        anonymize.apply(tmp_path, {}, shared_recording='Shared session')


def test_demo_report_set(tmp_path, demo_copy):
    out = demo_copy(tmp_path / 'demo').out
    data = json.loads((out / 'role_map.json').read_bytes())
    assert role_map.reconcile(data)[3] and data['losses']['total'] == 1
    assert all(role_map.totals(data, role)['matches'] for role in role_map.ROLES)
    assert role_map.summary(data) in (out / 'index.html').read_text(encoding='utf-8')
    assert inventory.regenerable(out)
    # A Walkthrough report made before the body-part map still reads, but not as a complete set.
    older = tmp_path / 'older'
    older.mkdir()
    for path in out.iterdir():
        if not path.name.startswith('role_map.'):
            (older / path.name).write_bytes(path.read_bytes())
    assert len(inventory.report_set(older)) == 5 and not inventory.regenerable(older)
    with pytest.raises(report.OldReport):
        report.load_report_set(older, pages=['role_map.html'])
    # Data from another session is refused.
    data['session_id'] = '0123456789abcdef'
    (older / 'role_map.json').write_text(json.dumps(data), encoding='utf-8')
    with pytest.raises(report.OldReport, match='different sessions'):
        report.load_report_set(older)
