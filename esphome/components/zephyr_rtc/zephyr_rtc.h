#pragma once

#include "esphome/core/defines.h"

#include <cstdint>
#include <ctime>

namespace esphome::zephyr_rtc {

/// Stores the RTC time `epoch` (UTC seconds since the epoch) as the 32-bit timestamp the system clock keeps. False,
/// leaving `timestamp` alone, when `epoch` is before 1970 or after 2106-02-07 06:28:15 UTC.
inline bool epoch_to_timestamp(time_t epoch, uint32_t &timestamp) {
  if (epoch < 0 || static_cast<uint64_t>(epoch) > UINT32_MAX) {
    return false;
  }
  timestamp = static_cast<uint32_t>(epoch);
  return true;
}

}  // namespace esphome::zephyr_rtc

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
