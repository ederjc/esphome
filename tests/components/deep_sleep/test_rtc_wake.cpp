#include <gtest/gtest.h>

#include <cerrno>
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

}  // namespace esphome::deep_sleep::testing
