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

/// The logical level, as `digital_read()` reports it and `attach_interrupt()` takes its edges, of a wakeup pin that
/// wakes the chip at the physical `level`.
inline bool wakeup_pin_logical_level(bool level, bool inverted) { return level != inverted; }

/// Whether a wakeup pin whose `digital_read()` returns `logical` is at the physical wake `level`.
inline bool wakeup_pin_at_level(bool logical, bool level, bool inverted) {
  return logical == wakeup_pin_logical_level(level, inverted);
}

/// Why rtc_wake_sleep() did not power the chip off.
enum class RtcWakeFallback : uint8_t {
  ARM_FAILED,       ///< setting the alarm failed
  CHECK_FAILED,     ///< reading the RTC right before power-off failed
  DEADLINE_PASSED,  ///< the alarm time came before power-off
};

/// Powers the chip off until the RTC alarm `ms` from now. If the alarm cannot be used, waits `ms` in RAM instead, and
/// restarts as the wakeup would; if the alarm time already came, restarts at once. `Chip` provides:
/// - `void arm_wakeup_pin()`: lets any wakeup pin wake the chip from power-off as well;
/// - `unsigned int lock()` and `void unlock(unsigned int)`: lock and restore interrupts;
/// - `void power_off()`: does not return on the chip;
/// - `void watch_wakeup_pin()` and `void unwatch_wakeup_pin()`: install and remove the interrupt by which an edge of
/// any
///   wakeup pin to its wake level ends `wait()`;
/// - `bool wakeup_pin_active()`: whether a wakeup pin is already at its wake level;
/// - `void wait(uint32_t ms)`: waits in RAM, ended early by a wake request;
/// - `void restart()`: does not return on the chip;
/// - `void report(RtcWakeFallback, int err)`: logs why the chip did not power off.
template<typename Rtc, typename Chip> void rtc_wake_sleep(Rtc &rtc, Chip &chip, uint32_t ms) {
  time_t wake = 0;
  int err = rtc_wake_arm(rtc, ms, wake);
  if (err != 0) {
    chip.report(RtcWakeFallback::ARM_FAILED, err);
  } else {
    chip.arm_wakeup_pin();
    // The RTC interrupt takes an alarm that fires while the chip is awake, and the chip would then not wake until the
    // next calendar match. With interrupts locked, a match after this check stays pending and ends the power-off.
    const unsigned int key = chip.lock();
    err = rtc_wake_check(rtc, wake);
    if (err == 0) {
      chip.power_off();
    }
    chip.unlock(key);
    if (err == 0) {
      return;
    }
    if (err > 0) {
      // The sleep already lasted long enough: restart as the wakeup would
      chip.report(RtcWakeFallback::DEADLINE_PASSED, 0);
      chip.restart();
      return;
    }
    chip.report(RtcWakeFallback::CHECK_FAILED, err);
  }
  // A wakeup pin already at its wake level has no edge left to end the wait. Sampling after the interrupt is installed
  // misses no assertion: an earlier one is sampled, a later one raises the interrupt.
  chip.watch_wakeup_pin();
  if (!chip.wakeup_pin_active()) {
    chip.wait(ms);
  }
  chip.unwatch_wakeup_pin();
  chip.restart();
}

}  // namespace esphome::deep_sleep
