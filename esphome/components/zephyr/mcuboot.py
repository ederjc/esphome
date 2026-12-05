"""MCUboot swap-method configuration, shared by every ``ota:`` platform that can run on Zephyr.

The MCUboot swap mode is a sysbuild-level choice, not scoped to whichever ota:
platform happens to set it -- platform: esphome and platform: zephyr_mcumgr both end
up pushing the very same MCUBOOT_MODE_SWAP_* sysbuild Kconfig symbol, so the
per-variant validation and the code that applies it live here once instead of
being duplicated per platform. The swap_method: schema itself lives in
esphome.components.ota instead (see CONF_SWAP_METHOD/SWAP_METHOD_SCHEMA there):
it has no zephyr dependency, and platform: esphome needs it at module-load
time on every platform, not just Zephyr.
"""

from collections.abc import Callable
import hashlib
import json
import logging
from pathlib import Path
import shlex
from typing import Any

from esphome.components.ota import CONF_SWAP_METHOD, reject_swap_method_off_zephyr
import esphome.config_validation as cv
from esphome.const import CONF_OTA
from esphome.core import CORE, EsphomeError
from esphome.types import ConfigType

_LOGGER = logging.getLogger(__name__)

# MCUboot and the signed app in one HEX beside the app, for a debug probe
FACTORY_HEX = "zephyr.factory.hex"

_SYSBUILD_MODE = {
    "scratch": "MCUBOOT_MODE_SWAP_SCRATCH",
    "move": "MCUBOOT_MODE_SWAP_USING_MOVE",
    "offset": "MCUBOOT_MODE_SWAP_USING_OFFSET",
}
# The Kconfig symbol each swap method sets in MCUboot's own .config
_MCUBOOT_KCONFIG_METHOD = {
    "CONFIG_BOOT_SWAP_USING_SCRATCH": "scratch",
    "CONFIG_BOOT_SWAP_USING_MOVE": "move",
    "CONFIG_BOOT_SWAP_USING_OFFSET": "offset",
}

# MCUboot's image trailer (bootutil_area.h/.c, bootutil_public.h, mcuboot_config.h)
_BOOT_MAGIC_SZ = 16
_BOOT_DEFAULT_MAX_ALIGN = 8
_BOOT_DEFAULT_MAX_IMG_SECTORS = 128
_BOOT_STATUS_STATE_COUNT = {"scratch": 3, "move": 3, "offset": 2}
# imgtool's check_trailer() (scripts/imgtool/image.py) always reserves three status
# writes per sector, whatever the swap method
_IMGTOOL_STATUS_STATE_COUNT = 3
_IMGTOOL_ALIGNMENTS = frozenset({1, 2, 4, 8, 16, 32, 64, 128, 256, 512})


def validate_swap_method(config: ConfigType) -> ConfigType:
    """Reject a swap_method the current variant's port doesn't support."""
    if not CORE.using_toolchain_zephyr:
        return reject_swap_method_off_zephyr(config)
    from . import zephyr_variant

    variant = zephyr_variant()
    if variant is None:
        return config
    allowed = variant.swap_methods
    method = config[CONF_SWAP_METHOD]
    if method not in allowed:
        raise cv.Invalid(
            f"'{CONF_SWAP_METHOD}: {method}' is not supported on this variant; "
            f"choose one of {sorted(allowed)}"
        )
    return config


def apply_swap_method(config: ConfigType) -> None:
    """Push the configured MCUboot swap method to sysbuild.conf."""
    if not CORE.using_toolchain_zephyr:
        return
    from . import zephyr_add_sysbuild_conf

    method = config[CONF_SWAP_METHOD]
    # A sysbuild-level choice, not per-image prj.conf: the default MCUBOOT_MODE
    # is OVERWRITE_ONLY for the whole family, which silently defeats
    # boot_request_upgrade(BOOT_UPGRADE_TEST) (no image survives to revert to).
    zephyr_add_sysbuild_conf(_SYSBUILD_MODE[method], True)


def zephyr_skip_bootloader_supported() -> bool:
    """True when MCUboot is in the build: only with ota:, and OTA never sends it."""
    return CORE.using_toolchain_zephyr and bool((CORE.config or {}).get(CONF_OTA))


def apply_single_slot() -> None:
    """Push framework: single_slot: true to sysbuild.conf.

    Called directly from zephyr_to_code(), independent of whether any ota:
    platform is configured -- unlike apply_swap_method(), single_slot: has no
    ota: dependency at all (see ota/__init__.py's _ota_final_validate, which
    rejects any ota: platform when single_slot: true is set).
    """
    from . import zephyr_add_sysbuild_conf

    zephyr_add_sysbuild_conf("BOOTLOADER_MCUBOOT", True)
    zephyr_add_sysbuild_conf("MCUBOOT_MODE_SINGLE_APP", True)


def _align_up(value: int, align: int) -> int:
    return -(-value // align) * align


def _mcuboot_trailer_info_size(method: str, max_align: int) -> int:
    return (
        4 * max_align  # swap_type, copy_done, image_ok, swap_size
        + (max_align if method == "offset" else 0)  # TLV size for both slots
        + _align_up(_BOOT_MAGIC_SZ, max_align)
    )


def _mcuboot_swap_limit(
    method: str,
    slot0: int,
    slot1: int,
    sector: int,
    write_size: int,
    max_sectors: int,
    max_align: int,
    scratch: int | None = None,
) -> int:
    """The largest image MCUboot can swap in.

    Mirrors app_max_size() in MCUboot's swap_move.c, swap_offset.c and swap_scratch.c
    for slots on one flash with a single sector size.
    """
    trailer_info = _mcuboot_trailer_info_size(method, max_align)
    status_entry = _BOOT_STATUS_STATE_COUNT[method] * write_size
    trailer = max_sectors * status_entry + trailer_info
    sectors0 = slot0 // sector
    sectors1 = slot1 // sector
    if method in ("move", "offset"):
        trailer = _align_up(trailer, sector)
        # The padding sector the swap needs is in the primary slot for move, the secondary for offset
        primary = sectors0 * sector - trailer - (sector if method == "move" else 0)
        secondary = sectors1 * sector - trailer - (sector if method == "offset" else 0)
        return min(primary, secondary)
    if scratch is None or scratch < sector:
        return 0  # "Cannot upgrade: not all sectors fit inside scratch"
    # app_max_size_adjust_to_trailer(): the scratch trailer must fit in the first
    # sector holding the slot trailer when that sector goes through scratch
    trailer_off = min(sectors0, sectors1) * sector - trailer
    trailer_sectors = max(1, -(-trailer // sector))
    first_trailer_sector_end = (max(sectors0, sectors1) - trailer_sectors + 1) * sector
    trailer_in_first_sector = first_trailer_sector_end - trailer_off
    padding = max(0, status_entry + trailer_info - trailer_in_first_sector)
    return trailer_off - padding


# imgtool sign's options (scripts/imgtool/main.py): long name to the number of
# values it takes, and the short aliases
_IMGTOOL_SIGN_OPTIONS = {
    **dict.fromkeys(
        (
            "--non-bootable",
            "--save-enctlv",
            "--clear",
            "--overwrite-only",
            "--confirm",
            "--test",
            "--pad",
            "--pad-header",
            "--pad-sig",
            "--pure",
        ),
        0,
    ),
    **dict.fromkeys(
        (
            "--erased-val",
            "--hex-addr",
            "--load-addr",
            "--rom-fixed",
            "--encrypt",
            "--encrypt-keylen",
            "--compression",
            "--endian",
            "--boot-record",
            "--max-sectors",
            "--slot-size",
            "--header-size",
            "--dependencies",
            "--security-counter",
            "--version",
            "--align",
            "--max-align",
            "--public-key-format",
            "--key",
            "--fix-sig",
            "--fix-sig-pubkey",
            "--sig-out",
            "--sha",
            "--hmac-sha",
            "--vector-to-sign",
            "--vid",
            "--cid",
        ),
        1,
    ),
    "--custom-tlv": 2,
    "--custom-tlv-file": 2,
}
_IMGTOOL_SHORT_OPTIONS = {
    "R": "--erased-val",
    "x": "--hex-addr",
    "L": "--load-addr",
    "F": "--rom-fixed",
    "E": "--encrypt",
    "c": "--clear",
    "e": "--endian",
    "M": "--max-sectors",
    "S": "--slot-size",
    "H": "--header-size",
    "d": "--dependencies",
    "s": "--security-counter",
    "v": "--version",
    "k": "--key",
}
# Options that choose the signing key or replace the signature
IMGTOOL_KEY_OPTIONS = ("--key", "--fix-sig", "--fix-sig-pubkey")


def imgtool_options(extra_args: str) -> dict[str, list[str]]:
    """The imgtool sign options in an MCUBOOT_EXTRA_IMGTOOL_ARGS value.

    Parsed as imgtool's click parser does: --name=value or --name value, -Nvalue
    or -N value, flags clustered with a short option (-cM58), and the last of a
    repeated option winning. Returns long names to their values, [] for flags.
    Raises ValueError for anything imgtool would reject or misread here: unknown
    options, missing values and positional arguments.
    """
    args = shlex.split(extra_args)
    options: dict[str, list[str]] = {}

    def take(name: str, inline: str | None) -> None:
        count = _IMGTOOL_SIGN_OPTIONS[name]
        values = [] if inline is None else [inline]
        if count == 0 and values:
            raise ValueError(f"{name} does not take a value")
        while len(values) < count:
            if not args:
                raise ValueError(f"{name} needs {count} value(s)")
            values.append(args.pop(0))
        options[name] = values

    while args:
        arg = args.pop(0)
        if arg.startswith("--") and arg != "--":
            name, sep, inline = arg.partition("=")
            if name not in _IMGTOOL_SIGN_OPTIONS:
                raise ValueError(f"imgtool sign has no option {name}")
            take(name, inline if sep else None)
        elif arg.startswith("-") and len(arg) > 1 and arg != "--":
            for index, char in enumerate(arg[1:], 2):
                name = _IMGTOOL_SHORT_OPTIONS.get(char)
                if name is None:
                    raise ValueError(f"imgtool sign has no option -{char}")
                if _IMGTOOL_SIGN_OPTIONS[name]:
                    take(name, arg[index:] or None)
                    break
                take(name, None)
        else:
            raise ValueError(f"unexpected argument {arg!r}")
    return options


def imgtool_key_options(options: dict[str, list[str]]) -> list[str]:
    """The options in options that would sign with another key than MCUboot's."""
    return [name for name in IMGTOOL_KEY_OPTIONS if name in options]


def _imgtool_args(uploader: dict[str, str]) -> dict[str, list[str]]:
    """Options from the application's CONFIG_MCUBOOT_EXTRA_IMGTOOL_ARGS."""
    value = uploader.get("CONFIG_MCUBOOT_EXTRA_IMGTOOL_ARGS", "")
    if len(value) >= 2 and value[0] == value[-1] == '"':
        value = value[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    return imgtool_options(value)


def _imgtool_signing_limit(
    uploader: dict[str, str], slot_size: int, write_size: int
) -> int | None:
    """The largest signed image imgtool accepts for the slot Zephyr signs against.

    Zephyr signs swap images with --slot-size set to slot 1 and --align set to the
    flash write size. imgtool then fails any image whose size plus its trailer
    estimate exceeds the slot. That estimate always counts three status writes per
    sector, so for offset swap it is larger than MCUboot's own trailer and imgtool,
    not MCUboot, sets the limit. Encryption keys are not counted.
    """
    try:
        parsed = _imgtool_args(uploader)
        options = {name: values[0] for name, values in parsed.items() if values}
        align = int(options.get("--align", write_size))
        max_sectors = int(options.get("--max-sectors", _BOOT_DEFAULT_MAX_IMG_SECTORS))
        max_align = int(options.get("--max-align", max(_BOOT_DEFAULT_MAX_ALIGN, align)))
        # Zephyr passes --slot-size before the extra arguments, so theirs wins
        slot_size = int(options.get("--slot-size", str(slot_size)), 0)
    except ValueError as err:
        raise EsphomeError(
            "Cannot verify the MCUboot signing limit: "
            f"CONFIG_MCUBOOT_EXTRA_IMGTOOL_ARGS is invalid ({err})."
        ) from err
    if align not in _IMGTOOL_ALIGNMENTS:
        return None  # imgtool rejects the alignment itself
    magic = _align_up(_BOOT_MAGIC_SZ, max_align)
    if "--overwrite-only" in parsed:
        return slot_size - (2 * max_align + magic)
    status = max_sectors * _IMGTOOL_STATUS_STATE_COUNT * align
    return slot_size - (status + 4 * max_align + magic)


def _read_kconfig(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("CONFIG_") and "=" in line:
            key, value = line.split("=", 1)
            values[key] = value
    return values


def _load_edt(mcuboot_dir: Path, invalid: Callable[..., None]) -> Any:
    """The image's own devicetree (edtlib EDT) from its build, or None after
    reporting why through invalid."""
    import pickle

    from .dts_lookup import _DtsReadError, _load_edtlib

    cache = mcuboot_dir / "CMakeCache.txt"
    edt_pickle = mcuboot_dir / "zephyr" / "edt.pickle"
    if not (cache.is_file() and edt_pickle.is_file()):
        invalid("%s or %s is missing", cache, edt_pickle)
        return None
    zephyr_base = next(
        (
            Path(line.split("=", 1)[1])
            for line in cache.read_text(encoding="utf-8").splitlines()
            if line.startswith("ZEPHYR_BASE:")
        ),
        None,
    )
    if zephyr_base is None:
        invalid("no ZEPHYR_BASE in %s", cache)
        return None
    # edt.pickle holds edtlib objects, so the build's own edtlib must be importable
    try:
        _load_edtlib(zephyr_base)
    except _DtsReadError as err:
        invalid("%s", err)
        return None
    try:
        with edt_pickle.open("rb") as f:
            # Written by this build's own west build
            edt = pickle.load(f)
    except Exception as err:  # noqa: BLE001  # pylint: disable=broad-exception-caught
        invalid("%s: %s", edt_pickle, err)
        return None
    return edt


def _read_slot_layout(
    mcuboot_dir: Path, *, strict: bool = False
) -> dict[str, int | None] | None:
    """Slot, scratch, sector and write sizes from the image's own devicetree."""

    def invalid(message: str, *args: object) -> None:
        detail = message % args
        if strict:
            raise EsphomeError(f"Cannot verify MCUboot logical geometry: {detail}")
        _LOGGER.warning("Skipping the MCUboot slot size check: %s", detail)

    if (edt := _load_edt(mcuboot_dir, invalid)) is None:
        return None
    slot0 = edt.label2node.get("slot0_partition")
    slot1 = edt.label2node.get("slot1_partition")
    if slot0 is None or slot1 is None:
        invalid("no slot0/slot1 partition")
        return None
    flash = _nvm_node(slot0) or slot0.parent.parent
    erase = flash.props.get("erase-block-size")
    write = flash.props.get("write-block-size")
    if erase is None or write is None:
        invalid("%s has no erase-block-size or write-block-size", flash.path)
        return None
    scratch = edt.label2node.get("scratch_partition")
    layout = {
        "slot0": slot0.regs[0].size,
        "slot1": slot1.regs[0].size,
        "sector": erase.val,
        "write_size": write.val,
        "scratch": scratch.regs[0].size if scratch is not None else None,
    }
    if strict:
        _check_flash_map(edt, flash, slot0, slot1, layout, invalid)
    return layout


def _nvm_node(node: Any) -> Any:
    """The nearest soc-nv-flash ancestor of node, gen_defines.py's _NVM_DEVICE."""
    node = node.parent
    while node is not None and "soc-nv-flash" not in node.compats:
        node = node.parent
    return node


def _flash_map_entry(node: Any) -> tuple[Any, int | None]:
    """The flash device node (fa_dev) and offset (fa_off) Zephyr's flash map gives a
    partition node, or (None, None) if it has no flash-map entry.

    As flash_map_default.c and its devicetree macros: a zephyr,mapped-partition
    belongs to the parent of its nearest soc-nv-flash ancestor (the flash
    controller), at its address minus that flash's. A child of fixed-partitions is
    at its own offset; it belongs to the parent of its grandparent when that is a
    soc-nv-flash node, otherwise to its grandparent. A child of fixed-subpartitions
    adds the subpartitions' offset and goes one level further up. Both need an
    okay parent node, and every entry an okay device.
    """
    if not node.regs:
        return None, None
    reg = node.regs[0]
    parent = node.parent
    if "zephyr,mapped-partition" in node.compats:
        nvm = _nvm_node(node)
        if node.status != "okay" or nvm is None or not nvm.regs:
            return None, None
        device, offset = nvm.parent, reg.addr - nvm.regs[0].addr
    elif parent is not None and parent.status == "okay" and parent.parent is not None:
        if "fixed-partitions" in parent.compats:
            device, offset = parent.parent, reg.addr
        elif "fixed-subpartitions" in parent.compats and parent.regs:
            device = parent.parent.parent
            offset = parent.regs[0].addr + reg.addr
        else:
            return None, None
        if device is not None and "soc-nv-flash" in device.compats:
            device = device.parent
    else:
        return None, None
    if device is None or device.status != "okay":
        return None, None
    return device, offset


def _check_flash_map(
    edt: Any,
    flash: Any,
    slot0: Any,
    slot1: Any,
    layout: dict[str, int | None],
    invalid: Callable[..., None],
) -> None:
    """Slot offsets into layout, and fail unless the flash-map partitions on the
    slots' flash device, wherever they sit in the devicetree, keep clear of the
    slots and MCUboot and of each other.

    A partition may only overlap another by lying wholly inside it as one of its
    devicetree descendants (an NVS area within storage_partition), and never in a
    slot, whose trailers hold the swap status, or in MCUboot.
    """
    device = _flash_map_entry(slot0)[0]
    if device is None or not flash.regs:
        invalid("%s is not a partition of a flash device", slot0.path)
        return
    if _flash_map_entry(slot1)[0] is not device:
        invalid("both logical swap slots must be on the same flash device")
    flash_reg = flash.regs[0]
    layout["flash_base"] = flash_reg.addr
    regions: dict[str, tuple[int, int]] = {}
    for node in edt.nodes:
        node_device, offset = _flash_map_entry(node)
        if node_device is device and offset is not None:
            regions[node.path] = (offset, offset + node.regs[0].size)
    settings = getattr(edt, "chosen_nodes", {}).get("zephyr,settings-partition")
    if settings is not None and _flash_map_entry(settings)[0] is None:
        invalid("zephyr,settings-partition %s is not a flash partition", settings.path)
    for index, slot in enumerate((slot0, slot1)):
        offset, end = regions.get(slot.path, (-1, -1))
        if (
            layout["sector"] <= 0
            or layout["write_size"] <= 0
            or offset < 0
            or end > flash_reg.size
            or offset % layout["sector"]
            or offset % layout["write_size"]
        ):
            invalid("%s is outside flash or misaligned to physical rows", slot.path)
        layout[f"slot{index}_offset"] = offset
    # The bootloader and the settings storage must also match between images
    for label in ("boot_partition", "storage_partition"):
        node = edt.label2node.get(label)
        layout[label] = regions.get(node.path) if node is not None else None
    protected = {slot0.path, slot1.path}
    if (boot := edt.label2node.get("boot_partition")) is not None:
        protected.add(boot.path)
    # Outer regions first where they start together, so each one's later
    # neighbours are what it may contain
    ordered = sorted(
        ((*region, path) for path, region in regions.items()),
        key=lambda item: (item[0], -item[1], item[2]),
    )
    for index, (_, end, path) in enumerate(ordered):
        for other_start, other_end, other in ordered[index + 1 :]:
            if other_start >= end:
                break
            nested = other_end <= end and other.startswith(f"{path}/")
            if path in protected or other in protected or not nested:
                invalid("%s and %s overlap", path, other)


def _geometry_value(config: dict[str, str], symbol: str, default: int = 0) -> int:
    try:
        return int(config[symbol], 0) if symbol in config else default
    except ValueError as err:
        raise EsphomeError(
            f"Cannot verify MCUboot geometry: {symbol}={config[symbol]!r} is not an integer."
        ) from err


def _check_logical_swap_geometry(
    layout: dict[str, int | None],
    sector: int,
    max_sectors: int,
    max_align: int,
) -> None:
    physical_sector = layout["sector"]
    write_size = layout["write_size"]
    slot0 = layout["slot0"]
    slot1 = layout["slot1"]
    if (
        sector <= 0
        or sector & (sector - 1)
        or not physical_sector
        or not write_size
        or sector % physical_sector
        or sector % write_size
        or max_align < write_size
        or max_align & (max_align - 1)
        or not slot0
        or not slot1
        or slot0 % sector
        or slot1 % sector
        or slot1 - slot0 not in (0, sector)
    ):
        raise EsphomeError(
            "Invalid MCUboot logical geometry: logical sectors, physical flash rows, "
            "write alignment, and slot sizes must be compatible."
        )
    if max_sectors < slot1 // sector:
        raise EsphomeError(
            f"MCUboot logical geometry needs at least {slot1 // sector} sectors, "
            f"but CONFIG_BOOT_MAX_IMG_SECTORS is {max_sectors}."
        )


def _read_logical_swap_layout(
    mcuboot_dir: Path,
    config: dict[str, str],
    uploader: dict[str, str],
    method: str | None,
    sector: int,
) -> tuple[dict[str, int | None], int, int]:
    if (
        method != "offset"
        or uploader.get("CONFIG_MCUBOOT_BOOTLOADER_MODE_SWAP_USING_OFFSET") != "y"
        or uploader.get("CONFIG_MCUBOOT_IMG_MANAGER") != "y"
    ):
        raise EsphomeError(
            "MCUboot logical geometry requires offset swap in both MCUboot "
            "and the Zephyr image manager."
        )
    if (
        config.get("CONFIG_BOOT_MAX_IMG_SECTORS_AUTO") == "y"
        or "CONFIG_BOOT_MAX_IMG_SECTORS" not in config
        or config.get("CONFIG_BOOT_ENCRYPT_IMAGE") == "y"
    ):
        raise EsphomeError(
            "MCUboot logical geometry requires an explicit "
            "CONFIG_BOOT_MAX_IMG_SECTORS and unencrypted images."
        )
    max_sectors = _geometry_value(config, "CONFIG_BOOT_MAX_IMG_SECTORS")
    max_align = _geometry_value(config, "CONFIG_MCUBOOT_BOOT_MAX_ALIGN")
    if max_align < _BOOT_DEFAULT_MAX_ALIGN or max_align != _geometry_value(
        uploader, "CONFIG_MCUBOOT_BOOT_MAX_ALIGN"
    ):
        raise EsphomeError(
            "MCUboot logical geometry requires matching bootloader and "
            "uploader CONFIG_MCUBOOT_BOOT_MAX_ALIGN."
        )
    layout = _read_slot_layout(mcuboot_dir, strict=True)
    if layout is None:
        raise EsphomeError(
            "Cannot verify MCUboot logical geometry without slot layout."
        )
    uploader_layout = _read_slot_layout(mcuboot_dir.with_name("zephyr"), strict=True)
    if layout != uploader_layout:
        raise EsphomeError(
            "MCUboot logical geometry does not match the Zephyr uploader's flash layout."
        )
    _check_logical_swap_geometry(layout, sector, max_sectors, max_align)
    return (
        {
            "slot0": layout["slot0"],
            "slot1": layout["slot1"],
            "sector": sector,
            "write_size": layout["write_size"],
        },
        max_sectors,
        max_align,
    )


def check_mcuboot_swap_limit(build_dir: Path, image: Path) -> None:
    """Fail a build whose image MCUboot would refuse to swap in.

    Zephyr's signing only checks the image and a 128-sector trailer against slot 1.
    MCUboot then boots the old image and leaves the new one pending, which blocks
    every later OTA update. With MCUboot logical sectors
    (CONFIG_MCUBOOT_LOGICAL_SECTOR_SIZE), the slot layout, sector count and write
    alignment the bootloader and the application's image manager each build with
    must also agree, or the upload starts at a sector MCUboot doesn't expect.
    The reported limit is also never above what imgtool signs, so a build that
    fits it doesn't fail at signing.
    """
    mcuboot_dir = build_dir / "mcuboot"
    config_path = mcuboot_dir / "zephyr" / ".config"
    if not config_path.is_file():
        return  # no MCUboot in this build
    config = _read_kconfig(config_path)
    app_config_path = build_dir / "zephyr" / "zephyr" / ".config"
    uploader = _read_kconfig(app_config_path) if app_config_path.is_file() else {}
    method = next(
        (
            m
            for symbol, m in _MCUBOOT_KCONFIG_METHOD.items()
            if config.get(symbol) == "y"
        ),
        None,
    )
    try:
        logical_sector = _geometry_value(config, "CONFIG_MCUBOOT_LOGICAL_SECTOR_SIZE")
        if logical_sector and uploader.get("CONFIG_MCUBOOT_IMG_MANAGER") != "y":
            return  # nothing in the application stages an update
        uploader_sector = _geometry_value(uploader, "CONFIG_IMG_CUSTOM_SECTOR_SIZE")
        if logical_sector != uploader_sector:
            raise EsphomeError(
                f"MCUboot logical sector size ({logical_sector}) does not match the "
                f"Zephyr uploader's CONFIG_IMG_CUSTOM_SECTOR_SIZE ({uploader_sector})."
            )
        if logical_sector:
            if not image.is_file():
                raise EsphomeError(
                    f"Cannot verify MCUboot logical geometry: {image} is missing."
                )
            layout, max_sectors, max_align = _read_logical_swap_layout(
                mcuboot_dir, config, uploader, method, logical_sector
            )
        else:
            if method is None:
                return  # single slot or overwrite only: nothing is swapped
            if not image.is_file():
                _LOGGER.warning(
                    "Skipping the MCUboot slot size check: %s is missing", image
                )
                return
            layout = _read_slot_layout(mcuboot_dir)
            if layout is None:
                return
            if config.get("CONFIG_BOOT_MAX_IMG_SECTORS_AUTO") == "y":
                # MCUboot's CMakeLists.txt: the larger slot's sector count
                max_sectors = max(layout["slot0"], layout["slot1"]) // layout["sector"]
            else:
                max_sectors = _geometry_value(
                    config, "CONFIG_BOOT_MAX_IMG_SECTORS", _BOOT_DEFAULT_MAX_IMG_SECTORS
                )
            max_align = max(
                _geometry_value(config, "CONFIG_MCUBOOT_BOOT_MAX_ALIGN"),
                _BOOT_DEFAULT_MAX_ALIGN,
            )
        limit = _mcuboot_swap_limit(
            method, max_sectors=max_sectors, max_align=max_align, **layout
        )
        limit_reason = "MCUboot can only swap in"
        signing_limit = _imgtool_signing_limit(
            uploader, layout["slot1"], layout["write_size"]
        )
    except EsphomeError:
        invalidate_signed_images(image.parent)
        raise
    if signing_limit is not None and signing_limit < limit:
        limit = signing_limit
        limit_reason = "imgtool can only sign"
    size = image.stat().st_size
    if size > limit:
        # As nrf52, which never copies an oversized image: nothing to send by mistake
        invalidate_signed_images(image.parent)
        raise EsphomeError(
            f"The application image is {size} bytes, but {limit_reason} "
            f"{limit} bytes on this board. Remove at least {size - limit} bytes, for "
            "example by leaving out components or lowering the log level."
        )
    _LOGGER.info(
        "Application image: %d of %d bytes that can be signed and swapped in",
        size,
        limit,
    )


def invalidate_signed_images(app_dir: Path) -> None:
    """Delete the signed images, the factory HEX and their validation record of a
    build that failed its checks, so neither the dashboard nor an upload can deploy
    them."""
    (app_dir / VALIDATED_IMAGES).unlink(missing_ok=True)
    for image in (*app_dir.glob("zephyr.signed*"), app_dir / FACTORY_HEX):
        if image.suffix in (".bin", ".hex"):
            image.unlink(missing_ok=True)


def is_mcuboot_build(app_dir: Path) -> bool:
    """Whether the app in app_dir was built for MCUboot, from the build's .config.

    Without one, any signed image or a sysbuild MCUboot image beside the app counts.
    """
    config = app_dir / ".config"
    if config.is_file():
        return _read_kconfig(config).get("CONFIG_BOOTLOADER_MCUBOOT") == "y"
    return (
        any(app_dir.glob("zephyr.signed*"))
        or (app_dir.parent.parent / "mcuboot").is_dir()
    )


def write_factory_hex(build_dir: Path, python_bin: Path, env: dict[str, str]) -> None:
    """Merge MCUboot's HEX and the signed app's into FACTORY_HEX.

    Any address both images use is an error. A build that skipped the bootloader
    gets no factory HEX: its MCUboot HEX may be stale.
    """
    from esphome.framework_helpers import run_command_ok  # noqa: PLC0415

    app_dir = build_dir / "zephyr" / "zephyr"
    factory = app_dir / FACTORY_HEX
    factory.unlink(missing_ok=True)
    if CORE.skip_bootloader:
        _LOGGER.info("Bootloader skipped; not writing %s", FACTORY_HEX)
        return
    images = [
        build_dir / "mcuboot" / "zephyr" / "zephyr.hex",
        app_dir / "zephyr.signed.hex",
    ]
    for image in images:
        if not image.is_file():
            raise EsphomeError(f"{image} not found; cannot write {FACTORY_HEX}")
    mergehex = Path(env["ZEPHYR_BASE"]) / "scripts" / "build" / "mergehex.py"
    if not run_command_ok(
        [
            str(python_bin),
            str(mergehex),
            "--overlap",
            "error",
            "-o",
            str(factory),
            *map(str, images),
        ],
        env=env,
    ):
        factory.unlink(missing_ok=True)
        raise EsphomeError(f"Failed to merge MCUboot and the signed app into {factory}")
    _LOGGER.info("Factory HEX: %s", factory)


# What Zephyr signs for the app; the factory HEX is merged from them
SIGNED_IMAGES = ("zephyr.signed.bin", "zephyr.signed.hex")


def _cmake_cache_value(cache: Path, name: str) -> str | None:
    if cache.is_file():
        for line in cache.read_text(encoding="utf-8").splitlines():
            entry, sep, value = line.partition("=")
            if sep and entry.split(":", 1)[0] == name:
                return value
    return None


def verify_signed_images(
    build_dir: Path, key: Path, python_bin: Path, env: dict[str, str]
) -> None:
    """Fail unless the app's signing used only MCUboot's key, and imgtool verify
    finds a valid signature by key, the key MCUboot was built with, in every signed
    image.

    Zephyr adds CONFIG_MCUBOOT_EXTRA_IMGTOOL_ARGS after its own --key, so a key
    option there would otherwise sign with another key.
    """
    from esphome.framework_helpers import run_command_ok  # noqa: PLC0415

    app_dir = build_dir / "zephyr" / "zephyr"
    config = app_dir / ".config"
    try:
        options = _imgtool_args(_read_kconfig(config))
    except (OSError, ValueError) as err:
        raise EsphomeError(
            f"Cannot verify the MCUboot signing: CONFIG_MCUBOOT_EXTRA_IMGTOOL_ARGS "
            f"in {config} is invalid ({err})"
        ) from err
    if used := imgtool_key_options(options):
        raise EsphomeError(
            f"CONFIG_MCUBOOT_EXTRA_IMGTOOL_ARGS sets {', '.join(used)}; the app "
            "must be signed with the MCUboot key only"
        )
    imgtool = _cmake_cache_value(build_dir / "zephyr" / "CMakeCache.txt", "IMGTOOL")
    if imgtool is None:
        raise EsphomeError(
            f"Cannot verify the MCUboot signing: no IMGTOOL in {build_dir}"
        )
    if not key.is_absolute() or not key.is_file():
        raise EsphomeError(f"Cannot verify the MCUboot signing: no key file {key}")
    for name in SIGNED_IMAGES:
        image = app_dir / name
        if not image.is_file():
            raise EsphomeError(f"{image} not found")
        if not run_command_ok(
            [str(python_bin), imgtool, "verify", "-k", str(key), str(image)],
            env=env,
        ):
            raise EsphomeError(
                f"{image} has no valid signature by the MCUboot key {key}"
            )
    _LOGGER.info("Verified the signed images against the MCUboot key %s", key)


# The images of an MCUboot build that passed every build check, with their SHA-256
VALIDATED_IMAGES = "esphome-validated.json"


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _is_signed_artifact(name: str) -> bool:
    return name == FACTORY_HEX or (
        name.startswith("zephyr.signed") and name.endswith((".bin", ".hex"))
    )


def _hex_data_ranges(image: Path) -> list[tuple[int, int]]:
    """The address ranges of the data records in an Intel HEX file."""
    ranges: list[tuple[int, int]] = []
    base = 0
    for number, line in enumerate(image.read_text(encoding="ascii").splitlines(), 1):
        if not (line := line.strip()):
            continue
        try:
            if not line.startswith(":"):
                raise ValueError("no start code")
            record = bytes.fromhex(line[1:])
            if len(record) < 5 or len(record) != record[0] + 5 or sum(record) & 0xFF:
                raise ValueError("bad length or checksum")
        except ValueError as err:
            raise EsphomeError(
                f"{image}:{number} is no Intel HEX record ({err})"
            ) from err
        kind, data = record[3], record[4:-1]
        if kind == 0x00 and data:
            start = base + int.from_bytes(record[1:3], "big")
            ranges.append((start, start + len(data)))
        elif kind == 0x02:
            base = int.from_bytes(data, "big") << 4
        elif kind == 0x04:
            base = int.from_bytes(data, "big") << 16
        elif kind == 0x01:
            break
    return ranges


def _hex_partitions(
    domain_dir: Path,
) -> tuple[tuple[int, int], tuple[int, int] | None]:
    """The CPU address ranges of slot 0 and of MCUboot's partition (None without
    one) from the image's own devicetree, as an Intel HEX addresses them."""

    def invalid(message: str, *args: object) -> None:
        raise EsphomeError(f"Cannot check where the HEX images write: {message % args}")

    edt = _load_edt(domain_dir, invalid)

    def region(node: Any) -> tuple[int, int]:
        offset = _flash_map_entry(node)[1]
        nvm = _nvm_node(node)
        if offset is None or nvm is None or not nvm.regs:
            invalid("%s is not a partition of memory-mapped flash", node.path)
        start = nvm.regs[0].addr + offset
        return start, start + node.regs[0].size

    if (slot0 := edt.label2node.get("slot0_partition")) is None:
        invalid("no slot0_partition")
    boot = edt.label2node.get("boot_partition")
    return region(slot0), region(boot) if boot is not None else None


def _check_hex_placement(app_dir: Path, names: list[str]) -> None:
    """Fail unless each HEX only writes where it belongs: a signed app into slot 0,
    the factory HEX into MCUboot's partition and slot 0.

    A confirmed image (MCUBOOT_GENERATE_CONFIRMED_IMAGE) padded to a larger
    slot 1 would otherwise put its trailer into slot 1 when flashed.
    """
    slot0, boot = _hex_partitions(app_dir.parent)
    for name in names:
        if name == FACTORY_HEX:
            if boot is None:
                raise EsphomeError(f"Cannot check {name}: no boot_partition")
            allowed, where = _union([boot, slot0]), "MCUboot or slot 0"
        else:
            allowed, where = [slot0], "slot 0"
        for start, end in _hex_data_ranges(app_dir / name):
            if not any(low <= start and end <= high for low, high in allowed):
                spans = ", ".join(f"0x{low:08X}-0x{high:08X}" for low, high in allowed)
                raise EsphomeError(
                    f"{app_dir / name} writes 0x{start:08X}-0x{end:08X}, outside "
                    f"{where} ({spans})"
                )


def _union(ranges: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """Ranges merged where they touch or overlap, but never across a gap, so a
    partition between them stays outside."""
    merged: list[tuple[int, int]] = []
    for start, end in sorted(ranges):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def mark_signed_images_validated(app_dir: Path) -> None:
    """Record every signed image the build wrote (BIN, HEX, confirmed or not) and
    any factory HEX as having passed the checks, once each HEX is checked to
    write only where it belongs."""
    names = sorted(
        path.name for path in app_dir.iterdir() if _is_signed_artifact(path.name)
    )
    if hex_names := [name for name in names if name.endswith(".hex")]:
        _check_hex_placement(app_dir, hex_names)
    (app_dir / VALIDATED_IMAGES).write_text(
        json.dumps({name: _sha256(app_dir / name) for name in names}, indent=2),
        encoding="utf-8",
    )


def validated_images(app_dir: Path) -> set[str]:
    """The images in app_dir that are unchanged since they passed the checks."""
    try:
        recorded = json.loads((app_dir / VALIDATED_IMAGES).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    if not isinstance(recorded, dict):
        return set()
    return {
        name
        for name, digest in recorded.items()
        if isinstance(name, str)
        and _is_signed_artifact(name)
        and (app_dir / name).is_file()
        and _sha256(app_dir / name) == digest
    }


def _runner_images(app_dir: Path) -> list[str]:
    """The HEX and BIN files the app's runners.yaml gives west flash runners.

    Zephyr's mcuboot.cmake points them at the signed images it writes, for
    example zephyr.signed.confirmed.hex; a BIN-only build lists no HEX.
    """
    import yaml  # noqa: PLC0415

    try:
        runners = yaml.safe_load((app_dir / "runners.yaml").read_text(encoding="utf-8"))
        config = runners["config"]
        return [
            Path(str(config[key])).name
            for key in ("hex_file", "bin_file")
            if config.get(key)
        ]
    except (OSError, yaml.YAMLError, KeyError, TypeError, AttributeError):
        return []


def check_signed_images_validated(build_dir: Path) -> None:
    """Fail before any flash of an MCUboot build unless every image its runners.yaml
    gives west flash passed the build checks.

    A runner falls back to the unsigned zephyr.hex or zephyr.elf, which MCUboot
    refuses to boot, once the signed images are gone.
    """
    app_dir = build_dir / "zephyr" / "zephyr"
    if not is_mcuboot_build(app_dir):
        return
    images = _runner_images(app_dir)
    if not images or not set(images) <= validated_images(app_dir):
        raise EsphomeError(
            f"{app_dir} has no signed images that passed the build checks for "
            "west flash, and MCUboot does not boot the unsigned app; recompile "
            "before flashing"
        )


def check_ota_image_validated(image: Path) -> None:
    """Fail before an OTA upload of an MCUboot build's own signed image unless it
    passed the build checks, as an interrupted build can leave one behind."""
    if is_mcuboot_build(image.parent) and image.name not in validated_images(
        image.parent
    ):
        raise EsphomeError(
            f"{image} did not pass the build checks; recompile before uploading"
        )
