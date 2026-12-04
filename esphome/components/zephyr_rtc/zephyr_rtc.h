#pragma once

#include "esphome/core/defines.h"

#ifdef USE_ZEPHYR
#include "esphome/components/time/real_time_clock.h"

namespace esphome::zephyr_rtc {

/// Keeps the system clock in step with the Zephyr RTC device behind the devicetree rtc alias.
class ZephyrRTC final : public time::RealTimeClock {
 public:
  void setup() override;
  void update() override;
  void dump_config() override;
  /// Set the system clock from the RTC.
  void read_time();
  /// Set the RTC from the system clock.
  void write_time();
};

}  // namespace esphome::zephyr_rtc

#endif  // USE_ZEPHYR
