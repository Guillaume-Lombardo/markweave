#!/usr/bin/env python3
"""Reproduce an exporter that can produce standard PDF but rejects profile options."""

import os
import sys

if __name__ == "__main__":
    if any(argument.startswith("pdf:writer_pdf_Export:") for argument in sys.argv[1:]):
        raise SystemExit(1)
    os.execv("/usr/local/bin/soffice", ["soffice", *sys.argv[1:]])  # noqa: S606 - fixed test executable
