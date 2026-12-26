"""The room and its origin base station: what the replay and the driver's own messages say."""
import gzip
import json
import re
import struct
from types import SimpleNamespace
import zipfile

import pytest

from test_cli import check_links, run_cli
from test_privacy import check_files
from walkthrough import anonymize, driver_log, extract, findings, replay, room_origin, video_tracking

A, B, C, D, E = 0x12345678, 0xABCDEF01, 0x11223344, 0x1A2B3C4D, 0xDEADBEEF
OLD, NEW = 'steamvr-1600000000', 'room-1700000000'


def base(serial, x=0., *, origin=False, **extra):
    return dict(serial=serial, origin=origin, observations=1 if origin else 2000,
                pose=dict(position=[x, 0. if origin else 2., 0.], orientation=[1, 0, 0, 0]), **extra)


def room(name, *bases, source='lh', updated=0.):
    return dict(id=name, source=source, updated=updated, bases=list(bases))


def two_rooms():
    """A large room from long ago with stations that are gone, and the small room in use."""
    return dict(rooms=[room(OLD, base(A, origin=True), base(B, 1), base(C, 2), base(D, 3), base(E, 4), source='steamvr'),
                       room(NEW, base(B, origin=True), base(C, 2))],
                bluetooth=[dict(serial=serial) for serial in (A, B, C, D, E)])


def event(text, t=10.):
    return json.dumps({'event': text, 'level': 'INFO', 'serial': '', 't': t})


def heard(*stations):
    return [json.dumps({'t': 10.5, 'base': f'LHB-{serial:08X}', 'channel': str(i)}) for i, serial in enumerate(stations, 1)]


def test_the_room_is_the_one_the_replay_used():
    lines = [event(f'Using room {NEW} (base ABCDEF01)'), *heard(B, C)]
    chosen, channels, _, _ = extract.select_room(two_rooms(), lines)
    assert chosen['id'] == NEW and channels == {B: '1', C: '2'}
    assert [b['serial'] for b in chosen['bases'] if b['origin']] == [B]


def test_an_older_lhtool_that_names_no_room_keeps_the_count():
    chosen, *_ = extract.select_room(two_rooms(), heard(B, C))
    assert chosen['id'] == OLD


@pytest.mark.parametrize('lines,expected', [
    ([f'Using room {OLD} (base ABCDEF01)',
      f'Room {OLD} is stale: origin 12345678 turned 37.9 deg since it was saved; learning a new room',
      f'Created new room {NEW}'], NEW),
    ([f'Created new room {NEW} (no stored room contains base ABCDEF01)'], NEW),
    ([f'Created new room {NEW}', f'Using room {OLD} (base 12345678)'], OLD),   # the last word counts
    (['Created new room room-1800000000 (no stored room contains base ABCDEF01)'], OLD),   # not in the file
    (['A message about the room ' + NEW, 'Imported room ' + NEW + ' (2 bases) from SteamVR'], OLD),
])
def test_the_last_room_message_decides(lines, expected):
    chosen, *_ = extract.select_room(two_rooms(), [*map(event, lines), *heard(B, C)])
    assert chosen['id'] == expected


def test_a_named_room_without_stations_is_not_used():
    rooms = two_rooms()
    rooms['rooms'][1]['bases'] = []
    chosen, *_ = extract.select_room(rooms, [event(f'Created new room {NEW}'), *heard(B, C)])
    assert chosen['id'] == OLD


def test_the_tie_note_for_comparisons_does_not_depend_on_the_room_message():
    rooms = two_rooms()
    rooms['rooms'].append(room('steamvr-1500000000', base(A, origin=True), base(B, 1.5), base(C, 2), base(D, 3),
                               base(E, 4)))
    plain = extract.select_room(rooms, heard(B, C))[3]
    assert plain and plain == extract.select_room(rooms, [event(f'Using room {NEW} (base ABCDEF01)'), *heard(B, C)])[3]


def test_video_overlays_show_the_same_room():
    lines = [event(f'Using room {NEW} (base ABCDEF01)'), *heard(B, C)]
    ids = []
    stations, _ = video_tracking.stations(two_rooms(), [line.encode() for line in lines], station_ids=ids)
    assert ids == [B, C] and [s['label'] for s in stations] == ['Ch 1', 'Ch 2']


@pytest.mark.parametrize('text,expected', [
    # src/runtime/room_map.cpp: Log("Using room " + id + " (base " + Hex(serial) + ")")
    ('Using room steamvr-1600000000 (base ABCDEF01)', 'steamvr-1600000000'),
    ('2000-01-01 00:00:00.000 [INFO] Using room room-1700000000 (base 12345678)', 'room-1700000000'),
    # Log("Created new room " + id + " (no stored room contains base " + Hex(serial) + ")")
    ('Created new room room-1700000000 (no stored room contains base ABCDEF01)', 'room-1700000000'),
    # Log("Created new room " + id), after "Room ... is stale"
    ('Created new room room-1700000000', 'room-1700000000'),
    ('Created new room room-1700000000\r\n', 'room-1700000000'),
    ('Room steamvr-1600000000 is stale: origin 12345678 turned 9.0 deg since it was saved; learning a new room', None),
    ('Imported room steamvr-1600000000 (4 bases) from SteamVR', None),
    ('room steamvr-1600000000: level settled', None),
    ('Using room steamvr-1600000000', None),
])
def test_room_messages_are_read_as_the_driver_writes_them(text, expected):
    assert room_origin.named_room(text) == expected


def test_report_shows_the_stations_of_the_room_the_replay_used(run_cli, tmp_path):
    run, recording, _ = run_cli
    stations = dict(rooms=[room(OLD, base(A, origin=True), base(B, 1), base(C, 2), source='steamvr'),
                           room(NEW, base(A, origin=True))],
                    bluetooth=[dict(serial=serial) for serial in (A, B, C)])
    recording.with_name('roommap.json').write_text(json.dumps(stations), encoding='utf-8')
    tool = recording.with_name('fake_lhtool.py')
    tool.write_text(tool.read_text(encoding='utf-8')
                    + f"print(json.dumps({{'event': 'Using room {NEW} (base 12345678)', 't': 100., 'serial': ''}}))\n",
                    encoding='utf-8')
    assert run(tmp_path / 'report') == 0
    coverage = json.loads((tmp_path / 'report' / 'occlusion_map.json').read_bytes())
    assert list(coverage['bases']) == ['LHB-12345678']


def info_text(name, *rows, settled=True):
    """info.txt as the driver writes it (driver_lighthouse.cpp, ReportSummary)."""
    lines = ['openhouse 1.0.5', f"room {name}, {'settled' if settled else 'not settled'}", '', 'devices:', '',
             'base stations:', *(f'  {row}' for row in rows), '', 'receivers:']
    return '\n'.join(lines) + '\n'


def origin_rows(tmp_path, text, rooms=None):
    (tmp_path / 'info.txt').write_text(text, encoding='utf-8')
    (tmp_path / 'roommap.json').write_text(json.dumps(rooms or two_rooms()), encoding='utf-8')
    return driver_log.origin_keyframes(SimpleNamespace(info=tmp_path / 'info.txt', room=tmp_path / 'roommap.json'))


def test_an_origin_that_was_not_seen_is_not_called_normal(tmp_path):
    text = info_text(OLD, 'LHB-ABCDEF01 channel 2 2.0: seen, learned, locked, 1.7 mm, 2000 keyframes',
                     'LHB-12345678 channel ? 2.0: not seen, learned, 0.0 mm, 1 keyframes', settled=False)
    assert origin_rows(tmp_path, text) == ([], ['LHB-12345678'])
    driver = dict(replay=None, current=None, previous=None, origin_one_keyframe=[], origin_not_seen=['LHB-12345678'])
    for plain in (False, True):
        rows = [f for f, _, _ in findings.summarize(dict(devices={}), {}, dict(bases={}), dict(pairs=[]), driver,
                                                   plain=plain) if f.source == 'Room origin']
        assert [row.state for row in rows] == ['Worth checking' if plain else findings.FINDING]
        assert 'LHB-12345678' in rows[0].observation and 'did not see' in rows[0].observation
        assert 'normal' not in rows[0].observation and 'anchors' not in rows[0].observation
        assert 'Reset room' not in rows[0].test
    page = driver_log.render(dict(driver, recording='capture'))
    assert 'id="origin"' in page and 'did not see the origin base station of this room (LHB-12345678)' in page
    assert 'One keyframe' not in page


def test_only_the_origin_of_the_room_in_use_is_named(tmp_path):
    rows = ('LHB-12345678 channel 1 2.0: seen, learned, 0.0 mm, 1 keyframes',
            'LHB-ABCDEF01 channel 2 2.0: seen, learned, locked, 1.7 mm, 2000 keyframes',
            'LHB-11223344 channel 3 2.0: seen, not placed, 0.0 mm, 0 keyframes')
    assert origin_rows(tmp_path, info_text(OLD, *rows)) == (['LHB-12345678'], [])
    # The same station is an ordinary one in the room in use. Its row there happens to read 0.0 mm, 1 keyframes.
    rows = ('LHB-ABCDEF01 channel 2 2.0: seen, learned, 0.0 mm, 1 keyframes',
            'LHB-12345678 channel 1 2.0: seen, learning, 0.0 mm, 1 keyframes')
    assert origin_rows(tmp_path, info_text(NEW, *rows)) == (['LHB-ABCDEF01'], [])
    assert origin_rows(tmp_path, info_text('(none)', *rows)) == ([], [])
    assert origin_rows(tmp_path, info_text('room-1800000000', *rows)) == ([], [])


def test_a_report_that_names_no_room_still_respects_not_seen(tmp_path):
    assert origin_rows(tmp_path, 'LHB-12345678 channel 1 2.0: seen, 0.0 mm, 1 keyframes') == (['LHB-12345678'], [])
    assert origin_rows(tmp_path, 'LHB-12345678 channel ? 2.0: not seen, learned, 0.0 mm, 1 keyframes') == (
        [], ['LHB-12345678'])


@pytest.mark.parametrize('row,expected', [
    # "  %s channel %s %s: %s%s%s, %.1f mm, %d keyframes" in driver_lighthouse.cpp
    ('  LHB-12345678 channel 3 2.0: seen, learned, locked, 1.7 mm, 22655 keyframes', dict(seen=True, single=False)),
    ('  LHB-12345678 channel 1 2.0: seen, learned, 0.0 mm, 1 keyframes', dict(seen=True, single=True)),
    ('  LHB-12345678 channel ? 2.0: not seen, learned, 0.0 mm, 1 keyframes', dict(seen=False, single=True)),
    ('  LHB-12345678 channel 5 2.0: seen, not placed, 0.0 mm, 0 keyframes', dict(seen=True, single=False)),
    ('  LHB-12345678 channel b 1.0: seen, learning, 12.5 mm, 14 keyframes\r', dict(seen=True, single=False)),
    # "  %s channel %s: %s%s, %.1f mm, %d keyframes": a bug report saved by openhouse-viewer
    ('  LHB-12345678 channel 3: seen, learned, 1.7 mm, 22655 keyframes', dict(seen=True, single=False)),
    ('  LHB-12345678 channel ?: not seen, learned, 0.0 mm, 1 keyframes', dict(seen=False, single=True)),
])
def test_info_rows_are_read_as_the_driver_writes_them(row, expected):
    info = room_origin.read_info(f'room {NEW}, not settled\r\n\r\nbase stations:\r\n{row}\n')
    assert info == dict(room=NEW, settled=False, bases={'LHB-12345678': expected})
    assert room_origin.read_info('room (none), settled\n')['room'] == '(none)'
    assert room_origin.read_info('missing: roommap.json\n') == dict(room=None, settled=None, bases={})


def test_report_from_a_zip_whose_origin_was_not_seen(run_cli, tmp_path):
    run, recording, _ = run_cli
    stations = dict(rooms=[room(OLD, base(B, 1, origin=True), base(A, 2), source='steamvr')])
    archive = tmp_path / 'session.zip'
    with zipfile.ZipFile(archive, 'w') as z:
        z.write(recording, 'recording/' + recording.name)
        z.writestr('config/roommap.json', json.dumps(stations))
        z.writestr('info.txt', info_text(OLD, 'LHB-12345678 channel 1 2.0: seen, learned, locked, 1.7 mm, 2000 keyframes',
                                         'LHB-ABCDEF01 channel ? 2.0: not seen, learned, 0.0 mm, 1 keyframes'))
    out = tmp_path / 'report'
    assert run(out, source=archive) == 0
    data = json.loads((out / 'driver_log.json').read_bytes())
    assert data['origin_one_keyframe'] == [] and data['origin_not_seen'] == ['LHB-ABCDEF01']
    index = (out / 'index.html').read_text(encoding='utf-8')
    assert 'The origin base station of the room your session used (LHB-ABCDEF01) was not seen in that session.' in index
    assert 'anchors the room' not in index and 'is normal' not in index and 'No issue detected' not in room_rows(index)
    check_links(out)


def room_rows(index):
    """The text of the Room origin rows on the report's first page."""
    return ' '.join(re.findall(r'<article><strong[^>]*>Room origin</strong>.*?</article>', index, re.S))


def story(*lines, step=200.):
    """The lines of one log, step seconds apart."""
    told = room_origin.Story()
    for i, line in enumerate(lines):
        told.read(line, None if step is None else i * step)
    return told


STAMP = '2000-01-01 00:00:00.000 [INFO] '
# Every message as the driver writes it, with the place it comes from. The same texts are in openhouse 1.0.5.
START = "host frame: our room's, pinned to its origin base"         # driver_lighthouse.cpp, at every driver start
USING = f'Using room {OLD} (base ABCDEF01)'                         # room_map.cpp
CREATED = f'Created new room {NEW} (no stored room contains base ABCDEF01)'   # room_map.cpp
STALE = f'Room {OLD} is stale: origin 12345678 turned 9.5 deg since it was saved; learning a new room'   # room_map.cpp
FRESH = f'Created new room {NEW}'                                   # room_map.cpp, after "is stale"
SET_ORIGIN = f'Setting ABCDEF01 as the origin of room {NEW} (pitch 138.20 deg roll 0.50 deg)'   # room_map.cpp
KNOCKED = 'Origin base 12345678 knocked (its accelerometer turned 2.1 deg): relearning its place against base ABCDEF01'
REPLACED = 'Room solver: origin base 12345678 re-placed after a bump: 12.5 mm, 0.40 deg (80 keyframes, sigma 1.2 mm)'
RESET = 'room reset (reset requested): every base station is relearned'   # session.cpp, ResetRoomLocked
FORGOTTEN = 'Room map forgotten; learning a new room'               # room_map.cpp, ForgetAll
WAITING = 'room not settled: placed LHB-ABCDEF01 (1.7 mm); waiting for its level (epoch 2)'   # room_publisher.cpp
SETTLED = 'room settled: placed LHB-ABCDEF01 (1.7 mm) LHB-11223344 (2.0 mm) (epoch 3)'
UNSETTLED = 'room not settled: placed LHB-ABCDEF01 (1.7 mm); waiting for LHB-11223344 (9.0 mm, needs 5) (epoch 4)'


def test_each_driver_message_is_read():
    assert story(STAMP + START).started and not story(STAMP + USING).started
    assert story(USING).rooms == [(OLD, room_origin.LOADED)]
    assert story(STAMP + CREATED + '\r\n').rooms == [(NEW, room_origin.NEW)]
    assert story(USING, STALE, FRESH).rooms == [(OLD, room_origin.LOADED), (NEW, room_origin.TURNED)]
    assert story(USING, STALE, FRESH).stale == [9.5]
    assert story(SET_ORIGIN).origins == {NEW: B}
    assert story(KNOCKED).knocked and story(REPLACED).replaced
    assert not story('Base 12345678 knocked (the light no longer fits it): relearning its pose').knocked
    assert not story('Room solver: base 12345678 re-placed after a bump: 12.5 mm, 0.40 deg (80 keyframes, sigma 1.2 mm)').replaced
    assert story(RESET, FORGOTTEN, CREATED).rooms == [(NEW, room_origin.RESET_ROOM)] and story(RESET, FORGOTTEN).resets == 1
    told = story(WAITING)
    assert (told.settled, told.waiting_level, told.settled_lines, told.unsettled_lines) == (False, True, 0, 1)
    told = story(WAITING, SETTLED, UNSETTLED)
    assert (told.settled, told.waiting_level, told.settled_lines, told.unsettled_lines) == (False, False, 1, 2)
    assert story(WAITING, SETTLED).settled is True


@pytest.mark.parametrize('lines', [
    ['Using room', f'Using the room {OLD}', f'Created a new room {NEW}', 'room settled', 'Origin base knocked',
     f'Room {OLD} is stale', 'the room was reset', f'room {OLD}: level settled',
     f'Imported room {OLD} (4 bases) from SteamVR', 'LHR-ABCDEF01: light mode LH2 (room\'s bases)'],
])
def test_a_message_that_reads_differently_gives_no_answer(lines):
    assert story(*lines) == room_origin.Story()


def test_a_new_room_is_only_called_turned_or_reset_when_the_message_before_says_so():
    # Why a room without a named station was made is only known from the message right before it.
    assert story(FRESH).rooms == [(NEW, None)]
    assert story(STALE, USING, FRESH).rooms[-1] == (NEW, None)
    assert story(RESET, USING, CREATED).rooms[-1] == (NEW, room_origin.NEW)
    assert story(STALE, CREATED).rooms == [(NEW, room_origin.NEW)]


def info(name, *seen, absent=(), settled=True):
    return dict(room=name, settled=settled,
                bases={**{f'LHB-{s:08X}': dict(seen=True, single=False) for s in seen},
                       **{f'LHB-{s:08X}': dict(seen=False, single=True) for s in absent}})


def names(*stations):
    return [f'LHB-{serial:08X}' for serial in stations]


def test_facts_for_a_loaded_room_whose_origin_was_heard():
    found = room_origin.facts(two_rooms(), names(B, C), story(f'Using room {NEW} (base ABCDEF01)'))
    assert found == dict(rooms=2, sharing=2, same_room=None, session=None, own_map=True, replay=dict(
        room='saved', kind='lh', base='LHB-ABCDEF01', heard=True, stale_deg=None, rooms_used=1))


def test_facts_say_when_the_origin_was_not_heard():
    found = room_origin.facts(two_rooms(), names(B, C), story(USING))
    assert found['replay'] == dict(room='saved', kind='steamvr', base='LHB-12345678', heard=False, stale_deg=None,
                                   rooms_used=1)
    # Nothing of that room was identified: then the replay could not have heard its origin either.
    assert room_origin.facts(two_rooms(), [], story(USING))['replay']['heard'] is None
    # Two origins, or none: no station is named.
    rooms = two_rooms()
    rooms['rooms'][0]['bases'][1]['origin'] = True
    assert room_origin.facts(rooms, names(B, C), story(USING))['replay']['base'] is None


def test_facts_without_a_room_message_cannot_tell():
    found = room_origin.facts(two_rooms(), names(B, C), room_origin.Story())
    assert found == dict(rooms=2, sharing=2, replay=None, session=None, same_room=None, own_map=True)
    assert room_origin.facts(two_rooms(), names(B, C)) == found
    assert room_origin.facts({}, [])['rooms'] == 0


def test_facts_for_a_room_the_replay_made_itself():
    rooms = dict(rooms=[room(OLD, base(A, origin=True), base(D, 1))])   # as it came: no room has B
    found = room_origin.facts(rooms, names(B), story(CREATED, SET_ORIGIN))
    assert found['replay'] == dict(room='new', kind='lh', base='LHB-ABCDEF01', heard=True, stale_deg=None, rooms_used=1)
    turned = room_origin.facts(rooms, names(A), story(f'Using room {OLD} (base 12345678)', STALE, FRESH))
    assert turned['replay']['room'] == 'new' and turned['replay']['stale_deg'] == 9.5 and turned['replay']['rooms_used'] == 2
    # A room that is named but not in the map, and was not made by this replay: can't tell.
    assert room_origin.facts(rooms, names(A), story('Using room room-1800000000 (base 12345678)'))['replay'] == dict(
        room=None, kind=None, base=None, heard=None, stale_deg=None, rooms_used=1)


def test_facts_about_the_session_come_from_its_own_log_and_report():
    live = story(START, USING, WAITING, WAITING)
    found = room_origin.facts(two_rooms(), names(B, C), story(USING), live, info(OLD, B, C, absent=[A], settled=False))
    assert found['same_room'] is True
    assert found['session'] == dict(room='loaded', base='LHB-12345678', seen=False, settled=False, ever_settled=False,
                                    waiting_level=True, stale_deg=None, knocked=False, replaced=False, resets=0,
                                    rooms_used=1, other_rooms=1)
    settled = room_origin.facts(two_rooms(), names(B, C), story(USING), story(START, USING, WAITING, SETTLED),
                                info(OLD, A, B, C))
    assert settled['session']['ever_settled'] is True and settled['session']['seen'] is True
    assert settled['session']['settled'] is True and settled['session']['waiting_level'] is False


def test_facts_about_a_new_room_in_the_session():
    rooms = two_rooms()                                            # the map of the report holds the new room too
    live = story(START, CREATED, SET_ORIGIN)
    found = room_origin.facts(rooms, names(B, C), story(f'Using room {NEW} (base ABCDEF01)'), live, info(NEW, B, C))
    assert found['session']['room'] == 'new' and found['session']['other_rooms'] == 1 and found['same_room'] is True
    first = dict(rooms=[rooms['rooms'][1]])                        # a first room ever: no other saved room
    assert room_origin.facts(first, names(B, C), None, live, info(NEW, B, C))['session']['other_rooms'] == 0
    # Without the driver's start the log may have lost a reset: it cannot call the room simply new.
    late = room_origin.facts(rooms, names(B, C), None, story(CREATED), info(NEW, B, C))
    assert late['session']['room'] is None and late['session']['ever_settled'] is None
    reset = room_origin.facts(rooms, names(B, C), None, story(START, USING, RESET, FORGOTTEN, CREATED), info(NEW, B, C))
    assert reset['session']['room'] == 'reset' and reset['session']['resets'] == 1 and reset['session']['rooms_used'] == 2
    turned = room_origin.facts(rooms, names(B, C), None, story(START, USING, STALE, FRESH, KNOCKED, REPLACED), None)
    assert turned['session']['room'] == 'turned' and turned['session']['stale_deg'] == 9.5
    assert turned['session']['knocked'] and turned['session']['replaced']


def test_a_log_from_another_run_than_the_report_says_nothing_about_how_the_room_began():
    found = room_origin.facts(two_rooms(), names(B, C), story(USING), story(START, CREATED, WAITING), info(OLD, A, B))
    assert found['session']['room'] is None and found['session']['waiting_level'] is None
    assert found['session']['ever_settled'] is None and found['session']['settled'] is True
    assert found['session']['base'] == 'LHB-12345678' and found['same_room'] is True


def test_the_replay_and_the_session_can_be_in_different_rooms():
    found = room_origin.facts(two_rooms(), names(B, C), story(f'Using room {NEW} (base ABCDEF01)'),
                              story(START, USING), info(OLD, B, C, absent=[A]))
    assert found['same_room'] is False and found['replay']['base'] == 'LHB-ABCDEF01'
    assert found['session']['base'] == 'LHB-12345678'


def longer(recording, seconds=150.):
    """Give the 30 second capture a late last report. A short recording cannot say that a station was not there."""
    with recording.open('ab') as capture:
        capture.write(struct.pack('<BdHBHB', 2, 100. + seconds, 1, 1, 1, 1))


def zip_with_logs(recording, target, *, origin_seen):
    """A bug report whose room has a second station as its origin, with 10-digit room ids as real ones have."""
    stations = dict(rooms=[room(OLD, base(B, 1, origin=True), base(A, 2), source='steamvr'), room(NEW, base(C, origin=True))])
    log = [START, 'Using room ' + OLD + ' (base 12345678)',
           'room not settled: placed LHB-12345678 (1.7 mm); waiting for its level (epoch 2)']
    state = 'seen' if origin_seen else 'not seen'
    longer(recording)
    with zipfile.ZipFile(target, 'w') as z:
        z.write(recording, 'recording/' + recording.name)
        z.writestr('config/roommap.json', json.dumps(stations))
        z.writestr('info.txt', info_text(OLD, 'LHB-12345678 channel 1 2.0: seen, learned, locked, 1.7 mm, 2000 keyframes',
                                         f'LHB-ABCDEF01 channel ? 2.0: {state}, learned, 0.0 mm, 1 keyframes',
                                         settled=False))
        z.writestr('logs/openhouse.txt', ''.join(f'2000-01-01 00:0{3 * i}:00.000 [INFO] {line}\r\n'
                                                 for i, line in enumerate(log)))
    tool = recording.with_name('fake_lhtool.py')
    tool.write_text(tool.read_text(encoding='utf-8')
                    + f"print(json.dumps({{'event': 'Using room {OLD} (base 12345678)', 't': 100., 'serial': ''}}))\n",
                    encoding='utf-8')


def test_report_keeps_the_facts_and_a_shared_one_hides_rooms_and_stations(run_cli, tmp_path):
    run, recording, _ = run_cli
    archive = tmp_path / 'session.zip'
    zip_with_logs(recording, archive, origin_seen=False)
    assert run(tmp_path / 'private', source=archive) == 0
    private = json.loads((tmp_path / 'private' / 'driver_log.json').read_bytes())['room_origin']
    assert private == dict(
        rooms=2, sharing=1, same_room=True, own_map=True,
        replay=dict(room='saved', kind='steamvr', base='LHB-ABCDEF01', heard=False, stale_deg=None, rooms_used=1),
        session=dict(room='loaded', base='LHB-ABCDEF01', seen=False, settled=False, ever_settled=False,
                     waiting_level=True, stale_deg=None, knocked=False, replaced=False, resets=0, rooms_used=1,
                     other_rooms=0))
    shared = tmp_path / 'shared'
    assert run(shared, '--anonymize', source=archive) == 0
    hidden = json.loads((shared / 'driver_log.json').read_bytes())['room_origin']
    assert hidden['replay']['base'] == hidden['session']['base'] == 'Base K'
    assert {**hidden, 'replay': None, 'session': None} == {**private, 'replay': None, 'session': None}
    index = (tmp_path / 'private' / 'index.html').read_text(encoding='utf-8')
    assert 'The origin base station of this room (LHB-ABCDEF01) was not seen in this recording.' in room_rows(index)
    assert 'openhouse never reported this room as settled in this session.' in room_rows(index)
    assert 'Worth checking' in room_rows(index) and 'No issue detected' not in room_rows(index)
    assert index.count('<p class="warn">The origin base station of this room (LHB-ABCDEF01) was not seen') == 1
    page = (tmp_path / 'private' / 'driver_log.html').read_text(encoding='utf-8')
    assert '<section id="origin">' in page and 'Room origin</h2>' in page and 'Never in this session' in page
    assert page.count('LHB-ABCDEF01) was not seen') == 1 and 'forgets every saved room' in page
    check_links(tmp_path / 'private')
    assert 'The origin base station of this room (base station K) was not seen in this recording.' in (
        shared / 'index.html').read_text(encoding='utf-8')
    assert 'was not seen in this recording' in (shared / 'driver_log.html').read_text(encoding='utf-8')
    check_files(shared)
    for path in shared.iterdir():
        text = path.read_text(encoding='utf-8')
        assert not anonymize.SERIAL.search(text) and 'ABCDEF01' not in text
        assert '1600000000' not in text and '1700000000' not in text and 'steamvr-' not in text


def test_report_does_not_call_an_origin_unseen_that_the_session_saw(run_cli, tmp_path):
    run, recording, _ = run_cli
    zip_with_logs(recording, tmp_path / 'session.zip', origin_seen=True)
    assert run(tmp_path / 'report', source=tmp_path / 'session.zip') == 0
    facts = json.loads((tmp_path / 'report' / 'driver_log.json').read_bytes())['room_origin']
    assert facts['replay']['heard'] is False and facts['session']['seen'] is True
    index = (tmp_path / 'report' / 'index.html').read_text(encoding='utf-8')
    assert 'openhouse never reported this room as settled in this session.' in index
    assert 'openhouse did see it in your session.' in index and 'That station was not seen' not in index


@pytest.mark.parametrize('short', [False, True])
def test_a_loose_recording_gets_the_facts_the_replay_gives(run_cli, tmp_path, short):
    run, recording, _ = run_cli
    if not short:
        longer(recording)
    stations = dict(rooms=[room(OLD, base(B, 1, origin=True), base(A, 2), source='steamvr')])
    recording.with_name('roommap.json').write_text(json.dumps(stations), encoding='utf-8')
    tool = recording.with_name('fake_lhtool.py')
    tool.write_text(tool.read_text(encoding='utf-8')
                    + f"print(json.dumps({{'event': 'Using room {OLD} (base 12345678)', 't': 100., 'serial': ''}}))\n",
                    encoding='utf-8')
    assert run(tmp_path / 'report') == 0
    found = json.loads((tmp_path / 'report' / 'driver_log.json').read_bytes())['room_origin']
    assert found['replay'] == dict(room='saved', kind='steamvr', base='LHB-ABCDEF01', heard=None if short else False,
                                   stale_deg=None, rooms_used=1)
    # The driver log beside the recording covers the recording only and names no room here.
    assert found['session']['room'] is None and found['session']['base'] is None and found['same_room'] is None
    index = (tmp_path / 'report' / 'index.html').read_text(encoding='utf-8')
    if short:  # 30 seconds can be over before the replay knows which station it sees
        assert 'was not seen' not in index and room_rows(index) == ''
        assert dict(room_origin.rows(found))['Seen in this recording'] == "Can't tell"
    else:
        assert 'The origin base station of this room (LHB-ABCDEF01) was not seen in this recording.' in (
            room_rows(index))
    check_links(tmp_path / 'report')


def test_the_driver_log_beside_a_recording_is_read_for_room_messages(tmp_path):
    log = tmp_path / 'recording-20000101-000000.driver.jsonl.gz'
    rows = [{'poll': True, 't': 1.}, {'event': USING, 'level': 'INFO', 't': 2.},
            {'event': 'room solve: 2 keyframes (0 rejected)', 'level': 'DEBUG', 't': 3.}, {'event': KNOCKED, 't': 4.}]
    data = gzip.compress(('\n'.join(map(json.dumps, rows)) + '\n{"event": "Using room ro').encode())
    log.write_bytes(data[:-8])    # cut off, as when SteamVR closed while recording
    told = driver_log._sidecar_story(log)
    assert told.rooms == [(OLD, room_origin.LOADED)] and told.knocked and not told.started
    log.write_bytes(b'not gzip')
    assert driver_log._sidecar_story(log) is None


def test_a_long_driver_log_can_be_cancelled_while_it_is_read_for_room_messages(tmp_path):
    log = tmp_path / 'recording-20000101-000000.driver.jsonl.gz'
    log.write_bytes(gzip.compress((event(USING) + '\n').encode() * 5000))
    asked = []
    token = replay.worker_cancel.set(lambda: asked.append(True) or len(asked) > 2)
    try:
        with pytest.raises(replay.RunCancelled):
            driver_log._sidecar_story(log)
    finally:
        replay.worker_cancel.reset(token)
    assert len(asked) == 3 and len(driver_log._sidecar_story(log).rooms) == 5000


NESTED = '{"t": 103.0, "event": ' + '[' * 100_000 + '"room"' + ']' * 100_000 + '}'


@pytest.mark.parametrize('lines', [[STALE.replace('9.5', '9' * 400), FRESH], [NESTED, USING]])
def test_a_line_no_driver_writes_does_not_stop_the_report(run_cli, tmp_path, lines):
    run, recording, _ = run_cli
    log = recording.with_suffix('.driver.jsonl.gz')
    rows = [line if line is NESTED else event(line, 104.) for line in lines]
    log.write_bytes(gzip.compress(gzip.decompress(log.read_bytes()) + '\n'.join(rows).encode() + b'\n'))
    assert run(tmp_path / 'report') == 0
    session = json.loads((tmp_path / 'report' / 'driver_log.json').read_bytes())['room_origin']['session']
    assert session['stale_deg'] is None and session['rooms_used'] == 1  # the row after it still counts
    wireless = json.loads((tmp_path / 'report' / 'loss_map.json').read_bytes())
    assert 'TEST-RADIO-A' in json.dumps(wireless)                       # and so do the rows before it


def test_a_number_no_driver_writes_is_no_bump():
    assert not story(REPLACED.replace('12.5', '9' * 400)).replaced and story(REPLACED).replaced


def later_run(tmp_path, *, own=(), info_room=NEW, **options):
    """room_facts() for a report with a recording whose replay used the room OLD, and the logs of a session in NEW."""
    (tmp_path / 'roommap.json').write_text(json.dumps(two_rooms()))
    (tmp_path / 'info.txt').write_text(info_text(info_room, 'LHB-ABCDEF01 channel 2 2.0: seen, learned, 0.0 mm, 1 keyframes'))
    log = tmp_path / 'recording-20000101-000000.driver.jsonl.gz'
    log.write_bytes(gzip.compress('\n'.join(map(event, own)).encode()))
    inputs = SimpleNamespace(room=tmp_path / 'roommap.json', info=tmp_path / 'info.txt', driver_log=log, room_note=None,
                             clip=options.pop('clip', None))
    live = options.pop('live', story(START, f'Using room {NEW} (base ABCDEF01)'))
    return driver_log.room_facts(inputs, names(A, B), story(USING), live, **options)


def test_a_later_session_in_another_room_is_not_the_recorded_one(tmp_path):
    """Save last 5 minutes without a recording running packs the newest recording with today's logs."""
    codes = lambda facts: [notice.code for notice in room_origin.notices(facts)]
    same_run = later_run(tmp_path)                      # the log names the recording, and nothing else is known
    assert same_run['same_room'] is False and codes(same_run) == ['another-room']
    other_run = later_run(tmp_path, mentioned=False)
    assert other_run == dict(same_run, same_room=None) and codes(other_run) == []
    # A clip is never named by the log it came with.
    assert codes(later_run(tmp_path, mentioned=False, clip=dict(unknown=True))) == ['another-room']
    # The recording's own log can name the room of the recorded session.
    assert codes(later_run(tmp_path, own=[USING])) == []
    assert codes(later_run(tmp_path, own=[f'Using room {NEW} (base ABCDEF01)'])) == ['another-room']
    assert codes(later_run(tmp_path, own=[USING], live=None)) == []
    assert codes(later_run(tmp_path, own=[], live=None)) == ['another-room']
    # In the same room nothing changes.
    assert later_run(tmp_path, info_room=OLD, live=story(START, USING), mentioned=False)['same_room'] is True


@pytest.mark.parametrize('mentioned', [False, True])
def test_a_report_saved_in_a_later_session_does_not_warn_about_its_room(run_cli, tmp_path, mentioned):
    run, recording, _ = run_cli
    archive = tmp_path / 'session.zip'
    started = [f'recording to somewhere/{recording.name}'] if mentioned else []
    with zipfile.ZipFile(archive, 'w') as z:
        z.write(recording, 'recording/' + recording.name)
        z.writestr('config/roommap.json', json.dumps(two_rooms()))
        z.writestr('info.txt', info_text(NEW, 'LHB-ABCDEF01 channel 2 2.0: seen, learned, 0.0 mm, 1 keyframes'))
        z.writestr('logs/openhouse.txt', ''.join(f'{STAMP}{line}\r\n' for line in (
            START, f'Using room {NEW} (base ABCDEF01)', *started)))
    tool = recording.with_name('fake_lhtool.py')
    tool.write_text(tool.read_text(encoding='utf-8')
                    + f"print(json.dumps({{'event': 'Using room {OLD} (base 12345678)', 't': 100., 'serial': ''}}))\n",
                    encoding='utf-8')
    assert run(tmp_path / 'report', source=archive) == 0
    index = (tmp_path / 'report' / 'index.html').read_text(encoding='utf-8')
    assert ('another saved room than your session did' in index) == mentioned
    assert ('No issue detected' in room_rows(index)) != mentioned


def test_the_current_saved_room_is_marked_in_the_facts(tmp_path):
    (tmp_path / 'roommap.json').write_text(json.dumps(two_rooms()))
    inputs = SimpleNamespace(room=tmp_path / 'roommap.json', info=None, driver_log=None, room_note=None)
    assert driver_log.room_facts(inputs, names(B, C), story(USING), None)['own_map'] is True
    inputs.room_note = 'Room map: your current saved room, not one stored with this recording.'
    assert driver_log.room_facts(inputs, names(B, C), story(USING), None)['own_map'] is False


def test_a_room_message_that_cannot_be_read_does_not_stop_the_report():
    lines = ['{"event": "Using room ' + NEW, *heard(B, C)]
    assert extract.select_room(two_rooms(), lines)[0]['id'] == OLD


def test_a_room_map_that_cannot_be_read_gives_no_facts(tmp_path):
    (tmp_path / 'roommap.json').write_text(json.dumps(dict(rooms=[dict(id=1, bases=[dict(serial='?')])])))
    inputs = SimpleNamespace(room=tmp_path / 'roommap.json', info=None, driver_log=None, room_note=None)
    assert driver_log.room_facts(inputs, ['LHB-12345678'], story(USING), None) is None


def found(*args):
    return {notice.code: notice for notice in room_origin.notices(room_origin.facts(*args))}


def test_notice_when_the_origin_was_not_heard():
    notice, = found(two_rooms(), names(B, C), story(USING)).values()
    assert notice.code == 'origin-not-heard' and notice.check
    assert notice.text == 'The origin base station of this room (LHB-12345678) was not seen in this recording.'
    assert notice.steps == (
        'If that station is asleep, unplugged or blocked, wake it or clear its view, then restart SteamVR. Also make '
        'sure that no other station uses its channel.',
        'If you no longer use that station, tracking still works from the others, but openhouse may not be able to '
        'level the room without it.',
        'Only if you no longer use that station and your floor or play space is wrong: first save a bug report in '
        'openhouse (Save last 5 minutes). It keeps a copy of your room map. Then use Reset room. openhouse forgets '
        'every saved room and picks a new origin. You may have to set up your play space and any headset calibration '
        'again.')
    assert not found(two_rooms(), names(B, C), story(f'Using room {NEW} (base ABCDEF01)'))
    assert not found(two_rooms(), [], story(USING))                       # can't tell is not a warning
    assert room_origin.notices(None) == [] and room_origin.notices({}) == []


def test_with_a_room_map_from_another_day_the_replay_findings_are_not_warnings():
    """A recording without its own map is replayed with today's saved room, which may be a later one."""
    facts = room_origin.facts(two_rooms(), names(B, C), story(USING), own_map=False)
    notice, = room_origin.notices(facts)
    assert notice.code == 'origin-not-heard' and not notice.check and notice.unsure
    assert notice.steps == (room_origin.OTHER_MAP, *room_origin.ABSENT_STEPS[:2])      # no reason to reset the room
    row, = origin_findings(driver(facts))
    assert row.state == "Can't tell from this recording" and 'was not seen in this recording' in row.observation
    assert 'was not saved with this recording' in row.test
    assert findings.notices(driver(facts), dict(pairs=[1]), dict(bases={1: 1, 2: 2}), None) == [
        'No live driver log was included. Only replay tracking is shown.']
    rooms = dict(rooms=[room(OLD, base(A, origin=True), base(D, 1))])
    for told in (story(CREATED, SET_ORIGIN), story(f'Using room {OLD} (base 12345678)', STALE, FRESH)):
        notice, = room_origin.notices(room_origin.facts(rooms, names(A, B), told, own_map=False))
        assert not notice.check and notice.unsure and notice.steps[0] == room_origin.OTHER_MAP
    heard = room_origin.facts(two_rooms(), names(B, C), story(f'Using room {NEW} (base ABCDEF01)'), own_map=False)
    assert room_origin.notices(heard) == [] and origin_findings(driver(heard))[0].state == 'No issue detected'


def test_notice_when_the_session_did_not_see_its_origin():
    # The replay names no room (older lhtool), but the bug report does.
    notices = found(two_rooms(), names(B, C), None, story(START, USING), info(OLD, B, C, absent=[A]))
    assert list(notices) == ['origin-not-seen']
    assert notices['origin-not-seen'].text == ('The origin base station of the room your session used (LHB-12345678) '
                                              'was not seen in that session.')
    # Both sources say the same of the same room: one notice.
    both = found(two_rooms(), names(B, C), story(USING), story(START, USING), info(OLD, B, C, absent=[A]))
    assert list(both) == ['origin-not-heard']
    # The replay heard the origin of that very room, the report says it was not seen: no claim.
    assert not found(two_rooms(), names(A, B), story(USING), story(START, USING), info(OLD, B, absent=[A]))


def test_notice_when_the_room_never_settled():
    live = story(START, USING, WAITING, WAITING)
    notices = found(two_rooms(), names(B, C), story(USING), live, info(OLD, B, C, absent=[A], settled=False))
    assert list(notices) == ['origin-not-heard', 'never-settled']
    assert notices['never-settled'].text == (
        "openhouse never reported this room as settled in this session. It was still waiting for the room's level, "
        'which it learns from trackers that see the origin base station. That station was not seen.')
    assert notices['never-settled'].check and 'bug report' in notices['never-settled'].steps[1]
    present = found(two_rooms(), names(A, B), story(USING), live, info(OLD, A, B, settled=False))
    assert list(present) == ['never-settled'] and not present['never-settled'].text.endswith('was not seen.')
    assert 'waiting for the room' in present['never-settled'].text
    other = found(two_rooms(), names(A, B), story(USING), story(START, USING, UNSETTLED), info(OLD, A, B, settled=False))
    assert other['never-settled'].text == 'openhouse never reported this room as settled in this session.'
    # A report saved in the first two minutes: the level had no time to settle yet. Nor without time stamps.
    early = story(START, USING, WAITING, WAITING, step=50.)
    assert room_origin.facts(two_rooms(), names(A, B), story(USING), early, info(OLD, A, B, settled=False))[
        'session']['ever_settled'] is None
    assert not found(two_rooms(), names(A, B), story(USING), early, info(OLD, A, B, settled=False))
    assert not found(two_rooms(), names(A, B), story(USING), story(START, USING, WAITING, step=None),
                     info(OLD, A, B, settled=False))
    assert story(START, USING, WAITING, step=60.).seconds == 60. == room_origin.SETTLE_S / 2
    # It settled once, or the log lost its start: no such notice.
    assert not found(two_rooms(), names(A, B), story(USING), story(START, USING, WAITING, SETTLED, UNSETTLED), info(OLD, A, B))
    assert not found(two_rooms(), names(A, B), story(USING), story(USING, WAITING), info(OLD, A, B, settled=False))


def test_the_session_saw_an_origin_that_the_recording_did_not_hold():
    """The recording of a bug report can be the last minutes only, so it cannot speak for the whole session."""
    live = story(START, USING, WAITING, WAITING)
    notices = found(two_rooms(), names(B, C), story(USING), live, info(OLD, A, B, C, settled=False))
    assert list(notices) == ['origin-not-heard', 'never-settled']
    assert notices['origin-not-heard'].text == (
        'The origin base station of this room (LHB-12345678) was not seen in this recording. The bug report says that '
        'openhouse did see it in your session.')
    assert notices['origin-not-heard'].steps == room_origin.ABSENT_STEPS[:1]           # that station is in use
    assert notices['never-settled'].text.endswith('trackers that see the origin base station.')
    # Nothing says what the session saw: then only the recording can be named.
    unknown = found(two_rooms(), names(B, C), story(USING), live, info(OLD, B, C, settled=False))
    assert unknown['origin-not-heard'].text.endswith('was not seen in this recording.')
    assert unknown['never-settled'].text.endswith('That station was not seen in this recording.')


def test_the_absent_origin_of_another_room_is_no_reason_for_a_room_that_never_settled():
    # The replay was in OLD, whose origin is absent. The session was in NEW and waited for the level of that room.
    live = story(START, f'Using room {NEW} (base ABCDEF01)', WAITING)
    notices = found(two_rooms(), names(B, C), story(USING), live, info(NEW, C, settled=False))
    assert list(notices) == ['origin-not-heard', 'another-room', 'never-settled']
    assert 'was not seen' not in notices['never-settled'].text


def test_an_absent_origin_belongs_to_its_own_room():
    # As above, and the log is from another run than the recording: whether both were in one room is not known.
    live = story(START, f'Using room {NEW} (base ABCDEF01)', WAITING)
    facts = room_origin.facts(two_rooms(), names(B, C), story(USING), live, info(NEW, C, settled=False))
    notices = {notice.code: notice for notice in room_origin.notices(dict(facts, same_room=None))}
    assert list(notices) == ['origin-not-heard', 'never-settled']
    assert 'was not seen' not in notices['never-settled'].text


@pytest.mark.parametrize('length,absent', [(40., None), (119., None), (120., False), (300., False), (None, False)])
def test_a_short_recording_cannot_say_that_the_origin_was_not_there(length, absent):
    """The replay needs 8 seconds of good light to name a station, and often much longer."""
    facts = room_origin.facts(two_rooms(), names(B, C), story(USING), length=length)
    assert facts['replay']['heard'] is absent
    codes = [notice.code for notice in room_origin.notices(facts)]
    assert codes == ([] if absent is None else ['origin-not-heard'])
    assert dict(room_origin.rows(facts))['Seen in this recording'] == ("Can't tell" if absent is None else 'No')
    # A station it did name was there, however short the recording is.
    assert room_origin.facts(two_rooms(), names(A, B), story(USING), length=length)['replay']['heard'] is True
    # What the bug report says about the session does not depend on the recording.
    told = room_origin.facts(two_rooms(), names(B, C), story(USING), story(START, USING), info(OLD, B, C, absent=[A]),
                             length=length)
    assert [notice.code for notice in room_origin.notices(told)] == [
        'origin-not-seen' if absent is None else 'origin-not-heard']


def test_a_session_in_two_rooms_is_not_said_to_have_never_settled():
    live = story(START, f'Using room {NEW} (base ABCDEF01)', USING, WAITING)
    facts = room_origin.facts(two_rooms(), names(A, B), story(USING), live, info(OLD, A, B, settled=False))
    assert facts['session']['rooms_used'] == 2 and facts['session']['ever_settled'] is None
    assert 'never-settled' not in {notice.code for notice in room_origin.notices(facts)}


def test_notice_when_a_new_room_was_made_beside_a_saved_one():
    live = story(START, CREATED, SET_ORIGIN)
    notices = found(two_rooms(), names(B, C), story(f'Using room {NEW} (base ABCDEF01)'), live, info(NEW, B, C))
    assert list(notices) == ['new-room-beside-saved']
    assert notices['new-room-beside-saved'].text == ('openhouse made a new room in this session although a saved room '
                                                    'already has some of these base stations.')
    assert 'Reset room' not in ' '.join(notices['new-room-beside-saved'].steps)
    first = dict(rooms=[two_rooms()['rooms'][1]])
    assert not found(first, names(B, C), None, live, info(NEW, B, C))                    # a first room is normal
    assert not found(two_rooms(), names(B, C), None, story(START, f'Using room {NEW} (base ABCDEF01)'), info(NEW, B, C))


def test_notice_when_the_replay_used_another_room_than_the_session():
    notices = found(two_rooms(), names(B, C), story(f'Using room {NEW} (base ABCDEF01)'), story(START, USING),
                    info(OLD, A, B, C))
    assert list(notices) == ['another-room']
    assert notices['another-room'].text == 'The replay tracked in another saved room than your session did.'
    # The session went from one room to the other, and the recording is from the first: nothing to say.
    walked = story(START, f'Using room {NEW} (base ABCDEF01)', SETTLED, USING, SETTLED)
    assert not found(two_rooms(), names(B, C), story(f'Using room {NEW} (base ABCDEF01)'), walked, info(OLD, A, B, C))


def test_notice_when_the_replay_had_to_learn_the_room_again():
    rooms = dict(rooms=[room(OLD, base(A, origin=True), base(D, 1))])
    notices = found(rooms, names(B), story(CREATED, SET_ORIGIN), story(START, f'Using room {OLD} (base 12345678)'),
                    info(OLD, A, D))
    assert list(notices) == ['map-has-no-room'] and notices['map-has-no-room'].check
    assert 'learned the room again by itself' in notices['map-has-no-room'].text
    turned = found(rooms, names(A), story(f'Using room {OLD} (base 12345678)', STALE, FRESH))
    assert list(turned) == ['replay-origin-turned'] and 'reads 10 degrees off' in turned['replay-origin-turned'].text


def test_notes_for_a_turned_origin_a_room_reset_and_a_bump():
    rooms = two_rooms()
    turned = found(rooms, names(B, C), None, story(START, USING, STALE, FRESH), None)
    assert list(turned) == ['origin-turned'] and turned['origin-turned'].check
    assert turned['origin-turned'].text == (
        'The origin station may have been turned or bumped: its tilt sensor reads 10 degrees off the saved room. '
        'openhouse started a new room in this session.')
    again = found(rooms, names(B, C), None, story(START, USING, RESET, FORGOTTEN, CREATED), info(NEW, B, C))
    assert list(again) == ['room-reset'] and not again['room-reset'].check
    assert again['room-reset'].steps == (
        'You may have to set up your play space and any headset calibration again.',)
    moved = found(rooms, names(A, B), story(USING), story(START, USING, SETTLED, KNOCKED, REPLACED), info(OLD, A, B))
    assert list(moved) == ['origin-moved'] and not moved['origin-moved'].check
    assert moved['origin-moved'].text == ('The origin station may have been bumped during this session. openhouse placed '
                                          'it again.')
    # Placed again where it was: it did not move.
    same_place = REPLACED.replace('12.5 mm, 0.40 deg', '0.3 mm, 0.01 deg')
    assert not found(rooms, names(A, B), story(USING), story(START, USING, SETTLED, KNOCKED, same_place), info(OLD, A, B))
    only_turned = REPLACED.replace('12.5 mm, 0.40 deg', '0.3 mm, 2.00 deg')
    assert found(rooms, names(A, B), story(USING), story(START, USING, SETTLED, only_turned), info(OLD, A, B))


def test_a_bumped_origin_or_a_room_reset_is_not_called_fine():
    """Both stay notes without a warning at the top. But the list must not say 'nothing to do' next to them."""
    using = f'Using room {NEW} (base ABCDEF01)'
    moved = room_origin.facts(two_rooms(), names(B, C), story(using), story(START, using, SETTLED, KNOCKED, REPLACED),
                              info(NEW, B, C))
    reset = room_origin.facts(two_rooms(), names(B, C), story(using), story(START, USING, RESET, FORGOTTEN, CREATED),
                              info(NEW, B, C))
    for facts, code in ((moved, 'origin-moved'), (reset, 'room-reset')):
        notice, = room_origin.notices(facts)
        assert notice.code == code and not notice.check
        row, = origin_findings(driver(facts), {'LHB-ABCDEF01': dict(channel=2, devices=[])})
        assert row.state == "Can't tell from this recording" and row.test == ' '.join(notice.steps)
        assert row.observation.startswith('Base station 2 is the origin base station of this room.')
        assert row.observation.endswith(notice.text)
        assert findings.notices(driver(facts), dict(pairs=[1]), dict(bases={1: 1, 2: 2}), None) == [
            'No live driver log was included. Only replay tracking is shown.']
        # The same without a station to name, and next to a warning.
        row, = origin_findings(driver(dict(facts, replay=None)))
        assert row.observation == notice.text and row.test == ' '.join(notice.steps)
        rows = origin_findings(driver(dict(facts, session=dict(facts['session'], ever_settled=False))))
        assert [row.state for row in rows] == ['Worth checking', "Can't tell from this recording"]
        assert rows[1].observation == notice.text


def test_a_tilt_reading_sends_to_the_station_before_the_mount():
    """A tilt sensor can read degrees off while nobody touched the station."""
    notices = {notice.code: notice for notice in every_notice()}
    for code in ('origin-turned', 'replay-origin-turned', 'origin-moved'):
        words = ' '.join(notices[code].steps)
        assert 'may have been' in notices[code].text and 'nothing needs fixing' in words, code
        assert 'mount' not in words or words.index('nothing needs fixing') < words.index('mount'), code
    assert 'may have turned' in dict(room_origin.rows(dict(session=dict(room='turned'))))['Room in your session']


def reset_is_explained(text):
    """Reset room has no way back: say when it is worth it, then what to save first, then what it costs."""
    parts = ('Only if ', 'first save a bug report in openhouse', 'It keeps a copy of your room map.', 'Then use Reset room.',
             'openhouse forgets every saved room and picks a new origin.', 'have to set up your play space')
    places = [text.find(part) for part in parts]
    return places[0] >= 0 and places == sorted(places) and text.count('Reset room') == 1


def every_notice():
    rooms = dict(rooms=[room(OLD, base(A, origin=True), base(D, 1))])
    first = f'Using room {OLD} (base 12345678)'
    cases = [
        (two_rooms(), names(B, C), story(USING), story(START, USING, WAITING), info(OLD, B, C, absent=[A], settled=False)),
        (two_rooms(), names(B, C), None, story(START, USING), info(OLD, B, C, absent=[A])),
        (two_rooms(), names(B, C), story(f'Using room {NEW} (base ABCDEF01)'), story(START, CREATED), info(NEW, B, C)),
        (two_rooms(), names(B, C), story(f'Using room {NEW} (base ABCDEF01)'), story(START, USING), info(OLD, A, B, C)),
        (rooms, names(B), story(CREATED, SET_ORIGIN)), (rooms, names(A), story(first, STALE, FRESH)),
        (two_rooms(), names(B, C), None, story(START, USING, STALE, FRESH, KNOCKED, REPLACED), None),
        (two_rooms(), names(B, C), None, story(START, USING, RESET, FORGOTTEN, CREATED), info(NEW, B, C)),
    ]
    return [notice for case in cases for notice in room_origin.notices(room_origin.facts(*case), lambda base: 'Base 2')]


def test_no_notice_blames_hardware_names_a_station_or_sends_to_reset_room_without_its_cost():
    notices = every_notice()
    assert {notice.code for notice in notices} == {
        'origin-not-heard', 'origin-not-seen', 'never-settled', 'new-room-beside-saved', 'another-room',
        'map-has-no-room', 'replay-origin-turned', 'origin-turned', 'room-reset', 'origin-moved'}
    for notice in notices:
        words = ' '.join((notice.text, *notice.steps))
        assert not anonymize.SERIAL.search(words) and '12345678' not in words and 'ABCDEF01' not in words
        assert OLD not in words and NEW not in words
        assert not any(word in words.lower() for word in ('faulty', 'broken', 'defect', 'weak', 'bad station'))
        assert notice.steps and all(step.endswith('.') for step in notice.steps)
        for step in notice.steps:
            assert 'Reset room' not in step or reset_is_explained(step)
        assert 'roommap.json' not in words and 'Room Setup' not in words and 'delete' not in words.lower()
    # Only an origin that is gone can be a reason to reset the room.
    assert {notice.code for notice in notices if 'Reset room' in ' '.join(notice.steps)} == {
        'origin-not-heard', 'origin-not-seen'}
    assert 'Reset room' not in room_origin.EXPLANATION + findings.ORIGIN_NOT_SEEN


def test_the_replay_says_when_it_changed_rooms():
    facts = room_origin.facts(two_rooms(), names(A, B, C), story(USING, f'Using room {NEW} (base ABCDEF01)'))
    notice, = room_origin.notices(facts)
    assert notice.code == 'replay-changed-rooms' and not notice.check
    assert notice.text == 'The replay changed rooms during this recording.'
    assert notice.steps == ('The maps here show its last room. Paths from before the change can be in the wrong place.',)
    page = driver_log.render(dict(driver(facts), recording='capture'))
    assert notice.text in page and [row.state for row in origin_findings(driver(facts))] == ['No issue detected']


def driver(facts=None, **lists):
    return dict(replay=None, current=None, previous=None, origin_one_keyframe=[], room_origin=facts, **lists)


def origin_findings(data, bases=None, plain=True):
    rows = findings.summarize(dict(devices={}), {}, dict(bases=bases or {}), dict(pairs=[]), data, plain=plain)
    return [row for row, _, _ in rows if row.source == 'Room origin']


def test_the_origin_row_names_the_station_by_its_channel_and_explains_the_fixed_values():
    facts = room_origin.facts(two_rooms(), names(B, C), story(f'Using room {NEW} (base ABCDEF01)'))
    row, = origin_findings(driver(facts), {'LHB-ABCDEF01': dict(channel=2, devices=[])})
    assert row.state == 'No issue detected' and row.target == 'driver_log.html#origin'
    assert row.observation == ('Base station 2 is the origin base station of this room. openhouse measures the whole '
                               'room from it. openhouse always lists its origin with 0.0 mm and 1 keyframe. '
                               'These are fixed values, not measurements.')
    assert row.test == 'Nothing to do. Keep that station switched on when you play.'
    assert not findings.notices(driver(facts), dict(pairs=[1]), dict(bases={1: 1, 2: 2}), None)[1:]


def test_the_origin_has_the_name_that_every_page_uses():
    """A report with hidden IDs stores "Base ch 9". Its driver log page and its rows say "base station 9" for it."""
    facts = room_origin.facts(two_rooms(), names(B, C), story(USING), story(START, USING, WAITING),
                              info(OLD, B, C, absent=[A], settled=False))
    for part in ('replay', 'session'):
        facts[part]['base'] = 'Base ch 9'
    data = driver(facts, origin_not_seen=['Base ch 9'])
    said = 'The origin base station of this room (base station 9) was not seen in this recording.'
    page = driver_log.render(dict(data, recording='capture'))
    assert said in page and '<td>Base station 9</td>' in page and 'Base ch' not in page
    assert [rows[0].observation for rows in (origin_findings(data), origin_findings(data, plain=False))] == [said] * 2
    # Only the lists of info.txt name it, as in a report from before the origin facts.
    lists = driver(origin_not_seen=['Base ch 9'])
    assert 'did not see the origin base station of this room (base station 9)' in driver_log.render(
        dict(lists, recording='capture'))
    row, = origin_findings(lists)
    assert '(base station 9)' in row.observation
    lists = dict(driver(), origin_one_keyframe=['Base ch 9'])
    assert 'lists the origin (base station 9) with one keyframe' in driver_log.render(dict(lists, recording='capture'))
    row, = origin_findings(lists)
    assert row.observation.startswith('Base station 9 is the origin base station of this room.')
    # A station without a known channel has a letter: "Base 2" was a place in a list, not channel 2.
    assert room_origin.spoken('Base L') == room_origin.spoken('Base 2') == 'base station L' and room_origin.spoken('LHB-ABCDEF01') == 'LHB-ABCDEF01'


def test_the_origin_row_is_never_fine_when_the_origin_was_not_seen():
    facts = room_origin.facts(two_rooms(), names(B, C), story(USING), story(START, USING, WAITING),
                              info(OLD, B, C, absent=[A], settled=False))
    for plain in (True, False):
        rows = origin_findings(driver(facts, origin_not_seen=['LHB-12345678']), plain=plain)
        assert [row.state for row in rows] == ['Worth checking' if plain else findings.FINDING] * 2
        assert 'LHB-12345678' in rows[0].observation and 'forgets every saved room' in rows[0].test
    warnings = findings.notices(driver(facts), dict(pairs=[1]), dict(bases={1: 1, 2: 2}), None)
    assert warnings[-2:] == [rows[0].observation, rows[1].observation]
    # Only the bug report's list says so (a report that names no room): still not fine.
    heard = room_origin.facts(two_rooms(), names(B, C), story(f'Using room {NEW} (base ABCDEF01)'))
    legacy, = origin_findings(driver(heard, origin_not_seen=['LHB-12345678']))
    assert legacy.state == 'Worth checking' and 'did not see' in legacy.observation


def test_no_row_calls_an_origin_unseen_that_the_recording_holds():
    """A bug report can come with a recording of an earlier session. What the recording holds wins."""
    facts = room_origin.facts(two_rooms(), names(A, B), story(USING), story(START, USING), info(OLD, B, absent=[A]))
    assert facts['same_room'] and facts['replay']['heard'] and facts['session']['seen'] is False
    data = driver(facts, origin_not_seen=['LHB-12345678'])
    assert [row.state for row in origin_findings(data)] == ['No issue detected']
    page = driver_log.render(dict(data, recording='capture'))
    assert '<td>Yes</td>' in page and 'did not see' not in page and 'was not seen' not in page


def test_a_report_made_before_the_origin_facts_still_reads():
    old = dict(replay=None, current=None, previous=None, origin_one_keyframe=['LHB-12345678'])
    row, = origin_findings(old)
    assert row.state == 'No issue detected' and row.observation.startswith('LHB-12345678 is the origin base station')
    assert origin_findings(dict(old, origin_one_keyframe=[])) == []
    assert 'id="origin"' in driver_log.render(dict(old, recording='capture'))
    assert 'id="origin"' not in driver_log.render(dict(old, origin_one_keyframe=[], recording='capture'))
    assert findings.notices(old, dict(pairs=[1]), dict(bases={1: 1, 2: 2}), None) == [
        'No live driver log was included. Only replay tracking is shown.']


def test_the_facts_table_says_cant_tell_where_nothing_is_known():
    table = dict(room_origin.rows(room_origin.facts(two_rooms(), names(B, C))))
    assert table == {'Origin station': "Can't tell", 'Seen in this recording': "Can't tell",
                     'Room in the replay': "Can't tell",
                     'Room in your session': "Can't tell without the session's driver log",
                     'Room settled in your session': "Can't tell",
                     'Saved rooms': '2 in the room map, 2 of them with base stations of this recording'}
    facts = room_origin.facts(two_rooms(), names(B, C), story(USING), story(START, USING, WAITING),
                              info(OLD, B, C, absent=[A], settled=False))
    table = dict(room_origin.rows(facts, lambda base: 'base station 9'))
    assert table['Origin station'] == 'Base station 9' and table['Seen in this recording'] == 'No'
    assert table['Room in the replay'] == 'A saved room, copied from SteamVR'
    assert table['Room in your session'] == 'A saved room, loaded'
    assert table['Room settled in your session'] == 'Never in this session'
