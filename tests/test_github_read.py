"""Exercise the request headers and status handling of public GitHub reads."""

import io
import urllib.error
from email.message import Message
from http import HTTPStatus

import pytest

from scripts.ci import github_read

pytestmark = pytest.mark.unit
ENDPOINT = "repos/example/project/releases/tags/v1.0.0"
URL = f"{github_read.API_ORIGIN}{ENDPOINT}"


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
    mocker, monkeypatch, capsys, variables, authorization
):
    for name in ("GH_TOKEN", "GITHUB_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    for name, value in variables.items():
        monkeypatch.setenv(name, value)
    response = mocker.MagicMock(
        status=HTTPStatus.OK,
        headers={},
        **{"read.return_value": b'{"tag_name":"v1.0.0"}'},
    )
    response.__enter__.return_value = response
    open_request = mocker.patch.object(
        github_read.urllib.request, "build_opener"
    ).return_value.open
    open_request.return_value = response

    assert github_read.main([ENDPOINT]) == 0

    request = open_request.call_args.args[0]
    assert request.full_url == URL
    assert request.get_header("Authorization") == authorization
    assert capsys.readouterr().out == '{"tag_name":"v1.0.0"}'


@pytest.mark.parametrize("status", [HTTPStatus.NOT_FOUND, HTTPStatus.UNAUTHORIZED])
@pytest.mark.parametrize("status_only", [True, False])
def test_public_read_distinguishes_http_status_without_logging_response(
    mocker, monkeypatch, capsys, status, status_only
):
    monkeypatch.setenv("GH_TOKEN", "fixture-credential")
    body = io.BytesIO(b"fixture-credential")
    open_request = mocker.patch.object(
        github_read.urllib.request, "build_opener"
    ).return_value.open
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
