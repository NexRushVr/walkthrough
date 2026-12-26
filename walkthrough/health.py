"""Tracker health: is one tracker different from the rest, and is it the tracker or where it is worn?

Every tracker stores where its own sensors sit. Trackers of one model are built alike, so their stored layouts
agree closely once each is moved onto the others. A unit whose stored layout does not agree keeps that with it
on any body part. Nothing else here belongs to the unit: time without tracking, jumps and radio loss depend on
where a tracker is worn, and are shown as context only.
"""
from collections import Counter, defaultdict
from html import escape
import math
from statistics import median

import numpy as np

from . import body_names, jumps, verdicts as v, wear
from .body_roles import places, placements
from .report import load, table
from .verdicts import CHECK, GOOD, UNKNOWN, Verdict, _dict, _number, _role, _rows

# Trackers of one model that a recording must hold before anything is said. With three, one unusual unit bends
# the reference enough to make a normal one look different. With four that was rare.
MIN_UNITS = 4
# Measured on real units, which stay clearly below it. A model without a measured limit is never judged.
LIMITS_MM = {'VIVE Tracker 3.0 MV': .40}
# Fewer sensors than this cannot hold a shape worth comparing.
MIN_SENSORS = 8
# A guess, far above any calibration difference seen. Beyond it the sensors are numbered or arranged
# differently, which is another build of the model and not a unit that differs.
OTHER_ARRANGEMENT_MM = 2.

DIFFERS = 'differs'            # the one unit of its group at or over the limit
IN_LINE = 'in line'
SEVERAL = 'several differ'     # more than one unit over the limit: nobody is singled out
FEW = 'too few'                # fewer than MIN_UNITS trackers of this model
NO_LIMIT = 'no limit'          # enough trackers, but no measured limit for the model
OTHER = 'other arrangement'    # set aside, see OTHER_ARRANGEMENT_MM
NO_LAYOUT = 'no layout'        # no usable stored sensor positions
JUDGED = (DIFFERS, IN_LINE, SEVERAL)


def rigid(a, b):
    """The rotation and shift that best move points a onto b. A proper rotation, never a mirror image."""
    ca, cb = a.mean(0), b.mean(0)
    u, _, vt = np.linalg.svd((a - ca).T @ (b - cb))
    turn = vt.T @ np.diag([1, 1, np.sign(np.linalg.det(vt.T @ u.T)) or 1]) @ u.T
    return turn, cb - turn @ ca


def distance(unit, others):
    """How far one stored layout is from the others, in mm: (RMS over the sensors, largest sensor).

    The others are moved onto the first of them and the middle position of each sensor is the reference. The
    unit is then moved onto that reference, so how a tracker is mounted or which way its axes point adds nothing.
    """
    first = others[0]
    moved = [first]
    for other in others[1:]:
        turn, shift = rigid(other, first)
        moved.append(other @ turn.T + shift)
    reference = np.median(moved, axis=0)
    turn, shift = rigid(unit, reference)
    error = 1000 * np.linalg.norm(reference - (unit @ turn.T + shift), axis=1)
    return float(np.sqrt(np.mean(error ** 2))), float(error.max())


def _distances(shapes, names):
    """Rounded to a thousandth of a millimetre, as a report keeps them. The limit is applied to the kept number,
    so a report can never hold a value on one side of the limit and a result from the other."""
    found = {}
    for name in names:
        spread, largest = distance(shapes[name], [shapes[other] for other in names if other != name])
        found[name] = round(spread, 3), round(largest, 3)
    return found


def compare(units):
    """Judge each unit's stored sensor layout against the other units of its model.

    units maps a device name to (model, sensor positions in metres, N x 3). Returns one row per device.
    """
    rows, shapes, groups = {}, {}, defaultdict(list)
    for name in sorted(units):
        model, points = units[name]
        model = model if isinstance(model, str) else ''
        try:
            points = np.asarray(points, float).reshape(-1, 3)
        except (TypeError, ValueError):
            points = np.empty((0, 3))
        rows[name] = dict(model=model, sensors=len(points), units=0, layout_mm=None, layout_max_mm=None,
                          limit_mm=None, result=NO_LAYOUT)
        if model and len(points) >= MIN_SENSORS and np.isfinite(points).all():
            shapes[name] = points
            groups[model, len(points)].append(name)
    for (model, _), names in groups.items():
        found, aside = {}, []
        # Take out one unit at a time, so that a single odd arrangement cannot push the normal ones out with it.
        while len(names) >= 3:
            found = _distances(shapes, names)
            worst = max(names, key=lambda name: found[name][0])
            if found[worst][0] <= OTHER_ARRANGEMENT_MM:
                break
            aside.append(worst)
            names = [name for name in names if name != worst]
            found = {}
        limit = LIMITS_MM.get(model)
        judged = len(names) >= MIN_UNITS and limit is not None
        over = [name for name in names if judged and found[name][0] >= limit]
        for name in aside:
            rows[name].update(units=len(names), result=OTHER)
        for name in names:
            row = rows[name]
            row['units'] = len(names)
            if not judged:
                # Nothing is kept for these, so nothing can be read into a number without a limit behind it.
                row['result'] = FEW if len(names) < MIN_UNITS else NO_LIMIT
                continue
            row.update(layout_mm=found[name][0], layout_max_mm=found[name][1], limit_mm=limit,
                       result=IN_LINE if name not in over else DIFFERS if len(over) == 1 else SEVERAL)
    return rows


def sensor_count(points, normals):
    """Sensors a device really has. The saved arrays are padded with zero rows up to the largest device."""
    used = np.flatnonzero((np.asarray(points) != 0).any(axis=1) | (np.asarray(normals) != 0).any(axis=1))
    return int(used[-1]) + 1 if len(used) else 0


def from_arrays(info, points, normals):
    """compare() on a saved analysis. Its positions are in each unit's own motion-sensor frame, which is the
    stored layout moved as a whole and so compares the same."""
    units = {}
    for i, (device, meta) in enumerate(zip(info['devices'], info['metadata'])):
        count = sensor_count(points[i], normals[i]) if i < len(points) else 0
        units[device] = (meta.get('model') or '', points[i][:count] if count else np.empty((0, 3)))
    return compare(units)


def measure(cache):
    """The health block of a report, or None for an analysis saved without usable sensor positions.

    The block is an extra. Arrays it cannot read leave it out and never cost the report itself.
    """
    try:
        info, arrays = load(cache, 'points', 'normals')
        return {'min_units': MIN_UNITS, 'devices': from_arrays(info, arrays['points'], arrays['normals'])}
    except (KeyError, IndexError, TypeError, ValueError, np.linalg.LinAlgError):
        return None


# What a report says. Sentences are made here, when a page is shown, from the names the report holds. A report
# with hidden IDs therefore reads "Tracker 3" and nothing about a device is written into the report as prose.
SOURCE = 'Tracker health, whole recording'
ANCHOR = 'body_roles.html#health'
SWAP = ('For one song, wear it where one of your other trackers was, and that one in its place. '
        'If what you noticed in VR moves with this tracker, that points at the tracker. '
        'If it stays on the same body part, that points at where you wear it.')
SCOPE = ('This check only reads the layout a tracker stores. It cannot see a tracker that was knocked '
         'or has a covered sensor.')
NOT_MEASURED = Verdict(UNKNOWN, 'Tracker health was not measured in this report.',
                       'The report was made before Walkthrough compared stored sensor layouts.',
                       'Open the recording again to add it.')


def layouts(body):
    """Each device's row of the health block, checked, or None for a report without the block.

    A judged row whose numbers do not hold up is read as not compared, so a damaged file can blame nobody.
    """
    devices = _dict(_dict(body).get('health')).get('devices')
    if not isinstance(devices, dict):
        return None
    rows = {}
    for name, row in devices.items():
        row = _dict(row)
        result, value, limit, units = row.get('result'), row.get('layout_mm'), row.get('limit_mm'), row.get('units')
        sound = (_number(value) and value >= 0 and _number(limit) and limit > 0 and type(units) is int
                 and units >= MIN_UNITS and (value >= limit) == (result in (DIFFERS, SEVERAL)))
        if result in JUDGED and not sound or result not in (*JUDGED, FEW, NO_LIMIT, OTHER, NO_LAYOUT):
            result = NO_LAYOUT
        judged = result in JUDGED
        rows[str(name)] = dict(model=str(row.get('model') or ''), units=units if type(units) is int else 0,
                               layout_mm=value if judged else None, limit_mm=limit if judged else None,
                               result=result)
    # A unit is only ever judged together with the trackers it was compared with. If some of those are gone,
    # the rest of the group says nothing either.
    groups = Counter((row['model'], row['units']) for row in rows.values() if row['result'] in JUDGED)
    for row in rows.values():
        if row['result'] in JUDGED and groups[row['model'], row['units']] < row['units']:
            row.update(layout_mm=None, limit_mm=None, result=NO_LAYOUT)
    return rows


def millimetres(value, *, up=False):
    """Two decimals, cut and never rounded across the limit: 0.396 mm stays under a limit of 0.40 mm."""
    cut = (math.ceil(value * 100 - 1e-9) if up else math.floor(value * 100 + 1e-9)) / 100
    return f'{cut:.2f} mm'


def subject(body, device):
    """A body part is only named as a fact when the player confirmed it or the recording itself shows it."""
    role, confirmed = _role(_dict(_dict(body).get('devices')).get(device))
    return f'Your {role} tracker' if confirmed else device


def _count(number, noun):
    return f'{number} {noun}' + ('' if number == 1 else 's')


def layout_verdict(body):
    """What the stored sensor layouts say. device is set only when exactly one unit differs."""
    rows = layouts(body)
    if rows is None:
        return NOT_MEASURED
    judged = {name: row for name, row in rows.items() if row['result'] in JUDGED}
    odd = [name for name, row in judged.items() if row['result'] == DIFFERS]
    unclear = [name for name, row in judged.items() if row['result'] == SEVERAL]
    if len(odd) == 1 and not unclear:
        device, = odd
        row = judged[device]
        others = [other['layout_mm'] for name, other in judged.items()
                  if name != device and other['model'] == row['model'] and other['units'] == row['units']]
        return Verdict(
            CHECK, f'{subject(body, device)} differs from your other trackers of the same model.',
            f"The sensor layouts stored in your {len(others)} other {row['model']} trackers agree to within "
            f"{millimetres(max(others), up=True)}. This one is {millimetres(row['layout_mm'])} away from them. "
            'The stored layout belongs to the tracker, so this stays with it wherever you wear it. '
            'It may be a different build, or its stored layout may be slightly off, '
            'which can make its position less exact.',
            SWAP, device=device)
    if odd or unclear:
        return Verdict(
            CHECK, f'{len(odd) + len(unclear)} trackers store sensor layouts that differ from the rest.',
            'When more than one differs, Walkthrough cannot tell which layouts are the unusual ones. '
            'Your trackers of this model may come from different builds.',
            'If one body part looks off in VR, swap its tracker with another for one song. '
            'See whether the trouble moves with the tracker.')
    if judged:
        models = {row['model'] for row in judged.values()}
        which = f"your {len(judged)} {next(iter(models))} trackers" if len(models) == 1 else 'your trackers'
        limit = max(row['limit_mm'] for row in judged.values())
        return Verdict(
            GOOD, f'The stored sensor layouts of {which} agree.',
            f'Each one is less than {millimetres(limit)} from the others of its model. {SCOPE}',
            'Nothing to do. If one body part looks off in VR, swap its tracker with another for one song. '
            'See whether the trouble moves with the tracker.')
    unmeasured = sorted({row['model'] for row in rows.values() if row['result'] == NO_LIMIT})
    if unmeasured:
        return Verdict(
            UNKNOWN, 'Walkthrough has no layout limit for your tracker model yet.',
            f"Stored sensor layouts are only judged for models whose normal spread has been measured. "
            f"So far that is {' and '.join(sorted(LIMITS_MM))}, not {' or '.join(unmeasured)}.",
            'Nothing to do.')
    return Verdict(
        UNKNOWN, 'Not enough same-model trackers to compare.',
        'This check compares the sensor layout stored in each tracker with other trackers of the same model. '
        f'It needs {MIN_UNITS} or more of one model in the recording.',
        'Nothing to do.')


def compared(body):
    """True when at least one tracker's layout was judged. Only then does a report say anything about health."""
    return any(row['result'] in JUDGED for row in (layouts(body) or {}).values())


def layout_cell(row):
    if row['result'] == DIFFERS:
        return f"Differs from the others ({millimetres(row['layout_mm'])})"
    if row['result'] == SEVERAL:
        return f"Differs from the rest ({millimetres(row['layout_mm'])})"
    if row['result'] == IN_LINE:
        return f"In line ({millimetres(row['layout_mm'])})"
    return {FEW: f'Not compared: fewer than {MIN_UNITS} of this model',
            NO_LIMIT: 'Not compared: no limit for this model yet',
            OTHER: 'Not compared: sensors arranged differently'}.get(row['result'], 'Not compared')


def section(body):
    """The saved report's part on stored sensor layouts. Left out unless at least one tracker was compared."""
    if not compared(body):
        return ''
    result = layout_verdict(body)
    rows = [(name, row['model'] or '-', layout_cell(row)) for name, row in layouts(body).items()
            if row['result'] in (*JUDGED, OTHER)]
    return (f'<section id="health"><h2>Tracker health</h2><p><strong>{escape(result.headline)}</strong></p>'
            f'<p>{escape(result.meaning)}</p><p class="sub"><b>What to try</b> &middot; {escape(result.attempt)}</p>'
            + table(['Tracker', 'Model', 'Stored sensor layout'], rows)
            + f'<p class="sub">Each tracker stores where its own sensors sit. The distance is how far that layout '
            f'is from the other trackers of the same model in this recording. {escape(SCOPE)}</p></section>')


# Context: how each tracker did where it was worn. A chest or waist tracker is covered by the arms and loses the
# light far more often than a foot, with nothing different about the unit. So these numbers are compared and
# shown, and none of them ever says anything about a tracker itself.
PLACE = 'Where it is worn can explain this.'
PLACES = 'Where they are worn can explain this.'
CONTEXT = ('Time without tracking, position jumps and radio depend on where a tracker is worn and what blocks it. '
           'Where it is worn can explain these. None of this measures what you saw in VR.')
UNIT = 'Stored sensor layout is the only column that belongs to the tracker itself.'
# Guesses, used only to pick the tracker a sentence mentions: at least this long without tracking, and at least
# this many times the middle of the other worn trackers.
MORE_S, MORE_TIMES = 2., 3.
NUMBERS = ('dark_s', 'jumps', 'missing_pct', 'exchange_pct')
STILL = 'Did not move'


def _other_sides(roles):
    """The tracker on the matching body part of the other side. Two feet without a known side are a pair too."""
    pairs = {}
    for device, role in roles.items():
        side, _, part = role.rpartition(' ')
        if side in ('left', 'right'):
            wanted = ('right ' if side == 'left' else 'left ') + part
        elif places(role) == 2:
            wanted = role
        else:
            continue
        found = [other for other, name in roles.items() if name == wanted and other != device]
        if len(found) == 1:
            pairs[device] = found[0]
    return pairs


def context(body, radio=None, replay=None, activity=None):
    """Per tracker: where it was worn and how it did there, beside the user's other trackers.

    Headsets and controllers are left out. A number that the report does not hold is None, never zero.
    """
    from .loss_map import exchange_percentage, percentage

    devices = {str(name): _dict(row) for name, row in _dict(_dict(body).get('devices')).items()}
    devices = {name: row for name, row in devices.items()
               if str(row.get('hardware_class') or '').lower() not in ('hmd', 'controller')
               and 'knuckles' not in str(row.get('model') or '').lower()}
    labels = placements(dict(devices=devices))[0]
    replay, activity = _dict(replay), _dict(activity)
    length = activity.get('duration_s')
    losses = replay.get('losses')
    timed = isinstance(losses, list) and bool(replay) and v.tracking(replay).rating != UNKNOWN
    # The loss list leaves out a tracker that never had a position or that disconnected. No losses is no zero there.
    followed = {event.get('device') for event in map(_dict, _rows(replay.get('timeline'))) if event.get('kind') == 'tracking'}
    followed -= {event.get('device') for event in v.stayed_away(replay, length)}
    unseen = wear.not_received(replay)  # these numbers would say how a tracker did in VR, and it was not there
    followed -= unseen
    jumped = jumps.devices(replay)
    if jumped is not None:  # as many as Home says
        jumped = Counter({name: row['jumps'] for name, row in jumped.items()})
    elif isinstance(clips := activity.get('clips'), list):  # an older report has only the marks on its timeline
        jumped = Counter(event.get('device') for clip in _rows(clips) for event in v._events(clip)
                         if event.get('kind') == 'jump' and not event.get('not_worn'))
    wireless = _dict(_dict(radio).get('devices'))
    rows = {}
    for name, row in devices.items():
        role, confirmed = _role(row)
        measured = timed and name in followed
        mine = [loss for loss in wear.counted(replay) if loss['device'] == name] if measured else []
        link = _dict(wireless.get(name))
        missing = percentage(link.get('missing_pct')) if link.get('motion_measured', True) else None
        worn = bool(confirmed) or row.get('guess') != 'static / not worn'
        rows[name] = dict(
            worn_on=labels[name] if worn else STILL, role=role, confirmed=confirmed, worn=worn,
            seen=_dict(row.get('evidence')).get('pose_s') != 0,  # without any position nobody knows if it was worn
            dark_s=float(sum(v.lasted(loss, replay, length) for loss in mine)) if measured else None,
            interruptions=len(mine) if measured else None,
            jumps=jumped[name] if jumped is not None and name not in unseen else None,
            missing_pct=missing if link else None, exchange_pct=exchange_percentage(link) if link else None)
    pairs = _other_sides({name: row['role'] for name, row in rows.items() if row['role'] and row['worn']})
    for name, row in rows.items():
        others = [other for key, other in rows.items() if key != name and other['worn']]
        row['other'] = pairs.get(name)
        # The middle of the other worn trackers, for each number that at least one of them has.
        row['others'] = {field: median(values) for field in NUMBERS
                         if (values := [other[field] for other in others if other[field] is not None])}
        usual = row['others'].get('dark_s')
        row['more'] = bool(row['worn'] and row['dark_s'] is not None and usual is not None
                           and row['dark_s'] >= MORE_S and row['dark_s'] >= MORE_TIMES * usual)
    return rows


def time_cell(row):
    if row['dark_s'] is None:
        return 'Not measured'
    if not row['interruptions']:
        return 'None'
    return f"{v.seconds(row['dark_s'])} in {_count(row['interruptions'], 'interruption')}"


def other_cell(rows, name):
    other = rows[name]['other']
    if not other:
        return '-'
    part = rows[other]['role'] if rows[other]['role'] != rows[name]['role'] else f"other {rows[name]['role']}"
    return f'{part.capitalize()}: {time_cell(rows[other]).lower()}'


def context_note(rows):
    """One sentence on trackers that lost tracking more than the rest. It is about the place, never the unit."""
    more = [name for name, row in rows.items() if row['more']]
    if not more:
        return ''
    if len(more) > 1:
        return f'{len(more)} trackers lost tracking more than the others. {PLACES}'
    name, = more
    row = rows[name]
    usual = row['others']['dark_s']
    guess = row['worn'] and row['role'] and not row['confirmed']
    who = body_names.possibly(row['role'], name, inside=True) if guess else f"{name} ({row['worn_on']})"
    text = (f"One tracker lost tracking more than the others: {who}, {time_cell(row)}. "
            + (f'Your other trackers typically lost {v.seconds(round(usual, 1))}.' if usual
               else 'Most of your other trackers lost none.'))
    if row['other']:
        text += f' {other_cell(rows, name)}.'
    return f'{text} {PLACE}'


def usual(rows):
    """The middle of the worn trackers for each number that was measured: what the table is read against."""
    from .loss_map import display_percentage

    worn = [row for row in rows.values() if row['worn'] and row['seen']]
    middle = {field: median(values) for field in NUMBERS
              if len(values := [row[field] for row in worn if row[field] is not None]) >= 2}
    parts = []
    if 'dark_s' in middle:
        parts.append('time without tracking ' + (v.seconds(round(middle['dark_s'], 1)) if middle['dark_s'] else 'none'))
    if 'jumps' in middle:
        parts.append(f"position jumps {middle['jumps']:g}")
    if 'missing_pct' in middle:
        parts.append('missing motion samples ' + display_percentage(middle['missing_pct']))
    if 'exchange_pct' in middle:
        parts.append('failed radio exchanges ' + display_percentage(middle['exchange_pct'], exchange=True))
    return f"Typical for your {len(worn)} worn trackers: {', '.join(parts)}." if parts else ''


def view(body, radio=None, replay=None, activity=None):
    """Everything the Health page shows: the verdict on stored layouts, the context sentence, the table and
    the middle values the table is read against."""
    from .loss_map import display_percentage

    def share(value, **kwargs):
        return 'Not measured' if value is None else display_percentage(value, **kwargs)

    rows = context(body, radio, replay, activity)
    stored = layouts(body) or {}
    exchanges = any(row['exchange_pct'] is not None for row in rows.values())
    columns = ['Tracker', 'Worn on', 'Stored sensor layout', 'Time without tracking', 'Position jumps',
               'Missing motion samples', *(['Failed radio exchanges'] if exchanges else []), 'Other side']
    order = sorted(rows, key=lambda name: _dict(stored.get(name)).get('result') not in (DIFFERS, SEVERAL))
    cells = []
    for name in order:
        row = rows[name]
        layout = layout_cell(stored[name]) if name in stored else 'Not measured'
        cells.append([name, row['worn_on'], layout, time_cell(row),
                      'Not measured' if row['jumps'] is None else str(row['jumps']), share(row['missing_pct']),
                      *([share(row['exchange_pct'], exchange=True)] if exchanges else []), other_cell(rows, name)])
    return layout_verdict(body), context_note(rows), columns, cells, usual(rows)
