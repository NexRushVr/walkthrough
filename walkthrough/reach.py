"""How much of the time did two or more base stations reach each body part, and is that different in a second recording?

The number, in one sentence: of all 0.1 s steps between a tracker's first and last known position in which its motion
samples came in, the share in which at least two base stations lit it steadily, so that two or more of its sensors
caught at least 40% of the sweeps each of those stations makes in that time.

Steps without a known position count too. A tracker mostly loses its position because the light is gone, and its motion
samples show that it was on. Leaving those steps out would hide exactly the time that a station is moved for.
Only time in which a tracker was not worn does not count: put away in the dark, it says nothing about a body part.

This is measured light, not a model. It says nothing about why two recordings differ, or where a station should hang.
"""
from html import escape

import numpy as np

from . import body_names, wear
from .body_roles import placement, places
from .extract import SOB_PERIOD_TICKS
from .report import recording_time, table
from .verdicts import _dict, _valid

STATIONS = 2
STEADY = .4      # share of a station's sweeps in a step. Fewer is a glimpse past an arm, not light to track with
RADIO = .6       # of the tracker's usual motion samples. Below that its light reports can be missing too
GAVE_LIGHT_S = 10.

# When a body part can be compared at all.
MIN_S = 600.  # counted time in each recording
MOSTLY = .5  # and at least this share of the recording
ADVISED_S = 900.  # a recording this long has enough time for every tracker that was there for most of it
# Two recordings are only called different when they are further apart than ordinary sessions in an unchanged room.
# Measured on 19 worn sessions with four, six and seven stations, cut into recordings of 10 to 30 minutes from every
# minute on: up to .42 for two days on which nothing was moved, when one of them had some minutes of sitting on the
# floor. Whole sessions stayed under .29. Four more stations switched on in one evening gave .40 to .70. Two more
# stations between whole sessions of other days gave at most .28. See apart() for the scale.
LIMIT = .43
EQUAL = .02  # up to here the two shares are about the same. Above it, and within the limit, nobody can tell

MORE, LESS, SAME, CLOSE, UNKNOWN = 'more', 'less', 'same', 'close', 'unknown'
PLACEMENT, AWAY, SHORT = 'placement', 'away', 'short'
CHANGES = {MORE: 'More', LESS: 'Less', SAME: 'About the same', CLOSE: 'Too close to call'}
WHY = {PLACEMENT: 'placement unclear', AWAY: 'missing for too long', SHORT: 'too little time'}
ADVICE = {SHORT: f'Record at least {ADVISED_S / 60:.0f} minutes each time.',
          AWAY: 'Keep the trackers on, connected and worn for most of both recordings.',
          PLACEMENT: 'Check the tracker placements in both recordings.'}
NO_ANSWER = "Can't tell how much light reached your body parts."
ORDER = ('head', 'chest', 'waist', *(f'{side}{part}' for part in ('elbow', 'hand', 'knee', 'foot')
                                     for side in ('left ', 'right ', '')))
TITLE = 'Light from two or more base stations'
STILL = 'You can still compare this part.'  # after "Not comparable yet", for example because a station moved
STILL_TOOLS = STILL + ' Walkthrough reads the light from the recording itself, not from the replay tool.'
OTHER_STATIONS = ('The two reports count a different number of base stations. That can come from the replay tools, so you '
                  'cannot compare this part either.')


def measure(info, a, known, section=None):
    """The block a report keeps: per device the seconds that count, and those of them with two or more stations.
    known: body_roles.known_poses, one column per device. section: the driver report's replay part, which knows when
    each tracker was worn."""
    step = info['bin_s']
    used = [i for i, channel in enumerate(info['channels']) if 1 <= channel <= len(SOB_PERIOD_TICKS)]
    # A rotor turn is two sweeps.
    enough = np.array([STEADY * 2 * 48e6 / SOB_PERIOD_TICKS[info['channels'][i] - 1] * step for i in used])
    lit = np.zeros((len(known), len(used)), bool)
    # Before the first known position and after the last one, a tracker may lie somewhere else.
    def between(positions):
        return np.logical_or.accumulate(positions) & np.logical_or.accumulate(positions[::-1])[::-1]

    times = np.arange(len(known)) * step
    devices = {}
    for i, device in enumerate(info['devices']):
        steady = a['seen'][:, i][:, used] >= enough
        received = a['received'][:, i]
        worn = wear.worn_at(section, device, times)
        samples = received[(received > 0) & worn]
        usual = np.median(samples) if len(samples) else 0
        there = (received > 0) & (received >= RADIO * usual)
        counted = there & worn & between(known[:, i] & worn)
        two = steady.sum(axis=1) >= STATIONS
        lit |= steady & worn[:, None]
        parts = [('counted_s', counted), ('two_s', counted & two)]
        if not worn.all():  # separate counts for readers of older reports
            off = there & ~worn & between(known[:, i])
            if off.any():
                parts += ('unworn_s', off), ('unworn_two_s', off & two)
        devices[device] = {name: round(float(mask.sum() * step), 1) for name, mask in parts}
    return {'min_stations': STATIONS, 'stations': int((lit.sum(axis=0) * step >= GAVE_LIGHT_S).sum()), 'devices': devices}


def _block(coverage):
    """A report's block if every number in it holds up. None for a report made before it, or a damaged one."""
    block = _dict(coverage).get('two_stations')
    devices = _dict(block).get('devices')
    if (not isinstance(devices, dict) or type(block.get('stations')) is not int or block['stations'] < 0
            or block.get('min_stations') != STATIONS):
        return None
    for row in devices.values():
        values = [_dict(row).get(key) for key in ('two_s', 'counted_s')]
        more = [row.get(key, 0) for key in ('unworn_two_s', 'unworn_s')] if isinstance(row, dict) else [None]
        if not all(map(_valid, values + more)) or values != sorted(values) or more != sorted(more):
            return None
    return block


def _by_part(body, block):
    """{body part: [(seconds counted, seconds with two or more, a guess, the tracker)]}, one entry per tracker there."""
    parts = {}
    for device, row in _dict(_dict(body).get('devices')).items():
        row = _dict(row)
        known = row.get('confirmed_role') or body_names.part(row)
        role = placement(known or row.get('guess'))
        if role != 'unknown' and device in block['devices']:
            counts = block['devices'][device]
            parts.setdefault(role, []).append((counts['counted_s'], counts['two_s'], not known, device))
    return parts


def _one_rule(parts, blocks, sections):
    """Never add back a known rest. Keep the full-session fallback for summaries without the wear evidence."""
    for role in parts[0].keys() & parts[1].keys():
        if (any(wear.spans(section, rows[role][0][3]) for section, rows in zip(sections, parts))
                or all(wear.measured(section, rows[role][0][3]) for section, rows in zip(sections, parts))):
            continue
        for rows, block in zip(parts, blocks):
            rows[role] = [(counted + block['devices'][device].get('unworn_s', 0),
                           two + block['devices'][device].get('unworn_two_s', 0), guess, device)
                          for counted, two, guess, device in rows[role]]


def apart(a, b):
    """How far two shares are from each other. A share near the middle swings more from day to day than one near 100%,
    so the difference is divided by how much their mean can swing: .43 is 100% against 69%, or 72% against 29%."""
    total = a + b
    swing = (total * (2 - total)) ** .5
    return abs(a - b) / swing if swing else 0.


def _doubtful(first, second, before, after):
    """A guess says that this body part has another tracker than before, while one of the two is in both recordings and
    is something else, or nothing known, in the other one. before, after: all trackers of each recording, or None when
    a shared report's labels do not say which tracker is which. Then no guess can be checked."""
    (*_, guessed, x), (*_, guessed_too, y) = first, second
    return (guessed or guessed_too) and (before is None or x != y and (x in after or y in before))


def _lacking(counted, duration):
    """Why a recording has too little time for a tracker, or None. The advice has to work: in a recording of the
    advised length, only a tracker that was missing can still have too little."""
    if counted >= max(MIN_S, MOSTLY * duration):
        return None
    return SHORT if duration < MIN_S or (duration < ADVISED_S and counted >= MOSTLY * duration) else AWAY


def _change(before, after):
    if round(abs(after - before), 4) <= EQUAL:
        return SAME
    return CLOSE if apart(before, after) <= LIMIT else MORE if after > before else LESS


def _row(role, first, second, durations, doubtful):
    # guessed, not guess: a comparison is checked like a shared file, and there a field named guess holds a body part.
    row = dict(role=role, a_pct=None, b_pct=None, a_counted_s=None, b_counted_s=None, a_fewer_s=None, b_fewer_s=None,
               change=UNKNOWN, why=PLACEMENT, guessed=any(rows and rows[0][2] for rows in (first, second)))
    # Two trackers for one part, or a foot without a side, could be another part in the other recording.
    if places(role) != 1 or any(len(rows) > 1 for rows in (first, second)):
        return row
    shares = []
    for side, rows in (('a', first), ('b', second)):
        if rows:
            counted, two, *_ = rows[0]
            row[f'{side}_counted_s'], row[f'{side}_fewer_s'] = counted, round(counted - two, 1)
            if counted:
                shares.append(two / counted)
                row[f'{side}_pct'] = round(100 * two / counted, 2)
    if not first or not second or doubtful(first[0], second[0]):
        return row
    row['why'] = next(filter(None, map(_lacking, (first[0][0], second[0][0]), durations)), None)
    if not row['why']:
        row['change'] = _change(*shares)
    return row


def _no_light(sides, blocks, durations):
    """The answer when a recording holds no steady light from a known base station, or None."""
    missing = [side for side, block in zip(sides, blocks) if not block['stations']]
    if not missing:
        return None
    if min(durations) < MIN_S:  # a very short replay may not have named its stations yet
        return f'{NO_ANSWER} {ADVICE[SHORT]}'
    text = "Can't tell how many base stations reached you. "
    if all(any(_dict(pair).get('channel') in range(1, len(SOB_PERIOD_TICKS) + 1) for pair in side[3]['pairs'])
           for side in missing):
        return text + 'Too little light came from the stations in the room map. Use the original map from each recording.'
    return text + 'This needs light from Lighthouse 2.0 base stations.'


def compare(a, b):
    """Two report sets, before and after -> the comparison per body part. None when a report has no such numbers."""
    blocks = [_block(side[2]) for side in (a, b)]
    durations = [_dict(side[1]).get('duration_s') for side in (a, b)]
    if None in blocks or not all(map(_valid, durations)):
        return None
    first, second = (_by_part(side[0], block) for side, block in zip((a, b), blocks))
    _one_rule((first, second), blocks, [_dict(side[4]).get('replay') for side in (a, b)])
    shared = any(side[0].get('anonymized') for side in (a, b))
    trackers = [None if shared else _dict(side[0].get('devices')).keys() for side in (a, b)]

    def doubtful(x, y):
        return _doubtful(x, y, *trackers)

    missing = _no_light((a, b), blocks, durations)
    rows = [] if missing else [_row(role, first.get(role, []), second.get(role, []), durations, doubtful)
                               for role in ORDER if role in first or role in second]
    return dict(before_stations=blocks[0]['stations'], after_stations=blocks[1]['stations'], rows=rows,
                headline=missing or headline(rows))


def _names(rows):
    names = [row['role'] for row in rows]
    if len(names) > 4:
        return f'{len(names)} body parts'
    return 'your ' + (names[0] if len(names) == 1 else ', '.join(names[:-1]) + ' and ' + names[-1])


def _percent(value):
    if value is None:
        return '-'
    if 99.5 <= value < 100:  # nearly all of the time is not all of it
        return 'over 99%'
    return 'under 1%' if 0 < value <= .5 else f'{value:.0f}%'


def headline(rows):
    """One answer. It never names a cause: two recordings cannot show one."""
    more, less, same, close, unknown = ([row for row in rows if row['change'] == change]
                                        for change in (MORE, LESS, SAME, CLOSE, UNKNOWN))
    if not (more or less or same or close):
        reasons = {row['why'] for row in unknown} or {PLACEMENT}
        return ' '.join([NO_ANSWER, *(advice for why, advice in ADVICE.items() if why in reasons)])
    rest = f" Can't tell for {_names(unknown)}." if unknown else ''
    if close and not more and not less:
        return (f'Too close to call for {_names(close)}. Two ordinary days in a room where nothing was moved '
                'can differ this much too.' + rest)
    if not more and not less:
        which = 'each body part' if not unknown else _names(same)
        return f'No clear change: two or more base stations reached {which} about as much of the time as before.' + rest
    if len(more + less) == 1:
        row, = more + less
        return (f"Two or more base stations reached your {row['role']} {_percent(row['b_pct'])} of the time. "
                f"Before, it was {_percent(row['a_pct'])}." + rest)
    text = 'Two or more base stations reached ' + (
        f'{_names(more)} more of the time than before' if more else f'{_names(less)} less of the time than before')
    return text + (f', and {_names(less)} less.' if more and less else '.') + rest


HEAD = ['Body part', 'Before', 'After', 'Change']


def _label(row):
    return body_names.possibly(row['role']) if row['guessed'] else row['role'].capitalize()


def table_rows(result):
    return [(_label(row), _percent(row['a_pct']), _percent(row['b_pct']),
             CHANGES.get(row['change']) or f"Can't tell: {WHY[row['why']]}") for row in result['rows']]


DETAIL_HEAD = ['Body part', 'Fewer than two, before', 'Fewer than two, after', 'Time counted, before', 'Time counted, after']


def detail_rows(result):
    def clock(value):
        return '-' if value is None else recording_time(value)

    return [(_label(row), *(clock(row[key]) for key in ('a_fewer_s', 'b_fewer_s', 'a_counted_s', 'b_counted_s')))
            for row in result['rows']]


def notes(result):
    """What the numbers mean, for More detail."""
    lines = [f"Base stations that gave light: {result['before_stations']} before, {result['after_stations']} after.",
             f'A station counts while two or more sensors catch at least {STEADY:.0%} of its sweeps. Time without light '
             'counts as fewer than two, even when the position was lost. Time with too few motion samples is left out. '
             'Each recording leaves out time when it shows the tracker was not worn.',
             'The Body-part map counts any light at all, and only while the position is known. So its time with fewer than '
             'two is usually shorter.',
             f'About the same means at most {100 * EQUAL:.0f} points apart. Too close to call means no further apart than two '
             'ordinary days in a room where nothing was moved. That can be 100% one day and 70% another. '
             'Even added stations can stay below that.',
             'How and where you move changes these numbers too, for example sitting on the floor. So a difference does '
             'not show why.']
    if any(row['guessed'] for row in result['rows']):
        lines.append('Some body parts are guesses. Check them on Trackers in both recordings.')
    return lines


def known(result):
    """Whether at least one body part got an answer."""
    return any(row['change'] != UNKNOWN for row in result['rows'])


def section(result, still=''):
    """The part of compare.html. still: whether this part holds although the rest said "Not comparable yet"."""
    top = (f'<h3>{TITLE}</h3>' + (f'<p>{still}</p>' if still and known(result) else '')
           + f'<p><strong>{escape(result["headline"])}</strong></p>')
    if not result['rows']:
        return top
    return (top + (table(HEAD, table_rows(result)) if known(result) else '')
            + '<details><summary>More detail</summary>' + ''.join(f'<p>{escape(line)}</p>' for line in notes(result))
            + table(DETAIL_HEAD, detail_rows(result)) + '</details>')
