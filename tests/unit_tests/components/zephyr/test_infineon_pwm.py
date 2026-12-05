"""PSOC 6 TCPWM allocation and devicetree generation in esphome.components.zephyr_pwm."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from esphome.components import zephyr
from esphome.components.zephyr import (
    copy_files,
    dts_lookup,
    zephyr_add_overlay,
    zephyr_add_overlay_builder,
    zephyr_data,
)
from esphome.components.zephyr.const import KEY_OVERLAY, KEY_ZEPHYR
from esphome.components.zephyr.variants import PWMPinRoute
from esphome.components.zephyr_pwm.output import (
    _get_data,
    _overlay_pwm,
    _overlay_pwm_psoc6,
    _psoc6_allocate,
    _psoc6_allocate_for_board,
    _psoc6_claim_pin,
    _psoc6_clock_div_range,
    _psoc6_free_dividers,
    _psoc6_output_label,
    _psoc6_unused_dividers,
)
import esphome.config_validation as cv
from esphome.const import (
    CONF_FREQUENCY,
    CONF_NUMBER,
    CONF_PIN,
    KEY_CORE,
    KEY_TARGET_FRAMEWORK,
    KEY_TARGET_PLATFORM,
)
from esphome.core import CORE, EsphomeError
from tests.unit_tests.components.zephyr.zephyr_state import VARIANTS, empty_zephyr_data

VARIANT = VARIANTS["CY8C624A"]
LABELS = VARIANT.pwm_node_labels
P9_6 = 9 * 8 + 6
P9_7 = 9 * 8 + 7
P10_1 = 10 * 8 + 1
P10_4 = 10 * 8 + 4
P10_5 = 10 * 8 + 5
P6_0 = 6 * 8 + 0
P2_5 = 2 * 8 + 5
P0_2 = 0 * 8 + 2
P12_2 = 12 * 8 + 2
DIVIDERS = list(VARIANT.pwm_clock_dividers)


def _pins(*pins: int, frequency: float = 1000.0) -> list[dict]:
    return [{CONF_PIN: {CONF_NUMBER: pin}, CONF_FREQUENCY: frequency} for pin in pins]


def _allocate_conf(conf: list[dict], dividers: list[str] = DIVIDERS):
    blocks, routes, clocks = _psoc6_allocate(conf, dividers)
    _get_data().pwm_blocks = blocks
    _get_data().pin_routes = routes
    _get_data().block_clocks = clocks
    return blocks, routes


def _allocate(*pins: int, frequency: float = 1000.0):
    return _allocate_conf(_pins(*pins, frequency=frequency))


@pytest.fixture(autouse=True)
def cy8c624a() -> None:
    CORE.data[KEY_ZEPHYR] = empty_zephyr_data(variant="CY8C624A")


def test_routes_follow_the_pdl_pin_table() -> None:
    """gpio_psoc6_02_124_bga.h: P9_6_TCPWM0_LINE0, P9_6_TCPWM1_LINE1 and
    P5_3_TCPWM0_LINE_COMPL5, P5_3_TCPWM1_LINE_COMPL5."""
    assert VARIANT.pwm_pin_routes[P9_6] == (
        PWMPinRoute(block=0, function="HSIOM_SEL_ACT_0"),
        PWMPinRoute(block=8 + 1, function="HSIOM_SEL_ACT_1"),
    )
    assert VARIANT.pwm_pin_routes[5 * 8 + 3] == (
        PWMPinRoute(block=5, function="HSIOM_SEL_ACT_0", complementary=True),
        PWMPinRoute(block=8 + 5, function="HSIOM_SEL_ACT_1", complementary=True),
    )
    assert LABELS[0] == "pwm0_0"
    assert LABELS[9] == "pwm1_1"
    assert VARIANT.pwm_counter_bits[0] == 32
    assert VARIANT.pwm_counter_bits[9] == 16


def test_every_route_to_a_pin_has_the_same_polarity() -> None:
    """The generated C++ sets the polarity before the counter is chosen."""
    for routes in VARIANT.pwm_pin_routes.values():
        assert len({route.complementary for route in routes}) == 1


def test_pins_sharing_a_counter_use_the_other_tcpwm() -> None:
    """P9.6 and P10.4 are both TCPWM0 counter 0; P10.4 falls back to TCPWM1."""
    blocks, routes = _allocate(P9_6, P10_4)
    assert {block.id: block.pins for block in blocks} == {0: [P9_6], 8: [P10_4]}
    assert routes[P10_4].function == "HSIOM_SEL_ACT_1"


def test_pin_moves_to_its_other_counter_to_free_one() -> None:
    """P9.6 and P9.7 only reach TCPWM0 counter 0 and TCPWM1 counter 1, so P10.4
    takes its other counter, TCPWM1 counter 0."""
    blocks, _ = _allocate(P10_4, P9_6, P9_7)
    assert {block.id: block.pins for block in blocks} == {
        0: [P9_6],
        8: [P10_4],
        9: [P9_7],
    }


def test_too_many_pins_on_the_same_counters_is_rejected() -> None:
    """P9.6/P9.7 reach counters 0 and TCPWM1 1, P10.4/P10.5 counters 0 and TCPWM1 0."""
    with pytest.raises(cv.Invalid, match="No free PWM counter reaches pin"):
        _allocate(P9_6, P9_7, P10_4, P10_5)


def test_pin_without_tcpwm_line_is_rejected() -> None:
    with pytest.raises(cv.Invalid, match="does not have PWM hardware"):
        _allocate(1 * 8 + 6)


@pytest.mark.usefixtures("kit")
def test_overlay_for_a_32_bit_counter() -> None:
    blocks, _ = _allocate(P9_6)
    overlay = _overlay_pwm_psoc6(blocks, LABELS)
    assert "pinmux = <DT_CAT1_PINMUX(9, 6, HSIOM_SEL_ACT_0)>;" in overlay
    assert "&tcpwm0_0 {" in overlay
    assert "esphome_pwm_p9_6: &pwm0_0 {" in overlay
    assert "pinctrl-0 = <&pwm0_0_default_custom>;" in overlay
    assert "clocks = <&peri0_group0_16bit_15>;" in overlay
    assert "clock-div = <1>;" in overlay
    assert "peri0_group0_16bit_14" not in overlay


@pytest.mark.usefixtures("kit")
def test_16_bit_counters_get_a_divided_clock() -> None:
    """1 kHz needs 100000 cycles at 100 MHz; clk_peri / 2 fits 16 bits."""
    blocks, _ = _allocate(P9_6, P10_4)
    overlay = _overlay_pwm_psoc6(blocks, LABELS)
    assert "pinmux = <DT_CAT1_PINMUX(10, 4, HSIOM_SEL_ACT_1)>;" in overlay
    assert "&tcpwm1_0 {" in overlay
    assert (
        '&peri0_group0_16bit_15 {\n            status = "okay";\n            clock-div = <1>;'
        in overlay
    )
    assert (
        '&peri0_group0_16bit_14 {\n            status = "okay";\n            clock-div = <2>;'
        in overlay
    )


@pytest.mark.parametrize(
    "order", [(P9_6, P10_4, P6_0), (P6_0, P10_4, P9_6), (P10_4, P6_0, P9_6)]
)
def test_allocation_does_not_depend_on_the_configuration_order(
    order: tuple[int, ...],
) -> None:
    """P9.6 at 1 kHz, P10.4 at 4 Hz and P6.0 at 1 MHz all reach TCPWM0 counter 0.
    Pins are placed in pin order, so P6.0 keeps the 32-bit counter, and P9.6 and
    P10.4 use 16-bit counters with their own clock ratios (2 and 382)."""
    frequency = {P9_6: 1000.0, P10_4: 4.0, P6_0: 1e6}
    _allocate_conf(
        [
            {CONF_PIN: {CONF_NUMBER: pin}, CONF_FREQUENCY: frequency[pin]}
            for pin in order
        ]
    )
    assert _get_data().block_clocks == {
        0: ("peri0_group0_16bit_15", 1),
        9: ("peri0_group0_16bit_14", 2),
        8: ("peri0_group0_16bit_13", 382),
    }


def test_counters_share_a_divider_when_their_ratios_overlap() -> None:
    """With one free divider, P9.6 at 1 kHz (32-bit, ratios 1 to 50000) and P10.4
    at 4 Hz (16-bit, ratios 382 to 65536) share ratio 382: 261 and 65445 counts."""
    blocks, _ = _allocate_conf(
        [
            {CONF_PIN: {CONF_NUMBER: P9_6}, CONF_FREQUENCY: 1000.0},
            {CONF_PIN: {CONF_NUMBER: P10_4}, CONF_FREQUENCY: 4.0},
        ],
        ["peri0_group0_16bit_9"],
    )
    assert {block.id: block.pins for block in blocks} == {0: [P9_6], 8: [P10_4]}
    assert _get_data().block_clocks == {
        0: ("peri0_group0_16bit_9", 382),
        8: ("peri0_group0_16bit_9", 382),
    }


def test_a_free_divider_is_preferred_over_a_coarser_shared_ratio() -> None:
    _allocate_conf(
        [
            {CONF_PIN: {CONF_NUMBER: P9_6}, CONF_FREQUENCY: 1000.0},
            {CONF_PIN: {CONF_NUMBER: P10_4}, CONF_FREQUENCY: 4.0},
        ]
    )
    assert _get_data().block_clocks == {
        0: ("peri0_group0_16bit_15", 1),
        8: ("peri0_group0_16bit_14", 382),
    }


def test_disjoint_ratios_for_too_few_dividers_are_rejected() -> None:
    """Only one of P9.6 and P10.4 gets TCPWM0 counter 0; the other needs a
    16-bit counter at 4 Hz (ratio 382 or more), P6.0 at 1 MHz at most 50."""
    with pytest.raises(cv.Invalid, match="more than the 1 free PWM counter clocks"):
        _allocate_conf(
            [
                {CONF_PIN: {CONF_NUMBER: P6_0}, CONF_FREQUENCY: 1e6},
                {CONF_PIN: {CONF_NUMBER: P9_6}, CONF_FREQUENCY: 4.0},
                {CONF_PIN: {CONF_NUMBER: P10_4}, CONF_FREQUENCY: 4.0},
            ],
            ["peri0_group0_16bit_9"],
        )


def test_ratios_need_two_cycles_as_zephyr_computes_them() -> None:
    """At ratio 382, PDL reports 261780 Hz and pwm_set() truncates a 7640 ns
    period to 1 cycle (exact math: 2.0), so 381 is the highest ratio."""
    route = next(r for r in VARIANT.pwm_pin_routes[P6_0] if r.block == 0)
    assert _psoc6_clock_div_range(route, 7640) == (1, 381)


def test_a_shared_ratio_gives_every_counter_two_cycles() -> None:
    """P6.0 can't share P10.4's 16-bit ratio of 382 or more; P10.4 moves to the
    32-bit counter so that all three share ratio 2."""
    _allocate_conf(
        [
            {CONF_PIN: {CONF_NUMBER: P9_6}, CONF_FREQUENCY: 1000.0},
            {CONF_PIN: {CONF_NUMBER: P10_4}, CONF_FREQUENCY: 4.0},
            {CONF_PIN: {CONF_NUMBER: P6_0}, CONF_FREQUENCY: 1e9 / 7640},
        ],
        ["peri0_group0_16bit_9"],
    )
    assert {pin: route.block for pin, route in _get_data().pin_routes.items()} == {
        P10_4: 0,
        P9_6: 9,
        P6_0: 16,
    }
    assert set(_get_data().block_clocks.values()) == {("peri0_group0_16bit_9", 2)}


def _pinmux(pin: int) -> int:
    """DT_CAT1_PINMUX(port, pin, 8)."""
    return pin // 8 | (pin % 8) << 8 | 8 << 16


def _node(
    labels: list[str],
    *pins: int,
    status: str = "okay",
    props: dict | None = None,
    buses: tuple[str, ...] = (),
) -> SimpleNamespace:
    conf = SimpleNamespace(
        props={"pinmux": SimpleNamespace(val=[_pinmux(pin) for pin in pins])},
        children={},
    )
    return SimpleNamespace(
        labels=labels,
        path=f"/{labels[0]}",
        status=status,
        pinctrls=[SimpleNamespace(conf_nodes=[conf])] if pins else [],
        props=props or {},
        buses=list(buses),
    )


def _divider_node(label: str, status: str = "disabled", props: dict | None = None):
    return _node([label], status=status, props=props)


def _replace(nodes: list[SimpleNamespace], *new: SimpleNamespace) -> None:
    """Replace the nodes with new's labels, or append new ones."""
    for node in new:
        labels = [n.labels[0] for n in nodes]
        if node.labels[0] in labels:
            nodes[labels.index(node.labels[0])] = node
        else:
            nodes.append(node)


def _clocks(divider: SimpleNamespace) -> dict:
    return {
        "clocks": SimpleNamespace(val=[SimpleNamespace(controller=divider, data={})])
    }


@pytest.fixture
def kit(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SimpleNamespace:
    """The cy8ckit_062s2_ai's SCB1 UART on P10.0/P10.1, console on SCB5, and
    the PWM clock dividers. kit.app is the application devicetree before the
    PWM overlay builder runs and kit.final the one after it, both the board's
    own until a test changes them."""
    CORE.config = {"logger": {"hardware_uart": "UART0"}}
    edt = SimpleNamespace(
        scc_order=[
            _node(["scb1", "uart1"], 10 * 8, P10_1, buses=("uart",)),
            _node(["counter0_6"], status="disabled"),
            _node(["scb0", "i2c0"], P0_2, P0_2 + 1, buses=("i2c",)),
            *(_divider_node(label) for label in DIVIDERS),
        ]
    )
    edt.app = SimpleNamespace(scc_order=edt.scc_order)
    edt.final = SimpleNamespace(scc_order=edt.scc_order)

    def get_edt(
        board: str, app_overlay: str = "", app_overlay_dir=None, label_stubs=None
    ):
        if app_overlay_dir is None:
            return edt
        return edt.final if "clock-div" in app_overlay else edt.app

    monkeypatch.setattr(dts_lookup, "_get_edt", get_edt)
    monkeypatch.setattr(CORE, "build_path", tmp_path)
    return edt


def _final_pwm(
    kit: SimpleNamespace, label: str, pin: int, divider: str, ratio: int
) -> list[SimpleNamespace]:
    """The application devicetree as the PWM overlay leaves it for label."""
    div = _divider_node(
        divider, status="okay", props={"clock-div": SimpleNamespace(val=ratio)}
    )
    nodes = [
        node
        for node in kit.scc_order
        if node.labels[0] not in (divider, label.replace("pwm", "tcpwm", 1))
    ]
    return [
        *nodes,
        div,
        _node([label.replace("pwm", "tcpwm", 1)]),
        _node([label, _psoc6_output_label(pin)], pin, props=_clocks(div)),
    ]


def _scb6_with_the_radar_pinctrl(status: str = "okay") -> SimpleNamespace:
    """test-radar-spi.zephyr.yaml: the application overlay gives SCB6 its SPI
    clock on P12.2."""
    return _node(["scb6"], P12_2, status=status, buses=("spi",))


def test_line_compl_pin_is_inverted_and_released_from_the_board_uart(
    kit: SimpleNamespace,
) -> None:
    _allocate(P10_1)
    assert _psoc6_claim_pin(P10_1) is True
    assert '&scb1 { status = "disabled"; };' in zephyr_data()[KEY_OVERLAY][""]


def test_line_pin_is_not_inverted(kit: SimpleNamespace) -> None:
    _allocate(P9_6)
    assert _psoc6_claim_pin(P9_6) is False


def test_a_counter_the_board_enables_as_a_counter_is_left_to_it(
    kit: SimpleNamespace,
) -> None:
    """counter0_6 and pwm0_6 would program the same TCPWM counter."""
    CORE.data.setdefault(KEY_CORE, {})[KEY_TARGET_PLATFORM] = "infineon"
    CORE.config["infineon"] = {}
    kit.scc_order[1].status = "okay"
    _get_data().psoc6_conf = _pins(P10_1)
    _psoc6_allocate_for_board()
    assert _get_data().pin_routes[P10_1].block != 6


def test_wifi_pins_are_rejected_when_wifi_is_configured(kit: SimpleNamespace) -> None:
    """The SDIO clock on P2.5 comes from ESPHome's Wi-Fi overlay, not the board."""
    _allocate(P2_5)
    assert _psoc6_claim_pin(P2_5) is True
    CORE.config["wifi"] = {"ssid": "x"}
    with pytest.raises(EsphomeError, match="P2.5 is used by 'wifi'"):
        _psoc6_claim_pin(P2_5)


def test_bluetooth_pins_are_rejected_when_ble_is_configured(
    kit: SimpleNamespace,
) -> None:
    """BT_REG_ON on P3.4 is a GPIO of ESPHome's Bluetooth overlay, not pinctrl."""
    p3_4 = 3 * 8 + 4
    _allocate(p3_4)
    _psoc6_claim_pin(p3_4)
    CORE.config["zephyr_ble_tracker"] = {}
    with pytest.raises(EsphomeError, match="P3.4 is used by 'zephyr_ble_tracker'"):
        _psoc6_claim_pin(p3_4)


@pytest.mark.parametrize("i2c", [{}, {"dts_node_override": "scb0"}])
def test_pins_of_the_configured_i2c_bus_are_rejected(
    kit: SimpleNamespace, i2c: dict
) -> None:
    """i2c enables SCB0 with its board pinctrl on P0.2/P0.3, so PWM must not
    disable it or drive P0.2."""
    _allocate(P0_2)
    assert _psoc6_claim_pin(P0_2) is False
    assert '&scb0 { status = "disabled"; };' in zephyr_data()[KEY_OVERLAY][""]
    CORE.config["i2c"] = [i2c]
    with pytest.raises(EsphomeError, match="P0.2 is also used by 'scb0'"):
        _psoc6_claim_pin(P0_2)


def test_software_spi_does_not_reserve_a_controller(kit: SimpleNamespace) -> None:
    CORE.config["spi"] = [{"interface": "software", "interface_index": None}]
    _allocate(P0_2)
    assert _psoc6_claim_pin(P0_2) is False


def test_pins_of_the_configured_spi_bus_are_rejected(kit: SimpleNamespace) -> None:
    CORE.config["spi"] = [{"interface": "scb0", "interface_index": 0}]
    _allocate(P0_2)
    with pytest.raises(EsphomeError, match="P0.2 is also used by 'scb0'"):
        _psoc6_claim_pin(P0_2)


def _generate(kit: SimpleNamespace, *pins: int) -> None:
    """Claim the pins and register the PWM overlay, as to_code does."""
    CORE.data.setdefault(KEY_CORE, {})[KEY_TARGET_PLATFORM] = "infineon"
    blocks, _ = _allocate(*pins)
    for block in blocks:
        _psoc6_claim_pin(block.pins[0])
    zephyr_add_overlay_builder(lambda: _overlay_pwm_psoc6(blocks, LABELS))


def test_a_generated_spi_enable_keeps_its_clock_pin(kit: SimpleNamespace) -> None:
    """The radar overlay without its status line and spi without clk_pin: the
    board leaves SCB6 disabled, ESPHome's SPI fragment enables it, so it claims
    P12.2 in the final devicetree only."""
    kit.scc_order.append(_scb6_with_the_radar_pinctrl("disabled"))
    _generate(kit, P12_2)
    kit.final.scc_order = [
        *_final_pwm(kit, "pwm0_5", P12_2, DIVIDERS[0], 1),
        _scb6_with_the_radar_pinctrl(),
    ]
    with pytest.raises(EsphomeError, match="PWM pin P12.2 is also used by 'scb6'"):
        copy_files()


def test_a_released_pin_that_the_final_devicetree_keeps_free_passes(
    kit: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(zephyr, "clean_cmake_cache", lambda: None)
    _generate(kit, P10_1)
    assert '&scb1 { status = "disabled"; };' in zephyr_data()[KEY_OVERLAY][""]
    kit.final.scc_order = [
        node
        for node in _final_pwm(kit, "pwm0_6", P10_1, DIVIDERS[0], 1)
        if node.labels[0] != "scb1"
    ]
    copy_files()
    assert (
        "clocks = <&peri0_group0_16bit_15>;"
        in (Path(CORE.build_path) / "zephyr" / "app.overlay").read_text()
    )


def test_an_app_overlay_that_reenables_a_released_node_is_rejected(
    kit: SimpleNamespace,
) -> None:
    """`&scb1 { status = "okay"; };` matches the board, but it comes after the
    generated disable."""
    _generate(kit, P10_1)
    zephyr_add_overlay('&scb1 { status = "okay"; };')
    kit.final.scc_order = _final_pwm(kit, "pwm0_6", P10_1, DIVIDERS[0], 1)
    with pytest.raises(EsphomeError, match="PWM pin P10.1 is also used by 'scb1'"):
        copy_files()


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda nodes: nodes.append(_node(["counter0_0"])), "'counter0_0' is enabled"),
        (
            lambda nodes: nodes.append(
                _node(["scb3"], props=_clocks(_node(["peri0_group0_16bit_15"])))
            ),
            "'scb3' also uses its clock divider",
        ),
        (
            lambda nodes: nodes.__setitem__(-1, _node(["pwm0_0"], P9_7)),
            "'pwm0_0' has a different pinctrl",
        ),
    ],
)
def test_final_devicetree_that_changes_the_pwm_setup_is_rejected(
    kit: SimpleNamespace, change, message: str
) -> None:
    _generate(kit, P9_6)
    kit.final.scc_order = _final_pwm(kit, "pwm0_0", P9_6, DIVIDERS[0], 1)
    change(kit.final.scc_order)
    with pytest.raises(EsphomeError, match=message):
        copy_files()


def _divider_15_changed(kit: SimpleNamespace) -> None:
    """`#define PWM_DIV(n) peri0_group0_16bit_##n` with `&PWM_DIV(15) {
    clock-div = <8>; };` hides divider 15 from a text search; the preprocessed
    application devicetree shows it changed."""
    kit.app.scc_order = [
        _divider_node(DIVIDERS[0], props={"clock-div": SimpleNamespace(val=8)})
        if node.labels[0] == DIVIDERS[0]
        else node
        for node in kit.scc_order
    ]


def test_dividers_come_from_the_application_devicetree(kit: SimpleNamespace) -> None:
    CORE.data.setdefault(KEY_CORE, {})[KEY_TARGET_PLATFORM] = "infineon"
    CORE.config["infineon"] = {}
    _divider_15_changed(kit)
    _get_data().psoc6_conf = _pins(P9_6)
    _psoc6_allocate_for_board()
    assert _get_data().block_clocks == {0: ("peri0_group0_16bit_14", 1)}
    overlay = _overlay_pwm_psoc6(_get_data().pwm_blocks, LABELS)
    assert "clocks = <&peri0_group0_16bit_14>;" in overlay
    assert "peri0_group0_16bit_15" not in overlay


def test_the_overlay_builder_allocates_after_the_other_builders(
    kit: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A builder registered after the PWM output takes divider 15: the PWM
    builder runs last, so it sees that and the C++ label stays valid."""
    monkeypatch.setattr(zephyr, "clean_cmake_cache", lambda: None)
    CORE.data.setdefault(KEY_CORE, {})[KEY_TARGET_PLATFORM] = "infineon"
    CORE.data[KEY_CORE][KEY_TARGET_FRAMEWORK] = "zephyr"
    CORE.config["infineon"] = {}
    _allocate(P9_6)
    _get_data().psoc6_conf = _pins(P9_6)
    _psoc6_claim_pin(P9_6)
    zephyr_add_overlay_builder(_overlay_pwm, last=True)

    def other_builder() -> str:
        _divider_15_changed(kit)
        return "/* other builder */"

    zephyr_add_overlay_builder(other_builder)
    kit.final.scc_order = _final_pwm(kit, "pwm0_0", P9_6, DIVIDERS[1], 1)
    copy_files()
    overlay = (Path(CORE.build_path) / "zephyr" / "app.overlay").read_text()
    assert overlay.index("/* other builder */") < overlay.index("esphome_pwm_p9_6:")
    assert "esphome_pwm_p9_6: &pwm0_0 {" in overlay
    assert "clocks = <&peri0_group0_16bit_14>;" in overlay


def test_validation_skips_the_app_overlay_dividers_without_reading_the_board(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Final validation runs before the Zephyr workspace is installed."""

    def no_workspace(board: str) -> None:
        raise EsphomeError("the Zephyr workspace is not installed")

    monkeypatch.setattr(dts_lookup, "_get_edt", no_workspace)
    app = (
        '&peri0_group0_16bit_15 { status = "okay"; clock-div = <4>; };\n'
        "&scb3 { clocks = <&peri0_group0_16bit_12>; };"
    )
    platform_conf = {"framework": {"overlays": {"app": app}}}
    assert _psoc6_free_dividers(platform_conf) == [
        label
        for label in DIVIDERS
        if label not in ("peri0_group0_16bit_15", "peri0_group0_16bit_12")
    ]


def test_code_generation_moves_off_the_dividers_the_board_uses(
    kit: SimpleNamespace,
) -> None:
    CORE.data.setdefault(KEY_CORE, {})[KEY_TARGET_PLATFORM] = "infineon"
    CORE.config["infineon"] = {}
    _allocate(P9_6)
    assert _get_data().block_clocks == {0: ("peri0_group0_16bit_15", 1)}
    _replace(kit.scc_order, _divider_node("peri0_group0_16bit_15", status="okay"))
    _get_data().psoc6_conf = _pins(P9_6)
    _psoc6_allocate_for_board()
    assert _get_data().block_clocks == {0: ("peri0_group0_16bit_14", 1)}
    assert _get_data().psoc6_conf is None


def test_code_generation_fails_without_a_free_divider(kit: SimpleNamespace) -> None:
    CORE.data.setdefault(KEY_CORE, {})[KEY_TARGET_PLATFORM] = "infineon"
    CORE.config["infineon"] = {}
    _replace(
        kit.scc_order, *(_divider_node(label, status="okay") for label in DIVIDERS)
    )
    _get_data().psoc6_conf = _pins(P9_6)
    with pytest.raises(
        EsphomeError, match="the board devicetree, an ESPHome component or"
    ):
        _psoc6_allocate_for_board()


def test_unused_dividers_skip_the_assigned_ones(kit: SimpleNamespace) -> None:
    labeled = _divider_node

    divider_14 = labeled("peri0_group0_16bit_14")
    _replace(
        kit.scc_order,
        labeled("peri0_group0_16bit_15", status="okay"),
        divider_14,
        labeled(
            "scb3",
            "okay",
            {
                "clocks": SimpleNamespace(
                    val=[SimpleNamespace(controller=divider_14, data={})]
                )
            },
        ),
        labeled(
            "scb4",
            "disabled",
            {
                "clocks": SimpleNamespace(
                    val=[
                        SimpleNamespace(
                            controller=labeled("peri0_group0_16bit_13"), data={}
                        )
                    ]
                )
            },
        ),
    )
    assert _psoc6_unused_dividers(kit.app) == DIVIDERS[3:]
