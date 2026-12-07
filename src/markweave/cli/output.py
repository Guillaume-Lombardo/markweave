"""Output rendering with a strict stdout/stderr split."""

from __future__ import annotations

import json
import sys
from collections.abc import Mapping, Sequence
from typing import Any, TextIO

from markweave.api_token_format import API_TOKEN_RE
from markweave.cli.errors import CliError
from markweave.cli.types import OutputFormat


class OutputWriter:
    """Write successful results to stdout and failures to stderr."""

    def __init__(
        self,
        output_format: OutputFormat,
        *,
        stdout: TextIO | None = None,
        stderr: TextIO | None = None,
    ) -> None:
        self._output_format = output_format
        self._stdout = stdout if stdout is not None else sys.stdout
        self._stderr = stderr if stderr is not None else sys.stderr

    def success(self, human: str, payload: Mapping[str, Any] | None = None) -> None:
        """Write one complete successful response."""
        if self._output_format is OutputFormat.JSON:
            self._write_json(self._stdout, payload if payload is not None else {})
        else:
            self._stdout.write(API_TOKEN_RE.sub("[redacted]", f"{human}\n"))

    def flush(self) -> None:
        """Deliver live results even when stdout is redirected."""
        self._stdout.flush()

    def warning(self, message: str) -> None:
        """Write one human warning to stderr; JSON results carry warnings inline."""
        if self._output_format is OutputFormat.HUMAN:
            self._stderr.write(API_TOKEN_RE.sub("[redacted]", f"warning: {message}\n"))

    def error(self, error: CliError) -> None:
        """Write one safe error envelope without a traceback or error details."""
        payload = self._error_payload(error)
        if self._output_format is OutputFormat.JSON:
            self._write_json(self._stderr, {"error": payload})
        else:
            self._stderr.write(
                API_TOKEN_RE.sub("[redacted]", f"error: {payload['message']}\n")
            )

    def errors(self, errors: Sequence[CliError]) -> None:
        """Report all failures in input order, keeping the single-error envelope."""
        if self._output_format is OutputFormat.JSON and len(errors) > 1:
            self._write_json(
                self._stderr,
                {"errors": [self._error_payload(error) for error in errors]},
            )
        else:
            for error in errors:
                self.error(error)

    @staticmethod
    def _error_payload(error: CliError) -> dict[str, str]:
        code = error.code if isinstance(error.code, str) else "command_failed"
        message = error.message if isinstance(error.message, str) else "Command failed."
        return {"code": code, "message": message}

    @staticmethod
    def _write_json(stream: TextIO, payload: Mapping[str, Any]) -> None:
        content = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        stream.write(API_TOKEN_RE.sub("[redacted]", content) + "\n")
