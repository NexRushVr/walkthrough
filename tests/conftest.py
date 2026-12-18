"""Shared test settings."""

from pathlib import Path

import pytest

PACKAGE_ROOT = Path(__file__).resolve().parents[1]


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
    LOCALAPPDATA, because they start a real program; the in-process switch still applies.
    """
    if request.node.get_closest_marker('driver_search'):
        yield
        return
    if not request.node.get_closest_marker('installed_programs'):
        empty = tmp_path_factory.getbasetemp() / 'no-steamvr'
        for name in ('LOCALAPPDATA', 'ProgramFiles(x86)', 'ProgramFiles'):
            monkeypatch.setenv(name, str(empty / name.replace('(', '-').replace(')', '')))
    monkeypatch.syspath_prepend(str(PACKAGE_ROOT))
    from walkthrough import replay

    monkeypatch.setattr(replay, '_driver_files', lambda: [])
    yield
