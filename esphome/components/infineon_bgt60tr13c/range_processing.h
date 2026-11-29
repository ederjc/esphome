#pragma once

#include <algorithm>
#include <array>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <span>

namespace esphome::infineon_bgt60tr13c {

inline constexpr size_t MAX_SAMPLES_PER_CHIRP = 1024;

struct RangeDetection {
  bool detected{false};
  float distance_m{NAN};
  float motion_amplitude{0.0f};
};

/// Vendor-independent range-bin motion estimator for one RX channel.
class RangeProcessor {
 private:
  template<size_t Samples> friend class RangeProcessorStorage;

  RangeProcessor(std::span<float> input, std::span<float> real, std::span<float> imag, std::span<float> window,
                 std::span<float> previous_real, std::span<float> previous_imag, std::span<float> motion_power)
      : input_(input),
        real_(real),
        imag_(imag),
        window_(window),
        previous_real_(previous_real),
        previous_imag_(previous_imag),
        motion_power_(motion_power) {}

 public:
  bool configure(uint16_t samples_per_chirp, uint16_t chirps, uint8_t rx, float sample_rate_hz, float chirp_slope_hz_s,
                 float min_range_m, float max_range_m, float motion_threshold) {
    this->enabled_ = false;
    if (samples_per_chirp < 4 || samples_per_chirp != this->input_.size() ||
        (samples_per_chirp & (samples_per_chirp - 1)) != 0 || chirps < 2 || chirps > 4096 || rx != 1 ||
        !std::isfinite(sample_rate_hz) || sample_rate_hz <= 0.0f || !std::isfinite(chirp_slope_hz_s) ||
        chirp_slope_hz_s <= 0.0f || !std::isfinite(min_range_m) || min_range_m <= 0.0f || !std::isfinite(max_range_m) ||
        max_range_m <= min_range_m || !std::isfinite(motion_threshold) || motion_threshold <= 0.0f)
      return false;

    this->samples_per_chirp_ = samples_per_chirp;
    this->chirps_ = chirps;
    this->bin_spacing_m_ =
        299792458.0f * sample_rate_hz / (2.0f * chirp_slope_hz_s * static_cast<float>(samples_per_chirp));
    if (!std::isfinite(this->bin_spacing_m_) || this->bin_spacing_m_ <= 0.0f)
      return false;
    const size_t last_bin = samples_per_chirp / 2 - 1;
    const float min_bin = std::ceil(min_range_m / this->bin_spacing_m_);
    const float max_bin = std::floor(max_range_m / this->bin_spacing_m_);
    if (!std::isfinite(min_bin) || !std::isfinite(max_bin) || min_bin > static_cast<float>(last_bin))
      return false;
    this->min_bin_ = std::max<size_t>(1, static_cast<size_t>(min_bin));
    this->max_bin_ = max_bin >= static_cast<float>(last_bin) ? last_bin : static_cast<size_t>(max_bin);
    if (this->min_bin_ > this->max_bin_)
      return false;

    this->motion_threshold_ = motion_threshold;
    this->window_sum_ = 0.0f;
    for (size_t i = 0; i < samples_per_chirp; i++) {
      this->window_[i] =
          0.5f - 0.5f * std::cos(6.2831853071795864769f * static_cast<float>(i) / (samples_per_chirp - 1));
      this->window_sum_ += this->window_[i];
    }
    if (this->window_sum_ <= 0.0f)
      return false;
    this->enabled_ = true;
    this->begin();
    return true;
  }

  void begin() {
    if (!this->enabled_)
      return;
    this->sample_index_ = 0;
    this->chirps_processed_ = 0;
    this->invalid_frame_ = false;
    this->has_previous_chirp_ = false;
    this->detection_ = {};
    for (auto &power : this->motion_power_)
      power = 0.0f;
  }

  void add(const uint16_t *samples, size_t count) {
    if (!this->enabled_ || this->invalid_frame_)
      return;
    if (samples == nullptr && count != 0) {
      this->invalid_frame_ = true;
      return;
    }
    for (size_t i = 0; i < count; i++) {
      if (this->chirps_processed_ >= this->chirps_) {
        this->invalid_frame_ = true;
        return;
      }
      this->input_[this->sample_index_++] = static_cast<float>(samples[i]);
      if (this->sample_index_ == this->samples_per_chirp_) {
        this->process_chirp_();
        this->sample_index_ = 0;
        this->chirps_processed_++;
      }
    }
  }

  bool finish() {
    if (!this->enabled_)
      return true;
    if (this->invalid_frame_ || this->sample_index_ != 0 || this->chirps_processed_ != this->chirps_)
      return false;

    float best_motion = 0.0f;
    size_t best_bin = 0;
    const float scale = 1.0f / static_cast<float>(this->chirps_ - 1);
    for (size_t bin = this->min_bin_; bin <= this->max_bin_; bin++) {
      const float motion = std::sqrt(this->motion_power_[bin] * scale);
      if (motion > best_motion) {
        best_motion = motion;
        best_bin = bin;
      }
    }
    this->detection_.motion_amplitude = best_motion;
    this->detection_.detected = best_motion >= this->motion_threshold_;
    if (this->detection_.detected)
      this->detection_.distance_m = static_cast<float>(best_bin) * this->bin_spacing_m_;
    return true;
  }

  bool enabled() const { return this->enabled_; }
  const RangeDetection &detection() const { return this->detection_; }

 private:
  void process_chirp_() {
    float mean = 0.0f;
    for (size_t i = 0; i < this->samples_per_chirp_; i++)
      mean += this->input_[i];
    mean /= static_cast<float>(this->samples_per_chirp_);

    for (size_t i = 0; i < this->samples_per_chirp_; i++) {
      this->real_[i] = (this->input_[i] - mean) * this->window_[i];
      this->imag_[i] = 0.0f;
    }
    this->fft_();

    const float scale = 2.0f / this->window_sum_;
    for (size_t bin = this->min_bin_; bin <= this->max_bin_; bin++) {
      const float real = this->real_[bin] * scale;
      const float imag = this->imag_[bin] * scale;
      if (this->has_previous_chirp_) {
        const float delta_real = real - this->previous_real_[bin];
        const float delta_imag = imag - this->previous_imag_[bin];
        this->motion_power_[bin] += delta_real * delta_real + delta_imag * delta_imag;
      }
      this->previous_real_[bin] = real;
      this->previous_imag_[bin] = imag;
    }
    this->has_previous_chirp_ = true;
  }

  void fft_() {
    const size_t size = this->samples_per_chirp_;
    for (size_t i = 1, j = 0; i < size; i++) {
      size_t bit = size >> 1;
      for (; j & bit; bit >>= 1)
        j ^= bit;
      j ^= bit;
      if (i < j) {
        std::swap(this->real_[i], this->real_[j]);
        std::swap(this->imag_[i], this->imag_[j]);
      }
    }

    for (size_t length = 2; length <= size; length <<= 1) {
      const float angle = -6.2831853071795864769f / static_cast<float>(length);
      const float step_real = std::cos(angle);
      const float step_imag = std::sin(angle);
      for (size_t start = 0; start < size; start += length) {
        float weight_real = 1.0f;
        float weight_imag = 0.0f;
        for (size_t offset = 0; offset < length / 2; offset++) {
          const size_t even = start + offset;
          const size_t odd = even + length / 2;
          const float odd_real = this->real_[odd] * weight_real - this->imag_[odd] * weight_imag;
          const float odd_imag = this->real_[odd] * weight_imag + this->imag_[odd] * weight_real;
          this->real_[odd] = this->real_[even] - odd_real;
          this->imag_[odd] = this->imag_[even] - odd_imag;
          this->real_[even] += odd_real;
          this->imag_[even] += odd_imag;
          const float next_real = weight_real * step_real - weight_imag * step_imag;
          weight_imag = weight_real * step_imag + weight_imag * step_real;
          weight_real = next_real;
        }
      }
    }
  }

  std::span<float> input_;
  std::span<float> real_;
  std::span<float> imag_;
  std::span<float> window_;
  std::span<float> previous_real_;
  std::span<float> previous_imag_;
  std::span<float> motion_power_;
  RangeDetection detection_;
  float bin_spacing_m_{0.0f};
  float motion_threshold_{0.0f};
  float window_sum_{0.0f};
  size_t min_bin_{0};
  size_t max_bin_{0};
  size_t sample_index_{0};
  uint16_t samples_per_chirp_{0};
  uint16_t chirps_{0};
  uint16_t chirps_processed_{0};
  bool enabled_{false};
  bool has_previous_chirp_{false};
  bool invalid_frame_{false};
};

template<size_t Samples> class RangeProcessorStorage {
 public:
  static_assert(Samples >= 4 && Samples <= MAX_SAMPLES_PER_CHIRP && (Samples & (Samples - 1)) == 0);

  RangeProcessorStorage() = default;
  RangeProcessorStorage(const RangeProcessorStorage &) = delete;
  RangeProcessorStorage &operator=(const RangeProcessorStorage &) = delete;
  RangeProcessor *get() { return &this->processor_; }

 private:
  std::array<float, Samples> input_;
  std::array<float, Samples> real_;
  std::array<float, Samples> imag_;
  std::array<float, Samples> window_;
  std::array<float, Samples / 2> previous_real_;
  std::array<float, Samples / 2> previous_imag_;
  std::array<float, Samples / 2> motion_power_;
  RangeProcessor processor_{this->input_,         this->real_,          this->imag_,        this->window_,
                            this->previous_real_, this->previous_imag_, this->motion_power_};
};

}  // namespace esphome::infineon_bgt60tr13c
