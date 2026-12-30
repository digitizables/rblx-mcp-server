"""Unit and localhost-HTTP bridge tests for the RblxMCP Companion Studio plugin."""

from __future__ import annotations

import base64
import json
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from urllib.request import Request, urlopen

from rblx_mcp_server.__main__ import main as cli_main
from rblx_mcp_server.companion import (
    CompanionBridge,
    companion_plugin_status,
    install_companion_plugin,
    uninstall_companion_plugin,
)
from rblx_mcp_server.context import Context
from rblx_mcp_server.errors import EditError, ToolFailed
from rblx_mcp_server.mcp_server import build_tools
from rblx_mcp_server.services.companion import CompanionService


def _http_post(url: str, body: dict) -> dict:
    req = Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urlopen(req, timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8"))


class CompanionInstallerTests(unittest.TestCase):
    def test_install_status_and_uninstall_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            res = install_companion_plugin(tmp, port=59001, icon_asset_id="rbxassetid://123456")
            self.assertTrue(res["installed"])
            dest = Path(res["path"])
            self.assertTrue(dest.is_file())
            installed_lua = dest.read_text(encoding="utf-8")
            self.assertIn("local DEFAULT_PORT = 59001", installed_lua)
            self.assertIn('local DEFAULT_ICON_ASSET_ID = "123456"', installed_lua)
            self.assertIn("CreateDockWidgetPluginGui", installed_lua)
            self.assertTrue((Path(res["path"]).parent.exists()))

            status = companion_plugin_status(tmp)
            self.assertTrue(status["installed"])

            buf = StringIO()
            with redirect_stdout(buf):
                rc = cli_main(["companion", "status", "--dir", tmp])
            self.assertEqual(rc, 0)
            self.assertTrue(json.loads(buf.getvalue())["installed"])

            removed = uninstall_companion_plugin(tmp)
            self.assertTrue(removed["removed"])
            self.assertFalse(dest.exists())


class CompanionBridgeAndServiceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.bridge = CompanionBridge(port=0)
        self.bridge.start()
        self.base_url = f"http://127.0.0.1:{self.bridge.port}"
        self.fake_session = type("FakeSess", (), {"context": Context()})()
        self.service = CompanionService(self.fake_session, bridge=self.bridge)  # type: ignore[arg-type]

    def tearDown(self) -> None:
        self.bridge.stop()

    def _spawn_peer(self, role: str, peer_id: str, handler) -> tuple[threading.Event, threading.Thread]:
        stop = threading.Event()
        ready = threading.Event()

        def worker() -> None:
            reg = _http_post(
                f"{self.base_url}/register",
                {"peer_id": peer_id, "role": role, "place_id": 42, "place_name": "TestPlace"},
            )
            assert reg["ok"]
            ready.set()
            while not stop.is_set():
                try:
                    cmd = _http_post(f"{self.base_url}/poll", {"peer_id": peer_id, "role": role})
                except OSError:
                    break
                req_id = cmd.get("request_id")
                if req_id:
                    res = handler(cmd["action"], cmd.get("payload") or {})
                    _http_post(
                        f"{self.base_url}/reply",
                        {"peer_id": peer_id, "request_id": req_id, "ok": True, "result": res},
                    )

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        self.assertTrue(ready.wait(timeout=3.0))
        return stop, thread

    def test_missing_peer_raises_clear_tool_failed(self) -> None:
        with self.assertRaises(ToolFailed) as ctx:
            self.service.breakpoints("list")
        self.assertIn("companion install", str(ctx.exception))

    def test_breakpoints_profilers_and_multiplayer_via_bridge(self) -> None:
        def edit_handler(action: str, payload: dict) -> dict:
            if action == "breakpoints":
                if payload["action"] == "set":
                    return {
                        "ok": True,
                        "breakpoint": {"script_path": payload["script_path"], "line": payload["line"]},
                    }
                return {"ok": True, "count": 1, "breakpoints": []}
            if action == "multiplayer":
                if payload["action"] == "start":
                    return {"ok": True, "test_id": "mp-1", "num_players": payload["num_players"], "phase": "running"}
                return {"ok": True, "added": payload.get("count", 0)}
            return {"ok": True}

        def server_handler(action: str, payload: dict) -> dict:
            if action == "script_profiler":
                return {
                    "ok": True,
                    "peer": "server",
                    "duration_ms": payload["duration_ms"],
                    "top_functions": [{"rank": 1, "name": "stepWorld", "total_us": 1200}],
                }
            if action == "micro_profiler":
                return {
                    "ok": True,
                    "peer": "server",
                    "bytes": 6,
                    "base64": base64.b64encode(b"LIBMP!").decode("ascii"),
                    "summary": {"frame_count": 30, "avg_frame_ms": 8.4, "spike_frames": [{"frame_id": 7, "duration_ms": 21.3}]},
                }
            if action == "multiplayer":
                if payload["action"] == "eval":
                    return {"ok": True, "value": "server-ok"}
                if payload["action"] == "stop":
                    return {"ok": True, "stopped": True}
            return {"ok": True}

        def client_handler(action: str, payload: dict) -> dict:
            if action == "multiplayer" and payload["action"] == "eval":
                return {"ok": True, "value": "client-1-ok"}
            return {"ok": True, "left": True}

        s_edit, t_edit = self._spawn_peer("edit", "p-edit", edit_handler)
        s_srv, t_srv = self._spawn_peer("server", "p-srv", server_handler)
        s_c1, t_c1 = self._spawn_peer("client", "p-c1", client_handler)
        s_c2, t_c2 = self._spawn_peer("client", "p-c2", client_handler)
        try:
            peers = {p["target"] for p in self.bridge.peers()}
            self.assertEqual(peers, {"edit", "server", "client-1", "client-2"})

            bp = self.service.breakpoints("set", script_path="ServerScriptService.Main", line=12)
            self.assertEqual(bp["breakpoint"]["script_path"], "game.ServerScriptService.Main")

            prof = self.service.script_profiler(target="server", duration_ms=250)
            self.assertEqual(prof["top_functions"][0]["name"], "stepWorld")

            with tempfile.TemporaryDirectory() as tmp:
                gprx_path = Path(tmp) / "capture.gprx"
                mp_cap = self.service.micro_profiler(
                    "capture", target="server", duration_ms=200, output_path=str(gprx_path)
                )
                self.assertTrue(gprx_path.is_file())
                self.assertEqual(gprx_path.read_bytes(), b"LIBMP!")
                self.assertEqual(mp_cap["summary"]["frame_count"], 30)

                analyzed = self.service.micro_profiler("analyze", capture_path=str(gprx_path))
                self.assertEqual(analyzed["summary"]["avg_frame_ms"], 8.4)

            started = self.service.multiplayer("start", num_players=2, wait_seconds=0.5)
            self.assertEqual(started["test_id"], "mp-1")
            self.assertEqual(self.service.multiplayer("eval", target="server", code="return 1")["value"], "server-ok")
            self.assertEqual(self.service.multiplayer("eval", target="client-1", code="return 2")["value"], "client-1-ok")
            self.assertTrue(self.service.multiplayer("stop")["stopped"])
        finally:
            for ev in (s_edit, s_srv, s_c1, s_c2):
                ev.set()
            for th in (t_edit, t_srv, t_c1, t_c2):
                th.join(timeout=1.0)

    def test_validation_and_tool_catalog(self) -> None:
        tools = {t.name: t for t in build_tools("companion")}
        self.assertEqual(
            set(tools),
            {"companion_status", "breakpoints", "script_profiler", "micro_profiler", "multiplayer_playtest"},
        )
        with self.assertRaises(EditError):
            self.service.script_profiler(duration_ms=50)
        with self.assertRaises(EditError):
            self.service.multiplayer("eval", code=None)


if __name__ == "__main__":
    unittest.main()
