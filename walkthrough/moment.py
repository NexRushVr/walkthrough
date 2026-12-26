"""Clock times for moments in a recording: "at 21:43:12, about 3 minutes before you saved".

openhouse puts the PC's local time into the name of a recording: the second of saving for the last minutes, the second
of the start for a recorded session. The report knows the real length, so a position has a clock time. That holds only
when nothing is missing at either end, when this PC has the time zone of the PC that recorded it, and when no change
between winter and summer time is near. All of that is checked here. When a check fails there is no clock time.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
import lzma
import os
import re
import zipfile
import zlib

from . import catalog, replay

INFO_BYTES = 1 << 16  # of the info.txt in a bug report
GAP_S = 3.        # a session's name, length and end have to agree this well, or some of it is missing
SAME_CLOCK_S = 600.  # a report and its text may be this far apart: writing takes a while, zones differ by more
SHIFT_H = 3       # no change of the local time this close to the recording
SAVED_LINE = re.compile(rb'^saved (\d{4}-\d\d-\d\d \d\d:\d\d:\d\d)\r?$', re.M)
NAMED = re.compile(rb'^recording: (recording-\d{8}-\d{6}[A-Za-z0-9-]{0,40}\.lhraw)(?:\.gz)?\r?$', re.M)
CONNECTED = re.compile(rb'^ +LHR-.*: connected, ', re.M)
LAST = re.compile(r'-last\.lhraw', re.I)
TYPED = re.compile(r'(\d{1,2})[:.](\d\d)(?:[:.](\d\d))?\s*(?:([ap])\.?\s?m\.?)?', re.I)
EXAMPLE = 'Type a time like 21:43 or 21:43:12.'


def local_offset(moment):
    """This PC's distance from UTC at a local time."""
    return moment.astimezone().utcoffset()


def _steady(start, end):
    """No change between winter and summer time near the recording, where one local time can mean two moments."""
    margin = timedelta(hours=SHIFT_H)
    try:
        return len({local_offset(t) for t in (start - margin, start, end, end + margin)}) == 1
    except (OSError, OverflowError, ValueError):
        return False


def _apart(a, b):
    return abs((a - b).total_seconds())


def _saved(note):
    """When a bug report was written, by the clock of the PC that wrote it. note: its info.txt."""
    found = SAVED_LINE.search(note)
    return datetime.strptime(found[1].decode('ascii'), '%Y-%m-%d %H:%M:%S') if found else None


def _whole(note, end, last):
    """Whether the recording runs up to the moment of saving, so that nothing is missing at either end."""
    saved = _saved(note)
    if saved is None:
        return False
    if last:
        # A device that was on sent data until the save. With all of them off, the recording ends some time before it.
        return CONNECTED.search(note) is not None and _apart(saved, end) <= SAME_CLOCK_S
    return _apart(saved, end) <= GAP_S


def _named_start(name, duration, cut_off):
    """When a recording began by its name, or None. The name leaves out the fraction of the second."""
    start = catalog.capture_start(name, duration) if duration > 0 else None
    if start is None or cut_off and LAST.search(name):
        return None  # the end of a cut-off file is not the moment of saving
    return start + timedelta(seconds=.5)


def start_in_report(name, duration, note, on, *, cut_off=False):
    """When the recording in a bug report began, by the clock of the PC that made it, or None. Its logs have the same
    clock, so this needs no file time and no time zone.

    The name has the second in which a session began or the last minutes were saved. The recording has data from then
    when a device was on: on(time) is what the live log says about that. The report can be much younger, because
    openhouse packs the newest recording when none is running. Without a device the length has to reach the save."""
    try:
        start, last = _named_start(name, duration, cut_off), LAST.search(name)
        if start is None:
            return None
        end, saved = start + timedelta(seconds=duration), _saved(note)
        sure = saved is not None and end <= saved + timedelta(seconds=GAP_S) and on(end if last else start)
        return start if sure or _whole(note, end, last) else None
    except (OverflowError, ValueError):
        return None


def _file_times(path):
    """When the file was finished and when it was made, by this PC's clock."""
    info = path.stat()
    born = getattr(info, 'st_birthtime', info.st_ctime if os.name == 'nt' else None)
    return datetime.fromtimestamp(info.st_mtime), born and datetime.fromtimestamp(born)


def _check(source, start, end, last):
    """(the clock in the name is this PC's and nothing is missing, the recording ends at the moment of saving)

    A file name holds the recording PC's clock. Windows shows the time of the last write by this PC's clock. They agree
    only in the same time zone, and only until something renames, extracts or downloads the file.

    Zip files and many memory sticks keep the local time of the PC that wrote them, without its zone. Unpacked or copied
    here, that time looks like this PC's. It has whole seconds only. A file that openhouse wrote here has a fraction."""
    path = replay.local_path(source.recording if isinstance(source, replay.Inputs) else source)
    finished, born = _file_times(path)
    exact = finished.microsecond > 0
    if path.suffix.lower() == '.zip':
        with zipfile.ZipFile(path) as archive, archive.open('info.txt') as info:
            note = info.read(INFO_BYTES)
        whole = _whole(note, end, last)
        return whole and exact and _apart(_saved(note), finished) <= SAME_CLOCK_S, whole and last
    # Nothing in a loose file shows that a device was still on when the last minutes were saved.
    here = (exact and not last and born is not None
            and _apart(born, start) <= GAP_S and _apart(finished, end) <= GAP_S)
    return here, False


@dataclass(frozen=True)
class Clock:
    """What is known about the time of day in one recording. Without a start there are no clock times."""
    duration: float
    start: datetime | None = None
    saved: bool = False  # it is the last minutes and ends at the moment of saving

    def __bool__(self):
        return self.start is not None or self.saved

    def time(self, t):
        return f'{self.start + timedelta(seconds=t):%H:%M:%S}' if self.start else ''

    def before(self, t):
        """How long before the save. Only for the last minutes: a session's end says nothing about a problem."""
        if not self.saved:
            return ''
        left = max(0, round(self.duration - t))
        length = f'about {round(left / 60)} minutes' if left >= 90 else f'{left} seconds' if left > 1 else 'just'
        return f"{length} before {'you' if self.start else 'it was'} saved"

    def when(self, t):
        """ "at 21:43:12, about 3 minutes before you saved", or as much of it as is certain."""
        time = self.time(t)
        return ', '.join(filter(None, (time and 'at ' + time, self.before(t))))

    def find(self, text):
        """The position of a typed clock time: (seconds, True when it names the second). ValueError says what to type."""
        typed = TYPED.fullmatch(text.strip())
        hour, minute, second = (int(part or 0) for part in typed.group(1, 2, 3)) if typed else (99, 0, 0)
        half = typed[4].lower() if typed and typed[4] else ''
        if hour > 23 or minute > 59 or second > 59 or half and not 1 <= hour <= 12:
            raise ValueError(EXAMPLE)
        exact = typed[3] is not None
        # 9:43 is read as 09:43 first, then as 21:43.
        hours = ([hour % 12 + (12 if half == 'p' else 0)] if half else
                 [hour, (hour + 12) % 24] if 1 <= hour <= 12 else [hour])
        midnight = self.start.replace(hour=0, minute=0, second=0, microsecond=0)
        for hour in hours:
            for day in (0, 1):  # a recording can run past midnight
                t = (midnight + timedelta(days=day, hours=hour, minutes=minute, seconds=second)
                     - self.start).total_seconds()
                if -(1 if exact else 60) < t <= self.duration:
                    return max(0., t), exact
        raise ValueError(f'That is outside this recording. It runs from {self.time(0)} to {self.time(self.duration)}.')

    def minute_end(self, t):
        """The position where the clock minute around t ends."""
        minute = (self.start + timedelta(seconds=t)).replace(second=0, microsecond=0)
        return (minute + timedelta(minutes=1) - self.start).total_seconds()


def read(source, name, duration, *, cut_off=False):
    """The clock of an opened recording, from the name in its report and the file it came from.

    Never call this for a report with hidden IDs. A copy, a clip and a renamed file have no clock time."""
    name = f'{name}.lhraw'
    last = LAST.search(name) is not None
    try:
        start = _named_start(name, duration, cut_off)
        if start is None or source is None:
            return Clock(duration)
        end = start + timedelta(seconds=duration)
        here, saved = _check(source, start, end, last)
        return Clock(duration, start if here and _steady(start, end) else None, saved)
    except (OSError, OverflowError, ValueError, KeyError, RuntimeError, NotImplementedError, EOFError,
            zipfile.BadZipFile, zlib.error, lzma.LZMAError):
        return Clock(duration)
