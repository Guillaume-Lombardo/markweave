"""CLI certificate-safe Bearer headers and private token sources."""

import os
import stat

import pytest

from markweave.cli.credentials import credential_headers, resolve_credentials
from markweave.cli.errors import CliError
from markweave.cli.http import ApiResponse
from markweave.cli.main import main
from markweave.cli.profiles import ProfileStore
from markweave.cli.types import ConnectionProfile

pytestmark = pytest.mark.unit
URL = "https://converter.example"


def credential(letter: str) -> str:
    return f"mwk_{'0' * 32}_{letter * 43}"


def test_precedence_never_merges_credentials(tmp_path, monkeypatch):
    file = tmp_path / "token"
    file.write_text(credential("f") + "\n", encoding="ascii")
    file.chmod(0o400)
    profile = ConnectionProfile("default", URL, api_token=credential("p"))
    monkeypatch.setenv("MARKWEAVE_API_TOKEN", credential("e"))
    assert resolve_credentials(profile, file).api_token == credential("e")
    session = ConnectionProfile("default", URL, "session=value", "csrf")
    assert set(credential_headers(resolve_credentials(session, file), csrf=True)) == {
        "Authorization"
    }
    monkeypatch.delenv("MARKWEAVE_API_TOKEN")
    assert resolve_credentials(profile, file).api_token == credential("f")
    assert resolve_credentials(profile, None).api_token == credential("p")
    assert resolve_credentials(session, None) == session

    monkeypatch.setenv("MARKWEAVE_API_TOKEN", "")
    with pytest.raises(CliError, match="invalid format"):
        resolve_credentials(profile, file)


@pytest.mark.parametrize(
    "kind", ["missing", "directory", "oversize", "encoding", "malformed"]
)
def test_invalid_token_file_refuses_profile_fallback(tmp_path, monkeypatch, kind):
    monkeypatch.delenv("MARKWEAVE_API_TOKEN", raising=False)
    file = tmp_path / "token"
    if kind == "directory":
        file.mkdir()
    elif kind == "oversize":
        file.write_bytes(b"a" * 257)
    elif kind == "encoding":
        file.write_bytes(b"\xff")
    elif kind == "malformed":
        file.write_bytes(b"malformed")
    if file.is_file():
        file.chmod(0o600)
    with pytest.raises(CliError, match="API token"):
        resolve_credentials(
            ConnectionProfile("default", URL, api_token=credential("p")), file
        )


@pytest.mark.parametrize("unsafe", ["group", "other", "ownership"])
def test_token_file_requires_private_mode_and_current_owner(
    tmp_path,
    monkeypatch,
    capsys,
    unsafe,
):
    monkeypatch.setenv("XDG_STATE_HOME", os.fspath(tmp_path))
    monkeypatch.delenv("MARKWEAVE_API_TOKEN", raising=False)
    file = tmp_path / "token"
    file.write_text(credential("f"), encoding="ascii")
    file.chmod({"group": 0o640, "other": 0o604, "ownership": 0o600}[unsafe])
    store = ProfileStore(tmp_path)
    store.save(ConnectionProfile("default", URL, api_token=credential("p")))
    if unsafe == "ownership":
        monkeypatch.setattr(os, "getuid", lambda: file.stat().st_uid + 1)
        # Resolve against an already-loaded profile to isolate token-file ownership.
        with pytest.raises(CliError, match="owned by the current user") as raised:
            resolve_credentials(ConnectionProfile("default", URL), file)
        assert raised.value.code == "api_token_file_unsafe"
        return

    assert main(("--json", "--token-file", str(file), "whoami")) == 1
    output = capsys.readouterr()
    assert "api_token_file_unsafe" in output.err
    assert credential("f") not in output.out + output.err
    assert credential("p") not in output.out + output.err


def test_cli_token_profile_and_safe_output(tmp_path, monkeypatch, mocker, capsys):
    monkeypatch.setenv("XDG_STATE_HOME", os.fspath(tmp_path))
    monkeypatch.delenv("MARKWEAVE_API_TOKEN", raising=False)
    file = tmp_path / "token"
    file.write_text(credential("f"), encoding="ascii")
    file.chmod(0o600)
    assert main(("profile", "set", "--url", URL, "--save-token")) == 1
    assert (
        main(
            ("--token-file", str(file), "profile", "set", "--url", URL, "--save-token")
        )
        == 0
    )
    saved = ProfileStore(tmp_path).load("default")
    assert saved.api_token == credential("f")
    assert (
        stat.S_IMODE(
            (tmp_path / "markweave" / "profiles" / "default.json").stat().st_mode
        )
        == 0o600
    )
    assert credential("f") not in repr(saved)
    http = mocker.patch("markweave.cli.commands.authentication.HttpTransport")
    whoami = http.return_value.whoami
    whoami.return_value = ApiResponse(
        200,
        {"username": "alice", "role": "user", "password_change_required": False},
        None,
    )
    assert main(("whoami",)) == 0
    assert whoami.call_args.args[0] == saved
    whoami.return_value = ApiResponse(
        401, {"error": {"code": "invalid", "message": credential("f")}}, None
    )
    assert main(("whoami",)) == 1
    assert ProfileStore(tmp_path).load("default") == saved
    with pytest.raises(SystemExit) as error:
        main(("whoami", "--token", credential("f")))
    assert error.value.code == 2
    output = capsys.readouterr()
    assert credential("f") not in output.out + output.err
    assert "[redacted]" in output.err
    assert main(("logout",)) == 0
    with pytest.raises(CliError, match="does not exist"):
        ProfileStore(tmp_path).load("default")


def test_profile_with_external_credentials_uses_the_bound_service(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("XDG_STATE_HOME", os.fspath(tmp_path))
    assert main(("profile", "set", "--url", URL)) == 0
    assert ProfileStore(tmp_path).load("default") == ConnectionProfile("default", URL)
    assert main(("profile", "set", "--url", "https://another.example")) == 1
