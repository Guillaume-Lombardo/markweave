"""Drive the MCP command in the rootless final image over stdio."""

from __future__ import annotations

import argparse
import io
import os
import subprocess
from hashlib import sha256
from pathlib import PurePosixPath
from uuid import uuid4
from zipfile import ZipFile

import anyio
from mcp import ClientSession, StdioServerParameters, stdio_client

from markweave.version import VERSION
from tests.e2e.service_workflow import ServiceClient, decode_object, expect
from tests.e2e.test_flexible_conversion_limits import _ARCHIVE_WARNINGS, _archive
from tests.golden.html_odt import assert_self_contained_html, odt_parts

_CLI = "/opt/md-converter/venv/bin/markweave"


def _exec(container: str, *command: str, data: bytes | None = None) -> bytes:
    return subprocess.run(
        ["podman", "exec", "--interactive", container, *command],
        input=data,
        stdout=subprocess.PIPE,
        check=True,
        timeout=30,
    ).stdout


async def _exercise(container: str, root: PurePosixPath, credential: str) -> None:
    documents = root / "documents"
    env = {
        key: os.environ[key]
        for key in ("XDG_RUNTIME_DIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME")
        if key in os.environ
    }
    parameters = StdioServerParameters(
        command="podman",
        args=[
            "exec",
            "--interactive",
            "--env",
            "MARKWEAVE_API_TOKEN",
            "--env",
            f"XDG_STATE_HOME={root}/state",
            "--workdir",
            str(documents),
            container,
            _CLI,
            "mcp",
        ],
        env={**env, "MARKWEAVE_API_TOKEN": credential},
    )
    async with (
        stdio_client(parameters) as (read, write),
        ClientSession(read, write, read_timeout_seconds=150) as client,
    ):
        identity = await client.initialize()
        assert identity.server_info.version == VERSION
        tools = {tool.name for tool in (await client.list_tools()).tools}
        assert tools == {
            "list_templates",
            "get_conversion_options",
            "convert_markdown",
            "get_job_status",
            "download_job_result",
            "cancel_job",
        }
        assert not (await client.call_tool("list_templates")).is_error
        denied = await client.call_tool("get_job_status", {"job_id": str(uuid4())})
        assert denied.is_error
        blocked = await client.call_tool(
            "convert_markdown", {"input_path": "escape.zip"}
        )
        assert blocked.is_error and "source_unsafe" in str(blocked.content)

        source = {"input_path": "report.zip"}
        unconfirmed = await client.call_tool("convert_markdown", source)
        assert unconfirmed.is_error
        assert "archive_size_confirmation_required" in str(unconfirmed.content)
        result = await client.call_tool(
            "convert_markdown", {**source, "allow_large_archive": True}
        )
        assert not result.is_error, result.content
        job = result.structured_content
        assert job is not None and job["state"] == "succeeded", job
        assert job["warnings"] == _ARCHIVE_WARNINGS, job["warnings"]
        await _check_download(client, job["id"], container, documents)
        for output, validate in (
            ("html", assert_self_contained_html),
            ("odt", odt_parts),
        ):
            reply = await client.call_tool(
                "convert_markdown", {"markdown": "# Final image", "output": output}
            )
            assert not reply.is_error, reply.content
            job = reply.structured_content
            assert job is not None and job["output"] == output, job
            assert job["state"] == "succeeded", job
            content = await _download(
                client, job["id"], container, documents, f"result.{output}"
            )
            validate(content)


async def _check_download(
    client: ClientSession, job_id: str, container: str, documents: PurePosixPath
) -> None:
    escaped = await client.call_tool(
        "download_job_result", {"job_id": job_id, "output_path": "../outside.docx"}
    )
    assert escaped.is_error
    for path, error in (
        (".hidden.docx", "path_hidden"),
        ("report.pdf", "result_type_mismatch"),
        ("authorized_keys", "output_path must end in"),
    ):
        blocked = await client.call_tool(
            "download_job_result",
            {"job_id": job_id, "output_path": path, "overwrite": True},
        )
        assert blocked.is_error and error in str(blocked.content)
    args = {"job_id": job_id, "output_path": "result.docx"}
    data = await _download(client, job_id, container, documents, "result.docx")
    with ZipFile(io.BytesIO(data)) as docx:
        assert "word/document.xml" in docx.namelist()
    assert (await client.call_tool("download_job_result", args)).is_error
    assert not (
        await client.call_tool("download_job_result", {**args, "overwrite": True})
    ).is_error


async def _download(
    client: ClientSession,
    job_id: str,
    container: str,
    documents: PurePosixPath,
    filename: str,
) -> bytes:
    args = {"job_id": job_id, "output_path": filename}
    written = await client.call_tool("download_job_result", args)
    assert not written.is_error, written.content
    path = str(documents / filename)
    data = _exec(container, "cat", path)
    assert written.structured_content == {
        "path": path,
        "size": len(data),
        "sha256": sha256(data).hexdigest(),
    }
    return data


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--container", required=True)
    parser.add_argument("--base-url", required=True)
    options = parser.parse_args()
    root = PurePosixPath(_exec(options.container, "mktemp", "-d").decode().strip())
    api = ServiceClient(options.base_url)
    try:
        _exec(options.container, "mkdir", str(root / "documents"))
        _exec(
            options.container,
            "tee",
            str(root / "documents/report.zip"),
            data=_archive(),
        )
        _exec(
            options.container,
            "ln",
            "-s",
            str(root / "documents/report.zip"),
            str(root / "documents/escape.zip"),
        )
        _exec(
            options.container,
            "env",
            f"XDG_STATE_HOME={root}/state",
            _CLI,
            "profile",
            "set",
            "--url",
            "http://127.0.0.1:8080",
        )
        api.login("e2e-admin", "e2e-admin-password")
        response = api.request(
            "POST",
            "/api/v1/tokens",
            body=b'{"name":"mcp-final-image","scopes":["conversions","templates:read"]}',
            content_type="application/json",
            mutate=True,
        )
        expect(response, 201, "issue scoped token for MCP")
        token = decode_object(response, "read the scoped token")
        try:
            anyio.run(_exercise, options.container, root, token["token"])
        finally:
            revoked = api.request(
                "DELETE", f"/api/v1/tokens/{token['id']}", mutate=True
            )
            expect(revoked, 204, "revoke the MCP token")
    finally:
        _exec(options.container, "rm", "-r", "--", str(root))
    print("MCP stdio final-image workflow passed.")


if __name__ == "__main__":
    main()
