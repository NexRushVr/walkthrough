from copy import deepcopy
from datetime import datetime, time, timedelta
from io import StringIO
import json
import multiprocessing
import os
from pathlib import Path
import re
import threading
from time import sleep
from unittest.mock import patch

import pytest

from radio_fixture import A, B, C, CHANNEL_ROWS_IN_FIXTURE, D, TELEMETRY
from walkthrough import radio_history


LINES = TELEMETRY.splitlines(keepends=True)


@pytest.fixture(autouse=True)
def isolated_appdata(tmp_path, monkeypatch):
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    monkeypatch.setenv('APPDATA', str(tmp_path / 'roaming'))


def test_conflicting_sync_windows(tmp_path):
    first = radio_history.parse_line(LINES[3])
    conflict = dict(first, losses=50, restarts=3)
    later = dict(first, time=first['time'] + timedelta(seconds=30))
    for i, pair in enumerate(([first, conflict], [conflict, first])):
        path = tmp_path / f'history-{i}.jsonl'
        for reading in pair:
            radio_history.merge_history([reading], history=path)
        loaded = radio_history.load_history(path)
        assert len(loaded) == 2
        disputed, = radio_history.summary(loaded)['receivers'].values()
        assert disputed['sync_windows'] == 0 and disputed['sync_losses_per_hour'] is None
        radio_history.merge_history([later, later], history=path)
        events, _ = radio_history.view_events(path)
        summary, = radio_history.summary(events)['receivers'].values()
        assert summary['sync_windows'] == 1
        assert summary['sync_losses'] == later['losses'] and summary['cycle_restarts'] == 0


def test_actual_channel_rows_preserve_zero_off_and_end_mask():
    event = radio_history.parse_line(LINES[4])
    assert event['time'] == datetime(2026, 1, 5, 20, 0, 5, 400000)
    assert (event['dongle'], event['home'], event['mask']) == (B, 0x01E8, 0x0160)
    assert event['loss']['2439'] == 0
    assert event['loss']['2419'] is None
    assert radio_history.mask_channels(event['mask']) == (2429, 2434, 2444)
    assert '2479' not in event['loss']


def test_full_receiver_spellings_share_chart_summary_and_split(tmp_path):
    from walkthrough import radio_page

    serial = D.removeprefix('OHDG-') * 2
    driver = 'OHDG-' + serial
    first = dict(radio_history.parse_line(LINES[1]), dongle=driver)
    second = dict(first, dongle=serial.lower(), time=first['time'] + timedelta(seconds=5))
    events = [first, second]
    names = radio_page.aliases(events)
    charts = radio_page.clock_maps(events, names, anonymous=True)
    assert len(charts) == 1 and charts[0]['measured'][0] == [2, 0]
    assert radio_history.recent_dongles(events) == [serial]
    summary, = radio_history.summary(events)['receivers'].values()
    assert summary['day_readings'] == 2
    duplicate = dict(first, dongle=serial)
    assert radio_history.summary([*events, duplicate])['channel_readings'] == 2
    split = radio_history.suggest_split([*events, duplicate], {}, dongles=[driver, serial])
    assert list(split['current']) == [serial] and split['day'][serial]['windows'] == 2
    with pytest.raises(radio_history.NoSplit, match='disagree'):
        radio_history.suggest_split([first, dict(duplicate, mask=0)], {})

    # The full ID shares its suffix with a short ID. Neither short ID is an alias.
    rows = [*events, duplicate, dict(first, dongle=D), dict(first, dongle=A)]
    assert radio_history.merge_history(rows).added == 4
    saved = radio_history.load_history()
    assert {row['dongle'] for row in saved} == {serial, D, A}
    assert len(radio_page.clock_maps(saved, radio_page.aliases(saved), anonymous=True)) == 3

    # An older watch or saved history can contain both spellings, including at the append boundary.
    path = tmp_path / 'old.jsonl'
    with path.open('w') as output:
        radio_history.write_header(output, '', first['time'], second['time'], 'history')
        for row in (first, duplicate, second):
            radio_history.write_row(output, row)
    expected = [duplicate, dict(second, dongle=serial)]
    assert radio_history.read_sources([path]) == radio_history.load_history(path) == expected
    assert radio_history.merge_history([dict(second, dongle=driver)], history=path).added == 0
    with path.open('a') as output:
        radio_history.write_row(output, dict(second, dongle=driver, mask=0))
    with pytest.raises(radio_history.NoSplit, match='disagree'):
        radio_history.suggest_split(radio_history.load_history(path), {})


def test_split_matches_full_receiver_setting_without_adding_an_alias():
    serial = D.removeprefix('OHDG-') * 2
    driver = 'OHDG-' + serial
    event = dict(radio_history.parse_line(LINES[1]), dongle=serial.lower())
    channels = list(radio_history.FREQUENCIES[:5])
    policy = {'dongles': {driver: {'mode': 'whitelist', 'channels': channels}}}
    split = radio_history.suggest_split([event], policy, dongles=[serial])
    assert split['current'] == {serial: tuple(channels)} and not split['excluded']
    block = radio_history.settings_block(policy, split, 'day')
    assert list(block['doormanChannels']['dongles']) == [driver]
    policy['dongles'][serial] = {'mode': 'whitelist', 'channels': channels[1:]}
    with pytest.raises(radio_history.NoSplit, match='disagree'):
        radio_history.suggest_split([event], policy)


def test_link_sync_and_repeater_payloads():
    rows = [radio_history.parse_line(line) for line in LINES]
    assert rows[0]['slots']['3'] == {
        'loss': 8.9, 'rssi_dbm': [-53, -49], 'repeater_answers': 160, 'repeater_share_pct': 2.4,
    }
    direct = LINES[7].split(', 207 answers')[0]
    assert 'repeater_answers' not in radio_history.parse_line(direct)['slots']['0']
    assert (rows[3]['role'], rows[3]['losses']) == ('following', 2)
    assert (rows[5]['role'], rows[5]['restarts']) == ('leading', 3)
    assert (rows[6]['mask'], rows[6]['state']) == (3, 'relaying')
    assert 'DEADBEEF' not in str(rows[6])
    assert radio_history.parse_line('unrelated log line') is None


def test_tail_drains_rotation_with_a_partially_written_row(tmp_path):
    active = tmp_path / 'openhouse.txt'
    previous = tmp_path / 'openhouse.previous.txt'
    previous.write_bytes(LINES[0].encode())
    active.write_bytes(LINES[1].encode())
    tail = radio_history.LogTail(active)
    assert tail.read() == []
    with active.open('ab') as output:
        output.write(LINES[2][:-12].encode())
    assert tail.read() == []
    with active.open('ab') as output:
        output.write(LINES[2][-12:].encode())
    active.replace(previous)
    active.write_bytes(LINES[3].encode())
    assert tail.read() == [radio_history.parse_line(line) for line in LINES[2:4]]
    assert tail.read() == []
    active.write_bytes(b'unrelated first line\n' + LINES[4].encode())
    assert tail.read() == [radio_history.parse_line(LINES[4])]


@pytest.mark.skipif(os.name != 'nt', reason='Windows file sharing')
def test_reading_does_not_block_log_rotation(tmp_path):
    current = tmp_path / 'openhouse.txt'
    previous = tmp_path / 'openhouse.previous.txt'
    current.write_bytes(TELEMETRY.encode())
    with radio_history.open_tailed_file(current) as source:
        os.replace(current, previous)
        assert source.read() == TELEMETRY.encode()


@pytest.fixture
def watched(tmp_path):
    log = tmp_path / 'openhouse.txt'
    output = tmp_path / 'watch.jsonl'
    start = datetime(2026, 1, 5, 19, 59)
    with patch.object(radio_history, 'time') as clock, patch.object(
        radio_history, 'datetime', wraps=datetime
    ) as local:
        local.now.side_effect = [start, start + timedelta(hours=11)]
        clock.monotonic.side_effect = [0, 0, 0, 1, 1, 39600]
        log.write_bytes(b'')

        def append_on_first_poll(delay):
            if clock.sleep.call_count == 1:
                log.write_text(TELEMETRY, encoding='utf-8')

        clock.sleep.side_effect = append_on_first_poll
        assert radio_history.watch(log, output, 39600, 'sample') == len(LINES)
    return log, output


def test_passive_watch_writes_new_rows_in_the_import_format(watched):
    log, output = watched
    rows = [json.loads(line) for line in output.read_text(encoding='utf-8').splitlines()]
    assert rows[0] == {
        'type': 'session', 'schema': 1, 'label': 'sample', 'source': 'log',
        'since': '2026-01-05T19:59:00.000', 'until': '2026-01-06T06:59:00.000',
    }
    assert rows[2]['loss']['2404'] == 7
    assert rows[-1] == {'type': 'end', 'time': '2026-01-06T06:59:00.000'}
    with pytest.raises(FileExistsError):
        radio_history.watch(log, output, 0, 'repeat')


@pytest.mark.parametrize('root', ['openhouse', 'roaming/lh'])
def test_watch_rejects_protected_output(tmp_path, root):
    output = tmp_path / root / 'watch.jsonl'
    output.parent.mkdir(parents=True)
    with patch.object(radio_history, 'LogTail') as tail:
        with pytest.raises(ValueError, match='scratch'):
            radio_history.watch(tmp_path / 'log.txt', output, 0, 'sample')
        tail.assert_not_called()
    assert not output.exists()


@pytest.mark.parametrize('interrupt', [False, True])
def test_watch_captures_row_during_final_sleep(tmp_path, interrupt):
    log = tmp_path / 'openhouse.txt'
    log.write_bytes(b'')
    output = tmp_path / 'watch.jsonl'
    start = datetime(2026, 1, 5, 19, 59, 45)

    def finish_sleep(delay):
        assert delay == 0.5
        log.write_text(LINES[1] + LINES[2])  # One within the interval, one timestamped later.
        if interrupt:
            raise KeyboardInterrupt

    with patch.object(radio_history, 'time') as clock, patch.object(
        radio_history, 'datetime', wraps=datetime
    ) as local:
        local.now.side_effect = [start, start + timedelta(seconds=0.5)]
        clock.monotonic.side_effect = [0, 0, 0, 0.5]
        clock.sleep.side_effect = finish_sleep
        assert radio_history.watch(log, output, 0.5, 'sample') == 2
    assert radio_history.read_session(output).events == [radio_history.parse_line(line) for line in LINES[1:3]]
    assert json.loads(output.read_bytes().splitlines()[-1])['type'] == 'end'


def test_interrupted_watch_ends_session(tmp_path):
    output = tmp_path / 'watch.jsonl'
    with patch.object(radio_history.LogTail, 'read', side_effect=[[], KeyboardInterrupt, []]):
        assert radio_history.watch(tmp_path / 'missing.txt', output, 60, 'sample') == 0
    assert json.loads(output.read_bytes().splitlines()[-1])['type'] == 'end'


def test_invalid_driver_date_between_valid_rows(tmp_path):
    log, output = tmp_path / 'log.txt', tmp_path / 'watch.jsonl'
    rows = LINES[1] + LINES[1].replace('01-05', '02-30') + LINES[2]
    log.write_text(rows)
    good = [radio_history.parse_line(line) for line in LINES[1:3]]
    assert radio_history.read_sources([log]) == good
    log.write_bytes(b'')
    with patch.object(radio_history, 'datetime', wraps=datetime) as local, patch.object(radio_history, 'time') as clock:
        local.now.return_value = datetime(2026, 1, 5, 19)
        clock.monotonic.side_effect = [0, 0, 0, 1]
        clock.sleep.side_effect = lambda _: log.write_text(rows)
        assert radio_history.watch(log, output, 1, 'sample') == 2
    assert radio_history.read_sources([output]) == good


@pytest.mark.parametrize('mixed', [False, True])
def test_explicit_missing_log_raises(tmp_path, mixed):
    log = tmp_path / 'valid.txt'
    log.write_text(LINES[1])
    missing = tmp_path / 'missing.txt'
    paths = [log, missing] if mixed else [missing]
    history = tmp_path / 'history.jsonl'
    with pytest.raises(FileNotFoundError, match='missing.txt'):
        radio_history.read_sources(paths)
    with pytest.raises(FileNotFoundError, match='missing.txt'):
        radio_history.update_history(history=history, sources=paths)
    assert not history.exists()


def test_only_identical_rows_in_previous_and_current_log_are_counted_once(tmp_path):
    prev = tmp_path / 'openhouse.previous.txt'
    cur = tmp_path / 'openhouse.txt'
    prev.write_bytes(TELEMETRY.encode())
    cur.write_bytes(TELEMETRY.replace('2404=7', '2404=9').encode())
    events = radio_history.read_sources([prev, cur])
    channels = [e for e in events if e['type'] == 'channels']
    assert len(channels) == CHANNEL_ROWS_IN_FIXTURE + 1
    assert {row['loss']['2404'] for row in channels[:2]} == {7, 9}
    with pytest.raises(radio_history.NoSplit, match='disagree'):
        radio_history.suggest_split(events, {})


def test_repeater_changes_at_same_time_survive_dedupe(tmp_path):
    log = tmp_path / 'openhouse.txt'
    line = LINES[6]
    log.write_text(line * 2 + line.replace('relaying', 'standby') + line.replace('0x3', '0x1'))
    history = tmp_path / 'history.jsonl'
    assert radio_history.update_history(history=history, sources=[log]).added == 3
    assert radio_history.update_history(history=history, sources=[log]).added == 0
    assert [(e['mask'], e['state']) for e in radio_history.read_sources([history])] == [
        (3, 'relaying'), (3, 'standby'), (1, 'relaying'),
    ]


def test_jsonl_and_log_overlap_dedupes(watched):
    log, output = watched
    assert radio_history.read_sources([output, log]) == radio_history.read_sources([log])


def test_log_and_jsonl_give_identical_events(watched):
    log, output = watched
    events = radio_history.read_sources([log])
    assert events == radio_history.read_sources([output])
    assert all(isinstance(e['time'], datetime) and e['time'].tzinfo is None for e in events)
    assert events[1]['loss']['2404'] == 7


def test_lab_watch_file_loads(tmp_path):
    watch = tmp_path / 'lab.jsonl'
    watch.write_text(
        '{"type":"session","schema":1,"label":"sample","since":"2026-01-05T19:59:00.000",'
        '"until":"2026-01-05T20:00:00.000","source":"log"}\n'
        '{"time":"2026-01-05T19:59:45.100","dongle":"OHDG-00000000","type":"channels",'
        '"home":535,"mask":19,"loss":{"2404":7,"2409":1,"2414":null,"2424":8,"2449":null}}\n'
        '{"type":"end","time":"2026-01-05T20:00:00.000"}\n'
    )
    assert radio_history.read_sources([watch]) == [radio_history.parse_line(LINES[1])]


def test_write_row_accepts_lab_timestamps_and_local_datetimes():
    event = radio_history.parse_line(LINES[1])
    lab_row = dict(event, time='2026-01-05T19:59:45.100')
    output = StringIO()
    radio_history.write_row(output, lab_row)
    radio_history.write_row(output, event)
    assert [json.loads(line) for line in output.getvalue().splitlines()] == [lab_row, lab_row]


@pytest.mark.parametrize('header', [b'', b'bad', b'{"type":"end","schema":1}', b'{"type":"session","schema":2}'])
def test_jsonl_requires_supported_header(tmp_path, header):
    watch = tmp_path / 'bad.jsonl'
    watch.write_bytes(header)
    with pytest.raises(ValueError) as error:
        radio_history.read_sources([watch])
    assert str(error.value) == radio_history.BAD_WATCH and 'bad.jsonl' not in str(error.value)


def test_sorted_half_open_range_skips_damaged_rows(watched):
    _, watch = watched
    header, *rows, end = watch.read_bytes().splitlines()
    watch.write_bytes(b'\n'.join([header, *reversed(rows[4:]), b'\xff', b'{', *reversed(rows[:4]), end]))
    events = radio_history.read_sources([watch], datetime(2026, 1, 5, 20, 0, 1, 300000),
                                        datetime(2026, 1, 6, 5, 59, 41, 500000))
    assert events == [radio_history.parse_line(line) for line in LINES[3:5]]


def test_damaged_event_does_not_hide_valid_duplicate(tmp_path):
    watch = tmp_path / 'watch.jsonl'
    history = tmp_path / 'history.jsonl'
    good = radio_history.parse_line(LINES[1])
    good['loss']['2404'] = 7.5
    extra = dict(good, type='extension')
    with watch.open('w') as output:
        radio_history.write_row(output, {'type': 'session', 'schema': 1})
        radio_history.write_row(output, {k: v for k, v in good.items() if k != 'loss'})
        for changes in ({'home': True}, {'mask': False}, {'home': 1.5}, {'mask': '1'},
                        {'loss': []}, {'loss': {'bad': 1}}, {'loss': {'2404': True}},
                        {'loss': {}}, {'loss': {'2405': None}}, {'loss': {'02404': 1}},
                        {'loss': {'2404': -1}}, {'loss': {'2404': 100.1}}, {'loss': {'2404': 1e300}},
                        {'loss': {'2404': 'off'}}, {'dongle': None}, {'type': 1}, {'time': 'bad'}):
            radio_history.write_row(output, dict(good, **changes))
        radio_history.write_row(output, good)
        radio_history.write_row(output, extra)
    assert radio_history.read_session(watch).events == [good, extra]
    assert radio_history.update_history(history=history, sources=[watch]).added == 2
    assert radio_history.read_sources([history]) == [good, extra]


def test_driver_rejects_invalid_loss_before_deduplication(tmp_path):
    log = tmp_path / 'log.txt'
    off = re.sub(r'=\d+', '=off', LINES[1])
    damaged = ''.join(LINES[1].replace('2404=7', value) for value in
                      ('02404=7', '2405=0', '2404=-1', '2404=101', '2404=bad'))
    log.write_text(damaged + off + LINES[0].replace('1.7%', '100.1%') + LINES[0].replace('1.7%', '-1%') + LINES[0])
    channels, link = radio_history.read_sources([log])
    assert channels['loss'] and set(channels['loss'].values()) == {None}
    assert link == radio_history.parse_line(LINES[0])


@pytest.mark.parametrize('via_history', [False, True])
def test_radio_report_skips_broken_link_before_good_reading(tmp_path, via_history):
    from walkthrough import radio_page

    watch = tmp_path / 'watch.jsonl'
    link = radio_history.parse_line(LINES[0])
    good = radio_history.parse_line(LINES[1])
    with watch.open('w') as output:
        radio_history.write_row(output, {'type': 'session', 'schema': 1})
        radio_history.write_row(output, {k: v for k, v in link.items() if k != 'slots'})
        radio_history.write_row(output, good)
    if via_history:
        history = tmp_path / 'history.jsonl'
        assert radio_history.update_history(history=history, sources=[watch]).added == 1
        watch = history
    events = radio_history.read_sources([watch])
    html = radio_page.write(events, tmp_path / 'out').read_text(encoding='utf-8')
    assert events == [good] and '7.0% failed radio exchanges' in html


def test_radio_reader_checks_link_sync_and_repeater_fields(tmp_path):
    link, sync, repeaters = [radio_history.parse_line(LINES[i]) for i in (7, 3, 6)]
    direct = radio_history.parse_line(LINES[7].split(', 207 answers')[0])
    slot = link['slots']['0']
    bad = [dict(link, slots=value) for value in ([], {'0': None}, {'bad': slot})]
    for changes in ({'loss': True}, {'loss': -1}, {'loss': 101}, {'rssi_dbm': [-50]}, {'rssi_dbm': [False, -50]},
                    {'rssi_dbm': '12'}, {'repeater_answers': None}, {'repeater_share_pct': '1'}):
        bad.append(dict(link, slots={'0': dict(slot, **changes)}))
    for key in ('loss', 'rssi_dbm'):
        bad.append(dict(link, slots={'0': {k: v for k, v in slot.items() if k != key}}))
    for row, fields in ((sync, {'role': 1, 'losses': False, 'restarts': 1.5}),
                        (repeaters, {'mask': True, 'state': 1})):
        for key, value in fields.items():
            bad.append({k: v for k, v in row.items() if k != key})
            bad.append({**row, key: value})
    good = [link, direct, sync, repeaters, dict(repeaters, state=None), dict(link, type='extension')]
    watch = tmp_path / 'watch.jsonl'
    with watch.open('w') as output:
        radio_history.write_row(output, {'type': 'session', 'schema': 1})
        for row in bad + good:
            radio_history.write_row(output, row)
    assert radio_history.read_session(watch).events == good


def test_unhashable_event_key_is_skipped(tmp_path):
    watch = tmp_path / 'watch.jsonl'
    good = radio_history.parse_line(LINES[6])
    with watch.open('w') as output:
        radio_history.write_row(output, {'type': 'session', 'schema': 1})
        for key in ('dongle', 'type', 'mask', 'state'):
            radio_history.write_row(output, {**good, key: []})
        radio_history.write_row(output, good)
    assert radio_history.read_sources([watch]) == [good]


def test_history_paths_and_missing_logs(tmp_path):
    history = tmp_path / 'Walkthrough' / 'radio' / 'history.jsonl'
    assert radio_history.history_path() == history
    assert radio_history.default_logs() == []
    assert radio_history.update_history(history=history) == radio_history.HistoryUpdate(0, None, None, None)
    assert not history.exists()
    logs = tmp_path / 'openhouse' / 'logs'
    logs.mkdir(parents=True)
    current, previous = logs / 'openhouse.txt', logs / 'openhouse.previous.txt'
    current.write_text(LINES[4])
    previous.write_text(LINES[1])
    assert radio_history.default_logs() == [previous, current]
    assert radio_history.update_history(history=history).added == 2


def test_history_rejects_protected_location_before_creation(tmp_path):
    history = tmp_path / 'openhouse' / 'new' / 'history.jsonl'
    log = tmp_path / 'log.txt'
    log.write_text(TELEMETRY)
    with pytest.raises(ValueError, match='scratch'):
        radio_history.update_history(history=history, sources=[log])
    assert not history.parent.exists()


def test_update_history_appends_only_new_rows(tmp_path):
    history = tmp_path / 'new' / 'history.jsonl'
    log = tmp_path / 'openhouse.txt'
    log.write_text(TELEMETRY)
    first = datetime(2026, 1, 5, 19, 59, 45, 100000)
    last = datetime(2026, 1, 6, 6, 0, 13, 700000)
    for added in (len(LINES), 0):
        result = radio_history.update_history(history=history, sources=[log])
        assert result == radio_history.HistoryUpdate(added, first, last, None, len(LINES))
    header, *rows = history.read_bytes().splitlines()
    assert json.loads(header)['source'] == 'history'
    assert len(rows) == len(LINES)
    assert radio_history.read_sources([history]) == radio_history.read_sources([log])


def test_update_history_after_log_rotation(tmp_path):
    history = tmp_path / 'history.jsonl'
    current = tmp_path / 'openhouse.txt'
    previous = tmp_path / 'openhouse.previous.txt'
    current.write_text(''.join(LINES[:5]))
    assert radio_history.update_history(history=history, sources=[current]).added == 5
    current.replace(previous)
    current.write_text(''.join(LINES[5:]))
    result = radio_history.update_history(history=history, sources=[previous, current])
    assert result.added == len(LINES) - 5
    assert result.gap is None
    assert radio_history.read_sources([history]) == radio_history.read_sources([previous, current])


def _import_in_process(history, logs, barrier, counts):
    write_header = radio_history.write_header

    def delayed_header(*args):
        sleep(.15)  # Give the competing process time to see a newly created file.
        write_header(*args)

    with patch.object(radio_history, 'write_header', delayed_header):
        for log in logs:
            barrier.wait(10)
            counts.put(radio_history.update_history(history, [log]).added)


@pytest.mark.skipif(os.name != 'nt', reason='Windows byte-range locks')
def test_concurrent_history_creation_and_overlapping_imports(tmp_path):
    history = tmp_path / 'history.jsonl'
    logs = [tmp_path / f'{i}.txt' for i in range(3)]
    for i, log in enumerate(logs):
        log.write_text(''.join(LINES[1].replace('19:59:45.100', f'19:59:{n // 1000:02d}.{n % 1000:03d}')
                               for n in range(500 * i, 500 * i + 1000)))
    ctx = multiprocessing.get_context('spawn')
    barrier, counts = ctx.Barrier(2), ctx.Queue()
    workers = [ctx.Process(target=_import_in_process, args=(history, [logs[0], log], barrier, counts))
               for log in logs[1:]]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(30)
    assert [worker.exitcode for worker in workers] == [0, 0]
    header, *rows = [json.loads(line) for line in history.read_bytes().splitlines()]
    assert header['source'] == 'history' and header['schema'] == 1
    assert len(rows) == len({row['time'] for row in rows}) == 2000
    assert sum(counts.get(timeout=2) for _ in range(4)) == len(rows)


def test_empty_history_can_be_initialized(tmp_path):
    history, log = tmp_path / 'history.jsonl', tmp_path / 'log.txt'
    history.touch()
    log.write_text(TELEMETRY)
    assert radio_history.update_history(history, [log]).added == len(LINES)
    assert radio_history.read_sources([history]) == radio_history.read_sources([log])


def test_history_readers_do_not_wait_for_the_writer(tmp_path, monkeypatch):
    history = radio_history.history_path()
    log = tmp_path / 'log.txt'
    log.write_text(TELEMETRY)
    replace = radio_history._replace_history

    def during_write(path, events, rows):
        # The writer holds the lock: readers still see the complete old file, a second writer gives up.
        assert radio_history.load_history() == []
        with patch.object(radio_history, 'LOCK_SECONDS', 0):
            with pytest.raises(radio_history.HistoryError, match='already updating the radio history'):
                radio_history.update_history(sources=[log])
        return replace(path, events, rows)

    monkeypatch.setattr(radio_history, '_replace_history', during_write)
    assert radio_history.update_history(history, [log]).added == len(LINES)
    assert len(radio_history.load_history()) == len(LINES)


@pytest.mark.skipif(os.name != 'nt', reason='Windows file sharing')
def test_history_can_be_replaced_while_a_reader_has_it_open(tmp_path):
    log = tmp_path / 'log.txt'
    log.write_text(LINES[1])
    radio_history.update_history(sources=[log])
    log.write_text(LINES[1] + LINES[2])
    with radio_history.open_tailed_file(radio_history.history_path()) as source:
        timer = threading.Timer(.3, source.close)
        timer.start()
        # The writer waits for the reader instead of failing, and never writes into the open file.
        assert radio_history.update_history(sources=[log]).added == 1
        timer.join()
    assert len(radio_history.load_history()) == 2
    with radio_history.open_tailed_file(radio_history.history_path()):
        with patch.object(radio_history, 'LOCK_SECONDS', 0):
            log.write_text(LINES[1] + LINES[2] + LINES[3])
            with pytest.raises(radio_history.HistoryError, match='keeps the radio history open'):
                radio_history.update_history(sources=[log])
    assert len(radio_history.load_history()) == 2
    assert not [path for path in radio_history.history_folder().iterdir() if path.suffix == '.new']


def test_cancel_during_replace_finishes_batch(tmp_path, monkeypatch):
    history, log = tmp_path / 'history.jsonl', tmp_path / 'log.txt'
    log.write_text(TELEMETRY)
    encode = radio_history.encode_row
    cancelled = False

    def interrupt(row):
        nonlocal cancelled
        # The replacement file is open when its header is encoded. Readings are encoded before that.
        if row['type'] == 'session':
            cancelled = True
        return encode(row)

    monkeypatch.setattr(radio_history, 'encode_row', interrupt)
    update = radio_history.update_history(history, [log], cancel=lambda: cancelled)
    assert cancelled and update.added == len(LINES)
    assert radio_history.read_sources([history]) == radio_history.read_sources([log])
    assert [path.name for path in tmp_path.iterdir() if path.suffix == '.new'] == []


def test_long_history_update_and_cancel(tmp_path):
    history, log = tmp_path / 'history.jsonl', tmp_path / 'log.txt'
    recent = radio_history.parse_line(LINES[1])
    first = recent['time'] - timedelta(days=365)
    with history.open('w') as stream:
        radio_history.write_header(stream, 'History', first, recent['time'], 'history')
        for i in range(20000):
            radio_history.write_row(stream, dict(recent, time=first + timedelta(seconds=30 * i)))
        # Unsorted rows and an interrupted line are read and put in order on the next write.
        radio_history.write_row(stream, recent)
        radio_history.write_row(stream, dict(recent, time=first - timedelta(days=1)))
        stream.write('{"time":"2020-01-01T10:00:00.000","dongle":"')
    log.write_text(LINES[1] + LINES[2])
    result = radio_history.update_history(history, [log])
    assert result.added == 1 and result.total == 20003 and result.dropped == 0
    assert result.first == first - timedelta(days=1)
    assert result.last == radio_history.parse_line(LINES[2])['time']
    assert len(radio_history.read_sources([history], since=recent['time'])) == 2
    times = [event['time'] for event in radio_history.load_history(history)]
    assert times == sorted(times)
    log.write_bytes(b'')
    assert radio_history.update_history(history, [log]).total == result.total
    from walkthrough import replay
    for read in (lambda cancel: radio_history.read_sources([history], cancel=cancel),
                 lambda cancel: radio_history.update_history(history, [log], cancel=cancel)):
        with pytest.raises(replay.RunCancelled):
            read(iter([False] * 5 + [True]).__next__)


def test_update_history_rotation_between_source_opens(tmp_path, monkeypatch):
    logs = tmp_path / 'openhouse' / 'logs'
    logs.mkdir(parents=True)
    previous, current = logs / 'openhouse.previous.txt', logs / 'openhouse.txt'
    previous.write_text(LINES[1])
    current.write_text(LINES[2])
    history = tmp_path / 'history.jsonl'
    original_open = radio_history.open_tailed_file
    opened = []

    def rotate_once(path):
        if path == current and opened == [previous]:
            current.replace(previous)
            current.write_text(LINES[3])
        opened.append(path)
        return original_open(path)

    monkeypatch.setattr(radio_history, 'open_tailed_file', rotate_once)
    assert radio_history.update_history(history=history).added == 3
    assert opened == [previous, current] * 2
    assert radio_history.read_session(history).events == [radio_history.parse_line(line) for line in LINES[1:4]]


def test_update_history_reports_gap(tmp_path):
    history = tmp_path / 'history.jsonl'
    current = tmp_path / 'openhouse.txt'
    previous = tmp_path / 'openhouse.previous.txt'
    suffix = LINES[1][23:]
    current.write_text('2026-01-05 21:00:00.000' + suffix)
    radio_history.update_history(history=history, sources=[current])
    previous.write_text('2026-01-07 19:00:00.000' + suffix)
    current.write_text('2026-01-07 20:00:00.000' + suffix)
    result = radio_history.update_history(history=history, sources=[current, previous])
    assert result.gap == (datetime(2026, 1, 5, 21), datetime(2026, 1, 7, 19))
    previous.write_text('2026-01-07 20:10:00.000' + suffix)
    assert radio_history.update_history(history=history, sources=[previous]).gap is None
    current.write_text('2026-01-07 22:00:00.000' + suffix)
    assert radio_history.update_history(history=history, sources=[current]).gap is None


def test_update_history_imports_watch_file(tmp_path, watched):
    _, watch = watched
    history = tmp_path / 'history.jsonl'
    assert radio_history.update_history(history=history, sources=[watch]).added == len(LINES)
    assert radio_history.update_history(history=history, sources=[watch]).added == 0
    assert radio_history.read_sources([history]) == radio_history.read_sources([watch])


def test_history_survives_truncated_last_line(tmp_path):
    history = tmp_path / 'history.jsonl'
    log = tmp_path / 'openhouse.txt'
    log.write_text(LINES[1])
    radio_history.update_history(history=history, sources=[log])
    with history.open('ab') as output:
        output.write(b'{"type":"channels","time":"2026-')
    assert radio_history.read_sources([history]) == [radio_history.parse_line(LINES[1])]
    log.write_text(LINES[1] + LINES[2])
    assert radio_history.update_history(history=history, sources=[log]).added == 1
    assert radio_history.read_sources([history]) == radio_history.read_sources([log])


def test_unfinished_last_log_line_is_ignored(tmp_path):
    history = tmp_path / 'history.jsonl'
    log = tmp_path / 'openhouse.txt'
    log.write_text(LINES[1] + LINES[2][:-2])
    assert radio_history.update_history(history=history, sources=[log]).added == 1
    with log.open('a') as output:
        output.write(LINES[2][-2:])
    assert radio_history.update_history(history=history, sources=[log]).added == 1
    assert radio_history.read_sources([history])[-1]['loss']['2479'] == 12


def test_day_boundary_and_endpoint_mask_use_different_data():
    events = [dict(radio_history.parse_line(LINES[index]), time=when) for index, when in (
        (4, datetime(2026, 1, 5, 20)), (8, datetime(2026, 1, 6, 6)),
    )]
    evening, endpoints = radio_history.loss_evidence(events, 'evening', time(20), time(6))
    assert evening[B, 2439] == [0]
    assert (B, 2419) not in evening
    assert endpoints[B, 0x01E8] == pytest.approx([16 / 3])
    day, _ = radio_history.loss_evidence(events, 'day', time(20), time(6))
    assert day[B, 2429] == [9]


def test_split_uses_an_improving_swap_when_measured():
    frequencies = radio_history.FREQUENCIES[:10]
    a, b = frequencies[:5], frequencies[5:]
    current = {A: a, B: b}
    measurements = {A: dict.fromkeys(a, 5), B: dict.fromkeys(b, 6)}
    measurements[A][b[0]] = 0
    measurements[B][a[0]] = 1
    result = radio_history.best_split(tuple(current), frequencies, measurements, current, False)
    assert result[A] == tuple(sorted(a[1:] + b[:1]))
    assert result[B] == tuple(sorted(b[1:] + a[:1]))
    assert not set(result[A]) & set(result[B])


def test_split_prefers_measured_channels_over_unmeasured_or_switched_off_ones():
    # The best three channels tie at 1%. The home whose other two channels openhouse only ever switched off has
    # fewer measured channels, so the fully measured home wins, even with 3% on its other two.
    home, good, off = radio_history.FREQUENCIES[:5], radio_history.FREQUENCIES[5:8], radio_history.FREQUENCIES[10:12]
    others = radio_history.FREQUENCIES[8:10]
    start = datetime(2026, 1, 5, 10)

    def rows(minute, channels, losses):
        mask = sum(1 << radio_history.FREQUENCIES.index(f) for f in channels)
        on = sum(1 << radio_history.FREQUENCIES.index(f) for f, v in zip(channels, losses) if v is not None)
        loss = ' '.join(f'{f}={"off" if v is None else v}' for f, v in zip(channels, losses))
        return [radio_history.parse_line(f'{start + timedelta(minutes=minute, seconds=30 * i):%Y-%m-%d %H:%M:%S}.000'
                                         f' [INFO] Doorman Dongle {A} channels (30 s): home {mask:04X}, mask {on:04X} '
                                         f'(3/5 on), avg loss%: {loss}') for i in range(30)]

    events = (rows(0, (*good, *others), (1, 1, 1, 3, 3)) + rows(20, (*good, *off), (1, 1, 1, None, None))
              + rows(40, home, (12,) * 5))
    split = radio_history.suggest_split(events, {}, dongles=[A])
    row = split['day'][A]
    assert row['proposed'] == [*good, *others] and not set(off) & set(row['proposed'])
    assert (row['proposed_pct'], row['proposed_measured'], row['current_measured']) == (1, 5, 5)
    text = radio_history.estimate_text(row['proposed_pct'], row['proposed_measured'])
    assert text == '1.00% (5 of 5 channels measured)'


def test_split_never_moves_a_receiver_without_an_estimated_gain():
    # B's current home is fully measured at 2% floor. Moving it to channels B never measured gains nothing.
    a_home, b_home = radio_history.FREQUENCIES[:5], radio_history.FREQUENCIES[10:15]
    measured = {A: {**dict.fromkeys(a_home, 12), **dict.fromkeys(radio_history.FREQUENCIES[5:8], 1)},
                B: {**dict.fromkeys(b_home[:3], 2), **dict.fromkeys(b_home[3:], 5)}}
    result = radio_history.best_split((A, B), radio_history.FREQUENCIES, measured, {A: a_home, B: b_home}, False)
    assert result[B] == b_home
    assert radio_history.estimate_home(result[A], measured[A], 3).loss == 1
    # Nothing better anywhere: both stay, even where another home ties.
    flat = {A: dict.fromkeys(radio_history.FREQUENCIES, 4), B: dict.fromkeys(radio_history.FREQUENCIES, 4)}
    assert radio_history.best_split((A, B), radio_history.FREQUENCIES, flat, {A: a_home, B: b_home}, False) == {
        A: a_home, B: b_home}
    # A gains, and B could move to a free home that shares its best three channels with better other channels:
    # the same 2% estimate, so B stays where it is.
    frequencies = radio_history.FREQUENCIES
    measured[B] = {**dict.fromkeys(b_home[:3], 2), **dict.fromkeys(b_home[3:], 5),
                   **dict.fromkeys(frequencies[8:10], 3)}
    result = radio_history.best_split((A, B), frequencies, measured, {A: a_home, B: b_home}, False)
    assert result[B] == b_home
    assert radio_history.estimate_home(result[A], measured[A], 3).loss == 1


def test_split_does_not_keep_measured_bad_channels_on_a_tie():
    # The best three channels tie, so before fewest changes the home whose measured channels are better overall
    # wins: two channels measured at 12% are not kept just because they are current.
    bad, good = radio_history.FREQUENCIES[:5], radio_history.FREQUENCIES[5:10]
    measured = {A: {**dict.fromkeys(bad, 12), **dict.fromkeys(good, 1)}}
    result = radio_history.best_split((A,), radio_history.FREQUENCIES, measured, {A: bad}, False)
    assert result[A] == good


def test_split_does_not_invent_measurements_and_prefers_current_on_ties():
    frequencies = radio_history.FREQUENCIES[:15]
    current = {A: frequencies[:5], B: frequencies[5:10], C: frequencies[10:]}
    measurements = {key: dict.fromkeys(home[:2], 2) for key, home in current.items()}
    result = radio_history.best_split(tuple(current), frequencies, measurements, current, False)
    assert result == current
    assert radio_history.estimate_home(result[A], measurements[A], 3) == (
        radio_history.HomeEstimate(None, (), 2)
    )


def test_grid_bins_and_off_marks():
    events = [radio_history.parse_line(line) for line in LINES]
    events.append(dict(events[0], dongle=D))
    grids = radio_history.channel_grids(events, bin_minutes=60)
    assert set(grids) == {A, B, C}
    a = grids[A]
    assert a.dongle == A
    assert a.starts == [datetime(2026, 1, 5, 19)]
    off = a.frequencies.index(2414)
    assert a.off_only[off] == [True]
    assert a.loss[off] == [None]
    b = grids[B]
    assert b.starts == [datetime(2026, 1, 5, 20) + timedelta(hours=i) for i in range(11)]
    row = b.frequencies.index(2439)
    assert b.loss[row] == [0.0] + [None] * 9 + [3.0]
    assert b.off_only[row] == [False] * 9 + [True, False]


def test_grid_mixed_off_and_numeric_windows():
    event = radio_history.parse_line(LINES[1])
    events = [dict(event, time=event['time'] + timedelta(seconds=i), loss={'2404': value})
              for i, value in enumerate((0, 8, None))]
    grid = radio_history.channel_grids(events)[A]
    assert grid.loss[0] == [4.0]
    assert grid.off_only[0] == [False]


@pytest.mark.parametrize(('minutes', 'expected'), [(191, 1), (192, 5), (960, 10), (1920, 30), (5760, 60)])
def test_automatic_bins_count_both_endpoints(minutes, expected):
    first = dict(radio_history.parse_line(LINES[1]), time=datetime(2026, 1, 5))
    last = dict(first, time=first['time'] + timedelta(minutes=minutes))
    grid = radio_history.channel_grids([first, last])[A]
    assert grid.bin_minutes == expected
    assert len(grid.starts) == minutes // expected + 1


@pytest.mark.parametrize('bin_minutes', [None, 120])
def test_grid_rejects_more_than_2000_hourly_columns(bin_minutes):
    first = radio_history.parse_line(LINES[1])
    last = dict(first, time=first['time'] + timedelta(hours=2000))
    with pytest.raises(ValueError, match='narrow the date range'):
        radio_history.channel_grids([first, last], bin_minutes=bin_minutes)


def test_explicit_bins_over_the_column_limit():
    first = radio_history.parse_line(LINES[1])
    events = [first, dict(first, time=first['time'] + timedelta(hours=48))]
    with pytest.raises(ValueError) as error:
        radio_history.channel_grids(events, bin_minutes=1)
    assert str(error.value) == 'Too many columns for this bin size. Use larger bins or narrow the date range.'
    grid = radio_history.channel_grids(events, bin_minutes=5)[A]
    assert grid.bin_minutes == 5
    assert len(grid.starts) == 577


def test_clock_grid_averages_the_same_hour_across_days():
    channel = radio_history.parse_line(LINES[2])
    events = [dict(channel, time=when, loss={'2454': value}) for when, value in (
        (datetime(2026, 1, 5, 21, 5), 10), (datetime(2026, 1, 6, 21, 40), 20),
        (datetime(2026, 1, 6, 22), None),
    )]
    grids = radio_history.clock_grids(events + [radio_history.parse_line(LINES[0])])
    assert set(grids) == {C}
    grid = grids[C]
    assert grid.dongle == C
    assert grid.days == 2
    row = grid.frequencies.index(2454)
    assert grid.loss[row] == [None] * 21 + [15.0, None, None]
    assert grid.windows[row] == [0] * 21 + [2, 0, 0]


def test_suggest_observed_loss_from_a_direct_log_read(tmp_path):
    log = tmp_path / 'openhouse.txt'
    log.write_text(TELEMETRY)
    events = radio_history.read_sources([log])
    policy = {}
    split = radio_history.suggest_split(events, policy, dongles=[B])
    assert policy == {}
    assert split['evening'][B] == {
        'current': [2419, 2429, 2434, 2439, 2444], 'proposed': [2419, 2429, 2434, 2439, 2444],
        'current_pct': None, 'proposed_pct': None, 'observed_pct': pytest.approx(4.5), 'windows': 2,
        'current_measured': 0, 'proposed_measured': 0,
    }
    assert split['day'][B]['observed_pct'] == 3.0
    assert split['day'][B]['windows'] == 1


def test_policy_and_settings_preserve_unselected_dongles():
    event = radio_history.parse_line(LINES[1])
    policy = {
        'blacklist': [2479], 'tuning': {'lockManual': True, 'minChannels': 4},
        'dongles': {
            A: {'mode': 'whitelist', 'channels': [2404, 2409, 2414, 2419, 2424]},
            B: {'mode': 'whitelist', 'channels': [2449, 2454, 2459, 2464, 2469]},
        },
    }
    original = deepcopy(policy)
    split = radio_history.suggest_split([event], policy, dongles=[A], exclude=[2419], min_samples=1)
    assert policy == original
    assert split['locked'] is True
    assert split['excluded'] == [2419, 2449, 2454, 2459, 2464, 2469, 2479]
    assert split['evening'] == {}
    assert set(split['day']) == {A}
    result = split['day'][A]
    assert result['current'] == policy['dongles'][A]['channels']
    assert result['current_pct'] is result['proposed_pct'] is result['observed_pct'] is None
    assert result['windows'] == 0
    assert not set(result['proposed']) & set(split['excluded'])
    block = radio_history.settings_block(policy, split, 'day')
    assert policy == original
    assert block == {'doormanChannels': {
        'blacklist': [2479], 'tuning': {'lockManual': True, 'minChannels': 3},
        'dongles': {
            A: {'mode': 'whitelist', 'channels': result['proposed']},
            B: original['dongles'][B],
        },
    }}
    with pytest.raises(ValueError, match='nothing to paste'):
        radio_history.settings_block(policy, split, 'evening')


def test_suggest_filters_duplicates_and_off_only_periods():
    event = radio_history.parse_line(LINES[1])
    off = dict(event, time=datetime(2026, 1, 5, 21), loss={'2404': None})
    split = radio_history.suggest_split([event, event, off], {}, min_samples=1)
    assert split['evening'] == {}
    assert split['day'][A]['windows'] == 1
    assert split['day'][A]['current_pct'] == pytest.approx(16 / 3)
    assert split['day'][A]['proposed_pct'] == pytest.approx(16 / 3)
    with pytest.raises(radio_history.NoSplit, match='disagree'):
        radio_history.suggest_split([event, dict(event, mask=0)], {})


def test_suggest_errors():
    event = radio_history.parse_line(LINES[1])
    with pytest.raises(ValueError, match='The morning must come before the evening'):
        radio_history.suggest_split([event], {}, morning=time(20))
    with pytest.raises(radio_history.NoSplit, match='No channel-loss readings yet'):
        radio_history.suggest_split([radio_history.parse_line(LINES[0])], {})
    with pytest.raises(ValueError, match='2 receivers need 10 separate channels for a split, but only 9 are available'):
        radio_history.suggest_split([event], {}, dongles=[A, B],
                                    exclude=radio_history.FREQUENCIES[9:])


def test_read_policy_and_default_settings(tmp_path):
    path = tmp_path / 'roaming' / 'lh' / 'settings.json'
    assert radio_history.default_settings() is None
    assert radio_history.read_policy(None) == radio_history.read_policy(path) == {}
    path.parent.mkdir(parents=True)
    path.write_text('{"doormanChannels":{"blacklist":[2404]}}', encoding='utf-8-sig')
    assert radio_history.default_settings() == path
    assert radio_history.read_policy(path) == {'blacklist': [2404]}
    for content in ('[]', '{"doormanChannels":null}', '{"doormanChannels":[]}'):
        path.write_text(content)
        with pytest.raises(ValueError, match='^The channel settings file must contain'):
            radio_history.read_policy(path)


@pytest.mark.parametrize('content', [
    '{', '{"doormanChannels":{"blacklist":[NaN]}}', '{"extra":Infinity}', '{"extra":-Infinity}',
])
def test_policy_rejects_invalid_json(tmp_path, content):
    path = tmp_path / 'settings.json'
    path.write_text(content)
    with pytest.raises(ValueError) as error:
        radio_history.read_policy(path)
    assert str(error.value) == 'The channel settings file does not contain valid JSON.'


@pytest.mark.parametrize('policy', [
    {'dongles': None},
    {'tuning': None},
    {'blacklist': 2404},
    {'blacklist': ['2404']},
    {'blacklist': [True]},
    {'dongles': {A: None}},
    {'dongles': {A: {'mode': None}}},
    {'dongles': {A: {'channels': 2404}}},
    {'dongles': {A: {'channels': ['2404']}}},
    {'dongles': {A: {'channels': [False]}}},
    {'dongles': {A: {'channels': [2404.5]}}},
])
def test_policy_rejects_malformed_nested_fields(tmp_path, policy):
    path = tmp_path / 'channels.json'
    path.write_text(json.dumps({'doormanChannels': policy}))
    with pytest.raises(ValueError, match='^The channel settings file: ') as error:
        radio_history.read_policy(path)
    assert str(tmp_path) not in str(error.value)


def test_policy_preserves_unknown_fields(tmp_path):
    path = tmp_path / 'settings.json'
    policy = {
        'blacklist': [2479], 'tuning': {'lockManual': True}, 'extra': {'enabled': False},
        'dongles': {
            A: {'mode': 'whitelist', 'channels': [2404, 2409], 'extra': 'keep'},
            B: {},
        },
    }
    path.write_text(json.dumps({'doormanChannels': policy}))
    assert radio_history.read_policy(path) == policy


def test_anonymous_report_has_aliases_and_numbered_days_only(tmp_path, watched):
    from walkthrough import radio_page

    _, watch = watched
    events = radio_history.read_sources([watch])
    assert radio_page.aliases(events) == {A: 'Receiver A', B: 'Receiver B', C: 'Receiver C'}
    path = radio_page.write(events, tmp_path / 'out', anonymous=True)
    assert path == tmp_path / 'out' / 'radio_history.html'
    html = path.read_text(encoding='utf-8')
    assert (html.index('Day and evening') < html.index('Timeline') < html.index('Receiver history and timing problems')
            < html.index('Tracker links') < html.index('Sync and repeaters'))
    assert '1 day with readings' not in html and '2 days with readings' in html
    assert 'Day 1 evening' in html and '8.90%' in html and '0x3' in html
    for output in (html, path.with_suffix('.json').read_text(encoding='utf-8')):
        assert 'Receiver A' in output and 'Receiver C' in output
        assert not any(token in output for token in ('OHDG-', 'DEADBEEF', 'sample', tmp_path.name, '2026',
                                                     '19:59', '20:00', '06:00', '05:59'))
    private = radio_page.write(events, tmp_path / 'private').read_text(encoding='utf-8')
    assert A in private and '2026-01-05' in private and 'Hour of day' in private


def test_anonymous_report_refuses_a_serial_left_in_its_text(tmp_path, monkeypatch):
    from walkthrough import radio_page

    events = [radio_history.parse_line(LINES[1])]
    monkeypatch.setattr(radio_page, 'NO_ROWS_HELP', A)
    monkeypatch.setattr(radio_page, 'BIAS', f'seen on {A}')
    with pytest.raises(RuntimeError, match='identifier or date remains'):
        radio_page.write(events, tmp_path / 'out', anonymous=True)
    assert not (tmp_path / 'out').exists()


def test_half_open_import_and_escaped_report(tmp_path, watched):
    from walkthrough import radio_page

    _, watch = watched
    events = radio_history.read_sources([watch], datetime(2026, 1, 5, 19, 59, 55, 200000),
                                        datetime(2026, 1, 6, 5, 59, 42, 600000))
    assert len(events) == 4
    events[0]['dongle'] = '<high>'
    path = radio_page.write(events, tmp_path / 'out')
    html = path.read_text(encoding='utf-8')
    assert '&lt;high&gt;' in html and '<high>' not in html
    assert B in path.with_suffix('.json').read_text(encoding='utf-8')
    for section in html.split('Timeline'):
        assert 'off in 1 logged window' in section and '0.0% failed radio exchanges, 1 reading' in section
        assert 'no data' in section and 'no reading' in section and 'channel switched off' in section


def test_radio_missing_off_and_zero_have_distinct_classes(tmp_path):
    from walkthrough import radio_page

    html = radio_page.write([radio_history.parse_line(LINES[4])], tmp_path / 'out').read_text(encoding='utf-8')
    for section in html.split('Timeline'):
        assert '<span class="key missing"></span> Empty squares mean no reading.' in section
        for state, title in [('missing', 'no data'), ('off', 'off in 1 logged window'), ('measured', '0.0% failed radio exchanges')]:
            assert re.search(fr'<td class="{state}\b[^"]*"[^>]*title="[^"]*{re.escape(title)}', section)


def test_radio_faint_only_for_small_hourly_counts(tmp_path):
    from walkthrough import radio_page

    row = radio_history.parse_line(LINES[4])
    events = [dict(row, time=datetime(2026, 1, 5, hour) + timedelta(seconds=i), loss={'2404': 0})
              for hour, count in enumerate((1, 9, 10, 120)) for i in range(count)]
    clock, timeline = radio_page.write(events, tmp_path / 'out').read_text(encoding='utf-8').split('Timeline')
    assert re.findall(r'<td class="(measured[^"]*)"[^>]*title="[^"]*failed radio exchanges, ([^,]+),', clock) == [
        ('measured faint', '1 reading'), ('measured faint', '9 readings'),
        ('measured', '10 readings'), ('measured', '120 readings'),
    ]
    assert 'Faint means fewer than 10 readings.' in clock
    assert 'measured faint' not in timeline and 'Faint means' not in timeline


def test_radio_page_explains_loss_and_switched_off_bias(tmp_path):
    from walkthrough import radio_page

    html = radio_page.write([radio_history.parse_line(LINES[1])], tmp_path / 'out').read_text(encoding='utf-8')
    assert ('The percentages show failed radio exchanges on each channel. '
            'Radio interference is one possible explanation. These logs cannot identify the cause.') in html
    assert 'suggested split' not in html
    assert ('openhouse switches channels off when they get bad, so a channel that is often switched off '
            'can look better here than it really is.') in html.split('Timeline')[0]


@pytest.mark.parametrize(('days', 'minutes', 'limit'), [(2, 1, 3), (120, None, None)])
def test_radio_long_timeline_keeps_newest_bins_per_dongle(tmp_path, days, minutes, limit):
    from walkthrough import radio_page

    first = dict(radio_history.parse_line(LINES[1]), loss={'2404': 7})
    last = first['time'] + timedelta(days=days)
    step = timedelta(minutes=minutes or 60)
    cutoff = last.replace(minute=last.minute if minutes else 0, second=0, microsecond=0) - 1999 * step
    events = [first, dict(first, dongle=B), dict(first, time=cutoff - timedelta(seconds=1)),
              dict(first, time=cutoff), dict(first, time=last)]
    path = radio_page.write(events, tmp_path / 'out', bin_minutes=minutes, timeline_days=limit)
    data = json.loads(path.with_suffix('.json').read_bytes())
    assert [sum(grid['measured'][0]) for grid in data['clock']] == [4, 1]
    a, b = data['timeline']
    assert a['bin_minutes'] == (minutes or 60) and len(a['columns']) == 2000
    assert a['columns'][0] == f'{cutoff:%Y-%m-%d %H:%M}'
    assert sum(a['measured'][0]) == 2 and b['measured'][0] == [1]
    html = path.read_text(encoding='utf-8')
    assert html.count('Showing the newest part only') == 1
    assert (f'Showing the newest part only, from {a["columns"][0]}. '
            'Earlier readings are still in the hour-of-day view.') in html.split('Timeline')[1].split(B)[0]


def test_radio_timeline_rejects_zero_bin_before_trimming(tmp_path):
    from walkthrough import radio_page

    with pytest.raises(ValueError, match='Bin size must be positive'):
        radio_page.write([radio_history.parse_line(LINES[1])], tmp_path / 'out', bin_minutes=0)


def test_radio_timeline_limit_keeps_full_clock_and_tables(tmp_path):
    from walkthrough import radio_page

    events = [radio_history.parse_line(line) for line in LINES]
    events.append(dict(events[1], time=datetime(2026, 1, 10, 19), loss={'2404': 3}))
    html = radio_page.write(events, tmp_path / 'out').read_text(encoding='utf-8')
    clock, timeline = html.split('Timeline')
    assert '5.0% failed radio exchanges, 2 readings' in clock
    assert '2026-01-05' not in timeline and '3.0% failed radio exchanges, 1 reading' in timeline
    assert '8.90%' in timeline and '0x3' in timeline
    full = radio_page.write(events, tmp_path / 'full', timeline_days=None).read_text(encoding='utf-8')
    assert '2026-01-05' in full.split('Timeline')[1]


def test_radio_timeline_explains_gap_after_last_channel_row(tmp_path):
    from walkthrough import radio_page

    events = [radio_history.parse_line(LINES[1]),
              dict(radio_history.parse_line(LINES[0]), time=datetime(2026, 1, 10))]
    html = radio_page.write(events, tmp_path / 'out').read_text(encoding='utf-8')
    assert '7.0% failed radio exchanges, 1 reading' in html
    assert 'No channel readings in this period.' in html.split('Timeline')[1]


@pytest.mark.parametrize('name', ['radio_history.html', 'radio_history.json'])
def test_radio_page_refuses_existing_and_protected_outputs(tmp_path, name):
    from walkthrough import radio_page

    protected = tmp_path / 'openhouse' / 'report'
    with pytest.raises(ValueError, match='scratch'):
        radio_page.write([], protected)
    assert not protected.exists()
    out = tmp_path / 'out'
    out.mkdir()
    existing = out / name
    existing.write_text('keep')
    with pytest.raises(FileExistsError):
        radio_page.write([], out)
    assert list(out.iterdir()) == [existing] and existing.read_text() == 'keep'


def test_radio_page_failure_on_second_file_rolls_back(tmp_path, monkeypatch):
    from walkthrough import radio_page

    out = tmp_path / 'out'
    original = Path.open
    created = []

    def fail_second(path, mode='r', *args, **kwargs):
        if path.parent == out:
            assert mode == 'x'
            if created:
                raise OSError('disk full')
            created.append(path)
        return original(path, mode, *args, **kwargs)

    monkeypatch.setattr(Path, 'open', fail_second)
    with pytest.raises(OSError, match='disk full'):
        radio_page.write([], out)
    assert created and not list(out.iterdir())


def test_retired_dongle_does_not_block_the_suggestion():
    events = [radio_history.parse_line(LINES[i]) for i in (4, 2, 1)]
    events.append(dict(events[0], dongle=D, time=events[0]['time'] - timedelta(days=30)))
    events.append(dict(radio_history.parse_line(LINES[0]), dongle=D))
    recent = radio_history.recent_dongles(events)
    assert recent == [A, B, C]
    split = radio_history.suggest_split(events, {}, dongles=recent)
    assert list(split['day']) == list(split['evening']) == recent
    events[-2]['loss'] = {'2404': 0}
    split = radio_history.suggest_split(events, {}, dongles=recent, min_windows=1)
    assert 'only been measured on its own channels' in split['reasons']['day']
    assert radio_history.suggest_split(events, {}, dongles=recent)['reasons']['day'].startswith(
        'Too little data for a day suggestion yet')


def test_selected_dongle_without_home_and_only_unselected_evidence():
    row = radio_history.parse_line(LINES[1])
    events = [dict(row, time=row['time'] + timedelta(seconds=i), loss={**row['loss'], '2479': 0})
              for i in range(3)]
    split = radio_history.suggest_split(events, {}, dongles=[A, B], min_windows=1)
    assert split['day'][A]['proposed_pct'] is not None
    assert not split['day'][B]['current']
    assert 'Not enough readings' in split['reasons']['day']
    split = radio_history.suggest_split(events, {}, dongles=[B])
    assert split['day'] == {} and split['reasons']['day'] == 'No readings in this period.'
    assert radio_history.period_rows(split, 'day')[B]['current'] == []
    # Even a supported proposal needs a measured current home to compare against.
    split = radio_history.suggest_split([dict(event, home=0) for event in events], {}, min_windows=1)
    assert split['day'][A]['proposed_pct'] is not None
    assert 'Not enough readings' in split['reasons']['day']


def test_own_measurements_skip_search_only_for_allowed_disjoint_homes():
    events = [radio_history.parse_line(LINES[i]) for i in (1, 2)]
    with patch.object(radio_history, 'combinations', wraps=radio_history.combinations) as combinations:
        split = radio_history.suggest_split(events, {}, min_samples=1)
        combinations.assert_not_called()
        assert all(row['proposed'] == row['current'] for row in split['day'].values())
        assert radio_history.period_rows(split, 'evening')[A]['current'] == split['day'][A]['current']
        split = radio_history.suggest_split(events, {}, min_samples=1, exclude=[2404])
        assert combinations.called and 2404 not in split['day'][A]['proposed']


def test_zip_budget_reads_the_current_log_first(tmp_path, monkeypatch):
    # The unpack budget covers the whole zip. A large previous log must not use it up before the current log,
    # which holds the newest readings.
    import zipfile

    monkeypatch.setattr(radio_history, 'ZIP_SCAN_LIMIT', 4096)
    old, new = LINES[1], LINES[4]
    archive = tmp_path / 'bug-report.zip'
    with zipfile.ZipFile(archive, 'x') as bundle:
        bundle.writestr('logs/openhouse.previous.txt', old + 'filler line\n' * 1000)
        bundle.writestr('logs/openhouse.txt', new)
    dongles = {event['dongle'] for event in radio_history.read_sources([archive]) if event['type'] == 'channels'}
    assert B in dongles
