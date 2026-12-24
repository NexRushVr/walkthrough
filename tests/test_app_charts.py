"""Desktop caches must preserve the original bins, hover data and chart colors."""

from unittest.mock import Mock

import pytest

pytest.importorskip('imgui_bundle')

from walkthrough import timeline
from walkthrough.app import panels, textures


@pytest.mark.parametrize('switch', ['device', 'recording'])
def test_wireless_zoom_stays_with_the_open_series(tmp_path, monkeypatch, switch):
    from types import SimpleNamespace

    import numpy as np
    from imgui_bundle import implot
    from test_app_safety import frames
    from walkthrough import report
    from walkthrough.app.main import App

    app = App(tmp_path, tmp_path)
    devices = {name: dict(direction={}) for name in ('Tracker 1', 'Tracker 2')}
    wireless = dict(devices=devices, time_bin_s=1, schema_version=report.SCHEMA_VERSION)
    small = np.arange(5.), np.array([0., 0., 2., 0., 0.])
    large = np.arange(50.), np.array([0.] * 48 + [40., 0.])

    def load(first):
        data = panels.PanelData({}, wireless, {}, {}, {'Tracker 1': first, 'Tracker 2': large}, [], {}, {})
        data.default_wireless = 0
        app.load(SimpleNamespace(synthetic=True, room_note=None, recording_note=None), data)
        app.navigate('Wireless loss')

    limits = []
    plot = implot.plot_line

    def measure(*args):
        plot(*args)
        bounds = implot.get_plot_limits()
        limits.append((bounds.x.min, bounds.x.max, bounds.y.min, bounds.y.max))

    monkeypatch.setattr(panels, 'draw', panels.radio)
    monkeypatch.setattr(implot, 'plot_line', measure)
    load(small)
    with frames(app) as render:
        render()
        setup = implot.setup_axes_limits
        with monkeypatch.context() as zoom:
            zoom.setattr(implot, 'setup_axes_limits', lambda *args: setup(1, 3, 0, 1, implot.Cond_.always))
            render()
        render()
        assert not app.draw_failures and limits[-1] == (1, 3, 0, 1)
        if switch == 'device':
            app.radio_device = 1
        else:
            load(large)
        render()
        assert not app.draw_failures
        left, right, low, high = limits[-1]
        assert left <= 0 and right >= 49 and low <= 0 and high >= 40


def test_activity_pixels_and_clip_inputs(monkeypatch):
    colors = [(66, 78, 91), (87, 191, 132), (110, 168, 255), (255, 145, 60), (160, 160, 160)]
    devices = {key: dict(bins=[dict(activity=c) for c in levels])
               for key, levels in [('A', timeline.CLASSES), ('B', reversed(timeline.CLASSES))]}
    activity = dict(devices=devices, duration_s=4.25, clips=[], highlights=[], quiet_pct=0)
    data = panels.PanelData({}, {}, {}, {}, {}, [], activity, {})
    image = data.activity_image
    assert image is data.activity_image
    assert (image.width, image.height) == (5, 2)
    assert image.pixels == b''.join(bytes((*rgb, 255)) for rgb in colors + colors[::-1])
    suggest = Mock(wraps=timeline.suggestions)
    monkeypatch.setattr(timeline, 'suggestions', suggest)
    first = data.clips((2, 3))
    assert first is data.clips((2, 3))
    assert suggest.call_count == 2
    data.clips((2, 4))
    assert suggest.call_count == 4
    other = panels.PanelData({}, {}, {}, {}, {}, [], activity, {})
    other.clips((2, 4))
    assert suggest.call_count == 6


def test_one_upload_per_image_released_on_replacement_or_close():
    gl = Mock()
    gl.glGetIntegerv.return_value = 2048
    gl.glGenTextures.side_effect = [11, 12]
    cache = textures.Textures(gl)
    image = textures.Image(1, 1, bytes(4))
    assert cache.get(image) == cache.get(image) == 11
    gl.glTexImage2D.assert_called_once()
    cache.collect()
    gl.glDeleteTextures.assert_not_called()
    image = textures.Image(2, 1, bytes(8))
    assert cache.get(image) == 12
    cache.collect()
    gl.glDeleteTextures.assert_called_once_with([11])
    cache.collect(closing=True)
    gl.glDeleteTextures.assert_called_with([12])


def test_upload_failure_is_recoverable(monkeypatch):
    gl = Mock()
    gl.glGetIntegerv.return_value = 2048
    gl.glGenTextures.return_value = 11
    gl.glTexImage2D.side_effect = RuntimeError()
    monkeypatch.setattr(textures.safety, 'record', Mock())
    cache = textures.Textures(gl)
    image = textures.Image(1, 1, bytes(4))
    assert cache.get(image) is cache.get(image) is None
    gl.glTexImage2D.assert_called_once()
    gl.glDeleteTextures.assert_called_once_with([11])


def test_heatmap_rgba_matches_implot_palette_and_hover():
    from imgui_bundle import imgui, implot
    from walkthrough.app import radio

    chart = radio.RadioChart.build(dict(
        frequencies=[100, 200], columns=['00:00', '01:00', '02:00'], days=1,
        loss=[[None, None, 0], [5, 10, 40]], measured=[[0, 0, 15], [1, 20, 20]], off=[[0, 2, 0], [1, 0, 0]]))
    context = imgui.create_context()
    plot = implot.create_context()
    try:
        palette = implot.add_colormap('reference', radio._PALETTE)
        expected = bytearray()
        for index in (0, 1, radio._shade(0), radio._shade(5, True), radio._shade(10), radio._shade(40)):
            color = implot.sample_colormap(index / (len(radio._PALETTE) - 1), palette)
            expected.extend(round(v * 255) for v in color)
        assert chart.image is chart.image
        assert (chart.image.width, chart.image.height) == (3, 2)
        assert chart.image.pixels == expected
        assert chart.tooltip(1, 0) == '200 MHz, 00:00: 5.0% failed radio exchanges, 1 reading, 1 off'
    finally:
        implot.destroy_context(plot)
        imgui.destroy_context(context)


def test_anonymous_timeline_labels_each_day_once_and_keeps_both_hover_periods():
    from walkthrough.app import radio

    columns = [f'Day {day} {period}' for day in range(3, 10) for period in ('day', 'evening')]
    chart = radio.RadioChart.build(dict(
        frequencies=[2404], columns=columns, periods=True,
        loss=[[2] * 14], measured=[[1] * 14], off=[[0] * 14]))
    assert chart.ticks == (2, [f'Day {day}' for day in range(3, 10)])
    assert chart.image.width == 14
    assert 'Day 3 day' in chart.tooltip(0, 0)
    assert 'Day 3 evening' in chart.tooltip(0, 1)


@pytest.mark.parametrize('minutes', [None, 1, 5, 10, 30, 60])
def test_timeline_maps_match_two_pass_reference(monkeypatch, minutes):
    from datetime import datetime, timedelta
    from walkthrough import radio_history, radio_page

    start = datetime(2025, 1, 1, 0, 4, 15)
    events = [dict(type='channels', time=start + timedelta(minutes=n), dongle='A',
                   loss={'2404': value, '2409': None})
              for n, value in [(0, 1), (101, 10), (245, None), (245, 5), (245, 9), (780, 7)]]
    grid = radio_history.channel_grids(events, minutes)['A']
    step = timedelta(minutes=grid.bin_minutes)
    columns = [when.isoformat(' ', timespec='minutes') for when in grid.starts]
    expected = radio_page._map('One', columns, events, lambda when: (when - grid.starts[0]) // step,
                               bin_minutes=grid.bin_minutes)
    assert expected['loss'] == grid.loss
    monkeypatch.setattr(radio_history, '_grid_cells', Mock(side_effect=AssertionError('duplicate aggregation')))
    assert radio_page.timeline_maps(events, {'A': 'One'}, minutes) == ([expected], set())


def test_loaded_snapshot_reuses_role_map_and_releases_room_geometry(tmp_path, monkeypatch):
    import json
    from walkthrough import report
    from walkthrough.anonymize import ROOM_DATA
    from walkthrough.app.demo import make_result

    result = make_result(tmp_path)
    original = report.load_optional
    reads = []

    def read(folder, stem):
        value = original(folder, stem)
        if stem == 'role_map':
            reads.append(value)
        return value

    monkeypatch.setattr(report, 'load_optional', read)
    data = panels.PanelData.load(result)
    assert len(reads) == 1 and data.roles is reads[0]
    room = json.loads(ROOM_DATA.search((result.out / 'room3d.html').read_text(encoding='utf-8'))[2])
    assert data.room['path_count'] == len(room['paths'])
    assert data.room['reflections']['hit_count'] == len(room['reflections']['hits'])
    assert data.room['reflections']['surface_count'] == len(room['reflections']['surfaces'])
    assert not {'paths', 'coverage', 'radio'} & data.room.keys()
    assert data.map_rows is data.map_rows and data.map_checks is data.map_checks
    assert data.wireless_rows is data.wireless_rows and data.loss_maxima is data.loss_maxima
    fresh = panels.PanelData.load(result)
    assert fresh.map_rows == data.map_rows and fresh.map_rows is not data.map_rows


def test_activity_draws_only_visible_rows_and_crops_partial_second(monkeypatch):
    from types import SimpleNamespace

    imgui = Mock()
    imgui.get_cursor_screen_pos.return_value = SimpleNamespace(x=0, y=0)
    imgui.get_content_region_avail.return_value.x = 150
    imgui.get_font_size.return_value = 10
    imgui.is_item_visible.side_effect = [False, True]
    imgui.is_item_hovered.return_value = True
    imgui.get_mouse_pos.return_value.x = 130
    monkeypatch.setattr(panels, 'imgui', imgui)
    devices = {key: dict(kind='sample', bins=[dict(activity='still'), dict(activity='light')])
               for key in ('A', 'B')}
    activity = dict(devices=devices, duration_s=1.5, clips=[], highlights=[], quiet=[], quiet_pct=0)
    data = panels.PanelData({}, {}, {}, {}, {}, [], activity, {})
    app = SimpleNamespace(data=data, textures=Mock(), all_devices=True)
    monkeypatch.setattr(panels.tips, 'text', imgui.text_wrapped)
    app.textures.get.return_value = 11
    panels._movement(app, 0, activity['duration_s'])
    imgui.get_window_draw_list.return_value.add_image.assert_called_once_with(
        11, imgui.get_cursor_screen_pos.return_value, (150, 8), (0, .75), (.75, .75))
    imgui.set_tooltip.assert_called_once_with('0:01, light')
