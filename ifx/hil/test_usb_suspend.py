"""Per-device USB runtime suspend/resume; no DUT power switching."""

from __future__ import annotations

from contextlib import ExitStack
from pathlib import Path
import time

import serial

from .bench import ZEPHYR_BOOT, Bench, _LineReader
from .usb import USB_CDC_PID, USB_CDC_VID, echo_bytes, wait_for_cdc_port


def test_usb_cdc_suspend_resume(bench: Bench, build, evidence) -> None:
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
    tty = (Path("/sys/class/tty") / Path(port_name).name).resolve(strict=True)
    devices = [
        path
        for path in tty.parents
        if (path / "idVendor").exists()
        and int((path / "idVendor").read_text().strip(), 16) == USB_CDC_VID
        and int((path / "idProduct").read_text().strip(), 16) == USB_CDC_PID
    ]
    assert len(devices) == 1, "Cannot resolve the reserved CDC USB device"
    power = devices[0] / "power"
    control = power / "control"
    delay = power / "autosuspend_delay_ms"
    previous_control = control.read_text().strip()
    previous_delay = delay.read_text().strip()
    states: list[str] = []
    with ExitStack() as cleanup:
        cleanup.callback(control.write_text, previous_control, encoding="ascii")
        cleanup.callback(delay.write_text, previous_delay, encoding="ascii")
        cleanup.callback(control.write_text, "on", encoding="ascii")
        with bench.console() as console:
            reader = _LineReader(console)

            def wait_state(expected: str) -> None:
                deadline = time.monotonic() + 15
                while time.monotonic() < deadline:
                    line = reader.readline(time.monotonic() + 0.25)
                    if line:
                        assert ZEPHYR_BOOT not in line
                        assert "USB CDC echo ready" not in line
                        assert not line.startswith("[E]"), line
                    state = (power / "runtime_status").read_text().strip()
                    if state == expected:
                        states.append(state)
                        return
                raise AssertionError(f"USB did not enter runtime state {expected}")

            delay.write_text("1000", encoding="ascii")
            control.write_text("auto", encoding="ascii")
            wait_state("suspended")
            control.write_text("on", encoding="ascii")
            wait_state("active")

        payload = bytes(range(256))
        with serial.Serial(
            wait_for_cdc_port(), 115200, timeout=0.25, write_timeout=2
        ) as port:
            assert echo_bytes(port, payload) == payload
    evidence(
        image,
        boot_marker=capture.marker,
        runtime_states=states,
        resumed_echo_bytes=len(payload),
    )
