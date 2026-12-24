"""About > Create Start menu shortcut after an update: the old shortcut is in the way, and About leads to it."""

import pytest

pytest.importorskip('imgui_bundle')
from imgui_bundle import imgui

from test_app_safety import app, frames, press  # noqa: F401  (app is a fixture)
from walkthrough.app import shell


@pytest.fixture
def programs(tmp_path, monkeypatch):
    folder = tmp_path / 'Programs'
    folder.mkdir()
    monkeypatch.setattr(shell, 'available', lambda: True)
    monkeypatch.setattr(shell, 'programs_folder', lambda: folder)
    monkeypatch.setattr(shell, 'launch_target', lambda: ('pythonw.exe', '-m walkthrough.app', tmp_path, 'icon'))
    monkeypatch.setattr(shell, '_write_link', lambda path, *target: path.write_bytes(b'L\0\0\0'))
    return folder


def buttons(render, monkeypatch):
    seen = []
    button = imgui.button
    with monkeypatch.context() as patch:
        patch.setattr(imgui, 'button', lambda label, *args: seen.append(label) or button(label, *args))
        render()
    return seen


def test_new_shortcut_says_to_keep_the_folder(app, programs):
    app.create_shortcut()
    assert app.shortcut_note == ('Added Walkthrough to the Start menu. Pin it from there to keep its icon. '
                                 'It starts this copy of Walkthrough, so keep the folder it is in.')
    assert [path.name for path in programs.iterdir()] == [shell.SHORTCUT]


def test_old_shortcut_in_the_way_can_be_found_from_about(app, programs, monkeypatch):
    opened = []
    monkeypatch.setattr('os.startfile', opened.append, raising=False)
    (programs / shell.SHORTCUT).write_bytes(b'from the version before')
    with frames(app) as render:
        press(render, 'About')
        assert 'Open Start menu folder' not in buttons(render, monkeypatch)
        press(render, 'Create Start menu shortcut')
        press(render, 'Create shortcut')
        assert app.shortcut_note == shell.EXISTS
        assert 'Open Start menu folder' in buttons(render, monkeypatch)
        press(render, 'Open Start menu folder')
        assert opened == [programs] and not app.error
        # Walkthrough deleted nothing. Once the player removed the old one, the same button makes the new one.
        assert (programs / shell.SHORTCUT).read_bytes() == b'from the version before'
        (programs / shell.SHORTCUT).unlink()
        press(render, 'Create Start menu shortcut')
        press(render, 'Create shortcut')
        assert app.shortcut_note.startswith('Added Walkthrough')
        assert 'Open Start menu folder' not in buttons(render, monkeypatch)
        press(render, 'Close')
    assert not app.draw_failures


def test_missing_start_menu_folder_shows_only_the_fixed_message(app, programs, monkeypatch):
    opened = []
    monkeypatch.setattr('os.startfile', opened.append, raising=False)
    monkeypatch.setattr(shell, 'programs_folder', lambda: None)
    app.open_start_menu()
    assert not opened and app.error and app.status == 'Could not open the folder. Check access and try again.'
