# 0.18.0 架构评审修复 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 修掉 0.18.0 架构评审确认的 2 个真 bug、4 处门禁/契约漏洞，并让两处工具不再误导评审。

**Architecture:** 每个任务独立可交付、独立可评审，互不依赖接口（Task 2 内部自带 `--tighten` 一次性收紧，所以不会留下红的门禁）。所有改动都是「让已有的意图真正生效」：Zustand action 少了一个 `set()`、白名单少了一条收紧规则、手抄 wire 类型少了一条对账测试、包 `__init__` 少了一次 eager import、错误码少了一张权威表。

**Tech Stack:** Python 3.11+（stdlib only 脚本）、pytest、mypy 棘轮、Node 24 `node --test`、TypeScript、Zustand、pnpm。

**Spec:** 本次评审结论（会话内）。相关既有文档：[docs/architecture.md](../../architecture.md)（六层依赖只向下）、[docs/architecture/allowlist.json](../../architecture/allowlist.json)（只许降）、[docs/superpowers/specs/2026-11-27-architecture-gate-design.md](../specs/2026-11-27-architecture-gate-design.md)（**不实施**，仅作背景：它记录了 allowlist 变更 50 次、其中 11 次纯改 JSON）。

## Global Constraints

- `scripts/check.sh` 是唯一门禁入口（CI 跑的就是它）。**每个任务结束前必须 `bash scripts/check.sh` 全绿**；桌面端另跑 `cd desktop && pnpm test && pnpm lint && pnpm build`。
- 脚本保持 stdlib only；运行时依赖仍然只有 `httpx`，不新增任何依赖。
- py.typed 诚实：只用内联注解，不加 `.pyi`，不加向后兼容垫片。
- **不新增 mypy 棘轮条目**（`pyproject.toml` 的 `[[tool.mypy.overrides]]`），**不新增 allowlist 条目**。
- 桌面端：CSS Modules + 设计令牌，不硬编码颜色/圆角/间距（5 个 `scripts/check-style-*.mjs` 必须全绿）；zh/en 双语必须同步（`desktop/tests/locale.test.ts` 断言 parity）。
- 提交信息用 Conventional Commits，风格照仓库现状（`fix(desktop):` / `fix(rpc):` / `refactor(agent):` / `chore(gate):` / `docs:`）。一个任务一个提交。
- 不改 `PROTOCOL_VERSION`（保持 4）；不改任何对外行为，除非任务显式说明。

## Review Focus

评审/spec 没有覆盖、但最可能咬人的五类输入。每条都要在 owning task 里有一个测试钉住：

1. **一个 ask 卡片在 `connect()` 时还开着，且属于另一个项目/会话** —— 这是 Task 1 那个 bug 的真实触发条件；测试必须断言 `clear()` 同时清空 `queue` 和 `drafts`（只清 queue 会留下悬空草稿）。
2. **一个白名单文件先缩水、后在旧额度内再涨回去** —— Task 2 的 stale-slack 规则必须让它红；只加 `--tighten` 而不加门禁判定等于没修。
3. **注册表删掉/改名一个 `MessageView` 字段，而 `types.ts` 的手抄副本没动** —— Task 3 的对账测试必须红；只断言「字段集相等」还不够，手抄副本把字段放宽成可选也必须被钉住。
4. **某个 ops 模块新增一个错误码但桌面端没有对应文案** —— Task 6 必须让服务端字面量 ⊆ 权威表、且桌面端 `Record<ErrorCode, MessageKey>` 穷尽，缺一个就红。
5. **在没装 textual 的解释器里 import 一个 TUI 叶子模块** —— Task 4 必须保证 `import zenagent.cli.tui.palette` 不加载 `zenagent.cli.tui.app`；用 `sys.modules` 断言，不要用耗时断言。

---

### Task 1: `useAskStore.clear()` 真的清空状态

**Files:**
- Modify: `desktop/src/state/stores.ts:504`
- Test: `desktop/tests/askStore.test.ts`（新建）

**Interfaces:**
- Consumes: `emptyAskDraft` from `desktop/src/state/askDraft.ts`（`emptyAskDraft(): AskDraft`）。
- Produces: `useAskStore.getState().clear()` 之后 `queue === []` 且 `drafts === {}`。`desktop/src/state/connectionSlice.ts:140` 的 `connect()` 依赖这个语义（每次连接前清空上一 runtime 的待答卡片）。

- [ ] **Step 1: 写失败测试**

`desktop/tests/askStore.test.ts`，照 `desktop/tests/askDraft.test.ts` 的风格（`node:test` + `node:assert/strict`，从 `../src/...` 相对导入）：

```ts
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { emptyAskDraft } from '../src/state/askDraft.ts'
import { useAskStore } from '../src/state/stores.ts'

test('clear empties the queue and the drafts', () => {
  const ask = { requestId: 'r1', questions: [] }
  useAskStore.getState().push(ask)
  useAskStore.getState().setDraft('r1', emptyAskDraft())
  useAskStore.getState().clear()
  const state = useAskStore.getState()
  assert.deepEqual(state.queue, [])
  assert.deepEqual(state.drafts, {})
})
```

- [ ] **Step 2: 跑测试确认它失败**

Run: `cd desktop && node --test tests/askStore.test.ts`
Expected: FAIL —— `queue` 仍有 1 条（`clear` 返回了对象但没调 `set`）。

- [ ] **Step 3: 修 `stores.ts:504`**

把 `clear: () => ({ queue: [], drafts: {} }),` 改成 `clear: () => set({ queue: [], drafts: {} }),`。上一行的 `useApprovalStore.clear`（`stores.ts:463`）已经是正确写法，照它。

- [ ] **Step 4: 跑测试确认通过**

Run: `cd desktop && node --test tests/askStore.test.ts`
Expected: PASS

- [ ] **Step 5: 跑桌面端全量门禁**

Run: `cd desktop && pnpm test && pnpm lint && pnpm build`
Expected: 全绿（`pnpm build` 含 `tsc --noEmit`）。

- [ ] **Step 6: 提交**

```bash
git add desktop/src/state/stores.ts desktop/tests/askStore.test.ts
git commit -m "fix(desktop): ask store clear() actually resets the queue"
```

---

### Task 2: 白名单真正「只许降」

**Files:**
- Modify: `scripts/check_architecture.py`（`_load_allowlist` 附近 + `_violations` + `main`）
- Modify: `docs/architecture/allowlist.json`（由 `--tighten` 改写）
- Test: `tests/test_architecture_gate.py`

**Interfaces:**
- Consumes: 现有 `_scan(roots, suffixes) -> dict[str, Measure]`、`Measure(lines, entries)`、`_load_allowlist() -> dict`。
- Produces:
  - 新违规类（走 `check()`，进 CI）：`SLACK = 10`；对每个白名单条目，`cap - measured > SLACK` 报 `"{path}: recorded at {cap} but is {n}: re-record with --tighten"`；代码文件 `measured <= DEFAULT_CAP`（或目录文件 `measured <= CATALOG_CAP`）报 `"{path}: allowlisted but under the cap: drop the entry"`。
  - 新 CLI 开关 `--tighten`：把每个保留条目的 cap 改写成 `measured + SLACK`，删掉已不超帽的条目（连同 `_notes.python` / `_notes.ts` 里同路径的说明），保留其余 `_notes` 原样，**不改动 `_readme`**；打印每一条改写/删除。`--tighten` 是手动命令，**不进 `check.sh`**（它会写文件）。

- [ ] **Step 1: 写失败测试**

在 `tests/test_architecture_gate.py` 追加四个用例（沿用现有 `run_gate(tmp_path)`；`--tighten` 用 `run_gate(root, *extra)` 之类的小扩展，或直接 `subprocess.run([sys.executable, str(SCRIPT), "--root", str(root), "--tighten"])`）。每个用例都先建 `(tmp_path / "zenagent")` 与 `(tmp_path / "docs" / "architecture")`，再写 `allowlist.json`：

```python
def _tree(tmp_path, files: dict[str, int], allowlist: dict) -> None:
    (tmp_path / "zenagent").mkdir()
    for name, lines in files.items():
        (tmp_path / "zenagent" / name).write_text("# line\n" * lines)
    (tmp_path / "docs" / "architecture").mkdir(parents=True)
    (tmp_path / "docs" / "architecture" / "allowlist.json").write_text(
        json.dumps(allowlist)
    )


def test_stale_slack_in_an_allowlist_entry_fails(tmp_path):
    _tree(tmp_path, {"legacy.py": 500}, {"python": {"zenagent/legacy.py": 900}, "ts": {}})
    result = run_gate(tmp_path)
    assert result.returncode == 1
    assert "re-record with --tighten" in result.stdout


def test_allowlist_entry_under_the_cap_is_dead_config(tmp_path):
    _tree(tmp_path, {"legacy.py": 500}, {"python": {"zenagent/legacy.py": 810}, "ts": {}})
    result = run_gate(tmp_path)
    assert result.returncode == 1
    assert "drop the entry" in result.stdout


def test_tighten_rewrites_caps_and_drops_dead_entries(tmp_path):
    _tree(
        tmp_path,
        {"legacy.py": 870, "small.py": 500},
        {"python": {"zenagent/legacy.py": 900, "zenagent/small.py": 810}, "ts": {}},
    )
    tighten = subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(tmp_path), "--tighten"],
        capture_output=True, text=True, check=False,
    )
    assert tighten.returncode == 0, tighten.stdout
    data = json.loads((tmp_path / "docs" / "architecture" / "allowlist.json").read_text())
    assert data["python"] == {"zenagent/legacy.py": 880}
    assert run_gate(tmp_path).returncode == 0


def test_tighten_preserves_other_notes(tmp_path):
    _tree(
        tmp_path,
        {"legacy.py": 870, "small.py": 500},
        {
            "python": {"zenagent/legacy.py": 900, "zenagent/small.py": 810},
            "ts": {},
            "_notes": {"_readme": "keep me", "python": {"zenagent/legacy.py": "payback"}},
        },
    )
    subprocess.run(
        [sys.executable, str(SCRIPT), "--root", str(tmp_path), "--tighten"],
        capture_output=True, text=True, check=False,
    )
    notes = json.loads(
        (tmp_path / "docs" / "architecture" / "allowlist.json").read_text()
    )["_notes"]
    assert notes["_readme"] == "keep me"
    assert notes["python"] == {"zenagent/legacy.py": "payback"}
```

- [ ] **Step 2: 跑测试确认失败**

Run: `uv run pytest tests/test_architecture_gate.py -q`
Expected: 4 个新用例 FAIL（`--tighten` 未识别 / 无 stale-slack 判定）。

- [ ] **Step 3: 实现 stale-slack 与 dead-entry 判定**

在 `check()` 里、`_violations` 之后追加一个 `_stale_allowlist_entries(files, allowlist)` 返回违规字符串列表。注意目录文件（`Measure.entries is not None`）按 entries 比较，代码文件按 lines 比较。

- [ ] **Step 4: 实现 `--tighten`**

`main()` 增加 `--tighten`（`action="store_true"`）。实现里读 `allowlist`、`_scan` 两个 root，写回 JSON（`indent=2`，保留 `ensure_ascii=False` 与末尾换行），打印改动摘要后 `return 0`。不要在 `--tighten` 时报常规违规。

- [ ] **Step 5: 跑测试确认通过**

Run: `uv run pytest tests/test_architecture_gate.py -q`
Expected: PASS（含原有 9 个用例）。

- [ ] **Step 6: 对真实仓库跑一次 `--tighten`**

Run: `python3 scripts/check_architecture.py --tighten`
Expected: 打印改动。当前实测状态：`zenagent/limits.py` 记录 963 / 实际 740（低于 800 → **条目被删除**）、`zenagent/app/chat.py` 899→873（保留，cap 改 883）、`zenagent/app/runtime.py` 863→848（保留，cap 改 858）；其余 4 条（`session.py` 840/833、`commands.py` 920/916、`views.py` 829/819、`tui/app.py` 822/822）额度 ≤10 不动。

- [ ] **Step 7: 确认门禁干净并提交**

Run: `python3 scripts/check_architecture.py && git diff --stat docs/architecture/allowlist.json`
Expected: `architecture budget: ok`，diff 只动 `limits.py`（删除）、`chat.py`、`runtime.py` 三个数字。

```bash
git add scripts/check_architecture.py tests/test_architecture_gate.py docs/architecture/allowlist.json
git commit -m "chore(gate): an allowlist entry may not keep stale headroom"
```

**注意（有意行为变更）**：从此任何白名单文件缩水超过 10 行都必须重跑 `--tighten`，否则 CI 红。这正是「只许降」的口径。

---

### Task 3: 手抄 wire 类型与注册表对账

**Files:**
- Test: `desktop/tests/wireTypeParity.test.ts`（新建）

**Interfaces:**
- Consumes: `desktop/src/rpc/types.ts`（手抄）与 `desktop/src/rpc/wire.gen.ts`（生成）。
- Produces: 一个纯文本对账测试，不改任何运行时类型。

**背景（执行者必读，不要「顺手删掉手抄类型」）**：`desktop/src/state/liveViews.ts:37,49,62,78` 会构造**部分**行（`{kind:'assistant', text, timestamp} as MessageView`），手抄类型把 21 个字段标成可选正是为了容纳这种「未落定的活行」。若直接 re-export 生成类型，`kind` 是联合类型而其余字段必填，`as` 断言会报 TS2352。**本任务只补对账，不动类型**；彻底去重留作后续（风险在 trace 页）。仓库的长期方向写在 `wire.gen.ts` 的生成头里——「migrate handwritten mirrors in types.ts to re-exports from here domain by domain」——本任务是为那个方向补上缺失的护栏。

- [ ] **Step 1: 写测试**

`desktop/tests/wireTypeParity.test.ts`：读两个文件文本，用正则 `export interface (\w+) \{([^}]*)\}` 抽出接口体，解析出 `字段名` 与 `是否可选`（`^\s*(\w+)(\?)?:`）。断言：

```ts
const TYPES = ['PromptResult', 'MessageView', 'ToolCallView', 'TranscriptNotice', 'DividerView']
// 手抄副本里允许比生成类型更宽松（活行未落定）的字段，冻结在此：
const LOOSENED: Record<string, string[]> = {
  MessageView: ['id','timestamp','steering','goal','skill_args','skill_body','thinking','thinking_started_at','thinking_seconds','model','provider','usage','duration_ms','first_token_at'],
  ToolCallView: ['id','diff','started_at'],
  DividerView: ['id','tokens_before','reason'],
  TranscriptNotice: ['source'],
  PromptResult: [],
}
```

1. 每个类型的字段名集合两边**完全相等**（注册表增删字段 → 红）。
2. 「生成里必填、手抄里可选」的字段集合**等于** `LOOSENED[type]`（新增放宽 → 红，强制做决定）。
3. `WorkspaceFile` 不在 `TYPES` 里（它是有意的判别联合细化，见 `types.ts:95-97`）。

- [ ] **Step 2: 跑测试确认通过（即当前状态就是对账成立）**

Run: `cd desktop && node --test tests/wireTypeParity.test.ts`
Expected: PASS。若 FAIL，说明字段集已经漂移——**停下来报告**，不要改 `types.ts` 去迁就测试。

- [ ] **Step 3: 验证测试真的会红**

临时在 `wire.gen.ts` 的 `MessageView` 里加一行 `zzz_probe: string`，跑测试，Expected: FAIL（字段集不等）；然后 `git checkout desktop/src/rpc/wire.gen.ts` 还原。

- [ ] **Step 4: 提交**

```bash
git add desktop/tests/wireTypeParity.test.ts
git commit -m "test(desktop): hand-written wire views must track the registry"
```

---

### Task 4: `cli/tui` 与 `cli/rpc` 的包 `__init__` 改懒加载

**Files:**
- Modify: `zenagent/cli/tui/__init__.py`
- Modify: `zenagent/cli/rpc/__init__.py`
- Test: `tests/test_layering.py`

**Interfaces:**
- Consumes: `zenagent/app/__init__.py` 的 PEP 562 先例（`_LAZY` 字典 + `__getattr__` + `__all__`）。
- Produces:
  - `zenagent.cli.tui`：`ZenAgentApp` → `zenagent.cli.tui.app`；`run_tui_session` → `zenagent.cli.tui.run`。
  - `zenagent.cli.rpc`：`PROTOCOL_VERSION` / `serialize_event` → `zenagent.cli.rpc.codec`；`RpcServer` → `zenagent.cli.rpc.server`；`main` → `zenagent.cli.rpc.cli`。
  - `import zenagent.cli.tui.palette` 不再加载 `zenagent.cli.tui.app`；`import zenagent.cli.rpc.protocol` 不再加载 `zenagent.cli.rpc.server`。

- [ ] **Step 1: 写失败测试**

`tests/test_layering.py` 目前只 import 了 `ast` / `importlib` / `Path`，先补 `import subprocess`、`import sys` 和 `REPO = Path(__file__).resolve().parents[1]`，再追加两个用例（子进程里断言 `sys.modules`，失败信息要带上 stderr）：

```python
def _import_probe(code: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-c", code], cwd=REPO, capture_output=True, text=True
    )


def test_tui_leaf_import_does_not_pull_the_app():
    result = _import_probe(
        "import sys, zenagent.cli.tui.palette;"
        "assert 'zenagent.cli.tui.app' not in sys.modules, 'app pulled in'"
    )
    assert result.returncode == 0, result.stderr


def test_rpc_protocol_import_does_not_pull_the_server():
    result = _import_probe(
        "import sys, zenagent.cli.rpc.protocol;"
        "assert 'zenagent.cli.rpc.server' not in sys.modules, 'server pulled in'"
    )
    assert result.returncode == 0, result.stderr
```

- [ ] **Step 2: 跑测试确认失败**

Run: `uv run pytest tests/test_layering.py -q`
Expected: 两个新用例 FAIL（`app pulled in` / `server pulled in`）。

- [ ] **Step 3: 改两个 `__init__.py`**

照 `zenagent/app/__init__.py`：模块级只留 `import importlib`、`_LAZY` 映射、`__all__` 与 `__getattr__(name)`（未命中抛 `AttributeError`）。保留原 docstring 的语义说明，把「eager re-export」改成「lazy re-export」并写明理由（叶子模块导入不应拉起整个前端）。

- [ ] **Step 4: 跑测试确认通过**

Run: `uv run pytest tests/test_layering.py -q`
Expected: PASS（含原有 5 个用例）。

- [ ] **Step 5: 确认导入成本真的降了**

Run: `uv run python -c "import sys, zenagent.cli.tui.palette; print(len([m for m in sys.modules if m.startswith('zenagent')]))"`
Expected: 远小于 202（基线：202/294）。

- [ ] **Step 6: 跑全量门禁并提交**

Run: `bash scripts/check.sh`
Expected: 全绿（`from zenagent.cli.tui import ZenAgentApp, run_tui_session` 与 `from zenagent.cli.rpc import RpcServer` 等 30+ 个导入点必须仍然工作）。

```bash
git add zenagent/cli/tui/__init__.py zenagent/cli/rpc/__init__.py tests/test_layering.py
git commit -m "refactor(cli): lazy package re-exports for tui and rpc"
```

---

### Task 5: 工具协议只从 `agent.protocol` 取

**Files:**
- Modify（23 处 import，逐个替换）:
  `zenagent/extensions.py:28`、`zenagent/mcp/manager.py:18`、`zenagent/skills.py:35`、`zenagent/agent/subagents_runtime.py:27`、`zenagent/tools/desktop.py:27`、`zenagent/tools/todo.py:34`、`zenagent/agent/result_budget.py:27`、`zenagent/tools/github.py:25`、`zenagent/tools/search.py:26`、`zenagent/tools/read_image.py:21`、`zenagent/tools/fs.py:22`、`zenagent/agent/timeouts.py:15`、`zenagent/tools/lsp.py:23`、`zenagent/tools/_result.py:10`、`zenagent/cli/render.py:19`、`zenagent/tools/wait.py:14`、`zenagent/tools/bash.py:29`、`zenagent/tools/web/tools.py:10`、`zenagent/agent/registry.py:22`、`zenagent/tools/memory.py:16`、`zenagent/tools/task.py:30`、`zenagent/app/journal.py:29`、`zenagent/app/rewind.py:17`
- Test: `tests/test_layering.py`

**Interfaces:**
- Consumes: `zenagent.agent.protocol` 导出 `AgentTool`、`ToolContext`、`ToolResultAgent`（`protocol.py:20-22`）。
- Produces: `zenagent/agent/loop.py` 不再被任何模块当作工具协议的来源（它自己仍从 `protocol` import，见 `loop.py:40`）；`zenagent/mcp/**` 不再 import `zenagent.agent.*`。

- [ ] **Step 1: 写失败测试**

在 `tests/test_layering.py` 追加两个用例（AST 扫描，照文件里已有的 `_imported_modules` / `_py_sources` 工具）：

```python
def test_tool_protocol_is_never_imported_from_loop():
    """agent/protocol.py 是扩展面唯一 import 目标（docs/architecture.md）。"""
    for path in (APP_DIR.parent).rglob("*.py"):
        if path.name == "loop.py" and path.parent.name == "agent":
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.ImportFrom) and node.module == "zenagent.agent.loop":
                bad = {a.name for a in node.names} & {"AgentTool", "ToolContext", "ToolResultAgent"}
                assert not bad, f"{path} imports {bad} from agent.loop"

def test_mcp_never_imports_upward():
    for name, src in _py_sources(APP_DIR.parent / "mcp").items():
        mods = _imported_modules(src)
        assert not any(m.startswith(("zenagent.app", "zenagent.cli", "zenagent.agent")) for m in mods)
```

- [ ] **Step 2: 跑测试确认失败**

Run: `uv run pytest tests/test_layering.py -q`
Expected: 两个新用例 FAIL（23 处 + `mcp/manager.py`）。

- [ ] **Step 3: 改 23 处 import**

把 `from zenagent.agent.loop import AgentTool, ToolResultAgent` 之类改成 `from zenagent.agent.protocol import ...`（只改模块路径，名字与顺序不变；`timeouts.py` / `result_budget.py` 的 `TYPE_CHECKING` 块内同样改）。

- [ ] **Step 4: 跑测试确认通过**

Run: `uv run pytest tests/test_layering.py -q`
Expected: PASS

- [ ] **Step 5: 跑全量门禁并提交**

Run: `bash scripts/check.sh`
Expected: 全绿（mypy 会重新检查这 23 个模块里的一部分，注意不要因此新增棘轮条目；若某个模块因改名暴露类型错误，**修模块，不要加 override**）。

```bash
git add -u zenagent tests/test_layering.py
git commit -m "refactor(agent): the tool protocol is imported from agent.protocol"
```

---

### Task 6: RPC 错误码单一来源

**Files:**
- Modify: `zenagent/cli/rpc/protocol/_core.py`（加 `ERROR_CODES`）
- Modify: `zenagent/cli/rpc/protocol/__init__.py`（在 `from ..._core import (...)` 块里补 `ERROR_CODES`——`gen_rpc_ts.py` 走 `protocol.ERROR_CODES`，不补则取不到）
- Modify: `scripts/gen_rpc_ts.py`（`generate()` 里追加导出）
- Modify: `desktop/src/i18n/errors.ts`（`CODE_KEYS` 改成穷尽 `Record`）
- Modify: `desktop/src/i18n/messages.ts`（补 11 个缺失键的 zh + en）
- Test: `tests/test_rpc_error_codes.py`（新建）

**Interfaces:**
- Consumes: 现有 `error_frame(request_id, message, code, params=None)` 与 `Refusal(message, *, code=None)`（`zenagent/cli/rpc/errors.py`）。
- Produces:
  - `zenagent.cli.rpc.protocol.ERROR_CODES: tuple[str, ...]` —— 权威表。
  - `wire.gen.ts` 新增 `export const ERROR_CODES = [...] as const` 与 `export type ErrorCode = (typeof ERROR_CODES)[number]`（由 `gen_rpc_ts.py` 生成，`--check` 覆盖）。
  - `desktop/src/i18n/errors.ts`：`const CODE_KEYS: Record<ErrorCode, MessageKey>`（缺一个键 → `tsc` 红）。

- [ ] **Step 1: 写失败测试**

`tests/test_rpc_error_codes.py`。收集规则（照 `tests/test_layering.py` 的 AST 风格）：遍历 `zenagent/cli/rpc/**/*.py` 的每个 `ast.Call`，当 `func` 是 `error_frame` 时取第 3 个位置参数或 `code=` 关键字参数、当 `func` 是 `Refusal` 时取 `code=` 关键字参数；只收 `ast.Constant` 且 `isinstance(value, str)` 的字面量（`errors.py:105` 传的是变量，天然被跳过）。

```python
def test_every_emitted_code_is_declared():
    assert emitted_codes() <= set(protocol.ERROR_CODES)

def test_no_client_key_is_unknown_to_the_server():
    errors_ts = REPO / "desktop" / "src" / "i18n" / "errors.ts"
    keys = set(re.findall(r"'([a-z_]+)':\s*'rpc\.error\.", errors_ts.read_text()))
    assert keys <= set(protocol.ERROR_CODES)
```

- [ ] **Step 2: 跑测试确认失败**

Run: `uv run pytest tests/test_rpc_error_codes.py -q`
Expected: FAIL（`ERROR_CODES` 不存在）。

- [ ] **Step 3: 加 `ERROR_CODES`**

在 `protocol/_core.py` 加 `ERROR_CODES: tuple[str, ...]`，内容为 Step 1 扫描出的全部字面量（当前 24 个 `code="..."` + 位置参数 `no_project` / `terminal_failed`，去重）。加一行注释说明它是 wire 契约的一部分、由 `gen_rpc_ts.py` 生成到桌面端。

- [ ] **Step 4: 跑测试确认服务端侧通过**

Run: `uv run pytest tests/test_rpc_error_codes.py -q`
Expected: `test_every_emitted_code_is_declared` PASS；`test_no_client_key_is_unknown_to_the_server` 可能 FAIL（`mode_failed` 是客户端死键）——下一步处理。

- [ ] **Step 5: 生成器输出 `ERROR_CODES`**

在 `scripts/gen_rpc_ts.py` 的 `generate()` 末尾追加 `ERROR_CODES` 常量与 `ErrorCode` 类型导出，然后 `uv run python scripts/gen_rpc_ts.py`（不带 `--check`）重生成 `wire.gen.ts`。

- [ ] **Step 6: 桌面端改成穷尽映射 + 补文案**

`errors.ts`：`import type { ErrorCode } from '../rpc/wire.gen.ts'`，`const CODE_KEYS: Record<ErrorCode, MessageKey> = {...}`；删掉 `mode_failed`（服务端不产出）。`messages.ts` 补齐缺失键的 zh 与 en（zh 在 `rpc.error.*` 段 ~92-110 行，en 在 ~486 行段），文案照相邻条目的口吻（`'{op} 失败，详情见服务端日志'` / `'The {op} failed; see the server log'`）。

- [ ] **Step 7: 全量门禁**

Run: `bash scripts/check.sh && cd desktop && pnpm test && pnpm lint && pnpm build`
Expected: 全绿（`gen_rpc_ts.py --check` 新鲜、`locale.test.ts` zh/en parity、`tsc` 穷尽）。

- [ ] **Step 8: 提交**

```bash
git add zenagent/cli/rpc/protocol/_core.py scripts/gen_rpc_ts.py desktop/src/rpc/wire.gen.ts desktop/src/i18n/errors.ts desktop/src/i18n/messages.ts tests/test_rpc_error_codes.py
git commit -m "fix(rpc): one error-code table drives the client dictionary"
```

---

### Task 7: `import_graph.py` 加 `--runtime`

**Files:**
- Modify: `scripts/import_graph.py`（`parse_file` / `build_graph` / `main`）
- Test: `tests/test_import_graph.py`（新建）

**Interfaces:**
- Consumes: 现有 `parse_file(mod, path) -> list[str]`（用 `ast.walk`，把函数体与 `TYPE_CHECKING` 块里的 import 也算成边）。
- Produces: `iter_import_nodes(tree, *, runtime: bool) -> Iterator[ast.Import | ast.ImportFrom]` —— `runtime=True` 时只遍历模块级语句（含 `try`/`with`/`if` 的 body），跳过 `if TYPE_CHECKING:` 分支与任何 `FunctionDef`/`AsyncFunctionDef`/`ClassDef` 体；`parse_file(mod, path, *, runtime=False)`；CLI `--runtime`；`build_graph(runtime=False)`。默认行为不变（HTML/JSON 保持向后兼容）。

- [ ] **Step 1: 写失败测试**

`tests/test_import_graph.py`，直接测纯函数（不碰文件系统、不碰全局 `MODULES`）。`scripts/` 不是包，用 `importlib.util` 按路径加载：

```python
import ast
import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "import_graph.py"
_spec = importlib.util.spec_from_file_location("import_graph", SCRIPT)
import_graph = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(import_graph)

SRC = """
import a.b
from zenagent.x import y
if TYPE_CHECKING:
    from zenagent.types import T
def f():
    from zenagent.app import chat
class C:
    import os
"""


def _modules(runtime: bool) -> set[str]:
    out = set()
    for node in import_graph.iter_import_nodes(ast.parse(SRC), runtime=runtime):
        if isinstance(node, ast.ImportFrom):
            out.add(node.module)
        else:
            out.update(alias.name for alias in node.names)
    return out


def test_runtime_skips_type_checking_and_function_bodies():
    assert _modules(runtime=True) == {"a.b", "zenagent.x"}


def test_default_keeps_every_import():
    got = _modules(runtime=False)
    assert {"a.b", "zenagent.x", "zenagent.types", "zenagent.app", "os"} <= got
```

- [ ] **Step 2: 跑测试确认失败**

Run: `uv run pytest tests/test_import_graph.py -q`
Expected: FAIL（`iter_import_nodes` 不存在）。

- [ ] **Step 3: 实现 `iter_import_nodes` 并接进 `parse_file` / `build_graph` / `main`**

`parse_file` 改为 `for node in iter_import_nodes(tree, runtime=runtime):`；`build_graph(runtime: bool = False)` 透传；`main()` 加 `--runtime`，`stats` 里加一个 `"runtime": bool` 字段。

- [ ] **Step 4: 跑测试 + 确认真实数字**

Run: `uv run pytest tests/test_import_graph.py -q` → PASS
Run: `python3 scripts/import_graph.py --runtime`
Expected: `cycle groups: 6`（TUI 31 / cli.rpc 5 / tools.web 4 / 三个 2-环），**`app/` 不再出现在环里**。

- [ ] **Step 5: 提交**

```bash
git add scripts/import_graph.py tests/test_import_graph.py
git commit -m "chore(scripts): import_graph can report import-time cycles only"
```

---

### Task 8: `docs/architecture.md` 对齐现状

**Files:**
- Modify: `docs/architecture.md`

**Interfaces:**
- Consumes: Task 4/5/6 的最终形态。
- Produces: 文档与代码一致；不改任何代码。

- [ ] **Step 1: 改协议版本**

`docs/architecture.md:69` 的 `PROTOCOL_VERSION = 3` → `4`。

- [ ] **Step 2: 补分层事实**

在「规则」段（`:26-27`）补两条现在由 `tests/test_layering.py` 钉住的事实：工具协议只从 `agent/protocol.py` 取；`cli/tui`、`cli/rpc` 的包 re-export 是懒加载（叶子模块导入不拉起整个前端）。在「模块职责速览」里 `zenagent/mcp/` 一行补「不 import `agent`」。

- [ ] **Step 3: 提交**

```bash
git add docs/architecture.md
git commit -m "docs: architecture notes match the protocol version and the layering tests"
```

---

## 不在本计划范围（明确排除）

| 项 | 原因 |
|---|---|
| `tools/automations.py` → `app.automation_*` 的向上依赖（4 条边） | 需要一次真正的依赖反转（把 `Schedule`/`effective_anchor` 下沉到中立模块 + 运行期调用走注册表），会改 automations 的行为面；评审定级 MODERATE、low urgency。**加规则前必须先修，否则 `test_tools_never_import_app` 一加就红**——所以本计划刻意不加这条规则。 |
| `ChatController`（41 public / WMC 169）、`Runtime`（60 self 属性）拆分 | 属 [2026-11-27 架构门禁 spec](../specs/2026-11-27-architecture-gate-design.md) 的后续独立任务。 |
| 3 个 god 组件（`TaskDetailPage` 690 行、`SettingsPage`、`SidebarCoding`） | 都在 800 行以下，LOC 门禁看不见；需要单独的设计。 |
| 11 个 UI 文件绕过 slice 直连 RPC、`is-running` 四处状态、transcript 窗口重复 | MODERATE，各 2 小时～半天；与本计划无接口耦合。 |
| mypy 棘轮 paydown 计数（60 模块 / 18.8k LOC） | 只需在 `check.sh` 加一个 report-only 计数（照 `check_i18n.py` 的模式），但会改门禁输出格式；单独提交更清楚。 |
| E2E mock 的类型绑定（`desktop/src/dev/` 1752 行） | 3 小时，独立任务。 |
| i18n 孤儿键清理（TUI 273/717、GUI 239/852） | 需逐条确认「是否 load-bearing」，脚本自身警告过。 |
| 刷新过期的项目知识卡（仍把 Swarm/Zen 列为现存模块） | 知识卡在 Qoder 知识库里，不在仓库内；走 repowiki 工具，不在本计划。 |
| CHANGELOG 的「架构图」小节 | 治理规则要求每个**版本**条目都写；本计划的改动尚未发版，属发版提交时的义务。 |

## 执行前置

- 按仓库约定在 worktree 里做（`superpowers:using-git-worktrees`，落点 `.agents/worktrees/<name>`）；合并与 `scripts/check_worktrees.py --apply` 等用户明确要求。
- 每个任务结束跑 `bash scripts/check.sh`（Python 侧）+ `cd desktop && pnpm test && pnpm lint && pnpm build`（桌面侧，Task 1/3/6 需要）。
