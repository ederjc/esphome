"""Code shared by Infineon PSoC 6 variants."""

import esphome.codegen as cg
from esphome.components.zephyr import zephyr_add_prj_conf
from esphome.components.zephyr.variants import mcuboot_or_none
import esphome.config_validation as cv
from esphome.types import ConfigType

FAMILY = "infineon_psoc6"
AI_KIT_BOARD = "cy8ckit_062s2_ai"
ADDITIONAL_FRAMEWORK_PROJECTS = frozenset({"hal_infineon"})
CPU_ARCH = "arm"
DTS_HAL_MODULES = ("hal_infineon",)
PIN_NOTATION = "dotted"
USB_UART_TYPE = None
# See ZephyrVariant.has_poweroff, poweroff_rtc_compatible and poweroff_wakeup_pins.
# sys_poweroff() enters Hibernate, which an RTC alarm or the P0.4/P1.4 wakeup pins
# of PSOC 6 02 devices end with a reset.
HAS_POWEROFF = True
POWEROFF_RTC_COMPATIBLE = "infineon,rtc"
POWEROFF_WAKEUP_PINS = (4, 12)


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
