"""Read public GitHub API endpoints with an optional Actions credential."""

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from http import HTTPStatus
from http.client import HTTPException
from typing import Any

API_ORIGIN = "https://api.github.com/"
TIMEOUT_SECONDS = 10
MAX_RESPONSE_BYTES = 16 * 1024 * 1024
NEXT_LINK = re.compile(r'<([^>]+)>;\s*rel="next"')


class GitHubReadError(ValueError):
    """A public GitHub API read could not be completed safely."""


def normalize_token(value: str | None) -> str | None:
    """Ignore whitespace-only credentials and trim surrounding whitespace."""
    token = (value or "").strip()
    # Header construction errors can include the rejected value.
    if token and not (token.isascii() and token.isprintable()):
        raise GitHubReadError("GitHub API token contains invalid characters")
    return token or None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: PLR0913, PLR0917
        return None


@dataclass(frozen=True)
class Response:
    status: int
    body: bytes = b""
    link: str = ""


def read(endpoint: str, *, status_only: bool = False) -> Response:
    """Read one API endpoint without following redirects or exposing the token."""
    token = normalize_token(os.environ.get("GH_TOKEN")) or normalize_token(
        os.environ.get("GITHUB_TOKEN")
    )
    request = urllib.request.Request(  # noqa: S310 - fixed HTTPS origin and no redirects
        API_ORIGIN + endpoint, headers={"Accept": "application/vnd.github+json"}
    )
    if token is not None:
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(request, timeout=TIMEOUT_SECONDS) as response:
            if status_only:
                return Response(response.status)
            body = response.read(MAX_RESPONSE_BYTES + 1)
            result = Response(response.status, body, response.headers.get("Link", ""))
    except urllib.error.HTTPError as error:
        error.close()
        if status_only:
            return Response(error.code)
        raise GitHubReadError(f"GitHub API returned HTTP {error.code}") from None
    except HTTPException, OSError, ValueError:
        raise GitHubReadError("GitHub API request failed") from None
    if len(body) > MAX_RESPONSE_BYTES:
        raise GitHubReadError("GitHub API response exceeds the size limit")
    return result


def read_pages(endpoint: str) -> list[Any]:
    """Read the pages of a GitHub list response in order."""
    pages = []
    seen = {endpoint}
    while True:
        response = read(endpoint)
        pages.append(json.loads(response.body))
        next_link = NEXT_LINK.search(response.link)
        if next_link is None:
            return pages
        url = next_link[1]
        endpoint = url.removeprefix(API_ORIGIN)
        if endpoint == url or endpoint in seen:
            raise GitHubReadError("GitHub API returned an invalid pagination link")
        seen.add(endpoint)


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--status", action="store_true", help="Print only the status code"
    )
    parser.add_argument("endpoint")
    args = parser.parse_args(arguments)
    try:
        response = read(args.endpoint, status_only=args.status)
        if args.status:
            print(response.status)
        elif response.status == HTTPStatus.OK:
            sys.stdout.buffer.write(response.body)
        else:
            raise GitHubReadError(f"GitHub API returned HTTP {response.status}")
    except GitHubReadError as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
