"""PM220 over Bluetooth LE, through bleak on macOS, Windows and Linux.

The printer has one service (FF00): write TSPL to FF02, replies arrive as notifications on FF01.
bleak is asynchronous; this wraps it in plain blocking calls so the protocol code stays simple.
"""
from __future__ import annotations

import asyncio
import os
import sys

from bleak import BleakClient, BleakScanner
from bleak.exc import BleakError

from ..paths import user_dir
from ..protocol import chunks, printer_error

SERVICE = "0000ff00-0000-1000-8000-00805f9b34fb"
NOTIFY = "0000ff01-0000-1000-8000-00805f9b34fb"
WRITE = "0000ff02-0000-1000-8000-00805f9b34fb"
HINT = "Turn the PM220 on, keep it close, and close the Nelko phone app, which holds the connection."


def _debug(message: str) -> None:
    if os.environ.get("NELKO_BLE_DEBUG") == "1":
        print(message, file=sys.stderr)


def saved_device_path():
    return user_dir() / "pm220-ble-device"


def saved_device() -> str | None:
    try:
        return saved_device_path().read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def remember_device(address: str) -> None:
    try:
        saved_device_path().parent.mkdir(parents=True, exist_ok=True)
        saved_device_path().write_text(address, encoding="utf-8")
    except OSError:
        pass


def _is_pm220(name: str | None) -> bool:
    return (name or "").upper().startswith("PM220")


def _bluetooth_error(error: Exception):
    text = str(error) or type(error).__name__
    lowered = text.lower()
    if sys.platform.startswith("linux") and (isinstance(error, FileNotFoundError) or "org.bluez" in lowered
                                             or "dbus" in lowered or "d-bus" in lowered):
        return printer_error("bluetooth_unavailable", f"The Linux Bluetooth service (BlueZ) is not reachable: {text}",
                             "Install BlueZ and start it: `sudo systemctl enable --now bluetooth`.")
    if "turned off" in lowered or "powered off" in lowered or "not available" in lowered or "no bluetooth adapter" in lowered:
        return printer_error("bluetooth_unavailable", f"Bluetooth is not available: {text}", "Turn Bluetooth on and try again.")
    if "unauthorized" in lowered or "not authorized" in lowered or "permission" in lowered:
        return printer_error("bluetooth_denied", f"This program is not allowed to use Bluetooth: {text}",
                             "On macOS allow your terminal app under System Settings > Privacy & Security > Bluetooth.")
    return printer_error("bluetooth_error", f"Bluetooth error: {text}", HINT)


async def _scan(seconds: float) -> list[dict]:
    try:
        found = await BleakScanner.discover(timeout=seconds, return_adv=True)
    except (BleakError, OSError) as error:
        raise _bluetooth_error(error)
    printers = []
    for device, advertisement in found.values():
        name = device.name or advertisement.local_name
        if _is_pm220(name):
            printers.append({"name": name, "address": device.address, "rssi": advertisement.rssi, "device": device})
    return sorted(printers, key=lambda entry: entry["address"])


def discover(seconds: float = 5) -> list[dict]:
    """PM220 printers that are advertising right now. The address is a UUID on macOS and a MAC elsewhere."""
    saved = saved_device()
    return [{"name": p["name"], "address": p["address"], "rssi": p["rssi"], "saved": p["address"] == saved}
            for p in asyncio.run(_scan(seconds))]


class PM220BLE:
    """An open connection to the PM220."""

    def __init__(self, device: str | None = None):
        self.loop = asyncio.new_event_loop()
        self.client: BleakClient | None = None
        self.received = bytearray()
        self.lost = False
        self.address = ""
        try:
            self.loop.run_until_complete(self._connect(device))
        except BaseException:
            self.close()
            raise

    async def _connect(self, device: str | None) -> None:
        address = device or saved_device()
        try:
            if address:
                target = await BleakScanner.find_device_by_address(address, timeout=10)
                if target is None:
                    raise printer_error("printer_not_found", f"The PM220 ({address}) did not answer.",
                                        HINT + " If the printer was replaced, pick the new one with --device "
                                               "(`nelko-agentlabel discover pm220` lists them).")
            else:
                printers = await _scan(5)
                if not printers:
                    raise printer_error("printer_not_found", "No PM220 found.", HINT)
                if len(printers) > 1:
                    raise printer_error("several_printers", f"{len(printers)} PM220 printers are in range.",
                                        "Pick one with --device ADDRESS.",
                                        devices=[{k: p[k] for k in ("name", "address", "rssi")} for p in printers])
                target = printers[0]["device"]
            if not _is_pm220(target.name):
                raise printer_error("bad_device", f"The selected Bluetooth device ({target.name or 'unnamed'}) is not a PM220.",
                                    "`nelko-agentlabel discover pm220` lists PM220 printers.")
            self.client = BleakClient(target, disconnected_callback=self._disconnected, timeout=15)
            await self.client.connect()
            service = self.client.services.get_service(SERVICE)
            self.writer = service.get_characteristic(WRITE) if service else None
            reader = service.get_characteristic(NOTIFY) if service else None
            if not self.writer or not reader or "write" not in self.writer.properties or "notify" not in reader.properties:
                raise printer_error("bad_device", "This device does not offer the PM220's print service.",
                                    "`nelko-agentlabel discover pm220` lists PM220 printers.")
            await self.client.start_notify(reader, self._notified)
            self.address = target.address
        except (BleakError, OSError, asyncio.TimeoutError) as error:
            if isinstance(error, asyncio.TimeoutError):
                raise printer_error("printer_unreachable", "Connecting to the PM220 timed out.", HINT)
            raise _bluetooth_error(error)

    def _disconnected(self, client) -> None:
        self.lost = True

    def _notified(self, characteristic, data: bytearray) -> None:
        self.received += data

    def _check(self, sent: int = 0) -> None:
        if self.lost or self.client is None or not self.client.is_connected:
            raise printer_error("printer_disconnected", "The PM220 disconnected. Nothing was resent.",
                                "Look at what came out before sending anything again.", sent_bytes=sent)

    def remember(self) -> None:
        """Keep this printer's address, so the next job skips the search."""
        if self.address:
            remember_device(self.address)

    def write(self, data: bytes) -> None:
        self._check()
        # Each packet is acknowledged by the printer before the next one goes out.
        size = max(20, min(512, self.writer.max_write_without_response_size))
        _debug(f"BLE write: {len(data)} bytes, {size}-byte packets")
        self.loop.run_until_complete(self._write(data, size))

    async def _write(self, data: bytes, size: int) -> None:
        sent = 0
        for chunk in chunks(data, size):
            try:
                self._check(sent)
                await asyncio.wait_for(self.client.write_gatt_char(self.writer, chunk, response=True), 5)
            except (BleakError, OSError, asyncio.TimeoutError) as error:
                raise printer_error("transfer_interrupted",
                                    f"The PM220 stopped acknowledging data after {sent} of {len(data)} bytes "
                                    f"({str(error) or type(error).__name__}). Nothing was resent.",
                                    "The label may be incomplete. Look at what came out before resending.",
                                    sent_bytes=sent)
            sent += len(chunk)
        _debug(f"BLE acknowledged: {sent} bytes")

    def read(self, timeout: float, at_least: int = 1) -> bytes:
        return self.loop.run_until_complete(self._read(timeout, at_least))

    async def _read(self, timeout: float, at_least: int) -> bytes:
        deadline = self.loop.time() + timeout
        await asyncio.sleep(0)   # let notifications that are already queued arrive
        while len(self.received) < at_least and self.loop.time() < deadline:
            self._check()
            await asyncio.sleep(0.01)
        data = bytes(self.received)
        self.received.clear()
        if data:
            _debug(f"PM220 reply: {data.hex()}")
        return data

    def idle(self, seconds: float) -> None:
        self.loop.run_until_complete(asyncio.sleep(seconds))

    def close(self) -> None:
        if self.loop.is_closed():
            return
        client, self.client = self.client, None
        if client is not None:
            try:
                self.loop.run_until_complete(asyncio.wait_for(client.disconnect(), 5))
            except Exception:
                pass
        self.loop.close()
