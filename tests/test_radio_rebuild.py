"""A change to the chart controls should only reload readings if the input changed."""

from dataclasses import replace
from types import SimpleNamespace

import pytest

from radio_fixture import TELEMETRY

pytest.importorskip('imgui_bundle')

from test_radio_app import app, busy_rows, openhouse_log, wait


@pytest.mark.parametrize('failure', ['cancel', 'error', 'invalid', 'launch'])
def test_interrupted_edit_restores_all_radio_controls(app, tmp_path, monkeypatch, failure):
    from walkthrough import radio_page, replay
    from walkthrough.app import radio

    openhouse_log(tmp_path, busy_rows())
    app.start_radio_update()
    wait(app)
    state = app.radio
    previous = state.view
    assert previous.settings['day']
    state.days, state.bins = 2, 1
    state.morning, state.evening = (21 if failure == 'invalid' else 7), 19
    state.receivers = set(previous.names)
    state.exclude.add(2404)
    state.settings = tmp_path / 'selected.json'

    def interrupt(*args):
        if failure == 'cancel':
            raise replay.RunCancelled()
        raise OSError()

    monkeypatch.setattr(radio_page, '_cells', interrupt)
    if failure == 'launch':
        monkeypatch.setattr('threading.Thread.start', interrupt)
    radio.rebuild(app)
    wait(app)
    assert (app.status == 'Cancelled') if failure == 'cancel' else app.error
    assert state.view is previous
    assert state.options() == previous.options
    copied = []
    radio.copy_settings(app, 'day', copied.append)
    assert copied == [previous.settings['day']]


@pytest.mark.parametrize('action', ['copy', 'open'])
def test_unapplied_radio_options_block_output(app, tmp_path, monkeypatch, action):
    from walkthrough.app import radio

    openhouse_log(tmp_path, busy_rows())
    app.start_radio_update()
    wait(app)
    assert app.radio.view.settings['day']
    app.radio.exclude.add(2404)
    output = []
    monkeypatch.setattr(app, '_start', lambda *args, **kwargs: output.append('report'))
    if action == 'copy':
        radio.copy_settings(app, 'day', output.append)
    else:
        radio.open_report(app)
    assert not output


def test_rebin_reuses_only_the_current_history_and_period(tmp_path, monkeypatch):
    from walkthrough import radio_history as history
    from walkthrough.app import radio

    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path))
    monkeypatch.setattr(history, 'default_settings', lambda: None)
    log = tmp_path / 'sample.txt'
    log.write_text(TELEMETRY)
    history.update_history(sources=[log])
    app = SimpleNamespace(anonymize=False, radio=radio.RadioState())
    reads = []
    load = history.load_history

    def count(*args, **kwargs):
        reads.append(1)
        return load(*args, **kwargs)

    monkeypatch.setattr(history, 'load_history', count)

    def build(options):
        task = radio._view_task(app, options, None, False)
        event, app.radio.view = task(lambda *_: None, lambda: False)
        assert event == 'radio'
        return app.radio.view.events

    options = radio.Options(bin_minutes=1)
    first = build(options)
    assert first and len(reads) == 1
    assert build(replace(options, bin_minutes=5)) is first
    assert len(reads) == 1
    period = replace(options, days=1)
    assert build(period) is not first and len(reads) == 2
    log.write_text(TELEMETRY.replace('2026-01-06', '2026-01-09'))
    history.update_history(sources=[log])
    reads.clear()
    newer = build(period)
    assert len(reads) == 1 and app.radio.view.limited
    assert build(replace(period, bin_minutes=5)) is newer and app.radio.view.limited
    assert len(reads) == 1
    source = replace(period, settings=tmp_path / 'settings.json')
    assert build(source) is not newer and len(reads) == 2
    # An explicit update must still collect and read, even when the log has not changed.
    monkeypatch.setattr(history, '_default_log_paths', lambda: [])
    task = radio._view_task(app, source, [log], True)
    event, app.radio.view = task(lambda *_: None, lambda: False)
    assert event == 'radio' and len(reads) > 2
    reads.clear()
    monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'other'))
    assert not build(source)
    assert len(reads) == 1 and not app.radio.view.limited
