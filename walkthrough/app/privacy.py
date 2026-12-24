"""Switch the desktop view only at a window boundary."""

import sys

from imgui_bundle import imgui

from . import safety, theme, tips


LABEL = 'Hide device IDs and locations'
REPORTS = 'Close the report windows first. It may take a minute to verify that they closed.'
# A report opens in Edge from its own folder, so the browser can show that folder's path.
STILL_VISIBLE = 'Windows file pickers, folders you open and report windows can still show paths.'


def _blocked(app):
    radio = app._radio
    if app.dialog is not None:
        return 'Finish choosing a file first.'
    if app.overlay.child is not None or app.overlay.stopper is not None:
        return 'Stop the live overlay first.'
    if radio is not None and radio.watch is not None:
        return 'Stop the radio watch first.'
    if app.busy or app.queued is not None or app.tool_pending or (radio is not None and radio.loading is not None):
        return 'Wait for pending work to finish or cancel it first.'
    share = sys.modules.get('walkthrough.app.share')
    if share is not None and share.views_pending():
        return REPORTS
    return None


def _switch(enabled):
    # A checkbox would show the new state for one frame before confirmation.
    # Draw only the current mode until a fresh controller owns the window.
    height = imgui.get_frame_height()
    style = imgui.get_style()
    width = imgui.calc_text_size(LABEL).x + height * 1.8 + style.frame_padding.x * 2
    imgui.push_style_var(imgui.StyleVar_.button_text_align, (0., .5))
    try:
        pressed = imgui.button(LABEL, (width, height))
    finally:
        imgui.pop_style_var()
    maximum = imgui.get_item_rect_max()
    right, y = maximum.x - style.frame_padding.x, maximum.y - height / 2
    left, radius = right - height * 1.3, height * .32
    draw = imgui.get_window_draw_list()
    color = theme.GOOD if enabled else (.10, .13, .20, 1.)
    draw.add_rect_filled((left, y-radius), (right, y+radius), imgui.get_color_u32(color), radius)
    draw.add_circle_filled((right-radius if enabled else left+radius, y), radius * .78,
                           imgui.get_color_u32(imgui.Col_.text))
    return pressed


def _restart(app):
    app.result = app.data = None
    app.restart_anonymous = not app.anonymize
    app.wake()


def draw(app):
    title = 'Restart the app view?'
    if _switch(app.anonymize):
        imgui.open_popup(title)
    theme.continue_row('Off')
    imgui.align_text_to_frame_padding()
    imgui.text_colored(theme.GOOD if app.anonymize else theme.ACCENT, 'On' if app.anonymize else 'Off')
    if not imgui.is_popup_open(title):
        return
    imgui.set_next_window_size((min(472 * theme.scale(), imgui.get_io().display_size.x * .9), 0))
    visible, _ = imgui.begin_popup_modal(title, flags=imgui.WindowFlags_.always_auto_resize)
    if not visible:
        return
    try:
        tips.text('Walkthrough will close the current report and return to Home. Files on disk stay unchanged.')
        if app.anonymize:
            tips.text('Device IDs and local file locations will be visible again.')
        else:
            tips.text('Walkthrough will hide device IDs and local file locations. '
                      'Room layouts and movement remain visible.')
            tips.text(STILL_VISIBLE)
        blocked = _blocked(app)
        if blocked:
            tips.colored(theme.WARN, blocked)
        if tips.button('Cancel##privacy') or imgui.is_key_pressed(imgui.Key.escape):
            imgui.close_current_popup()
            return
        if blocked == REPORTS:
            theme.continue_row('Check again', button=True)
            if tips.button('Check again'):
                safety.guard(app, 'background', sys.modules['walkthrough.app.share'].close_views_in_background)
        elif not blocked:
            action = 'Restart with IDs visible' if app.anonymize else 'Restart in anonymous mode'
            theme.continue_row(action, button=True)
            if tips.button(action):
                imgui.close_current_popup()
                _restart(app)
    finally:
        imgui.end_popup()
