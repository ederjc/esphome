from bisect import bisect_left, bisect_right
import math
from pathlib import Path
import re

from esphome import pins
import esphome.codegen as cg
from esphome.components import spi
import esphome.config_validation as cv
from esphome.const import (
    CONF_ID,
    CONF_IRQ_PIN,
    CONF_RAW_DATA_ID,
    CONF_RESET_PIN,
    CONF_TIMEOUT,
)
from esphome.types import ConfigType

CODEOWNERS = ["@ederjc"]
DEPENDENCIES = ["spi"]
DOMAIN = "infineon_bgt60tr13c"
MULTI_CONF = True

CONF_INFINEON_BGT60TR13C_ID = "infineon_bgt60tr13c_id"
CONF_REGISTERS = "registers"
CONF_REGISTERS_FILE = "registers_file"
CONF_NUM_SAMPLES_PER_CHIRP = "num_samples_per_chirp"
CONF_NUM_CHIRPS_PER_FRAME = "num_chirps_per_frame"
CONF_NUM_RX_ANTENNAS = "num_rx_antennas"
CONF_FIFO_THRESHOLD = "fifo_threshold"
CONF_ACQUISITION_MODE = "acquisition_mode"
CONF_USE_INTERRUPT = "use_interrupt"
CONF_FRAME_LOG_INTERVAL = "frame_log_interval"
CONF_SAMPLE_RATE_HZ = "sample_rate_hz"
CONF_CHIRP_SLOPE_HZ_S = "chirp_slope_hz_s"
CONF_MIN_RANGE_M = "min_range_m"
CONF_MAX_RANGE_M = "max_range_m"
CONF_MOTION_THRESHOLD = "motion_threshold"
CONF_PRESENCE_TIMEOUT = "presence_timeout"

FIFO_ADDRESS = 0x60
FIFO_SAMPLES = 8192 * 2
REGISTER_WRITE_FLAG = 1 << 24
FLOAT32_MIN_NORMAL = float.fromhex("0x1p-126")
FLOAT32_MAX = float.fromhex("0x1.fffffep127")
# The scheduler reserves 0xFFFFFFFF ms as "never"; bound the latch well below it.
MAX_PRESENCE_TIMEOUT = cv.TimePeriod(hours=24)
# BGT60TR13C datasheet V2.4.9 fields used to prove that every chirp in a frame is the
# same sampled up-chirp. A MAIN software reset restores every register's default.
REG_MAIN = 0x00
MAIN_SW_RESET = 1 << 1
MAIN_CW_MODE = 1 << 16
REG_CSC = (0x16, 0x1D, 0x24, 0x2B)
CSC_CS_EN = 1 << 4
REG_CCR0 = 0x2C
CCR0_REPT_SHIFT = 10
REG_CCR2 = 0x2E
CCR2_FRAME_LEN_SHIFT = 12
REG_PLL = (0x30, 0x38, 0x40, 0x48)
PLL_RSU = 1
PLL_APU_APD = 3
PLL_SCR = 7
FIELD_4 = 0xF
FIELD_12 = 0xFFF
RSU_DOWN = 1 << 23
SCR_SH_EN = 1 << 4
RANGE_PROCESSING_KEYS = (
    CONF_SAMPLE_RATE_HZ,
    CONF_CHIRP_SLOPE_HZ_S,
    CONF_MIN_RANGE_M,
    CONF_MAX_RANGE_M,
    CONF_MOTION_THRESHOLD,
)
GEOMETRY_KEYS = (
    CONF_NUM_SAMPLES_PER_CHIRP,
    CONF_NUM_CHIRPS_PER_FRAME,
    CONF_NUM_RX_ANTENNAS,
    CONF_FIFO_THRESHOLD,
    CONF_ACQUISITION_MODE,
    CONF_USE_INTERRUPT,
    CONF_TIMEOUT,
    CONF_FRAME_LOG_INTERVAL,
    *RANGE_PROCESSING_KEYS,
    CONF_PRESENCE_TIMEOUT,
)

bgt60tr13c_ns = cg.esphome_ns.namespace(DOMAIN)
BGT60TR13C = bgt60tr13c_ns.class_("BGT60TR13C", cg.PollingComponent, spi.SPIDevice)
RangeProcessorStorage = bgt60tr13c_ns.class_("RangeProcessorStorage")
AcquisitionMode = bgt60tr13c_ns.enum("AcquisitionMode", is_class=True)
ACQUISITION_MODES = {
    "triggered": AcquisitionMode.TRIGGERED,
    "continuous": AcquisitionMode.CONTINUOUS,
}

_HEX_WORD = re.compile(r"^(?:0[xX])?([0-9a-fA-F]+)[uUlL]*$")


def parse_register_text(text: str) -> list[int]:
    """Parse register words from a configurator-style C array or a plain hex list.

    Comments and preprocessor lines are ignored. When braces are present only the first
    brace-enclosed initializer is used, so geometry ``#define`` lines in a generated
    header are not mistaken for register words.
    """
    text = re.sub(r"/\*.*?\*/", " ", text, flags=re.DOTALL)
    text = re.sub(r"//[^\n]*", " ", text)
    text = "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("#")
    )
    if "{" in text:
        start = text.index("{") + 1
        end = text.find("}", start)
        if end < 0:
            raise cv.Invalid("Register array has no closing '}'")
        text = text[start:end]
    words = []
    for token in re.split(r"[\s,;]+", text):
        if not token:
            continue
        match = _HEX_WORD.match(token)
        if match is None:
            raise cv.Invalid(f"Register entry '{token}' is not a hexadecimal word")
        words.append(int(match.group(1), 16))
    return words


def validate_register_word(value: int) -> int:
    value = cv.hex_int_range(min=0, max=0xFFFFFFFF)(value)
    if not value & REGISTER_WRITE_FLAG:
        raise cv.Invalid(
            f"Register word 0x{value:08X} lacks the SPI write flag (bit 24); "
            "use configurator output words, not bare register values"
        )
    if (value >> 25) >= FIFO_ADDRESS:
        raise cv.Invalid(
            f"Register word 0x{value:08X} addresses 0x{value >> 25:02X}; "
            f"only addresses below 0x{FIFO_ADDRESS:02X} are configurable"
        )
    return value


def validate_registers_file(value: object) -> list[int]:
    path: Path = cv.file_(value)
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as err:
        raise cv.Invalid(f"Cannot read register file '{path}': {err}") from err
    return parse_register_text(text)


def validate_register_list(value: list[int]) -> list[int]:
    if not value:
        raise cv.Invalid("The register list must not be empty")
    return [validate_register_word(word) for word in value]


validate_presence_timeout = cv.All(
    cv.positive_time_period_milliseconds, cv.Range(max=MAX_PRESENCE_TIMEOUT)
)


def _range_bins(config: ConfigType) -> tuple[float, int, int]:
    samples = config[CONF_NUM_SAMPLES_PER_CHIRP]
    spacing = (
        299792458.0
        / (2.0 * samples)
        * (config[CONF_SAMPLE_RATE_HZ] / config[CONF_CHIRP_SLOPE_HZ_S])
    )
    nyquist_bin = samples // 2
    nyquist_range = nyquist_bin * spacing
    if spacing >= FLOAT32_MIN_NORMAL and nyquist_range <= FLOAT32_MAX:
        minimum = config[CONF_MIN_RANGE_M]
        maximum = config[CONF_MAX_RANGE_M]
        if minimum < maximum <= nyquist_range:
            bins = range(1, nyquist_bin)

            def distance(index: int) -> float:
                return index * spacing

            start = bisect_left(bins, minimum, key=distance)
            end = bisect_right(bins, maximum, key=distance)
            if start < end:
                return spacing, bins[start], bins[end - 1]
    raise cv.Invalid(
        "Range limits must include at least one non-DC FFT bin below the profile's Nyquist range"
    )


def _register_state(words: list[int]) -> dict[int, int]:
    state: dict[int, int] = {}
    for word in words:
        address = word >> 25
        data = word & 0xFFFFFF
        if address == REG_MAIN and data & MAIN_SW_RESET:
            state.clear()
        state[address] = data
    return state


def _validate_identical_up_chirps(config: ConfigType, key: str) -> None:
    """Reject register lists whose successive chirps are not the same sampled up-chirp.

    The range processor subtracts complex range bins of successive chirps; a different
    shape, channel set or sampled down-chirp changes a stationary target's phase and
    would be reported as motion.
    """
    state = _register_state(config[CONF_REGISTERS])

    def fail(message: str) -> None:
        raise cv.Invalid(
            "Range processing requires repeated identical sampled up-chirps: "
            + message,
            path=[key],
        )

    if state.get(REG_MAIN, 0) & MAIN_CW_MODE:
        fail("MAIN CW_MODE runs a continuous wave without chirps")
    shapes = [
        index
        for index, base in enumerate(REG_PLL, 1)
        if state.get(base + PLL_SCR, 0) & SCR_SH_EN
    ]
    if shapes != [1]:
        fail(f"enable only chirp shape 1 (PLLx_7 SH_EN), not shapes {shapes}")
    channel_sets = [
        index
        for index, address in enumerate(REG_CSC, 1)
        if state.get(address, 0) & CSC_CS_EN
    ]
    if channel_sets != [1]:
        fail(f"enable only channel set 1 (CSCx CS_EN), not sets {channel_sets}")
    samples = state.get(REG_PLL[0] + PLL_APU_APD, 0)
    if samples >> 12:
        fail(f"the down-chirp must not be sampled (PLL1_3 APD={samples >> 12})")
    if (samples & FIELD_12) != config[CONF_NUM_SAMPLES_PER_CHIRP]:
        fail(
            f"PLL1_3 APU={samples & FIELD_12} up-chirp samples must equal "
            f"'{CONF_NUM_SAMPLES_PER_CHIRP}' ({config[CONF_NUM_SAMPLES_PER_CHIRP]})"
        )
    step = state.get(REG_PLL[0] + PLL_RSU, 0)
    if step == 0 or step & RSU_DOWN:
        fail("PLL1_1 RSU must be a non-zero rising ramp step (bit 23 clear)")
    # Frames run min(FRAME_LEN + 1, 2^REPT) shape groups of 2^REPS1 chirps each.
    groups = min(
        (state.get(REG_CCR2, 0) >> CCR2_FRAME_LEN_SHIFT) + 1,
        1 << ((state.get(REG_CCR0, 0) >> CCR0_REPT_SHIFT) & FIELD_4),
    )
    chirps = groups << (state.get(REG_PLL[0] + PLL_SCR, 0) & FIELD_4)
    if chirps != config[CONF_NUM_CHIRPS_PER_FRAME]:
        fail(
            f"CCR0 REPT, CCR2 FRAME_LEN and PLL1_7 REPS give {chirps} chirps per frame, "
            f"not '{CONF_NUM_CHIRPS_PER_FRAME}' ({config[CONF_NUM_CHIRPS_PER_FRAME]})"
        )


def _validate_acquisition(config: ConfigType) -> ConfigType:
    has_registers = CONF_REGISTERS in config or CONF_REGISTERS_FILE in config
    if not has_registers:
        for key in GEOMETRY_KEYS:
            if key in config:
                raise cv.Invalid(
                    f"'{key}' requires '{CONF_REGISTERS}' or '{CONF_REGISTERS_FILE}'",
                    path=[key],
                )
        return config
    register_key = CONF_REGISTERS
    if CONF_REGISTERS_FILE in config:
        register_key = CONF_REGISTERS_FILE
        config[CONF_REGISTERS] = validate_register_list(config[CONF_REGISTERS_FILE])
    for key in (
        CONF_NUM_SAMPLES_PER_CHIRP,
        CONF_NUM_CHIRPS_PER_FRAME,
        CONF_NUM_RX_ANTENNAS,
    ):
        if key not in config:
            raise cv.Invalid(
                f"'{key}' is required with a register list; take it from the "
                "configurator output that produced the registers",
                path=[key],
            )
    has_range_processing = any(
        key in config for key in (*RANGE_PROCESSING_KEYS, CONF_PRESENCE_TIMEOUT)
    )
    if has_range_processing:
        for key in RANGE_PROCESSING_KEYS:
            if key not in config:
                raise cv.Invalid(
                    f"'{key}' is required with range processing; provide the "
                    "radar profile's measured geometry and motion threshold",
                    path=[key],
                )
            if not math.isfinite(config[key]) or config[key] <= 0:
                raise cv.Invalid(
                    f"'{key}' must be finite and greater than zero", path=[key]
                )
        if config[CONF_NUM_SAMPLES_PER_CHIRP] < 4 or (
            config[CONF_NUM_SAMPLES_PER_CHIRP]
            & (config[CONF_NUM_SAMPLES_PER_CHIRP] - 1)
        ):
            raise cv.Invalid(
                "Range processing requires a power-of-two 'num_samples_per_chirp' from 4 to 1024",
                path=[CONF_NUM_SAMPLES_PER_CHIRP],
            )
        if config[CONF_NUM_CHIRPS_PER_FRAME] < 2:
            raise cv.Invalid(
                "Range processing requires at least two chirps per frame",
                path=[CONF_NUM_CHIRPS_PER_FRAME],
            )
        if config[CONF_NUM_RX_ANTENNAS] != 1:
            raise cv.Invalid(
                "Range processing currently requires one active RX antenna",
                path=[CONF_NUM_RX_ANTENNAS],
            )
        _validate_identical_up_chirps(config, register_key)
        _range_bins(config)
        if not FLOAT32_MIN_NORMAL <= config[CONF_MOTION_THRESHOLD] <= FLOAT32_MAX:
            raise cv.Invalid(
                "Motion threshold must be representable as a positive normal 32-bit float",
                path=[CONF_MOTION_THRESHOLD],
            )
        config.setdefault(
            CONF_PRESENCE_TIMEOUT, cv.positive_time_period_milliseconds("5s")
        )
    frame_samples = (
        config[CONF_NUM_SAMPLES_PER_CHIRP]
        * config[CONF_NUM_CHIRPS_PER_FRAME]
        * config[CONF_NUM_RX_ANTENNAS]
    )
    if frame_samples % 2:
        raise cv.Invalid(
            f"A frame of {frame_samples} samples does not fill whole 24-bit FIFO words"
        )
    # FSTAT FIFO FULL is a reported error, so a frame must leave at least one word free.
    if frame_samples >= FIFO_SAMPLES:
        raise cv.Invalid(
            f"A frame of {frame_samples} samples must be smaller than the "
            f"{FIFO_SAMPLES}-sample FIFO"
        )
    mode = config.setdefault(CONF_ACQUISITION_MODE, "triggered")
    if mode == "continuous":
        # The next frame fills the FIFO while the current one is read.
        if frame_samples >= FIFO_SAMPLES // 2:
            raise cv.Invalid(
                f"A continuous frame of {frame_samples} samples must be smaller than half the "
                f"{FIFO_SAMPLES}-sample FIFO; use 'triggered' mode"
            )
        if CONF_TIMEOUT not in config:
            raise cv.Invalid(
                f"'{CONF_TIMEOUT}' is required in continuous mode; set it above the "
                "profile's frame period",
                path=[CONF_TIMEOUT],
            )
    threshold = config.setdefault(CONF_FIFO_THRESHOLD, frame_samples)
    if threshold % 2 or not 2 <= threshold <= frame_samples:
        raise cv.Invalid(
            f"'{CONF_FIFO_THRESHOLD}' must be an even sample count between 2 and the "
            f"frame size ({frame_samples})",
            path=[CONF_FIFO_THRESHOLD],
        )
    config.setdefault(CONF_USE_INTERRUPT, True)
    config.setdefault(CONF_TIMEOUT, cv.positive_time_period_milliseconds("500ms"))
    config.setdefault(CONF_FRAME_LOG_INTERVAL, 1)
    return config


def require_range_processing(parent: ConfigType) -> None:
    if CONF_REGISTERS not in parent:
        raise cv.Invalid(
            "Range processing requires a register-based radar acquisition profile"
        )
    missing = [key for key in RANGE_PROCESSING_KEYS if key not in parent]
    if missing:
        raise cv.Invalid(
            "Range processing requires profile values: " + ", ".join(missing)
        )


CONFIG_SCHEMA = cv.All(
    cv.Schema(
        {
            cv.GenerateID(): cv.declare_id(BGT60TR13C),
            cv.GenerateID(CONF_RAW_DATA_ID): cv.declare_id(cg.uint32),
            cv.Required(CONF_RESET_PIN): pins.gpio_output_pin_schema,
            cv.Required(CONF_IRQ_PIN): pins.internal_gpio_input_pin_schema,
            cv.Exclusive(CONF_REGISTERS, "registers"): cv.All(
                cv.ensure_list(cv.hex_uint32_t), validate_register_list
            ),
            cv.Exclusive(CONF_REGISTERS_FILE, "registers"): validate_registers_file,
            cv.Optional(CONF_NUM_SAMPLES_PER_CHIRP): cv.int_range(min=1, max=1024),
            cv.Optional(CONF_NUM_CHIRPS_PER_FRAME): cv.int_range(min=1, max=4096),
            cv.Optional(CONF_NUM_RX_ANTENNAS): cv.int_range(min=1, max=3),
            cv.Optional(CONF_FIFO_THRESHOLD): cv.int_range(min=2, max=FIFO_SAMPLES),
            cv.Optional(CONF_ACQUISITION_MODE): cv.enum(ACQUISITION_MODES, lower=True),
            cv.Optional(CONF_USE_INTERRUPT): cv.boolean,
            cv.Optional(CONF_TIMEOUT): cv.positive_time_period_milliseconds,
            cv.Optional(CONF_FRAME_LOG_INTERVAL): cv.uint32_t,
            cv.Optional(CONF_SAMPLE_RATE_HZ): cv.positive_float,
            cv.Optional(CONF_CHIRP_SLOPE_HZ_S): cv.positive_float,
            cv.Optional(CONF_MIN_RANGE_M): cv.positive_float,
            cv.Optional(CONF_MAX_RANGE_M): cv.positive_float,
            cv.Optional(CONF_MOTION_THRESHOLD): cv.positive_float,
            cv.Optional(CONF_PRESENCE_TIMEOUT): validate_presence_timeout,
        }
    )
    .extend(cv.polling_component_schema("2s"))
    .extend(spi.spi_device_schema(True, "1MHz", "MODE0")),
    _validate_acquisition,
)


async def to_code(config: ConfigType) -> None:
    var = cg.new_Pvariable(config[CONF_ID])
    await cg.register_component(var, config)
    await spi.register_spi_device(var, config)
    reset = await cg.gpio_pin_expression(config[CONF_RESET_PIN])
    irq = await cg.gpio_pin_expression(config[CONF_IRQ_PIN])
    cg.add(var.set_reset_pin(reset))
    cg.add(var.set_irq_pin(irq))
    if CONF_REGISTERS not in config:
        return
    words = config[CONF_REGISTERS]
    registers = cg.static_const_array(
        config[CONF_RAW_DATA_ID],
        cg.ArrayInitializer(*[cg.RawExpression(f"0x{w:08X}UL") for w in words]),
    )
    cg.add(var.set_registers(registers, len(words)))
    cg.add(
        var.set_frame_geometry(
            config[CONF_NUM_SAMPLES_PER_CHIRP],
            config[CONF_NUM_CHIRPS_PER_FRAME],
            config[CONF_NUM_RX_ANTENNAS],
        )
    )
    cg.add(var.set_fifo_threshold(config[CONF_FIFO_THRESHOLD]))
    cg.add(var.set_acquisition_mode(ACQUISITION_MODES[config[CONF_ACQUISITION_MODE]]))
    cg.add(var.set_use_interrupt(config[CONF_USE_INTERRUPT]))
    cg.add(var.set_frame_timeout(config[CONF_TIMEOUT]))
    cg.add(var.set_frame_log_interval(config[CONF_FRAME_LOG_INTERVAL]))
    if CONF_SAMPLE_RATE_HZ in config:
        spacing, min_bin, max_bin = _range_bins(config)
        storage = cg.new_Pvariable(
            cg.unique_global_id("radar_range_storage", RangeProcessorStorage),
            cg.TemplateArguments(config[CONF_NUM_SAMPLES_PER_CHIRP]),
        )
        cg.add(
            var.set_range_parameters(
                storage.get(),
                spacing,
                min_bin,
                max_bin,
                config[CONF_MOTION_THRESHOLD],
                config[CONF_PRESENCE_TIMEOUT],
            )
        )
