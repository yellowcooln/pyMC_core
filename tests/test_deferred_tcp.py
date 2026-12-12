"""A loopback handshake must remain cancellable and must not imply readiness."""

import socket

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
                radio.cleanup()
                assert not radio._rx_thread.is_alive()
                assert not offline and not handshaking
        finally:
            radio.cleanup()
        assert radio._sock is None and not radio.get_status()["hardware_ready"]
