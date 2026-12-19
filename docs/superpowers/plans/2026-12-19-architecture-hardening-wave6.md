# ZenAgent Architecture Hardening Wave 6 Implementation Plan — Governance Facts and Gate Coverage

**Goal:** 关闭 P1-9 的主要假阳性：明确唯一事实源、把 `zenagent/bot` 纳入现行架构叙事、修正过期命令数、让未登记的超阈函数直接判红、并把 `[bot]` extra 与 Python 3.12 纳入 CI、发布前重跑门禁。

**Spec:** [2026-12-18 架构评估](../../reviews/2026-12-18-architecture-assessment.md) — P1-9。

## Global Constraints

- 只改当前 worktree；TDD 对新门禁行为先写 RED。不要抬高或偷偷放宽既有预算；新登记现有超阈函数只是把既定债务纳入棘轮。
- 不重写/重建 2026-11-14 的 `docs/arch-gov` 历史快照；按报告建议明确标 SUPERSEDED 并移出主链路。
- 不改历史 plan/review 中当年的数字；只改现行文档（README、README.zh-CN、file-map、rpc-sdk、frontend-matrix、architecture）。
- CI 改动必须仍是合法 YAML；`uv sync --extra cli --extra bot --dev` 本地实测通过后保留。

## Task 1: 架构事实源与现行文档

**Files:**
- Modify: `docs/architecture.md`, `docs/README.md`, `docs/arch-gov/brief.md`
- Add: `docs/arch-gov/README.md`, `tests/test_architecture_docs.py`
- Modify: `README.md`, `README.zh-CN.md`, `docs/reference/file-map.md`, `docs/guide/rpc-sdk.md`, `docs/frontend-matrix.md`, `tests/test_docs_commands.py`

**Work:**
1. `docs/architecture.md`：标题「六层」→「七层」；层图在 `cli/` 与 `app/` 之间加 `bot/`（gateway · router · triggers · delegation · approvals · store）；依赖顺序说明补 `cli → bot → app → tools → agent → providers → types/events`；模块表加 `zenagent/bot/` 行；门禁说明改“函数 cx>30 未登记直接红”；架构图资产段把旧 arch-gov 标 SUPERSEDED 并与现行 budget/check_shape/import_graph 区分。
2. `docs/arch-gov/README.md` 顶部明确 `SUPERSEDED`，说明快照是 2026-11-14、不是现行事实源；`brief.md` 顶部加同样的短提示；`docs/README.md` 的 arch-gov 表格行改成「旧架构治理快照（已 SUPERSEDED，仅历史）」。
3. 命令数（当前源码实算 60）现行文档全量统一：README.md 161 行 `All 59`→`All 60`；README.zh-CN 两处 59→60；file-map 48→60；rpc-sdk 48→60；frontend-matrix 两处 59→60。
4. 测试：`tests/test_docs_commands.py` 扩展检查中文 README/file-map/rpc-sdk/frontend-matrix 的命令数；新 `tests/test_architecture_docs.py` 断言 architecture.md 有 bot 层/模块表、arch-gov README 含 SUPERSEDED 且指向 `docs/architecture/budget.json`/`check_shape.py`、现行文档没有把 arch-gov 当现行基线。

**Verify:** `uv run pytest -q tests/test_docs_commands.py tests/test_architecture_docs.py tests/test_docs_paths.py tests/test_docs_automations.py`

---

## Task 2: check_shape 未登记超阈函数判红 + 既有债务登记

**Files:**
- Modify: `scripts/check_shape.py`, `docs/architecture/budget.json`, `tests/test_check_shape.py`

**Work:**
1. 定义 `FUNCTION_CX_THRESHOLD = 30`；`report()` 使用它；`_check_functions()` 在已登记检查后，对 `metrics.cx > FUNCTION_CX_THRESHOLD` 且未登记的 `zenagent`/`tests` 函数输出 `functions NAME: cx N over the registration threshold and not registered (add it to budget.json functions with a reason in _notes)`。
2. 替换 `test_new_giant_function_is_not_gated_ratchet_only` 为要求登记的测试：新 giant 无登记 → `check()` 有 not registered；用 `measure_python_functions` 取精确 cx/lines 写 budget 后 `check()==[]`；预算不变仍能捕捉增长。
3. 给当前已经在 `--report` 显示的超阈但未登记函数逐个补 `functions` 预算条目（精确 measured cx/lines）并写 `_notes.functions` reason；同时保留「新增必须手工登记，--update 永不新增」的行为。不要为了凑数降低已有登记或修改测量口径。
4. 更新 `docs/architecture.md` 对应一句与 README billing 若出现旧“暂不入约束”表述。

**Verify:** `uv run pytest -q tests/test_check_shape.py tests/test_architecture_gate.py`；`python3 scripts/check_shape.py` 退出 0。

---

## Task 3: CI `[bot]` extra / Python 3.12 与发布前门禁

**Files:**
- Modify: `scripts/check.sh`, `.github/workflows/ci.yml`, `.github/workflows/publish.yml`

**Work:**
1. `scripts/check.sh` 的 sync 改为 `uv sync --extra cli --extra bot --dev`（本地已实测安装 lark_oapi/dingtalk_stream/aiohttp/pydantic/yaml 成功），echo 文案更新。
2. `ci.yml` matrix python 加 `"3.12"`；check job 因 check.sh 改动自动带 bot extra。无需重复 job（若决定加 job，需明确同 repo 门禁仍覆盖 extras）。
3. `publish.yml` 在 Build 前加 step `Run the test gate on the release commit` → `bash scripts/check.sh`，确保 tag/manual dry-run 构建前跑全量门禁。
4. 用项目环境 `yaml.safe_load` 两 workflow 验证合法；可选加一个轻量测试检查 CI 矩阵含 3.12/check.sh 含 bot extra，但避免过度脆。

**Verify:** `uv run python -c 'import yaml...'`；`bash -n scripts/check.sh`；`uv run pytest -q tests/test_cold_start.py tests/test_sidecar_build.py` 或相关 CI 文本测试若有。

---

## 收尾验证

- `bash scripts/check.sh`（现在含 bot extra）全绿；`git diff --check`。
- 独立 reviewer 审 `9ee089be..HEAD`，修 Important 后重跑。
- 更新 CHANGELOG Unreleased 摘要（Wave 6 governance）并 fast-forward main，删除 `.superpowers/sdd/2026-12-19-architecture-hardening-wave6/`。
- 交付摘要明确 P1-9 做掉的项目与仍待：其余 P1-8 桌面、P1-3 生命周期、P1-4 深层预算/锁清理、P2。

## 明确不在本波

重建 arch-gov / 运行 arch-gov skill 重新生成完整图（本波按报告方案 marking SUPERSEDED）；把所有 58 个 mypy ignore_errors 清零；发布绑定到同 SHA 的 GitHub 绿色 CI 的查询逻辑（本波只在 publish 前本地重跑同一 gate）；桌面 P1-8、Bot P1-4 余项、P1-3 生命周期。
