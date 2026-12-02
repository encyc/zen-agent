"""fs_* / memory wire handlers (mixin of RpcServer)."""

from __future__ import annotations

import asyncio
from dataclasses import asdict

from zenagent.agent.memory_store import MemoryStore
from zenagent.app.workspace import (
    list_directory,
    path_exists,
    read_file,
    workspace_files,
)
from zenagent.cli.rpc import protocol
from zenagent.cli.rpc.errors import failure_frame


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


class FilesOps:
    """Mixin: see server.py for the composed RpcServer."""

    def _fs_request(self, request: dict, request_id, op: str) -> bool:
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
                payload = list_directory(self.cwd, path)
            elif op == "exists":
                payload = path_exists(self.cwd, path)
            else:
                payload = {"file": read_file(self.cwd, path)}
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
        """Read or flip this project's memory switch.

        The GUI toggles memory the way the TUI settings row does: write the
        local pref, then reconcile, so the live agent's tool list and system
        prompt follow in the same turn instead of at the next boot.
        """
        from zenagent.app import memory_switch

        runtime = self.runtime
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
            memory_switch.set_project_enabled(self.root, enabled)
            if runtime is not None:
                runtime.memory_enabled = enabled
                runtime.memory_source = "pref"
                runtime.reconcile()
        self._send(
            {"type": "result", "id": request_id, "ok": True, **self._memory_payload()}
        )

    def _memory_payload(self) -> dict:
        """``{enabled, source, entries}`` for the UI, with or without a runtime."""
        from zenagent.agent.memory_store import MemoryStore
        from zenagent.app import memory_switch

        runtime = self.runtime
        if runtime is None:
            return memory_switch.describe(
                self.root, config_value=None, source="default"
            )
        store = runtime.memory_store or MemoryStore(runtime.root)
        return {
            "enabled": runtime.memory_enabled,
            "source": runtime.memory_source,
            "entries": len(store.list_entries()),
        }
