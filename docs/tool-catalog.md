# Tool catalog

The overlay in `src/rblx_mcp_server/catalog.py` is the source of truth for retry policy and datamodels. `python -m rblx_mcp_server catalog` prints it without connecting. Live `tools/list` can add tools. Those stay callable through `agent.call`.

`studio_id` is injected for every tool except `list_roblox_studios`. Datamodel is injected only when the tool accepts one (seeded from the overlay and synced from live `tools/list` schemas) and the play state makes the choice unambiguous.

## Session

| Tool | Wrapper | Policy |
| --- | --- | --- |
| `list_roblox_studios` | `agent.studios()` | read, no studio id |
| `get_studio_state` | `agent.playtest.state()` | read |
| `save_place` | `agent.save()` | mutation. Busy retried once inside `save`. Never publishes |
| `submit_feedback` | `agent.feedback()` | mutation. Never called automatically |
| `list_place` | `place_manage` (optional) | read. Start page only (call `close_place` first) |
| `open_place` | `place_manage` (optional) | mutation. Timeout 180s. Invalidates state cache |
| `close_place` | `place_manage` (optional) | mutation. Clears `studio_id` and state cache |
| `list_plugin_actions` | `agent.call` | read |
| `list_plugin_guis` | `capture.list_plugin_guis` | read. Visible plugin GUIs and `plugin_gui_id` values |
| `capture_plugin_gui` | `capture.plugin_gui` | read. Screenshot of one visible plugin GUI |
| `open_plugin` | `agent.call` | mutation. Pass all four ids from the list |

## Scripts

| Tool | Wrapper | Policy |
| --- | --- | --- |
| `script_read` | `agent.scripts.read` | read. Edit, Client, or Server. Defaults to Edit (or Server during play) |
| `multi_edit` | `write`, `replace` | mutation, Edit only. Whole batch is atomic |
| `script_search` | `agent.scripts.find` | read. Edit, Client, or Server. At most 10 fuzzy name hits. Not a wildcard |
| `script_grep` | `agent.scripts.grep` | read. Edit, Client, or Server. At most 50 hits. `literal=True` escapes Luau pattern characters |

## Data model and Luau

| Tool | Wrapper | Policy |
| --- | --- | --- |
| `search_game_tree` | `datamodel.tree`, `children`, `overview`, `walk` | read. Edit, Client, or Server |
| `inspect_instance` | `datamodel.inspect` | read. Edit, Client, or Server |
| `execute_luau` | `luau.run`, `luau.query`, `luau.run_structured`, `datamodel.apply`, `datamodel.query_scene`, `destroy`, `read_properties` | mutation, because it can change the place. Edit, Client, or Server. Timeout up to 900s |

## Play and capture

| Tool | Wrapper | Policy |
| --- | --- | --- |
| `start_stop_play` | `playtest.start`, `stop`, `run` | mutation. Solo play only. Interactive `steps`, `expect_contains`, `expect_absent`, Server/Client `probes` before stop, and `evidence_record` (`docs/evidence.md`) |
| `get_console_output` | `playtest.console`, `console_since_snapshot` | read. Full log. Diff it |
| `screen_capture` | `capture.screenshot` | read. Edit or Client (auto-selected from play state). Supports `focus_path` auto-framing. Timeout 90s. Base64 stored as a file |
| `video_capture` | `playtest.record` | mutation, Client only. Stop payload keeps `status`, `recording_id`, artifact paths, and `warnings` |
| `subagent` | `agent.call` only | mutation. No nesting. Do not use it as the playtest loop |

## Input (Client playtest, or Client/Edit with `plugin_gui_id`)

| Tool | Wrapper | Policy |
| --- | --- | --- |
| `character_navigation` | `agent.input.walk_to` | mutation. Client only. Speed 0.1–10 |
| `user_keyboard_input` | `agent.input.press`, `type_text` | mutation. Client or Edit (with `plugin_gui_id`) |
| `user_mouse_input` | `agent.input.click`, `move_to`, `scroll` | mutation. Client or Edit (with `plugin_gui_id`) |

## Assets

| Tool | Wrapper | Policy |
| --- | --- | --- |
| `search_asset` | `assets.search` | read. Price filters need the `creator_store` scope |
| `insert_asset` | `assets.insert` | mutation. Edit only. Pass name and type from the hit |
| `upload_image` | `agent.call` | mutation. HTTP URLs, not local files |
| `store_image` | `assets.store_image` | mutation. Local png or jpeg, 5 MB, returns an IMAGEID uri |
| `generate_mesh` | `assets.generate_mesh` | mutation. `async=true`, then `wait_job` |
| `generate_material` | `assets.generate_material` | mutation. Does not assign the variant onto a part |
| `generate_procedural_model` | `assets.generate_procedural_model` | mutation. Inserts the model. `wait` defaults to false |
| `generate_texture` | `assets.generate_texture` | mutation. Re-textures a MeshPart or Model in place. Supports `async=true` |
| `generate_scene` | `assets.generate_scene` | mutation. Supports `async=true` |
| `segment_mesh` | `assets.segment_mesh` | mutation. At most 5 parts. Keeps the source |
| `auto_setup_avatar` | `assets.auto_setup_avatar` | mutation. Often 3–5 minutes. Supports `async=true` |
| `wait_job_finished` | `assets.wait_job` | job poll. About 45s per call, so the helper loops |
| `generate_animation` | `assets.generate_animation` | mutation. Edit datamodel required. Timeout 300s |
| `generate_animation_from_video` | `assets.generate_animation_from_video` | mutation. Edit datamodel required. Timeout 300s |
| `generate_avatar` | `assets.generate_avatar` | mutation. Supports `async=true`. Timeout 420s |

## Docs, skills, cloud

| Tool | Wrapper | Policy |
| --- | --- | --- |
| `http_get` | `docs.read`, `docs.engine_class` | read. Allowlisted `.md` and `llms.txt` only. Supports `return_full=true` |
| `get_best_practices` | `docs.best_practices` | read. Current Roblox API guidance and replacements |
| `list_roblox_skills` | `skills.list` | read. Alias for legacy `list_skills` |
| `get_roblox_skill` | `skills.load`, `skills.ensure` | read. Alias for legacy `skill` |
| `create_skill` | `agent.call` | mutation. Name cannot start with `rbx-` |
| `edit_skill` | `agent.call` | mutation. Built-in `rbx-` skills are not editable |
| `get_permissions` | `cloud.get_permissions` | read. Assistant permissions for an experience |
| `request_permission_change` | `cloud.request_permission_change` | mutation. Prompts user in Studio to allow/deny Open Cloud scopes (`permission` or batch `changes`) or `http_domains` |
| `open_cloud_invoke` | `cloud.invoke` | mutation. Path only. High-risk calls need `allow_high_risk=True` |

`docs.search` and `docs.latest_features` do not use `http_get`. The search API and `latest-features.json` are fetched with `urllib` because Studio would reject those URLs.

## Adding a tool

```python
from rblx_mcp_server.catalog import ToolSpec

agent.session.registry.add_overlay(ToolSpec(
    name="example_tool",
    group="session",
    summary="One line.",
    datamodels=("Edit", "Client", "Server"),
    retry="read",  # or "mutation" or "job"
    mutates=False,
    timeout=120,
))
agent.call("example_tool", {})
```

Set `documented_only=True` on a tool you have only seen in the docs. The session then raises `ToolUnavailable` instead of sending a call the server will reject. Clear that flag, or omit it, once `doctor` shows the tool as advertised.
