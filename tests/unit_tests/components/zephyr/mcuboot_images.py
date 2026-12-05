"""Intel HEX images and the CY8C624A MCUboot slot layout for unit tests."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from unittest.mock import patch

PSOC6_SLOT0 = 0x10020000
# Slot 0 and MCUboot's partition on the CY8C624A, as _hex_partitions() reads them
PSOC6_PARTITIONS = ((PSOC6_SLOT0, 0x10104000), (0x10000000, 0x10020000))


def _record(address: int, kind: int, data: bytes) -> str:
    record = bytes([len(data), address >> 8 & 0xFF, address & 0xFF, kind, *data])
    return ":" + (record + bytes([-sum(record) & 0xFF])).hex().upper()


def intel_hex(*chunks: tuple[int, int]) -> str:
    """An Intel HEX file with size bytes at each (address, size)."""
    lines = []
    for address, size in chunks:
        for offset in range(0, size, 16):
            start = address + offset
            lines.append(_record(0, 0x04, (start >> 16).to_bytes(2, "big")))
            lines.append(_record(start & 0xFFFF, 0x00, bytes(min(16, size - offset))))
    lines.append(_record(0, 0x01, b""))
    return "\n".join(lines) + "\n"


@contextmanager
def psoc6_partitions() -> Iterator[None]:
    with patch(
        "esphome.components.zephyr.mcuboot._hex_partitions",
        return_value=PSOC6_PARTITIONS,
    ):
        yield
