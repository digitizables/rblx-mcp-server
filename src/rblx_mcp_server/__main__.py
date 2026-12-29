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
        help="Comma-separated tool groups: core, cloud, assets, input, places, plugins, or all (default: core).",
    )
    mcp.add_argument("--studio-name", help="Auto-select the Studio whose name contains this text.")
    headless = sub.add_parser("headless", help="Launch Roblox Studio in headless mode (Early Access).")
    headless_target = headless.add_mutually_exclusive_group()
    headless_target.add_argument("--place-id", type=int, help="Roblox place ID to open.")
    headless_target.add_argument("--file", dest="file_path", help="Local .rbxl or .rbxlx file path to open.")
    args = parser.parse_args(argv)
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

        return serve_mcp(groups=args.tools)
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


if __name__ == "__main__":
    raise SystemExit(main())
