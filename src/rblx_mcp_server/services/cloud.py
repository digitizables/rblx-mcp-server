"""open_cloud_invoke with the permission rules from the Open Cloud MCP guide.

High-risk calls are refused unless the caller passes allow_high_risk=True.
The person at the keyboard still has to enable the scope in Studio. This
guard only stops the agent from firing one by accident.
"""

from __future__ import annotations

import re

from rblx_mcp_server.errors import HighRiskRefused, PermissionDenied, ToolFailed
from rblx_mcp_server.parsers import extract_json
from rblx_mcp_server.session import Session

_HTTP_401_RE = re.compile(
    r"(?:^|\b(?:http(?:/\d(?:\.\d)?)?|status(?:\s+code)?)\s*[:=]?\s*)401\b|\b401\s+unauthorized\b",
    re.IGNORECASE,
)
_HTTP_403_RE = re.compile(
    r"(?:^|\b(?:http(?:/\d(?:\.\d)?)?|status(?:\s+code)?)\s*[:=]?\s*)403\b|\b403\s+forbidden\b",
    re.IGNORECASE,
)
_WAF_CODE_RE = re.compile(r"\b(?:error\s+code|code)\s*[:=]?\s*9009\b", re.IGNORECASE)

_HIGH_RISK_PREFIXES = (
    "universe:write",
    "universe.place:write",
    "universe.place.instance:write",
    "universe-places:write",
    "developer-product:",
    "game-pass:",
    "ad.campaign:",
    "universe.user-restriction:",
    "universe.secret:",
    "universe-datastores.objects:update",
    "universe-datastores.objects:delete",
    "memory-store:",
    "universe-messaging-service:publish",
)

_HIGH_RISK_PATH_BITS = (
    "/publish",
    ":publish",
    "/user-restrictions",
    "/secrets",
    "/developer-products",
    "/game-passes",
)


def assess_cloud_call(method: str, endpoint: str, scopes: list[str] | None, *, allow_high_risk: bool) -> None:
    if not endpoint.startswith("/"):
        raise HighRiskRefused("endpoint must be a path starting with /, not a full URL. Example: /cloud/v2/universes/123")
    if "apis.roblox.com" in endpoint or endpoint.startswith("http"):
        raise HighRiskRefused("Pass the path under https://apis.roblox.com, not the full URL.")
    if allow_high_risk:
        return
    upper = method.upper()
    if upper == "DELETE":
        raise HighRiskRefused("DELETE is refused unless allow_high_risk=True.")
    for scope in scopes or []:
        if any(scope.startswith(prefix) or scope == prefix.rstrip(":") for prefix in _HIGH_RISK_PREFIXES):
            raise HighRiskRefused(
                f"Scope {scope!r} can publish, spend, ban, or write live data. "
                "Enable it in Studio's MCP Permissions, then pass allow_high_risk=True."
            )
    if upper != "GET":
        lowered = endpoint.lower()
        for bit in _HIGH_RISK_PATH_BITS:
            if bit in lowered:
                raise HighRiskRefused(
                    f"{method} {endpoint} looks high-risk ({bit}). Pass allow_high_risk=True after a person confirms it."
                )


class CloudService:
    def __init__(self, session: Session) -> None:
        self.session = session

    def invoke(
        self,
        method: str,
        endpoint: str,
        *,
        body: str | None = None,
        body_encoding: str | None = None,
        scopes: list[str] | None = None,
        files: list[dict] | None = None,
        allow_high_risk: bool = False,
    ) -> dict:
        assess_cloud_call(method, endpoint, scopes, allow_high_risk=allow_high_risk)
        if body_encoding is not None and body_encoding not in ("json", "multipart"):
            raise ValueError(f"body_encoding must be 'json' or 'multipart', got {body_encoding!r}")
        arguments: dict = {
            "method": method.upper(),
            "endpoint": endpoint,
            "scopes": scopes,
            "body": body,
            "bodyEncoding": body_encoding,
            "files": files,
        }
        policy = "read" if method.upper() == "GET" else "mutation"
        try:
            result = self.session.call("open_cloud_invoke", arguments, retry=policy)
        except ToolFailed as exc:
            self._raise_permission(exc)
            if _is_http_401(exc.detail):
                result = self.session.call("open_cloud_invoke", arguments, retry=policy)
            else:
                raise
        if _is_http_401(result.text):
            result = self.session.call("open_cloud_invoke", arguments, retry=policy)
        self._raise_permission(ToolFailed("open_cloud_invoke", result.text) if _denied(result.text) else None)
        payload = extract_json(result.text)
        return payload if isinstance(payload, dict) else {"text": result.text}

    def get_permissions(self, *, experience_id: int | None = None) -> dict:
        """List Assistant permissions (Open Cloud scopes, HTTP allowlist, upload folders)."""
        arguments: dict = {}
        if experience_id is not None:
            arguments["experience_id"] = int(experience_id)
        result = self.session.call("get_permissions", arguments)
        payload = extract_json(result.text)
        return payload if isinstance(payload, dict) else {"text": result.text}

    def request_permission_change(
        self,
        permission: str | None = None,
        *,
        allowed: bool = True,
        reason: str,
        changes: list[dict] | None = None,
        http_domains: list[str] | None = None,
        experience_id: int | None = None,
    ) -> dict:
        """Ask the user in Studio to allow or deny Open Cloud scopes or HTTP domains."""
        if not permission and not changes and http_domains is None:
            raise ValueError("Pass permission, changes, or http_domains to request_permission_change.")
        arguments: dict = {"reason": reason}
        if permission:
            arguments["permission"] = permission
            arguments["allowed"] = bool(allowed)
        if changes is not None:
            arguments["changes"] = changes
        if http_domains is not None:
            arguments["http_domains"] = http_domains
        if experience_id is not None:
            arguments["experience_id"] = int(experience_id)
        result = self.session.call("request_permission_change", arguments)
        payload = extract_json(result.text)
        return payload if isinstance(payload, dict) else {"text": result.text}

    def experience(
        self,
        action: str,
        universe_id: int,
        *,
        place_id: int | None = None,
        updates: dict | None = None,
        allow_high_risk: bool = False,
    ) -> dict:
        """Read or update experience/place metadata via Studio-scoped Open Cloud."""
        import json

        if action == "get":
            endpoint = (
                f"/cloud/v2/universes/{int(universe_id)}/places/{int(place_id)}"
                if place_id is not None
                else f"/cloud/v2/universes/{int(universe_id)}"
            )
            scope = "universe-places:read" if place_id is not None else "universe:read"
            return self.invoke("GET", endpoint, scopes=[scope])
        if action == "update":
            if not updates or not isinstance(updates, dict):
                raise ValueError("updates dict is required for experience action='update'")
            endpoint = (
                f"/cloud/v2/universes/{int(universe_id)}/places/{int(place_id)}"
                if place_id is not None
                else f"/cloud/v2/universes/{int(universe_id)}"
            )
            scope = "universe-places:write" if place_id is not None else "universe:write"
            return self.invoke(
                "PATCH",
                endpoint,
                body=json.dumps(updates),
                scopes=[scope],
                allow_high_risk=allow_high_risk,
            )
        raise ValueError(f"experience action must be 'get' or 'update', got {action!r}")

    def monetization(
        self,
        action: str,
        universe_id: int,
        *,
        kind: str = "developer_product",
        item_id: int | None = None,
        fields: dict | None = None,
        allow_high_risk: bool = False,
    ) -> dict:
        """List, get, create, or update developer products and game passes via Studio-scoped Open Cloud."""
        import json

        if kind not in {"developer_product", "game_pass"}:
            raise ValueError(f"kind must be 'developer_product' or 'game_pass', got {kind!r}")
        resource = "developer-products" if kind == "developer_product" else "game-passes"
        read_scope = "developer-product:read" if kind == "developer_product" else "game-pass:read"
        write_scope = "developer-product:write" if kind == "developer_product" else "game-pass:write"
        base = f"/developer-products/v1/universes/{int(universe_id)}/{resource}" if kind == "developer_product" else f"/game-passes/v1/universes/{int(universe_id)}/{resource}"
        if action == "list":
            return self.invoke("GET", base, scopes=[read_scope])
        if action == "get":
            if item_id is None:
                raise ValueError("item_id is required for monetization action='get'")
            return self.invoke("GET", f"{base}/{int(item_id)}", scopes=[read_scope])
        if action == "create":
            if not fields or not isinstance(fields, dict):
                raise ValueError("fields dict is required for monetization action='create'")
            return self.invoke(
                "POST",
                base,
                body=json.dumps(fields),
                scopes=[write_scope],
                allow_high_risk=allow_high_risk,
            )
        if action == "update":
            if item_id is None or not fields or not isinstance(fields, dict):
                raise ValueError("item_id and fields dict are required for monetization action='update'")
            return self.invoke(
                "PATCH",
                f"{base}/{int(item_id)}",
                body=json.dumps(fields),
                scopes=[write_scope],
                allow_high_risk=allow_high_risk,
            )
        raise ValueError(f"monetization action must be list, get, create, or update, got {action!r}")

    def _raise_permission(self, exc: ToolFailed | None) -> None:
        if exc is None:
            return
        detail = exc.detail
        if _denied(detail):
            raise PermissionDenied(
                detail + " Enable the scope under Assistant, Settings, MCP Permissions. "
                "The agent cannot turn permissions on. Unpublished places cannot use Open Cloud."
            ) from exc


def _json_status(text: str) -> int | None:
    payload = extract_json(text)
    if not isinstance(payload, dict):
        return None
    for key in ("status", "statusCode", "httpStatus", "code"):
        val = payload.get(key)
        if isinstance(val, int) and not isinstance(val, bool):
            return val
        if isinstance(val, str) and val.isdigit():
            return int(val)
    return None


def _is_http_401(text: str) -> bool:
    if _json_status(text) == 401:
        return True
    return _HTTP_401_RE.search(text) is not None


def _is_waf_block(text: str) -> bool:
    lowered = text.lower()
    if "waf blocked request" in lowered:
        return True
    payload = extract_json(text)
    if isinstance(payload, dict):
        for key in ("code", "errorCode", "error_code"):
            val = payload.get(key)
            if val == 9009 or val == "9009":
                return True
        errors = payload.get("errors")
        if isinstance(errors, list):
            for item in errors:
                if isinstance(item, dict) and item.get("code") in (9009, "9009"):
                    return True
    return _WAF_CODE_RE.search(text) is not None


def _denied(text: str) -> bool:
    if _is_waf_block(text):
        return False
    lowered = text.lower()
    return (
        "has not been granted" in lowered
        or _json_status(text) == 403
        or _HTTP_403_RE.search(text) is not None
        or "lacking capability" in lowered
        or "not in the assistant http allowlist" in lowered
        or "studio access to apis is not allowed" in lowered
        or "not in an approved upload" in lowered
    )
