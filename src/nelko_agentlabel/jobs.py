"""One print job at a time per printer, and a record of what every job sent.

The printers never confirm output, so the journal is the only way to tell which labels of a
batch were handed over before something went wrong. It lives in the per-user folder.
"""
from __future__ import annotations

import json
import os
import secrets
from datetime import datetime, timezone
from pathlib import Path

from .errors import EXIT_BUSY, LabelError
from .paths import user_dir

KEEP = 200   # job records kept


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _try_lock(handle) -> bool:
    try:
        if os.name == "nt":
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


class JobLock:
    """Held for the whole job. A second job for the same printer fails at once instead of interleaving."""

    def __init__(self, printer: str, directory: Path | None = None):
        self.printer = printer
        self.path = (directory or user_dir()) / f"{printer}.lock"
        self.handle = None

    def __enter__(self) -> "JobLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        handle = open(self.path, "a+b")
        if not _try_lock(handle):
            handle.close()
            raise LabelError("job_active", f"Another {self.printer.upper()} job is running. This one was not sent.",
                             "Wait for it to finish. `nelko-agentlabel jobs --last` shows what it sent.", EXIT_BUSY)
        self.handle = handle
        return self

    def __exit__(self, *exc) -> None:
        if self.handle:
            self.handle.close()   # closing the file releases the lock
            self.handle = None


def lock_held(printer: str, directory: Path | None = None) -> bool:
    try:
        with JobLock(printer, directory):
            return False
    except LabelError:
        return True
    except OSError:
        return False


class Journal:
    """The record of one job, rewritten after every label so a crash still leaves the truth on disk."""

    def __init__(self, printer: str, labels: list[dict], directory: Path | None = None, **details):
        self.directory = (directory or user_dir()) / "jobs"
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        self.record = {"id": f"{stamp}-{secrets.token_hex(2)}", "printer": printer, "state": "running",
                       "started": _now(), "finished": None, "pid": os.getpid(), **details,
                       "labels": [{**label, "state": "pending"} for label in labels], "error": None}
        self.save()
        self._prune()

    @property
    def path(self) -> Path:
        return self.directory / f"{self.record['id']}.json"

    def save(self) -> None:
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            temporary = self.path.with_suffix(".tmp")
            temporary.write_text(json.dumps(self.record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            os.replace(temporary, self.path)
        except OSError:
            pass   # a journal that cannot be written must not stop a print

    def _prune(self) -> None:
        try:
            for old in sorted(self.directory.glob("*.json"))[:-KEEP]:
                old.unlink()
        except OSError:
            pass

    def mark(self, index: int, state: str, **extra) -> None:
        self.record["labels"][index].update({"state": state, "at": _now(), **extra})
        self.save()

    def finish(self, error: dict | None = None) -> None:
        for label in self.record["labels"]:
            if label["state"] == "pending":
                label["state"] = "not_sent"
        self.record.update({"state": "failed" if error else "transmitted", "finished": _now(), "error": error})
        self.save()

    def ids(self, state: str) -> list[str]:
        return [label["id"] for label in self.record["labels"] if label["state"] == state]


def summary(record: dict) -> dict:
    """Counts by label state, so an agent sees at a glance what needs attention."""
    counts: dict[str, list[str]] = {}
    for label in record.get("labels", []):
        counts.setdefault(label.get("state", "pending"), []).append(label.get("id", ""))
    return counts


def history(limit: int = 10, directory: Path | None = None) -> list[dict]:
    """Newest first. A job whose process died mid-way is reported as interrupted."""
    folder = (directory or user_dir()) / "jobs"
    records = []
    for path in sorted(folder.glob("*.json"), reverse=True)[:max(1, limit)]:
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if record.get("state") == "running" and not lock_held(record.get("printer", ""), directory):
            # The job's process died without finishing: nobody holds the printer any more.
            record["state"] = "interrupted"
            for label in record.get("labels", []):
                label["state"] = {"pending": "not_sent", "sending": "uncertain"}.get(label.get("state"), label.get("state"))
        record["path"] = str(path)
        records.append(record)
    return records
