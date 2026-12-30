"""Private, disposable snapshots of completed offline analysis. Never publish from here."""

from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat
from secrets import token_hex

from . import extract, inventory, model_scale, replay, report, safe_tree
from .app.safety import _private_directory


# Bump when replay interpretation, decoded arrays or synthetic inputs change.
ANALYSIS_VERSION = 2
MAX_BYTES = 4 * 1024**3
_ENTRY = re.compile(r'[0-9a-f]{20}-[a-z0-9_]{8,12}')
_MANIFEST = 'manifest.json'
_OWNER = '.walkthrough-analysis'
_DIGEST = re.compile(r'[0-9a-f]{64}')
REPLAY_FILES = ('trace.jsonl', 'roommap.json', 'stdout.jsonl')
ANALYSIS_FILES = (*REPLAY_FILES, 'cache.npz')
DEMO_FILES = ('demo.npz', 'demo.driver.jsonl.gz', 'demo-reflections.json', 'demo-events.jsonl',
              'demo-log.txt', 'demo-route.npz')
_FORMATS = (REPLAY_FILES, ANALYSIS_FILES, DEMO_FILES)
ANSWER = 'answer.json'
_WRITING = re.compile(r'answer-[0-9a-f]{16}\.tmp')


def location():
    return replay._local_appdata() / 'Walkthrough' / 'Analyses'


def overlaps(output, root=None):
    """Never put the private store inside a selected output tree or vice versa."""
    root = replay._path_key((root or location()).absolute())
    output = replay._path_key(output.absolute())
    return root.is_relative_to(output) or output.is_relative_to(root)


def check_output(output, root=None):
    if overlaps(output, root):
        raise replay.InputError('Choose an output folder separate from the private analysis store.')


_EXPORT_FILES = inventory.PAGES | inventory.DATA | {
    'compare.json', 'compare.html', 'sessions.json', 'radio_history.html', 'radio_history.json',
}
_EXPORT_NAME = re.compile(r'(?:active-[0-9]+[.]zip|(?:split|overlay|preview)-'
                          r'(?:(?:master-hevc|share-1080|x-web)[.]mp4|(?:camera|marks)[.]json|'
                          r'(?:check|alignment)[.]jpg))')


def _check_ancestor(path):
    # A report may predate this store, or LOCALAPPDATA may have moved since publication.
    # Inspect only direct names, including partial reports and HTML-only share bundles.
    with os.scandir(path) as entries:
        for entry in entries:
            name = entry.name.lower()
            if name in _EXPORT_FILES or _EXPORT_NAME.fullmatch(name):
                raise OSError('Analysis storage would overlap a Walkthrough export.')


def key(*parts):
    data = json.dumps([ANALYSIS_VERSION, report.SCHEMA_VERSION, *parts], sort_keys=True)
    return hashlib.sha256(data.encode()).hexdigest()


def replay_key(recording, room, tool, executable, options, anonymize, scales=None):
    build = replay.lhtool_build(tool)
    # A replay without size corrections keeps the name it always had, and so do these three: a further field would hide
    # every analysis that an older version saved. The hash of the tool tells two builds apart in any case.
    corrected = [model_scale.digests(scales)] if scales else []
    return key(recording, room, executable, dict(version=build.version, commit=build.commit, dirty=build.dirty),
               replay.SESSION_OPTIONS, options, anonymize, *corrected)


def verify_replay(identity, inputs, tool, options, anonymize, cancel=None):
    """Recompute the entire key, including the tool's adjacent release metadata."""
    try:
        # The decoder and replay read separately. Catch a replacement even if the original bytes returned.
        if inputs.recording_signature and replay.file_signature(inputs.recording.stat()) != inputs.recording_signature:
            raise replay.InputError(replay.INPUT_CHANGED)
        current = replay_key(extract.sha256(inputs.recording, cancel), extract.sha256(inputs.room, cancel),
                             tool, extract.sha256(tool, cancel), options, anonymize, inputs.model_scale)
    except OSError as error:
        raise replay.InputError(replay.INPUT_CHANGED) from error
    if current != identity:
        raise replay.InputError(replay.INPUT_CHANGED)


@contextmanager
def _directory(root, create=False):
    """Check ancestors in order, before descending. Hold the private tree during access."""
    if not root.is_absolute() or '..' in root.parts or replay._remote_drive(root):
        raise OSError('Not a local analysis folder.')
    with ExitStack() as stack:
        for path in (*reversed(root.parents), root):
            if path == Path(root.anchor):
                _check_ancestor(path)
                continue
            if create:
                try:
                    path.lstat()
                except FileNotFoundError:
                    try:
                        _private_directory(path)
                    except FileExistsError:
                        pass  # Another writer won first use. Check it like any existing folder.
            stack.enter_context(safe_tree.held(path))
            _check_ancestor(path)
        yield


def _file(path):
    info = path.lstat()
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise OSError('Unexpected analysis file.')
    return info


def _reader(path):
    """Open a single regular file without following a substituted link."""
    info = _file(path)
    if os.name == 'nt':
        import msvcrt

        handle = safe_tree._open_path(path, 0x80000000, safe_tree.SHARE_READ)  # GENERIC_READ
        try:
            if safe_tree._info(handle)[0] & (safe_tree.REPARSE | safe_tree.DIRECTORY):
                raise OSError('Unexpected analysis file.')
            fd = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
        except BaseException:
            safe_tree._close(handle)
            raise
    else:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    stream = os.fdopen(fd, 'rb')
    if not os.path.samestat(info, os.fstat(fd)):
        stream.close()
        raise OSError('Analysis file changed.')
    return stream


@contextmanager
def _writer(path, created):
    with path.open('xb') as stream:
        if created is not None:
            created[path.name] = os.fstat(stream.fileno())
        yield stream


def _copy(source, dest, names, cancel, created=None):
    # Recreate the manifest independently. Only this caller selects names or destinations.
    digests = {}
    for name in names:
        digest = hashlib.sha256()
        with _reader(source / name) as src, _writer(dest / name, created) as dst:
            replay._copy(src, dst, cancel, digest)
        digests[name] = digest.hexdigest()
    return digests


def _manifest(identity, digests):
    return json.dumps([identity, digests], sort_keys=True).encode()


def _marker(name, manifest):
    return f'walkthrough.analysis v1 {name} {hashlib.sha256(manifest).hexdigest()}'.encode()


def _inspect(path):
    """A directory name alone never proves ownership. Require our exact published format."""
    children = {p.name for p in path.iterdir()}
    # Only an otherwise complete analysis may have a report reference or an interrupted update.
    extras = {n for n in children if n == ANSWER or _WRITING.fullmatch(n)}
    children -= extras
    names = next((group for group in _FORMATS if children == {_MANIFEST, _OWNER, *group}), None)
    if names is None or extras and names != ANALYSIS_FILES:
        raise OSError('Unexpected analysis contents.')
    files = {name: _file(path / name) for name in (*names, _MANIFEST, _OWNER, *extras)}
    with _reader(path / _MANIFEST) as stream:
        manifest = stream.read(4096)
    with _reader(path / _OWNER) as stream:
        marker = stream.read(256)
    if len(manifest) == 4096 or marker != _marker(path.name, manifest):
        raise OSError('Unrecognized analysis marker.')
    try:
        identity, digests = json.loads(manifest)
        if (not _DIGEST.fullmatch(identity) or not path.name.startswith(identity[:20] + '-')
                or not isinstance(digests, dict) or digests.keys() != set(names)
                or not all(_DIGEST.fullmatch(value) for value in digests.values())
                or manifest != _manifest(identity, digests)):
            raise ValueError
    except (ValueError, TypeError, RecursionError) as error:
        raise OSError('Invalid analysis manifest.') from error
    return identity, digests, files


def stamp(entry, answer):
    """Bind the report to this replay, including changes with restored write times."""
    from . import video

    identity, digests, _ = _inspect(entry)
    signatures = {}
    for name in digests:
        with _reader(entry / name):
            signatures[name] = video._signature(entry / name)
    return key(identity, entry.name, digests, signatures, answer)


def remember(entry, identity, answer):
    """Only update the existing analysis. Clear or eviction may have won since rendering."""
    with _directory(entry.parent):
        with safe_tree.held(entry):
            actual, digests, _ = _inspect(entry)
            if actual != identity or digests.keys() != set(ANALYSIS_FILES):
                return
            writing = entry / f'answer-{token_hex(8)}.tmp'
            stream = writing.open('xb')
            try:
                with stream:
                    stream.write(answer)
                    stream.flush()
                    os.fsync(stream.fileno())
                writing.replace(entry / ANSWER)
            except OSError:
                writing.unlink(missing_ok=True)
                raise
        _prune(entry.parent, MAX_BYTES)


def restore(root, identity, names, scratch, cancel=None):
    """Return a verified scratch copy, or a miss. Never give a renderer a private cache path."""
    try:
        with _directory(root):
            for path in root.iterdir():
                if not _ENTRY.fullmatch(path.name) or not path.name.startswith(identity[:20]):
                    continue
                try:
                    with safe_tree.held(path):
                        key, digests, files = _inspect(path)
                        if key != identity or digests.keys() != set(names):
                            continue
                        if sum(info.st_size for info in files.values()) > MAX_BYTES:
                            continue
                        with safe_tree.candidate(scratch, 'restored-') as dest:
                            if digests != _copy(path, dest, names, cancel):
                                raise OSError('Analysis digest mismatch.')
                            return dest
                except OSError:
                    continue
    except OSError:
        pass
    return None


@dataclass
class _Entry:
    path: Path
    identity: tuple
    key: str
    files: dict
    modified: int

    @property
    def size(self):
        return sum(info.st_size for info in self.files.values())

    @property
    def rank(self):
        return 'cache.npz' in self.files, self.modified, self.path


def _prune(root, limit):
    """Called with the parent held. Skip foreign entries, busy folders and any suspect tree."""
    entries = []
    complete = True
    for path in root.iterdir():
        if not _ENTRY.fullmatch(path.name):
            continue
        try:
            with safe_tree.held(path) as hold:
                key, _, files = _inspect(path)
                entries.append(_Entry(path, hold.identity, key, files, path.lstat().st_mtime_ns))
        except OSError:
            complete = False
    # All writers choose the same winner after publication, preferring a decoded upgrade.
    keep = {}
    for entry in entries:
        if entry.key not in keep or entry.rank > keep[entry.key].rank:
            keep[entry.key] = entry
    total = sum(entry.size for entry in entries)
    # Discard duplicates before evicting the oldest distinct keys.
    entries.sort(key=lambda e: (e is keep[e.key], e.modified, e.path))
    for entry in entries:
        if limit and total <= limit and entry is keep[entry.key]:
            break
        try:
            safe_tree.remove_files(entry.path, entry.identity, entry.files)
        except OSError:
            complete = False
        else:
            total -= entry.size
    return complete


def clear():
    """Remove only saved analyses. Report leftovers without disclosing private paths."""
    root = location()
    try:
        with _directory(root):
            return _prune(root, 0)
    except FileNotFoundError:
        return True
    except OSError:
        return False


def _discard_write(temporary, created):
    """Only this writer knows which files it exclusively created before interruption."""
    path = Path(temporary.name)
    with safe_tree.held(path) as hold:
        if hold.identity != temporary.identity:
            return
        files = {name: _file(path / name) for name in created}
        if not all(os.path.samestat(info, files[name]) for name, info in created.items()):
            return
    safe_tree.remove_files(path, temporary.identity, files)


def save(root, identity, folder, names, cancel=None):
    """Publish the ownership marker last. Cache failures are optional."""
    names = tuple(names)
    if names not in _FORMATS or not _DIGEST.fullmatch(identity):
        return
    try:
        manifest = _manifest(identity, dict.fromkeys(names, '0' * 64))
        overhead = len(manifest) + len(_marker('0' * 33, manifest))
        if overhead + sum(_file(folder / n).st_size for n in names) > MAX_BYTES:
            return
        with _directory(root, create=True):
            temporary = safe_tree.TemporaryFolder(prefix=identity[:20] + '-', dir=root, delete=False)
            created = {}
            complete = False
            try:
                with temporary as path:
                    dest = Path(path)
                    manifest = _manifest(identity, _copy(folder, dest, names, cancel, created))
                    replay.check_cancel(cancel)
                    with _writer(dest / _MANIFEST, created) as stream:
                        stream.write(manifest)
                    with _writer(dest / _OWNER, created) as stream:
                        stream.write(_marker(dest.name, manifest))
                    complete = True
            finally:
                if not complete:
                    try:
                        _discard_write(temporary, created)
                    except OSError:
                        pass
            _prune(root, MAX_BYTES)
    except OSError:
        pass
