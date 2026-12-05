#include "deep_sleep_component.h"
#ifdef USE_ZEPHYR
#include "esphome/core/hal.h"
#include "esphome/core/log.h"
#include "esphome/core/wake.h"
#include <zephyr/sys/poweroff.h>
#include <algorithm>
#include "rtc_wake.h"
#ifdef USE_DEEP_SLEEP_ZEPHYR_RTC_WAKE
#include <cerrno>
#include <ctime>
#include <zephyr/device.h>
#include <zephyr/devicetree.h>
#include <zephyr/drivers/rtc.h>
#include <zephyr/irq.h>
#include <zephyr/sys/timeutil.h>
#endif

namespace esphome::deep_sleep {

ESPHOME_LOG_TAG(TAG, "deep_sleep");

// The Zephyr watchdog has a short window (2s, or 10s with Zigbee) and
// WDT_OPT_PAUSE_IN_SLEEP only pauses it during true hardware sleep — not while a
// radio thread (e.g. the Zigbee stack) keeps the CPU busy in k_sem_take(). Feed
// it at least this often while waiting so it does not reset the device.
#if defined(USE_NRF52) || defined(USE_ZEPHYR_WDT)
static constexpr uint32_t WDT_FEED_INTERVAL_MS = 1000;
#else
// No watchdog (watchdog_timeout: 0): one wait for the whole duration
static constexpr uint32_t WDT_FEED_INTERVAL_MS = UINT32_MAX;
#endif

static bool wakeable_delay_feed_wdt(uint32_t ms) {
  while (ms > 0) {
    const uint32_t step = std::min(ms, WDT_FEED_INTERVAL_MS);
    esphome::internal::wakeable_delay(step);
    esphome::arch_feed_wdt();
    if (esphome::wake_request_take()) {
      return true;
    }
    if (ms != UINT32_MAX) {
      ms -= step;
    }
  }
  return false;
}

#ifdef USE_DEEP_SLEEP_ZEPHYR_RTC_WAKE
BUILD_ASSERT(DT_NODE_HAS_STATUS_OKAY(DT_ALIAS(rtc)), "deep_sleep needs an enabled devicetree node with the rtc alias");
BUILD_ASSERT(DT_NODE_HAS_COMPAT(DT_ALIAS(rtc), DEEP_SLEEP_ZEPHYR_RTC_COMPAT) &&
                 DT_PROP_OR(DT_ALIAS(rtc), wakeup_source, 0),
             "deep_sleep needs the rtc alias to name the RTC that wakes the chip from power-off, with wakeup-source");

static const struct device *const RTC_DEV = DEVICE_DT_GET(DT_ALIAS(rtc));
static constexpr uint16_t RTC_WAKE_ALARM_ID = 0;
static constexpr uint16_t RTC_WAKE_ALARM_MASK = RTC_ALARM_TIME_MASK_SECOND | RTC_ALARM_TIME_MASK_MINUTE |
                                                RTC_ALARM_TIME_MASK_HOUR | RTC_ALARM_TIME_MASK_MONTHDAY |
                                                RTC_ALARM_TIME_MASK_MONTH;

// The devicetree RTC as rtc_wake.h uses it, in UTC seconds since the epoch
struct ZephyrWakeRtc {
  int get_time(time_t &epoch) {
    struct rtc_time now{};
    const int err = rtc_get_time(RTC_DEV, &now);
    if (err == 0) {
      epoch = timeutil_timegm(rtc_time_to_tm(&now));
    }
    return err;
  }
  int set_time(time_t epoch) {
    struct rtc_time time{};
    gmtime_r(&epoch, rtc_time_to_tm(&time));
    time.tm_isdst = -1;
    return rtc_set_time(RTC_DEV, &time);
  }
  int set_alarm(time_t epoch) {
    struct rtc_time alarm{};
    gmtime_r(&epoch, rtc_time_to_tm(&alarm));
    alarm.tm_isdst = -1;
    return rtc_alarm_set_time(RTC_DEV, RTC_WAKE_ALARM_ID, RTC_WAKE_ALARM_MASK, &alarm);
  }
};
#endif

// A wake from System OFF is not told apart from a reset yet.
WakeupCause get_wakeup_cause() { return WAKEUP_CAUSE_NONE; }

optional<uint32_t> DeepSleepComponent::get_run_duration_() const { return this->run_duration_; }

void DeepSleepComponent::dump_config_platform_() {}

#ifdef USE_DEEP_SLEEP_ZEPHYR_WAKEUP_PIN
static void wakeup_pin_isr(void * /*arg*/) { esphome::wake_loop_threadsafe(); }

bool DeepSleepComponent::wakeup_level_() const {
  bool level = !this->wakeup_pin_->is_inverted();
  if (this->wakeup_pin_mode_ == WAKEUP_PIN_MODE_INVERT_WAKEUP && this->wakeup_pin_->digital_read()) {
    level = !level;
  }
  return level;
}
#endif

bool DeepSleepComponent::prepare_to_sleep_() {
#ifdef USE_DEEP_SLEEP_ZEPHYR_WAKEUP_PIN
  if (this->wakeup_pin_mode_ == WAKEUP_PIN_MODE_KEEP_AWAKE && this->wakeup_pin_->digital_read()) {
    // Defer deep sleep until inactive
    if (!this->next_enter_deep_sleep_) {
      this->status_set_warning();
      ESP_LOGW(TAG, "Waiting for wakeup pin state change");
    }
    this->defer_sleep_();
    return false;
  }
#endif
  return true;
}

void DeepSleepComponent::deep_sleep_() {
  // The chip as rtc_wake_sleep() drives it
  struct Chip {
    DeepSleepComponent *self;
#ifdef USE_DEEP_SLEEP_ZEPHYR_WAKEUP_PIN
    bool level;
#endif

    void arm_wakeup_pin() {
#ifdef USE_DEEP_SLEEP_ZEPHYR_WAKEUP_PIN
      if (const int err = this->self->wakeup_pin_->arm_wakeup(this->level); err != 0) {
        ESP_LOGE(TAG, "Wakeup pin cannot wake the chip: %d", err);
      }
#endif
    }
    // Lets the wakeup pin end a wait early
    void watch_wakeup_pin() {
#ifdef USE_DEEP_SLEEP_ZEPHYR_WAKEUP_PIN
      // The edge is the logical one, the pin applies its own inversion
      this->self->wakeup_pin_->attach_interrupt(
          wakeup_pin_isr, static_cast<void *>(nullptr),
          wakeup_pin_logical_level(this->level, this->self->wakeup_pin_->is_inverted()) ? gpio::INTERRUPT_RISING_EDGE
                                                                                        : gpio::INTERRUPT_FALLING_EDGE);
#endif
    }
    void unwatch_wakeup_pin() {
#ifdef USE_DEEP_SLEEP_ZEPHYR_WAKEUP_PIN
      this->self->wakeup_pin_->detach_interrupt();
#endif
    }
    bool wakeup_pin_active() {
#ifdef USE_DEEP_SLEEP_ZEPHYR_WAKEUP_PIN
      // `level` is physical, digital_read() logical
      if (wakeup_pin_at_level(this->self->wakeup_pin_->digital_read(), this->level,
                              this->self->wakeup_pin_->is_inverted())) {
        ESP_LOGD(TAG, "Wakeup pin already active");
        return true;
      }
#endif
      return false;
    }
    // Waits in RAM; another thread, or the watched wakeup pin, ends the wait early
    void wait(uint32_t ms) {
      const bool woke = wakeable_delay_feed_wdt(ms);
      if (woke) {
        ESP_LOGD(TAG, "Woken up by another thread");
      } else {
        ESP_LOGD(TAG, "Timeout expired (normal sleep)");
      }
    }
#ifdef USE_DEEP_SLEEP_ZEPHYR_RTC_WAKE
    unsigned int lock() { return irq_lock(); }
    void unlock(unsigned int key) { irq_unlock(key); }
    void power_off() { sys_poweroff(); }
    // Components are already torn down: restart as a wakeup would
    void restart() { arch_restart(); }
    void report(RtcWakeFallback fallback, int err) {
      switch (fallback) {
        case RtcWakeFallback::ARM_FAILED:
          ESP_LOGE(TAG, "Setting the RTC wakeup alarm failed: %d", err);
          break;
        case RtcWakeFallback::CHECK_FAILED:
          ESP_LOGE(TAG, "Reading the RTC before power-off failed: %d", err);
          break;
        case RtcWakeFallback::DEADLINE_PASSED:
          ESP_LOGW(TAG, "Wakeup time passed before power-off, restarting");
          break;
      }
    }
#endif
  };
#ifdef USE_DEEP_SLEEP_ZEPHYR_WAKEUP_PIN
  Chip chip{this, this->wakeup_level_()};
#else
  Chip chip{this};
#endif

  if (this->sleep_duration_.has_value()) {
    const uint32_t ms = static_cast<uint32_t>(*this->sleep_duration_ / 1000);
#ifdef USE_DEEP_SLEEP_ZEPHYR_RTC_WAKE
    ZephyrWakeRtc rtc;
    rtc_wake_sleep(rtc, chip, ms);
#else
    chip.watch_wakeup_pin();
    chip.wait(ms);
    chip.unwatch_wakeup_pin();
#endif
    return;
  }
#ifndef USE_ZIGBEE
  // the device can be woken up through one of the following signals:
  // - The DETECT signal, optionally generated by the GPIO peripheral.
  // - The ANADETECT signal, optionally generated by the LPCOMP module.
  // - The SENSE signal, optionally generated by the NFC module to wake-on-field.
  // - Detecting a valid USB voltage on the VBUS pin (VBUS,DETECT).
  // - A reset.
  //
  // The system is reset when it wakes up from System OFF mode.
  chip.arm_wakeup_pin();
  sys_poweroff();
#else
  chip.watch_wakeup_pin();
  chip.wait(UINT32_MAX);
  chip.unwatch_wakeup_pin();
#endif
}

bool DeepSleepComponent::should_teardown_() {
#ifdef USE_DEEP_SLEEP_ZEPHYR_RTC_WAKE
  // A timed sleep powers off as well, woken by the RTC alarm
  if (this->sleep_duration_.has_value()) {
    return true;
  }
#endif
  if (this->sleep_duration_.has_value()) {
    return false;
  }
#ifdef USE_ZIGBEE
  return false;
#else
  return true;
#endif
}

}  // namespace esphome::deep_sleep

#endif
