"""Require executed branch-coverage data in every producer's report."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from coverage import CoverageData
from coverage.exceptions import CoverageException


def main(argv: Sequence[str] | None = None) -> int:
    """Validate all reports before the workflow combines them."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", nargs="+", type=Path)
    args = parser.parse_args(argv)

    for report in args.reports:
        data = CoverageData(basename=str(report))
        try:
            if not report.is_file():
                raise CoverageException("coverage data file is missing")
            data.read()
            if not data.has_arcs() or not any(
                data.arcs(filename) for filename in data.measured_files()
            ):
                raise CoverageException("no measured branch coverage data")
        except (CoverageException, OSError) as exc:
            print(f"error: {report}: {exc}", file=sys.stderr)
            return 1
        finally:
            data.close()
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised by Pytest and CI
    raise SystemExit(main())
