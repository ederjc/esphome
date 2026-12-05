# RTC, deep sleep and USB on PSOC 6

This page covers milestone M3b on the CY8CKIT-062S2-AI. It adds a
`zephyr_rtc` time platform and lets `deep_sleep` use Hibernate. It also
describes why USB CDC-ACM is not available yet. RTC alarm wakeup and
wakeup on P0.4 have passed on hardware; the other items are only compiled. See
[Verification status](#verification-status), and follow
[Hardware test procedure](#hardware-test-procedure) before relying on them.

## Zephyr dependency

The Zephyr tag `ifx-psoc6-v4.5.0-rtc.1`
(`c7db6bab56c02d58ae698ebd10266c2a62744438`, from
[ederjc/zephyr#6](https://github.com/ederjc/zephyr/pull/6), based on `ifx/v4.5.0`)
provides:

- PSOC 6 `sys_poweroff()`, which enters Hibernate. The SoC selects
  `HAS_POWEROFF`. Early boot unfreezes the I/O after a Hibernate wakeup and
  clears the Hibernate wakeup sources. If the PDL refuses Hibernate, for
  example while the RTC is still synchronizing, entry is retried up to 10
  times, 1 ms apart. If Hibernate is still not entered, or the CPU leaves WFI
  without the expected reset, it logs `Hibernate entry failed (<status>),
  resetting` and performs a software reset. It never spins with interrupts
  locked.
  - Before the first attempt, `sys_poweroff()` arms MCWDT 0 counter 0 to reset
    the device after 16384 CLK_LF cycles, about 0.5 s. The PDL enters Hibernate
    through WFI, so a CPU that is neither in Hibernate nor woken would otherwise
    wait forever. The MCWDT runs from CLK_LF and is not powered in Hibernate, so
    it cannot end a successful Hibernate. Its reset is reported as a watchdog
    reset.
  - It also stops the WDT. The clock driver keeps the ILO on in Hibernate
    (`Cy_SysClk_IloHibernateOn(true)`), so the WDT would keep counting there.
    In Hibernate its first match resets the device. ESPHome feeds a 6 s WDT,
    which would end any longer sleep early. The SoC selects `USE_INFINEON_WDT`
    when `POWEROFF` is set, so the PDL WDT functions are built.
- The `rtc0` (`infineon,rtc`) node for PSOC 6 02. It also adds the `clk_wco`,
  `clk_ilo` and `clk_lf` low-frequency clock nodes.
- WCO support on the PSOC 6 pins P0.0 and P0.1 in the clock driver. If the WCO
  does not start, boot continues: the clock driver disables it and runs CLK_LF
  from the ILO instead of stopping in the startup error handler.
- CAT1A support in `rtc_infineon.c`:
  - On PSOC 6 with `clk_wco` enabled, the RTC's backup clock is the WCO itself.
    It does not use CLK_LF, which stops in Hibernate. Other Infineon SoCs keep
    their previous clock selection.
  - When the node has `wakeup-source`, an armed alarm also arms the Hibernate
    RTC alarm wakeup. The driver registers the PDL `Cy_RTC_HibernateCallback`.
    The PDL then refuses Hibernate while the RTC is still synchronizing.
  - `rtc_alarm_set_time()` waits up to 10 ms until the alarm reaches the backup
    domain. On timeout it disables the alarm and returns `-EIO`.
  - If the WCO is not running, the driver logs `WCO is not running...`. Arming
    an alarm on a `wakeup-source` RTC then returns `-ENOTSUP`.
  - `rtc_set_time()` checks the signed date fields before converting them. Years
    before 1900 and after 65535, and invalid days, return `-EINVAL`.
- Hibernate wakeup pins in `gpio_infineon.c`. `GPIO_INT_WAKEUP` with a level
  interrupt arms P1.4 (wakeup pin 0) or P0.4 (wakeup pin 1). Every request is
  validated before an existing wakeup source changes, so a rejected request
  keeps the armed source. An accepted interrupt configuration without
  `GPIO_INT_WAKEUP`, including `GPIO_INT_DISABLE`, disarms the pin's Hibernate
  wakeup. The on-target test
  `tests/drivers/gpio/gpio_infineon_hibernate_wakeup` covers this. It builds
  for the kit and has not run on hardware.
- Board changes for `cy8ckit_062s2_ai`: WCO, LFCLK from WCO, and an enabled
  `rtc0` with the `rtc` alias and `wakeup-source`.

The fixtures use the integration tag `ifx-psoc6-v4.5.0-int.1`, which
contains `rtc.1` (see [Zephyr reference](README.md#zephyr-reference)).

Older tags such as `ifx-psoc6-v4.5.0-core.1` and `ifx-psoc6-v4.5.0-ota.2` have
no PSOC 6 RTC node. With them, `zephyr_rtc` and a timed `deep_sleep` stop at
code generation and report a missing real-time clock. Every `deep_sleep` also
needs the Hibernate power-off from these commits.

`int.1` also contains the MCUboot changes, and
[`integration-ci.yaml`](integration-ci.yaml) compiles `deep_sleep` with
`bootloader: mcuboot`. With MCUboot, a Hibernate wake is a reset that MCUboot
boots. `safe_mode` confirms the running
image at the orderly shutdown before Hibernate (`boot_is_good_on_shutdown`,
default on), and without `safe_mode` the image confirms itself at boot.

On hardware, the `test-rtc-deep-sleep` fixture with `bootloader: mcuboot`, a
local development signing key and no `safe_mode` ran on `int.1`. All 9 boots
captured in full (the first boot, 7 timed wakes and an XRES reset) logged
`Starting bootloader`, and each MCUboot decision was `Swap type: none`. All 7
timed wakes reported `Waking up from low power mode`, so the reset reason
survives MCUboot. The RTC kept counting across each Hibernate and the XRES
reset. After the DUT power was switched off and on, it restarted from
2026-01-01, as without MCUboot.

Host timestamps for a 10 s `sleep_duration`:

| Interval | With MCUboot | Without MCUboot |
| --- | --- | --- |
| `Sleeping for` to `Starting bootloader` | 10.3–11.0 s | n/a |
| `Starting bootloader` to `RTC deep sleep boot` | 1.0–1.25 s | n/a |
| `Sleeping for` to `RTC deep sleep boot` | 11.3–12.0 s | 10.0–11.3 s |

`safe_mode` with MCUboot and Hibernate has not run on hardware.

## RTC time: `zephyr_rtc`

```yaml
time:
  - platform: zephyr_rtc
    id: rtc_time
```

`zephyr_rtc` uses the generic [Zephyr RTC API](https://docs.zephyrproject.org/latest/hardware/peripherals/rtc.html)
on the devicetree node with the `rtc` alias. It works with any Zephyr RTC
driver. The PSOC 6 driver has nothing specific to it. That is the reason for
the name, as for `zephyr_pwm` and `zephyr_can`. `infineon_rtc` would be too
narrow.

- During code generation, `zephyr_require_rtc()` reads the board devicetree.
  It uses the `rtc` alias. Without an alias, it uses the first node with a
  binding in Zephyr's `bindings/rtc/` folder, preferring enabled nodes. It
  enables that node and aliases it if needed, and sets `CONFIG_RTC`. If the
  board has no RTC, the build stops with an error. A `BUILD_ASSERT` checks the
  same condition again in C++.
- At setup and every `update_interval`, the platform reads the RTC and sets the
  system clock. The RTC must hold a valid time (year 2019 or later). A
  never-set RTC returns `-ENODATA`, which is logged as `RTC time not set`.
- `zephyr_rtc.write_time` writes the system clock to the RTC.
  `zephyr_rtc.read_time` reads it back. Use `write_time` from
  `on_time_sync` of another time source, such as `sntp` or `homeassistant`,
  as the `ds1307` documentation shows.
- Zephyr builds have no POSIX time zones, so the RTC is kept in UTC.
- The system clock keeps an unsigned 32-bit timestamp. An RTC time before
  1970 or after 2106-02-07 06:28:15 UTC is rejected as `Invalid RTC time`.
  It is not wrapped around.

### Persistence

The PSOC 6 RTC is in the backup domain. Its backup clock is the 32.768 kHz WCO,
selected directly, because CLK_LF (and the ILO or PILO behind it) stops in
Hibernate. The RTC should keep running through Hibernate, XRES, watchdog and
software resets. It is lost when the backup supply loses power. On the
CY8CKIT-062S2-AI the time was lost after a 10 s power-off, so set it again
after power-up.

If the WCO does not start within its startup timeout, the device still boots.
CLK_LF and the RTC run from the ILO, which is far less accurate than the WCO
and stops in Hibernate. The RTC driver logs `WCO is not
running`. `zephyr_rtc` still keeps time while the chip is awake. A timed deep
sleep cannot be woken by the RTC then: arming fails with `-ENOTSUP`, and
`deep_sleep` waits in RAM instead (see below). The board design has a WCO
crystal; confirm that it oscillates on the bench.

## Deep sleep: Hibernate

```yaml
deep_sleep:
  run_duration: 20s
  sleep_duration: 10s
  wakeup_pin:            # optional: P0.4 or P1.4 only
    number: P0.4
    inverted: true
    mode:
      input: true
      pullup: true
```

The `infineon` platform now sets `HAS_POWEROFF`,
`POWEROFF_RTC_COMPATIBLE = "infineon,rtc"` and
`POWEROFF_WAKEUP_PINS = (4, 12)`.

- **RTC check.** The RTC behind the `rtc` alias must be the RTC that wakes the
  chip: an `infineon,rtc` node with `wakeup-source`. Code generation checks
  the board devicetree and stops with an error naming the problem. A
  `BUILD_ASSERT` in `deep_sleep_zephyr.cpp` checks the compatible and
  `wakeup-source` again in the final devicetree, overlays included. The
  compatible is passed as the `DEEP_SLEEP_ZEPHYR_RTC_COMPAT` define.
  - With `framework: overlays: app:`, the overlay may add the RTC or
    `wakeup-source`. Code generation then logs the problem at debug level and
    leaves the decision to the `BUILD_ASSERT`. The same applies to the RTC
    lookup of `zephyr_rtc`.
  - On sdk-nrf, `deep_sleep` resolves no variant and keeps its previous
    behavior.

- **`sleep_duration`.** `deep_sleep` sets RTC alarm 0 to the current RTC time
  plus the duration, rounded up to whole seconds, plus one second. It then
  enters Hibernate with `sys_poweroff()`. A never-set RTC starts from
  2000-01-01 00:00:00 UTC. This sets `CONFIG_RTC_ALARM` and the
  `USE_DEEP_SLEEP_ZEPHYR_RTC_WAKE` define. On other Zephyr platforms a timed
  sleep still waits in RAM.
- **When the RTC is required.** Only a timed sleep uses the RTC: a
  `sleep_duration` on `deep_sleep`, or a `deep_sleep.enter` action with
  `sleep_duration`. Only then does code generation check the RTC and set up
  the alarm. A `wakeup_pin` alone never uses the RTC, so an app overlay may
  point the `rtc` alias at another RTC, such as an external one. A duration
  set only from a lambda falls back to waiting in RAM, without powering off.
- **Granularity.** The alarm compares whole seconds and the current second has
  partly elapsed. A whole-second `sleep_duration` therefore lasts more than
  `sleep_duration` and at most 1 s longer, plus boot time.
- **Deadline check.** The RTC interrupt handles an alarm that fires while the
  chip is still awake. The chip would then sleep until the next calendar match,
  a year later. After arming the alarm and the wakeup pin, `deep_sleep` therefore
  locks interrupts and reads the RTC once more:
  - If the wake time is still ahead, it calls `sys_poweroff()`. A match after
    this read stays pending, because interrupts are locked, and should end
    Hibernate at once. This needs hardware confirmation.
  - If the wake time has been reached, the sleep has already lasted long
    enough. `deep_sleep` logs `Wakeup time passed before power-off, restarting`
    and restarts.
  - If the read fails, it logs the error and falls back as below.
- **If the alarm cannot be set,** the error is logged. Causes include no WCO
  (`-ENOTSUP`) or an alarm that did not synchronize (`-EIO`). The device waits
  in RAM for the duration and then restarts. Components are already shut down
  at that point. A `wakeup_pin` ends this wait early, and the device then
  restarts as well. `deep_sleep` installs the pin's edge interrupt first and
  then samples the pin. If the pin is already at its wake level, for example
  an active-low INT held low, it logs `Wakeup pin already active` and restarts
  without waiting. The sample and the edge use the same logical level, which
  accounts for the pin's `inverted` setting.
- **Teardown.** Components shut down before a timed sleep as well, because a
  timed sleep now ends in a reset.
- **`wakeup_pin`.** Validation accepts only P0.4 (Hibernate wakeup pin 1) and
  P1.4 (wakeup pin 0). On this kit those pins are BMI270 INT2 and DPS368 INT.
  The user buttons, including P5.2, cannot wake the chip from Hibernate. The
  pin is armed for the configured level, low or high. Its pull setting stays
  configured.
- **Wake is a reset.** The device boots from the start. `deep_sleep` does not
  yet distinguish the wake cause. `get_wakeup_cause()` returns `NONE` and
  `on_wake` does not tell RTC and pin apart.
- **Reset reason.** After a Hibernate wakeup, hwinfo reports
  `RESET_LOW_POWER_WAKE`. With
  `logger: early_message: true`, ESPHome logs
  `Reset reason: Waking up from low power mode`. Nothing clears the reset
  reason, so a later software reset may report it again. A restart after a
  passed deadline, a failed alarm or a failed Hibernate entry is a software
  reset instead. If the CPU stays awake in WFI, the MCWDT reset is a watchdog
  reset.
- **While in Hibernate,** the WDT is stopped, RAM is lost and the I/O states
  are frozen. The ILO keeps running, which the WDT no longer needs; turning it
  off would lower the Hibernate current slightly. The console stops too, so
  connect again after wake.
- **Zigbee** does not apply; PSOC 6 has no Zigbee radio.

## USB CDC-ACM logger

The board's J2 connector uses the PSoC 6 USBFS block. This opt-in logger
requires the USBFS-capable integration tag `ifx-psoc6-v4.5.0-int.2`
(`3421d7c0d7721a3fe1ea1e53f4ceb3675d39e97e`):

```yaml
logger:
  hardware_uart: USB_CDC
```

USB is opt-in. Leaving out `hardware_uart` preserves the board's existing
UART0 logger, and other hardware UART selections are unchanged. USBFS is
full-speed and currently supports the logger's single CDC-ACM port only; USB
remote wake, multiple CDC ports and USB OTA are not supported. The host must
connect to J2 to receive logs.

Power the DUT before connecting J2. Verify recovery and disconnect J2 before
turning the DUT off to avoid USB back-powering.

The USB clock uses HF3, separate from the HF1 PDM audio clock. Simultaneous
USB logging uses a bounded, nonblocking IRQ-driven queue. A stalled host can
fill it: whole messages are rejected and a loss notice appears when output
recovers. This port owns the UART IRQ callback and cannot share it with mcumgr.
Queued messages are not guaranteed to reach the host before an immediate reset.

The polling CDC logger initially truncated PDM transcripts. With the IRQ-driven
queue, hardware qualification passed a complete 182-byte log payload, stereo
PDM's three validated runs and the sound-level fixture's three runs over CDC.
See [#50](https://github.com/ederjc/esphome/issues/50) for the remaining
integration and publication gates.

## Verification status

| Item | Compiled | Hardware |
| --- | --- | --- |
| `zephyr_rtc` read and write | yes | passed |
| RTC keeps time through Hibernate and reset | n/a | passed (XRES, 7 Hibernate cycles); lost on power-off |
| WCO startup on the kit | yes | passed |
| Boot without a running WCO (ILO fallback) | yes | not testable on a working kit |
| Timed Hibernate with RTC alarm wakeup | yes | passed, 7 cycles |
| Timed Hibernate booted through MCUboot | yes | passed, 7 cycles on `int.1` |
| Wakeup on P0.4 | yes | passed, 2 cycles, 0.28–0.44 s latency (`rtc.1`); 0.19–0.26 s on `int.1` |
| Wakeup on P1.4 | yes | needs test |
| Wakeup pin ends the RAM wait after an alarm failure | yes | needs a fault to test |
| I/O unfreeze after wakeup | yes | needs test |
| Alarm latched during the deadline check wakes at once | yes | needs test |
| Hibernate entry retry and reset | yes | needs a fault to test |
| MCWDT reset if the CPU stays in WFI | yes | needs a fault to test |
| WDT stopped: sleeps longer than 6 s | yes | passed: 60 s silent Hibernate |
| Rejected GPIO request keeps the wakeup (on-target ztest) | yes | needs a run |
| Hibernate current | n/a | needs a measurement |
| USB CDC enumeration, echo and target-reset recovery | yes (topic branch) | passed; final integration pending |
| USB endpoint halt/clear and bus-reset recovery | yes (topic branch) | passed; final integration pending |
| USB software disconnect/reconnect and runtime suspend/resume | yes (topic branch) | passed; final integration pending |
| USB CDC logger with PDM/sound level | yes (topic branch) | complete long line and three runs each passed; final integration pending |

The hardware results are from ESPHome `149c181d4` with Zephyr `c7db6bab56c`
([evidence](https://github.com/ederjc/esphome/pull/41#issuecomment-7431519570)):

- The `psoc6-rtc-deep-sleep` image (SHA-256 `0bb53714…`) completed 7 cycles
  of Hibernate and RTC alarm wakeup, 10–11 s after `Beginning sleep` for a
  10 s sleep. The RTC kept the time across XRES and lost it across a 10 s
  power-off.
- The `psoc6-deep-sleep-pin` image (SHA-256 `f1c640a6…`) completed 2 cycles.
  Each cycle stayed silent in Hibernate for 60 s and woke when P0.4 was driven
  low by the BMI270 INT2 output, configured over I2C. It logged
  `Reset reason: Waking up from low power mode` 0.28–0.44 s after the edge.

Python unit tests are in `tests/unit_tests/components/zephyr/test_rtc.py`,
`test_deep_sleep.py` and `test_dts_lookup.py`. They cover:

- the RTC lookup and enabling the RTC;
- the check for a compatible RTC with `wakeup-source`, and its deferral to the
  `BUILD_ASSERT` with a user app overlay;
- `deep_sleep` on sdk-nrf, which has no variant;
- requiring the RTC only for a timed sleep, including a `deep_sleep.enter`
  action with `sleep_duration`, and not for a wakeup pin alone;
- validating the wakeup pin;
- the Kconfig options and defines for RTC wakeup.

C++ tests (`python script/cpp_unit_test.py deep_sleep zephyr_rtc`) run on the
host:

- `tests/components/deep_sleep/test_rtc_wake.cpp` uses a fake RTC to cover the
  wake time, arming (including a never-set RTC and failures), and the deadline
  check, including a deadline that passes while arming. A fake chip covers the
  sleep sequence: power-off with the wakeup pin armed, a restart once the
  deadline passed, and the wait that a wakeup pin can end after an alarm or
  check failure. This includes a pin already held at its wake level, which
  is sampled after the interrupt is installed and skips the wait. The fake pin
  reads through the same level comparison as the firmware, with and without
  `inverted: true`, idle and held.
- `tests/components/zephyr_rtc/test_epoch.cpp` covers the 32-bit timestamp
  range, including `UINT32_MAX + 1` and 2107-01-01.

CI runs both and compiles `test-rtc-deep-sleep.zephyr.yaml`,
`test-deep-sleep-pin.zephyr.yaml` and `test-deep-sleep-pin-timer.zephyr.yaml`.
The last combines `sleep_duration`, `wakeup_pin` and a `deep_sleep.enter`
action with its own `sleep_duration`.

## Hardware test procedure

This procedure uses only the console UART on KitProg3. Follow
[hardware testing](HARDWARE_TESTING.md) for bench reservation, locking and
recovery.

1. Build `tests/components/infineon/test-rtc-deep-sleep.zephyr.yaml`. It has
   no credentials. The image is
   `<build path>/psoc6-rtc-deep-sleep/.west_build/zephyr/zephyr/zephyr.hex`
   and runs without MCUboot. To test the MCUboot path, add
   `bootloader: mcuboot` and a development `signing_key` under
   `infineon: framework: advanced:` and program `zephyr.factory.hex`, which
   contains MCUboot and the signed image. Expect `Starting bootloader` and
   `Swap type: none` before each boot below.
2. Program it and open the console at 115200 baud with host timestamps, for
   example `python -m serial.tools.miniterm` piped through `ts '%.s'`. Record
   the console output.
3. **First boot.** Expect `RTC deep sleep boot 1`. Expect `RTC time not set`
   from `zephyr_rtc` the first time, or a year-2000 time after an earlier
   Hibernate. Then expect `RTC set to 2026-01-01 00:00:00 UTC`. The
   `RTC epoch 17672256xx valid 1` lines every 2 s should increase by about 2.
4. **Hibernate.** About 20 s after boot, expect `Beginning sleep` and
   `Sleeping for 10000000us`. The console then stops, and the LED (P5.3) stops
   toggling.
5. **Wake.** Expect `Reset reason: Waking up from low power mode`, then
   `RTC deep sleep boot 2`. The RTC epoch should continue without returning to
   1767225600.
6. **Timing.** Compare the host timestamp of `Sleeping for` with that of the
   next `RTC deep sleep boot`. Expect 10–11.5 s without MCUboot and about
   1 s more with it. Between the last `RTC epoch` sample before Hibernate and
   the first one after wake, the epoch difference should match the host time
   difference within ±1 s. Repeat for at least five cycles. Over the run, RTC drift
   against the host should stay within the WCO tolerance (about 20 ppm).
   No cycle may log `WCO is not running`, `Hibernate entry failed` or
   `Wakeup time passed before power-off`. A wake delay of minutes or more
   means an alarm was lost; record it as a failure. The 10 s sleep is longer
   than ESPHome's 6 s WDT. A wake after about 6 s with a watchdog reset reason
   means the WDT was not stopped; record it as a failure.
7. **Reset persistence.** Press the kit's reset (XRES) button, or reset
   through OpenOCD.
   `zephyr_rtc` should report a time that continues the earlier one. The boot
   counter should increase.
8. **Power loss.** Unplug the kit for 10 s and record whether the RTC kept the
   time. This answers the VBACKUP question.
9. **Wakeup pin (optional).** Build `test-deep-sleep-pin.zephyr.yaml`. It
   hibernates after 30 s without a timer. Leave it in Hibernate for at least
   60 s and confirm that the console stays silent, so no watchdog reset ends
   Hibernate. With the BMI270 left unconfigured, pull P0.4 low through a
   resistor to GND. The kit should reset and boot with
   `Reset reason: Waking up from low power mode`. Do not drive the sensor interrupt lines
   while the sensors are powered and configured.
10. **Restore.** Restore the recovery image and confirm three heartbeats.

Record the commit, image SHA-256, cycle count, wake delays, drift, and the
reset reasons on the PR.
