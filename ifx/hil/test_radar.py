"""Unattended synthetic processing and separately qualified live acquisition."""

from __future__ import annotations

import pytest

from .bench import Bench, Capture
from .radar import validate_live, validate_synthetic


def test_radar_synthetic(bench: Bench, build, evidence) -> None:
    image = build("ifx/fixtures/radar-selftest.yaml", "psoc6-radar-selftest")

    def done(capture: Capture) -> bool:
        return any(
            "COMPLETE trials=" in line or "FAIL trial=" in line
            for line in capture.lines
        )

    capture = bench.boot_and_capture(
        image, "BOOT radar synthetic processing v1", 100, done
    )
    evidence(image, category="synthetic_processing", physical_range_tested=False)
    assert not capture.errors(), "device reported errors"
    evidence(image, **validate_synthetic(capture.lines))


def test_radar_live(bench: Bench, build, evidence, pytestconfig) -> None:
    config = pytestconfig.getoption("--radar-live-config")
    if config is None:
        pytest.skip("supply --radar-live-config with an approved private radar profile")
    image = build(str(config.resolve(strict=True)), "psoc6-radar-bench")
    seconds = 1800
    capture = bench.boot_and_capture(
        image, "BGT60TR13C acquisition boot", seconds, lambda _: False
    )
    evidence(image, category="live_acquisition", physical_range_tested=False)
    assert not capture.errors(), "device reported errors"
    evidence(image, **validate_live(capture.lines, seconds))
