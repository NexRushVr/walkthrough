"""Clock times of moments in a recording: only when the name, the file and this PC's clock agree."""

from datetime import datetime, timedelta
import os
from zipfile import ZIP_DEFLATED, ZIP_LZMA, ZipFile

import pytest

from walkthrough import catalog, moment, replay

SAVED = datetime(2026, 5, 6, 21, 46, 8)
LAST = 'recording-20260506-214608-last'
SESSION = 'recording-20260506-214608'
PART = timedelta(milliseconds=300)  # Windows notes parts of a second


@pytest.fixture(autouse=True)
def one_zone(monkeypatch):
    monkeypatch.setattr(moment, 'local_offset', lambda t: timedelta(hours=2))


@pytest.fixture
def written(monkeypatch):
    """Set what Windows says about a recording: finished and made."""
    def set_times(finished, born, part=PART):
        monkeypatch.setattr(moment, '_file_times', lambda path: (finished + part, born and born + part))
    return set_times


def read(tmp_path, name, duration, **options):
    path = tmp_path / f'{name}.lhraw'
    path.write_bytes(b'')
    return moment.read(path, name, duration, **options)


ON = 'devices:\n  LHR-ABCDEF01 tracker Left foot: disconnected, not tracking\n  LHR-ABCDEF02 hmd Head: connected, tracking\n'
OFF = 'devices:\n  LHR-ABCDEF01 tracker Left foot: disconnected, not tracking\n'


def report(tmp_path, saved, finished, devices=ON, part=PART):
    """A bug report whose text says when it was saved, and when Windows says it was written."""
    path = tmp_path / 'report.zip'
    saved = f'saved {saved:%Y-%m-%d %H:%M:%S}\n' if saved else ''
    with ZipFile(path, 'w') as archive:
        archive.writestr('info.txt', f'openhouse 1.0.5\n{saved}recording: anything\n\n{devices}\nreceivers:\n')
    os.utime(path, ((finished + part).timestamp(),) * 2)
    return path


@pytest.mark.parametrize('name, expected', [
    ('recording-20260506-214608.lhraw', '2026-05-06T21:46:08'),
    ('recording-20260506-214608-last.lhraw', '2026-05-06T21:41:08'),
    ('recording-20260506-214608-last.lhraw.gz', '2026-05-06T21:41:08'),
    ('recording-20260506-214608-123456789012.lhraw', '2026-05-06T21:46:08'),  # some builds add a number
    ('recording-20260506-214608-last (1).lhraw', None),
    ('recording-20260506-214608-dance.lhraw', None),
    ('recording-20260541-214608.lhraw', None),
    ('dance.lhraw', None),
])
def test_time_from_the_name(name, expected):
    assert catalog.capture_time(name, 300.) == expected


def test_last_minutes_end_at_the_save(tmp_path):
    clock = moment.read(report(tmp_path, SAVED + timedelta(seconds=1), SAVED + timedelta(seconds=9)), LAST, 298.)
    assert clock.time(298.) == '21:46:08' and clock.time(0.) == '21:41:10'
    assert clock.when(120.) == 'at 21:43:10, about 3 minutes before you saved'
    assert [clock.before(t) for t in (0., 230., 297.2, 298., 299.)] == [
        'about 5 minutes before you saved', '68 seconds before you saved', *['just before you saved'] * 3]


@pytest.mark.parametrize('saved, finished, devices, start, before', [
    (1, timedelta(hours=-3), ON, False, True),   # made on a PC in another time zone
    (1, timedelta(minutes=30), ON, False, True),  # half-hour zones exist
    (1, timedelta(days=2), ON, False, True),     # downloaded: nothing confirms its clock
    (1, timedelta(seconds=40), OFF, False, False),  # everything was off, so the data ended some time before the save
    (3600, timedelta(hours=1), ON, False, False),   # a report from another time
    (None, timedelta(seconds=40), ON, False, False),
])
def test_doubt_about_the_last_minutes(tmp_path, saved, finished, devices, start, before):
    path = report(tmp_path, saved and SAVED + timedelta(seconds=saved), SAVED + finished, devices)
    clock = moment.read(path, LAST, 298.)
    assert (clock.start is not None) == start and clock.time(10.) == ''
    assert clock.when(118.) == ('about 3 minutes before it was saved' if before else '') and bool(clock) == before


def test_unpacked_report_has_no_clock_time(tmp_path):
    """A zip keeps some PC's local time in whole seconds, and Windows writes it back as if it were this PC's."""
    finished = SAVED + timedelta(seconds=6)
    clock = moment.read(report(tmp_path, SAVED, finished, part=timedelta()), LAST, 298.)
    assert clock.start is None and clock.when(118.) == 'about 3 minutes before it was saved'
    assert moment.read(report(tmp_path, SAVED, finished), LAST, 298.).start
    saved = SAVED + timedelta(seconds=301)
    assert not moment.read(report(tmp_path, saved, saved, part=timedelta()), SESSION, 300.)
    assert moment.read(report(tmp_path, saved, saved), SESSION, 300.)


@pytest.mark.parametrize('part', [timedelta(), PART])
@pytest.mark.parametrize('minutes', [4, 9])
def test_unpacked_session_has_no_clock_time(tmp_path, written, minutes, part):
    """Windows Explorer gives an unpacked file one time for both: the end of the recording."""
    end = SAVED + timedelta(minutes=minutes)
    written(end, end, part)
    assert not read(tmp_path, SESSION, minutes * 60.)
    written(end, SAVED, part)
    assert bool(read(tmp_path, SESSION, minutes * 60.)) == bool(part)  # whole seconds, as on a memory stick


def test_loose_last_minutes_say_nothing(tmp_path, written):
    """No list of devices comes with it, so nobody knows whether one was still on when it was saved."""
    written(SAVED, SAVED)
    assert not read(tmp_path, LAST, 300.)


def test_session_starts_at_its_name(tmp_path, written):
    written(SAVED + timedelta(seconds=1801), SAVED)
    clock = read(tmp_path, SESSION, 1800.)
    assert clock.when(60.25) == 'at 21:47:08'  # its end says nothing about a problem


@pytest.mark.parametrize('finished, born', [
    (305, timedelta()),           # 5 seconds are missing at one end: devices that were off, for example
    (3900, timedelta()),          # another time zone, or changed later
    (300, timedelta(hours=1)),    # copied, or unpacked by a tool that keeps only the time of the last change
    (300, None),
])
def test_doubt_about_a_session(tmp_path, written, finished, born):
    written(SAVED + timedelta(seconds=finished), None if born is None else SAVED + born)
    clock = read(tmp_path, SESSION, 300.)
    assert not clock and clock.when(120.) == ''


def test_file_that_is_gone_has_no_clock_time(tmp_path):
    assert moment.read(tmp_path / 'gone.lhraw', LAST, 300.).start is None
    assert not moment.read(None, SESSION, 300.)


def test_loose_file_on_this_pc(tmp_path):
    """The real file times, without a stand-in."""
    now = datetime.now()
    name = f'recording-{now:%Y%m%d-%H%M%S}'
    path = tmp_path / f'{name}.lhraw'
    path.write_bytes(b'')
    os.utime(path, (now.timestamp() + 60,) * 2)
    clock = moment.read(path, name, 60.)
    if moment._file_times(path)[1] is None:
        assert clock.start is None  # this system does not keep when a file was made
    else:
        assert clock.time(0.) == f'{now:%H:%M:%S}'
    pair = replay.Inputs(path, tmp_path / 'roommap.json')
    assert moment.read(pair, name, 60.) == clock


def test_report_of_a_session(tmp_path):
    """Saved when the recording stopped. A report saved by hand much later says nothing about its end."""
    path = report(tmp_path, SAVED + timedelta(seconds=301), SAVED + timedelta(seconds=330))
    clock = moment.read(path, SESSION, 300.)
    assert clock.when(0.) == 'at 21:46:08' and not clock.saved
    path = report(tmp_path, SAVED + timedelta(seconds=305), SAVED + timedelta(seconds=330))
    assert not moment.read(path, SESSION, 300.)  # 5 seconds are missing at one end
    path = report(tmp_path, SAVED + timedelta(hours=1), SAVED + timedelta(hours=1))
    assert not moment.read(path, SESSION, 300.)


def test_damaged_or_plain_zip(tmp_path):
    path = tmp_path / 'report.zip'
    path.write_bytes(b'not a zip')
    assert moment.read(path, LAST, 298.).start is None
    with ZipFile(path, 'w') as archive:
        archive.writestr('other.txt', '')
    assert moment.read(path, LAST, 298.).start is None


@pytest.mark.parametrize('packing', [ZIP_DEFLATED, ZIP_LZMA])
def test_damaged_text_in_a_report(tmp_path, packing):
    """Every damaged byte of the packed text: no time of day, and never an error that stops the report from opening."""
    path = tmp_path / 'report.zip'
    note = f'openhouse 1.0.5\nsaved {SAVED}\n\n{ON}'.encode()
    with ZipFile(path, 'w', packing) as archive:
        archive.writestr('info.txt', note)
        size = archive.getinfo('info.txt').compress_size
    data = path.read_bytes()
    first = 30 + len('info.txt') + (9 if packing == ZIP_LZMA else 0)  # behind the header and the LZMA settings
    for i in range(first, 30 + len('info.txt') + size):
        path.write_bytes(data[:i] + bytes([data[i] ^ 0xff]) + data[i+1:])
        assert moment.read(path, LAST, 298.).start is None


def test_cut_off_recording(tmp_path, written):
    path = report(tmp_path, SAVED, SAVED)
    assert not moment.read(path, LAST, 200., cut_off=True)  # its last report is not the moment of saving
    written(SAVED + timedelta(seconds=300), SAVED)
    assert read(tmp_path, SESSION, 299., cut_off=True).time(0.) == '21:46:08'
    assert not read(tmp_path, SESSION, 200., cut_off=True)


def test_impossible_length(tmp_path):
    for duration in (0., -1., float('nan'), 1e14):
        assert not moment.read(report(tmp_path, SAVED, SAVED), LAST, duration)


@pytest.mark.parametrize('hour, known', [(1, False), (2, False), (4, False), (5, False), (7, True)])
def test_change_to_winter_time(tmp_path, monkeypatch, hour, known):
    change = datetime(2026, 5, 6, 2)
    monkeypatch.setattr(moment, 'local_offset', lambda t: timedelta(hours=2 if t < change else 1))
    saved = datetime(2026, 5, 6, hour, 1)
    clock = moment.read(report(tmp_path, saved, saved), f'recording-{saved:%Y%m%d-%H%M%S}-last', 300.)
    assert (clock.start is not None) == known and clock.saved


def test_this_pc_answers_for_its_zone(monkeypatch):
    monkeypatch.undo()
    assert isinstance(moment.local_offset(datetime(2026, 5, 6)), timedelta)
    assert not moment._steady(datetime.min, datetime.min)  # Windows has no answer for such a year


def clock(start, duration=300.):
    return moment.Clock(duration, start)


@pytest.mark.parametrize('typed, expected', [
    ('21:43:12', (122., True)), (' 21:43 ', (110., False)), ('21.43.12', (122., True)),
    ('9:43', (110., False)), ('9:43 pm', (110., False)), ('9:43:12 P.M.', (122., True)),
    ('21:41', (0., False)),  # the recording starts within that minute
    ('21:41:10', (0., True)), ('21:46:10', (300., True)),
])
def test_typed_time(typed, expected):
    assert clock(datetime(2026, 5, 6, 21, 41, 10)).find(typed) == expected


def test_end_of_a_typed_minute():
    some = clock(datetime(2026, 5, 6, 21, 41, 12, 250000))
    assert some.minute_end(some.find('21:43')[0]) == 167.75
    assert some.minute_end(some.find('21:41')[0]) == 47.75  # the recording starts within that minute


@pytest.mark.parametrize('typed', ['', '43', '21:43:', '25:00', '21:60', '13:00 pm', '0:10 am', 'yesterday', '21:43:12:01'])
def test_unreadable_time(typed):
    with pytest.raises(ValueError, match='^Type a time like 21:43 or 21:43:12.$'):
        clock(datetime(2026, 5, 6, 21, 41, 10)).find(typed)


@pytest.mark.parametrize('typed', ['21:40', '21:47', '9:43 am', '21:41:05'])
def test_time_outside_the_recording(typed):
    with pytest.raises(ValueError, match='It runs from 21:41:10 to 21:46:10.'):
        clock(datetime(2026, 5, 6, 21, 41, 10)).find(typed)


def test_recording_past_midnight():
    late = clock(datetime(2026, 5, 6, 23, 58))
    assert late.time(150.) == '00:00:30'
    assert late.find('0:00:30') == (150., True) and late.find('12:01 am') == late.find('12:01') == (180., False)
    assert late.find('23:58') == (0., False)
