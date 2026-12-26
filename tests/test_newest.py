"""The newest recording in openhouse's report folder. It is only named, never opened."""

from datetime import datetime
import os
from types import SimpleNamespace
from zipfile import ZipFile

import pytest

import look_fixture as made
from walkthrough import newest

NOW = datetime(2000, 1, 2, 22, 0).timestamp()


def saved(folder, stamp, *, recording=True, name=None, age=600):
    path = folder / (name or f'openhouse-report-{stamp}-1234.zip')
    if recording:
        made.report(path)
    else:
        with ZipFile(path, 'w') as archive:
            archive.writestr('info.txt', made.info())
    os.utime(path, (NOW - age, NOW - age))
    return path


def test_newest_by_the_time_in_its_name(tmp_path):
    assert newest.find(tmp_path / 'absent', now=NOW) is None and newest.find(tmp_path, now=NOW) is None
    saved(tmp_path, '20000102-203000', age=1)  # copied later, saved earlier
    wanted = saved(tmp_path, '20000102-214312')
    saved(tmp_path, '20000102-215000', recording=False)  # a report without a recording
    saved(tmp_path, '20270102-215000')  # from a PC with another clock
    for name in ('notes.zip', 'openhouse-report-20000102-215959-1234-walkthrough.zip', 'openhouse-report-20009999-215959-1.zip'):
        saved(tmp_path, '', name=name)
    (tmp_path / 'openhouse-report-20000102-215500-1.zip').mkdir()
    found = newest.find(tmp_path, now=NOW)
    assert (found.path, found.saved, found.ready) == (wanted, datetime(2000, 1, 2, 21, 43, 12), True)


def test_a_report_that_openhouse_is_still_writing(tmp_path):
    older = saved(tmp_path, '20000102-210000')
    path = saved(tmp_path, '20000102-215900')
    whole = path.read_bytes()
    path.write_bytes(whole[:200])
    os.utime(path, (NOW - 3, NOW - 3))
    found = newest.find(tmp_path, now=NOW)
    assert found.path == path and not found.ready
    assert newest.find(tmp_path, now=NOW + 600).path == older  # it never was finished
    path.write_bytes(whole)
    os.utime(path, (NOW - 1, NOW - 1))
    done = newest.find(tmp_path, found, now=NOW)
    assert done.path == path and done.ready


def test_the_last_answer_is_not_opened_again(tmp_path, monkeypatch):
    saved(tmp_path, '20000102-214312')
    known = newest.find(tmp_path, now=NOW)
    monkeypatch.setattr(newest, '_holds_recording', lambda path: pytest.fail('opened again'))
    assert newest.find(tmp_path, known, now=NOW) is known


def test_a_file_that_onedrive_would_have_to_fetch_is_not_opened(tmp_path, monkeypatch):
    path = saved(tmp_path, '20000102-214312')
    away = SimpleNamespace(st_mode=path.stat().st_mode, st_file_attributes=0x400020)
    monkeypatch.setattr(newest, '_reports', lambda folder: [(datetime(2000, 1, 2, 21, 43), 0., path.name, away)])
    monkeypatch.setattr(newest, '_holds_recording', lambda path: pytest.fail('fetched from OneDrive'))
    assert newest.find(tmp_path, now=NOW).path == path


def test_network_folders_are_never_asked(monkeypatch):
    monkeypatch.setattr(newest.os, 'scandir', lambda folder: pytest.fail('asked the network'))
    assert newest.find('//server/share/openhouse reports', now=NOW) is None


@pytest.mark.parametrize('now,text', [
    (datetime(2000, 1, 2, 22, 0), 'saved at 21:43'), (datetime(2000, 1, 3, 0, 5), 'saved yesterday at 21:43'),
    (datetime(2000, 1, 9, 9, 0), 'saved on 2 January at 21:43'), (datetime(2027, 1, 3, 9, 0), 'saved on 2 January 2000 at 21:43')])
def test_when_it_was_saved(now, text):
    assert newest.Newest(None, datetime(2000, 1, 2, 21, 43, 12)).when(now) == text
