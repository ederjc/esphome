from esphome.loader import FileResource
from tests.testing_helpers import ComponentManifestOverride


def override_manifest(manifest: ComponentManifestOverride) -> None:
    # The host has no deep sleep platform to link the component against; the tests
    # cover the platform-free RTC wakeup timing only
    manifest.resources = [
        FileResource("esphome.components.deep_sleep", "rtc_wake.h"),
    ]
