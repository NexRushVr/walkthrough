"""Every report says which lhtool made it and which openhouse version ran live. All names here are invented."""

import json
import shutil
import zipfile

import pytest

from test_cli import run_cli  # noqa: F401
from walkthrough import anonymize, compare, extract, inventory, replay, tool_identity as ti

LOG = '''2026-12-20 10:00:00.100 [INFO] openhouse {old}: liblh session started (live USB)
2026-12-20 10:00:00.200 [INFO] Record every session: recording to C:\\Users\\zq-person/openhouse/recordings/{first}
2026-12-20 11:00:00.100 [INFO] openhouse {new}: liblh session started (live USB)
2026-12-20 11:00:00.200 [INFO] Record every session: recording to C:\\Users\\zq-person/openhouse/recordings/{second}
'''


def body(folder):
    return json.loads((folder / 'body_roles.json').read_bytes())


def release(folder, version, extra=''):
    """A copy of the stand-in lhtool in a release folder of its own."""
    def make(tool):
        folder.mkdir()
        (folder / 'VERSION.txt').write_text(version + '\n')
        copy = folder / tool.name
        copy.write_text(tool.read_text() + extra)
        return copy
    return make


@pytest.fixture
def made(run_cli, tmp_path):  # noqa: F811
    """run(name, version, extra tool text, *options) -> the folder of a finished report, and its tool's file code."""
    run, source, _ = run_cli
    fake = next(source.parent.parent.rglob('*lhtool*.py'))

    def make(name, version='1.0.5-abcdef0', extra='', *options, source=source):
        tool = tmp_path / f'tool-{version}{len(extra)}' / fake.name
        if not tool.exists():
            release(tool.parent, version, extra)(fake)
        assert run(tmp_path / name, *options, source=source, tool=tool) == 0
        return tmp_path / name, extract.sha256(tool)[:8]

    return make, source


def test_report_names_its_replay_tool_also_from_a_saved_analysis(made, monkeypatch, capsys):
    make, _ = made
    first, code = make('first')
    assert body(first)['replay_tool'] == {'version': '1.0.5-abcdef0', 'file': code} and body(first)['live_openhouse'] is None
    assert ti.line(body(first)) == (f'Replay tool of this report: version 1.0.5-abcdef0, file {code}. '
                                    'Which openhouse version ran live is not known.')
    popen = replay.subprocess.Popen
    monkeypatch.setattr(replay.subprocess, 'Popen', lambda *_, **__: pytest.fail('the saved analysis was not used'))
    capsys.readouterr()
    again, _ = make('again')
    assert 'Using saved analysis' in capsys.readouterr().err
    assert body(again)['replay_tool'] == body(first)['replay_tool']
    # Another build of the same version never gets the first one's analysis or name.
    monkeypatch.setattr(replay.subprocess, 'Popen', popen)
    other, changed = make('other', extra='\n# built with other options\n')
    assert changed != code and body(other)['replay_tool'] == {'version': '1.0.5-abcdef0', 'file': changed}
    unknown, code = make('unknown', version='no version')
    assert body(unknown)['replay_tool'] == {'version': None, 'file': code}
    assert ti.line(body(unknown)).startswith(f'Replay tool of this report: version unknown, file {code}. ')


@pytest.mark.parametrize('zipped', [True, False])
def test_live_version_from_the_log_that_names_the_recording(made, tmp_path, zipped):
    make, source = made
    log = LOG.format(old='1.0.4', new='1.0.5-1234567', first='recording-other.lhraw', second=source.name)
    if zipped:
        packed = tmp_path / 'report.zip'
        with zipfile.ZipFile(packed, 'w') as archive:
            archive.write(source, f'recording/{source.name}')
            archive.write(source.with_name('roommap.json'), 'config/roommap.json')
            archive.writestr('info.txt', 'openhouse 1.0.6\n')  # installed when the report was saved
            archive.writestr('logs/openhouse.txt', log)
        source = packed
    else:
        home = tmp_path / 'openhouse'
        shutil.copytree(source.parent, home / 'recordings')
        (home / 'logs').mkdir()
        (home / 'logs' / 'openhouse.previous.txt').write_text(log)
        source = home / 'recordings' / source.name
    report, code = make('report', source=source)
    assert body(report)['live_openhouse'] == '1.0.5-1234567'
    assert ti.line(body(report)) == (f'Replay tool of this report: version 1.0.5-abcdef0, file {code}. '
                                     'Running live: openhouse 1.0.5-1234567.')


def test_a_zip_saved_after_an_update_does_not_name_the_new_version(made, tmp_path, monkeypatch):
    make, source = made
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))
    old, new = (LOG.format(old=version, new=version, first=first, second='x.lhraw')
                for version, first in (('1.0.4', source.name), ('1.0.5', 'y.lhraw')))

    def line(name, **logs):
        packed = tmp_path / f'{name}.zip'
        with zipfile.ZipFile(packed, 'w') as archive:
            archive.write(source, f'recording/{source.name}')
            archive.write(source.with_name('roommap.json'), 'config/roommap.json')
            archive.writestr('info.txt', 'openhouse 1.0.5\n')
            for log, text in logs.items():
                archive.writestr(f'logs/openhouse{log}.txt', text)
        report, _ = make(name, source=packed)
        return body(report)['live_openhouse'], ti.line(body(report)).partition('. ')[2]

    assert line('previous', **{'': new, '.previous': old}) == ('1.0.4', 'Running live: openhouse 1.0.4.')
    assert line('unnamed', **{'': new}) == (
        None, 'Which openhouse version ran live is not known. The bug report was saved with openhouse 1.0.5.')


def inputs(tmp_path, log=None, info=None):
    recording = tmp_path / 'intake' / 'recording-1.lhraw'
    recording.parent.mkdir(exist_ok=True)
    paths = {}
    for field, text in (('openhouse_log', log), ('info', info)):
        if text is not None:
            paths[field] = recording.with_name(field)
            paths[field].write_text(text)
    return replay.Inputs(recording, recording, **paths)


def test_live_version_is_never_guessed(tmp_path, monkeypatch):
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))
    names = dict(old='1.0.4', new='1.0.5')
    assert ti.live(inputs(tmp_path, LOG.format(**names, first='recording-1.lhraw', second='recording-2.lhraw'))) == '1.0.4'
    absent = LOG.format(**names, first='recording-2.lhraw', second='recording-3.lhraw')
    assert ti.live(inputs(tmp_path, absent)) is None
    assert ti.live(inputs(tmp_path, absent, 'openhouse 1.0.3\n')) is None  # that version saved the zip
    # Another recording whose longer name ends the same way.
    longer = LOG.format(**names, first='second-recording-1.lhraw', second='recording-1.lhraw')
    assert ti.live(inputs(tmp_path, longer)) == '1.0.5'
    assert ti.live(inputs(tmp_path, longer.replace('/recording-1.lhraw', '\\recording-1.lhraw'))) == '1.0.5'


def test_openhouses_own_log_folder_names_a_recording_that_was_moved(tmp_path, monkeypatch):
    logs = tmp_path / 'local' / 'openhouse' / 'logs'
    logs.mkdir(parents=True)
    (logs / 'openhouse.txt').write_text(LOG.format(old='1.0.4', new='1.0.5', first='x.lhraw', second='recording-1.lhraw'))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))
    assert ti.live(inputs(tmp_path)) == '1.0.5'


def test_the_file_beside_the_tool_only_adds_its_build(tmp_path, monkeypatch):
    tool = tmp_path / 'lhtool.exe'
    tool.write_bytes(b'x')
    for inside, beside, version in ((None, '1.0.5-abcdef0', '1.0.5-abcdef0'), ('1.0.5', '1.0.5-abcdef0-dirty', '1.0.5-abcdef0-dirty'),
                                    ('1.0.5', '1.0.5', '1.0.5'), ('1.0.4', '1.0.5-abcdef0', '1.0.4'), ('1.0.4', '', '1.0.4')):
        tool.with_name('VERSION.txt').write_text(beside)
        monkeypatch.setattr(ti, 'file_version', lambda _: inside)
        assert ti.tool(tool, 'a' * 64) == {'version': version, 'file': 'a' * 8}


def test_an_anonymous_report_keeps_only_the_versions(made, tmp_path):
    make, source = made
    home = tmp_path / 'openhouse'
    shutil.copytree(source.parent, home / 'recordings')
    (home / 'logs').mkdir()
    (home / 'logs' / 'openhouse.txt').write_text(
        LOG.format(old='1.0.4', new='1.0.5-1234567', first='x', second=source.name))
    source = home / 'recordings' / source.name
    private, code = make('private', source=source)
    shared, _ = make('shared', '1.0.5-abcdef0', '', '--anonymize', source=source)
    copy = tmp_path / 'copy'
    shutil.copytree(private, copy)
    anonymize.apply(copy, {}, shared_recording='Shared session')  # as Share and the MCP reads do
    for folder in (shared, copy):
        assert body(folder)['replay_tool'] == {'version': '1.0.5, own build'}
        assert body(folder)['live_openhouse'] == '1.0.5, own build'
        assert ti.line(body(folder)) == ('Replay tool of this report: version 1.0.5, own build. '
                                         'Running live: openhouse 1.0.5, own build.')
        assert inventory.report_set(folder, stamps=True)
    for folder in (private, shared, copy):
        for page in folder.iterdir():
            text = page.read_text(encoding='utf-8')
            assert 'SOMEONE' not in text and 'lhtool.' not in text and str(tmp_path) not in text
            assert folder == private or not any(own in text for own in ('1234567', 'abcdef0', code))


@pytest.mark.parametrize('kept', [None, 'text', [], {}, {'file': 'C:\\Users'}, {'file': 'a' * 64}])
def test_older_or_edited_reports_have_no_line(kept):
    data = {'replay_tool': kept, 'live_openhouse': '1.0.5'}
    assert ti.said(data) is None and ti.line(data) is None and ti.line({}) is None
    ti.share(data)
    assert data == {'replay_tool': None, 'live_openhouse': '1.0.5'}
    odd = {'replay_tool': {'version': 'SOMEONE', 'file': 'abcdef01', 'path': 'x'}, 'live_openhouse': 'SOMEONE'}
    ti.share(odd)
    assert odd == {'replay_tool': {'version': None}, 'live_openhouse': None}
    old = {}
    ti.share(old)
    assert old == {}


@pytest.mark.parametrize('version, shared', [
    ('1.0.5', '1.0.5'), ('1.0.5-c0ffee1', '1.0.5, own build'), ('1.0.5-c0ffee1-dirty', '1.0.5, own build'),
    ('1.0.5-dirty', '1.0.5, own build'), ('1.0.5, own build', '1.0.5, own build'), (None, None)])
def test_a_shared_copy_says_own_build_instead_of_the_build(version, shared):
    data = {'replay_tool': dict(version=version, file='c0ffee12'), 'live_openhouse': version}
    ti.share(data)
    assert data == {'replay_tool': dict(version=shared), 'live_openhouse': shared}
    ti.share(data)  # a copy of a copy
    assert data == {'replay_tool': dict(version=shared), 'live_openhouse': shared}


def named(version, code):
    return {'replay_tool': dict(version=version, file=code * 8)}


def shared(version):
    return {'replay_tool': dict(version=version), 'anonymized': True}


def test_what_differs_between_two_tools():
    old, new, twin = named('1.0.4', 'a'), named('1.0.5', 'b'), named('1.0.5', 'c')
    assert ti.differ(old, old) is ti.differ(old, {}) is ti.differ({}, {}) is None
    assert ti.differ(old, new) == (
        'Two different replay tools made these reports: version 1.0.4 and version 1.0.5. '
        'The difference can come from the tools. Open both recordings again with the same replay tool.')
    assert ti.differ(new, twin) == (
        'Two different replay tools made these reports. Both files say version 1.0.5, but they are different files. '
        'They can hold different code, or the same code built with other options. '
        'The difference can come from the tools. Open both recordings again with the same replay tool.')
    assert 'version 1.0.4 and an unknown version.' in ti.differ(old, named(None, 'd'))
    assert ti.differ(named(None, 'd'), named(None, 'e')).count('unknown version') == 2
    # A comparison can be shared as well, so it names no commit and no file code.
    own, second = named('1.0.5-c0ffee1', 'd'), named('1.0.5-1234567', 'e')
    assert 'Both files say version 1.0.5, own build, but they are different files.' in ti.differ(own, second)
    assert 'version 1.0.5, own build and version 1.0.5.' in ti.differ(own, new)
    assert not any(code in ti.differ(own, side) for side in (second, new, named(None, 'f')) for code in ('c0ffee1', 'dddd', 'ffff'))


def test_shared_copies_say_what_they_no_longer_know():
    cannot = ('We cannot verify that the same replay tool made both reports. Both say version 1.0.5, but a shared copy does '
              'not keep the file code. Compare the private originals.')
    assert ti.differ(shared('1.0.5'), shared('1.0.5')) == ti.differ(shared('1.0.5'), named('1.0.5', 'b')) == cannot
    assert 'Both say version 1.0.5, own build, but' in ti.differ(shared('1.0.5, own build'), named('1.0.5-c0ffee1', 'd'))
    assert ti.differ(shared('1.0.4'), shared('1.0.5')).startswith(ti.TWO_TOOLS + ': version 1.0.4 and version 1.0.5.')
    for other in (shared(None), shared('1.0.5'), named('1.0.5', 'b')):
        assert ti.differ(shared(None), other) == ti.NOT_KNOWN.format(why=ti.NO_VERSION)
    assert ti.differ(shared('1.0.5'), {}) is None


def test_a_comparison_of_two_tools_is_not_comparable(made):
    make, _ = made
    old, new = make('old', '1.0.4')[0], make('new', '1.0.5', '\n# newer\n')[0]
    sides = [inventory.report_set(folder) for folder in (old, new, old)]
    device = next(iter(sides[0][0]['devices']))
    said = ti.differ(sides[0][0], sides[1][0])
    result = compare.analyze(sides[0], sides[1], [f'A:{device}=B:{device}'])
    assert said in result['summary']['caveats'] and result['verdict'] == 'inconclusive' and said in compare.render(result)
    result = compare.analyze(sides[0], sides[2], [f'A:{device}=B:{device}'])
    assert not any('replay tool' in line for line in result['summary']['caveats'])
    for body, *_ in (sides[0], sides[2]):
        ti.share(body)
    result = compare.analyze(sides[0], sides[2], [f'A:{device}=B:{device}'])
    assert ti.NOT_KNOWN.format(why=ti.ONE_VERSION.format(version='1.0.4')) in result['summary']['caveats']


def test_different_live_versions_are_a_warning(made):
    make, _ = made
    report = inventory.report_set(make('report')[0])
    device = next(iter(report[0]['devices']))

    def warned(a, b, **changed):
        sides = [[dict(report[0], live_openhouse=version, **changed), *report[1:]] for version in (a, b)]
        return compare.analyze(*sides, [f'A:{device}=B:{device}'])['warnings']

    differ = ['Recorded builds differ.']
    assert warned('1.0.4', '1.0.5') == warned('1.0.5', '1.0.5-1234567') == differ
    assert warned('1.0.5', '1.0.5') == warned(None, '1.0.5') == warned('1.0.5-1234567', '1.0.5-1234567') == []
    assert warned('1.0.4', '1.0.5-1234567', anonymized=True) == warned('1.0.5', '1.0.5, own build', anonymized=True) == differ
    assert warned('1.0.5', '1.0.5', anonymized=True) == []
    for own in ('1.0.5-1234567', '1.0.5, own build'):  # which of the two builds it was is gone
        assert warned(own, '1.0.5, own build', anonymized=True) == [
            'Both recordings come from an own build of openhouse 1.0.5. A shared copy does not say whether it was the same one.']
