"""The Documents and Downloads folders as Windows reports them.

Either one can live in OneDrive or on another drive. openhouse saves its reports in the Documents folder Windows
names, and browsers save to the Downloads folder Windows names, so Walkthrough asks the same way. Nothing here
creates, opens or checks a folder. On any failure, on a network location and on other systems the answer is the
folder under the home folder, as before.
"""

from pathlib import Path
import sys
import uuid

DOCUMENTS = ('FDD39AD0-238F-46AF-ADB4-6C85480369C7', 'Documents')
DOWNLOADS = ('374DE290-123F-4565-9164-39C4925E467B', 'Downloads')
_DONT_VERIFY = 0x4000  # KF_FLAG_DONT_VERIFY: return the path on record without touching the folder


def _ask_windows(guid):
    """The path Windows has on record for a known folder, or None."""
    if sys.platform != 'win32':
        return None
    import ctypes
    from ctypes import wintypes

    # Own library handles: argument types set here must not change ctypes.windll.shell32 for other modules.
    shell32, ole32 = ctypes.WinDLL('shell32'), ctypes.WinDLL('ole32')
    lookup, free = shell32.SHGetKnownFolderPath, ole32.CoTaskMemFree
    lookup.argtypes = [ctypes.c_void_p, wintypes.DWORD, wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
    lookup.restype = ctypes.c_long
    free.argtypes, free.restype = [ctypes.c_void_p], None
    folder_id = (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(guid).bytes_le)
    found = ctypes.c_void_p()
    try:
        if lookup(folder_id, _DONT_VERIFY, None, ctypes.byref(found)) != 0 or not found.value:
            return None
        return ctypes.wstring_at(found.value)
    finally:
        free(found)  # also after a failure; freeing NULL is allowed


def _folder(known):
    guid, name = known
    try:
        found = _ask_windows(guid)
        path = Path(found) if found else None
        if path is not None and path.is_absolute():
            from . import replay

            if not replay._remote_drive(path):  # by name and drive type only, the share is never queried
                return path
    except Exception:
        pass
    return Path.home() / name


def documents():
    return _folder(DOCUMENTS)


def downloads():
    return _folder(DOWNLOADS)
