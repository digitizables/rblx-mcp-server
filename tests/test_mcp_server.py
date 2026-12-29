"""MCP server protocol, error mapping, and the Rojo sourcemap reader. No Studio needed."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from rblx_mcp_server.errors import AmbiguousOutcome, NoStudioError, StudioConnectionError
from rblx_mcp_server.mcp_server import TOOLS, Connection, Server, Tool, build_tools
from rblx_mcp_server.rojo_sync import (
    managed_roots,
    rojo_serve_project,
    script_rows,
    studio_scripts_luau,
    sync,
)

ROOT = Path(__file__).resolve().parents[1]


def _request(method: str, params: dict | None = None, request_id: int = 1) -> dict:
    message: dict = {"jsonrpc": "2.0", "id": request_id, "method": method}
    if params is not None:
        message["params"] = params
    return message


class ProtocolTests(unittest.TestCase):
    def test_initialize_echoes_a_supported_version(self) -> None:
        server = Server(Connection(factory=lambda: None))
        reply = server.handle(_request("initialize", {"protocolVersion": "2025-11-25"}))
        assert reply is not None
        self.assertEqual(reply["result"]["protocolVersion"], "2025-11-25")
        self.assertIn("tools", reply["result"]["capabilities"])
        self.assertIn("resources", reply["result"]["capabilities"])
        self.assertIn("prompts", reply["result"]["capabilities"])

    def test_initialize_falls_back_on_an_unknown_version(self) -> None:
        reply = Server(Connection(factory=lambda: None)).handle(_request("initialize", {"protocolVersion": "1999-01-01"}))
        assert reply is not None
        self.assertEqual(reply["result"]["protocolVersion"], "2025-11-25")

    def test_notifications_get_no_reply(self) -> None:
        server = Server(Connection(factory=lambda: None))
        self.assertIsNone(server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))

    def test_unknown_method_is_32601(self) -> None:
        reply = Server(Connection(factory=lambda: None)).handle(_request("bogus/method"))
        assert reply is not None
        self.assertEqual(reply["error"]["code"], -32601)

    def test_tools_list_has_schemas_and_unique_names(self) -> None:
        reply = Server(Connection(factory=lambda: None)).handle(_request("tools/list"))
        assert reply is not None
        tools = reply["result"]["tools"]
        names = [tool["name"] for tool in tools]
        self.assertEqual(len(names), len(set(names)))
        for tool in tools:
            self.assertEqual(tool["inputSchema"]["type"], "object")
            self.assertTrue(tool["description"])
            annotations = tool["annotations"]
            for key in ("readOnlyHint", "destructiveHint", "idempotentHint", "openWorldHint"):
                self.assertIn(key, annotations)
        self.assertIn("rojo_sync", names)
        self.assertIn("playtest", names)
        self.assertIn("select_studio", names)
        self.assertIn("script_search", names)
        self.assertIn("roblox_guidance", names)

    def test_resources_and_prompts(self) -> None:
        fake_agent = SimpleNamespace(
            studios=list,
            session=SimpleNamespace(
                studio_id=None,
                registry=SimpleNamespace(names=list, missing_from_live=list, unknown_to_overlay=list),
            ),
            context=SimpleNamespace(brief=lambda: "brief text"),
            playtest=SimpleNamespace(state=lambda: SimpleNamespace(mode="Edit", playing=False, available=("Edit",))),
        )
        server = Server(Connection(factory=lambda: fake_agent))
        res_list = server.handle(_request("resources/list"))
        assert res_list is not None
        uris = [item["uri"] for item in res_list["result"]["resources"]]
        self.assertEqual(uris, ["studio://status", "studio://context/brief"])

        res_read = server.handle(_request("resources/read", {"uri": "studio://context/brief"}))
        assert res_read is not None
        self.assertEqual(res_read["result"]["contents"][0]["text"], "brief text")

        bad_res = server.handle(_request("resources/read", {"uri": "studio://missing"}))
        assert bad_res is not None
        self.assertEqual(bad_res["error"]["code"], -32602)

        pr_list = server.handle(_request("prompts/list"))
        assert pr_list is not None
        pr_names = [item["name"] for item in pr_list["result"]["prompts"]]
        self.assertIn("change-and-verify", pr_names)

        pr_get = server.handle(_request("prompts/get", {"name": "change-and-verify", "arguments": {"goal": "add coins"}}))
        assert pr_get is not None
        self.assertIn("add coins", pr_get["result"]["messages"][0]["content"]["text"])


class CallTests(unittest.TestCase):
    def test_no_studio_returns_the_enable_hint_as_a_tool_error(self) -> None:
        def factory():
            raise NoStudioError("none")

        reply = Server(Connection(factory=factory)).handle(_request("tools/call", {"name": "studio_status"}))
        assert reply is not None
        self.assertTrue(reply["result"]["isError"])
        self.assertIn("Enable Studio as MCP server", reply["result"]["content"][0]["text"])

    def test_read_only_tool_reconnects_once_after_a_dropped_pipe(self) -> None:
        made: list[int] = []
        calls = {"n": 0}

        def factory():
            made.append(1)
            return SimpleNamespace(close=lambda: None)

        def handler(_agent, _args):
            calls["n"] += 1
            if calls["n"] == 1:
                raise StudioConnectionError("pipe dropped")
            return [{"type": "text", "text": "ok"}]

        tool = Tool("probe", "test", {"type": "object"}, handler, read_only=True)
        reply = Server(Connection(factory=factory), tools=[tool]).handle(_request("tools/call", {"name": "probe"}))
        assert reply is not None
        self.assertFalse(reply["result"]["isError"])
        self.assertEqual(len(made), 2, "a dropped pipe should reconnect")

    def test_write_tool_is_not_retried_after_a_dropped_pipe(self) -> None:
        calls = {"n": 0}

        def handler(_agent, _args):
            calls["n"] += 1
            raise StudioConnectionError("pipe dropped")

        tool = Tool("write", "test", {"type": "object"}, handler, read_only=False)
        server = Server(Connection(factory=lambda: SimpleNamespace(close=lambda: None)), tools=[tool])
        reply = server.handle(_request("tools/call", {"name": "write"}))
        assert reply is not None
        self.assertTrue(reply["result"]["isError"])
        self.assertEqual(calls["n"], 1, "a write may have landed; never resend it")
        self.assertIn("read back", reply["result"]["content"][0]["text"])

    def test_handler_exceptions_become_tool_errors(self) -> None:
        def handler(_agent, _args):
            raise ValueError("bad input")

        tool = Tool("boom", "test", {"type": "object"}, handler)
        server = Server(Connection(factory=lambda: SimpleNamespace(close=lambda: None)), tools=[tool])
        reply = server.handle(_request("tools/call", {"name": "boom"}))
        assert reply is not None
        self.assertTrue(reply["result"]["isError"])
        self.assertIn("ValueError: bad input", reply["result"]["content"][0]["text"])

    def test_every_catalog_tool_has_a_handler(self) -> None:
        for tool in TOOLS:
            self.assertTrue(callable(tool.handler), tool.name)

    def test_ambiguous_outcome_is_not_retried(self) -> None:
        def handler(_agent, _args):
            raise AmbiguousOutcome("execute_luau")

        tool = Tool("write", "test", {"type": "object"}, handler)
        server = Server(Connection(factory=lambda: SimpleNamespace(close=lambda: None)), tools=[tool])
        reply = server.handle(_request("tools/call", {"name": "write"}))
        assert reply is not None
        self.assertTrue(reply["result"]["isError"])
        self.assertIn("AmbiguousOutcome", reply["result"]["content"][0]["text"])

    def test_studio_status_select_guidance_and_structured_output(self) -> None:
        s1 = SimpleNamespace(id="id-1", name="Alpha", mode="Edit", place_id="1")
        s2 = SimpleNamespace(id="id-2", name="Beta", mode="Edit", place_id="2")
        session = SimpleNamespace(
            studio_id=None,
            registry=SimpleNamespace(names=lambda: ["a"], missing_from_live=list, unknown_to_overlay=list),
        )

        def select(studio_id=None, place_id=None, name_contains=None):
            session.studio_id = studio_id or "id-2"
            return s2 if session.studio_id == "id-2" else s1

        fake_agent = SimpleNamespace(
            studios=lambda: [s1, s2],
            select=select,
            session=session,
            playtest=SimpleNamespace(state=lambda: SimpleNamespace(mode="Edit", playing=False, available=("Edit",))),
            scripts=SimpleNamespace(find=lambda q: f"found:{q}", grep=lambda q, literal=True: f"grep:{q}:{literal}"),
            docs=SimpleNamespace(
                best_practices=lambda query=None, area=None: f"bp:{query}:{area}",
                search=lambda q, limit=8: {"results": [q]},
                read=lambda url, query=None, context_lines=None: f"doc:{url}",
                latest_features=lambda: {"features": []},
            ),
            skills=SimpleNamespace(list=lambda: "rbx-debug", load=lambda name: f"body:{name}"),
        )
        server = Server(Connection(factory=lambda: fake_agent))
        status_reply = server.handle(_request("tools/call", {"name": "studio_status"}))
        assert status_reply is not None
        self.assertFalse(status_reply["result"]["isError"])
        self.assertEqual(len(status_reply["result"]["structuredContent"]["studios"]), 2)
        self.assertIn("select_studio", status_reply["result"]["structuredContent"]["hint"])

        sel_reply = server.handle(_request("tools/call", {"name": "select_studio", "arguments": {"studio_id": "id-2"}}))
        assert sel_reply is not None
        self.assertEqual(sel_reply["result"]["structuredContent"]["selected"]["id"], "id-2")

        search_reply = server.handle(_request("tools/call", {"name": "script_search", "arguments": {"query": "Coin", "mode": "find"}}))
        assert search_reply is not None
        self.assertEqual(search_reply["result"]["content"][0]["text"], "found:Coin")

        bp_reply = server.handle(_request("tools/call", {"name": "roblox_guidance", "arguments": {"action": "best_practices", "query": "Input"}}))
        assert bp_reply is not None
        self.assertEqual(bp_reply["result"]["content"][0]["text"], "bp:Input:None")

    def test_optional_tool_groups_and_progress_notifications(self) -> None:
        all_names = [t.name for t in build_tools("cloud,assets,input,places")]
        for name in ("open_cloud", "asset_search", "asset_insert", "asset_generate", "input_sim", "place_manage"):
            self.assertIn(name, all_names)

        events: list[dict] = []
        fake_agent = SimpleNamespace(
            playtest=SimpleNamespace(
                run=lambda **_kw: SimpleNamespace(
                    mode_before="Edit",
                    mode_after="Edit",
                    started=True,
                    stopped=True,
                    seconds=0,
                    console=SimpleNamespace(text="", reset=False, errors=[], warnings=[]),
                    screenshots=[],
                    video=None,
                    passed=True,
                    failures=[],
                    checks=[],
                    probes=[],
                    notes=[],
                )
            ),
            session=SimpleNamespace(studio_id="s-1"),
        )
        server = Server(Connection(factory=lambda: fake_agent), progress_sink=events.append)
        reply = server.handle(_request("tools/call", {
            "name": "playtest",
            "arguments": {"seconds": 0, "screenshot": False},
            "_meta": {"progressToken": "tok-1"},
        }))
        assert reply is not None
        self.assertFalse(reply["result"]["isError"])
        self.assertEqual(reply["result"]["structuredContent"]["schema"], "rblx-mcp-server.evidence/1")
        self.assertGreaterEqual(len(events), 2)
        self.assertEqual(events[0]["method"], "notifications/progress")
        self.assertEqual(events[0]["params"]["progressToken"], "tok-1")

    def test_plugin_group_exposes_folder_plugin_commands(self) -> None:
        host_src = str(ROOT / "plugins" / "host" / "src")
        if host_src not in sys.path:
            sys.path.insert(0, host_src)
        with tempfile.TemporaryDirectory() as tmp:
            plugin_dir = Path(tmp) / "demo"
            src = plugin_dir / "src"
            src.mkdir(parents=True)
            (plugin_dir / "plugin.json").write_text(
                json.dumps({"schema": 1, "id": "demo", "module": "demo_mcp_plugin", "attribute": "PLUGIN", "src": "src"}),
                encoding="utf-8",
            )
            (src / "demo_mcp_plugin.py").write_text(
                "from roblox_studio_plugin_host.contract import CommandSpec, PluginManifest\n"
                "class Demo:\n"
                "    def manifest(self):\n"
                "        return PluginManifest(id='demo', name='Demo', version='0.1', summary='Demo', "
                "capabilities=('demo.ping',), commands=(CommandSpec('ping', 'Ping demo', mutates_place=False),))\n"
                "    def invoke(self, command, params, *, context):\n"
                "        return {'pong': command}\n"
                "PLUGIN = Demo()\n",
                encoding="utf-8",
            )
            prev = os.environ.get("ROBLOX_STUDIO_PLUGIN_ROOT")
            os.environ["ROBLOX_STUDIO_PLUGIN_ROOT"] = str(plugin_dir)
            try:
                tools = build_tools("plugins")
                names = [t.name for t in tools]
                self.assertIn("plugin_demo_ping", names)
                server = Server(Connection(factory=lambda: SimpleNamespace(close=lambda: None)), tools=tools)
                reply = server.handle(_request("tools/call", {"name": "plugin_demo_ping", "arguments": {}}))
                assert reply is not None
                self.assertFalse(reply["result"]["isError"])
                self.assertEqual(reply["result"]["structuredContent"]["pong"], "ping")
            finally:
                if prev is None:
                    os.environ.pop("ROBLOX_STUDIO_PLUGIN_ROOT", None)
                else:
                    os.environ["ROBLOX_STUDIO_PLUGIN_ROOT"] = prev

    def test_updated_tool_schemas_and_new_actions(self) -> None:
        tools = {t.name: t for t in build_tools("cloud,assets,input,places")}
        search_props = tools["asset_search"].schema["properties"]
        self.assertIn("maxPriceCents", search_props)
        self.assertIn("minPriceCents", search_props)
        self.assertIn("priceFilter", search_props)
        self.assertNotIn("maxPrice", search_props)
        self.assertNotIn("minPrice", search_props)

        cloud_props = tools["open_cloud"].schema["properties"]
        self.assertIn("body_encoding", cloud_props)
        self.assertIn("files", cloud_props)
        self.assertIn("type", cloud_props["body"])

        gen_kinds = tools["asset_generate"].schema["properties"]["kind"]["enum"]
        for k in ("texture", "scene", "avatar", "animation", "animation_from_video"):
            self.assertIn(k, gen_kinds)
        self.assertIn("video_path", tools["asset_generate"].schema["properties"])

        # animation_from_video requires video_path and delegates to AssetService.
        vid_captured: dict = {}
        vid_agent = SimpleNamespace(
            assets=SimpleNamespace(
                generate_animation_from_video=lambda video_path, instance_path=None, timeout=300: vid_captured.setdefault(
                    "call", (video_path, instance_path, timeout)
                )
                and {"status": "ok"},
            ),
        )
        vid_server = Server(Connection(factory=lambda: vid_agent), tools=[tools["asset_generate"]])
        missing = vid_server.handle(_request("tools/call", {
            "name": "asset_generate",
            "arguments": {"kind": "animation_from_video"},
        }))
        assert missing is not None
        self.assertTrue(missing["result"]["isError"])
        self.assertIn("video_path", missing["result"]["content"][0]["text"])

        ok_vid = vid_server.handle(_request("tools/call", {
            "name": "asset_generate",
            "arguments": {
                "kind": "animation_from_video",
                "video_path": "C:/clips/walk.mp4",
                "instance_path": "Workspace.Rig",
            },
        }))
        assert ok_vid is not None
        self.assertFalse(ok_vid["result"]["isError"])
        self.assertEqual(vid_captured["call"][:2], ("C:/clips/walk.mp4", "Workspace.Rig"))

        inp_actions = tools["input_sim"].schema["properties"]["action"]["enum"]
        for a in ("move_to", "scroll", "list_plugin_guis", "capture_plugin_gui"):
            self.assertIn(a, inp_actions)
        self.assertIn("plugin_gui_id", tools["input_sim"].schema["properties"])

        place_actions = tools["place_manage"].schema["properties"]["action"]["enum"]
        self.assertIn("launch_headless", place_actions)

        # launch_headless refuses without confirm=true
        server = Server(Connection(factory=lambda: SimpleNamespace(close=lambda: None)), tools=[tools["place_manage"]])
        reply = server.handle(_request("tools/call", {"name": "place_manage", "arguments": {"action": "launch_headless"}}))
        assert reply is not None
        self.assertTrue(reply["result"]["isError"])
        self.assertIn("confirm=true", reply["result"]["content"][0]["text"])

        # script_replace supports multi-hunk edits and roblox_guidance forwards return_full
        captured: dict = {}
        fake_agent = SimpleNamespace(
            scripts=SimpleNamespace(
                multi_replace=lambda path, edits: captured.setdefault("edits", (path, edits)) and SimpleNamespace(
                    path=path, created=False, unchanged=False, class_name=None, note=""
                ),
                replace=lambda *a, **k: None,
            ),
            docs=SimpleNamespace(
                read=lambda url, query=None, context_lines=None, return_full=None: captured.setdefault(
                    "read", (url, query, return_full)
                ) and "doc-body",
            ),
        )
        core_server = Server(Connection(factory=lambda: fake_agent))
        rep = core_server.handle(_request("tools/call", {
            "name": "script_replace",
            "arguments": {"path": "game.ServerScriptService.A", "edits": [{"old": "a", "new": "b"}]},
        }))
        assert rep is not None
        self.assertFalse(rep["result"]["isError"])
        self.assertEqual(captured["edits"][0], "game.ServerScriptService.A")

        doc = core_server.handle(_request("tools/call", {
            "name": "roblox_guidance",
            "arguments": {"action": "docs_read", "url": "https://create.roblox.com/docs/a.md", "query": "x", "return_full": True},
        }))
        assert doc is not None
        self.assertFalse(doc["result"]["isError"])
        self.assertEqual(captured["read"], ("https://create.roblox.com/docs/a.md", "x", True))

    def test_screenshot_inspect_and_script_tools_forward_optional_datamodel(self) -> None:
        core_tools = {t.name: t for t in build_tools("core")}
        self.assertIn("datamodel", core_tools["screenshot"].schema["properties"])
        self.assertEqual(core_tools["screenshot"].schema["properties"]["datamodel"]["enum"], ["Edit", "Client"])
        self.assertIn("datamodel", core_tools["script_read"].schema["properties"])
        self.assertIn("datamodel", core_tools["script_search"].schema["properties"])

        seen: list[tuple] = []
        fake_agent = SimpleNamespace(
            capture=SimpleNamespace(
                screenshot=lambda **kw: seen.append(("screenshot", kw)) or [],
            ),
            datamodel=SimpleNamespace(
                inspect=lambda path, **kw: seen.append(("inspect", path, kw))
                or SimpleNamespace(matches=[], truncated_matches=False),
            ),
            scripts=SimpleNamespace(
                read=lambda path, **kw: seen.append(("read", path, kw)) or SimpleNamespace(source="ok"),
                find=lambda query, **kw: seen.append(("find", query, kw)) or "hit",
                grep=lambda query, **kw: seen.append(("grep", query, kw)) or "hit",
            ),
        )
        server = Server(Connection(factory=lambda: fake_agent))

        server.handle(_request("tools/call", {"name": "screenshot", "arguments": {}}))
        server.handle(_request("tools/call", {"name": "screenshot", "arguments": {"datamodel": "Edit"}}))
        server.handle(_request("tools/call", {"name": "inspect", "arguments": {"path": "Workspace.Baseplate"}}))
        server.handle(_request("tools/call", {
            "name": "inspect",
            "arguments": {"path": "Workspace.Baseplate", "datamodel": "Client"},
        }))
        server.handle(_request("tools/call", {"name": "script_read", "arguments": {"path": "game.ReplicatedStorage.M"}}))
        server.handle(_request("tools/call", {
            "name": "script_read",
            "arguments": {"path": "game.ReplicatedStorage.M", "datamodel": "Server"},
        }))
        server.handle(_request("tools/call", {"name": "script_search", "arguments": {"query": "M", "mode": "find"}}))
        server.handle(_request("tools/call", {
            "name": "script_search",
            "arguments": {"query": "M", "mode": "find", "datamodel": "Server"},
        }))
        server.handle(_request("tools/call", {
            "name": "script_search",
            "arguments": {"query": "hi", "mode": "grep", "datamodel": "Client"},
        }))

        self.assertNotIn("datamodel", seen[0][1])
        self.assertEqual(seen[1][1]["datamodel"], "Edit")
        self.assertEqual(seen[2], ("inspect", "Workspace.Baseplate", {}))
        self.assertEqual(seen[3], ("inspect", "Workspace.Baseplate", {"datamodel": "Client"}))
        self.assertNotIn("datamodel", seen[4][2])
        self.assertEqual(seen[5][2]["datamodel"], "Server")
        self.assertEqual(seen[6], ("find", "M", {}))
        self.assertEqual(seen[7], ("find", "M", {"datamodel": "Server"}))
        self.assertEqual(seen[8], ("grep", "hi", {"literal": True, "datamodel": "Client"}))

    def test_structured_content_respects_protocol_version_and_reconnect_selection(self) -> None:
        selected_calls: list[dict] = []

        def make_agent():
            session = SimpleNamespace(
                studio_id=None,
                registry=SimpleNamespace(names=list, missing_from_live=list, unknown_to_overlay=list),
            )

            def select(studio_id=None, place_id=None, name_contains=None):
                selected_calls.append({"studio_id": studio_id, "place_id": place_id, "name_contains": name_contains})
                session.studio_id = studio_id or "id-2"
                return SimpleNamespace(id=session.studio_id, name="Beta", mode="Edit", place_id="2")

            return SimpleNamespace(
                studios=lambda: [SimpleNamespace(id="id-2", name="Beta", mode="Edit", place_id="2")],
                select=select,
                session=session,
                playtest=SimpleNamespace(state=lambda: SimpleNamespace(mode="Edit", playing=False, available=("Edit",))),
                close=lambda: None,
            )

        conn = Connection(factory=make_agent)
        server = Server(conn)
        server.handle(_request("initialize", {"protocolVersion": "2025-03-26"}))
        old_reply = server.handle(_request("tools/call", {"name": "studio_status"}))
        assert old_reply is not None
        self.assertNotIn("structuredContent", old_reply["result"])

        server.handle(_request("initialize", {"protocolVersion": "2025-06-18"}))
        new_reply = server.handle(_request("tools/call", {"name": "studio_status"}))
        assert new_reply is not None
        self.assertIn("structuredContent", new_reply["result"])

        server.handle(_request("tools/call", {"name": "select_studio", "arguments": {"studio_id": "id-2"}}))
        conn.drop()
        reconnected = conn.agent()
        self.assertEqual(reconnected.session.studio_id, "id-2")
        self.assertGreaterEqual(len(selected_calls), 2)

    def test_new_core_enhancements_scene_query_luau_json_script_numbers_focus_and_steps(self) -> None:
        core_tools = {t.name: t for t in build_tools("core")}
        self.assertEqual(len(core_tools), 20)
        self.assertIn("scene_query", core_tools)
        self.assertTrue(core_tools["scene_query"].read_only)
        self.assertIn("return_json", core_tools["luau"].schema["properties"])
        self.assertIn("line_numbers", core_tools["script_read"].schema["properties"])
        self.assertIn("focus_path", core_tools["screenshot"].schema["properties"])
        self.assertIn("steps", core_tools["playtest"].schema["properties"])
        self.assertIn("children", core_tools["apply_instances"].schema["properties"]["instances"]["items"]["properties"])

        seen: list[tuple] = []
        fake_agent = SimpleNamespace(
            datamodel=SimpleNamespace(
                query_scene=lambda root, **kw: seen.append(("scene_query", root, kw))
                or {"ok": True, "root": root, "matched": 1, "returned": 1, "truncated": False, "items": []},
            ),
            luau=SimpleNamespace(
                run_structured=lambda code, **kw: seen.append(("run_structured", code, kw)) or {"value": {"x": 1}},
                run=lambda code, **kw: seen.append(("run", code, kw)) or "plain",
            ),
            scripts=SimpleNamespace(
                read=lambda path, **kw: seen.append(("read", path, kw))
                or SimpleNamespace(source="local a = 1\nlocal b = 2"),
            ),
            capture=SimpleNamespace(
                screenshot=lambda **kw: seen.append(("screenshot", kw)) or [],
            ),
            playtest=SimpleNamespace(
                run=lambda **kw: seen.append(("playtest", kw))
                or SimpleNamespace(
                    mode_before="Edit",
                    mode_after="Edit",
                    started=True,
                    stopped=True,
                    seconds=0,
                    console=SimpleNamespace(text="", reset=False, errors=[], warnings=[]),
                    screenshots=[],
                    video=None,
                    passed=True,
                    failures=[],
                    checks=[],
                    probes=[],
                    notes=[],
                ),
            ),
            session=SimpleNamespace(studio_id="s-1"),
        )
        server = Server(Connection(factory=lambda: fake_agent))

        sq = server.handle(_request("tools/call", {
            "name": "scene_query",
            "arguments": {"root": "StarterGui", "class_name": "GuiObject", "limit": 20},
        }))
        assert sq is not None
        self.assertFalse(sq["result"]["isError"])
        self.assertEqual(sq["result"]["structuredContent"]["root"], "StarterGui")

        lj = server.handle(_request("tools/call", {
            "name": "luau",
            "arguments": {"code": "return { x = 1 }", "return_json": True},
        }))
        assert lj is not None
        self.assertEqual(lj["result"]["structuredContent"], {"value": {"x": 1}})

        sr_num = server.handle(_request("tools/call", {
            "name": "script_read",
            "arguments": {"path": "game.ServerScriptService.M", "start": 5, "end": 6},
        }))
        assert sr_num is not None
        self.assertEqual(sr_num["result"]["content"][0]["text"], "5→local a = 1\n6→local b = 2")

        sr_raw = server.handle(_request("tools/call", {
            "name": "script_read",
            "arguments": {"path": "game.ServerScriptService.M", "line_numbers": False},
        }))
        assert sr_raw is not None
        self.assertEqual(sr_raw["result"]["content"][0]["text"], "local a = 1\nlocal b = 2")

        server.handle(_request("tools/call", {
            "name": "screenshot",
            "arguments": {"focus_path": "Workspace.Model", "angle": "top", "distance_scale": 2.0},
        }))
        self.assertEqual(seen[-1][1]["focus_path"], "Workspace.Model")
        self.assertEqual(seen[-1][1]["angle"], "top")

        server.handle(_request("tools/call", {
            "name": "playtest",
            "arguments": {"seconds": 1, "steps": [{"action": "wait", "seconds": 0.5}]},
        }))
        self.assertEqual(seen[-1][1]["steps"], [{"action": "wait", "seconds": 0.5}])

        # open_cloud supports batch changes and http_domains for request_permission_change
        cloud_calls: list[tuple] = []
        cloud_agent = SimpleNamespace(
            cloud=SimpleNamespace(
                request_permission_change=lambda perm, **kw: cloud_calls.append((perm, kw)) or {"ok": True},
            ),
        )
        cloud_tools = build_tools("cloud")
        cloud_server = Server(Connection(factory=lambda: cloud_agent), tools=cloud_tools)
        oc = cloud_server.handle(_request("tools/call", {
            "name": "open_cloud",
            "arguments": {
                "action": "request_permission_change",
                "reason": "Allow HTTP",
                "http_domains": ["example.com"],
            },
        }))
        assert oc is not None
        self.assertFalse(oc["result"]["isError"])
        self.assertEqual(cloud_calls[0][1]["http_domains"], ["example.com"])


SOURCEMAP = {
    "name": "Game",
    "className": "DataModel",
    "filePaths": ["default.project.json"],
    "children": [
        {
            "name": "ReplicatedStorage",
            "className": "ReplicatedStorage",
            "children": [
                {
                    "name": "Shared",
                    "className": "Folder",
                    "children": [
                        {"name": "Rules", "className": "ModuleScript", "filePaths": ["src/shared/Rules.luau"]},
                        {
                            "name": "Inputs",
                            "className": "ModuleScript",
                            "filePaths": ["src/shared/Inputs/init.luau"],
                            "children": [
                                {"name": "Keys", "className": "ModuleScript", "filePaths": ["src/shared/Inputs/Keys.luau"]}
                            ],
                        },
                    ],
                }
            ],
        },
        {
            "name": "ServerScriptService",
            "className": "ServerScriptService",
            "children": [
                {
                    "name": "Server",
                    "className": "Folder",
                    "children": [{"name": "Main", "className": "Script", "filePaths": ["src/server/Main.server.luau"]}],
                }
            ],
        },
    ],
}


class RojoSyncTests(unittest.TestCase):
    def test_script_rows_map_paths_classes_and_files(self) -> None:
        project = Path("C:/proj")
        rows = {row.path: row for row in script_rows(SOURCEMAP, project)}
        self.assertEqual(
            set(rows),
            {
                "game.ReplicatedStorage.Shared.Rules",
                "game.ReplicatedStorage.Shared.Inputs",
                "game.ReplicatedStorage.Shared.Inputs.Keys",
                "game.ServerScriptService.Server.Main",
            },
        )
        self.assertEqual(rows["game.ServerScriptService.Server.Main"].class_name, "Script")
        self.assertTrue(str(rows["game.ReplicatedStorage.Shared.Inputs"].file).endswith("init.luau"))

    def test_managed_roots_are_directory_folders(self) -> None:
        self.assertEqual(
            managed_roots(SOURCEMAP),
            ["game.ReplicatedStorage.Shared", "game.ServerScriptService.Server"],
        )

    def test_studio_scripts_luau_quotes_roots(self) -> None:
        code = studio_scripts_luau(["game.ReplicatedStorage.Shared"])
        self.assertIn('"ReplicatedStorage.Shared"', code)
        self.assertIn("LuaSourceContainer", code)

    def test_sync_writes_changes_recreates_class_flips_and_reports_stale(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            for relative, text in {
                "src/shared/Rules.luau": "return 1\r\n",
                "src/shared/Inputs/init.luau": "return {}\n",
                "src/shared/Inputs/Keys.luau": "return 2\n",
                "src/server/Main.server.luau": "print('hi')\n",
            }.items():
                path = project / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(text.encode("utf-8"))

            writes: list[tuple[str, str, str]] = []
            destroyed: list[str] = []

            def write(path, source, class_name=None):
                writes.append((path, source, class_name))
                return SimpleNamespace(created=path.endswith("Keys"), unchanged=path.endswith("Inputs"))

            agent = SimpleNamespace(
                luau=SimpleNamespace(run_json=lambda *a, **k: {
                    "ReplicatedStorage.Shared.Rules": "Script",  # class flipped to ModuleScript in Git
                    "ReplicatedStorage.Shared.Inputs": "ModuleScript",
                    "ServerScriptService.Server.Main": "Script",
                    "ServerScriptService.Server.Old": "Script",  # gone from Git
                }),
                scripts=SimpleNamespace(write=write),
                datamodel=SimpleNamespace(destroy=lambda path, datamodel=None: destroyed.append(path)),
                context=SimpleNamespace(forget_script=lambda path: None),
            )
            report = sync(agent, project, sourcemap=SOURCEMAP, serve_probe=None)

            self.assertEqual(report.errors, [])
            self.assertIn("ReplicatedStorage.Shared.Rules", destroyed)
            self.assertTrue(any("Rules" in item for item in report.recreated))
            self.assertIn("game.ReplicatedStorage.Shared.Inputs.Keys", report.created)
            self.assertIn("game.ReplicatedStorage.Shared.Inputs", report.unchanged)
            self.assertEqual(report.stale, ["game.ServerScriptService.Server.Old"])
            self.assertNotIn("ServerScriptService.Server.Old", destroyed, "stale scripts stay unless prune")
            rules = next(source for path, source, _ in writes if path.endswith("Rules"))
            self.assertEqual(rules, "return 1\n", "CRLF is normalized before writing")

    def test_dry_run_writes_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder)
            for relative in ("src/shared/Rules.luau", "src/shared/Inputs/init.luau",
                             "src/shared/Inputs/Keys.luau", "src/server/Main.server.luau"):
                path = project / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("return nil\n", encoding="utf-8")

            def fail(*_a, **_k):
                raise AssertionError("dry run must not write")

            agent = SimpleNamespace(
                luau=SimpleNamespace(run_json=lambda *a, **k: {}),
                scripts=SimpleNamespace(write=fail),
                datamodel=SimpleNamespace(destroy=fail),
                context=SimpleNamespace(forget_script=lambda path: None),
            )
            report = sync(agent, project, sourcemap=SOURCEMAP, dry_run=True, serve_probe=None)
            self.assertEqual(len(report.created), 4)
            self.assertTrue(report.summary().startswith("dry run"))

    def _project(self, folder: str) -> Path:
        project = Path(folder)
        for relative, text in {
            "src/shared/Rules.luau": "return 1\r\n",
            "src/shared/Inputs/init.luau": "return {}\n",
            "src/shared/Inputs/Keys.luau": "return 2\n",
            "src/server/Main.server.luau": "print('hi')\n",
        }.items():
            path = project / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text.encode("utf-8"))
        return project

    def test_dry_run_compares_sources(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            project = self._project(folder)

            def fail(*_a, **_k):
                raise AssertionError("dry run must not write")

            agent = SimpleNamespace(
                luau=SimpleNamespace(run_json=lambda *a, **k: {
                    "ReplicatedStorage.Shared.Rules": {"c": "ModuleScript", "s": "return 1\n"},
                    "ReplicatedStorage.Shared.Inputs": {"c": "ModuleScript", "s": "return 'old'\n"},
                    "ServerScriptService.Server.Main": {"c": "Script", "s": "print('hi')\r\n"},
                }),
                scripts=SimpleNamespace(write=fail),
                datamodel=SimpleNamespace(destroy=fail),
                context=SimpleNamespace(forget_script=lambda path: None),
            )
            report = sync(agent, project, sourcemap=SOURCEMAP, dry_run=True, serve_probe=None)
            self.assertEqual(sorted(report.unchanged),
                             ["game.ReplicatedStorage.Shared.Rules", "game.ServerScriptService.Server.Main"],
                             "same text, line endings aside, is unchanged")
            self.assertEqual(report.written, ["game.ReplicatedStorage.Shared.Inputs"])
            self.assertEqual(report.created, ["game.ReplicatedStorage.Shared.Inputs.Keys"])

    def test_sync_skips_unchanged_scripts_without_calling_write(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            project = self._project(folder)
            writes: list[str] = []

            def write(path, source, class_name=None):
                writes.append(path)
                return SimpleNamespace(created=False, unchanged=False)

            agent = SimpleNamespace(
                luau=SimpleNamespace(run_json=lambda *a, **k: {
                    "ReplicatedStorage.Shared.Rules": {"c": "ModuleScript", "s": "return 1\n"},
                    "ReplicatedStorage.Shared.Inputs": {"c": "ModuleScript", "s": "return 'old'\n"},
                    "ReplicatedStorage.Shared.Inputs.Keys": {"c": "ModuleScript", "s": "return 2\n"},
                    "ServerScriptService.Server.Main": {"c": "Script", "s": "print('hi')\r\n"},
                }),
                scripts=SimpleNamespace(write=write),
                datamodel=SimpleNamespace(destroy=lambda *_a, **_k: None),
                context=SimpleNamespace(forget_script=lambda _path: None),
            )
            progress_calls: list[tuple[int, int, str]] = []
            report = sync(
                agent,
                project,
                sourcemap=SOURCEMAP,
                serve_probe=None,
                progress=lambda i, n, p: progress_calls.append((i, n, p)),
            )
            self.assertEqual(writes, ["game.ReplicatedStorage.Shared.Inputs"])
            self.assertEqual(len(report.unchanged), 3)
            self.assertEqual(len(progress_calls), 4)

    def test_scripts_outside_a_root_are_queried_by_path(self) -> None:
        code = studio_scripts_luau([], ["game.StarterPlayer.StarterCharacterScripts.Health"])
        self.assertIn('"StarterPlayer.StarterCharacterScripts.Health"', code)

    def test_refuses_to_write_while_rojo_serve_serves_the_project(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            project = self._project(folder)

            def fail(*_a, **_k):
                raise AssertionError("must not write while rojo serve is the writer")

            agent = SimpleNamespace(
                luau=SimpleNamespace(run_json=fail),
                scripts=SimpleNamespace(write=fail),
                datamodel=SimpleNamespace(destroy=fail),
                context=SimpleNamespace(forget_script=lambda path: None),
            )
            report = sync(agent, project, sourcemap=SOURCEMAP, serve_probe=lambda: "Game")
            self.assertEqual(len(report.errors), 1)
            self.assertIn("rojo serve", report.errors[0])

            agent.luau = SimpleNamespace(run_json=lambda *a, **k: {})
            dry = sync(agent, project, sourcemap=SOURCEMAP, dry_run=True, serve_probe=lambda: "Game")
            self.assertEqual(dry.errors, [])
            self.assertEqual(len(dry.warnings), 1, "a dry run still reports, with a warning")

            other = sync(agent, project, sourcemap=SOURCEMAP, dry_run=True, serve_probe=lambda: "SomeOtherGame")
            self.assertEqual(other.warnings, [], "a different project's serve is not this one's writer")

    def test_msgpack_reply_from_rojo_7_7(self) -> None:
        from rblx_mcp_server.rojo_sync import _msgpack_map

        # The head of a real /api/rojo reply from rojo 7.7.1, re-counted as a 4-entry map.
        body = (b"\x84\xa9sessionId\xd9$28ca1d03-b6ec-4029-acc4-ad6918500c64\xadserverVersion\xa57.7.1"
                b"\xafprotocolVersion\x05\xabprojectName\xacJetpackMania")
        decoded = _msgpack_map(body)
        assert decoded is not None
        self.assertEqual(decoded["projectName"], "JetpackMania")
        self.assertEqual(decoded["protocolVersion"], 5)
        self.assertIsNone(_msgpack_map(b'{"projectName": "x"}'), "JSON is not mistaken for msgpack")
        self.assertIsNone(_msgpack_map(b"\x81\xa1a"), "a truncated reply is refused, not guessed")

    def test_serve_probe_is_none_when_nothing_listens(self) -> None:
        self.assertIsNone(rojo_serve_project(port=1, timeout=0.2))

    def test_sync_uses_project_serve_port_meta_run_context_and_skips_redundant_reads(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            project = self._project(folder)
            (project / "default.project.json").write_text(json.dumps({"name": "Game", "servePort": 39999}), encoding="utf-8")
            (project / "src/server/Main.meta.json").write_text(
                json.dumps({"properties": {"RunContext": "Client"}}),
                encoding="utf-8",
            )
            probed_ports: list[int] = []
            write_calls: list[dict] = []

            def probe(port=34872):
                probed_ports.append(port)

            def write(path, source, *, class_name=None, run_context=None, existing_source=None, ensure_edit=True):
                write_calls.append({
                    "path": path,
                    "class_name": class_name,
                    "run_context": run_context,
                    "existing_source": existing_source,
                    "ensure_edit": ensure_edit,
                })
                return SimpleNamespace(created=existing_source is None, unchanged=False)

            agent = SimpleNamespace(
                luau=SimpleNamespace(run_json=lambda *a, **k: {
                    "ReplicatedStorage.Shared.Rules": {"c": "ModuleScript", "s": "return 1\n"},
                    "ReplicatedStorage.Shared.Inputs": {"c": "ModuleScript", "s": "return 'old'\n"},
                    "ServerScriptService.Server.Main": {"c": "Script", "s": "print('old')\n"},
                }),
                scripts=SimpleNamespace(write=write),
                datamodel=SimpleNamespace(destroy=lambda *_a, **_k: None),
                context=SimpleNamespace(forget_script=lambda _path: None),
            )
            report = sync(agent, project, sourcemap=SOURCEMAP, serve_probe=probe)
            self.assertEqual(probed_ports, [39999])
            self.assertEqual(report.errors, [])
            by_path = {c["path"]: c for c in write_calls}
            self.assertEqual(by_path["game.ServerScriptService.Server.Main"]["run_context"], "Client")
            self.assertEqual(by_path["game.ServerScriptService.Server.Main"]["existing_source"], "print('old')\n")
            self.assertFalse(by_path["game.ServerScriptService.Server.Main"]["ensure_edit"])
            self.assertIsNone(by_path["game.ReplicatedStorage.Shared.Inputs.Keys"]["existing_source"])


class StdioTests(unittest.TestCase):
    def test_subprocess_handshake_over_stdio(self) -> None:
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT / "src")
        frames = "\n".join(json.dumps(item) for item in [
            _request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                    "clientInfo": {"name": "test", "version": "0"}}, 1),
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            _request("tools/list", None, 2),
            _request("ping", None, 3),
        ]) + "\n"
        completed = subprocess.run(
            [sys.executable, "-m", "rblx_mcp_server", "mcp"],
            input=frames,
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            timeout=60,
            check=False,
        )
        lines = [json.loads(line) for line in completed.stdout.splitlines() if line.strip()]
        self.assertEqual([line["id"] for line in lines], [1, 2, 3], completed.stderr)
        self.assertEqual(lines[0]["result"]["serverInfo"]["name"], "rblx-mcp-server")
        self.assertGreaterEqual(len(lines[1]["result"]["tools"]), 10)
        self.assertEqual(lines[2]["result"], {})


if __name__ == "__main__":
    unittest.main()
