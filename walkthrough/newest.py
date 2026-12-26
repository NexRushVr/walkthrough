"""The newest recording in openhouse's own report folder, for the offer on Home. Nothing is opened or changed.

openhouse names a report after the PC's local time when it was saved, and writes it straight to its final name. So a
report without its list of files at the end is one that openhouse is still writing.
"""
from dataclasses import dataclass
from datetime import datetime, timedelta
import os
from pathlib import Path
import re
import stat
import time
import zipfile

from . import replay

NAME = re.compile(r'openhouse-report-(\d{8}-\d{6})(?:-\d{1,10})?\.zip', re.I)
LOOKS = 5         # reports without a recording that are passed over before giving up
WRITING_S = 120.  # an unfinished report that nobody wrote to for this long stays unfinished
ELSEWHERE = 0x1000 | 0x400000  # offline, or recall on data access: OneDrive would have to fetch the file first


@dataclass(frozen=True)
class Newest:
    path: Path
    saved: datetime
    ready: bool = True  # False while openhouse is still writing it

    def when(self, now=None):
        """ "saved at 21:43", with the day when it was not today. """
        now = now or datetime.now()
        days = (now.date() - self.saved.date()).days
        day = ('' if days == 0 else 'yesterday ' if days == 1 else
               f"on {self.saved.day} {MONTHS[self.saved.month - 1]}{'' if self.saved.year == now.year else f' {self.saved.year}'} ")
        return f'saved {day}at {self.saved:%H:%M}'


MONTHS = ('January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November',
          'December')


def _reports(folder):
    """(time in the name, file name, its details), newest first."""
    found = []
    with os.scandir(folder) as entries:
        for entry in entries:
            if not (match := NAME.fullmatch(entry.name)):
                continue
            try:
                saved = datetime.strptime(match[1], '%Y%m%d-%H%M%S')
                info = entry.stat(follow_symlinks=False)
            except (OSError, ValueError):
                continue
            if stat.S_ISREG(info.st_mode):
                found.append((saved, info.st_mtime, entry.name, info))
    return sorted(found, key=lambda row: row[:3], reverse=True)


def _holds_recording(path):
    """Whether this report has exactly one recording. None when its list of files is not there yet, or is damaged."""
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
    except (zipfile.BadZipFile, OSError, ValueError, NotImplementedError):
        return None
    return sum(name.startswith('recording/') and name.count('/') == 1
               and replay._capture_stem(name.split('/')[1]) is not None for name in names) == 1


def find(folder, known=None, now=None):
    """The newest report with a recording, or None. Reads names and the list of files inside, never a recording.

    known: the last answer. While that report is still the newest, it is not opened again."""
    now = time.time() if now is None else now
    try:
        folder = replay.local_path(folder)
        reports = _reports(folder)
    except (OSError, ValueError, RuntimeError):
        return None
    latest = datetime.fromtimestamp(now) + timedelta(minutes=5)
    for saved, written, name, info in [row for row in reports if row[0] <= latest][:LOOKS]:
        path = folder / name
        if known is not None and known.ready and known.path == path:
            return known
        if getattr(info, 'st_file_attributes', 0) & ELSEWHERE:
            return Newest(path, saved)  # looking inside would make OneDrive fetch it
        holds = _holds_recording(path)
        if holds:
            return Newest(path, saved)
        if holds is None and now - written < WRITING_S:
            return Newest(path, saved, ready=False)
    return None
