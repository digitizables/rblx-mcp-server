"""Viewport and plugin GUI screenshots. Image bytes are written under the session artifacts folder."""

from __future__ import annotations

from typing import Any

from rblx_mcp_server.parsers import extract_json
from rblx_mcp_server.session import Session


class CaptureService:
    def __init__(self, session: Session) -> None:
        self.session = session

    def screenshot(
        self,
        *,
        capture_id: str | None = None,
        position: tuple[float, float, float] | None = None,
        look_at: tuple[float, float, float] | None = None,
        focus_path: str | None = None,
        angle: str = "isometric",
        distance_scale: float = 1.6,
        datamodel: str | None = None,
    ) -> list[str]:
        """Capture the viewport. Returns file paths, not base64.

        Pass ``position`` and ``look_at`` together, or ``focus_path`` to auto-frame
        an instance (Model, BasePart, or container of BaseParts). Leave all empty
        during a playtest to capture the live player camera.
        """
        from rblx_mcp_server.errors import EditError, ToolFailed

        if (position is None) ^ (look_at is None):
            raise EditError("Pass both camera position and look_at, or neither.")
        if focus_path and (position is not None or look_at is not None):
            raise EditError("Pass either focus_path or position/look_at, not both.")
        if focus_path is not None:
            from rblx_mcp_server.luau_gen import focus_camera_query
            from rblx_mcp_server.paths import tree_path
            from rblx_mcp_server.services.luau import LuauService

            target = tree_path(focus_path) or focus_path
            query_dm = datamodel
            if query_dm is None:
                state = self.session.refresh_state()
                query_dm = "Client" if state.playing else "Edit"
            payload = LuauService(self.session).run_json(
                focus_camera_query(target, angle=angle, distance_scale=distance_scale),
                datamodel=query_dm,
                allow_unyielding=True,
            )
            if not isinstance(payload, dict) or payload.get("ok") is not True:
                detail = payload.get("error") if isinstance(payload, dict) else payload
                raise ToolFailed("execute_luau", str(detail))
            pos = payload.get("position")
            look = payload.get("look_at")
            if not isinstance(pos, list) or len(pos) != 3 or not isinstance(look, list) or len(look) != 3:
                raise ToolFailed("execute_luau", f"Unexpected focus_camera_query payload: {payload}")
            position = (float(pos[0]), float(pos[1]), float(pos[2]))
            look_at = (float(look[0]), float(look[1]), float(look[2]))
        arguments: dict = {"capture_id": capture_id or self.session.context.next_capture_id()}
        if position is not None and look_at is not None:
            arguments["camera_position"] = list(position)
            arguments["look_at_position"] = list(look_at)
        result = self.session.call("screen_capture", arguments, datamodel=datamodel)
        return list(result.image_paths)

    def list_plugin_guis(self) -> Any:
        """List visible Studio plugin GUIs (widgets/windows) and their plugin_gui_id values."""
        result = self.session.call("list_plugin_guis", {})
        parsed = extract_json(result.text)
        return parsed if parsed is not None else result.text

    def plugin_gui(self, plugin_gui_id: str) -> list[str]:
        """Capture a screenshot of one visible plugin GUI by plugin_gui_id."""
        result = self.session.call("capture_plugin_gui", {"plugin_gui_id": plugin_gui_id})
        return list(result.image_paths)
