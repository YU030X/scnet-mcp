"""Tests for FastMCP tool registration and tool-to-client delegation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

import scnet_mcp.server as server

EXPECTED_TOOLS = {
    "list_centers",
    "list_notebooks",
    "get_notebook_status",
    "start_notebook",
    "stop_notebook",
    "wait_notebook_status",
}


class FakeClient:
    """Records every call so tests can assert on argument plumbing."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def _record(self, name: str, args: tuple[Any, ...], kwargs: dict[str, Any]) -> dict[str, Any]:
        self.calls.append((name, args, kwargs))
        return {"tool": name, "args": list(args), "kwargs": kwargs}

    async def list_centers(self) -> list[dict[str, Any]]:
        self.calls.append(("list_centers", (), {}))
        return [{"cluster": "center-a", "aiUrls": ["https://ai-a.scnet.cn"], "zoneCount": 1}]

    async def list_notebooks(self) -> list[dict[str, Any]]:
        self.calls.append(("list_notebooks", (), {}))
        return [{"id": "nb-1", "notebookStatus": "Running", "cluster": "center-a"}]

    async def get_notebook_status(self, notebook_id: str | None = None) -> dict[str, Any]:
        return self._record("get_notebook_status", (notebook_id,), {})

    async def start_notebook(
        self,
        notebook_id: str | None = None,
        *,
        wait: bool = False,
        timeout: int = 300,
        interval: int = 10,
    ) -> dict[str, Any]:
        return self._record(
            "start_notebook",
            (notebook_id,),
            {"wait": wait, "timeout": timeout, "interval": interval},
        )

    async def stop_notebook(
        self,
        notebook_id: str | None = None,
        *,
        save_env: bool = False,
        wait: bool = False,
        timeout: int = 180,
        interval: int = 10,
    ) -> dict[str, Any]:
        return self._record(
            "stop_notebook",
            (notebook_id,),
            {
                "save_env": save_env,
                "wait": wait,
                "timeout": timeout,
                "interval": interval,
            },
        )

    async def wait_notebook_status(
        self,
        target_status: str,
        notebook_id: str | None = None,
        *,
        timeout: int = 300,
        interval: int = 10,
    ) -> dict[str, Any]:
        return self._record(
            "wait_notebook_status",
            (target_status, notebook_id),
            {"timeout": timeout, "interval": interval},
        )


@pytest.fixture
def fake_client(monkeypatch: pytest.MonkeyPatch) -> FakeClient:
    client = FakeClient()
    monkeypatch.setattr(server, "_client", client)
    return client


async def test_registers_exactly_the_six_tools() -> None:
    tools = await server.mcp.list_tools()
    assert {tool.name for tool in tools} == EXPECTED_TOOLS


async def test_tools_have_descriptions() -> None:
    tools = {tool.name: tool for tool in await server.mcp.list_tools()}
    for name in EXPECTED_TOOLS:
        assert tools[name].description, f"{name} is missing a docstring"


async def test_list_tools_are_callable_without_arguments(fake_client: FakeClient) -> None:
    assert await server.list_centers() == [
        {"cluster": "center-a", "aiUrls": ["https://ai-a.scnet.cn"], "zoneCount": 1}
    ]
    rows = await server.list_notebooks()
    assert rows[0]["id"] == "nb-1"
    assert [name for name, _, _ in fake_client.calls] == ["list_centers", "list_notebooks"]


async def test_call_tool_returns_structured_content(fake_client: FakeClient) -> None:
    content, structured = await server.mcp.call_tool("list_notebooks", {})

    assert structured == {
        "result": [{"id": "nb-1", "notebookStatus": "Running", "cluster": "center-a"}]
    }
    assert json.loads(content[0].text)["id"] == "nb-1"


async def test_get_notebook_status_passes_id(fake_client: FakeClient) -> None:
    result = await server.get_notebook_status("nb-42")

    assert result["args"] == ["nb-42"]
    assert fake_client.calls == [("get_notebook_status", ("nb-42",), {})]


async def test_start_notebook_passes_wait_options(fake_client: FakeClient) -> None:
    result = await server.start_notebook("nb-42", wait=True, timeout=90, interval=3)

    assert result["kwargs"] == {"wait": True, "timeout": 90, "interval": 3}
    assert fake_client.calls[0][1] == ("nb-42",)


async def test_start_notebook_defaults(fake_client: FakeClient) -> None:
    await server.start_notebook()

    _, args, kwargs = fake_client.calls[0]
    assert args == (None,)
    assert kwargs == {"wait": False, "timeout": 300, "interval": 10}


async def test_stop_notebook_passes_save_env(fake_client: FakeClient) -> None:
    await server.stop_notebook("nb-42", save_env=True, wait=True)

    _, _, kwargs = fake_client.calls[0]
    assert kwargs == {"save_env": True, "wait": True, "timeout": 180, "interval": 10}


async def test_wait_notebook_status_passes_target(fake_client: FakeClient) -> None:
    await server.mcp.call_tool(
        "wait_notebook_status",
        {"target_status": "Terminated", "notebook_id": "nb-42", "timeout": 60, "interval": 5},
    )

    name, args, kwargs = fake_client.calls[0]
    assert name == "wait_notebook_status"
    assert args == ("Terminated", "nb-42")
    assert kwargs == {"timeout": 60, "interval": 5}


async def test_get_client_is_cached_and_closable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    created: list[Any] = []

    class StubClient:
        def __init__(self, settings: Any) -> None:
            created.append(self)

        async def aclose(self) -> None:
            created.append("closed")

    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(server, "_client", None)
    monkeypatch.setattr(server, "SCNetClient", StubClient)

    first = server.get_client()
    second = server.get_client()
    assert first is second
    assert created == [first]

    await server.close_client()
    assert created == [first, "closed"]
    assert server._client is None
