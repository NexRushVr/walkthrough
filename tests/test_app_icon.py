"""The app icon, the taskbar identity and the Start menu shortcut. Shortcuts are only written to folders in tmp."""

import os
from pathlib import Path
import struct
import sys
from types import SimpleNamespace

import pytest

from walkthrough.app import main as desktop, shell

SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)
windows_only = pytest.mark.skipif(os.name != 'nt', reason='Windows only')


def ico_sizes(path):
    """Frame sizes from the .ico directory itself, without an image library."""
    data = path.read_bytes()
    reserved, kind, count = struct.unpack_from('<HHH', data)
    assert (reserved, kind) == (0, 1)
    sizes = []
    for index in range(count):
        width, height = struct.unpack_from('<BB', data, 6 + 16 * index)
        sizes.append((width or 256, height or 256))
    return sizes


def test_ico_has_every_size():
    assert sorted(ico_sizes(shell.ICON)) == [(size, size) for size in SIZES]


def test_generator_rebuilds_the_shipped_icon(tmp_path):
    pytest.importorskip('PIL')
    from PIL import Image, ImageChops
    from walkthrough.app import make_icon

    rebuilt = make_icon.write_ico(tmp_path / 'rebuilt.ico')
    assert sorted(ico_sizes(rebuilt)) == [(size, size) for size in SIZES]
    shipped, fresh = shell.icon_images(shell.ICON), shell.icon_images(rebuilt)
    for old, new in zip(shipped, fresh, strict=True):
        assert old.size == new.size
        worst = max(high for _, high in ImageChops.difference(old, new).getextrema())
        assert worst <= 2, old.size


def test_generator_cli_writes_only_where_asked(tmp_path):
    pytest.importorskip('PIL')
    from walkthrough.app import make_icon

    before = shell.ICON.read_bytes()
    assert make_icon.main([str(tmp_path / 'out.ico')]) == 0
    assert sorted(ico_sizes(tmp_path / 'out.ico')) == [(size, size) for size in SIZES]
    assert make_icon.main(['a.ico', 'b.ico']) == 2
    assert shell.ICON.read_bytes() == before


def test_sidebar_fan_is_clipped_to_the_tile():
    from walkthrough.app import make_icon

    x0, y0, x1, y1, _ = make_icon.TILE
    fan = make_icon.beam_on_tile()
    assert len(fan) == 5 and all(x0 <= x <= x1 and y0 <= y <= y1 for x, y in fan)
    assert make_icon.BEAM[0] in fan


def test_window_gets_every_icon_size():
    pytest.importorskip('PIL')
    calls = []
    glfw = SimpleNamespace(set_window_icon=lambda window, count, images: calls.append((window, count, images)))
    desktop._window_icon(glfw, 'window')
    [(window, count, images)] = calls
    assert window == 'window' and count == len(images) == len(SIZES)
    assert [image.size for image in images] == [(size, size) for size in SIZES]
    assert {image.mode for image in images} == {'RGBA'}


class Shell32:
    def __init__(self, result=0, error=None):
        self.calls, self.result, self.error = [], result, error

    def SetCurrentProcessExplicitAppUserModelID(self, name):
        self.calls.append(name)
        if self.error:
            raise self.error
        return self.result


def test_app_id_is_set_on_windows(monkeypatch):
    fake = Shell32()
    monkeypatch.setattr(shell, '_shell32', lambda: fake)
    monkeypatch.setattr(sys, 'platform', 'win32')
    assert shell.set_app_id() is True
    assert fake.calls == ['Walkthrough.App'] == [shell.APP_ID]


@pytest.mark.parametrize('fake', [Shell32(result=-2147024891), Shell32(error=OSError('refused')),
                                  Shell32(error=AttributeError('no shell32'))])
def test_app_id_failure_is_ignored(monkeypatch, fake):
    monkeypatch.setattr(shell, '_shell32', lambda: fake)
    monkeypatch.setattr(sys, 'platform', 'win32')
    assert shell.set_app_id() is False
    assert fake.calls == [shell.APP_ID]


def test_app_id_only_on_windows(monkeypatch):
    fake = Shell32()
    monkeypatch.setattr(shell, '_shell32', lambda: fake)
    monkeypatch.setattr(sys, 'platform', 'linux')
    assert shell.set_app_id() is False and not fake.calls


def test_app_id_comes_before_the_window(monkeypatch):
    pytest.importorskip('imgui_bundle.python_backends.glfw_backend')
    pytest.importorskip('OpenGL.GL')
    order = []

    def init():
        order.append('init')
        return False

    fake = SimpleNamespace(init=init, create_window=lambda *args: order.append('window'))
    monkeypatch.setitem(sys.modules, 'glfw', fake)
    monkeypatch.setattr(shell, 'set_app_id', lambda: order.append('app id'))
    with pytest.raises(RuntimeError):
        desktop._run_window(SimpleNamespace())
    assert order == ['app id', 'init']


# Shortcuts: a fake writer stands in for the shell link object unless a test says otherwise.

TARGET = (Path('C:/fake/pythonw.exe'), '-m walkthrough.app', Path('C:/fake'), Path('C:/fake/walkthrough.ico'))


@pytest.fixture
def programs(tmp_path, monkeypatch):
    monkeypatch.setattr(shell, 'available', lambda: True)
    folder = tmp_path / 'Programs'
    folder.mkdir()
    return folder


def fake_writer(written):
    def write(path, *target):
        written.append((path, target))
        path.write_bytes(b'L\0\0\0fake link')
    return write


def test_shortcut_is_written_through_a_staged_name(programs):
    written = []
    destination = shell.create_shortcut(programs, target=TARGET, write=fake_writer(written))
    assert destination == programs / 'Walkthrough.lnk'
    [(staged, target)] = written
    assert staged.parent == programs and staged != destination and target == TARGET
    assert sorted(path.name for path in programs.iterdir()) == ['Walkthrough.lnk']


def test_shortcut_refuses_an_existing_foreign_file(programs):
    foreign = programs / 'Walkthrough.lnk'
    foreign.write_bytes(b'someone else')
    written = []
    with pytest.raises(shell.Refused) as refused:
        shell.create_shortcut(programs, target=TARGET, write=fake_writer(written))
    assert str(refused.value) == shell.EXISTS
    assert not written and foreign.read_bytes() == b'someone else'
    assert sorted(path.name for path in programs.iterdir()) == ['Walkthrough.lnk']


def test_shortcut_never_replaces_its_own_earlier_file(programs):
    shell.create_shortcut(programs, target=TARGET, write=fake_writer([]))
    with pytest.raises(shell.Refused, match='already in the Start menu'):
        shell.create_shortcut(programs, target=TARGET, write=fake_writer([]))


def _link(link, target, directory):
    if directory and os.name == 'nt':
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
        return
    try:
        link.symlink_to(target, target_is_directory=directory)
    except OSError:
        pytest.skip('symlinks need extra rights on this system')


def test_shortcut_refuses_a_linked_folder(programs, tmp_path):
    real = tmp_path / 'elsewhere'
    real.mkdir()
    linked = tmp_path / 'linked'
    _link(linked, real, True)
    written = []
    for folder in (linked, linked / 'Programs'):
        with pytest.raises(shell.Refused) as refused:
            shell.create_shortcut(folder, target=TARGET, write=fake_writer(written))
        assert str(refused.value) == shell.LINKED
    assert not written and not any(real.iterdir())


@pytest.mark.parametrize('directory', [False, True])
def test_shortcut_refuses_a_link_in_its_place(programs, tmp_path, directory):
    target = tmp_path / ('folder' if directory else 'file.lnk')
    target.mkdir() if directory else target.write_bytes(b'kept')
    _link(programs / 'Walkthrough.lnk', target, directory)
    written = []
    with pytest.raises(shell.Refused, match='already in the Start menu'):
        shell.create_shortcut(programs, target=TARGET, write=fake_writer(written))
    assert not written
    assert not any(target.iterdir()) if directory else target.read_bytes() == b'kept'


def test_shortcut_refuses_missing_or_relative_folders(programs, tmp_path):
    for folder in (None, Path('Programs'), tmp_path / 'missing'):
        with pytest.raises(shell.Refused) as refused:
            shell.create_shortcut(folder, target=TARGET, write=fake_writer([]))
        assert str(refused.value) == shell.NO_FOLDER


def test_shortcut_only_on_windows(tmp_path, monkeypatch):
    monkeypatch.setattr(shell, 'available', lambda: False)
    with pytest.raises(shell.Refused) as refused:
        shell.create_shortcut(tmp_path, target=TARGET, write=fake_writer([]))
    assert str(refused.value) == shell.NOT_WINDOWS and not any(tmp_path.iterdir())


def test_failed_write_leaves_nothing_behind(programs):
    def write(path, *target):
        path.write_bytes(b'half')
        raise OSError('disk full')

    with pytest.raises(OSError):
        shell.create_shortcut(programs, target=TARGET, write=write)
    assert not any(programs.iterdir())


def test_failed_shortcut_write_never_removes_a_file_put_in_its_place(programs):
    def write(path, *target):
        path.unlink()
        path.write_bytes(b'someone else')  # another file under the staged name, not the one this call made
        raise OSError('disk full')

    with pytest.raises(OSError):
        shell.create_shortcut(programs, target=TARGET, write=write)
    assert [path.read_bytes() for path in programs.iterdir()] == [b'someone else']


def test_failed_icon_write_never_removes_a_file_put_in_its_place(tmp_path, monkeypatch):
    pytest.importorskip('PIL')
    from walkthrough.app import make_icon

    out, other = tmp_path / 'out.ico', tmp_path / 'other.ico'

    class Swapped:
        """The new file, replaced by another one as soon as it is closed."""

        def __init__(self, stream):
            self.stream = stream

        def fileno(self):
            return self.stream.fileno()

        def __enter__(self):
            return self.stream

        def __exit__(self, *exc):
            self.stream.close()
            other.write_bytes(b'theirs')
            os.replace(other, out)

    def broken(stream):
        raise OSError('disk full')

    monkeypatch.setattr(make_icon, 'open', lambda path, mode: Swapped(open(path, mode)), raising=False)
    monkeypatch.setattr(make_icon, 'write_ico', broken)
    with pytest.raises(OSError, match='disk full'):
        make_icon.main([str(out)])
    assert out.read_bytes() == b'theirs'


def test_shortcut_never_installs_a_file_put_in_place_of_its_own(programs):
    def write(path, *target):
        path.unlink()
        path.write_bytes(b'someone else')  # the writer returns normally, but this is not the file the call made

    with pytest.raises(OSError):
        shell.create_shortcut(programs, target=TARGET, write=write)
    assert [(path.name.endswith('.new'), path.read_bytes()) for path in programs.iterdir()] == [(True, b'someone else')]


def test_failed_icon_write_removes_its_own_new_file(tmp_path, monkeypatch):
    pytest.importorskip('PIL')
    from walkthrough.app import make_icon

    def broken(stream):
        stream.write(b'half')
        raise OSError('disk full')

    monkeypatch.setattr(make_icon, 'write_ico', broken)
    with pytest.raises(OSError, match='disk full'):
        make_icon.main([str(tmp_path / 'out.ico')])
    assert not any(tmp_path.iterdir())


@windows_only
def test_shortcut_that_appears_meanwhile_is_kept(programs):
    def write(path, *target):
        path.write_bytes(b'ours')
        (programs / 'Walkthrough.lnk').write_bytes(b'theirs')

    with pytest.raises(shell.Refused, match='already in the Start menu'):
        shell.create_shortcut(programs, target=TARGET, write=write)
    assert [path.name for path in programs.iterdir()] == ['Walkthrough.lnk']
    assert (programs / 'Walkthrough.lnk').read_bytes() == b'theirs'


def test_launch_target_needs_a_windowless_python(tmp_path, monkeypatch):
    python = tmp_path / 'python.exe'
    python.write_bytes(b'')
    monkeypatch.setattr(sys, 'executable', str(python))
    monkeypatch.delattr(sys, 'frozen', raising=False)
    with pytest.raises(shell.Refused) as refused:
        shell.launch_target()
    assert str(refused.value) == shell.NO_GUI_PYTHON
    (tmp_path / 'pythonw.exe').write_bytes(b'')
    program, arguments, start_in, icon = shell.launch_target()
    assert program == tmp_path / 'pythonw.exe' and arguments == '-m walkthrough.app'
    assert (start_in / 'walkthrough' / 'app' / 'shell.py').is_file() and icon == shell.ICON.resolve()


def test_programs_folder_follows_appdata(tmp_path, monkeypatch):
    monkeypatch.setenv('APPDATA', str(tmp_path))
    assert shell.programs_folder() == tmp_path / 'Microsoft' / 'Windows' / 'Start Menu' / 'Programs'
    monkeypatch.delenv('APPDATA')
    assert shell.programs_folder() is None


@windows_only
def test_shell_link_carries_the_app_id(programs):
    target = (Path(sys.executable), '-m walkthrough.app', programs, shell.ICON.resolve())
    destination = shell.create_shortcut(programs, target=target)
    data = destination.read_bytes()
    assert data[:4] == b'L\0\0\0'
    assert shell.APP_ID.encode('utf-16-le') in data
    assert [path.name for path in programs.iterdir()] == ['Walkthrough.lnk']


def test_generator_never_overwrites_another_file(tmp_path):
    pytest.importorskip('PIL')
    from walkthrough.app import make_icon

    other = tmp_path / 'notes.ico'
    other.write_bytes(b'someone else')
    assert make_icon.main([str(other)]) == 1
    assert other.read_bytes() == b'someone else'


def test_leftover_staged_file_is_not_the_shortcut(programs):
    # A staged file left by an earlier attempt is not a Walkthrough shortcut, and a staged name cannot be
    # guessed in advance: it is new and random each time.
    leftover = programs / f'Walkthrough.lnk.{os.getpid()}.new'
    leftover.write_bytes(b'left over')
    written = []

    def write(path, *target):
        assert path.read_bytes() == b''  # created by this call, before the link is written
        fake_writer(written)(path, *target)

    destination = shell.create_shortcut(programs, target=TARGET, write=write)
    [(staged, _)] = written
    assert destination.is_file() and staged.name not in (leftover.name, destination.name)
    assert leftover.read_bytes() == b'left over'


def test_app_id_comes_before_any_startup_failure(monkeypatch):
    from walkthrough.app import jobs, safety

    order = []
    monkeypatch.setattr(shell, 'set_app_id', lambda: order.append('app id'))
    monkeypatch.setattr(jobs, 'start', lambda: order.append('job'))

    def broken(*args):
        order.append('launch')
        raise RuntimeError('startup failed')

    monkeypatch.setattr(desktop, '_launch', broken)
    monkeypatch.setattr(safety, 'record', lambda *args, **kwargs: True)
    monkeypatch.setattr(safety, '_message_box', lambda *args: order.append('message box'))
    assert desktop.main([]) == 1
    assert order == ['app id', 'job', 'launch', 'message box']
