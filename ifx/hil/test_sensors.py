"""Onboard sensor plausibility checks on the CY8CKIT-062S2-AI.

Each test programs a credential-free fixture, requires a fresh boot marker and
checks live publications against broad physical ranges for a still bench. These
are regression and sanity gates, not calibrated accuracy measurements.
"""

from __future__ import annotations

import math

from .bench import Bench, Capture

NUM = r"(-?\d+(?:\.\d+)?)"
SAMPLES = 5


def _ranges(values: list[float]) -> dict[str, float | int]:
    return {"n": len(values), "min": min(values), "max": max(values)}


def _all_in(values: list[float], low: float, high: float) -> bool:
    return all(math.isfinite(v) and low <= v <= high for v in values)


def test_dps368(bench: Bench, build, evidence) -> None:
    image = build(
        "tests/components/infineon/test-dps368.zephyr.yaml", "psoc6-dps368-smoke"
    )
    temp = rf"DPS368 temperature={NUM} C"
    press = rf"DPS368 pressure={NUM} hPa"

    def done(c: Capture) -> bool:
        return len(c.values(temp)) >= SAMPLES and len(c.values(press)) >= SAMPLES

    capture = bench.boot_and_capture(image, "DPS368 smoke boot", 30, done)
    temps = [v[0] for v in capture.values(temp)]
    pressures = [v[0] for v in capture.values(press)]
    evidence(image, temperature_c=_ranges(temps), pressure_hpa=_ranges(pressures))
    assert done(capture), capture.lines[-20:]
    assert not capture.errors()
    assert _all_in(temps, 10, 40)
    assert _all_in(pressures, 900, 1100)


def test_bmi270_still(bench: Bench, build, evidence) -> None:
    image = build(
        "tests/components/infineon/test-bmi270.zephyr.yaml", "psoc6-bmi270-smoke"
    )
    motion = rf"Accel: \[{NUM}, {NUM}, {NUM}\] g; Gyro: \[{NUM}, {NUM}, {NUM}\]"
    temp = rf"BMI270 temperature={NUM} C"

    def done(c: Capture) -> bool:
        return len(c.values(motion)) >= SAMPLES and len(c.values(temp)) >= SAMPLES

    capture = bench.boot_and_capture(image, "BMI270 smoke boot", 30, done)
    samples = capture.values(motion)
    gravity = [math.dist((0, 0, 0), s[:3]) * 9.80665 for s in samples]
    gyro = [abs(axis) for s in samples for axis in s[3:]]
    temps = [v[0] for v in capture.values(temp)]
    evidence(
        image,
        gravity_ms2=_ranges(gravity),
        gyro_abs_dps=_ranges(gyro),
        temperature_c=_ranges(temps),
        fatal_error_recovered=any(
            "Fatal error latched" in line for line in capture.lines
        ),
    )
    assert done(capture), capture.lines[-20:]
    assert not capture.errors()
    assert _all_in(gravity, 9.81 - 0.5, 9.81 + 0.5)
    assert _all_in(gyro, 0, 5)
    assert _all_in(temps, -40, 85)


def test_bmm350(bench: Bench, build, evidence) -> None:
    image = build("ifx/fixtures/bmm350.yaml", "psoc6-bmm350")
    axes = {axis: rf"BMM350 field_{axis}={NUM} uT" for axis in "xyz"}
    temp = rf"BMM350 temperature={NUM} C"

    def done(c: Capture) -> bool:
        return all(len(c.values(p)) >= SAMPLES for p in [*axes.values(), temp])

    capture = bench.boot_and_capture(image, "BMM350 smoke boot", 30, done)
    series = {axis: [v[0] for v in capture.values(p)] for axis, p in axes.items()}
    count = min(len(s) for s in series.values())
    magnitude = [
        math.dist((0, 0, 0), (series["x"][i], series["y"][i], series["z"][i]))
        for i in range(count)
    ]
    temps = [v[0] for v in capture.values(temp)]
    evidence(image, field_ut=_ranges(magnitude), temperature_c=_ranges(temps))
    assert done(capture), capture.lines[-20:]
    assert not capture.errors()
    # Uncalibrated: board hard-iron offsets add tens of uT to Earth's field,
    # so check a broad magnitude window plus stability on a still bench.
    assert _all_in(magnitude, 20, 150)
    assert max(magnitude) - min(magnitude) < 3
    assert _all_in(temps, -40, 85)


def test_pdm_stereo(bench: Bench, build, evidence) -> None:
    image = build("ifx/pdm-stereo-ci.yaml", "psoc6-pdm-stereo-bench")

    def done(c: Capture) -> bool:
        return any("COMPLETE" in line or "INCOMPLETE" in line for line in c.lines)

    capture = bench.boot_and_capture(
        image, "BOOT stereo PDMv1 aggregate-only bench", 60, done
    )
    evidence(
        image,
        runs=capture.count("START run="),
        complete=capture.count("COMPLETE runs=3 validated_runs=3"),
    )
    assert not capture.errors(), capture.errors()
    assert capture.count("COMPLETE runs=3 validated_runs=3") == 1


def test_sound_level(bench: Bench, build, evidence) -> None:
    image = build("ifx/sound-level-ci.yaml", "sl-bench")
    rms = rf"slot(\d) RMS_dBFS={NUM}"

    def done(c: Capture) -> bool:
        return c.count("COMPLETE runs=3") == 1

    capture = bench.boot_and_capture(
        image, "BOOT sound_level aggregate-only bench", 60, done
    )
    levels = {
        slot: [v[1] for v in capture.values(rms) if int(v[0]) == slot]
        for slot in (0, 1)
    }
    evidence(image, **{f"rms_dbfs_slot{s}": _ranges(v) for s, v in levels.items() if v})
    assert done(capture)
    assert not capture.errors()
    for values in levels.values():
        assert len(values) >= 3 * 8
        assert _all_in(values, -120, 0)


def test_radar_spi_identity(bench: Bench, build, evidence) -> None:
    image = build(
        "tests/components/infineon/test-radar-spi.zephyr.yaml", "psoc6-radar-spi-smoke"
    )

    def done(c: Capture) -> bool:
        return c.count("RADAR SPI PASS: CHIP_ID 0x000303") >= SAMPLES

    capture = bench.boot_and_capture(image, "RADAR SPI fixture boot", 30, done)
    evidence(image, chip_id_passes=capture.count("RADAR SPI PASS: CHIP_ID 0x000303"))
    assert done(capture)
    assert not capture.errors()
    assert not any("RADAR SPI FAIL" in line for line in capture.lines)
