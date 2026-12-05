import esphome.codegen as cg
from esphome.components import sensor
import esphome.config_validation as cv
from esphome.const import (
    DEVICE_CLASS_DISTANCE,
    STATE_CLASS_MEASUREMENT,
    UNIT_HERTZ,
    UNIT_METER,
)
import esphome.final_validate as fv
from esphome.types import ConfigType

from . import (
    BGT60TR13C,
    CONF_INFINEON_BGT60TR13C_ID,
    CONF_REGISTERS,
    CONF_REGISTERS_FILE,
    require_range_processing,
)

DEPENDENCIES = ["infineon_bgt60tr13c"]

CONF_FRAME_RATE = "frame_rate"
CONF_SIGNAL_RMS = "signal_rms"
CONF_MOTION_RMS = "motion_rms"
CONF_DISTANCE = "distance"
CONF_RANGE_MOTION = "range_motion"

CONFIG_SCHEMA = cv.Schema(
    {
        cv.GenerateID(CONF_INFINEON_BGT60TR13C_ID): cv.use_id(BGT60TR13C),
        cv.Optional(CONF_FRAME_RATE): sensor.sensor_schema(
            unit_of_measurement=UNIT_HERTZ,
            accuracy_decimals=2,
            state_class=STATE_CLASS_MEASUREMENT,
            icon="mdi:speedometer",
        ),
        cv.Optional(CONF_SIGNAL_RMS): sensor.sensor_schema(
            accuracy_decimals=2,
            state_class=STATE_CLASS_MEASUREMENT,
            icon="mdi:radar",
        ),
        cv.Optional(CONF_MOTION_RMS): sensor.sensor_schema(
            accuracy_decimals=2,
            state_class=STATE_CLASS_MEASUREMENT,
            icon="mdi:motion-sensor",
        ),
        cv.Optional(CONF_DISTANCE): sensor.sensor_schema(
            device_class=DEVICE_CLASS_DISTANCE,
            unit_of_measurement=UNIT_METER,
            accuracy_decimals=2,
            state_class=STATE_CLASS_MEASUREMENT,
            icon="mdi:signal-distance-variant",
        ),
        cv.Optional(CONF_RANGE_MOTION): sensor.sensor_schema(
            accuracy_decimals=2,
            state_class=STATE_CLASS_MEASUREMENT,
            icon="mdi:motion-sensor",
        ),
    }
)


def _final_validate(config: ConfigType) -> ConfigType:
    full_config = fv.full_config.get()
    parent_id = config[CONF_INFINEON_BGT60TR13C_ID]
    parent = full_config.get_config_for_path(
        full_config.get_path_for_id(parent_id)[:-1]
    )
    if CONF_DISTANCE in config or CONF_RANGE_MOTION in config:
        require_range_processing(parent)
    if CONF_REGISTERS not in parent:
        raise cv.Invalid(
            f"Radar sensors need acquisition: configure '{CONF_REGISTERS}' or "
            f"'{CONF_REGISTERS_FILE}' on '{parent_id}'; the diagnostic mode "
            "publishes nothing"
        )
    return config


FINAL_VALIDATE_SCHEMA = _final_validate


async def to_code(config: ConfigType) -> None:
    parent = await cg.get_variable(config[CONF_INFINEON_BGT60TR13C_ID])
    if frame_rate := config.get(CONF_FRAME_RATE):
        cg.add(parent.set_frame_rate_sensor(await sensor.new_sensor(frame_rate)))
    if signal_rms := config.get(CONF_SIGNAL_RMS):
        cg.add(parent.set_signal_rms_sensor(await sensor.new_sensor(signal_rms)))
    if motion_rms := config.get(CONF_MOTION_RMS):
        cg.add(parent.set_motion_rms_sensor(await sensor.new_sensor(motion_rms)))
    if distance := config.get(CONF_DISTANCE):
        cg.add(parent.set_distance_sensor(await sensor.new_sensor(distance)))
    if range_motion := config.get(CONF_RANGE_MOTION):
        cg.add(parent.set_range_motion_sensor(await sensor.new_sensor(range_motion)))
