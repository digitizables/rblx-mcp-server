from __future__ import annotations

import time
import unittest
from unittest import mock

from rblx_mcp_server.catalog import static_tools
from rblx_mcp_server.errors import (
    AmbiguousOutcome,
    AmbiguousStudioError,
    ModeError,
    NoStudioError,
    StudioConnectionError,
    ToolFailed,
)
from rblx_mcp_server.results import StudioState, ToolResult
from rblx_mcp_server.session import Session

_EDIT = "- Current Studio Mode: Edit\n- Available DataModels: Edit\n- Focused DataModel in the viewport: Edit\n"
_PLAY = "- Current Studio Mode: Play\n- Available DataModels: Client, Server\n- Focused DataModel in the viewport: Client\n"


class FakeClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, dict]] = []
        self.fail_with: Exception | None = None
        self.closed = False
        self.protocol = "test"
        self.transport = type("Transport", (), {"command": ["fake"]})()

    def call_tool_raw(self, name: str, arguments: dict, timeout: float) -> ToolResult:
        self.calls.append((name, dict(arguments)))
        if self.fail_with is not None:
            raise self.fail_with
        if name == "get_studio_state":
            return ToolResult(name=name, text=_EDIT)
        if name == "list_roblox_studios":
            return ToolResult(
                name=name,
                text='{"studios":[{"id":"one","name":"Place1","mode":"Edit"},{"id":"two","name":"Other","mode":"Edit"}]}',
            )
        if name == "script_read":
            return ToolResult(name=name, text="1→print('hi')\n")
        return ToolResult(name=name, text='{"ok":true}')

    def list_tools(self) -> list[dict]:
        return [{"name": spec.name, "description": spec.summary, "inputSchema": {"type": "object"}} for spec in static_tools().values() if not spec.documented_only]

    def close(self) -> None:
        self.closed = True


class SessionTests(unittest.TestCase):
    def _session(self) -> tuple[Session, FakeClient]:
        client = FakeClient()
        session = Session(client)  # type: ignore[arg-type]
        session.start()
        session.studio_id = "one"
        session._state = StudioState(mode="Edit", available=("Edit",), focused="Edit", playing=False, raw_text=_EDIT)
        session._state_at = time.monotonic()
        return session, client

    def test_injects_studio_and_edit_datamodel(self) -> None:
        session, client = self._session()
        session.call("search_game_tree", {"path": "Workspace", "max_depth": 2})
        name, args = client.calls[-1]
        self.assertEqual(name, "search_game_tree")
        self.assertEqual(args["studio_id"], "one")
        self.assertEqual(args["datamodel_type"], "Edit")

    def test_refuses_script_edit_while_playing(self) -> None:
        session, _client = self._session()
        session._state = StudioState(mode="Play", available=("Client", "Server"), focused="Client", playing=True, raw_text=_PLAY)
        with self.assertRaises(ModeError):
            session.call("multi_edit", {"file_path": "game.ServerScriptService.A", "edits": []})

    def test_does_not_guess_client_or_server(self) -> None:
        session, _client = self._session()
        session._state = StudioState(mode="Play", available=("Client", "Server"), focused="Client", playing=True, raw_text=_PLAY)
        with self.assertRaises(ModeError):
            session.call("execute_luau", {"code": "return 1"})

    def test_mutation_drop_is_ambiguous_and_does_not_repeat(self) -> None:
        session, client = self._session()
        client.fail_with = StudioConnectionError("dropped")
        session.reconnect_hook = lambda: None
        with self.assertRaises(AmbiguousOutcome):
            session.call("execute_luau", {"code": "return 1"}, datamodel="Edit")
        self.assertEqual(len(client.calls), 1)

    def test_ambiguous_studios(self) -> None:
        session, _client = self._session()
        session.studio_id = None
        with self.assertRaises(AmbiguousStudioError):
            session.select()

    def test_tool_error_is_not_retried_when_it_is_a_real_failure(self) -> None:
        session, client = self._session()

        def boom(_name: str, _arguments: dict, _timeout: float) -> ToolResult:
            return ToolResult(name="script_read", text="Script was not found", is_error=True)

        client.call_tool_raw = boom  # type: ignore[method-assign]
        with self.assertRaises(ToolFailed):
            session.call("script_read", {"target_file": "game.ServerScriptService.Missing"})


class _StudioList(FakeClient):
    def __init__(self, payload: str) -> None:
        super().__init__()
        self.payload = payload

    def call_tool_raw(self, name: str, arguments: dict, timeout: float) -> ToolResult:
        if name == "list_roblox_studios":
            self.calls.append((name, dict(arguments)))
            return ToolResult(name=name, text=self.payload)
        return super().call_tool_raw(name, arguments, timeout)


class ConnectCleanupTests(unittest.TestCase):
    def _connect(self, client: FakeClient, *, wait_seconds: float = 0.0):
        from rblx_mcp_server.agent import RobloxStudio

        with mock.patch("rblx_mcp_server.agent.StudioClient.launch", return_value=client):
            return RobloxStudio.connect(wait_seconds=wait_seconds)

    def test_select_failure_closes_the_client(self) -> None:
        ambiguous = FakeClient()
        with self.assertRaises(AmbiguousStudioError):
            self._connect(ambiguous)
        self.assertTrue(ambiguous.closed)

        empty = _StudioList('{"studios":[]}')
        with self.assertRaises(NoStudioError):
            self._connect(empty)
        self.assertTrue(empty.closed)

    def test_successful_connect_leaves_the_client_open(self) -> None:
        client = _StudioList('{"studios":[{"id":"one","name":"Place1","mode":"Edit"}]}')
        agent = self._connect(client)
        self.assertFalse(client.closed)
        self.assertEqual(agent.session.studio_id, "one")
        agent.close()
        self.assertTrue(client.closed)

    def test_connect_auto_select_false_with_multiple_studios(self) -> None:
        from rblx_mcp_server.agent import RobloxStudio

        client = FakeClient()
        with mock.patch("rblx_mcp_server.agent.StudioClient.launch", return_value=client):
            agent = RobloxStudio.connect(auto_select=False)
        self.assertFalse(client.closed)
        self.assertIsNone(agent.session.studio_id)
        agent.close()

    def test_connect_waits_for_delayed_studio_ipc(self) -> None:
        responses = iter([
            '{"studios":[]}',
            '{"studios":[]}',
            '{"studios":[{"id":"one","name":"Place1","mode":"Edit"}]}',
        ])

        class _DelayedClient(FakeClient):
            def call_tool_raw(self, name: str, arguments: dict, timeout: float) -> ToolResult:
                if name == "list_roblox_studios":
                    self.calls.append((name, dict(arguments)))
                    return ToolResult(name=name, text=next(responses))
                return super().call_tool_raw(name, arguments, timeout)

        client = _DelayedClient()
        with mock.patch("rblx_mcp_server.session.time.sleep"):
            agent = self._connect(client, wait_seconds=5.0)
        self.assertEqual(agent.session.studio_id, "one")
        self.assertEqual(sum(1 for name, _ in client.calls if name == "list_roblox_studios"), 3)
        agent.close()


class CatalogAndTransportTests(unittest.TestCase):
    def test_unknown_tool_defaults_to_mutation_unless_read_only_hint(self) -> None:
        from rblx_mcp_server.catalog import Registry

        registry = Registry()
        registry.refresh([
            {"name": "mystery_write", "description": "no hint"},
            {"name": "mystery_read", "description": "read only", "annotations": {"readOnlyHint": True}},
        ])
        w = registry.get("mystery_write")
        r = registry.get("mystery_read")
        self.assertEqual(w.retry, "mutation")
        self.assertTrue(w.mutates)
        self.assertEqual(r.retry, "read")
        self.assertFalse(r.mutates)

    def test_new_studio_tools_and_skill_aliases(self) -> None:
        from rblx_mcp_server.catalog import Registry, static_tools

        tools = static_tools()
        for name in (
            "get_best_practices",
            "get_permissions",
            "request_permission_change",
            "list_place",
            "open_place",
            "close_place",
            "list_plugin_guis",
            "capture_plugin_gui",
            "list_roblox_skills",
            "get_roblox_skill",
            "generate_animation",
            "generate_animation_from_video",
            "generate_avatar",
        ):
            self.assertIn(name, tools)
            self.assertFalse(tools[name].documented_only)

        registry = Registry()
        registry.refresh([{"name": "list_roblox_skills"}, {"name": "get_roblox_skill"}])
        self.assertEqual(registry.get("list_skills").name, "list_roblox_skills")
        self.assertEqual(registry.get("skill").name, "get_roblox_skill")

        legacy = Registry()
        legacy.refresh([{"name": "list_skills"}, {"name": "skill"}])
        self.assertEqual(legacy.get("list_roblox_skills").name, "list_skills")
        self.assertEqual(legacy.get("get_roblox_skill").name, "skill")

    def test_close_place_clears_studio_id(self) -> None:
        client = FakeClient()
        session = Session(client)  # type: ignore[arg-type]
        session.start()
        session.studio_id = "one"
        session.call("close_place", {})
        self.assertIsNone(session.studio_id)

    def test_script_write_skips_ensure_folders_for_existing_script(self) -> None:
        from rblx_mcp_server.services.scripts import ScriptService

        client = FakeClient()
        session = Session(client)  # type: ignore[arg-type]
        session.start()
        session.studio_id = "one"
        session._state = StudioState(mode="Edit", available=("Edit",), focused="Edit", playing=False, raw_text=_EDIT)
        session._state_at = time.monotonic()
        service = ScriptService(session)
        service.write("game.ServerScriptService.Folder.Existing", "print('updated')\n")
        called_tools = [name for name, _args in client.calls]
        self.assertNotIn("execute_luau", called_tools)
        self.assertIn("multi_edit", called_tools)

    def test_transport_default_command_macos_and_override(self) -> None:
        from rblx_mcp_server import transport

        with mock.patch.dict("os.environ", {"RBLXMCP_STUDIO_MCP_CMD": "custom-mcp --flag"}, clear=False):
            self.assertEqual(transport.default_command(), ["custom-mcp", "--flag"])

        class _FakePath:
            def __init__(self, raw: str) -> None:
                self._raw = raw

            @classmethod
            def home(cls) -> _FakePath:
                return cls("/Users/test")

            def __truediv__(self, other: str) -> _FakePath:
                return _FakePath(f"{self._raw}/{other}")

            def is_file(self) -> bool:
                return True

            def __str__(self) -> str:
                return self._raw

        with (
            mock.patch.dict("os.environ", {"HOME": "/Users/test"}, clear=True),
            mock.patch.object(transport.os, "name", "posix"),
            mock.patch.object(transport.sys, "platform", "darwin"),
            mock.patch.object(transport, "Path", _FakePath),
        ):
            cmd = transport.default_command()
            self.assertEqual(len(cmd), 1)
            self.assertTrue(cmd[0].endswith("StudioMCP"))

    def test_short_stderr_tail_does_not_raise(self) -> None:
        from rblx_mcp_server.transport import StdioTransport

        transport = StdioTransport.__new__(StdioTransport)
        transport._stderr = ["mcp started"]
        self.assertEqual(transport.stderr_tail(), "stderr: mcp started")
        transport._stderr = ["one", "two", "three", "four", "five"]
        self.assertEqual(transport.stderr_tail(), "stderr: two | three | four | five")

    def test_generate_animation_injects_edit_and_input_tools_pick_datamodel(self) -> None:
        client = FakeClient()
        session = Session(client)  # type: ignore[arg-type]
        session.start()
        session.studio_id = "one"
        session._state = StudioState(mode="Edit", available=("Edit",), focused="Edit", playing=False, raw_text=_EDIT)
        session._state_at = time.monotonic()

        session.call("generate_animation", {"textPrompt": "wave"})
        self.assertEqual(client.calls[-1][1]["datamodel_type"], "Edit")

        session.call("user_keyboard_input", {"actions": [{"action": "keyPress", "key_code": "E"}], "plugin_gui_id": "edit_explorer"})
        self.assertEqual(client.calls[-1][1]["datamodel_type"], "Edit")

        session.call("user_mouse_input", {"actions": [{"action": "mouseButtonClick", "mouse_button": "left", "x": 10, "y": 10}], "plugin_gui_id": "edit_explorer"})
        self.assertEqual(client.calls[-1][1]["datamodel_type"], "Edit")

        session._state = StudioState(mode="Play", available=("Client", "Server"), focused="Client", playing=True, raw_text=_PLAY)
        session.call("user_keyboard_input", {"actions": [{"action": "keyPress", "key_code": "Space"}]})
        self.assertEqual(client.calls[-1][1]["datamodel_type"], "Client")

        with self.assertRaises(ModeError):
            session.call("execute_luau", {"code": "return 1"})

    def test_extended_keycodes_are_accepted(self) -> None:
        from rblx_mcp_server.keys import require_key

        for key in ("World0", "World95", "Thumbstick1Up", "Thumbstick2Right", "MouseWheel", "TrackpadPan", "ButtonCenter", "SpatialOrientation"):
            self.assertEqual(require_key(key), key)

    def test_windows_close_runs_taskkill_before_terminate(self) -> None:
        from rblx_mcp_server import transport

        events: list[str] = []

        class FakeProc:
            pid = 4321

            def __init__(self) -> None:
                self.alive = True

            def poll(self):
                return None if self.alive else 0

            def terminate(self) -> None:
                events.append("terminate")
                self.alive = False

            def wait(self, timeout=None) -> int:
                events.append("wait")
                return 0

            def kill(self) -> None:
                events.append("kill")
                self.alive = False

        t = transport.StdioTransport.__new__(transport.StdioTransport)
        t._closed = False
        t.proc = FakeProc()  # type: ignore[assignment]
        t._lock = __import__("threading").Lock()
        t._pending = {}

        def fake_run(cmd, **_kwargs):
            events.append(f"taskkill:{cmd[0]}")

        with mock.patch.object(transport.os, "name", "nt"), mock.patch.object(transport.subprocess, "run", side_effect=fake_run):
            t.close()

        self.assertEqual(events[0], "taskkill:taskkill")
        self.assertLess(events.index("taskkill:taskkill"), events.index("terminate"))

    def test_headless_command_flags_and_validation(self) -> None:
        from rblx_mcp_server.transport import headless_command

        cmd_place = headless_command(place_id=12345, binary="/fake/Studio")
        self.assertEqual(cmd_place, [str(__import__("pathlib").Path("/fake/Studio")), "--headless", "-placeId", "12345"])

        cmd_file = headless_command(file_path="C:/game/place.rbxl", binary="/fake/Studio")
        self.assertIn("--headless", cmd_file)
        self.assertIn("-localPlaceFile", cmd_file)

        with self.assertRaises(ValueError):
            headless_command(place_id=1, file_path="a.rbxl", binary="/fake/Studio")


class ServiceEnhancementTests(unittest.TestCase):
    def _session(self, mode: str = "Edit") -> tuple[Session, FakeClient]:
        client = FakeClient()
        session = Session(client)  # type: ignore[arg-type]
        session.start()
        session.studio_id = "one"
        if mode == "Play":
            session._state = StudioState(mode="Play", available=("Client", "Server"), focused="Client", playing=True, raw_text=_PLAY)
        else:
            session._state = StudioState(mode="Edit", available=("Edit",), focused="Edit", playing=False, raw_text=_EDIT)
        session._state_at = time.monotonic()
        return session, client

    def test_cloud_invoke_401_and_waf_403_handling(self) -> None:
        from rblx_mcp_server.errors import PermissionDenied
        from rblx_mcp_server.services.cloud import CloudService

        session, client = self._session()
        cloud = CloudService(session)

        # Payload containing "401" as an ID must NOT retry a mutation.
        calls: list[dict] = []

        def ok_with_401_id(_name, args, _timeout):
            calls.append(args)
            return ToolResult(name="open_cloud_invoke", text='{"id": 401999, "status": 200}')

        client.call_tool_raw = ok_with_401_id  # type: ignore[method-assign]
        res = cloud.invoke("POST", "/cloud/v2/items", body='{"name":"x"}', body_encoding="multipart")
        self.assertEqual(res["id"], 401999)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["bodyEncoding"], "multipart")

        # Real HTTP 401 retries once.
        calls.clear()

        def real_401(_name, args, _timeout):
            calls.append(args)
            if len(calls) == 1:
                return ToolResult(name="open_cloud_invoke", text="HTTP 401 Unauthorized")
            return ToolResult(name="open_cloud_invoke", text='{"ok": true}')

        client.call_tool_raw = real_401  # type: ignore[method-assign]
        self.assertEqual(cloud.invoke("GET", "/cloud/v2/universes/1"), {"ok": True})
        self.assertEqual(len(calls), 2)

        # WAF 403 / error code 9009 must NOT raise PermissionDenied.
        def waf_403(_name, _args, _timeout):
            return ToolResult(name="open_cloud_invoke", text='{"status": 403, "code": 9009, "message": "WAF Blocked Request"}')

        client.call_tool_raw = waf_403  # type: ignore[method-assign]
        waf_res = cloud.invoke("GET", "/cloud/v2/universes/1")
        self.assertEqual(waf_res["code"], 9009)

        # Real scope 403 still raises PermissionDenied.
        def real_403(_name, _args, _timeout):
            return ToolResult(name="open_cloud_invoke", text="HTTP 403 Forbidden: scope has not been granted")

        client.call_tool_raw = real_403  # type: ignore[method-assign]
        with self.assertRaises(PermissionDenied):
            cloud.invoke("GET", "/cloud/v2/universes/1")

        with self.assertRaises(ValueError):
            cloud.invoke("POST", "/cloud/v2/items", body_encoding="xml")

    def test_asset_service_async_and_new_wrappers(self) -> None:
        from rblx_mcp_server.services.assets import _ASYNC_TOOLS, AssetService

        for tool_name in ("generate_scene", "generate_texture", "generate_avatar", "auto_setup_avatar"):
            self.assertIn(tool_name, _ASYNC_TOOLS)

        session, client = self._session()
        assets = AssetService(session, sleep=lambda _s: None)
        assets.generate_scene("a cozy village", use_mesh_gen=True, wait=False)
        self.assertEqual(client.calls[-1][0], "generate_scene")
        self.assertTrue(client.calls[-1][1]["async"])

        assets.generate_texture("rusty metal", instance_path="Workspace.Box", model="Fast", wait=False)
        self.assertEqual(client.calls[-1][0], "generate_texture")
        self.assertTrue(client.calls[-1][1]["async"])

        assets.generate_avatar("silver knight", pipeline_name="npc", wait=False)
        self.assertEqual(client.calls[-1][0], "generate_avatar")
        self.assertTrue(client.calls[-1][1]["async"])

        assets.generate_animation(prompt="jump", duration=2.0)
        self.assertEqual(client.calls[-1][0], "generate_animation")
        self.assertEqual(client.calls[-1][1]["datamodel_type"], "Edit")

        assets.segment_mesh(["body", "wheels"], instance_path="Workspace.Car")
        self.assertEqual(client.calls[-1][0], "segment_mesh")

    def test_input_service_plugin_gui_and_capture_helpers(self) -> None:
        from rblx_mcp_server.errors import EditError
        from rblx_mcp_server.services.capture import CaptureService
        from rblx_mcp_server.services.input_sim import InputService

        session, client = self._session(mode="Edit")
        inp = InputService(session)
        inp.click(x=40, y=50, plugin_gui_id="edit_explorer")
        self.assertEqual(client.calls[-1][0], "user_mouse_input")
        self.assertEqual(client.calls[-1][1]["datamodel_type"], "Edit")
        self.assertEqual(client.calls[-1][1]["plugin_gui_id"], "edit_explorer")

        inp.move_to(x=10, y=20, plugin_gui_id="edit_explorer")
        self.assertEqual(client.calls[-1][1]["actions"][0]["action"], "moveTo")

        inp.scroll("up", steps=2, x=10, y=20, plugin_gui_id="edit_explorer")
        self.assertEqual(len(client.calls[-1][1]["actions"]), 2)
        self.assertEqual(client.calls[-1][1]["actions"][0]["action"], "scrollUp")

        inp.type_text("Coins", plugin_gui_id="edit_explorer")
        self.assertEqual(client.calls[-1][1]["datamodel_type"], "Edit")
        self.assertEqual(client.calls[-1][1]["plugin_gui_id"], "edit_explorer")

        with self.assertRaises(EditError):
            inp.click(instance_path="LocalPlayer.PlayerGui.Btn", plugin_gui_id="edit_explorer")

        cap = CaptureService(session)
        cap.list_plugin_guis()
        self.assertEqual(client.calls[-1][0], "list_plugin_guis")
        cap.plugin_gui("edit_explorer")
        self.assertEqual(client.calls[-1][0], "capture_plugin_gui")
        self.assertEqual(client.calls[-1][1]["plugin_gui_id"], "edit_explorer")

    def test_script_write_run_context_and_multi_replace(self) -> None:
        from rblx_mcp_server.errors import EditError
        from rblx_mcp_server.services.scripts import ScriptService

        session, client = self._session(mode="Edit")
        svc = ScriptService(session)
        svc.write(
            "game.ReplicatedStorage.ClientBoot",
            "print('boot')\n",
            class_name="Script",
            run_context="Client",
            existing_source=None,
            ensure_edit=False,
        )
        names = [name for name, _args in client.calls]
        self.assertIn("multi_edit", names)
        self.assertIn("execute_luau", names)
        luau_code = next(args["code"] for name, args in client.calls if name == "execute_luau")
        self.assertIn("Enum.RunContext.Client", luau_code)

        with self.assertRaises(EditError):
            svc.write("game.ReplicatedStorage.Bad", "", class_name="Script", run_context="Bogus")

        client.calls.clear()

        def read_two_lines(name, args, _timeout):
            client.calls.append((name, dict(args)))
            if name == "get_studio_state":
                return ToolResult(name=name, text=_EDIT)
            if name == "script_read":
                return ToolResult(name=name, text="1→local a = 1\n2→local b = 2\n")
            return ToolResult(name=name, text='{"ok":true}')

        client.call_tool_raw = read_two_lines  # type: ignore[method-assign]
        svc.multi_replace(
            "game.ServerScriptService.Main",
            [
                {"old": "local a = 1", "new": "local a = 10"},
                {"old": "local b = 2", "new": "local b = 20"},
            ],
        )
        me_calls = [args for name, args in client.calls if name == "multi_edit"]
        self.assertEqual(len(me_calls), 1)
        self.assertEqual(len(me_calls[0]["edits"]), 2)

    def test_datamodel_injection_for_capture_inspect_scripts_and_assets(self) -> None:
        from rblx_mcp_server.services.assets import AssetService
        from rblx_mcp_server.services.capture import CaptureService
        from rblx_mcp_server.services.datamodel import DataModelService
        from rblx_mcp_server.services.scripts import ScriptService

        session, client = self._session(mode="Edit")
        cap = CaptureService(session)
        dm = DataModelService(session)
        scripts = ScriptService(session)
        assets = AssetService(session, sleep=lambda _s: None)

        cap.screenshot(position=(0, 10, 20), look_at=(0, 0, 0))
        self.assertEqual(client.calls[-1][0], "screen_capture")
        self.assertEqual(client.calls[-1][1]["datamodel_type"], "Edit")

        dm.inspect("Workspace.Baseplate")
        self.assertEqual(client.calls[-1][0], "inspect_instance")
        self.assertEqual(client.calls[-1][1]["datamodel_type"], "Edit")

        scripts.read("game.ServerScriptService.Main")
        self.assertEqual(client.calls[-1][0], "script_read")
        self.assertEqual(client.calls[-1][1]["datamodel_type"], "Edit")

        scripts.grep("print")
        self.assertEqual(client.calls[-1][0], "script_grep")
        self.assertEqual(client.calls[-1][1]["datamodel_type"], "Edit")

        scripts.find("Main")
        self.assertEqual(client.calls[-1][0], "script_search")
        self.assertEqual(client.calls[-1][1]["datamodel_type"], "Edit")

        assets.insert("12345", name="Tree", asset_type="Model", parent="Workspace")
        self.assertEqual(client.calls[-1][0], "insert_asset")
        self.assertEqual(client.calls[-1][1]["datamodel_type"], "Edit")

        assets.generate_animation_from_video("C:/clips/run.mp4", instance_path="Workspace.Rig")
        self.assertEqual(client.calls[-1][0], "generate_animation_from_video")
        self.assertEqual(client.calls[-1][1]["datamodel_type"], "Edit")
        self.assertEqual(client.calls[-1][1]["video_path"], "C:/clips/run.mp4")

        # Play mode: screen_capture picks Client, scripts/inspect default to Server, insert_asset refuses.
        session._state = StudioState(mode="Play", available=("Client", "Server"), focused="Client", playing=True, raw_text=_PLAY)
        session._state_at = time.monotonic()

        cap.screenshot()
        self.assertEqual(client.calls[-1][0], "screen_capture")
        self.assertEqual(client.calls[-1][1]["datamodel_type"], "Client")

        dm.inspect("Workspace.Baseplate")
        self.assertEqual(client.calls[-1][1]["datamodel_type"], "Server")

        dm.inspect("Workspace.Baseplate", datamodel="Client")
        self.assertEqual(client.calls[-1][1]["datamodel_type"], "Client")

        scripts.read("game.ServerScriptService.Main")
        self.assertEqual(client.calls[-1][1]["datamodel_type"], "Server")

        scripts.grep("print")
        self.assertEqual(client.calls[-1][1]["datamodel_type"], "Server")

        scripts.find("Main")
        self.assertEqual(client.calls[-1][1]["datamodel_type"], "Server")

        with self.assertRaises(ModeError):
            assets.insert("12345")

    def test_registry_syncs_datamodels_and_studio_id_from_live_schema(self) -> None:
        from rblx_mcp_server.catalog import Registry

        registry = Registry()
        registry.refresh([
            {
                "name": "screen_capture",
                "description": "legacy without datamodel_type",
                "inputSchema": {
                    "type": "object",
                    "properties": {"capture_id": {"type": "string"}, "studio_id": {"type": "string"}},
                    "required": ["capture_id", "studio_id"],
                },
            },
            {
                "name": "inspect_instance",
                "description": "empty properties preserves overlay",
                "inputSchema": {"type": "object"},
            },
            {
                "name": "future_tool_dm",
                "description": "unlisted with datamodel_type",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "datamodel_type": {"type": "string", "enum": ["Edit", "Client"]},
                        "studio_id": {"type": "string"},
                    },
                    "required": ["datamodel_type", "studio_id"],
                },
            },
            {
                "name": "future_tool_global",
                "description": "unlisted without studio_id",
                "inputSchema": {
                    "type": "object",
                    "properties": {"query": {"type": "string"}},
                },
            },
        ])
        # Older build schema without datamodel_type clears overlay datamodels.
        self.assertEqual(registry.get("screen_capture").datamodels, ())
        # Minimal schema without properties preserves overlay datamodels.
        self.assertEqual(registry.get("inspect_instance").datamodels, ("Edit", "Client", "Server"))
        # Unlisted tools derive datamodels and requires_studio_id from live schema.
        future_dm = registry.get("future_tool_dm")
        self.assertEqual(future_dm.datamodels, ("Edit", "Client"))
        self.assertTrue(future_dm.requires_studio_id)
        future_global = registry.get("future_tool_global")
        self.assertEqual(future_global.datamodels, ())
        self.assertFalse(future_global.requires_studio_id)

    def test_nested_apply_scene_query_focus_screenshot_luau_diff_and_permissions(self) -> None:
        from rblx_mcp_server.errors import EditError
        from rblx_mcp_server.services.capture import CaptureService
        from rblx_mcp_server.services.cloud import CloudService
        from rblx_mcp_server.services.datamodel import DataModelService
        from rblx_mcp_server.services.luau import LuauService
        from rblx_mcp_server.services.scripts import ScriptService

        session, client = self._session(mode="Edit")

        def custom_call(name, args, _timeout):
            client.calls.append((name, dict(args)))
            if name == "get_studio_state":
                return ToolResult(name=name, text=_EDIT)
            if name == "execute_luau":
                code = args.get("code", "")
                if "camera_position" in code or "look_at" in code:
                    return ToolResult(
                        name=name,
                        text='{"ok":true,"path":"Workspace.Shop","position":[10,8,10],"look_at":[0,2,0]}',
                    )
                if "items" in code and "matched" in code:
                    return ToolResult(
                        name=name,
                        text='{"ok":true,"root":"Workspace","matched":1,"returned":1,"truncated":false,"items":[{"path":"Workspace.Shop","name":"Shop","className":"Model"}]}',
                    )
                if "paths" in code or "apply(" in code:
                    return ToolResult(
                        name=name,
                        text='{"ok":true,"paths":["StarterGui.HUD","StarterGui.HUD.Panel","StarterGui.HUD.Panel.Title"]}',
                    )
                return ToolResult(name=name, text='{"ok":true,"value":{"count":3}}')
            if name == "script_read":
                return ToolResult(name=name, text="1→local a = 1\n2→local b = 2\n")
            return ToolResult(name=name, text='{"ok":true}')

        client.call_tool_raw = custom_call  # type: ignore[method-assign]

        # 1) Nested apply_instances flattens parent-first.
        dm = DataModelService(session)
        paths = dm.apply([
            {
                "parent": "StarterGui",
                "name": "HUD",
                "class_name": "ScreenGui",
                "children": [
                    {
                        "name": "Panel",
                        "class_name": "Frame",
                        "children": [{"name": "Title", "class_name": "TextLabel"}],
                    }
                ],
            }
        ])
        self.assertEqual(paths, ["StarterGui.HUD", "StarterGui.HUD.Panel", "StarterGui.HUD.Panel.Title"])
        apply_code = client.calls[-1][1]["code"]
        self.assertLess(apply_code.index("HUD"), apply_code.index("StarterGui.HUD.Panel"))

        # 2) scene_query passes filters and returns structured dict.
        queried = dm.query_scene("Workspace", class_name="Model", tag="ShopTag", name_contains="sh", properties=["PrimaryPart"], limit=25)
        self.assertEqual(queried["matched"], 1)
        q_code = client.calls[-1][1]["code"]
        self.assertIn("IsA", q_code)
        self.assertIn("ShopTag", q_code)
        self.assertIn("PrimaryPart", q_code)

        # 3) focus_path screenshot computes camera_position and look_at_position.
        cap = CaptureService(session)
        cap.screenshot(focus_path="game.Workspace.Shop", angle="front", distance_scale=2.0)
        sc_name, sc_args = client.calls[-1]
        self.assertEqual(sc_name, "screen_capture")
        self.assertEqual(sc_args["camera_position"], [10.0, 8.0, 10.0])
        self.assertEqual(sc_args["look_at_position"], [0.0, 2.0, 0.0])
        with self.assertRaises(EditError):
            cap.screenshot(focus_path="Workspace.Shop", position=(0, 5, 10), look_at=(0, 0, 0))

        # 4) LuauService forwards timeout and run_structured handles multi-line blocks.
        luau = LuauService(session)
        luau.run("print(1)", timeout=450)
        self.assertEqual(client.calls[-1][1]["timeout"], 450)
        with self.assertRaises(EditError):
            luau.run("print(1)", timeout=1200)
        structured = luau.run_structured("local x = 3\nreturn { count = x }")
        self.assertEqual(structured, {"value": {"count": 3}})

        # 5) ScriptService populates compact unified diff on write and multi_replace.
        scripts = ScriptService(session)
        w_res = scripts.write("game.ServerScriptService.Main", "local a = 1\nlocal b = 99\n")
        self.assertIn("-local b = 2", w_res.diff)
        self.assertIn("+local b = 99", w_res.diff)
        r_res = scripts.replace("game.ServerScriptService.Main", "local a = 1", "local a = 42")
        self.assertIn("-local a = 1", r_res.diff)
        self.assertIn("+local a = 42", r_res.diff)
        doc = scripts.read("game.ServerScriptService.Main")
        self.assertEqual(doc.numbered_source(start=10), "10→local a = 1\n11→local b = 2")

        # 6) CloudService.request_permission_change supports changes & http_domains.
        cloud = CloudService(session)
        cloud.request_permission_change(
            reason="Allow API and datastore read",
            changes=[{"permission": "open-cloud:universe-datastores.objects:read", "allowed": True}],
            http_domains=["api.example.com"],
        )
        perm_args = client.calls[-1][1]
        self.assertEqual(perm_args["http_domains"], ["api.example.com"])
        self.assertEqual(len(perm_args["changes"]), 1)
        with self.assertRaises(ValueError):
            cloud.request_permission_change(reason="nothing specified")


if __name__ == "__main__":
    unittest.main()
