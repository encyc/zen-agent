"""Two-sided wire contract between ``zenagent/cli/rpc.py`` and the desktop.

The Python dispatcher is the authority; ``desktop/src/rpc/types.ts`` carries a
contract-tested ``REQUEST_KINDS`` list and the same ``PROTOCOL_VERSION``. These
tests go red the moment either side drifts — the failure the 2026-11-07
architecture review called "kept in sync by discipline and comments".
"""

import asyncio
import json
import re
import time
from pathlib import Path


def _rpc_source() -> str:
    """The whole wire package's source: contract greps span codec/server/ops."""
    pkg = Path(__file__).resolve().parents[1] / "zenagent" / "cli" / "rpc"
    return "\n".join(sorted(p.read_text() for p in pkg.glob("*.py")))


RPC_PATH = _rpc_source()  # a string now, not a path — same grep surface


def _wire_codes(prefix: str) -> set[str]:
    """Stable error codes the RPC source can send, in either spelling: a code
    literal inside a frame dict, or a keyword argument to the shared frame
    helpers (`error_frame`/`failure_frame`)."""
    pattern = rf"({prefix}[a-z_.]*)"
    return set(re.findall(rf'"code": "{pattern}"', RPC_PATH)) | set(
        re.findall(rf'code="{pattern}"', RPC_PATH)
    )
TS_PATH = (
    Path(__file__).resolve().parents[1] / "desktop" / "src" / "rpc" / "types.ts"
)
#: Event frames live in their own module (types.ts re-exports them), so the
#: literal scan has to span every `types*.ts` file.
TS_EVENT_TYPES_PATH = TS_PATH.parent / "types-events.ts"


def test_request_kinds_match_ts_contract_list():
    py = set(re.findall(r'\bkind == "([a-z_]+)"', RPC_PATH))
    for group in re.findall(r"\bif kind in \(([^)]+)\)", RPC_PATH):
        py.update(re.findall(r'"([a-z_]+)"', group))
    source = TS_PATH.read_text()
    match = re.search(r"export const REQUEST_KINDS = \[([^\]]*)\]", source, re.DOTALL)
    assert match, "desktop/src/rpc/types.ts lost REQUEST_KINDS"
    ts = set(re.findall(r"'([a-z_]+)'", match.group(1)))
    assert {"hello", "prefs", "set_pref"} <= py
    assert py == ts, f"drift: python-only={sorted(py - ts)} ts-only={sorted(ts - py)}"


def test_protocol_version_pinned_both_sides():
    assert "PROTOCOL_VERSION = 5" in RPC_PATH
    assert "PROTOCOL_VERSION = 5" in TS_PATH.read_text()


def _ok_stream():
    from zenagent.events import AssistantEvent
    from zenagent.types import AssistantMessage, TextContent, Usage

    async def stream(model, messages, tools, options):
        partial = AssistantMessage(
            content=[],
            provider="p",
            model="m",
            usage=Usage(),
            stop_reason="pending",
            timestamp=int(time.time()),
        )
        yield AssistantEvent(type="start", partial=partial)
        block = TextContent(text="")
        partial.content.append(block)
        block.text += "ok"
        yield AssistantEvent(type="text_delta", partial=partial, content_index=0, delta="ok")
        partial.stop_reason = "stop"
        yield AssistantEvent(type="done", partial=partial, reason="stop")

    return stream


async def test_hello_reports_protocol_version(runtime_factory):
    from zenagent.app.chat import ChatController
    from zenagent.app.commands.registry import AppServices, build_default_commands
    from zenagent.app.models import ModelManager
    from zenagent.app.sessions.manager import SessionManager
    from zenagent.cli.rpc import PROTOCOL_VERSION, RpcServer

    runtime = await runtime_factory(stream_fn=_ok_stream())
    chat = ChatController(runtime)
    services = AppServices(
        runtime=runtime,
        chat=chat,
        models=ModelManager(runtime),
        sessions=SessionManager(runtime),
    )
    writes: list[str] = []
    queue: list[str] = []

    async def read_line() -> str | None:
        await asyncio.sleep(0)
        return queue.pop(0) if queue else None

    server = RpcServer(
        runtime=runtime,
        read_line=read_line,
        write_line=writes.append,
        chat=chat,
        models=services.models,
        sessions=services.sessions,
        commands=build_default_commands(services),
    )
    assert await server._handle_line('{"type":"hello","id":"h1"}')
    assert json.loads(writes[0]) == {
        "type": "result",
        "id": "h1",
        "ok": True,
        "protocol_version": PROTOCOL_VERSION,
    }


def test_toolcallview_carries_a_kind_discriminator():
    """ToolCallView is the only transcript view without a ``kind``; the desktop
    dispatches on ``'kind' in view`` — a silent break waiting for a refactor."""
    views = (Path(__file__).resolve().parents[1] / "zenagent" / "app" / "views.py").read_text()
    assert 'kind: Literal["tool"]' in views


def test_view_kinds_agree_between_python_and_ts():
    views = (Path(__file__).resolve().parents[1] / "zenagent" / "app" / "views.py").read_text()
    ts = TS_PATH.read_text()
    first_union = re.search(r"kind: Literal\[([^\]]+)\]", views)
    assert first_union, "MessageView lost its kind union"
    py_kinds = set(re.findall(r'"([a-z_]+)"', first_union.group(1)))
    assert py_kinds == {"user", "assistant", "skill"}

    message_view = re.search(r"export interface MessageView \{[^}]+\}", ts)
    assert message_view, "types.ts lost MessageView"
    kind_line = re.search(r"kind: ([^\n]+)", message_view.group(0))
    assert kind_line
    ts_kinds = set(re.findall(r"'([a-z_]+)'", kind_line.group(1)))
    assert ts_kinds == py_kinds

    tool_view = re.search(r"export interface ToolCallView \{[^}]+\}", ts)
    assert tool_view and "kind: 'tool'" in tool_view.group(0)


def test_hello_result_shape_matches_ts():
    """The reviewer found hello answering without ``ok`` while TS required it —
    three sources, three shapes, every suite green. Pin the result frame. The
    TS mirror now lives in the generated wire.gen.ts (protocol.py is the
    source); types.ts re-exports it."""
    rpc = RPC_PATH
    ts = TS_PATH.read_text() + (TS_PATH.parent / "wire.gen.ts").read_text()
    hello = re.search(r'if kind == "hello":.*?return True', rpc, re.DOTALL)
    assert hello, "hello branch moved"
    assert '"ok": True' in hello.group(0), "hello result must carry ok like every result frame"
    hello_result = re.search(r"export interface HelloResult \{[^}]+\}", ts)
    assert hello_result
    for field in ("ok: true", "protocol_version: number"):
        assert field in hello_result.group(0)


def test_sanitized_error_codes_agree_both_sides():
    """I3: prompt/fs failures cross as codes; the desktop dictionary must
    carry a copy key for each, or the UI silently falls back to English."""
    py_codes = _wire_codes(r"(?:prompt|fs)")
    assert py_codes == {"prompt_failed", "fs_error"}
    errors_ts = (
        Path(__file__).resolve().parents[1] / "desktop" / "src" / "i18n" / "errors.ts"
    ).read_text()
    ts_keys = set(re.findall(r"'((?:prompt|fs)[a-z_]*)':", errors_ts))
    assert ts_codes_ok(py_codes, ts_keys)


def test_transcript_paging_fields_are_additive_and_camel_case():
    """I4: `limit`/`before` in, `hasMoreBefore`/`total` out; `after` in,
    `total` out. Optional on both sides, camelCase on the wire, version
    untouched."""
    rpc = RPC_PATH
    assert '"hasMoreBefore":' in rpc, "transcript result lost hasMoreBefore"
    assert '"total":' in rpc, "transcript result lost its absolute total"
    assert 'get("limit")' in rpc
    assert 'get("before")' in rpc
    assert 'get("after")' in rpc

    # The envelopes now live in the generated mirror (protocol.py is the
    # source); types.ts re-exports them.
    ts = TS_PATH.read_text() + (TS_PATH.parent / "wire.gen.ts").read_text()
    transcript = re.search(r"export interface TranscriptResult \{[^}]+\}", ts)
    assert transcript, "the TS mirror lost TranscriptResult"
    assert "hasMoreBefore?: boolean" in transcript.group(0)
    assert "total?: number" in transcript.group(0)

    subagent = re.search(r"export interface SubagentTranscriptResult \{[^}]+\}", ts)
    assert subagent, "the TS mirror lost SubagentTranscriptResult"
    assert "total?: number" in subagent.group(0)


def ts_codes_ok(py_codes: set[str], ts_keys: set[str]) -> bool:
    return py_codes <= set(ts_keys)


SERVER_FRAME_TYPES = {"result", "error", "event"}


def _backend_source() -> str:
    """The wire package: every server-initiated frame literal the desktop's
    ServerFrame union must cover."""
    return RPC_PATH


def test_server_frame_union_matches_backend_literals():
    src = TS_PATH.read_text() + TS_EVENT_TYPES_PATH.read_text()
    ts = set(re.findall(r"type:\s*'([a-z_]+)'", src))
    assert SERVER_FRAME_TYPES <= ts, f"TS union missing {sorted(SERVER_FRAME_TYPES - ts)}"
    backend = _backend_source()
    for lit in SERVER_FRAME_TYPES:
        assert f'"type": "{lit}"' in backend or f'type="{lit}"' in backend, (
            f"backend never emits {lit}"
        )


def test_approval_event_truncation_flag_matches_the_ts_contract():
    """``argsTruncated`` is optional on the wire but the names must agree:
    the desktop interface (types-events.ts) reads argsTruncated; a rename on
    the Python side would leave the marker dead with its local fixture green
    (final-review finding)."""
    from zenagent.app.approval_router import approval_event

    plain = approval_event("r1", "bash", "git status")
    assert "argsTruncated" not in plain

    flagged = approval_event("r2", "bash", "x" * 200, args_truncated=True)
    assert flagged["argsTruncated"] is True
    # The desktop contract's field name, pinned here as a string literal so a
    # Python-side rename fails this test instead of the GUI silently.
    assert "argsTruncated" in flagged


# -- git review ops ------------------------------------------------------------


async def _git_rpc_pair(runtime_factory, **runtime_kwargs):
    """A minimal RpcServer over a scripted runtime; returns (server, writes)."""
    from zenagent.app.chat import ChatController
    from zenagent.app.commands.registry import AppServices, build_default_commands
    from zenagent.app.models import ModelManager
    from zenagent.app.sessions.manager import SessionManager
    from zenagent.cli.rpc import RpcServer

    runtime = await runtime_factory(stream_fn=_ok_stream(), **runtime_kwargs)
    chat = ChatController(runtime)
    services = AppServices(
        runtime=runtime,
        chat=chat,
        models=ModelManager(runtime),
        sessions=SessionManager(runtime),
    )
    writes: list[str] = []

    async def read_line() -> str | None:
        await asyncio.sleep(0)
        return None

    server = RpcServer(
        runtime=runtime,
        read_line=read_line,
        write_line=writes.append,
        chat=chat,
        models=services.models,
        sessions=services.sessions,
        commands=build_default_commands(services),
    )
    return server, writes


async def test_git_changes_roundtrip(runtime_factory, tmp_path):
    from test_git_review import _git, make_repo, write

    repo = make_repo(tmp_path)
    write(repo / "b.txt", "x\n")
    _git(repo, "add", "b.txt")
    _git(repo, "commit", "-m", "base")
    write(repo / "b.txt", "x\ny\n")

    server, writes = await _git_rpc_pair(runtime_factory, root=repo)
    assert await server._handle_line('{"type":"git_changes","id":"g1"}')
    frame = json.loads(writes[-1])
    assert frame["type"] == "result" and frame["ok"] is True
    assert frame["changes"]["is_repo"] is True
    assert frame["changes"]["files"] == [
        {"path": "b.txt", "state": "unstaged", "plus": 1, "minus": 0}
    ]


async def test_git_diff_roundtrip(runtime_factory, tmp_path):
    from test_git_review import _git, make_repo, write

    repo = make_repo(tmp_path)
    write(repo / "b.txt", "x\n")
    _git(repo, "add", "b.txt")
    _git(repo, "commit", "-m", "base")
    write(repo / "new.txt", "a\n")

    server, writes = await _git_rpc_pair(runtime_factory, root=repo)
    assert await server._handle_line(
        '{"type":"git_diff","id":"g2","path":"new.txt","staged":false}'
    )
    frame = json.loads(writes[-1])
    assert frame["type"] == "result" and frame["ok"] is True
    assert "@@ -0,0 +1,1 @@" in frame["diff"]["text"]
    assert frame["diff"]["missing"] is False


async def test_git_diff_bad_path_is_a_plain_error(runtime_factory, tmp_path):
    server, writes = await _git_rpc_pair(runtime_factory, root=tmp_path)
    assert await server._handle_line(
        '{"type":"git_diff","id":"g3","path":123,"staged":false}'
    )
    frame = json.loads(writes[-1])
    assert frame["type"] == "error" and frame["id"] == "g3"
    assert "path" in frame["message"]


async def test_git_write_ops_roundtrip(runtime_factory, tmp_path):
    from test_git_review import _git, make_repo, write

    repo = make_repo(tmp_path)
    write(repo / "b.txt", "x\n")
    _git(repo, "add", "b.txt")
    _git(repo, "commit", "-m", "base")
    write(repo / "b.txt", "x\ny\n")
    write(repo / "scratch.txt", "tmp\n")

    server, writes = await _git_rpc_pair(runtime_factory, root=repo)

    # Stage & unstage
    assert await server._handle_line(
        json.dumps({"type": "git_stage", "id": "gw1", "path": "b.txt"})
    )
    assert json.loads(writes[-1]) == {"type": "result", "id": "gw1", "ok": True}

    assert await server._handle_line(
        json.dumps({"type": "git_unstage", "id": "gw2", "path": "b.txt"})
    )
    assert json.loads(writes[-1]) == {"type": "result", "id": "gw2", "ok": True}

    # Discard untracked
    assert await server._handle_line(
        json.dumps(
            {
                "type": "git_discard",
                "id": "gw3",
                "path": "scratch.txt",
                "untracked": True,
            }
        )
    )
    assert json.loads(writes[-1]) == {"type": "result", "id": "gw3", "ok": True}
    assert not (repo / "scratch.txt").exists()

    # Stage & commit
    assert await server._handle_line(
        json.dumps({"type": "git_stage", "id": "gw4", "path": "b.txt"})
    )
    assert await server._handle_line(
        json.dumps(
            {"type": "git_commit", "id": "gw5", "message": "chore: update b"}
        )
    )
    commit_frame = json.loads(writes[-1])
    assert commit_frame["type"] == "result" and commit_frame["ok"] is True
    assert commit_frame["subject"] == "chore: update b"
    assert commit_frame["hash"] != ""

    # Path traversal rejected with plain error frame
    assert await server._handle_line(
        json.dumps({"type": "git_stage", "id": "gw6", "path": "../evil.txt"})
    )
    err_frame = json.loads(writes[-1])
    assert err_frame["type"] == "error" and err_frame["id"] == "gw6"



async def test_git_changes_previews_a_linked_worktree(runtime_factory, tmp_path):
    from test_git_review import _git, make_repo, write

    repo = make_repo(tmp_path)
    write(repo / "base.txt", "base\n")
    _git(repo, "add", "base.txt")
    _git(repo, "commit", "-m", "base")
    linked = tmp_path / "linked"
    _git(repo, "worktree", "add", "-q", "-b", "feature", str(linked))
    write(linked / "feature.txt", "new\n")

    server, writes = await _git_rpc_pair(runtime_factory, root=repo)
    request = json.dumps(
        {"type": "git_changes", "id": "g7", "worktree": str(linked)}
    )
    assert await server._handle_line(request)
    frame = json.loads(writes[-1])
    assert frame["type"] == "result" and frame["ok"] is True
    assert frame["changes"]["branch"] == "feature"
    assert [(f["path"], f["state"]) for f in frame["changes"]["files"]] == [
        ("feature.txt", "untracked")
    ]


async def test_git_diff_previews_a_linked_worktree(runtime_factory, tmp_path):
    from test_git_review import _git, make_repo, write

    repo = make_repo(tmp_path)
    write(repo / "base.txt", "base\n")
    _git(repo, "add", "base.txt")
    _git(repo, "commit", "-m", "base")
    linked = tmp_path / "linked"
    _git(repo, "worktree", "add", "-q", "-b", "feature", str(linked))
    write(linked / "feature.txt", "new\n")

    server, writes = await _git_rpc_pair(runtime_factory, root=repo)
    request = json.dumps(
        {
            "type": "git_diff",
            "id": "g8",
            "path": "feature.txt",
            "staged": False,
            "worktree": str(linked),
        }
    )
    assert await server._handle_line(request)
    frame = json.loads(writes[-1])
    assert frame["type"] == "result" and frame["ok"] is True
    assert "@@ -0,0 +1,1 @@" in frame["diff"]["text"]


async def test_git_changes_rejects_a_foreign_worktree(runtime_factory, tmp_path):
    from test_git_review import make_repo

    repo = make_repo(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()

    server, writes = await _git_rpc_pair(runtime_factory, root=repo)
    request = json.dumps(
        {"type": "git_changes", "id": "g9", "worktree": str(outside)}
    )
    assert await server._handle_line(request)
    frame = json.loads(writes[-1])
    assert frame["type"] == "error" and frame["id"] == "g9"
    assert "worktree" in frame["message"]


async def test_git_ops_run_off_loop(runtime_factory, tmp_path, monkeypatch):
    """Refresh polls fire while a run is streaming; a synchronous shell-out
    would stall the loop — dispatch must go through ``asyncio.to_thread``."""
    import threading

    from zenagent.app import git_review

    seen: dict[str, threading.Thread] = {}

    def fake_changes(cwd):
        seen["thread"] = threading.current_thread()
        return {"is_repo": False, "branch": "", "files": [], "untracked_more": 0}

    monkeypatch.setattr(git_review, "changes", fake_changes)
    server, writes = await _git_rpc_pair(runtime_factory, root=tmp_path)
    assert await server._handle_line('{"type":"git_changes","id":"g4"}')
    assert json.loads(writes[-1])["ok"] is True
    assert "thread" in seen, "dispatch never reached git_review.changes"
    assert seen["thread"] is not threading.current_thread()


async def test_fs_and_worktree_ops_run_off_loop(runtime_factory, tmp_path, monkeypatch):
    """fs_list/fs_read/git_worktrees must not block the RPC event loop."""
    import threading

    from zenagent.cli.rpc import ops_files, ops_git

    seen: dict[str, threading.Thread] = {}
    main_thread = threading.current_thread()

    def fake_list(cwd, path):
        seen["fs_list"] = threading.current_thread()
        return {"path": "", "entries": [], "truncated": False}

    def fake_read(cwd, path):
        seen["fs_read"] = threading.current_thread()
        return {"path": path, "kind": "text", "size": 2, "text": "ok", "total_lines": 1, "truncated": False}

    def fake_worktrees(cwd):
        seen["git_worktrees"] = threading.current_thread()
        return {"is_repo": False, "main": str(cwd), "worktrees": []}

    monkeypatch.setattr(ops_files, "list_directory", fake_list)
    monkeypatch.setattr(ops_files, "read_file", fake_read)
    monkeypatch.setattr(ops_git, "worktree_overview", fake_worktrees)

    server, writes = await _git_rpc_pair(runtime_factory, root=tmp_path)
    assert await server._handle_line('{"type":"fs_list","id":"f1","path":""}')
    assert json.loads(writes[-1])["ok"] is True
    assert await server._handle_line('{"type":"fs_read","id":"f2","path":"a.txt"}')
    assert json.loads(writes[-1])["ok"] is True
    assert await server._handle_line('{"type":"git_worktrees","id":"w1"}')
    assert json.loads(writes[-1])["ok"] is True

    for op in ("fs_list", "fs_read", "git_worktrees"):
        assert seen[op] is not main_thread, op


async def test_git_log_roundtrip(runtime_factory, tmp_path):
    from test_git_review import _history_repo

    repo = _history_repo(tmp_path)
    server, writes = await _git_rpc_pair(runtime_factory, root=repo)
    assert await server._handle_line('{"type":"git_log","id":"g5","limit":2,"skip":0}')
    frame = json.loads(writes[-1])
    assert frame["type"] == "result" and frame["ok"] is True
    commits = frame["log"]["commits"]
    assert [c["subject"] for c in commits] == ["merge side", "c2"]
    assert len(commits[0]["parents"]) == 2


async def test_git_show_roundtrip(runtime_factory, tmp_path):
    from test_git_review import _history_repo

    repo = _history_repo(tmp_path)
    server, writes = await _git_rpc_pair(runtime_factory, root=repo)
    assert await server._handle_line('{"type":"git_show","id":"g6","commit":"HEAD"}')
    frame = json.loads(writes[-1])
    assert frame["type"] == "result" and frame["ok"] is True
    assert frame["show"]["subject"] == "merge side"
    assert [f["path"] for f in frame["show"]["files"]] == ["b.txt"]


async def test_git_show_bad_commit_is_a_plain_error(runtime_factory, tmp_path):
    server, writes = await _git_rpc_pair(runtime_factory, root=tmp_path)
    assert await server._handle_line(
        '{"type":"git_show","id":"g7","commit":"not-a-hash"}'
    )
    frame = json.loads(writes[-1])
    assert frame["type"] == "error" and frame["id"] == "g7"
    assert "commit" in frame["message"]


def _registry_shape(name: str) -> dict[str, set[str]]:
    """(required, optional) field-name sets of a protocol.py shape."""
    from zenagent.cli.rpc import protocol

    fields = protocol.SHAPES[name]["fields"]
    required = {key for key, field in fields.items() if not field.optional}
    optional = {key for key, field in fields.items() if field.optional}
    return {"required": required, "optional": optional}


def _ts_interface(name: str) -> dict[str, set[str]]:
    """(required, optional) field names of a types.ts interface, via regex —
    the same grep surface the contract tests already use."""
    source = TS_PATH.read_text()
    match = re.search(rf"export interface {name} \{{(.*?)\n\}}", source, re.DOTALL)
    assert match, f"types.ts lost interface {name}"
    body = match.group(1)
    fields = set(re.findall(r"^\s{2}(\w+)[?|:]", body, re.MULTILINE))
    optional = set(re.findall(r"^\s{2}(\w+)\?:", body, re.MULTILINE))
    return {"required": fields - optional, "optional": optional}


def test_frontend_refined_view_shapes_stay_aligned():
    """The transcript row views and notices keep handwritten TS mirrors with
    frontend optionality refinements (older servers omit keys); the registry
    declares the current server's wire truth. The two must never drift in
    FIELD NAMES — optionality may differ, names may not."""
    for shape, ts_name in (
        ("MessageView", "MessageView"),
        ("ToolCallView", "ToolCallView"),
        ("DividerView", "DividerView"),
        ("TranscriptNotice", "TranscriptNotice"),
    ):
        reg = _registry_shape(shape)["required"] | _registry_shape(shape)["optional"]
        ts = _ts_interface(ts_name)["required"] | _ts_interface(ts_name)["optional"]
        assert reg == ts, f"{shape}: registry={sorted(reg)} ts={sorted(ts)}"


def test_session_summary_carries_archive_fields_and_the_archive_op():
    ts = TS_PATH.read_text() + (TS_PATH.parent / "wire.gen.ts").read_text()
    summary = re.search(r"export interface SessionSummary \{[^}]+\}", ts)
    assert summary, "wire.gen.ts lost SessionSummary"
    for field in ("archived: boolean", "archived_at: number"):
        assert field in summary.group(0)
    assert "export interface SessionArchiveRequest" in ts
    assert "archived: boolean" in ts


def test_rpc_cli_starts_without_api_key_and_heals_after_secrets_set(
    tmp_path, monkeypatch, app_env, capsys
):
    """Desktop sidecar must boot even without an API key so Settings can save one."""
    import io

    from zenagent import settings
    from zenagent.cli.rpc import cli as rpc_cli

    for env_name in ("DEEPSEEK_API_KEY", "ZAI_CODING_CN_API_KEY", "OPENCODE_API_KEY"):
        monkeypatch.delenv(env_name, raising=False)
    monkeypatch.setenv("ZENAGENT_SETTINGS_PATH", str(tmp_path / "settings.json"))
    settings.clear_cache()

    project_dir = tmp_path / "proj"
    project_dir.mkdir()
    script = "\n".join(
        [
            json.dumps({"type": "hello", "id": "h1"}),
            json.dumps({"type": "status", "id": "s1"}),
            json.dumps(
                {
                    "type": "secrets",
                    "op": "set",
                    "id": "k1",
                    "name": "DEEPSEEK_API_KEY",
                    "value": "sk-from-desktop",
                }
            ),
            json.dumps({"type": "status", "id": "s2"}),
            json.dumps({"type": "shutdown", "id": "q1"}),
        ]
    ) + "\n"
    monkeypatch.setattr("sys.stdin", io.StringIO(script))

    code = rpc_cli.main(
        ["--no-mcp", "--no-skills", "--no-templates", "--cwd", str(project_dir)]
    )
    assert code == 0

    frames = [
        json.loads(line)
        for line in capsys.readouterr().out.splitlines()
        if line.strip()
    ]
    by_id = {f.get("id"): f for f in frames if isinstance(f, dict) and "id" in f}
    assert by_id["h1"]["ok"] is True
    assert isinstance(by_id["h1"]["protocol_version"], int)
    assert "DEEPSEEK_API_KEY" in by_id["s1"].get("last_error", "")
    assert by_id["k1"]["ok"] is True
    assert by_id["s2"].get("last_error", "") == ""
    assert settings.get_api_key("DEEPSEEK_API_KEY") == "sk-from-desktop"


def test_prefs_roundtrips_keep_awake(tmp_path, monkeypatch):
    from zenagent import settings
    from zenagent.cli.rpc.ops_config import _handle_prefs

    monkeypatch.setenv("ZENAGENT_SETTINGS_PATH", str(tmp_path / "settings.json"))
    settings.clear_cache()

    initial = _handle_prefs({"type": "prefs"}, "p1")
    assert initial["ok"] is True
    assert initial["prefs"]["keep_awake"] is True
    assert initial["prefs"]["goal_pause_on_session_switch"] is False

    updated = _handle_prefs(
        {"type": "set_pref", "name": "keep_awake", "value": False}, "p2"
    )
    assert updated["type"] == "result"
    assert updated["ok"] is True
    assert updated["prefs"]["keep_awake"] is False
    assert settings.get_pref("keep_awake", True) is False


def test_ops_runs_root_uses_active_property(tmp_path):
    from types import SimpleNamespace

    from zenagent.cli.rpc.ops_runs import RunsOps

    default_dir = tmp_path / "default"
    active_dir = tmp_path / "active"
    default_dir.mkdir()
    active_dir.mkdir()

    class _FakeHost(RunsOps):
        def __init__(self):
            self._options = SimpleNamespace(root=default_dir)
            self._slot = SimpleNamespace(server=SimpleNamespace(project=str(active_dir)))

        @property
        def active(self):
            return self._slot

    host = _FakeHost()
    assert host._runs_root({}) == active_dir.resolve()


async def test_rpc_slash_model_command_clears_missing_key_banner(
    runtime_factory, monkeypatch
):
    from zenagent.app.chat import ChatController
    from zenagent.app.commands.registry import AppServices, build_default_commands
    from zenagent.app.models import ModelManager
    from zenagent.app.sessions.manager import SessionManager
    from zenagent.cli.rpc import RpcServer

    runtime = await runtime_factory(stream_fn=_ok_stream())
    chat = ChatController(runtime)
    services = AppServices(
        runtime=runtime,
        chat=chat,
        models=ModelManager(runtime),
        sessions=SessionManager(runtime),
    )
    writes: list[str] = []

    async def read_line() -> str | None:
        return None

    server = RpcServer(
        runtime=runtime,
        read_line=read_line,
        write_line=writes.append,
        chat=chat,
        models=services.models,
        sessions=services.sessions,
        commands=build_default_commands(services),
    )
    runtime.missing_api_key = "MISSING_KEY"
    chat.set_last_error("missing API key")
    target_ref = f"{runtime.model.provider}/{runtime.model.id}"
    monkeypatch.setattr(
        services.models,
        "switch",
        lambda ref: type("R", (), {"ok": True, "reason": ""})(),
    )
    await server._handle_line(
        json.dumps({"type": "command", "id": "c1", "name": "model", "argument": target_ref})
    )
    frame = json.loads(writes[-1])
    assert frame["ok"] is True
    assert chat.status.last_error == ""



def test_ext_event_frame_keys_match_the_client_reader():
    """The ``ext_event`` frame's keys are read by name in the desktop client.

    The first cut of ``RpcClient.onExtEvent`` looked for the namespace and the
    event name at ``event.data.ns`` / ``event.data.op`` while the backend puts
    them on the event frame itself as ``ns`` / ``event`` — so every
    ``ext_event`` was silently dropped, and the desktop test passed because its
    fixture invented the same wrong shape. This pins the two together: the keys
    the backend emits are the keys the client reads.
    """
    from zenagent.cli.rpc import ops_ext

    source = (Path(ops_ext.__file__)).read_text()
    # The frames ops_ext actually builds.
    emitted = set(re.findall(r'"(type|ns|event|data)":', source))
    assert {"type", "ns", "event", "data"} <= emitted

    client = (
        Path(__file__).resolve().parents[1] / "desktop" / "src" / "rpc" / "client.ts"
    ).read_text()
    body = client.split("onExtEvent(")[1].split("\n  onFrame(")[0]
    # The client must read them off the event frame, not out of a nested data.
    for key in ("ev.ns", "ev.event", "ev.data"):
        assert key in body, f"onExtEvent no longer reads {key} off the event frame"
    assert "record.ns" not in body and "record.op" not in body, (
        "onExtEvent regressed to reading ns/op out of a nested data payload"
    )
