# CY8CKIT-062S2-AI hardware-in-the-loop tests

These pytest tests program a real CY8CKIT-062S2-AI through KitProg3, read the
console and check the results against plausible ranges. They are skipped
unless you pass `--hil`, so the normal `pytest` run does not collect them; the
repository's `testpaths` excludes `ifx/`.

Each test:

1. builds an existing compile fixture;
2. programs it over SWD and resets it;
3. reads a fresh boot marker and the sensor values from the console;
4. erases the application slot from the end of the recovery image to the
   settings partition, reflashes the recovery image and waits for three
   heartbeats;
5. writes sanitized JSON evidence.

All values and heartbeats must come from a single boot: another boot marker or
Zephyr banner during a capture fails the test. If the console cannot be opened,
the test image is not programmed. If recovery fails, the runner still tries to
program the recovery image and leaves the target running. Images must lie in the
application slot below the settings partition at `0x101F0000`, which is never
erased.

The whole session holds an exclusive lock on
`/tmp/ifxhome-cy8ckit-062s2-ai.lock`.

## Before running

- Read [HARDWARE_TESTING.md](../HARDWARE_TESTING.md). Reserve the bench on
  [#6](https://github.com/ederjc/esphome/issues/6), and post a release when
  done.
- Have a verified, credential-free recovery image, such as a core-smoke
  `zephyr.hex` built from a reviewed `ifx/dev` revision. Prove it on this
  board with `hardware_smoke.py` first. Keep a read-only flash dump.
- Install the [Infineon OpenOCD](https://github.com/Infineon/openocd) build and
  its udev rules (`60-openocd.rules`). Your user needs access to the KitProg3
  (`04b4:f155`) and its serial port.
- Power the board and make sure no other tool is using KitProg3 or its UART.

USB tests also use the board's J2 CDC-ACM port. Power the DUT before connecting
J2: its USB data lines can back-power an unpowered board. Keep the DUT powered
until recovery is verified and J2 is disconnected. The tests do not drive the
external GPIO harness.

## Running

```bash
export ESPHOME_ZEPHYR_PREFIX=/path/to/zephyr-cache
.venv/bin/python -m pytest ifx/hil --hil \
  --openocd /path/to/openocd/bin/openocd \
  --kitprog-serial <KitProg3 USB serial> \
  --recovery-image /path/to/recovery/zephyr.hex \
  --hil-build-path build/ifx-hil \
  --hil-report /private/path/reports \
  --no-cov -p no:cacheprovider -v
```

`IFX_OPENOCD`, `IFX_KITPROG_SERIAL` and `IFX_RECOVERY_IMAGE` can stand in for
the matching options. Use `-k` to select tests.

Each run writes to its own `<UTC time>-<short revision>` directory under
`--hil-report`. A test's report is written after teardown and contains the test
ID, the starting Git revision and dirty flag, the setup, call and teardown outcomes, the
image SHA-256, value ranges and the recovery result. It contains no console
log. Keep reports from
images that contain credentials private.

## Tests and pass criteria

The bench is still, indoors and at room temperature.

| Test | Fixture | Criteria |
| --- | --- | --- |
| `test_dps368` | `tests/components/infineon/test-dps368.zephyr.yaml` | 10–40 °C, 900–1100 hPa |
| `test_bmi270_still` | `tests/components/infineon/test-bmi270.zephyr.yaml` | \|a\| 9.81 ± 0.5 m/s², \|gyro\| < 5 °/s, −40–85 °C |
| `test_bmm350` | `ifx/fixtures/bmm350.yaml` | \|B\| 20–150 µT, spread < 3 µT, not frozen, −40–85 °C |
| `test_pdm_stereo` | `ifx/pdm-stereo-ci.yaml` | `COMPLETE runs=3 validated_runs=3` |
| `test_sound_level` | `ifx/sound-level-ci.yaml` | Per run and slot: ≥ 5 peak/RMS pairs, ≥ 1 finite pair, finite RMS −120 to 0 dBFS; only `NaN` while stopped |
| `test_radar_spi_identity` | `tests/components/infineon/test-radar-spi.zephyr.yaml` | Five `CHIP_ID 0x000303` passes |
| `test_usb_cdc_logger` | `tests/components/infineon/test-usb-cdc.zephyr.yaml` | Fresh boot marker, complete 182-byte payload and three heartbeats without TX loss notices |
| `test_usb_cdc_echo_and_target_reset` | `tests/components/infineon/test-usb-cdc-echo.zephyr.yaml` | Byte-exact transfers and target-reset re-enumeration |
| `test_usb_cdc_halt_and_bus_reset` | `tests/components/infineon/test-usb-cdc-echo.zephyr.yaml` | Both bulk endpoints halt/clear, post-clear echo and USB bus-reset recovery |
| `test_usb_cdc_software_reconnect` | `ifx/usb-cdc-lifecycle.yaml` | Firmware disable/enable, new tty instance and byte-exact echo |
| `test_usb_cdc_suspend_resume` | `tests/components/infineon/test-usb-cdc-echo.zephyr.yaml` | Actual runtime suspend/resume and byte-exact echo |

The DPS368, BMI270 and BMM350 tests need at least five samples. Every test
fails on an `[E]` console line.

The BMM350 magnitude window is wider than Earth's field (about 25–65 µT)
because the fixture reports uncalibrated values. On the reference kit the
board's hard-iron offset gives about 81 µT. This is a static plausibility
check, not a heading or calibration test: the spread limit catches noisy
readings, and identical vectors in every sample fail as a stale register.

The sound-level check follows the protocol in
[README.zephyr.md](../../tests/components/sound_level/README.zephyr.md): it
validates each `START`/`STOP` run separately, and after each `STOP` all four
metrics must report `NaN` with no other value until the next `START`.

## Unattended radar tests

No person, moving target or external stimulus is needed:

```bash
# Include the usual --hil/OpenOCD/KitProg/recovery/build/report arguments above.
.venv/bin/python -m pytest ifx/hil/test_radar.py --hil \
  -k synthetic <bench-arguments>

# Separately run real acquisition with your already-approved private profile.
.venv/bin/python -m pytest ifx/hil/test_radar.py --hil \
  -k live --radar-live-config /private/radar/bench-radar.yaml <bench-arguments>
```

| Test | Input | Pass criteria | Does not prove |
| --- | --- | --- | --- |
| `test_radar_synthetic` | Committed `ifx/fixtures/radar-selftest.yaml`; synthetic 12-bit ADC frames | Three trials each at bins corresponding to 2.06457 m and 4.12914 m, static-clutter rejection, actual presence/distance publications, timer renewal, expiry at 5–6 s, and no reassertion during 30 s of static frames | RF propagation, calibrated range, detection of people |
| `test_radar_live` | Explicitly approved private YAML | 30 minutes of sequential 2,048-sample frames, verified register readback, IRQ activity, steady-state 0.85–1.15 Hz, frames fresh within five seconds of the deadline, no inter-frame silence over five seconds, zero discards/errors/reboots | Known-distance accuracy or target sensitivity |

The synthetic fixture compiles production radar code but creates no hardware
radar instance or SPI bus. Its test-only subclass bypasses hardware setup and
feeds the production FFT, then uses production entity publication and the real
ESPHome scheduler. Sensor callbacks and device timestamps independently expose
the state changes; a completion marker alone cannot pass the test.

The live configuration must use `esphome.name: psoc6-radar-bench`, the approved
triggered 1 Hz, 128-sample/16-chirp/one-RX profile, interrupt acquisition and
per-frame DEBUG logging. It must emit `BGT60TR13C acquisition boot` at startup.
The existing private bench fixture meets these requirements. Keep licensed
register tables and any raw logs private. **Never flash the public acquisition
compile fixture's placeholder register table.** Without `--radar-live-config`,
the live test skips before acquiring hardware.

Host-monotonic frame arrival times qualify continued acquisition, not merely
the number of frames accumulated earlier. A healthy prefix followed by silence
fails even if its final counters and reported frame rate look healthy.

Unexpected live-scene motion is reported, not a test failure: software cannot
guarantee an empty room. `radar_bench` presence and range-motion publications
are included as aggregate scene observations when supplied by the private
fixture. No automatic threshold tuning or target motion is performed.

JSON evidence labels synthetic processing and live acquisition separately and
sets `physical_range_tested: false` for both. Physical range accuracy and
real-target detection remain open in [#13](https://github.com/ederjc/esphome/issues/13).
The optional measured-target procedure in [BGT60TR13C.md](../BGT60TR13C.md)
is still necessary to qualify those claims.

The harness restores recovery after each test. The bench operator/automation
must also follow the octoprobe shutdown sequence: safe probe pins, relays open,
probe held in reset, DUT off, then release the reservation.

## USB Requirements

USB fixtures require the USBFS topic driver until its reviewed integration tag
is published. A successful compile against a local worktree is not evidence
that an unpublished tag can be fetched by CI.

CDC enumeration waits for udev permissions and tracks tty instances, not fixed
port numbers. Echo covers 1, 63, 64, 65, 255, 256 and 1024-byte payloads and
rejects extra bytes. PDM and sound-level tests capture their complete transcripts
over CDC; short logger heartbeats do not qualify these longer lines.

Endpoint-control tests additionally require PyUSB and permission to claim the
reserved USB device. They temporarily detach the CDC kernel interfaces and
reattach them during cleanup. The Linux suspend test needs permission to write
only that device's sysfs power settings. It saves and restores `power/control`
and `power/autosuspend_delay_ms`, verifies both suspended and active states, and
does not change the USB controller, networking, or DUT power. Run these tests
with the required permissions; missing access is a test failure.

Physical unplug/replug, remote wake, multiple CDC ports and USB OTA are outside
this qualification. After recovery, disconnect J2 before following the
tentacle's safe probe/DUT shutdown procedure and releasing the bench reservation.
