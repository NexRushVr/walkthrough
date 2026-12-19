"""Frame pacing and worker handoff without a display or a real clock."""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from walkthrough.app import redraw


def controller():
    return SimpleNamespace(busy=False, dialog=None, overlay=SimpleNamespace(stopper=None, copied_until=0),
                           _radio=None, tab='Overview', wake=redraw.Wake(), poll=Mock())


def test_interaction_and_active_work_return_to_idle():
    app = controller()
    policy = redraw.Redraw()
    delay = lambda: policy.delay(policy.last, app, False, False)
    assert delay() == 0
    policy.last, policy.dirty = 1, False
    assert .2 <= delay() <= .5
    policy.input(1)
    assert delay() == 0
    policy.dirty = False
    assert 0 < delay() < .02
    policy.last = 2
    assert delay() == .25
    for field, value in [('busy', True), ('dialog', object()), ('_radio', SimpleNamespace(loading=True))]:
        setattr(app, field, value)
        assert 0 < delay() < .02
        assert policy.delay(2, app, True, True) == .25
        setattr(app, field, None)
    assert policy.delay(2, app, True, False) < .02
    app.tab = 'Live overlay'
    app.overlay.copied_until = 2.125
    assert delay() == .125
    policy.last = 2.125
    assert delay() == .25


def test_worker_wakes_after_enqueue_and_detaches():
    wake = redraw.Wake()
    events = redraw.EventQueue(wake)
    post = Mock(side_effect=lambda: events.qsize())
    wake.attach(post)
    events.put('progress')
    events.put('done')
    post.assert_called_once_with()
    assert wake.take() and not wake.take()
    assert (events.get_nowait(), events.get_nowait()) == ('progress', 'done')
    wake.attach(None)
    events.put('late')
    post.assert_called_once_with()
    assert wake.take()


def test_minimized_drains_events_without_drawing_and_close_skips_poll():
    app = controller()
    glfw, frame = Mock(), Mock()
    glfw.get_window_attrib.return_value = True
    glfw.window_should_close.side_effect = [False, False, False, True]
    events = redraw.EventQueue(app.wake)
    glfw.wait_events_timeout.side_effect = lambda _: events.put('done')
    received = []
    app.poll.side_effect = lambda: received.append(events.get_nowait())
    redraw.run(glfw, object(), app, frame, lambda: False)
    assert received == ['done']
    assert glfw.post_empty_event.call_count == 2
    frame.assert_not_called()


def test_idle_wakes_for_worker_and_preserves_input_callbacks(monkeypatch):
    app = controller()
    glfw, frame = Mock(), Mock()
    glfw.get_window_attrib.return_value = False
    glfw.window_should_close.side_effect = [False, False] * 4 + [True]
    monkeypatch.setattr(redraw, 'monotonic', lambda: 10)
    calls = iter([lambda: None, app.wake, lambda: glfw.set_key_callback.call_args.args[1]('key')])
    glfw.wait_events_timeout.side_effect = lambda _: next(calls)()
    redraw.run(glfw, object(), app, frame, lambda: False)
    assert app.poll.call_count == 4
    assert frame.call_count == 3
    glfw.set_key_callback.return_value.assert_called_once_with('key')


def test_drop_callback_is_left_to_the_app():
    # pyGLFW hands back its (window, count, c_paths) adapter as the previous drop callback;
    # chaining it with (window, paths) raised TypeError and closed the window loop.
    glfw = Mock()
    redraw.Redraw().listen(glfw, object())
    glfw.set_drop_callback.assert_not_called()
    glfw.set_key_callback.assert_called_once()


def test_app_drop_handler_wakes_the_loop():
    source = (Path(redraw.__file__).parent / 'main.py').read_text(encoding='utf-8')
    handler = source.split('def drop(_window, paths):', 1)[1].split('glfw.set_drop_callback', 1)[0]
    assert 'app.wake()' in handler
