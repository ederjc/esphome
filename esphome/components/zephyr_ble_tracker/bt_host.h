#pragma once

// The tracker's only contact with the Zephyr Bluetooth host and kernel.
// bt_host_zephyr.cpp implements it on Zephyr; the host C++ unit tests supply a
// fake, so the scan state machine in zephyr_ble_tracker.cpp runs without Zephyr.

#include "esphome/core/helpers.h"

#include <cstdint>

namespace esphome::zephyr_ble_tracker {

/// One advertising report, copied out of the Bluetooth host's RX context into
/// a kernel message queue; trivially copyable by design.
struct ScanReport {
  uint8_t mac[MAC_ADDRESS_SIZE];  // LSB first, as bt_addr_t stores it
  int8_t rssi;
  uint8_t addr_type;  // Core spec value; bt_addr_le_t.type uses the same encoding
  uint8_t adv_type;   // BT_GAP_ADV_TYPE_* (legacy advertising PDU types)
  uint8_t data_len;
  uint8_t data[31];  // legacy advertising payload limit
};

namespace bt_host {

/// enable_result() until bt_enable() has returned.
static constexpr int ENABLE_PENDING = 1;

/// Starts bt_enable() once, on its own thread, unless the stack is ready already.
void start_enable();
/// ENABLE_PENDING, or bt_enable()'s result (0 or a negative errno).
int enable_result();
bool is_ready();

/// bt_le_scan_start() / bt_le_scan_stop(); 0 or a negative errno. Reports of a
/// started scan arrive through pop_report().
int scan_start(bool active, uint16_t interval, uint16_t window);
int scan_stop();

/// Takes the oldest queued report; false when the queue is empty.
bool pop_report(ScanReport &report);
bool reports_pending();
void discard_reports();
/// Reports lost to a full queue since the last call.
uint32_t take_dropped();

/// Wakes the main loop so it runs another pass without sleeping. The report
/// queue wakes it only on its empty to non-empty edge.
void request_loop_pass();

/// The default identity address, LSB first; false while there is none.
bool identity_address(uint8_t out[MAC_ADDRESS_SIZE]);

}  // namespace bt_host
}  // namespace esphome::zephyr_ble_tracker
