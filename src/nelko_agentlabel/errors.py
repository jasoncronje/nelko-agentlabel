"""Errors carry a stable code and a next step, so an agent can act on them without parsing prose."""
from __future__ import annotations

EXIT_UNEXPECTED = 1
EXIT_USAGE = 2      # bad arguments or field values
EXIT_TEMPLATE = 3   # the template itself is wrong
EXIT_PRINTER = 4    # Bluetooth or printer problem
EXIT_BUSY = 5       # another job is running, or the printer is busy


class LabelError(Exception):
    def __init__(self, code: str, message: str, hint: str | None = None,
                 exit_code: int = EXIT_USAGE, **details):
        super().__init__(message)
        self.code = code
        self.message = message
        self.hint = hint
        self.exit_code = exit_code
        self.details = details

    def to_dict(self) -> dict:
        out = {"code": self.code, "message": self.message}
        if self.hint:
            out["hint"] = self.hint
        out.update(self.details)
        return out
