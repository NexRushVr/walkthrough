"""The first look: an answer from the live log alone. Invented recordings and logs only."""

import gzip
import json
import random
import re
from zipfile import ZIP_STORED, ZipFile

import numpy as np
import pytest

import look_fixture as made
from look_fixture import CHEST, FOOT, LEFT, RIGHT, SPARE, WAIST, ZERO, line, lost, name, off, recorded, saved, session, state
from walkthrough import driver_log, first_look, log_stretch, replay, verdicts as v
from walkthrough.first_look import NEAR, RECORDED, SESSION, SINCE, SOURCE


def look(tmp_path, *rows, hidden=False, end=3000., **options):
    path = made.report(tmp_path / 'openhouse-report-20000102-215000-1.zip', session(*rows, until=end), **options)
    return first_look.read(path, hidden=hidden)


MINUTES = recorded(600, 1200)  # 21:10:00 to 21:20:00


def test_names_the_longest_loss_with_its_time(tmp_path):
    found = look(tmp_path, MINUTES, lost(FOOT, 700, 1.5), lost(FOOT, 800, 12), lost(FOOT, 900, .4), lost(FOOT, 950, 2),
                 lost(WAIST, 1000, 5), lost(CHEST, 100, 9))
    assert found.headline == f'{FOOT} lost tracking 4 times while you recorded, the longest for 12 seconds.'
    assert found.lines == ('The longest was at 21:13:20, 3:20 into the recording. 1 more device lost tracking too.', SOURCE)
    assert (found.rating, found.device, found.scope, found.duration) == (v.PROBLEM, FOOT, RECORDED, 600)
    assert found.events == ((100, 101.5, True), (200, 212, True), (300, 300.4, True), (350, 352, True), (400, 405, False))


@pytest.mark.parametrize('losses,device,rating', [
    ([(FOOT, 700, .3), (WAIST, 800, .2), (WAIST, 900, .1)], WAIST, v.PROBLEM),  # twice counts more than a longer blip
    ([(FOOT, 700, .3)], FOOT, v.CHECK),
    ([(FOOT, 700, 3), (WAIST, 800, 1), (WAIST, 900, 1)], FOOT, v.PROBLEM),
])
def test_picks_the_device_like_the_report(tmp_path, losses, device, rating):
    found = look(tmp_path, MINUTES, *(lost(*row) for row in losses))
    rows = [dict(device=d, start_s=t - 600., duration_s=float(n)) for d, t, n in losses]
    section = dict(losses=rows, timeline=[], recording_offset_s=0.)
    repeated = v._repeated(rows)
    lead = max(rows, key=lambda row: (v._problem(row, repeated, section, 600), v.lasted(row, section, 600)))
    assert (found.device, found.rating) == (lead['device'], rating) == (device, rating)


def test_a_loss_of_a_minute_or_more_and_one_without_an_end(tmp_path):
    assert look(tmp_path, MINUTES, lost(FOOT, 700, 95)).headline == f'{FOOT} lost tracking for 1 min 35 s while you recorded.'
    gone = look(tmp_path, MINUTES, state(700, FOOT, 'coasting -> lost'))
    assert gone.headline == f'{FOOT} lost tracking while you recorded and did not come back.' and gone.events == ((100, 600, True),)
    dead = look(tmp_path, MINUTES, lost(FOOT, 650, 1), state(700, FOOT, 'coasting -> lost'), line(730, f'{FOOT}: {FOOT} disconnected'))
    assert dead.headline == f'{FOOT} lost tracking 2 times while you recorded, the longest for 30 seconds.'
    assert dead.lines[0] == 'The longest was at 21:11:40, 1:40 into the recording.' and dead.events == ((50, 51, True), (100, 130, True))
    assert dead.lines[1:3] == (f'If {FOOT} was not in use then, ignore this.',
                               f'{FOOT} disconnected while you recorded and did not come back.')
    # It ended after the recording, which holds 10 seconds of it.
    late = look(tmp_path, MINUTES, lost(FOOT, 1190, 40), lost(WAIST, 700, 12))
    assert late.device == WAIST and late.events[1] == (590, 600, False)


def test_a_long_loss_says_when_to_ignore_it(tmp_path):
    ignore = f'If {FOOT} was not in use then, ignore this.'
    assert look(tmp_path, MINUTES, lost(FOOT, 700, 25)).lines[1] == ignore
    assert ignore not in look(tmp_path, MINUTES, lost(FOOT, 700, 15)).lines


def test_a_disconnect_lasts_until_the_device_tracks_again(tmp_path):
    """openhouse sets a tracker up again after a new connection: disconnected, "tracking -> uninitialized", tracking."""
    ignore = f'If {FOOT} was not in use then, ignore this.'
    found = look(tmp_path, MINUTES, off(FOOT, 700, 300))
    assert found.headline == f'{FOOT} disconnected while you recorded and had no tracking for 5 min 0 s.'
    assert found.lines == ('That was at 21:11:40, 1:40 into the recording.', ignore, SOURCE)
    assert (found.rating, found.device, found.events, found.disconnects) == (v.CHECK, FOOT, (), ((100., 400., True),))
    several = look(tmp_path, MINUTES, off(FOOT, 700, 4.25), off(WAIST, 800, 57.5), off(WAIST, 1000, 10), off(CHEST, 100, 50))
    assert several.headline == f'{WAIST} disconnected 2 times while you recorded and had no tracking for up to 58 seconds.'
    assert several.lines[0] == 'The longest was at 21:13:20, 3:20 into the recording. 1 more device disconnected too.'
    assert several.disconnects == ((100., 104.25, False), (200., 257.5, True), (400., 410., True))
    # The log can note one disconnect more than once.
    twice = look(tmp_path, MINUTES, line(700, f'{FOOT}: {FOOT} disconnected'), off(FOOT, 702, 8))
    assert twice.headline == f'{FOOT} disconnected while you recorded and had no tracking for 10 seconds.'


def test_a_loss_says_that_a_device_disconnected_too(tmp_path):
    """The full report leads with the loss and warns of the disconnect."""
    blink = look(tmp_path, MINUTES, lost(FOOT, 650, .25), line(700, f'{WAIST}: {WAIST} disconnected'))
    assert blink.headline == f'{FOOT} lost tracking for 250 milliseconds while you recorded.' and blink.rating == v.CHECK
    assert blink.lines[1] == f'{WAIST} disconnected while you recorded and did not come back.'
    assert blink.events == ((50, 50.25, True),) and blink.disconnects == ((100, 600, False),)
    # Lost, then disconnected, then back. The loss ends where the disconnect begins.
    both = look(tmp_path, MINUTES, state(700, FOOT, 'coasting -> lost'), off(FOOT, 702, 60))
    assert both.headline == f'{FOOT} lost tracking for 2 seconds while you recorded, then disconnected.'
    assert both.lines[1] == f'{FOOT} disconnected while you recorded and had no tracking for 60 seconds.'
    assert (both.rating, both.events, both.disconnects) == (v.PROBLEM, ((100, 102, True),), ((102, 162, True),))
    hidden = look(tmp_path, MINUTES, lost(FOOT, 650, .2), off(WAIST, 700, 30), hidden=True)
    assert hidden.lines[1] == 'Another device disconnected while you recorded and had no tracking for 30 seconds.'


def test_a_tracker_that_is_set_up_again_without_a_disconnect_was_lost(tmp_path):
    again = state(700, FOOT, 'tracking -> uninitialized') + state(703, FOOT, 'uninitialized -> tracking')
    found = look(tmp_path, MINUTES, again)
    assert found.headline == f'{FOOT} lost tracking for 3 seconds while you recorded.'
    assert found.events == ((100., 103., True),) and found.disconnects == ()
    # openhouse logs no "tracking" for a device that it holds in place when it comes back.
    held = look(tmp_path, MINUTES, state(700, FOOT, 'coasting -> lost'), state(704, FOOT, '----- REACQUIRED base ABCD0001 -----'))
    assert held.headline == f'{FOOT} lost tracking for 4 seconds while you recorded.'
    # One that was off before is new, not lost.
    fresh = ''.join(state(t, SPARE, change) for t, change in (
        (700, 'disconnected -> uninitialized'), (715, 'uninitialized -> tracking')))
    assert look(tmp_path, MINUTES, fresh).headline == 'No device lost tracking while you recorded.'


def test_nothing_lost_while_recording(tmp_path):
    found = look(tmp_path, MINUTES, lost(FOOT, 100, 3))
    assert (found.rating, found.headline, found.lines) == (v.UNKNOWN, 'No device lost tracking while you recorded.', (SOURCE,))
    assert found.events == () and found.device == ''


def test_long_losses_outside_the_recording_lead_like_in_the_report(tmp_path):
    found = look(tmp_path, MINUTES, lost(FOOT, 100, 95))
    assert found.headline == ('A long tracking interruption is not in this recording. It happened at 21:01-21:03. '
                              'The recording covers 21:10-21:20.')
    assert found.device == FOOT and found.rating == v.CHECK and f'shows {FOOT} without tracking for 1 min 35 s' in found.lines[0]
    gone = look(tmp_path, MINUTES, lost(FOOT, 100, 95), off(WAIST, 700, 9))
    assert gone.headline == found.headline  # as in the report, which then says what was in the recording
    assert gone.lines[1] == f'In this recording: {WAIST} disconnected while you recorded and had no tracking for 9 seconds.'
    both = look(tmp_path, MINUTES, lost(FOOT, 100, 95), lost(WAIST, 700, 2))
    assert both.device == WAIST and both.lines == (both.lines[0], SOURCE) and both.more[0].startswith('The live log also has a long tracking interruption that is not in')


def test_a_disconnect_and_a_device_that_was_already_lost(tmp_path):
    gone = look(tmp_path, MINUTES, line(700, f'{RIGHT}: {RIGHT} disconnected'))
    assert gone.headline == 'Your right controller disconnected while you recorded and did not come back.' and gone.device == RIGHT
    assert gone.lines[0] == 'That was at 21:11:40, 1:40 into the recording.' and gone.rating == v.CHECK
    # Trackers are switched off when the session ends. That is no problem.
    assert look(tmp_path, MINUTES, line(1197, f'{FOOT}: {FOOT} disconnected')).rating == v.UNKNOWN
    before = look(tmp_path, MINUTES, state(100, FOOT, 'coasting -> lost'))
    assert before.headline == f'{FOOT} had no tracking while you recorded.' and 'spare' in before.lines[0]
    assert before.events == ((0, 600, True),)
    # It does not hide the loss of a device that was in use, but it is said.
    small = look(tmp_path, MINUTES, state(100, FOOT, 'coasting -> lost'), lost(WAIST, 700, .1))
    assert small.device == WAIST and small.lines[1] == f'{FOOT} had no tracking while you recorded.'


def test_a_loss_that_was_already_running_when_the_recording_began(tmp_path):
    early = look(tmp_path, MINUTES, lost(FOOT, 585, 255), lost(WAIST, 700, 3))
    assert early.headline == f'{FOOT} had no tracking for the first 4 min 0 s of the recording.'
    assert early.lines[0] == 'That began at 21:09:45, before the recording. 1 more device lost tracking too.'
    assert (early.rating, early.device, early.events) == (v.PROBLEM, FOOT, ((0, 240, True), (100, 103, False)))
    # Only the part in the recording counts.
    part = look(tmp_path, MINUTES, lost(FOOT, 400, 201), lost(WAIST, 700, 3))
    assert part.device == WAIST and part.events == ((0, 1, False), (100, 103, True))
    kept = look(tmp_path, saved(2000), lost(FOOT, 1790, 30), lost(WAIST, 1900, .1), recording=name(2000, True), data=made.capture(200))
    assert kept.headline == f'{FOOT} had no tracking for the first 20 seconds of the minutes you saved.'
    several = look(tmp_path, MINUTES, lost(FOOT, 585, 255), lost(FOOT, 900, 2))
    assert several.headline == f'{FOOT} lost tracking 2 times while you recorded, the longest for 4 min 0 s.'
    assert several.lines[0] == 'The longest began at 21:09:45, before the recording.'
    # Lost all the time. It leads when it was lost shortly before, else it can be a spare.
    whole = look(tmp_path, MINUTES, state(585, FOOT, 'coasting -> lost'), lost(WAIST, 700, 3))
    assert whole.headline == f'{FOOT} had no tracking while you recorded.' and whole.rating == v.PROBLEM
    assert whole.lines[:2] == ('That began at 21:09:45, before the recording. 1 more device lost tracking too.',
                               f'If {FOOT} was not in use then, ignore this.') and whole.events[0] == (0, 600, True)
    back = look(tmp_path, MINUTES, lost(FOOT, 585, 720))
    assert back.headline == whole.headline
    assert back.lines[0] == 'That began at 21:09:45, before the recording. It came back after 12 min 0 s.'
    # Losses that touch the recording only at its edge are outside.
    assert look(tmp_path, MINUTES, lost(FOOT, 590, 10)).headline == 'No device lost tracking while you recorded.'
    assert look(tmp_path, MINUTES, lost(FOOT, 1200.5, 10)).headline == 'No device lost tracking while you recorded.'
    hidden = look(tmp_path, MINUTES, lost(FOOT, 585, 255), hidden=True)
    assert hidden.headline == 'One device had no tracking for the first 4 min 0 s of the recording.'
    assert hidden.lines[0] == 'That began before the recording.'


def test_a_disconnect_across_the_start_of_the_recording(tmp_path):
    found = look(tmp_path, MINUTES, off(FOOT, 100, 649))
    assert found.headline == f'{FOOT} was disconnected and had no tracking for the first 2 min 29 s of the recording.'
    assert found.lines[0] == 'That began at 21:01:40, before the recording.' and found.disconnects == ((0, 149, True),)
    just = look(tmp_path, MINUTES, line(580, f'{FOOT}: {FOOT} disconnected'))
    assert (just.rating, just.headline) == (v.CHECK, f'{FOOT} was disconnected while you recorded.')
    assert just.lines[0] == 'That began at 21:09:40, before the recording.' and just.disconnects == ((0, 600, True),)
    # A device that was off long before may just have been switched off. The card says no more than that.
    dead = look(tmp_path, MINUTES, line(100, f'{FOOT}: {FOOT} disconnected'))
    assert (dead.rating, dead.headline) == (v.UNKNOWN, 'No connected device lost tracking while you recorded.')
    assert dead.lines[0] == f'{FOOT} stayed disconnected the whole time. If you wore it, check that it is switched on.'


def test_it_says_only_what_is_known_about_the_end_of_a_loss(tmp_path):
    began = state(1199, FOOT, 'coasting -> lost')
    stopped = look(tmp_path, MINUTES, began, end=1200.5)
    assert stopped.headline == f'{FOOT} lost tracking while you recorded and was still lost when the recording ended.'
    assert stopped.lines[0] == 'That was at 21:19:59, 9:59 into the recording.'
    assert look(tmp_path, MINUTES, began, end=1250).headline == stopped.headline  # openhouse was closed soon after
    assert look(tmp_path, MINUTES, began).headline == f'{FOOT} lost tracking while you recorded and did not come back.'
    later = look(tmp_path, MINUTES, lost(FOOT, 1190, 40))
    assert later.headline == stopped.headline and later.lines[0].endswith('9:50 into the recording. It came back after 40 seconds.')
    # The log ends before the recording does.
    begun = line(600, 'recording to C:/data/recordings/' + name(600))
    short = look(tmp_path, begun, state(1000, FOOT, 'coasting -> lost'), end=1003, data=made.capture(900))
    assert short.headline == f'{FOOT} lost tracking while you recorded and was still lost when the log ended.'
    several = look(tmp_path, MINUTES, lost(FOOT, 700, 1), state(1100, FOOT, 'coasting -> lost'), end=1201)
    assert several.headline == f'{FOOT} lost tracking 2 times while you recorded and was still lost when the recording ended.'
    assert several.lines[0] == 'The last one was at 21:18:20, 8:20 into the recording.'
    switched = look(tmp_path, MINUTES, line(1100, f'{FOOT}: {FOOT} disconnected'), end=1201)
    assert switched.headline == f'{FOOT} disconnected while you recorded and was not back when the recording ended.'


def test_a_device_that_never_found_its_position(tmp_path):
    waiting = state(8, SPARE, 'disconnected -> uninitialized')
    found = look(tmp_path, MINUTES, waiting)
    assert (found.rating, found.headline, found.device) == (v.CHECK, f'{SPARE} never started tracking.', SPARE)
    assert found.lines == ('It was connected but never found its position. If you wore it, check that it can see a base station. '
                           'If it was a spare, switch it off.', SOURCE)
    both = look(tmp_path, MINUTES, waiting, state(9, 'LHR-ABCDEF05', 'disconnected -> uninitialized'), lost(FOOT, 700, 2))
    assert both.device == FOOT and both.lines[1] == f'{SPARE} and 1 more never started tracking.'
    # Switched on as the recording ended, or off again before that.
    assert look(tmp_path, MINUTES, state(1198, SPARE, 'disconnected -> uninitialized')).rating == v.UNKNOWN
    assert look(tmp_path, MINUTES, waiting, line(20, f'{SPARE}: {SPARE} disconnected')).headline == (
        'No device lost tracking while you recorded.')
    slow = look(tmp_path, MINUTES, waiting, state(840, SPARE, 'uninitialized -> tracking'))
    assert slow.headline == f'{SPARE} started tracking only at 21:14:00, 4:00 into the recording.' and slow.rating == v.CHECK
    assert look(tmp_path, MINUTES, waiting, state(615, SPARE, 'uninitialized -> tracking')).rating == v.UNKNOWN


def test_last_minutes_are_measured_in_the_recording(tmp_path):
    data = gzip.compress(made.capture(100)) + gzip.compress(made.capture(200)[8 + 1001 * 15:])  # openhouse joins parts
    options = dict(recording=name(2000, True), data=data)
    found = look(tmp_path, saved(2000), lost(FOOT, 1790, 3), lost(WAIST, 1850, 2), **options)
    assert (found.device, found.duration, found.events) == (WAIST, 200, ((50, 52, True),))
    assert found.headline == f'{WAIST} lost tracking for 2 seconds in the minutes you saved.'
    assert look(tmp_path, saved(2000), **options).headline == 'No device lost tracking in the minutes you saved.'
    # Some test builds do not note the save. Then the name tells when it was. A device was still on.
    rows, on = (lost(FOOT, 1790, 3), lost(WAIST, 1850, 2)), made.info(2001, name(2000, True))
    named = look(tmp_path, *rows, notes=on, **options)
    assert (named.headline, named.lines, named.scope, named.duration) == (found.headline, found.lines, found.scope, 200)
    off_by_then = look(tmp_path, *rows, all_off(1950), notes=on.replace(': connected, tracking', ': disconnected, not tracking'),
                       **options)
    assert off_by_then.scope == SESSION
    # Its last report is not the moment of saving when it was cut off.
    assert look(tmp_path, *rows, notes=on, recording=name(2000, True), data=data[:-30]).scope == SESSION


def all_off(t, back=None):
    """Every device is switched off, and on again."""
    everyone = FOOT, WAIST, CHEST, RIGHT, LEFT
    return ''.join(off(device, t, back - t) if back else line(t, f'{device}: {device} disconnected') for device in everyone)


NUMBERED = 'recording-20000102-211000-123456789012.lhraw'  # 21:10:00, with the number that some test builds add


def test_a_recording_that_the_log_does_not_name(tmp_path):
    rows = lost(FOOT, 500, 9), lost(WAIST, 650, 2), lost(CHEST, 900, 4)
    found = look(tmp_path, *rows, recording=NUMBERED, data=made.capture(120), notes=made.info(721, NUMBERED))
    assert (found.device, found.scope, round(found.duration)) == (WAIST, RECORDED, 120)
    # It cannot be measured.
    since = look(tmp_path, *rows, recording=NUMBERED, data=b'damaged', notes=made.info(721, NUMBERED))
    assert (since.device, since.scope, since.rating) == (CHEST, SINCE, v.CHECK)  # nobody knows whether it is in there
    assert since.headline == f'{CHEST} lost tracking for 4 seconds after this recording began.'
    assert since.lines == ('That was at 21:15:00, 5:00 after the recording began. 1 more device lost tracking too.',
                           'This can include time after the recording ended.', SOURCE)
    last = look(tmp_path, *rows, recording=name(1000, True), data=b'damaged')
    assert (last.scope, last.device, last.rating) == (SESSION, FOOT, v.CHECK) and 'in this SteamVR session' in last.headline
    assert last.lines[0].startswith('That was at 21:08:20, 8:20 into the session.')
    assert 'We cannot tell which part of this is in the recording.' in last.lines


@pytest.mark.parametrize('later', [9, 300, 3600])
def test_a_report_that_was_saved_long_after_its_recording(tmp_path, later):
    """Without a recording running, openhouse packs the newest one into the report. The log goes on until then."""
    until = 800 + later
    options = dict(recording=NUMBERED, data=made.capture(200), notes=made.info(until, NUMBERED), end=float(until))
    clean = look(tmp_path, **options)
    assert (clean.headline, clean.scope, clean.duration) == ('No device lost tracking while you recorded.', RECORDED, 200)
    if later > 9:
        after = look(tmp_path, lost(FOOT, 900, 65), lost(WAIST, 750, .2), **options)
        assert (after.device, after.rating, after.events) == (WAIST, v.CHECK, ((pytest.approx(149.5), pytest.approx(149.7), True),))
        assert after.headline == f'{WAIST} lost tracking for 200 milliseconds while you recorded.'
    if later > 300:
        long = look(tmp_path, lost(WAIST, 3300, 240), **options)
        assert long.rating == v.CHECK and long.headline == (
            'A long tracking interruption is not in this recording. It happened at 21:55-21:59. The recording covers 21:10-21:13.')
        assert 'into the recording' not in ' '.join(long.lines)


def test_nobody_knows_when_a_recording_began_without_a_device(tmp_path):
    """It begins with the first device that is on. Here that was up to 40 seconds after the time in its name."""
    options = dict(recording=NUMBERED, data=made.capture(120), notes=made.info(1500, NUMBERED), end=1500.)
    off_first = all_off(300, 640)
    clean = look(tmp_path, off_first, **options)
    assert (clean.scope, clean.headline) == (NEAR, 'No device lost tracking around the time you recorded.')
    assert clean.duration == 120  # 640 + 120 is the latest second that can be in it
    found = look(tmp_path, off_first, lost(FOOT, 700, 5), lost(CHEST, 900, 95), **options)
    assert (found.headline, found.device) == (f'{FOOT} lost tracking for 5 seconds around the time you recorded.', FOOT)
    assert found.lines[0] == 'That was at 21:11:40.' and found.lines[-2:] == (
        'We cannot tell exactly when the recording began.', SOURCE)
    # Longer than the recording can have lasted. Whether it came back before the end is not known.
    over = look(tmp_path, off_first, lost(FOOT, 750, 30), **options)
    assert over.headline == f'{FOOT} lost tracking around the time you recorded.'
    assert over.lines[0] == 'That was at 21:12:30. It came back after 30 seconds.'
    hidden = look(tmp_path, off_first, lost(FOOT, 700, 5), hidden=True, **options)
    assert hidden.lines[0] == 'We cannot tell exactly when the recording began.'
    second = look(tmp_path, off_first.replace(line(640, f'{FOOT}: {FOOT}: uninitialized -> tracking'),
                                              line(665, f'{FOOT}: {FOOT}: uninitialized -> tracking')), **options)
    assert second.headline == f'{FOOT} was disconnected and had no tracking for 25 seconds around the time you recorded.'
    assert second.lines[0] == 'That began at 21:05:00, before the recording.'
    # The report was saved as the recording ended. That tells it.
    exact = look(tmp_path, off_first, lost(FOOT, 700, 5), **dict(options, data=made.capture(860), notes=made.info(1461, NUMBERED)))
    assert (exact.scope, exact.lines[0].partition('.')[0]) == (RECORDED, 'That was at 21:11:40, 1:40 into the recording')


def test_devices_that_were_on_without_tracking_as_the_recording_began(tmp_path):
    """They may have sent data, so the recording can have begun with them. This was read as nothing lost."""
    options = dict(recording=NUMBERED, data=made.capture(200), notes=made.info(1500, NUMBERED), end=1500.)
    rows = [lost(device, 595, 15) for device in (FOOT, WAIST, CHEST, RIGHT, LEFT)]
    found = look(tmp_path, *rows, **options)
    assert (found.scope, found.headline) == (NEAR, f'{FOOT} had no tracking for 10 seconds around the time you recorded.')
    assert found.lines[0] == 'That began at 21:09:55, before the recording. 4 more devices lost tracking too.'


@pytest.mark.parametrize('quiet', [0, 5, 120])
def test_the_last_minutes_after_a_quiet_time_in_the_log(tmp_path, monkeypatch, quiet):
    """openhouse writes only when something happens. The save itself has no line in the log of some test builds."""
    recording = name(2000, True)
    options = dict(recording=recording, data=made.capture(200), notes=made.info(2001, recording), end=2000. - quiet)
    found = look(tmp_path, lost(FOOT, 1500, 90), lost(WAIST, 1850, 2), **options)
    assert (found.device, found.scope, found.duration) == (WAIST, first_look.MINUTES, 200)
    assert look(tmp_path, lost(FOOT, 1500, 90), **options).headline == (
        'A long tracking interruption is not in this recording. It happened at 21:25-21:26. The recording covers 21:30-21:33.')
    monkeypatch.setattr(first_look, 'SCAN_S', -1)
    late = []
    path = made.report(tmp_path / 'slow.zip', session(lost(FOOT, 1500, 90), until=options.pop('end')), **options)
    assert first_look.read(path, late=late).scope == SESSION and late


@pytest.mark.parametrize('recording,seconds,saved_at,until,rows,placed', [
    (NUMBERED, 120, 721, 720, '', True),
    (NUMBERED, 120, 4000, 4000, '', True),                   # saved much later
    (NUMBERED, 120, 760, 760, all_off(300, 640), False),     # no device was on at first
    (NUMBERED, 120, 721, 720, all_off(300, 601), True),      # but it was measured up to the save
    (NUMBERED, 900, 721, 720, '', False),                    # longer than the time until the save: something is wrong
    (name(2000, True), 200, 2001, 1990, '', True),
    (name(2000, True), 200, 5000, 5000, '', True),
    (name(2000, True), 200, 5000, 5000, all_off(1950), False),
    (name(2000, True), 200, 2001, 1700, '', False),          # the log has nothing about these minutes
])
def test_the_first_look_and_the_report_place_a_recording_alike(tmp_path, recording, seconds, saved_at, until, rows, placed):
    text, notes = session(rows, until=until), made.info(saved_at, recording)
    path = made.report(tmp_path / 'a.zip', text, recording=recording, data=made.capture(seconds), notes=notes)
    found = first_look.read(path)
    log, info, cache = (tmp_path / each for each in ('openhouse.txt', 'info.txt', 'cache.npz'))
    log.write_text(text, encoding='utf-8')
    info.write_text(notes, encoding='utf-8')
    np.savez(cache, info=json.dumps(dict(recording=recording[:-6], capture_start=100.)), elapsed=float(seconds))
    section = driver_log.breakdown(driver_log.log_rows(log, False))
    log_stretch.place_recording(section, log, cache, replay.Inputs(tmp_path / recording, None, openhouse_log=log, info=info))
    assert ('recording_window' in section) == placed == (found is not None and found.scope in (RECORDED, first_look.MINUTES))
    if placed:
        window = section['recording_window']
        assert found.duration == pytest.approx(window['end_s'] - window['start_s']) == seconds
        with ZipFile(path) as archive:
            member = first_look._read_log(first_look.zipfile.Path(archive, first_look.LOGS[0]))
        assert first_look._window(member, recording, lambda: (float(seconds), False), notes.encode())[:2] == (
            window['start_s'], window['end_s'])


@pytest.mark.parametrize('recording', [NUMBERED, name(720, True)])
def test_a_slow_pc_changes_only_the_first_answer(tmp_path, monkeypatch, recording):
    """The same file has one answer. While the time was too short to measure the recording, the first one says so."""
    rows = lost(FOOT, 450, 95), lost(CHEST, 500, 9)
    options = dict(recording=recording, data=made.capture(120), notes=made.info(721, recording))
    path = made.report(tmp_path / 'a.zip', session(*rows), **options)
    quick = []
    whole = first_look.read(path, late=quick)
    assert quick == [] and whole.headline == (
        'A long tracking interruption is not in this recording. It happened at 21:07-21:09. The recording covers 21:10-21:12.')
    monkeypatch.setattr(first_look, 'SCAN_S', -1)
    first = first_look.read(path, late=quick)
    assert quick == [True] and first.scope in (SINCE, SESSION) and first.lines[-2:] == (first_look.STILL, SOURCE)
    assert first_look.read(path) == whole  # without a list, however long it takes


def test_the_log_of_another_steamvr_run_is_not_used(tmp_path):
    later = session(lost(FOOT, 5, 9), until=100).replace('2000-01-02 21', '2000-01-03 09')
    earlier = session(lost(WAIST, 700, 3))
    options = dict(recording='recording-20000102-211000.lhraw', data=made.capture(300))
    path = made.report(tmp_path / 'a.zip', later, previous=earlier, **options)
    assert first_look.read(path).device == WAIST
    assert first_look.read(made.report(tmp_path / 'b.zip', later, **options)) is None
    # A longer name that ends the same way is another recording.
    other = session(MINUTES.replace('recording-2000', 'my-recording-2000').replace('211000', '101000'), lost(FOOT, 700, 3))
    assert first_look.read(made.report(tmp_path / 'c.zip', other, recording='recording-20000102-101000.lhraw')) is None


def test_last_minutes_of_the_run_before_a_restart(tmp_path):
    """Saved, and SteamVR restarted at once. The report was saved much later, and holds the newest recording."""
    recording = name(570, True)  # 21:09:30
    text = (line(620, 'openhouse 1.0.5-abcdef1: liblh session started (live USB)') + state(625, FOOT, 'uninitialized -> tracking')
            + lost(FOOT, 700, 95) + line(3000, 'light mode LH2'))
    options = dict(recording=recording, notes=made.info(3000, recording))
    for data in (made.capture(200), b'damaged'):
        assert first_look.read(made.report(tmp_path / 'a.zip', text, data=data, **options)) is None
        before = first_look.read(made.report(tmp_path / 'b.zip', text, previous=session(lost(WAIST, 500, 9), until=575.),
                                             data=data, **options))
        assert before.device == WAIST


@pytest.mark.parametrize('rows', [
    (lost(FOOT, 700, 95), lost(WAIST, 800, 1), lost(CHEST, 100, 200)), (lost(CHEST, 100, 200),), (),
    (line(700, f'{FOOT}: {FOOT} disconnected'),), (state(100, FOOT, 'coasting -> lost'),),
    (state(700, FOOT, 'coasting -> lost'),), (off(FOOT, 500, 200), off(WAIST, 700, 50), lost(CHEST, 550, 100)),
    (state(8, SPARE, 'disconnected -> uninitialized'),), (off(FOOT, 700, 300),), (lost(FOOT, 1190, 40),)])
def test_hidden_ids_show_no_id_and_no_time_of_day(tmp_path, rows):
    found = look(tmp_path, MINUTES, *rows, hidden=True)
    text = ' '.join((found.headline, *found.lines, *found.more))
    assert 'LHR' not in text and 'ABCDEF' not in text and not re.search(r'(?<![+\d])2[0-9]:\d\d', text) and found.device == ''
    assert look(tmp_path, MINUTES, *rows).events == found.events


def test_hidden_ids_still_name_a_controller(tmp_path):
    found = look(tmp_path, MINUTES, lost(LEFT, 700, 3), hidden=True)
    assert found.headline == 'Your left controller lost tracking for 3 seconds while you recorded.'
    assert found.lines[0] == 'That was 1:40 into the recording.'
    assert look(tmp_path, MINUTES, lost(FOOT, 700, 3), hidden=True).headline == (
        'One device lost tracking for 3 seconds while you recorded.')


def test_two_right_controllers_keep_their_ids(tmp_path):
    notes = made.info() + f'  {SPARE} controller Knuckles Right: connected, tracking\n'
    assert look(tmp_path, MINUTES, lost(RIGHT, 700, 3), notes=notes).headline.startswith(RIGHT)


def test_a_damaged_log_counts_up_to_the_damage(tmp_path):
    text = session(MINUTES, lost(FOOT, 700, 3), *(line(1300 + i, f'filler {random.Random(i).random()}') for i in range(4000)),
                   lost(WAIST, 5400, 9), until=5500)
    path = made.report(tmp_path / 'a.zip', text)
    with ZipFile(path) as archive:
        member = archive.getinfo('logs/openhouse.txt')
        at = member.header_offset + 30 + len(member.filename) + member.compress_size * 9 // 10
    data = bytearray(path.read_bytes())
    data[at:at + 40] = bytes(40)
    path.write_bytes(data)
    found = first_look.read(path)
    assert found.device == FOOT and found.lines[-2:] == (first_look.DAMAGED, SOURCE)


def test_a_damaged_info_file_does_not_matter(tmp_path):
    path = made.report(tmp_path / 'a.zip', session(MINUTES, lost(RIGHT, 700, 3)))
    data = path.read_bytes()
    with ZipFile(path) as archive:
        member = archive.getinfo('info.txt')
    at = member.header_offset + 30 + len(member.filename)
    path.write_bytes(data[:at] + b'\xff' * 20 + data[at + 20:])
    assert first_look.read(path).device == RIGHT


def test_any_damage_gives_an_answer_or_none(tmp_path):
    options = dict(previous=session(lost(WAIST, 800, 2)), driver=made.driver_log((5, f'{FOOT}: coasting -> lost')))
    whole = made.report(tmp_path / 'a.zip', session(MINUTES, lost(FOOT, 700, 3)), **options).read_bytes()
    dice, path = random.Random(7), tmp_path / 'b.zip'
    for i in range(300):
        data = bytearray(whole)
        for _ in range(dice.choice((1, 3, 20))):
            data[dice.randrange(len(data))] = dice.randrange(256)
        path.write_bytes(data[:dice.randrange(len(data))] if i % 5 == 0 else data)
        found = first_look.read(path)
        assert found is None or found.headline


@pytest.mark.parametrize('text', ['', '\n', 'no time here\n', '2000-01-02 21:00:00.000 [INFO] nothing about a device\n',
                                  '9999-99-99 99:99:99 x\n', '{' * 5000])
def test_a_log_that_says_nothing_gives_no_first_look(tmp_path, text):
    assert first_look.read(made.report(tmp_path / 'a.zip', text)) is None


def test_reports_that_have_no_first_look(tmp_path, monkeypatch):
    text = session(MINUTES, lost(FOOT, 700, 3))
    cut = made.info() + 'trimmed from ' + 'a' * 64 + ' at 1.000000 to 5.000000 s.\n'
    assert first_look.read(made.report(tmp_path / 'cut.zip', text, notes=cut)) is None
    assert first_look.read(made.report(tmp_path / 'two.zip', text, extra={'recording/other.lhraw': 'x'})) is None
    assert first_look.read(made.report(tmp_path / 'none.zip')) is None
    assert first_look.read(tmp_path / 'absent.zip') is None and first_look.read(tmp_path / 'notes.txt') is None
    (tmp_path / 'text.zip').write_text('not a zip')
    assert first_look.read(tmp_path / 'text.zip') is None
    monkeypatch.setattr(first_look, 'LOG_BYTES', 10)
    assert first_look.read(made.report(tmp_path / 'large.zip', text)) is None
    assert first_look.read('//server/share/openhouse-report.zip') is None


def test_a_repacked_report_keeps_the_recording_name(tmp_path):
    found = look(tmp_path, MINUTES, lost(FOOT, 700, 3), recording='dance.lhraw', notes=made.info(recording=name(600)))
    assert found.scope == RECORDED and found.device == FOOT


def test_the_events_beside_a_loose_recording(tmp_path):
    recording = tmp_path / name(600)
    recording.write_bytes(made.capture(120))
    assert first_look.read(recording) is None  # nothing beside it
    rows = [(0, f'{FOOT}: uninitialized -> tracking'), (20, f'{FOOT}: coasting -> lost'), (26, f'{FOOT}: lost -> tracking'),
            (10, f'{WAIST}: uninitialized -> tracking'), (50, 'room solve: 5 keyframes')]
    beside = tmp_path / (recording.stem + '.driver.jsonl.gz')
    beside.write_bytes(made.driver_log(*rows))
    found = first_look.read(recording)
    assert found.headline == f'{FOOT} lost tracking for 6 seconds while you recorded.'
    assert found.lines == ('That was 0:20 into the recording.', SOURCE) and found.duration == 120 and found.events == ((20, 26, True),)
    assert first_look.read([recording, tmp_path / 'roommap.json']) == found
    assert first_look.read(replay.Inputs(recording, tmp_path / 'roommap.json')) == found
    # The first change of a device tells its state before the log began. This one was lost from the start.
    beside.write_bytes(made.driver_log(*rows[:3], (30, f'{WAIST}: lost -> tracking'), (31, f'{CHEST}: tracking -> coasting')))
    early = first_look.read(recording)
    assert early.headline == f'{WAIST} had no tracking for the first 30 seconds of the recording.'
    assert early.lines[0] == 'That began before the recording. 1 more device lost tracking too.'
    beside.write_bytes(made.driver_log(*rows))
    # A cut-off log, damage in the middle and one that is too long to read within seconds.
    whole = beside.read_bytes()
    beside.write_bytes(whole[:-30])
    assert first_look.read(recording).lines[-2] == first_look.DAMAGED
    beside.write_bytes(b'')
    assert first_look.read(recording) is None
    beside.write_bytes(gzip.compress(b'{"t": 1e99}\n{"t": "x"}\nnull\n[]\n' + b'[' * 100000 + b'\n'))
    assert first_look.read(recording) is None


def test_a_driver_log_that_starts_before_its_recording(tmp_path):
    """openhouse opens the log at once. The recording begins with the first device that is on."""
    recording = tmp_path / name(600)
    recording.write_bytes(made.capture(123))
    beside = tmp_path / (recording.stem + '.driver.jsonl.gz')
    rows = [(1, f'{FOOT}: uninitialized -> tracking'), (205, f'{FOOT}: coasting -> lost'), (209, f'{FOOT}: lost -> tracking')]
    beside.write_bytes(made.driver_log(*rows, seconds=218, zero=ZERO - 95))
    found = first_look.read(recording)
    assert found.headline == f'{FOOT} lost tracking for 4 seconds while you recorded.' and found.duration == 123
    assert found.lines[0] == 'That was 1:50 into the recording.' and found.events == ((110, 114, True),)
    inside = made.report(tmp_path / 'a.zip', recording=recording.name, data=gzip.compress(recording.read_bytes()),
                         driver=beside.read_bytes())
    assert first_look.read(inside) == found
    data = bytearray(inside.read_bytes())  # a recording with a password
    data[6] |= 1
    data[data.index(b'PK\x01\x02') + 8] |= 1
    inside.write_bytes(data)
    assert first_look.read(inside).lines == (SOURCE,)
    # Before the recording it does not count.
    beside.write_bytes(made.driver_log((1, f'{FOOT}: uninitialized -> tracking'), (20, f'{FOOT}: coasting -> lost'),
                                       (30, f'{FOOT}: lost -> tracking'), seconds=218, zero=ZERO - 95))
    assert first_look.read(recording).headline == 'No device lost tracking while you recorded.'
    # When the start of the recording is not known, or lies on another clock, the place in it is left out.
    beside.write_bytes(made.driver_log(*rows, seconds=218, zero=ZERO - 95))
    whole = recording.read_bytes()
    for data in (b'not a recording', b'', whole[:12]):
        recording.write_bytes(data)
        unplaced = first_look.read(recording)
        assert unplaced.headline == found.headline and unplaced.lines == (SOURCE,)
    recording.write_bytes(whole)
    beside.write_bytes(made.driver_log(*rows, seconds=218, zero=9 * ZERO))
    assert first_look.read(recording).lines == (SOURCE,)


def test_the_first_change_tells_whether_a_disconnected_device_had_tracked(tmp_path):
    recording = tmp_path / name(600)
    recording.write_bytes(made.capture(120))
    beside = tmp_path / (recording.stem + '.driver.jsonl.gz')
    back = (f'{FOOT} disconnected', f'{FOOT}: tracking -> uninitialized', f'{FOOT}: uninitialized -> tracking')
    beside.write_bytes(made.driver_log(*zip((20, 26, 30), back)))
    assert first_look.read(recording).headline == f'{FOOT} disconnected while you recorded and had no tracking for 10 seconds.'
    beside.write_bytes(made.driver_log((60, f'{FOOT}: uninitialized -> tracking')))
    assert first_look.read(recording).headline == f'{FOOT} started tracking only 1:00 into the recording.'
    # The log begins 2 seconds after the recording.
    beside.write_bytes(made.driver_log((28, f'{FOOT}: lost -> tracking'), zero=ZERO + 2))
    assert first_look.read(recording).headline == f'{FOOT} had no tracking for the first 30 seconds of the recording.'


def test_a_zip_without_a_session_log_uses_the_events(tmp_path):
    driver = made.driver_log((1, f'{FOOT}: uninitialized -> tracking'), (20, f'{RIGHT}: coasting -> lost'),
                             (23, f'{RIGHT}: lost -> tracking'))
    found = first_look.read(made.report(tmp_path / 'a.zip', driver=driver))
    assert found.headline == 'Your right controller lost tracking for 3 seconds while you recorded.'


def test_a_long_driver_log_stops_in_time_and_says_so(tmp_path, monkeypatch):
    recording = tmp_path / name(600)
    recording.write_bytes(made.capture(1))
    beside = tmp_path / (recording.stem + '.driver.jsonl.gz')
    beside.write_bytes(made.driver_log((1, f'{FOOT}: uninitialized -> tracking'), (2, f'{FOOT}: coasting -> lost'),
                                       (3, f'{FOOT}: lost -> tracking'), seconds=60000))
    whole = first_look.read(recording)
    monkeypatch.setattr(first_look, 'EVENTS_S', -1)
    late = []
    found = first_look.read(recording, late=late)
    assert found.device == FOOT and 0 < found.duration < 60000 and late == [True]
    minutes, seconds = divmod(round(found.duration), 60)
    assert found.lines[-3].startswith(f'This covers only the first {minutes}:{seconds:02} of the recording.')
    assert found.lines[-2] == first_look.STILL
    assert first_look.read(recording) == whole and whole.duration == 60000 and whole.lines[-1:] == (SOURCE,)
    beside.write_bytes(made.driver_log((1, f'{FOOT}: uninitialized -> tracking'), (2, f'{FOOT}: coasting -> lost'),
                                       (50000, f'{FOOT}: lost -> tracking'), seconds=60000))
    inside = first_look.read(recording, late=[])
    assert inside.headline == f'{FOOT} lost tracking while you recorded. We cannot tell for how long.'


@pytest.mark.parametrize('case', ['log', 'recording', 'events'])
def test_cancel_stops_the_reading(tmp_path, case):
    if case == 'events':
        source = tmp_path / name(600)  # without the recording itself, which looks at Cancel too
        (tmp_path / (source.stem + '.driver.jsonl.gz')).write_bytes(made.driver_log())
    else:
        text = session(*(() if case == 'recording' else (MINUTES,)))
        source = made.report(tmp_path / 'a.zip', text)
    calls = []

    def cancel():
        calls.append(1)
        return case != 'recording' or len(calls) > 1  # the log has one look at Cancel for so few lines

    token = replay.worker_cancel.set(cancel)
    try:
        with pytest.raises(replay.RunCancelled):
            first_look.read(source)
    finally:
        replay.worker_cancel.reset(token)


def test_nothing_is_unpacked_or_started(tmp_path, monkeypatch):
    path = made.report(tmp_path / 'a.zip', session(MINUTES, lost(FOOT, 700, 3)), room='x')

    def refuse(*args, **kwargs):
        raise AssertionError('The first look needs neither SteamVR nor the replay tool.')

    for item in ('_vrserver_running', '_new_scratch', 'find_lhtool', '_run_session', 'live_driver_build'):
        monkeypatch.setattr(replay, item, refuse)
    before = sorted(tmp_path.rglob('*'))
    assert first_look.read(path).device == FOOT
    assert sorted(tmp_path.rglob('*')) == before
    assert log_stretch.STARTED in MINUTES and ZIP_STORED == 0


@pytest.mark.parametrize('case', ['cut', 'half', 'stopped', 'dead'])
def test_a_log_that_was_not_read_to_its_end_never_gives_a_plain_all_clear(tmp_path, monkeypatch, case):
    """The headline is what a player reads, and all that Home shows. So the limit is in it."""
    recording = tmp_path / name(600)
    recording.write_bytes(made.capture(1))
    beside = tmp_path / (recording.stem + '.driver.jsonl.gz')
    rows = [(1, f'{FOOT}: uninitialized -> tracking')]
    if case == 'dead':  # another way to say it, for a device that was off all the time
        rows += [(0, f'{WAIST}: tracking -> disconnected')]
    beside.write_bytes(made.driver_log(*rows, seconds=60000))
    plain = 'No device lost tracking while you recorded.'
    if case != 'dead':
        assert first_look.read(recording).headline == plain
    whole = beside.read_bytes()
    if case in ('cut', 'half'):
        beside.write_bytes(whole[:-30] if case == 'cut' else whole[:len(whole) // 2])
    else:
        monkeypatch.setattr(first_look, 'EVENTS_S', -1)
    found = first_look.read(recording, late=[])
    if case in ('cut', 'half'):
        assert found.headline == 'No device lost tracking in the part of the log that could be read.'
        assert found.lines[-2] == first_look.DAMAGED
    elif case == 'stopped':
        minutes, seconds = divmod(round(found.duration), 60)
        assert found.headline == f'No device lost tracking in the first {minutes}:{seconds:02} of the recording.'
        assert found.lines[-3].startswith('This covers only the first ')
    else:
        assert plain[9:] not in found.headline


def test_a_damaged_session_log_says_so_in_the_headline(tmp_path):
    text = session(MINUTES, *(line(700 + i, f'filler {random.Random(i).random()}') for i in range(400)), until=5500)
    path = made.report(tmp_path / 'a.zip', text)
    whole = first_look.read(path)
    assert whole.headline == 'No device lost tracking while you recorded.'
    with ZipFile(path) as archive:
        member = archive.getinfo('logs/openhouse.txt')
        at = member.header_offset + 30 + len(member.filename) + member.compress_size * 9 // 10
    data = bytearray(path.read_bytes())
    data[at:at + 40] = bytes(40)
    path.write_bytes(data)
    assert first_look.read(path).headline == 'No device lost tracking in the part of the log that could be read.'


def test_a_log_with_endless_changes_is_read_up_to_a_limit(tmp_path, monkeypatch):
    monkeypatch.setattr(first_look, 'MOST_EVENTS', 200)
    flips = [lost(FOOT, 650 + i, .2) for i in range(400)]
    found = look(tmp_path, MINUTES, *flips, data=made.capture(600))
    assert found.lines[-2] == first_look.DAMAGED and 0 < len(found.events) < 100
    recording = tmp_path / name(600)
    recording.write_bytes(made.capture(1))
    beside = tmp_path / (recording.stem + '.driver.jsonl.gz')
    rows = [(i / 2, f"{FOOT}: {'lost -> tracking' if i % 2 else 'tracking -> lost'}") for i in range(1, 40000)]
    beside.write_bytes(made.driver_log(*rows, seconds=60000))
    found = first_look.read(recording)
    assert found.duration < 60000 and found.lines[-2].startswith('This covers only the first ')
    # Cancel works in the part after the reading too.
    calls = []
    monkeypatch.setattr(first_look, '_event_lines', lambda *args: ([b'{"t":1,"event":"x -> y"}'] * 5000, [b'{"t":1}', b'{"t":2}'], ''))
    token = replay.worker_cancel.set(lambda: calls.append(1) or len(calls) > 2)
    try:
        with pytest.raises(replay.RunCancelled):
            first_look._read_events(None, None)
    finally:
        replay.worker_cancel.reset(token)
