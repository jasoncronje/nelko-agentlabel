"""Checks everything a print depends on and says what to fix. Never prints a label."""
from __future__ import annotations

import os
import platform
import sys
from pathlib import Path

from . import bluetooth, fonts, jobs, printing, template as templates
from .errors import LabelError
from .paths import user_dir


def run(ws: Path, offline: bool = False, printers: tuple[str, ...] = bluetooth.PRINTERS, connect=None) -> list[dict]:
    checks: list[dict] = []

    def add(name: str, ok: bool | None, detail: str, hint: str | None = None, **extra) -> None:
        """ok: True passed, False failed, None skipped."""
        checks.append({"name": name, "ok": ok, "detail": detail, **({"hint": hint} if hint and ok is False else {}), **extra})

    add("python", sys.version_info >= (3, 10),
        f"Python {platform.python_version()} on {platform.system()} {platform.release()} ({platform.machine()})",
        "Python 3.10 or newer is needed.")

    modules = [("PIL", "pillow"), ("segno", "segno"), ("bleak", "bleak")]
    if sys.platform == "darwin":
        modules.append(("IOBluetooth", "pyobjc-framework-IOBluetooth"))
    missing = []
    for module, package in modules:
        try:
            __import__(module)
        except Exception as error:   # a broken install can raise more than ImportError
            missing.append(f"{package} ({error})")
    add("packages", not missing, "missing: " + ", ".join(missing) if missing else "all installed",
        "Reinstall nelko-agentlabel so its dependencies are installed.")

    broken = []
    for style in fonts.BUILTIN:
        try:
            fonts.resolve(style, ws)
        except Exception as error:
            broken.append(f"{style}: {error}")
    add("fonts", not broken, "; ".join(broken) if broken else f"{len(fonts.BUILTIN)} bundled styles load",
        "Reinstall nelko-agentlabel.")

    found = templates.available(ws)
    invalid = {t.name: templates.problems(t.data) for t in found}
    invalid = {name: problems for name, problems in invalid.items() if problems}
    add("templates", not invalid,
        f"{len(invalid)} of {len(found)} have problems: " + ", ".join(invalid) if invalid else f"{len(found)} templates, all valid",
        "Run `nelko-agentlabel validate NAME` on each one listed.", invalid=sorted(invalid))

    add("workspace", os.access(ws, os.W_OK), f"{ws}" + ("" if os.access(ws, os.W_OK) else " is not writable"),
        "Run from a folder you can write to, or pass --dir.")

    try:
        user_dir().mkdir(parents=True, exist_ok=True)
        probe = user_dir() / ".probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        add("settings folder", True, str(user_dir()))
    except OSError as error:
        add("settings folder", False, f"{user_dir()}: {error}", "This folder holds the job lock and the job journal; make it writable.")

    if offline:
        add("bluetooth", None, "skipped (--offline)")
        return checks

    power = bluetooth.powered_on()
    add("bluetooth", power is not False, {True: "on", False: "off", None: "state not known until a printer is contacted"}[power],
        "Turn Bluetooth on.")

    for printer in printers:
        name = f"printer {printer}"
        if power is False:
            add(name, None, "skipped: Bluetooth is off")
        elif jobs.lock_held(printer):
            add(name, None, "skipped: a print job is running")
        else:
            try:
                info = printing.info(printer, connect=connect)
            except LabelError as error:
                add(name, False, error.message, error.hint, code=error.code)
            except Exception as error:
                add(name, False, f"{type(error).__name__}: {error}", code="bluetooth_error")
            else:
                detail = "ready" if info["ready"] else f"answers, but is not ready (status 0x{info['status']:02x})"
                if printer == "p21":
                    detail += f", roll {info['roll'] or 'has no readable size tag'}, firmware {info['firmware']}"
                add(name, info["ready"], detail, "Check the cover, the label roll and the battery.", info=info)
    return checks
