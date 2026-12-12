import gzip
from pathlib import Path
import struct

import pytest


@pytest.fixture
def recording(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from walkthrough import recording
    return recording


def test_rejects_unknown_version(recording, tmp_path):
    path = tmp_path / 'future.lhraw'
    for header, version in [(b'LHRAW000', '000'), (b'LHRAW999', '999')]:
        for contents in (header, gzip.compress(header)):
            path.write_bytes(contents)
            with pytest.raises(recording.UnsupportedRecording, match=f'unsupported recording version {version}'):
                recording.open_lhraw(path)


def test_gzip_and_plain_equal(recording, tmp_path):
    serial = b'TEST-0001'
    endpoint = b'\x01' + struct.pack('<HHHBBI', 1, 0x28DE, 0x2300, 0, 0, len(serial))
    endpoint += serial + struct.pack('<bbI', 1, 1, 0)
    samples = b'\x20' + b''.join(struct.pack('<6hIB', 1, 2, 3, 4, 5, 6, tick, 0)
                                 for tick in (1000, 2000, 3000))
    report = b'\x02' + struct.pack('<dHBH', 10.0, 1, 1, len(samples)) + samples
    capture = b'LHRAW001' + endpoint + report
    plain = tmp_path / 'plain.lhraw'
    compressed = tmp_path / 'compressed.lhraw'
    plain.write_bytes(capture)
    compressed.write_bytes(gzip.compress(capture))

    plain_reader = recording.open_lhraw(plain)
    gzip_reader = recording.open_lhraw(compressed)
    assert plain_reader.version == gzip_reader.version == 1
    assert plain_reader.version in recording.SUPPORTED_VERSIONS
    assert list(plain_reader)[1:] == list(gzip_reader)[1:] == [('report', 10.0, 1, True, samples)]

    class Samples(recording.Sink):
        def __init__(self):
            self.events = []

        def on_endpoint(self, endpoint):
            self.events.append(('device', endpoint.serial))

        def on_imu(self, serial, ep, host, ticks, raw6, new, ranges_known):
            if new and ranges_known:
                self.events.append(('imu', ticks))

    a, b = Samples(), Samples()
    assert plain_reader.decode(a) == gzip_reader.decode(b) == (10.0, None)
    assert a.events == b.events == [('device', 'TEST-0001'), ('imu', 1000), ('imu', 2000), ('imu', 3000)]
