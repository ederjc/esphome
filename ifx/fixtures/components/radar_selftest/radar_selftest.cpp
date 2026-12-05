#include "radar_selftest.h"
#include "esphome/core/log.h"

#include <array>
#include <cinttypes>
#include <cmath>

namespace esphome::radar_selftest {

static constexpr const char *TAG = "radar_selftest";
static constexpr float BIN_SPACING = 0.344095f;
static constexpr uint32_t TIMEOUT_MS = 5000;

void RadarSelfTest::setup() {
  ESP_LOGI(TAG, "BOOT radar synthetic processing v1");
  this->set_update_interval(SCHEDULER_DONT_RUN);
  this->set_range_parameters(this->storage_.get(), BIN_SPACING, 3, 17, 20.0f, TIMEOUT_MS);
  if (!this->storage_.get()->configure(128, 16, 1, BIN_SPACING, 3, 17, 20.0f)) {
    this->fail_test_("geometry");
    return;
  }
  this->presence_sensor_->set_trigger_on_initial_state(true);
  this->presence_sensor_->add_on_state_callback([this](bool value) {
    if (!value)
      this->off_ms_ = millis();
    ESP_LOGI(TAG, "PUB t_ms=%" PRIu32 " entity=presence value=%u", millis(), unsigned(value));
  });
  this->distance_sensor_->add_on_state_callback(
      [](float value) { ESP_LOGI(TAG, "PUB t_ms=%" PRIu32 " entity=distance value=%.5f", millis(), value); });
}

bool RadarSelfTest::feed_(bool moving, unsigned bin) {
  auto *processor = this->storage_.get();
  processor->begin();
  std::array<uint16_t, 128> chirp;
  for (unsigned c = 0; c < 16; c++) {
    const float phase = moving ? c * 0.35f : 0.0f;
    for (unsigned i = 0; i < chirp.size(); i++) {
      const float angle = 6.2831853071795864769f * i / chirp.size();
      chirp[i] = static_cast<uint16_t>(2048.0f + 900.0f * std::cos(8 * angle) + 160.0f * std::cos(bin * angle + phase));
    }
    processor->add(chirp.data(), chirp.size());
  }
  if (!processor->finish()) {
    this->fail_test_("incomplete_frame");
    return false;
  }
  if (moving)
    this->last_detection_ms_ = millis();
  this->publish_range_state_();
  return true;
}

void RadarSelfTest::fail_test_(const char *reason) {
  ESP_LOGE(TAG, "FAIL trial=%u reason=%s", this->trial_, reason);
  this->finished_ = true;
  this->mark_failed();
}

bool RadarSelfTest::check_(const char *stage, bool presence, float distance) {
  const float actual = this->distance_sensor_->get_raw_state();
  if (!this->presence_sensor_->has_state() || this->presence_sensor_->state != presence ||
      (std::isnan(distance) ? !std::isnan(actual) : !std::isfinite(actual) || std::fabs(actual - distance) > 0.001f)) {
    this->fail_test_(stage);
    return false;
  }
  ESP_LOGI(TAG, "CHECK trial=%u stage=%s t_ms=%" PRIu32 " presence=%u distance=%.5f", this->trial_, stage, millis(),
           unsigned(this->presence_sensor_->state), actual);
  return true;
}

void RadarSelfTest::loop() {
  if (this->finished_)
    return;
  if (!this->started_) {
    this->started_ = true;
    if (!this->feed_(false, 6) || !this->check_("initial", false, NAN))
      return;
    this->trial_ = 1;
  }
  const unsigned bin = this->trial_ <= 3 ? 6 : 12;
  const float expected = this->trial_ <= 3 ? 2.06457f : 4.12914f;
  const uint32_t now = millis();
  if (this->stage_ == 0) {
    if (!this->feed_(true, bin) || !this->check_("motion", true, expected))
      return;
    this->stage_ = 1;
  } else if (this->stage_ == 1 && now - this->last_detection_ms_ >= 1000) {
    if (!this->feed_(true, bin) || !this->check_("renew", true, expected))
      return;
    this->stage_ = 2;
  } else if (this->stage_ == 2 && now - this->last_detection_ms_ >= 4500) {
    if (!this->feed_(false, bin) || !this->check_("held", true, expected))
      return;
    this->stage_ = 3;
  } else if (this->stage_ == 3) {
    if (this->presence_sensor_->state) {
      if (now - this->last_detection_ms_ > TIMEOUT_MS + 1000)
        this->fail_test_("expiry_missing");
      return;
    }
    const uint32_t elapsed = this->off_ms_ - this->last_detection_ms_;
    if (elapsed < TIMEOUT_MS || elapsed > TIMEOUT_MS + 1000) {
      this->fail_test_("expiry_timing");
      return;
    }
    if (!this->check_("expired", false, NAN))
      return;
    ESP_LOGI(TAG, "EXPIRE trial=%u elapsed_ms=%" PRIu32, this->trial_, elapsed);
    if (this->trial_++ < 6) {
      this->stage_ = 0;
    } else {
      this->stage_ = 4;
      this->quiet_start_ms_ = now;
      this->quiet_feed_ms_ = now;
    }
  } else if (this->stage_ == 4) {
    if (now - this->quiet_feed_ms_ >= 1000) {
      this->quiet_feed_ms_ = now;
      if (!this->feed_(false, 12) || !this->check_("quiet", false, NAN))
        return;
    }
    if (now - this->quiet_start_ms_ >= 30000) {
      ESP_LOGI(TAG, "COMPLETE trials=6 quiet_ms=%" PRIu32, now - this->quiet_start_ms_);
      this->finished_ = true;
    }
  }
}

}  // namespace esphome::radar_selftest
