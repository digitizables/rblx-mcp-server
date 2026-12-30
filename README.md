<p align="center">
  <img alt="RblxMCP" src="assets/rblxmcp-logo.svg" height="68">
</p>
<p align="center">
  <img alt="Undo-Wrapped Edits" src="assets/tag-undo-wrapped.svg" height="28">
  <img alt="Probe-Verified Play" src="assets/tag-probe-verified.svg" height="28">
  <img alt="Spatial & Rojo Sync" src="assets/tag-spatial-rojo.svg" height="28">
  <img alt="Zero-Dep Stdlib" src="assets/tag-zero-dep.svg" height="28">
</p>

---

An enhanced MCP server and Python toolkit over the [Roblox Studio MCP server](https://create.roblox.com/docs/studio/mcp) that ships inside Studio. It gives AI agents a smaller, safer, higher-leverage interface to the open Studio window than raw MCP tools alone.

Use it two ways:

- **As an MCP server.** `rblx-mcp-server mcp` (or `rblxmcp mcp` / `python -m rblx_mcp_server mcp`) connects Claude Code, Grok Build, Antigravity, or any MCP host over stdio.
- **As a Python library.** `RobloxStudio.connect()` from `rblx_mcp_server`.

It launches Studio's own MCP binary (`mcp.bat` on Windows, `StudioMCP` on macOS) over stdio with zero runtime dependencies (Python standard library only). Other MCP clients can stay connected at the same time. It is not affiliated with Roblox Corporation.

## Why RblxMCP over raw Studio MCP?

- **Curated tool surface:** 20 core tools by default instead of dumping ~50 low-level schemas into your context window, with opt-in tool groups (`cloud`, `assets`, `diagnostics`, `simulation`, `serialization`, `companion`, `input`, `places`, `plugins`).
- **Spatial & UI inspection + auto-framed screenshots:** `scene_query` filters descendants by class/tag/name with 3D bounding boxes and GUI layout telemetry (`AbsolutePosition`, `AbsoluteSize`, `off_screen`), and `screenshot(focus_path=...)` auto-frames any Model or Part.
- **Studio undo waypoints + nested builds:** `apply_instances` (including nested `children` trees), `destroy`, and optional `luau` edits wrap changes in `ChangeHistoryService` recordings so each AI batch is one clean `Ctrl+Z` step.
- **Multi-window safe:** `studio_status` works even with 0 or 2+ Studio windows open, and `select_studio` switches between them cleanly.
- **Playtest evidence, steps + probes:** `playtest` plays, runs ordered runtime `steps` (`luau`, `walk_to`, `press`, `type_text`, `click`, `wait`, `screenshot`, `probe`), runs Server/Client Luau probes before stop deletes the runtime copies, captures screenshots as images, anchors scrolled Output logs, and returns an `rblx-mcp-server.evidence/1` JSON record.
- **Fast incremental Rojo sync:** `rojo_sync` diffs script sources in bulk, skips unchanged scripts without per-script RPCs, refuses to fight an active `rojo serve`, and supports `dry_run` and `prune`.
- **Up-to-date Roblox API guidance:** `roblox_guidance` unifies `get_best_practices`, `list_roblox_skills`/`get_roblox_skill` (with legacy aliases for older Studio builds), docs search/read, and `latest-features.json`.
- **Modern MCP protocol:** Supports `2025-11-25` (plus `2025-06-18`, `2025-03-26`, `2024-11-05`), full tool `annotations`, `structuredContent`, `notifications/progress`, MCP Resources, and Prompts.
- **Cross-platform:** Auto-detects Studio MCP on Windows and macOS, with `RBLXMCP_STUDIO_MCP_CMD` override for custom setups.

## Requirements

- Windows or macOS with Roblox Studio open and MCP enabled:
  Assistant → **…** → **Manage MCP Servers** → **Enable Studio as MCP server**.
- Python 3.11 or newer. Standard library only.
- Optional: [Rojo](https://rojo.space) on `PATH`, for `rojo_sync`.

## Setup

```powershell
git clone https://github.com/digitizables/rblx-mcp-server.git
cd rblx-mcp-server
python -m venv .venv
.\.venv\Scripts\Activate.ps1   # macOS/Linux: source .venv/bin/activate
python -m pip install -e . -e plugins/host
rblx-mcp-server doctor
```

Without installing, from the repository root:

```powershell
$env:PYTHONPATH = "src;plugins/host/src"   # macOS/Linux: PYTHONPATH=src:plugins/host/src
python -m rblx_mcp_server doctor
```

CLI commands:

| Command | What it does |
| --- | --- |
| `doctor [--json] [--strict]` | Connects and prints protocol, tool count, missing catalog tools, and unlisted live tools. Read-only. `--strict` exits `1` on drift. |
| `tree --path Workspace --depth 2` | Prints one shallow page of the tree. Read-only. |
| `catalog` | Prints the static tool catalog. Does not connect. |
| `steps` | Prints the recommended agent loop. Does not connect. |
| `mcp [--tools GROUPS] [--studio-name NAME] [--read-only] [--compact] [--defer-tools]` | Serves RblxMCP's tools, resources, and prompts over stdio. |
| `setup <host> [--tools GROUPS] [--read-only] [--compact] [--defer-tools]` | Prints ready-to-paste MCP client configuration for `claude-code`, `grok-build`, `antigravity`, or `codex`. |
| `companion <install\|uninstall\|status> [--dir PATH] [--port PORT] [--icon-asset-id ID]` | Installs, removes, or checks the optional `RblxMCP Companion.server.lua` Studio plugin. |
| `headless [--place-id ID \| --file PATH]` | Launches Headless Roblox Studio (`--headless`, Early Access) in the background. |

## Use it as an MCP server

For Claude Code:

```powershell
claude mcp add rblx-mcp -- rblx-mcp-server mcp
```

Any host using JSON config:

```json
{
  "mcpServers": {
    "rblx-mcp": {
      "command": "python",
      "args": ["-m", "rblx_mcp_server", "mcp"]
    }
  }
}
```

Enable optional tool groups with `--tools` (`--tools all` enables every group, or pass `RBLXMCP_TOOLS`):

```json
{
  "mcpServers": {
    "rblx-mcp": {
      "command": "python",
      "args": ["-m", "rblx_mcp_server", "mcp", "--tools", "core,cloud,assets,input,places,plugins"]
    }
  }
}
```

### Core tools (20)

| Tool | Purpose |
| --- | --- |
| `studio_status`, `select_studio` | List open Studio windows, play mode, tool coverage, and switch active window |
| `tree`, `inspect`, `scene_query` | Read the instance tree (`overview=true` for focus services), inspect properties, query descendants with 3D spatial bounds & GUI layout telemetry, or run `audit=true` / `snapshot` / `diff_snapshot` |
| `script_read`, `script_search` | Read scripts (line-numbered by default, or `return_json=true` for SHA-256 `revision`); fuzzy name find or source grep |
| `script_write`, `script_replace` | Write scripts (`run_context`, `expected_revision` optimistic lock, deprecated-API lint warnings) or patch single/multi-hunk/cross-script (`bulk=true`, `dry_run`) edits |
| `apply_instances`, `destroy` | Undo-wrapped, yielding instance creation/updates (properties, attributes, tags, nested `children`), optional `operation_id` idempotency, and safe delete |
| `luau` | Run Luau with main-thread yield-risk protection, optional `return_json`, `timeout` (up to 900s), and optional `undo_name` |
| `playtest`, `play`, `console`, `screenshot` | Playtest with interactive `steps` (including `wait_until`), `network_profile`, `device_matrix`, probes & evidence JSON, manual play toggle, anchored Output delta, auto-framed `focus_path` or raw viewport capture |
| `roblox_guidance` | `best_practices`, `list_skills`, `get_skill`, `docs_search`, `docs_read`, `latest_features` |
| `rojo_sync` | Incremental Rojo script sync (`project_file`, `dry_run`, `prune`, `force`) |
| `studio_call` | Raw escape hatch for any advertised Studio MCP tool |
| `context_brief` | Compact memory of cached scripts and recent calls |

### Optional tool groups

- **`cloud`**: `open_cloud` (`invoke` with optional `body_encoding="multipart"` and `files`, `get_permissions`, `request_permission_change` with single/batch `changes` and `http_domains`, plus typed `experience` and `monetization` helpers with `confirm=true` and `allow_high_risk` guards)
- **`assets`**: `asset_search` (live `priceFilter`/`minPriceCents`/`maxPriceCents`/group/tag/facet filters), `asset_preview` (unparented hierarchy & script/`PackageLink` risk scan), `asset_insert` (with `sanitize=true` script/`PackageLink` stripping), `asset_generate` (`material`, `mesh`, `procedural_model`, `texture`, `scene`, `avatar` async with `wait_job` polling, plus `animation` and `animation_from_video` in Edit mode)
- **`diagnostics`**: `memory_breakdown` (`Enum.DeveloperMemoryTag` per peer), `scene_analysis` (`SceneAnalysisService` cost breakdown), `spatial_audit` (floating unanchored parts, coincident/Z-fighting parts, empty `MeshPart`s, GUI issues), `place_diff` (`snapshot` / `diff`)
- **`simulation`**: `network_sim` (`NetworkSettings` delay, jitter, and packet-loss simulation), `device_sim` (`StudioDeviceSimulatorService` presets), `device_matrix` (up to 6 multi-resolution comparison screenshots with automatic restore)
- **`serialization`**: `export_rbxm` and `import_rbxm` (local file, HTTP(S) URL, or base64 `.rbxm` models via `SerializationService` + Studio undo)
- **`companion`**: `companion_status`, `breakpoints` (`ScriptDebuggerService` breakpoints & logpoints), `script_profiler` (`ScriptProfilerService` CPU hotspots on `server` or `client-*`), `micro_profiler` (`LibMP` `.gprx` capture when available or `RunService`/`Stats` frame-spike capture & analysis), and `multiplayer_playtest` (multi-client `StudioTestService` sessions + per-peer `eval`) — install once via `rblx-mcp-server companion install`
- **`input`**: `input_sim` (`press`, `type_text`, `click`, `move_to`, `scroll`, `walk_to`, `list_plugin_guis`, `capture_plugin_gui` — supports `plugin_gui_id` in Edit or Play mode)
- **`places`**: `place_manage` (`list`, `open`, `close`, `save`, `launch_headless` — `close`, `save`, and `launch_headless` require `confirm=true`)
- **`plugins`**: dynamically exposes installed `roblox_studio_plugin_host` plugins as `plugin_<id>_<command>`

### Token & safety flags

- `--read-only` (`RBLXMCP_READ_ONLY=1`): exposes and permits read-only tools only.
- `--compact` (`RBLXMCP_COMPACT=1`): omits duplicate `structuredContent` and compacts JSON text blocks.
- `--defer-tools` (`RBLXMCP_DEFER_TOOLS=1`): advertises essential tools plus `load_tool` for progressive schema loading (`notifications/tools/list_changed`).

### Resources & Prompts

- Resources: `studio://status`, `studio://context/brief`
- Prompts: `explore-place`, `change-and-verify`, `rojo-sync-and-test`

### Environment variables

| Variable | Purpose |
| --- | --- |
| `RBLXMCP_TOOLS` | Default tool groups for `mcp` (default: `core`) |
| `RBLXMCP_STUDIO_NAME` | Auto-select Studio whose name contains this text (legacy fallback: `ROBLOX_STUDIO_NAME`) |
| `RBLXMCP_ARTIFACTS` | Screenshot output folder (legacy fallback: `ROBLOX_STUDIO_ARTIFACTS`) |
| `RBLXMCP_STUDIO_MCP_CMD` | Custom Studio MCP launcher command |
| `RBLXMCP_STUDIO_BINARY` | Custom Roblox Studio executable path for `headless` launches |
| `RBLXMCP_COMPANION_PORT` | Localhost bridge port for `RblxMCP Companion` (default: `58742`) |
| `RBLXMCP_CONFIRM` | Set to `1` to allow mutating examples/plugin commands (legacy fallback: `ROBLOX_STUDIO_CONFIRM`) |
| `ROJO_PROJECT_DIR` | Default project directory for `rojo_sync` |

## Use it as a Python library

```python
from rblx_mcp_server import RobloxStudio

with RobloxStudio.connect(name_contains="Place1") as agent:
    result = agent.loop.change_and_verify(
        scripts=[{
            "path": "game.ServerScriptService.HelloAgent",
            "source": "print('hello from the agent')\n",
            "class_name": "auto",
        }],
        instances=[{
            "parent": "Workspace",
            "name": "AgentMarker",
            "class_name": "Part",
            "properties": {
                "Anchored": True,
                "Size": {"x": 4, "y": 1, "z": 4},
                "Color": {"r": 0.2, "g": 0.6, "b": 1.0},
            },
            "tags": ["AgentCreated"],
        }],
        seconds=3,
        expect_contains=["hello from the agent"],
    )
    print(result["evidence"]["schema"], result["evidence"]["passed"])
```

Runnable copies are in `examples/`. Examples `03`, `04`, and `05` refuse to run until `RBLXMCP_CONFIRM=1` (or `ROBLOX_STUDIO_CONFIRM=1`) is set. `RobloxStudio.connect()` defaults to `wait_seconds=8.0` so cold launches wait for Studio's ~3.5s IPC attach before raising `NoStudioError`.

## Errors and retries

- **Reads** retry on dropped pipes, timeouts, or 503/429 results (0.4s, 1.0s, 2.5s, reconnect).
- **Mutations** are never retried. A dropped pipe raises `AmbiguousOutcome`; read back before sending again.
- **Unlisted live tools** default to `retry="mutation", mutates=True` unless Studio's `tools/list` metadata explicitly sets `annotations.readOnlyHint: true`.
- **Tool aliases** transparently map legacy/current Studio tool names (e.g. `list_skills` ↔ `list_roblox_skills`, `skill` ↔ `get_roblox_skill`).

Key exceptions: `NoStudioError`, `AmbiguousStudioError`, `ModeError`, `ToolUnavailable`, `UnyieldingLuau`, `HighRiskRefused`, `NeedsUserAction`, `PermissionDenied`, `AmbiguousOutcome`.

## Plugins

`plugins/host` provides plugin discovery, config, and the `roblox-plugins` CLI. Plugins register via the `rblx_mcp_server.plugins` entry point group (legacy `roblox_studio.plugins` is also scanned) or a `plugins/*/plugin.json` folder. See [docs/plugins.md](docs/plugins.md), [plugins/host/README.md](plugins/host/README.md), and [RblxLoom](https://github.com/digitizables/rblx-loom) for a companion verification plugin.

### Studio Companion Plugin (Optional)

Core RblxMCP requires no Studio plugin. For Studio-plugin-only capabilities (`breakpoints`, `script_profiler`, `micro_profiler`, and `multiplayer_playtest` across `server` and `client-*` peers), install the bundled pure-Luau `RblxMCP Companion` plugin:

```powershell
rblx-mcp-server companion install
rblx-mcp-server mcp --tools core,companion
```

Restart Roblox Studio after installing (and allow `localhost` HTTP requests if Studio prompts). The **RblxMCP Companion** DockWidget in the **Plugins** tab shows live connection status, tool readiness, recent activity, and lets you configure the localhost `Bridge Port` (default `58742`). Remove it anytime with `rblx-mcp-server companion uninstall`.

## Tests

```powershell
$env:PYTHONPATH = "src;plugins/host/src"   # macOS/Linux: PYTHONPATH=src:plugins/host/src
python -m unittest discover -s tests -v
```

## Layout

```
assets/               RblxMCP brand logos, feature tags, and Studio plugin icon SVG
src/rblx_mcp_server/   MCP server, client, session, services, Rojo sync, companion, CLI
plugins/host/         plugin discovery, config, and roblox-plugins CLI
examples/             read-only and opt-in mutating samples
docs/                 architecture, playbook, tool catalog, limits, evidence, sources
tests/                framing, parsers, session, MCP server, companion, plugin host
.github/workflows/    CI on Windows and macOS (Python 3.11–3.13)
```

## License

[MIT](LICENSE). Not affiliated with, endorsed by, or sponsored by Roblox Corporation. Roblox, Roblox Studio, and Luau are trademarks of their owners.
