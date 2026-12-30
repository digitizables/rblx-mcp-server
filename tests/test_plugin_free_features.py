"""Unit tests for plugin-free enhancements across RblxMCP (no Studio required)."""

from __future__ import annotations

import base64
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from rblx_mcp_server.__main__ import main as cli_main
from rblx_mcp_server.context import Context
from rblx_mcp_server.errors import EditError, HighRiskRefused
from rblx_mcp_server.luau_gen import (
    asset_sanitize_program,
    bulk_replace_program,
    device_sim_program,
    export_rbxm_program,
    import_rbxm_program,
    lint_luau_source,
    memory_breakdown_program,
    network_sim_program,
    place_snapshot_program,
    scene_analysis_program,
    spatial_audit_program,
)
from rblx_mcp_server.mcp_server import Connection, Server, Tool, _text, build_tools
from rblx_mcp_server.results import StudioState, ToolResult, script_revision
from rblx_mcp_server.services.assets import AssetService
from rblx_mcp_server.services.capture import CaptureService
from rblx_mcp_server.services.cloud import CloudService
from rblx_mcp_server.services.datamodel import DataModelService
from rblx_mcp_server.services.playtest import PlaytestService
from rblx_mcp_server.services.scripts import ScriptService


def _req(method: str, params: dict | None = None, req_id: int = 1) -> dict:
    msg: dict = {"jsonrpc": "2.0", "id": req_id, "method": method}
    if params is not None:
        msg["params"] = params
    return msg


class FakeSession:
    def __init__(self, responder) -> None:
        self.responder = responder
        self.calls: list[tuple[str, dict, str | None]] = []
        self.context = Context()
        self.studio_id = "fake-studio"
        self.playing = False

    def call(
        self,
        name: str,
        arguments: dict | None = None,
        *,
        datamodel: str | None = None,
        timeout: float | None = None,
        retry: object = None,
    ) -> ToolResult:
        args = dict(arguments or {})
        self.calls.append((name, args, datamodel))
        if name == "start_stop_play":
            self.playing = bool(args.get("is_start"))
        return self.responder(name, args, datamodel)

    def refresh_state(self, *, force: bool = False):
        if self.playing:
            return StudioState(
                mode="Play",
                available=("Client", "Server"),
                focused="Client",
                playing=True,
                raw_text="",
            )
        return StudioState(
            mode="Edit",
            available=("Edit",),
            focused="Edit",
            playing=False,
            raw_text="",
        )

    def invalidate_state(self) -> None:
        return None


class LuauLintAndGeneratorTests(unittest.TestCase):
    def test_lint_luau_source_ignores_comments_and_strings(self) -> None:
        clean = """
        -- wait(1) and BodyVelocity in a comment are fine
        local msg = "spawn(fn) in string"
        task.wait(0.1)
        task.spawn(function() end)
        """
        self.assertEqual(lint_luau_source(clean), [])

    def test_lint_luau_source_flags_deprecated_apis(self) -> None:
        bad = "wait(1)\nspawn(f)\ndelay(1, f)\nInstance.new('BodyVelocity')"
        warnings = lint_luau_source(bad)
        self.assertEqual(len(warnings), 4)
        self.assertTrue(any("task.wait()" in w for w in warnings))
        self.assertTrue(any("BodyVelocity" in w for w in warnings))

    def test_generators_compile_expected_luau(self) -> None:
        self.assertIn("Enum.DeveloperMemoryTag", memory_breakdown_program(["LuaHeap"]))
        self.assertIn("SceneAnalysisService", scene_analysis_program("script_memory", top_n=5))
        self.assertIn("GetDescendants", spatial_audit_program("Workspace", limit=15))
        self.assertIn("maxDepth = 3", place_snapshot_program("Workspace", max_depth=3, max_nodes=120))
        self.assertIn("ChangeHistoryService", bulk_replace_program("old", "new", dry_run=False))
        self.assertIn("InboundNetworkMinDelayMs = 80", network_sim_program("set", inbound_delay_ms=80))
        self.assertIn("StudioDeviceSimulatorService", device_sim_program("list"))
        self.assertIn("SerializeInstancesAsync", export_rbxm_program(["Workspace.Part"]))
        self.assertIn("DeserializeInstancesAsync", import_rbxm_program("YWJj", "Workspace"))
        self.assertIn("InsertService:LoadAsset(assetId)", asset_sanitize_program(12345, preview_only=True))
        self.assertIn("local assetId = 12345", asset_sanitize_program(12345, preview_only=True))


class ScriptEnhancementTests(unittest.TestCase):
    def _make_scripts_session(self, initial: str = "wait(1)\nreturn 1"):
        store = {"game.ServerScriptService.Main": initial}

        def responder(name: str, args: dict, _dm: str | None) -> ToolResult:
            if name == "script_read":
                p = args.get("target_file") or args.get("file_path") or args.get("path") or ""
                return ToolResult(name=name, text=store.get(p, ""))
            if name == "multi_edit":
                p = args["file_path"]
                text = store.get(p, "")
                for edit in args["edits"]:
                    if edit["old_string"] == "":
                        text = edit["new_string"]
                    elif edit.get("replace_all"):
                        text = text.replace(edit["old_string"], edit["new_string"])
                    else:
                        text = text.replace(edit["old_string"], edit["new_string"], 1)
                store[p] = text
                return ToolResult(name=name, text="ok")
            if name == "execute_luau":
                return ToolResult(
                    name=name,
                    text=json.dumps({
                        "ok": True,
                        "dry_run": "local dryRun = true" in args["code"],
                        "scripts_matched": 1,
                        "total_replacements": 2,
                        "scripts": [{"path": "ServerScriptService.Main", "class_name": "Script", "count": 2}],
                    }),
                )
            return ToolResult(name=name, text="ok")

        session = FakeSession(responder)
        return session, ScriptService(session), store

    def test_expected_revision_lock_and_warnings(self) -> None:
        _session, scripts, _store = self._make_scripts_session("wait(1)\nreturn 1")
        doc = scripts.read("ServerScriptService.Main")
        self.assertEqual(doc.revision, script_revision("wait(1)\nreturn 1"))

        with self.assertRaises(EditError):
            scripts.write("ServerScriptService.Main", "task.wait(1)\nreturn 2", expected_revision="badrev")

        res = scripts.write("ServerScriptService.Main", "wait(2)\nreturn 2", expected_revision=doc.revision)
        self.assertEqual(res.revision, script_revision("wait(2)\nreturn 2"))
        self.assertTrue(any("task.wait()" in w for w in res.warnings))

        with self.assertRaises(EditError):
            scripts.replace("ServerScriptService.Main", "return 2", "return 3", expected_revision="stale")

        rep = scripts.replace("ServerScriptService.Main", "return 2", "return 3", expected_revision=res.revision)
        self.assertEqual(rep.revision, script_revision("wait(2)\nreturn 3"))

    def test_bulk_find_and_replace_invalidates_cache_on_apply(self) -> None:
        session, scripts, _store = self._make_scripts_session()
        session.context.remember_script("ServerScriptService.Main", "old")
        preview = scripts.find_and_replace("old", "new", dry_run=True)
        self.assertTrue(preview["dry_run"])
        self.assertIn("ServerScriptService.Main", session.context.scripts)

        applied = scripts.find_and_replace("old", "new", dry_run=False)
        self.assertFalse(applied["dry_run"])
        self.assertNotIn("ServerScriptService.Main", session.context.scripts)


class ServerModeTests(unittest.TestCase):
    def test_read_only_hides_and_refuses_mutating_tools(self) -> None:
        tools = build_tools("core,diagnostics,simulation,serialization")
        server = Server(Connection(factory=lambda: None), tools=tools, read_only=True)
        listed = server.handle(_req("tools/list"))
        assert listed is not None
        names = [t["name"] for t in listed["result"]["tools"]]
        self.assertIn("memory_breakdown", names)
        self.assertNotIn("script_write", names)
        self.assertNotIn("import_rbxm", names)

        # Even if a read-only server receives a direct call to a mutating tool, reject it.
        extra_server = Server(
            Connection(factory=lambda: None),
            tools=[Tool("mut", "mutates", {"type": "object", "properties": {}}, lambda _a, _args: _text("x"))],
            read_only=True,
        )
        res = extra_server.handle(_req("tools/call", {"name": "mut", "arguments": {}}))
        assert res is not None
        self.assertTrue(res["result"]["isError"])

    def test_compact_mode_omits_structured_content_and_keeps_images(self) -> None:
        fake_agent = SimpleNamespace(
            studios=list,
            session=SimpleNamespace(
                studio_id=None,
                registry=SimpleNamespace(names=list, missing_from_live=list, unknown_to_overlay=list),
            ),
            playtest=SimpleNamespace(state=lambda: SimpleNamespace(mode="Edit", playing=False, available=("Edit",))),
        )
        server = Server(Connection(factory=lambda: fake_agent), compact=True)
        reply = server.handle(_req("tools/call", {"name": "studio_status", "arguments": {}}))
        assert reply is not None
        result = reply["result"]
        self.assertNotIn("structuredContent", result)
        self.assertIn('"studios":[]', result["content"][0]["text"])

    def test_defer_tools_and_load_tool_lifecycle(self) -> None:
        notifications: list[dict] = []
        tools = build_tools("core,diagnostics")
        server = Server(
            Connection(factory=lambda: None),
            tools=tools,
            defer_tools=True,
            progress_sink=notifications.append,
        )
        init = server.handle(_req("initialize", {"protocolVersion": "2025-11-25"}))
        assert init is not None
        self.assertTrue(init["result"]["capabilities"]["tools"]["listChanged"])

        listed = server.handle(_req("tools/list"))
        assert listed is not None
        names = [t["name"] for t in listed["result"]["tools"]]
        self.assertIn("load_tool", names)
        self.assertIn("script_read", names)
        self.assertNotIn("memory_breakdown", names)

        loaded = server.handle(_req("tools/call", {"name": "load_tool", "arguments": {"name": "memory_breakdown"}}))
        assert loaded is not None
        self.assertFalse(loaded["result"]["isError"])
        self.assertIn("memory_breakdown", server.tools)
        self.assertTrue(any(n["method"] == "notifications/tools/list_changed" for n in notifications))

    def test_operation_id_replays_apply_and_destroy(self) -> None:
        calls = 0

        def apply_fn(_instances, **_kwargs):
            nonlocal calls
            calls += 1
            return ["Workspace.Part"]

        def destroy_fn(path, **_kwargs):
            nonlocal calls
            calls += 1
            return path

        agent = SimpleNamespace(
            context=Context(),
            datamodel=SimpleNamespace(apply=apply_fn, destroy=destroy_fn),
        )
        server = Server(Connection(factory=lambda: agent))
        first = server.handle(_req("tools/call", {
            "name": "apply_instances",
            "arguments": {"instances": [{"path": "Workspace.Part", "class_name": "Part"}], "operation_id": "op-1"},
        }))
        second = server.handle(_req("tools/call", {
            "name": "apply_instances",
            "arguments": {"instances": [{"path": "Workspace.Part", "class_name": "Part"}], "operation_id": "op-1"},
        }))
        assert first is not None and second is not None
        self.assertEqual(calls, 1)
        self.assertTrue(second["result"]["structuredContent"]["replayed"])

        d1 = server.handle(_req("tools/call", {
            "name": "destroy",
            "arguments": {"path": "Workspace.Part", "operation_id": "del-1"},
        }))
        d2 = server.handle(_req("tools/call", {
            "name": "destroy",
            "arguments": {"path": "Workspace.Part", "operation_id": "del-1"},
        }))
        assert d1 is not None and d2 is not None
        self.assertEqual(calls, 2)
        self.assertTrue(d2["result"]["structuredContent"]["replayed"])


class ServiceFeatureTests(unittest.TestCase):
    def test_datamodel_diagnostics_diff_and_rbxm(self) -> None:
        snapshot_pass = 0

        def responder(name: str, args: dict, _dm: str | None) -> ToolResult:
            nonlocal snapshot_pass
            code = args.get("code", "")
            if "DeveloperMemoryTag" in code:
                return ToolResult(name=name, text=json.dumps({"ok": True, "total_mb": 42.5, "categories": {"LuaHeap": 12.0}}))
            if "SceneAnalysisService" in code:
                return ToolResult(name=name, text=json.dumps({"ok": True, "mode": "all", "results": {}}))
            if "unanchored_elevated" in code:
                return ToolResult(name=name, text=json.dumps({
                    "ok": True, "root": "Workspace", "scanned": 5,
                    "unanchored_elevated": [], "coincident_parts": [], "empty_mesh_parts": [], "gui_issues": [],
                }))
            if "place_snapshot" in code or "maxDepth" in code:
                snapshot_pass += 1
                nodes = {
                    "Workspace": {"class_name": "Workspace", "digest": "Workspace"},
                    "Workspace.A": {"class_name": "Part", "digest": "Part;1" if snapshot_pass == 1 else "Part;2"},
                }
                if snapshot_pass == 2:
                    nodes["Workspace.B"] = {"class_name": "Part", "digest": "Part;new"}
                return ToolResult(name=name, text=json.dumps({"ok": True, "root": "Workspace", "truncated": False, "nodes": nodes}))
            if "SerializeInstancesAsync" in code:
                b64 = base64.b64encode(b"<roblox-mock>").decode("ascii")
                return ToolResult(name=name, text=json.dumps({"ok": True, "instance_count": 1, "base64": b64}))
            if "DeserializeInstancesAsync" in code:
                return ToolResult(name=name, text=json.dumps({"ok": True, "imported": ["Workspace.Imported"]}))
            return ToolResult(name=name, text=json.dumps({"ok": True}))

        dm = DataModelService(FakeSession(responder))
        self.assertEqual(dm.memory_breakdown()["total_mb"], 42.5)
        self.assertTrue(dm.scene_analysis()["ok"])
        self.assertEqual(dm.spatial_audit()["scanned"], 5)

        snap = dm.snapshot("base")
        self.assertEqual(snap["node_count"], 2)
        diff = dm.diff_snapshot("base")
        self.assertEqual(diff["added"], ["Workspace.B"])
        self.assertEqual(diff["modified"], ["Workspace.A"])
        self.assertEqual(diff["removed"], [])

        with tempfile.TemporaryDirectory() as tmp:
            out_file = Path(tmp) / "model.rbxm"
            exp = dm.export_rbxm(["Workspace.A"], str(out_file))
            self.assertEqual(exp["bytes"], len(b"<roblox-mock>"))
            imp = dm.import_rbxm("Workspace", file_path=str(out_file))
            self.assertEqual(imp["imported"], ["Workspace.Imported"])

    def test_asset_preview_and_sanitized_insert(self) -> None:
        def responder(name: str, args: dict, _dm: str | None) -> ToolResult:
            if "previewOnly = true" in args["code"]:
                return ToolResult(name=name, text=json.dumps({
                    "ok": True,
                    "preview_only": True,
                    "asset_id": 99,
                    "found_scripts": [{"name": "Malicious", "class_name": "Script"}],
                    "found_package_links": [],
                    "hierarchy_sample": [],
                }))
            return ToolResult(name=name, text=json.dumps({
                "ok": True,
                "preview_only": False,
                "asset_id": 99,
                "inserted": ["Workspace.SafeModel"],
                "removed_scripts": [{"name": "Malicious", "class_name": "Script"}],
                "removed_package_links": [],
            }))

        assets = AssetService(FakeSession(responder))
        prev = assets.preview(99)
        self.assertEqual(prev["found_scripts"][0]["name"], "Malicious")
        ins = json.loads(assets.insert("99", sanitize=True))
        self.assertEqual(ins["inserted"], ["Workspace.SafeModel"])
        self.assertEqual(len(ins["removed_scripts"]), 1)

    def test_cloud_monetization_and_experience_guards(self) -> None:
        def responder(name: str, args: dict, _dm: str | None) -> ToolResult:
            return ToolResult(name=name, text=json.dumps({"ok": True, "endpoint": args["endpoint"]}))

        cloud = CloudService(FakeSession(responder))
        got = cloud.experience("get", 1234)
        self.assertEqual(got["endpoint"], "/cloud/v2/universes/1234")
        with self.assertRaises(HighRiskRefused):
            cloud.monetization("create", 1234, fields={"name": "Coins"})

    def test_playtest_wait_until_network_profile_and_storyboard(self) -> None:
        polls = 0
        shot_idx = 0

        def responder(name: str, args: dict, dm: str | None) -> ToolResult:
            nonlocal polls, shot_idx
            if name == "start_stop_play":
                return ToolResult(name=name, text="ok")
            if name == "get_console_output":
                return ToolResult(name=name, text="ready\n")
            if name == "capture_screenshot":
                shot_idx += 1
                return ToolResult(name=name, text="ok", image_paths=[f"/tmp/shot_{shot_idx}.png"])
            if name == "execute_luau":
                code = args.get("code", "")
                if "InboundNetworkMinDelayMs" in code:
                    return ToolResult(name=name, text=json.dumps({"ok": True, "state": {"inbound_delay_ms": 0}}))
                if "SetDeviceAsync" in code or "GetDeviceAsync" in code:
                    return ToolResult(name=name, text=json.dumps({"ok": True, "device_id": "iPhone14", "resolution": [1170, 2532]}))
                if "game.Workspace.Ready.Value" in code:
                    polls += 1
                    return ToolResult(name=name, text=json.dumps({"ok": True, "value": polls >= 2}))
                return ToolResult(name=name, text="true")
            return ToolResult(name=name, text="ok")

        session = FakeSession(responder)
        pt = PlaytestService(session)
        pt.sleep = lambda _s: None
        report = pt.run(
            seconds=0,
            steps=[{"action": "wait_until", "expression": "game.Workspace.Ready.Value", "equals": True, "poll_ms": 50, "timeout_s": 2}],
            network_profile={"inbound_delay_ms": 120},
            device_matrix=["iPhone14"],
        )
        self.assertTrue(report.passed)
        # Network profile should have been set before play and reset in finally.
        net_calls = [args["code"] for name, args, _dm in session.calls if name == "execute_luau" and "NetworkSettings" in args["code"]]
        self.assertGreaterEqual(len(net_calls), 2)
        self.assertIn("InboundNetworkMinDelayMs = 120", net_calls[0])
        self.assertIn("InboundNetworkMinDelayMs = 0", net_calls[-1])

        with tempfile.TemporaryDirectory() as tmp:
            vid = Path(tmp) / "clip.mp4"
            vid.write_bytes(b"mp4")
            out_png = vid.with_suffix(".storyboard.png")

            def fake_run(cmd, **_kw):
                Path(cmd[-1]).write_bytes(b"png")
                return SimpleNamespace(returncode=0, stderr="")

            with patch("shutil.which", return_value="ffmpeg"), patch("subprocess.run", side_effect=fake_run):
                sb = CaptureService(session).storyboard(str(vid), frames=6)
                self.assertEqual(sb["storyboard_path"], str(out_png))
                self.assertEqual(sb["grid"], "3x2")

    def test_cli_setup_outputs_host_configs(self) -> None:
        from contextlib import redirect_stdout
        from io import StringIO

        buf = StringIO()
        with redirect_stdout(buf):
            rc = cli_main(["setup", "grok-build", "--tools", "core,diagnostics", "--compact", "--read-only", "--defer-tools"])
        self.assertEqual(rc, 0)
        parsed = json.loads(buf.getvalue())
        args = parsed["mcpServers"]["rblxmcp"]["args"]
        self.assertEqual(args, ["mcp", "--tools", "core,diagnostics", "--read-only", "--compact", "--defer-tools"])

        buf_codex = StringIO()
        with redirect_stdout(buf_codex):
            rc2 = cli_main(["setup", "codex", "--tools", "all"])
        self.assertEqual(rc2, 0)
        self.assertIn("[mcp_servers.rblxmcp]", buf_codex.getvalue())


if __name__ == "__main__":
    unittest.main()
