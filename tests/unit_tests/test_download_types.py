"""Platform get_download_types contract for never-built configs.

Wizard-written and upload/logs-fallback sidecars record no
firmware_bin_path; the download panel must get an empty list for them,
not entries pointing at files that were never built.
"""

from __future__ import annotations

import hashlib
from importlib import import_module
import json
from pathlib import Path
from typing import Any

import pytest

from esphome.components.zephyr.mcuboot import VALIDATED_IMAGES
from esphome.storage_json import StorageJSON

PLATFORMS = [
    "esp32",
    "esp8266",
    "rp2",
    "libretiny",
    "nrf52",
    "host",
    "nrf",
    "nxp",
    "renesas",
    "silabs",
    "stm32",
]


def _download_types(platform: str, storage: StorageJSON) -> list[dict[str, Any]]:
    return import_module(f"esphome.components.{platform}").get_download_types(storage)


def _wizard_storage() -> StorageJSON:
    return StorageJSON.from_wizard(
        name="test_device",
        friendly_name="Test Device",
        address="test_device.local",
        platform="ESP32",
    )


@pytest.mark.parametrize("platform", PLATFORMS)
def test_no_firmware_path_yields_no_downloads(platform: str) -> None:
    """No recorded firmware path means nothing was built; no downloads."""
    assert _download_types(platform, _wizard_storage()) == []


@pytest.mark.parametrize("platform", PLATFORMS)
def test_recorded_firmware_path_yields_downloads(platform: str, tmp_path: Path) -> None:
    """With a firmware path recorded, every platform offers entries in
    the documented title/description/file/download shape."""
    storage = _wizard_storage()
    storage.firmware_bin_path = tmp_path / "firmware.bin"

    types = _download_types(platform, storage)

    assert types
    assert all(
        {"title", "description", "file", "download"} <= entry.keys() for entry in types
    )


def test_esp32_skip_bootloader_tree_offers_no_factory_entry(tmp_path: Path) -> None:
    """A --skip-bootloader tree has no factory image; do not offer one.

    An unreadable tree (PlatformIO, capability probes passing a bare
    path) reads as a full build and keeps the entry.
    """
    from esphome.espidf.toolchain import SKIP_BOOTLOADER_DEFINE

    storage = _wizard_storage()
    storage.firmware_bin_path = tmp_path / "firmware.bin"

    files = [entry["file"] for entry in _download_types("esp32", storage)]
    assert files == ["firmware.factory.bin", "firmware.ota.bin"]

    cache = tmp_path / "CMakeCache.txt"
    cache.write_text(f"{SKIP_BOOTLOADER_DEFINE}:UNINITIALIZED=1\n")
    files = [entry["file"] for entry in _download_types("esp32", storage)]
    assert files == ["firmware.ota.bin"]

    # A capability probe passes the path as a plain string.
    storage.firmware_bin_path = str(tmp_path / "firmware.bin")
    files = [entry["file"] for entry in _download_types("esp32", storage)]
    assert files == ["firmware.ota.bin"]

    cache.write_text(f"{SKIP_BOOTLOADER_DEFINE}:UNINITIALIZED=0\n")
    files = [entry["file"] for entry in _download_types("esp32", storage)]
    assert files == ["firmware.factory.bin", "firmware.ota.bin"]


def _nrf52_files(tmp_path: Path, *built: str) -> list[str]:
    """The files nrf52 offers for a build directory holding *built*."""
    (tmp_path / "zephyr").mkdir()
    for name in built:
        (tmp_path / name).touch()
    storage = _wizard_storage()
    storage.firmware_bin_path = tmp_path / "firmware.bin"
    return [entry["file"] for entry in _download_types("nrf52", storage)]


@pytest.mark.parametrize(
    ("built", "expected"),
    [
        # Adafruit bootloader with the mcumgr OTA: MCUboot is chained behind it.
        (
            ["zephyr/zephyr.uf2", "firmware.zip", "zephyr/app_update.bin"],
            ["zephyr/zephyr.uf2", "firmware.zip", "zephyr/app_update.bin"],
        ),
        (["zephyr/zephyr.uf2", "firmware.zip"], ["zephyr/zephyr.uf2", "firmware.zip"]),
        # The DFU package is offered only when the build made one
        (["zephyr/zephyr.uf2"], ["zephyr/zephyr.uf2"]),
        (
            ["zephyr/merged.hex", "zephyr/app_update.bin"],
            ["zephyr/merged.hex", "zephyr/app_update.bin"],
        ),
        (["zephyr/merged.hex"], ["zephyr/merged.hex"]),
        # The dongle's Open DFU bootloader has no UF2 family, so its DFU package rides beside the HEX
        (["zephyr/merged.hex", "firmware.zip"], ["zephyr/merged.hex", "firmware.zip"]),
        ([], ["zephyr/zephyr.hex"]),
    ],
)
def test_nrf52_offers_the_mcumgr_image_whenever_it_was_built(
    tmp_path: Path, built: list[str], expected: list[str]
) -> None:
    """The mcumgr update image is offered beside a UF2 as well as beside a HEX."""
    assert _nrf52_files(tmp_path, *built) == expected


def _zephyr_files(
    tmp_path: Path,
    *built: str,
    platform: str = "nrf",
    framework: str | None = None,
    config: str | None = None,
    record: dict[str, str] | None = None,
) -> list[str]:
    """The files a Zephyr RTOS platform offers for a build holding *built*, and
    the app's .config if given.

    The build's validation record lists *record* (name: SHA-256), or by default
    every signed image and factory HEX built, as a build that passed its checks.
    """
    app_dir = tmp_path / ".west_build" / "zephyr" / "zephyr"
    app_dir.mkdir(parents=True)
    if config is not None:
        (app_dir / ".config").write_text(config)
    for name in built:
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(name)
    if record is None:
        record = {
            path.name: _sha256(path)
            for path in app_dir.glob("zephyr.*.*")
            if path.name.startswith(("zephyr.signed.", "zephyr.factory."))
        }
    (app_dir / VALIDATED_IMAGES).write_text(json.dumps(record))
    storage = _wizard_storage()
    storage.firmware_bin_path = app_dir / "zephyr.signed.bin"
    storage.framework = framework
    return [entry["file"] for entry in _download_types(platform, storage)]


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


APP = ".west_build/zephyr/zephyr/"


@pytest.mark.parametrize(
    ("built", "expected"),
    [
        # RP2040/RP2350 with MCUboot: its UF2 holds the unsigned app
        (
            [f"{APP}zephyr.uf2", f"{APP}zephyr.hex", f"{APP}zephyr.signed.bin"],
            ["zephyr.signed.bin"],
        ),
        # MCUboot rejects the unsigned app HEX; offer MCUboot with the signed app
        (
            [
                f"{APP}zephyr.hex",
                f"{APP}zephyr.signed.hex",
                f"{APP}zephyr.factory.hex",
                f"{APP}zephyr.signed.bin",
            ],
            ["zephyr.factory.hex", "zephyr.signed.bin"],
        ),
        # or, without a factory HEX, the signed app for a device that has MCUboot
        (
            [f"{APP}zephyr.hex", f"{APP}zephyr.signed.hex", f"{APP}zephyr.signed.bin"],
            ["zephyr.signed.hex", "zephyr.signed.bin"],
        ),
        ([f"{APP}zephyr.hex", f"{APP}zephyr.signed.bin"], ["zephyr.signed.bin"]),
        # nRF52 with an Adafruit bootloader: its serial DFU package sits in the build directory
        (
            [f"{APP}zephyr.uf2", "firmware.zip"],
            ["zephyr.uf2", "../../../firmware.zip"],
        ),
        # No MCUboot, so no app update image
        ([f"{APP}zephyr.hex"], ["zephyr.hex"]),
    ],
)
def test_zephyr_toolchain_offers_what_the_build_made(
    tmp_path: Path, built: list[str], expected: list[str]
) -> None:
    assert _zephyr_files(tmp_path, *built) == expected


MCUBOOT_CONFIG = "CONFIG_BOOTLOADER_MCUBOOT=y\n"


@pytest.mark.parametrize(
    ("built", "config", "expected"),
    [
        # An MCUboot build whose checks failed and deleted its signed images
        ([f"{APP}zephyr.hex"], MCUBOOT_CONFIG, []),
        (
            [f"{APP}zephyr.hex"],
            "# CONFIG_BOOTLOADER_MCUBOOT is not set\n",
            ["zephyr.hex"],
        ),
        # Without a .config, a sysbuild MCUboot image marks an MCUboot build
        ([f"{APP}zephyr.hex", ".west_build/mcuboot/zephyr.hex"], None, []),
        ([f"{APP}zephyr.hex", f"{APP}zephyr.signed.hex"], None, ["zephyr.signed.hex"]),
    ],
)
def test_zephyr_never_offers_the_unsigned_hex_of_an_mcuboot_build(
    tmp_path: Path, built: list[str], config: str | None, expected: list[str]
) -> None:
    assert _zephyr_files(tmp_path, *built, config=config) == expected


MCUBOOT_IMAGES = [
    f"{APP}zephyr.hex",
    f"{APP}zephyr.signed.hex",
    f"{APP}zephyr.factory.hex",
    f"{APP}zephyr.signed.bin",
]


def _digest(name: str) -> str:
    """The SHA-256 of an image _zephyr_files builds."""
    return hashlib.sha256(f"{APP}{name}".encode()).hexdigest()


@pytest.mark.parametrize(
    ("record", "expected"),
    [
        # A build interrupted after signing, before its checks recorded anything
        ({}, []),
        # Images changed since the checks, or recorded with another digest
        (
            {
                "zephyr.factory.hex": "0" * 64,
                "zephyr.signed.hex": _digest("zephyr.signed.hex"),
                "zephyr.signed.bin": _sha256(Path(__file__)),
            },
            ["zephyr.signed.hex"],
        ),
        (
            {
                "zephyr.factory.hex": _digest("zephyr.factory.hex"),
                "zephyr.signed.bin": _digest("zephyr.signed.bin"),
            },
            ["zephyr.factory.hex", "zephyr.signed.bin"],
        ),
    ],
)
def test_zephyr_offers_only_validated_mcuboot_images(
    tmp_path: Path, record: dict[str, str], expected: list[str]
) -> None:
    """As flashing and OTA, the downloads of an MCUboot build need the build's
    validation record to list each image with its current digest."""
    files = _zephyr_files(
        tmp_path, *MCUBOOT_IMAGES, config=MCUBOOT_CONFIG, record=record
    )
    assert files == expected


@pytest.mark.parametrize("extra", [f"{APP}zephyr.uf2", "firmware.zip"])
@pytest.mark.parametrize(
    "record",
    [pytest.param(None, id="validated"), pytest.param({}, id="unvalidated")],
)
def test_zephyr_never_offers_the_uf2_or_dfu_package_of_an_mcuboot_build(
    tmp_path: Path, extra: str, record: dict[str, str] | None
) -> None:
    """Both hold the unsigned app, which MCUboot does not boot, so neither is
    offered (let alone recommended) beside or instead of the signed images."""
    files = _zephyr_files(
        tmp_path, *MCUBOOT_IMAGES, extra, config=MCUBOOT_CONFIG, record=record
    )
    assert files == (
        ["zephyr.factory.hex", "zephyr.signed.bin"] if record is None else []
    )


@pytest.mark.parametrize(
    ("built", "expected"),
    [
        ([f"{APP}zephyr.uf2", f"{APP}zephyr.hex"], ["zephyr.uf2"]),
        (
            [f"{APP}zephyr.hex", "firmware.zip"],
            ["zephyr.hex", "../../../firmware.zip"],
        ),
    ],
)
def test_zephyr_offers_the_uf2_and_dfu_package_without_mcuboot(
    tmp_path: Path, built: list[str], expected: list[str]
) -> None:
    config = "# CONFIG_BOOTLOADER_MCUBOOT is not set\n"
    assert _zephyr_files(tmp_path, *built, config=config) == expected


def test_zephyr_offers_no_mcuboot_images_without_a_record(tmp_path: Path) -> None:
    _zephyr_files(tmp_path, *MCUBOOT_IMAGES, config=MCUBOOT_CONFIG)
    (tmp_path / APP / VALIDATED_IMAGES).unlink()
    storage = _wizard_storage()
    storage.firmware_bin_path = tmp_path / APP / "zephyr.signed.bin"
    assert _download_types("nrf", storage) == []


@pytest.mark.parametrize(
    ("platform", "expected"),
    [
        # ESP32 Zephyr builds make no HEX file
        ("esp32", ["zephyr.signed.bin"]),
        ("rp2", ["zephyr.signed.hex", "zephyr.signed.bin"]),
    ],
)
def test_zephyr_builds_on_esp32_and_rp2_use_the_zephyr_list(
    tmp_path: Path, platform: str, expected: list[str]
) -> None:
    files = _zephyr_files(
        tmp_path,
        f"{APP}zephyr.signed.hex",
        f"{APP}zephyr.signed.bin",
        platform=platform,
        framework="zephyr",
    )
    assert files == expected
