"""Isolated test provider for final-image OIDC validation cases."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import signal
import sys
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import ClassVar
from urllib.parse import parse_qs, urlencode, urlsplit

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

ISSUER = "http://localhost:8181"
# A deployment below a public path prefix registers its prefixed callback.
CALLBACK = os.environ.get(
    "MARKWEAVE_E2E_OIDC_CALLBACK", "http://localhost:3100/api/v1/auth/oidc/callback"
)
AUDIENCE = "markweave"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PUBLIC_KEY = json.loads(RSAAlgorithm.to_jwk(KEY.public_key()))
CASES = {
    "near-expiry",
    "expired",
    "invalid-signature",
    "invalid-audience",
    "invalid-issuer",
}


class ClaimsProvider(BaseHTTPRequestHandler):
    grants: ClassVar[dict[str, dict[str, list[str]]]] = {}

    def _json(self, value: object) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps(value).encode())

    def do_GET(self) -> None:
        location = urlsplit(self.path)
        match location.path:
            case "/.well-known/openid-configuration":
                self._json(
                    {
                        "issuer": ISSUER,
                        "authorization_endpoint": ISSUER + "/authorize",
                        "token_endpoint": ISSUER + "/token",
                        "jwks_uri": ISSUER + "/keys",
                    }
                )
            case "/keys":
                self._json({"keys": [{**PUBLIC_KEY, "kid": "fixture"}]})
            case "/authorize":
                params = parse_qs(location.query)
                if (
                    params.get("redirect_uri") != [CALLBACK]
                    or params.get("case", [""])[0] not in CASES
                ):
                    self.send_error(400)
                    return
                code = secrets.token_urlsafe(24)
                self.grants[code] = params
                self.send_response(302)
                self.send_header(
                    "Location",
                    CALLBACK
                    + "?"
                    + urlencode(
                        {
                            "code": code,
                            "state": params["state"][0],
                        }
                    ),
                )
                self.end_headers()
            case _:
                self.send_error(404)

    def do_POST(self) -> None:
        params = parse_qs(self.rfile.read(int(self.headers["Content-Length"])).decode())
        grant = self.grants.pop(params["code"][0], None)
        digest = hashlib.sha256(params["code_verifier"][0].encode("ascii")).digest()
        expected = base64.urlsafe_b64encode(digest).decode().rstrip("=")
        if (
            self.path != "/token"
            or grant is None
            or grant.get("code_challenge") != [expected]
        ):
            self.send_error(400)
            return
        case = grant["case"][0]
        now = int(datetime.now(UTC).timestamp())
        expires = now - {"near-expiry": 45, "expired": 75}.get(case, -120)
        claims = {
            "iss": ISSUER if case != "invalid-issuer" else "https://other.example.test",
            "aud": AUDIENCE if case != "invalid-audience" else "other",
            "sub": "fixture-subject",
            "iat": now - 120,
            "exp": expires,
            "nonce": grant["nonce"][0],
            "groups": [],
        }
        token = jwt.encode(
            claims,
            OTHER_KEY if case == "invalid-signature" else KEY,
            algorithm="RS256",
            headers={"kid": "fixture"},
        )
        self._json({"id_token": token})

    def log_message(self, format: str, *args: object) -> None:
        pass


if __name__ == "__main__":
    # Linux PID 1 needs an explicit handler for SIGTERM.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    with HTTPServer(("127.0.0.1", 8181), ClaimsProvider) as server:
        server.serve_forever()
