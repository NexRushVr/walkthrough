"""Battery per tracker: what the recording holds, what is said about it, and when nothing is said."""

import json
import struct

import numpy as np
import pytest

from fixtures.make_synthetic import replay_inputs
from walkthrough import anonymize, battery, cli, extract, recording, replay, saved, verdicts

MODEL = 'VIVE Tracker 3.0 MV'
FEET = 'LHR-ABCDEF01', 'LHR-ABCDEF02'
HOUR = 3600


def report(percent, charging=False, millivolts=3900):
    """The wired battery report: type 0x0400, its length, the voltage at byte 12 and the charge at byte 14."""
    data = bytearray(64)
    data[:4] = 1, 0, 4, 11
    struct.pack_into('<HB', data, 12, millivolts, percent | charging << 7)
    return bytes(data)


def endpoint(ep, serial, kind, config=None):
    config = json.dumps(config or dict(device_class='generic_tracker', model_number=MODEL)).encode()
    return (struct.pack('<BHHHBBI', 1, ep, recording.DOORMAN_VID, recording.DOORMAN_PID, 0, kind, len(serial))
            + serial.encode() + struct.pack('<bbI', 1, 3, len(config)) + config)


def packet(host, ep, data):
    return struct.pack('<BdHBH', 2, host, ep, 1, len(data)) + data


def capture(path, rows, start=100., others=()):
    """rows: [(second, device index, percent, charging)]"""
    parts = [b'LHRAW001']
    for i, serial in enumerate(FEET):
        parts += [endpoint(2 * i + 1, serial, recording.KIND_IMU), endpoint(2 * i + 2, serial, recording.KIND_BUTTONS)]
    parts.append(packet(start, 1, b'\x20' + bytes(51)))
    parts += [packet(start + t, 2 * i + 2, report(percent, charging)) for t, i, percent, charging in rows]
    parts += [packet(start + t, 2, data) for t, data in others]
    path.write_bytes(b''.join(parts))
    return path


class Heard(recording.Sink):
    def __init__(self):
        self.battery, self.skipped = [], []

    def on_battery(self, serial, ep, host, raw, millivolts=None):
        self.battery.append((serial, host, raw, millivolts))

    def on_skipped(self, what, ep, host):
        self.skipped.append(what)


def test_the_wired_battery_report_is_decoded_and_the_other_buttons_reports_are_not(tmp_path):
    buttons = bytes([1, 0, 1, 60]) + bytes(60)
    other = bytearray(report(36))
    other[2] = 8  # a headset sends type 0x0800 too, and its byte 14 would read as a charge
    path = capture(tmp_path / 'a.lhraw', [(5, 0, 73, True), (6, 1, 100, False)],
                   others=[(7, buttons), (7.5, bytes(other)), (8, report(50)[:14])])
    heard = Heard()
    assert recording.decode_file(path, heard) == (100., None)
    assert heard.battery == [(FEET[0], 105., 0x80 | 73, 3900), (FEET[1], 106., 100, 3900)]
    assert heard.skipped == ['wired buttons report (not decoded)'] * 3  # the last one ends before its charge


def test_the_battery_byte_of_a_radio_packet_still_arrives_without_a_voltage():
    heard = Heard()
    parser = recording._WirelessParser(recording.DeviceState(FEET[0]), heard, FEET[0], 1)
    # A legacy status header with only its battery flag: time byte, 0xe1, the charge.
    parser.decode_packet(bytes([0, 3, 0, 0xe1, 0x80 | 88]) + bytes(24), 0, 5., 0)
    assert heard.battery == [(FEET[0], 5., 0x80 | 88, None)]


def test_reports_are_kept_as_runs():
    log = battery.Log()
    for t, raw in [(0, 80), (10, 80), (20, 79), (30, 0x80 | 79), (40, 0x80 | 79), (300, 0x80 | 79), (310, 0), (320, 101)]:
        log.add('A', t, raw)
    # A silence of over a minute starts a new run. No charge known (0) and an impossible one are left out.
    assert log.devices == {'A': [[0, 10, 80, 0], [20, 20, 79, 0], [30, 40, 79, 1], [300, 300, 79, 1]]}


def test_reading_the_battery_alone_equals_the_full_decode(tmp_path):
    path = capture(tmp_path / 'a.lhraw', [(t, i, 90 - t // 50, t > 60) for t in range(5, 100, 10) for i in (0, 1)])
    sink, start = extract.decode(path)
    alone = battery.read(path, start)
    assert alone.devices == sink.battery.devices and set(alone.devices) == set(FEET)


def runs(points, every=10):
    """Runs from [(from second, to second, percent at the start, percent at the end, charging)]."""
    log = battery.Log()
    for start, end, first, last, charging in points:
        for t in np.arange(start, end, every):
            level = first + (last - first) * (t - start) / (end - start)
            log.add('A', float(t), (int(np.ceil(level)) if last < first else int(level)) | charging << 7)
    return log.devices['A']


def block(devices, model=MODEL, **kwargs):
    return battery.summarize(devices, dict.fromkeys(devices, model), **kwargs)


def one(points, **kwargs):
    return block({'A': runs(points)}, **kwargs)['devices']['A']


def moving(seconds, speed, share=1):
    """Motion bins of a tenth of a second: samples, acceleration, turning speed squared. Turning in this share of the
    seconds, spread evenly."""
    bins = np.zeros((seconds * 10, 3))
    bins[:, 0], bins[:, 2] = 100, np.repeat(np.arange(seconds) * share % 1 < share, 10) * 100. * speed ** 2
    return bins


def movement(*parts):
    """Motion bins of a session from [(seconds, share of them that it moved)]."""
    return np.concatenate([moving(seconds, 60, share) if share else moving(seconds, 0) for seconds, share in parts])


def test_a_steady_drain_has_a_pace():
    row = one([(0, HOUR, 90, 75, 0)])
    assert (row['start_pct'], row['end_pct'], row['lowest_pct'], row['power']) == (90, 76, 76, [])
    assert row['pace_pct_h'] == pytest.approx(15, abs=.2)


@pytest.mark.parametrize('points', [
    [(0, 900, 90, 86, 0)],                                    # too short: too few steps
    [(0, 1200, 90, 85, 0), (1200, 3600, 85, 83, 0)],          # then it slowed down by far
    [(0, HOUR, 100, 100, 1)],                                 # charging
])
def test_no_pace_without_enough_even_steps(points):
    assert one(points)['pace_pct_h'] is None


def test_a_blinking_charging_bit_is_one_stretch_of_charging():
    """Some chargers switch many times a second near a full battery."""
    log = battery.Log()
    for i in range(6000):
        log.add('A', i / 5, 99 | (i // 2 % 2) << 7)
    row = block(log.devices)['devices']['A']
    assert len(row['power']) == 1 and battery.power_cell(row) == 'Charging'


def test_a_touch_of_the_plug_is_not_charging():
    row = one([(0, 600, 80, 80, 0), (600, 610, 80, 80, 1), (610, 1200, 80, 80, 0)])
    assert row['power'] == [] and battery.power_cell(row) == 'Not charging'


def body(devices, **rows):
    """A report's placement data with the battery block of these devices."""
    people = {name: dict(model=MODEL, hardware_class='tracker', guess='left foot', confirmed_role=None, evidence={})
              for name in devices}
    for name, change in rows.items():
        people[name].update(change)
    return dict(devices=people)


def told(devices, motion=None, length=None, **rows):
    data = body(devices, **rows)
    data['battery'] = json.loads(json.dumps(block(devices, motion=motion, length=length)))
    return data


STOPPED = [(0, 1200, 80, 95, 1), (1200, 4800, 95, 80, 0)]


def test_power_that_stops_on_a_worn_tracker_leads():
    data = told({'A': runs(STOPPED)}, dict(A=moving(4800, 60)), A=dict(confirmed_role='chest'))
    result, = battery.checks(data)
    assert (result.rating, result.headline, result.device) == (
        verdicts.CHECK, 'Your chest tracker stopped charging at 20:00.', 'A')
    assert result.meaning == ('It moved while it charged, so it was on a power pack or a cable you wore. After that it '
                              'ran on its own battery for 1 hour, from 95% to 81%.')
    assert "press the pack's button" in result.attempt
    assert battery.cells(data) == [['A', 'Confirmed chest', '80% to 81%', 'Charging until 20:00', '15%', 'At least 3 hours']]


@pytest.mark.parametrize('points, speed', [
    (STOPPED, 5),                                             # it lay still on a charger and was then unplugged
    (STOPPED, None),                                          # no motion was measured
    ([(0, 1200, 80, 95, 1), (1200, 1400, 95, 95, 0)], 60),    # the recording ends before that means anything
    ([(0, 280, 80, 80, 1), (280, 2640, 80, 70, 0)], 60),      # under five minutes: handling the plug moves it too
    ([(0, 1200, 80, 95, 1), (4800, 5040, 95, 94, 0)], 60),    # silent for an hour, then only four minutes were seen
    ([*STOPPED, (4800, 6000, 80, 95, 1)], 60),                # it charges again
])
def test_power_that_stops_is_not_always_worth_a_word(points, speed):
    data = told({'A': runs(points)}, speed and dict(A=moving(6000, speed)))
    assert battery.checks(data)[0].rating == verdicts.GOOD


@pytest.mark.parametrize('points, motion', [
    # Worn with a pack, then it lay still on a desk charger, was unplugged by hand and worn again.
    ([(0, 1800, 90, 90, 1), (1800, 2400, 90, 87, 0), (2400, 3600, 87, 97, 1), (3600, 7200, 97, 82, 0)],
     [(1800, .3), (600, 0), (1200, 0), (3600, .3)]),
    # The same with only three minutes between the pack and the charger.
    ([(0, 1800, 90, 90, 1), (1800, 1980, 90, 90, 0), (1980, 3600, 90, 97, 1), (3600, 7200, 97, 82, 0)],
     [(1980, .3), (1620, 0), (3600, .3)]),
    # Eighty seconds on the charger, long after the pack: too short to tell.
    ([(0, 1800, 90, 90, 1), (1800, 2400, 90, 87, 0), (2400, 2480, 87, 88, 1), (2480, 6080, 88, 73, 0)],
     [(2400, .3), (80, 0), (3600, .3)]),
    # On the charger when the recording began. Unplugging it moves it for some seconds.
    ([(0, 70, 90, 90, 1), (70, 3670, 90, 75, 0)], [(64, 0), (6, 1), (3600, .3)]),
    ([(0, 400, 90, 90, 1), (400, 4000, 90, 75, 0)], [(385, 0), (15, 1), (3600, .3)])])
def test_a_tracker_that_was_unplugged_from_a_charger_and_then_worn_is_not_mentioned(points, motion):
    data = told({'A': runs(points)}, dict(A=movement(*motion)))
    assert not battery.readings(data)['A']['worn_power'] and battery.checks(data)[0].rating == verdicts.GOOD


def test_power_that_ended_in_a_silence_has_no_time_and_only_seen_minutes_count():
    points = [(0, 1800, 90, 98, 1), (5400, 6000, 98, 96, 0)]
    data = told({'A': runs(points)}, dict(A=moving(6000, 60)), A=dict(confirmed_role='chest'))
    result, = battery.checks(data)
    assert result.headline == 'Your chest tracker was no longer charging when it came back at 90:00.'
    assert result.meaning == ('It was last seen charging at 29:50. It moved while it charged, so it was on a power pack or '
                              'a cable you wore. After that it ran on its own battery for 10 minutes, from 98% to 97%.')
    data = told({'A': runs(points), 'B': runs([(0, 1200, 80, 95, 1), (1200, 6000, 95, 75, 0)])},
                dict(A=moving(6000, 60), B=moving(6000, 60)))
    assert battery.checks(data)[0].meaning.endswith('Possibly your left foot (B) at 20:00, 76% at the end. '
                                                    'Possibly your left foot (A) by 90:00, 97% at the end.')


def test_a_later_silence_does_not_count_as_running_on_the_battery():
    points = [(0, 1200, 80, 95, 1), (1200, 2400, 95, 90, 0), (4200, 5400, 85, 80, 0)]
    result = battery.checks(told({'A': runs(points)}, dict(A=moving(5400, 60))))[0]
    assert result.headline == 'Possibly your left foot (A) stopped charging at 20:00.'
    assert result.meaning.endswith('After that it ran on its own battery for 40 minutes, from 95% to 81%, and sent '
                                   'nothing for another 30 minutes.')


def test_a_loose_plug_on_a_worn_tracker_is_one_charge():
    points = [(t, t + 180, 90, 90, 1) for t in range(0, 1200, 360)] + [(t, t + 180, 90, 90, 0) for t in range(180, 1200, 360)]
    data = told({'A': runs([*sorted(points), (1260, 5040, 90, 75, 0)])}, dict(A=movement((5040, .3))))
    assert battery.checks(data)[0].headline == 'Possibly your left foot (A) stopped charging at 21:00.'


@pytest.mark.parametrize('share, worn', [(.11, True), (.05, False)])
def test_a_worn_tracker_moves_only_part_of_the_time(share, worn):
    row = told({'A': runs(STOPPED)}, dict(A=moving(4800, 60, share)))['battery']['devices']['A']
    assert row['worn_power'] == row['worn_after'] == worn


def test_a_tracker_that_was_taken_off_when_its_power_stopped_is_not_mentioned():
    motion = moving(4800, 60)
    motion[1200 * 10:, 2] = 0
    data = told({'A': runs(STOPPED)}, dict(A=motion))
    assert battery.readings(data)['A']['worn_power'] and battery.checks(data)[0].rating == verdicts.GOOD


def test_several_trackers_that_stop_are_named_with_their_times():
    data = told({'A': runs(STOPPED), 'B': runs([(0, 600, 50, 60, 1), (600, 4800, 60, 43, 0)])},
                dict(A=moving(4800, 60), B=moving(4800, 60)), A=dict(confirmed_role='chest'))
    result, = battery.checks(data)
    assert result.headline == '2 trackers stopped charging while you wore them.' and not result.device
    assert result.meaning.endswith('Possibly your left foot (B) at 10:00, 44% at the end. '
                                   'Your chest tracker at 20:00, 81% at the end.')


def test_a_low_battery_is_said_also_when_it_charged_again():
    data = told({'A': runs([(0, HOUR, 30, 12, 0), (HOUR, 2 * HOUR, 13, 40, 1)])}, A=dict(confirmed_role='head'))
    result, = battery.checks(data)
    assert result.headline == 'The battery of your head tracker was down to 13%.' and result.rating == verdicts.CHECK
    assert result.meaning.startswith('It was charging again at the end, at 39%.')
    assert result.attempt == 'Let it charge fully before the next session.'
    data = told({'A': runs([(0, HOUR, 25, 8, 0), (HOUR, 2 * HOUR, 8, 100, 1)])})
    assert battery.checks(data)[0].attempt == 'Nothing to do now.'  # full again
    data = told({'A': runs([(0, 120, 12, 12, 0)])})  # a short recording is enough for that
    assert battery.checks(data)[0].headline == 'The battery of possibly your left foot (A) was down to 12%.'
    data = told({'A': runs([(0, 120, 12, 13, 0), (120, HOUR, 13, 60, 1)])})  # empty at the start, then on power
    assert battery.checks(data)[0].rating == verdicts.GOOD


@pytest.mark.parametrize('level, low', [(20, True), (21, False)])
def test_twenty_percent_is_low(level, low):
    data = told({'A': runs([(0, 120, level, level, 0)])})  # too short for a pace
    assert (battery.checks(data)[0].rating == verdicts.CHECK) == low
    assert (battery.cells(data)[0][-1] == 'Low') == low


def test_a_battery_with_under_an_hour_left_counts_as_low():
    data = told({'A': runs([(0, HOUR, 50, 34, 0)]), 'B': runs([(0, HOUR, 40, 24, 0)])})
    result, = battery.checks(data)
    assert result.headline == 'The battery of possibly your left foot (B) was down to 25%.'
    assert [strip.look for strip in battery.strips(data)] == [True, False]


def test_every_battery_that_ran_low_is_named_and_leads_the_picture():
    low = {name: runs([(0, HOUR, level + 15, level, 0)]) for name, level in (('A', 11), ('B', 60), ('C', 16))}
    data = told(low, A=dict(confirmed_role='left knee'), C=dict(confirmed_role='chest'))
    result, = battery.checks(data)
    assert result.headline == '2 batteries ran low.' and not result.device
    assert result.meaning == ('Your left knee tracker: 12%. Your chest tracker: 17%. '
                              'The last part of a battery goes faster than the first.')
    assert result.attempt == 'Charge these before the next session.'
    assert [strip.name for strip in battery.strips(data)] == ['Left knee', 'Chest', 'Possibly your left foot']


@pytest.mark.parametrize('charged, attempt', [
    ([60, 60], 'Let these charge fully before the next session.'), ([100, 100], 'Nothing to do now.'),
    ([100, None], 'Make sure these are full before the next session.')])
def test_low_batteries_that_charged_again_say_so(charged, attempt):
    data = told({name: runs([(0, HOUR, 30, 14, 0), *([(HOUR, 2 * HOUR, 15, end, 1)] if end else [
        (HOUR, 2 * HOUR, 14, 13, 0)])]) for name, end in zip('AB', charged)}, A=dict(confirmed_role='chest'))
    result, = battery.checks(data)
    assert result.headline == '2 batteries ran low.' and result.attempt == attempt
    assert f'Your chest tracker: 15%, charging again at the end, at {charged[0] - 1}%.' in result.meaning


def test_a_low_battery_of_several_that_vanished_says_when():
    low, other = runs([(0, HOUR, 30, 14, 0)]), runs([(0, 2 * HOUR, 45, 15, 0)])
    result, = battery.checks(told({'A': low, 'B': other}, length=2. * HOUR, A=dict(confirmed_role='chest')))
    assert result.meaning.startswith('Your chest tracker: 15%, last heard at 59:50. Possibly your left foot (B): 16%. ')


def test_a_tracker_that_drains_faster_is_named_over_shared_levels_only():
    usual = {name: runs([(0, HOUR, 100, 85, 0)]) for name in 'BCD'}
    fast = told(dict(usual, A=runs([(0, HOUR, 100, 80, 0)])))
    row = battery.readings(fast)['A']
    assert row['faster'] == pytest.approx(1.33, abs=.03) and row['others'] == 3
    result, = battery.checks(fast)
    assert result.headline == 'Possibly your left foot (A) drains faster than your others.' and result.device == 'A'
    assert 'The recording does not show why.' in result.meaning
    # The usual spread between units is no finding.
    usual_spread = told(dict(usual, A=runs([(0, HOUR, 100, 83.5, 0)])))
    assert battery.readings(usual_spread)['A']['faster'] == pytest.approx(1.1, abs=.03)
    assert battery.checks(usual_spread)[0].rating == verdicts.GOOD
    # Seven levels in common are too few, whatever they say.
    short = told(dict(usual, A=runs([(0, HOUR, 93, 73, 0)])))
    assert battery.readings(short)['A']['faster'] is None
    # A lower battery goes faster on the gauge, so a pace from other levels is no comparison.
    elsewhere = told(dict(usual, A=runs([(0, HOUR, 60, 40, 0)])))
    assert battery.readings(elsewhere)['A']['faster'] is None
    # Two others are too few, and another model is no measure.
    few = {name: usual[name] for name in 'BC'}
    assert battery.readings(told(dict(few, A=runs([(0, HOUR, 100, 80, 0)]))))['A']['faster'] is None
    devices = dict(usual, A=runs([(0, HOUR, 100, 80, 0)]))
    mixed = battery.summarize(devices, dict(A='Other', B=MODEL, C=MODEL, D=MODEL))
    assert mixed['devices']['A']['faster'] is None


def test_some_with_power_and_some_without():
    devices = {'A': runs([(0, HOUR, 100, 100, 1)]), 'B': runs([(0, HOUR, 90, 75, 0)]), 'C': runs([(0, HOUR, 70, 55, 0)])}
    data = told(devices, dict(A=moving(HOUR, 60)), C=dict(confirmed_role='right foot'))
    result, = battery.checks(data)
    assert (result.rating, result.headline) == (verdicts.GOOD, 'No tracker ran low. 2 of 3 were not charging.')
    assert result.meaning == ('The lowest at the end was your right foot tracker at 56%. At this pace it lasts at least '
                              '2 hours more, down to 20%. A full tracker lasts at least 4.5 hours, down to 20%.')
    assert result.attempt == ("If one that was not charging wears a power pack, press the pack's button and check its cable.")
    # The emptiest without power comes first, the ones with power last.
    assert [row[0] for row in battery.cells(data)] == ['C', 'B', 'A']
    assert [row[-1] for row in battery.cells(data)] == ['At least 2 hours', 'At least 3 hours', 'Charging']


def test_no_word_about_power_packs_when_nothing_charged_while_worn():
    result, = battery.checks(told({'A': runs([(0, HOUR, 90, 75, 0)]), 'B': runs([(0, HOUR, 90, 75, 0)])}))
    assert result.headline == 'No tracker ran low. None was charging.' and 'pack' not in result.attempt
    lying = told({'A': runs([(0, HOUR, 100, 100, 1)]), 'B': runs([(0, HOUR, 90, 75, 0)])}, dict(A=moving(HOUR, 2)))
    assert 'pack' not in battery.checks(lying)[0].attempt
    charging, = battery.checks(told({'A': runs([(0, HOUR, 100, 100, 1)]), 'B': runs([(0, HOUR, 60, 99, 1)])}))
    assert (charging.headline, charging.attempt) == ('All 2 trackers were charging.', 'Nothing to do.')


def test_a_tracker_that_was_not_worn_and_a_controller_do_not_count_as_trackers_without_power():
    devices = {'A': runs([(0, HOUR, 100, 100, 1)]), 'B': runs([(0, HOUR, 90, 75, 0)]), 'C': runs([(0, HOUR, 80, 68, 0)])}
    data = told(devices, B=dict(guess='static / not worn'),
                C=dict(model='Knuckles Left', hardware_class='controller', guess='left hand'))
    assert battery.checks(data)[0].headline == 'Your tracker was charging.'
    assert ['B', 'Did not move', '90% to 76%', 'Not charging', '15%', 'At least 3 hours'] in battery.cells(data)
    assert [strip.name for strip in battery.strips(data)] == ['Left controller', 'B', 'Possibly your left foot']


GONE = {'A': runs([(0, 600, 54, 52, 0)]), 'B': runs([(0, 2 * HOUR, 90, 60, 0)]), 'C': runs([(0, 2 * HOUR, 95, 65, 0)])}


def test_a_tracker_that_vanished_is_named_and_is_not_the_lowest_at_the_end():
    data = told(GONE, length=2. * HOUR, A=dict(confirmed_role='chest'))
    result, = battery.checks(data)
    assert (result.rating, result.headline, result.device) == (
        verdicts.CHECK, 'Your chest tracker was last heard at 9:50.', 'A')
    assert result.meaning == ('It was at 53% then and not charging. No battery report came after that, for 1 hour 50 '
                              'minutes. The recording does not show why.')
    assert result.attempt == 'If you did not switch it off yourself, charge it and check that it turns on.'
    assert ['A', 'Confirmed chest', '54% to 53%', 'Not charging', battery.UNSURE, 'Last heard 9:50'] in battery.cells(data)
    strip = battery.strips(data)[0]
    assert (strip.name, strip.look, strip.spans[-1]) == ('Chest', True, (590, 2 * HOUR, battery.SILENT))
    # A report without the length of its recording still has the other devices to compare with.
    for length in ('x', None, -1):
        data['battery']['duration_s'] = length
        assert battery.checks(data)[0].headline == result.headline
    alone = told({'A': GONE['A']}, length=2. * HOUR, A=dict(confirmed_role='chest'))
    assert battery.checks(alone) == [result]


def test_several_trackers_that_vanished_are_named_with_their_times():
    data = told(dict(GONE, D=runs([(0, 1200, 80, 80, 1)])), length=2. * HOUR, A=dict(confirmed_role='chest'))
    result, = battery.checks(data)
    assert result.headline == '2 trackers were last heard long before the end.' and not result.device
    assert result.meaning == ('Your chest tracker at 9:50, at 53%. Possibly your left foot (D) at 19:50, at 80%. '
                              'The recording does not show why.')
    assert [strip.look for strip in battery.strips(data)] == [True, True, False, False]


@pytest.mark.parametrize('last, gone', [(HOUR - 320, True), (HOUR - 290, False)])
def test_a_tracker_counts_as_gone_after_five_minutes_without_a_report(last, gone):
    data = told({'A': runs([(0, last + 10, 90, 75, 0)]), 'B': runs([(0, HOUR, 90, 75, 0)])}, length=float(HOUR))
    left = next(row[-1] for row in battery.cells(data) if row[0] == 'A')
    assert (left == f'Last heard {last // 60}:{last % 60:02}') == gone  # else its time left, from a pace it has here
    assert (battery.checks(data)[0].rating == verdicts.CHECK) == gone


def test_a_low_or_unpowered_tracker_that_vanished_is_not_described_at_the_end():
    other = runs([(0, 2 * HOUR, 90, 60, 0)])
    low = battery.checks(told({'A': runs([(0, HOUR, 30, 14, 0)]), 'B': other}, length=2. * HOUR))
    assert [result.headline for result in low] == ['The battery of possibly your left foot (A) was down to 15%.']
    assert low[0].meaning.startswith('It was last heard at 59:50, at 15%, and was not charging then. ')
    # Under an hour was left when it vanished, so it counts as low.
    soon = battery.checks(told({'A': runs([(0, HOUR, 40, 24, 0)]), 'B': other}, length=2. * HOUR))
    assert [result.headline for result in soon] == ['The battery of possibly your left foot (A) was down to 25%.']
    stop = battery.checks(told({'A': runs(STOPPED), 'B': other}, dict(A=moving(4800, 60)), length=2. * HOUR))
    assert [result.headline for result in stop] == ['Possibly your left foot (A) stopped charging at 20:00.']
    assert stop[0].meaning.endswith('from 95% to 81%. It was last heard at 80:00.')
    two = told({'A': runs(STOPPED), 'B': runs([(0, 1200, 80, 95, 1), (1200, 2 * HOUR, 95, 70, 0)])},
               dict(A=moving(4800, 60), B=moving(2 * HOUR, 60)), length=2. * HOUR)
    assert 'Possibly your left foot (A) at 20:00, 81% when last heard at 80:00.' in battery.checks(two)[0].meaning


def test_a_recording_that_ran_on_after_the_session_blames_no_tracker():
    data = told({'A': runs([(0, HOUR, 90, 75, 0)]), 'B': runs([(0, HOUR + 60, 80, 65, 0)])}, length=2. * HOUR,
                B=dict(confirmed_role='waist'))
    result, = battery.checks(data)
    assert (result.rating, result.headline) == (verdicts.GOOD, 'No tracker ran low. None was charging.')
    assert result.meaning == ('The recording ran on for 59 minutes after the last battery report. The lowest when last heard '
                              'was your waist tracker at 66%. A full tracker lasts at least 4.5 hours, down to 20%.')
    assert {row[-1] for row in battery.cells(data)} == {'Last heard 59:50', 'Last heard 60:50'}


def test_a_controller_that_switched_itself_off_is_left_out_of_the_lowest():
    hand = dict(model='Knuckles Left', hardware_class='controller', guess='left hand')
    devices = {'A': runs([(0, 1200, 50, 46, 0)]), 'B': runs([(0, HOUR, 90, 78, 0)])}
    result, = battery.checks(told(devices, length=float(HOUR), A=hand, B=dict(hand, guess='right hand')))
    assert result.rating == verdicts.GOOD and result.meaning.startswith(
        'Your left controller was last heard at 19:50, at 47%. The lowest at the end was your right controller at 79%.')
    result, = battery.checks(told(dict(devices, C=devices['A']), length=float(HOUR), A=hand, B=hand, C=hand))
    assert result.meaning.startswith('2 controllers were last heard long before the end. The table shows when. The lowest')


def test_a_silence_is_neither_power_nor_battery():
    data = told({'A': runs([(0, 1200, 90, 95, 1), (1500, HOUR, 95, 100, 1)])})
    row = battery.readings(data)['A']
    assert battery.power_cell(row) == 'Charging'  # off or out of reach in between, with power on both sides
    strip, = battery.strips(data)
    assert [kind for _, _, kind in strip.spans] == [battery.POWER, battery.SILENT, battery.POWER]
    assert strip.spans[1][:2] == (1190, 1500)


def test_a_power_pack_that_lasted_has_no_battery_at_the_end():
    """The last report comes some seconds before the end. The time after it goes on like that report said."""
    data = told({'A': runs([(0, 1200, 90, 95, 1)]), 'B': runs([(0, 600, 90, 95, 1), (600, 1200, 95, 90, 0)])},
                {name: moving(1200, 60) for name in 'AB'})
    stopped, packed = battery.strips(data)  # the lowest one first
    assert [kind for _, _, kind in packed.spans] == [battery.POWER]
    assert packed.spans[0][1] == stopped.spans[-1][1] > 1190
    assert [kind for _, _, kind in stopped.spans] == [battery.POWER, battery.OWN]


def test_reports_without_the_block_or_without_batteries_say_so():
    old, none = body({'A': 0}), body({'A': 0})
    none['battery'] = block({})
    assert battery.checks(old) == [battery.NOT_READ] and battery.checks(none) == [battery.NO_REPORTS]
    for data in (old, none):
        assert battery.cells(data) == battery.strips(data) == [] and battery.section(data) == ''


@pytest.mark.parametrize('change', [
    dict(levels='x'), dict(levels=[]), dict(levels=[[0, 'x']]), dict(levels=[[5, 50], [0, 51]]), dict(end_pct=None),
    dict(end_pct=400), dict(power=[[0]]), dict(silent=None), dict(first_s=float('nan')), dict(last_s=-5)])
def test_a_damaged_row_says_nothing(change):
    data = told({'A': runs(STOPPED), 'B': runs([(0, HOUR, 90, 75, 0)])}, dict(A=moving(4800, 60)))
    data['battery']['devices']['A'].update(change)
    data['battery']['devices']['Z'] = data['battery']['devices']['B']  # not in the roster
    assert list(battery.readings(data)) == ['B']
    assert battery.checks(data)[0].rating == verdicts.GOOD
    for value in ('x', None, [], dict(devices='x')):
        data['battery'] = value
        assert battery.checks(data) == [battery.NOT_READ]


def test_section_of_the_saved_report_escapes_and_shows_every_device():
    name = '<b>1'
    page = battery.section(told({name: runs([(0, HOUR, 90, 75, 0)])}))
    assert 'id="battery"' in page and '&lt;b&gt;1' in page and '<b>1' not in page
    assert battery.HOW in page and 'Not charging' in page


def write_battery_inputs(folder):
    """The usual synthetic session, with battery reports of its headset's buttons endpoint added."""
    source, tool = replay_inputs(folder)
    with source.open('ab') as stream:
        for t in range(1, 30):
            stream.write(packet(100. + t, 1, report(90 - t // 10)))
    return source, tool


@pytest.fixture
def session(tmp_path, monkeypatch):
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'private'))
    monkeypatch.setenv('APPDATA', str(tmp_path / 'roaming'))
    monkeypatch.setattr(replay, '_vrserver_running', lambda: False)
    return write_battery_inputs(tmp_path / 'source')


def published(out):
    return json.loads((out / 'body_roles.json').read_bytes())


@pytest.mark.parametrize('anonymous', [False, True])
def test_a_report_holds_the_battery(session, tmp_path, anonymous):
    source, tool = session
    result = cli.run_all(source, tmp_path / 'report', lhtool=tool, scratch_dir=tmp_path, anonymize=anonymous)
    data = published(result.out)
    (name, row), = data['battery']['devices'].items()
    assert data['battery']['duration_s'] >= row['last_s']
    assert name in data['devices'] and (row['start_pct'], row['end_pct']) == (90, 88)
    page = (result.out / 'body_roles.html').read_text(encoding='utf-8')
    assert '90% to 88%' in page and 'Your device did not run low.' in page
    if anonymous:
        assert not anonymize.SERIAL.search(json.dumps(data['battery'])) and not anonymize.SERIAL.search(page)


def test_a_saved_analysis_gains_the_battery_without_another_replay(session, tmp_path, monkeypatch):
    source, tool = session
    options = dict(lhtool=tool, scratch_dir=tmp_path)
    fresh = published(cli.run_all(source, tmp_path / 'fresh', no_cache=True, **options).out)
    build = extract.build

    def older(*args, **kwargs):
        """An analysis as it was saved before battery reports were read."""
        cache = build(*args, **kwargs)
        with np.load(cache, allow_pickle=False) as arrays:
            data = {name: arrays[name] for name in arrays.files if name != 'battery'}
        np.savez_compressed(cache, **data)
        return cache

    with monkeypatch.context() as patch:
        patch.setattr(extract, 'build', older)
        assert 'battery' not in published(cli.run_all(source, tmp_path / 'old', **options).out)
    monkeypatch.setattr(replay, 'run', lambda *args, **kwargs: pytest.fail('unexpected replay'))
    for out, reads in (('again', True), ('third', False)):
        stages = []
        result = cli.run_all(source, tmp_path / out, on_progress=lambda label, _: stages.append(label), **options)
        assert 'Using saved analysis' in stages and ('Reading battery reports' in stages) == reads
        assert published(result.out)['battery'] == fresh['battery']
    assert len(list(saved.location().iterdir())) == 1


def test_anonymous_mcp_projection_keeps_every_battery_field():
    mcp_server = pytest.importorskip('walkthrough.mcp_server')
    fields = mcp_server._SECTIONS['body_roles']['battery']
    data = block({'A': runs(STOPPED)}, length=4800.)
    assert data['duration_s'] == 4800 and mcp_server._project(data, fields) == data


def test_the_lowest_at_the_end_is_the_lowest_of_everything_that_was_worn_or_held():
    """The table below the sentence starts with that device."""
    data = told({'A': runs([(0, 120, 53, 52, 0)]), 'C': runs([(0, 120, 37, 36, 0)])},
                A=dict(confirmed_role='head'), C=dict(guess='left hand', hardware_class='controller'))
    result, = battery.checks(data)
    assert result.headline == 'Your tracker did not run low.'  # the headline counts trackers
    assert 'The lowest at the end was your left controller at 37%.' in result.meaning
    assert battery.cells(data)[0][0] == 'C'


def test_a_report_under_the_name_of_the_other_controller_is_no_charge():
    """One controller takes the place of the other: the first report still has the name of the old one."""
    old, new = [[0., 43.5, 99, 0], [56.3, 56.3, 12, 0], [258.5, 414.6, 99, 0]], [[57.3, 58.9, 12, 0], [258., 258., 99, 0]]
    data = told({'A': old, 'B': new})
    assert [row[2:4] for row in battery.cells(data)] == [['12% to 12%', 'Not charging'], ['99% to 99%', 'Not charging']]
    # Without such a neighbour nobody knows which one is right, and one that kept a higher charge had power.
    for rows in ([[0., 0., 12, 0], [10., 10., 99, 0]], [[0., 20., 12, 0], [300., 400., 99, 0]]):
        assert battery.cells(told({'A': rows}))[0][2:4] == ['12% to 99%', battery.UNSURE]
    assert battery.cells(told({'A': [[0., 20., 50, 0], [30., 30., 80, 1]]}))[0][2] == '50% to 80%'  # it says so itself
