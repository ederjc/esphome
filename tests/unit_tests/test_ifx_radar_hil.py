"""Behavioral checks of the unattended radar evidence protocol."""

import pytest

from ifx.hil.radar import validate_live, validate_synthetic


def test_completion_marker_cannot_replace_trial_evidence():
    with pytest.raises(AssertionError, match="initial"):
        validate_synthetic(["COMPLETE trials=6 quiet_ms=30000"])


def transcript():
    lines = [
        "PUB t_ms=0 entity=presence value=0",
        "CHECK trial=0 stage=initial t_ms=0 presence=0 distance=nan",
    ]
    now = 100
    for trial in range(1, 7):
        distance = "2.06457" if trial <= 3 else "4.12914"
        lines.extend(
            [
                f"PUB t_ms={now} entity=presence value=1",
                f"PUB t_ms={now} entity=distance value={distance}",
                f"CHECK trial={trial} stage=motion t_ms={now} presence=1 distance={distance}",
                f"CHECK trial={trial} stage=renew t_ms={now + 1000} presence=1 distance={distance}",
                f"CHECK trial={trial} stage=held t_ms={now + 5500} presence=1 distance={distance}",
                f"PUB t_ms={now + 6000} entity=presence value=0",
                f"PUB t_ms={now + 6000} entity=distance value=nan",
                f"CHECK trial={trial} stage=expired t_ms={now + 6000} presence=0 distance=nan",
                f"EXPIRE trial={trial} elapsed_ms=5000",
            ]
        )
        now += 6100
    lines.extend(
        f"CHECK trial=7 stage=quiet t_ms={now + second * 1000} presence=0 distance=nan"
        for second in range(1, 31)
    )
    return [*lines, "COMPLETE trials=6 quiet_ms=30000"]


def test_complete_trials_record_synthetic_not_physical_evidence():
    result = validate_synthetic(transcript())
    assert result["physical_range_tested"] is False
    assert result["expiry_ms"] == [5000] * 6


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("elapsed_ms=5000", "elapsed_ms=4999"),
        ("distance=4.12914", "distance=2.06457"),
        ("entity=distance value=nan", "entity=distance value=4.12914"),
        ("quiet_ms=30000", "quiet_ms=29999"),
    ],
)
def test_incorrect_measurements_fail(before, after):
    with pytest.raises(AssertionError):
        validate_synthetic([line.replace(before, after) for line in transcript()])


def test_early_off_publication_is_not_hidden_by_later_correct_snapshots():
    lines = transcript()
    lines.insert(5, "PUB t_ms=101 entity=presence value=0")
    lines.insert(6, "PUB t_ms=102 entity=presence value=1")
    with pytest.raises(AssertionError, match="early"):
        validate_synthetic(lines)


def test_post_expiry_motion_cannot_hide_before_first_quiet_check():
    lines = transcript()
    index = next(i for i, line in enumerate(lines) if "trial=7 stage=quiet" in line)
    lines[index:index] = [
        "PUB t_ms=36700 entity=presence value=1",
        "PUB t_ms=36701 entity=presence value=0",
    ]
    with pytest.raises(AssertionError, match="quiet"):
        validate_synthetic(lines)


def live_transcript():
    lines = [
        (
            "Configured: registers=38 readback_mismatches=0 mode=triggered samples_per_chirp=128 "
            "chirps=16 rx=1 frame_samples=2048 frame_words=1024 fifo_limit_words=1024 irq=interrupt"
        )
    ]
    lines.extend(f"Frame #{i} src=irq samples=2048 fill=1024" for i in range(1, 1801))
    lines.extend(
        [
            "Acquisition summary: frames=1 rate_hz=0.00 discarded=0 irq_events=1",
            "Acquisition summary: frames=1800 rate_hz=1.00 discarded=0 irq_events=1800",
            "radar_bench: presence=ON",
            "radar_bench: range_motion=25.0",
        ]
    )
    return lines


def test_scene_motion_does_not_fail_live_acquisition():
    result = validate_live(live_transcript(), 1800, list(range(1, 1801)))
    assert result["frames"] == 1800
    assert result["presence_on_reports"] == 1
    assert result["physical_range_tested"] is False


def test_healthy_prefix_followed_by_three_minutes_of_silence_fails():
    lines = [
        line
        for line in live_transcript()
        if not line.startswith("Frame #") or int(line.split("#")[1].split()[0]) <= 1620
    ]
    lines = [line.replace("1800", "1620") for line in lines]
    with pytest.raises(AssertionError, match="fresh"):
        validate_live(lines, 1800, list(range(1, 1621)))


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("Frame #100 ", "Frame #101 "),
        ("samples=2048", "samples=2047"),
        ("readback_mismatches=0", "readback_mismatches=1"),
        ("discarded=0", "discarded=1"),
        ("rate_hz=1.00", "rate_hz=0.50"),
        ("irq_events=1800", "irq_events=0"),
        ("frames=1800", "frames=1"),
    ],
)
def test_live_faults_fail_even_if_scene_data_is_present(before, after):
    with pytest.raises(AssertionError):
        validate_live(
            [line.replace(before, after) for line in live_transcript()],
            1800,
            list(range(1, 1801)),
        )
