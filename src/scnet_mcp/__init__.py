"""SCNet OpenAPI 2.0 Notebook MCP server, client and CLI."""

from __future__ import annotations

__version__ = "0.1.0"

__all__ = [
    "SCNetAuthError",
    "SCNetClient",
    "SCNetError",
    "SCNetNotFoundError",
    "SCNetSettings",
    "SCNetTimeoutError",
    "__version__",
]

from .client import (
    SCNetAuthError,
    SCNetClient,
    SCNetError,
    SCNetNotFoundError,
    SCNetTimeoutError,
)
from .config import SCNetSettings
