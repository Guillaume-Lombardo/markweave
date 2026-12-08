"""Typed blockquote limits shared by service and CLI configuration."""

from pydantic import BaseModel, Field

DEFAULT_BLOCKQUOTE_MAX_LINE_VISITS = 256
DEFAULT_BLOCKQUOTE_TIMEOUT_SECONDS = 3.0
MAX_BLOCKQUOTE_LINE_VISITS = 65_536


class BlockquoteSettings(BaseModel):
    """Limits for one parsing operation."""

    conversion_blockquote_max_line_visits: int = Field(
        default=DEFAULT_BLOCKQUOTE_MAX_LINE_VISITS,
        gt=0,
        le=MAX_BLOCKQUOTE_LINE_VISITS,
    )
    conversion_blockquote_timeout_seconds: float = Field(
        default=DEFAULT_BLOCKQUOTE_TIMEOUT_SECONDS,
        gt=0,
        allow_inf_nan=False,
    )
