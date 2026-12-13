"""One JobRadar program at a time: the named pipe a second start talks to. Windows only."""

from __future__ import annotations

import sys
import threading
import time
import uuid
from multiprocessing.connection import Client

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="named pipes are Windows'")

from jobradar_desktop import channel  # noqa: E402


@pytest.fixture
def address():
    return rf"\\.\pipe\jobradar-desktop-test-{uuid.uuid4().hex}"


def _serving(address):
    heard: list[str] = []
    listener = channel.Channel(address)
    threading.Thread(target=listener.serve, args=(heard.append,), daemon=True).start()
    return listener, heard


def _wait(check, seconds=3.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if check():
            return True
        time.sleep(0.02)
    return False


def test_address_is_per_user_and_safe():
    assert channel.address_for("Soroosh") == r"\\.\pipe\jobradar-desktop-Soroosh"
    assert channel.address_for("a b\\c") == r"\\.\pipe\jobradar-desktop-a_b_c"


def test_nobody_listening_means_not_running(address):
    started = time.monotonic()
    assert channel.send("show", address, timeout=1) is False
    assert time.monotonic() - started < 3


def test_known_requests_reach_the_program(address):
    listener, heard = _serving(address)
    try:
        for word in ("show", "observer", "ping", "quit"):
            assert channel.send(word, address) is True
        assert _wait(lambda: sorted(heard) == ["observer", "ping", "quit", "show"])
    finally:
        listener.close()


def test_unknown_requests_are_refused(address):
    listener, heard = _serving(address)
    try:
        assert channel.send("format c:", address) is False
        time.sleep(0.2)
        assert heard == []
    finally:
        listener.close()


def test_a_second_listener_cannot_take_the_name(address):
    listener, _heard = _serving(address)
    try:
        with pytest.raises(PermissionError):
            channel.Channel(address)
    finally:
        listener.close()


def test_a_caller_that_says_nothing_does_not_block_the_next(address, monkeypatch):
    monkeypatch.setattr(channel, "LISTEN_SECONDS", 0.3)
    listener, heard = _serving(address)
    try:
        silent = Client(address, family="AF_PIPE", authkey=channel._AUTHKEY)
        try:
            assert channel.send("show", address, timeout=3) is True
        finally:
            silent.close()
        assert _wait(lambda: heard == ["show"])
    finally:
        listener.close()


def test_a_slow_request_does_not_hold_up_the_next(address):
    release = threading.Event()
    heard: list[str] = []

    def handle(word):
        heard.append(word)
        if word == "show":
            release.wait(5)

    listener = channel.Channel(address)
    threading.Thread(target=listener.serve, args=(handle,), daemon=True).start()
    try:
        assert channel.send("show", address)
        assert channel.send("ping", address, timeout=2)
        assert _wait(lambda: "ping" in heard)
    finally:
        release.set()
        listener.close()


def test_a_caller_that_skips_the_handshake_does_not_block_the_pipe(address):
    # It opens the pipe and sends nothing at all: the handshake must not hold the accept loop.
    listener, heard = _serving(address)
    try:
        silent = Client(address, family="AF_PIPE")
        try:
            assert channel.send("quit", address, timeout=3) is True
            assert _wait(lambda: heard == ["quit"])
        finally:
            silent.close()
    finally:
        listener.close()
