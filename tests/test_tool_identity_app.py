"""Overview's details name the replay tool of the open report, once and quietly."""

import pytest

pytest.importorskip('imgui_bundle')

from test_app_safety import frames
from test_try_version_app import SIZES, app, demo, texts  # noqa: F401 (fixtures)
from walkthrough import tool_identity as ti


@pytest.mark.parametrize('size, scale', SIZES)
@pytest.mark.parametrize('anonymize', [False, True])
def test_the_line_is_in_overviews_details(app, texts, size, scale, anonymize):  # noqa: F811
    app.anonymize = anonymize
    app.data.body.update(replay_tool=dict(version='1.0.5', file='a4f727b1'), live_openhouse='1.0.4')
    if anonymize:
        ti.share(app.data.body)
    said = f'Replay tool of this report: version 1.0.5{"" if anonymize else ", file a4f727b1"}. Running live: openhouse 1.0.4.'
    assert ti.line(app.data.body) == said
    app.navigate('Overview')
    with frames(app, size, scale) as render:
        render()
        texts.clear()
        render()
        assert texts.count(said) == 1 and not app.draw_failures
        # A report from before has no line, and the other views never say it.
        del app.data.body['replay_tool']
        texts.clear()
        render()
        assert not any('Replay tool of this report' in text for text in texts)


@pytest.mark.parametrize('size, scale', SIZES[:1])
def test_only_under_more_detail(app, texts, size, scale):  # noqa: F811
    app.data.body.update(replay_tool=dict(version='1.0.5', file='a4f727b1'), live_openhouse=None)
    app.navigate('Overview')
    with frames(app, size, scale, details=False) as render:
        render()
        texts.clear()
        render()
        assert not any('Replay tool of this report' in text for text in texts)


@pytest.mark.parametrize('size, scale', SIZES[:1])
def test_missing_size_corrections_are_one_quiet_line_in_the_details(app, texts, size, scale):  # noqa: F811
    from walkthrough import model_scale

    def said(view, details):
        app.navigate(view)
        app.expanded.clear()
        with frames(app, size, scale, details=details) as render:
            render()
            texts.clear()
            render()
            assert not app.draw_failures
        return texts.count(model_scale.MISSING)

    app.data.replay['model_scale'] = dict(available=False, used={})
    assert said('Home', False) == said('Overview', False) == 0 and said('Overview', True) == 1
    app.data.replay['model_scale'] = dict(available=True, used={'HTC Tracker 1/2': 1.0034})
    assert said('Overview', True) == 0
