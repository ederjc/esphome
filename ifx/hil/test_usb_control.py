"""USB endpoint halt and bus-reset recovery on the PSoC 6 kit."""

from __future__ import annotations

from contextlib import ExitStack
import time

import serial

from .bench import Bench
from .usb import USB_CDC_PID, USB_CDC_VID, echo_bytes, wait_for_cdc_port


def test_usb_cdc_halt_and_bus_reset(bench: Bench, build, evidence) -> None:
    import usb.core
    import usb.util

    image = build(
        "tests/components/infineon/test-usb-cdc-echo.zephyr.yaml",
        "psoc6-usb-cdc-echo",
    )
    capture = bench.boot_and_capture(
        image,
        "USB CDC echo ready",
        10,
        lambda c: c.count("USB CDC echo heartbeat") >= 1,
    )
    assert not capture.errors(), capture.errors()
    port_name = wait_for_cdc_port()
    devices = list(
        usb.core.find(find_all=True, idVendor=USB_CDC_VID, idProduct=USB_CDC_PID)
    )
    assert len(devices) == 1, "Expected exactly one reserved PSoC 6 CDC device"
    device = devices[0]
    with ExitStack() as cleanup:
        cleanup.callback(usb.util.dispose_resources, device)
        configuration = device.get_active_configuration()
        interfaces = [interface.bInterfaceNumber for interface in configuration]
        endpoints = [
            endpoint.bEndpointAddress
            for interface in configuration
            if interface.bInterfaceClass == 0x0A
            for endpoint in interface
            if usb.util.endpoint_type(endpoint.bmAttributes)
            == usb.util.ENDPOINT_TYPE_BULK
        ]
        assert len(endpoints) == 2
        data_interface = next(
            interface.bInterfaceNumber
            for interface in configuration
            if interface.bInterfaceClass == 0x0A
        )
        for interface in interfaces:
            if device.is_kernel_driver_active(interface):
                device.detach_kernel_driver(interface)
                cleanup.callback(device.attach_kernel_driver, interface)
        usb.util.claim_interface(device, data_interface)
        cleanup.callback(usb.util.release_interface, device, data_interface)
        for endpoint in endpoints:
            for _ in range(32):
                assert (
                    bytes(device.ctrl_transfer(0x82, 0, 0, endpoint, 2, timeout=2000))
                    == b"\x00\x00"
                )
        payload = bytes(range(256))
        out_endpoint = next(ep for ep in endpoints if ep & 0x80 == 0)
        in_endpoint = next(ep for ep in endpoints if ep & 0x80 != 0)
        for endpoint in endpoints:
            device.ctrl_transfer(0x02, 3, 0, endpoint, timeout=2000)
            assert (
                bytes(device.ctrl_transfer(0x82, 0, 0, endpoint, 2, timeout=2000))
                == b"\x01\x00"
            )
            device.ctrl_transfer(0x02, 1, 0, endpoint, timeout=2000)
            assert (
                bytes(device.ctrl_transfer(0x82, 0, 0, endpoint, 2, timeout=2000))
                == b"\x00\x00"
            )
            for offset in range(0, len(payload), 64):
                chunk = payload[offset : offset + 64]
                assert device.write(out_endpoint, chunk, timeout=2000) == len(chunk)
                response = bytearray()
                deadline = time.monotonic() + 5
                while len(response) < len(chunk) and time.monotonic() < deadline:
                    response.extend(
                        device.read(
                            in_endpoint,
                            len(chunk) - len(response),
                            timeout=2000,
                        )
                    )
                assert bytes(response) == chunk, (
                    f"Echo mismatch after clearing endpoint {endpoint:#x}, "
                    f"offset {offset}: {bytes(response)!r}"
                )
    device.reset()
    usb.util.dispose_resources(device)
    port_name = wait_for_cdc_port()
    with serial.Serial(port_name, 115200, timeout=0.25, write_timeout=2) as port:
        assert echo_bytes(port, payload) == payload
    evidence(
        image,
        boot_marker=capture.marker,
        halted_and_cleared_endpoints=endpoints,
        short_control_requests=64,
        bus_reset_echo_bytes=len(payload),
    )
