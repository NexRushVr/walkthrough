"""The second tracker of a pair: openhouse uses it, and SteamVR never gets it. Synthetic data only."""

import json
import re

import numpy as np
import pytest

from test_driver_sidecar import event, pose, write
from worn_fixture import FOOT, FOOT2, WAIST, Scene
from walkthrough import anonymize, cli, compare, driver_sidecar as ds, findings, health, jumps, verdicts as v, wear

SECOND = 'LHR-ABCDEF22'
START, LENGTH = 100., 90.
PAIR = json.dumps(dict(connected=True, mode='shadow', pair=[WAIST, SECOND], source=WAIST, t=START + 1), separators=(',', ':'))


def live_log(folder, scene, *, second=0, rows=(), end=LENGTH):
    """What the driver gave SteamVR: every tracker stands still, and the second one is never connected."""
    lines = [pose(START + i / 10, name, (.3 * k, 1, 0), connected=second if name == SECOND else 1,
                  valid=second if name == SECOND else 1, result=200)
             for i in range(round(end * 10)) for k, name in enumerate(scene.names)
             if name != SECOND or second is not None]
    return write(folder / 'recording.driver.jsonl.gz', [*lines, *rows])


def built(folder, *, log=None, no_trace=False, **options):
    """The pages of a recording in which the second tracker jumps, is lost, disconnects and fits the same place."""
    folder.mkdir()
    scene = Scene(LENGTH)
    i = scene.names.index(WAIST)
    for name in ('pos', 'quat', 'kind', 'motion'):
        a = getattr(scene, name)
        setattr(scene, name, np.concatenate([a, a[:, i:i + 1]], 1))
    scene.names.append(SECOND)
    scene.offset = np.append(scene.offset, scene.offset[i])
    scene.dark(SECOND, 30, 33).dark(FOOT, 50, 50.6)
    cache = scene.cache(folder / 'cache.npz')
    with np.load(cache) as saved:
        arrays = dict(saved)
    states = json.loads(str(arrays['states'])) + [[START + 70, SECOND, 'disconnected'], [START + 76, SECOND, 'tracking']]
    arrays['states'] = json.dumps(sorted(states, key=lambda row: row[0]))
    arrays['jumps'] = json.dumps({SECOND: dict(jumps=[[60., .4], [80., .2]], freezes=[[59., 1.]], path=[], path_jump_s=0.)})
    if no_trace:
        arrays['states'] = json.dumps([row for row in states if row[1] != SECOND])
        arrays['jumps'] = '{}'
        arrays['kind'][:, -1] = 0
        arrays['seen'][:, -1, 0] = 1
    np.savez_compressed(cache, **arrays)
    (folder / 'stdout.jsonl').write_text('')
    out = folder / 'out'
    out.mkdir()
    sidecar = live_log(folder, scene, **options) if log is not False else None
    cli._render_reports(cache, out, sidecar, None, lambda *_: None, stdout=folder / 'stdout.jsonl')
    return out


def data(out, stem):
    return json.loads((out / f'{stem}.json').read_bytes())


def text(out, page):
    return re.sub(r'\s+', ' ', re.sub(r'<[^>]+>', ' ', (out / page).read_text(encoding='utf-8')))


def answer(out):
    return v.overview(data(out, 'body_roles'), data(out, 'driver_log'), data(out, 'timeline'), None)


@pytest.fixture(scope='module')
def pair(tmp_path_factory):
    return built(tmp_path_factory.mktemp('pair') / 'with', rows=[PAIR])


def test_without_the_live_log_it_counts_like_every_tracker(tmp_path):
    out = built(tmp_path / 'without', log=False)
    result = answer(out)
    assert result.device == SECOND and f'{SECOND} also jumped' in result.also and f'{SECOND} disconnected' in result.warning
    assert v.trackers(data(out, 'body_roles')).headline == f'{WAIST} and {SECOND} both fit waist.'


def test_nothing_about_it_is_a_finding(pair):
    driver, body = data(pair, 'driver_log'), data(pair, 'body_roles')
    assert driver['while_recording']['not_received'] == [dict(device=SECOND, main=WAIST)]
    assert driver['replay']['not_received'] == [SECOND] and body['devices'][SECOND]['not_received'] is True
    result = answer(pair)
    assert result.device == FOOT and 'lost tracking for 600 milliseconds' in result.headline
    assert SECOND not in f'{result.headline} {result.meaning} {result.also} {result.warning} {result.left_out}'
    assert v.trackers(body).headline != f'{WAIST} and {SECOND} both fit waist.' and 'duplicate' not in text(pair, 'body_roles.html')
    assert not any(e.get('device') == SECOND and e['kind'] in ('loss', 'jump', 'freeze', 'disconnect')
                   for clip in data(pair, 'timeline')['clips'] for e in clip['evidence'])
    row = health.context(body, None, driver['replay'], data(pair, 'timeline'))[SECOND]
    assert row['jumps'] is None and row['interruptions'] is None  # not measured, which is not the same as none


def test_details_say_it_once_and_quietly(pair):
    line = (f'openhouse used it as the second tracker of a pair with {WAIST}. SteamVR did not get this tracker while you recorded. '
            'So its jumps and interruptions are left out.')
    assert text(pair, 'index.html').count('SteamVR did not get this tracker') == 1 and line in text(pair, 'index.html')
    found = [row for row in findings.while_recording(data(pair, 'driver_log')) if row.device == SECOND]
    assert [(row.observation, row.test, row.state) for row in found] == [(line, 'Nothing to do.', findings.CLEAR)]
    assert 'No, SteamVR did not get it' in text(pair, 'driver_log.html')  # the interruption stays in the table


@pytest.mark.parametrize('second', [0, None])
def test_second_tracker_with_no_trace_gets_an_explanation_not_an_alarm(tmp_path, second):
    out = built(tmp_path / 'missing', rows=[PAIR], no_trace=True, second=second)
    driver = data(out, 'driver_log')
    assert [r['device'] for r in driver['replay']['no_position']] == [SECOND]
    assert SECOND not in v.never_tracked(driver['replay'])
    assert answer(out).device == FOOT
    line, = [row for row in findings.while_recording(driver) if row.device == SECOND]
    assert line.state == findings.CLEAR and 'got no position' in line.observation and WAIST in line.observation
    assert text(out, 'index.html').count('got no position') == 1


def test_a_log_without_the_pair_does_not_speak_of_one(tmp_path):
    out = built(tmp_path / 'off')
    live = data(out, 'driver_log')['while_recording']
    assert live['not_received'] == [dict(device=SECOND, main=None)]
    assert ds.unseen(live['not_received'][0]).startswith('SteamVR did not get this tracker while you recorded.')


@pytest.mark.parametrize('options', [dict(second=1), dict(end=40.)])
def test_one_that_steamvr_got_or_may_have_got_counts(tmp_path, options):
    out = built(tmp_path / 'on', rows=[PAIR], **options)
    assert 'not_received' not in data(out, 'driver_log')['while_recording'] and answer(out).device == SECOND


def test_a_comparison_still_measures_it(pair):
    section = data(pair, 'driver_log')['replay']
    assert not wear.measured(section, SECOND)
    assert SECOND not in jumps.devices(section) and SECOND in jumps.devices(section, every=True)
