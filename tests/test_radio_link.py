"""Interruptions that follow missing radio data, told apart from blocked light. Synthetic data only."""

import json

import numpy as np
import pytest

from walkthrough import anonymize, driver_log, radio_link

TRACKER, STEADY, HAND, HEAD = 'LHR-ABCDEF01', 'LHR-ABCDEF02', 'LHR-ABCDEF03', 'LHR-ABCDEF04'
BINS, RATE = 600, 25  # a minute of 0.1 s bins, 250 motion samples a second


def meta(link='stock receiver', pid=0x2101):
    return dict(model='Sensor', endpoints=[[link, pid, 0]], gap_check=dict(missing=0, received=1, period_ticks=192000))


def session(slips, *, gap=20, background=0, devices=(TRACKER,), kinds=None):
    """Counts per bin, and states where each listed device leaves tracking at the given seconds.

    gap: samples missing in each of the three bins before a slip. background: missing in every bin."""
    info = dict(capture_start=100., bin_s=.1, devices=list(devices),
                metadata=[(kinds or {}).get(d, meta()) for d in devices])
    received = np.full((BINS, len(devices)), RATE - background, np.uint32)
    missing = np.full((BINS, len(devices)), background, np.uint32)
    states = [[100., d, 'tracking'] for d in devices]
    for i, d in enumerate(devices):
        for t in slips:
            b = int(round(t * 10))
            received[b - 2:b + 1, i] -= gap
            missing[b - 2:b + 1, i] += gap
            states += [[100 + t + .05, d, 'coasting'], [100 + t + .4, d, 'tracking']]
    return info, received, missing, sorted(states, key=lambda row: row[0])


def test_slips_after_radio_gaps_fire():
    row, = radio_link.measure(*session(range(5, 55, 5), background=2))
    assert (row['device'], row['events'], row['events_after_gap']) == (TRACKER, 10, 10)
    assert row['before_pct'] == pytest.approx(100 * (3 * 20 + 6 * 2) / (6 * 25), abs=.01)
    assert row['rest_pct'] == 8
    assert row['missing_pct'] > radio_link.MIN_MISSING_PCT
    assert radio_link.follows(row)
    assert radio_link.pattern(row) == ('In the half second before it started coasting or lost tracking (10 times), '
                                       '48% of its motion samples were missing. In the rest of the recording, '
                                       '8% were missing.')


def test_blocked_light_does_not_fire():
    """The motion samples keep their usual loss while the device slips: light was blocked, not the radio."""
    row, = radio_link.measure(*session(range(5, 55, 5), gap=0, background=3))
    assert (row['events'], row['events_after_gap'], row['before_pct'], row['rest_pct']) == (10, 0, 12, 12)
    assert not radio_link.follows(row)


@pytest.mark.parametrize('slips,gap,background', [
    ([10, 20, 30, 40], 20, 2),       # too few events
    (range(5, 55, 5), 20, 0),        # gaps before each slip, but under 5% missing overall
    (range(5, 55, 5), 3, 2),         # barely more missing than usual
])
def test_weak_evidence_does_not_fire(slips, gap, background):
    row, = radio_link.measure(*session(slips, gap=gap, background=background))
    assert not radio_link.follows(row)


def test_most_events_must_follow_a_gap():
    info, received, missing, states = session(range(5, 55, 5), background=2)
    for t in (12, 17, 22, 27, 32, 37, 42, 47):  # eight more slips with no gap before them
        states += [[100 + t, TRACKER, 'coasting'], [100 + t + .3, TRACKER, 'tracking']]
    states.sort(key=lambda row: row[0])
    row, = radio_link.measure(info, received, missing, states)
    assert (row['events'], row['events_after_gap']) == (18, 10)
    assert row['before_pct'] - row['rest_pct'] > radio_link.MIN_DIFFERENCE_PP
    assert not radio_link.follows(row)


@pytest.mark.parametrize('booked', [True, False])   # the receiver counts a gap when it ends, or not at all after 1 s
@pytest.mark.parametrize('lead', [.5, .75, .95, 1.25])  # seconds from the start of the silence to the slip
def test_a_slip_inside_a_total_silence_follows_a_gap(lead, booked):
    info, received, missing, states = session([], background=0)
    for t in range(5, 55, 5):
        b = t * 10
        received[b - 3:b + 8] = 0
        missing[b + 8] = 11 * RATE if booked else 0
        states += [[100 + t + lead - .3, TRACKER, 'coasting'], [100 + t + 2, TRACKER, 'tracking']]
    states.sort(key=lambda row: row[0])
    row, = radio_link.measure(info, received, missing, states)
    assert (row['events'], row['events_after_gap']) == (10, 10) and row['before_pct'] - row['rest_pct'] > 30
    assert radio_link.follows(row) and row['missing_pct'] > radio_link.MIN_MISSING_PCT
    received[:] = RATE  # the same slips with every sample there
    missing[:] = 0
    row, = radio_link.measure(info, received, missing, states)
    assert (row['events_after_gap'], row['before_pct'], row['missing_pct']) == (0, 0, 0)


def test_booked_samples_are_moved_and_never_counted_twice():
    info, received, missing, states = session([30], gap=0, background=0)
    received[200:210] = 0
    missing[210] = 240
    row, = radio_link.measure(info, received, missing, states)
    assert row['missing_pct'] == pytest.approx(100 * 240 / (590 * RATE + 240), abs=.01)
    assert (row['events'], row['events_after_gap'], row['before_pct']) == (1, 0, 0)


def test_slips_after_the_last_recorded_bin_are_left_out():
    info, received, missing, states = session(range(5, 55, 5), background=2)
    row, = radio_link.measure(info, received[:200], missing[:200], states)
    assert (row['events'], row['events_after_gap']) == (3, 3)
    row, = radio_link.measure(info, received[:0], missing[:0], states)
    assert (row['events'], row['before_pct'], row['missing_pct']) == (0, None, None)


def test_a_device_switched_off_once_does_not_fire():
    info, received, missing, states = session([], background=0)
    received[200:] = 0
    states += [[120.1, TRACKER, 'coasting'], [120.6, TRACKER, 'lost'], [125., TRACKER, 'disconnected']]
    row, = radio_link.measure(info, received, missing, states)
    assert row['events'] == 1 and row['missing_pct'] < 1 and not radio_link.follows(row)


def test_a_loss_inside_a_silence_shows_the_gap_before_it():
    info, received, missing, _ = session([], background=0)
    received[300:310] = 0
    missing[310] = 250
    loss = dict(device=TRACKER, start_s=30.6, end_s=30.9, duration_s=.3)
    radio_link.loss_motion(info, received, missing, 100., [loss])
    assert loss['motion_before_pct'] == 100 and (loss['motion_received'], loss['motion_expected']) == (0, 50)


def test_only_measured_wireless_devices_that_tracked_are_listed():
    kinds = {HEAD: meta('wired', 0x2000), HAND: dict(meta(), gap_check={})}
    info, received, missing, states = session([10], devices=(TRACKER, HAND, HEAD, STEADY), kinds=kinds)
    states = [row for row in states if row[1] != STEADY]
    assert [row['device'] for row in radio_link.measure(info, received, missing, states)] == [TRACKER]
    # Time before the device first tracked is left out, and a lost state after coasting is the same slip.
    states = [[130., TRACKER, 'tracking'], [140., TRACKER, 'coasting'], [140.2, TRACKER, 'lost'],
              [141., TRACKER, 'tracking']]
    missing[:300] += 20
    row, = radio_link.measure(dict(info, devices=[TRACKER], metadata=[meta()]), received[:, :1], missing[:, :1], states)
    assert (row['events'], row['rest_pct']) == (1, 0)


@pytest.mark.parametrize('row', [None, [], {}, dict(events=10), dict(events='10', events_after_gap=10, before_pct=50,
                                                                    rest_pct=5, missing_pct=10),
                                 dict(events=10, events_after_gap=11, before_pct=50, rest_pct=5, missing_pct=10),
                                 dict(events=10, events_after_gap=10, before_pct=float('nan'), rest_pct=5, missing_pct=10),
                                 dict(events=10, events_after_gap=10, before_pct=150, rest_pct=5, missing_pct=10),
                                 dict(events=True, events_after_gap=True, before_pct=50, rest_pct=5, missing_pct=10)])
def test_odd_saved_rows_never_fire(row):
    assert not radio_link.follows(row)
    assert radio_link.fired(dict(radio_link=[row])) == []
    assert radio_link.fired(dict(radio_link=row)) == []


def write_cache(path, info, received, missing, states):
    np.savez(path, info=json.dumps(info), states=json.dumps(states), elapsed=60., received=received, missing=missing,
             seen=np.zeros((BINS, len(info['devices']), 1), np.uint16))


def test_driver_log_saves_the_link_test_and_the_motion_around_each_loss(tmp_path):
    info, received, missing, states = session(range(5, 55, 5), background=2, devices=(TRACKER, STEADY))
    # The tracker goes silent for a second. The other device loses its light while its motion samples keep coming.
    received[330:340, 0] = 0
    states += [[132.95, TRACKER, 'lost'], [134.05, TRACKER, 'tracking'],
               [143.02, STEADY, 'lost'], [144.02, STEADY, 'tracking']]
    states.sort(key=lambda row: row[0])
    write_cache(tmp_path / 'cache.npz', info, received, missing, states)
    events = tmp_path / 'stdout.jsonl'
    events.write_text('')
    driver_log.run(tmp_path / 'cache.npz', tmp_path, 'synthetic', stdout=events)
    section = json.loads((tmp_path / 'driver_log.json').read_bytes())['replay']
    assert radio_link.fired(section) == [TRACKER, STEADY]
    silent, dark = section['losses']
    assert (silent['device'], silent['motion_received'], silent['motion_expected']) == (TRACKER, 0, 250)
    assert radio_link.starved(silent)
    assert 'Only 0 of about 250 motion samples arrived' in radio_link.loss_note(silent)
    assert (dark['device'], dark['motion_received'], dark['motion_expected']) == (STEADY, 9 * 23, 225)
    assert dark['motion_before_pct'] == 8
    assert not radio_link.starved(dark) and radio_link.loss_note(dark) == ''
    page = (tmp_path / 'driver_log.html').read_text(encoding='utf-8')
    assert 'Missing motion samples before a device left tracking' in page and 'id="replay-radio-0"' in page
    shared = anonymize.apply(None, {TRACKER: 'Tracker 1', STEADY: 'Tracker 2'}, data=dict(replay=section))
    assert [row['device'] for row in shared['replay']['radio_link']] == ['Tracker 1', 'Tracker 2']
    assert 'ABCDEF' not in json.dumps(shared)


def test_a_gap_just_before_a_short_loss_is_noted():
    loss = dict(device=TRACKER, start_s=5., end_s=5.06, duration_s=.06, motion_before_pct=51.4)
    assert radio_link.loss_note(loss) == ' 51% of motion samples were missing in the half second before it.'
    assert radio_link.loss_note(dict(loss, motion_before_pct=8.)) == ''
    assert radio_link.loss_note(dict(loss, motion_before_pct=None)) == ''
    assert not radio_link.starved(dict(loss, motion_received=3, motion_expected=10))  # too short to judge


def test_reports_without_the_link_test_still_render(tmp_path):
    cache = tmp_path / 'cache.npz'
    np.savez(cache, states=json.dumps([[100., TRACKER, 'tracking']]), info=json.dumps(dict(capture_start=100.)),
             elapsed=30.)
    events = tmp_path / 'stdout.jsonl'
    events.write_text('')
    driver_log.run(cache, tmp_path, 'synthetic', stdout=events)
    section = json.loads((tmp_path / 'driver_log.json').read_bytes())['replay']
    assert 'radio_link' not in section and radio_link.rows(section) == {}
    assert 'left tracking' not in (tmp_path / 'driver_log.html').read_text(encoding='utf-8')


# Headline, advice and findings


def report(*, gap=20, background=2, lost=((33, 1.1),), devices=(TRACKER,), slips=range(5, 55, 5)):
    """The replay section of a report whose devices slip every five seconds, plus the given losses of the first."""
    info, received, missing, states = session(slips, gap=gap, background=background, devices=devices)
    for start, length in lost:
        b = int(start * 10)
        received[b:b + int(length * 10), 0] = 0 if gap else RATE - background
        states += [[100 + start - .05, devices[0], 'lost'], [100 + start - .05 + length, devices[0], 'tracking']]
    states.sort(key=lambda row: row[0])
    section = dict(driver_log.breakdown([], states, span=61), recording_offset_s=0.)
    for loss in section['losses']:
        loss['recording_s'] = loss['start_s']
    section['radio_link'] = radio_link.measure(info, received, missing, states)
    radio_link.loss_motion(info, received, missing, 100., section['losses'])
    return section


def summary(section, **keys):
    from walkthrough import findings

    body = dict(devices={})
    driver = dict(replay=section, current=None, previous=None, origin_one_keyframe=[]) | keys
    rows = findings.summarize(body, dict(devices={}), dict(bases={}), dict(pairs=[]), driver, plain=True)
    return [row for row, _, _ in rows]


def test_headline_and_advice_point_to_the_radio_when_the_test_fires():
    from walkthrough import verdicts as v

    result = v.tracking(report())
    assert result.radio and result.rating == v.PROBLEM
    assert result.headline == f'{TRACKER} lost tracking for 1.1 seconds. Missing radio data comes first.'
    assert result.meaning == (
        'In the half second before this device started coasting or lost tracking (11 times), 44% of its motion '
        'samples were missing. In the rest of the recording, 8% were missing. '
        'This points to the wireless link between the device and its receiver. '
        'Your body in between and a long distance both weaken that link.')
    assert result.attempt == radio_link.ADVICE
    assert "If it uses the headset's own radio, switch off Bluetooth and Wi-Fi devices you do not need." in result.attempt
    for text in (result.headline, result.meaning, result.attempt):
        assert 'which way you face' not in text and 'where the tracker sits' not in text
        assert 'facing' not in text and 'placement' not in text and 'broken' not in text and 'faulty' not in text
    several = v.tracking(report(lost=((33, .3), (43, .2))))
    assert several.headline == '2 tracking interruptions in replay. Missing radio data comes first.'
    assert several.meaning.startswith(f'Affected devices include {TRACKER}. In the half second before {TRACKER} started')


@pytest.mark.parametrize('before,received,expected,said', [
    (0., 350, 350, False),    # every sample arrived: blocked light, whatever the other slips show
    (8., 180, 350, False),
    (8., 170, 350, True),     # fewer than half arrived
    (20., 350, 350, True),    # a gap just before it
    (0., 25, 25, True),       # too short to judge
    (None, 350, 350, True), (0., None, None, True),  # not measured
])
def test_the_headline_never_blames_the_radio_for_a_loss_whose_samples_arrived(before, received, expected, said):
    from walkthrough import verdicts as v

    counts = dict(motion_before_pct=before, motion_received=received, motion_expected=expected)
    section = report(lost=((33, 1.5),))
    section['losses'][0].update(counts)
    result = v.tracking(section)
    assert result.headline == (f'{TRACKER} lost tracking for 1.5 seconds.'
                               + (' Missing radio data comes first.' if said else ''))
    # The pattern across the recording still holds, and so does its advice.
    assert result.radio and result.attempt == radio_link.ADVICE and '(11 times)' in result.meaning
    for i in (0, 1):  # the headline counts both, so either one can contradict it
        section = report(lost=((33, 1.5), (43, .2)))
        section['losses'][i].update(counts)
        assert ('Missing radio data comes first.' in v.tracking(section).headline) == said


def test_one_loss_in_radio_silence_gets_the_same_advice_everywhere():
    from walkthrough import findings, verdicts as v

    section = report(slips=(), background=0, lost=((33, 3.),))
    assert radio_link.fired(section) == [] and section['losses'][0]['motion_received'] == 0
    result, row = v.tracking(section), summary(section)[0]
    assert result.radio and result.attempt == row.test == radio_link.ADVICE
    assert result.headline == f'{TRACKER} lost tracking for 3 seconds.'
    note = radio_link.loss_note(section['losses'][0])
    assert note.startswith(' Only 0 of about ') and row.observation.endswith(note)
    assert result.meaning == 'The replay cannot tell what caused the interruption or what you saw in VR.' + note
    page = findings._intro(result, None, dict(devices={TRACKER: dict(guess='waist')}), None, 'loss_map.html#wireless-0')
    assert 'Check wireless details' in page and 'Check tracker placement' not in page
    # With more than one, the text says which one it is about.
    result = v.tracking(report(slips=(), background=0, lost=((33, 3.), (43, .3))))
    assert result.facts[0] == ('Time in recording', '0:32.95')
    assert ' At 0:32.95, only 0 of about ' in result.meaning and result.attempt == radio_link.ADVICE
    # Too short to judge: the texts stay.
    result = v.tracking(report(slips=(), background=0, lost=((33, .2),)))
    assert not result.radio and result.attempt.startswith('Repeat the move facing another way')
    assert result.meaning.endswith('or what you saw in VR.')


def test_todays_texts_stay_when_light_was_blocked():
    from walkthrough import verdicts as v

    section = report(gap=0, background=3)
    result = v.tracking(section)
    assert not result.radio
    assert result.headline == f'{TRACKER} lost tracking for 1.1 seconds.'
    assert result.meaning == 'The replay cannot tell what caused the interruption or what you saw in VR.'
    assert result.attempt == 'Repeat the move facing another way, then face the original direction and try again.'
    assert v.tracking({k: value for k, value in section.items() if k != 'radio_link'}) == result  # older reports
    lead = summary(section)[0]
    assert lead.observation == 'Tracking stopped and returned after 1.1 seconds. Too little data to count light in this interval.'
    assert lead.test.startswith('Repeat the same motion facing another way')
    assert not [row for row in summary(section) if row.source == radio_link.SOURCE]


def test_findings_name_the_radio_for_a_loss_and_for_the_recording():
    lead, pattern = summary(report())[:2]
    assert lead.device == TRACKER and lead.test == radio_link.ADVICE
    assert lead.observation == ('Tracking stopped and returned after 1.1 seconds. Too little data to count light in '
                                'this interval. Only 0 of about 250 motion samples arrived in this interval. Radio data '
                                'was missing too, or the device was switched off. Blocked light alone does not explain it.')
    assert (pattern.source, pattern.device, pattern.state) == (radio_link.SOURCE, TRACKER, 'Worth checking')
    assert pattern.observation.startswith('In the half second before it started coasting or lost tracking (11 times), 44%')
    assert pattern.observation.endswith(radio_link.POINTS_TO)
    assert pattern.target == 'driver_log.html#replay-radio-0' and pattern.test == radio_link.ADVICE


def test_slips_without_a_loss_get_a_finding_and_leave_the_headline_alone():
    from walkthrough import verdicts as v

    section = report(lost=(), devices=(TRACKER, STEADY))
    assert v.tracking(section).headline == 'No tracking interruptions were detected.'
    assert not v.tracking(section).radio
    pattern, = (row for row in summary(section) if row.source == radio_link.SOURCE)
    assert f'The same holds for {STEADY}.' in pattern.observation


def test_a_live_log_loss_of_a_device_that_fired_gets_radio_advice():
    section = report()
    live = driver_log.breakdown([(t, None, f'{name}: tracking -> {state}') for t, name, state in
                                 [(1., TRACKER, 'tracking'), (5., TRACKER, 'lost'), (7., TRACKER, 'tracking'),
                                  (1., STEADY, 'tracking'), (9., STEADY, 'lost'), (9.5, STEADY, 'tracking')]])
    row = summary(section, current=live)[1]
    assert (row.source, row.device, row.test) == ('Live log +0:05.00', TRACKER, radio_link.ADVICE)
    assert row.observation == 'Tracking stopped and returned after 2 seconds. This may be outside the recorded minutes.'
    live['losses'] = live['losses'][1:]
    other = next(row for row in summary(section, current=live) if row.source.startswith('Live log'))
    assert other.device == STEADY and other.test.startswith('Repeat the same motion facing another way')


def test_index_links_to_wireless_details_instead_of_placement():
    from walkthrough import findings, verdicts as v

    body = dict(devices={STEADY: dict(guess='waist'), TRACKER: dict(guess='right foot')})
    result = v.tracking(report(), body)
    page = findings._intro(result, None, body, None, 'loss_map.html#wireless-1')
    assert '<a href="loss_map.html#wireless-1">Check wireless details</a>' in page
    assert 'Check tracker placement' not in page
    calm = v.tracking(report(gap=0, background=3), body)
    page = findings._intro(calm, None, body, None, 'loss_map.html#wireless-1')
    assert '<a href="body_roles.html#role-1">Check tracker placement</a>' in page and 'wireless' not in page


def test_app_overview_leads_to_wireless_when_the_test_fires(tmp_path):
    pytest.importorskip('imgui_bundle')
    from dataclasses import replace

    from test_app_safety import frames, press
    from walkthrough.app.demo import make_result
    from walkthrough.app.main import App

    app = App(tmp_path, tmp_path)
    with frames(app) as render:
        app.load(make_result(tmp_path / 'example'))
        card = app.data.cards['Tracking']
        assert not card.radio and card.device in app.data.wireless_names
        app.tab = 'Overview'
        press(render, 'Check tracker placement')
        app.tab = 'Home'
        press(render, 'Check placement')
        app.data.cards['Tracking'] = replace(card, radio=True)
        for page in ('Home', 'Overview'):
            app.tab, app.radio_device = page, None
            press(render, 'Check wireless')
            assert app.tab == 'Wireless loss' and app.radio_device == app.data.wireless_names.index(card.device), page
        assert app.tab == 'Wireless loss' and app.data.wireless_names[app.radio_device] == card.device
        assert not app.draw_failures


@pytest.mark.parametrize('radio', [True, False])
def test_app_overview_offers_the_test_that_fits_the_advice(tmp_path, monkeypatch, radio):
    """Facing another way cannot test the radio link, so that step does not stand under radio advice."""
    pytest.importorskip('imgui_bundle')
    from dataclasses import replace

    from test_app_safety import frames
    from walkthrough import verdicts as v
    from walkthrough.app import tips
    from walkthrough.app.demo import make_result
    from walkthrough.app.main import App

    app, shown = App(tmp_path, tmp_path), []
    text, header = tips.text, tips.header
    monkeypatch.setattr(tips, 'text', lambda label: (shown.append(label), text(label)))
    monkeypatch.setattr(tips, 'header', lambda label: (header(label), label == 'Try this test')[1])
    app.load(make_result(tmp_path / 'example'))
    if radio:
        app.data.cards['Tracking'] = replace(app.data.cards['Tracking'], radio=True, attempt=radio_link.ADVICE)
    app.tab = 'Overview'
    with frames(app) as render:
        render()
    assert not app.draw_failures
    assert app.data.cards['Tracking'].attempt in shown
    offered = {name for name, steps in v.TESTS.items() if f'2. {steps[1]}' in shown}
    assert offered == {'Wireless' if radio else 'Tracking'}


# Receivers

DONGLE_A, DONGLE_B, BUILT_IN = 'AB12CD34EF', 'AB12CD34F0', 'AB12CD3501-RYB'
LOG = '''2026-01-02 10:00:00.000 [INFO] receiver AB12CD34EF: keepalive sent
2026-01-02 10:00:01.000 [INFO] {hand}: connected to receiver {built_in}
2026-01-02 10:00:02.000 [INFO] {tracker}: connected to receiver ZZ00000000
2026-01-02 10:05:02.000 [INFO] {tracker}: connected to receiver {a}
'''
INFO = '''openhouse 1.0.5

devices:
  {tracker} tracker Sensor: connected, tracking

receivers:
  {a} watchman: nothing connected, 17.7 kB/s, 301 frames/s
  {b} watchman: {steady}, 22.1 kB/s, 375 frames/s
  ZZ00000001 watchman: {tracker}, 5.0 kB/s, 85 frames/s
'''


def receiver_files(tmp_path):
    names = dict(tracker=TRACKER, steady=STEADY, hand=HAND, a=DONGLE_A, b=DONGLE_B, built_in=BUILT_IN)
    log, info = tmp_path / 'openhouse.txt', tmp_path / 'info.txt'
    log.write_text(LOG.format(**names), encoding='utf-8')
    info.write_text(INFO.format(**names), encoding='utf-8')
    return log, info


def test_stock_receivers_come_from_the_live_log_then_the_report_list(tmp_path):
    log, info = receiver_files(tmp_path)
    found = radio_link.stock_receivers(log, info)
    # The newest connection wins, and the log beats a list that shows the tracker's receiver as empty.
    assert found == {TRACKER: (DONGLE_A, 'live driver log'), HAND: (BUILT_IN, 'live driver log'),
                     STEADY: (DONGLE_B, "bug report's receiver list")}
    assert radio_link.stock_receivers(None, info)[TRACKER] == ('ZZ00000001', "bug report's receiver list")
    assert radio_link.stock_receivers() == {}


@pytest.mark.parametrize('endpoints,receiver,kind', [
    ([['stock receiver', 0x2102, 0]], BUILT_IN, 'headset radio'),
    ([['stock receiver', 0x2101, 0]], BUILT_IN, 'stock receiver'),   # the name alone is not enough
    ([['stock receiver', 0x2102, 0]], DONGLE_A, 'stock receiver'),   # nor is the USB id: other dongles share it
    ([['stock receiver', 0x2101, 0]], DONGLE_A, 'stock receiver'),
    ([['stock receiver', 0x2101, 0]], None, None),
    ([['stock receiver', 0x2101, 0]], f'{DONGLE_A} / {DONGLE_B}', None),
    ([['doorman', 0x0727, 2]], None, 'Doorman Dongle'),
    ([['doorman', 0x0727, 2], ['stock receiver', 0x2101, 0]], DONGLE_A, None),
    ([['wired', 0x2300, 0]], None, None), ([], None, None),
])
def test_receiver_kind(endpoints, receiver, kind):
    assert radio_link.receiver_kind(endpoints, receiver) == kind


def test_wireless_details_name_the_stock_receiver_and_a_shared_report_hides_it(tmp_path):
    from fixtures.make_synthetic import DEVICES, cache_arrays
    from walkthrough import loss_map

    log, info = receiver_files(tmp_path)
    device = DEVICES[1]
    log.write_text(f'2026-01-02 10:00:01.000 [INFO] {device}: connected to receiver {BUILT_IN}\n', encoding='utf-8')
    cache, arrays = cache_arrays(100, wireless=True)
    cache['metadata'][1]['endpoints'] = [['stock receiver', 0x2102, 0]]
    arrays['received'][:, 1] = 25
    assert loss_map.analyze(cache, arrays)['devices'][device]['receiver'] is None  # as before without the logs
    radio = loss_map.analyze(cache, arrays, stock=radio_link.stock_receivers(log, info))
    row = radio['devices'][device]
    assert (row['receiver'], row['receiver_source'], row['receiver_kind']) == (BUILT_IN, 'live driver log', 'headset radio')
    page = loss_map.render(radio)
    assert BUILT_IN in page and 'Receiver identity: live driver log.' in page
    shared = anonymize.apply(None, anonymize.receiver_labels(radio) | {device: 'Tracker 2', DEVICES[0]: 'Tracker 1'},
                             data=radio)
    assert shared['devices']['Tracker 2']['receiver'] == 'Receiver A'
    assert shared['devices']['Tracker 2']['receiver_kind'] == 'headset radio'
    assert 'AB12CD' not in json.dumps(shared) and 'AB12CD' not in loss_map.render(shared)
    # A later vrserver.txt names it too when there is no openhouse.txt.
    later = {device: dict(dongle=DONGLE_A, source='driver log: connected to receiver', time=None, others=[])}
    row = loss_map.analyze(cache, arrays, later=later)['devices'][device]
    assert (row['receiver'], row['receiver_source'], row['receiver_kind']) == (DONGLE_A, 'later driver log', 'stock receiver')


def radio_doc(**devices):
    return dict(devices={name: dict(receiver_kind=kind, missing_pct=share, motion_measured=True)
                         for name, (kind, share) in devices.items()})


def link_section(*devices):
    return dict(radio_link=[dict(device=name, events=20, events_after_gap=19, before_pct=55., rest_pct=15.,
                                 missing_pct=22.) for name in devices])


def test_group_line_when_the_receiver_type_separates_affected_from_fine():
    radio = radio_doc(**{TRACKER: ('stock receiver', 22.), STEADY: ('stock receiver', 23.),
                         HAND: ('headset radio', 1.3), HEAD: ('headset radio', 3.2)})
    section = link_section(TRACKER, STEADY)
    assert radio_link.group_note(radio, section) == (
        f'Every device on a separate dongle is affected ({TRACKER} and {STEADY}). '
        f"Every device on the headset's own radios is fine ({HAND} and {HEAD}).")
    radio['devices'][HAND]['receiver_kind'] = radio['devices'][HEAD]['receiver_kind'] = 'Doorman Dongle'
    assert radio_link.group_note(radio, section) == (
        f'Every affected device uses stock receivers ({TRACKER} and {STEADY}). '
        f'Every device on a Doorman Dongle is fine ({HAND} and {HEAD}).')
    from walkthrough import findings

    replay = dict(driver_log.breakdown([], [(100., TRACKER, 'tracking')]), recording_offset_s=0., **section)
    driver = dict(replay=replay, current=None, previous=None, origin_one_keyframe=[])
    rows = [row for row, _, _ in findings.summarize(dict(devices={}), radio, dict(bases={}), dict(pairs=[]), driver)]
    assert [row.source for row in rows[:2]] == ['Wireless, whole recording', 'Wireless, by receiver']
    line = rows[1]
    assert line.observation.startswith('Every affected device uses stock receivers')
    assert (line.target, line.device, line.test) == ('loss_map.html', '', radio_link.GROUP_ADVICE)


@pytest.mark.parametrize('change', [
    {STEADY: ('stock receiver', 2.)},    # a fine device on the affected type
    {HAND: ('stock receiver', 1.3)},     # the same
    {HAND: ('headset radio', 9.)},       # neither affected nor fine
    {HAND: (None, 1.3)},                 # receiver type unknown
    {HAND: None, HEAD: None},            # nothing to compare with
])
def test_no_group_line_without_a_clean_split(change):
    devices = {TRACKER: ('stock receiver', 22.), STEADY: ('stock receiver', 23.),
               HAND: ('headset radio', 1.3), HEAD: ('headset radio', 3.2)} | change
    radio = radio_doc(**{name: row for name, row in devices.items() if row})
    fired = [name for name, row in devices.items() if row and row[1] > 20]
    assert radio_link.group_note(radio, link_section(*fired)) is None
    assert radio_link.group_note(radio, link_section()) is None
    assert radio_link.group_note(None, link_section(TRACKER)) is None


# Motion samples over the whole live log


def stamp(seconds):
    return f'2026-01-02 {10 + seconds // 3600:02}:{seconds % 3600 // 60:02}:{seconds % 60:02}.000'


def diagnostics(device, end, span, samples):
    return (f'{stamp(end)} [INFO] {device}: {device}: light diagnostics ({span} s): 600 frames, 590 used, 0 too late '
            f'for the filter (up to 0 ms behind it), 10 not used otherwise, 0 tracking resets; light behind the IMU '
            f'median 56 ms, p95 62 ms, max 68 ms; {samples} IMU samples; processing 0.06 ms per pass, max 9.4 ms\n')


def live_log(path, rates, *, extra=''):
    """A log with one 60 s window a minute. rates: device -> samples a second for each ten minutes."""
    lines = [f'{stamp(0)} [INFO] openhouse 1.0.5: liblh session started\n']
    for device, steps in rates.items():
        lines.append(diagnostics(device, 30, 30, 1))  # the first window is never whole
        for step, rate in enumerate(steps):
            lines += [diagnostics(device, step * 600 + minute * 60 + 60, 60, rate * 60) for minute in range(10)]
    path.write_text(''.join(sorted(lines)) + extra, encoding='utf-8')
    return path


def test_driver_log_keeps_the_motion_samples_of_each_window(tmp_path):
    rows = driver_log.log_rows(live_log(tmp_path / 'openhouse.txt', {TRACKER: [250]}), False)
    windows = driver_log.breakdown(rows)['light_windows']
    assert [w['motion_samples'] for w in windows[:2]] == [1, 15000] and len(windows) == 11
    old = '2026-01-02 10:00:10.000 [INFO] LHR-ABCDEF01: light diagnostics (10 s): 5 frames, 4 used, 1 not used otherwise'
    assert driver_log.breakdown([(10., None, old)])['light_windows'][0]['motion_samples'] is None


def test_motion_rate_over_the_whole_live_log(tmp_path):
    cut = (diagnostics(HAND, 1320, 60, 3000) + f'{stamp(1260)} [INFO] {HAND}: {HAND} disconnected\n'
           + f'{stamp(1265)} [INFO] {HAND}: connected to receiver {DONGLE_A}\n')
    log = live_log(tmp_path / 'openhouse.txt', {TRACKER: [240, 238, 150], STEADY: [249, 250, 250], HAND: [250, 250]},
                   extra=cut)
    found = radio_link.log_motion(log)
    assert found[TRACKER] == dict(seconds=1800, rate=209.3, low_rate=150., low_start_s=1200, high_rate=240.,
                                  high_start_s=0)
    assert (found[STEADY]['low_rate'], found[STEADY]['high_rate']) == (249., 250.)
    # The window with the reconnect in it would read 50 a second. It is left out.
    assert found[HAND] == dict(seconds=1200, rate=250., low_rate=250., low_start_s=0, high_rate=250., high_start_s=0)
    short = live_log(tmp_path / 'short.txt', {})
    short.write_text(short.read_text(encoding='utf-8') + diagnostics(TRACKER, 30, 30, 7000)
                     + diagnostics(TRACKER, 60, 30, 7500), encoding='utf-8')
    assert radio_link.log_motion(short) == {}


def log_radio(tmp_path, now, before=None):
    info = dict(devices=[TRACKER, STEADY], metadata=[meta(), meta()])
    data = dict(devices={TRACKER: dict(receiver=DONGLE_A), STEADY: dict(receiver=None)})
    paths = [live_log(tmp_path / f'{name}.txt', rates) if rates else None
             for name, rates in (('openhouse', now), ('previous', before))]
    if before:  # the session before comes from SteamVR's own log, which wraps each driver line
        text = paths[1].read_text(encoding='utf-8')
        paths[1].write_text(text.replace('2026-01-02 ', 'Fri Jan 02 2026 ')
                            .replace(' [INFO] ', ' [Info] - lighthouse: [INFO] '), encoding='utf-8')
    radio_link.add_log_motion(data, info, *paths)
    return data


def test_wireless_details_get_a_live_log_row_and_one_sentence_when_the_rate_changed(tmp_path):
    radio = log_radio(tmp_path, {TRACKER: [240, 238, 150], STEADY: [249, 250, 250]})
    assert radio['devices'][TRACKER]['motion_rate_hz'] == 250
    assert radio['devices'][TRACKER]['log_motion'] == dict(current=radio_link.log_motion(tmp_path / 'openhouse.txt')[TRACKER])
    page = radio_link.log_table(radio)
    assert 'Motion samples over the whole live log' in page
    for cell in (TRACKER, DONGLE_A, '250', '209', '84', '150 from +20:00', '240 from +0:00'):
        assert f'<td>{cell}</td>' in page, cell
    assert radio_link.log_note(radio) == (TRACKER, (
        f'{TRACKER} delivered 240 motion samples a second in its best ten minutes of the live log (from +0:00) '
        'and 150 in its worst (from +20:00).'))
    from walkthrough import findings

    driver = dict(replay=None, current=None, previous=None, origin_one_keyframe=[])
    rows = [row for row, _, _ in findings.summarize(dict(devices={}), radio, dict(bases={}), dict(pairs=[]), driver)]
    line, = (row for row in rows if row.source == 'Live log, whole session')
    assert (line.device, line.target, line.test) == (TRACKER, 'loss_map.html', radio_link.LOG_ADVICE)


def test_a_steady_live_log_gets_the_row_and_no_sentence(tmp_path):
    radio = log_radio(tmp_path, {TRACKER: [240, 238, 215], STEADY: [249, 250, 250]})
    assert '<td>215 from +20:00</td>' in radio_link.log_table(radio)
    assert radio_link.log_note(radio) is None
    assert radio_link.log_note(dict(devices={TRACKER: dict(log_motion=None), STEADY: {}})) is None
    assert radio_link.log_table(dict(devices={TRACKER: dict(log_motion=None), STEADY: {}})) == ''
    assert radio_link.log_note(None) is None


def test_a_session_much_worse_than_the_previous_one_gets_the_sentence(tmp_path):
    radio = log_radio(tmp_path, {TRACKER: [190, 195, 185], STEADY: [249, 250, 250]},
                      {TRACKER: [238, 236], STEADY: [250, 250]})
    assert '<td>237</td>' in radio_link.log_table(radio)
    assert radio_link.log_note(radio) == (TRACKER, (
        f'{TRACKER} delivered 237 motion samples a second in the previous session and 190 in this one.'))


# Mixed causes and single gaps


def test_the_headline_claims_the_radio_only_when_every_interrupted_device_shows_it():
    from walkthrough import verdicts as v

    info, received, missing, states = session(range(5, 55, 5), background=2, devices=(TRACKER, STEADY))
    states += [[132.95, TRACKER, 'lost'], [134.05, TRACKER, 'tracking'], [142.95, STEADY, 'lost'], [143.25, STEADY, 'tracking']]
    states.sort(key=lambda row: row[0])
    section = dict(driver_log.breakdown([], states, span=61), recording_offset_s=0.)
    for loss in section['losses']:
        loss['recording_s'] = loss['start_s']
    section['radio_link'] = radio_link.measure(info, received, missing, states)
    both = v.tracking(section)
    assert both.headline == '2 tracking interruptions in replay. Missing radio data comes first.'
    assert f'The same holds for {STEADY}.' in both.meaning and 'did not show' not in both.meaning
    section['radio_link'][1]['events_after_gap'] = 0  # the second device's slips did not follow gaps
    mixed = v.tracking(section)
    assert mixed.headline == '2 tracking interruptions in replay.'
    assert mixed.radio and mixed.device == TRACKER and mixed.attempt == radio_link.ADVICE
    slips = next(row for row in section['radio_link'] if row['device'] == STEADY)
    assert mixed.meaning.endswith(f'{radio_link.POINTS_TO} {radio_link.measured(slips)}')


@pytest.mark.parametrize('events,after_gap,text', [
    (37, 36, 'left tracking 37 times, 36 of them right after missing radio data.'),
    (4, 0, 'left tracking 4 times, never right after missing radio data.'),
    (1, 1, 'left tracking once, right after missing radio data.'),
    (1, 0, 'left tracking once, not right after missing radio data.'),
])
def test_a_device_below_the_rule_gets_its_own_counts(events, after_gap, text):
    from walkthrough import verdicts as v

    section = report(lost=((33, .3),), devices=(TRACKER, STEADY))
    row = dict(device=STEADY, events=events, events_after_gap=after_gap, before_pct=36.8, rest_pct=2.7, missing_pct=3.66)
    section['radio_link'] = [radio_link.rows(section)[TRACKER], row]
    changes = [(e['t'], e['device'], e['kind']) for e in section['timeline']]
    changes += [(45.5, STEADY, 'lost'), (45.7, STEADY, 'tracking')]
    whole = dict(driver_log.breakdown([], sorted(changes)), recording_offset_s=0., radio_link=section['radio_link'])
    result = v.tracking(whole)
    assert not radio_link.follows(row) and result.device == TRACKER and result.radio
    assert result.meaning.endswith(f'{radio_link.POINTS_TO} {STEADY} {text}')
    # Without a usable measurement nothing is said about it.
    for saved in (section['radio_link'][:1], [section['radio_link'][0], dict(row, events_after_gap=None)]):
        assert v.tracking(dict(whole, radio_link=saved)).meaning.endswith(radio_link.POINTS_TO)


def test_one_gap_before_a_loss_is_said_and_keeps_the_usual_advice():
    section = report(gap=0, background=3)
    section['losses'][0]['motion_before_pct'] = 51.
    lead = summary(section)[0]
    assert lead.observation.endswith('51% of motion samples were missing in the half second before it.')
    assert lead.test.startswith('Repeat the same motion facing another way')


# The whole tool on a bug-report zip

from test_cli import run_cli  # noqa: E402,F401  (fixture)


def test_a_shared_report_from_a_zip_hides_the_stock_receiver(run_cli, tmp_path):
    import zipfile

    from fixtures.make_synthetic import DEVICES, replay_inputs

    raw, tool = replay_inputs(tmp_path / 'zipped')
    archive = raw.with_name('report.zip')
    hand = DEVICES[1]
    with zipfile.ZipFile(archive, 'x') as bundle:
        bundle.write(raw, f'recording/{raw.name}')
        bundle.write(raw.with_name('roommap.json'), 'config/roommap.json')
        bundle.writestr('info.txt', f'recording: {raw.name}\n\nreceivers:\n'
                                    f'  {DONGLE_B} watchman: {hand}, 22.1 kB/s, 375 frames/s\n')
        bundle.writestr('logs/openhouse.txt', f'2026-01-02 10:00:01.000 [INFO] {hand}: connected to receiver {DONGLE_A}\n')
    run, _, _ = run_cli
    private = tmp_path / 'private'
    assert run(private, source=archive, tool=tool) == 0
    row = json.loads((private / 'loss_map.json').read_bytes())['devices'][hand]
    assert (row['receiver'], row['receiver_source'], row['receiver_kind']) == (DONGLE_A, 'live driver log', 'stock receiver')
    assert DONGLE_A in (private / 'loss_map.html').read_text(encoding='utf-8')
    shared = tmp_path / 'shared'
    assert run(shared, '--anonymize', source=archive, tool=tool) == 0
    row = json.loads((shared / 'loss_map.json').read_bytes())['devices']['Tracker 2']
    assert (row['receiver'], row['receiver_kind']) == ('Receiver A', 'stock receiver')
    for path in shared.iterdir():
        assert 'AB12CD' not in path.read_text(encoding='utf-8'), path.name
