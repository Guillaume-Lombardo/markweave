"""Public path prefix rules shared by settings, HTTP adapters and cookies.

Keep the validation identical to ``web/src/runtime/base-path.mjs``; the
frontend server and the production router apply the same rules.
"""

import re

SETTING_NAME = "MARKWEAVE_PUBLIC_BASE_PATH"
MAX_LENGTH = 128
_PATTERN = re.compile(r"(?:/[A-Za-z0-9_-]+)+")
_PLACEHOLDER = "/__markweave_base_path_placeholder__"

# First path segments that the application serves at its root. A prefix that
# starts with one of them would make an unprefixed request from a
# prefix-stripping proxy ambiguous.
RESERVED_SEGMENTS = frozenset(
    {
        "_frontend",
        "_next",
        "admin",
        "api",
        "change-password",
        "composer",
        "composer-preview",
        "convert",
        "docs",
        "fonts",
        "foundation-error",
        "foundation-response",
        "health",
        "login",
        "metrics",
        "presentations",
        "redoc",
        "revert",
        "session-policy",
        "templates",
        "tokens",
        "users",
    }
)

ROOT_CSRF_COOKIE_NAME = "__Host-md_converter_csrf"
PREFIXED_CSRF_COOKIE_NAME = "__Secure-md_converter_csrf"
ROOT_OIDC_FLOW_COOKIE_NAME = "__Host-markweave_oidc"
PREFIXED_OIDC_FLOW_COOKIE_NAME = "__Secure-markweave_oidc"


def validate_public_base_path(value: str) -> str:
    """Return a valid prefix such as ``/markweave``, or ``""`` for the root."""
    if value == "":
        return value
    example = "; for example /markweave"
    if len(value) > MAX_LENGTH:
        message = f"{SETTING_NAME} must be at most {MAX_LENGTH} characters"
        raise ValueError(message + example)
    if not value.startswith("/"):
        raise ValueError(f"{SETTING_NAME} must start with /{example}")
    if value.endswith("/"):
        raise ValueError(f"{SETTING_NAME} must not end with /{example}")
    if _PATTERN.fullmatch(value) is None:
        message = (
            f"{SETTING_NAME} may contain only /-separated segments of letters, "
            "digits, '-', and '_', with no '..', query, or fragment"
        )
        raise ValueError(message + example)
    first = value.split("/", 2)[1].lower()
    if first in RESERVED_SEGMENTS:
        message = f"{SETTING_NAME} must not start with the application path /{first}"
        raise ValueError(message + example)
    # Any segment holding the placeholder would survive the frontend build rewrite.
    if _PLACEHOLDER[1:] in value.lower():
        message = f"{SETTING_NAME} must not contain the build placeholder"
        raise ValueError(message + example)
    return value


def cookie_path(base_path: str) -> str:
    """Scope browser cookies to the prefix; the browser does not send them to other host paths."""
    return base_path or "/"


def csrf_cookie_name(base_path: str) -> str:
    """``__Host-`` cookies require ``Path=/``; a prefix uses ``__Secure-``."""
    return PREFIXED_CSRF_COOKIE_NAME if base_path else ROOT_CSRF_COOKIE_NAME


def oidc_flow_cookie_name(base_path: str) -> str:
    """Name the short-lived OIDC flow cookie for the deployment's cookie path."""
    return PREFIXED_OIDC_FLOW_COOKIE_NAME if base_path else ROOT_OIDC_FLOW_COOKIE_NAME


def strip_base_path(path: str, base_path: str) -> str | None:
    """Return the application path below the prefix, or ``None`` outside it."""
    if not base_path:
        return path
    if path == base_path:
        return "/"
    if path.startswith(base_path + "/"):
        return path[len(base_path) :]
    return None


def _path_of(target: str) -> str:
    return target.split("?", 1)[0].split("#", 1)[0]


def public_location(location: str, base_path: str) -> str:
    """Prefix a root-relative redirect target; leave every other target alone.

    Absolute and scheme-relative targets are left alone. The prefix never
    starts with an application segment, so a target that already starts with
    the prefix is already public.
    """
    if (
        not base_path
        or not location.startswith("/")
        or location.startswith(("//", "/\\"))
        or strip_base_path(_path_of(location), base_path) is not None
    ):
        return location
    return base_path + location
