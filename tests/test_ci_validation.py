"""Tests for repository-local CI security validation."""

from __future__ import annotations

import json
import shlex
from dataclasses import replace
from pathlib import Path

import pytest
import yaml

from scripts.ci.validate_ci import (
    ReleaseWorkflowPolicy,
    WorkflowLoader,
    discover_python_sources,
    discover_workflow_paths,
    main,
    validate_container_publish_pair_text,
    validate_container_qualify_workflow_text,
    validate_container_release_workflow_text,
    validate_final_image_registry,
    validate_production_release_workflow_text,
    validate_python_imports,
    validate_registry_text,
    validate_release_qualification_dry_run_workflow_text,
    validate_release_workflow_text,
    validate_workflow_files,
    validate_workflow_text,
)

FULL_SHA_A = "a" * 40
FULL_SHA_B = "b" * 40
FULL_SHA_C = "c" * 40
FULL_SHA_D = "d" * 40
FULL_SHA_E = "e" * 40
MISSING_LIGHT_SHARD_COMMAND = (
    "missing required workflow command: 'uv run python -m "
    'scripts.ci.engine_userns_gate -- uv run pytest -m "unit or light_coverage" '
    "-n auto --dist loadgroup"
)
MISSING_COVERAGE_COMBINE_COMMAND = (
    "missing required workflow command: 'set -euo pipefail\\nreports=(\\n"
)
MISSING_CHANGED_COVERAGE_COMMAND = (
    "missing required workflow command: "
    "'uv run python -m scripts.ci.check_changed_coverage"
)
PACKAGE_PLACEHOLDER = "PACKAGE_NAME_FROM_APPROVED_POLICY"
VERSION_PLACEHOLDER = "0+version.from.approved.policy"
ARTIFACT_PATH_PLACEHOLDER = "ARTIFACT_DIRECTORY_FROM_APPROVED_POLICY"
ARTIFACT_NAME_PLACEHOLDER = "ARTIFACT_NAME_FROM_APPROVED_POLICY"
MANIFEST_PLACEHOLDER = "release-integrity.json"
CONSTRAINT_PLACEHOLDER = "CONSTRAINT_FILE_FROM_APPROVED_POLICY"
BUILD_COMMAND = shlex.join(
    [
        "uv",
        "run",
        "python",
        "-m",
        "scripts.release.build",
        "--output",
        ARTIFACT_PATH_PLACEHOLDER,
        "--name",
        PACKAGE_PLACEHOLDER,
        "--version",
        VERSION_PLACEHOLDER,
        "--constraint",
        CONSTRAINT_PLACEHOLDER,
    ]
)
ARTIFACT_VERIFY_COMMAND = shlex.join(
    [
        "uv",
        "run",
        "python",
        "-m",
        "scripts.release.artifacts",
        "verify",
        "--directory",
        ARTIFACT_PATH_PLACEHOLDER,
        "--name",
        PACKAGE_PLACEHOLDER,
        "--version",
        VERSION_PLACEHOLDER,
        "--manifest-name",
        MANIFEST_PLACEHOLDER,
    ]
)
CLEAN_INSTALL_COMMAND = shlex.join(
    [
        "uv",
        "run",
        "python",
        "-m",
        "scripts.release.verify_install",
        "--directory",
        ARTIFACT_PATH_PLACEHOLDER,
        "--name",
        PACKAGE_PLACEHOLDER,
        "--version",
        VERSION_PLACEHOLDER,
        "--manifest-name",
        MANIFEST_PLACEHOLDER,
    ]
)
RELEASE_POLICY = ReleaseWorkflowPolicy(
    approved_triggers=frozenset({"release"}),
    approved_tag_patterns=None,
    distribution_name=PACKAGE_PLACEHOLDER,
    version=VERSION_PLACEHOLDER,
    artifact_upload_action=f"actions/upload-artifact@{FULL_SHA_D}",
    artifact_download_action=f"actions/download-artifact@{FULL_SHA_D}",
    checkout_action=f"actions/checkout@{FULL_SHA_A}",
    setup_python_action=f"actions/setup-python@{FULL_SHA_B}",
    setup_uv_action=f"astral-sh/setup-uv@{FULL_SHA_C}",
    pypi_publish_action=f"pypa/gh-action-pypi-publish@{FULL_SHA_E}",
    artifact_name=ARTIFACT_NAME_PLACEHOLDER,
    artifact_directory=ARTIFACT_PATH_PLACEHOLDER,
    manifest_name=MANIFEST_PLACEHOLDER,
    constraint=CONSTRAINT_PLACEHOLDER,
    publishable_paths=(
        f"{ARTIFACT_PATH_PLACEHOLDER}/*.whl",
        f"{ARTIFACT_PATH_PLACEHOLDER}/*.tar.gz",
    ),
)


def _assert_reports(errors: list[str], *expected: str) -> None:
    """Require each expected rule error, not just any error such as the digest."""
    for message in expected:
        assert any(message in error for error in errors), (message, errors)


def _workflow_with_version(workflow: str, version: str) -> str:
    replacement = shlex.quote(version)
    return workflow.replace(VERSION_PLACEHOLDER, replacement)


@pytest.fixture
def valid_release_workflow() -> str:
    """Describe a future release without selecting its production trigger policy."""
    return f"""\
name: Python release

on:
  release:
    types: [published]

permissions:
  contents: read

concurrency:
  group: release-${{{{ github.ref }}}}
  cancel-in-progress: false

jobs:
  build-and-verify:
    if: ${{{{ github.repository == 'Guillaume-Lombardo/markweave' }}}}
    runs-on: ubuntu-24.04
    timeout-minutes: 30
    steps:
      - name: Check out reviewed source
        uses: actions/checkout@{FULL_SHA_A}
        with:
          persist-credentials: false
      - name: Set up clean Python 3.14
        uses: actions/setup-python@{FULL_SHA_B}
        with:
          python-version: "3.14"
          check-latest: false
      - name: Set up uv
        uses: astral-sh/setup-uv@{FULL_SHA_C}
        with:
          version: "0.12.1"
          enable-cache: false
      - name: Validate the reviewed release identity
        run: |
          set -euo pipefail
          test "$GITHUB_REF_TYPE" = tag
          test "$GITHUB_REF_NAME" = v{VERSION_PLACEHOLDER}
      - name: Build distributions exactly once
        run: {BUILD_COMMAND}
      - name: Verify artifact integrity and metadata
        run: {ARTIFACT_VERIFY_COMMAND}
      - name: Verify clean Python 3.14 installation and public import
        run: {CLEAN_INSTALL_COMMAND}
      - name: Transfer verified artifacts
        uses: actions/upload-artifact@{FULL_SHA_D}
        with:
          name: {ARTIFACT_NAME_PLACEHOLDER}
          path: |
            {ARTIFACT_PATH_PLACEHOLDER}/*.whl
            {ARTIFACT_PATH_PLACEHOLDER}/*.tar.gz
          if-no-files-found: error
  publish:
    needs: build-and-verify
    if: ${{{{ github.repository == 'Guillaume-Lombardo/markweave' }}}}
    runs-on: ubuntu-24.04
    timeout-minutes: 10
    environment: pypi
    permissions:
      id-token: write
    steps:
      - name: Recheck PyPI name availability
        run: |
          set -euo pipefail
          for url in https://pypi.org/pypi/markweave/json https://pypi.org/simple/markweave/; do
            status="$(curl --silent --show-error --output /dev/null --write-out '%{{http_code}}' "$url")"
            test "$status" = 404
          done
      - name: Download verified artifacts
        uses: actions/download-artifact@{FULL_SHA_D}
        with:
          name: {ARTIFACT_NAME_PLACEHOLDER}
          path: {ARTIFACT_PATH_PLACEHOLDER}
      - name: Publish exact artifacts
        uses: pypa/gh-action-pypi-publish@{FULL_SHA_E}
        with:
          packages-dir: {ARTIFACT_PATH_PLACEHOLDER}/
          attestations: true
"""


@pytest.mark.unit
def test_committed_workflow_satisfies_local_security_policy() -> None:
    """The real workflow is covered by the same validator used in CI."""
    workflow = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert validate_workflow_text(workflow) == []


@pytest.mark.unit
@pytest.mark.parametrize(
    "timeout_minutes, valid",
    [(10, False), (14, False), (15, True), (16, False), (25, False), (40, False)],
)
def test_light_python_shard_timeout_is_reviewed_bound(
    timeout_minutes: int, valid: bool
) -> None:
    workflow = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    original = "  python-tests:\n    name: CI / Python tests (${{ matrix.shard }})\n    runs-on: ubuntu-24.04\n    timeout-minutes: 15"
    assert original in workflow
    candidate = workflow.replace(
        original,
        original.replace("timeout-minutes: 15", f"timeout-minutes: {timeout_minutes}"),
        1,
    )
    errors = validate_workflow_text(candidate)
    assert (errors == []) is valid
    if not valid:
        assert "light Python shards must use the reviewed 15-minute bound" in errors


@pytest.mark.unit
def test_approved_complete_suite_schedule_and_parallelism_are_fixed() -> None:
    workflow = yaml.load(
        Path(".github/workflows/ci.yml").read_text(encoding="utf-8"),
        Loader=WorkflowLoader,  # noqa: S506 - no Python object constructors
    )

    assert workflow["on"]["schedule"] == [{"cron": "17 3 * * 0"}]
    assert workflow["jobs"]["light"]["timeout-minutes"] == 20
    assert workflow["jobs"]["heavy"]["timeout-minutes"] == 45
    assert workflow["jobs"]["heavy"]["strategy"]["max-parallel"] == 8
    assert workflow["jobs"]["build-images"]["timeout-minutes"] == 30
    assert workflow["jobs"]["final-image"]["timeout-minutes"] == 30
    assert workflow["jobs"]["final-image"]["strategy"]["max-parallel"] == 8


@pytest.mark.unit
@pytest.mark.parametrize(
    "event", ["schedule", "release", "merge_group", "workflow_dispatch"]
)
def test_complete_suite_events_cannot_omit_domains(event: str) -> None:
    workflow = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    changed_lines = [
        line.replace(f"github.event_name == '{event}'", "false")
        if line.lstrip().startswith(("COMPLETE_SUITE:", "MUTATION_MODE:"))
        else line
        for line in workflow.splitlines()
    ]
    errors = validate_workflow_text("\n".join(changed_lines))
    for job in ("detect", "mutation"):
        assert any(f"{job} must run the complete suite" in error for error in errors)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("needle", "replacement", "message"),
    [
        *(
            (
                "      max-parallel: 8\n      matrix:\n        domain: "
                f"${{{{ fromJSON(needs.detect.outputs.{output}) }}}}",
                "      max-parallel: 2\n      matrix:\n        domain: "
                f"${{{{ fromJSON(needs.detect.outputs.{output}) }}}}",
                "heavy domains must run the reviewed matrix with max-parallel 8",
            )
            for output in ("heavy-domains", "image-domains")
        ),
        *(
            (
                f"          cache-suffix: py314-heavy\n{following}",
                f"          cache-suffix: py314-${{{{ matrix.domain }}}}\n{following}",
                "heavy domains must share the 'py314-heavy' uv cache suffix",
            )
            for following in (
                "          save-cache: ${{ github.event_name == 'push'",
                "          save-cache: false\n      - name: Synchronize locked "
                "dependencies\n        run: uv sync --locked --all-groups\n"
                "      - name: Restore verified LibreOffice RPM archive",
                "          save-cache: false\n      - name: Synchronize locked "
                "dependencies\n        run: uv sync --locked --all-groups\n"
                "      - name: Verify preinstalled rootless Podman for container",
            )
        ),
        *(
            (
                f"      - name: {step}\n        run: |\n          set -euo pipefail\n"
                '          podman_version="$(podman version --format '
                "'{{.Client.Version}}')\"\n"
                '          [[ "$podman_version" =~ ^([0-9]+)\\.[0-9]+\\.[0-9]+ ]]\n'
                "          (( BASH_REMATCH[1] >= 4 ))\n",
                f"      - name: {step}\n        run: |\n          set -euo pipefail\n"
                "          sudo apt-get update\n          sudo apt-get install --yes "
                "podman\n",
                "missing required workflow command",
            )
            for step in (
                "Verify preinstalled rootless Podman for image builds",
                "Verify preinstalled rootless Podman for container validation",
            )
        ),
    ],
)
def test_heavy_matrix_parallelism_cache_and_podman_contract_are_enforced(
    needle: str, replacement: str, message: str
) -> None:
    workflow = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert workflow.count(needle) == 1
    errors = validate_workflow_text(workflow.replace(needle, replacement, 1))
    assert any(message in error for error in errors), errors


@pytest.mark.unit
def test_heavy_jobs_assert_the_preinstalled_podman_instead_of_installing_it() -> None:
    workflow = yaml.load(
        Path(".github/workflows/ci.yml").read_text(encoding="utf-8"),
        Loader=WorkflowLoader,  # noqa: S506 - no Python object constructors
    )
    for job, name in (
        ("heavy", "Verify preinstalled rootless Podman for Compose validation"),
        ("build-images", "Verify preinstalled rootless Podman for image builds"),
        ("final-image", "Verify preinstalled rootless Podman for container validation"),
    ):
        step = next(
            step for step in workflow["jobs"][job]["steps"] if step["name"] == name
        )
        assert "apt-get" not in step["run"]
        assert "podman version --format '{{.Client.Version}}'" in step["run"]
        assert "grep -Fx true" in step["run"]


@pytest.mark.unit
def test_ci_evidence_uploads_are_archived() -> None:
    workflow = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert workflow.count("uses: actions/upload-artifact@") == 8
    assert "archive: false" not in workflow


def _action_pin(workflow: str, action: str) -> str:
    return next(
        line.strip().removeprefix("uses: ")
        for line in workflow.splitlines()
        if line.strip().startswith(f"uses: {action}@")
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("workflow_name", "action"),
    [
        ("ci.yml", "actions/setup-node"),
        ("container-qualify.yml", "astral-sh/setup-uv"),
        ("container-release.yml", "docker/login-action"),
        ("mutation.yml", "actions/checkout"),
        ("release-qualification-dry-run.yml", "actions/checkout"),
        ("release.yml", "pypa/gh-action-pypi-publish"),
    ],
)
def test_committed_workflow_accepts_action_pin_bumps(
    tmp_path: Path, workflow_name: str, action: str
) -> None:
    workflow = Path(f".github/workflows/{workflow_name}").read_text(encoding="utf-8")
    bumped = workflow.replace(
        _action_pin(workflow, action), f"{action}@{FULL_SHA_A} # v99.0.0"
    )
    assert bumped != workflow
    path = tmp_path / workflow_name
    path.write_text(bumped, encoding="utf-8")

    assert validate_workflow_files([path]) == []


@pytest.mark.unit
@pytest.mark.parametrize(
    ("replacement", "error"),
    [
        ("actions/checkout@v7 # v7.0.1", "must be pinned"),
        ("actions/checkout@abc123 # v7.0.1", "not a full commit SHA"),
        (f"third-party/checkout@{FULL_SHA_A} # v7.0.1", "not allowlisted"),
        (f"actions/checkout@{FULL_SHA_A}", "must have an inline version comment"),
        (
            f"actions/checkout@{FULL_SHA_A} # latest",
            "must have an inline version comment",
        ),
        (
            f"actions/checkout@{FULL_SHA_A} # {{version}}",
            "has inconsistent SHA and version pins",
        ),
        (
            f"actions/checkout@{FULL_SHA_A} # v99.0.0",
            "has inconsistent SHA and version pins",
        ),
    ],
)
def test_automatic_release_rejects_invalid_action_pin(
    replacement: str, error: str
) -> None:
    workflow = Path(".github/workflows/release.yml").read_text(encoding="utf-8")
    pin = _action_pin(workflow, "actions/checkout")
    version = pin.partition(" # ")[2]
    candidate = workflow.replace(pin, replacement.format(version=version), 1)
    _assert_reports(validate_production_release_workflow_text(candidate), error)


@pytest.mark.unit
def test_ci_rejects_different_version_comments_for_the_same_sha() -> None:
    workflow = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    pin = _action_pin(workflow, "actions/upload-artifact")
    reference, _, _ = pin.partition(" # ")
    drifted = workflow.replace(pin, f"{reference} # v99.0.0", 1)

    _assert_reports(
        validate_workflow_text(drifted), "has inconsistent SHA and version pins"
    )


@pytest.mark.unit
def test_alternate_allowlisted_action_still_changes_canonical_policy() -> None:
    workflow = Path(".github/workflows/mutation.yml").read_text(encoding="utf-8")
    original = _action_pin(workflow, "actions/setup-python")
    other = _action_pin(workflow, "actions/upload-artifact")
    candidate = workflow.replace(original, other, 1)

    _assert_reports(
        validate_workflow_text(candidate, workflow_name="mutation.yml"),
        "do not match the reviewed canonical policy",
    )


@pytest.mark.unit
def test_ci_uses_only_github_hosted_runners() -> None:
    """The upload-artifact v7 runner floor is delegated to GitHub-hosted images."""
    workflow = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert workflow.count("runs-on: ubuntu-24.04") == 12
    assert "self-hosted" not in workflow


@pytest.mark.unit
@pytest.mark.parametrize(
    ("needle", "replacement", "message"),
    [
        (
            "      contents: read\n    steps:",
            "      contents: read\n      packages: write\n    steps:",
            "light job permissions must be exactly contents: read",
        ),
        (
            "github.event.pull_request.head.repo.full_name == github.repository",
            "github.repository == github.repository",
            "public alignment must receive the exact event commits and only the "
            "ephemeral read-only GitHub API token",
        ),
        (
            "          GITHUB_API_TOKEN: >-",
            "          GITHUB_API_TOKEN: attacker-controlled",
            "public alignment must receive the exact event commits and only the "
            "ephemeral read-only GitHub API token",
        ),
        (
            "github.event_name == 'workflow_dispatch' ||",
            "",
            "public alignment must receive the exact event commits and only the "
            "ephemeral read-only GitHub API token",
        ),
        (
            "          HEAD_SHA: ${{ github.sha }}\n        run: >-",
            "          HEAD_SHA: ${{ github.event.pull_request.head.sha }}\n        run: >-",
            "public alignment must receive the exact event commits and only the "
            "ephemeral read-only GitHub API token",
        ),
        (
            "      - name: Verify public release alignment\n        env:",
            "      - name: Verify public release alignment\n        if: ${{ false }}\n        env:",
            "step 'Verify public release alignment' in job 'light' must not define a condition",
        ),
    ],
)
def test_ci_binds_public_alignment_to_reviewed_commits_and_read_only_credentials(
    needle: str, replacement: str, message: str
) -> None:
    workflow = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")

    errors = validate_workflow_text(
        workflow.replace(needle, replacement, 1), workflow_name="ci.yml"
    )

    assert message in errors


@pytest.mark.unit
def test_document_engine_job_installs_checksum_locked_document_engines() -> None:
    workflow = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "if: ${{ matrix.domain == 'document-engines' }}" in workflow
    assert (
        "https://github.com/jgm/pandoc/releases/download/3.10.2/"
        "pandoc-3.10.2-linux-amd64.tar.gz"
    ) in workflow
    assert (
        "c7edd535941c48be6a362081a748272837de81ae11777202d9c341d3d8261c9a" in workflow
    )
    assert "sha256sum --check --strict" in workflow
    assert (
        "878e5ab495b8a694980fca61bc09b37e651ccedce2291c73434d16e48a2646fd" in workflow
    )
    assert (
        "59f0e221a709f5967d674f8cdc909bcfe1d29424bcbb2beeb6f6a36ebe946870" in workflow
    )
    assert 'PUPPETEER_SKIP_DOWNLOAD: "true"' in workflow
    assert _action_pin(workflow, "actions/setup-node")
    assert "node-version: 22.23.1" in workflow
    assert 'test "$(node --version)" = "v22.23.1"' in workflow
    assert (
        "npm ci --prefix toolchain/document-engines --omit=dev --ignore-scripts"
        in workflow
    )
    assert "mmdc --version" in workflow
    assert "google-chrome-stable --version" in workflow
    assert 'apt-get install --yes --allow-downgrades "$chrome_deb"' in workflow
    assert "npm run test:web-browser" not in workflow
    assert "awk '{$1=$1; print}'" in workflow


@pytest.mark.unit
def test_native_browser_support_coverage_is_blocking() -> None:
    package = json.loads(Path("package.json").read_text(encoding="utf-8"))
    runner = Path("scripts/run-web-tests.mjs").read_text(encoding="utf-8")

    assert package["scripts"]["test:web"] == "node scripts/run-web-tests.mjs"
    for contract in (
        "--experimental-test-coverage",
        "--test-coverage-include=tests/e2e/browser-helpers.mjs",
        "--test-coverage-lines=90",
        "--test-coverage-branches=90",
        "--test-coverage-functions=90",
        "coverage does not meet threshold",
    ):
        assert contract in runner


@pytest.mark.unit
def test_validator_requires_pinned_chrome_downgrade_support() -> None:
    workflow = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    weakened = workflow.replace(" --allow-downgrades", "")

    assert "pinned Chrome installation must permit an explicit downgrade" in (
        validate_workflow_text(weakened)
    )


@pytest.mark.unit
def test_validator_rejects_stale_legacy_browser_workflow() -> None:
    """The deleted legacy browser suite cannot remain wired into CI."""
    workflow = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    stale = workflow.replace(
        "      - name: Prepare the RustFS test bucket",
        "      - name: Run removed legacy browser workflow\n"
        "        run: npm run test:web-browser\n"
        "      - name: Prepare the RustFS test bucket",
    )
    assert any(
        "legacy browser workflow" in error for error in validate_workflow_text(stale)
    )


@pytest.mark.unit
def test_e2e_matrix_installs_rootless_runtime_and_retains_only_failures() -> None:
    workflow = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "if: ${{ startsWith(matrix.domain, 'compose-') }}" in workflow
    assert "matrix.domain == 'document-engines'" in workflow
    assert "Set up pinned Node for rootless E2E" in workflow
    assert "failure() && startsWith(matrix.domain, 'e2e-')" in workflow
    assert (
        "artifacts/e2e/${{ startsWith(matrix.domain, 'e2e-standalone-') "
        "&& 'standalone' || 'distributed' }}" in workflow
    )


@pytest.mark.unit
def test_frontend_heavy_domain_uses_the_exact_pinned_node_runtime() -> None:
    workflow = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert "- name: Set up pinned Node for frontend smoke" in workflow
    assert "if: ${{ matrix.domain == 'frontend' }}" in workflow
    assert "node-version: 24.19.0" in workflow
    assert "pnpm-11.25.0-${{ hashFiles('pnpm-lock.yaml') }}" in workflow
    assert "T67" not in workflow
    assert "rerun_t67_benchmark" not in workflow
    node_pin = _action_pin(workflow, "actions/setup-node")
    weakened = workflow.replace(
        "- name: Set up pinned Node for frontend smoke\n"
        "        if: ${{ matrix.domain == 'frontend' }}\n"
        f"        uses: {node_pin}\n"
        "        with:\n"
        "          node-version: 24.19.0",
        "- name: Set up pinned Node for frontend smoke\n"
        "        if: ${{ matrix.domain == 'frontend' }}\n"
        f"        uses: {node_pin}\n"
        "        with:\n"
        "          node-version: 24",
    )
    assert "frontend smoke must use the reviewed pinned Node setup" in (
        validate_workflow_text(weakened)
    )


@pytest.mark.unit
def test_validator_rejects_successful_e2e_artifact_retention() -> None:
    """Browser and service evidence must not be uploaded from passing scenarios."""
    workflow = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    weakened = workflow.replace(
        "failure() && startsWith(matrix.domain, 'e2e-')",
        "always() && startsWith(matrix.domain, 'e2e-')",
    )
    assert any(
        "failure() && startsWith" in error for error in validate_workflow_text(weakened)
    )


@pytest.mark.unit
def test_validator_rejects_unpinned_action_and_secret_access() -> None:
    """Mutable action tags and secret reads are rejected together."""
    workflow = """\
jobs:
  check:
    steps:
      - uses: actions/checkout@v7
        env:
          TOKEN: ${{ secrets.DEPLOY_TOKEN }}
"""
    errors = validate_workflow_text(workflow)
    assert "every action reference must be pinned" in " ".join(errors)
    assert "forbidden workflow secret access" in errors


@pytest.mark.unit
def test_validator_rejects_short_hex_revision_and_missing_timeout() -> None:
    """Hex-looking abbreviations and unbounded jobs remain invalid pins."""
    workflow = "jobs:\n  check:\n    uses: owner/action@abc\n"
    errors = validate_workflow_text(workflow)
    assert "action revision is not a full commit SHA: 'abc'" in errors
    assert "every job must define a bounded timeout" in errors


@pytest.mark.unit
def test_validator_rejects_workflow_write_permission() -> None:
    """The workflow default remains read-only."""
    assert (
        "read-only workflow permissions must be exactly contents: read"
        in validate_workflow_text("permissions:\n  checks: write\n")
    )


@pytest.mark.unit
def test_ci_alert_permissions_and_trusted_event_guard_are_narrow() -> None:
    workflow = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    widened_token = workflow.replace("issues: write", "actions: write")
    assert (
        "main-ci-alert job permissions must be exactly contents: read and issues: write"
        in validate_workflow_text(widened_token)
    )
    widened_trigger = workflow.replace(
        "github.event_name == 'schedule' || github.event_name == 'push'",
        "github.event_name == 'schedule' || github.event_name == 'pull_request'",
    )
    assert "job 'main-ci-alert' condition does not match the explicit policy" in (
        validate_workflow_text(widened_trigger)
    )
    untrusted_job = workflow.replace(
        "  domain-plan:\n",
        "  domain-plan:\n    permissions: {issues: write}\n",
    )
    assert "read-only job 'domain-plan' must not override workflow permissions" in (
        validate_workflow_text(untrusted_job)
    )


@pytest.mark.unit
def test_validator_rejects_broad_cache_writes() -> None:
    """Pull requests, merge groups, forks, releases, and manual runs remain restore-only."""
    errors = validate_workflow_text(
        "save-cache: ${{ github.event_name != 'pull_request' }}\n"
    )
    assert "cache writes must be limited to trusted pushes on main" in errors


@pytest.mark.unit
def test_validator_rejects_broad_libreoffice_cache_writes() -> None:
    """Toolchain archives must never be written by pull requests or forks."""
    workflow = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    weakened = workflow.replace(
        "contains(fromJSON(needs.detect.outputs.image-roles), 'backend') && "
        "github.event_name == 'push'",
        "github.event_name != 'pull_request'",
        1,
    )
    assert weakened != workflow

    assert "LibreOffice cache writes must be limited to trusted main domains" in (
        validate_workflow_text(weakened)
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("needle", "replacement", "message"),
    [
        (
            'if [[ "$HEAVY_DOMAINS" == "[]" ]]; then',
            'if [[ "$HEAVY_RESULT" == "skipped" ]]; then',
            "HEAVY_DOMAINS",
        ),
        (
            'if [[ "$IMAGE_DOMAINS" == "[]" ]]; then',
            'if [[ "$BUILD_IMAGES_RESULT" == "skipped" ]]; then',
            "IMAGE_DOMAINS",
        ),
        (
            '  [[ "$FINAL_IMAGE_RESULT" == "success" ]]\n',
            "",
            "FINAL_IMAGE_RESULT",
        ),
        (
            '  [[ "$BUILD_IMAGES_RESULT" == "success" ]]\n',
            "",
            "BUILD_IMAGES_RESULT",
        ),
        (
            "'(($heavy + $image) | sort) == ($runnable | sort) and "
            "($heavy - $image) == $heavy'",
            "'true'",
            "RUNNABLE_DOMAINS",
        ),
        (
            "FINAL_IMAGE_RESULT: ${{ needs.final-image.result }}",
            "FINAL_IMAGE_RESULT: success",
            "final gate must bind every job result and domain partition",
        ),
        (
            "IMAGE_DOMAINS: ${{ needs.detect.outputs.image-domains }}",
            'IMAGE_DOMAINS: "[]"',
            "final gate must bind every job result and domain partition",
        ),
    ],
)
def test_gate_rejects_skipped_active_domain(
    needle: str, replacement: str, message: str
) -> None:
    """A selected active domain cannot be accepted as planned or skipped by the gate."""
    workflow = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert workflow.count(needle) == 1
    weakened = workflow.replace(needle, replacement)
    assert any(message in error for error in validate_workflow_text(weakened))


@pytest.mark.unit
def test_gate_rejects_a_failed_mutation_campaign() -> None:
    """The required aggregate must reject any non-success mutation result."""
    workflow = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    weakened = workflow.replace(
        '[[ "$MUTATION_RESULT" == "success" ]]',
        '[[ "$MUTATION_RESULT" == "failure" ]]',
        1,
    )

    assert any("MUTATION_RESULT" in error for error in validate_workflow_text(weakened))


@pytest.mark.unit
def test_validator_rejects_removed_changed_line_coverage() -> None:
    """Pull requests cannot bypass the changed application line threshold."""
    workflow = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    weakened = workflow.replace(
        "python -m scripts.ci.check_changed_coverage",
        "python -m scripts.ci.validate_ci",
    )
    assert any(
        "check_changed_coverage" in error for error in validate_workflow_text(weakened)
    )


@pytest.mark.unit
def test_validator_rejects_ungated_document_engine_domain() -> None:
    """Native document-engine tests must retain the namespace preflight."""
    workflow = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    weakened = workflow.replace(
        'if [[ "$CI_DOMAIN" == "document-engines" ]]; then',
        'if [[ "$CI_DOMAIN" == "unknown" ]]; then',
        1,
    )
    assert weakened != workflow
    _assert_reports(
        validate_workflow_text(weakened),
        "missing required workflow command: "
        '\'if [[ "$CI_DOMAIN" == "document-engines" ]]; then\\n'
        "  uv run python -m scripts.ci.engine_userns_gate",
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("original", "replacement", "message"),
    [
        (
            "      rustfs:\n        image: ghcr.io/rustfs/",
            "      minio:\n        image: ghcr.io/rustfs/",
            "distributed coverage must use the pinned storage services",
        ),
        (
            "      MARKWEAVE_TEST_S3_REGION: us-east-1\n",
            "",
            "distributed coverage must use the pinned storage services",
        ),
        (
            "postgres:18-alpine@sha256:63bdc97d67b5133bf0e5ebd500bec6d046fa851dc81340d838f0347e616107e8",
            "postgres:18-alpine",
            "distributed coverage postgres must match the pinned service",
        ),
        (
            '          --health-cmd "curl -fsS http://127.0.0.1:9000/health"\n',
            "",
            "distributed coverage rustfs must match the pinned service",
        ),
    ],
    ids=["unknown-service", "missing-variable", "unpinned-image", "no-health-check"],
)
def test_distributed_coverage_keeps_the_pinned_storage_services(
    original: str, replacement: str, message: str
) -> None:
    """The only CI owner of PostgreSQL and S3 tests keeps their pinned services."""
    workflow = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert workflow.count(original) == 1
    _assert_reports(
        validate_workflow_text(workflow.replace(original, replacement, 1)), message
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("command", "replacement", "message"),
    [
        (
            'uv run pytest -m "unit or light_coverage"',
            'echo uv run pytest -m "unit or light_coverage"',
            MISSING_LIGHT_SHARD_COMMAND,
        ),
        (
            'uv run pytest -m "unit or light_coverage"',
            'true # uv run pytest -m "unit or light_coverage"',
            MISSING_LIGHT_SHARD_COMMAND,
        ),
        (
            'uv run pytest -m "unit or light_coverage"',
            "COMMAND='uv run pytest -m \"unit or light_coverage\"'; $COMMAND",
            MISSING_LIGHT_SHARD_COMMAND,
        ),
        (
            "python -m scripts.ci.check_changed_coverage",
            "echo python -m scripts.ci.check_changed_coverage",
            MISSING_CHANGED_COVERAGE_COMMAND,
        ),
    ],
    ids=["echo", "comment", "variable", "echo-changed-coverage"],
)
def test_ci_contract_rejects_inert_or_indirect_commands(
    command: str, replacement: str, message: str
) -> None:
    """Echoes, comments, and variables cannot satisfy an executable CI contract."""
    workflow = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    weakened = workflow.replace(command, replacement, 1)
    _assert_reports(validate_workflow_text(weakened), message)


@pytest.mark.unit
def test_validator_rejects_removed_branch_only_coverage() -> None:
    """Combined coverage cannot replace the independent branch ratio gate."""
    workflow = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    weakened = workflow.replace(
        "python -m scripts.ci.check_branch_coverage",
        "python -m scripts.ci.validate_ci",
    )
    assert any(
        "check_branch_coverage" in error for error in validate_workflow_text(weakened)
    )


@pytest.mark.unit
def test_validator_rejects_duplicate_required_gate_name() -> None:
    """Branch protection must observe one unambiguous required check context."""
    workflow = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    weakened = workflow.replace("name: CI / affected domains", "name: CI / gate")
    errors = validate_workflow_text(weakened)
    assert "workflow must define exactly one CI / gate check" in errors


@pytest.mark.unit
def test_validator_rejects_direct_unittest_mock_import(tmp_path: Path) -> None:
    """Tests must use pytest-mock instead of importing unittest.mock."""
    source = tmp_path / "unsafe.py"
    source.write_text("from unittest.mock import patch\n", encoding="utf-8")
    assert validate_python_imports([source]) == [
        f"direct unittest.mock import in {source}"
    ]


@pytest.mark.unit
def test_registry_validator_rejects_invalid_json() -> None:
    """A malformed lifecycle registry fails cheap security validation."""
    assert validate_registry_text("{")[0].startswith("invalid domain registry JSON:")


@pytest.mark.unit
def test_registry_validator_rejects_partial_domain_set() -> None:
    """Cheap validation prevents a selector/registry mismatch."""
    assert validate_registry_text("{}") == [
        "domain registry does not match the selector's known domains"
    ]


@pytest.mark.unit
def test_committed_ci_validation_entrypoint_succeeds() -> None:
    """The cheap security command used by the workflow succeeds end to end."""
    assert main() == 0


@pytest.mark.unit
def test_all_committed_workflows_have_explicit_policies() -> None:
    """The entrypoint cannot silently leave a newly committed workflow unchecked."""
    workflows = discover_workflow_paths(Path(".github/workflows"))
    assert [path.name for path in workflows] == [
        "action-smoke.yml",
        "ci.yml",
        "container-qualify.yml",
        "container-release.yml",
        "mutation.yml",
        "release-qualification-dry-run.yml",
        "release.yml",
    ]
    assert validate_workflow_files(workflows) == []


@pytest.mark.unit
@pytest.mark.parametrize(
    ("before", "after", "diagnostic"),
    [
        ("uses: ./\n", "uses: ./another-action\n", "must be pinned"),
        ("pull_request:", "pull_request_target:", "triggers do not match"),
        ("contents: read", "contents: write", "permissions must be exactly"),
        ("      - action.yml\n", "", "canonical policy"),
        (
            "          artifact-ids: ${{ steps.convert.outputs.artifact-id }}\n",
            "          name: markweave-action-smoke\n",
            "canonical policy",
        ),
        ("        continue-on-error: true\n", "", "fields do not match"),
        (
            "        continue-on-error: true\n",
            "        continue-on-error: false\n",
            "only with the literal value true",
        ),
        (
            "        if: steps.download.outcome == 'failure'\n",
            "        if: always()\n",
            "condition does not match",
        ),
        (
            "      - name: Retry the artifact download by ID\n",
            "      - name: Retry the artifact download by ID\n"
            "        continue-on-error: true\n",
            "fields do not match",
        ),
    ],
)
def test_action_smoke_policy_guards_local_action_and_workflow_scope(
    before: str, after: str, diagnostic: str
) -> None:
    workflow = Path(".github/workflows/action-smoke.yml").read_text(encoding="utf-8")
    assert before in workflow
    errors = validate_workflow_text(
        workflow.replace(before, after, 1), workflow_name="action-smoke.yml"
    )
    assert any(diagnostic in error for error in errors)


@pytest.mark.unit
def test_action_smoke_downloads_the_uploaded_artifact_by_id_with_one_retry() -> None:
    """Downloads use the Action's artifact ID, never a name lookup, and retry once."""
    workflow = yaml.safe_load(
        Path(".github/workflows/action-smoke.yml").read_text(encoding="utf-8")
    )
    steps = workflow["jobs"]["action-smoke"]["steps"]
    by_name = {step["name"]: step for step in steps}
    assert by_name["Convert the quickstart fixture"]["id"] == "convert"
    downloads = [
        step
        for step in steps
        if str(step.get("uses", "")).startswith("actions/download-artifact@")
    ]
    assert [step["name"] for step in downloads] == [
        "Download the converted artifact by ID",
        "Retry the artifact download by ID",
    ]
    for step in downloads:
        assert step["with"] == {
            "artifact-ids": "${{ steps.convert.outputs.artifact-id }}",
            "path": "${{ runner.temp }}/markweave-action-smoke",
        }
    first, retry = downloads
    assert first["continue-on-error"] is True
    assert "continue-on-error" not in retry
    assert retry["if"] == "steps.download.outcome == 'failure'"
    wait = by_name["Wait before retrying the artifact download"]
    assert wait["if"] == retry["if"]
    assert "sleep 10" in wait["run"]
    names = [step["name"] for step in steps]
    assert names.index("Require the uploaded artifact ID") < names.index(first["name"])
    assert names.index(wait["name"]) + 1 == names.index(retry["name"])


def _release_qualification_dry_run_workflow() -> str:
    return Path(".github/workflows/release-qualification-dry-run.yml").read_text(
        encoding="utf-8"
    )


@pytest.mark.unit
def test_release_qualification_dry_run_rejects_invalid_yaml() -> None:
    assert validate_release_qualification_dry_run_workflow_text("jobs: [")


@pytest.mark.unit
@pytest.mark.parametrize(
    "permission", ["packages: write", "id-token: write", "contents: write"]
)
@pytest.mark.parametrize("indent", [2, 6])
def test_release_qualification_dry_run_rejects_publication_permissions(
    permission: str, indent: int
) -> None:
    workflow = _release_qualification_dry_run_workflow()
    prefix = " " * indent
    needle = f"\n{prefix}contents: read\n"
    assert needle in workflow
    replacement = (
        f"\n{prefix}{permission}\n"
        if permission == "contents: write"
        else f"{needle}{prefix}{permission}\n"
    )
    errors = validate_release_qualification_dry_run_workflow_text(
        workflow.replace(needle, replacement, 1)
    )
    assert (
        "release qualification dry-run must default to contents: read"
        if indent == 2
        else "release qualification dry-run must limit permissions to qualification and issue reporting"
    ) in errors


@pytest.mark.unit
def test_release_qualification_dry_run_rejects_an_inline_publish_step() -> None:
    workflow = _release_qualification_dry_run_workflow()
    publish_step = (
        "      - name: Publish release\n        run: gh release create v1.0.0\n"
    )
    assert validate_release_qualification_dry_run_workflow_text(
        workflow + publish_step
    ) == ["release qualification dry-run differs from the reviewed policy"]


@pytest.mark.unit
def test_release_qualification_dry_run_rejects_the_publication_workflow() -> None:
    workflow = _release_qualification_dry_run_workflow().replace(
        "./.github/workflows/container-qualify.yml",
        "./.github/workflows/container-release.yml",
    )
    errors = validate_release_qualification_dry_run_workflow_text(workflow)
    assert (
        "every action reference must be pinned to a lowercase hexadecimal revision"
        in errors
    )


@pytest.mark.unit
def test_dry_run_and_ci_serialize_updates_to_the_same_issue() -> None:
    ci = yaml.safe_load(Path(".github/workflows/ci.yml").read_text(encoding="utf-8"))
    dry_run = yaml.safe_load(_release_qualification_dry_run_workflow())
    assert (
        ci["jobs"]["main-ci-alert"]["concurrency"]
        == dry_run["jobs"]["main-ci-alert"]["concurrency"]
        == {"group": "main-ci-failure-tracking", "queue": "max"}
    )


@pytest.mark.unit
def test_dry_run_serializes_runs_before_reconciling_results() -> None:
    workflow = yaml.safe_load(_release_qualification_dry_run_workflow())
    assert workflow["concurrency"] == {
        "group": "release-qualification-dry-run-${{ github.ref }}",
        "queue": "max",
    }


@pytest.mark.unit
def test_container_release_workflow_satisfies_exact_policy() -> None:
    workflow = Path(".github/workflows/container-release.yml").read_text(
        encoding="utf-8"
    )
    assert validate_container_release_workflow_text(workflow) == []


def _container_qualify_workflow() -> str:
    return Path(".github/workflows/container-qualify.yml").read_text(encoding="utf-8")


@pytest.mark.unit
def test_container_qualify_workflow_satisfies_exact_policy() -> None:
    assert validate_container_qualify_workflow_text(_container_qualify_workflow()) == []


@pytest.mark.unit
def test_container_qualification_requires_recovery_final_image_smoke() -> None:
    weakened = _container_qualify_workflow().replace(
        '          bash scripts/container/recovery-cli-smoke.sh "$backend_image"\n',
        "",
        1,
    )
    errors = validate_container_qualify_workflow_text(weakened)
    assert any("recovery-cli-smoke.sh" in error for error in errors)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("needle", "replacement", "message"),
    [
        (
            """--roles '["backend", "frontend", "reverse-attempt"]'""",
            """--roles '["backend", "frontend"]'""",
            "container qualification stage is missing: "
            """--roles '["backend", "frontend", "reverse-attempt"]'""",
        ),
        (
            "          export SOURCE_DATE_EPOCH\n",
            "",
            "container qualification stage is missing: export SOURCE_DATE_EPOCH",
        ),
        (
            "          - e2e-distributed-2\n",
            "",
            "container qualification must run every E2E shard of both profiles",
        ),
        (
            "      fail-fast: false\n",
            "      fail-fast: true\n",
            "container qualification must run every E2E shard of both profiles",
        ),
        (
            "  supply-chain:\n    needs: stage\n",
            "  supply-chain:\n    needs: smoke\n",
            "container qualification job 'supply-chain' must consume the single stage",
        ),
        (
            "    permissions:\n      contents: read\n",
            "    permissions:\n      contents: read\n      packages: write\n",
            "container qualification must not hold publication credentials",
        ),
        (
            'uv run python -m scripts.ci.run_domain "$E2E_DOMAIN"',
            "bash scripts/e2e/run.sh standalone",
            "container qualification E2E must run the registered shard",
        ),
        (
            "          name: container-stage-${{ inputs.tag }}\n",
            "          name: container-stage-candidate\n",
            "container qualification must retain the exact staged set",
        ),
    ],
)
def test_container_qualification_policy_rejects_weakening(
    needle: str, replacement: str, message: str
) -> None:
    workflow = _container_qualify_workflow()
    assert needle in workflow
    weakened = workflow.replace(needle, replacement, 1)
    errors = validate_container_qualify_workflow_text(weakened)
    assert "container qualification workflow differs from the reviewed policy" in (
        errors
    )
    assert message in errors


@pytest.mark.unit
@pytest.mark.parametrize(
    ("needle", "replacement", "message"),
    [
        (
            "        type: string\n\npermissions:",
            "        type: string\n  workflow_dispatch:\n\npermissions:",
            "container qualification must be an exact reusable workflow",
        ),
        (
            "permissions:\n  contents: read\n\njobs:",
            "permissions:\n  contents: write\n\njobs:",
            "container qualification permissions must default to contents: read",
        ),
        (
            "permissions:\n  contents: read\n\njobs:",
            "permissions:\n  contents: read\n\nenv:\n  EXTRA: value\n\njobs:",
            "container qualification fields do not match the allowlist",
        ),
        (
            "  smoke:\n    needs: stage\n",
            "  smoke-tests:\n    needs: stage\n",
            "container qualification jobs do not match the exact contract",
        ),
        (
            "    timeout-minutes: 30\n    permissions:\n      contents: read\n    outputs:",
            "    timeout-minutes: 120\n    permissions:\n      contents: read\n    outputs:",
            "container qualification job 'stage' lacks the reviewed timeout",
        ),
        (
            "  e2e:\n    name: e2e (${{ matrix.domain }})\n    needs: stage\n    if: ${{ github.repository == 'Guillaume-Lombardo/markweave' && ",
            "  e2e:\n    name: e2e (${{ matrix.domain }})\n    needs: stage\n    if: ${{ ",
            "container qualification job 'e2e' lacks the trusted-main guard",
        ),
        (
            '          bash scripts/container/smoke.sh "$backend_image"\n',
            '          bash scripts/container/smoke.sh "$backend_image"\n'
            "          skopeo inspect containers-storage:localhost/md-converter:ci\n",
            "container qualification must not use skopeo",
        ),
    ],
)
def test_container_qualification_policy_rejects_shape_and_credential_changes(
    needle: str, replacement: str, message: str
) -> None:
    workflow = _container_qualify_workflow()
    assert needle in workflow
    errors = validate_container_qualify_workflow_text(
        workflow.replace(needle, replacement, 1)
    )
    assert message in errors


@pytest.mark.unit
def test_container_qualification_rejects_an_unparsable_workflow() -> None:
    assert validate_container_qualify_workflow_text("jobs: [") != []


@pytest.mark.unit
def test_container_qualification_loads_images_only_by_verified_id() -> None:
    workflow = _container_qualify_workflow()
    rebuilt = workflow.replace(
        "uv run python -m scripts.container.ci_images load \\\n",
        "uv run python -m scripts.container.ci_images build \\\n",
    )
    assert rebuilt != workflow
    errors = validate_container_qualify_workflow_text(rebuilt)
    assert "container qualification job 'smoke' must not rebuild" in errors
    assert "container qualification job 'supply-chain' must not rebuild" in errors


@pytest.mark.unit
def test_container_publication_downloads_the_qualified_set_without_rebuilding() -> None:
    workflow = Path(".github/workflows/container-release.yml").read_text(
        encoding="utf-8"
    )
    rebuilt = workflow.replace(
        "          bash scripts/container/publish-release-pair.sh \\\n"
        '            artifacts/container "$RELEASE_VERSION" "$SOURCE_SHA"\n',
        '          bash scripts/container/build.sh "localhost/md-converter:x"\n'
        "          bash scripts/container/publish-release-pair.sh \\\n"
        '            artifacts/container "$RELEASE_VERSION" "$SOURCE_SHA"\n',
        1,
    )
    assert rebuilt != workflow
    errors = validate_container_release_workflow_text(rebuilt)
    assert (
        "container publication must not build or requalify images: "
        "scripts/container/build"
    ) in errors
    undownloaded = workflow.replace(
        "          name: container-stage-${{ inputs.tag }}\n"
        "          path: artifacts/container\n",
        "          name: container-stage-${{ inputs.tag }}\n"
        "          path: elsewhere\n",
        1,
    )
    assert undownloaded != workflow
    errors = validate_container_release_workflow_text(undownloaded)
    assert (
        "container publication must download the qualified staged set before push"
        in errors
    )


@pytest.mark.unit
def test_container_recovery_requires_every_qualification_job_to_pass() -> None:
    workflow = Path(".github/workflows/container-release.yml").read_text(
        encoding="utf-8"
    )
    line = next(
        line
        for line in workflow.splitlines(keepends=True)
        if '.conclusion != "success")] | length' in line
    )
    errors = validate_container_release_workflow_text(workflow.replace(line, "", 1))
    assert any(
        error.startswith("container release is missing dynamic contract: ")
        and '.conclusion != "success"' in error
        for error in errors
    )


@pytest.mark.unit
def test_container_release_recovery_is_bound_to_existing_release_identity() -> None:
    workflow = Path(".github/workflows/container-release.yml").read_text(
        encoding="utf-8"
    )
    weakened = workflow.replace(
        'test "$(python -m scripts.ci.github_read "repos/$GITHUB_REPOSITORY/git/ref/tags/$RELEASE_TAG" | jq -r .object.sha)" = "$SOURCE_SHA"',
        'test "$SOURCE_SHA" = "$SOURCE_SHA"',
        1,
    )
    errors = validate_container_release_workflow_text(weakened)
    assert any("git/ref/tags" in error for error in errors)


@pytest.mark.unit
def test_container_release_recovery_cannot_enter_the_publish_job() -> None:
    workflow = Path(".github/workflows/container-release.yml").read_text(
        encoding="utf-8"
    )
    weakened = workflow.replace(
        "github.event_name == 'push' && github.sha == inputs.source-sha",
        "((github.event_name == 'push' && github.sha == inputs.source-sha) || github.event_name == 'workflow_dispatch')",
        1,
    )
    errors = validate_container_release_workflow_text(weakened)
    assert "manual container recovery must not enter the publish job" in errors


@pytest.mark.unit
def test_container_recovery_uses_exact_retained_artifact_and_public_digest() -> None:
    workflow = yaml.load(
        Path(".github/workflows/container-release.yml").read_text(encoding="utf-8"),
        Loader=WorkflowLoader,  # noqa: S506 - no Python object constructors
    )
    call = workflow["on"]["workflow_call"]["inputs"]
    assert call["artifact-run-id"] == {"required": False, "type": "string"}
    dispatch = workflow["on"]["workflow_dispatch"]["inputs"]
    assert dispatch["artifact-run-id"] == {
        "description": "Successful build run retaining the exact container artifact",
        "required": True,
        "type": "string",
    }
    recovery = workflow["jobs"]["recover-evidence"]
    assert recovery["permissions"] == {
        "actions": "read",
        "contents": "read",
        "packages": "write",
    }
    identity = next(
        step["run"]
        for step in recovery["steps"]
        if step["name"]
        == "Validate release, source run, artifact, and public image identity"
    )
    assert ".repository.id == $repository_id" in identity
    assert ".head_repository.id == $repository_id" in identity
    assert '.path == ".github/workflows/container-release.yml"' in identity
    assert 'git merge-base --is-ancestor "$SOURCE_SHA" "$run_sha"' in identity
    assert 'git merge-base --is-ancestor "$run_sha" "$GITHUB_SHA"' in identity
    assert "container-stage-$RELEASE_TAG" in identity
    download = next(
        step
        for step in recovery["steps"]
        if step["name"] == "Download the exact retained artifact by immutable ID"
    )
    assert download["with"] == {
        "artifact-ids": "${{ steps.identity.outputs.artifact-id }}",
        "github-token": "${{ github.token }}",
        "merge-multiple": True,
        "repository": "${{ github.repository }}",
        "run-id": "${{ inputs.artifact-run-id }}",
        "path": "artifacts/container",
    }
    assert "scripts.container.release_pair verify" in next(
        step["run"]
        for step in recovery["steps"]
        if step["name"] == "Verify retained bundle integrity and release identity"
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("needle", "replacement", "message"),
    [
        (
            ".head_repository.id == $repository_id",
            "true",
            "container retained-artifact recovery is missing: .head_repository.id == $repository_id",
        ),
        (
            '.path == ".github/workflows/container-release.yml"',
            "true",
            'container release is missing dynamic contract: .path == ".github/workflows/container-release.yml"',
        ),
        (
            'git merge-base --is-ancestor "$run_sha" "$GITHUB_SHA"',
            'git merge-base --is-ancestor "$GITHUB_SHA" "$run_sha"',
            'container release is missing dynamic contract: git merge-base --is-ancestor "$run_sha" "$GITHUB_SHA"',
        ),
        (
            "artifact-ids: ${{ steps.identity.outputs.artifact-id }}",
            "name: attacker-selected-artifact",
            "container release is missing dynamic contract: artifact-ids: ${{ steps.identity.outputs.artifact-id }}",
        ),
        (
            "scripts.container.release_pair verify",
            "scripts.container.verify_supply_chain",
            "container release is missing dynamic contract: scripts.container.release_pair verify",
        ),
    ],
)
def test_container_recovery_policy_rejects_weakened_artifact_identity(
    needle: str, replacement: str, message: str
) -> None:
    workflow = Path(".github/workflows/container-release.yml").read_text(
        encoding="utf-8"
    )
    weakened = workflow.replace(needle, replacement, 1)
    errors = validate_container_release_workflow_text(weakened)
    assert message in errors


@pytest.mark.unit
def test_container_recovery_routes_exact_digest_to_existing_jobs() -> None:
    workflow = Path(".github/workflows/container-release.yml").read_text(
        encoding="utf-8"
    )
    assert (
        "subject-digest: ${{ needs.publish.outputs.backend-digest || needs.recover-evidence.outputs.backend-digest }}"
        in workflow
    )
    assert (
        "subject-digest: ${{ needs.publish.outputs.frontend-digest || needs.recover-evidence.outputs.frontend-digest }}"
        in workflow
    )
    assert "needs.recover-evidence.result == 'success'" in workflow
    assert "pypa/gh-action-pypi-publish" not in workflow


@pytest.mark.unit
def test_container_release_evidence_upload_binds_repository_without_checkout() -> None:
    workflow_text = Path(".github/workflows/container-release.yml").read_text(
        encoding="utf-8"
    )
    workflow = yaml.load(
        workflow_text,
        Loader=WorkflowLoader,  # noqa: S506 - no Python object constructors
    )
    evidence_steps = workflow["jobs"]["release-evidence"]["steps"]
    assert all(
        not step.get("uses", "").startswith("actions/checkout@")
        for step in evidence_steps
    )
    upload = next(
        step["run"]
        for step in evidence_steps
        if step["name"]
        == "Verify the exact published Release and attach evidence idempotently"
    )
    assert 'gh release upload "$RELEASE_TAG"' in upload
    assert '--repo "$GITHUB_REPOSITORY"' in upload

    weakened = workflow_text.replace(
        '            --repo "$GITHUB_REPOSITORY" \\\n', "", 1
    )
    errors = validate_container_release_workflow_text(weakened)
    assert (
        "container Release evidence upload must bind the explicit repository" in errors
    )


@pytest.mark.unit
def test_container_release_evidence_requires_anonymous_read_path() -> None:
    workflow = Path(".github/workflows/container-release.yml").read_text(
        encoding="utf-8"
    )
    weakened = workflow.replace(
        'curl --disable --fail --silent --show-error --max-time 10 -- "https://api.github.com/$1"',
        'gh api "$1"',
        1,
    )
    errors = validate_container_release_workflow_text(weakened)
    assert (
        "container Release evidence must verify the exact public tag with optional authentication"
        in errors
    )


@pytest.mark.unit
def test_container_attestation_requires_job_local_registry_authentication() -> None:
    workflow = Path(".github/workflows/container-release.yml").read_text(
        encoding="utf-8"
    )
    login_pin = _action_pin(workflow, "docker/login-action")
    weakened = workflow.replace(
        "      - name: Log in to GHCR for attestation publication\n"
        f"        uses: {login_pin}\n"
        "        with:\n"
        "          registry: ghcr.io\n"
        "          username: ${{ github.actor }}\n"
        "          password: ${{ github.token }}\n",
        "",
        1,
    )
    errors = validate_container_release_workflow_text(weakened)
    assert "container attestation must authenticate to GHCR before push" in errors


@pytest.mark.unit
def test_container_release_policy_rejects_unreviewed_mutation() -> None:
    workflow = Path(".github/workflows/container-release.yml").read_text(
        encoding="utf-8"
    )
    weakened = workflow.replace("attestations: write", "attestations: read", 1)
    errors = validate_container_release_workflow_text(weakened)
    assert "container release workflow differs from the reviewed policy" in errors
    assert "container release job 'attest' permissions are not minimal" in errors


@pytest.mark.unit
def test_automatic_release_workflow_satisfies_exact_policy() -> None:
    workflow = Path(".github/workflows/release.yml").read_text(encoding="utf-8")
    assert validate_production_release_workflow_text(workflow) == []


@pytest.mark.unit
@pytest.mark.parametrize(
    ("needle", "replacement", "message"),
    [
        (
            "  adopt-receipts:\n    needs: [detect, publish, container]",
            "  adopt-receipts:\n    needs: [detect, container]",
            "receipt adoption must wait for successful PyPI and GHCR publication",
        ),
        (
            "&& needs.container.result == 'success' }}",
            "|| needs.container.result == 'success' }}",
            "automatic release workflow differs from the reviewed policy",
        ),
        (
            "      actions: write",
            "      actions: write\n      pull-requests: write",
            "automatic release job 'adopt-receipts' permissions are not minimal",
        ),
        (
            "      - name: Verify receipts, prepare the adoption branch, and dispatch CI\n",
            "      - name: Verify receipts, prepare the adoption branch, and dispatch CI\n"
            "        continue-on-error: true\n",
            "automatic release jobs and steps must fail closed",
        ),
        (
            "    permissions: {}\n    steps:\n      - name: Summarize why adoption was skipped",
            "    permissions: {contents: write}\n    steps:\n"
            "      - name: Summarize why adoption was skipped",
            "automatic release job 'report-incomplete-publication' permissions are not minimal",
        ),
    ],
)
def test_automatic_release_policy_guards_receipt_adoption(
    needle: str, replacement: str, message: str
) -> None:
    workflow = Path(".github/workflows/release.yml").read_text(encoding="utf-8")
    assert needle in workflow
    assert message in validate_production_release_workflow_text(
        workflow.replace(needle, replacement, 1)
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("needle", "replacement", "message"),
    [
        (
            "needs: [detect, build-and-verify, container-qualify]",
            "needs: [detect, build-and-verify]",
            "automatic release job 'create-release' must wait for container qualification",
        ),
        (
            "needs: [detect, build-and-verify, container-qualify]",
            "needs: [detect, container-qualify]",
            "automatic release must verify Python artifacts before tagging",
        ),
        (
            "needs: [detect, build-and-verify, container-qualify, create-release]",
            "needs: [detect, build-and-verify, create-release]",
            "automatic release job 'publish' must wait for container qualification",
        ),
        (
            "needs: [detect, build-and-verify, container-qualify, create-release]",
            "needs: [detect, build-and-verify, container-qualify]",
            "automatic release job 'publish' must follow the Release",
        ),
        (
            "needs: [detect, container-qualify, create-release]",
            "needs: [detect, create-release]",
            "automatic release job 'container' must wait for container qualification",
        ),
        (
            "uses: ./.github/workflows/container-qualify.yml",
            "uses: ./.github/workflows/container-release.yml",
            "container qualification must call the reviewed reusable workflow",
        ),
        (
            "  create-release:\n    needs: [detect, build-and-verify, container-qualify]\n    if: ${{ ",
            "  create-release:\n    needs: [detect, build-and-verify, container-qualify]\n    if: ${{ always() && ",
            "automatic release job 'create-release' must not run after a failed dependency",
        ),
        (
            "  publish:\n    needs: [detect, build-and-verify, container-qualify, create-release]\n    if: ${{ ",
            "  publish:\n    needs: [detect, build-and-verify, container-qualify, create-release]\n    if: ${{ !cancelled() && ",
            "automatic release job 'publish' must not run after a failed dependency",
        ),
    ],
)
def test_automatic_release_qualifies_images_before_any_irreversible_mutation(
    needle: str, replacement: str, message: str
) -> None:
    workflow = Path(".github/workflows/release.yml").read_text(encoding="utf-8")
    assert needle in workflow
    weakened = workflow.replace(needle, replacement, 1)
    errors = validate_production_release_workflow_text(weakened)
    assert message in errors


@pytest.mark.unit
@pytest.mark.parametrize(
    ("needle", "replacement", "message"),
    [
        (
            "branches: [main]",
            "branches: [main]\n    tags: ['v*']",
            "automatic publication must trigger only on trusted main pyproject pushes",
        ),
        (
            "paths: [pyproject.toml]",
            "paths: ['**']\n  workflow_dispatch:",
            "automatic publication must trigger only on trusted main pyproject pushes",
        ),
        (
            "permissions:\n      contents: write",
            "permissions:\n      contents: read",
            "automatic release job 'create-release' permissions are not minimal",
        ),
        (
            "permissions:\n      id-token: write",
            "permissions:\n      id-token: write\n      contents: write",
            "automatic release job 'publish' permissions are not minimal",
        ),
        (
            "      actions: read\n      attestations: write",
            "      attestations: write",
            "automatic release job 'container' permissions are not minimal",
        ),
        (
            "target_commitish=$SOURCE_SHA",
            "target_commitish=main",
            "automatic release is missing contract: target_commitish=$SOURCE_SHA",
        ),
    ],
)
def test_automatic_release_policy_rejects_trigger_permission_and_identity_weakening(
    needle: str, replacement: str, message: str
) -> None:
    workflow = Path(".github/workflows/release.yml").read_text(encoding="utf-8")
    weakened = workflow.replace(needle, replacement, 1)
    errors = validate_production_release_workflow_text(weakened)
    assert "automatic release workflow differs from the reviewed policy" in errors
    assert message in errors


@pytest.mark.unit
def test_automatic_release_policy_requires_dynamic_versions_and_no_secrets() -> None:
    workflow = Path(".github/workflows/release.yml").read_text(encoding="utf-8")
    hardcoded = workflow.replace('--version "$RELEASE_VERSION"', "--version 0.3.0")
    errors = validate_production_release_workflow_text(hardcoded)
    assert (
        'automatic release is missing contract: --version "$RELEASE_VERSION"' in errors
    )

    credentialed = workflow.replace(
        "          attestations: true",
        "          attestations: true\n          password: ${{ secrets.PYPI_TOKEN }}",
    )
    errors = validate_production_release_workflow_text(credentialed)
    assert "automatic release workflow must not access stored secrets" in errors


@pytest.mark.unit
@pytest.mark.parametrize(
    "contract",
    [
        "github.event.before",
        "scripts.release.check_changelog",
        "needs.detect.outputs.changed == 'true'",
        "/git/ref/tags/$RELEASE_TAG",
        "/releases/tags/$RELEASE_TAG",
        "/pypi/markweave/$RELEASE_VERSION/json",
        "python-release-${{ needs.detect.outputs.tag }}",
    ],
)
def test_automatic_release_policy_requires_transition_and_collision_gates(
    contract: str,
) -> None:
    workflow = Path(".github/workflows/release.yml").read_text(encoding="utf-8")
    weakened = workflow.replace(contract, "removed-contract")
    errors = validate_production_release_workflow_text(weakened)
    assert "automatic release workflow differs from the reviewed policy" in errors
    assert f"automatic release is missing contract: {contract}" in errors


@pytest.mark.unit
def test_automatic_release_policy_requires_changelog_before_remote_checks() -> None:
    workflow = Path(".github/workflows/release.yml").read_text(encoding="utf-8")
    weakened = workflow.replace(
        "      - name: Require a changelog entry for a material version transition\n",
        "      - name: Removed changelog gate\n",
        1,
    )

    errors = validate_production_release_workflow_text(weakened)

    assert "automatic release workflow differs from the reviewed policy" in errors
    assert "automatic release must gate remote checks on changelog validation" in errors


@pytest.mark.unit
@pytest.mark.parametrize("kind", ["tag", "release"])
def test_automatic_release_preflight_requires_optional_authentication(
    kind: str,
) -> None:
    workflow = Path(".github/workflows/release.yml").read_text(encoding="utf-8")
    weakened = workflow.replace(
        f'{kind}_status="$(python -m scripts.ci.github_read --status',
        f'{kind}_status="$(gh api --include',
        1,
    )
    errors = validate_production_release_workflow_text(weakened)
    assert (
        "automatic release must check both GitHub collisions with optional authentication"
        in errors
    )


@pytest.mark.unit
def test_automatic_release_atomically_creates_tag_before_release() -> None:
    workflow = yaml.safe_load(
        Path(".github/workflows/release.yml").read_text(encoding="utf-8")
    )
    steps = workflow["jobs"]["create-release"]["steps"]
    [run] = [
        step["run"]
        for step in steps
        if step["name"] == "Create the exact tag and published GitHub Release"
    ]

    tag_post = '--method POST "repos/$GITHUB_REPOSITORY/git/refs"'
    release_post = '--method POST "repos/$GITHUB_REPOSITORY/releases"'
    assert run.index(tag_post) < run.index(release_post)
    assert (
        run.count(
            'python -m scripts.ci.github_read "repos/$GITHUB_REPOSITORY/git/ref/tags/$RELEASE_TAG" | jq -r .object.sha'
        )
        == 2
    )
    assert "[.tag_name, .target_commitish, .draft, .prerelease] | @tsv" in run


@pytest.mark.unit
def test_automatic_release_policy_rejects_missing_partial_retry_identity_check() -> (
    None
):
    workflow = Path(".github/workflows/release.yml").read_text(encoding="utf-8")
    weakened = workflow.replace(
        'test "$(python -m scripts.ci.github_read "repos/$GITHUB_REPOSITORY/git/ref/tags/$RELEASE_TAG" | jq -r .object.sha)" = "$SOURCE_SHA"',
        'test "$SOURCE_SHA" = "$SOURCE_SHA"',
        1,
    )
    errors = validate_production_release_workflow_text(weakened)
    assert (
        "automatic release must atomically create and exactly verify tag before Release"
        in errors
    )


@pytest.mark.unit
def test_container_release_policy_requires_dynamic_exact_source_and_evidence() -> None:
    workflow = Path(".github/workflows/container-release.yml").read_text(
        encoding="utf-8"
    )
    weakened = workflow.replace(
        'test "$RELEASE_TAG" = "v$RELEASE_VERSION"',
        'test "$RELEASE_TAG" = "v0.3.0"',
    ).replace("            --clobber", "")
    errors = validate_container_release_workflow_text(weakened)
    assert "container release workflow differs from the reviewed policy" in errors
    assert any('test "$RELEASE_TAG" = "v$RELEASE_VERSION"' in error for error in errors)
    assert any("--clobber" in error for error in errors)


@pytest.mark.unit
def test_container_release_inspects_remote_version_before_push() -> None:
    publisher = Path("scripts/container/publish-release-pair.sh").read_text(
        encoding="utf-8"
    )
    assert validate_container_publish_pair_text(publisher) == []
    assert publisher.count("oci-archive:$artifacts/$role/image.oci.tar") == 1
    first_loop = publisher.index('for role in "${roles[@]}"; do')
    second_loop = publisher.index('for role in "${roles[@]}"; do', first_loop + 1)
    stage = publisher.index("oci-archive:$artifacts/$role/image.oci.tar", first_loop)
    inspect = publisher.index('inspect_remote_tag "$role" "$tag"', stage)
    copy = publisher.index('copy_staged_tag "$role" "$tag"', second_loop)
    assert first_loop < stage < inspect < second_loop < copy


@pytest.mark.unit
def test_container_release_rejects_unverified_skopeo_failure_tolerance() -> None:
    publisher = Path("scripts/container/publish-release-pair.sh").read_text(
        encoding="utf-8"
    )
    weakened = publisher.replace(
        '[[ "$copied_digest" = "${intended_digests[$role]}" ]]',
        '[[ "$copy_status" != 0 ]] # trust the tool failure without registry proof',
    )
    errors = validate_container_publish_pair_text(weakened)
    assert any("copied_digest" in error for error in errors)


@pytest.mark.unit
def test_container_release_authenticates_skopeo_with_an_isolated_authfile() -> None:
    publisher = Path("scripts/container/publish-release-pair.sh").read_text(
        encoding="utf-8"
    )

    assert validate_container_publish_pair_text(publisher) == []
    assert publisher.index('readonly registry_auth_file="$staging_root/auth.json"') < (
        publisher.index('skopeo login --authfile "$registry_auth_file"')
    )
    assert publisher.count('--authfile "$registry_auth_file"') == 2
    weakened = publisher.replace('--authfile "$registry_auth_file"', "", 1)
    assert any(
        "skopeo login" in error
        for error in validate_container_publish_pair_text(weakened)
    )


@pytest.mark.unit
def test_container_release_rejects_errexit_toggle_around_skopeo() -> None:
    publisher = Path("scripts/container/publish-release-pair.sh").read_text(
        encoding="utf-8"
    )
    errors = validate_container_publish_pair_text(publisher + "\nset +e\n")
    assert "container pair publisher weakens the execution boundary" in errors


@pytest.mark.unit
def test_container_release_policy_rejects_conflict_guard_removal() -> None:
    publisher = Path("scripts/container/publish-release-pair.sh").read_text(
        encoding="utf-8"
    )
    weakened = publisher.replace(
        'test "$remote_digest" = "${intended_digests[$role]}"',
        "true # permit overwrite",
    )
    errors = validate_container_publish_pair_text(weakened)
    assert any("remote_digest" in error for error in errors)


@pytest.mark.unit
def test_container_release_policy_rejects_remote_digest_derivation() -> None:
    publisher = Path("scripts/container/publish-release-pair.sh").read_text(
        encoding="utf-8"
    )
    weakened = publisher.replace(
        '"oci-archive:$artifacts/$role/image.oci.tar" "dir:$staging_root/$role"',
        '"oci-archive:$artifacts/$role/image.oci.tar" "docker://${repositories[$role]}:unsafe"',
    )
    errors = validate_container_publish_pair_text(weakened)
    assert any("dir:$staging_root/$role" in error for error in errors)


@pytest.mark.unit
def test_workflow_scan_rejects_unknown_policy(tmp_path: Path) -> None:
    """Adding a workflow requires a deliberate filename-specific policy."""
    workflow = tmp_path / "unexpected.yml"
    workflow.write_text("name: Unexpected\n", encoding="utf-8")
    assert validate_workflow_files([workflow]) == [
        f"{workflow}: workflow has no explicit security policy"
    ]


@pytest.mark.unit
def test_workflow_scan_includes_both_supported_yaml_extensions(tmp_path: Path) -> None:
    """A workflow cannot evade policy selection by using the long YAML suffix."""
    short = tmp_path / "short.yml"
    long = tmp_path / "long.yaml"
    short.touch()
    long.touch()
    assert discover_workflow_paths(tmp_path) == [long, short]


@pytest.mark.unit
def test_mutation_policy_rejects_trigger_permission_and_job_drift() -> None:
    """The maintenance workflow remains exactly bounded and read-only."""
    workflow = Path(".github/workflows/mutation.yml").read_text(encoding="utf-8")
    weakened = workflow.replace("  schedule:\n", "  pull_request:\n", 1).replace(
        "permissions:\n  contents: read",
        "permissions:\n  contents: write",
        1,
    )
    weakened = weakened.replace("    timeout-minutes: 30", "    timeout-minutes: 31")
    errors = validate_workflow_text(weakened, workflow_name="mutation.yml")
    assert "workflow triggers do not match the explicit allowlist" in errors
    assert "read-only workflow permissions must be exactly contents: read" in errors
    assert "job 'mutation' must define an allowlisted bounded timeout" in errors


@pytest.mark.unit
def test_mutation_policy_rejects_arbitrary_concurrency_expression() -> None:
    """Cancellation semantics are part of the filename-specific policy."""
    workflow = Path(".github/workflows/mutation.yml").read_text(encoding="utf-8")
    weakened = workflow.replace(
        "cancel-in-progress: true", "cancel-in-progress: attacker-controlled"
    )
    assert (
        "workflow cancel-in-progress does not match the explicit policy"
        in validate_workflow_text(weakened, workflow_name="mutation.yml")
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("needle", "replacement", "expected"),
    [
        (
            "permissions:\n  contents: read",
            "permissions:\n  contents: read\n\ndefaults:\n  run:\n    shell: bash",
            ("workflow fields do not match the explicit allowlist",),
        ),
        (
            "    timeout-minutes: 30",
            "    timeout-minutes: 30\n    continue-on-error: true",
            ("job 'mutation' fields do not match the explicit allowlist",),
        ),
        (
            "      - name: Synchronize locked dependencies\n"
            "        run: uv sync --locked --all-groups",
            "      - name: Synchronize locked dependencies\n"
            "        if: ${{ false }}\n"
            "        run: uv sync --locked --all-groups",
            (
                "step 'Synchronize locked dependencies' in job 'mutation' fields do not match the exact allowlist",
                "step 'Synchronize locked dependencies' in job 'mutation' must not define a condition",
            ),
        ),
        (
            "        run: uv sync --locked --all-groups",
            "        run: uv sync --locked --all-groups\n"
            "        continue-on-error: true",
            (
                "step 'Synchronize locked dependencies' in job 'mutation' fields do not match the exact allowlist",
            ),
        ),
        (
            "        run: uv sync --locked --all-groups",
            "        run: uv sync --locked --all-groups\n        shell: bash",
            (
                "step 'Synchronize locked dependencies' in job 'mutation' fields do not match the exact allowlist",
            ),
        ),
    ],
    ids=[
        "workflow-defaults",
        "job-continue-on-error",
        "step-condition",
        "step-continue-on-error",
        "step-shell",
    ],
)
def test_read_only_policy_rejects_neutralizing_fields(
    needle: str, replacement: str, expected: tuple[str, ...]
) -> None:
    """Defaults, conditions, shells, and error suppression cannot weaken jobs."""
    workflow = Path(".github/workflows/mutation.yml").read_text(encoding="utf-8")
    errors = validate_workflow_text(
        workflow.replace(needle, replacement, 1), workflow_name="mutation.yml"
    )
    _assert_reports(errors, *expected)


@pytest.mark.unit
@pytest.mark.parametrize(
    ("workflow_name", "needle", "replacement"),
    [
        ("ci.yml", 'cron: "17 3 * * 0"', 'cron: "18 3 * * 0"'),
        ("ci.yml", 'version: "0.12.1"', 'version: "0.12.2"'),
        (
            "ci.yml",
            "persist-credentials: false",
            "persist-credentials: false\n          ref: refs/heads/unreviewed",
        ),
        (
            "ci.yml",
            "HEAVY_RESULT: ${{ needs.heavy.result }}",
            'HEAVY_RESULT: "success"',
        ),
        ("ci.yml", "fail-fast: false", "fail-fast: true"),
        (
            "ci.yml",
            "postgres:18-alpine@sha256:63bdc97d67b5133bf0e5ebd500bec6d046fa851dc81340d838f0347e616107e8",
            "postgres:18-alpine@sha256:aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa",
        ),
        (
            "ci.yml",
            "--health-retries 30",
            "--health-retries 1",
        ),
        (
            "ci.yml",
            "    timeout-minutes: 45",
            "    timeout-minutes: 45\n    volumes:\n      - /:/host",
        ),
        (
            "ci.yml",
            "selected-domains: ${{ steps.select.outputs.selected-domains }}",
            'selected-domains: "[]"',
        ),
        (
            "mutation.yml",
            "        run: uv sync --locked --all-groups",
            "        run: git checkout refs/heads/unreviewed",
        ),
        (
            "mutation.yml",
            "        run: uv sync --locked --all-groups",
            "        env:\n          BASH_ENV: /tmp/attacker\n"
            "        run: uv sync --locked --all-groups",
        ),
        (
            "mutation.yml",
            "      - name: Synchronize locked dependencies",
            "      - name: Unreviewed extra step\n"
            "        run: echo extra\n"
            "      - name: Synchronize locked dependencies",
        ),
        ("mutation.yml", 'cron: "43 4 * * 2"', 'cron: "44 4 * * 2"'),
    ],
)
def test_known_workflows_reject_any_noncanonical_value_or_structure(
    workflow_name: str, needle: str, replacement: str
) -> None:
    """Reviewed workflows lock every nested value, order, and cardinality."""
    workflow = Path(f".github/workflows/{workflow_name}").read_text(encoding="utf-8")
    errors = validate_workflow_text(
        workflow.replace(needle, replacement, 1), workflow_name=workflow_name
    )
    assert any("reviewed canonical policy" in error for error in errors)


@pytest.mark.unit
def test_checkout_boolean_policy_rejects_integer_zero() -> None:
    """YAML integer zero is not accepted as the boolean false security setting."""
    workflow = Path(".github/workflows/mutation.yml").read_text(encoding="utf-8")
    weakened = workflow.replace("persist-credentials: false", "persist-credentials: 0")
    errors = validate_workflow_text(weakened, workflow_name="mutation.yml")
    assert "checkout in job 'mutation' must disable persisted credentials" in errors


@pytest.mark.unit
def test_scalar_security_scans_decoded_yaml_values() -> None:
    """YAML escapes cannot hide privileged execution from scalar validation."""
    workflow = Path(".github/workflows/mutation.yml").read_text(encoding="utf-8")
    weakened = workflow.replace(
        "run: uv sync --locked --all-groups",
        r'run: "docker run \x2d\x2dprivileged image"',
    )
    errors = validate_workflow_text(weakened, workflow_name="mutation.yml")
    assert "forbidden workflow scalar: '--privileged'" in errors


@pytest.mark.unit
@pytest.mark.parametrize(
    "expression",
    [
        "${{ toJSON(github) }}",
        "${{ github }}",
        "${{ github['repository'] }}",
        "${{ github.event.issue.title }}",
    ],
)
def test_scalar_security_rejects_github_object_and_dynamic_access(
    expression: str,
) -> None:
    """Only explicitly allowlisted GitHub context properties may be evaluated."""
    workflow = Path(".github/workflows/mutation.yml").read_text(encoding="utf-8")
    weakened = workflow.replace(
        "        run: uv sync --locked --all-groups",
        f"        env:\n          CONTEXT: {expression}\n"
        "        run: uv sync --locked --all-groups",
    )
    errors = validate_workflow_text(weakened, workflow_name="mutation.yml")
    assert any("GitHub" in error for error in errors)


@pytest.mark.unit
def test_scalar_security_is_not_truncated_by_expression_like_literal() -> None:
    """A literal closing delimiter cannot hide a later full-context access."""
    workflow = Path(".github/workflows/mutation.yml").read_text(encoding="utf-8")
    weakened = workflow.replace(
        "        run: uv sync --locked --all-groups",
        "        env:\n"
        "          CONTEXT: ${{ format('}}', toJSON(github)) }}\n"
        "        run: uv sync --locked --all-groups",
    )
    errors = validate_workflow_text(weakened, workflow_name="mutation.yml")
    assert (
        "workflow expression must not access the GitHub context dynamically" in errors
    )


@pytest.mark.unit
def test_read_only_policy_rejects_unallowlisted_action_and_privileged_command() -> None:
    """A pinned action or container command is not trusted merely because it is valid YAML."""
    workflow = Path(".github/workflows/mutation.yml").read_text(encoding="utf-8")
    weakened = workflow.replace(
        _action_pin(workflow, "actions/setup-python"),
        f"third-party/unknown@{FULL_SHA_A} # v1.0.0",
    ).replace("uv sync --locked --all-groups", "docker run --privileged image")
    errors = validate_workflow_text(weakened, workflow_name="mutation.yml")
    assert any("action is not allowlisted" in error for error in errors)
    assert "forbidden workflow scalar: '--privileged'" in errors


@pytest.mark.unit
@pytest.mark.parametrize("flow_style", [False, True])
def test_action_pin_validation_uses_parsed_yaml(flow_style: bool) -> None:
    """Whitespace and flow mappings cannot hide a mutable action reference."""
    workflow = Path(".github/workflows/mutation.yml").read_text(encoding="utf-8")
    pinned = _action_pin(workflow, "actions/checkout")
    if flow_style:
        weakened = workflow.replace(
            "      - name: Check out reviewed source\n"
            f"        uses: {pinned}\n"
            "        with:\n"
            "          persist-credentials: false",
            "      - {uses: actions/checkout@v7, with: {persist-credentials: false}}",
        )
    else:
        weakened = workflow.replace(f"uses: {pinned}", "uses : actions/checkout@v7")
    errors = validate_workflow_text(weakened, workflow_name="mutation.yml")
    assert any("every action reference must be pinned" in error for error in errors)


@pytest.mark.unit
def test_release_policy_accepts_caller_approved_trusted_context(
    valid_release_workflow: str,
) -> None:
    """A caller-supplied policy can validate the future isolated release shape."""
    assert (
        validate_release_workflow_text(valid_release_workflow, policy=RELEASE_POLICY)
        == []
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("distribution_name", "$(id)"),
        ("distribution_name", "PACKAGE*"),
        ("artifact_directory", "output>stolen"),
        ("artifact_directory", "output\nnext"),
        ("constraint", "constraints;touch-owned"),
    ],
)
def test_release_policy_rejects_shell_syntax_in_structured_literals(
    valid_release_workflow: str, field: str, value: str
) -> None:
    """Structured values cannot carry substitution, globs, separators, or newlines."""
    errors = validate_release_workflow_text(
        valid_release_workflow, policy=replace(RELEASE_POLICY, **{field: value})
    )
    assert any("literal" in error for error in errors)


@pytest.mark.unit
@pytest.mark.parametrize("version", ["1.2.3+linux", "1!2.3"])
def test_release_policy_accepts_pep440_versions_with_quoted_commands(
    valid_release_workflow: str, version: str
) -> None:
    """Valid PEP 440 syntax remains data in each derived shell command."""
    workflow = _workflow_with_version(valid_release_workflow, version)
    assert (
        validate_release_workflow_text(
            workflow, policy=replace(RELEASE_POLICY, version=version)
        )
        == []
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    "version",
    ["not a version", "1.2.3\nnext", "1.0$(id)", "v*"],
)
def test_release_policy_rejects_non_pep440_versions(
    valid_release_workflow: str, version: str
) -> None:
    errors = validate_release_workflow_text(
        valid_release_workflow,
        policy=replace(RELEASE_POLICY, version=version),
    )
    assert "caller-approved version must be a valid PEP 440 version" in errors


@pytest.mark.unit
def test_release_policy_requires_explicit_immutable_upload_action(
    valid_release_workflow: str,
) -> None:
    """The caller must approve the exact immutable artifact uploader reference."""
    mutable = "actions/upload-artifact@v4"
    weakened = valid_release_workflow.replace(
        f"actions/upload-artifact@{FULL_SHA_D}", mutable
    )
    errors = validate_release_workflow_text(
        weakened,
        policy=replace(RELEASE_POLICY, artifact_upload_action=mutable),
    )
    assert (
        "caller-approved upload-artifact action must be an immutable exact action"
        in errors
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    "replacement",
    [
        f"run: |\n          set -e\n          {BUILD_COMMAND}",
        f"run: |\n          {BUILD_COMMAND}\n          true",
    ],
)
def test_release_commands_preserve_exact_shell_separators_and_newlines(
    valid_release_workflow: str, replacement: str
) -> None:
    """Token-equivalent or prefixed multiline shell programs remain distinct."""
    weakened = valid_release_workflow.replace(f"run: {BUILD_COMMAND}", replacement)
    errors = validate_release_workflow_text(weakened, policy=RELEASE_POLICY)
    assert "release producer commands do not match the exact contract" in errors


@pytest.mark.unit
def test_release_policy_derives_build_without_optional_constraint(
    valid_release_workflow: str,
) -> None:
    """Only the build command receives the optional safe constraint literal."""
    suffix = f" --constraint {CONSTRAINT_PLACEHOLDER}"
    workflow = valid_release_workflow.replace(suffix, "", 1)
    assert (
        validate_release_workflow_text(
            workflow, policy=replace(RELEASE_POLICY, constraint=None)
        )
        == []
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("command", "needle", "replacement"),
    [
        (BUILD_COMMAND, f"--output {ARTIFACT_PATH_PLACEHOLDER}", "--output OTHER_DIR"),
        (
            ARTIFACT_VERIFY_COMMAND,
            f"--directory {ARTIFACT_PATH_PLACEHOLDER}",
            "--directory OTHER_DIR",
        ),
        (
            CLEAN_INSTALL_COMMAND,
            f"--directory {ARTIFACT_PATH_PLACEHOLDER}",
            "--directory OTHER_DIR",
        ),
        (BUILD_COMMAND, f"--name {PACKAGE_PLACEHOLDER}", "--name OTHER_NAME"),
        (
            ARTIFACT_VERIFY_COMMAND,
            f"--version {VERSION_PLACEHOLDER}",
            "--version OTHER_VERSION",
        ),
        (
            CLEAN_INSTALL_COMMAND,
            f"--manifest-name {MANIFEST_PLACEHOLDER}",
            "--manifest-name other-manifest.json",
        ),
    ],
)
def test_release_policy_rejects_divergent_derived_command_values(
    valid_release_workflow: str, command: str, needle: str, replacement: str
) -> None:
    """All three derived CLIs share one name, version, directory, and manifest."""
    changed_command = command.replace(needle, replacement)
    weakened = valid_release_workflow.replace(command, changed_command, 1)
    errors = validate_release_workflow_text(weakened, policy=RELEASE_POLICY)
    assert "release producer commands do not match the exact contract" in errors


@pytest.mark.unit
def test_release_policy_requires_build_default_manifest_name(
    valid_release_workflow: str,
) -> None:
    """Separate verification must consume the manifest created by the build CLI."""
    errors = validate_release_workflow_text(
        valid_release_workflow,
        policy=replace(RELEASE_POLICY, manifest_name="other-manifest.json"),
    )
    assert (
        "caller-approved manifest name must match the release build default" in errors
    )


@pytest.mark.unit
def test_release_policy_rejects_untrusted_dispatch(
    valid_release_workflow: str,
) -> None:
    """Manual dispatch cannot be declared trusted by a permissive caller."""
    dispatched = valid_release_workflow.replace(
        "  release:\n    types: [published]", "  workflow_dispatch:"
    )
    errors = validate_release_workflow_text(
        dispatched,
        policy=replace(
            RELEASE_POLICY,
            approved_triggers=frozenset({"workflow_dispatch"}),
        ),
    )
    assert "approved release triggers must contain only trusted contexts" in errors


@pytest.mark.unit
def test_release_policy_rejects_unsafe_event_or_push_shapes(
    valid_release_workflow: str,
) -> None:
    """Either future trigger family must remain restricted to a release boundary."""
    draft_event = valid_release_workflow.replace(
        "types: [published]", "types: [created]"
    )
    assert (
        "release event trigger must be restricted to published releases"
        in validate_release_workflow_text(draft_event, policy=RELEASE_POLICY)
    )
    branch_push = valid_release_workflow.replace(
        "  release:\n    types: [published]",
        "  push:\n    branches: [main]",
    )
    assert (
        "push release trigger must match explicitly approved tag patterns"
        in validate_release_workflow_text(
            branch_push,
            policy=replace(
                RELEASE_POLICY,
                approved_triggers=frozenset({"push"}),
                approved_tag_patterns=None,
            ),
        )
    )


@pytest.mark.unit
@pytest.mark.parametrize("tags", ["[true]", '["  "]'])
def test_release_policy_rejects_non_string_or_empty_tag_patterns(
    valid_release_workflow: str, tags: str
) -> None:
    """A caller-approved push still requires explicit non-empty string patterns."""
    pushed = valid_release_workflow.replace(
        "  release:\n    types: [published]", f"  push:\n    tags: {tags}"
    )
    errors = validate_release_workflow_text(
        pushed,
        policy=replace(
            RELEASE_POLICY,
            approved_triggers=frozenset({"push"}),
            approved_tag_patterns=("TAG_FROM_APPROVED_POLICY",),
        ),
    )
    assert "push release trigger must match explicitly approved tag patterns" in errors


@pytest.mark.unit
@pytest.mark.parametrize("patterns", [("v*",), ("release-*",), ("v[0-9]*",)])
def test_push_release_accepts_github_tag_pattern_syntax(
    valid_release_workflow: str, patterns: tuple[str, ...]
) -> None:
    pushed = valid_release_workflow.replace(
        "  release:\n    types: [published]",
        f"  push:\n    tags: {json.dumps(list(patterns))}",
    )
    assert (
        validate_release_workflow_text(
            pushed,
            policy=replace(
                RELEASE_POLICY,
                approved_triggers=frozenset({"push"}),
                approved_tag_patterns=patterns,
            ),
        )
        == []
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("yaml_pattern", "approved_pattern"),
    [
        ('"v\\n*"', "v\n*"),
        ('"v\\0*"', "v\0*"),
        ('"${{ github.ref }}"', "${{ github.ref }}"),
    ],
)
def test_push_release_rejects_control_or_expression_tag_patterns(
    valid_release_workflow: str, yaml_pattern: str, approved_pattern: str
) -> None:
    pushed = valid_release_workflow.replace(
        "  release:\n    types: [published]",
        f"  push:\n    tags: [{yaml_pattern}]",
    )
    errors = validate_release_workflow_text(
        pushed,
        policy=replace(
            RELEASE_POLICY,
            approved_triggers=frozenset({"push"}),
            approved_tag_patterns=(approved_pattern,),
        ),
    )
    assert "push release trigger must match explicitly approved tag patterns" in errors


@pytest.mark.unit
def test_push_release_requires_exact_caller_approved_tag_patterns(
    valid_release_workflow: str,
) -> None:
    """The validator never chooses or merely infers the production tag policy."""
    pushed = valid_release_workflow.replace(
        "  release:\n    types: [published]",
        '  push:\n    tags: ["TAG_FROM_APPROVED_POLICY"]',
    )
    assert "push release trigger must match explicitly approved tag patterns" in (
        validate_release_workflow_text(
            pushed,
            policy=replace(
                RELEASE_POLICY,
                approved_triggers=frozenset({"push"}),
                approved_tag_patterns=None,
            ),
        )
    )
    assert "push release tag patterns do not match the approved policy" in (
        validate_release_workflow_text(
            pushed,
            policy=replace(
                RELEASE_POLICY,
                approved_triggers=frozenset({"push"}),
                approved_tag_patterns=("OTHER_TAG_FROM_APPROVED_POLICY",),
            ),
        )
    )
    assert (
        validate_release_workflow_text(
            pushed,
            policy=replace(
                RELEASE_POLICY,
                approved_triggers=frozenset({"push"}),
                approved_tag_patterns=("TAG_FROM_APPROVED_POLICY",),
            ),
        )
        == []
    )
    dynamic = pushed.replace("TAG_FROM_APPROVED_POLICY", "${{ github.ref }}")
    assert "push release trigger must match explicitly approved tag patterns" in (
        validate_release_workflow_text(
            dynamic,
            policy=replace(
                RELEASE_POLICY,
                approved_triggers=frozenset({"push"}),
                approved_tag_patterns=("${{ github.ref }}",),
            ),
        )
    )


@pytest.mark.unit
def test_release_policy_rejects_cancellable_publication(
    valid_release_workflow: str,
) -> None:
    """A later run cannot interrupt a protected publication midway."""
    weakened = valid_release_workflow.replace(
        "cancel-in-progress: false", "cancel-in-progress: true"
    )
    errors = validate_release_workflow_text(weakened, policy=RELEASE_POLICY)
    assert "release publication concurrency must not cancel in progress" in errors


@pytest.mark.unit
def test_release_policy_rejects_integer_zero_cancellation(
    valid_release_workflow: str,
) -> None:
    """Integer zero cannot impersonate the required boolean false value."""
    weakened = valid_release_workflow.replace(
        "cancel-in-progress: false", "cancel-in-progress: 0"
    )
    errors = validate_release_workflow_text(weakened, policy=RELEASE_POLICY)
    assert "workflow cancel-in-progress does not match the explicit policy" in errors


@pytest.mark.unit
def test_release_policy_rejects_noncanonical_concurrency_group(
    valid_release_workflow: str,
) -> None:
    """Release serialization is keyed exactly by the reviewed ref."""
    weakened = valid_release_workflow.replace(
        "group: release-${{ github.ref }}", "group: release-global"
    )
    errors = validate_release_workflow_text(weakened, policy=RELEASE_POLICY)
    assert "workflow concurrency group does not match the explicit policy" in errors


@pytest.mark.unit
@pytest.mark.parametrize(
    ("needle", "replacement", "message"),
    [
        (
            "environment: pypi",
            "environment: staging",
            "publish job must use the dedicated pypi environment identity",
        ),
        (
            "permissions:\n      id-token: write",
            "permissions:\n      contents: read",
            "publish job permissions must be exactly id-token: write",
        ),
        (
            "timeout-minutes: 10",
            "timeout-minutes: 0",
            "release job 'publish' must have a bounded timeout",
        ),
        (
            "needs: build-and-verify",
            "needs: []",
            "publish job must depend only on prior artifact validation",
        ),
        (
            "needs: build-and-verify",
            "needs: unrelated",
            "publish job must depend only on the verified artifact uploader",
        ),
        (
            "runs-on: ubuntu-24.04\n    timeout-minutes: 10",
            "runs-on: self-hosted\n    timeout-minutes: 10",
            "release job 'publish' must use the allowlisted hosted runner",
        ),
        (
            "environment: pypi",
            "environment: pypi\n    container: attacker/image",
            "publish job fields do not match the exact minimal contract",
        ),
    ],
)
def test_release_policy_rejects_privilege_and_gate_weakening(
    valid_release_workflow: str,
    needle: str,
    replacement: str,
    message: str,
) -> None:
    """Publication keeps its environment, token scope, deadline, and dependency gate."""
    errors = validate_release_workflow_text(
        valid_release_workflow.replace(needle, replacement, 1),
        policy=RELEASE_POLICY,
    )
    assert message in errors


@pytest.mark.unit
def test_release_policy_rejects_secret_credentials(valid_release_workflow: str) -> None:
    """Trusted Publishing cannot be weakened with a repository secret."""
    weakened = valid_release_workflow.replace(
        "          attestations: true",
        "          attestations: true\n          password: ${{ secrets.PYPI_TOKEN }}",
    )
    errors = validate_release_workflow_text(weakened, policy=RELEASE_POLICY)
    assert "forbidden workflow secret access" in errors
    assert "PyPI publication must use Trusted Publishing without credentials" in errors


@pytest.mark.unit
@pytest.mark.parametrize(
    "expression",
    [
        "${{ secrets['PYPI_TOKEN'] }}",
        "${{ secrets ['PYPI_TOKEN'] }}",
        "${{ github['token'] }}",
    ],
)
def test_release_policy_rejects_bracket_secret_and_token_access(
    valid_release_workflow: str, expression: str
) -> None:
    """Expression indexing cannot evade the no-credential release policy."""
    weakened = valid_release_workflow.replace(
        "    timeout-minutes: 30",
        f"    timeout-minutes: 30\n    env:\n      TOKEN: {expression}",
        1,
    )
    errors = validate_release_workflow_text(weakened, policy=RELEASE_POLICY)
    assert any("access" in error for error in errors)


@pytest.mark.unit
def test_release_policy_rejects_publish_rebuild_or_extra_step(
    valid_release_workflow: str,
) -> None:
    """The OIDC job only downloads and uploads the already verified bytes."""
    weakened = valid_release_workflow.replace(
        "      - name: Publish exact artifacts",
        "      - name: Rebuild\n"
        "        run: uv build\n"
        "      - name: Publish exact artifacts",
    )
    errors = validate_release_workflow_text(weakened, policy=RELEASE_POLICY)
    assert "publish job must contain exactly three approved steps" in errors


@pytest.mark.unit
@pytest.mark.parametrize(
    "replacement",
    [
        "echo scripts.release.build\n",
        "true # scripts.release.build\n",
        "BUILD=scripts.release.build; echo $BUILD\n",
    ],
)
def test_release_policy_rejects_inert_or_indirect_build(
    valid_release_workflow: str, replacement: str
) -> None:
    """Echoes, comments, and variables cannot satisfy the build-once contract."""
    weakened = valid_release_workflow.replace(
        f"run: {BUILD_COMMAND}", f"run: {replacement.rstrip()}"
    )
    errors = validate_release_workflow_text(weakened, policy=RELEASE_POLICY)
    assert "release producer commands do not match the exact contract" in errors


@pytest.mark.unit
def test_release_policy_rejects_artifact_substitution(
    valid_release_workflow: str,
) -> None:
    """Publication cannot select bytes other than the uniquely transferred bundle."""
    weakened = valid_release_workflow.replace(
        f"packages-dir: {ARTIFACT_PATH_PLACEHOLDER}/", "packages-dir: other/"
    )
    errors = validate_release_workflow_text(weakened, policy=RELEASE_POLICY)
    assert "PyPI upload must publish only the downloaded artifact directory" in errors


@pytest.mark.unit
@pytest.mark.parametrize(
    ("needle", "replacement"),
    [
        (
            f"run: {ARTIFACT_VERIFY_COMMAND}",
            "run: echo metadata verified",
        ),
        (
            f"run: {CLEAN_INSTALL_COMMAND}",
            "run: echo import verified",
        ),
        (
            'python-version: "3.14"',
            'python-version: "3.13"',
        ),
        (
            "check-latest: false",
            "check-latest: 0",
        ),
        (
            "      - name: Transfer verified artifacts\n",
            "      - name: Transfer verified artifacts\n        if: ${{ false }}\n",
        ),
        (
            "    timeout-minutes: 30",
            "    timeout-minutes: 30\n    continue-on-error: true",
        ),
        (
            "      - name: Publish exact artifacts\n",
            "      - name: Publish exact artifacts\n        continue-on-error: true\n",
        ),
    ],
)
def test_release_policy_rejects_weakened_producer_or_publish_steps(
    valid_release_workflow: str, needle: str, replacement: str
) -> None:
    """Verification, clean install, upload, and publication cannot be neutralized."""
    errors = validate_release_workflow_text(
        valid_release_workflow.replace(needle, replacement, 1),
        policy=RELEASE_POLICY,
    )
    assert errors


@pytest.mark.unit
def test_release_python_setup_rejects_integer_zero_check_latest(
    valid_release_workflow: str,
) -> None:
    """The setup action requires the boolean false value, not an equal integer."""
    weakened = valid_release_workflow.replace("check-latest: false", "check-latest: 0")
    errors = validate_release_workflow_text(weakened, policy=RELEASE_POLICY)
    assert "release Python setup check-latest must be boolean false" in errors


@pytest.mark.unit
def test_release_policy_rejects_duplicate_artifact_upload_globally(
    valid_release_workflow: str,
) -> None:
    """Only one unconditional artifact upload may exist in the entire workflow."""
    duplicate = f"""\
      - name: Upload an unrelated bundle
        uses: actions/upload-artifact@{FULL_SHA_D}
        with:
          name: unrelated
          path: other
"""
    weakened = valid_release_workflow.replace(
        "      - name: Transfer verified artifacts\n",
        duplicate + "      - name: Transfer verified artifacts\n",
    )
    errors = validate_release_workflow_text(weakened, policy=RELEASE_POLICY)
    assert "exactly one job must upload the verified artifact bundle" in errors


@pytest.mark.unit
def test_release_policy_rejects_extra_job_and_dependency(
    valid_release_workflow: str,
) -> None:
    """The release DAG contains only the exact producer and minimal publisher."""
    extra_job = """\
  substitute:
    if: ${{ github.repository == 'Guillaume-Lombardo/markweave' }}
    runs-on: ubuntu-24.04
    timeout-minutes: 5
    steps:
      - name: Substitute artifacts
        run: echo substitute
"""
    weakened = valid_release_workflow.replace(
        "  publish:\n", extra_job + "  publish:\n"
    )
    weakened = weakened.replace(
        "needs: build-and-verify", "needs: [build-and-verify, substitute]"
    )
    errors = validate_release_workflow_text(weakened, policy=RELEASE_POLICY)
    assert "release jobs do not match the exact build and publish contract" in errors
    assert "publish job must depend only on prior artifact validation" in errors


@pytest.mark.unit
def test_release_policy_rejects_missing_repository_guard(
    valid_release_workflow: str,
) -> None:
    """Every release job is tied to the intended upstream repository."""
    weakened = valid_release_workflow.replace(
        "    if: ${{ github.repository == 'Guillaume-Lombardo/markweave' }}\n",
        "",
        1,
    )
    errors = validate_release_workflow_text(weakened, policy=RELEASE_POLICY)
    assert "release job 'build-and-verify' lacks the trusted repository guard" in errors


@pytest.mark.unit
def test_release_policy_rejects_bypassable_repository_guard(
    valid_release_workflow: str,
) -> None:
    """A trusted comparison cannot be neutralized by an always-true disjunction."""
    weakened = valid_release_workflow.replace(
        "markweave' }}",
        "markweave' || true }}",
        1,
    )
    errors = validate_release_workflow_text(weakened, policy=RELEASE_POLICY)
    assert "release job 'build-and-verify' lacks the trusted repository guard" in errors


@pytest.mark.unit
def test_release_policy_rejects_negated_repository_guard(
    valid_release_workflow: str,
) -> None:
    """The trusted comparison cannot be accepted inside a negated expression."""
    weakened = valid_release_workflow.replace(
        "github.repository == 'Guillaume-Lombardo/markweave'",
        "!(github.repository == 'Guillaume-Lombardo/markweave')",
        1,
    )
    errors = validate_release_workflow_text(weakened, policy=RELEASE_POLICY)
    assert "release job 'build-and-verify' lacks the trusted repository guard" in errors


@pytest.mark.unit
def test_release_policy_rejects_mutable_action(valid_release_workflow: str) -> None:
    """Release actions follow the same immutable full-SHA policy as CI."""
    weakened = valid_release_workflow.replace(
        f"pypa/gh-action-pypi-publish@{FULL_SHA_E}",
        "pypa/gh-action-pypi-publish@release/v1",
    )
    errors = validate_release_workflow_text(weakened, policy=RELEASE_POLICY)
    assert any("every action reference must be pinned" in error for error in errors)


@pytest.mark.unit
def test_release_policy_rejects_mutable_action_with_spaced_key(
    valid_release_workflow: str,
) -> None:
    """Release pinning is based on parsed action fields, not lexical layout."""
    weakened = valid_release_workflow.replace(
        f"uses: pypa/gh-action-pypi-publish@{FULL_SHA_E}",
        "uses : pypa/gh-action-pypi-publish@release/v1",
    )
    errors = validate_release_workflow_text(weakened, policy=RELEASE_POLICY)
    assert any("every action reference must be pinned" in error for error in errors)


@pytest.mark.unit
def test_validator_rejects_duplicate_yaml_keys() -> None:
    """A duplicate security key cannot exploit parser interpretation differences."""
    errors = validate_workflow_text(
        "permissions:\n  contents: read\npermissions:\n  contents: write\n"
    )
    assert any("found duplicate key 'permissions'" in error for error in errors)


@pytest.mark.unit
def test_python_source_discovery_excludes_installed_package_managers(
    tmp_path: Path,
) -> None:
    application = tmp_path / "src" / "application.py"
    application.parent.mkdir()
    application.write_text("from unittest import mock\n")
    for directory in (".pnpm-tools", "node_modules", ".venv", ".pnpm-store"):
        vendored = tmp_path / directory / "nested" / "vendor.py"
        vendored.parent.mkdir(parents=True)
        vendored.write_text("from unittest import mock\n")
    sources = discover_python_sources(tmp_path)
    assert sources == [application]
    assert validate_python_imports(sources) == [
        f"direct unittest.mock import in {application}"
    ]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("original", "replacement", "message"),
    [
        (
            "shard: [0, 1]",
            "shard: [0]",
            "light Python tests must run both complementary shards",
        ),
        (
            "timeout-minutes: 15",
            "timeout-minutes: 25",
            "light Python shards must use the reviewed 15-minute bound",
        ),
        (" -n auto --dist loadgroup\n", "\n", MISSING_LIGHT_SHARD_COMMAND),
        ("--dist loadgroup\n", "--dist load\n", MISSING_LIGHT_SHARD_COMMAND),
        ("-n auto --dist", "-n 1 --dist", MISSING_LIGHT_SHARD_COMMAND),
        (
            "needs: [python-tests, python-distributed-coverage]",
            "needs: python-tests",
            "Python coverage must require both shards and distributed storage",
        ),
        (
            "include-hidden-files: true",
            "include-hidden-files: false",
            "light sharding contract mismatch: Retain shard coverage",
        ),
        (
            "name: light-coverage-${{ matrix.shard }}",
            "name: light-coverage-${{ github.run_attempt }}-${{ matrix.shard }}",
            "light sharding contract mismatch: Retain shard coverage",
        ),
        (
            "name: light-coverage-${{ matrix.shard }}\n          overwrite: true",
            "name: light-coverage-${{ matrix.shard }}",
            "light sharding contract mismatch: Retain shard coverage",
        ),
        (
            "name: light-coverage-1",
            "name: light-coverage-${{ github.run_attempt }}-1",
            "light sharding contract mismatch: Download second shard coverage",
        ),
        (
            "            artifacts/light-coverage/1/.coverage\n",
            "",
            MISSING_COVERAGE_COMBINE_COMMAND,
        ),
        (
            "            artifacts/distributed-coverage/.coverage\n",
            "",
            MISSING_COVERAGE_COMBINE_COMMAND,
        ),
        (
            "name: light-coverage-0\n          path: artifacts/light-coverage/0",
            "name: light-coverage-0\n          github-token: ${{ github.token }}\n"
            "          run-id: 12345\n          path: artifacts/light-coverage/0",
            "light sharding contract mismatch: Download first shard coverage",
        ),
        (
            'uv run python -W error -m scripts.ci.combine_coverage "${reports[@]}"\n',
            "true\n",
            MISSING_COVERAGE_COMBINE_COMMAND,
        ),
        (
            "python -W error -m scripts.ci.combine_coverage",
            "python -m scripts.ci.combine_coverage",
            MISSING_COVERAGE_COMBINE_COMMAND,
        ),
        (
            "python -W error -m scripts.ci.combine_coverage",
            "python -W error -m coverage combine",
            MISSING_COVERAGE_COMBINE_COMMAND,
        ),
        (
            "coverage json -o coverage.json --fail-under=90",
            "coverage json -o coverage.json --fail-under=0",
            MISSING_COVERAGE_COMBINE_COMMAND,
        ),
        (
            "PYTHON_TESTS_RESULT: ${{ needs.python-tests.result }}",
            "PYTHON_TESTS_RESULT: success",
            "final gate must bind actual Python job results",
        ),
        (
            "PYTHON_COVERAGE_RESULT: ${{ needs.python-coverage.result }}",
            "PYTHON_COVERAGE_RESULT: success",
            "final gate must bind actual Python job results",
        ),
        (
            "needs: [detect, light, python-tests, python-coverage, domain-plan, heavy, "
            "build-images, final-image, mutation]",
            "needs: [detect, light, domain-plan, heavy]",
            "Python coverage must require both shards and distributed storage",
        ),
        (
            "needs: [detect, light, python-tests, python-coverage, domain-plan, heavy, "
            "build-images, final-image, mutation]",
            "needs: [detect, light, python-tests, python-coverage, domain-plan, heavy, "
            "mutation]",
            "Python coverage must require both shards and distributed storage",
        ),
        (
            "tests/integration/postgres tests/integration/s3",
            "tests/integration/postgres",
            "missing required workflow command: "
            "'uv run pytest tests/integration/postgres tests/integration/s3",
        ),
        (
            "      - name: Prepare the RustFS test bucket\n"
            "        run: uv run python -m scripts.ci.prepare_s3_test_bucket\n",
            "",
            "distributed coverage must run the complete storage cohort",
        ),
        (
            "name: distributed-coverage\n          overwrite: true",
            "name: distributed-coverage-${{ github.run_attempt }}\n"
            "          overwrite: true",
            "light sharding contract mismatch: Retain distributed coverage",
        ),
        (
            "name: distributed-coverage\n          overwrite: true",
            "name: distributed-coverage",
            "light sharding contract mismatch: Retain distributed coverage",
        ),
        (
            "name: distributed-coverage\n          path: artifacts/distributed-coverage",
            "name: distributed-coverage-${{ github.run_attempt }}\n"
            "          path: artifacts/distributed-coverage",
            "light sharding contract mismatch: Download distributed coverage",
        ),
        (
            "path: artifacts/distributed-coverage",
            "path: artifacts/light-coverage/0",
            "light sharding contract mismatch: Download distributed coverage",
        ),
    ],
    ids=[
        "single-shard",
        "shard-timeout",
        "serial-shard",
        "load-distribution",
        "one-worker",
        "coverage-without-distributed",
        "hidden-coverage-file",
        "attempt-specific-shard-upload",
        "shard-overwrite-required",
        "second-shard-artifact",
        "second-shard-check",
        "distributed-check",
        "cross-run-coverage-download",
        "combine-skipped",
        "unreadable-coverage-warning-ignored",
        "unverified-coverage-combine",
        "coverage-threshold",
        "gate-python-tests-result",
        "gate-python-coverage-result",
        "gate-drops-python-jobs",
        "gate-drops-image-jobs",
        "distributed-cohort-path",
        "distributed-bucket-preparation",
        "distributed-artifact-name",
        "distributed-overwrite-required",
        "attempt-specific-distributed-download",
        "distributed-artifact-path",
    ],
)
def test_python_coverage_cannot_omit_tests_or_weaken_aggregate_gate(
    original: str, replacement: str, message: str
) -> None:
    """Light shards, distributed coverage and the aggregate gate stay complete."""
    workflow = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert original in workflow
    _assert_reports(
        validate_workflow_text(workflow.replace(original, replacement, 1)), message
    )


@pytest.mark.unit
def test_split_jobs_reuse_dependencies_and_only_trusted_main_writes_compiler_cache() -> (
    None
):
    text = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    workflow = yaml.load(text, Loader=WorkflowLoader)  # noqa: S506
    for job in ("python-tests", "python-distributed-coverage", "python-coverage"):
        setup = next(
            step
            for step in workflow["jobs"][job]["steps"]
            if step["name"] == "Set up uv"
        )
        assert setup["with"] == {
            "version": "0.12.1",
            "enable-cache": True,
            "cache-dependency-glob": "uv.lock",
            "cache-suffix": "py314",
            "save-cache": False,
        }
    steps = workflow["jobs"]["light"]["steps"]
    restore = next(
        step for step in steps if step["name"] == "Restore the Next.js compiler cache"
    )
    save = next(
        step
        for step in steps
        if step["name"] == "Save the Next.js compiler cache from trusted main"
    )
    assert restore["with"]["path"] == save["with"]["path"] == "web/.next/cache"
    assert restore["with"]["key"] == save["with"]["key"]
    assert "hashFiles('pnpm-lock.yaml')" in restore["with"]["restore-keys"]
    assert "github.event_name == 'push'" in save["if"]
    assert "github.ref == 'refs/heads/main'" in save["if"]
    _assert_reports(
        validate_workflow_text(text.replace(save["if"], "${{ always() }}")),
        "step 'Save the Next.js compiler cache from trusted main' in job 'light' "
        "condition does not match the explicit policy",
        "cache writes must be limited to trusted pushes on main",
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("needle", "replacement", "message"),
    [
        (
            "path: ${{ runner.temp }}/final-images/backend.oci.tar\n"
            "          compression-level: 0",
            "path: ${{ runner.temp }}/final-images/backend.oci.tar\n"
            "          compression-level: 6",
            "final-image transfer contract mismatch: Publish the backend archive",
        ),
        (
            "final-images/frontend.oci.tar\n          compression-level: 0\n"
            "          if-no-files-found: error\n          retention-days: 1",
            "final-images/frontend.oci.tar\n          compression-level: 0\n"
            "          if-no-files-found: error\n          retention-days: 30",
            "final-image transfer contract mismatch: Publish the frontend archive",
        ),
        (
            "artifact-ids: ${{ steps.image-artifacts.outputs.artifact-ids }}",
            "artifact-ids: ${{ needs.build-images.outputs.reverse-attempt-artifact-id }}",
            "final-image transfer contract mismatch: Download the required",
        ),
        (
            "REVERSE_ATTEMPT_ARTIFACT_ID: ${{ needs.build-images.outputs.reverse-attempt-artifact-id }}",
            "REVERSE_ATTEMPT_ARTIFACT_ID: ${{ needs.build-images.outputs.backend-artifact-id }}",
            "final-image transfer contract mismatch: Select required",
        ),
        (
            "reverse-attempt-artifact-id: ${{ steps.upload-reverse-attempt.outputs.artifact-id }}",
            "reverse-attempt-artifact-id: ${{ steps.upload-backend.outputs.artifact-id }}",
            "the image build must publish the built image and uploaded artifact IDs",
        ),
        (
            "BACKEND_IMAGE_ID: ${{ needs.build-images.outputs.backend-image-id }}",
            "BACKEND_IMAGE_ID: ${{ needs.build-images.outputs.frontend-image-id }}",
            "final-image transfer contract mismatch: Load verified final images",
        ),
        (
            "backend-image-id: ${{ steps.build.outputs.backend-image-id }}",
            "backend-image-id: ${{ steps.build.outputs.frontend-image-id }}",
            "the image build must publish the built image and uploaded artifact IDs",
        ),
        (
            "--layer-compression zstd --parallel",
            "--layer-compression zstd",
            "missing required workflow command",
        ),
        (
            "    needs: [detect, build-images]\n",
            "    needs: detect\n",
            "final-image domains must consume the run's single image build",
        ),
        (
            "      - name: Load verified final images\n",
            "      - name: Load unverified final images\n",
            "final images must be verified and loaded before any suite runs",
        ),
        (
            "IMAGE_ROLES: ${{ needs.detect.outputs.image-roles }}",
            "IMAGE_ROLES: '[\"backend\"]'",
            "final-image transfer contract mismatch: Build, export and verify",
        ),
        (
            "      image-roles: ${{ steps.select.outputs.image-roles }}\n",
            "",
            "domain detection must publish the reviewed partitions",
        ),
    ],
)
def test_final_images_are_built_once_and_loaded_only_by_verified_id(
    needle: str, replacement: str, message: str
) -> None:
    """Consumers cannot rebind, substitute, or skip the single verified build."""
    workflow = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    assert workflow.count(needle) == 1
    errors = validate_workflow_text(workflow.replace(needle, replacement))
    assert any(message in error for error in errors), errors


@pytest.mark.unit
def test_final_image_domains_run_their_reviewed_commands() -> None:
    """Every image consumer runs exactly its reviewed command on loaded images."""
    text = Path(".github/ci/domains.json").read_text(encoding="utf-8")
    assert validate_final_image_registry(text) == []
    registry = json.loads(text)
    registry["e2e-standalone-2"]["command"] = [
        "bash",
        "scripts/e2e/run.sh",
        "standalone",
    ]
    registry["frontend"]["command"] = ["bash", "web/scripts/run-rootless-smoke.sh"]
    registry["supply-chain"]["status"] = "planned"
    assert validate_final_image_registry(json.dumps(registry)) == [
        "final-image domain frontend must run its reviewed command",
        "final-image domain supply-chain must run its reviewed command",
        "final-image domain e2e-standalone-2 must run its reviewed command",
    ]
    assert validate_final_image_registry("{") == []
    assert validate_final_image_registry("[]") == []
