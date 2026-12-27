"""Small JSON-RPC client for the XRP Ledger watches (public servers, no key)."""
from __future__ import annotations

from typing import Any

import requests

RIPPLE_EPOCH = 946684800  # 2000-01-01T00:00:00Z
USER_AGENT = "XRPIntelligenceFeed/0.5 (+ledger monitor)"


class RpcError(RuntimeError):
    pass


def validate_servers(servers: object, *, low: int = 2, high: int = 6) -> list[dict[str, str]]:
    if (not isinstance(servers, list) or not low <= len(servers) <= high
            or any(not isinstance(s, dict) or set(s) != {"operator", "url"}
                   or not all(isinstance(v, str) and v.strip() for v in s.values())
                   or not s["url"].startswith("https://") for s in servers)
            or len({s["url"] for s in servers}) != len(servers)):
        raise ValueError(f"servers must be {low} to {high} distinct {{operator, https url}} entries")
    if len({s["operator"] for s in servers}) < 2:
        raise ValueError("servers must come from at least 2 operators")
    return servers


def post_json(session: Any, url: str, body: dict[str, Any], *, timeout: float = 15.0) -> dict[str, Any]:
    try:
        response = session.post(url, json=body, headers={"User-Agent": USER_AGENT}, timeout=timeout)
        if response.status_code != 200:
            raise RpcError(f"HTTP {response.status_code}")
        value = response.json()
    except requests.RequestException as exc:
        raise RpcError(exc.__class__.__name__) from exc
    except ValueError as exc:
        raise RpcError("not JSON") from exc
    if not isinstance(value, dict):
        raise RpcError("unexpected answer")
    return value


def xrpl_call(session: Any, url: str, method: str, params: dict[str, Any], *,
              timeout: float = 15.0) -> dict[str, Any]:
    result = post_json(session, url, {"method": method, "params": [params]}, timeout=timeout).get("result")
    if not isinstance(result, dict):
        raise RpcError("no result")
    if result.get("error"):
        raise RpcError(str(result["error"])[:60])
    return result
