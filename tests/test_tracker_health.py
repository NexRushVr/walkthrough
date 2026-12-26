"""Tracker health: a unit whose stored sensor layout differs from the others of its model, and nothing else."""

import json

import numpy as np
import pytest

from walkthrough import health

MODEL = 'VIVE Tracker 3.0 MV'


def serial(index):
    return f'LHR-ABCDEF{index:02X}'


def layout(seed=1, sensors=20, radius=.04):
    """An invented tracker: sensors scattered over the upper half of a 4 cm shell."""
    rng = np.random.default_rng(seed)
    points = rng.normal(size=(sensors, 3))
    points /= np.linalg.norm(points, axis=1, keepdims=True)
    points[:, 1] = abs(points[:, 1]) / 2
    return points * radius


BASE = layout()
# Each sensor of the unusual unit sits 0.6 mm from where its model has it, in a direction of its own.
SHIFT = np.random.default_rng(99).normal(size=BASE.shape)
SHIFT *= .0006 / np.linalg.norm(SHIFT, axis=1, keepdims=True)


def turned(rng):
    w, x, y, z = (q := rng.normal(size=4)) / np.linalg.norm(q)
    return np.array([[1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)],
                     [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
                     [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)]])


def unit(seed, *, base=BASE, unusual=False, posed=True):
    """One built tracker: its model's layout, 0.1 mm of calibration scatter and its own frame."""
    rng = np.random.default_rng(seed)
    points = base + rng.normal(scale=.0001, size=base.shape)
    if unusual:
        points = points + SHIFT[:len(base)]
    if posed:
        points = points @ turned(rng).T + rng.normal(scale=.05, size=3)
    return points


def trackers(count, *, unusual=(0,), model=MODEL, first=0, **kwargs):
    return {serial(first + i): (model, unit(first + i, unusual=i in unusual, **kwargs)) for i in range(count)}


def results(rows):
    return {name: row['result'] for name, row in rows.items()}


def test_one_unit_with_a_different_layout_is_found():
    rows = health.compare(trackers(9))
    assert results(rows) == {serial(0): health.DIFFERS, **{serial(i): health.IN_LINE for i in range(1, 9)}}
    odd = rows[serial(0)]
    assert .5 < odd['layout_mm'] < .7 and odd['layout_max_mm'] > odd['layout_mm'] and odd['limit_mm'] == .40
    assert odd['units'] == 9 and odd['sensors'] == 20 and odd['model'] == MODEL
    assert all(.1 < rows[serial(i)]['layout_mm'] < .3 for i in range(1, 9))


def test_a_unit_is_measured_against_the_middle_of_the_others_only():
    """One of the others has a single sensor far off. A mean would follow it, and a unit counted into its own
    reference would hide part of its own difference."""
    others = [BASE, BASE + .0001, BASE.copy()]
    others[2][3] += .003
    assert health.distance(BASE + SHIFT, others)[0] == pytest.approx(.563, abs=.005)
    units = trackers(4)
    odd, *rest = (points for _, points in units.values())
    kept = health.compare(units)[serial(0)]['layout_mm']
    assert kept == round(health.distance(odd, rest)[0], 3) > round(health.distance(odd, [odd, *rest])[0], 3) + .02


def test_healthy_trackers_are_all_in_line():
    for count in (4, 5, 8, 12):
        rows = health.compare(trackers(count, unusual=()))
        assert set(results(rows).values()) == {health.IN_LINE}, count
        assert max(row['layout_mm'] for row in rows.values()) < .35


def test_how_a_tracker_is_mounted_does_not_count():
    posed, plain = health.compare(trackers(9)), health.compare(trackers(9, posed=False))
    assert results(posed) == results(plain)
    for name in posed:
        # The middle position is taken along each axis, so the frame of the first tracker moves it a little.
        assert posed[name]['layout_mm'] == pytest.approx(plain[name]['layout_mm'], abs=.03)


@pytest.mark.parametrize('count', [1, 2, 3])
def test_three_trackers_of_a_model_say_nothing(count):
    rows = health.compare(trackers(count))
    assert set(results(rows).values()) == {health.FEW}
    assert all(row['layout_mm'] is None and row['limit_mm'] is None and row['units'] == count
               for row in rows.values())


@pytest.mark.parametrize('count', [4, 5])
def test_four_trackers_of_a_model_are_judged(count):
    """Four in the group, so three others to compare with, is the smallest set that is judged. Five has four."""
    rows = health.compare(trackers(count))
    assert results(rows) == {serial(0): health.DIFFERS, **{serial(i): health.IN_LINE for i in range(1, count)}}
    assert rows[serial(0)]['layout_mm'] >= .40 > max(rows[serial(i)]['layout_mm'] for i in range(1, count))


def test_the_limit_itself_counts_as_different(monkeypatch):
    measured = health.compare(trackers(6))[serial(0)]['layout_mm']
    monkeypatch.setitem(health.LIMITS_MM, MODEL, measured)
    assert health.compare(trackers(6))[serial(0)]['result'] == health.DIFFERS
    monkeypatch.setitem(health.LIMITS_MM, MODEL, measured + .001)
    rows = health.compare(trackers(6))
    assert rows[serial(0)]['result'] == health.IN_LINE and rows[serial(0)]['layout_mm'] == measured


@pytest.mark.parametrize('exact, kept, result', [(.39949, .399, health.IN_LINE), (.3996, .4, health.DIFFERS),
                                                 (.39999, .4, health.DIFFERS), (.4, .4, health.DIFFERS)])
def test_the_kept_number_and_the_result_never_disagree(monkeypatch, exact, kept, result):
    """A distance just under the limit that rounds onto it is judged as the number the report keeps."""
    real = health.distance
    odd = trackers(7)[serial(0)][1]
    monkeypatch.setattr(health, 'distance', lambda unit, others: (exact, .8) if unit is odd or np.array_equal(unit, odd)
                        else real(unit, others))
    rows = health.compare(trackers(7))
    assert (rows[serial(0)]['layout_mm'], rows[serial(0)]['result']) == (kept, result)
    # Read back from a report, the group is whole: nothing in it looks damaged.
    names = sorted(rows)
    body = dict(devices={name: dict(guess='waist', model=MODEL, hardware_class='generic_tracker') for name in names},
                health=dict(min_units=4, devices=rows))
    read = health.layouts(body)
    assert [read[name]['result'] for name in names] == [result] + [health.IN_LINE] * 6
    verdict, _, _, cells, _ = health.view(body)
    assert health.compared(body) and verdict.rating == ('Check' if result == health.DIFFERS else 'Good')
    assert cells[0][2] == ('Differs from the others (0.40 mm)' if result == health.DIFFERS else 'In line (0.39 mm)')


def test_another_model_is_kept_apart():
    units = trackers(6)
    other = layout(seed=7, sensors=20, radius=.03)  # same sensor count, another shape
    units.update({serial(0x20 + i): ('Tundra Tracker', unit(0x20 + i, base=other, unusual=not i)) for i in range(5)})
    units[serial(0x30)] = ('Index Controller', unit(0x30, base=layout(seed=8, sensors=24)))
    rows = health.compare(units)
    assert results(rows) == {
        serial(0): health.DIFFERS, **{serial(i): health.IN_LINE for i in range(1, 6)},
        # Enough of them, but nobody has measured what is normal for this model.
        **{serial(0x20 + i): health.NO_LIMIT for i in range(5)}, serial(0x30): health.FEW}
    assert rows[serial(1)]['units'] == 6 and rows[serial(0x20)]['units'] == 5
    assert all(rows[serial(0x20 + i)]['layout_mm'] is None for i in range(5))
    assert health.compare(trackers(6))[serial(0)]['layout_mm'] == rows[serial(0)]['layout_mm']


@pytest.mark.parametrize('change', ['reversed', 'mirrored', 'shuffled'])
def test_another_sensor_order_is_set_aside_and_never_blamed(change):
    """Sensors numbered the other way round or a mirror-image build are another arrangement, not a unit that differs."""
    units = trackers(6, unusual=())
    points = unit(0x40, posed=False)
    if change == 'reversed':
        points = points[::-1]
    elif change == 'mirrored':
        points = points * [-1, 1, 1]
    else:
        points = points[np.random.default_rng(3).permutation(len(points))]
    units[serial(0x40)] = (MODEL, points)
    rows = health.compare(units)
    assert rows[serial(0x40)]['result'] == health.OTHER and rows[serial(0x40)]['layout_mm'] is None
    assert {rows[serial(i)]['result'] for i in range(6)} == {health.IN_LINE}
    assert rows[serial(0)]['units'] == rows[serial(0x40)]['units'] == 6
    assert health.compare(trackers(6, unusual=()))[serial(2)]['layout_mm'] == rows[serial(2)]['layout_mm']


def test_another_sensor_order_can_leave_too_few():
    units = trackers(3, unusual=())
    units[serial(0x40)] = (MODEL, unit(0x40)[::-1])
    assert results(health.compare(units)) == {**{serial(i): health.FEW for i in range(3)}, serial(0x40): health.OTHER}
    # Half of the group against the other half: nobody can say which arrangement is the usual one.
    units = trackers(2, unusual=())
    units.update({serial(0x40 + i): (MODEL, unit(0x40 + i)[::-1]) for i in range(2)})
    assert health.DIFFERS not in results(health.compare(units)).values()
    assert all(row['layout_mm'] is None for row in health.compare(units).values())


def test_a_tracker_with_fewer_sensors_is_not_compared_with_the_rest():
    units = trackers(5)
    units[serial(0x50)] = (MODEL, unit(0x50)[:16])
    rows = health.compare(units)
    assert rows[serial(0x50)]['result'] == health.FEW and rows[serial(0x50)]['sensors'] == 16
    assert rows[serial(0)]['result'] == health.DIFFERS and rows[serial(0)]['units'] == 5


def test_two_units_over_the_limit_single_out_nobody():
    units = trackers(7)
    other = np.random.default_rng(5).normal(size=BASE.shape)
    units[serial(6)] = (MODEL, unit(6) + .0007 * other / np.linalg.norm(other, axis=1, keepdims=True))
    found = results(health.compare(units))
    assert found == {serial(0): health.SEVERAL, serial(6): health.SEVERAL,
                     **{serial(i): health.IN_LINE for i in range(1, 6)}}


@pytest.mark.parametrize('points', [[], [[0, 0, 0]] * 7, 'not numbers', [[1, 2]], None,
                                    np.full((20, 3), np.nan), np.full((20, 3), np.inf)])
def test_unusable_layouts_are_left_out(points):
    units = trackers(5)
    units[serial(0x60)] = (MODEL, points)
    rows = health.compare(units)
    assert rows[serial(0x60)]['result'] == health.NO_LAYOUT and rows[serial(0x60)]['layout_mm'] is None
    assert rows[serial(0)]['result'] == health.DIFFERS and rows[serial(0)]['units'] == 5


def test_a_tracker_without_a_model_name_is_left_out():
    units = trackers(5, unusual=())
    units.update({serial(0x70 + i): (name, unit(0x70 + i)) for i, name in enumerate(('', None, '', ''))})
    rows = health.compare(units)
    assert all(rows[serial(0x70 + i)]['result'] == health.NO_LAYOUT for i in range(4))
    assert health.compare({}) == {}


def test_identical_layouts_are_in_line():
    rows = health.compare({serial(i): (MODEL, BASE) for i in range(4)})
    assert all(row['result'] == health.IN_LINE and row['layout_mm'] == 0 for row in rows.values())


def saved(units, extra=()):
    """The arrays of a saved analysis: one padded row of sensors per device, as extract.build_cache writes them."""
    names = sorted([*units, *(name for name, _, _ in extra)])
    models = {name: model for name, (model, _) in units.items()} | {name: model for name, model, _ in extra}
    shapes = {name: points for name, (_, points) in units.items()} | {name: points for name, _, points in extra}
    size = max(len(points) for points in shapes.values())
    points, normals = np.zeros((len(names), size, 3)), np.zeros((len(names), size, 3))
    for i, name in enumerate(names):
        points[i, :len(shapes[name])] = shapes[name]
        normals[i, :len(shapes[name]), 2] = 1
    info = dict(recording='health', devices=names, metadata=[dict(model=models[name]) for name in names])
    return info, points, normals


def test_padding_in_a_saved_analysis_is_not_read_as_sensors():
    units = trackers(5)
    headset = (serial(0x80), 'Index HMD', unit(0x80, base=layout(seed=4, sensors=32)))
    short = (serial(0x81), MODEL, unit(0x81)[:16])
    info, points, normals = saved(units, [headset, short])
    assert points.shape[1] == 32
    rows = health.from_arrays(info, points, normals)
    assert rows[serial(0x80)]['sensors'] == 32 and rows[serial(0x81)]['sensors'] == 16
    assert rows[serial(0x80)]['result'] == rows[serial(0x81)]['result'] == health.FEW
    alone = health.compare(units)
    assert {name: rows[name] for name in alone} == alone
    assert health.sensor_count(np.zeros((6, 3)), np.zeros((6, 3))) == 0
    # A sensor at the origin still counts when its direction is known, and so does a missing direction.
    assert health.sensor_count(np.zeros((6, 3)), np.eye(6, 3)) == 3
    assert health.sensor_count(np.zeros((6, 3)), np.full((6, 3), np.nan)) == 6


def test_health_block_of_a_saved_analysis(tmp_path):
    info, points, normals = saved(trackers(5))
    cache = tmp_path / 'cache.npz'
    np.savez_compressed(cache, info=json.dumps(info), points=points, normals=normals)
    block = health.measure(cache)
    assert block['min_units'] == 4 and list(block['devices']) == info['devices']
    assert block['devices'][serial(0)]['result'] == health.DIFFERS
    json.dumps(block, allow_nan=False)
    old = tmp_path / 'old.npz'
    np.savez_compressed(old, info=json.dumps(info))
    assert health.measure(old) is None
    # Arrays that do not fit together leave the block out. They never stop the report.
    for name, odd in (('flat', dict(points=points[:, :, 0], normals=normals)),
                      ('short', dict(points=points, normals=normals[:, :5])),
                      ('none', dict(points=np.zeros(3), normals=np.zeros(3)))):
        np.savez_compressed(tmp_path / f'{name}.npz', info=json.dumps(info), **odd)
        assert health.measure(tmp_path / f'{name}.npz') is None, name
    np.savez_compressed(tmp_path / 'fewer.npz', info=json.dumps(info), points=points[:2], normals=normals[:2])
    assert [row['result'] for row in health.measure(tmp_path / 'fewer.npz')['devices'].values()] == (
        [health.FEW] * 2 + [health.NO_LAYOUT] * 3)


def test_no_real_device_is_named_in_the_module():
    from pathlib import Path

    from walkthrough import anonymize

    assert not anonymize.SERIAL.search(Path(health.__file__).read_text(encoding='utf-8'))


def cache(path, units, *, headset=True):
    """A saved analysis of a short session: the given trackers, held still, and a headset."""
    extra = [(serial(0x90), 'Index HMD', unit(0x90, base=layout(seed=4, sensors=32)))] if headset else []
    info, points, normals = saved(units, extra)
    shape = (300, len(info['devices']))
    info.update(capture_start=100., bin_s=.1, stations=['LHB-ABCDEF01'], channels=[1], documented_floor_y_m=0.)
    for name, meta in zip(info['devices'], info['metadata']):
        meta.update({'class': 'hmd' if name == serial(0x90) else 'generic_tracker', 'hardware_role': '',
                     'imu_forward': [0., 0., -1.], 'endpoints': [['wired', 0, 0]]})
    arrays = dict(pos=np.zeros((*shape, 3), np.float32), quat=np.zeros((*shape, 4), np.float32),
                  kind=np.zeros(shape, np.uint8), motion=np.zeros((*shape, 3), np.float32),
                  base_pos=np.array([[.1, 1.1, .1]]), points=points, normals=normals)
    arrays['quat'][..., 0] = 1
    np.savez_compressed(path, info=json.dumps(info), **arrays)
    return path


def report_of(tmp_path, units, **kwargs):
    from walkthrough import body_roles

    out = tmp_path / 'report'
    body_roles.run(cache(tmp_path / 'cache.npz', units, **kwargs), out)
    return out, json.loads((out / 'body_roles.json').read_bytes())


def test_report_keeps_the_layout_check_with_the_placements(tmp_path):
    from walkthrough import report

    out, body = report_of(tmp_path, trackers(6))
    assert report.check_report(body)['schema_version'] == 7  # older reports still open: the block is extra
    block = body['health']
    assert block['min_units'] == 4 and list(block['devices']) == list(body['devices'])
    assert block['devices'][serial(0)] == dict(model=MODEL, sensors=20, units=6, limit_mm=.4, result=health.DIFFERS,
                                               layout_mm=block['devices'][serial(0)]['layout_mm'],
                                               layout_max_mm=block['devices'][serial(0)]['layout_max_mm'])
    assert block['devices'][serial(0x90)]['result'] == health.FEW
    assert health.compared(body) and health.layouts(body)[serial(0)]['result'] == health.DIFFERS
    page = (out / 'body_roles.html').read_text(encoding='utf-8')
    assert 'id="health"' in page and f'{serial(0)} differs from your other trackers of the same model.' in page
    assert page.count('In line (') == 5 and page.count('Differs from the others (') == 1
    assert serial(0x90) not in page[page.index('id="health"'):]  # the headset was not compared and is left out


def test_three_trackers_leave_the_saved_report_as_it_was(tmp_path):
    out, body = report_of(tmp_path, trackers(3))
    assert {row['result'] for row in body['health']['devices'].values()} == {health.FEW}
    assert all(row['layout_mm'] is None for row in body['health']['devices'].values())
    assert not health.compared(body) and health.section(body) == ''
    assert 'id="health"' not in (out / 'body_roles.html').read_text(encoding='utf-8')
    assert health.layout_verdict(body).headline == 'Not enough same-model trackers to compare.'


def test_hidden_ids_relabel_the_health_block(tmp_path):
    from walkthrough import anonymize

    out, body = report_of(tmp_path, trackers(6))
    anonymize.apply(out, {}, shared_recording='Shared session')
    shared = json.loads((out / 'body_roles.json').read_bytes())
    assert list(shared['health']['devices']) == list(shared['devices']) == [f'Tracker {i}' for i in range(1, 8)]
    assert shared['health']['devices']['Tracker 1'] == body['health']['devices'][serial(0)]
    page = (out / 'body_roles.html').read_text(encoding='utf-8')
    assert 'Tracker 1 differs from your other trackers of the same model.' in page
    for path in out.iterdir():
        assert not anonymize.SERIAL.search(path.read_text(encoding='utf-8')), path.name
    # A model name the recording made up is not kept, and the wording still names no device ID.
    body['health']['devices'][serial(1)]['model'] = 'LHR-ABCDEF99 special'
    hidden = anonymize.apply(None, {}, data=body['health'])
    assert hidden['devices']['Tracker 2']['model'] == anonymize.UNKNOWN_MODEL


def test_reports_from_before_the_check_and_damaged_blocks_blame_nobody(tmp_path):
    _, body = report_of(tmp_path, trackers(6))
    old = {key: value for key, value in body.items() if key != 'health'}
    assert health.layouts(old) is None and not health.compared(old) and health.section(old) == ''
    assert health.layout_verdict(old) is health.NOT_MEASURED
    for damaged in (None, [], 'x', {}, dict(devices=[]), dict(devices={serial(0): 'x'})):
        assert not health.compared(dict(body, health=damaged)) and health.section(dict(body, health=damaged)) == ''
    row = body['health']['devices'][serial(0)]
    for field, value in (('layout_mm', None), ('layout_mm', 'far'), ('layout_mm', float('nan')), ('layout_mm', .1),
                         ('limit_mm', 0), ('limit_mm', None), ('units', 3), ('units', '9'), ('result', 'broken')):
        changed = dict(body, health=dict(devices={**body['health']['devices'], serial(0): dict(row, **{field: value})}))
        assert health.layouts(changed)[serial(0)]['result'] == health.NO_LAYOUT, (field, value)
        # Its group is no longer complete, so the other five say nothing either.
        assert not health.compared(changed) and not health.layout_verdict(changed).device
        assert health.layout_verdict(changed).rating == 'Not enough data'
    healthy = body['health']['devices'][serial(1)]
    claimed = dict(body, health=dict(devices={**body['health']['devices'],
                                              serial(1): dict(healthy, result=health.DIFFERS)}))
    assert health.layouts(claimed)[serial(1)]['result'] == health.NO_LAYOUT
    # A unit named without the trackers it was compared with is not believed.
    alone = dict(body, health=dict(devices={serial(0): row}))
    assert not health.compared(alone) and health.layout_verdict(alone).rating == 'Not enough data'
    from walkthrough import findings
    assert findings.tracker_health(alone) is None and findings.tracker_health(body).device == serial(0)


def test_anonymous_tools_read_only_the_listed_health_fields(tmp_path):
    pytest.importorskip('mcp.server.mcpserver')
    from walkthrough import mcp_server

    _, body = report_of(tmp_path, trackers(6))
    body['health']['note'] = 'D:/zqprivate'
    body['health']['devices'][serial(0)]['note'] = 'zqprivate'
    shown = mcp_server._project(body, mcp_server._HEADER | mcp_server._SECTIONS['body_roles'])
    assert 'zqprivate' not in json.dumps(shown)
    assert shown['health']['min_units'] == 4
    assert shown['health']['devices'][serial(0)] == {
        key: value for key, value in body['health']['devices'][serial(0)].items() if key != 'note'}


def test_demo_trackers_have_no_limit_so_the_demo_says_nothing(tmp_path, monkeypatch):
    from walkthrough import demo

    made = demo.run(tmp_path / 'report', scratch_dir=tmp_path, no_cache=True)
    body = json.loads((made.out / 'body_roles.json').read_bytes())
    rows = body['health']['devices']
    assert list(rows) == list(body['devices'])
    assert [row['result'] for row in rows.values()].count(health.NO_LIMIT) == 8
    assert 'id="health"' not in (made.out / 'body_roles.html').read_text(encoding='utf-8')
    assert 'Tracker health' not in (made.out / 'index.html').read_text(encoding='utf-8').split('id="glossary"')[0]
    # With a limit for the demo's model, the whole report run carries the check through hidden IDs.
    monkeypatch.setitem(health.LIMITS_MM, 'Demo puck', .4)
    made = demo.run(tmp_path / 'judged', scratch_dir=tmp_path, no_cache=True)
    body = json.loads((made.out / 'body_roles.json').read_bytes())
    judged = [row for row in body['health']['devices'].values() if row['result'] == health.IN_LINE]
    assert len(judged) == 8 and all(row['layout_mm'] == 0 and row['units'] == 8 for row in judged)
    page = (made.out / 'body_roles.html').read_text(encoding='utf-8')
    assert 'The stored sensor layouts of your 8 Demo puck trackers agree.' in page and 'In line (0.00 mm)' in page


def test_a_unit_that_differs_goes_through_a_whole_report_run(tmp_path, monkeypatch):
    """From the saved analysis to the index row, its link and the placement page, with hidden IDs as the demo has."""
    from test_cli import check_links
    from walkthrough import anonymize, demo, findings

    measure = health.measure

    def planted(cache):
        block = measure(cache)
        odd = list(block['devices'])[-1]  # the demo's right foot
        block['devices'][odd].update(layout_mm=.53, layout_max_mm=.8, result=health.DIFFERS)
        return block

    monkeypatch.setitem(health.LIMITS_MM, 'Demo puck', .4)
    monkeypatch.setattr(health, 'measure', planted)
    made = demo.run(tmp_path / 'report', scratch_dir=tmp_path, no_cache=True)
    check_links(made.out)
    body = json.loads((made.out / 'body_roles.json').read_bytes())
    assert body['health']['devices']['Tracker 11']['result'] == health.DIFFERS
    headline = 'Your right foot tracker differs from your other trackers of the same model.'
    index = (made.out / 'index.html').read_text(encoding='utf-8')
    assert 'Tracker health, whole recording' in index and headline in index
    assert 'href="body_roles.html#health"' in index
    page = (made.out / 'body_roles.html').read_text(encoding='utf-8')
    assert 'id="health"' in page and headline in page and 'Differs from the others (0.53 mm)' in page
    row, who, link = next(item for item in findings.load_summary(made.out) if item[0].source == health.SOURCE)
    assert (row.state, row.device, who) == (findings.FINDING, 'Tracker 11', 'Tracker 11 (right foot, confirmed)')
    for path in made.out.iterdir():
        assert not anonymize.SERIAL.search(anonymize.DATA_URI.sub('', path.read_text(encoding='utf-8'))), path.name


WORN = dict(chest='chest', waist='waist', lfoot='left foot', rfoot='right foot', lknee='left knee', rknee='right knee')


def session(events=(), *, jumps=(), confirmed=('waist', 'lfoot', 'rfoot'), roles=WORN, layout=None):
    """Report data of an invented session: who was worn where, interruptions per tracker, jumps and radio."""
    from walkthrough import driver_log

    names = {key: serial(i) for i, key in enumerate(roles)}
    devices = {names[key]: dict(guess=role, confirmed_role=role if key in confirmed else None, model=MODEL,
                                hardware_class='generic_tracker') for key, role in roles.items()}
    devices['LHR-ABCDEFA0'] = dict(guess='head', model='Index HMD', hardware_class='hmd')
    devices['LHR-ABCDEFA1'] = dict(guess='left hand', model='Knuckles Left', hardware_class='controller')
    changes = [(0, name, 'tracking') for name in devices]
    for i, (key, duration) in enumerate(events):
        changes += [(i * 10 + 1, names[key], 'lost'), (i * 10 + 1 + duration, names[key], 'tracking')]
    replay = dict(driver_log.breakdown([], changes), recording_offset_s=0)
    evidence = [dict(kind='jump', device=names[key], start_s=5., end_s=5.1, distance_m=1.) for key in jumps]
    activity = dict(duration_s=300., clips=[dict(start_s=0, end_s=10, severity=60, evidence=evidence)] if evidence else [])
    radio = dict(devices={name: dict(missing_pct=.5 + i / 10, motion_measured=True,
                                     radio_exchange=dict(mean_loss_pct=1. + i))
                          for i, name in enumerate(devices)})
    body = dict(devices=devices)
    if layout == 'few':
        body['health'] = dict(min_units=4, devices={name: dict(
            model=MODEL, sensors=20, units=3, limit_mm=None, layout_mm=None, layout_max_mm=None, result=health.FEW)
            for name in names.values()})
    elif layout is not None:
        body['health'] = dict(min_units=4, devices={
            name: dict(model=MODEL, sensors=20, units=len(roles), limit_mm=.4, layout_mm=layout.get(key, .2),
                       layout_max_mm=.5, result=health.DIFFERS if layout.get(key, .2) >= .4 else health.IN_LINE)
            for key, name in names.items()})
    return names, body, radio, replay, activity


def test_context_puts_each_tracker_beside_the_others_and_its_other_side():
    names, body, radio, replay, activity = session(
        [('chest', 2.), ('chest', 2.5), ('lfoot', .5), ('chest', 1.5)], jumps=('rfoot', 'rfoot', 'lknee'))
    rows = health.context(body, radio, replay, activity)
    assert list(rows) == list(names.values())  # the headset and the controller are not trackers
    chest, left, right = (rows[names[key]] for key in ('chest', 'lfoot', 'rfoot'))
    assert (chest['dark_s'], chest['interruptions'], chest['worn_on']) == (6., 3, 'Possibly your chest')
    assert (left['dark_s'], left['interruptions'], left['worn_on']) == (.5, 1, 'Confirmed left foot')
    assert (right['dark_s'], right['interruptions'], right['jumps']) == (0., 0, 2)
    assert chest['others'] == dict(dark_s=0., jumps=0, missing_pct=pytest.approx(.8), exchange_pct=4.)
    assert left['others']['dark_s'] == 0. and right['others']['jumps'] == 0
    assert (left['other'], right['other'], chest['other']) == (names['rfoot'], names['lfoot'], None)
    assert rows[names['lknee']]['other'] == names['rknee'] and rows[names['waist']]['other'] is None
    assert left['missing_pct'] == pytest.approx(.7) and left['exchange_pct'] == 3.
    assert [name for name, row in rows.items() if row['more']] == [names['chest']]
    assert health.time_cell(chest) == '6 seconds in 3 interruptions' and health.time_cell(right) == 'None'
    assert health.time_cell(left) == '500 milliseconds in 1 interruption'
    assert health.other_cell(rows, names['lfoot']) == 'Right foot: none'
    assert health.other_cell(rows, names['rfoot']) == 'Left foot: 500 milliseconds in 1 interruption'
    assert health.other_cell(rows, names['chest']) == '-'
    assert health.context_note(rows) == (
        f"One tracker lost tracking more than the others: possibly your chest ({names['chest']}), "
        '6 seconds in 3 interruptions. Most of your other trackers lost none. Where it is worn can explain this.')


def test_where_a_tracker_is_worn_never_becomes_a_statement_about_the_unit():
    """A chest tracker that keeps losing the light has a normal layout, and the unusual unit lost nothing."""
    events = [('chest', 9.)] * 5
    names, body, radio, replay, activity = session(events, layout=dict(rfoot=.53))
    result, note, columns, cells, _ = health.view(body, radio, replay, activity)
    assert result.rating == 'Check' and result.device == names['rfoot']
    assert result.headline == 'Your right foot tracker differs from your other trackers of the same model.'
    assert names['chest'] not in result.headline + result.meaning + result.attempt
    assert note.startswith('One tracker lost tracking more than the others') and note.endswith(health.PLACE)
    assert cells[0][0] == names['rfoot'] and cells[0][2] == 'Differs from the others (0.53 mm)'
    chest = next(row for row in cells if row[0] == names['chest'])
    assert chest[2] == 'In line (0.20 mm)' and chest[3] == '45 seconds in 5 interruptions'
    # Without the unusual unit the verdict stays good, however the chest tracker did.
    names, body, radio, replay, activity = session(events, layout={})
    result, note, *_ = health.view(body, radio, replay, activity)
    assert (result.rating, result.device) == ('Good', '')
    assert result.headline == 'The stored sensor layouts of your 6 VIVE Tracker 3.0 MV trackers agree.'
    assert 'One tracker lost tracking more' in note
    # And with too few trackers to compare, the place is all there is to say.
    names, body, radio, replay, activity = session(events, roles=dict(chest='chest', a='foot', b='foot'), layout='few')
    result, note, _, cells, _ = health.view(body, radio, replay, activity)
    assert (result.rating, result.device) == ('Not enough data', '')
    assert result.headline == 'Not enough same-model trackers to compare.'
    assert 'One tracker lost tracking more' in note
    assert {row[2] for row in cells} == {'Not compared: fewer than 4 of this model'}
    # A report from before the check shows the place numbers all the same.
    result, note, _, cells, _ = health.view(dict(devices=body['devices']), radio, replay, activity)
    assert result is health.NOT_MEASURED and 'One tracker lost tracking more' in note
    assert {row[2] for row in cells} == {'Not measured'}


def test_several_trackers_with_more_interruptions_name_nobody():
    names, body, radio, replay, activity = session(
        [('chest', 4.), ('waist', 5.)], roles=dict(WORN, lelbow='left elbow', relbow='right elbow'))
    note = health.context_note(health.context(body, radio, replay, activity))
    assert note == '2 trackers lost tracking more than the others. Where they are worn can explain this.'
    quiet = session([('chest', 1.)])
    assert health.context_note(health.context(*quiet[1:])) == ''  # a short single interruption is not worth a sentence
    even = session([(key, 3.) for key in WORN])
    assert health.context_note(health.context(*even[1:])) == ''  # everybody alike: nobody stands out


def test_two_feet_without_a_known_side_are_each_other_s_other_side():
    names, body, radio, replay, activity = session(
        [('a', 3.)], roles=dict(a='foot', b='foot', waist='waist'), confirmed=())
    rows = health.context(body, radio, replay, activity)
    assert (rows[names['a']]['other'], rows[names['b']]['other']) == (names['b'], names['a'])
    assert health.other_cell(rows, names['b']) == 'Other foot: 3 seconds in 1 interruption'
    assert rows[names['a']]['worn_on'] == 'Possibly your foot'
    # Three trackers guessed on feet have no single other side.
    _, body, *rest = session(roles=dict(a='foot', b='foot', c='foot'), confirmed=())
    assert all(row['other'] is None for row in health.context(body, *rest).values())


def test_a_tracker_that_did_not_move_is_no_yardstick():
    names, body, radio, replay, activity = session([('chest', 3.)], roles=dict(WORN, spare='static / not worn'))
    rows = health.context(body, radio, replay, activity)
    spare = rows[names['spare']]
    assert (spare['worn'], spare['worn_on'], spare['more']) == (False, 'Did not move', False)
    assert rows[names['chest']]['others']['missing_pct'] == pytest.approx(.8)  # the same as without the spare
    assert names['spare'] in [row[0] for row in health.view(body, radio, replay, activity)[3]]


@pytest.mark.parametrize('events', [[(0, 'lost')], [(0, 'tracking'), (5, 'disconnected')], []])
def test_a_tracker_without_tracking_or_gone_has_no_time_and_is_no_yardstick(events):
    """The loss list leaves these out. No losses must not read as "None", as if it had tracked all along."""
    from walkthrough import driver_log

    names, body, radio, _, activity = session(layout=dict(rfoot=.53))
    gone = names['rfoot']
    changes = [(0, name, 'tracking') for name in names.values() if name != gone]
    changes += [(t, gone, state) for t, state in events]
    replay = dict(driver_log.breakdown([], changes), recording_offset_s=0)
    rows = health.context(body, radio, replay, activity)
    assert rows[gone]['dark_s'] is None and rows[gone]['interruptions'] is None and not rows[gone]['more']
    assert all(row['dark_s'] == 0 for name, row in rows.items() if name != gone)
    assert health.time_cell(rows[gone]) == 'Not measured'
    verdict, *_ = health.view(body, radio, replay, activity)
    assert verdict.device == gone and 'tracks' not in verdict.meaning


def test_a_pause_of_a_tenth_of_a_second_does_not_hide_the_numbers():
    from walkthrough import driver_log

    names, body, radio, _, activity = session(layout=dict(rfoot=.53))
    changes = [(0, name, 'tracking') for name in names.values()]
    for away, known in ((.12, True), (2., False)):
        states = changes + [(5, names['rfoot'], 'disconnected'), (5 + away, names['rfoot'], 'tracking')]
        replay = dict(driver_log.breakdown([], states), recording_offset_s=0)
        assert (health.context(body, radio, replay, activity)[names['rfoot']]['dark_s'] is not None) == known


def test_the_jumps_are_counted_as_on_home():
    from test_jump_verdict import row
    from walkthrough import jumps

    names, body, radio, replay, activity = session()
    small, large = [(float(i), .06) for i in range(1, 31)], [(60. + i, .2) for i in range(25)]
    replay['jumps'] = dict(jump_m=.05, devices={names['rfoot']: row(small + large), names['lfoot']: row([], [(9., 1.)])})
    marks = [*jumps.events(replay), dict(kind='jump', device=names['chest'], start_s=5., end_s=5.1, distance_m=1.)]
    activity['clips'] = [dict(start_s=0, end_s=100, severity=60, evidence=marks)]
    assert sum(mark['device'] == names['rfoot'] for mark in marks) == 20  # the timeline marks the largest ones only
    assert 'Your right foot jumped 55 times in the replay' in health.v.overview(
        body, dict(replay=replay), activity, None).headline
    rows = health.context(body, radio, replay, activity)
    assert {key: rows[names[key]]['jumps'] for key in WORN} == dict.fromkeys(WORN, 0) | dict(rfoot=55)
    _, _, columns, cells, _ = health.view(body, radio, replay, activity)
    assert next(line for line in cells if line[0] == names['rfoot'])[columns.index('Position jumps')] == '55'
    # An older report has only the marks of its timeline.
    del replay['jumps']
    assert health.context(body, radio, replay, activity)[names['rfoot']]['jumps'] == 20


def test_context_without_the_numbers_says_not_measured():
    names, body, radio, replay, activity = session([('chest', 3.)])
    for rows in (health.context(body), health.context(body, None, {}, None), health.context(body, {}, [], 'x')):
        assert all(row['dark_s'] is None and row['jumps'] is None and row['missing_pct'] is None
                   and row['exchange_pct'] is None and not row['more'] and row['others'] == {}
                   for row in rows.values())
        assert health.time_cell(rows[names['chest']]) == 'Not measured' and health.context_note(rows) == ''
    _, _, columns, cells, usual = health.view(body)
    assert usual == ''
    assert 'Failed radio exchanges' not in columns and len(columns) == len(cells[0]) == 7
    assert cells[0][3:6] == ['Not measured'] * 3
    _, _, columns, cells, usual = health.view(body, radio, replay, activity)
    assert usual == ('Typical for your 6 worn trackers: time without tracking none, position jumps 0, '
                     'missing motion samples 0.75%, failed radio exchanges 3.5%.')
    assert columns[6] == 'Failed radio exchanges' and len(cells[0]) == 8 and cells[0][5:7] == ['0.5%', '1%']
    # Interruption times that do not add up are not counted at all.
    replay['losses'][0]['recording_s'] = 99
    assert health.context(body, radio, replay, activity)[names['chest']]['dark_s'] is None
    # Receiver readings are missing for one tracker only.
    del radio['devices'][names['waist']]
    rows = health.context(body, radio, None, activity)
    assert rows[names['waist']]['missing_pct'] is None and rows[names['chest']]['missing_pct'] == .5
    radio['devices'][names['chest']] = dict(missing_pct=3., motion_measured=False)
    assert health.context(body, radio)[names['chest']]['missing_pct'] is None
    for odd in (None, {}, dict(devices=None), dict(devices={serial(1): None}), dict(devices={serial(1): {}})):
        health.view(odd)


BANNED = ('broken', 'faulty', 'defect', 'damaged', 'dead', 'dying', 'failing', 'worn out', 'bad tracker',
          'hardware fault', 'buy', 'new one', 'replace', 'warranty', 'refund', 'return it', 'send it back',
          'is the cause', 'proves', 'proof', 'definitely', 'certainly', 'guarantee', 'wrong', 'light fit',
          'times worse')


def every_text():
    """Each sentence the health check can show, in the app, the saved report and the help."""
    from walkthrough import findings, glossary

    texts = [health.SWAP, health.SCOPE, health.CONTEXT, health.UNIT, health.PLACE, health.PLACES, health.STILL,
             health.NOT_MEASURED.headline, health.NOT_MEASURED.meaning, health.NOT_MEASURED.attempt]
    events = [('chest', 9.)] * 3
    cases = [session(events, layout=dict(rfoot=.53)), session(events, layout=dict(chest=.6), confirmed=()),
             session(events, layout={}), session(events, layout='few'), session(events),
             session([('chest', 4.), ('waist', 5.)], layout=dict(rfoot=.5, lfoot=.6))]
    _, several, *_ = cases[-1]
    for row in several['health']['devices'].values():
        if row['result'] == health.DIFFERS:
            row['result'] = health.SEVERAL
    _, unmeasured, *_ = session(events, layout='few')
    for row in unmeasured['health']['devices'].values():
        row.update(model='Tundra Tracker', units=6, result=health.NO_LIMIT)
    cases.append((None, unmeasured, None, None, None))
    for _, body, radio, replay, activity in cases:
        result, note, columns, cells, usual = health.view(body, radio, replay, activity)
        texts += [usual, result.headline, result.meaning, result.attempt, note, *columns, *(cell for row in cells for cell in row)]
        texts.append(health.section(body))
        if row := findings.tracker_health(body):
            texts += [row.source, row.observation, row.test]
    texts += [glossary.DEFINITIONS[term] for term in
              ('Tracker health', 'Stored sensor layout', 'Swap test', 'Position jump', 'Other side')]
    return [text for text in texts if text]


def test_no_blame_and_no_shopping_words():
    texts = every_text()
    assert len(texts) > 150
    for text in texts:
        plain = text.lower().replace('worn on', '').replace('not worn', '')
        assert not [word for word in BANNED if word in plain], text
        assert 'LHB-' not in text and 'worse' not in plain
    headlines = {health.view(*case[1:])[0].headline for case in (
        session(layout=dict(rfoot=.53)), session(layout={}), session(layout='few'), session())}
    assert headlines == {
        'Your right foot tracker differs from your other trackers of the same model.',
        'The stored sensor layouts of your 6 VIVE Tracker 3.0 MV trackers agree.',
        'Not enough same-model trackers to compare.', 'Tracker health was not measured in this report.'}


def test_the_next_step_for_a_unit_that_differs_is_the_swap_test():
    names, body, *rest = session(layout=dict(chest=.61), confirmed=())
    result = health.layout_verdict(body)
    assert result.headline == f"{names['chest']} differs from your other trackers of the same model."
    assert result.meaning == (
        'The sensor layouts stored in your 5 other VIVE Tracker 3.0 MV trackers agree to within 0.20 mm. '
        'This one is 0.61 mm away from them. The stored layout belongs to the tracker, so this stays with it '
        'wherever you wear it. It may be a different build, or its stored layout may be slightly off, '
        'which can make its position less exact.')
    assert result.attempt == health.SWAP == (
        'For one song, wear it where one of your other trackers was, and that one in its place. '
        'If what you noticed in VR moves with this tracker, that points at the tracker. '
        'If it stays on the same body part, that points at where you wear it.')
    # A guessed placement is not stated as a fact: the headline keeps the name the report has.
    assert 'chest' not in result.headline
    assert health.millimetres(.3999) == '0.39 mm' and health.millimetres(.4) == '0.40 mm'
    assert health.millimetres(.2401, up=True) == '0.25 mm' and health.millimetres(.25, up=True) == '0.25 mm'


def test_one_finding_row_only_when_trackers_were_compared():
    from walkthrough import findings

    def rows(body):  # a report without driver logs
        driver = dict(replay=None, current=None, previous=None, origin_one_keyframe=[])
        return findings.summarize(body, {}, dict(bases={}), dict(pairs=[]), driver, plain=True)

    names, body, *_ = session(layout=dict(rfoot=.53))
    before = rows(dict(devices=body['devices']))
    found = rows(body)
    assert len(found) == len(before) + 1
    row, who, link = found[0]  # worth checking comes first
    assert (row.state, row.source, row.device) == ('Worth checking', 'Tracker health, whole recording', names['rfoot'])
    assert row.observation.startswith('Your right foot tracker differs from your other trackers of the same model. ')
    assert row.test == health.SWAP and row.target == 'body_roles.html#health'
    assert who == f"{names['rfoot']} (right foot, confirmed)" and link == 'body_roles.html#role-3'
    _, fine, *_ = session(layout={})
    row, who, link = rows(fine)[-1]
    assert (row.state, row.device, who, link) == ('No issue detected', '', '', None)
    assert row.observation.startswith('The stored sensor layouts of your 6 VIVE Tracker 3.0 MV trackers agree.')
    for silent in (session(layout='few')[1], session()[1], dict(devices={})):
        assert len(rows(silent)) == len(before)
        assert not any(row.source == health.SOURCE for row, _, _ in rows(silent))


def test_help_explains_the_new_words_and_leaves_ordinary_sentences_alone():
    from walkthrough import glossary

    for phrase, term in (('Stored sensor layout', 'Stored sensor layout'), ('Position jumps', 'Position jump'),
                         ('Other side', 'Other side'),
                         ('Check tracker health', 'Tracker health'), (health.SOURCE, 'Tracker health')):
        assert term in glossary.terms(phrase), phrase
    assert 'Swap test' in glossary.terms('The swap test tells the tracker from the place.')
    for ordinary in ('Jump to the moment', 'Show on timeline', 'Check tracker placement', 'Health'):
        assert not {'Position jump', 'Tracker health', 'Other side'} & set(glossary.terms(ordinary))
    # What a tracker is gets explained at its own label only. The word is in nearly every sentence.
    assert not glossary.tooltip('Your left foot tracker and your waist tracker were put down.')
    assert all(glossary.DEFINITIONS['Tracker'] in glossary.tooltip(label) for label in ('Tracker', 'Trackers'))
    # The words of a headline lead to what they mean.
    assert glossary.terms('Your right foot jumped by 23 cm.') == ('Position jump',)
    assert glossary.terms('Your right foot froze for 1.8 seconds.') == ('Freeze',)
    assert all(term in glossary.GROUPS['Body measurements, maps and statistics'] for term in
               ('Tracker health', 'Stored sensor layout', 'Swap test', 'Position jump', 'Other side'))
    assert not [copy for copy in glossary.DEFINITIONS.items() if 'sister' in ' '.join(copy).lower()]
    assert len(glossary.GROUPS) == 5


def test_guides_name_the_page_and_the_rule():
    from pathlib import Path

    from walkthrough import glossary

    docs = Path(__file__).resolve().parents[1] / 'docs'
    guide = (docs / 'diagnostics.md').read_text(encoding='utf-8')
    assert '**Trackers > More detail > Health**' in guide and '## Is one tracker different from the rest?' in guide
    assert f'{health.LIMITS_MM["VIVE Tracker 3.0 MV"]:.2f} mm or more' in guide and '**four or more**' in guide
    assert health.MIN_UNITS == 4
    for name in ('desktop-app.md', 'reports.md', 'mcp.md'):
        assert 'diagnostics.md#is-one-tracker-different-from-the-rest' in (docs / name).read_text(encoding='utf-8')
    # Only models with a limit are judged. The short descriptions say so too, not just the long one.
    assert list(health.LIMITS_MM) == ['VIVE Tracker 3.0 MV']
    for name in ('desktop-app.md', 'reports.md'):
        text = (docs / name).read_text(encoding='utf-8')
        assert 'four or more VIVE Tracker 3.0' in text and 'trackers of one model' not in text
    # The page itself cannot tell the tracker from the place. Only the swap test can, so nothing promises more.
    for name in ('desktop-app.md', 'diagnostics.md'):
        text = ' '.join((docs / name).read_text(encoding='utf-8').split())
        assert 'how to test whether the trouble is the tracker or where you wear it' in text
    assert 'swap test' in glossary.DEFINITIONS['Tracker health']
    for text in (guide.split('## Is one tracker different from the rest?')[1].split('## Laser timing')[0],):
        assert not [word for word in BANNED if word in text.lower().replace('worn on', '')]
