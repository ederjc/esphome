#pragma once

#include "esphome/components/infineon_bgt60tr13c/infineon_bgt60tr13c.h"

namespace esphome::radar_selftest {

// Never calls the hardware setup/update/loop methods of the production component.
class RadarSelfTest : public infineon_bgt60tr13c::BGT60TR13C {
 public:
  void setup() override;
  void loop() override;
  void update() override {}
  void dump_config() override {}

 protected:
  bool feed_(bool moving, unsigned bin);
  bool check_(const char *stage, bool presence, float distance);
  void fail_test_(const char *reason);
  infineon_bgt60tr13c::RangeProcessorStorage<128> storage_;
  uint32_t last_detection_ms_{0};
  uint32_t off_ms_{0};
  uint32_t quiet_start_ms_{0};
  uint32_t quiet_feed_ms_{0};
  unsigned trial_{0};
  unsigned stage_{0};
  bool started_{false};
  bool finished_{false};
};

}  // namespace esphome::radar_selftest
