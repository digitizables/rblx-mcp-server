"""Viewport and plugin GUI screenshots. Image bytes are written under the session artifacts folder."""

from __future__ import annotations

from typing import Any

from rbx_mcp_server.parsers import extract_json
from rbx_mcp_server.session import Session


class CaptureService:
    def __init__(self, session: Session) -> None:
        self.session = session

    def screenshot(
        self,
        *,
        capture_id: str | None = None,
        position: tuple[float, float, float] | None = None,
        look_at: tuple[float, float, float] | None = None,
        datamodel: str | None = None,
    ) -> list[str]:
        """Capture the viewport. Returns file paths, not base64.

        Pass ``position`` and ``look_at`` together when you want a framed
        edit-time shot. Leave both empty during a playtest.
        """
        if (position is None) ^ (look_at is None):
            from rbx_mcp_server.errors import EditError

            raise EditError("Pass both camera position and look_at, or neither.")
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
