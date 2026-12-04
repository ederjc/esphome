#pragma once

#ifdef USE_ZEPHYR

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
  }
  bool scan_continuous() const { return this->scan_continuous_; }
  bool configured_continuous() const { return this->configured_continuous_; }

  // ---- Public scan control ----
  // Mirrors esp32_ble_tracker: set_scan_continuous() + start_scan() / stop_scan().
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
  bool scan_running() { return this->scan_running_; }
  bool scan_active() { return this->scan_active_; }
  bool request_scan_mode(bool active);

 protected:
  void start_scan_();
  bool controller_scan_start_();
  void stop_scan_();
  void fire_scan_end_();
  // Moves every queued report onto the main loop's merger/dispatcher.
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
  // Bit-packed; scan_continuous_ stays a plain bool because the merger binds its address.
  bool scan_running_ : 1 {false};
  bool pending_start_ : 1 {false};      // start_scan() latched before setup() or while the stack is not ready
  bool last_start_failed_ : 1 {false};  // last controller start failed; gates the public start_scan() floor
  bool scan_active_ : 1 {true};
  bool configured_continuous_ : 1 {true};  // YAML scan_parameters.continuous; runtime stop_scan() must not lose it
  bool enable_reported_ : 1 {false};       // a failed bt_enable() has been logged
  bool scan_continuous_{true};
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

#endif  // USE_ZEPHYR
