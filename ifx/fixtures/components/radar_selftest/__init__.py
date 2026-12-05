"""Fixture-only adapter for unattended radar processing on the PSoC 6."""

import esphome.codegen as cg
from esphome.components import binary_sensor, sensor
import esphome.config_validation as cv
from esphome.const import CONF_ID

AUTO_LOAD = ["infineon_bgt60tr13c", "spi", "sensor", "binary_sensor"]

radar_ns = cg.esphome_ns.namespace("radar_selftest")
RadarSelfTest = radar_ns.class_("RadarSelfTest", cg.PollingComponent)

CONFIG_SCHEMA = cv.Schema(
    {
        cv.GenerateID(): cv.declare_id(RadarSelfTest),
        cv.Required("presence"): binary_sensor.binary_sensor_schema(),
        cv.Required("distance"): sensor.sensor_schema(),
        cv.Required("motion"): sensor.sensor_schema(),
    }
).extend(cv.COMPONENT_SCHEMA)


async def to_code(config):
    var = cg.new_Pvariable(config[CONF_ID])
    await cg.register_component(var, config)
    cg.add(
        var.set_presence_sensor(
            await binary_sensor.new_binary_sensor(config["presence"])
        )
    )
    cg.add(var.set_distance_sensor(await sensor.new_sensor(config["distance"])))
    cg.add(var.set_range_motion_sensor(await sensor.new_sensor(config["motion"])))
