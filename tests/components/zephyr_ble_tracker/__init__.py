"""Build the tracker's scan state machine on the host against a fake bt_host."""

import esphome.codegen as cg
import esphome.config_validation as cv
from esphome.types import ConfigType
from tests.testing_helpers import ComponentManifestOverride


def override_manifest(manifest: ComponentManifestOverride) -> None:
    # The real schema requires a Zephyr variant with a Bluetooth controller.
    manifest.config_schema = cv.Schema({})

    async def to_code_testing(config: ConfigType) -> None:
        cg.add_define("USE_ZEPHYR_BLE_TRACKER")
        cg.add_define("USE_BLE_SCAN_RESPONSE_MERGER")

    manifest.to_code = to_code_testing
