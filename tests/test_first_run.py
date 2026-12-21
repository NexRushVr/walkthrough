"""What a new player sees on the first run, from the README steps."""
from pathlib import Path
import sys

import pytest

from walkthrough import cli, replay


@pytest.mark.parametrize('command', [['run'], ['run', '--anonymize'], ['trim', '--from', '1', '--to', '2']])
def test_missing_recording_gets_the_plain_message(tmp_path, capsys, command):
    # A typo in the path used to show a raw [Errno 2] from hashing the zip.
    missing = tmp_path / 'path to' / 'openhouse-report.zip'
    out = tmp_path / ('out.zip' if command[0] == 'trim' else 'out')
    assert cli.main([command[0], str(missing), *command[1:], '--out', str(out)]) != 0
    error = capsys.readouterr().err
    assert replay.NOT_FOUND in error and 'Copy as path' in error
    assert 'Errno' not in error and str(missing) not in error
    assert cli.error_message(FileNotFoundError(replay.NOT_FOUND), True) == replay.NOT_FOUND


def test_missing_lhtool_first_sentence_says_what_to_do():
    first = replay.APP_MISSING_LHTOOL.split('. ')[0]
    assert 'openhouse Windows release zip' in first and 'Downloads' in first
    assert replay.RELEASES in replay.APP_MISSING_LHTOOL and replay.TOOL_PICKER in replay.APP_MISSING_LHTOOL


def test_app_messages_for_missing_lhtool():
    pytest.importorskip('imgui_bundle')
    from walkthrough.app import safety

    assert safety.failure('report', replay.MissingLHTool(replay.MISSING_LHTOOL)) == replay.APP_MISSING_LHTOOL
    assert safety.failure('report', ValueError(replay.MISSING_LHTOOL)) == replay.APP_MISSING_LHTOOL
    # A tool picked by hand that has gone away: searching Downloads cannot help.
    with pytest.raises(replay.PickedToolMissing) as gone:
        replay.find_lhtool(Path(__file__).with_name('no-lhtool.exe'))
    wrapped = replay.MissingLHTool(replay.MISSING_LHTOOL)
    wrapped.__cause__ = gone.value  # how prepare() reports it to the app
    assert safety.failure('report', wrapped) == replay.PICKED_MISSING
    assert 'Search for lhtool automatically' in replay.PICKED_MISSING


def test_replay_settings_line_is_right_on_every_page(tmp_path, monkeypatch):
    pytest.importorskip('imgui_bundle')
    from walkthrough.app import main

    monkeypatch.setattr(replay, '_lhtool_candidates', lambda: [])
    monkeypatch.setattr(replay, 'live_driver_build', lambda: None)
    _, info, _ = main.App._tool_display(None, False, False)
    assert 'Choose replay tool... (Advanced > Replay settings)' in info and replay.TOOL_PICKER not in info


def test_install_hint_names_the_running_python():
    pytest.importorskip('imgui_bundle')
    from walkthrough.app import safety

    version = f'py -{sys.version_info[0]}.{sys.version_info[1]} -m pip install ".[app]"'
    if sys.version_info < (3, 13):
        assert version in safety.INSTALL_APP and 'python -m pip install ".[app]"' in safety.INSTALL_APP
    assert 'py -3.12 -m pip install ".[app]"' in safety.NO_WHEELS and 'py -3.13' not in safety.NO_WHEELS


def test_lhtool_picker_starts_in_downloads(tmp_path, monkeypatch):
    pytest.importorskip('imgui_bundle')
    from walkthrough.app import main

    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    (tmp_path / 'Downloads').mkdir()
    app = main.App(tmp_path, tmp_path)
    opened = []
    monkeypatch.setattr(app, '_pick_file', lambda title, folder, *args: opened.append(folder))
    app.pick_lhtool()
    assert opened == [tmp_path / 'Downloads']


def test_readme_helps_every_supported_python():
    readme = (Path(__file__).resolve().parents[1] / 'README.md').read_text(encoding='ascii')
    start = readme.split('## Get the app')[1].split('\n## ')[0]
    assert 'py --list' in start and '3.13' in start and 'py -3.11' in start


def test_first_window_grows_with_the_display_and_stays_on_screen():
    pytest.importorskip('imgui_bundle')
    from types import SimpleNamespace

    from walkthrough.app.main import _window_box

    def box(scale, area=(0, 0, 3840, 2080)):
        return _window_box(SimpleNamespace(get_primary_monitor=lambda: 'm', get_monitor_content_scale=lambda _: (scale, scale),
                                           get_monitor_workarea=lambda _: area), (1200, 735))

    assert box(1.) == ((1200, 735), None)
    size, (x, y) = box(2.)
    assert size == (2400, 1470) and x == 720 and y >= 64
    size, (x, y) = box(2., (0, 0, 1920, 1040))  # A small laptop display with 200% scaling
    assert size[0] <= 1920 and size[1] + y <= 1040 + 1 and x >= 0
    assert _window_box(SimpleNamespace(get_primary_monitor=lambda: None), (1200, 735)) == ((1200, 735), None)


def test_a_wrong_lhtool_path_is_named(tmp_path):
    with pytest.raises(replay.PickedToolMissing) as gone:
        replay.find_lhtool(tmp_path / 'lhtool.exe')
    assert isinstance(gone.value, FileNotFoundError)
    error = replay.MissingLHTool(replay.WRONG_LHTOOL)
    assert error.recovery == str(error) == replay.WRONG_LHTOOL and '--lhtool' in replay.WRONG_LHTOOL
    assert replay.MissingLHTool(replay.MISSING_LHTOOL).recovery == replay.MISSING_LHTOOL


def test_app_says_why_a_usable_file_was_refused():
    from walkthrough.app import safety

    assert safety.failure('replay', ValueError(replay.NETWORK_PATH)) == replay.NETWORK_PATH
    assert 'no room map' in safety.failure('replay', replay.MissingRoom(replay.MISSING_ROOM))
