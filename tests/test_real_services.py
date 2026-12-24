"""No test may reach the openhouse driver or a running overlay on the machine that runs the tests.

The guard itself is the autouse fixture real_services in conftest.py. Nothing here dials a real port: each
check first makes sure the guard is in place, and swaps the real socket call for a recorder.
"""
import os
from pathlib import Path
import re
import socket

import pytest

HOST = "127.0.0.1"


def guarded(name):
    call = getattr(socket.socket, name)
    assert hasattr(call, "inner"), "The real-port guard of tests/conftest.py is not active."
    return call


def test_children_inherit_safe_ports_and_no_real_roaming_folder(real_services):
    from walkthrough.live import settings

    telemetry = int(os.environ["LH_TELEMETRY_PORT"])
    assert 0 < telemetry < 65536 and telemetry not in real_services.ports
    assert settings.port() not in real_services.ports and settings.port() != telemetry
    assert Path(os.environ["APPDATA"]).is_relative_to(real_services.scratch)


@pytest.mark.parametrize("call", ["connect", "connect_ex", "bind"])
def test_a_real_port_is_refused_before_it_leaves_this_process(real_services, monkeypatch, call):
    reached = []
    monkeypatch.setattr(guarded(call), "inner", lambda sock, address, *args: reached.append(address))
    for port in real_services.ports:
        with socket.socket() as sock, pytest.raises(AssertionError, match=str(port)):
            getattr(sock, call)((HOST, port))
    assert not reached and len(real_services.seen) == len(real_services.ports)
    # The same call to a port of the test's own choosing goes through.
    with socket.socket() as sock:
        getattr(sock, call)((HOST, 1))
    assert reached == [(HOST, 1)]
    real_services.seen.clear()


def test_a_swallowed_refusal_still_fails_the_test(real_services, monkeypatch):
    monkeypatch.setattr(guarded("connect"), "inner", lambda sock, address, *args: pytest.fail("dialled"))
    port = real_services.ports[0]
    try:
        socket.create_connection((HOST, port), timeout=1)
    except Exception:  # what product code does around its sockets
        pass
    assert real_services.seen == [f"connect to port {port}"]
    with pytest.raises(pytest.fail.Exception, match="real local port"):
        real_services.check()
    assert not real_services.seen


def test_no_test_names_a_real_port(real_services):
    """A test picks its own free port. The two real ones appear only in conftest.py."""
    numbers = re.compile(r"(?<!\d)(?:%s)(?!\d)" % "|".join(map(str, real_services.ports)))
    folder = Path(__file__).parent
    named = [path.relative_to(folder).as_posix() for path in sorted(folder.rglob("*.py"))
             if path.name != "conftest.py" and numbers.search(path.read_text(encoding="utf-8"))]
    assert not named
