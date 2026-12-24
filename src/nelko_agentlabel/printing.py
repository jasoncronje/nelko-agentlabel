"""Sends rendered labels to a printer: one connection for the whole batch, a journal entry per label.

Rules this module keeps:
- every label of a batch goes through one Bluetooth connection, with no reconnects in between;
- nothing is ever resent automatically;
- a label is reported as *transmitted*, never as printed, because the printers do not confirm output.
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Callable

from PIL import Image

from . import bluetooth, protocol, raster
from .errors import LabelError
from .jobs import JobLock, Journal

Connect = Callable[[str, "str | None"], protocol.Connection]


def _connector(connect: "Connect | None") -> Connect:
    return connect or bluetooth.connect   # looked up late, so tests can swap the Bluetooth layer


def payload_for(printer: str, art: Path, length_mm: float, width_mm: float, density: int | None = None) -> bytes:
    """The exact bytes for one label, from its saved artwork."""
    low, high = raster.DENSITY_RANGE
    if density is not None and not low <= density <= high:
        raise LabelError("bad_argument", f"--density must be {low} to {high} ({high} is darkest).")
    try:
        with Image.open(art) as image:
            image.load()
            page = raster.rasterize(image, *raster.raster_size(printer, length_mm, width_mm))
    except OSError as error:
        raise LabelError("art_unreadable", f"Cannot read {art}: {error}")
    mono = raster.monochrome(page)
    if mono.getextrema() == (255, 255):
        raise LabelError("blank_label", f"{art} has no ink on it; nothing was sent.",
                         "Check the field values, or look at the preview.")
    return raster.payload(printer, mono, length_mm, width_mm, density)


def _fail(journal: Journal, index: int, stage: str, error: LabelError) -> LabelError:
    """Record how far the job got and attach that to the error."""
    if stage == "sending":
        journal.mark(index, "uncertain")     # some of its bytes may have reached the printer
    elif stage == "sent" and error.code == "printer_rejected":
        journal.mark(index, "rejected")
    journal.finish(error.to_dict())
    error.details.update(job=journal.record["id"], transmitted=journal.ids("transmitted"),
                         uncertain=journal.ids("uncertain"), not_sent=journal.ids("not_sent"))
    if journal.ids("transmitted") or journal.ids("uncertain"):
        error.hint = (error.hint + " " if error.hint else "") + \
            "Part of this job was already sent: check what came out, then send only the labels listed under not_sent."
    return error


def _run(journal: Journal, connect: Connect | None, device: str | None, work: Callable[[protocol.Connection, list], None]) -> dict:
    """Connect, do `work`, and record the outcome whatever happens. `work` keeps [index, stage] up to date."""
    progress = [0, "connecting"]
    connection = None
    try:
        connection = _connector(connect)(journal.record["printer"], device)
        journal.record["device"] = getattr(connection, "address", None) or device
        work(connection, progress)
    except LabelError as error:
        raise _fail(journal, *progress, error)
    except KeyboardInterrupt:
        _fail(journal, *progress, protocol.printer_error("interrupted", "Stopped before the job finished."))
        raise
    except Exception as error:
        raise _fail(journal, *progress, protocol.printer_error(
            "bluetooth_error", f"{type(error).__name__}: {error}" if str(error) else type(error).__name__)) from error
    finally:
        if connection is not None:
            try:
                connection.close()
            except Exception:
                pass
    journal.finish()
    return journal.record


def send(printer: str, size: tuple[float, float], batch: list[tuple[str, Path]], *, device: str | None = None,
         template: str | None = None, density: int | None = None, on_transmitted: Callable[[str], None] | None = None,
         connect: Connect | None = None, directory: Path | None = None,
         now: Callable[[], float] = time.monotonic) -> dict:
    """Print `batch` ((id, artwork) per label, in order). Returns the job record.

    On failure raises LabelError carrying the job id and which labels were transmitted, are
    uncertain or were not sent."""
    length_mm, width_mm = size
    payloads = [payload_for(printer, art, length_mm, width_mm, density) for _, art in batch]   # fail before connecting

    def work(connection, progress):
        if printer == "pm220":
            protocol.pm220_config(connection)
            getattr(connection, "remember", lambda: None)()
        for index, ((label_id, _), data) in enumerate(zip(batch, payloads)):
            progress[:] = [index, "checking"]
            if printer == "p21":
                status = protocol.p21_ready_status(connection, now)
                for warning in protocol.p21_check(status, length_mm, width_mm):
                    if warning not in journal.record["warnings"]:
                        journal.record["warnings"].append(warning)
            else:
                protocol.pm220_wait_ready(connection, False, now)
            progress[1] = "sending"
            journal.mark(index, "sending")
            connection.write(data)
            progress[1] = "sent"
            journal.mark(index, "transmitted")
            if printer == "p21":
                protocol.p21_after_send(connection)
            if on_transmitted:
                on_transmitted(label_id)
            if printer == "pm220":
                protocol.pm220_wait_ready(connection, True, now)

    with JobLock(printer, directory):
        journal = Journal(printer, [{"id": label_id, "art": str(art), "bytes": len(data)}
                                    for (label_id, art), data in zip(batch, payloads)],
                          directory, template=template, size=f"{length_mm:g}x{width_mm:g}", device=device, density=density,
                          warnings=[])
        return _run(journal, connect, device, work)


def info(printer: str, device: str | None = None, connect: Connect | None = None,
         directory: Path | None = None) -> dict:
    """Ask a printer how it is. Does not print."""
    with JobLock(printer, directory):
        connection = _connector(connect)(printer, device)
        try:
            result = protocol.p21_info(connection) if printer == "p21" else protocol.pm220_info(connection)
            result["device"] = getattr(connection, "address", None) or device
            getattr(connection, "remember", lambda: None)()
            return result
        finally:
            connection.close()


def selftest(device: str | None = None, connect: Connect | None = None, directory: Path | None = None) -> dict:
    """Print the P21's built-in test label."""
    def work(connection, progress):
        protocol.p21_require_ready(protocol.p21_status(connection))
        progress[1] = "sending"
        journal.mark(0, "sending")
        connection.write(protocol.SELFTEST)
        progress[1] = "sent"
        journal.mark(0, "transmitted")
        protocol.p21_after_send(connection)

    with JobLock("p21", directory):
        journal = Journal("p21", [{"id": "selftest", "art": None, "bytes": len(protocol.SELFTEST)}], directory,
                          template=None, size=None, device=device, warnings=[])
        return _run(journal, connect, device, work)
