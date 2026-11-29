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
static constexpr float SAMPLE_RATE_HZ = 2352941.0f;
static constexpr float CHIRP_SLOPE_HZ_S = 8007812500000.0f;
static constexpr float PI2 = 6.2831853071795864769f;

static std::vector<uint16_t> make_frame(bool moving_target) {
  std::vector<uint16_t> samples;
  samples.reserve(SAMPLES_PER_CHIRP * CHIRPS);
  for (size_t chirp = 0; chirp < CHIRPS; chirp++) {
    const float phase = moving_target ? static_cast<float>(chirp) * 0.35f : 0.0f;
    for (size_t sample = 0; sample < SAMPLES_PER_CHIRP; sample++) {
      const float index = static_cast<float>(sample);
      const float clutter = 900.0f * std::cos(PI2 * 8.0f * index / SAMPLES_PER_CHIRP);
      const float target = 40.0f * std::cos(PI2 * 20.0f * index / SAMPLES_PER_CHIRP + phase);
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
  assert(processor.configure(SAMPLES_PER_CHIRP, CHIRPS, 1, SAMPLE_RATE_HZ, CHIRP_SLOPE_HZ_S, 1.0f, 10.0f, 5.0f));
  const auto samples = make_frame(false);
  add_in_chunks(processor, samples);
  assert(processor.finish());
  assert(!processor.detection().detected);
  assert(std::isnan(processor.detection().distance_m));
}

static void test_motion_reports_expected_range_bin() {
  RangeProcessorStorage<SAMPLES_PER_CHIRP> storage;
  auto &processor = *storage.get();
  assert(processor.configure(SAMPLES_PER_CHIRP, CHIRPS, 1, SAMPLE_RATE_HZ, CHIRP_SLOPE_HZ_S, 1.0f, 10.0f, 5.0f));
  const auto samples = make_frame(true);
  add_in_chunks(processor, samples);
  assert(processor.finish());
  assert(processor.detection().detected);
  assert(processor.detection().motion_amplitude > 5.0f);
  const float expected =
      20.0f * 299792458.0f * SAMPLE_RATE_HZ / (2.0f * CHIRP_SLOPE_HZ_S * static_cast<float>(SAMPLES_PER_CHIRP));
  assert(std::fabs(processor.detection().distance_m - expected) < 0.01f);
}

static void test_invalid_geometry_and_incomplete_frame_are_rejected() {
  RangeProcessorStorage<SAMPLES_PER_CHIRP> storage;
  auto &processor = *storage.get();
  assert(!processor.configure(127, CHIRPS, 1, SAMPLE_RATE_HZ, CHIRP_SLOPE_HZ_S, 1.0f, 10.0f, 5.0f));
  assert(!processor.configure(SAMPLES_PER_CHIRP, CHIRPS, 2, SAMPLE_RATE_HZ, CHIRP_SLOPE_HZ_S, 1.0f, 10.0f, 5.0f));
  assert(processor.configure(SAMPLES_PER_CHIRP, CHIRPS, 1, SAMPLE_RATE_HZ, CHIRP_SLOPE_HZ_S, 1.0f, 10.0f, 5.0f));
  const auto samples = make_frame(true);
  processor.add(samples.data(), samples.size() - 1);
  assert(!processor.finish());
}

int main() {
  test_static_reflections_do_not_report_motion();
  test_motion_reports_expected_range_bin();
  test_invalid_geometry_and_incomplete_frame_are_rejected();
}
