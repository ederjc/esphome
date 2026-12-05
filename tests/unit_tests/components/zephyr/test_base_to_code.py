"""The shared zephyr_to_code sets only what every Zephyr chip can take."""

import asyncio
from unittest.mock import patch

import pytest

from esphome.components.zephyr import (
    _mcuboot_confirmation_to_code,
    zephyr_data,
    zephyr_set_core_data,
    zephyr_to_code,
)
from esphome.components.zephyr.const import (
    BOOTLOADER_MCUBOOT,
    KEY_BOOTLOADER,
    KEY_PRJ_CONF,
    KEY_SYSBUILD_CONF,
    KEY_ZEPHYR,
)
from esphome.const import CONF_BOARD, CONF_DISABLED, CONF_SAFE_MODE
from esphome.core import CORE
from tests.unit_tests.components.zephyr.zephyr_state import empty_zephyr_data


def test_shared_base_leaves_fpu_and_entropy_to_the_platform() -> None:
    """Chips without an FPU or an RNG build on the shared base too."""
    CORE.config = {}
    zephyr_set_core_data({CONF_BOARD: "xiao_ble", KEY_BOOTLOADER: BOOTLOADER_MCUBOOT})

    zephyr_to_code({})

    prj_conf = zephyr_data()[KEY_PRJ_CONF][""]
    assert "CONFIG_FPU" not in prj_conf
    assert "CONFIG_ENTROPY_GENERATOR" not in prj_conf


@pytest.mark.parametrize(
    ("sysbuild", "safe_mode", "defines"),
    [
        # MCUboot without ota: still needs the image confirmed, at boot or by safe_mode
        ({"SB_CONFIG_BOOTLOADER_MCUBOOT": (True, True)}, None, ["USE_ZEPHYR_MCUBOOT"]),
        (
            {"SB_CONFIG_BOOTLOADER_MCUBOOT": (True, True)},
            {CONF_DISABLED: False},
            ["USE_ZEPHYR_MCUBOOT", "USE_OTA_ROLLBACK"],
        ),
        (
            {"SB_CONFIG_BOOTLOADER_MCUBOOT": (True, True)},
            {CONF_DISABLED: True},
            ["USE_ZEPHYR_MCUBOOT"],
        ),
        # Nothing reverts a single-slot image or an image without MCUboot
        (
            {
                "SB_CONFIG_BOOTLOADER_MCUBOOT": (True, True),
                "SB_CONFIG_MCUBOOT_MODE_SINGLE_APP": (True, True),
            },
            {CONF_DISABLED: False},
            [],
        ),
        ({}, {CONF_DISABLED: False}, []),
    ],
)
def test_mcuboot_images_are_confirmed_without_ota(
    sysbuild: dict, safe_mode: dict | None, defines: list[str]
) -> None:
    CORE.config = {} if safe_mode is None else {CONF_SAFE_MODE: safe_mode}
    CORE.data[KEY_ZEPHYR] = empty_zephyr_data(variant="CY8C624A")
    zephyr_data()[KEY_SYSBUILD_CONF].update(sysbuild)

    with patch("esphome.codegen.add_define") as add_define:
        asyncio.run(_mcuboot_confirmation_to_code())

    assert [c.args[0] for c in add_define.call_args_list] == defines
    prj_conf = zephyr_data()[KEY_PRJ_CONF].get("", {})
    assert ("CONFIG_IMG_MANAGER" in prj_conf) is bool(defines)
