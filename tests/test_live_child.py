"""The overlay child's own entry point: the same behaviour as `walkthrough live`, without the report commands."""
import json
import os
import socket
import subprocess
import sys
import threading
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from walkthrough import cli
from walkthrough.app.live import Overlay
from walkthrough.live import __main__ as entry, server
from walkthrough.live.page import Page
from walkthrough.live.settings import Settings

ROOT = Path(__file__).resolve().parents[1]


def python(code, *args):
    result = subprocess.run([sys.executable, "-B", "-c", code, *args], cwd=ROOT, capture_output=True, text=True,
                            timeout=120, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert result.returncode == 0, result.stderr
    return result.stdout


def test_app_starts_the_light_entry_with_the_same_arguments(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    started = []

    def launch(command, **kwargs):
        started.append((command, kwargs))
        return MagicMock(args=command)

    monkeypatch.setattr(subprocess, "Popen", launch)
    for demo in (False, True):
        app = Overlay()
        app.options = Settings("vertical", 90, 30, False, "smooth", False)
        app.start(demo=demo)
        command, kwargs = started[-1]
        assert command == [sys.executable, "-m", "walkthrough.live", "--app-child",
                           *app.options.arguments(child=True), *(["--demo"] if demo else [])]
        assert kwargs["env"]["WALKTHROUGH_LIVE_DETECT"] == "0"
        assert kwargs["creationflags"] == getattr(subprocess, "CREATE_NO_WINDOW", 0)
        app.stop()


def test_entry_loads_no_report_command_and_no_numpy():
    loaded = json.loads(python(
        "import json, sys\n"
        "import walkthrough.live.__main__\n"
        "print(json.dumps(sorted(name for name in sys.modules if name.split('.')[0] in ('walkthrough', 'numpy'))))"))
    assert "walkthrough.live.server" in loaded and "walkthrough.live.__main__" in loaded
    heavy = [name for name in loaded if name.startswith("numpy") or name in (
        "walkthrough.cli", "walkthrough.report", "walkthrough.analysis", "walkthrough.live.demo")]
    assert not heavy


def test_demo_child_starts_while_the_owner_holds_the_pipe(tmp_path, monkeypatch):
    """On Windows numpy cannot load while another thread waits on the input pipe: the demo must load first."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    child = subprocess.Popen([sys.executable, "-B", "-m", "walkthrough.live", "--app-child", "--demo"], cwd=ROOT,
                             stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    late = threading.Timer(60, child.kill)
    late.start()
    try:
        assert [json.loads(child.stdout.readline() or "{}").get("state") for _ in range(2)] == ["Starting", "Demo"]
    finally:
        late.cancel()
        child.kill()
        child.communicate()


def test_demo_is_loaded_before_the_priority_drops(monkeypatch):
    """The rest of a busy PC would hold back a below-normal child while it loads numpy, with one maths thread."""
    monkeypatch.delenv("OPENBLAS_NUM_THREADS", raising=False)
    code = ("import os, sys\n"
            "from walkthrough.live import __main__ as entry, server\n"
            "entry.lower_priority = lambda: print('walkthrough.live.demo' in sys.modules, 'numpy' in sys.modules,\n"
            "                                     os.environ.get('OPENBLAS_NUM_THREADS'))\n"
            "server.run = lambda args: 0\n"
            "entry.main(sys.argv[1:])")
    assert python(code, "--app-child", "--demo") == "True True 1\n"
    assert python(code, "--app-child") == "False False None\n"


@pytest.mark.parametrize("argv", [
    ["--app-child"], ["--app-child", "--demo"], ["--demo", "--layout", "vertical", "--rotate", "90"],
    ["--app-child", *Settings("vertical", 270, 359, False, "fast").arguments(child=True)],
    ["--turn", "45", "--knees", "smooth", "--show-all-stations", "--no-detect"], ["calibrate"], [],
])
def test_entry_parses_and_runs_like_the_command_line(argv, monkeypatch):
    seen = []
    monkeypatch.setattr(server, "run", lambda args: seen.append(("run", vars(args))) or 7)
    monkeypatch.setattr(cli, "lower_priority", lambda: seen.append("priority"))
    monkeypatch.setattr(entry, "lower_priority", lambda: seen.append("priority"))
    assert cli.main(["live", *argv]) == entry.main(argv) == 7
    assert seen[:2] == seen[2:] and seen[0] == "priority" and seen[1][1]["command"] == "live"


@pytest.mark.parametrize("argv", [["--turn", "LHR-ABCDEF01"], ["--rotate", "45"], ["private/config.json"],
                                  ["calibrate", "again"], ["--private=LHB-ABCDEF01"]])
def test_entry_refuses_bad_arguments_with_the_same_words(argv, capsys):
    texts = []
    for run in (lambda: cli.main(["live", *argv]), lambda: entry.main(argv)):
        with pytest.raises(SystemExit) as error:
            run()
        assert error.value.code == 2
        output = capsys.readouterr()
        assert argv[-1] not in output.err + output.out and output.err.startswith("usage: walkthrough")
        texts.append(output.err.splitlines()[-1])
    assert texts[0] == texts[1] and "--turn 0 to 359" in texts[0]


@pytest.mark.parametrize("child", [True, False])
def test_entry_reports_a_failure_like_the_command_line(child, tmp_path, monkeypatch, capsys):
    from walkthrough.app import safety

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    secret = "private/config.json LHR-ABCDEF01"

    def fail(args):
        raise OSError(secret)

    monkeypatch.setattr(server, "run", fail)
    monkeypatch.setattr(entry, "lower_priority", lambda: None)
    assert entry.main(["--app-child", "--demo"] if child else ["--demo"]) == 1
    error = capsys.readouterr().err
    assert secret not in error
    if child:
        log = (safety.folder() / "details.log").read_text(encoding="utf-8")
        assert "overlay child" in log and not error
    else:
        assert error == "Walkthrough could not run the live overlay. Check the port and local settings.\n"

    def interrupt(args):
        raise KeyboardInterrupt()

    monkeypatch.setattr(server, "run", interrupt)
    assert entry.main(["--demo"]) == 130 and capsys.readouterr().err == "walkthrough: Cancelled.\n"


@pytest.mark.skipif(os.name != "nt", reason="Process priority classes are a Windows feature")
def test_entry_lowers_its_priority_like_the_command_line():
    code = ("import ctypes, sys\n"
            "from ctypes import wintypes\n"
            "from walkthrough.{0} import lower_priority\n"
            "lower_priority()\n"
            "kernel = ctypes.WinDLL('kernel32')\n"
            "kernel.GetCurrentProcess.restype = wintypes.HANDLE\n"
            "kernel.GetPriorityClass.argtypes = (wintypes.HANDLE,)\n"
            "print(kernel.GetPriorityClass(kernel.GetCurrentProcess()))")
    assert python(code.format("live.__main__")) == python(code.format("report")) == "16384\n"


def test_page_starts_without_asking_for_a_host_name(monkeypatch):
    def lookup(*args):
        raise AssertionError("The page asked the system for a host name")

    for name in ("getfqdn", "gethostbyaddr", "gethostbyname", "gethostbyname_ex"):
        monkeypatch.setattr(socket, name, lookup)
    with Page(0) as page:
        assert page.server_address[0] == page.server_name == "127.0.0.1"
        assert page.server_port == page.server_address[1] > 0
