"""Copy the Overview answer to paste in a chat."""

from time import monotonic

from imgui_bundle import imgui

from walkthrough import answer

from . import safety

COPIED_S = 2


def label(app):
    return 'Copied' if monotonic() < app.data.copied_until else 'Copy answer'


def copy(app):
    version = safety.version_text() + (' from the demo recording' if app.result.synthetic else '')
    imgui.set_clipboard_text(answer.text(app.data, version))
    app.data.copied_until = monotonic() + COPIED_S
