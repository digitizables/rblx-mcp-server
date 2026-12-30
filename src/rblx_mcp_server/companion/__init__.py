"""Optional Roblox Studio Companion plugin and HTTP bridge for plugin-only capabilities."""

from rblx_mcp_server.companion.bridge import CompanionBridge
from rblx_mcp_server.companion.installer import (
    DEFAULT_COMPANION_PORT,
    companion_plugin_status,
    default_plugins_dir,
    install_companion_plugin,
    uninstall_companion_plugin,
)

__all__ = [
    "CompanionBridge",
    "DEFAULT_COMPANION_PORT",
    "companion_plugin_status",
    "default_plugins_dir",
    "install_companion_plugin",
    "uninstall_companion_plugin",
]
