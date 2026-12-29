# Plugins

Plugins sit beside `rblx-mcp-server`. The server stays a client for Studio's MCP server. A plugin depends on `rblx-mcp-server`, and the core server does not import plugins (unless the optional `plugins` MCP tool group is enabled).

```
plugins/host/    roblox-studio-plugin-host, and the roblox-plugins CLI
```

A plugin is a Python object with `manifest()` and `invoke()`. The host discovers it from a `plugin.json` folder or from the `rblx_mcp_server.plugins` entry point (legacy `roblox_studio.plugins` is also scanned), records an install under `%USERPROFILE%/.roblox-studio-plugins`, and opens Studio only when a command is about to edit the place and the caller has confirmed.

Programmatic use of a plugin is the primary path. The CLI is there for people and for agents that would rather shell out.

See `plugins/host/README.md` for the contract and `docs/plugins.md` for the short overview.
