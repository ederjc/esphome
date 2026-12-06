# PSOC 6 for ESPHome

This fork targets the Infineon CY8CKIT-062S2-AI using the ESPHome
Zephyr backend and mainline Zephyr (4.5.0 or later). The YAML platform is
`infineon:`, the variant is `CY8C624A`, and the Zephyr board is
`cy8ckit_062s2_ai`.

- Track milestones and work in the [PSOC 6 GitHub Project](https://github.com/users/ederjc/projects/1).
- Read [fork conventions](CONVENTIONS.md) before starting a topic branch or PR.
- Follow [hardware testing](HARDWARE_TESTING.md) to use the shared kit and collect evidence.
- Follow [upstreaming](UPSTREAMING.md) to keep changes portable without opening upstream PRs.
- See [BMM350 topology and verification](BMM350.md) for the portable magnetometer
  component and credential-free board fixture.
- See [MCUboot and native OTA](OTA.md) for the flash layout, signing key,
  factory HEX and image confirmation.

- See [ADC and PWM](ADC_PWM.md) for the SAR ADC pins and range and the
  TCPWM PWM outputs.
- See [RTC, deep sleep and USB](RTC_DEEP_SLEEP.md) for the `zephyr_rtc` time
  platform, Hibernate `deep_sleep`, the USB CDC-ACM implementation and the console-only
  hardware test procedure.

- See the [bounded stereo PDM implementation](zephyr-pdm-v1/README.md) for the
  separate Zephyr PDMv1 patch, credential-free fixture and remaining bench gate.
- See [BLE scanning](BLE.md) for the Zephyr BLE tracker, CYW43439 Bluetooth
  wiring, Wi-Fi coexistence fixture and hardware test procedure.

## Zephyr reference

Existing release fixtures pin the annotated Zephyr fork tag `ifx-psoc6-v4.5.0-int.1`
(`9f7b86f7419`, on `ifx/v4.5.0`). It contains the feature tags `core.1`,
`pdm.3`, `pwm.1`, `ota.2` and `rtc.1`, and the Bluetooth board change. The
[fork CI](../.github/workflows/ifx-ci.yml) fails if the tag moves, and
[`integration-ci.yaml`](integration-ci.yaml) compiles MCUboot, Wi-Fi with
the native API and OTA, the BLE tracker, PDM with sound level, the I2C
sensors, PWM, ADC, the RTC and deep sleep in one image. The radar, pin wake
and SCB fixtures still build separately. Use a tag, not a branch: ESPHome fetches a branch again
only after `framework: refresh:` (one day by default). To move to a new
integration tag, rerun the hardware gates on it and update the fixtures, the
CI check and this section together.

USB CDC and USB-logged PDM fixtures pin the annotated integration tag
`ifx-psoc6-v4.5.0-int.2` (`3421d7c0d7721a3fe1ea1e53f4ceb3675d39e97e`).
It adds the reviewed USBFS driver and board clocks to `int.1`. Fork CI checks
both tags against their exact commits. The USBFS sources match the qualified
HIL inputs apart from a comment spelling correction; logger, echo, target
reset, software reconnect, endpoint halt/bus reset, suspend/resume and
PDM/audio coexistence passed.

## Milestones

- **M0 — Infrastructure:** fork conventions, focused CI, and a native Windows build and test setup.
- **M1 — Platform:** boot, GPIO, the SCB5 console, flash preferences, watchdog,
  RNG, reset reason, unique ID, Wi-Fi, native API, native ESPHome OTA with
  MCUboot, I²C and UART. SPI arrives with radar; PWM, ADC, USB-CDC, deep sleep,
  BLE and RTC are deferred.
- **M2 — Onboard sensors:** DPS368, BMI270, BMM350, PDM microphone with sound
  level, then BGT60TR13C radar over SPI with open-source presence and distance
  processing.

## Wi-Fi build smoke test

On `cy8ckit_062s2_ai`, adding `wifi:` selects Zephyr's AIROC driver for
the onboard CYW43439 Murata Type 1YN. The SDIO overlay and the module's
[firmware and regulatory blob](https://github.com/zephyrproject-rtos/hal_infineon/blob/eae914ed1ad0b54af28191d13da9b8e98fb5cb2b/zephyr/module.yml#L343-L387)
are requested only for Wi-Fi builds. The
[Infineon BSP](https://github.com/Infineon/TARGET_CY8CKIT-062S2-AI/blob/master/config/design.modus)
defines the kit wiring; the
[Zephyr PSoC 6 reference board](https://github.com/zephyrproject-rtos/zephyr/tree/v4.5.0/boards/infineon/cy8cproto_062_4343w)
provides the SDHC0 pinmux and clock setup.

Compile the [smoke fixture](../tests/components/infineon/test-wifi.zephyr.yaml)
with `python -m esphome compile tests/components/infineon/test-wifi.zephyr.yaml`.
It has no credentials and does not ask ESPHome to connect at boot. The
[native API fixture](../tests/components/infineon/test-api.zephyr.yaml)
extends it with `api:` and uses the existing Zephyr BSD sockets backend.
Compile it with `python -m esphome compile tests/components/infineon/test-api.zephyr.yaml`.
These fixtures are for build checks, not hardware tests. The API fixture
does not enable encryption; do not deploy it.

## CI

The [fork workflow](../.github/workflows/ifx-ci.yml) runs on PRs into `ifx/dev`
and pushes to it. It checks Python lint and formatting, selected YAML, and
Zephyr/platform unit tests. Once the Infineon platform is present, CI requires
`tests/components/infineon/test.zephyr.yaml` and compiles it with the managed
Zephyr SDK and west workspace. CI does not flash devices. Disable inherited
upstream workflows in the fork's GitHub Actions settings; keep their files unchanged.

## Device Builder

The CY8CKIT-062S2-AI is listed under the **PSoC 6** board filter in the
`ederjc/device-builder` fork. Generated configurations pin the Zephyr
integration tag and can include Wi-Fi and the native API. They intentionally
omit `ota:`: native OTA also requires an MCUboot layout and an owner-managed
production signing key.

The frontend is packaged separately from ESPHome. Installing this ESPHome fork
alone does not update the dashboard UI; use a Device Builder installation that
includes the matching frontend bundle and backend dependency from the `ederjc`
forks.

Use KitProg3/OpenOCD for initial programming as described in
[hardware testing](HARDWARE_TESTING.md). The Device Builder's browser-based
serial detection does not identify PSoC 6, and the Device Builder flash and OTA
paths have not been hardware-qualified. A successful compile is not hardware
verification.
