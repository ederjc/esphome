"""USB CDC-ACM host helpers for CY8CKIT-062S2-AI hardware tests."""

from __future__ import annotations

from collections.abc import Callable
import os
from pathlib import Path
import re
import time

import serial
from serial.tools import list_ports

from .bench import ZEPHYR_BOOT, Bench, Capture, RebootError, _LineReader

USB_CDC_VID = 0x2FE3
USB_CDC_PID = 0x0100


def cdc_instance(port: str) -> tuple[str, int]:
    """Identify a Linux tty instance even when its name is reused."""
    return port, (Path("/sys/class/tty") / Path(port).name).stat().st_ino


def wait_for_cdc_port(
    timeout: float = 20, previous_instance: tuple[str, int] | None = None
) -> str:
    """Wait for the ESPHome Zephyr USB CDC serial interface."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        ports = [
            port.device
            for port in list_ports.comports()
            if port.vid == USB_CDC_VID and port.pid == USB_CDC_PID
        ]
        if len(ports) > 1:
            raise RuntimeError(f"Expected one PSoC 6 USB CDC port, found {ports}")
        if ports:
            try:
                instance = cdc_instance(ports[0])
            except FileNotFoundError:
                # Discovery raced with the kernel removing the old tty.
                instance = None
            if (
                instance is not None
                and instance != previous_instance
                and os.access(ports[0], os.R_OK | os.W_OK)
            ):
                return ports[0]
        time.sleep(0.1)
    raise AssertionError("PSoC 6 USB CDC port did not enumerate with serial access")


def boot_and_capture(
    bench: Bench,
    image: Path,
    marker: str | re.Pattern[str],
    timeout: float,
    done: Callable[[Capture], bool],
) -> Capture:
    """Program an image and capture its CDC log from a fresh boot."""
    # Check access to the recovery console before replacing working firmware.
    with bench.console():
        pass
    bench.program(image)
    bench.reset_run()
    port_name = wait_for_cdc_port()
    marker_re = re.compile(marker) if isinstance(marker, str) else marker
    with serial.Serial(port_name, 115200, timeout=0.25) as port:
        reader = _LineReader(port)
        capture: Capture | None = None
        before_marker: list[str] = []
        deadline = time.monotonic() + 20
        while (line := reader.readline(deadline)) is not None:
            if not line:
                continue
            if capture is None:
                before_marker = [*before_marker[-9:], line]
                if marker_re.search(line):
                    capture = Capture(marker=line)
                    deadline = time.monotonic() + timeout
                continue
            if marker_re.search(line) or ZEPHYR_BOOT in line:
                raise RebootError(f"Target rebooted during CDC capture: {line!r}")
            capture.lines.append(line)
            if done(capture):
                return capture
    if capture is None:
        raise AssertionError(
            f"No fresh CDC boot marker {marker_re.pattern!r}; "
            f"last lines: {before_marker!r}"
        )
    raise AssertionError(f"CDC capture timed out after {timeout} seconds")


def echo_bytes(port: serial.Serial, payload: bytes, timeout: float = 5) -> bytes:
    """Send one bounded payload and return exactly the bytes received."""
    port.reset_input_buffer()
    response = bytearray()
    deadline = time.monotonic() + timeout
    # Alternate writes and reads so the fixture's bounded TX ring cannot overflow.
    for offset in range(0, len(payload), 64):
        chunk = payload[offset : offset + 64]
        written = port.write(chunk)
        if written != len(chunk):
            raise AssertionError(f"USB CDC accepted {written} of {len(chunk)} bytes")
        expected = offset + len(chunk)
        while len(response) < expected and time.monotonic() < deadline:
            response.extend(port.read(expected - len(response)))
        if len(response) != expected:
            break
    if len(response) != len(payload):
        raise AssertionError(
            f"USB CDC returned {len(response)} of {len(payload)} expected bytes"
        )
    if port.read(1):
        raise AssertionError("USB CDC returned unexpected bytes after the payload")
    return bytes(response)
