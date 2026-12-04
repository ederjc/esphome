"""pytest wiring for the CY8CKIT-062S2-AI HIL suite.

These tests program real hardware. They are collected only when run
explicitly as ``pytest ifx/hil --hil``; see README.md.
"""

from __future__ import annotations

from collections.abc import Iterator
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from .bench import Bench, exclusive_bench, sha256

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


def pytest_collection_modifyitems(
    config: pytest.Config, items: list[pytest.Item]
) -> None:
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
    return Path(_required(pytestconfig, "--recovery-image")).resolve(strict=True)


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
    bench.restore(image)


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
def evidence(request: pytest.FixtureRequest, pytestconfig: pytest.Config):
    """Write sanitized aggregate evidence for the current test."""
    report_dir: Path = pytestconfig.getoption("--hil-report")

    def _write(image: Path, **results) -> None:
        report_dir.mkdir(parents=True, exist_ok=True)
        revision = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=REPO,
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        dirty = bool(
            subprocess.run(
                ["git", "status", "--porcelain", "--untracked-files=no"],
                cwd=REPO,
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()
        )
        name = request.node.name.replace("/", "_")
        (report_dir / f"{name}.json").write_text(
            json.dumps(
                {
                    "test": request.node.nodeid,
                    "revision": revision,
                    "dirty": dirty,
                    "image_sha256": sha256(image),
                    **results,
                },
                indent=2,
            )
            + "\n"
        )

    return _write
