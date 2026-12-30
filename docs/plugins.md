# Plugins

`rblx-mcp-server` does not load plugins directly. `plugins/host` discovers plugins, stores their configuration, and opens Studio only for a confirmed place edit. A plugin depends on `rblx-mcp-server`; `rblx-mcp-server` does not import the host or any plugin (except optionally when the `plugins` MCP tool group is enabled).

Install the host from this repository:

```powershell
python -m pip install -e plugins/host
roblox-plugins list
```

A plugin uses the `manifest()` / `invoke()` contract. The host contract, CLI, and how a folder or entry point is discovered are documented in `plugins/host/README.md`.

## Optional Studio Companion Plugin

For Roblox Studio APIs that require a Studio plugin inside every Edit/Server/Client peer (`ScriptDebuggerService` breakpoints, `ScriptProfilerService` CPU sampling, `LibMP` MicroProfiler `.gprx` captures, and `StudioTestService` multi-client playtests), install the pure-Luau Studio companion plugin and enable the `companion` tool group:

```powershell
rblx-mcp-server companion install
rblx-mcp-server mcp --tools core,companion
```

Remove it anytime with `rblx-mcp-server companion uninstall`.
