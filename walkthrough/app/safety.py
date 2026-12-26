"""Desktop exception boundaries. Only fixed messages cross into the UI."""

from contextlib import contextmanager, suppress
from datetime import datetime, timezone
from functools import wraps
import errno
import os
from pathlib import Path
import re
import stat
import sys
import threading
import traceback


VERSION = '0.2.0b13'
NOT_YET = 'Not comparable yet'
FATAL = ('Walkthrough hit a problem and has to close. Details were saved to the Walkthrough folder '
         'in your local app data.')
UNSAVED = 'Walkthrough hit a problem and has to close. Details could NOT be saved.'
NO_WHEELS = ('This Python cannot run the desktop app. Install 64-bit Python 3.12, then in the folder with '
             'pyproject.toml run py -3.12 -m pip install ".[app]" and py -3.12 -m walkthrough.app.')
INSTALL_APP = ('A desktop package is missing. In the folder with pyproject.toml, run '
               f'py -{sys.version_info[0]}.{sys.version_info[1]} -m pip install ".[app]" in PowerShell, with the '
               'same Python you start Walkthrough with. If you start it with python, run '
               'python -m pip install ".[app]" instead.')
# The pinned desktop package has 64-bit Windows wheels for Python 3.10 to 3.12 only.
if sys.version_info >= (3, 13) or sys.maxsize < 2**32:
    INSTALL_APP = NO_WHEELS
MESSAGES = {
    'window layout': 'The window layout hit a problem.',
    'tab': 'This tab hit a problem. Details were saved.',
    'sidebar': 'The sidebar hit a problem.',
    'status': 'The status line hit a problem.',
    'about': 'About could not be displayed.',
    'picker': 'Could not complete the file selection.',
    'drop': 'Could not open the dropped files.',
    'folder': 'Could not open the folder. Check access and try again.',
    'report': 'Could not open the report.',
    'replay': 'Could not analyze the recording. Check the recording and room map.',
    'demo': 'Could not build the demo.',
    'share': 'Could not save the share bundle. Check the destination folder.',
    'clip': 'Could not save the clip.',
    'stations': 'Could not check the base stations. Check the recording and room map.',
    'versions': 'Could not compare the two versions. Check the recording and room map.',
    'sessions': 'Could not read the catalog or compare the reports.',
    'radio': 'Could not update radio history.',
    'watch': 'Radio watch stopped unexpectedly.',
    'overlay': 'The live overlay hit a problem. Try starting it again.',
    'tool': 'Could not update the replay tool selection.',
    'shortcut': 'Could not create the Start menu shortcut.',
    'background': 'A background task stopped unexpectedly.',
}
# Preserve known input guidance without trusting arbitrary exception arguments.
_INPUT_HINTS = (
    'Select an .lhraw, .lhraw.gz or bug-report .zip.',
    'Drop one bug-report zip, or one recording together with its roommap.json.',
    'Select a closed recording.',
    'Choose a scratch folder outside the live openhouse and SteamVR data folders.',
    'Incompatible Walkthrough report. Run the report again.',
    'Malformed linked report. Check both reports and try again.',
)


def _report_set_messages():
    from walkthrough import findings, report

    pages = (report.MISSING_PAGE.format(name) for name in ('index.html', *(name for name, _ in findings.PAGES)))
    return {report.MIXED_COPY, report.OTHER_SESSIONS, report.OTHER_RUN_ROOM, *pages}


# Beta 11 and earlier wrote errors.log and errors-fatal.log, with user names and serials. Those files stay as
# they are, and no new entry goes into them.
LOG = 'details.log'
FATAL_LOG = 'details-fatal.log'
_LIMIT = 1024 * 1024 // 3
_lock = threading.Lock()


def _plain(path, directory):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if (getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            or not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode) and info.st_nlink == 1)):
        raise OSError('Invalid details location')
    return True


def _private_directory(path):
    """Create the log directory with inheritable private permissions even during failed imports."""
    if os.name != 'nt':
        path.mkdir(mode=0o700)
        return

    import ctypes
    from ctypes import wintypes

    class SecurityAttributes(ctypes.Structure):
        _fields_ = [('length', wintypes.DWORD), ('descriptor', wintypes.LPVOID), ('inherit', wintypes.BOOL)]

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateDirectoryW.argtypes = (wintypes.LPCWSTR, ctypes.POINTER(SecurityAttributes))
    kernel.LocalFree.argtypes = (wintypes.LPVOID,)
    kernel.LocalFree.restype = wintypes.LPVOID
    convert = ctypes.WinDLL('advapi32', use_last_error=True).ConvertStringSecurityDescriptorToSecurityDescriptorW
    convert.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(wintypes.LPVOID), wintypes.LPVOID)
    # Same protected DACL as safe_tree, inherited by the log files.
    private = 'D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;OW)'
    descriptor = wintypes.LPVOID()
    if not convert(private, 1, ctypes.byref(descriptor), None):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        attributes = SecurityAttributes(ctypes.sizeof(SecurityAttributes), descriptor, False)
        if not kernel.CreateDirectoryW(str(path), ctypes.byref(attributes)):
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.LocalFree(descriptor)


def _log_directory():
    local = Path(os.environ.get('LOCALAPPDATA') or Path.home() / 'AppData' / 'Local')
    root = local / 'Walkthrough'
    path = root / 'logs'
    for part in (*reversed(root.parents), root):
        if not _plain(part, True):
            part.mkdir(exist_ok=True)
    if not _plain(path, True):
        try:
            _private_directory(path)
        except FileExistsError:  # Another writer won first use.
            if not _plain(path, True):
                raise
    return path


def folder():
    return _log_directory()


def version_text():
    """The running version the way the release notes and the download name write it: 0.2.0 beta 11."""
    base, beta, number = VERSION.partition('b')
    return f'{base} beta {number}' if beta and number.isdigit() else VERSION


HIDE_VARIABLE = 'WALKTHROUGH_HIDE_IDS'
_active = None  # the installed hooks: their app knows whether IDs are hidden
# The same shapes as walkthrough.anonymize.SERIAL, kept here so that a failed import can still be recorded.
# With IDs shown a message keeps its serials, as the report does.
_SERIAL = re.compile(r'\b(LH[RB]|OHDG)-[0-9A-Z_-]+', re.IGNORECASE)
# Any other profile folder: a name can hold spaces, so it runs to the next separator. The backslash of an
# escaped letter (\xNN, \uNNNN, \UNNNNNNNN) is no separator: Python writes a name like that to a pipe.
_PROFILE = re.compile(r'([\\/]+(?:Users|home)[\\/]+)'
                      r'(?:[^\\/:*?"<>|\r\n]|\\+(?:x[0-9a-f]{2}|u[0-9a-f]{4}|U[0-9a-f]{8}))+', re.IGNORECASE)


def ids_hidden():
    """The running app's switch. Before its window exists, the command line that started it.

    The live overlay is a program of its own and gets the switch from the app that starts it.
    """
    app = getattr(_active, 'app', None)
    if app is not None:
        return bool(getattr(app, 'anonymize', True))
    if os.environ.get(HIDE_VARIABLE) == '1':
        return True
    return any(len(flag) > 2 and '--anonymize'.startswith(flag)
               for flag in (token.partition('=')[0] for token in sys.argv[1:]))


def _folders():
    """(pattern, placeholder) for the folders that would put the Windows user name into the log."""
    found = {}

    def add(label, folder):
        if not folder:
            return
        for path in {Path(folder), Path(os.path.realpath(folder))}:
            parts = [part for part in re.split(r'[\\/]+', str(path)) if part]
            if len(parts) > 1:  # never a whole drive
                found.setdefault(tuple(part.lower() for part in parts), (parts, label))

    add('<walkthrough>', Path(__file__).parents[2])
    for folder in (sys.prefix, sys.base_prefix, sys.exec_prefix, os.path.dirname(os.__file__)):
        add('<python>', folder)
    for folder in sys.path:  # packages installed outside this Python's own folder
        if folder.rstrip('\\/').lower().endswith('site-packages'):
            add('<python>', folder)
    add('<home>', Path.home())
    add('<home>', os.environ.get('USERPROFILE'))
    # Longest first: Python or Walkthrough itself often sits inside the home folder. One or more separators
    # of either kind, because an error message can repeat a path with doubled backslashes.
    return [(re.compile((r'(?<![\w.-])' if ':' in parts[0] else r'[\\/]+')
                        + r'[\\/]+'.join(map(re.escape, parts)) + _end(parts), re.IGNORECASE), label)
            for parts, label in sorted(found.values(), key=lambda item: -len(item[0]))]


def _end(parts):
    """What must follow a folder. Another profile's name can go on after a space, and _PROFILE replaces that one."""
    profile = len(parts) > 1 and parts[-2].lower() in ('users', 'home')
    return r"""(?=[\\/:*?"<>|\r\n]|'(?!\w)|$)""" if profile else r'(?![\w.-])'


def _clean(text):
    for pattern, label in _folders():
        text = pattern.sub(lambda _: label, text)
    return _PROFILE.sub(r'\1<user>', text)


def _place(name):
    """A source file by its place in the program or in Python. Any other folder stays out of the log."""
    cleaned = _clean(name)
    if name.startswith('<') or cleaned.startswith(('<walkthrough>', '<python>')):
        return cleaned  # '<string>' and the like, or a file of the program or of Python
    return '<other>/' + re.split(r'[\\/]', name)[-1]


def _outline(error, tb):
    """Where it failed and the type of each error. A message can hold a path, a name or a serial: none is kept."""
    parts = []

    def frames(stack):
        for frame in stack:
            parts.append(f'  File "{_place(frame.filename)}", line {frame.lineno}, in {frame.name}\n')
            if frame.line:
                parts.append(f'    {frame.line}\n')

    def walk(item):
        # TracebackException already drops an error that is its own cause.
        earlier = item.__cause__ or (None if item.__suppress_context__ else item.__context__)
        if earlier is not None:
            walk(earlier)
            parts.append('Then:\n')
        if item.stack:
            parts.append('Traceback (most recent call last):\n')
            frames(item.stack)
        kind = item.exc_type
        parts.append(f'{kind.__module__}.{kind.__qualname__}\n')

    if tb is None:
        parts.append('Reported from:\n')
        frames(traceback.extract_stack()[:-3])
    walk(traceback.TracebackException(type(error), error, tb))
    return _SERIAL.sub(r'\1-<id>', _clean(''.join(parts)))  # a serial in a line of source code


def _details(error, tb, hidden):
    if hidden:
        return _outline(error, tb)
    trace = ''.join(traceback.format_exception(type(error), error, tb))
    if tb is None:  # e.g. a failure reported by the overlay through its status pipe
        trace = 'Reported from:\n' + ''.join(traceback.format_stack()[:-2]) + trace
    return _clean(trace)


def record(where, error, tb=None, *, fatal=False, hidden=None):
    """Best effort even during startup, with no stderr, or on a full disk.

    The log is what people attach to an issue. The home, Walkthrough and Python folders become <home>,
    <walkthrough> and <python>, and the time is UTC. With IDs hidden (hidden, or the running app's switch
    when None) no message text is kept at all: a message can hold a serial, a name or any path.
    """
    try:
        stamp = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')
        header = f'{stamp} Walkthrough {VERSION} | {where} | {type(error).__name__}\n'.encode()
        tb = tb or error.__traceback__
        try:
            trace = _details(error, tb, ids_hidden() if hidden is None else hidden)
        except Exception:
            trace = f'{type(error).__name__}\nThe details could not be cleaned of private paths, so they were left out.\n'
        body = trace.encode('utf-8', 'backslashreplace')
        room = _LIMIT - len(header) - 1
        if len(body) > room:
            body = body[:room - 256] + b'\n...\n' + body[-240:]
            body = body.decode('utf-8', 'ignore').encode()
        entry = header + body + b'\n'
        if not _lock.acquire(timeout=.25 if fatal else 1.):
            if not fatal:
                return False
            # Skip the busy writer's folder lookup and rotation. Keep just
            # the most recent emergency entry, including the exception tail.
            fallback = _log_directory() / FATAL_LOG
            _plain(fallback, False)
            with fallback.open('wb') as stream:
                tail = body[-16384:].decode('utf-8', 'ignore').encode()  # never start inside a character
                stream.write(header + tail + b'\n')
            return True
        try:
            logs = folder()
            current, last, older = (logs / name for name in (LOG, LOG + '.1', LOG + '.2'))
            if _plain(current, False) and current.stat().st_size + len(entry) > _LIMIT:
                if _plain(last, False):
                    _plain(older, False)
                    last.replace(older)
                current.replace(last)
            with current.open('ab') as stream:
                stream.write(entry)
        finally:
            _lock.release()
        return True
    except Exception:
        return False


class MissingEdge(FileNotFoundError):
    """The report was saved but the desktop could not find its viewer."""


def _missing_package(error):
    return isinstance(error, ModuleNotFoundError) and (error.name or '').partition('.')[0] in {
        'imgui_bundle', 'glfw', 'OpenGL', 'PIL', 'websocket', 'numpy'}


def failure(where, error):
    from walkthrough import replay

    if isinstance(error, replay.RunCancelled):
        return 'Cancelled'
    record(where, error)
    if _missing_package(error):
        return INSTALL_APP
    if isinstance(error, MissingEdge):
        from walkthrough.findings import PAGES

        pages = {'index.html', 'radio_history.html', *(name for name, _ in PAGES)}
        page = error.args[0] if len(error.args) == 1 else None
        if type(page) is not str or page not in pages:
            page = 'index.html'
        return f'Microsoft Edge was not found. Open {page} in the report folder with your browser.'
    if isinstance(error, replay.RoomChanged):
        return 'Room changed. Stop and check your room setup before replaying.'
    if isinstance(error, replay.InsufficientSpace) or any(
            isinstance(cause, OSError) and cause.errno == errno.ENOSPC for cause in (error, error.__cause__)):
        return 'Not enough space. Free disk space or choose another scratch folder.'
    if isinstance(error, replay.EmptyReplay):
        return replay.NO_TRACKING_MESSAGE
    if isinstance(error, replay.LHToolError):
        return f'lhtool may be incompatible. Select a matching or newer build in {replay.TOOL_PICKER}'
    if isinstance(error, replay.PickedToolMissing) or isinstance(error.__cause__, replay.PickedToolMissing):
        return replay.PICKED_MISSING
    if isinstance(error, replay.MissingLHTool):
        return replay.APP_MISSING_LHTOOL
    if isinstance(error, replay.InputError):
        from walkthrough import catalog

        if str(error) in (catalog.LIBRARY_CONFLICT, catalog.REPORT_CONFLICT):
            return str(error)
    if isinstance(error, replay.Unusable):
        return str(error)  # fixed text, with one whole number at most
    if isinstance(error, (ValueError, replay.SteamVRRunning)) and len(error.args) == 1 and type(error.args[0]) is str:
        hint = error.args[0]
        for text in (*_INPUT_HINTS, replay.ZIP_READ_ERROR, replay.ZIP_NAME_ERROR, replay.STEAMVR_MESSAGE, replay.INPUT_CHANGED,
                     replay.NETWORK_PATH):
            if text == hint:
                return text
        if hint == replay.MISSING_ROOM:
            return 'This recording has no room map. Put its roommap.json beside it, or open a bug-report ZIP.'
        if hint == replay.MISSING_LHTOOL:
            return replay.APP_MISSING_LHTOOL
        if hint.startswith('The bug-report zip is missing recording/'):
            return 'The zip has no recording. Export a bug report with a recording included.'
        if hint == 'The bug-report zip is missing config/roommap.json. Export a bug report with its saved room map.':
            return 'This ZIP is missing the room map. Export another bug report with the recording and room map.'
        if hint == 'The bug-report zip contains several recordings. Extract the intended recording and its room map.':
            return 'This ZIP contains several recordings. Choose a report with only the session you want to check.'
        if hint in _report_set_messages():
            return hint
    if where == 'replay' and isinstance(error, FileNotFoundError):
        return 'File not found. Check the recording and room map.'
    if where == 'replay' and isinstance(error, (OSError, ValueError, EOFError)):
        return 'Unreadable or invalid input. Check the recording and room map.'
    return MESSAGES.get(where, 'Could not complete that action.')


def guard(owner, where, fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except (Exception, SystemExit) as error:
        owner.show_error(failure(where, error))


def action(where):
    """For both controller methods and button handlers taking the app first."""
    def decorate(fn):
        @wraps(fn)
        def run(owner, *args, **kwargs):
            return guard(owner, where, fn, owner, *args, **kwargs)
        return run
    return decorate


def _message_box(message=FATAL):
    import ctypes

    ctypes.windll.user32.MessageBoxW(None, message, 'Walkthrough', 0x10)


class Hooks:
    def __init__(self):
        self.app = None
        self.shown = False

    def fatal(self, kind, error, tb):
        if self.shown:
            return
        self.shown = True
        saved = record('startup or window loop', error, tb, fatal=True)
        with suppress(Exception):
            if _missing_package(error):
                _message_box(INSTALL_APP)
            elif saved:
                _message_box()
            else:
                _message_box(UNSAVED)
        if self.app is not None:
            with suppress(Exception):
                self.app.shutdown(fatal=True)

    def background(self, args):
        record('background thread', args.exc_value, args.exc_traceback)
        if self.app is not None:
            self.app.events.put(('background', MESSAGES['background']))

    @contextmanager
    def installed(self):
        global _active
        previous = sys.excepthook, threading.excepthook, _active
        sys.excepthook, threading.excepthook, _active = self.fatal, self.background, self
        try:
            yield
        finally:
            sys.excepthook, threading.excepthook, _active = previous


def recover(depth):
    """Unwind only the failed region. Each region starts at the top of its own window."""
    from imgui_bundle import imgui

    context = imgui.get_current_context()
    while len(context.current_window_stack) >= depth:
        # Recover even BeginDisabled(False) explicitly. Leaving it to the
        # native recovery callback can hang this binding at interpreter exit.
        stack = context.current_window_stack
        saved = stack[len(stack) - 1].stack_sizes_on_begin
        while context.disabled_stack_size > saved.size_of_disabled_stack:
            imgui.end_disabled()
        # Recover tables, groups, IDs, fonts and styles, then the two
        # window-local stacks the bundled recovery helper leaves untouched.
        imgui.internal.error_check_end_window_recover(lambda message: None)
        window = context.current_window
        while len(window.dc.text_wrap_pos_stack):
            imgui.pop_text_wrap_pos()
        while len(window.dc.item_width_stack):
            imgui.pop_item_width()
        if len(context.current_window_stack) == depth:
            return
        if window.flags & imgui.WindowFlags_.popup:
            level = len(context.begin_popup_stack) - 1
            if len(context.open_popup_stack) > level:
                imgui.internal.close_popup_to_level(level, False)
            imgui.end_popup()
        elif window.flags & imgui.WindowFlags_.child_window:
            imgui.end_child()
        else:
            imgui.end()
