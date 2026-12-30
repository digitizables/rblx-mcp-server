"""Read and edit scripts through script_read and multi_edit."""

from __future__ import annotations

import difflib
from typing import Any

from rblx_mcp_server.errors import EditError, ToolFailed
from rblx_mcp_server.luau_gen import (
    _HELPERS,
    bulk_replace_program,
    ensure_folders,
    lint_luau_source,
    luau_string,
)
from rblx_mcp_server.parsers import parse_script_read
from rblx_mcp_server.paths import (
    SCRIPT_CLASSES,
    parent_script_path,
    recommend_script_class,
    script_tool_path,
    segments,
    strip_game,
)
from rblx_mcp_server.results import ScriptDocument, ScriptWriteResult, script_revision
from rblx_mcp_server.session import Session

RUN_CONTEXTS = frozenset({"Legacy", "Server", "Client"})
_UNSET: Any = object()


class ScriptService:
    def __init__(self, session: Session) -> None:
        self.session = session

    def read(
        self,
        path: str,
        *,
        start: int | None = None,
        end: int | None = None,
        datamodel: str | None = None,
    ) -> ScriptDocument:
        target = script_tool_path(path)
        arguments: dict = {"target_file": target}
        if start is not None or end is not None:
            if start is None or end is None:
                raise EditError("Pass both start and end line numbers, or neither to read the whole script.")
            arguments.update(
                {
                    "should_read_entire_file": False,
                    "start_line_one_indexed": start,
                    "end_line_one_indexed_inclusive": end,
                }
            )
        chosen = datamodel or self._default_datamodel()
        result = self.session.call("script_read", arguments, datamodel=chosen)
        document = parse_script_read(target, result.text)
        if start is None:
            self.session.context.remember_script(target, document.source)
        return document

    def grep(self, query: str, *, literal: bool = True, datamodel: str | None = None) -> str:
        pattern = escape_luau_pattern(query) if literal else query
        chosen = datamodel or self._default_datamodel()
        result = self.session.call("script_grep", {"query": pattern}, datamodel=chosen)
        self.session.context.note("script_grep", "capped at 50 matches")
        return result.text

    def find(self, keywords: str, *, datamodel: str | None = None) -> str:
        """Fuzzy name search. ``keywords`` is comma-separated, not a wildcard."""
        chosen = datamodel or self._default_datamodel()
        result = self.session.call("script_search", {"keywords": keywords}, datamodel=chosen)
        return result.text

    def write(
        self,
        path: str,
        source: str,
        *,
        class_name: str | None = None,
        run_context: str | None = None,
        expected_revision: str | None = None,
        existing_source: Any = _UNSET,
        ensure_edit: bool = True,
    ) -> ScriptWriteResult:
        """Create a script or replace its whole source.

        ``class_name`` is required when the script does not exist, unless you
        pass ``"auto"`` and want the location rule from the scripting guide.
        ``run_context`` (``Legacy``, ``Server``, or ``Client``) sets
        ``Script.RunContext`` after creation/update when provided.
        ``expected_revision`` enforces optimistic locking against the live script.
        """
        if run_context is not None and run_context not in RUN_CONTEXTS:
            raise EditError(
                f"run_context must be one of {sorted(RUN_CONTEXTS)}, not {run_context!r}."
            )
        target = script_tool_path(path)
        source = source.replace("\r\n", "\n").replace("\r", "\n")
        if ensure_edit:
            self._ensure_edit_mode()
        existing = self._existing_source(target) if existing_source is _UNSET else existing_source
        if expected_revision is not None:
            if existing is None:
                raise EditError(f"expected_revision={expected_revision!r} requires {target} to exist.")
            actual_rev = script_revision(existing)
            if actual_rev != expected_revision:
                raise EditError(
                    f"Revision mismatch on {target}: expected {expected_revision!r}, got {actual_rev!r}. Read the script again."
                )
        warnings = lint_luau_source(source)
        rev = script_revision(source)
        if existing is None:
            self._ensure_parent_folders(target)
            chosen, note = _resolve_class(target, class_name)
            self.session.call(
                "multi_edit",
                {
                    "file_path": target,
                    "className": chosen,
                    "edits": [{"old_string": "", "new_string": source}],
                },
            )
            if run_context is not None:
                self._set_run_context(target, run_context)
            self.session.context.remember_script(target, source)
            return ScriptWriteResult(
                path=target,
                created=True,
                unchanged=False,
                class_name=chosen,
                note=note,
                diff=_compact_diff("", source, path=target),
                revision=rev,
                warnings=warnings,
            )
        if existing == source:
            if run_context is not None:
                self._set_run_context(target, run_context)
            return ScriptWriteResult(
                path=target,
                created=False,
                unchanged=True,
                class_name=class_name,
                note="source already matches",
                revision=rev,
                warnings=warnings,
            )
        self._replace_all(target, existing, source)
        if run_context is not None:
            self._set_run_context(target, run_context)
        self.session.context.remember_script(target, source)
        return ScriptWriteResult(
            path=target,
            created=False,
            unchanged=False,
            class_name=class_name,
            diff=_compact_diff(existing, source, path=target),
            revision=rev,
            warnings=warnings,
        )

    def replace(
        self,
        path: str,
        old: str,
        new: str,
        *,
        replace_all: bool = False,
        expected_revision: str | None = None,
    ) -> ScriptWriteResult:
        """Replace an exact snippet. Refuses an ambiguous match before calling Studio."""
        return self.multi_replace(
            path,
            [{"old": old, "new": new, "replace_all": replace_all}],
            expected_revision=expected_revision,
        )

    def multi_replace(
        self,
        path: str,
        edits: list[dict[str, Any]],
        *,
        expected_revision: str | None = None,
    ) -> ScriptWriteResult:
        """Apply one or more exact snippet replacements in a single atomic multi_edit call."""
        if not edits:
            raise EditError("edits must contain at least one replacement.")
        validated: list[tuple[str, str, bool]] = []
        for idx, edit in enumerate(edits, start=1):
            if not isinstance(edit, dict):
                raise EditError(f"edits[{idx}] must be an object with 'old' and 'new'.")
            old = edit.get("old")
            new = edit.get("new")
            replace_all = bool(edit.get("replace_all", False))
            if not isinstance(old, str) or old == "":
                raise EditError("old text is empty. Use write() to create a script or replace the whole source.")
            if not isinstance(new, str):
                raise EditError(f"edits[{idx}].new must be a string.")
            if old == new:
                raise EditError("old and new text are the same, so multi_edit would reject the edit.")
            validated.append((old, new, replace_all))
        target = script_tool_path(path)
        self._ensure_edit_mode()
        document = self.read(target)
        if expected_revision is not None and document.revision != expected_revision:
            raise EditError(
                f"Revision mismatch on {target}: expected {expected_revision!r}, got {document.revision!r}. Read the script again."
            )
        payload_edits: list[dict[str, Any]] = []
        crlf_source: str | None = None
        for old, new, replace_all in validated:
            count = document.source.count(old)
            actual_old = old
            if count == 0:
                if crlf_source is None:
                    crlf_source = document.source.replace("\n", "\r\n")
                if old in crlf_source:
                    actual_old = old.replace("\n", "\r\n")
                    count = crlf_source.count(actual_old)
            if count == 0:
                raise EditError(
                    f"{old!r} was not found in {target}. Read the script and copy the snippet exactly, including whitespace."
                )
            if count > 1 and not replace_all:
                raise EditError(
                    f"{old!r} appears {count} times in {target}. Pass replace_all=True or include more surrounding lines."
                )
            payload_edits.append({"old_string": actual_old, "new_string": new, "replace_all": replace_all})
        self.session.call(
            "multi_edit",
            {"file_path": target, "edits": payload_edits},
        )
        updated = document.source
        for old, new, replace_all in validated:
            updated = updated.replace(old, new) if replace_all else updated.replace(old, new, 1)
        self.session.context.forget_script(target)
        return ScriptWriteResult(
            path=target,
            created=False,
            unchanged=False,
            class_name=None,
            diff=_compact_diff(document.source, updated, path=target),
            revision=script_revision(updated),
            warnings=lint_luau_source(updated),
        )

    def find_and_replace(
        self,
        query: str,
        replace_with: str,
        *,
        root: str = "game",
        literal: bool = True,
        dry_run: bool = True,
        limit: int = 50,
        undo_name: str | None = "RblxMCP Find and Replace",
    ) -> dict[str, Any]:
        """Preview or apply one replacement across matching scripts under ``root``."""
        from rblx_mcp_server.paths import tree_path
        from rblx_mcp_server.services.luau import LuauService

        if not dry_run:
            self._ensure_edit_mode()
        target_root = "game" if root in {"", "game"} else (tree_path(root) or root)
        code = bulk_replace_program(
            query,
            replace_with,
            root=target_root,
            literal=literal,
            dry_run=dry_run,
            limit=limit,
            undo_name=undo_name,
        )
        payload = LuauService(self.session).run_json(code, datamodel="Edit", allow_unyielding=True)
        if not isinstance(payload, dict) or payload.get("ok") is False:
            raise ToolFailed("execute_luau", str(payload.get("error") if isinstance(payload, dict) else payload))
        if not dry_run:
            for item in payload.get("scripts") or []:
                if isinstance(item, dict) and item.get("path"):
                    self.session.context.forget_script(str(item["path"]))
        return payload

    def _replace_all(self, target: str, existing: str, source: str) -> None:
        try:
            self.session.call(
                "multi_edit",
                {"file_path": target, "edits": [{"old_string": existing, "new_string": source}]},
            )
        except EditError:
            raise
        except Exception as exc:
            # A line-ending mismatch is the usual reason a full-file old_string misses.
            if "old_string" not in str(exc).lower() and "not found" not in str(exc).lower():
                raise
            crlf = existing.replace("\n", "\r\n")
            self.session.call(
                "multi_edit",
                {"file_path": target, "edits": [{"old_string": crlf, "new_string": source}]},
            )

    def _existing_source(self, target: str) -> str | None:
        try:
            return self.read(target).source
        except Exception as exc:
            text = str(exc).lower()
            missing = (
                "not found",
                "does not exist",
                "doesn't exist",
                "cannot find",
                "could not find",
                "couldn't find",
                "no script",
            )
            if any(phrase in text for phrase in missing):
                return None
            raise

    def _default_datamodel(self) -> str:
        state = self.session.refresh_state()
        if state.playing:
            return "Server"
        return "Edit"

    def _ensure_edit_mode(self) -> None:
        state = self.session.refresh_state(force=True)
        if state.playing or not state.can_edit_scripts:
            from rblx_mcp_server.services.playtest import PlaytestService

            PlaytestService(self.session).stop()

    def _ensure_parent_folders(self, target: str) -> None:
        parent = parent_script_path(target)
        parts = segments(parent)
        if len(parts) <= 1:
            return
        # The service itself must already exist. Create only the folders under it.
        code = ensure_folders(parts)
        from rblx_mcp_server.services.luau import LuauService

        LuauService(self.session).run(code, datamodel="Edit", allow_unyielding=True)

    def _set_run_context(self, target: str, run_context: str) -> None:
        code = f"""
{_HELPERS}
local inst = resolve({luau_string(strip_game(target))})
if inst == nil then
    error("Script not found for RunContext update: " .. {luau_string(target)})
end
if not inst:IsA("Script") then
    error("RunContext can only be set on a Script, not " .. inst.ClassName)
end
inst.RunContext = Enum.RunContext.{run_context}
return tostring(inst.RunContext)
""".strip()
        from rblx_mcp_server.services.luau import LuauService

        LuauService(self.session).run(code, datamodel="Edit", allow_unyielding=True)


def escape_luau_pattern(text: str) -> str:
    """Escape a literal so script_grep does not treat it as a Luau pattern."""
    magic = set("().%+-*?[]^$")
    return "".join(f"%{char}" if char in magic else char for char in text)


def _compact_diff(before: str, after: str, *, path: str, max_lines: int = 80) -> str:
    if before == after:
        return ""
    lines = list(
        difflib.unified_diff(
            before.splitlines(),
            after.splitlines(),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
            lineterm="",
            n=2,
        )
    )
    if len(lines) > max_lines:
        omitted = len(lines) - max_lines
        lines = lines[:max_lines] + [f"… ({omitted} more diff line(s))"]
    return "\n".join(lines)


def _resolve_class(path: str, class_name: str | None) -> tuple[str, str]:
    if class_name == "auto":
        chosen, reason = recommend_script_class(path)
        return chosen, reason
    if class_name is None:
        try:
            suggested, reason = recommend_script_class(path)
        except EditError:
            suggested, reason = "", "no location rule matched"
        hint = f" Suggested class_name={suggested!r} ({reason})." if suggested else ""
        raise EditError(f"Creating {path} requires class_name (Script, LocalScript, or ModuleScript).{hint} Pass class_name='auto' to accept the suggestion.")
    if class_name not in SCRIPT_CLASSES:
        raise EditError(f"class_name must be Script, LocalScript, or ModuleScript, not {class_name!r}.")
    return class_name, ""


