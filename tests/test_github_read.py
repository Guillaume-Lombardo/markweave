"""Exercise the request headers and status handling of public GitHub reads."""

import io
import urllib.error
from email.message import Message
from http import HTTPStatus, client

import pytest

from scripts.ci import github_read

pytestmark = pytest.mark.unit
ENDPOINT = "repos/example/project/releases/tags/v1.0.0"
URL = f"{github_read.API_ORIGIN}{ENDPOINT}"


@pytest.fixture
def clear_github_tokens(monkeypatch):
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)


@pytest.fixture
def open_request(mocker, clear_github_tokens):
    open_request = mocker.patch.object(
        github_read.urllib.request, "build_opener"
    ).return_value.open
    reply = mocker.MagicMock(status=HTTPStatus.OK, headers={})
    reply.read.return_value = b'{"tag_name":"v1.0.0"}'
    reply.__enter__.return_value = reply
    open_request.return_value = reply
    return open_request


@pytest.fixture
def response(open_request):
    return open_request.return_value


@pytest.mark.parametrize(
    ("variables", "authorization"),
    [
        ({}, None),
        ({"GH_TOKEN": ""}, None),
        ({"GH_TOKEN": " \t\n", "GITHUB_TOKEN": "\t"}, None),
        ({"GH_TOKEN": " primary\n", "GITHUB_TOKEN": "fallback"}, "Bearer primary"),
        ({"GH_TOKEN": "", "GITHUB_TOKEN": "fallback"}, "Bearer fallback"),
    ],
    ids=["unset", "empty", "whitespace", "padded", "fallback"],
)
def test_public_read_uses_optional_authentication(
    monkeypatch, capsys, open_request, variables, authorization
):
    for name, value in variables.items():
        monkeypatch.setenv(name, value)
    assert github_read.main([ENDPOINT]) == 0

    request = open_request.call_args.args[0]
    assert request.full_url == URL
    assert request.get_header("Authorization") == authorization
    assert capsys.readouterr().out == '{"tag_name":"v1.0.0"}'
    open_request.return_value.read.assert_called_once()


@pytest.mark.parametrize("status", [HTTPStatus.NOT_FOUND, HTTPStatus.UNAUTHORIZED])
@pytest.mark.parametrize("status_only", [True, False])
def test_public_read_distinguishes_http_status_without_logging_response(
    open_request, monkeypatch, capsys, status, status_only
):
    monkeypatch.setenv("GH_TOKEN", "fixture-credential")
    body = io.BytesIO(b"fixture-credential")
    open_request.side_effect = urllib.error.HTTPError(URL, status, "", Message(), body)

    result = github_read.main(["--status", ENDPOINT] if status_only else [ENDPOINT])

    captured = capsys.readouterr()
    if status_only:
        assert result == 0
        assert captured.out == f"{status.value}\n"
    else:
        assert result == 1
        assert captured.err == f"GitHub API returned HTTP {status.value}\n"
    assert "fixture-credential" not in captured.out + captured.err
    assert body.closed


@pytest.mark.parametrize("status_only", [True, False])
def test_public_read_refuses_to_follow_redirects(
    mocker, monkeypatch, capsys, status_only
):
    monkeypatch.setenv("GH_TOKEN", "fixture-credential")
    headers = Message()
    headers["Location"] = "https://example.test/redirect"
    redirect = mocker.Mock(code=HTTPStatus.FOUND, msg="Found")
    redirect.info.return_value = headers
    https_open = mocker.patch.object(
        github_read.urllib.request.HTTPSHandler, "https_open", return_value=redirect
    )

    result = github_read.main(["--status", ENDPOINT] if status_only else [ENDPOINT])

    https_open.assert_called_once()
    request = https_open.call_args.args[0]
    assert request.full_url == URL
    assert request.get_header("Authorization") == "Bearer fixture-credential"
    captured = capsys.readouterr()
    if status_only:
        assert result == 0
        assert captured.out == "302\n"
        assert captured.err == ""
    else:
        assert result == 1
        assert captured.out == ""
        assert captured.err == "GitHub API returned HTTP 302\n"


def test_status_read_reports_an_existing_resource_without_reading_the_body(
    response, capsys
):
    assert github_read.main(["--status", ENDPOINT]) == 0

    assert capsys.readouterr().out == "200\n"
    response.read.assert_not_called()


def test_body_read_requires_http_ok(response, capsys):
    response.status = HTTPStatus.NO_CONTENT
    response.read.return_value = b""

    assert github_read.main([ENDPOINT]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "GitHub API returned HTTP 204\n"


def test_network_failure_reports_a_fixed_message(open_request, monkeypatch, capsys):
    monkeypatch.setenv("GH_TOKEN", "fixture-credential")
    open_request.side_effect = urllib.error.URLError("fixture-credential")

    assert github_read.main([ENDPOINT]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "GitHub API request failed\n"


def test_incomplete_response_reports_a_fixed_message(response, monkeypatch, capsys):
    monkeypatch.setenv("GH_TOKEN", "fixture-credential")
    response.read.side_effect = client.IncompleteRead(b"fixture-credential", 1)

    assert github_read.main([ENDPOINT]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "GitHub API request failed\n"


def test_oversized_body_is_rejected(response, monkeypatch, capsys):
    monkeypatch.setattr(github_read, "MAX_RESPONSE_BYTES", 4)
    response.read.return_value = b"12345"

    assert github_read.main([ENDPOINT]) == 1

    response.read.assert_called_once_with(5)
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "GitHub API response exceeds the size limit\n"


@pytest.mark.parametrize("invalid_character", ["\n", "é"])
def test_invalid_token_is_rejected_before_request(
    open_request, monkeypatch, capsys, invalid_character
):
    monkeypatch.setenv("GH_TOKEN", f"fixture-credential{invalid_character}suffix")

    assert github_read.main([ENDPOINT]) == 1

    open_request.assert_not_called()
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == "GitHub API token contains invalid characters\n"


def test_pagination_fetches_the_next_public_api_page(mocker):
    endpoint = "repos/example/project/issues?page=1"
    next_page = "repos/example/project/issues?page=2"
    read = mocker.patch.object(
        github_read,
        "read",
        side_effect=[
            github_read.Response(
                200, b"[1]", f'<{github_read.API_ORIGIN}{next_page}>; rel="next"'
            ),
            github_read.Response(200, b"[2]"),
        ],
    )

    assert github_read.read_pages(endpoint) == [[1], [2]]
    assert read.call_args_list == [mocker.call(endpoint), mocker.call(next_page)]


@pytest.mark.parametrize("next_url", ["https://example.test/other", URL])
def test_pagination_rejects_external_or_repeated_destinations(mocker, next_url):
    read = mocker.patch.object(
        github_read,
        "read",
        return_value=github_read.Response(200, b"[]", f'<{next_url}>; rel="next"'),
    )

    with pytest.raises(github_read.GitHubReadError, match="invalid pagination link"):
        github_read.read_pages(ENDPOINT)

    read.assert_called_once_with(ENDPOINT)
