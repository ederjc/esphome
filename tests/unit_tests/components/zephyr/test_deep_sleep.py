"""Tests for deep_sleep RTC and pin wakeup from Zephyr sys_poweroff()."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from esphome.components.deep_sleep import _zephyr_to_code, validate_pin_number
from esphome.components.zephyr.const import KEY_ZEPHYR
import esphome.config_validation as cv
from esphome.const import (
    CONF_NUMBER,
    KEY_CORE,
    KEY_TARGET_PLATFORM,
    Platform,
    Toolchain,
)
from esphome.core import CORE, EsphomeError
from tests.unit_tests.components.zephyr.zephyr_state import empty_zephyr_data

_LOOKUP = "esphome.components.zephyr.dts_lookup.get_rtc_node_label"
_WAKEUP = "esphome.components.zephyr.dts_lookup.get_rtc_wakeup_problem"


def _prj_conf(name: str) -> tuple[bool, bool] | None:
    return CORE.data[KEY_ZEPHYR]["prj_conf"][""].get(f"CONFIG_{name}")


def _use_psoc6() -> None:
    CORE.data[KEY_ZEPHYR] = empty_zephyr_data(variant="CY8C624A")
    CORE.data.setdefault(KEY_CORE, {})[KEY_TARGET_PLATFORM] = Platform.INFINEON


def _defined(name: str) -> bool:
    return any(define.name == name for define in CORE.defines)


def test_deep_sleep_psoc6_accepts_hibernate_wakeup_pins() -> None:
    _use_psoc6()
    for number in (4, 12):  # P0.4, P1.4
        assert validate_pin_number({CONF_NUMBER: number}) == {CONF_NUMBER: number}


def test_deep_sleep_psoc6_rejects_other_wakeup_pins() -> None:
    _use_psoc6()
    # The user button P5.2 cannot wake the chip from Hibernate
    with pytest.raises(cv.Invalid, match=r"GPIO4, P0\.4; GPIO12, P1\.4"):
        validate_pin_number({CONF_NUMBER: 42})


def _define_value(name: str) -> str | None:
    return next(
        (str(define.value) for define in CORE.defines if define.name == name), None
    )


def test_deep_sleep_psoc6_wakes_from_poweroff_with_the_rtc() -> None:
    CORE.data[KEY_ZEPHYR] = empty_zephyr_data(variant="CY8C624A")
    with (
        patch(_LOOKUP, return_value=("rtc0", True)),
        patch(_WAKEUP, return_value=None) as wakeup,
    ):
        _zephyr_to_code()
    wakeup.assert_called_once_with("some_board", "infineon,rtc")
    assert _prj_conf("POWEROFF") == (True, True)
    assert _prj_conf("RTC") == (True, True)
    assert _prj_conf("RTC_ALARM") == (True, True)
    assert _defined("USE_DEEP_SLEEP_ZEPHYR_RTC_WAKE")
    # The firmware's BUILD_ASSERT checks the final devicetree for this compatible
    assert _define_value("DEEP_SLEEP_ZEPHYR_RTC_COMPAT") == "infineon_rtc"


def test_deep_sleep_psoc6_rejects_an_rtc_that_cannot_wake_the_chip() -> None:
    CORE.data[KEY_ZEPHYR] = empty_zephyr_data(variant="CY8C624A")
    with (
        patch(_LOOKUP, return_value=("rtc0", True)),
        patch(_WAKEUP, return_value="'rtc0' lacks the wakeup-source property"),
        pytest.raises(
            EsphomeError,
            match="deep_sleep wakes the chip from power-off with an RTC alarm, "
            "but in the devicetree of board 'some_board' 'rtc0' lacks the "
            "wakeup-source property",
        ),
    ):
        _zephyr_to_code()
    assert not _defined("USE_DEEP_SLEEP_ZEPHYR_RTC_WAKE")


def test_deep_sleep_without_rtc_wake_keeps_the_in_ram_wait() -> None:
    CORE.data[KEY_ZEPHYR] = empty_zephyr_data(variant="NRF54L15")
    with patch(_LOOKUP) as lookup, patch(_WAKEUP) as wakeup:
        _zephyr_to_code()
    lookup.assert_not_called()
    wakeup.assert_not_called()
    assert _prj_conf("POWEROFF") == (True, True)
    assert _prj_conf("RTC_ALARM") is None
    assert not _defined("USE_DEEP_SLEEP_ZEPHYR_RTC_WAKE")


def test_deep_sleep_on_sdk_nrf_has_no_variant_to_read() -> None:
    """nrf52 on sdk-nrf keeps Zephyr data but resolves no variant."""
    CORE.data[KEY_ZEPHYR] = empty_zephyr_data()
    CORE.toolchain = Toolchain.SDK_NRF
    with patch(_LOOKUP) as lookup, patch(_WAKEUP) as wakeup:
        _zephyr_to_code()
    lookup.assert_not_called()
    wakeup.assert_not_called()
    assert _prj_conf("POWEROFF") == (True, True)
    assert not _defined("USE_DEEP_SLEEP_ZEPHYR_RTC_WAKE")


def test_deep_sleep_psoc6_defers_the_rtc_check_to_a_user_overlay() -> None:
    """framework: overlays: app: may add wakeup-source; the BUILD_ASSERT decides."""
    CORE.data[KEY_ZEPHYR] = empty_zephyr_data(variant="CY8C624A", user_app_overlay=True)
    with (
        patch(_LOOKUP, return_value=("rtc0", True)),
        patch(_WAKEUP, return_value="'rtc0' lacks the wakeup-source property"),
    ):
        _zephyr_to_code()
    assert _prj_conf("RTC_ALARM") == (True, True)
    assert _defined("USE_DEEP_SLEEP_ZEPHYR_RTC_WAKE")
    assert _define_value("DEEP_SLEEP_ZEPHYR_RTC_COMPAT") == "infineon_rtc"


def test_deep_sleep_psoc6_defers_a_missing_rtc_to_a_user_overlay() -> None:
    CORE.data[KEY_ZEPHYR] = empty_zephyr_data(variant="CY8C624A", user_app_overlay=True)
    with (
        patch(_LOOKUP, return_value=(None, False)),
        patch(_WAKEUP, return_value="the devicetree describes no real-time clock"),
    ):
        _zephyr_to_code()
    # Nothing to enable: the user's overlay has to provide the rtc alias
    assert "rtc" not in "".join(CORE.data[KEY_ZEPHYR]["overlay"].values())
    assert CORE.data[KEY_ZEPHYR]["rtc_label"] == ""
    assert _defined("USE_DEEP_SLEEP_ZEPHYR_RTC_WAKE")
