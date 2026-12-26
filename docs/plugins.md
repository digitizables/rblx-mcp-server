# Plugins

`rbx-mcp-server` does not load plugins directly. `plugins/host` discovers plugins, stores their configuration, and opens Studio only for a confirmed place edit. A plugin depends on `rbx-mcp-server`; `rbx-mcp-server` does not import the host or any plugin (except optionally when the `plugins` MCP tool group is enabled).

Install the host from this repository:

```powershell
python -m pip install -e plugins/host
roblox-plugins list
```

A plugin uses the `manifest()` / `invoke()` contract. The host contract, CLI, and how a folder or entry point is discovered are documented in `plugins/host/README.md`.
