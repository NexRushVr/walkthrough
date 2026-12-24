"""Documents and Downloads are asked from Windows, so a folder kept in OneDrive or on another drive is found.

Every other test runs with the lookup switched off (conftest.py) and so with the folders under the home folder.
"""

from pathlib import Path
import sys

import pytest

from walkthrough import known_folders, replay
from walkthrough.known_folders import _ask_windows as ask_windows  # the real lookup, before conftest replaces it

NETWORK = '\\\\server\\share\\'


@pytest.fixture
def moved(tmp_path, monkeypatch):
    """A home folder whose Documents and Downloads were moved elsewhere, as OneDrive backup does."""
    home = tmp_path / 'home'
    folders = {known_folders.DOCUMENTS[0]: tmp_path / 'OneDrive' / 'Documents',
               known_folders.DOWNLOADS[0]: tmp_path / 'other drive' / 'Downloads'}
    for folder in (home, *folders.values()):
        folder.mkdir(parents=True)
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: home))
    monkeypatch.setattr(known_folders, '_ask_windows', lambda guid: str(folders[guid]))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))
    monkeypatch.setenv('APPDATA', str(tmp_path / 'roaming'))
    monkeypatch.setenv('PATH', '')
    for name in ('OPENHOUSE_HOME', 'ProgramFiles', 'ProgramFiles(x86)'):
        monkeypatch.delenv(name, raising=False)
    return home, folders[known_folders.DOCUMENTS[0]], folders[known_folders.DOWNLOADS[0]]


def test_moved_folders_are_used(moved):
    _, documents, downloads = moved
    assert known_folders.documents() == documents and known_folders.downloads() == downloads


@pytest.mark.parametrize('answer', [None, '', 'Documents', NETWORK + 'Documents', NETWORK.replace('\\', '/') + 'Documents'])
def test_no_usable_answer_gives_the_folder_under_home(moved, monkeypatch, answer):
    if answer and answer != 'Documents' and sys.platform != 'win32':
        pytest.skip('only Windows gives a network answer')
    home, _, _ = moved
    monkeypatch.setattr(known_folders, '_ask_windows', lambda guid: answer)
    assert known_folders.documents() == home / 'Documents' and known_folders.downloads() == home / 'Downloads'


def test_a_failed_lookup_gives_the_folder_under_home(moved, monkeypatch):
    home, _, _ = moved

    def broken(guid):
        raise OSError('no shell')

    monkeypatch.setattr(known_folders, '_ask_windows', broken)
    assert known_folders.documents() == home / 'Documents' and known_folders.downloads() == home / 'Downloads'


def test_other_systems_are_never_asked(moved, monkeypatch):
    home, _, _ = moved
    monkeypatch.setattr(known_folders, '_ask_windows', ask_windows)
    monkeypatch.setattr(sys, 'platform', 'linux')
    assert ask_windows(known_folders.DOCUMENTS[0]) is None
    assert known_folders.documents() == home / 'Documents' and known_folders.downloads() == home / 'Downloads'


@pytest.mark.skipif(sys.platform != 'win32', reason='asks Windows')
def test_windows_answers_without_touching_the_folder():
    for guid, _ in (known_folders.DOCUMENTS, known_folders.DOWNLOADS):
        assert Path(ask_windows(guid)).is_absolute()
    assert ask_windows('00000000-0000-0000-0000-000000000000') is None  # not a known folder


def test_the_lookup_is_off_in_other_tests(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path))
    assert known_folders._ask_windows is not ask_windows
    assert known_folders.documents() == tmp_path / 'Documents' and known_folders.downloads() == tmp_path / 'Downloads'


def test_recording_picker_opens_reports_in_a_moved_documents_folder(moved, tmp_path):
    pytest.importorskip('imgui_bundle')
    from walkthrough.app.main import App

    home, documents, _ = moved
    (home / 'Documents').mkdir()  # the empty folder a move can leave behind
    reports = documents / 'openhouse reports'
    reports.mkdir()
    app = App(tmp_path / 'results', tmp_path / 'scratch')
    opened = []
    app._pick_file = lambda title, folder, filters, action: opened.append(folder)
    app.pick_recording()
    assert app.bug_reports == reports and opened == [reports]


def test_lhtool_picker_opens_a_moved_downloads_folder(moved, tmp_path):
    pytest.importorskip('imgui_bundle')
    from walkthrough.app.main import App

    _, _, downloads = moved
    app = App(tmp_path / 'results', tmp_path / 'scratch')
    opened = []
    app._pick_file = lambda title, folder, *rest: opened.append(folder)
    app.pick_lhtool()
    assert opened == [downloads]


def test_release_extracted_in_a_moved_downloads_folder_is_found(moved):
    home, _, downloads = moved
    for folder in (downloads, home / 'Downloads'):  # the one under home is no longer where the browser saves
        apps = folder / 'openhouse-windows-x64' / 'apps'
        apps.mkdir(parents=True)
        (apps / 'lhtool.exe').write_bytes(b'MZ')
    found = replay.local_path(downloads / 'openhouse-windows-x64' / 'apps' / 'lhtool.exe')
    assert replay._lhtool_candidates() == [(found, True)]


def test_unusable_moved_downloads_does_not_hide_an_installed_tool(moved, tmp_path, monkeypatch):
    installed = tmp_path / 'local' / 'openhouse' / 'package' / 'apps' / 'lhtool.exe'
    installed.parent.mkdir(parents=True)
    installed.write_bytes(b'MZ')

    def no_home(cls):
        raise RuntimeError('no home')

    monkeypatch.setattr(known_folders, '_ask_windows', lambda guid: NETWORK + 'Downloads')
    monkeypatch.setattr(Path, 'home', classmethod(no_home))
    assert replay._lhtool_candidates() == [(replay.local_path(installed), False)]
