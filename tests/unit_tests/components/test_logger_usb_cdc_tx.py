"""Run the real CDC TX helper and Logger::write_msg_ against a packet-limited UART."""

from pathlib import Path
import subprocess
from unittest.mock import AsyncMock, patch

import pytest

from esphome.components import logger
from esphome.host.toolchain import find_compilers

ROOT = Path(__file__).resolve().parents[3]
LOGGER = ROOT / "esphome/components/logger"

STUBS = r"""
#pragma once
#include <algorithm>
#include <cassert>
#include <cerrno>
#include <cstdint>
#include <cstring>
#include <functional>
#include <string>
#define HOT
struct device {};
inline int lock_depth = 0;
struct k_spinlock {};
using k_spinlock_key_t = int;
inline int k_spin_lock(k_spinlock *) { assert(lock_depth++ == 0); return 0; }
inline void k_spin_unlock(k_spinlock *, int) { assert(--lock_depth == 0); }
#ifdef CONFIG_RING_BUFFER_LARGE
using ring_buf_size_t = uint32_t;
#else
using ring_buf_size_t = uint16_t;
#endif
struct ring_buf { uint8_t *data; ring_buf_size_t capacity; uint32_t read, write, size; };
inline void ring_buf_init(ring_buf *b, uint32_t n, uint8_t *data) {
  assert(n <= (sizeof(ring_buf_size_t) == 2 ? UINT16_MAX / 2U : UINT32_MAX / 4U));
  *b = {data, static_cast<ring_buf_size_t>(n), 0, 0, 0};
}
inline uint32_t ring_buf_space_get(ring_buf *b) { return b->capacity - b->size; }
inline bool ring_buf_is_empty(ring_buf *b) { return b->size == 0; }
inline uint32_t ring_buf_put(ring_buf *b, const uint8_t *data, uint32_t n) {
  n = std::min(n, ring_buf_space_get(b));
  for (uint32_t i = 0; i < n; i++) {
    b->data[b->write] = data[i];
    b->write = (b->write + 1) % b->capacity;
  }
  b->size += n;
  return n;
}
inline uint32_t ring_buf_get_ptr(ring_buf *b, uint8_t **data, size_t offset) {
  assert(offset <= b->size);
  uint32_t read = (b->read + offset) % b->capacity;
  *data = b->data + read;
  return std::min<uint32_t>(b->size - offset, b->capacity - read);
}
inline void ring_buf_consume(ring_buf *b, size_t n) {
  assert(n <= b->size && n <= b->capacity - b->read);
  b->read = (b->read + n) % b->capacity;
  b->size -= n;
}
using callback_t = void (*)(const device *, void *);
struct FakeUart {
  callback_t callback{};
  void *context{};
  bool enabled{}, in_irq{}, rx_enabled{true}, ready{true};
  int limit{64}, setup_error{}, calls{}, poll_size{};
  std::string bytes;
  std::function<void()> during_fill;
};
inline FakeUart uart;
inline int uart_irq_callback_user_data_set(const device *, callback_t cb, void *context) {
  uart.callback = cb;
  uart.context = context;
  return uart.setup_error;
}
inline void uart_irq_rx_disable(const device *) { uart.rx_enabled = false; }
inline void uart_irq_tx_disable(const device *) { uart.enabled = false; }
inline void uart_irq_tx_enable(const device *) { assert(lock_depth == 0); uart.enabled = true; }
inline void uart_irq_update(const device *) { assert(uart.in_irq); }
inline int uart_irq_tx_ready(const device *) { assert(uart.in_irq); return uart.ready; }
inline int uart_fifo_fill(const device *, const uint8_t *data, int n) {
  assert(uart.in_irq && lock_depth == 0);
  uart.calls++;
  if (uart.during_fill) {
    auto fn = std::move(uart.during_fill);
    uart.during_fill = nullptr;
    fn();
  }
  if (uart.limit <= 0)
    return uart.limit;
  n = std::min(n, uart.limit);
  uart.bytes.append(reinterpret_cast<const char *>(data), n);
  return n;
}
inline void uart_poll_out(const device *, char c) {
  // device_next's current 64-byte netbuf cannot drain during one synchronous log call.
  if (uart.poll_size++ < 64)
    uart.bytes += c;
}
"""

HARNESS = r"""
namespace esphome::logger {
enum UARTSelection { UART_SELECTION_UART0, UART_SELECTION_USB_CDC };
struct Logger {
  const device *uart_dev_;
  UARTSelection uart_{UART_SELECTION_USB_CDC};
  UsbCdcLogOutput usb_cdc_output_{};
  void write_msg_(const char *msg, uint16_t len);
};
}
"""


def _build_usb_tx(build: Path, tx_buffer_size: int, large: bool = False) -> Path:
    for name in (
        "esphome/core/defines.h",
        "zephyr/drivers/uart.h",
        "zephyr/kernel.h",
        "zephyr/sys/ring_buffer.h",
    ):
        header = build / name
        header.parent.mkdir(parents=True, exist_ok=True)
        header.write_text('#include "stubs.h"\n')
    (build / "stubs.h").write_text(STUBS)
    source = (LOGGER / "logger_zephyr.cpp").read_text()
    write_msg = source[
        source.index("void HOT Logger::write_msg_") : source.index(
            "const LogString *Logger::get_uart_selection_"
        )
    ]
    (build / "write_msg.cpp").write_text(
        '#include "logger_zephyr_usb_cdc.h"\n'
        + HARNESS
        + "\nnamespace esphome::logger {\n"
        + write_msg
        + "\n}\n"
        + (Path(__file__).with_name("logger_usb_cdc_tx.cpp")).read_text()
    )
    binary = build / "logger-usb-cdc"
    result = subprocess.run(
        [
            *find_compilers().cxx,
            "-std=c++20",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-DUSE_ZEPHYR_VARIANT_FAMILY_INFINEON_PSOC6",
            "-DUSE_LOGGER_UART_SELECTION_USB_CDC",
            f"-DESPHOME_LOGGER_TX_BUFFER_SIZE={tx_buffer_size}",
            *(["-DCONFIG_RING_BUFFER_LARGE=1"] if large else []),
            f"-I{build}",
            f"-I{LOGGER}",
            str(LOGGER / "logger_zephyr_usb_cdc.cpp"),
            str(build / "write_msg.cpp"),
            "-o",
            str(binary),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return binary


@pytest.fixture(scope="module")
def usb_tx_binary(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return _build_usb_tx(tmp_path_factory.mktemp("logger-usb-cdc"), 512)


@pytest.mark.parametrize("tx_buffer_size", [16383, 16384, 32768, 65535])
@pytest.mark.asyncio
async def test_configured_usb_queue_capacity(
    tmp_path: Path, tx_buffer_size: int
) -> None:
    """Validated YAML sizes must generate indices that preserve the whole TX queue."""
    from esphome.components.zephyr import zephyr_data
    from esphome.components.zephyr.const import KEY_PRJ_CONF, KEY_ZEPHYR
    from esphome.const import (
        KEY_CORE,
        KEY_TARGET_FRAMEWORK,
        KEY_TARGET_PLATFORM,
        PLATFORM_INFINEON,
        Toolchain,
    )
    from esphome.core import CORE
    from tests.unit_tests.components.zephyr.zephyr_state import empty_zephyr_data

    CORE.data[KEY_CORE] = {
        KEY_TARGET_PLATFORM: PLATFORM_INFINEON,
        KEY_TARGET_FRAMEWORK: "zephyr",
    }
    CORE.toolchain = Toolchain.ZEPHYR
    CORE.data[KEY_ZEPHYR] = empty_zephyr_data(variant="CY8C624A")
    config = logger.CONFIG_SCHEMA(
        {
            "id": "capacity_logger",
            "hardware_uart": "USB_CDC",
            "tx_buffer_size": tx_buffer_size,
            "level": "INFO",
        }
    )
    with (
        patch.object(
            logger.cg, "get_variable", AsyncMock(return_value=logger.MockObj("logger"))
        ),
        patch.object(logger.cg, "register_component", AsyncMock()),
        patch(
            "esphome.components.zephyr.zephyr_cdc_acm_label",
            return_value="cdc_acm_uart0",
        ),
    ):
        await logger._late_logger_init(config)
    prj_conf = zephyr_data()[KEY_PRJ_CONF][""]
    large = prj_conf.get("CONFIG_RING_BUFFER_LARGE", (False, False))[0]
    binary = _build_usb_tx(tmp_path, config["tx_buffer_size"], large)
    result = subprocess.run(
        [str(binary), "capacity"],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert large is (tx_buffer_size > 16383)


@pytest.mark.parametrize(
    "scenario",
    [
        "long_lines",
        "stall_resume",
        "overflow",
        "reentrant",
        "physical_uart",
        "setup_error",
    ],
)
def test_usb_tx(usb_tx_binary: Path, scenario: str) -> None:
    result = subprocess.run(
        [str(usb_tx_binary), scenario],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
