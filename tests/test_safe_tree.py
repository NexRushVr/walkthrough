"""The temporary-folder remover never follows a link, also when one is swapped in mid-walk.

Every link these tests make points inside the test's own tmp_path, and the links fixture removes each one as a
link (os.rmdir or os.unlink after an lstat check) before pytest's own cleanup can see it.
"""

import hashlib
import os
from pathlib import Path
import stat

import pytest

from fixtures.make_synthetic import replay_inputs
from walkthrough import safe_tree

windows = pytest.mark.skipif(os.name != 'nt', reason='Windows junctions and folder handles')


def _is_link(path):
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0)
                                              & stat.FILE_ATTRIBUTE_REPARSE_POINT)


@pytest.fixture
def links(tmp_path):
    """Make links that point inside tmp_path only, and always remove them as links at teardown."""
    made = []

    def make(target, path, kind='junction'):
        target, path = Path(target), Path(path)
        assert target.resolve().is_relative_to(tmp_path.resolve()), 'links point inside the test folder only'
        assert path.absolute().is_relative_to(tmp_path), 'links live inside the test folder only'
        made.append(path)
        if kind == 'junction':
            import _winapi
            _winapi.CreateJunction(str(target), str(path))
        else:
            try:
                path.symlink_to(target, target_is_directory=target.is_dir())
            except OSError as error:
                made.remove(path)
                pytest.skip(f'symbolic links need a privilege here: {error}')
        return path

    yield make
    for path in reversed(made):
        if _is_link(path):
            if os.lstat(path).st_file_attributes & stat.FILE_ATTRIBUTE_DIRECTORY if os.name == 'nt' else False:
                os.rmdir(path)
            else:
                os.unlink(path)
    assert not any(_is_link(path) for path in made)


def canary(folder):
    """An outside folder with files of known hashes, and a way to check them byte for byte."""
    folder.mkdir()
    (folder / 'nested').mkdir()
    for name, data in (('keep.txt', b'canary 00000000'), ('nested/deep.bin', bytes(range(256)) * 8)):
        (folder / name).write_bytes(data)

    def snapshot():
        return {str(p.relative_to(folder)): hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else 'dir'
                for p in sorted(folder.rglob('*'))}

    before = snapshot()
    return lambda: snapshot() == before


def fill(root):
    (root / 'a-files').mkdir()
    for i in range(5):
        (root / 'a-files' / f'{i}.txt').write_text('scratch')
    (root / 'victim').mkdir()
    (root / 'victim' / 'trace.jsonl').write_text('{}')
    (root / 'top.bin').write_bytes(b'1')


@windows
def test_junction_as_root_is_removed_as_link(tmp_path, links):
    intact = canary(tmp_path / 'outside')
    root = links(tmp_path / 'outside', tmp_path / 'scratch')
    outcome = safe_tree.remove_tree(root)
    assert outcome.links == 1 and not outcome.left and not _is_link(root) and not root.exists()
    assert intact()
    assert outcome.messages() == [safe_tree.LINK_REMOVED]


@windows
def test_junction_as_child_is_removed_as_link(tmp_path, links):
    intact = canary(tmp_path / 'outside')
    temporary = safe_tree.TemporaryFolder(dir=tmp_path, report=(said := []).append)
    root = Path(temporary.name)
    fill(root)
    links(tmp_path / 'outside', root / 'victim' / 'junction')
    temporary.cleanup()
    assert not root.exists() and intact()
    assert temporary.outcome.links == 1 and not temporary.outcome.left
    assert said == [safe_tree.LINK_REMOVED]


@windows
@pytest.mark.parametrize('when', ['root', 'nested'])
def test_junction_swapped_after_listing_is_never_entered(tmp_path, links, monkeypatch, when):
    """The worst moment: the folder was listed as a real folder, then swapped for a junction before it is opened."""
    intact = canary(tmp_path / 'outside')
    temporary = safe_tree.TemporaryFolder(prefix='walkthrough-', dir=tmp_path, anonymize=False,
                                          report=(said := []).append)
    root = Path(temporary.name)
    fill(root)
    parent = root if when == 'root' else root / 'a-files'
    if when == 'nested':
        (parent / 'victim').mkdir()
        (parent / 'victim' / 'x.txt').write_text('scratch')
    victim = parent / 'victim'
    swaps = []
    open_at = safe_tree._open_at

    def swap_then_open(handle, name, *args, **kwargs):
        if name == 'victim' and len(args) == 2 and not swaps:  # an open for removal, not a create
            victim.rename(victim.with_name('victim-moved'))  # possible: the listed child is not held yet
            links(tmp_path / 'outside', victim)
            swaps.append(name)
        return open_at(handle, name, *args, **kwargs)

    monkeypatch.setattr(safe_tree, '_open_at', swap_then_open)
    temporary.cleanup()
    assert swaps == ['victim'], 'the swap must really land for this test to mean anything'
    assert intact()
    assert temporary.outcome.links == 1 and not temporary.outcome.left
    assert not root.exists()  # the renamed real folder is found again on a second pass and removed
    assert said == [safe_tree.LINK_REMOVED]


@windows
@pytest.mark.parametrize('by_id', [True, False])
def test_root_swapped_after_its_hold_is_released(tmp_path, links, monkeypatch, by_id):
    """The one instant the root is not held: after it was emptied under the hold, before it is removed.

    The root is reopened by its file id, so the moved folder is still removed and the link at its old name is
    never entered. Where id opens fail, the by-name fallback removes the link as a link and says so."""
    intact = canary(tmp_path / 'outside')
    temporary = safe_tree.TemporaryFolder(dir=tmp_path, report=(said := []).append)
    root = Path(temporary.name)
    fill(root)
    open_id = safe_tree._open_id
    swaps = []

    def swap_then_open(*args):
        root.rename(root.with_name('moved'))  # possible now: the hold was just released
        links(tmp_path / 'outside', root)
        swaps.append(root)
        if not by_id:
            raise OSError(87, 'no id opens here')
        return open_id(*args)

    monkeypatch.setattr(safe_tree, '_open_id', swap_then_open)
    temporary.cleanup()
    assert swaps and intact()
    assert not _is_link(root) and not root.exists()  # the link at its old name was removed as a link
    if by_id:
        assert not (tmp_path / 'moved').exists()  # found by its id and removed where it was moved to
        assert said == [safe_tree.LINK_REMOVED]
    else:
        assert not _is_link(root) and not list((tmp_path / 'moved').iterdir())  # emptied while still held
        assert said == [safe_tree.LINK_REMOVED, safe_tree.REPLACED]


@windows
def test_symlinked_file_is_removed_as_link(tmp_path, links):
    intact = canary(tmp_path / 'outside')
    temporary = safe_tree.TemporaryFolder(dir=tmp_path, report=(said := []).append)
    root = Path(temporary.name)
    links(tmp_path / 'outside' / 'keep.txt', root / 'file-link', kind='symlink')
    links(tmp_path / 'outside', root / 'folder-link', kind='symlink')
    temporary.cleanup()
    assert not root.exists() and intact()
    assert temporary.outcome.links == 2 and said == [safe_tree.LINK_REMOVED]


def test_read_only_file_and_long_paths(tmp_path):
    temporary = safe_tree.TemporaryFolder(dir=tmp_path, report=(said := []).append)
    root = Path(temporary.name)
    (root / 'ro.txt').write_text('scratch')
    os.chmod(root / 'ro.txt', stat.S_IREAD)
    deep = root
    while len(str(deep)) < 400:
        deep = deep / ('d' * 40)
    long = '\\\\?\\' + str(deep) if os.name == 'nt' else str(deep)
    os.makedirs(long)
    with open(os.path.join(long, 'f.txt'), 'w') as stream:
        stream.write('scratch')
    temporary.cleanup()
    assert not root.exists() and not said and not temporary.outcome.left


@windows
def test_file_held_open_is_left_and_reported(tmp_path):
    temporary = safe_tree.TemporaryFolder(dir=tmp_path, report=(said := []).append)
    root = Path(temporary.name)
    (root / 'free.txt').write_text('scratch')
    with open(root / 'busy.txt', 'w') as busy:  # Python opens without delete sharing
        temporary.cleanup()
    assert sorted(p.name for p in root.iterdir()) == ['busy.txt']
    assert temporary.outcome.left == 2  # the file and the folder that still holds it
    assert said == [safe_tree.left_message(2)] and str(tmp_path) not in said[0]
    assert not safe_tree.remove_tree(root).left and not root.exists()


@windows
def test_message_names_the_folder_only_when_identifiers_may_be_shown(tmp_path):
    for anonymize in (True, False):
        temporary = safe_tree.TemporaryFolder(dir=tmp_path, anonymize=anonymize, report=(said := []).append)
        with open(Path(temporary.name) / 'busy.txt', 'w'):
            temporary.cleanup()
        assert (temporary.name in said[0]) is not anonymize
        assert not safe_tree.remove_tree(temporary.name).left


@windows
def test_replaced_root_is_left_untouched(tmp_path):
    other = tmp_path / 'other'
    other.mkdir()
    (other / 'keep.txt').write_text('keep')
    temporary = safe_tree.TemporaryFolder(dir=tmp_path)
    outcome = safe_tree.remove_tree(other, identity=temporary.identity)
    assert outcome.replaced and (other / 'keep.txt').read_text() == 'keep'
    assert outcome.messages() == [safe_tree.REPLACED]
    temporary.cleanup()


@windows
def test_held_folders_cannot_be_swapped_while_in_use(tmp_path):
    with safe_tree.TemporaryFolder(prefix='walkthrough-', dir=tmp_path) as name:
        root = Path(name)
        work = Path(safe_tree.mkdtemp(prefix='replay-', dir=root))
        pages = safe_tree.make_dir(root / 'pages')
        nested = safe_tree.make_dir(work / 'temp')
        for folder in (root, work, pages, nested):
            with pytest.raises(PermissionError):
                folder.rename(folder.with_name(folder.name + '-moved'))
        (pages / 'index.html').write_text('page')
    assert not root.exists()
    assert not safe_tree._HELD


@windows
def test_make_dir_refuses_a_link_inside_a_held_folder(tmp_path, links):
    (tmp_path / 'outside').mkdir()
    with safe_tree.TemporaryFolder(dir=tmp_path, report=(said := []).append) as name:
        links(tmp_path / 'outside', Path(name) / 'pages')
        with pytest.raises(OSError, match='moved or became a link'):
            safe_tree.make_dir(Path(name) / 'pages')
    assert said == [safe_tree.LINK_REMOVED] and not list((tmp_path / 'outside').iterdir())


def _dacl(path):
    """The folder's DACL in SDDL, read through the Windows API (locale independent)."""
    import ctypes
    from ctypes import wintypes
    advapi = ctypes.WinDLL('advapi32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32')
    advapi.GetNamedSecurityInfoW.argtypes = (wintypes.LPCWSTR, ctypes.c_int, wintypes.DWORD,
                                             *(ctypes.POINTER(ctypes.c_void_p),) * 5)
    advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = (
        ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, ctypes.POINTER(wintypes.LPWSTR), ctypes.c_void_p)
    kernel.LocalFree.argtypes = (ctypes.c_void_p,)
    dacl, descriptor, text = ctypes.c_void_p(), ctypes.c_void_p(), wintypes.LPWSTR()
    assert advapi.GetNamedSecurityInfoW(str(path), 1, 4, None, None, ctypes.byref(dacl), None,
                                        ctypes.byref(descriptor)) == 0
    try:
        assert advapi.ConvertSecurityDescriptorToStringSecurityDescriptorW(descriptor, 1, 4, ctypes.byref(text), None)
        value = text.value
        kernel.LocalFree(ctypes.cast(text, ctypes.c_void_p))
    finally:
        kernel.LocalFree(descriptor)
    return value


@windows
def test_folders_are_private_to_the_owner(tmp_path):
    """Like tempfile.mkdtemp's 0o700 on current Python: a protected owner-only DACL on the root, passed on to
    every folder and file inside it, whatever the parent folder grants other accounts."""
    import re
    with safe_tree.TemporaryFolder(prefix='walkthrough-', dir=tmp_path) as name:
        root = Path(name)
        work = Path(safe_tree.mkdtemp(prefix='replay-', dir=root))
        pages = safe_tree.make_dir(root / 'pages')
        (work / 'nested').mkdir()
        (work / 'trace.jsonl').write_text('{}')
        top = _dacl(root)
        assert top.startswith('D:P') and top == 'D:' + safe_tree.PRIVATE[2:]
        for path in (work, pages, work / 'nested', work / 'trace.jsonl'):
            aces = re.findall(r'\(([^)]*)\)', _dacl(path))
            assert aces and {ace.split(';')[-1] for ace in aces} <= {'SY', 'BA', 'OW'}, (path.name, aces)


@windows
def test_root_in_use_is_left_and_named(tmp_path):
    """A program working inside the folder keeps it open: it is emptied, left, and named when allowed."""
    temporary = safe_tree.TemporaryFolder(dir=tmp_path, anonymize=False, report=(said := []).append)
    root = Path(temporary.name)
    fill(root)
    here = os.getcwd()
    os.chdir(root)
    try:
        temporary.cleanup()
    finally:
        os.chdir(here)
    assert root.is_dir() and not list(root.iterdir())
    assert not temporary.outcome.replaced and temporary.outcome.left == 1
    assert said == [safe_tree.left_message(1, temporary.name)]
    assert not safe_tree.remove_tree(root).left and not root.exists()


@windows
def test_legacy_delete_without_posix_semantics(tmp_path, monkeypatch):
    """File systems without POSIX deletes (FAT, some network shares): the classic delete, read-only included."""
    calls = []
    real = safe_tree._k32.SetFileInformationByHandle

    def record(handle, kind, buffer, size):
        calls.append(kind)
        return real(handle, kind, buffer, size)

    monkeypatch.setattr(safe_tree, '_DISPOSITION_EX', 0x7FFF)  # a class Windows rejects, as FAT does
    monkeypatch.setattr(safe_tree._k32, 'SetFileInformationByHandle', record)
    temporary = safe_tree.TemporaryFolder(dir=tmp_path, report=(said := []).append)
    root = Path(temporary.name)
    fill(root)
    (root / 'a-files' / 'ro.txt').write_text('scratch')
    os.chmod(root / 'a-files' / 'ro.txt', stat.S_IREAD)
    temporary.cleanup()
    assert not root.exists() and not said and not temporary.outcome.left
    assert {0x7FFF, safe_tree._DISPOSITION, safe_tree._BASIC} <= set(calls)


def test_forgotten_folder_is_released_and_removed_when_collected(tmp_path):
    import gc
    temporary = safe_tree.TemporaryFolder(dir=tmp_path, report=(said := []).append)
    name = temporary.name
    safe_tree.make_dir(Path(name) / 'pages')
    (Path(name) / 'pages' / 'index.html').write_text('page')
    del temporary
    gc.collect()
    assert not Path(name).exists() and not said
    assert not [key for key in safe_tree._HELD if key.startswith(safe_tree._key(name))]


@windows
@pytest.mark.parametrize('fails', [False, True])
def test_app_shows_cleanup_notes_in_its_status_line(tmp_path, fails):
    """The installed app has no console. Notes from a job's temporary folders replace its status, all of them,
    but never the job's own error."""
    from time import monotonic, sleep
    from walkthrough import replay
    from walkthrough.app.main import App

    app = App(tmp_path / 'reports', tmp_path)
    previous = safe_tree.set_reporter(app.cleanup_note)

    def task(progress, cancelled):
        safe_tree.TemporaryFolder(dir=tmp_path).cleanup()  # a clean one says nothing
        for _ in range(2):
            temporary = safe_tree.TemporaryFolder(dir=tmp_path)
            with open(Path(temporary.name) / 'busy.txt', 'w'):
                temporary.cleanup()
            assert not safe_tree.remove_tree(temporary.name).left
        if fails:
            raise replay.InputError('Select a closed recording.')
        return 'trimmed', 'Clip ready'

    try:
        app._start(task, keep_result=True)
        deadline = monotonic() + 30
        while app.busy and monotonic() < deadline:
            app.poll()
            sleep(.01)
    finally:
        safe_tree.set_reporter(previous)
    assert not app.busy and app.error and app.note is None
    if fails:
        assert 'Select a closed recording' in app.status
    else:
        assert app.status == f'{safe_tree.left_message(2)} {safe_tree.left_message(2)}'
    assert safe_tree.set_reporter(None) is safe_tree._stderr  # restored; None also means standard error


def test_kept_folder_stays(tmp_path):
    with safe_tree.TemporaryFolder(dir=tmp_path, delete=False) as name:
        (Path(name) / 'kept.txt').write_text('kept')
    assert (Path(name) / 'kept.txt').read_text() == 'kept'
    assert not safe_tree.remove_tree(name).left


@pytest.fixture
def run_cli(tmp_path, monkeypatch):
    from walkthrough import cli, replay

    temp = tmp_path / 'temp'
    temp.mkdir()
    for name in ('TEMP', 'TMP', 'TMPDIR'):
        monkeypatch.setenv(name, str(temp))
    monkeypatch.setattr(cli, 'gettempdir', lambda: str(temp))
    monkeypatch.setattr(replay, '_vrserver_running', lambda: False)
    monkeypatch.setenv('APPDATA', str(tmp_path / 'unused-roaming'))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'unused-local'))
    recording, fake = replay_inputs(tmp_path / 'source')
    return lambda *extra: cli.main(['run', str(recording), '--lhtool', str(fake), *extra])


@windows
@pytest.mark.parametrize('anonymize', [False, True])
def test_cli_run_scratch_dir_end_to_end(run_cli, tmp_path, links, monkeypatch, capsys, anonymize):
    """walkthrough run --scratch-dir: work folders are held during the run, and a junction swapped in during
    cleanup is removed as a link while the outside folder stays byte-identical."""
    from walkthrough import cli

    intact = canary(tmp_path / 'outside')
    scratch_dir = tmp_path / 'scratch'
    render = cli._render_reports
    refused = []

    def render_and_try_swaps(cache, staged, *args, **kwargs):
        root = staged.parent
        work = [staged, *root.glob('replay-*'), *root.glob('intake-*'), *root.glob('replay-*/temp')]
        assert any(p.name.startswith('replay-') for p in work)
        for folder in [root, *work]:
            with pytest.raises(PermissionError):
                folder.rename(folder.with_name(folder.name + '-moved'))
            refused.append(folder.name)
        return render(cache, staged, *args, **kwargs)

    swaps = []
    open_at = safe_tree._open_at

    def swap_then_open(handle, name, *args, **kwargs):
        if name.startswith('replay-') and len(args) == 2 and not swaps:
            victim = next(scratch_dir.glob(f'walkthrough-*/{name}'))
            victim.rename(victim.with_name(name + '-moved'))
            links(tmp_path / 'outside', victim)
            swaps.append(name)
        return open_at(handle, name, *args, **kwargs)

    monkeypatch.setattr(cli, '_render_reports', render_and_try_swaps)
    monkeypatch.setattr(safe_tree, '_open_at', swap_then_open)
    out = tmp_path / 'report'
    assert run_cli('--out', str(out), '--scratch-dir', str(scratch_dir), *(['--anonymize'] if anonymize else [])) == 0
    assert (out / 'index.html').is_file() and refused and swaps
    assert intact()
    assert not list(scratch_dir.iterdir())
    err = capsys.readouterr().err
    assert safe_tree.LINK_REMOVED in err
    if anonymize:
        assert str(tmp_path) not in err and str(scratch_dir) not in err


@windows
def test_demo_scratch_dir_cleanup_never_follows_a_swapped_junction(tmp_path, links, monkeypatch):
    from walkthrough import demo

    intact = canary(tmp_path / 'outside')
    scratch_dir = tmp_path / 'scratch'
    swaps = []
    open_at = safe_tree._open_at

    def swap_then_open(handle, name, *args, **kwargs):
        if name == 'pages' and len(args) == 2 and not swaps:
            victim = next(scratch_dir.glob('walkthrough-demo-*/pages'))
            victim.rename(victim.with_name('pages-moved'))
            links(tmp_path / 'outside', victim)
            swaps.append(name)
        return open_at(handle, name, *args, **kwargs)

    monkeypatch.setattr(safe_tree, '_open_at', swap_then_open)
    demo.run(tmp_path / 'report', scratch_dir=scratch_dir)
    assert swaps and intact() and not list(scratch_dir.iterdir())
    assert (tmp_path / 'report' / 'index.html').is_file()


def test_no_temporary_directory_or_rmtree_left_in_the_package():
    package = Path(safe_tree.__file__).parent
    for path in package.rglob('*.py'):
        text = path.read_text(encoding='utf-8')
        if path.name != 'safe_tree.py':
            assert 'TemporaryDirectory' not in text and 'rmtree' not in text, path.name
