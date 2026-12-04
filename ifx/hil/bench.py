"""KitProg3 bench access for CY8CKIT-062S2-AI hardware-in-the-loop tests."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
import hashlib
from pathlib import Path
import re
import subprocess
from tempfile import gettempdir
import time

from filelock import FileLock
import serial
from serial.tools import list_ports

KITPROG3_VID = 0x04B4
KITPROG3_PID = 0xF155
LOCK_PATH = Path(gettempdir()) / "ifxhome-cy8ckit-062s2-ai.lock"
HEARTBEAT = "PSoC 6 smoke heartbeat"
ANSI = re.compile(r"\x1b\[[0-9;]*m")
RECOVERY_BOOT = re.compile(r"PSoC 6 smoke boot (\d+)")


@dataclass
class Capture:
    """Console lines received after a fresh boot marker."""

    marker: str
    lines: list[str] = field(default_factory=list)

    def values(self, pattern: str) -> list[tuple[float, ...]]:
        regex = re.compile(pattern)
        return [
            tuple(float(group) for group in match.groups())
            for line in self.lines
            if (match := regex.search(line))
        ]

    def count(self, text: str) -> int:
        return sum(text in line for line in self.lines)

    def errors(self) -> list[str]:
        return [line for line in self.lines if line.startswith("[E]")]


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Bench:
    """Program, observe and restore the kit through its KitProg3 probe."""

    def __init__(self, openocd: Path, kitprog_serial: str, baud: int = 115200) -> None:
        self.openocd = openocd.resolve(strict=True)
        if not kitprog_serial.isalnum():
            raise ValueError("Unexpected characters in KitProg3 serial number")
        self.kitprog_serial = kitprog_serial
        self.baud = baud

    @property
    def port(self) -> str:
        ports = [
            p
            for p in list_ports.comports()
            if p.vid == KITPROG3_VID
            and p.pid == KITPROG3_PID
            and p.serial_number == self.kitprog_serial
        ]
        if len(ports) != 1:
            raise RuntimeError(
                f"Expected one KitProg3 {self.kitprog_serial} console, found {len(ports)}"
            )
        return ports[0].device

    def _openocd(self, *commands: str, timeout: float = 120) -> None:
        subprocess.run(
            [
                str(self.openocd),
                "-s",
                str(self.openocd.parent.parent / "scripts"),
                "-f",
                "interface/kitprog3.cfg",
                "-c",
                f"adapter serial {self.kitprog_serial}",
                "-f",
                "target/infineon/cy8cxxa.cfg",
                "-c",
                "gdb_port disabled; tcl_port disabled; telnet_port disabled",
                *(arg for command in commands for arg in ("-c", command)),
            ],
            check=True,
            timeout=timeout,
            capture_output=True,
        )

    def program(self, image: Path) -> None:
        """Program and verify, leaving the target halted."""
        image = image.resolve(strict=True)
        if any(char in str(image) for char in "{}"):
            raise ValueError("Image path must not contain braces")
        self._openocd(
            f"init; reset halt; program {{{image.as_posix()}}} verify; shutdown"
        )

    def reset_run(self) -> None:
        self._openocd("init; reset run; shutdown", timeout=30)

    @contextmanager
    def console(self) -> Iterator[serial.Serial]:
        with serial.Serial(self.port, self.baud, timeout=0.25) as port:
            yield port

    def boot_and_capture(
        self,
        image: Path,
        marker: str | re.Pattern[str],
        timeout: float,
        done: Callable[[Capture], bool],
        boot_timeout: float = 20,
    ) -> Capture:
        """Program the image and capture output after a fresh boot marker.

        The console is drained while the target is halted, so lines emitted by
        earlier firmware cannot satisfy the capture.
        """
        marker_re = re.compile(marker) if isinstance(marker, str) else marker
        self.program(image)
        with self.console() as port:
            time.sleep(0.5)
            port.reset_input_buffer()
            self.reset_run()
            capture: Capture | None = None
            deadline = time.monotonic() + boot_timeout
            while time.monotonic() < deadline:
                line = ANSI.sub(
                    "", port.readline().decode("utf-8", errors="replace")
                ).strip()
                if not line:
                    continue
                if capture is None:
                    if marker_re.search(line):
                        capture = Capture(marker=line)
                        deadline = time.monotonic() + timeout
                    continue
                capture.lines.append(line)
                if done(capture):
                    break
            if capture is None:
                raise AssertionError(f"No fresh boot marker {marker_re.pattern!r}")
            return capture

    def restore(self, recovery_image: Path, heartbeats: int = 3) -> int:
        """Restore the approved recovery image and require fresh heartbeats."""

        def done(capture: Capture) -> bool:
            return capture.count(HEARTBEAT) >= heartbeats

        capture = self.boot_and_capture(recovery_image, RECOVERY_BOOT, 30, done)
        if not done(capture):
            raise AssertionError("Recovery image did not produce fresh heartbeats")
        return int(RECOVERY_BOOT.search(capture.marker)[1])


@contextmanager
def exclusive_bench() -> Iterator[None]:
    """Hold the host-wide bench lock; fail instead of waiting for another user."""
    with FileLock(LOCK_PATH, timeout=0):
        yield
