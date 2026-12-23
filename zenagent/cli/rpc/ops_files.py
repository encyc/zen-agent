"""fs_* / memory wire handlers (mixin of RpcServer)."""

from __future__ import annotations

import asyncio
from dataclasses import asdict
from pathlib import Path

from zenagent.agent.memory_store import MemoryStore
from zenagent.app.workspace import (
    list_directory,
    path_exists,
    read_file,
    workspace_files,
)
from zenagent.cli.rpc import protocol
from zenagent.cli.rpc.errors import failure_frame
from zenagent.project import find_project_root


def _fs_error(request_id, op: str, exc: BaseException, path: str) -> dict:
    """One sanitized fs error frame (I3): code + op/errno/basename only."""
    return failure_frame(
        request_id,
        code="fs_error",
        message=f"{op} failed",
        exc=exc,
        op=op,
        path=path,
    )


def _memory_target(request: dict, default: Path) -> Path:
    """The project a memory request names, or ``default`` (the server's root)."""
    raw = request.get("project")
    if isinstance(raw, str) and raw.strip():
        return find_project_root(raw.strip()).resolve()
    return default


class FilesOps:
    """Mixin: see server.py for the composed RpcServer."""

    async def _fs_request(self, request: dict, request_id, op: str) -> bool:
        try:
            req = protocol.FsPathRequest.from_payload(request)
        except protocol.WireError:
            # Same refusal shape as an OS error, so the client can localize
            # it (`fs_error`) instead of printing a one-off server string.
            self._send(
                _fs_error(request_id, op, ValueError("path must be a string"), "")
            )
            return True
        # `.get("path", "")` semantics: absent → "", JSON null → refused.
        path = req.path if req.path is not None else ""
        if path == "" and request.get("path", "") is None:
            path = None
        if not isinstance(path, str):
            self._send(
                _fs_error(request_id, op, ValueError("path must be a string"), "")
            )
            return True
        try:
            if op == "list":
                payload = await asyncio.to_thread(list_directory, self.cwd, path)
            elif op == "exists":
                payload = await asyncio.to_thread(path_exists, self.cwd, path)
            else:
                payload = {"file": await asyncio.to_thread(read_file, self.cwd, path)}
        except (OSError, ValueError) as exc:
            self._send(_fs_error(request_id, op, exc, path))
            return True
        self._send({"type": "result", "id": request_id, "ok": True, **payload})
        return True


    async def _fs_index(self, request_id) -> None:
        try:
            payload = await asyncio.to_thread(workspace_files, self.cwd)
        except (OSError, ValueError) as exc:
            self._send(_fs_error(request_id, "index", exc, ""))
            return
        self._send({"type": "result", "id": request_id, "ok": True, **payload})


    def _memory_request(self, request: dict, request_id) -> bool:
        """Project memory CRUD for the desktop panel, journaled like the TUI."""
        store = (
            self.runtime.memory_store
            if self.runtime is not None
            else MemoryStore(self.root)
        )
        op = request.get("op")
        if op == "list":
            self._send(
                {
                    "type": "result",
                    "id": request_id,
                    "ok": True,
                    "entries": [asdict(entry) for entry in store.list_entries()],
                }
            )
            return True
        if op == "create":
            title = request.get("title")
            body = request.get("body")
            if not isinstance(title, str) or not isinstance(body, str):
                self._send(
                    {
                        "type": "error",
                        "id": request_id,
                        "message": "memory create needs title and body",
                    }
                )
                return True
            entry = store.write_entry(
                title=title, body=body, source="ui", reason="ui add"
            )
            self._send(
                {"type": "result", "id": request_id, "ok": True, "entry": asdict(entry)}
            )
            return True
        if op == "update":
            entry_id = request.get("entry_id")
            title = request.get("title")
            body = request.get("body")
            if (
                not isinstance(entry_id, str)
                or not isinstance(title, str)
                or not isinstance(body, str)
            ):
                self._send(
                    {
                        "type": "error",
                        "id": request_id,
                        "message": "memory update needs entry_id, title and body",
                    }
                )
                return True
            entry = store.update_entry(
                entry_id, title=title, body=body, reason="ui edit"
            )
            if entry is None:
                self._send(
                    {
                        "type": "error",
                        "id": request_id,
                        "message": f"memory entry not found: {entry_id}",
                    }
                )
                return True
            self._send(
                {"type": "result", "id": request_id, "ok": True, "entry": asdict(entry)}
            )
            return True
        if op == "delete":
            entry_id = request.get("entry_id")
            if not isinstance(entry_id, str):
                self._send(
                    {"type": "error", "id": request_id, "message": "memory delete needs entry_id"}
                )
                return True
            deleted = store.delete_entry(entry_id, reason="ui delete")
            self._send(
                {"type": "result", "id": request_id, "ok": True, "deleted": deleted}
            )
            return True
        if op == "usage":
            # Machine-local, never part of the shared library: read-only fold
            # of the sidecar the agent's tool observer appends to.
            from zenagent.app.sessions.memory_usage import load_usage, memory_usage_path

            self._send(
                {
                    "type": "result",
                    "id": request_id,
                    "ok": True,
                    "usage": load_usage(memory_usage_path(self.root)),
                }
            )
            return True
        self._send(
            {
                "type": "error",
                "id": request_id,
                "message": f"unknown memory op: {op}",
            }
        )
        return True


    # -- the memory switch -------------------------------------------------

    def _memory_switch(self, request: dict, request_id, kind: str) -> None:
        """Read or flip one project's memory switch.

        ``project`` names the target (the settings page lists every project, and
        only the open one can answer from a live runtime); omitted means the
        server's own project. Writing re-resolves and reconciles the *open*
        runtime only when it is the project being changed — a switch flipped on
        a background project must not reshape the running agent.
        """
        from zenagent.app.runtime import memory_switch

        target = self._memory_target(request)
        if kind == "memory_set":
            enabled = request.get("enabled")
            if not isinstance(enabled, bool):
                self._send(
                    {
                        "type": "error",
                        "id": request_id,
                        "message": "memory_set needs a boolean enabled",
                    }
                )
                return
            try:
                memory_switch.set_project_enabled(target, enabled)
            except OSError as exc:
                self._send(
                    failure_frame(
                        request_id,
                        code="memory_failed",
                        message="could not save the memory switch",
                        exc=exc,
                        op="memory_set",
                    )
                )
                return
            runtime = self.runtime
            if runtime is not None and runtime.root.resolve() == target.resolve():
                runtime.memory_enabled = enabled
                runtime.memory_source = "pref"
                runtime.reconcile()
        self._send(
            {
                "type": "result",
                "id": request_id,
                "ok": True,
                **self._memory_payload(target),
            }
        )

    def _memory_target(self, request: dict) -> Path:
        """The project a memory request names, or this server's own root."""
        return _memory_target(request, self.root)

    def _memory_payload(self, target: Path) -> dict:
        """``{root, enabled, source, entries}`` for one project.

        The live runtime is the authority only for its own project; anything
        else is resolved the same way a boot would resolve it.
        """
        from zenagent.agent.memory_store import MemoryStore
        from zenagent.app.runtime import memory_switch

        runtime = self.runtime
        if runtime is not None and runtime.root.resolve() == target.resolve():
            store = runtime.memory_store or MemoryStore(target)
            return {
                "root": str(target),
                "enabled": runtime.memory_enabled,
                "source": runtime.memory_source,
                "entries": len(store.list_entries()),
            }
        return {"root": str(target), **memory_switch.describe(target)}
