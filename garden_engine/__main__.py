"""Local-only deterministic world commands."""

import argparse
import json
import sqlite3
import sys
from pathlib import Path

from garden_eval.profiles import load_profiles

from .admin import AdminService
from .definitions import definition_from_files
from .store import WorldStore


def main():
    parser = argparse.ArgumentParser(description="Garden 本地存档与世界控制")
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--owner", default="local")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list")
    for name in ("create", "status", "lifecycle", "advance", "export", "restore", "routes"):
        cmd = commands.add_parser(name)
        cmd.add_argument("world")
        if name in {"lifecycle", "advance", "routes"}:
            cmd.add_argument("--version", type=int, required=True)
            cmd.add_argument("--event-id", required=True)
        if name == "create":
            cmd.add_argument("--mod", type=Path, required=True)
            cmd.add_argument("--card", type=Path, action="append", required=True)
            cmd.add_argument("--player", type=Path, required=True)
            cmd.add_argument("--style", type=Path)
            cmd.add_argument("--start")
        elif name == "lifecycle":
            cmd.add_argument("status", choices=("active", "sleeping", "archived"))
        elif name == "advance":
            cmd.add_argument("minutes", type=int)
        elif name in {"export", "restore"}:
            cmd.add_argument("path", type=Path)
        elif name == "routes":
            cmd.add_argument("--config", default="profiles.json")
            cmd.add_argument("--character")
            cmd.add_argument("--world-model")
            cmd.add_argument("--summary")
    args = parser.parse_args()
    profiles = load_profiles(args.config) if args.command == "routes" else None
    service = AdminService(WorldStore(args.db), args.owner, profiles)
    if args.command == "create":
        locked = definition_from_files(args.mod, args.card, args.player, args.style, args.start)
        result = service.create(args.world, locked)
    elif args.command == "list":
        result = service.list_worlds()
    elif args.command == "status":
        result = service.status(args.world)
    elif args.command == "lifecycle":
        result = service.lifecycle(args.world, args.event_id, args.version, args.status)
    elif args.command == "advance":
        result = service.advance(args.world, args.event_id, args.version, args.minutes)
    elif args.command == "routes":
        routes = {k: v for k, v in (("character", args.character), ("world", args.world_model),
                                    ("summary", args.summary)) if v is not None}
        result = service.assign_routes(args.world, args.event_id, args.version, routes)
    elif args.command == "restore":
        result = service.restore(args.world, args.path)
    else:
        result = service.export(args.world, args.path)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    try:
        sys.exit(main())
    except (ValueError, OSError, sqlite3.Error) as exc:
        print(f"Garden 存档操作已停 · {exc}", file=sys.stderr)
        sys.exit(2)
