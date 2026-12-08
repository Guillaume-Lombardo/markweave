"""Entry point of the short-lived presentation preview process."""

import sys
from collections.abc import Sequence
from typing import IO

from markweave.presentations.preview import limit_preview_process, serve_one


def main(
    arguments: Sequence[str] | None = None,
    source: IO[bytes] | None = None,
    sink: IO[bytes] | None = None,
) -> None:
    """Apply the memory limit before reading the request, then serve it."""
    selected = sys.argv[1:] if arguments is None else arguments
    limit_preview_process(int(selected[0]))
    serve_one(source or sys.stdin.buffer, sink or sys.stdout.buffer)


if __name__ == "__main__":  # pragma: no cover - runs in the preview process
    main()
