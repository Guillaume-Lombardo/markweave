"""Exercise the workflow's coverage combine step with real Coverage.py data."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

import pytest
import yaml
from coverage import CoverageData

from scripts.ci.validate_ci import WorkflowLoader


def _run_coverage_step(directory: Path) -> subprocess.CompletedProcess[str]:
    repository = Path(__file__).resolve().parents[3]
    workflow = yaml.load(
        (repository / ".github/workflows/ci.yml").read_text(encoding="utf-8"),
        Loader=WorkflowLoader,  # noqa: S506 - WorkflowLoader extends SafeLoader.
    )
    combine = next(
        step["run"]
        for step in workflow["jobs"]["python-coverage"]["steps"]
        if step["name"] == "Combine complete Python coverage"
    )
    return subprocess.run(
        ["bash", "-c", combine],
        cwd=directory,
        env={
            **os.environ,
            "UV_PROJECT": str(repository),
            "PYTHONPATH": str(repository),
        },
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def _write_coverage_report(
    artifact: Path, source: Path, kind: str, arcs: list[tuple[int, int]]
) -> None:
    artifact.parent.mkdir(parents=True)
    if kind == "missing":
        return
    if kind == "unreadable":
        artifact.write_text("not a coverage database\n", encoding="utf-8")
        return
    if kind == "foreign-sqlite":
        with closing(sqlite3.connect(artifact)) as database:
            database.execute("CREATE TABLE unrelated (id INTEGER PRIMARY KEY)")
        return

    data = CoverageData(basename=str(artifact))
    match kind:
        case "empty-coverage":
            data.add_arcs({})
        case "only-filenames":
            data.add_arcs({})
            data.touch_file(str(source))
        case "line-only":
            data.add_lines({str(source): [1]})
        case "complete" | "dropped-arcs" | "invalid-branch-metadata":
            data.add_arcs({str(source): arcs})
        case _:
            raise ValueError(f"Unknown test report kind: {kind}")
    data.write()
    data.close()

    corruptions = {
        "dropped-arcs": "DELETE FROM context",
        "invalid-branch-metadata": "UPDATE meta SET value = 'invalid' WHERE key = 'has_arcs'",
    }
    if kind in corruptions:
        with closing(sqlite3.connect(artifact)) as database, database:
            database.execute(corruptions[kind])


@pytest.mark.integration
@pytest.mark.parametrize(
    ("kind", "error"),
    [
        ("complete", None),
        ("missing", "coverage data file is missing"),
        ("unreadable", "file is not a database"),
        ("foreign-sqlite", "no measured branch coverage data"),
        ("empty-coverage", "no measured branch coverage data"),
        ("only-filenames", "no measured branch coverage data"),
        ("line-only", "no measured branch coverage data"),
        ("dropped-arcs", "combined coverage lost lines or arcs for"),
        ("invalid-branch-metadata", "invalid literal for int()"),
    ],
)
def test_coverage_step_preserves_measured_branch_data(
    tmp_path: Path, kind: str, error: str | None
) -> None:
    producers = ("light-coverage/0", "light-coverage/1", "distributed-coverage")
    for index, producer in enumerate(producers):
        source = tmp_path / f"shard_{index}.py"
        source.write_text("value = 1\n", encoding="utf-8")
        arcs = [(-1, 1), (1, -1)]
        if kind == "dropped-arcs" and index < 2:
            # Both shards cover the same lines through the branch condition.
            # The second contributes an exit arc only it executed.
            source = tmp_path / "shared_branch.py"
            source.write_text(
                "value = 1\n" * 20 + "if __name__ == '__main__':\n    value += 1\n",
                encoding="utf-8",
            )
            arcs = [(-1, 1), *((line, line + 1) for line in range(1, 21))]
            arcs.extend([(21, 22), (22, -1)] if index == 0 else [(21, -1)])
        artifact = tmp_path / "artifacts" / producer / ".coverage"
        report_kind = kind if producer == "light-coverage/1" else "complete"
        if report_kind == "only-filenames":
            source = tmp_path / "shard_0.py"
        _write_coverage_report(artifact, source, report_kind, arcs)

    result = _run_coverage_step(tmp_path)
    report = tmp_path / "coverage.json"
    if error is not None:
        assert result.returncode != 0
        assert "artifacts/light-coverage/1/.coverage" in result.stderr
        assert error in result.stderr
        assert not report.exists()
    else:
        assert result.returncode == 0, result.stderr
        payload = json.loads(report.read_text(encoding="utf-8"))
        assert set(payload["files"]) == {"shard_0.py", "shard_1.py", "shard_2.py"}


@pytest.mark.integration
@pytest.mark.parametrize("configured_aliases", [True, False], ids=["paths", "relative"])
def test_coverage_step_keeps_both_branches_when_paths_are_remapped(
    tmp_path: Path, configured_aliases: bool
) -> None:
    relative_source = Path("pkg/branch.py")
    local_source = tmp_path / relative_source
    local_source.parent.mkdir()
    local_source.write_text(
        "if __name__ == '__main__':\n    value = 1\nelse:\n    value = 0\n",
        encoding="utf-8",
    )
    if configured_aliases:
        remote_source = tmp_path / "other-checkout" / relative_source
        configuration = f"[paths]\nsource =\n    {local_source.parent}\n    {remote_source.parent}\n"
        shared_source = local_source
        remapped_source = remote_source
    else:
        configuration = "[run]\nrelative_files = true\n"
        shared_source = relative_source
        remapped_source = local_source
    (tmp_path / ".coveragerc").write_text(configuration, encoding="utf-8")

    first_branch = [(-1, 1), (1, 2), (2, -1)]
    second_branch = [(-1, 1), (1, 4), (4, -1)]
    for producer, source, arcs in (
        ("light-coverage/0", shared_source, first_branch),
        ("light-coverage/1", remapped_source, second_branch),
        ("distributed-coverage", shared_source, first_branch),
    ):
        artifact = tmp_path / "artifacts" / producer / ".coverage"
        _write_coverage_report(artifact, source, "complete", arcs)

    result = _run_coverage_step(tmp_path)
    assert result.returncode == 0, result.stderr
    report = json.loads((tmp_path / "coverage.json").read_text(encoding="utf-8"))
    assert set(report["files"]) == {"pkg/branch.py"}
    assert report["files"]["pkg/branch.py"]["executed_branches"] == [[1, 2], [1, 4]]
