"""Validate radar evidence without conflating synthetic and physical results."""

from __future__ import annotations

import math
import re
import statistics

CHECK = re.compile(
    r"CHECK trial=(\d+) stage=(\w+) t_ms=(\d+) presence=([01]) distance=(\S+)"
)
PUB = re.compile(r"PUB t_ms=(\d+) entity=(presence|distance) value=(\S+)")
EXPIRE = re.compile(r"EXPIRE trial=(\d+) elapsed_ms=(\d+)")
COMPLETE = re.compile(r"COMPLETE trials=6 quiet_ms=(\d+)")
LIVE_FRAME = re.compile(r"Frame #(\d+) src=(irq|pin|poll) samples=(\d+)")


def validate_synthetic(lines: list[str]) -> dict:
    expected = [(0, "initial")]
    expected.extend(
        (trial, stage)
        for trial in range(1, 7)
        for stage in ("motion", "renew", "held", "expired")
    )
    checks: list[tuple[int, str]] = []
    expiries: list[int] = []
    state = {"presence": None, "distance": math.nan}
    last_time = 0
    renewed = 0
    active_since: int | None = None
    trials_finished = False
    quiet_times: list[int] = []
    complete: list[int] = []
    for line in lines:
        assert "FAIL trial=" not in line, "fixture reported failure"
        if match := PUB.search(line):
            timestamp, entity, value = int(match[1]), match[2], float(match[3])
            assert timestamp >= last_time, "publication timestamps went backwards"
            last_time = timestamp
            if entity == "presence":
                assert value in (0, 1), "invalid presence publication"
                if value == 0 and active_since is not None:
                    # CHECK follows publication; allow only its small logging delay.
                    assert timestamp - active_since >= 4990, "early presence expiry"
                if value == 1:
                    assert not trials_finished, (
                        "presence reasserted during quiet window"
                    )
            state[entity] = value
        elif match := CHECK.search(line):
            trial, stage, timestamp = int(match[1]), match[2], int(match[3])
            presence, distance = int(match[4]), float(match[5])
            assert timestamp >= last_time, "check timestamps went backwards"
            last_time = timestamp
            index = len(checks)
            if index < len(expected):
                assert (trial, stage) == expected[index], f"missing {expected[index]}"
            else:
                assert (trial, stage) == (7, "quiet"), "unexpected check after trials"
                quiet_times.append(timestamp)
            assert state["presence"] == presence, "presence publication missing"
            if presence:
                target = 2.06457 if trial <= 3 else 4.12914
                assert math.isfinite(distance) and abs(distance - target) < 0.001
                assert math.isfinite(state["distance"])
                assert abs(state["distance"] - target) < 0.001, (
                    "distance publication missing"
                )
                if stage == "renew":
                    renewed = timestamp
                    active_since = timestamp
                elif stage == "motion":
                    active_since = timestamp
                elif stage == "held":
                    assert 4500 <= timestamp - renewed < 5000, "hold timing invalid"
            else:
                assert math.isnan(distance) and math.isnan(state["distance"]), (
                    "distance did not clear"
                )
                if stage == "expired":
                    active_since = None
                    trials_finished = trial == 6
            checks.append((trial, stage))
        elif match := EXPIRE.search(line):
            trial, elapsed = int(match[1]), int(match[2])
            assert checks[-1:] == [(trial, "expired")], "expiry missing state evidence"
            assert trial == len(expiries) + 1, "expiry trials out of order"
            assert 5000 <= elapsed <= 6000, "expiry outside five-second tolerance"
            expiries.append(elapsed)
        elif match := COMPLETE.search(line):
            complete.append(int(match[1]))

    assert checks[: len(expected)] == expected, (
        f"missing {expected[len(checks)] if len(checks) < len(expected) else 'initial'}"
    )
    assert len(expiries) == 6, "missing expiry measurements"
    assert len(quiet_times) >= 29, "missing static post-expiry observations"
    assert quiet_times[-1] - quiet_times[0] >= 28000, "quiet window too short"
    assert len(complete) == 1 and complete[0] >= 30000, "missing complete quiet window"
    return {
        "category": "synthetic_processing",
        "trials": 6,
        "geometry": {"samples_per_chirp": 128, "chirps": 16, "rx": 1},
        "expected_distances_m": [2.06457, 4.12914],
        "expiry_ms": expiries,
        "quiet_ms": complete[0],
        "physical_range_tested": False,
    }


def validate_live(lines: list[str], seconds: float, frame_times: list[float]) -> dict:
    configured = [
        match
        for line in lines
        if (
            match := re.search(
                r"Configured: .*readback_mismatches=(\d+) mode=triggered "
                r"samples_per_chirp=(\d+) chirps=(\d+) rx=(\d+) "
                r"frame_samples=(\d+).*irq=interrupt",
                line,
            )
        )
    ]
    assert len(configured) == 1, "missing approved acquisition geometry"
    assert tuple(map(int, configured[0].groups())) == (0, 128, 16, 1, 2048)
    assert not any(
        line.startswith("[E]")
        or "Frame discarded:" in line
        or "Frame restart failed:" in line
        for line in lines
    ), "acquisition reported faults"
    frames = [match for line in lines if (match := LIVE_FRAME.search(line))]
    assert len(frames) >= seconds * 0.9, "too few live frames"
    assert [int(frame[1]) for frame in frames] == list(range(1, len(frames) + 1)), (
        "nonsequential frames"
    )
    assert all(int(frame[3]) == 2048 for frame in frames), "wrong frame sample count"
    assert len(frame_times) == len(frames), "missing live arrival times"
    assert all(math.isfinite(t) and 0 <= t <= seconds + 1 for t in frame_times)
    assert frame_times[-1] >= seconds - 5, "no fresh frame near capture deadline"
    gaps = [frame_times[0]]
    gaps.extend(b - a for a, b in zip(frame_times, frame_times[1:], strict=False))
    assert all(0 <= gap <= 5 for gap in gaps), (
        "live acquisition silence exceeded five seconds"
    )
    summaries = [
        match
        for line in lines
        if (
            match := re.search(
                r"Acquisition summary: frames=(\d+) rate_hz=(\S+) discarded=(\d+) irq_events=(\d+)",
                line,
            )
        )
    ]
    assert len(summaries) >= 2, "missing acquisition summaries"
    assert all(int(summary[3]) == 0 for summary in summaries), (
        "discard counter increased"
    )
    assert int(summaries[-1][4]) > 0, "no IRQ activity"
    summary_frames = [int(summary[1]) for summary in summaries]
    assert all(
        a < b for a, b in zip(summary_frames, summary_frames[1:], strict=False)
    ), "stale summary counters"
    assert len(frames) - 2 <= summary_frames[-1] <= len(frames), (
        "summary disagrees with captured frames"
    )
    rates = [float(summary[2]) for summary in summaries[1:]]
    assert all(math.isfinite(rate) and 0.85 <= rate <= 1.15 for rate in rates), (
        "unexpected steady-state frame rate"
    )
    motion = [
        float(match[1])
        for line in lines
        if (match := re.search(r"radar_bench.*range_motion=(\S+)", line))
    ]
    assert all(math.isfinite(value) and value >= 0 for value in motion), (
        "invalid motion metric"
    )
    return {
        "category": "live_acquisition",
        "seconds": seconds,
        "frames": len(frames),
        "last_frame_s": frame_times[-1],
        "max_frame_gap_s": max(gaps),
        "geometry": {"samples_per_chirp": 128, "chirps": 16, "rx": 1},
        "steady_state_rate_hz": {"min": min(rates), "max": max(rates)},
        "irq_events": int(summaries[-1][4]),
        "presence_on_reports": sum(
            bool(re.search(r"radar_bench.*presence=ON\b", line)) for line in lines
        ),
        "range_motion": {
            "n": len(motion),
            **(
                {
                    "min": min(motion),
                    "median": statistics.median(motion),
                    "max": max(motion),
                }
                if motion
                else {}
            ),
        },
        "physical_range_tested": False,
    }
