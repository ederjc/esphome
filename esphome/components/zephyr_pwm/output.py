import bisect
from collections.abc import Callable
from dataclasses import dataclass, field
import re
from typing import Any

from esphome import pins
import esphome.codegen as cg
from esphome.components import output
from esphome.components.nrf52.const import DEFAULT_PWM, VARIANT_PWM, VariantPWM
from esphome.components.nrf52.framework import get_nrf52_variant
from esphome.components.output import DOMAIN as OUTPUT_DOMAIN
from esphome.components.zephyr import (
    zephyr_add_devicetree_check,
    zephyr_add_overlay_builder,
    zephyr_add_prj_conf,
    zephyr_data,
    zephyr_variant,
    zephyr_variant_family_name,
)
from esphome.components.zephyr.const import CONF_OVERLAYS, KEY_BOARD
from esphome.components.zephyr.dts_lookup import (
    dts_node_enabled,
    edt_clock_sources,
    edt_node,
    edt_pinmux_users,
    get_app_edt,
    get_labels_changed_from_board,
)
from esphome.components.zephyr.variants import PWMPinRoute
import esphome.config_validation as cv
from esphome.const import (
    CONF_ALLOW_OTHER_USES,
    CONF_FRAMEWORK,
    CONF_FREQUENCY,
    CONF_ID,
    CONF_INVERTED,
    CONF_NUMBER,
    CONF_PIN,
)
from esphome.core import CORE, CoroPriority, EsphomeError, coroutine_with_priority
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
    # Block id -> (clock divider node label, division ratio) on PSOC 6
    block_clocks: dict[int, tuple[str, int]] = field(default_factory=dict)
    # PSOC 6: the zephyr_pwm configs, until to_code redoes the allocation on
    # the devicetree
    psoc6_conf: list[ConfigType] | None = None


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


# Bounds the route search when the clock budget, not the counters, is the limit.
_ROUTE_SEARCH_LIMIT = 100_000


def _allocate_blocks_routed(
    zephyr_pwm_conf: list[ConfigType],
    routes: dict[int, tuple[PWMPinRoute, ...]],
    clock_range: Callable[[PWMPinRoute, int], tuple[int, int] | None] = (
        lambda route, _: (0, 0)
    ),
    max_clocks: int | None = None,
) -> tuple[list[PWMBlock], dict[int, PWMPinRoute], dict[int, int]]:
    """PSOC 6-style allocation: every block is a single-channel counter, and each
    pin is reachable from a few fixed counters. Give each pin its own counter.

    clock_range(route, period_ns) returns the inclusive range of counter clock
    ratios with which the route's counter can produce the period, lowest (finest
    resolution) first, or None when it can't. Counters share a clock when their
    ranges overlap; at most max_clocks clocks are used, and each gets the lowest
    ratio that all of its counters accept. Pins are assigned in pin order, each
    to its first option that still leaves a complete assignment, so the result
    does not depend on the order of the configuration. Options that keep every
    counter at its lowest ratio come first, in route preference order: sharing
    a clock, then a new clock. Sharing a clock at a higher ratio comes last."""
    pins: list[tuple[int, int]] = []
    for cfg in zephyr_pwm_conf:
        pin_number = cfg[CONF_PIN][CONF_NUMBER]
        if pin_number not in routes:
            raise cv.Invalid(
                f"Pin {pin_number} does not have PWM hardware wired up on this variant"
            )
        pins.append((pin_number, int(1e9 / cfg[CONF_FREQUENCY])))
    pins.sort()

    candidates: list[list[tuple[PWMPinRoute, tuple[int, int]]]] = []
    for pin_number, period_ns in pins:
        usable = [
            (route, ratios)
            for route in routes[pin_number]
            if (ratios := clock_range(route, period_ns)) is not None
        ]
        if not usable:
            raise cv.Invalid(
                f"No PWM counter that reaches pin {pin_number} can produce "
                f"{1e9 / period_ns:g} Hz"
            )
        candidates.append(usable)

    def matchable(first: int, taken: set[int]) -> int | None:
        """Bipartite matching of pins[first:] to free blocks by augmenting
        paths; return the index of a pin that can't get a counter, if any."""
        owner: dict[int, int] = {}

        def assign(index: int, seen: set[int]) -> bool:
            for route, _ratios in candidates[index]:
                if route.block in taken or route.block in seen:
                    continue
                seen.add(route.block)
                if route.block not in owner or assign(owner[route.block], seen):
                    owner[route.block] = index
                    return True
            return False

        return next((i for i in range(first, len(pins)) if not assign(i, set())), None)

    if (index := matchable(0, set())) is not None:
        raise cv.Invalid(
            f"No free PWM counter reaches pin {pins[index][0]}; the counters wired "
            "to it already drive other zephyr_pwm pins"
        )

    # Per pin: its route and clock index; per clock: the ratios all its
    # counters accept.
    chosen: list[tuple[PWMPinRoute, int]] = []
    clocks: list[tuple[int, int]] = []
    taken: set[int] = set()
    steps = 0

    def options(index: int) -> list[tuple[PWMPinRoute, int, tuple[int, int]]]:
        ranked = []
        for preference, (route, (low, high)) in enumerate(candidates[index]):
            if route.block in taken:
                continue
            for clock, (clock_low, clock_high) in enumerate(clocks):
                shared = (max(low, clock_low), min(high, clock_high))
                if shared[0] > shared[1]:
                    continue
                lossy = shared[0] != low or shared[0] != clock_low
                key = (lossy, shared[0] if lossy else 0, preference)
                ranked.append((key, route, clock, shared))
            if max_clocks is None or len(clocks) < max_clocks:
                ranked.append(((False, 0, preference), route, len(clocks), (low, high)))
        ranked.sort(key=lambda option: option[0])
        return [(route, clock, ratios) for _key, route, clock, ratios in ranked]

    def search(index: int) -> bool:
        nonlocal steps
        if index == len(pins):
            return True
        for route, clock, ratios in options(index):
            steps += 1
            if steps > _ROUTE_SEARCH_LIMIT:
                return False
            new_clock = clock == len(clocks)
            previous = None if new_clock else clocks[clock]
            if new_clock:
                clocks.append(ratios)
            else:
                clocks[clock] = ratios
            taken.add(route.block)
            chosen.append((route, clock))
            if matchable(index + 1, taken) is None and search(index + 1):
                return True
            chosen.pop()
            taken.discard(route.block)
            if previous is None:
                clocks.pop()
            else:
                clocks[clock] = previous
        return False

    if not search(0):
        if steps > _ROUTE_SEARCH_LIMIT:
            raise cv.Invalid(
                "Could not assign PWM counters and clocks to the zephyr_pwm pins; "
                "use fewer pins or distinct frequencies"
            )
        raise cv.Invalid(
            f"The zephyr_pwm pins need more than the {max_clocks} free PWM counter "
            "clocks; use fewer distinct frequencies"
        )

    pwm_blocks: list[PWMBlock] = []
    pin_routes: dict[int, PWMPinRoute] = {}
    block_clocks: dict[int, int] = {}
    for (pin_number, period_ns), (route, clock) in sorted(
        zip(pins, chosen, strict=True), key=lambda item: item[1][0].block
    ):
        pwm_blocks.append(
            PWMBlock(id=route.block, period_ns=period_ns, pins=[pin_number])
        )
        pin_routes[pin_number] = route
        block_clocks[route.block] = clocks[clock][0]
    return pwm_blocks, pin_routes, block_clocks


def _allocate_blocks() -> None:
    zephyr_pwm_conf = fv.platform_entries(domain=OUTPUT_DOMAIN, platform=DOMAIN)

    if CORE.using_zephyr and zephyr_variant_family_name() == "infineon_psoc6":
        # The board devicetree can't be read before code generation installs the
        # Zephyr workspace; _psoc6_allocate_for_board() checks it then.
        platform_conf = fv.full_config.get().get(CORE.target_platform) or {}
        pwm_blocks, _get_data().pin_routes, _get_data().block_clocks = _psoc6_allocate(
            zephyr_pwm_conf,
            _psoc6_free_dividers(platform_conf),
            _psoc6_reserved_counters(platform_conf),
        )
        _get_data().psoc6_conf = zephyr_pwm_conf
    elif CORE.using_zephyr and zephyr_variant().pwm_pin_routes:
        pwm_blocks, _get_data().pin_routes, _ = _allocate_blocks_routed(
            zephyr_pwm_conf, zephyr_variant().pwm_pin_routes
        )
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
# The pwm_clock_dividers are 16-bit dividers: ratios 1 to 65536.
_PSOC6_MAX_DIV = 1 << 16


def _psoc6_period_cycles(period_ns: int, ratio: int) -> int:
    """The counter cycles that Zephyr's pwm_set() programs for period_ns: PDL's
    Cy_SysClk_PeriphGetFrequency() reports the divided clock rounded to integer
    Hz, and pwm_set() truncates period_ns * rate / NSEC_PER_SEC."""
    rate = (_PSOC6_CLK_PERI_HZ + ratio // 2) // ratio
    return period_ns * rate // 1_000_000_000


def _psoc6_clock_div_range(
    route: PWMPinRoute, period_ns: int
) -> tuple[int, int] | None:
    """The clk_peri division ratios that fit period_ns into the route's counter
    with at least 2 counts, lowest first, or None if none does. The counts only
    fall as the ratio rises, so the ratios form one range."""
    max_cycles = (1 << zephyr_variant().pwm_counter_bits[route.block]) - 1
    ratios = range(1, _PSOC6_MAX_DIV + 1)
    low = bisect.bisect_left(
        ratios, True, key=lambda r: _psoc6_period_cycles(period_ns, r) <= max_cycles
    )
    high = bisect.bisect_left(
        ratios, True, key=lambda r: _psoc6_period_cycles(period_ns, r) < 2
    )
    if low >= high:
        return None
    return ratios[low], ratios[high - 1]


def _psoc6_allocate(
    zephyr_pwm_conf: list[ConfigType],
    dividers: list[str],
    reserved: frozenset[int] | set[int] = frozenset(),
) -> tuple[list[PWMBlock], dict[int, PWMPinRoute], dict[int, tuple[str, int]]]:
    """Routed allocation whose routes are limited to the counters that can
    produce each frequency and are not reserved, with one of dividers per
    distinct division ratio; counters whose ratio ranges overlap share a divider
    when there are too few."""
    routes = {
        pin: tuple(route for route in pin_routes if route.block not in reserved)
        for pin, pin_routes in zephyr_variant().pwm_pin_routes.items()
    }
    for cfg in zephyr_pwm_conf:
        pin_number = cfg[CONF_PIN][CONF_NUMBER]
        if pin_number in routes and not routes[pin_number]:
            raise cv.Invalid(
                f"The PWM counters that reach pin {pin_number} are configured by "
                "`framework: overlays: app:`; choose another pin"
            )
    pwm_blocks, pin_routes, divs = _allocate_blocks_routed(
        zephyr_pwm_conf, routes, _psoc6_clock_div_range, len(dividers)
    )
    divider_for = dict(zip(sorted(set(divs.values())), dividers, strict=False))
    block_clocks = {block: (divider_for[div], div) for block, div in divs.items()}
    return pwm_blocks, pin_routes, block_clocks


def _psoc6_app_overlay(platform_conf: ConfigType) -> str:
    return platform_conf.get(CONF_FRAMEWORK, {}).get(CONF_OVERLAYS, {}).get("app", "")


def _psoc6_reserved_counters(platform_conf: ConfigType) -> set[int]:
    """The blocks whose pwmB_N or tcpwmB_N node the `framework: overlays: app:`
    text mentions: that overlay may configure the counter, so the allocation
    leaves it alone. The PWM overlay builder rejects a counter that the
    preprocessed overlay configures without naming it."""
    app_overlay = _psoc6_app_overlay(platform_conf)
    return {
        block
        for block, label in enumerate(_pwm_node_labels())
        if any(
            re.search(rf"\b{name}\b", app_overlay)
            for name in (label, label.replace("pwm", "tcpwm", 1))
        )
    }


def _psoc6_free_dividers(platform_conf: ConfigType) -> list[str]:
    """The variant's pwm_clock_dividers that the `framework: overlays: app:`
    overlay does not mention. This only sizes the validation's allocation, which
    can't read the devicetree yet; _psoc6_allocate_for_board() redoes it."""
    app_overlay = _psoc6_app_overlay(platform_conf)
    return [
        label
        for label in zephyr_variant().pwm_clock_dividers
        if not re.search(rf"\b{label}\b", app_overlay)
    ]


def _psoc6_unused_dividers(edt: Any) -> list[str]:
    """The variant's pwm_clock_dividers that the application devicetree without
    the PWM overlay (edt) leaves alone: not enabled, not referenced by any node's
    `clocks` and as the board devicetree has it. Reading the preprocessed tree
    means that macros in `framework: overlays: app:` can't hide a divider."""
    changed = get_labels_changed_from_board(zephyr_data()[KEY_BOARD], edt)
    referenced = edt_clock_sources(edt, enabled_only=False)
    return [
        label
        for label in zephyr_variant().pwm_clock_dividers
        if label not in changed
        and label not in referenced
        and (node := edt_node(edt, label)) is not None
        and node.status != "okay"
    ]


def _psoc6_configured_counter(edt: Any, changed: set[str], label: str) -> str | None:
    """pwmB_N's node or its tcpwmB_N parent if edt enables it or changes it from
    the board, else None."""
    for name in (label, label.replace("pwm", "tcpwm", 1)):
        node = edt_node(edt, name)
        if name in changed or (node is not None and node.status == "okay"):
            return name
    return None


def _psoc6_pre_pwm_edt(zephyr_pwm_conf: list[ConfigType], reserved: set[int]) -> Any:
    """The application devicetree without the PWM overlay, as far as code
    generation has produced it: the board, the component fragments so far and
    `framework: overlays: app:`, which is appended at the end of code
    generation. Placeholder nodes stand in for the pinctrl nodes of the
    counters that the pins may get (those that reach them, but not reserved)
    and that overlay doesn't label itself, so that its references to them
    resolve."""
    app_overlay = _psoc6_app_overlay(CORE.config[CORE.target_platform])
    labels = _pwm_node_labels()
    pin_routes = zephyr_variant().pwm_pin_routes
    blocks = {
        route.block
        for cfg in zephyr_pwm_conf
        for route in pin_routes.get(cfg[CONF_PIN][CONF_NUMBER], ())
        if route.block not in reserved
    }
    names = [f"{labels[block]}_default_custom" for block in sorted(blocks)]
    placeholders = "".join(
        f"\n  {name}: {name} {{ pinmux = <0>; }};"
        for name in names
        if not re.search(rf"\b{name}\s*:", app_overlay)
    )
    return get_app_edt(f"{app_overlay}\n&pinctrl {{{placeholders}\n}};")


def _psoc6_allocate_for_board() -> None:
    """Redo the PSOC 6 allocation once, at code generation, with the counters
    and clock dividers that the devicetree without the PWM overlay leaves
    alone, before to_code() fixes the counters in the generated C++."""
    data = _get_data()
    if (zephyr_pwm_conf := data.psoc6_conf) is None:
        return
    data.psoc6_conf = None
    named = _psoc6_reserved_counters(CORE.config[CORE.target_platform])
    edt = _psoc6_pre_pwm_edt(zephyr_pwm_conf, named)
    changed = get_labels_changed_from_board(zephyr_data()[KEY_BOARD], edt)
    reserved = named | {
        block
        for block, label in enumerate(_pwm_node_labels())
        if _psoc6_configured_counter(edt, changed, label)
    }
    try:
        data.pwm_blocks, data.pin_routes, data.block_clocks = _psoc6_allocate(
            zephyr_pwm_conf, _psoc6_unused_dividers(edt), reserved
        )
    except cv.Invalid as err:
        raise EsphomeError(
            f"{err.msg} (the board devicetree, an ESPHome component or "
            "`framework: overlays: app:` uses some of the PWM counters or clock "
            "dividers)"
        ) from err


def _psoc6_claim_pin(label: str, pin: int) -> bool:
    """Take pin for the PWM node label and return whether its output is inverted.

    Disables the board nodes whose pinctrl claims the pin, and rejects a counter
    that the board already uses through the legacy infineon,counter driver: both
    would program the same TCPWM counter. _psoc6_check_devicetree() checks the
    final devicetree again. A line_compl pin carries the inverted counter
    output."""
    from esphome.components.infineon.zephyr_variants.infineon_psoc6_family import (  # noqa: PLC0415
        claim_board_pin,
    )

    claim_board_pin(pin, "PWM", label)
    counter = label.replace("pwm", "counter", 1)
    if dts_node_enabled(zephyr_data()[KEY_BOARD], counter):
        raise EsphomeError(
            f"PWM pin {pin} needs TCPWM counter '{counter}', which the board "
            "devicetree enables as a counter"
        )
    zephyr_add_devicetree_check(_psoc6_check_devicetree)
    return _get_data().pin_routes[pin].complementary


def _psoc6_check_allocation_unused(edt: Any, labels: list[str]) -> None:
    """Reject a counter or divider of the allocation that the application
    devicetree without the PWM overlay (edt) configures after all, e.g. through
    a component fragment generated after the allocation: the PWM overlay would
    take it over."""
    data = _get_data()
    changed = get_labels_changed_from_board(zephyr_data()[KEY_BOARD], edt)
    unused = _psoc6_unused_dividers(edt)
    for block in data.pwm_blocks:
        label = labels[block.id]
        divider = data.block_clocks[block.id][0]
        if name := _psoc6_configured_counter(edt, changed, label):
            problem = f"TCPWM counter '{label}', but it already configures '{name}'"
        elif divider not in unused:
            problem = f"clock divider '{divider}', but it already uses it"
        else:
            continue
        port, pin = divmod(block.pins[0], zephyr_variant().gpio_port_width)
        raise EsphomeError(
            f"PWM pin P{port}.{pin} needs {problem} in the application devicetree "
            "(an ESPHome component or `framework: overlays: app:`); remove that "
            "configuration or choose another PWM pin"
        )


def _psoc6_check_devicetree(edt: Any) -> None:
    """Reject a final devicetree in which `framework: overlays: app:` or another
    overlay undoes what the PWM overlay set up for a counter: the PWM node,
    enabled with its parent counter, on the pin and divider it was given, the
    legacy counter node disabled, and the divider enabled at the chosen ratio
    for the PWM nodes only. claim_board_pin() checks the other pin users."""
    data = _get_data()
    labels = _pwm_node_labels()
    gpio_port_width = zephyr_variant().gpio_port_width
    pin_users: dict[str, set[int]] = {}
    for node_labels, pinmux in edt_pinmux_users(edt):
        pin_users.setdefault(node_labels[0], set()).add(
            (pinmux & 0xFF) * gpio_port_width + ((pinmux >> 8) & 0xFF)
        )
    enabled_consumers = edt_clock_sources(edt)
    users: dict[str, set[str]] = {}
    for block in data.pwm_blocks:
        users.setdefault(data.block_clocks[block.id][0], set()).add(labels[block.id])

    def enabled(label: str) -> bool:
        return (node := edt_node(edt, label)) is not None and node.status == "okay"

    def clock_paths(node: Any) -> list[str]:
        if (prop := node.props.get("clocks")) is None:
            return []
        entries = prop.val if isinstance(prop.val, list) else [prop.val]
        # phandle-array entries carry the node as .controller, phandles are nodes
        return [getattr(entry, "controller", entry).path for entry in entries]

    for block in data.pwm_blocks:
        label = labels[block.id]
        (pin,) = block.pins
        divider, ratio = data.block_clocks[block.id]
        port, pin_in_port = divmod(pin, gpio_port_width)
        div_node = edt_node(edt, divider)
        problem = None
        if not enabled(label) or not enabled(label.replace("pwm", "tcpwm", 1)):
            problem = f"'{label}' or its counter is disabled"
        elif pin_users.get(label) != {pin}:
            problem = f"'{label}' has a different pinctrl"
        elif div_node is None or clock_paths(edt_node(edt, label)) != [div_node.path]:
            problem = f"'{label}' has a different clock"
        elif enabled(counter := label.replace("pwm", "counter", 1)):
            problem = f"'{counter}' is enabled and programs the same counter"
        elif not enabled(divider) or (
            (prop := div_node.props.get("clock-div")) is None or prop.val != ratio
        ):
            problem = f"'{divider}' is not enabled with clock-div = <{ratio}>"
        elif other := enabled_consumers.get(divider, set()) - users[divider]:
            problem = f"'{min(other)}' also uses its clock divider '{divider}'"
        if problem:
            raise EsphomeError(
                f"PWM pin P{port}.{pin_in_port}: in the final devicetree, {problem} "
                "(an ESPHome component or `framework: overlays: app:` changes "
                "it); remove that change or choose another PWM pin"
            )


def _overlay_pwm_psoc6(pwm_blocks: list[PWMBlock], labels: list[str]) -> str:
    """PSOC 6 overlay: per counter, its own pinctrl node on the pin's TCPWM line
    function, the parent counter node (tcpwmB_N for pwmB_N) enabled, and a
    peripheral clock divider shared by the counters with the same ratio."""
    gpio_port_width = zephyr_variant().gpio_port_width
    pin_routes = _get_data().pin_routes
    include = "#include <zephyr/dt-bindings/pinctrl/ifx_cat1-pinctrl.h>"
    pinctrls = []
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
    pinctrl_part = f"""
        &pinctrl {{
         {"\n".join(pinctrls)}
        }};"""
    # The pinctrl nodes go in first, so that references from
    # `framework: overlays: app:` to their labels resolve.
    _psoc6_check_allocation_unused(get_app_edt(f"{include}\n{pinctrl_part}"), labels)
    block_clocks = _get_data().block_clocks
    parts = [include]
    for block in pwm_blocks:
        label = labels[block.id]
        parts.append(f"""
        &{label.replace("pwm", "tcpwm", 1)} {{
            status = "okay";
        }};

        &{label} {{
            status = "okay";
            pinctrl-0 = <&{label}_default_custom>;
            pinctrl-names = "default";
            clocks = <&{block_clocks[block.id][0]}>;
        }};""")
    parts.extend(
        f"""
        &{divider} {{
            status = "okay";
            clock-div = <{div}>;
        }};"""
        for divider, div in sorted(set(block_clocks.values()))
    )
    parts.append(pinctrl_part)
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


# After the other components have generated their devicetree fragments, which
# the PSOC 6 allocation reads, so the result doesn't depend on the YAML order.
@coroutine_with_priority(CoroPriority.LATE)
async def to_code(config: ConfigType) -> None:
    zephyr_add_prj_conf("PWM", True)
    if CORE.using_zephyr and zephyr_variant_family_name() == "infineon_psoc6":
        _psoc6_allocate_for_board()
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
