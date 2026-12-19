"""Radio over time tab: Doorman channel loss by hour or by day, receiver health and a day/evening channel split.

Every walkthrough radio command and option has a control here. Long work runs on the app's worker; the startup
update and the watch run on their own threads, so opening a recording never waits for them, and the app stops
both when it closes. Handlers are small functions of the app, so tests drive them without drawing.
"""

from colorsys import hls_to_rgb
from dataclasses import dataclass, field
from datetime import time as clock_time
from functools import cached_property
import json
from pathlib import Path
from threading import Event, Thread

from imgui_bundle import imgui, implot
import numpy as np

from walkthrough import radio_cli, radio_history, radio_page, replay

from . import safety, theme, tips
from .textures import Image


BIN_LABELS = ('Automatic', *(f'{minutes} min' for minutes in radio_page.BIN_CHOICES))
FLUSH_SECONDS = 60
NO_HISTORY = 'There is no radio history yet. Start SteamVR with openhouse, then update or import logs.'
KEEP_OPENING = ('Open Walkthrough at least every other SteamVR session, or keep Watch on while you play, to keep a '
                'full history: openhouse keeps only its last two logs.')

# A discrete ImPlot palette keeps missing and switched-off cells separate from
# measured loss, including zero. Each hue has a second, low-confidence shade.
_MISSING, _OFF = 0, 1
_HUES = radio_page.GREEN_HUE + 1
_PALETTE = np.array([
    (.105, .12, .15, 1), (.31, .34, .37, 1),
    *((*hls_to_rgb(hue / 360, radio_page.LIGHTNESS / 100, radio_page.SATURATION / 100), alpha)
      for alpha in (1, radio_page.FAINT_OPACITY / 100) for hue in range(_HUES)),
], dtype=np.float32)
_RGBA = np.rint(_PALETTE * 255).astype(np.uint8)


def _shade(value, faint=False):
    return 2 + radio_page.loss_hue(max(0, value)) + (_HUES if faint else 0)


@dataclass
class RadioChart:
    data: dict
    colors: np.ndarray
    description: str
    note: str

    @classmethod
    def build(cls, data, trimmed=False):
        clock = 'days' in data
        colors = np.empty(np.shape(data['loss']), dtype=np.float64)
        for row, values in enumerate(data['loss']):
            for col, value in enumerate(values):
                if value is None:
                    colors[row, col] = _OFF if data['off'][row][col] else _MISSING
                else:
                    faint = clock and data['measured'][row][col] < radio_page.FAINT_BELOW
                    colors[row, col] = _shade(value, faint)
        if clock:
            description = (f"Average percentage of failed radio exchanges by channel over "
                           f"{radio_page.days_label(data['days'])}.")
            note = radio_page.BIAS
        elif 'bin_minutes' in data:
            span = radio_page.days_label(len({when[:10] for when in data['columns']}))
            description = (f"Percentage of failed radio exchanges on each channel over {span}, "
                           f"{data['bin_minutes']} min per column (local time).")
            note = radio_page.trim_note(data['columns'][0]) if trimmed else ''
        else:
            description = ('Failed radio exchanges by channel (%). Each day shows daytime on the left '
                           'and evening on the right.')
            note = ''
        return cls(data, colors, description, note)

    @cached_property
    def image(self):
        rows, width = self.colors.shape
        return Image(width, rows, _RGBA[self.colors.astype(np.intp)].tobytes())

    @cached_property
    def frequencies(self):
        return [str(freq) for freq in reversed(self.data['frequencies'])]

    @cached_property
    def ticks(self):
        columns = self.data['columns']
        dated = 'bin_minutes' in self.data
        width = len(columns)
        if self.data.get('periods'):
            # Day and evening are adjacent bins. Label the pair once, keeping both full names for hover.
            step = 2
            labels = [when.rsplit(' ', 1)[0] for when in columns[::step]]
        else:
            step = max(1, (width + 2) // 4) if dated else max(1, width // 12)
            labels = [when[5:] if dated else (when[:2] if len(when) == 5 else when) for when in columns[::step]]
        if len(labels) == 1:
            labels.append('')  # ImPlot requires two ticks. Place the spare outside the plot.
        return step, labels

    def tooltip(self, row, col):
        data = self.data
        value = data['loss'][row][col]
        count = data['measured'][row][col]
        off = data['off'][row][col]
        if value is None:
            label = 'channel switched off' if off else 'no readings'
        else:
            label = f"{value:.1f}% failed radio exchanges, {count} reading{'s' if count != 1 else ''}"
            if off:
                label += f', {off} off'
        return f"{data['frequencies'][row]} MHz, {data['columns'][col]}: {label}"


@dataclass(frozen=True)
class Options:
    """The tab's controls, read once on the UI thread when a job starts. Each matches a radio command option."""
    bin_minutes: int | None = None  # report --bin-minutes
    morning: clock_time = clock_time(6)  # suggest/report --morning
    evening: clock_time = clock_time(20)  # suggest/report --evening
    days: int = radio_history.VIEW_DAYS  # report/suggest --since, as the newest N days
    exclude: tuple = ()  # suggest --exclude
    receivers: tuple | None = None  # suggest --dongle; None means the receivers seen in the last week
    settings: Path | None = None  # suggest --settings; None means openhouse's own settings, read only


@dataclass
class RadioView:
    """Everything the tab shows, built off the UI thread from one read of the history."""
    events: list
    lines: list
    limited: bool
    names: dict
    clock: dict  # receiver name -> chart
    timeline: dict
    summary: dict
    split: dict | None
    split_error: str | None
    settings: dict  # period -> settings JSON with exact serials; empty in anonymous mode
    options: Options = field(default_factory=Options)  # what the charts and the split were built with

    @cached_property
    def receivers(self):
        return sorted(self.clock)

    @cached_property
    def health_rows(self):
        rows = []
        for name, row in self.summary['receivers'].items():
            rate = row['sync_losses_per_hour']
            rows.append((name, f"{row['day_readings']:,} ({row['days']})",
                         f"{row['evening_readings']:,} ({row['evenings']})", f"{row['sync_windows']:,}",
                         f"{row['sync_losses']:,}", '-' if rate is None else f'{rate:.2f}', f"{row['cycle_restarts']:,}"))
        return rows

    @property
    def morning(self):
        return self.options.morning

    @property
    def evening(self):
        return self.options.evening

    @classmethod
    def build(cls, events, lines, *, limited=False, anonymous=False, options=Options(), cancel=None):
        morning, evening = options.morning, options.evening
        names = radio_page.names_for(events, anonymous)
        clock = {data['dongle']: RadioChart.build(data) for data in
                 radio_page.clock_maps(events, names, anonymous=anonymous, morning=morning, evening=evening)}
        replay.check_cancel(cancel)
        visible = []
        if anonymous:
            maps = radio_page.period_timeline_maps(events, names, morning=morning, evening=evening, visible=visible)
            trimmed = set()
        else:
            maps, trimmed = radio_page.timeline_maps(radio_page.timeline_events(events), names, options.bin_minutes,
                                                     visible=visible)
        timeline = {data['dongle']: RadioChart.build(data, data['dongle'] in trimmed) for data in maps}
        replay.check_cancel(cancel)
        summary = radio_history.summary(events, morning=morning, evening=evening)
        summary['receivers'] = {names[serial]: row for serial, row in summary['receivers'].items()}
        summary['interpretations'] = radio_page.interpretations(events, names, morning, evening)
        summary['timeline_interpretations'] = radio_page.interpretations(visible, names, morning, evening)
        split, split_error, settings = None, None, {}
        receivers = [serial for serial in options.receivers or () if serial in names]
        dongles = receivers or radio_history.recent_dongles(events)
        if dongles:
            try:
                policy = radio_history.read_policy(options.settings or radio_history.default_settings())
                split = radio_history.suggest_split(events, policy, morning=morning, evening=evening, dongles=dongles,
                                                    exclude=options.exclude)
                if not anonymous:
                    settings = {period: json.dumps(radio_history.settings_block(policy, split, period), indent=2)
                                for period, reason in split['reasons'].items() if reason is None}
            except radio_history.NoSplit as error:
                split, split_error = None, str(error)  # expected guidance about the available readings
            except (OSError, ValueError) as error:
                safety.record('radio settings', error)
                split, split_error = None, 'Could not read the channel settings. Check the selected file.'
        return cls(events, lines, limited, names, clock, timeline, summary, split, split_error, settings, options)


@dataclass
class RadioState:
    view: RadioView | None = None
    error: str | None = None  # the last update or report failure, also shown in the status line
    receiver: int = 0
    timeline: bool = False
    bins: int = 0  # index into BIN_LABELS
    morning: int = 6
    evening: int = 20
    days: int = radio_history.VIEW_DAYS
    exclude: set = field(default_factory=set)
    receivers: set | None = None  # serials chosen for the split; None: the receivers seen in the last week
    settings: Path | None = None
    confirm_clear: bool = False
    loading: Thread | None = None  # the startup update, on its own thread so the worker stays free
    loading_stop: Event = field(default_factory=Event)
    watch: Thread | None = None
    watch_stop: Event = field(default_factory=Event)
    watch_note: str | None = None
    watch_added: int = 0
    watch_minutes: int = 0  # watch --minutes; 0 watches until stopped
    watch_file: Path | None = None  # watch -o: also write the new readings to this new watch file

    @property
    def bin_minutes(self):
        return radio_page.BIN_CHOICES[self.bins - 1] if self.bins else None

    def clock_times(self):
        return clock_time(self.morning), clock_time(self.evening)

    def options(self):
        morning, evening = self.clock_times()
        return Options(self.bin_minutes, morning, evening, self.days, tuple(sorted(self.exclude)),
                       None if self.receivers is None else tuple(sorted(self.receivers)), self.settings)


def _failure(error):
    message = safety.failure('radio', error)
    if isinstance(error, replay.InputError):
        for text in (radio_history.DAMAGED, radio_history.BAD_ZIP, radio_history.BUSY, radio_history.IN_USE,
                     radio_history.LINKED, radio_history.LINKED_FOLDER, radio_history.LINKED_LOCK,
                     radio_history.BAD_WATCH, radio_history.TOO_LARGE, radio_history.NOT_CLEARED):
            if error.args == (text,):
                return text
    return message


def _view_task(app, options, imports, update_logs):
    """Update the history (optional), read the chosen days and build the view. Returns a finished event."""
    anonymous = app.anonymize

    def task(progress, cancel):
        try:
            lines = []
            if update_logs:
                progress('Updating radio history', .1)
                lines = radio_cli.history_lines(radio_history.update_history(cancel=cancel), anonymous)
            if imports:
                extra = radio_history.update_history(sources=imports, cancel=cancel)
                lines = [f'Imported {len(imports)} file{"s" if len(imports) != 1 else ""}.',
                         *radio_cli.history_lines(extra, anonymous)]
            progress('Preparing radio charts', .5)
            events, limited = radio_history.view_events(days=options.days, cancel=cancel)
            if not update_logs and not imports and app.radio.view is not None:
                lines = app.radio.view.lines
            return 'radio', RadioView.build(events, lines, limited=limited, anonymous=anonymous, options=options,
                                            cancel=cancel)
        except replay.RunCancelled:
            raise  # the worker reports Cancelled
        except Exception as error:
            return 'radio_failed', _failure(error)

    return task


def _valid(app):
    if app.radio.morning >= app.radio.evening:
        app.status, app.error = 'The morning must come before the evening.', True
        return False
    return True


@safety.action('radio')
def update(app, imports=None):
    """Read openhouse's logs (and any imports) into the history, then rebuild the view. On the worker."""
    if app.busy or app.radio.loading is not None or not _valid(app):
        return
    app._start(_view_task(app, app.radio.options(), imports, update_logs=True), keep_result=True, area='radio')


@safety.action('radio')
def update_in_background(app):
    """The desktop launch: the same update on its own thread, so opening a recording never waits for it."""
    state = app.radio
    if state.loading is not None or not _valid(app):
        return
    stop = state.loading_stop = Event()
    task = _view_task(app, state.options(), None, update_logs=True)

    def run():
        try:
            event = task(lambda *_: None, stop.is_set)
        except replay.RunCancelled:
            event = None
        except (Exception, SystemExit) as error:
            event = 'radio_failed', _failure(error)
        app.events.put(('radio_background', event))

    loading = Thread(target=run, name='walkthrough-radio-startup', daemon=True)
    loading.start()
    state.loading = loading


@safety.action('radio')
def rebuild(app):
    """Apply changed options: read the history again (openhouse's logs are not read) and rebuild the view."""
    if app.radio.view is None or app.busy or app.radio.loading is not None or not _valid(app):
        return
    app._start(_view_task(app, app.radio.options(), None, update_logs=False), keep_result=True, area='radio')


@safety.action('picker')
def pick_import(app):
    from imgui_bundle import portable_file_dialogs

    folder = app.bug_reports if app.bug_reports.is_dir() else Path.home()
    app.dialog = portable_file_dialogs.open_file(
        'Import openhouse logs, bug reports or watch files', str(folder),
        ['Logs, bug reports and watch files', '*.txt *.zip *.jsonl'], portable_file_dialogs.opt.multiselect)
    app.dialog_action = lambda paths: update(app, imports=paths)
    app.dialog_action.multiple = True


@safety.action('picker')
def pick_settings(app):
    """suggest --settings: choose a copy of openhouse's settings to read the channel rules from (read only)."""
    from imgui_bundle import portable_file_dialogs

    app.dialog = portable_file_dialogs.open_file('Choose channel settings (read only)', str(Path.home()),
                                                 ['Settings', '*.json'])

    def chosen(path):
        app.radio.settings = path
        rebuild(app)

    app.dialog_action = chosen


@safety.action('radio')
def use_openhouse_settings(app):
    app.radio.settings = None
    rebuild(app)


@safety.action('picker')
def pick_watch_file(app):
    """watch -o: also save the watched readings to a new watch file."""
    from imgui_bundle import portable_file_dialogs

    app.dialog = portable_file_dialogs.save_file('Save watched readings to a new watch file', str(app.reports),
                                                 ['Watch files', '*.jsonl'])

    def chosen(path):
        if path.suffix.lower() != '.jsonl':
            path = path.with_name(path.name + '.jsonl')
        app.radio.watch_file = path

    app.dialog_action = chosen


@safety.action('watch')
def toggle_watch(app):
    state = app.radio
    if state.watch is not None:
        stop_watch(app, wait=False)
        return
    stop = state.watch_stop = Event()
    state.watch_added = 0
    seconds = state.watch_minutes * 60 or None
    output = state.watch_file

    def run():
        try:
            added = radio_history.watch_history(stop=stop, seconds=seconds, flush_seconds=FLUSH_SECONDS, output=output,
                                                on_flush=lambda result: app.events.put(('radio_watch', result)))
            app.events.put(('radio_watch_end', f'Watch stopped. Saved {added:,} new readings.'))
        except (Exception, SystemExit) as error:
            app.events.put(('radio_watch_failed', safety.failure('watch', error)))

    watch = Thread(target=run, name='walkthrough-radio-watch', daemon=True)
    watch.start()
    state.watch_file = None  # one file per watch: watch files are never overwritten
    state.watch = watch
    state.watch_note = ("Watching openhouse's log" + (f' for {state.watch_minutes} min' if seconds else '')
                        + '. New readings are saved every minute and when you stop.')


def stop_watch(app, wait=True):
    state = app.radio
    state.watch_stop.set()
    if wait and state.watch is not None:
        state.watch.join(10)


def stop(app, *, timeout=10):
    """When the app closes: stop the watch and the startup update and wait for them to save what they have."""
    stop_watch(app, wait=False)
    app.radio.loading_stop.set()
    for thread in (app.radio.watch, app.radio.loading):
        if thread is not None:
            thread.join(timeout=timeout)


def request_clear(app):
    app.radio.confirm_clear = True


@safety.action('radio')
def clear(app):
    """Remove the history after the in-app confirmation. On the worker."""
    app.radio.confirm_clear = False
    if app.busy or app.radio.loading is not None:
        return

    def task(progress, cancel):
        try:
            removed = radio_history.clear_history()
            return 'radio_cleared', 'Radio history cleared.' if removed else 'There was no radio history.'
        except replay.RunCancelled:
            raise  # the worker reports Cancelled
        except Exception as error:
            return 'radio_failed', _failure(error)

    app._start(task, keep_result=True, area='radio')


@safety.action('radio')
def open_report(app):
    """Write the radio page into a new reports folder, then open it. Anonymous mode writes the anonymous page."""
    from .output import staged_output

    view = app.radio.view
    if view is None or app.busy:
        return
    options = view.options

    def task(progress, cancel):
        progress('Writing radio report', .5)
        try:
            out = app._report_output('radio-')
            with staged_output(out, cancel) as staged:
                page = radio_page.write(view.events, staged / 'report', bin_minutes=options.bin_minutes,
                                        anonymous=app.anonymize, limited=view.limited, notes=view.lines[1:],
                                        morning=options.morning, evening=options.evening, split=view.split,
                                        split_error=view.split_error, cancel=cancel)
            return 'radio_report', out / 'report' / page.name
        except replay.RunCancelled:
            raise  # the worker reports Cancelled
        except Exception as error:
            return 'radio_failed', _failure(error)

    app._start(task, keep_result=True, area='radio')


@safety.action('radio')
def copy_settings(app, period, clipboard=None):
    text = app.radio.view.settings.get(period) if app.radio.view else None
    if text:
        (clipboard or imgui.set_clipboard_text)(text)
        app.status = f'Copied the {period} settings. They contain receiver serials: keep them private.'
        app.error = False


def handle(app, event, value):
    """Apply a finished radio job or a watch note. Returns whether the event was a radio event."""
    state = app.radio
    if event == 'radio_background':
        state.loading = None
        if value is not None:
            quiet = (app.busy or app.error) and value[0] == 'radio'
            status = app.status, app.error
            handle(app, *value)
            if quiet:
                app.status, app.error = status
        return True
    if event == 'radio':
        names = sorted(value.clock)
        shown = sorted(state.view.clock) if state.view else []
        previous = shown[state.receiver] if state.receiver < len(shown) else None
        state.view, state.error = value, None
        state.receiver = names.index(previous) if previous in names else 0
        app.status, app.error = ('Radio history ready' if value.clock else 'No channel readings found'), False
    elif event == 'radio_failed':
        state.error = value
        app.show_error(value)
    elif event == 'radio_cleared':
        state.view, state.error, state.receiver = None, None, 0
        app.status, app.error = value, False
    elif event == 'radio_report':
        from .share import open_page

        try:
            open_page(value, app.scratch)
            app.status, app.error = 'Radio report opened', False
        except OSError as error:
            app.show_error(safety.failure('report', error))
    elif event == 'radio_watch':
        state.watch_added += value.added
        state.watch_note = f'Watching openhouse\'s log. {state.watch_added:,} new readings saved so far.'
    elif event in ('radio_watch_end', 'radio_watch_failed'):
        state.watch, state.watch_note = None, value
        if event == 'radio_watch_failed':
            app.show_error(value)
    else:
        return False
    return True


def _plot_cells(chart, low, high):
    """Fallback for headless frames and drivers without a usable texture."""
    name = 'Walkthrough channel loss'
    if implot.get_colormap_index(name) == -1:
        implot.add_colormap(name, _PALETTE)
    implot.push_colormap(name)
    try:
        implot.plot_heatmap('##loss', chart.colors, 0, len(_PALETTE) - 1, '', low, high)
    finally:
        implot.pop_colormap()


def _heatmap(chart, textures):
    data = chart.data
    rows, width = chart.colors.shape
    dated = 'bin_minutes' in data
    font = imgui.get_font_size()
    tips.text(chart.description)
    tips.hint('MHz, radio channel, failed radio exchange')
    step, labels = chart.ticks
    first = .5
    if data.get('periods'):
        first = 1.
        # On a narrow panel skip labels, never readings or tooltip positions.
        slots = max(1, int((imgui.get_content_region_avail().x / font - 5) / 4))
        stride = max(1, (width // 2 + slots - 1) // slots)
        if stride > 1:
            step *= stride
            labels = labels[::stride]
            if len(labels) == 1:
                labels.append('')
    flags = implot.Flags_.canvas_only | implot.Flags_.no_menus | implot.Flags_.no_box_select
    # Keep the last date label inside the panel even when its bin is very narrow.
    implot.push_style_var(implot.StyleVar_.plot_padding, (font * (3.2 if dated else 1), font * .75))
    try:
        if implot.begin_plot('##channel-loss', (-1, font * 23), flags):
            try:
                axes = implot.AxisFlags_.no_grid_lines | implot.AxisFlags_.no_tick_marks
                implot.setup_axes('', 'MHz', axes, axes)
                implot.setup_axes_limits(0, width, 0, rows, implot.Cond_.always)
                implot.setup_axis_ticks(implot.ImAxis_.y1, .5, rows - .5, rows, chart.frequencies, False)
                implot.setup_axis_ticks(implot.ImAxis_.x1, first, first + (len(labels) - 1) * step,
                                        len(labels), labels, False)
                low, high = implot.Point(0, 0), implot.Point(width, rows)
                texture = textures.get(chart.image) if textures else None
                if texture:
                    implot.plot_image('##loss', texture, low, high)
                else:
                    _plot_cells(chart, low, high)
                if implot.is_plot_hovered():
                    pos = implot.get_plot_mouse_pos()
                    if 0 <= pos.x < width and 0 <= pos.y < rows:
                        imgui.set_tooltip(chart.tooltip(rows - 1 - int(pos.y), int(pos.x)))
            finally:
                implot.end_plot()
    finally:
        implot.pop_style_var()

    high = radio_page.MAX_LOSS
    legend = ((_shade(0), '0% failed radio exchanges'), (_shade(high / 2), f'{high // 2}%'),
              (_shade(high), f'{high}% or more'), (_OFF, 'Channel switched off'))
    for i, (index, text) in enumerate(legend):
        if i:
            theme.continue_row(text, extra=font + imgui.get_style().item_spacing.x)
        imgui.color_button('##' + text, tuple(_PALETTE[index]), imgui.ColorEditFlags_.no_tooltip, (font, font))
        imgui.same_line()
        imgui.text_unformatted(text)
        tips.hint(text)
    imgui.color_button('##missing', tuple(_PALETTE[_MISSING]), imgui.ColorEditFlags_.no_tooltip, (font, font))
    imgui.same_line()
    faint = radio_page.FAINT_NOTE + ' ' if 'days' in data else ''
    tips.text(f'{radio_page.EMPTY_NOTE} {faint}Hover for details.')
    if chart.note:
        tips.text(chart.note)


def _percent(value):
    return '-' if value is None else f'{value:.2f}%'


def _split(app, view):
    tips.separator('Suggested channels')
    if view.split_error:
        tips.text(view.split_error)
        return
    if view.split is None:
        tips.text('No suggestion: there are no channel readings yet.')
        return
    if any(reason is None for reason in view.split['reasons'].values()):
        tips.text(radio_page.estimate_note(view.split))
    names = radio_page.split_names(view.split, view.names)
    # The hours the split was computed for, not the sliders' current position.
    morning, evening = view.morning, view.evening
    for period, hours in (('day', f'{morning:%H:%M}-{evening:%H:%M}'), ('evening', f'{evening:%H:%M}-{morning:%H:%M}')):
        tips.colored(theme.ACCENT, f'{period.title()} ({hours} local)')
        columns = ['Receiver', 'Current (MHz)', 'Estimated failed radio exchanges', 'Observed failed radio exchanges (windows)']
        reason = view.split['reasons'][period]
        if reason:
            tips.text(reason)
        else:
            columns += ['Suggested (MHz)', 'Estimated failed radio exchanges']
            if app.anonymize:
                tips.text('Settings to paste contain receiver serials, so they are hidden in anonymous mode.')
            else:
                theme.continue_row(f'Copy {period} settings', button=True)
                if tips.button(f'Copy {period} settings'):
                    copy_settings(app, period)
                if imgui.is_item_hovered():
                    imgui.set_tooltip('Contains receiver serials. Keep these settings private.')
        rows = []
        for serial, row in radio_history.period_rows(view.split, period).items():
            cells = [names[serial], ', '.join(map(str, row['current'])) or '-',
                     radio_history.estimate_text(row['current_pct'], row['current_measured']),
                     f"{_percent(row['observed_pct'])} ({row['windows']})"]
            if not reason:
                cells += [', '.join(map(str, row['proposed'])),
                          radio_history.estimate_text(row['proposed_pct'], row['proposed_measured'])]
            rows.append(cells)
        if rows:
            theme.table(f'split-{period}', columns, rows)
        for note in radio_page.worse_notes(view.split, period, view.names):
            imgui.push_style_color(imgui.Col_.text, theme.WARN)
            tips.text(note)
            imgui.pop_style_color()


def _health(view):
    tips.separator('Receiver history and timing problems')
    rows = view.health_rows
    if rows:
        theme.table('radio-health', ('Receiver', 'Day reporting windows (days)', 'Evening reporting windows (evenings)', 'Sync windows',
                                'Timing interruptions', 'Per monitored hour', 'Cycle restarts'), rows)
    else:
        imgui.text_disabled('No readings yet.')


def _released(changed):
    """Sliders apply once released, not on every frame of a drag."""
    return imgui.is_item_deactivated_after_edit() or (changed and not imgui.is_item_active())


def _options(app):
    """Chart and period options. Returns whether the view must be rebuilt."""
    state = app.radio
    changed = False
    imgui.set_next_item_width(imgui.get_font_size() * 7)
    moved, state.days = imgui.slider_int('Days shown', state.days, 1, radio_history.KEEP_DAYS)
    changed |= _released(moved)
    if not app.anonymize:
        theme.continue_row('Timeline bins', extra=imgui.get_font_size() * 8 + imgui.get_style().item_inner_spacing.x)
        imgui.set_next_item_width(imgui.get_font_size() * 8)
        moved, state.bins = tips.combo('Timeline bins', state.bins, list(BIN_LABELS))
        changed |= moved
    for label, name, low in (('Day starts', 'morning', 0), ('Evening starts', 'evening', 1)):
        if low:
            theme.continue_row(label, extra=imgui.get_font_size() * 6 + imgui.get_style().item_inner_spacing.x)
        imgui.set_next_item_width(imgui.get_font_size() * 6)
        moved, value = imgui.slider_int(label, getattr(state, name), low, 23, '%02d:00')
        setattr(state, name, value)
        changed |= _released(moved)
    return changed


def _split_options(app, view):
    """suggest --dongle, --exclude and --settings. Returns whether the view must be rebuilt."""
    state = app.radio
    changed = False
    if not tips.header('Advanced   /   Suggestion options'):
        return False
    tips.text('Receivers in the split (none ticked: the receivers seen in the last week):')
    for serial, name in sorted(view.names.items(), key=lambda item: item[1]):
        ticked = state.receivers is not None and serial in state.receivers
        moved, ticked = imgui.checkbox(f'{name}##receiver', ticked)
        if moved:
            chosen = set(state.receivers or ())
            chosen.symmetric_difference_update({serial})
            state.receivers = chosen or None
            changed = True
    tips.text('Channels to leave out (MHz):')
    for index, freq in enumerate(radio_history.FREQUENCIES):
        if index % 8:
            theme.continue_row(str(freq), extra=imgui.get_frame_height() + imgui.get_style().item_inner_spacing.x)
        moved, ticked = imgui.checkbox(f'{freq}##exclude', freq in state.exclude)
        if moved:
            state.exclude.symmetric_difference_update({freq})
            changed = True
    if tips.button('Choose channel settings file'):
        pick_settings(app)
    if state.settings is not None:
        theme.continue_row("Use openhouse's settings", button=True)
        if tips.button("Use openhouse's settings"):
            use_openhouse_settings(app)
        tips.text('Channel rules from a chosen file' if app.anonymize else
                           f'Channel rules from {state.settings}')
    else:
        tips.text("Channel rules from openhouse's settings, read only, when there are any.")
    return changed


def _watch_options(app):
    state = app.radio
    imgui.begin_disabled(state.watch is not None)
    label = 'Stop after (min, 0 = when you stop it)'
    width = imgui.get_font_size() * 6
    if width + imgui.calc_text_size(label).x + imgui.get_style().item_inner_spacing.x > imgui.get_content_region_avail().x:
        tips.text(label)
        label = '##watch-minutes'
    imgui.set_next_item_width(width)
    _, minutes = imgui.input_int(label, state.watch_minutes, 15, 60)
    state.watch_minutes = max(0, min(minutes, 7 * 24 * 60))
    theme.continue_row('Also save a watch file', button=True)
    if tips.button('Also save a watch file'):
        pick_watch_file(app)
    if state.watch_file is not None:
        tips.text('Watch file chosen' if app.anonymize else str(state.watch_file.name))
    imgui.end_disabled()


def _clear_popup(app):
    if app.radio.confirm_clear:
        imgui.open_popup('Clear radio history')
    visible, _ = imgui.begin_popup_modal('Clear radio history', flags=imgui.WindowFlags_.always_auto_resize)
    if visible:
        tips.text('Remove every saved radio reading? This cannot be undone. The next update reads '
                           'openhouse\'s two current logs again.')
        if tips.button('Clear history'):
            clear(app)
            imgui.close_current_popup()
        imgui.same_line()
        if tips.button('Keep it'):
            app.radio.confirm_clear = False
            imgui.close_current_popup()
        imgui.end_popup()


def _collection(app, view):
    state = app.radio
    imgui.begin_disabled(app.busy or app.dialog is not None or state.loading is not None)
    if tips.button('Update from openhouse logs'):
        update(app)
    theme.continue_row('Import logs or bug reports', button=True)
    if tips.button('Import logs or bug reports'):
        pick_import(app)
    theme.continue_row('Open wireless details', button=True)
    if tips.button('Open wireless details') and view is not None:
        open_report(app)
        app.wake()
    imgui.end_disabled()
    if state.watch is None and tips.button('Watch while playing'):
        toggle_watch(app)
    if state.watch is None and imgui.is_item_hovered():
        imgui.set_tooltip('Saves new readings from openhouse\'s log while Walkthrough stays open. '
                          'Stops when you click again or close Walkthrough.')
    _watch_options(app)
    imgui.separator()
    imgui.begin_disabled(app.busy or app.dialog is not None or state.loading is not None)
    if tips.button('Clear history'):
        request_clear(app)
    imgui.end_disabled()
    _clear_popup(app)
    if state.watch_note:
        tips.text(state.watch_note)


def draw(app):
    state = app.radio
    view = state.view
    if state.watch is not None:
        tips.colored(theme.GOOD, 'Watching for new receiver readings while Walkthrough is open.')
        if tips.button('Stop watching'):
            toggle_watch(app)
    if not view or not view.clock:
        tips.text("There isn't enough wireless history to compare yet.")
        tips.text('Import receiver logs or watch while playing to compare different times of day.')
    if state.error:
        imgui.push_style_color(imgui.Col_.text, theme.BAD)
        tips.text(state.error)
        imgui.pop_style_color()
    if view is None:  # A first import is available even before history is loaded.
        tips.text('Loading radio history...' if app.busy or state.loading is not None else
                           'Use Update from openhouse logs to read the radio history.')
    else:
        for line in view.lines:
            tips.text(line)
        if view.limited:
            tips.text(f'Showing the newest {radio_page.days_label(view.options.days)}.')
        if not view.events:
            tips.text(NO_HISTORY)
        elif not view.clock:
            tips.text(radio_page.NO_ROWS + '. ' + radio_page.NO_ROWS_HELP)
    if view and view.clock:
        names = view.receivers
        state.receiver = min(state.receiver, len(names) - 1)
        imgui.set_next_item_width(imgui.get_font_size() * 12)
        _, state.receiver = tips.combo('Receiver', state.receiver, names)
        label = 'Day and evening' if app.anonymize else 'Hour of day'
        extra = imgui.get_frame_height() + imgui.get_style().item_inner_spacing.x
        if imgui.radio_button(label, not state.timeline):
            state.timeline = False
        theme.continue_row('Timeline', extra=extra)
        if imgui.radio_button('Timeline', state.timeline):
            state.timeline = True
        key = 'timeline_interpretations' if state.timeline else 'interpretations'
        for line in view.summary.get(key, {}).get(names[state.receiver], ()):
            tips.text(line)
        tips.text(radio_page.BIAS)
        chart = (view.timeline if state.timeline else view.clock).get(names[state.receiver])
        if chart:
            _heatmap(chart, app.textures)
        else:
            tips.text('No channel readings in this period.')
    _collection(app, view)
    imgui.begin_disabled(app.busy or state.loading is not None)
    changed = _options(app)
    imgui.end_disabled()
    if view and view.events:
        if state.timeline:
            tips.text('Receiver history and suggestions use all days in the selected period.')
        _health(view)
        imgui.begin_disabled(app.busy or state.loading is not None or app.dialog is not None)
        changed |= _split_options(app, view)
        imgui.end_disabled()
        _split(app, view)
    imgui.spacing()
    tips.text(KEEP_OPENING)
    if changed:
        rebuild(app)
