"""Shortcuts for recordings with millions of rows. They may change the time an analysis takes and nothing else."""

from collections import Counter
import json
from pathlib import Path
import random
import shutil
import sys

import numpy as np
import pytest

import test_body_names
from test_battery import published, session  # noqa: F401 (a fixture: the synthetic session with battery reports)
from test_jumps import FOOT, HAND, START, row
from worn_fixture import Scene
from walkthrough import body_names, cli, driver_sidecar, extract, jumps, replay, saved, wear
from walkthrough.report import DATA_STEMS


class PlainPath(jumps._Path):
    """The rule step by step, as the driver log reader takes them: no step is left out because it would do nothing."""

    def pose(self, t, state, when, x, y, z, vx, vy, vz):
        self.step(t, when, x, y, z, vx, vy, vz)
        self.settle(t)
        self.recent.append((t, x, y, z))
        if self.due is not None and t >= self.due[0]:
            self.draw()
        if state == driver_sidecar.COASTING and vx * vx + vy * vy + vz * vz < jumps.STILL_MPS ** 2:
            if self.still is None:
                self.still = t
        elif self.still is not None:
            self.thawed(t)


def plain(rows):
    tracks = {}
    for item in rows:
        track = tracks.setdefault(item['serial'], PlainPath())
        state = jumps.STATES.get(item['state'], driver_sidecar.STARTING)
        track.heard(item['t'])
        if state <= driver_sidecar.COASTING and not item['valid']:
            state = driver_sidecar.STARTING
        if state != track.state:
            track.enter(state, item['t'])
        if state <= driver_sidecar.COASTING:
            track.pose(item['t'], state, item['pt'] if item['valid'] else item['t'], *item['position'], *item['velocity'])
        else:
            track.leave_poses()
    watch = jumps.Watch()
    watch.tracks = tracks
    return watch.result(START)


def wild(seed):
    """Rows with everything the rule has to notice: steps, glides, stops, lost tracking, silences and a clock that jumps."""
    rng = random.Random(seed)
    rows, place, clock = [], {FOOT: [0., 1., 0.], HAND: [2., 1., 0.]}, START
    state, left = dict.fromkeys(place, 'tracking'), dict.fromkeys(place, 0)
    for _ in range(9000):
        clock += .005 if rng.random() > .002 else rng.choice([.3, .6, 2., -.2, -1., 0.])
        serial = rng.choice([FOOT, HAND])
        if not left[serial]:
            state[serial] = rng.choice(['tracking'] * 6 + ['coasting'] * 3 + ['lost', 'disconnected', 'uninitialized'])
            left[serial] = rng.randrange(20, 300)
        left[serial] -= 1
        if rng.random() < .01:
            place[serial] = [value + rng.gauss(0, .15) for value in place[serial]]
        still = state[serial] == 'coasting' and rng.random() < .999
        speed = [0. if still else rng.gauss(0, .3) for _ in range(3)]
        place[serial] = [value + .01 * v for value, v in zip(place[serial], speed)]
        rows.append(row(round(clock, 6), [round(value, 6) for value in place[serial]], [round(v, 5) for v in speed],
                        state[serial], serial=serial, valid=int(state[serial] in ('tracking', 'coasting') and rng.random() > .001)))
    return rows


@pytest.mark.parametrize('seed', range(6))
def test_the_quick_way_through_a_row_finds_what_the_whole_rule_finds(tmp_path, seed):
    rows = wild(seed)
    trace = tmp_path / 'trace.jsonl'
    trace.write_text(''.join(json.dumps(item, separators=(',', ':')) + '\n' for item in rows), encoding='utf-8')
    watch = jumps.Watch()
    extract.read_poses(trace, START, [FOOT, HAND], 700, watch=watch)
    result = watch.result(START)
    assert result == plain(rows)
    assert all(found['jumps'] and found['freezes'] and found['path'] for found in result.values()), 'the rows show nothing'


@pytest.mark.parametrize('lacks', [('battery', 'jumps'), ('jumps',)])
def test_an_analysis_of_an_older_version_is_completed_once(session, tmp_path, monkeypatch, lacks):  # noqa: F811
    """Beta 12 saved neither battery reports nor jumps. Reading 55 minutes of poses for them at every opening takes
    most of a minute, so what was found is saved with the analysis."""
    source, tool = session
    # The stand-in for lhtool jumps back by 29 cm every three seconds. With its speed in the trace that can be measured.
    tool.write_text(tool.read_text(encoding='utf-8').replace("'valid': True", "'valid': True, 'velocity': [.1, 0, 0]"), encoding='utf-8')
    options = dict(lhtool=tool, scratch_dir=tmp_path)
    fresh = cli.run_all(source, tmp_path / 'fresh', no_cache=True, **options).out
    build = extract.build
    renamed = tmp_path / 'elsewhere' / 'my dance.lhraw'  # the same recording can have another name by then
    renamed.parent.mkdir()
    shutil.copyfile(source, renamed)
    shutil.copyfile(source.with_name('roommap.json'), renamed.with_name('roommap.json'))

    def older(*args, **kwargs):
        cache = build(*args, **kwargs)
        with np.load(cache, allow_pickle=False) as arrays:
            data = {name: arrays[name] for name in arrays.files if name not in lacks}
        np.savez_compressed(cache, **data)
        return cache

    with monkeypatch.context() as patch:
        patch.setattr(extract, 'build', older)
        cli.run_all(source, tmp_path / 'old', **options)
    monkeypatch.setattr(replay, 'run', lambda *args, **kwargs: pytest.fail('unexpected replay'))
    opened, real = [], replay.open_text
    for module in (replay, extract, jumps):
        monkeypatch.setattr(module, 'open_text', lambda path: opened.append(path.name) or real(path))
    for out, times in (('again', 1), ('third', 0)):
        stages = []
        opened.clear()
        result = cli.run_all(renamed, tmp_path / out, on_progress=lambda label, _: stages.append(label), **options)
        assert opened.count('trace.jsonl') == times  # for the jumps and for the check before a save together
        assert ('Looking for jumps' in stages, 'Reading battery reports' in stages) == (bool(times), bool(times) and len(lacks) == 2)
        assert published(result.out)['battery'] == published(fresh)['battery']
        assert published(result.out)['recording'] == 'my dance'
        assert driver_page(result.out)['jumps'] == driver_page(fresh)['jumps']
        assert [found['jumps'] for found in driver_page(fresh)['jumps']['devices'].values()] == [9, 9]
    entry, = saved.location().iterdir()
    with np.load(entry / 'cache.npz', allow_pickle=False) as arrays:
        assert {'battery', 'jumps', 'pos', 'info'} <= set(arrays.files)


def driver_page(out):
    return json.loads((out / 'driver_log.json').read_bytes())['replay']


@pytest.mark.parametrize('build, key', [
    (('1.0.5', '61cab65', False, '-61cab65'), 'e99eef4c17404ed500af658ed3a03a6d6d9659b4c3f3d532ec71b39600dda172'),
    (('1.0.5', None, False, ''), '7957e687e1080c4476c19ea88eaf60766dd244d97f4310bdea8db1523deac4c1'),
    (('1.0.4', 'abc1234', True, '-abc1234-dirty'), '7375287d5f25e4c97f3491855d73f05a8c051be4347d9be3864782931f1b09cb')])
def test_analyses_that_beta_12_saved_are_found(monkeypatch, tmp_path, build, key):
    """The keys were made by beta 12. If they change, every recording is replayed again when it is opened, which takes
    about as long as the recording itself. When that is wanted, because older analyses would be wrong, raise
    saved.ANALYSIS_VERSION and make new keys here. With SteamVR's size corrections the key is another one on purpose."""
    monkeypatch.setattr(replay, 'lhtool_build', lambda tool: replay.Build(*build))
    assert saved.replay_key('a' * 64, 'b' * 64, tmp_path / 'lhtool.exe', 'c' * 64, replay.FULL_OPTIONS, False) == key


@pytest.mark.parametrize('part', ['body parts', 'worn time'])
def test_cancel_is_looked_at_all_the_way_through_the_long_parts(part):
    """In 55 minutes of recording each of these takes seconds. Cancel must not wait for the end of it."""
    if part == 'body parts':
        info, arrays = test_body_names.session(600)
        work = lambda: body_names.recognize(info, arrays)  # noqa: E731
    else:
        scene = Scene(300)
        info, arrays = scene.info, scene.arrays
        work = lambda: wear.measure(info, arrays, 300.)  # noqa: E731
    looks = []

    def cancel():
        looks.append(True)
        return len(looks) == 5

    token = replay.worker_cancel.set(cancel)
    try:
        with pytest.raises(replay.RunCancelled):
            work()
    finally:
        replay.worker_cancel.reset(token)


def test_cancel_is_looked_at_in_every_step_that_grows_with_the_recording(session, tmp_path):  # noqa: F811
    """A step without a look can keep Cancel waiting for seconds when the recording is 55 minutes long."""
    source, tool = session
    looks = Counter()

    def cancel():
        frame = sys._getframe(1)
        while frame.f_code.co_name in ('check_cancel', 'interruptible', '<genexpr>'):
            frame = frame.f_back
        looks[Path(frame.f_code.co_filename).stem, frame.f_code.co_name] += 1
        return False

    token = replay.worker_cancel.set(cancel)
    try:
        cli.run_all(source, tmp_path / 'report', lhtool=tool, scratch_dir=tmp_path)
    finally:
        replay.worker_cancel.reset(token)
    devices, stations = 2, 1
    assert looks['loss_map', 'analyze'] >= devices
    assert looks['occlusion_map', 'base_rows'] >= devices * stations + 1  # and once for the places in the room
    assert looks['driver_log', 'replay_rows'] and looks['extract', 'select_room']
    assert looks['cli', '_render_reports'] >= 2 + 2 * len(DATA_STEMS) + len(cli.PAGES)
