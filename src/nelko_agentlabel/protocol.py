"""What is said to the printers, independent of how the bytes travel.

Both printers speak TSPL plus a few binary status queries. P21 facts come from
https://github.com/agiledivider/LabelPrinter-esp/blob/main/NelkoProtocol.md

Neither printer confirms that a label came out. A label counts as *transmitted* once every
byte was handed over; nothing here ever resends one.
"""
from __future__ import annotations

import time
from typing import Callable, Protocol

from .errors import EXIT_BUSY, EXIT_PRINTER, LabelError

P21_STATUS = b"\x1b!o\r\n"
PM220_READY = b"\x1b!?\r\n"
CONFIG = b"CONFIG?\r\n"
SELFTEST = b"SELFTEST\r\n"
BUSY = (0x02, 0x20)          # feeding or printing
WAIT_SECONDS = 15.0          # how long to wait for a busy printer before giving up


class Connection(Protocol):
    def write(self, data: bytes) -> None: ...

    def read(self, timeout: float, at_least: int = 1) -> bytes:
        """Wait up to `timeout` seconds for `at_least` bytes, then return everything that arrived."""

    def idle(self, seconds: float) -> None:
        """Wait while keeping the connection alive."""

    def close(self) -> None: ...


def printer_error(code: str, message: str, hint: str | None = None, **details) -> LabelError:
    return LabelError(code, message, hint, EXIT_PRINTER, **details)


def chunks(data: bytes, size: int) -> list[bytes]:
    if size <= 0:
        raise printer_error("bluetooth_error", "Invalid Bluetooth write length.")
    return [data[start:start + size] for start in range(0, len(data), size)]


# ---------------------------------------------------------------- P21

def crc16(data: bytes) -> int:
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def decode_p21_status(data: bytes) -> bytes:
    """16 bytes: [0] state, [11] roll length mm, [13] roll width mm, [14:16] CRC16 of the first 14."""
    if len(data) != 16:
        raise printer_error("printer_reply_invalid", f"Unexpected P21 status reply: {data.hex()}")
    crc = crc16(data[:14])
    if data[14] != crc >> 8 or data[15] != crc & 0xFF:
        raise printer_error("printer_reply_invalid", "P21 status checksum mismatch.")
    return data


def p21_query(connection: Connection, command: bytes) -> bytes:
    connection.read(0.05)   # drop anything left over
    connection.write(command)
    reply = connection.read(1.5)
    if b"ERROR" in reply:
        raise printer_error("printer_rejected", f"P21 rejected the command: {reply.decode('ascii', 'replace').strip()}. Nothing was sent.")
    if not reply:
        raise printer_error("printer_no_response", "P21 did not respond. Nothing was sent.",
                            "Turn the printer off and on, then try again.")
    return reply


def p21_status(connection: Connection) -> bytes:
    return decode_p21_status(p21_query(connection, P21_STATUS))


def p21_ready_status(connection: Connection, now: Callable[[], float] = time.monotonic) -> bytes:
    """Status once the printer has stopped feeding. Asks again while it is busy; never resends a job."""
    deadline = now() + WAIT_SECONDS
    while True:
        status = p21_status(connection)
        if status[0] not in BUSY:
            return status
        if now() >= deadline:
            raise LabelError("printer_busy", "P21 is still feeding or busy. The next label was not sent.",
                             "Wait for it to stop, then send only the labels that did not come out.", EXIT_BUSY)
        connection.idle(0.25)


def p21_roll(status: bytes) -> tuple[int, int] | None:
    """(length, width) in mm from the roll's tag, or None when the tag cannot be read."""
    return (status[11], status[13]) if status[11] and status[13] else None


def p21_check(status: bytes, length_mm: float, width_mm: float) -> list[dict]:
    """Refuse to print on a printer that is not ready or holds another roll size. Returns warnings."""
    p21_require_ready(status)
    roll = p21_roll(status)
    if roll is None:
        return [{"code": "roll_unreadable",
                 "message": f"The P21 roll has no readable size tag; printing as {length_mm:g}x{width_mm:g} mm."}]
    if roll != (round(length_mm), round(width_mm)):
        raise printer_error("roll_mismatch",
                            f"The P21 holds {roll[0]}x{roll[1]} mm labels, but this label is {length_mm:g}x{width_mm:g} mm.",
                            f"Add --size {roll[0]}x{roll[1]}, or load {length_mm:g}x{width_mm:g} mm labels.",
                            loaded=f"{roll[0]}x{roll[1]}")
    return []


def p21_info(connection: Connection) -> dict:
    config = p21_query(connection, CONFIG)
    if not config.startswith(b"CONFIG ") or len(config) != 19:
        raise printer_error("printer_reply_invalid", f"Unexpected P21 configuration reply: {config.hex()}")
    status = p21_status(connection)
    roll = p21_roll(status)
    return {"printer": "p21", "dpi": config[7] * 256 + config[8],
            "firmware": f"{config[12]}.{config[13]}.{config[14]}",
            "status": status[0], "ready": status[0] == 0,
            "roll": f"{roll[0]}x{roll[1]}" if roll else None}


def p21_after_send(connection: Connection) -> None:
    """Listen for the P21's reaction to a job that was just written."""
    reply = connection.read(2)
    if b"ERROR" in reply:
        raise printer_error("printer_rejected", f"P21 rejected the job: {reply.decode('ascii', 'replace').strip()}.",
                            "The label was not printed. Do not resend it unchanged.")
    if reply:
        status = decode_p21_status(reply)
        if status[0] not in (0x00, *BUSY):
            raise printer_error("printer_not_ready", f"P21 reported status 0x{status[0]:02x} after the label was sent.",
                                "Check the cover, the label roll and the battery. Look at what came out before resending.",
                                status=status[0])


def p21_send(connection: Connection, payload: bytes) -> None:
    """Hand one job to the P21. Raises if the printer complains afterwards; the job is never resent."""
    connection.write(payload)
    p21_after_send(connection)


def p21_require_ready(status: bytes) -> None:
    if status[0] != 0:
        raise printer_error("printer_not_ready", f"P21 is not ready (status 0x{status[0]:02x}).",
                            "Check the cover, the label roll and the battery.", status=status[0])


# ---------------------------------------------------------------- PM220

def decode_pm220_ready(data: bytes) -> int:
    if len(data) != 1:
        raise printer_error("printer_reply_invalid", f"Unexpected PM220 readiness reply: {data.hex() or 'nothing'}",
                            "Turn the printer off and on, then try again.")
    return data[0]


def pm220_wait_ready(connection: Connection, after_print: bool = False,
                     now: Callable[[], float] = time.monotonic) -> None:
    """Wait until the PM220 says it is ready.

    After a print the printer acknowledges the bytes before it has drawn and fed the label,
    so wait first and then require it to stay ready for a full second."""
    if after_print:
        connection.idle(2)
    deadline = now() + WAIT_SECONDS
    ready_since: float | None = None
    while True:
        connection.read(0)
        connection.write(PM220_READY)
        status = decode_pm220_ready(connection.read(3))
        if status == 0:
            if not after_print:
                return
            if ready_since is None:
                ready_since = now()
            if now() - ready_since >= 1:
                return
        else:
            ready_since = None
        if now() >= deadline:
            raise LabelError("printer_busy", f"PM220 is not ready (status 0x{status:02x}). Nothing more was sent.",
                             "Check the cover and the label roll. Look at what came out before resending.",
                             EXIT_BUSY, status=status)
        connection.idle(0.25)


def pm220_config(connection: Connection) -> bytes:
    """The PM220's answer to CONFIG?. Proves the device is a 203 DPI PM220 before anything is printed."""
    connection.read(0)
    connection.write(CONFIG)
    reply = connection.read(3, at_least=19)
    if len(reply) != 19 or not reply.startswith(b"CONFIG ") or not reply.endswith(b"\r\n") or reply[7:9] != b"\x00\xcb":
        raise printer_error("printer_reply_invalid", f"Unexpected PM220 configuration reply: {reply.hex() or 'nothing'}. Nothing was sent.",
                            "Check that the selected Bluetooth device really is a PM220.")
    return reply


def pm220_info(connection: Connection) -> dict:
    config = pm220_config(connection)
    connection.read(0)
    connection.write(PM220_READY)
    status = decode_pm220_ready(connection.read(3))
    return {"printer": "pm220", "dpi": config[7] * 256 + config[8], "configuration": config.hex(),
            "status": status, "ready": status == 0}
