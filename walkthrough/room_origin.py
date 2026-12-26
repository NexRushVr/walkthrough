"""What openhouse's own messages say about the room it tracked in and that room's origin base station.

The message texts are the driver's (src/runtime/room_map.cpp). They are the same in openhouse 1.0.5 and newer,
in the live log and in a replay's event rows. A message that does not match gives no answer, never a guess.

Facts hold no room id: an id carries a SteamVR universe number or the time the room was made. Stations stand in
fields called base, which a shared report relabels.
"""
from dataclasses import dataclass, field
import re

from .report import station_name

_HEX = r'([0-9A-Fa-f]{8})'
_NUMBER = r'(\d{1,9}(?:\.\d+)?)'  # a longer number is damage
# Log("Using room " + id + " (base " + Hex(serial) + ")")
USING = re.compile(rf'\bUsing room (\S+) \(base {_HEX}\)')
# Log("Created new room " + id + " (no stored room contains base " + Hex(serial) + ")") and Log("Created new room " + id)
CREATED = re.compile(rf'\bCreated new room (\S+?)(?: \(no stored room contains base {_HEX}\))?\s*$')


# "Room %s is stale: origin %08X turned %.1f deg since it was saved; learning a new room", then "Created new room"
STALE = re.compile(rf'\bRoom (\S+) is stale: origin {_HEX} turned {_NUMBER} deg since it was saved')
# "Setting %08X as the origin of room %s (pitch %.2f deg roll %.2f deg)"
SET_ORIGIN = re.compile(rf'\bSetting {_HEX} as the origin of room (\S+) \(')
# "Origin base %08X knocked (%s): relearning its place against base %08X", or "..., but no other placed base ..."
KNOCKED = re.compile(rf'\bOrigin base {_HEX} knocked \(')
# "Room solver: origin base %08X re-placed after a bump: %.1f mm, %.2f deg (%d keyframes, sigma %.1f mm)"
REPLACED = re.compile(rf'\borigin base {_HEX} re-placed after a bump: {_NUMBER} mm, {_NUMBER} deg')
# Learned places scatter by about 3 mm and 0.2 degrees. An origin placed again within this did not move.
SAME_MM, SAME_DEG = 5., .5
# RoomMap::ForgetAll: Log("Room map forgotten; learning a new room")
FORGOTTEN = re.compile(r'\bRoom map forgotten; learning a new room')
# src/runtime/session.cpp, ResetRoomLocked: "room reset (" + why + "): every base station is relearned"
RESET = re.compile(r'\broom reset \([^)]*\): every base station is relearned')
# src/openvr/driver_lighthouse.cpp, once at every driver start: "host frame: SteamVR's (...)" or "host frame: our room's, ..."
START = re.compile(r'\bhost frame: ')
# src/openvr/room_publisher.cpp, on every change: "room settled: placed ..." or "room not settled: placed ...",
# with "; waiting for its level" before " (epoch N)" while the room's level is not settled
SETTLE = re.compile(r'\broom (not )?settled: placed')
WAITING = '; waiting for its level'

LOADED, NEW, TURNED, RESET_ROOM = 'loaded', 'new', 'turned', 'reset'
SAVED = 'saved'
# A room's level needs a minute of tracking at least, and the driver waits two minutes for it before it goes on
# without. A log that ends sooner cannot show that a room never settled.
SETTLE_S = 120.
# The replay names a station once it has decoded its identity: about 8 seconds of good light, and in real recordings
# up to 40 seconds or more. A shorter recording cannot show that a station was not there.
HEARD_S = 120.


def named_room(text):
    """The id of the room this message says openhouse now tracks in, or None for any other message."""
    match = USING.search(text) or CREATED.search(text)
    return match[1] if match else None


def station(value):
    """One spelling for a station: the number the room map stores."""
    return value if isinstance(value, int) else int(value.upper().removeprefix('LHB-'), 16)


def base_name(serial):
    return None if serial is None else f'LHB-{serial:08X}'


def spoken(base, names=None):
    """A stored station inside a sentence: "base station 9". names: report.station_names() of a private report."""
    return station_name(str(base), names).replace('Base station ', 'base station ')


@dataclass
class Story:
    """What one log says about rooms, read line by line: a live session's log, or a replay's own events."""
    started: bool = False                           # the log holds the driver's start
    rooms: list = field(default_factory=list)       # [(room id, LOADED, NEW, TURNED, RESET_ROOM or None)]
    stale: list = field(default_factory=list)       # degrees the origin had turned, for each room given up
    origins: dict = field(default_factory=dict)     # room id -> station made its origin in this log
    knocked: bool = False
    replaced: bool = False
    resets: int = 0
    settled: bool | None = None                     # the last "room settled" or "room not settled" line
    waiting_level: bool | None = None               # that line says the room's level is not settled
    settled_lines: int = 0
    unsettled_lines: int = 0
    room_t: float | None = field(default=None, compare=False)   # log seconds at the first room message
    last_t: float | None = field(default=None, compare=False)   # log seconds at the last line with a time
    _before: str | None = None                      # what came before the next "Created new room"

    @property
    def seconds(self):
        """Log time from the first room message to the end of the log, or None without time stamps."""
        return None if self.room_t is None or self.last_t is None else self.last_t - self.room_t

    def read(self, text, t=None):
        if t is not None:
            self.last_t = t
        if 'oom' not in text and 'rigin base' not in text and 'host frame' not in text:
            return
        if self.room_t is None and named_room(text):
            self.room_t = t
        if START.search(text):
            self.started = True
        elif match := USING.search(text):
            self.rooms.append((match[1], LOADED))
            self._before = None
        elif match := STALE.search(text):
            self.stale.append(float(match[3]))
            self._before = TURNED
        elif match := CREATED.search(text):
            # With a base named, no saved room had the first station. Without one, the room before was given up.
            how = (RESET_ROOM if self._before == RESET_ROOM else NEW) if match[2] else (
                TURNED if self._before == TURNED else None)
            self.rooms.append((match[1], how))
            self._before = None
        elif RESET.search(text) or FORGOTTEN.search(text):
            self.resets += bool(RESET.search(text))
            self._before = RESET_ROOM
        elif match := SET_ORIGIN.search(text):
            self.origins[match[2]] = int(match[1], 16)
        elif KNOCKED.search(text):
            self.knocked = True
        elif match := REPLACED.search(text):
            if float(match[2]) < SAME_MM and float(match[3]) < SAME_DEG:
                self.knocked = False
            else:
                self.replaced = True
        elif match := SETTLE.search(text):
            self.settled = not match[1]
            self.waiting_level = WAITING in text
            self.settled_lines += self.settled
            self.unsettled_lines += not self.settled

    def watch(self, rows):
        """Read the text of (time, device, text) rows on their way to another reader."""
        for row in rows:
            self.read(row[2], row[0])
            yield row


# src/openvr/driver_lighthouse.cpp, ReportSummary(), unchanged since openhouse 1.0:
# "room " + (id or "(none)") + (", settled" or ", not settled")
INFO_ROOM = re.compile(r'^room (\S+), (not settled|settled)\s*$', re.M)
# "  %s channel %s %s: %s%s%s, %.1f mm, %d keyframes": name, channel or "?", "2.0" or "1.0", "seen" or "not seen",
# then ", not placed", ", learned" or ", learning", then ", locked" or nothing. The origin of the room in use is
# printed with 0.0 mm and 1 keyframe whether openhouse saw it or not: fixed values, not measurements.
# A bug report saved from openhouse-viewer has the same rows without "2.0" and ", locked" (its main.cpp, Summary()).
INFO_BASE = re.compile(r'^\s*(LHB-[0-9A-Fa-f]{8}) channel ([^\s:]+)(?: (\S+))?: (not seen|seen)((?:, [a-z ]+)*), '
                       r'(\d+\.\d) mm, (\d+) keyframes?\s*$', re.M)


def read_info(text):
    """The room and the base station rows in the info.txt of a bug report: the session as it was when saved."""
    room = INFO_ROOM.search(text)
    bases = {m[1].upper(): dict(seen=m[4] == 'seen', single=m[6] == '0.0' and m[7] == '1')
             for m in INFO_BASE.finditer(text)}
    return dict(room=room[1] if room else None, settled=room[2] == 'settled' if room else None, bases=bases)


def facts(saved_map, heard, replay=None, live=None, info=None, *, own_map=True, length=None):
    """What can be said about the room and its origin. None in a field means: can't tell.

    saved_map: roommap.json as it came, before any replay touched a copy. heard: names of the stations the replay
    identified. replay, live: Story of the replay's events and of the live log. info: read_info() of a bug report.
    own_map: the room map came with the recording. False for the current saved room or a clip's borrowed map.
    length: seconds of the recording, when known.
    """
    rooms = {str(room.get('id')): room for room in saved_map.get('rooms', []) if room.get('bases')}
    heard = {station(name) for name in heard}

    def stations(room):
        return {station(base['serial']) for base in room['bases']}

    def origin(room):
        found = [station(base['serial']) for base in room['bases'] if base.get('origin')]
        return found[0] if len(found) == 1 else None

    out = dict(rooms=len(rooms), sharing=sum(bool(stations(room) & heard) for room in rooms.values()),
               replay=None, session=None, same_room=None, own_map=bool(own_map))
    used = replay.rooms[-1] if replay and replay.rooms else None
    if used:
        name, how = used
        part = dict(room=None, kind=None, base=None, heard=None, stale_deg=None,
                    rooms_used=len({room for room, _ in replay.rooms}))
        if name in rooms:
            first = origin(rooms[name])
            source = rooms[name].get('source')
            part.update(room=SAVED, kind=source if source in ('steamvr', 'lh') else None, base=base_name(first))
            if first in heard:
                part['heard'] = True
            elif first is not None and stations(rooms[name]) & heard and (length is None or length >= HEARD_S):
                part['heard'] = False  # others of this room were identified, so the replay was able to
        elif how != LOADED:
            # The replay made this room itself: the map as it came had none for the first station it identified.
            first = replay.origins.get(name)
            part.update(room=NEW, kind='lh', base=base_name(first), heard=True if first is not None else None,
                        stale_deg=replay.stale[-1] if how == TURNED and replay.stale else None)
        out['replay'] = part
    if live is not None or info is not None:
        last = live.rooms[-1] if live and live.rooms else None
        told = info['room'] if info and info['room'] not in (None, '(none)') else None
        name = told or (last[0] if last else None)
        part = dict(room=None, base=None, seen=None, settled=None, ever_settled=None, waiting_level=None,
                    stale_deg=None, knocked=False, replaced=False, resets=0, rooms_used=0, other_rooms=None)
        if live:
            part.update(knocked=live.knocked, replaced=live.replaced, resets=live.resets,
                        rooms_used=len({room for room, _ in live.rooms}))
            # The log must end in the room the report names. A log without the driver's start can have lost a
            # reset before its first line, so it cannot say that a room was simply new.
            if last and last[0] == name and (live.started or last[1] != NEW):
                part['room'] = last[1]
                if last[1] == TURNED and live.stale:
                    part['stale_deg'] = live.stale[-1]
            if not told or (last and last[0] == told):
                part.update(settled=live.settled, waiting_level=live.waiting_level)
                if live.settled_lines:
                    part['ever_settled'] = True
                elif (live.started and live.unsettled_lines and len({room for room, _ in live.rooms}) == 1
                      and live.seconds is not None and live.seconds >= SETTLE_S):
                    part['ever_settled'] = False  # the whole session in one room, and not one "room settled"
        if told:
            part['settled'] = info['settled']
        if name in rooms:
            first = origin(rooms[name])
            part['base'] = base_name(first)
            row = info['bases'].get(part['base']) if info else None
            if row:
                part['seen'] = row['seen']
            present = heard | {station(base) for base, row in (info['bases'] if info else {}).items() if row['seen']}
            part['other_rooms'] = sum(1 for key, room in rooms.items() if key != name and stations(room) & present)
        out['session'] = part
        if used and name and out['replay']['room']:
            out['same_room'] = used[0] == name
    return out


@dataclass(frozen=True)
class Notice:
    code: str
    check: bool     # worth checking. Otherwise a plain note. None of these proves a fault.
    text: str
    steps: tuple
    unsure: bool = False  # true of the room map that was used, which may not be the session's own


SETUP_AGAIN = 'You may have to set up your play space and any headset calibration again.'
# Goes after "Only if ...: ". The driver empties its room map at once and has no undo, so the copy comes first. Its
# bug report holds config/roommap.json (src/report/bug_report.cpp).
RESET_ROOM_STEP = ('first save a bug report in openhouse (Save last 5 minutes). It keeps a copy of your room map. Then use '
                   'Reset room. openhouse forgets every saved room and picks a new origin. ' + SETUP_AGAIN)
ABSENT_STEPS = ('If that station is asleep, unplugged or blocked, wake it or clear its view, then restart SteamVR. Also '
                'make sure that no other station uses its channel.',
                'If you no longer use that station, tracking still works from the others, but openhouse may not be able '
                'to level the room without it.',
                'Only if you no longer use that station and your floor or play space is wrong: ' + RESET_ROOM_STEP)
# The driver compares the station's tilt sensor with the saved room. That can differ with the station untouched.
LOOK = ('If it hangs as before, nothing needs fixing: its tilt sensor can simply read differently from the saved '
        'room.')
OWN_MAP = 'If this recording has its own room map or bug-report ZIP, open it with that.'
OTHER_MAP = ('The room map used here was not saved with this recording. If the room was set up again in between, this '
             'says nothing about that session.')
UNSURE = "Can't tell"
EXPLANATION = ('openhouse measures every position in your room from one base station, called the origin. It is the '
               'station the room was first learned from. It is not a setting, and it is not a better or worse '
               'station than the others. openhouse always lists it with 0.0 mm and 1 keyframe: fixed values, not '
               'measurements. If openhouse ever learns the room again, another station can become the origin, and '
               'you may have to set up your play space and any headset calibration again.')
OLD_REPORT = 'This report does not say which base station is the origin. Open the recording again to see it.'
NO_ROOM_MAP = 'The example has no saved room map, so it has no origin to show.'


def replay_saw_origin(facts):
    """The replay heard the origin of the very room the session used, whatever the bug report says about it."""
    return bool(facts and facts.get('same_room') and (facts.get('replay') or {}).get('heard'))


def notices(facts, name=spoken):
    """What is worth saying about the room and its origin. name() turns a stored station into the words shown."""
    if not facts:
        return []
    replay, session, out = facts.get('replay') or {}, facts.get('session') or {}, []
    same = facts.get('same_room')
    absent = None
    # With a borrowed room map the replay's findings are about that map. Say them, but not as a warning.
    own = facts.get('own_map') is not False
    lead = () if own else (OTHER_MAP,)
    if replay.get('room') == NEW and replay.get('stale_deg') is not None:
        out.append(Notice('replay-origin-turned', own,
                          'The origin station may have been turned or bumped: in the replay, its tilt sensor reads '
                          f"{replay['stale_deg']:.0f} degrees off the saved room. The replay learned the room again "
                          'by itself.',
                          (*lead, 'If you moved or re-aimed that station after this room map was saved, this is '
                                  'expected.', OWN_MAP, 'If neither applies, look at the station. ' + LOOK), not own))
    elif replay.get('room') == NEW:
        out.append(Notice('map-has-no-room', own,
                          'No saved room in this room map has the base station the replay saw first, so the replay '
                          'learned the room again by itself.',
                          (*lead, OWN_MAP, 'Until then, station places on the maps here can differ from what your '
                                           'session used.'), not own))
    elif replay.get('room') == SAVED and replay.get('heard') is False:
        absent = replay.get('base')
        used = same and session.get('seen')  # the recording can be the last minutes only
        # A station in use, or a map from another day, is no reason to reset the room.
        steps = ABSENT_STEPS[:1] if used else ABSENT_STEPS if own else ABSENT_STEPS[:2]
        out.append(Notice('origin-not-heard', own,
                          f'The origin base station of this room ({name(absent)}) was not seen in this recording.'
                          + (' The bug report says that openhouse did see it in your session.' if used else ''),
                          (*lead, *steps), not own))
    if absent is None and session.get('seen') is False and not replay_saw_origin(facts):
        absent = session.get('base')
        out.append(Notice('origin-not-seen', True,
                          f'The origin base station of the room your session used ({name(absent)}) was not seen in '
                          'that session.', ABSENT_STEPS))
    if session.get('room') == NEW and session.get('other_rooms'):
        out.append(Notice('new-room-beside-saved', True,
                          'openhouse made a new room in this session although a saved room already has some of '
                          'these base stations.',
                          ('This happens when the first base station openhouse sees is one no saved room knows, for '
                           'example because the usual stations were still asleep.',
                           'Next time, wake your usual stations and wait until they are spinning before you start '
                           'SteamVR.',
                           'Your play space and any headset calibration were made for the old room. If openhouse '
                           'keeps using the new room, you may have to set them up again.')))
    if session.get('room') == TURNED and session.get('stale_deg') is not None:
        out.append(Notice('origin-turned', True,
                          'The origin station may have been turned or bumped: its tilt sensor reads '
                          f"{session['stale_deg']:.0f} degrees off the saved room. openhouse started a new room in "
                          'this session.',
                          ('Look at the station first. ' + LOOK,
                           'If you moved it on purpose, that is fine too. Fix its mount only if it sits loose or has '
                           'tipped.',
                           'You may have to set up your play space and any headset calibration again for the new '
                           'room.')))
    if (replay.get('rooms_used') or 0) > 1 and replay.get('stale_deg') is None:
        out.append(Notice('replay-changed-rooms', False, 'The replay changed rooms during this recording.',
                          ('The maps here show its last room. Paths from before the change can be in the wrong place.',)))
    # A session that went from one room to another may well have used the replay's room before its last one.
    if same is False and replay.get('room') == SAVED and (session.get('rooms_used') or 0) <= 1:
        out.append(Notice('another-room', True,
                          'The replay tracked in another saved room than your session did.',
                          ('Station places and paths on the maps here are in the room the replay used. They can '
                           'differ from what you saw in VR.',
                           'Nothing in your setup needs fixing for this.')))
    if session.get('ever_settled') is False:
        text = 'openhouse never reported this room as settled in this session.'
        if session.get('waiting_level'):
            text += (" It was still waiting for the room's level, which it learns from trackers that see the origin "
                     'base station.')
            if (absent is not None and same is not False and session.get('seen') is not True
                    and session.get('base') in (None, absent)):
                text += ' That station was not seen' + ('.' if session.get('seen') is False else ' in this recording.')
        out.append(Notice('never-settled', True, text,
                          ('Tracking can still work. Tools that wait for a settled room may keep waiting.',
                           'If you report this to the openhouse developers, send this bug report along.')))
    if session.get('room') == RESET_ROOM or session.get('resets'):
        out.append(Notice('room-reset', False,
                          'The room was reset in this session. The room and its origin are new.', (SETUP_AGAIN,)))
    if session.get('knocked') or session.get('replaced'):
        out.append(Notice('origin-moved', False,
                          'The origin station may have been bumped during this session.'
                          + (' openhouse placed it again.' if session.get('replaced') else ''),
                          ('Look whether it still sits firmly. If it does, nothing needs fixing.',)))
    return out


def rows(facts, name=spoken):
    """The plain facts as (label, value) pairs, for a report made with these facts."""
    replay, session = facts.get('replay') or {}, facts.get('session') or {}
    base, heard = replay.get('base'), replay.get('heard')
    kinds = {'steamvr': 'A saved room, copied from SteamVR', 'lh': 'A saved room, learned by openhouse'}
    began = {LOADED: 'A saved room, loaded', NEW: 'A new room, made in this session',
             TURNED: 'A new room, made because the origin station may have turned',
             RESET_ROOM: 'A new room, made after a room reset'}
    count = facts.get('rooms') or 0
    saved = f'{count} in the room map'
    if count > 1:
        saved += f", {facts.get('sharing') or 0} of them with base stations of this recording"
    settled = ('Yes' if session.get('settled') else 'Never in this session' if session.get('ever_settled') is False
               else 'Not at the end' if session.get('settled') is False else UNSURE)
    station = name(base) if base else UNSURE
    return [
        ('Origin station', station[:1].upper() + station[1:]),
        ('Seen in this recording', UNSURE if heard is None else 'Yes' if heard else 'No'),
        ('Room in the replay', 'A new room the replay learned by itself' if replay.get('room') == NEW else
         kinds.get(replay.get('kind'), 'A saved room') if replay.get('room') == SAVED else UNSURE),
        ('Room in your session', began.get(session.get('room'), UNSURE if session else
                                           UNSURE + " without the session's driver log")),
        ('Room settled in your session', settled),
        ('Saved rooms', saved),
    ]
