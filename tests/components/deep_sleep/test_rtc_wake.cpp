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

// Records what rtc_wake_sleep() asks of the chip; power_off() and restart() return here
struct FakeChip {
  std::vector<std::string> steps;
  bool locked{false};
  int report_err{0};
  uint32_t waited_ms{0};
  bool pin_active{false};
  bool watching{false};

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
  }
  void unwatch_wakeup_pin() {
    this->steps.emplace_back("unwatch pin");
    this->watching = false;
  }
  bool wakeup_pin_active() {
    // Sampled only once an edge would be caught
    EXPECT_TRUE(this->watching);
    this->steps.emplace_back("sample pin");
    return this->pin_active;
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

TEST(RtcWakeSleep, RestartsAtOnceWhenTheWakeupPinIsAlreadyHeld) {
  // An active-low INT held low before the interrupt was installed has no edge left to end the wait
  FakeRtc rtc;
  rtc.alarm_err = -ENOTSUP;
  FakeChip chip;
  chip.pin_active = true;
  rtc_wake_sleep(rtc, chip, 10'000);
  EXPECT_EQ(chip.steps, (Steps{"arm failed", "watch pin", "sample pin", "unwatch pin", "restart"}));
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
