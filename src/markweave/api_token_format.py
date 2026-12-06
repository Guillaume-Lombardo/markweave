"""Shared public format for Markweave API credentials."""

import re

API_TOKEN_PATTERN = r"mwk_([0-9a-f]{32})_([A-Za-z0-9_-]{43})"  # noqa: S105 - public token format
API_TOKEN_RE = re.compile(API_TOKEN_PATTERN)
