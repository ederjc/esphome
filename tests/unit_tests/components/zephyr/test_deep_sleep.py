"""Tests for deep_sleep RTC and pin wakeup from Zephyr sys_poweroff()."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from esphome.components.deep_sleep import _zephyr_to_code, validate_pin_number
from esphome.components.zephyr.const import KEY_ZEPHYR
import esphome.config_validation as cv
from esphome.const import CONF_NUMBER, KEY_CORE, KEY_TARGET_PLATFORM, Platform
from esphome.core import CORE
from tests.unit_tests.components.zephyr.zephyr_state import empty_zephyr_data

_LOOKUP = "esphome.components.zephyr.dts_lookup.get_rtc_node_label"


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


def test_deep_sleep_psoc6_wakes_from_poweroff_with_the_rtc() -> None:
    CORE.data[KEY_ZEPHYR] = empty_zephyr_data(variant="CY8C624A")
    with patch(_LOOKUP, return_value=("rtc0", True)):
        _zephyr_to_code()
    assert _prj_conf("POWEROFF") == (True, True)
    assert _prj_conf("RTC") == (True, True)
    assert _prj_conf("RTC_ALARM") == (True, True)
    assert _defined("USE_DEEP_SLEEP_ZEPHYR_RTC_WAKE")


def test_deep_sleep_without_rtc_wake_keeps_the_in_ram_wait() -> None:
    CORE.data[KEY_ZEPHYR] = empty_zephyr_data(variant="NRF54L15")
    with patch(_LOOKUP) as lookup:
        _zephyr_to_code()
    lookup.assert_not_called()
    assert _prj_conf("POWEROFF") == (True, True)
    assert _prj_conf("RTC_ALARM") is None
    assert not _defined("USE_DEEP_SLEEP_ZEPHYR_RTC_WAKE")
