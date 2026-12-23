"""Static contracts for the final-image assets."""

from __future__ import annotations

import copy
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import tarfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts.container import (
    api_workflow_smoke,
    ci_images,
    integrity,
    summarize_supply_chain,
    verify_oci_export,
    verify_supply_chain,
)
from tests.e2e.recovery_cli_setup import _listed_object_count

pytestmark = pytest.mark.unit
LEGACY_TEMPLATE_ID = "00000000-0000-4000-8000-000000000029"


def smoke_pdf_client(
    mocker,
    schema_version: object,
    job_template_mode: str | None,
    manifest_template_mode: str | None = None,
):
    pdf = b"%PDF-legacy"
    payload: dict[str, object] = {
        "schema_version": schema_version,
        "output_format": "pdf",
        "output_pdf_sha256": hashlib.sha256(pdf).hexdigest(),
        "output_pdf_bytes": len(pdf),
        "template_id": LEGACY_TEMPLATE_ID,
        "template_version": "3",
        "template_sha256": "a" * 64,
    }
    job: dict[str, object] = {
        "id": "legacy-job",
        "template_id": LEGACY_TEMPLATE_ID,
    }
    if job_template_mode is not None:
        job["template_mode"] = job_template_mode
    resolved_manifest_mode = manifest_template_mode or job_template_mode
    if resolved_manifest_mode is not None:
        payload["template_mode"] = resolved_manifest_mode
    client = mocker.Mock(spec=api_workflow_smoke.Client)
    client.request.side_effect = (
        (200, {"cache-control": "private, no-store"}, pdf),
        (200, {}, json.dumps(payload).encode()),
    )
    return client, job


def reversion_capabilities_payload() -> dict[str, object]:
    """Return the final-image capability contract consumed by the smoke driver."""

    return {
        "schema_version": 1,
        "format_families": [
            {
                "family": family,
                "extensions": list(extensions),
                "content_detection": "local content detection",
            }
            for family, extensions in api_workflow_smoke.REVERSION_FORMAT_EXTENSIONS
        ],
        "admission": {
            "extension_is_hint": True,
            "undetected_policy": "CSV is admitted by bounded validation",
            "scanner_order": "malware scan before format parsing or durable persistence",
        },
        "maximum_upload_bytes": 4_194_304,
        "result_package_modes": [
            "markdown",
            "markdown_with_assets",
            "markdown_with_unavailable_assets",
        ],
        "pdf": {"contract": "text extraction only", "image_preservation": False},
        "execution": {"local": True, "ocr": False, "hosted_fallback": False},
        "extraction": {
            "modes": ["anydoc", "slides", "marp"],
            "default_mode": "anydoc",
            "structured_extensions": [".pptx"],
            "include_notes_default": True,
            "include_images_default": True,
        },
    }


def reversion_capabilities_client(mocker, payload: dict[str, object]):
    """Return a client exposing deterministic authenticated capabilities bytes."""

    content = json.dumps(payload, separators=(",", ":")).encode()
    client = mocker.Mock(spec=api_workflow_smoke.Client)
    client.request.side_effect = (
        (
            200,
            {
                "cache-control": "private, no-store",
                "x-content-type-options": "nosniff",
            },
            content,
        ),
        (200, {}, content),
    )
    return client


def test_container_domain_is_active_and_runs_rootless_harness() -> None:
    registry = json.loads(Path(".github/ci/domains.json").read_text(encoding="utf-8"))
    assert registry["container"] == {
        "activation_ticket": "T20",
        "command": ["bash", "scripts/container/run-ci.sh"],
        "status": "active",
    }


@pytest.mark.parametrize(
    ("job_template_mode", "accepted"), ((None, True), ("versioned", False))
)
def test_container_workflow_limits_legacy_manifest_to_older_api(
    mocker, job_template_mode: str | None, accepted: bool
) -> None:
    client, job = smoke_pdf_client(mocker, 1, job_template_mode)
    if accepted:
        api_workflow_smoke.validate_result(client, job, "pdf")
    else:
        with pytest.raises(RuntimeError, match="manifest invariants mismatch"):
            api_workflow_smoke.validate_result(client, job, "pdf")


@pytest.mark.parametrize(
    ("schema_version", "job_template_mode"),
    ((True, None), (1.0, None), (2.0, "versioned")),
)
def test_container_workflow_rejects_non_integer_manifest_schema(
    mocker, schema_version: object, job_template_mode: str | None
) -> None:
    client, job = smoke_pdf_client(mocker, schema_version, job_template_mode)

    with pytest.raises(RuntimeError, match="manifest invariants mismatch"):
        api_workflow_smoke.validate_result(client, job, "pdf")


def test_container_workflow_rejects_mixed_v1_v2_manifest(mocker) -> None:
    client, job = smoke_pdf_client(mocker, 1, None, "versioned")

    with pytest.raises(RuntimeError, match="manifest invariants mismatch"):
        api_workflow_smoke.validate_result(client, job, "pdf")


def test_container_workflow_accepts_structured_reversion_capabilities(mocker) -> None:
    client = reversion_capabilities_client(mocker, reversion_capabilities_payload())

    api_workflow_smoke.validate_reversion_capabilities(client, 4_194_304)


@pytest.mark.parametrize(
    ("mutation", "message"),
    (
        (lambda payload: payload.pop("extraction"), "top-level schema"),
        (lambda payload: payload.update({"unknown": None}), "top-level schema"),
        (lambda payload: payload.update({"extraction": []}), "extraction capabilities"),
        (
            lambda payload: payload["extraction"].update({"unknown": None}),
            "extraction capabilities",
        ),
        (
            lambda payload: payload["extraction"].update(
                {"modes": ["anydoc", "slides"]}
            ),
            "extraction capabilities",
        ),
        (
            lambda payload: payload["extraction"].update({"default_mode": "slides"}),
            "extraction capabilities",
        ),
        (
            lambda payload: payload["extraction"].update(
                {"structured_extensions": [".ppt"]}
            ),
            "extraction capabilities",
        ),
        (
            lambda payload: payload["extraction"].update(
                {"include_notes_default": False}
            ),
            "extraction capabilities",
        ),
        (
            lambda payload: payload["extraction"].update({"include_images_default": 1}),
            "extraction capabilities",
        ),
    ),
)
def test_container_workflow_rejects_structured_capability_drift(
    mocker, mutation: Callable[[dict[str, object]], object], message: str
) -> None:
    payload = copy.deepcopy(reversion_capabilities_payload())
    mutation(payload)
    client = reversion_capabilities_client(mocker, payload)

    with pytest.raises(RuntimeError, match=message):
        api_workflow_smoke.validate_reversion_capabilities(client, 4_194_304)


@pytest.mark.parametrize(
    "script",
    [
        "container/check-rpm-inventory.sh",
        "container/entrypoint.sh",
        "container/preflight.sh",
        "scripts/container/build.sh",
        "scripts/container/build-frontend.sh",
        "scripts/container/blocking-mmdc.sh",
        "scripts/container/api-smoke.sh",
        "scripts/container/distributed-api-smoke.sh",
        "scripts/container/recovery-cli-smoke.sh",
        "scripts/container/run-ci.sh",
        "scripts/container/run-ci-supply-chain.sh",
        "scripts/container/pull-base-images.sh",
        "scripts/container/smoke.sh",
        "scripts/container/supply-chain.sh",
        "scripts/container/wait-for-fake-clamav.sh",
    ],
)
def test_container_shell_assets_are_syntactically_valid(script: str) -> None:
    subprocess.run(["bash", "-n", script], check=True)


def test_final_image_pins_all_downloaded_artifacts() -> None:
    containerfile = Path("Containerfile").read_text(encoding="utf-8")
    assert "ubi9/python-314@sha256:" in containerfile
    for artifact in ("PANDOC", "CHROME", "LIBREOFFICE", "UV"):
        assert f"ARG {artifact}_SHA256=" in containerfile
    assert "rpm --checksig /tmp/google-chrome.rpm" in containerfile
    assert (
        "/bin/bash /tmp/container-policy/check-rpm-inventory.sh \\\n"
        "        /tmp/container-policy/rpm-package-licenses.txt "
        "/opt/md-converter/rpm-inventory.txt" in containerfile
    )
    assert "dnf remove -y --noautoremove httpd-filesystem httpd-tools" in containerfile
    assert "dnf upgrade -y ca-certificates \\\n" in containerfile
    assert "uv sync --locked --no-dev --no-editable --extra all" in containerfile


@pytest.mark.parametrize(
    ("installed", "rpm_status", "expected_status"),
    [
        ("tool|2:9.0-2|x86_64|MIT", 0, 0),
        ("other|2:9.0-2|x86_64|MIT", 0, 1),
        ("tool|2:9.0-2|aarch64|MIT", 0, 1),
        ("tool|2:9.0-2|x86_64|BSD", 0, 1),
        ("tool|2:9.0-2|x86_64|MIT\nextra|0:1-1|noarch|MIT", 0, 1),
        ("tool|2:9.0-2|x86_64|MIT\ntool|2:9.0-3|x86_64|MIT", 0, 1),
        ("", 0, 1),
        ("tool|2:9.0-2|x86_64|MIT", 2, 2),
    ],
)
def test_rpm_inventory_policy_accepts_only_version_drift(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    installed: str,
    rpm_status: int,
    expected_status: int,
) -> None:
    baseline = tmp_path / "expected"
    baseline.write_text("tool|x86_64|MIT\n", encoding="utf-8")
    inventory = tmp_path / "inventory"
    rpm = tmp_path / "rpm"
    rpm.write_text(
        '#!/bin/sh\nprintf "%s\\n" "$INSTALLED"\nexit "$RPM_STATUS"\n',
        encoding="utf-8",
    )
    rpm.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=os.pathsep)
    monkeypatch.setenv("INSTALLED", installed)
    monkeypatch.setenv("RPM_STATUS", str(rpm_status))

    result = subprocess.run(
        ["bash", "container/check-rpm-inventory.sh", str(baseline), str(inventory)],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == expected_status, result.stderr
    assert inventory.read_text(encoding="utf-8").splitlines() == sorted(
        installed.split("\n")
    )
    if expected_status == 1:
        assert "RPM package or license differs" in result.stderr


def test_rpm_inventory_policy_rejects_an_empty_baseline(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    baseline = tmp_path / "expected"
    baseline.write_text("", encoding="utf-8")
    rpm = tmp_path / "rpm"
    rpm.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    rpm.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=os.pathsep)

    result = subprocess.run(
        [
            "bash",
            "container/check-rpm-inventory.sh",
            str(baseline),
            str(tmp_path / "inventory"),
        ],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 1
    assert "inventory is empty" in result.stderr


def test_recovery_smoke_is_a_required_ci_and_release_final_image_gate() -> None:
    """Both reviewed final-image paths execute the complete recovery contract."""

    ci_command = 'bash scripts/container/recovery-cli-smoke.sh "$final_image"'
    release_command = 'bash scripts/container/recovery-cli-smoke.sh "$backend_image"'
    run_ci = Path("scripts/container/run-ci.sh").read_text(encoding="utf-8")
    release = yaml.safe_load(
        Path(".github/workflows/container-qualify.yml").read_text(encoding="utf-8")
    )
    smoke_steps = release["jobs"]["smoke"]["steps"]
    load = next(
        index
        for index, step in enumerate(smoke_steps)
        if step["name"] == "Load the verified three-image set"
    )
    smoke = next(
        index
        for index, step in enumerate(smoke_steps)
        if step["name"] == "Smoke-test the exact staged images"
    )

    assert run_ci.count(ci_command) == 1
    assert run_ci.index('podman image exists "$final_image"') < run_ci.index(ci_command)
    assert smoke_steps[smoke]["run"].count(release_command) == 1
    assert release["jobs"]["smoke"]["needs"] == "stage"
    assert load < smoke


def test_recovery_smoke_uses_private_volume_and_real_rollback() -> None:
    smoke = Path("scripts/container/recovery-cli-smoke.sh").read_text(encoding="utf-8")

    assert 'chmod 0777 "$workspace"' not in smoke
    assert smoke.count('"$workspace:/e2e:U,Z"') == 2
    assert "--entrypoint markweave" not in smoke
    assert '"$image" "$@"' in smoke
    for boundary in (
        '--user "$runtime_uid:0"',
        "--read-only",
        "--cap-drop=all",
        "--security-opt=no-new-privileges",
        "--pids-limit=256",
        "--tmpfs /work:",
    ):
        assert boundary in smoke
    assert '.error.message == "Distributed restore target is not isolated"' in smoke
    assert 'run_setup "${common_s3[@]}" -- distributed-cleanup-verify' in smoke


def test_recovery_smoke_does_not_require_optional_s3_key_count() -> None:
    assert _listed_object_count({}) == 0
    assert _listed_object_count({"Contents": []}) == 0
    assert _listed_object_count({"Contents": [{"Key": "one"}]}) == 1
    with pytest.raises(RuntimeError, match="listing is invalid"):
        _listed_object_count({"Contents": "not-a-list"})


def test_final_image_runtime_bind_is_configurable_with_canonical_names() -> None:
    containerfile = Path("Containerfile").read_text(encoding="utf-8")
    smoke = Path("scripts/container/api-smoke.sh").read_text(encoding="utf-8")

    assert "MARKWEAVE_HOST=" not in containerfile
    assert "MARKWEAVE_PORT=" not in containerfile
    assert "MD_CONVERTER_" not in smoke
    assert "--env MARKWEAVE_HOST=127.0.0.1" in smoke
    assert "--env MARKWEAVE_PORT=18080" in smoke
    assert 'urllib.request.urlopen("http://127.0.0.1:18080/health/live"' in smoke
    assert (
        '(Settings.load().host, Settings.load().port) == ("127.0.0.1", 18080)' in smoke
    )


def test_final_image_smoke_covers_reversion_capability_auth_and_configuration() -> None:
    smoke = Path("scripts/container/api-smoke.sh").read_text(encoding="utf-8")

    assert smoke.count("--expect-reversion-capabilities-unavailable") == 1
    assert smoke.count("--expect-reversion-upload-max-bytes 4194304") == 1
    assert smoke.count("MARKWEAVE_REVERSION_UPLOAD_MAX_BYTES=4194304") == 1
    assert smoke.index("--env MARKWEAVE_PORT=18080") < smoke.index(
        "MARKWEAVE_REVERSION_UPLOAD_MAX_BYTES=4194304"
    )
    assert '"$custom_bind_container_name:/work/api_workflow_smoke.py"' in smoke
    assert "/work/api_workflow_smoke.py" in smoke
    assert '"${MARKWEAVE_EXPECT_REVERSION_CAPABILITIES:-true}"' in smoke
    assert 'if [[ "$expect_reversion_capabilities" == true ]]' in smoke


def test_final_image_smokes_wait_for_a_real_scanner_protocol_response() -> None:
    readiness = Path("scripts/container/wait-for-fake-clamav.sh").read_text(
        encoding="utf-8"
    )
    standalone = Path("scripts/container/api-smoke.sh").read_text(encoding="utf-8")
    distributed = Path("scripts/container/distributed-api-smoke.sh").read_text(
        encoding="utf-8"
    )

    assert 'readonly probe_container="${3:-$container_name}"' in readiness
    assert 'readonly probe_host="${4:-127.0.0.1}"' in readiness
    assert 'podman exec "$probe_container"' in readiness
    assert "socket.create_connection((sys.argv[1], 3310), timeout=1)" in readiness
    assert 'scanner.sendall(b"zINSTREAM\\0\\0\\0\\0\\0")' in readiness
    assert 'expected = b"stream: OK\\0"' in readiness
    assert "while len(response) < len(expected):" in readiness
    assert "scanner.recv(len(expected) - len(response))" in readiness
    assert "assert response == expected" in readiness
    assert "scanner.recv(64)" not in readiness
    assert "for _ in $(seq 1 60)" in readiness
    assert "scanner did not become ready within 15 seconds" in readiness
    assert 'podman logs --tail 50 "$container_name"' in readiness
    assert 'podman logs --tail 50 "$probe_container"' in readiness
    assert standalone.index("wait-for-fake-clamav.sh") < standalone.index("settings=(")
    assert distributed.index("wait-for-fake-clamav.sh") < distributed.index(
        'podman run --detach --name "$postgres_name"'
    )
    assert '"$clamav_name" standalone-network "$container_name" clamav' in standalone
    alias_probe = '"$clamav_name" distributed-alias "$clamav_probe_name" clamav'
    mapped_probe = '"$clamav_name" distributed-mapped "$application_name" clamav'
    assert alias_probe in distributed
    assert mapped_probe in distributed
    assert distributed.index(alias_probe) < distributed.index(
        'scanner_host_mapping=(--add-host "clamav:$clamav_address")'
    )
    assert (
        "--format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}'"
        in distributed
    )
    assert 'scanner_host_mapping=(--add-host "clamav:$clamav_address")' in distributed
    assert distributed.count('"${scanner_host_mapping[@]}"') == 4
    assert standalone.index("standalone-network") < standalone.index(
        '"${reversion_capability_arguments[@]}"'
    )
    assert distributed.index("distributed-mapped") < distributed.index(
        "scripts.container.api_workflow_smoke"
    )


def test_final_e2e_proves_scanner_network_path_before_user_workflows() -> None:
    runner = Path("scripts/e2e/run.sh").read_text(encoding="utf-8")

    alias_probe = '"$clamav_name" "$profile-alias" "$clamav_probe_name" e2e-clamav'
    mapped_probe = '"$clamav_name" "$profile-mapped" "$application_name" e2e-clamav'
    assert alias_probe in runner
    assert mapped_probe in runner
    assert (
        "--format '{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}'" in runner
    )
    mapping = 'scanner_host_mapping=(--add-host "e2e-clamav:$clamav_address")'
    assert mapping in runner
    hardened_runtime = runner[
        runner.index("hardened_runtime=(") : runner.index("start_production_router()")
    ]
    assert "--add-host" not in hardened_runtime
    # The Composer diagnostic repeats the mapped probe before its own scenarios;
    # the canonical probe is the last one and precedes every shard phase.
    assert (
        runner.index(alias_probe) < runner.index(mapping) < runner.rindex(mapped_probe)
    )
    assert '"${scanner_host_mapping[@]}"' in runner
    assert runner.rindex(mapped_probe) < runner.index(
        "tests.e2e.service_workflow exercise-security-boundaries"
    )
    assert runner.rindex(mapped_probe) < runner.index("\ne2e_phase_reverse_api() {")


def test_scanner_readiness_runs_exact_protocol_probe_from_network_peer(
    tmp_path: Path,
) -> None:
    commands = tmp_path / "commands"
    podman = tmp_path / "podman"
    podman.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        'printf \'%s\\n\' "$*" >>"$COMMANDS"\n'
        'if [[ "$1" == exec ]]; then exit 0; fi\n'
        "if [[ \"$1 $2\" == 'container exists' ]]; then exit 0; fi\n"
        'if [[ "$1" == inspect ]]; then printf true; exit 0; fi\n'
        "exit 2\n",
        encoding="utf-8",
    )
    podman.chmod(0o755)

    completed = subprocess.run(
        [
            "bash",
            "scripts/container/wait-for-fake-clamav.sh",
            "scanner",
            "network",
            "application",
            "clamav",
        ],
        check=False,
        capture_output=True,
        text=True,
        env=os.environ
        | {
            "COMMANDS": str(commands),
            "PATH": f"{tmp_path}:{os.environ['PATH']}",
        },
    )

    assert completed.returncode == 0, completed.stderr
    invoked = commands.read_text(encoding="utf-8")
    assert "exec application /opt/md-converter/venv/bin/python -c" in invoked
    assert invoked.rstrip().endswith("clamav")


def test_container_ci_always_stages_bounded_status_evidence() -> None:
    run_ci = Path("scripts/container/run-ci.sh").read_text(encoding="utf-8")

    assert "printf 'Final-image validation started.\\n'" in run_ci
    assert "trap record_ci_status EXIT" in run_ci
    assert "Final-image validation failed with exit code %s." in run_ci
    assert "MARKWEAVE_CONTAINER_EVIDENCE_DIRECTORY" in run_ci


def test_frontend_cutover_evidence_is_retained() -> None:
    """Keep the completed migration gate as evidence, never as a current CI fixture."""
    evidence = json.loads(
        Path("docs/archive/evidence/t64-cutover-gates.json").read_text(encoding="utf-8")
    )

    assert evidence["schema"] == "t64-cutover-gates-v2"
    assert evidence["pre_removal"] == {
        "conclusion": "success",
        "run_id": 33686251439,
        "source_sha": "30c11b4f109bba147e8cc7685d0ba2a1b44ec579",
    }
    assert evidence["rollback"] == {
        "backend_image": (
            "ghcr.io/guillaume-lombardo/md-converter:0.5.2@"
            "sha256:7d6c69ff76004bf1db6781eeec49fadac9633dbc3d8725e19060b67538fc8d8e"
        ),
        "profiles": ["standalone", "distributed"],
        "route_manifest": "legacy-fastapi-browser-v0.5.2",
    }
    assert evidence["publication"] == {
        "backend_image": (
            "ghcr.io/guillaume-lombardo/md-converter:0.6.1@"
            "sha256:f8541a990237a60ffdbc2f33367921faafa2acd54007daa3c38e15e4b91120ea"
        ),
        "conclusion": "success",
        "frontend_image": (
            "ghcr.io/guillaume-lombardo/md-converter-web:0.6.1@"
            "sha256:800e16eaf00f7e258466f77b789f58554fd9e55f228e2d5ea10f3de1b5ab042e"
        ),
        "run_id": 33725900729,
        "source_sha": "78cb86d450e940a3190591de62ee0ebade216d8b",
        "version": "0.6.1",
    }


def test_final_image_version_comes_from_project_metadata() -> None:
    containerfile = Path("Containerfile").read_text(encoding="utf-8")
    build = Path("scripts/container/build.sh").read_text(encoding="utf-8")
    smoke = Path("scripts/container/smoke.sh").read_text(encoding="utf-8")

    assert "ARG APPLICATION_VERSION\n" in containerfile
    assert 'org.opencontainers.image.version="${APPLICATION_VERSION}"' in containerfile
    assert "markweave.__version__ == sys.argv[1]" in containerfile
    assert 'application_version="$(uv version --short --locked)"' in build
    assert "env -u SOURCE_DATE_EPOCH podman build" in build
    assert '--build-arg "APPLICATION_VERSION=$application_version"' in build
    assert 'application_version="$(uv version --short --locked)"' in smoke
    assert '--env "EXPECTED_APPLICATION_VERSION=$application_version"' in smoke
    assert 'os.environ[\\"EXPECTED_APPLICATION_VERSION\\"]' in smoke


def test_checksum_pinned_container_downloads_use_bounded_transient_retries() -> None:
    containerfile = Path("Containerfile").read_text(encoding="utf-8")
    reverse_attempt = Path("containers/reverse-attempt/Containerfile").read_text(
        encoding="utf-8"
    )
    retry = (
        "--connect-timeout 20 --max-time 180 --retry 8 --retry-max-time 600 \\\n"
        "        --retry-all-errors \\\n"
    )

    assert containerfile.count(retry) == 4
    assert reverse_attempt.count(retry) == 1
    for source in (containerfile, reverse_attempt):
        assert "sha256sum --check --strict" in source
        # A retry budget below one transfer bound would make curl give up after a
        # timed-out attempt instead of retrying it, and a fixed --retry-delay
        # would replace curl's doubling backoff with a window of a few seconds.
        assert "--retry-delay" not in source
        for match in re.finditer(
            r"--max-time (\d+) --retry (\d+) --retry-max-time (\d+)", source
        ):
            assert int(match.group(3)) >= 3 * int(match.group(1))
            assert int(match.group(2)) >= 8
        assert source.count("curl --fail") == source.count("--retry-all-errors")


def test_final_image_e2e_pulls_and_verifies_the_pinned_base_before_build() -> None:
    containerfile = Path("Containerfile").read_text(encoding="utf-8")
    digest = "194df4e35e0e5467e1b57266f4d61f821e1b1f567135f074d23066d3604ae653"
    assert f"sha256:{digest}" in containerfile
    pull = re.compile(
        r"bash scripts/container/pull-base-images\.sh \\\n\s+"
        r"Containerfile containers/reverse-attempt/Containerfile web/Containerfile\n"
    )
    script = Path("scripts/e2e/run.sh").read_text(encoding="utf-8")
    matches = list(pull.finditer(script))
    assert len(matches) == 1
    assert matches[0].start() < script.index('bash scripts/container/build.sh "$image"')
    assert "base_digest" not in script
    assert "build.sh" not in Path("scripts/container/run-ci.sh").read_text(
        encoding="utf-8"
    )


def test_distributed_e2e_acquires_pinned_storage_services_before_running_them() -> None:
    script = Path("scripts/e2e/run.sh").read_text(encoding="utf-8")
    ci = Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    for name in ("postgres", "rustfs"):
        image_line = next(
            line
            for line in script.splitlines()
            if line.startswith(f"readonly {name}_image=")
        )
        reference = image_line.split("=", 1)[1]
        assert "@sha256:" in reference
        assert reference in ci
        pull = (
            f'bash scripts/ci/pull-immutable-image.sh "${name}_image" '
            f'"${{{name}_image##*@}}"'
        )
        run = f'podman run --detach --pull=never --name "${name}_name"'
        assert script.count(pull) == 1
        assert script.count(run) == 1
        assert script.index(pull) < script.index(run)
        assert f'"${name}_image" >/dev/null' in script


def test_final_image_e2e_accepts_only_an_immutable_published_image_override() -> None:
    script = Path("scripts/e2e/run.sh").read_text(encoding="utf-8")
    assert 'readonly published_image="${MARKWEAVE_E2E_IMAGE:-}"' in script
    assert "ghcr\\.io/guillaume-lombardo/md-converter:" in script
    assert "@sha256:[0-9a-f]{64}" in script
    assert 'podman pull --quiet "$image"' in script
    assert (
        'test "$(podman image inspect "$image" --format \'{{.Digest}}\')" '
        '= "${image##*@}"'
    ) in script


def test_entrypoint_delegates_every_supported_command_to_markweave() -> None:
    entrypoint = Path("container/entrypoint.sh").read_text(encoding="utf-8")
    assert "md-converter-preflight" in entrypoint
    assert 'exec /opt/md-converter/venv/bin/markweave "$@"' in entrypoint
    assert "api|embedded-worker|external-worker" not in entrypoint
    assert "markweave.runtime" not in entrypoint
    containerfile = Path("Containerfile").read_text(encoding="utf-8")
    assert 'ENTRYPOINT ["md-converter-entrypoint"]' in containerfile
    assert 'CMD ["serve"]' in containerfile


def test_final_image_e2e_uses_cli_roles_and_default_remote_client_entrypoint() -> None:
    runner = Path("scripts/e2e/run.sh").read_text(encoding="utf-8")
    assert "application_mode=serve" in runner
    assert '"$image" worker' in runner
    assert 'arguments[-1] == b"serve"' in runner
    assert 'arguments[-1] == b"worker"' in runner
    assert runner.count('"$image" --json health') == 2
    for legacy_mode in ("application_mode=api", "application_mode=embedded-worker"):
        assert legacy_mode not in runner


def test_distributed_api_deployment_uses_cli_serve_role() -> None:
    documents = tuple(
        yaml.safe_load_all(
            Path("deploy/distributed.yaml.example").read_text(encoding="utf-8")
        )
    )
    application = documents[0]["spec"]["template"]["spec"]["containers"][0]
    assert application["args"] == ["serve"]


def test_smoke_enforces_rootless_read_only_bounded_runtime() -> None:
    smoke = Path("scripts/container/smoke.sh").read_text(encoding="utf-8")
    for contract in (
        "--read-only",
        "--cap-drop=all",
        "--security-opt=no-new-privileges",
        "--memory=768m",
        "--pids-limit=256",
        "--tmpfs /tmp:",
        "--tmpfs /work:",
        "--shm-size=128m",
    ):
        assert contract in smoke


def test_smoke_fails_when_libreoffice_math_drops_equations_from_pdf() -> None:
    smoke = Path("scripts/container/smoke.sh").read_text(encoding="utf-8")
    math_check = smoke[smoke.index("/work/math.md") :]

    assert (
        "--from=commonmark_x+pipe_tables+footnotes+attributes+yaml_metadata_block-raw_html"
        in math_check
    )
    assert "--convert-to pdf:writer_pdf_Export --outdir /work /work/math.docx" in (
        math_check
    )
    assert 'if b"<m:oMath" not in archive.read("word/document.xml"):' in math_check
    assert 'PdfReader("/work/math.pdf")' in math_check
    assert '("\\u03b1", "\\u03b2", "\\u222b")' in math_check
    assert "the LibreOffice Math module is required." in math_check
    assert "PYTHON\n  ! touch /opt/md-converter/forbidden" in math_check


@pytest.mark.parametrize(
    ("manifest", "mode"),
    [
        ("deploy/standalone.yaml.example", "serve"),
        ("deploy/distributed.yaml.example", "worker"),
    ],
)
def test_deployment_examples_apply_worker_security_and_resource_limits(
    manifest: str, mode: str
) -> None:
    documents = tuple(yaml.safe_load_all(Path(manifest).read_text(encoding="utf-8")))
    worker = next(
        container
        for document in documents
        if document.get("kind") in {"Deployment", "StatefulSet"}
        for container in document["spec"]["template"]["spec"]["containers"]
        if container.get("args") == [mode]
    )
    security = worker["securityContext"]
    assert security == {
        "allowPrivilegeEscalation": False,
        "capabilities": {"drop": ["ALL"]},
        "readOnlyRootFilesystem": True,
        "runAsNonRoot": True,
    }
    assert worker["resources"]["limits"] == {
        "memory": "${WORKER_MEMORY_BUDGET_BYTES}",
        "ephemeral-storage": "${WORKER_EPHEMERAL_STORAGE_BUDGET_BYTES}",
    }


def test_frontend_deployment_separates_pages_probes_router_and_credentials() -> None:
    documents = tuple(
        yaml.safe_load_all(
            Path("deploy/frontend.yaml.example").read_text(encoding="utf-8")
        )
    )
    workloads = {
        document["metadata"]["name"]: document
        for document in documents
        if document["kind"] == "Deployment"
    }
    frontend = workloads["md-converter-frontend"]["spec"]["template"]["spec"]
    container = frontend["containers"][0]
    assert frontend["automountServiceAccountToken"] is False
    assert frontend["terminationGracePeriodSeconds"] == 30
    assert container["image"] == "${MARKWEAVE_FRONTEND_IMAGE}"
    assert container["resources"] == {
        "requests": {
            "cpu": "100m",
            "memory": "128Mi",
            "ephemeral-storage": "32Mi",
        },
        "limits": {
            "cpu": "500m",
            "memory": "256Mi",
            "ephemeral-storage": "64Mi",
        },
    }
    assert container["livenessProbe"]["httpGet"] == {
        "path": "/_frontend/health/live",
        "port": "probe",
    }
    assert container["readinessProbe"]["httpGet"] == {
        "path": "/_frontend/health/ready",
        "port": "probe",
    }
    assert container["env"] == [
        {
            "name": "MARKWEAVE_FRONTEND_KEY",
            "valueFrom": {
                "secretKeyRef": {
                    "name": "md-converter-frontend",
                    "key": "key",
                }
            },
        },
        {
            "name": "MARKWEAVE_PUBLIC_BASE_PATH",
            "value": "${MARKWEAVE_PUBLIC_BASE_PATH}",
        },
    ]
    assert "envFrom" not in container
    assert {mount["mountPath"] for mount in container["volumeMounts"]} == {"/tmp"}  # noqa: S108

    router = workloads["md-converter-router"]["spec"]["template"]["spec"]
    router_container = router["containers"][0]
    assert router_container["image"] == "${MARKWEAVE_FRONTEND_IMAGE}"
    assert router_container["command"] == ["node", "router.mjs"]
    environment = {item["name"]: item["value"] for item in router_container["env"]}
    assert environment["BACKEND_ORIGIN"] == "http://md-converter-api:8080"
    assert environment["FRONTEND_ORIGIN"] == "http://md-converter-frontend:3000"
    assert environment["MARKWEAVE_PUBLIC_BASE_PATH"] == "${MARKWEAVE_PUBLIC_BASE_PATH}"
    assert "MARKWEAVE_FRONTEND_KEY" not in environment
    assert environment["ROUTER_TLS_CERT_FILE"] == "/run/tls/tls.crt"
    assert environment["ROUTER_TLS_KEY_FILE"] == "/run/tls/tls.key"
    assert environment["ROUTER_REQUEST_MAX_BYTES"] == "${MARKWEAVE_REQUEST_MAX_BYTES}"
    assert environment["ROUTER_UPSTREAM_TIMEOUT_MS"] == (
        "${MARKWEAVE_ROUTER_UPSTREAM_TIMEOUT_MS}"
    )
    assert "includeSubDomains" not in Path("deploy/frontend.yaml.example").read_text(
        encoding="utf-8"
    )


def test_distributed_test_profile_is_provider_neutral_rustfs() -> None:
    deployment = Path("deploy/rustfs-ci.yaml").read_text(encoding="utf-8")
    assert "ghcr.io/rustfs/rustfs:" in deployment
    assert "minio" not in deployment.casefold()


def test_distributed_smoke_covers_active_shutdown_and_lease_recovery() -> None:
    smoke = Path("scripts/container/distributed-api-smoke.sh").read_text(
        encoding="utf-8"
    )
    for contract in (
        "--submit-blocking-job",
        "blocking-mmdc.sh",
        "podman stop --time 8",
        "{{.State.Pid}}",
        "--assert-released-job",
        "--recover-job",
    ):
        assert contract in smoke


def test_supply_chain_retains_complete_scan_and_ci_evidence() -> None:
    script = Path("scripts/container/supply-chain.sh").read_text(encoding="utf-8")
    workflow = yaml.safe_load(
        Path(".github/workflows/ci.yml").read_text(encoding="utf-8")
    )
    assert "--only-fixed" not in script
    assert "vulnerabilities.json" in script
    final_image_steps = workflow["jobs"]["final-image"]["steps"]
    upload = next(
        step
        for step in final_image_steps
        if step["name"] == "Retain final-image verification evidence"
    )
    assert upload["if"] == (
        "${{ always() && (matrix.domain == 'container' || "
        "matrix.domain == 'supply-chain') }}"
    )
    assert upload["with"]["retention-days"] == 30
    assert upload["with"]["if-no-files-found"] == "error"
    for artifact in (
        "sbom.cdx.json",
        "sbom.spdx.json",
        "vulnerabilities.json",
        "image-metadata.json",
        "container-diagnostics/ci-status.txt",
        "container-diagnostics/scanner-readiness.txt",
    ):
        assert artifact in upload["with"]["path"]
    assert workflow["permissions"] == {"contents": "read"}


def test_supply_chain_produces_in_private_staging_before_atomic_publication() -> None:
    script = Path("scripts/container/supply-chain.sh").read_text(encoding="utf-8")
    for contract in (
        "umask 077",
        '[[ -e "$output_directory" || -L "$output_directory" ]]',
        '[[ -L "$output_parent" ]]',
        'mktemp -d "$output_parent/.supply-chain.XXXXXX"',
        'podman save --format oci-archive --output "$image_archive" "$image_id"',
        'readonly canonical_image_id="sha256:$image_id"',
        'mv --no-target-directory -- "$staging_directory" "$output_directory"',
        "release_bundle_manifest_sha256=%s",
    ):
        assert contract in script
    assert (
        script.index("mktemp -d")
        < script.index("podman save")
        < script.index("mv --no-target-directory")
    )


def test_a_rejected_scan_is_retained_unverified_for_every_ci_image() -> None:
    script = Path("scripts/container/supply-chain.sh").read_text(encoding="utf-8")
    rejected = script[
        script.index("summary_status=0") : script.index("manifest_digest=")
    ]
    assert '"${summary_arguments[@]}" ||\n  summary_status=$?' in rejected
    assert 'mv --no-target-directory -- "$staging_directory" "$output_directory"' in (
        rejected
    )
    assert 'exit "$summary_status"' in rejected
    assert "verify_supply_chain" not in rejected
    ci = Path("scripts/container/run-ci-supply-chain.sh").read_text(encoding="utf-8")
    assert ci.rstrip().endswith('exit "$status"')
    assert ci.count("||") == 2


def _executable(path: Path, content: str) -> None:
    path.write_text("#!/usr/bin/env bash\nset -euo pipefail\n" + content)
    path.chmod(0o755)


@pytest.mark.parametrize(
    ("backend", "reverse", "expected"),
    [(0, 0, 0), (17, 0, 17), (0, 23, 23), (17, 23, 17)],
)
def test_ci_supply_chain_scans_both_images_and_returns_the_first_rejection(
    tmp_path: Path, backend: int, reverse: int, expected: int
) -> None:
    repository = tmp_path / "repository"
    scripts = repository / "scripts" / "container"
    scripts.mkdir(parents=True)
    wrapper = scripts / "run-ci-supply-chain.sh"
    wrapper.write_text(
        Path("scripts/container/run-ci-supply-chain.sh").read_text(encoding="utf-8")
    )
    calls = tmp_path / "calls.log"
    _executable(
        scripts / "supply-chain.sh",
        'printf "%s\\n" "$*" >>"$FAKE_CALLS"\n'
        'if [[ "$1" == *reverse-attempt* ]]; then exit "$FAKE_REVERSE"; fi\n'
        'exit "$FAKE_BACKEND"\n',
    )
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    _executable(
        fake_bin / "podman",
        '[[ "$1" == info ]] && { echo true; exit 0; }\n'
        '[[ "$1 $2" == "image exists" ]] && exit 0\n'
        "exit 99\n",
    )

    result = subprocess.run(
        ["bash", str(wrapper)],
        cwd=repository,
        check=False,
        capture_output=True,
        text=True,
        env=os.environ
        | {
            "FAKE_BACKEND": str(backend),
            "FAKE_CALLS": str(calls),
            "FAKE_REVERSE": str(reverse),
            "PATH": f"{fake_bin}:{os.environ['PATH']}",
        },
    )

    assert result.returncode == expected, result.stderr
    assert calls.read_text(encoding="utf-8").splitlines() == [
        "localhost/md-converter:ci artifacts/container",
        "localhost/md-converter-reverse-attempt:ci artifacts/reverse-attempt "
        "ci reverse-attempt",
    ]


_FAKE_SUMMARY = """
import hashlib, json, os, sys
from pathlib import Path

artifacts = Path(sys.argv[sys.argv.index("--artifacts") + 1])
names = ("image.oci.tar", "sbom.cdx.json", "sbom.spdx.json", "vulnerabilities.json")
digests = {
    name: hashlib.sha256((artifacts / name).read_bytes()).hexdigest() for name in names
}
(artifacts / "image-metadata.json").write_text(json.dumps({"artifacts": digests}))
status = int(os.environ["FAKE_SUMMARY_STATUS"])
if status:
    print("error: fixable Critical vulnerabilities found")
sys.exit(status)
"""


def _run_supply_chain(tmp_path: Path, summary_status: int) -> tuple[Any, Path, Path]:
    """Run the real scan script against fake tools, scanner, and image runtime."""

    fake_bin, tools, temporary = (
        tmp_path / "bin",
        tmp_path / "tools",
        tmp_path / "tmp",
    )
    for directory in (fake_bin, tools, temporary):
        directory.mkdir()
    _executable(
        fake_bin / "curl",
        'while [[ "$1" != --output ]]; do shift; done\nprintf archive >"$2"\n',
    )
    _executable(fake_bin / "sha256sum", "cat >/dev/null\n")
    _executable(
        fake_bin / "tar",
        'while [[ "$1" != --directory ]]; do shift; done\n'
        'install -m 0755 "$FAKE_TOOLS/$3" "$2/$3"\n',
    )
    _executable(
        tools / "syft",
        'for argument in "$@"; do\n'
        '  [[ "$argument" == *json=* ]] && printf "{}" >"${argument#*=}"\n'
        "done\n"
        "exit 0\n",
    )
    _executable(
        tools / "grype",
        '[[ "$1" == db ]] && exit 0\nprintf \'{"matches": []}\'\n',
    )
    _executable(
        fake_bin / "podman",
        'if [[ "$1 $2" == "image inspect" ]]; then printf "%064d\\n" 7; exit 0; fi\n'
        'if [[ "$1" == save ]]; then printf oci >"$5"; exit 0; fi\n'
        "exit 99\n",
    )
    summary = tmp_path / "summary.py"
    summary.write_text(_FAKE_SUMMARY, encoding="utf-8")
    _executable(
        fake_bin / "uv",
        'module="$4"\nshift 4\n'
        'if [[ "$module" == scripts.container.summarize_supply_chain ]]; then\n'
        '  exec "$FAKE_PYTHON" "$FAKE_SUMMARY" "$@"\n'
        "fi\n"
        'exec "$FAKE_PYTHON" -m "$module" "$@"\n',
    )
    output = tmp_path / "evidence" / "container"
    result = subprocess.run(
        [
            "bash",
            "scripts/container/supply-chain.sh",
            "localhost/image:ci",
            str(output),
        ],
        check=False,
        capture_output=True,
        text=True,
        env=os.environ
        | {
            "FAKE_PYTHON": sys.executable,
            "FAKE_SUMMARY": str(summary),
            "FAKE_SUMMARY_STATUS": str(summary_status),
            "FAKE_TOOLS": str(tools),
            "PATH": f"{fake_bin}:{os.environ['PATH']}",
            "TMPDIR": str(temporary),
        },
    )
    return result, output, temporary


@pytest.mark.requires_linux
def test_a_rejected_scan_keeps_unverified_evidence_and_still_fails(
    tmp_path: Path,
) -> None:
    result, output, temporary = _run_supply_chain(tmp_path, summary_status=17)

    assert result.returncode == 17
    assert "error: fixable Critical vulnerabilities found" in result.stdout
    assert "release_bundle_manifest_sha256=" not in result.stdout
    assert f"Retained the rejected, unverified scan evidence in {output}." in (
        result.stderr
    )
    assert sorted(path.name for path in output.iterdir()) == [
        "image-metadata.json",
        "image.oci.tar",
        "sbom.cdx.json",
        "sbom.spdx.json",
        "vulnerabilities.json",
    ]
    assert json.loads((output / "vulnerabilities.json").read_text()) == {"matches": []}
    assert [path.name for path in output.parent.iterdir()] == ["container"]
    assert list(temporary.iterdir()) == []
    with pytest.raises(verify_supply_chain.SupplyChainVerificationError):
        verify_supply_chain.verify_bundle(output, expected_manifest_sha256="0" * 64)


@pytest.mark.requires_linux
def test_an_accepted_scan_publishes_a_verifiable_bundle(tmp_path: Path) -> None:
    result, output, temporary = _run_supply_chain(tmp_path, summary_status=0)

    assert result.returncode == 0, result.stderr
    digest = (
        result.stdout.strip()
        .splitlines()[-1]
        .removeprefix("release_bundle_manifest_sha256=")
    )
    assert re.fullmatch(r"[0-9a-f]{64}", digest)
    assert (output / "release-bundle.sha256").is_file()
    verify_supply_chain.verify_bundle(output, expected_manifest_sha256=digest)
    assert [path.name for path in output.parent.iterdir()] == ["container"]
    assert list(temporary.iterdir()) == []


def test_python_images_install_without_retaining_a_uv_cache() -> None:
    for containerfile in (
        Path("Containerfile"),
        Path("containers/reverse-attempt/Containerfile"),
    ):
        source = containerfile.read_text(encoding="utf-8")
        sync = next(
            line for line in source.splitlines() if line.startswith("RUN uv sync ")
        )
        assert "--no-cache" in sync, containerfile
        assert ".cache/uv" not in source, containerfile


def test_every_frontend_image_build_command_requests_oci_format() -> None:
    release = Path(".github/workflows/container-qualify.yml").read_text(
        encoding="utf-8"
    )
    helper = Path("scripts/container/build-frontend.sh").read_text(encoding="utf-8")
    callers = (
        Path("scripts/e2e/run.sh").read_text(encoding="utf-8"),
        Path("web/scripts/run-rootless-smoke.sh").read_text(encoding="utf-8"),
    )
    assert ci_images._build_command("frontend", "1700000000") == [
        "bash",
        "scripts/container/build-frontend.sh",
        "localhost/md-converter-web:ci",
        "1700000000",
    ]

    assert "uv run python -m scripts.container.ci_images build" in release
    assert "build_options=(--pull=never --format oci)" in helper
    assert 'podman build "${build_options[@]}"' in helper
    for source in (release, helper, *callers):
        assert "podman build --format docker" not in source
    for source in callers:
        assert "bash scripts/container/build-frontend.sh " in source
        assert "--file web/Containerfile" not in source


def test_every_ci_image_build_uses_only_pre_acquired_pinned_bases() -> None:
    puller = Path("scripts/container/pull-base-images.sh").read_text(encoding="utf-8")
    builds = {
        "Containerfile": Path("scripts/container/build.sh"),
        "containers/reverse-attempt/Containerfile": Path(
            "scripts/container/build-reverse-attempt.sh"
        ),
        "web/Containerfile": Path("scripts/container/build-frontend.sh"),
    }

    assert 'bash "$repository/scripts/ci/pull-immutable-image.sh"' in puller
    for containerfile, script_path in builds.items():
        script = script_path.read_text(encoding="utf-8")
        acquire = f"bash scripts/container/pull-base-images.sh {containerfile}\n"
        assert script.count(acquire) == 1
        assert script.index(acquire) < script.index("podman build")
        assert "--pull=never" in script
        assert "--pull=false" not in script
        assert "--pull=missing" not in script
        assert "--pull=always" not in script


def test_base_image_acquisition_reads_every_pinned_containerfile_base(
    tmp_path: Path,
) -> None:
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    calls = tmp_path / "calls.log"
    (fake_bin / "podman").write_text(
        "#!/usr/bin/env bash\n"
        'printf "%s\\n" "$*" >>"$FAKE_CALLS"\n'
        '[[ "$1" == image && "$2" == exists ]] && exit 0\n'
        'reference="${@: -3:1}"\n'
        'printf "%s\\n" "${reference##*@}"\n',
        encoding="utf-8",
    )
    (fake_bin / "podman").chmod(0o755)
    environment = os.environ | {
        "FAKE_CALLS": str(calls),
        "PATH": f"{fake_bin}:{os.environ['PATH']}",
    }
    result = subprocess.run(
        [
            "bash",
            "scripts/container/pull-base-images.sh",
            "Containerfile",
            "containers/reverse-attempt/Containerfile",
            "web/Containerfile",
        ],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )

    assert result.returncode == 0, result.stderr
    expected = [
        line.split("=", 1)[1]
        for containerfile in (
            "Containerfile",
            "containers/reverse-attempt/Containerfile",
            "web/Containerfile",
        )
        for line in Path(containerfile).read_text(encoding="utf-8").splitlines()
        if line.startswith("ARG ") and "_IMAGE=" in line
    ]
    unique = list(dict.fromkeys(expected))
    assert len(unique) == 3
    assert all("@sha256:" in reference for reference in unique)
    for reference in unique:
        assert f"Using local immutable image {reference}" in result.stdout
    assert result.stdout.count("Using local immutable image") == len(unique)

    unpinned = tmp_path / "Containerfile"
    unpinned.write_text(
        "ARG BASE_IMAGE=registry.example.test/base:latest\nFROM ${BASE_IMAGE}\n",
        encoding="utf-8",
    )
    rejected = subprocess.run(
        ["bash", "scripts/container/pull-base-images.sh", str(unpinned)],
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )
    assert rejected.returncode == 1
    assert "declares no digest-pinned base image" in rejected.stderr


def test_container_ci_consumes_only_the_verified_single_build() -> None:
    """Container smokes and supply-chain scans never rebuild their images."""
    for path in (
        Path("scripts/container/run-ci.sh"),
        Path("scripts/container/run-ci-supply-chain.sh"),
    ):
        script = path.read_text(encoding="utf-8")
        assert "podman build" not in script
        assert "build.sh" not in script
        assert "build-reverse-attempt.sh" not in script
        assert "build-frontend.sh" not in script
        assert "podman save" not in script
        for image in (
            "readonly final_image=localhost/md-converter:ci",
            "readonly reverse_attempt_image=localhost/md-converter-reverse-attempt:ci",
        ):
            assert image in script
        rootless = (
            "test \"$(podman info --format '{{.Host.Security.Rootless}}')\" = true"
        )
        assert script.index(rootless) < script.index(
            'podman image exists "$final_image"'
        )
    supply_chain = Path("scripts/container/run-ci-supply-chain.sh").read_text(
        encoding="utf-8"
    )
    assert (
        'bash scripts/container/supply-chain.sh "$final_image" artifacts/container'
        in supply_chain
    )
    assert (
        "bash scripts/container/supply-chain.sh \\\n"
        '  "$reverse_attempt_image" artifacts/reverse-attempt ci reverse-attempt'
        in supply_chain
    )
    assert "supply-chain.sh" not in Path("scripts/container/run-ci.sh").read_text(
        encoding="utf-8"
    )


def test_oci_export_verifier_accepts_only_the_expected_config_digest(
    mocker, tmp_path: Path, capsys
) -> None:
    archive = tmp_path / "frontend.oci.tar"
    expected = f"sha256:{'a' * 64}"
    inspected = mocker.patch(
        "scripts.container.verify_oci_export.oci_identity",
        return_value=(f"sha256:{'b' * 64}", expected),
    )

    assert (
        verify_oci_export.main(
            ["--archive", str(archive), "--expected-image-id", expected]
        )
        == 0
    )
    assert capsys.readouterr().out == f"verified_oci_config_digest={expected}\n"
    inspected.assert_called_once_with(archive)

    inspected.return_value = (f"sha256:{'b' * 64}", f"sha256:{'c' * 64}")
    assert (
        verify_oci_export.main(
            ["--archive", str(archive), "--expected-image-id", expected]
        )
        == 1
    )
    assert "does not match" in capsys.readouterr().out


def test_oci_export_verifier_rejects_invalid_expected_identity(capsys) -> None:
    assert (
        verify_oci_export.main(
            ["--archive", "unused.oci.tar", "--expected-image-id", "latest"]
        )
        == 1
    )
    assert "not a sha256 digest" in capsys.readouterr().out


def test_supply_chain_summary_gates_fixable_and_records_unfixed_critical(
    mocker,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    for name in ("image.oci.tar", "sbom.cdx.json", "sbom.spdx.json"):
        (tmp_path / name).write_text("{}", encoding="utf-8")
    report = {
        "matches": [
            {
                "artifact": {"name": "fixable"},
                "vulnerability": {
                    "id": "CVE-FIXED",
                    "severity": "Critical",
                    "fix": {"versions": ["2"]},
                },
            },
            {
                "artifact": {"name": "unfixed"},
                "vulnerability": {
                    "id": "CVE-UNFIXED",
                    "severity": "Critical",
                    "fix": {"versions": []},
                },
            },
        ]
    }
    (tmp_path / "vulnerabilities.json").write_text(json.dumps(report), encoding="utf-8")
    inspected = mocker.patch("scripts.container.summarize_supply_chain.subprocess.run")
    inspected.return_value.stdout = json.dumps([{"Id": "2" * 64, "Size": 123}])
    mocker.patch(
        "scripts.container.summarize_supply_chain.oci_identity",
        return_value=(f"sha256:{'1' * 64}", f"sha256:{'2' * 64}"),
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "summary",
            "--image",
            "image:test",
            "--artifacts",
            str(tmp_path),
            "--expected-image-id",
            f"sha256:{'2' * 64}",
        ],
    )

    assert summarize_supply_chain.main() == 1
    assert capsys.readouterr().out.splitlines() == [
        "error: fixable Critical vulnerabilities found",
        "  CVE-FIXED in fixable (fixed in: 2)",
    ]
    inspected.assert_called_once_with(
        ["/usr/bin/podman", "image", "inspect", "2" * 64],
        check=True,
        capture_output=True,
        text=True,
    )
    evidence = json.loads((tmp_path / "image-metadata.json").read_text())
    assert evidence["vulnerabilities"]["counts_by_severity"] == {"Critical": 2}
    assert evidence["vulnerabilities"]["critical_with_fix"][0]["id"] == "CVE-FIXED"
    assert evidence["vulnerabilities"]["critical_without_fix"][0]["id"] == "CVE-UNFIXED"


def test_release_summary_rejects_unfixed_critical_and_archive_identity_mismatch(
    mocker, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in ("image.oci.tar", "sbom.cdx.json", "sbom.spdx.json"):
        (tmp_path / name).write_text("{}", encoding="utf-8")
    (tmp_path / "vulnerabilities.json").write_text(
        json.dumps(
            {
                "matches": [
                    {
                        "artifact": {"name": "unfixed"},
                        "vulnerability": {
                            "id": "CVE-UNFIXED",
                            "severity": "Critical",
                            "fix": {"versions": []},
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    inspect = mocker.patch("scripts.container.summarize_supply_chain.subprocess.run")
    inspect.return_value.stdout = json.dumps([{"Id": "2" * 64, "Size": 123}])
    identity = mocker.patch(
        "scripts.container.summarize_supply_chain.oci_identity",
        return_value=(f"sha256:{'1' * 64}", f"sha256:{'2' * 64}"),
    )
    arguments = [
        "summary",
        "--image",
        "image:test",
        "--artifacts",
        str(tmp_path),
        "--expected-image-id",
        f"sha256:{'2' * 64}",
    ]
    monkeypatch.setattr(sys, "argv", arguments)
    assert summarize_supply_chain.main() == 0

    monkeypatch.setattr(sys, "argv", [*arguments, "--release"])
    assert summarize_supply_chain.main() == 1

    identity.return_value = (f"sha256:{'1' * 64}", f"sha256:{'3' * 64}")
    assert summarize_supply_chain.main() == 1


def test_summary_binds_and_gates_an_additional_cargo_report(
    mocker, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    for name in (
        "image.oci.tar",
        "sbom.cdx.json",
        "sbom.spdx.json",
        "anydoc-cargo.cdx.json",
    ):
        (tmp_path / name).write_text("{}", encoding="utf-8")
    (tmp_path / "vulnerabilities.json").write_text(
        json.dumps({"matches": []}), encoding="utf-8"
    )
    cargo_report = "anydoc-cargo-vulnerabilities.json"
    (tmp_path / cargo_report).write_text(
        json.dumps(
            {
                "matches": [
                    {
                        "artifact": {"name": "cargo-component"},
                        "vulnerability": {
                            "id": "CVE-CARGO-FIXED",
                            "severity": "Critical",
                            "fix": {"versions": ["2"]},
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    inspect = mocker.patch("scripts.container.summarize_supply_chain.subprocess.run")
    inspect.return_value.stdout = json.dumps([{"Id": "2" * 64, "Size": 123}])
    mocker.patch(
        "scripts.container.summarize_supply_chain.oci_identity",
        return_value=(f"sha256:{'1' * 64}", f"sha256:{'2' * 64}"),
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "summary",
            "--image",
            "image:test",
            "--artifacts",
            str(tmp_path),
            "--expected-image-id",
            f"sha256:{'2' * 64}",
            "--additional-artifact",
            "anydoc-cargo.cdx.json",
            "--additional-artifact",
            cargo_report,
            "--additional-vulnerability-report",
            cargo_report,
        ],
    )

    assert summarize_supply_chain.main() == 1
    evidence = json.loads((tmp_path / "image-metadata.json").read_text())
    assert set(evidence["artifacts"]) == {
        "image.oci.tar",
        "sbom.cdx.json",
        "sbom.spdx.json",
        "vulnerabilities.json",
        "anydoc-cargo.cdx.json",
        cargo_report,
    }
    assert evidence["vulnerabilities"]["critical_with_fix"] == [
        {
            "fix_versions": ["2"],
            "id": "CVE-CARGO-FIXED",
            "package": "cargo-component",
            "report": cargo_report,
        }
    ]


def _write_release_bundle(path: Path) -> str:
    source_names = (
        "image.oci.tar",
        "sbom.cdx.json",
        "sbom.spdx.json",
        "vulnerabilities.json",
    )
    for name in source_names:
        (path / name).write_bytes(f"content for {name}".encode())
    source_digests = {name: integrity.sha256_file(path / name) for name in source_names}
    (path / "image-metadata.json").write_text(
        json.dumps({"artifacts": source_digests}), encoding="utf-8"
    )
    return verify_supply_chain.create_manifest(path)


def test_release_bundle_verifier_accepts_exact_digest_bound_artifacts(
    tmp_path: Path,
) -> None:
    expected = _write_release_bundle(tmp_path)

    verify_supply_chain.verify_bundle(tmp_path, expected_manifest_sha256=expected)


@pytest.mark.parametrize(
    ("mutation", "message"),
    [
        (lambda path: (path / "image.oci.tar").write_bytes(b"changed"), "mismatch"),
        (
            lambda path: (path / "release-bundle.sha256").write_text(
                "unsafe", encoding="ascii"
            ),
            "trust anchor mismatch",
        ),
        (
            lambda path: (path / "release-bundle.sha256").write_text(
                (path / "release-bundle.sha256").read_text(encoding="ascii")
                + ("0" * 64)
                + "  extra.txt\n",
                encoding="ascii",
            ),
            "trust anchor mismatch",
        ),
        (lambda path: (path / "extra.txt").write_text("extra"), "exact artifact set"),
    ],
)
def test_release_bundle_verifier_rejects_substitution_and_malformed_evidence(
    tmp_path: Path, mutation: Callable[[Path], object], message: str
) -> None:
    expected = _write_release_bundle(tmp_path)
    mutation(tmp_path)

    with pytest.raises(verify_supply_chain.SupplyChainVerificationError, match=message):
        verify_supply_chain.verify_bundle(tmp_path, expected_manifest_sha256=expected)


def test_release_bundle_verifier_rejects_internally_inconsistent_metadata(
    tmp_path: Path,
) -> None:
    _write_release_bundle(tmp_path)
    metadata_path = tmp_path / "image-metadata.json"
    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    metadata["artifacts"]["image.oci.tar"] = "0" * 64
    metadata_path.write_text(json.dumps(metadata), encoding="utf-8")
    manifest_path = tmp_path / "release-bundle.sha256"
    lines = manifest_path.read_text(encoding="ascii").splitlines()
    manifest_path.write_text(
        "\n".join(
            (
                f"{integrity.sha256_file(metadata_path)}  image-metadata.json"
                if line.endswith("  image-metadata.json")
                else line
            )
            for line in lines
        )
        + "\n",
        encoding="ascii",
    )

    forged_anchor = integrity.sha256_file(manifest_path)
    with pytest.raises(
        verify_supply_chain.SupplyChainVerificationError,
        match="image metadata digest mismatch",
    ):
        verify_supply_chain.verify_bundle(
            tmp_path, expected_manifest_sha256=forged_anchor
        )


def test_release_bundle_verifier_rejects_symlinked_artifact(tmp_path: Path) -> None:
    expected = _write_release_bundle(tmp_path)
    target = tmp_path.parent / f"{tmp_path.name}-outside.tar"
    target.write_bytes((tmp_path / "image.oci.tar").read_bytes())
    (tmp_path / "image.oci.tar").unlink()
    (tmp_path / "image.oci.tar").symlink_to(target)

    with pytest.raises(
        verify_supply_chain.SupplyChainVerificationError, match="artifact is unsafe"
    ):
        verify_supply_chain.verify_bundle(tmp_path, expected_manifest_sha256=expected)


def test_release_bundle_verifier_rejects_forged_bundle_without_trusted_anchor(
    tmp_path: Path,
) -> None:
    trusted_anchor = _write_release_bundle(tmp_path)
    (tmp_path / "image.oci.tar").write_bytes(b"coherent forgery")
    metadata = json.loads((tmp_path / "image-metadata.json").read_text())
    metadata["artifacts"]["image.oci.tar"] = integrity.sha256_file(
        tmp_path / "image.oci.tar"
    )
    (tmp_path / "image-metadata.json").write_text(json.dumps(metadata))
    (tmp_path / "release-bundle.sha256").unlink()
    verify_supply_chain.create_manifest(tmp_path)

    with pytest.raises(
        verify_supply_chain.SupplyChainVerificationError, match="trust anchor mismatch"
    ):
        verify_supply_chain.verify_bundle(
            tmp_path, expected_manifest_sha256=trusted_anchor
        )


def test_release_bundle_verifier_rejects_symlinked_manifest_and_directory(
    tmp_path: Path,
) -> None:
    expected = _write_release_bundle(tmp_path)
    manifest = tmp_path / "release-bundle.sha256"
    external = tmp_path.parent / f"{tmp_path.name}-manifest"
    manifest.rename(external)
    manifest.symlink_to(external)
    with pytest.raises(
        verify_supply_chain.SupplyChainVerificationError, match="manifest is unsafe"
    ):
        verify_supply_chain.verify_bundle(tmp_path, expected_manifest_sha256=expected)

    manifest.unlink()
    external.rename(manifest)
    directory_link = tmp_path.parent / f"{tmp_path.name}-link"
    directory_link.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(
        verify_supply_chain.SupplyChainVerificationError, match="directory is unsafe"
    ):
        verify_supply_chain.verify_bundle(
            directory_link, expected_manifest_sha256=expected
        )


def test_sha256_file_streams_without_path_read_bytes(mocker, tmp_path: Path) -> None:
    artifact = tmp_path / "large.oci.tar"
    payload = b"a" * (2 * 1024 * 1024 + 17)
    artifact.write_bytes(payload)
    read_bytes = mocker.patch.object(Path, "read_bytes", side_effect=AssertionError)

    assert integrity.sha256_file(artifact) == hashlib.sha256(payload).hexdigest()
    read_bytes.assert_not_called()


def _add_tar_bytes(archive: tarfile.TarFile, name: str, payload: bytes) -> None:
    member = tarfile.TarInfo(name)
    member.size = len(payload)
    archive.addfile(member, io.BytesIO(payload))


def test_oci_identity_is_derived_from_verified_archive(tmp_path: Path) -> None:
    config = json.dumps({"rootfs": {"type": "layers", "diff_ids": []}}).encode()
    config_hex = hashlib.sha256(config).hexdigest()
    manifest = json.dumps(
        {
            "schemaVersion": 2,
            "config": {"digest": f"sha256:{config_hex}", "size": len(config)},
            "layers": [],
        }
    ).encode()
    manifest_hex = hashlib.sha256(manifest).hexdigest()
    index = json.dumps(
        {
            "schemaVersion": 2,
            "manifests": [{"digest": f"sha256:{manifest_hex}", "size": len(manifest)}],
        }
    ).encode()
    archive_path = tmp_path / "image.oci.tar"
    with tarfile.open(archive_path, "w:") as archive:
        _add_tar_bytes(archive, "index.json", index)
        _add_tar_bytes(archive, f"blobs/sha256/{manifest_hex}", manifest)
        _add_tar_bytes(archive, f"blobs/sha256/{config_hex}", config)

    assert integrity.oci_identity(archive_path) == (
        f"sha256:{manifest_hex}",
        f"sha256:{config_hex}",
    )

    tampered = json.dumps({"rootfs": {"type": "layers", "diff_ids": ["bad"]}}).encode()
    with tarfile.open(archive_path, "w:") as archive:
        _add_tar_bytes(archive, "index.json", index)
        _add_tar_bytes(archive, f"blobs/sha256/{manifest_hex}", manifest)
        _add_tar_bytes(archive, f"blobs/sha256/{config_hex}", tampered)
    with pytest.raises(integrity.IntegrityError, match="digest mismatch"):
        integrity.oci_identity(archive_path)


def _supply_chain_function(script: str, name: str) -> str:
    body = script.split(f"{name}() {{", 1)[1].split("\n}\n", 1)[0]
    return f"{name}() {{{body}\n}}\n"


def test_supply_chain_scans_only_a_freshly_fetched_private_grype_database() -> None:
    script = Path("scripts/container/supply-chain.sh").read_text(encoding="utf-8")

    assert "GRYPE_DB_AUTO_UPDATE=true" not in script
    assert 'readonly grype_database_directory="$tool_directory/grype-db"' in script
    assert script.index('tool_directory="$(mktemp -d)"') < script.index(
        "readonly grype_database_directory"
    )
    assert 'rm -rf -- "$tool_directory"' in script
    scan = _supply_chain_function(script, "scan_vulnerabilities")
    assert (
        'GRYPE_DB_AUTO_UPDATE=false GRYPE_DB_CACHE_DIR="$grype_database_directory"'
        in scan
    )
    update_call = script.index("\nupdate_grype_database\n")
    assert script.index('install_tool grype "$grype_version"') < update_call
    scans = [
        index
        for index in range(len(script))
        if script.startswith('scan_vulnerabilities "sbom:', index)
    ]
    assert len(scans) == 2
    assert all(update_call < index for index in scans)
    assert '"$tool_directory/grype" "sbom:' not in script


@pytest.mark.parametrize(
    ("failures", "expected_code", "expected_delays"),
    [(0, 0, []), (2, 0, ["5", "15"]), (4, 1, ["5", "15", "45"])],
)
def test_supply_chain_retries_only_the_grype_database_download(
    tmp_path: Path, failures: int, expected_code: int, expected_delays: list[str]
) -> None:
    script = Path("scripts/container/supply-chain.sh").read_text(encoding="utf-8")
    delays_line = next(
        line
        for line in script.splitlines()
        if line.startswith("readonly grype_database_retry_delays_seconds=")
    )
    update = _supply_chain_function(script, "update_grype_database")
    tool_directory = tmp_path / "tools"
    tool_directory.mkdir()
    calls = tmp_path / "grype.log"
    sleeps = tmp_path / "sleep.log"
    grype = tool_directory / "grype"
    grype.write_text(
        "#!/usr/bin/env bash\n"
        'printf "%s %s\\n" "$GRYPE_DB_CACHE_DIR" "$*" >>"$FAKE_CALLS"\n'
        'if [[ "$2" == update ]]; then\n'
        '  count="$(grep -c " db update$" "$FAKE_CALLS")"\n'
        "  (( count > FAKE_FAILURES ))\n"
        "fi\n",
        encoding="utf-8",
    )
    grype.chmod(0o755)
    result = subprocess.run(
        [
            "bash",
            "-c",
            "set -euo pipefail\n"
            'tool_directory="$1"\n'
            'readonly grype_database_directory="$tool_directory/grype-db"\n'
            f"{delays_line}\n"
            'sleep() { printf "%s\\n" "$1" >>"$FAKE_SLEEPS"; }\n'
            f"{update}"
            "update_grype_database",
            "bash",
            str(tool_directory),
        ],
        check=False,
        capture_output=True,
        text=True,
        env=os.environ
        | {
            "FAKE_CALLS": str(calls),
            "FAKE_FAILURES": str(failures),
            "FAKE_SLEEPS": str(sleeps),
        },
    )

    assert result.returncode == expected_code
    lines = calls.read_text(encoding="utf-8").splitlines()
    database = f"{tool_directory}/grype-db"
    attempts = min(failures + 1, 4)
    assert lines.count(f"{database} db update") == attempts
    assert (f"{database} db status" in lines) is (expected_code == 0)
    recorded = sleeps.read_text(encoding="utf-8").split() if sleeps.exists() else []
    assert recorded == expected_delays
    if expected_code:
        assert "Grype database update failed after 4 attempts." in result.stderr


def test_document_engine_font_downloads_retry_before_checksum_verification() -> None:
    installer = Path("toolchain/document-engines/fonts/install-fonts.sh").read_text(
        encoding="utf-8"
    )
    fetch = installer.split("fetch() {", 1)[1].split("\n}\n", 1)[0]

    assert (
        "--connect-timeout 20 --max-time 120 --retry 8 --retry-max-time 600 \\\n"
        "        --retry-all-errors" in fetch
    )
    assert "--retry-delay" not in fetch
    assert fetch.index("curl --fail") < fetch.index("sha256sum --check --strict")


def _image_optimizer_predicate() -> str:
    script = Path("web/scripts/run-rootless-smoke.sh").read_text(encoding="utf-8")
    block = script[script.index('optimizer="$(find /opt/markweave-web') :]
    block = block[: block.index("-print -quit")]
    predicate = block.splitlines()[1].strip()
    assert predicate.startswith("\\(")
    assert predicate.endswith("\\) \\")
    return predicate.removesuffix(" \\")


@pytest.mark.parametrize(
    "package",
    [
        "node_modules/.pnpm/@img+colour@1.1.0",
        "node_modules/.pnpm/@img+sharp-linux-x64@0.35.0",
        "node_modules/.pnpm/@img+sharp-libvips-linux-x64@1.3.0",
        "node_modules/@img",
        "node_modules/.pnpm/sharp@0.35.0/node_modules/sharp",
        "lib/sharp-linux-x64.node",
        "lib/libvips-cpp.so.8.17.0",
    ],
)
def test_rootless_smoke_rejects_every_image_optimizer_package(
    tmp_path: Path, package: str
) -> None:
    tree = tmp_path / "web"
    (tree / "node_modules/.pnpm/next@16.5.0/node_modules/next").mkdir(parents=True)
    (tree / "node_modules/.pnpm/imagesloaded@5.0.0").mkdir(parents=True)
    (tree / package).mkdir(parents=True)
    command = f'find "$1" {_image_optimizer_predicate()} -print'
    result = subprocess.run(
        ["sh", "-c", command, "sh", str(tree)],
        capture_output=True,
        check=True,
        text=True,
    )
    assert result.stdout.splitlines() == [str(tree / package)]
