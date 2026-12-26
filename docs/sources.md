# Sources

Read on 2026-11-23 while this layer was written. Page bodies change. `agent.docs.search` and `agent.docs.read` are how an agent checks a claim later.

## Read closely

| Page | Why it matters here |
| --- | --- |
| https://create.roblox.com/docs/studio/mcp | Tool list, stdio setup, path shapes, playtest and generation tools |
| https://create.roblox.com/docs/studio/mcp-open-cloud | Scopes, 401/403, upload folders, live data stores via `execute_luau` |
| https://create.roblox.com/docs/en-us/ai/coding-harness | Script Sync plus MCP, and the warning that the two writers can fight |
| https://create.roblox.com/docs/en-us/ai/accelerated-workflows | Where the MCP toggle lives, and what Assistant is for |
| https://create.roblox.com/docs/en-us/assistant/mcp | Assistant's own MCP page and bring-your-own-key. Dated 2026-11-14 in the hub |
| https://create.roblox.com/docs/projects/data-model | Services, the place tree, replication at a high level |
| https://create.roblox.com/docs/projects/client-server | Server authority, StreamingEnabled, playtest latency defaulting to none |
| https://create.roblox.com/docs/scripting/locations | Which container gets a Script, LocalScript, or ModuleScript, and RunContext |
| https://create.roblox.com/docs/studio/testing-modes | Solo Test versus Test Here, Team Test, and StudioTestService (up to 8 clients, plugin-side) |
| https://create.roblox.com/docs/projects/teleport | `TeleportAsync` works in Studio Test, Team Test, and MCP playtest inside one experience. `Teleport` does not |
| https://create.roblox.com/docs/llms.txt | Hub index and the agent instructions (search, append `.md`, read `latest-features.json`, do not pull `llms-full.txt`) |

`llms.txt` was read from the top, including those agent instructions and the start of the index. It was not inlined. The hub is about 2,400 pages. Treating the index as "read" would be false.

## Checked through search snippets, not a full page pass

Assistant guide, build-with-assistant, StudioTestService, and the DevForum posts that announced MCP tool batches. Snippets were used to confirm names (multi-client testing is plugin-only, subagent types, skill names). Before relying on one of those details in a live place, open the page with `agent.docs.read`.

## Live schema refresh (2026-12-26)

On 2026-12-26 the catalog and service wrappers were audited against all 49 live Studio MCP tool schemas (including `get_best_practices`, `get_permissions`, `request_permission_change`, `list_place`, `open_place`, `close_place`, `list_plugin_guis`, `capture_plugin_gui`, `generate_animation` requiring `datamodel_type="Edit"`, `generate_avatar`, `user_keyboard_input`/`user_mouse_input` supporting `Edit` + `plugin_gui_id`, `async=true` on `generate_scene`/`generate_texture`/`generate_avatar`/`auto_setup_avatar`, `open_cloud_invoke` `bodyEncoding="multipart"` and WAF 403 error code `9009`, `search_asset` `minPriceCents`/`maxPriceCents`/`priceFilter`, `http_get` `return_full`, and the renamed `list_roblox_skills` / `get_roblox_skill`). Legacy skill tool names remain mapped in `TOOL_ALIASES`.

DevForum updates reviewed on 2026-12-26 also covered Headless Roblox Studio MCP (Early Access, `--headless`), expanded legacy Open Cloud scopes (e.g., badges) with live MCP permission updates, and the built-in `rbx-ugc-validation` skill.

The launcher observed on Windows was `%LOCALAPPDATA%\Roblox\mcp.bat` (`StudioMCP.exe`). On macOS, Studio ships `/Applications/RobloxStudio.app/Contents/MacOS/StudioMCP`. Both speak newline-delimited JSON. `Content-Length` framing is still accepted.

Play-mode wording (`Current Studio Mode: Play`, `Available DataModels: Client, Server`) is inferred from the Edit-mode bullet layout. If `doctor` prints a state line this parser does not understand, it raises `StateParseError` and keeps the raw text. Update `parse_studio_state` from that text.
