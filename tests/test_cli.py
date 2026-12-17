from html import escape
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import zipfile

import pytest

from fixtures.make_synthetic import replay_inputs


PAGES = ('body_roles.html', 'loss_map.html', 'occlusion_map.html', 'room3d.html',
         'light_planes.html', 'driver_log.html')


class Page(HTMLParser):
    def __init__(self, path):
        super().__init__()
        self.tags = set()
        self.links = []
        self.feed(path.read_text(encoding='utf-8'))
        self.close()

    def handle_starttag(self, tag, attrs):
        self.tags.add(tag)
        if tag == 'a':
            self.links.append(dict(attrs).get('href'))


@pytest.fixture
def run_cli(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1]))
    from walkthrough import cli, replay

    scratch = tmp_path / 'temp'
    scratch.mkdir()
    for name in ('TEMP', 'TMP', 'TMPDIR'):
        monkeypatch.setenv(name, str(scratch))
    monkeypatch.setattr(cli, 'gettempdir', lambda: str(scratch))
    monkeypatch.setattr(replay, '_vrserver_running', lambda: False)
    monkeypatch.setenv('APPDATA', str(tmp_path / 'unused-roaming'))
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'unused-local'))
    recording, fake = replay_inputs(tmp_path / 'source')

    def run(out, *extra, source=recording):
        return cli.main(['run', str(source), '--lhtool', str(fake), '--out', str(out), *extra])

    return run, recording, scratch


def test_run_synthetic_end_to_end(run_cli, tmp_path):
    run, _, scratch = run_cli
    out = tmp_path / 'report'
    assert run(out) == 0
    assert {page.name for page in out.glob('*.html')} == {'index.html', *PAGES}
    assert Page(out / 'index.html').links == list(PAGES)
    for name in ('index.html', *PAGES):
        assert {'html', 'title', 'body'} <= Page(out / name).tags
    room = (out / 'room3d.html').read_text(encoding='utf-8')
    payload = json.loads(re.search(r'<script id="room-data" type="application/json">(.*?)</script>', room, re.S)[1])
    assert payload['missing'] == []
    assert len(payload['bases']) == 1
    assert payload['paths'][0]['samples'] > 0
    assert not list(scratch.iterdir())


def use_saved_room(recording, tmp_path, monkeypatch):
    roaming = tmp_path / 'saved-roaming'
    monkeypatch.setenv('APPDATA', str(roaming))
    saved = roaming / 'lh' / 'roommap.json'
    saved.parent.mkdir(parents=True)
    recording.with_name('roommap.json').rename(saved)
    return saved


def test_run_with_saved_room_fallback(run_cli, tmp_path, monkeypatch):
    from walkthrough import replay

    run, recording, _ = run_cli
    saved = use_saved_room(recording, tmp_path, monkeypatch)
    original_room = saved.read_bytes()
    out = tmp_path / 'report'

    assert run(out) == 0
    assert f'<p class="warn">{escape(replay.SAVED_ROOM_NOTE)}</p>' in (out / 'index.html').read_text(encoding='utf-8')
    assert saved.read_bytes() == original_room
    assert not recording.with_name('roommap.json').exists()


def test_run_result_carries_room_note(run_cli, tmp_path, monkeypatch):
    from walkthrough import cli, replay

    _, recording, _ = run_cli
    use_saved_room(recording, tmp_path, monkeypatch)
    result = cli.run_all(recording, tmp_path / 'report', anonymize=True,
                         lhtool=recording.with_name('fake_lhtool.py'))

    assert result.room_note == replay.SAVED_ROOM_NOTE
    assert f'<p class="warn">{escape(replay.SAVED_ROOM_NOTE)}</p>' in result.index.read_text(encoding='utf-8')


def test_deterministic(run_cli, tmp_path):
    run, _, _ = run_cli
    first, second = tmp_path / 'first', tmp_path / 'second'
    assert run(first, '--anonymize') == run(second, '--anonymize') == 0
    assert {file.name: file.read_bytes() for file in first.iterdir()} == {
        file.name: file.read_bytes() for file in second.iterdir()
    }


def test_zip_run_keeps_scratch(run_cli, tmp_path):
    run, recording, scratch = run_cli
    archive = tmp_path / 'bug-report.zip'
    with zipfile.ZipFile(archive, 'w') as bundle:
        bundle.write(recording, 'recording/' + recording.name)
        bundle.write(recording.with_suffix('.driver.jsonl.gz'), 'recording/' + recording.with_suffix('.driver.jsonl.gz').name)
        bundle.write(recording.with_name('roommap.json'), 'config/roommap.json')
    out = tmp_path / 'report'
    assert run(out, '--keep-scratch', source=archive) == 0
    assert Page(out / 'index.html').links == list(PAGES)
    assert len(list(scratch.rglob('cache.npz'))) == 1
    assert len(list(scratch.rglob('trace.jsonl'))) == 1


def test_room_guard_leaves_no_pages(run_cli, tmp_path, monkeypatch, capsys):
    run, _, _ = run_cli
    from walkthrough import replay

    snapshots = iter(({}, {'roommap.json': 'changed'}))
    monkeypatch.setattr(replay, '_room_snapshot', lambda _: next(snapshots))
    out = tmp_path / 'report'
    assert run(out) == 1
    assert 'changed during the replay: stop and check' in capsys.readouterr().err
    assert not out.exists()
