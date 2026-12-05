"""zephyr_ble_tracker validation/codegen and the CY8C624A Bluetooth wiring."""

from __future__ import annotations

import pytest

from esphome.components.const import CONF_SCAN_PARAMETERS
from esphome.components.infineon.zephyr_variants import cy8c624a, infineon_psoc6_family
from esphome.components.zephyr import zephyr_data
from esphome.components.zephyr.const import (
    KEY_BOARD,
    KEY_OVERLAY,
    KEY_PRJ_CONF,
    KEY_ZEPHYR,
)
from esphome.components.zephyr_ble_tracker import (
    SCAN_PARAMETERS_SCHEMA,
    _validate_variant,
    to_code,
)
import esphome.config_validation as cv
from esphome.const import CONF_BOARD, CONF_ID
from esphome.core import CORE, ID
from esphome.cpp_generator import MockObj

from .zephyr_state import VARIANTS, empty_zephyr_data

_AI_KIT = infineon_psoc6_family.AI_KIT_BOARD
_BT_BLOBS = cy8c624a.VARIANT.transport_blobs["ble"]


def _use_variant(variant: str, board: str = _AI_KIT) -> None:
    CORE.data[KEY_ZEPHYR] = empty_zephyr_data(variant, **{KEY_BOARD: board})


def test_rejects_a_variant_without_a_bluetooth_controller() -> None:
    variant = next(name for name, v in VARIANTS.items() if "ble" not in v.transports)
    _use_variant(variant)
    with pytest.raises(cv.Invalid, match=f"not supported on '{variant}'"):
        _validate_variant({})


def test_cy8c624a_accepts_only_the_ai_kit() -> None:
    _use_variant("CY8C624A")
    assert _validate_variant({}) == {}

    _use_variant("CY8C624A", board="cy8cproto_062_4343w")
    with pytest.raises(cv.Invalid, match="Bluetooth is only supported"):
        _validate_variant({})


def _prj_conf() -> dict[str, tuple[object, bool]]:
    return zephyr_data()[KEY_PRJ_CONF].get("", {})


def _overlay() -> str:
    return zephyr_data()[KEY_OVERLAY].get("", "")


@pytest.mark.parametrize(
    ("components", "bluetooth"),
    [
        ({}, False),
        ({"wifi": {}}, False),
        ({"zephyr_ble_tracker": {}}, True),
        ({"zephyr_ble_server": {}}, True),
        ({"wifi": {}, "zephyr_ble_tracker": {}}, True),
    ],
)
def test_cy8c624a_wires_the_bluetooth_controller_only_when_used(
    components: dict[str, dict], bluetooth: bool
) -> None:
    _use_variant("CY8C624A")
    CORE.config = components

    cy8c624a.to_code({CONF_BOARD: _AI_KIT})

    overlay = _overlay()
    assert ("zephyr,bt-hci = &bt_hci_uart;" in overlay) is bluetooth
    assert (_BT_BLOBS in zephyr_data()["blobs"]) is bluetooth
    if bluetooth:
        # BT_REG_ON is P3.4 (BSP design.modus, CYBSP_BT_POWER).
        assert "bt-reg-on-gpios = <&gpio_prt3 4 GPIO_ACTIVE_HIGH>;" in overlay
        assert _prj_conf()["CONFIG_CYW43439_MURATA_1YN"] == (True, True)
    # Wi-Fi keeps its own wiring when Bluetooth joins it.
    assert ("airoc_wifi: airoc-wifi" in overlay) is ("wifi" in components)


def test_cy8c624a_bluetooth_firmware_is_the_murata_1yn_patch() -> None:
    module, pattern, _ = _BT_BLOBS
    assert module == "hal_infineon"
    assert pattern.endswith("COMPONENT_43439/COMPONENT_MURATA-1YN/bt_firmware\\.hcd$")


@pytest.mark.asyncio
async def test_to_code_enables_the_observer_and_programs_the_scan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _use_variant("CY8C624A")
    added: list[str] = []
    monkeypatch.setattr("esphome.codegen.add", lambda expr: added.append(str(expr)))
    monkeypatch.setattr(
        "esphome.codegen.new_Pvariable",
        lambda id_, *args: MockObj(id_.id, "->"),
    )

    async def _register(var, config) -> None:
        return None

    monkeypatch.setattr("esphome.codegen.register_component", _register)
    config = {
        CONF_ID: ID("tracker", is_declaration=True),
        CONF_SCAN_PARAMETERS: SCAN_PARAMETERS_SCHEMA({}),
    }

    await to_code(config)

    assert _prj_conf()["CONFIG_BT"] == (True, True)
    assert _prj_conf()["CONFIG_BT_OBSERVER"] == (True, True)
    # 100 ms / 30 ms defaults, in 0.625 ms controller units.
    assert "tracker->set_scan_interval(160)" in added
    assert "tracker->set_scan_window(48)" in added
    assert "tracker->set_scan_active(true)" in added
    assert "tracker->set_configured_continuous(true)" in added
