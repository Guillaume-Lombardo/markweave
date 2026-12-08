"""Combine coverage reports and require every input measurement to survive."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from contextlib import closing
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from coverage import Coverage, CoverageData
from coverage.exceptions import CoverageException, CoverageWarning
from coverage.files import PathAliases


class _CoverageWithCachedAliases(Coverage):
    def _make_aliases(self) -> PathAliases:
        aliases = super()._make_aliases()
        # Share the exact mapping decisions made during the merge. Relative aliases
        # can grow as files are encountered, so remember the first result for each path.
        self.map_path = cache(aliases.map)
        aliases.map = self.map_path
        return aliases


@dataclass(frozen=True)
class FileMeasurements:
    lines: set[int]
    arcs: set[tuple[int, int]]


def _measurements(data: CoverageData) -> dict[str, FileMeasurements]:
    return {
        filename: FileMeasurements(
            lines=set(data.lines(filename) or ()),
            arcs=set(data.arcs(filename) or ()),
        )
        for filename in data.measured_files()
    }


def _read_report(report: Path) -> dict[str, FileMeasurements]:
    with closing(CoverageData(basename=str(report))) as data:
        try:
            if not report.is_file():
                raise CoverageException("coverage data file is missing")
            data.read()
            files = _measurements(data) if data.has_arcs() else {}
            if not any(measurements.arcs for measurements in files.values()):
                raise CoverageException("no measured branch coverage data")
        except (
            CoverageException,
            CoverageWarning,
            OSError,
            TypeError,
            ValueError,
        ) as exc:
            raise CoverageException(f"{report}: {exc}") from exc
    return files


def _combine_reports(reports: list[Path]) -> None:
    # Coverage.py removes the inputs as it combines them.
    inputs = [(report, _read_report(report)) for report in reports]
    coverage = _CoverageWithCachedAliases(messages=True)
    with closing(coverage.get_data()) as data:
        coverage.combine(data_paths=[str(report) for report in reports], strict=True)
        combined = _measurements(data)
        # Trust context provenance in artifacts from this CI run. This guard catches
        # accidental losses in aggregate coverage, where shards may overlap.
        for report, files in inputs:
            for filename, expected in files.items():
                actual = combined.get(coverage.map_path(filename))
                if (
                    actual is None
                    or not expected.lines.issubset(actual.lines)
                    or not expected.arcs.issubset(actual.arcs)
                ):
                    raise CoverageException(
                        f"{report}: combined coverage lost lines or arcs for {filename}"
                    )
        coverage.save()


def main(argv: Sequence[str] | None = None) -> int:
    """Write verified combined coverage data for the workflow."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("reports", nargs="+", type=Path)
    args = parser.parse_args(argv)

    try:
        _combine_reports(args.reports)
    except (CoverageException, CoverageWarning, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover - exercised by Pytest and CI
    raise SystemExit(main())
