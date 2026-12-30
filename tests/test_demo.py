import json
from time import monotonic, sleep

import pytest

from walkthrough import anonymize, cli, demo, replay


@pytest.fixture(scope='module')
def reports(tmp_path_factory, isolated):
    root = tmp_path_factory.mktemp('synthetic')
    with isolated(root):
        return demo.run(root / 'report', scratch_dir=root)


def test_synthetic_reports(reports):
    assert reports.synthetic
    assert {file.name for file in reports.out.iterdir()} == set(cli.OUTPUT_FILES)
    body, radio, optical = (json.loads((reports.out / name).read_bytes())
                            for name in ('body_roles.json', 'loss_map.json', 'occlusion_map.json'))
    assert {row['guess'] for row in body['devices'].values()} == {
        'head', 'left hand', 'right hand', 'waist', 'chest', 'left elbow', 'right elbow',
        'left knee', 'right knee', 'left foot', 'right foot',
    }
    assert all(row['evidence']['pose_s'] == (296 if row['guess'] == 'right foot' else 300)
               for row in body['devices'].values())
    assert len(radio['devices']) == 10
    assert 'simulated route' in radio['position_note']
    assert radio['devices']['Tracker 11']['mapped_missing'] == 9509
    assert len(radio['doorman_receivers']) == 2
    for row in radio['devices'].values():
        assert row['receiver'] and row['radio_exchange']
        assert any(hot and x in range(2, 8) and z in range(-6, 0) for x, z, _, _, hot in row['floor_cells'])
    assert len(optical['bases']) == 4
    assert all(base['lit_voxels'] > 0 for base in optical['bases'].values())
    shadowed = optical['bases']['Base ch 1']
    assert shadowed['shadow_voxels'] > 20
    assert any(block['confidence'] == 'probable' and block['shadow_rays'] >= 8
               and all(lo <= x <= hi for lo, x, hi in zip(demo.BLOCK_LOW, block['xyz_m'], demo.BLOCK_HIGH))
               for block in shadowed['blockers'])
    room = json.loads(anonymize.ROOM_DATA.search((reports.out / 'room3d.html').read_text(encoding='utf-8'))[2])
    assert room['duration'] == 300
    assert len(room['paths']) == 11
    foot = next(path for path in room['paths'] if path['id'] == 'Tracker 11')
    assert foot['samples'] == 2960 and len(foot['segments']) == 2
    assert {signal['id'] for signal in room['radio']['signals']} == {'samples', 'exchanges'}
    assert {signal['label'] for signal in room['radio']['signals']} == {
        'Missing motion samples', 'Failed radio exchanges'}
    assert room['reflections']['hits']
    assert room['reflections']['aligned'] is True and room['reflections']['complete'] is True


def test_planted_loss_and_control(reports):
    from test_cli import check_links

    check_links(reports.out)
    driver = json.loads((reports.out / 'driver_log.json').read_bytes())
    loss, = driver['replay']['losses']
    assert (loss['device'], loss['recording_s'], loss['duration_s']) == ('Tracker 11', 120., 4.)
    assert loss['recorded_sweeps'] == 451
    assert not {'missing', 'expected'} & loss.keys()
    assert 'expected motion' not in (reports.out / 'driver_log.html').read_text(encoding='utf-8')
    assert driver['current']['light_windows'][0]['most_light_unused']
    assert driver['current']['rejections']['parsed'] == driver['current']['rejections']['raw'] == 1
    planes = json.loads((reports.out / 'light_planes.json').read_bytes())
    assert [(p['device'], p['base'], p['verdict']) for p in planes['pairs']] == [
        ('Tracker 10', 'Base ch 1', 'no_finding'), ('Tracker 11', 'Base ch 1', 'plane_split')]
    html = reports.index.read_text(encoding='utf-8')
    assert html.index('Your right foot lost tracking for 4 seconds.') < html.index('<nav')
    assert 'Live log +0:10.00' in html and 'Recording 2:00.00' in html and 'left foot, confirmed' in html
    assert 'right foot, confirmed' in html and 'We counted 451 laser passes during the gap' in html
    assert all(text in html for text in ('Problem', 'What this means', 'What to try', 'See last known spot',
                                          'timeline.html#clip-', '<details><summary>Expert'))
    assert 'expected motion' not in html and 'receiving light' not in html


def test_anonymous_report_comparison_guidance(reports):
    html = reports.index.read_text(encoding='utf-8')
    assert 'without --anonymize' in html and 'original recordings' in html
    assert 'Did my change help?' not in html


def test_anonymous_app_comparison_guidance(tmp_path, monkeypatch):
    pytest.importorskip('imgui_bundle')
    from imgui_bundle import imgui
    from test_app_safety import frames
    from walkthrough.app.main import App

    app = App(tmp_path, tmp_path, anonymize=True)
    lines, wrapped = [], imgui.text_wrapped

    def observe(line):
        lines.append(line)
        wrapped(line)

    monkeypatch.setattr(imgui, 'text_wrapped', observe)
    with frames(app) as render:
        for tab in ('Home', 'Sessions'):
            lines.clear()
            app.advanced = tab == 'Sessions'
            app.navigate(tab)
            render()
            assert not app.draw_failures and app.sessions is None
            assert any('turn off Hide device IDs and locations' in line and 'original recordings' in line for line in lines)


def test_demo_cli_is_deterministic_and_local(reports, tmp_path, monkeypatch):
    def unexpected_replay(*args, **kwargs):
        pytest.fail('The demo should never start a replay')

    monkeypatch.setattr(replay, 'run', unexpected_replay)
    monkeypatch.setattr(demo, 'gettempdir', lambda: tmp_path)
    out = tmp_path / 'second'
    arguments = ['demo', '--out', str(out)]
    assert cli.main(arguments) == 0
    for name in cli.OUTPUT_FILES:
        actual = (out / name).read_bytes()
        assert actual == (reports.out / name).read_bytes()
        text = actual.decode('utf-8')
        assert demo.LABEL in text and not anonymize.SERIAL.search(text)
    assert cli.main(arguments) == 1


def test_demo_cancel_during_generation(tmp_path):
    events = []
    out = tmp_path / 'report'
    with pytest.raises(replay.RunCancelled):
        demo.run(out, lambda label, _: events.append(label), lambda: bool(events), scratch_dir=tmp_path)
    assert events == ['Generating synthetic tracking data']
    assert not out.exists()


def test_app_demo_worker_and_share(tmp_path, monkeypatch):
    pytest.importorskip('imgui_bundle')
    pytest.importorskip('websocket')
    from walkthrough.app import share
    from walkthrough.app.main import App

    app = App(tmp_path / 'reports', tmp_path)
    app.start_demo()
    deadline = monotonic() + 30
    while app.busy and monotonic() < deadline:
        app.poll()
        sleep(.01)
    if app.busy:
        app.cancel.set()
        app.worker.join()
        pytest.fail('Demo worker did not complete')
    assert not app.error, app.status
    assert app.data.body['recording'] == demo.LABEL
    assert app.result.synthetic and app.fraction == 1.
    monkeypatch.setattr(share, 'find_edge', lambda: None)
    exported = share.export(app.result, tmp_path / 'shared', tmp_path)
    for name in share.HTML:
        assert (exported.out / name).read_bytes() == (app.result.out / name).read_bytes()
