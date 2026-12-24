"""How bytes reach each printer on this operating system.

PM220: Bluetooth LE through bleak, the same code everywhere.
P21: Bluetooth Classic serial port. macOS needs Apple's IOBluetooth; Windows and Linux use Python's sockets.

Imports happen inside the functions so commands that never touch a printer start fast and
work without the Bluetooth packages.
"""
from __future__ import annotations

import sys

from ..protocol import printer_error

PRINTERS = ("p21", "pm220")


def _missing(package: str, error: Exception):
    return printer_error("bluetooth_missing", f"The Bluetooth package '{package}' could not be loaded: {error}",
                         "Reinstall nelko-agentlabel so its dependencies are installed.")


def _p21_backend():
    if sys.platform != "darwin":
        from . import p21_socket
        return p21_socket
    try:
        from . import p21_macos
    except ImportError as error:
        raise _missing("pyobjc-framework-IOBluetooth", error)
    return p21_macos


def _pm220_backend():
    try:
        from . import pm220_ble
    except ImportError as error:
        raise _missing("bleak", error)
    return pm220_ble


def connect(printer: str, device: str | None = None):
    """Open a connection: an object with write, read, idle and close."""
    if printer == "p21":
        backend = _p21_backend()
        return backend.P21Mac(device) if sys.platform == "darwin" else backend.P21Socket(device)
    return _pm220_backend().PM220BLE(device)


def discover(printer: str) -> list[dict]:
    return _p21_backend().discover() if printer == "p21" else _pm220_backend().discover()


def powered_on() -> bool | None:
    """Whether Bluetooth is on, or None when that cannot be told without connecting."""
    try:
        return _p21_backend().powered_on()
    except Exception:
        return None
