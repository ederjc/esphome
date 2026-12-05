"""Tests for the CY8C624A variant's MCUboot support."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from esphome import config_validation as cv
from esphome.components.infineon.zephyr_variants import VARIANT_MODULES, cy8c624a
from esphome.components.zephyr import HexValue, zephyr_config_schema
from esphome.components.zephyr.const import (
    BOOTLOADER_MCUBOOT,
    CONF_BOOTLOADER,
    CONF_KCONFIG_OPTIONS,
    KEY_BOOTLOADER,
    KEY_OVERLAY,
    KEY_PRJ_CONF,
    KEY_SYSBUILD_CONF,
    KEY_ZEPHYR,
)
from esphome.const import (
    CONF_ADVANCED,
    CONF_BOARD,
    CONF_FRAMEWORK,
    CONF_OTA,
    KEY_CORE,
    KEY_FRAMEWORK_VERSION,
    KEY_TARGET_PLATFORM,
    PLATFORM_INFINEON,
)
from esphome.core import CORE, EsphomeError
from tests.unit_tests.components.zephyr.zephyr_state import (
    empty_zephyr_data,
    minimal_variant_config,
)

_BOARD = "cy8ckit_062s2_ai"


def _state(tmp_path: Path, bootloader: str) -> None:
    CORE.data[KEY_ZEPHYR] = empty_zephyr_data(variant="CY8C624A", board=_BOARD)
    CORE.data[KEY_ZEPHYR][KEY_BOOTLOADER] = bootloader
    CORE.data[KEY_CORE] = {
        KEY_FRAMEWORK_VERSION: "4.5.0",
        KEY_TARGET_PLATFORM: PLATFORM_INFINEON,
    }
    CORE.config_path = tmp_path / "test.yaml"


def _to_code(
    tmp_path: Path, bootloader: str, ota: bool = True, advanced: dict | None = None
) -> dict[str, Any]:
    _state(tmp_path, bootloader)
    CORE.config = {CONF_OTA: [{}]} if ota else {}
    config = {CONF_BOARD: _BOARD, CONF_FRAMEWORK: {CONF_ADVANCED: advanced or {}}}
    with patch.object(cy8c624a.cg, "add_define"):
        cy8c624a.to_code(config)
    return CORE.data[KEY_ZEPHYR]


def _schema(tmp_path: Path, advanced: dict, kconfig: dict | None = None) -> None:
    CORE.data[KEY_CORE] = {}
    config = minimal_variant_config("CY8C624A", tmp_path)
    config[CONF_FRAMEWORK][CONF_ADVANCED] = advanced
    if kconfig is not None:
        config[CONF_FRAMEWORK][CONF_KCONFIG_OPTIONS] = kconfig
    zephyr_config_schema(config, VARIANT_MODULES, PLATFORM_INFINEON)


def test_logger_accepts_usb_cdc_hardware_uart(tmp_path: Path) -> None:
    from esphome.components.logger import uart_selection

    _state(tmp_path, "none")
    assert uart_selection("USB_CDC") == "USB_CDC"


_MCUBOOT = {CONF_BOOTLOADER: BOOTLOADER_MCUBOOT}
_DEV_KEY = {**_MCUBOOT, cy8c624a.CONF_INSECURE_DEVELOPMENT_KEY: True}


@pytest.mark.parametrize(
    ("advanced", "expected"),
    [({}, ""), (_DEV_KEY, BOOTLOADER_MCUBOOT)],
)
def test_config_schema_makes_mcuboot_opt_in(
    tmp_path: Path, advanced: dict[str, str], expected: str
) -> None:
    _schema(tmp_path, advanced)
    assert CORE.data[KEY_ZEPHYR][KEY_BOOTLOADER] == expected


def test_mcuboot_requires_a_signing_key(tmp_path: Path) -> None:
    with pytest.raises(cv.Invalid, match="MCUboot needs 'signing_key'"):
        _schema(tmp_path, dict(_MCUBOOT))


def test_mcuboot_accepts_a_signing_key(tmp_path: Path) -> None:
    (tmp_path / "signing.pem").write_text("not a key", encoding="utf-8")
    _schema(tmp_path, {**_MCUBOOT, cy8c624a.CONF_SIGNING_KEY: "signing.pem"})
    assert CORE.data[KEY_ZEPHYR][KEY_BOOTLOADER] == BOOTLOADER_MCUBOOT


def test_development_key_opt_in_warns(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _schema(tmp_path, dict(_DEV_KEY))
    assert "anyone can sign firmware" in caplog.text


@pytest.mark.parametrize(
    ("advanced", "kconfig", "match"),
    [
        (
            {**_DEV_KEY, cy8c624a.CONF_SIGNING_KEY: "signing.pem"},
            None,
            "exclude each other",
        ),
        ({cy8c624a.CONF_SIGNING_KEY: "signing.pem"}, None, "requires 'bootloader"),
        ({cy8c624a.CONF_INSECURE_DEVELOPMENT_KEY: True}, None, "requires 'bootloader"),
        (_DEV_KEY, {"SB_CONFIG_BOOT_SIGNATURE_KEY_FILE": "k.pem"}, "instead of"),
        (_DEV_KEY, {"CONFIG_MCUBOOT_SIGNATURE_KEY_FILE": "k.pem"}, "instead of"),
        (_DEV_KEY, {"mcuboot": {"BOOT_SIGNATURE_KEY_FILE": "k.pem"}}, "instead of"),
        (_DEV_KEY, {"MCUBOOT_EXTRA_IMGTOOL_ARGS": "-M58 -kk.pem"}, "another key"),
        (_DEV_KEY, {"MCUBOOT_EXTRA_IMGTOOL_ARGS": "--key=k.pem"}, "another key"),
        (_DEV_KEY, {"MCUBOOT_EXTRA_IMGTOOL_ARGS": "-ck k.pem"}, "another key"),
        (_DEV_KEY, {"MCUBOOT_EXTRA_IMGTOOL_ARGS": "--fix-sig s"}, "another key"),
        (_DEV_KEY, {"MCUBOOT_EXTRA_IMGTOOL_ARGS": "--kye k"}, "Invalid imgtool"),
    ],
)
def test_signing_key_misconfigurations(
    tmp_path: Path, advanced: dict, kconfig: dict | None, match: str
) -> None:
    (tmp_path / "signing.pem").write_text("not a key", encoding="utf-8")
    with pytest.raises(cv.Invalid, match=match):
        _schema(tmp_path, dict(advanced), kconfig)


@pytest.mark.parametrize(
    "kconfig",
    [
        {"MCUBOOT_GENERATE_CONFIRMED_IMAGE": True},
        {"CONFIG_MCUBOOT_GENERATE_CONFIRMED_IMAGE": "y"},
    ],
)
def test_confirmed_images_are_rejected(tmp_path: Path, kconfig: dict) -> None:
    with pytest.raises(cv.Invalid, match="trailer into slot 1"):
        _schema(tmp_path, dict(_DEV_KEY), kconfig)


def test_confirmed_images_may_stay_disabled(tmp_path: Path) -> None:
    _schema(tmp_path, dict(_DEV_KEY), {"MCUBOOT_GENERATE_CONFIRMED_IMAGE": False})


def test_imgtool_args_without_a_key_are_accepted(tmp_path: Path) -> None:
    _schema(tmp_path, dict(_DEV_KEY), {"MCUBOOT_EXTRA_IMGTOOL_ARGS": "-cM58"})


def test_signing_key_reaches_sysbuild(tmp_path: Path) -> None:
    key = tmp_path / "signing.pem"
    data = _to_code(
        tmp_path, BOOTLOADER_MCUBOOT, advanced={cy8c624a.CONF_SIGNING_KEY: key}
    )
    assert data[KEY_SYSBUILD_CONF]["SB_CONFIG_BOOT_SIGNATURE_KEY_FILE"] == (
        key.as_posix(),
        True,
    )


def _key_configs(tmp_path: Path, *keys: str) -> Path:
    for (relpath, symbol), key in zip(cy8c624a._KEY_FILE_CONFIGS, keys, strict=True):
        config = tmp_path / relpath
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(f'CONFIG_X=y\n{symbol}="{key}"\n', encoding="utf-8")
    return tmp_path


def test_check_signing_key_accepts_the_configured_key(tmp_path: Path) -> None:
    build = _key_configs(tmp_path, "/k/signing.pem", "/k/signing.pem", "/k/signing.pem")
    cy8c624a.check_signing_key(build, Path("/k/signing.pem"))


def test_check_signing_key_reports_the_development_key(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    dev = "/mcuboot/root-ec-p256.pem"
    cy8c624a.check_signing_key(_key_configs(tmp_path, dev, dev, dev), None)
    assert f"insecure development key {dev}" in caplog.text


@pytest.mark.parametrize(
    ("keys", "match"),
    [
        (("/k/a.pem", "/k/a.pem", "/k/a.pem"), "not the configured"),
        (("/k/signing.pem", "/k/a.pem", "/k/signing.pem"), "different keys"),
    ],
)
def test_check_signing_key_rejects_another_key(
    tmp_path: Path, keys: tuple[str, ...], match: str
) -> None:
    with pytest.raises(EsphomeError, match=match):
        cy8c624a.check_signing_key(
            _key_configs(tmp_path, *keys), Path("/k/signing.pem")
        )


def test_check_signing_key_needs_every_config(tmp_path: Path) -> None:
    build = _key_configs(tmp_path, "/k/s.pem", "/k/s.pem", "/k/s.pem")
    (build / "mcuboot/zephyr/.config").unlink()
    with pytest.raises(EsphomeError, match="CONFIG_BOOT_SIGNATURE_KEY_FILE"):
        cy8c624a.check_signing_key(build, Path("/k/s.pem"))


def test_post_build_rejects_a_confirmed_image_before_publishing(
    tmp_path: Path,
) -> None:
    _state(tmp_path, BOOTLOADER_MCUBOOT)
    CORE.build_path = tmp_path / "build"
    CORE.config = {PLATFORM_INFINEON: {CONF_FRAMEWORK: {CONF_ADVANCED: dict(_DEV_KEY)}}}
    app_config = CORE.build_path / ".west_build/zephyr/zephyr/.config"
    app_config.parent.mkdir(parents=True)
    app_config.write_text("CONFIG_MCUBOOT_GENERATE_CONFIRMED_IMAGE=y\n")
    with (
        patch.object(cy8c624a, "write_factory_hex") as write_factory_hex,
        pytest.raises(EsphomeError, match="trailer into slot 1"),
    ):
        cy8c624a.post_build(Path("python"), {})
    write_factory_hex.assert_not_called()


def test_without_mcuboot_the_app_owns_the_flash(tmp_path: Path) -> None:
    data = _to_code(tmp_path, "")
    assert "reg = <0x000000 0x1f0000>;" in data[KEY_OVERLAY][""]
    assert "mcuboot" not in data[KEY_OVERLAY]
    assert "SB_CONFIG_BOOTLOADER_MCUBOOT" not in data[KEY_SYSBUILD_CONF]


def test_mcuboot_partitions_both_images_alike(tmp_path: Path) -> None:
    data = _to_code(tmp_path, BOOTLOADER_MCUBOOT)
    app, boot = data[KEY_OVERLAY][""], data[KEY_OVERLAY]["mcuboot"]
    for reg in (
        "reg = <0x000000 0x020000>;",
        "reg = <0x020000 0x0e4000>;",
        "reg = <0x104000 0x0e8000>;",
        "reg = <0x1f0000 0x010000>;",
    ):
        assert reg in app
        assert reg in boot
    assert "zephyr,code-partition = &slot0_partition;" in app
    assert "&slot0_partition" not in boot.split("partitions {")[0]
    assert data[KEY_SYSBUILD_CONF]["SB_CONFIG_BOOTLOADER_MCUBOOT"] == (True, True)
    assert data[KEY_SYSBUILD_CONF]["SB_CONFIG_BOOT_SIGNATURE_TYPE_ECDSA_P256"] == (
        True,
        True,
    )


def test_mcuboot_and_uploader_share_the_logical_geometry(tmp_path: Path) -> None:
    data = _to_code(tmp_path, BOOTLOADER_MCUBOOT)
    boot, app = data[KEY_PRJ_CONF]["mcuboot"], data[KEY_PRJ_CONF][""]
    assert boot["CONFIG_MCUBOOT_LOGICAL_SECTOR_SIZE"][0] == HexValue(0x4000)
    assert boot["CONFIG_BOOT_MAX_IMG_SECTORS_AUTO"][0] is False
    assert boot["CONFIG_BOOT_MAX_IMG_SECTORS"][0] == 58
    assert app["CONFIG_IMG_CUSTOM_SECTOR_SIZE"][0] == 0x4000
    assert app["CONFIG_MCUBOOT_EXTRA_IMGTOOL_ARGS"][0] == "--max-sectors 58"


def test_mcuboot_without_ota_keeps_the_uploader_geometry(tmp_path: Path) -> None:
    """The image manager that confirms the image is built in without ota: too."""
    data = _to_code(tmp_path, BOOTLOADER_MCUBOOT, ota=False)
    assert data[KEY_PRJ_CONF][""]["CONFIG_IMG_CUSTOM_SECTOR_SIZE"][0] == 0x4000
