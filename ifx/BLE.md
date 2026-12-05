# BLE scanning on the CY8CKIT-062S2-AI (M3c)

`zephyr_ble_tracker` scans for BLE advertisements through the Zephyr
Bluetooth host and the kit's Murata Type 1YN (CYW43439) controller. It
implements the shared `ble_device_base` BLEHub contract, so the
platform-neutral consumers work unchanged: `ble_presence`, `ble_rssi`,
`ble_scanner`, `xiaomi_ble` sensors and the `on_ble_*` automations. It only
scans. It has no GATT client, connections or advertising, and it does not
support `bluetooth_proxy`.

**Status:** compile-verified with Wi-Fi in the same image. Passive scanning
with `ble_presence` and `ble_rssi` passed on hardware in a BLE-only image (no
Wi-Fi). Wi-Fi coexistence, active scanning and scan response merging have not
been verified on hardware; see [Verification status](#verification-status).

## Configuration

```yaml
zephyr_ble_tracker:
  scan_parameters:
    interval: 100ms   # default
    window: 30ms      # default; 30 % duty cycle leaves the radio mostly to Wi-Fi
    duration: 5min    # on_scan_end period (continuous) or one-shot length
    active: true      # default; false skips scan requests and scan responses
    continuous: true  # default

binary_sensor:
  - platform: ble_presence
    service_uuid: "181A"
    name: Beacon present
```

The schema, triggers and `zephyr_ble_tracker.start_scan` / `stop_scan` actions
match `rp2_ble_tracker`, `bk72xx_ble_tracker` and `ln882h_ble_tracker`. The
compile fixture is
[`tests/components/infineon/test-ble.zephyr.yaml`](../tests/components/infineon/test-ble.zephyr.yaml).
It enables Wi-Fi, the tracker, `ble_presence`, `ble_rssi`, `ble_scanner`, a
`xiaomi_lywsd03mmc` sensor, advertisement and scan-end automations, and a
one-shot passive scan button. It is a build check only; do not flash it.

### Naming

The component uses the Zephyr host API (`bt_enable`, `bt_le_scan_start`), not an
Infineon API. It is therefore named after the host, like `zephyr_ble_server`,
and follows the `<platform>_ble_tracker` pattern of the other non-ESP32
trackers. It is accepted on any Zephyr variant that declares the `ble`
transport (the `zephyr_ble_server` rule), but the variant must wire its
controller. Only CY8C624A on `cy8ckit_062s2_ai` is compiled here. The
standalone `nrf52:` platform is rejected until someone builds and tests it.

## Design

- **Enable:** `hci_uart_infineon.c` powers the controller (BT_REG_ON) and
  downloads its patch synchronously within `bt_enable()`. This includes fixed
  sleeps of 300 ms, 500 ms and 270 ms, even when a callback is supplied. The
  tracker therefore calls `bt_enable()` once in a separate 2 KiB thread at main
  thread priority, and `loop()` waits for `bt_is_ready()`. If
  `zephyr_ble_server` is also configured, its setup enables the stack first and
  the tracker reuses it.
- **Reports:** the scan callback runs in the host's RX thread. It copies the
  address, RSSI, type and up to 31 bytes of legacy advertising data into a
  32-entry `k_msgq` and wakes the main loop only when the queue becomes
  non-empty. Each loop pass delivers at most 8 reports to the shared
  `ScanResponseMerger` and `AdvDispatcher`. If more are queued, it requests
  another pass at once, so Wi-Fi, the API and timers run between batches.
  When the queue is full, reports are counted and the count is logged at
  warning level at each scan end.
- **Scan response merging:** the Zephyr host reports an advertisement and its
  scan response separately. During an active scan, scannable `ADV_IND` and
  `ADV_SCAN_IND` reports are held until their `SCAN_RSP` arrives. They are
  then delivered as one frame, matching ESP-IDF and the other trackers.
- **Scan control:** the continuous/one-shot state machine, the start-retry
  floor, the OTA pause and resume, and the runtime active/passive switch are
  ported from `rp2_ble_tracker`. The scan uses no duplicate filter, because
  presence and RSSI consumers need every report.
- **Intent and re-entrancy:** the tracker records whether scanning is wanted
  separately from whether the controller is scanning, and only (re)starts the
  controller while it is wanted. Automations run synchronously while reports
  are delivered and while `on_scan_end` fires. When one of them calls
  `stop_scan` or `start_scan`, the intent changes at once, but the controller
  change waits until that delivery returns, so start/stop automations cannot
  recurse. `scan_running()` reports false as soon as a stop is requested, so
  a `start_scan` action after it restarts the scan. Delivery stops after the
  report that requested a stop. A stop requested from `on_scan_end` ends the
  period that just ended, without a second `on_scan_end`, and cancels a
  restart requested before that stop was applied. Reports still
  queued from a stopped scan are dropped.
- **Mode switch:** a running scan switches between active and passive by
  stopping and restarting the controller scan. The new mode is kept only if
  the restart succeeds. Otherwise the old mode is kept, the scan is marked
  stopped (`on_scan_end` fires), the request returns false, and the loop
  retries the start in the old mode after the retry floor. The request is
  synchronous: during delivery to a running scan it is refused (false),
  because the controller cannot restart there. An idle scanner takes the new
  mode at once.
- **Seam:** all Zephyr calls are in `bt_host_zephyr.cpp` behind `bt_host.h`.
  The host C++ tests run the scan state machine against a fake controller.
- **Address:** `get_adapter_mac()` reports the host identity address, most
  significant byte first.

## Kit wiring and controller firmware

The pins come from the Infineon kit BSP,
[TARGET_CY8CKIT-062S2-AI `config/design.modus`](https://github.com/Infineon/TARGET_CY8CKIT-062S2-AI/blob/0222555dfe4086ae44d92e379bfb7a2a7971cb5d/config/design.modus),
which defines the `LBEE5KL1YN` (CYW43439KUBG) module and its `connectivity_bt`
personality:

| Signal | Pin | BSP name | Use |
| --- | --- | --- | --- |
| UART RX (host) | P3.0 | `CYBSP_BT_UART_RX` | SCB2 RX |
| UART TX (host) | P3.1 | `CYBSP_BT_UART_TX` | SCB2 TX |
| UART RTS | P3.2 | `CYBSP_BT_UART_RTS` | SCB2 RTS (hardware flow control) |
| UART CTS | P3.3 | `CYBSP_BT_UART_CTS` | SCB2 CTS |
| BT_REG_ON | P3.4 | `CYBSP_BT_POWER` | `bt-reg-on-gpios`, active high |
| BT device wake | P3.5 | `CYBSP_BT_DEVICE_WAKE` | not used |
| BT host wake | P4.0 | `CYBSP_BT_HOST_WAKE` | not used |

The BSP leaves both wake pins unconnected in the Bluetooth personality, and
the Zephyr H4 driver has no low-power wake handling. The board devicetree
therefore omits them, as Zephyr's same-SoC `cy8cproto_062_4343w` board does. Wi-Fi keeps
SDIO on P2.0 to P2.5, WL_REG_ON on P2.6 and its host wake on P4.1. The two
radios use separate power-enable pins.

The `cy8ckit_062s2_ai` board in the Zephyr fork (see below) describes this
wiring: the `infineon,uart` SCB2 bus with `zephyr,bt-hci-uart` and
`infineon,bt-hci-uart` children, a 3 Mbaud firmware download and the
`zephyr,bt-hci` chosen node. Its `Kconfig.defconfig` defaults
`CONFIG_CYW43439` and `CONFIG_CYW43439_MURATA_1YN` when Bluetooth is enabled,
which select the patch in hal_infineon's btstack-integration.

When `zephyr_ble_tracker` or `zephyr_ble_server` is configured,
`esphome/components/infineon/zephyr_variants/cy8c624a.py` requests `west blobs fetch hal_infineon` for one file:
`img/bluetooth/firmware/COMPONENT_43439/COMPONENT_MURATA-1YN/bt_firmware.hcd`.
This is a 4,857-byte controller patch, version 4.1.1 (SHA-256 `d19812c1…`). It is
listed in
[hal_infineon `zephyr/module.yml`](https://github.com/zephyrproject-rtos/hal_infineon/blob/eae914ed1ad0b54af28191d13da9b8e98fb5cb2b/zephyr/module.yml)
under the module's redistributable blob license, `zephyr/blobs/license.txt`.
ESPHome fetches it once per framework revision, as it does the Wi-Fi blobs.
If the file is missing, the build still links an empty patch with only a CMake
warning. Check that the build log contains
`generate include of blob Bluetooth file`.

### Zephyr board branch

ESPHome adds no Bluetooth devicetree overlay; it relies on the board change on
[`ederjc/zephyr` `feat/psoc6-cyw43439-bt`](https://github.com/ederjc/zephyr/tree/feat/psoc6-cyw43439-bt)
(`d50334b0424`, based on `ifx/v4.5.0`). It adds the `uart2`/SCB2 HCI node, the
`zephyr,bt-hci` chosen node and a `Kconfig.defconfig` that defaults the AIROC
part and module to `CYW43439` and `CYW43439_MURATA_1YN`.

On that branch, the upstream `samples/bluetooth/observer` sample builds for
`cy8ckit_062s2_ai` without an overlay and pulls in the Murata 1YN patch.

That branch is merged into `ifx/v4.5.0`
([ederjc/zephyr#5](https://github.com/ederjc/zephyr/pull/5)) and is part of the
integration tag `ifx-psoc6-v4.5.0-int.1` that the fixtures use. Older tags,
such as `ifx-psoc6-v4.5.0-core.1`, lack it: with them a Bluetooth build has no
`zephyr,bt-hci` chosen node and the Zephyr build stops with
`static assertion failed: "Missing DT chosen property for HCI"`. Use `int.1` or a
later tag. The blob request stays in ESPHome, because Zephyr does not fetch
blobs itself.

## Sizes

Build sizes (`arm-zephyr-eabi-size`), measured on Zephyr
`ifx-psoc6-v4.5.0-core.1` while ESPHome still added the Bluetooth overlay. That
tag no longer builds Bluetooth, so these figures are historical:

| Fixture | text | data | bss | Flash used | RAM used |
| --- | ---: | ---: | ---: | ---: | ---: |
| `test-wifi.zephyr.yaml` | 490,824 | 4,452 | 189,636 | 495,280 B (24.4 %) | 196,184 B (18.7 %) |
| `test-ble.zephyr.yaml` | 528,544 | 5,300 | 203,568 | 533,848 B (26.3 %) | 206 KB (20.1 %) |

Bluetooth and the BLE consumers add about 38 KB of flash and 14 KB of RAM. This
includes the 2 KiB enable-thread stack and the 1.3 KiB report queue. The
tracker does not change `CONFIG_BT_RX_STACK_SIZE` (1200 by default), because
`zephyr_ble_server` requires a different value. `CONFIG_BT_HOST_CRYPTO` stays at
its default.

## Verification status

| Item | Status |
| --- | --- |
| Config validation, variant/board gating, no Bluetooth overlay, blob request | Unit tests in `tests/unit_tests/components/zephyr/test_zephyr_ble_tracker.py` |
| Codegen of scan parameters, `BT` and `BT_OBSERVER` | Unit tests |
| Hub-provider table | `tests/component_tests/ble_device_base/test_hub_binding.py` |
| Scan control: stop or restart from `on_ble_advertise` and `on_scan_end` (including the `start_scan` action helper), no `on_scan_end` recursion, bounded drain, truthful mode-switch results and failure recovery | Host C++ tests, `script/cpp_unit_test.py zephyr_ble_tracker` (`tests/components/zephyr_ble_tracker/`) |
| Wi-Fi + tracker + consumers link into one image | Compile, fork CI step "Compile the PSoC 6 Wi-Fi + BLE scanner fixture" |
| Board DTS branch builds Zephyr's observer sample | Local build only |
| Controller power-up, patch download, `bt_enable()` success | Hardware, BLE-only image (see below) |
| Passive continuous scan: `ble_presence` on/off, `ble_rssi`, `on_scan_end` | Hardware, BLE-only image (see below) |
| `ble_scanner` text sensor | **Hardware pending** (not in the BLE-only image) |
| Scan response merge and active/passive switch | **Hardware pending** |
| Wi-Fi throughput and API stability while scanning (combo-chip coexistence) | **Hardware pending**; Wi-Fi + BLE images reset on the bench supply ([#38](https://github.com/ederjc/esphome/issues/38)) |
| Enable-thread stack margin, queue drops in busy RF environments | **Hardware pending**; no drop warnings on the bench (below) |
| `zephyr_ble_server` together with the tracker | Not built |

### Hardware results

BLE-only bench image: the tracker in passive continuous mode (`window: 30ms`,
`interval: 100ms`, `duration: 30s`), `ble_presence` and `ble_rssi` on a
128-bit service UUID, no Wi-Fi or API. A BlueZ advertiser on the host
toggles on and off. Each run first checks that
presence stays off without the advertiser, then does 3 on/off cycles and a
601 s soak while advertising. After each run the recovery image was
restored and showed 3 heartbeats.

| ESPHome / Zephyr | Bluetooth wiring | on latency | off latency (`timeout: 20s`) | RSSI median | Soak |
| --- | --- | --- | --- | --- | --- |
| `c3b5444fb` / `core.1` | ESPHome overlay | 0.4–0.8 s | 19.4–19.8 s | −42 dBm | 1141 RSSI reports, 27 scan ends |
| `1d63f9356` / `int.1` | ESPHome overlay | 0.2–1.0 s | 19.4–19.8 s | −51 dBm | 1121 RSSI reports, 27 scan ends |
| `43ea4e07f` / `int.1` | Board DTS | 0.2–1.6 s | 19.8–20.0 s | −51 dBm | 1119 RSSI reports, 27 scan ends |

Every run had no false presence, no presence drop during the soak, no reboot,
no `[E]` line and no dropped-report warning. The controller reported the same
identity address in all three runs; whether other kits
report the same address is not known. One earlier BLE-only run reset during
the controller patch download, on the bench supply that also resets Wi-Fi
images (#38).

## Hardware test procedure

The OTA path is not qualified. Program over SWD only.

1. Post a reservation on [the bench issue](https://github.com/ederjc/esphome/issues/6),
   take `/tmp/ifxhome-cy8ckit-062s2-ai.lock` (the HIL suite takes it for
   you) and follow `ifx/HARDWARE_TESTING.md` and the `ifx/hil` README.
2. Create a bench YAML outside the repository (for example under `private/`)
   that includes the fixture's tracker and consumers. Set
   `wifi: ssid/password: !secret …` and `enable_on_boot: true`, and use
   `logger: level: DEBUG`. Point `ble_presence`/`ble_rssi` at a test advertiser.
   Phones rotate their address, so match on a service UUID:
   - In **nRF Connect** (Android or iOS), open *Advertiser* and create a legacy,
     connectable advertisement.
   - Add the Complete Local Name and the 16-bit service UUID `0x181A`.
   - Use `ble_presence: service_uuid: "181A"`.
   - A Linux host advertiser (BlueZ) with a custom 128-bit service UUID works
     the same way, in passive mode too, if the UUID is in the advertising data
     rather than the scan response. Give `ble_presence` and `ble_rssi` the
     128-bit UUID as `service_uuid:`.
   - A fixed-address beacon, or a Xiaomi LYWSD03MMC with its bind key, can
     use `mac_address:`.
3. Compile and program `zephyr.hex` with Infineon OpenOCD (`interface/kitprog3.cfg`,
   `target/infineon/cy8cxxa.cfg`, `adapter serial 0C24045A012D2400`). Open the
   KitProg3 console, resolved through `/dev/serial/by-id/`, at 115200 baud.
4. Check boot and enable:
   - The console shows `Enabling Bluetooth` and no `Bluetooth enable failed`.
   - The tracker's config dump shows `Bluetooth Ready: YES` and a non-zero
     identity address. Record the address, and whether it is the same on
     every boot.
   - `Scan started (active, window=30ms, interval=100ms)` follows within about
     3 s. Record the time from boot.
5. Check scanning:
   - `ble_adv` log lines appear for nearby devices.
   - The `ble_scanner` text sensor publishes JSON.
   - With the advertiser running, `Beacon present` turns on within a few
     seconds and `ble_rssi` reports plausible values (−30 to −90 dBm).
   - After the advertiser stops, presence turns off after `timeout`.
   - The advertiser's name, which is carried in the scan response when the
     advertising data is full, appears in active mode.
   - Press *One passive BLE scan*. One scan of `duration` runs with
     `Scan started (passive, …)`, then `BLE scan period ended`.
6. Check coexistence: with Wi-Fi connected and the scan running, connect
   Home Assistant or `esphome logs` over the API for 10 minutes. Record API
   disconnects and ping loss to the device. Compare with a period after
   `zephyr_ble_tracker.stop_scan`.
7. Record any `advertising reports dropped` warnings, the device count around
   the bench, heap use and any faults.
8. Restore `private/recovery/core-smoke-4aa14f2.hex`, confirm three
   heartbeats, close the console and release the reservation. Attach sanitized
   evidence to the PR. It must not contain credentials or addresses of
   third-party devices.

## Known risks

- **Controller address:** `BT_AIROC` selects `BT_HCI_SET_PUBLIC_ADDR`, but
  nothing sets an address. The controller may report its patch's default
  public address, which can be the same on every kit, or none. If it reports
  none, the host creates a static random identity. Scanning works either way.
  Identical addresses would matter for active scanning near several kits and
  for future connections.
- **Enable thread:** the 2 KiB stack has not been measured with the driver's
  firmware download path. Hardware runs should check it with the thread
  analyzer or by inspecting the stack.
- **Combo-chip coexistence:** the CYW43439 firmware arbitrates its shared
  2.4 GHz radio internally. The 30 % default duty cycle is conservative, but
  its effect on Wi-Fi is unmeasured.
- **Reserved pins:** nothing stops a YAML from also using P3.0 to P3.4 (or the
  Wi-Fi pins) as GPIO. Do not use them.
- **Legacy advertising only:** extended advertising (`BT_EXT_ADV`) is not
  enabled. Reports longer than 31 bytes are truncated.
