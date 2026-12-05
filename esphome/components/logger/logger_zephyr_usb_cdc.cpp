#include "logger_zephyr_usb_cdc.h"

#if defined(USE_ZEPHYR_VARIANT_FAMILY_INFINEON_PSOC6) && defined(USE_LOGGER_UART_SELECTION_USB_CDC)

namespace esphome::logger {

int UsbCdcLogOutput::setup(const device *dev) {
  ring_buf_init(&this->buffer_, BUFFER_SIZE, this->storage_);
  int err = uart_irq_callback_user_data_set(dev, uart_irq_handler_, this);
  if (err != 0)
    return err;
  this->dev_ = dev;
  uart_irq_rx_disable(dev);
  uart_irq_tx_disable(dev);
  return 0;
}

void UsbCdcLogOutput::add_notices_() {
  if (this->dropped_ && ring_buf_space_get(&this->buffer_) >= sizeof(DROP_NOTICE) - 1) {
    ring_buf_put(&this->buffer_, reinterpret_cast<const uint8_t *>(DROP_NOTICE), sizeof(DROP_NOTICE) - 1);
    this->dropped_ = false;
  }
  if (this->tx_error_ && ring_buf_space_get(&this->buffer_) >= sizeof(ERROR_NOTICE) - 1) {
    ring_buf_put(&this->buffer_, reinterpret_cast<const uint8_t *>(ERROR_NOTICE), sizeof(ERROR_NOTICE) - 1);
    this->tx_error_ = false;
  }
}

bool UsbCdcLogOutput::write(const char *msg, uint16_t len) {
  if (this->dev_ == nullptr)
    return false;
  auto key = k_spin_lock(&this->lock_);
  this->add_notices_();
  bool accepted = len <= ring_buf_space_get(&this->buffer_);
  if (accepted)
    ring_buf_put(&this->buffer_, reinterpret_cast<const uint8_t *>(msg), len);
  else
    this->dropped_ = true;
  k_spin_unlock(&this->lock_, key);
  this->loop();
  return accepted;
}

void UsbCdcLogOutput::loop() {
  if (this->dev_ == nullptr)
    return;
  auto key = k_spin_lock(&this->lock_);
  this->add_notices_();
  bool kick = this->paused_ && !ring_buf_is_empty(&this->buffer_);
  if (kick)
    this->paused_ = false;
  k_spin_unlock(&this->lock_, key);
  // Driver calls must not re-enter the logger with our lock held.
  if (kick)
    uart_irq_tx_enable(this->dev_);
}

void UsbCdcLogOutput::uart_irq_handler_(const device *dev, void *context) {
  auto *self = static_cast<UsbCdcLogOutput *>(context);
  uart_irq_update(dev);
  if (!uart_irq_tx_ready(dev))
    return;
  uint8_t *data;
  auto key = k_spin_lock(&self->lock_);
  uint32_t len = ring_buf_get_ptr(&self->buffer_, &data, 0);
  if (len == 0) {
    uart_irq_tx_disable(dev);
    self->paused_ = true;
    k_spin_unlock(&self->lock_, key);
    return;
  }
  k_spin_unlock(&self->lock_, key);
  // Only this callback consumes the ring. Producers may append while fill() logs; unread
  // bytes remain reserved until consume(), so the driver is never called under our lock.
  int sent = uart_fifo_fill(dev, data, len);
  key = k_spin_lock(&self->lock_);
  ring_buf_consume(&self->buffer_, sent > 0 ? sent : 0);
  if (sent <= 0) {
    self->tx_error_ |= sent < 0;
    // device_next resubmits pending TX work while there is FIFO space. Stop zero-progress
    // callbacks (unconfigured/suspended USB); the main loop will retry after recovery.
    uart_irq_tx_disable(dev);
    self->paused_ = true;
  }
  k_spin_unlock(&self->lock_, key);
}

}  // namespace esphome::logger

#endif
