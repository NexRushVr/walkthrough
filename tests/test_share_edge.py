"""Save a copy: the hidden Edge that draws the PNGs starts late on a busy PC, and never stays behind."""

import ctypes
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import subprocess
import sys
from threading import Thread
from time import monotonic, sleep
from types import SimpleNamespace

import pytest

pytest.importorskip('websocket')

from walkthrough import replay
from walkthrough.app import share

windows_only = pytest.mark.skipif(os.name != 'nt', reason='Windows jobs')


class Clock:
    """Stands in for the waiting: every pause passes at once and may bring something about."""

    def __init__(self, monkeypatch, on_sleep=lambda now: None):
        self.now, self.on_sleep = 0., on_sleep
        monkeypatch.setattr(share, 'monotonic', lambda: self.now)
        monkeypatch.setattr(share, 'sleep', self.sleep)

    def sleep(self, seconds):
        self.now += seconds
        self.on_sleep(self.now)


@pytest.fixture
def debug_port():
    """The list of pages that Edge serves on its own local port."""
    class Pages(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps([dict(type='page', id='one')]).encode()
            self.send_response(200)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(('127.0.0.1', 0), Pages)
    Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield server.server_port
    finally:
        server.shutdown()
        server.server_close()


def test_edge_that_needs_minutes_to_start_is_waited_for(tmp_path, monkeypatch, debug_port):
    def started(now):
        if now > 150:
            (tmp_path / 'DevToolsActivePort').write_text(f'{debug_port}\n/devtools/browser/x', encoding='ascii')

    clock = Clock(monkeypatch, started)
    said = []
    running = SimpleNamespace(poll=lambda: None)
    target = share._edge_target(tmp_path, running, None, lambda text, fraction: said.append((text, fraction)))
    assert target == f'ws://127.0.0.1:{debug_port}/devtools/page/one' and clock.now > 150
    assert said == [(share.SLOW_START, .45)] and share.START_S == 600
    assert share.SLOW_START == ('Waiting for Microsoft Edge, up to 10 minutes. The HTML pages are saved even if it '
                                'does not start')


def test_edge_that_ended_is_not_waited_for(tmp_path, monkeypatch):
    ended = []
    clock = Clock(monkeypatch, lambda now: ended.append(now) if now > 5 else None)
    with pytest.raises(RuntimeError, match='did not start'):
        share._edge_target(tmp_path, SimpleNamespace(poll=lambda: 0 if ended else None), None)
    assert clock.now < 6


def test_cancel_ends_the_wait_for_edge(tmp_path, monkeypatch):
    clock = Clock(monkeypatch)
    with pytest.raises(replay.RunCancelled):
        share._edge_target(tmp_path, SimpleNamespace(poll=lambda: None), lambda: clock.now > 60)
    assert clock.now < 61


def _lives(pid, wait_ms=0):
    from ctypes import wintypes

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel.OpenProcess(0x100000, False, pid)  # SYNCHRONIZE
    if not handle:
        return False
    try:
        return kernel.WaitForSingleObject(handle, wait_ms) != 0
    finally:
        kernel.CloseHandle(handle)


SLEEP = 'import time; time.sleep(120)'
# Like Edge it starts a helper of its own. "leave" ends the first process and lets the helper go on, which is what
# Edge does when it starts itself again.
STAND_IN = f'''
import os, subprocess, sys, time
child = subprocess.Popen([sys.executable, "-B", "-c", {SLEEP!r}], creationflags={replay.NO_WINDOW})
with open(sys.argv[1] + ".part", "w") as file:
    file.write(f"{{os.getpid()}} {{child.pid}}")
os.replace(sys.argv[1] + ".part", sys.argv[1])
if sys.argv[2] == "stay":
    time.sleep(120)
os._exit(0)
'''


@windows_only
@pytest.mark.parametrize('kind', ['leave', 'stay'])
@pytest.mark.parametrize('refused', [False, True])
def test_every_process_of_the_hidden_edge_ends_and_nothing_else(tmp_path, monkeypatch, kind, refused):
    from walkthrough.app import jobs

    if refused:
        if kind == 'leave':
            pytest.skip('without a job only the process itself is known')

        def denied(*args):
            raise PermissionError(5, 'Access is denied')

        monkeypatch.setattr(jobs, '_create', denied)
    popen, commands, note = subprocess.Popen, [], tmp_path / 'pids'
    running, left = jobs._running, []

    def ending(*args):
        """As if the processes needed a moment to end, and to let go of their files, after they were told to."""
        left.append(running(*args) or len(left) < 3)
        return left[-1]

    monkeypatch.setattr(jobs, '_running', ending)

    def launch(command, **kwargs):
        assert kwargs['creationflags'] & replay.NO_WINDOW
        commands.append(command)
        return popen([sys.executable, '-B', '-c', STAND_IN, str(note), kind], **kwargs)

    other = popen([sys.executable, '-B', '-c', SLEEP], creationflags=replay.NO_WINDOW)
    helper = None
    try:
        monkeypatch.setattr(share.subprocess, 'Popen', launch)
        limit = monotonic() + 60
        # "stay" is stopped with the Cancel button once both processes run, "leave" fails by itself.
        cancel = lambda: kind == 'stay' and note.exists() or monotonic() > limit
        with pytest.raises(replay.RunCancelled if kind == 'stay' else RuntimeError):
            share._render_pngs('edge', tmp_path, tmp_path, lambda *args: None, cancel)
        first, helper = map(int, note.read_text().split())
        # In a venv the first process is started by a launcher, and ends a moment after it.
        assert not _lives(first, 10_000)
        assert _lives(helper) == refused
        assert _lives(other.pid)
        assert refused or len(left) > 3 and not left[-1]  # waited for until the last one was gone
        assert not list(tmp_path.glob('edge-png-*'))  # nothing keeps its folder in use
    finally:
        other.kill()
        other.wait()
        if refused and helper:
            os.kill(helper, 9)
    command, = commands
    # Started from a program with a compatibility setting, Edge would otherwise start itself again and leave.
    assert '--edge-skip-compat-layer-relaunch' in command and '--headless=new' in command
    assert '--disable-features=msEdgeStartupBoost' in command
