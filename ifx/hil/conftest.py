"""pytest wiring for the CY8CKIT-062S2-AI HIL suite.

These tests program real hardware. They are collected only when run
explicitly as ``pytest ifx/hil --hil``; see README.md.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from .bench import Bench, exclusive_bench, hex_extent, sha256

REPO = Path(__file__).resolve().parents[2]


def pytest_addoption(parser: pytest.Parser) -> None:
    group = parser.getgroup("ifx-hil")
    group.addoption("--hil", action="store_true", help="Run hardware tests")
    group.addoption("--openocd", type=Path, default=os.environ.get("IFX_OPENOCD"))
    group.addoption("--kitprog-serial", default=os.environ.get("IFX_KITPROG_SERIAL"))
    group.addoption(
        "--recovery-image",
        type=Path,
        default=os.environ.get("IFX_RECOVERY_IMAGE"),
        help="Approved credential-free core-smoke zephyr.hex",
    )
    group.addoption(
        "--hil-build-path",
        type=Path,
        default=Path(os.environ.get("ESPHOME_BUILD_PATH", REPO / "build" / "ifx-hil")),
    )
    group.addoption(
        "--hil-report",
        type=Path,
        default=REPO / "build" / "ifx-hil" / "report",
        help="Directory for sanitized JSON evidence",
    )
    group.addoption(
        "--radar-live-config",
        type=Path,
        help="Approved private 1 Hz/2048-sample radar YAML named psoc6-radar-bench",
    )


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
    if config.getoption("--radar-live-config") is None:
        for item in items:
            if item.name == "test_radar_live":
                item.add_marker(
                    pytest.mark.skip(
                        reason="live radar requires an explicitly approved private profile"
                    )
                )
    if config.getoption("--hil"):
        return
    skip = pytest.mark.skip(reason="hardware test; pass --hil to run")
    here = Path(__file__).parent
    for item in items:
        if item.path.is_relative_to(here):
            item.add_marker(skip)


def _required(config: pytest.Config, name: str):
    value = config.getoption(name)
    if not value:
        pytest.fail(f"{name} is required with --hil")
    return value


@pytest.fixture(scope="session")
def bench(pytestconfig: pytest.Config) -> Iterator[Bench]:
    bench = Bench(
        _required(pytestconfig, "--openocd"),
        _required(pytestconfig, "--kitprog-serial"),
    )
    with exclusive_bench():
        yield bench


@pytest.fixture(scope="session")
def recovery_image(pytestconfig: pytest.Config) -> Path:
    image = Path(_required(pytestconfig, "--recovery-image")).resolve(strict=True)
    # Reject a corrupt recovery image before any test image replaces working firmware
    hex_extent(image)
    return image


EVIDENCE = pytest.StashKey[dict]()
OUTCOMES = pytest.StashKey[dict]()


@pytest.fixture(autouse=True)
def restore_after(
    request: pytest.FixtureRequest, pytestconfig: pytest.Config
) -> Iterator[None]:
    """Restore the approved recovery image after every hardware test."""
    if not (pytestconfig.getoption("--hil") and "bench" in request.fixturenames):
        yield
        return
    bench: Bench = request.getfixturevalue("bench")
    image: Path = request.getfixturevalue("recovery_image")
    yield
    record = request.node.stash.setdefault(EVIDENCE, {})
    try:
        result = bench.restore(image)
    except Exception as err:
        record["recovery"] = {"passed": False, "error": type(err).__name__}
        raise
    record["recovery"] = {
        "passed": True,
        "image_sha256": sha256(image),
        **result,
    }


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(item: pytest.Item, call: pytest.CallInfo):
    report = yield
    item.stash.setdefault(OUTCOMES, {})[report.when] = report.outcome
    if report.when == "teardown" and EVIDENCE in item.stash:
        _write_evidence(item)
    return report


def _git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=REPO, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture(scope="session")
def report_dir(pytestconfig: pytest.Config) -> Path:
    """One directory per run, so evidence from different runs never mixes."""
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    path = (
        pytestconfig.getoption("--hil-report")
        / f"{stamp}-{_git('rev-parse', '--short', 'HEAD')}"
    )
    path.mkdir(parents=True)
    pytestconfig.stash[EVIDENCE] = {"dir": path}
    return path


def _write_evidence(item: pytest.Item) -> None:
    record = item.stash[EVIDENCE]
    if EVIDENCE not in item.config.stash:
        return
    path: Path = item.config.stash[EVIDENCE]["dir"]
    name = item.name.replace("/", "_")
    (path / f"{name}.json").write_text(
        json.dumps(
            {
                "test": item.nodeid,
                "revision": _git("rev-parse", "HEAD"),
                "dirty": bool(_git("status", "--porcelain", "--untracked-files=no")),
                "outcomes": item.stash.get(OUTCOMES, {}),
                **record,
            },
            indent=2,
        )
        + "\n"
    )


@pytest.fixture(scope="session")
def build(pytestconfig: pytest.Config):
    build_path: Path = pytestconfig.getoption("--hil-build-path").resolve()

    def _build(config: str, name: str) -> Path:
        env = {**os.environ, "ESPHOME_BUILD_PATH": str(build_path)}
        subprocess.run(
            [sys.executable, "-m", "esphome", "compile", str(REPO / config)],
            check=True,
            cwd=REPO,
            env=env,
            capture_output=True,
        )
        return (build_path / name / ".west_build/zephyr/zephyr/zephyr.hex").resolve(
            strict=True
        )

    return _build


@pytest.fixture
def evidence(request: pytest.FixtureRequest, report_dir: Path):
    """Record sanitized aggregate evidence; written after teardown with outcomes."""
    record = request.node.stash.setdefault(EVIDENCE, {})
    # Capture provenance before the build/test, not a potentially newer checkout at teardown.
    record.setdefault("revision", _git("rev-parse", "HEAD"))
    record.setdefault(
        "dirty", bool(_git("status", "--porcelain", "--untracked-files=no"))
    )

    def _record(image: Path, **results) -> None:
        record.update(image_sha256=sha256(image), **results)

    return _record
