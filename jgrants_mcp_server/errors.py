"""Shared local error envelope; no HTTP implementation lives in Python."""

from __future__ import annotations

from typing import Any

SCHEMA_VERSION = "1.0"


class JGrantsError(Exception):
    """A stable, safe error contract for the CLI and other callers."""

    def __init__(
        self,
        code: str,
        message: str,
        exit_code: int = 3,
        status_code: int | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.exit_code = exit_code
        self.status_code = status_code
        self.retryable = retryable

    def as_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "retryable": self.retryable,
        }
        if self.status_code is not None:
            result["status_code"] = self.status_code
        return result

