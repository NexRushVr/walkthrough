"""The coverage counts in cache.npz, from a whole invented recording."""
import json

import numpy as np
import pytest

from test_light_capture import RADIO, WIRED, PlainSink, capture
from walkthrough import extract, recording, replay


class Plain(PlainSink):
    """With its own way from the reader to the light, so a mistake in AnalysisSink does not reach both sides."""

    def on_radio_reset(self, serial, ep, host, why):
        self.resets = getattr(self, 'resets', 0) + 1
        for (device, _), light in self.planes.items():
            if device == serial:
                light.reset()


@pytest.fixture
def files(tmp_path):
    """A recording and the outputs of its replay, with a room of five stations on channels 1 to 5."""
    path = tmp_path / 'capture.lhraw'
    path.write_bytes(capture(4, 20.))
    bases = [{'serial': 0xABCDEF00 + i, 'pose': {'position': [i, 2, 0], 'orientation': [1, 0, 0, 0]}} for i in range(5)]
    (tmp_path / 'roommap.json').write_text(json.dumps({'rooms': [{'bases': bases}]}), encoding='utf-8')
    (tmp_path / 'stdout.jsonl').write_text('\n'.join(
        json.dumps({'event': 'base', 'base': f'LHB-ABCDEF0{i}', 'channel': i + 1}) for i in range(5)), encoding='utf-8')
    (tmp_path / 'trace.jsonl').write_text(
        json.dumps({'t': 1005., 'serial': WIRED, 'state': 'lost', 'valid': 0}) + '\n', encoding='utf-8')
    return path, replay.ReplayResult(*(tmp_path / name for name in ('trace.jsonl', 'roommap.json', 'stdout.jsonl')))


def test_each_station_gets_its_own_counts(files, tmp_path):
    path, outputs = files
    plain = Plain()
    recording.decode_file(path, plain)
    with np.load(extract.build_cache(path, outputs, tmp_path / 'cache.npz')) as f:
        info, seen, beams = json.loads(str(f['info'])), f['seen'], f['beams']
    assert info['devices'] == [WIRED, RADIO] and info['channels'] == [1, 2, 3, 4, 5]
    for i, device in enumerate(info['devices']):
        for s, channel in enumerate(info['channels']):
            coverage = plain.planes[device, channel - 1].coverage
            coverage.flush(None)
            assert seen[:, i, s].tolist() == np.bincount(coverage.seen, minlength=len(seen)).tolist()
            assert beams[:, i, s].tolist() == [coverage.bins[b][0] if b in coverage.bins else 0 for b in range(len(beams))]
    assert plain.resets > 2 and seen.sum() > 1000 and beams.sum() > 100


def test_counts_stop_at_the_largest_number_the_cache_holds(files, tmp_path):
    # A recording whose clock stands still puts all its light into one time slot.
    path, outputs = files
    sink, start = extract.decode(path)
    light = sink.planes[WIRED, 0]
    light.beams.extend([7] * 66_000)
    light.seen.extend([7] * 66_000)
    with np.load(extract.build_cache(path, outputs, tmp_path / 'cache.npz', decoded=lambda: (sink, start))) as f:
        assert f['beams'][7, 0, 0] == f['seen'][7, 0, 0] == 65_535
