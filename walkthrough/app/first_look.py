"""The first look on Overview, and the newest recording on Home.

The worker reads the live log before it starts the replay, so the first answer is there within seconds, also when the
replay cannot run because SteamVR is open or lhtool.exe is missing. The full report replaces it.
"""

from dataclasses import replace
from pathlib import Path
from threading import Thread
from time import monotonic

from imgui_bundle import IM_COL32, imgui

from walkthrough import first_look, newest, replay
from . import finding, home, pictures, safety, theme, tips

LOOK_AGAIN_S = 5.  # how often Home asks the report folder for a newer recording
RUNNING = 'The full check is running. Its result will replace this first look.'
WAITING = 'The full check has not run yet. It can show more than the live log.'
FAILED = 'The full check did not finish. The reason is below.'
NEXT = {
    replay.STEAMVR_MESSAGE: 'The full check can show more. Exit SteamVR, then run it.',
    replay.APP_MISSING_LHTOOL: ('The full check can show more, but it needs lhtool.exe. Download the openhouse Windows release '
                                'zip and choose Extract All in Downloads. Or choose the file yourself.'),
    replay.PICKED_MISSING: 'The full check can show more, but the lhtool.exe you chose is gone. Choose it again.',
    'Cancelled': 'You cancelled the full check. It can show more than the live log.',
}
NEEDS_TOOL = replay.APP_MISSING_LHTOOL, replay.PICKED_MISSING


def publish(app, source, again, *, background=False):
    """With a saved headline, read the full log in the background from the start."""
    late = []
    try:
        look = None if background else first_look.read(source, hidden=app.anonymize, late=late)
    except replay.RunCancelled:
        raise
    except Exception as error:
        safety.record('first look', error)
        return
    if background or late:
        # Retrying this recording keeps its finished first look or the reader already working on it.
        if app.looking is not None or app.first_look and first_look.STILL not in app.first_look[0].lines:
            return
    reader = app.looking = object() if background or late else None
    if look is not None:
        app.first_look, app.looked_at = (look, again), source
        app.wake()
    if reader:
        Thread(target=_read_on, args=(app, reader, look, source, again), name='walkthrough-first-look', daemon=True).start()


def _read_on(app, reader, look, source, again):
    """The whole answer, beside the replay, when the first one had no time to read everything. It ends when the report,
    another recording or a new first look took its place. Cancel ends only the full check: the player still waits for this."""
    def task(progress, cancel):
        return first_look.read(source, hidden=app.anonymize)

    try:
        look = app._run_task(task, None, lambda: app.looking is not reader)
    except replay.RunCancelled:
        return
    except Exception as error:
        safety.record('first look', error)
        look = look and replace(look, lines=tuple(line for line in look.lines if line != first_look.STILL))
    app.events.put(('first_look', (reader, look and (look, again), source)))


def _actions(app, again):
    """One next step: nothing while the check runs, else the check itself or the tool it needs."""
    if app.busy:
        return ()
    enabled = app.dialog is None
    run = finding.Action('Run the full check', again, enabled=enabled, keep=True)
    if app.status in NEEDS_TOOL:
        return finding.Action('Choose replay tool...', app.pick_lhtool, enabled=enabled, keep=True), run
    return (run,)


def _picture(look):
    own, off = sum(mine for *_, mine in look.events), len(look.disconnects)
    more = len(look.events) - own
    if off or not own:  # there is room for two counts
        own, more = own + more, 0
    notes = (f"{own} interruption{'s' if own > 1 else ''}" if own else '',
             f"and {more} on {'another device' if more == 1 else 'other devices'}" if more else '',
             f"{off} disconnect{'s' if off > 1 else ''}" if off else '')
    # Red is the device in the headline. Its bars go on top.
    return pictures.strip(look.duration or 1., sorted((*look.events, *look.disconnects), key=lambda row: row[2]),
                          ', '.join(filter(None, notes)) or 'No interruptions')


def card(app):
    look, again = app.first_look
    after = RUNNING if app.checking_recording else NEXT.get(app.status, FAILED if app.error else WAITING)
    return finding.Finding(look.rating, look.headline, (*look.lines, after), _actions(app, again), _picture(look),
                           'What the log says, and replay settings', tag='First look')


def _buttons(actions):
    for action in actions:
        imgui.begin_disabled(not action.enabled)
        if tips.button(action.label):
            action.run()
        imgui.end_disabled()


def instead(app):
    """What a page that needs the report says while there is only a first look. False when there is none."""
    if app.first_look is None:
        return False
    tips.text('Run the full check to see this page.')
    _buttons(_actions(app, app.first_look[1]))
    return True


def draw(app):
    """Overview without a report, but with a first look. False when there is none."""
    from . import panels

    if app.preview is not None:
        theme.heading('Overview', theme.emphasis())
        tips.colored(theme.WARN, 'Saved answer. Still checking that this is the same recording.')
        tips.text(app.preview)
        return True
    if app.preview_changed:
        tips.colored(theme.WARN, 'The recording changed. Checking it again.')
    if app.first_look is None or app.data is not None:
        return False
    found, look = card(app), app.first_look[0]
    theme.heading('Overview', theme.emphasis())
    theme.beside_heading('First look, from the live log', theme.emphasis())
    imgui.spacing()
    space, k = imgui.get_content_region_avail(), theme.scale()
    if space.x < 430*k or space.y < 300*k:  # as in finding.find: no room for a card
        for line in (found.headline, *found.lines, *look.more):
            tips.text(line)
        _buttons(found.actions)
        panels.overview_notes(app)
        return True
    expanded = 'Overview' in app.expanded
    imgui.push_id('finding')
    try:
        pressed = (finding._summary if expanded else finding._card)(app, found)
        if app.error and app.status not in NEXT:
            tips.colored(theme.BAD, app.status)
        panels._draw_lines(panels._replay_lines(app))
        finding._more(app, found, expanded)
    finally:
        imgui.pop_id()
    if pressed:
        pressed.run()
    if expanded and app.tab == 'Overview':
        _rest(app)
    return True


def _rest(app):
    """More detail: the whole text again, since only the headline is left above it, and the settings."""
    from . import panels

    imgui.spacing()
    if app.first_look:  # a button above can have started the check, which takes the first look away
        for line in (*app.first_look[0].lines, *app.first_look[0].more):
            tips.text(line)
    imgui.begin_disabled(app.busy or app.dialog is not None)
    if tips.button('Open recording'):
        app.pick_recording()
        app.wake()
    imgui.end_disabled()
    panels._overview_rest(app)


def brief(app):
    """One line on Home while there is no report."""
    if app.first_look is None or app.data is not None:
        return
    tips.text('First look, from the live log: ' + app.first_look[0].headline)
    if tips.button('Show the first look'):
        app.navigate('Overview')
    imgui.spacing()


def look_for_newest(app):
    """Ask the report folder again, on a thread and only while Home shows. Not in demos, pictures and tests."""
    if app.settings is None or app.capturing or monotonic() < app.newest_due:
        return
    app.newest_due = monotonic() + LOOK_AGAIN_S
    folder, known = app.bug_reports, app.newest

    def work():
        try:
            found = newest.find(folder, known)
        except Exception as error:
            safety.record('newest recording', error)
            return
        if found != app.newest:
            app.newest = found
            app.wake()

    Thread(target=work, name='walkthrough-newest', daemon=True).start()


def _said(app):
    return 'Your newest recording' if app.anonymize else f'Your newest recording, {app.newest.when()}'


def _opened(app):
    """The file of the open report or first look, to leave it out of the offer."""
    source = app.result.source if app.result else app.looked_at if app.first_look else None
    if isinstance(source, replay.Inputs):
        source = source.archive or source.recording
    if isinstance(source, list) and len(source) == 1:
        source = source[0]
    return Path(source) if isinstance(source, (str, Path)) else None


def newest_tile(app, width):
    """Offer the newest recording on the start page. Only a click opens it."""
    look_for_newest(app)
    offer = app.newest
    if offer is None or offer.ready and _opened(app) == offer.path:
        return
    if not offer.ready:
        tips.text('openhouse is still saving your newest recording. It shows here when it is done.')
        imgui.spacing()
        return
    k = theme.scale()
    x, y = imgui.get_cursor_screen_pos()
    title, note, height = _said(app), 'First look in seconds. SteamVR can stay open.', 78*k
    clicked, active = home._button('Newest recording', width, height, not (app.busy or app.dialog is not None))
    draw = imgui.get_window_draw_list()
    draw.add_rect_filled((x, y), (x+width, y+height), IM_COL32(24, 60, 56, 255), 16*k)
    draw.add_rect((x, y), (x+width, y+height), pictures.GREEN if active else IM_COL32(56, 112, 102, 255), 16*k)
    draw.add_circle_filled((x+49*k, y+height/2), 24*k, IM_COL32(255, 255, 255, 24))
    home.icon('Timeline', draw, x+49*k, y+height/2, 25*k, pictures.GREEN)
    room = width - 96*k - 48*k
    pictures.label(draw, x+96*k, y+13*k, title, big=home._width(title, theme.emphasis()) <= room, width=room)
    pictures.label(draw, x+96*k, y+43*k, note, home.MUTED, width=room)
    home.icon('arrow', draw, x+width-30*k, y+height/2, 18*k, pictures.GREEN)
    imgui.dummy((1, 6*k))
    if clicked:
        app.start_recording(offer.path)
        app.wake()


def newest_button(app):
    """The same offer beside an open report or the demo, once there is another file."""
    look_for_newest(app)
    offer = app.newest
    if offer is None or not offer.ready or _opened(app) == offer.path:
        return
    label = _said(app)
    theme.continue_row(label, button=True)
    imgui.begin_disabled(app.busy or app.dialog is not None)
    if tips.button(label):
        app.start_recording(offer.path)
        app.wake()
    imgui.end_disabled()
