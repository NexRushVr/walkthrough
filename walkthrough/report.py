"""Shared cache, geometry and self-contained HTML report helpers."""
from html import escape
from itertools import count
import ctypes
import hashlib
import json
import math
import os
import re

import numpy as np

from .replay import InputError


SCHEMA_VERSION = 7
SCHEMA_TAG = f'<meta name="walkthrough-schema" content="{SCHEMA_VERSION}">'
REPORTS = ('body_roles', 'loss_map', 'occlusion_map', 'light_planes', 'driver_log')
# Data files added after the first reports. Each is checked like the analysis reports whenever it is present,
# and required whenever its page is used.
OPTIONAL = ('timeline', 'role_map')
# Every data file of a report set.
DATA_STEMS = (*REPORTS, *OPTIONAL)


# Fixed report-set messages. They name no path, so the desktop app shows them as they are.
MIXED_COPY = ('These report files mix an anonymized copy with a private one. '
              'Copy the whole report folder again, or run the report again.')
OTHER_SESSIONS = 'These report files come from different sessions. Run the report again.'
OTHER_RUN_ROOM = 'The 3D room page is not from this run. Run the report again.'
MISSING_PAGE = '{} is missing from the report folder. Run the report again.'


def recording_time(seconds, digits=0):
    """Round the whole instant before splitting it so the seconds never read 60."""
    if seconds is None:
        return 'Unknown'
    unit = 10 ** digits
    minutes, ticks = divmod(round(abs(seconds) * unit), 60 * unit)
    whole, fraction = divmod(ticks, unit)
    suffix = f'.{fraction:0{digits}d}' if digits else ''
    return f'{"-" if seconds < 0 else ""}{minutes}:{whole:02}{suffix}'


class OldReport(InputError):
    def __init__(self, message='Incompatible Walkthrough report. Run the report again.'):
        super().__init__(message)


def check_report(data):
    """Reject incompatible reports before interpreting fields or rebuilding a page."""
    if not isinstance(data, dict) or data.get('schema_version') != SCHEMA_VERSION:
        raise OldReport()
    return data


def load_optional(folder, stem):
    path = folder / f'{stem}.json'
    return check_report(json.loads(path.read_bytes())) if path.is_file() else None


def shared_session(session):
    """The session ID of an anonymized copy.

    One way: the shared ID does not give the private one, so a shared report no longer carries the ID that
    the private report shows. Fixed, so the same inputs still build the same shared report. Whoever holds
    the private report can still match the two by the tracked positions themselves.
    """
    return hashlib.sha256(f'walkthrough shared copy\0{session}'.encode()).hexdigest()[:16]


def same_session(a, b):
    """Whether two report files come from the same tracked positions, also when one is the shared copy."""
    def shared(data):
        session = data.get('session_id')
        return session if data.get('anonymized') is True or not isinstance(session, str) else shared_session(session)

    first, second = a.get('session_id'), b.get('session_id')
    # Shared copies made before they had their own ID carry the private one.
    return bool(first) and bool(second) and (first == second or shared(a) == shared(b))


def load_timeline(folder):
    return load_optional(folder, 'timeline')


def load_reports(folder, *, pages=()):
    reports, _ = load_report_set(folder, pages=pages)
    return reports


def load_report_set(folder, *, pages=()):
    reports, extras = validated_reports(folder, pages=pages)
    return reports, extras['timeline']


def validated_reports(folder, *, pages=()):
    """Validate the report set, including any finished pages that will be reused."""
    reports = [check_report(json.loads((folder / f'{stem}.json').read_bytes())) for stem in REPORTS]
    extras = {stem: load_optional(folder, stem) for stem in OPTIONAL}
    if any(data is None and f'{stem}.html' in pages for stem, data in extras.items()):
        raise OldReport()
    checked = [*reports, *(data for data in extras.values() if data is not None)]
    if len({(data.get('session_id'), data.get('run_id'), data.get('recording')) for data in checked}) != 1:
        if (all(same_session(checked[0], data) for data in checked)
                and len({data.get('anonymized') is True for data in checked}) != 1):
            raise OldReport(MIXED_COPY)
        raise OldReport(OTHER_SESSIONS)
    for name in pages:
        try:
            page = (folder / name).open('rb')
        except FileNotFoundError:
            raise OldReport(MISSING_PAGE.format(name)) from None
        with page:
            if SCHEMA_TAG.encode() not in page.read(512):
                raise OldReport()
    return reports, extras


def lower_priority():
    """Run local Windows analysis at BelowNormal and verify the priority."""
    if os.name != 'nt':
        return
    from ctypes import wintypes

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.SetPriorityClass.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.GetPriorityClass.argtypes = (wintypes.HANDLE,)
    process = kernel.GetCurrentProcess()
    below_normal = 0x4000
    if not kernel.SetPriorityClass(process, below_normal) or kernel.GetPriorityClass(process) != below_normal:
        raise ctypes.WinError(ctypes.get_last_error())


def quat_to_matrix(q):
    q = np.asarray(q, dtype=np.float64)
    q = q / np.linalg.norm(q, axis=-1, keepdims=True)
    w, x, y, z = q[..., 0], q[..., 1], q[..., 2], q[..., 3]
    r = np.empty(q.shape[:-1] + (3, 3))
    r[..., 0, 0] = 1 - 2 * (y * y + z * z)
    r[..., 0, 1] = 2 * (x * y - w * z)
    r[..., 0, 2] = 2 * (x * z + w * y)
    r[..., 1, 0] = 2 * (x * y + w * z)
    r[..., 1, 1] = 1 - 2 * (x * x + z * z)
    r[..., 1, 2] = 2 * (y * z - w * x)
    r[..., 2, 0] = 2 * (x * z - w * y)
    r[..., 2, 1] = 2 * (y * z + w * x)
    r[..., 2, 2] = 1 - 2 * (x * x + y * y)
    return r


def load(path, *fields):
    with np.load(path, allow_pickle=False) as f:
        info = json.loads(str(f['info']))
        return info, {k: f[k] for k in fields}


def good_poses(pos, kind, bases):
    """Keep only direct fresh poses and exclude positions far outside the solved room."""
    if not len(bases):
        return (kind == 1) & np.isfinite(pos).all(axis=-1)
    lo = bases.min(axis=0) - [2., 4., 2.]
    hi = bases.max(axis=0) + [2., 1.5, 2.]
    return (kind == 1) & np.isfinite(pos).all(axis=-1) & ((lo <= pos) & (pos <= hi)).all(axis=-1)


def pct(n, d):
    return round(100 * float(n) / float(d), 4) if d else None


def angle(v):
    """Room bearing: 0 along -z, 90 along +x."""
    return np.arctan2(v[..., 0], -v[..., 1])


def wrap(a):
    return (a + np.pi) % (2 * np.pi) - np.pi


def deg(a):
    return round(float(np.degrees(a)) % 360, 2)


def groups(indices, *values):
    keys, inverse = np.unique(indices, axis=0, return_inverse=True)
    return keys, [np.bincount(inverse, weights=v, minlength=len(keys)).astype(int) for v in values]


def walk_voxels(start, end, size):
    """3D grid traversal on a segment. Excludes the base and the observed endpoint voxels.

    Plain floats, not three-element NumPy arrays: the coverage carve walks tens of thousands of rays, and the
    per-step array overhead was most of its time. The arithmetic is the same IEEE double math, step for step.
    """
    if not (isinstance(size, (int, float)) and math.isfinite(size) and size):
        # NumPy scalars, zero and non-finite sizes keep the array arithmetic they always had.
        yield from _walk_voxels_arrays(np.asarray(start, float) / size, np.asarray(end, float) / size)
        return
    start, end = [float(value) / size for value in start], [float(value) / size for value in end]
    if not all(map(math.isfinite, (*start, *end))):
        yield from _walk_voxels_arrays(start, end)
        return
    cell = [math.floor(value) for value in start]
    stop = [math.floor(value) for value in end]
    step, delta, t = [0, 0, 0], [math.inf] * 3, [math.inf] * 3
    for axis in range(3):
        span = end[axis] - start[axis]
        if span:
            step[axis] = 1 if span > 0 else -1
            delta[axis] = 1 / abs(span)
            t[axis] = ((cell[axis] + 1 if span > 0 else cell[axis]) - start[axis]) / span
    while cell != stop:
        active = [axis for axis in range(3) if cell[axis] != stop[axis]]
        crossing = min(t[axis] for axis in active) + 1e-10
        for axis in active:
            if t[axis] <= crossing:
                cell[axis] += step[axis]
                t[axis] += delta[axis]
        if cell != stop:
            yield tuple(cell)


def _walk_voxels_arrays(start, end):
    """The original array walk, for unusual sizes and inputs that are not finite."""
    start, end = np.asarray(start, float), np.asarray(end, float)
    cell, stop = np.floor(start).astype(int), np.floor(end).astype(int)
    step = np.sign(end - start).astype(int)
    delta = np.divide(1, abs(end - start), out=np.full(3, np.inf), where=step != 0)
    face = np.where(step > 0, cell + 1, cell)
    t = np.divide(face - start, end - start, out=np.full(3, np.inf), where=step != 0)
    while not np.array_equal(cell, stop):
        active = cell != stop
        crossing = np.min(t[active])
        axes = active & (t <= crossing + 1e-10)
        cell[axes] += step[axes]
        t[axes] += delta[axes]
        if not np.array_equal(cell, stop):
            yield tuple(map(int, cell))


def fmt(x, places=2):
    return '—' if x is None else f'{x:,.{places}f}'


def letters(index):
    """1 is A, 26 is Z and 27 is AA."""
    chars = []
    while index:
        index, remainder = divmod(index - 1, 26)
        chars.append(chr(ord('A') + remainder))
    return ''.join(reversed(chars))


def unnumbered(index):
    """The letter of a base station without a known channel: K, L, M... A number would be taken for a channel, and so
    would A, b and c, the channels of 1.0 stations."""
    return letters(index + 10)


def room_stations(info):
    """The replay assigns channels only to stations it heard. Keep the layout for older and 1.0 recordings."""
    heard = {s for s, ch in zip(info['stations'], info.get('channels', ())) if ch}
    return heard or set(info['stations'])


def unused(base):
    """A saved station with neither a measured channel nor any activity. Missing fields prove neither."""
    if not isinstance(base, dict):
        return False
    channel, active = base.get('channel'), base.get('active_s')
    return type(channel) is int and channel == 0 and type(active) in (int, float) and active == 0


def base_labels(stations, channels):
    """The labels a shared report stores: by channel, kept distinct when bases share a channel (a, b, ...)."""
    unknown = count(1)
    names = [f'Base ch {ch}' if type(ch) is int and ch > 0 else f'Base {unnumbered(next(unknown))}' for ch in channels]
    counts = {name: names.count(name) for name in names}
    seen = {}
    for i, name in enumerate(names):
        if counts[name] > 1:
            seen[name] = seen.get(name, 0) + 1
            names[i] = f'{name}{letters(seen[name]).lower()}'
    return dict(zip(stations, names))


STATION_SERIAL = re.compile(r'\bLHB-[0-9A-F]{8}\b', re.IGNORECASE)
# "Base 2" was the second station of the list in older shared reports, whatever its channel.
STATION_LABEL = re.compile(r'\bBase (?:ch (\d+[a-z]*)|(\d{1,9})|([A-Z]{1,2}))\b')


def station_name(text, names=None):
    """Name base stations as people read it, in a label or a sentence: "Base station 9" is the one on channel 9.

    Report data keeps its labels: "Base ch 9", or "Base K" for a station without a known channel. A private report
    holds serials. names, from station_names(), turns them into the same names."""
    if names:
        text = STATION_SERIAL.sub(lambda found: names.get(found[0].upper(), found[0]), text)
    return STATION_LABEL.sub(lambda found: 'Base station ' + (found[1] or found[3] or unnumbered(int(found[2]))), text)


def station_names(stations, channels):
    """{stored station: its name on every page}. A station without a known channel keeps its serial."""
    names = {}
    for station, label in base_labels(stations, channels).items():
        shown = station_name(str(station))
        names[station] = station_name(label) if shown == station and label.startswith('Base ch ') else shown
    return names


def mapped_names(bases, pairs=()):
    """station_names() from the coverage report, the one that knows the channels.

    pairs of the laser timing report know more: the channel of a station that the room map lacks, or that the replay
    of a few seconds did not name yet."""
    bases = bases if isinstance(bases, dict) else {}
    names = station_names(bases, [row.get('channel') if isinstance(row, dict) else None for row in bases.values()])
    for pair in pairs:
        station = pair.get('base') or ''
        if STATION_SERIAL.fullmatch(station) and names.get(station, station) == station and pair.get('channel'):
            names[station] = f"Base station {pair['channel']}"
    return names


def station_marker(station, names=None, short=True):
    """The name beside its place on a map. A serial without a known channel is long there: its last four letters do."""
    shown = station_name(station, names)
    return shown[-4:] if short and shown == station else shown


def table(head, rows, anchor=None, *, names=None):
    header = ''.join(f'<th scope="col">{escape(str(h))}</th>' for h in head)
    parts = []
    for i, row in enumerate(rows):
        marker = f' id="{escape(anchor)}-{i}"' if anchor else ''
        parts.append(f'<tr{marker}>' + ''.join(f'<td>{escape(station_name(str(v), names))}</td>' for v in row) + '</tr>')
    body = ''.join(parts)
    return f'<div class="scroll"><table><thead><tr>{header}</tr></thead><tbody>{body}</tbody></table></div>'


def map_svg(series, markers, labels, flip_y=False, *, spots=()):
    """Scaled engineering drawing. Series contain (x, y, width, opacity, hover text)."""
    xy = [(x, y) for _, pts in series for x, y, _, _, _ in pts] + [(x, y) for x, y, _ in markers]
    if not xy:
        return '<p>No positions passed the coverage checks.</p>'
    a = np.asarray(xy)
    lo, hi = a.min(axis=0) - 0.35, a.max(axis=0) + 0.35
    scale = min(540 / (hi[0] - lo[0]), 330 / (hi[1] - lo[1]))
    width, height = (hi - lo) * scale

    def px(x):
        return (x - lo[0]) * scale + 54

    def py(y):
        return (hi[1] - y if flip_y else y - lo[1]) * scale + 26

    parts = [f'<svg class="map" role="img" aria-label="{escape(" and ".join(labels))}" '
             f'viewBox="0 0 {width + 90:.1f} {height + 73:.1f}">']
    step = max(0.5, math.ceil(max(hi - lo) / 10))
    for x in np.arange(math.ceil(lo[0] / step) * step, hi[0], step):
        at = px(x)
        parts.append(f'<path d="M{at:.1f},26 v{height:.1f}"/><text x="{at:.1f}" y="{height+43:.1f}" '
                     f'text-anchor="middle">{x:g}</text>')
    for y in np.arange(math.ceil(lo[1] / step) * step, hi[1], step):
        at = py(y)
        parts.append(f'<path d="M54,{at:.1f} h{width:.1f}"/><text x="47" y="{at+4:.1f}" '
                     f'text-anchor="end">{y:g}</text>')
    for style, pts in series:
        for x, y, size, opacity, description in pts:
            side = scale * size
            parts.append(f'<rect class="{style}" x="{px(x)-side/2:.1f}" y="{py(y)-side/2:.1f}" '
                         f'width="{side:.1f}" height="{side:.1f}" opacity="{opacity:.2f}">'
                         f'<title>{escape(description)}</title></rect>')
    for x, y, label in markers:
        label = station_name(label)
        # To the right of its dot. To the left where it would leave the picture (about 7 px a letter) and has more room.
        at, left = px(x), px(x) + 8 + 7.2 * len(label) > width + 90 and px(x) > width / 2 + 45
        anchor = f'x="{at-8:.1f}" text-anchor="end"' if left else f'x="{at+8:.1f}"'
        parts.append(f'<circle class="base" cx="{at:.1f}" cy="{py(y):.1f}" r="5">'
                     f'<title>{escape(label)}</title></circle><text class="base-label" {anchor} '
                     f'y="{py(y)-7:.1f}">{escape(label)}</text>')
    for i, x, y, label, old in spots:
        cx, cy = px(x), py(y)
        right = cx < width / 2 + 54
        fill = 'var(--card)' if old else '#e34545'
        parts.append(f'<g id="spot-{i}" class="pin"><circle cx="{cx:.1f}" cy="{cy:.1f}" r="7" fill="{fill}" stroke="#e34545" stroke-width="3"/>'
                     f'<text class="base-label" x="{cx + (12 if right else -12):.1f}" y="{cy-9:.1f}" '
                     f'text-anchor="{"start" if right else "end"}" style="font-weight:bold">{escape(label)}</text></g>')
    parts.append(f'<text x="{width/2+54:.1f}" y="{height+65:.1f}" text-anchor="middle">{escape(labels[0])}</text>'
                 f'<text x="10" y="16">{escape(labels[1])}</text></svg>')
    return ''.join(parts)


STYLE = '''
:root{color-scheme:light;--bg:#f6f6f1;--card:#fff;--ink:#172520;--muted:#485955;--line:#d4ddd7;
--visited:#617985;--blue:#0b70a8;--hot:#bb410f;--lit:#188260;--block:#8121ac}
@media(prefers-color-scheme:dark){:root:not([data-theme=light]){color-scheme:dark;--bg:#101916;--card:#19241f;
--ink:#e3eee9;--muted:#b1c1b9;--line:#42524b;--visited:#a1b4c2;--blue:#64c9f5;--hot:#ff9a62;--lit:#6fd9a1;--block:#dda3ff}}
:root[data-theme=dark]{color-scheme:dark;--bg:#101916;--card:#19241f;--ink:#e3eee9;--muted:#b1c1b9;--line:#42524b;
--visited:#a1b4c2;--blue:#64c9f5;--hot:#ff9a62;--lit:#6fd9a1;--block:#dda3ff}
*{box-sizing:border-box}body{margin:auto;max-width:1120px;padding:24px;background:var(--bg);color:var(--ink);
font:16px/1.5 system-ui,sans-serif}h1,h2,h3{line-height:1.2}h1{font-size:clamp(28px,6vw,44px);margin:25px 0 8px}
p{max-width:85ch}.sub{margin:0;color:var(--muted)}button{float:right;cursor:pointer;border:1px solid var(--line);
border-radius:6px;color:var(--ink);background:var(--card);padding:7px 12px;font:inherit}
section,details{padding:14px 18px;margin:16px 0;border:1px solid var(--line);border-radius:8px;background:var(--card)}
summary{cursor:pointer;font-weight:650}h2,h3{margin-top:12px}.scroll{overflow:auto}table{border-collapse:collapse;width:100%;
font-size:.92rem;font-variant-numeric:tabular-nums}th,td{padding:6px 9px;border-bottom:1px solid var(--line);text-align:left}
th{white-space:nowrap}.maps{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(400px,100%),1fr));gap:12px}
.map{width:100%;max-height:430px}.map text{font:12px system-ui;fill:var(--muted)}.map path{fill:none;stroke:var(--line)}
.map .base-label{paint-order:stroke;stroke:var(--card);stroke-width:3px}.base{fill:var(--ink)}.visit{fill:var(--visited)}
.loss{fill:var(--blue)}.shadow,.hot{fill:var(--hot)}.lit{fill:var(--lit)}.block{fill:var(--block)}
:target{outline:3px solid var(--blue);outline-offset:-3px;scroll-margin-top:4rem}
.key{display:inline-block;width:.8em;height:.8em;margin-left:.6em;border-radius:2px}.plots{margin-top:10px}
'''


def html_page(title, recording, body):
    from .glossary import annotate

    body = annotate(body)
    return f'''<!doctype html><html lang="en"><meta charset="utf-8">{SCHEMA_TAG}
<meta name="viewport" content="width=device-width, initial-scale=1"><title>{escape(title)}</title>
<style>{STYLE}</style><body><button id="theme" type="button">Toggle theme</button>
<header><h1>{escape(title)}</h1><p class="sub">{escape(recording)}</p></header>
<main>{body}</main><script>
function showEvidence(){{
  const row=document.getElementById(location.hash.slice(1));
  if(!row)return;
  for(let p=row.parentElement;p;p=p.parentElement)if(p.tagName==='DETAILS')p.open=true;
  row.scrollIntoView({{block:'center'}});
}}
addEventListener('hashchange',showEvidence);
showEvidence();
document.getElementById('theme').onclick=()=>{{
const e=document.documentElement;
const dark=e.dataset.theme?e.dataset.theme==='dark':matchMedia('(prefers-color-scheme:dark)').matches;
e.dataset.theme=dark?'light':'dark';
}};
</script></body></html>'''


_PAGE_STAMP = re.compile(rb'<meta name="walkthrough-sha256" content="([0-9a-f]{64})">')
_JSON_STAMP = re.compile(rb'"walkthrough_sha256":"([0-9a-f]{64})",')


def _digest(path, session, content, tail=None):
    # Bind identical-looking pages to their filename and the position hash of their run.
    digest = hashlib.sha256(f'{path.name}\0{session}\0'.encode())
    digest.update(content)
    if tail is not None:
        for chunk in iter(lambda: tail.read(1 << 20), b''):
            digest.update(chunk)
    return digest.hexdigest().encode()


def _text_bytes(text):
    # Match the text writers' native newlines. Inventory checks the actual bytes on disk.
    return text.replace('\n', os.linesep).encode('utf-8')


def run_digest(session, documents):
    """Tie the data files of one run together beyond its tracked positions.

    documents maps each data file's stem to its final content. Two recordings can replay to the same positions
    and still differ, for example in their driver logs or saved-room use. The digest covers every document as
    written, in stem order, so private and anonymized reports use the same canonical order. Anonymizing
    recomputes it from the redacted documents, so a shared report's digest never depends on a replaced name.
    """
    digest = hashlib.sha256(f'{session}\0'.encode())
    for stem in sorted(documents):
        payload = {key: value for key, value in documents[stem].items()
                   if key not in ('walkthrough_sha256', 'run_id')}
        digest.update(f'{stem}\0'.encode())
        digest.update(json.dumps(payload, sort_keys=True, allow_nan=False, separators=(',', ':')).encode())
    return digest.hexdigest()[:16]


def write_json(path, data, *, mode='wb'):
    payload = data.copy()
    payload.pop('walkthrough_sha256', None)
    raw = _text_bytes(json.dumps(payload, allow_nan=False, separators=(',', ':')) + '\n')
    digest = _digest(path, data.get('session_id', ''), raw)
    with path.open(mode) as output:
        output.write(b'{"walkthrough_sha256":"' + digest + b'",' + raw[1:])


def write_page(path, content, session, *, mode='wb'):
    """Stamp a freshly rendered page, including the 3D viewer's native byte output."""
    raw = _text_bytes(content) if isinstance(content, str) else content
    tag = SCHEMA_TAG.encode()
    offset = raw.index(tag, 0, 512) + len(tag)
    # A staged page can acquire its session ID or final demo styling after rendering.
    if previous := _PAGE_STAMP.match(raw, offset):
        raw = raw[:offset] + raw[previous.end():]
    stamp = b'<meta name="walkthrough-sha256" content="' + _digest(path, session, raw) + b'">'
    with path.open(mode) as output:
        output.write(raw[:offset])
        output.write(stamp)
        output.write(memoryview(raw)[offset:])


def verifies(path, session):
    """Verify the exact payload, including whitespace and any trailing edits."""
    with path.open('rb') as source:
        header = source.read(1024)
        if path.suffix == '.json':
            match = _JSON_STAMP.match(header, 1) if header.startswith(b'{') else None
        else:
            tag = SCHEMA_TAG.encode()
            start = header.find(tag, 0, 512)
            match = _PAGE_STAMP.match(header, start + len(tag)) if start >= 0 else None
        if not match:
            return False
        unsigned = header[:match.start()] + header[match.end():]
        return match[1] == _digest(path, session, unsigned, source)


def write_report(out, stem, title, data, body, *, replace=False):
    out.mkdir(parents=True, exist_ok=True)
    data_path, page_path = (out / f'{stem}.{ext}' for ext in ('json', 'html'))
    if not replace and (data_path.exists() or page_path.exists()):
        raise FileExistsError(f'{stem} outputs exist in {out}; choose a new output directory')
    data['schema_version'] = SCHEMA_VERSION
    mode = 'wb' if replace else 'xb'
    write_json(data_path, data, mode=mode)
    write_page(page_path, html_page(title, data['recording'], body), data.get('session_id', ''), mode=mode)
    return data_path
