from __future__ import annotations

import json
import unittest

from rblx_mcp_server.errors import EditError, HighRiskRefused, UnyieldingLuau
from rblx_mcp_server.framing import FrameDecoder, encode_message
from rblx_mcp_server.luau_gen import apply_chunk, luau_literal, luau_string, yield_risk
from rblx_mcp_server.parsers import (
    console_delta,
    parse_inspect,
    parse_script_read,
    parse_studio_state,
    parse_studios,
    parse_tree,
)
from rblx_mcp_server.paths import recommend_script_class, script_tool_path, tree_path
from rblx_mcp_server.services.cloud import assess_cloud_call
from rblx_mcp_server.services.scripts import escape_luau_pattern


class FramingTests(unittest.TestCase):
    def test_ndjson_and_split_chunks(self) -> None:
        decoder = FrameDecoder()
        first = decoder.feed(b'{"jsonrpc":"2.0","id":1,"result":{"ok":true}}\n{"json')
        self.assertEqual(first[0]["id"], 1)
        second = decoder.feed(b'rpc":"2.0","id":2,"result":{}}\n')
        self.assertEqual(second[0]["id"], 2)

    def test_content_length(self) -> None:
        body = b'{"jsonrpc":"2.0","id":7,"result":{"tools":[]}}'
        frame = b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body
        messages = FrameDecoder().feed(frame)
        self.assertEqual(messages[0]["id"], 7)

    def test_encode_is_one_line(self) -> None:
        raw = encode_message({"a": "line\nbreak"})
        self.assertTrue(raw.endswith(b"\n"))
        self.assertEqual(raw.count(b"\n"), 1)
        self.assertIn("line\\nbreak", raw.decode())

    def test_split_utf8_after_complete_frame(self) -> None:
        decoder = FrameDecoder()
        emoji = "🔥".encode()
        first = decoder.feed(b'{"jsonrpc":"2.0","id":1,"result":{"text":"ok"}}\n{"jsonrpc":"2.0","id":2,"msg":"' + emoji[:2])
        self.assertEqual(len(first), 1)
        self.assertEqual(first[0]["id"], 1)
        second = decoder.feed(emoji[2:] + b'"}\n')
        self.assertEqual(len(second), 1)
        self.assertEqual(second[0]["msg"], "🔥")


class ParserTests(unittest.TestCase):
    def test_studios_payload(self) -> None:
        text = json.dumps(
            {
                "studios": [
                    {
                        "id": "abc",
                        "mode": "Edit",
                        "name": "Place1",
                        "persistedToCloud": False,
                        "state": "- Current Studio Mode: Edit\n- Available DataModels: Edit\n",
                    }
                ]
            }
        )
        studios = parse_studios(text)
        self.assertEqual(studios[0].id, "abc")
        self.assertFalse(studios[0].persisted_to_cloud)

    def test_state_bullets(self) -> None:
        edit = parse_studio_state(
            "- Current Studio Mode: Edit\n- Available DataModels: Edit\n- Focused DataModel in the viewport: Edit\n"
        )
        self.assertFalse(edit.playing)
        self.assertTrue(edit.can_edit_scripts)
        play = parse_studio_state(
            "- Current Studio Mode: Play\n- Available DataModels: Client, Server\n- Focused DataModel in the viewport: Client\n"
        )
        self.assertTrue(play.playing)
        self.assertEqual(play.available, ("Client", "Server"))

    def test_tree_with_truncation_note(self) -> None:
        text = 'Note: Output limited to 30 nodes (results truncated)\n\n[{"name":"Workspace","className":"Workspace","fullPath":"Workspace","parentName":"Place1"}]'
        page = parse_tree(text)
        self.assertTrue(page.truncated)
        self.assertEqual(page.nodes[0].full_path, "Workspace")

    def test_inspect_empty_property_list(self) -> None:
        text = json.dumps(
            {
                "path": "Workspace",
                "name": "Workspace",
                "className": "Workspace",
                "uniqueId": "u",
                "properties": [],
                "children": {"immediateChildren": [{"path": "Workspace.Baseplate", "className": "Part"}], "childrenCount": 1, "totalDescendants": 1},
            }
        )
        inspected = parse_inspect(text).matches[0]
        self.assertTrue(inspected.properties_missing)
        self.assertEqual(inspected.children[0]["path"], "Workspace.Baseplate")

    def test_script_round_trip(self) -> None:
        raw = "1→local value = 1\n2→print(value)\n"
        document = parse_script_read("game.ServerScriptService.Hello", raw)
        self.assertEqual(document.source, "local value = 1\nprint(value)")
        self.assertTrue(document.numbered)

    def test_console_delta_and_stack(self) -> None:
        previous = "old line\n"
        current = "old line\nServerScriptService.Hello:3: attempt to index nil\nStack Begin\nScript 'Hello', Line 3\nStack End\n"
        delta = console_delta(previous, current)
        self.assertFalse(delta.reset)
        self.assertTrue(any("Stack Begin" in item for item in delta.errors))

    def test_scrolled_console_keeps_the_tail_as_the_boundary(self) -> None:
        previous = "one\ntwo\nthree\nfour\nfive\n"
        current = "two\nthree\nfour\nfive\nsix from this run\n"
        delta = console_delta(previous, current)
        self.assertFalse(delta.reset)
        self.assertEqual(delta.text, "six from this run\n")

    def test_repeated_tail_keeps_the_error_after_the_first_copy(self) -> None:
        poll = "[MoonMcpBridge] polling http://127.0.0.1:8765/poll"
        previous = "\n".join([poll] * 6) + "\n"
        current = "\n".join([poll] * 4 + ["ServerScriptService.Hello:1: boom", poll, poll, poll, poll]) + "\n"
        delta = console_delta(previous, current)
        self.assertFalse(delta.reset)
        self.assertIn("boom", delta.text)
        self.assertTrue(any("boom" in item for item in delta.errors))

    def test_short_overlap_still_resets(self) -> None:
        previous = "one\ntwo\nthree\nfour\nfive\n"
        current = "three\nfour\nfive\nsix from this run\n"
        delta = console_delta(previous, current)
        self.assertTrue(delta.reset)

    def test_replaced_console_still_resets(self) -> None:
        previous = "one\ntwo\nthree\nfour\n"
        current = "alpha\nbeta\ngamma\ndelta\n"
        delta = console_delta(previous, current)
        self.assertTrue(delta.reset)
        self.assertIn("alpha", delta.text)


class LuauTests(unittest.TestCase):
    def test_string_escape_and_enum(self) -> None:
        self.assertEqual(luau_string('say "hi"\n'), '"say \\"hi\\"\\n"')
        self.assertEqual(luau_literal("Enum.Material.Plastic"), "Enum.Material.Plastic")
        self.assertTrue(luau_literal("not an enum").startswith('"'))

    def test_chunk_waits_and_refuses_source(self) -> None:
        code = apply_chunk(
            [
                {
                    "parent": "Workspace",
                    "name": "Pad",
                    "class_name": "Part",
                    "properties": {"Anchored": True, "Size": {"type": "Vector3", "x": 4, "y": 1, "z": 4}},
                }
            ]
        )
        self.assertIn("task.wait()", code)
        self.assertIn("ipairs(specs)", code)
        self.assertIn("Vector3.new(4, 1, 4)", code)
        with self.assertRaises(EditError):
            apply_chunk([{"parent": "ServerScriptService", "name": "A", "class_name": "Script", "properties": {"Source": "print(1)"}}])

    def test_yield_guard(self) -> None:
        self.assertIsNotNone(yield_risk("while not ready do\nend"))
        self.assertIsNotNone(yield_risk("for i = 1, 100 do Instance.new('Part') end"))
        self.assertIsNone(yield_risk("for i = 1, 10 do Instance.new('Part') end\ntask.wait()"))
        with self.assertRaises(UnyieldingLuau):
            from rblx_mcp_server.services.luau import LuauService

            class Dummy:
                pass

            LuauService.run(Dummy(), "while true do end")  # type: ignore[arg-type]

    def test_shorthand_and_rich_luau_literals(self) -> None:
        self.assertEqual(luau_literal({"x": 4, "y": 1, "z": 4}), "Vector3.new(4, 1, 4)")
        self.assertEqual(luau_literal({"x": 2, "y": 3}), "Vector2.new(2, 3)")
        self.assertEqual(luau_literal({"r": 0.5, "g": 0, "b": 1}), "Color3.new(0.5, 0, 1)")
        self.assertEqual(luau_literal({"r": 255, "g": 128, "b": 0}), "Color3.fromRGB(255, 128, 0)")
        self.assertEqual(luau_literal({"type": "Color3", "r": 1, "g": 0, "b": 0, "scale": "rgb"}), "Color3.fromRGB(1, 0, 0)")
        self.assertEqual(luau_literal({"type": "Color3", "r": 1, "g": 0, "b": 0, "scale": "unit"}), "Color3.new(1, 0, 0)")
        self.assertEqual(luau_literal({"enum": "Material", "name": "Neon"}), "Enum.Material.Neon")
        self.assertEqual(
            luau_literal({"position": {"x": 0, "y": 5, "z": 0}, "look_at": {"x": 0, "y": 0, "z": 10}}),
            "CFrame.lookAt(Vector3.new(0, 5, 0), Vector3.new(0, 0, 10))",
        )
        self.assertEqual(
            luau_literal({"position": {"x": 1, "y": 2, "z": 3}, "angles_deg": [0, 90, 0]}),
            "(CFrame.new(1, 2, 3) * CFrame.Angles(math.rad(0), math.rad(90), math.rad(0)))",
        )
        self.assertEqual(luau_literal({"type": "UDim", "scale": 0.5, "offset": 10}), "UDim.new(0.5, 10)")
        self.assertEqual(luau_literal({"type": "NumberRange", "min": 1, "max": 5}), "NumberRange.new(1, 5)")
        self.assertIn("NumberSequenceKeypoint.new(0, 1, 0.2)", luau_literal({
            "type": "NumberSequence",
            "keypoints": [{"time": 0, "value": 1, "envelope": 0.2}, {"time": 1, "value": 0}],
        }))
        self.assertIn("ColorSequenceKeypoint.new(0, Color3.new(1, 0, 0))", luau_literal({
            "type": "ColorSequence",
            "keypoints": [{"time": 0, "color": {"r": 1, "g": 0, "b": 0}}, {"time": 1, "color": {"r": 0, "g": 0, "b": 1}}],
        }))

    def test_apply_chunk_tags_undo_and_destroy_service_guard(self) -> None:
        from rblx_mcp_server.luau_gen import destroy_instance
        from rblx_mcp_server.services.datamodel import DataModelService

        code = apply_chunk(
            [{"parent": "Workspace", "name": "Tagged", "class_name": "Part", "tags": ["Loot", "Spawn"]}],
            undo_name="Add Tagged",
        )
        self.assertIn("inst:AddTag(tag)", code)
        self.assertIn("TryBeginRecording", code)
        self.assertIn("FinishRecording", code)
        self.assertIn('"Loot"', code)

        del_code = destroy_instance("Workspace.Temp", undo_name="Delete Temp")
        self.assertIn("game:GetService(segment)", del_code)
        self.assertIn("TryBeginRecording", del_code)

        dm = DataModelService(None)  # type: ignore[arg-type]
        for service_name in ("Workspace", "ReplicatedStorage", "StarterGui", "ServerStorage"):
            with self.assertRaises(EditError):
                dm.destroy(service_name)

    def test_wrap_undo_multi_return_encode_types_and_single_undo_batch(self) -> None:
        from rblx_mcp_server.luau_gen import _HELPERS, wrap_undo_recording
        from rblx_mcp_server.services.datamodel import DataModelService

        wrapped = wrap_undo_recording("return 1, 2, 3", "Multi")
        self.assertIn("table.pack", wrapped)
        self.assertIn("table.unpack", wrapped)

        self.assertIn("value:GetComponents()", _HELPERS)
        for kind in ('kind == "UDim"', 'kind == "UDim2"', 'kind == "NumberRange"', 'kind == "BrickColor"'):
            self.assertIn(kind, _HELPERS)

        calls: list[str] = []

        class FakeSession:
            def call(self, name, args, **kwargs):
                calls.append(args["code"])
                from rblx_mcp_server.results import ToolResult

                return ToolResult(name=name, text='{"ok": true, "paths": []}')

            def invalidate_state(self):
                pass

        specs = [
            {"parent": "Workspace", "name": f"P{i}", "class_name": "Part"}
            for i in range(60)
        ]
        DataModelService(FakeSession()).apply(specs, chunk_size=20, undo_name="Batch")  # type: ignore[arg-type]
        self.assertEqual(len(calls), 1)
        self.assertIn("idx % 20 == 0", calls[0])
        self.assertIn("TryBeginRecording", calls[0])


class PathAndCloudTests(unittest.TestCase):
    def test_path_dialects(self) -> None:
        self.assertEqual(script_tool_path("ServerScriptService.Hello"), "game.ServerScriptService.Hello")
        self.assertEqual(script_tool_path("game.ServerScriptService.Hello"), "game.ServerScriptService.Hello")
        self.assertEqual(tree_path("game.Workspace.Baseplate"), "Workspace.Baseplate")
        self.assertEqual(recommend_script_class("game.StarterGui.Hud")[0], "LocalScript")
        self.assertEqual(escape_luau_pattern("a.b-c"), "a%.b%-c")

    def test_cloud_guard(self) -> None:
        assess_cloud_call("GET", "/cloud/v2/universes/1", ["universe:read"], allow_high_risk=False)
        with self.assertRaises(HighRiskRefused):
            assess_cloud_call("POST", "/cloud/v2/universes/1:publish", ["universe:write"], allow_high_risk=False)
        assess_cloud_call("POST", "/cloud/v2/universes/1:publish", ["universe:write"], allow_high_risk=True)


if __name__ == "__main__":
    unittest.main()
