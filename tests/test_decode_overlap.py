"""The recording is decoded while lhtool replays it. Results, errors and cleanup match the serial order."""

from contextlib import nullcontext
import json
from pathlib import Path
import sys
import threading
from time import monotonic, sleep

import numpy as np
import pytest

from fixtures.make_synthetic import replay_inputs


@pytest.fixture
def session(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from walkthrough import cli, extract, replay

    scratch = tmp_path / 'scratch'
    scratch.mkdir()
    monkeypatch.setenv('APPDATA', str(tmp_path / 'roaming'))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))
    monkeypatch.setattr(replay, '_vrserver_running', lambda: False)
    source, tool = replay_inputs(tmp_path / 'source')
    return cli, extract, replay, scratch, source, tool


def serial(recording, cancel=None, *, after=None, readings=None):
    """Stand-in for extract.decoding: no worker, so build_cache decodes after the replay as before."""
    return nullcontext()


def decoders():
    return [thread for thread in threading.enumerate() if thread.name == 'walkthrough-decode']


def assert_released(scratch, source):
    """No decoder thread is left, the scratch is gone, and nothing still holds the recording open."""
    assert not decoders()
    assert not list(scratch.iterdir())
    moved = source.with_name('moved.lhraw')
    source.rename(moved)  # Windows refuses while a reader or a mapping of the file is open
    moved.rename(source)


def build(cli, extract, monkeypatch, source, out, scratch, tool, anonymize=False):
    """Run the whole pipeline. Returns every published file, and the cache's bytes and arrays."""
    arrays = {}
    real = extract.build

    def keep(*args):
        cache = real(*args)
        arrays[None] = cache.read_bytes()
        with np.load(cache) as data:
            arrays.update({name: data[name] for name in data.files})
        return cache

    monkeypatch.setattr(extract, 'build', keep)
    # Each variant must run its own decoder, even when a previous variant used the same inputs.
    result = cli.run_all(source, out, anonymize, lhtool=tool, scratch_dir=scratch, no_cache=True)
    monkeypatch.setattr(extract, 'build', real)
    files = {path.name: path.read_bytes() for path in sorted(result.out.iterdir())}
    return files, arrays


def same_cache(one, two):
    raw = one.pop(None), two.pop(None)
    # Each array first, so that a difference names the array. Then the whole cache.npz, byte for byte.
    assert sorted(one) == sorted(two)
    for name in one:
        assert (one[name].dtype, one[name].shape) == (two[name].dtype, two[name].shape), name
        assert one[name].tobytes() == two[name].tobytes(), name
    assert raw[0] == raw[1]


def hold_decoder(extract, monkeypatch, until=None):
    """Keep the real decoder mid-file, the recording open, until it is stopped or until() is true."""
    started = threading.Event()
    real = extract.lhraw.decode_file

    def held(path, sink, *, checkpoint=None):
        def wait():
            started.set()
            while until is None or not until():
                checkpoint()  # raises once the decoder is stopped
                sleep(.01)
            checkpoint()
        return real(path, sink, checkpoint=wait)

    monkeypatch.setattr(extract.lhraw, 'decode_file', held)
    return started


@pytest.mark.parametrize('anonymize', [False, True])
def test_overlapped_decode_matches_serial(tmp_path, session, monkeypatch, anonymize):
    cli, extract, replay, scratch, source, tool = session
    real_run, real_decode, real_file = replay.run, extract.decode, extract.lhraw.decode_file
    overlapped = build(cli, extract, monkeypatch, source, tmp_path / 'overlapped', scratch, tool, anonymize)

    # The replay finishes first, then the decoder: the order a long recording usually takes.
    replayed = threading.Event()

    def run_then_signal(*args, **kwargs):
        try:
            return real_run(*args, **kwargs)
        finally:
            replayed.set()

    monkeypatch.setattr(replay, 'run', run_then_signal)
    started = hold_decoder(extract, monkeypatch, until=replayed.is_set)
    late = build(cli, extract, monkeypatch, source, tmp_path / 'late', scratch, tool, anonymize)
    assert started.is_set()
    monkeypatch.setattr(extract.lhraw, 'decode_file', real_file)

    # The decoder finishes first, then the replay starts.
    decoded = threading.Event()

    def decode_then_signal(*args):
        try:
            return real_decode(*args)
        finally:
            decoded.set()

    def run_after_decode(*args, **kwargs):
        assert decoded.wait(30)
        return real_run(*args, **kwargs)

    monkeypatch.setattr(extract, 'decode', decode_then_signal)
    monkeypatch.setattr(replay, 'run', run_after_decode)
    early = build(cli, extract, monkeypatch, source, tmp_path / 'early', scratch, tool, anonymize)
    monkeypatch.setattr(extract, 'decode', real_decode)
    monkeypatch.setattr(replay, 'run', real_run)

    monkeypatch.setattr(extract, 'decoding', serial)
    plain = build(cli, extract, monkeypatch, source, tmp_path / 'serial', scratch, tool, anonymize)

    info = json.loads(str(plain[1]['info']))  # decoded devices and capture start, not only replay output
    assert len(plain[0]) > 10 and len(info['devices']) == 2 and info['capture_start'] == 100.
    for files, arrays in (overlapped, late, early):
        assert files == plain[0]
        same_cache(arrays, dict(plain[1]))
    assert_released(scratch, source)


def test_replay_failure_stops_the_decoder_mid_file(tmp_path, session, monkeypatch):
    cli, extract, replay, scratch, source, _ = session
    started = hold_decoder(extract, monkeypatch)
    tool = tmp_path / 'failing.py'
    tool.write_text('import sys\nsys.exit(3)\n', encoding='utf-8')
    real_run = replay.run

    def run_while_decoding(*args, **kwargs):
        assert started.wait(30)  # the decoder holds the recording open while the replay fails
        return real_run(*args, **kwargs)

    monkeypatch.setattr(replay, 'run', run_while_decoding)
    with pytest.raises(replay.LHToolError):
        cli.run_all(source, tmp_path / 'out', False, lhtool=tool, scratch_dir=scratch)
    assert not (tmp_path / 'out').exists()
    assert_released(scratch, source)


def test_cancel_during_replay_stops_the_decoder(tmp_path, session, monkeypatch):
    cli, extract, replay, scratch, source, _ = session
    started = hold_decoder(extract, monkeypatch)
    marker = tmp_path / 'replaying'
    tool = tmp_path / 'slow.py'
    tool.write_text(f'from pathlib import Path\nfrom time import sleep\nPath({str(marker)!r}).touch()\nsleep(30)\n',
                    encoding='utf-8')
    begin = monotonic()
    with pytest.raises(replay.RunCancelled):
        cli.run_all(source, tmp_path / 'out', False, cancel=lambda: marker.exists() and started.is_set(),
                    lhtool=tool, scratch_dir=scratch)
    assert monotonic() - begin < 15
    assert not (tmp_path / 'out').exists()
    assert_released(scratch, source)


def test_cancel_while_waiting_for_the_decoder(tmp_path, session, monkeypatch):
    cli, extract, replay, scratch, source, tool = session
    started = hold_decoder(extract, monkeypatch)
    building, polls = threading.Event(), []
    real = extract.build

    def build_after_replay(*args):
        building.set()
        return real(*args)

    def cancel():
        if building.is_set():
            polls.append(monotonic())
        # build_cache's own check passes. The next poll comes from the wait for the held decoder.
        return len(polls) > 1

    monkeypatch.setattr(extract, 'build', build_after_replay)
    begin = monotonic()
    with pytest.raises(replay.RunCancelled):
        cli.run_all(source, tmp_path / 'out', False, cancel=cancel, lhtool=tool, scratch_dir=scratch)
    assert started.is_set() and len(polls) == 2
    assert monotonic() - begin < 30
    assert not (tmp_path / 'out').exists()
    assert_released(scratch, source)


@pytest.mark.parametrize('replay_fails', [False, True])
def test_decode_failure_keeps_the_serial_error_order(tmp_path, session, monkeypatch, replay_fails):
    """A decode error waits for the replay, as before. A failed replay still reports the replay's error."""
    cli, extract, replay, scratch, source, tool = session
    monkeypatch.setattr(extract.lhraw, 'decode_file', lambda path, sink, checkpoint=None: (None, 'bad record'))
    if replay_fails:
        tool = tmp_path / 'failing.py'
        tool.write_text('import sys\nsys.exit(3)\n', encoding='utf-8')
    replayed = []
    real_run = replay.run

    def run(*args, **kwargs):
        sleep(.3)  # the decoder has failed by now
        replayed.append(real_run(*args, **kwargs))
        return replayed[-1]

    monkeypatch.setattr(replay, 'run', run)
    errors = []
    for decoding in (extract.decoding, serial):
        monkeypatch.setattr(extract, 'decoding', decoding)
        with pytest.raises((ValueError, replay.LHToolError)) as raised:
            cli.run_all(source, tmp_path / f'out{len(errors)}', False, lhtool=tool, scratch_dir=scratch)
        errors.append((type(raised.value), str(raised.value)))
    assert errors[0] == errors[1]
    if replay_fails:
        assert errors[0][0] is replay.LHToolError and not replayed
    else:
        assert errors[0] == (ValueError, 'Incomplete decoding: bad record') and len(replayed) == 2
    assert_released(scratch, source)


def test_decoding_hands_back_the_decode_and_joins(session, monkeypatch):
    _, extract, replay, _, source, _ = session
    with extract.decoding(source) as decoded:
        sink, start = decoded()
    assert start == 100. and sink.device_endpoints and not decoders()
    started = hold_decoder(extract, monkeypatch)
    with pytest.raises(replay.RunCancelled):
        with extract.decoding(source, started.is_set) as decoded:
            decoded()
    assert not decoders()
    source.rename(source.with_name('moved.lhraw'))


@pytest.fixture
def interval():
    """Start each switch interval test from Python's default and leave the process as it was."""
    before = sys.getswitchinterval()
    sys.setswitchinterval(.005)
    yield
    sys.setswitchinterval(before)


def microseconds():
    return round(sys.getswitchinterval() * 1e6)


@pytest.mark.parametrize('failing', [None, 0, 1])
@pytest.mark.parametrize('last', [0, 1])
def test_two_decoders_share_the_handover(tmp_path, session, monkeypatch, interval, last, failing):
    _, extract, _, _, source, _ = session
    sources = [source, tmp_path / 'second.lhraw']
    sources[1].write_bytes(source.read_bytes())
    real = extract.lhraw.decode_file
    both = threading.Barrier(2, timeout=30)
    release = [threading.Event(), threading.Event()]
    seen = []

    def decode_file(path, sink, *, checkpoint=None):
        index = sources.index(Path(path))
        both.wait()  # both decoders are decoding at once
        seen.append(microseconds())
        assert release[index].wait(30)
        if index == failing:
            return None, 'bad record'
        return real(path, sink, checkpoint=checkpoint)

    monkeypatch.setattr(extract.lhraw, 'decode_file', decode_file)
    with extract.decoding(sources[0]) as first, extract.decoding(sources[1]) as second:
        decoded = [first, second]
        deadline = monotonic() + 30
        while len(seen) < 2 and monotonic() < deadline:
            sleep(.01)
        assert seen == [500, 500]
        for index in (1 - last, last):
            release[index].set()
            if index == failing:
                with pytest.raises(ValueError, match='bad record'):
                    decoded[index]()
            else:
                decoded[index]()
            # One decoder still running keeps the handover. The last one to finish restores the interval.
            assert microseconds() == (5000 if index == last else 500)
    assert extract._decoders[0] == 0 and not decoders()


@pytest.mark.parametrize('custom', [.0008, .0001, 1e-7])
def test_a_custom_interval_comes_back_exactly(session, interval, custom):
    _, extract, _, _, source, _ = session
    sys.setswitchinterval(custom)
    before = sys.getswitchinterval()
    with extract.decoding(source) as decoded:
        decoded()
    assert sys.getswitchinterval() == before


def test_an_interval_changed_meanwhile_is_kept(session, monkeypatch, interval):
    _, extract, _, _, source, _ = session
    real = extract.lhraw.decode_file

    def decode_file(*args, **kwargs):
        sys.setswitchinterval(.002)  # someone else's choice, made while the decoder runs
        return real(*args, **kwargs)

    monkeypatch.setattr(extract.lhraw, 'decode_file', decode_file)
    with extract.decoding(source) as decoded:
        decoded()
    assert microseconds() == 2000


def test_cancel_wins_over_a_decode_error(session, monkeypatch):
    """A cancel that arrives while the caller waits beats the decode error, as in the serial decode."""
    _, extract, replay, _, source, _ = session
    polled, cancelled = threading.Event(), threading.Event()

    def decode_file(path, sink, *, checkpoint=None):
        assert polled.wait(30)
        cancelled.set()  # the cancel lands after the decoder's last checkpoint
        return None, 'bad record'

    def cancel():
        polled.set()
        return cancelled.is_set()

    monkeypatch.setattr(extract.lhraw, 'decode_file', decode_file)
    with pytest.raises(replay.RunCancelled):
        with extract.decoding(source, cancel) as decoded:
            decoded()


def test_a_decode_error_does_not_keep_the_decoded_data(session, monkeypatch):
    import gc
    import weakref

    _, extract, _, _, source, _ = session
    sinks = []

    class Sink(extract.AnalysisSink):
        def __init__(self):
            super().__init__()
            sinks.append(weakref.ref(self))

    monkeypatch.setattr(extract, 'AnalysisSink', Sink)
    monkeypatch.setattr(extract.lhraw, 'decode_file', lambda path, sink, checkpoint=None: (None, 'bad record'))
    gc.collect()
    gc.disable()
    try:
        try:
            with extract.decoding(source) as decoded:
                decoded()
        except ValueError:
            pass
        assert len(sinks) == 1 and sinks[0]() is None  # freed without waiting for the cycle collector
    finally:
        gc.enable()


class Interrupted:
    """Ctrl+C on the caller's thread, and Thread.join as Python 3.10 leaves it after an interrupted join:
    a later join returns at once, though the thread still runs."""

    def __init__(self, monkeypatch):
        self.hit = False
        real = threading.Thread.join

        def join(thread, timeout=None):
            if self.hit and thread.name == 'walkthrough-decode':
                return None
            return real(thread, timeout)

        monkeypatch.setattr(threading.Thread, 'join', join)

    def __call__(self):
        self.hit = True
        raise KeyboardInterrupt


def assert_settled(extract, source, before):
    """The decoder has finished: the recording is free and the interval is back."""
    assert sys.getswitchinterval() == before and extract._decoders[0] == 0
    moved = source.with_name('moved.lhraw')
    source.rename(moved)
    moved.rename(source)


def test_ctrl_c_while_waiting_for_the_decoder(session, monkeypatch, interval):
    _, extract, _, _, source, _ = session
    started = hold_decoder(extract, monkeypatch)
    interrupt = Interrupted(monkeypatch)
    before = sys.getswitchinterval()
    with pytest.raises(KeyboardInterrupt):
        with extract.decoding(source, lambda: started.is_set() and interrupt()) as decoded:
            decoded()
    assert interrupt.hit
    assert_settled(extract, source, before)


def test_ctrl_c_while_starting_the_decoder(session, monkeypatch, interval):
    _, extract, _, _, source, _ = session
    release = threading.Event()
    started = hold_decoder(extract, monkeypatch, until=release.is_set)
    real = threading.Thread.start

    def start(thread):
        real(thread)
        if thread.name == 'walkthrough-decode':
            assert started.wait(30)
            raise KeyboardInterrupt  # after the thread is running, before start() returns

    monkeypatch.setattr(threading.Thread, 'start', start)
    before = sys.getswitchinterval()
    try:
        with pytest.raises(KeyboardInterrupt):
            with extract.decoding(source):
                pass
        assert not decoders()
        assert_settled(extract, source, before)
    finally:
        release.set()  # let a decoder the code under test left behind finish
        for thread in decoders():
            thread.join(30)


def test_ctrl_c_during_shutdown_waits_for_the_decoder(session, monkeypatch, interval):
    import _thread
    import signal

    if not callable(signal.getsignal(signal.SIGINT)):
        pytest.skip('Ctrl+C has no Python handler in this process')
    _, extract, _, _, source, _ = session
    real = extract.lhraw.decode_file
    started, finished = threading.Event(), []

    def decode_file(path, sink, *, checkpoint=None):
        def hold():
            started.set()
            while True:
                try:
                    checkpoint()
                except BaseException:
                    _thread.interrupt_main()  # Ctrl+C while the caller shuts the decoder down
                    sleep(.3)
                    finished.append(monotonic())
                    raise
                sleep(.01)
        return real(path, sink, checkpoint=hold)

    monkeypatch.setattr(extract.lhraw, 'decode_file', decode_file)
    before = sys.getswitchinterval()
    with pytest.raises(KeyboardInterrupt):
        with extract.decoding(source):
            assert started.wait(30)
        sleep(1)  # an interrupt not held back lands here at the latest
    assert finished and not decoders()
    assert_settled(extract, source, before)


def test_ctrl_c_right_after_stop_is_held_until_the_decoder_finished(session, monkeypatch, interval):
    import signal

    if not callable(signal.getsignal(signal.SIGINT)):
        pytest.skip('Ctrl+C has no Python handler in this process')
    _, extract, _, _, source, _ = session
    real_file, real_set = extract.lhraw.decode_file, threading.Event.set
    started, finished, raised = threading.Event(), [], []

    def decode_file(path, sink, *, checkpoint=None):
        def hold():
            started.set()
            while True:
                try:
                    checkpoint()
                except BaseException:
                    sleep(.3)  # the decoder takes a moment to stop
                    finished.append(monotonic())
                    raise
                sleep(.01)
        return real_file(path, sink, checkpoint=hold)

    def set_event(event):
        real_set(event)
        if started.is_set() and not raised and threading.current_thread() is threading.main_thread():
            raised.append(event)
            signal.raise_signal(signal.SIGINT)  # Ctrl+C lands right after the caller sets stop

    monkeypatch.setattr(extract.lhraw, 'decode_file', decode_file)
    monkeypatch.setattr(threading.Event, 'set', set_event)
    before = sys.getswitchinterval()
    with pytest.raises(KeyboardInterrupt):
        with extract.decoding(source):
            assert started.wait(30)
    assert raised and finished, 'the interrupt cut the shutdown short'
    assert not decoders()
    assert_settled(extract, source, before)
