#pragma once

#include "esphome/core/defines.h"

#if defined(USE_ZEPHYR_VARIANT_FAMILY_INFINEON_PSOC6) && defined(USE_LOGGER_UART_SELECTION_USB_CDC)

#include <zephyr/drivers/uart.h>
#include <zephyr/kernel.h>
#include <zephyr/sys/ring_buffer.h>

namespace esphome::logger {

// Exclusive CDC IRQ owner. No waits or allocations; overflow rejects whole messages and reports
// coalesced losses directly on the recovered stream, never through the logger itself.
class UsbCdcLogOutput {
 public:
  int setup(const device *dev);
  bool write(const char *msg, uint16_t len);
  void loop();

 protected:
  static constexpr uint32_t BUFFER_SIZE = 2 * ESPHOME_LOGGER_TX_BUFFER_SIZE;
  static constexpr char DROP_NOTICE[] = "[logger] USB CDC log messages dropped\n";
  static constexpr char ERROR_NOTICE[] = "[logger] USB CDC TX failed; retrying\n";
  static void uart_irq_handler_(const device *dev, void *context);
  void add_notices_();  // Called under lock_

  const device *dev_{nullptr};
  ring_buf buffer_{};
  k_spinlock lock_{};
  bool paused_{true};
  bool dropped_{false};
  bool tx_error_{false};
  uint8_t storage_[BUFFER_SIZE];
};

}  // namespace esphome::logger

#endif
