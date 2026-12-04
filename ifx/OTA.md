# MCUboot and native OTA

`framework: advanced: bootloader: mcuboot` builds MCUboot in front of the
app. Native ESPHome OTA (`ota: - platform: esphome`) then uploads signed
images that MCUboot swaps in. **This is not hardware-qualified yet.** Follow
[hardware testing](HARDWARE_TESTING.md) and the current OTA issue before you
program a kit.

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
reports the size against this limit and fails above it.

After every build, ESPHome reads MCUboot's and the app's devicetrees. The
build fails if they disagree or if any two partitions on the internal flash
overlap. This includes the boot, storage and `zephyr,settings-partition`
partitions, for example from a user `overlays:` entry.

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
`signing_key` is relative to the YAML file.

Key-file `kconfig_options` are rejected (`SB_CONFIG_BOOT_SIGNATURE_KEY_FILE`,
`BOOT_SIGNATURE_KEY_FILE`, `MCUBOOT_SIGNATURE_KEY_FILE`). After the build,
ESPHome checks that sysbuild, MCUboot and the app signing all used the
configured key. `insecure_development_key: true` logs a warning at
validation and names the development key after the build. The CI fixture
[`ota-ci.yaml`](ota-ci.yaml) uses it; never flash such a build to a device
that should reject test images.

## Downloads

MCUboot does not boot the unsigned `zephyr.hex`, so MCUboot builds do not
offer it. The build writes `zephyr.factory.hex` next to the app. It holds
MCUboot, the CM0+ image and the signed app; any overlap fails the merge.
Program it with a debug probe as described in
[hardware testing](HARDWARE_TESTING.md). A build with
`--skip-bootloader` writes no factory HEX, because its MCUboot image may be
stale. `zephyr.signed.bin` is the image for OTA.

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
