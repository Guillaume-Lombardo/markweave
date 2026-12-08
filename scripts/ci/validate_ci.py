"""Perform cheap, repository-local GitHub Actions security checks."""

from __future__ import annotations

import ast
import hashlib
import json
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml
from packaging.version import InvalidVersion, Version
from yaml.constructor import ConstructorError
from yaml.resolver import BaseResolver

from scripts.ci import e2e_shards
from scripts.ci.select_domains import (
    DOMAIN_PATTERNS,
    E2E_DOMAINS,
    E2E_SHARD_COUNT,
    load_registry,
)
from scripts.container.ci_images import ROLE_IMAGES
from scripts.release.artifacts import MANIFEST_NAME as RELEASE_MANIFEST_NAME

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping

ACTION_REFERENCE = re.compile(
    r"^([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)?)@([0-9a-f]+)$"
)
FULL_SHA = re.compile(r"[0-9a-f]{40}")
ACTION_VERSION_COMMENT = re.compile(
    r"[ \t]+#[ \t]+(?P<version>v[0-9]+\.[0-9]+\.[0-9]+"
    r"(?:-[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?)[ \t]*(?=\r?\n|\Z)"
)
SIMPLE_RELEASE_LITERAL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
SAFE_RELEASE_PATH = re.compile(r"[A-Za-z0-9][A-Za-z0-9._/-]*")
ASCII_CONTROL_LIMIT = 32
ASCII_DELETE = 127
TRUSTED_REPOSITORY = "Guillaume-Lombardo/markweave"
TRUSTED_REPOSITORY_CONDITION = f"github.repository == '{TRUSTED_REPOSITORY}'"
TRUSTED_REPOSITORY_GUARD = f"${{{{ {TRUSTED_REPOSITORY_CONDITION} }}}}"
MAIN_FAILURE_TRACKING_PERMISSIONS = {"contents": "read", "issues": "write"}
MAIN_CI_ALERT_CONDITION = (
    f"${{{{ !cancelled() && {TRUSTED_REPOSITORY_CONDITION} && "
    "github.ref == 'refs/heads/main' && "
    "(github.event_name == 'schedule' || github.event_name == 'push') && "
    "(needs.gate.result == 'failure' || needs.gate.result == 'success') }}"
)
TRUSTED_CACHE_WRITE = (
    "save-cache: ${{ github.event_name == 'push' && github.ref == 'refs/heads/main' "
    "&& github.repository == 'Guillaume-Lombardo/markweave' }}"
)
TRUSTED_LIBREOFFICE_DEB_CACHE_WRITE = (
    "${{ matrix.domain == 'document-engines' && github.event_name == 'push' "
    "&& github.ref == 'refs/heads/main' && github.repository == "
    "'Guillaume-Lombardo/markweave' }}"
)
BACKEND_IMAGE_ROLE = "contains(fromJSON(needs.detect.outputs.image-roles), 'backend')"
TRUSTED_LIBREOFFICE_RPM_CACHE_WRITE = (
    f"${{{{ {BACKEND_IMAGE_ROLE} && github.event_name == 'push' && "
    "github.ref == 'refs/heads/main' && github.repository == "
    "'Guillaume-Lombardo/markweave' }}"
)
READ_ONLY_PERMISSIONS = {"contents": "read"}
FORBIDDEN_WORKFLOW_KEYS = frozenset({"secrets"})
FORBIDDEN_WORKFLOW_SCALARS = ("--privileged",)
GITHUB_PROPERTY = re.compile(r"\bgithub(?:\.[A-Za-z_][A-Za-z0-9_-]*)+", re.IGNORECASE)
SAFE_GITHUB_PROPERTIES = frozenset(
    {
        "github.event.before",
        "github.event.merge_group.base_sha",
        "github.event.merge_group.head_sha",
        "github.event.pull_request.base.sha",
        "github.event.pull_request.draft",
        "github.event.pull_request.head.sha",
        "github.event.pull_request.head.repo.full_name",
        "github.event.pull_request.number",
        "github.event_name",
        "github.actor",
        "github.head_ref",
        "github.ref",
        "github.repository",
        "github.run_attempt",
        "github.run_id",
        "github.sha",
        "github.token",
    }
)
RELEASE_FORBIDDEN_TRIGGERS = frozenset(
    {"pull_request", "pull_request_target", "merge_group", "workflow_dispatch"}
)
RELEASE_TRIGGER_CANDIDATES = frozenset({"push", "release"})
MAX_RELEASE_TIMEOUT_MINUTES = 60
LIGHT_SHARD_TIMEOUT_MINUTES = 15
HEAVY_MAX_PARALLEL = 8
HEAVY_UV_CACHE_SUFFIX = "py314-heavy"
DISTRIBUTED_SERVICE_IMAGES = {
    "postgres": (
        "docker.io/library/postgres:18-alpine@sha256:"
        "63bdc97d67b5133bf0e5ebd500bec6d046fa851dc81340d838f0347e616107e8"
    ),
    "rustfs": (
        "ghcr.io/rustfs/rustfs:1.0.0-beta.12-glibc@sha256:"
        "6d693c8d0c09a1c5770f1780303a5d58b9e864c313fd2644ecd561e92b79ae04"
    ),
}
DISTRIBUTED_TEST_VARIABLES = frozenset(
    {
        "MARKWEAVE_TEST_POSTGRES_URL",
        "MARKWEAVE_TEST_S3_ACCESS_KEY_ID",
        "MARKWEAVE_TEST_S3_BUCKET",
        "MARKWEAVE_TEST_S3_ENDPOINT_URL",
        "MARKWEAVE_TEST_S3_REGION",
        "MARKWEAVE_TEST_S3_SECRET_ACCESS_KEY",
    }
)
FINAL_IMAGE_TIMEOUT_MINUTES = 30
PODMAN_ASSERTION = (
    "set -euo pipefail\n"
    "podman_version=\"$(podman version --format '{{.Client.Version}}')\"\n"
    '[[ "$podman_version" =~ ^([0-9]+)\\.[0-9]+\\.[0-9]+ ]]\n'
    "(( BASH_REMATCH[1] >= 4 ))\n"
    'echo "Using preinstalled Podman $podman_version"\n'
    "podman info --format '{{.Host.Security.Rootless}}' | grep -Fx true\n"
)
IMAGE_ARCHIVE_ROLES = ("backend", "frontend", "reverse-attempt")
COMPLETE_SUITE_CONDITION = (
    "github.event_name == 'schedule' || github.event_name == 'release' || "
    "github.event_name == 'merge_group' || github.event_name == 'workflow_dispatch'"
)
PUBLISH_STEP_COUNT = 3
PARTIAL_TAG_CHECK_COUNT = 2
RELEASE_CONCURRENCY_GROUP = "release-${{ github.ref }}"
RELEASE_PRODUCER_JOB = "build-and-verify"
PYPI_AVAILABILITY_COMMAND = """\
set -euo pipefail
for url in https://pypi.org/pypi/markweave/json https://pypi.org/simple/markweave/; do
  status="$(curl --silent --show-error --output /dev/null --write-out '%{http_code}' "$url")"
  test "$status" = 404
done"""
WORKFLOW_FIELDS = frozenset({"name", "on", "permissions", "concurrency", "jobs"})
ACTION_STEP_FIELDS = frozenset({"name", "uses", "with", "if", "id"})
RUN_STEP_FIELDS = frozenset({"name", "run", "env", "id", "if"})
READ_ONLY_ENV_STEPS = frozenset(
    {
        ("action-smoke", "Require the uploaded artifact ID"),
        ("action-smoke", "Wait before retrying the artifact download"),
        ("detect", "Select affected domains"),
        ("python-tests", "Run a complementary light test shard"),
        ("python-coverage", "Enforce changed application line coverage"),
        ("light", "Validate the canonical OpenAPI contract"),
        ("light", "Verify public release alignment"),
        ("main-ci-alert", "Reconcile the main CI tracking issue"),
        ("domain-plan", "Report runnable and explicitly planned suites"),
        ("heavy", "Prepare verified LibreOffice DEB archive"),
        ("build-images", "Prepare verified LibreOffice RPM archive"),
        ("build-images", "Build, export and verify each selected final image once"),
        ("final-image", "Select required final-image artifacts"),
        ("final-image", "Load verified final images"),
        ("final-image", "Run selected final-image suite without a shell"),
        ("heavy", "Install verified Pandoc for document-engine tests"),
        (
            "heavy",
            "Install verified fonts and LibreOffice for document-engine tests",
        ),
        ("heavy", "Install verified Mermaid and Chrome for document-engine tests"),
        ("heavy", "Run authenticated conversion workflow in pinned Chrome"),
        ("heavy", "Run selected domain suite without a shell"),
        ("gate", "Require every implemented CI stage"),
        ("mutation", "Run reviewed mutation campaign"),
        ("mutation", "Run the reviewed full mutation campaign"),
    }
)
READ_ONLY_ID_STEPS = frozenset(
    {
        ("action-smoke", "Convert the quickstart fixture"),
        ("action-smoke", "Download the converted artifact by ID"),
        ("detect", "Select affected domains"),
        ("build-images", "Build, export and verify each selected final image once"),
        ("final-image", "Select required final-image artifacts"),
        *(
            ("build-images", f"Publish the {role} archive to this run")
            for role in IMAGE_ARCHIVE_ROLES
        ),
    }
)
# Only the first Action smoke download may fail softly: the next two steps retry it
# once after a bounded wait, and the retry itself fails the job.
READ_ONLY_CONTINUE_ON_ERROR_STEPS = frozenset(
    {("action-smoke", "Download the converted artifact by ID")}
)
ACTION_SMOKE_RETRY_CONDITION = "steps.download.outcome == 'failure'"


@dataclass(frozen=True)
class WorkflowPolicy:
    """Allowlisted shape for one committed read-only workflow."""

    triggers: frozenset[str]
    jobs: Mapping[str, int]
    actions: frozenset[str]
    concurrency_group: str
    cancel_in_progress: bool | str
    job_fields: Mapping[str, frozenset[str]]
    job_conditions: Mapping[str, str]
    step_conditions: Mapping[tuple[str, str], str]
    canonical_digest: str
    local_references: frozenset[str] = frozenset()


@dataclass(frozen=True)
class ReleaseWorkflowPolicy:
    """Caller-approved release contract without repository production defaults."""

    approved_triggers: frozenset[str]
    approved_tag_patterns: tuple[str, ...] | None
    distribution_name: str
    version: str
    artifact_upload_action: str
    artifact_download_action: str
    checkout_action: str
    setup_python_action: str
    setup_uv_action: str
    pypi_publish_action: str
    artifact_name: str
    artifact_directory: str
    manifest_name: str
    constraint: str | None
    publishable_paths: tuple[str, ...]


CONTAINER_RELEASE_CANONICAL_DIGEST = (
    "6fdb5968d3e2a1d914f594306b5604ed110efd954b407c30f86d157aa714cae1"
)
CONTAINER_QUALIFY_CANONICAL_DIGEST = (
    "f844453085066fd29dbf8dedd18b79a39c8ddf747247cbadeab91ff779993836"
)
RELEASE_QUALIFICATION_DRY_RUN_CANONICAL_DIGEST = (
    "f800931ac9ffb7616382da8c24a4fe46682efb47a7cea8bf4901a07d706df60e"
)
CONTAINER_PAIR_PUBLISHER_CANONICAL_DIGEST = (
    "3a61c6bd75e47afe761ead42b77f73ae46cc0da2e8430f09e5dce0f74a7d6fdc"
)
RELEASE_IMAGE_ROLES = ("backend", "frontend", "reverse_attempt")
RELEASE_TAG_IDENTITY_CHECK = (
    'test "$(python -m scripts.ci.github_read "repos/$GITHUB_REPOSITORY/git/ref/tags/$RELEASE_TAG"'
    ' | jq -r .object.sha)" = "$SOURCE_SHA"'
)
PRODUCTION_RELEASE_CANONICAL_DIGEST = (
    "88647a303d49cebcd781d94222c0bcf6ea4373d4953b91df8af2d84e8301667c"
)


READ_ONLY_WORKFLOW_POLICIES = {
    "action-smoke.yml": WorkflowPolicy(
        triggers=frozenset({"pull_request", "push"}),
        jobs={"action-smoke": 10},
        actions=frozenset({"actions/checkout", "actions/download-artifact"}),
        concurrency_group="action-smoke-${{ github.ref }}",
        cancel_in_progress=True,
        job_fields={
            "action-smoke": frozenset({"name", "runs-on", "steps", "timeout-minutes"})
        },
        job_conditions={},
        step_conditions={
            (
                "action-smoke",
                "Wait before retrying the artifact download",
            ): ACTION_SMOKE_RETRY_CONDITION,
            (
                "action-smoke",
                "Retry the artifact download by ID",
            ): ACTION_SMOKE_RETRY_CONDITION,
        },
        canonical_digest="1297a16be5d4e47422d48906549078b33e51dbd5c5de7bf416efa159cba84740",
        local_references=frozenset({"./"}),
    ),
    "ci.yml": WorkflowPolicy(
        triggers=frozenset(
            {
                "pull_request",
                "merge_group",
                "push",
                "release",
                "workflow_dispatch",
                "schedule",
            }
        ),
        jobs={
            "detect": 5,
            "light": 20,
            "python-tests": LIGHT_SHARD_TIMEOUT_MINUTES,
            "python-distributed-coverage": 20,
            "python-coverage": 5,
            "domain-plan": 5,
            "heavy": 45,
            "build-images": FINAL_IMAGE_TIMEOUT_MINUTES,
            "final-image": FINAL_IMAGE_TIMEOUT_MINUTES,
            "mutation": 30,
            "gate": 5,
            "main-ci-alert": 5,
        },
        actions=frozenset(
            {
                "actions/checkout",
                "actions/cache/restore",
                "actions/cache/save",
                "actions/download-artifact",
                "actions/setup-node",
                "actions/setup-python",
                "actions/upload-artifact",
                "astral-sh/setup-uv",
            }
        ),
        concurrency_group=(
            "ci-${{ github.event.pull_request.number || "
            "github.event.merge_group.head_sha || github.ref }}"
        ),
        cancel_in_progress=(
            "${{ github.event_name == 'pull_request' || "
            "github.event_name == 'merge_group' }}"
        ),
        job_fields={
            "detect": frozenset(
                {"name", "outputs", "runs-on", "steps", "timeout-minutes"}
            ),
            "light": frozenset(
                {"name", "permissions", "runs-on", "steps", "timeout-minutes"}
            ),
            "python-tests": frozenset(
                {"name", "runs-on", "timeout-minutes", "strategy", "steps"}
            ),
            "python-distributed-coverage": frozenset(
                {"name", "runs-on", "timeout-minutes", "services", "env", "steps"}
            ),
            "python-coverage": frozenset(
                {"name", "needs", "runs-on", "timeout-minutes", "steps"}
            ),
            "domain-plan": frozenset(
                {"name", "needs", "runs-on", "steps", "timeout-minutes"}
            ),
            "heavy": frozenset(
                {
                    "if",
                    "name",
                    "needs",
                    "permissions",
                    "runs-on",
                    "steps",
                    "strategy",
                    "timeout-minutes",
                }
            ),
            "build-images": frozenset(
                {
                    "if",
                    "name",
                    "needs",
                    "outputs",
                    "permissions",
                    "runs-on",
                    "steps",
                    "timeout-minutes",
                }
            ),
            "final-image": frozenset(
                {
                    "if",
                    "name",
                    "needs",
                    "permissions",
                    "runs-on",
                    "steps",
                    "strategy",
                    "timeout-minutes",
                }
            ),
            "mutation": frozenset(
                {"name", "needs", "runs-on", "steps", "timeout-minutes"}
            ),
            "gate": frozenset(
                {"if", "name", "needs", "runs-on", "steps", "timeout-minutes"}
            ),
            "main-ci-alert": frozenset(
                {
                    "concurrency",
                    "if",
                    "name",
                    "needs",
                    "permissions",
                    "runs-on",
                    "steps",
                    "timeout-minutes",
                }
            ),
        },
        job_conditions={
            "heavy": "${{ needs.detect.outputs.heavy-domains != '[]' }}",
            "build-images": "${{ needs.detect.outputs.image-domains != '[]' }}",
            "final-image": "${{ needs.detect.outputs.image-domains != '[]' }}",
            "gate": "${{ always() }}",
            "main-ci-alert": MAIN_CI_ALERT_CONDITION,
        },
        step_conditions={
            (
                "python-coverage",
                "Enforce changed application line coverage",
            ): (
                "${{ github.event_name == 'pull_request' || "
                "github.event_name == 'merge_group' }}"
            ),
            (
                "light",
                "Save the exact pnpm store cache from trusted main",
            ): (
                "${{ github.event_name == 'push' && github.ref == 'refs/heads/main' "
                "&& github.repository == "
                "'Guillaume-Lombardo/markweave' }}"
            ),
            (
                "light",
                "Save the Next.js compiler cache from trusted main",
            ): (
                "${{ github.event_name == 'push' && github.ref == 'refs/heads/main' "
                "&& github.repository == "
                "'Guillaume-Lombardo/markweave' }}"
            ),
            (
                "heavy",
                "Restore verified LibreOffice DEB archive",
            ): "${{ matrix.domain == 'document-engines' }}",
            (
                "heavy",
                "Prepare verified LibreOffice DEB archive",
            ): "${{ matrix.domain == 'document-engines' }}",
            (
                "heavy",
                "Save verified LibreOffice DEB archive",
            ): TRUSTED_LIBREOFFICE_DEB_CACHE_WRITE,
            (
                "build-images",
                "Restore verified LibreOffice RPM archive",
            ): f"${{{{ {BACKEND_IMAGE_ROLE} }}}}",
            (
                "build-images",
                "Prepare verified LibreOffice RPM archive",
            ): f"${{{{ {BACKEND_IMAGE_ROLE} }}}}",
            (
                "build-images",
                "Save verified LibreOffice RPM archive",
            ): TRUSTED_LIBREOFFICE_RPM_CACHE_WRITE,
            **{
                ("build-images", f"Publish the {role} archive to this run"): (
                    "${{ contains(fromJSON(needs.detect.outputs.image-roles), "
                    f"'{role}') }}}}"
                )
                for role in IMAGE_ARCHIVE_ROLES
            },
            (
                "heavy",
                "Verify preinstalled rootless Podman for Compose validation",
            ): "${{ startsWith(matrix.domain, 'compose-') }}",
            (
                "final-image",
                "Set up pinned Node for frontend smoke",
            ): "${{ matrix.domain == 'frontend' }}",
            (
                "heavy",
                "Install verified Pandoc for document-engine tests",
            ): "${{ matrix.domain == 'document-engines' }}",
            (
                "heavy",
                "Install verified fonts and LibreOffice for document-engine tests",
            ): "${{ matrix.domain == 'document-engines' }}",
            (
                "heavy",
                "Set up the pinned Node runtime for Mermaid tests",
            ): "${{ matrix.domain == 'document-engines' }}",
            (
                "final-image",
                "Set up pinned Node for rootless E2E",
            ): "${{ startsWith(matrix.domain, 'e2e-') }}",
            (
                "final-image",
                "Bootstrap verified Corepack and pnpm for workspace domains",
            ): (
                "${{ matrix.domain == 'frontend' || "
                "startsWith(matrix.domain, 'e2e-') }}"
            ),
            (
                "final-image",
                "Restore the exact pnpm store cache for workspace domains",
            ): (
                "${{ matrix.domain == 'frontend' || "
                "startsWith(matrix.domain, 'e2e-') }}"
            ),
            (
                "heavy",
                "Install verified Mermaid and Chrome for document-engine tests",
            ): "${{ matrix.domain == 'document-engines' }}",
            (
                "final-image",
                "Install the locked E2E browser driver",
            ): "${{ startsWith(matrix.domain, 'e2e-') }}",
            (
                "final-image",
                "Retain failed E2E evidence",
            ): "${{ failure() && startsWith(matrix.domain, 'e2e-') }}",
            (
                "final-image",
                "Retain final-image verification evidence",
            ): (
                "${{ always() && (matrix.domain == 'container' || "
                "matrix.domain == 'supply-chain') }}"
            ),
            ("mutation", "Retain mutation evidence"): "${{ always() }}",
        },
        canonical_digest="bf2fceaf2c4a0f30d52ed0ed31d87c75a42fc9f4c539ac94d8945c674fc1148e",
    ),
    "mutation.yml": WorkflowPolicy(
        triggers=frozenset({"schedule", "workflow_dispatch"}),
        jobs={"mutation": 30},
        actions=frozenset(
            {
                "actions/checkout",
                "actions/setup-python",
                "actions/upload-artifact",
                "astral-sh/setup-uv",
            }
        ),
        concurrency_group="mutation-${{ github.ref }}",
        cancel_in_progress=True,
        job_fields={
            "mutation": frozenset({"if", "name", "runs-on", "steps", "timeout-minutes"})
        },
        job_conditions={"mutation": TRUSTED_REPOSITORY_GUARD},
        step_conditions={("mutation", "Retain mutation evidence"): "${{ always() }}"},
        canonical_digest="42ee171bb9456b8d87b740569c8402790ee84a7986e4907a3867b93afe166adc",
    ),
}


class WorkflowLoader(yaml.SafeLoader):
    """Load GitHub workflow YAML using YAML 1.2 booleans and unique keys."""

    def __init__(self, stream: str) -> None:
        super().__init__(stream)
        self.action_nodes: list[tuple[str, yaml.Node, yaml.Node]] = []


WorkflowLoader.yaml_implicit_resolvers = {
    key: [
        (tag, pattern) for tag, pattern in resolvers if tag != "tag:yaml.org,2002:bool"
    ]
    for key, resolvers in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
WorkflowLoader.add_implicit_resolver(
    "tag:yaml.org,2002:bool",
    re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"),
    list("tTfF"),
)


def _construct_unique_mapping(
    loader: WorkflowLoader, node: yaml.MappingNode, deep: bool = False
) -> dict[object, object]:
    mapping: dict[object, object] = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in mapping:
            raise ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                f"found duplicate key {key!r}",
                key_node.start_mark,
            )
        value = loader.construct_object(value_node, deep=deep)
        mapping[key] = value
        if key == "uses" and isinstance(value, str):
            loader.action_nodes.append((value, key_node, value_node))
    return mapping


WorkflowLoader.add_constructor(
    BaseResolver.DEFAULT_MAPPING_TAG, _construct_unique_mapping
)


def _normalize_action_pins(text: str, loader: WorkflowLoader, errors: list[str]) -> str:
    pins: dict[str, tuple[str, str]] = {}
    replacements: dict[int, tuple[int, str]] = {}
    for reference, key_node, value_node in loader.action_nodes:
        match = ACTION_REFERENCE.fullmatch(reference)
        if match is None or FULL_SHA.fullmatch(match[2]) is None:
            continue
        action, revision = match.groups()
        key_end = key_node.end_mark.index
        start, end = value_node.start_mark.index, value_node.end_mark.index
        source = text[start:end]
        comment = ACTION_VERSION_COMMENT.match(text, end)
        if (
            re.fullmatch(r":[ \t]+", text[key_end:start]) is None
            or source not in {reference, f"'{reference}'", f'"{reference}"'}
            or comment is None
        ):
            errors.append(f"action {action!r} must have an inline version comment")
            continue

        version = comment["version"]
        repository = "/".join(action.split("/")[:2])
        pin = (revision, version)
        if pins.setdefault(repository, pin) != pin:
            errors.append(f"action {action!r} has inconsistent SHA and version pins")
        sha_start = start + source.index("@") + 1
        version_start, version_end = comment.span("version")
        replacements[sha_start] = (sha_start + len(revision), "<sha>")
        replacements[version_start] = (version_end, "<version>")

    # Source marks only cover parsed uses keys. Similar text in scripts stays hashed.
    chunks: list[str] = []
    previous_end = 0
    for start, (end, placeholder) in sorted(replacements.items()):
        chunks.extend((text[previous_end:start], placeholder))
        previous_end = end
    chunks.append(text[previous_end:])
    return "".join(chunks)


def _load_workflow(
    text: str, *, normalize_pins: bool = False
) -> tuple[dict[str, Any] | None, str, list[str]]:
    try:
        loader = WorkflowLoader(text)
        try:
            loaded: Any = loader.get_single_data()
        finally:
            loader.dispose()
    except yaml.YAMLError as error:
        return None, text, [f"invalid workflow YAML: {error}"]
    if not isinstance(loaded, dict):
        return None, text, ["workflow root must be a mapping"]
    if not all(isinstance(key, str) for key in loaded):
        return None, text, ["workflow root keys must be strings"]
    errors: list[str] = []
    canonical_text = (
        _normalize_action_pins(text, loader, errors) if normalize_pins else text
    )
    return loaded, canonical_text, errors


def _mapping(value: object) -> dict[str, Any] | None:
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        return None
    return value


def _trigger_names(workflow: Mapping[str, Any]) -> set[str] | None:
    triggers = _mapping(workflow.get("on"))
    return set(triggers) if triggers is not None else None


def _action_references(workflow: object) -> list[object]:
    references: list[object] = []

    def visit(value: object) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                if key == "uses":
                    references.append(child)
                else:
                    visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)

    visit(workflow)
    return references


def _validate_scalar_security(workflow: object) -> list[str]:
    errors: list[str] = []

    def visit(value: object) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                if isinstance(key, str) and key.lower() in FORBIDDEN_WORKFLOW_KEYS:
                    errors.append(f"forbidden workflow key: {key!r}")
                visit(key)
                visit(child)
        elif isinstance(value, list):
            for child in value:
                visit(child)
        elif isinstance(value, str):
            lowered = value.lower()
            errors.extend(
                f"forbidden workflow scalar: {fragment!r}"
                for fragment in FORBIDDEN_WORKFLOW_SCALARS
                if fragment in lowered
            )
            if re.search(r"\bsecrets\b", value, re.IGNORECASE):
                errors.append("forbidden workflow secret access")
            expression_start = value.find("${{")
            if expression_start >= 0:
                expression_region = value[expression_start + 3 :]
                properties = [
                    property_name.lower()
                    for property_name in GITHUB_PROPERTY.findall(expression_region)
                ]
                unsafe = sorted(set(properties).difference(SAFE_GITHUB_PROPERTIES))
                if unsafe:
                    errors.append(
                        "workflow expression uses non-allowlisted GitHub properties: "
                        f"{unsafe!r}"
                    )
                without_properties = GITHUB_PROPERTY.sub("", expression_region)
                if re.search(r"\bgithub\b", without_properties, re.IGNORECASE):
                    errors.append(
                        "workflow expression must not access the GitHub context dynamically"
                    )

    visit(workflow)
    return errors


def _validate_concurrency(
    workflow: Mapping[str, Any],
    *,
    expected_group: str | None = None,
    expected_prefix: str | None = None,
    expected_cancellation: bool | str | None = None,
) -> list[str]:
    concurrency = _mapping(workflow.get("concurrency"))
    if concurrency is None or set(concurrency) != {"group", "cancel-in-progress"}:
        return [
            "workflow must define explicit group and cancel-in-progress concurrency"
        ]
    group = concurrency["group"]
    cancellation = concurrency["cancel-in-progress"]
    errors: list[str] = []
    if not isinstance(group, str) or not group.strip():
        errors.append("workflow concurrency group must be a non-empty string")
    elif expected_group is not None and group != expected_group:
        errors.append("workflow concurrency group does not match the explicit policy")
    elif expected_prefix is not None and not group.startswith(expected_prefix):
        errors.append(f"workflow concurrency group must start with {expected_prefix!r}")
    cancellation_mismatch = (
        cancellation is not expected_cancellation
        if isinstance(expected_cancellation, bool)
        else cancellation != expected_cancellation
    )
    if expected_cancellation is not None and cancellation_mismatch:
        errors.append("workflow cancel-in-progress does not match the explicit policy")
    elif not isinstance(cancellation, (bool, str)):
        errors.append("workflow cancel-in-progress must be explicit")
    return errors


def _validate_read_only_step(
    step_value: object, *, job_name: str, policy: WorkflowPolicy
) -> list[str]:
    step = _mapping(step_value)
    if step is None:
        return [f"job {job_name!r} steps must be mappings"]
    errors: list[str] = []
    step_name = step.get("name")
    if not isinstance(step_name, str) or not step_name:
        errors.append(f"job {job_name!r} steps must have explicit names")
    has_uses = "uses" in step
    has_run = "run" in step
    allowed_fields = ACTION_STEP_FIELDS if has_uses else RUN_STEP_FIELDS
    expected_fields = {"name", "uses", "with"} if has_uses else {"name", "run"}
    step_identity = (job_name, str(step_name))
    if step_identity in READ_ONLY_ENV_STEPS:
        expected_fields.add("env")
    if step_identity in READ_ONLY_ID_STEPS:
        expected_fields.add("id")
    if step_identity in READ_ONLY_CONTINUE_ON_ERROR_STEPS:
        allowed_fields = allowed_fields | {"continue-on-error"}
        expected_fields.add("continue-on-error")
        if step.get("continue-on-error") is not True:
            errors.append(
                f"step {step_name!r} in job {job_name!r} must continue on error "
                "only with the literal value true"
            )
    expected_condition = policy.step_conditions.get(step_identity)
    if expected_condition is not None:
        expected_fields.add("if")
    if (
        has_uses == has_run
        or set(step).difference(allowed_fields)
        or set(step) != expected_fields
    ):
        errors.append(
            f"step {step_name!r} in job {job_name!r} fields do not match "
            "the exact allowlist"
        )
    if expected_condition is None:
        if "if" in step:
            errors.append(
                f"step {step_name!r} in job {job_name!r} must not define a condition"
            )
    elif step.get("if") != expected_condition:
        errors.append(
            f"step {step_name!r} in job {job_name!r} condition does not match "
            "the explicit policy"
        )
    return errors


def _validate_read_only_job_permissions(
    job_name: str, job: Mapping[str, Any]
) -> list[str]:
    expected = {
        "light": {"contents": "read"},
        "heavy": {"contents": "read"},
        "build-images": {"contents": "read"},
        "final-image": {"contents": "read"},
        "main-ci-alert": MAIN_FAILURE_TRACKING_PERMISSIONS,
    }.get(job_name)
    if expected is not None and job.get("permissions") != expected:
        return [
            f"{job_name} job permissions must be exactly "
            + " and ".join(f"{key}: {value}" for key, value in expected.items())
        ]
    if expected is None and "permissions" in job:
        return [f"read-only job {job_name!r} must not override workflow permissions"]
    return []


def _validate_read_only_job(
    job_name: str, job: Mapping[str, Any], *, policy: WorkflowPolicy
) -> list[str]:
    errors: list[str] = []
    expected_fields = policy.job_fields.get(job_name)
    if expected_fields is None or set(job) != set(expected_fields):
        errors.append(f"job {job_name!r} fields do not match the explicit allowlist")
    expected_condition = policy.job_conditions.get(job_name)
    if expected_condition is None:
        if "if" in job:
            errors.append(f"job {job_name!r} must not define a condition")
    elif job.get("if") != expected_condition:
        errors.append(f"job {job_name!r} condition does not match the explicit policy")
    timeout = job.get("timeout-minutes")
    maximum = policy.jobs.get(job_name)
    if (
        not isinstance(timeout, int)
        or isinstance(timeout, bool)
        or timeout <= 0
        or maximum is None
        or timeout > maximum
    ):
        errors.append(f"job {job_name!r} must define an allowlisted bounded timeout")
    errors.extend(_validate_read_only_job_permissions(job_name, job))
    if job.get("runs-on") != "ubuntu-24.04":
        errors.append(f"job {job_name!r} must use the allowlisted hosted runner")
    steps = job.get("steps")
    if not isinstance(steps, list):
        return [*errors, f"job {job_name!r} steps must be a list"]
    for step in steps:
        errors.extend(_validate_read_only_step(step, job_name=job_name, policy=policy))
    return errors


def _validate_jobs(workflow: Mapping[str, Any], *, policy: WorkflowPolicy) -> list[str]:
    jobs = _mapping(workflow.get("jobs"))
    if jobs is None:
        return ["workflow jobs must be a mapping"]
    errors: list[str] = []
    if set(jobs) != set(policy.jobs):
        errors.append("workflow jobs do not match the explicit allowlist")
    for job_name, job_value in jobs.items():
        job = _mapping(job_value)
        if job is None:
            errors.append(f"job {job_name!r} must be a mapping")
            continue
        errors.extend(_validate_read_only_job(job_name, job, policy=policy))
    if any("bounded timeout" in error for error in errors):
        errors.append("every job must define a bounded timeout")
    return errors


def _validate_action_allowlist(
    workflow: Mapping[str, Any],
    *,
    allowed_actions: frozenset[str],
    allowed_local_references: frozenset[str] = frozenset(),
) -> list[str]:
    errors: list[str] = []
    for reference in _action_references(workflow):
        if not isinstance(reference, str):
            errors.append("every action reference must be a string")
            continue
        if reference in allowed_local_references:
            continue
        match = ACTION_REFERENCE.fullmatch(reference)
        if match is None:
            errors.append(
                "every action reference must be pinned to a lowercase hexadecimal revision"
            )
            continue
        action, revision = match.groups()
        if FULL_SHA.fullmatch(revision) is None:
            errors.append(f"action revision is not a full commit SHA: {revision!r}")
            continue
        if action not in allowed_actions:
            errors.append(f"action is not allowlisted for this workflow: {reference!r}")
    return errors


def _validate_checkout_credentials(workflow: Mapping[str, Any]) -> list[str]:
    errors: list[str] = []
    jobs = _mapping(workflow.get("jobs")) or {}
    for job_name, job_value in jobs.items():
        job = _mapping(job_value) or {}
        steps = job.get("steps")
        if not isinstance(steps, list):
            continue
        for step in steps:
            step_mapping = _mapping(step) or {}
            uses = step_mapping.get("uses")
            if not isinstance(uses, str) or not uses.startswith("actions/checkout@"):
                continue
            options = _mapping(step_mapping.get("with")) or {}
            if options.get("persist-credentials") is not False:
                errors.append(
                    f"checkout in job {job_name!r} must disable persisted credentials"
                )
    return errors


def _validate_read_only_workflow(
    workflow: Mapping[str, Any], *, policy: WorkflowPolicy, canonical_text: str
) -> list[str]:
    errors: list[str] = []
    canonical, _, canonical_errors = _load_workflow(canonical_text)
    if canonical_errors:
        return canonical_errors
    canonical_bytes = json.dumps(
        canonical, ensure_ascii=False, separators=(",", ":")
    ).encode()
    actual_digest = hashlib.sha256(canonical_bytes).hexdigest()
    if actual_digest != policy.canonical_digest:
        errors.append(
            "workflow values, mapping order, jobs, and steps do not match the reviewed "
            f"canonical policy (actual digest: {actual_digest})"
        )
    if set(workflow) != set(WORKFLOW_FIELDS):
        errors.append("workflow fields do not match the explicit allowlist")
    triggers = _trigger_names(workflow)
    if triggers != set(policy.triggers):
        errors.append("workflow triggers do not match the explicit allowlist")
    if workflow.get("permissions") != READ_ONLY_PERMISSIONS:
        errors.append("read-only workflow permissions must be exactly contents: read")
    errors.extend(
        _validate_concurrency(
            workflow,
            expected_group=policy.concurrency_group,
            expected_cancellation=policy.cancel_in_progress,
        )
    )
    errors.extend(_validate_jobs(workflow, policy=policy))
    errors.extend(
        _validate_action_allowlist(
            workflow,
            allowed_actions=policy.actions,
            allowed_local_references=policy.local_references,
        )
    )
    errors.extend(_validate_checkout_credentials(workflow))
    return errors


def _job_steps(workflow: Mapping[str, Any], job_name: str) -> list[dict[str, Any]]:
    jobs = _mapping(workflow.get("jobs")) or {}
    job = _mapping(jobs.get(job_name)) or {}
    steps = job.get("steps")
    if not isinstance(steps, list):
        return []
    return [step for value in steps if (step := _mapping(value)) is not None]


def _validate_no_legacy_browser_command(workflow: Mapping[str, Any]) -> list[str]:
    jobs = _mapping(workflow.get("jobs")) or {}
    commands = (
        str((_mapping(step) or {}).get("run", ""))
        for job in jobs.values()
        for step in (_mapping(job) or {}).get("steps", [])
    )
    return (
        ["legacy browser workflow command must not remain in CI"]
        if any("npm run test:web-browser" in command for command in commands)
        else []
    )


def _validate_chrome_downgrade_install(workflow: Mapping[str, Any]) -> list[str]:
    document_engine_install = [
        step.get("run")
        for step in _job_steps(workflow, "heavy")
        if step.get("name")
        == "Install verified Mermaid and Chrome for document-engine tests"
    ]
    return (
        ["pinned Chrome installation must permit an explicit downgrade"]
        if len(document_engine_install) != 1
        or 'apt-get install --yes --allow-downgrades "$chrome_deb"'
        not in str(document_engine_install[0])
        else []
    )


def _validate_public_alignment_credentials(
    workflow: Mapping[str, Any],
) -> list[str]:
    alignment_steps = [
        step
        for step in _job_steps(workflow, "light")
        if step.get("name") == "Verify public release alignment"
    ]
    expected = {
        "BASE_SHA": "${{ github.event.merge_group.base_sha || github.event.before }}",
        "EVENT_NAME": "${{ github.event_name }}",
        "GITHUB_API_TOKEN": (
            f"${{{{ {TRUSTED_REPOSITORY_CONDITION} && (github.event_name == 'push' "
            "|| github.event_name == 'release' || github.event_name == 'schedule' "
            "|| github.event_name == 'workflow_dispatch' || "
            "(github.event_name == 'pull_request' && "
            "github.event.pull_request.head.repo.full_name == github.repository)) "
            "&& github.token || '' }}"
        ),
        "HEAD_SHA": "${{ github.sha }}",
    }
    if len(alignment_steps) != 1 or alignment_steps[0].get("env") != expected:
        return [
            "public alignment must receive the exact event commits and only the "
            "ephemeral read-only GitHub API token"
        ]
    return []


def _validate_light_sharding(workflow: Mapping[str, Any]) -> list[str]:
    """Require exhaustive shards and same-attempt coverage before the final gate."""
    jobs = _mapping(workflow.get("jobs")) or {}
    tests = _mapping(jobs.get("python-tests")) or {}
    distributed = _mapping(jobs.get("python-distributed-coverage")) or {}
    coverage = _mapping(jobs.get("python-coverage")) or {}
    gate = _mapping(jobs.get("gate")) or {}
    errors = []
    if tests.get("strategy") != {
        "fail-fast": False,
        "max-parallel": 2,
        "matrix": {"shard": [0, 1]},
    }:
        errors.append("light Python tests must run both complementary shards")
    if tests.get("timeout-minutes") != LIGHT_SHARD_TIMEOUT_MINUTES:
        errors.append("light Python shards must use the reviewed 15-minute bound")
    if coverage.get("needs") != [
        "python-tests",
        "python-distributed-coverage",
    ] or gate.get("needs") != [
        "detect",
        "light",
        "python-tests",
        "python-coverage",
        "domain-plan",
        "heavy",
        "build-images",
        "final-image",
        "mutation",
    ]:
        errors.append(
            "Python coverage must require both shards and distributed storage"
        )
    # The always-run distributed coverage job is the only CI owner of the
    # PostgreSQL and S3 suites; the canonical digest pins every other value.
    distributed_services = _mapping(distributed.get("services")) or {}
    distributed_env = _mapping(distributed.get("env")) or {}
    if (
        set(distributed_services) != set(DISTRIBUTED_SERVICE_IMAGES)
        or set(distributed_env) != DISTRIBUTED_TEST_VARIABLES
    ):
        errors.append("distributed coverage must use the pinned storage services")
    for name, image in DISTRIBUTED_SERVICE_IMAGES.items():
        service = _mapping(distributed_services.get(name)) or {}
        options = service.get("options")
        if (
            service.get("image") != image
            or not isinstance(options, str)
            or "--health-cmd" not in options
        ):
            errors.append(f"distributed coverage {name} must match the pinned service")
    if [
        step.get("name") for step in _job_steps(workflow, "python-distributed-coverage")
    ] != [
        "Check out reviewed source",
        "Set up Python 3.14",
        "Set up uv",
        "Synchronize locked dependencies",
        "Prepare the RustFS test bucket",
        "Run distributed storage coverage",
        "Retain distributed coverage",
    ]:
        errors.append("distributed coverage must run the complete storage cohort")
    contracts = [
        (
            "python-tests",
            "Run a complementary light test shard",
            "env",
            {"SHARD_INDEX": "${{ matrix.shard }}"},
        ),
        (
            "python-tests",
            "Retain shard coverage",
            "with",
            {
                "name": "light-coverage-${{ github.run_attempt }}-${{ matrix.shard }}",
                "path": ".coverage",
                "include-hidden-files": True,
                "if-no-files-found": "error",
                "retention-days": 1,
            },
        ),
        (
            "python-distributed-coverage",
            "Retain distributed coverage",
            "with",
            {
                "name": "distributed-coverage-${{ github.run_attempt }}",
                "path": ".coverage",
                "include-hidden-files": True,
                "if-no-files-found": "error",
                "retention-days": 1,
            },
        ),
        (
            "python-coverage",
            "Download distributed coverage",
            "with",
            {
                "name": "distributed-coverage-${{ github.run_attempt }}",
                "path": "artifacts/distributed-coverage",
            },
        ),
    ]
    contracts.extend(
        (
            "python-coverage",
            f"Download {('first', 'second')[index]} shard coverage",
            "with",
            {
                "name": f"light-coverage-${{{{ github.run_attempt }}}}-{index}",
                "path": f"artifacts/light-coverage/{index}",
            },
        )
        for index in (0, 1)
    )
    for job_name, step_name, field, expected in contracts:
        matches = [
            step
            for step in _job_steps(workflow, job_name)
            if step.get("name") == step_name
        ]
        if len(matches) != 1 or matches[0].get(field) != expected:
            errors.append(f"light sharding contract mismatch: {step_name}")
    gate_steps = list(_job_steps(workflow, "gate"))
    if (
        len(gate_steps) != 1
        or (_mapping(gate_steps[0].get("env")) or {}).get("PYTHON_TESTS_RESULT")
        != "${{ needs.python-tests.result }}"
        or (_mapping(gate_steps[0].get("env")) or {}).get("PYTHON_COVERAGE_RESULT")
        != "${{ needs.python-coverage.result }}"
    ):
        errors.append("final gate must bind actual Python job results")
    return errors


def _validate_heavy_matrix(workflow: Mapping[str, Any]) -> list[str]:
    """Bound heavy-domain parallelism and share one dependency cache entry."""
    jobs = _mapping(workflow.get("jobs")) or {}
    errors = []
    for job_name, output in (
        ("heavy", "heavy-domains"),
        ("final-image", "image-domains"),
    ):
        job = _mapping(jobs.get(job_name)) or {}
        if job.get("strategy") != {
            "fail-fast": False,
            "max-parallel": HEAVY_MAX_PARALLEL,
            "matrix": {"domain": f"${{{{ fromJSON(needs.detect.outputs.{output}) }}}}"},
        }:
            errors.append(
                "heavy domains must run the reviewed matrix with max-parallel "
                f"{HEAVY_MAX_PARALLEL}"
            )
    for job_name in ("heavy", "build-images", "final-image"):
        setups = [
            step
            for step in _job_steps(workflow, job_name)
            if step.get("name") == "Set up uv with a lock-keyed cache"
        ]
        options = _mapping(setups[0].get("with")) if len(setups) == 1 else None
        if options is None or options.get("cache-suffix") != HEAVY_UV_CACHE_SUFFIX:
            errors.append(
                f"heavy domains must share the {HEAVY_UV_CACHE_SUFFIX!r} uv cache suffix"
            )
    return errors


def _validate_final_image_transfer(workflow: Mapping[str, Any]) -> list[str]:
    """Bind every final-image consumer to the archives built once in this run."""
    jobs = _mapping(workflow.get("jobs")) or {}
    build = _mapping(jobs.get("build-images")) or {}
    consumer = _mapping(jobs.get("final-image")) or {}
    errors = []
    if build.get("needs") != "detect" or consumer.get("needs") != [
        "detect",
        "build-images",
    ]:
        errors.append("final-image domains must consume the run's single image build")
    if build.get("outputs") != {
        **{
            f"{role}-image-id": f"${{{{ steps.build.outputs.{role}-image-id }}}}"
            for role in IMAGE_ARCHIVE_ROLES
        },
        **{
            f"{role}-artifact-id": f"${{{{ steps.upload-{role}.outputs.artifact-id }}}}"
            for role in IMAGE_ARCHIVE_ROLES
        },
    }:
        errors.append(
            "the image build must publish the built image and uploaded artifact IDs"
        )
    contracts: list[tuple[str, str, str, object]] = [
        (
            "build-images",
            "Build, export and verify each selected final image once",
            "env",
            {
                "IMAGE_ROLES": "${{ needs.detect.outputs.image-roles }}",
                "MARKWEAVE_TOOLCHAIN_CACHE_DIRECTORY": (
                    "${{ runner.temp }}/markweave-toolchain"
                ),
            },
        ),
        (
            "final-image",
            "Select required final-image artifacts",
            "env",
            {
                "CI_DOMAIN": "${{ matrix.domain }}",
                **{
                    f"{role.upper().replace('-', '_')}_ARTIFACT_ID": (
                        f"${{{{ needs.build-images.outputs.{role}-artifact-id }}}}"
                    )
                    for role in IMAGE_ARCHIVE_ROLES
                },
            },
        ),
        (
            "final-image",
            "Select required final-image artifacts",
            "id",
            "image-artifacts",
        ),
        (
            "final-image",
            "Download the required final-image archives",
            "with",
            {
                "artifact-ids": "${{ steps.image-artifacts.outputs.artifact-ids }}",
                "path": "${{ runner.temp }}/final-images",
                "merge-multiple": True,
            },
        ),
        (
            "final-image",
            "Load verified final images",
            "env",
            {
                "BACKEND_IMAGE_ID": "${{ needs.build-images.outputs.backend-image-id }}",
                "CI_DOMAIN": "${{ matrix.domain }}",
                "FRONTEND_IMAGE_ID": (
                    "${{ needs.build-images.outputs.frontend-image-id }}"
                ),
                "REVERSE_ATTEMPT_IMAGE_ID": (
                    "${{ needs.build-images.outputs.reverse-attempt-image-id }}"
                ),
            },
        ),
    ]
    for role in IMAGE_ARCHIVE_ROLES:
        contracts.extend(
            (
                (
                    "build-images",
                    f"Publish the {role} archive to this run",
                    "with",
                    {
                        "name": (
                            f"final-image-{role}-${{{{ github.run_id }}}}-"
                            "${{ github.run_attempt }}"
                        ),
                        "path": f"${{{{ runner.temp }}}}/final-images/{role}.oci.tar",
                        "compression-level": 0,
                        "if-no-files-found": "error",
                        "retention-days": 1,
                    },
                ),
                (
                    "build-images",
                    f"Publish the {role} archive to this run",
                    "id",
                    f"upload-{role}",
                ),
            )
        )
    for job_name, step_name, field, expected in contracts:
        matches = [
            step
            for step in _job_steps(workflow, job_name)
            if step.get("name") == step_name
        ]
        if len(matches) != 1 or matches[0].get(field) != expected:
            errors.append(f"final-image transfer contract mismatch: {step_name}")
    consumer_steps = [step.get("name") for step in _job_steps(workflow, "final-image")]
    required_order = [
        "Select required final-image artifacts",
        "Download the required final-image archives",
        "Load verified final images",
        "Run selected final-image suite without a shell",
    ]
    if [name for name in consumer_steps if name in required_order] != required_order:
        errors.append("final images must be verified and loaded before any suite runs")
    return errors


def _validate_complete_suite(workflow: Mapping[str, Any]) -> list[str]:
    """Require all test and mutation domains on the complete-suite events."""
    required_bindings = (
        (
            "detect",
            "Select affected domains",
            "COMPLETE_SUITE",
            f"${{{{ {COMPLETE_SUITE_CONDITION} }}}}",
        ),
        (
            "mutation",
            "Run reviewed mutation campaign",
            "MUTATION_MODE",
            f"${{{{ ({COMPLETE_SUITE_CONDITION}) && 'all' || 'changed' }}}}",
        ),
    )
    return [
        f"{job} must run the complete suite on schedule, release, merge queue, and manual dispatch"
        for job, step_name, variable, expression in required_bindings
        if [
            (_mapping(step.get("env")) or {}).get(variable)
            for step in _job_steps(workflow, job)
            if step.get("name") == step_name
        ]
        != [expression]
    ]


def _validate_gate_bindings(workflow: Mapping[str, Any]) -> list[str]:
    """Bind the final gate to the actual job results and domain partitions."""
    gate_steps = list(_job_steps(workflow, "gate"))
    expected = {
        "BUILD_IMAGES_RESULT": "${{ needs.build-images.result }}",
        "DETECT_RESULT": "${{ needs.detect.result }}",
        "DOMAIN_PLAN_RESULT": "${{ needs.domain-plan.result }}",
        "FINAL_IMAGE_RESULT": "${{ needs.final-image.result }}",
        "HEAVY_DOMAINS": "${{ needs.detect.outputs.heavy-domains }}",
        "HEAVY_RESULT": "${{ needs.heavy.result }}",
        "IMAGE_DOMAINS": "${{ needs.detect.outputs.image-domains }}",
        "LIGHT_RESULT": "${{ needs.light.result }}",
        "MUTATION_RESULT": "${{ needs.mutation.result }}",
        "PYTHON_TESTS_RESULT": "${{ needs.python-tests.result }}",
        "PYTHON_COVERAGE_RESULT": "${{ needs.python-coverage.result }}",
        "RUNNABLE_DOMAINS": "${{ needs.detect.outputs.runnable-domains }}",
    }
    if len(gate_steps) != 1 or gate_steps[0].get("env") != expected:
        return ["final gate must bind every job result and domain partition"]
    detect = _mapping((_mapping(workflow.get("jobs")) or {}).get("detect")) or {}
    if detect.get("outputs") != {
        name: f"${{{{ steps.select.outputs.{name} }}}}"
        for name in (
            "selected-domains",
            "planned-domains",
            "runnable-domains",
            "heavy-domains",
            "image-domains",
            "image-roles",
        )
    }:
        return ["domain detection must publish the reviewed partitions"]
    return []


def _validate_ci_contract(workflow: Mapping[str, Any]) -> list[str]:
    errors: list[str] = []
    jobs = _mapping(workflow.get("jobs")) or {}
    if (
        sum((_mapping(job) or {}).get("name") == "CI / gate" for job in jobs.values())
        != 1
    ):
        errors.append("workflow must define exactly one CI / gate check")

    required_commands = {
        ("python-tests", "Run a complementary light test shard"): (
            "uv run python -m scripts.ci.engine_userns_gate -- "
            'uv run pytest -m "unit or light_coverage" -n auto --dist loadgroup '
            "-p no:scripts.ci.pytest_branch_coverage "
            "-p scripts.ci.light_sharding --light-shard-count=2 "
            '--light-shard-index="$SHARD_INDEX" --cov-fail-under=0 --cov-report='
        ),
        ("python-distributed-coverage", "Prepare the RustFS test bucket"): (
            "uv run python -m scripts.ci.prepare_s3_test_bucket"
        ),
        ("python-distributed-coverage", "Run distributed storage coverage"): (
            "uv run pytest tests/integration/postgres tests/integration/s3 "
            "tests/integration/test_local_test_services_lifecycle.py "
            '-m "requires_postgres or requires_s3" '
            "-p no:scripts.ci.pytest_branch_coverage "
            "--cov-fail-under=0 --cov-report="
        ),
        ("python-coverage", "Combine complete Python coverage"): (
            "set -euo pipefail\n"
            "test -s artifacts/light-coverage/0/.coverage\n"
            "test -s artifacts/light-coverage/1/.coverage\n"
            "test -s artifacts/distributed-coverage/.coverage\n"
            "uv run coverage combine artifacts/light-coverage/0/.coverage "
            "artifacts/light-coverage/1/.coverage "
            "artifacts/distributed-coverage/.coverage\n"
            "uv run coverage json -o coverage.json --fail-under=90\n"
        ),
        ("python-coverage", "Enforce application branch-only coverage"): (
            "uv run python -m scripts.ci.check_branch_coverage "
            "--coverage coverage.json --fail-under 90"
        ),
        ("python-coverage", "Enforce changed application line coverage"): (
            "uv run python -m scripts.ci.check_changed_coverage "
            '--base "$BASE_SHA" --head "$HEAD_SHA" --coverage coverage.json '
            "--source-root src/markweave --fail-under 90"
        ),
        ("light", "Validate the canonical OpenAPI contract"): (
            "set -euo pipefail\n"
            "uv run python -m scripts.openapi_contract check\n"
            'if [[ -n "$BASE_SHA" && "$BASE_SHA" != '
            '"0000000000000000000000000000000000000000" ]]; then\n'
            "  uv run python -m scripts.openapi_contract compare "
            '--baseline-git-ref "$BASE_SHA"\n'
            "fi\n"
        ),
        ("light", "Verify public release alignment"): (
            "uv run python -m scripts.release.public_alignment "
            '--event-name "$EVENT_NAME" --base "$BASE_SHA" --head "$HEAD_SHA"'
        ),
        ("light", "Verify the workspace frontend"): (
            'test "$(node --version)" = "v24.19.0"\n'
            'test "$(corepack --version)" = "0.36.0"\n'
            'test "$(pnpm --version)" = "11.25.0"\n'
            "pnpm --filter @markweave/web run check\n"
            "pnpm --filter @markweave/web run build\n"
            "pnpm --filter @markweave/web run test:production\n"
        ),
        **dict.fromkeys(
            (
                ("heavy", "Verify preinstalled rootless Podman for Compose validation"),
                (
                    "build-images",
                    "Verify preinstalled rootless Podman for image builds",
                ),
                (
                    "final-image",
                    "Verify preinstalled rootless Podman for container validation",
                ),
            ),
            PODMAN_ASSERTION,
        ),
        ("build-images", "Build, export and verify each selected final image once"): (
            "uv run python -m scripts.container.ci_images build "
            '--roles "$IMAGE_ROLES" --output-directory "$RUNNER_TEMP/final-images" '
            '--github-output "$GITHUB_OUTPUT" --layer-compression zstd --parallel'
        ),
        ("final-image", "Select required final-image artifacts"): (
            "uv run python -m scripts.container.ci_images select-artifacts "
            '--domain "$CI_DOMAIN" --github-output "$GITHUB_OUTPUT" '
            '--backend-artifact-id "$BACKEND_ARTIFACT_ID" '
            '--frontend-artifact-id "$FRONTEND_ARTIFACT_ID" '
            '--reverse-attempt-artifact-id "$REVERSE_ATTEMPT_ARTIFACT_ID"'
        ),
        ("final-image", "Load verified final images"): (
            "uv run python -m scripts.container.ci_images load "
            '--domain "$CI_DOMAIN" --archive-directory "$RUNNER_TEMP/final-images" '
            '--backend-image-id "$BACKEND_IMAGE_ID" '
            '--frontend-image-id "$FRONTEND_IMAGE_ID" '
            '--reverse-attempt-image-id "$REVERSE_ATTEMPT_IMAGE_ID"'
        ),
        ("final-image", "Run selected final-image suite without a shell"): (
            'uv run python -m scripts.ci.run_domain "$CI_DOMAIN"'
        ),
        ("final-image", "Install the locked E2E browser driver"): (
            "pnpm install --frozen-lockfile --ignore-scripts "
            "--filter md-converter-web-tests"
        ),
        ("heavy", "Run selected domain suite without a shell"): (
            'if [[ "$CI_DOMAIN" == "document-engines" ]]; then\n'
            "  uv run python -m scripts.ci.engine_userns_gate -- \\\n"
            '    uv run python -m scripts.ci.run_domain "$CI_DOMAIN"\n'
            "else\n"
            '  uv run python -m scripts.ci.run_domain "$CI_DOMAIN"\n'
            "fi\n"
        ),
        ("gate", "Require every implemented CI stage"): (
            'set -euo pipefail\n[[ "$DETECT_RESULT" == "success" ]]\n'
            '[[ "$DOMAIN_PLAN_RESULT" == "success" ]]\n'
            "jq --exit-status --null-input \\\n"
            '  --argjson heavy "$HEAVY_DOMAINS" --argjson image "$IMAGE_DOMAINS" \\\n'
            '  --argjson runnable "$RUNNABLE_DOMAINS" \\\n'
            "  '(($heavy + $image) | sort) == ($runnable | sort) and "
            "($heavy - $image) == $heavy' \\\n"
            "  >/dev/null\n"
            'if [[ "$HEAVY_DOMAINS" == "[]" ]]; then\n'
            '  [[ "$HEAVY_RESULT" == "skipped" ]]\nelse\n'
            '  [[ "$HEAVY_RESULT" == "success" ]]\nfi\n'
            'if [[ "$IMAGE_DOMAINS" == "[]" ]]; then\n'
            '  [[ "$BUILD_IMAGES_RESULT" == "skipped" ]]\n'
            '  [[ "$FINAL_IMAGE_RESULT" == "skipped" ]]\nelse\n'
            '  [[ "$BUILD_IMAGES_RESULT" == "success" ]]\n'
            '  [[ "$FINAL_IMAGE_RESULT" == "success" ]]\nfi\n'
            '[[ "$LIGHT_RESULT" == "success" ]]\n'
            '[[ "$MUTATION_RESULT" == "success" ]]\n'
            '[[ "$PYTHON_TESTS_RESULT" == "success" ]]\n'
            '[[ "$PYTHON_COVERAGE_RESULT" == "success" ]]\n'
        ),
    }
    for (job_name, step_name), expected_command in required_commands.items():
        matches = [
            step
            for step in _job_steps(workflow, job_name)
            if step.get("name") == step_name
        ]
        if len(matches) != 1 or matches[0].get("run") != expected_command:
            errors.append(f"missing required workflow command: {expected_command!r}")

    errors.extend(_validate_heavy_matrix(workflow))
    errors.extend(_validate_final_image_transfer(workflow))
    errors.extend(_validate_complete_suite(workflow))
    errors.extend(_validate_gate_bindings(workflow))
    errors.extend(_validate_no_legacy_browser_command(workflow))
    errors.extend(_validate_chrome_downgrade_install(workflow))
    errors.extend(_validate_public_alignment_credentials(workflow))
    errors.extend(_validate_light_sharding(workflow))

    required_conditions = {
        ("python-coverage", "Enforce changed application line coverage"): (
            "${{ github.event_name == 'pull_request' || "
            "github.event_name == 'merge_group' }}"
        ),
        ("heavy", "Verify preinstalled rootless Podman for Compose validation"): (
            "${{ startsWith(matrix.domain, 'compose-') }}"
        ),
        ("final-image", "Set up pinned Node for frontend smoke"): (
            "${{ matrix.domain == 'frontend' }}"
        ),
        ("heavy", "Set up the pinned Node runtime for Mermaid tests"): (
            "${{ matrix.domain == 'document-engines' }}"
        ),
        ("final-image", "Set up pinned Node for rootless E2E"): (
            "${{ startsWith(matrix.domain, 'e2e-') }}"
        ),
        ("final-image", "Retain failed E2E evidence"): (
            "${{ failure() && startsWith(matrix.domain, 'e2e-') }}"
        ),
    }
    for (job_name, step_name), expected_condition in required_conditions.items():
        matches = [
            step
            for step in _job_steps(workflow, job_name)
            if step.get("name") == step_name and step.get("if") == expected_condition
        ]
        if len(matches) != 1:
            errors.append(
                f"missing required workflow condition: {expected_condition!r}"
            )

    frontend_node_steps = [
        step
        for step in _job_steps(workflow, "final-image")
        if step.get("name") == "Set up pinned Node for frontend smoke"
    ]
    frontend_node_options = (
        _mapping(frontend_node_steps[0].get("with"))
        if len(frontend_node_steps) == 1
        else None
    )
    if (
        len(frontend_node_steps) != 1
        or not str(frontend_node_steps[0].get("uses", "")).startswith(
            "actions/setup-node@"
        )
        or frontend_node_options
        != {
            "node-version": "24.19.0",
            "check-latest": False,
        }
    ):
        errors.append("frontend smoke must use the reviewed pinned Node setup")

    evidence_steps = [
        step
        for step in _job_steps(workflow, "final-image")
        if step.get("name") == "Retain failed E2E evidence"
    ]
    evidence_options = (
        _mapping(evidence_steps[0].get("with")) if len(evidence_steps) == 1 else None
    )
    expected_evidence_path = (
        "artifacts/e2e/${{ startsWith(matrix.domain, 'e2e-standalone-') && "
        "'standalone' || 'distributed' }}"
    )
    if (
        evidence_options is None
        or evidence_options.get("path") != expected_evidence_path
    ):
        errors.append(
            f"missing required workflow artifact path: {expected_evidence_path!r}"
        )

    cache_writes = []
    for job_name in jobs:
        for step in _job_steps(workflow, job_name):
            options = _mapping(step.get("with")) or {}
            if "save-cache" in options:
                cache_writes.append(options["save-cache"])
    if cache_writes != [
        TRUSTED_CACHE_WRITE.removeprefix("save-cache: "),
        False,
        False,
        False,
        TRUSTED_CACHE_WRITE.removeprefix("save-cache: "),
        False,
        False,
    ]:
        errors.append("cache writes must be limited to trusted pushes on main")
    libreoffice_cache_writes = [
        step.get("if")
        for job_name in jobs
        for step in _job_steps(workflow, job_name)
        if str(step.get("name", "")).startswith("Save verified LibreOffice")
        and isinstance(step.get("uses"), str)
        and step["uses"].startswith("actions/cache/save@")
    ]
    if libreoffice_cache_writes != [
        TRUSTED_LIBREOFFICE_DEB_CACHE_WRITE,
        TRUSTED_LIBREOFFICE_RPM_CACHE_WRITE,
    ]:
        errors.append(
            "LibreOffice cache writes must be limited to trusted main domains"
        )
    return errors


def validate_workflow_text(text: str, *, workflow_name: str = "ci.yml") -> list[str]:
    """Return actionable errors for an allowlisted committed workflow."""
    workflow, canonical_text, errors = _load_workflow(text, normalize_pins=True)
    policy = READ_ONLY_WORKFLOW_POLICIES.get(workflow_name)
    if policy is None:
        errors.append(f"workflow has no explicit security policy: {workflow_name}")
        return errors
    if workflow is not None:
        errors.extend(_validate_scalar_security(workflow))
        errors.extend(
            _validate_read_only_workflow(
                workflow, policy=policy, canonical_text=canonical_text
            )
        )
    if workflow_name == "ci.yml" and workflow is not None:
        errors.extend(_validate_ci_contract(workflow))
    return errors


def _release_steps(job: Mapping[str, Any]) -> list[dict[str, Any]] | None:
    steps = job.get("steps")
    if not isinstance(steps, list):
        return None
    result: list[dict[str, Any]] = []
    for step in steps:
        mapping = _mapping(step)
        if mapping is None:
            return None
        result.append(mapping)
    return result


def _artifact_upload_steps(
    workflow: Mapping[str, Any],
) -> list[tuple[str, dict[str, Any]]]:
    matches: list[tuple[str, dict[str, Any]]] = []
    jobs = _mapping(workflow.get("jobs")) or {}
    for job_name, job_value in jobs.items():
        job = _mapping(job_value) or {}
        for step in _release_steps(job) or []:
            uses = step.get("uses")
            if isinstance(uses, str) and uses.startswith("actions/upload-artifact@"):
                matches.append((job_name, step))
    return matches


def _release_artifact_contract(
    workflow: Mapping[str, Any],
    publish_job: Mapping[str, Any],
    publish_steps: list[dict[str, Any]],
    *,
    policy: ReleaseWorkflowPolicy,
) -> list[str]:
    download = publish_steps[1]
    publish = publish_steps[2]
    download_with = _mapping(download.get("with")) or {}
    publish_with = _mapping(publish.get("with")) or {}
    artifact_name = download_with.get("name")
    download_path = download_with.get("path")
    errors: list[str] = []
    if set(download_with) != {"name", "path"}:
        errors.append("publish download options must be exactly name and path")
    if set(publish_with) != {"packages-dir", "attestations"}:
        errors.append(
            "PyPI publication options must be exactly packages-dir and attestations"
        )
    if not isinstance(artifact_name, str) or not artifact_name:
        errors.append("publish download must name the verified artifact bundle")
    if not isinstance(download_path, str) or not download_path:
        errors.append("publish download must use an explicit artifact path")
    if (
        artifact_name != policy.artifact_name
        or download_path != policy.artifact_directory
    ):
        errors.append(
            "publish download must match the caller-approved artifact contract"
        )
    packages_dir = publish_with.get("packages-dir")
    if not isinstance(packages_dir, str) or packages_dir.rstrip("/") != str(
        download_path
    ).rstrip("/"):
        errors.append("PyPI upload must publish only the downloaded artifact directory")
    if publish_with.get("attestations") is not True:
        errors.append("PyPI publication must explicitly generate attestations")
    if "password" in publish_with or "user" in publish_with:
        errors.append(
            "PyPI publication must use Trusted Publishing without credentials"
        )

    uploads = _artifact_upload_steps(workflow)
    if len(uploads) != 1:
        errors.append("exactly one job must upload the verified artifact bundle")
    else:
        upload_job, upload_step = uploads[0]
        upload_with = _mapping(upload_step.get("with")) or {}
        if (
            upload_job != RELEASE_PRODUCER_JOB
            or set(upload_step) != {"name", "uses", "with"}
            or set(upload_with) != {"if-no-files-found", "name", "path"}
            or upload_with.get("name") != artifact_name
            or upload_with.get("path") != "\n".join(policy.publishable_paths) + "\n"
            or upload_with.get("if-no-files-found") != "error"
        ):
            errors.append(
                "verified artifact upload must be unique, unconditional, and exact"
            )
        if publish_job.get("needs") != upload_job:
            errors.append(
                "publish job must depend only on the verified artifact uploader"
            )
    return errors


def _release_commands(policy: ReleaseWorkflowPolicy) -> tuple[str, str, str]:
    build_argv = [
        "uv",
        "run",
        "python",
        "-m",
        "scripts.release.build",
        "--output",
        policy.artifact_directory,
        "--name",
        policy.distribution_name,
        "--version",
        policy.version,
    ]
    if policy.constraint is not None:
        build_argv.extend(("--constraint", policy.constraint))
    shared_argv = [
        "--directory",
        policy.artifact_directory,
        "--name",
        policy.distribution_name,
        "--version",
        policy.version,
        "--manifest-name",
        policy.manifest_name,
    ]
    verify_argv = [
        "uv",
        "run",
        "python",
        "-m",
        "scripts.release.artifacts",
        "verify",
        *shared_argv,
    ]
    install_argv = [
        "uv",
        "run",
        "python",
        "-m",
        "scripts.release.verify_install",
        *shared_argv,
    ]
    return shlex.join(build_argv), shlex.join(verify_argv), shlex.join(install_argv)


def _release_identity_command(version: str) -> str:
    return (
        'set -euo pipefail\ntest "$GITHUB_REF_TYPE" = tag\n'
        f'test "$GITHUB_REF_NAME" = v{shlex.quote(version)}'
    )


def _validate_release_producer_job(
    job: Mapping[str, Any], *, policy: ReleaseWorkflowPolicy
) -> list[str]:
    errors: list[str] = []
    expected_fields = {"if", "runs-on", "steps", "timeout-minutes"}
    if set(job) != expected_fields:
        errors.append("release producer job fields do not match the exact contract")
    steps = _release_steps(job)
    if steps is None:
        return [*errors, "release producer steps must be mappings"]
    build_command, verify_command, install_command = _release_commands(policy)
    expected_steps: tuple[tuple[str, str, object], ...] = (
        (
            "Check out reviewed source",
            "uses",
            {"persist-credentials": False},
        ),
        (
            "Set up clean Python 3.14",
            "uses",
            {"python-version": "3.14", "check-latest": False},
        ),
        (
            "Set up uv",
            "uses",
            {"version": "0.12.1", "enable-cache": False},
        ),
        (
            "Validate the reviewed release identity",
            "run",
            _release_identity_command(policy.version) + "\n",
        ),
        ("Build distributions exactly once", "run", build_command),
        (
            "Verify artifact integrity and metadata",
            "run",
            verify_command,
        ),
        (
            "Verify clean Python 3.14 installation and public import",
            "run",
            install_command,
        ),
        (
            "Transfer verified artifacts",
            "uses",
            {
                "name": policy.artifact_name,
                "path": "\n".join(policy.publishable_paths) + "\n",
                "if-no-files-found": "error",
            },
        ),
    )
    if len(steps) != len(expected_steps):
        return [*errors, "release producer steps do not match the exact contract"]
    expected_actions = (
        policy.checkout_action,
        policy.setup_python_action,
        policy.setup_uv_action,
        None,
        None,
        None,
        None,
        policy.artifact_upload_action,
    )
    for step, (name, kind, payload), action in zip(
        steps, expected_steps, expected_actions, strict=True
    ):
        expected_step_fields = {"name", kind}
        if payload is not None and kind == "uses":
            expected_step_fields.add("with")
        if set(step) != expected_step_fields or step.get("name") != name:
            errors.append("release producer steps do not match the exact contract")
            continue
        if kind == "run":
            if step.get("run") != payload:
                errors.append(
                    "release producer commands do not match the exact contract"
                )
        else:
            uses = step.get("uses")
            action_matches = uses == action
            if not action_matches:
                errors.append(
                    "release producer actions do not match the exact contract"
                )
            if payload is not None and step.get("with") != payload:
                errors.append(
                    "release producer action options do not match the exact contract"
                )
    python_options = _mapping(steps[1].get("with")) or {}
    if python_options.get("check-latest") is not False:
        errors.append("release Python setup check-latest must be boolean false")
    return errors


def _validate_release_jobs(
    jobs: Mapping[str, Any], *, publish_job_name: str
) -> list[str]:
    errors: list[str] = []
    for job_name, job_value in jobs.items():
        job = _mapping(job_value)
        if job is None:
            errors.append(f"job {job_name!r} must be a mapping")
            continue
        expected_fields = (
            {
                "environment",
                "if",
                "needs",
                "permissions",
                "runs-on",
                "steps",
                "timeout-minutes",
            }
            if job_name == publish_job_name
            else {"if", "runs-on", "steps", "timeout-minutes"}
        )
        if set(job) != expected_fields:
            errors.append(
                f"release job {job_name!r} fields do not match the exact contract"
            )
        timeout = job.get("timeout-minutes")
        if (
            not isinstance(timeout, int)
            or isinstance(timeout, bool)
            or not 0 < timeout <= MAX_RELEASE_TIMEOUT_MINUTES
        ):
            errors.append(f"release job {job_name!r} must have a bounded timeout")
        condition = job.get("if")
        if (
            not isinstance(condition, str)
            or condition.strip() != TRUSTED_REPOSITORY_GUARD
        ):
            errors.append(
                f"release job {job_name!r} lacks the trusted repository guard"
            )
        permissions = job.get("permissions")
        if job.get("runs-on") != "ubuntu-24.04":
            errors.append(
                f"release job {job_name!r} must use the allowlisted hosted runner"
            )
        if job_name == publish_job_name:
            if permissions != {"id-token": "write"}:
                errors.append("publish job permissions must be exactly id-token: write")
        elif permissions is not None:
            errors.append(
                f"non-publish release job {job_name!r} must inherit read-only permissions"
            )
    return errors


def _validate_publish_job(
    workflow: Mapping[str, Any],
    publish_job: Mapping[str, Any],
    *,
    policy: ReleaseWorkflowPolicy,
) -> list[str]:
    errors: list[str] = []
    expected_job_fields = {
        "environment",
        "if",
        "needs",
        "permissions",
        "runs-on",
        "steps",
        "timeout-minutes",
    }
    if set(publish_job) != expected_job_fields:
        errors.append("publish job fields do not match the exact minimal contract")
    if publish_job.get("environment") != "pypi":
        errors.append("publish job must use the dedicated pypi environment identity")
    if publish_job.get("needs") != RELEASE_PRODUCER_JOB:
        errors.append("publish job must depend only on prior artifact validation")
    publish_steps = _release_steps(publish_job)
    if publish_steps is None or len(publish_steps) != PUBLISH_STEP_COUNT:
        errors.append("publish job must contain exactly three approved steps")
        return errors
    preflight = publish_steps[0]
    if preflight != {
        "name": "Recheck PyPI name availability",
        "run": PYPI_AVAILABILITY_COMMAND + "\n",
    }:
        errors.append("publish job must fail closed on first-release name availability")
    expected_actions = (
        policy.artifact_download_action,
        policy.pypi_publish_action,
    )
    for step, expected_action in zip(publish_steps[1:], expected_actions, strict=True):
        uses = step.get("uses")
        if set(step) != {"name", "uses", "with"}:
            errors.append("publish steps must contain exactly name, uses, and with")
        if uses != expected_action:
            errors.append("publish job must only download then publish artifacts")
    errors.extend(
        _release_artifact_contract(workflow, publish_job, publish_steps, policy=policy)
    )
    return errors


def _validate_release_triggers(
    workflow: Mapping[str, Any],
    *,
    policy: ReleaseWorkflowPolicy,
) -> list[str]:
    errors: list[str] = []
    approved_triggers = (
        policy.approved_triggers
        if isinstance(policy.approved_triggers, frozenset)
        and all(isinstance(trigger, str) for trigger in policy.approved_triggers)
        else frozenset()
    )
    if approved_triggers != policy.approved_triggers:
        errors.append("approved release triggers must be a frozenset of strings")
    approved_tag_patterns = (
        policy.approved_tag_patterns
        if policy.approved_tag_patterns is None
        or isinstance(policy.approved_tag_patterns, tuple)
        else None
    )
    if approved_tag_patterns is not policy.approved_tag_patterns:
        errors.append("approved release tag patterns must be an explicit tuple or None")
    if (
        not approved_triggers
        or approved_triggers & RELEASE_FORBIDDEN_TRIGGERS
        or not approved_triggers <= RELEASE_TRIGGER_CANDIDATES
    ):
        errors.append("approved release triggers must contain only trusted contexts")
    triggers = _mapping(workflow.get("on"))
    if triggers is None or set(triggers) != set(approved_triggers):
        errors.append("release triggers do not match the separately approved policy")
        return errors
    release = _mapping(triggers.get("release"))
    if "release" in triggers and (
        release is None
        or set(release) != {"types"}
        or release.get("types") != ["published"]
    ):
        errors.append("release event trigger must be restricted to published releases")
    push = _mapping(triggers.get("push"))
    if "push" in triggers and (
        approved_tag_patterns is None
        or not approved_tag_patterns
        or not all(_is_github_tag_pattern(tag) for tag in approved_tag_patterns)
        or push is None
        or set(push) != {"tags"}
        or not isinstance(push.get("tags"), list)
        or not push["tags"]
        or not all(_is_github_tag_pattern(tag) for tag in push.get("tags", []))
    ):
        errors.append(
            "push release trigger must match explicitly approved tag patterns"
        )
    elif (
        "push" in triggers
        and push is not None
        and push.get("tags") != list(approved_tag_patterns or ())
    ):
        errors.append("push release tag patterns do not match the approved policy")
    if "push" not in triggers and approved_tag_patterns is not None:
        errors.append("tag patterns may be approved only for a push release trigger")
    return errors


def _is_simple_release_literal(value: object) -> bool:
    return (
        isinstance(value, str) and SIMPLE_RELEASE_LITERAL.fullmatch(value) is not None
    )


def _is_github_tag_pattern(value: object) -> bool:
    return (
        isinstance(value, str)
        and bool(value.strip())
        and "${{" not in value
        and not any(
            ord(character) < ASCII_CONTROL_LIMIT or ord(character) == ASCII_DELETE
            for character in value
        )
    )


def _is_distribution_name(value: object) -> bool:
    return _is_simple_release_literal(value)


def _is_pep440_version(value: object) -> bool:
    if not isinstance(value, str) or value != value.strip():
        return False
    try:
        Version(value)
    except InvalidVersion:
        return False
    return True


def _is_artifact_name(value: object) -> bool:
    return _is_simple_release_literal(value)


def _is_manifest_name(value: object) -> bool:
    return _is_simple_release_literal(value)


def _is_safe_release_path(value: object) -> bool:
    if not isinstance(value, str) or SAFE_RELEASE_PATH.fullmatch(value) is None:
        return False
    return not value.startswith("/") and ".." not in Path(value).parts


def _is_artifact_directory(value: object) -> bool:
    return _is_safe_release_path(value)


def _is_constraint(value: object) -> bool:
    return value is None or _is_safe_release_path(value)


def _validate_release_action(reference: object, *, expected_action: str) -> bool:
    if not isinstance(reference, str):
        return False
    match = ACTION_REFERENCE.fullmatch(reference)
    return (
        match is not None
        and match.group(1) == expected_action
        and FULL_SHA.fullmatch(match.group(2)) is not None
    )


def _validate_release_policy(policy: ReleaseWorkflowPolicy) -> list[str]:
    errors: list[str] = []
    if not _is_distribution_name(policy.distribution_name):
        errors.append("caller-approved distribution name must be a simple literal")
    if not _is_pep440_version(policy.version):
        errors.append("caller-approved version must be a valid PEP 440 version")
    if not _is_artifact_name(policy.artifact_name):
        errors.append("caller-approved artifact name must be a simple literal")
    if not _is_manifest_name(policy.manifest_name):
        errors.append("caller-approved manifest name must be a simple literal")
    if not _is_artifact_directory(policy.artifact_directory):
        errors.append(
            "caller-approved artifact directory must be a safe relative literal path"
        )
    if not _is_constraint(policy.constraint):
        errors.append("caller-approved constraint must be a safe relative literal path")
    if not isinstance(policy.publishable_paths, tuple) or set(
        policy.publishable_paths
    ) != {
        f"{policy.artifact_directory}/*.whl",
        f"{policy.artifact_directory}/*.tar.gz",
    }:
        errors.append(
            "caller-approved publishable paths must select only wheel and sdist files"
        )
    if policy.manifest_name != RELEASE_MANIFEST_NAME:
        errors.append(
            "caller-approved manifest name must match the release build default"
        )
    action_fields = {
        "checkout": (policy.checkout_action, "actions/checkout"),
        "setup-python": (policy.setup_python_action, "actions/setup-python"),
        "setup-uv": (policy.setup_uv_action, "astral-sh/setup-uv"),
        "upload-artifact": (
            policy.artifact_upload_action,
            "actions/upload-artifact",
        ),
        "download-artifact": (
            policy.artifact_download_action,
            "actions/download-artifact",
        ),
        "PyPI publish": (
            policy.pypi_publish_action,
            "pypa/gh-action-pypi-publish",
        ),
    }
    errors.extend(
        f"caller-approved {label} action must be an immutable exact action"
        for label, (reference, expected) in action_fields.items()
        if not _validate_release_action(reference, expected_action=expected)
    )
    return errors


def validate_release_workflow_text(
    text: str,
    *,
    policy: ReleaseWorkflowPolicy,
) -> list[str]:
    """Validate a future isolated release workflow under an approved trigger policy."""
    errors = _validate_release_policy(policy)
    publish_job_name = "publish"
    workflow, _, loading_errors = _load_workflow(text)
    errors.extend(loading_errors)
    if workflow is None:
        return errors
    errors.extend(_validate_scalar_security(workflow))
    errors.extend(_validate_release_triggers(workflow, policy=policy))
    if set(workflow) != set(WORKFLOW_FIELDS):
        errors.append("release workflow fields do not match the exact allowlist")
    if workflow.get("permissions") != READ_ONLY_PERMISSIONS:
        errors.append("release workflow permissions must default to contents: read")
    errors.extend(
        _validate_concurrency(
            workflow,
            expected_group=RELEASE_CONCURRENCY_GROUP,
            expected_cancellation=False,
        )
    )
    concurrency = _mapping(workflow.get("concurrency")) or {}
    if concurrency.get("cancel-in-progress") is not False:
        errors.append("release publication concurrency must not cancel in progress")

    jobs = _mapping(workflow.get("jobs"))
    if jobs is None or publish_job_name not in jobs:
        errors.append(f"release workflow must define job {publish_job_name!r}")
        return errors
    if set(jobs) != {RELEASE_PRODUCER_JOB, publish_job_name}:
        errors.append("release jobs do not match the exact build and publish contract")
    errors.extend(_validate_release_jobs(jobs, publish_job_name=publish_job_name))
    producer_job = _mapping(jobs.get(RELEASE_PRODUCER_JOB)) or {}
    errors.extend(_validate_release_producer_job(producer_job, policy=policy))
    publish_job = _mapping(jobs[publish_job_name]) or {}
    errors.extend(_validate_publish_job(workflow, publish_job, policy=policy))

    allowed_actions = frozenset(
        {
            "actions/checkout",
            "actions/download-artifact",
            "actions/setup-python",
            "actions/upload-artifact",
            "astral-sh/setup-uv",
            "pypa/gh-action-pypi-publish",
        }
    )
    errors.extend(_validate_action_allowlist(workflow, allowed_actions=allowed_actions))
    errors.extend(_validate_checkout_credentials(workflow))
    return errors


def validate_container_publish_pair_text(text: str) -> list[str]:
    """Validate the exact-byte, preflight-before-copy pair publisher."""
    errors: list[str] = []
    if hashlib.sha256(text.encode("utf-8")).hexdigest() != (
        CONTAINER_PAIR_PUBLISHER_CANONICAL_DIGEST
    ):
        errors.append("container pair publisher differs from the reviewed policy")
    required_fragments = (
        "set -euo pipefail",
        'for role in "${roles[@]}"; do',
        "roles=(backend frontend reverse_attempt)",
        "scripts.container.verify_supply_chain verify",
        'test "$legacy_recovery" = false',
        '"oci-archive:$artifacts/$role/image.oci.tar" "dir:$staging_root/$role"',
        "skopeo copy --preserve-digests",
        'test "sha256:$(sha256sum "$staging_root/$role/manifest.json"',
        "ghcr.io/guillaume-lombardo/md-converter-web",
        "ghcr.io/guillaume-lombardo/md-converter-reverse-attempt",
        '--profile "$profile"',
        'skopeo copy --authfile "$registry_auth_file" --preserve-digests --retry-times 3',
        'skopeo login --authfile "$registry_auth_file"',
        "--password-stdin ghcr.io",
        'skopeo copy --authfile "$registry_auth_file"',
        'chmod 0600 "$registry_auth_file"',
        '[[ "$copied_digest" = "${intended_digests[$role]}" ]]',
        'if remote_digest="$(inspect_remote_tag "$role" "$tag")"; then',
        'test "$remote_digest" = "${intended_digests[$role]}"',
        'test "$(inspect_remote_tag "$role" "$tag")" = "${intended_digests[$role]}"',
        "scripts.container.release_pair create",
        "backend-digest=%s\\nfrontend-digest=%s\\nreverse-attempt-digest=%s\\n",
    )
    errors.extend(
        f"container pair publisher is missing: {required}"
        for required in required_fragments
        if required not in text
    )
    if "set +e" in text or "--privileged" in text.casefold():
        errors.append("container pair publisher weakens the execution boundary")
    stage_loop = text.find('for role in "${roles[@]}"; do')
    copy_loop = text.find('for role in "${roles[@]}"; do', stage_loop + 1)
    stage = text.find("oci-archive:$artifacts/$role/image.oci.tar", stage_loop)
    preflight = text.find('inspect_remote_tag "$role" "$tag"', stage)
    copy = text.find('copy_staged_tag "$role" "$tag"', copy_loop)
    if not 0 <= stage_loop < stage < preflight < copy_loop < copy:
        errors.append(
            "container pair publisher must preflight all three images before any copy"
        )
    return errors


RELEASE_QUALIFICATION_JOBS = ("stage", "smoke", "supply-chain", "e2e")
RELEASE_QUALIFICATION_TIMEOUT_MINUTES = 30
RELEASE_QUALIFICATION_CONDITION = (
    f"${{{{ {TRUSTED_REPOSITORY_CONDITION} && "
    "github.ref == 'refs/heads/main' && "
    "(github.event_name == 'push' || github.event_name == 'schedule' || "
    "github.event_name == 'workflow_dispatch') && github.sha == inputs.source-sha }}"
)
# One job each for stage, smoke and supply-chain, plus one per E2E shard.
RELEASE_QUALIFICATION_JOB_COUNT = len(RELEASE_QUALIFICATION_JOBS) - 1 + len(E2E_DOMAINS)
RELEASE_BUILD_FRAGMENTS = (
    "podman build",
    "scripts/container/build",
    "scripts.container.ci_images build",
    "scripts/container/supply-chain.sh",
    "scripts/e2e/run.sh",
    "scripts.ci.run_domain",
)


def _validate_staged_publication(workflow: Mapping[str, Any]) -> list[str]:
    """Require publication to copy only the qualified staged set, never rebuild."""
    errors: list[str] = []
    steps = _job_steps(workflow, "publish")
    downloads = [
        index
        for index, step in enumerate(steps)
        if step.get("name") == "Download the qualified staged image set"
        and str(step.get("uses", "")).startswith("actions/download-artifact@")
        and step.get("with")
        == {"name": "container-stage-${{ inputs.tag }}", "path": "artifacts/container"}
    ]
    pushes = [index for index, step in enumerate(steps) if step.get("id") == "push"]
    if len(downloads) != 1 or len(pushes) != 1 or downloads[0] > pushes[0]:
        errors.append(
            "container publication must download the qualified staged set before push"
        )
    runs = "\n".join(str(step.get("run", "")) for step in steps)
    errors.extend(
        f"container publication must not build or requalify images: {fragment}"
        for fragment in RELEASE_BUILD_FRAGMENTS
        if fragment in runs
    )
    return errors


def _validate_qualification_jobs(workflow: Mapping[str, Any]) -> list[str]:
    errors: list[str] = []
    jobs = _mapping(workflow.get("jobs")) or {}
    if tuple(jobs) != RELEASE_QUALIFICATION_JOBS:
        errors.append("container qualification jobs do not match the exact contract")
    for name in RELEASE_QUALIFICATION_JOBS:
        job = _mapping(jobs.get(name)) or {}
        if job.get("permissions") != READ_ONLY_PERMISSIONS:
            errors.append(f"container qualification job {name!r} must be read-only")
        if job.get("if") != RELEASE_QUALIFICATION_CONDITION:
            errors.append(
                f"container qualification job {name!r} lacks the trusted-main guard"
            )
        if job.get("timeout-minutes") != RELEASE_QUALIFICATION_TIMEOUT_MINUTES:
            errors.append(
                f"container qualification job {name!r} lacks the reviewed timeout"
            )
        if name != "stage" and job.get("needs") != "stage":
            errors.append(
                f"container qualification job {name!r} must consume the single stage"
            )
    return errors


def _qualification_runs(workflow: Mapping[str, Any], job_name: str) -> str:
    return "\n".join(
        str(step.get("run", "")) for step in _job_steps(workflow, job_name)
    )


def _validate_qualification_commands(workflow: Mapping[str, Any]) -> list[str]:
    build_run = _qualification_runs(workflow, "stage")
    errors = [
        f"container qualification stage is missing: {required}"
        for required in (
            'SOURCE_DATE_EPOCH="$(git show -s --format=%ct HEAD)"',
            "export SOURCE_DATE_EPOCH",
            "uv run python -m scripts.container.ci_images build",
            """--roles '["backend", "frontend", "reverse-attempt"]'""",
            'test "$(git rev-parse HEAD)" = "$SOURCE_SHA"',
            'test "$RELEASE_TAG" = "v$RELEASE_VERSION"',
        )
        if required not in build_run
    ]
    for name in ("smoke", "supply-chain", "e2e"):
        runs = _qualification_runs(workflow, name)
        if "uv run python -m scripts.container.ci_images load" not in runs:
            errors.append(
                f"container qualification job {name!r} must load images by verified ID"
            )
        if "scripts.container.ci_images build" in runs or "podman build" in runs:
            errors.append(f"container qualification job {name!r} must not rebuild")
    smoke_run = _qualification_runs(workflow, "smoke")
    errors.extend(
        f"container qualification smoke is missing: {required}"
        for required in (
            'bash scripts/container/smoke-reverse-attempt.sh "$reverse_attempt_image"',
            'bash scripts/container/smoke.sh "$backend_image"',
            'bash scripts/container/api-smoke.sh "$backend_image"',
            'bash scripts/container/distributed-api-smoke.sh "$backend_image"',
            'bash scripts/container/recovery-cli-smoke.sh "$backend_image"',
            'bash web/scripts/run-rootless-smoke.sh "$frontend_image" --existing',
        )
        if required not in smoke_run
    )
    supply_run = _qualification_runs(workflow, "supply-chain")
    errors.extend(
        f"container qualification evidence is missing: {required}"
        for required in (
            "localhost/md-converter:ci artifacts/container/backend release",
            "localhost/md-converter-web:ci artifacts/container/frontend release",
            "localhost/md-converter-reverse-attempt:ci artifacts/container/reverse_attempt release reverse-attempt",
        )
        if required not in supply_run
    )
    retained = [
        step
        for step in _job_steps(workflow, "supply-chain")
        if step.get("name") == "Retain staged pair before registry mutation"
    ]
    retained_with = (
        _mapping(retained[0].get("with")) or {} if len(retained) == 1 else {}
    )
    if retained_with.get("name") != "container-stage-${{ inputs.tag }}" or str(
        retained_with.get("path", "")
    ).splitlines() != [
        "artifacts/container/backend/",
        "artifacts/container/frontend/",
        "artifacts/container/reverse_attempt/",
    ]:
        errors.append("container qualification must retain the exact staged set")
    if 'uv run python -m scripts.ci.run_domain "$E2E_DOMAIN"' not in (
        _qualification_runs(workflow, "e2e")
    ):
        errors.append("container qualification E2E must run the registered shard")
    return errors


def validate_container_qualify_workflow_text(text: str) -> list[str]:
    """Validate the read-only build-once, qualify-in-parallel release stage."""
    workflow, canonical_text, errors = _load_workflow(text, normalize_pins=True)
    if workflow is None:
        return errors
    if hashlib.sha256(canonical_text.encode("utf-8")).hexdigest() != (
        CONTAINER_QUALIFY_CANONICAL_DIGEST
    ):
        errors.append(
            "container qualification workflow differs from the reviewed policy"
        )
    expected_inputs = {
        "version": {"type": "string"},
        "tag": {"type": "string"},
        "source-sha": {"required": True, "type": "string"},
    }
    if _mapping(workflow.get("on")) != {"workflow_call": {"inputs": expected_inputs}}:
        errors.append("container qualification must be an exact reusable workflow")
    if workflow.get("permissions") != READ_ONLY_PERMISSIONS:
        errors.append(
            "container qualification permissions must default to contents: read"
        )
    if set(workflow) != {"name", "on", "permissions", "jobs"}:
        errors.append("container qualification fields do not match the allowlist")
    errors.extend(_validate_qualification_jobs(workflow))
    e2e = _mapping((_mapping(workflow.get("jobs")) or {}).get("e2e")) or {}
    strategy = _mapping(e2e.get("strategy")) or {}
    matrix = _mapping(strategy.get("matrix")) or {}
    if strategy.get("fail-fast") is not False or matrix != {
        "domain": list(E2E_DOMAINS)
    }:
        errors.append(
            "container qualification must run every E2E shard of both profiles"
        )
    errors.extend(
        _validate_action_allowlist(
            workflow,
            allowed_actions=frozenset(
                {
                    "actions/checkout",
                    "actions/download-artifact",
                    "actions/setup-node",
                    "actions/setup-python",
                    "actions/upload-artifact",
                    "astral-sh/setup-uv",
                }
            ),
        )
    )
    errors.extend(_validate_checkout_credentials(workflow))
    if re.search(r"\bsecrets\b|github\.token|packages:|id-token", text):
        errors.append("container qualification must not hold publication credentials")
    for forbidden in ("--privileged", "skopeo", "ghcr.io", "enable-cache: true"):
        if forbidden in text.casefold():
            errors.append(
                f"container qualification must not use {forbidden.strip('-')}"
            )
    errors.extend(_validate_qualification_commands(workflow))
    return errors


def validate_release_qualification_dry_run_workflow_text(text: str) -> list[str]:
    """Allow only the read-only qualification call and the main issue update."""
    workflow, canonical_text, errors = _load_workflow(text, normalize_pins=True)
    if workflow is None:
        return errors
    if hashlib.sha256(canonical_text.encode("utf-8")).hexdigest() != (
        RELEASE_QUALIFICATION_DRY_RUN_CANONICAL_DIGEST
    ):
        errors.append("release qualification dry-run differs from the reviewed policy")
    if workflow.get("permissions") != READ_ONLY_PERMISSIONS:
        errors.append("release qualification dry-run must default to contents: read")
    jobs = _mapping(workflow.get("jobs")) or {}
    reporting_permissions = MAIN_FAILURE_TRACKING_PERMISSIONS | {"actions": "read"}
    if any(
        (_mapping(job) or {}).get("permissions")
        != (reporting_permissions if name == "main-ci-alert" else None)
        for name, job in jobs.items()
    ):
        errors.append(
            "release qualification dry-run must limit permissions to qualification and issue reporting"
        )
    errors.extend(
        _validate_action_allowlist(
            workflow,
            allowed_actions=frozenset({"actions/checkout", "actions/setup-python"}),
            allowed_local_references=frozenset(
                {"./.github/workflows/container-qualify.yml"}
            ),
        )
    )
    errors.extend(_validate_checkout_credentials(workflow))
    return errors


def validate_container_release_workflow_text(  # noqa: PLR0912, PLR0915
    text: str,
) -> list[str]:
    """Validate the exact least-privilege container publication contract."""
    workflow, canonical_text, errors = _load_workflow(text, normalize_pins=True)
    if workflow is None:
        return errors
    if hashlib.sha256(canonical_text.encode("utf-8")).hexdigest() != (
        CONTAINER_RELEASE_CANONICAL_DIGEST
    ):
        errors.append("container release workflow differs from the reviewed policy")
    triggers = _mapping(workflow.get("on"))
    expected_inputs = {
        "artifact-run-id": {"required": False, "type": "string"},
        "version": {"required": True, "type": "string"},
        "tag": {"required": True, "type": "string"},
        "source-sha": {"required": True, "type": "string"},
    }
    expected_recovery_inputs = {
        "artifact-run-id": {
            "description": "Successful build run retaining the exact container artifact",
            "required": True,
            "type": "string",
        },
        "version": expected_inputs["version"],
        "tag": expected_inputs["tag"],
        "source-sha": expected_inputs["source-sha"],
    }
    if triggers != {
        "workflow_call": {"inputs": expected_inputs},
        "workflow_dispatch": {"inputs": expected_recovery_inputs},
    }:
        errors.append(
            "container publication must be an exact secretless reusable and recovery workflow"
        )
    if workflow.get("permissions") != READ_ONLY_PERMISSIONS:
        errors.append("container release permissions must default to contents: read")
    if set(workflow) != {"name", "on", "permissions", "jobs"}:
        errors.append("container release workflow fields do not match the allowlist")
    jobs = _mapping(workflow.get("jobs")) or {}
    if set(jobs) != {
        "publish",
        "recover-evidence",
        "attest",
        "release-evidence",
    }:
        errors.append("container release jobs do not match the exact contract")
    expected_permissions = {
        "publish": {"contents": "read", "packages": "write"},
        "recover-evidence": {
            "actions": "read",
            "contents": "read",
            "packages": "write",
        },
        "attest": {
            "attestations": "write",
            "contents": "read",
            "id-token": "write",
            "packages": "write",
        },
        "release-evidence": {"contents": "write"},
    }
    for name, expected in expected_permissions.items():
        job = _mapping(jobs.get(name)) or {}
        if job.get("permissions") != expected:
            errors.append(f"container release job {name!r} permissions are not minimal")
        condition = job.get("if")
        required_conditions = {
            "publish": (
                TRUSTED_REPOSITORY_CONDITION,
                "github.event_name == 'push'",
                "github.ref == 'refs/heads/main'",
                "github.sha == inputs.source-sha",
            ),
            "recover-evidence": (
                TRUSTED_REPOSITORY_CONDITION,
                "github.event_name == 'workflow_dispatch'",
                "github.ref == 'refs/heads/main'",
            ),
            "attest": (
                "always()",
                TRUSTED_REPOSITORY_CONDITION,
                "github.event_name == 'push'",
                "github.event_name == 'workflow_dispatch'",
                "needs.publish.result == 'success'",
                "needs.recover-evidence.result == 'success'",
            ),
            "release-evidence": (
                "always()",
                TRUSTED_REPOSITORY_CONDITION,
                "github.event_name == 'push'",
                "github.event_name == 'workflow_dispatch'",
                "needs.publish.result == 'success'",
                "needs.recover-evidence.result == 'success'",
                "needs.attest.result == 'success'",
            ),
        }[name]
        if not isinstance(condition, str) or not all(
            clause in condition for clause in required_conditions
        ):
            errors.append(f"container release job {name!r} lacks the repository guard")
        if (
            name == "publish"
            and isinstance(condition, str)
            and "workflow_dispatch" in condition
        ):
            errors.append("manual container recovery must not enter the publish job")
        if (
            name == "recover-evidence"
            and isinstance(condition, str)
            and "github.event_name == 'push'" in condition
        ):
            errors.append("automatic publication must not enter the recovery job")
        timeout = job.get("timeout-minutes")
        if (
            not isinstance(timeout, int)
            or isinstance(timeout, bool)
            or not 0 < timeout <= MAX_RELEASE_TIMEOUT_MINUTES
        ):
            errors.append(f"container release job {name!r} lacks a bounded timeout")
    errors.extend(
        _validate_action_allowlist(
            workflow,
            allowed_actions=frozenset(
                {
                    "actions/attest-build-provenance",
                    "actions/checkout",
                    "actions/download-artifact",
                    "actions/setup-python",
                    "actions/upload-artifact",
                    "astral-sh/setup-uv",
                    "docker/login-action",
                }
            ),
        )
    )
    errors.extend(_validate_checkout_credentials(workflow))
    if re.search(r"\bsecrets\b", text, re.IGNORECASE):
        errors.append("container release workflow must not access stored secrets")
    if "--privileged" in text.casefold():
        errors.append("container release workflow must not use privileged containers")
    try:
        pair_publisher = Path("scripts/container/publish-release-pair.sh").read_text(
            encoding="utf-8"
        )
    except OSError:
        errors.append("container release pair publisher is missing")
        pair_publisher = ""
    errors.extend(validate_container_publish_pair_text(pair_publisher))
    for required in (
        'test "$RELEASE_TAG" = "v$RELEASE_VERSION"',
        RELEASE_TAG_IDENTITY_CHECK,
        "[.tag_name, .target_commitish, .draft, .prerelease] | @tsv",
        "container-release-${{ inputs.tag }}",
        "sudo apt-get install --yes podman skopeo",
        "skopeo --version",
        "scripts/container/publish-release-pair.sh",
        "scripts.container.release_pair verify",
        'git show "$SOURCE_SHA:scripts/container/release_pair.py"',
        "scripts.container.release_pair source-schema",
        'if [[ "$schema" = 1 ]]; then recovery_options=(--recover-legacy-pair); fi',
        "artifact-ids: ${{ steps.identity.outputs.artifact-id }}",
        "run-id: ${{ inputs.artifact-run-id }}",
        "merge-multiple: true",
        ".head_repository.id == $repository_id",
        '.path == ".github/workflows/container-release.yml"',
        '.event == "workflow_dispatch"',
        '.conclusion == "failure"',
        'git merge-base --is-ancestor "$SOURCE_SHA" "$run_sha"',
        'git merge-base --is-ancestor "$run_sha" "$GITHUB_SHA"',
        '.name == "container-qualify / supply-chain"',
        '(.name | startswith("container-qualify / ")) and .conclusion == "success")] | length\' <<< "$jobs_json")" = '
        f"{RELEASE_QUALIFICATION_JOB_COUNT}",
        '(.name | startswith("container-qualify / ")) and .conclusion != "success")] | length\' <<< "$jobs_json")" = 0',
        '.conclusion == "success"',
        "container-stage-$RELEASE_TAG",
        ".size_in_bytes <= 4000000000",
        ".expired == false",
        "Retain staged pair before registry mutation",
        "container-stage-${{ inputs.tag }}",
        "needs.publish.outputs.backend-digest || needs.recover-evidence.outputs.backend-digest",
        "needs.publish.outputs.frontend-digest || needs.recover-evidence.outputs.frontend-digest",
        "needs.publish.outputs.reverse-attempt-digest || needs.recover-evidence.outputs.reverse-attempt-digest",
        "artifacts/container/reverse_attempt/",
        "anydoc-cargo.cdx.json anydoc-cargo-vulnerabilities.json",
        '--repo "$GITHUB_REPOSITORY"',
        "--clobber",
    ):
        if required not in text:
            errors.append(f"container release is missing dynamic contract: {required}")
    identity_steps = [
        step
        for step in _job_steps(workflow, "publish")
        if step.get("name") == "Validate the reviewed release identity"
    ]
    identity_run = identity_steps[0].get("run") if len(identity_steps) == 1 else None
    for required in (
        RELEASE_TAG_IDENTITY_CHECK,
        "[.tag_name, .target_commitish, .draft, .prerelease] | @tsv",
        "= \"$RELEASE_TAG\"$'\\t'\"$SOURCE_SHA\"$'\\tfalse\\tfalse'",
    ):
        if not isinstance(identity_run, str) or required not in identity_run:
            errors.append(
                f"container recovery identity validation is missing: {required}"
            )
    errors.extend(_validate_staged_publication(workflow))
    recovery_steps = _job_steps(workflow, "recover-evidence")
    recovery_names = [step.get("name") for step in recovery_steps]
    expected_recovery_names = [
        "Check out the trusted recovery implementation",
        "Set up Python 3.14",
        "Set up uv",
        "Synchronize locked recovery dependencies",
        "Validate release, source run, artifact, and public image identity",
        "Install rootless Podman and Skopeo for exact-byte recovery",
        "Download the exact retained artifact by immutable ID",
        "Recover or verify the exact retained pair publication",
        "Verify retained bundle integrity and release identity",
        "Transfer the exact verified evidence to this recovery run",
    ]
    if recovery_names != expected_recovery_names:
        errors.append("container recovery steps do not match the exact artifact flow")
    recovery_identity = next(
        (
            step.get("run")
            for step in recovery_steps
            if step.get("name")
            == "Validate release, source run, artifact, and public image identity"
        ),
        None,
    )
    for required in (
        'test "$RELEASE_TAG" = "v$RELEASE_VERSION"',
        'git show "$SOURCE_SHA:pyproject.toml"',
        RELEASE_TAG_IDENTITY_CHECK,
        'actions/workflows/container-release.yml" | jq -r .id',
        ".repository.id == $repository_id",
        ".head_repository.id == $repository_id",
        ".workflow_run.repository_id == $repository_id",
        ".workflow_run.head_repository_id == $repository_id",
        "container-stage-$RELEASE_TAG",
        'git merge-base --is-ancestor "$SOURCE_SHA" "$run_sha"',
        'git merge-base --is-ancestor "$run_sha" "$GITHUB_SHA"',
        "printf 'artifact-id=%s\\n'",
    ):
        if not isinstance(recovery_identity, str) or required not in recovery_identity:
            errors.append(
                f"container retained-artifact recovery is missing: {required}"
            )
    attest_steps = _job_steps(workflow, "attest")
    attest_login = [
        index
        for index, step in enumerate(attest_steps)
        if step.get("name") == "Log in to GHCR for attestation publication"
        and step.get("uses", "").startswith("docker/login-action@")
        and step.get("with")
        == {
            "registry": "ghcr.io",
            "username": "${{ github.actor }}",
            "password": "${{ github.token }}",
        }
    ]
    provenance = [
        index
        for index, step in enumerate(attest_steps)
        if step.get("name")
        in {
            "Attest the published backend image identity",
            "Attest the published frontend image identity",
            "Attest the published reverse-attempt image identity",
        }
        and step.get("uses", "").startswith("actions/attest-build-provenance@")
    ]
    if (
        len(attest_login) != 1
        or len(provenance) != len(RELEASE_IMAGE_ROLES)
        or any(attest_login[0] >= index for index in provenance)
    ):
        errors.append("container attestation must authenticate to GHCR before push")
    evidence_steps = _job_steps(workflow, "release-evidence")
    evidence_run = next(
        (
            step.get("run")
            for step in evidence_steps
            if step.get("name")
            == "Verify the exact published Release and attach evidence idempotently"
        ),
        None,
    )
    if (
        not isinstance(evidence_run, str)
        or 'gh release upload "$RELEASE_TAG"' not in evidence_run
        or '--repo "$GITHUB_REPOSITORY"' not in evidence_run
    ):
        errors.append(
            "container Release evidence upload must bind the explicit repository"
        )
    if (
        not isinstance(evidence_run, str)
        or RELEASE_TAG_IDENTITY_CHECK.replace(
            "python -m scripts.ci.github_read", "read_public_github"
        )
        not in evidence_run
        or 'GH_TOKEN="$token" gh api "$1"' not in evidence_run
        or 'curl --disable --fail --silent --show-error --max-time 10 -- "https://api.github.com/$1"'
        not in evidence_run
    ):
        errors.append(
            "container Release evidence must verify the exact public tag with optional authentication"
        )
    publish_steps = [
        step
        for step in _job_steps(workflow, "publish")
        if step.get("name")
        == "Publish the bound pair without overwriting a conflicting image"
    ]
    publish_run = publish_steps[0].get("run") if len(publish_steps) == 1 else None
    if not isinstance(publish_run, str):
        errors.append("container release lacks the unique guarded publication step")
    elif "scripts/container/publish-release-pair.sh" not in publish_run:
        errors.append(
            "container release must invoke the reviewed pair publication boundary"
        )
    return errors


def validate_production_release_workflow_text(  # noqa: PLR0912, PLR0915
    text: str,
) -> list[str]:
    """Validate the exact trusted-main automatic publication orchestrator."""
    workflow, canonical_text, errors = _load_workflow(text, normalize_pins=True)
    if workflow is None:
        return errors
    if hashlib.sha256(canonical_text.encode("utf-8")).hexdigest() != (
        PRODUCTION_RELEASE_CANONICAL_DIGEST
    ):
        errors.append("automatic release workflow differs from the reviewed policy")
    triggers = _mapping(workflow.get("on"))
    if triggers != {"push": {"branches": ["main"], "paths": ["pyproject.toml"]}}:
        errors.append(
            "automatic publication must trigger only on trusted main pyproject pushes"
        )
    if workflow.get("permissions") != READ_ONLY_PERMISSIONS:
        errors.append("automatic release permissions must default to contents: read")
    errors.extend(
        _validate_concurrency(
            workflow,
            expected_group="automatic-release-${{ github.ref }}",
            expected_cancellation=False,
        )
    )
    jobs = _mapping(workflow.get("jobs")) or {}
    expected_jobs = {
        "detect",
        RELEASE_PRODUCER_JOB,
        "container-qualify",
        "create-release",
        "publish",
        "container",
        "adopt-receipts",
        "report-incomplete-publication",
    }
    if set(jobs) != expected_jobs:
        errors.append("automatic release jobs do not match the exact contract")
    # Tag, Release, PyPI and GHCR mutations wait for the qualified image set.
    # A status function would run a job despite a failed qualification.
    for name in ("create-release", "publish", "container"):
        job = _mapping(jobs.get(name)) or {}
        needs = job.get("needs")
        if not isinstance(needs, list) or "container-qualify" not in needs:
            errors.append(
                f"automatic release job {name!r} must wait for container qualification"
            )
        if re.search(r"\b(?:always|failure|cancelled)\(\)", str(job.get("if", ""))):
            errors.append(
                f"automatic release job {name!r} must not run after a failed dependency"
            )
    create_needs = (_mapping(jobs.get("create-release")) or {}).get("needs")
    if not isinstance(create_needs, list) or RELEASE_PRODUCER_JOB not in create_needs:
        errors.append("automatic release must verify Python artifacts before tagging")
    for name in ("publish", "container"):
        needs = (_mapping(jobs.get(name)) or {}).get("needs")
        if not isinstance(needs, list) or "create-release" not in needs:
            errors.append(f"automatic release job {name!r} must follow the Release")
    expected_permissions = {
        "create-release": {"contents": "write"},
        "publish": {"id-token": "write"},
        "adopt-receipts": {"contents": "write", "actions": "write"},
        "report-incomplete-publication": {},
        "container": {
            "actions": "read",
            "attestations": "write",
            "contents": "write",
            "id-token": "write",
            "packages": "write",
        },
    }
    for name, job_value in jobs.items():
        job = _mapping(job_value) or {}
        condition = job.get("if")
        if not isinstance(condition, str) or not all(
            clause in condition
            for clause in (
                TRUSTED_REPOSITORY_CONDITION,
                "github.event_name == 'push'",
                "github.ref == 'refs/heads/main'",
            )
        ):
            errors.append(
                f"automatic release job {name!r} lacks the trusted-main guard"
            )
        permissions = job.get("permissions")
        if name in expected_permissions:
            if permissions != expected_permissions[name]:
                errors.append(
                    f"automatic release job {name!r} permissions are not minimal"
                )
        elif permissions is not None:
            errors.append(
                f"automatic release job {name!r} must inherit read-only permissions"
            )
    publish = _mapping(jobs.get("publish")) or {}
    if publish.get("environment") != "pypi":
        errors.append("automatic PyPI publication must use the pypi environment")
    container = _mapping(jobs.get("container")) or {}
    if container.get("uses") != "./.github/workflows/container-release.yml":
        errors.append("container publication must call the reviewed reusable workflow")
    qualification = _mapping(jobs.get("container-qualify")) or {}
    if qualification.get("uses") != "./.github/workflows/container-qualify.yml":
        errors.append(
            "container qualification must call the reviewed reusable workflow"
        )
    if re.search(r"\bsecrets\b", text, re.IGNORECASE):
        errors.append("automatic release workflow must not access stored secrets")
    if any(
        "continue-on-error" in item
        for name, job in jobs.items()
        for item in [(_mapping(job) or {}), *_job_steps(workflow, name)]
    ):
        errors.append("automatic release jobs and steps must fail closed")
    adoption = _mapping(jobs.get("adopt-receipts")) or {}
    condition = str(adoption.get("if", ""))
    if (
        adoption.get("needs") != ["detect", "publish", "container"]
        or "needs.publish.result == 'success'" not in condition
        or "needs.container.result == 'success'" not in condition
        or re.search(r"\b(?:always|failure|cancelled)\(\)", condition)
    ):
        errors.append(
            "receipt adoption must wait for successful PyPI and GHCR publication"
        )
    required_contracts = (
        "scripts.release.detect_version",
        "scripts.release.check_changelog",
        "github.event.before",
        "needs.detect.outputs.changed == 'true'",
        "/git/ref/tags/$RELEASE_TAG",
        "/releases/tags/$RELEASE_TAG",
        "/pypi/markweave/$RELEASE_VERSION/json",
        '--method POST "repos/$GITHUB_REPOSITORY/git/refs"',
        '--field "ref=refs/tags/$RELEASE_TAG"',
        '--field "sha=$SOURCE_SHA"',
        "target_commitish=$SOURCE_SHA",
        "python-release-${{ needs.detect.outputs.tag }}",
        '--version "$RELEASE_VERSION"',
        "./.github/workflows/container-qualify.yml",
        "./.github/workflows/container-release.yml",
        "scripts.release.adopt_receipts",
    )
    for required in required_contracts:
        if required not in text:
            errors.append(f"automatic release is missing contract: {required}")
    detect_steps = _job_steps(workflow, "detect")
    step_names = [step.get("name") for step in detect_steps]
    required_order = (
        "Detect an exact final-version transition",
        "Require a changelog entry for a material version transition",
        "Reject an existing tag, release, or PyPI version",
    )
    try:
        indices = [step_names.index(name) for name in required_order]
    except ValueError:
        errors.append(
            "automatic release must gate remote checks on changelog validation"
        )
    else:
        if indices != sorted(indices):
            errors.append(
                "automatic release must gate remote checks on changelog validation"
            )
        preflight = detect_steps[indices[-1]].get("run")
        if not isinstance(preflight, str) or not all(
            f'{kind}_status="$(python -m scripts.ci.github_read --status \\\n'
            f'  "repos/$GITHUB_REPOSITORY/{endpoint}/$RELEASE_TAG")"'
            in preflight
            and f'test "${kind}_status" = 404' in preflight
            for kind, endpoint in (
                ("tag", "git/ref/tags"),
                ("release", "releases/tags"),
            )
        ):
            errors.append(
                "automatic release must check both GitHub collisions with optional authentication"
            )
    create_steps = [
        step
        for step in _job_steps(workflow, "create-release")
        if step.get("name") == "Create the exact tag and published GitHub Release"
    ]
    create_run = create_steps[0].get("run") if len(create_steps) == 1 else None
    tag_post = '--method POST "repos/$GITHUB_REPOSITORY/git/refs"'
    release_post = '--method POST "repos/$GITHUB_REPOSITORY/releases"'
    exact_release_check = (
        "| jq -r '[.tag_name, .target_commitish, .draft, .prerelease] | @tsv'"
    )
    if not isinstance(create_run, str):
        errors.append("automatic release lacks the unique atomic creation step")
    elif (
        tag_post not in create_run
        or release_post not in create_run
        or create_run.index(tag_post) > create_run.index(release_post)
        or create_run.count(RELEASE_TAG_IDENTITY_CHECK) < PARTIAL_TAG_CHECK_COUNT
        or exact_release_check not in create_run
    ):
        errors.append(
            "automatic release must atomically create and exactly verify tag before Release"
        )
    errors.extend(
        _validate_action_allowlist(
            workflow,
            allowed_actions=frozenset(
                {
                    "actions/checkout",
                    "actions/download-artifact",
                    "actions/setup-python",
                    "actions/upload-artifact",
                    "astral-sh/setup-uv",
                    "pypa/gh-action-pypi-publish",
                }
            ),
            allowed_local_references=frozenset(
                {
                    "./.github/workflows/container-qualify.yml",
                    "./.github/workflows/container-release.yml",
                }
            ),
        )
    )
    errors.extend(_validate_checkout_credentials(workflow))
    return errors


def validate_python_imports(paths: Iterable[Path]) -> list[str]:
    """Reject direct unittest.mock imports in tracked Python sources."""
    errors: list[str] = []
    for path in paths:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        forbidden = any(
            (
                isinstance(node, ast.ImportFrom)
                and (
                    node.module == "unittest.mock"
                    or (
                        node.module == "unittest"
                        and any(alias.name == "mock" for alias in node.names)
                    )
                )
            )
            or (
                isinstance(node, ast.Import)
                and any(alias.name == "unittest.mock" for alias in node.names)
            )
            for node in ast.walk(tree)
        )
        if forbidden:
            errors.append(f"direct unittest.mock import in {path}")
    return errors


def validate_registry_text(text: str) -> list[str]:
    """Validate registry JSON without trusting it to select a partial domain set."""
    try:
        data: Any = json.loads(text)
    except json.JSONDecodeError as error:
        return [f"invalid domain registry JSON: {error}"]
    if not isinstance(data, dict) or set(data) != set(DOMAIN_PATTERNS):
        return ["domain registry does not match the selector's known domains"]
    return []


def final_image_commands() -> dict[str, list[str]]:
    """Return the reviewed commands of every domain that consumes built images."""
    commands = {
        "container": ["bash", "scripts/container/run-ci.sh"],
        "frontend": [
            "bash",
            "web/scripts/run-rootless-smoke.sh",
            ROLE_IMAGES["frontend"],
            "--existing",
        ],
        "supply-chain": ["bash", "scripts/container/run-ci-supply-chain.sh"],
    }
    for domain, (profile, shard) in E2E_DOMAINS.items():
        commands[domain] = [
            "env",
            f"MARKWEAVE_E2E_SHARD={shard}",
            f"MARKWEAVE_E2E_LOCAL_IMAGE={ROLE_IMAGES['backend']}",
            f"MARKWEAVE_E2E_LOCAL_FRONTEND_IMAGE={ROLE_IMAGES['frontend']}",
            "MARKWEAVE_E2E_LOCAL_REVERSE_ATTEMPT_IMAGE="
            f"{ROLE_IMAGES['reverse-attempt']}",
            "bash",
            "scripts/e2e/run.sh",
            profile,
        ]
    return commands


def validate_final_image_registry(text: str) -> list[str]:
    """Require every image consumer to run its reviewed command on loaded images."""
    try:
        data: Any = json.loads(text)
    except json.JSONDecodeError:
        return []
    if not isinstance(data, dict):
        return []
    errors = []
    for domain, command in final_image_commands().items():
        entry = data.get(domain)
        if (
            not isinstance(entry, dict)
            or entry.get("status") != "active"
            or entry.get("command") != command
        ):
            errors.append(f"final-image domain {domain} must run its reviewed command")
    return errors


def validate_workflow_files(paths: Iterable[Path]) -> list[str]:
    """Validate every committed workflow against its filename-specific policy."""
    errors: list[str] = []
    release_validators = {
        "container-qualify.yml": validate_container_qualify_workflow_text,
        "container-release.yml": validate_container_release_workflow_text,
        "release-qualification-dry-run.yml": validate_release_qualification_dry_run_workflow_text,
        "release.yml": validate_production_release_workflow_text,
    }
    for path in sorted(paths):
        validate_release = release_validators.get(path.name)
        if validate_release is None and path.name not in READ_ONLY_WORKFLOW_POLICIES:
            errors.append(f"{path}: workflow has no explicit security policy")
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as error:
            errors.append(f"{path}: cannot read workflow: {error}")
            continue
        violations = (
            validate_release(text)
            if validate_release is not None
            else validate_workflow_text(text, workflow_name=path.name)
        )
        errors.extend(f"{path}: {error}" for error in violations)
    return errors


def discover_workflow_paths(directory: Path) -> list[Path]:
    """Return every workflow file extension recognized by GitHub Actions."""
    return sorted((*directory.glob("*.yml"), *directory.glob("*.yaml")))


def discover_python_sources(root: Path) -> list[Path]:
    """Inspect repository sources without traversing installed tool dependencies."""
    excluded = {
        ".git",
        ".venv",
        "__pycache__",
        "node_modules",
        ".pnpm-tools",
        ".pnpm-store",
    }
    paths: list[Path] = []
    for directory, directories, files in root.walk():
        directories[:] = [name for name in directories if name not in excluded]
        paths.extend(directory / name for name in files if name.endswith(".py"))
    return sorted(paths)


def main() -> int:
    """Validate the committed CI implementation."""
    root = Path(__file__).resolve().parents[2]
    workflow_directory = root / ".github/workflows"
    registry = root / ".github/ci/domains.json"
    workflow_paths = discover_workflow_paths(workflow_directory)
    errors = validate_workflow_files(workflow_paths)
    required_workflows = {
        *READ_ONLY_WORKFLOW_POLICIES,
        "container-release.yml",
        "release.yml",
    }
    missing_workflows = required_workflows.difference(
        path.name for path in workflow_paths
    )
    errors.extend(
        f"missing allowlisted workflow: {workflow_name}"
        for workflow_name in sorted(missing_workflows)
    )
    registry_text = registry.read_text(encoding="utf-8")
    errors.extend(validate_registry_text(registry_text))
    errors.extend(validate_final_image_registry(registry_text))
    errors.extend(
        e2e_shards.validate_files(
            [root / e2e_shards.RUN_SCRIPT], expected_count=E2E_SHARD_COUNT
        )
    )
    errors.extend(validate_python_imports(discover_python_sources(root)))
    try:
        load_registry(registry)
    except (OSError, TypeError, ValueError, json.JSONDecodeError) as error:
        errors.append(str(error))
    for error in errors:
        print(f"error: {error}")
    return bool(errors)


if __name__ == "__main__":  # pragma: no cover - exercised by GitHub Actions
    raise SystemExit(main())
