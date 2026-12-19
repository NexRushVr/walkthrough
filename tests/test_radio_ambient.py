"""Synthetic all-channel sweeps, controlled sources and missing coverage."""

from datetime import datetime, timedelta
import json

import pytest

from walkthrough import radio_history as history

A, B = 'OHDG-1A2B3C4D', 'OHDG-11223344'
START = datetime(2024, 4, 3, 11)


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv('APPDATA', str(tmp_path / 'roaming'))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))


def scan(seconds=0, dongle=A, lift=0, floor=-112.25):
    levels = {str(f): floor + (lift if f in (2414, 2419) else 0) for f in history.FREQUENCIES}
    return dict(type='scan', time=START + timedelta(seconds=seconds), dongle=dongle, rssi_dbm=levels)


def write_scan(path, events):
    with path.open('w') as out:
        history.write_row(out, dict(type='session', schema=1, source='scan', label='private', validated=[A]))
        for event in events:
            history.write_row(out, event)
    return path


def test_import_filters_before_merge_and_never_trusts_checks(tmp_path, capsys):
    from walkthrough import cli
    serial = 'ABCDEF01' * 2
    row = scan(dongle=serial)
    bad = [dict(row, rssi_dbm=wrong) for wrong in (None, [], {}, {'2414': -101.75},
           {**row['rssi_dbm'], '2414': True}, {**row['rssi_dbm'], '2414': -255},
           {**row['rssi_dbm'], '2414': 1e250})]
    bad.extend([dict(row, dongle='bad'), dict(row, time='broken'), dict(row, type='checked'), []])
    miss = dict(type='miss', time=START + timedelta(minutes=1), dongle=serial)
    path = write_scan(tmp_path / 'scan.jsonl', [*bad, dict(row, note='private'), row, miss])
    with path.open('ab') as stream:
        stream.write(b'{"time":NaN}\n' + b'x' * (history.LINE_LIMIT + 10) + b'\n')
    assert cli.main(['radio', 'import', '--scan', str(path), '--anonymize']) == 0
    text = capsys.readouterr().out
    assert 'Added 2' in text and f'Skipped {len(bad) + 2} malformed' in text
    assert serial not in text and '2024' not in text
    assert history.load_history() == [row, miss]
    assert not history.validated_receivers() and 'private' not in history.history_path().read_text()
    assert history.update_history(sources=[path, path]).added == 0


def test_scan_caps_and_large_source_tail(tmp_path, monkeypatch):
    path = write_scan(tmp_path / 'long.jsonl', [scan(i * 10) for i in range(50)])
    monkeypatch.setattr(history, 'SOURCE_LIMIT', 1500)
    monkeypatch.setattr(history, 'HISTORY_LIMIT', 1800)
    result = history.update_history(sources=[path])
    assert result.partial == 1 and result.too_old
    assert history.history_path().stat().st_size <= history.HISTORY_LIMIT
    assert history.load_history()[-1] == scan(490)
    new = scan((history.KEEP_DAYS + 1) * 86400)
    history.merge_history([new])
    assert history.load_history() == [new]


DATE = '2024-04-03'
TIMES = '11:00:00 11:01:00 11:02:00 11:03:00 11:04:00 11:05:00'


def experiment(dongle=A, rises=(7.25, 10.5)):
    return [scan(60 * phase + tick, dongle, lift)
            for phase, lift in enumerate((0, rises[0], 0, rises[1], 0)) for tick in (0, 15, 30, 45)]


def test_date_only_scan_cannot_validate_midnight_phase(tmp_path):
    from walkthrough import radio_ambient as ambient

    times = '23:59:00 00:00:00 00:01:00 00:02:00 00:03:00 00:04:00'
    edges, _ = ambient.protocol(DATE, times, '2414')
    rows = [dict(scan(lift=lift), time=edges[phase] + timedelta(seconds=tick))
            for phase, lift in enumerate((0, 9, 0, 9, 0)) for tick in (0, 15, 30)]
    midnight = rows[3]
    rows[3] = dict(midnight, time=midnight['time'].date().isoformat())
    update = history.update_history(sources=[write_scan(tmp_path / 'overnight.jsonl', rows)])
    with pytest.raises(ambient.CheckError, match='Insufficient coverage.*3, 2, 3, 3, 3'):
        ambient.run_check(A, DATE, times, '2414')
    assert update.malformed == 1 and not history.validated_receivers()

    history.update_history(sources=[write_scan(tmp_path / 'explicit.jsonl', [midnight])])
    assert ambient.run_check(A, DATE, times, '2414').startswith('validated.')
    assert history.validated_receivers() == {A}


def test_scan_and_miss_reject_malformed_clocks(tmp_path):
    bad = ['', 'Z', '+00:00', 'T00', 'x00:00:00', 'T24:00:00', 'T00:60:00',
           'T00:00:00+00:60', 'T00:00:00junk']
    rows = [dict(scan(), type=kind, time=DATE + suffix) for suffix in bad for kind in ('scan', 'miss')]
    session = history.read_session(write_scan(tmp_path / 'invalid.jsonl', rows))
    assert session.malformed == len(rows) and not session.events


def test_two_independent_on_phases_and_off_controls():
    from walkthrough import radio_ambient as ambient
    edges, frequencies = ambient.protocol(DATE, TIMES, '2414, 2419')
    for lifts, expected in [((0, 0), False), ((14, 0), False), ((6, 6), True), ((5.99, 12), False)]:
        passed, message = ambient.check_response(experiment(rises=lifts), A, edges, frequencies)
        assert passed is expected and '2419 MHz' in message
    assert not ambient.check_response(experiment(), A, edges, [2414, 2424])[0]
    rows = experiment()
    rows[-4:] = [scan(240 + i, lift=9) for i in range(4)]
    assert not ambient.check_response(rows, A, edges, frequencies)[0]
    sparse = rows[:2] * 4 + rows[4:] + experiment(B)
    with pytest.raises(ambient.CheckError, match='Insufficient'):
        ambient.check_response(sparse, A, edges, frequencies)
    for date, times, channels in [(DATE, TIMES, '2415'), (DATE, TIMES, ''), (DATE, TIMES[:26], '2414'),
                                  ('bad', TIMES, '2414'), (DATE, TIMES.replace('11:01', '11:00'), '2414')]:
        with pytest.raises(ambient.CheckError):
            ambient.protocol(date, times, channels)
    edges, _ = ambient.protocol(DATE, '23:50:00 23:55:00 00:00:00 00:05:00 00:10:00 00:15:00', '2414')
    assert edges[-1] - edges[0] == timedelta(minutes=25)


def test_check_is_local_per_receiver_and_survives_rewrites(tmp_path, capsys):
    from walkthrough import cli, radio_ambient as ambient
    path = write_scan(tmp_path / 'experiment.jsonl', experiment() + experiment(B, (0, 0)))
    history.update_history(sources=[path])
    assert cli.main(['radio', 'check', '--dongle', A, '--date', DATE, '--times', *TIMES.split(),
                     '--channels', '2414', '2419']) == 0
    assert capsys.readouterr().out.startswith('validated.')
    assert ambient.run_check(B, DATE, TIMES, '2414').startswith('unvalidated.')
    history.merge_history([scan(-22)])
    assert history.validated_receivers() == {A}
    with pytest.raises(ambient.CheckError):
        ambient.run_check(A, '2024-04-05', TIMES, '2414')
    assert history.validated_receivers() == {A}
    assert ambient.run_check(A, DATE, TIMES, '2424').startswith('unvalidated.')
    assert history.validated_receivers() == set()


def test_common_axis_own_baseline_holes_and_matching_windows():
    from walkthrough import radio_ambient as ambient
    scans = [scan(60 * i, lift=8.25 if i in (1, 2) else 0) for i in (0, 1, 2, 4, 5)]
    scans += [scan(60 * i, B, floor=-23.75) for i in range(8)]
    scans += [dict(type='miss', dongle=A, time=START + timedelta(minutes=3))]
    reports = []
    for sec, loss in [(10, 1), (80, 12), (151, 90), (181, 90)]:
        end = START + timedelta(seconds=sec)
        reports.extend([dict(type='channels', dongle=A, time=end, loss={'2414': loss, '2419': None}),
                        dict(type='sync', dongle=A, time=end, losses=int(loss > 1))])
    charts = ambient.maps(scans + reports, {A: 'First', B: 'Second'}, minutes=1)
    first, second = sorted(charts, key=lambda chart: chart['dongle'])
    assert first['delta_db'][2] == [0, 8.25, 8.25, None, 0, 0, None, None]
    assert first['delta_db'][1][2] == 0 and second['delta_db'][2] == [0] * 8
    assert first['misses'][3] == 1 and first['measured'][3] == 0
    assert '2414-2419 MHz' in first['summary'] and '11:01 to 11:03' in first['summary']
    assert '12.0%' in first['overlap'] and '1.0%' in first['overlap'] and '90.0%' not in first['overlap']
    assert 'Sync losses averaged 1.00' in first['overlap'] and 'cannot establish cause' in first['overlap']
    assert 'No overlapping' in second['overlap']


def test_html_and_json_privacy_and_validation(tmp_path):
    from walkthrough import radio_ambient as ambient, radio_page
    serial = '12345678' * 2
    history.merge_history(experiment() + experiment(serial))
    ambient.run_check(A, DATE, TIMES, '2414')
    events = history.load_history()
    for anonymous in (True, False):
        page = radio_page.write(events, tmp_path / str(anonymous), anonymous=anonymous)
        html = page.read_text(encoding='utf-8')
        data = page.with_suffix('.json').read_text(encoding='utf-8')
        assert ambient.TITLE in html and ambient.CHECK_TITLE in html
        assert 'unvalidated' in html and 'from usual' in html
        grids = json.loads(data)['ambient']
        assert [grid['status'] for grid in grids] == ['unvalidated', 'validated']
        if anonymous:
            for field in [serial, A, DATE, '11:00', '11:01', 'rssi_dbm']:
                assert field not in html + data
            assert 'Receiver B' in html and 'Day 1 day' in html
        else:
            assert DATE in html and serial in html and A in html
            assert grids[1]['summary'] in html and 'radio check' in html


def test_full_driver_id_matches_scan_without_guessing_a_suffix(tmp_path):
    from walkthrough import radio_ambient as ambient, radio_page
    serial = 'ABCDEF01' * 2
    driver = 'OHDG-' + serial
    path = write_scan(tmp_path / 'case.jsonl', [
        dict(scan(dongle=serial.lower()), time=START.astimezone().isoformat()), scan(dongle=serial)])
    rows = history.read_sources([path])
    assert rows == [scan(dongle=serial)]
    for key in (driver, 'OHDG-ABCDEF01'):
        events = rows + [dict(type='sync', time=START, dongle=key, role='leading', losses=1, restarts=0)]
        names = radio_page.aliases(events)
        assert (names[key] == names[serial]) == (key == driver)
        grid, = ambient.maps(events, names)
        assert ('Sync losses averaged' in grid['overlap']) == (key == driver)
        if key == driver:
            summary, = history.summary(events)['receivers'].values()
            assert summary['scans'] == summary['sync_windows'] == 1


@pytest.mark.parametrize('minutes', [1, 5])
def test_scan_map_yields_without_changing_chart_bytes(minutes):
    from walkthrough import radio_ambient, replay

    rows = history.canonical_events([scan(i * 2, lift=i % 3) for i in range(3073)])

    def chart():
        return json.dumps(radio_ambient.maps(rows, {A: 'Receiver A'}, minutes=minutes)).encode()

    expected = chart()
    checks = []
    token = replay.worker_cancel.set(lambda: checks.append(True))
    try:
        assert chart() == expected
        assert len(checks) >= 4 + len(history.FREQUENCIES)
    finally:
        replay.worker_cancel.reset(token)


def test_sparse_and_missed_bins_do_not_extend_the_summary():
    from walkthrough import radio_ambient as ambient
    events = experiment() + [scan(-120, lift=20), scan(-60, lift=20)]
    grid, = ambient.maps(events, {A: 'First'}, minutes=1)
    assert '11:01 to 11:02' in grid['summary'] and 'fewer than' in grid['summary']
    assert 'still contribute to the baseline' in grid['summary'] and 'Only highlight selection' in grid['summary']
    assert grid['delta_db'][2][:2] == [20, 20]
    blank, = ambient.maps([dict(type='miss', time=START, dongle=A)], {A: 'First'})
    assert blank['delta_db'][2] == [None] and 'No scan' in blank['summary']
