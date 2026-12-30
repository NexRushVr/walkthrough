"""Synthetic beam clocks, driver messages and trace transitions."""
import json
import struct
import zipfile

import numpy as np
import pytest

from fixtures.make_synthetic import DEVICES, STATION, cache_arrays, save_cache
from test_cli import run_cli
from walkthrough import anonymize, driver_log, extract, findings, light_planes, loss_map, replay

DEVICE = DEVICES[1]
BASE = STATION[4:]


def pair(repeats=500, count=500, spread=False, straddle=False):
    sink = extract.AnalysisSink()
    ticks = extract.SOB_PERIOD_TICKS[0]
    for rev in range(count):
        # No sensor model or placement clock. Raw hits must still be counted.
        sink.on_lh2_beam(DEVICE, 0, 0., rev*ticks, 0, 0, 0)
        first = .115 if not straddle or rev < repeats else .815
        for sensor, phase in [(0, first), (1, .475)]:
            sink.on_lh2_sensor(DEVICE, 0, 0., (rev + phase)*ticks / 48e6, 0, sensor)
        if rev < repeats:
            second = .255 if spread and rev % 2 else .475
            sink.on_lh2_sensor(DEVICE, 0, 0., (rev + second)*ticks / 48e6, 0, 0)
    row, = light_planes.summarize(sink.planes, {1: STATION})
    return row


def test_raw_phases_and_denominators():
    p = pair()
    assert p['sweeps'] == p['doubled_sweeps'] == p['pairs'] == 500
    assert p['doubled_sweeps_pct'] == 100
    assert p['doubled_sensors_pct'] == 50
    assert p['doubled_hits_pct'] == pytest.approx(200/3)
    assert p['verdict'] == 'plane_split' and p['pair_verdict'] == 'tight_pairs'
    assert p['near_half']
    assert p['margins'] == pytest.approx([abs(x - .5) for x in p['lobes']])
    assert p['gap_ms'] == pytest.approx([.36 * extract.SOB_PERIOD_TICKS[0] / 48000] * 3)
    assert all(len(h) == 100 for h in p['phase'].values())
    assert p['phase']['all'][47] == 1000
    assert p['phase']['first'][11] == p['phase']['second'][47] == 500
    assert '<svg' in light_planes.render({'pairs': [p]})


def test_cutoffs_and_disagreement():
    assert pair(50)['gap_ms'] is None
    assert pair(51, count=510)['verdict'] == 'plane_split'
    assert pair(51, count=511)['verdict'] == 'no_finding'
    assert pair(50)['verdict'] is None
    assert '500 sweeps and 51 timed pairs' in light_planes.render({'pairs': [pair(50)]})
    assert pair(0)['pair_lobes'] == []
    assert pair(499, count=499)['verdict'] is None
    assert pair(spread=True)['verdict'] == 'spread_doubles'
    # A tight subset alone cannot establish that both overall peaks share a half.
    ambiguous = pair(140, straddle=True)
    assert ambiguous['pair_verdict'] == 'tight_pairs'
    assert ambiguous['verdict'] == 'spread_doubles'
    assert 'all-hit peaks disagree' in light_planes.render({'pairs': [ambiguous]})


def repeated_hits(first, second, others=(), channel=0):
    light = extract.ChannelLight(channel, light_planes.Phases())
    for rev in range(500):
        light.beam(rev * light.nominal, 0)
        light.hit((rev + first) * light.nominal, 0, 0)
        light.hit((rev + second) * light.nominal, 0, 0)
        for sensor, phase in enumerate(others, 1):
            light.hit((rev + phase) * light.nominal, sensor, 0)
    row, = light_planes.summarize({(DEVICE, channel): light}, {channel + 1: STATION})
    return row


def plane_finding(row):
    return next(findings.plane_findings({'pairs': [row]})).observation


@pytest.mark.parametrize('others', [(), (.405,)])
def test_sub_millisecond_repeat_is_inconclusive(others):
    row = repeated_hits(.105, .106, others)
    assert row['gap_ms'][1] == pytest.approx(.020, abs=.0001)
    assert len(row['lobes']) == 1 + len(others)
    assert row['pair_lobes'] == pytest.approx([.105, .105])
    assert row['verdict'] == row['pair_verdict'] == 'spread_doubles'
    assert 'inconclusive' in plane_finding(row)
    assert 'both laser planes' not in plane_finding(row)


@pytest.mark.parametrize('first, second', [(.005, .305), (.195, .495), (.505, .805), (.695, .995)])
def test_boundary_peaks_stay_in_their_half(first, second):
    row = repeated_hits(first, second)
    assert row['lobes'] == pytest.approx([first, second])
    assert row['pair_lobes'] == pytest.approx(row['lobes'])
    assert row['verdict'] == 'plane_split'
    assert 'both laser planes' in plane_finding(row)


def test_one_peak_across_sync_word():
    h = [0] * light_planes.BINS
    h[-1], h[0] = 1, 3
    assert light_planes.peaks(h) == pytest.approx([.0025])


def test_tight_pairs_must_match_distinct_all_hit_lobes():
    row = repeated_hits(.105, .405, (.195,) * 3 + (.375,) * 3)
    assert row['lobes'] == pytest.approx([.195, .375])
    assert row['pair_verdict'] == 'tight_pairs'
    assert row['verdict'] == 'spread_doubles'
    assert 'inconclusive' in plane_finding(row)
    assert light_planes.classify(500, 100, [6.] * 3, .020, [.105, .405], [.105])[1] == 'spread_doubles'


@pytest.mark.parametrize('gap, expected', [(.24, False), (.25, True), (.40, True), (.41, False)])
def test_gap_is_relative_to_the_channel_period(gap, expected):
    for channel in (0, 15):
        row = repeated_hits(.035, .035 + gap, channel=channel)
        assert (row['verdict'] == 'plane_split') == expected


def test_channel_missing_from_replay_uses_zip_metadata(tmp_path):
    p = pair()
    p['base'] = None
    cache = tmp_path / 'cache.npz'
    np.savez(cache, light_planes=json.dumps([p]))
    info = tmp_path / 'info.txt'
    info.write_text(f'{STATION} channel 1 2.0', encoding='utf-16')
    report = light_planes.run(cache, tmp_path, 'Synthetic', info)
    assert json.loads(report.read_bytes())['pairs'][0]['base'] == STATION
    assert f'Base station 1 ({STATION})' in report.with_suffix('.html').read_text(encoding='utf-8')


def test_lh1_only_report_has_no_plane_verdict(run_cli, tmp_path):
    run, recording, _ = run_cli
    serial = DEVICES[0].encode('ascii')
    with recording.open('ab') as capture:
        # Wired optical endpoint and a legacy pulse report with six empty slots.
        capture.write(struct.pack('<BHHHBBI', 1, 3, 0x28DE, 0, 0, 1, len(serial)))
        capture.write(serial + struct.pack('<bbI', -1, -1, 0))
        pulses = struct.pack('<BBxHI', 0x21, 1, 100, 5000) + b'\xff' * 48
        capture.write(struct.pack('<BdHBH', 2, 131., 3, 1, len(pulses)) + pulses)
    out = tmp_path / 'report'
    assert run(out) == 0
    assert json.loads((out / 'light_planes.json').read_bytes())['pairs'] == []
    assert 'No raw Lighthouse 2.0' in (out / 'light_planes.html').read_text(encoding='utf-8')
    for name in ('light_planes.html', 'occlusion_map.html', 'index.html'):
        page = (out / name).read_text(encoding='utf-8')
        assert '2.0 base stations' in page
        assert 'Record more motion' not in page and 'Timing needs' not in page


def test_tracking_start_without_a_loss():
    section = driver_log.breakdown([(1., DEVICE, 'uninitialized -> tracking')])
    assert section['timeline'] == [dict(t=1., device=DEVICE, kind='tracking', previous='uninitialized')]
    assert not section['losses']
    assert findings.tracking('current', section).state == findings.CLEAR
    assert not driver_log.breakdown([(1., DEVICE, 'uninitialized -> lost')])['losses']


def test_all_intervals_across_restarts_are_unmeasured():
    stream = extract.Stream()
    stream.segments = [(0, extract.gaps.LINK_DOORMAN)]
    for i, ticks in enumerate((1000, 2000, 3000)):
        if i:
            stream.restart()
        stream.ticks.append(ticks)
        stream.host.append(i * 0.004)
    bins, unplaced, check = stream.missing(4)
    assert 'missing' not in check and check['error'] == 'no sample interval without a stream restart'
    assert not extract.gaps.motion_measured({'gap_check': check})
    assert not bins.any() and not unplaced.any()


@pytest.mark.parametrize('check', [{}, {'error': 'nonpositive median IMU step'},
                                   {'error': 'no sample interval without a stream restart'}])
def test_unscorable_wireless_stream(check):
    info, arrays = cache_arrays(10, wireless=True)
    info['metadata'][1]['gap_check'] = check
    arrays['received'][:2, 1] = 1
    arrays['kind'][:] = 1
    radio = loss_map.analyze(info, arrays)
    row = radio['devices'][DEVICE]
    assert row['received'] == 2 and row['motion_measured'] is False
    assert row['missing'] is row['missing_pct'] is row['first_half_pct'] is row['second_half_pct'] is None
    assert not row['floor_cells'] and not row['time_counts']
    assert not row['room_bearing_counts'] and not row['body_bearing_counts']
    assert row['hotspot_threshold_pct'] is None
    assert 'Not measured' in loss_map.render(radio)


@pytest.mark.parametrize('missing', [0, 10])
def test_wireless_counts_stay_on_the_wireless_page(missing):
    info, arrays = cache_arrays(100, wireless=True)
    arrays['received'][0, 1] = 90
    arrays['missing'][0, 1] = missing
    radio = loss_map.analyze(info, arrays)
    assert radio['devices'][DEVICE]['time_counts'] == [[0, 90, missing]]
    assert 'Peak window' not in loss_map.render(radio)
    driver = dict(replay=None, current=None, previous=None, origin_one_keyframe=[])
    rows = findings.summarize(dict(devices={}), radio, dict(bases={}), dict(pairs=[]), driver)
    assert all(not f.target.startswith('loss_map') for f, _, _ in rows)


def rejection(reason='IMU rotation', correction='3.25 deg', slot=None):
    target = f'{slot}: ' if slot else ''
    unit = correction.split()[-1]
    return (f'{DEVICE}: base {BASE}: 20 well-lit frames rejected in a row '
            f'({reason} over limit, 6 sensor rows; {target}correction {correction}, limit 1.00 {unit})')


TRIGGER = (f"{DEVICE}: base {BASE}'s light keeps contradicting the pose from ABCDEF01: "
           f"reacquiring on {BASE} (attempt 2)")
WINDOW = 'light diagnostics (2 s): 80 frames, 4 used, 1 late, 75 not used otherwise'


@pytest.mark.parametrize('encoding', ['utf-8', 'utf-8-sig', 'utf-16'])
def test_events_and_totals(tmp_path, encoding):
    path = tmp_path / 'openhouse.txt'
    lines = [
        ('23:59:59.000', f'{DEVICE}: ' + rejection()),
        ('23:59:59.100', rejection('alternate base position', '72.25 cm', BASE)),
        ('23:59:59.150', rejection('gravity tilt')),
        ('23:59:59.200', TRIGGER),
        ('23:59:59.700', f'{DEVICE}: coasting -> lost'),
        ('00:00:00.000', f'{DEVICE}: Resetting tracking'),
        ('00:00:03.000', f'{DEVICE}: {WINDOW}'),
        ('00:00:05.000', f'{DEVICE}: REACQUIRED base {BASE}'),
        ('00:00:05.200', f'{DEVICE}: lost -> tracking'),
        ('00:00:07.000', 'slow RunFrame: 50 ms (stock driver 49 ms)'),
    ]
    path.write_text(''.join(f"2025-01-0{1 if t.startswith('23') else 2} {t} [INFO] {s}\n" for t, s in lines),
                    encoding=encoding)
    data = driver_log.breakdown(driver_log.log_rows(path, False))
    r = data['rejections']
    assert r['counts_match'] and r['raw'] == r['parsed'] == 3 and r['bases'] == {STATION: 3}
    assert [g['reason'] for g in r['groups']] == ['IMU rotation', 'alternate base position', 'gravity tilt']
    assert r['groups'][1]['runs'][0] == dict(t=59.1, correction=72.25, unit='cm', limit=1.,
                                            correction_base=STATION, rows=6, frames=20)
    assert data['events_per_minute'] == [dict(minute=0, events=5), dict(minute=1, events=1)]
    loss, = data['losses']
    assert loss['duration_s'] == 5.5
    assert loss['trigger']['primary'] == 'LHB-ABCDEF01'
    assert loss['trigger']['attempt'] == 2 and loss['trigger']['base'] == STATION
    assert loss['frames'] == 80 and loss['used'] == 4
    assert data['light_windows'][0]['most_light_unused']
    assert data['light_window_clock'] == 'live wall clock'
    page = driver_log.render(dict(current=data, previous=None, replay=None))
    assert 'live wall-clock' in page and '4 / 80' in page
    assert data['slow_runframe'][0]['stock_display_ms'] == 49


def test_numbers_no_driver_prints_do_not_stop_the_report(tmp_path):
    # float() makes infinity of 400 digits, which a report cannot hold. From Python 3.11 on, int() refuses 5000.
    path, long, longer = tmp_path / 'openhouse.txt', '9' * 400, '9' * 5000
    window = 'light diagnostics (%s s): %s frames, %s used, 1 late, %s not used otherwise; %s IMU samples'
    lines = ['slow RunFrame: 50.5 ms (stock driver 49 ms)', f'slow RunFrame: {long} ms (stock driver 49 ms)',
             f'slow RunFrame: 50 ms (stock driver {long}.5 ms)', 'slow RunFrame 123456789.25 ms (stock driver 0 ms)',
             *(f'{DEVICE}: {window % numbers}' for numbers in (
                 (30, 80, 4, 75, 900), (long, 80, 4, 75, 900), (30, long, 4, 75, 900), (30, longer, 4, 75, 900),
                 (30, 80, long, 75, 900), (30, 80, longer, 75, 900), (30, 80, 4, long, 900), (30, 80, 4, longer, 900),
                 (30, 80, 4, 75, longer))),
             f'{DEVICE}: reacquiring on ABCDEF02 (attempt 2)', f'{DEVICE}: reacquiring on ABCDEF02 (attempt {longer})',
             rejection(), rejection().replace('20 well-lit', f'{longer} well-lit'),
             rejection().replace('6 sensor', f'{longer} sensor')]
    path.write_text(''.join(f'2025-01-02 00:00:{i:02}.000 [INFO] {s}\n' for i, s in enumerate(lines)), encoding='utf-8')
    info, arrays = cache_arrays(10)
    cache = save_cache(tmp_path / 'cache.npz', info, dict(arrays, states='[]'))
    driver_log.run(cache, tmp_path / 'out', 'synthetic', current_log=path)
    live = json.loads((tmp_path / 'out' / 'driver_log.json').read_bytes())['current']
    assert live['slow_runframe'] == [dict(t=0., total_ms=50.5, stock_display_ms=49.),
                                     dict(t=3., total_ms=123456789.25, stock_display_ms=0.)]
    # Only the last of the damaged windows can still be used: its number of motion samples is unknown.
    assert [(w['t'], w['seconds'], w['frames'], w['used'], w['unused_otherwise'], w['motion_samples'])
            for w in live['light_windows']] == [(4., 30., 80, 4, 75, 900), (12., 30., 80, 4, 75, None)]
    assert [(e['t'], e['kind'], e['attempt']) for e in live['timeline']] == [
        (13., 'reacquiring on', 2), (14., 'reacquiring on', None)]
    assert (live['rejections']['raw'], live['rejections']['parsed']) == (3, 1)


def test_unparsed_rejections_are_visible():
    s = driver_log.breakdown([(0., None, rejection()), (1., None, 'unknown ' + driver_log.MARKER)])
    r = s['rejections']
    assert not r['counts_match'] and r['parsed'] == 1 and r['raw'] == 2
    data = dict(replay=None, previous=None, current=s, origin_one_keyframe=[])
    assert 'Counts differ' in driver_log.render(data)
    assert 'incomplete' in next(findings.light_use('current', s)).observation


@pytest.mark.parametrize('reason,unit', [
    ('IMU rotation', 'deg'), ('gravity magnitude', 'm/s2'), ('gravity tilt', 'deg'),
    ('angular rate', 'rad/s'), ('alternate base position', 'cm'), ('alternate base rotation', 'deg'),
])
def test_complete_correction_and_limit(reason, unit):
    slot = 'ABCDEF01' if reason.startswith('alternate') else None
    msg = rejection(reason, f'4.25 {unit}', slot)
    section = driver_log.breakdown([(0., None, msg)])
    r = section['rejections']
    assert r['counts_match'] and r['raw'] == r['parsed'] == 1
    group, = r['groups']
    assert group['reason'] == reason and group['base'] == STATION
    run, = group['runs']
    assert run['correction_base'] == ('LHB-ABCDEF01' if slot else None)
    assert (run['correction'], run['limit'], run['unit']) == (4.25, 1., unit)
    html = driver_log.render(dict(current=section, previous=None, replay=None))
    assert f'4.25 {unit}' in html and f'limit 1.0 {unit}' in html
    if slot:
        assert 'LHB-ABCDEF01' in html and STATION in html


@pytest.mark.parametrize('value', ['nan', '-nan(ind)', 'inf', '-inf'])
def test_nonfinite_value_is_json_safe(value):
    section = driver_log.breakdown([(0., None, rejection('angular rate', f'{value} rad/s', None))])
    r = section['rejections']
    assert r['counts_match'] and r['groups'][0]['runs'][0]['correction'] == value
    assert value in driver_log.render(dict(current=section, previous=None, replay=None))
    json.dumps(section, allow_nan=False)


@pytest.mark.parametrize('reason', ['too few sensor rows', 'non-finite correction', 'unknown',
                                    'angular rate over limit'])
def test_warning_without_correction(reason):
    msg = f'{DEVICE}: base {BASE}: 12 {driver_log.MARKER} ({reason}, 2 sensor rows)'
    section = driver_log.breakdown([(0., None, msg)])
    r = section['rejections']
    assert r['counts_match'] and r['parsed'] == 1
    run, = r['groups'][0]['runs']
    assert run['rows'] == 2 and run['correction'] is run['correction_base'] is run['limit'] is run['unit'] is None
    assert 'No correction reported' in driver_log.render(dict(current=section, previous=None, replay=None))


@pytest.mark.parametrize('tail', [
    '4.25 m/s2x, limit 1.00 m/s2x)', '4.25 m, limit 1.00 m)', '4.25 m/s2, limit 1.00 deg)',
    '4.25 m/s2)', '4.25 m/s2, limit 1.00 m/s2', '4.25 m/s2, limit 1.00 m/s2; extra)',
])
def test_partial_warning_fails_the_raw_count(tail):
    good = rejection('gravity magnitude', '4.25 m/s2', None)
    broken = good.replace('4.25 m/s2, limit 1.00 m/s2)', tail)
    section = driver_log.breakdown([(0., None, good), (1., None, broken)])
    r = section['rejections']
    assert not r['counts_match'] and (r['parsed'], r['raw']) == (1, 2)
    assert 'Counts differ' in driver_log.render(dict(current=section, previous=None, replay=None))


def test_whole_second_window_overlaps_start():
    window = 'light diagnostics (10 s): 100 frames, 5 used, 95 not used otherwise'
    section = driver_log.breakdown([
        (.2, DEVICE, 'coasting -> lost'), (10.4, DEVICE, window), (10.5, DEVICE, 'lost -> tracking'),
    ])
    loss, = section['losses']
    assert loss['full_windows'] == loss['used'] == loss['frames'] == 0
    overlap, = loss['overlapping_windows']
    assert overlap['end_s'] == 10.4
    assert overlap['note'] == 'may overlap the loss, so it may include frames from before or after it'
    page = driver_log.render(dict(current=section, previous=None, replay=None))
    assert overlap['note'] in page and '5 / 100' not in page


def test_window_starting_after_recovery_is_not_an_overlap():
    window = 'light diagnostics (10 s): 100 frames, 5 used, 95 not used otherwise'
    section = driver_log.breakdown([
        (10.2, DEVICE, 'coasting -> lost'), (10.3, DEVICE, 'lost -> tracking'),
        (10.95, DEVICE, window), (20.95, DEVICE, window),
    ])
    loss, = section['losses']
    # 10 s printed spans may really be up to 11 s: both windows could include loss time
    assert [w['end_s'] for w in loss['overlapping_windows']] == [10.95, 20.95]
    assert loss['full_windows'] == loss['frames'] == 0


def test_window_spanning_whole_loss_is_listed():
    window = 'light diagnostics (10 s): 100 frames, 5 used, 95 not used otherwise'
    section = driver_log.breakdown([
        (99.5, DEVICE, window), (100.0, DEVICE, 'coasting -> lost'),
        (100.1, DEVICE, 'lost -> tracking'), (109.5, DEVICE, window), (125.0, DEVICE, window),
    ])
    loss, = section['losses']
    assert [w['end_s'] for w in loss['overlapping_windows']] == [109.5]
    assert loss['full_windows'] == loss['frames'] == 0


def test_whole_second_window_inclusive_boundary():
    section = driver_log.breakdown([
        (.2, DEVICE, 'coasting -> lost'), (3.2, DEVICE, WINDOW),
        (5.2, DEVICE, 'lost -> tracking'), (5.201, DEVICE, WINDOW), (8.3, DEVICE, WINDOW),
    ])
    loss, = section['losses']
    assert (loss['full_windows'], loss['used'], loss['frames']) == (1, 4, 80)
    # ends 1 ms after recovery: mostly loss time, listed; the 8.3 s window cannot reach back to 5.2 s
    assert [w['end_s'] for w in loss['overlapping_windows']] == [5.201]
    page = driver_log.render(dict(current=None, previous=section, replay=None))
    assert 'estimates from whole-second windows' in loss['frame_totals_note'] in page
    assert '4 / 80' in page


@pytest.mark.parametrize('replay_log', [False, True])
def test_restart_and_reacquisition_can_differ(replay_log):
    rows = [(1., DEVICE, TRIGGER), (1.5, DEVICE, 'coasting -> lost'),
            (2., DEVICE, 'REACQUIRED base 2'), (2.5, DEVICES[0], 'REACQUIRED base 1'),
            (3., DEVICE, 'lost -> tracking')]
    changes = [(0., DEVICE, 'tracking'), (1.5, DEVICE, 'lost'), (3., DEVICE, 'tracking')]
    section = driver_log.breakdown(rows, changes if replay_log else None)
    text = findings.tracking('replay' if replay_log else 'current', section).observation
    assert f'announced a restart on {STATION}' in text
    assert f'reacquired tracking on {driver_log.base("2")}' in text


def test_replay_losses_independent_of_wall_clock_cadence():
    changes = [(10., DEVICE, 'tracking'), (11., DEVICE, 'lost'), (20., DEVICE, 'tracking')]
    a = driver_log.breakdown([(4., DEVICE, WINDOW)], changes)
    b = driver_log.breakdown([(3., DEVICE, WINDOW), (6., DEVICE, WINDOW.replace('4 used', '25 used'))], changes)
    assert a['losses'] == b['losses'] == [dict(device=DEVICE, start_s=1., end_s=10., duration_s=9., trigger=None)]
    assert a['light_windows'] == b['light_windows'] == []
    html = driver_log.render(dict(current=None, previous=None, replay=a))
    assert 'wall time' in html and 'Used / frames' not in html


@pytest.mark.parametrize('message', [f'{DEVICE} disconnected', f'{DEVICE}: disconnected', 'disconnected'])
def test_standalone_disconnect_splits_losses(message):
    section = driver_log.breakdown([
        (0., DEVICE, TRIGGER), (.1, DEVICE, 'coasting -> lost'), (.2, DEVICE, message),
        (.3, DEVICE, 'lost -> tracking'), (.4, DEVICE, 'coasting -> lost'), (3., DEVICE, 'lost -> tracking'),
    ])
    interrupted, recovered = section['losses']
    assert interrupted['disconnected_s'] == .2 and interrupted['end_s'] is interrupted['duration_s'] is None
    assert recovered['duration_s'] == 2.6 and recovered['trigger'] is None
    assert 'Disconnected' in driver_log.render(dict(current=section, previous=None, replay=None))


def test_no_matching_light_count_is_labelled():
    section = driver_log.breakdown([(61., DEVICE, 'none fits the pose')])
    assert section['events_per_minute'] == [dict(minute=1, events=1)]
    assert 'no matching light' in driver_log.render(dict(current=section, previous=None, replay=None)).split(
        'Events per minute')[1].split('</thead>')[0]


def test_replay_isolates_model_scale(tmp_path, monkeypatch):
    path = 'drivers/lighthouse/resources/lighthouse_scale.json'
    resources = tmp_path / 'runtime'
    (resources / path).parent.mkdir(parents=True)
    (resources / path).write_text('{}')
    monkeypatch.setenv('STEAMVR_PATH', str(resources))
    env = replay._offline_env(tmp_path / 'isolated')
    assert env['STEAMVR_PATH'] == str(tmp_path / 'isolated' / 'no-steamvr')
    assert not (tmp_path / 'isolated' / 'no-steamvr' / path).exists()


def test_replay_error_on_stdout_only(run_cli, tmp_path, capsys):
    run, recording, _ = run_cli
    tool = recording.with_name('fake_lhtool.py')
    tool.write_text("import json,sys\nprint(json.dumps(dict(level='ERR', event='cannot open capture private-name')))\n"
                    "sys.exit(2)\n", encoding='utf-8')
    assert run(tmp_path / 'unused', '--anonymize') == 1
    error = capsys.readouterr().err
    assert 'Cannot open capture' in error and 'as new as the recording' in error and replay.RELEASES in error
    assert 'private-name' not in error


def test_other_devices_and_partial_windows_do_not_explain_a_loss():
    data = driver_log.breakdown([
        (0., DEVICE, TRIGGER), (2., DEVICE, 'coasting -> lost'),
        (2.2, DEVICES[0], 'lost -> tracking'), (2.9, DEVICE, WINDOW),
        (4., DEVICES[0], WINDOW), (4.1, DEVICE, 'lost -> tracking'),
    ])
    loss, = data['losses']
    assert loss['duration_s'] == 2.1 and loss['trigger'] is None
    assert loss['full_windows'] == loss['frames'] == 0


def test_trace_and_stdout_bom_no_startup_or_duplicate_loss(tmp_path):
    trace = tmp_path / 'trace.jsonl'
    stdout = tmp_path / 'stdout.jsonl'
    states = ['lost', 'tracking', 'coasting', 'lost', 'lost', 'tracking', 'lost', 'disconnected', 'tracking']
    trace.write_text(''.join(json.dumps(dict(t=10+i, serial=DEVICE, state=s)) + '\n'
                             for i, s in enumerate(states)), encoding='utf-16')
    events = [(12.5, TRIGGER), (13., 'coasting -> lost'), (15., WINDOW), (15., 'lost -> tracking')]
    stdout.write_text(''.join(json.dumps(dict(t=t, serial=DEVICE, event=s)) + '\n'
                              for t, s in events), encoding='utf-16')
    changes = []
    extract.read_poses(trace, 10., [DEVICE], 100, changes=changes)
    data = driver_log.breakdown(driver_log.replay_rows(stdout, changes[0][0]), changes)
    assert len(changes) == 8
    closed, interrupted = data['losses']
    assert closed['start_s'] == 3 and closed['duration_s'] == 2 and closed['trigger']['base'] == STATION
    assert not {'full_windows', 'frames', 'used'} & closed.keys() and interrupted['duration_s'] is None
    info = dict(capture_start=9.95, devices=[DEVICE], bin_s=.1)
    cache = {'info': json.dumps(info), 'seen': np.ones((90, 1, 2))}
    driver_log.recorded_light(cache, 10., data['losses'])
    assert closed['recorded_sweeps'] == 38
    text = findings.tracking('replay', data).observation
    assert 'contradicting base' in text and '38 recorded sweeps in complete bins' in text


def test_zip_logs_are_separate_and_redacted(run_cli, tmp_path):
    run, recording, _ = run_cli
    archive = tmp_path / 'session.zip'
    other = 'LHR-1A2B3C4D'
    previous = 'Sat Jan 04 2025 01:02:03.004 [Info] - lighthouse: [WARN] '
    message = rejection('alternate base position', '2.00 cm', slot='ABCDEF01').replace(DEVICE, other)
    message = message.replace(BASE, 'DEADBEEF')
    room = json.loads(recording.with_name('roommap.json').read_bytes())
    room['rooms'][0]['bases'][0]['origin'] = True
    with zipfile.ZipFile(archive, 'w') as z:
        z.write(recording, 'recording/' + recording.name)
        z.writestr('config/roommap.json', json.dumps(room))
        z.writestr('info.txt', f'{STATION} channel 1 2.0: seen, 0.0 mm, 1 keyframes')
        z.writestr('logs/openhouse.txt', ('2025-01-04 04:00:00.000 [INFO] ' + rejection()).encode('utf-16'))
        z.writestr('steamvr/vrserver.previous.txt', f'{previous}{message}\n{message}\n{previous}{TRIGGER}')
        z.writestr('steamvr/vrserver.txt', 'ignored')
    shared = tmp_path / 'share'
    assert run(shared, '--anonymize', source=archive) == 0
    data = json.loads((shared / 'driver_log.json').read_bytes())
    assert data['current']['rejections']['bases'] == {'Base ch 1': 1}
    assert data['previous']['rejections']['raw'] == 1
    assert data['previous']['timeline'][0]['t'] == 3.004
    group, = data['previous']['rejections']['groups']
    assert group['device'].startswith('Tracker ')
    assert group['runs'][0]['correction_base'].startswith('Base ')
    assert group['runs'][0]['correction_base'] != group['base']
    assert data['origin_one_keyframe'] == ['Base ch 1']
    index = (shared / 'index.html').read_text(encoding='utf-8')
    assert 'Base station 1 accounts for 1 of 1' in index and 'Base station 1 is the origin base station of this room.' in index
    for path in shared.iterdir():
        text = path.read_text(encoding='utf-8')
        assert not anonymize.SERIAL.search(text) and 'DEADBEEF' not in text


def test_plane_identifiers_rebuilt(tmp_path):
    data = dict(recording='capture', pairs=[pair()])
    (tmp_path / 'light_planes.json').write_text(json.dumps(data))
    (tmp_path / 'light_planes.html').write_text(light_planes.render(data))
    anonymize.apply(tmp_path, {DEVICE: 'Tracker 1', STATION: 'Base ch 1'}, shared_recording='Shared session')
    for path in tmp_path.iterdir():
        text = path.read_text(encoding='utf-8')
        assert DEVICE not in text and BASE not in text and 'Tracker 1' in text
        assert ('Base ch 1' if path.suffix == '.json' else 'Base station 1') in text  # data label and shown name


def test_summary_states_and_clocks():
    body = dict(devices={DEVICE: dict(guess='foot')})
    radio = dict(time_bin_s=10, duration_s=10, devices={DEVICE: dict(time_counts=[[0, 2000, 0]])})
    counts = dict(device=DEVICE, adjusted_expected=800, adjusted_seen=760)
    optical = dict(bases={STATION: dict(devices=[counts])})
    driver = dict(replay=None, current=None, previous=None, origin_one_keyframe=[])

    def summary(plane):
        return findings.summarize(body, radio, optical, dict(pairs=[plane]), driver)

    short = summary(pair(50))
    assert short[0][0].state == 'Insufficient evidence'
    assert any('500 sweeps and 51 timed pairs' in f.observation for f, _, _ in short)
    driver['current'] = driver_log.breakdown([(21., DEVICE, 'coasting -> tracking')])
    driver['replay'] = driver_log.breakdown([], [(2., DEVICE, 'tracking')])
    clean = pair(55, count=700)
    assert all(f.state == 'No finding' for f, _, _ in summary(clean))
    counts['adjusted_seen'] = 40
    observed = summary(clean)
    assert {f.target for f, _, _ in observed if f.state == 'Finding'} == {'occlusion_map.html#base-0-0'}
    section = driver_log.breakdown([], [(2., DEVICE, 'tracking'), (3., DEVICE, 'lost'), (5., DEVICE, 'tracking')])
    section['recording_offset_s'] = 2.
    driver['replay'] = section
    section['losses'][0]['recorded_sweeps'] = 0
    lead, who, link = summary(clean)[0]
    assert 'Recording 3.000 s' in lead.source and '0 recorded sweeps in complete bins' in lead.observation
    plain = findings.tracking('replay', section, plain=True)
    assert '0 laser passes' in plain.observation and 'bins' not in plain.observation
    assert who.startswith('Possibly your ') and link == 'body_roles.html#role-0'
    assert findings.clock('current', driver['current'], 21.) == 'Live log +21.000 s'
    broken = driver_log.breakdown([], [(0., DEVICE, 'tracking'), (1., DEVICE, 'lost'),
                                      (2., DEVICE, 'disconnected'), (7., DEVICE, 'tracking')])
    lead = findings.tracking('replay', broken)
    assert 'disconnect' in lead.observation and 'unknown' in lead.observation
    assert '6.000' not in lead.observation


def test_missing_channels_and_zero_sweeps_are_distinct():
    info = dict(capture_start=0., devices=[DEVICE], bin_s=.1)
    cache = dict(info=json.dumps(info), seen=np.zeros((10, 1, 0)))
    loss = dict(start_s=0., end_s=1., device=DEVICE)
    driver_log.recorded_light(cache, 0., [loss])
    assert 'recorded_sweeps' not in loss
    cache['seen'] = np.zeros((10, 1, 1))
    cache['seen'][0] = 1
    loss['start_s'] = .1
    driver_log.recorded_light(cache, 0., [loss])
    assert loss['recorded_sweeps'] == 0


def test_replay_counts_only_complete_bins_without_rounding_boundaries():
    info = dict(capture_start=0., devices=[DEVICE], bin_s=.1)
    seen = np.zeros((50, 1, 1))
    seen[41:43, 0, 0] = [1, 21]
    cache = dict(info=json.dumps(info), seen=seen)
    loss = dict(start_s=4.1, end_s=4.3, duration_s=.2, device=DEVICE, trigger=None)
    driver_log.recorded_light(cache, 0., [loss])
    assert loss['recorded_sweeps'] == 1
    text = findings.tracking('replay', dict(losses=[loss])).observation
    assert '1 recorded sweep in complete bins.' in text and 'receiving light' not in text


def test_untimed_loss_is_not_a_clear_result():
    section = dict(losses=[], timeline=[dict(t=None, device=DEVICE, kind='tracking'),
                                        dict(t=None, device=DEVICE, kind='lost'),
                                        dict(t=None, device=DEVICE, kind='tracking')])
    result = findings.tracking('current', section)
    assert result.state == findings.UNKNOWN and 'without timestamps' in result.observation


def test_existing_empty_output_folder_is_accepted(tmp_path):
    from walkthrough import cli
    empty = tmp_path / 'out'
    empty.mkdir()
    cli._check_output(empty)
    (empty / 'notes.txt').write_text('x')  # unrelated files are fine, as published
    cli._check_output(empty)
    (empty / 'index.html').write_text('x')
    with pytest.raises(FileExistsError):
        cli._check_output(empty)


def test_lost_at_startup_is_not_an_untimed_loss():
    section = dict(losses=[], timeline=[dict(t=0., device=DEVICE, kind='lost'),
                                        dict(t=2., device=DEVICE, kind='tracking')])
    result = findings.tracking('replay', section)
    assert 'without timestamps' not in result.observation


@pytest.mark.parametrize('sweeps, pairs', [(1000, light_planes.MIN_PAIRS - 1), (light_planes.MIN_SWEEPS - 1, 600)])
def test_cached_verdict_below_the_evidence_limits_is_withheld(tmp_path, sweeps, pairs):
    # A cache from an older version can hold a verdict that the current limits withhold.
    p = pair()
    p.update(sweeps=sweeps, pairs=pairs, verdict='no_finding', pair_verdict='no_finding', gap_ms=[1., 2., 3.])
    cache = tmp_path / 'cache.npz'
    np.savez(cache, light_planes=json.dumps([p]))
    report = light_planes.run(cache, tmp_path, 'Synthetic')
    row, = json.loads(report.read_bytes())['pairs']
    assert row['verdict'] is None and row['pair_verdict'] is None
    page = report.with_suffix('.html').read_text(encoding='utf-8')
    assert f'Not enough data (need {light_planes.MIN_SWEEPS} sweeps and {light_planes.MIN_PAIRS} timed pairs)' in page
    assert 'For 1, the result was inconclusive.' in page
    fresh = pair()
    np.savez(cache, light_planes=json.dumps([fresh]))
    (tmp_path / 'fresh').mkdir()
    assert json.loads(light_planes.run(cache, tmp_path / 'fresh', 'Synthetic').read_bytes())['pairs'][0] == fresh


def bearing_session(minutes=10, flat=False):
    """Usable bins for the first minutes only, the tracker circling the head once every five seconds."""
    n = minutes * 600
    t = np.arange(n) * .1
    bearing = 2 * np.pi * np.arange(n) / 50
    missing = np.full(n, 20) if flat else np.round(100 * (.2 - .1 * np.cos(bearing - 1.))).astype(int)
    return t, np.full((n, 2), .1), bearing, 100 - missing, missing


def test_bearing_split_uses_the_session_halves():
    # Loss data from the first half only: the split check has nothing from the second half to compare.
    fit = loss_map.fit_direction(*bearing_session(), midpoint=600.)
    assert fit['split_bearings_deg'][1] is None and fit['split_difference_deg'] is None
    assert fit['confidence'] == 'weak'
    # Data across the whole session still supports a direction.
    fit = loss_map.fit_direction(*bearing_session(), midpoint=300.)
    assert fit['confidence'] == 'moderate' and abs(fit['bearing_deg'] - 57.3) < 1


def test_flat_loss_has_no_bearing():
    fit = loss_map.fit_direction(*bearing_session(flat=True), midpoint=300.)
    assert fit['confidence'] == 'insufficient' and 'bearing_deg' not in fit
    assert loss_map.shown_bearing(fit) == '\u2014'


def test_bearing_split_at_the_exact_midpoint_not_the_minute():
    # The midpoint falls inside a minute block. Samples after it belong to the second half only, so data
    # from one half cannot check itself even when it starts in the midpoint's minute.
    t, p, bearing, received, missing = bearing_session()
    fit = loss_map.fit_direction(t + 610, p, bearing, received, missing, midpoint=605.)
    assert fit['split_bearings_deg'][0] is None and fit['split_difference_deg'] is None
    assert fit['confidence'] == 'weak'
