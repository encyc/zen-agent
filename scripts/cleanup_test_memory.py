#!/usr/bin/env python3
"""Purge ``source: test`` entries from a project's memory library.

The test suite used to write its fixtures into the developer's real
``.zenagent/memory/`` (``tests/test_app_commands.py`` built a store from
``runtime.root``).  Those entries — title ``旧``, body ``正文``, source
``test`` — crowded the prompt index until real notes fell out of it.  The
leak is fixed and a conftest guard now blocks it; this script removes the
litter that already accumulated.

Dry run by default; ``--apply`` deletes through ``MemoryStore.delete_entry``
so every removal lands in the journal like any other change.

    python3 scripts/cleanup_test_memory.py            # report
    python3 scripts/cleanup_test_memory.py --apply    # delete
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from zenagent.agent.memory_store import MemoryStore


def purge_test_entries(store: MemoryStore, *, dry_run: bool) -> list[str]:
    """Delete every entry whose frontmatter ``source`` is ``test``; return ids."""
    ids = [entry.id for entry in store.list_entries() if entry.source == "test"]
    if not dry_run:
        for entry_id in ids:
            store.delete_entry(entry_id, reason="memory hygiene: source=test junk")
    return ids


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--apply",
        action="store_true",
        help="delete the entries (default: report what would be deleted)",
    )
    parser.add_argument(
        "--root",
        default=str(Path(__file__).resolve().parents[1]),
        help="project root whose memory library to clean (default: this repo)",
    )
    args = parser.parse_args(argv)

    store = MemoryStore(Path(args.root))
    ids = purge_test_entries(store, dry_run=not args.apply)
    verb = "would delete" if not args.apply else "deleted"
    print(f"{verb} {len(ids)} source=test entries")
    for entry_id in ids:
        print(f"  {entry_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
