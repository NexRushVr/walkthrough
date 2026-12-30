"""Use Timeline's real buttons, replacing the native pickers and clipboard."""
from dataclasses import replace

import pytest

pytest.importorskip('imgui_bundle')
from imgui_bundle import imgui, portable_file_dialogs

from test_app_safety import frames, press
from test_first_use import app, demo, widgets
from walkthrough import takes
from walkthrough.app import panels


def test_choose_copy_save_cancel_and_hide(app, demo, tmp_path, monkeypatch, widgets):
    data = panels.PanelData.load(demo)
    data.body = dict(data.body, recording='recording-20260101-120000', anonymized=False)
    app.load(replace(demo, synthetic=False, anonymized=False, source=tmp_path / 'one.zip'), data)
    app.navigate('Timeline')
    movie = tmp_path / '2026-01-01 12-01-40.mp4'
    movie.touch()
    out = tmp_path / 'chosen'
    out.mkdir()
    monkeypatch.setattr(takes.video, 'tools', lambda _: ('ffmpeg', 'ffprobe'))
    monkeypatch.setattr(takes, 'probe', lambda *a: 130.)
    copied = []
    monkeypatch.setattr(imgui, 'set_clipboard_text', copied.append)
    choices = iter((str(tmp_path), '', str(out)))

    class Dialog:
        def __init__(self, *args):
            pass

        def ready(self, timeout):
            return True

        def result(self):
            return next(choices)

    monkeypatch.setattr(portable_file_dialogs, 'select_folder', Dialog)
    with frames(app, (820, 500)) as render:
        press(render, 'Take list')
        press(render, 'Choose OBS folder')
        render()
        if app.worker:
            app.worker.join(10)
        render()
        assert not app.busy and not app.error and not app.draw_failures
        assert movie.name in ' '.join(widgets) and data.body['recording'] in ' '.join(widgets)
        press(render, 'Copy times')
        assert '0:19.3' in copied[0]
        press(render, 'Save as subtitles')
        render()
        assert not list(out.iterdir())
        press(render, 'Save as subtitles')
        render()
        assert '00:00:19,300' in (out / movie.with_suffix('.srt').name).read_text(encoding='utf-8')
        assert not list(tmp_path.glob('*.srt'))
        app.anonymize = True
        widgets.clear()
        render()
        assert 'Take list' not in widgets and movie.name not in ' '.join(widgets)
        assert not app.draw_failures


@pytest.mark.parametrize('missing', [False, True], ids=['edited', 'missing'])
def test_copy_times_rechecks_video(app, demo, tmp_path, monkeypatch, widgets, missing):
    from test_takes import recording, scan
    from walkthrough.app.takes import Page

    app.load(replace(demo, synthetic=False, anonymized=False, source=tmp_path / 'one.zip'))
    app.navigate('Timeline')
    take = scan(tmp_path, monkeypatch, recording())
    if missing:
        take = replace(take, path=tmp_path / 'missing.mp4')
    else:
        take.path.write_bytes(b'new edit')
    app.data.take_list = Page(True, takes.ListResult([take]))
    copied = []
    monkeypatch.setattr(imgui, 'set_clipboard_text', copied.append)
    with frames(app, (820, 500)) as render:
        render()
        press(render, 'Copy times')
    assert not copied
    assert 'Could not copy times. Check the video and scan the folder again.' in widgets
    assert 'Video times copied.' not in widgets
    assert not app.draw_failures


def test_recordings_and_ranges_stay_together(app, demo, tmp_path, widgets):
    from test_takes import recording
    from walkthrough.app.takes import Page

    app.load(replace(demo, synthetic=False, anonymized=False, source=tmp_path / 'one.zip'))
    app.navigate('Timeline')
    first = recording(duration=35)
    last = recording(when='20260101-120050', duration=55)
    video = takes.Take(tmp_path / 'dance.mp4', (), 80, [takes.Part(first, 10), takes.Part(last, -40)])
    app.data.take_list = Page(True, takes.ListResult([video]))
    with frames(app, (820, 500)) as render:
        render()
        assert not app.draw_failures
        for rec, times in ((first, '0:00 to 0:25'), (last, '0:40 to 1:20')):
            assert any(rec.name in text and times in text for text in widgets)
        app.show_moment(None, 85.)
        widgets.clear()
        render()
        assert 'Back to Timeline' not in widgets
