# PSOC 6 ADC and PWM

Status: the SAR ADC on P10.1 and TCPWM PWM on P9.6 are hardware-tested on
the kit (see [Validation](#validation)); other pins and channels are
compile-tested only. PWM needs the Zephyr fork tag `ifx-psoc6-v4.5.0-pwm.1`
or a later tag that contains it, such as `ifx-psoc6-v4.5.0-int.1` (see
[PWM](#pwm) and [Zephyr reference](README.md#zephyr-reference)).

## SAR ADC

`sensor: {platform: adc}` uses Zephyr's `infineon,adc` driver
(`drivers/adc/adc_infineon.c`, `adc0` at `0x409d0000`). For each sensor,
ESPHome enables `adc0`, adds a `channel@<n>` node and appends
`<&adc0 n>` to `zephyr,user` `io-channels`. The C++ side reads it with
`ADC_DT_SPEC_GET_BY_IDX`, the same as the other Zephyr variants.

```yaml
infineon:
  variant: CY8C624A
  board: cy8ckit_062s2_ai

logger:
  hardware_uart: UART0

sensor:
  - platform: adc
    pin: P10.1
    name: ADC P10.1
    update_interval: 1s
    samples: 4
```

The [compile fixture](../tests/components/infineon/test-adc.zephyr.yaml)
reads P10.1 in volts and P10.2 as raw counts. CI compiles it.

### Pins

Only the SARMUX pads can be measured. On CY8C624A they are
`PASS_SARMUX_PADS0..7` (PDL `gpio_psoc6_02_124_bga.h`). The driver's
`zephyr,input-positive` is the pin index on port 10:

| Pin | SARMUX input / `channel@` | Kit use (board DTS) |
| --- | --- | --- |
| P10.0 | 0 | `uart1` (SCB1) RX |
| P10.1 | 1 | `uart1` (SCB1) TX |
| P10.2 | 2 | free |
| P10.3 | 3 | free |
| P10.4 | 4 | PDM clock (`pdm0`, disabled by default) |
| P10.5 | 5 | PDM data (`pdm0`, disabled by default) |
| P10.6 | 6 | free |
| P10.7 | 7 | free |

Any other pin fails code generation with
`Pin N is not a valid ADC pin on CY8C624A`.

The board enables `uart1` on P10.0/P10.1. Selecting either pad adds
`&scb1 { status = "disabled"; };` to the overlay, so SCB1 does not drive the
pad. If `logger: hardware_uart: UART1` or a `uart:` with `port: "&uart1"`
uses that UART, compilation fails instead. The same applies to the I2C or SPI
controller that `i2c:` or a hardware `spi:` resolves to (its
`dts_node_override` or `interface`, else the board's first controller): its
board pinctrl pins stay with it. The lookup is generic: every other enabled
devicetree node whose pinctrl claims the pad is disabled.

After all overlays are generated, ESPHome checks the final devicetree: it
runs the C preprocessor and parses the board devicetree with the complete
`app.overlay` as Zephyr applies it, after the board, revision and shield
overlays and before snippet overlays, with the `app.overlay` directory as
the first include root. `app.overlay` holds, in this order, the fragments
that components generate (bus enables, ADC channels, the disables above),
`framework: overlays: app:`, and the overlay builders' output (the PWM nodes
and `zephyr,user`). If an enabled node other than the pin's own still claims
the pad there, compilation fails. Nodes without a label count too, since
Zephyr instantiates them; the error names them by devicetree path. This
catches:

- a controller that ESPHome enables with pins from the app overlay, for
  example SCB6 for the radar SPI bus with its clock on P12.2, even when the
  overlay omits `status` and `spi:` omits `clk_pin:`;
- an app overlay that re-enables a disabled node, such as
  `&scb1 { status = "okay"; };`, which matches the board but is applied after
  the generated disable.

The app overlay may change generated nodes, for example the acquisition time
of the ADC's `channel@2`.

P10.4 and P10.5 fail compilation while a `microphone: platform: zephyr_dmic`
is configured: that driver uses `pdm0` whether or not the board enables it.
The variant's `component_pins` lists these pins, the Wi-Fi pins and the
Bluetooth pins.

### Range and scaling

The overlay uses the only configuration the driver accepts: `ADC_GAIN_1`,
`ADC_REF_INTERNAL` (1.2 V bandgap), 12-bit resolution, no oversampling and
the default 1 µs acquisition time. `samples:` averages in ESPHome.

The driver calls `cyhal_adc_init(..., NULL)`, which applies
`_CYHAL_ADC_DEFAULT_CONFIG` from `mtb-hal-cat1/source/cyhal_adc_sar.c`. On
MXS40PASS (PSOC 6) that has `vneg = CYHAL_ADC_VNEG_VREF`, so
`_cyhal_adc_populate_pdl_config` sets `CTRL.NEG_SEL = CY_SAR_NEG_SEL_VREF`
together with `CY_SAR_CTRL_NEGVREF_HW` and `CY_SAR_SINGLE_ENDED_SIGNED`.
`CY_SAR_NEG_SEL_VSSA_KELVIN` applies only when `vneg` is `CYHAL_ADC_VNEG_VSSA`,
which is the default on the EPASS ESAR, not on PSOC 6.

The signed single-ended result is therefore
`(Vin - VREF) / (2 × VREF) × 4096`, i.e. -2048 to 2047. The driver
reads it with `Cy_SAR_GetResult32` and adds 0x800, which gives 0 to 4095 for
0 V to 2 × VREF. The PDL agrees: for this configuration, `Cy_SAR_Init` uses an
offset of -2048 (`CY_SAR_WRK_MAX_12BIT / -2`) and a gain of
4096 × 10000 / (2 × `vrefMvValue`) counts per 10 V, the scale
`Cy_SAR_CountsTo_mVolts` uses.

The usable input range is therefore **0 V to 2.4 V**; inputs above 2.4 V read
as 4095 (2.4 V). Do not exceed the port 10 supply (VDDA).

The driver reports 1200 mV as its reference, so Zephyr's
`adc_raw_to_millivolts_dt()` would report half the input voltage. On PSOC 6,
`adc_sensor_zephyr.cpp` converts with `2 * adc_ref_internal()` instead. Fix
this in the Zephyr driver before upstreaming and then remove the workaround.
Expected readings with the nominal 1.2 V bandgap (`raw: true` gives counts):

| Input | Raw counts | Reading |
| --- | --- | --- |
| 0.33 V | 563 | 330 mV |
| 0.825 V | 1408 | 825 mV |
| 1.65 V | 2816 | 1650 mV |

The bandgap tolerance scales these readings directly; the datasheet gives the
SAR's absolute accuracy.

The 1 µs sample time suits low-impedance sources. Buffer high-impedance
sources (for example, a large RC filter) or add capacitance at the pad.

## PWM

`output: {platform: zephyr_pwm}` drives a pin from one PSOC 6 TCPWM counter in
PWM mode, through Zephyr's `infineon,tcpwm-pwm` driver. TCPWM v1 support and
the PSOC 6 TCPWM nodes are in the Zephyr fork tag
[`ifx-psoc6-v4.5.0-pwm.1`](https://github.com/ederjc/zephyr/tree/ifx-psoc6-v4.5.0-pwm.1)
([ederjc/zephyr#4](https://github.com/ederjc/zephyr/pull/4)):

- `drivers: pwm: infineon: tcpwm`: addresses v1 counters by block and number,
  and fails the build when a legacy `infineon,counter` uses the same counter;
- `dts: arm: infineon: psoc6_02`: TCPWM0 (8 × 32-bit) and TCPWM1
  (24 × 16-bit) `tcpwmB_N`/`pwmB_N` nodes, and the group 0 peripheral clock
  dividers (`peri0_group0_*`), all disabled;
- `drivers: clock_control: infineon`: reserves a devicetree divider in the
  legacy HAL, so cyhal UART, I2C and ADC drivers do not take it as well, and
  checks `clock-div` (the ratio, 1 to 65536 for a 16-bit divider) at build
  time.

Configurations must use a Zephyr `framework: source:` that contains those
commits, such as that tag. The
[fixture](../tests/components/infineon/test-pwm.zephyr.yaml) uses it, and the
fork CI checks that the tag still points to the reviewed commit `83220068a97`.

```yaml
output:
  - platform: zephyr_pwm
    id: pwm_p9_6
    pin: P9.6
    frequency: 1kHz
```

### Pins and counters

Every TCPWM counter drives one pin. A pin can be driven by one counter in
each TCPWM block, from the PDL `gpio_psoc6_02_124_bga.h` (`CY8C624A`'s
`pwm_pin_routes`): even pins carry the counter's `line` output, odd pins its
`line_compl` output. 98 pins on ports 0 to 13 have routes. ESPHome assigns
the pins in pin-number order, so the result does not depend on the order in
the YAML. Each pin gets its first usable counter (the 32-bit TCPWM0 counter
before TCPWM1) that still leaves a counter and a clock divider for every
other pin. A counter is usable when its width and a 16-bit clock divider can
produce the frequency with at least 2 counts, counted as the driver does (see
below); this gives each counter a range of usable divider ratios. Configuration validation fails when no assignment
exists or the pin has no TCPWM line.

| Pin | TCPWM0 (`ACT_0`, 32-bit) | TCPWM1 (`ACT_1`, 16-bit) | Kit use |
| --- | --- | --- | --- |
| P9.6 | counter 0 `line` (`pwm0_0`) | counter 1 `line` (`pwm1_1`) | free (HIL probe) |
| P5.3 | counter 5 `line_compl` (`pwm0_5`) | counter 5 `line_compl` (`pwm1_5`) | `user_led0` |
| P5.4 | counter 6 `line` (`pwm0_6`) | counter 6 `line` (`pwm1_6`) | `user_led1` |
| P10.1 | counter 6 `line_compl` (`pwm0_6`) | counter 22 `line_compl` (`pwm1_22`) | `uart1` TX, SAR input 1 |

On a `line_compl` pin, ESPHome inverts the PWM polarity, so the pin still
carries the requested duty cycle. As for the ADC, enabled board nodes whose
pinctrl claims the pin (for example SCB1 on P10.0/P10.1) are disabled, and a
UART, I2C or SPI controller that ESPHome uses is an error. So are the Wi-Fi pins (SDIO on P2.0
to P2.5, `WL_REG_ON` on P2.6 and host wake on P4.1) when `wifi:` is
configured, the Bluetooth pins (SCB2 HCI UART on P3.0 to P3.3 and `BT_REG_ON`
on P3.4) when `zephyr_ble_tracker:` or `zephyr_ble_server:` is configured, and
P10.4/P10.5 with a `zephyr_dmic` microphone. The allocation skips the
counters whose `pwmB_N`, `tcpwmB_N` or legacy `infineon,counter`
(`counterB_N`) the `framework: overlays: app:` text names, or that the
devicetree without the PWM overlay enables or changes from the board (also
through a macro), so the overlay keeps them. In the final devicetree, `pwmB_N` and `tcpwmB_N` must be enabled,
`pwmB_N` must keep the generated pinctrl (the pin only) and divider,
`counterB_N` must be disabled, and the divider must be enabled with the
chosen `clock-div` and no other enabled consumer. Otherwise compilation fails
and names the node that the app overlay or a component changed.

### Overlay

For each pin, ESPHome adds a pinctrl node
`DT_CAT1_PINMUX(port, pin, HSIOM_SEL_ACT_0 or 1)` with `drive-push-pull`,
enables `tcpwmB_N` and `pwmB_N`, adds the label `esphome_pwm_pX_Y` (for
example `esphome_pwm_p9_6`) to `pwmB_N` and clocks it from a peripheral
divider. The generated C++ code refers to that label, so it doesn't depend on
which counter the overlay builder chooses. Each counter uses the smallest ratio of `clk_peri` that fits its
period into the counter: 1 (100 MHz) on the 32-bit TCPWM0 counters. For
example, 1 kHz is 100000 counts at 100 MHz on TCPWM0, and 50000 counts at
50 MHz (`clock-div = <2>`) on TCPWM1. Counters with the same ratio share a
divider. When there are fewer free dividers than distinct ratios, counters
whose ratio ranges overlap share a divider at the lowest common ratio, at a
coarser resolution. For example, with one free divider, P9.6 at 1 kHz and
P10.4 at 4 Hz on TCPWM1 share ratio 382: 261 and 65445 counts.

The dividers come from `peri0_group0_16bit_15` downwards to
`peri0_group0_16bit_8`: the legacy HAL allocates dividers from 0 upwards at
run time. ESPHome never changes the ratio of an existing consumer:

- Configuration validation runs before the Zephyr workspace is installed, so
  it only skips the dividers whose labels the `framework: overlays: app:` text
  mentions, and fails when the ratio ranges cannot be covered.
- The PWM overlay builder runs after all other overlay builders and repeats
  the assignment once on the devicetree that the build sees without the PWM
  overlay: the board, every component fragment and the app overlay, through
  the C preprocessor. The result therefore doesn't depend on the YAML order,
  and the app overlay may refer to nodes that components generate, such as an
  ADC channel or `/zephyr,user`. The builder uses the counters and dividers
  that this devicetree leaves alone. A divider that is enabled, assigned to
  any node, or changed from the board is in use, so `#define`s and macros
  cannot hide one. The counters are chosen for the dividers that are really
  free, so with one free divider, P9.6 at 1 kHz, P10.4 at 4 Hz and P6.0 at
  7640 ns use `pwm1_1`, `pwm0_0` and `pwm1_8` at ratio 2. The final devicetree
  check above then confirms the result.

That devicetree gets disabled `infineon,tcpwm-pwm` nodes labelled
`esphome_pwm_pX_Y` for the pins and pinctrl nodes `pwmB_N_default_custom` for
the counters the pins may get, so the app overlay may refer to them, for
example `test-pwm = &esphome_pwm_p9_6;` in `aliases` or
`pwms = <&esphome_pwm_p9_6 0 1000000 0>;` in a `pwm-leds` node. A node is
only added when the preprocessed devicetree doesn't define its label, so an
app overlay that keeps `pwm0_0` may give its own pinctrl node the label
`pwm0_0_default_custom`, also through a macro. The label search does not
parse the devicetree: a string containing `pwm0_0_default_custom:` also
suppresses the node, and a reference to it then fails with an undefined-label
error.

The ratios assume `clk_peri` = 100 MHz, as on `cy8ckit_062s2_ai`. The driver
itself reads the real divider frequency. The counts follow the driver: PDL's
`Cy_SysClk_PeriphGetFrequency()` reports the divided clock rounded to whole
Hz, and Zephyr's `pwm_set()` truncates `period_ns × rate / 10⁹`. For example,
at ratio 382 the rate is 261780 Hz, so a 7640 ns period is 1 count, not 2;
381 is the highest ratio for it. Validation fails when a frequency would get
fewer than 2 counts.

### Limitations

- The frequency is fixed at compile time (`frequency:`), as on the other
  Zephyr variants.
- TCPWM v1 has no programmable output for a stopped counter, so the driver
  rejects the `PWM_IFX_TCPWM_OUTPUT_*` flags; ESPHome does not use them.
- At most 8 clock dividers (fewer if the board or the app overlay uses some
  of them); beyond that, frequencies lose resolution or are rejected.

## Validation

- Unit tests:
  `python -m pytest -q --no-cov tests/unit_tests/components/zephyr/test_infineon_adc.py tests/unit_tests/components/zephyr/test_infineon_pwm.py`.
- Ownership checks on the real `cy8ckit_062s2_ai` devicetree (code generation
  with the PWM fixture's Zephyr workspace, run in the fork CI after that
  fixture compiles):
  `ESPHOME_IFX_DEVICETREE_TESTS=1 python -m pytest -q --no-cov tests/unit_tests/components/zephyr/test_infineon_psoc6_devicetree.py`.
- Build: `python -m esphome compile tests/components/infineon/test-adc.zephyr.yaml`
  and `tests/components/infineon/test-pwm.zephyr.yaml` (1 kHz at 25 % on
  P9.6, 10 % on `user_led0`, and the ADC on P10.1).
- Zephyr (build only): `samples/basic/blinky_pwm` for
  `cy8ckit_062s2_ai/cy8c624abzi_s2d44` with PWMs on P9.6 and P5.4.
- Hardware (`test-pwm.zephyr.yaml` at `88aab5e71`, image SHA-256
  `fb8e9b88…0a96`, Zephyr `ifx-psoc6-v4.5.0-pwm.1`; octoprobe tentacle with
  PICO_PROBE on MicroPython):

  | Check | Stimulus or setting | Result |
  | --- | --- | --- |
  | PWM, P9.6 | 1 kHz, 25 % | 1004.0 Hz, 25.0 % duty (200 periods; high 249–250 µs) |
  | ADC, P10.1 | 3.3 V PWM at 0 % through 10 kΩ / 1 µF | 0.000 V (median of 6) |
  | ADC, P10.1 | 10 % (0.33 V nominal) | 0.322 V |
  | ADC, P10.1 | 25 % (0.825 V nominal) | 0.810 V |
  | ADC, P10.1 | 50 % (1.65 V nominal) | 1.627 V |

  The readings are 1–3 % below nominal, which is within the RC stimulus's
  own tolerance; this is not an accuracy characterisation. The bench
  restored the recovery image afterwards and saw three heartbeats.
