#ifdef USE_HOST

#include <gtest/gtest.h>

#include <array>
#include <cstring>
#include <utility>
#include "esphome/components/bmi270/bmi270.h"
#include "esphome/components/bmi270/bmi270_config.h"

namespace esphome::bmi270::testing {

// Host builds upload in 256-byte bursts
static constexpr size_t MAX_BURST = 256;

// A BMI270 register file: writes go to consecutive registers, except INIT_DATA, which streams into
// the config memory at the word address set in INIT_ADDR_0/1
class Bmi270Bus final : public i2c::I2CBus {
 public:
  std::array<uint8_t, 128> regs{};
  std::array<uint8_t, sizeof(BMI270_CONFIG_FILE)> config_memory{};
  unsigned upload_writes{0};
  unsigned soft_resets{0};

  Bmi270Bus() {
    this->regs[BMI270_REG_CHIP_ID] = BMI270_CHIP_ID_VALUE;
    this->regs[BMI270_REG_INTERNAL_STATUS] = BMI270_INTERNAL_STATUS_INIT_OK;
  }

  i2c::ErrorCode write_readv(uint8_t address, const uint8_t *data, size_t size, uint8_t *out,
                             size_t out_size) override {
    if (size == 0)
      return i2c::ERROR_INVALID_ARGUMENT;
    uint8_t reg = data[0];
    if (size > 1) {
      if (reg == BMI270_REG_INIT_ADDR_0 || reg == BMI270_REG_INIT_ADDR_0 + 1 || reg == BMI270_REG_INIT_DATA)
        ++this->upload_writes;
      if (reg == BMI270_REG_INIT_DATA) {
        size_t offset =
            2 * ((this->regs[BMI270_REG_INIT_ADDR_0] & 0x0F) | (this->regs[BMI270_REG_INIT_ADDR_0 + 1] << 4));
        if (offset + size - 1 > this->config_memory.size())
          return i2c::ERROR_INVALID_ARGUMENT;
        std::memcpy(this->config_memory.data() + offset, data + 1, size - 1);
      } else if (reg == BMI270_REG_CMD && data[1] == BMI270_CMD_SOFT_RESET) {
        this->regs[BMI270_REG_CHIP_ID] = BMI270_CHIP_ID_VALUE;
        this->regs[BMI270_REG_ERR_REG] = 0;
        ++this->soft_resets;
      } else {
        for (size_t i = 1; i < size; i++)
          this->regs[(reg + i - 1) & 0x7F] = data[i];
      }
    }
    for (size_t i = 0; i < out_size; i++)
      out[i] = this->regs[(reg + i) & 0x7F];
    return i2c::ERROR_OK;
  }
};

TEST(BMI270ConfigUpload, UploadsTheWholeConfigFileInOrder) {
  Bmi270Bus bus;
  BMI270Component imu;
  imu.set_i2c_bus(&bus);
  imu.set_i2c_address(0x68);
  imu.setup();

  EXPECT_FALSE(imu.is_failed());
  EXPECT_EQ(0, std::memcmp(bus.config_memory.data(), BMI270_CONFIG_FILE, sizeof(BMI270_CONFIG_FILE)));
  EXPECT_EQ(bus.regs[BMI270_REG_INIT_CTRL], BMI270_INIT_CTRL_LOAD_DONE);
  // One INIT_ADDR write and one INIT_DATA write per burst
  EXPECT_EQ(bus.upload_writes, 2 * ((sizeof(BMI270_CONFIG_FILE) + MAX_BURST - 1) / MAX_BURST));
}

TEST(BMI270Setup, RecoversFromLatchedFatalError) {
  Bmi270Bus bus;
  bus.regs[BMI270_REG_CHIP_ID] = BMI270_CHIP_ID_FATAL_ERR;
  bus.regs[BMI270_REG_ERR_REG] = BMI270_ERR_REG_FATAL_ERR;
  BMI270Component imu;
  imu.set_i2c_bus(&bus);
  imu.set_i2c_address(0x68);
  imu.setup();

  EXPECT_FALSE(imu.is_failed());
  // The recovery reset plus the regular one in setup()
  EXPECT_EQ(bus.soft_resets, 2u);
}

TEST(BMI270Setup, MismatchWithoutTheFatalErrorSignatureIsNotReset) {
  // {CHIP_ID, ERR_REG}: fault ID without fatal_err, and another chip (BMI160) with fatal_err
  for (auto [chip_id, err] : {std::pair<uint8_t, uint8_t>{0x20, 0x00}, {0xD1, BMI270_ERR_REG_FATAL_ERR}}) {
    Bmi270Bus bus;
    bus.regs[BMI270_REG_CHIP_ID] = chip_id;
    bus.regs[BMI270_REG_ERR_REG] = err;
    BMI270Component imu;
    imu.set_i2c_bus(&bus);
    imu.set_i2c_address(0x68);
    imu.setup();

    EXPECT_TRUE(imu.is_failed()) << int(chip_id);
    EXPECT_EQ(bus.soft_resets, 0u) << int(chip_id);
  }
}

TEST(BMI270Update, SkipsUpdatesUntilTheFirstSampleIsReady) {
  Bmi270Bus bus;
  BMI270Component imu;
  imu.set_i2c_bus(&bus);
  imu.set_i2c_address(0x68);
  unsigned samples = 0;
  imu.add_temperature_listener([&samples](float) { ++samples; });
  imu.setup();

  // Neither, accelerometer only, gyroscope only
  for (uint8_t status : {0x00, 0x80, 0x40}) {
    bus.regs[BMI270_REG_STATUS] = status;
    imu.update();
    EXPECT_EQ(samples, 0u) << int(status);
  }

  bus.regs[BMI270_REG_STATUS] = BMI270_STATUS_DRDY_IMU;
  imu.update();
  EXPECT_EQ(samples, 1u);

  // Once streaming, a cleared ready flag no longer holds back updates
  bus.regs[BMI270_REG_STATUS] = 0;
  imu.update();
  EXPECT_EQ(samples, 2u);
}

TEST(BMI270Update, CalibrationDoesNotWaitForTheGyroscope) {
  Bmi270Bus bus;
  BMI270Component imu;
  imu.set_i2c_bus(&bus);
  imu.set_i2c_address(0x68);
  imu.setup();

  // Accelerometer ready with +1 g on Z at the default ±4 g range; gyroscope still starting
  bus.regs[BMI270_REG_STATUS] = 0x80;
  bus.regs[BMI270_REG_DATA_8 + 5] = 0x20;
  EXPECT_TRUE(imu.calibrate_level());
}

}  // namespace esphome::bmi270::testing

#endif
