"""Create a local anonymized HTML bundle and render its pages with isolated Edge."""

import base64
from contextlib import closing, suppress
from dataclasses import dataclass
import http.client
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
from threading import Lock, Thread
from time import monotonic, sleep

import websocket

from walkthrough import anonymize, cli, replay
from walkthrough.safe_tree import TemporaryFolder, remove_made
from walkthrough.report import load_report_set

from . import jobs, safety
from .output import destination, staged_output


HTML = ('index.html', *(name for name, _ in cli.PAGES))
EDGE_FLAGS = ('--no-first-run', '--no-default-browser-check', '--disable-background-networking',
              '--disable-component-update', '--disable-sync', '--disable-extensions', '--disable-default-apps',
              '--disable-domain-reliability', '--no-proxy-server', '--host-resolver-rules=MAP * ~NOTFOUND',
              # With __COMPAT_LAYER set, Edge would start itself again without it, and the process we know would end.
              '--edge-skip-compat-layer-relaunch',
              # When its last window closes, an Edge that was never used on this PC would start a helper in the
              # background and add itself to the programs that start with Windows.
              '--disable-features=msEdgeStartupBoost')
WIDTH, HEIGHT, MAX_PNG_HEIGHT = 1440, 900, 8000
# On a busy PC Edge has needed more than two minutes to start. While its process runs, it is waited for.
START_S, SLOW_START_S, PAGE_S = 600, 20, 120
SLOW_START = 'Waiting for Microsoft Edge, up to 10 minutes. The HTML pages are saved even if it does not start'
VIEW_SETTLE_S = 60  # a window just opened may not have locked its profile yet
_views = []  # (profile, identity, opened, process) for each Edge window this process opened
_views_lock = Lock()


@dataclass(frozen=True)
class ShareResult:
    out: Path
    png_count: int
    note: str = ''


def find_edge():
    for name in ('ProgramFiles(x86)', 'ProgramFiles', 'LOCALAPPDATA'):
        if root := os.environ.get(name):
            path = Path(root) / 'Microsoft' / 'Edge' / 'Application' / 'msedge.exe'
            if path.is_file():
                return path
    return None


def close_views(settle=VIEW_SETTLE_S):
    """Remove the profiles of the Edge windows this process opened, once Edge has closed them.

    A profile stays while its Edge process runs, while it holds Edge's lockfile, and for settle seconds after it
    was opened, at every sweep. Each profile is checked through a held handle that never follows links before
    anything is looked at; a link or another folder in its place is left untouched and forgotten.
    """
    if not _views_lock.acquire(blocking=False):
        return  # another sweep is running
    try:
        for view in list(_views):
            profile, identity, opened, process = view
            if monotonic() - opened < settle or (process is not None and process.poll() is None):
                continue
            outcome = remove_made(profile, identity, unless='lockfile')
            if outcome.replaced or not outcome.left:
                _views.remove(view)
    finally:
        _views_lock.release()


def views_pending():
    """A running viewer or an unfinished profile check blocks a privacy restart."""
    if not _views_lock.acquire(blocking=False):
        return True
    try:
        return bool(_views)
    finally:
        _views_lock.release()


def close_views_in_background():
    Thread(target=close_views, name='walkthrough-edge-cleanup', daemon=True).start()


def open_page(page, scratch, anchor=''):
    edge = find_edge()
    if edge is None:
        raise safety.MissingEdge(page.name)
    close_views_in_background()  # earlier views, never on the UI thread
    # Made like every other work folder, then released: Edge owns it while the window is open.
    folder = TemporaryFolder(prefix='edge-view-', dir=scratch, delete=False)
    profile, identity = Path(folder.name), folder.identity
    folder.cleanup()
    uri = page.as_uri() + (f'#{anchor}' if anchor else '')
    try:
        process = subprocess.Popen([str(edge), f'--user-data-dir={profile}', *EDGE_FLAGS, '--new-window', uri],
                                   creationflags=replay.BELOW_NORMAL | replay.NO_WINDOW)  # Edge's window still opens
    except BaseException:
        remove_made(profile, identity)
        raise
    with _views_lock:
        _views.append((profile, identity, monotonic(), process))


class _DevTools:
    def __init__(self, socket, cancel):
        self.socket = socket
        self.cancel = cancel
        self.sequence = 0

    def call(self, method, **params):
        replay.check_cancel(self.cancel)
        self.sequence += 1
        self.socket.send(json.dumps({'id': self.sequence, 'method': method, 'params': params}))
        deadline = monotonic() + PAGE_S
        while monotonic() < deadline:
            replay.check_cancel(self.cancel)
            try:
                response = json.loads(self.socket.recv())
            except websocket.WebSocketTimeoutException:
                continue
            if response.get('id') != self.sequence:
                continue
            if 'error' in response:
                raise RuntimeError(f'Edge {method}: {response["error"]["message"]}')
            return response['result']
        raise TimeoutError(f'Edge did not finish {method}.')

    def evaluate(self, expression, *, await_promise=False):
        result = self.call('Runtime.evaluate', expression=expression, returnByValue=True,
                           awaitPromise=await_promise)
        if 'exceptionDetails' in result:
            return None  # The previous page's JavaScript context may be navigating away.
        return result['result'].get('value')


def _edge_target(profile, process, cancel, on_progress=lambda *_: None):
    marker = profile / 'DevToolsActivePort'
    started, told = monotonic(), False
    while monotonic() < started + START_S and process.poll() is None:
        replay.check_cancel(cancel)
        if not told and monotonic() > started + SLOW_START_S:
            on_progress(SLOW_START, .45)
            told = True
        if marker.is_file():
            port, _, _ = marker.read_text(encoding='ascii').partition('\n')
            if port.isdecimal():
                with closing(http.client.HTTPConnection('127.0.0.1', int(port), timeout=1)) as connection:
                    try:
                        connection.request('GET', '/json/list')
                        targets = json.load(connection.getresponse())
                        if target := next((t for t in targets if t['type'] == 'page'), None):
                            return f'ws://127.0.0.1:{port}/devtools/page/{target["id"]}'
                    except (OSError, http.client.HTTPException, ValueError):
                        pass
        sleep(.1)
    raise RuntimeError('Edge did not start its local screenshot session.')


def _capture(devtools, source, target):
    url = source.as_uri()
    navigation = devtools.call('Page.navigate', url=url)
    if navigation.get('errorText'):
        raise RuntimeError(f'Edge could not open {source.name}: {navigation["errorText"]}')
    deadline = monotonic() + PAGE_S
    room = source.name == 'room3d.html'
    ready = 'document.querySelector("#stage")?.dataset.loaded === "true"' if room else 'true'
    while monotonic() < deadline:
        if devtools.evaluate(f'location.href === {json.dumps(url)} && document.readyState === "complete" && {ready}'):
            break
        if room:
            error = devtools.evaluate('document.querySelector("#error:not([hidden])")?.textContent')
            if error and ('WebGL' in error or 'interrupted' in error):
                raise RuntimeError(error)
        sleep(.1)
    else:
        raise TimeoutError(f'{source.name} did not finish rendering in Edge.')
    if not room:
        devtools.evaluate('document.querySelectorAll("details:not(#glossary)").forEach(section => section.open = true)')
    devtools.evaluate('new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(() => resolve(true))))',
                      await_promise=True)
    height = math.ceil(devtools.call('Page.getLayoutMetrics')['cssContentSize']['height'])
    images = []
    for offset in range(0, height, MAX_PNG_HEIGHT):
        clip = {'x': 0, 'y': offset, 'width': WIDTH, 'height': min(MAX_PNG_HEIGHT, height - offset), 'scale': 1}
        name = f'{source.stem}-{offset // MAX_PNG_HEIGHT + 1}' if height > MAX_PNG_HEIGHT else source.stem
        image = target / f'{name}.png'
        capture = devtools.call('Page.captureScreenshot', format='png', captureBeyondViewport=True,
                               fromSurface=True, clip=clip)
        with image.open('xb') as stream:
            stream.write(base64.b64decode(capture['data'], validate=True))
        images.append(image)
    return images


def _render_pngs(edge, staging, scratch, on_progress, cancel):
    with TemporaryFolder(prefix='edge-png-', dir=scratch) as profile_name:
        profile = Path(profile_name)
        command = [str(edge), f'--user-data-dir={profile}', *EDGE_FLAGS, '--headless=new', '--remote-debugging-port=0',
                   '--enable-unsafe-swiftshader', '--use-angle=swiftshader', '--hide-scrollbars', 'about:blank']
        with (subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=replay.BELOW_NORMAL | replay.NO_WINDOW | jobs.SUSPENDED) as process,
              jobs.own(process)):
            endpoint = None
            try:
                endpoint = _edge_target(profile, process, cancel, on_progress)
                with closing(websocket.create_connection(endpoint, timeout=1, suppress_origin=True,
                                                         http_no_proxy=['127.0.0.1'])) as socket:
                    devtools = _DevTools(socket, cancel)
                    devtools.call('Network.enable')
                    devtools.call('Network.setBlockedURLs', urls=['http://*', 'https://*', 'ws://*', 'wss://*'])
                    devtools.call('Emulation.setDeviceMetricsOverride', width=WIDTH, height=HEIGHT,
                                  deviceScaleFactor=1, mobile=False)
                    devtools.call('Emulation.setEmulatedMedia', features=[{'name': 'prefers-color-scheme', 'value': 'dark'}])
                    images = []
                    for index, name in enumerate(HTML):
                        on_progress(f'Rendering {name}', .45 + .50 * index / len(HTML))
                        images.extend(_capture(devtools, staging / name, staging))
                    return images
            finally:
                if endpoint is not None and process.poll() is None:
                    with suppress(OSError, subprocess.TimeoutExpired, websocket.WebSocketException):
                        with closing(websocket.create_connection(endpoint, timeout=2, suppress_origin=True,
                                                                 http_no_proxy=['127.0.0.1'])) as socket:
                            socket.send('{"id":1,"method":"Browser.close"}')
                            process.wait(timeout=6)


def export(result, parent, scratch, on_progress=lambda *_: None, cancel=None):
    load_report_set(result.out, pages=HTML)
    out = destination(parent, 'Walkthrough-share-')
    scratch = replay._scratch_location(scratch)
    scratch.mkdir(parents=True, exist_ok=True)
    on_progress('Replacing identifiers', .15)
    replay.check_cancel(cancel)
    with TemporaryFolder(prefix='share-', dir=scratch) as temporary:
        staging = Path(temporary)
        for name in cli.OUTPUT_FILES:
            replay.check_cancel(cancel)
            shutil.copyfile(result.out / name, staging / name)
        # Validate the snapshot we actually export, including changes after the app loaded it.
        # The Timeline is part of the set: its data must be present and from the same session.
        load_report_set(staging, pages=HTML)
        from walkthrough import demo

        label = demo.LABEL if result.synthetic else 'Shared session'
        # Every page is rebuilt from the checked data, the demo's Timeline included.
        anonymize.apply(staging, result.share_labels or {}, shared_recording=label)
        room_note = result.room_note
        if room_note and room_note != replay.CLIP_ROOM_NOTE:
            room_note = replay.SAVED_ROOM_NOTE
        cli._write_index(staging / 'index.html', label, note=room_note, recording_note=result.recording_note)
        if result.synthetic:
            demo.fit_body_table(staging)
        # Never trust the flag alone: a page copied in from another run must not carry identifiers out.
        for name in cli.OUTPUT_FILES:
            if anonymize.SERIAL.search((staging / name).read_text(encoding='utf-8', errors='replace')):
                raise ValueError(f'Share stopped: {name} still contains a device or receiver identifier. '
                                 'Run the report again with --anonymize.')

        images, note = [], ''
        if edge := find_edge():
            try:
                images = _render_pngs(edge, staging, scratch, on_progress, cancel)
            except replay.RunCancelled:
                raise
            except (OSError, RuntimeError, websocket.WebSocketException) as error:
                safety.record('share PNG', error)
                note = 'PNG export unavailable. Open the HTML pages in the share bundle.'
        else:
            note = 'PNGs skipped because Microsoft Edge is unavailable.'

        on_progress('Writing share bundle', .98)
        with staged_output(out, cancel) as bundle:
            bundle.mkdir()
            for source in [*(staging / name for name in HTML), *images]:
                replay.check_cancel(cancel)
                with source.open('rb') as reader, (bundle / source.name).open('xb') as writer:
                    replay._copy(reader, writer, cancel)
    return ShareResult(out, len(images), note)
