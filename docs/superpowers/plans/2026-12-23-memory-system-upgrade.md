# Project Memory Upgrade (P0→P2) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix the memory system's hygiene cracks (test pollution, empty index budget, dead `session` field), add usage/importance telemetry, and lay the P2 foundations (auto consolidation, better retrieval, scope split).

**Architecture:** Storage and tools stay as they are (md entries + journal.jsonl, index injected into the system prompt). All new behavior is added at the seams that already exist: `MemoryStore` gains a char budget and optional stats-aware ordering; the write tool gets a host-injected session getter; an app-layer observer records tool usage into a machine-local JSONL beside `metrics.jsonl`; a background `AutoTitler`-shaped consolidator writes through the existing store.

**Tech Stack:** Python 3.11+ stdlib only (no new third-party deps), pytest, mypy, ruff, TypeScript wire types regenerated with `scripts/gen_rpc_ts.py`.

**Spec:** `docs/research/memory-system-architecture-review.md` (the review) + `docs/superpowers/specs/2026-11-02-project-memory-design.md` (standing design).

## Global Constraints

- Zero new third-party Python dependencies; `zenagent/agent/**` must stay stdlib-only and must not import `zenagent.app` or `zenagent.cli` (`tests/test_layering.py` enforces the direction).
- A tool with `approval="read"` must never write to disk (`zenagent/app/permissions.py:252`, `zenagent/agent/session_index.py:31`); usage telemetry is written by an app-layer event observer, never by the `memory` tool.
- Usage telemetry lives outside the repo: `~/.zenagent/projects/<project-key>/memory-usage.jsonl`, next to `metrics.jsonl`, so it is never committed and never part of a project's git-shared memory.
- `/memory` and the RPC `memory` op keep their existing wire shapes; the new op is a sub-op (`{"type": "memory", "op": "usage"}`), and `desktop/src/rpc/wire.gen.ts` is regenerated (`uv run python scripts/gen_rpc_ts.py`) and passes `--check`.
- No prompt block template text changes in P0/P1; therefore no `PROMPT_VERSION` bump. P2 Task 8 adds new blocks and MUST bump `PROMPT_VERSION` and add a `zenagent/prompts/CHANGELOG.md` entry.
- Every task ends green under `bash scripts/check.sh` (ruff, mypy, check_shape, gen_rpc_ts --check, check_worktrees, pytest).

## Review Focus

- **A test run writes the developer's real memory library** — running `pytest` must never add, update or delete files under the repository's own `.zenagent/memory/` (pinned by Task 1's autouse guard).
- **Index overflow with long titles** — 64 entries with 80-char titles must still produce a bounded prompt block (pinned by Task 2).
- **Corrupt or unbounded usage sidecar** — a torn line, wrong types or a huge `memory-usage.jsonl` must degrade to "no stats", never break index rendering or `/memory` (pinned by Task 5).
- **Stats must not crash on entries that vanished** — an id in the stats file with no entry file (deleted) contributes nothing and never raises (pinned by Task 5).
- **Auto consolidation must not run away** — a model reply that is not valid JSON, names an unknown id, or asks for a delete must be rejected/handled, and the whole hook must be killable by one pref (pinned by Task 8).

---

## File Structure

| File | Responsibility |
|---|---|
| `tests/conftest.py` | Add autouse guard: no test may write the repo's own `.zenagent/memory/` |
| `tests/test_app_commands.py` | Fix the leaking off-state test to use a tmp-rooted store |
| `zenagent/agent/memory_store.py` | `MAX_INDEX_CHARS` char budget; `format_index(stats=None)`; thread-safe timestamps |
| `docs/research/memory-system-architecture-review.md` | The review this plan implements |
| `zenagent/tools/memory.py` | `session` getter injected into `memory_write`; dead code removed |
| `zenagent/app/runtime/skills_recompose.py` | Pass the live session getter when building memory tools |
| `zenagent/app/sessions/memory_usage.py` | New: `MemoryUsageObserver`, `memory_usage_path`, `load_usage`, `importance` |
| `zenagent/app/runtime/assembly.py` | Attach the observer; pass stats into index formatting |
| `zenagent/app/runtime/embedding.py` | Load stats, pass to `format_memory_index` |
| `zenagent/cli/render.py`, `zenagent/cli/tui/screens/memory_manager.py` | Show hit/write counts in `/memory` lists |
| `zenagent/cli/rpc/ops_files.py`, `zenagent/cli/rpc/protocol/_chat.py` | `memory` op `usage` sub-op |
| `zenagent/app/sessions/memory_consolidate.py` | New: background gated consolidator |
| `zenagent/prompts/blocks/memory_consolidate.md` | New prompt blocks for the consolidator |
| `zenagent/agent/memory_scope.py` | New: `MemoryScope` (`project` / `profile`) |

---

### Task 1: Stop tests from writing the real memory library (P0)

**Files:**
- Modify: `tests/conftest.py` (append fixture)
- Modify: `tests/test_app_commands.py:577-590`
- Test: `tests/test_memory_store.py` (new tests at end)

**Interfaces:**
- Consumes: `MemoryStore(root: Path)` from `zenagent.agent.memory_store`
- Produces: fixture `no_real_project_memory_writes` (autouse, in `tests/conftest.py`); the repo root is computed as `Path(__file__).resolve().parents[1]`

- [ ] **Step 1: Write the failing test**

Append to `tests/test_memory_store.py`:

```python
def test_suite_guard_rejects_writes_to_the_real_repo_library():
    """The autouse guard refuses writes whose root is the checked-out repo."""
    from pathlib import Path

    import pytest
    from conftest import _REPO_ROOT, _write_guard

    guard = _write_guard(_REPO_ROOT)
    store = MemoryStore(_REPO_ROOT)
    with pytest.raises(AssertionError, match="real project memory"):
        guard(store, "write_entry")
    other = MemoryStore(Path("/tmp/not-the-repo"))
    assert guard(other, "write_entry") is None
```

(`tests/` is not a package — tests import `conftest` by name, e.g. `tests/test_acp_agent.py:4`.)

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_memory_store.py::test_suite_guard_rejects_writes_to_the_real_repo_library -v`
Expected: FAIL — `AttributeError: module 'tests.conftest' has no attribute '_REPO_ROOT'`

- [ ] **Step 3: Implement the guard in `tests/conftest.py`**

Add near the top (after imports; `tests/conftest.py` needs `from pathlib import Path` added to its imports):

```python
_REPO_ROOT = Path(__file__).resolve().parents[1]


def _write_guard(repo_root: Path):
    """Allow a MemoryStore write only when its root is not the real repo."""
    resolved = repo_root.resolve()

    def guard(store, method: str) -> None:
        memory_dir = Path(store.memory_dir)
        try:
            memory_dir.resolve().relative_to(resolved)
        except ValueError:
            return None
        raise AssertionError(
            f"{method} would write the real project memory at {memory_dir}; "
            "point the store at tmp_path"
        )

    return guard


@pytest.fixture(autouse=True)
def no_real_project_memory_writes(monkeypatch):
    """A test run must never touch the developer's own .zenagent/memory/."""
    from zenagent.agent.memory_store import MemoryStore

    guard = _write_guard(_REPO_ROOT)
    for method in ("write_entry", "update_entry", "delete_entry", "journal"):
        original = getattr(MemoryStore, method)

        def wrapped(self, *args, _original=original, _method=method, **kwargs):
            guard(self, _method)
            return _original(self, *args, **kwargs)

        monkeypatch.setattr(MemoryStore, method, wrapped)
```

Note: this raises `AssertionError` (not returning a value) because a real-repo write is a test bug; the `guard(...) is None` assertion in the test covers the allowed path.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_memory_store.py::test_suite_guard_rejects_writes_to_the_real_repo_library -v`
Expected: PASS

- [ ] **Step 5: Fix the leaking test**

In `tests/test_app_commands.py`, replace the body of `test_memory_command_explains_the_off_state` so it builds a tmp-rooted store instead of `MemoryStore(runtime.root)`:

```python
async def test_memory_command_explains_the_off_state(runtime_factory, tmp_path):
    """A closed project must say so; the panel still opens to read the notes."""
    from zenagent.agent.memory_store import MemoryStore
    from zenagent.app.chat import ChatController
    from zenagent.app.commands.registry import AppServices
    from zenagent.app.models import ModelManager
    from zenagent.app.sessions.manager import SessionManager

    runtime = await runtime_factory(root=tmp_path)
    runtime.memory_store = MemoryStore(tmp_path)
    runtime.memory_store.write_entry(title="旧", body="正文", source="test")
    runtime.memory_enabled = False
    services = AppServices(
        runtime=runtime, chat=ChatController(runtime),
        models=ModelManager(runtime), sessions=SessionManager(runtime),
    )

    registry = build_default_commands(services)
    result = await registry.dispatch("memory", "")
    assert result.screen == "memory-manager"
    count = len(runtime.memory_store.list_entries())
    assert f"{count} entries" in result.message  # still on disk, still readable
    assert "config.toml" in result.message or "--memory" in result.message
```

- [ ] **Step 6: Run the whole suite to confirm nothing leaks**

Run: `uv run pytest -q`
Expected: all pass, AND `git status --short .zenagent/memory` prints nothing / `ls .zenagent/memory/entries | wc -l` is unchanged before and after.

- [ ] **Step 7: Commit**

```bash
git add tests/conftest.py tests/test_app_commands.py tests/test_memory_store.py
git commit -m "test(memory): guard the real project library from test writes"
```

---

### Task 2: Index becomes char-budgeted and actually budget-tested (P0)

**Files:**
- Modify: `zenagent/agent/memory_store.py:41` (`MAX_INDEX_ENTRIES` area) and `format_index` (`:325-348`)
- Modify: `zenagent/prompts/spec.py:231-238` (`memory_index` `budget_chars`)
- Modify: `tests/test_prompts_budget.py:67` (add `"memory_index"` to `data_driven`)
- Test: `tests/test_memory_store.py`, `tests/test_prompts_budget.py`

**Interfaces:**
- Consumes: `MemoryEntry` (`id`, `title`, `updated`)
- Produces: `MAX_INDEX_CHARS: int = 2000` in `zenagent/agent/memory_store.py` (exported in `__all__`); `MemoryStore.format_index(self) -> str` keeps its signature, and the rendered block for a full store is `<= MAX_INDEX_CHARS + 200`

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_memory_store.py`:

```python
def test_index_is_char_bounded_with_long_titles(tmp_path):
    from zenagent.agent.memory_store import MAX_INDEX_CHARS, format_memory_index

    store = MemoryStore(tmp_path)
    for i in range(80):
        store.write_entry(title=("长" * 79) + str(i % 10), body="b", source="s")
    index = format_memory_index(store)
    data = [line for line in index.splitlines() if line.startswith("- ")]
    assert 0 < len(data) < 80          # the char budget cut it, not the 64 cap
    assert sum(len(line) + 1 for line in data) <= MAX_INDEX_CHARS
    assert "memory search" in index
```

and in `tests/test_prompts_budget.py`:

```python
def test_memory_index_block_stays_within_its_spec_budget(tmp_path):
    from zenagent.agent.memory_store import MemoryStore, format_memory_index

    store = MemoryStore(tmp_path)
    for i in range(64):
        store.write_entry(title=("长" * 76) + f"{i:04d}", body="b", source="s")
    rendered = compose_system(
        PromptContext(
            cwd=CWD,
            tool_names=CONFIGS["plan"].tool_names,
            memory_index=format_memory_index(store),
        )
    )
    block = next(b for b in rendered.blocks if b.id == "memory_index")
    assert block.chars <= BLOCKS["memory_index"].budget_chars
```

- [ ] **Step 2: Run them to verify they fail**

Run: `uv run pytest tests/test_memory_store.py::test_index_is_char_bounded_with_long_titles tests/test_prompts_budget.py::test_memory_index_block_stays_within_its_spec_budget -v`
Expected: FAIL — `cannot import name 'MAX_INDEX_CHARS'`; and the budget test fails because the block is ~5.4 KB vs `budget_chars=120`.

- [ ] **Step 3: Implement the char budget**

In `zenagent/agent/memory_store.py`, add next to `MAX_INDEX_ENTRIES`:

```python
#: Budget for the rendered index body (prompt block is capped by
#: BLOCKS["memory_index"].budget_chars). Titles are bounded by
#: MAX_TITLE_CHARS, so the entry count is bounded by chars, not by a number.
MAX_INDEX_CHARS = 2000
```

and rewrite `format_index` to stop when the next line would exceed `MAX_INDEX_CHARS` (keep `MAX_INDEX_ENTRIES` as the hard cap):

```python
    def format_index(self) -> str:
        entries = sorted(self.list_entries(), key=lambda e: (e.updated, e.id), reverse=True)
        lines: list[str] = []
        used = 0
        for entry in entries[:MAX_INDEX_ENTRIES]:
            line = f"- {entry.id} {entry.title}"
            if lines and used + len(line) + 1 > MAX_INDEX_CHARS:
                break
            lines.append(line)
            used += len(line) + 1
        if not lines:
            return ""
        if len(entries) > len(lines):
            lines.append(
                f"(only the {len(lines)} most recent entries are listed; "
                "use memory search for older ones)"
            )
        return "\n".join(lines)
```

In `zenagent/prompts/spec.py`, change the `memory_index` block spec `budget_chars=120` to `budget_chars=2200` and add a comment naming the source of the number (`MAX_INDEX_CHARS + header + hint`). In `tests/test_prompts_budget.py`, add `"memory_index"` to the `data_driven` set in `test_composed_prompt_stays_within_budgets` (the block is data-driven; its bound is now pinned by the new test).

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/test_memory_store.py tests/test_prompts_budget.py tests/test_prompts_golden.py -q`
Expected: PASS (goldens unchanged — the template text did not change).

- [ ] **Step 5: Commit**

```bash
git add zenagent/agent/memory_store.py zenagent/prompts/spec.py tests/test_memory_store.py tests/test_prompts_budget.py
git commit -m "feat(memory): bound the prompt index by chars and pin its budget"
```

---

### Task 3: One-time cleanup of the existing test junk (P0)

**Files:**
- Create: `scripts/cleanup_test_memory.py` (a repurposable, dry-run-by-default maintenance script)
- Test: `tests/test_memory_cleanup_script.py`

**Interfaces:**
- Consumes: `MemoryStore.list_entries()`, `MemoryStore.delete_entry(entry_id, reason=...)`
- Produces: `purge_test_entries(store: MemoryStore, *, dry_run: bool) -> list[str]` in the script module (importable for the test); CLI `uv run python scripts/cleanup_test_memory.py [--dry-run] [--root PATH]`

- [ ] **Step 1: Write the failing test**

Create `tests/test_memory_cleanup_script.py`:

```python
import importlib.util
from pathlib import Path

from zenagent.agent.memory_store import MemoryStore


def _load():
    path = Path(__file__).resolve().parents[1] / "scripts" / "cleanup_test_memory.py"
    spec = importlib.util.spec_from_file_location("cleanup_test_memory", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_purge_only_deletes_test_sourced_entries(tmp_path):
    store = MemoryStore(tmp_path)
    junk = store.write_entry(title="旧", body="正文", source="test")
    real = store.write_entry(title="决策", body="理由", source="agent")

    module = _load()
    assert module.purge_test_entries(store, dry_run=True) == [junk.id]
    assert store.read_entry(junk.id) is not None          # dry run deletes nothing
    assert module.purge_test_entries(store, dry_run=False) == [junk.id]
    assert store.read_entry(junk.id) is None
    assert store.read_entry(real.id) is not None
    events = store.read_journal()
    assert events[-1]["op"] == "delete" and events[-1]["id"] == junk.id
```

- [ ] **Step 2: Run it to verify it fails**

Run: `uv run pytest tests/test_memory_cleanup_script.py -v`
Expected: FAIL — `FileNotFoundError` for `scripts/cleanup_test_memory.py`

- [ ] **Step 3: Write the script**

`scripts/cleanup_test_memory.py`: `argparse` with `--dry-run` (default off only when `--apply` is given), `--root` defaulting to the repo root (`Path(__file__).resolve().parents[1]`). `purge_test_entries(store, *, dry_run)`:

```python
def purge_test_entries(store: MemoryStore, *, dry_run: bool) -> list[str]:
    """Delete every entry whose frontmatter source is ``test``; return their ids."""
    ids = [entry.id for entry in store.list_entries() if entry.source == "test"]
    if not dry_run:
        for entry_id in ids:
            store.delete_entry(entry_id, reason="memory hygiene: source=test junk")
    return ids
```

Print `dry-run: would delete N entries` or `deleted N entries` plus the ids.

- [ ] **Step 4: Run the test, then run the cleanup for real**

Run: `uv run pytest tests/test_memory_cleanup_script.py -v` → PASS
Then: `uv run python scripts/cleanup_test_memory.py` (dry run), confirm the count is ~50, then `uv run python scripts/cleanup_test_memory.py --apply` and verify `uv run python -c "from pathlib import Path; from zenagent.agent.memory_store import MemoryStore; print(sum(1 for e in MemoryStore(Path('.')).list_entries() if e.source=='test'))"` prints `0`.

- [ ] **Step 5: Commit**

```bash
git add scripts/cleanup_test_memory.py tests/test_memory_cleanup_script.py
git commit -m "chore(memory): purge test-sourced entries from the project library"
```

---

### Task 4: `session` attribution flows into journal events (P1)

**Files:**
- Modify: `zenagent/tools/memory.py` (`_write_tool`, `build_memory_write_tool`)
- Modify: `zenagent/app/runtime/skills_recompose.py:256-259`
- Test: `tests/test_tools_memory.py`, `tests/test_runtime_memory.py`

**Interfaces:**
- Consumes: `MemoryStore.write_entry/update_entry/delete_entry(..., session: str | None)`
- Produces: `build_memory_write_tool(store: MemoryStore, *, session: Callable[[], str | None] | None = None) -> AgentTool`; `_write_tool(store, tool_call_id, args, abort, session_fn=None)`. The model-facing schema does NOT gain a `session` property — the host injects it.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_tools_memory.py`:

```python
async def test_write_tool_records_the_host_injected_session(tmp_path):
    store = MemoryStore(tmp_path)
    tool = build_memory_write_tool(store, session=lambda: "20261223-010000")
    added = await tool.execute("c1", {"action": "add", "title": "t", "body": "b"}, None)
    assert added.is_error is False
    assert store.read_journal()[-1]["session"] == "20261223-010000"
    assert "session" not in tool.parameters["properties"]


async def test_write_tool_without_a_session_keeps_null(tmp_path):
    store = MemoryStore(tmp_path)
    tool = build_memory_write_tool(store)
    await tool.execute("c1", {"action": "add", "title": "t", "body": "b"}, None)
    assert store.read_journal()[-1]["session"] is None
```

Append to `tests/test_runtime_memory.py`:

```python
async def test_memory_write_tool_journals_the_live_session(runtime_factory, app_env, monkeypatch):
    monkeypatch.chdir(app_env)
    runtime = await runtime_factory(memory=True)
    tool = _tool(runtime, "memory_write")
    await tool.execute("c1", {"action": "add", "title": "t", "body": "b"}, None)
    events = runtime.memory_store.read_journal()
    assert events[-1]["session"] == runtime.session.path.stem
```

- [ ] **Step 2: Run to verify they fail**

Run: `uv run pytest tests/test_tools_memory.py -k session -v`
Expected: FAIL — `TypeError: build_memory_write_tool() got an unexpected keyword argument 'session'`

- [ ] **Step 3: Implement the getter**

In `zenagent/tools/memory.py`:
- Change `_write_tool(store, tool_call_id, args, abort, session_fn=None)`; replace `session = args.get("session")` / `session_id = ...` with `session_id = session_fn() if session_fn is not None else None`.
- `build_memory_write_tool(store: MemoryStore, *, session: Callable[[], str | None] | None = None) -> AgentTool`, with `execute=lambda tool_call_id, args, abort, on_update=None: _write_tool(store, tool_call_id, args, abort, session_fn=session)`.

In `zenagent/app/runtime/skills_recompose.py` where the tool is built:

```python
        tools.append(
            build_memory_write_tool(
                runtime.memory_store,
                session=lambda: runtime.session.path.stem if getattr(runtime, "session", None) else None,
            )
        )
```

(The lambda reads the live session, so `/sessions` switches need no rebuild.)

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/test_tools_memory.py tests/test_runtime_memory.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add zenagent/tools/memory.py zenagent/app/runtime/skills_recompose.py tests/test_tools_memory.py tests/test_runtime_memory.py
git commit -m "feat(memory): journal the session that wrote each entry"
```

---

### Task 5: Usage telemetry sidecar (P1)

**Files:**
- Create: `zenagent/app/sessions/memory_usage.py`
- Modify: `zenagent/app/runtime/assembly.py` (in `_attach_agent_and_subscribers`, next to `runtime._metrics`)
- Modify: `zenagent/app/runtime/core.py` / `types.py` (attribute `memory_usage_path: Path | None = None` and `memory_usage: MemoryUsageObserver | None = None`)
- Test: `tests/test_memory_usage.py`

**Interfaces:**
- Consumes: `AgentEvent` (`type`, `tool_name`, `args`, `result`, `is_error`), `zenagent.project.project_dir(root=...)`
- Produces:
  - `memory_usage_path(root: Path) -> Path` → `project_dir(root=root) / "memory-usage.jsonl"`
  - `class MemoryUsageObserver: __init__(self, path: Path, *, session: Callable[[], str | None] | None = None); attach(self, agent) -> None; __call__(self, event: AgentEvent) -> None`
  - `load_usage(path: Path | None) -> dict[str, dict]` → `{entry_id: {"reads": int, "search_hits": int, "writes": int, "last_hit": str | None}}` (torn/corrupt lines skipped, missing file → `{}`)
  - `importance(stats: dict | None, entry, *, now_ts: float | None = None) -> float`

- [ ] **Step 1: Write the failing tests**

Create `tests/test_memory_usage.py`:

```python
from zenagent.app.sessions.memory_usage import (
    MemoryUsageObserver,
    importance,
    load_usage,
    memory_usage_path,
)
from zenagent.events import AgentEvent


class _Result:
    def __init__(self, details):
        self.details = details
        self.is_error = False


def _event(tool, args, details):
    return AgentEvent(type="tool_execution_end", tool_name=tool, args=args, result=_Result(details))


def test_observer_records_reads_search_hits_and_writes(tmp_path):
    path = memory_usage_path(tmp_path)
    assert path.name == "memory-usage.jsonl"
    obs = MemoryUsageObserver(path, session=lambda: "sess-1")
    obs(_event("memory", {"action": "read", "id": "abcd"}, {"action": "read", "count": 1}))
    obs(_event("memory", {"action": "search", "query": "x"}, {"action": "search", "count": 1, "ids": ["abcd"]}))
    obs(_event("memory_write", {"action": "update", "id": "abcd"}, {"action": "update", "id": "abcd"}))

    usage = load_usage(path)
    assert usage["abcd"]["reads"] == 1
    assert usage["abcd"]["writes"] == 1
    assert usage["abcd"]["search_hits"] == 1
    assert usage["abcd"]["last_hit"] is not None


def test_observer_ignores_errors_and_other_tools(tmp_path):
    path = memory_usage_path(tmp_path)
    obs = MemoryUsageObserver(path)
    obs(_event("bash", {"command": "ls"}, {}))
    broken = _event("memory", {"action": "read", "id": "abcd"}, {})
    broken.is_error = True
    obs(broken)
    assert load_usage(path) == {}


def test_load_usage_tolerates_torn_and_wrong_shaped_lines(tmp_path):
    path = memory_usage_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        '{"ts": "2026-12-23T01:00:00", "op": "read", "id": "abcd", "session": null}\n'
        '{"ts": "2026-12, torn\n'
        '{"ts": 1, "op": "weird", "id": null}\n',
        encoding="utf-8",
    )
    usage = load_usage(path)
    assert usage["abcd"]["reads"] == 1
    assert load_usage(path / "missing.jsonl") == {}
    assert load_usage(None) == {}


def test_importance_prefers_read_and_hit_over_age():
    fresh_hit = importance({"reads": 5, "search_hits": 2, "writes": 1, "last_hit": "2026-12-23T00:00:00"}, None)
    never = importance({"reads": 0, "search_hits": 0, "writes": 0, "last_hit": None}, None)
    assert fresh_hit > never
```

- [ ] **Step 2: Run to verify they fail**

Run: `uv run pytest tests/test_memory_usage.py -v`
Expected: FAIL — `ModuleNotFoundError: zenagent.app.sessions.memory_usage`

- [ ] **Step 3: Implement the module**

`zenagent/app/sessions/memory_usage.py` (stdlib only: `json`, `os`, `datetime`):
- `memory_usage_path(root)` = `project_dir(root=root) / "memory-usage.jsonl"`.
- `MemoryUsageObserver.__call__(event)`: only `tool_execution_end` with `event.tool_name in ("memory", "memory_write")` and not `event.is_error`. Derive `op = (event.args or {}).get("action")`; the target id is `details.get("id") or args.get("id")`; a `search` with `details["count"] > 0` credits `search_hits` to every id returned — the search result details today carry no ids, so credit is per-hit only when the tool adds them: change `_read_tool`'s search result to also pass `ids=[entry.id for entry, _ in matches]` in `details` (add to `zenagent/tools/memory.py`, one line) and read `details.get("ids") or []` here. Append one JSON line `{"ts": <ISO>, "op", "id", "session"}` with `O_APPEND` in a `try/except OSError: return`.
- `load_usage(path)`: fold lines into `{id: {reads, search_hits, writes, last_hit}}`, skipping unparseable lines and lines whose `op`/`id` are not strings; bound the read to the last 2 MB of the file (`path.stat().st_size` and `seek`) so growth is bounded.
- `importance(stats, entry, *, now_ts=None)`: `0.5*writes + 1.0*reads + 1.5*search_hits`, halved per 30 days since `last_hit`; `0.0` when `stats` is None.

Wire in `zenagent/app/runtime/assembly.py` beside the metrics block:

```python
    from zenagent.app.sessions.memory_usage import MemoryUsageObserver, memory_usage_path

    runtime.memory_usage_path = memory_usage_path(runtime.root)
    runtime.memory_usage = MemoryUsageObserver(
        runtime.memory_usage_path,
        session=lambda: runtime.session.path.stem if getattr(runtime, "session", None) else None,
    )
    runtime.memory_usage.attach(agent)
```

(`attach` calls `agent.subscribe(self)`.)

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/test_memory_usage.py tests/test_tools_memory.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add zenagent/app/sessions/memory_usage.py zenagent/app/runtime/assembly.py zenagent/app/runtime/core.py zenagent/app/runtime/types.py zenagent/tools/memory.py tests/test_memory_usage.py
git commit -m "feat(memory): record per-entry usage in a machine-local sidecar"
```

---

### Task 6: Surface usage in `/memory` and the RPC `memory` op (P1)

**Files:**
- Modify: `zenagent/cli/render.py:282-289` (`_render_memory_index`)
- Modify: `zenagent/cli/tui/screens/memory_manager.py` (`MemoryManager._refresh` row text)
- Modify: `zenagent/cli/rpc/ops_files.py::_memory_request` (`op == "usage"`)
- Modify: `zenagent/cli/rpc/protocol/_chat.py` (add `"usage"` sub to the `"memory"` OpSpec)
- Regenerate: `desktop/src/rpc/wire.gen.ts` via `scripts/gen_rpc_ts.py`
- Test: `tests/test_repl_commands.py`, `tests/test_rpc_v2.py`

**Interfaces:**
- Consumes: `load_usage`, `memory_usage_path` from Task 5
- Produces: RPC request `{"type": "memory", "op": "usage"}` → result `{"usage": {<id>: {reads, search_hits, writes, last_hit}}}`; `/memory` list row format `<id>  <title>  <updated>  (r<reads> w<writes>)` with the counts suffix omitted when the entry has no stats.

- [ ] **Step 1: Write the failing tests**

Append to `tests/test_repl_commands.py`:

```python
async def test_memory_manager_screen_shows_usage_counts(runtime_factory, tmp_path):
    import json
    from zenagent.app.sessions.memory_usage import memory_usage_path

    services = await memory_services(runtime_factory, tmp_path)
    entry = services.runtime.memory_store.write_entry(title="选型", body="B", source="test")
    path = memory_usage_path(tmp_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"ts": "2026-12-23T00:00:00", "op": "read", "id": entry.id, "session": None}) + "\n", encoding="utf-8")
    lines: list[str] = []
    _render(services, CommandResult(screen="memory-manager"), lines)
    assert any("r1" in line and entry.id in line for line in lines)
```

Append to `tests/test_rpc_v2.py` (follow the existing memory request test around line 2337 for the client call shape):

```python
async def test_memory_usage_op_returns_empty_map_for_an_empty_library(
    runtime_factory, tmp_path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    runtime, server, writes, queue = await build(runtime_factory)
    await run_lines(server, queue, [{"type": "memory", "id": "u", "op": "usage"}])
    result = decode(writes)["u"]
    assert result["ok"] is True and result["usage"] == {}
```

(`build(runtime_factory)` is the same helper the neighbouring `test_memory_requests_manage_the_project_library` at `tests/test_rpc_v2.py:2275` uses.)

- [ ] **Step 2: Run to verify they fail**

Run: `uv run pytest tests/test_repl_commands.py -k usage -v`
Expected: FAIL — no `r1` in any rendered line.

- [ ] **Step 3: Implement the wiring**

- `render.py::_render_memory_index`: load `usage = load_usage(getattr(runtime, "memory_usage_path", None) or memory_usage_path(runtime.root))`, append `f"  (r{s['reads']} w{s['writes']})"` when the id is present.
- `MemoryManager._refresh`: same suffix in `Option(f"{entry.id}  {entry.title}  {entry.updated}{suffix}")`; take the usage path from `runtime` (`getattr(self.runtime, "memory_usage_path", None)`), skipping the suffix when there is no runtime or no stats.
- `ops_files.py::_memory_request`: before the unknown-op error, handle `op == "usage"` → `self._send({"type": "result", "id": request_id, "ok": True, "usage": load_usage(memory_usage_path(self.root))})`.
- `_chat.py`: inside `"memory": OpSpec(..., subs={...})` add `"usage": OpSpec("memory", NoFields, {"usage": Field(DICT)})` (use the same `DICT`/dict field helper the neighbouring sub-ops use).
- Run `uv run python scripts/gen_rpc_ts.py`.

- [ ] **Step 4: Run tests and the wire check**

Run: `uv run pytest tests/test_repl_commands.py tests/test_tui_memory.py tests/test_rpc_v2.py -q && uv run python scripts/gen_rpc_ts.py --check`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add zenagent/cli/render.py zenagent/cli/tui/screens/memory_manager.py zenagent/cli/rpc/ops_files.py zenagent/cli/rpc/protocol/_chat.py desktop/src/rpc/wire.gen.ts tests/test_repl_commands.py tests/test_rpc_v2.py
git commit -m "feat(memory): show per-entry usage counts in /memory and RPC"
```

---

### Task 7: Importance-aware index ordering (P1)

**Files:**
- Modify: `zenagent/agent/memory_store.py` (`format_index(self, stats: Mapping[str, dict] | None = None)`, `format_memory_index(store, stats=None)`), add `importance` as a pure function in the agent layer? No — `importance` lives in `zenagent/app/sessions/memory_usage.py` (Task 5); the agent layer must not import app, so **move** `importance` to `zenagent/agent/memory_store.py` and have `memory_usage.py` re-export it
- Modify: `zenagent/app/runtime/embedding.py:38-42` (load stats, pass them)
- Test: `tests/test_memory_store.py`, `tests/test_memory_usage.py` (import path unchanged)

**Interfaces:**
- Consumes: `importance(stats, entry, *, now_ts=None) -> float` (Task 5 semantics)
- Produces: `format_index(self, stats: Mapping[str, dict] | None = None) -> str`; `format_memory_index(store, stats=None)`; entries with stats sort by `(importance, updated, id)` descending, entries without stats fall back to `(0.0, updated, id)`

- [ ] **Step 1: Write the failing test**

Append to `tests/test_memory_store.py`:

```python
def test_index_orders_by_importance_when_stats_exist(tmp_path):
    from zenagent.agent.memory_store import format_memory_index

    store = MemoryStore(tmp_path)
    older = store.write_entry(title="常被引用", body="b", source="s")
    newer = store.write_entry(title="刚写完", body="b", source="s")
    stats = {older.id: {"reads": 9, "search_hits": 3, "writes": 1, "last_hit": older.updated}}
    index = format_memory_index(store, stats)
    assert index.splitlines()[0].startswith(f"- {older.id} ")
    assert f"- {newer.id} " in index
```

- [ ] **Step 2: Run it to verify it fails**

Run: `uv run pytest tests/test_memory_store.py::test_index_orders_by_importance_when_stats_exist -v`
Expected: FAIL — `format_memory_index() takes 1 positional argument but 2 were given`

- [ ] **Step 3: Implement**

Move `importance` into `zenagent/agent/memory_store.py` (stdlib `datetime` only; `last_hit` parsed with `datetime.fromisoformat`), export it, and in `zenagent/app/sessions/memory_usage.py` do `from zenagent.agent.memory_store import importance` and re-export. Add the `stats` parameter to `format_index`/`format_memory_index`; sort with the composite key; keep the char budget from Task 2 applied after sorting. In `embedding.py`:

```python
from zenagent.app.sessions.memory_usage import load_usage, memory_usage_path
...
    memory_index = (
        format_memory_index(
            runtime.memory_store,
            load_usage(getattr(runtime, "memory_usage_path", None)),
        )
        if runtime.memory_store is not None and runtime.memory_enabled
        else ""
    )
```

- [ ] **Step 4: Run the memory tests plus layering**

Run: `uv run pytest tests/test_memory_store.py tests/test_memory_usage.py tests/test_runtime_memory.py tests/test_layering.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add zenagent/agent/memory_store.py zenagent/app/sessions/memory_usage.py zenagent/app/runtime/embedding.py tests/test_memory_store.py
git commit -m "feat(memory): order the prompt index by recorded importance"
```

---

### Task 8: Background auto-consolidation (P2)

**Files:**
- Create: `zenagent/app/sessions/memory_consolidate.py`
- Create: `zenagent/prompts/blocks/memory_consolidate.md` and `zenagent/prompts/blocks/memory_consolidate_user.md`
- Modify: `zenagent/prompts/spec.py` (`BLOCKS` + `PROMPT_VERSION` bump), `zenagent/prompts/__init__.py` (`compose_memory_consolidate`), `zenagent/prompts/CHANGELOG.md`
- Modify: `zenagent/app/runtime/assembly.py` (attach beside `AutoTitler`)
- Test: `tests/test_memory_consolidate.py`

**Interfaces:**
- Consumes: `MemoryStore`, `runtime.session.messages`, `safe_stream` + `StreamOptions` (the way `AutoTitler` does it), `usage_scope(source="memory_consolidate")`
- Produces: `class MemoryConsolidator(runtime, *, timeout_s: float = 30.0)` — `__call__(event: AgentEvent) -> None`, `async finish(timeout_s: float = 2.0) -> None`, `async run_once(messages: list) -> list[dict]`; `parse_candidates(text: str) -> list[dict]`; `apply_candidates(store: MemoryStore, candidates: list[dict], *, session: str | None) -> list[str]`; pref `memory_consolidate` (default `True`, read via `settings.get_pref`, checked live so flipping it off stops the next fire); `compose_memory_consolidate(index: str, transcript: str) -> tuple[str, str]` in `zenagent/prompts/__init__.py`

**Gate**: fires on `agent_end` only when memory is enabled, pref is on, and the session's message list contains at least 3 assistant tool-call turns OR a user message starting with `/remember`.

- [ ] **Step 1: Write the failing tests**

Create `tests/test_memory_consolidate.py`:

```python
from zenagent.agent.memory_store import MemoryStore
from zenagent.app.sessions.memory_consolidate import apply_candidates, parse_candidates


def test_apply_candidates_adds_and_updates_but_refuses_delete(tmp_path):
    store = MemoryStore(tmp_path)
    existing = store.write_entry(title="旧", body="旧正文", source="agent")
    applied = apply_candidates(
        store,
        [
            {"op": "add", "title": "新坑", "body": "原因", "reason": "本轮总结"},
            {"op": "update", "id": existing.id, "title": "旧", "body": "新正文", "reason": "补充"},
            {"op": "delete", "id": existing.id},
            {"op": "add", "title": "", "body": "无标题"},
            {"op": "update", "id": "zzzz", "body": "不存在"},
        ],
        session="sess-1",
    )
    assert len(applied) == 2
    assert store.read_entry(existing.id).body == "新正文"
    events = store.read_journal()[-2:]
    assert [e["session"] for e in events] == ["sess-1", "sess-1"]


def test_parse_candidates_rejects_non_json_and_keeps_a_bounded_list():
    assert parse_candidates("not json at all") == []
    assert parse_candidates('```json\n[{"op":"add","title":"t","body":"b"}]\n```') == [
        {"op": "add", "title": "t", "body": "b"}
    ]
    many = '[' + ",".join(['{"op":"add","title":"t","body":"b"}'] * 20) + ']'
    assert len(parse_candidates(many)) == 8
```

- [ ] **Step 2: Run to verify they fail**

Run: `uv run pytest tests/test_memory_consolidate.py -v`
Expected: FAIL — `ModuleNotFoundError: zenagent.app.sessions.memory_consolidate`

- [ ] **Step 3: Add the prompt blocks**

`zenagent/prompts/blocks/memory_consolidate.md` (system: ≤900 chars, says it may only ADD or UPDATE durable project facts, never delete, and must answer with a JSON array only) and `memory_consolidate_user.md` with `{{index}}` + `{{transcript}}` placeholders. Register both in `BLOCKS` (`budget_chars` ≤ 900 / ≤ 2000, `cache_class="volatile"`/`"session"`, `optional=True`), bump `PROMPT_VERSION` in `zenagent/prompts/spec.py`, and add a changelog entry. Add to `zenagent/prompts/__init__.py`:

```python
def compose_memory_consolidate(index: str, transcript: str) -> tuple[str, str]:
    return read_block("memory_consolidate"), render(
        read_block("memory_consolidate_user"), {"index": index, "transcript": transcript}
    )
```

- [ ] **Step 4: Implement the module**

`parse_candidates(text)`: strip a leading ```` ```json ```` fence, `json.loads`, require a list, keep at most 8 dict entries whose `op` is `"add"` or `"update"` (drop `"delete"` unconditionally). `apply_candidates`: for each candidate, `add` via `store.write_entry(title=..., body=..., source="agent", reason=..., session=session)`; `update` via `store.update_entry(id, title=..., body=..., reason=..., session=session)` and drop it when `update_entry` returns None. `MemoryConsolidator` mirrors `AutoTitler` (`__init__`, listener `__call__` gated on `agent_end`, `run_once` doing one `safe_stream` call under `usage_scope(source="memory_consolidate")` with `max_tokens=800`, `finish` cancelling on shutdown). In `assembly.py`, next to `AutoTitler`, build and subscribe `MemoryConsolidator(runtime)` only when `memory_enabled` and the pref is on.

- [ ] **Step 5: Run tests, goldens and the whole gate**

Run: `uv run python scripts/prompt_goldens.py --check && uv run pytest tests/test_memory_consolidate.py tests/test_prompts_budget.py -q`
Expected: PASS

- [ ] **Step 6: Commit**

```bash
git add zenagent/app/sessions/memory_consolidate.py zenagent/prompts/blocks/memory_consolidate.md zenagent/prompts/blocks/memory_consolidate_user.md zenagent/prompts/spec.py zenagent/prompts/__init__.py zenagent/prompts/CHANGELOG.md zenagent/app/runtime/assembly.py tests/test_memory_consolidate.py
git commit -m "feat(memory): background consolidation of session facts into notes"
```

---

### Task 9: Retrieval ranks by term overlap instead of a single substring (P2)

**Files:**
- Modify: `zenagent/agent/memory_store.py::search`
- Test: `tests/test_memory_store.py`

**Interfaces:**
- Consumes: `MemoryEntry` (`title`, `body`)
- Produces: `MemoryStore.search(query: str) -> list[tuple[MemoryEntry, str]]` — same shape, results now ordered by score (title matches weighted 2×, body 1×, per distinct lowercased whitespace-separated term), and an entry matches when ANY term matches (previously the whole query had to be one substring)

- [ ] **Step 1: Write the failing test**

Append to `tests/test_memory_store.py`:

```python
def test_search_ranks_title_and_multi_term_matches_first(tmp_path):
    store = MemoryStore(tmp_path)
    body_only = store.write_entry(title="部署", body="deploy 脚本是手写的", source="s")
    title_hit = store.write_entry(title="deploy 流程", body="无", source="s")
    matches = store.search("deploy 手写")
    ids = [entry.id for entry, _ in matches]
    assert set(ids) == {body_only.id, title_hit.id}
    assert ids[0] == title_hit.id      # title match outranks body-only
    assert matches[0][1]               # excerpt is non-empty
```

- [ ] **Step 2: Run it to verify it fails**

Run: `uv run pytest tests/test_memory_store.py::test_search_ranks_title_and_multi_term_matches_first -v`
Expected: FAIL — no match at all for the two-term query (today it is a single substring).

- [ ] **Step 3: Implement the scoring**

Tokenize `query` with `query.lower().split()`, drop terms shorter than 2 chars; score each entry `2 * sum(term in title.lower()) + sum(term in body.lower())`; keep entries with score > 0; sort by `(-score, updated, id)`; the excerpt stays the first line containing any term. Keep the existing single-term behaviour byte-compatible so `test_search_matches_title_and_body_case_insensitive` still passes.

- [ ] **Step 4: Run tests**

Run: `uv run pytest tests/test_memory_store.py tests/test_tools_memory.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add zenagent/agent/memory_store.py tests/test_memory_store.py
git commit -m "feat(memory): rank search hits by term overlap"
```

---

### Task 10: `MemoryScope` seam and small cleanup (P2)

**Files:**
- Create: `zenagent/agent/memory_scope.py`
- Modify: `zenagent/agent/memory_store.py` (`__init__(root, *, scope: MemoryScope | None = None)`; make `_next_timestamp` store-local + lock-protected)
- Modify: `zenagent/tools/memory.py` (delete unused `_ID_ACTIONS`, `_store`, `_build_store_getter`)
- Test: `tests/test_memory_scope.py`, `tests/test_memory_store.py`

**Interfaces:**
- Consumes: `zenagent.project.project_dotdir_name`, `zenagent.project.zenagent_home`
- Produces: `@dataclass(frozen=True) class MemoryScope: kind: Literal["project", "profile"]; root: Path | None = None` with `memory_dir(self) -> Path`; `MemoryStore(root, *, scope=None)` where `scope=None` means `MemoryScope("project", root)`

- [ ] **Step 1: Write the failing tests**

Create `tests/test_memory_scope.py`:

```python
from pathlib import Path

from zenagent.agent.memory_scope import MemoryScope
from zenagent.agent.memory_store import MemoryStore


def test_project_scope_matches_todays_layout(tmp_path):
    assert MemoryScope("project", tmp_path).memory_dir() == MemoryStore(tmp_path).memory_dir


def test_profile_scope_lives_under_the_agent_home(tmp_path, monkeypatch):
    from zenagent import project

    monkeypatch.setattr(project, "zenagent_home", lambda: tmp_path / "home")
    scope = MemoryScope("profile")
    assert scope.memory_dir() == tmp_path / "home" / "memory"
    store = MemoryStore(Path("/nonexistent"), scope=scope)
    entry = store.write_entry(title="偏好", body="用中文回答", source="ui")
    assert MemoryStore(Path("/nonexistent"), scope=scope).read_entry(entry.id) is not None


def test_profile_scope_is_not_a_project_root_writer(tmp_path):
    store = MemoryStore(tmp_path, scope=MemoryScope("profile"))
    assert not str(store.memory_dir).startswith(str(tmp_path))
```

- [ ] **Step 2: Run to verify they fail**

Run: `uv run pytest tests/test_memory_scope.py -v`
Expected: FAIL — `ModuleNotFoundError: zenagent.agent.memory_scope`

- [ ] **Step 3: Implement the scope**

`zenagent/agent/memory_scope.py`: the dataclass above; `memory_dir()` returns `<root>/<project_dotdir_name()>/memory` for `project` and `<zenagent_home()>/memory` for `profile` (both resolved with `Path.expanduser()`). In `MemoryStore.__init__`, keep `self.root` as given and set `self.memory_dir = (scope or MemoryScope("project", self.root)).memory_dir()`, `self.entries_dir = self.memory_dir / "entries"`, `self.journal_path = self.memory_dir / "journal.jsonl"`. Replace the module-global `_LAST_TS` with `self._last_ts` per store guarded by a `threading.Lock`, and delete `_ID_ACTIONS`, `_store`, `_build_store_getter` from `zenagent/tools/memory.py`.

- [ ] **Step 4: Run the full gate**

Run: `bash scripts/check.sh`
Expected: all gates pass (ruff, mypy, check_shape, gen_rpc_ts --check, check_worktrees, pytest).

- [ ] **Step 5: Commit**

```bash
git add zenagent/agent/memory_scope.py zenagent/agent/memory_store.py zenagent/tools/memory.py tests/test_memory_scope.py
git commit -m "feat(memory): extract MemoryScope and tidy store/module state"
```

---

## Self-review notes

- Spec coverage: review §2.1 → Task 1 + 3; §2.2 → Task 2; §2.3 → Task 4; §2.5 / the `命中次数` idea → Task 5, 6, 7; §2.4 → Task 8; §2.6 → Task 10; §6 P2 retrieval → Task 9.
- Type consistency: `MemoryUsageObserver`, `load_usage`, `memory_usage_path`, `importance`, `format_memory_index(store, stats)`, `MemoryScope(kind, root)` are spelled identically in every task that names them.
- Prompt budget: only Task 8 changes prompt text and it bumps `PROMPT_VERSION` + CHANGELOG and re-checks goldens.
