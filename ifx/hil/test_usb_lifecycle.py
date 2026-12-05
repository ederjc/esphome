"""Software USB disconnect/reconnect on the reserved kit."""

from __future__ import annotations

import time

import serial

from .bench import ZEPHYR_BOOT, Bench, _LineReader
from .usb import cdc_instance, echo_bytes, wait_for_cdc_port


def test_usb_cdc_software_reconnect(bench: Bench, build, evidence) -> None:
    image = build("ifx/usb-cdc-lifecycle.yaml", "psoc6-usb-cdc-lifecycle")
    capture = bench.boot_and_capture(
        image,
        "USB CDC echo ready",
        10,
        lambda c: c.count("USB CDC echo heartbeat") >= 1,
    )
    assert not capture.errors(), capture.errors()
    port_name = wait_for_cdc_port()
    previous_instance = cdc_instance(port_name)
    payload = bytes(range(256))
    with serial.Serial(port_name, 115200, timeout=0.25, write_timeout=2) as port:
        assert echo_bytes(port, payload) == payload

    markers: list[str] = []
    with bench.console() as console:
        reader = _LineReader(console)
        deadline = time.monotonic() + 17
        while (line := reader.readline(deadline)) is not None:
            assert ZEPHYR_BOOT not in line and "USB CDC echo ready" not in line
            assert not line.startswith("[E]"), line
            if "USB DISCONNECT" in line:
                markers.append("disconnect")
            if "USB RECONNECT" in line:
                markers.append("reconnect")
                break
    assert markers == ["disconnect", "reconnect"], markers
    port_name = wait_for_cdc_port(previous_instance=previous_instance)
    with serial.Serial(port_name, 115200, timeout=0.25, write_timeout=2) as port:
        assert echo_bytes(port, payload) == payload
    evidence(
        image,
        boot_marker=capture.marker,
        lifecycle_markers=markers,
        reconnected_echo_bytes=len(payload),
    )
