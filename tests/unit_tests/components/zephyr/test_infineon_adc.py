"""PSoC 6 SAR ADC devicetree generation in esphome.components.adc.sensor."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from esphome.components.adc.sensor import _psoc6_adc_devicetree
from esphome.components.zephyr import dts_lookup, zephyr_data
from esphome.components.zephyr.const import (
    KEY_DEVICETREE_CHECKS,
    KEY_OVERLAY,
    KEY_ZEPHYR,
)
from esphome.core import CORE, EsphomeError
from tests.unit_tests.components.zephyr.zephyr_state import VARIANTS, empty_zephyr_data

P10_1 = 10 * 8 + 1


def _pinmux(port: int, pin: int, hsiom: int) -> int:
    """DT_CAT1_PINMUX() from ifx_cat1-pinctrl.h."""
    return port | pin << 8 | hsiom << 16


def _conf(*values: int, in_group: bool = False) -> SimpleNamespace:
    props = {"pinmux": SimpleNamespace(val=list(values))}
    if in_group:
        return SimpleNamespace(
            props={}, children={"group1": SimpleNamespace(props=props)}
        )
    return SimpleNamespace(props=props, children={})


def _node(
    labels: list[str], *confs: SimpleNamespace, status: str = "okay", path: str = ""
):
    pinctrls = [SimpleNamespace(conf_nodes=[conf]) for conf in confs]
    return SimpleNamespace(labels=labels, status=status, pinctrls=pinctrls, path=path)


@pytest.fixture
def kit(monkeypatch: pytest.MonkeyPatch) -> None:
    """The cy8ckit_062s2_ai's SCB1 UART on P10.0/P10.1 and console on SCB5."""
    CORE.data[KEY_ZEPHYR] = empty_zephyr_data(variant="CY8C624A")
    CORE.config = {"logger": {"hardware_uart": "UART0"}}
    edt = SimpleNamespace(
        scc_order=[
            _node(
                ["scb1", "uart1"], _conf(_pinmux(10, 0, 18)), _conf(_pinmux(10, 1, 18))
            ),
            _node(["scb5", "uart5"], _conf(_pinmux(5, 0, 18), _pinmux(5, 1, 18))),
            _node(["pdm0"], _conf(_pinmux(10, 4, 21)), status="disabled"),
        ]
    )
    monkeypatch.setattr(dts_lookup, "_get_edt", lambda board: edt)


def test_sarmux_pads_are_port_10() -> None:
    """PASS_SARMUX_PADS0..7 are P10.0..P10.7 in the PDL gpio_psoc6_02_124_bga.h."""
    assert VARIANTS["CY8C624A"].adc1_channel_map == {80 + pin: pin for pin in range(8)}


def test_enabled_pinmux_users_reads_conf_nodes_and_groups(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    edt = SimpleNamespace(
        scc_order=[
            _node(["uart0"], _conf(1, 2)),
            _node(["spi0"], _conf(3, in_group=True)),
            _node(["i2c0"], _conf(4), status="disabled"),
            _node([], _conf(5), path="/soc/pwm@1"),
        ]
    )
    monkeypatch.setattr(dts_lookup, "_get_edt", lambda board: edt)
    assert dts_lookup.get_enabled_pinmux_users("b") == [
        (("uart0",), 1),
        (("uart0",), 2),
        (("spi0",), 3),
        (("/soc/pwm@1",), 5),
    ]


def test_an_unlabeled_board_node_is_disabled_by_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    CORE.data[KEY_ZEPHYR] = empty_zephyr_data(variant="CY8C624A")
    CORE.config = {}
    edt = SimpleNamespace(
        scc_order=[_node([], _conf(_pinmux(10, 1, 18)), path="/soc/uart@1")]
    )
    monkeypatch.setattr(dts_lookup, "_get_edt", lambda board: edt)
    _psoc6_adc_devicetree(P10_1)
    assert '&{/soc/uart@1} { status = "disabled"; };' in zephyr_data()[KEY_OVERLAY][""]


@pytest.mark.usefixtures("kit")
def test_channel_uses_sarmux_input_and_releases_the_board_uart() -> None:
    assert _psoc6_adc_devicetree(P10_1) == 1
    overlay = zephyr_data()[KEY_OVERLAY][""]
    assert '&scb1 { status = "disabled"; };' in overlay
    assert "channel@1 {" in overlay
    assert "zephyr,input-positive = <1>;" in overlay
    assert 'zephyr,reference = "ADC_REF_INTERNAL";' in overlay


@pytest.mark.usefixtures("kit")
def test_free_pad_leaves_board_nodes_alone() -> None:
    assert _psoc6_adc_devicetree(10 * 8 + 4) == 4
    assert "disabled" not in zephyr_data()[KEY_OVERLAY][""]


@pytest.mark.usefixtures("kit")
@pytest.mark.parametrize(
    "config",
    [{"logger": {"hardware_uart": "UART1"}}, {"uart": [{"port": "&uart1"}]}],
)
def test_pad_of_a_configured_uart_is_rejected(config: dict) -> None:
    CORE.config = config
    with pytest.raises(EsphomeError, match="P10.1 is also used by"):
        _psoc6_adc_devicetree(P10_1)


@pytest.mark.usefixtures("kit")
def test_non_sarmux_pin_is_rejected() -> None:
    with pytest.raises(EsphomeError, match="not a valid ADC pin"):
        _psoc6_adc_devicetree(9 * 8 + 6)


@pytest.mark.usefixtures("kit")
def test_microphone_pad_is_rejected_when_the_pdm_microphone_is_configured() -> None:
    CORE.config["microphone"] = [{"platform": "zephyr_dmic", "device": "pdm0"}]
    with pytest.raises(EsphomeError, match="P10.4 is used by 'microphone.zephyr_dmic'"):
        _psoc6_adc_devicetree(10 * 8 + 4)


@pytest.mark.usefixtures("kit")
def test_an_app_overlay_that_reenables_the_released_uart_is_rejected() -> None:
    """`&scb1 { status = "okay"; };` matches the board, but the final
    devicetree applies it after the generated disable."""
    assert _psoc6_adc_devicetree(10 * 8) == 0
    assert '&scb1 { status = "disabled"; };' in zephyr_data()[KEY_OVERLAY][""]
    (check,) = zephyr_data()[KEY_DEVICETREE_CHECKS]
    scb1 = _node(["scb1", "uart1"], _conf(_pinmux(10, 0, 18)))
    check(SimpleNamespace(scc_order=[]))
    with pytest.raises(EsphomeError, match="ADC pin P10.0 is also used by 'scb1'"):
        check(SimpleNamespace(scc_order=[scb1]))
