"""Final OpenAPI contract decoration."""

from typing import Any

from fastapi import FastAPI

from markweave.auth.oidc_provider import CALLBACK_PATH
from markweave.observability import CORRELATION_HEADER

from .api_token_auth import TOKEN_OPERATIONS

SESSION_COOKIE_SECURITY_SCHEME = "SessionCookie"
TOKEN_SECURITY_SCHEME = "ApiToken"  # noqa: S105 - OpenAPI scheme name
PUBLIC_OPERATIONS = frozenset(
    {
        ("/api/v1/login", "post"),
        ("/api/v1/auth/oidc", "get"),
        ("/api/v1/auth/oidc/login", "get"),
        (CALLBACK_PATH, "get"),
        ("/health/live", "get"),
        ("/health/ready", "get"),
        ("/metrics", "get"),
    }
)


def _preserve_upload_schema(schemas: dict[str, Any]) -> None:
    # FastAPI adds the legacy binary format alongside contentMediaType.
    # Keep the published OpenAPI 3.1 representation of multipart uploads.
    for model in schemas.values():
        for field in model.get("properties", {}).values():
            if (
                field.get("contentMediaType") == "application/octet-stream"
                and field.get("format") == "binary"
            ):
                del field["format"]


def document_openapi_contract(app: FastAPI, *, session_cookie_name: str) -> None:
    """Declare runtime response headers and the session-cookie security boundary."""

    schema = app.openapi()
    components = schema.setdefault("components", {})
    _preserve_upload_schema(components.setdefault("schemas", {}))
    security_schemes = components.setdefault("securitySchemes", {})
    security_schemes[SESSION_COOKIE_SECURITY_SCHEME] = {
        "type": "apiKey",
        "in": "cookie",
        "name": session_cookie_name,
        "description": "Opaque authenticated Markweave session cookie.",
    }
    security_schemes[TOKEN_SECURITY_SCHEME] = {
        "type": "http",
        "scheme": "bearer",
        "bearerFormat": "mwk_<id>_<secret>",
        "description": "Use Bearer alone. Combining it with a session cookie returns 401.",
    }
    for (path, method), required in TOKEN_OPERATIONS.items():
        operation = schema["paths"][path][method.lower()]
        operation["security"] = [
            {SESSION_COOKIE_SECURITY_SCHEME: []},
            {TOKEN_SECURITY_SCHEME: []},
        ]
        operation["x-api-token-scopes"] = (
            [required.value] if required is not None else []
        )
        if required is not None:
            operation["responses"].setdefault(
                "403",
                {
                    "description": "The caller lacks the required scope or permission.",
                    "content": {
                        "application/json": {
                            "schema": {"$ref": "#/components/schemas/ErrorResponse"}
                        }
                    },
                },
            )
        operation["responses"].setdefault(
            "429",
            {
                "description": "API token rate limit reached.",
                "content": {
                    "application/json": {
                        "schema": {"$ref": "#/components/schemas/ErrorResponse"}
                    }
                },
            },
        ).setdefault("headers", {})["Retry-After"] = {
            "description": "Seconds until another request may be sent.",
            "schema": {"type": "string"},
        }
    schema["security"] = [{SESSION_COOKIE_SECURITY_SCHEME: []}]
    for path, method in PUBLIC_OPERATIONS:
        schema["paths"][path][method]["security"] = []

    header = {
        "description": "Server-generated request correlation identifier.",
        "schema": {"type": "string", "format": "uuid"},
    }
    for path in schema["paths"].values():
        for operation_name, operation in path.items():
            if operation_name not in {
                "get",
                "put",
                "post",
                "delete",
                "options",
                "head",
                "patch",
                "trace",
            }:
                continue
            for response in operation["responses"].values():
                response.setdefault("headers", {})[CORRELATION_HEADER] = header

    etag_header = {
        "description": "Current template identity or immutable content validator.",
        "schema": {"type": "string"},
    }
    template_successes = {
        ("/api/v1/templates", "post"): "201",
        ("/api/v1/templates/{template_id}", "get"): "200",
        ("/api/v1/templates/{template_id}", "patch"): "200",
        ("/api/v1/templates/{template_id}/content", "get"): "200",
        ("/api/v1/templates/{template_id}/content", "put"): "201",
        (
            "/api/v1/templates/{template_id}/versions/{version_id}/content",
            "get",
        ): "200",
        (
            "/api/v1/templates/{template_id}/versions/{version_id}/restore",
            "post",
        ): "201",
        ("/api/v1/templates/{template_id}/archive", "post"): "200",
    }
    for (path, method), status_code in template_successes.items():
        response = schema["paths"][path][method]["responses"][status_code]
        response.setdefault("headers", {})["ETag"] = etag_header

    template_download_headers = {
        "Cache-Control": {
            "description": "Prevents shared and private caching of template content.",
            "schema": {"type": "string", "const": "private, no-store"},
        },
        "Content-Disposition": {
            "description": "Safe attachment filename derived from immutable identifiers.",
            "schema": {"type": "string"},
        },
        "X-Content-Type-Options": {
            "description": "Prevents content-type sniffing.",
            "schema": {"type": "string", "const": "nosniff"},
        },
    }
    for path in (
        "/api/v1/templates/{template_id}/content",
        "/api/v1/templates/{template_id}/versions/{version_id}/content",
    ):
        response = schema["paths"][path]["get"]["responses"]["200"]
        response.setdefault("headers", {}).update(template_download_headers)

    reversion_capability_headers = {
        "Cache-Control": {
            "description": "Prevents shared and private caching of runtime capabilities.",
            "schema": {"type": "string", "const": "private, no-store"},
        },
        "X-Content-Type-Options": {
            "description": "Prevents content-type sniffing.",
            "schema": {"type": "string", "const": "nosniff"},
        },
    }
    reversion_responses = schema["paths"]["/api/v1/reversions/capabilities"]["get"][
        "responses"
    ]
    for status_code in ("200", "503"):
        reversion_responses[status_code].setdefault("headers", {}).update(
            reversion_capability_headers
        )

    policy_etag_header = {
        "description": "Current role-specific idle-session policy revision.",
        "schema": {"type": "string"},
    }
    for method in ("get", "put"):
        response = schema["paths"]["/api/v1/admin/session-policy"][method]["responses"][
            "200"
        ]
        response.setdefault("headers", {})["ETag"] = policy_etag_header
