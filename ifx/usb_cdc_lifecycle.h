#pragma once

#include "esphome/core/log.h"
#include <zephyr/device.h>
#include <zephyr/sys/iterable_sections.h>
#include <zephyr/usb/usbd.h>

inline bool usb_cdc_set_enabled(bool enabled) {
  STRUCT_SECTION_FOREACH(usbd_context, context) {
    if (context->dev == DEVICE_DT_GET(DT_NODELABEL(zephyr_udc0))) {
      int error = enabled ? usbd_enable(context) : usbd_disable(context);
      if (error != 0) {
        ESP_LOGE("usb_lifecycle", "USB lifecycle operation failed: %d", error);
        return false;
      }
      ESP_LOGI("usb_lifecycle", "%s", enabled ? "USB RECONNECT" : "USB DISCONNECT");
      return true;
    }
  }
  ESP_LOGE("usb_lifecycle", "USB device context is missing");
  return false;
}
