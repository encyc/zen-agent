"""``zen projects``: list known projects and delete machine-local project state.

Deleting a project moves only its saved transcripts under
``~/.zenagent/projects/<key>/sessions/`` into ``.trash/``; the source folder
on disk is never touched. Works without an API key.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

__all__ = ["build_parser", "main"]


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="zen projects",
        description="list projects or trash a project's saved session state",
    )
    subcommands = parser.add_subparsers(dest="action", required=True)

    list_parser = subcommands.add_parser("list", help="list known projects")
    list_parser.add_argument("--json", action="store_true", help="emit JSON")

    delete_parser = subcommands.add_parser(
        "delete",
        help="move a project's saved transcripts into .trash (source files untouched)",
    )
    delete_parser.add_argument("project", help="project directory path")
    delete_parser.add_argument(
        "--yes",
        action="store_true",
        help="confirm deleting the project's saved session transcripts",
    )
    return parser


def _project_rows() -> list[dict]:
    from zenagent import project

    root_dir = project.projects_root()
    if not root_dir.is_dir():
        return []
    rows: list[dict] = []
    for entry in sorted(root_dir.iterdir()):
        if not entry.is_dir():
            continue
        sessions_path = entry / "sessions"
        count = (
            len(list(sessions_path.glob("*.jsonl"))) if sessions_path.is_dir() else 0
        )
        root_str = (
            project.project_root_for_sessions_dir(sessions_path)
            if sessions_path.is_dir()
            else ""
        )
        rows.append(
            {
                "key": entry.name,
                "root": root_str,
                "sessions": count,
            }
        )
    return rows


def _list(as_json: bool) -> int:
    rows = _project_rows()
    if as_json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    if not rows:
        print("no saved projects")
        return 0
    for idx, row in enumerate(rows, start=1):
        label = row["root"] or row["key"]
        print(f"{idx:2d}. {label} · {row['sessions']} sessions · {row['key']}")
    return 0


def _delete(target: str, *, assume_yes: bool) -> int:
    from zenagent.app.projects import trash_project_sessions

    if not assume_yes:
        print(
            "zenagent: refusing to delete project sessions without --yes",
            file=sys.stderr,
        )
        return 2
    root = Path(target).expanduser().resolve()
    moved = trash_project_sessions(root)
    print(f"trashed {moved} session(s) for {root}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.action == "list":
        return _list(args.json)
    if args.action == "delete":
        return _delete(args.project, assume_yes=args.yes)
    return 2
