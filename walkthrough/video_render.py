"""Draw the WebGL panel in headless Edge and stream raw frames to FFmpeg."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
import subprocess
from threading import Thread

from .video_encode import COMMON, HEIGHT, WIDTH, hevc
from .video_sync import FPS, media_input


ASSETS = {'': ('panel.html', 'text/html; charset=utf-8'),
          'panel.js': ('panel.js', 'text/javascript'),
          'vendor/three.module.min.js': ('vendor/three.module.min.js', 'text/javascript')}


@contextmanager
def local_site(payload, pipe, frame_bytes):
    """Expose only this panel, its display data and a single frame sink on loopback."""
    root = Path(__file__).parent
    prefix = '/' + secrets.token_hex(16) + '/'
    assets = {prefix + name: ((root / file).read_bytes(), mime) for name, (file, mime) in ASSETS.items()}
    assets[prefix + 'data'] = (json.dumps(payload, separators=(',', ':'), allow_nan=False).encode('ascii'),
                               'application/json')

    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'
        disable_nagle_algorithm = True

        def log_message(self, *_):
            pass

        def reply(self, body=b'', mime='text/plain'):
            self.send_response(200)
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Security-Policy', "default-src 'self'; style-src 'unsafe-inline'")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path not in assets:
                self.send_error(404)
                return
            self.reply(*assets[self.path])

        def do_POST(self):
            if (self.path != prefix + 'frames' or self.headers.get('Origin') != origin
                    or self.headers.get('Content-Length') != str(frame_bytes)):
                self.send_error(400)
                return
            remaining = frame_bytes
            while remaining:
                chunk = self.rfile.read(min(remaining, 1024 * 1024))
                if not chunk:
                    self.send_error(400)
                    return
                try:
                    pipe.write(chunk)
                except OSError:
                    self.send_error(500)
                    return
                remaining -= len(chunk)
            self.reply()

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        origin = f'http://127.0.0.1:{server.server_port}'
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield origin + prefix
        finally:
            server.shutdown()
            thread.join()


def draw(payload, pipe, start, end, width=WIDTH, height=HEIGHT):
    from playwright.sync_api import Error, sync_playwright

    with local_site(payload, pipe, width * height * 3 // 2) as address, sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(channel='msedge', headless=True, args=[
                '--disable-background-networking', '--disable-component-update', '--no-first-run',
                '--use-angle=d3d11', '--disable-gpu-vsync', '--disable-frame-rate-limit',
                '--disable-renderer-backgrounding'])
        except Error as error:
            raise RuntimeError('Could not start Microsoft Edge. Check that Edge is installed.') from error
        try:
            page = browser.new_page(viewport=dict(width=width, height=height), device_scale_factor=1)
            # The page's content security policy restricts requests to this
            # loopback origin. Keep raw frames out of Playwright interception.
            page.goto(address, wait_until='load')
            page.wait_for_function('window.panelReady || window.panelError')
            if message := page.evaluate('window.panelError'):
                raise RuntimeError(f'Edge could not open the tracking panel. {message.splitlines()[0]}')
            count = end - start
            for first in range(0, count, 120):
                last = min(first + 120, count)
                page.evaluate('options => window.renderFrames(options)',
                              dict(first=first, last=last, start=start / FPS, fps=FPS))
                print(f'Panel: {last}/{count} frames', flush=True)
        except Error as error:
            detail = str(error).splitlines()[0]
            raise RuntimeError(f'Edge could not render the panel. Check WebGL 2 and FFmpeg. {detail}') from error
        finally:
            browser.close()


def render(ffmpeg, hardware, scratch, payload, start, end):
    panel = scratch / 'panel.mp4'
    cmd = [ffmpeg, *COMMON, '-f', 'rawvideo', '-pixel_format', 'yuv420p',
           '-video_size', f'{WIDTH}x{HEIGHT}', '-framerate', str(FPS), *media_input('pipe:0'), '-an',
           *hevc(hardware, panel=True), panel]
    print('Drawing the tracking panel in Microsoft Edge...', flush=True)
    with subprocess.Popen(cmd, stdin=subprocess.PIPE) as encoder:
        with encoder.stdin:
            draw(payload, encoder.stdin, start, end)
        if encoder.wait():
            raise RuntimeError('FFmpeg could not encode the panel. Check HEVC support and free disk space.')
    return panel
