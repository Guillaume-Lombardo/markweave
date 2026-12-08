"""OpenID Connect discovery, code exchange and ID token validation."""

from __future__ import annotations

import base64
import hashlib
import json
import ssl
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qsl, quote_plus, urlencode, urlsplit, urlunsplit

import httpx
import jwt

from markweave.auth.models import Role, User
from markweave.auth.oidc_models import (
    OidcIdentity,
    OidcLoginError,
    OidcUserInfoConflict,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from markweave.config import Settings

CALLBACK_PATH = "/api/v1/auth/oidc/callback"
SIGNING_ALGORITHMS = frozenset(
    {
        "RS256",
        "RS384",
        "RS512",
        "PS256",
        "PS384",
        "PS512",
        "ES256",
        "ES384",
        "ES512",
    }
)
CLOCK_SKEW_SECONDS = 60
MAX_PROVIDER_RESPONSE_BYTES = 256 * 1024
MAX_SUBJECT_LENGTH = 255


@dataclass(frozen=True, slots=True)
class Discovery:
    authorization: str
    token: str
    jwks: str
    userinfo: str | None


class OidcProvider:
    """A confidential client for one operator-pinned issuer."""

    def __init__(self, settings: Settings) -> None:
        if (
            settings.oidc_issuer is None
            or settings.oidc_client_id is None
            or settings.oidc_client_secret is None
            or settings.public_origin is None
        ):
            raise ValueError("OIDC client configuration is incomplete")
        self.settings = settings
        self.issuer = settings.oidc_issuer
        self.client_id = settings.oidc_client_id
        self.secret = settings.oidc_client_secret
        self.redirect_uri = (
            str(settings.public_origin).rstrip("/")
            + settings.public_base_path
            + CALLBACK_PATH
        )

    def authorization_url(self, *, state: str, nonce: str, verifier: str) -> str:
        with self._client() as client:
            metadata = self._discover(client)
        challenge = (
            base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
            .decode("ascii")
            .rstrip("=")
        )
        params = {
            "response_type": "code",
            "client_id": self.client_id,
            "redirect_uri": self.redirect_uri,
            "scope": " ".join(self.settings.oidc_scopes),
            "state": state,
            "nonce": nonce,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
        }
        endpoint = urlsplit(metadata.authorization)
        existing = [
            (key, value)
            for key, value in parse_qsl(endpoint.query)
            if key not in params
        ]
        return urlunsplit(
            endpoint._replace(query=urlencode([*existing, *params.items()]))
        )

    def verify(
        self,
        *,
        code: str,
        nonce: str,
        verifier: str,
        read_claim_version: Callable[[str, str], int],
        reconcile: Callable[[OidcIdentity], User],
    ) -> User:
        with self._client() as client:
            metadata = self._discover(client)
            tokens = self._request(
                client,
                "POST",
                metadata.token,
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": self.redirect_uri,
                    "code_verifier": verifier,
                },
                auth=(
                    quote_plus(self.client_id),
                    quote_plus(self.secret.get_secret_value()),
                ),
            )
            claims = self._id_token(client, metadata, tokens.get("id_token"), nonce)
            userinfo, version = self._userinfo(
                client, metadata, tokens, claims, read_claim_version
            )
            identity = self._identity(claims, userinfo, version)
            try:
                return reconcile(identity)
            except OidcUserInfoConflict as conflict:
                # The version and authorization ceiling belong to the same
                # transaction. A later update must invalidate this retry.
                retry_version = conflict.claim_version
                userinfo, version = self._userinfo(
                    client,
                    metadata,
                    tokens,
                    claims,
                    lambda _issuer, _subject: retry_version,
                )
                refreshed = self._identity(claims, userinfo, version)
                admitted = (
                    conflict.admitted and identity.admitted and refreshed.admitted
                )
                role = (
                    Role.ADMIN
                    if admitted
                    and conflict.role_ceiling
                    is identity.role
                    is refreshed.role
                    is Role.ADMIN
                    else Role.USER
                )
                return reconcile(replace(refreshed, admitted=admitted, role=role))

    @staticmethod
    def _client() -> httpx.Client:
        return httpx.Client(
            timeout=5.0,
            follow_redirects=False,
            trust_env=False,
            verify=ssl.create_default_context(),
            headers={"Accept": "application/json", "Accept-Encoding": "identity"},
        )

    @staticmethod
    def _request(
        client: httpx.Client, method: str, url: str, **kwargs: Any
    ) -> dict[str, Any]:
        try:
            with client.stream(method, url, **kwargs) as response:
                response.raise_for_status()
                if response.headers.get("Content-Encoding", "identity") != "identity":
                    raise OidcLoginError
                body = bytearray()
                for chunk in response.iter_raw(chunk_size=16_384):
                    if len(body) + len(chunk) > MAX_PROVIDER_RESPONSE_BYTES:
                        raise OidcLoginError
                    body.extend(chunk)
            payload = json.loads(body)
        except httpx.HTTPError, httpx.InvalidURL, ValueError, RecursionError:
            raise OidcLoginError from None
        if not isinstance(payload, dict):
            raise OidcLoginError
        return payload

    def _discover(self, client: httpx.Client) -> Discovery:
        metadata = self._request(
            client, "GET", self.issuer.rstrip("/") + "/.well-known/openid-configuration"
        )
        if metadata.get("issuer") != self.issuer:
            raise OidcLoginError
        return Discovery(
            authorization=self._endpoint(metadata.get("authorization_endpoint")),
            token=self._endpoint(metadata.get("token_endpoint")),
            jwks=self._endpoint(metadata.get("jwks_uri")),
            userinfo=self._endpoint(metadata["userinfo_endpoint"])
            if "userinfo_endpoint" in metadata
            else None,
        )

    def _endpoint(self, url: object) -> str:
        if not isinstance(url, str) or not self.settings.oidc_url_allowed(url):
            raise OidcLoginError
        return url

    def _id_token(
        self, client: httpx.Client, metadata: Discovery, token: object, nonce: str
    ) -> dict[str, Any]:
        if not isinstance(token, str):
            raise OidcLoginError
        try:
            header = jwt.get_unverified_header(token)
            algorithm = header.get("alg")
            kid = header.get("kid")
            if (
                not isinstance(algorithm, str)
                or algorithm not in SIGNING_ALGORITHMS
                or (kid is not None and not isinstance(kid, str))
            ):
                raise OidcLoginError
            keys = self._request(client, "GET", metadata.jwks).get("keys")
            if not isinstance(keys, list):
                raise OidcLoginError
            matching = [
                key
                for key in keys
                if isinstance(key, dict)
                and key.get("use", "sig") == "sig"
                and key.get("alg", algorithm) == algorithm
                and (kid is None or key.get("kid") == kid)
                and key.get("kty") == ("EC" if algorithm.startswith("ES") else "RSA")
            ]
            if len(matching) != 1:
                raise OidcLoginError
            key = jwt.PyJWK.from_dict(matching[0], algorithm=algorithm)
            claims = jwt.decode(
                token,
                key=key,
                algorithms=[algorithm],
                audience=self.client_id,
                issuer=self.issuer,
                leeway=CLOCK_SKEW_SECONDS,
                options={
                    "require": ["iss", "aud", "sub", "exp", "iat", "nonce"],
                    "enforce_minimum_key_length": True,
                },
            )
        except jwt.PyJWTError, ValueError, TypeError, OverflowError, RecursionError:
            raise OidcLoginError from None
        subject = claims["sub"]
        issued_at = claims["iat"]
        if (
            claims["aud"] not in (self.client_id, [self.client_id])
            or claims.get("azp", self.client_id) != self.client_id
            or claims["nonce"] != nonce
            or not subject
            or not subject.isascii()
            or not subject.isprintable()
            or len(subject) > MAX_SUBJECT_LENGTH
            or type(issued_at) is not int
            or issued_at < 0
        ):
            raise OidcLoginError
        return claims

    def _userinfo(
        self,
        client: httpx.Client,
        metadata: Discovery,
        tokens: dict[str, Any],
        claims: dict[str, Any],
        read_claim_version: Callable[[str, str], int],
    ) -> tuple[dict[str, Any], int | None]:
        groups_missing = self.settings.oidc_group_claim not in claims
        email_missing = (
            self.settings.oidc_allowed_email_domains and "email" not in claims
        )
        if not metadata.userinfo or not (groups_missing or email_missing):
            return {}, None
        token = tokens.get("access_token")
        if not isinstance(token, str) or not token or not token.isascii():
            raise OidcLoginError
        # UserInfo is mutable. Fence the observation against every concurrent
        # reconciliation for this verified subject before starting the request.
        version = read_claim_version(self.issuer, claims["sub"])
        userinfo = self._request(
            client,
            "GET",
            metadata.userinfo,
            headers={"Authorization": f"Bearer {token}"},
        )
        if userinfo.get("sub") != claims["sub"]:
            raise OidcLoginError
        return userinfo, version

    def _identity(
        self, claims: dict[str, Any], userinfo: dict[str, Any], version: int | None
    ) -> OidcIdentity:
        claim = self.settings.oidc_group_claim
        groups = claims.get(claim, userinfo.get(claim, []))
        if not isinstance(groups, list) or not all(
            isinstance(group, str) for group in groups
        ):
            raise OidcLoginError
        group_set = set(groups)
        allowed_groups = self.settings.oidc_allowed_groups
        domains = self.settings.oidc_allowed_email_domains
        email_claims = claims if "email" in claims else userinfo
        email = email_claims.get("email")
        local, _, domain = (
            email.rpartition("@") if isinstance(email, str) else ("", "", "")
        )
        verified_domain = (
            domain.casefold()
            if local and email_claims.get("email_verified") is True
            else ""
        )
        admitted = not (allowed_groups or domains) or (
            bool(group_set.intersection(allowed_groups))
            or any(verified_domain == allowed.casefold() for allowed in domains)
        )
        role = (
            Role.ADMIN
            if admitted and group_set.intersection(self.settings.oidc_admin_groups)
            else Role.USER
        )
        return OidcIdentity(
            self.issuer, claims["sub"], role, claims["iat"], admitted, version
        )
