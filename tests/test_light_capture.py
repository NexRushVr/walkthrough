"""Whole invented recordings: the decoder and the analysis give what they gave with one call per light word."""
import gzip
import json
from random import Random
import struct

import numpy as np
import pytest

from test_light_batch import PlainLight, read_batch, read_plain
from walkthrough import extract, light_batch, recording

WIRED, RADIO = 'LHR-ABCDEF01', 'LHR-ABCDEF02'
POINTS = [[.01 * n, .02, .03] for n in range(24)]
CONFIG = json.dumps({'device_class': 'generic_tracker', 'lighthouse_config': {
    'modelPoints': POINTS, 'modelNormals': [[0., 0., 1.]] * 24, 'channelMap': list(range(24))}}).encode()
U32 = struct.Struct('<I')


def endpoint(number, kind, serial, config=CONFIG):
    name = serial.encode()
    vid, pid = (recording.DOORMAN_VID, recording.DOORMAN_PID) if kind != recording.KIND_WIRELESS else (0x28de, 0x2101)
    return (b'\x01' + struct.pack('<HHHBBI', number, vid, pid, 0, kind, len(name)) + name
            + struct.pack('<bbI', 2, 1, len(config)) + config)


def report(host, number, data):
    return b'\x02' + struct.pack('<dHBH', host, number, 1, len(data)) + data


def hit(ticks, sensor, half=0):
    return U32.pack(sensor << 27 | (ticks & 0xffffff) << 3 | half << 2 | 2)


def beam(ticks, bits=0):
    return U32.pack(bits << 26 | (ticks & 0xffffff) << 2)


def light_words(rng, ticks, span):
    """Marked runs of light words of up to three stations in the span of ticks before `ticks`, in order."""
    items = []
    for channel in rng.sample(range(5), rng.randint(1, 3)):
        period = extract.SOB_PERIOD_TICKS[channel]
        items += [(at * period, channel, None) for at in range((ticks - span) // period + 1, ticks // period + 1)]
        for _ in range(rng.randint(0, 5)):
            at = ticks - rng.randrange(span)
            sensor = rng.randrange(32) if rng.random() < .1 else rng.randrange(24)
            items += [(at, channel, sensor)] * (2 if rng.random() < .1 else 1)
    return sorted(items, key=lambda item: item[0])


def packed(rng, items, room):
    """As the devices send them: a station marker, then its words. Now and then bytes that carry no light."""
    out, last = b'', None
    for ticks, channel, sensor in items:
        mark = bytes([channel << 4 | 1]) if channel != last else b''
        if rng.random() < .02:
            mark += b'\x05'
        word = beam(ticks, rng.randrange(4)) if sensor is None else hit(ticks, sensor, rng.randrange(2))
        if len(out) + len(mark) + 4 > room:
            break
        out, last = out + mark + word, channel
    return out


def capture(seed, seconds=12., start=2**32 - 48_000_000 * 5):
    """One part of a recording: a wired and a wireless device, 32-bit and 24-bit clocks that wrap, a pause of the
    radio, a report from before the first one, truncated and odd reports."""
    rng = Random(seed)
    data = [recording.MAGIC, endpoint(1, recording.KIND_IMU, WIRED), endpoint(2, recording.KIND_OPTICAL, WIRED),
            endpoint(3, recording.KIND_WIRELESS, RADIO)]
    host, ticks = 1000. + seed, start
    end = host + seconds
    while host < end:
        step = rng.uniform(.002, .004)
        if rng.random() < .002:
            step += rng.choice((.2, .4, 1.4))  # a gap: 24-bit times wrap every 0.35 s, over 1 s the radio starts anew
        host, ticks = host + step, ticks + int(step * 48e6)
        items = light_words(rng, ticks, 150_000)
        light = packed(rng, items, 62)
        size = len(light) if rng.random() > .01 else rng.choice((255, len(light) - 2, 0))
        if rng.random() < .02:  # a word of another kind, which only moves the clock
            light = light[:40] + U32.pack((ticks & 0xffffff) << 4 | 3)
            size = len(light)
        written = host - 5e-4 if rng.random() < .05 else host
        data.append(report(written, 2, bytes([0x28, max(0, size)]) + light.ljust(62, b'\0')))
        if rng.random() < .5:
            imu = b''.join(struct.pack('<6hIB', *(rng.randrange(-3000, 3000) for _ in range(6)),
                                       (ticks - 48_000 * back) & 0xffffffff, rng.randrange(256))
                           for back in rng.choice(((0, 2, 1), (2, 1, 0), (1, 0, 2), (1, 1, 0))))
            data.append(report(host, 1, b'\x20' + imu))
        ident, stamp = (0x90, 15) if rng.random() < .4 else (0x10, 2)
        light = packed(rng, items, 27 - stamp)
        body = bytes([ticks >> 16 & 0xff, ident])
        if stamp == 15:
            body += bytes([ticks >> 8 & 0xff]) + struct.pack('<6h', *(rng.randrange(-3000, 3000) for _ in range(6)))
        body += light
        data.append(report(host, 3, (bytes([0x23, ticks >> 24 & 0xff, len(body)]) + body).ljust(30, b'\0')))
    return b''.join(data)


class PlainParser(recording._OpticalParser):
    """The wired light report, one call per word."""

    def parse(self, host, data, last):
        if not data or data[0] != 0x28:
            return super().parse(host, data, last)
        p, channel = 2, -1
        end = p + min(data[1], len(data) - 2)
        while p < end:
            b = data[p]
            if b & 1 and b & 0xf != 3:
                if b & 0xf == 1:
                    channel = b >> 4
                p += 1
                continue
            if p + 4 > end:
                return
            (w,) = U32.unpack_from(data, p)
            p += 4
            if b & 1:
                self.dev.ticks.unwrap((w >> 4) & 0xffffff, 24)
                self.sink.on_aux(self.serial, self.ep, host)
            elif channel == -1:
                return
            else:
                plain_word(self, host, channel, w)


class PlainImu(recording._ImuParser):
    """The wired motion report as the driver reads it: the three samples from the oldest on."""

    def parse(self, host, data, last):
        if len(data) < 52 or data[0] != 0x20:
            return
        ticks = self.dev.ticks
        stamps = [ticks.unwrap(U32.unpack_from(data, 13 + 17 * i)[0], 32) for i in range(3)]
        oldest = min(range(3), key=lambda i: (stamps[i], i))
        for k in range(3):
            i = (k + oldest) % 3
            t = ticks.unwrap(U32.unpack_from(data, 13 + 17 * i)[0], 32)
            if self.last_imu_ticks is not None and t <= self.last_imu_ticks:
                continue
            self.last_imu_ticks = t
            known = self.dev.accel_range >= 0 and self.dev.gyro_range >= 0
            if self.seq:
                self.sink.on_imu_seq(self.serial, self.ep, host, t, data[17 + 17 * i])
            self.sink.on_imu(self.serial, self.ep, host, t, struct.unpack_from('<6h', data, 1 + 17 * i), True, known)


def plain_word(parser, host, channel, w):
    ticks, sink = parser.dev.ticks, parser.sink
    if w & 2 == 0:
        sink.on_lh2_beam(parser.serial, parser.ep, host, ticks.unwrap((w >> 2) & 0xffffff, 24), channel,
                         (w >> 26) & 1, (w >> 27) & 1)
    else:
        t = ticks.unwrap((w >> 3) & 0xffffff, 24)
        sink.on_lh2_sensor(parser.serial, parser.ep, host, t * recording.TICK + (recording.HALF_TICK if w & 4 else 0.),
                           channel, w >> 27)


@pytest.fixture
def word_by_word(monkeypatch):
    """Switch the decoder to its plain form, one call per light word."""
    def switch():
        monkeypatch.setattr(recording, '_OpticalParser', PlainParser)
        monkeypatch.setattr(recording, '_ImuParser', PlainImu)
        monkeypatch.setattr(recording, '_light',
                            lambda parser, host, channel, words: [plain_word(parser, host, channel, w) for w in words])
    return switch


class PlainSink(extract.AnalysisSink):
    """The analysis with the plain form of the light rules."""
    on_lh2_hits = recording.Sink.on_lh2_hits

    def on_lh2_beam(self, serial, ep, host, ticks, channel, bit26, bit27):
        if channel < len(extract.SOB_PERIOD_TICKS):
            light = self.planes.setdefault((serial, channel), PlainLight(channel))
            placed = self.t0 is not None and host >= self.t0
            if placed:
                light.sensor_mask = self.sensor_masks.get(serial, 0)
            light.beam(ticks * recording.TICK, self.report_bin, placed)

    def on_lh2_sensor(self, serial, ep, host, t, channel, sensor):
        if (light := self.planes.get((serial, channel))) is not None:
            light.hits((t,), (sensor,), self.report_bin, self.t0 is not None and host >= self.t0)


class Every(recording.Sink):
    """Every call of the decoder, in order."""

    def __init__(self):
        self.calls = []

    def __getattribute__(self, name):
        if not name.startswith('on_') or name == 'on_lh2_hits':
            return super().__getattribute__(name)
        return lambda *a: self.calls.append((name, *(x.serial if isinstance(x, recording.Endpoint) else x for x in a)))


def write(path, kind, seed):
    parts = [capture(seed)]
    if kind != 'one part':
        # openhouse joins parts when it saves the last minutes. The device clocks go on, or start again.
        parts += [capture(seed + 1, 5., start=2**32 + 48_000_000 * 8), capture(seed + 2, 5., start=1_000_000)]
    if kind == 'joined gzip':
        path.write_bytes(b''.join(map(gzip.compress, parts)))
    else:
        path.write_bytes(b''.join(parts))
    return path


@pytest.mark.parametrize('seed', range(3))
@pytest.mark.parametrize('kind', ['one part', 'joined', 'joined gzip'])
def test_decoder_hands_out_the_same_words(tmp_path, word_by_word, kind, seed):
    path = write(tmp_path / 'capture.lhraw', kind, seed)
    runs, words = Every(), Every()
    first = recording.decode_file(path, runs)
    word_by_word()
    assert recording.decode_file(path, words) == first and first[1] is None
    assert runs.calls == words.calls
    names = [call[0] for call in words.calls]
    assert min(map(names.count, ('on_lh2_beam', 'on_lh2_sensor', 'on_aux', 'on_imu', 'on_radio_reset'))) > 0
    assert {call[1] for call in words.calls if call[0] == 'on_lh2_sensor'} == {WIRED, RADIO}


@pytest.mark.parametrize('batch', [50, 8192])
@pytest.mark.parametrize('kind', ['one part', 'joined', 'joined gzip'])
def test_analysis_reads_the_same_light(tmp_path, monkeypatch, word_by_word, kind, batch):
    path = write(tmp_path / 'capture.lhraw', kind, 7)
    monkeypatch.setattr(light_batch, 'BATCH', batch)
    fast, _ = extract.decode(path)
    word_by_word()
    plain = PlainSink()
    assert recording.decode_file(path, plain)[1] is None
    assert list(fast.planes) == list(plain.planes) and len(fast.planes) >= 8
    for key, light in fast.planes.items():
        assert read_batch(light) == read_plain(plain.planes[key]), key
    assert (fast.t0, fast.elapsed, fast.last_bin) == (plain.t0, plain.elapsed, plain.last_bin)
    assert all(fast.streams[d].ticks == plain.streams[d].ticks and fast.streams[d].host == plain.streams[d].host
               for d in (WIRED, RADIO))
    assert max(len(light.seen) for light in fast.planes.values()) > 100


def test_cancel_during_the_decode_is_seen_at_once(tmp_path):
    from walkthrough import replay

    path = write(tmp_path / 'capture.lhraw', 'one part', 1)
    asked = []

    def cancel():
        asked.append(True)
        return len(asked) == 2

    with pytest.raises(replay.RunCancelled):
        extract.decode(path, cancel)
    assert len(asked) == 2


def test_light_without_a_model_reaches_the_laser_planes_only(tmp_path):
    data = capture(4, 3.).replace(CONFIG, b'{"device_class":"generic_tracker"}'.ljust(len(CONFIG)))
    path = tmp_path / 'capture.lhraw'
    path.write_bytes(data)
    sink, _ = extract.decode(path)
    assert sink.planes and not any(len(light.seen) or len(light.beams) for light in sink.planes.values())
    assert sum(np.sum(light.phases.all_hits) for light in sink.planes.values()) > 1000
