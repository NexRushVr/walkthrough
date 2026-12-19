"""Cross-check the report against the events and measurements it summarizes."""

import json

import numpy as np
import pytest

from walkthrough import anonymize, demo, driver_log, timeline, timeline_page, verdicts as v
from walkthrough.room3d import pack_reflections


def test_private_placement_never_reaches_shared_reports(tmp_path, monkeypatch):
    diagnostics = demo._diagnostics

    def inject(root, info, *args):
        result = diagnostics(root, info, *args)
        info['metadata'][-1]['confirmed_role'] = r'D:\zqprivate\placement'
        return result

    monkeypatch.setattr(demo, '_diagnostics', inject)
    # A fresh run: a saved analysis from another test would skip the injected placement.
    out = demo.run(tmp_path / 'report', scratch_dir=tmp_path, no_cache=True).out
    leaks = []
    for export in (1, 2):
        if export == 2:
            anonymize.apply(out, {}, shared_recording='Shared session')
        body = json.loads((out / 'body_roles.json').read_bytes())
        replay = json.loads((out / 'driver_log.json').read_bytes())['replay']
        result = v.tracking(replay, body)
        leaks.extend((export, path.name) for path in out.iterdir()
                     if 'zqprivate' in path.read_text(encoding='utf-8').lower())
        if not result.headline.startswith('Tracker ') or result.placement != 'Placement unknown':
            leaks.append((export, 'Home'))
    assert not leaks


def test_placement_fields_are_typed_before_redaction():
    private = r'D:\zqprivate'
    row = dict(confirmed_role=None, guess=private, thirds=[private], alternatives=[[private, .4]])
    data = dict(devices={'A': row}, roles={'other': dict(devices={'A': private})},
                losses=dict(placed=[dict(device='A', role=private)]))
    shared = anonymize.apply(None, {'A': 'Tracker 1'}, data=data)
    assert 'zqprivate' not in json.dumps(shared)
    assert shared['devices']['Tracker 1']['guess'] == 'unknown'


def replay(*changes, log=()):
    return dict(driver_log.breakdown(log, [(0, 'A', 'tracking'), *changes]), recording_offset_s=0)


def activity(*events):
    return dict(duration_s=6, devices={'A': dict(bins=[dict(activity='still')])},
                clips=timeline.suggestions(events, 6))


def test_incomplete_replay_cannot_clear_tracking_or_timeline():
    section = replay((1, 'A', 'lost'), (5, 'A', 'tracking'))
    data = activity(*timeline.problems(section, 6))
    section['losses'].clear()
    for stream, clips in ((section, data), (section, activity()), (replay(), data)):
        result = v.tracking(stream, activity=clips)
        assert result.rating == v.UNKNOWN
        assert v.timeline(clips, stream, result).rating == v.UNKNOWN


def test_unparsed_rejection_cannot_clear_timeline():
    section = replay(log=[(1, 'A', driver_log.MARKER)])
    assert not section['rejections']['counts_match']
    data = activity(*timeline.problems(section, 6))
    assert not data['clips']
    assert timeline.unplaced(section) == 1
    assert v.timeline(data, section, v.tracking(section)).rating == v.UNKNOWN


def test_recovery_disagrees_with_transition_or_clip():
    section = replay((1, 'A', 'lost'), (5, 'A', 'tracking'))
    data = activity(*timeline.problems(section, 6))
    data['clips'][0]['evidence'][0]['duration_s'] = .5
    assert v.tracking(section, activity=data).rating == v.UNKNOWN
    section['losses'][0].update(duration_s=.5, end_s=1.5)
    assert v.tracking(section).rating == v.UNKNOWN


@pytest.mark.parametrize('check', ['placements', 'wireless', 'station', 'obstruction'])
def test_partial_measurements_cannot_pass(check):
    if check == 'placements':
        names = ['head', 'chest', 'waist', 'left hand', 'right hand', 'left knee',
                 'right knee', 'left elbow', 'right elbow', 'left foot', 'unknown']
        result = v.trackers(dict(devices={str(i): dict(guess=r) for i, r in enumerate(names)}))
    elif check == 'wireless':
        devices = {str(i): dict(radio_exchange=None) for i in range(10)}
        devices['0']['radio_exchange'] = dict(mean_loss_pct=0)
        result = v.wireless(dict(devices=devices))
    else:
        bases = dict(A=dict(devices=[dict(adjusted_expected=200, adjusted_seen=190)]),
                     B=dict(devices=[dict(adjusted_expected=200)]))
        if check == 'obstruction':
            bases['B']['blockers'] = [dict(confidence='probable')]
        result = v.coverage(dict(bases=bases), True, True)
    if check == 'obstruction':
        assert result.rating == v.CHECK and 'blocked' in result.headline
        bases['A']['devices'][0]['adjusted_seen'] = 0
        result = v.coverage(dict(bases=bases), True, True)
        assert result.rating == v.PROBLEM and 'blocked' in result.meaning
    else:
        assert result.rating == v.UNKNOWN


@pytest.mark.parametrize('analysis', [
    dict(marks=[]), dict(surfaces=[], complete=False),
    dict(surfaces=[dict(points_sample=[[0, 0, 0]])], contact='bad'),
    dict(surfaces=[{}, dict(points_sample=[[0, 0, 0]])]),
    dict(surfaces=[dict(points_sample=[[0, 0, 0], None])]),
])
def test_reflection_completeness_precedes_geometry(analysis):
    bases = dict(A=dict(position=[0, 0, 0]), B=dict(position=[1, 0, 0]))
    source = dict(analysis, bases=[dict(serial=k, **row) for k, row in bases.items()])
    layer = pack_reflections(source, bases)
    assert layer['aligned']
    assert v.reflections(layer).rating == v.UNKNOWN


def clipped_recovery(tmp_path):
    section = replay((2.8, 'A', 'lost'), (4.2, 'A', 'tracking'))
    path = tmp_path / 'short.npz'
    info = dict(recording='Short', bin_s=1, devices=['A'], metadata=[{'class': 'tracker'}])
    np.savez(path, info=json.dumps(info), pos=np.zeros((3, 1, 3)), quat=np.zeros((3, 1, 4)),
             motion=np.ones((3, 1, 3)), kind=np.ones((3, 1)), base_pos=np.empty((0, 3)),
             received=np.ones((3, 1)), missing=np.zeros((3, 1)))
    data = timeline.build(path, section, pre=0, post=0)
    return data, v.tracking(section, activity=data)


def test_clipped_recovery_keeps_full_duration(tmp_path):
    data, result = clipped_recovery(tmp_path)
    event = data['clips'][0]['evidence'][0]
    assert (event['start_s'], event['end_s']) == (2.8, 3)
    assert '1.4 seconds' in result.headline
    assert '1.4 seconds' in timeline_page.evidence(event)
    assert '0:02.80 to 0:03.00' in timeline_page.render(data)
