"""The private pre-stream answer, driven by the same packets as the overlay."""
from collections import deque
from contextlib import closing
import http.client
import json
import math
import threading
from types import SimpleNamespace

import pytest

from test_live_motion import packet
from test_live_overlay import options
from walkthrough.live import server
from walkthrough.live.check import Check
from walkthrough.live.feed import Scrub
from walkthrough.live.motion import Motion
from walkthrough.live.page import Page


def turn(t, *faults):
    row = packet(t, knee=-.2 if 'floor' in faults else -.035)
    row['bases'].append(dict(serial='other', channel=3, p=[-1, 2, 3], placed=True, seen=True))
    a = math.pi * min(1, max(0, (t-5)/12))
    for d in row['devices']:
        name = d['serial']
        d.update(role='hmd' if name == 'Head' else name, charging=True,
                 q=[math.cos(a), 0, math.sin(a), 0])
        rays = ['station', 'other']
        if 'station' in faults and t >= 0:
            rays.remove('other')
        if 'shade' in faults and name == 'Left foot' and 10 < t < 12:
            rays = []
        d.update(coverage=[dict(base=k, frames=1) for k in rays], basesSeen=len(rays))
        if name == 'Right elbow' and 'duplicate' in faults:
            d['role'] = 'TrackerRole_LeftElbow'
        if name == 'Waist':
            d.update(battery=15, charging='power' not in faults)
    if 'off' in faults and t >= 0:
        row['devices'] = [d for d in row['devices'] if d['serial'] != 'Right foot']
    if 'three' in faults:
        row['devices'] = [d for d in row['devices'] if d['serial'] in ('Waist', 'Left foot', 'Right foot')]
    return row


def run(*faults, edit=None, scrub=None, cached=None):
    scrub, model, check = scrub or Scrub({}, detect=False), Motion(cached=cached), Check()
    for i in range(-10, 401):
        t = i/20
        row = turn(t, *faults)
        row['t'] = t+1
        if edit:
            edit(row)
        model.push(scrub.state(row, t+1))
        if i >= 0:
            result = check.update(model.draw(t+1), model)
            if i < 400:
                assert result['kind'] == 'running'
    assert result['kind'] != 'running'
    return result


@pytest.mark.parametrize('fault,word', [
    ('off', 'Right foot'), ('duplicate', 'Left elbow'), ('shade', 'Left foot'),
    ('station', 'Base station 3'), ('power', 'Waist'), ('floor', 'floor'),
])
def test_single_fault_and_healthy_turn(fault, word):
    answer = run(fault)
    assert answer['kind'] == 'fix' and len(answer['lines']) == 1
    assert word in answer['lines'][0]
    assert run()['title'] == 'Ready'


def test_three_trackers_and_three_fixes_at_most():
    small = run('three')
    assert small['title'] == 'Ready' and '3 trackers' in ' '.join(small['lines'])
    assert 'floor' in ' '.join(small['lines']).lower()
    worst = run('off', 'duplicate', 'station', 'power', 'shade')
    assert len(worst['lines']) == 3 and 'Right foot' in worst['lines'][0]


def test_only_explicit_charge_and_usable_coverage():
    def edit(row):
        for d in row['devices']:
            d.pop('charging')
            d.pop('coverage')
            d.pop('basesSeen')
        row['devices'].append(dict(serial='idle', role='controller', valid=False))
        row['bases'].append(dict(serial='old', placed=True, p=[0, 0, 1], channel=7, seen=False))
    assert run(edit=edit, scrub=Scrub({}, show_all_stations=True))['title'] == 'Ready'


def test_no_guesstimate_from_saved_spares_or_brief_losses():
    def edit(row):
        for d in row['devices']:
            d['role'] = 'tracker'
            if d['serial'] == 'Waist' and 4 < row['t'] < 5:
                d.update(valid=False, connected=False)
        row['devices'].append(dict(serial='unused', role='Left foot', enabled=False))
    scrub = Scrub({'WAIST': 'Waist', 'SPARE': 'Waist'})
    assert run(edit=edit, scrub=scrub)['title'] == 'Ready'


def test_same_manual_assignment_detected_before_display_renames_it():
    def edit(row):
        for d in row['devices']:
            if 'elbow' in d['serial']:
                d['role'] = 'tracker'
    mapping = {'LEFT ELBOW': 'Left elbow', 'RIGHT ELBOW': 'Left elbow'}
    answer = run(edit=edit, scrub=Scrub(mapping, detect=False))
    assert answer['kind'] == 'fix' and 'Left elbow' in answer['lines'][0]


def test_reciprocal_roles_need_a_settled_worn_pair():
    from test_live_worn import packet as worn
    def edit(row):
        row.update(worn(row['t']))
    swapped = {'OAK': 'Right foot', 'PINE': 'Left foot'}
    answer = run(edit=edit, scrub=Scrub(swapped))
    assert answer['kind'] == 'fix' and 'Left foot' in str(answer) and 'Right foot' in str(answer)
    assert run(edit=edit, scrub=Scrub({'OAK': 'Left foot', 'PINE': 'Right foot'}))['title'] == 'Ready'


def test_saved_floor_rejected_during_five_second_stand_or_repaired():
    from test_live_motion import calibrated
    def raised(row):
        for d in row['devices']:
            d['p'][1] += .12
            if row['t'] > 6:
                d['p'][0] += .1 * math.sin(row['t']*4)
    def incompatible(row):
        raised(row)
        row['devices'][0]['p'][1] += .06
    saved = calibrated()[0].reference
    assert 'floor' in str(run(edit=incompatible, cached=saved)['lines'])
    assert run(edit=raised, cached=saved)['title'] == 'Ready'


def test_malformed_child_answer_stays_out_of_the_card():
    from walkthrough.app.live import Overlay
    with pytest.raises(ValueError):
        Overlay._validate(dict(state='Paused', check={'kind': 'ready', 'lines': 'bad'}))


def test_private_address_and_start_from_stopped(tmp_path, monkeypatch):
    pytest.importorskip('imgui_bundle')
    from imgui_bundle import imgui
    from walkthrough.app import finding, live
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    monkeypatch.setenv('WALKTHROUGH_LIVE_PORT', '12345')
    overlay = live.Overlay()
    app = SimpleNamespace(overlay=overlay)
    sent = []
    monkeypatch.setattr(overlay, 'start', lambda: setattr(overlay, 'child', True))
    monkeypatch.setattr(overlay, 'send', lambda line: sent.append(line) or True)
    monkeypatch.setattr(imgui, 'set_clipboard_text', sent.append)
    finding._live(app).actions[0].run()
    assert sent == [b'check']
    overlay.status = dict(state='LIVE', check=run('power'))
    card = finding._live(app)
    assert card.lines == tuple(overlay.status['check']['lines'])
    next(a for a in card.actions if a.label == 'Copy private dock').run()
    assert sent[-1] == 'http://127.0.0.1:12345/dock'
    overlay.copy_address()
    assert sent[-1] == 'http://127.0.0.1:12345/'


@pytest.mark.parametrize('scale', [1, 1.5, 2])
def test_no_green_ready_footer_during_a_check(tmp_path, monkeypatch, scale):
    pytest.importorskip('imgui_bundle')
    from imgui_bundle import imgui
    from test_app_safety import frames
    from walkthrough.app.main import App
    from walkthrough.live.check import answer

    app = App(tmp_path, tmp_path)
    app.tab = 'Live overlay'
    with frames(app, (820, 500), scale) as render:
        lines = []
        original = imgui.text_colored

        def collect(color, line, *args, **kwargs):
            lines.append(line)
            original(color, line, *args, **kwargs)

        monkeypatch.setattr(imgui, 'text_colored', collect)
        monkeypatch.setattr(app.overlay, 'poll', lambda: None)
        app.overlay.child = True
        app.overlay.status = dict(state='LIVE', trackers=3, stations=2, missing=[], calibrated=False,
                                  check=answer('running', 'Ready to go live?', 'Turn once.', remaining=12))
        app.status = 'Ready'
        render()
        assert not app.draw_failures
        assert 'Ready' not in lines


def test_disconnected_or_empty_is_never_ready():
    def empty(row):
        row['devices'] = []
    assert run(edit=empty)['kind'] == 'unknown'
    check = Check()
    assert check.update(None)['kind'] == 'unknown'
    model, scrub = Motion(), Scrub({})
    model.push(scrub.state(turn(1), 1))
    assert check.update(model.draw(1))['kind'] == 'running'
    model.push(scrub.state(turn(25), 25))
    assert check.update(model.draw(25))['kind'] == 'unknown'


def test_dock_is_local_read_only_and_separate_from_viewer():
    with Page(0) as page:
        thread = threading.Thread(target=page.serve_forever, args=(.05,))
        thread.start()
        try:
            def request(path, method='GET', **headers):
                with closing(http.client.HTTPConnection(*page.server_address, timeout=5)) as conn:
                    conn.request(method, path, headers=headers)
                    reply = conn.getresponse()
                    return reply.status, reply.read()
            assert b'/dock.js' in request('/dock')[1]
            assert b'/check' in request('/dock.js')[1]
            assert b'/dock' not in request('/')[1] + request('/view.js')[1]
            assert request('/check', Origin='https://example.invalid')[0] == 403
            assert request('/dock', Host='example.invalid')[0] == 403
            assert request('/check', method='POST')[0] == 403
            assert page.clients == 0
        finally:
            page.shutdown()
            thread.join()


def test_pipe_to_dock_and_app_are_the_same_answer(monkeypatch):
    stop, updates, rows = threading.Event(), deque(), []
    with Page(0) as page:
        chunks = iter([b'che', b'ck\n', b''])
        monkeypatch.setattr(server.os, 'read', lambda *_: next(chunks))
        monkeypatch.setattr(server.sys, 'stdin', SimpleNamespace(fileno=lambda: 1))
        server.watch_parent(threading.Event(), page.redo, threading.Event(), updates, page.check)
        assert page.check.is_set()

        def receive(_, port, scrub, send, stopped):
            def push(i):
                t = i/20
                send(scrub.state(turn(t, 'power'), t))
            receive.push = push
            push(0)

        def capture(pose, demo, **kw):
            rows.append(kw['check'])
            if len(rows) == 401:
                stop.set()
            else:
                receive.push(len(rows))

        monkeypatch.setattr(server, 'worker', receive)
        monkeypatch.setattr(server, 'roles', dict)
        monkeypatch.setattr(server.legs, 'load', lambda: None)
        monkeypatch.setattr('walkthrough.live.motion.save', lambda *_: None)
        monkeypatch.setattr(server, 'time', SimpleNamespace(perf_counter=lambda: len(rows)/20))
        monkeypatch.setattr('walkthrough.live.page.perf_counter', lambda: len(rows)/20)
        monkeypatch.setattr(stop, 'wait', lambda _: None)
        server.stream(options('--app-child', '--no-detect'), page, None, stop,
                      SimpleNamespace(update=capture), threading.Event(), updates)
        assert rows[0]['remaining'] == 20 and 'Turn' in str(rows[120])
        assert rows[-1]['kind'] == 'fix' and 'Waist' in str(rows[-1])
        thread = threading.Thread(target=page.serve_forever, args=(.05,))
        thread.start()
        try:
            with closing(http.client.HTTPConnection(*page.server_address, timeout=5)) as conn:
                conn.request('GET', '/check')
                assert json.load(conn.getresponse()) == rows[-1]
        finally:
            page.shutdown()
            thread.join()
