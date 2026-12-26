"""Shared test settings."""

from contextlib import contextmanager
import os
from pathlib import Path
import site
import socket

import pytest

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
# What a real session uses on this machine: openhouse telemetry and the overlay page. No test may open either.
REAL_PORTS = (36840, 8786)
# Nobody listens here, so an overlay child without a fake driver of its own just waits.
QUIET_PORT = 1


def pytest_configure(config):
    config.addinivalue_line('markers', 'driver_search: the test builds its own SteamVR folders and reads them')
    config.addinivalue_line('markers', 'installed_programs: the test starts an installed program such as Edge, '
                                       'found through ProgramFiles and LOCALAPPDATA')


@pytest.fixture(autouse=True)
def _no_live_steamvr_driver(request, monkeypatch, tmp_path_factory):
    """Never read the SteamVR driver of the machine running the tests, here or in a child process.

    An openhouse driver there would change which lhtool a test picks and what preflight prints. The
    folders SteamVR is found through point at an empty folder, which child processes inherit, and the
    search is switched off in this process. Tests may set their own LOCALAPPDATA afterwards. Tests
    marked driver_search build fakes in tmp. Tests marked installed_programs keep ProgramFiles and
    LOCALAPPDATA, because they start a real program; the in-process switches still apply. The size corrections
    in that SteamVR would change what a replay is saved under, so they stay out in the same way.
    """
    monkeypatch.delenv('STEAMVR_PATH', raising=False)
    if request.node.get_closest_marker('driver_search'):
        yield
        return
    if not request.node.get_closest_marker('installed_programs'):
        empty = tmp_path_factory.getbasetemp() / 'no-steamvr'
        for name in ('LOCALAPPDATA', 'ProgramFiles(x86)', 'ProgramFiles'):
            monkeypatch.setenv(name, str(empty / name.replace('(', '-').replace(')', '')))
    monkeypatch.syspath_prepend(str(PACKAGE_ROOT))
    from walkthrough import model_scale, replay

    monkeypatch.setattr(replay, '_driver_files', lambda: [])
    monkeypatch.setattr(model_scale, '_runtimes', lambda: [])
    yield


@pytest.fixture(autouse=True)
def _no_live_known_folders(monkeypatch):
    """Never ask Windows where this machine keeps Documents and Downloads.

    The answer would lead tests into the real folders, past a home folder a test set up. With the lookup off,
    both are under the home folder again. tests/test_known_folders.py puts its own answers in.
    """
    monkeypatch.syspath_prepend(str(PACKAGE_ROOT))
    from walkthrough import known_folders

    monkeypatch.setattr(known_folders, '_ask_windows', lambda guid: None)


class RealServices:
    """What the autouse guard below gives a test, and what it caught."""
    ports = REAL_PORTS

    def __init__(self, scratch):
        self.scratch = scratch
        self.seen = []

    def check(self):
        seen, self.seen[:] = list(self.seen), []
        if seen:
            pytest.fail('This test tried to open a real local port (' + ', '.join(seen) + '). '
                        'Give it a fake driver or page on a free port of its own.')


@pytest.fixture(autouse=True)
def real_services(request, monkeypatch, tmp_path_factory):
    """Never reach the openhouse driver, a running overlay or openhouse's own settings on the machine running the tests.

    Child processes inherit a telemetry port nobody listens on and a free page port, so an overlay started
    without its own fake driver waits instead of dialling the real one. In this process a connect or bind
    to a real port is refused before it leaves, and the test then fails even if the code under test swallowed
    the refusal. APPDATA, where openhouse keeps its room map and settings, points at a scratch folder; Python
    keeps its own packages folder there. Tests set their own fake ports and folders afterwards. Tests marked
    installed_programs keep APPDATA, because they start a real program.
    """
    scratch = tmp_path_factory.getbasetemp() / 'no-real-services'
    guard = RealServices(scratch)
    if not request.node.get_closest_marker('installed_programs'):
        if site.ENABLE_USER_SITE and not os.environ.get('PYTHONUSERBASE'):
            monkeypatch.setenv('PYTHONUSERBASE', site.getuserbase())
        (scratch / 'APPDATA').mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv('APPDATA', str(scratch / 'APPDATA'))
    with socket.socket() as reserve:
        reserve.bind(('127.0.0.1', 0))
        monkeypatch.setenv('WALKTHROUGH_LIVE_PORT', str(reserve.getsockname()[1]))
    monkeypatch.setenv('LH_TELEMETRY_PORT', str(QUIET_PORT))

    def refuse(name):
        def call(sock, address, *args):
            if isinstance(address, tuple) and len(address) > 1 and address[1] in REAL_PORTS:
                guard.seen.append(f'{name} to port {address[1]}')
                raise AssertionError(f'A test must not {name} to the real local port {address[1]}.')
            return call.inner(sock, address, *args)

        call.inner = getattr(socket.socket, name)
        monkeypatch.setattr(socket.socket, name, call)

    for name in ('connect', 'connect_ex', 'bind'):
        refuse(name)
    yield guard
    guard.check()


@contextmanager
def _isolated(root):
    """The folders and driver search every test gets. Module and session fixtures run before the guards above."""
    from walkthrough import known_folders, replay

    with pytest.MonkeyPatch.context() as patch:
        for name in ('LOCALAPPDATA', 'APPDATA', 'ProgramFiles(x86)', 'ProgramFiles'):
            patch.setenv(name, str(root / 'env' / name.replace('(', '-').replace(')', '')))
        patch.setattr(replay, '_driver_files', lambda: [])
        patch.setattr(known_folders, '_ask_windows', lambda guid: None)
        yield


@pytest.fixture(scope='session')
def isolated():
    """For fixtures wider than one test: `with isolated(folder):` around code that would look at this machine."""
    return _isolated


@pytest.fixture(scope='session')
def _demo_pages(tmp_path_factory):
    """The demo report, made once per test process and never changed afterwards."""
    from walkthrough import demo

    root = tmp_path_factory.mktemp('demo-once')
    with _isolated(root):  # and no saved analysis is read or written
        return demo.run(root / 'report', scratch_dir=root / 'scratch', no_cache=True).out


@pytest.fixture(scope='session')
def demo_copy(_demo_pages):
    """demo_copy(out) gives a test its own copy of the demo report at out, and the result demo.run(out) returns.

    For tests that only need a finished demo report to open or to edit. The demo writes the same bytes every
    time (test_demo checks that), so the copy equals a fresh run. Tests about making the demo itself, its
    saved analysis, scratch folder or cancelling still call demo.run.
    """
    from walkthrough import cli

    def copy(out):
        out = Path(out).resolve()
        cli._publish(_demo_pages, out)  # the step demo.run ends with
        return cli.RunResult(out, out / 'index.html', None, synthetic=True)

    return copy


@pytest.fixture
def demo_run_copy(demo_copy):
    """Stands in for demo.run where the app's worker, progress, cancel and publish steps are tested."""
    from walkthrough import replay

    def run(out, on_progress=None, cancel=None, **options):
        replay.check_cancel(cancel)
        if on_progress is not None:
            on_progress('Generating synthetic tracking data', .05)
        replay.check_cancel(cancel)
        result = demo_copy(out)
        if on_progress is not None:
            on_progress('Reports ready', 1.)
        return result

    return run
