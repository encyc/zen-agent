# Desktop 对话内图表工具（`render_chart`）实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为 ZenAgent Desktop 新增一个仅桌面端可用、由 Settings 开关控制、基于按需懒加载 ECharts 渲染的对话内图表工具 `render_chart`。

**Architecture:** 后端复刻 `builtin_browser` 的双层门禁（`--desktop-charts` CLI flag 写入 `RuntimeOptions.desktop_charts` + `settings.json` 的 `prefs.desktop_charts`，默认开启），在 `skills_recompose.recompose` 按条件注入只读免审批的 `render_chart` 工具，并在 `ops_config.py` 拦截 `set_pref` 广播热重装；前端通过 `React.lazy` 懒加载按需引入的 `echarts/core`，用纯函数 `chartOption.ts` 将简化语义化 JSON 映射为跟随 ZenAgent 4 套主题 × 亮暗模式的 ECharts 配置，在 `ToolRowView` 下方默认展开渲染并包裹 `ErrorBoundary` 兜底。

**Tech Stack:** Python 3.11+（标准库，零新增依赖）、pytest、TypeScript、React 18.3、Vite 6、CSS Modules、`echarts`（按需引入 `echarts/core`）、`node --test`。

**Spec:** [docs/superpowers/specs/2026-12-08-desktop-chart-tool-design.md](file:///Users/mac/zen-agent/docs/superpowers/specs/2026-12-08-desktop-chart-tool-design.md)

## Global Constraints

- Python 内核零新增第三方依赖（保持仅依赖 `httpx`）；所有校验仅使用标准库。
- `desktop/` 保持 `react ^18.3.1`，不升级 React 19，不引入 Tailwind。
- `render_chart` 工具必须声明 `approval="read"`（免写权限审批）。
- 非 Desktop 入口（TUI / REPL / headless / ACP / SDK 默认值）`RuntimeOptions.desktop_charts` 必须为 `False`，即使 `settings.json` 中 `prefs.desktop_charts` 为 `true` 也绝不注册该工具。
- ECharts 必须通过 `React.lazy(() => import('./ChartCanvas'))` 懒加载，不得打入首屏主 chunk。
- 所有新增前端样式必须通过 `pnpm lint:tokens`、`pnpm lint:motion`、`pnpm lint:radius`、`pnpm lint:scales`、`pnpm lint`。

## Review Focus

1. **非有限数值与超大规模数据（`NaN` / `Infinity` / 超过 2000 点或 20 系列）**：后端 `render_chart` 必须拒绝并返回 `is_error=True` 的明确提示，前端 `chartOption.ts` 也须过滤非有限数值防 ECharts 渲染崩溃。（覆盖于 Task 1 & Task 3）
2. **饼图两种数据形态兼容（`labels + series[0].data` 数值数组 vs `[{name, value}]` 对象数组）**：前后端必须一致支持并正确归一化，避免模型换一种常见写法就报错。（覆盖于 Task 1 & Task 3）
3. **关闭开关后历史图表仍可查看**：`prefs.desktop_charts=false` 仅控制后端不再注册 `render_chart` 工具，前端 `ToolRowView` 对历史消息中已存在的 `render_chart` 节点仍须正常渲染。（覆盖于 Task 4 & Task 5）
4. **运行中切换 Settings 开关不打断当前 turn**：`set_pref("desktop_charts", ...)` 在 slot 正在运行 turn 时必须安全延迟或在空闲时即时 `_recompose()`，不得触发异常或竞态。（覆盖于 Task 2）
5. **模型传入畸形/缺失字段的历史或流式 `args`**：`ChartCard` 必须对无效参数和渲染异常做局部降级（展示 `summary` + 提示 + 原始 JSON），绝不拖垮整个会话视图。（覆盖于 Task 3 & Task 4）

---

## File Structure

- **Create:**
  - `zenagent/tools/chart.py` — `render_chart` 工具定义、JSON Schema、标准库参数校验与摘要文本生成。
  - `tests/test_chart_tool.py` — `render_chart` 参数校验、归一化与返回摘要测试。
  - `tests/test_desktop_charts_gate.py` — 双层门禁（`RuntimeOptions.desktop_charts` × `prefs.desktop_charts`）及 `set_pref` 热重装测试。
  - `desktop/src/ui/chat/chartOption.ts` — 纯函数：规范化 `render_chart` 参数并生成 ECharts 配置（含主题调色板映射）。
  - `desktop/tests/chartOption.test.ts` — `chartOption.ts` 单元测试（5 种图表 + 变体 + 畸形输入降级）。
  - `desktop/src/ui/chat/ChartCanvas.tsx` — 懒加载 chunk：按需注册 `echarts/core`、绑定 `ResizeObserver`、响应主题变化并暴露 PNG 导出句柄。
  - `desktop/src/ui/chat/ChartCard.tsx` + `ChartCard.module.css` — 图表卡片容器（标题栏、数据表切换、导出 PNG、复制 JSON、`React.lazy` 骨架占位与局部 `ErrorBoundary`）。
- **Modify:**
  - `zenagent/prompts/registry.py`（或对应 prompt block 文件）— 注册 `render_chart` 工具简短说明。
  - `zenagent/app/runtime_types.py` — `RuntimeOptions` 新增 `desktop_charts: bool = False`。
  - `zenagent/app/skills_recompose.py` — `desktop_charts_enabled(runtime)` 判定并在 `recompose` 中按条件追加 `RENDER_CHART`。
  - `zenagent/cli/rpc/cli.py` — 新增 `--desktop-charts` CLI 参数并透传到 `RuntimeOptions`。
  - `zenagent/cli/rpc/ops_config.py` — `_BOOL_PREFS` 新增 `"desktop_charts": True`，`set_pref` 时触发多 slot 工具重装。
  - `zenagent/cli/rpc/ops_browser.py` — 提供 `broadcast_recompose(server)`（或在 `ops_config.py` 调用统一广播 helper）。
  - `desktop/package.json` + `desktop/pnpm-lock.yaml` — 添加 `echarts` 依赖。
  - `desktop/src/ui/chat/ToolRowView.tsx` — 识别 `render_chart` 图标/标题摘要，并在工具行下方渲染 `ChartCard`。
  - `desktop/src/state/prefs.ts` — `spawnArgs` 追加 `--desktop-charts`。
  - `desktop/src/state/stores.ts`（或独立轻量 store）— 维护 `desktopCharts` 偏好状态与 RPC `prefs`/`set_pref` 读写。
  - `desktop/src/ui/pages/SettingsPage.tsx` + `desktop/src/ui/pages/settingsNav.tsx` — 在 Conversation 页签加入「对话图表」开关与搜索关键词。
  - `desktop/src/i18n/messages-settings.ts` + `desktop/src/i18n/messages.ts` — 中英文案（Settings 开关 + 图表卡片按钮与提示）。
  - `desktop/src/dev/bridgeSettings.ts`（及 `bridge.ts` 若有 prefs mock）— 补齐 `desktop_charts` pref mock。

---

### Task 1: 后端 `render_chart` 工具与参数校验

**Files:**
- Create: `zenagent/tools/chart.py`
- Modify: `zenagent/prompts/registry.py`（检查现有 `tool_description` 存放位置并在同处注册 `render_chart`）
- Test: `tests/test_chart_tool.py`

**Interfaces:**
- Consumes: `zenagent.agent.protocol.AgentTool`, `zenagent.agent.protocol.ToolResultAgent`, `zenagent.tools._result.text_result`, `zenagent.prompts.tool_description`
- Produces:
  - `CHART_TYPES: tuple[str, ...] = ("bar", "line", "area", "pie", "scatter")`
  - `MAX_SERIES = 20`, `MAX_POINTS_PER_SERIES = 2000`
  - `validate_chart_args(args: dict[str, Any]) -> dict[str, Any]`（校验失败抛 `ValueError`；成功返回归一化 dict）
  - `RENDER_CHART: AgentTool`（`name="render_chart"`, `approval="read"`）

- [ ] **Step 1: Write the failing tests in `tests/test_chart_tool.py`**

```python
import math
import pytest
from zenagent.tools.chart import RENDER_CHART, validate_chart_args

def test_render_chart_metadata():
    assert RENDER_CHART.name == "render_chart"
    assert RENDER_CHART.approval == "read"

@pytest.mark.asyncio
async def test_bar_chart_returns_summary_text():
    res = await RENDER_CHART.execute(
        "tc-1",
        {
            "type": "bar",
            "title": "Q1-Q4 Revenue",
            "summary": "Revenue grew steadily from 100 to 160.",
            "labels": ["Q1", "Q2", "Q3", "Q4"],
            "series": [{"name": "Revenue", "data": [100, 120, 140, 160]}],
        },
        abort=None,
    )
    assert not res.is_error
    text = res.content[0].text
    assert "Q1-Q4 Revenue" in text
    assert "Revenue grew steadily from 100 to 160." in text

def test_pie_accepts_labels_plus_numbers_and_object_items():
    norm1 = validate_chart_args({
        "type": "pie", "title": "Share", "summary": "A leads",
        "labels": ["A", "B"], "series": [{"name": "Share", "data": [60, 40]}],
    })
    norm2 = validate_chart_args({
        "type": "pie", "title": "Share", "summary": "A leads",
        "series": [{"name": "Share", "data": [{"name": "A", "value": 60}, {"name": "B", "value": 40}]}],
    })
    assert norm1["series"][0]["data"] == norm2["series"][0]["data"]

def test_scatter_accepts_xy_pairs():
    norm = validate_chart_args({
        "type": "scatter", "title": "Latency vs Load", "summary": "Linear trend",
        "series": [{"name": "p95", "data": [[10, 1.2], [20, 2.5]]}],
    })
    assert len(norm["series"][0]["data"]) == 2

@pytest.mark.parametrize("bad_args", [
    {"type": "unknown", "title": "T", "summary": "S", "series": [{"name": "s", "data": [1]}]},
    {"type": "bar", "title": "", "summary": "S", "labels": ["a"], "series": [{"name": "s", "data": [1]}]},
    {"type": "bar", "title": "T", "summary": "", "labels": ["a"], "series": [{"name": "s", "data": [1]}]},
    {"type": "bar", "title": "T", "summary": "S", "labels": ["a"], "series": []},
    {"type": "line", "title": "T", "summary": "S", "labels": ["a"], "series": [{"name": "s", "data": [float("nan")]}]},
    {"type": "line", "title": "T", "summary": "S", "labels": ["a"], "series": [{"name": "s", "data": [math.inf]}]},
    {"type": "bar", "title": "T", "summary": "S", "labels": ["a"], "series": [{"name": f"s{i}", "data": [1]} for i in range(21)]},
    {"type": "line", "title": "T", "summary": "S", "labels": [str(i) for i in range(2001)], "series": [{"name": "s", "data": list(range(2001))}]},
])
@pytest.mark.asyncio
async def test_invalid_chart_args_return_error_result(bad_args):
    res = await RENDER_CHART.execute("tc-bad", bad_args, abort=None)
    assert res.is_error
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_chart_tool.py -v`
Expected: FAIL with `ModuleNotFoundError: No module named 'zenagent.tools.chart'`

- [ ] **Step 3: Register `render_chart` prompt description and implement `zenagent/tools/chart.py`**

- 在 `zenagent/prompts/` 中按现有工具（如 `read_image`）的方式注册 `render_chart` 的简短描述：说明仅在可视化趋势、对比、分布、占比有明显价值时调用，必须提供简洁 `summary`，不要用它替代普通表格。
- 在 `zenagent/tools/chart.py` 实现 `validate_chart_args` 与 `RENDER_CHART`：
  - Schema 字段：`type` (`bar|line|area|pie|scatter`)、`title`、`subtitle`、`summary`、`labels`、`series`、`x_label`、`y_label`、`stacked`、`horizontal`、`donut`；required: `["type", "title", "summary", "series"]`。
  - 严格使用 `math.isfinite` 过滤非有限数值（注意排除 `bool`，因为 Python 中 `isinstance(True, int)` 为 `True`）。
  - 饼图兼容 `labels + [number]` 与 `[{"name": str, "value": number}]`，统一归一化为 `[{"name": str, "value": float}]` 放入 `details`。
  - 返回 `ToolResultAgent`：文本为 `f"Chart rendered: {title} ({chart_type}, {len(series)} series). Summary: {summary}"`，`details={"chart": normalized}`。

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run pytest tests/test_chart_tool.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add zenagent/tools/chart.py zenagent/prompts/ tests/test_chart_tool.py
git commit -m "feat(tools): add desktop-only render_chart tool with schema validation"
```

---

### Task 2: 双层门禁、CLI `--desktop-charts` 与 RPC `set_pref` 热重装

**Files:**
- Modify: `zenagent/app/runtime_types.py:80-86`
- Modify: `zenagent/app/skills_recompose.py:175-225`
- Modify: `zenagent/cli/rpc/cli.py:90-100,180-195`
- Modify: `zenagent/cli/rpc/ops_config.py:29-40,240-255`
- Modify: `zenagent/cli/rpc/ops_browser.py:57-75`（增加通用多 slot recompose 广播函数 `broadcast_pref_recompose(server)`）
- Test: `tests/test_desktop_charts_gate.py`

**Interfaces:**
- Consumes: `zenagent.tools.chart.RENDER_CHART`
- Produces:
  - `RuntimeOptions.desktop_charts: bool = False`
  - `zenagent.app.skills_recompose.desktop_charts_enabled(runtime: RuntimeLike) -> bool`
  - CLI flag `--desktop-charts` on `zen rpc`
  - RPC pref `"desktop_charts"` in `_BOOL_PREFS`（default `True`），`set_pref("desktop_charts", bool)` 触发所有活跃 slot 重装（运行中 slot 延后至 idle）并回传 `apply_pending: bool`。

- [ ] **Step 1: Write the failing tests in `tests/test_desktop_charts_gate.py`**

```python
import pytest
from types import SimpleNamespace
from zenagent import settings
from zenagent.app.runtime_types import RuntimeOptions
from zenagent.app.skills_recompose import desktop_charts_enabled
from zenagent.cli.rpc.ops_config import _handle_prefs

def test_runtime_options_defaults_desktop_charts_false():
    assert RuntimeOptions().desktop_charts is False

@pytest.mark.parametrize("opt_flag,pref_val,expected", [
    (False, True, False),
    (False, False, False),
    (True, True, True),
    (True, False, False),
])
def test_double_gate_matrix(monkeypatch, opt_flag, pref_val, expected):
    monkeypatch.setattr(settings, "get_pref", lambda k, d=None: pref_val if k == "desktop_charts" else d)
    rt = SimpleNamespace(_options=RuntimeOptions(desktop_charts=opt_flag))
    assert desktop_charts_enabled(rt) is expected

def test_rpc_prefs_exposes_and_updates_desktop_charts(monkeypatch, tmp_path):
    # 使用临时 settings 路径隔离测试
    monkeypatch.setenv("ZENAGENT_HOME", str(tmp_path))
    res = _handle_prefs({"type": "prefs"}, "req-1")
    assert res["ok"] is True
    assert res["prefs"]["desktop_charts"] is True

    res2 = _handle_prefs({"type": "set_pref", "name": "desktop_charts", "value": False}, "req-2")
    assert res2["ok"] is True
    assert res2["prefs"]["desktop_charts"] is False
```

再补一个测试验证 `recompose(runtime)` 在 `desktop_charts_enabled=True` 时包含 `render_chart`，切换为 `False` 后再次 `recompose(runtime)` 将其从 `runtime.agent.tools` 移除，以及模拟运行中 slot 触发 `set_pref("desktop_charts", False)` 时不会抛错且返回 `apply_pending=True`。

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest tests/test_desktop_charts_gate.py -v`
Expected: FAIL（`desktop_charts` 字段与 `desktop_charts_enabled` 不存在）

- [ ] **Step 3: Implement double gate, CLI flag, and RPC hot-recompose**

- `zenagent/app/runtime_types.py`: 在 `RuntimeOptions` 中紧邻 `builtin_browser` 新增 `desktop_charts: bool = False`。
- `zenagent/app/skills_recompose.py`: 新增 `desktop_charts_enabled(runtime)`，在 `recompose(runtime)` 构造 `tools` 列表时，若 `desktop_charts_enabled(runtime)` 为真则 `tools.append(RENDER_CHART)`。
- `zenagent/cli/rpc/cli.py`: 注册 `--desktop-charts`（`action="store_true"`, `default=False`），并在构建 `RuntimeOptions` 时传入 `desktop_charts=bool(getattr(args, "desktop_charts", False))`。
- `zenagent/cli/rpc/ops_config.py` + `ops_browser.py`:
  - `_BOOL_PREFS` 新增 `"desktop_charts": True`。
  - 在 `ops_browser.py` 新增 `broadcast_pref_recompose(server) -> bool`：遍历 host 下所有 slot（或单个 server），若 slot 当前空闲（无活跃 run）则直接调用 `runtime._recompose()`，否则标记待空闲后重装并返回 `True`。
  - `ops_config.py._prefs` 拦截 `name == "desktop_charts"` 调用 `broadcast_pref_recompose(self)` 并把结果写入 `frame["apply_pending"]`。

- [ ] **Step 4: Run tests to verify pass**

Run: `uv run pytest tests/test_desktop_charts_gate.py tests/test_chart_tool.py -v`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add zenagent/app/runtime_types.py zenagent/app/skills_recompose.py zenagent/cli/rpc/cli.py zenagent/cli/rpc/ops_config.py zenagent/cli/rpc/ops_browser.py tests/test_desktop_charts_gate.py
git commit -m "feat(rpc): gate render_chart to desktop with hot-recompose pref"
```

---

### Task 3: 前端 ECharts 依赖与纯函数 `chartOption.ts` 映射层

**Files:**
- Modify: `desktop/package.json`（添加 `echarts`）
- Create: `desktop/src/ui/chat/chartOption.ts`
- Test: `desktop/tests/chartOption.test.ts`

**Interfaces:**
- Consumes: 无（纯 TypeScript，不依赖 DOM/React）
- Produces:
  - `ChartType = 'bar' | 'line' | 'area' | 'pie' | 'scatter'`
  - `ChartThemeTokens = { text: string; textMuted: string; border: string; surface: string; palette: readonly string[] }`
  - `NormalizedChartSpec`（包含 `type`, `title`, `subtitle`, `summary`, `labels`, `series`, `xLabel`, `yLabel`, `stacked`, `horizontal`, `donut`）
  - `parseChartArgs(raw: Record<string, unknown>): NormalizedChartSpec | null`
  - `buildEChartsOption(spec: NormalizedChartSpec, theme: ChartThemeTokens): Record<string, unknown>`
  - `extractChartTable(spec: NormalizedChartSpec): { columns: string[]; rows: (string | number)[][] }`（供「查看数据表」视图使用）

- [ ] **Step 1: Install `echarts` in `desktop/`**

Run: `cd desktop && pnpm add echarts`
Expected: `desktop/package.json` 新增 `echarts`，`pnpm-lock.yaml` 更新。

- [ ] **Step 2: Write the failing unit tests in `desktop/tests/chartOption.test.ts`**

覆盖：
1. `parseChartArgs` 解析合法的 `bar` / `line` / `area` / `pie`（含 `labels + numbers` 与 `[{name, value}]` 两种写法）/ `scatter`；
2. `parseChartArgs` 对缺 `title`、非法 `type`、空 `series` 返回 `null`；自动过滤非有限数值（`NaN`/`Infinity`）；
3. `buildEChartsOption` 对：
   - `bar` + `stacked: true` 设置 `stack`；`horizontal: true` 交换 `xAxis`/`yAxis` 类型；
   - `area` 自动设置 `areaStyle`；
   - `pie` + `donut: true` 设置内外半径数组；
   - `scatter` 构造双 `value` 坐标轴；
   - 主题色正确注入 `color` / `textStyle` / `splitLine`；
4. `extractChartTable` 为柱状/折线、饼图、散点图生成正确的二维表头与行数据。

- [ ] **Step 3: Run test to verify it fails**

Run: `cd desktop && pnpm test -- tests/chartOption.test.ts`（或 `node --test tests/chartOption.test.ts`）
Expected: FAIL（`chartOption.ts` 不存在）

- [ ] **Step 4: Implement `desktop/src/ui/chat/chartOption.ts`**

实现 `parseChartArgs`、`buildEChartsOption`、`extractChartTable`，确保不引入浏览器全局对象，保持纯函数。

- [ ] **Step 5: Run test to verify it passes**

Run: `cd desktop && node --test tests/chartOption.test.ts`
Expected: PASS

- [ ] **Step 6: Commit**

```bash
git add desktop/package.json desktop/pnpm-lock.yaml desktop/src/ui/chat/chartOption.ts desktop/tests/chartOption.test.ts
git commit -m "feat(desktop): add ECharts dependency and chartOption mapper"
```

---

### Task 4: 前端懒加载 `ChartCanvas` / `ChartCard` 与 `ToolRowView` 集成

**Files:**
- Create: `desktop/src/ui/chat/ChartCanvas.tsx`
- Create: `desktop/src/ui/chat/ChartCard.tsx`
- Create: `desktop/src/ui/chat/ChartCard.module.css`
- Modify: `desktop/src/ui/chat/ToolRowView.tsx:37-105,365-375`
- Modify: `desktop/src/i18n/messages.ts`（图表卡片按钮与降级文案，中/英）

**Interfaces:**
- Consumes: `parseChartArgs`, `buildEChartsOption`, `extractChartTable` from `./chartOption.ts`; `useSettingsStore` (`theme`, `themeMode`); `useT`
- Produces:
  - `ChartCanvas`（default export，供 `React.lazy` 使用；通过 `echarts/core` 按需注册 `BarChart`, `LineChart`, `PieChart`, `ScatterChart`, `GridComponent`, `TooltipComponent`, `LegendComponent`, `CanvasRenderer`）
  - `ChartCard({ args, output }: { args: Record<string, unknown>; output: string })`

- [ ] **Step 1: Implement `desktop/src/ui/chat/ChartCanvas.tsx`**

- 按需 import `echarts/core` 与 4 个图表模块 + `GridComponent` / `TooltipComponent` / `LegendComponent` + `CanvasRenderer`。
- 用 `useEffect` 初始化 ECharts 实例并调用 `chart.setOption(option, true)`；使用 `ResizeObserver` 监听容器尺寸自动 `chart.resize()`；卸载时 `chart.dispose()`。
- 暴露 `onReady?: (exportPng: () => string | null) => void`，通过 `chart.getDataURL({ type: 'png', pixelRatio: 2, backgroundColor: theme.surface })` 导出带主题背景色的 PNG。

- [ ] **Step 2: Implement `desktop/src/ui/chat/ChartCard.tsx` and `ChartCard.module.css`**

- 使用 `React.lazy(() => import('./ChartCanvas'))` + `<Suspense>` 骨架占位，外层包局部 `ChartErrorBoundary`。
- 从 `getComputedStyle(document.documentElement)` 读取现有 CSS token（文本色、次要文本色、边框色、表面背景色），结合 `useSettingsStore` 的 `theme` / `themeMode`（以及 `matchMedia('(prefers-color-scheme: dark)')`）动态更新调色板。
- 顶部栏展示 `title`、`subtitle` 与 3 个轻量图标/文字按钮：**切换数据表/图表**、**导出 PNG**（触发 `<a download>`）、**复制 JSON**。
- 当 `parseChartArgs(args)` 返回 `null` 或 `ChartErrorBoundary` 捕获异常时，降级渲染 `summary`（若有）+ 报错提示，绝不白屏。
- CSS Modules 严格使用 `tokens.css` 里的变量（颜色、间距、圆角、字号、动效），确保零违反 `lint:tokens` / `lint:motion` / `lint:radius` / `lint:scales`。

- [ ] **Step 3: Integrate `ChartCard` into `desktop/src/ui/chat/ToolRowView.tsx`**

- 在 `FAMILY_ICONS`、`TOOL_FAMILIES`、`summaryFor` 中注册 `render_chart`（图标用 `ActivityIcon`，family 用 `'read'`，摘要取 `args.title`）。
- 当 `node.name === 'render_chart' && !node.isError && node.state !== 'running'` 时，在折叠按钮下方（独立于 `open` 折叠态）渲染 `<ChartCard args={node.args} output={output} />`；点击工具行本身仍可展开查看原始 IN/OUT。

- [ ] **Step 4: Run frontend build & style lints**

Run: `cd desktop && pnpm build && pnpm lint && pnpm lint:tokens && pnpm lint:motion && pnpm lint:radius && pnpm lint:scales`
Expected: 全部 PASS，且 `vite build` 输出中可见独立拆分的 `ChartCanvas` chunk（未打入主入口 bundle）。

- [ ] **Step 5: Commit**

```bash
git add desktop/src/ui/chat/ChartCanvas.tsx desktop/src/ui/chat/ChartCard.tsx desktop/src/ui/chat/ChartCard.module.css desktop/src/ui/chat/ToolRowView.tsx desktop/src/i18n/messages.ts
git commit -m "feat(desktop): render render_chart tool inline with lazy ECharts card"
```

---

### Task 5: Desktop Settings 开关、`--desktop-charts` 传参与 RPC `prefs` 联动

**Files:**
- Modify: `desktop/src/state/prefs.ts:100-125`
- Modify: `desktop/src/state/stores.ts`（或复刻 `browserStore.ts` 的 `prefs` 读写 helper，在 `useSettingsStore` 中维护 `desktopCharts: boolean`、`desktopChartsPending: boolean`）
- Modify: `desktop/src/ui/pages/SettingsPage.tsx:835-905`
- Modify: `desktop/src/ui/pages/settingsNav.tsx:64-78`
- Modify: `desktop/src/i18n/messages-settings.ts`
- Modify: `desktop/src/dev/bridgeSettings.ts`（或处理 `prefs`/`set_pref` 的 bridge 文件）
- Test: `desktop/tests/prefs.test.ts`（若已有 `prefs` 测试则追加断言）

**Interfaces:**
- Consumes: RPC `prefs` / `set_pref`（`name: "desktop_charts"`）from Task 2
- Produces:
  - `spawnArgs` 中包含 `'--desktop-charts'`
  - Settings → Conversation 页签中的「对话内图表 / Inline charts」`Switch` 控件，打开 Settings 或连接就绪时同步 `prefs.desktop_charts`，切换时调用 `set_pref("desktop_charts", next)`。

- [ ] **Step 1: Add failing test for `--desktop-charts` in desktop spawn args**

检查 `desktop/tests/` 中测试 `spawnArgs` 的测试文件（如 `prefs.test.ts`），追加断言验证 `spawnArgs` 包含 `'--desktop-charts'`。

- [ ] **Step 2: Run test to verify it fails**

Run: `cd desktop && pnpm test`
Expected: FAIL（`spawnArgs` 尚未包含 `'--desktop-charts'`）

- [ ] **Step 3: Wire `--desktop-charts`, Settings UI switch, i18n, and bridge mock**

- `desktop/src/state/prefs.ts`: 在 `args.push('--automations', '--builtin-browser')` 处追加 `'--desktop-charts'`。
- `desktop/src/state/stores.ts`（或专用 helper）：读取/更新 `prefs.desktop_charts`（默认 `true`），切换失败时通过 `useNoticeStore` 提示并回滚状态；若后端返回 `apply_pending: true`，显示提示「将在当前轮次结束后生效」。
- `desktop/src/ui/pages/SettingsPage.tsx`: 在 `conversation` 页签内添加 `<Row title={t('settings.desktopCharts')} detail={t('settings.desktopChartsHint')}><Switch ... /></Row>`，打开设置页时刷新一次 `prefs`。
- `desktop/src/ui/pages/settingsNav.tsx`: 在 `conversation` 的 `keywords` 中加入 `'settings.desktopCharts'`。
- `desktop/src/i18n/messages-settings.ts`: 补充 `settings.desktopCharts` / `settings.desktopChartsHint` 的中英文文案。
- `desktop/src/dev/bridge*.ts`: 补齐 `prefs` / `set_pref` 对 `desktop_charts` 的 mock 支持。

- [ ] **Step 4: Run desktop tests and lints**

Run: `cd desktop && pnpm test && pnpm build && pnpm lint`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add desktop/src/state/ desktop/src/ui/pages/ desktop/src/i18n/ desktop/src/dev/ desktop/tests/
git commit -m "feat(desktop): add conversation charts toggle in settings and pass --desktop-charts"
```

---

### Task 6: 全量门禁与集成验证

**Files:**
- 无新改动（仅修复验证中发现的任何问题）

- [ ] **Step 1: Run repository Python check gate**

Run: `bash scripts/check.sh`
Expected: `uv sync` + `ruff` + `pytest` 全量通过。

- [ ] **Step 2: Run full Desktop check suite**

Run: `cd desktop && pnpm build && pnpm lint && pnpm lint:tokens && pnpm lint:motion && pnpm lint:radius && pnpm lint:scales && pnpm test`
Expected: 全部 0 warning、0 error、全绿通过。

- [ ] **Step 3: Verify lazy chunk splitting**

Run: `ls -lh desktop/dist/assets/ | grep -i chart`
Expected: 存在独立的 `ChartCanvas-*.js` 懒加载 chunk，且首屏入口不包含 ECharts 核心代码。
