"""Entry point of the short-lived presentation preview process."""

import sys

from markweave.presentations.preview import serve_one

if __name__ == "__main__":  # pragma: no cover - runs in the preview process
    serve_one(sys.stdin.buffer, sys.stdout.buffer)
