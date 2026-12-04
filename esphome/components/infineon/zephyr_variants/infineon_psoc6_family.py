"""Code shared by Infineon PSoC 6 variants."""

import esphome.codegen as cg
from esphome.components.zephyr import (
    get_enabled_pinmux_users,
    zephyr_add_prj_conf,
    zephyr_data,
    zephyr_variant,
)
from esphome.components.zephyr.const import KEY_BOARD
import esphome.config_validation as cv
from esphome.core import CORE, EsphomeError
from esphome.types import ConfigType

FAMILY = "infineon_psoc6"
AI_KIT_BOARD = "cy8ckit_062s2_ai"
ADDITIONAL_FRAMEWORK_PROJECTS = frozenset({"hal_infineon"})
CPU_ARCH = "arm"
DTS_HAL_MODULES = ("hal_infineon",)
PIN_NOTATION = "dotted"
USB_UART_TYPE = None
HAS_POWEROFF = False


def wifi_check_board(board: str) -> None:
    if board != AI_KIT_BOARD:
        raise cv.Invalid(f"Wi-Fi is only supported on the {AI_KIT_BOARD!r} board")


def bootloader(advanced: ConfigType) -> str:
    return ""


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


def release_board_pin(pin_num: int, user: str) -> list[str]:
    """Return the enabled board nodes whose pinctrl claims pin_num, so that user
    (e.g. "ADC") can disable them and take the pin. On cy8ckit_062s2_ai, SCB1's
    UART owns P10.0 and P10.1. A UART that logger or uart uses, or a configured
    component that owns the pin (component_pins, e.g. Wi-Fi or the PDM
    microphone), is an error instead: it would drive the pin."""
    port, pin = divmod(pin_num, zephyr_variant().gpio_port_width)
    for key, owned in zephyr_variant().component_pins.items():
        if pin_num in owned and _component_configured(key):
            raise EsphomeError(
                f"{user} pin P{port}.{pin} is used by '{key}'; "
                f"choose another {user} pin"
            )
    labels: list[str] = []
    in_use = _uart_labels_in_use()
    for node_labels, pinmux in get_enabled_pinmux_users(zephyr_data()[KEY_BOARD]):
        # DT_CAT1_PINMUX(port, pin, hsiom): port in bits 7:0, pin in bits 15:8.
        if (pinmux & 0xFF, (pinmux >> 8) & 0xFF) != (port, pin):
            continue
        if conflict := in_use.intersection(node_labels):
            raise EsphomeError(
                f"{user} pin P{port}.{pin} is also used by '{min(conflict)}'; "
                f"choose another {user} pin or UART"
            )
        if node_labels[0] not in labels:
            labels.append(node_labels[0])
    return labels
