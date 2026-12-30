"""The private Take list on Timeline. Choosing a folder is the only way to start a scan."""
from dataclasses import dataclass
from pathlib import Path
import stat

from imgui_bundle import IM_COL32, imgui, portable_file_dialogs

from walkthrough import catalog, inventory, replay, report, takes
from . import safety, sessions, theme, tips


@dataclass
class Page:
    opened: bool = False
    result: takes.ListResult | None = None
    selected: int = 0
    notice: str = ''


def _reports(root, entries):
    """Newest desktop report first, then any additional links from the open library."""
    if catalog.local_entry(root, stat.S_ISDIR):
        folders = {f: info.st_mtime for f in root.glob('session-*')
                   if (info := replay._physical_entry(f, stat.S_ISDIR))}
        for folder in sorted(folders, key=folders.get, reverse=True):
            yield folder / 'report', None, None
    for key, entry in entries.items():
        for item in entry['copies']:
            if item.get('report'):
                yield Path(item['report']), key, item


def known(data, root, entries, cancel):
    """Read completed private reports only. Multiple runs of one recording count just once."""
    opened = takes.recording(data.body, data.activity, data.replay) if data.activity else None
    records = [opened] if opened else []
    seen = {catalog.input_hash(data.body, 'recording')} if opened else set()
    for folder, key, item in _reports(root, entries):
        replay.check_cancel(cancel)
        try:
            if (key and key in seen) or not catalog.local_entry(folder, stat.S_ISDIR):
                continue
            # Skip duplicate replays before opening a whole evening of timeline and coverage data.
            if not replay._physical_entry(folder / 'body_roles.json', stat.S_ISREG):
                continue
            header = report.load_optional(folder, 'body_roles')
            if header.get('anonymized') or catalog.input_hash(header, 'recording') in seen:
                continue
            body, _, _, _, driver = inventory.report_set(folder)
            digest = catalog.input_hash(body, 'recording')
            if not digest or digest in seen or body.get('anonymized'):
                continue
            if item:
                catalog.check_binding(body, key, item)
            catalog.apply_roles(body, entries)
            activity = report.load_timeline(folder)
            if (activity and activity['run_id'] == body['run_id'] and activity['session_id'] == body['session_id']
                    and (rec := takes.recording(body, activity, driver.get('replay')))):
                records.append(rec)
                seen.add(digest)
        except (ValueError, OSError, TypeError, AttributeError, KeyError, IndexError, ArithmeticError):
            continue  # A damaged report must not hide a good one.
    return records


@safety.action('picker')
def _choose(app, page):
    data = app.data

    def selected(folder):
        if app.anonymize or app.data is not data:
            return
        entries = app.sessions.entries if app.sessions else {}

        def read(progress, cancel):
            progress('Checking saved reports', .08)
            records = known(data, app.reports, entries, cancel)
            if not records:
                return 'error', 'Open a recording with its original date and time first.'
            try:
                result = takes.scan(folder, records, progress, cancel)
            except ValueError:
                return 'error', 'Choose a local folder and check that FFmpeg and FFprobe are available.'
            except OSError:
                return 'error', 'Could not read the video folder. Choose a local folder you can open.'
            replay.check_cancel(cancel)
            page.result = result
            return 'done', 'Take list ready'

        page.selected, page.notice, page.result = 0, '', None
        app._start(read, keep_result=True, area='background')

    app.dialog = portable_file_dialogs.select_folder('Choose your OBS video folder', str(Path.home()))
    app.dialog_action = selected


@safety.action('picker')
def _save(app, page, take):
    def selected(folder):
        if app.anonymize or app.data is None or app.data.take_list is not page:
            return
        try:
            takes.save(take, folder)
        except FileExistsError:
            page.notice = 'That subtitle file already exists. Choose another folder.'
        except (ValueError, OSError):
            page.notice = 'Could not save subtitles. Check the video and choose a writable local folder.'
        else:
            page.notice = 'Subtitles saved.'

    app.dialog = portable_file_dialogs.select_folder('Choose where to save the subtitles', str(Path.home()))
    app.dialog_action = selected


def _refine(app, page, take):
    index = page.selected
    page.notice = ''

    def check(progress, cancel):
        progress('Checking movement in this take', .1)
        try:
            result = takes.refine(take, cancel)
        except replay.RunCancelled:
            raise
        except ImportError:
            return 'error', 'Checking movement needs OpenCV from the video tools.'
        except (RuntimeError, ValueError, OSError):
            return 'error', 'Could not check movement. Check the video and scan the folder again.'
        replay.check_cancel(cancel)
        page.result.videos[index] = result
        return 'done', 'Movement check finished'

    app._start(check, keep_result=True, area='background')


def _strip(length, cues):
    x, y = imgui.get_cursor_screen_pos()
    w, h = max(1., imgui.get_content_region_avail().x), imgui.get_font_size() * .7
    imgui.dummy((w, h))
    draw = imgui.get_window_draw_list()
    draw.add_rect_filled((x, y), (x+w, y+h), IM_COL32(61, 73, 92, 255), 3)
    for cue in cues:
        color = IM_COL32(255, 145, 60, 255) if cue.glitch else IM_COL32(87, 191, 132, 255)
        left = min(w-2, w * cue.start/length)
        draw.add_rect_filled((x+left, y), (x+max(left+2, w * cue.end/length), y+h), color, 2)


def _detail(app, page, take):
    cues = takes.cues(take)
    _strip(take.length, cues)
    imgui.begin_disabled(app.busy or app.dialog is not None)
    try:
        if cues:
            if tips.button('Copy times'):
                try:
                    text = takes.copy_times(take)
                except (ValueError, OSError):
                    page.notice = 'Could not copy times. Check the video and scan the folder again.'
                else:
                    imgui.set_clipboard_text(text)
                    page.notice = 'Video times copied.'
            theme.continue_row('Save as subtitles', button=True)
            if tips.button('Save as subtitles'):
                _save(app, page, take)
            theme.continue_row('Check movement', button=True)
        if tips.button('Check movement'):
            _refine(app, page, take)
    finally:
        imgui.end_disabled()
    if page.notice:
        tips.text(page.notice)
    if not cues:
        tips.text('No marked glitches or stretches of 10 seconds here.')
    for cue in cues:
        tips.colored(theme.WARN if cue.glitch else theme.GOOD, takes.line(cue))


def _list(app, page):
    result = page.result
    if not result.videos:
        tips.text('No video overlaps a known recording. Check the folder and the dates in the file names.')
    else:
        count = len(result.videos)
        tips.text(f'{count} {"take" if count == 1 else "takes"}   /   Video times are estimates. '
                  'The replay can differ from what you saw in VRChat.')
    for n, msg in ((result.unnamed, 'without a date and time in the name'),
                   (result.outside, 'outside the recordings'), (result.unreadable, 'unreadable')):
        if n:
            tips.text(f'Skipped {n} {msg}.')
    for i, take in enumerate(result.videos):
        imgui.separator()
        if tips.button(f'Take {i+1}'):
            page.selected, page.notice = i, ''
        name = sessions.shown(take.path.name)
        theme.continue_row(name)
        tips.colored(theme.ACCENT, name)
        for part in take.parts:
            a, b = part.bounds(take.length)
            tips.text(f'{sessions.shown(part.rec.name)}   /   {takes.time(a)} to {takes.time(b)}')
            if i == page.selected:
                tips.text(part.note)
                if part.rec.incomplete:
                    tips.colored(theme.WARN, 'Some problems may be missing. Only known marks are shown for this recording.')
        if page.selected == i:
            _detail(app, page, take)


def draw(app):
    """Return True while the Take list occupies the Timeline pane."""
    if sessions.pending_placements(app):
        return False
    if app.data.take_list is None:
        app.data.take_list = Page()
    page = app.data.take_list
    if app.timeline_focus is not None:
        page.opened = False
    if not page.opened:
        if tips.button('Take list'):
            app.timeline_focus = None
            page.opened = app.reset_scroll = True
            app.wake()
        return False
    if tips.button('Back to Timeline'):
        page.opened = False
        app.reset_scroll = True
        app.wake()
    theme.continue_row('Choose OBS folder', button=True)
    imgui.begin_disabled(app.busy or app.dialog is not None)
    if tips.button('Choose OBS folder'):
        _choose(app, page)
    imgui.end_disabled()
    if page.result is None:
        tips.text('Match videos to this recording and saved reports by the date and time in their names.')
        tips.text('Choose the folder where OBS saves your videos. Keep the original file names.')
        tips.text('This needs FFmpeg and FFprobe. See the video guide for setup.')
    else:
        _list(app, page)
    if tips.header('More detail'):
        tips.text('Green shows at least 10 seconds of movement between marked glitches. Orange marks jumps, '
                  'freezes, lost tracking and disconnects in the replay. A jump stays marked for one second.')
        tips.text('Use videos and recordings made on the same clock. Check movement reads up to 30 seconds '
                  'per recording and needs saved positions. It can take a while.')
        tips.text('Save as subtitles creates a new .srt file with the video name in the folder you choose.')
    return True
