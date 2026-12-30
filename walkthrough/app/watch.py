"""The selected interruption or jump, in the same page as its answer."""

from math import cos, pi, sin
from time import monotonic

from imgui_bundle import IM_COL32, imgui
import numpy as np

from walkthrough import body_names, verdicts, wear
from walkthrough.report import recording_time

from . import home, pictures, theme, tips

RED = IM_COL32(255, 102, 102, 255)
MINT = IM_COL32(99, 223, 197, 255)
RAY = IM_COL32(99, 223, 197, 140)


def selection(app, *, detail=False):
    source = getattr(app.data, 'motion', None)
    if source is None:
        return None
    lead = app.data.cards['Tracking']
    kind = None
    if app.tab == 'Timeline' and detail:
        if app.focus_evidence:
            kind = app.focus_evidence['kind']
        device, at = app.focus_device, app.focus_time
    else:
        if app.tab == 'Timeline' and lead.behind and (app.focus_device, app.focus_time) == lead.second:
            lead = lead.behind
        if lead.live:
            return None
        kind = lead.kind or 'loss'
        device, at = lead.device, lead.moment
    if device in source.devices and at is not None:
        return next((e for e in source.events if e['device'] == device and abs(e['start_s'] - at) < .00001
                     and (not kind or e['kind'] == kind)), None)


def open_clip(app, event):
    app.player = Player(app.data.motion.clip(event), app.data.body, app.data.replay)
    app.reset_scroll = True
    app.wake()


def button(app):
    if (event := selection(app, detail=True)) and tips.button('Watch it'):
        open_clip(app, event)


def _links(roles, visible=None):
    """Connect measured points only. Two elbows without a side cannot pick a hand."""
    names = [name for name, _ in roles]
    unique = {role: i for i, role in enumerate(names) if role and names.count(role) == 1
              and (visible is None or i in visible)}
    chains = [['head', 'chest', 'waist']]
    for side in ('left ', 'right '):
        chains.append(['chest' if 'chest' in unique else 'head', side + 'elbow', side + 'hand'])
        chains.append(['waist', side + 'knee', side + 'foot'])
    for chain in chains:
        indices = [(n, unique[role]) for n, role in enumerate(chain) if role in unique]
        for (i, a), (j, b) in zip(indices, indices[1:]):
            direct = j == i + 1 and (names[a] != 'head' or names[b] == 'chest')
            yield a, b, direct and roles[a][1] and roles[b][1]


def _first_view(clip, cloud):
    """Favor a clear view of the target at the start and through the marked move."""
    mark = clip.event['start_s']
    angles = np.arange(24) * pi / 12
    side = np.array([np.cos(angles), np.zeros_like(angles), -np.sin(angles)])
    depth = np.array([np.sin(angles), np.zeros_like(angles), np.cos(angles)])
    score = np.zeros_like(angles)
    for t in (clip.begin, mark-.1, mark, mark+.1):
        frame = clip.frame(min(clip.end, max(clip.start, t)))
        others = {**frame.ghosts, **frame.points}
        target = others.pop(clip.target, None)
        if target is None or not others:
            continue
        body = np.array(list(others.values()))
        delta = np.array(target) - body
        ahead = delta @ depth
        gap = np.hypot(delta @ side, delta[:, 1:2] - .12*ahead)
        score += np.minimum(gap.min(axis=0), .35) - .1*((gap < .18) & (ahead < 0)).sum(axis=0)
        # Avoid stacking both legs or both arms in the same silhouette.
        i, j = np.triu_indices(len(body), 1)
        if len(i):
            pairs = body[i] - body[j]
            overlap = np.hypot(pairs @ side, pairs[:, 1:2] - .12*(pairs @ depth))
            score -= .04*np.maximum(0., 1.-overlap/.18).sum(axis=0)
    for a, b in clip.jumps:
        xyz = clip.tracks[clip.target].xyz
        travel = xyz[b] - xyz[a-1]
        if np.isfinite(travel).all():
            score += 6*np.minimum(abs(travel @ side), .35)
    if len(cloud):
        # A wide sweep seen sideways would shrink the whole figure on a short page.
        width = np.ptp(cloud[::10] @ side, axis=0)
        score *= np.minimum(1., 2.6/(width+.5))
    return float(angles[score.argmax()]), .12


def _floor(cloud, floor, yaw):
    """A fixed patch just under the movement. Fit its corners along with every measured pose."""
    c, s = cos(yaw), sin(yaw)
    axes = np.array([[c, -s], [s, c]])
    footprint = cloud[:, (0, 2)] @ axes.T
    lo, hi = footprint.min(axis=0)-.16, footprint.max(axis=0)+.16

    def at(u, v):
        return c*u+s*v, floor, c*v-s*u

    def ticks(a, b):
        return np.linspace(a, b, max(3, min(12, round((b-a)/.48)+1)))

    for u in ticks(lo[0], hi[0]):
        yield at(u, lo[1]), at(u, hi[1])
    for v in ticks(lo[1], hi[1]):
        yield at(lo[0], v), at(hi[0], v)


class Player:
    def __init__(self, clip, body, replay=None, *, now=None):
        self.clip = clip
        self.time, self.last = clip.begin, monotonic() if now is None else now
        self.hold, self.refocus = 0., False
        self.playing, self.loop, self.slow = True, True, False
        self.roles = roles = [verdicts._role(body.get('devices', {}).get(d)) for d in clip.devices]
        role, known = roles[clip.target]
        self.name = role.capitalize() if known else body_names.possibly(role) if role else clip.devices[clip.target]
        self.subject = 'Your ' + role if known else 'This tracker'
        self.links = list(_links(roles))
        self.off = [wear.spans(replay, d) for d in clip.devices]
        self.floor = (body.get('floor') or {}).get('y_m')
        self.head = next((i for i, (name, _) in enumerate(roles) if name == 'head'), None)
        # One camera for the clip. No following a jump or zooming in as a tracker disappears.
        samples = []
        for track in clip.tracks:
            a, b = track.times.searchsorted([clip.start, clip.end + .001])
            if a and track.last[a-1] >= 0:
                a = track.last[a-1]  # last known position if already missing when the clip opens
            samples.append(track.xyz[a:b])
        cloud = np.concatenate(samples)
        cloud = cloud[np.isfinite(cloud).all(axis=1)]
        self.initial = self.yaw, self.pitch = _first_view(clip, cloud)
        self.grid = []
        if self.floor is not None and len(cloud):
            self.grid = list(_floor(cloud, self.floor, self.yaw+.09))
            cloud = np.vstack((cloud, *self.grid))
        self.cloud = np.ascontiguousarray(cloud.T, np.float32) if len(cloud) else np.zeros((3, 1))
        self.camera = None

    def tick(self, now):
        if self.playing:
            rate = .25 if self.slow else 1.
            length = (self.clip.end - self.clip.start) / rate
            elapsed = (self.time - self.clip.start) / rate + self.hold + (now - self.last)
            if self.loop:
                elapsed %= length + .65  # the same short rest at either speed
            elif elapsed >= length:
                self.playing = False
            self.hold = max(0., elapsed - length) if self.playing else 0.
            self.time = self.clip.end if elapsed >= length else self.clip.start + elapsed * rate
        self.last = now

    def project(self, x, y, w, h):
        c, s, up, flat = cos(self.yaw), sin(self.yaw), sin(self.pitch), cos(self.pitch)
        key = self.yaw, self.pitch
        if self.camera != key:
            self.camera = key
            plane = np.array([[c, 0., -s], [s*up, -flat, c*up]], np.float32) @ self.cloud
            lo, hi = plane.min(axis=1), plane.max(axis=1)
            self.centre = ((lo + hi) / 2).tolist()
            self.span = (hi - lo).tolist()
        dx, dy = self.centre
        self.scale = scale = min(w / max(1., self.span[0]+.28), h / max(1., self.span[1]+.28))

        self.facing = s*flat, up, c*flat

        def point(p):
            a, b, d = p
            return (x + w/2 + scale*(a*c - d*s - dx),
                    y + h/2 + scale*((a*s + d*c)*up - b*flat - dy))
        return point


def _ring(draw, point, radius, color, k):
    x, y = point
    draw.add_circle(point, radius, pictures.NAVY, thickness=4*k)
    for i in range(8):
        a = i * .7854
        draw.add_line((x + radius*cos(a), y + radius*sin(a)),
                      (x + radius*cos(a+.45), y + radius*sin(a+.45)), color, 2.5*k)


def _rays(draw, start, frame, clip, point, box, k):
    """When a station is outside the view, put its number where the ray leaves the picture."""
    x, y = start
    left, top, right, bottom = box
    labels = []
    for name in frame.rays:
        end = point(clip.bases[name])
        draw.add_line(start, end, RAY, 1.7*k)
        dx, dy = end[0] - x, end[1] - y
        reach = min(1., ((right if dx > 0 else left) - x) / dx if dx else 1.,
                    ((bottom if dy > 0 else top) - y) / dy if dy else 1.)
        a, b = x + reach*dx, y + reach*dy
        if (a-x)**2 + (b-y)**2 > (34*k)**2 and all(abs(a-u) > 38*k or abs(b-v) > 28*k for u, v in labels):
            labels.append((a, b))
            draw.add_rect_filled((a-17*k, b-13*k), (a+17*k, b+13*k), IM_COL32(20, 63, 67, 255), 6*k)
            pictures.label(draw, a, b-11*k, name, MINT, anchor=.5)


# Shade from the upper left. The dark rim also separates crossing limbs.
PEARL = (IM_COL32(77, 99, 129, 255), IM_COL32(144, 167, 195, 255),
         IM_COL32(188, 206, 227, 255), IM_COL32(220, 231, 242, 255))
BLUE = (IM_COL32(35, 74, 125, 255), IM_COL32(50, 108, 178, 255),
        IM_COL32(79, 147, 223, 255), IM_COL32(117, 183, 252, 255))


def _capsule(draw, a, b, radius, colors, taper=1.):
    dx, dy = b[0]-a[0], b[1]-a[1]
    length = max(.01, (dx*dx + dy*dy)**.5)
    for color, size, shift in zip(colors, (1., .91, .74, .46), (0., -.05, -.19, -.30)):
        r, d = radius*size, radius*shift
        start = a[0]+d*.6, a[1]+d
        end = b[0]+d*.6*taper, b[1]+d*taper
        draw.add_circle_filled(start, r, color)
        if a != b:
            if taper == 1. or length < r:
                draw.add_line(start, end, color, 2*r*taper)
            else:
                nx, ny = -dy*r/length, dx*r/length
                u, v = start
                x, y = end
                draw.add_quad_filled((u+nx, v+ny), (u-nx, v-ny), (x-nx*taper, y-ny*taper),
                                     (x+nx*taper, y+ny*taper), color)
            draw.add_circle_filled(end, r*taper, color)


def _body(draw, player, frame, points, k):
    off = {i for i, spans in enumerate(player.off) if any(a <= player.time <= b for a, b, _ in spans)}
    visible = points.keys() - off
    links = player.links if len(visible) == len(player.roles) else list(_links(player.roles, visible))
    dx, dy, dz = player.facing
    depth = {i: x*dx + y*dy + z*dz for i, (x, y, z) in frame.points.items()}
    scale = player.scale
    for a, b, known in sorted(links, key=lambda link: depth[link[0]] + depth[link[1]]):
        role = player.roles[b][0].split()[-1]
        radius = {'waist': .132, 'chest': .052, 'knee': .07, 'foot': .056, 'elbow': .055, 'hand': .046}[role]
        _capsule(draw, points[a], points[b], max(1.6*k, radius*scale*(1 if known else .82)),
                 PEARL if known else BLUE, .72 if role == 'waist' else .8)
    for i in sorted(points, key=depth.get):
        p = points[i]
        if i == player.head and i not in off:
            _capsule(draw, p, p, scale*.105, PEARL)
        if i == player.clip.target:
            continue
        r = min(5*k, max(2*k, scale*.024))
        draw.add_circle_filled(p, r+1.3*k, pictures.NAVY)
        draw.add_circle_filled(p, r, pictures.MID if i in off else home.INK)
    return any(not known for _, _, known in links)


def _trail(draw, player, point, k):
    before, jump, after = player.clip.trail(player.time)
    for path in (before, after):
        if len(path) < 2:
            continue
        # Short overlapping sections fade towards the older end.
        stride = max(1, len(path)//8)
        for i in range(0, len(path)-1, stride):
            strength = min(1., (i+stride)/len(path))
            color = IM_COL32(255, 198, 100, int(55 + 200*strength))
            draw.add_polyline([point(p) for p in path[i:i+stride+1]], color, 0, (1.6+2*strength)*k)
    if jump:
        a, b = map(point, jump)
        draw.add_line(a, b, RED, 3.5*k)
        draw.add_circle_filled(a, 3*k, RED)


def _light(frame, subject):
    if not frame.has_light_data:
        return 'Station data unavailable.'
    if not frame.lit:
        return 'No stations listed.'
    if len(frame.lit) == 1:
        return f'{subject} saw station {frame.lit[0]}.'
    return f'{subject} saw stations ' + ', '.join(frame.lit[:-1]) + ' and ' + frame.lit[-1] + '.'


def _scene(player, x, y, w, h, k, compact):
    clip = player.clip
    draw = imgui.get_window_draw_list()
    pictures.frame(draw, x, y, w, h, k)
    imgui.invisible_button('##turn', (w, h))
    if imgui.is_item_hovered() and imgui.is_mouse_double_clicked(0):
        player.yaw, player.pitch = player.initial
    elif imgui.is_item_active() and imgui.is_mouse_dragging(0):
        delta = imgui.get_io().mouse_delta
        player.yaw += delta.x * .009 / k
        player.pitch = min(1.5, max(-1.5, player.pitch + delta.y * .007 / k))
    frame = clip.frame(player.time)
    focus = clip.target
    left, right = x + 14*k, x + w - 14*k
    margin = 8*k if compact else 32*k
    edge = x + 184*k if compact else x + 8*k
    top, bottom = y + margin, y + h - margin
    point = player.project(edge, top, max(1, x+w-8*k-edge), max(1, bottom-top))
    draw.push_clip_rect((edge-3*k, top-3*k), (x+w-4*k, bottom+3*k), True)
    for a, b in player.grid:
        draw.add_line(point(a), point(b), pictures.GRID, k)
    points = {i: point(p) for i, p in frame.points.items()}
    if frame.rays:
        _rays(draw, points[focus], frame, clip, point, (edge+18*k, top+14*k, right-8*k, bottom-14*k), k)
    guesses = _body(draw, player, frame, points, k)
    mark = min(k, max(.45*k, player.scale/160))
    _trail(draw, player, point, mark)
    for i, p in frame.ghosts.items():
        _ring(draw, point(p), (13 if i == focus else 8)*mark, RED if i == focus else pictures.MID, mark)
    if focus in points:
        p = points[focus]
        draw.add_circle_filled(p, 14*mark, IM_COL32(255, 102, 102, 65))
        draw.add_circle_filled(p, 9*mark, RED)
        draw.add_circle(p, 11*mark, home.INK, thickness=1.5*mark)
    draw.pop_clip_rect()
    state = 'Tracking' if focus in points else 'Last position' if focus in frame.ghosts else 'No fresh position'
    stamp = recording_time(player.time, 2)
    note = _light(frame, player.subject)
    rings = 'Rings mark last spots.' if frame.ghosts else ''
    guessed = 'Blue links are guesses.' if guesses else ''
    if compact:
        pictures.label(draw, left, y+6*k, player.name, RED, width=168*k)
        pictures.label(draw, left, y+27*k, state, home.INK)
        # Keep the time clear of the figure, even when the tracker is high in one corner.
        pictures.label(draw, right, y-34*k, stamp, home.MUTED, anchor=1.)
        if h < 135*k and imgui.calc_text_size(note, wrap_width=168*k).y > 42*k and frame.lit:
            note = 'Stations ' + ', '.join(frame.lit)
        line, row = '', 51
        for word in note.split():
            if line and imgui.calc_text_size(line+' '+word).x > 168*k:
                pictures.label(draw, left, y+row*k, line, MINT)
                row += 20
                line = ''
            line = (line+' '+word).strip()
        pictures.label(draw, left, y+row*k, line, MINT)
        if h >= 206*k:
            for label in (rings, guessed):
                if label:
                    row += 24
                    pictures.label(draw, left, y+row*k, label, home.MUTED)
            if row*k < h-78*k:
                pictures.label(draw, left, y+h-54*k, 'Drag to turn.', home.MUTED)
                pictures.label(draw, left, y+h-32*k, 'Double-click to reset.', home.MUTED)
    else:
        pictures.label(draw, left, y+6*k, player.name + '   /   ' + state, RED, width=w-130*k)
        pictures.label(draw, right, y+6*k, stamp, home.INK, anchor=1.)
        pictures.label(draw, left, bottom+3*k, note, MINT, width=w-28*k)
    return ' '.join(filter(None, (rings, guessed)))


def _slider(player, k, legend=''):
    clip = player.clip
    x, y = imgui.get_cursor_screen_pos()
    w = max(1., imgui.get_content_region_avail().x)
    imgui.invisible_button('##watch-time', (w, 44*k))
    draw = imgui.get_window_draw_list()
    length = clip.end - clip.start
    event = clip.event

    def at(t):
        return x + w * max(0., min(1., (t - clip.start) / length))

    begin = at(event['start_s'])
    if imgui.is_item_active():
        mouse = imgui.get_mouse_pos().x
        player.playing, player.hold = False, 0.
        player.time = clip.start + length * max(0., min(1., (mouse - x) / w))
        if mouse <= x + 3*k:
            player.time = clip.start
        elif mouse >= x+w-3*k:
            player.time = clip.end
        elif abs(mouse - begin) <= 3*k:
            player.time = event['start_s']
    where = at(player.time)
    draw.add_rect_filled((x, y+7*k), (x+w, y+15*k), pictures.GRID, 4*k)
    draw.add_rect_filled((x, y+7*k), (where, y+15*k), pictures.MID, 4*k)
    draw.add_rect_filled((min(begin, x+w-4*k), y+4*k),
                         (min(x+w, max(begin+4*k, at(event['end_s']))), y+18*k), RED, 2*k)
    draw.add_circle_filled((where, y+11*k), 8*k, home.INK)
    draw.add_line((begin, y), (begin, y+21*k), RED, 2*k)
    label = ('Loss' if event['kind'] == 'loss' else 'Jump') + ' at ' + recording_time(event['start_s'], 2)
    if legend:
        pictures.label(draw, x, y+21*k, label, RED)
        pictures.label(draw, x+w, y+21*k, legend, home.MUTED, anchor=1., width=w-148*k)
    else:
        pictures.label(draw, x+w/2, y+21*k, label, RED, anchor=.5)
    if not legend and w >= 315*k:
        pictures.label(draw, x, y+21*k, recording_time(clip.start, 1), home.MUTED)
        pictures.label(draw, x+w, y+21*k, recording_time(clip.end, 1), home.MUTED, anchor=1.)


def draw(app):
    player = app.player
    player.tick(monotonic())
    k = theme.scale()
    if app.tab == 'Overview':
        theme.heading('Watch the replay', theme.emphasis())
        if app.result.synthetic:
            theme.beside_heading('Demo recording', theme.emphasis())
    if tips.button('Back'):
        app.navigate(app.tab)
        return
    theme.continue_row('Pause', button=True)
    if player.refocus:
        imgui.set_keyboard_focus_here()
        player.refocus = False
    if tips.button('Pause' if player.playing else 'Play', (76*k, 0)):
        player.refocus = imgui.is_item_focused() and imgui.get_io().nav_visible
        if not player.playing and player.time >= player.clip.end:
            player.time, player.hold = player.clip.start, 0.
        player.playing = not player.playing
    for label, attr in [('Loop', 'loop'), ('Slow', 'slow')]:
        theme.continue_row(label, extra=imgui.get_frame_height_with_spacing())
        _, value = imgui.checkbox(label, getattr(player, attr))
        setattr(player, attr, value)
    theme.continue_row('1/4 speed')
    tips.colored(theme.ACCENT, '1/4 speed' if player.slow else '1x speed')
    w, h = imgui.get_content_region_avail()
    x, y = imgui.get_cursor_screen_pos()
    compact = h < 355*k and w >= 460*k
    legend = _scene(player, x, y, max(1, w), max(106*k, h-(54 if compact else 87)*k), k, compact)
    _slider(player, k, legend if compact and h < 260*k else '')
    if not compact:
        draw = imgui.get_window_draw_list()
        _, y = imgui.get_cursor_screen_pos()
        pictures.label(draw, x, y, legend, home.MUTED, width=w)
        if imgui.calc_text_size(legend).x + 270*k <= w:
            pictures.label(draw, x+w, y, 'Drag to turn. Double-click to reset.', home.MUTED, anchor=1.)
