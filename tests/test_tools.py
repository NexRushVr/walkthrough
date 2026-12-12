import json
from pathlib import Path

import pytest

from fixtures.make_synthetic import BOX, DEVICES, blocker_room, one_base_short_room, receiver_room


@pytest.fixture
def tools(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from walkthrough import body_roles, loss_map, occlusion_map
    return body_roles, loss_map, occlusion_map


def test_occlusion_finds_planted_blocker(tools, tmp_path):
    _, _, occlusion_map = tools
    cache = blocker_room(tmp_path / 'cache.npz')
    result = json.loads(occlusion_map.run(cache, tmp_path).read_bytes())
    candidates = [candidate for base in result['bases'].values() for candidate in base['blockers']]
    assert any(candidate['confidence'] == 'probable' and candidate['lit_rays'] == 0
               and sum((candidate['xyz_m'] - BOX) ** 2) ** .5 <= .2 for candidate in candidates), candidates


def test_loss_bearing_recovered(tools, tmp_path):
    _, loss_map, _ = tools
    cache = receiver_room(tmp_path / 'cache.npz')
    result = json.loads(loss_map.run(cache, tmp_path).read_bytes())
    direction = result['devices'][DEVICES[1]]['direction']
    assert direction['bearing_deg'] == pytest.approx(113, abs=15), direction
    assert direction['fitted_best_to_worst_pp'] == pytest.approx(4, abs=.1)


def test_one_base_short_room(tools, tmp_path):
    from walkthrough import room3d

    cache = one_base_short_room(tmp_path / 'cache.npz')
    for tool in tools:
        result = tool.run(cache, tmp_path)
        assert result == tmp_path / (tool.__name__.split('.')[-1] + '.json')
        assert result.is_file()
        assert 'not enough data' in result.with_suffix('.html').read_text(encoding='utf-8').lower()
    assert 'not enough data' in room3d.run(cache).read_text(encoding='utf-8').lower()
