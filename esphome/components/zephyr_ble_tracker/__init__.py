"""BLE scanner for Zephyr targets (BLEHub on the Zephyr Bluetooth host).

Scan modes:
  continuous: true  — scan runs forever; never stops automatically.
  continuous: false — a started scan runs for `duration`, then stops. The first
                      start is external too; nothing starts a non-continuous
                      scan on boot — use the zephyr_ble_tracker.start_scan
                      action (e.g. from api: on_client_connected:).
"""

from esphome import automation
import esphome.codegen as cg
from esphome.components import ble_device_base, ota
from esphome.components.ble_device_base import automation as ble_automation
from esphome.components.const import CONF_ON_SCAN_END, CONF_SCAN_PARAMETERS, CONF_WINDOW
from esphome.components.nrf52.framework import (
    bluetooth_west_projects,
    include_west_project,
)
from esphome.components.zephyr import (
    zephyr_add_prj_conf,
    zephyr_data,
    zephyr_framework_type,
    zephyr_variant,
    zephyr_variant_family_module,
    zephyr_variant_name,
)
from esphome.components.zephyr.const import KEY_BOARD
import esphome.config_validation as cv
from esphome.const import (
    CONF_ACTIVE,
    CONF_CONTINUOUS,
    CONF_DURATION,
    CONF_ID,
    CONF_INTERVAL,
    Framework,
)
from esphome.core import CORE
from esphome.types import ConfigType

AUTO_LOAD = ["ble_device_base"]
CODEOWNERS = ["@ederjc"]
DOMAIN = "zephyr_ble_tracker"

ble_device_base.register_hub_provider(DOMAIN)

zephyr_ble_tracker_ns = cg.esphome_ns.namespace(DOMAIN)
ZephyrBLETracker = zephyr_ble_tracker_ns.class_(
    "ZephyrBLETracker", ble_device_base.BLEHub, cg.Component
)
BLEEndOfScanTrigger = ble_automation.BLEEndOfScanTrigger


def _validate_variant(config: ConfigType) -> ConfigType:
    # Variants that declare a Bluetooth controller, the zephyr_ble_server rule.
    # The standalone `platform: nrf52` target has no variant and is not
    # supported yet: nothing has compiled the tracker for it.
    variant = zephyr_variant()
    if variant is None or "ble" not in variant.transports:
        name = zephyr_variant_name() or CORE.target_platform
        raise cv.Invalid(f"{DOMAIN} is not supported on '{name}'")
    family_module = zephyr_variant_family_module()
    if (check_board := getattr(family_module, "ble_check_board", None)) is not None:
        check_board(zephyr_data()[KEY_BOARD])
    return config


# interval 100 ms with the shared 30 ms window, a 30 % duty cycle: the
# rp2_ble_tracker and bk72xx_ble_tracker defaults. On a Wi-Fi + Bluetooth combo
# chip (CYW43439) this leaves the shared 2.4 GHz radio mostly to Wi-Fi.
# Converted to the controller's 0.625 ms units in to_code(). `active` defaults
# on for esp32_ble_tracker parity; it adds scan request TX and roughly doubles
# the reports through the queue, so `active: false` is the lighter choice when
# scan response data is not needed.
SCAN_PARAMETERS_SCHEMA = ble_device_base.scan_parameters_schema("100ms")

CONFIG_SCHEMA = cv.All(
    cv.Schema(
        {
            cv.GenerateID(): cv.declare_id(ZephyrBLETracker),
            cv.Optional(CONF_SCAN_PARAMETERS, default={}): SCAN_PARAMETERS_SCHEMA,
            **ble_automation.ADVERTISE_TRIGGERS_SCHEMA,
            cv.Optional(CONF_ON_SCAN_END): ble_automation.scan_end_trigger_schema(
                BLEEndOfScanTrigger
            ),
        }
    ).extend(cv.COMPONENT_SCHEMA),
    cv.only_with_framework(Framework.ZEPHYR),
    _validate_variant,
)


async def to_code(config: ConfigType) -> None:
    # Selects the BLEHub alias arm in ble_device_base/ble_hub_impl.h.
    cg.add_define("USE_ZEPHYR_BLE_TRACKER")
    # The Zephyr host reports advertisement and scan response separately.
    cg.add_define("USE_BLE_SCAN_RESPONSE_MERGER")

    zephyr_add_prj_conf("BT", True)
    zephyr_add_prj_conf("BT_OBSERVER", True)
    if zephyr_framework_type() == "ncs":
        # As zephyr_ble_server: NCS builds need the Bluetooth controller projects.
        for project in bluetooth_west_projects():
            include_west_project(project)

    var = cg.new_Pvariable(config[CONF_ID])
    await cg.register_component(var, config)

    # Get notified when an OTA update starts, to pause scanning (esp32_ble_tracker parity)
    ota.request_ota_state_listeners()

    scan = config[CONF_SCAN_PARAMETERS]
    cg.add(var.set_scan_interval(ble_device_base.to_ble_units(scan[CONF_INTERVAL])))
    cg.add(var.set_scan_window(ble_device_base.to_ble_units(scan[CONF_WINDOW])))
    cg.add(var.set_scan_duration(scan[CONF_DURATION].total_milliseconds))
    cg.add(var.set_scan_active(scan[CONF_ACTIVE]))
    cg.add(var.set_configured_continuous(scan[CONF_CONTINUOUS]))

    await ble_automation.advertise_triggers_to_code(config, var)

    for conf in config.get(CONF_ON_SCAN_END, []):
        await ble_automation.scan_end_trigger_to_code(conf, var)


ble_automation.register_start_scan_action(
    "zephyr_ble_tracker.start_scan", ZephyrBLETracker
)


automation.register_apply_action(
    "zephyr_ble_tracker.stop_scan",
    automation.maybe_simple_id(
        cv.Schema(
            {
                cv.GenerateID(): cv.use_id(ZephyrBLETracker),
            }
        )
    ),
    automation.ApplyCall("stop_scan()"),
)
