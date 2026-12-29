"""Drive a running Roblox Studio session through its built-in MCP server."""

from __future__ import annotations

__version__ = "0.2.0"

__all__ = ["RobloxStudio", "__version__"]


def __getattr__(name: str):
    if name == "RobloxStudio":
        from rblx_mcp_server.agent import RobloxStudio

        return RobloxStudio
    raise AttributeError(f"module rblx_mcp_server has no attribute {name}")
