"""Stdlib-only bridge between stdin/stdout and a sipstuff control socket (``control-attach``).

Copies stdin lines to the socket and socket lines to stdout, flushing each line.  Nothing else is written to
stdout; diagnostics go to stderr.  Must stay free of heavy imports so it starts fast under ``kubectl exec``.
"""

import argparse
import socket
import sys
import threading
import time
from typing import BinaryIO

EXIT_OK = 0
EXIT_NO_SOCKET = 2


def _connect(path: str, wait: float) -> socket.socket | None:
    deadline = time.monotonic() + max(wait, 0.0)
    while True:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        try:
            sock.connect(path)
            return sock
        except OSError:
            sock.close()
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.2)


def _pump_stdin(sock: socket.socket, stdin: BinaryIO) -> None:
    try:
        for line in iter(stdin.readline, b""):
            if not line.endswith(b"\n"):
                line += b"\n"
            sock.sendall(line)
    except OSError, ValueError:
        return


def attach(path: str, wait: float = 30.0, stdin: BinaryIO | None = None, stdout: BinaryIO | None = None) -> int:
    """Bridge stdin/stdout to the control socket at ``path``.

    Args:
        path: Unix socket path.
        wait: Seconds to keep retrying until the socket exists.
        stdin: Binary input stream (default: ``sys.stdin.buffer``).
        stdout: Binary output stream (default: ``sys.stdout.buffer``).

    Returns:
        0 when the socket closed, 2 when it never appeared.
    """
    stdin = stdin if stdin is not None else sys.stdin.buffer
    stdout = stdout if stdout is not None else sys.stdout.buffer

    sock = _connect(path, wait)
    if sock is None:
        sys.stderr.write(f"control-attach: socket {path} not available after {wait:g}s\n")
        return EXIT_NO_SOCKET

    threading.Thread(target=_pump_stdin, args=(sock, stdin), daemon=True, name="attach-stdin").start()

    buf = b""
    try:
        while True:
            data = sock.recv(65536)
            if not data:
                break
            buf += data
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                stdout.write(line + b"\n")
                stdout.flush()
    except OSError as exc:
        sys.stderr.write(f"control-attach: socket error: {exc}\n")
    finally:
        sock.close()
    return EXIT_OK


def main(argv: list[str] | None = None) -> int:
    """Entry point for ``python -m sipstuff.control_attach`` and ``sipstuff.cli control-attach``."""
    parser = argparse.ArgumentParser(prog="control-attach", description="Bridge stdin/stdout to a control socket")
    parser.add_argument("--socket", required=True, help="Path of the control socket")
    parser.add_argument(
        "--wait", type=float, default=30.0, help="Seconds to wait for the socket to appear (default: 30)"
    )
    args = parser.parse_args(argv)
    return attach(args.socket, args.wait)


if __name__ == "__main__":
    sys.exit(main())
