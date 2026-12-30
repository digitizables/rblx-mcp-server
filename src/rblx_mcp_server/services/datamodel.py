"""Explore and update the instance tree without a pile of one-off tool calls."""

from __future__ import annotations

from typing import Any

from rblx_mcp_server.errors import EditError, ToolFailed
from rblx_mcp_server.luau_gen import (
    apply_chunk,
    chunked,
    destroy_instance,
    property_reader,
    scene_query_program,
)
from rblx_mcp_server.parsers import parse_inspect, parse_tree
from rblx_mcp_server.paths import tree_path
from rblx_mcp_server.results import InspectResult, TreeNode, TreePage
from rblx_mcp_server.services.luau import LuauService
from rblx_mcp_server.session import Session

# Containers an agent almost always wants before it dumps every service.
FOCUS_SERVICES = (
    "Workspace",
    "Lighting",
    "ReplicatedFirst",
    "ReplicatedStorage",
    "ServerScriptService",
    "ServerStorage",
    "StarterGui",
    "StarterPack",
    "StarterPlayer",
    "SoundService",
    "MaterialService",
    "TextChatService",
    "Teams",
)


class DataModelService:
    def __init__(self, session: Session) -> None:
        self.session = session

    def tree(
        self,
        path: str | None = None,
        *,
        instance_type: str | None = None,
        keywords: str | None = None,
        max_depth: int = 3,
        head_limit: int = 200,
        datamodel: str | None = None,
    ) -> TreePage:
        chosen = datamodel or self._default_datamodel()
        if max_depth < 1 or max_depth > 10:
            raise EditError("max_depth must be from 1 to 10.")
        result = self.session.call(
            "search_game_tree",
            {
                "path": tree_path(path),
                "instance_type": instance_type,
                "keywords": keywords,
                "max_depth": max_depth,
                "head_limit": head_limit,
            },
            datamodel=chosen,
        )
        page = parse_tree(result.text)
        page.note = (page.note + f" datamodel={chosen}").strip()
        return page

    def children(self, path: str, **kwargs: Any) -> TreePage:
        return self.tree(path, max_depth=1, **kwargs)

    def overview(self, *, datamodel: str | None = None) -> dict[str, TreePage]:
        """One shallow page per container an agent usually edits.

        A full-tree call is truncated at the head limit and is mostly services.
        Asking for each focus service keeps the useful instances.
        """
        pages: dict[str, TreePage] = {}
        for service in FOCUS_SERVICES:
            try:
                pages[service] = self.tree(service, max_depth=2, head_limit=80, datamodel=datamodel)
            except ToolFailed:
                continue
        return pages

    def walk(
        self,
        path: str | None = None,
        *,
        instance_type: str | None = None,
        keywords: str | None = None,
        datamodel: str | None = None,
        head_limit: int = 200,
        max_calls: int = 8,
    ) -> list[TreeNode]:
        """Follow truncation and unexplored-child summaries, with a hard call budget."""
        seen: dict[str, TreeNode] = {}
        queue = [path]
        calls = 0
        while queue and calls < max_calls:
            current = queue.pop(0)
            page = self.tree(
                current,
                instance_type=instance_type,
                keywords=keywords,
                max_depth=4,
                head_limit=head_limit,
                datamodel=datamodel,
            )
            calls += 1
            for node in page.nodes:
                if node.full_path:
                    seen[node.full_path] = node
                if node.unexplored_child_count and node.full_path and node.full_path not in queue:
                    queue.append(node.full_path)
            if page.truncated and current is not None:
                # Narrow by class only when the page itself was cut off.
                break
        return list(seen.values())

    def inspect(self, path: str, *, datamodel: str | None = None) -> InspectResult:
        chosen = datamodel or self._default_datamodel()
        result = self.session.call("inspect_instance", {"path": tree_path(path)}, datamodel=chosen)
        parsed = parse_inspect(result.text)
        return parsed

    def read_properties(self, path: str, names: list[str], *, datamodel: str | None = None) -> dict[str, Any]:
        """Read specific properties when inspect_instance returns none.

        ``path`` is a tree path such as ``Workspace.Baseplate``.
        """
        code = property_reader(tree_path(path) or "", names)
        payload = LuauService(self.session).run_json(code, datamodel=datamodel, allow_unyielding=True)
        if not isinstance(payload, dict) or payload.get("ok") is False:
            raise ToolFailed("execute_luau", str(payload))
        properties = payload.get("properties")
        return properties if isinstance(properties, dict) else {}

    def query_scene(
        self,
        root: str = "Workspace",
        *,
        class_name: str | None = None,
        tag: str | None = None,
        name_contains: str | None = None,
        properties: list[str] | None = None,
        include_spatial: bool = True,
        limit: int = 50,
        datamodel: str | None = None,
    ) -> dict[str, Any]:
        """Query descendants under ``root`` with spatial/UI layout telemetry."""
        chosen = datamodel or self._default_datamodel()
        target = tree_path(root) or "game"
        code = scene_query_program(
            target,
            class_name=class_name,
            tag=tag,
            name_contains=name_contains,
            properties=properties,
            include_spatial=include_spatial,
            limit=limit,
        )
        payload = LuauService(self.session).run_json(code, datamodel=chosen, allow_unyielding=True)
        if not isinstance(payload, dict) or payload.get("ok") is False:
            detail = payload.get("error") if isinstance(payload, dict) else payload
            raise ToolFailed("execute_luau", str(detail))
        return payload

    def apply(
        self,
        specs: list[dict[str, Any]],
        *,
        chunk_size: int = 50,
        datamodel: str | None = None,
        undo_name: str | None = "RblxMCP Apply Instances",
    ) -> list[str]:
        """Create or update instances. New instances are parented one at a time, then the chunk waits.

        Each spec needs ``parent``, ``name``, and ``class_name``. ``properties``,
        ``attributes``, ``tags``, and nested ``children`` are optional. Refuses
        ``Source``; use the scripts service.
        """
        if chunk_size < 1 or chunk_size > 200:
            raise EditError("chunk_size must be from 1 to 200. Smaller chunks keep Studio responsive.")
        flat_specs = _flatten_specs(specs)
        target_dm = datamodel or "Edit"
        recording = undo_name if target_dm == "Edit" else None
        rpc_batch_size = max(chunk_size, 200)
        made: list[str] = []
        for batch in chunked(flat_specs, rpc_batch_size):
            normalized = []
            for spec in batch:
                item = dict(spec)
                if item.get("parent"):
                    item["parent"] = tree_path(str(item["parent"]))
                normalized.append(item)
            payload = LuauService(self.session).run_json(
                apply_chunk(normalized, chunk_size=chunk_size, undo_name=recording),
                datamodel=target_dm,
                allow_unyielding=True,
            )
            if isinstance(payload, dict) and isinstance(payload.get("paths"), list):
                made.extend(str(path) for path in payload["paths"])
        return made

    def destroy(
        self,
        path: str,
        *,
        datamodel: str | None = None,
        undo_name: str | None = "RblxMCP Destroy Instance",
    ) -> str:
        """Destroy one instance. Refuses to destroy any top-level service."""
        target = tree_path(path)
        if not target or "." not in target:
            raise EditError(f"Refusing to destroy {path!r}. Pass a child instance, not a service.")
        target_dm = datamodel or "Edit"
        recording = undo_name if target_dm == "Edit" else None
        code = destroy_instance(target, undo_name=recording)
        payload = LuauService(self.session).run_json(code, datamodel=target_dm, allow_unyielding=True)
        if not isinstance(payload, dict) or payload.get("ok") is not True:
            raise ToolFailed("execute_luau", str(payload))
        return str(payload.get("path"))

    def memory_breakdown(
        self,
        *,
        tags: list[str] | None = None,
        datamodel: str | None = None,
    ) -> dict[str, Any]:
        """Return memory usage (MB) per Enum.DeveloperMemoryTag on the chosen peer."""
        from rblx_mcp_server.luau_gen import memory_breakdown_program

        chosen = datamodel or self._default_datamodel()
        payload = LuauService(self.session).run_json(
            memory_breakdown_program(tags), datamodel=chosen, allow_unyielding=True
        )
        if not isinstance(payload, dict) or payload.get("ok") is False:
            raise ToolFailed("execute_luau", str(payload.get("error") if isinstance(payload, dict) else payload))
        return payload

    def scene_analysis(
        self,
        *,
        mode: str = "all",
        top_n: int = 10,
        datamodel: str | None = None,
    ) -> dict[str, Any]:
        """Query SceneAnalysisService cost breakdowns across instances, scripts, triangles, audio, and animations."""
        from rblx_mcp_server.luau_gen import scene_analysis_program

        chosen = datamodel or self._default_datamodel()
        payload = LuauService(self.session).run_json(
            scene_analysis_program(mode, top_n=top_n), datamodel=chosen, allow_unyielding=True
        )
        if not isinstance(payload, dict) or payload.get("ok") is False:
            raise ToolFailed("execute_luau", str(payload.get("error") if isinstance(payload, dict) else payload))
        return payload

    def spatial_audit(
        self,
        root: str = "Workspace",
        *,
        limit: int = 50,
        datamodel: str | None = None,
    ) -> dict[str, Any]:
        """Audit unanchored elevated parts, coincident/overlapping parts, empty meshes, and GUI layout issues."""
        from rblx_mcp_server.luau_gen import spatial_audit_program

        chosen = datamodel or self._default_datamodel()
        target = tree_path(root) or "Workspace"
        payload = LuauService(self.session).run_json(
            spatial_audit_program(target, limit=limit), datamodel=chosen, allow_unyielding=True
        )
        if not isinstance(payload, dict) or payload.get("ok") is False:
            raise ToolFailed("execute_luau", str(payload.get("error") if isinstance(payload, dict) else payload))
        return payload

    def snapshot(
        self,
        label: str = "default",
        *,
        root: str = "Workspace",
        max_depth: int = 4,
        max_nodes: int = 500,
        datamodel: str | None = None,
    ) -> dict[str, Any]:
        """Capture and remember a structural place snapshot under ``label`` for later diffing."""
        from rblx_mcp_server.luau_gen import place_snapshot_program

        chosen = datamodel or self._default_datamodel()
        target = tree_path(root) or "Workspace"
        payload = LuauService(self.session).run_json(
            place_snapshot_program(target, max_depth=max_depth, max_nodes=max_nodes),
            datamodel=chosen,
            allow_unyielding=True,
        )
        if not isinstance(payload, dict) or payload.get("ok") is False:
            raise ToolFailed("execute_luau", str(payload.get("error") if isinstance(payload, dict) else payload))
        self.session.context.remember_snapshot(label, payload)
        return {
            "ok": True,
            "label": label,
            "root": payload.get("root"),
            "node_count": len(payload.get("nodes") or {}),
            "truncated": bool(payload.get("truncated")),
        }

    def diff_snapshot(
        self,
        label: str = "default",
        *,
        root: str | None = None,
        max_depth: int = 4,
        max_nodes: int = 500,
        datamodel: str | None = None,
        update_baseline: bool = False,
    ) -> dict[str, Any]:
        """Diff live DataModel state against a saved snapshot (``+added``, ``-removed``, ``~modified``)."""
        from rblx_mcp_server.luau_gen import place_snapshot_program

        baseline = self.session.context.get_snapshot(label)
        if baseline is None:
            raise EditError(f"No snapshot named {label!r}. Capture one first with snapshot(label={label!r}).")
        chosen = datamodel or self._default_datamodel()
        target = tree_path(root) if root else (baseline.get("root") or "Workspace")
        current = LuauService(self.session).run_json(
            place_snapshot_program(str(target), max_depth=max_depth, max_nodes=max_nodes),
            datamodel=chosen,
            allow_unyielding=True,
        )
        if not isinstance(current, dict) or current.get("ok") is False:
            raise ToolFailed("execute_luau", str(current.get("error") if isinstance(current, dict) else current))
        old_nodes: dict[str, dict] = baseline.get("nodes") or {}
        new_nodes: dict[str, dict] = current.get("nodes") or {}
        added = sorted(p for p in new_nodes if p not in old_nodes)
        removed = sorted(p for p in old_nodes if p not in new_nodes)
        modified = sorted(
            p for p in new_nodes if p in old_nodes and new_nodes[p].get("digest") != old_nodes[p].get("digest")
        )
        if update_baseline:
            self.session.context.remember_snapshot(label, current)
        return {
            "ok": True,
            "label": label,
            "root": current.get("root"),
            "added": added,
            "removed": removed,
            "modified": modified,
            "unchanged_count": len(new_nodes) - len(added) - len(modified),
        }

    def export_rbxm(
        self,
        instance_paths: list[str],
        output_path: str,
        *,
        datamodel: str | None = None,
    ) -> dict[str, Any]:
        """Serialize selected instances to a local ``.rbxm`` file via SerializationService."""
        import base64
        from pathlib import Path
        from rblx_mcp_server.luau_gen import export_rbxm_program

        normalized = [tree_path(p) or p for p in instance_paths]
        chosen = datamodel or self._default_datamodel()
        payload = LuauService(self.session).run_json(
            export_rbxm_program(normalized), datamodel=chosen, allow_unyielding=True
        )
        if not isinstance(payload, dict) or payload.get("ok") is False:
            raise ToolFailed("execute_luau", str(payload.get("error") if isinstance(payload, dict) else payload))
        raw = base64.b64decode(str(payload["base64"]))
        dest = Path(output_path)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)
        return {
            "ok": True,
            "output_path": str(dest),
            "bytes": len(raw),
            "instance_count": int(payload.get("instance_count", len(normalized))),
        }

    def import_rbxm(
        self,
        parent_path: str,
        *,
        file_path: str | None = None,
        url: str | None = None,
        data_b64: str | None = None,
        datamodel: str | None = None,
        undo_name: str | None = "RblxMCP Import RBXM",
    ) -> dict[str, Any]:
        """Deserialize a local, remote HTTP(S), or base64 ``.rbxm`` model under ``parent_path``."""
        import base64
        import urllib.request
        from pathlib import Path
        from rblx_mcp_server.luau_gen import import_rbxm_program

        sources = [x is not None for x in (file_path, url, data_b64)]
        if sum(sources) != 1:
            raise EditError("Pass exactly one of file_path, url, or data_b64.")
        if file_path is not None:
            raw_bytes = Path(file_path).read_bytes()
            encoded = base64.b64encode(raw_bytes).decode("ascii")
        elif url is not None:
            if not url.startswith(("http://", "https://")):
                raise EditError("url must start with http:// or https://")
            with urllib.request.urlopen(url, timeout=30) as resp:  # noqa: S310 — explicit user-supplied URL
                raw_bytes = resp.read()
            encoded = base64.b64encode(raw_bytes).decode("ascii")
        else:
            encoded = str(data_b64)
        target_dm = datamodel or "Edit"
        recording = undo_name if target_dm == "Edit" else None
        target_parent = tree_path(parent_path) or parent_path
        payload = LuauService(self.session).run_json(
            import_rbxm_program(encoded, target_parent, undo_name=recording),
            datamodel=target_dm,
            allow_unyielding=True,
        )
        if not isinstance(payload, dict) or payload.get("ok") is False:
            raise ToolFailed("execute_luau", str(payload.get("error") if isinstance(payload, dict) else payload))
        return payload

    def _default_datamodel(self) -> str:
        state = self.session.refresh_state()
        if state.playing:
            return "Server"
        return "Edit"


def _flatten_specs(specs: list[dict[str, Any]], *, inherited_parent: str | None = None) -> list[dict[str, Any]]:
    """Expand optional nested ``children`` into parent-first flat specs."""
    out: list[dict[str, Any]] = []
    for raw in specs:
        if not isinstance(raw, dict):
            raise EditError("Each instance spec must be an object.")
        item = dict(raw)
        children = item.pop("children", None)
        if not item.get("parent") and inherited_parent:
            item["parent"] = inherited_parent
        out.append(item)
        if children is not None:
            if not isinstance(children, list):
                raise EditError("Instance spec 'children' must be an array of child specs.")
            parent = tree_path(str(item.get("parent") or ""))
            name = str(item.get("name") or "")
            if not parent or not name:
                raise EditError("Parent spec with 'children' needs parent and name.")
            child_parent = f"{parent}.{name}"
            out.extend(_flatten_specs(children, inherited_parent=child_parent))
    return out
