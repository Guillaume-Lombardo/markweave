"""Exercise the workflow's coverage combine step with real Coverage.py data."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml
from coverage import CoverageData

from scripts.ci.validate_ci import WorkflowLoader


@pytest.mark.integration
@pytest.mark.parametrize("unreadable", [False, True], ids=["complete", "unreadable"])
def test_coverage_step_requires_readable_reports(
    tmp_path: Path, unreadable: bool
) -> None:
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

    producers = ("light-coverage/0", "light-coverage/1", "distributed-coverage")
    for index, producer in enumerate(producers):
        source = tmp_path / f"shard_{index}.py"
        source.write_text("value = 1\n", encoding="utf-8")
        artifact = tmp_path / "artifacts" / producer / ".coverage"
        artifact.parent.mkdir(parents=True)
        if unreadable and producer == "light-coverage/1":
            artifact.write_text("not a coverage database\n", encoding="utf-8")
        else:
            data = CoverageData(basename=str(artifact))
            data.add_arcs({str(source): [(-1, 1), (1, -1)]})
            data.write()

    result = subprocess.run(
        ["bash", "-c", combine],
        cwd=tmp_path,
        env={**os.environ, "UV_PROJECT": str(repository)},
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    report = tmp_path / "coverage.json"
    if unreadable:
        assert result.returncode != 0
        assert "artifacts/light-coverage/1/.coverage" in result.stderr
        assert not report.exists()
    else:
        assert result.returncode == 0, result.stderr
        payload = json.loads(report.read_text(encoding="utf-8"))
        assert set(payload["files"]) == {"shard_0.py", "shard_1.py", "shard_2.py"}
