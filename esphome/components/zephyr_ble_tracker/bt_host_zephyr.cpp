#ifdef USE_ZEPHYR

#include "bt_host.h"

#include <algorithm>
#include <cstring>

#include <zephyr/bluetooth/bluetooth.h>
#include <zephyr/kernel.h>
#include <zephyr/sys/atomic.h>

#include "esphome/core/wake.h"

namespace esphome::zephyr_ble_tracker::bt_host {

namespace {

// Reports from the Bluetooth host's RX thread to the main loop. 32 reports
// (about 1.3 KiB) cover one main loop pass at several hundred reports/s.
constexpr uint32_t REPORT_QUEUE_SIZE = 32;
// NOLINTNEXTLINE(cppcoreguidelines-avoid-non-const-global-variables)
K_MSGQ_DEFINE(report_queue, sizeof(ScanReport), REPORT_QUEUE_SIZE, alignof(ScanReport));
// Reports lost to a full queue since the main loop last looked.
atomic_t dropped_reports = ATOMIC_INIT(0);  // NOLINT(cppcoreguidelines-avoid-non-const-global-variables)

// bt_enable() powers the controller up, downloads its firmware patch and runs
// the host's HCI init: seconds of blocking on a CYW43xxx, so it runs on its own
// thread instead of the main loop. bt_enable(cb) would still run the driver
// open (power-up and firmware download) on the caller.
constexpr size_t ENABLE_STACK_SIZE = 2048;
constexpr atomic_val_t ENABLE_NOT_STARTED = 2;
static_assert(ENABLE_NOT_STARTED != ENABLE_PENDING && ENABLE_NOT_STARTED > 0);
// NOLINTNEXTLINE(cppcoreguidelines-avoid-non-const-global-variables)
K_THREAD_STACK_DEFINE(enable_stack, ENABLE_STACK_SIZE);
k_thread enable_thread;  // NOLINT(cppcoreguidelines-avoid-non-const-global-variables)
// ENABLE_NOT_STARTED, ENABLE_PENDING, or bt_enable()'s result.
atomic_t enable_state = ATOMIC_INIT(ENABLE_NOT_STARTED);  // NOLINT(cppcoreguidelines-avoid-non-const-global-variables)

void enable_entry(void * /*p1*/, void * /*p2*/, void * /*p3*/) {
  atomic_set(&enable_state, bt_enable(nullptr));
  wake_loop_threadsafe();
}

// Runs in the Bluetooth host's RX context: copy and hand off, nothing else.
void scan_cb(const bt_addr_le_t *addr, int8_t rssi, uint8_t adv_type, net_buf_simple *buf) {
  ScanReport report;
  std::memcpy(report.mac, addr->a.val, sizeof(report.mac));
  report.rssi = rssi;
  report.addr_type = addr->type;
  report.adv_type = adv_type;
  report.data_len = static_cast<uint8_t>(std::min<size_t>(buf->len, sizeof(report.data)));
  std::memcpy(report.data, buf->data, report.data_len);
  if (k_msgq_put(&report_queue, &report, K_NO_WAIT) != 0) {
    atomic_inc(&dropped_reports);
    return;
  }
  // Wake only on the empty to non-empty edge; the loop asks for further
  // passes itself while it leaves reports behind.
  if (k_msgq_num_used_get(&report_queue) == 1)
    wake_loop_threadsafe();
}

}  // namespace

void start_enable() {
  // zephyr_ble_server enables the stack synchronously in its own setup().
  if (bt_is_ready() || !atomic_cas(&enable_state, ENABLE_NOT_STARTED, ENABLE_PENDING))
    return;
  k_thread_create(&enable_thread, enable_stack, K_THREAD_STACK_SIZEOF(enable_stack), enable_entry, nullptr, nullptr,
                  nullptr, K_PRIO_PREEMPT(CONFIG_MAIN_THREAD_PRIORITY), 0, K_NO_WAIT);
  k_thread_name_set(&enable_thread, "bt_enable");
}

int enable_result() {
  const atomic_val_t state = atomic_get(&enable_state);
  return state == ENABLE_NOT_STARTED ? ENABLE_PENDING : static_cast<int>(state);
}

bool is_ready() { return bt_is_ready(); }

int scan_start(bool active, uint16_t interval, uint16_t window) {
  bt_le_scan_param param{};
  param.type = active ? BT_LE_SCAN_TYPE_ACTIVE : BT_LE_SCAN_TYPE_PASSIVE;
  // No duplicate filter: presence and RSSI consumers need every report.
  param.options = BT_LE_SCAN_OPT_NONE;
  param.interval = interval;
  param.window = window;
  return bt_le_scan_start(&param, scan_cb);
}

int scan_stop() { return bt_le_scan_stop(); }

bool pop_report(ScanReport &report) { return k_msgq_get(&report_queue, &report, K_NO_WAIT) == 0; }

bool reports_pending() { return k_msgq_num_used_get(&report_queue) != 0; }

void discard_reports() { k_msgq_purge(&report_queue); }

uint32_t take_dropped() { return static_cast<uint32_t>(atomic_clear(&dropped_reports)); }

void request_loop_pass() { wake_loop_threadsafe(); }

bool identity_address(uint8_t out[MAC_ADDRESS_SIZE]) {
  bt_addr_le_t addrs[CONFIG_BT_ID_MAX];
  size_t count = CONFIG_BT_ID_MAX;
  bt_id_get(addrs, &count);
  if (count == 0)
    return false;
  std::memcpy(out, addrs[BT_ID_DEFAULT].a.val, MAC_ADDRESS_SIZE);
  return true;
}

}  // namespace esphome::zephyr_ble_tracker::bt_host

#endif  // USE_ZEPHYR
