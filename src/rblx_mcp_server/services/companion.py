"""High-level service for plugin-only capabilities backed by RblxMCPCompanion."""

from __future__ import annotations

import base64
import json
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from rblx_mcp_server.companion import (
    CompanionBridge,
    companion_plugin_status,
)
from rblx_mcp_server.errors import EditError
from rblx_mcp_server.paths import script_tool_path
from rblx_mcp_server.session import Session


class CompanionService:
    """Breakpoints, ScriptProfiler, MicroProfiler, and Multiplayer Playtests via CompanionBridge."""

    def __init__(self, session: Session, bridge: CompanionBridge | None = None) -> None:
        self.session = session
        self._bridge = bridge

    @property
    def bridge(self) -> CompanionBridge:
        if self._bridge is None:
            self._bridge = CompanionBridge()
        return self._bridge

    def ensure_started(self) -> CompanionBridge:
        if not self.bridge.is_running:
            self.bridge.start()
        return self.bridge

    def status(self) -> dict[str, Any]:
        bridge = self.ensure_started()
        return {
            "ok": True,
            "plugin": companion_plugin_status(),
            "bridge": {"running": bridge.is_running, "host": bridge.host, "port": bridge.port},
            "peers": bridge.peers(),
        }

    def breakpoints(
        self,
        action: str = "list",
        *,
        script_path: str | None = None,
        line: int | None = None,
        condition: str | None = None,
        log_message: str | None = None,
        continue_execution: bool | None = None,
        enabled: bool = True,
        target: str = "edit",
    ) -> dict[str, Any]:
        if action not in {"list", "set", "remove", "clear"}:
            raise EditError(f"breakpoints action must be list, set, remove, or clear, got {action!r}")
        payload: dict[str, Any] = {"action": action, "enabled": enabled}
        if script_path is not None:
            payload["script_path"] = script_tool_path(script_path)
        if line is not None:
            if line < 1:
                raise EditError("line must be >= 1")
            payload["line"] = int(line)
        if condition is not None:
            payload["condition"] = condition
        if log_message is not None:
            payload["log_message"] = log_message
        if continue_execution is not None:
            payload["continue_execution"] = continue_execution
        return self.ensure_started().request(target, "breakpoints", payload)

    def script_profiler(
        self,
        *,
        target: str = "server",
        duration_ms: int = 1000,
        frequency: int = 1000,
        max_functions: int = 20,
        min_total_us: int = 0,
        filter_text: str | None = None,
        include_native: bool = False,
        include_plugin: bool = False,
    ) -> dict[str, Any]:
        if duration_ms < 100 or duration_ms > 15000:
            raise EditError("duration_ms must be between 100 and 15000")
        payload: dict[str, Any] = {
            "duration_ms": int(duration_ms),
            "frequency": int(frequency),
            "max_functions": int(max_functions),
            "min_total_us": int(min_total_us),
            "include_native": bool(include_native),
            "include_plugin": bool(include_plugin),
        }
        if filter_text:
            payload["filter"] = filter_text
        timeout = (duration_ms / 1000.0) + 15.0
        return self.ensure_started().request(target, "script_profiler", payload, timeout=timeout)

    def micro_profiler(
        self,
        action: str = "capture",
        *,
        target: str = "server",
        duration_ms: int = 1000,
        output_path: str | None = None,
        capture_path: str | None = None,
        max_frames: int = 200,
        spike_frames: int = 5,
    ) -> dict[str, Any]:
        if action not in {"capture", "start", "stop", "analyze"}:
            raise EditError(f"micro_profiler action must be capture, start, stop, or analyze, got {action!r}")
        if action == "analyze":
            if not capture_path:
                raise EditError("capture_path is required when action='analyze'")
            src = Path(capture_path)
            if not src.is_file():
                raise EditError(f"Capture file not found: {capture_path}")
            sidecar = src.with_suffix(".summary.json")
            result: dict[str, Any] = {
                "ok": True,
                "capture_path": str(src),
                "bytes": src.stat().st_size,
            }
            if sidecar.is_file():
                result["summary"] = json.loads(sidecar.read_text(encoding="utf-8"))
            return result

        payload = {
            "action": action,
            "duration_ms": int(duration_ms),
            "max_frames": int(max_frames),
            "spike_frames": int(spike_frames),
        }
        timeout = (duration_ms / 1000.0) + 25.0 if action == "capture" else 30.0
        res = self.ensure_started().request(target, "micro_profiler", payload, timeout=timeout)
        b64 = res.pop("base64", None)
        if isinstance(b64, str) and b64:
            raw = base64.b64decode(b64)
            if output_path:
                dest = Path(output_path)
            else:
                stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
                dest = self.session.context.artifacts / "micro-profiler" / f"{target}-{stamp}.gprx"
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(raw)
            res["capture_path"] = str(dest)
            if isinstance(res.get("summary"), dict):
                dest.with_suffix(".summary.json").write_text(
                    json.dumps(res["summary"], indent=2),
                    encoding="utf-8",
                )
        elif isinstance(res.get("summary"), dict):
            if output_path:
                dest = Path(output_path)
            else:
                stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
                dest = self.session.context.artifacts / "micro-profiler" / f"{target}-{stamp}.json"
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(json.dumps(res["summary"], indent=2), encoding="utf-8")
            dest.with_suffix(".summary.json").write_text(
                json.dumps(res["summary"], indent=2),
                encoding="utf-8",
            )
            res["capture_path"] = str(dest)
        return res

    def multiplayer(
        self,
        action: str = "state",
        *,
        num_players: int = 2,
        test_args: dict[str, Any] | None = None,
        target: str | None = None,
        code: str | None = None,
        count: int = 1,
        wait_seconds: float = 15.0,
    ) -> dict[str, Any]:
        if action not in {"start", "state", "eval", "add_players", "leave_client", "stop"}:
            raise EditError(
                f"multiplayer action must be start, state, eval, add_players, leave_client, or stop, got {action!r}"
            )
        bridge = self.ensure_started()
        if action == "state":
            peers = bridge.peers()
            chosen = target or ("edit" if any(p["target"] == "edit" for p in peers) else (peers[0]["target"] if peers else "edit"))
            session_state = bridge.request(chosen, "multiplayer", {"action": "state"}) if peers else {}
            return {"ok": True, "peers": peers, "session_state": session_state}
        if action == "start":
            if num_players < 1 or num_players > 8:
                raise EditError("num_players must be from 1 to 8")
            started = bridge.request(
                "edit",
                "multiplayer",
                {"action": "start", "num_players": int(num_players), "test_args": test_args or {}},
            )
            deadline = time.monotonic() + max(0.0, float(wait_seconds))
            while time.monotonic() < deadline:
                peers = bridge.peers()
                has_server = any(p["role"] == "server" for p in peers)
                client_count = sum(1 for p in peers if p["role"] == "client")
                if has_server and client_count >= num_players:
                    break
                time.sleep(0.25)
            started["peers"] = bridge.peers()
            return started
        if action == "eval":
            if not code:
                raise EditError("code is required when action='eval'")
            return bridge.request(target or "server", "multiplayer", {"action": "eval", "code": code})
        if action == "add_players":
            return bridge.request(target or "edit", "multiplayer", {"action": "add_players", "count": int(count)})
        if action == "leave_client":
            return bridge.request(target or "client-1", "multiplayer", {"action": "leave_client"})
        return bridge.request(target or "server", "multiplayer", {"action": "stop"})
