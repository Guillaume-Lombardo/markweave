"""Tool registration, local file boundaries, and conversion behavior."""

from __future__ import annotations

import builtins
import inspect
import io
import os
from hashlib import sha256
from http.client import BadStatusLine
from pathlib import Path
from uuid import uuid4

import anyio
import pytest
from mcp.server.mcpserver.exceptions import ToolError

from markweave.cli.commands.conversion_http import (
    ConversionHttpClient,
    ConversionHttpResponse,
)
from markweave.cli.errors import CliError
from markweave.cli.main import build_parser, main
from markweave.cli.profiles import ProfileStore
from markweave.cli.types import ConnectionProfile
from markweave.mcp.files import ToolFiles
from markweave.mcp.limits import DEFAULT_DOWNLOAD_MAX_BYTES
from markweave.mcp.server import ConversionTools, build_server, serve
from markweave.version import VERSION

pytestmark = pytest.mark.unit
CONVERSION_TOOLS = {
    "get_conversion_options",
    "convert_markdown",
    "get_job_status",
    "download_job_result",
    "cancel_job",
}
_TEST_API_TOKEN = f"mwk_{uuid4().hex}_{'x' * 43}"
_URL = "http://127.0.0.1:8080"


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    folder = tmp_path / "workspace"
    folder.mkdir()
    monkeypatch.chdir(folder)
    return folder


@pytest.fixture
def client():
    return ConversionHttpClient(
        ConnectionProfile("default", _URL, None, None, api_token=_TEST_API_TOKEN),
        timeout=1,
    )


@pytest.mark.parametrize(
    ("scopes", "expected"),
    [
        ({"admin", "webhooks", "templates:write"}, set()),
        ({"templates:read"}, {"list_templates"}),
        ({"conversions"}, CONVERSION_TOOLS),
        ({"conversions", "templates:read"}, CONVERSION_TOOLS | {"list_templates"}),
    ],
)
def test_tool_registration_uses_only_effective_scopes(
    client, workspace, scopes, expected
):
    with ToolFiles(()) as files:
        server = build_server(client, files, scopes)
        assert {tool.name for tool in anyio.run(server.list_tools)} == expected


@pytest.mark.parametrize(
    "filename", ["../outside.md", "/outside.md", "sub/../report.md", "", "a\0b"]
)
def test_confined_paths_reject_escapes(workspace, filename):
    with ToolFiles(()) as files, pytest.raises(CliError):
        files.read(filename, 8)


def test_allowed_directory_replaces_cwd_and_accepts_absolute_paths(workspace, tmp_path):
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    source = allowed / "source.md"
    source.write_bytes(b"markdown")
    (workspace / "source.md").write_bytes(b"private")
    with ToolFiles((allowed,)) as files:
        assert files.read(str(source), 8) == b"markdown"
        with pytest.raises(CliError, match="upload limit"):
            files.read(str(source), 7)
        with pytest.raises(CliError, match="allowed directory"):
            files.read("source.md", 8)


def test_credentials_and_process_files_are_excluded_from_granted_paths(workspace):
    profile_directory = workspace / "profiles"
    profile_directory.mkdir()
    credential = workspace / "secret"
    credential.write_bytes(b"private")
    token_file = workspace / "token"
    token_file.symlink_to(credential)
    with ToolFiles((), protected_paths=(token_file, profile_directory)) as files:
        for path in ("secret", "token", "profiles/example.json", "/proc/self/environ"):
            with pytest.raises(CliError, match="credential or process files"):
                files.open_parent(path)

    double_slash_root = Path(f"/{workspace}")
    with (
        ToolFiles((double_slash_root,), protected_paths=(credential,)) as files,
        pytest.raises(CliError, match="credential or process files"),
    ):
        files.open_parent(f"/{credential}")


def test_protected_identity_blocks_alternate_directory_and_file_names(
    workspace, client, mocker
):
    profile_directory = workspace / "profiles"
    profile_directory.mkdir()
    credential = workspace / "token"
    credential.write_bytes(b"private")
    open_http = mocker.patch.object(client, "_open")

    async def exercise():
        with ToolFiles((), protected_paths=(credential, profile_directory)) as files:
            # Renaming keeps the inode, like opening an existing path by an
            # alternate spelling on a case-insensitive filesystem.
            credential.rename(workspace / "renamed-token.docx")
            profile_directory.rename(workspace / "renamed-profiles")
            with pytest.raises(CliError, match="credential or process files"):
                files.read("renamed-token.docx", 100)
            tools = ConversionTools(client, files)
            for path in ("renamed-token.docx", "renamed-profiles/result.docx"):
                with pytest.raises(ToolError, match="path_protected"):
                    await tools.download_job_result(uuid4(), path, overwrite=True)
            open_http.assert_not_called()

    anyio.run(exercise)


def test_refuse_symlink_components_and_special_or_hardlinked_inputs(
    workspace, tmp_path
):
    outside = tmp_path / "outside.md"
    outside.write_bytes(b"outside")
    (workspace / "link.md").symlink_to(outside)
    (workspace / "dirlink").symlink_to(tmp_path, target_is_directory=True)
    (workspace / "sub").mkdir()
    os.mkfifo(workspace / "pipe.md")
    (workspace / "hard.md").hardlink_to(outside)
    with ToolFiles(()) as files:
        for path in ("link.md", "dirlink/outside.md", "hard.md", "pipe.md", "sub"):
            with pytest.raises(CliError, match="safely"):
                files.read(path, 8)
    with (
        pytest.raises(CliError, match="allowed directory"),
        ToolFiles((workspace / "dirlink",)),
    ):
        pytest.fail("A symlink cannot be an allowed directory")


@pytest.mark.parametrize("location", ["/", "home", "parent"])
def test_implicit_broad_grants_require_explicit_directory(
    tmp_path, monkeypatch, location
):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    directory = {"/": Path("/"), "home": home, "parent": tmp_path}[location]
    monkeypatch.chdir(directory)
    with pytest.raises(CliError, match="Pass --allow-dir <project dir>"), ToolFiles(()):
        pytest.fail("A broad root must be selected explicitly")
    with ToolFiles((directory,)):
        pass


def test_hidden_paths_are_blocked_below_each_grant(workspace):
    hidden = workspace / ".explicit"
    hidden.mkdir()
    (hidden / "report.md").write_bytes(b"report")
    with ToolFiles(()) as files:
        for path in (".secret.md", ".explicit/report.md", "sub/.report.docx"):
            with pytest.raises(CliError, match="path_hidden"):
                files.open_parent(path)
    with ToolFiles((hidden,)) as files:
        assert files.read(".explicit/report.md", 8) == b"report"


def test_implicit_home_alias_is_rejected_by_directory_identity(
    workspace, monkeypatch, mocker
):
    home = workspace.with_name("WORKSPACE")
    monkeypatch.setenv("HOME", str(home))
    samefile = mocker.patch.object(Path, "samefile", autospec=True, return_value=True)
    with pytest.raises(CliError, match="allow_dir_required"), ToolFiles(()):
        pytest.fail("A home directory alias must be selected explicitly")
    samefile.assert_called_once_with(workspace, home)


def _account_home(mocker, home):
    entry = mocker.Mock(pw_dir=str(home))
    return mocker.patch("pwd.getpwuid", return_value=entry)


@pytest.mark.parametrize("location", ["home", "parent", "/"])
def test_account_home_from_password_database_is_a_broad_root(
    tmp_path, monkeypatch, mocker, location
):
    account = tmp_path / "account"
    account.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.setenv("HOME", str(elsewhere))
    getpwuid = _account_home(mocker, account)
    directory = {"/": Path("/"), "home": account, "parent": tmp_path}[location]
    monkeypatch.chdir(directory)
    with pytest.raises(CliError, match="allow_dir_required"), ToolFiles(()):
        pytest.fail("The password database home must be selected explicitly")
    getpwuid.assert_called_with(os.getuid())


@pytest.mark.parametrize("value", [None, ""])
def test_unset_or_empty_home_is_ignored(
    workspace, tmp_path, monkeypatch, mocker, value
):
    if value is None:
        monkeypatch.delenv("HOME", raising=False)
    else:
        monkeypatch.setenv("HOME", value)
    account = tmp_path / "account"
    _account_home(mocker, account)
    # An empty HOME must not resolve to the working directory.
    with ToolFiles(()) as files:
        assert set(files.roots) == {workspace}
    monkeypatch.chdir(account.parent)
    with pytest.raises(CliError, match="too broad"), ToolFiles(()):
        pytest.fail("The password database home still applies")


@pytest.mark.parametrize("account", ["", None])
def test_missing_account_home_falls_back_to_home(
    workspace, tmp_path, monkeypatch, mocker, account
):
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    if account is None:
        mocker.patch("pwd.getpwuid", side_effect=KeyError("uid"))
    else:
        _account_home(mocker, account)
    with ToolFiles(()) as files:
        assert set(files.roots) == {workspace}
    monkeypatch.chdir(tmp_path)
    with pytest.raises(CliError, match="too broad"), ToolFiles(()):
        pytest.fail("HOME still applies")


@pytest.mark.parametrize(
    ("home", "account"),
    [
        ("", None),
        (None, None),
        ("", ""),
        ("relative/home", "/account"),
        (".", "/account"),
        ("/home", "relative"),
    ],
)
def test_unknown_or_relative_home_fails_closed(
    workspace, monkeypatch, mocker, home, account
):
    if home is None:
        monkeypatch.delenv("HOME", raising=False)
    else:
        monkeypatch.setenv("HOME", home)
    if account is None:
        mocker.patch("pwd.getpwuid", side_effect=KeyError("uid"))
    else:
        _account_home(mocker, account)
    for directory in (Path("/"), workspace):
        monkeypatch.chdir(directory)
        with pytest.raises(CliError, match="could not be checked"), ToolFiles(()):
            pytest.fail("An implicit grant needs a known absolute home")
    with ToolFiles((workspace,)) as files:
        assert set(files.roots) == {workspace}


@pytest.mark.parametrize("parent", ["/dev/null", "file"])
@pytest.mark.parametrize("suffix", ["/../home", "/.", "/"])
def test_home_below_a_non_directory_fails_closed(
    tmp_path, monkeypatch, mocker, parent, suffix
):
    blocker = tmp_path / "file"
    blocker.write_bytes(b"")
    base = "/dev/null" if parent == "/dev/null" else str(blocker)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", f"{base}{suffix}")
    _account_home(mocker, tmp_path / "account")
    with pytest.raises(CliError, match="could not be checked"), ToolFiles(()):
        pytest.fail("A home that cannot be resolved must not be skipped")


def test_symlinked_home_is_checked_by_target(tmp_path, monkeypatch, mocker):
    real = tmp_path / "data" / "user"
    real.mkdir(parents=True)
    links = tmp_path / "homes"
    links.mkdir()
    (links / "user").symlink_to(real, target_is_directory=True)
    monkeypatch.setenv("HOME", str(links / "user"))
    _account_home(mocker, tmp_path / "missing")
    for directory in (real, real.parent):
        monkeypatch.chdir(directory)
        with pytest.raises(CliError, match="allow_dir_required"), ToolFiles(()):
            pytest.fail("A symlinked home must be selected explicitly")
    # Grants never traverse the symlink itself, so its parent is not broad.
    monkeypatch.chdir(links)
    with ToolFiles(()) as files, pytest.raises(CliError, match="safely"):
        files.read("user/report.md", 8)


def test_explicit_relative_grant_is_allowed_from_a_broad_directory(
    tmp_path, monkeypatch
):
    project = tmp_path / "project"
    project.mkdir()
    (project / "report.md").write_bytes(b"report")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    with ToolFiles((Path("project"),)) as files:
        assert set(files.roots) == {project}
        assert files.read("project/report.md", 8) == b"report"
        with pytest.raises(CliError, match="allowed directory"):
            files.open_parent("other.md")


@pytest.mark.parametrize(
    ("target", "error"),
    [
        ("pathlib.Path.samefile", PermissionError(13, "denied", "/secret/home")),
        ("os.path.realpath", OSError(40, "loop", "/secret/home")),
    ],
)
def test_root_check_failures_return_a_stable_content_free_error(
    tmp_path, monkeypatch, mocker, target, error
):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    monkeypatch.chdir(workspace)
    monkeypatch.setenv("HOME", "/secret/home")
    _account_home(mocker, "/secret/home")
    mocker.patch(target, side_effect=error)
    with pytest.raises(CliError) as caught, ToolFiles(()):
        pytest.fail("A failed root check must refuse the implicit grant")
    assert caught.value.code == "allow_dir_required"
    assert "secret" not in caught.value.message
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__


@pytest.mark.parametrize(
    ("allow_dirs", "code"),
    [
        ((), "allow_dir_required"),
        ((Path("/srv/project"),), "working_directory_unavailable"),
    ],
)
def test_unreadable_working_directory_returns_a_stable_error(mocker, allow_dirs, code):
    mocker.patch.object(
        Path, "cwd", side_effect=FileNotFoundError(2, "gone", "/secret/cwd")
    )
    with pytest.raises(CliError) as caught:
        ToolFiles(allow_dirs)
    assert caught.value.code == code
    assert "secret" not in caught.value.message
    assert caught.value.__suppress_context__


def test_deleted_working_directory_with_explicit_grant_does_not_ask_for_it(
    tmp_path, monkeypatch, capsys, mocker
):
    project = tmp_path / "project"
    project.mkdir()
    deleted = tmp_path / "deleted"
    deleted.mkdir()
    monkeypatch.chdir(deleted)
    deleted.rmdir()
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("MARKWEAVE_API_TOKEN", _TEST_API_TOKEN)
    mocker.patch.object(
        ProfileStore, "load", return_value=ConnectionProfile("default", _URL)
    )
    request = mocker.patch.object(ConversionHttpClient, "request")
    assert main(("mcp", "--allow-dir", str(project))) == 1
    request.assert_not_called()
    error = capsys.readouterr().err
    assert "working directory could not be read" in error
    assert "--allow-dir" not in error
    assert "Traceback" not in error


def test_cli_reports_broad_root_without_traceback_or_home_path(
    tmp_path, monkeypatch, mocker, capsys
):
    account = tmp_path / "private-account"
    account.mkdir()
    monkeypatch.chdir(account)
    monkeypatch.setenv("HOME", "")
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("MARKWEAVE_API_TOKEN", _TEST_API_TOKEN)
    _account_home(mocker, account)
    mocker.patch.object(
        ProfileStore, "load", return_value=ConnectionProfile("default", _URL)
    )
    request = mocker.patch.object(ConversionHttpClient, "request")
    assert main(("mcp",)) == 1
    request.assert_not_called()
    output = capsys.readouterr()
    assert output.out == ""
    assert "working directory is too broad" in output.err
    assert "private-account" not in output.err
    assert "Traceback" not in output.err


def test_server_metadata_advertises_markweave_version(client, workspace):
    with ToolFiles(()) as files:
        assert build_server(client, files, set()).version == VERSION


def test_nonregular_input_is_rejected_before_open(workspace, mocker):
    os.mkfifo(workspace / "pipe.md")
    with ToolFiles(()) as files:
        opened = mocker.spy(os, "open")
        with pytest.raises(CliError, match="source_unsafe"):
            files.read("pipe.md", 8)
        opened.assert_not_called()


def test_input_replaced_before_open_is_rejected_before_reading(workspace, mocker):
    source = workspace / "source.md"
    source.write_bytes(b"before")
    replacement = workspace / "replacement.md"
    replacement.write_bytes(b"after")
    original_open = os.open

    def replace_before_open(name, flags, **kwargs):
        if name == source.name:
            replacement.replace(source)
        return original_open(name, flags, **kwargs)

    with ToolFiles(()) as files:
        mocker.patch.object(os, "open", side_effect=replace_before_open)
        fdopen = mocker.spy(os, "fdopen")
        with pytest.raises(CliError, match="source_unsafe"):
            files.read(source.name, 8)
        fdopen.assert_not_called()


class _Result(io.BytesIO):
    status = 200

    def __init__(
        self,
        value: bytes,
        length: int | None,
        disposition: str = 'attachment; filename="result.docx"',
    ):
        super().__init__(value)
        self.headers = {"Content-Disposition": disposition}
        if length is not None:
            self.headers["Content-Length"] = str(length)


def test_download_is_atomic_confined_and_returns_size_and_digest(
    client, workspace, mocker
):
    open_http = mocker.patch.object(
        client, "_open", side_effect=lambda *a, **k: _Result(b"docx", 4)
    )
    job = uuid4()

    async def exercise():
        with ToolFiles(()) as files:
            tools = ConversionTools(client, files)
            output = workspace / "out.docx"
            expected = {
                "path": str(output),
                "size": 4,
                "sha256": sha256(b"docx").hexdigest(),
            }
            assert await tools.download_job_result(job, "out.docx") == expected
            assert output.read_bytes() == b"docx"
            assert output.stat().st_mode & 0o777 == 0o600
            with pytest.raises(ToolError, match="download_exists"):
                await tools.download_job_result(job, "out.docx")
            assert open_http.call_count == 1
            (workspace / "link.docx").symlink_to(output)
            with pytest.raises(ToolError, match="unsafe"):
                await tools.download_job_result(job, "link.docx", overwrite=True)
            with pytest.raises(ToolError, match="allowed directory"):
                await tools.download_job_result(job, "/outside.docx", overwrite=True)
            open_http.side_effect = lambda *a, **k: _Result(b"partial", 8)
            with pytest.raises(ToolError, match="download_failed"):
                await tools.download_job_result(job, "out.docx", overwrite=True)
            assert output.read_bytes() == b"docx"
            assert not list(workspace.glob(".markweave-download-*"))
            output.write_bytes(b"old")
            open_http.side_effect = lambda *a, **k: _Result(b"docx", 4)
            assert (
                await tools.download_job_result(job, "out.docx", overwrite=True)
                == expected
            )
            assert output.read_bytes() == b"docx"

    anyio.run(exercise)


def test_document_extensions_and_download_limit(client, workspace, mocker):
    result = workspace / "existing.DOCX"
    result.write_bytes(b"keep")
    open_http = mocker.patch.object(client, "_open")
    job = uuid4()

    async def exercise():
        with ToolFiles(()) as files:
            tools = ConversionTools(client, files, max_download_bytes=4)
            with pytest.raises(ToolError, match="input_path must end"):
                await tools.convert_markdown(input_path="script.sh", wait=False)
            with pytest.raises(ToolError, match="output_path must end"):
                await tools.download_job_result(job, "authorized_keys", overwrite=True)
            open_http.assert_not_called()
            open_http.return_value = _Result(
                b"pdf", 3, 'attachment; filename="report.pdf"'
            )
            with pytest.raises(ToolError, match="result_type_mismatch"):
                await tools.download_job_result(job, result.name, overwrite=True)
            for length in (None, 5):
                open_http.return_value = _Result(b"large", length)
                with pytest.raises(ToolError, match="download_too_large"):
                    await tools.download_job_result(job, result.name, overwrite=True)
            assert result.read_bytes() == b"keep"
            assert not list(workspace.glob(".markweave-download-*"))
            open_http.return_value = _Result(
                b"docx", 4, "attachment; filename*=UTF-8''%C3%A9.docx"
            )
            updated = await tools.download_job_result(job, result.name, overwrite=True)
            assert updated["size"] == 4
            assert result.read_bytes() == b"docx"
            open_http.return_value = _Result(b"word", 4, 'attachment; filename=".docx"')
            await tools.download_job_result(job, result.name, overwrite=True)
            assert result.read_bytes() == b"word"

    anyio.run(exercise)


def _job(state, **extra):
    return {
        "id": str(uuid4()),
        "correlation_id": str(uuid4()),
        "state": state,
        "progress": 0,
        **extra,
    }


def _options(soft=4, hard=8):
    return ConversionHttpResponse(
        200,
        {
            "conversion_upload_max_bytes": soft,
            "conversion_upload_hard_max_bytes": hard,
            "resolved_template": None,
            "template_version_id": None,
            "selection_source": "pandoc_default",
        },
    )


def test_convert_checks_limits_and_forwards_confirmed_file_and_unique_key(
    client, workspace, mocker
):
    options = mocker.patch.object(client, "request", return_value=_options())
    job = _job("queued")
    submit = mocker.patch.object(
        client, "submit", return_value=ConversionHttpResponse(202, job)
    )
    (workspace / "input.zip").write_bytes(b"zip")

    async def exercise():
        with ToolFiles(()) as files:
            tools = ConversionTools(client, files)
            with pytest.raises(ToolError, match="exactly one"):
                await tools.convert_markdown()
            with pytest.raises(ToolError, match="together"):
                await tools.convert_markdown(markdown="hi", template_id=uuid4())
            with pytest.raises(ToolError, match="8-byte"):
                await tools.convert_markdown(markdown="é" * 5)
            submit.assert_not_called()
            assert await tools.convert_markdown(markdown="12345", wait=False) == job
            assert (
                await tools.convert_markdown(
                    input_path="input.zip",
                    output="pptx",
                    wait=False,
                    allow_large_archive=True,
                )
                == job
            )

    anyio.run(exercise)
    first, second = submit.call_args_list
    assert first.kwargs["idempotency_key"] != second.kwargs["idempotency_key"]
    assert first.args == (b"12345",)
    assert second.args == (b"zip",)
    assert second.kwargs["source_kind"] == "zip"
    assert second.kwargs["allow_large_archive"] is True
    assert options.call_args.args[1].endswith("template_kind=pptx")


@pytest.mark.parametrize(
    "poll_error",
    [CliError("rate_limited", "Too many requests."), BadStatusLine("invalid status")],
)
def test_wait_returns_warnings_or_last_known_job_on_timeout(
    client, workspace, mocker, poll_error
):
    job = _job("queued")
    finished = {
        **job,
        "state": "succeeded",
        "warnings": ["Image resized.", "HTML escaped."],
    }
    response = ConversionHttpResponse(202, job, {"retry-after": "1"})
    mocker.patch.object(client, "request", return_value=_options())
    mocker.patch.object(client, "submit", return_value=response)
    read = mocker.patch.object(
        client, "get_job", return_value=ConversionHttpResponse(200, finished)
    )

    async def exercise():
        with ToolFiles(()) as files:
            tools = ConversionTools(client, files)
            assert await tools.convert_markdown(
                markdown="ok", timeout_seconds=0.01
            ) == {
                **job,
                "wait_timed_out": True,
            }
            read.assert_not_called()
            assert await tools.convert_markdown(markdown="ok") == finished
            assert await tools.get_job_status(uuid4()) == finished
            read.side_effect = poll_error
            with pytest.raises(ToolError, match=f"Job {job['id']} was submitted"):
                await tools.convert_markdown(markdown="ok")

    anyio.run(exercise)


def test_job_and_template_api_errors_remain_actionable_and_redacted(
    client, workspace, mocker
):
    mocker.patch.object(
        client, "request", return_value=ConversionHttpResponse(200, {"items": []})
    )
    mocker.patch.object(
        client,
        "cancel_job",
        return_value=ConversionHttpResponse(
            404,
            {"error": {"code": "JOB_NOT_FOUND", "message": _TEST_API_TOKEN}},
        ),
    )

    async def exercise():
        with ToolFiles(()) as files:
            tools = ConversionTools(client, files)
            assert await tools.list_templates(offset=2, limit=1) == {"items": []}
            with pytest.raises(ToolError, match=r"job_not_found: \[redacted\]"):
                await tools.cancel_job(uuid4())

    anyio.run(exercise)
    client.request.assert_called_once_with("GET", "/api/v1/templates?offset=2&limit=1")


@pytest.mark.parametrize(
    "identity",
    [
        {"authentication": "session", "scopes": []},
        {"authentication": "token"},
        {"authentication": "token", "scopes": [1]},
    ],
)
def test_startup_rejects_non_token_or_malformed_identity(identity, workspace, mocker):
    mocker.patch.object(
        ConversionHttpClient,
        "request",
        return_value=ConversionHttpResponse(200, identity),
    )
    with pytest.raises(CliError, match="token identity"):
        serve(
            ConnectionProfile("default", _URL, None, None, api_token=_TEST_API_TOKEN),
            (),
            None,
        )


def test_cli_has_no_cookie_fallback(monkeypatch, tmp_path, capsys, mocker):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    monkeypatch.delenv("MARKWEAVE_API_TOKEN", raising=False)
    mocker.patch.object(
        ProfileStore,
        "load",
        return_value=ConnectionProfile("default", _URL, "session", "csrf"),
    )
    serve_mock = mocker.patch("markweave.mcp.server.serve")
    assert main(("mcp",)) == 1
    serve_mock.assert_not_called()
    output = capsys.readouterr()
    assert output.out == ""
    assert "requires an API token" in output.err


def test_cli_starts_stdio_with_authorized_tools(monkeypatch, workspace, mocker):
    monkeypatch.setenv("XDG_STATE_HOME", str(workspace))
    monkeypatch.setenv("MARKWEAVE_API_TOKEN", _TEST_API_TOKEN)
    mocker.patch.object(
        ProfileStore, "load", return_value=ConnectionProfile("default", _URL)
    )
    request = mocker.patch.object(
        ConversionHttpClient,
        "request",
        return_value=ConversionHttpResponse(
            200, {"authentication": "token", "scopes": ["conversions"]}
        ),
    )
    run = mocker.patch("markweave.mcp.server.MCPServer.run")
    assert main(("mcp",)) == 0
    request.assert_called_once_with("GET", "/api/v1/whoami")
    run.assert_called_once_with("stdio")


def test_base_install_reports_missing_extra(mocker, capsys):
    original = builtins.__import__

    def skip_optional_import(name, *args, **kwargs):
        if name == "markweave.mcp.server":
            raise ModuleNotFoundError(name="mcp")
        return original(name, *args, **kwargs)

    mocker.patch.object(builtins, "__import__", side_effect=skip_optional_import)
    assert main(("mcp",)) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert "Install markweave[mcp]" in output.err


def test_download_limit_default_is_shared_by_the_cli_and_server():
    assert DEFAULT_DOWNLOAD_MAX_BYTES == 256 * 1024 * 1024
    options = build_parser().parse_args(("mcp",))
    assert options.max_download_bytes == DEFAULT_DOWNLOAD_MAX_BYTES
    for function in (serve, build_server, ConversionTools.__init__):
        default = inspect.signature(function).parameters["max_download_bytes"].default
        assert default == DEFAULT_DOWNLOAD_MAX_BYTES


def test_mcp_requires_a_positive_download_limit(capsys):
    assert main(("mcp", "--max-download-bytes", "0")) == 1
    assert "--max-download-bytes must be positive" in capsys.readouterr().err


@pytest.mark.parametrize("suffix", ["html", "odt"])
def test_download_accepts_html_and_odt_results(client, workspace, mocker, suffix):
    mocker.patch.object(
        client,
        "_open",
        side_effect=lambda *a, **k: _Result(
            b"data", 4, f'attachment; filename="result.{suffix}"'
        ),
    )

    async def exercise():
        with ToolFiles(()) as files:
            tools = ConversionTools(client, files)
            saved = await tools.download_job_result(uuid4(), f"out.{suffix}")
            assert saved["size"] == 4
            assert (workspace / f"out.{suffix}").read_bytes() == b"data"

    anyio.run(exercise)
