#!/usr/bin/env python3
"""Expose the EG25-G AT USB bulk interface as a local pseudo terminal.

Run this script in one terminal, then connect from another terminal with:

    screen /tmp/eg25-at 115200

The baud rate is ignored by the pseudo terminal but keeps screen's syntax
familiar. This does not install a macOS serial driver or create /dev/cu.*.
"""

from __future__ import annotations

import argparse
import os
import pty
import select
import signal
import sys
import termios
import threading
import time
import tty

try:
    import usb.core
    import usb.util
except ImportError as exc:
    print(f"PyUSB is required: {exc}", file=sys.stderr)
    sys.exit(2)


DEFAULT_VID = 0x2C7C
DEFAULT_PID = 0x0125
DEFAULT_INTERFACE_ORDER = (2, 3, 1, 0, 4)


class Bridge:
    def __init__(self, vid: int, pid: int, interface_number: int | None, symlink_path: str) -> None:
        self.vid = vid
        self.pid = pid
        self.interface_number = interface_number
        self.symlink_path = symlink_path
        self.stop_event = threading.Event()
        self.device = None
        self.bulk_in = None
        self.bulk_out = None
        self.claimed_interface = None
        self.master_fd = -1
        self.slave_fd = -1
        self.slave_path = ""
        self.usb_thread: threading.Thread | None = None

    def open_usb(self) -> None:
        self.device = usb.core.find(idVendor=self.vid, idProduct=self.pid)
        if self.device is None:
            raise RuntimeError(f"Device {self.vid:#06x}:{self.pid:#06x} not found")

        try:
            self.device.set_configuration()
        except usb.core.USBError:
            pass

        configuration = self.device.get_active_configuration()
        if self.interface_number is not None:
            candidates = (self.interface_number,)
        else:
            candidates = DEFAULT_INTERFACE_ORDER

        for candidate in candidates:
            pair = self.find_bulk_pair(configuration, candidate)
            if pair is None:
                continue
            bulk_in, bulk_out = pair
            usb.util.claim_interface(self.device, candidate)
            self.claimed_interface = candidate
            self.bulk_in = bulk_in
            self.bulk_out = bulk_out
            if self.interface_number is not None or self.probe_at():
                return
            self.release_usb()

        raise RuntimeError("No AT-responsive EG25-G interface found")

    def find_bulk_pair(self, configuration: object, interface_number: int) -> tuple[object, object] | None:
        for interface in configuration:
            if interface.bInterfaceNumber != interface_number:
                continue
            bulk_in = None
            bulk_out = None
            for endpoint in interface:
                endpoint_type = usb.util.endpoint_type(endpoint.bmAttributes)
                direction = usb.util.endpoint_direction(endpoint.bEndpointAddress)
                if endpoint_type != usb.util.ENDPOINT_TYPE_BULK:
                    continue
                if direction == usb.util.ENDPOINT_IN:
                    bulk_in = endpoint
                elif direction == usb.util.ENDPOINT_OUT:
                    bulk_out = endpoint
            if bulk_in is not None and bulk_out is not None:
                return bulk_in, bulk_out
        return None

    def probe_at(self) -> bool:
        assert self.bulk_in is not None
        assert self.bulk_out is not None
        self.flush_usb_input()
        self.bulk_out.write(b"AT\r", timeout=1000)
        deadline = time.monotonic() + 1.5
        chunks: list[bytes] = []
        while time.monotonic() < deadline:
            try:
                data = bytes(self.bulk_in.read(512, timeout=250))
            except usb.core.USBTimeoutError:
                continue
            chunks.append(data)
            if b"OK" in b"".join(chunks):
                return True
        return False

    def flush_usb_input(self) -> None:
        assert self.bulk_in is not None
        for _ in range(5):
            try:
                self.bulk_in.read(512, timeout=100)
            except usb.core.USBTimeoutError:
                return

    def open_pty(self) -> None:
        self.master_fd, self.slave_fd = pty.openpty()
        tty.setraw(self.slave_fd)
        tty.setraw(self.master_fd)
        self.slave_path = os.ttyname(self.slave_fd)

        try:
            if os.path.lexists(self.symlink_path):
                os.unlink(self.symlink_path)
            os.symlink(self.slave_path, self.symlink_path)
        except OSError as exc:
            raise RuntimeError(f"Could not create {self.symlink_path}: {exc}") from exc

    def start(self) -> None:
        self.open_usb()
        self.open_pty()
        self.usb_thread = threading.Thread(target=self.usb_to_pty, daemon=True)
        self.usb_thread.start()
        print(f"EG25-G AT interface {self.claimed_interface} is available at {self.symlink_path}", file=sys.stderr)
        print(f"Run: screen {self.symlink_path} 115200", file=sys.stderr)
        self.pty_to_usb()

    def usb_to_pty(self) -> None:
        assert self.bulk_in is not None
        while not self.stop_event.is_set():
            try:
                data = bytes(self.bulk_in.read(512, timeout=100))
            except usb.core.USBTimeoutError:
                continue
            except usb.core.USBError as exc:
                if not self.stop_event.is_set():
                    print(f"USB read failed: {exc}", file=sys.stderr)
                self.stop_event.set()
                return
            if data:
                try:
                    os.write(self.master_fd, data)
                except OSError:
                    self.stop_event.set()
                    return

    def pty_to_usb(self) -> None:
        assert self.bulk_out is not None
        while not self.stop_event.is_set():
            readable, _, _ = select.select([self.master_fd], [], [], 0.1)
            if not readable:
                continue
            try:
                data = os.read(self.master_fd, 512)
            except OSError:
                self.stop_event.set()
                break
            if not data:
                continue
            try:
                self.bulk_out.write(data, timeout=1000)
            except usb.core.USBError as exc:
                print(f"USB write failed: {exc}", file=sys.stderr)
                self.stop_event.set()
                break

    def stop(self) -> None:
        self.stop_event.set()
        if self.usb_thread is not None:
            self.usb_thread.join(timeout=1)
        self.release_usb()
        if self.symlink_path and os.path.islink(self.symlink_path):
            try:
                os.unlink(self.symlink_path)
            except OSError:
                pass
        for fd in (self.master_fd, self.slave_fd):
            if fd >= 0:
                try:
                    os.close(fd)
                except OSError:
                    pass

    def release_usb(self) -> None:
        if self.device is not None and self.claimed_interface is not None:
            try:
                usb.util.release_interface(self.device, self.claimed_interface)
            except usb.core.USBError:
                pass
        self.claimed_interface = None
        self.bulk_in = None
        self.bulk_out = None


def main() -> int:
    parser = argparse.ArgumentParser(description="Bridge EG25-G AT USB bulk interface to a local PTY")
    parser.add_argument("--vid", type=lambda value: int(value, 0), default=DEFAULT_VID)
    parser.add_argument("--pid", type=lambda value: int(value, 0), default=DEFAULT_PID)
    parser.add_argument("-i", "--interface", type=int, help="USB interface number. Defaults to auto-probe.")
    parser.add_argument("--symlink", default="/tmp/eg25-at", help="PTY symlink path")
    args = parser.parse_args()

    bridge = Bridge(args.vid, args.pid, args.interface, args.symlink)

    def handle_signal(_signum: int, _frame: object) -> None:
        bridge.stop_event.set()

    signal.signal(signal.SIGINT, handle_signal)
    signal.signal(signal.SIGTERM, handle_signal)

    try:
        bridge.start()
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    finally:
        bridge.stop()

    return 0


if __name__ == "__main__":
    sys.exit(main())
