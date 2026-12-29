"""execute_luau with the main-thread guard from the tool description."""

from __future__ import annotations

import json
from typing import Any

from rblx_mcp_server.errors import EditError, ToolFailed, UnyieldingLuau
from rblx_mcp_server.luau_gen import json_exec, json_query, yield_risk
from rblx_mcp_server.parsers import extract_json
from rblx_mcp_server.session import Session


class LuauService:
    def __init__(self, session: Session) -> None:
        self.session = session

    def run(
        self,
        code: str,
        *,
        datamodel: str | None = None,
        allow_unyielding: bool = False,
        timeout: float | None = None,
        undo_name: str | None = None,
    ) -> str:
        warning = yield_risk(code)
        if warning and not allow_unyielding:
            raise UnyieldingLuau(warning)
        if timeout is not None and (timeout <= 0 or timeout > 900):
            raise EditError("execute_luau timeout must be between 0 and 900 seconds.")
        if undo_name:
            from rblx_mcp_server.luau_gen import wrap_undo_recording

            code = wrap_undo_recording(code, undo_name)
        arguments: dict[str, Any] = {"code": code}
        if timeout is not None:
            arguments["timeout"] = timeout
        result = self.session.call("execute_luau", arguments, datamodel=datamodel, timeout=timeout)
        self.session.invalidate_state()
        return result.text

    def query(self, expression: str, *, datamodel: str | None = None) -> Any:
        """Evaluate one Luau expression and JSON-decode the structured result."""
        raw = self.run(json_query(expression), datamodel=datamodel, allow_unyielding=True)
        payload = extract_json(raw)
        if not isinstance(payload, dict):
            raise ToolFailed("execute_luau", raw)
        if payload.get("ok") is False:
            raise ToolFailed("execute_luau", str(payload.get("error") or raw))
        return payload.get("value")

    def run_structured(
        self,
        code: str,
        *,
        datamodel: str | None = None,
        allow_unyielding: bool = False,
        timeout: float | None = None,
        undo_name: str | None = None,
    ) -> Any:
        """Run a Luau expression or block and return JSON-decoded structured output."""
        warning = yield_risk(code)
        if warning and not allow_unyielding:
            raise UnyieldingLuau(warning)
        wrapped = json_exec(code)
        raw = self.run(
            wrapped,
            datamodel=datamodel,
            allow_unyielding=True,
            timeout=timeout,
            undo_name=undo_name,
        )
        payload = extract_json(raw)
        if not isinstance(payload, dict):
            raise ToolFailed("execute_luau", raw)
        if payload.get("ok") is False:
            raise ToolFailed("execute_luau", str(payload.get("error") or raw))
        if "values" in payload:
            return {"values": payload["values"]}
        return {"value": payload.get("value")}

    def run_json(
        self,
        code: str,
        *,
        datamodel: str | None = None,
        allow_unyielding: bool = False,
        timeout: float | None = None,
    ) -> Any:
        text = self.run(code, datamodel=datamodel, allow_unyielding=allow_unyielding, timeout=timeout)
        value = extract_json(text)
        if isinstance(value, str):
            try:
                return json.loads(value)
            except json.JSONDecodeError:
                return value
        return value if value is not None else text
