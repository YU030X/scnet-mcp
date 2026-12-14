"""FastMCP server exposing SCNet Notebook tools over STDIO."""

from __future__ import annotations

from typing import Any, Literal

from mcp.server.fastmcp import FastMCP

from .client import SCNetClient
from .config import SCNetSettings

mcp = FastMCP("scnet-mcp")

_client: SCNetClient | None = None


def get_client() -> SCNetClient:
    """Return the process-wide client, creating it on first use."""
    global _client
    if _client is None:
        _client = SCNetClient(SCNetSettings.load())
    return _client


async def close_client() -> None:
    """Release the cached HTTP connection pool."""
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


@mcp.tool()
async def list_centers() -> list[dict[str, Any]]:
    """List the SCNet compute centres you are authorised for.

    Each entry contains the cluster name, its enabled AI zone URLs and the number
    of zones found. Use it to confirm which regions a Notebook can run in.
    """
    return await get_client().list_centers()


@mcp.tool()
async def list_notebooks() -> list[dict[str, Any]]:
    """List Notebook instances across every enabled SCNet AI zone.

    Sensitive fields such as ``sshPassword`` are removed from the returned
    records; each row carries the ``cluster`` it belongs to.
    """
    return await get_client().list_notebooks()


@mcp.tool()
async def get_notebook_status(notebook_id: str | None = None) -> dict[str, Any]:
    """Get the detail and current status of one Notebook.

    Args:
        notebook_id: Notebook id; falls back to ``SCNET_NOTEBOOK_ID`` when omitted.
    """
    return await get_client().get_notebook_status(notebook_id)


@mcp.tool()
async def start_notebook(
    notebook_id: str | None = None,
    wait: bool = False,
    timeout: int = 300,
    interval: int = 10,
) -> dict[str, Any]:
    """Start a Notebook, trying the regional AI, regional AC, then gateway endpoints.

    Args:
        notebook_id: Notebook id; falls back to ``SCNET_NOTEBOOK_ID`` when omitted.
        wait: When true, block until the Notebook reports ``Running``.
        timeout: Maximum seconds to wait when ``wait`` is true.
        interval: Seconds between status polls while waiting.
    """
    return await get_client().start_notebook(
        notebook_id, wait=wait, timeout=timeout, interval=interval
    )


@mcp.tool()
async def stop_notebook(
    notebook_id: str | None = None,
    save_env: bool = False,
    wait: bool = False,
    timeout: int = 180,
    interval: int = 10,
) -> dict[str, Any]:
    """Stop a Notebook, trying the regional AC, regional AI, then gateway endpoints.

    Args:
        notebook_id: Notebook id; falls back to ``SCNET_NOTEBOOK_ID`` when omitted.
        save_env: Ask SCNet to preserve the environment image (``saveEnv=true``).
        wait: When true, block until the Notebook reports ``Terminated``.
        timeout: Maximum seconds to wait when ``wait`` is true.
        interval: Seconds between status polls while waiting.
    """
    return await get_client().stop_notebook(
        notebook_id, save_env=save_env, wait=wait, timeout=timeout, interval=interval
    )


@mcp.tool()
async def wait_notebook_status(
    target_status: Literal["Running", "Terminated"],
    notebook_id: str | None = None,
    timeout: int = 300,
    interval: int = 10,
) -> dict[str, Any]:
    """Poll a Notebook until it reaches ``Running`` or ``Terminated``.

    Args:
        target_status: Status to wait for, either ``Running`` or ``Terminated``.
        notebook_id: Notebook id; falls back to ``SCNET_NOTEBOOK_ID`` when omitted.
        timeout: Maximum seconds to wait before raising a timeout error.
        interval: Seconds between status polls.
    """
    return await get_client().wait_notebook_status(
        target_status, notebook_id, timeout=timeout, interval=interval
    )


def run_server(*, transport: str = "stdio") -> None:
    """Run the MCP server on the given transport (STDIO by default)."""
    mcp.run(transport=transport)  # type: ignore[arg-type]
