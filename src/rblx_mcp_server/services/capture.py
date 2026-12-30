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

    def device_matrix(
        self,
        devices: list[dict[str, str] | str],
        *,
        datamodel: str | None = None,
        restore: bool = True,
    ) -> list[dict[str, Any]]:
        """Capture viewport screenshots across up to 6 device presets/orientations."""
        from rblx_mcp_server.errors import EditError, ToolFailed
        from rblx_mcp_server.luau_gen import device_sim_program
        from rblx_mcp_server.services.luau import LuauService

        if not devices or len(devices) > 6:
            raise EditError("device_matrix requires 1 to 6 device entries.")
        luau = LuauService(self.session)
        target_dm = datamodel
        if target_dm is None:
            state = self.session.refresh_state()
            target_dm = "Client" if state.playing else "Edit"
        original: dict[str, Any] | None = None
        if restore:
            orig_payload = luau.run_json(device_sim_program("get"), datamodel=target_dm, allow_unyielding=True)
            if isinstance(orig_payload, dict) and orig_payload.get("ok"):
                original = orig_payload
        entries: list[dict[str, Any]] = []
        try:
            for item in devices:
                dev_id: str | None
                orientation: str | None
                if isinstance(item, str):
                    dev_id, orientation = item, None
                else:
                    dev_id = item.get("device_id")
                    orientation = item.get("orientation")
                set_res = luau.run_json(
                    device_sim_program("set", device_id=dev_id, orientation=orientation),
                    datamodel=target_dm,
                    allow_unyielding=True,
                )
                if not isinstance(set_res, dict) or set_res.get("ok") is False:
                    raise ToolFailed("execute_luau", str(set_res))
                paths = self.screenshot(datamodel=target_dm)
                entries.append({
                    "device_id": set_res.get("device_id") or dev_id,
                    "orientation": set_res.get("orientation") or orientation,
                    "resolution": set_res.get("resolution"),
                    "screenshots": paths,
                })
        finally:
            if restore and original is not None and original.get("device_id"):
                try:
                    luau.run_json(
                        device_sim_program(
                            "set",
                            device_id=str(original["device_id"]),
                            orientation=original.get("orientation"),
                        ),
                        datamodel=target_dm,
                        allow_unyielding=True,
                    )
                except Exception:  # noqa: BLE001, S110 — best-effort restore
                    pass
        return entries

    def storyboard(
        self,
        video_path: str,
        *,
        frames: int = 6,
        output_path: str | None = None,
    ) -> dict[str, Any]:
        """Extract an evenly spaced PNG storyboard contact sheet from a video file using ffmpeg."""
        import shutil
        import subprocess
        from pathlib import Path

        from rblx_mcp_server.errors import EditError, ToolFailed

        if frames < 2 or frames > 12:
            raise EditError("frames must be from 2 to 12")
        src = Path(video_path)
        if not src.is_file():
            raise EditError(f"Video file not found: {video_path}")
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            raise ToolFailed("storyboard", "ffmpeg was not found on PATH.")
        dest = Path(output_path) if output_path else src.with_suffix(".storyboard.png")
        dest.parent.mkdir(parents=True, exist_ok=True)
        cols = min(3, frames)
        rows = (frames + cols - 1) // cols
        vf = f"fps=2,scale=480:-1,tile={cols}x{rows}"
        proc = subprocess.run(
            [ffmpeg, "-y", "-i", str(src), "-frames:v", "1", "-vf", vf, str(dest)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0 or not dest.is_file():
            raise ToolFailed("storyboard", proc.stderr.strip() or "ffmpeg failed to render storyboard")
        return {"ok": True, "storyboard_path": str(dest), "frames": frames, "grid": f"{cols}x{rows}"}
