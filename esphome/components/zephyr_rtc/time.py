from esphome import automation
import esphome.codegen as cg
from esphome.components import time
from esphome.components.zephyr import zephyr_require_rtc
import esphome.config_validation as cv
from esphome.const import CONF_ID, Toolchain
from esphome.types import ConfigType

DEPENDENCIES = ["zephyr"]

zephyr_rtc_ns = cg.esphome_ns.namespace("zephyr_rtc")
ZephyrRTC = zephyr_rtc_ns.class_("ZephyrRTC", time.RealTimeClock)

CONFIG_SCHEMA = cv.All(
    time.TIME_SCHEMA.extend(
        {
            cv.GenerateID(): cv.declare_id(ZephyrRTC),
        }
    ),
    cv.only_with_toolchain(Toolchain.ZEPHYR),
)

ZEPHYR_RTC_ACTION_SCHEMA = automation.maybe_simple_id(
    {
        cv.GenerateID(): cv.use_id(ZephyrRTC),
    }
)

automation.register_apply_action(
    "zephyr_rtc.write_time",
    ZEPHYR_RTC_ACTION_SCHEMA,
    automation.ApplyCall("write_time()"),
)

automation.register_apply_action(
    "zephyr_rtc.read_time",
    ZEPHYR_RTC_ACTION_SCHEMA,
    automation.ApplyCall("read_time()"),
)


async def to_code(config: ConfigType) -> None:
    # Raises when the board devicetree has no RTC
    zephyr_require_rtc("zephyr_rtc")
    var = cg.new_Pvariable(config[CONF_ID])
    await cg.register_component(var, config)
    await time.register_time(var, config)
