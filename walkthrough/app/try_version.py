"""Another version, a view of Overview: would another openhouse version have tracked this recording better?"""

import math

from imgui_bundle import IM_COL32, imgui

from walkthrough import body_names, radio_link, replay, tool_identity, try_version as tv, verdicts as v
from walkthrough.report import recording_time

from . import home, pictures, theme, tips

TAB = 'Another version'
QUESTION = 'Would another openhouse version have tracked this session better?'
HOW = ('Choose the lhtool.exe of that version. It is in the apps folder of the openhouse Windows release zip, '
       'after Extract All.')
LONG = 'Walkthrough then replays this recording with both versions, one after the other.'
ONLY_OWN = 'This needs your own recording, opened with device IDs shown. The demo and anonymous reports have none to replay.'
BUSY = 'Replaying with both versions. Cancel is in the line below.'
CHOOSE, AGAIN = 'Choose the other lhtool.exe', 'Repeat both replays'
RATINGS = {tv.BETTER: (v.GOOD, 'Better'), tv.WORSE: (v.CHECK, 'Worse'), tv.SAME: (v.UNKNOWN, 'About the same'),
           tv.UNKNOWN: (v.UNKNOWN, "Can't tell"), tv.IDENTICAL: (v.UNKNOWN, 'Same file')}
# Blue for the version in use and orange for the other one, on every picture. Checked for colour-blind readers.
MINE, OTHER = IM_COL32(79, 147, 234, 255), IM_COL32(217, 134, 90, 255)
ROWS = 5
SHOWN = 2  # trackers named on the card. More detail has them all.


def label(app, device):
    """The body part, as the other pages name it, or the tracker itself."""
    role, confirmed = v._role(app.data.body['devices'].get(device))
    if not role:
        return device
    return role.capitalize() if confirmed else body_names.possibly(role)


def _ranked(check):
    return sorted(check.rows, key=lambda row: (-abs(row.change), -max(tv.mean(row.a), tv.mean(row.b)), row.device))


def _plain(seconds):
    return tv.amount(seconds).replace(' seconds', ' s').replace(' second', ' s').replace(' minutes', '')


def bars(rows, legend):
    """Time without tracking per body part: two bars each, longest difference first."""
    def draw_bars(draw, x, y, w, h, k):
        pictures.frame(draw, x, y, w, h, k)
        left, right = x + 24*k, x + w - 24*k
        pictures.label(draw, left, y + 14*k, 'Time without tracking', big=True, width=right-left)
        top = y + 50*k
        for i, (name, color) in enumerate(zip(legend, (MINE, OTHER))):
            line = top + 26*i*k
            draw.add_rect_filled((left, line + 6*k), (left + 14*k, line + 20*k), color, 3*k)
            pictures.label(draw, left + 24*k, line, name, home.MUTED, width=right - left - 24*k)
        top += 64*k
        space = y + h - 14*k - top
        shown = rows[:max(1, min(ROWS, int(space / (62*k))))]
        most = max([max(a, b) for _, a, b in rows], default=0) or 1
        room = right - left - 84*k
        step = min(104*k, space / max(1, len(shown)))
        thick = min(20*k, (step - 36*k) / 2)
        size = min(imgui.get_font_size(), thick + 3*k)
        for i, (name, a, b) in enumerate(shown):
            line = top + i*step
            pictures.label(draw, left, line, name, width=right-left)
            for j, (value, color) in enumerate(((a, MINE), (b, OTHER))):
                bar = line + 27*k + j*(thick + 2*k)
                end = left + max(2*k, room * value/most)
                draw.add_rect_filled((left, bar), (end, bar + thick), color, min(4*k, (end-left)/2),
                                     imgui.ImDrawFlags_.round_corners_right)
                draw.add_text(imgui.get_font(), size, (end + 8*k, bar + (thick-size)/2), home.INK, _plain(value))
    return draw_bars


def _legend(check):
    """Both files with their codes. The first is the tool in use, also when the versions name them."""
    a, b = map(tv.capital, check.names)
    if check.alike:
        return a, b
    return f'{a}, file {check.a.code} (yours)', f'{b}, file {check.b.code}'


def _picture(app, check):
    # Trackers that never lost tracking say nothing, unless none did.
    rows = [(label(app, row.device), tv.mean(row.a), tv.mean(row.b)) for row in _ranked(check)]
    return bars([row for row in rows if row[1] or row[2]] or rows, _legend(check))


def _found(app, check):
    """What the numbers alone do not show: trackers that one version never found, found later or does not know."""
    lines = []
    for device, late, counted in sorted(check.late, key=lambda item: -abs(item[1])):
        if counted:
            lines.append(f'{label(app, device)}: {check.names[late > 0]} ' + (
                'never found it.' if math.isinf(late) else f'found it {tv.amount(abs(late))} later.'))
    lines += [f'{label(app, device)}: only {check.names[by_other]} knows this tracker, so it is not compared.'
              for device, by_other in check.only]
    if check.never:
        said = radio_link.names(v._some(v._said(body_names.owners(app.data.body), check.never)))
        lines.append(f"Neither version found a position for {said}, so {'they are' if len(check.never) > 1 else 'it is'} "
                     'not compared.')
    # Usually all trackers start later together, so they share one line.
    for name, start in zip(check.names, ([-late for _, late, counted in check.late if not counted and late < 0],
                                         [late for _, late, counted in check.late if not counted and late > 0])):
        if start:
            lines.append(f'At the start, {name} found {len(start)} tracker{"s" if len(start) > 1 else ""} later, by up to '
                         f'{tv.amount(max(start))}. That is not counted.')
    return lines


def _lines(app, check):
    if check.problem:
        return ()
    a, b = check.totals
    found = _found(app, check)
    lines = [f'All trackers together: {tv.amount(tv.mean(a))} without tracking with {check.names[0]}, '
             f'{tv.amount(tv.mean(b))} with {check.names[1]}.', *found[:SHOWN]]
    if len(found) > SHOWN:
        lines.append(f'{len(found) - SHOWN} more like this under More detail.')
    # A tracker that went the other way, or any that differs when all of them together do not.
    apart = [row for row in _ranked(check) if abs(row.change) > row.limit
             and (check.state == tv.SAME or (row.change < 0) != (check.change < 0))]
    if apart:
        lines.append('Not for every tracker: ' + '. '.join(
            f'{label(app, row.device)}, {_plain(tv.mean(row.a))} and {_plain(tv.mean(row.b))}' for row in apart[:SHOWN]) + '.')
    if check.unworn:
        lines.append(tv.NOT_WORN)
    lines.append(check.doubt or f'A difference up to {tv.amount(check.limit)} counts as none, because a replay can vary a little.')
    return tuple(lines)


def _ready(app):
    return app.can_try_version and not app.busy and app.dialog is None


def _actions(app, check):
    from .finding import Action

    ready = _ready(app)
    choose = Action('Choose another version' if check else CHOOSE, app.pick_version, ready, keep=True)
    if check is None or check.problem:
        return (choose,)
    repeat = (Action(AGAIN, lambda: app.try_version(repeat=True), ready, keep=True),)
    differ = check.moments and check.state != tv.SAME
    show = (Action('Show on timeline', lambda: _show(app, check.moments[0]), keep=True),) if differ else ()
    return (*repeat, *show, choose) if check.repeat else (*show, choose)


def _show(app, moment):
    app.show_moment(moment.device, moment.start)


def _seconds(app):
    return v._dict(app.data.activity).get('duration_s') or 0


def _notes(app, check):
    if not check:
        return ()
    notes = [note for note in (check.alike, *check.notes) if note]
    ran, saved = tool_identity.said_live(app.data.body), tool_identity.saved_with(app.data.body)
    build = replay._parse_build(ran or saved)
    if build and check.state != tv.IDENTICAL:
        recorded, numbers = build.number, [replay._version_number(side.said) for side in (check.a, check.b)]
        if numbers[1] and numbers[1] < recorded:
            notes.append(f'{tv.capital(check.names[1])} is older than openhouse {build.version}, which '
                         f'{"made this recording" if ran else "saved this bug report"}, so it may not read everything in it.')
        elif ran and None not in numbers and recorded not in numbers:
            notes.append(f'openhouse {build.version} ran live in this session. Neither of these two files is that version.')
    return tuple((theme.WARN, note) for note in notes)


def card(app):
    from .finding import Finding

    more = 'Every tracker, the moments that differ and what this cannot show'
    check = app.version_check
    if not app.can_try_version:
        return Finding(v.UNKNOWN, QUESTION, (ONLY_OWN,), (), None, more, 'Not available')
    if app.busy and app.worker_area == 'versions':
        return Finding(v.UNKNOWN, QUESTION, (BUSY,), (), None, more, 'Replaying')
    if check is None:
        limit = ((f'It is {recording_time(_seconds(app))} long. Under More detail you can choose to replay only the '
                  f'first {tv.FIRST_S/60:g} minutes.',) if _seconds(app) > 1.5 * tv.FIRST_S else ())
        return Finding(v.UNKNOWN, QUESTION, (HOW, LONG, *limit), _actions(app, None), None, more, 'Not checked')
    rating, tag = RATINGS[check.state]
    return Finding(rating, check.summary, _lines(app, check), _actions(app, check),
                   None if check.problem else _picture(app, check), more, tag, _notes(app, check))


def page(app):
    """More detail, or the whole page in a window too small for the card."""
    check = app.version_check
    if not app.brief:
        found = card(app)
        tips.colored(theme.ACCENT, found.tag)
        imgui.push_font(theme.emphasis())
        tips.text(found.headline)
        imgui.pop_font()
        for line in found.lines:
            tips.text(line)
        for i, action in enumerate(found.actions):
            if i:
                theme.continue_row(action.label, button=True)
            imgui.begin_disabled(not action.enabled)
            pressed = tips.button(action.label)
            imgui.end_disabled()
            if pressed:
                action.run()
                return
        for color, note in found.notes:
            tips.colored(color, note)
    if not app.can_try_version:
        return
    if _seconds(app) > 1.5 * tv.FIRST_S:
        tips.separator('How much to replay')
        imgui.begin_disabled(app.busy)
        if imgui.radio_button('Whole recording', not app.version_first):
            app.version_first = False
        if imgui.get_content_region_avail().x > 380*theme.scale():
            imgui.same_line()
        if imgui.radio_button(f'First {tv.FIRST_S/60:g} minutes', app.version_first):
            app.version_first = True
        imgui.end_disabled()
        tips.text('This applies to the next replay. The shorter one is faster and can miss what happened later.')
    if check and check.rows:
        _results(app, check)
    tips.separator('What this cannot show')
    for line in tv.LIMITS:
        tips.text(line)
    if check:
        tips.separator('Replay tools')
        for whose, side in (('Your replay tool', check.a), ('The other one', check.b)):
            # Without a comparison no replay is counted here, also when one of the two files did replay.
            runs = f', {len(side.runs)} replay' + ('' if len(side.runs) == 1 else 's') if side.runs else ''
            tips.text(f'{whose}: version {side.said or "unknown"}, file {side.code}{runs}')
            if side.build.version and (side.build.version != side.said or side.build.commit):
                # Another build's version file can lie there, so this is only what that file says.
                tips.text(f'The version file beside it says {side.build.label()}.')
            tips.text(str(side.tool))
        tips.text(tv.CODES)
        if check.rows and not check.repeat:
            imgui.begin_disabled(not _ready(app))
            pressed = tips.button(AGAIN)
            imgui.end_disabled()
            if pressed:
                app.try_version(repeat=True)


def _results(app, check):
    a, b = check.names
    tips.separator('Time without tracking')

    def every(values, show):
        shown = [show(value) for value in values]
        return shown[0] if len(set(shown)) == 1 else ', '.join(shown)

    theme.table('versions', ('Worn on', 'Tracker', tv.capital(a), tv.capital(b), 'Interruptions'),
                [(label(app, row.device), row.device, every(row.a, _plain), every(row.b, _plain),
                  f'{every(row.gaps_a, str)} / {every(row.gaps_b, str)}') for row in _ranked(check)],
                (1.2, 1.3, 1.1, 1.1, .9))
    if len(check.a.runs) > 1 or len(check.b.runs) > 1:
        tips.text('Several numbers in one place are the repeated replays, in order. One number means they agreed. '
                  f'Each repeat starts {tv.LATER_S:g} seconds later than the one before.')
    for line in _found(app, check):
        tips.text(line)
    tips.text(tv.COUNTED + (f' {tv.NOT_WORN}' if check.unworn else ''))
    tips.separator('Moments that differ')
    if not check.moments:
        tips.text('Both versions tracked and lost the same moments.')
        return
    if min(len(check.a.runs), len(check.b.runs)) == 1:
        tips.text(f'Short ones can come from the replay itself. {AGAIN} to see which ones stay.')
    for i, moment in enumerate(check.moments[:8]):
        tips.text(f'{recording_time(moment.start, 1)} to {recording_time(moment.end, 1)}   '
                  f'{label(app, moment.device)}: only {b if moment.by_other else a} tracked it.')
        if tips.button(f'Show on timeline##{i}'):
            _show(app, moment)
    if len(check.moments) > 8:
        tips.text(f'The longest 8 of {len(check.moments)}.')
