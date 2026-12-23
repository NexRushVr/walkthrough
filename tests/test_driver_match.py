"""The live SteamVR driver's build: finding it, ranking lhtool against it, and saying whether they match.

Every SteamVR folder, openvrpaths.vrpath and driver_lighthouse.dll here is a fake in tmp. A fake driver is only
bytes with a stamp. Nothing is launched or loaded. Versions and hashes are invented.
"""

import json
import os
from pathlib import Path
import re
from time import sleep

import pytest

from fixtures.make_synthetic import replay_inputs
from test_lhtool_pick import (app_module, cli_run, downloads_release, junctions, loose_recording,  # noqa: F401
                              replay, report_zip, settle_tool, tool_at)

pytestmark = pytest.mark.driver_search

# Stamps of vendored libraries. They look like openhouse stamps but carry no openhouse marker.
VENDORED = b'\x00zlib 1.2.13\x00' + b'\x002.0.1-5e6f7a8\x00' + b'\x009.9.9-9b8c7d6-dirty\x00'


def marker(stamp):
    return b'openhouse-version:' + stamp.encode() + b';'


def dll_bytes(*stamps, junk=VENDORED):
    body = b'MZ' + b'\x00' * 64 + junk
    for stamp in stamps:
        body += b'\x00' + (marker(stamp) if isinstance(stamp, str) else stamp) + b'\x00' * 7
    return body + b'liblh session started\x00'


def driver_at(root, *stamps, external=False, junk=VENDORED):
    """A fake driver_lighthouse.dll below a SteamVR runtime folder, or below an external driver folder."""
    parts = ('bin', 'win64') if external else ('drivers', 'lighthouse', 'bin', 'win64')
    folder = root.joinpath(*parts)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / 'driver_lighthouse.dll'
    path.write_bytes(dll_bytes(*stamps, junk=junk))
    return path


def write_vrpath(tmp_path, runtime=(), external=None, raw=None):
    path = tmp_path / 'local' / 'openvr' / 'openvrpaths.vrpath'
    path.parent.mkdir(parents=True, exist_ok=True)
    if raw is None:
        data = {'config': [str(tmp_path / 'steam-config')], 'log': [str(tmp_path / 'logs')], 'version': 1,
                'jsonid': 'vrpathreg', 'runtime': [str(item) for item in runtime]}
        if external is not None:
            data['external_drivers'] = [str(item) for item in external]
        raw = json.dumps(data, indent=1).encode()
    path.write_bytes(raw)
    return path


def steamvr(tmp_path, *stamps, name='SteamVR'):
    """A registered SteamVR runtime holding a fake driver with these stamps."""
    root = tmp_path / 'steam' / name
    driver_at(root, *stamps)
    write_vrpath(tmp_path, [root])
    return root


@pytest.fixture(autouse=True)
def fresh_cache(replay):
    replay._driver_cache.clear()
    yield
    replay._driver_cache.clear()


# The stamp rule

@pytest.mark.parametrize(('stamps', 'expected'), [
    (['1.2.3-1a2b3c4'], ('1.2.3', '1a2b3c4', False)),
    (['1.2.3-1a2b3c4-dirty'], ('1.2.3', '1a2b3c4', True)),
    (['1.2.3'], ('1.2.3', None, False)),                         # a release build has no commit
    (['1.2.3-1a2b3c4', '1.2.3-1a2b3c4'], ('1.2.3', '1a2b3c4', False)),  # the constant and the export
    (['10.20.30-deadbeef'], ('10.20.30', 'deadbeef', False)),
])
def test_driver_stamp_from_the_openhouse_marker(replay, tmp_path, stamps, expected):
    steamvr(tmp_path, *stamps)
    build = replay.live_driver_build()
    assert (build.version, build.commit, build.dirty) == expected


@pytest.mark.parametrize('stamps', [
    [],                                    # stock SteamVR driver: only vendored stamps
    ['1.2.3-1a2b3c4', '1.2.4-1a2b3c4'],    # two builds in one file
    ['1.2.3-1a2b3c4', '1.2.3-1a2b3c4-dirty'],
    ['1.2.3-local'],                       # built without git: no commit to match
    ['1.2.3-rc1'],
    ['v1.2.3-1a2b3c4'],
    ['1.2.3-1A2B3C4'],                     # openhouse writes lower-case hex
    ['1.2.3-1a2b3c4-dirty-extra'],
    ['1.2'],
    [''],
    [b'openhouse-version:' + b'1' * 40 + b';'],      # longer than the installer reads
    [b'openhouse-version:1.2.3-1a2b3c4'],            # no terminator
    [b'openhouse-version:1.2.3\x00;'],
    [b'openhouse-version:1.2.3-1a2b3c4\xff;'],
])
def test_stock_doubtful_or_ambiguous_drivers_give_none(replay, tmp_path, stamps):
    steamvr(tmp_path, *stamps)
    assert replay.live_driver_build() is None


def test_vendored_stamp_next_to_the_marker_is_never_taken(replay, tmp_path):
    # The vendored stamps come first in the file and look like builds. Only the marker counts.
    junk = VENDORED + b'1.0.0-1a2b3c4\x00' * 50
    driver_at(tmp_path / 'steam' / 'SteamVR', '1.2.3-9b8c7d6', junk=junk)
    write_vrpath(tmp_path, [tmp_path / 'steam' / 'SteamVR'])
    assert replay.live_driver_build() == replay.Build('1.2.3', '9b8c7d6')


@pytest.mark.parametrize('offset', range(-40, 41, 3))
def test_marker_across_a_chunk_boundary(replay, tmp_path, monkeypatch, offset):
    monkeypatch.setattr(replay, 'DRIVER_CHUNK', 4096)
    stamp = marker('1.2.3-1a2b3c4-dirty')
    head = len(dll_bytes(junk=b'')) - len(b'liblh session started\x00')
    pad = 4096 - head - len(stamp) // 2 + offset  # the marker starts or ends near byte 4096
    driver_at(tmp_path / 'steam' / 'SteamVR', junk=b'\x01' * pad + stamp + b'\x00')
    write_vrpath(tmp_path, [tmp_path / 'steam' / 'SteamVR'])
    assert replay.live_driver_build() == replay.Build('1.2.3', '1a2b3c4', True)


def test_huge_driver_is_not_read(replay, tmp_path, monkeypatch):
    path = driver_at(tmp_path / 'steam' / 'SteamVR', '1.2.3-1a2b3c4')
    write_vrpath(tmp_path, [tmp_path / 'steam' / 'SteamVR'])
    monkeypatch.setattr(replay, 'DRIVER_BYTES', path.stat().st_size - 1)
    assert replay.live_driver_build() is None
    monkeypatch.setattr(replay, 'DRIVER_BYTES', path.stat().st_size)
    assert replay.live_driver_build() == replay.Build('1.2.3', '1a2b3c4')


def test_default_cap_covers_a_debug_build(replay):
    assert replay.DRIVER_BYTES >= 300 * 2 ** 20


def test_driver_is_read_once_until_it_changes(replay, tmp_path, monkeypatch):
    path = driver_at(tmp_path / 'steam' / 'SteamVR', '1.2.3-1a2b3c4')
    write_vrpath(tmp_path, [tmp_path / 'steam' / 'SteamVR'])
    opened = []
    original = Path.open

    def spy(self, *args, **kwargs):
        if self.name == 'driver_lighthouse.dll' and (args[:1] or [kwargs.get('mode', 'r')])[0] == 'rb':
            opened.append(self)
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, 'open', spy)
    for _ in range(3):
        assert replay.live_driver_build() == replay.Build('1.2.3', '1a2b3c4')
    assert len(opened) == 1
    path.write_bytes(dll_bytes('1.2.4-1a2b3c4') + b'\x00' * 10)
    assert replay.live_driver_build() == replay.Build('1.2.4', '1a2b3c4')
    assert len(opened) == 2


def test_driver_is_never_launched_or_loaded(replay, tmp_path, monkeypatch):
    import ctypes

    steamvr(tmp_path, '1.2.3-1a2b3c4')
    replay.local_path(tmp_path)  # kernel32 is already loaded for the network check

    def refuse(*args, **kwargs):
        pytest.fail('a program was launched or a library loaded')

    for name in ('Popen', 'run', 'call', 'check_output'):
        monkeypatch.setattr(replay.subprocess, name, refuse)
    monkeypatch.setattr(ctypes, 'CDLL', refuse)
    monkeypatch.setattr(ctypes, 'WinDLL', refuse)
    if hasattr(os, 'add_dll_directory'):
        monkeypatch.setattr(os, 'add_dll_directory', refuse)
    monkeypatch.setattr(os, 'startfile', refuse, raising=False)
    assert replay.live_driver_build() == replay.Build('1.2.3', '1a2b3c4')


# Finding the driver: openvrpaths.vrpath, then the default Steam folder

def test_default_steam_folder_only_when_vrpath_is_missing(replay, tmp_path, monkeypatch):
    programs = tmp_path / 'programs-x86'
    driver_at(programs / 'Steam' / 'steamapps' / 'common' / 'SteamVR', '1.2.3-1a2b3c4')
    assert replay.live_driver_build() is None  # no ProgramFiles(x86) and no vrpath
    monkeypatch.setenv('ProgramFiles(x86)', str(programs))
    assert replay.live_driver_build() == replay.Build('1.2.3', '1a2b3c4')
    # A vrpath that exists wins, even when it names no usable runtime.
    for raw in (b'{"runtime": []}', b'{not json', b'\xff\xfe\x00', b'[]', b'{"runtime": "C:/x"}', b''):
        write_vrpath(tmp_path, raw=raw)
        assert replay.live_driver_build() is None


def test_vrpath_bom_and_first_runtime_with_a_driver(replay, tmp_path):
    empty = tmp_path / 'steam' / 'Empty'
    empty.mkdir(parents=True)
    first = tmp_path / 'steam' / 'First'
    second = tmp_path / 'steam' / 'Second'
    driver_at(first, '1.2.3-1a2b3c4')
    driver_at(second, '1.2.4-5e6f7a8')
    data = json.dumps({'runtime': [7, None, str(empty), str(first), str(second)]}).encode()
    write_vrpath(tmp_path, raw=b'\xef\xbb\xbf' + data)
    # Like openhouse's installer: the first runtime that holds the driver. Later runtimes are not read.
    assert replay.live_driver_build() == replay.Build('1.2.3', '1a2b3c4')


def test_huge_vrpath_is_not_read(replay, tmp_path, monkeypatch):
    root = steamvr(tmp_path, '1.2.3-1a2b3c4')
    path = write_vrpath(tmp_path, raw=json.dumps({'runtime': [str(root)], 'pad': ' ' * 1_000_000}).encode())
    assert path.stat().st_size > replay.VRPATHS_BYTES
    monkeypatch.setenv('ProgramFiles(x86)', str(tmp_path / 'steam'))
    assert replay.live_driver_build() is None


def test_deeply_nested_vrpath(replay, tmp_path):
    write_vrpath(tmp_path, raw=b'[' * 200_000 + b']' * 200_000)
    assert replay.live_driver_build() is None


def test_vrpath_junction_is_not_followed(replay, tmp_path, junctions, monkeypatch):
    steamvr(tmp_path, '1.2.3-1a2b3c4')
    path = tmp_path / 'local' / 'openvr' / 'openvrpaths.vrpath'
    path.unlink()
    elsewhere = tmp_path / 'elsewhere'
    elsewhere.mkdir()
    junctions(elsewhere, path)
    # It exists, so the default Steam folder is not tried either.
    monkeypatch.setenv('ProgramFiles(x86)', str(tmp_path / 'steam'))
    assert replay.live_driver_build() is None


def test_vrpath_symlink_is_not_followed(replay, tmp_path):
    root = steamvr(tmp_path, '1.2.3-1a2b3c4')
    path = tmp_path / 'local' / 'openvr' / 'openvrpaths.vrpath'
    path.unlink()
    target = tmp_path / 'target.vrpath'
    target.write_text(json.dumps({'runtime': [str(root)]}))
    try:
        path.symlink_to(target)
    except OSError:
        pytest.skip('file symlinks need extra rights on this system')
    try:
        assert replay.live_driver_build() is None
    finally:
        path.unlink()


def test_linked_openvr_folder_still_reads_a_local_vrpath(replay, tmp_path, junctions):
    # A moved AppData folder is a local link: allowed, as for every other local path.
    root = steamvr(tmp_path, '1.2.3-1a2b3c4')
    real = tmp_path / 'local' / 'openvr'
    moved = tmp_path / 'moved-openvr'
    real.rename(moved)
    junctions(moved, real)
    assert replay.live_driver_build() == replay.Build('1.2.3', '1a2b3c4')
    assert root.is_dir()


@pytest.mark.parametrize('entry', [
    'relative/SteamVR', 'SteamVR', '.', '..', 'C:SteamVR', '\\SteamVR', '/SteamVR',
    '//server/share/SteamVR', '\\\\server\\share\\SteamVR', '\\\\?\\UNC\\server\\share\\SteamVR',
    '\\\\.\\pipe\\SteamVR', 'file://server/SteamVR', 'nul\0/SteamVR', 'x' * 40_000,
])
def test_relative_and_network_runtimes_are_skipped_without_probing(replay, tmp_path, monkeypatch, entry):
    good = tmp_path / 'steam' / 'SteamVR'
    driver_at(good, '1.2.3-1a2b3c4')
    # A relative entry must not be read against the current folder, which also holds a driver.
    driver_at(tmp_path / 'cwd' / 'relative' / 'SteamVR', '9.9.9-9b8c7d6')
    driver_at(tmp_path / 'cwd' / 'SteamVR', '9.9.9-9b8c7d6')
    monkeypatch.chdir(tmp_path / 'cwd')
    probed = []
    physical = replay._physical_entry
    monkeypatch.setattr(replay, '_physical_entry', lambda path, kind: probed.append(str(path)) or physical(path, kind))
    write_vrpath(tmp_path, [entry, good])
    assert replay.live_driver_build() == replay.Build('1.2.3', '1a2b3c4')
    assert not any(path.startswith(('\\\\', '//')) or 'server' in path for path in probed)
    write_vrpath(tmp_path, [entry])
    assert replay.live_driver_build() is None


def test_external_driver_folder(replay, tmp_path):
    stock = tmp_path / 'steam' / 'SteamVR'
    driver_at(stock)  # SteamVR's own driver: no openhouse marker
    external = tmp_path / 'builds' / 'lighthouse'
    driver_at(external, '1.2.3-1a2b3c4-dirty', external=True)
    unrelated = tmp_path / 'builds' / 'other'
    (unrelated / 'bin' / 'win64').mkdir(parents=True)
    write_vrpath(tmp_path, [stock], [unrelated, 'relative/x', '//server/share/x', external])
    assert replay.live_driver_build() == replay.Build('1.2.3', '1a2b3c4', True)
    # The same build in both places is fine. Two different builds: no guess at which one SteamVR uses.
    driver_at(stock, '1.2.3-1a2b3c4-dirty')
    assert replay.live_driver_build() == replay.Build('1.2.3', '1a2b3c4', True)
    driver_at(stock, '1.2.4-5e6f7a8')
    assert replay.live_driver_build() is None


@pytest.mark.parametrize('link', ['dll', 'win64', 'drivers'])
def test_linked_driver_is_not_followed(replay, tmp_path, junctions, link):
    root = steamvr(tmp_path, '1.2.3-1a2b3c4')
    win64 = root / 'drivers' / 'lighthouse' / 'bin' / 'win64'
    moved = tmp_path / 'moved'
    if link == 'dll':
        (win64 / 'driver_lighthouse.dll').unlink()
        moved.mkdir()
        junctions(moved, win64 / 'driver_lighthouse.dll')
    else:
        folder = win64 if link == 'win64' else root / 'drivers'
        folder.rename(moved)
        junctions(moved, folder)
    assert replay.live_driver_build() is None


def test_driver_file_symlink_is_not_followed(replay, tmp_path):
    root = steamvr(tmp_path)
    dll = root / 'drivers' / 'lighthouse' / 'bin' / 'win64' / 'driver_lighthouse.dll'
    target = tmp_path / 'real.dll'
    target.write_bytes(dll_bytes('1.2.3-1a2b3c4'))
    dll.unlink()
    try:
        dll.symlink_to(target)
    except OSError:
        pytest.skip('file symlinks need extra rights on this system')
    try:
        assert replay.live_driver_build() is None
    finally:
        dll.unlink()


def test_linked_runtime_root_on_a_local_disk_is_read(replay, tmp_path, junctions):
    # Steam libraries are often moved with a junction. The root may be one; nothing below it may.
    real = tmp_path / 'library' / 'SteamVR'
    driver_at(real, '1.2.3-1a2b3c4')
    link = junctions(real, tmp_path / 'linked-steamvr')
    write_vrpath(tmp_path, [link])
    assert replay.live_driver_build() == replay.Build('1.2.3', '1a2b3c4')


def test_missing_driver_and_missing_folders(replay, tmp_path):
    root = tmp_path / 'steam' / 'SteamVR'
    root.mkdir(parents=True)
    write_vrpath(tmp_path, [root, tmp_path / 'nowhere'], [tmp_path / 'nowhere-either'])
    assert replay.live_driver_build() is None
    (root / 'drivers' / 'lighthouse' / 'bin' / 'win64' / 'driver_lighthouse.dll').mkdir(parents=True)
    assert replay.live_driver_build() is None


def test_unusable_local_appdata(replay, monkeypatch, tmp_path):
    monkeypatch.setenv('LOCALAPPDATA', '//server/share/local')
    monkeypatch.setenv('ProgramFiles(x86)', str(tmp_path / 'programs-x86'))
    driver_at(tmp_path / 'programs-x86' / 'Steam' / 'steamapps' / 'common' / 'SteamVR', '1.2.3-1a2b3c4')
    # Not "missing": a network LOCALAPPDATA is refused, and the default folder is not tried instead.
    assert replay.live_driver_build() is None


# Matching a tool to the driver and ranking

@pytest.mark.parametrize(('tool', 'driver', 'expected'), [
    ('1.2.3-1a2b3c4', '1.2.3-1a2b3c4', True),
    ('1.2.3-1a2b3c4d5e6f', '1.2.3-1a2b3c4', True),   # a longer commit with the same short commit
    ('1.2.3-1A2B3C4', '1.2.3-1a2b3c4', True),
    ('1.2.3-1a2b3c4-dirty', '1.2.3-1a2b3c4-dirty', True),
    ('1.2.3-1a2b3c4', '1.2.3-1a2b3c4-dirty', False),
    ('1.2.3-1a2b3c4-dirty', '1.2.3-1a2b3c4', False),
    ('1.2.3-5e6f7a8', '1.2.3-1a2b3c4', False),         # same version, another build
    ('1.2.3', '1.2.3-1a2b3c4', False),
    ('1.2.4-1a2b3c4', '1.2.3-1a2b3c4', False),
    ('1.2.3', '1.2.3', False),                         # no commit: never a build match
    ('1.2.3-1a2b3c4', '1.2.3', False),
    ('1.2.3-dirty', '1.2.3-dirty', False),
    (None, '1.2.3-1a2b3c4', False),
])
def test_same_build(replay, tool, driver, expected):
    parse = lambda text: replay._parse_build(text) if text else replay.Build()  # noqa: E731
    assert replay.same_build(parse(tool), parse(driver)) is expected


def test_driver_guess_ranking(replay, tmp_path, monkeypatch):
    installed = tool_at(tmp_path / 'local' / 'openhouse' / 'package')                 # version unknown
    on_path = tool_at(tmp_path / 'bin-root', {'version': '1.2.2'})
    monkeypatch.setenv('PATH', str(on_path.parent))
    newer = downloads_release(tmp_path, 'openhouse-new', 9000, {'version': '1.2.9-5e6f7a8'})
    same_version = downloads_release(tmp_path, 'openhouse-same', 8000, {'version': '1.2.3-9b8c7d6'})
    built = downloads_release(tmp_path, 'openhouse-built', 1000, version_txt='1.2.3-1a2b3c4\n')
    driver = replay.Build('1.2.3', '1a2b3c4')
    # The tool built with the driver beats newer ones and the install folders.
    assert replay.find_lhtool(driver=driver) == built
    built.unlink()
    # Otherwise the order for a recording without a version, exactly as without a driver:
    # install folders and PATH first, whatever their version, then Downloads newest first.
    for expected in (installed, on_path, newer, same_version):
        assert replay.find_lhtool(driver=driver) == expected == replay.find_lhtool()
        expected.unlink()
    # A known recording version always wins over the guess.
    downloads_release(tmp_path, 'openhouse-built', 1000, version_txt='1.2.3-1a2b3c4\n')
    late = downloads_release(tmp_path, 'openhouse-late', 500, {'version': '9.9.9'})
    assert replay.find_lhtool(recorded=replay.Build('9.9.9'), driver=driver) == late


@pytest.mark.parametrize('driver', ['1.2.3', '1.2.3-dirty'])
def test_driver_without_a_commit_never_claims_a_build(replay, tmp_path, driver):
    # No commit in the stamp: nothing is an exact build, so the order is the one without a driver,
    # and the note says "same version" at most.
    newest = downloads_release(tmp_path, 'openhouse-new', 9000, {'version': '1.2.9', 'source_commit': '5e6f7a8'})
    release = downloads_release(tmp_path, 'openhouse-rel', 1000, {'version': driver, 'source_commit': '1a2b3c4'})
    build = replay._parse_build(driver)
    label = '1.2.3' + (' (modified)' if build.dirty else '')
    assert replay.find_lhtool(driver=build) == newest == replay.find_lhtool()
    assert replay.driver_note(newest, build) == (f'Your SteamVR driver is {label}. This lhtool is another version. '
                                                 + replay.DRIVER_HELP)
    assert replay.driver_note(release, build) == f'Your SteamVR driver is {label}. {replay.DRIVER_SAME_VERSION}'
    assert replay.DRIVER_MATCH not in replay.driver_note(release, build)
    other = tool_at(tmp_path / 'other', {'version': '1.2.3' if build.dirty else '1.2.3-dirty'})
    assert replay.driver_note(other, build) == (
        f'Your SteamVR driver is {label}. This lhtool is the same version, but only '
        f'{"the driver" if build.dirty else "this lhtool"} is modified. {replay.DRIVER_HELP}')
    unknown = tool_at(tmp_path / 'dev')
    assert replay.driver_note(unknown, build) == (f'Your SteamVR driver is {label}. {replay.DRIVER_NO_VERSION} '
                                                  + replay.VERSION_FILE_HELP)


# Preflight wording, for each input shape

def stages_for(replay, tmp_path, source, tool=None, anonymize=False, **kwargs):
    scratch = tmp_path / 'preflight'
    scratch.mkdir(exist_ok=True)
    stages = []
    _, used, _ = replay.preflight(source, scratch, tool, lambda stage, _: stages.append(stage),
                                  anonymize=anonymize, **kwargs)
    return used, stages


GUESS = 'Your SteamVR driver is 1.2.3 (1a2b3c4); guessing the recording was made with it.'
HELP = ('Select the lhtool.exe built with it, or set OPENHOUSE_HOME to a folder that has apps\\lhtool.exe '
        'and the BUILD.json or VERSION.txt from that build.')
NO_MATCH = f'Your SteamVR driver is 1.2.3 (1a2b3c4). No lhtool.exe from that build was found. {HELP}'
NO_VERSION = ('Your SteamVR driver is 1.2.3 (1a2b3c4). This lhtool has no version file, so Walkthrough cannot tell '
              'whether it matches your driver. Put the BUILD.json or VERSION.txt from the same build beside '
              'lhtool.exe, or in the folder above its apps folder.')
NO_TOOL = ('Your SteamVR driver is 1.2.3 (1a2b3c4). No lhtool.exe was found. ' + HELP +
           ' Extract a matching or newer Windows release ZIP and select apps\\lhtool.exe '
           'with --lhtool or use Advanced > Replay settings > Choose replay tool... '
           'https://github.com/YusufOzmen01/openhouse/releases')
APP_NO_TOOL = ('Your SteamVR driver is 1.2.3 (1a2b3c4). No lhtool.exe was found. For the best match, extract the '
               'openhouse Windows release zip of that version in Downloads. If you built the driver yourself, use '
               'Choose replay tool... to pick the lhtool.exe from that build.')


def test_app_says_what_to_click(app_module, replay, tmp_path):
    steamvr(tmp_path, '1.2.3-1a2b3c4')
    downloads_release(tmp_path, 'openhouse-other', 2000, {'version': '1.2.9-5e6f7a8'})
    app = app_module.App(tmp_path / 'reports', tmp_path / 'scratch')
    app.refresh_tool()
    assert app.driver_info == APP_NO_TOOL.replace('No lhtool.exe was found.', 'No lhtool.exe from that build was found.')
    for note in (NO_MATCH, NO_TOOL, NO_VERSION):
        words = replay.app_driver_note(note)
        assert 'OPENHOUSE_HOME' not in words and '--lhtool' not in words and 'Omit' not in words
    assert replay.app_driver_note(None) is None
    # The Preflight list of a run shows the same words.
    app.events.put(('progress', (NO_MATCH, .04)))
    app.events.put(('progress', ('Room map beside recording', .02)))
    app.poll()
    assert app.checks == [replay.app_driver_note(NO_MATCH), 'Room map beside recording']


def test_loose_recording_guesses_the_driver_build(replay, tmp_path):
    steamvr(tmp_path, '1.2.3-1a2b3c4')
    built = downloads_release(tmp_path, 'openhouse-built', 1000, {'version': '1.2.3-1a2b3c4'})
    downloads_release(tmp_path, 'openhouse-new', 9000, {'version': '1.2.9'})
    used, stages = stages_for(replay, tmp_path, loose_recording(tmp_path))
    assert used == built
    assert stages.index(GUESS) < stages.index(f'Replay tool found: {built}')
    assert 'Your SteamVR driver is 1.2.3 (1a2b3c4). This lhtool is from that build.' in stages
    assert 'lhtool 1.2.3 (1a2b3c4) vs recording unknown. Cannot compare versions.' in ' '.join(stages)


@pytest.mark.parametrize('tools', ['newer', 'older', 'same-version', 'unknown'])
def test_no_matching_tool_says_so_and_continues(replay, tmp_path, tools):
    steamvr(tmp_path, '1.2.3-1a2b3c4')
    version = {'newer': '1.2.9-5e6f7a8', 'older': '1.0.0-5e6f7a8', 'same-version': '1.2.3-5e6f7a8',
               'unknown': None}[tools]
    found = downloads_release(tmp_path, 'openhouse-x', 1000, {'version': version} if version else None)
    used, stages = stages_for(replay, tmp_path, loose_recording(tmp_path))
    # A guess never stops: even a tool older than the driver replays, with the advice.
    assert used == found and (NO_VERSION if tools == 'unknown' else NO_MATCH) in stages
    assert 'Measuring recording duration' in stages
    assert not any('older than the recording' in stage for stage in stages)


def test_no_tool_at_all_names_the_driver(replay, tmp_path):
    steamvr(tmp_path, '1.2.3-1a2b3c4')
    with pytest.raises(replay.InputError) as failure:
        stages_for(replay, tmp_path, loose_recording(tmp_path))
    assert str(failure.value) == NO_TOOL
    with pytest.raises(replay.InputError) as failure:
        stages_for(replay, tmp_path, loose_recording(tmp_path / 'again'), anonymize=True)
    assert str(failure.value) == NO_TOOL.replace(' (1a2b3c4)', '')
    # Without an openhouse driver, the old message.
    (tmp_path / 'local' / 'openvr' / 'openvrpaths.vrpath').unlink()
    with pytest.raises(replay.InputError) as failure:
        stages_for(replay, tmp_path, loose_recording(tmp_path / 'third'))
    assert str(failure.value) == replay.MISSING_LHTOOL


# A side-loaded tool without a version file keeps its place (the user put it there)

@pytest.mark.parametrize('where', ['OPENHOUSE_HOME', 'install', 'PATH'])
@pytest.mark.parametrize('shape', ['loose', 'pair', 'zip-without-version'])
@pytest.mark.parametrize('release', ['1.2.3-5e6f7a8', '1.2.9-5e6f7a8'])
def test_versionless_side_loaded_tool_is_not_overtaken(app_module, replay, tmp_path, monkeypatch, where, shape,
                                                       release):
    steamvr(tmp_path, '1.2.3-1a2b3c4')
    # A release of the same or a newer number with another commit: it may be older than the build.
    downloads_release(tmp_path, 'openhouse-release', 9000, {'version': release})
    if where == 'OPENHOUSE_HOME':
        mine = tool_at(tmp_path / 'my build')
        monkeypatch.setenv('OPENHOUSE_HOME', str(tmp_path / 'my build'))
    elif where == 'install':
        mine = tool_at(tmp_path / 'local' / 'openhouse' / 'package')
    else:
        mine = tmp_path / 'build' / 'Release' / 'lhtool.exe'
        mine.parent.mkdir(parents=True)
        mine.touch()
        monkeypatch.setenv('PATH', str(mine.parent))
    mine = mine.resolve()
    app = app_module.App(tmp_path / 'reports', tmp_path / 'scratch')
    app.refresh_tool()
    used, stages = stages_for(replay, tmp_path, make_source(replay, tmp_path, shape))
    assert used == app.tool_path == mine
    assert NO_VERSION in stages and app.driver_info == NO_VERSION
    assert not any('OPENHOUSE_HOME' in stage for stage in stages)
    # With the version file from the same build beside it, it is a match.
    (mine.parent / 'VERSION.txt').write_text('1.2.3-1a2b3c4\n')
    used, stages = stages_for(replay, tmp_path, make_source(replay, tmp_path / 'again', shape))
    assert used == mine and 'Your SteamVR driver is 1.2.3 (1a2b3c4). This lhtool is from that build.' in stages


@pytest.mark.parametrize('remembered', [False, True])
def test_browsed_versionless_tool_explains_the_version_file(app_module, replay, tmp_path, remembered):
    steamvr(tmp_path, '1.2.3-1a2b3c4')
    dev = tmp_path / 'openhouse-src' / 'build' / 'Release' / 'lhtool.exe'
    dev.parent.mkdir(parents=True)
    dev.touch()
    settings = tmp_path / 'settings.json'
    app = app_module.App(tmp_path / 'reports', tmp_path / 'scratch', settings=settings)
    app.choose_lhtool(dev)
    settle_tool(app)
    if remembered:
        app = app_module.App(tmp_path / 'reports', tmp_path / 'scratch', settings=settings)
        app.refresh_tool()
        assert app.lhtool_remembered
    assert app.driver_info == NO_VERSION
    used, stages = stages_for(replay, tmp_path, loose_recording(tmp_path), dev, remembered=remembered)
    assert used == dev and NO_VERSION in stages
    # A tool from the driver's build is found too: the note also names it.
    built = downloads_release(tmp_path, 'openhouse-built', 1000, {'version': '1.2.3-1a2b3c4'})
    app.refresh_tool()
    use = 'Choose Search for lhtool automatically to use it.'
    assert app.driver_info == (f'{NO_VERSION} The automatic search would use lhtool 1.2.3 (1a2b3c4) at {built}, '
                               f'built with it. {use}')



def test_selected_tool_against_the_driver(replay, tmp_path):
    steamvr(tmp_path, '1.2.3-1a2b3c4-dirty')
    chosen = tool_at(tmp_path / 'chosen', {'version': '1.2.3-1a2b3c4'})
    used, stages = stages_for(replay, tmp_path, loose_recording(tmp_path), chosen)
    assert used == chosen
    no_match = ('Your SteamVR driver is 1.2.3 (1a2b3c4, modified). No lhtool.exe from that build was found. '
                + replay.DRIVER_HELP)
    assert no_match in stages
    built = downloads_release(tmp_path, 'openhouse-built', 1000, {'version': '1.2.3-1a2b3c4-dirty'})
    used, stages = stages_for(replay, tmp_path, loose_recording(tmp_path / 'again'), chosen)
    assert used == chosen
    assert ('Your SteamVR driver is 1.2.3 (1a2b3c4, modified). This lhtool is not from that build. The automatic '
            f'search would use lhtool 1.2.3 (1a2b3c4, modified) at {built}, built with it. '
            + replay.SELECTED_ALTERNATIVE) in stages
    used, stages = stages_for(replay, tmp_path, loose_recording(tmp_path / 'third'), chosen, remembered=True,
                              anonymize=True)
    assert ('Your SteamVR driver is 1.2.3 (modified). This lhtool is not from that build. The automatic search '
            'would use lhtool 1.2.3 (modified), built with it. ' + replay.REMEMBERED_ALTERNATIVE) in stages
    used, stages = stages_for(replay, tmp_path, loose_recording(tmp_path / 'fourth'), built)
    assert 'Your SteamVR driver is 1.2.3 (1a2b3c4, modified). This lhtool is from that build.' in stages


def test_zip_with_a_version_never_reads_the_driver(replay, tmp_path, monkeypatch):
    steamvr(tmp_path, '1.2.3-1a2b3c4')
    newer = downloads_release(tmp_path, 'openhouse-new', 9000, {'version': '1.2.9'})
    downloads_release(tmp_path, 'openhouse-built', 1000, {'version': '1.2.3-1a2b3c4'})
    monkeypatch.setattr(replay, 'live_driver_build', lambda: pytest.fail('read the driver'))
    used, stages = stages_for(replay, tmp_path, report_zip(tmp_path / 'zip', '1.2.5'))
    assert used == newer and not any('SteamVR driver' in stage for stage in stages)


@pytest.mark.parametrize('shape', ['loose', 'pair', 'zip-without-version'])
def test_every_shape_without_a_version_guesses(replay, tmp_path, shape):
    steamvr(tmp_path, '1.2.3-1a2b3c4')
    built = downloads_release(tmp_path, 'openhouse-built', 1000, {'version': '1.2.3-1a2b3c4'})
    downloads_release(tmp_path, 'openhouse-new', 9000, {'version': '1.2.9'})
    used, stages = stages_for(replay, tmp_path, make_source(replay, tmp_path, shape))
    assert used == built and GUESS in stages


def make_source(replay, tmp_path, shape, version='1.2.3-1a2b3c4'):
    folder = tmp_path / f'source-{shape}'
    if shape == 'loose':
        return loose_recording(folder)
    if shape == 'pair':
        folder.mkdir(parents=True)
        recording, _ = replay_inputs(folder / 'pair')
        return replay.pair_dropped([recording, recording.with_name('roommap.json')])
    if shape == 'zip-without-version':
        return report_zip(folder, None)
    return report_zip(folder, version)


# Overview == preflight for each shape

TOOLSETS = {
    'driver-equal': [('installed', None), ('built', '1.2.3-1a2b3c4'), ('new', '1.2.9'), ('old', '1.0.0')],
    'driver-newer': [('installed', None), ('a', '1.0.0-5e6f7a8'), ('b', '1.1.0-dirty')],
    'driver-older': [('a', '1.3.0-5e6f7a8'), ('b', '1.4.0-9b8c7d6-dirty'), ('installed', None)],
    'driver-only-unknown': [('installed', None), ('u', None)],
    'release-only': [('rel', '1.2.3')],
    'modified-built': [('installed', None), ('built', '1.2.3-1a2b3c4-dirty'), ('clean', '1.2.3-1a2b3c4'),
                       ('new', '1.2.9')],
}


def place(replay, tmp_path, tools):
    for index, (name, version) in enumerate(tools):
        if name == 'installed':
            tool_at(tmp_path / 'local' / 'openhouse' / 'package', {'version': version} if version else None)
        else:
            downloads_release(tmp_path, f'openhouse-{name}', 1000 + index, {'version': version} if version else None)


@pytest.mark.parametrize('toolset', sorted(TOOLSETS))
@pytest.mark.parametrize('shape', ['loose', 'pair', 'zip-without-version'])
@pytest.mark.parametrize('driver', ['1.2.3-1a2b3c4', '1.2.3-1a2b3c4-dirty', '1.2.3', '1.2.3-dirty', None])
def test_overview_equals_preflight(app_module, replay, tmp_path, toolset, shape, driver):
    # A zip that names its version ranks by it, not by the driver; the Overview explains that order in words.
    if driver:
        steamvr(tmp_path, driver)
    place(replay, tmp_path, TOOLSETS[toolset])
    app = app_module.App(tmp_path / 'reports', tmp_path / 'scratch')
    app.refresh_tool()
    source = make_source(replay, tmp_path, shape, driver)
    used, stages = stages_for(replay, tmp_path, source)
    assert app.tool_path == used
    if driver:
        note = next(stage for stage in stages if stage.startswith('Your SteamVR driver is') and 'guessing' not in stage)
        assert app.driver_info == replay.app_driver_note(note)
    else:
        assert app.driver_info is None and not any('SteamVR driver' in stage for stage in stages)


@pytest.mark.parametrize('driver', ['1.2.3-1a2b3c4', None])
def test_overview_equals_video(app_module, replay, tmp_path, monkeypatch, capsys, driver):
    import argparse
    import sys
    from walkthrough import cli, video

    if driver:
        steamvr(tmp_path, driver)
    place(replay, tmp_path, TOOLSETS['driver-equal'])
    app = app_module.App(tmp_path / 'reports', tmp_path / 'scratch')
    app.refresh_tool()
    movie = tmp_path / 'take.mp4'
    movie.touch()
    report = loose_recording(tmp_path / 'video')
    picked = []
    find = replay.find_lhtool
    monkeypatch.setattr(replay, 'find_lhtool', lambda *a, **k: picked.append(find(*a, **k)) or picked[-1])
    for package in ('cv2', 'playwright', 'playwright.sync_api'):
        monkeypatch.setitem(sys.modules, package, argparse.Namespace())
    monkeypatch.setattr(video, 'tools', lambda _: (None, None))
    monkeypatch.setattr(video, 'probe', lambda *a, **kw: (10, False))
    monkeypatch.setattr(video, 'ranges', lambda *a: (_ for _ in ()).throw(ValueError('stopped by the test')))
    assert cli.main(['video', str(movie), '--recording', str(report), '--out', str(tmp_path / 'export'),
                     '--video-start', '2026-01-01 00:00:00']) == 1
    output = capsys.readouterr()
    assert 'stopped by the test' in output.err
    assert picked == [app.tool_path]
    if driver:
        assert GUESS in output.out and app.driver_info in output.out
    else:
        assert 'SteamVR driver' not in output.out


def test_video_ranks_a_zip_by_its_own_version(replay, tmp_path, monkeypatch, capsys):
    import argparse
    import sys
    from walkthrough import cli, video

    steamvr(tmp_path, '1.2.3-1a2b3c4')
    installed = tool_at(tmp_path / 'local' / 'openhouse' / 'package')
    downloads_release(tmp_path, 'openhouse-built', 1000, {'version': '1.2.3-1a2b3c4'})
    newer = downloads_release(tmp_path, 'openhouse-new', 9000, {'version': '1.2.9'})
    movie = tmp_path / 'take.mp4'
    movie.touch()
    picked = []
    find = replay.find_lhtool
    monkeypatch.setattr(replay, 'find_lhtool', lambda *a, **k: picked.append(find(*a, **k)) or picked[-1])
    for package in ('cv2', 'playwright', 'playwright.sync_api'):
        monkeypatch.setitem(sys.modules, package, argparse.Namespace())
    monkeypatch.setattr(video, 'tools', lambda _: (None, None))
    monkeypatch.setattr(video, 'probe', lambda *a, **kw: (10, False))
    monkeypatch.setattr(video, 'ranges', lambda *a: (_ for _ in ()).throw(ValueError('stopped by the test')))

    def run(source):
        assert cli.main(['video', str(movie), '--recording', str(source), '--out', str(tmp_path / 'export'),
                         '--video-start', '2026-01-01 00:00:00']) == 1
        return capsys.readouterr().out

    # The zip names 1.2.5: ranked as preflight ranks it, and the driver is not read.
    driver = replay.live_driver_build
    monkeypatch.setattr(replay, 'live_driver_build', lambda: pytest.fail('read the driver'))
    out = run(report_zip(tmp_path / 'zip', '1.2.5'))
    assert picked[-1] == newer and 'SteamVR driver' not in out
    # A zip without a version, or a loose recording, guesses from the driver.
    monkeypatch.setattr(replay, 'live_driver_build', driver)
    for source in (report_zip(tmp_path / 'plain', None), loose_recording(tmp_path / 'loose')):
        out = run(source)
        assert picked[-1].parent.parent.name == 'openhouse-built' and GUESS in out
    # A damaged zip is reported later by intake; here it counts as no version.
    damaged = tmp_path / 'damaged.zip'
    damaged.write_bytes(b'not a zip')
    assert replay.source_build(damaged) == replay.Build()
    expected = replay.Build('1.2.5', '1a2b3c4', True)
    assert replay.source_build(report_zip(tmp_path / 'v', '1.2.5-1a2b3c4-dirty')) == expected
    assert installed.is_file()


def test_video_without_any_tool_names_the_driver(replay, tmp_path, monkeypatch, capsys):
    import argparse
    import sys
    from walkthrough import cli, video

    steamvr(tmp_path, '1.2.3-1a2b3c4')
    movie = tmp_path / 'take.mp4'
    movie.touch()
    for package in ('cv2', 'playwright', 'playwright.sync_api'):
        monkeypatch.setitem(sys.modules, package, argparse.Namespace())
    monkeypatch.setattr(video, 'tools', lambda _: (None, None))
    monkeypatch.setattr(video, 'probe', lambda *a, **kw: (10, False))
    assert cli.main(['video', str(movie), '--recording', str(loose_recording(tmp_path / 'v')),
                     '--out', str(tmp_path / 'export'), '--video-start', '2026-01-01 00:00:00']) == 1
    assert capsys.readouterr().err == f'walkthrough: {NO_TOOL}\n'


# The Overview's words

def test_overview_shows_driver_and_match(app_module, replay, tmp_path):
    steamvr(tmp_path, '1.2.3-1a2b3c4')
    app = app_module.App(tmp_path / 'reports', tmp_path / 'scratch')
    app.refresh_tool()
    assert app.tool_info.startswith('Replay tool: lhtool.exe was not found: extract the openhouse Windows release zip in Downloads.') and app.driver_info == APP_NO_TOOL
    built = downloads_release(tmp_path, 'openhouse-built', 1000, {'version': '1.2.3-1a2b3c4'})
    app.refresh_tool()
    assert app.tool_path == built
    assert app.driver_info == 'Your SteamVR driver is 1.2.3 (1a2b3c4). This lhtool is from that build.'
    other = tool_at(tmp_path / 'chosen', {'version': '1.2.4-5e6f7a8'})
    app.choose_lhtool(other)
    settle_tool(app)
    assert app.driver_info == ('Your SteamVR driver is 1.2.3 (1a2b3c4). This lhtool is not from that build. '
                               f'The automatic search would use lhtool 1.2.3 (1a2b3c4) at {built}, built with it. '
                               'Choose Search for lhtool automatically to use it.')
    hidden = app_module.App(tmp_path / 'reports', tmp_path / 'scratch', anonymize=True)
    hidden.refresh_tool()
    assert hidden.driver_info == 'Your SteamVR driver is 1.2.3. This lhtool is from that build.'
    (tmp_path / 'local' / 'openvr' / 'openvrpaths.vrpath').unlink()
    app.forget_lhtool()
    settle_tool(app)
    assert app.driver_info is None


def test_overview_renders_the_driver_line(replay, tmp_path, monkeypatch):
    pytest.importorskip('imgui_bundle')
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    monkeypatch.setattr(Path, 'home', classmethod(lambda cls: tmp_path / 'home'))
    from imgui_bundle import imgui
    from walkthrough.app import main as main_module
    from walkthrough.app.demo import make_result

    app = main_module.App(tmp_path, tmp_path)
    app.load(make_result(tmp_path))
    app.tool_info = 'Replay tool (found): lhtool 1.2.3'
    shown = []
    text_wrapped = imgui.text_wrapped
    monkeypatch.setattr(imgui, 'text_wrapped', lambda text: (shown.append(text), text_wrapped(text)))
    for info in (NO_MATCH, NO_VERSION, 'Your SteamVR driver is 1.2.3 (1a2b3c4). This lhtool is from that build.'):
        app.driver_info = info
        main_module._run_window(app, smoke=True)
        assert info in shown


# OPENHOUSE_HOME: where a side-loaded build's lhtool lives

@pytest.mark.parametrize('metadata', ['build-json', 'version-txt'])
def test_openhouse_home_layout_is_read_first(replay, tmp_path, monkeypatch, metadata):
    steamvr(tmp_path, '1.2.3-1a2b3c4-dirty')
    downloads_release(tmp_path, 'openhouse-new', 9000, {'version': '1.2.9'})
    tool_at(tmp_path / 'local' / 'openhouse' / 'package')
    home = tmp_path / 'my build'
    if metadata == 'build-json':
        tool = tool_at(home, {'version': '1.2.3-1a2b3c4-dirty'})
    else:
        tool = tool_at(home, version_txt='1.2.3-1a2b3c4-dirty\n')
    monkeypatch.setenv('OPENHOUSE_HOME', str(home))
    assert replay._lhtool_candidates()[0] == (tool.resolve(), False)
    used, stages = stages_for(replay, tmp_path, loose_recording(tmp_path))
    assert used == tool.resolve()
    assert 'Your SteamVR driver is 1.2.3 (1a2b3c4, modified). This lhtool is from that build.' in stages


# Nothing private in anonymous text

def test_anonymous_driver_text_has_versions_only(app_module, replay, tmp_path):
    from walkthrough import anonymize

    steamvr(tmp_path, '1.2.3-1a2b3c4-dirty')
    chosen = tool_at(tmp_path / 'chosen', {'version': '1.2.3-5e6f7a8'})
    built = downloads_release(tmp_path, 'openhouse-built', 1000, {'version': '1.2.3-1a2b3c4-dirty'})
    texts = []
    for tool, remembered in ((None, False), (chosen, False), (chosen, True)):
        _, stages = stages_for(replay, tmp_path, loose_recording(tmp_path / f'r{len(texts)}'), tool,
                               anonymize=True, remembered=remembered)
        texts.extend(stages)
    built.unlink()
    with pytest.raises(replay.InputError) as failure:
        stages_for(replay, tmp_path, loose_recording(tmp_path / 'none'), anonymize=True)
    texts.append(str(failure.value))
    for selected in (None, chosen):
        app = app_module.App(tmp_path / 'reports', tmp_path / 'scratch', anonymize=True)
        app.lhtool = selected
        app.refresh_tool()
        texts.extend([app.tool_info, app.driver_info])
    driver_texts = [text for text in texts if 'SteamVR driver' in text]
    assert len(driver_texts) >= 6
    for text in texts:
        assert '1a2b3c4' not in text and '5e6f7a8' not in text and str(tmp_path) not in text
        assert 'steam' not in text.lower().replace('steamvr', '') and not anonymize.SERIAL.search(text)
        assert not re.search(r'[A-Za-z]:\\', text)


def test_mcp_wording_for_the_driver_help(replay):
    pytest.importorskip('mcp.server.mcpserver')
    from walkthrough import mcp_server

    for text in (NO_MATCH, NO_TOOL, NO_VERSION):
        worded = mcp_server._wording(text.replace(' (1a2b3c4)', ''), 'preflight')
        assert 'Choose replay tool' not in worded and 'OPENHOUSE_HOME' not in worded and '\\' not in worded
        assert mcp_server._public(worded)
    worded = mcp_server._wording(NO_MATCH.replace(' (1a2b3c4)', ''), 'preflight')
    assert worded.endswith('restart it with --lhtool set to the lhtool.exe built with it, with the BUILD.json or '
                           'VERSION.txt from that build beside it.')


@pytest.mark.parametrize('origin', ['found', 'selected'])
def test_unversioned_tool_might_be_the_build(replay, tmp_path, origin):
    # A tool without a version file in the search could be the one built with the driver. The note must not
    # say that none from that build exists.
    steamvr(tmp_path, '1.2.3-1a2b3c4')
    other = downloads_release(tmp_path, 'openhouse-other', 2000, {'version': '1.2.9-5e6f7a8'})
    tool_at(tmp_path / 'local' / 'openhouse' / 'package')  # installed, no version file
    driver = replay.live_driver_build()
    note = replay.driver_note(other, driver, origin=origin)
    assert 'No lhtool.exe from that build was found' not in note
    assert 'without a version file' in note and note.endswith(replay.DRIVER_HELP)


@pytest.mark.parametrize('origin', ['found', 'selected'])
def test_same_version_tool_without_a_commit_might_be_the_build(replay, tmp_path, origin):
    # The right version with no commit in its version file cannot be ruled out, so the note stays uncertain.
    steamvr(tmp_path, '1.2.3-1a2b3c4')
    other = downloads_release(tmp_path, 'openhouse-other', 2000, {'version': '1.2.9-5e6f7a8'})
    downloads_release(tmp_path, 'openhouse-release', 1000, {'version': '1.2.3'})
    driver = replay.live_driver_build()
    note = replay.driver_note(other, driver, origin=origin)
    assert 'No lhtool.exe from that build was found' not in note
    assert 'No lhtool.exe known to be from that build was found' in note and note.endswith(replay.DRIVER_HELP)


def test_first_driver_read_is_off_the_ui_thread(app_module, replay, tmp_path, monkeypatch):
    import threading
    from time import monotonic, sleep

    steamvr(tmp_path, '1.2.3-1a2b3c4')
    read, readers, release = replay.live_driver_build, [], threading.Event()

    def slow():
        readers.append(threading.current_thread())
        release.wait(10)
        return read()

    monkeypatch.setattr(replay, 'live_driver_build', slow)
    app = app_module.App(tmp_path / 'reports', tmp_path / 'scratch')
    app.start_tool_check()  # returns while the driver file is still being read
    deadline = monotonic() + 10
    while not readers and monotonic() < deadline:
        sleep(.01)
    assert readers and readers[0] is not threading.main_thread() and app.tool_info is None
    release.set()
    while app.tool_info is None and monotonic() < deadline:
        app.poll()
        sleep(.01)
    assert app.driver_info == APP_NO_TOOL


def test_whole_tool_discovery_runs_off_the_ui_thread(app_module, replay, tmp_path, monkeypatch):
    # The driver read, the tool search and the notes all run on the worker; the UI thread only applies them.
    import threading

    steamvr(tmp_path, '1.2.3-1a2b3c4')
    downloads_release(tmp_path, 'openhouse-built', 1000, {'version': '1.2.3-1a2b3c4'})
    seen = []
    for name in ('live_driver_build', '_lhtool_candidates', 'find_lhtool'):
        original = getattr(replay, name)

        def spy(*args, _original=original, **kwargs):
            seen.append(threading.current_thread())
            return _original(*args, **kwargs)

        monkeypatch.setattr(replay, name, spy)
    app = app_module.App(tmp_path / 'reports', tmp_path / 'scratch')
    app.start_tool_check()
    settle_tool(app)
    assert seen and threading.main_thread() not in seen
    assert app.driver_info == 'Your SteamVR driver is 1.2.3 (1a2b3c4). This lhtool is from that build.'


def test_stale_tool_result_never_overwrites_a_newer_choice(app_module, replay, tmp_path, monkeypatch):
    import threading

    steamvr(tmp_path, '1.2.3-1a2b3c4')
    original, release, finished, calls = replay.live_driver_build, threading.Event(), threading.Event(), []

    def slow():
        calls.append(None)
        if len(calls) > 1:
            return original()
        release.wait(10)  # the first search is still running when the person browses
        try:
            return original()
        finally:
            finished.set()

    monkeypatch.setattr(replay, 'live_driver_build', slow)
    app = app_module.App(tmp_path / 'reports', tmp_path / 'scratch')
    app.start_tool_check()
    chosen = tool_at(tmp_path / 'chosen', {'version': '1.2.4-5e6f7a8'})
    app.choose_lhtool(chosen)
    settle_tool(app)
    assert app.tool_path == chosen
    release.set()
    assert finished.wait(10)
    for _ in range(50):
        app.poll()
        sleep(.01)
    assert app.tool_path == chosen and 'selected' in app.tool_info
