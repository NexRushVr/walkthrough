"""Local guide protocol and calibration reuse, with synthetic inputs."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import http.client
import os
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import numpy as np
import pytest

pytest.importorskip('cv2')
from walkthrough import overlay_guide as guide, video, video_overlay, video_sync


def test_site_token_and_origin():
    with guide.local_site(SimpleNamespace()) as url:
        parsed = urlsplit(url)
        assert parsed.hostname == '127.0.0.1' and parsed.port and len(parsed.path) > 32
        for verb, path, expected in [('GET', '/', 404), ('GET', '/overlay.js', 404),
                                     ('POST', '/approve', 403), ('POST', parsed.path+'approve', 403),
                                     ('GET', parsed.path, 200), ('GET', parsed.path+'overlay.js', 200)]:
            c = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=5)
            c.request(verb, path)
            res = c.getresponse()
            assert res.status == expected
            if expected == 200:
                assert res.getheader('Cache-Control') == 'no-store'
                assert b'https://' not in res.read()
            c.close()


@pytest.fixture
def session(tmp_path, monkeypatch):
    p = tmp_path/'take.mp4'
    p.write_bytes(b'old')
    args = SimpleNamespace(fit_only=False, fit_offsets=False, tracker_labels=False, rotate='cw')
    tracks = []
    for i, name in enumerate(guide.ROLES[:4]):
        t = np.arange(800) / 60.
        xyz = np.stack((np.sin(t+i), np.cos(t*3+i), np.sin(t*5+i)), axis=1)
        tracks.append(dict(name=name, p=xyz.ravel().tolist(), flags='0'*800))
    payload = dict(tracks=tracks, links=[], frames=800)
    monkeypatch.setattr(video_sync, 'measure', lambda *a: [video_sync.Match(50, .3, .29),
                                                          video_sync.Match(-60, .29, .3)])
    monkeypatch.setattr(guide.replay, '_check_steamvr', lambda: None)
    sources = video.Sources(video=p)
    sources.hash_inputs()
    s = guide.Guide(args, None, sources, payload, {}, np.zeros((4, 800, 3)),
                    90, 100, 120, 480, 600, 10, 500, marks_path=tmp_path/'overlay-marks.json')
    s.picture = lambda f: str(f)
    return s


def test_choose_and_pair(session):
    with pytest.raises(ValueError, match='Compare'):
        session.choose(dict(peak=0))
    choice = session.choose(dict(peak=1, reviewed=True))
    assert session.payload['firstFrame'] == 40 and len(set(choice['frames'])) == 8
    assert all(0 <= f < 360 for f in choice['frames'])
    assert session.action('mark', dict(frame=0))['image'] == '120'
    session.choose(dict(frame=60, at=87, reviewed=True))
    assert session.payload['firstFrame'] == 27
    with pytest.raises(ValueError, match='again'):
        session.fit(choice)


def test_bad_first_interval_allows_manual_pair_or_retry(session, monkeypatch):
    from walkthrough import video
    args = SimpleNamespace(start=0, end=None, top_zoom=1, sync_from=9, sync_to=10,
                           preview=False, guided=True)
    assert video.ranges(args, 600)[2:] == (540, 600)
    measure = video_sync.measure

    def fail(*a):
        raise ValueError('Cannot read this interval.')

    monkeypatch.setattr(video_sync, 'measure', fail)
    s = guide.Guide(session.args, None, session.sources, session.payload, {}, session.positions,
                    90, 100, 120, 480, 600, 10, 500)
    s.picture = str
    info = s.action('init', {})
    assert info['weak'] and 'Cannot read' in info['syncError'] and not info['peaks']
    assert s.action('sync', dict(frame=30, at=31))['event']
    with pytest.raises(ValueError):
        s.choose(dict(peak=0, reviewed=True))
    assert s.choose(dict(frame=30, at=31, reviewed=True))['frames']
    assert s.selection['weak']
    assert s.measure(540, 600)['syncError']
    monkeypatch.setattr(video_sync, 'measure', measure)
    info = s.action('measure', dict(first=20, last=400, baseRevision=info['revision']))
    assert info['peaks'] and not info['syncError'] and s.selection is None
    assert s.choose(dict(peak=0, reviewed=True))['frames']


def test_roles_correct_links(session):
    names = ['waist', 'head', 'right hand', 'left hand']
    guide.set_roles(session.payload, names, session.allowed)
    assert session.payload['tracks'][3]['side'] == -1
    assert (1, 0) in session.payload['links']
    with pytest.raises(ValueError, match='different'):
        guide.set_roles(session.payload, ['head']*4, session.allowed)


def test_mark_edits_survive_reopen_and_invalidate_review(session):
    choice = session.choose(dict(peak=0, reviewed=True))
    roles = ['waist', 'head', 'left hand', 'right hand']
    session.review = ('stale', None, set())
    revision = session.action('init', {})['revision']
    for rows in ([[7, 'head', 10, 50]], [[7, 'head', 20, 20], [7, 'waist', 12, 31]], []):
        draft = dict(frame=7, rows=rows, roles=roles)
        response = session.action('save', dict(id=choice['id'], baseRevision=revision, **draft))
        assert response == dict(ok=True, revision=revision + 1)
        revision = response['revision']
        assert guide.json.loads(session.marks_path.read_bytes()) == draft
        reopened = session.action('init', {})
        assert reopened['revision'] == revision
        assert reopened['draft'] == draft and reopened['session'] == choice
        assert session.review is None and not session.approved
    session.choose(dict(peak=1, reviewed=True))
    with pytest.raises(ValueError, match='Timing changed'):
        session.action('save', dict(id=choice['id'], baseRevision=revision, **draft))
    assert not list(session.marks_path.parent.glob('.marks-*'))


@contextmanager
def guide_client(session):
    with guide.local_site(session) as url:
        parsed = urlsplit(url)

        def post(route, data):
            c = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=5)
            try:
                c.request('POST', parsed.path + route, guide.json.dumps(data),
                          {'Content-Type': 'application/json', 'Origin': 'http://' + parsed.netloc})
                response = c.getresponse()
                return response.status, guide.json.loads(response.read())
            finally:
                c.close()

        yield post


def test_two_tabs_can_only_save_once_per_revision(session):
    choice = session.choose(dict(peak=0, reviewed=True))
    with guide_client(session) as post:
        drafts = [dict(id=choice['id'], frame=i, roles=session.names, rows=[[i, 'head', 2, 3]],
                       baseRevision=post('init', {})[1]['revision']) for i in (4, 5)]
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda d: post('save', d), drafts))
        statuses = [status for status, _ in results]
        assert sorted(statuses) == [200, 409]
        assert 'Another tab saved newer marks. Reload' in results[statuses.index(409)][1]['error']
        current = post('init', {})[1]
        assert current['revision'] == 1 and current['draft'] == guide.json.loads(session.marks_path.read_bytes())
        assert current['draft']['frame'] == drafts[statuses.index(200)]['frame']
        losing = drafts[statuses.index(409)]
        assert post('fit', losing)[0] == 409
        assert post('save', dict(losing, baseRevision=current['revision'])) == (200, dict(ok=True, revision=2))


@pytest.mark.parametrize('base', [None, False, 1, '0'])
def test_missing_or_wrong_revision_cannot_save(session, base):
    choice = session.choose(dict(peak=0, reviewed=True))
    data = dict(id=choice['id'], frame=0, roles=session.names, rows=[])
    if base is not None:
        data['baseRevision'] = base
    with pytest.raises(guide.MarksConflict, match='Reload'):
        session.save(data)
    assert not session.marks_path.exists() and session.revision == 0


@pytest.mark.parametrize('fail_at', ['fsync', 'replace'])
def test_save_failure_preserves_draft_and_revision(session, monkeypatch, fail_at):
    choice = session.choose(dict(peak=0, reviewed=True))
    draft = dict(id=choice['id'], frame=0, roles=session.names, rows=[], baseRevision=0)
    session.save(draft)
    path = session.marks_path
    original = path.read_bytes()
    calls = []

    def sync(fd):
        calls.append('fsync')
        assert os.fstat(fd).st_size > 0
        if fail_at == 'fsync':
            raise OSError('sync failed')

    def replace(src, dst):
        calls.append('replace')
        assert Path(src).parent == path.parent and dst == path
        assert guide.json.loads(Path(src).read_bytes())['frame'] == 1
        raise OSError('replace failed')

    monkeypatch.setattr(os, 'fsync', sync)
    monkeypatch.setattr(os, 'replace', replace)
    with pytest.raises(OSError, match='failed'):
        session.save(dict(draft, frame=1, baseRevision=1, roles=list(reversed(session.names))))
    assert calls == (['fsync'] if fail_at == 'fsync' else ['fsync', 'replace'])
    assert path.read_bytes() == original and not list(path.parent.glob('.marks-*'))
    assert session.revision == 1 and session.draft['frame'] == 0
    assert [t['name'] for t in session.payload['tracks']] == session.names


def test_first_publication_exclusive_across_guides(session, monkeypatch):
    from copy import deepcopy
    from threading import Barrier

    other = guide.Guide(session.args, None, session.sources, deepcopy(session.payload), {}, session.positions,
                        90, 100, 120, 480, 600, 10, 500, marks_path=session.marks_path)
    start = Barrier(2)
    publish = guide.video_encode._publish

    def simultaneous(staged, path):
        assert staged.parent == path.parent and staged.stat().st_size > 0
        start.wait(timeout=5)
        publish(staged, path)

    def save(item):
        i, active = item
        choice = active.choose(dict(peak=0, reviewed=True))
        try:
            active.save(dict(id=choice['id'], baseRevision=0, frame=i, roles=active.names, rows=[]))
        except FileExistsError:
            assert active.draft is None and active.revision == 0
            return False
        assert active.revision == 1
        return True

    monkeypatch.setattr(guide.video_encode, '_publish', simultaneous)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(save, enumerate([session, other])))
    assert results.count(True) == 1
    assert guide.json.loads(session.marks_path.read_bytes())['frame'] == results.index(True)
    assert not list(session.marks_path.parent.glob('.marks-*'))


@pytest.mark.parametrize('failure', ['create', 'replace', 'cleanup', 'windows_lock'])
def test_failed_save_can_retry_same_draft(session, monkeypatch, failure):
    from contextlib import nullcontext

    if failure == 'windows_lock' and os.name != 'nt':
        pytest.skip('Windows file sharing')
    choice = session.choose(dict(peak=0, reviewed=True))
    draft = dict(id=choice['id'], baseRevision=0, frame=1, roles=session.names, rows=[])
    path = session.marks_path
    message = ('Could not save the marks file (it may be open in another program). '
               'Your marks are still here; close that program and press Save again.')

    def fail(*args, **kwargs):
        raise PermissionError('file busy')

    with guide_client(session) as post:
        assert post('save', draft) == (200, dict(ok=True, revision=1))
        previous = path.read_bytes()
        retry = dict(draft, baseRevision=1, frame=2, rows=[[2, 'head', 10, 20]])
        with monkeypatch.context() as patch, (path.open('rb') if failure == 'windows_lock' else nullcontext()):
            if failure == 'create':
                patch.setattr(guide.tempfile, 'NamedTemporaryFile', fail)
            elif failure in ('replace', 'cleanup'):
                patch.setattr(os, 'replace', fail)
            if failure == 'cleanup':
                patch.setattr(Path, 'unlink', fail)
            assert post('save', retry) == (400, dict(error=message))
            assert path.read_bytes() == previous
            state = post('init', {})[1]
            assert state['revision'] == 1 and state['draft'] == guide.json.loads(previous)
        assert bool(list(path.parent.glob('.marks-*'))) == (failure == 'cleanup')
        assert post('save', retry) == (200, dict(ok=True, revision=2))
        assert guide.json.loads(path.read_bytes())['rows'] == retry['rows']


def test_failed_cleanup_does_not_hide_save_result(session, monkeypatch):
    choice = session.choose(dict(peak=0, reviewed=True))
    draft = dict(id=choice['id'], baseRevision=0, frame=1, roles=session.names, rows=[])

    def fail(*args, **kwargs):
        raise OSError('cleanup blocked')

    monkeypatch.setattr(Path, 'unlink', fail)
    assert session.save(draft)['revision'] == 1
    assert guide.json.loads(session.marks_path.read_bytes()) == session.draft


def test_draft_never_replaces_an_existing_file(session):
    choice = session.choose(dict(peak=0, reviewed=True))
    session.marks_path.write_bytes(b'previous')
    with pytest.raises(FileExistsError):
        session.save(dict(id=choice['id'], baseRevision=0, frame=7, roles=session.names, rows=[]))
    assert session.marks_path.read_bytes() == b'previous'


def test_approval_response_disconnect_still_signals_cli(session, monkeypatch, capsys):
    session.payload['firstFrame'] = 30
    model = dict(issues=[], marks=[[0, 'head', 10, 20]], roles=session.names, start_frame=120,
                 frame_count=360, rotate='cw', fit_offsets=False, tracker_labels=False, sync_seconds=2.)
    session.review = ('review', (model, None, None), {True, False})

    def disconnect(*a):
        raise BrokenPipeError()

    monkeypatch.setattr(guide.BaseHTTPRequestHandler, 'send_response', disconnect)
    with guide.local_site(session) as url:
        parsed = urlsplit(url)
        c = http.client.HTTPConnection(parsed.hostname, parsed.port, timeout=5)
        c.request('POST', parsed.path+'approve', '{"key":"review","checked":true}',
                  {'Content-Type': 'application/json', 'Origin': 'http://'+parsed.netloc})
        with pytest.raises(http.client.RemoteDisconnected):
            c.getresponse()
        c.close()
        assert session.done.wait(2) and session.checked()[0]['approved']
    assert 'Continuing the export' in capsys.readouterr().out


def test_checks_approval_and_changed_input(session, monkeypatch):
    choice = session.choose(dict(peak=0, reviewed=True))
    rows = [[f, name, 97, 133] for f in range(6) for name in ('head', 'waist')]
    xy = np.zeros((360, 4, 2))
    valid = np.ones((360, 4), bool)
    model = dict(issues=['Tied timing'], correction_seconds=.125, excluded=[])
    monkeypatch.setattr(video_overlay, 'projected', lambda *a, **kw: (model, xy, valid))
    result = session.fit(dict(**choice, rows=rows, roles=session.names))
    request = dict(key=result['key'], checked=True)
    with pytest.raises(ValueError, match='flagged'):
        session.approve(request)
    model['issues'].clear()
    assert not session.inspect(dict(**request, frame=0))['ready']
    with pytest.raises(ValueError, match='Inspect'):
        session.approve(request)
    assert session.inspect(dict(**request, frame=10))['ready']
    with pytest.raises(ValueError, match='changed'):
        session.approve(dict(key='stale', checked=True))
    session.approve(request)
    assert session.checked()[1] is xy
    assert model['approved'] and model['inputs_sha256'] and model['sync_seconds'] == 4
    session.args.rotate = 'none'
    with pytest.raises(ValueError, match='inputs changed'):
        session.checked()
    session.args.rotate = 'cw'
    session.sources.paths['video'].write_bytes(b'longer')
    with pytest.raises(ValueError, match='An input file changed'):
        session.checked()


def test_cut_frame_uses_master_seek_and_native_crop(monkeypatch):
    seen = []
    raw = bytes(720 * 1280 * 3)
    monkeypatch.setattr(video_overlay.subprocess, 'run',
                        lambda args, **kw: seen.extend(args) or SimpleNamespace(returncode=0, stdout=raw))
    video_overlay.upright_frame(SimpleNamespace(video='a.mp4', rotate='cw'), 'ffmpeg', 150, 23)
    assert seen[seen.index('-ss')+1] == '1.500000000'
    graph = seen[seen.index('-vf')+1]
    assert graph.startswith(r'fps=60,trim=start_pts=60,select=eq(n\,23),transpose=1')
    assert graph.replace(r'select=eq(n\,23),', '').startswith(video_overlay.upright('cw', 3, 150))

def test_render_reuses_review_without_fit(session, monkeypatch, tmp_path):
    session.args.fit_only = True
    xy = np.zeros((360, 4, 2))
    valid = np.ones((360, 4), bool)
    session.payload['firstFrame'] = 30
    fit = dict(marks=[], excluded=[], approved=True, held_out_px=1., per_role_px={},
               median_px=1., p90_px=2., correction_seconds=.125, roles=session.names,
               start_frame=120, frame_count=360, rotate='cw', fit_offsets=False,
               tracker_labels=False, sync_seconds=2., recording_at_video_zero=2.125)
    session.approved = (fit, xy, valid)
    monkeypatch.setattr(video_overlay, 'projected', lambda *args: pytest.fail('unexpected refit'))
    monkeypatch.setattr(video_overlay, 'alignment', lambda *args: b'check' if args[-1] is xy else b'wrong')
    out = video_overlay.fit_targets(tmp_path/'out', 'overlay')
    video_overlay.run(session.args, None, tmp_path, 120, 480, False, out, session.payload,
                      session.origin, session.context, None, None, None, approved=session)
    assert out['alignment.jpg'].read_bytes() == b'check'
    assert guide.json.loads(out['camera.json'].read_bytes()) == fit


def test_changed_inputs_block_approval(session):
    session.review = ('review', (dict(issues=[], marks=[[0, 'head', 10, 20]]), None, None), {True, False})
    session.sources.paths['video'].write_bytes(b'longer')
    with pytest.raises(ValueError, match='An input file changed'):
        session.approve(dict(key='review', checked=True))
    assert session.approved is None


@pytest.mark.parametrize('fit_only', [True, False])
@pytest.mark.parametrize('guided', [True, False])
def test_change_during_export_prevents_delivery(session, monkeypatch, tmp_path, fit_only, guided):
    from walkthrough import overlay_draw, video_encode

    args = session.args
    args.fit_only, args.keep_scratch = fit_only, False
    args.video, args.audio = session.sources.paths['video'], None
    session.payload.update(firstFrame=30, stations=[])
    model = dict(marks=[], excluded=[], held_out_px=1., per_role_px={}, median_px=1., p90_px=2.,
                 correction_seconds=0., roles=session.names, start_frame=120, frame_count=360,
                 rotate='cw', fit_offsets=False, tracker_labels=False, sync_seconds=2.,
                 recording_at_video_zero=2.)
    session.approved = (model, np.zeros((360, 4, 2)), np.ones((360, 4), bool))
    monkeypatch.setattr(video_overlay, 'projected', lambda *a: session.approved)
    monkeypatch.setattr(video_overlay, 'alignment', lambda *a: b'picture')
    monkeypatch.setattr(video_encode, 'has_nvenc', lambda *a: False)
    monkeypatch.setattr(video_encode, 'check_space', lambda *a: None)
    for name in ('layout', 'backings', 'layers', 'strengths'):
        monkeypatch.setattr(overlay_draw, name, lambda *a, **kw: [])
    monkeypatch.setattr(video_overlay, 'encode', lambda *a: (tmp_path/'master.mp4').write_bytes(b'master'))

    def encode(cmd, folder):
        if video_encode.SHARE in cmd:
            (folder / video_encode.SHARE).write_bytes(b'encoded')
        (folder / cmd[-1]).write_bytes(b'encoded')

    monkeypatch.setattr(video_encode, 'encode', encode)
    out = tmp_path/'out'
    targets = video_overlay.fit_targets(out, 'overlay')
    if not fit_only:
        targets.update(video_encode.outputs(out, 'overlay', 360))
    copy = video_encode.shutil.copyfileobj
    copied = []

    def change_on_last_copy(reader, writer):
        copy(reader, writer)
        copied.append(reader.name)
        if len(copied) == len(targets):
            before = args.video.stat().st_mtime_ns
            os.utime(args.video, ns=(before, before+2_000_000_000))

    monkeypatch.setattr(video_encode.shutil, 'copyfileobj', change_on_last_copy)
    with pytest.raises(ValueError) as error:
        video_overlay.run(args, None, tmp_path, 120, 480, False, targets, session.payload, session.origin,
                          session.context, [], None, None, approved=session if guided else None,
                          sources=session.sources)
    assert str(error.value) == 'An input file changed during the export. Close any program editing it and run again.'
    assert len(copied) == len(targets) and not list(out.iterdir())
