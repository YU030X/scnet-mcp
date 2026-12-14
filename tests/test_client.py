"""Unit tests for the SCNet client: signing, caching, fallbacks and sanitisation."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
import respx

from scnet_mcp.client import (
    CENTER_URL,
    TOKEN_URL,
    SCNetAuthError,
    SCNetClient,
    SCNetError,
    SCNetNotFoundError,
    SCNetTimeoutError,
    sign_request,
)
from scnet_mcp.config import SCNetSettings, default_config_path

AI_BASE = "https://ai-a.scnet.cn"
DETAIL_URL = f"{AI_BASE}/ai/openapi/v2/notebook/detail?notebookId=nb-1"
LIST_URL = f"{AI_BASE}/ai/openapi/v2/notebook/list?page=1&size=50"
START_AI_URL = f"{AI_BASE}/ai/openapi/v2/notebook/actions/start"
START_AC_URL = f"{AI_BASE}/ac/openapi/v2/notebook/actions/start"
STOP_AC_URL = f"{AI_BASE}/ac/openapi/v2/notebook/actions/stop"
STOP_AI_URL = f"{AI_BASE}/ai/openapi/v2/notebook/actions/stop"


def token_payload(cluster: str = "center-a", token: str = "tok-a") -> dict:
    return {"code": 0, "data": [{"clusterName": cluster, "token": token}]}


def center_payload() -> dict:
    return {
        "code": 0,
        "data": [
            {
                "aiUrls": [
                    {"url": f"{AI_BASE}/", "enable": True},
                    {"url": "https://ai-disabled.scnet.cn", "enable": False},
                ]
            }
        ],
    }


def detail_payload(status: str, **extra: object) -> dict:
    data = {
        "id": "nb-1",
        "notebookName": "dev",
        "notebookStatus": status,
        "sshPassword": "super-secret",
        "serviceIp": "10.0.0.1",
    }
    data.update(extra)
    return {"code": 0, "data": data}


def ok_payload(**data: object) -> dict:
    return {"code": 0, "data": data}


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in (
        "SCNET_USERNAME",
        "SCNET_ACCESS_KEY",
        "SCNET_SECRET_KEY",
        "SCNET_NOTEBOOK_ID",
        "SCNET_CONFIG_FILE",
        "SCNET_ENV_FILE",
    ):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def settings() -> SCNetSettings:
    return SCNetSettings(
        username="alice",
        access_key="AK_TEST",
        secret_key="SK_TEST",
        _env_file=None,
    )


@pytest.fixture
async def client(settings: SCNetSettings):
    instance = SCNetClient(settings)
    try:
        yield instance
    finally:
        await instance.aclose()


def mock_auth() -> tuple[respx.Route, respx.Route]:
    return respx.post(TOKEN_URL), respx.get(CENTER_URL)


def test_signature_known_vector() -> None:
    """HMAC-SHA256 over sorted compact JSON must match the SCNet OpenAPI 2.0 specification."""
    ts, signature = sign_request("alice", "AK_TEST", "SK_TEST", 1700000000)
    assert ts == "1700000000"
    assert signature == "24b08a92a9003a0e90f584adc5303f6c11f49ec5138d3e1276dda1416d25593e"


@respx.mock
async def test_token_request_headers_match_signature(client: SCNetClient) -> None:
    token_route, center_route = mock_auth()
    token_route.mock(return_value=httpx.Response(200, json=token_payload()))
    center_route.mock(return_value=httpx.Response(200, json=center_payload()))

    await client.list_centers()

    request = token_route.calls[0].request
    timestamp = request.headers["timestamp"]
    expected_ts, expected_signature = sign_request(
        "alice", "AK_TEST", "SK_TEST", timestamp
    )
    assert request.headers["user"] == "alice"
    assert request.headers["accessKey"] == "AK_TEST"
    assert expected_ts == timestamp
    assert request.headers["signature"] == expected_signature
    assert json.loads(request.content) == {}


@respx.mock
async def test_discovery_lists_enabled_ai_zones(client: SCNetClient) -> None:
    token_route, center_route = mock_auth()
    token_route.mock(return_value=httpx.Response(200, json=token_payload()))
    center_route.mock(return_value=httpx.Response(200, json=center_payload()))

    centers = await client.list_centers()

    assert centers == [{"cluster": "center-a", "aiUrls": [AI_BASE], "zoneCount": 1}]


@respx.mock
async def test_tokens_and_endpoints_are_cached(client: SCNetClient) -> None:
    token_route, center_route = mock_auth()
    token_route.mock(return_value=httpx.Response(200, json=token_payload()))
    center_route.mock(return_value=httpx.Response(200, json=center_payload()))
    respx.get(LIST_URL).mock(
        return_value=httpx.Response(200, json=ok_payload(records=[{"id": "nb-1"}]))
    )

    await client.list_notebooks()
    await client.list_notebooks()
    await client.list_centers()

    assert token_route.call_count == 1
    assert center_route.call_count == 1


@respx.mock
async def test_auth_failure_refreshes_cache_and_retries(client: SCNetClient) -> None:
    token_route, center_route = mock_auth()
    token_route.mock(return_value=httpx.Response(200, json=token_payload()))
    center_route.side_effect = [
        httpx.Response(401, json={"code": 401, "msg": "token expired"}),
        httpx.Response(200, json=center_payload()),
    ]

    centers = await client.list_centers()

    assert centers[0]["cluster"] == "center-a"
    assert token_route.call_count == 2
    assert center_route.call_count == 2


def test_missing_credentials_raise_auth_error() -> None:
    with pytest.raises(SCNetAuthError, match="SCNET_USERNAME"):
        SCNetClient(SCNetSettings(_env_file=None))


@respx.mock
async def test_list_notebooks_strips_ssh_password(client: SCNetClient) -> None:
    token_route, center_route = mock_auth()
    token_route.mock(return_value=httpx.Response(200, json=token_payload()))
    center_route.mock(return_value=httpx.Response(200, json=center_payload()))
    respx.get(LIST_URL).mock(
        return_value=httpx.Response(
            200,
            json=ok_payload(
                records=[
                    {
                        "id": "nb-1",
                        "notebookName": "dev",
                        "notebookStatus": "Running",
                        "sshPassword": "super-secret",
                        "sshUrl": "ssh://root@10.0.0.1:22",
                        "token": "leaked-token",
                    }
                ]
            ),
        )
    )

    rows = await client.list_notebooks()

    assert len(rows) == 1
    row = rows[0]
    assert row["cluster"] == "center-a"
    assert row["id"] == "nb-1"
    assert row["sshUrl"] == "ssh://root@10.0.0.1:22"
    assert "sshPassword" not in row
    assert "token" not in row


@respx.mock
async def test_list_notebooks_deduplicates_across_multiple_ai_urls(client: SCNetClient) -> None:
    respx.post(TOKEN_URL).mock(return_value=httpx.Response(200, json=token_payload()))
    respx.get(CENTER_URL).mock(
        return_value=httpx.Response(
            200,
            json={
                "code": 0,
                "data": [
                    {
                        "aiUrls": [
                            {"url": "https://ai-a.scnet.cn:65051", "enable": True},
                            {"url": "https://ai-a.scnet.cn:65052", "enable": True},
                        ]
                    }
                ],
            },
        )
    )
    record = {"id": "nb-dup", "notebookStatus": "Terminated"}
    for port in (65051, 65052):
        respx.get(
            f"https://ai-a.scnet.cn:{port}/ai/openapi/v2/notebook/list?page=1&size=50"
        ).mock(return_value=httpx.Response(200, json={"code": 0, "data": {"records": [record]}}))

    rows = await client.list_notebooks()

    assert len(rows) == 1
    assert rows[0]["id"] == "nb-dup"


@respx.mock
async def test_get_notebook_status_strips_sensitive_fields(client: SCNetClient) -> None:
    token_route, center_route = mock_auth()
    token_route.mock(return_value=httpx.Response(200, json=token_payload()))
    center_route.mock(return_value=httpx.Response(200, json=center_payload()))
    respx.get(DETAIL_URL).mock(
        return_value=httpx.Response(
            200,
            json=detail_payload("Running", env={"accessKey": "AK_TEST", "HOME": "/root"}),
        )
    )

    detail = await client.get_notebook_status("nb-1")

    assert detail["notebookStatus"] == "Running"
    assert detail["cluster"] == "center-a"
    assert detail["env"] == {"HOME": "/root"}
    assert "sshPassword" not in detail


@respx.mock
async def test_get_notebook_status_uses_default_id_from_env(
    settings: SCNetSettings,
) -> None:
    settings = settings.model_copy(update={"notebook_id": "nb-1"})
    instance = SCNetClient(settings)
    token_route, center_route = mock_auth()
    token_route.mock(return_value=httpx.Response(200, json=token_payload()))
    center_route.mock(return_value=httpx.Response(200, json=center_payload()))
    respx.get(DETAIL_URL).mock(return_value=httpx.Response(200, json=detail_payload("Running")))

    detail = await instance.get_notebook_status()

    assert detail["id"] == "nb-1"
    await instance.aclose()


@respx.mock
async def test_get_notebook_status_requires_an_id(client: SCNetClient) -> None:
    token_route, center_route = mock_auth()
    token_route.mock(return_value=httpx.Response(200, json=token_payload()))
    center_route.mock(return_value=httpx.Response(200, json=center_payload()))

    with pytest.raises(SCNetError, match="Missing notebook id"):
        await client.get_notebook_status()


@respx.mock
async def test_get_notebook_status_not_found(client: SCNetClient) -> None:
    token_route, center_route = mock_auth()
    token_route.mock(return_value=httpx.Response(200, json=token_payload()))
    center_route.mock(return_value=httpx.Response(200, json=center_payload()))
    respx.get(DETAIL_URL).mock(
        return_value=httpx.Response(200, json={"code": 404, "msg": "not found"})
    )

    with pytest.raises(SCNetNotFoundError, match="nb-1"):
        await client.get_notebook_status("nb-1")


@respx.mock
async def test_start_notebook_falls_back_to_regional_ac_url(client: SCNetClient) -> None:
    token_route, center_route = mock_auth()
    token_route.mock(return_value=httpx.Response(200, json=token_payload()))
    center_route.mock(return_value=httpx.Response(200, json=center_payload()))
    respx.get(DETAIL_URL).mock(
        return_value=httpx.Response(200, json=detail_payload("Terminated"))
    )
    respx.post(START_AI_URL).mock(
        return_value=httpx.Response(200, json={"code": 1001, "msg": "unsupported"})
    )
    ac_route = respx.post(START_AC_URL).mock(
        return_value=httpx.Response(200, json=ok_payload(success=True))
    )

    result = await client.start_notebook("nb-1")

    assert result["url"] == START_AC_URL
    assert result["cluster"] == "center-a"
    assert result["notebookId"] == "nb-1"
    assert "notebook" not in result
    assert ac_route.call_count == 1
    assert json.loads(ac_route.calls[0].request.content) == {"notebookId": "nb-1"}


@respx.mock
async def test_start_notebook_with_wait_until_running(client: SCNetClient) -> None:
    token_route, center_route = mock_auth()
    token_route.mock(return_value=httpx.Response(200, json=token_payload()))
    center_route.mock(return_value=httpx.Response(200, json=center_payload()))
    respx.post(START_AI_URL).mock(return_value=httpx.Response(200, json=ok_payload()))
    respx.get(DETAIL_URL).side_effect = [
        httpx.Response(200, json=detail_payload("Terminated")),
        httpx.Response(200, json=detail_payload("Starting")),
        httpx.Response(200, json=detail_payload("Running")),
    ]

    result = await client.start_notebook("nb-1", wait=True, timeout=30, interval=0)

    assert result["notebook"]["notebookStatus"] == "Running"
    assert "sshPassword" not in result["notebook"]


@respx.mock
async def test_start_notebook_raises_when_all_urls_fail(client: SCNetClient) -> None:
    token_route, center_route = mock_auth()
    token_route.mock(return_value=httpx.Response(200, json=token_payload()))
    center_route.mock(return_value=httpx.Response(200, json=center_payload()))
    respx.get(DETAIL_URL).mock(
        return_value=httpx.Response(200, json=detail_payload("Terminated"))
    )
    for url in (
        START_AI_URL,
        START_AC_URL,
        "https://www.scnet.cn/ac/openapi/v2/notebook/actions/start",
    ):
        respx.post(url).mock(return_value=httpx.Response(200, json={"code": 500, "msg": "boom"}))

    with pytest.raises(SCNetError, match="Failed to start notebook nb-1"):
        await client.start_notebook("nb-1")


@respx.mock
async def test_stop_notebook_passes_save_env_and_falls_back(client: SCNetClient) -> None:
    token_route, center_route = mock_auth()
    token_route.mock(return_value=httpx.Response(200, json=token_payload()))
    center_route.mock(return_value=httpx.Response(200, json=center_payload()))
    respx.get(DETAIL_URL).mock(return_value=httpx.Response(200, json=detail_payload("Running")))
    respx.post(STOP_AC_URL).mock(
        return_value=httpx.Response(200, json={"code": 1001, "msg": "unsupported"})
    )
    ai_route = respx.post(STOP_AI_URL).mock(
        return_value=httpx.Response(200, json=ok_payload(success=True))
    )

    result = await client.stop_notebook("nb-1", save_env=True)

    assert result["url"] == STOP_AI_URL
    assert result["saveEnv"] == "true"
    body = json.loads(ai_route.calls[0].request.content)
    assert body == {"notebookId": "nb-1", "saveEnv": "true"}


@respx.mock
async def test_stop_notebook_with_wait_until_terminated(client: SCNetClient) -> None:
    token_route, center_route = mock_auth()
    token_route.mock(return_value=httpx.Response(200, json=token_payload()))
    center_route.mock(return_value=httpx.Response(200, json=center_payload()))
    respx.post(STOP_AC_URL).mock(return_value=httpx.Response(200, json=ok_payload()))
    respx.get(DETAIL_URL).side_effect = [
        httpx.Response(200, json=detail_payload("Running")),
        httpx.Response(200, json=detail_payload("Terminating")),
        httpx.Response(200, json=detail_payload("Terminated")),
    ]

    result = await client.stop_notebook("nb-1", wait=True, timeout=30, interval=0)

    assert result["notebook"]["notebookStatus"] == "Terminated"
    assert result["saveEnv"] == "false"


@respx.mock
async def test_wait_notebook_status_polls_until_target(client: SCNetClient) -> None:
    token_route, center_route = mock_auth()
    token_route.mock(return_value=httpx.Response(200, json=token_payload()))
    center_route.mock(return_value=httpx.Response(200, json=center_payload()))
    detail_route = respx.get(DETAIL_URL)
    detail_route.side_effect = [
        httpx.Response(200, json=detail_payload("Starting")),
        httpx.Response(200, json=detail_payload("Starting")),
        httpx.Response(200, json=detail_payload("Running")),
    ]

    detail = await client.wait_notebook_status("Running", "nb-1", timeout=30, interval=0)

    assert detail["notebookStatus"] == "Running"
    assert detail_route.call_count == 3


@respx.mock
async def test_wait_notebook_status_times_out(client: SCNetClient) -> None:
    token_route, center_route = mock_auth()
    token_route.mock(return_value=httpx.Response(200, json=token_payload()))
    center_route.mock(return_value=httpx.Response(200, json=center_payload()))
    respx.get(DETAIL_URL).mock(
        return_value=httpx.Response(200, json=detail_payload("Starting"))
    )

    with pytest.raises(SCNetTimeoutError, match="last status=Starting"):
        await client.wait_notebook_status("Running", "nb-1", timeout=0, interval=0)


async def test_wait_notebook_status_rejects_unknown_target(client: SCNetClient) -> None:
    with pytest.raises(SCNetError, match="Unsupported target status"):
        await client.wait_notebook_status("Sleeping", "nb-1")  # type: ignore[arg-type]


def test_settings_auto_creates_user_config_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))

    settings = SCNetSettings.load()
    cfg = default_config_path()

    assert cfg == tmp_path / ".scnet-mcp" / ".config"
    assert cfg.is_file()
    content = cfg.read_text(encoding="utf-8")
    assert "SCNET_USERNAME=" in content
    assert settings.missing_fields() == [
        "SCNET_USERNAME",
        "SCNET_ACCESS_KEY",
        "SCNET_SECRET_KEY",
    ]


def test_settings_loads_existing_user_config_without_overwriting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    cfg = tmp_path / ".scnet-mcp" / ".config"
    cfg.parent.mkdir(parents=True)
    cfg.write_text(
        "SCNET_USERNAME=alice\nSCNET_ACCESS_KEY=AK_HOME\n"
        "SCNET_SECRET_KEY=SK_HOME\nSCNET_NOTEBOOK_ID=nb-home\n",
        encoding="utf-8",
    )

    settings = SCNetSettings.load()

    assert settings.username == "alice"
    assert settings.access_key_value == "AK_HOME"
    assert settings.secret_key_value == "SK_HOME"
    assert settings.notebook_id == "nb-home"
    assert settings.missing_fields() == []


def test_settings_load_credentials_from_config_file_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg_file = tmp_path / "custom.config"
    cfg_file.write_text(
        "SCNET_USERNAME=bob\nSCNET_ACCESS_KEY=AK_CUSTOM\n"
        "SCNET_SECRET_KEY=SK_CUSTOM\nSCNET_NOTEBOOK_ID=nb-9\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("SCNET_CONFIG_FILE", str(cfg_file))

    settings = SCNetSettings.load()

    assert settings.username == "bob"
    assert settings.access_key_value == "AK_CUSTOM"
    assert settings.secret_key_value == "SK_CUSTOM"
    assert settings.notebook_id == "nb-9"
    assert settings.missing_fields() == []


def test_blank_notebook_id_becomes_none(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCNET_NOTEBOOK_ID", "   ")

    assert SCNetSettings(_env_file=None).notebook_id is None
