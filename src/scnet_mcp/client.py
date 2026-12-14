"""Async SCNet OpenAPI 2.0 client for Notebook lifecycle operations."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
import urllib.parse
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal, TypeVar

import httpx

from .config import SCNetSettings, default_config_path

__all__ = [
    "AIEndpoint",
    "SCNetAuthError",
    "SCNetClient",
    "SCNetError",
    "SCNetNotFoundError",
    "SCNetTimeoutError",
    "strip_sensitive",
]

TOKEN_URL = "https://api.scnet.cn/api/user/v3/tokens"
CENTER_URL = "https://www.scnet.cn/ac/openapi/v2/center"
GATEWAY_BASE = "https://www.scnet.cn"

START_PATH = "/openapi/v2/notebook/actions/start"
STOP_PATH = "/openapi/v2/notebook/actions/stop"
NOTEBOOK_PREFIX = "/ai"
PROJECT_PREFIX = "/ac"

USER_AGENT = "scnet-mcp/0.1.0"

#: Keys (normalised, lowercase, separators removed) never returned to callers.
SENSITIVE_KEYS = frozenset(
    {
        "sspassword",
        "sshpassword",
        "password",
        "passwd",
        "token",
        "accesstoken",
        "refreshtoken",
        "accesskey",
        "secretkey",
        "signature",
        "privatekey",
        "credential",
        "credentials",
    }
)

T = TypeVar("T")


class SCNetError(RuntimeError):
    """Any SCNet or transport level failure."""


class SCNetAuthError(SCNetError):
    """Credentials rejected or absent."""


class SCNetNotFoundError(SCNetError):
    """The requested Notebook does not exist in any enabled AI zone."""


class SCNetTimeoutError(SCNetError):
    """The Notebook did not reach the expected status in time."""


def sign_request(
    user: str, access_key: str, secret_key: str, timestamp: int | str
) -> tuple[str, str]:
    """Return ``(timestamp, signature)`` for the SCNet AK/SK HMAC-SHA256 scheme."""
    ts = str(timestamp)
    payload = json.dumps(
        {"accessKey": access_key, "timestamp": ts, "user": user},
        separators=(",", ":"),
        sort_keys=True,
    )
    signature = hmac.new(
        secret_key.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return ts, signature


def _is_sensitive_key(key: str) -> bool:
    normalised = key.replace("_", "").replace("-", "").lower()
    return (
        normalised in SENSITIVE_KEYS
        or normalised.endswith("password")
        or normalised.endswith("secret")
        or normalised.endswith("token")
    )


def strip_sensitive(value: Any) -> Any:
    """Recursively drop credential fields (``sshPassword`` and friends)."""
    if isinstance(value, dict):
        return {k: strip_sensitive(v) for k, v in value.items() if not _is_sensitive_key(str(k))}
    if isinstance(value, list):
        return [strip_sensitive(item) for item in value]
    return value


def _as_list(data: Any) -> list[Any]:
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        return [data]
    return []


@dataclass(frozen=True)
class AIEndpoint:
    """An enabled AI zone URL bound to the cluster token that authorises it."""

    cluster: str
    base_url: str
    token: str = field(repr=False)

    def url(self, path: str) -> str:
        return f"{self.base_url}{path}"


@dataclass
class _Discovery:
    clusters: list[dict[str, Any]]
    endpoints: list[AIEndpoint]
    expires_at: float


class SCNetClient:
    """Talks to the SCNet OpenAPI 2.0 Notebook endpoints.

    Tokens and discovered AI zone URLs are cached in memory for a short TTL so
    that a burst of tool calls does not re-authenticate every time.
    """

    def __init__(
        self,
        settings: SCNetSettings | None = None,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.settings = settings if settings is not None else SCNetSettings.load()
        missing = self.settings.missing_fields()
        if missing:
            raise SCNetAuthError(
                "Missing SCNet credentials: "
                + ", ".join(missing)
                + f". Fill in {default_config_path()} or set them in the environment."
            )
        self._http_client = http_client
        self._owns_http_client = http_client is None
        self._token_cache: tuple[list[dict[str, Any]], float] | None = None
        self._discovery_cache: _Discovery | None = None

    # -- plumbing ---------------------------------------------------------

    @property
    def http(self) -> httpx.AsyncClient:
        if self._http_client is None:
            self._http_client = httpx.AsyncClient(
                timeout=self.settings.request_timeout,
                headers={"Accept": "application/json", "User-Agent": USER_AGENT},
            )
        return self._http_client

    async def aclose(self) -> None:
        if self._http_client is not None and self._owns_http_client:
            await self._http_client.aclose()
            self._http_client = None

    async def __aenter__(self) -> SCNetClient:
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.aclose()

    def reset_cache(self) -> None:
        """Forget cached tokens and endpoints (next call re-authenticates)."""
        self._token_cache = None
        self._discovery_cache = None

    async def _request(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        try:
            response = await self.http.request(method, url, headers=headers, json=body)
        except httpx.HTTPError as exc:
            raise SCNetError(f"{method} {url} failed: {exc}") from exc
        if response.status_code in (401, 403):
            raise SCNetAuthError(
                f"SCNet authentication failed (HTTP {response.status_code}) on {method} {url}"
            )
        if response.status_code >= 400:
            raise SCNetError(
                f"HTTP {response.status_code} on {method} {url}: {response.text[:300]}"
            )
        try:
            payload = response.json()
        except ValueError as exc:  # pragma: no cover - defensive
            raise SCNetError(f"Invalid JSON from {method} {url}") from exc
        if not isinstance(payload, dict):
            raise SCNetError(f"Unexpected payload type from {method} {url}")
        return payload

    async def _api(
        self, method: str, url: str, *, token: str, body: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        payload = await self._request(method, url, headers={"token": token}, body=body)
        if str(payload.get("code")) != "0":
            raise SCNetError(
                f"SCNet API error on {method} {url}: "
                f"code={payload.get('code')} msg={payload.get('msg')}"
            )
        return payload

    async def _retry_auth(self, operation: Callable[[], Awaitable[T]]) -> T:
        try:
            return await operation()
        except SCNetAuthError:
            self.reset_cache()
            return await operation()

    # -- tokens and endpoint discovery ------------------------------------

    async def _fetch_tokens(self) -> list[dict[str, Any]]:
        ts, signature = sign_request(
            self.settings.username,
            self.settings.access_key_value,
            self.settings.secret_key_value,
            int(time.time()),
        )
        headers = {
            "user": self.settings.username,
            "accessKey": self.settings.access_key_value,
            "timestamp": ts,
            "signature": signature,
            "Content-Type": "application/json",
        }
        payload = await self._request("POST", TOKEN_URL, headers=headers, body={})
        if str(payload.get("code")) != "0":
            raise SCNetAuthError(
                f"SCNet token request failed: code={payload.get('code')} msg={payload.get('msg')}"
            )
        tokens = [
            item
            for item in _as_list(payload.get("data"))
            if isinstance(item, dict) and item.get("token")
        ]
        if not tokens:
            raise SCNetAuthError("SCNet returned no usable cluster tokens")
        return tokens

    async def _tokens(self, *, force: bool = False) -> list[dict[str, Any]]:
        now = time.monotonic()
        if not force and self._token_cache is not None:
            cached, expires_at = self._token_cache
            if now < expires_at:
                return cached
        tokens = await self._fetch_tokens()
        self._token_cache = (tokens, now + self.settings.token_ttl)
        return tokens

    async def _discover(self, *, force: bool = False) -> _Discovery:
        now = time.monotonic()
        if (
            not force
            and self._discovery_cache is not None
            and now < self._discovery_cache.expires_at
        ):
            return self._discovery_cache

        tokens = await self._tokens(force=force)
        clusters: list[dict[str, Any]] = []
        endpoints: list[AIEndpoint] = []
        seen: set[tuple[str, str]] = set()

        for item in tokens:
            token = str(item.get("token") or "")
            cluster = str(item.get("clusterName") or item.get("clusterId") or "")
            if not token:
                continue
            try:
                payload = await self._request("GET", CENTER_URL, headers={"token": token})
            except SCNetAuthError:
                self.reset_cache()
                raise
            except SCNetError:
                continue
            if str(payload.get("code")) != "0":
                continue

            zones = [zone for zone in _as_list(payload.get("data")) if isinstance(zone, dict)]
            cluster_urls: list[str] = []
            for zone in zones:
                raw_urls = zone.get("aiUrls") or []
                if isinstance(raw_urls, str):
                    raw_urls = [{"url": raw_urls, "enable": True}]
                for entry in _as_list(raw_urls):
                    if isinstance(entry, str):
                        entry = {"url": entry, "enable": True}
                    if not isinstance(entry, dict):
                        continue
                    url = str(entry.get("url") or "").rstrip("/")
                    if not url or str(entry.get("enable", True)).lower() == "false":
                        continue
                    if url not in cluster_urls:
                        cluster_urls.append(url)
                    key = (cluster, url)
                    if key in seen:
                        continue
                    seen.add(key)
                    endpoints.append(AIEndpoint(cluster=cluster, base_url=url, token=token))
            clusters.append(
                {"cluster": cluster, "aiUrls": cluster_urls, "zoneCount": len(zones)}
            )

        discovery = _Discovery(
            clusters=clusters,
            endpoints=endpoints,
            expires_at=now + self.settings.discovery_ttl,
        )
        self._discovery_cache = discovery
        return discovery

    async def _endpoints(self, *, force: bool = False) -> list[AIEndpoint]:
        discovery = await self._discover(force=force)
        if not discovery.endpoints:
            raise SCNetError(
                "No enabled AI zone URLs discovered. Check that your SCNet account is "
                "authorised for at least one AI centre."
            )
        return discovery.endpoints

    # -- notebook helpers -------------------------------------------------

    def _require_notebook_id(self, notebook_id: str | None) -> str:
        candidate = (notebook_id or self.settings.notebook_id or "").strip()
        if not candidate:
            raise SCNetError(
                "Missing notebook id: pass notebook_id or set SCNET_NOTEBOOK_ID."
            )
        return candidate

    @staticmethod
    def _detail_path(notebook_id: str) -> str:
        quoted = urllib.parse.quote(notebook_id)
        return f"{NOTEBOOK_PREFIX}/openapi/v2/notebook/detail?notebookId={quoted}"

    async def _find_zone(self, notebook_id: str) -> tuple[AIEndpoint, dict[str, Any]]:
        errors: list[str] = []
        for endpoint in await self._endpoints():
            try:
                payload = await self._api(
                    "GET", endpoint.url(self._detail_path(notebook_id)), token=endpoint.token
                )
            except SCNetAuthError:
                raise
            except SCNetError as exc:
                errors.append(f"{endpoint.cluster}: {exc}")
                continue
            detail = payload.get("data")
            if isinstance(detail, dict) and detail:
                return endpoint, detail
            errors.append(f"{endpoint.cluster}: empty detail payload")
        detail_msg = "; ".join(errors) if errors else "no endpoints"
        raise SCNetNotFoundError(
            f"Notebook {notebook_id} not found in any enabled AI zone ({detail_msg})"
        )

    def _require_target_status(
        self, target_status: str
    ) -> Literal["Running", "Terminated"]:
        if target_status == "Running" or target_status == "Terminated":
            return target_status
        raise SCNetError(
            f"Unsupported target status {target_status!r}; expected 'Running' or 'Terminated'"
        )

    # -- public API -------------------------------------------------------

    async def list_centers(self) -> list[dict[str, Any]]:
        """Return authorised SCNet centres with their enabled AI zone URLs."""

        async def operation() -> list[dict[str, Any]]:
            return (await self._discover()).clusters

        return await self._retry_auth(operation)

    async def list_notebooks(self) -> list[dict[str, Any]]:
        """List Notebooks across all enabled AI zones, sensitive fields removed."""

        async def operation() -> list[dict[str, Any]]:
            rows: list[dict[str, Any]] = []
            seen_ids: set[tuple[str, str]] = set()
            for endpoint in await self._endpoints():
                try:
                    payload = await self._api(
                        "GET",
                        endpoint.url(f"{NOTEBOOK_PREFIX}/openapi/v2/notebook/list?page=1&size=50"),
                        token=endpoint.token,
                    )
                except SCNetAuthError:
                    raise
                except SCNetError:
                    continue
                data = payload.get("data")
                records = data.get("records") if isinstance(data, dict) else data
                for record in _as_list(records):
                    if not isinstance(record, dict):
                        continue
                    nb_id = str(record.get("id") or "")
                    if nb_id:
                        key = (endpoint.cluster, nb_id)
                        if key in seen_ids:
                            continue
                        seen_ids.add(key)
                    row = strip_sensitive(record)
                    row["cluster"] = endpoint.cluster
                    rows.append(row)
            return rows

        return await self._retry_auth(operation)

    async def get_notebook_status(self, notebook_id: str | None = None) -> dict[str, Any]:
        """Return the detail of one Notebook with sensitive fields removed."""
        nb = self._require_notebook_id(notebook_id)

        async def operation() -> dict[str, Any]:
            endpoint, detail = await self._find_zone(nb)
            view = strip_sensitive(detail)
            view["cluster"] = endpoint.cluster
            return view

        return await self._retry_auth(operation)

    async def start_notebook(
        self,
        notebook_id: str | None = None,
        *,
        wait: bool = False,
        timeout: int = 300,
        interval: int = 10,
    ) -> dict[str, Any]:
        """Start a Notebook; retries the regional AI, regional AC and gateway URLs."""
        nb = self._require_notebook_id(notebook_id)

        async def operation() -> dict[str, Any]:
            endpoint, _ = await self._find_zone(nb)
            candidates = [
                endpoint.url(f"{NOTEBOOK_PREFIX}{START_PATH}"),
                endpoint.url(f"{PROJECT_PREFIX}{START_PATH}"),
                f"{GATEWAY_BASE}{PROJECT_PREFIX}{START_PATH}",
            ]
            errors: list[str] = []
            for url in candidates:
                try:
                    payload = await self._api(
                        "POST", url, token=endpoint.token, body={"notebookId": nb}
                    )
                except SCNetAuthError:
                    raise
                except SCNetError as exc:
                    errors.append(f"{url}: {exc}")
                    continue
                return {
                    "action": "start",
                    "notebookId": nb,
                    "cluster": endpoint.cluster,
                    "url": url,
                    "response": strip_sensitive(payload),
                }
            raise SCNetError(
                f"Failed to start notebook {nb} via {len(candidates)} URL(s): "
                + "; ".join(errors)
            )

        result = await self._retry_auth(operation)
        if wait:
            detail = await self.wait_notebook_status(
                "Running", nb, timeout=timeout, interval=interval
            )
            result["notebook"] = detail
        return result

    async def stop_notebook(
        self,
        notebook_id: str | None = None,
        *,
        save_env: bool = False,
        wait: bool = False,
        timeout: int = 180,
        interval: int = 10,
    ) -> dict[str, Any]:
        """Stop a Notebook; retries the regional AC, regional AI and gateway URLs."""
        nb = self._require_notebook_id(notebook_id)
        body = {"notebookId": nb, "saveEnv": "true" if save_env else "false"}

        async def operation() -> dict[str, Any]:
            endpoint, _ = await self._find_zone(nb)
            candidates = [
                endpoint.url(f"{PROJECT_PREFIX}{STOP_PATH}"),
                endpoint.url(f"{NOTEBOOK_PREFIX}{STOP_PATH}"),
                f"{GATEWAY_BASE}{PROJECT_PREFIX}{STOP_PATH}",
            ]
            errors: list[str] = []
            for url in candidates:
                try:
                    payload = await self._api("POST", url, token=endpoint.token, body=body)
                except SCNetAuthError:
                    raise
                except SCNetError as exc:
                    errors.append(f"{url}: {exc}")
                    continue
                return {
                    "action": "stop",
                    "notebookId": nb,
                    "cluster": endpoint.cluster,
                    "url": url,
                    "saveEnv": body["saveEnv"],
                    "response": strip_sensitive(payload),
                }
            raise SCNetError(
                f"Failed to stop notebook {nb} via {len(candidates)} URL(s): "
                + "; ".join(errors)
            )

        result = await self._retry_auth(operation)
        if wait:
            detail = await self.wait_notebook_status(
                "Terminated", nb, timeout=timeout, interval=interval
            )
            result["notebook"] = detail
        return result

    async def wait_notebook_status(
        self,
        target_status: Literal["Running", "Terminated"],
        notebook_id: str | None = None,
        *,
        timeout: int = 300,
        interval: int = 10,
    ) -> dict[str, Any]:
        """Poll the Notebook until it reaches ``Running`` or ``Terminated``."""
        nb = self._require_notebook_id(notebook_id)
        target = self._require_target_status(target_status)
        deadline = time.monotonic() + max(timeout, 0)
        while True:
            detail = await self.get_notebook_status(nb)
            if detail.get("notebookStatus") == target:
                return detail
            if time.monotonic() >= deadline:
                raise SCNetTimeoutError(
                    f"Timeout waiting for notebook {nb} to reach {target} "
                    f"after {timeout}s (last status={detail.get('notebookStatus')})"
                )
            await asyncio.sleep(max(interval, 0))
