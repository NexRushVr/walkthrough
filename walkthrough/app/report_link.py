"""Confirm and remove a catalog association without touching its target."""

from imgui_bundle import imgui

from walkthrough import catalog, replay
from . import safety, theme, tips


def draw(app, key, path):
    from .sessions import shown

    title = 'Remove report link?'
    if tips.button('Remove report link'):
        imgui.open_popup(title)
    if not imgui.is_popup_open(title):
        return
    imgui.set_next_window_size((min(452 * theme.scale(), imgui.get_io().display_size.x * .9), 0))
    visible, _ = imgui.begin_popup_modal(title, flags=imgui.WindowFlags_.always_auto_resize)
    if not visible:
        return
    try:
        tips.text('Remove this report from the library for this recording? Nothing is deleted from disk.')
        imgui.begin_child('report location', (0, imgui.get_font_size() * 3.5), imgui.ChildFlags_.border)
        imgui.push_text_wrap_pos(0.)
        imgui.text_unformatted(shown(path))
        imgui.pop_text_wrap_pos()
        imgui.end_child()
        if tips.button('Keep link') or imgui.is_key_pressed(imgui.Key.escape):
            imgui.close_current_popup()
        theme.continue_row('Remove link', button=True)
        if tips.button('Remove link##confirm'):
            imgui.close_current_popup()
            _remove(app, key, path)
    finally:
        imgui.end_popup()


@safety.action('sessions')
def _remove(app, key, path):
    from .sessions import Sessions, _start

    if app.anonymize or app.busy or app.dialog is not None:
        return
    folder = app.sessions.folder

    def work(progress, cancel):
        progress('Removing report link', .08)
        replay.check_cancel(cancel)
        try:
            catalog.unlink(folder, key, path)
        except (OSError, ValueError) as error:
            safety.record('sessions', error)
            return 'sessions_unavailable', 'Could not remove the report link. Refresh the library and try again.'
        fresh = Sessions(folder)
        try:
            fresh._read(progress, cancel)
        except Exception as error:
            # The edit has committed. Even cancellation now must retire the old comparison.
            if not isinstance(error, replay.RunCancelled):
                safety.record('sessions', error)
            fresh = Sessions(folder)
            fresh.notice = 'Link removed. Refresh the library to see the remaining recordings.'
        return 'sessions_unlinked', fresh

    _start(app, work)
