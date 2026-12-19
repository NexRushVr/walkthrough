"""Child programs whose output Walkthrough captures start without a console window.

Every program here is a stand-in: subprocess calls are replaced before anything could launch.
"""

import ast
import importlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

PACKAGE = Path(__file__).resolve().parents[1] / 'walkthrough'
TESTS = Path(__file__).resolve().parent
# CREATE_NO_WINDOW exists only on Windows. Elsewhere the flag is 0 and there is no console to hide.
windows_only = pytest.mark.skipif(os.name != 'nt', reason='CREATE_NO_WINDOW is Windows only')


def _module(monkeypatch, name):
    monkeypatch.syspath_prepend(str(PACKAGE.parent))
    try:
        return importlib.import_module(f'walkthrough.{name}')
    except ImportError as error:
        pytest.skip(f'optional dependency missing: {error}')


class Launched(Exception):
    pass


def recorder(seen, result=None):
    def launch(command, **kwargs):
        seen.append(kwargs)
        if result is None:
            raise Launched()
        return result
    return launch


def hidden(kwargs, replay):
    return replay.NO_WINDOW and kwargs.get('creationflags', 0) & replay.NO_WINDOW == replay.NO_WINDOW


@windows_only
def test_capabilities_hides_the_console(monkeypatch, tmp_path):
    replay = _module(monkeypatch, 'replay')
    tool = tmp_path / 'lhtool.exe'
    tool.touch()
    seen = []
    reply = SimpleNamespace(returncode=0, stdout=json.dumps({'capabilities': ['replay']}), stderr='')
    monkeypatch.setattr(replay.subprocess, 'run', recorder(seen, reply))
    assert replay.capabilities(tool, scratch=tmp_path / 'scratch') == {'replay'}
    assert hidden(seen[0], replay) and seen[0]['creationflags'] & replay.BELOW_NORMAL
    assert seen[0]['capture_output']


@windows_only
def test_video_helpers_hide_the_console(monkeypatch, tmp_path):
    replay = _module(monkeypatch, 'replay')
    video = _module(monkeypatch, 'video')
    video_encode = _module(monkeypatch, 'video_encode')
    video_overlay = _module(monkeypatch, 'video_overlay')
    seen = []
    monkeypatch.setattr(video.subprocess, 'run', recorder(seen))
    take = tmp_path / 'take.mp4'
    for call in (lambda: video.probe('ffprobe', take, out=tmp_path),
                 lambda: video_encode.has_nvenc('ffmpeg'),
                 lambda: video_encode.encode(['ffmpeg', 'out.mp4'], tmp_path),
                 lambda: video_overlay.upright_frame(SimpleNamespace(video='a.mp4', rotate='cw'), 'ffmpeg', 0, 0)):
        with pytest.raises(Launched):
            call()
    assert len(seen) == 4 and all(hidden(kwargs, replay) for kwargs in seen)


@windows_only
def test_ffmpeg_pipe_hides_the_console(monkeypatch, tmp_path):
    replay = _module(monkeypatch, 'replay')
    video_sync = _module(monkeypatch, 'video_sync')
    seen = []
    monkeypatch.setattr(video_sync.subprocess, 'Popen', recorder(seen))
    with pytest.raises(Launched):
        with video_sync.ffmpeg_pipe(['ffmpeg'], tmp_path, 'motion', stdout=video_sync.subprocess.PIPE):
            pass
    assert hidden(seen[0], replay) and video_sync.NO_WINDOW == replay.NO_WINDOW


def _calls():
    """Every subprocess.run and subprocess.Popen call in the package, with its enclosing function."""
    for path in sorted(PACKAGE.rglob('*.py')):
        tree = ast.parse(path.read_text(encoding='utf-8'))
        for function in ast.walk(tree):
            if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(function):
                if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr in ('run', 'Popen') and isinstance(node.func.value, ast.Name)
                        and node.func.value.id == 'subprocess'):
                    yield path.relative_to(PACKAGE).as_posix(), function.name, node


def test_every_captured_child_is_hidden():
    found = list(_calls())
    assert len(found) >= 9
    for name, function, call in found:
        flags = {keyword.arg: ast.unparse(keyword.value) for keyword in call.keywords}
        assert 'NO_WINDOW' in flags.get('creationflags', '') or (
            name == 'video_sync.py' and function == 'ffmpeg_pipe'), (name, function)


def test_every_child_a_test_starts_is_hidden_too():
    # The tests' own helpers and stand-ins follow the same rule as the package.
    import ast

    for path in sorted(TESTS.glob('*.py')):
        for node in ast.walk(ast.parse(path.read_text(encoding='utf-8'))):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr in ('run', 'Popen', 'call', 'check_call', 'check_output')
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == 'subprocess'):
                flags = {keyword.arg: ast.unparse(keyword.value) for keyword in node.keywords}
                assert 'NO_WINDOW' in flags.get('creationflags', ''), (path.name, node.lineno)
