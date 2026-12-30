"""Loopback-only OBS page. Single latest frame per server, no queue per client."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import socket
import socketserver
import threading
from time import monotonic, perf_counter

from .check import INTERRUPTED

HOST = "127.0.0.1"
ROOT = Path(__file__).absolute().parent
FILES = {"/": "index.html", "/view.js": "view.js", "/dock": "dock.html", "/dock.js": "dock.js"}
HEARTBEAT = b"event: heartbeat\ndata:1\n\n"


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True
    timeout = 2

    def handle(self):
        # The socket timeout also covers writes. A separate total deadline
        # handles a header that keeps arriving one byte at a time.
        def expire():
            try:
                self.connection.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        self.deadline = threading.Timer(self.timeout, expire)
        self.deadline.start()
        try:
            super().handle()
        except OSError:
            pass
        finally:
            self.deadline.cancel()

    def log_message(self, *args):
        pass

    def local(self):
        self.deadline.cancel()
        self.close_connection = True
        host = "%s:%d" % self.server.server_address
        origin = "http://"+host
        return self.headers.get("Host") == host and self.headers.get("Origin", origin) == origin

    def do_POST(self):
        # Require a non-simple request. Never grant cross-origin preflights.
        if not self.local() or self.headers.get("X-Walkthrough-Live") != "calibrate":
            return self.send_error(403)
        if self.path != "/calibrate":
            return self.send_error(404)
        self.server.redo.set()
        self.send_response(204)
        self.end_headers()

    def do_GET(self):
        if not self.local():
            return self.send_error(403)
        path = self.path.partition("?")[0]
        if path not in FILES and path not in ("/check", "/frames"):
            return self.send_error(404)
        self.send_response(200)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy", "default-src 'self'; style-src 'unsafe-inline'; frame-ancestors 'none'")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Connection", "close")
        self.close_connection = True
        try:
            if path != "/frames":
                if path == "/check":
                    tick, result = self.server.dock
                    data = json.dumps(result if perf_counter()-tick < 1 else INTERRUPTED).encode("ascii")
                    mime = "application/json"
                else:
                    data = (ROOT/FILES[path]).read_bytes()
                    mime = "text/javascript" if path.endswith(".js") else "text/html"
                self.send_header("Content-Type", mime)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            last = None
            server = self.server
            # Beta 5 only understands full snapshots and times out after
            # 850 ms. New viewers opt into smaller, less frequent pulses.
            pulses = self.path == "/frames?heartbeat=1"
            interval = 1 if pulses else .5
            with server.lock:
                if not server.clients:
                    server.frame = None
                server.clients += 1
            try:
                self.wfile.write(b"retry: 500\n\n")
                while True:
                    with server.lock:
                        changed = server.lock.wait_for(lambda: server.frame is not last, timeout=interval)
                        # A reconnect can find a frame retained by another
                        # viewer. It needs the same freshness check as a pulse.
                        if server.frame is None or monotonic() - server.last_tick >= 1:
                            return
                        last = server.frame
                    self.wfile.write(last if changed or not pulses else HEARTBEAT)
            finally:
                with server.lock:
                    server.clients -= 1
        except OSError:
            pass


class Page(ThreadingHTTPServer):
    capacity = 8

    allow_reuse_address = False

    def server_bind(self):
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        # HTTPServer.server_bind also asks the system for the name of this address, which can take seconds
        # on an odd network setup. The page only ever serves 127.0.0.1 and nothing reads the name.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def __init__(self, port):
        super().__init__((HOST, port), Handler)
        self.redo = threading.Event()
        self.check = threading.Event()
        self.dock = 0., INTERRUPTED
        self.frame = None
        self.previous = None
        self.last_tick = 0.
        self.clients = 0
        self.lock = threading.Condition()
        self.slots = threading.BoundedSemaphore(self.capacity)

    def handle_error(self, request, client_address):
        # Malformed client input must not reach the console.
        pass

    def process_request(self, request, address):
        # Reserve before ThreadingMixIn creates a handler, including for
        # connections that never send any headers.
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, address)
        except Exception:
            self.slots.release()
            raise

    def process_request_thread(self, request, address):
        try:
            super().process_request_thread(request, address)
        finally:
            self.slots.release()

    def send(self, frame):
        # Scene returns an immutable-by-convention list, often the same
        # object. Different poses can also round to identical commands.
        with self.lock:
            if self.frame is not None and frame == self.previous:
                self.last_tick = monotonic()
                return
            data = json.dumps(frame, separators=(",", ":"), allow_nan=False).encode("ascii")
            self.previous = frame
            self.frame = b"data: " + data + b"\n\n"
            self.last_tick = monotonic()
            self.lock.notify_all()
