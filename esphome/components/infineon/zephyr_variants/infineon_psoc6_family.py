"""Code shared by Infineon PSoC 6 variants."""

from typing import Any

import esphome.codegen as cg
from esphome.components.zephyr import (
    get_enabled_pinmux_users,
    zephyr_add_devicetree_check,
    zephyr_add_overlay,
    zephyr_add_prj_conf,
    zephyr_data,
    zephyr_variant,
)
from esphome.components.zephyr.const import KEY_BOARD
from esphome.components.zephyr.dts_lookup import (
    edt_pinmux_users,
    get_i2c_controller_labels,
    get_spi_controller_labels,
)
from esphome.components.zephyr.variants import mcuboot_or_none
import esphome.config_validation as cv
from esphome.core import CORE, EsphomeError
from esphome.types import ConfigType

FAMILY = "infineon_psoc6"
AI_KIT_BOARD = "cy8ckit_062s2_ai"
ADDITIONAL_FRAMEWORK_PROJECTS = frozenset({"hal_infineon"})
CPU_ARCH = "arm"
DTS_HAL_MODULES = ("hal_infineon",)
PIN_NOTATION = "dotted"
USB_UART_TYPE = "cdc_acm"
# See ZephyrVariant.has_poweroff, poweroff_rtc_compatible and poweroff_wakeup_pins.
# sys_poweroff() enters Hibernate, which an RTC alarm or the P0.4/P1.4 wakeup pins
# of PSOC 6 02 devices end with a reset.
HAS_POWEROFF = True
POWEROFF_RTC_COMPATIBLE = "infineon,rtc"
POWEROFF_WAKEUP_PINS = (4, 12)
# The synchronous network OTA handler overflows Zephyr's 4096-byte main-thread stack.
MAIN_STACK_SIZE: int = 8192


def wifi_check_board(board: str) -> None:
    if board != AI_KIT_BOARD:
        raise cv.Invalid(f"Wi-Fi is only supported on the {AI_KIT_BOARD!r} board")


def ble_check_board(board: str) -> None:
    if board != AI_KIT_BOARD:
        raise cv.Invalid(f"Bluetooth is only supported on the {AI_KIT_BOARD!r} board")


def bootloader(advanced: ConfigType) -> str:
    return mcuboot_or_none(advanced)


def to_code(config: ConfigType) -> None:
    cg.add_build_flag("-DUSE_ZEPHYR_VARIANT_FAMILY_INFINEON_PSOC6")
    zephyr_add_prj_conf("CPP", True)
    zephyr_add_prj_conf("REQUIRES_FULL_LIBCPP", True)
    zephyr_add_prj_conf("FPU", True)
    zephyr_add_prj_conf("REBOOT", True)


def _uart_labels_in_use() -> set[str]:
    """Devicetree labels of the UARTs that logger and uart enable."""
    ports = [uart_config.get("port") for uart_config in CORE.config.get("uart") or []]
    if logger_config := CORE.config.get("logger"):
        ports.append(logger_config.get("hardware_uart"))
    static_labels = zephyr_variant().uart_node_labels
    labels = set()
    for port in ports:
        if not isinstance(port, str):
            continue
        if port.startswith("&"):
            labels.add(port[1:])
        elif port in static_labels:
            labels.add(static_labels[port])
    return labels


def _entries(domain: str) -> list[ConfigType]:
    conf = CORE.config.get(domain) or []
    return conf if isinstance(conf, list) else [conf]


def _controller_labels_in_use() -> set[str]:
    """Devicetree labels of the UART, I2C and SPI controllers that ESPHome
    enables: their board pinctrl pins stay with them. The bus labels resolve as
    in i2c and spi to_code (an explicit label, else the first controller)."""
    labels = _uart_labels_in_use()
    board = zephyr_data()[KEY_BOARD]
    for entry in _entries("i2c"):
        if label := entry.get("dts_node_override"):
            labels.add(label)
        elif defaults := get_i2c_controller_labels(board):
            labels.add(defaults[0])
    for entry in _entries("spi"):
        if entry.get("interface_index") is None:
            continue  # software SPI
        if (interface := entry.get("interface")) not in (None, "hardware", "any"):
            labels.add(interface)
        elif defaults := get_spi_controller_labels(board):
            labels.add(defaults[0])
    return labels


def _component_configured(key: str) -> bool:
    """Whether the "domain" or "domain.platform" component_pins key is configured."""
    domain, _, platform = key.partition(".")
    if (conf := CORE.config.get(domain)) is None:
        return False
    if not platform:
        return True
    entries = conf if isinstance(conf, list) else [conf]
    return any(
        isinstance(entry, dict) and entry.get("platform") == platform
        for entry in entries
    )


def _pin_name(pin_num: int) -> str:
    port, pin = divmod(pin_num, zephyr_variant().gpio_port_width)
    return f"P{port}.{pin}"


def _pinmux_pin(pinmux: int) -> int:
    """The pin number of a DT_CAT1_PINMUX(port, pin, hsiom) cell: port in bits
    7:0, pin in bits 15:8."""
    return (pinmux & 0xFF) * zephyr_variant().gpio_port_width + ((pinmux >> 8) & 0xFF)


def _claimed_pins() -> dict[int, tuple[str, str | None]]:
    """Pin number -> (user, the label of the node that may claim it, or None)."""
    return CORE.data.setdefault(FAMILY, {}).setdefault("claimed_pins", {})


def claim_board_pin(pin_num: int, user: str, owner: str | None = None) -> None:
    """Take pin_num for user (e.g. "ADC"): disable the enabled board nodes whose
    pinctrl claims it, e.g. SCB1's UART on P10.0 and P10.1 of cy8ckit_062s2_ai,
    and check the final devicetree once the overlays are complete: there, only
    the node labeled owner (None: no node) may claim the pin through its
    pinctrl. A UART, I2C or SPI controller that ESPHome uses (logger, uart, i2c,
    spi), or a configured component that owns the pin (component_pins, e.g.
    Wi-Fi or the PDM microphone), is an error instead: it would drive the pin."""
    pin_name = _pin_name(pin_num)
    for key, owned in zephyr_variant().component_pins.items():
        if pin_num in owned and _component_configured(key):
            raise EsphomeError(
                f"{user} pin {pin_name} is used by '{key}'; choose another {user} pin"
            )
    _claimed_pins()[pin_num] = (user, owner)
    zephyr_add_devicetree_check(_check_claimed_pins)
    labels: list[str] = []
    in_use = _controller_labels_in_use()
    for node_labels, pinmux in get_enabled_pinmux_users(zephyr_data()[KEY_BOARD]):
        if _pinmux_pin(pinmux) != pin_num:
            continue
        if conflict := in_use.intersection(node_labels):
            raise EsphomeError(
                f"{user} pin {pin_name} is also used by '{min(conflict)}'; "
                f"choose another {user} pin"
            )
        if node_labels[0] not in labels:
            labels.append(node_labels[0])
    for label in labels:
        # A path reference for a node without labels
        ref = f"&{{{label}}}" if label.startswith("/") else f"&{label}"
        zephyr_add_overlay(f'{ref} {{ status = "disabled"; }};')


def _check_claimed_pins(edt: Any) -> None:
    """Reject a final devicetree in which a node other than its owner claims a
    pin that claim_board_pin() took: a generated fragment (e.g. an SPI bus
    enable) or `framework: overlays: app:`, applied after the generated
    disables, enabled it."""
    claimed = _claimed_pins()
    for node_labels, pinmux in edt_pinmux_users(edt):
        pin_num = _pinmux_pin(pinmux)
        if pin_num not in claimed:
            continue
        user, owner = claimed[pin_num]
        if owner not in node_labels:
            raise EsphomeError(
                f"{user} pin {_pin_name(pin_num)} is also used by "
                f"'{node_labels[0]}', which the final devicetree enables (an "
                "ESPHome component or `framework: overlays: app:` configures "
                f"it); choose another {user} pin"
            )
