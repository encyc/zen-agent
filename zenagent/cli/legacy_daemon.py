"""``zen daemon``'s retirement: the scheduler now lives in the desktop app.

The v1 per-project daemons (launchd/systemd login services with KeepAlive)
run a scheduler loop this build no longer contains, so a surviving unit would
re-launch a process that does nothing, every few seconds, forever. The
farewell prints where scheduling went, removes any units still installed, and
migrates v1 definitions it finds — one honest goodbye, exit 0 either way.
"""

from __future__ import annotations

import time

__all__ = ["farewell"]


def farewell() -> int:
    from zenagent.app.automation_migrate import (
        legacy_units,
        migrate_v1,
        needs_migration,
        remove_legacy_units,
    )

    print("The scheduler now lives in the Zen desktop app; `zen daemon` is retired.")
    print("Tasks run on schedule only while the desktop app is open.")
    units = legacy_units()
    if units:
        removed = remove_legacy_units(units)
        if removed:
            print(
                f"Removed {len(removed)} leftover daemon unit(s): {', '.join(removed)}"
            )
    if needs_migration():
        tasks = migrate_v1(time.time())
        if tasks:
            print(f"Migrated {len(tasks)} v1 automation(s) to the new store.")
    return 0
