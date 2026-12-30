"""OBS times and replay evidence, with no player and no real files."""
import numpy as np
import pytest

from walkthrough import replay, takes, video_sync

FOOT = 'LHR-ABCDEF01'


def marked(kind, at, end=None, **kw):
    return dict(kind=kind, device=FOOT, start_s=at, end_s=at if end is None else end, **kw)


def recording(*events, when='20260101-120000', duration=60, **extra):
    body = dict(recording='recording-' + when, session_id='a' * 16,
                devices={FOOT: dict(confirmed_role='right foot')})
    activity = dict(duration_s=duration, active=[[0, duration]], clips=[dict(evidence=events)],
                    devices={FOOT: dict(bins=[dict(activity='active')] * duration)})
    return takes.recording(body, dict(activity, **extra), dict(jumps=dict(devices={})))


def scan(tmp_path, monkeypatch, *records, name='2026-01-01 12-00-09.mp4', length=50):
    path = tmp_path / name
    path.touch()
    monkeypatch.setattr(takes, 'probe', lambda *args: length)
    monkeypatch.setattr(takes.video, 'tools', lambda _: ('ffmpeg', 'ffprobe'))
    monkeypatch.setattr(video_sync, 'motion', lambda *args: pytest.fail('unexpected movement check'))
    result = takes.scan(tmp_path, records)
    return result.videos[0]


def test_video_times_remove_glitches_and_inactive_seconds(tmp_path, monkeypatch):
    rec = recording(marked('loss', 6, 11), marked('jump', 21), marked('freeze', 30, 33),
                    marked('disconnect', 34, duration_s=5), marked('jump', 41, not_worn=True),
                    marked('jump', 59.7), active=[[0, 49], [51, 60]])
    take = scan(tmp_path, monkeypatch, rec)
    assert take.parts[0].offset == pytest.approx(9.7)
    cues = takes.cues(take)
    assert [(c.start, c.end) for c in cues if not c.glitch] == [(1.3, 11.3), (29.3, 39.3)]
    assert [c.start for c in cues if c.glitch] == [0., 11.3, 20.3, 24.3]
    text = takes.copy_times(take)
    assert '0:11.3' in text and 'Right foot jumped' in text and FOOT not in text
    assert rec.name not in text and take.path.name not in text
    assert '00:00:11,300 -->' in takes.subtitles(take)


def test_jump_before_video_is_not_a_glitch_in_the_first_frame(tmp_path, monkeypatch):
    take = scan(tmp_path, monkeypatch, recording(marked('jump', 9.6), marked('jump', 9.9)))
    assert [c.start for c in takes.cues(take) if c.glitch] == [.2]
    assert '0:00.2   Right foot jumped' in takes.copy_times(take)


def test_movement_stop_before_decoding(tmp_path, monkeypatch):
    take = scan(tmp_path, monkeypatch, recording())
    with pytest.raises(replay.RunCancelled):
        takes.refine(take, lambda: True)


def test_motion_can_be_cancelled_inside_a_long_check(tmp_path, monkeypatch):
    from contextlib import contextmanager
    from io import BytesIO
    from types import SimpleNamespace
    import sys

    frames = BytesIO(bytes(480 * 270 * 3))

    @contextmanager
    def pipe(*args, **kwargs):
        yield SimpleNamespace(stdout=frames)

    monkeypatch.setitem(sys.modules, 'cv2', SimpleNamespace())
    monkeypatch.setattr(video_sync, 'ffmpeg_pipe', pipe)
    args = SimpleNamespace(out=tmp_path, video=tmp_path / 'take.mp4', cancel=lambda: True)
    with pytest.raises(replay.RunCancelled):
        video_sync.motion('ffmpeg', args, 0, 3)


def test_midnight_two_recordings_one_video_no_bridge(tmp_path, monkeypatch):
    first = recording(marked('jump', 59), when='20260101-235900')
    last = recording(marked('loss', 1, 3), when='20260102-000040-last', duration=30)
    take = scan(tmp_path, monkeypatch, last, first, name='2026-01-01 23-59-44.MKV')
    assert [p.rec.name for p in take.parts] == [first.name, last.name]
    assert [(c.start, c.end) for c in takes.cues(take)] == [(0., 14.3), (14.3, 15.3),
                                                            (26.3, 28.3), (28.3, 50.)]
    srt = takes.subtitles(take)
    assert '00:00:26,300 --> 00:00:28,300' in srt
    assert '00:00:50,000' in srt


def test_simultaneous_marks_one_srt_track_no_overlaps(tmp_path, monkeypatch):
    take = scan(tmp_path, monkeypatch, recording(marked('loss', 15, 27), marked('jump', 20)))
    assert len([c for c in takes.cues(take) if c.glitch]) == 2
    srt = takes.subtitles(take)
    assert '00:00:10,300 --> 00:00:11,300' in srt
    blocks = srt.strip().split('\n\n')
    assert any('lost tracking' in b and 'jumped' in b for b in blocks)
    times = [b.splitlines()[1].split(' --> ') for b in blocks]
    assert all(a < b for a, b in times) and all(a[1] <= b[0] for a, b in zip(times, times[1:]))


def test_unknown_time_or_no_movement_does_not_promise_a_clear_run(tmp_path, monkeypatch):
    for extra in (dict(unplaced_problems=1), dict(devices={}), dict(active=[])):
        take = scan(tmp_path, monkeypatch, recording(marked('jump', 13), **extra))
        assert [c.glitch for c in takes.cues(take)] == [True]


def test_renamed_other_day_outside_and_200_files(tmp_path, monkeypatch):
    for n in range(200):
        (tmp_path / f'2026-01-01 12-00-05 ({n}).mp4').touch()
    for name in ('renamed.mp4', '2026-01-02 12-00-05.mp4', '2026-01-01 11-58-00.mov',
                 '2026-01-01 12-00-01.m3u8', '2026-01-01 12-01-00.mp4'):
        (tmp_path / name).touch()
    (tmp_path / 'other').mkdir()
    (tmp_path / 'other' / '2026-01-01 12-00-05.mp4').touch()
    before = set(tmp_path.iterdir())
    seen = []
    monkeypatch.setattr(takes.video, 'tools', lambda _: ('ffmpeg', 'ffprobe'))
    monkeypatch.setattr(takes, 'probe', lambda exe, path: seen.append(path) or 11.)
    monkeypatch.setattr(video_sync, 'motion', lambda *args: pytest.fail('unexpected decode'))
    result = takes.scan(tmp_path, [recording()])
    assert len(result.videos) == 200 and result.unnamed == 1 and result.outside == 3
    assert len(seen) == 201 and set(tmp_path.iterdir()) == before
    with pytest.raises(replay.RunCancelled):
        takes.scan(tmp_path, [recording()], cancel=lambda: True)


def test_only_chosen_folder_never_replace_or_write_stale_times(tmp_path, monkeypatch):
    take = scan(tmp_path, monkeypatch, recording())
    output = tmp_path / 'chosen'
    output.mkdir()
    path = output / take.path.with_suffix('.srt').name
    takes.save(take, output)
    assert path.read_text(encoding='utf-8') == takes.subtitles(take)
    assert list(tmp_path.glob('*.srt')) == []
    with pytest.raises(FileExistsError):
        takes.save(take, output)
    take.path.write_bytes(b'changed')
    with pytest.raises(ValueError):
        takes.save(take, tmp_path)
    assert list(tmp_path.glob('*.srt')) == []


def test_motion_checks_one_short_window_and_keeps_a_weak_clock(tmp_path, monkeypatch):
    take = scan(tmp_path, monkeypatch, recording(marked('jump', 26)))
    called = []
    monkeypatch.setattr(takes, 'speed', lambda *a: np.arange(3600))
    monkeypatch.setattr(video_sync, 'motion', lambda exe, args, start, length:
                        called.append((args.video, start, length)) or np.ones(length))
    for runner, delta in ((.6, 0), (.1, .5)):
        monkeypatch.setattr(video_sync, 'correlate', lambda *a: video_sync.Match(30, .7, runner))
        checked = takes.refine(take)
        assert next(c.start for c in takes.cues(checked) if c.glitch) == pytest.approx(16.3 - delta)
        assert take.parts[0].offset == 9.7
    assert len(called) == 2
    assert all(p == take.path and start >= 0 and 0 < n <= 30 * 60 and start + n <= 50*60
               for p, start, n in called)
