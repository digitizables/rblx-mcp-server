"""Command line for RblxMCP (rblx-mcp-server)."""

from __future__ import annotations

import argparse
import json
import os
import sys

from rblx_mcp_server import __version__
from rblx_mcp_server.catalog import static_tools
from rblx_mcp_server.results import plain
from rblx_mcp_server.workflows import recommended_steps


def main(argv: list[str] | None = None) -> int:
    try:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass
    parser = argparse.ArgumentParser(
        prog="rblx-mcp-server",
        description="RblxMCP: enhanced MCP server and Python toolkit for Roblox Studio",
    )
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command")
    sub.add_parser("catalog", help="Print the static tool catalog. Does not connect.")
    sub.add_parser("steps", help="Print the recommended agent loop. Does not connect.")
    doctor = sub.add_parser("doctor", help="Connect, list tools and studios, print state. Read-only.")
    doctor.add_argument("--name", help="Select the Studio whose name contains this text")
    doctor.add_argument("--json", action="store_true", help="Print a JSON drift and status report.")
    doctor.add_argument(
        "--strict",
        action="store_true",
        help="Exit 1 if live tools/list drifts from the static catalog.",
    )
    tree = sub.add_parser("tree", help="Print a shallow tree of one service. Read-only.")
    tree.add_argument("--path", default="Workspace")
    tree.add_argument("--depth", type=int, default=2)
    tree.add_argument("--name", help="Select the Studio whose name contains this text")
    mcp = sub.add_parser("mcp", help="Serve RblxMCP's tools as an MCP server on stdio.")
    mcp.add_argument(
        "--tools",
        default=os.environ.get("RBLXMCP_TOOLS", "core"),
        help=(
            "Comma-separated tool groups: core, cloud, assets, input, places, plugins, "
            "diagnostics, simulation, serialization, companion, or all (default: core)."
        ),
    )
    mcp.add_argument("--studio-name", help="Auto-select the Studio whose name contains this text.")
    mcp.add_argument("--read-only", action="store_true", help="Expose and permit read-only tools only.")
    mcp.add_argument("--compact", action="store_true", help="Omit duplicate structuredContent and compact JSON text.")
    mcp.add_argument(
        "--defer-tools",
        action="store_true",
        help="Advertise essential tools plus load_tool for progressive schema loading.",
    )
    comp = sub.add_parser(
        "companion",
        help="Manage the optional RblxMCP Companion Studio plugin (breakpoints, profilers, multiplayer).",
    )
    comp.add_argument("action", choices=("install", "uninstall", "status"), help="Plugin management action.")
    comp.add_argument("--dir", dest="plugins_dir", help="Override Roblox Studio's Plugins directory.")
    comp.add_argument("--port", type=int, default=58742, help="Local HTTP bridge port (default: 58742).")
    comp.add_argument("--icon-asset-id", help="Optional Roblox asset ID for the Studio toolbar button icon.")
    setup = sub.add_parser("setup", help="Print MCP client configuration for a host (no Studio connection).")
    setup.add_argument(
        "host",
        choices=("claude-code", "grok-build", "antigravity", "codex"),
        help="Target MCP host.",
    )
    setup.add_argument("--tools", default="core", help="Tool groups to enable (default: core).")
    setup.add_argument("--read-only", action="store_true", help="Add --read-only to the MCP server args.")
    setup.add_argument("--compact", action="store_true", help="Add --compact to the MCP server args.")
    setup.add_argument("--defer-tools", action="store_true", help="Add --defer-tools to the MCP server args.")
    headless = sub.add_parser("headless", help="Launch Roblox Studio in headless mode (Early Access).")
    headless_target = headless.add_mutually_exclusive_group()
    headless_target.add_argument("--place-id", type=int, help="Roblox place ID to open.")
    headless_target.add_argument("--file", dest="file_path", help="Local .rbxl or .rbxlx file path to open.")
    args = parser.parse_args(argv)
    if args.command == "companion":
        from rblx_mcp_server.companion import (
            companion_plugin_status,
            install_companion_plugin,
            uninstall_companion_plugin,
        )

        if args.action == "install":
            out = install_companion_plugin(args.plugins_dir, port=args.port, icon_asset_id=args.icon_asset_id)
        elif args.action == "uninstall":
            out = uninstall_companion_plugin(args.plugins_dir)
        else:
            out = companion_plugin_status(args.plugins_dir)
        print(json.dumps(out, indent=2))
        return 0
    if args.command == "setup":
        print(_render_host_config(
            args.host,
            tools=args.tools,
            read_only=bool(args.read_only),
            compact=bool(args.compact),
            defer_tools=bool(args.defer_tools),
        ))
        return 0
    if args.command == "headless":
        from rblx_mcp_server.transport import headless_command, launch_headless

        cmd = headless_command(place_id=args.place_id, file_path=args.file_path)
        proc = launch_headless(place_id=args.place_id, file_path=args.file_path)
        print(json.dumps({"pid": proc.pid, "command": cmd}, indent=2))
        return 0
    if args.command == "mcp":
        if args.studio_name:
            os.environ["RBLXMCP_STUDIO_NAME"] = args.studio_name
        from rblx_mcp_server.mcp_server import main as serve_mcp

        return serve_mcp(
            groups=args.tools,
            read_only=bool(args.read_only),
            compact=bool(args.compact),
            defer_tools=bool(args.defer_tools),
        )
    if args.command in {None, "steps"}:
        print("\n".join(f"{index}. {step}" for index, step in enumerate(recommended_steps(), start=1)))
        return 0
    if args.command == "catalog":
        for spec in static_tools().values():
            mark = "docs-only" if spec.documented_only else spec.retry
            print(f"{spec.name:28} {spec.group:12} {mark:12} {spec.summary}")
        return 0
    from rblx_mcp_server.agent import RobloxStudio

    with RobloxStudio.connect(name_contains=args.name) as agent:
        if args.command == "doctor":
            return _doctor(agent, as_json=bool(args.json), strict=bool(args.strict))
        page = agent.datamodel.tree(args.path, max_depth=args.depth, head_limit=40)
        print(json.dumps(plain(page), indent=2))
        return 0


def _doctor(agent, *, as_json: bool = False, strict: bool = False) -> int:
    registry = agent.session.registry
    drift = registry.drift_report()
    missing = drift["missing_from_live"]
    extra = drift["unknown_to_overlay"]
    studios = agent.studios()
    state = agent.playtest.state()
    if as_json:
        payload = {
            "protocol": agent.session.client.protocol,
            "drift": drift,
            "studios": [plain(studio) for studio in studios],
            "state": plain(state),
        }
        print(json.dumps(payload, indent=2))
    else:
        print(f"protocol: {agent.session.client.protocol}")
        print(f"tools advertised: {drift['live_count']}")
        print("catalog tools missing from this Studio: " + (", ".join(missing) if missing else "(none)"))
        print("advertised tools with no overlay: " + (", ".join(extra) if extra else "(none)"))
        print("studios:")
        for studio in studios:
            cloud = "cloud" if studio.persisted_to_cloud else "local"
            place = studio.place_id or studio.file or ""
            print(f"  {studio.name}  id={studio.id}  mode={studio.mode}  {cloud}  {place}")
        print(f"state: mode={state.mode} available={','.join(state.available)} focused={state.focused}")
        print("doctor did not modify the place.")
    if strict and (missing or extra):
        return 1
    return 0


def _render_host_config(
    host: str,
    *,
    tools: str = "core",
    read_only: bool = False,
    compact: bool = False,
    defer_tools: bool = False,
) -> str:
    mcp_args = ["mcp", "--tools", tools]
    if read_only:
        mcp_args.append("--read-only")
    if compact:
        mcp_args.append("--compact")
    if defer_tools:
        mcp_args.append("--defer-tools")
    if host == "codex":
        arg_lines = ", ".join(json.dumps(item) for item in mcp_args)
        return (
            "[mcp_servers.rblxmcp]\n"
            'command = "rblx-mcp-server"\n'
            f"args = [{arg_lines}]\n"
        )
    server_entry = {"command": "rblx-mcp-server", "args": mcp_args}
    if host == "claude-code":
        return json.dumps({"mcpServers": {"rblxmcp": server_entry}}, indent=2)
    return json.dumps({"mcpServers": {"rblxmcp": server_entry}}, indent=2)


if __name__ == "__main__":
    raise SystemExit(main())
