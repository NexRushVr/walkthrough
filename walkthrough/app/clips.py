"""Private recording controls beside Timeline's suggestions."""

import os
import re

from imgui_bundle import imgui, portable_file_dialogs

from walkthrough.report import recording_time
from . import theme, tips


def draw(app):
    if tips.header('Save a custom clip or active parts'):
        imgui.begin_disabled(app.busy or app.dialog is not None)
        _range(app)
        imgui.separator()
        tips.text('Skip quiet stretches and save each remaining part as a separate private ZIP. '
                  'Tracking problems and replay warm-up can still be included.')
        if tips.button('Save only the active parts'):
            app.pick_trim(active_only=True)
        imgui.end_disabled()


def _range(app):
    duration = app.data.activity['duration_s']
    moment = app.focus_time
    if app.clip_range is None:
        start = max(0., min((moment or 0.) - 15., duration - 30.))
        app.clip_range = start, min(duration, start + 30.)
    tips.text(f'Enter seconds from the start of the recording (0 to {duration:.3f}).')
    if moment is not None:
        tips.text(f'Selected moment   {recording_time(moment, 3)}')
    values = list(app.clip_range)
    for i, label in enumerate(('Start', 'End')):
        imgui.set_next_item_width(min(imgui.get_font_size() * 8, imgui.get_content_region_avail().x * .4))
        _, values[i] = imgui.input_double(label, values[i], format='%.3f')
        theme.continue_row('Use this moment', button=True)
        imgui.begin_disabled(moment is None)
        if tips.button('Use this moment##' + label.lower()) and moment is not None:
            values[i] = moment
        imgui.end_disabled()
    start, end = values
    # The page shows milliseconds, so its rounded length can lie just past the real end.
    if duration < end <= duration + .001:
        end = duration
    app.clip_range = start, end
    valid = 0 <= start < end <= duration
    if valid:
        tips.text(f'{recording_time(start, 3)} to {recording_time(end, 3)}   /   {end-start:.3f} seconds')
    else:
        tips.colored(theme.WARN, 'Choose a start before the end and keep both times within the recording.')
    imgui.begin_disabled(not valid)
    if tips.button('Save custom clip') and valid:
        app.pick_trim(dict(start_s=start, end_s=end))
    imgui.end_disabled()
    tips.text('Choose a folder for the private ZIP. Replay may need extra time before the start.')


class _NoActivity(Exception):
    """Leave the staging context without publishing an empty directory."""


def pick(app, clip, number, active_only):
    from walkthrough import replay
    from walkthrough.trim import NoTracking, trim
    from .output import staged_output

    result = app.result
    if (app.busy or app.dialog is not None or not result or not result.source or app.anonymize
            or result.anonymized or result.synthetic):
        return
    priority, tool, no_cache = app.replay_priority, app.lhtool, not app.use_saved
    expected = app.data.body['inputs']['recording']['sha256']
    expected_room = app.data.body['inputs'].get('source_room', {}).get('sha256')
    if active_only:
        name = 'active-parts'
        selection = dict(active_only=True)
    else:
        label = number if number is not None else f"{clip['start_s']:.3f}-{clip['end_s']:.3f}"
        name = f'clip-{label}.zip'
        selection = dict(start=clip['start_s'], end=clip['end_s'], clip_number=number)

    def selected(folder):
        def work(progress, cancel):
            again = False

            def clip_progress(said, fraction):
                nonlocal again
                again = again or 'Extending warm-up' in said
                action = ('Preparing active parts' if active_only else
                          'This clip needs a longer start. Trying again' if again else 'Preparing the clip')
                if active_only and said.startswith('Part '):
                    action = 'Active part ' + said.partition(',')[0].removeprefix('Part ')
                if waited := re.search(r' \(\d+ s elapsed\)', said):
                    action += waited[0]
                    progress(action, fraction)
                    return
                # The replay's first steps report small fractions, which the status line reads as preflight checks.
                progress(f'{action} ({priority} speed)', max(fraction, .08))

            target = replay._scratch_location(replay.local_path(folder)) / name
            if os.path.lexists(target):
                return 'error', f'{name} already exists. Choose another folder.'
            messages = []
            try:
                with staged_output(target, cancel) as staged:
                    outputs = trim(result.source, staged, **selection, lhtool=tool, progress=clip_progress,
                                   cancel=cancel, scratch_dir=app.scratch, expected_recording=expected,
                                   expected_room=expected_room, announce=messages.append, no_cache=no_cache, replay_priority=priority)
                    if active_only and not outputs:
                        raise _NoActivity
            except _NoActivity:
                skipped = next((m for m in messages if m.startswith('Skipped ')), 'No active parts found.')
                return 'trimmed', f'{skipped} Nothing was saved.'
            except NoTracking:
                return 'error', 'No tracked positions in this range. Choose a longer clip.'
            if active_only:
                count = len(outputs)
                note = f"Saved {count} private ZIP{'s' if count != 1 else ''} in active-parts."
                for message in messages:
                    if message.startswith('Skipped '):
                        note += f' {message}'
                    elif message.startswith('WARNING:'):
                        note += ' Some problems have no time on the recording.'
                return 'trimmed', note
            return 'trimmed', (f"Saved {name} ({recording_time(clip['start_s'], 2).removesuffix('.00')} to "
                               f"{recording_time(clip['end_s'], 2).removesuffix('.00')}).")

        app._start(work, keep_result=True, area='clip')

    title = 'Choose a folder for active-parts' if active_only else 'Save private recording in a folder'
    app.dialog = portable_file_dialogs.select_folder(title, str(app.reports))
    app.dialog_action = selected
