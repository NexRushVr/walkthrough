"""The time of day beside a moment, and the box on Timeline that finds a typed time. Never shown with hidden IDs."""

from imgui_bundle import IM_COL32, imgui

from walkthrough import moment
from walkthrough.report import recording_time

from . import theme, tips

FIND = 'Find a clock time'


class Moments:
    """The clock of one opened report and what was typed for it. A new report starts with a new one."""

    def __init__(self, clock=None):
        self.clock = clock
        self.typed = self.error = ''
        self.jump = None  # (seconds, whether the second was typed) of the last time found
        self.focus = False

    @classmethod
    def read(cls, result, body, activity):
        """Called on the worker thread that loads a report, because it looks at the source file."""
        from walkthrough import replay

        name, duration = body.get('recording'), (activity or {}).get('duration_s')
        if (result.anonymized or result.synthetic or result.source is None or not isinstance(name, str)
                or type(duration) not in (int, float)):
            return cls()
        return cls(moment.read(result.source, name, duration,
                               cut_off=result.recording_note == replay.CUT_OFF_NOTE))


def _clock(app):
    return None if app.anonymize or app.data is None else app.data.times.clock


def when(app, t):
    """ "at 21:43:12, about 3 minutes before you saved", or nothing."""
    clock = _clock(app)
    return clock.when(t) if clock and t is not None else ''


def sentence(app, t):
    text = when(app, t)
    return f'That was {text}.' if text else ''


def can_find(app):
    clock = _clock(app)
    return bool(clock and clock.start)


def ask(app):
    """Open the details with the cursor in the box."""
    app.expanded.add('Timeline')
    app.data.times.focus = True
    app.wake()


def _jumped(app):
    """The typed time, while it is still what the page shows."""
    state = app.data.times
    if state.jump and can_find(app) and app.focus_device is None and app.focus_time == state.jump[0]:
        return state.jump
    return None


def go(app):
    state = app.data.times
    try:
        found = state.clock.find(state.typed)
    except ValueError as error:
        state.error = str(error)
        return
    state.error, state.jump = '', found
    app.show_moment(None, found[0])


def box(app):
    """At the top of the Timeline details."""
    if not can_find(app):
        return
    state = app.data.times
    imgui.set_next_item_width(min(imgui.get_font_size() * 10, imgui.get_content_region_avail().x * .5))
    if state.focus:
        imgui.set_keyboard_focus_here()
        state.focus = False
    entered, state.typed = imgui.input_text_with_hint(
        '##clock-time', state.clock.time(0)[:5], state.typed,
        imgui.InputTextFlags_.enter_returns_true | imgui.InputTextFlags_.auto_select_all)  # the next time replaces this one
    theme.continue_row(FIND, button=True)
    if tips.button(FIND) or entered:
        go(app)
    if state.error:
        tips.colored(theme.WARN, state.error)


def window(app, start, end, duration):
    """A typed minute shows that whole minute. Anything else keeps the page's own window."""
    jump = _jumped(app)
    if jump is None or jump[1] or app.full_time:
        return start, end
    start = max(0., min(jump[0], duration - 60))
    return start, min(duration, start + 60)


def mark(app, start, end):
    """A line at the typed time, over the ruler that was drawn last."""
    jump = _jumped(app)
    if jump is None or not start <= jump[0] <= end:
        return
    low, high = imgui.get_item_rect_min(), imgui.get_item_rect_max()
    x = low.x + (high.x - low.x) * (jump[0] - start) / max(end - start, .001)
    k = theme.scale()
    imgui.get_window_draw_list().add_line((x, low.y + 24*k), (x, high.y), IM_COL32(245, 247, 255, 255), 2*k)


FELT = ('loss', 'jump', 'freeze', 'disconnect')  # what a headline names. Rejected light can be marked every few seconds
AROUND_S = 15.  # nobody remembers the exact second, so one of those this near goes before rejected light


def _nearest(clips, start, end, lead=None):
    """The marked problem nearest to a typed second or minute. Of several inside it, the one that leads the report
    (its device and moment), then the strongest, then the first. What happened while a tracker was not worn is no
    problem."""
    def order(row):
        away, felt = max(row['start_s'] - end, start - row['end_s'], 0), row['kind'] in FELT
        return (max(0, away - AROUND_S * felt), not felt, away, (row['device'], row['start_s']) != lead, -row['severity'],
                row['start_s'])
    return min((row for _, _, clip, _ in clips for row in clip['evidence'] if not row.get('not_worn')), key=order,
               default=None)


def describe(app, clips):
    """What a typed time shows, or nothing when the page shows something else."""
    from walkthrough.timeline_page import evidence

    jump = _jumped(app)
    if jump is None:
        return False
    if app.data.times.error:
        return True  # the box says why the new time was not found
    t, exact = jump
    clock = app.data.times.clock
    typed = clock.time(t) if exact else clock.time(t)[:5]
    tips.text(f'{typed} is {recording_time(t)} in the recording.')
    lead = app.data.cards['Tracking']
    row = _nearest(clips, t, t if exact else clock.minute_end(t), (lead.device, lead.moment))
    if row is None:
        tips.text('No problem with a time was marked in this recording.' if app.data.activity.get('unplaced_problems') else
                  'No problems were marked while the trackers were worn.' if clips else
                  'No problems were marked in this recording.')
        return True
    tips.text(f'Nearest marked problem: {evidence(row, app.data.station_names)}. That was at {clock.time(row["start_s"])}.')
    if tips.button('Show nearest problem'):
        app.show_moment(row['device'], row['start_s'], evidence=row)
    return True
