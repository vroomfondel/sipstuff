"""Unix domain socket control interface for a running SIP call.

Newline-delimited JSON (UTF-8) in both directions.  Clients send ``say`` / ``hangup`` / ``ping``;
the server broadcasts ``call``, ``transcript`` and ``tts`` events and greets every new client with ``hello``.
Slow clients never block publishers: each client has a bounded send queue and is dropped on overflow.
"""

import json
import os
import socket
import threading
import time
from collections.abc import Callable
from queue import Empty, Full, Queue
from typing import Any

from loguru import logger

PROTOCOL_VERSION = 1
MAX_LINE_BYTES = 1 << 20
CLIENT_QUEUE_SIZE = 256

_CLOSE = object()


class _Client:
    """One connected client: reader thread, writer thread and a bounded outgoing queue."""

    def __init__(self, sock: socket.socket, server: "ControlSocketServer", ident: int):
        self.sock = sock
        self.ident = ident
        self.queue: "Queue[bytes | object]" = Queue(maxsize=CLIENT_QUEUE_SIZE)
        self._server = server
        self._closed = threading.Event()
        self._log = logger.bind(classname="ControlSocketClient")

    def start(self) -> None:
        threading.Thread(target=self._write_loop, daemon=True, name=f"Ctl-W{self.ident}").start()
        threading.Thread(target=self._read_loop, daemon=True, name=f"Ctl-R{self.ident}").start()

    def send(self, event: dict[str, Any]) -> bool:
        """Queue one event; drop the client and return ``False`` when its queue is full."""
        if self._closed.is_set():
            return False
        line = (json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8")
        try:
            self.queue.put_nowait(line)
        except Full:
            self._log.warning(f"Client {self.ident}: send queue full, dropping client")
            self.close()
            return False
        return True

    def close_after_flush(self) -> None:
        """Let the writer drain its queue, then close; fall back to an immediate close on a full queue."""
        try:
            self.queue.put_nowait(_CLOSE)
        except Full:
            self.close()

    def close(self) -> None:
        if self._closed.is_set():
            return
        self._closed.set()
        try:
            self.sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass
        try:
            self.queue.put_nowait(_CLOSE)
        except Full:
            pass
        self._server._remove_client(self)

    def _write_loop(self) -> None:
        try:
            while True:
                try:
                    item = self.queue.get(timeout=0.5)
                except Empty:
                    if self._closed.is_set():
                        return
                    continue
                if item is _CLOSE:
                    return
                assert isinstance(item, bytes)
                self.sock.sendall(item)
        except OSError:
            pass
        finally:
            self.close()

    def _read_loop(self) -> None:
        buf = b""
        try:
            while not self._closed.is_set():
                data = self.sock.recv(4096)
                if not data:
                    return
                buf += data
                while b"\n" in buf:
                    line, buf = buf.split(b"\n", 1)
                    self._handle_line(line)
                if len(buf) > MAX_LINE_BYTES:
                    self.send({"type": "error", "message": "line too long"})
                    self.close_after_flush()
                    return
        except OSError:
            self.close()

    def _handle_line(self, raw: bytes) -> None:
        raw = raw.strip()
        if not raw:
            return
        try:
            msg = json.loads(raw.decode("utf-8"))
        except UnicodeDecodeError, ValueError:
            self.send({"type": "error", "message": "invalid JSON"})
            return
        if not isinstance(msg, dict):
            self.send({"type": "error", "message": "message must be a JSON object"})
            return
        mtype = msg.get("type")
        if mtype == "ping":
            self.send({"type": "pong"})
        elif mtype == "say":
            text = msg.get("text")
            if not isinstance(text, str) or not text.strip():
                self.send({"type": "error", "message": "say requires non-empty text"})
                return
            try:
                self._server._on_say(text)
            except Exception as exc:
                self._log.error(f"say callback failed: {exc}")
                self.send({"type": "error", "message": "say failed"})
        elif mtype == "hangup":
            try:
                self._server._on_hangup()
            except Exception as exc:
                self._log.error(f"hangup callback failed: {exc}")
                self.send({"type": "error", "message": "hangup failed"})
        else:
            self.send({"type": "error", "message": f"unknown type: {mtype!r}"})


class ControlSocketServer:
    """Unix stream socket server broadcasting call events and accepting ``say`` / ``hangup`` commands.

    Example:
        server = ControlSocketServer("/tmp/ctl.sock", on_say=producer.speak, on_hangup=stop_event.set)
        server.start()
        server.set_call_state("connected")
        server.publish({"type": "transcript", "text": "hi", "start": 0.0, "end": 1.0})
        server.stop()
    """

    def __init__(self, path: str, on_say: Callable[[str], None], on_hangup: Callable[[], None]):
        """Initialize the server (does not bind yet).

        Args:
            path: Filesystem path of the Unix socket.
            on_say: Called with the text of each valid ``say`` command.
            on_hangup: Called on each ``hangup`` command.
        """
        self.path = path
        self._on_say = on_say
        self._on_hangup = on_hangup
        self._lock = threading.RLock()
        self._clients: list[_Client] = []
        self._next_id = 0
        self._call_state = "connecting"
        self._listener: socket.socket | None = None
        self._thread: threading.Thread | None = None
        self._stopping = False
        self._log = logger.bind(classname="ControlSocketServer")

    @property
    def call_state(self) -> str:
        with self._lock:
            return self._call_state

    def start(self) -> None:
        """Bind the socket (mode 0600, stale file removed) and start accepting clients."""
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass
        listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        old_umask = os.umask(0o177)
        try:
            listener.bind(self.path)
        finally:
            os.umask(old_umask)
        os.chmod(self.path, 0o600)
        listener.listen(8)
        listener.settimeout(0.5)
        self._listener = listener
        self._stopping = False
        self._thread = threading.Thread(target=self._accept_loop, daemon=True, name="Ctl-Accept")
        self._thread.start()
        self._log.info(f"Control socket listening on {self.path}")

    def set_call_state(self, state: str, reason: str | None = None) -> None:
        """Record the call state and broadcast a ``call`` event."""
        with self._lock:
            self._call_state = state
        event: dict[str, Any] = {"type": "call", "state": state}
        if reason:
            event["reason"] = reason
        self.publish(event)

    def publish(self, event: dict[str, Any]) -> None:
        """Broadcast an event to all clients without blocking."""
        with self._lock:
            clients = list(self._clients)
        for client in clients:
            client.send(event)

    def publish_transcript(self, text: str, start: float, end: float) -> None:
        """Broadcast a ``transcript`` event (matches ``TranscriptCallback``)."""
        self.publish({"type": "transcript", "text": text, "start": start, "end": end})

    def stop(self) -> None:
        """Send ``bye`` to all clients, close connections, and remove the socket file."""
        self._stopping = True
        with self._lock:
            clients = list(self._clients)
        for client in clients:
            if client.send({"type": "bye"}):
                client.close_after_flush()
        if self._thread is not None:
            self._thread.join(timeout=2)
        deadline = time.monotonic() + 2.0
        while time.monotonic() < deadline:
            with self._lock:
                if not self._clients:
                    break
            time.sleep(0.02)
        for client in clients:
            client.close()
        if self._listener is not None:
            try:
                self._listener.close()
            except OSError:
                pass
            self._listener = None
        try:
            os.unlink(self.path)
        except FileNotFoundError:
            pass
        self._log.info("Control socket closed")

    def _remove_client(self, client: _Client) -> None:
        with self._lock:
            if client in self._clients:
                self._clients.remove(client)

    def _accept_loop(self) -> None:
        listener = self._listener
        assert listener is not None
        while not self._stopping:
            try:
                sock, _ = listener.accept()
            except socket.timeout:
                continue
            except OSError:
                return
            sock.settimeout(None)
            with self._lock:
                self._next_id += 1
                client = _Client(sock, self, self._next_id)
                state = self._call_state
                client.send({"type": "hello", "version": PROTOCOL_VERSION, "call_state": state})
                self._clients.append(client)
            client.start()
