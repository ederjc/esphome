# CY8CKIT-062S2-AI hardware-in-the-loop tests

These pytest tests program a real CY8CKIT-062S2-AI through KitProg3, read the
console and check the results against plausible ranges. They are skipped
unless you pass `--hil`, so the normal `pytest` run does not collect them; the
repository's `testpaths` excludes `ifx/`.

Each test:

1. builds an existing compile fixture;
2. programs it over SWD and resets it;
3. reads a fresh boot marker and the sensor values from the console;
4. writes sanitized JSON evidence;
5. reflashes the recovery image and waits for three heartbeats.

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

The tests only use KitProg3 SWD and the UART console. They do not drive any
external stimulus.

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

Each report contains the test ID, the Git revision and dirty flag, the image
SHA-256 and value ranges. It contains no console log. Keep reports from
images that contain credentials private.

## Tests and pass criteria

The bench is still, indoors and at room temperature.

| Test | Fixture | Criteria |
| --- | --- | --- |
| `test_dps368` | `tests/components/infineon/test-dps368.zephyr.yaml` | 10–40 °C, 900–1100 hPa |
| `test_bmi270_still` | `tests/components/infineon/test-bmi270.zephyr.yaml` | \|a\| 9.81 ± 0.5 m/s², \|gyro\| < 5 °/s, −40–85 °C |
| `test_bmm350` | `ifx/fixtures/bmm350.yaml` | \|B\| 20–150 µT, spread < 3 µT |
| `test_pdm_stereo` | `ifx/pdm-stereo-ci.yaml` | `COMPLETE runs=3 validated_runs=3` |
| `test_sound_level` | `ifx/sound-level-ci.yaml` | Three runs; ≥ 24 RMS values per slot, all −120 to 0 dBFS |
| `test_radar_spi_identity` | `tests/components/infineon/test-radar-spi.zephyr.yaml` | Five `CHIP_ID 0x000303` passes |

The DPS368, BMI270 and BMM350 tests need at least five samples. Every test
fails on an `[E]` console line.

The BMM350 magnitude window is wider than Earth's field (about 25–65 µT)
because the fixture reports uncalibrated values. On the reference kit the
board's hard-iron offset gives about 81 µT. The stability limit catches noisy
or stuck readings.
