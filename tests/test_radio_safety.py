"""The radio history file and log reading under damaged, huge, linked, changing and out-of-order input."""

from datetime import datetime, timedelta
import io
import json
import os
from pathlib import Path
import stat
import zipfile

import pytest

from radio_fixture import A, B, C, CHANNEL_ROWS_IN_FIXTURE, TELEMETRY
from walkthrough import radio_history, replay


LINES = TELEMETRY.splitlines(keepends=True)
SUFFIX = LINES[1][23:]  # a channel row without its timestamp
windows = pytest.mark.skipif(os.name != 'nt', reason='Windows junctions')


@pytest.fixture(autouse=True)
def isolated_appdata(tmp_path, monkeypatch):
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))
    monkeypatch.setenv('APPDATA', str(tmp_path / 'roaming'))
    (tmp_path / 'local').mkdir()


@pytest.fixture
def links(tmp_path):
    """Links that point inside tmp_path only, always removed as links at teardown."""
    made = []

    def make(target, path, kind='junction'):
        assert Path(target).resolve().is_relative_to(tmp_path.resolve())
        made.append(path)
        if kind == 'junction':
            import _winapi
            _winapi.CreateJunction(str(target), str(path))
        else:
            try:
                path.symlink_to(target)
            except OSError as error:
                made.remove(path)
                pytest.skip(f'symbolic links need a privilege here: {error}')
        return path

    yield make
    for path in reversed(made):
        if os.path.lexists(path):
            if os.path.isdir(path):
                os.rmdir(path)
            else:
                os.unlink(path)


def row(when, dongle=A, loss=7):
    return f'{when:%Y-%m-%d %H:%M:%S}.{when.microsecond // 1000:03d}' + SUFFIX.replace(
        'OHDG-00000000', dongle).replace('2404=7', f'2404={loss}')


def openhouse_logs(tmp_path):
    folder = tmp_path / 'local' / 'openhouse' / 'logs'
    folder.mkdir(parents=True, exist_ok=True)
    return folder / 'openhouse.previous.txt', folder / 'openhouse.txt'


def test_history_lives_in_walkthroughs_own_radio_folder(tmp_path):
    assert radio_history.history_path() == tmp_path / 'local' / 'Walkthrough' / 'radio' / 'history.jsonl'
    previous, current = openhouse_logs(tmp_path)
    current.write_text(TELEMETRY)
    assert radio_history.update_history().added == len(LINES)
    assert sorted(path.name for path in radio_history.history_folder().iterdir()) == ['history.jsonl', 'history.lock']
    assert current.read_text() == TELEMETRY  # openhouse's log is only read


@windows
@pytest.mark.parametrize('linked', ['Walkthrough', 'radio'])
def test_linked_history_folder_is_never_written_through(tmp_path, links, linked):
    outside = tmp_path / 'outside'
    outside.mkdir()
    walkthrough = tmp_path / 'local' / 'Walkthrough'
    if linked == 'Walkthrough':
        links(outside, walkthrough)
    else:
        walkthrough.mkdir()
        links(outside, walkthrough / 'radio')
    log = tmp_path / 'log.txt'
    log.write_text(TELEMETRY)
    for call in (lambda: radio_history.update_history(sources=[log]), radio_history.load_history,
                 radio_history.clear_history):
        with pytest.raises(radio_history.HistoryError) as error:
            call()
        assert str(error.value) == radio_history.LINKED_FOLDER and 'Clear history cannot help' in str(error.value)
    assert list(outside.iterdir()) == []


@windows
def test_linked_or_hard_linked_history_file_is_refused_and_cleared_as_a_link(tmp_path, links):
    log = tmp_path / 'log.txt'
    log.write_text(LINES[1])
    radio_history.update_history(sources=[log])
    history = radio_history.history_path()
    keep = tmp_path / 'keep.jsonl'
    os.replace(history, keep)
    original = keep.read_bytes()
    os.link(keep, history)  # a hard link: the same data under two names
    for call in (lambda: radio_history.update_history(sources=[log]), radio_history.load_history):
        with pytest.raises(radio_history.HistoryError, match='link'):
            call()
    assert radio_history.clear_history() is True
    assert not os.path.lexists(history) and keep.read_bytes() == original
    folder = tmp_path / 'folder'
    folder.mkdir()
    links(folder, history)  # a junction in place of the file
    with pytest.raises(radio_history.HistoryError, match='link'):
        radio_history.load_history()
    assert radio_history.clear_history() is True
    assert not os.path.lexists(history) and folder.is_dir()


@pytest.mark.parametrize('content', [b'not json\n', b'{"type":"session","schema":2}\n', b'\xff\xfe\x00binary'])
def test_damaged_history_is_reported_and_left_unchanged_until_cleared(tmp_path, content):
    history = radio_history.history_path()
    history.parent.mkdir(parents=True)
    history.write_bytes(content)
    log = tmp_path / 'log.txt'
    log.write_text(TELEMETRY)
    with pytest.raises(radio_history.HistoryError) as error:
        radio_history.update_history(sources=[log])
    assert str(error.value) == radio_history.DAMAGED and str(tmp_path) not in str(error.value)
    assert history.read_bytes() == content
    assert radio_history.clear_history() is True and not history.exists()
    assert radio_history.update_history(sources=[log]).added == len(LINES)


def test_huge_history_is_refused_without_reading_or_overwriting(tmp_path, monkeypatch):
    log = tmp_path / 'log.txt'
    log.write_text(TELEMETRY)
    radio_history.update_history(sources=[log])
    history = radio_history.history_path()
    before = history.read_bytes()
    monkeypatch.setattr(radio_history, 'HISTORY_READ_LIMIT', len(before) - 1)
    for call in (radio_history.load_history, lambda: radio_history.update_history(sources=[log])):
        with pytest.raises(radio_history.HistoryError) as error:
            call()
        assert str(error.value) == radio_history.TOO_LARGE
    assert history.read_bytes() == before


def test_history_is_trimmed_oldest_first_to_its_size_and_age_limits(tmp_path, monkeypatch):
    log = tmp_path / 'log.txt'
    start = datetime(2024, 1, 5, 20)
    log.write_text(''.join(row(start + timedelta(minutes=i)) for i in range(100)))
    size = len(radio_history.encode_row(radio_history.parse_line(row(start))))
    monkeypatch.setattr(radio_history, 'HISTORY_LIMIT', 1024 + 40 * size)
    update = radio_history.update_history(sources=[log])
    # Only the readings that were saved count as added; the 60 the limit removes at once are too old.
    assert (update.added, update.total, update.dropped, update.too_old) == (40, 40, 0, 60)
    assert update.first == start + timedelta(minutes=60)
    again = radio_history.update_history(sources=[log])
    assert (again.added, again.total, again.dropped, again.too_old) == (0, 40, 0, 60)
    assert radio_history.history_path().stat().st_size < radio_history.HISTORY_LIMIT
    # Readings more than KEEP_DAYS before the newest one go too.
    monkeypatch.setattr(radio_history, 'HISTORY_LIMIT', 48 * 2**20)
    later = start + timedelta(days=radio_history.KEEP_DAYS, minutes=80)
    log.write_text(row(later))
    update = radio_history.update_history(sources=[log])
    assert update.first == start + timedelta(minutes=80) and update.total == 21
    assert (update.added, update.dropped, update.too_old) == (1, 20, 0)


@pytest.mark.parametrize('separate', [False, True])
def test_history_size_keeps_whole_windows(tmp_path, monkeypatch, separate):
    start = datetime(2024, 1, 5, 20)
    first, conflict, later = [radio_history.parse_line(row(when, loss=loss)) for when, loss in (
        (start, 1), (start, 9), (start + timedelta(seconds=30), 2))]
    size = sum(len(radio_history.encode_row(event)) for event in (first, later))
    monkeypatch.setattr(radio_history, 'HISTORY_LIMIT', 1024 + size)
    for i, pair in enumerate(([first, conflict], [conflict, first])):
        path = tmp_path / f'history-{i}.jsonl'
        if separate:
            radio_history.merge_history([pair[0], later], history=path)
            update = radio_history.merge_history([pair[1]], history=path)
        else:
            update = radio_history.merge_history([*pair, later], history=path)
        assert radio_history.load_history(path) == [later]
        assert update.total == 1
    if separate:
        monkeypatch.setattr(radio_history, 'HISTORY_LIMIT', 1024 + len(radio_history.encode_row(first)))
        path = tmp_path / 'single.jsonl'
        radio_history.merge_history([first], history=path)
        radio_history.merge_history([conflict], history=path)
        assert radio_history.load_history(path) == []


def test_future_rows_are_skipped_so_they_cannot_hide_or_evict_real_readings(tmp_path, monkeypatch):
    now = datetime(2026, 3, 1, 12)
    monkeypatch.setattr(radio_history, '_now', lambda: now)
    log = tmp_path / 'log.txt'
    log.write_text(row(now - timedelta(hours=1)) + row(now + timedelta(days=400)) + row(now + timedelta(hours=2)))
    update = radio_history.update_history(sources=[log])
    assert (update.added, update.skipped) == (2, 1)
    assert update.last == now + timedelta(hours=2)
    events, limited = radio_history.view_events()
    assert len(events) == 2 and not limited


def test_clock_jumps_dst_and_out_of_order_rows(tmp_path):
    log = tmp_path / 'log.txt'
    autumn = datetime(2026, 10, 25, 2, 30)
    # The same local hour twice (clocks set back), a jump back by a day, then rows out of order.
    rows = [row(autumn), row(autumn + timedelta(seconds=30)), row(autumn + timedelta(milliseconds=1)),
            row(autumn - timedelta(days=1)), row(autumn + timedelta(hours=1)), row(autumn - timedelta(minutes=5))]
    log.write_text(''.join(rows))
    update = radio_history.update_history(sources=[log])
    assert update.added == 6 and update.first == autumn - timedelta(days=1)
    times = [event['time'] for event in radio_history.load_history()]
    assert times == sorted(times) and len(times) == 6
    assert radio_history.update_history(sources=[log]).added == 0


def test_same_rows_from_live_log_watch_file_and_bug_report_zip_count_once(tmp_path):
    previous, current = openhouse_logs(tmp_path)
    previous.write_text(''.join(LINES[:5]))
    current.write_text(''.join(LINES[5:]))
    report = tmp_path / 'openhouse-report.zip'
    with zipfile.ZipFile(report, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('logs/openhouse.txt', TELEMETRY)
        archive.writestr('logs/openhouse.previous.txt', LINES[0])
        archive.writestr('recording/other.txt', TELEMETRY.replace('2404=7', '2404=9'))
    watch = tmp_path / 'watch.jsonl'
    with watch.open('w') as output:
        radio_history.write_header(output, 'room', datetime(2026, 1, 5), datetime(2026, 1, 7), 'log')
        for line in LINES:
            radio_history.write_row(output, radio_history.parse_line(line))
    assert radio_history.update_history().added == len(LINES)
    for sources in ([report], [watch], [report, watch, current, previous]):
        assert radio_history.update_history(sources=sources).added == 0
    events = radio_history.load_history()
    assert len([event for event in events if event['type'] == 'channels']) == CHANNEL_ROWS_IN_FIXTURE
    assert radio_history.read_sources([report]) == radio_history.read_sources([previous, current])


@pytest.mark.parametrize('content', [b'not a zip', b'PK\x03\x04' + b'\0' * 40])
def test_bad_zip_is_a_plain_message(tmp_path, content):
    report = tmp_path / 'private-name.zip'
    report.write_bytes(content)
    with pytest.raises(replay.InputError) as error:
        radio_history.update_history(sources=[report])
    assert str(error.value) == radio_history.BAD_ZIP
    assert not radio_history.history_path().exists()


def test_zip_without_openhouse_logs_adds_nothing(tmp_path):
    report = tmp_path / 'report.zip'
    with zipfile.ZipFile(report, 'w') as archive:
        archive.writestr('steamvr/vrserver.txt', TELEMETRY)
    assert radio_history.update_history(sources=[report]) == radio_history.HistoryUpdate(0, None, None, None)


def test_huge_zip_member_is_read_only_up_to_the_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(radio_history, 'SOURCE_LIMIT', len(LINES[1]) * 3)
    report = tmp_path / 'report.zip'
    with zipfile.ZipFile(report, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('logs/openhouse.txt', LINES[2] + LINES[1] * 1000 + LINES[3])
    update = radio_history.update_history(sources=[report])
    # The newest part is kept: the last rows, never the first.
    assert (update.added, update.partial) == (2, 1)
    assert [event['type'] for event in radio_history.load_history()] == ['channels', 'sync']


def test_malformed_binary_and_overlong_lines_are_skipped(tmp_path, monkeypatch):
    monkeypatch.setattr(radio_history, 'LINE_LIMIT', 4096)
    log = tmp_path / 'log.txt'
    garbage = bytes(range(256)) * 64
    log.write_bytes(garbage + b'\n' + b'x' * 10000 + LINES[3].encode() + LINES[1].encode()
                    + b'\x00' * 100 + b'\n' + LINES[1].replace('2404=7', '2404=').encode()
                    + LINES[2].encode() + b'\r\n' + LINES[4][:40].encode())
    events = radio_history.read_sources([log])
    # The sync row shares its line with the overlong run of x and is skipped with it.
    assert events == [radio_history.parse_line(LINES[i]) for i in (1, 2)]


def test_truncated_log_ignores_its_unfinished_last_line(tmp_path):
    log = tmp_path / 'log.txt'
    log.write_text(LINES[1] + LINES[2][:-5])
    assert radio_history.read_sources([log]) == [radio_history.parse_line(LINES[1])]


def test_huge_log_is_read_from_its_newest_part(tmp_path, monkeypatch):
    log = tmp_path / 'openhouse.txt'
    older = [row(datetime(2026, 1, 5, 19) + timedelta(minutes=i)) for i in range(50)]
    newer = row(datetime(2026, 1, 6, 19))
    log.write_text(''.join(older) + newer)
    monkeypatch.setattr(radio_history, 'SOURCE_LIMIT', len(newer) * 3 + 5)
    update = radio_history.update_history(sources=[log])
    assert (update.added, update.partial) == (3, 1)
    assert update.last == datetime(2026, 1, 6, 19)


def test_log_being_appended_while_read_is_read_up_to_its_size_when_opened(tmp_path, monkeypatch):
    log = tmp_path / 'openhouse.txt'
    log.write_text(LINES[1])
    lines = radio_history._bounded_lines

    def append_while_reading(stream, limit, cancel=None):
        with log.open('a') as writer:  # openhouse keeps writing during the read
            writer.write(LINES[2] + LINES[4][:30])
        yield from lines(stream, limit, cancel)

    monkeypatch.setattr(radio_history, '_bounded_lines', append_while_reading)
    assert radio_history.update_history(sources=[log]).added == 1
    monkeypatch.setattr(radio_history, '_bounded_lines', lines)
    with log.open('a') as writer:
        writer.write(LINES[4][30:])
    assert radio_history.update_history(sources=[log]).added == 2


def test_empty_and_missing_history(tmp_path):
    assert radio_history.load_history() == []
    assert radio_history.view_events() == ([], False)
    assert radio_history.clear_history() is False
    history = radio_history.history_path()
    history.parent.mkdir(parents=True)
    history.touch()
    assert radio_history.load_history() == []
    assert radio_history.clear_history() is True


def test_history_refuses_a_lock_file_that_is_a_link(tmp_path, links):
    log = tmp_path / 'log.txt'
    log.write_text(LINES[1])
    folder = radio_history.history_folder()
    folder.mkdir(parents=True)
    target = tmp_path / 'outside.txt'
    target.write_text('keep')
    links(target, folder / 'history.lock', kind='symlink')
    with pytest.raises(radio_history.HistoryError, match='link'):
        radio_history.update_history(sources=[log])
    assert target.read_text() == 'keep' and not radio_history.history_path().exists()


def test_watch_history_saves_new_rows_and_stops_promptly(tmp_path, monkeypatch):
    from threading import Event, Thread

    previous, current = openhouse_logs(tmp_path)
    current.write_text(LINES[1])  # already in the log before the watch: the startup update covers it
    now = datetime(2026, 1, 5, 19, 59, 50)
    monkeypatch.setattr(radio_history, '_now', lambda: now)
    stop, flushed, primed = Event(), [], Event()
    result = []
    tail = radio_history.LogTail

    class Primed(tail):
        def __init__(self, active):
            super().__init__(active)
            primed.set()

    monkeypatch.setattr(radio_history, 'LogTail', Primed)
    thread = Thread(target=lambda: result.append(radio_history.watch_history(
        stop=stop, flush_seconds=0, on_flush=flushed.append)))
    thread.start()
    assert primed.wait(10)
    with current.open('a') as writer:
        writer.write(LINES[2] + LINES[4])
    deadline = datetime.now() + timedelta(seconds=10)
    while not flushed and datetime.now() < deadline:
        stop.wait(.05)
    stop.set()
    thread.join(5)
    assert not thread.is_alive() and result == [2]
    assert [event['dongle'] for event in radio_history.load_history()] == [C, B]


def test_summary_counts_sync_health_and_day_evening_coverage():
    events = [radio_history.parse_line(line) for line in LINES]
    summary = radio_history.summary(events)
    assert summary['readings'] == len(LINES) and summary['channel_readings'] == CHANNEL_ROWS_IN_FIXTURE
    assert summary['days_with_readings'] == 2
    b = summary['receivers'][B]
    assert (b['day_readings'], b['evening_readings'], b['days'], b['evenings']) == (1, 2, 1, 1)
    assert (b['sync_windows'], b['leading_windows'], b['cycle_restarts'], b['repeater_events']) == (1, 1, 3, 1)
    assert b['cycle_restarts_per_hour'] == 360.0
    assert summary['receivers'][A]['following_windows'] == 1
    assert 'enough_for_split' not in summary
    text = json.dumps(summary)
    assert '2026' not in text and ':' not in text.replace('": ', '')


def test_relative_days_count_early_morning_to_the_evening_before():
    events = [dict(radio_history.parse_line(LINES[1]), time=when) for when in (
        datetime(2026, 1, 5, 21), datetime(2026, 1, 6, 5, 59), datetime(2026, 1, 6, 6), datetime(2026, 1, 9, 1))]
    days = radio_history.relative_days(events)
    assert [days[radio_history.period_day(event['time'])] for event in events] == [1, 1, 2, 4]


def test_tail_drops_an_overlong_unfinished_line_and_reads_in_bounded_chunks(tmp_path, monkeypatch):
    monkeypatch.setattr(radio_history, 'LINE_LIMIT', 1024)
    monkeypatch.setattr(radio_history.LogTail, 'CHUNK', 4096)
    log = tmp_path / 'openhouse.txt'
    log.write_bytes(b'')
    tail = radio_history.LogTail(log)
    with log.open('ab') as writer:
        writer.write(b'y' * 3000)  # half of a line that never ends: it is not kept in memory
    assert tail.read() == [] and all(len(rest) == 0 for _, _, rest in tail.positions.values())
    with log.open('ab') as writer:
        writer.write(b'\n' + (LINES[1] * 40).encode())
    events = []
    for _ in range(10):  # each read takes at most one chunk
        events += tail.read()
    assert len(events) == 40


def test_watch_history_ctrl_c_saves_what_it_has(tmp_path, monkeypatch):
    from threading import Event

    previous, current = openhouse_logs(tmp_path)
    current.write_text('')
    monkeypatch.setattr(radio_history, '_now', lambda: radio_history.parse_line(LINES[0])['time'])
    reads = iter([[], [radio_history.parse_line(LINES[1])], KeyboardInterrupt, [radio_history.parse_line(LINES[2])]])

    def read(self, prime=False):
        if prime:
            return []
        value = next(reads)
        if value is KeyboardInterrupt:
            raise KeyboardInterrupt
        return value

    monkeypatch.setattr(radio_history.LogTail, 'read', read)
    assert radio_history.watch_history(stop=Event(), flush_seconds=3600) == 2
    assert len(radio_history.load_history()) == 2


def test_new_readings_after_the_last_saved_one_are_appended_in_place(tmp_path):
    log = tmp_path / 'log.txt'
    start = datetime(2026, 1, 5, 20)
    log.write_text(''.join(row(start + timedelta(minutes=i)) for i in range(10)))
    radio_history.update_history(sources=[log])
    history = radio_history.history_path()
    before = history.stat()
    log.write_text(''.join(row(start + timedelta(minutes=i)) for i in range(10, 15)))
    update = radio_history.update_history(sources=[log])
    after = history.stat()
    assert (update.added, update.total, update.first) == (5, 15, start)
    assert after.st_ino == before.st_ino and after.st_size > before.st_size  # appended, not replaced
    times = [event['time'] for event in radio_history.load_history()]
    assert times == [start + timedelta(minutes=i) for i in range(15)]
    # An older reading puts the file out of order if appended: the file is replaced, still sorted.
    log.write_text(row(start - timedelta(minutes=1)))
    update = radio_history.update_history(sources=[log])
    assert (update.added, update.total) == (1, 16) and history.stat().st_ino != after.st_ino
    times = [event['time'] for event in radio_history.load_history()]
    assert times == sorted(times) and len(times) == 16


def test_append_after_an_unfinished_line_and_at_the_size_limit(tmp_path, monkeypatch):
    log = tmp_path / 'log.txt'
    start = datetime(2026, 1, 5, 20)
    log.write_text(''.join(row(start + timedelta(minutes=i)) for i in range(5)))
    radio_history.update_history(sources=[log])
    history = radio_history.history_path()
    with history.open('ab') as output:
        output.write(b'{"time":"2026-01-05T21')  # a writer stopped mid-row: never glued to the next row
    log.write_text(row(start + timedelta(minutes=10)))
    assert radio_history.update_history(sources=[log]).added == 1
    assert len(radio_history.load_history()) == 6
    size = len(radio_history.encode_row(radio_history.parse_line(row(start))))
    rows = history.stat().st_size - len(history.read_bytes().split(b'\n', 1)[0]) - 1
    monkeypatch.setattr(radio_history, 'HISTORY_LIMIT', rows + size - 1 + 1024)
    log.write_text(row(start + timedelta(minutes=11)))
    update = radio_history.update_history(sources=[log])
    assert (update.added, update.dropped) == (1, 1)  # too big to append: rewritten and trimmed


def test_append_refuses_a_history_swapped_for_a_link(tmp_path, monkeypatch, links):
    log = tmp_path / 'log.txt'
    start = datetime(2026, 1, 5, 20)
    log.write_text(row(start))
    radio_history.update_history(sources=[log])
    history = radio_history.history_path()
    target = tmp_path / 'outside.jsonl'
    state = radio_history._saved_state

    def swap(path):
        saved = state(path)
        os.replace(history, target)  # between the check and the append
        links(target, history, kind='symlink')
        return saved

    monkeypatch.setattr(radio_history, '_saved_state', swap)
    before = target.read_bytes() if target.exists() else None
    log.write_text(row(start + timedelta(minutes=1)))
    with pytest.raises(radio_history.HistoryError, match='link'):
        radio_history.update_history(sources=[log])
    assert before is None and len(target.read_bytes().splitlines()) == 2  # header and the one saved row


def test_stale_staged_files_are_removed_but_not_links_or_other_names(tmp_path, links):
    log = tmp_path / 'log.txt'
    log.write_text(LINES[1])
    folder = radio_history.history_folder()
    folder.mkdir(parents=True)
    stale = folder / 'history.4242.0a1b2c3d.new'
    stale.write_text('half written')
    other = folder / 'notes.new'
    other.write_text('keep')
    outside = tmp_path / 'outside.txt'
    outside.write_text('keep')
    linked = links(outside, folder / 'history.4243.0a1b2c3d.new', kind='symlink')
    radio_history.update_history(sources=[log])
    assert not stale.exists() and other.read_text() == 'keep'
    assert os.path.lexists(linked) and outside.read_text() == 'keep'


@windows
def test_openhouse_logs_are_read_through_a_junction_and_never_written(tmp_path, links):
    moved = tmp_path / 'other-drive' / 'logs'
    moved.mkdir(parents=True)
    (moved / 'openhouse.txt').write_text(TELEMETRY)
    (tmp_path / 'local' / 'openhouse').mkdir()
    links(moved, tmp_path / 'local' / 'openhouse' / 'logs')  # people may move the logs folder to another drive with a junction
    before = {path.name: (path.stat().st_mtime_ns, path.read_bytes()) for path in moved.iterdir()}
    assert radio_history.update_history().added == len(LINES)
    assert {path.name: (path.stat().st_mtime_ns, path.read_bytes()) for path in moved.iterdir()} == before
    assert radio_history.history_path().is_file()


def test_split_status_is_suggests_answer():
    now = datetime(2026, 2, 10, 10)
    a_home, b_home = radio_history.FREQUENCIES[:5], radio_history.FREQUENCIES[5:10]

    def readings(dongle, home, start, count, loss):
        return [radio_history.parse_line(row(start + timedelta(seconds=30 * i), dongle, loss).replace(
            'home 0217, mask 0013 (3/5 on), avg loss%: 2404=' + str(loss) + ' 2409=1 2414=off 2424=8 2449=off',
            f"home {sum(1 << radio_history.FREQUENCIES.index(f) for f in home):04X}, mask "
            f"{sum(1 << radio_history.FREQUENCIES.index(f) for f in home):04X} (5/5 on), avg loss%: "
            + ' '.join(f'{f}={loss}' for f in home))) for i in range(count)]

    # Two receivers that never left their own channels: enough readings, nothing to compare.
    stable = readings(A, a_home, now, 30, 5) + readings(B, b_home, now, 30, 5)
    # A receiver measured on two homes, and one that stopped a month ago: a suggestion for A.
    moved = (readings(A, b_home, now, 60, 1) + readings(A, a_home, now + timedelta(minutes=40), 60, 12)
             + readings(B, b_home, now - timedelta(days=30), 5, 3))
    for events in (stable, moved):
        assert all(events)
        status = radio_history.split_status(events)
        split = radio_history.suggest_split(events, {}, dongles=radio_history.recent_dongles(events))
        for period in ('day', 'evening'):
            assert status[period] == dict(suggestion=split['reasons'][period] is None,
                                          reason=split['reasons'][period])
    assert radio_history.split_status(stable)['day']['reason'].startswith('Each receiver has only been measured')
    assert radio_history.split_status(moved)['day'] == dict(suggestion=True, reason=None)
    assert radio_history.suggest_split(moved, {}, dongles=[A])['day'][A]['proposed'] == list(b_home)
    many = [dict(stable[0], dongle=f'OHDG-{n}') for n in ('00000000', '11223344', '1A2B3C4D', 'ABCDEF01')]
    assert radio_history.split_status(many)['day']['reason'].startswith('4 receivers need 20 separate channels')


def test_append_takes_readings_that_share_the_last_saved_timestamp(tmp_path):
    log = tmp_path / 'log.txt'
    start = datetime(2026, 1, 5, 20)
    log.write_text(row(start) + row(start + timedelta(minutes=1)))
    radio_history.update_history(sources=[log])
    history = radio_history.history_path()
    inode = history.stat().st_ino
    # The same last row again plus another receiver at that very time and a later row: appended, no duplicate.
    log.write_text(row(start + timedelta(minutes=1)) + row(start + timedelta(minutes=1), B)
                   + row(start + timedelta(minutes=2)))
    update = radio_history.update_history(sources=[log])
    assert (update.added, update.total) == (2, 4) and history.stat().st_ino == inode
    assert len(radio_history.load_history()) == 4
    assert radio_history.update_history(sources=[log]).added == 0 and history.stat().st_ino == inode


def test_one_zip_unpacks_at_most_its_scan_budget_over_all_logs(tmp_path, monkeypatch):
    monkeypatch.setattr(radio_history, 'ZIP_SCAN_LIMIT', len(LINES[1]) * 4 + len(LINES[2]) * 2)
    report = tmp_path / 'report.zip'
    with zipfile.ZipFile(report, 'w', zipfile.ZIP_DEFLATED) as archive:
        archive.writestr('logs/openhouse.previous.txt', LINES[2] * 50 + LINES[3])
        archive.writestr('logs/openhouse.txt', LINES[1] * 4)
    update = radio_history.update_history(sources=[report])
    # The current log, read first, uses four lines of the budget, the previous one two more: never the whole member.
    assert update.partial == 1 and update.added == 2
    assert [event['type'] for event in radio_history.load_history()] == ['channels', 'channels']


@pytest.mark.parametrize('data', [
    b'x' * 300,  # one unfinished line longer than the budget
    b'ok\n' * 10 + b'unfinished',  # complete lines, then one still being written
    b'y' * 400 + b'\n' + b'z' * 20 + b'\n',  # a line cut by the budget, then more
])
def test_zip_budget_charges_every_byte_read_not_only_kept_lines(data):
    stream = io.BytesIO(data)
    _, _, unpacked = radio_history._tail_lines(stream, scan=256)
    assert unpacked == stream.tell() > 0
