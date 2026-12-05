#include "esphome/components/infineon_bgt60tr13c/range_processing.h"

#include <algorithm>
#include <cassert>
#include <cmath>
#include <cstdint>
#include <vector>

using esphome::infineon_bgt60tr13c::RangeProcessor;
using esphome::infineon_bgt60tr13c::RangeProcessorStorage;

static constexpr size_t SAMPLES_PER_CHIRP = 128;
static constexpr size_t CHIRPS = 16;
static constexpr float BIN_SPACING_M = 0.344095f;
static constexpr float PI2 = 6.2831853071795864769f;

static std::vector<uint16_t> make_frame(bool moving_target, float target_bin = 20.0f, float amplitude = 40.0f) {
  std::vector<uint16_t> samples;
  samples.reserve(SAMPLES_PER_CHIRP * CHIRPS);
  for (size_t chirp = 0; chirp < CHIRPS; chirp++) {
    const float phase = moving_target ? static_cast<float>(chirp) * 0.35f : 0.0f;
    for (size_t sample = 0; sample < SAMPLES_PER_CHIRP; sample++) {
      const float index = static_cast<float>(sample);
      const float clutter = 900.0f * std::cos(PI2 * 8.0f * index / SAMPLES_PER_CHIRP);
      const float target = amplitude * std::cos(PI2 * target_bin * index / SAMPLES_PER_CHIRP + phase);
      samples.push_back(static_cast<uint16_t>(2048.0f + clutter + (moving_target ? target : 0.0f)));
    }
  }
  return samples;
}

static void add_in_chunks(RangeProcessor &processor, const std::vector<uint16_t> &samples) {
  size_t offset = 0;
  while (offset < samples.size()) {
    const size_t count = std::min<size_t>(37, samples.size() - offset);
    processor.add(samples.data() + offset, count);
    offset += count;
  }
}

static void test_static_reflections_do_not_report_motion() {
  RangeProcessorStorage<SAMPLES_PER_CHIRP> storage;
  auto &processor = *storage.get();
  assert(processor.configure(SAMPLES_PER_CHIRP, CHIRPS, 1, BIN_SPACING_M, 3, 29, 5.0f));
  const auto samples = make_frame(false);
  add_in_chunks(processor, samples);
  assert(processor.finish());
  assert(!processor.detection().detected);
  assert(std::isnan(processor.detection().distance_m));
}

static void test_motion_reports_expected_range_bin() {
  RangeProcessorStorage<SAMPLES_PER_CHIRP> storage;
  auto &processor = *storage.get();
  assert(processor.configure(SAMPLES_PER_CHIRP, CHIRPS, 1, BIN_SPACING_M, 20, 20, 5.0f));
  const auto samples = make_frame(true);
  add_in_chunks(processor, samples);
  assert(processor.finish());
  assert(processor.detection().detected);
  assert(processor.detection().motion_amplitude > 5.0f);
  const float expected = 20.0f * BIN_SPACING_M;
  assert(std::fabs(processor.detection().distance_m - expected) < 0.01f);
}

static void test_invalid_geometry_and_incomplete_frame_are_rejected() {
  RangeProcessorStorage<SAMPLES_PER_CHIRP> storage;
  auto &processor = *storage.get();
  assert(!processor.configure(127, CHIRPS, 1, BIN_SPACING_M, 3, 29, 5.0f));
  assert(!processor.configure(SAMPLES_PER_CHIRP, CHIRPS, 2, BIN_SPACING_M, 3, 29, 5.0f));
  assert(!processor.configure(SAMPLES_PER_CHIRP, CHIRPS, 1, BIN_SPACING_M, 0, 29, 5.0f));
  assert(!processor.configure(SAMPLES_PER_CHIRP, CHIRPS, 1, BIN_SPACING_M, 3, 64, 5.0f));
  assert(processor.configure(SAMPLES_PER_CHIRP, CHIRPS, 1, BIN_SPACING_M, 3, 29, 5.0f));
  const auto samples = make_frame(true);
  processor.add(samples.data(), samples.size() - 1);
  assert(!processor.finish());
}

static void test_nominal_two_and_four_meter_targets_with_static_clutter() {
  for (const auto &target : {std::pair{6.0f, 2.06457f}, std::pair{12.0f, 4.12914f}}) {
    RangeProcessorStorage<SAMPLES_PER_CHIRP> storage;
    auto &processor = *storage.get();
    assert(processor.configure(SAMPLES_PER_CHIRP, CHIRPS, 1, BIN_SPACING_M, 3, 17, 20.0f));
    add_in_chunks(processor, make_frame(true, target.first, 160.0f));
    assert(processor.finish());
    assert(processor.detection().detected);
    assert(std::fabs(processor.detection().distance_m - target.second) < 0.001f);
  }
}

int main() {
  test_static_reflections_do_not_report_motion();
  test_motion_reports_expected_range_bin();
  test_invalid_geometry_and_incomplete_frame_are_rejected();
  test_nominal_two_and_four_meter_targets_with_static_clutter();
}
