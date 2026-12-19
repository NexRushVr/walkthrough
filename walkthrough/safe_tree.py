"""Hold and remove Walkthrough's own temporary folders without ever following a link.

On Windows with Python 3.10 to 3.12, shutil.rmtree is not safe against a concurrent swap: if another local
process replaces a folder it has listed with a junction before it descends, rmtree deletes the contents of the
junction's target, outside the temporary folder. Here every folder is opened without following reparse points,
checked through its own handle, and kept open without delete sharing while its children are removed relative to
that handle. Nobody can rename or replace a held folder, so the walk never leaves the tree it started in.
A link found anywhere, the root included, is removed as the link itself and never entered.
"""

from contextlib import ExitStack, contextmanager
import os
from pathlib import Path
import secrets
import shutil
import stat
import struct
import sys
import tempfile
from threading import RLock
import time
import weakref

LINK_REMOVED = ('A link or junction appeared inside a temporary folder. It was removed as a link only; '
                'nothing it pointed to was touched.')
REPLACED = ('A temporary folder was moved or replaced just before cleanup. What was left of it stays where it '
            'is, and nothing outside it was touched.')
MOVED = 'A temporary working folder moved or became a link. Nothing was written through it.'
_DEPTH = 256  # Walkthrough's own scratch is a few levels deep; anything deeper is left and reported.


def left_message(count, path=None):
    items = 'item' if count == 1 else 'items'
    where = f'in {path}' if path is not None else 'in the temporary folder'
    return (f'Could not remove {count} temporary {items}. They were left {where}. '
            'Close any program using them, then delete the folder.')


class Outcome:
    def __init__(self):
        self.removed = 0   # files and folders removed
        self.links = 0     # links and junctions removed as links
        self.left = 0      # entries that could not be removed, for example in use, the root included
        self.replaced = False  # the folder itself was no longer the one made: never touched

    def messages(self, path=None):
        """Plain words for the person. path is None when identifiers must not be shown."""
        found = []
        if self.links:
            found.append(LINK_REMOVED)
        if self.replaced:
            found.append(REPLACED)
        if self.left:
            found.append(left_message(self.left, path))
        return found


def _stderr(message):
    if sys.stderr is not None:
        print(f'walkthrough: {message}', file=sys.stderr, flush=True)


_REPORTER = [_stderr]


def set_reporter(report):
    """Where cleanup notes go when a TemporaryFolder has no report of its own: standard error by default.
    The desktop app has no console and shows them in its status line instead. Returns the previous one."""
    previous, _REPORTER[0] = _REPORTER[0], report or _stderr
    return previous


if os.name == 'nt':
    import ctypes
    from ctypes import wintypes

    _k32 = ctypes.WinDLL('kernel32', use_last_error=True)
    _ntdll = ctypes.WinDLL('ntdll')

    class _UnicodeString(ctypes.Structure):
        _fields_ = [('Length', wintypes.USHORT), ('MaximumLength', wintypes.USHORT), ('Buffer', ctypes.c_void_p)]

    class _ObjectAttributes(ctypes.Structure):
        _fields_ = [('Length', wintypes.ULONG), ('RootDirectory', wintypes.HANDLE),
                    ('ObjectName', ctypes.POINTER(_UnicodeString)), ('Attributes', wintypes.ULONG),
                    ('SecurityDescriptor', ctypes.c_void_p), ('SecurityQualityOfService', ctypes.c_void_p)]

    class _IoStatus(ctypes.Structure):
        _fields_ = [('Status', ctypes.c_void_p), ('Information', ctypes.c_void_p)]

    class _HandleInfo(ctypes.Structure):
        _fields_ = [('attributes', wintypes.DWORD), ('created', wintypes.FILETIME),
                    ('accessed', wintypes.FILETIME), ('written', wintypes.FILETIME), ('volume', wintypes.DWORD),
                    ('size_high', wintypes.DWORD), ('size_low', wintypes.DWORD), ('links', wintypes.DWORD),
                    ('index_high', wintypes.DWORD), ('index_low', wintypes.DWORD)]

    class _BasicInfo(ctypes.Structure):
        _fields_ = [('created', ctypes.c_longlong), ('accessed', ctypes.c_longlong),
                    ('written', ctypes.c_longlong), ('changed', ctypes.c_longlong), ('attributes', wintypes.DWORD)]

    class _IdInfo(ctypes.Structure):
        _fields_ = [('volume', ctypes.c_ulonglong), ('id', ctypes.c_ubyte * 16)]

    class _IdDescriptor(ctypes.Structure):
        _fields_ = [('size', wintypes.DWORD), ('type', ctypes.c_int), ('id', ctypes.c_ubyte * 16)]

    _k32.OpenFileById.restype = wintypes.HANDLE
    _k32.OpenFileById.argtypes = (wintypes.HANDLE, ctypes.POINTER(_IdDescriptor), wintypes.DWORD, wintypes.DWORD,
                                  wintypes.LPVOID, wintypes.DWORD)
    _k32.CreateFileW.restype = wintypes.HANDLE
    _k32.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                 wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    _k32.CloseHandle.argtypes = (wintypes.HANDLE,)
    _k32.GetFileInformationByHandle.argtypes = (wintypes.HANDLE, ctypes.POINTER(_HandleInfo))
    _k32.GetFileInformationByHandleEx.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    _k32.SetFileInformationByHandle.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD)
    _k32.GetFinalPathNameByHandleW.restype = wintypes.DWORD
    _k32.GetFinalPathNameByHandleW.argtypes = (wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD)
    _ntdll.NtCreateFile.restype = ctypes.c_long
    _ntdll.NtCreateFile.argtypes = (ctypes.POINTER(wintypes.HANDLE), wintypes.ULONG,
                                    ctypes.POINTER(_ObjectAttributes), ctypes.POINTER(_IoStatus), ctypes.c_void_p,
                                    wintypes.ULONG, wintypes.ULONG, wintypes.ULONG, wintypes.ULONG,
                                    ctypes.c_void_p, wintypes.ULONG)
    _ntdll.RtlNtStatusToDosError.restype = wintypes.ULONG
    _ntdll.RtlNtStatusToDosError.argtypes = (ctypes.c_long,)
    _advapi = ctypes.WinDLL('advapi32', use_last_error=True)
    _advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = (
        wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wintypes.ULONG))
    _k32.LocalFree.restype = ctypes.c_void_p
    _k32.LocalFree.argtypes = (ctypes.c_void_p,)
    _INVALID = wintypes.HANDLE(-1).value
    # What tempfile.mkdtemp gives on current Python (os.mkdir(path, 0o700)): a protected, owner-only folder that
    # passes the same access on to everything inside it, whatever the parent folder allows.
    PRIVATE = 'D:P(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;FA;;;OW)'

    DELETE, SYNCHRONIZE = 0x10000, 0x100000
    LIST, READ_ATTRIBUTES, WRITE_ATTRIBUTES = 0x1, 0x80, 0x100
    SHARE_READ, SHARE_WRITE, SHARE_DELETE = 0x1, 0x2, 0x4
    # Read and write sharing only: while a handle is open, nobody can rename, remove or replace the folder.
    HOLD_SHARE = SHARE_READ | SHARE_WRITE
    BACKUP, OPEN_REPARSE = 0x02000000, 0x00200000
    DIRECTORY, READONLY, REPARSE, NORMAL = 0x10, 0x1, 0x400, 0x80
    # NtCreateFile dispositions and options.
    _OPEN, _CREATE, _OPEN_IF = 1, 2, 3
    _DIRECTORY_FILE, _SYNCHRONOUS, _BACKUP_INTENT, _OPEN_REPARSE = 0x1, 0x20, 0x4000, 0x00200000
    _CASE_INSENSITIVE = 0x40
    _BOTH_DIRECTORY, _BOTH_DIRECTORY_RESTART, _DISPOSITION, _DISPOSITION_EX, _BASIC = 10, 11, 4, 21, 0
    _DELETE_FLAGS = 0x1 | 0x2 | 0x10  # delete, POSIX semantics (the name goes at once), ignore read-only

    def _long(path):
        """An extended-length path, so deep scratch folders work without the long path setting."""
        text = os.path.abspath(os.fspath(path))
        if text.startswith('\\\\?\\'):
            return text
        if text.startswith('\\\\'):
            return '\\\\?\\UNC\\' + text[2:]
        return '\\\\?\\' + text

    def _close(handle):
        if handle is not None:
            _k32.CloseHandle(handle)

    def _open_path(path, access, share=HOLD_SHARE, follow=False):
        handle = _k32.CreateFileW(_long(path), access, share, None, 3, BACKUP | (0 if follow else OPEN_REPARSE),
                                  None)
        if handle in (None, _INVALID):
            raise ctypes.WinError(ctypes.get_last_error())
        return handle

    def _open_at(parent, name, access, share, disposition=_OPEN, options=0):
        """Open or create one entry relative to a held folder handle, never following a final link.
        A folder this creates gets the PRIVATE security descriptor."""
        data = name.encode('utf-16-le', 'surrogatepass')
        buffer = ctypes.create_string_buffer(data + b'\0\0')
        text = _UnicodeString(len(data), len(data) + 2, ctypes.cast(buffer, ctypes.c_void_p))
        descriptor = ctypes.c_void_p()
        if disposition != _OPEN and not _advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW(
                PRIVATE, 1, ctypes.byref(descriptor), None):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            attributes = _ObjectAttributes(ctypes.sizeof(_ObjectAttributes), parent, ctypes.pointer(text),
                                           _CASE_INSENSITIVE, descriptor.value, None)
            handle, status = wintypes.HANDLE(), _IoStatus()
            result = _ntdll.NtCreateFile(ctypes.byref(handle), access | SYNCHRONIZE, ctypes.byref(attributes),
                                         ctypes.byref(status), None, 0, share, disposition,
                                         options | _SYNCHRONOUS | _BACKUP_INTENT | _OPEN_REPARSE, None, 0)
        finally:
            if descriptor.value:
                _k32.LocalFree(descriptor)
        if result < 0:
            raise ctypes.WinError(_ntdll.RtlNtStatusToDosError(result))
        return handle.value

    def _info(handle):
        """(attributes, (volume serial, file index)) of the object behind a handle."""
        info = _HandleInfo()
        if not _k32.GetFileInformationByHandle(handle, ctypes.byref(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        return info.attributes, (info.volume, info.index_high << 32 | info.index_low)

    def _entries(handle):
        """(name, file index, attributes) of every child, read from the held handle itself."""
        found, buffer, kind = [], ctypes.create_string_buffer(65536), _BOTH_DIRECTORY_RESTART
        while True:
            if not _k32.GetFileInformationByHandleEx(handle, kind, buffer, len(buffer)):
                error = ctypes.get_last_error()
                if error == 18:  # ERROR_NO_MORE_FILES
                    return found
                raise ctypes.WinError(error)
            kind, offset, raw = _BOTH_DIRECTORY, 0, buffer.raw
            while True:
                following, = struct.unpack_from('<I', raw, offset)
                attributes, length = struct.unpack_from('<II', raw, offset + 56)
                index, = struct.unpack_from('<Q', raw, offset + 96)
                name = raw[offset + 104:offset + 104 + length].decode('utf-16-le', 'surrogatepass')
                if name not in ('.', '..'):
                    found.append((name, index, attributes))
                if not following:
                    break
                offset += following

    def _delete(handle, attributes):
        """Mark the exact object behind this handle for deletion. For a link that is the link itself."""
        flags = wintypes.DWORD(_DELETE_FLAGS)
        if _k32.SetFileInformationByHandle(handle, _DISPOSITION_EX, ctypes.byref(flags), 4):
            return
        error = ctypes.get_last_error()
        if error not in (1, 50, 87):  # file systems without POSIX deletes, such as FAT
            raise ctypes.WinError(error)
        if attributes & READONLY:
            basic = _BasicInfo(0, 0, 0, 0, (attributes & ~READONLY) or NORMAL)
            if not _k32.SetFileInformationByHandle(handle, _BASIC, ctypes.byref(basic), ctypes.sizeof(basic)):
                raise ctypes.WinError(ctypes.get_last_error())
        flag = ctypes.c_ubyte(1)
        if not _k32.SetFileInformationByHandle(handle, _DISPOSITION, ctypes.byref(flag), 1):
            raise ctypes.WinError(ctypes.get_last_error())

    def _file_id(handle):
        """The volume serial and 128-bit file id, unique on NTFS and ReFS alike."""
        info = _IdInfo()
        if not _k32.GetFileInformationByHandleEx(handle, 18, ctypes.byref(info), ctypes.sizeof(info)):
            raise ctypes.WinError(ctypes.get_last_error())
        return info.volume, bytes(info.id)

    def _open_id(hint, file_id):
        """Open an object by its file id for its attributes and name only, wherever it is now.
        (NTFS refuses to delete through a handle opened by id.)"""
        descriptor = _IdDescriptor(ctypes.sizeof(_IdDescriptor), 2, (ctypes.c_ubyte * 16).from_buffer_copy(file_id))
        handle = _k32.OpenFileById(hint, ctypes.byref(descriptor), READ_ATTRIBUTES,
                                   SHARE_READ | SHARE_WRITE | SHARE_DELETE, None, BACKUP | OPEN_REPARSE)
        if handle in (None, _INVALID):
            raise ctypes.WinError(ctypes.get_last_error())
        return handle

    def _final(handle):
        buffer = ctypes.create_unicode_buffer(32768)
        size = _k32.GetFinalPathNameByHandleW(handle, buffer, len(buffer), 0)
        if not size or size >= len(buffer):
            raise ctypes.WinError(ctypes.get_last_error())
        return buffer.value

    class _Walk:
        def __init__(self, outcome):
            self.outcome = outcome
            self.waited = 0.

        def clear(self, handle, volume, depth=0):
            """Remove every child of a held folder, relative to its handle. True when it ends up empty."""
            stalled = 0
            for _ in range(12):  # later passes pick up anything renamed or added while the first ran
                try:
                    entries = _entries(handle)
                except OSError:
                    break
                if not entries:
                    return True
                if sum([self.child(handle, volume, *entry, depth) for entry in entries]):
                    stalled = 0
                else:
                    # Nothing went: in use, or another process is renaming it right now. Wait briefly, then stop.
                    stalled += 1
                    if stalled > 4 or self.waited >= .5:  # one budget for the whole tree, however deep
                        break
                    time.sleep(.005 * stalled)
                    self.waited += .005 * stalled
            try:
                remaining = len(_entries(handle))
            except OSError:
                remaining = 1
            self.outcome.left += remaining
            return not remaining

        def child(self, parent, volume, name, index, attributes, depth):
            folder = attributes & DIRECTORY and not attributes & REPARSE
            access = DELETE | READ_ATTRIBUTES | (LIST if folder else WRITE_ATTRIBUTES)
            try:
                handle = _open_at(parent, name, access, HOLD_SHARE if folder else HOLD_SHARE | SHARE_DELETE)
            except FileNotFoundError:
                return True  # already gone
            except OSError:
                return False  # in use or not allowed: leave it
            try:
                found, identity = _info(handle)
                if found & REPARSE:
                    _delete(handle, found)  # the link only; it was never entered
                    self.outcome.links += 1
                    return True
                if identity != (volume, index):
                    return False  # not what was listed: leave it alone
                if found & DIRECTORY and (depth >= _DEPTH or not self.clear(handle, volume, depth + 1)):
                    return False
                _delete(handle, found)
                self.outcome.removed += 1
                return True
            except OSError:
                return False
            finally:
                _close(handle)

    class _Hold:
        """An open handle that keeps one real folder in place. Never a link: that is refused."""
        def __init__(self, path, handle):
            self.path = path
            self.handle = handle
            try:
                attributes, self.identity = _info(handle)
            except OSError:
                _close(handle)
                raise
            if attributes & REPARSE or not attributes & DIRECTORY:
                _close(handle)
                raise OSError(MOVED)

        @classmethod
        def at(cls, path):
            return cls(path, _open_path(path, LIST | READ_ATTRIBUTES | SYNCHRONIZE))

        def close(self):
            _close(self.handle)
            self.handle = None

    def _create(parent, name):
        """Create a new folder relative to a held parent and return the handle that holds it."""
        return _open_at(parent, name, LIST | READ_ATTRIBUTES, HOLD_SHARE, _CREATE, _DIRECTORY_FILE)

    def _remove(path, identity, outcome):
        try:
            handle = _open_path(path, DELETE | LIST | READ_ATTRIBUTES | SYNCHRONIZE)
        except FileNotFoundError:
            if identity is not None:  # our own folder, moved away in the instant after its hold was released
                outcome.replaced = True
            return
        except OSError:  # in use, for example a program's working folder: left where it is
            outcome.left += 1
            return
        try:
            found, current = _info(handle)
            if found & REPARSE:
                _delete(handle, found)
                outcome.links += 1
                if identity is not None:  # and our own folder was moved somewhere else
                    outcome.replaced = True
                return
            if identity is not None and current != identity or not found & DIRECTORY:
                outcome.replaced = True
                return
            if _Walk(outcome).clear(handle, current[0]):
                _delete(handle, found)
                outcome.removed += 1
            else:
                outcome.left += 1
        except OSError:
            outcome.left += 1
        finally:
            _close(handle)

    def _unlink_link(path, outcome):
        """Remove whatever is at path only if it is a link. A real folder or file there is never touched."""
        try:
            handle = _open_path(path, DELETE | READ_ATTRIBUTES | SYNCHRONIZE, HOLD_SHARE | SHARE_DELETE)
        except OSError:
            return
        try:
            found, _ = _info(handle)
            if found & REPARSE:
                _delete(handle, found)
                outcome.links += 1
        except OSError:
            outcome.left += 1
        finally:
            _close(handle)

    def _remove_held(root, outcome):
        """Empty a held root, then remove it where it really is.

        The root must be released before it can be opened for deletion. If another process renames it in that
        instant, perhaps leaving a link at its old name, its file id still finds it: the folder is reopened at its
        current name without following links, and removed only if the new handle shows the same 128-bit id.
        """
        _Walk(outcome).clear(root.handle, root.identity[0])
        outcome.left = 0  # counted once below, when the root itself is removed
        try:
            file_id = _file_id(root.handle)  # (volume serial, 128-bit id)
            hint = _open_path(os.path.dirname(os.path.abspath(root.path)), READ_ATTRIBUTES,
                              SHARE_READ | SHARE_WRITE | SHARE_DELETE, follow=True)
        except OSError:
            root.close()
            _remove(root.path, root.identity, outcome)
            return
        busy = False
        try:
            root.close()
            # A retry means another process holds it open right now, perhaps while renaming it.
            for attempt in range(20):
                if attempt:
                    time.sleep(.005 * attempt)
                try:
                    finder = _open_id(hint, file_id[1])
                except OSError:  # gone already, or a file system without id opens
                    _remove(root.path, root.identity, outcome)
                    return
                try:
                    where = _final(finder)
                except OSError:
                    continue
                finally:
                    _close(finder)
                try:
                    handle = _open_path(where, DELETE | LIST | READ_ATTRIBUTES | SYNCHRONIZE)
                except PermissionError:  # sharing violation or access denied: in use
                    busy = True
                    continue
                except OSError:
                    busy = False
                    continue
                try:
                    found, identity = _info(handle)
                    if found & REPARSE or not found & DIRECTORY or _file_id(handle) != file_id:
                        busy = False  # something else is at that name now
                        continue
                    if _Walk(outcome).clear(handle, identity[0]):
                        _delete(handle, found)
                        outcome.removed += 1
                    else:
                        outcome.left += 1
                except OSError:
                    outcome.left += 1
                finally:
                    _close(handle)
                # If it was moved away first, a link may now sit at its old name: remove that as a link too.
                _unlink_link(root.path, outcome)
                return
        finally:
            _close(hint)
        if busy:
            outcome.left += 1  # still in use: it stays, and the note names it where allowed
        else:
            outcome.replaced = True

else:
    class _Hold:
        def __init__(self, path, identity):
            self.path, self.identity, self.handle = path, identity, None

        @classmethod
        def at(cls, path):
            info = os.lstat(path)
            if not stat.S_ISDIR(info.st_mode):
                raise OSError(MOVED)
            return cls(path, (info.st_dev, info.st_ino))

        def close(self):
            pass

    def _remove(path, identity, outcome):
        """shutil.rmtree where it is fd-based (avoids_symlink_attacks): it unlinks links inside without following
        them, but does not say how many. Without an fd-based rmtree the folder is left and reported instead:
        a path-based walk could follow a link swapped in between its checks."""
        try:
            info = os.lstat(path)
        except FileNotFoundError:
            if identity is not None:
                outcome.replaced = True
            return
        except OSError:
            outcome.left += 1
            return
        if stat.S_ISLNK(info.st_mode):
            try:
                os.unlink(path)
                outcome.links += 1
            except OSError:
                outcome.left += 1
            if identity is not None:  # our own folder was moved somewhere else
                outcome.replaced = True
            return
        if identity is not None and (info.st_dev, info.st_ino) != identity or not stat.S_ISDIR(info.st_mode):
            outcome.replaced = True
            return
        if not shutil.rmtree.avoids_symlink_attacks:
            outcome.left += 1
            return

        def failed(*_):
            outcome.left += 1

        try:
            if sys.version_info >= (3, 12):
                shutil.rmtree(path, onexc=failed)
            else:
                shutil.rmtree(path, onerror=failed)
        except OSError:
            outcome.left += 1


def remove_files(path, identity, files):
    """Remove a verified flat folder. Never walk or delete anything added to it.

    The caller supplies a held folder's identity and the stat results for its files.
    Recheck the exact set after obtaining delete access, including each file identity.
    """
    def check(name, current):
        original = files[name]
        if (not stat.S_ISREG(current.st_mode) or current.st_nlink != 1
                or not os.path.samestat(original, current)
                or current.st_mtime_ns != original.st_mtime_ns or current.st_size != original.st_size):
            raise OSError(MOVED)

    with ExitStack() as stack:
        if os.name == 'nt':
            root = _open_path(path, DELETE | LIST | READ_ATTRIBUTES | SYNCHRONIZE)
            stack.callback(_close, root)
            attributes, found = _info(root)
            if found != identity or attributes & REPARSE or not attributes & DIRECTORY:
                raise OSError(MOVED)
            with ExitStack() as children:
                handles = []
                if {name for name, *_ in _entries(root)} != files.keys():
                    raise OSError(MOVED)
                for name in files:
                    handle = _open_at(root, name, DELETE | READ_ATTRIBUTES | WRITE_ATTRIBUTES, SHARE_READ)
                    children.callback(_close, handle)
                    flags, _ = _info(handle)
                    if flags & (REPARSE | DIRECTORY):
                        raise OSError(MOVED)
                    check(name, os.lstat(os.path.join(path, name)))
                    handles.append((handle, flags))
                for handle, flags in handles:
                    _delete(handle, flags)
            _delete(root, attributes)
        else:
            fd = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
            stack.callback(os.close, fd)
            info = os.fstat(fd)
            if (info.st_dev, info.st_ino) != identity or set(os.listdir(fd)) != files.keys():
                raise OSError(MOVED)
            for name in files:
                check(name, os.stat(name, dir_fd=fd, follow_symlinks=False))
            for name in files:
                os.unlink(name, dir_fd=fd)
            if not os.path.samestat(info, os.lstat(path)):
                raise OSError(MOVED)
            os.rmdir(path)


def remove_tree(path, identity=None):
    """Remove a folder and everything below it without following any link. Returns an Outcome.

    identity, when given, is the folder's (volume, file id) from when it was made. A folder that no longer
    matches is left untouched. Nothing is raised for leftovers: they are counted in the Outcome.
    """
    outcome = Outcome()
    _remove(path, identity, outcome)
    return outcome


def remove_made(path, identity, *, unless=None):
    """Remove a folder this program made earlier, only while it is still that same real folder. Returns an Outcome.

    The folder is opened without following links and held, and its identity is checked through that handle before
    anything inside is looked at or removed. A link, a file or another folder at path is a replacement and is left
    untouched (Outcome.replaced). unless names a child: while the held folder has it, everything stays
    (Outcome.left). Anything in use is left too and counted.
    """
    outcome = Outcome()
    try:
        hold = _Hold.at(path)
    except FileNotFoundError:
        return outcome  # already gone
    except PermissionError:
        outcome.left += 1  # in use or not allowed
        return outcome
    except OSError:
        outcome.replaced = True  # a link or a file: never ours to touch
        return outcome
    try:
        if hold.identity != identity:
            outcome.replaced = True
            return outcome
        if os.name == 'nt':
            names = {name.casefold() for name, _, _ in _entries(hold.handle)}
        else:
            names = {name.casefold() for name in os.listdir(path)}
        if unless is not None and unless.casefold() in names:
            outcome.left += 1
            return outcome
        if os.name == 'nt':
            # Emptied relative to the held handle, so nothing outside the folder can be reached.
            emptied = _Walk(outcome).clear(hold.handle, identity[0])
    except OSError:
        outcome.left += 1
        return outcome
    finally:
        hold.close()
    if os.name != 'nt':
        try:
            info = os.lstat(path)
        except OSError:
            return outcome
        if stat.S_ISLNK(info.st_mode) or (info.st_dev, info.st_ino) != identity:
            outcome.replaced = True
            return outcome
        _remove(path, identity, outcome)
        return outcome
    if not emptied:
        outcome.left += 1
        return outcome
    try:
        handle = _open_path(path, DELETE | READ_ATTRIBUTES | SYNCHRONIZE)
    except FileNotFoundError:
        return outcome
    except OSError:
        outcome.left += 1
        return outcome
    try:
        found, current = _info(handle)
        if found & REPARSE or current != identity:
            outcome.replaced = True  # swapped in the instant after the hold: left untouched
            return outcome
        _delete(handle, found)
        outcome.removed += 1
    except OSError:
        outcome.left += 1
    finally:
        _close(handle)
    return outcome


_LOCK = RLock()
# normalised path -> (_Hold, the holds list of its TemporaryFolder). Never the folder object itself, so a
# forgotten TemporaryFolder is still collected and its finalizer releases and removes everything.
_HELD = {}


def _key(path):
    return os.path.normcase(os.path.abspath(os.fspath(path)))


def _held(path):
    with _LOCK:
        return _HELD.get(_key(path))


def _keys(hold):
    keys = {_key(hold.path)}
    if hold.handle is not None:
        try:
            final = _final(hold.handle)
        except OSError:
            pass
        else:
            if final.startswith('\\\\?\\') and not final.startswith('\\\\?\\UNC\\'):
                keys.add(_key(final[4:]))  # the same folder, as callers that resolve() their paths name it
    return keys


def _register(hold, holds):
    hold.keys = _keys(hold)
    with _LOCK:
        for key in hold.keys:
            _HELD[key] = (hold, holds)


def _unregister(hold):
    with _LOCK:
        for key in getattr(hold, 'keys', ()):
            if _HELD.get(key, (None,))[0] is hold:
                del _HELD[key]


def _adopt(hold, holds):
    _register(hold, holds)
    with _LOCK:
        holds.append(hold)


def mkdtemp(prefix=None, dir=None):
    """tempfile.mkdtemp, except that inside a held Walkthrough temporary folder the new folder is created
    relative to its held parent and held until that temporary folder is cleaned up."""
    found = _held(dir) if dir is not None and os.name == 'nt' else None
    if found is None:
        return tempfile.mkdtemp(prefix=prefix, dir=dir)
    parent, holds = found
    for _ in range(100):
        name = (prefix or 'tmp') + secrets.token_hex(6)
        try:
            handle = _create(parent.handle, name)
        except FileExistsError:
            continue
        path = os.path.join(dir, name)
        _adopt(_Hold(path, handle), holds)
        return path
    raise FileExistsError('No usable temporary folder name.')


def make_dir(path):
    """Path.mkdir(parents=True, exist_ok=True). A folder directly inside a held folder is created or opened
    relative to it, refused if it is a link, and held until the temporary folder is cleaned up."""
    path = Path(path)
    if os.name == 'nt' and _held(path) is None and (found := _held(path.parent)) is not None:
        parent, holds = found
        handle = _open_at(parent.handle, path.name, LIST | READ_ATTRIBUTES, HOLD_SHARE, _OPEN_IF, _DIRECTORY_FILE)
        _adopt(_Hold(str(path), handle), holds)  # refuses, and closes, a link found at that name
        return path
    path.mkdir(parents=True, exist_ok=True)
    return path


def _new_root(prefix, suffix, dir):
    """A new private folder, created and opened in one step on Windows so it cannot be swapped first."""
    if dir is None:
        dir = tempfile.gettempdir()
    if os.name != 'nt':
        name = tempfile.mkdtemp(suffix, prefix, dir)
        return _Hold.at(name)
    parent = _open_path(dir, 0x4 | SYNCHRONIZE, SHARE_READ | SHARE_WRITE | SHARE_DELETE, follow=True)
    try:
        for _ in range(100):
            name = (prefix or 'tmp') + secrets.token_hex(6) + (suffix or '')
            try:
                handle = _create(parent, name)
            except FileExistsError:
                continue
            return _Hold(os.path.join(dir, name), handle)
        raise FileExistsError('No usable temporary folder name.')
    finally:
        _close(parent)


def _finish(root, holds, delete, path, report):
    with _LOCK:
        for hold in holds:
            _unregister(hold)
            hold.close()
        holds.clear()
        _unregister(root)
    outcome = Outcome()
    if not delete:
        root.close()
        return outcome
    if os.name == 'nt':
        _remove_held(root, outcome)  # emptied while still held, so nothing can be swapped during the walk
    else:
        root.close()
        _remove(root.path, root.identity, outcome)
    for message in outcome.messages(path):
        (report or _REPORTER[0])(message)
    return outcome


@contextmanager
def candidate(parent, prefix):
    """Hold a scratch copy with its parent only on success. Release failed copies immediately."""
    root = _new_root(prefix, None, parent)
    try:
        yield Path(root.path)
    except BaseException:
        _finish(root, [], True, None, None)
        raise
    else:
        found = _held(parent)
        if found is None:
            root.close()
        else:
            _adopt(root, found[1])


class TemporaryFolder:
    """tempfile.TemporaryDirectory with a held root and a remover that never follows a link.

    The root stays held for the folder's lifetime. Folders created inside it with mkdtemp() or make_dir()
    are held too. Cleanup never raises for leftovers: it reports them in plain words through report, or
    else the set_reporter() target (standard error by default), naming the folder only when anonymize is False.
    Folders created here, the root and the held work folders, get the PRIVATE owner-only security descriptor.
    """

    def __init__(self, suffix=None, prefix=None, dir=None, *, delete=True, anonymize=True, report=None):
        self._root = _new_root(prefix, suffix, None if dir is None else os.fspath(dir))
        self.name = self._root.path
        self.identity = self._root.identity
        self._holds = []
        self.outcome = None
        _register(self._root, self._holds)
        self._finalizer = weakref.finalize(self, _finish, self._root, self._holds, delete,
                                           None if anonymize else self.name, report)

    def __repr__(self):
        return f'<{self.__class__.__name__} {self.name!r}>'

    def __enter__(self):
        return self.name

    def __exit__(self, *_):
        self.cleanup()

    def cleanup(self):
        if self._finalizer.alive:
            self.outcome = self._finalizer()


@contextmanager
def held(path):
    """Keep an existing real folder in place for the duration. Raises OSError if it is a link."""
    hold = _Hold.at(path)
    try:
        yield hold
    finally:
        hold.close()
