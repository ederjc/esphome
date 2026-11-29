import esphome.codegen as cg
from esphome.components import binary_sensor
import esphome.config_validation as cv
from esphome.const import DEVICE_CLASS_PRESENCE, ICON_MOTION_SENSOR
import esphome.final_validate as fv
from esphome.types import ConfigType

from . import BGT60TR13C, CONF_INFINEON_BGT60TR13C_ID, require_range_processing

DEPENDENCIES = ["infineon_bgt60tr13c"]

CONF_PRESENCE = "presence"

CONFIG_SCHEMA = cv.Schema(
    {
        cv.GenerateID(): cv.declare_id(cg.EntityBase),
        cv.GenerateID(CONF_INFINEON_BGT60TR13C_ID): cv.use_id(BGT60TR13C),
        cv.Optional(CONF_PRESENCE): binary_sensor.binary_sensor_schema(
            device_class=DEVICE_CLASS_PRESENCE,
            icon=ICON_MOTION_SENSOR,
        ),
    }
)


def _final_validate(config: ConfigType) -> ConfigType:
    if CONF_PRESENCE in config:
        full_config = fv.full_config.get()
        parent_id = config[CONF_INFINEON_BGT60TR13C_ID]
        parent = full_config.get_config_for_path(
            full_config.get_path_for_id(parent_id)[:-1]
        )
        require_range_processing(parent)
    return config


FINAL_VALIDATE_SCHEMA = _final_validate


async def to_code(config: ConfigType) -> None:
    if presence := config.get(CONF_PRESENCE):
        parent = await cg.get_variable(config[CONF_INFINEON_BGT60TR13C_ID])
        sensor = await binary_sensor.new_binary_sensor(presence)
        cg.add(parent.set_presence_sensor(sensor))
