# PSOC 6 ADC and PWM

Status: the SAR ADC compiles for `cy8ckit_062s2_ai`; **hardware validation
pending**. PWM is **blocked** on a Zephyr driver change (see [PWM](#pwm)).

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
uses that UART, compilation fails instead. The lookup is generic: every
enabled devicetree node whose pinctrl claims the pad is disabled.

### Range and scaling

The overlay uses the only configuration the driver accepts: `ADC_GAIN_1`,
`ADC_REF_INTERNAL` (1.2 V bandgap), 12-bit resolution, no oversampling and
the default 1 µs acquisition time. `samples:` averages in ESPHome.

cyhal measures single-ended inputs against VNEG = VREF, and the PDL's default
`Cy_SAR_Init` gain is 4096 counts per 2 × VREF. The usable input range is
therefore **0 V to 2.4 V**; inputs above 2.4 V read as 4095 (2.4 V). Do not
exceed the port 10 supply (VDDA).

The driver reports 1200 mV as its reference, so Zephyr's
`adc_raw_to_millivolts_dt()` would report half the input voltage. On PSOC 6,
`adc_sensor_zephyr.cpp` converts with `2 * adc_ref_internal()` instead. For
example, 1.65 V reads as about 2816 counts and 1650 mV. Fix this in the Zephyr
driver before upstreaming and then remove the workaround.

The 1 µs sample time suits low-impedance sources. Buffer high-impedance
sources (for example, a large RC filter) or add capacitance at the pad.

## PWM

`output: {platform: zephyr_pwm}` is not supported on PSOC 6. Zephyr's
`pwm_infineon_tcpwm.c` (`infineon,tcpwm-pwm`) uses the TCPWM v2 group
registers (`TCPWM_GRP_CNT_Type`, `TCPWM_GRP_CNT_V2_*`). CY8C624A has TCPWM
v1 (`CY_IP_MXTCPWM_VERSION 1u`), whose CAT1A headers do not define those
registers, and `psoc6_02.dtsi` defines only `infineon,counter` nodes. Support
needs a Zephyr change: TCPWM v1 support in the PWM driver and PWM nodes in
the PSOC 6 SoC devicetree. It is not worked around in ESPHome.

For the future overlay builder, the PSOC 6 pinctrl data maps these kit pins:

| Pin | TCPWM output | HSIOM |
| --- | --- | --- |
| P9.6 | TCPWM0 counter 0 `line` (32-bit) | `ACT_0` |
| P9.6 | TCPWM1 counter 1 `line` (16-bit) | `ACT_1` |
| P5.3 (`user_led0`) | TCPWM0/1 counter 5 `line_compl` | `ACT_0`/`ACT_1` |
| P5.4 (`user_led1`) | TCPWM0/1 counter 6 `line` | `ACT_0`/`ACT_1` |

## Validation

- Unit tests:
  `python -m pytest -q --no-cov tests/unit_tests/components/zephyr/test_infineon_adc.py`.
- Build: `python -m esphome compile tests/components/infineon/test-adc.zephyr.yaml`.
- Hardware: pending. Drive a known voltage below 2.4 V into P10.1 with nothing
  else connected to it, and compare the reading with a reference
  meter.
