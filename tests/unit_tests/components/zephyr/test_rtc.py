"""Tests for zephyr_require_rtc()."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from esphome.components.zephyr import zephyr_require_rtc
from esphome.components.zephyr.const import KEY_OVERLAY, KEY_ZEPHYR
from esphome.core import CORE, EsphomeError
from tests.unit_tests.components.zephyr.zephyr_state import empty_zephyr_data

_LOOKUP = "esphome.components.zephyr.dts_lookup.get_rtc_node_label"


def _prj_conf(name: str) -> tuple[bool, bool] | None:
    return CORE.data[KEY_ZEPHYR]["prj_conf"][""].get(f"CONFIG_{name}")


def _overlay() -> str:
    return CORE.data[KEY_ZEPHYR][KEY_OVERLAY].get("", "")


def test_zephyr_require_rtc_enables_and_aliases_a_disabled_rtc() -> None:
    CORE.data[KEY_ZEPHYR] = empty_zephyr_data(variant="CY8C624A")
    with patch(_LOOKUP, return_value=("rtc0", False)) as lookup:
        zephyr_require_rtc("zephyr_rtc")
        zephyr_require_rtc("deep_sleep")
    # The second caller reuses the first lookup and adds no second overlay
    lookup.assert_called_once()
    assert _overlay().count('&rtc0 { status = "okay"; };') == 1
    assert "aliases { rtc = &rtc0; };" in _overlay()
    assert _prj_conf("RTC") == (True, True)


def test_zephyr_require_rtc_keeps_a_working_board_rtc() -> None:
    CORE.data[KEY_ZEPHYR] = empty_zephyr_data(variant="CY8C624A")
    with patch(_LOOKUP, return_value=("rtc0", True)):
        zephyr_require_rtc("zephyr_rtc")
    assert _overlay() == ""
    assert _prj_conf("RTC") == (True, True)


def test_zephyr_require_rtc_raises_without_an_rtc() -> None:
    CORE.data[KEY_ZEPHYR] = empty_zephyr_data(variant="CY8C624A")
    with (
        patch(_LOOKUP, return_value=(None, False)),
        pytest.raises(EsphomeError, match="zephyr_rtc needs a real-time clock"),
    ):
        zephyr_require_rtc("zephyr_rtc")
