#pragma once

// Guarded by the tracker's own define, not USE_ZEPHYR: the host C++ unit tests
// build this state machine against a fake bt_host.
#ifdef USE_ZEPHYR_BLE_TRACKER

#include "bt_host.h"
#include "esphome/components/ble_device_base/ble_device.h"
#include "esphome/components/ble_device_base/ble_hub.h"
#include "esphome/components/ble_device_base/scan_response_merger.h"
#include "esphome/core/component.h"
#include "esphome/core/helpers.h"

#include <cstdint>

#ifdef USE_OTA_STATE_LISTENER
#include "esphome/components/ota/ota_backend.h"
#endif

namespace esphome::zephyr_ble_tracker {

class ZephyrBLETracker : public Component
#ifdef USE_OTA_STATE_LISTENER
    ,
                         public ota::OTAGlobalStateListener
#endif
{
 public:
  // ---- ESPHome Component ----
  void setup() override;
  void loop() override;
  void dump_config() override;
  float get_setup_priority() const override { return setup_priority::AFTER_WIFI; }

#ifdef USE_OTA_STATE_LISTENER
  // Pause scanning while an OTA update runs: on a Wi-Fi + Bluetooth combo chip
  // the scan competes with the download for the radio. Mirrors esp32_ble_tracker.
  void on_ota_global_state(ota::OTAState state, float progress, uint8_t error, ota::OTAComponent *comp) override;
#endif

  // ---- YAML configuration setters ----
  void set_scan_interval(uint32_t scan_interval) { this->scan_interval_ = scan_interval; }
  void set_scan_window(uint32_t scan_window) { this->scan_window_ = scan_window; }
  void set_scan_duration(uint32_t scan_duration) { this->scan_duration_ = scan_duration; }
  void set_scan_active(bool scan_active) { this->scan_active_ = scan_active; }
  void set_scan_continuous(bool scan_continuous) { this->scan_continuous_ = scan_continuous; }
  void set_configured_continuous(bool scan_continuous) {
    this->configured_continuous_ = scan_continuous;
    this->scan_continuous_ = scan_continuous;
    this->scan_requested_ = scan_continuous;
  }
  bool scan_continuous() const { return this->scan_continuous_; }
  bool configured_continuous() const { return this->configured_continuous_; }

  // ---- Public scan control ----
  // Mirrors esp32_ble_tracker: set_scan_continuous() + start_scan() / stop_scan().
  // Called while scan results are delivered (on_ble_advertise, other
  // consumers, on_scan_end), start/stop requests take effect on the scan
  // intent at once and on the controller right after that delivery returns.
  void start_scan();
  void stop_scan();
  // Re-anchors the one-shot duration clock only (bk72xx parity); no-op while idle.
  void restart_scan_duration();

  // ---- ble_device_base::BLEHub contract ----
  void register_listener(ble_device_base::ESPBTDeviceListener *listener) {
    this->dispatcher_.register_listener(listener);
  }
  void set_raw_advertisement_callback(ble_device_base::RawAdvertisementCallback callback) {
    this->dispatcher_.set_raw_advertisement_callback(callback);
  }
  static constexpr ble_device_base::HubCapabilities get_capabilities() {
    // Scan responses arrive as separate reports and are merged before
    // delivery (Bluedroid semantics). No GATT client on this tracker.
    return {.active_scan = true, .merges_scan_response = true, .gatt = false, .scan_mode_switch = true};
  }
  // The identity address, MSB first; all zeros until the stack is ready.
  void get_adapter_mac(uint8_t out[MAC_ADDRESS_SIZE]);
  // False as soon as a stop is requested, even one still deferred, so a start
  // requested after it (ble_device_base::start_scan()) restarts the scan.
  bool scan_running() { return this->scan_running_ && !this->deferred_stop_; }
  bool scan_active() { return this->scan_active_; }
  // Synchronous: false while results are delivered to a running scan, as the
  // controller restart cannot happen there.
  bool request_scan_mode(bool active);

  /// Reports delivered per loop() pass; the loop asks for another pass while
  /// more are queued, so Wi-Fi, API and timers run in between.
  static constexpr uint32_t REPORTS_PER_LOOP = 8;

 protected:
  void start_scan_();
  bool controller_scan_start_();
  // Stops the controller scan, then ends the scan period as scan_stopped_().
  void stop_scan_();
  // Marks the controller scan stopped: drops queued reports, fires on_scan_end, parks if idle.
  void scan_stopped_();
  // Fires on_scan_end once for the current period; scan control from it is deferred.
  void fire_scan_end_();
  // Starts a new on_scan_end period.
  void begin_scan_period_();
  // Disables loop() when nothing is scanning, requested or deferred.
  void park_if_idle_();
  bool has_deferred_() const { return this->deferred_stop_ || this->deferred_start_; }
  // Applies scan control requested during a dispatch: stop, then start.
  void apply_deferred_();
  // Delivers up to REPORTS_PER_LOOP queued reports to the merger/dispatcher.
  void drain_reports_();
  void handle_report_(const ScanReport &report);
  // Starts (once) the thread that runs the blocking bt_enable().
  void enable_stack_();
  // bt_is_ready(), plus a one-time log of a failed enable.
  bool stack_ready_();

  // Defaults: 30 % duty cycle (interval 100 ms / window 30 ms), in 0.625 ms
  // BLE units, as rp2_ble_tracker and bk72xx_ble_tracker.
  uint32_t scan_interval_{160};  // 160 × 0.625 ms = 100 ms
  uint32_t scan_window_{48};     // 48 × 0.625 ms = 30 ms
  uint32_t scan_duration_{300000};
  uint32_t last_scan_start_attempt_{0};  // loop time of last start attempt; rate-limits retries
  uint32_t scan_period_start_{0};        // continuous-mode on_scan_end period clock
  uint32_t scan_start_time_{0};          // one-shot duration clock
  uint32_t dropped_reports_{0};          // reports lost to a full queue in this scan period
  // Bit-packed; scan_continuous_ and dispatching_ stay plain bools because their address is taken.
  bool scan_running_ : 1 {false};  // controller state: a bt_le_scan_start() succeeded and was not stopped
  // Intent: scanning is wanted (continuous, or a one-shot not yet finished),
  // whatever the controller is doing. loop() only (re)starts the controller while set.
  bool scan_requested_ : 1 {true};
  bool pending_start_ : 1 {false};      // start_scan() latched before setup() or while the stack is not ready
  bool last_start_failed_ : 1 {false};  // last controller start failed; gates the public start_scan() floor
  bool scan_active_ : 1 {true};
  bool configured_continuous_ : 1 {true};  // YAML scan_parameters.continuous; runtime stop_scan() must not lose it
  bool enable_reported_ : 1 {false};       // a failed bt_enable() has been logged
  // Controller work requested while dispatching_, applied by apply_deferred_().
  bool deferred_stop_ : 1 {false};
  bool deferred_start_ : 1 {false};
  bool scan_end_fired_ : 1 {false};  // on_scan_end already fired for the current period
  bool scan_continuous_{true};
  // Set while advertisements are delivered to consumers, whose automations may call back into scan control.
  bool dispatching_{false};
#ifdef USE_OTA_STATE_LISTENER
  // Resume intent for a failed/aborted OTA (rp2_ble_tracker semantics).
  bool scan_continuous_before_ota_ : 1 {false};
  bool scan_pending_before_ota_ : 1 {false};
  bool ota_in_progress_ : 1 {false};
  bool ota_pausing_ : 1 {false};
#endif

  // Shared merge + dispatch (ble_device_base), all on the main loop.
  ble_device_base::ScanResponseMerger merger_;
  ble_device_base::AdvDispatcher dispatcher_;
};

}  // namespace esphome::zephyr_ble_tracker

#endif  // USE_ZEPHYR_BLE_TRACKER
