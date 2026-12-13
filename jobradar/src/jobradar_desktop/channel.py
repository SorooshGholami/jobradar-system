"""One JobRadar program at a time.

The running program listens on a named pipe named after the Windows user. A second start (the
desktop shortcut while the radar is already by the clock) sends its request there and ends, so
the one program shows its window. Only short words from ``COMMANDS`` go through, as bytes:
nothing is unpickled. Nothing waits without a limit: a program that does not answer counts as
not there, and a request being carried out never holds up the next.
"""

from __future__ import annotations

import contextlib
import os
import re
import threading
from collections.abc import Callable
from multiprocessing import AuthenticationError
from multiprocessing.connection import Client, Listener, answer_challenge, deliver_challenge

# show: the window; observer: the window on the observer; ping: is it running (a hidden start
# at logon while it already runs); quit: end the program (desktop-app.ps1 -Stop asks this).
COMMANDS = ("show", "observer", "ping", "quit")
SEND_SECONDS = 5.0
# How long a caller may take to say its word once connected.
LISTEN_SECONDS = 2.0
# Not a secret: it keeps other programs' pipes from being taken for this one.
_AUTHKEY = b"jobradar-desktop"
_MAX_BYTES = 32


def address_for(user: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9_.-]", "_", user)
    return rf"\\.\pipe\jobradar-desktop-{safe}"


ADDRESS = address_for(os.environ.get("USERNAME", "user"))


def send(command: str, address: str = ADDRESS, *, timeout: float = SEND_SECONDS) -> bool:
    """True when a running program took ``command`` within ``timeout`` seconds."""
    answers: list[bytes] = []

    def talk() -> None:
        try:
            with Client(address, family="AF_PIPE", authkey=_AUTHKEY) as connection:
                connection.send_bytes(command.encode("ascii", "replace")[:_MAX_BYTES])
                if connection.poll(timeout):
                    answers.append(connection.recv_bytes(_MAX_BYTES))
        except (OSError, EOFError, AuthenticationError):
            pass

    # The connection's handshake has no time limit of its own.
    caller = threading.Thread(target=talk, daemon=True)
    caller.start()
    caller.join(timeout)
    return answers == [b"ok"]


class Channel:
    """The running program's end. Raises PermissionError when another program already listens
    under this name."""

    def __init__(self, address: str = ADDRESS) -> None:
        # No authkey here: Listener.accept would run the handshake itself, with no time limit,
        # so one caller that opens the pipe and says nothing would block every later one. Each
        # caller's own thread runs it instead (``_hear``), in the order accept() does.
        self._listener = Listener(address, family="AF_PIPE")
        self._closed = threading.Event()

    def serve(self, handle: Callable[[str], None]) -> None:
        """Answer requests until ``close``; ``handle`` gets each known one. Each caller is heard
        in a thread of its own, so one that connects and says nothing (or never finishes the
        handshake) cannot hold up the next."""
        while not self._closed.is_set():
            try:
                connection = self._listener.accept()
            except (OSError, EOFError, AuthenticationError):
                continue
            threading.Thread(target=self._hear, args=(connection, handle), daemon=True).start()

    def _hear(self, connection, handle: Callable[[str], None]) -> None:
        with connection:
            try:
                deliver_challenge(connection, _AUTHKEY)
                answer_challenge(connection, _AUTHKEY)
                if not connection.poll(LISTEN_SECONDS):
                    return
                word = connection.recv_bytes(_MAX_BYTES).decode("ascii", "replace")
                known = word in COMMANDS
                connection.send_bytes(b"ok" if known else b"unknown")
            except (OSError, EOFError, AuthenticationError):
                return
        if known:
            handle(word)

    def close(self) -> None:
        self._closed.set()
        with contextlib.suppress(OSError):
            self._listener.close()
