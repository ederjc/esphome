import copy
import math

import pytest

from esphome.components.infineon_bgt60tr13c import (
    CONF_CHIRP_SLOPE_HZ_S,
    CONF_MAX_RANGE_M,
    CONF_MIN_RANGE_M,
    CONF_MOTION_THRESHOLD,
    CONF_NUM_CHIRPS_PER_FRAME,
    CONF_NUM_RX_ANTENNAS,
    CONF_NUM_SAMPLES_PER_CHIRP,
    CONF_PRESENCE_TIMEOUT,
    CONF_REGISTERS,
    CONF_SAMPLE_RATE_HZ,
    _range_bins,
    _validate_acquisition,
    validate_presence_timeout,
)
import esphome.config_validation as cv


@pytest.fixture
def acquisition_config() -> dict:
    return {
        CONF_REGISTERS: [0x19000000],
        CONF_NUM_SAMPLES_PER_CHIRP: 128,
        CONF_NUM_CHIRPS_PER_FRAME: 16,
        CONF_NUM_RX_ANTENNAS: 1,
        CONF_SAMPLE_RATE_HZ: 2352941.0,
        CONF_CHIRP_SLOPE_HZ_S: 8.0078125e12,
        CONF_MIN_RANGE_M: 1.0,
        CONF_MAX_RANGE_M: 10.0,
        CONF_MOTION_THRESHOLD: 5.0,
    }


def test_range_processing_requires_complete_profile_geometry(
    acquisition_config: dict,
) -> None:
    for key in (
        CONF_SAMPLE_RATE_HZ,
        CONF_CHIRP_SLOPE_HZ_S,
        CONF_MIN_RANGE_M,
        CONF_MAX_RANGE_M,
        CONF_MOTION_THRESHOLD,
    ):
        config = copy.deepcopy(acquisition_config)
        del config[key]
        with pytest.raises(cv.Invalid, match=key):
            _validate_acquisition(config)


def test_range_processing_sets_safe_presence_timeout(
    acquisition_config: dict,
) -> None:
    config = _validate_acquisition(copy.deepcopy(acquisition_config))
    assert CONF_PRESENCE_TIMEOUT in config


def test_range_processing_rejects_limits_without_an_fft_bin(
    acquisition_config: dict,
) -> None:
    config = copy.deepcopy(acquisition_config)
    config[CONF_MIN_RANGE_M] = 0.1
    config[CONF_MAX_RANGE_M] = 0.2
    with pytest.raises(cv.Invalid, match="at least one non-DC FFT bin"):
        _validate_acquisition(config)


def test_range_processing_includes_a_bin_at_an_exact_window_edge(
    acquisition_config: dict,
) -> None:
    config = copy.deepcopy(acquisition_config)
    config[CONF_CHIRP_SLOPE_HZ_S] = 40887251048731.086
    config[CONF_MIN_RANGE_M] = 1.50
    config[CONF_MAX_RANGE_M] = 1.55
    _, first, last = _range_bins(_validate_acquisition(config))
    assert (first, last) == (23, 23)

    config[CONF_MAX_RANGE_M] = math.nextafter(1.55, 0)
    with pytest.raises(cv.Invalid, match="at least one non-DC FFT bin"):
        _validate_acquisition(config)


def test_range_processing_allows_window_above_last_bin_below_nyquist(
    acquisition_config: dict,
) -> None:
    config = copy.deepcopy(acquisition_config)
    config[CONF_MAX_RANGE_M] = 22.0
    _, first, last = _range_bins(_validate_acquisition(config))
    assert (first, last) == (3, 63)


@pytest.mark.parametrize(
    ("key", "value", "message"),
    [
        (CONF_NUM_SAMPLES_PER_CHIRP, 127, "power-of-two"),
        (CONF_NUM_CHIRPS_PER_FRAME, 1, "at least two chirps"),
        (CONF_NUM_RX_ANTENNAS, 2, "one active RX antenna"),
        (CONF_MAX_RANGE_M, 30.0, "Nyquist range"),
        (CONF_CHIRP_SLOPE_HZ_S, 0.0, "finite and greater than zero"),
        (CONF_MOTION_THRESHOLD, float("inf"), "finite and greater than zero"),
        (CONF_MOTION_THRESHOLD, 1e-100, "positive normal 32-bit float"),
    ],
)
def test_range_processing_rejects_unsupported_geometry(
    acquisition_config: dict, key: str, value: float, message: str
) -> None:
    config = copy.deepcopy(acquisition_config)
    config[key] = value
    with pytest.raises(cv.Invalid, match=message):
        _validate_acquisition(config)


@pytest.mark.parametrize("value", ["0ms", "24h", "86400000ms"])
def test_presence_timeout_accepts_up_to_one_day(value: str) -> None:
    assert validate_presence_timeout(value) == cv.positive_time_period_milliseconds(
        value
    )


@pytest.mark.parametrize("value", ["86400001ms", "4294967295ms", "4294967296ms"])
def test_presence_timeout_rejects_scheduler_sentinel_and_overflow(value: str) -> None:
    with pytest.raises(cv.Invalid, match="at most 24h"):
        validate_presence_timeout(value)
