"""MCP limits shared by the CLI launcher and the server.

This module imports nothing from Markweave or the optional ``mcp`` package, so the
lightweight CLI can read the defaults without loading the MCP server.
"""

from __future__ import annotations

__all__ = ["DEFAULT_DOWNLOAD_MAX_BYTES"]

DEFAULT_DOWNLOAD_MAX_BYTES = 256 * 1024 * 1024
