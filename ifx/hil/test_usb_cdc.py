"""USB CDC-ACM logger and transfer tests on the CY8CKIT-062S2-AI."""

from __future__ import annotations

import serial

from .bench import Bench, Capture
from .usb import boot_and_capture, cdc_instance, echo_bytes, wait_for_cdc_port


def test_usb_cdc_logger(bench: Bench, build, evidence) -> None:
    image = build("tests/components/infineon/test-usb-cdc.zephyr.yaml", "psoc6-usb-cdc")
    long_line = "USB CDC long-line: " + "0123456789" * 16 + " END"

    def done(capture: Capture) -> bool:
        return (
            capture.count("PSoC 6 USB CDC heartbeat") >= 3
            and capture.count(long_line) == 1
        )

    capture = boot_and_capture(bench, image, "PSoC 6 USB CDC boot", 15, done)
    evidence(
        image,
        boot_marker=capture.marker,
        heartbeat_count=capture.count("PSoC 6 USB CDC heartbeat"),
        long_line_bytes=len(long_line),
    )
    assert done(capture), capture.lines[-20:]
    assert not capture.errors()
    assert not any("[logger] USB CDC" in line for line in capture.lines)


def test_usb_cdc_echo_and_target_reset(bench: Bench, build, evidence) -> None:
    image = build(
        "tests/components/infineon/test-usb-cdc-echo.zephyr.yaml",
        "psoc6-usb-cdc-echo",
    )
    capture = bench.boot_and_capture(
        image,
        "USB CDC echo ready",
        10,
        lambda c: c.count("USB CDC echo heartbeat") >= 1,
    )
    assert not capture.errors(), capture.errors()
    port_name = wait_for_cdc_port()
    sizes = (1, 63, 64, 65, 255, 256, 1024)
    with serial.Serial(port_name, 115200, timeout=0.25, write_timeout=2) as port:
        for size in sizes:
            payload = bytes((index * 37 + size) & 0xFF for index in range(size))
            assert echo_bytes(port, payload) == payload

    previous_instance = cdc_instance(port_name)
    bench.reset_run()
    port_name = wait_for_cdc_port(previous_instance=previous_instance)
    reconnect_payload = bytes(range(256))
    with serial.Serial(port_name, 115200, timeout=0.25, write_timeout=2) as port:
        assert echo_bytes(port, reconnect_payload) == reconnect_payload

    evidence(
        image,
        boot_marker=capture.marker,
        transfer_sizes=list(sizes),
        target_reset_bytes=len(reconnect_payload),
    )
