"""What jumps and freezes in the replay mean for the player, and which headline comes first.

The order goes by how much of a body part's movement was wrong or gone:
1. Tracking was lost for a second or longer, or a device disconnected and stayed away for that long. A tracker that is
   gone for good goes before an interruption that was shorter than its absence.
2. A tracker jumped by 15 cm or more. A jump that the live driver log has too goes before one that only the replay has.
3. A tracker froze: its position stood still for half a second or longer while its motion sensors were moving.
4. Tracking was lost for less than a second, a device was disconnected for less, or one never started tracking.
What comes second is said in one more sentence (Verdict.also). Missing radio data has no place of its own in this
order. It is a cause, so it is said with whichever comes first, and the advice is then about the wireless link.
"""
from dataclasses import replace
from html import escape
from typing import NamedTuple

from . import body_names, driver_sidecar, jumps, radio_link, verdicts as v, wear
from .report import recording_time, table

LONG_S = 1.          # lost for this long or longer goes before a jump. verdicts rates it a problem too
BEFORE_S = .5        # a freeze that ended this shortly before a jump belongs to it
SAME_M, SAME_S = .02, 1.  # live and replay show the same jump when size and time differ by no more than this
NEAR_S = 2.          # a jump this near in the other one is that jump, however large it was there
LARGER = 1.25        # unless it was this many times as large while recording: then the player saw another jump
LITTLE_LIGHT = .2    # of the usual light of a tracker: less than this points at something in the way. One of four
                     # stations in full view gives .25, and the driver can track with one
UNLIKE = 1.1         # tracked times that differ by more than this share are said next to the numbers of jumps
LARGE = f'{100 * jumps.HEADLINE_M:.0f} cm or more'
RULE = (f'A jump: the position ended up {100 * jumps.JUMP_M:.0f} cm or more from where the tracker\'s own speed led. '
        'Fast movement is not a jump.')
FROZE = ('A freeze: the driver used no light from the base stations for the position and held it still for half a second '
         'or longer, while the motion sensors of that tracker were moving.')
UNKNOWN_CAUSE = 'The replay cannot tell what caused it or what you saw in VR.'
LOOK = ('Check what was between this tracker and the base stations: the recording has little light for it at that '
        'moment. Then repeat the move facing another way.')
REPEAT = 'Repeat the move and see if it jumps in the same place. Then try it facing another way.'
REPEAT_FREEZE = REPEAT.replace('jumps', 'freezes')
CLEAR = f'No tracker jumped by {LARGE} in the replay.'
CLEAR_WORN = CLEAR.replace('.', ' while it was worn.')


def cm(size):
    return f'{100 * size:.0f} cm'


def when(t):
    return recording_time(t, 2).partition('.')[0]


def _times(n, least=False):
    return f"{'at least ' if least else ''}{'once' if n == 1 else f'{n:,} times'}"


def seconds(value):
    return f'{value:.1f} seconds'


def score(row):
    """How far off a tracker was in all: the sum of its large jumps."""
    return sum(jump['distance_m'] for jump in row['largest_jumps'] if jumps.large(jump['distance_m']))


def ranked(section):
    """[(device, row)] of a replay part with a large jump, the worst first, then those that only froze."""
    rows = list((jumps.devices(section) or {}).items())
    large = sorted((item for item in rows if item[1]['large_jumps']), key=lambda item: -score(item[1]))
    froze = sorted((item for item in rows if not item[1]['large_jumps'] and item[1]['freezes']),
                   key=lambda item: -item[1]['longest_freezes'][0]['duration_s'])
    return large + froze


def _worst(row):
    """What a headline about this tracker names: its largest jump, or its longest freeze."""
    if row['large_jumps'] or not row['freezes']:
        return 'jump', row['largest_jumps'][0]
    return 'freeze', row['longest_freezes'][0]


def subject(body, device):
    """The body part when it is a fact, as in every other headline, else the device."""
    return body_names.owners(body).get(device, device)


def statement(row, subject, *, live=False, also='', only=False):
    """Your left foot jumped 11 times in the replay, by up to 24 cm. The worst was at 3:12.

    only: the live driver log covers that moment and has no such jump."""
    where = '' if live else ' in the replay'
    also, but = 'also ' if also else '', ', but not while you recorded' if only else ''
    kind, worst = _worst(row)
    if kind == 'jump':
        size, at = cm(worst['distance_m']), when(worst['recording_s'])
        if row['jumps'] == 1:
            return f'{subject} {also}jumped by {size} at {at}{where}{but}.'
        return f"{subject} {also}jumped {_times(row['jumps'])}{where}, by up to {size}. The worst was at {at}{but}."
    length, at = seconds(worst['duration_s']), when(worst['recording_s'])
    if row['freezes'] == 1:
        return f'{subject} {also}froze for {length} at {at}{where}.'
    return f"{subject} {also}froze {_times(row['freezes'])}{where}, for up to {length}. The longest was at {at}."


def froze_before(row, jump):
    """The freeze of this tracker that ended in that jump, or None."""
    return next((freeze for freeze in row['longest_freezes']
                 if freeze['recording_s'] < jump['recording_s']
                 <= freeze['recording_s'] + freeze['duration_s'] + BEFORE_S), None)


def before(row, which='that'):
    """That freeze in one sentence, or nothing. which: how the sentence calls the largest jump."""
    freeze = froze_before(row, row['largest_jumps'][0])
    return (f"Just before {which}, it froze for {seconds(freeze['duration_s'])}: the driver used no light for its "
            'position and held it still.') if freeze else ''


def _stood_still(row):
    """The freeze that belongs to what a headline about this tracker names, or None."""
    kind, worst = _worst(row)
    return froze_before(row, worst) if kind == 'jump' else worst


def attempt(section, device, row):
    """What to try next, the same on Home and in Details. A freeze only says that the driver used no light. Whether
    something was in the way is a question for the light in the recording."""
    if radio_link.follows(radio_link.rows(section).get(device)):
        return radio_link.ADVICE
    freeze = _stood_still(row)
    if freeze and freeze.get('light_share', 1.) < LITTLE_LIGHT:
        return LOOK
    return REPEAT if _worst(row)[0] == 'jump' else REPEAT_FREEZE


class Live(NamedTuple):
    """What the live driver log says about one tracker in the recorded time."""
    jumps: int
    least: bool      # there can be more: the report does not list them all, and some lie outside the recording
    largest: float = 0.
    at: float | None = None  # when the largest one was, in the recording


def _live_jumps(driver, live, device, duration):
    """(metres, recording time) of the listed live jumps in the recorded time while the tracker was worn."""
    section, offset = v._dict(driver).get('replay'), live['recording_offset_s']
    return [(jump['distance_m'], jump['t'] + offset) for jump in live['devices'][device]['largest_jumps']
            if 0 <= jump['t'] + offset <= duration and not wear.off_at(section, device, jump['t'] + offset)]


def live_row(driver, device, duration):
    """Live, or None: no driver log that can say."""
    live = driver_sidecar.usable(v._dict(driver).get('while_recording'))
    offset = live.get('recording_offset_s') if live else None
    row = live['devices'].get(device) if live else None
    if offset is None or row is None or row['jumps'] is None or not v._valid(duration):
        return None
    listed = row['largest_jumps']
    inside = _live_jumps(driver, live, device, duration)
    # The report lists the largest ones only. When all of those lie in the recording, the others count too.
    if len(inside) == len(listed):
        return Live(row['jumps'], False, *max(inside, key=lambda jump: jump[0], default=()))
    least = row['jumps'] > len(listed)
    if not inside:
        return None if least else Live(0, False)
    return Live(len(inside), least, *max(inside, key=lambda jump: jump[0]))


def in_live(driver, device, t, duration):
    """The size of the jump that the live driver log has of this tracker around this moment of the recording, or 0.
    None when that log cannot say: it does not cover the moment, lost the tracker around it or lists not all jumps."""
    live = driver_sidecar.usable(v._dict(driver).get('while_recording'))
    offset = live.get('recording_offset_s') if live else None
    row = live['devices'].get(device) if live else None
    if offset is None or row is None or row['jumps'] is None or not NEAR_S <= t - offset <= live['span_s'] - NEAR_S:
        return None
    near = [jump['distance_m'] for jump in row['largest_jumps'] if abs(jump['t'] + offset - t) <= NEAR_S]
    if near:
        return max(near)
    lost = any(loss['t'] + offset <= t + NEAR_S and loss['t'] + loss['duration_s'] + offset >= t - NEAR_S
               for loss in row['longest_lost'])
    return None if lost or row['jumps'] > len(row['largest_jumps']) else 0


def told(driver, section, duration):
    """[(device, row, only)] as ranked(), for a headline. Large jumps that the live driver log does not have are left out
    of a row that has others. only: the row has no others, so they are what it is about. Such a row comes last of those
    with a jump."""
    both, unsure, never, rest = [], [], [], []
    for device, row in ranked(section):
        if not row['large_jumps']:
            rest.append((device, row, False))
            continue
        large = [jump for jump in row['largest_jumps'] if jumps.large(jump['distance_m'])]
        live = [in_live(driver, device, jump['recording_s'], duration) for jump in large]
        gone = [jump for jump, size in zip(large, live) if size == 0]
        if len(gone) == len(large):
            never.append((device, row, True))
            continue
        kept = [jump for jump in row['largest_jumps'] if jump not in gone]
        shown = dict(row, jumps=row['jumps'] - len(gone), large_jumps=row['large_jumps'] - len(gone), largest_jumps=kept,
                     path=[] if gone and gone[0] is row['largest_jumps'][0] else row['path'], only_replay=len(gone))
        (both if any(live) else unsure).append((device, shown, False))
    for rows in (both, unsure):
        rows.sort(key=lambda item: -score(item[1]))
    return [*both, *unsure, *never, *rest]


def shown_row(section, result):
    """The row of the jump or freeze in a headline, for its picture and its page, or None. That jump comes first in it."""
    row = (jumps.devices(section) or {}).get(result.device) if result.kind in ('jump', 'freeze') else None
    found = row and next((jump for jump in row['largest_jumps'] if jump['recording_s'] == result.moment), None)
    if not found or result.kind != 'jump' or found is row['largest_jumps'][0]:
        return row
    # The saved path belongs to the largest jump of all.
    return dict(row, largest_jumps=[found, *(jump for jump in row['largest_jumps'] if jump is not found)], path=[])


def _only_while_recording(driver, section, duration):
    """(device, metres, moment) of the largest jump of LARGE that the live driver log has and the replay does not, or has
    much smaller. None when there is none. What the player had in VR is what counts for him."""
    live = driver_sidecar.usable(v._dict(driver).get('while_recording'))
    offset = live.get('recording_offset_s') if live else None
    if offset is None or not v._valid(duration):
        return None
    rows, found = jumps.devices(section) or {}, []
    for device in live['devices']:
        again = v._dict(rows.get(device)).get('largest_jumps', ())
        found += [(size, device, t) for size, t in _live_jumps(driver, live, device, duration) if jumps.large(size)
                  and size > LARGER * max((jump['distance_m'] for jump in again if abs(jump['recording_s'] - t) <= NEAR_S),
                                          default=0)]
    if not found:
        return None
    size, device, t = max(found)
    return device, size, t


def while_recording(driver, section, duration, body=None, *, found=None):
    """A sentence about the tracker with that jump, or nothing. Without a body, it names no device."""
    found = found or _only_while_recording(driver, section, duration)
    if found is None:
        return ''
    device, size, t = found
    who = subject(body, device).replace('Your', 'your', 1) if body is not None else 'a device'
    live = live_row(driver, device, duration)
    again = v._dict((jumps.devices(section) or {}).get(device)).get('largest_jumps', ())
    absent = not any(abs(jump['recording_s'] - t) <= NEAR_S for jump in again)
    if live is None or live.jumps == 1 and not live.least:
        return f"While you recorded, {who} jumped by {cm(size)} at {when(t)}.{' The replay does not show it.' * absent}"
    text = f'While you recorded, {who} jumped {_times(live.jumps, live.least)}, by up to {cm(live.largest)}.'
    if live.at != t and absent:
        return f'{text} The replay does not show the one of {cm(size)} at {when(t)}.'
    return f"{text} The worst was at {when(live.at)}.{' The replay does not show that one.' * (absent and live.at == t)}"


def _live_text(live):
    if not live.jumps:
        return 'While you recorded, it did not jump.'
    if live.jumps == 1 and not live.least:
        return f'While you recorded, it jumped once, by {cm(live.largest)} at {when(live.at)}.'
    return (f'While you recorded, it jumped {_times(live.jumps, live.least)}, by up to {cm(live.largest)}. '
            f'The worst was at {when(live.at)}.')


def _same(live, row):
    """Whether the live driver jumped as often as the replay, and as far at the same moment. Only then the headline
    needs no word about the replay."""
    worst = row['largest_jumps'][0]
    return (live is not None and not live.least and live.jumps == row['jumps']
            and abs(live.largest - worst['distance_m']) <= SAME_M and abs(live.at - worst['recording_s']) <= SAME_S)


def marked(result, row, body):
    """The largest jump or the longest freeze behind a headline, for a page that shows that moment only."""
    return statement(dict(row, jumps=1, freezes=1), subject(body, result.device), live=result.same_live,
                     only=result.only_replay)


def _clip(activity, device, kind, moment):
    return next((i for i, clip in enumerate(v._clips(activity), 1)
                 if any(e.get('kind') == kind and e.get('device') == device and v._valid(e.get('start_s'))
                        and abs(e['start_s'] - moment) < .001 for e in v._events(clip))), None)


def _rating(row):
    """A problem when it happened again. Once is something to check."""
    return v.PROBLEM if (row['large_jumps'] or row['freezes']) > 1 else v.CHECK


def _early(section, device, row):
    """What verdicts says about lost tracking right after a tracker was put on, for what a headline names here."""
    _, worst = _worst(row)
    return v.just_put_on(section, device, worst['recording_s'], worst['recording_s'] + worst.get('duration_s', 0.))


def _verdict(section, body, driver, activity, rows, said):
    """said: the device whose jump while recording has its own sentence."""
    device, row, only = rows[0]
    duration = v._dict(activity).get('duration_s')
    kind, worst = _worst(row)
    who = subject(body, device)
    same, live, still = False, None, _stood_still(row)
    if kind == 'jump':
        live = live_row(driver, device, duration)
        same = _same(live, row)
        note = before(row, 'that' if row['jumps'] == 1 else 'the worst one')
        meaning = 'The tracker appeared to jump to a spot its movement could not explain.'
        facts = (('Time in recording', recording_time(worst['recording_s'], 2)),
                 ('Largest jump', cm(worst['distance_m'])), ('Jumps of 5 cm or more', f"{row['jumps']:,}"))
        others = [name for name, other, _ in rows[1:] if other['large_jumps']]
        shared = f' jumped by {LARGE} too.'
    else:
        note = ''
        meaning = 'The driver used no light for its position and held it still, while its motion sensors were moving.'
        facts = (('Time in recording', recording_time(worst['recording_s'], 2)),
                 ('Longest freeze', seconds(worst['duration_s'])), ('Freezes', f"{row['freezes']:,}"))
        others = [name for name, *_ in rows[1:]]
        shared = ' froze too.'
    parts = [meaning, note]
    if still and still.get('light_share', 0.) >= LITTLE_LIGHT:
        parts.append('The recording does have light for it from that time.')
    if others:
        named = [subject(body, name) if i == 0 else subject(body, name).replace('Your', 'your', 1)
                 for i, name in enumerate(others[:2])]
        if len(others) > 2:
            named.append(f"{len(others) - 2} more tracker{'' if len(others) == 3 else 's'}")
        parts.append(radio_link.names(named) + shared)
    if missed := row.get('only_replay'):
        parts.append(f"The replay has {'one more' if missed == 1 else f'{missed} more'} of {LARGE} that did not happen while "
                     'you recorded.')
    if live is not None and not same and said != device:
        parts.append(_live_text(live))
    headline = statement(row, who, live=same, only=only)
    link = radio_link.rows(section).get(device)
    if radio := radio_link.follows(link):
        headline += ' Missing radio data comes first.'
        parts += [radio_link.pattern(link, 'this device'), radio_link.POINTS_TO]
    else:
        parts.append(UNKNOWN_CAUSE)
    early = _early(section, device, row)
    parts.append(early)
    moment = worst['recording_s']
    return v.Verdict(v.CHECK if only else _rating(row), headline, ' '.join(filter(None, parts)), attempt(section, device, row), facts, device,
                     v._placed(body, device), _clip(activity, device, kind, moment), moment=moment, radio=radio, kind=kind,
                     line=' '.join(filter(None, (note, early))),
                     same_live=same, only_replay=only, source=body_names.source(body, device))


def lead(result, driver, body=None, activity=None):
    """Put the replay's jumps and freezes in their place: into the headline, or into a second sentence."""
    section = v._dict(v._dict(driver).get('replay'))
    if result.rating == v.UNKNOWN or jumps.devices(section) is None:
        return result
    length = v._dict(activity).get('duration_s')
    rows, found = told(driver, section, length), _only_while_recording(driver, section, length)
    live = while_recording(driver, section, length, body or {}, found=found) if found else ''
    losses, group = wear.counted(section), v.together(section, length)
    away = bool(group) and v.away_s(section, group[0]) >= v.AWAY_S
    gone = (away if result.kind == 'disconnect' else
            bool(losses) and v.lasted(v.main_loss(losses, section, length), section, length) >= LONG_S)
    if away and not gone:
        # As a warning, that sentence has the IDs in it too. Now it is the headline.
        named = v.told_disconnect(section, body, group, ids=True)
        warning = result.warning.replace(f'{named} {v.LAY_THERE}', '').replace(named, '')
        gone, result = True, replace(v.disconnect(section, body, activity, group), warning=' '.join(warning.split()),
                                     left_out=result.left_out)
    if gone:
        also, second, behind = [result.also], (), None
        if rows:
            name, row, only = rows[0]
            kind, worst = _worst(row)
            also[:0] = statement(row, subject(body, name), also=True, only=only), _early(section, name, row)
            if _clip(activity, name, kind, worst['recording_s']):
                second = name, worst['recording_s']
                behind = _verdict(section, body, driver, activity, rows, found and found[0])
            if not only and _rating(row) == v.PROBLEM:
                result = replace(result, rating=v.PROBLEM)
        return replace(result, also=' '.join(filter(None, (*also, live))), second=second, behind=behind)
    if not rows:
        if result.rating == v.GOOD:
            clear = CLEAR_WORN if result.left_out else CLEAR
            result = replace(result, meaning=f'{result.meaning} {clear}')
            if live:
                result = replace(result, rating=v.CHECK, attempt=REPEAT)
        return replace(result, also=' '.join(filter(None, (result.also, live))))
    mine = _verdict(section, body, driver, activity, rows, found and found[0])
    also = v.other_losses(section, length)
    if not losses and result.rating != v.GOOD:
        also = result.headline  # a short disconnect, or a device that never started tracking
        also += f' {v.LAY_THERE}' if v.LAY_THERE in result.meaning else ''
    rating = v.PROBLEM if v.PROBLEM in (mine.rating, result.rating) else mine.rating
    return replace(mine, rating=rating, also=' '.join(filter(None, (live, also))), warning=result.warning, left_out=result.left_out)


# Comparing two reports.

def measures(section, device, tracked, *, worn=True):
    """What the detailed measurements of a comparison say about one device. worn: only while it was worn. Without that,
    also what the report leaves out, as the other report cannot tell when it was worn."""
    rows = jumps.devices(section, every=True) if tracked else None
    if rows is None:
        return dict(large_jumps=None, largest_jump_cm=None, freezes=None)
    row = rows.get(device) or dict(large_jumps=0, freezes=0, largest_jumps=())
    more = dict(large_jumps=0, freezes=0, largest_jump_m=None) if worn else jumps.left_out(section, device)
    sizes = [jump['distance_m'] for jump in row['largest_jumps'][:1]] + [more['largest_jump_m'] or 0]
    return dict(large_jumps=row['large_jumps'] + more['large_jumps'],
                largest_jump_cm=round(100 * max(sizes), 1) if max(sizes) else None,
                freezes=row['freezes'] + more['freezes'])


def change(subject, counts, minutes):
    """[line] for the summary of a comparison, or []. minutes: how long each side tracked while this was counted.

    Two replays of the same recording gave 11 and 14 large jumps. So a small difference is chance, and only one that
    is larger than chance (two standard deviations of the counts) is called better or worse. A tracker that was worn
    half as long has half as many jumps, so clearly different times are said and taken into account."""
    a, b = counts['a'], counts['b']
    if a is None or b is None or not a + b:
        return []
    first, second = minutes['a'], minutes['b']
    unlike = bool(first and second) and max(first, second) > UNLIKE * min(first, second)
    scale = second / first if unlike else 1  # what the first count would be in the time of the second one
    kind = 'same' if abs(b - a * scale) <= 2 * (a * scale ** 2 + b) ** .5 else 'better' if b < a * scale else 'worse'
    said = kind if kind != 'same' or a == b and not unlike else 'no clear change'
    before, after = (f'{n:g} in {_minutes(time)}' if unlike else f'{n:g}' for n, time in ((a, first), (b, second)))
    return [dict(change=kind, headline=f'{subject} jumps of {LARGE} in the replay: {before} -> {after}, {said}')]


def _minutes(value):
    return f'{value:.0f} minutes' if value >= 1.5 else '1 minute'


# The report pages.

def findings(section):
    """(device, text, what to try, link) for the list under Details: every jumping or freezing tracker, also with
    jumps too small for a headline. The three worst get a line."""
    rows = jumps.devices(section)
    if not rows:
        return
    order = list(rows)
    listed = ranked(section)
    listed += sorted((item for item in rows.items() if item not in listed),
                     key=lambda item: -item[1]['largest_jumps'][0]['distance_m'])
    for device, row in listed[:3]:
        text = statement(row, 'It')
        if row['large_jumps'] and row['freezes']:
            text += ' ' + statement(dict(row, large_jumps=0), 'It', also=True)
        if device == listed[:3][-1][0] and (more := len(listed) - 3) > 0:
            text += f" {more} more tracker{'' if more == 1 else 's'} jumped or froze too."
        small = not row['large_jumps'] and not row['freezes']
        yield device, text, SMALL if small else attempt(section, device, row), f'driver_log.html#replay-jumps-{order.index(device)}'


SMALL = 'Nothing to do if you did not notice it.'


def render(section):
    """The part of the driver log page about the replay's jumps."""
    rows = jumps.devices(section)
    if rows is None:
        return ''
    if not rows:
        return '<h3>Jumps in the replay</h3><p>No tracker jumped or froze. ' + escape(RULE) + '</p>'
    columns = ['Device', 'Jumps', f'Of these {LARGE}', 'Largest jump (cm)', 'Time in recording', 'Freezes',
               'Longest freeze (s)', 'Time in recording']

    def cells(device, row):
        jump = next(iter(row['largest_jumps']), None)
        freeze = next(iter(row['longest_freezes']), None)
        return [device, row['jumps'], row['large_jumps'],
                f"{100 * jump['distance_m']:.0f}" if jump else '-', recording_time(jump['recording_s'], 1) if jump else '-',
                row['freezes'], f"{freeze['duration_s']:.1f}" if freeze else '-',
                recording_time(freeze['recording_s'], 1) if freeze else '-']

    parts = [f'<h3>Jumps in the replay</h3><p>{escape(RULE)} {escape(FROZE)}</p>',
             table(columns, [cells(device, row) for device, row in rows.items()], 'replay-jumps')]
    single = [[device, recording_time(jump['recording_s'], 1), cm(jump['distance_m'])]
              for device, row in rows.items() for jump in row['largest_jumps']]
    if single:
        parts.append(f'<details><summary>Largest jumps (up to {jumps.LISTED} of each device)</summary>'
                     + table(['Device', 'Time in recording', 'Size'], single) + '</details>')
    return ''.join(parts)


def picture(section, result):
    """The path around the largest jump of the device in the headline, for the report's first card."""
    row = shown_row(section, result) if result.kind == 'jump' else None
    if not row or len(row['path']) < 2:
        return ''
    path = row['path']
    xs, ys = [p[1] for p in path], [p[2] for p in path]
    unit = min(420 / max(.2, max(xs) - min(xs)), 150 / max(.1, max(ys) - min(ys)))
    left = 240 - unit * (max(xs) + min(xs)) / 2
    middle = 100 + unit * (max(ys) + min(ys)) / 2

    def line(rows, color, dash=''):
        points = ' '.join(f'{left + unit * x:.1f},{middle - unit * y:.1f}' for _, x, y in rows)
        return f'<polyline points="{points}" fill="none" stroke="{color}" stroke-width="3"{dash}/>'

    def dot(point, color):
        return f'<circle cx="{left + unit * point[1]:.1f}" cy="{middle - unit * point[2]:.1f}" r="5" fill="{color}"/>'

    before, during, after = split(row)
    size = cm(row['largest_jumps'][0]['distance_m'])
    return (f'<svg viewBox="0 0 480 200" role="img" aria-label="Path before and after the jump of {size}" '
            'style="width:100%;max-width:480px;height:auto">'
            + line(before, 'var(--blue)') + line(after, 'var(--lit)')
            + line(during, '#e34545', ' stroke-dasharray="6 5"')
            + dot(during[0], 'var(--blue)') + dot(during[-1], 'var(--lit)') + '</svg>'
            f'<p class="sub">Seen from the side, one second before (blue) and after (green) the jump of {size} (red).</p>')


def split(row):
    """The saved path cut into before, during and after the jump. Neighbours share a point."""
    path = row['path']
    first = max(1, next((i for i, point in enumerate(path) if point[0] >= 0), len(path) - 1))
    last = max(first, max((i for i, point in enumerate(path) if point[0] <= row['path_jump_s'] + .001), default=first))
    return path[:first], path[first - 1:last + 1], path[last:]
