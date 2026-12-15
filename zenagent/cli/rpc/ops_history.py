"""RPC handlers for ``metrics``, ``rewind``, and ``restore`` (Wave 3 P0 wire surface).

Kept as a module-level dispatcher (like ``ops_git.py``) so ``RpcServer`` stays
within its WMC/line budget while exposing full read/control wire contracts for
run metrics, context rewind state/branches, and workspace snapshot restore.
"""

from __future__ import annotations

import asyncio

from zenagent.app.commands.rewind import list_branches
from zenagent.app.sessions.metrics import default_metrics_path, load_metrics_history

__all__ = ["dispatch_history_op"]


def _metrics_op(server, request: dict, request_id) -> dict:
    op = str(request.get("op") or "current").strip().lower()
    runtime = server.runtime
    if runtime is None:
        return {"type": "error", "id": request_id, "message": "metrics needs a runtime"}
    session = getattr(runtime, "_metrics", None)
    if op == "current":
        snapshot = (
            session.current_snapshot(getattr(server.agent, "termination", None))
            if session is not None
            else None
        )
        return {
            "type": "result",
            "id": request_id,
            "ok": True,
            "path": str(runtime.metrics_path) if runtime.metrics_path else None,
            "metrics": snapshot,
        }
    if op == "history":
        raw_limit = request.get("limit")
        limit = int(raw_limit) if isinstance(raw_limit, int) and raw_limit > 0 else 50
        path = runtime.metrics_path or default_metrics_path(runtime.root)
        rows = load_metrics_history(path, limit=limit)
        return {
            "type": "result",
            "id": request_id,
            "ok": True,
            "path": str(path),
            "runs": rows,
        }
    return {
        "type": "error",
        "id": request_id,
        "message": f"unknown metrics op: {op!r}",
    }


def _rewind_op(server, request: dict, request_id) -> dict:
    op = str(request.get("op") or "status").strip().lower()
    runtime = server.runtime
    if runtime is None:
        return {"type": "error", "id": request_id, "message": "rewind needs a runtime"}
    if op == "status":
        return {
            "type": "result",
            "id": request_id,
            "ok": True,
            "state": runtime.rewind.status(),
        }
    if op == "branches":
        return {
            "type": "result",
            "id": request_id,
            "ok": True,
            "branches": list_branches(runtime.session),
        }
    if op == "clear":
        if server.busy:
            return {
                "type": "error",
                "id": request_id,
                "message": "cannot clear checkpoint while the agent is working",
            }
        had = runtime.rewind.checkpoint_index is not None
        runtime.rewind.clear()
        return {
            "type": "result",
            "id": request_id,
            "ok": True,
            "cleared": had,
            "state": runtime.rewind.status(),
        }
    return {
        "type": "error",
        "id": request_id,
        "message": f"unknown rewind op: {op!r}",
    }


def _restore_op(server, request: dict, request_id) -> dict:
    op = str(request.get("op") or "list").strip().lower()
    runtime = server.runtime
    if runtime is None or runtime.journal is None:
        return {
            "type": "error",
            "id": request_id,
            "message": "restore journal is unavailable in this session",
        }
    if op == "list":
        raw_limit = request.get("limit")
        limit = int(raw_limit) if isinstance(raw_limit, int) and raw_limit > 0 else 10
        runs = runtime.journal.runs(limit=limit)
        return {
            "type": "result",
            "id": request_id,
            "ok": True,
            "runs": [
                {
                    "run": r.run,
                    "session": r.session,
                    "started": r.started,
                    "files": r.files,
                    "paths": list(r.paths),
                }
                for r in runs
            ],
        }
    if op == "apply":
        if server.busy:
            return {
                "type": "error",
                "id": request_id,
                "message": "cannot restore files while the agent is working",
            }
        target_run = request.get("run")
        if target_run is None:
            runs = runtime.journal.runs(limit=1)
            if not runs:
                return {
                    "type": "result",
                    "id": request_id,
                    "ok": True,
                    "restored": [],
                    "skipped": [],
                    "run": None,
                }
            run_id = runs[0].run
        else:
            run_id = str(target_run)
        report = runtime.journal.restore(run_id)
        return {
            "type": "result",
            "id": request_id,
            "ok": True,
            "run": report.run.run if report.run is not None else None,
            "restored": list(report.restored),
            "skipped": [
                {"path": path, "reason": reason} for path, reason in report.skipped
            ],
        }
    return {
        "type": "error",
        "id": request_id,
        "message": f"unknown restore op: {op!r}",
    }


async def dispatch_history_op(server, kind: str, request: dict, request_id) -> bool:
    if kind == "metrics":
        frame = await asyncio.to_thread(_metrics_op, server, request, request_id)
    elif kind == "rewind":
        frame = await asyncio.to_thread(_rewind_op, server, request, request_id)
    else:
        frame = await asyncio.to_thread(_restore_op, server, request, request_id)
    server._send(frame)
    return True
