"""Tests for the Zephyr toolchain build, run_compile()."""

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from esphome.components import stm32
from esphome.components.stm32.zephyr_variants import stm32c5
from esphome.components.zephyr import run_compile, upload_program, zephyr_data
from esphome.components.zephyr.const import KEY_BOARD_ROOT, KEY_SHIELDS, KEY_SNIPPETS
from esphome.const import KEY_CORE, Toolchain
from esphome.core import CORE, EsphomeError
from tests.unit_tests.components.zephyr.mcuboot_images import (
    PSOC6_SLOT0,
    intel_hex,
    psoc6_partitions,
)


@pytest.fixture
def build(tmp_path: Path) -> Iterator[MagicMock]:
    """run_compile on an STM32C5 config, with the install, the toolchain and west mocked."""
    CORE.data[KEY_CORE] = {}
    CORE.config_path = tmp_path / "test.yaml"
    CORE.build_path = tmp_path / "build"
    CORE.name = "test"
    stm32.CONFIG_SCHEMA({"variant": "STM32C5", "board": "xiao_stm32c5"})
    CORE.toolchain = Toolchain.ZEPHYR
    module = MagicMock(local_path=tmp_path / "module")
    with (
        patch.multiple(
            "esphome.components.zephyr.framework",
            check_and_install=MagicMock(),
            get_build_paths=MagicMock(return_value=(Path("/py"), tmp_path / "ws")),
            get_zephyr_base=MagicMock(return_value=tmp_path / "ws" / "zephyr"),
            install_git_modules=MagicMock(return_value=[]),
            install_toolchain=MagicMock(return_value=Path("/sdk")),
        ),
        patch(
            "esphome.components.zephyr.resolve_zephyr_modules", return_value=[module]
        ),
        patch("esphome.components.zephyr.build_zephyr.log_available_runners"),
        patch("esphome.components.zephyr.mcuboot.check_mcuboot_swap_limit"),
        patch("esphome.build_helpers.pch.pch_enabled", return_value=False),
        psoc6_partitions(),
        patch("esphome.framework_helpers.run_command_ok", return_value=True) as run,
    ):
        yield run


def _cmd(run: MagicMock) -> list[str]:
    return run.call_args.args[0]


def test_builds_with_sysbuild_in_the_workspace(
    build: MagicMock, tmp_path: Path
) -> None:
    assert run_compile(None, {}) is True

    cmd = _cmd(build)
    assert "--sysbuild" in cmd
    assert cmd[cmd.index("-b") + 1] == "xiao_stm32c5"
    assert cmd[cmd.index("-d") + 1] == str(tmp_path / "build" / ".west_build")
    assert build.call_args.kwargs["cwd"] == str(tmp_path / "ws")
    env = build.call_args.kwargs["env"]
    assert env["ZEPHYR_BASE"] == str(tmp_path / "ws" / "zephyr")
    assert env["ZEPHYR_SDK_INSTALL_DIR"] == str(Path("/sdk"))


def test_modules_join_the_cmake_lists(build: MagicMock, tmp_path: Path) -> None:
    """In CMakeLists, not on the command line, where they would hide the libraries."""
    run_compile(None, {})

    cmake_lists = (tmp_path / "build" / "zephyr" / "CMakeLists.txt").read_text()
    assert (tmp_path / "module").as_posix() in cmake_lists
    assert not any("EXTRA_ZEPHYR_MODULES" in arg for arg in _cmd(build))


def test_board_root_shields_and_snippets(build: MagicMock, tmp_path: Path) -> None:
    zephyr_data()[KEY_BOARD_ROOT] = tmp_path / "boards"
    zephyr_data()[KEY_SHIELDS] = ["a", "b"]
    zephyr_data()[KEY_SNIPPETS] = ["cdc-acm-console"]

    run_compile(None, {})

    cmd = _cmd(build)
    split = cmd.index("--")
    assert cmd[cmd.index("-S") + 1] == "cdc-acm-console"
    assert cmd.index("-S") < split
    assert f"-DBOARD_ROOT={tmp_path / 'boards'}" in cmd[split:]
    assert "-DSHIELD=a;b" in cmd[split:]


@pytest.mark.parametrize("skip", [True, False])
def test_skip_bootloader_builds_only_the_app(build: MagicMock, skip: bool) -> None:
    """MCUboot is still configured, which the app's signing needs."""
    CORE.skip_bootloader = skip

    run_compile(None, {})

    cmd = _cmd(build)
    assert ("--domain" in cmd[: cmd.index("--")]) is skip


def test_fails_with_west(build: MagicMock) -> None:
    build.return_value = False
    with pytest.raises(EsphomeError, match="Zephyr native build failed"):
        run_compile(None, {})


def test_needs_the_variant_toolchain(build: MagicMock) -> None:
    with (
        patch(
            "esphome.components.zephyr.zephyr_variant",
            return_value=replace(stm32c5.VARIANT, toolchain=None),
        ),
        pytest.raises(EsphomeError, match="names no Zephyr SDK toolchain"),
    ):
        run_compile(None, {})
    build.assert_not_called()


def _west_build_for_mcuboot(
    *args: object, hex_output: bool = True, **_: object
) -> bool:
    """West build output of an MCUboot app; any west flash succeeds."""
    if "flash" in args[0]:
        return True
    app_dir = Path(CORE.firmware_bin).parent
    app_dir.mkdir(parents=True, exist_ok=True)
    (app_dir / ".config").write_text("CONFIG_BOOTLOADER_MCUBOOT=y\n")
    runners = "config:\n  elf_file: zephyr.elf\n  bin_file: zephyr.signed.bin\n"
    images = ["zephyr.elf", "zephyr.signed.bin"]
    if hex_output:
        runners += "  hex_file: zephyr.signed.hex\n"
        images += ["zephyr.hex", "zephyr.signed.hex", "zephyr.factory.hex"]
    (app_dir / "runners.yaml").write_text(runners)
    for name in images:
        (app_dir / name).write_text(
            intel_hex((PSOC6_SLOT0, 32)) if name.endswith(".hex") else "built"
        )
    return True


def test_a_failed_post_build_check_leaves_nothing_to_deploy(
    build: MagicMock,
) -> None:
    app_dir = Path(CORE.firmware_bin).parent
    build.side_effect = _west_build_for_mcuboot

    def post_build(*_args: object) -> None:
        raise EsphomeError("signed with another key")

    with (
        patch("esphome.components.zephyr._variant_hook", return_value=post_build),
        pytest.raises(EsphomeError, match="another key"),
    ):
        run_compile(None, {})

    assert sorted(path.name for path in app_dir.iterdir()) == [
        ".config",
        "runners.yaml",
        "zephyr.elf",
        "zephyr.hex",
    ]


def _upload_over_pyocd(build: MagicMock) -> None:
    with (
        patch(
            "esphome.components.zephyr.framework.check_and_install",
            return_value=(Path("/py"), Path("/ws"), {}),
        ),
        patch("esphome.components.zephyr.build_zephyr.run_command_ok", build),
    ):
        upload_program({}, object(), "PYOCD")


def _west_flashes(build: MagicMock) -> list[list[str]]:
    return [call.args[0] for call in build.call_args_list if "flash" in call.args[0]]


@pytest.mark.parametrize(
    "post_build_error", [EsphomeError("signed with another key"), KeyboardInterrupt()]
)
def test_a_failed_mcuboot_build_is_never_flashed(
    build: MagicMock, post_build_error: BaseException
) -> None:
    """The pyocd runner would flash the unsigned zephyr.elf left behind; MCUboot rejects it."""
    build.side_effect = _west_build_for_mcuboot
    with (
        patch(
            "esphome.components.zephyr._variant_hook",
            return_value=MagicMock(side_effect=post_build_error),
        ),
        pytest.raises(type(post_build_error)),
    ):
        run_compile(None, {})

    with pytest.raises(EsphomeError, match="recompile before flashing"):
        _upload_over_pyocd(build)
    assert not _west_flashes(build)


def test_a_checked_mcuboot_build_is_flashed_until_an_image_changes(
    build: MagicMock,
) -> None:
    build.side_effect = _west_build_for_mcuboot
    with patch("esphome.components.zephyr._variant_hook", return_value=None):
        run_compile(None, {})

    _upload_over_pyocd(build)
    assert _west_flashes(build)[0][-2:] == ["--runner", "pyocd"]

    build.reset_mock()
    (Path(CORE.firmware_bin).parent / "zephyr.signed.hex").write_text("tampered")
    with pytest.raises(EsphomeError, match="recompile before flashing"):
        _upload_over_pyocd(build)
    assert not _west_flashes(build)


def test_a_checked_bin_only_mcuboot_build_is_kept_and_flashed(
    build: MagicMock,
) -> None:
    """Like the default Zephyr ESP32-H2 build, which writes no HEX."""
    build.side_effect = lambda *args, **kwargs: _west_build_for_mcuboot(
        *args, hex_output=False, **kwargs
    )
    with patch("esphome.components.zephyr._variant_hook", return_value=None):
        assert run_compile(None, {})

    assert Path(CORE.firmware_bin).is_file()
    _upload_over_pyocd(build)
    assert _west_flashes(build)


def test_a_confirmed_hex_writing_into_slot_1_is_never_recorded(
    build: MagicMock,
) -> None:
    """The pinned imgtool pads a confirmed image to slot 1's size."""

    def west_build(*args: object, **kwargs: object) -> bool:
        _west_build_for_mcuboot(*args, **kwargs)
        (Path(CORE.firmware_bin).parent / "zephyr.signed.confirmed.hex").write_text(
            intel_hex((PSOC6_SLOT0, 32), (0x10107C00, 16))
        )
        return True

    build.side_effect = west_build
    with (
        patch("esphome.components.zephyr._variant_hook", return_value=None),
        pytest.raises(EsphomeError, match="0x10107C00.*outside slot 0"),
    ):
        run_compile(None, {})

    app_dir = Path(CORE.firmware_bin).parent
    assert not list(app_dir.glob("zephyr.signed*"))
    assert not (app_dir / "esphome-validated.json").exists()
