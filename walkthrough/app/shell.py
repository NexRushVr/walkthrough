"""Windows shell identity: taskbar grouping, window icon frames and the optional Start menu shortcut.

Nothing here starts a program. The shortcut is written in-process through the shell's own COM objects.
"""

import os
from pathlib import Path
import secrets
import stat
import sys
import uuid

# One identity for the running window and the shortcut, so a pinned or launched copy groups with the window
# instead of with Python.
APP_ID = 'Walkthrough.App'
ICON = Path(__file__).with_name('walkthrough.ico')
SHORTCUT = 'Walkthrough.lnk'
DESCRIPTION = 'A walkthrough of your openhouse sessions.'

# Fixed texts: the only shortcut messages shown in the app.
NOT_WINDOWS = 'Start menu shortcuts are only available on Windows.'
NO_FOLDER = 'The Start menu Programs folder was not found.'
LINKED = 'The Start menu folder is a link. Walkthrough does not write through links.'
EXISTS = 'A Walkthrough shortcut is already in the Start menu. Delete it there first to make a new one.'
NO_GUI_PYTHON = 'pythonw.exe was not found beside this Python, so a shortcut would open a console window.'


class Refused(Exception):
    """A shortcut was not written. The message is one of the fixed texts above."""


def available():
    return sys.platform == 'win32'


def _shell32():
    import ctypes

    return ctypes.windll.shell32


def set_app_id():
    """Name this process for the taskbar before any window exists. Windows only; a failure is ignored."""
    if not available():
        return False
    try:
        return _shell32().SetCurrentProcessExplicitAppUserModelID(APP_ID) == 0
    except Exception:
        return False


def icon_images(path=ICON):
    """Every frame of the .ico as RGBA images, smallest first, so Windows picks a drawn size for each slot."""
    from PIL import Image

    with Image.open(path) as ico:
        sizes = sorted(ico.info.get('sizes') or {ico.size})
        return [ico.ico.getimage(size).convert('RGBA') for size in sizes]


def programs_folder():
    """The signed-in user's Start menu Programs folder."""
    base = os.environ.get('APPDATA')
    return Path(base) / 'Microsoft' / 'Windows' / 'Start Menu' / 'Programs' if base else None


def launch_target():
    """(program, arguments, working folder, icon) that start this copy of Walkthrough without a console."""
    program = Path(sys.executable)
    if getattr(sys, 'frozen', False):
        return program, '', program.parent, program
    gui = program.with_name('pythonw.exe')
    if not gui.is_file():
        raise Refused(NO_GUI_PYTHON)
    # Start beside the package so the shortcut opens the same copy that made it.
    return gui, '-m walkthrough.app', Path(__file__).resolve().parents[2], ICON.resolve()


def _linked(path):
    """True if any existing part of the path is a symlink or junction. Links are inspected, never followed."""
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            return True
    return False


def _plain_file(path):
    try:
        info = path.lstat()
    except OSError:
        return False
    return (stat.S_ISREG(info.st_mode) and info.st_nlink == 1
            and not getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def create_shortcut(folder, *, target=None, write=None):
    """Add Walkthrough.lnk to folder and return its path. Never replaces anything and never writes through a link."""
    if not available():
        raise Refused(NOT_WINDOWS)
    if folder is None or not Path(folder).is_absolute():
        raise Refused(NO_FOLDER)
    folder = Path(folder)
    if _linked(folder):
        raise Refused(LINKED)
    if not folder.is_dir():
        raise Refused(NO_FOLDER)
    destination = folder / SHORTCUT
    if os.path.lexists(destination):
        raise Refused(EXISTS)
    program, arguments, start_in, icon = target or launch_target()
    staged, made = _new_staged(folder)  # saving the link keeps this file, so its identity stays the same
    try:
        (write or _write_link)(staged, program, arguments, start_in, icon)
        if not _plain_file(staged) or _identity(staged) != made:
            raise OSError('The new shortcut is not the file Walkthrough made.')
        # A rename on Windows never replaces an existing file, so a shortcut that appeared meanwhile stays.
        os.rename(staged, destination)
    except FileExistsError:
        raise Refused(EXISTS) from None
    finally:
        if _plain_file(staged) and _identity(staged) == made:  # never a file that has taken its name since
            staged.unlink()
    return destination


def _identity(path):
    try:
        info = os.lstat(path)
    except OSError:
        return None
    return info.st_dev, info.st_ino


def _new_staged(folder):
    """A new empty file under a random name, created by this call, for the link to be saved into. Nothing else
    can have placed a file or a link there in advance. Returns the path and the new file's identity."""
    for _ in range(100):
        staged = folder / f'{SHORTCUT}.{secrets.token_hex(8)}.new'
        try:
            descriptor = os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0))
        except FileExistsError:
            continue
        try:
            info = os.fstat(descriptor)
        finally:
            os.close(descriptor)
        return staged, (info.st_dev, info.st_ino)
    raise OSError('No unused name for the new shortcut.')


def _write_link(path, program, arguments, start_in, icon):
    """Save a shell link with this app's identity through IShellLinkW, IPropertyStore and IPersistFile."""
    import ctypes
    from ctypes import wintypes

    class GUID(ctypes.Structure):
        _fields_ = [('data1', wintypes.DWORD), ('data2', wintypes.WORD), ('data3', wintypes.WORD),
                    ('data4', ctypes.c_ubyte * 8)]

    class PROPERTYKEY(ctypes.Structure):
        _fields_ = [('fmtid', GUID), ('pid', wintypes.DWORD)]

    class PROPVARIANT(ctypes.Structure):
        _fields_ = [('vt', wintypes.USHORT), ('reserved1', wintypes.USHORT), ('reserved2', wintypes.USHORT),
                    ('reserved3', wintypes.USHORT), ('value', ctypes.c_void_p), ('padding', ctypes.c_void_p)]

    def guid(text):
        return GUID.from_buffer_copy(uuid.UUID(text).bytes_le)

    def method(obj, index, *argtypes, restype=ctypes.HRESULT):
        table = ctypes.cast(obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        prototype = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
        return lambda *args: prototype(table[index])(obj, *args)

    def query(obj, iid):
        result = ctypes.c_void_p()
        method(obj, 0, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p))(ctypes.byref(iid), ctypes.byref(result))
        return result

    def release(obj):
        if obj:
            method(obj, 2, restype=wintypes.ULONG)()

    ole32 = ctypes.WinDLL('ole32')
    ole32.CoInitializeEx.restype = ctypes.c_long
    ole32.CoInitializeEx.argtypes = (ctypes.c_void_p, wintypes.DWORD)
    ole32.CoCreateInstance.restype = ctypes.HRESULT
    ole32.CoCreateInstance.argtypes = (ctypes.POINTER(GUID), ctypes.c_void_p, wintypes.DWORD,
                                       ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p))
    # S_OK or S_FALSE need a matching uninitialize. A thread already in another apartment can still use the link.
    initialized = ole32.CoInitializeEx(None, 0x2) in (0, 1)
    link = store = persist = None
    try:
        link = ctypes.c_void_p()
        ole32.CoCreateInstance(ctypes.byref(guid('00021401-0000-0000-c000-000000000046')), None, 0x1,
                               ctypes.byref(guid('000214f9-0000-0000-c000-000000000046')), ctypes.byref(link))
        method(link, 20, wintypes.LPCWSTR)(str(program))  # SetPath
        method(link, 11, wintypes.LPCWSTR)(arguments)  # SetArguments
        method(link, 9, wintypes.LPCWSTR)(str(start_in))  # SetWorkingDirectory
        method(link, 17, wintypes.LPCWSTR, ctypes.c_int)(str(icon), 0)  # SetIconLocation
        method(link, 7, wintypes.LPCWSTR)(DESCRIPTION)  # SetDescription

        store = query(link, guid('886d8eeb-8cf2-4446-8d02-cdba1dbdcf99'))
        key = PROPERTYKEY(guid('9f4c2855-9f79-4b39-a8d0-e1d42de1d5f3'), 5)  # System.AppUserModel.ID
        text = ctypes.create_unicode_buffer(APP_ID)
        value = PROPVARIANT(vt=31, value=ctypes.cast(text, ctypes.c_void_p))  # VT_LPWSTR, copied by the store
        method(store, 6, ctypes.POINTER(PROPERTYKEY), ctypes.POINTER(PROPVARIANT))(ctypes.byref(key),
                                                                                  ctypes.byref(value))
        method(store, 7)()  # Commit

        persist = query(link, guid('0000010b-0000-0000-c000-000000000046'))
        method(persist, 6, wintypes.LPCWSTR, wintypes.BOOL)(str(path), True)  # Save
    finally:
        for obj in (persist, store, link):
            release(obj)
        if initialized:
            ole32.CoUninitialize()
