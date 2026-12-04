"""KitProg3 bench access for CY8CKIT-062S2-AI hardware-in-the-loop tests."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
import hashlib
import os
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
# A fixed path so that every runner on the host (this suite and hardware_smoke.py) shares one lock
LOCK_PATH = (
    Path("/tmp") if os.name == "posix" else Path(gettempdir())
) / "ifxhome-cy8ckit-062s2-ai.lock"
HEARTBEAT = "PSoC 6 smoke heartbeat"
ANSI = re.compile(r"\x1b\[[0-9;]*m")
RECOVERY_BOOT = re.compile(r"PSoC 6 smoke boot (\d+)")
ZEPHYR_BOOT = "Booting Zephyr OS"
MAX_LINE = 4096

# Application slot of the ESPHome Zephyr layout; settings live in `storage` above it
APP_START = 0x10000000
STORAGE_START = 0x101F0000
FLASH_ROW = 0x200


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def hex_extent(image: Path) -> tuple[int, int]:
    """Return [start, end) of an Intel HEX image, which must lie in the app slot."""
    base = 0
    start, end = None, 0
    for record in image.read_text(encoding="ascii").split():
        count = int(record[1:3], 16)
        kind = int(record[7:9], 16)
        if kind == 0:
            address = base + int(record[3:7], 16)
            start = address if start is None else min(start, address)
            end = max(end, address + count)
        elif kind == 2:
            base = int(record[9:13], 16) << 4
        elif kind == 4:
            base = int(record[9:13], 16) << 16
    if start is None or start < APP_START or end > STORAGE_START:
        raise ValueError(f"{image} is not confined to the application slot")
    return start, end


def _align_up(address: int) -> int:
    return (address + FLASH_ROW - 1) // FLASH_ROW * FLASH_ROW


class RebootError(AssertionError):
    """The target restarted while output was being captured."""


@dataclass
class Capture:
    """Console lines received after a fresh boot marker, all from that one boot."""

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


class _LineReader:
    """Bounded line reader that never blocks past the caller's deadline."""

    def __init__(self, port: serial.Serial) -> None:
        self.port = port
        self.buffer = bytearray()

    def readline(self, deadline: float) -> str | None:
        while True:
            newline = self.buffer.find(b"\n", 0, MAX_LINE)
            if newline >= 0 or len(self.buffer) >= MAX_LINE:
                cut = newline + 1 if newline >= 0 else MAX_LINE
                raw = bytes(self.buffer[:cut])
                del self.buffer[:cut]
                return ANSI.sub("", raw.decode("utf-8", errors="replace")).strip()
            if time.monotonic() >= deadline:
                return None
            self.buffer += self.port.read(max(1, min(self.port.in_waiting, MAX_LINE)))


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

    @staticmethod
    def _image_arg(image: Path) -> str:
        if any(char in str(image) for char in "{}"):
            raise ValueError("Image path must not contain braces")
        return f"{{{image.as_posix()}}}"

    def program(self, image: Path) -> None:
        """Program and verify, leaving the target halted."""
        image = image.resolve(strict=True)
        hex_extent(image)
        self._openocd(
            f"init; reset halt; program {self._image_arg(image)} verify; shutdown"
        )

    def program_recovery(self, image: Path) -> tuple[int, int]:
        """Program the recovery image after erasing the rest of the application slot.

        Erasing up to the settings partition removes code that this or any
        earlier test image left beyond the recovery image. Returns the erased range.
        """
        image = image.resolve(strict=True)
        _, end = hex_extent(image)
        tail = (_align_up(end), STORAGE_START)
        self._openocd(
            f"init; reset halt; flash erase_address {tail[0]:#x} {tail[1] - tail[0]:#x}; "
            f"program {self._image_arg(image)} verify; shutdown"
        )
        return tail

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
        programmer: Callable[[Path], None] | None = None,
    ) -> Capture:
        """Program the image and capture output from one fresh boot.

        The console is opened before programming and drained while the target is
        halted, so earlier firmware cannot satisfy the capture. A second boot
        marker or Zephyr banner after the first marker fails the capture.
        """
        marker_re = re.compile(marker) if isinstance(marker, str) else marker
        with self.console() as port:
            (programmer or self.program)(image)
            time.sleep(0.5)
            port.reset_input_buffer()
            self.reset_run()
            reader = _LineReader(port)
            capture: Capture | None = None
            deadline = time.monotonic() + boot_timeout
            while (line := reader.readline(deadline)) is not None:
                if not line:
                    continue
                if capture is None:
                    if marker_re.search(line):
                        capture = Capture(marker=line)
                        deadline = time.monotonic() + timeout
                    continue
                if marker_re.search(line) or ZEPHYR_BOOT in line:
                    raise RebootError(f"Target rebooted during capture: {line!r}")
                capture.lines.append(line)
                if done(capture):
                    break
            if capture is None:
                raise AssertionError(f"No fresh boot marker {marker_re.pattern!r}")
            return capture

    def restore(self, recovery_image: Path, heartbeats: int = 3) -> dict[str, object]:
        """Restore the approved recovery image and require fresh heartbeats.

        On any failure the recovery image is still programmed, if possible, and
        the target is left running before the error is raised.
        """

        def done(capture: Capture) -> bool:
            return capture.count(HEARTBEAT) >= heartbeats

        erased: tuple[int, int] | None = None

        def programmer(image: Path) -> None:
            nonlocal erased
            erased = self.program_recovery(image)

        try:
            capture = self.boot_and_capture(
                recovery_image, RECOVERY_BOOT, 30, done, programmer=programmer
            )
        except Exception:
            if erased is None:
                with suppress(Exception):
                    self.program_recovery(recovery_image)
            with suppress(Exception):
                self.reset_run()
            raise
        if not done(capture):
            raise AssertionError("Recovery image did not produce fresh heartbeats")
        return {
            "boot": int(RECOVERY_BOOT.search(capture.marker)[1]),
            "erased": f"{erased[0]:#x}-{erased[1]:#x}",
        }


@contextmanager
def exclusive_bench() -> Iterator[None]:
    """Hold the host-wide bench lock; fail instead of waiting for another user."""
    with FileLock(LOCK_PATH, timeout=0, fallback_to_soft=False):
        yield
