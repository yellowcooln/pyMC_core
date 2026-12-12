"""A loopback handshake must remain cancellable and must not imply readiness."""

import socket
import threading
import time

import pytest

from openhop_core.hardware import protocol_constants as wire
from openhop_core.hardware.tcp_radio import TCPLoRaRadio


def test_stop_during_tcp_handshake():
    with socket.socket() as peer:
        peer.bind(("127.0.0.1", 0))
        peer.settimeout(6)
        radio = TCPLoRaRadio("127.0.0.1", port=peer.getsockname()[1], connect_timeout=0.25)
        assert radio.begin()
        try:
            offline = radio.get_status()["hardware_ready"]
            peer.listen(1)
            conn, _ = peer.accept()
            with conn:
                conn.settimeout(4)
                assert conn.recv(1)
                handshaking = radio.get_status()["hardware_ready"]
                started = time.monotonic()
                radio.cleanup()
                assert time.monotonic() - started < 1.5
                assert not radio._rx_thread.is_alive()
                assert not offline and not handshaking
        finally:
            radio.cleanup()
        assert radio._sock is None and not radio.get_status()["hardware_ready"]


@pytest.mark.parametrize("prefix", [1, 4, -1])
def test_stop_with_partial_frame(prefix):
    """Do not rely on shutdown() from another thread waking Winsock recv()."""
    radio = TCPLoRaRadio("127.0.0.1")
    local, peer = socket.socketpair()
    with local, peer:
        radio._sock = local
        peer.sendall(wire.build_frame(wire.CMD_STATUS_RESP, b"123")[:prefix])
        timer = threading.Timer(0.15, radio._stop_event.set)
        timer.start()
        try:
            start = time.monotonic()
            assert radio._read_frame_sync(timeout=2.0) is None
            assert time.monotonic() - start < 1.5
        finally:
            timer.cancel()
            timer.join()


def test_slow_fragment_is_not_a_frame_timeout():
    radio = TCPLoRaRadio("127.0.0.1")
    local, peer = socket.socketpair()
    with local, peer:
        radio._sock = local
        frame = wire.build_frame(wire.CMD_STATUS_RESP, b"123")
        peer.sendall(frame[:5])
        timer = threading.Timer(0.35, peer.sendall, [frame[5:]])
        timer.start()
        try:
            assert radio._read_frame_sync(timeout=2.0) == (wire.CMD_STATUS_RESP, b"123")
        finally:
            timer.cancel()
            timer.join()
