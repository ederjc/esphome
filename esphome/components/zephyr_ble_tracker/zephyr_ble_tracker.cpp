#ifdef USE_ZEPHYR

#include "zephyr_ble_tracker.h"

#include <algorithm>
#include <cerrno>
#include <cinttypes>
#include <cstring>

#include <zephyr/bluetooth/bluetooth.h>
#include <zephyr/kernel.h>
#include <zephyr/sys/atomic.h>

#include "esphome/core/application.h"
#include "esphome/core/log.h"
#include "esphome/core/wake.h"

namespace esphome::zephyr_ble_tracker {

ESPHOME_LOG_TAG(TAG, "zephyr_ble_tracker");

// Floor between controller start attempts; insurance against a failing
// bt_le_scan_start() being retried every loop.
static constexpr uint32_t SCAN_START_RETRY_MS = 1000;

// One BLE scan unit in milliseconds; the controller programs interval/window in these units.
static constexpr float BLE_SCAN_UNIT_MS = 0.625f;

// Core spec advertising report event types (= BT_GAP_ADV_TYPE_*). ADV_IND and
// ADV_SCAN_IND are the scannable ones.
static constexpr uint8_t ADV_EVENT_TYPE_ADV_IND = 0;
static constexpr uint8_t ADV_EVENT_TYPE_ADV_SCAN_IND = 2;
static constexpr uint8_t ADV_EVENT_TYPE_SCAN_RSP = 4;

// Reports from the Bluetooth host's RX thread to the main loop. 32 reports
// (about 1.3 KiB) cover one main loop pass at several hundred reports/s.
static constexpr uint32_t REPORT_QUEUE_SIZE = 32;
// NOLINTNEXTLINE(cppcoreguidelines-avoid-non-const-global-variables)
K_MSGQ_DEFINE(report_queue, sizeof(ScanReport), REPORT_QUEUE_SIZE, alignof(ScanReport));
// Reports lost to a full queue since the main loop last looked.
atomic_t dropped_reports = ATOMIC_INIT(0);  // NOLINT(cppcoreguidelines-avoid-non-const-global-variables)

// bt_enable() powers the controller up, downloads its firmware patch and runs
// the host's HCI init: seconds of blocking on a CYW43xxx, so it runs on its own
// thread instead of the main loop. bt_enable(cb) would still run the driver
// open (power-up and firmware download) on the caller.
static constexpr size_t ENABLE_STACK_SIZE = 2048;
static constexpr atomic_val_t ENABLE_NOT_STARTED = 1;
static constexpr atomic_val_t ENABLE_RUNNING = 2;
// NOLINTNEXTLINE(cppcoreguidelines-avoid-non-const-global-variables)
K_THREAD_STACK_DEFINE(enable_stack, ENABLE_STACK_SIZE);
k_thread enable_thread;  // NOLINT(cppcoreguidelines-avoid-non-const-global-variables)
// ENABLE_NOT_STARTED, ENABLE_RUNNING, or bt_enable()'s result (0 or a negative errno).
atomic_t enable_result = ATOMIC_INIT(ENABLE_NOT_STARTED);  // NOLINT(cppcoreguidelines-avoid-non-const-global-variables)

static void enable_entry(void * /*p1*/, void * /*p2*/, void * /*p3*/) {
  atomic_set(&enable_result, bt_enable(nullptr));
  wake_loop_threadsafe();
}

// Runs in the Bluetooth host's RX context: copy and hand off, nothing else.
static void scan_cb(const bt_addr_le_t *addr, int8_t rssi, uint8_t adv_type, net_buf_simple *buf) {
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
  // Wake only on the empty to non-empty edge; the loop drains the whole queue.
  if (k_msgq_num_used_get(&report_queue) == 1)
    wake_loop_threadsafe();
}

void ZephyrBLETracker::setup() {
  // Merged (and unmerged) frames go to the shared dispatcher; scan_continuous_
  // is read at each delivery to decide unclaimed-device logging.
  this->merger_.bind(&this->dispatcher_, &this->scan_continuous_, TAG);
#ifdef USE_OTA_STATE_LISTENER
  ota::get_global_ota_callback()->add_global_state_listener(this);
#endif
  this->enable_stack_();
  // An on_boot start_scan runs before setup(); parking here would strand it.
  if (!this->scan_continuous_ && !this->scan_running_ && !this->pending_start_) {
    // Nothing to do until an external start_scan(); the loop is re-enabled there.
    this->disable_loop();
  }
}

void ZephyrBLETracker::enable_stack_() {
  // zephyr_ble_server enables the stack synchronously in its own setup().
  if (bt_is_ready() || !atomic_cas(&enable_result, ENABLE_NOT_STARTED, ENABLE_RUNNING))
    return;
  ESP_LOGD(TAG, "Enabling Bluetooth");
  k_thread_create(&enable_thread, enable_stack, K_THREAD_STACK_SIZEOF(enable_stack), enable_entry, nullptr, nullptr,
                  nullptr, K_PRIO_PREEMPT(CONFIG_MAIN_THREAD_PRIORITY), 0, K_NO_WAIT);
  k_thread_name_set(&enable_thread, "bt_enable");
}

bool ZephyrBLETracker::stack_ready_() {
  if (bt_is_ready())
    return true;
  const atomic_val_t result = atomic_get(&enable_result);
  // -EALREADY: another component's bt_enable() is in progress; wait for it.
  if (result < 0 && result != -EALREADY && !this->enable_reported_) {
    this->enable_reported_ = true;
    ESP_LOGE(TAG, "Bluetooth enable failed: %d", static_cast<int>(result));
    this->mark_failed(LOG_STR("Bluetooth enable failed"));
  }
  return false;
}

#ifdef USE_OTA_STATE_LISTENER
void ZephyrBLETracker::on_ota_global_state(ota::OTAState state, float progress, uint8_t error,
                                           ota::OTAComponent *comp) {
  if (state == ota::OTA_STARTED) {
    // Set before stop_scan(): its on_scan_end automations run synchronously and
    // may call start_scan(), which must defer instead of resuming the radio.
    this->ota_in_progress_ = true;
    this->scan_continuous_before_ota_ = this->scan_continuous_;
    this->scan_pending_before_ota_ =
        !this->scan_continuous_ && (this->scan_running_ || this->pending_start_ || this->is_in_loop_state());
    this->ota_pausing_ = true;
    this->stop_scan();
    this->ota_pausing_ = false;
  } else if (state == ota::OTA_ERROR || state == ota::OTA_ABORT) {
    this->ota_in_progress_ = false;
    // On success the device reboots, so restore only on a failed/aborted update.
    if (this->scan_continuous_before_ota_) {
      this->scan_continuous_before_ota_ = false;
      this->scan_continuous_ = true;
      this->enable_loop();
    }
    if (this->scan_pending_before_ota_) {
      this->scan_pending_before_ota_ = false;
      this->enable_loop();
    }
  }
}
#endif  // USE_OTA_STATE_LISTENER

void ZephyrBLETracker::loop() {
#ifdef USE_OTA_STATE_LISTENER
  if (this->ota_in_progress_)
    return;
#endif
  const uint32_t now = App.get_loop_component_start_time();
  this->drain_reports_();
  if (this->pending_start_ && this->stack_ready_()) {
    // Latched start, applied once the stack is ready.
    this->pending_start_ = false;
    if (!this->scan_running_)
      this->start_scan_();
  }
  // Deliver held scannable advertisements whose scan response never arrived.
  if (!this->merger_.empty())
    this->merger_.sweep(now);
  if (!this->scan_running_) {
    // Should be scanning but is not: continuous until the start succeeds,
    // one-shot only between start_scan() and a successful controller start.
    if (!this->stack_ready_())
      return;
    if (now - this->last_scan_start_attempt_ >= SCAN_START_RETRY_MS)
      this->start_scan_();
    return;
  }

  if (this->scan_continuous_) {
    // Fire on_scan_end() once per scan_duration_ window (esp32_ble_tracker parity).
    if (now - this->scan_period_start_ >= this->scan_duration_) {
      this->fire_scan_end_();
      this->scan_period_start_ = now;
    }
    return;
  }

  // Non-continuous mode: run for scan_duration_ ms, then stop and fire on_scan_end.
  if (now - this->scan_start_time_ >= this->scan_duration_)
    this->stop_scan_();
}

void ZephyrBLETracker::dump_config() {
  uint8_t mac[MAC_ADDRESS_SIZE];
  this->get_adapter_mac(mac);
  char mac_str[MAC_ADDRESS_PRETTY_BUFFER_SIZE];
  format_mac_addr_upper(mac, mac_str);
  ESP_LOGCONFIG(TAG,
                "Zephyr BLE Tracker:\n"
                "  Bluetooth Ready: %s\n"
                "  Identity Address: %s\n"
                "  Scan Duration: %" PRIu32 " s\n"
                "  Scan Interval: %.0f ms (%" PRIu32 " BLE units)\n"
                "  Scan Window: %.0f ms (%" PRIu32 " BLE units)\n"
                "  Scan Type: %s\n"
                "  Continuous Scanning: %s",
                YESNO(bt_is_ready()), mac_str, this->scan_duration_ / 1000, this->scan_interval_ * BLE_SCAN_UNIT_MS,
                this->scan_interval_, this->scan_window_ * BLE_SCAN_UNIT_MS, this->scan_window_,
                this->scan_active_ ? LOG_STR_LITERAL("ACTIVE") : LOG_STR_LITERAL("PASSIVE"),
                YESNO(this->scan_continuous_));
  this->dispatcher_.dump_child_configs();
}

void ZephyrBLETracker::get_adapter_mac(uint8_t out[MAC_ADDRESS_SIZE]) {
  bt_addr_le_t addrs[CONFIG_BT_ID_MAX];
  size_t count = CONFIG_BT_ID_MAX;
  bt_id_get(addrs, &count);
  if (count == 0) {
    std::memset(out, 0, MAC_ADDRESS_SIZE);
    return;
  }
  // bt_addr_t is LSB first; the contract wants printable (MSB-first) order.
  for (size_t i = 0; i < MAC_ADDRESS_SIZE; i++)
    out[i] = addrs[BT_ID_DEFAULT].a.val[MAC_ADDRESS_SIZE - 1 - i];
}

void ZephyrBLETracker::drain_reports_() {
  ScanReport report;
  while (k_msgq_get(&report_queue, &report, K_NO_WAIT) == 0)
    this->handle_report_(report);
  this->dropped_reports_ += static_cast<uint32_t>(atomic_clear(&dropped_reports));
}

// The host delivers the pair as separate reports; the merger holds a scannable
// advertisement until its response arrives.
void ZephyrBLETracker::handle_report_(const ScanReport &report) {
  if (report.adv_type == ADV_EVENT_TYPE_SCAN_RSP) {
    this->merger_.submit_scan_rsp(report.mac, report.rssi, report.addr_type, report.data, report.data_len);
    return;
  }
  // Only while an active scan runs: nothing sweeps the merger after a stop.
  if (this->scan_running_ && this->scan_active_ &&
      (report.adv_type == ADV_EVENT_TYPE_ADV_IND || report.adv_type == ADV_EVENT_TYPE_ADV_SCAN_IND)) {
    this->merger_.stash_adv(report.mac, report.rssi, report.addr_type, report.data, report.data_len,
                            App.get_loop_component_start_time());
    return;
  }
  this->dispatcher_.dispatch(report.mac, report.rssi, report.addr_type, report.data, report.data_len,
                             /*raw_only=*/false, this->scan_continuous_ ? nullptr : TAG);
}

void ZephyrBLETracker::start_scan() {
  // Mirrors esp32_ble_tracker::start_scan(): caller sets scan_continuous_ via
  // set_scan_continuous() first, then calls start_scan() to begin scanning.
#ifdef USE_OTA_STATE_LISTENER
  if (this->ota_in_progress_) {
    // Defer to the post-OTA resume path, carrying the requested mode.
    if (!this->ota_pausing_) {
      this->scan_continuous_before_ota_ = this->scan_continuous_;
      this->scan_pending_before_ota_ = !this->scan_continuous_;
    }
    return;
  }
#endif
  this->enable_loop();
  if (!this->is_ready() || !this->stack_ready_()) {
    // Pre-setup or stack not ready: latch, loop() applies it.
    this->pending_start_ = true;
    return;
  }
  // A user start jumps the retry floor only while the controller is healthy.
  if (this->last_start_failed_ &&
      App.get_loop_component_start_time() - this->last_scan_start_attempt_ < SCAN_START_RETRY_MS) {
    return;
  }
  this->start_scan_();
}

void ZephyrBLETracker::restart_scan_duration() {
  if (!this->scan_running_)
    return;  // start_scan_() anchors the clock itself on the next real start
  this->scan_start_time_ = App.get_loop_component_start_time();
}

bool ZephyrBLETracker::request_scan_mode(bool active) {
  if (this->scan_active_ == active)
    return true;
  this->scan_active_ = active;
  ESP_LOGV(TAG, "Scan mode %s", active ? "active" : "passive");
  // Restart the controller scan only: the scan logically continues, so no
  // on_scan_end and no period reset. An idle scanner applies it on next start.
  if (this->scan_running_) {
    bt_le_scan_stop();
    if (!this->controller_scan_start_()) {
      this->scan_running_ = false;
      this->fire_scan_end_();
    }
  }
  return true;
}

void ZephyrBLETracker::stop_scan() {
  // Cancel a start latched before setup(); without this an on_boot
  // start_scan/stop_scan pair would still start at the first loop().
  this->pending_start_ = false;
  this->scan_continuous_ = false;
#ifdef USE_OTA_STATE_LISTENER
  if (this->ota_in_progress_ && !this->ota_pausing_) {
    this->scan_pending_before_ota_ = false;
    this->scan_continuous_before_ota_ = false;
  }
#endif
  this->stop_scan_();
  // stop_scan_() early-returns when idle, so park here too - once set up, and
  // re-checked: its synchronous on_scan_end may have restarted the scan.
  if (this->is_ready() && !this->scan_running_ && !this->pending_start_)
    this->disable_loop();
}

// Stamp-and-start for every controller scan attempt: the stamp keeps the
// SCAN_START_RETRY_MS floor covering all callers, not only loop()'s retry.
bool ZephyrBLETracker::controller_scan_start_() {
  this->last_scan_start_attempt_ = App.get_loop_component_start_time();
  bt_le_scan_param param{};
  param.type = this->scan_active_ ? BT_LE_SCAN_TYPE_ACTIVE : BT_LE_SCAN_TYPE_PASSIVE;
  // No duplicate filter: presence and RSSI consumers need every report.
  param.options = BT_LE_SCAN_OPT_NONE;
  param.interval = static_cast<uint16_t>(this->scan_interval_);
  param.window = static_cast<uint16_t>(this->scan_window_);
  const int err = bt_le_scan_start(&param, scan_cb);
  if (err != 0 && !this->last_start_failed_)
    ESP_LOGW(TAG, "Scan start failed: %d", err);
  this->last_start_failed_ = err != 0;
  return err == 0;
}

void ZephyrBLETracker::start_scan_() {
  if (this->scan_running_)
    return;
  if (!this->controller_scan_start_())
    return;
  this->scan_running_ = true;
  ESP_LOGD(TAG, "Scan started (%s, window=%.0fms, interval=%.0fms)",
           this->scan_active_ ? LOG_STR_LITERAL("active") : LOG_STR_LITERAL("passive"),
           this->scan_window_ * BLE_SCAN_UNIT_MS, this->scan_interval_ * BLE_SCAN_UNIT_MS);
  // Anchor the period to the scan, not to boot.
  this->scan_period_start_ = App.get_loop_component_start_time();
  this->scan_start_time_ = this->scan_period_start_;
}

void ZephyrBLETracker::stop_scan_() {
  if (!this->scan_running_)
    return;
  bt_le_scan_stop();
  // Reports already queued belong to this scan; deliver them before its end.
  this->drain_reports_();
  this->scan_running_ = false;
  ESP_LOGD(TAG, "Scan stopped");
  this->fire_scan_end_();
  this->scan_period_start_ = App.get_loop_component_start_time();
  // on_scan_end runs synchronously and may restart the scan; re-check before parking.
  if (!this->scan_continuous_ && !this->scan_running_ && !this->pending_start_)
    this->disable_loop();
}

void ZephyrBLETracker::fire_scan_end_() {
  // Deliver held advertisements whose scan response never came BEFORE on_scan_end fires.
  this->merger_.flush();
  if (this->dropped_reports_ != 0) {
    ESP_LOGW(TAG, "%" PRIu32 " advertising reports dropped (queue full)", this->dropped_reports_);
    this->dropped_reports_ = 0;
  }
  this->dispatcher_.on_scan_end();
}

}  // namespace esphome::zephyr_ble_tracker

#endif  // USE_ZEPHYR
