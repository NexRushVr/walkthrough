"""A replay corrects the size of trackers and headsets like the live driver: with SteamVR's own file, copied, and nothing else.

Every SteamVR folder here is a fake in tmp, and every name and factor in it is invented.
"""

import json
from pathlib import Path

import pytest

from fixtures.make_synthetic import DEVICES, replay_inputs
from test_safe_tree import links  # noqa: F401
from walkthrough import cli, driver_log, model_scale, replay, saved

pytestmark = pytest.mark.driver_search
FILE = Path('resources') / 'lighthouse_scale.json'
ONE = b'{"HTC Tracker 1/2": {"scale": 1.0034, "modelPoints": [[0, 0, 0]]}}'
# What lhtool does with the file, as far as a report needs it. It also tries to change what it was given.
TOOL = '''
steamvr = Path(os.environ['STEAMVR_PATH'])
assert steamvr.parent == Path.cwd()
found = sorted(path for path in steamvr.rglob('*') if path.is_file())
for path in found:
    for name, row in json.loads(path.read_text()).items():
        print(json.dumps({'t': 101., 'serial': 'DEVICE', 'event': f"DEVICE: applying scale {row['scale']:.4f} from reference object {name}"}))
    path.write_text('changed by the replay')
Path(KEPT).write_text(json.dumps([path.relative_to(steamvr).as_posix() for path in found]))
'''


@pytest.fixture
def pc(tmp_path, monkeypatch):
    """A PC with a registered SteamVR, a recording and a stand-in lhtool. pc.run(name) makes a report."""
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'local'))
    monkeypatch.setenv('APPDATA', str(tmp_path / 'roaming'))
    monkeypatch.setenv('ProgramFiles(x86)', str(tmp_path / 'programs'))
    monkeypatch.setattr(replay, '_vrserver_running', lambda: False)
    source, tool = replay_inputs(tmp_path / 'source')
    kept = tmp_path / 'given.json'
    tool.write_text(tool.read_text() + TOOL.replace('DEVICE', DEVICES[1]).replace('KEPT', repr(str(kept))))

    class PC:
        steamvr = tmp_path / 'somebody' / 'SteamVR'
        recording, lhtool = source, tool

        def register(self, *runtimes):
            path = tmp_path / 'local' / 'openvr' / 'openvrpaths.vrpath'
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(dict(runtime=[str(root) for root in runtimes], external_drivers=[])))

        def give(self, content, driver='lighthouse', root=None):
            path = (root or self.steamvr) / 'drivers' / driver / FILE
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
            return path

        def given(self):
            """What the last replay found in its SteamVR folder."""
            names = json.loads(kept.read_text())
            kept.unlink()
            return names

        def report(self, name, **options):
            cli.run_all(source, tmp_path / name, lhtool=tool, scratch_dir=tmp_path / 'scratch', **options)
            return tmp_path / name

    pc = PC()
    pc.steamvr.mkdir(parents=True)
    pc.register(pc.steamvr)
    return pc


def section(report):
    return json.loads((report / 'driver_log.json').read_bytes())['replay']


def test_a_replay_gets_a_copy_of_each_correction_file_and_nothing_else(pc, tmp_path):
    first, second = pc.give(ONE), pc.give(b'{"Valve Index HMD": {"scale": 0.999}}', 'htc')
    for name in ('drivers/lighthouse/bin/win64/driver_lighthouse.dll', 'drivers/lighthouse/resources/default.vrsettings',
                 'drivers/null/driver.vrdrivermanifest', 'config/lighthouse/lighthousedb.json', 'lighthouse_scale.json',
                 'drivers/lighthouse_scale.json', 'drivers/htc/lighthouse_scale.json'):
        path = pc.steamvr / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('{}')
    before = {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in pc.steamvr.rglob('*') if path.is_file()}
    report = pc.report('report')
    assert pc.given() == [f'drivers/{driver}/{FILE.as_posix()}' for driver in ('htc', 'lighthouse')]
    # The stand-in overwrote what it was given. The real folder is as it was.
    assert {path: (path.read_bytes(), path.stat().st_mtime_ns) for path in pc.steamvr.rglob('*') if path.is_file()} == before
    assert first.read_bytes() == ONE and second.is_file()
    assert section(report)['model_scale'] == {'available': True, 'used': {'Valve Index HMD': .999, 'HTC Tracker 1/2': 1.0034}}
    assert model_scale.line(section(report)) is None
    assert 'Size corrections' not in (report / 'driver_log.html').read_text(encoding='utf-8')
    assert not list((tmp_path / 'scratch').iterdir())


@pytest.mark.parametrize('problem', ['no SteamVR', 'no file', 'not JSON', 'a list', 'too large', 'a folder', 'bytes'])
def test_without_a_usable_file_the_replay_runs_as_before(pc, monkeypatch, problem):
    if problem == 'no SteamVR':
        pc.register()
    elif problem == 'a folder':
        (pc.steamvr / 'drivers' / 'lighthouse' / FILE).mkdir(parents=True)
    elif problem != 'no file':
        monkeypatch.setattr(model_scale, 'BYTES', 1000)
        pc.give({'not JSON': b'{"Tracker": ', 'a list': b'[1.0034]', 'too large': ONE + b' ' * 1000, 'bytes': b'\xff\xfe\x00'}[problem])
    report = pc.report('report')
    assert pc.given() == []
    assert section(report)['model_scale'] == {'available': False, 'used': {}}
    assert model_scale.line(section(report)) == model_scale.MISSING
    page = (report / 'driver_log.html').read_text(encoding='utf-8')
    assert model_scale.MISSING in page.partition('id="replay"')[2].partition('id="current"')[0]
    assert 'Size corrections' not in (report / 'index.html').read_text(encoding='utf-8')


@pytest.mark.parametrize('level', ['file', 'resources', 'lighthouse', 'drivers'])
def test_a_link_inside_steamvr_is_not_followed(pc, tmp_path, links, level):  # noqa: F811
    elsewhere = tmp_path / 'elsewhere'
    real = pc.give(ONE, root=elsewhere)
    path = pc.steamvr / 'drivers' / 'lighthouse' / FILE
    link = {'file': path, 'resources': path.parent, 'lighthouse': path.parents[1], 'drivers': path.parents[2]}[level]
    link.parent.mkdir(parents=True, exist_ok=True)
    links(elsewhere / link.relative_to(pc.steamvr), link, 'symlink' if level == 'file' else 'junction')
    assert path.read_bytes() == ONE == real.read_bytes()
    assert model_scale.read() == {}


def test_steamvr_is_found_where_openhouse_looks(pc, tmp_path, monkeypatch):
    other, default = tmp_path / 'other', tmp_path / 'programs' / 'Steam' / 'steamapps' / 'common' / 'SteamVR'
    for root, factor in ((pc.steamvr, 1.1), (other, 1.2), (default, 1.3)):
        pc.give(json.dumps({'Tracker': {'scale': factor}}).encode(), root=root)

    def factor():
        files = model_scale.read()
        return json.loads(files['lighthouse'])['Tracker']['scale'] if files else None

    pc.register(tmp_path / 'gone', pc.steamvr, other)
    assert factor() == 1.1
    pc.register()  # a list without SteamVR: the default folder is not a guess to make
    assert factor() is None
    (tmp_path / 'local' / 'openvr' / 'openvrpaths.vrpath').unlink()
    assert factor() == 1.3
    monkeypatch.setenv('STEAMVR_PATH', str(other))
    assert factor() == 1.2
    monkeypatch.setenv('STEAMVR_PATH', str(tmp_path / 'gone'))
    assert factor() is None
    monkeypatch.chdir(tmp_path)
    for refused in ('other', r'\\server\share\SteamVR'):
        monkeypatch.setenv('STEAMVR_PATH', refused)
        assert factor() is None


def test_a_saved_replay_is_only_used_with_the_same_corrections(pc, capsys):
    def fresh(name):
        capsys.readouterr()
        report = pc.report(name, on_progress=lambda stage, _: print(stage))
        said = capsys.readouterr().out
        assert ('Using saved analysis' in said) != ('Replaying recording' in said)
        return 'Replaying recording' in said, section(report)['model_scale']['used']

    assert fresh('without') == (True, {})
    assert fresh('without again') == (False, {})
    path = pc.give(ONE)
    assert fresh('with') == (True, {'HTC Tracker 1/2': 1.0034})
    assert fresh('with again') == (False, {'HTC Tracker 1/2': 1.0034})
    path.write_bytes(ONE.replace(b'1.0034', b'1.0040'))
    assert fresh('changed') == (True, {'HTC Tracker 1/2': 1.004})
    second = pc.give(ONE, 'htc')
    assert fresh('one more') == (True, {'HTC Tracker 1/2': 1.004})  # the last one that the stand-in read
    second.unlink()
    path.write_bytes(ONE)
    assert fresh('back') == (False, {'HTC Tracker 1/2': 1.0034})
    path.unlink()
    assert fresh('gone') == (False, {})


def test_without_corrections_a_saved_replay_keeps_its_name(tmp_path):
    parts = 'a' * 64, 'b' * 64, tmp_path / 'lhtool.exe', 'c' * 64, replay.FULL_OPTIONS, False
    assert saved.replay_key(*parts) == saved.replay_key(*parts, {}) == saved.replay_key(*parts, None)
    named = {saved.replay_key(*parts, files) for files in ({}, dict(lighthouse=ONE), dict(htc=ONE), dict(lighthouse=ONE + b' '))}
    assert len(named) == 4


def test_a_file_that_changes_during_the_replay_belongs_to_the_next_one(pc, monkeypatch):
    path, launch = pc.give(ONE), replay.subprocess.Popen

    def update(*args, **options):
        path.write_bytes(ONE.replace(b'1.0034', b'1.0040'))
        return launch(*args, **options)

    monkeypatch.setattr(replay.subprocess, 'Popen', update)
    assert section(pc.report('during'))['model_scale']['used'] == {'HTC Tracker 1/2': 1.0034}
    monkeypatch.setattr(replay.subprocess, 'Popen', launch)
    assert section(pc.report('after'))['model_scale']['used'] == {'HTC Tracker 1/2': 1.004}
    path.write_bytes(ONE)
    monkeypatch.setattr(replay.subprocess, 'Popen', lambda *_, **__: pytest.fail('the first replay was not saved under its own file'))
    assert section(pc.report('again'))['model_scale']['used'] == {'HTC Tracker 1/2': 1.0034}


def test_a_video_or_a_clip_is_replayed_with_the_corrections_too(pc, tmp_path, monkeypatch):
    # They start a replay without the checks that read the file for a report.
    path, scratch = pc.give(ONE), tmp_path / 'scratch'

    def window():
        result = replay.run(replay.intake(pc.recording), scratch, lhtool=pc.lhtool, video_window=(1., 20.), reuse_replay=True)
        return 'applying scale' in result.stdout.read_text()

    assert window() and pc.given()
    launch = replay.subprocess.Popen
    monkeypatch.setattr(replay.subprocess, 'Popen', lambda *_, **__: pytest.fail('the saved replay was not used'))
    assert window()
    monkeypatch.setattr(replay.subprocess, 'Popen', launch)
    path.unlink()
    assert not window() and pc.given() == []


def test_kept_scratch_still_counts_as_complete(pc, tmp_path, capsys):
    from walkthrough import inventory

    pc.give(ONE)
    pc.lhtool.write_text(pc.lhtool.read_text().replace("path.write_text('changed by the replay')", 'pass'))
    pc.report('report', keep_scratch=True)
    assert 'Could not verify retained scratch' not in capsys.readouterr().err
    kept, = (tmp_path / 'scratch').iterdir()
    assert (kept / inventory.MANIFEST).is_file()


@pytest.mark.parametrize('anonymous', [False, True])
def test_a_report_keeps_names_and_factors_but_no_path(pc, tmp_path, anonymous):
    names = (r'C:\Data\somebody\model', '/home/somebody/model', 'the one of somebody LHR-AAAA0001', 'left foot of somebody',
             'AAAA0001', 'HTC Tracker 1/2')
    pc.give(json.dumps({name: {'scale': 1.0034} for name in names}).encode())
    report = pc.report('report', anonymize=anonymous)
    assert section(report)['model_scale'] == {'available': True, 'used': {model_scale.OTHER: 1.0034, 'HTC Tracker 1/2': 1.0034}}
    for path in report.iterdir():
        text = path.read_text(encoding='utf-8')
        assert 'somebody' not in text and 'AAAA0001' not in text


def test_an_lhtool_that_does_not_know_the_file_works_as_before(pc):
    pc.give(ONE)
    text = pc.lhtool.read_text()
    pc.lhtool.write_text(text[:text.index("steamvr = Path(")])
    kept = section(pc.report('report'))
    assert kept['model_scale'] == {'available': True, 'used': {}} and model_scale.line(kept) is None


def test_a_comparison_says_when_only_one_report_has_corrections(pc):
    from walkthrough import compare, inventory

    without, again = pc.report('without'), pc.report('without again')
    pc.give(ONE)
    reports = [inventory.report_set(folder) for folder in (without, again, pc.report('with'), pc.report('with again'))]
    device = next(iter(reports[0][0]['devices']))

    def warned(a, b):
        result = compare.analyze(reports[a], reports[b], [f'A:{device}=B:{device}'])
        assert all(line in compare.render(result).replace('&#x27;', "'") for line in result['warnings'])
        return result['warnings']

    assert warned(0, 2) == [model_scale.ONE_SIDE.format(side='B')] and warned(3, 1) == [model_scale.ONE_SIDE.format(side='A')]
    assert warned(0, 1) == warned(2, 3) == []
    del reports[0][4]['replay']['model_scale']  # a report from before beta 13: made without
    assert warned(0, 2) == [model_scale.ONE_SIDE.format(side='B')] and warned(0, 1) == []
    reports[2][4]['replay']['model_scale']['used'] = {}  # no device of a known model, or an lhtool from before the file
    assert warned(2, 3) == warned(0, 2) == []


def test_reports_without_a_replay_of_their_own_say_nothing():
    assert model_scale.line(None) is model_scale.line({}) is model_scale.line(driver_log.breakdown([])) is None
