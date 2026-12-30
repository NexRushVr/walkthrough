"""A readable report can still be the wrong answer for this open."""
import json
import os

import pytest

pytest.importorskip('imgui_bundle')

from fixtures.make_synthetic import DEVICES
from test_reopen import opened, session
from test_app_safety import wait
from walkthrough import catalog, report, saved
from walkthrough.app import reopen
from walkthrough.app.sessions import Sessions


@pytest.mark.parametrize('action', ['cancel', 'clear'])
def test_before_publication(session, monkeypatch, action):
    app, source = session
    prepare = reopen.Pages.prepare

    def interrupt(*args):
        write = prepare(*args)
        assert write and not list(saved.location().glob('*/answer.json'))
        if action == 'clear':
            assert saved.clear()
        else:
            app._cancel_job()
        return write

    monkeypatch.setattr(reopen.Pages, 'prepare', interrupt)
    app.start_recording(source)
    wait(app)
    assert app.status == ('Cancelled' if action == 'cancel' else 'Reports ready')
    assert not list(saved.location().glob('*/answer.json'))


@pytest.mark.parametrize('damage', ['short page', 'future', 'headline', 'wrong mode', 'changed data', 'missing', 'moved'])
def test_bad_answer_never_previewed(session, monkeypatch, damage):
    app, source = session
    first = opened(app, source)
    record, = saved.location().glob('*/answer.json')
    page = app.result.index
    if damage == 'wrong mode':
        app.anonymize = True
        first = opened(app, source)
        target, = (p for p in saved.location().glob('*/answer.json') if p != record)
        target.write_bytes(record.read_bytes())
    elif damage == 'short page':
        page.write_bytes(page.read_bytes()[:512])
    elif damage == 'missing':
        page.rename(page.with_suffix('.old'))
    elif damage == 'moved':
        app.result.out.rename(page.parent.with_name('elsewhere'))
    elif damage == 'headline':
        answer = json.loads(record.read_bytes())
        answer['headline'] = 'An old answer'
        record.write_text(json.dumps(answer))
    else:
        path = app.result.out / 'body_roles.json'
        body = json.loads(path.read_bytes())
        if damage == 'future':
            body['schema_version'] = 999
        else:
            body['recording'] = 'another recording'
        report.write_json(path, body)
    monkeypatch.setattr(reopen, '_verify', lambda *_: pytest.fail('previewed a damaged report'))
    assert opened(app, source) == first


def test_stamped_page_from_before_a_placement_correction(session, tmp_path):
    app, source = session
    old = opened(app, source)[0]['body_roles.html']
    app.sessions = Sessions(tmp_path / 'library')
    catalog.add(app.sessions.folder, source, report_dir=app.result.out, confirmation=(DEVICES[1], 'left foot'))
    corrected = opened(app, source)
    assert old != corrected[0]['body_roles.html']
    record, = saved.location().glob('*/answer.json')
    assert json.loads(record.read_bytes())['folder'] == app.result.out.parent.name
    page = app.result.out / 'body_roles.html'
    page.write_bytes(old)
    assert report.verifies(page, app.data.body['session_id'])  # same poses, different run
    assert opened(app, source) == corrected


@pytest.mark.skipif(os.name != 'nt', reason='Windows file sharing')
def test_keep_source_and_report_locked_until_verified(session, monkeypatch):
    app, source = session
    opened(app, source)
    page, verify, blocked = app.result.index, reopen._verify, []

    def probe(*args):
        for file in (source, page):
            with pytest.raises(PermissionError), file.open('r+b'):
                pass
            blocked.append(file)
        return verify(*args)

    monkeypatch.setattr(reopen, '_verify', probe)
    opened(app, source)
    assert blocked == [source, page]
    with source.open('r+b'), page.open('r+b'):
        pass
