from collections.abc import Callable
from dataclasses import dataclass, field
import math
from typing import Any

from esphome import pins
import esphome.codegen as cg
from esphome.components import output
from esphome.components.nrf52.const import DEFAULT_PWM, VARIANT_PWM, VariantPWM
from esphome.components.nrf52.framework import get_nrf52_variant
from esphome.components.output import DOMAIN as OUTPUT_DOMAIN
from esphome.components.zephyr import (
    zephyr_add_overlay,
    zephyr_add_overlay_builder,
    zephyr_add_prj_conf,
    zephyr_data,
    zephyr_variant,
    zephyr_variant_family_name,
)
from esphome.components.zephyr.const import KEY_BOARD
from esphome.components.zephyr.dts_lookup import dts_node_enabled
from esphome.components.zephyr.variants import PWMPinRoute
import esphome.config_validation as cv
from esphome.const import (
    CONF_ALLOW_OTHER_USES,
    CONF_FREQUENCY,
    CONF_ID,
    CONF_INVERTED,
    CONF_NUMBER,
    CONF_PIN,
)
from esphome.core import CORE, EsphomeError
import esphome.final_validate as fv
from esphome.types import ConfigType

DEPENDENCIES = ["zephyr"]
DOMAIN = "zephyr_pwm"

zephyr_pwm_ns = cg.esphome_ns.namespace("zephyr_pwm")
ZephyrPWMChannel = zephyr_pwm_ns.class_(
    "ZephyrPWMChannel", output.FloatOutput, cg.Component
)
validate_frequency = cv.All(cv.frequency, cv.float_range(min=3.815, max=1e7))


def _pin_schema(value: Any) -> ConfigType:
    value = pins.internal_gpio_output_pin_schema(value)
    if value.get(CONF_ALLOW_OTHER_USES, False):
        raise cv.Invalid("allow_other_uses is not supported for zephyr_pwm pins")
    return value


def _get_variant_pwm() -> VariantPWM:
    return VARIANT_PWM.get(get_nrf52_variant(), DEFAULT_PWM)


def _validate_variant(config: ConfigType) -> ConfigType:
    """Reject chips without PWM, and nRF54L pins outside the power domain of the PWM instances."""
    if not CORE.is_nrf52:
        return config
    variant_pwm = _get_variant_pwm()
    if not variant_pwm.labels:
        raise cv.Invalid(f"{get_nrf52_variant()} has no PWM peripheral")
    if (ports := variant_pwm.ports) is None:
        return config
    port, pin = divmod(config[CONF_PIN][CONF_NUMBER], 32)
    if port not in ports:
        allowed = " or ".join(f"P{p}" for p in ports)
        raise cv.Invalid(
            f"P{port}.{pin:02d} is not in the power domain of the PWM peripherals; "
            f"use a pin on {allowed}",
            [CONF_PIN],
        )
    return config


def _pwm_node_labels() -> list[str]:
    """Devicetree node labels of this target's PWM peripheral instances.

    platform: nrf52 predates the variant registry and takes them from its own VARIANT_PWM.
    """
    if CORE.is_nrf52:
        return list(_get_variant_pwm().labels)
    return zephyr_variant().pwm_node_labels


def _pwm_pin_map() -> dict[int, tuple[int, int]]:
    """GPIO -> (block index, local channel) for variants whose PWM pins are wired
    to one fixed hardware position each. Empty for variants using the free
    allocator instead (nrf52/nordic)."""
    if CORE.is_nrf52:
        return {}
    return zephyr_variant().pwm_pin_map


def _only_on_pwm_hardware(value):
    if CORE.is_nrf52:
        return value
    if CORE.using_zephyr:
        family = zephyr_variant_family_name()
        if family in ("nordic", "rpi_pico") and _pwm_node_labels():
            return value
        if family == "renesas" and _pwm_pin_map():
            return value
        if family == "infineon_psoc6" and zephyr_variant().pwm_pin_routes:
            return value
    raise cv.Invalid(
        "zephyr_pwm is only available on platform: nrf52, or when using the zephyr "
        "framework with a variant that has PWM hardware wired up"
    )


CONFIG_SCHEMA = cv.All(
    output.FLOAT_OUTPUT_SCHEMA.extend(
        {
            cv.Required(CONF_ID): cv.declare_id(ZephyrPWMChannel),
            cv.Required(CONF_PIN): _pin_schema,
            cv.Optional(CONF_FREQUENCY, default="1kHz"): validate_frequency,
        }
    ).extend(cv.COMPONENT_SCHEMA),
    _only_on_pwm_hardware,
    _validate_variant,
)


def _pwm_channels_per_block() -> int:
    """Channels per PWM block on this target's hardware.

    platform: nrf52 predates the variant registry (see _pwm_node_labels' docstring),
    so its channel count is hardcoded here too: 4, Nordic's NRF_PWM peripheral IP
    block, consistent across nRF52/nRF54L.
    """
    if CORE.is_nrf52:
        return 4
    return zephyr_variant().pwm_channels_per_block


@dataclass
class PWMBlock:
    id: int
    period_ns: int
    pins: list[int]


@dataclass
class ZephyrPWMData:
    pwm_blocks: list[PWMBlock] = field(default_factory=list)
    # GPIO -> the route it was given, for variants with pwm_pin_routes
    pin_routes: dict[int, PWMPinRoute] = field(default_factory=dict)


def _get_data() -> ZephyrPWMData:
    if DOMAIN not in CORE.data:
        CORE.data[DOMAIN] = ZephyrPWMData()
    return CORE.data[DOMAIN]


def _rpi_pico_pwm_slice_channel(pin: int) -> tuple[int, int]:
    """RP2040/RP2350's fixed GPIO -> (slice, local channel A=0/B=1) mapping.

    8 slices, 2 channels each, repeating every 16 pins -- confirmed against
    upstream Zephyr's rpi-pico-pinctrl-common.h, which enumerates this exact
    mapping for P0-P29 (the full range this variant's gpio_port_width=30 exposes).
    """
    return (pin // 2) % 8, pin % 2


def _allocate_blocks_free(
    zephyr_pwm_conf: list[ConfigType],
    block_count: int,
    channels_per_block: int,
    one_port_per_block: bool,
) -> list[PWMBlock]:
    """Nordic-style allocation: any pin can be wired to any channel on any
    instance, so pack pins sharing a frequency into the same block greedily."""
    pwm_blocks: list[PWMBlock] = []
    for cfg in zephyr_pwm_conf:
        pin_number = cfg[CONF_PIN][CONF_NUMBER]
        period_ns = int(1e9 / cfg[CONF_FREQUENCY])
        pwm_block = next(
            (
                block
                for block in pwm_blocks
                if block.period_ns == period_ns
                and len(block.pins) < channels_per_block
                and (not one_port_per_block or block.pins[0] // 32 == pin_number // 32)
            ),
            None,
        )
        if pwm_block is None:
            if len(pwm_blocks) >= block_count:
                same_port = " and GPIO port" if one_port_per_block else ""
                raise cv.Invalid(
                    f"Only {block_count} PWM blocks with a distinct frequency{same_port} and "
                    f"{channels_per_block} channels each are supported on this hardware"
                )
            pwm_block = PWMBlock(id=len(pwm_blocks), period_ns=period_ns, pins=[])
            pwm_blocks.append(pwm_block)
        pwm_block.pins.append(pin_number)
    return pwm_blocks


def _allocate_blocks_fixed(
    zephyr_pwm_conf: list[ConfigType],
    resolve: Callable[[int], tuple[int, int] | None],
) -> list[PWMBlock]:
    """RP2040/RP2350/RA4M1-style allocation: each pin's block (hardware slice or
    GPT instance) is fixed by silicon wiring, not freely chosen -- group by that
    fixed block and reject pins sharing one block but requesting different
    frequencies (they'd share one physical counter/period register)."""
    blocks: dict[int, PWMBlock] = {}
    for cfg in zephyr_pwm_conf:
        pin_number = cfg[CONF_PIN][CONF_NUMBER]
        period_ns = int(1e9 / cfg[CONF_FREQUENCY])
        block_channel = resolve(pin_number)
        if block_channel is None:
            raise cv.Invalid(
                f"Pin {pin_number} does not have PWM hardware wired up on this variant"
            )
        block_id, _channel = block_channel
        block = blocks.get(block_id)
        if block is None:
            block = PWMBlock(id=block_id, period_ns=period_ns, pins=[])
            blocks[block_id] = block
        elif block.period_ns != period_ns:
            raise cv.Invalid(
                f"Pins {block.pins[0]} and {pin_number} share one PWM hardware "
                "counter and must use the same frequency"
            )
        block.pins.append(pin_number)
    return list(blocks.values())


def _allocate_blocks_routed(
    zephyr_pwm_conf: list[ConfigType],
    routes: dict[int, tuple[PWMPinRoute, ...]],
) -> tuple[list[PWMBlock], dict[int, PWMPinRoute]]:
    """PSOC 6-style allocation: every block is a single-channel counter, and each
    pin is reachable from a few fixed counters. Give each pin its own counter,
    preferring earlier routes, and move earlier pins to another of their routes
    when that frees a counter (bipartite matching by augmenting paths)."""
    pins: list[tuple[int, int]] = []
    for cfg in zephyr_pwm_conf:
        pin_number = cfg[CONF_PIN][CONF_NUMBER]
        if pin_number not in routes:
            raise cv.Invalid(
                f"Pin {pin_number} does not have PWM hardware wired up on this variant"
            )
        pins.append((pin_number, int(1e9 / cfg[CONF_FREQUENCY])))

    owner: dict[int, int] = {}

    def assign(index: int, seen: set[int]) -> bool:
        pin_routes = routes[pins[index][0]]
        if free := next((r for r in pin_routes if r.block not in owner), None):
            owner[free.block] = index
            return True
        for route in pin_routes:
            if route.block in seen:
                continue
            seen.add(route.block)
            if assign(owner[route.block], seen):
                owner[route.block] = index
                return True
        return False

    for index, (pin_number, _period_ns) in enumerate(pins):
        if not assign(index, set()):
            raise cv.Invalid(
                f"No free PWM counter reaches pin {pin_number}; the counters wired "
                "to it already drive other zephyr_pwm pins"
            )

    pwm_blocks: list[PWMBlock] = []
    pin_routes: dict[int, PWMPinRoute] = {}
    for block_id, index in sorted(owner.items()):
        pin_number, period_ns = pins[index]
        pwm_blocks.append(PWMBlock(id=block_id, period_ns=period_ns, pins=[pin_number]))
        pin_routes[pin_number] = next(
            route for route in routes[pin_number] if route.block == block_id
        )
    return pwm_blocks, pin_routes


def _allocate_blocks() -> None:
    zephyr_pwm_conf = fv.platform_entries(domain=OUTPUT_DOMAIN, platform=DOMAIN)

    if CORE.using_zephyr and zephyr_variant().pwm_pin_routes:
        pwm_blocks, _get_data().pin_routes = _allocate_blocks_routed(
            zephyr_pwm_conf, zephyr_variant().pwm_pin_routes
        )
        if zephyr_variant_family_name() == "infineon_psoc6":
            _psoc6_counter_clock_divs(pwm_blocks)
    elif CORE.using_zephyr and zephyr_variant_family_name() == "rpi_pico":
        pwm_blocks = _allocate_blocks_fixed(
            zephyr_pwm_conf, _rpi_pico_pwm_slice_channel
        )
    elif CORE.using_zephyr and zephyr_variant_family_name() == "renesas":
        pwm_blocks = _allocate_blocks_fixed(zephyr_pwm_conf, _pwm_pin_map().get)
    else:
        # The nRF54L GPIO chapter says a peripheral cannot mix pins from different ports
        pwm_blocks = _allocate_blocks_free(
            zephyr_pwm_conf,
            len(_pwm_node_labels()),
            _pwm_channels_per_block(),
            CORE.is_nrf52 and _get_variant_pwm().ports is not None,
        )

    _get_data().pwm_blocks = pwm_blocks


def _final_validate(config: ConfigType) -> None:
    _allocate_blocks()


FINAL_VALIDATE_SCHEMA = _final_validate


def _rpi_pico_pwm_pinmux(pin: int) -> str:
    """Zephyr's PWM_<slice><A|B>_P<pin> pinctrl macro name for a given GPIO."""
    slice_id, channel = _rpi_pico_pwm_slice_channel(pin)
    return f"PWM_{slice_id}{'A' if channel == 0 else 'B'}_P{pin}"


def _overlay_pwm_rpi_pico(pwm_blocks: list[PWMBlock]) -> str:
    """RP2040/RP2350 overlay: a single "pwm" controller node, not one node per
    block -- each block is a hardware slice (2 channels sharing one period)
    addressed by global channel number, all pinmux'd together in one shared
    pinctrl group. No "sleep" pinctrl state: unlike Nordic's psels,
    low-power-enable isn't a supported property on this pinctrl binding."""
    pinmuxes = ", ".join(
        f"<{_rpi_pico_pwm_pinmux(pin)}>" for block in pwm_blocks for pin in block.pins
    )
    return f"""
        &pwm {{
            status = "okay";
            pinctrl-0 = <&pwm_default_custom>;
            pinctrl-names = "default";
        }};

        &pinctrl {{
            pwm_default_custom: pwm_default_custom {{
                group1 {{
                    pinmux = {pinmuxes};
                }};
            }};
        }};"""


def _overlay_pwm_renesas(pwm_blocks: list[PWMBlock], labels: list[str]) -> str:
    """RA4M1 overlay: one node per GPT instance (like Nordic), but only a single
    "default" pinctrl state -- low-power-enable isn't a supported property on
    this pinctrl binding, matching ek_ra4m1's own pwm1 example."""
    pin_map = _pwm_pin_map()
    overlay_parts = []

    overlay_parts.extend(
        f"""
        &{labels[block.id]} {{
            status = "okay";
            pinctrl-0 = <&{labels[block.id]}_default_custom>;
            pinctrl-names = "default";
        }};"""
        for block in pwm_blocks
    )

    pinctls = []
    for block in pwm_blocks:
        label = labels[block.id]
        # RA_PSEL_GPT1 is the GTIOCnA/B pin function for every GPT channel, not channel 1.
        psels = ", ".join(
            f"<RA_PSEL(RA_PSEL_GPT1, {pin // 16}, {pin % 16})>"
            for pin in sorted(block.pins, key=lambda pin: pin_map[pin][1])
        )
        pinctls.append(f"""
            {label}_default_custom: {label}_default_custom {{
                group1 {{
                    psels = {psels};
                }};
            }};""")

    overlay_parts.append(f"""
        &pinctrl {{
         {"\n".join(pinctls)}
        }};""")
    return "\n".join(overlay_parts)


def _overlay_pwm_nordic(pwm_blocks: list[PWMBlock], labels: list[str]) -> str:
    overlay_parts = []

    overlay_parts.extend(
        f"""
        &{labels[block.id]} {{
            status = "okay";
            pinctrl-0 = <&{labels[block.id]}_default_custom>;
            pinctrl-1 = <&{labels[block.id]}_sleep_custom>;
            pinctrl-names = "default", "sleep";
        }};"""
        for block in pwm_blocks
    )

    pinctls = []
    for block in pwm_blocks:
        label = labels[block.id]
        psels = ", ".join(
            f"<NRF_PSEL(PWM_OUT{channel_id}, {pin // 32}, {pin % 32})>"
            for channel_id, pin in enumerate(block.pins)
        )
        pinctls.append(f"""
            {label}_default_custom: {label}_default_custom {{
                group1 {{
                    psels = {psels};
                }};
            }};
            {label}_sleep_custom: {label}_sleep_custom {{
                group1 {{
                    psels = {psels};
                    low-power-enable;
                }};
            }};""")

    overlay_parts.append(f"""
        &pinctrl {{
         {"\n".join(pinctls)}
        }};""")
    return "\n".join(overlay_parts)


# cy8ckit_062s2_ai: FLL 100 MHz, clk_hf0 and clk_peri divide by 1.
_PSOC6_CLK_PERI_HZ = 100_000_000
# One peripheral clock divider per counter width; the highest-numbered 16-bit
# dividers, away from the ones the legacy HAL drivers allocate from 0 upwards.
_PSOC6_COUNTER_CLOCKS = {32: "peri0_group0_16bit_15", 16: "peri0_group0_16bit_14"}


def _psoc6_counter_clock_divs(pwm_blocks: list[PWMBlock]) -> dict[int, int]:
    """Counter width -> clk_peri divider for the counters in pwm_blocks.

    The counters of one width share a divider, so it is the smallest one that
    fits the longest of their periods into the counter."""
    counter_bits = zephyr_variant().pwm_counter_bits
    longest: dict[int, int] = {}
    shortest: dict[int, int] = {}
    for block in pwm_blocks:
        bits = counter_bits[block.id]
        longest[bits] = max(longest.get(bits, 0), block.period_ns)
        shortest[bits] = min(shortest.get(bits, block.period_ns), block.period_ns)
    divs = {}
    for bits, period_ns in longest.items():
        max_cycles = (1 << bits) - 1
        div = max(1, math.ceil(_PSOC6_CLK_PERI_HZ * period_ns / 1e9 / max_cycles))
        if div > 1 << 16:
            raise cv.Invalid(f"PWM frequency is too low for a {bits}-bit counter")
        if _PSOC6_CLK_PERI_HZ * shortest[bits] / 1e9 / div < 2:
            raise cv.Invalid(
                f"The {bits}-bit PWM counters share one clock; their frequencies "
                "are too far apart to fit one counter clock"
            )
        divs[bits] = div
    return divs


def _psoc6_claim_pin(label: str, pin: int) -> bool:
    """Take pin for the PWM node label and return whether its output is inverted.

    Disables the board nodes whose pinctrl claims the pin, and rejects a counter
    that the board already uses through the legacy infineon,counter driver: both
    would program the same TCPWM counter. A line_compl pin carries the inverted
    counter output."""
    from esphome.components.infineon.zephyr_variants.infineon_psoc6_family import (  # noqa: PLC0415
        release_board_pin,
    )

    for board_label in release_board_pin(pin, "PWM"):
        zephyr_add_overlay(f'&{board_label} {{ status = "disabled"; }};')
    counter = label.replace("pwm", "counter", 1)
    if dts_node_enabled(zephyr_data()[KEY_BOARD], counter):
        raise EsphomeError(
            f"PWM pin {pin} needs TCPWM counter '{counter}', which the board "
            "devicetree enables as a counter"
        )
    return _get_data().pin_routes[pin].complementary


def _overlay_pwm_psoc6(pwm_blocks: list[PWMBlock], labels: list[str]) -> str:
    """PSOC 6 overlay: per counter, its own pinctrl node on the pin's TCPWM line
    function, the parent counter node (tcpwmB_N for pwmB_N) enabled, and a
    peripheral clock divider shared by the counters of one width."""
    gpio_port_width = zephyr_variant().gpio_port_width
    counter_bits = zephyr_variant().pwm_counter_bits
    pin_routes = _get_data().pin_routes
    divs = _psoc6_counter_clock_divs(pwm_blocks)
    pinctrls = []
    parts = ["#include <zephyr/dt-bindings/pinctrl/ifx_cat1-pinctrl.h>"]
    for block in pwm_blocks:
        label = labels[block.id]
        (pin,) = block.pins
        port, pin_in_port = divmod(pin, gpio_port_width)
        function = pin_routes[pin].function
        pinctrls.append(f"""
            {label}_default_custom: {label}_default_custom {{
                pinmux = <DT_CAT1_PINMUX({port}, {pin_in_port}, {function})>;
                drive-push-pull;
            }};""")
        parts.append(f"""
        &{label.replace("pwm", "tcpwm", 1)} {{
            status = "okay";
        }};

        &{label} {{
            status = "okay";
            pinctrl-0 = <&{label}_default_custom>;
            pinctrl-names = "default";
            clocks = <&{_PSOC6_COUNTER_CLOCKS[counter_bits[block.id]]}>;
        }};""")
    parts.extend(
        f"""
        &{_PSOC6_COUNTER_CLOCKS[bits]} {{
            status = "okay";
            clock-div = <{div}>;
        }};"""
        for bits, div in sorted(divs.items())
    )
    parts.append(f"""
        &pinctrl {{
         {"\n".join(pinctrls)}
        }};""")
    return "\n".join(parts)


def _overlay_pwm() -> str:
    pwm_blocks: list[PWMBlock] = _get_data().pwm_blocks
    if CORE.using_zephyr:
        family = zephyr_variant_family_name()
        if family == "infineon_psoc6":
            return _overlay_pwm_psoc6(pwm_blocks, _pwm_node_labels())
        if family == "rpi_pico":
            return _overlay_pwm_rpi_pico(pwm_blocks)
        if family == "renesas":
            return _overlay_pwm_renesas(pwm_blocks, _pwm_node_labels())
    return _overlay_pwm_nordic(pwm_blocks, _pwm_node_labels())


async def to_code(config: ConfigType) -> None:
    zephyr_add_prj_conf("PWM", True)
    pin = config[CONF_PIN]
    pwm_blocks: list[PWMBlock] = _get_data().pwm_blocks
    pwm_block = next(
        (block for block in pwm_blocks if pin[CONF_NUMBER] in block.pins), None
    )
    if CORE.using_zephyr and zephyr_variant_family_name() == "rpi_pico":
        # RP2040/RP2350 share one "pwm" device across all blocks (slices), so the
        # driver's channel argument must be the pin's own real global slice*2+A/B
        # index -- not its position within the block, which is allocation order
        # and unrelated to the pin's actual fixed hardware channel.
        slice_id, local_channel = _rpi_pico_pwm_slice_channel(pin[CONF_NUMBER])
        channel_id = slice_id * 2 + local_channel
    elif CORE.using_zephyr and zephyr_variant_family_name() == "renesas":
        _, channel_id = _pwm_pin_map()[pin[CONF_NUMBER]]
    else:
        channel_id = pwm_block.pins.index(pin[CONF_NUMBER])

    zephyr_add_overlay_builder(_overlay_pwm)

    pin_inverted = pin.get(CONF_INVERTED, False)
    label = _pwm_node_labels()[pwm_block.id]
    if CORE.using_zephyr and zephyr_variant_family_name() == "infineon_psoc6":
        pin_inverted ^= _psoc6_claim_pin(label, pin[CONF_NUMBER])
    var = cg.new_Pvariable(
        config[CONF_ID],
        cg.RawExpression(f"DEVICE_DT_GET_OR_NULL(DT_NODELABEL({label}))"),
        channel_id,
        pin_inverted,
        pwm_block.period_ns,
    )
    await cg.register_component(var, config)
    await output.register_output(var, config)
