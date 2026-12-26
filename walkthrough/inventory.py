"""Read-only, file-level inventory of user-selected local folders."""

from collections import defaultdict
import hashlib
import json
from pathlib import Path
import re
import stat
import zipfile
import zlib

from . import extract, findings, model_scale, replay, report


DATA = {name + '.json' for name in report.DATA_STEMS}
PAGES = {'index.html', *(name for name, _ in findings.PAGES)}
SCRATCH = {'cache.npz', 'trace.jsonl', 'stdout.jsonl', 'stderr.txt'}
REPLAY_FILES = SCRATCH | {'capture.lhraw', 'roommap.json'}
MARKER = '.walkthrough-scratch'
MANIFEST = 'walkthrough-scratch.json'
SCRATCH_MARKERS = {MARKER, MANIFEST}
STAMP = b'walkthrough.scratch v1\n'
LINKED = 'Choose a local folder without symlinks or junctions.'
MISSING = 'Folder not found. Choose an existing local folder.'
NOT_A_FOLDER = 'That is a file. Choose the folder that holds it.'


def _unusable(root):
    """Why a folder cannot be listed. A link on the way keeps its own message, whatever lies behind it."""
    for part in (*reversed(root.parents), root):
        try:
            info = part.lstat()
        except OSError:
            return MISSING
        if stat.S_ISLNK(info.st_mode) or getattr(info, 'st_file_attributes', 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            return LINKED
        if stat.S_ISREG(info.st_mode):
            return NOT_A_FOLDER
    return LINKED


def files(roots):
    visited = set()
    for root in roots:
        root = Path(root).absolute()
        if replay._remote_drive(root):
            raise replay.InputError('Choose a local disk folder.')
        if any(not replay._physical_entry(p, stat.S_ISDIR) for p in (*reversed(root.parents), root)):
            raise replay.InputError(_unusable(root))
        pending = [replay.local_path(root)]
        while pending:
            folder = pending.pop()
            if folder in visited:
                continue
            visited.add(folder)
            for path in sorted(folder.iterdir()):
                if replay._physical_entry(path, stat.S_ISDIR):
                    pending.append(path)
                elif info := replay._physical_entry(path, stat.S_ISREG):
                    yield path, info.st_size


DAMAGED = 'A report file changed or is damaged. Open the recording again.'


def member_hash(path, cancel=None):
    """Hash only a unique recording member. Do not unpack archives to disk."""
    try:
        with zipfile.ZipFile(path) as archive:
            captures = [item for item in archive.infolist() if item.filename.startswith('recording/')
                        and item.filename.count('/') == 1 and replay._capture_stem(item.filename.split('/')[1])]
            if len(captures) == 1:
                digest = hashlib.sha256()
                with archive.open(captures[0]) as handle:
                    for chunk in iter(lambda: handle.read(1 << 20), b''):
                        replay.check_cancel(cancel)
                        digest.update(chunk)
                return digest.hexdigest()
    except replay.RunCancelled:
        raise
    except (zipfile.BadZipFile, RuntimeError, EOFError, OSError, ValueError, zlib.error):
        pass
    return None


def check_stamps(folder, reports):
    """Older sets have no stamps. In a stamped set every present file must verify."""
    reports = dict(reports)
    for stem in report.OPTIONAL:
        if stem not in reports:
            reports[stem] = report.load_optional(folder, stem)
    if not any(data and 'walkthrough_sha256' in data for data in reports.values()):
        return
    for stem, data in reports.items():
        if data and not report.verifies(folder / f'{stem}.json', data['session_id']):
            raise report.OldReport(DAMAGED)


def report_set(folder, *, stamps=True):
    """Require five physical data files with an actual shared session ID.

    As in report.load_report_set, a Timeline or body-part map is checked like the others whenever it is present.
    Reports made before they existed still read.
    """
    optional = {folder / f'{stem}.json' for stem in report.OPTIONAL}
    present = [name for name in DATA if folder / name not in optional or (folder / name).exists()
               or (folder / name).is_symlink()]
    if not all(replay._physical_entry(folder / name, stat.S_ISREG) for name in present):
        raise report.OldReport()
    try:
        reports, extras = report.validated_reports(folder)
    except report.OldReport:
        raise
    except (ValueError, TypeError, RecursionError) as error:
        raise report.OldReport() from error
    body = reports[0]
    session = body.get('session_id')
    if not (all(type(item['schema_version']) is int for item in reports)
            and isinstance(session, str) and re.fullmatch('[0-9a-f]{16}', session)
            and isinstance(body.get('recording'), str) and body['recording']):
        raise report.OldReport()
    if stamps:
        check_stamps(folder, {**dict(zip(report.REPORTS, reports)), **extras})
    return reports


def regenerable(folder):
    """A missing, edited or unstamped member makes the whole report uncertain."""
    try:
        session = report_set(folder, stamps=False)[0]['session_id']
        return (all(replay._physical_entry(folder / name, stat.S_ISREG) for name in PAGES)
                and all(report.verifies(folder / name, session) for name in DATA | PAGES))
    except (OSError, report.OldReport):
        return False


def scratch_folder(folder):
    # Also keep catalogs away from legacy or interrupted runs with no manifest.
    name = folder.name.lower()
    if name.startswith(('.scratch-', 'replay-', 'intake-', 'capabilities-')):
        return True
    if not name.startswith('walkthrough-'):
        return False
    # A source checkout can also be named walkthrough-main.
    try:
        return any(p.name.lower().startswith(('replay-', 'intake-')) or p.name.lower() == 'pages'
                   for p in folder.iterdir())
    except FileNotFoundError:
        return False


def start_scratch(folder):
    with (folder / MARKER).open('xb') as stream:
        stream.write(STAMP)


def scratch_files(root):
    """Never follow a path supplied by a manifest. Reject even one link or special file."""
    pending = [root]
    members = {}
    while pending:
        folder = pending.pop()
        for path in folder.iterdir():
            if replay._physical_entry(path, stat.S_ISDIR):
                pending.append(path)
                continue
            info = replay._physical_entry(path, stat.S_ISREG)
            if not info or info.st_nlink != 1:
                raise ValueError('Unsafe scratch entry.')
            members[path.relative_to(root).as_posix()] = info.st_size
    return members


def manifest_bytes(root, members, digest=extract.sha256):
    # Reproduce the exact canonical bytes to reject malformed, duplicate or unknown fields.
    files = {name: dict(size=size, sha256=digest(root / name)) for name, size in members.items()}
    return json.dumps(dict(format='walkthrough.scratch', version=1, files=files), sort_keys=True).encode()


def finish_scratch(root, inputs, result):
    """Seal only the outputs of this run. Never adopt an unexpected file into the manifest."""
    replay_dir = result.trace.parent
    expected = {root / MARKER, *(replay_dir / name for name in REPLAY_FILES),
                *(root / 'pages' / name for name in DATA | PAGES),
                *model_scale.places(inputs.model_scale or {}, replay_dir / 'no-steamvr')}
    if inputs.recording.parent.parent == root and inputs.recording.parent.name.startswith('intake-'):
        expected.update(path for path in (inputs.recording, inputs.room, inputs.driver_log, inputs.previous_log,
                                          inputs.openhouse_log, inputs.openhouse_previous_log, inputs.info)
                        if path is not None)
    try:
        members = scratch_files(root)
        if {root / name for name in members} != expected or (root / MARKER).read_bytes() != STAMP:
            return False
        payload = manifest_bytes(root, members)
        with (root / MANIFEST).open('xb') as stream:
            stream.write(payload)
        return True
    except (OSError, ValueError):
        return False


def verified_replay(root, digests):
    """Return the one verified replay directory, or None for the entire uncertain tree."""
    try:
        if not all(digests.get(root / name) for name in SCRATCH_MARKERS):
            return None
        members = scratch_files(root)
        if MANIFEST not in members or MARKER not in members or (root / MARKER).read_bytes() != STAMP:
            return None
        del members[MANIFEST]
        directories = {name.split('/')[0] for name in members if name.startswith('replay-')}
        if len(directories) != 1:
            return None
        directory, = directories
        if not all(f'{directory}/{name}' in members for name in REPLAY_FILES):
            return None
        if not all(f'pages/{name}' in members for name in DATA | PAGES):
            return None
        # Use only hashes collected in the selected scan. A partial scan cannot prove ownership.
        if not all(root / name in digests for name in members):
            return None
        if (root / MANIFEST).read_bytes() == manifest_bytes(root, members, digests.get):
            return root / directory
    except (OSError, ValueError):
        pass
    return None


def identity(path):
    try:
        info = path.stat()
    except OSError:  # gone since it was listed
        return path
    return (info.st_dev, info.st_ino) if info.st_ino else path


def listing(roots):
    """Every file with its size and write time. Reads no file, so a kept inventory is checked quickly."""
    rows = []
    for path, size in files(roots):
        try:
            rows.append((path, size, path.stat().st_mtime_ns))
        except OSError:
            rows.append((path, size, None))
    return rows


def inventory(roots, cancel=None):
    """Hash every file below the roots. A cancel callback stops the pass between and inside files."""
    rows = []
    candidates = defaultdict(dict)
    scratch = set()
    digests = {}
    for path, size in files(roots):
        replay.check_cancel(cancel)
        name = path.name.lower()
        if name in SCRATCH_MARKERS:
            scratch.add(path.parent)
        elif (path.parent.parent.name.lower().startswith('walkthrough-') and
              (path.parent.name.startswith(('replay-', 'intake-')) or path.parent.name == 'pages')):
            scratch.add(path.parent.parent)  # Includes legacy runs without a marker.
        recording = None
        kind = 'unknown / keep'
        try:
            digest = extract.sha256(path, cancel) if cancel is not None else extract.sha256(path)
        except OSError:
            # An unreadable file cannot prove a match or complete a report set.
            rows.append((path, kind, size, None, None))
            continue
        digests[path] = digest
        if replay._capture_stem(name):
            kind = 'original recording'
        elif path.suffix.lower() == '.zip':
            recording = member_hash(path, cancel)
            if recording:
                kind = 'original report zip'
        elif path.name in DATA or path.name in PAGES:
            candidates[path.parent][path.name] = len(rows)
        elif name in ('sessions.json', 'roommap.json', 'info.txt') or name.endswith('.driver.jsonl.gz'):
            kind = 'companion / keep'
        rows.append((path, kind, size, digest, digest if replay._capture_stem(name) else recording))
    for folder, members in candidates.items():
        if members.keys() == DATA | PAGES and regenerable(folder):
            for index in members.values():
                path, _, size, digest, _ = rows[index]
                rows[index] = (path, 'report / regenerable', size, digest, None)
    if scratch:
        verified = {root: verified_replay(root, digests) for root in scratch}
        for index, (path, kind, size, digest, capture) in enumerate(rows):
            # An edited or incomplete run also protects staged pages and embedded originals.
            if any(parent in scratch and verified[parent] is None for parent in path.parents):
                rows[index] = (path, 'unknown / keep', size, digest, capture)
            elif path.name in SCRATCH and verified.get(path.parent.parent) == path.parent:
                rows[index] = (path, 'scratch / regenerable', size, digest, None)
    return rows


def display(roots):
    print('DRY-RUN only. Never deletes or changes files. Links are skipped.')
    rows = inventory(roots)
    counts, recordings = defaultdict(set), defaultdict(set)
    for path, _, _, digest, capture in rows:
        if digest is None:
            continue
        file_id = identity(path)
        counts[digest].add(file_id)
        if capture:
            recordings[capture].add(file_id)
    print('Bytes         Kind                    File SHA256   Duplicates (file / capture)  Path')
    for path, kind, size, digest, capture in rows:
        if digest is None:
            print(f'{size:12}  {kind:22}  unreadable       - / -                     {path}')
            continue
        copies = len(counts[digest]) - 1
        matches = f'{len(recordings[capture]) - 1} ({capture[:12]})' if capture else '-'
        print(f'{size:12}  {kind:22}  {digest[:12]}  {copies:4} / {matches:20}  {path}')
    unique = sum({row[3]: row[2] for row in rows if row[3] is not None}.values())
    print(f'{sum(row[2] for row in rows)} listed bytes, {unique} unique file bytes among readable files. '
          'Equal captures can have different maps and logs. Keep originals and companions.')
