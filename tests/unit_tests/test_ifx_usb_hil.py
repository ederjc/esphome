"""Offline checks for the USB HIL host boundary."""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from ifx.hil import usb


def test_waits_for_a_new_tty_instance_and_udev_access(monkeypatch):
    monkeypatch.setattr(
        usb.list_ports,
        "comports",
        lambda: [SimpleNamespace(vid=0x2FE3, pid=0x0100, device="/dev/ttyACM2")],
    )
    instances = iter([("/dev/ttyACM2", 10), ("/dev/ttyACM2", 11), ("/dev/ttyACM2", 11)])
    monkeypatch.setattr(usb, "cdc_instance", lambda _: next(instances))
    access = iter([False, True])
    monkeypatch.setattr(usb.os, "access", lambda *_: next(access))
    monkeypatch.setattr(usb.time, "sleep", lambda _: None)

    assert (
        usb.wait_for_cdc_port(previous_instance=("/dev/ttyACM2", 10)) == "/dev/ttyACM2"
    )


def test_echo_handles_partial_host_reads():
    port = Mock()
    port.write.return_value = 3
    port.read.side_effect = [b"\x00", b"\xff\x41", b""]

    assert usb.echo_bytes(port, b"\x00\xff\x41") == b"\x00\xff\x41"


def test_echo_rejects_extra_bytes():
    port = Mock()
    port.write.return_value = 1
    port.read.side_effect = [b"\x41", b"\x42"]

    with pytest.raises(AssertionError, match="unexpected bytes"):
        usb.echo_bytes(port, b"\x41")
