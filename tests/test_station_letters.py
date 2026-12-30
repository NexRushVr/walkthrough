"""The replay and its copies must agree even when the room map lacks a station."""
import json

import pytest

from walkthrough import anonymize, compare, report

HERE, OLD = 'LHB-ABCDEF01', 'LHB-ABCDEF02'


@pytest.mark.parametrize('provided', [False, True])
def test_unmapped_bases_follow_the_same_order_in_a_copy_and_a_comparison(tmp_path, provided):
    # A live log mentions a different station first. The replay lists its stations in reverse order.
    one, two, live = 'LHB-AAAA0041', 'LHB-AAAA0042', 'LHB-AAAA0040'
    data = dict(devices={}), {}, dict(bases={OLD: dict(channel=0), HERE: dict(channel=1)}), dict(pairs=[]), {}
    data[4].update(current=dict(timeline=[dict(base=live)]),
                   replay=dict(timeline=[dict(base=two), dict(base=one)], rejections=dict(bases={one: 1})))
    data[0]['inputs'] = dict(replay_events=dict(stations=[HERE, one, two]))
    names = compare.own_labels(data)
    mapping = report.base_labels([OLD, HERE], [0, 1]) if provided else {}
    for stem, doc in zip(report.REPORTS, data):
        if stem != 'loss_map':
            report.write_json(tmp_path / f'{stem}.json', dict(doc, recording='test', session_id='sample'))
    anonymize.apply(tmp_path, mapping, shared_recording='Shared session')
    shared = json.loads((tmp_path / 'driver_log.json').read_bytes())
    replay = shared['replay']
    assert [event['base'] for event in replay['timeline']] == [names[two], names[one]]
    assert list(replay['rejections']['bases']) == [names[one]]
    assert shared['current']['timeline'][0]['base'] not in names.values()
    assert 'LHB-' not in json.dumps(shared)
