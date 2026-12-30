"""RblxMCP: enhanced MCP server over stdio for Roblox Studio.

Turns Studio's built-in MCP server into a higher-leverage, safer tool surface
for MCP hosts (Claude Code, Grok Build, Antigravity, custom agents):

    python -m rblx_mcp_server mcp
    rblxmcp mcp --tools core,cloud,assets,diagnostics,simulation,serialization

Features over raw Studio MCP:
- Curated core toolset (20 tools) plus opt-in groups (cloud, assets, input,
  places, plugins, diagnostics, simulation, serialization).
- Token-saving & safety server flags: --read-only, --compact, and --defer-tools.
- Multi-window studio_status + select_studio (no deadlock when 2+ windows are open).
- Automatic ChangeHistoryService undo waypoints, operation_id idempotency, and place_diff.
- Spatial & UI layout scene_query + spatial_audit + auto-framed focus_path screenshots.
- Script revision locking (expected_revision), Luau deprecation warnings, and bulk find/replace.
- Structured playtest evidence records with steps (including wait_until), probes,
  network/device simulation, and FFmpeg video storyboards.
- Fast incremental Rojo sync (skips unchanged scripts without extra RPCs).
- Unified roblox_guidance (best practices, skills, docs search/read, latest features).
- Full MCP annotations, structuredContent, progress notifications, resources, and prompts.

Protocol: newline-delimited JSON-RPC 2.0 on stdin/stdout. Only protocol frames
go to stdout; logs go to stderr. Standard library only.
"""

from __future__ import annotations

import base64
import contextvars
import inspect
import json
import os
import sys
import threading
import traceback
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from rblx_mcp_server import __version__
from rblx_mcp_server.results import plain

PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")
SERVER_NAME = "rblx-mcp-server"
TOOL_GROUPS = (
    "core",
    "cloud",
    "assets",
    "input",
    "places",
    "plugins",
    "diagnostics",
    "simulation",
    "serialization",
    "companion",
)
_COMPANION_TOOL_NAMES = frozenset({
    "companion_status",
    "breakpoints",
    "script_profiler",
    "micro_profiler",
    "multiplayer_playtest",
})
_ESSENTIAL_TOOLS = frozenset({
    "studio_status",
    "select_studio",
    "tree",
    "inspect",
    "scene_query",
    "script_read",
    "script_search",
    "script_write",
    "script_replace",
    "apply_instances",
    "playtest",
    "screenshot",
    "context_brief",
})

ENABLE_HINT = (
    "No Roblox Studio window is offering itself to MCP. In Studio: Assistant → … → "
    "Manage MCP Servers → Enable Studio as MCP server. Then call studio_status again."
)

ProgressFn = Callable[[float, float | None, str], None]
_current_progress: contextvars.ContextVar[ProgressFn | None] = contextvars.ContextVar(
    "rblxmcp_progress", default=None
)


def _log(message: str) -> None:
    print(f"[{SERVER_NAME}] {message}", file=sys.stderr, flush=True)


def _emit_progress(progress: float, total: float | None = None, message: str = "") -> None:
    cb = _current_progress.get()
    if cb is not None:
        cb(progress, total, message)


def _artifacts_dir() -> Path:
    for env in ("RBLXMCP_ARTIFACTS", "ROBLOX_STUDIO_ARTIFACTS"):
        configured = os.environ.get(env)
        if configured:
            return Path(configured)
    if os.name == "nt":
        base = os.environ.get("LOCALAPPDATA") or str(Path.home())
        return Path(base) / SERVER_NAME / "artifacts"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / SERVER_NAME / "artifacts"
    xdg = os.environ.get("XDG_DATA_HOME")
    base_dir = Path(xdg) if xdg else Path.home() / ".local" / "share"
    return base_dir / SERVER_NAME / "artifacts"


def _studio_name() -> str | None:
    return os.environ.get("RBLXMCP_STUDIO_NAME") or os.environ.get("ROBLOX_STUDIO_NAME") or None


class Connection:
    """One lazily opened RobloxStudio, reopened after a dropped pipe."""

    def __init__(self, factory: Callable[[], Any] | None = None) -> None:
        self._factory = factory or self._connect
        self._agent: Any = None
        self._selection: dict[str, str | None] | None = None

    @staticmethod
    def _connect() -> Any:
        from rblx_mcp_server.agent import RobloxStudio

        return RobloxStudio.connect(
            artifacts_dir=_artifacts_dir(),
            name_contains=_studio_name(),
            auto_select=False,
        )

    def remember_selection(
        self,
        *,
        studio_id: str | None = None,
        place_id: str | None = None,
        name_contains: str | None = None,
    ) -> None:
        if studio_id or place_id or name_contains:
            self._selection = {
                "studio_id": studio_id,
                "place_id": place_id,
                "name_contains": name_contains,
            }

    def _restore_selection(self, agent: Any) -> None:
        if not self._selection or not hasattr(agent, "select"):
            return
        from rblx_mcp_server.errors import AmbiguousStudioError, NoStudioError

        try:
            agent.select(**self._selection)
        except (NoStudioError, AmbiguousStudioError):
            pass

    def agent(self) -> Any:
        if self._agent is None:
            fresh = self._factory()
            if self._selection is not None:
                self._restore_selection(fresh)
            self._agent = fresh
        return self._agent

    def drop(self) -> None:
        if self._agent is not None:
            try:
                self._agent.close()
            except Exception:  # noqa: BLE001, S110 — closing a dead pipe can fail; nothing to recover
                pass
        self._agent = None


@dataclass
class ToolOutput:
    """Content blocks paired with an optional structuredContent dict (MCP 2025-06-18+)."""

    content: list[dict[str, Any]]
    structured: dict[str, Any] | None = None


@dataclass
class Tool:
    name: str
    description: str
    schema: dict[str, Any]
    handler: Callable[[Any, dict[str, Any]], list[dict[str, Any]] | ToolOutput]
    read_only: bool = False
    destructive: bool = False
    idempotent: bool = False
    open_world: bool = False


def _text(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, str):
        return [{"type": "text", "text": value}]
    return [{"type": "text", "text": json.dumps(value, indent=2, default=_plain_default)}]


def _json_output(data: dict[str, Any], extra_blocks: list[dict[str, Any]] | None = None) -> ToolOutput:
    blocks = _text(data)
    if extra_blocks:
        blocks.extend(extra_blocks)
    return ToolOutput(content=blocks, structured=_to_jsonable(data))


def _to_jsonable(value: Any) -> Any:
    return json.loads(json.dumps(value, default=_plain_default))


def _plain_default(value: Any) -> Any:
    converted = plain(value)
    if converted is value:
        return str(value)
    return converted


def _images(paths: list[str]) -> list[dict[str, Any]]:
    blocks: list[dict[str, Any]] = []
    for path in paths:
        file = Path(path)
        if not file.is_file():
            continue
        mime = "image/jpeg" if file.suffix.lower() in {".jpg", ".jpeg"} else "image/png"
        blocks.append(
            {"type": "image", "data": base64.b64encode(file.read_bytes()).decode("ascii"), "mimeType": mime}
        )
    return blocks


def _obj(properties: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    schema: dict[str, Any] = {"type": "object", "properties": properties, "additionalProperties": False}
    if required:
        schema["required"] = required
    return schema


_STR = {"type": "string"}
_NUM = {"type": "number"}
_INT = {"type": "integer"}
_BOOL = {"type": "boolean"}
_STRS = {"type": "array", "items": {"type": "string"}}
_VEC3_ARR = {"type": "array", "items": _NUM, "minItems": 3, "maxItems": 3}
_DATAMODEL = {
    "type": "string",
    "enum": ["Edit", "Server", "Client"],
    "description": "Which datamodel during play. Leave empty in Edit mode.",
}

_INSTANCE_SPEC_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "parent": {"type": "string", "description": "Tree path without 'game.' prefix (e.g. 'Workspace')."},
        "name": {"type": "string"},
        "class_name": {"type": "string", "description": "Roblox Instance ClassName (e.g. 'Part', 'Folder')."},
        "properties": {
            "type": "object",
            "description": (
                "Property map. Supports primitives, Vector3 {x,y,z}, Vector2 {x,y}, "
                "Color3 {r,g,b} (0-1 or 0-255, or explicit scale: 'unit'|'rgb'), "
                "CFrame {position, angles_deg?|look_at?|components?}, UDim, UDim2, "
                "NumberRange, NumberSequence, ColorSequence, BrickColor, and 'Enum.X.Y'."
            ),
        },
        "attributes": {"type": "object"},
        "tags": {"type": "array", "items": {"type": "string"}},
        "children": {
            "type": "array",
            "items": {"type": "object"},
            "description": "Optional nested child specs (each child's parent defaults to this instance).",
        },
    },
    "required": ["parent", "name", "class_name"],
}

_PROBE_SPEC_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "id": {"type": "string", "minLength": 1},
        "expression": {"type": "string", "description": "Single-line Luau expression to evaluate."},
        "datamodel": {"type": "string", "enum": ["Server", "Client"]},
        "equals": {
            "type": ["string", "number", "boolean", "object", "array", "null"],
            "description": "Optional expected JSON value.",
        },
    },
    "required": ["id", "expression", "datamodel"],
}

_PLAYTEST_STEP_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "action": {
            "type": "string",
            "enum": [
                "wait",
                "wait_until",
                "luau",
                "walk_to",
                "press",
                "type_text",
                "click",
                "screenshot",
                "probe",
            ],
        },
        "seconds": _NUM,
        "poll_ms": _NUM,
        "timeout_s": _NUM,
        "code": _STR,
        "datamodel": {"type": "string", "enum": ["Server", "Client"]},
        "allow_unyielding": _BOOL,
        "instance_path": _STR,
        "position": _VEC3_ARR,
        "speed": _NUM,
        "key": _STR,
        "times": _INT,
        "text": _STR,
        "x": _NUM,
        "y": _NUM,
        "button": {"type": "string", "enum": ["left", "right"]},
        "id": _STR,
        "expression": _STR,
        "equals": {"type": ["string", "number", "boolean", "object", "array", "null"]},
    },
    "required": ["action"],
}


# --- core handlers --------------------------------------------------------


def _status_payload(agent: Any) -> dict[str, Any]:
    studios = agent.studios()
    selected_id = getattr(agent.session, "studio_id", None)
    state_dict: dict[str, Any] | None = None
    hint: str | None = None
    if not studios:
        hint = ENABLE_HINT
    elif selected_id:
        try:
            state = agent.playtest.state()
            state_dict = {"mode": state.mode, "playing": state.playing, "available": list(state.available)}
        except Exception as exc:  # noqa: BLE001 — report state read failure as hint
            hint = f"Could not read studio state: {exc}"
    elif len(studios) > 1:
        hint = "Multiple Studio windows are open. Call select_studio with studio_id, name_contains, or place_id."
    else:
        hint = "Call select_studio to choose a Studio window."
    registry = agent.session.registry
    payload: dict[str, Any] = {
        "studios": [
            {"name": s.name, "id": s.id, "mode": s.mode, "place_id": s.place_id}
            for s in studios
        ],
        "selected_studio_id": selected_id,
        "state": state_dict,
        "tools_advertised": len(registry.names()),
        "catalog_missing": registry.missing_from_live(),
        "no_overlay": registry.unknown_to_overlay(),
    }
    if hint:
        payload["hint"] = hint
    return payload


def _status(agent: Any, _: dict[str, Any]) -> ToolOutput:
    return _json_output(_status_payload(agent))


def _select_studio(agent: Any, args: dict[str, Any]) -> ToolOutput:
    chosen = agent.select(
        studio_id=args.get("studio_id") or None,
        place_id=args.get("place_id") or None,
        name_contains=args.get("name_contains") or None,
    )
    state = agent.playtest.state()
    return _json_output({
        "selected": {
            "id": chosen.id,
            "name": chosen.name,
            "mode": chosen.mode,
            "place_id": chosen.place_id,
        },
        "state": {"mode": state.mode, "playing": state.playing, "available": list(state.available)},
    })


def _tree(agent: Any, args: dict[str, Any]) -> list[dict[str, Any]]:
    if args.get("overview"):
        pages = agent.datamodel.overview(datamodel=args.get("datamodel"))
        sections: list[str] = []
        for service, page in pages.items():
            rows = [
                f"  {n.full_path} [{n.class_name}]" + (f"  ({n.child_summary})" if n.child_summary else "")
                for n in page.nodes
            ]
            flag = " (truncated)" if page.truncated else ""
            sections.append(f"{service}: {len(rows)} nodes{flag}\n" + "\n".join(rows))
        return _text("\n\n".join(sections) or "(empty overview)")
    page = agent.datamodel.tree(
        args.get("path") or None,
        instance_type=args.get("instance_type"),
        keywords=args.get("keywords"),
        max_depth=int(args.get("depth", 2)),
        head_limit=int(args.get("head_limit", 120)),
        datamodel=args.get("datamodel"),
    )
    rows = [
        f"{n.full_path} [{n.class_name}]" + (f"  ({n.child_summary})" if n.child_summary else "")
        for n in page.nodes
    ]
    header = (
        f"{len(rows)} nodes"
        + (" (truncated)" if page.truncated else "")
        + (f" — {page.note}" if page.note else "")
    )
    return _text(header + "\n" + "\n".join(rows))


def _inspect(agent: Any, args: dict[str, Any]) -> ToolOutput:
    path = args["path"]
    names = args.get("properties") or []
    datamodel = args.get("datamodel")
    if names:
        props = agent.datamodel.read_properties(path, names, datamodel=datamodel)
        return _json_output({"path": path, "properties": props})
    result = agent.datamodel.inspect(path, datamodel=datamodel) if datamodel else agent.datamodel.inspect(path)
    return _json_output({"matches": result.matches, "truncated": result.truncated_matches})


def _scene_query(agent: Any, args: dict[str, Any]) -> ToolOutput:
    root = args.get("root") or "Workspace"
    datamodel = args.get("datamodel")
    if args.get("snapshot"):
        snap_kwargs: dict[str, Any] = {"root": root}
        if datamodel:
            snap_kwargs["datamodel"] = datamodel
        return _json_output(agent.datamodel.snapshot(str(args["snapshot"]), **snap_kwargs))
    if args.get("diff_snapshot"):
        diff_kwargs: dict[str, Any] = {"root": args.get("root") or None}
        if datamodel:
            diff_kwargs["datamodel"] = datamodel
        return _json_output(agent.datamodel.diff_snapshot(str(args["diff_snapshot"]), **diff_kwargs))
    if args.get("audit"):
        audit_kwargs: dict[str, Any] = {"limit": int(args.get("limit", 50))}
        if datamodel:
            audit_kwargs["datamodel"] = datamodel
        return _json_output(agent.datamodel.spatial_audit(root, **audit_kwargs))
    kwargs: dict[str, Any] = {
        "class_name": args.get("class_name") or None,
        "tag": args.get("tag") or None,
        "name_contains": args.get("name_contains") or None,
        "properties": args.get("properties") or None,
        "include_spatial": bool(args.get("include_spatial", True)),
        "limit": int(args.get("limit", 50)),
    }
    if datamodel:
        kwargs["datamodel"] = datamodel
    result = agent.datamodel.query_scene(root, **kwargs)
    return _json_output(result)


def _luau(agent: Any, args: dict[str, Any]) -> ToolOutput | list[dict[str, Any]]:
    if args.get("return_json"):
        payload = agent.luau.run_structured(
            args["code"],
            datamodel=args.get("datamodel"),
            allow_unyielding=bool(args.get("allow_unyielding", False)),
            timeout=args.get("timeout"),
            undo_name=args.get("undo_name") or None,
        )
        return _json_output(payload if isinstance(payload, dict) else {"value": payload})
    text = agent.luau.run(
        args["code"],
        datamodel=args.get("datamodel"),
        allow_unyielding=bool(args.get("allow_unyielding", False)),
        timeout=args.get("timeout"),
        undo_name=args.get("undo_name") or None,
    )
    return _text(text or "(no output)")


def _script_read(agent: Any, args: dict[str, Any]) -> list[dict[str, Any]] | ToolOutput:
    start = args.get("start")
    end = args.get("end")
    kwargs: dict[str, Any] = {"start": start, "end": end}
    if args.get("datamodel"):
        kwargs["datamodel"] = args["datamodel"]
    document = agent.scripts.read(args["path"], **kwargs)
    line_numbers = args.get("line_numbers", True)
    if line_numbers:
        first_line = int(start) if start is not None else 1
        if hasattr(document, "numbered_source"):
            rendered = document.numbered_source(start=first_line)
        else:
            lines = str(document.source).splitlines()
            rendered = "\n".join(f"{idx}→{line}" for idx, line in enumerate(lines, start=first_line)) if lines else ""
    else:
        rendered = document.source
    if args.get("return_json"):
        from rblx_mcp_server.results import script_revision

        rev = getattr(document, "revision", "") or script_revision(str(document.source))
        return _json_output({
            "path": getattr(document, "path", args["path"]),
            "revision": rev,
            "line_count": len(str(document.source).splitlines()),
            "source": rendered,
        })
    return _text(rendered)


def _script_search(agent: Any, args: dict[str, Any]) -> list[dict[str, Any]]:
    mode = args.get("mode", "grep")
    query = args["query"]
    datamodel = args.get("datamodel")
    if mode == "find":
        found = agent.scripts.find(query, datamodel=datamodel) if datamodel else agent.scripts.find(query)
        return _text(found or "No matches found.")
    literal = bool(args.get("literal", True))
    if datamodel:
        return _text(agent.scripts.grep(query, literal=literal, datamodel=datamodel) or "No matches found.")
    return _text(agent.scripts.grep(query, literal=literal) or "No matches found.")


def _script_write(agent: Any, args: dict[str, Any]) -> ToolOutput:
    kwargs: dict[str, Any] = {"class_name": args.get("class_name") or "auto"}
    if args.get("run_context") is not None:
        kwargs["run_context"] = args["run_context"]
    if args.get("expected_revision") is not None:
        kwargs["expected_revision"] = args["expected_revision"]
    result = agent.scripts.write(args["path"], args["source"], **kwargs)
    return _json_output(plain(result))


def _script_replace(agent: Any, args: dict[str, Any]) -> ToolOutput:
    if args.get("bulk") or ("query" in args and "replace_with" in args):
        query = args.get("query")
        replace_with = args.get("replace_with")
        if not query or replace_with is None:
            raise ValueError("Bulk mode requires both 'query' and 'replace_with'.")
        bulk_kwargs: dict[str, Any] = {
            "root": args.get("root") or "game",
            "literal": bool(args.get("literal", True)),
            "dry_run": bool(args.get("dry_run", True)),
            "limit": int(args.get("limit", 50)),
        }
        if "undo_name" in args:
            bulk_kwargs["undo_name"] = args["undo_name"] or None
        return _json_output(agent.scripts.find_and_replace(query, replace_with, **bulk_kwargs))
    if not args.get("path"):
        raise ValueError("path is required unless using bulk query/replace_with mode.")
    expected_rev = args.get("expected_revision")
    edits = args.get("edits")
    if edits is not None:
        if not isinstance(edits, list):
            raise ValueError("edits must be an array of {old, new, replace_all?} objects.")
        kw: dict[str, Any] = {}
        if expected_rev is not None:
            kw["expected_revision"] = expected_rev
        result = agent.scripts.multi_replace(args["path"], edits, **kw)
        return _json_output(plain(result))
    if "old" not in args or "new" not in args:
        raise ValueError("Pass either 'edits', both 'old' and 'new', or bulk 'query' and 'replace_with'.")
    kw = {"replace_all": bool(args.get("replace_all"))}
    if expected_rev is not None:
        kw["expected_revision"] = expected_rev
    result = agent.scripts.replace(args["path"], args["old"], args["new"], **kw)
    return _json_output(plain(result))


def _apply(agent: Any, args: dict[str, Any]) -> ToolOutput:
    op_id = args.get("operation_id")
    ctx = getattr(agent, "context", None)
    if op_id and ctx is not None and hasattr(ctx, "cached_operation"):
        hit, cached = ctx.cached_operation(f"apply:{op_id}")
        if hit and isinstance(cached, dict):
            return _json_output({**cached, "replayed": True})
    kwargs: dict[str, Any] = {
        "chunk_size": int(args.get("chunk_size", 50)),
        "datamodel": args.get("datamodel"),
    }
    if "undo_name" in args:
        kwargs["undo_name"] = args["undo_name"] or None
    made = agent.datamodel.apply(args["instances"], **kwargs)
    payload = {"created_or_updated": made}
    if op_id and ctx is not None and hasattr(ctx, "remember_operation"):
        ctx.remember_operation(f"apply:{op_id}", payload)
    return _json_output(payload)


def _destroy(agent: Any, args: dict[str, Any]) -> ToolOutput:
    op_id = args.get("operation_id")
    ctx = getattr(agent, "context", None)
    if op_id and ctx is not None and hasattr(ctx, "cached_operation"):
        hit, cached = ctx.cached_operation(f"destroy:{op_id}")
        if hit and isinstance(cached, dict):
            return _json_output({**cached, "replayed": True})
    kwargs: dict[str, Any] = {"datamodel": args.get("datamodel")}
    if "undo_name" in args:
        kwargs["undo_name"] = args["undo_name"] or None
    payload = {"destroyed": agent.datamodel.destroy(args["path"], **kwargs)}
    if op_id and ctx is not None and hasattr(ctx, "remember_operation"):
        ctx.remember_operation(f"destroy:{op_id}", payload)
    return _json_output(payload)


def _playtest(agent: Any, args: dict[str, Any]) -> ToolOutput:
    from rblx_mcp_server.evidence import evidence_record

    seconds = float(args.get("seconds", 4))
    _emit_progress(0, 3, f"Running playtest ({seconds:.1f}s)")
    run_kwargs: dict[str, Any] = {
        "seconds": seconds,
        "screenshot": bool(args.get("screenshot", True)),
        "stop": bool(args.get("stop", True)),
        "expect_contains": args.get("expect_contains") or None,
        "expect_absent": args.get("expect_absent") or None,
        "forbid_errors": bool(args.get("forbid_errors", True)),
        "probes": args.get("probes") or None,
    }
    if args.get("steps"):
        run_kwargs["steps"] = args["steps"]
    if args.get("network_profile") is not None:
        run_kwargs["network_profile"] = args["network_profile"]
    if args.get("device_matrix"):
        run_kwargs["device_matrix"] = args["device_matrix"]
    report = agent.playtest.run(**run_kwargs)
    _emit_progress(2, 3, "Building evidence record")
    record = evidence_record(report, studio_id=getattr(agent.session, "studio_id", None))
    _emit_progress(3, 3, "Playtest complete")
    return _json_output(record, extra_blocks=_images(report.screenshots))


def _screenshot(agent: Any, args: dict[str, Any]) -> list[dict[str, Any]]:
    position = args.get("position")
    look_at = args.get("look_at")
    kwargs: dict[str, Any] = {
        "position": tuple(position) if position else None,
        "look_at": tuple(look_at) if look_at else None,
    }
    if args.get("focus_path"):
        kwargs["focus_path"] = args["focus_path"]
        if args.get("angle"):
            kwargs["angle"] = args["angle"]
        if args.get("distance_scale") is not None:
            kwargs["distance_scale"] = float(args["distance_scale"])
    if args.get("datamodel"):
        kwargs["datamodel"] = args["datamodel"]
    paths = agent.capture.screenshot(**kwargs)
    blocks = _images(paths)
    return blocks or _text("Studio returned no image.")


def _console(agent: Any, args: dict[str, Any]) -> list[dict[str, Any]]:
    if args.get("since_last", True):
        delta = agent.playtest.console_since_snapshot()
        return _text(delta.text or "(no new output)")
    return _text(agent.playtest.console())


def _play(agent: Any, args: dict[str, Any]) -> ToolOutput:
    if args.get("start", True):
        agent.playtest.start()
    else:
        agent.playtest.stop()
    state = agent.playtest.state()
    return _json_output({"mode": state.mode, "playing": state.playing})


def _roblox_guidance(agent: Any, args: dict[str, Any]) -> ToolOutput | list[dict[str, Any]]:
    action = args["action"]
    if action == "best_practices":
        text = agent.docs.best_practices(query=args.get("query") or None, area=args.get("area") or None)
        return _text(text)
    if action == "list_skills":
        return _text(agent.skills.list())
    if action == "get_skill":
        skill_name = args.get("skill_name")
        if not skill_name:
            raise ValueError("skill_name is required for action='get_skill'")
        return _text(agent.skills.load(skill_name))
    if action == "docs_search":
        query = args.get("query")
        if not query:
            raise ValueError("query is required for action='docs_search'")
        return _json_output(agent.docs.search(query, limit=int(args.get("limit", 8))))
    if action == "docs_read":
        url = args.get("url")
        if not url:
            raise ValueError("url is required for action='docs_read'")
        read_kwargs: dict[str, Any] = {
            "query": args.get("query") or None,
            "context_lines": args.get("context_lines"),
        }
        return_full = args.get("return_full")
        if return_full is not None:
            try:
                sig = inspect.signature(agent.docs.read)
                if "return_full" in sig.parameters or any(
                    p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
                ):
                    read_kwargs["return_full"] = bool(return_full)
            except (TypeError, ValueError):
                read_kwargs["return_full"] = bool(return_full)
        text = agent.docs.read(url, **read_kwargs)
        return _text(text)
    if action == "latest_features":
        return _json_output(agent.docs.latest_features())
    raise ValueError(f"Unknown roblox_guidance action: {action!r}")


def _rojo_sync(agent: Any, args: dict[str, Any]) -> ToolOutput:
    from rblx_mcp_server.rojo_sync import sync

    project = Path(args.get("project_dir") or os.environ.get("ROJO_PROJECT_DIR") or os.getcwd())
    project_file = args.get("project_file") or "default.project.json"
    dry_run = bool(args.get("dry_run"))
    if not dry_run and agent.playtest.state().playing:
        agent.playtest.stop()

    def on_progress(index: int, total: int, script_path: str) -> None:
        _emit_progress(index, total, f"Syncing {script_path}")

    report = sync(
        agent,
        project,
        project_file=project_file,
        dry_run=dry_run,
        prune=bool(args.get("prune")),
        force=bool(args.get("force")),
        progress=on_progress,
    )
    return _json_output({"summary": report.summary(), "report": plain(report)})


def _raw(agent: Any, args: dict[str, Any]) -> list[dict[str, Any]]:
    kwargs: dict[str, Any] = {}
    if args.get("datamodel"):
        kwargs["datamodel"] = args["datamodel"]
    if args.get("timeout"):
        kwargs["timeout"] = float(args["timeout"])
    result = agent.call(args["tool"], args.get("arguments") or {}, **kwargs)
    blocks = _text(result.text or "(empty)")
    return blocks + _images(list(getattr(result, "image_paths", []) or []))


def _brief(agent: Any, _: dict[str, Any]) -> list[dict[str, Any]]:
    return _text(agent.context.brief())


# --- optional group handlers ----------------------------------------------


def _open_cloud(agent: Any, args: dict[str, Any]) -> ToolOutput:
    action = args["action"]
    if action == "get_permissions":
        return _json_output(agent.cloud.get_permissions(experience_id=args.get("experience_id")))
    if action == "request_permission_change":
        permission = args.get("permission")
        changes = args.get("changes")
        http_domains = args.get("http_domains")
        reason = args.get("reason")
        if not reason or (not permission and not changes and http_domains is None):
            raise ValueError(
                "reason and at least one of permission, changes, or http_domains are required for request_permission_change"
            )
        req_kwargs: dict[str, Any] = {
            "allowed": bool(args.get("allowed", True)),
            "reason": reason,
            "experience_id": args.get("experience_id"),
        }
        if changes is not None:
            req_kwargs["changes"] = changes
        if http_domains is not None:
            req_kwargs["http_domains"] = http_domains
        return _json_output(agent.cloud.request_permission_change(permission, **req_kwargs))
    if action == "invoke":
        method = args.get("method")
        endpoint = args.get("endpoint")
        if not method or not endpoint:
            raise ValueError("method and endpoint are required for action='invoke'")
        body = args.get("body")
        if isinstance(body, (dict, list)):
            body = json.dumps(body)
        invoke_kwargs: dict[str, Any] = {
            "body": body,
            "scopes": args.get("scopes") or None,
            "allow_high_risk": bool(args.get("allow_high_risk", False)),
        }
        if args.get("body_encoding") is not None:
            invoke_kwargs["body_encoding"] = args["body_encoding"]
        if args.get("files") is not None:
            invoke_kwargs["files"] = args["files"]
        return _json_output(agent.cloud.invoke(method, endpoint, **invoke_kwargs))
    if action == "experience":
        sub = args.get("experience_action") or ("update" if args.get("updates") else "get")
        uid = args.get("universe_id")
        if uid is None:
            raise ValueError("universe_id is required for action='experience'")
        if sub == "update" and not args.get("confirm"):
            raise ValueError("Updating experience metadata requires confirm=true.")
        return _json_output(
            agent.cloud.experience(
                sub,
                int(uid),
                place_id=args.get("place_id"),
                updates=args.get("updates"),
                allow_high_risk=bool(args.get("allow_high_risk", False)),
            )
        )
    if action == "monetization":
        sub = args.get("monetization_action") or "list"
        uid = args.get("universe_id")
        if uid is None:
            raise ValueError("universe_id is required for action='monetization'")
        if sub in {"create", "update"} and not args.get("confirm"):
            raise ValueError(f"monetization {sub} requires confirm=true.")
        return _json_output(
            agent.cloud.monetization(
                sub,
                int(uid),
                kind=args.get("kind") or "developer_product",
                item_id=args.get("item_id"),
                fields=args.get("fields"),
                allow_high_risk=bool(args.get("allow_high_risk", False)),
            )
        )
    raise ValueError(f"Unknown open_cloud action: {action!r}")


def _asset_search(agent: Any, args: dict[str, Any]) -> ToolOutput:
    filters = {k: v for k, v in args.items() if k != "query" and v is not None}
    result = agent.assets.search(args.get("query", ""), **filters)
    return _json_output(result if isinstance(result, dict) else {"results": result})


def _asset_preview(agent: Any, args: dict[str, Any]) -> ToolOutput:
    payload = agent.assets.preview(
        args["asset_id"],
        strip_scripts=bool(args.get("strip_scripts", True)),
        strip_package_links=bool(args.get("strip_package_links", True)),
    )
    return _json_output(payload)


def _asset_insert(agent: Any, args: dict[str, Any]) -> list[dict[str, Any]]:
    kwargs: dict[str, Any] = {
        "name": args.get("name"),
        "asset_type": args.get("asset_type"),
        "parent": args.get("parent"),
    }
    if args.get("sanitize"):
        kwargs["sanitize"] = True
        if "strip_scripts" in args:
            kwargs["strip_scripts"] = bool(args["strip_scripts"])
        if "strip_package_links" in args:
            kwargs["strip_package_links"] = bool(args["strip_package_links"])
    text = agent.assets.insert(args["asset_id"], **kwargs)
    return _text(text)


def _asset_generate(agent: Any, args: dict[str, Any]) -> ToolOutput:
    kind = args["kind"]
    prompt = args.get("prompt")
    wait = bool(args.get("wait", True))
    timeout = float(args.get("timeout", 300))
    _emit_progress(0, 1, f"Generating {kind}")
    if kind == "material":
        if not prompt:
            raise ValueError("prompt is required for kind='material'")
        result = agent.assets.generate_material(
            material_id=args.get("material_id") or prompt[:32].replace(" ", "_"),
            description=prompt,
            base_material=args.get("base_material") or "Plastic",
            pattern=args.get("pattern") or "Regular",
            wait=wait,
            timeout=timeout,
        )
    elif kind == "mesh":
        mesh_kwargs: dict[str, Any] = {}
        for src, dst in (
            ("hint_image", "hintImage"),
            ("max_triangles", "maxTriangles"),
            ("part_names", "partNames"),
            ("segmentation", "segmentation"),
            ("size", "size"),
        ):
            if args.get(src) is not None:
                mesh_kwargs[dst] = args[src]
        if not prompt and "hintImage" not in mesh_kwargs:
            raise ValueError("prompt or hint_image is required for kind='mesh'")
        result = agent.assets.generate_mesh(prompt, wait=wait, timeout=timeout, **mesh_kwargs)
    elif kind == "procedural_model":
        if prompt is None:
            raise ValueError("prompt is required for kind='procedural_model' (may be empty string with image_uri)")
        pm_kwargs: dict[str, Any] = {}
        if args.get("part_names") is not None:
            pm_kwargs["partNames"] = args["part_names"]
        if args.get("segmentation") is not None:
            pm_kwargs["segmentation"] = args["segmentation"]
        result = agent.assets.generate_procedural_model(
            prompt, image_uri=args.get("image_uri"), wait=wait, timeout=timeout, **pm_kwargs
        )
    elif kind == "texture":
        result = agent.assets.generate_texture(
            prompt,
            instance_path=args.get("instance_path"),
            hint_image=args.get("hint_image"),
            keep_existing_uv=args.get("keep_existing_uv"),
            model=args.get("model"),
            wait=wait,
            timeout=timeout,
        )
    elif kind == "scene":
        result = agent.assets.generate_scene(
            prompt,
            bounding_box_position=args.get("bounding_box_position"),
            bounding_box_size=args.get("bounding_box_size"),
            use_mesh_gen=args.get("use_mesh_gen"),
            wait=wait,
            timeout=timeout,
        )
    elif kind == "avatar":
        if not prompt:
            raise ValueError("prompt is required for kind='avatar'")
        result = agent.assets.generate_avatar(
            prompt,
            avatar_name=args.get("avatar_name"),
            attached_image_uri=args.get("image_uri"),
            pipeline_name=args.get("pipeline_name"),
            dynamic_head=args.get("dynamic_head"),
            r15_plus=args.get("r15_plus"),
            wait=wait,
            timeout=float(args.get("timeout", 420)),
        )
    elif kind == "animation":
        if not prompt and not args.get("input_asset_id"):
            raise ValueError("prompt or input_asset_id is required for kind='animation'")
        result = agent.assets.generate_animation(
            prompt=prompt,
            input_asset_id=args.get("input_asset_id"),
            duration=args.get("duration"),
            timeout=timeout,
        )
    elif kind == "animation_from_video":
        video_path = args.get("video_path")
        if not video_path:
            raise ValueError("video_path is required for kind='animation_from_video'")
        result = agent.assets.generate_animation_from_video(
            video_path,
            instance_path=args.get("instance_path"),
            timeout=timeout,
        )
    else:
        raise ValueError(f"Unknown asset kind: {kind!r}")
    _emit_progress(1, 1, f"Generated {kind}")
    return _json_output(result if isinstance(result, dict) else {"result": result})


def _input_sim(agent: Any, args: dict[str, Any]) -> list[dict[str, Any]] | ToolOutput:
    action = args["action"]
    plugin_gui_id = args.get("plugin_gui_id") or None
    datamodel = args.get("datamodel") or None
    if action == "list_plugin_guis":
        result = agent.capture.list_plugin_guis()
        return _json_output(result if isinstance(result, dict) else {"guis": result})
    if action == "capture_plugin_gui":
        if not plugin_gui_id:
            raise ValueError("plugin_gui_id is required for action='capture_plugin_gui'")
        paths = agent.capture.plugin_gui(plugin_gui_id)
        blocks = _images(paths)
        return blocks or _text("Studio returned no image.")
    if action == "press":
        if not args.get("key"):
            raise ValueError("key is required for action='press'")
        return _text(
            agent.input.press(
                args["key"],
                times=int(args.get("times", 1)),
                target=args.get("instance_path"),
                gap_ms=float(args.get("gap_ms", 30)),
                plugin_gui_id=plugin_gui_id,
                datamodel=datamodel,
            )
        )
    if action == "type_text":
        if args.get("text") is None:
            raise ValueError("text is required for action='type_text'")
        return _text(
            agent.input.type_text(
                args["text"],
                target=args.get("instance_path"),
                plugin_gui_id=plugin_gui_id,
                datamodel=datamodel,
            )
        )
    if action == "click":
        return _text(
            agent.input.click(
                instance_path=args.get("instance_path"),
                x=args.get("x"),
                y=args.get("y"),
                button=args.get("button") or "left",
                plugin_gui_id=plugin_gui_id,
                datamodel=datamodel,
            )
        )
    if action == "move_to":
        return _text(
            agent.input.move_to(
                instance_path=args.get("instance_path"),
                x=args.get("x"),
                y=args.get("y"),
                plugin_gui_id=plugin_gui_id,
                datamodel=datamodel,
            )
        )
    if action == "scroll":
        return _text(
            agent.input.scroll(
                args.get("direction") or "down",
                steps=int(args.get("steps", 1)),
                instance_path=args.get("instance_path"),
                x=args.get("x"),
                y=args.get("y"),
                plugin_gui_id=plugin_gui_id,
                datamodel=datamodel,
            )
        )
    if action == "walk_to":
        position = args.get("position")
        return _text(
            agent.input.walk_to(
                instance_path=args.get("instance_path"),
                position=tuple(position) if position else None,
                speed=float(args.get("speed", 1.0)),
            )
        )
    raise ValueError(f"Unknown input_sim action: {action!r}")


def _place_manage(agent: Any, args: dict[str, Any]) -> ToolOutput:
    action = args["action"]
    if action == "list":
        arguments = {
            k: v
            for k, v in (
                ("source", args.get("source") or "recent"),
                ("query", args.get("query")),
                ("group_id", args.get("group_id")),
                ("universe_id", args.get("universe_id")),
                ("page_size", args.get("page_size")),
                ("page_index", args.get("page_index")),
            )
            if v is not None
        }
        result = agent.call("list_place", arguments)
        return _json_output(result.json_value() or {"text": result.text})
    if action == "open":
        arguments = {
            k: v
            for k, v in (
                ("place_id", args.get("place_id")),
                ("universe_id", args.get("universe_id")),
                ("file_path", args.get("file_path")),
            )
            if v is not None
        }
        result = agent.call("open_place", arguments)
        return _json_output(result.json_value() or {"text": result.text})
    if action == "close":
        if not args.get("confirm"):
            raise ValueError("action='close' requires confirm=true.")
        result = agent.call("close_place", {})
        return _json_output(result.json_value() or {"text": result.text})
    if action == "save":
        if not args.get("confirm"):
            raise ValueError("action='save' requires confirm=true.")
        status = agent.save(notes=args.get("notes") or None)
        return _json_output(plain(status))
    if action == "launch_headless":
        if not args.get("confirm"):
            raise ValueError("action='launch_headless' requires confirm=true.")
        from rblx_mcp_server.transport import headless_command, launch_headless

        place_id = args.get("place_id")
        file_path = args.get("file_path")
        cmd = headless_command(place_id=place_id, file_path=file_path)
        proc = launch_headless(place_id=place_id, file_path=file_path)
        return _json_output({"pid": proc.pid, "command": cmd})
    raise ValueError(f"Unknown place_manage action: {action!r}")


def _memory_breakdown(agent: Any, args: dict[str, Any]) -> ToolOutput:
    return _json_output(
        agent.datamodel.memory_breakdown(tags=args.get("tags") or None, datamodel=args.get("datamodel"))
    )


def _scene_analysis(agent: Any, args: dict[str, Any]) -> ToolOutput:
    return _json_output(
        agent.datamodel.scene_analysis(
            mode=args.get("mode") or "all",
            top_n=int(args.get("top_n", 10)),
            datamodel=args.get("datamodel"),
        )
    )


def _spatial_audit(agent: Any, args: dict[str, Any]) -> ToolOutput:
    return _json_output(
        agent.datamodel.spatial_audit(
            args.get("root") or "Workspace",
            limit=int(args.get("limit", 50)),
            datamodel=args.get("datamodel"),
        )
    )


def _place_diff(agent: Any, args: dict[str, Any]) -> ToolOutput:
    action = args.get("action") or "diff"
    label = args.get("label") or "default"
    if action == "snapshot":
        return _json_output(
            agent.datamodel.snapshot(
                label,
                root=args.get("root") or "Workspace",
                max_depth=int(args.get("max_depth", 4)),
                max_nodes=int(args.get("max_nodes", 500)),
                datamodel=args.get("datamodel"),
            )
        )
    if action == "diff":
        return _json_output(
            agent.datamodel.diff_snapshot(
                label,
                root=args.get("root") or None,
                max_depth=int(args.get("max_depth", 4)),
                max_nodes=int(args.get("max_nodes", 500)),
                datamodel=args.get("datamodel"),
                update_baseline=bool(args.get("update_baseline", False)),
            )
        )
    raise ValueError(f"Unknown place_diff action: {action!r}")


def _network_sim(agent: Any, args: dict[str, Any]) -> ToolOutput:
    from rblx_mcp_server.errors import ToolFailed
    from rblx_mcp_server.luau_gen import network_sim_program

    action = args.get("action") or "get"
    code = network_sim_program(
        action,
        inbound_delay_ms=float(args.get("inbound_delay_ms", 0)),
        outbound_delay_ms=float(args.get("outbound_delay_ms", 0)),
        inbound_jitter_ms=float(args.get("inbound_jitter_ms", 0)),
        outbound_jitter_ms=float(args.get("outbound_jitter_ms", 0)),
        inbound_loss_pct=float(args.get("inbound_loss_pct", 0)),
        outbound_loss_pct=float(args.get("outbound_loss_pct", 0)),
    )
    payload = agent.luau.run_json(code, datamodel=args.get("datamodel") or "Edit", allow_unyielding=True)
    if not isinstance(payload, dict) or payload.get("ok") is False:
        raise ToolFailed("execute_luau", str(payload))
    return _json_output(payload)


def _device_sim(agent: Any, args: dict[str, Any]) -> ToolOutput:
    from rblx_mcp_server.errors import ToolFailed
    from rblx_mcp_server.luau_gen import device_sim_program

    action = args.get("action") or "get"
    code = device_sim_program(
        action,
        device_id=args.get("device_id") or None,
        orientation=args.get("orientation") or None,
    )
    payload = agent.luau.run_json(code, datamodel=args.get("datamodel") or "Edit", allow_unyielding=True)
    if not isinstance(payload, dict) or payload.get("ok") is False:
        raise ToolFailed("execute_luau", str(payload))
    return _json_output(payload)


def _device_matrix(agent: Any, args: dict[str, Any]) -> ToolOutput:
    rows = agent.capture.device_matrix(
        args["devices"],
        datamodel=args.get("datamodel") or None,
        restore=bool(args.get("restore", True)),
    )
    shots: list[str] = []
    for row in rows:
        shots.extend(row.get("screenshots") or [])
    return _json_output({"captures": rows}, extra_blocks=_images(shots))


def _export_rbxm(agent: Any, args: dict[str, Any]) -> ToolOutput:
    return _json_output(
        agent.datamodel.export_rbxm(
            args["instance_paths"],
            args["output_path"],
            datamodel=args.get("datamodel") or None,
        )
    )


def _import_rbxm(agent: Any, args: dict[str, Any]) -> ToolOutput:
    op_id = args.get("operation_id")
    ctx = getattr(agent, "context", None)
    if op_id and ctx is not None and hasattr(ctx, "cached_operation"):
        hit, cached = ctx.cached_operation(f"import_rbxm:{op_id}")
        if hit and isinstance(cached, dict):
            return _json_output({**cached, "replayed": True})
    kwargs: dict[str, Any] = {
        "file_path": args.get("file_path") or None,
        "url": args.get("url") or None,
        "data_b64": args.get("base64") or None,
        "datamodel": args.get("datamodel") or None,
    }
    if "undo_name" in args:
        kwargs["undo_name"] = args["undo_name"] or None
    payload = agent.datamodel.import_rbxm(args["parent_path"], **kwargs)
    if op_id and ctx is not None and hasattr(ctx, "remember_operation"):
        ctx.remember_operation(f"import_rbxm:{op_id}", payload)
    return _json_output(payload)


def _companion_status(agent: Any, _args: dict[str, Any]) -> ToolOutput:
    return _json_output(agent.companion.status())


def _breakpoints(agent: Any, args: dict[str, Any]) -> ToolOutput:
    return _json_output(
        agent.companion.breakpoints(
            args.get("action") or "list",
            script_path=args.get("script_path") or None,
            line=args.get("line"),
            condition=args.get("condition") or None,
            log_message=args.get("log_message") or None,
            continue_execution=args.get("continue_execution"),
            enabled=bool(args.get("enabled", True)),
            target=args.get("target") or "edit",
        )
    )


def _script_profiler(agent: Any, args: dict[str, Any]) -> ToolOutput:
    return _json_output(
        agent.companion.script_profiler(
            target=args.get("target") or "server",
            duration_ms=int(args.get("duration_ms", 1000)),
            frequency=int(args.get("frequency", 1000)),
            max_functions=int(args.get("max_functions", 20)),
            min_total_us=int(args.get("min_total_us", 0)),
            filter_text=args.get("filter") or None,
            include_native=bool(args.get("include_native", False)),
            include_plugin=bool(args.get("include_plugin", False)),
        )
    )


def _micro_profiler(agent: Any, args: dict[str, Any]) -> ToolOutput:
    return _json_output(
        agent.companion.micro_profiler(
            args.get("action") or "capture",
            target=args.get("target") or "server",
            duration_ms=int(args.get("duration_ms", 1000)),
            output_path=args.get("output_path") or None,
            capture_path=args.get("capture_path") or None,
            max_frames=int(args.get("max_frames", 200)),
            spike_frames=int(args.get("spike_frames", 5)),
        )
    )


def _multiplayer_playtest(agent: Any, args: dict[str, Any]) -> ToolOutput:
    return _json_output(
        agent.companion.multiplayer(
            args.get("action") or "state",
            num_players=int(args.get("num_players", 2)),
            test_args=args.get("test_args") or None,
            target=args.get("target") or None,
            code=args.get("code") or None,
            count=int(args.get("count", 1)),
            wait_seconds=float(args.get("wait_seconds", 15.0)),
        )
    )


def _build_core_tools() -> list[Tool]:
    return [
        Tool(
            "studio_status",
            "List connected Studio windows, selected studio, play mode, and tool coverage. Read-only. "
            "Works even when zero or multiple Studio windows are open.",
            _obj({}),
            _status,
            read_only=True,
            idempotent=True,
        ),
        Tool(
            "select_studio",
            "Select or switch the active Roblox Studio window when multiple windows are open.",
            _obj({"studio_id": _STR, "name_contains": _STR, "place_id": _STR}),
            _select_studio,
            read_only=True,
            idempotent=True,
        ),
        Tool(
            "tree",
            "Shallow page of the instance tree under a path such as 'Workspace' or "
            "'ReplicatedStorage.Shared' (no 'game.' prefix). Set overview=true to fetch all focus services.",
            _obj({
                "path": _STR,
                "depth": _INT,
                "keywords": _STR,
                "instance_type": _STR,
                "head_limit": _INT,
                "overview": _BOOL,
                "datamodel": _DATAMODEL,
            }),
            _tree,
            read_only=True,
            idempotent=True,
        ),
        Tool(
            "inspect",
            "Inspect one instance's properties, attributes, and children. Pass 'properties' to read named "
            "properties through Luau when inspect returns none. Path has no 'game.' prefix. Read-only.",
            _obj({"path": _STR, "properties": _STRS, "datamodel": _DATAMODEL}, ["path"]),
            _inspect,
            read_only=True,
            idempotent=True,
        ),
        Tool(
            "scene_query",
            "Query descendants under a root (default 'Workspace') by class_name, CollectionService tag, or "
            "name_contains, returning spatial bounds/positions and GUI layout telemetry. Or pass audit=true "
            "for spatial/UI sanity checks, snapshot='label' to capture a tree fingerprint, or diff_snapshot='label'. Read-only.",
            _obj({
                "root": _STR,
                "class_name": _STR,
                "tag": _STR,
                "name_contains": _STR,
                "properties": _STRS,
                "include_spatial": _BOOL,
                "audit": _BOOL,
                "snapshot": _STR,
                "diff_snapshot": _STR,
                "limit": _INT,
                "datamodel": _DATAMODEL,
            }),
            _scene_query,
            read_only=True,
            idempotent=True,
        ),
        Tool(
            "luau",
            "Run Luau in Studio (execute_luau). Set return_json=true to auto-encode returned Vector3/CFrame/"
            "Color3/Instance/tables as JSON. Refuses code that looks like it would stall the main thread unless "
            "allow_unyielding is true. Optional undo_name wraps Edit calls in a ChangeHistoryService undo waypoint.",
            _obj({
                "code": _STR,
                "datamodel": _DATAMODEL,
                "return_json": _BOOL,
                "allow_unyielding": _BOOL,
                "timeout": _NUM,
                "undo_name": _STR,
            }, ["code"]),
            _luau,
            destructive=True,
        ),
        Tool(
            "script_read",
            "Read a script (line-numbered by default; set line_numbers=false for raw source, or return_json=true "
            "to include its SHA-256 revision hash). Path like 'game.ServerScriptService.Main'. Read-only.",
            _obj({
                "path": _STR,
                "start": _INT,
                "end": _INT,
                "line_numbers": _BOOL,
                "return_json": _BOOL,
                "datamodel": _DATAMODEL,
            }, ["path"]),
            _script_read,
            read_only=True,
            idempotent=True,
        ),
        Tool(
            "script_search",
            "Search scripts by name (mode='find', fuzzy) or source (mode='grep', default). "
            "literal=true escapes Luau pattern characters in grep mode. Read-only.",
            _obj({
                "query": _STR,
                "mode": {"type": "string", "enum": ["grep", "find"]},
                "literal": _BOOL,
                "datamodel": _DATAMODEL,
            }, ["query"]),
            _script_search,
            read_only=True,
            idempotent=True,
        ),
        Tool(
            "script_write",
            "Create a script or replace its whole source. Stops a running playtest first. "
            "class_name: Script, LocalScript, ModuleScript, or auto. Optional run_context and expected_revision.",
            _obj({
                "path": _STR,
                "source": _STR,
                "class_name": {"type": "string", "enum": ["Script", "LocalScript", "ModuleScript", "auto"]},
                "run_context": {"type": "string", "enum": ["Legacy", "Server", "Client"]},
                "expected_revision": _STR,
            }, ["path", "source"]),
            _script_write,
            destructive=True,
        ),
        Tool(
            "script_replace",
            "Replace exact snippet(s) in one script (old/new or edits, with optional expected_revision) or run "
            "cross-script find-and-replace (bulk=true with query, replace_with, dry_run=true by default).",
            _obj({
                "path": _STR,
                "old": _STR,
                "new": _STR,
                "replace_all": _BOOL,
                "expected_revision": _STR,
                "edits": {
                    "type": "array",
                    "items": _obj({"old": _STR, "new": _STR, "replace_all": _BOOL}, ["old", "new"]),
                },
                "bulk": _BOOL,
                "query": _STR,
                "replace_with": _STR,
                "root": _STR,
                "literal": _BOOL,
                "dry_run": _BOOL,
                "limit": _INT,
                "undo_name": _STR,
            }),
            _script_replace,
            destructive=True,
        ),
        Tool(
            "apply_instances",
            "Create or update instances (including nested 'children' trees) in yielding chunks wrapped in a "
            "Studio undo waypoint. Supports properties, attributes, CollectionService tags, and operation_id.",
            _obj({
                "instances": {"type": "array", "items": _INSTANCE_SPEC_SCHEMA},
                "chunk_size": _INT,
                "datamodel": _DATAMODEL,
                "undo_name": _STR,
                "operation_id": _STR,
            }, ["instances"]),
            _apply,
            idempotent=True,
        ),
        Tool(
            "destroy",
            "Destroy one non-service instance wrapped in a Studio undo waypoint. Path has no 'game.' prefix.",
            _obj({"path": _STR, "datamodel": _DATAMODEL, "undo_name": _STR, "operation_id": _STR}, ["path"]),
            _destroy,
            destructive=True,
        ),
        Tool(
            "playtest",
            "Solo playtest: play, run optional action steps (wait, wait_until, luau, walk_to, press, type_text, "
            "click, screenshot, probe), wait N seconds, run final probes, optional device_matrix/network_profile, "
            "screenshot, stop. Returns rblx-mcp-server.evidence/1 record plus images.",
            _obj({
                "seconds": _NUM,
                "steps": {"type": "array", "items": _PLAYTEST_STEP_SCHEMA},
                "expect_contains": _STRS,
                "expect_absent": _STRS,
                "forbid_errors": _BOOL,
                "probes": {"type": "array", "items": _PROBE_SPEC_SCHEMA},
                "network_profile": {
                    "type": "object",
                    "properties": {
                        "inbound_delay_ms": _NUM,
                        "outbound_delay_ms": _NUM,
                        "inbound_jitter_ms": _NUM,
                        "outbound_jitter_ms": _NUM,
                        "inbound_loss_pct": _NUM,
                        "outbound_loss_pct": _NUM,
                    },
                },
                "device_matrix": {
                    "type": "array",
                    "items": {"type": ["string", "object"]},
                },
                "screenshot": _BOOL,
                "stop": _BOOL,
            }),
            _playtest,
            destructive=True,
        ),
        Tool(
            "play",
            "Start (start=true) or stop (start=false) a solo playtest and leave it in that state.",
            _obj({"start": _BOOL}),
            _play,
            destructive=True,
        ),
        Tool(
            "screenshot",
            "Capture the viewport as an image. In Edit mode pass focus_path (auto-frames an instance's "
            "bounding box from angle='isometric'|'front'|'back'|'left'|'right'|'top') or raw position and "
            "look_at ([x,y,z] each); during play leave all empty for the player camera.",
            _obj({
                "focus_path": _STR,
                "angle": {"type": "string", "enum": ["isometric", "front", "back", "left", "right", "top"]},
                "distance_scale": _NUM,
                "position": _VEC3_ARR,
                "look_at": _VEC3_ARR,
                "datamodel": {
                    "type": "string",
                    "enum": ["Edit", "Client"],
                    "description": "Optional datamodel ('Edit' or 'Client'). Auto-selected from Studio mode when omitted.",
                },
            }),
            _screenshot,
            read_only=True,
        ),
        Tool(
            "console",
            "Studio Output. since_last (default true) returns only lines since the previous call.",
            _obj({"since_last": _BOOL}),
            _console,
            read_only=True,
        ),
        Tool(
            "roblox_guidance",
            "Look up current Roblox APIs and patterns before writing Luau: best_practices, "
            "list_skills, get_skill, docs_search, docs_read, or latest_features. Read-only.",
            _obj({
                "action": {
                    "type": "string",
                    "enum": [
                        "best_practices",
                        "list_skills",
                        "get_skill",
                        "docs_search",
                        "docs_read",
                        "latest_features",
                    ],
                },
                "query": _STR,
                "area": _STR,
                "skill_name": _STR,
                "url": _STR,
                "limit": _INT,
                "context_lines": _INT,
                "return_full": _BOOL,
            }, ["action"]),
            _roblox_guidance,
            read_only=True,
            idempotent=True,
            open_world=True,
        ),
        Tool(
            "rojo_sync",
            "Write every changed script of a Rojo project into the open place (Edit mode) using "
            "'rojo sourcemap'. Unchanged scripts are skipped without per-script RPCs. Refuses while "
            "'rojo serve' serves the same project unless force=true.",
            _obj({
                "project_dir": _STR,
                "project_file": _STR,
                "dry_run": _BOOL,
                "prune": _BOOL,
                "force": _BOOL,
            }),
            _rojo_sync,
            destructive=True,
        ),
        Tool(
            "studio_call",
            "Call any raw Studio MCP tool by name (escape hatch). 'arguments' is passed through.",
            _obj({"tool": _STR, "arguments": {"type": "object"}, "datamodel": _DATAMODEL, "timeout": _NUM}, ["tool"]),
            _raw,
            destructive=True,
            open_world=True,
        ),
        Tool(
            "context_brief",
            "Compact memory of this session (cached scripts, recent calls). Read-only.",
            _obj({}),
            _brief,
            read_only=True,
            idempotent=True,
        ),
    ]


def _build_cloud_tools() -> list[Tool]:
    return [
        Tool(
            "open_cloud",
            "Open Cloud helper with Studio permissions: invoke, get_permissions, request_permission_change, "
            "experience, or monetization. High-risk scopes/DELETE/publish/monetization writes require allow_high_risk=true.",
            _obj({
                "action": {
                    "type": "string",
                    "enum": ["invoke", "get_permissions", "request_permission_change", "experience", "monetization"],
                },
                "method": {"type": "string", "enum": ["GET", "POST", "PUT", "PATCH", "DELETE"]},
                "endpoint": _STR,
                "body": {
                    "type": ["string", "object", "array"],
                    "description": "Request body (JSON string, or object/array auto-encoded to JSON).",
                },
                "body_encoding": {"type": "string", "enum": ["json", "multipart"]},
                "files": {
                    "type": "array",
                    "items": _obj({"name": _STR, "path": _STR, "contentType": _STR}, ["name", "path"]),
                },
                "scopes": _STRS,
                "allow_high_risk": _BOOL,
                "permission": _STR,
                "allowed": _BOOL,
                "changes": {
                    "type": "array",
                    "items": _obj({"permission": _STR, "allowed": _BOOL}, ["permission", "allowed"]),
                    "description": "Batch permission changes approved together in one Studio prompt.",
                },
                "http_domains": {
                    "type": "array",
                    "items": _STR,
                    "description": "Full list of HTTP domains scripts may call (empty array allows none).",
                },
                "reason": _STR,
                "experience_id": _INT,
                "experience_action": {"type": "string", "enum": ["get", "update"]},
                "monetization_action": {"type": "string", "enum": ["list", "get", "create", "update"]},
                "universe_id": _INT,
                "place_id": _INT,
                "kind": {"type": "string", "enum": ["developer_product", "game_pass"]},
                "item_id": _INT,
                "updates": {"type": "object"},
                "fields": {"type": "object"},
                "confirm": _BOOL,
            }, ["action"]),
            _open_cloud,
            destructive=True,
            open_world=True,
        ),
    ]


def _build_asset_tools() -> list[Tool]:
    return [
        Tool(
            "asset_search",
            "Search Creator Store and inventories for assets. Price filters require scope='creator_store'. Read-only.",
            _obj({
                "query": _STR,
                "scope": {"type": "string", "enum": ["auto", "creator_store", "user", "group", "universe"]},
                "assetType": {
                    "type": "string",
                    "enum": ["Model", "Audio", "Mesh", "MeshPart", "Image", "Decal", "Video", "Package"],
                },
                "priceFilter": {"type": "string", "enum": ["free", "paid", "all"]},
                "minPriceCents": _NUM,
                "maxPriceCents": _NUM,
                "maxResults": _INT,
                "groupId": _STR,
                "groupName": _STR,
                "includeSources": _STRS,
                "excludeSources": _STRS,
                "tags": _STRS,
                "facets": _STRS,
                "verifiedCreatorsOnly": _BOOL,
                "audioMinDuration": _NUM,
                "audioMaxDuration": _NUM,
            }),
            _asset_search,
            read_only=True,
            open_world=True,
        ),
        Tool(
            "asset_preview",
            "Load an asset unparented, inspect its hierarchy and executable Script/PackageLink risks, then clean up. Read-only.",
            _obj({
                "asset_id": _STR,
                "strip_scripts": _BOOL,
                "strip_package_links": _BOOL,
            }, ["asset_id"]),
            _asset_preview,
            read_only=True,
            open_world=True,
        ),
        Tool(
            "asset_insert",
            "Insert an asset by id into the open place. Pass sanitize=true to strip embedded scripts and PackageLinks before parenting.",
            _obj({
                "asset_id": _STR,
                "name": _STR,
                "asset_type": _STR,
                "parent": _STR,
                "sanitize": _BOOL,
                "strip_scripts": _BOOL,
                "strip_package_links": _BOOL,
            }, ["asset_id"]),
            _asset_insert,
            destructive=False,
        ),
        Tool(
            "asset_generate",
            "Generate a material, mesh, procedural_model, texture, scene, avatar (async with wait_job polling), "
            "animation, or animation_from_video (Edit mode).",
            _obj({
                "kind": {
                    "type": "string",
                    "enum": [
                        "material",
                        "mesh",
                        "procedural_model",
                        "texture",
                        "scene",
                        "avatar",
                        "animation",
                        "animation_from_video",
                    ],
                },
                "prompt": _STR,
                "material_id": _STR,
                "base_material": _STR,
                "pattern": _STR,
                "image_uri": _STR,
                "instance_path": _STR,
                "hint_image": _STR,
                "max_triangles": _INT,
                "part_names": _STR,
                "segmentation": {"type": "string", "enum": ["auto", "none", "explicit"]},
                "size": _obj({"x": _NUM, "y": _NUM, "z": _NUM}, ["x", "y", "z"]),
                "keep_existing_uv": _BOOL,
                "model": {"type": "string", "enum": ["Fast", "Quality"]},
                "bounding_box_position": _obj({"x": _NUM, "y": _NUM, "z": _NUM}, ["x", "y", "z"]),
                "bounding_box_size": _obj({"x": _NUM, "y": _NUM, "z": _NUM}, ["x", "y", "z"]),
                "use_mesh_gen": _BOOL,
                "avatar_name": _STR,
                "pipeline_name": {"type": "string", "enum": ["npc", "modesty", "platform"]},
                "dynamic_head": _BOOL,
                "r15_plus": _BOOL,
                "input_asset_id": _STR,
                "video_path": _STR,
                "duration": _NUM,
                "wait": _BOOL,
                "timeout": _NUM,
            }, ["kind"]),
            _asset_generate,
            open_world=True,
        ),
    ]


def _build_input_tools() -> list[Tool]:
    return [
        Tool(
            "input_sim",
            "Playtest input and Studio/plugin GUI automation: press, type_text, click, move_to, scroll, "
            "walk_to, list_plugin_guis, or capture_plugin_gui. Pass plugin_gui_id to target a plugin window "
            "in Edit or Play mode.",
            _obj({
                "action": {
                    "type": "string",
                    "enum": [
                        "press",
                        "type_text",
                        "click",
                        "move_to",
                        "scroll",
                        "walk_to",
                        "list_plugin_guis",
                        "capture_plugin_gui",
                    ],
                },
                "key": _STR,
                "times": _INT,
                "gap_ms": _NUM,
                "text": _STR,
                "instance_path": _STR,
                "plugin_gui_id": _STR,
                "datamodel": {"type": "string", "enum": ["Client", "Edit"]},
                "x": _NUM,
                "y": _NUM,
                "button": {"type": "string", "enum": ["left", "right"]},
                "direction": {"type": "string", "enum": ["up", "down"]},
                "steps": _INT,
                "position": _VEC3_ARR,
                "speed": _NUM,
            }, ["action"]),
            _input_sim,
            destructive=False,
        ),
    ]


def _build_place_tools() -> list[Tool]:
    return [
        Tool(
            "place_manage",
            "Manage open places: list (start page only), open, close (confirm=true), save (confirm=true, never publishes), "
            "or launch_headless (confirm=true, starts Headless Roblox Studio).",
            _obj({
                "action": {"type": "string", "enum": ["list", "open", "close", "save", "launch_headless"]},
                "source": _STR,
                "query": _STR,
                "group_id": _INT,
                "universe_id": _INT,
                "place_id": _INT,
                "file_path": _STR,
                "notes": _STR,
                "page_size": _INT,
                "page_index": _INT,
                "confirm": _BOOL,
            }, ["action"]),
            _place_manage,
            destructive=True,
        ),
    ]


def _build_plugin_tools() -> list[Tool]:
    try:
        from roblox_studio_plugin_host.contract import InvokeContext
        from roblox_studio_plugin_host.discovery import coerce_params, discover
        from roblox_studio_plugin_host.gateway import AdapterPort
        from roblox_studio_plugin_host.state import PluginHome
    except ImportError:
        return []

    home = PluginHome.open()
    found = discover(home)
    tools: list[Tool] = []
    kind_map = {"string": "string", "integer": "integer", "number": "number", "boolean": "boolean"}
    for record in found.records:
        if not record.ok or record.plugin is None or record.manifest is None:
            continue
        config = home.read_config(record.id)
        for cmd in record.manifest.commands:
            props: dict[str, Any] = {}
            for param in cmd.parameters:
                spec: dict[str, Any] = {"type": kind_map.get(param.kind, "string"), "description": param.summary}
                if param.choices:
                    spec["enum"] = list(param.choices)
                props[param.name] = spec
            needs_confirm = bool(cmd.mutates_place or any(p.name == "apply" for p in cmd.parameters))
            if needs_confirm:
                props["confirm"] = {
                    "type": "boolean",
                    "description": "Set true to confirm edits to the open place.",
                }

            def _make_handler(rec: Any, command: Any, cfg: dict[str, Any]):
                def _handler(agent: Any, args: dict[str, Any]) -> ToolOutput:
                    confirm = bool(args.get("confirm", False))
                    raw_params = {k: v for k, v in args.items() if k != "confirm"}
                    params = coerce_params(command.parameters, raw_params)
                    wants_studio = bool(params.get("apply")) if "apply" in {p.name for p in command.parameters} else bool(command.mutates_place)
                    if wants_studio and not confirm:
                        raise ValueError(f"Plugin command {rec.id}.{command.name} edits the place; pass confirm=true.")
                    def _progress(stage: str, frac: float, detail: str = "") -> None:
                        _emit_progress(frac, 1.0, f"{stage} {detail}".strip())

                    gateway = None
                    if wants_studio:
                        gateway = AdapterPort(agent, progress=_progress)
                    ctx = InvokeContext(
                        config=cfg,
                        gateway=gateway,
                        progress=_progress,
                        confirmed=confirm,
                        home=home.root,
                        plugin_id=rec.id,
                    )
                    result = rec.plugin.invoke(command.name, params, context=ctx)
                    return _json_output(result if isinstance(result, dict) else {"result": result})

                return _handler

            tool_name = f"plugin_{record.id}_{cmd.name}"
            tools.append(
                Tool(
                    tool_name,
                    f"[{record.manifest.name}] {cmd.summary}",
                    _obj(props),
                    _make_handler(record, cmd, config),
                    read_only=not cmd.mutates_place,
                    destructive=bool(cmd.mutates_place),
                )
            )
    return tools


def _build_diagnostics_tools() -> list[Tool]:
    return [
        Tool(
            "memory_breakdown",
            "Read per-category memory usage (MB) across Enum.DeveloperMemoryTag on Edit, Server, or Client. Read-only.",
            _obj({"tags": _STRS, "datamodel": _DATAMODEL}),
            _memory_breakdown,
            read_only=True,
            idempotent=True,
        ),
        Tool(
            "scene_analysis",
            "Query SceneAnalysisService cost attribution (instances, scripts, triangles, animations, audio). Read-only.",
            _obj({
                "mode": {
                    "type": "string",
                    "enum": [
                        "all",
                        "instance_composition",
                        "script_memory",
                        "unparented_instances",
                        "triangle_composition",
                        "animation_memory",
                        "audio_memory",
                    ],
                },
                "top_n": _INT,
                "datamodel": _DATAMODEL,
            }),
            _scene_analysis,
            read_only=True,
            idempotent=True,
        ),
        Tool(
            "spatial_audit",
            "Audit elevated unanchored BaseParts, coincident/overlapping parts, empty MeshParts, and GUI layout issues. Read-only.",
            _obj({"root": _STR, "limit": _INT, "datamodel": _DATAMODEL}),
            _spatial_audit,
            read_only=True,
            idempotent=True,
        ),
        Tool(
            "place_diff",
            "Capture a structural tree snapshot (action='snapshot') or diff live state against it (action='diff'). Read-only.",
            _obj({
                "action": {"type": "string", "enum": ["snapshot", "diff"]},
                "label": _STR,
                "root": _STR,
                "max_depth": _INT,
                "max_nodes": _INT,
                "update_baseline": _BOOL,
                "datamodel": _DATAMODEL,
            }),
            _place_diff,
            read_only=True,
            idempotent=True,
        ),
    ]


def _build_simulation_tools() -> list[Tool]:
    return [
        Tool(
            "network_sim",
            "Get, set, or reset NetworkSettings latency, jitter, and packet-loss simulation.",
            _obj({
                "action": {"type": "string", "enum": ["get", "set", "reset"]},
                "inbound_delay_ms": _NUM,
                "outbound_delay_ms": _NUM,
                "inbound_jitter_ms": _NUM,
                "outbound_jitter_ms": _NUM,
                "inbound_loss_pct": _NUM,
                "outbound_loss_pct": _NUM,
                "datamodel": _DATAMODEL,
            }),
            _network_sim,
            destructive=False,
        ),
        Tool(
            "device_sim",
            "Inspect, list presets, set, or reset StudioDeviceSimulatorService device emulation.",
            _obj({
                "action": {"type": "string", "enum": ["get", "list", "set", "reset"]},
                "device_id": _STR,
                "orientation": _STR,
                "datamodel": _DATAMODEL,
            }),
            _device_sim,
            destructive=False,
        ),
        Tool(
            "device_matrix",
            "Capture viewport screenshots across up to 6 device presets/orientations and restore the original preset. Read-only.",
            _obj({
                "devices": {"type": "array", "items": {"type": ["string", "object"]}},
                "datamodel": {"type": "string", "enum": ["Edit", "Client"]},
                "restore": _BOOL,
            }, ["devices"]),
            _device_matrix,
            read_only=True,
        ),
    ]


def _build_serialization_tools() -> list[Tool]:
    return [
        Tool(
            "export_rbxm",
            "Serialize one or more DataModel instance paths to a local .rbxm file via SerializationService. Read-only.",
            _obj({
                "instance_paths": _STRS,
                "output_path": _STR,
                "datamodel": {"type": "string", "enum": ["Edit", "Server"]},
            }, ["instance_paths", "output_path"]),
            _export_rbxm,
            read_only=True,
        ),
        Tool(
            "import_rbxm",
            "Import a local file_path, HTTP(S) url, or base64 .rbxm payload under parent_path with Studio undo.",
            _obj({
                "parent_path": _STR,
                "file_path": _STR,
                "url": _STR,
                "base64": _STR,
                "datamodel": {"type": "string", "enum": ["Edit", "Server"]},
                "undo_name": _STR,
                "operation_id": _STR,
            }, ["parent_path"]),
            _import_rbxm,
            destructive=True,
        ),
    ]


def _build_companion_tools() -> list[Tool]:
    return [
        Tool(
            "companion_status",
            "Check RblxMCP Companion Studio plugin install state, local HTTP bridge, and connected peers. Read-only.",
            _obj({}),
            _companion_status,
            read_only=True,
            idempotent=True,
        ),
        Tool(
            "breakpoints",
            "List, set (with optional condition/logpoint), remove, or clear ScriptDebuggerService breakpoints via Companion.",
            _obj({
                "action": {"type": "string", "enum": ["list", "set", "remove", "clear"]},
                "script_path": _STR,
                "line": _INT,
                "condition": _STR,
                "log_message": _STR,
                "continue_execution": _BOOL,
                "enabled": _BOOL,
                "target": _STR,
            }),
            _breakpoints,
            destructive=False,
        ),
        Tool(
            "script_profiler",
            "Capture timed ScriptProfilerService CPU samples on a running server or client peer via Companion. Read-only.",
            _obj({
                "target": _STR,
                "duration_ms": _INT,
                "frequency": _INT,
                "max_functions": _INT,
                "min_total_us": _INT,
                "filter": _STR,
                "include_native": _BOOL,
                "include_plugin": _BOOL,
            }),
            _script_profiler,
            read_only=True,
        ),
        Tool(
            "micro_profiler",
            "Capture, start, stop, or analyze LibMP MicroProfiler .gprx recordings and frame spikes via Companion. Read-only.",
            _obj({
                "action": {"type": "string", "enum": ["capture", "start", "stop", "analyze"]},
                "target": _STR,
                "duration_ms": _INT,
                "output_path": _STR,
                "capture_path": _STR,
                "max_frames": _INT,
                "spike_frames": _INT,
            }),
            _micro_profiler,
            read_only=True,
        ),
        Tool(
            "multiplayer_playtest",
            "Start, inspect, evaluate Luau on, add players, leave a client, or stop multi-client StudioTestService sessions.",
            _obj({
                "action": {"type": "string", "enum": ["start", "state", "eval", "add_players", "leave_client", "stop"]},
                "num_players": _INT,
                "test_args": {"type": "object"},
                "target": _STR,
                "code": _STR,
                "count": _INT,
                "wait_seconds": _NUM,
            }),
            _multiplayer_playtest,
            destructive=True,
        ),
    ]


def parse_tool_groups(spec: str | Iterable[str] | None) -> tuple[str, ...]:
    if not spec:
        return ("core",)
    raw = [part.strip().lower() for part in (spec.split(",") if isinstance(spec, str) else spec) if part.strip()]
    if not raw:
        return ("core",)
    if "all" in raw:
        return TOOL_GROUPS
    unknown = [name for name in raw if name not in TOOL_GROUPS]
    if unknown:
        raise ValueError(f"Unknown tool group(s): {', '.join(unknown)}. Valid: {', '.join(TOOL_GROUPS)}, all.")
    # Always preserve deterministic order and avoid duplicates.
    return tuple(name for name in TOOL_GROUPS if name in raw)


def build_tools(groups: str | Iterable[str] | None = ("core",)) -> list[Tool]:
    selected = parse_tool_groups(groups)
    tools: list[Tool] = []
    if "core" in selected:
        tools.extend(_build_core_tools())
    if "cloud" in selected:
        tools.extend(_build_cloud_tools())
    if "assets" in selected:
        tools.extend(_build_asset_tools())
    if "input" in selected:
        tools.extend(_build_input_tools())
    if "places" in selected:
        tools.extend(_build_place_tools())
    if "plugins" in selected:
        tools.extend(_build_plugin_tools())
    if "diagnostics" in selected:
        tools.extend(_build_diagnostics_tools())
    if "simulation" in selected:
        tools.extend(_build_simulation_tools())
    if "serialization" in selected:
        tools.extend(_build_serialization_tools())
    if "companion" in selected:
        tools.extend(_build_companion_tools())
    return tools


TOOLS: list[Tool] = build_tools(("core",))


# --- resources & prompts --------------------------------------------------

RESOURCES: list[dict[str, str]] = [
    {
        "uri": "studio://status",
        "name": "Studio Status",
        "description": "Connected Studio windows, selected studio, play mode, and tool coverage.",
        "mimeType": "application/json",
    },
    {
        "uri": "studio://context/brief",
        "name": "Session Context Brief",
        "description": "Compact memory of cached scripts and recent calls in this session.",
        "mimeType": "text/plain",
    },
]

PROMPTS: dict[str, dict[str, Any]] = {
    "explore-place": {
        "name": "explore-place",
        "description": "Inspect connected Studio windows and map the open place structure.",
        "arguments": [],
        "text": (
            "1. Call studio_status (and select_studio if multiple windows are open).\n"
            "2. Call tree with overview=true to inspect the main services without dumping the whole DataModel.\n"
            "3. Use scene_query for spatial bounds/tags/attributes or GuiObject layout under StarterGui.\n"
            "4. Summarize the project layout, key scripts, and any warnings."
        ),
    },
    "change-and-verify": {
        "name": "change-and-verify",
        "description": "Check current Roblox APIs, apply a change, playtest with probes, and review evidence.",
        "arguments": [{"name": "goal", "description": "What to build or fix.", "required": True}],
        "text": (
            "Goal: {goal}\n"
            "1. Call roblox_guidance (best_practices / list_skills) before using engine APIs from memory.\n"
            "2. Edit scripts with script_write/script_replace and instances with apply_instances (undo-wrapped, supports nested children).\n"
            "3. Call screenshot(focus_path=...) for visual edit-time checks, or playtest with steps / expect_contains / probes to verify runtime behavior.\n"
            "4. Report the rblx-mcp-server.evidence/1 verdict and any follow-up fixes needed."
        ),
    },
    "rojo-sync-and-test": {
        "name": "rojo-sync-and-test",
        "description": "Dry-run and sync a Rojo project into Studio, then playtest.",
        "arguments": [{"name": "project_dir", "description": "Path to the Rojo project.", "required": False}],
        "text": (
            "Project directory: {project_dir}\n"
            "1. Call rojo_sync with dry_run=true to preview created, updated, unchanged, and stale scripts.\n"
            "2. Call rojo_sync with dry_run=false to push changes (ensure rojo serve is not also writing).\n"
            "3. Run playtest and inspect the evidence record and screenshot."
        ),
    },
}


# --- server ---------------------------------------------------------------


@dataclass
class _SinkWriter:
    sink: Any
    lock: threading.Lock = field(default_factory=threading.Lock)

    def write(self, payload: Any) -> None:
        with self.lock:
            self.sink.write(json.dumps(payload, ensure_ascii=False, default=str) + "\n")
            self.sink.flush()


class Server:
    def __init__(
        self,
        connection: Connection | None = None,
        tools: list[Tool] | None = None,
        *,
        read_only: bool = False,
        compact: bool = False,
        defer_tools: bool = False,
        progress_sink: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.connection = connection or Connection()
        self.read_only = read_only
        self.compact = compact
        self.defer_tools = defer_tools
        self._progress_sink = progress_sink
        self._protocol_version: str = PROTOCOL_VERSIONS[0]
        self._companion_bridge: Any = None

        catalog = list(TOOLS if tools is None else tools)
        if read_only:
            catalog = [tool for tool in catalog if tool.read_only]
        self._all_tools = {tool.name: tool for tool in catalog}
        if defer_tools:
            active = {name: tool for name, tool in self._all_tools.items() if name in _ESSENTIAL_TOOLS}
            if not active:
                active = dict(self._all_tools)
            self.tools = active
            self._sync_load_tool()
        else:
            self.tools = dict(self._all_tools)

    def _sync_load_tool(self) -> None:
        remaining = sorted(name for name in self._all_tools if name not in self.tools and name != "load_tool")
        self.tools.pop("load_tool", None)
        if not remaining:
            return

        def _load_tool(_agent: Any, args: dict[str, Any]) -> ToolOutput:
            target = args.get("name")
            if not isinstance(target, str) or target not in self._all_tools:
                raise ValueError(f"Unknown or unavailable deferred tool: {target!r}")
            already = target in self.tools
            if not already:
                self.tools[target] = self._all_tools[target]
                self._sync_load_tool()
                if self._progress_sink is not None:
                    self._progress_sink({"jsonrpc": "2.0", "method": "notifications/tools/list_changed"})
            tool = self._all_tools[target]
            return _json_output({
                "loaded": target,
                "already_active": already,
                "tool": self._describe(tool),
            })

        self.tools["load_tool"] = Tool(
            "load_tool",
            f"Activate a deferred tool schema for this session ({len(remaining)} available).",
            _obj({"name": {"type": "string", "enum": remaining}}, ["name"]),
            _load_tool,
            read_only=True,
            idempotent=True,
        )

    def handle(self, message: dict[str, Any]) -> dict[str, Any] | None:
        method = message.get("method")
        request_id = message.get("id")
        is_request = "id" in message
        if not isinstance(method, str):
            if is_request:
                return _error(request_id, -32600, "Invalid request")
            return None
        try:
            if method == "initialize":
                result = self._initialize(message.get("params") or {})
            elif method == "ping":
                result = {}
            elif method == "tools/list":
                result = {"tools": [self._describe(tool) for tool in self.tools.values()]}
            elif method == "tools/call":
                result = self._call(message.get("params") or {})
            elif method == "resources/list":
                result = {"resources": list(RESOURCES)}
            elif method == "resources/read":
                res, err = self._read_resource(message.get("params") or {})
                if err is not None or res is None:
                    return _error(request_id, -32602, err or "Resource read failed") if is_request else None
                result = res
            elif method == "prompts/list":
                result = {
                    "prompts": [
                        {
                            "name": p["name"],
                            "description": p["description"],
                            "arguments": p["arguments"],
                        }
                        for p in PROMPTS.values()
                    ]
                }
            elif method == "prompts/get":
                res, err = self._get_prompt(message.get("params") or {})
                if err is not None or res is None:
                    return _error(request_id, -32602, err or "Prompt lookup failed") if is_request else None
                result = res
            elif method.startswith("notifications/"):
                return None
            else:
                return _error(request_id, -32601, f"Method not found: {method}") if is_request else None
        except Exception as exc:  # noqa: BLE001 — protocol-level failure, not a tool failure
            _log(traceback.format_exc())
            return _error(request_id, -32603, f"{type(exc).__name__}: {exc}") if is_request else None
        return {"jsonrpc": "2.0", "id": request_id, "result": result} if is_request else None

    def _initialize(self, params: dict[str, Any]) -> dict[str, Any]:
        asked = params.get("protocolVersion")
        version = asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
        self._protocol_version = version
        return {
            "protocolVersion": version,
            "capabilities": {
                "tools": {"listChanged": bool(self.defer_tools)},
                "resources": {"subscribe": False, "listChanged": False},
                "prompts": {"listChanged": False},
            },
            "serverInfo": {"name": SERVER_NAME, "version": __version__},
            "instructions": (
                "RblxMCP drives open (or headless) Roblox Studio windows. Call studio_status first; if multiple "
                "windows are open, call select_studio. Before any Roblox task or using engine APIs from memory, "
                "call roblox_guidance (list_skills / get_skill and best_practices). Prefer scene_query for "
                "spatial/UI layout, screenshot(focus_path=...) for auto-framed views, apply_instances (with "
                "nested children) for undo-wrapped builds, and playtest(steps=..., probes=...) for runtime "
                "verification. Edit-mode changes persist in the place and use Studio undo waypoints, but "
                "nothing here saves or publishes unless explicitly confirmed. For Rojo projects, run "
                "rojo_sync before playtest so Studio matches Git."
            ),
        }

    @staticmethod
    def _describe(tool: Tool) -> dict[str, Any]:
        return {
            "name": tool.name,
            "description": tool.description,
            "inputSchema": tool.schema,
            "annotations": {
                "readOnlyHint": tool.read_only,
                "destructiveHint": tool.destructive,
                "idempotentHint": tool.idempotent,
                "openWorldHint": tool.open_world,
            },
        }

    def _read_resource(self, params: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
        uri = params.get("uri")
        if uri == "studio://status":
            agent = self.connection.agent()
            data = _status_payload(agent)
            return {
                "contents": [
                    {
                        "uri": uri,
                        "mimeType": "application/json",
                        "text": json.dumps(data, indent=2, default=_plain_default),
                    }
                ]
            }, None
        if uri == "studio://context/brief":
            agent = self.connection.agent()
            return {
                "contents": [
                    {
                        "uri": uri,
                        "mimeType": "text/plain",
                        "text": agent.context.brief(),
                    }
                ]
            }, None
        return None, f"Unknown resource URI: {uri!r}"

    def _get_prompt(self, params: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
        name = params.get("name")
        prompt = PROMPTS.get(name) if isinstance(name, str) else None
        if prompt is None:
            return None, f"Unknown prompt: {name!r}"
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            return None, "prompt arguments must be an object"
        rendered = prompt["text"].format(
            goal=args.get("goal", "(describe goal)"),
            project_dir=args.get("project_dir", "(default cwd)"),
        )
        return {
            "description": prompt["description"],
            "messages": [{"role": "user", "content": {"type": "text", "text": rendered}}],
        }, None

    def _call(self, params: dict[str, Any]) -> dict[str, Any]:
        name = params.get("name")
        tool = self.tools.get(name) if isinstance(name, str) else None
        if tool is None:
            return _tool_error(f"Unknown tool: {name}")
        if self.read_only and not tool.read_only:
            return _tool_error(f"Refused in --read-only mode: tool {tool.name!r} can mutate Studio.")
        arguments = params.get("arguments") or {}
        if not isinstance(arguments, dict):
            return _tool_error("arguments must be an object")

        meta = params.get("_meta")
        progress_token = meta.get("progressToken") if isinstance(meta, dict) else None
        cb: ProgressFn | None = None
        if progress_token is not None and self._progress_sink is not None:
            sink = self._progress_sink

            def _notify(progress: float, total: float | None, message: str) -> None:
                payload: dict[str, Any] = {"progressToken": progress_token, "progress": progress}
                if total is not None:
                    payload["total"] = total
                if message:
                    payload["message"] = message
                sink({"jsonrpc": "2.0", "method": "notifications/progress", "params": payload})

            cb = _notify

        from rblx_mcp_server.errors import (
            AmbiguousOutcome,
            AmbiguousStudioError,
            NoStudioError,
            StudioConnectionError,
            StudioError,
        )

        token = _current_progress.set(cb)
        try:
            for attempt in (1, 2):
                try:
                    agent = self.connection.agent() if tool.name != "load_tool" else None
                    if (
                        agent is not None
                        and tool.name in _COMPANION_TOOL_NAMES
                        and hasattr(agent, "companion")
                        and getattr(agent.companion, "_bridge", None) is None
                    ):
                        if self._companion_bridge is None:
                            from rblx_mcp_server.companion import CompanionBridge

                            self._companion_bridge = CompanionBridge()
                            self._companion_bridge.start()
                        agent.companion._bridge = self._companion_bridge
                    output = tool.handler(agent, arguments)
                    if tool.name == "select_studio":
                        selected_id = None
                        if isinstance(output, ToolOutput) and isinstance(output.structured, dict):
                            selected = output.structured.get("selected")
                            if isinstance(selected, dict):
                                selected_id = selected.get("id")
                        self.connection.remember_selection(
                            studio_id=selected_id or arguments.get("studio_id") or None,
                            place_id=arguments.get("place_id") or None,
                            name_contains=arguments.get("name_contains") or None,
                        )
                    if isinstance(output, ToolOutput):
                        content = output.content
                        if self.compact and output.structured is not None:
                            compact_json = json.dumps(output.structured, separators=(",", ":"), ensure_ascii=False)
                            extra_media = [b for b in output.content if b.get("type") != "text"]
                            content = [{"type": "text", "text": compact_json}, *extra_media]
                        response: dict[str, Any] = {"content": content, "isError": False}
                        if (
                            not self.compact
                            and output.structured is not None
                            and self._protocol_version in ("2025-11-25", "2025-06-18")
                        ):
                            response["structuredContent"] = output.structured
                        return response
                    return {"content": output, "isError": False}
                except NoStudioError:
                    self.connection.drop()
                    return _tool_error(ENABLE_HINT)
                except AmbiguousStudioError as exc:
                    return _tool_error(
                        f"{exc} Call select_studio with studio_id, name_contains, or place_id."
                    )
                except AmbiguousOutcome as exc:
                    return _tool_error(
                        f"AmbiguousOutcome: {exc} Read back the place before repeating this write."
                    )
                except StudioConnectionError as exc:
                    self.connection.drop()
                    if attempt == 1 and tool.read_only:
                        _log(f"reconnecting after: {exc}")
                        continue
                    return _tool_error(
                        f"StudioConnectionError: {exc}. The connection was reset; "
                        "read back before repeating a write."
                    )
                except StudioError as exc:
                    return _tool_error(f"{type(exc).__name__}: {exc}")
                except Exception as exc:  # noqa: BLE001 — return tool exceptions as MCP isError payloads
                    _log(traceback.format_exc())
                    return _tool_error(f"{type(exc).__name__}: {exc}")
        finally:
            _current_progress.reset(token)
        return _tool_error("unreachable")

    # stdio loop -----------------------------------------------------------

    def serve(self, stdin: Any = None, stdout: Any = None) -> None:
        source = stdin or sys.stdin
        sink = stdout or sys.stdout
        writer = _SinkWriter(sink)
        prev_sink = self._progress_sink
        self._progress_sink = writer.write
        if any(name in _COMPANION_TOOL_NAMES for name in self._all_tools) and self._companion_bridge is None:
            from rblx_mcp_server.companion import CompanionBridge

            self._companion_bridge = CompanionBridge()
            self._companion_bridge.start()
        _log(f"ready (v{__version__}, {len(self.tools)} tools)")
        try:
            while True:
                line = source.readline()
                if not line:
                    break
                if isinstance(line, bytes):
                    line = line.decode("utf-8", errors="replace")
                stripped = line.strip()
                if not stripped:
                    continue
                if stripped.lower().startswith("content-length:"):
                    try:
                        length = int(stripped.split(":", 1)[1].strip())
                    except ValueError:
                        writer.write(_error(None, -32700, "Invalid Content-Length header"))
                        continue
                    while True:
                        header = source.readline()
                        if not header:
                            break
                        if isinstance(header, bytes):
                            header = header.decode("utf-8", errors="replace")
                        if not header.strip():
                            break
                    raw_body = source.read(length)
                    if isinstance(raw_body, bytes):
                        raw_body = raw_body.decode("utf-8", errors="replace")
                    stripped = raw_body.strip()
                    if not stripped:
                        continue
                try:
                    message = json.loads(stripped)
                except json.JSONDecodeError:
                    writer.write(_error(None, -32700, "Parse error"))
                    continue
                batch = message if isinstance(message, list) else [message]
                replies = [
                    reply
                    for item in batch
                    if isinstance(item, dict)
                    for reply in [self.handle(item)]
                    if reply
                ]
                if isinstance(message, list):
                    if replies:
                        writer.write(replies)
                else:
                    for reply in replies:
                        writer.write(reply)
        finally:
            self._progress_sink = prev_sink
            if self._companion_bridge is not None:
                self._companion_bridge.stop()
                self._companion_bridge = None
            self.connection.drop()


def _error(request_id: Any, code: int, message: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def _tool_error(message: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": message}], "isError": True}


def main(
    groups: str | Iterable[str] | None = None,
    *,
    read_only: bool = False,
    compact: bool = False,
    defer_tools: bool = False,
) -> int:
    try:
        if hasattr(sys.stdin, "reconfigure"):
            sys.stdin.reconfigure(encoding="utf-8")
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    except (AttributeError, OSError):
        pass
    selected = groups if groups is not None else os.environ.get("RBLXMCP_TOOLS", "core")
    tools = build_tools(selected)
    Server(
        tools=tools,
        read_only=read_only or os.environ.get("RBLXMCP_READ_ONLY", "").lower() in {"1", "true", "yes"},
        compact=compact or os.environ.get("RBLXMCP_COMPACT", "").lower() in {"1", "true", "yes"},
        defer_tools=defer_tools or os.environ.get("RBLXMCP_DEFER_TOOLS", "").lower() in {"1", "true", "yes"},
    ).serve()
    return 0
