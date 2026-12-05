"""PSOC 6 ADC and PWM ownership checks on the real cy8ckit_062s2_ai devicetree.

These run code generation with the Zephyr workspace of the PWM fixture, so they
only run when ESPHOME_IFX_DEVICETREE_TESTS is set (the fork CI sets it after
compiling that fixture)."""

from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess
import sys

import pytest
import yaml

FIXTURE = Path(__file__).parents[3] / "components" / "infineon" / "test-pwm.zephyr.yaml"

pytestmark = pytest.mark.skipif(
    not os.environ.get("ESPHOME_IFX_DEVICETREE_TESTS"),
    reason="needs the Zephyr workspace; set ESPHOME_IFX_DEVICETREE_TESTS",
)

_DIVIDER_MACRO = "#define DIV(n) peri0_group0_16bit_##n\n"


def _generate(
    tmp_path: Path, name: str, app_overlay: str, components: dict
) -> tuple[int, str, str]:
    """Run code generation; return the exit code, the output and app.overlay."""
    infineon = yaml.safe_load(FIXTURE.read_text())["infineon"]
    if app_overlay:
        infineon["framework"]["overlays"] = {"app": app_overlay}
    config = {
        "esphome": {"name": name},
        "infineon": infineon,
        "logger": {"hardware_uart": "UART0"},
        **components,
    }
    path = tmp_path / f"{name}.yaml"
    path.write_text(yaml.safe_dump(config, sort_keys=False))
    result = subprocess.run(
        [sys.executable, "-m", "esphome", "compile", "--only-generate", str(path)],
        env={**os.environ, "ESPHOME_BUILD_PATH": str(tmp_path / "build")},
        capture_output=True,
        text=True,
        check=False,
    )
    overlay = tmp_path / "build" / name / "zephyr" / "app.overlay"
    return (
        result.returncode,
        result.stdout + result.stderr,
        overlay.read_text() if overlay.exists() else "",
    )


def _pwm(*pins: tuple[str, str]) -> dict:
    return {
        "output": [
            {"platform": "zephyr_pwm", "id": f"pwm{i}", "pin": pin, "frequency": f}
            for i, (pin, f) in enumerate(pins)
        ]
    }


def _adc(pin: str) -> dict:
    return {"sensor": [{"platform": "adc", "pin": pin, "name": "adc"}]}


_APP_PWM0_0 = """
#include <zephyr/dt-bindings/pinctrl/ifx_cat1-pinctrl.h>
&pinctrl {
  app_pwm: app_pwm {
    pinmux = <DT_CAT1_PINMUX(6, 0, HSIOM_SEL_ACT_0)>;
    drive-push-pull;
  };
};
&%s { status = "okay"; };
&%s {
  status = "okay";
  pinctrl-0 = <&app_pwm>;
  pinctrl-names = "default";
  clocks = <&peri0_group0_16bit_15>;
};
&peri0_group0_16bit_15 { status = "okay"; clock-div = <1>; };
"""


def test_a_counter_the_app_overlay_configures_is_left_to_it(tmp_path: Path) -> None:
    code, output, overlay = _generate(
        tmp_path,
        "app-pwm",
        _APP_PWM0_0 % ("tcpwm0_0", "pwm0_0"),
        _pwm(("P9.6", "1kHz")),
    )
    assert code == 0, output
    generated = overlay.split("&peri0_group0_16bit_15 {", 1)[1]
    assert "&pwm1_1 {" in generated
    assert "&pwm0_0 {" not in generated
    assert "clocks = <&peri0_group0_16bit_14>;" in generated


def test_a_counter_the_app_overlay_configures_through_a_macro_is_left_to_it(
    tmp_path: Path,
) -> None:
    app = "#define T(n) tcpwm0_##n\n#define PWM0(n) pwm0_##n\n" + _APP_PWM0_0 % (
        "T(0)",
        "PWM0(0)",
    )
    code, output, overlay = _generate(
        tmp_path, "app-pwm-macro", app, _pwm(("P9.6", "1kHz"))
    )
    assert code == 0, output
    generated = overlay.split("&peri0_group0_16bit_15 {", 1)[1]
    assert "&pwm1_1 {" in generated
    assert "&pwm0_0 {" not in generated


def test_counters_share_the_one_divider_a_macro_leaves(tmp_path: Path) -> None:
    app = _DIVIDER_MACRO + "".join(
        f'&DIV({n}) {{ status = "okay"; clock-div = <2>; }};\n' for n in range(9, 16)
    )
    code, output, overlay = _generate(
        tmp_path, "one-divider", app, _pwm(("P9.6", "1kHz"), ("P10.4", "4Hz"))
    )
    assert code == 0, output
    generated = overlay.split("&DIV(15)", 1)[1]
    assert generated.count("clocks = <&peri0_group0_16bit_8>;") == 2
    assert re.search(
        r"&peri0_group0_16bit_8 \{\s*status = \"okay\";\s*"
        r"clock-div = <382>;",
        generated,
    )


def test_a_reserved_counter_may_keep_the_pinctrl_label_pwm_would_use(
    tmp_path: Path,
) -> None:
    """The overlay keeps pwm0_0 with its own pwm0_0_default_custom; P9.6 gets
    pwm1_1, so code generation must not add that label again."""
    app = (
        (_APP_PWM0_0 % ("tcpwm0_0", "pwm0_0"))
        .replace("app_pwm:", "pwm0_0_default_custom:")
        .replace("&app_pwm", "&pwm0_0_default_custom")
    )
    code, output, overlay = _generate(
        tmp_path, "app-pwm-label", app, _pwm(("P9.6", "1kHz"))
    )
    assert code == 0, output
    assert "&pwm1_1 {" in overlay.split("&peri0_group0_16bit_15 {", 1)[1]


def test_a_reserved_counter_may_keep_the_pinctrl_label_through_a_macro(
    tmp_path: Path,
) -> None:
    """As above, with the counter and the label spelled by macros: only the
    preprocessed devicetree shows them."""
    app = (
        "#define COUNTER(n) tcpwm##n\n"
        "#define PWM(n) pwm##n\n"
        "#define CUSTOM(n) pwm##n##_default_custom\n"
    ) + (
        (_APP_PWM0_0 % ("COUNTER(0_0)", "PWM(0_0)"))
        .replace("app_pwm:", "CUSTOM(0_0):")
        .replace("&app_pwm", "&CUSTOM(0_0)")
    )
    code, output, overlay = _generate(
        tmp_path, "app-pwm-macro-label", app, _pwm(("P9.6", "1kHz"))
    )
    assert code == 0, output
    assert "esphome_pwm_p9_6: &pwm1_1 {" in overlay


@pytest.mark.parametrize("pwm_first", [False, True])
def test_the_app_overlay_may_refer_to_other_builders_nodes(
    tmp_path: Path, pwm_first: bool
) -> None:
    """The ADC's zephyr,user node comes from an overlay builder, after the app
    overlay, in either YAML order."""
    app = "/ { aliases { adc-user = &{/zephyr,user}; }; };\n"
    parts = [_adc("P10.2"), _pwm(("P9.6", "1kHz"))]
    if pwm_first:
        parts.reverse()
    code, output, overlay = _generate(
        tmp_path, "app-user-alias", app, {**parts[0], **parts[1]}
    )
    assert code == 0, output
    assert "esphome_pwm_p9_6: &pwm0_0 {" in overlay


def test_counters_are_chosen_for_the_one_divider_a_macro_leaves(
    tmp_path: Path,
) -> None:
    """With one free divider, P10.4 takes TCPWM0 counter 0 and P9.6 and P6.0
    16-bit counters, so that all three share ratio 2."""
    app = _DIVIDER_MACRO + "".join(
        f'&DIV({n}) {{ status = "okay"; clock-div = <2>; }};\n' for n in range(9, 16)
    )
    code, output, overlay = _generate(
        tmp_path,
        "one-divider-three-pins",
        app,
        _pwm(("P9.6", "1kHz"), ("P10.4", "4Hz"), ("P6.0", "130890Hz")),
    )
    assert code == 0, output
    generated = overlay.split("&DIV(15)", 1)[1]
    for label in ("pwm0_0", "pwm1_1", "pwm1_8"):
        assert f"&{label} {{" in generated
    assert generated.count("clocks = <&peri0_group0_16bit_8>;") == 3
    assert re.search(
        r"&peri0_group0_16bit_8 \{\s*status = \"okay\";\s*clock-div = <2>;",
        generated,
    )


def test_the_app_overlay_may_reference_the_generated_pinctrl(tmp_path: Path) -> None:
    app = "/ { aliases { pwm-pin = &pwm0_0_default_custom; }; };\n"
    code, output, _ = _generate(tmp_path, "forward-ref", app, _pwm(("P9.6", "1kHz")))
    assert code == 0, output


@pytest.mark.parametrize(
    "app",
    [
        "/ { aliases { test-pwm = &esphome_pwm_p9_6; }; };\n",
        """/ { pwmleds { compatible = "pwm-leds"; status = "disabled";
  led { pwms = <&esphome_pwm_p9_6 0 1000000 0>; }; }; };\n""",
    ],
    ids=["alias", "pwms"],
)
def test_the_app_overlay_may_reference_the_pwm_output_label(
    tmp_path: Path, app: str
) -> None:
    code, output, overlay = _generate(
        tmp_path, "output-label-ref", app, _pwm(("P9.6", "1kHz"))
    )
    assert code == 0, output
    assert "esphome_pwm_p9_6: &pwm0_0 {" in overlay


@pytest.mark.parametrize(
    ("name", "app", "components", "error"),
    [
        (
            "spi-clock",
            """
#include <zephyr/dt-bindings/pinctrl/ifx_cat1-pinctrl.h>
&pinctrl {
  radar_mosi: radar_mosi {
    pinmux = <DT_CAT1_PINMUX(12, 0, HSIOM_SEL_ACT_8)>; drive-push-pull; };
  radar_miso: radar_miso {
    pinmux = <DT_CAT1_PINMUX(12, 1, HSIOM_SEL_ACT_8)>; input-enable; };
  radar_clk: radar_clk {
    pinmux = <DT_CAT1_PINMUX(12, 2, HSIOM_SEL_ACT_8)>; drive-push-pull; };
};
&scb6 {
  compatible = "infineon,spi";
  pinctrl-0 = <&radar_mosi &radar_miso &radar_clk>;
  pinctrl-names = "default";
};
""",
            {
                "spi": {"interface": "scb6", "miso_pin": "P12.1", "mosi_pin": "P12.0"},
                **_pwm(("P12.2", "1kHz")),
            },
            "PWM pin P12.2 is also used by 'scb6'",
        ),
        (
            "unlabeled-pwm",
            """
&tcpwm1_1 {
  status = "okay";
  pwm-extra {
    compatible = "infineon,tcpwm-pwm";
    #pwm-cells = <3>;
    status = "okay";
    pinctrl-0 = <&p9_6_tcpwm1_line>;
    pinctrl-names = "default";
  };
};
""",
            _pwm(("P9.6", "1kHz")),
            "PWM pin P9.6 is also used by '/",
        ),
        (
            "uart-reenabled",
            '&scb1 { status = "okay"; };\n',
            _adc("P10.0"),
            "ADC pin P10.0 is also used by 'scb1'",
        ),
        (
            "adc-channel",
            "&adc0 { channel@2 { zephyr,acquisition-time = <0>; }; };\n",
            {**_adc("P10.2"), **_pwm(("P9.6", "1kHz"))},
            None,
        ),
        (
            "adc-channel-by-path-after-pwm",
            "&{/soc/adc@409d0000/channel@2} { zephyr,acquisition-time = <0>; };\n",
            {**_pwm(("P9.6", "1kHz")), **_adc("P10.2")},
            None,
        ),
    ],
)
def test_ownership_is_checked_on_the_final_devicetree(
    tmp_path: Path, name: str, app: str, components: dict, error: str | None
) -> None:
    code, output, _ = _generate(tmp_path, name, app, components)
    if error is None:
        assert code == 0, output
    else:
        assert code != 0
        assert error in output, output
