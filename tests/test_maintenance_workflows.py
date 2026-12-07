"""Repository contracts for scheduled dependency and mutation maintenance."""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
DEPENDABOT = ROOT / ".github/dependabot.yml"
MUTATION_WORKFLOW = ROOT / ".github/workflows/mutation.yml"


def load_strings(path: Path) -> dict[str, Any]:
    """Load workflow keys without YAML 1.1 coercing GitHub's `on` key."""

    loaded = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(loaded, dict)
    if True in loaded and "on" not in loaded:
        loaded["on"] = loaded.pop(True)
    return loaded


@pytest.mark.unit
def test_dependabot_covers_every_dependency_ecosystem_weekly_in_groups() -> None:
    config = load_strings(DEPENDABOT)
    updates = config["updates"]
    assert isinstance(updates, list)
    by_ecosystem: dict[str, list[dict[str, Any]]] = {}
    for entry in updates:
        by_ecosystem.setdefault(entry["package-ecosystem"], []).append(entry)
    assert set(by_ecosystem) == {"uv", "npm", "docker", "github-actions"}
    assert "pip" not in by_ecosystem
    assert by_ecosystem["uv"][0]["directory"] == "/"
    assert by_ecosystem["github-actions"][0]["directory"] == "/"
    assert [entry["directory"] for entry in by_ecosystem["npm"]] == [
        "/",
        "/toolchain/document-engines",
    ]
    assert by_ecosystem["docker"][0]["directories"] == [
        "/",
        "/toolchain/document-engines",
    ]
    for update in updates:
        assert update["schedule"]["interval"] == "weekly"
        assert update["schedule"]["timezone"] == "Etc/UTC"
        assert update["groups"]
        assert int(update["open-pull-requests-limit"]) <= 5


@pytest.mark.unit
def test_mutation_campaign_runs_the_reviewed_full_scope_and_retains_evidence() -> None:
    workflow = load_strings(MUTATION_WORKFLOW)
    assert workflow["on"]["workflow_dispatch"] is None
    job = workflow["jobs"]["mutation"]
    assert job["name"] == "Mutation / full campaign"
    run_step = next(
        step
        for step in job["steps"]
        if step["name"] == "Run the reviewed full mutation campaign"
    )
    assert run_step["env"] == {"MUTATION_MODE": "all"}
    assert 'scripts.ci.run_mutation_campaign --mode "$MUTATION_MODE"' in run_step["run"]
    artifact_step = next(
        step for step in job["steps"] if step["name"] == "Retain mutation evidence"
    )
    assert artifact_step["if"] == "${{ always() }}"
    assert artifact_step["with"]["path"] == "mutation-results/report.json"
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    versions = [
        package["version"] for package in lock["package"] if package["name"] == "mutmut"
    ]
    assert len(versions) == 1
    assert f"mutmut=={versions[0]}" in pyproject["dependency-groups"]["dev"]
    assert "mutmut" in pyproject["tool"]


@pytest.mark.unit
def test_mutation_output_is_ignored_but_configuration_is_tracked() -> None:
    ignored = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert ignored.count("mutants/") == 1
    assert ".github/" not in ignored
