# MCUboot and native OTA

`framework: advanced: bootloader: mcuboot` builds MCUboot in front of the
app. Native ESPHome OTA (`ota: - platform: esphome`) then uploads signed
images that MCUboot swaps in. The required native network OTA hardware gates
passed on the CY8CKIT-062S2-AI on 2026-12-06 using fresh, privately signed
images built from commit `65d5ca11f`. Results and integration status are tracked
in [#42](https://github.com/ederjc/esphome/issues/42); fork CI and independent
review are still required before merging the stack-size fix.

## Network OTA hardware status

The run verified a confirmed v1-to-v2 upload, wrong Noise-key and corrupted
transfer rejection, unconfirmed v3 rollback to confirmed v2, an interrupted
transfer followed by a successful full upload, and swap resume after XRES and
a switched DUT-supply interruption. The rollback upload that previously
faulted at the MPU stack guard completed without that fault. The corrupted
transfer was rejected with an MD5 mismatch. A separate `esphome upload` run
using explicit `--file` and `--device` options also confirmed v2; YAML
configuration discovery was not exercised.

After each run, the approved core-smoke recovery image produced three fresh
heartbeats. The settings region changed during testing, then was restored and
verified byte-for-byte against the preflight snapshot. The final bench state
was verified with the DUT off, PICO_PROBE held in reset and all relays open.

The tentacle v0.7 USB data lines may back-power the DUT. The swap interruption
test demonstrated MCUboot restarting and resuming the update, but it does not
prove a complete cold-power reset. A supplementary network test of unsigned
image rejection did not capture its expected explicit rejection log; the
confirmed v2 image remained active without a swap, so that test is not claimed
as a pass. Signature rejection was separately verified in the SWD-staged
tests linked above.

Follow [hardware testing](HARDWARE_TESTING.md) and the current OTA issue before
you program a kit. Private test images, signing material and raw console logs
are not published.

## Zephyr version

MCUboot builds need Zephyr tag `ifx-psoc6-v4.5.0-ota.2` or a later tag that
contains it, such as `ifx-psoc6-v4.5.0-int.1` in [`ota-ci.yaml`](ota-ci.yaml)
(see [Zephyr reference](README.md#zephyr-reference)). From `ota.2`, the app's clock driver resets
the FLL MCUboot leaves running before it reconfigures `path_mux0`. Before
it, cyhal lowered the flash wait states to the 8 MHz IMO value while the
core still ran at 100 MHz, and the app hit a BusFault on its first boot
from MCUboot.

## Flash layout

MCUboot uses swap-using-offset with 16 KiB logical sectors over the 512-byte
flash rows.

| Partition | Address | Size |
| --- | --- | --- |
| MCUboot, with the CM0+ image at its start | `0x10000000` | `0x20000` |
| Slot 0, the running app | `0x10020000` | `0xE4000` |
| Slot 1, the upload and the rollback image | `0x10104000` | `0xE8000` |
| Settings (ZMS) | `0x101F0000` | `0x10000` |

The app image can be at most **858,624 bytes**. MCUboot could swap in
868,352 bytes, but imgtool reserves three status writes per logical sector
where swap-using-offset needs two, so it refuses larger images. The build
reports the size against this limit and fails above it. The limit follows
`MCUBOOT_EXTRA_IMGTOOL_ARGS` (by default `--max-sectors 58`), parsed as
imgtool parses it: `-M58`, `-M 58`, `-cM58` and `--max-sectors=58` all count.

After every build, ESPHome reads MCUboot's and the app's devicetrees. The
build fails if they disagree or if partitions on the internal flash overlap.
It finds partitions as Zephyr's flash map does, wherever they are in the
devicetree: the boot, storage and `zephyr,settings-partition` partitions, and
any other, for example from a user `overlays:` entry. Like the flash map, it
compares them by flash device and offset: a fixed partition under the flash
controller and the slots under its flash share one device. A
`zephyr,settings-partition` outside the flash map also fails the build.

A partition may lie wholly inside another partition that contains it in the
devicetree, such as an NVS area inside `storage_partition`. Nothing may
overlap MCUboot or a slot, including the swap status in its trailer.

## Signing key

MCUboot accepts only images signed with the key it was built with. Without
a configured key, Zephyr uses MCUboot's published development key
(`root-ec-p256.pem`), and then anyone can sign firmware the device boots. An
MCUboot build therefore needs exactly one of these options:

```yaml
infineon:
  variant: CY8C624A
  framework:
    advanced:
      bootloader: mcuboot
      # Production: your private ECDSA P-256 key in PEM format
      signing_key: keys/my-device.pem
      # Or, for test builds only:
      # insecure_development_key: true
```

Create a key with `imgtool keygen -t ecdsa-p256 -k keys/my-device.pem`.
Keep it out of version control and back it up: a device accepts updates
only from that key, and you can replace MCUboot only with a debug probe.
A relative `signing_key` path is relative to the YAML file.

Key-file `kconfig_options` are rejected (`SB_CONFIG_BOOT_SIGNATURE_KEY_FILE`,
`BOOT_SIGNATURE_KEY_FILE`, `MCUBOOT_SIGNATURE_KEY_FILE`), and so are
`--key`, `--fix-sig` and `--fix-sig-pubkey` in `MCUBOOT_EXTRA_IMGTOOL_ARGS`,
in any form: Zephyr passes those arguments after its own `--key`, so imgtool
would sign with theirs. After the build, ESPHome checks that sysbuild,
MCUboot and the app signing all used the configured key. Then it runs the
build's `imgtool verify` with MCUboot's key on `zephyr.signed.bin` and
`zephyr.signed.hex`. `insecure_development_key: true` logs a warning at
validation and names the development key after the build. The CI fixture
[`ota-ci.yaml`](ota-ci.yaml) uses it; never flash such a build to a device
that should reject test images.

`MCUBOOT_GENERATE_CONFIRMED_IMAGE` is rejected at validation, and a build
whose app `.config` still enables it fails before anything is recorded. The
pinned imgtool pads a confirmed image to the size of the larger slot 1
(0xE8000), so flashing `zephyr.signed.confirmed.hex` would write its trailer
at 0x10107C00 and 0x10107FF0, inside slot 1. ESPHome confirms the running
image itself (see [Confirmation and rollback](#confirmation-and-rollback)).

## Downloads

MCUboot does not boot the unsigned `zephyr.hex`, so MCUboot builds, as
recorded in the app's `.config`, never offer it. The build writes `zephyr.factory.hex` next to the app. It holds
MCUboot, the CM0+ image and the signed app; any overlap fails the merge.
Program it with a debug probe as described in
[hardware testing](HARDWARE_TESTING.md). A build with
`--skip-bootloader` writes no factory HEX, because its MCUboot image may be
stale. `zephyr.signed.bin` is the image for OTA.

A build that fails a slot, signing or key check deletes its signed images
and the factory HEX, so nothing that failed a check can be downloaded,
flashed or uploaded. A build that passes records the SHA-256 of every signed
image it wrote (`zephyr.signed*.bin` and `.hex`, including confirmed images)
and of the factory HEX in `esphome-validated.json` next to the app. Before
recording, it reads every one of those HEX files: a signed HEX may only
write into slot 0 and the factory HEX only into MCUboot's partition and
slot 0, at the addresses the app's devicetree gives them. A partition an
overlay puts between MCUboot and slot 0 is outside both. A HEX that writes
anywhere else, or that cannot be read, fails the build like any other check.

- Every `west flash` runner ESPHome starts refuses an MCUboot build unless the
  HEX and BIN files the app's `runners.yaml` names are signed and match that
  record. Otherwise a runner such as pyOCD would fall back to the unsigned
  `zephyr.elf`, which MCUboot rejects. A BIN-only build only needs its BIN.
- A network upload (`platform: esphome` or `web_server`) of the build's own
  `zephyr.signed.bin` needs a matching record, so a build interrupted before
  its checks is never sent. An explicit `--file` is sent as given.
- The dashboard download list (`get_download_types()`) offers the factory
  HEX, `zephyr.signed.hex` and `zephyr.signed.bin` only while they match the
  record, so it offers nothing from a build interrupted after signing. A
  factory HEX without a matching record falls back to a matching signed HEX.
  It never offers an MCUboot build's `zephyr.uf2` or serial DFU package
  (`firmware.zip`), which hold the unsigned app.

Recompile to flash or upload again. The PSoC 6 build itself still needs both
signed images, which it verifies and merges into the factory HEX.

Known gaps, accepted for now:

- UF2 files a runner may name (`uf2_file` in `runners.yaml`) are not checked
  against the record. No PSoC 6 runner uses UF2.
- The dashboard's download list and handler belong to
  [device-builder](https://github.com/esphome/device-builder), not ESPHome,
  and do not check the record. Besides what `get_download_types()` returns,
  the list adds, whenever they exist in the build directory (the app's
  directory), `firmware.elf` and an nRF52-style mcumgr update image
  `zephyr/app_update.bin`. The handler serves any file in the build directory
  requested by name.
- Uploads with mcumgr (SMP over BLE or UDP) do not go through ESPHome and
  do not check the record. Upload only the `zephyr.signed.bin` of a build
  that passed.

## Confirmation and rollback

MCUboot marks a newly swapped-in image as on trial. If the image is not
confirmed before the next reset, MCUboot swaps the previous image back. Every
MCUboot build confirms its image, with or without `ota:`:

- with `safe_mode:`, after `boot_is_good_after` (default 1 minute);
- without `safe_mode:`, at startup, so there is no rollback.

While the running image is unconfirmed, slot 1 holds the image MCUboot rolls
back to. Native OTA therefore refuses a new upload with an "update busy"
error and logs why. Wait until `safe_mode` confirms the image, then retry.
An image programmed with a debug probe also starts unconfirmed.
