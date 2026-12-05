#include <gtest/gtest.h>

#include <cstdint>
#include <ctime>

#include "esphome/components/zephyr_rtc/zephyr_rtc.h"

namespace esphome::zephyr_rtc::testing {

static_assert(sizeof(time_t) > sizeof(uint32_t), "the tests need a time_t past 2106, as Zephyr's toolchains have");

TEST(ZephyrRTCEpoch, KeepsEveryTimestampTheSystemClockHolds) {
  uint32_t timestamp = 1;
  EXPECT_TRUE(epoch_to_timestamp(0, timestamp));
  EXPECT_EQ(timestamp, 0u);
  EXPECT_TRUE(epoch_to_timestamp(1'700'000'000, timestamp));
  EXPECT_EQ(timestamp, 1'700'000'000u);
  EXPECT_TRUE(epoch_to_timestamp(static_cast<time_t>(UINT32_MAX), timestamp));
  EXPECT_EQ(timestamp, UINT32_MAX);
}

TEST(ZephyrRTCEpoch, RejectsTimesBefore1970) {
  uint32_t timestamp = 7;
  EXPECT_FALSE(epoch_to_timestamp(-1, timestamp));
  EXPECT_EQ(timestamp, 7u);
}

TEST(ZephyrRTCEpoch, RejectsTimesAfter2106InsteadOfWrappingThem) {
  uint32_t timestamp = 7;
  EXPECT_FALSE(epoch_to_timestamp(static_cast<time_t>(UINT32_MAX) + 1, timestamp));
  // 2107-01-01 00:00:00 UTC, which a cast turned into 1970-11-24
  EXPECT_FALSE(epoch_to_timestamp(static_cast<time_t>(4'323'283'200LL), timestamp));
  EXPECT_EQ(timestamp, 7u);
}

}  // namespace esphome::zephyr_rtc::testing
