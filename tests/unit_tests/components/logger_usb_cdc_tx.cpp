
namespace esphome::logger::testing {

void irq(const device *dev) {
  assert(uart.enabled && uart.callback != nullptr);
  uart.in_irq = true;
  uart.callback(dev, uart.context);
  uart.in_irq = false;
}

void drain(Logger &logger) {
  for (int i = 0; i < 4096; i++) {
    logger.usb_cdc_output_.loop();
    if (!uart.enabled) {
      uart.poll_size = 0;
      return;
    }
    irq(logger.uart_dev_);
  }
  assert(false && "TX work did not terminate");
}

std::string message(size_t n) {
  std::string result(n, '\n');
  for (size_t i = 0; i + 1 < n; i++)
    result[i] = 'a' + i % 26;
  return result;
}

void run(const std::string &scenario) {
  device dev;
  Logger logger{&dev};
  if (scenario == "setup_error") {
    uart.setup_error = -EIO;
    assert(logger.usb_cdc_output_.setup(&dev) == -EIO);
    assert(!logger.usb_cdc_output_.write("x\n", 2));
    logger.usb_cdc_output_.loop();
    assert(!uart.enabled && uart.calls == 0);
    return;
  }
  assert(logger.usb_cdc_output_.setup(&dev) == 0);
  assert(!uart.rx_enabled && !uart.enabled);
  if (scenario == "capacity") {
    auto msg = message(ESPHOME_LOGGER_TX_BUFFER_SIZE);
    assert(logger.usb_cdc_output_.write(msg.data(), msg.size()));
    assert(logger.usb_cdc_output_.write(msg.data(), msg.size()));
    assert(!logger.usb_cdc_output_.write("overflow\n", 9));
    drain(logger);
    assert(uart.bytes == msg + msg + "[logger] USB CDC log messages dropped\n");
  } else if (scenario == "physical_uart") {
    logger.uart_ = UART_SELECTION_UART0;
    logger.write_msg_("uart\n", 5);
    assert(uart.bytes == "uart\n" && !uart.enabled && uart.calls == 0);
  } else if (scenario == "long_lines") {
    // 7-byte acceptance also exercises short writes and ring wrap across subsequent lines.
    uart.limit = 7;
    std::string expected;
    for (size_t n : {1, 63, 64, 65, 255, 256, 512, 1024}) {
      auto msg = message(n);
      logger.write_msg_(msg.data(), msg.size());
      expected += msg;
      drain(logger);
      assert(uart.bytes == expected && "USB log line truncated");
    }
  } else if (scenario == "stall_resume") {
    auto msg = message(512);
    logger.write_msg_(msg.data(), msg.size());
    uart.ready = false;
    irq(&dev);
    assert(uart.calls == 0 && uart.bytes.empty());
    uart.ready = true;
    uart.limit = 0;
    for (int i = 0; i < 32; i++) {
      logger.usb_cdc_output_.loop();
      irq(&dev);
      assert(!uart.enabled && uart.bytes.empty());
    }
    assert(uart.calls == 32);
    uart.limit = -EIO;
    logger.usb_cdc_output_.loop();
    irq(&dev);
    assert(!uart.enabled);
    uart.limit = 64;
    drain(logger);
    assert(uart.bytes == msg + "[logger] USB CDC TX failed; retrying\n");
  } else if (scenario == "overflow") {
    auto msg = message(1024);
    logger.write_msg_(msg.data(), msg.size());
    for (int i = 0; i < 100; i++)
      assert(!logger.usb_cdc_output_.write("must-not-appear\n", 16));
    drain(logger);
    assert(uart.bytes == msg + "[logger] USB CDC log messages dropped\n");
    logger.write_msg_("after\n", 6);
    drain(logger);
    assert(uart.bytes.ends_with("after\n"));
  } else if (scenario == "reentrant") {
    auto msg = message(256);
    logger.write_msg_(msg.data(), msg.size());
    uart.during_fill = [&]() { assert(logger.usb_cdc_output_.write("later\n", 6)); };
    drain(logger);
    assert(uart.bytes == msg + "later\n");
  } else {
    assert(false && "unknown scenario");
  }
}

}  // namespace esphome::logger::testing

int main(int argc, char **argv) {
  assert(argc == 2);
  esphome::logger::testing::run(argv[1]);
}
