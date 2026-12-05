#include <gtest/gtest.h>

#include <cerrno>
#include <string>
#include <vector>

#include "esphome/components/deep_sleep/rtc_wake.h"

namespace esphome::deep_sleep::testing {

// An RTC whose clock advances by `step` seconds on every read
struct FakeRtc {
  bool has_time{true};
  time_t now{1'700'000'000};
  time_t step{0};
  int get_err{0};
  int set_err{0};
  int alarm_err{0};
  std::vector<time_t> set_times;
  std::vector<time_t> alarms;

  int get_time(time_t &epoch) {
    if (this->get_err != 0) {
      return this->get_err;
    }
    if (!this->has_time) {
      return -ENODATA;
    }
    epoch = this->now;
    this->now += this->step;
    return 0;
  }
  int set_time(time_t epoch) {
    this->set_times.push_back(epoch);
    if (this->set_err != 0) {
      return this->set_err;
    }
    this->has_time = true;
    this->now = epoch;
    return 0;
  }
  int set_alarm(time_t epoch) {
    this->alarms.push_back(epoch);
    return this->alarm_err;
  }
};

TEST(RtcWakeEpoch, RoundsUpAndAddsThePartlyElapsedSecond) {
  EXPECT_EQ(rtc_wake_epoch(100, 0), 101);
  EXPECT_EQ(rtc_wake_epoch(100, 1), 102);
  EXPECT_EQ(rtc_wake_epoch(100, 1000), 102);
  EXPECT_EQ(rtc_wake_epoch(100, 1001), 103);
  EXPECT_EQ(rtc_wake_epoch(100, UINT32_MAX), 100 + 4'294'968 + 1);
}

TEST(RtcWakeArm, SetsTheAlarmFromTheRtcTime) {
  FakeRtc rtc;
  time_t wake = 0;
  EXPECT_EQ(rtc_wake_arm(rtc, 10'000, wake), 0);
  EXPECT_EQ(wake, 1'700'000'011);
  EXPECT_EQ(rtc.alarms, std::vector<time_t>{1'700'000'011});
  EXPECT_TRUE(rtc.set_times.empty());
}

TEST(RtcWakeArm, StartsAnRtcWithoutATimeAt2000) {
  FakeRtc rtc;
  rtc.has_time = false;
  time_t wake = 0;
  EXPECT_EQ(rtc_wake_arm(rtc, 10'000, wake), 0);
  EXPECT_EQ(rtc.set_times, std::vector<time_t>{RTC_WAKE_UNSET_EPOCH});
  EXPECT_EQ(wake, RTC_WAKE_UNSET_EPOCH + 11);
}

TEST(RtcWakeArm, ReportsEachFailureWithoutAnAlarm) {
  time_t wake = 0;
  FakeRtc unreadable;
  unreadable.get_err = -EIO;
  EXPECT_EQ(rtc_wake_arm(unreadable, 1000, wake), -EIO);
  EXPECT_TRUE(unreadable.alarms.empty());

  FakeRtc unsettable;
  unsettable.has_time = false;
  unsettable.set_err = -EINVAL;
  EXPECT_EQ(rtc_wake_arm(unsettable, 1000, wake), -EINVAL);
  EXPECT_TRUE(unsettable.alarms.empty());

  // No Hibernate-capable clock, or the alarm did not reach the backup domain
  FakeRtc no_alarm;
  no_alarm.alarm_err = -ENOTSUP;
  EXPECT_EQ(rtc_wake_arm(no_alarm, 1000, wake), -ENOTSUP);
}

TEST(RtcWakeCheck, PowersOffOnlyWhileTheAlarmIsAhead) {
  FakeRtc rtc;
  time_t wake = 0;
  ASSERT_EQ(rtc_wake_arm(rtc, 1000, wake), 0);
  EXPECT_EQ(rtc_wake_check(rtc, wake), 0);
  rtc.now = wake - 1;
  EXPECT_EQ(rtc_wake_check(rtc, wake), 0);
  // The alarm second has come: the RTC interrupt may already have taken the match
  rtc.now = wake;
  EXPECT_EQ(rtc_wake_check(rtc, wake), 1);
  rtc.now = wake + 5;
  EXPECT_EQ(rtc_wake_check(rtc, wake), 1);
}

TEST(RtcWakeCheck, SeesADeadlinePassedWhileArmingTheWakeupPin) {
  // Arming takes several RTC seconds, e.g. a slow wakeup pin or logging
  FakeRtc rtc;
  rtc.step = 3;
  time_t wake = 0;
  ASSERT_EQ(rtc_wake_arm(rtc, 1000, wake), 0);
  EXPECT_EQ(rtc_wake_check(rtc, wake), 1);
}

TEST(RtcWakeCheck, ReportsAReadFailure) {
  FakeRtc rtc;
  rtc.get_err = -EIO;
  EXPECT_EQ(rtc_wake_check(rtc, 100), -EIO);
}

// Records what rtc_wake_sleep() asks of the chip; power_off() and restart() return here. The wakeup pin defaults to
// `inverted: true` with a pull-up, armed to wake on low as DeepSleepComponent::wakeup_level_() arms it.
struct FakeChip {
  std::vector<std::string> steps;
  bool locked{false};
  int report_err{0};
  uint32_t waited_ms{0};
  bool pin_high{true};     ///< the physical pin level
  bool inverted{true};     ///< the pin's software inversion
  bool wake_level{false};  ///< the physical wake level
  bool watching{false};
  bool watched_rising{false};

  void arm_wakeup_pin() { this->steps.emplace_back("arm pin"); }
  unsigned int lock() {
    this->locked = true;
    return 7;
  }
  void unlock(unsigned int key) {
    EXPECT_EQ(key, 7u);
    this->locked = false;
  }
  void power_off() {
    EXPECT_TRUE(this->locked);
    this->steps.emplace_back("power off");
  }
  void watch_wakeup_pin() {
    this->steps.emplace_back("watch pin");
    this->watching = true;
    this->watched_rising = wakeup_pin_logical_level(this->wake_level, this->inverted);
  }
  void unwatch_wakeup_pin() {
    this->steps.emplace_back("unwatch pin");
    this->watching = false;
  }
  bool wakeup_pin_active() {
    // Sampled only once an edge would be caught
    EXPECT_TRUE(this->watching);
    this->steps.emplace_back("sample pin");
    // As ZephyrGPIOPin::digital_read() reports it
    const bool logical = this->pin_high != this->inverted;
    return wakeup_pin_at_level(logical, this->wake_level, this->inverted);
  }
  void wait(uint32_t ms) {
    EXPECT_TRUE(this->watching);
    this->steps.emplace_back("wait");
    this->waited_ms = ms;
  }
  void restart() { this->steps.emplace_back("restart"); }
  void report(RtcWakeFallback fallback, int err) {
    static const char *const NAMES[] = {"arm failed", "check failed", "deadline passed"};
    this->steps.emplace_back(NAMES[static_cast<int>(fallback)]);
    this->report_err = err;
  }
};

using Steps = std::vector<std::string>;

TEST(RtcWakeSleep, PowersOffWithTheWakeupPinArmed) {
  FakeRtc rtc;
  FakeChip chip;
  rtc_wake_sleep(rtc, chip, 10'000);
  EXPECT_EQ(chip.steps, (Steps{"arm pin", "power off"}));
  EXPECT_EQ(rtc.alarms, std::vector<time_t>{1'700'000'011});
  EXPECT_FALSE(chip.locked);
}

TEST(RtcWakeSleep, WaitsForTheWakeupPinWhenTheAlarmCannotBeSet) {
  // E.g. the WCO did not start, so the RTC cannot run in Hibernate: the wakeup pin still ends the wait
  FakeRtc rtc;
  rtc.alarm_err = -ENOTSUP;
  FakeChip chip;
  rtc_wake_sleep(rtc, chip, 10'000);
  EXPECT_EQ(chip.steps, (Steps{"arm failed", "watch pin", "sample pin", "wait", "unwatch pin", "restart"}));
  EXPECT_EQ(chip.waited_ms, 10'000u);
  EXPECT_EQ(chip.report_err, -ENOTSUP);
}

TEST(RtcWakeSleep, WaitsForTheWakeupPinWhenTheCheckFails) {
  // Arming works, the read right before power-off fails
  struct FlakyRtc : FakeRtc {
    int reads{0};
    int get_time(time_t &epoch) {
      if (++this->reads > 1) {
        return -EIO;
      }
      return FakeRtc::get_time(epoch);
    }
  } rtc;
  FakeChip chip;
  rtc_wake_sleep(rtc, chip, 2'000);
  EXPECT_EQ(chip.steps,
            (Steps{"arm pin", "check failed", "watch pin", "sample pin", "wait", "unwatch pin", "restart"}));
  EXPECT_EQ(chip.waited_ms, 2'000u);
  EXPECT_EQ(chip.report_err, -EIO);
  EXPECT_FALSE(chip.locked);
}

TEST(RtcWakeSleep, WaitsWhileAnInvertedWakeupPinIdlesHigh) {
  FakeRtc rtc;
  rtc.alarm_err = -ENOTSUP;
  FakeChip chip;
  rtc_wake_sleep(rtc, chip, 10'000);
  EXPECT_EQ(chip.steps, (Steps{"arm failed", "watch pin", "sample pin", "wait", "unwatch pin", "restart"}));
  // Logically rising: the pin's inversion turns it into the falling edge to low
  EXPECT_TRUE(chip.watched_rising);
}

TEST(RtcWakeSleep, RestartsAtOnceWhenAnInvertedWakeupPinIsHeldLow) {
  // An active-low INT held low before the interrupt was installed has no edge left to end the wait
  FakeRtc rtc;
  rtc.alarm_err = -ENOTSUP;
  FakeChip chip;
  chip.pin_high = false;
  rtc_wake_sleep(rtc, chip, 10'000);
  EXPECT_EQ(chip.steps, (Steps{"arm failed", "watch pin", "sample pin", "unwatch pin", "restart"}));
}

TEST(RtcWakeSleep, SamplesANonInvertedWakeupPinAtItsHighWakeLevel) {
  FakeRtc rtc;
  rtc.alarm_err = -ENOTSUP;
  FakeChip idle;
  idle.inverted = false;
  idle.wake_level = true;
  idle.pin_high = false;
  rtc_wake_sleep(rtc, idle, 10'000);
  EXPECT_EQ(idle.steps, (Steps{"arm failed", "watch pin", "sample pin", "wait", "unwatch pin", "restart"}));
  EXPECT_TRUE(idle.watched_rising);

  FakeChip held = idle;
  held.steps.clear();
  held.pin_high = true;
  rtc_wake_sleep(rtc, held, 10'000);
  EXPECT_EQ(held.steps, (Steps{"arm failed", "watch pin", "sample pin", "unwatch pin", "restart"}));
}

TEST(WakeupPinLevel, ComparesTheLogicalReadingWithThePhysicalWakeLevel) {
  // inverted: true, waking on low: digital_read() is true while the pin is low
  EXPECT_TRUE(wakeup_pin_logical_level(false, true));
  EXPECT_TRUE(wakeup_pin_at_level(true, false, true));
  EXPECT_FALSE(wakeup_pin_at_level(false, false, true));
  // inverted: true, waking on high (INVERT_WAKEUP while held low)
  EXPECT_FALSE(wakeup_pin_logical_level(true, true));
  EXPECT_TRUE(wakeup_pin_at_level(false, true, true));
  EXPECT_FALSE(wakeup_pin_at_level(true, true, true));
  // Not inverted: logical and physical agree
  EXPECT_TRUE(wakeup_pin_at_level(true, true, false));
  EXPECT_TRUE(wakeup_pin_at_level(false, false, false));
  EXPECT_FALSE(wakeup_pin_at_level(false, true, false));
}

TEST(RtcWakeSleep, RestartsAtOnceOnceTheDeadlinePassed) {
  FakeRtc rtc;
  rtc.step = 3;
  FakeChip chip;
  rtc_wake_sleep(rtc, chip, 1'000);
  EXPECT_EQ(chip.steps, (Steps{"arm pin", "deadline passed", "restart"}));
  EXPECT_FALSE(chip.locked);
}

}  // namespace esphome::deep_sleep::testing
