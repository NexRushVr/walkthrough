"""Single-use, loopback-only calibration review for one offline replay."""

import base64
from contextlib import contextmanager, suppress
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import secrets
import subprocess
import tempfile
from threading import Event, Lock, Thread
import webbrowser

import cv2
import numpy as np

from . import overlay_fit, replay, video_encode, video_overlay, video_sync, video_tracking
from .video_sync import FPS


ROLES = ['head', 'waist', 'left hand', 'right hand', 'left foot', 'right foot',
         'chest', 'left elbow', 'right elbow', 'left knee', 'right knee']


def suggestions(tracks, first, count):
    """Farthest-point sampling in whole-body pose space, seeded at height extremes."""
    xyz = np.stack([np.reshape(t['p'], (-1, 3))[first:first+count] for t in tracks], axis=1)
    valid = np.stack([np.frombuffer(t['flags'][first:first+count].encode(), np.uint8) == 48
                      for t in tracks], axis=1)
    names = [t['name'] for t in tracks]
    core = [names.index(n) for n in ROLES[:6] if n in names] or list(range(len(names)))
    usable = valid[:, core].sum(axis=1)
    eligible = np.flatnonzero(usable >= max(1, int(np.ceil(.75 * usable.max()))))
    if len(eligible) < 6:
        eligible = np.flatnonzero(usable)
    if len(eligible) < 6:
        raise ValueError('Pick a longer cut with at least six tracked frames.')
    cloud = xyz[eligible][:, core]
    features = np.where(valid[eligible][:, core, None], cloud, np.median(cloud, axis=0)).reshape(len(cloud), -1)
    height = cloud[:, 0, 1]
    chosen = [int(height.argmax())]
    spacing = min(24., count / 12)
    if abs(eligible[height.argmin()] - eligible[chosen[0]]) >= spacing:
        chosen.append(int(height.argmin()))
    # Include one extended pose on each side, when the arms were identified.
    for side in ('left hand', 'right hand'):
        if side in names:
            arm = cloud[:, core.index(names.index(side))]
            reach = np.linalg.norm(arm - cloud[:, 0], axis=1)
            gap = np.min(np.abs(eligible[:, None] - eligible[chosen]), axis=1)
            ok = valid[eligible, names.index(side)] & (gap >= spacing)
            i = int(np.argmax(np.where(ok, reach, -1)))
            if ok.any():
                chosen.append(i)
    while len(chosen) < min(8, len(eligible)):
        distances = np.min([np.linalg.norm(features - features[i], axis=1) for i in chosen], axis=0)
        gap = np.min(np.abs(eligible[:, None] - eligible[chosen]), axis=1)
        score = (distances + .05) * np.minimum(1, gap / spacing)
        chosen.append(int(score.argmax()))
    return sorted(eligible[chosen].tolist())


def number(value, low, high):
    if type(value) is not int or not low <= value <= high:
        raise ValueError(f'Choose a whole frame between {low} and {high}.')
    return value


class MarksConflict(ValueError):
    """The tab is editing an older draft."""


def validate_roles(payload, roles, allowed):
    if (not isinstance(roles, list) or len(roles) != len(payload['tracks'])
            or any(r not in allowed for r in roles) or len(set(roles)) != len(roles)):
        raise ValueError('Give each tracker a different role.')


def set_roles(payload, roles, allowed):
    validate_roles(payload, roles, allowed)
    for t, name in zip(payload['tracks'], roles):
        t.update(name=name, part=name.split()[-1], side=-1 if name.startswith('left ') else
                 int(name.startswith('right ')))
    payload['links'] = video_tracking.links(roles)


class Guide:
    def __init__(self, args, ffmpeg, sources, payload, context, positions, origin, nominal,
                 start, end, total, first, last, *, marks_path=None):
        self.args, self.ffmpeg, self.sources = args, ffmpeg, sources
        self.payload, self.context, self.positions = payload, context, positions
        self.origin, self.nominal = origin, nominal
        self.start, self.end, self.total = start, end, total
        self.count = end - start
        self.names = [t['name'] for t in payload['tracks']]
        self.allowed = list(dict.fromkeys(ROLES + self.names))
        self.done = Event()
        self.marks_path = marks_path
        self.draft = None
        self.revision = 0
        self.selection = self.review = self.approved = None
        self.cache = {}
        self.picture = lru_cache(maxsize=96)(self._picture)
        self.center = np.median(positions, axis=(0, 1)).tolist()
        self.measure(first, last)

    def measure(self, first, last):
        error = None
        try:
            if last - first < 2 * FPS:
                raise ValueError('Choose at least two seconds of movement.')
            matches = video_sync.measure(self.args, self.ffmpeg, first, last, self.nominal,
                                         self.positions, self.start, self.end)
        except (ValueError, OSError, RuntimeError, cv2.error) as exc:
            # A failed motion interval still permits an explicit event pair.
            error = (str(exc).splitlines()[0] if isinstance(exc, (ValueError, RuntimeError)) and str(exc)
                     else 'Could not compare motion. Check the video and FFmpeg.')
            matches = []
            first, last = self.start, self.end
        self.selection = self.session = self.review = None
        self.matches = matches
        self.info = dict(center=self.center, start=self.start, count=self.count, total=self.total, first=first, last=last,
                         origin=self.origin, length=self.payload['frames'], roles=self.names,
                         allowed=self.allowed, links=self.payload['links'], fitOnly=self.args.fit_only,
                         weak=not matches or matches[0].weak, nominal=self.nominal, syncError=error,
                         peaks=[dict(lag=m.offset, score=m.score) for m in matches])
        return self.info

    @staticmethod
    def _jpeg(image):
        jpg = cv2.imencode('.jpg', image, [cv2.IMWRITE_JPEG_QUALITY, 94])[1]
        return base64.b64encode(jpg).decode('ascii')

    def prefetch(self):
        """Warm a bounded cache while the user compares motion. Seeking stays available."""
        count = min(self.count, 20 * FPS)
        cmd = video_overlay.preview_command(self.args, self.ffmpeg, self.start, count)
        size = overlay_fit.WIDTH * overlay_fit.HEIGHT * 3
        remaining = 128 * 1024 * 1024
        try:
            with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  creationflags=replay.NO_WINDOW) as proc:
                with proc.stdout:
                    for f in range(count):
                        raw = proc.stdout.read(size)
                        if len(raw) != size or self.done.is_set():
                            break
                        image = np.frombuffer(raw, np.uint8).reshape(overlay_fit.HEIGHT, overlay_fit.WIDTH, 3)
                        encoded = self._jpeg(image)
                        remaining -= len(encoded)
                        if remaining < 0:
                            break
                        self.cache[self.start+f] = encoded
        except OSError:
            # Single-frame reads will report a decode failure to the user.
            return

    def _picture(self, f):
        # Sync can be measured outside the cut. All frames used for marking
        # and inspection start with the exact same seek as the encoder.
        if f in self.cache:
            return self.cache[f]
        start = self.start if self.start <= f < self.end else f
        return self._jpeg(video_overlay.upright_frame(self.args, self.ffmpeg, start, f - start))

    def pose(self, at):
        if not 0 <= at < self.payload['frames']:
            return None
        return [t['p'][3*at:3*at+3] + [t['flags'][at] == '0'] for t in self.payload['tracks']]

    def choose(self, data):
        if data.get('reviewed') is not True:
            raise ValueError('Compare the movement before continuing.')
        if 'peak' in data:
            index = number(data['peak'], 0, len(self.matches)-1)
            zero = self.nominal + self.matches[index].offset
            choice = dict(peak=index, score=self.matches[index].score)
        else:
            f = number(data['frame'], 0, self.total-1)
            at = number(data['at'], 0, self.payload['frames']-1)
            zero = at - f
            choice = dict(video_frame=f, recording_frame=self.origin+at)
        if zero + self.start < 0 or zero + self.end > self.payload['frames']:
            raise ValueError(video_sync.COVERAGE)
        frames = suggestions(self.payload['tracks'], zero+self.start, self.count)
        self.review = None
        self.selection = dict(**choice, weak=self.info['weak'], first=self.info['first'],
                              last=self.info['last'], id=secrets.token_hex(12))
        self.payload['firstFrame'] = zero
        self.session = dict(frames=frames, id=self.selection['id'])
        return self.session

    def check_revision(self, data):
        base = data.get('baseRevision')
        if type(base) is not int or base != self.revision:
            raise MarksConflict('Another tab saved newer marks. Reload to see them. '
                                'Reloading discards unsaved changes in this tab.')

    def save(self, data):
        """The site lock covers the revision check, replacement and revision advance."""
        self.check_revision(data)
        if not self.selection or data.get('id') != self.selection['id']:
            raise ValueError('Timing changed. Reopen the link to resume.')
        frame = number(data['frame'], 0, self.count-1)
        roles = data['roles']
        rows = overlay_fit.validate(data['rows'], self.count, draft=True)
        validate_roles(self.payload, roles, self.allowed)
        labels = {name.lower(): name for name in roles}
        for row in rows:
            if row[1] not in labels:
                raise ValueError('Choose a tracker for each marked joint.')
            row[1] = labels[row[1]]
        draft = dict(frame=frame, roles=roles, rows=rows)
        path = self.marks_path
        if path is None:
            raise ValueError('Choose an output folder for your marks.')
        stream = tempfile.NamedTemporaryFile(dir=path.parent, prefix='.marks-', delete=False)
        staged = Path(stream.name)
        try:
            with stream:
                stream.write((json.dumps(draft, allow_nan=False) + '\n').encode('ascii'))
                stream.flush()
                os.fsync(stream.fileno())
            if self.draft is None:
                video_encode._publish(staged, path)
            else:
                os.replace(staged, path)
        finally:
            with suppress(OSError):
                staged.unlink(missing_ok=True)
        self.draft = draft
        self.revision += 1
        self.review = None
        set_roles(self.payload, roles, self.allowed)
        return dict(ok=True, revision=self.revision)

    def fit(self, data):
        self.review = None
        if not self.selection or data['id'] != self.selection['id']:
            raise ValueError('Choose the sync again.')
        rows = overlay_fit.validate(data['rows'], self.count)
        set_roles(self.payload, data['roles'], self.allowed)
        fit, xy, valid = video_overlay.projected(self.payload, self.context, rows, self.start, self.count,
                                                 self.args.fit_offsets, review=True)
        zero = (self.origin + self.payload['firstFrame']) / FPS
        fit.update(marks=rows, roles=data['roles'], original_roles=self.names, sync=self.selection,
                   start_frame=self.start, frame_count=self.count, rotate=self.args.rotate, sync_seconds=zero,
                   recording_at_video_zero=zero + fit['correction_seconds'], inputs_sha256=self.sources.hashes,
                   fit_offsets=self.args.fit_offsets, tracker_labels=self.args.tracker_labels)
        key = secrets.token_hex(16)
        self.review = (key, (fit, xy, valid), set())
        return dict(key=key, fit=fit, links=self.payload['links'], replace=overlay_fit.replacements(fit))

    def current(self, data):
        if not self.review or data.get('key') != self.review[0]:
            raise ValueError('The marks or timing changed. Check alignment again.')
        return self.review[1]

    def inspect(self, data):
        fit, xy, valid = self.current(data)
        f = number(data['frame'], 0, self.count-1)
        picture = self.picture(self.start+f)
        marked = {r[0] for r in fit['marks']}
        self.review[2].add(f in marked)
        return dict(image=picture, xy=xy[f].tolist(), valid=valid[f].tolist(),
                    ready=True in self.review[2] and (False in self.review[2] or len(marked) == self.count))

    def approve(self, data):
        fit, xy, valid = self.current(data)
        if fit['issues']:
            raise ValueError('Fix the flagged checks first.')
        if data.get('checked') is not True or True not in self.review[2] or (
                False not in self.review[2] and len({r[0] for r in fit['marks']}) < self.count):
            raise ValueError('Inspect a marked and an unmarked frame, then confirm the alignment.')
        self.verify_inputs()
        fit['approved'] = True
        self.approved = (fit, xy, valid)
        return dict(ok=True)

    def verify_inputs(self):
        self.sources.verify()
        replay._check_steamvr()

    def checked(self):
        if self.approved is None:
            raise ValueError('The overlay has not been approved.')
        self.verify_inputs()
        fit = self.approved[0]
        if (self.args.rotate != fit['rotate'] or self.start != fit['start_frame'] or
                self.count != fit['frame_count'] or self.args.tracker_labels != fit['tracker_labels'] or
                self.args.fit_offsets != fit['fit_offsets'] or
                [t['name'] for t in self.payload['tracks']] != fit['roles'] or
                (self.origin + self.payload['firstFrame']) / FPS != fit['sync_seconds']):
            raise ValueError('Calibration inputs changed. Restart the guide.')
        return self.approved

    def action(self, route, data):
        if self.approved:
            raise ValueError('This review has finished.')
        if route == 'init':
            return dict(self.info, draft=self.draft, session=self.session, revision=self.revision)
        if route in ('measure', 'choose', 'edit', 'fit'):
            self.check_revision(data)
        if route == 'measure':
            return self.measure(number(data['first'], 0, self.total), number(data['last'], 0, self.total))
        if route == 'sync':
            f = number(data['frame'], 0, self.total-1)
            at = number(data['at'], 0, self.payload['frames']-1)
            return dict(image=self.picture(f), event=self.pose(at),
                        poses=[self.pose(self.nominal + f + m.offset) for m in self.matches])
        if route == 'mark':
            f = number(data['frame'], 0, self.count-1)
            return dict(image=self.picture(self.start+f), pose=self.pose(self.payload['firstFrame']+self.start+f))
        if route == 'edit':
            self.review = None
            return {}
        if route == 'save':
            try:
                return self.save(data)
            except OSError as error:
                raise RuntimeError('Could not save the marks file (it may be open in another program). '
                                   'Your marks are still here; close that program and press Save again.') from error
        actions = dict(choose=self.choose, fit=self.fit, inspect=self.inspect, approve=self.approve)
        return actions[route](data)

    def open(self):
        with local_site(self) as url:
            print('Overlay beta - open this private link on this computer:', url, flush=True)
            print('Keep this terminal open. Reopen the link to resume saved marks. Ctrl+C cancels.', flush=True)
            if not self.args.no_browser:
                webbrowser.open(url)
            worker = Thread(target=self.prefetch, daemon=True)
            worker.start()
            try:
                while not self.done.wait(.5):
                    pass
            finally:
                self.done.set()
                worker.join()
        self.cache.clear()
        self.picture.cache_clear()


@contextmanager
def local_site(guide):
    prefix = '/' + secrets.token_urlsafe(32) + '/'
    lock = Lock()
    assets = {prefix + route: ((Path(__file__).parent / file).read_bytes(), mime)
              for route, file, mime in [('', 'overlay.html', 'text/html'), ('overlay.js', 'overlay.js', 'text/javascript')]}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def reply(self, status, body, mime='application/json'):
            self.send_response(status)
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('Content-Security-Policy', "default-src 'self'; img-src data:; style-src 'unsafe-inline'; "
                             "frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
            self.send_header('Content-Type', mime)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def allowed(self):
            return self.headers.get('Host') == host and self.path.startswith(prefix)

        def do_GET(self):
            if not self.allowed() or self.path not in assets:
                return self.reply(404, b'{}')
            self.reply(200, *assets[self.path])

        def do_POST(self):
            if (not self.allowed() or self.headers.get('Origin') != origin or
                    self.headers.get('Content-Type') != 'application/json'):
                return self.reply(403, b'{}')
            try:
                size = int(self.headers.get('Content-Length', '0'))
                if not 0 < size <= 1024*1024:
                    raise ValueError('Invalid request size.')
                data = json.loads(self.rfile.read(size))
                if not isinstance(data, dict):
                    raise ValueError('Invalid request.')
                with lock:
                    result = guide.action(self.path[len(prefix):], data)
                    try:
                        self.reply(200, json.dumps(result, allow_nan=False).encode())
                    except OSError:
                        if guide.approved:
                            print('Approval saved. The tab disconnected. Continuing the export.', flush=True)
                    finally:
                        if guide.approved:
                            guide.done.set()
            except MarksConflict as error:
                self.reply(409, json.dumps(dict(error=str(error))).encode())
            except (ValueError, RuntimeError) as error:
                self.reply(400, json.dumps(dict(error=str(error))).encode())
            except (TypeError, KeyError, OverflowError, OSError):
                self.reply(400, b'{"error":"Check the input files and frame numbers."}')

    with ThreadingHTTPServer(('127.0.0.1', 0), Handler) as server:
        host = f'127.0.0.1:{server.server_port}'
        origin = 'http://' + host
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield origin + prefix
        finally:
            server.shutdown()
            thread.join()
