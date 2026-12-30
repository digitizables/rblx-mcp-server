"""Install, inspect, and uninstall the RblxMCP Companion Studio plugin."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

PLUGIN_FILENAME = "RblxMCPCompanion.server.lua"
DEFAULT_COMPANION_PORT = 58742


def default_plugins_dir() -> Path:
    """Return Roblox Studio's local Plugins directory for the active OS."""
    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA")
        base = Path(local_app_data) if local_app_data else Path.home() / "AppData" / "Local"
        return base / "Roblox" / "Plugins"
    if os.uname().sysname == "Darwin":
        return Path.home() / "Documents" / "Roblox" / "Plugins"
    return Path.home() / ".local" / "share" / "Roblox" / "Plugins"


def bundled_plugin_path() -> Path:
    return Path(__file__).resolve().with_name(PLUGIN_FILENAME)


def install_companion_plugin(
    target_dir: str | Path | None = None,
    *,
    port: int = DEFAULT_COMPANION_PORT,
) -> dict[str, Any]:
    """Install ``RblxMCPCompanion.server.lua`` into Roblox Studio's Plugins folder."""
    if port < 1 or port > 65535:
        raise ValueError("port must be between 1 and 65535")
    dest_dir = Path(target_dir) if target_dir is not None else default_plugins_dir()
    dest_dir.mkdir(parents=True, exist_ok=True)
    source_text = bundled_plugin_path().read_text(encoding="utf-8")
    if port != DEFAULT_COMPANION_PORT:
        source_text = source_text.replace(
            f"local DEFAULT_PORT = {DEFAULT_COMPANION_PORT}",
            f"local DEFAULT_PORT = {port}",
            1,
        )
    dest_file = dest_dir / PLUGIN_FILENAME
    dest_file.write_text(source_text, encoding="utf-8")
    return {
        "ok": True,
        "installed": True,
        "path": str(dest_file),
        "port": port,
    }


def uninstall_companion_plugin(target_dir: str | Path | None = None) -> dict[str, Any]:
    """Remove ``RblxMCPCompanion.server.lua`` from Roblox Studio's Plugins folder."""
    dest_dir = Path(target_dir) if target_dir is not None else default_plugins_dir()
    dest_file = dest_dir / PLUGIN_FILENAME
    removed = False
    if dest_file.is_file():
        dest_file.unlink()
        removed = True
    return {"ok": True, "removed": removed, "path": str(dest_file)}


def companion_plugin_status(target_dir: str | Path | None = None) -> dict[str, Any]:
    """Return install status for ``RblxMCPCompanion.server.lua``."""
    dest_dir = Path(target_dir) if target_dir is not None else default_plugins_dir()
    dest_file = dest_dir / PLUGIN_FILENAME
    return {
        "installed": dest_file.is_file(),
        "path": str(dest_file),
        "plugins_dir": str(dest_dir),
        "port": int(os.environ.get("RBLXMCP_COMPANION_PORT", DEFAULT_COMPANION_PORT)),
    }
