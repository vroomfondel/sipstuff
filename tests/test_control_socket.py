import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from sipstuff.control_attach import EXIT_NO_SOCKET, attach
from sipstuff.control_socket import CLIENT_QUEUE_SIZE, ControlSocketServer


@pytest.fixture
def sock_path() -> Iterator[str]:
    with tempfile.TemporaryDirectory(prefix="ctl") as d:
        yield os.path.join(d, "c.sock")


class _Conn:
    def __init__(self, path: str) -> None:
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.settimeout(3)
        self.sock.connect(path)
        self.f = self.sock.makefile("rb")

    def recv(self) -> dict[str, object]:
        return json.loads(self.f.readline())  # type: ignore[no-any-return]

    def send(self, obj: object) -> None:
        self.sock.sendall((json.dumps(obj) + "\n").encode())

    def send_raw(self, data: bytes) -> None:
        self.sock.sendall(data)

    def close(self) -> None:
        self.f.close()
        self.sock.close()


class _Harness:
    def __init__(self, path: str) -> None:
        self.said: list[str] = []
        self.hangups = 0
        self.server = ControlSocketServer(path, on_say=self.said.append, on_hangup=self._hangup)

    def _hangup(self) -> None:
        self.hangups += 1


def _wait(cond: "object", timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():  # type: ignore[operator]
            return
        time.sleep(0.01)
    raise AssertionError("condition not met")


def test_hello_commands_and_errors(sock_path: str) -> None:
    h = _Harness(sock_path)
    h.server.start()
    try:
        assert os.stat(sock_path).st_mode & 0o777 == 0o600
        c = _Conn(sock_path)
        assert c.recv() == {"type": "hello", "version": 1, "call_state": "connecting"}
        c.send({"type": "ping"})
        assert c.recv() == {"type": "pong"}
        c.send({"type": "say", "text": "Hallo äöü"})
        c.send({"type": "hangup"})
        _wait(lambda: h.said and h.hangups)
        assert h.said == ["Hallo äöü"]
        for bad in (b"not json\n", b'{"type":"nope"}\n', b'{"type":"say","text":"  "}\n', b"[1]\n", b"\xff\xfe\n"):
            c.send_raw(bad)
            assert c.recv()["type"] == "error"
        c.send({"type": "ping"})
        assert c.recv() == {"type": "pong"}
        c.close()
    finally:
        h.server.stop()
    assert not os.path.exists(sock_path)


def test_broadcast_state_and_bye(sock_path: str) -> None:
    h = _Harness(sock_path)
    h.server.start()
    try:
        c1 = _Conn(sock_path)
        c1.recv()
        h.server.set_call_state("connected")
        assert c1.recv() == {"type": "call", "state": "connected"}
        c2 = _Conn(sock_path)
        assert c2.recv()["call_state"] == "connected"
        h.server.publish_transcript("hi", 0.5, 1.5)
        h.server.publish({"type": "tts", "state": "queued", "text": "x"})
        for c in (c1, c2):
            assert c.recv() == {"type": "transcript", "text": "hi", "start": 0.5, "end": 1.5}
            assert c.recv()["type"] == "tts"
        h.server.set_call_state("disconnected", "Normal call clearing")
        assert c1.recv() == {"type": "call", "state": "disconnected", "reason": "Normal call clearing"}
        c2.recv()
    finally:
        h.server.stop()
    for c in (c1, c2):
        assert c.recv() == {"type": "bye"}
        assert c.f.readline() == b""


def test_stale_socket_file_removed(sock_path: str) -> None:
    Path(sock_path).write_text("stale")
    h = _Harness(sock_path)
    h.server.start()
    try:
        _Conn(sock_path).recv()
    finally:
        h.server.stop()


def test_slow_client_dropped_without_blocking(sock_path: str) -> None:
    h = _Harness(sock_path)
    h.server.start()
    try:
        slow = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        slow.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024)
        slow.connect(sock_path)
        good = _Conn(sock_path)
        good.recv()
        big = "x" * 65536
        start = time.monotonic()
        total = CLIENT_QUEUE_SIZE * 4 + 200
        got = 0

        def drain() -> None:
            nonlocal got
            while got < total:
                good.recv()
                got += 1

        t = threading.Thread(target=drain)
        t.start()
        for _ in range(total):
            h.server.publish({"type": "transcript", "text": big, "start": 0.0, "end": 1.0})
            time.sleep(0.001)
        assert time.monotonic() - start < 5
        t.join(timeout=10)
        assert got == total
        _wait(lambda: len(h.server._clients) == 1)
        slow.close()
    finally:
        h.server.stop()


def test_attach_bridge(sock_path: str) -> None:
    h = _Harness(sock_path)
    h.server.start()
    out = io.BytesIO()
    stdin = io.BytesIO(b'{"type":"say","text":"yo"}\n{"type":"ping"}\n')
    rc: list[int] = []
    t = threading.Thread(target=lambda: rc.append(attach(sock_path, 2.0, stdin, out)))
    t.start()
    try:
        _wait(lambda: h.said == ["yo"])
        _wait(lambda: b"pong" in out.getvalue())
    finally:
        h.server.stop()
    t.join(timeout=5)
    assert rc == [0]
    lines = [json.loads(x) for x in out.getvalue().splitlines()]
    assert lines[0]["type"] == "hello"
    assert lines[-1] == {"type": "bye"}


def test_attach_waits_then_fails(sock_path: str) -> None:
    start = time.monotonic()
    assert attach(sock_path, 0.5, io.BytesIO(), io.BytesIO()) == EXIT_NO_SOCKET
    assert 0.4 < time.monotonic() - start < 3


def test_attach_module_is_lightweight() -> None:
    code = (
        "import sys, sipstuff.control_attach;"
        "bad=[m for m in ('pjsua2','torch','faster_whisper','numpy','pydantic') if m in sys.modules];"
        "print(bad)"
    )
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert res.stdout.strip() == "[]"


def test_attach_cli_no_socket(sock_path: str) -> None:
    res = subprocess.run(
        [sys.executable, "-m", "sipstuff.cli", "control-attach", "--socket", sock_path, "--wait", "0.3"],
        capture_output=True,
        text=True,
    )
    assert res.returncode == EXIT_NO_SOCKET
    assert res.stdout == ""
