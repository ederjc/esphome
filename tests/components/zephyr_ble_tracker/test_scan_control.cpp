#include <gtest/gtest.h>

#include <algorithm>
#include <cerrno>
#include <deque>
#include <functional>
#include <vector>

#include "esphome/components/ble_device_base/automation.h"
#include "esphome/components/zephyr_ble_tracker/zephyr_ble_tracker.h"

// The controller side of the tracker, scripted by the tests below.
namespace esphome::zephyr_ble_tracker::bt_host {

namespace {

struct FakeHost {
  std::deque<ScanReport> queue;
  std::vector<bool> starts;  // scan type of every scan_start() call, true = active
  int stops{0};
  int start_result{0};
  int stop_result{0};
  int loop_pass_requests{0};
};

FakeHost &fake() {
  static FakeHost host;
  return host;
}

}  // namespace

void start_enable() {}
int enable_result() { return 0; }
bool is_ready() { return true; }
int scan_start(bool active, uint16_t /*interval*/, uint16_t /*window*/) {
  fake().starts.push_back(active);
  return fake().start_result;
}
int scan_stop() {
  fake().stops++;
  return fake().stop_result;
}
bool pop_report(ScanReport &report) {
  if (fake().queue.empty())
    return false;
  report = fake().queue.front();
  fake().queue.pop_front();
  return true;
}
bool reports_pending() { return !fake().queue.empty(); }
void discard_reports() { fake().queue.clear(); }
uint32_t take_dropped() { return 0; }
void request_loop_pass() { fake().loop_pass_requests++; }
bool identity_address(uint8_t /*out*/[MAC_ADDRESS_SIZE]) { return false; }

}  // namespace esphome::zephyr_ble_tracker::bt_host

namespace esphome::zephyr_ble_tracker::testing {

namespace {

using bt_host::fake;

// ADV_NONCONN_IND: dispatched at once in either scan mode, never held for a scan response.
constexpr uint8_t ADV_NONCONN_IND = 3;

ScanReport report_from(uint8_t last_mac_byte) {
  ScanReport report{};
  report.mac[0] = last_mac_byte;
  report.rssi = -60;
  report.adv_type = ADV_NONCONN_IND;
  report.data_len = 3;
  report.data[0] = 0x02;  // flags AD structure
  report.data[1] = 0x01;
  report.data[2] = 0x06;
  return report;
}

class Listener : public ble_device_base::ESPBTDeviceListener {
 public:
  bool parse_device(const ble_device_base::ESPBTDevice & /*device*/) override {
    this->seen++;
    if (this->on_device)
      this->on_device(this->seen);
    return false;
  }
  void on_scan_end() override {
    this->scan_ends++;
    this->depth++;
    this->max_depth = std::max(this->max_depth, this->depth);
    if (this->on_end && this->depth < 16)  // the cap only keeps a regression from overflowing the stack
      this->on_end(this->scan_ends);
    this->depth--;
  }

  std::function<void(int seen)> on_device;
  std::function<void(int ends)> on_end;
  int seen{0};
  int scan_ends{0};
  int depth{0};
  int max_depth{0};
};

class TestTracker : public ZephyrBLETracker {
 public:
  // As if the retry floor had elapsed since the last controller start.
  void expire_retry_floor() { this->last_scan_start_attempt_ = App.get_loop_component_start_time() - 1000; }
  // As if scan_duration_ had elapsed: ends a continuous period or a one-shot scan.
  void expire_scan_duration() {
    this->scan_period_start_ = App.get_loop_component_start_time() - this->scan_duration_;
    this->scan_start_time_ = this->scan_period_start_;
  }
};

// The body of the generated zephyr_ble_tracker.start_scan action.
void yaml_start_scan(ZephyrBLETracker &tracker, bool continuous) { ble_device_base::start_scan(&tracker, continuous); }

class ZephyrBleTrackerTest : public ::testing::Test {
 protected:
  void SetUp() override {
    fake() = {};
    this->tracker.set_scan_active(false);
    this->tracker.set_configured_continuous(true);
    this->tracker.register_listener(&this->listener);
    this->tracker.call();  // setup()
    this->tracker.start_scan();
    ASSERT_TRUE(this->tracker.scan_running());
  }

  void queue_reports(int count) {
    for (int i = 0; i < count; i++)
      fake().queue.push_back(report_from(static_cast<uint8_t>(i)));
  }

  TestTracker tracker;
  Listener listener;
};

// Regression: on_ble_advertise -> stop_scan used to stop the controller and
// park the loop underneath the dispatch, after which the same loop pass
// restarted the controller with nothing left to drain its reports.
TEST_F(ZephyrBleTrackerTest, StopFromAdvertiseStaysStopped) {
  this->queue_reports(3);
  this->listener.on_device = [this](int seen) {
    this->tracker.stop_scan();
    // Deferred: the controller is stopped once the dispatch has returned.
    EXPECT_EQ(fake().stops, 0);
    EXPECT_FALSE(this->tracker.scan_running());
  };
  this->tracker.expire_retry_floor();
  this->tracker.loop();

  EXPECT_EQ(this->listener.seen, 1);  // no report delivered after the stop request
  EXPECT_EQ(fake().stops, 1);
  EXPECT_EQ(fake().starts.size(), 1u);
  EXPECT_FALSE(this->tracker.scan_running());
  EXPECT_TRUE(fake().queue.empty());
  EXPECT_EQ(this->listener.scan_ends, 1);
  EXPECT_TRUE(this->tracker.is_idle());

  this->tracker.expire_retry_floor();
  this->tracker.loop();
  EXPECT_EQ(fake().starts.size(), 1u);
  EXPECT_FALSE(this->tracker.scan_running());
}

TEST_F(ZephyrBleTrackerTest, StopThenStartInOneDispatchRestarts) {
  this->queue_reports(3);
  this->listener.on_device = [this](int seen) {
    this->tracker.stop_scan();
    this->tracker.set_scan_continuous(false);
    this->tracker.start_scan();
  };
  this->tracker.loop();

  EXPECT_EQ(this->listener.seen, 1);
  EXPECT_EQ(fake().stops, 1);
  EXPECT_EQ(this->listener.scan_ends, 1);
  EXPECT_EQ(fake().starts.size(), 2u);
  EXPECT_TRUE(this->tracker.scan_running());
  EXPECT_FALSE(this->tracker.scan_continuous());
  EXPECT_FALSE(this->tracker.is_idle());
}

TEST_F(ZephyrBleTrackerTest, DrainIsBoundedAndAsksForAnotherPass) {
  constexpr int BATCH = ZephyrBLETracker::REPORTS_PER_LOOP;
  // Well below the 32-report queue, so one pass never empties a full queue.
  static_assert(BATCH > 0 && BATCH <= 16);
  this->queue_reports(2 * BATCH + 3);

  this->tracker.loop();
  EXPECT_EQ(this->listener.seen, BATCH);
  EXPECT_EQ(fake().loop_pass_requests, 1);

  this->tracker.loop();
  EXPECT_EQ(this->listener.seen, 2 * BATCH);
  EXPECT_EQ(fake().loop_pass_requests, 2);

  this->tracker.loop();
  EXPECT_EQ(this->listener.seen, 2 * BATCH + 3);
  EXPECT_EQ(fake().loop_pass_requests, 2);  // queue empty: the next report wakes the loop
}

TEST_F(ZephyrBleTrackerTest, ModeSwitchRestartsInTheNewMode) {
  EXPECT_TRUE(this->tracker.request_scan_mode(true));
  EXPECT_TRUE(this->tracker.scan_active());
  EXPECT_TRUE(this->tracker.scan_running());
  EXPECT_EQ(fake().stops, 1);
  ASSERT_EQ(fake().starts.size(), 2u);
  EXPECT_TRUE(fake().starts.back());
  EXPECT_EQ(this->listener.scan_ends, 0);  // the scan logically continues
}

TEST_F(ZephyrBleTrackerTest, ModeSwitchRestartFailureKeepsTheOldModeAndRecovers) {
  fake().start_result = -EIO;
  EXPECT_FALSE(this->tracker.request_scan_mode(true));
  EXPECT_FALSE(this->tracker.scan_active());
  EXPECT_FALSE(this->tracker.scan_running());
  EXPECT_EQ(this->listener.scan_ends, 1);
  EXPECT_FALSE(this->tracker.is_idle());

  // Still requested: loop() restarts it in the old mode after the retry floor.
  fake().start_result = 0;
  this->tracker.expire_retry_floor();
  this->tracker.loop();
  EXPECT_TRUE(this->tracker.scan_running());
  EXPECT_FALSE(fake().starts.back());
}

TEST_F(ZephyrBleTrackerTest, ModeSwitchStopFailureKeepsTheOldMode) {
  fake().stop_result = -EIO;
  EXPECT_FALSE(this->tracker.request_scan_mode(true));
  EXPECT_FALSE(this->tracker.scan_active());
  EXPECT_FALSE(this->tracker.scan_running());
  EXPECT_EQ(fake().starts.size(), 1u);  // no start in a mode that was never committed
}

// Regression: with the stop deferred, the YAML start action saw a running scan
// and returned, so the scan stayed stopped.
TEST_F(ZephyrBleTrackerTest, StopThenYamlStartFromAdvertiseRestarts) {
  this->queue_reports(3);
  this->listener.on_device = [this](int seen) {
    this->tracker.stop_scan();
    yaml_start_scan(this->tracker, this->tracker.configured_continuous());
  };
  this->tracker.loop();

  EXPECT_EQ(fake().stops, 1);
  EXPECT_EQ(fake().starts.size(), 2u);
  EXPECT_EQ(this->listener.scan_ends, 1);
  EXPECT_TRUE(this->tracker.scan_running());
  EXPECT_TRUE(this->tracker.scan_continuous());
}

// Regression: on_scan_end -> stop_scan fired on_scan_end again from inside
// the stop, and a start/stop automation recursed until the stack overflowed.
TEST_F(ZephyrBleTrackerTest, StopFromContinuousScanEndFiresOneScanEnd) {
  this->listener.on_end = [this](int ends) { this->tracker.stop_scan(); };
  this->tracker.expire_scan_duration();
  this->tracker.loop();

  EXPECT_EQ(this->listener.scan_ends, 1);
  EXPECT_EQ(this->listener.max_depth, 1);
  EXPECT_EQ(fake().stops, 1);
  EXPECT_FALSE(this->tracker.scan_running());
  EXPECT_TRUE(this->tracker.is_idle());
}

TEST_F(ZephyrBleTrackerTest, StopStartFromScanEndDoesNotRecurse) {
  this->listener.on_end = [this](int ends) {
    this->tracker.stop_scan();
    yaml_start_scan(this->tracker, true);
  };
  this->tracker.expire_scan_duration();
  this->tracker.loop();

  EXPECT_EQ(this->listener.scan_ends, 1);
  EXPECT_EQ(this->listener.max_depth, 1);
  EXPECT_EQ(fake().stops, 1);
  EXPECT_EQ(fake().starts.size(), 2u);
  EXPECT_TRUE(this->tracker.scan_running());

  // A new period: no further on_scan_end until it elapses.
  this->tracker.loop();
  EXPECT_EQ(this->listener.scan_ends, 1);
}

TEST_F(ZephyrBleTrackerTest, StartStopFromStopScanEndDoesNotRecurse) {
  this->listener.on_end = [this](int ends) {
    yaml_start_scan(this->tracker, true);
    this->tracker.stop_scan();
  };
  this->tracker.stop_scan();  // outside any dispatch, e.g. from an interval

  EXPECT_EQ(this->listener.scan_ends, 1);
  EXPECT_EQ(this->listener.max_depth, 1);
  EXPECT_EQ(fake().stops, 1);
  EXPECT_FALSE(this->tracker.scan_running());

  this->tracker.expire_retry_floor();
  this->tracker.loop();
  EXPECT_EQ(this->listener.scan_ends, 1);
  EXPECT_EQ(fake().starts.size(), 1u);
  EXPECT_TRUE(this->tracker.is_idle());
}

// Regression: the restart saved from on_ble_advertise ran even after the
// on_scan_end of its stop had cancelled it with a newer stop.
TEST_F(ZephyrBleTrackerTest, ScanEndStopCancelsRestartFromAdvertise) {
  this->queue_reports(3);
  this->listener.on_device = [this](int seen) {
    this->tracker.stop_scan();
    yaml_start_scan(this->tracker, true);
  };
  this->listener.on_end = [this](int ends) { this->tracker.stop_scan(); };
  this->tracker.loop();

  EXPECT_EQ(this->listener.seen, 1);
  EXPECT_EQ(this->listener.scan_ends, 1);
  EXPECT_EQ(fake().stops, 1);
  EXPECT_EQ(fake().starts.size(), 1u);
  EXPECT_FALSE(this->tracker.scan_running());
  EXPECT_TRUE(this->tracker.is_idle());

  this->tracker.expire_retry_floor();
  this->tracker.loop();
  EXPECT_EQ(this->listener.scan_ends, 1);
  EXPECT_EQ(fake().starts.size(), 1u);
}

TEST_F(ZephyrBleTrackerTest, ScanEndStopStartKeepsRestartFromAdvertise) {
  this->queue_reports(3);
  this->listener.on_device = [this](int seen) {
    this->tracker.stop_scan();
    yaml_start_scan(this->tracker, true);
  };
  this->listener.on_end = [this](int ends) {
    this->tracker.stop_scan();
    yaml_start_scan(this->tracker, true);
  };
  this->tracker.loop();

  EXPECT_EQ(this->listener.scan_ends, 1);
  EXPECT_EQ(fake().stops, 1);
  EXPECT_EQ(fake().starts.size(), 2u);
  EXPECT_TRUE(this->tracker.scan_running());

  // The newer stop was satisfied by the first one: no second stop or scan end.
  this->tracker.loop();
  EXPECT_EQ(this->listener.scan_ends, 1);
  EXPECT_EQ(fake().stops, 1);
  EXPECT_EQ(fake().starts.size(), 2u);
  EXPECT_TRUE(this->tracker.scan_running());
}

TEST_F(ZephyrBleTrackerTest, OneShotRestartedFromScanEndRunsAgain) {
  yaml_start_scan(this->tracker, false);
  this->listener.on_end = [this](int ends) {
    if (ends == 1)
      yaml_start_scan(this->tracker, false);
  };
  this->tracker.expire_scan_duration();
  this->tracker.loop();

  EXPECT_EQ(this->listener.scan_ends, 1);
  EXPECT_EQ(fake().stops, 1);
  EXPECT_EQ(fake().starts.size(), 2u);
  EXPECT_TRUE(this->tracker.scan_running());
  EXPECT_FALSE(this->tracker.scan_continuous());
}

// Regression: a mode request from a dispatch returned true before the
// controller restart ran, and a failed restart was never reported.
TEST_F(ZephyrBleTrackerTest, ModeSwitchFromAdvertiseIsRefused) {
  fake().start_result = -EIO;
  this->queue_reports(2);
  bool accepted = true;
  this->listener.on_device = [this, &accepted](int seen) {
    if (seen == 1)
      accepted = this->tracker.request_scan_mode(true);
  };
  this->tracker.loop();

  EXPECT_FALSE(accepted);
  EXPECT_EQ(this->listener.seen, 2);
  EXPECT_FALSE(this->tracker.scan_active());
  EXPECT_TRUE(this->tracker.scan_running());
  EXPECT_EQ(fake().stops, 0);
  EXPECT_EQ(fake().starts.size(), 1u);
}

TEST_F(ZephyrBleTrackerTest, ModeSwitchFromScanEndOfAStoppedScanApplies) {
  bool accepted = false;
  this->listener.on_end = [this, &accepted](int ends) { accepted = this->tracker.request_scan_mode(true); };
  this->tracker.stop_scan();

  EXPECT_TRUE(accepted);
  EXPECT_TRUE(this->tracker.scan_active());
  EXPECT_EQ(fake().starts.size(), 1u);
}

}  // namespace

}  // namespace esphome::zephyr_ble_tracker::testing
