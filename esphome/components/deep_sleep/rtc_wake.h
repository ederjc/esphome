#pragma once

// Timing of the RTC alarm that wakes a Zephyr RTOS chip from sys_poweroff(). Free of Zephyr so that host tests can
// drive it with a fake RTC.

#include <cerrno>
#include <cstdint>
#include <ctime>

namespace esphome::deep_sleep {

/// The time an RTC without a time starts at before the wakeup alarm is set: 2000-01-01 00:00:00 UTC.
static constexpr time_t RTC_WAKE_UNSET_EPOCH = 946684800;

/// The alarm time that wakes the chip at least `ms` after the RTC read `now`. The alarm matches whole seconds and the
/// current second has partly elapsed, so one more second is added.
inline time_t rtc_wake_epoch(time_t now, uint32_t ms) { return now + (static_cast<time_t>(ms) + 999) / 1000 + 1; }

/// Sets the wakeup alarm of `rtc` at least `ms` from now and stores its time in `wake`. `Rtc` provides
/// `int get_time(time_t &)`, which returns -ENODATA while the RTC has no time, `int set_time(time_t)` and
/// `int set_alarm(time_t)`, each returning 0 or a negative errno. Returns 0 or the first negative errno.
template<typename Rtc> int rtc_wake_arm(Rtc &rtc, uint32_t ms, time_t &wake) {
  time_t now = 0;
  int err = rtc.get_time(now);
  if (err == -ENODATA) {
    now = RTC_WAKE_UNSET_EPOCH;
    err = rtc.set_time(now);
  }
  if (err != 0) {
    return err;
  }
  wake = rtc_wake_epoch(now, ms);
  return rtc.set_alarm(wake);
}

/// Checks right before power-off that the alarm set for `wake` is still ahead. Returns 0 if it is, 1 if the RTC has
/// reached `wake` (the alarm may already have fired while the chip was awake, so it would not wake the chip until the
/// next calendar match), or the negative errno of reading the RTC.
template<typename Rtc> int rtc_wake_check(Rtc &rtc, time_t wake) {
  time_t now = 0;
  if (const int err = rtc.get_time(now); err != 0) {
    return err;
  }
  return now >= wake ? 1 : 0;
}

}  // namespace esphome::deep_sleep
