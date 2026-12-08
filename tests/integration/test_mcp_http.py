"""Exercise the CLI and MCP stdio against a live Markweave HTTP service."""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
from pathlib import Path
from threading import Thread
from time import sleep

import anyio
import httpx
import pytest
import uvicorn
from mcp import ClientSession, StdioServerParameters, stdio_client

from markweave.app import create_app
from markweave.cli.profiles import ProfileStore
from markweave.cli.types import ConnectionProfile
from markweave.config import Settings
from markweave.version import VERSION
from tests.settings import template_settings

_ADMIN_PASSWORD = "admin-" + "password"


def make_settings(**profile) -> Settings:
    return Settings(
        **template_settings(),
        **profile,
        initial_admin_username="Admin",
        initial_admin_password=_ADMIN_PASSWORD,
        argon2_memory_cost=8,
        argon2_time_cost=1,
        argon2_parallelism=1,
        conversion_upload_max_bytes=1024,
        conversion_request_max_bytes=20_000,
        conversion_retry_after_seconds=1,
        job_result_retention_seconds=3600,
        malware_scanning_mode="trusted-upstream",
    )


def exercise_mcp(settings: Settings, workspace: Path) -> None:
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{listener.getsockname()[1]}"
        server = uvicorn.Server(uvicorn.Config(create_app(settings), log_level="error"))
        thread = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        thread.start()
        try:
            for _ in range(500):
                if server.started:
                    break
                sleep(0.01)
            assert server.started
            anyio.run(_exercise_mcp, url, workspace)
        finally:
            server.should_exit = True
            thread.join(timeout=10)
            assert not thread.is_alive()


async def _exercise_mcp(url: str, workspace: Path) -> None:
    state = workspace / "state"
    store = ProfileStore(state)
    token_file = workspace / "token.md"
    for extension in ("md", "MARKDOWN", "mkd"):
        (workspace / f"report.{extension}").write_text(
            "# A local file", encoding="utf-8"
        )
    with httpx.Client(base_url=url, timeout=5) as api:
        login = api.post(
            "/api/v1/login", json={"username": "admin", "password": _ADMIN_PASSWORD}
        )
        assert login.status_code == 200
        csrf = {
            "X-CSRF-Token": login.json()["csrf_token"],
            "Cookie": f"md_converter_session={login.cookies['md_converter_session']}",
        }

        def issue(scopes):
            response = api.post(
                "/api/v1/tokens",
                json={"name": "mcp-test", "scopes": scopes},
                headers=csrf,
            )
            assert response.status_code == 201
            return response.json()

        read_token = issue(["templates:write"])
        conversion_token = issue(["conversions"])
        admin_token = issue(["admin"])
        store.save(
            ConnectionProfile("mcp", url, None, None, api_token=admin_token["token"])
        )
        token_file.touch(mode=0o600)
        token_file.write_text(conversion_token["token"], encoding="ascii")
        parameters = StdioServerParameters(
            command=str(Path(sys.executable).with_name("markweave")),
            args=[
                "--token-file",
                str(token_file),
                "mcp",
                "--profile",
                "mcp",
                "--allow-dir",
                str(workspace),
            ],
            env={
                "XDG_STATE_HOME": str(state),
                "MARKWEAVE_API_TOKEN": read_token["token"],
            },
            cwd=workspace,
        )

        async with (
            stdio_client(parameters) as (read, write),
            ClientSession(read, write) as mcp,
        ):
            identity = await mcp.initialize()
            assert identity.server_info.name == "Markweave"
            assert identity.server_info.version == VERSION
            assert [tool.name for tool in (await mcp.list_tools()).tools] == [
                "list_templates"
            ]
            templates = await mcp.call_tool("list_templates")
            assert not templates.is_error

        parameters.env = {"XDG_STATE_HOME": str(state)}
        await _exercise_conversions(parameters, api, csrf, conversion_token["id"])

        parameters.args = ["mcp", "--profile", "mcp"]
        async with (
            stdio_client(parameters) as (read, write),
            ClientSession(read, write) as mcp,
        ):
            await mcp.initialize()
            assert not (await mcp.list_tools()).tools


async def _exercise_conversions(
    parameters: StdioServerParameters,
    api: httpx.Client,
    csrf: dict[str, str],
    token_id: str,
) -> None:
    protocol_errors = []

    async def record_protocol_error(message):
        if isinstance(message, Exception):
            protocol_errors.append(message)

    async with (
        stdio_client(parameters) as (read, write),
        ClientSession(read, write, message_handler=record_protocol_error) as mcp,
    ):
        await mcp.initialize()
        tools = {tool.name for tool in (await mcp.list_tools()).tools}
        assert tools == {
            "get_conversion_options",
            "convert_markdown",
            "get_job_status",
            "download_job_result",
            "cancel_job",
        }
        options = (await mcp.call_tool("get_conversion_options")).structured_content
        assert options is not None
        assert options["conversion_upload_max_bytes"] == 1024
        forbidden = await mcp.call_tool(
            "convert_markdown", {"input_path": "../token.md"}
        )
        assert forbidden.is_error
        await _exercise_source_inputs(mcp)
        oversize = {"markdown": "# Report\n\n" + "x" * 2048, "wait": False}
        rejected = await mcp.call_tool("convert_markdown", oversize)
        assert rejected.is_error and "archive_size_confirmation_required" in str(
            rejected.content
        )
        accepted = await mcp.call_tool(
            "convert_markdown", {**oversize, "allow_large_archive": True}
        )
        assert not accepted.is_error
        job = accepted.structured_content
        assert job is not None and job["state"] == "queued"
        job_args = {"job_id": job["id"]}
        status = await mcp.call_tool("get_job_status", job_args)
        assert (
            status.structured_content is not None
            and status.structured_content["state"] == "queued"
        )
        not_ready = await mcp.call_tool(
            "download_job_result", {**job_args, "output_path": "result.docx"}
        )
        assert not_ready.is_error
        cancelled = await mcp.call_tool("cancel_job", job_args)
        assert (
            cancelled.structured_content is not None
            and cancelled.structured_content["state"] == "cancelled"
        )
        assert api.delete(f"/api/v1/tokens/{token_id}", headers=csrf).status_code == 204
        revoked = await mcp.call_tool("get_job_status", job_args)
        assert revoked.is_error and "invalid_api_token" in str(revoked.content)
        assert not protocol_errors


async def _exercise_source_inputs(mcp: ClientSession) -> None:
    protected = await mcp.call_tool("convert_markdown", {"input_path": "token.md"})
    assert protected.is_error and "path_protected" in str(protected.content)
    for source in (
        {"markdown": "null"},
        {"markdown": "{}"},
        {"markdown": "[]"},
        *(
            {"input_path": f"report.{extension}"}
            for extension in ("md", "MARKDOWN", "mkd")
        ),
    ):
        accepted = await mcp.call_tool("convert_markdown", {**source, "wait": False})
        assert not accepted.is_error, accepted.content
        job = accepted.structured_content
        assert job is not None
        assert not (await mcp.call_tool("cancel_job", {"job_id": job["id"]})).is_error
    excessive_wait = await mcp.call_tool(
        "convert_markdown", {"markdown": "hello", "timeout_seconds": 301}
    )
    assert excessive_wait.is_error


@pytest.mark.integration
@pytest.mark.light_coverage
def test_mcp_standalone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MARKWEAVE_API_TOKEN", raising=False)
    exercise_mcp(
        make_settings(
            storage_profile="standalone", standalone_data_directory=tmp_path / "data"
        ),
        tmp_path,
    )


# Run the real CLI entry point with a controlled password-database home, so the
# result does not depend on the runner's account entry. The launcher can also
# remove its working directory before the command starts.
_LAUNCHER = """
import os
import pwd
import sys

from markweave.cli.main import main

account_home, deleted_cwd, *arguments = sys.argv[1:]
if account_home:
    entry = pwd.struct_passwd(
        ("markweave", "x", os.getuid(), os.getgid(), "", account_home, "/bin/sh")
    )
    pwd.getpwuid = lambda uid: entry
if deleted_cwd:
    os.chdir(deleted_cwd)
    os.rmdir(deleted_cwd)
raise SystemExit(main(["--json", "mcp", *arguments]))
"""


def _start_mcp(
    cwd: Path,
    state: Path,
    home: str,
    *arguments: str,
    account_home: Path | None = None,
    deleted_cwd: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    # No service listens on the profile URL: the root check runs before whoami.
    ProfileStore(state).save(ConnectionProfile("default", "http://127.0.0.1:9"))
    return subprocess.run(
        (
            sys.executable,
            "-I",
            "-c",
            _LAUNCHER,
            str(account_home or ""),
            str(deleted_cwd or ""),
            *arguments,
        ),
        cwd=cwd,
        env={
            "PATH": os.environ.get("PATH", ""),
            "HOME": home,
            "XDG_STATE_HOME": str(state),
            "MARKWEAVE_API_TOKEN": f"mwk_{'0' * 32}_{'x' * 43}",
        },
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=False,
        text=True,
        timeout=60,
    )


@pytest.mark.integration
@pytest.mark.parametrize("home", ["", "relative", "/nonexistent-markweave-home"])
@pytest.mark.parametrize("location", ["home", "parent"])
def test_mcp_start_refuses_the_account_home_from_the_password_database(
    tmp_path: Path, home: str, location: str
) -> None:
    account_home = tmp_path / "accounts" / "private-account"
    account_home.mkdir(parents=True)
    cwd = account_home if location == "home" else account_home.parent
    result = _start_mcp(cwd, tmp_path / "state", home, account_home=account_home)
    assert result.returncode == 1
    assert result.stdout == ""
    assert json.loads(result.stderr)["error"]["code"] == "allow_dir_required"
    assert "Traceback" not in result.stderr
    assert "private-account" not in result.stderr


@pytest.mark.integration
def test_mcp_start_from_a_deleted_directory_does_not_ask_for_allow_dir(
    tmp_path: Path,
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    deleted = tmp_path / "deleted"
    deleted.mkdir()
    result = _start_mcp(
        tmp_path,
        tmp_path / "state",
        str(tmp_path / "home"),
        "--allow-dir",
        str(project),
        deleted_cwd=deleted,
    )
    assert result.returncode == 1
    assert result.stdout == ""
    error = json.loads(result.stderr)["error"]
    assert error["code"] == "working_directory_unavailable"
    assert "--allow-dir" not in error["message"]
    assert "Traceback" not in result.stderr


@pytest.mark.integration
def test_mcp_start_refuses_home_root_and_symlinked_home(tmp_path: Path) -> None:
    real = tmp_path / "data" / "user"
    real.mkdir(parents=True)
    link = tmp_path / "user"
    link.symlink_to(real, target_is_directory=True)
    for cwd in (Path("/"), real, real.parent):
        result = _start_mcp(
            cwd, tmp_path / "state", str(link), account_home=tmp_path / "account"
        )
        assert result.returncode == 1, cwd
        assert json.loads(result.stderr)["error"]["code"] == "allow_dir_required"
        assert str(real) not in result.stderr
