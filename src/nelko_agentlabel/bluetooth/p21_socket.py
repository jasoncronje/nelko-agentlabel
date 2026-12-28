"""P21 over Bluetooth Classic on Windows and Linux (Python's own Bluetooth serial sockets).

The P21 offers its serial port on RFCOMM channel 1. Finding the printer's address is the only
part that differs: Linux asks `bluetoothctl`, Windows asks PowerShell for its paired devices.
"""
from __future__ import annotations

import errno
import json
import os
import re
import socket
import struct
import subprocess
import sys
import time

from ..protocol import chunks, printer_error

CHANNEL = 1
CONNECT_SECONDS = 12.0
WRITE_SECONDS = 20.0
HINT = "Turn the P21 on, keep it close, and close the Nelko phone app, which holds the connection."
PAIR_HINT = {
    "win32": "Pair it once in Settings > Bluetooth & devices > Add device, then try again.",
    "linux": "pair it once: `bluetoothctl scan on`, then `bluetoothctl pair ADDRESS` and `bluetoothctl trust ADDRESS`.",
}
_ADDRESS = re.compile(r"^[0-9A-F]{2}(:[0-9A-F]{2}){5}$")


def normalise(address: str) -> str | None:
    """aa-bb-cc-11-22-33, AABBCC112233 and AA:BB:CC:11:22:33 all become AA:BB:CC:11:22:33."""
    text = address.strip().upper().replace("-", ":")
    if re.fullmatch(r"[0-9A-F]{12}", text):
        text = ":".join(text[i:i + 2] for i in range(0, 12, 2))
    return text if _ADDRESS.match(text) else None


def _run(command: list[str], seconds: float = 15.0) -> str | None:
    """Output of a helper program, or None when it is missing or fails."""
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=seconds, stdin=subprocess.DEVNULL,
                              encoding="utf-8", errors="replace")
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout if done.returncode == 0 else None


def parse_bluetoothctl(output: str) -> list[dict]:
    """Lines look like `Device AA:BB:CC:11:22:33 P21`."""
    found = []
    for line in output.splitlines():
        match = re.match(r"\s*Device\s+(\S+)\s+(.*)$", line)
        address = normalise(match.group(1)) if match else None
        if address and "p21" in match.group(2).lower():
            found.append({"name": match.group(2).strip(), "address": address})
    return found


def parse_windows_devices(output: str) -> list[dict]:
    """PowerShell JSON of {FriendlyName, InstanceId}; the address sits in the id as DEV_AABBCC112233."""
    try:
        entries = json.loads(output or "[]")
    except ValueError:
        return []
    if isinstance(entries, dict):
        entries = [entries]
    found: dict[str, dict] = {}
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("FriendlyName") or "")
        match = re.search(r"DEV_([0-9A-Fa-f]{12})", str(entry.get("InstanceId") or ""))
        address = normalise(match.group(1)) if match else None
        if address and "p21" in name.lower():
            found.setdefault(address, {"name": name, "address": address})
    return list(found.values())


_WINDOWS_QUERY = ("Get-PnpDevice -Class Bluetooth -ErrorAction SilentlyContinue | "
                  "Select-Object FriendlyName,InstanceId | ConvertTo-Json -Compress")


def paired() -> list[dict] | None:
    """Paired P21s, or None when this system gives no way to list them."""
    if sys.platform == "win32":
        output = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", _WINDOWS_QUERY], 30.0)
        return None if output is None else [dict(entry, paired=True) for entry in parse_windows_devices(output)]
    output = _run(["bluetoothctl", "devices", "Paired"])
    if output is None:   # BlueZ before 5.65 has no filter
        output = _run(["bluetoothctl", "paired-devices"])
    return None if output is None else [dict(entry, paired=True) for entry in parse_bluetoothctl(output)]


def discover(seconds: int = 8) -> list[dict]:
    """Paired P21s, plus on Linux any P21 a short scan turns up."""
    known = {entry["address"]: entry for entry in (paired() or [])}
    if sys.platform != "win32":
        _run(["bluetoothctl", "--timeout", str(seconds), "scan", "on"], seconds + 10.0)
        for entry in parse_bluetoothctl(_run(["bluetoothctl", "devices"]) or ""):
            known.setdefault(entry["address"], dict(entry, paired=False))
    return sorted(known.values(), key=lambda entry: entry["address"])


def powered_on() -> bool | None:
    if sys.platform == "win32":
        return None
    output = _run(["bluetoothctl", "show"])
    match = re.search(r"Powered:\s*(yes|no)", output or "")
    return None if match is None else match.group(1) == "yes"


def _find(device: str | None) -> str:
    if device:
        address = normalise(device)
        if address is None:
            raise printer_error("bad_device", f"'{device}' is not a Bluetooth address.",
                                "`nelko-agentlabel discover p21` lists addresses, e.g. AA:BB:CC:11:22:33.")
        return address
    printers = paired()
    pair_hint = PAIR_HINT.get(sys.platform, PAIR_HINT["linux"])
    if printers is None:
        raise printer_error("device_needed", "Cannot list paired Bluetooth devices on this system.",
                            "Give the P21's address with --device, e.g. --device AA:BB:CC:11:22:33.")
    if not printers and sys.platform != "win32":   # first use: look for it, so nobody has to pair by hand
        printers = discover()
        if not printers:
            raise printer_error("printer_not_found", "No P21 was found.", f"{HINT} If it still is not found: {pair_hint}")
    if not printers:
        raise printer_error("printer_not_paired", "No P21 is paired with this computer.", pair_hint)
    if len(printers) > 1:
        raise printer_error("several_printers", f"{len(printers)} P21 printers are paired.",
                            "Pick one with --device ADDRESS.", devices=printers)
    return printers[0]["address"]


LINUX_AF_BLUETOOTH, LINUX_BTPROTO_RFCOMM = 31, 3


def sockaddr_rc(address: str, channel: int) -> bytes:
    """Linux `struct sockaddr_rc`: family, the address back to front, the channel, one byte of padding."""
    return struct.pack("=H6sBx", LINUX_AF_BLUETOOTH, bytes.fromhex(address.replace(":", ""))[::-1], channel)


def _open_linux_raw(address: str):
    """The same connection through the C library, for Pythons built without Bluetooth sockets
    (the ones `uv` downloads, for example)."""
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)

    def failed():
        code = ctypes.get_errno()
        return OSError(code, os.strerror(code))

    descriptor = libc.socket(LINUX_AF_BLUETOOTH, int(socket.SOCK_STREAM), LINUX_BTPROTO_RFCOMM)
    if descriptor < 0:
        raise failed()
    link = socket.socket(LINUX_AF_BLUETOOTH, socket.SOCK_STREAM, LINUX_BTPROTO_RFCOMM, fileno=descriptor)
    try:
        # The kernel uses the send timeout as the connect timeout for Bluetooth sockets.
        link.setsockopt(socket.SOL_SOCKET, socket.SO_SNDTIMEO, struct.pack("@ll", int(CONNECT_SECONDS), 0))
        target = sockaddr_rc(address, CHANNEL)
        if libc.connect(descriptor, target, len(target)) != 0:
            raise failed()
    except BaseException:
        link.close()
        raise
    return link


def _open(address: str):
    if not hasattr(socket, "AF_BLUETOOTH") or not hasattr(socket, "BTPROTO_RFCOMM"):
        if sys.platform.startswith("linux"):
            return _open_linux_raw(address)
        raise printer_error("bluetooth_missing", "This Python was built without Bluetooth sockets.",
                            "Install nelko-agentlabel with Python from python.org, which includes them.")
    link = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
    try:
        link.settimeout(CONNECT_SECONDS)
        link.connect((address, CHANNEL))
    except BaseException:
        link.close()
        raise
    return link


_OFF = {errno.ENETDOWN, getattr(errno, "WSAENETDOWN", -1), errno.EAFNOSUPPORT, getattr(errno, "WSAEAFNOSUPPORT", -1)}


def _connect_error(error: OSError, address: str):
    code = getattr(error, "winerror", None) or error.errno
    if code in _OFF:
        return printer_error("bluetooth_unavailable", f"Bluetooth is off or this computer has none ({error}).",
                             "Turn Bluetooth on and try again.")
    if isinstance(error, PermissionError):
        return printer_error("bluetooth_denied", f"This user may not use Bluetooth ({error}).",
                             "On Linux, add the user to the `bluetooth` group or check that the bluetooth service runs.")
    return printer_error("printer_unreachable", f"Cannot connect to the P21 at {address} ({error}).", HINT)


class P21Socket:
    """An open serial connection to the P21."""

    def __init__(self, device: str | None = None, opener=_open):
        self.address = _find(device)
        self.closed = False
        try:
            self.link = opener(self.address)
        except OSError as error:
            raise _connect_error(error, self.address)

    def write(self, data: bytes) -> None:
        if self.closed:
            raise printer_error("printer_disconnected", "The P21 disconnected.", HINT, sent_bytes=0)
        sent = 0
        try:
            self.link.settimeout(WRITE_SECONDS)
            for chunk in chunks(data, 512):
                self.link.sendall(chunk)
                sent += len(chunk)
        except OSError as error:
            self.closed = True
            raise printer_error("transfer_interrupted",
                                f"The P21 stopped accepting data after {sent} of {len(data)} bytes ({error}).",
                                "The label may be incomplete. Look at what came out before resending.",
                                sent_bytes=sent)

    def read(self, timeout: float, at_least: int = 1) -> bytes:
        received = bytearray()
        deadline = time.monotonic() + timeout
        settle = None   # once a reply starts, the rest follows within a moment
        while not self.closed:
            now = time.monotonic()
            limit = deadline if len(received) < at_least else min(deadline, settle or deadline)
            if now >= limit:
                break
            try:
                self.link.settimeout(max(0.01, limit - now))
                piece = self.link.recv(4096)
            except (TimeoutError, BlockingIOError):
                break
            except OSError:
                self.closed = True
                break
            if not piece:
                self.closed = True
                break
            received += piece
            settle = time.monotonic() + 0.15
        return bytes(received)

    def idle(self, seconds: float) -> None:
        time.sleep(seconds)

    def close(self) -> None:
        self.closed = True
        try:
            self.link.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        self.link.close()
