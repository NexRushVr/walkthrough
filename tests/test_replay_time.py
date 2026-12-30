"""Earlier work must leave the final clip and the full report unchanged."""

from contextlib import ExitStack
import gzip
import json
import threading
import zipfile

import pytest

from fixtures.make_synthetic import DEVICES, replay_inputs
from walkthrough import cli, driver_log, driver_sidecar, extract, loss_map, replay, trim


@pytest.fixture
def recording(tmp_path, monkeypatch):
    monkeypatch.setenv('APPDATA', str(tmp_path / 'app'))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))
    monkeypatch.setattr(replay, '_vrserver_running', lambda: False)
    return replay_inputs(tmp_path / 'source')


@pytest.mark.parametrize('changed', [False, True])
def test_read_log_during_replay_only_while_current(recording, tmp_path, monkeypatch, changed):
    source, tool = recording
    caller = threading.get_ident()
    done = threading.Event()
    reads = []

    def watch(module, name):
        original = getattr(module, name)

        def read(*args, **kwargs):
            result = original(*args, **kwargs)
            reads.append((name, threading.get_ident() == caller))
            if len(reads) == 3:
                done.set()
            return result
        monkeypatch.setattr(module, name, read)

    watch(loss_map, 'recorded_receivers')
    watch(driver_log, '_sidecar_story')
    watch(driver_sidecar, '_read')
    run = replay.run

    def replaying(*args, **kwargs):
        assert done.wait(3)
        if changed:
            with gzip.open(source.with_suffix('.driver.jsonl.gz'), 'at') as log:
                log.write('{"t":103,"event":"new event"}\n')
        return run(*args, **kwargs)

    monkeypatch.setattr(replay, 'run', replaying)
    cli.run_all(source, tmp_path / 'out', lhtool=tool, no_cache=True)
    assert sorted(reads) == sorted((name, main) for name in ('recorded_receivers', '_sidecar_story', '_read')
                                   for main in ([False, True] if changed else [False]))


def row(t, d=0, x=0):
    return json.dumps(dict(t=t, serial=DEVICES[d], state='tracking', valid=True, position=[x, 0, 0])) + '\n'


def test_retry_only_after_complete_tick(tmp_path):
    full, cut = tmp_path / 'full', tmp_path / 'cut'
    full.write_text(row(3) + row(3, 1) + row(4) + row(5))
    with trim._watch(full, 3, 6, None) as check:
        check(cut)  # no output yet
        with cut.open('w') as stream:
            for part in (row(1, x=9) + row(3, 1), row(3) + row(4, x=.2), row(5)[:-2]):
                stream.write(part)
                stream.flush()
                check(cut)
            stream.write('}\n')
            stream.flush()
            with pytest.raises(trim._Mismatch, match='position error'):
                check(cut)


def test_partial_match_never_passes_a_clip(recording, tmp_path, monkeypatch):
    source, tool = recording
    inputs = replay.intake(source)
    full = tmp_path / 'full'
    full.write_text(row(120) + row(121) + row(122))
    reads, attempts = [], []
    sidecar = trim._sidecar

    def log(*args):
        reads.append(args[2:4])
        return sidecar(*args)

    def run(selected, folder, **options):
        attempts.append(selected)
        path = folder / 'cut'
        path.write_text(row(120) + row(121))
        if check := options.get('check_trace'):
            check(path)
        with path.open('a') as stream:
            stream.write(row(122, x=1 if len(attempts) == 1 else 0))
        return replay.ReplayResult(path, None, None)

    monkeypatch.setattr(trim, '_sidecar', log)
    monkeypatch.setattr(replay, 'run', run)
    clip = trim._Clip(1, 20., 30., tmp_path / 'clip.zip')
    # Both physical windows need at least one raw sample.
    with source.open('ab') as raw:
        trim.recording.write_report_record(raw, 121., 1, True, b'\x01')
    digest = extract.sha256(source)
    with ExitStack() as cleanup:
        staged, _, result = trim._stage(clip, inputs, digest, replay.ReplayResult(full, None, None),
                                       tool, tmp_path, cleanup, lambda *_: None, 0., 1., None, no_cache=True,
                                       cache_root=None, anonymize=False, replay_priority='normal')
        assert 'warm-up 20.000000 s from recording start' in result
        assert len(attempts) == 2 and reads == [(100., 130.)]
        expected = tmp_path / 'normal.zip'
        trim.package(inputs, expected, 0, 30, digest)
        with zipfile.ZipFile(expected, 'a') as archive:
            archive.writestr(trim._member('validation.txt'), result + '\n')
        assert staged.read_bytes() == expected.read_bytes()
