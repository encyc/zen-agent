# 架构门禁换尺子（shape gate）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 用「类表面积 + 函数复杂度 + 模块导出面 + 循环依赖」四把尺子取代 LOC 代码行数门禁，`budget.json` 取代 `allowlist.json`，白名单按被测对象登记、只许降。

**Architecture:** 新建 `scripts/check_shape.py`（stdlib only AST 扫描器：类闭包指标、函数 CX/行数、TS 导出计数、catalog 条目判定、SCC 环判定，复用 `scripts/import_graph.py` 的解析原语）；`check.sh` / `release-check.sh` 的架构步换成它；`docs/architecture/budget.json` 登记存量基线；删 `check_architecture.py` 与 `allowlist.json`。

**Tech Stack:** Python 3.11+ stdlib（ast/json/argparse），pytest；无第三方依赖。

**Spec:** [docs/superpowers/specs/2026-11-27-architecture-gate-design.md](../specs/2026-11-27-architecture-gate-design.md)（本分支随计划一并提交；spec 与计划冲突处以下文「与 spec 的偏差」为准）

## 与 spec 的偏差（重实测导致，已在数字上复核）

spec 写于 2026-11-27，至 2026-12-05 代码已漂移。按 spec 自己的规则「阈值取实测值，不取整关口」重新实测（原型脚本核对过）：

1. **环从 3 组变 5 组**（app/* 巨环 10→30 模块；新增 mcp.builtin↔mcp.config、cli.rpc.host↔ops_project 两组 2-模块环）。基线按 5 组登记。
2. **类基线换人**：`Runtime` 闭包口径 23/26/97，低于全部阈值，不再入表；`RpcServer`（cli/rpc/server.py，WMC 553）超 wmc 阈值入表。入表 4 类 = ZenAgentApp 80/29/248、ChatController 43/21/112、RpcHost 4/10/266、RpcServer 10/17/553（阈值 public≥40 / attrs≥40 / wmc≥250 保持 spec 原值）。
3. **函数基线 14 条**（cx>30），**TS 导出基线 4 条**（>25，新增 automationsView.ts 26）。**总条目 27 > spec 的 ≤25**。原因不是口径错，是真实债务增长（spec 的停止条件是防误报，这 27 条逐条核实过均为真实结构病）。如实登记，不砍列表凑数；醒目报告给用户裁决。
4. **cycles 存 `{members, edges}`**（spec 的 JSON 形状只写成员列表，但其失败条件 c「环内边数增长」没有边基线就无法判定——按 spec「留给 builder 的自由度」调整形状）。
5. **catalog 逃逸守卫**：删 LOC 行数口径后，字典里塞逻辑会因占比跌破 85% 而「退出 catalog 口径」从而完全脱管（700 条目+500 逻辑行的文件两把尺都碰不到）。新门禁补一条：条目≥50 且占比<85% 且总行数>800 即违规。这是 spec 约束 1「catalog 口径原样保留」的原意。
6. **`check_architecture.py` 删除**（spec 交付物表漏列）：LOC 口径删除后它只剩 catalog 测量这一件事，而那件事搬进 check_shape.py；留着它会引用已删除的 allowlist.json 直接崩。

## Global Constraints

- stdlib only；Python 3.11+；`scripts/check.sh` 是唯一门禁入口（CI=本地），`scripts/release-check.sh` 同口径。
- 计数规则（写死在 check_shape.py 文档串，防漂移）：分支节点 = `if/for/async for/while/ifexp/except handler/with/async with/assert/BoolOp/comprehension/try`（各计 1，BoolOp 与 try 整体计 1）；`lines` = `end_lineno - lineno + 1`；`attrs` = 闭包内所有方法体 `self.X = ...` 与 `self.X: T` 的 X 名字并集；方法按名字去重（子类覆盖算一次，WMC 取子类那份）。
- 闭包递归只进本包内基类（按 `bases` 的简单名在本包类表匹配），外部基类（Textual/Typer/pydantic/ABC…）即停。
- 阈值常数：类 `public>=40 / attrs>=40 / wmc>=250`；TS 导出 `>25`；catalog `CAP=800 / MIN_ENTRIES=50 / ENTRY_RATIO=0.85`；`SLACK=10`。
- budget.json 顶层只允许 `classes/functions/exports/cycles/catalogs/_notes`，裸键报错。
- 只许降：任一登记值被实测超过即失败；登记值-实测值 > SLACK 即「过期余量」失败；对象消失/跌破阈值即「死条目」失败。`--update` 只缩既有条目并打印 diff，**永不新增条目、永不放宽**；新增超阈对象必须手工登记并在 `_notes` 写原因。
- 不重构任何被登记的业务代码；不动 mypy 棘轮。
- 提交结构沿用 spec §4：提交 A=扫描器+自测；提交 B=换门禁入口+删 LOC+文档；提交 C=只登记基线（可独立 `git show` 验证「只登记、不改代码」）。

## Review Focus

1. **catalog 逃逸**：700 条目 + 500 逻辑行的字典在无 LOC 门禁后必须仍被判红（守卫见偏差 5）→ Task 2 单测 + Task 3 端到端用例。
2. **闭包递归遇外部基类**：基类是 Textual/ABC 时必须停止而非崩溃或误并 → Task 1 单测。
3. **同名类**：两个模块各有 `Foo` 时按全限定名各是各的对象，不得串表 → Task 1 单测。
4. **环内边数增长**：成员集合不变、内部多一条 import 边必须红并打印新增边 → Task 2 单测。
5. **新巨型函数不红**：函数门禁是纯棘轮（spec 设计如此），新增 cx 100 的函数不在约束内——用例钉住这是**有意行为**而非漏测 → Task 3 端到端用例。

---

### Task 1: check_shape.py 测量核心（类闭包 + 函数 + TS 导出 + catalog + 环）

**Files:**
- Create: `scripts/check_shape.py`
- Modify: `scripts/import_graph.py`（`scan_modules` / `build_graph` 加 `root: Path | None = None` 参数，缺省仍用模块级 `REPO`；`resolve_import` 改为从传入的 modules 字典解析，保持 `parse_file` 签名向后兼容）
- Test: `tests/test_check_shape.py`

**Interfaces:**
- Consumes: `import_graph.scan_modules(root)`、`import_graph.parse_file(mod, path)`、`import_graph.tarjan_scc(nodes, adj)`。
- Produces（Task 2/3/4 依赖，签名固定）:
  - `BRANCH_NODES: tuple[type, ...]`
  - `class ClassMetric(NamedTuple): public: int; attrs: int; wmc: int`
  - `class FunctionMetric(NamedTuple): cx: int; lines: int`
  - `measure_python_classes(root: Path) -> dict[str, ClassMetric]`（键=全限定名 `zenagent.cli.tui.app.ZenAgentApp`；扫 `zenagent/`）
  - `measure_python_functions(root: Path) -> dict[str, FunctionMetric]`（键=`相对路径::qualname`，如 `zenagent/cli/repl.py::repl`、`zenagent/cli/rpc/ops_session.py::SessionOps._session_op`；扫 `zenagent/` **与 `tests/`**）
  - `count_ts_exports(root: Path) -> dict[str, int]`（键=相对路径；扫 `desktop/{src,e2e,tests}`，跳 `*.gen.ts`/`node_modules`）
  - `measure_catalogs(root: Path) -> dict[str, tuple[int, int | None]]`（键=相对路径，值=`(lines, entries|None)`；判定规则与正则从 `check_architecture.py` 原样搬：`_PY_ENTRY`/`_TS_ENTRY`/`CATALOG_MIN_ENTRIES`/`CATALOG_ENTRY_RATIO`）
  - `module_sccs(root: Path) -> list[set[str]]`（`len>1` 的 SCC，成员为点分模块名）
  - `scc_edge_count(scc: set[str], root: Path) -> int`（SCC 成员之间的 import 边数）

- [ ] **Step 1: 写失败测试**（`tests/test_check_shape.py`，进程内直调，AST fixture 用 `tmp_path` 写源码再量）

```python
def test_closure_counts_mixin_methods(tmp_path):
    # Base 在别的文件、Sub 继承它：public/wmc 按闭包合并，方法名去重
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "base.py").write_text(
        "class Base:\n"
        "    def alpha(self):\n"
        "        if x:\n"
        "            pass\n"
        "    def beta(self): pass\n"
    )
    (tmp_path / "pkg" / "sub.py").write_text(
        "from .base import Base\n"
        "class Sub(Base):\n"
        "    def alpha(self): pass\n"   # 覆盖：算一次，WMC 取子类这份(0)
        "    def gamma(self): pass\n"
    )
    metrics = measure_python_classes(tmp_path)
    sub = metrics["pkg.sub.Sub"]
    # 闭包合并 {alpha, beta, gamma}：public=3；Sub.alpha 覆盖 Base.alpha 算一次，
    # wmc 取子类那份(0) + beta 的 1 + gamma 的 0 = 1；无 self 属性赋值 attrs=0。
    assert sub.public == 3
    assert sub.wmc == 1
    assert sub.attrs == 0
```

另需覆盖：外部基类停止（`class W(Textual.Widget)` 不崩、不并入）、同名类两个模块各自成键、`self.x = 1`/`self.y: int` 的 attrs 并集、函数嵌套 qualname（`Class.method` / `outer.inner`）、`count_ts_exports` 只数 `export (default)?(async)?(function|const|let|class|type|interface|enum)`、catalog 判定（≥50 条目且占比≥85% → entries；否则 None）、`scc_edge_count`（两模块互引=2 边）。

- [ ] **Step 2: 跑测试确认失败** — `uv run pytest tests/test_check_shape.py -q` → FAIL (ImportError: check_shape)
- [ ] **Step 3: 实现测量核心**（`scripts/check_shape.py`：文档串写死计数规则；`import_graph.py` 加 `root` 参数的最小 diff）
- [ ] **Step 4: 跑测试确认通过** — `uv run pytest tests/test_check_shape.py -q` → PASS
- [ ] **Step 5: 真仓库冒烟** — `python3 -c "import sys; sys.path.insert(0,'scripts'); import check_shape as cs; m=cs.measure_python_classes(cs.REPO); print(m['zenagent.cli.tui.app.ZenAgentApp'])"` → public=80（与原型实测一致即认）
- [ ] **Step 6: Commit A** — `git add scripts/check_shape.py scripts/import_graph.py tests/test_check_shape.py && git commit -m "feat(scripts): shape-gate measuring core (classes/functions/exports/catalogs/cycles)"`

### Task 2: budget.json 加载、五类判定、--report/--update、CLI

**Files:**
- Modify: `scripts/check_shape.py`
- Test: `tests/test_check_shape.py`（追加）

**Interfaces:**
- Consumes: Task 1 全部测量函数。
- Produces:
  - `BUDGET_SECTIONS = ("classes", "functions", "exports", "cycles", "catalogs", "_notes")`
  - `load_budget(root: Path) -> dict`（缺失文件 → 空预算）
  - `check(root: Path | None = None) -> list[str]`（违规列表，空=干净；全部判定走它）
  - `report(root: Path | None = None) -> str`（--report：打印超阈对象与建议登记值，不写文件）
  - `update_budget(root: Path | None = None) -> int`（--update：只缩既有条目/删死条目，打印 diff，永不新增）
  - `main()`：`--root` / `--report` / `--update`

- [ ] **Step 1: 写失败测试**（追加到 `tests/test_check_shape.py`，每类门禁一条失败/一条通过 + stray key + 过期余量 + 死条目 + --update 缩减并打印 diff、拒绝新增 + 环三失败条件：新环/成员变大/边数增长 + catalog 逃逸守卫）。fixture 模式：`tmp_path` 下造 `zenagent/`、`docs/architecture/budget.json`，直调 `check(tmp_path)` 断言违规文案子串。
- [ ] **Step 2: 跑测试确认失败**（新用例全红）
- [ ] **Step 3: 实现** — 判定语义：
  - classes：闭包指标任一 > 登记值 → 失败；超阈无条目 → 失败（提示手工登记）；全指标跌破阈值 → 死条目；`登记-实测 > SLACK` → 过期余量。
  - functions：`cx`/`lines` 同上（无全局阈值——新巨型函数不红是有意行为）。
  - exports：计数 > 登记值失败；`>25` 无条目失败；`≤25` 死条目。
  - cycles：当前 SCC 与基线匹配——基线没有的 SCC → 新环失败；基线组成员全落进一个更大的当前 SCC → 成员变大失败；成员集不变但 `scc_edge_count` > 登记边数 → 边增长失败；基线组分裂成多个 SCC → 允许（--update 收缩基线）。
  - catalogs：entries > cap（登记或默认 800）失败；**条目≥50 且占比<85% 且行数>800 → 逃逸失败**。
  - stray 顶层键失败。
- [ ] **Step 4: 跑测试确认通过**；**真仓库 --report 冒烟**：`python3 scripts/check_shape.py --report | head -30` → 打印 4 类/14 函数/4 导出/5 环
- [ ] **Step 5: Commit A 收尾**（与 Task 1 同属提交 A：`git commit --amend` 不行就正常追加）——此处直接 `git add -A && git commit -m "feat(scripts): shape-gate verdicts, --report/--update"`（提交数按 spec 是三个主提交，Task1+2 合为提交 A 的两次 commit 即可，最终 squash 与否不影响验收；**保持 spec 语义：基线登记是独立提交**）

### Task 3: 换门禁入口、删 LOC 口径、重写端到端测试、文档

**Files:**
- Modify: `scripts/check.sh:30`（`python3 scripts/check_architecture.py` → `python3 scripts/check_shape.py`）
- Modify: `scripts/release-check.sh:98-101`（同上，文案 "architecture budget: within allowlist" → "architecture shape: within budget"）
- Delete: `scripts/check_architecture.py`、`docs/architecture/allowlist.json`
- Rewrite: `tests/test_architecture_gate.py`（子进程 `--root` 端到端；旧 14 用例全部替换）
- Modify: `docs/architecture.md`（§效率与门禁、§对应测试两处）、`docs/README.md:71`（目录表行）、`docs/guide/i18n.md:70`（脚本名）
- Test: `tests/test_architecture_gate.py`

**Interfaces:**
- Consumes: Task 2 的 CLI（`--root` 子进程模式与旧门禁测试同构）。
- Produces: 端到端钉住 spec 验收标准 2/3/4/5/6。

- [ ] **Step 1: 重写端到端测试**（先写，红）。必含：
  - 各门禁失败用例：类多一个公开方法、函数 cx+1、导出 +1、新增一个环（spec 验收 2）；
  - **绕过测试**（spec 验收 3）：`ZenAgentApp` 形状的类（继承 mixin、闭包超阈）登记在基线，把某个公开方法搬进新建 mixin 文件 → 闭包计数不变 → 门禁输出与搬家前完全一致；
  - **误报测试**（spec 验收 4）：`RpcHost` 形状（wmc 266、public 4）按实测登记 → 绿，输出无它；
  - **LOC 已删**（spec 验收 5）：801 行普通 .py 无条目 → 绿；
  - catalog 按条目计量 + 逃逸守卫（spec 验收 6 的代码侧）+ stray key + --update 端到端（缩+diff+不新增）+ **新巨型函数不红**（Review Focus 5）。
- [ ] **Step 2: 跑端到端确认失败**（check.sh 仍指旧脚本 → 至少入口相关用例红）
- [ ] **Step 3: 换两个入口脚本、删两文件、改三处文档**（architecture.md 的门禁段落改成四把尺子的口径与阈值；i18n.md 只换脚本名，口径文字不动）
- [ ] **Step 4: 端到端 + 单测全绿** — `uv run pytest tests/test_architecture_gate.py tests/test_check_shape.py -q`（此时真仓库 check_shape 会因未登记基线而红——预期，提交 B 单独看是红的，提交 C 补上）
- [ ] **Step 5: Commit B** — `git add -A && git commit -m "feat(scripts)!: replace LOC gate with shape gate (classes/functions/exports/cycles)"`

### Task 4: 登记存量基线（提交 C，只动 budget.json）

**Files:**
- Create: `docs/architecture/budget.json`

**Interfaces:**
- Consumes: `python3 scripts/check_shape.py --report`。

- [ ] **Step 1: 生成基线** — `python3 scripts/check_shape.py --report`，把建议值誊进 `budget.json`（键序：classes/functions/exports/cycles/catalogs；`_notes._readme` 说明「只许降 + --update 收缩 + 新增需写原因」，每条登记配一句原因）。
- [ ] **Step 2: 核对** — `python3 scripts/check_shape.py` → 绿；条目数与计划「偏差 3」一致（27 条：类 4、函数 14、导出 4、环 5、catalog 0）；若实测与本文档数字不符，以实测为准并在提交信息注明。
- [ ] **Step 3: 只登记验证** — `git diff --stat HEAD` 只出现 `docs/architecture/budget.json`；`git show --stat` 确认无代码改动。
- [ ] **Step 4: Commit C** — `git add docs/architecture/budget.json && git commit -m "chore(architecture): register shape-gate baseline (27 entries; 5 cycles, 4 classes, 14 functions, 4 exports)"`

### Task 5: 全量验收

- [ ] `bash scripts/check.sh` 全绿（含 uv sync / ruff / mypy / shape gate / wire types / worktrees / pytest）
- [ ] `bash scripts/release-check.sh` 全绿（含 build 与双 venv 安装验证；耗时较长属预期）
- [ ] `uv run pytest -q` 全绿
- [ ] 确认 `git log --oneline` 呈现：扫描器 → 换门禁 → 只登记基线（+计划/spec 文档提交在最前）
- [ ] 向用户报告：27>25 偏差、Runtime→RpcServer 换位、5 组环的现状，等待裁决是否收紧

## Self-Review 记录

- spec §设计 1a/1b/1c、§2、§3、§4 交付物、§5 基线、§验收 1–6 → Task 1–5 逐条对上；偏差 1–6 有专段。
- 类型一致性：`ClassMetric/FunctionMetric` 字段名、键格式（全限定类名 / `relpath::qualname`）在 Task 1 定义、Task 2/3/4 沿用。
- Review Focus 5 条各有钉住用例（Task 1 单测 ×3、Task 2 单测 ×1、Task 3 端到端 ×1）。
- 比例：计划约 200 行 < spec 232 行，未把代码写成transcript。
