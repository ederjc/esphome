#include "zephyr_rtc.h"

#ifdef USE_ZEPHYR
#include "esphome/core/log.h"

#include <cerrno>
#include <ctime>
#include <zephyr/device.h>
#include <zephyr/devicetree.h>
#include <zephyr/drivers/rtc.h>
#include <zephyr/sys/timeutil.h>

BUILD_ASSERT(DT_NODE_HAS_STATUS_OKAY(DT_ALIAS(rtc)), "zephyr_rtc needs an enabled devicetree node with the rtc alias");

namespace esphome::zephyr_rtc {

ESPHOME_LOG_TAG(TAG, "zephyr_rtc");

static const struct device *const RTC_DEV = DEVICE_DT_GET(DT_ALIAS(rtc));

void ZephyrRTC::setup() {
  if (!device_is_ready(RTC_DEV)) {
    this->mark_failed(LOG_STR("RTC device not ready"));
    return;
  }
  this->read_time();
}

void ZephyrRTC::update() { this->read_time(); }

void ZephyrRTC::dump_config() {
  ESP_LOGCONFIG(TAG,
                "Zephyr RTC:\n"
                "  Device: %s",
                RTC_DEV->name);
  RealTimeClock::dump_config();
}

void ZephyrRTC::read_time() {
  struct rtc_time rtc_time{};
  const int err = rtc_get_time(RTC_DEV, &rtc_time);
  if (err == -ENODATA) {
    ESP_LOGW(TAG, "RTC time not set, not syncing to system clock");
    return;
  }
  if (err != 0) {
    ESP_LOGE(TAG, "Reading the RTC failed: %d", err);
    return;
  }
  uint32_t timestamp = 0;
  if (!epoch_to_timestamp(timeutil_timegm(rtc_time_to_tm(&rtc_time)), timestamp) ||
      !ESPTime::from_epoch_utc(timestamp).is_valid()) {
    ESP_LOGE(TAG, "Invalid RTC time, not syncing to system clock");
    return;
  }
  this->synchronize_epoch_(timestamp);
}

void ZephyrRTC::write_time() {
  const ESPTime now = this->utcnow();
  if (!now.is_valid()) {
    ESP_LOGE(TAG, "Invalid system time, not syncing to RTC");
    return;
  }
  const time_t epoch = now.timestamp;
  struct rtc_time rtc_time{};
  gmtime_r(&epoch, rtc_time_to_tm(&rtc_time));
  rtc_time.tm_nsec = 0;
  rtc_time.tm_isdst = -1;
  if (const int err = rtc_set_time(RTC_DEV, &rtc_time); err != 0) {
    ESP_LOGE(TAG, "Writing the RTC failed: %d", err);
    return;
  }
  ESP_LOGD(TAG, "RTC set to %04u-%02u-%02u %02u:%02u:%02u UTC", now.year, now.month, now.day_of_month, now.hour,
           now.minute, now.second);
}

}  // namespace esphome::zephyr_rtc

#endif  // USE_ZEPHYR
