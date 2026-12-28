"""P21 over Bluetooth Classic on macOS (IOBluetooth RFCOMM through pyobjc).

Python has no Bluetooth sockets on macOS, so this is the one place that needs Apple's own API.
The P21 offers its serial port on RFCOMM channel 1.
"""
from __future__ import annotations

import time

import IOBluetooth
import objc
from Foundation import NSDate, NSObject, NSRunLoop

from ..protocol import chunks, printer_error

CHANNEL = 1
HINT = "Turn the P21 on, keep it close, and close the Nelko phone app, which holds the connection."

def _spin(seconds: float) -> None:
    """Let macOS deliver Bluetooth callbacks for a moment."""
    NSRunLoop.currentRunLoop().runUntilDate_(NSDate.dateWithTimeIntervalSinceNow_(seconds))


class _ChannelDelegate(NSObject):
    def init(self):
        self = objc.super(_ChannelDelegate, self).init()
        if self is not None:
            self.received = bytearray()
            self.closed = False
        return self

    def rfcommChannelData_data_length_(self, channel, data, length):
        # pyobjc knows this callback and hands the buffer over as bytes of the right length.
        self.received += bytes(data)[:length]

    def rfcommChannelClosed_(self, channel):
        self.closed = True


class _InquiryDelegate(NSObject):
    def init(self):
        self = objc.super(_InquiryDelegate, self).init()
        if self is not None:
            self.found = []
            self.done = False
            self.error = 0
        return self

    def deviceInquiryDeviceFound_device_(self, sender, device):
        self.found.append(device)

    def deviceInquiryComplete_error_aborted_(self, sender, error, aborted):
        self.error = error
        self.done = True


def _is_p21(device) -> bool:
    return "p21" in (device.name() or "").lower()


def _describe(device, paired: bool) -> dict:
    return {"name": device.name() or "P21", "address": (device.addressString() or "").upper().replace("-", ":"),
            "paired": paired}


def powered_on() -> bool | None:
    controller = IOBluetooth.IOBluetoothHostController.defaultController()
    return None if controller is None else bool(controller.powerState())


def paired() -> list[dict]:
    return [_describe(device, True) for device in (IOBluetooth.IOBluetoothDevice.pairedDevices() or []) if _is_p21(device)]


def _scan(seconds: int = 8) -> list:
    """P21s that answer a Bluetooth inquiry, paired or not."""
    delegate = _InquiryDelegate.alloc().init()
    inquiry = IOBluetooth.IOBluetoothDeviceInquiry.inquiryWithDelegate_(delegate)
    if inquiry is None:
        raise printer_error("bluetooth_unavailable", "Cannot start Bluetooth discovery.", "Turn Bluetooth on.")
    try:
        inquiry.setInquiryLength_(seconds)
        result = inquiry.start()
        if result != 0:
            raise printer_error("bluetooth_unavailable", f"Bluetooth discovery failed ({result}).", "Turn Bluetooth on.")
        deadline = time.monotonic() + seconds + 12
        while not delegate.done and time.monotonic() < deadline:
            _spin(0.1)
    finally:
        inquiry.setDelegate_(None)   # the delegate is not retained by IOBluetooth
        inquiry.stop()
    return [device for device in delegate.found if _is_p21(device)]


def discover(seconds: int = 8) -> list[dict]:
    """Paired P21s plus any P21 that answers a Bluetooth inquiry."""
    known = {entry["address"]: entry for entry in paired()}
    for device in _scan(seconds):
        entry = _describe(device, False)
        known.setdefault(entry["address"], entry)
    return sorted(known.values(), key=lambda entry: entry["address"])


def _find(device: str | None):
    if device:
        if device.startswith("/dev/"):
            raise printer_error("bad_device", "Use the P21's Bluetooth address, not a serial device path.",
                                "`nelko-agentlabel discover p21` lists addresses.")
        found = IOBluetooth.IOBluetoothDevice.deviceWithAddressString_(device)
        if found is None:
            raise printer_error("bad_device", f"'{device}' is not a Bluetooth address.",
                                "`nelko-agentlabel discover p21` lists addresses, e.g. AA:BB:CC:11:22:33.")
        return found
    printers = [d for d in (IOBluetooth.IOBluetoothDevice.pairedDevices() or []) if _is_p21(d)]
    known = bool(printers)
    if not printers:   # first use: look for it, so nobody has to pair by hand
        printers = _scan()
    if not printers:
        raise printer_error("printer_not_found", "No P21 was found.",
                            HINT + " If it still is not found, pair it once in System Settings > Bluetooth.")
    if len(printers) > 1:
        raise printer_error("several_printers", f"{len(printers)} P21 printers were found.",
                            "Pick one with --device ADDRESS.", devices=[_describe(d, known) for d in printers])
    return printers[0]


class P21Mac:
    """An open serial connection to the P21."""

    def __init__(self, device: str | None = None):
        if powered_on() is False:
            raise printer_error("bluetooth_unavailable", "Bluetooth is turned off.", "Turn Bluetooth on and try again.")
        self.device = _find(device)
        self.address = (self.device.addressString() or "").upper().replace("-", ":")
        self.delegate = _ChannelDelegate.alloc().init()
        result, self.channel = self.device.openRFCOMMChannelSync_withChannelID_delegate_(None, CHANNEL, self.delegate)
        if result != 0 or self.channel is None:
            self.channel = None
            raise printer_error("printer_unreachable", f"Cannot connect to the P21 (code {result}).", HINT)

    def write(self, data: bytes) -> None:
        if self.channel is None or not self.channel.isOpen() or self.delegate.closed:
            raise printer_error("printer_disconnected", "The P21 disconnected.", HINT, sent_bytes=0)
        size = min(512, int(self.channel.getMTU()))
        sent = 0
        for chunk in chunks(data, size):
            result = self.channel.writeSync_length_(chunk, len(chunk))
            if result != 0:
                raise printer_error("transfer_interrupted",
                                    f"The P21 stopped accepting data after {sent} of {len(data)} bytes (code {result}).",
                                    "The label may be incomplete. Look at what came out before resending.",
                                    sent_bytes=sent)
            sent += len(chunk)

    def read(self, timeout: float, at_least: int = 1) -> bytes:
        deadline = time.monotonic() + timeout
        while len(self.delegate.received) < at_least and time.monotonic() < deadline:
            _spin(0.02)
        if self.delegate.received:   # the rest of a reply follows within a moment
            _spin(max(0.0, min(0.15, deadline - time.monotonic())))
        data = bytes(self.delegate.received)
        self.delegate.received.clear()
        return data

    def idle(self, seconds: float) -> None:
        _spin(seconds)

    def close(self) -> None:
        if self.channel is not None:
            self.channel.setDelegate_(None)
            self.channel.closeChannel()
            self.channel = None
            self.device.closeConnection()
