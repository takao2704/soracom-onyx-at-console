#!/usr/bin/env python3
"""Send AT commands to a Quectel EG25-G over USB bulk endpoints.

macOS may see the EG25-G USB interfaces without exposing /dev/cu.* ports when
the Quectel serial driver is not installed. This helper uses PyUSB directly.
"""

from __future__ import annotations

import argparse
import sys
import time
from dataclasses import dataclass

try:
    import usb.core
    import usb.util
except ImportError as exc:
    print(f"PyUSB is required: {exc}", file=sys.stderr)
    sys.exit(2)


DEFAULT_VID = 0x2C7C
DEFAULT_PID = 0x0125
DEFAULT_INTERFACE_ORDER = (2, 3, 1, 0, 4)
FINAL_TOKENS = (b"\r\nOK\r\n", b"\r\nERROR\r\n")


@dataclass(frozen=True)
class BulkPair:
    interface_number: int
    bulk_in: object
    bulk_out: object


def endpoint_direction(endpoint: object) -> int:
    return usb.util.endpoint_direction(endpoint.bEndpointAddress)


def endpoint_type(endpoint: object) -> int:
    return usb.util.endpoint_type(endpoint.bmAttributes)


def find_bulk_pair(configuration: object, interface_number: int) -> BulkPair | None:
    for interface in configuration:
        if interface.bInterfaceNumber != interface_number:
            continue

        bulk_in = None
        bulk_out = None
        for endpoint in interface:
            if endpoint_type(endpoint) != usb.util.ENDPOINT_TYPE_BULK:
                continue
            if endpoint_direction(endpoint) == usb.util.ENDPOINT_IN:
                bulk_in = endpoint
            elif endpoint_direction(endpoint) == usb.util.ENDPOINT_OUT:
                bulk_out = endpoint

        if bulk_in is not None and bulk_out is not None:
            return BulkPair(interface_number, bulk_in, bulk_out)
    return None


def flush_input(bulk_in: object) -> None:
    for _ in range(5):
        try:
            bulk_in.read(512, timeout=100)
        except usb.core.USBTimeoutError:
            return


def read_response(bulk_in: object, timeout_s: float) -> bytes:
    chunks: list[bytes] = []
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            chunk = bytes(bulk_in.read(512, timeout=250))
        except usb.core.USBTimeoutError:
            continue
        if not chunk:
            continue
        chunks.append(chunk)
        response = b"".join(chunks)
        if any(token in response for token in FINAL_TOKENS):
            return response
    return b"".join(chunks)


def send_command(pair: BulkPair, command: str, timeout_s: float) -> bytes:
    raw = command.encode("ascii")
    if not raw.endswith(b"\r"):
        raw += b"\r"

    flush_input(pair.bulk_in)
    pair.bulk_out.write(raw, timeout=1000)
    return read_response(pair.bulk_in, timeout_s)


def claim_pair(device: object, pair: BulkPair) -> None:
    usb.util.claim_interface(device, pair.interface_number)


def release_pair(device: object, pair: BulkPair) -> None:
    try:
        usb.util.release_interface(device, pair.interface_number)
    except usb.core.USBError:
        pass


def decode_response(response: bytes) -> str:
    return response.decode("utf-8", errors="replace").replace("\r\n", "\n").strip()


def probe_pair(device: object, pair: BulkPair, timeout_s: float) -> bool:
    claim_pair(device, pair)
    try:
        response = send_command(pair, "AT", timeout_s)
        return b"OK" in response
    finally:
        release_pair(device, pair)


def pick_pair(device: object, configuration: object, interface_number: int | None, timeout_s: float) -> BulkPair:
    if interface_number is not None:
        pair = find_bulk_pair(configuration, interface_number)
        if pair is None:
            raise RuntimeError(f"Interface {interface_number} does not have a bulk IN/OUT pair")
        return pair

    for candidate in DEFAULT_INTERFACE_ORDER:
        pair = find_bulk_pair(configuration, candidate)
        if pair is None:
            continue
        if probe_pair(device, pair, timeout_s):
            return pair

    raise RuntimeError("No AT-responsive EG25-G interface found")


def list_interfaces(configuration: object) -> None:
    for interface in configuration:
        endpoints = []
        for endpoint in interface:
            direction = "IN" if endpoint_direction(endpoint) == usb.util.ENDPOINT_IN else "OUT"
            kind = "bulk" if endpoint_type(endpoint) == usb.util.ENDPOINT_TYPE_BULK else "intr"
            endpoints.append(f"{hex(endpoint.bEndpointAddress)}:{direction}:{kind}")
        print(
            "interface={num} class=0x{cls:02x} subclass=0x{sub:02x} protocol=0x{proto:02x} endpoints={eps}".format(
                num=interface.bInterfaceNumber,
                cls=interface.bInterfaceClass,
                sub=interface.bInterfaceSubClass,
                proto=interface.bInterfaceProtocol,
                eps=",".join(endpoints),
            )
        )


def main() -> int:
    parser = argparse.ArgumentParser(description="Send AT commands to a Quectel EG25-G USB modem")
    parser.add_argument("commands", nargs="*", default=["AT"], help="AT command(s) to send, for example ATI AT+QCCID")
    parser.add_argument("--vid", type=lambda value: int(value, 0), default=DEFAULT_VID)
    parser.add_argument("--pid", type=lambda value: int(value, 0), default=DEFAULT_PID)
    parser.add_argument("-i", "--interface", type=int, help="USB interface number. Defaults to auto-probe.")
    parser.add_argument("--timeout", type=float, default=2.0, help="Response timeout per command in seconds")
    parser.add_argument("--list", action="store_true", help="List USB interfaces and exit")
    args = parser.parse_args()

    device = usb.core.find(idVendor=args.vid, idProduct=args.pid)
    if device is None:
        print(f"Device {args.vid:#06x}:{args.pid:#06x} not found", file=sys.stderr)
        return 1

    try:
        device.set_configuration()
    except usb.core.USBError:
        pass

    configuration = device.get_active_configuration()
    if args.list:
        list_interfaces(configuration)
        return 0

    try:
        pair = pick_pair(device, configuration, args.interface, args.timeout)
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    claim_pair(device, pair)
    try:
        print(f"Using interface {pair.interface_number}", file=sys.stderr)
        for command in args.commands:
            print(f">> {command}")
            response = send_command(pair, command, args.timeout)
            if response:
                print(decode_response(response))
            else:
                print("(no response)")
                return 1
    finally:
        release_pair(device, pair)

    return 0


if __name__ == "__main__":
    sys.exit(main())
