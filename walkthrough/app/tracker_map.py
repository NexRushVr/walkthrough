"""Select a tracker and display observed floor cells, with a pin at a specific loss."""

from imgui_bundle import IM_COL32, imgui

from walkthrough import role_map
from walkthrough.report import recording_time

from . import theme, tips


def _choose(label, names, current):
    imgui.set_next_item_width(min(16 * imgui.get_font_size(), imgui.get_content_region_avail().x * .65))
    changed, selected = tips.combo(label, current, names)
    return selected


def _draw_grid(cells, step, size, mode, event):
    k = theme.scale()
    width = max(1, imgui.get_content_region_avail().x)
    # Fit the first view without changing the size as the user scrolls.
    available = imgui.get_content_region_avail().y - imgui.get_scroll_y()
    height = min(246 * k, max(180 * k, available))
    x, y = imgui.get_cursor_screen_pos()
    imgui.dummy((width, height))
    if not imgui.is_item_visible():
        return
    draw = imgui.get_window_draw_list()
    draw.add_rect_filled((x, y), (x + width, y + height), IM_COL32(24, 34, 49, 255), 10 * k)
    ink = IM_COL32(218, 230, 247, 255)
    draw.add_text((x + 12*k, y + 8*k), ink, '+X across  /  +Z down')
    lo, hi = [min(c[j] for c in cells) for j in (0, 1)], [max(c[j] for c in cells) for j in (0, 1)]
    top = y + 16*k + imgui.get_text_line_height()
    bottom = y + height - 12*k
    side = min((width - 24*k) / (hi[0] - lo[0] + 1), (bottom - top) / (hi[1] - lo[1] + 1))
    if side <= 0:
        return

    def centre(cell):
        return (x + width / 2 + (cell[0] - (lo[0] + hi[0]) / 2) * side,
                (top + bottom) / 2 + (cell[1] - (lo[1] + hi[1]) / 2) * side)

    mx, my = imgui.get_mouse_pos()
    hover = imgui.is_item_hovered()
    radius = side * .47
    peak = max(1, max(c[2] for c in cells))
    for cell in cells:
        a, b = centre(cell)
        _, _, dwell, measured, weak, starts = cell
        color = IM_COL32(115, 157, 198, 110)
        if mode == 1:
            color = IM_COL32(101, 176, 255, int(55 + 200 * dwell / peak))
        elif mode == 2:
            color = (IM_COL32(174, 133, 250, int(85 + 170 * weak / measured)) if weak and measured else
                     IM_COL32(61, 195, 173, 195) if measured else IM_COL32(125, 132, 143, 110))
        draw.add_rect_filled((a-radius, b-radius), (a+radius, b+radius), color)
        if mode == 2 and (weak or not measured):
            draw.add_line((a-radius, b+radius), (a+radius, b-radius), ink)
        if hover and abs(a-mx) <= side/2 and abs(b-my) <= side/2:
            coverage = f'{weak*step:.1f} of {measured*step:.1f} s with limited coverage' if measured else 'Coverage unknown'
            imgui.set_tooltip(f'X {(cell[0]+.5)*size:.2f} m, Z {(cell[1]+.5)*size:.2f} m\n'
                              f'{dwell*step:.1f} s here. {coverage}.\nTracking interruptions: {starts}')
    if event and not mode:
        a, b = centre(event['cell'])
        age = role_map.position_age(event)
        red = IM_COL32(255, 111, 102, 255)
        old = role_map.older_than_interval(event, step)
        draw.add_circle_filled((a, b), 8*k, IM_COL32(24, 34, 49, 255) if old else red)
        draw.add_circle((a, b), 8*k, red, thickness=3*k)
        length = imgui.calc_text_size(age).x + 18*k
        left = max(x, min(a - length/2, x + width - length))
        tag_y = b - 45*k if b > (top + bottom)/2 else b + 15*k
        draw.add_rect_filled((left, tag_y), (left+length, tag_y+29*k), IM_COL32(80, 32, 40, 255), 5*k)
        draw.add_text((left+9*k, tag_y+4*k), ink, age)


def draw(app, data):
    roles = {name: role for role, group in data['roles'].items() for name in group['devices']}
    placed = app.data.placed
    if not roles:
        tips.text('No tracker positions are available.')
        return
    if app.map_device is None:
        app.map_device = next((e['device'] for _, e in placed if e['device'] in roles), next(iter(roles)))
    names = list(roles)
    if app.map_device not in roles:
        names.insert(0, app.map_device)
    device = names[_choose('Tracker', names, names.index(app.map_device))]
    if device not in roles:
        tips.text('Positions for the selected tracker are unavailable.')
        return
    if device != app.map_device:
        app.map_device, app.map_moment = device, None
        app.wake()
    modes = ['Tracking problems', 'My movement', 'Limited coverage']
    theme.continue_row('View', extra=imgui.get_font_size() * 17)
    app.map_mode = _choose('View', modes, app.map_mode)
    events = [e for _, e in placed if e['device'] == device]
    event = None
    if not app.map_mode:
        current = next((i for i, e in enumerate(events) if app.map_moment is None
                        or abs(e['recording_s'] - app.map_moment) <= .00051), None)
        choices = [recording_time(e['recording_s'], 3) for e in events]
        if current is None and app.map_moment is not None:
            current = len(choices)
            choices.append(recording_time(app.map_moment, 3) + ' (unavailable)')
        if len(choices) > 1:
            current = _choose('Interruption', choices, current)
        if current is not None and current < len(events):
            event = events[current]
            app.map_moment = event['recording_s']
            tips.text(f"At {recording_time(app.map_moment, 2)} the last known position was "
                      f"{role_map.position_age(event)}. The exact interruption location is uncertain.")
        elif app.map_moment is not None:
            tips.text(f'The position for the interruption at {recording_time(app.map_moment, 2)} is unavailable.')
        else:
            tips.text('No interruption has a known position for this device.')
    cells = data.get('devices', {}).get(device) if isinstance(data.get('devices'), dict) else None
    if cells is None:
        cells = data['roles'][roles[device]]['cells']
        tips.text('This saved map combines movement from the same body group. Pins belong to the selected tracker.')
    if cells and all(isinstance(c, list) and len(c) == 6 and all(type(n) is int for n in c) for c in cells):
        _draw_grid(cells, data['bin_s'], data['cell_m'], app.map_mode, event)
        tips.text(('Blue squares show visited areas. A hollow ring means the position is older than one interval.',
                   'Brighter blue means more time spent here. Blank areas have no usable recorded positions.',
                   'Purple stripes show limited coverage. Teal means two or more stations. Gray means unknown.')[app.map_mode])
    else:
        tips.text('No usable positions for this tracker.')
    if event and app.data.activity and tips.button('Show on timeline'):
        app.show_moment(device, app.map_moment)
    if data['losses']['unplaced']:
        tips.colored(theme.WARN, 'Some tracking interruptions could not be located. See the map report for reasons.')
    if off := role_map.left_out(data):
        tips.text(off)
