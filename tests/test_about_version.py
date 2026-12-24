"""About names the running version, so a player can match it to What's new and to the download."""

import pytest

pytest.importorskip('imgui_bundle')
from imgui_bundle import imgui

from test_app_safety import app, frames, press  # noqa: F401  (app is a fixture)
from walkthrough.app import safety


def test_version_text_reads_like_the_release_notes(monkeypatch):
    base, _, beta = safety.VERSION.partition('b')
    assert safety.version_text() == (f'{base} beta {beta}' if beta else base)
    for version, text in (('0.2.0b11', '0.2.0 beta 11'), ('0.2.0b9', '0.2.0 beta 9'), ('1.0.0', '1.0.0'),
                          ('1.2.0rc1', '1.2.0rc1'), ('0.3.0b', '0.3.0b')):
        monkeypatch.setattr(safety, 'VERSION', version)
        assert safety.version_text() == text


@pytest.mark.parametrize('anonymize', [False, True])
def test_about_shows_the_running_version(app, monkeypatch, anonymize):
    app.anonymize = anonymize
    shown = []
    text = imgui.text_unformatted
    monkeypatch.setattr(imgui, 'text_unformatted', lambda line: shown.append(line) or text(line))
    with frames(app) as render:
        render()
        assert not any(line.startswith('Version ') for line in shown)  # only in About, the side bar stays as it is
        press(render, 'About')
        render()
        press(render, 'Close')
    assert shown.count(f'Version {safety.version_text()}') >= 1 and not app.draw_failures
