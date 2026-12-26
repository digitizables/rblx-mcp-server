from __future__ import annotations

import time
import unittest
from unittest import mock

from rbx_mcp_server.catalog import static_tools
from rbx_mcp_server.errors import (
    AmbiguousOutcome,
    AmbiguousStudioError,
    ModeError,
    NoStudioError,
    StudioConnectionError,
    ToolFailed,
)
from rbx_mcp_server.results import StudioState, ToolResult
from rbx_mcp_server.session import Session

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
    def _connect(self, client: FakeClient):
        from rbx_mcp_server.agent import RobloxStudio

        with mock.patch("rbx_mcp_server.agent.StudioClient.launch", return_value=client):
            return RobloxStudio.connect()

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
        from rbx_mcp_server.agent import RobloxStudio

        client = FakeClient()
        with mock.patch("rbx_mcp_server.agent.StudioClient.launch", return_value=client):
            agent = RobloxStudio.connect(auto_select=False)
        self.assertFalse(client.closed)
        self.assertIsNone(agent.session.studio_id)
        agent.close()


class CatalogAndTransportTests(unittest.TestCase):
    def test_unknown_tool_defaults_to_mutation_unless_read_only_hint(self) -> None:
        from rbx_mcp_server.catalog import Registry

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
        from rbx_mcp_server.catalog import Registry, static_tools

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
        from rbx_mcp_server.services.scripts import ScriptService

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
        from rbx_mcp_server import transport

        with mock.patch.dict("os.environ", {"RBXMCP_STUDIO_MCP_CMD": "custom-mcp --flag"}, clear=False):
            self.assertEqual(transport.default_command(), ["custom-mcp", "--flag"])

        with mock.patch.dict("os.environ", {"HOME": "/Users/test"}, clear=True):
            with (
                mock.patch.object(transport.os, "name", "posix"),
                mock.patch.object(transport.sys, "platform", "darwin"),
                mock.patch("pathlib.Path.is_file", return_value=True),
            ):
                cmd = transport.default_command()
                self.assertEqual(len(cmd), 1)
                self.assertTrue(cmd[0].endswith("StudioMCP"))

    def test_short_stderr_tail_does_not_raise(self) -> None:
        from rbx_mcp_server.transport import StdioTransport

        transport = StdioTransport.__new__(StdioTransport)
        transport._stderr = ["mcp started"]
        self.assertEqual(transport.stderr_tail(), "stderr: mcp started")
        transport._stderr = ["one", "two", "three", "four", "five"]
        self.assertEqual(transport.stderr_tail(), "stderr: two | three | four | five")


if __name__ == "__main__":
    unittest.main()
