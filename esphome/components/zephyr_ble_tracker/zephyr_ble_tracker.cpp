// Guarded by the tracker's own define, not USE_ZEPHYR: the host C++ unit tests
// build this state machine against a fake bt_host.
#ifdef USE_ZEPHYR_BLE_TRACKER

#include "zephyr_ble_tracker.h"

#include <cerrno>
#include <cinttypes>
#include <cstring>

#include "esphome/core/application.h"
#include "esphome/core/log.h"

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

namespace {

// Marks consumer dispatch for its lifetime; restores the outer state, so it nests.
class DispatchScope {
 public:
  explicit DispatchScope(bool &dispatching) : dispatching_(dispatching), outer_(dispatching) { dispatching = true; }
  ~DispatchScope() { this->dispatching_ = this->outer_; }
  DispatchScope(const DispatchScope &) = delete;
  DispatchScope &operator=(const DispatchScope &) = delete;

 private:
  bool &dispatching_;
  bool outer_;
};

}  // namespace

void ZephyrBLETracker::setup() {
  // Merged (and unmerged) frames go to the shared dispatcher; scan_continuous_
  // is read at each delivery to decide unclaimed-device logging.
  this->merger_.bind(&this->dispatcher_, &this->scan_continuous_, TAG);
#ifdef USE_OTA_STATE_LISTENER
  ota::get_global_ota_callback()->add_global_state_listener(this);
#endif
  this->enable_stack_();
  // An on_boot start_scan runs before setup() and has set scan_requested_.
  this->park_if_idle_();
}

void ZephyrBLETracker::enable_stack_() {
  if (bt_host::is_ready() || bt_host::enable_result() != bt_host::ENABLE_PENDING)
    return;
  ESP_LOGD(TAG, "Enabling Bluetooth");
  bt_host::start_enable();
}

bool ZephyrBLETracker::stack_ready_() {
  if (bt_host::is_ready())
    return true;
  const int result = bt_host::enable_result();
  // -EALREADY: another component's bt_enable() is in progress; wait for it.
  if (result < 0 && result != -EALREADY && !this->enable_reported_) {
    this->enable_reported_ = true;
    ESP_LOGE(TAG, "Bluetooth enable failed: %d", result);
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
    this->scan_pending_before_ota_ = !this->scan_continuous_ && this->scan_requested_;
    this->ota_pausing_ = true;
    this->stop_scan();
    this->ota_pausing_ = false;
  } else if (state == ota::OTA_ERROR || state == ota::OTA_ABORT) {
    this->ota_in_progress_ = false;
    // On success the device reboots, so restore only on a failed/aborted update.
    if (this->scan_continuous_before_ota_) {
      this->scan_continuous_before_ota_ = false;
      this->scan_continuous_ = true;
      this->scan_requested_ = true;
      this->enable_loop();
    }
    if (this->scan_pending_before_ota_) {
      this->scan_pending_before_ota_ = false;
      this->scan_requested_ = true;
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
  // Requests raised by a dispatch outside loop(), e.g. the merger flush at a scan end.
  this->apply_deferred_();
  this->drain_reports_();
  // Deliver held scannable advertisements whose scan response never arrived.
  if (!this->merger_.empty()) {
    DispatchScope scope(this->dispatching_);
    this->merger_.sweep(now);
  }
  this->apply_deferred_();

  if (!this->scan_running_) {
    // Act on intent, not on the loop being enabled: a stop requested by an
    // automation in this pass has disabled the loop, but this pass still runs.
    if (!this->scan_requested_) {
      this->park_if_idle_();
      return;
    }
    if (!this->stack_ready_())
      return;
    if (this->pending_start_) {
      // Latched start, applied once the stack is ready.
      this->pending_start_ = false;
      this->start_scan_();
      return;
    }
    if (now - this->last_scan_start_attempt_ >= SCAN_START_RETRY_MS)
      this->start_scan_();
    return;
  }

  if (this->scan_continuous_) {
    // Fire on_scan_end() once per scan_duration_ window (esp32_ble_tracker parity).
    if (now - this->scan_period_start_ >= this->scan_duration_) {
      this->fire_scan_end_();
      // A stop requested by on_scan_end ends this period without a second on_scan_end.
      this->apply_deferred_();
      if (this->scan_running_)
        this->begin_scan_period_();
    }
    return;
  }

  // Non-continuous mode: run for scan_duration_ ms, then stop and fire on_scan_end.
  if (now - this->scan_start_time_ >= this->scan_duration_) {
    // Before the stop: its on_scan_end may request the next one-shot.
    this->scan_requested_ = false;
    this->stop_scan_();
    this->apply_deferred_();
  }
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
                YESNO(bt_host::is_ready()), mac_str, this->scan_duration_ / 1000,
                this->scan_interval_ * BLE_SCAN_UNIT_MS, this->scan_interval_, this->scan_window_ * BLE_SCAN_UNIT_MS,
                this->scan_window_, this->scan_active_ ? LOG_STR_LITERAL("ACTIVE") : LOG_STR_LITERAL("PASSIVE"),
                YESNO(this->scan_continuous_));
  this->dispatcher_.dump_child_configs();
}

void ZephyrBLETracker::get_adapter_mac(uint8_t out[MAC_ADDRESS_SIZE]) {
  uint8_t lsb_first[MAC_ADDRESS_SIZE];
  if (!bt_host::identity_address(lsb_first)) {
    std::memset(out, 0, MAC_ADDRESS_SIZE);
    return;
  }
  // bt_addr_t is LSB first; the contract wants printable (MSB-first) order.
  for (size_t i = 0; i < MAC_ADDRESS_SIZE; i++)
    out[i] = lsb_first[MAC_ADDRESS_SIZE - 1 - i];
}

void ZephyrBLETracker::drain_reports_() {
  this->dropped_reports_ += bt_host::take_dropped();
  if (!this->scan_running_) {
    // Stragglers the RX thread queued while the scan was being stopped.
    bt_host::discard_reports();
    return;
  }
  DispatchScope scope(this->dispatching_);
  ScanReport report;
  // Bounded, so a busy RF environment cannot hold the main loop; intent is
  // re-checked after every report, as its automations may have stopped the scan.
  for (uint32_t delivered = 0; delivered < REPORTS_PER_LOOP && !this->deferred_stop_; delivered++) {
    if (!bt_host::pop_report(report))
      return;
    this->handle_report_(report);
  }
  // Left reports behind: no new empty to non-empty edge will wake the loop.
  if (!this->deferred_stop_ && bt_host::reports_pending())
    bt_host::request_loop_pass();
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

void ZephyrBLETracker::apply_deferred_() {
  // Snapshot: requests raised by the on_scan_end of the stop below are applied
  // by the next call, never from inside it, so automations cannot recurse.
  const bool stop = this->deferred_stop_;
  const bool start = this->deferred_start_;
  this->deferred_stop_ = false;
  this->deferred_start_ = false;
  if (stop) {
    this->stop_scan_();
    // Its on_scan_end may have requested a newer stop, which the stop above
    // already satisfies and which supersedes the saved restart.
    if (!this->scan_running_)
      this->deferred_stop_ = false;
  }
  if (start && this->scan_requested_)
    this->start_scan();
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
  this->scan_requested_ = true;
  this->enable_loop();
  if (this->dispatching_) {
    // After a stop requested earlier in the same dispatch, this restarts.
    this->deferred_start_ = true;
    return;
  }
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
  if (!this->scan_running_) {
    // An idle scanner applies it on its next start.
    ESP_LOGV(TAG, "Scan mode %s", active ? "active" : "passive");
    this->scan_active_ = active;
    return true;
  }
  if (this->dispatching_) {
    // Restarting the controller here could end the scan, and with it re-enter
    // the dispatch this call came from. Refused: the result must be real.
    ESP_LOGW(TAG, "Scan mode cannot change while delivering scan results");
    return false;
  }
  ESP_LOGV(TAG, "Scan mode %s", active ? "active" : "passive");
  // Restart the controller scan only: the scan logically continues, so no
  // on_scan_end and no period reset. The mode is committed only once the
  // controller runs in it.
  const int stop_err = bt_host::scan_stop();
  if (stop_err == 0) {
    this->scan_active_ = active;
    if (this->controller_scan_start_())
      return true;
    this->scan_active_ = !active;
  } else {
    ESP_LOGW(TAG, "Scan stop failed: %d", stop_err);
  }
  // The controller is not scanning after a failed start, and the host has
  // dropped the scan callback in a stop that failed at the HCI level. Recover
  // to stopped in the previous mode; loop() restarts it while the scan is still requested.
  ESP_LOGW(TAG, "Switching to %s scanning failed", active ? "active" : "passive");
  this->scan_stopped_();
  return false;
}

void ZephyrBLETracker::stop_scan() {
  // Cancel a start latched before setup(); without this an on_boot
  // start_scan/stop_scan pair would still start at the first loop().
  this->pending_start_ = false;
  // A stop overrides a restart requested earlier in the same dispatch.
  this->deferred_start_ = false;
  this->scan_continuous_ = false;
  this->scan_requested_ = false;
#ifdef USE_OTA_STATE_LISTENER
  if (this->ota_in_progress_ && !this->ota_pausing_) {
    this->scan_pending_before_ota_ = false;
    this->scan_continuous_before_ota_ = false;
  }
#endif
  if (this->dispatching_) {
    // Stopping inside the dispatch would end the scan, and fire on_scan_end,
    // underneath it. The drain stops after this report; loop() stops the
    // controller. scan_running() already reports false.
    this->deferred_stop_ = true;
    this->enable_loop();
    return;
  }
  this->stop_scan_();
  // stop_scan_() early-returns when idle, so park here too - once set up.
  this->park_if_idle_();
}

// Stamp-and-start for every controller scan attempt: the stamp keeps the
// SCAN_START_RETRY_MS floor covering all callers, not only loop()'s retry.
bool ZephyrBLETracker::controller_scan_start_() {
  this->last_scan_start_attempt_ = App.get_loop_component_start_time();
  const int err = bt_host::scan_start(this->scan_active_, static_cast<uint16_t>(this->scan_interval_),
                                      static_cast<uint16_t>(this->scan_window_));
  if (err != 0 && !this->last_start_failed_) {
    ESP_LOGW(TAG, "Scan start failed: %d", err);
  }
  this->last_start_failed_ = err != 0;
  return err == 0;
}

void ZephyrBLETracker::start_scan_() {
  if (this->scan_running_)
    return;
  if (!this->controller_scan_start_())
    return;
  this->scan_running_ = true;
  this->pending_start_ = false;
  // Whoever started it, a running scan needs loop() to drain its reports.
  this->enable_loop();
  ESP_LOGD(TAG, "Scan started (%s, window=%.0fms, interval=%.0fms)",
           this->scan_active_ ? LOG_STR_LITERAL("active") : LOG_STR_LITERAL("passive"),
           this->scan_window_ * BLE_SCAN_UNIT_MS, this->scan_interval_ * BLE_SCAN_UNIT_MS);
  // Anchor the period to the scan, not to boot.
  this->begin_scan_period_();
  this->scan_start_time_ = this->scan_period_start_;
}

void ZephyrBLETracker::begin_scan_period_() {
  this->scan_period_start_ = App.get_loop_component_start_time();
  this->scan_end_fired_ = false;
}

void ZephyrBLETracker::stop_scan_() {
  if (!this->scan_running_)
    return;
  const int err = bt_host::scan_stop();
  if (err != 0) {
    ESP_LOGW(TAG, "Scan stop failed: %d", err);
  }
  this->scan_stopped_();
}

void ZephyrBLETracker::scan_stopped_() {
  this->scan_running_ = false;
  // Queued reports would be delivered after on_scan_end, or into the next scan.
  bt_host::discard_reports();
  ESP_LOGD(TAG, "Scan stopped");
  // Not twice for one period: a stop requested by on_scan_end ends the period it was delivered for.
  if (!this->scan_end_fired_)
    this->fire_scan_end_();
  // Its automations' scan control is deferred: this keeps the loop for it.
  this->park_if_idle_();
}

void ZephyrBLETracker::park_if_idle_() {
  if (this->is_ready() && !this->scan_running_ && !this->scan_requested_ && !this->has_deferred_())
    this->disable_loop();
}

void ZephyrBLETracker::fire_scan_end_() {
  this->scan_end_fired_ = true;
  // Scan control from on_scan_end (and the flush) is deferred like from on_ble_advertise:
  // a synchronous stop would fire on_scan_end again from inside it.
  DispatchScope scope(this->dispatching_);
  // Deliver held advertisements whose scan response never came BEFORE on_scan_end fires.
  if (!this->merger_.empty())
    this->merger_.flush();
  if (this->dropped_reports_ != 0) {
    ESP_LOGW(TAG, "%" PRIu32 " advertising reports dropped (queue full)", this->dropped_reports_);
    this->dropped_reports_ = 0;
  }
  this->dispatcher_.on_scan_end();
}

}  // namespace esphome::zephyr_ble_tracker

#endif  // USE_ZEPHYR_BLE_TRACKER
