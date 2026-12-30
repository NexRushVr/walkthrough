"""All times, device identifiers and samples here are invented."""

import gzip
import hashlib
import json
from pathlib import Path
import struct
import zipfile

import numpy as np
import pytest

from fixtures.make_synthetic import DEVICES
from walkthrough import anonymize, cli, recording, replay, timeline, timeline_page, trim


def cache(tmp_path):
    # Six seconds of 10 Hz data. A turn of the head, a hand swing, a jump
    # after a gap, a missing second and a planted wireless burst.
    names = ['Head', 'Hand', 'Foot']
    info = dict(recording='Synthetic', devices=names, bin_s=.1,
                metadata=[{'class': k} for k in ('hmd', 'controller', 'generic_tracker')])
    shape = (60, 3)
    motion = np.zeros((*shape, 3))
    motion[..., 0] = 10
    motion[10:20, 0, 2] = 10 * 20**2
    motion[20:30, 1, 1] = 10 * .5**2
    motion[40:50, 2] = 0
    pos, quat, kind = np.zeros((*shape, 3)), np.zeros((*shape, 4)), np.ones(shape)
    quat[..., 0] = 1
    quat[::2, :, 0] = -1
    kind[40:50, 2] = 0
    pos[32:, 1, 0] = 1
    pos[50:, 2, 0] = 1
    missing = np.zeros(shape)
    missing[23, 1] = 12
    path = tmp_path / 'cache.npz'
    np.savez(path, info=json.dumps(info), motion=motion, pos=pos, quat=quat, kind=kind,
             base_pos=np.empty((0, 3)), missing=missing, received=np.full(shape, 10))
    return path


def test_motion_bands_and_quiet_head_only(tmp_path):
    data = timeline.build(cache(tmp_path), None, 0, 0)
    head, hand, foot = data['devices'].values()
    assert head['bins'][1]['activity'] == 'light'
    assert head['bins'][1]['gyro_dps'] == 20
    assert hand['bins'][2]['accel_g'] == .5
    assert hand['bins'][2]['activity'] == 'fast'
    assert hand['share_pct']['fast'] == pytest.approx(100/6, abs=.001)
    assert foot['bins'][4]['activity'] == 'unknown'
    assert foot['bins'][5]['angular_dps'] == 0
    assert data['fastest'][0]['device'] == 'Hand'
    assert data['highlights'][0]['start_s'] == 2
    # Second 3 is still but holds the jump, so it is not skippable.
    assert data['quiet'] == [(0, 2), (5, 6)]
    assert data['active'] == [(2, 5)]
    assert [c['evidence'][0]['kind'] for c in data['clips']] == ['jump', 'sample gap']


def test_loss_at_rest_is_never_quiet(tmp_path):
    # The tracker is lost while everything is still. Those seconds stay active.
    lost = dict(recording_offset_s=0, losses=[dict(device='Foot', start_s=.5, end_s=1.2)],
                rejections=dict(groups=[dict(device='Foot', base='Base', runs=[dict(t=5, frames=3)])]))
    data = timeline.build(cache(tmp_path), lost, 0, 0)
    assert data['quiet'] == []
    assert data['active'] == [(0, 6)]
    assert data['unplaced_problems'] == 0
    assert 'could not be placed' not in timeline_page.render(data)


def test_untimed_problems_are_counted_and_flagged(tmp_path):
    # Without a clock offset nothing can be placed, so quiet cannot rule problems out.
    groups = [dict(device='Foot', base='Base', runs=[dict(t=5, frames=3), dict(t=None, frames=2)])]
    loose = dict(recording_offset_s=None, losses=[dict(device='Foot', start_s=.5, end_s=1.2)],
                 rejections=dict(groups=groups))
    data = timeline.build(cache(tmp_path), loose, 0, 0)
    assert data['unplaced_problems'] == 3
    assert data['quiet'] == [(0, 2), (5, 6)]
    assert '3 problem events could not be placed' in timeline_page.render(data)
    assert timeline_page.summary(data).endswith('3 problem events could not be placed in time.')
    timed = dict(loose, recording_offset_s=0)
    assert timeline.build(cache(tmp_path), timed, 0, 0)['unplaced_problems'] == 1


def test_thresholds_and_missing_sensors():
    assert timeline.classify('head', [None, None, 1.2, None])[0] == 'fast'
    assert timeline.classify('hand', [None, None, 1.2, None])[0] == 'active'
    assert timeline.classify('tracker', [None, None, None, 150])[0] == 'fast'
    assert timeline.classify('head', [None] * 4) == ('unknown', None)


def test_rank_merge_boundaries_and_clock_offset():
    replay_section = dict(recording_offset_s=2, losses=[
        dict(device='Hand', start_s=83, end_s=96),
        dict(device='Head', start_s=24, end_s=25)],
        rejections=dict(groups=[dict(device='Foot', base='Base', runs=[
            dict(t=0, frames=9), dict(t=4, frames=4), dict(t=None, frames=2)])]))
    events = list(timeline.problems(replay_section, 100))
    assert not list(timeline.problems(dict(replay_section, recording_offset_s=None), 100))
    late, early = timeline.suggestions(events[::-1], 100)
    assert (late['start_s'], late['end_s']) == (70, 100)
    assert (early['start_s'], early['end_s']) == (0, 37)
    assert [e['kind'] for e in early['evidence']] == ['rejection', 'rejection', 'loss']
    assert len(timeline.suggestions(events, 100, 1, 1)) == 4
    assert timeline.suggestions(events, 100) == [late, early]
    with pytest.raises(ValueError):
        timeline.suggestions(events, 100, -1, 0)


def test_minute_activity_needs_local_counts():
    rows = list(timeline.split_activity([dict(device='Foot', channel=3,
        counts=[[1, 100, 50], [63, 300, 40], [69, 300, 90], [128, 550, 12]])]))
    assert len(rows) == 1
    assert (rows[0]['minute'], rows[0]['start_s'], rows[0]['doubled']) == (1, 69, 130)


@pytest.mark.parametrize('pre,post', [(20, 0), (0, 0), (1, .001)])
def test_marker_included_past_exclusive_end(pre, post):
    marker = dict(kind='rejection', device='Hand', start_s=29., end_s=29., severity=40)
    loss = dict(marker, kind='loss', start_s=55., end_s=57., severity=100)
    later, earlier = timeline.suggestions([marker, loss], 70., pre, post)
    assert earlier['start_s'] == 29 - pre
    assert earlier['end_s'] == 29 + timeline.REPLAY_SAMPLE_S
    assert later['end_s'] == 57 + timeline.REPLAY_SAMPLE_S
    assert timeline.suggestions([marker], 29.005, pre, post)[0]['end_s'] == 29.005


@pytest.fixture
def raw(tmp_path, monkeypatch):
    monkeypatch.setattr(replay, '_vrserver_running', lambda: False)
    monkeypatch.setenv('APPDATA', str(tmp_path / 'app'))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))
    path = tmp_path / 'input.lhraw'
    serial = DEVICES[0].encode()
    cfg = b'{"device_class":"controller"}'
    with path.open('xb') as f:
        f.write(recording.MAGIC)
        f.write(struct.pack('<BHHHBBI', 1, 1, 4, 5, 0, 3, len(serial)))
        f.write(serial + struct.pack('<bbI', -1, -1, len(cfg)) + cfg)
        for i in range(610):
            # Separate planted movement runs with no displacement at rest.
            p = .3 * (i % 2) if 40 <= i < 120 or 310 <= i < 540 else 0
            recording.write_report_record(f, 500 + i/10, 1, True, struct.pack('<Bf', 1, p))
    room = dict(rooms=[dict(bases=[dict(serial=17, pose=dict(position=[0, 2, 0], orientation=[1, 0, 0, 0]))])])
    (tmp_path / 'roommap.json').write_text(json.dumps(room))
    with gzip.open(path.with_suffix('.driver.jsonl.gz'), 'wt') as f:
        for t in (501, 517, 529, 555, 9999):
            f.write(json.dumps(dict(t=t, event='synthetic')) + '\n')
    tool = tmp_path / 'fake.py'
    tool.write_text("""import gzip, json, os, struct, sys
from pathlib import Path
raw = Path(sys.argv[2]).read_bytes()
if raw.startswith(b'\\x1f\\x8b'):
    raw = gzip.decompress(raw)
off = 8
initial = None
settle = float(os.environ.get('TEST_SETTLE_SECONDS', '0'))
with open('trace.jsonl', 'w') as f:
    while off < len(raw):
        if raw[off] == 1:
            n, = struct.unpack_from('<I', raw, off+9)
            serial = raw[off+13:off+13+n].decode()
            off += 13+n
            size, = struct.unpack_from('<I', raw, off+2)
            off += size+6
        else:
            t, ep, last, size = struct.unpack_from('<dHBH', raw, off+1)
            p, = struct.unpack_from('<f', raw, off+15)
            if initial is None:
                initial = t
            if t == 540 and t - initial < settle:
                p += 1
            state = 'lost' if 537 <= t < 540 else 'tracking'
            row = dict(serial=serial, t=t+.05, ft=t, pt=t, position=[p,0,0], orientation=[1,0,0,0],
                       state=state, valid=state == 'tracking')
            print(json.dumps(row), file=f)
            off += 14+size
""")
    return path, tool


def test_roundtrip_clip_sha_and_aligned_log(raw, tmp_path, capsys):
    path, tool = raw
    archive = tmp_path / 'source.zip'
    with zipfile.ZipFile(archive, 'x') as z:
        z.write(path, 'recording/input.lhraw')
        z.write(path.with_suffix('.driver.jsonl.gz'), 'recording/input.driver.jsonl.gz')
        z.write(tmp_path / 'roommap.json', 'config/roommap.json')
        z.writestr('logs/openhouse.txt', 'unknown wall time')
        z.writestr('info.txt', 'do not copy this text')
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    out = tmp_path / 'cut.zip'
    assert cli.main(['trim', str(archive), '--clip', '1', '--out', str(out), '--lhtool', str(tool)]) == 0
    assert 'parity PASS' in capsys.readouterr().out
    assert hashlib.sha256(archive.read_bytes()).hexdigest() == digest
    with zipfile.ZipFile(out) as z:
        note = z.read('info.txt').decode()
        assert f'trimmed from {digest} at 7.050000 to 50.050000' in note
        assert b'[22.050000, 50.050000) s, warm-up 15.000000 s' in z.read('validation.txt')
        assert 'do not copy' not in note and 'omitted' in note
        assert 'logs/openhouse.txt' not in z.namelist()
    inputs = replay.intake(out, scratch=tmp_path)
    assert inputs.room.read_bytes() == (tmp_path / 'roommap.json').read_bytes()
    with gzip.open(inputs.driver_log) as f:
        assert [json.loads(line)['t'] for line in f] == [517, 529]
    rows = list(recording.read_records(inputs.recording))
    assert json.loads(rows[0][1].config_json)['device_class'] == 'controller'
    assert rows[1:] == [r for r in recording.read_records(path) if r[0] == 'report' and 507.05 <= r[1] < 550.05]


def test_open_then_trim_reuses_only_full_replay(raw, tmp_path, monkeypatch):
    from walkthrough import extract

    path, tool = raw
    calls = []
    run = replay.run

    def watched(inputs, *args, **kwargs):
        calls.append(inputs.recording == path)
        return run(inputs, *args, **kwargs)

    monkeypatch.setattr(replay, 'run', watched)
    first = tmp_path / 'fresh.zip'
    trim.trim(path, first, clip=1, lhtool=tool, no_cache=True)
    assert calls == [True, False]
    calls.clear()
    cli.run_all(path, tmp_path / 'report', lhtool=tool)
    assert calls == [True]
    monkeypatch.setattr(extract, 'decode', lambda *a: pytest.fail('repeated decode'))
    target = tmp_path / 'cached.zip'
    trim.trim(path, target, clip=1, lhtool=tool)
    assert calls == [True, False]
    assert target.read_bytes() == first.read_bytes()
    trim.trim(path, tmp_path / 'manual.zip', start=12., end=17., lhtool=tool)
    assert calls == [True, False, False]
    monkeypatch.setattr(replay, '_run_session', lambda *a: pytest.fail('repeated identical validation replay'))
    again = tmp_path / 'repeated.zip'
    trim.trim(path, again, clip=1, lhtool=tool)
    assert again.read_bytes() == first.read_bytes()


def test_trace_only_trim_can_supply_later_report(raw, tmp_path, monkeypatch):
    path, tool = raw
    trim.trim(path, tmp_path / 'trim.zip', start=12., end=17., lhtool=tool)
    monkeypatch.setattr(replay, '_run_session', lambda *a: pytest.fail('repeated reference replay'))
    cli.run_all(path, tmp_path / 'report', lhtool=tool)
    assert (tmp_path / 'report' / 'index.html').is_file()


def test_zero_post_roll_keeps_point_in_real_cut(raw, tmp_path):
    path, tool = raw
    marker = dict(kind='rejection', device='Hand', start_s=29., end_s=29., severity=40)
    clip, = timeline.suggestions([marker], 60, pre=20, post=0)
    target = tmp_path / 'point.zip'
    trim.trim(path, target, start=clip['start_s'], end=clip['end_s'], lhtool=tool)
    cut = replay.intake(target, scratch=tmp_path)
    assert list(recording.read_records(cut.recording))[-1][1] == 529
    with gzip.open(cut.driver_log) as f:
        assert json.loads(list(f)[-1])['t'] == 529


def test_retry_preserves_visible_interval_and_only_extends_recording(raw, tmp_path, monkeypatch, capsys):
    path, tool = raw
    assert list(trim._starts(150)) == [135, 120, 90, 30, 0]
    assert list(trim._starts(30)) == [15, 0]
    assert list(trim._starts(0)) == [0]
    # A filter that needs more than 15 seconds to settle. Damage the first
    # visible sample only, leaving the rest of this short clip unchanged.
    monkeypatch.setenv('TEST_SETTLE_SECONDS', '25')
    monkeypatch.setenv('LH_SOLVER_THREADS', '5')
    run, launches = replay._run_session, []

    def observe(command, directory, env, stdout, stderr, cancel, progress, replay_priority):
        launches.append((replay_priority, env['LH_SOLVER_THREADS']))
        return run(command, directory, env, stdout, stderr, cancel, progress, replay_priority)

    monkeypatch.setattr(replay, '_run_session', observe)
    target = tmp_path / 'short.zip'
    trim.trim(path, target, start=40, end=41, lhtool=tool, replay_priority='fast')
    assert launches == [('fast', '5')] * 3  # Full recording, short warm-up and extended warm-up.
    output = capsys.readouterr().out
    assert '[40.000000, 41.000000) s, warm-up 30.000000 s' in output
    assert 'PASS (10 samples' in output
    with zipfile.ZipFile(target) as z:
        assert b'at 10.000000 to 41.000000' in z.read('info.txt')
    assert list(tmp_path.glob('.walkthrough-*')) == []

    # The shorter solve was valid even though its geometry failed parity.
    monkeypatch.setattr(replay, '_run_session', lambda *a: pytest.fail('replayed a valid warm-up'))
    repeat = tmp_path / 'again.zip'
    trim.trim(path, repeat, start=40, end=41, lhtool=tool)
    assert repeat.read_bytes() == target.read_bytes()


def test_trim_priority_applies_to_full_replay_and_validation(raw, tmp_path, monkeypatch):
    path, tool = raw
    priorities = []
    run = replay.run

    def observe(*args, **kwargs):
        priorities.append(kwargs['replay_priority'])
        return run(*args, **kwargs)

    monkeypatch.setattr(replay, 'run', observe)
    assert cli.main(['trim', str(path), '--from', '10', '--to', '12', '--out', str(tmp_path / 'clip.zip'),
                     '--lhtool', str(tool), '--replay-priority', 'background']) == 0
    assert priorities == ['background', 'background']


def test_numbered_highlight_keeps_its_number(raw, tmp_path, capsys):
    path, tool = raw
    target = tmp_path / 'highlight.zip'
    assert cli.main(['trim', str(path), '--clip', '2', '--out', str(target), '--lhtool', str(tool)]) == 0
    output = capsys.readouterr()
    assert 'Clip 2 ' in output.out and 'Clip 1 ' not in output.out + output.err
    assert 'warm-up' in output.out and 'parity PASS' in output.out


def test_active_only_validates_short_stretches_separately(raw, tmp_path):
    path, tool = raw
    outputs = trim.trim(path, tmp_path / 'active', active_only=True, lhtool=tool)
    assert len(outputs) == 2
    for target, warmup in zip(outputs, [b'from recording start', b'warm-up 15.000000 s']):
        with zipfile.ZipFile(target) as z:
            detail = z.read('validation.txt')
            assert warmup in detail and b'parity PASS' in detail


def test_active_replay_advances_inside_each_part(raw, tmp_path, monkeypatch):
    path, tool = raw
    stages, run = [], replay.run

    def measured(*args, progress, **options):
        for fraction in (.2, .4):
            progress('Replaying recording (5 s elapsed)', fraction)
        return run(*args, **options, progress=None)

    monkeypatch.setattr(replay, 'run', measured)
    trim.trim(path, tmp_path / 'cuts', active_only=True, lhtool=tool,
              progress=lambda *step: stages.append(step))
    parts = [(label, f) for label, f in stages if f >= .6 and 'elapsed' in label]
    assert len(parts) == 4
    assert .6 < parts[0][1] < parts[1][1] < .775 < parts[2][1] < parts[3][1] < .95
    assert '1 of 2' in parts[0][0] and '2 of 2' in parts[2][0]


def test_active_only_independent_cuts(raw, tmp_path):
    path, tool = raw
    outputs = trim.trim(path, tmp_path / 'cuts', active_only=True, no_validate=True, lhtool=tool)
    assert len(outputs) == 2
    for out, low, high in zip(outputs, [503, 530], [514, 556]):
        with zipfile.ZipFile(out) as z:
            assert b'unvalidated' in z.read('validation.txt') and b'unvalidated' in z.read('info.txt')
        capture = replay.intake(out, scratch=tmp_path).recording
        times = [r[1] for r in recording.read_records(capture) if r[0] == 'report']
        assert low <= min(times) < max(times) <= high


def test_explicit_no_replay_collision_and_hash(raw, tmp_path, monkeypatch):
    path, _ = raw
    digest = hashlib.sha256(path.read_bytes()).digest()
    monkeypatch.setattr(replay, 'run', lambda *a, **kw: pytest.fail('unexpected replay'))
    out = tmp_path / 'manual.zip'
    args = ['trim', str(path), '--from', '19', '--to', '21', '--pre-roll', '2', '--no-validate']
    assert cli.main([*args, '--out', str(out)]) == 0
    before = out.read_bytes()
    assert cli.main([*args, '--out', str(out)]) == 1
    assert out.read_bytes() == before
    assert hashlib.sha256(path.read_bytes()).digest() == digest
    with zipfile.ZipFile(out) as z:
        assert b'17.000000 to 21.000000' in z.read('info.txt')


def test_broken_cut_never_published(tmp_path, raw, monkeypatch, capsys):
    path, tool = raw
    out = tmp_path / 'broken.zip'
    original = recording.write_report_record

    def damage(f, t, ep, last, data):
        original(f, t, ep, last, struct.pack('<Bf', 1, 5))

    monkeypatch.setattr(recording, 'write_report_record', damage)
    status = cli.main(['trim', str(path), '--from', '2', '--to', '47', '--lhtool', str(tool), '--out', str(out)])
    output = capsys.readouterr()
    assert status == 1 and 'parity FAIL' in output.err and 'PASS' not in output.out
    assert 'from recording start' in output.err and '--from 0 --to 47' in output.err
    assert not out.exists()
    assert not list(tmp_path.glob('.walkthrough-*'))


@pytest.mark.parametrize('failure', ['full', 'short', 'cancel', 'after_copy', 'flush', 'late'])
def test_atomic_output_failure_and_same_path_retry(tmp_path, raw, monkeypatch, capsys, failure):
    path, tool = raw
    folder = tmp_path / 'dest'
    out = folder / 'cut.zip'
    copy = replay._copy
    cancelled = False

    def interrupt(reader, writer, cancel, digest=None):
        nonlocal cancelled
        if isinstance(getattr(writer, 'name', None), str) and Path(writer.name).parent == folder:
            assert not out.exists() and Path(writer.name) != out
            if failure in ('full', 'short'):
                writer.write(reader.read(50))
                if failure == 'short':
                    return
                raise OSError(28, 'Disk full')
            if failure == 'cancel':
                cancelled = True
            if failure == 'after_copy':
                copy(reader, writer, cancel)
                cancelled = True
                return
        copy(reader, writer, cancel, digest)

    def disk_full(_):
        raise OSError(28, 'Disk full')

    def stop():
        return cancelled or (failure == 'late' and out.exists())

    with monkeypatch.context() as local:
        local.setattr(replay, '_copy', interrupt)
        if failure == 'flush':
            local.setattr(trim.os, 'fsync', disk_full)
        with pytest.raises(replay.RunCancelled if failure in ('cancel', 'after_copy', 'late') else OSError):
            trim.trim(path, out, start=21, end=51, lhtool=tool, cancel=stop)
    assert not list(folder.iterdir()) and 'PASS' not in capsys.readouterr().out
    trim.trim(path, out, start=21, end=51, lhtool=tool)
    assert zipfile.is_zipfile(out) and 'parity PASS' in capsys.readouterr().out


def test_active_only_rolls_back_batch_and_preserves_racing_file(tmp_path, raw, monkeypatch, capsys):
    path, tool = raw
    folder = tmp_path / 'dest'
    other = folder / 'active-002.zip'
    publish = trim._publish

    def race(outputs, cancel, cleanup):
        other.write_bytes(b'owned by someone else')
        publish(outputs, cancel, cleanup)

    monkeypatch.setattr(trim, '_publish', race)
    with pytest.raises(FileExistsError):
        trim.trim(path, folder, active_only=True, lhtool=tool)
    assert list(folder.iterdir()) == [other] and other.read_bytes() == b'owned by someone else'
    assert 'PASS' not in capsys.readouterr().out


def test_keep_initial_batch_and_only_in_window_endpoint_updates(tmp_path, raw):
    source, _ = raw
    first = next(recording.read_records(source, raw_endpoints=True))[2]
    path = tmp_path / 'joined.lhraw'
    changed = first.replace(DEVICES[0].encode(), DEVICES[1].encode())
    with gzip.open(path, 'wb') as stream:
        stream.write(recording.MAGIC + first)
        for t in (20, 19.998, 20.125):
            recording.write_report_record(stream, t, 1, True, b'a')
        stream.write(recording.MAGIC + changed)
        for t in (21, 20.875, 21.2):
            recording.write_report_record(stream, t, 1, False, b'b')
        stream.write(first)
        recording.write_report_record(stream, 22, 1, True, b'c')
    out = tmp_path / 'joined.zip'
    trim.trim(path, out, start=0, end=1, no_validate=True)
    cut = replay.intake(out, scratch=tmp_path)
    rows = list(recording.read_records(cut.recording, raw_endpoints=True))
    assert [r[2] for r in rows if r[0] == 'endpoint'] == [first, changed]
    assert [r[1] for r in rows if r[0] == 'report'] == [20, 19.998, 20.125, 20.875]
    assert rows[-1][3:] == (False, b'b')


def test_unaligned_log_and_invalid_selection(tmp_path, raw):
    source, _ = raw
    with gzip.open(source.with_suffix('.driver.jsonl.gz'), 'wt') as stream:
        stream.write(json.dumps({'t': 1, 'event': 'unrelated'}) + '\n')
    out = tmp_path / 'unrelated.zip'
    with pytest.raises(ValueError):
        trim.trim(source, out, start=1, end=float('inf'))
    assert not out.exists()
    trim.trim(source, out, start=1, end=5, no_validate=True)
    with zipfile.ZipFile(out) as z:
        assert b'No aligned driver rows' in z.read('info.txt')
        assert not any(name.endswith('.gz') for name in z.namelist())


def test_parity_rejects_missing_states_counts_and_empty_overlap(tmp_path):
    full, other = tmp_path / 'full', tmp_path / 'other'
    rows = [dict(serial='Hand', t=t, position=[0, 0, 0], state='tracking', valid=1) for t in range(4)]
    full.write_text('\n'.join(map(json.dumps, rows)))
    for altered in (rows[:-1], [rows[0], dict(rows[1], state='lost'), *rows[2:]]):
        other.write_text('\n'.join(map(json.dumps, altered)))
        with pytest.raises(ValueError):
            trim.parity(full, other, 0, 4)
    with pytest.raises(trim.NoTracking, match='no comparable'):
        trim.parity(full, full, 10, 20)


@pytest.mark.parametrize('untracked', [{2}, {1, 2, 3}])
def test_active_parts_skip_ranges_without_tracking(tmp_path, raw, monkeypatch, untracked):
    path, tool = raw
    ranges = [(0., 5.), (10., 15.), (20., 25.)]
    monkeypatch.setattr(trim, '_ranges', lambda *_: ranges)
    calls, messages = [], []

    def parity(full, cut, start, end, cancel=None):
        calls.append(start)
        if len(calls) in untracked:
            raise trim.NoTracking('no comparable valid positions after warm-up')
        return 'PASS'

    monkeypatch.setattr(trim, 'parity', parity)
    out = tmp_path / 'parts'
    outputs = trim.trim(path, out, active_only=True, lhtool=tool, scratch_dir=tmp_path / 'scratch',
                        cache_root=tmp_path / 'cache', announce=messages.append)
    kept = 3 - len(untracked)
    assert len(calls) == 3  # a longer warm-up cannot add positions to the range
    assert [p.name for p in outputs] == [f'active-{i:03}.zip' for i in range(1, kept + 1)]
    assert sorted(p.name for p in out.rglob('*')) == [p.name for p in outputs]
    count = len(untracked)
    assert messages[0] == f"Skipped {count} part{'s' if count != 1 else ''} without tracked positions."
    calls.clear()
    untracked.add(1)
    monkeypatch.setattr(trim, '_ranges', lambda *_: ranges[:1])
    with pytest.raises(trim.NoTracking, match='Choose a longer one'):
        trim.trim(path, tmp_path / 'one.zip', start=0., end=5., lhtool=tool, scratch_dir=tmp_path / 'scratch',
                  cache_root=tmp_path / 'cache')
    assert not (tmp_path / 'one.zip').exists()


def test_desktop_trim_checks_open_room(tmp_path, raw, monkeypatch):
    pytest.importorskip('imgui_bundle')
    from imgui_bundle import portable_file_dialogs
    from test_app_smoke import wait_for_worker
    from walkthrough.app.main import App

    path, tool = raw
    app = App(tmp_path / 'reports', tmp_path / 'scratch')
    app.lhtool = tool
    app.load(cli.run_all(path, tmp_path / 'original', lhtool=tool))
    room = tmp_path / 'roommap.json'
    data = json.loads(room.read_bytes())
    data['rooms'][0]['bases'][0]['pose']['position'][0] = 2
    room.write_text(json.dumps(data))
    monkeypatch.setattr(portable_file_dialogs, 'select_folder', lambda *_: None)
    app.pick_trim(dict(start_s=21, end_s=51), 1)
    app.dialog_action(tmp_path)
    wait_for_worker(app)
    assert app.error and 'Open the recording again' in app.status
    assert not (tmp_path / 'clip-1.zip').exists()


def test_active_progress_keeps_part_number_and_seconds_in_the_app(tmp_path, monkeypatch):
    pytest.importorskip('imgui_bundle')
    from types import SimpleNamespace
    from walkthrough.app import clips
    from walkthrough.app.main import App

    app = App(tmp_path, tmp_path)
    app.result = cli.RunResult(tmp_path, tmp_path / 'index.html', None, source=tmp_path / 'dance.lhraw')
    app.data = SimpleNamespace(body={'inputs': {'recording': {'sha256': '1' * 64}}})
    steps = []

    def fake(source, target, *, progress, **options):
        progress('Part 2 of 3, Replaying recording (12 s elapsed)', .8)
        return []

    monkeypatch.setattr(trim, 'trim', fake)
    monkeypatch.setattr(clips.portable_file_dialogs, 'select_folder', lambda *_: object())
    monkeypatch.setattr(app, '_start', lambda task, **kw: task(lambda *step: steps.append(step), lambda: False))
    app.pick_trim(active_only=True)
    app.dialog_action(tmp_path)
    assert '2 of 3' in steps[0][0] and '12 s elapsed' in steps[0][0] and steps[0][1] == .8


def test_desktop_trim_keeps_loaded_report(tmp_path, raw, monkeypatch):
    pytest.importorskip('imgui_bundle')
    from types import SimpleNamespace
    from imgui_bundle import portable_file_dialogs
    from walkthrough.app.main import App
    from test_app_smoke import wait_for_worker

    path, tool = raw
    app = App(tmp_path / 'reports', tmp_path / 'scratch')
    result = app.result = cli.RunResult(tmp_path, tmp_path / 'index.html', None, source=path)
    app.lhtool = tool
    app.choose_replay_priority('background')
    stages, put = [], app.events.put

    def observe(event):
        if event[0] == 'progress':
            stages.append(event[1][0])
        put(event)

    monkeypatch.setattr(app.events, 'put', observe)
    app.data = SimpleNamespace(body={'inputs': {'recording': {'sha256': hashlib.sha256(path.read_bytes()).hexdigest()}}})
    monkeypatch.setattr(portable_file_dialogs, 'select_folder', lambda *_: object())
    app.pick_trim(dict(start_s=21, end_s=51), 2)
    action = app.dialog_action
    app.dialog = None
    action(tmp_path)
    wait_for_worker(app)
    assert not app.error and app.result is result and app.status == 'Saved clip-2.zip (0:21 to 0:51).'
    assert set(stages) == {'Preparing the clip (background speed)'}
    assert (tmp_path / 'clip-2.zip').is_file()
    app.anonymize = True
    app.pick_trim(dict(start_s=21, end_s=51), 3)
    assert app.dialog is None


@pytest.mark.parametrize('stamped', [False, True])
def test_export_rebuilds_timeline_and_only_trusts_stamped_labels(tmp_path, stamped):
    from walkthrough.report import write_report
    data = timeline.build(cache(tmp_path), None)
    if stamped:
        data['anonymized'] = True
    data['devices']['Tracker 928'] = data['devices'].pop('Hand')
    data['clips'][0]['evidence'][0]['device'] = 'Tracker 928'
    write_report(tmp_path, 'timeline', 'Timeline', data, 'copied page secret')
    anonymize.apply(tmp_path, {}, shared_recording='Shared session')
    for suffix in ['json', 'html']:
        text = (tmp_path / f'timeline.{suffix}').read_text(encoding='utf-8')
        assert 'copied page secret' not in text and 'Synthetic' not in text
        assert ('Tracker 928' in text) == stamped
        assert 'Shared session' in text
    assert '<code>python -m walkthrough trim report.zip --clip 1 ' in (
        tmp_path / 'timeline.html').read_text(encoding='utf-8')


@pytest.mark.parametrize('synthetic', [False, True])
def test_share_rebuilds_timeline_and_refuses_mixed_sessions(tmp_path, monkeypatch, synthetic, demo_copy):
    pytest.importorskip('websocket')
    from dataclasses import replace
    from walkthrough import demo
    from walkthrough.app import share
    from walkthrough.report import OldReport

    result = replace(demo_copy(tmp_path / 'demo'), synthetic=synthetic, anonymized=True)
    monkeypatch.setattr(share, 'find_edge', lambda: None)
    page = result.out / 'timeline.html'
    original = page.read_text(encoding='utf-8')
    page.write_text(original.replace(demo.LABEL, 'Private recording name'), encoding='utf-8')
    assert 'Private recording name' in page.read_text(encoding='utf-8')
    bundle = share.export(result, tmp_path / 'shared', tmp_path)
    expected = original if synthetic else original.replace(demo.LABEL, 'Shared session')
    # A new label also changes the digest. Verify it before comparing the page without it.
    import re
    from walkthrough.report import verifies
    shared = bundle.out / page.name
    assert verifies(shared, json.loads((result.out / 'timeline.json').read_bytes())['session_id'])
    stamp = re.compile(r'<meta name="walkthrough-sha256" content="[0-9a-f]{64}">')
    assert stamp.sub('', shared.read_text(encoding='utf-8')) == stamp.sub('', expected)
    if synthetic:
        assert shared.read_text(encoding='utf-8') == expected

    path = result.out / 'timeline.json'
    data = json.loads(path.read_bytes())
    data['session_id'] = '0' * 16
    path.write_text(json.dumps(data), encoding='utf-8')
    with pytest.raises(OldReport, match='different sessions'):
        share.export(result, tmp_path / 'mixed', tmp_path)
    assert not (tmp_path / 'mixed').exists()


@pytest.mark.parametrize('count, expected', [(1, '1 problem event has no time'), (2, '2 problem events have no time')])
def test_active_only_warning_counts_in_words(tmp_path, monkeypatch, count, expected):
    driver = tmp_path / 'driver_log.json'
    driver.write_text(json.dumps({'replay': None}), encoding='utf-8')
    monkeypatch.setattr(trim.driver_log, 'run', lambda *args, **kwargs: driver)
    monkeypatch.setattr(trim.timeline, 'build', lambda *args: dict(unplaced_problems=count, active=[(1, 2)],
                                                                    duration_s=5))
    said = []
    ranges = trim._ranges(None, replay.ReplayResult(None, None, None), tmp_path, 0, 5, None, True, 0, 0,
                          announce=said.append)
    assert ranges == [(1, 2)] and said[0].startswith(f'WARNING: {expected} on the recording clock.')
    assert timeline_page.unplaced_warning(count).startswith(expected)


@pytest.mark.parametrize('attempt', [1, 2])
def test_do_not_save_malformed_replay(raw, tmp_path, monkeypatch, attempt):
    from walkthrough import saved

    path, tool = raw
    run = replay._run_session
    calls = []

    def broken(command, directory, *args):
        calls.append(directory)
        code = run(command, directory, *args)
        if len(calls) == attempt:
            (directory / 'trace.jsonl').write_bytes(b'{"state":')
        return code

    monkeypatch.setattr(replay, '_run_session', broken)
    with pytest.raises(ValueError):
        trim.trim(path, tmp_path / 'bad.zip', start=12., end=17., lhtool=tool)
    assert not (tmp_path / 'bad.zip').exists()
    target = tmp_path / 'good.zip'
    trim.trim(path, target, start=12., end=17., lhtool=tool)
    assert target.is_file() and len(calls) == 3
    assert len(list(saved.location().iterdir())) == 2


@pytest.mark.parametrize('damaged', [0, 1])  # the recording's analysis and the clip's
@pytest.mark.parametrize('artifact', ['trace.jsonl', 'roommap.json', 'stdout.jsonl'])
def test_retry_damaged_analysis_once(raw, tmp_path, monkeypatch, damaged, artifact):
    from walkthrough import saved

    path, tool = raw
    first = tmp_path / 'original.zip'
    trim.trim(path, first, start=12., end=17., lhtool=tool)
    entries = sorted(saved.location().iterdir())
    assert len(entries) == 2
    (entries[damaged] / artifact).write_bytes(b'{"state":')
    run, calls = replay._run_session, []

    def counted(*args):
        calls.append(args[-1])
        return run(*args)

    monkeypatch.setattr(replay, '_run_session', counted)
    second = tmp_path / 'again.zip'
    trim.trim(path, second, start=12., end=17., lhtool=tool, replay_priority='fast')
    assert second.read_bytes() == first.read_bytes() and calls == ['fast']
