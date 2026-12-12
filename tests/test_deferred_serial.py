"""Test the USB worker with only the pyserial device boundary replaced."""

import threading
import time
from types import SimpleNamespace

import pytest
import serial
from serial.tools import list_ports

from openhop_core.hardware import protocol_constants as wire
from openhop_core.hardware.usb_radio import USBLoRaRadio


def _device(name, identifier="fixture"):
    return SimpleNamespace(device=name, vid=1, pid=2, serial_number=identifier)


@pytest.fixture
def bus(monkeypatch):
    state = SimpleNamespace(ports=[], opens=[], handles=[], ready=threading.Event(), silent=False)

    state.missing = threading.Event()

    class Handle:
        def __init__(self):
            self.port = ""
            self.is_open = False
            self.buffer = bytearray()

        def open(self):
            state.opens.append(self.port)
            if self.port not in [p.device for p in state.ports]:
                state.missing.set()
                raise serial.SerialException("not attached")
            self.is_open = True
            state.handles.append(self)

        def close(self):
            self.is_open = False

        @property
        def in_waiting(self):
            if self.port not in [p.device for p in state.ports]:
                raise serial.SerialException("removed")
            return len(self.buffer)

        def write(self, frame):
            if frame[1] == wire.CMD_SET_CONFIG:
                state.ready.set()
                if not state.silent:
                    self.buffer.extend(wire.build_frame(wire.CMD_CONFIG_RESP, frame[4:-2]))
            elif frame[1] == wire.CMD_STATUS_REQ:
                self.buffer.extend(
                    wire.build_frame(wire.CMD_STATUS_RESP, bytes(wire.STATUS_RESP_SIZE))
                )
            else:
                raise AssertionError("unexpected command")
            return len(frame)

        def read(self, count):
            if not self.buffer:
                time.sleep(0.01)
            data = self.buffer[:count]
            del self.buffer[:count]
            return bytes(data)

    monkeypatch.setattr(serial, "Serial", Handle)
    monkeypatch.setattr(list_ports, "comports", lambda: list(state.ports))
    return state


def test_usb_boot_missing_reconnect_renumber_and_stop(bus):
    radio = USBLoRaRadio(port="COM128")
    assert radio.begin_deferred()
    worker = radio._rx_thread
    try:
        assert not radio.get_status()["hardware_ready"]
        assert bus.missing.wait(2)
        assert radio.begin_deferred() and radio._rx_thread is worker
        bus.ports = [_device("COM128")]
        assert radio._connected_event.wait(6)
        assert radio.get_status()["hardware_ready"]
        bus.ports = []
        deadline = time.monotonic() + 4
        while radio._connected_event.is_set() or bus.handles[0].is_open:
            assert time.monotonic() < deadline
            time.sleep(0.01)
        bus.ports = [_device("COM128", "different"), _device("COM42")]
        assert radio._connected_event.wait(6)
        assert [h.port for h in bus.handles] == ["COM128", "COM42"]
        assert radio._rx_thread is worker
    finally:
        radio.cleanup()
    assert not any(h.is_open for h in bus.handles)
    assert not worker.is_alive() and not radio.get_status()["hardware_ready"]


@pytest.mark.parametrize("identifier", [None, "duplicated"])
def test_usb_never_follow_ambiguous_identity(bus, identifier):
    radio = USBLoRaRadio(port="COM9")
    bus.ports = [_device("COM9", identifier)]
    radio._capture_port_identity("COM9")
    bus.ports = [_device("COM12", identifier), _device("COM13", identifier)]
    with pytest.raises(serial.SerialException):
        radio._resolve_serial_port()
    bus.ports = [_device("COM9", "another")]
    with pytest.raises(serial.SerialException):
        radio._resolve_serial_port()
    assert not bus.opens


def test_stop_during_serial_handshake(bus):
    bus.ports = [_device("COM5")]
    bus.silent = True
    radio = USBLoRaRadio(port="COM5")
    assert radio.begin_deferred()
    try:
        assert bus.ready.wait(4)
        assert not radio.get_status()["hardware_ready"]
    finally:
        radio.cleanup()
    assert not radio._rx_thread.is_alive()
    assert not bus.handles[0].is_open


@pytest.mark.parametrize("replacement", [[], [_device("COM12", "other")]])
def test_usb_rechecks_identity_after_open(bus, monkeypatch, replacement):
    radio = USBLoRaRadio(port="COM9")
    bus.ports = [_device("COM9")]
    radio._capture_port_identity("COM9")
    bus.ports = [_device("COM12")]
    original = serial.Serial.open

    def swap_on_open(handle):
        original(handle)
        bus.ports = replacement

    monkeypatch.setattr(serial.Serial, "open", swap_on_open)
    with pytest.raises(serial.SerialException):
        radio._open_serial_sync()
    assert not bus.handles[0].is_open
    assert radio._port_identity == (1, 2, "fixture")
    assert not bus.ready.is_set()
