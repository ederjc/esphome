"""Onboard sensor plausibility checks on the CY8CKIT-062S2-AI.

Each test programs a credential-free fixture, requires a fresh boot marker and
checks live publications against broad physical ranges for a still bench. These
are regression and sanity gates, not calibrated accuracy measurements.
"""

from __future__ import annotations

import math
import re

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
    # Sensor noise must move at least one axis; a frozen vector is a stale register
    assert (
        len({(series["x"][i], series["y"][i], series["z"][i]) for i in range(count)})
        > 1
    )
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


SOUND_METRIC = re.compile(r"slot([01]) (peak|RMS)_dBFS=(\S+)")
SOUND_MARK = re.compile(r"(START|STOP) run=(\d+)")


def _sound_level_runs(lines: list[str]) -> tuple[dict, list[str]]:
    """Split the sound_level transcript into runs and stopped gaps.

    Returns per-run, per-slot pair counts and finite RMS values, plus a list of
    protocol violations: values in a gap other than NaN, gaps in which a metric
    of a slot never reported NaN, and unpaired or out-of-order markers.
    """
    runs: dict[int, dict[int, dict]] = {}
    problems: list[str] = []
    run: int | None = None
    gap: int | None = None
    gap_nans: set[tuple[int, str]] = set()
    peak: dict[int, float] = {}

    def close_gap() -> None:
        if gap is not None and len(gap_nans) != 4:
            problems.append(
                f"gap after run {gap} lacks NaN for {4 - len(gap_nans)} metrics"
            )

    for line in lines:
        if mark := SOUND_MARK.search(line):
            kind, number = mark[1], int(mark[2])
            if kind == "START":
                close_gap()
                if run is not None or number != len(runs) + 1:
                    problems.append(f"unexpected {line!r}")
                run, gap = number, None
                runs[number] = {slot: {"pairs": 0, "finite": []} for slot in (0, 1)}
                peak.clear()
            else:
                if run != number:
                    problems.append(f"unexpected {line!r}")
                run, gap = None, number
                gap_nans = set()
            continue
        if "COMPLETE" in line:
            close_gap()
            gap = None
            continue
        if not (metric := SOUND_METRIC.search(line)):
            continue
        slot, kind, value = int(metric[1]), metric[2], float(metric[3])
        if run is None:
            # Before the first START only NaN is allowed; in a gap, only NaN
            if not math.isnan(value):
                problems.append(f"publication while stopped: {line!r}")
            elif gap is not None:
                gap_nans.add((slot, kind))
            continue
        if kind == "peak":
            peak[slot] = value
        elif slot in peak:
            stats = runs[run][slot]
            stats["pairs"] += 1
            if math.isfinite(peak.pop(slot)) and math.isfinite(value):
                stats["finite"].append(value)
    if run is not None:
        problems.append(f"run {run} never stopped")
    return runs, problems


def test_sound_level(bench: Bench, build, evidence) -> None:
    image = build("ifx/sound-level-ci.yaml", "sl-bench")

    def done(c: Capture) -> bool:
        return c.count("COMPLETE runs=3") == 1

    capture = bench.boot_and_capture(
        image, "BOOT sound_level aggregate-only bench", 60, done
    )
    runs, problems = _sound_level_runs(capture.lines)
    evidence(
        image,
        runs={
            run: {
                f"slot{slot}": {
                    "pairs": stats["pairs"],
                    **(
                        {"rms_dbfs": _ranges(stats["finite"])}
                        if stats["finite"]
                        else {}
                    ),
                }
                for slot, stats in slots.items()
            }
            for run, slots in runs.items()
        },
        problems=problems,
    )
    assert done(capture)
    assert not capture.errors()
    assert not problems, problems
    assert sorted(runs) == [1, 2, 3]
    for slots in runs.values():
        for stats in slots.values():
            assert stats["pairs"] >= 5
            assert stats["finite"]
            assert _all_in(stats["finite"], -120, 0)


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
