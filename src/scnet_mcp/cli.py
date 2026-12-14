"""Command line entry point: MCP server by default, one-shot commands otherwise."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from typing import Any

from .client import SCNetClient, SCNetError
from .config import SCNetSettings


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="scnet-mcp",
        description="SCNet OpenAPI 2.0 Notebook MCP server and CLI.",
    )
    sub = parser.add_subparsers(dest="command")

    sub.add_parser("serve", help="Run the MCP server over STDIO (default).")
    sub.add_parser("centers", help="List authorised centres and enabled AI zone URLs.")
    sub.add_parser("list", help="List notebooks across all enabled AI zones.")

    status = sub.add_parser("status", help="Show one notebook's detail and status.")
    _add_notebook_arg(status)

    start = sub.add_parser("start", help="Start a notebook.")
    _add_notebook_arg(start)
    start.add_argument("--wait", action="store_true", help="Wait until the status is Running.")
    _add_wait_args(start, timeout=300)

    stop = sub.add_parser("stop", help="Stop a notebook.")
    _add_notebook_arg(stop)
    stop.add_argument("--save-env", action="store_true", help="Pass saveEnv=true.")
    stop.add_argument("--wait", action="store_true", help="Wait until the status is Terminated.")
    _add_wait_args(stop, timeout=180)

    for name, target in (("wait-running", "Running"), ("wait-stopped", "Terminated")):
        wait_cmd = sub.add_parser(name, help=f"Wait until the notebook is {target}.")
        _add_notebook_arg(wait_cmd)
        _add_wait_args(wait_cmd, timeout=300)

    return parser


def _add_notebook_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--notebook-id",
        default=None,
        help="Notebook id (defaults to SCNET_NOTEBOOK_ID).",
    )


def _add_wait_args(parser: argparse.ArgumentParser, *, timeout: int) -> None:
    parser.add_argument("--timeout", type=int, default=timeout, help="Seconds to wait.")
    parser.add_argument("--interval", type=int, default=10, help="Seconds between polls.")


async def _run_command(args: argparse.Namespace) -> Any:
    settings = SCNetSettings.load()
    async with SCNetClient(settings) as client:
        if args.command == "centers":
            return await client.list_centers()
        if args.command == "list":
            return await client.list_notebooks()
        if args.command == "status":
            return await client.get_notebook_status(args.notebook_id)
        if args.command == "start":
            return await client.start_notebook(
                args.notebook_id, wait=args.wait, timeout=args.timeout, interval=args.interval
            )
        if args.command == "stop":
            return await client.stop_notebook(
                args.notebook_id,
                save_env=args.save_env,
                wait=args.wait,
                timeout=args.timeout,
                interval=args.interval,
            )
        if args.command == "wait-running":
            return await client.wait_notebook_status(
                "Running", args.notebook_id, timeout=args.timeout, interval=args.interval
            )
        if args.command == "wait-stopped":
            return await client.wait_notebook_status(
                "Terminated", args.notebook_id, timeout=args.timeout, interval=args.interval
            )
    raise SystemExit(f"Unknown command: {args.command}")


def main(argv: list[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command in (None, "serve"):
        from .server import run_server

        run_server()
        return 0

    try:
        result = asyncio.run(_run_command(args))
    except SCNetError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:  # pragma: no cover - interactive only
        return 130

    print(json.dumps(result, ensure_ascii=False, indent=2, default=str))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
