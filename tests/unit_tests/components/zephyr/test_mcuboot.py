"""Tests for the MCUboot swap-size check after a Zephyr RTOS build."""

from collections.abc import Callable
from dataclasses import dataclass, field
import os
from pathlib import Path
import pickle
import sys
from typing import Any
from unittest.mock import patch

import pytest

from esphome.components.zephyr import mcuboot
from esphome.components.zephyr.dts_lookup import _DtsReadError
from esphome.components.zephyr.mcuboot import (
    VALIDATED_IMAGES,
    _mcuboot_swap_limit,
    _read_slot_layout,
    check_mcuboot_swap_limit,
    mark_signed_images_validated,
    validated_images,
)
from esphome.core import EsphomeError
from tests.unit_tests.components.zephyr.mcuboot_images import (
    intel_hex,
    psoc6_partitions,
)

# Pico W with swap using offset: two 0xd0000 slots of 4 KB sectors, 1 byte writes
PICO_W_LAYOUT = {
    "slot0": 0xD0000,
    "slot1": 0xD0000,
    "sector": 4096,
    "write_size": 1,
    "scratch": None,
}
PICO_W_LIMIT = 0xD0000 - 2 * 4096


@pytest.mark.parametrize(
    ("args", "limit"),
    [
        # Upstream's nRF52 ItsyBitsy case: a 97 sector slot swaps in 95 sectors
        (("move", 0x61000, 0x61000, 4096, 4, 128, 8), 389_120),
        # Offset: the trailer sector and the padding sector come off the secondary slot
        (("offset", 0xD0000, 0xD0000, 4096, 1, 208, 8), PICO_W_LIMIT),
        (("offset", 0xD1000, 0xD0000, 4096, 1, 209, 8), PICO_W_LIMIT),
        # Scratch, trailer within the last sector: 16 * 3 * 4 + 48 bytes come off
        (("scratch", 0x10000, 0x10000, 4096, 4, 16, 8, 4096), 0x10000 - 240),
        # Scratch, trailer over 7 sectors with 48 bytes in the first: 24 bytes of padding
        (("scratch", 0x10000, 0x10000, 4096, 8, 1024, 8, 4096), 0x10000 - 24_624 - 24),
        # A scratch area smaller than a sector cannot swap at all
        (("scratch", 0x10000, 0x10000, 4096, 4, 16, 8, 2048), 0),
    ],
)
def test_mcuboot_swap_limit(args: tuple, limit: int) -> None:
    assert _mcuboot_swap_limit(*args) == limit


def _mcuboot_build(tmp_path: Path, config: str, image_size: int | None) -> Path:
    config_path = tmp_path / "mcuboot" / "zephyr" / ".config"
    config_path.parent.mkdir(parents=True)
    config_path.write_text(config)
    image = tmp_path / "zephyr.signed.bin"
    if image_size is not None:
        image.write_bytes(b"\0" * image_size)
    return image


OFFSET_AUTO = "CONFIG_BOOT_SWAP_USING_OFFSET=y\nCONFIG_BOOT_MAX_IMG_SECTORS_AUTO=y\n"


@pytest.mark.parametrize(
    ("image_size", "error"),
    [
        (PICO_W_LIMIT, None),
        (
            PICO_W_LIMIT + 1,
            (
                f"{PICO_W_LIMIT + 1} bytes, but MCUboot can only swap in "
                f"{PICO_W_LIMIT} bytes.*at least 1 bytes"
            ),
        ),
    ],
)
def test_check_mcuboot_swap_limit(
    tmp_path: Path, image_size: int, error: str | None
) -> None:
    image = _mcuboot_build(tmp_path, OFFSET_AUTO, image_size)
    with patch.object(mcuboot, "_read_slot_layout", return_value=PICO_W_LAYOUT):
        if error is None:
            check_mcuboot_swap_limit(tmp_path, image)
        else:
            with pytest.raises(EsphomeError, match=error):
                check_mcuboot_swap_limit(tmp_path, image)
    # An image MCUboot would refuse is not left for a later upload to send
    assert image.is_file() is (error is None)


@pytest.mark.parametrize(
    "config",
    [
        None,  # no MCUboot in the build
        "CONFIG_SINGLE_APPLICATION_SLOT=y\n",
        "CONFIG_BOOT_UPGRADE_ONLY=y\n",
    ],
)
def test_check_mcuboot_swap_limit_without_a_swap(
    tmp_path: Path, config: str | None
) -> None:
    image = tmp_path / "zephyr.signed.bin"
    if config is not None:
        image = _mcuboot_build(tmp_path, config, 10_000_000)
    with patch.object(mcuboot, "_read_slot_layout") as read_layout:
        check_mcuboot_swap_limit(tmp_path, image)
    read_layout.assert_not_called()


def test_check_mcuboot_swap_limit_warns_without_the_image(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    image = _mcuboot_build(tmp_path, OFFSET_AUTO, None)
    check_mcuboot_swap_limit(tmp_path, image)
    assert "Skipping the MCUboot slot size check" in caplog.text


def test_check_mcuboot_swap_limit_warns_without_the_devicetree(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    image = _mcuboot_build(tmp_path, OFFSET_AUTO, 10_000_000)
    check_mcuboot_swap_limit(tmp_path, image)
    assert "Skipping the MCUboot slot size check" in caplog.text


def test_check_mcuboot_swap_limit_uses_the_configured_sector_count(
    tmp_path: Path,
) -> None:
    """CONFIG_BOOT_MAX_IMG_SECTORS sizes the trailer when the auto count is off."""
    config = "CONFIG_BOOT_SWAP_USING_MOVE=y\nCONFIG_BOOT_MAX_IMG_SECTORS=128\n"
    image = _mcuboot_build(tmp_path, config, 389_121)
    layout = {
        "slot0": 0x61000,
        "slot1": 0x61000,
        "sector": 4096,
        "write_size": 4,
        "scratch": None,
    }
    with (
        patch.object(mcuboot, "_read_slot_layout", return_value=layout),
        pytest.raises(EsphomeError, match="can only swap in 389120 bytes"),
    ):
        check_mcuboot_swap_limit(tmp_path, image)


# Stand-ins for the edtlib objects edt.pickle holds; edtlib isn't installed for tests


@dataclass
class _Reg:
    size: int
    addr: int = 0


@dataclass
class _Prop:
    val: int


@dataclass
class _Node:
    path: str
    regs: list[_Reg] = field(default_factory=list)
    props: dict[str, _Prop] = field(default_factory=dict)
    parent: "_Node | None" = None
    compats: list[str] = field(default_factory=list)
    children: dict[str, "_Node"] = field(default_factory=dict)
    status: str = "okay"


@dataclass
class _Edt:
    label2node: dict[str, _Node]
    chosen_nodes: dict[str, _Node] = field(default_factory=dict)

    @property
    def nodes(self) -> list[_Node]:
        """Every node in the trees of the labeled and chosen nodes."""
        found: dict[int, _Node] = {}
        pending = [*self.label2node.values(), *self.chosen_nodes.values()]
        for node in list(pending):
            while node.parent is not None:
                node = node.parent
            pending.append(node)
        while pending:
            node = pending.pop()
            if id(node) not in found:
                found[id(node)] = node
                pending.extend(node.children.values())
        return list(found.values())


def _partition(edt: _Edt, label: str, reg: _Reg) -> _Node:
    partitions = edt.label2node["slot0_partition"].parent
    assert partitions is not None
    node = _Node(
        f"{partitions.path}/{label}",
        [reg],
        parent=partitions,
        compats=["zephyr,mapped-partition"],
    )
    partitions.children[label] = edt.label2node[label] = node
    return node


def _edt(flash_props: dict[str, int], scratch: bool = False) -> _Edt:
    controller = _Node("/soc/flash-controller")
    flash = _Node(
        "/soc/flash-controller/flash@0",
        props={k: _Prop(v) for k, v in flash_props.items()},
        parent=controller,
        compats=["soc-nv-flash"],
    )
    controller.children = {"flash@0": flash}
    partitions = _Node(
        "/soc/flash-controller/flash@0/partitions",
        parent=flash,
        compats=["fixed-partitions"],
    )
    labels = {
        f"slot{index}_partition": _Node(
            f"/soc/flash-controller/flash@0/partitions/slot{index}",
            [_Reg(0xD0000)],
            parent=partitions,
        )
        for index in (0, 1)
    }
    if scratch:
        labels["scratch_partition"] = _Node(
            "/soc/flash-controller/flash@0/partitions/scratch",
            [_Reg(0x2000)],
            parent=partitions,
        )
    partitions.children = dict(labels)
    flash.children = {"partitions": partitions}
    return _Edt(labels)


FLASH_PROPS = {"erase-block-size": 4096, "write-block-size": 1}
# Imported inside _read_slot_layout(), so patched where it is defined
_LOAD_EDTLIB = "esphome.components.zephyr.dts_lookup._load_edtlib"


def _mcuboot_dir(tmp_path: Path, edt: object | bytes | None) -> Path:
    mcuboot_dir = tmp_path / "mcuboot"
    (mcuboot_dir / "zephyr").mkdir(parents=True, exist_ok=True)
    (mcuboot_dir / "CMakeCache.txt").write_text(
        "CMAKE_BUILD_TYPE:STRING=MinSizeRel\nZEPHYR_BASE:PATH=/sdk/zephyr\n"
    )
    if edt is not None:
        data = edt if isinstance(edt, bytes) else pickle.dumps(edt)
        (mcuboot_dir / "zephyr" / "edt.pickle").write_bytes(data)
    return mcuboot_dir


@pytest.mark.parametrize("scratch", [False, True])
def test_read_slot_layout(tmp_path: Path, scratch: bool) -> None:
    mcuboot_dir = _mcuboot_dir(tmp_path, _edt(FLASH_PROPS, scratch))
    with patch(_LOAD_EDTLIB, return_value=object()) as load_edtlib:
        layout = _read_slot_layout(mcuboot_dir)
    load_edtlib.assert_called_once_with(Path("/sdk/zephyr"))
    assert layout == {**PICO_W_LAYOUT, "scratch": 0x2000 if scratch else None}


@pytest.mark.parametrize(
    ("edt", "edtlib", "message"),
    [
        (_edt(FLASH_PROPS), _DtsReadError("can't load edtlib"), "can't load edtlib"),
        (b"not a pickle", object(), "edt.pickle"),
        (_Edt({}), object(), "no slot0/slot1 partition"),
        (_edt({"erase-block-size": 4096}), object(), "has no erase-block-size"),
    ],
)
def test_read_slot_layout_warns_when_it_cannot_read(
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    edt: object,
    edtlib: object,
    message: str,
) -> None:
    mcuboot_dir = _mcuboot_dir(tmp_path, edt)
    error = edtlib if isinstance(edtlib, Exception) else None
    with patch(_LOAD_EDTLIB, return_value=edtlib, side_effect=error):
        assert _read_slot_layout(mcuboot_dir) is None
    assert "Skipping the MCUboot slot size check" in caplog.text
    assert message in caplog.text


def test_read_slot_layout_without_zephyr_base(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    mcuboot_dir = _mcuboot_dir(tmp_path, _edt(FLASH_PROPS))
    (mcuboot_dir / "CMakeCache.txt").write_text("CMAKE_BUILD_TYPE:STRING=MinSizeRel\n")
    with patch(_LOAD_EDTLIB) as load_edtlib:
        assert _read_slot_layout(mcuboot_dir) is None
    load_edtlib.assert_not_called()
    assert "no ZEPHYR_BASE in" in caplog.text


_LOGICAL_BOOT = (
    "CONFIG_BOOT_SWAP_USING_OFFSET=y\n"
    "CONFIG_MCUBOOT_LOGICAL_SECTOR_SIZE=0x4000\n"
    "CONFIG_BOOT_MAX_IMG_SECTORS=58\n"
    "CONFIG_MCUBOOT_BOOT_MAX_ALIGN=512\n"
)
_LOGICAL_APP = (
    "CONFIG_MCUBOOT_BOOTLOADER_MODE_SWAP_USING_OFFSET=y\n"
    "CONFIG_MCUBOOT_IMG_MANAGER=y\n"
    "CONFIG_IMG_CUSTOM_SECTOR_SIZE=16384\n"
    "CONFIG_MCUBOOT_BOOT_MAX_ALIGN=512\n"
    'CONFIG_MCUBOOT_EXTRA_IMGTOOL_ARGS="--max-sectors 58"\n'
)
# imgtool sign --slot-size 0xE8000 --align 512 --max-sectors 58: three 512-byte
# status writes for each of 58 sectors, four 512-byte flags and the aligned magic
_PSOC6_SIGNABLE = 0xE8000 - (58 * 3 * 512 + 4 * 512 + 512)


def _psoc6_logical_edt() -> _Edt:
    edt = _edt({"erase-block-size": 512, "write-block-size": 512})
    slot0 = edt.label2node["slot0_partition"]
    slot1 = edt.label2node["slot1_partition"]
    assert slot0.parent is not None and slot0.parent.parent is not None
    slot0.parent.parent.regs = [_Reg(0x200000, 0x10000000)]
    # As the PSoC 6 devicetree: mapped partitions in a plain partitions node
    slot0.parent.compats = []
    slot0.regs = [_Reg(0xE4000, 0x10020000)]
    slot1.regs = [_Reg(0xE8000, 0x10104000)]
    slot0.compats = slot1.compats = ["zephyr,mapped-partition"]
    _partition(edt, "boot_partition", _Reg(0x20000, 0x10000000))
    storage = _partition(edt, "storage_partition", _Reg(0x10000, 0x101F0000))
    edt.chosen_nodes["zephyr,settings-partition"] = storage
    return edt


def _uploader_config(tmp_path: Path, text: str, edt: _Edt | None = None) -> None:
    app_dir = tmp_path / "zephyr"
    config = app_dir / "zephyr" / ".config"
    config.parent.mkdir(parents=True)
    config.write_text(text)
    (app_dir / "CMakeCache.txt").write_text("ZEPHYR_BASE:PATH=/sdk/zephyr\n")
    (config.parent / "edt.pickle").write_bytes(
        pickle.dumps(edt or _psoc6_logical_edt())
    )


def test_psoc6_imgtool_limit_is_below_the_mcuboot_limit() -> None:
    """Offset swap needs two status writes per sector, but imgtool reserves three."""
    mcuboot_limit = _mcuboot_swap_limit(
        "offset", 0xE4000, 0xE8000, 0x4000, 512, 58, 512
    )
    assert mcuboot_limit == 868_352
    assert _PSOC6_SIGNABLE == 858_624 < mcuboot_limit


@pytest.mark.parametrize("size", [_PSOC6_SIGNABLE, _PSOC6_SIGNABLE + 1])
def test_logical_offset_signed_capacity(tmp_path: Path, size: int) -> None:
    image = _mcuboot_build(tmp_path, _LOGICAL_BOOT, size)
    _mcuboot_dir(tmp_path, _psoc6_logical_edt())
    _uploader_config(tmp_path, _LOGICAL_APP)
    with patch(_LOAD_EDTLIB):
        if size == _PSOC6_SIGNABLE:
            check_mcuboot_swap_limit(tmp_path, image)
        else:
            with pytest.raises(
                EsphomeError, match="imgtool can only sign 858624 bytes"
            ):
                check_mcuboot_swap_limit(tmp_path, image)
    assert image.is_file() is (size == _PSOC6_SIGNABLE)


def test_a_failed_check_leaves_nothing_to_deploy(tmp_path: Path) -> None:
    image = _mcuboot_build(tmp_path, _LOGICAL_BOOT, _PSOC6_SIGNABLE + 1)
    kept = image.with_name("zephyr.hex")
    deployable = [
        image.with_name(name)
        for name in (
            "zephyr.signed.hex",
            "zephyr.signed.confirmed.bin",
            "zephyr.signed.confirmed.hex",
            mcuboot.FACTORY_HEX,
        )
    ]
    for path in (kept, *deployable):
        path.write_text("built")
    _mcuboot_dir(tmp_path, _psoc6_logical_edt())
    _uploader_config(tmp_path, _LOGICAL_APP)
    with patch(_LOAD_EDTLIB), pytest.raises(EsphomeError, match="can only sign"):
        check_mcuboot_swap_limit(tmp_path, image)
    assert kept.is_file()
    assert not any(path.exists() for path in (image, *deployable))


@pytest.mark.parametrize(
    "args",
    [
        "-M58",
        "-M 58",
        "--max-sectors 58",
        "--max-sectors=58",
        "-cM58",
        "-c -M 58",
        "--max-sectors 128 -M58",
        "--pad-sig -M58 --sha 256",
    ],
)
@pytest.mark.parametrize("size", [_PSOC6_SIGNABLE, _PSOC6_SIGNABLE + 1])
def test_max_sectors_spellings_share_the_signing_limit(
    tmp_path: Path, args: str, size: int
) -> None:
    """Every form imgtool reads as --max-sectors 58 gives the 858,624-byte limit."""
    image = _mcuboot_build(tmp_path, _LOGICAL_BOOT, size)
    _mcuboot_dir(tmp_path, _psoc6_logical_edt())
    _uploader_config(
        tmp_path,
        _LOGICAL_APP.replace('"--max-sectors 58"', f'"{args}"'),
    )
    with patch(_LOAD_EDTLIB):
        if size == _PSOC6_SIGNABLE:
            check_mcuboot_swap_limit(tmp_path, image)
        else:
            with pytest.raises(EsphomeError, match="can only sign 858624 bytes"):
                check_mcuboot_swap_limit(tmp_path, image)


@pytest.mark.parametrize(
    ("args", "options"),
    [
        ("-M58", {"--max-sectors": ["58"]}),
        ("-M=58", {"--max-sectors": ["=58"]}),
        ("-cM 58", {"--clear": [], "--max-sectors": ["58"]}),
        ("-kfoo.key", {"--key": ["foo.key"]}),
        ("-ck foo.key", {"--clear": [], "--key": ["foo.key"]}),
        ("--key=a --key b", {"--key": ["b"]}),
        ("--custom-tlv 0xa0 x", {"--custom-tlv": ["0xa0", "x"]}),
        ("--custom-tlv=0xa0 x", {"--custom-tlv": ["0xa0", "x"]}),
        ("-M -5", {"--max-sectors": ["-5"]}),
        ("", {}),
    ],
)
def test_imgtool_options_parse_like_click(
    args: str, options: dict[str, list[str]]
) -> None:
    assert mcuboot.imgtool_options(args) == options


@pytest.mark.parametrize(
    ("args", "message"),
    [
        ("-M", "needs 1 value"),
        ("--custom-tlv 0xa0", "needs 2 value"),
        ("--pad=yes", "does not take a value"),
        ("--max-sector 58", "no option --max-sector"),
        ("-Z", "no option -Z"),
        ("-cZ", "no option -Z"),
        ("58", "unexpected argument"),
        ("-- -M58", "unexpected argument '--'"),
    ],
)
def test_imgtool_options_reject_what_imgtool_rejects(args: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        mcuboot.imgtool_options(args)


@pytest.mark.parametrize(
    ("args", "limit"),
    [
        ("", 0xE8000 - (128 * 3 * 512 + 4 * 512 + 512)),
        ('"-M58"', _PSOC6_SIGNABLE),
        ('"-S 0xE4000 -M58"', 0xE4000 - (58 * 3 * 512 + 4 * 512 + 512)),
        ('"--max-sectors=58"', _PSOC6_SIGNABLE),
        ('"-M 58 --max-align 1024"', 0xE8000 - (58 * 3 * 512 + 4 * 1024 + 1024)),
        ('"--overwrite-only"', 0xE8000 - (2 * 512 + 512)),
    ],
)
def test_imgtool_signing_limit(args: str, limit: int) -> None:
    uploader = {"CONFIG_MCUBOOT_EXTRA_IMGTOOL_ARGS": args} if args else {}
    assert mcuboot._imgtool_signing_limit(uploader, 0xE8000, 512) == limit


@pytest.mark.parametrize(
    ("boot", "app", "message"),
    [
        (
            _LOGICAL_BOOT,
            _LOGICAL_APP.replace("CONFIG_IMG_CUSTOM_SECTOR_SIZE=16384\n", ""),
            "does not match.*CONFIG_IMG_CUSTOM_SECTOR_SIZE",
        ),
        (
            _LOGICAL_BOOT,
            _LOGICAL_APP.replace("16384", "512"),
            "does not match.*CONFIG_IMG_CUSTOM_SECTOR_SIZE",
        ),
        (
            _LOGICAL_BOOT.replace("0x4000", "0x0"),
            _LOGICAL_APP,
            "logical sector size \\(0\\) does not match",
        ),
        (
            _LOGICAL_BOOT.replace("=58", "=57"),
            _LOGICAL_APP,
            "needs at least 58 sectors",
        ),
        (
            _LOGICAL_BOOT,
            _LOGICAL_APP.replace("ALIGN=512", "ALIGN=256"),
            "requires matching.*CONFIG_MCUBOOT_BOOT_MAX_ALIGN",
        ),
        (
            _LOGICAL_BOOT.replace("=y", "=n", 1),
            _LOGICAL_APP,
            "requires offset swap",
        ),
        (
            _LOGICAL_BOOT.replace("CONFIG_BOOT_MAX_IMG_SECTORS=58\n", ""),
            _LOGICAL_APP,
            "requires an explicit",
        ),
        (
            _LOGICAL_BOOT.replace("0x4000", "0x3800"),
            _LOGICAL_APP.replace("16384", "14336"),
            "logical sectors, physical flash rows",
        ),
    ],
)
def test_invalid_logical_geometry_blocks_signed_artifact(
    tmp_path: Path, boot: str, app: str, message: str
) -> None:
    image = _mcuboot_build(tmp_path, boot, 4096)
    _mcuboot_dir(tmp_path, _psoc6_logical_edt())
    _uploader_config(tmp_path, app)
    with patch(_LOAD_EDTLIB), pytest.raises(EsphomeError, match=message):
        check_mcuboot_swap_limit(tmp_path, image)
    assert not image.exists()


def test_logical_geometry_without_an_uploader_is_not_checked(tmp_path: Path) -> None:
    image = _mcuboot_build(tmp_path, _LOGICAL_BOOT, 0xD4001)
    _uploader_config(tmp_path, "")
    check_mcuboot_swap_limit(tmp_path, image)
    assert image.is_file()


def test_logical_offset_requires_devicetree(tmp_path: Path) -> None:
    image = _mcuboot_build(tmp_path, _LOGICAL_BOOT, 4096)
    _uploader_config(tmp_path, _LOGICAL_APP)
    with pytest.raises(EsphomeError, match="Cannot verify MCUboot logical geometry"):
        check_mcuboot_swap_limit(tmp_path, image)
    assert not image.exists()


def test_logical_offset_requires_matching_uploader_partitions(tmp_path: Path) -> None:
    image = _mcuboot_build(tmp_path, _LOGICAL_BOOT, 4096)
    _mcuboot_dir(tmp_path, _psoc6_logical_edt())
    uploader_edt = _psoc6_logical_edt()
    uploader_edt.label2node["slot1_partition"].regs[0].addr += 0x4000
    _uploader_config(tmp_path, _LOGICAL_APP, uploader_edt)
    with (
        patch(_LOAD_EDTLIB),
        pytest.raises(EsphomeError, match="does not match.*uploader's flash layout"),
    ):
        check_mcuboot_swap_limit(tmp_path, image)
    assert not image.exists()


@pytest.mark.parametrize(
    ("label", "reg", "message"),
    [
        # Overlaps the last 16 KiB of slot 1, where MCUboot keeps its swap status
        ("storage_partition", _Reg(0x10000, 0x101E8000), "slot1.*storage.*overlap"),
        ("boot_partition", _Reg(0x24000, 0x10000000), "boot.*slot0.*overlap"),
    ],
)
@pytest.mark.parametrize("tree", ["mcuboot", "zephyr"])
def test_logical_offset_rejects_overlapping_partitions(
    tmp_path: Path, label: str, reg: _Reg, message: str, tree: str
) -> None:
    image = _mcuboot_build(tmp_path, _LOGICAL_BOOT, 4096)
    overlapping = _psoc6_logical_edt()
    overlapping.label2node[label].regs = [reg]
    _mcuboot_dir(tmp_path, overlapping if tree == "mcuboot" else _psoc6_logical_edt())
    _uploader_config(tmp_path, _LOGICAL_APP, overlapping if tree == "zephyr" else None)
    with patch(_LOAD_EDTLIB), pytest.raises(EsphomeError, match=message):
        check_mcuboot_swap_limit(tmp_path, image)
    assert not image.exists()


def test_logical_offset_rejects_a_settings_partition_in_a_slot(tmp_path: Path) -> None:
    image = _mcuboot_build(tmp_path, _LOGICAL_BOOT, 4096)
    _mcuboot_dir(tmp_path, _psoc6_logical_edt())
    uploader_edt = _psoc6_logical_edt()
    settings = _Node(
        "/soc/flash-controller/flash@0/settings",
        [_Reg(0x4000, 0x101E8000)],
        parent=uploader_edt.label2node["slot1_partition"].parent,
        compats=["zephyr,mapped-partition"],
    )
    uploader_edt.chosen_nodes["zephyr,settings-partition"] = settings
    _uploader_config(tmp_path, _LOGICAL_APP, uploader_edt)
    with patch(_LOAD_EDTLIB), pytest.raises(EsphomeError, match="settings.*overlap"):
        check_mcuboot_swap_limit(tmp_path, image)


def _flash_child(edt: _Edt, parent: _Node, name: str, **node: Any) -> _Node:
    child = _Node(f"{parent.path}/{name}", parent=parent, **node)
    parent.children[name] = child
    return child


def _settings_under_flash(edt: _Edt) -> None:
    """A chosen settings partition directly below the flash, in slot 1's trailer."""
    flash = edt.label2node["slot0_partition"].parent.parent
    edt.chosen_nodes["zephyr,settings-partition"] = _flash_child(
        edt,
        flash,
        "settings",
        regs=[_Reg(0x4000, 0x101E8000)],
        compats=["zephyr,mapped-partition"],
    )


def _fixed_partition_in_a_second_table(edt: _Edt) -> None:
    flash = edt.label2node["slot0_partition"].parent.parent
    table = _flash_child(edt, flash, "extra", compats=["fixed-partitions"])
    _flash_child(edt, table, "log", regs=[_Reg(0x4000, 0x1E8000)])


def _fixed_partition_under_the_controller(edt: _Edt) -> None:
    """Zephyr maps this and the slots to one device, the flash controller."""
    controller = edt.label2node["slot0_partition"].parent.parent.parent
    table = _flash_child(edt, controller, "partitions", compats=["fixed-partitions"])
    edt.chosen_nodes["zephyr,settings-partition"] = _flash_child(
        edt, table, "settings", regs=[_Reg(0x4000, 0x1E8000)]
    )


def _nested_in(label: str, reg: _Reg, name: str = "nvs") -> Callable[[_Edt], None]:
    def place(edt: _Edt) -> None:
        edt.chosen_nodes["zephyr,settings-partition"] = _flash_child(
            edt,
            edt.label2node[label],
            name,
            regs=[reg],
            compats=["zephyr,mapped-partition"],
        )

    return place


def _sibling_inside_storage(edt: _Edt) -> None:
    _partition(edt, "nvs_partition", _Reg(0x4000, 0x101F4000))


@pytest.mark.parametrize(
    ("place", "message"),
    [
        (_settings_under_flash, "slot1.*settings.*overlap"),
        (_fixed_partition_in_a_second_table, "slot1.*extra/log.*overlap"),
        (
            _fixed_partition_under_the_controller,
            "slot1.*controller/partitions.*overlap",
        ),
        # Nested partitions may not reach into a slot or out of their parent
        (_nested_in("slot1_partition", _Reg(0x4000, 0x101E8000)), "slot1 and.*nvs"),
        (_nested_in("boot_partition", _Reg(0x4000, 0x10000000)), "boot.*nvs.*overlap"),
        (
            _nested_in("storage_partition", _Reg(0x18000, 0x101E8000)),
            "slot1 and .*storage_partition/nvs",
        ),
        (_sibling_inside_storage, "storage.*nvs_partition overlap"),
    ],
)
@pytest.mark.parametrize("tree", ["mcuboot", "zephyr"])
def test_logical_offset_finds_partitions_anywhere_on_the_flash(
    tmp_path: Path, place: Callable[[_Edt], None], message: str, tree: str
) -> None:
    image = _mcuboot_build(tmp_path, _LOGICAL_BOOT, 4096)
    overlapping = _psoc6_logical_edt()
    place(overlapping)
    _mcuboot_dir(tmp_path, overlapping if tree == "mcuboot" else _psoc6_logical_edt())
    _uploader_config(tmp_path, _LOGICAL_APP, overlapping if tree == "zephyr" else None)
    with patch(_LOAD_EDTLIB), pytest.raises(EsphomeError, match=message):
        check_mcuboot_swap_limit(tmp_path, image)


@pytest.mark.parametrize(
    "reg",
    [
        _Reg(0x4000, 0x101FC000),
        # Sharing the parent's start or its whole extent
        _Reg(0x8000, 0x101F0000),
        _Reg(0x10000, 0x101F0000),
    ],
)
def test_logical_offset_accepts_a_partition_nested_in_storage(
    tmp_path: Path, reg: _Reg
) -> None:
    """A settings area wholly inside its storage_partition parent is no overlap."""
    image = _mcuboot_build(tmp_path, _LOGICAL_BOOT, 4096)
    edt = _psoc6_logical_edt()
    _nested_in("storage_partition", reg)(edt)
    _mcuboot_dir(tmp_path, edt)
    _uploader_config(tmp_path, _LOGICAL_APP, edt)
    with patch(_LOAD_EDTLIB):
        check_mcuboot_swap_limit(tmp_path, image)


def test_logical_offset_ignores_partitions_flash_map_leaves_out(tmp_path: Path) -> None:
    """Disabled mapped partitions and other flash devices are not in the flash map."""
    image = _mcuboot_build(tmp_path, _LOGICAL_BOOT, 4096)
    edt = _psoc6_logical_edt()
    flash = edt.label2node["slot0_partition"].parent.parent
    _flash_child(
        edt,
        flash,
        "spare",
        regs=[_Reg(0x4000, 0x101E8000)],
        compats=["zephyr,mapped-partition"],
        status="disabled",
    )
    qspi = _Node("/soc/qspi")
    qspi_flash = _flash_child(
        edt,
        qspi,
        "flash",
        regs=[_Reg(0x800000, 0x18000000)],
        compats=["soc-nv-flash"],
    )
    _flash_child(
        edt,
        qspi_flash,
        "data",
        regs=[_Reg(0x4000, 0x18104000)],
        compats=["zephyr,mapped-partition"],
    )
    edt.label2node["qspi"] = qspi
    _mcuboot_dir(tmp_path, edt)
    _uploader_config(tmp_path, _LOGICAL_APP, edt)
    with patch(_LOAD_EDTLIB):
        check_mcuboot_swap_limit(tmp_path, image)


def test_logical_offset_needs_a_settings_partition_in_the_flash_map(
    tmp_path: Path,
) -> None:
    image = _mcuboot_build(tmp_path, _LOGICAL_BOOT, 4096)
    edt = _psoc6_logical_edt()
    edt.chosen_nodes["zephyr,settings-partition"] = _Node(
        "/soc/sram/settings", regs=[_Reg(0x4000, 0x08000000)]
    )
    _mcuboot_dir(tmp_path, _psoc6_logical_edt())
    _uploader_config(tmp_path, _LOGICAL_APP, edt)
    with (
        patch(_LOAD_EDTLIB),
        pytest.raises(EsphomeError, match="not a flash partition"),
    ):
        check_mcuboot_swap_limit(tmp_path, image)


# Stands in for Zephyr's scripts/build/mergehex.py: records its arguments, or fails
_FAKE_MERGEHEX = """
import sys
args = sys.argv[1:]
if "fail" in open(args[-1]).read():
    sys.exit(1)
open(args[args.index("-o") + 1], "w").write(" ".join(args))
"""


def _factory_build(tmp_path: Path, app: str = "app") -> tuple[Path, dict[str, str]]:
    build = tmp_path / ".west_build"
    for relpath, content in (
        ("mcuboot/zephyr/zephyr.hex", "boot"),
        ("zephyr/zephyr/zephyr.signed.hex", app),
    ):
        (build / relpath).parent.mkdir(parents=True, exist_ok=True)
        (build / relpath).write_text(content)
    script = tmp_path / "zephyr" / "scripts" / "build" / "mergehex.py"
    script.parent.mkdir(parents=True)
    script.write_text(_FAKE_MERGEHEX)
    return build, {**os.environ, "ZEPHYR_BASE": str(tmp_path / "zephyr")}


def test_factory_hex_merges_mcuboot_and_the_signed_app(tmp_path: Path) -> None:
    build, env = _factory_build(tmp_path)
    mcuboot.write_factory_hex(build, Path(sys.executable), env)
    args = (build / "zephyr/zephyr" / mcuboot.FACTORY_HEX).read_text().split()
    assert args[:2] == ["--overlap", "error"]
    assert args[-2:] == [
        str(build / "mcuboot/zephyr/zephyr.hex"),
        str(build / "zephyr/zephyr/zephyr.signed.hex"),
    ]


def test_factory_hex_is_not_left_behind_by_a_failed_merge(tmp_path: Path) -> None:
    build, env = _factory_build(tmp_path, app="fail")
    factory = build / "zephyr/zephyr" / mcuboot.FACTORY_HEX
    factory.write_text("stale")
    with pytest.raises(EsphomeError, match="Failed to merge"):
        mcuboot.write_factory_hex(build, Path(sys.executable), env)
    assert not factory.exists()


def test_factory_hex_needs_both_images(tmp_path: Path) -> None:
    build, env = _factory_build(tmp_path)
    (build / "zephyr/zephyr/zephyr.signed.hex").unlink()
    with pytest.raises(EsphomeError, match="zephyr.signed.hex not found"):
        mcuboot.write_factory_hex(build, Path(sys.executable), env)


def test_factory_hex_skips_a_stale_bootloader(tmp_path: Path) -> None:
    build, env = _factory_build(tmp_path)
    factory = build / "zephyr/zephyr" / mcuboot.FACTORY_HEX
    factory.write_text("stale")
    with patch.object(mcuboot.CORE, "skip_bootloader", True):
        mcuboot.write_factory_hex(build, Path(sys.executable), env)
    assert not factory.exists()


# Stands in for imgtool.py verify: a signed image here holds the path of its key
_FAKE_IMGTOOL = """
import sys
args = sys.argv[1:]
assert args[:2] == ["verify", "-k"], args
with open(args[-1]) as f:
    sys.exit(0 if f.read() == "signed by " + args[2] else 1)
"""


def _signed_build(
    tmp_path: Path, extra_args: str = "--max-sectors 58", signer: Path | None = None
) -> tuple[Path, Path]:
    build = tmp_path / ".west_build"
    key = tmp_path / "keys" / "signing.key"
    key.parent.mkdir()
    key.write_text("not a key")
    imgtool = tmp_path / "imgtool.py"
    imgtool.write_text(_FAKE_IMGTOOL)
    app_dir = build / "zephyr" / "zephyr"
    app_dir.mkdir(parents=True)
    (build / "zephyr" / "CMakeCache.txt").write_text(
        f"ZEPHYR_BASE:PATH=/sdk/zephyr\nIMGTOOL:FILEPATH={imgtool}\n"
    )
    (app_dir / ".config").write_text(
        f'CONFIG_MCUBOOT_EXTRA_IMGTOOL_ARGS="{extra_args}"\n'
    )
    for name in mcuboot.SIGNED_IMAGES:
        (app_dir / name).write_text(f"signed by {signer or key}")
    return build, key


def test_verify_signed_images_checks_every_image(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    build, key = _signed_build(tmp_path)
    with caplog.at_level("INFO"):
        mcuboot.verify_signed_images(build, key, Path(sys.executable), dict(os.environ))
    assert f"against the MCUboot key {key}" in caplog.text


@pytest.mark.parametrize("name", mcuboot.SIGNED_IMAGES)
def test_verify_signed_images_rejects_another_signer(tmp_path: Path, name: str) -> None:
    build, key = _signed_build(tmp_path)
    (build / "zephyr/zephyr" / name).write_text("signed by /other.key")
    with pytest.raises(EsphomeError, match=f"{name} has no valid signature"):
        mcuboot.verify_signed_images(build, key, Path(sys.executable), dict(os.environ))


@pytest.mark.parametrize(
    ("extra_args", "match"),
    [
        ("-M58 -k/other.key", "sets --key"),
        ("--key=/other.key", "sets --key"),
        ("-ck /other.key", "sets --key"),
        ("--fix-sig sig.bin --fix-sig-pubkey pub", "sets --fix-sig, --fix-sig-pubkey"),
        ("--max-sectors", "is invalid"),
    ],
)
def test_verify_signed_images_rejects_key_options(
    tmp_path: Path, extra_args: str, match: str
) -> None:
    """Zephyr passes these after its --key, so imgtool would sign with them."""
    build, key = _signed_build(tmp_path, extra_args)
    with pytest.raises(EsphomeError, match=match):
        mcuboot.verify_signed_images(build, key, Path(sys.executable), dict(os.environ))


def test_verify_signed_images_needs_imgtool_and_the_key(tmp_path: Path) -> None:
    build, key = _signed_build(tmp_path)
    with pytest.raises(EsphomeError, match="no key file"):
        mcuboot.verify_signed_images(
            build, key.with_name("missing.key"), Path(sys.executable), {}
        )
    (build / "zephyr" / "CMakeCache.txt").write_text("ZEPHYR_BASE:PATH=/z\n")
    with pytest.raises(EsphomeError, match="no IMGTOOL"):
        mcuboot.verify_signed_images(build, key, Path(sys.executable), {})


@pytest.mark.parametrize(
    ("name", "chunks", "message"),
    [
        # The confirmed image's trailer, padded to slot 1's size
        ("zephyr.signed.confirmed.hex", [(0x10020000, 32), (0x10107C00, 16)], "slot 0"),
        ("zephyr.signed.hex", [(0x10103FF8, 16)], "0x10103FF8-0x10104008"),
        ("zephyr.signed.hex", [(0x1001FFF0, 16)], "outside slot 0"),
        ("zephyr.factory.hex", [(0x10000000, 16), (0x10104000, 16)], "MCUboot or"),
        ("zephyr.factory.hex", [(0x0FFFFFF0, 16)], "MCUboot or slot 0"),
    ],
)
def test_hex_images_writing_outside_their_partitions_are_never_recorded(
    tmp_path: Path, name: str, chunks: list[tuple[int, int]], message: str
) -> None:
    (tmp_path / "zephyr.signed.bin").write_bytes(b"signed")
    (tmp_path / name).write_text(intel_hex(*chunks))
    with psoc6_partitions(), pytest.raises(EsphomeError, match=message):
        mark_signed_images_validated(tmp_path)
    assert not (tmp_path / VALIDATED_IMAGES).exists()


def test_a_factory_hex_writing_between_mcuboot_and_slot_0_is_never_recorded(
    tmp_path: Path,
) -> None:
    """A partition (calibration data, say) in the gap belongs to neither."""
    (tmp_path / "zephyr.factory.hex").write_text(
        intel_hex((0x10000000, 16), (0x1001C000, 16), (0x10020000, 16))
    )
    partitions = ((0x10020000, 0x10104000), (0x10000000, 0x1001C000))
    with (
        patch.object(mcuboot, "_hex_partitions", return_value=partitions),
        pytest.raises(EsphomeError, match="0x1001C000-0x1001C010, outside MCUboot"),
    ):
        mark_signed_images_validated(tmp_path)
    assert not (tmp_path / VALIDATED_IMAGES).exists()


def test_a_factory_hex_may_cross_from_mcuboot_into_an_adjacent_slot_0(
    tmp_path: Path,
) -> None:
    (tmp_path / "zephyr.factory.hex").write_text(intel_hex((0x1001FFF8, 16)))
    with psoc6_partitions():
        mark_signed_images_validated(tmp_path)
    assert validated_images(tmp_path) == {"zephyr.factory.hex"}


def test_hex_images_inside_their_partitions_are_recorded(tmp_path: Path) -> None:
    (tmp_path / "zephyr.signed.hex").write_text(
        intel_hex((0x10020000, 32), (0x10103FF0, 16))
    )
    (tmp_path / "zephyr.factory.hex").write_text(
        intel_hex((0x10000000, 32), (0x10103FF0, 16))
    )
    with psoc6_partitions():
        mark_signed_images_validated(tmp_path)
    assert validated_images(tmp_path) == {"zephyr.signed.hex", "zephyr.factory.hex"}


def test_hex_partitions_are_read_from_the_devicetree(tmp_path: Path) -> None:
    edt = _psoc6_logical_edt()
    edt.label2node.pop("slot1_partition")  # not needed to place the HEX images
    _uploader_config(tmp_path, "", edt)
    with patch(_LOAD_EDTLIB):
        assert mcuboot._hex_partitions(tmp_path / "zephyr") == (
            (0x10020000, 0x10104000),
            (0x10000000, 0x10020000),
        )


def test_hex_partitions_add_the_flash_address_to_fixed_partitions(
    tmp_path: Path,
) -> None:
    edt = _edt(FLASH_PROPS)
    edt.label2node["slot0_partition"].parent.parent.regs = [_Reg(0x80000, 0x8000000)]
    edt.label2node["slot0_partition"].regs = [_Reg(0x20000, 0xC000)]
    _uploader_config(tmp_path, "", edt)
    with patch(_LOAD_EDTLIB):
        assert mcuboot._hex_partitions(tmp_path / "zephyr") == (
            (0x800C000, 0x802C000),
            None,
        )


def test_hex_partitions_need_slot_0(tmp_path: Path) -> None:
    edt = _psoc6_logical_edt()
    edt.label2node.pop("slot0_partition")
    _uploader_config(tmp_path, "", edt)
    with patch(_LOAD_EDTLIB), pytest.raises(EsphomeError, match="no slot0_partition"):
        mcuboot._hex_partitions(tmp_path / "zephyr")


@pytest.mark.parametrize(
    "line",
    ["10000000", ":0100000000FE", ":01000000000000"],
    ids=["start", "sum", "len"],
)
def test_a_malformed_hex_image_is_never_recorded(tmp_path: Path, line: str) -> None:
    (tmp_path / "zephyr.signed.hex").write_text(line + "\n")
    with psoc6_partitions(), pytest.raises(EsphomeError, match="no Intel HEX record"):
        mark_signed_images_validated(tmp_path)
