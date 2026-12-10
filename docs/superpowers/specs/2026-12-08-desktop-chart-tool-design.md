# Desktop 对话内图表工具（`render_chart`）设计文档

- **日期**：2026-12-08
- **状态**：待审批
- **范围**：`zenagent`（工具定义、运行时门禁、RPC 偏好同步）+ `desktop`（ECharts 按需渲染、ToolRow 内联画布、Settings 开关与 i18n）

---

## 1. 背景与意图

在桌面端使用 ZenAgent 进行数据分析、性能排查、成本统计或对比评估时，纯文本和 Markdown 表格对趋势、占比和分布的表达力有限。

此前我们评估了集成 [thesysdev/openui](https://github.com/thesysdev/openui) 的可行性：OpenUI 的交互式 UI 依赖 React 19 运行时且仅存在于会话流内（不会产出独立 HTML 文件），对于以「对话内数据可视化」为核心诉求的编码代理而言，引入整套 DSL 运行时和 React 18 → 19 大版本迁移成本过高，且多模型输出 DSL 容易产生语法漂移。

因此我们选择在 ZenAgent 中内置一个 **Desktop 专属的轻量图表工具 `render_chart`**：模型通过标准 JSON Schema 传参，桌面端用按需引入的 ECharts 原生渲染，并通过 Desktop Settings 提供显式开关。

---

## 2. 目标、非目标与反目标

### 目标（Goals）
1. **严格按入口隔离**：`render_chart` 仅在 Desktop 客户端启用；TUI、REPL、headless、ACP 永远不注册该工具，不占用模型上下文 token。
2. **用户可控开关**：Desktop Settings 的「对话（Conversation）」页签提供开关，**默认开启**；关闭后立即从活跃会话工具列表移除，开启后立即生效。
3. **稳定易用**：面向 LLM 提供语义化、扁平的 JSON Schema（非原始 ECharts option），适配 ZenAgent 支持的各类国内外模型；纯展示无副作用，免写权限审批。
4. **原生视觉体验**：图表配色自动跟随 ZenAgent 4 套主题（zen / vscode / github / tokyonight）× 亮/暗模式，支持分屏宽度自适应、导出 PNG、查看原始数据。
5. **优雅降级**：在 TUI/REPL 回看历史会话时可读；前端数据异常或渲染报错时局部降级，不影响聊天主界面。

### 非目标（Non-Goals）
- 不做通用 Generative UI（不引入 OpenUI Lang、不做会话内可提交表单/审批卡片）。
- 不将图表保存为工作区独立 HTML 文件（若用户需要独立可分享页面，继续由 agent 用 `write_file` 生成 HTML 并借助右侧 `BrowserPanel` 预览）。
- 不升级 `desktop/` 的 React 18，不向纯 Python 内核引入任何 Node 运行时依赖。

### 反目标（Anti-Goals）
- **不可破坏非桌面入口**：TUI/REPL 用户绝对不能看到模型尝试调用 `render_chart` 或吐出图表 JSON 垃圾。
- **不可拖慢桌面端首屏**：ECharts 必须动态懒加载（`import()`），未出现图表时不增加首屏 JS 解析成本。
- **不可破坏样式门禁**：新增组件样式必须完全遵守 `desktop` 的 `lint:tokens` / `lint:motion` / `lint:radius` / `lint:scales` 检查。

---

## 3. 技术约束

- **Python 内核**：零新增第三方依赖（保持仅依赖 `httpx` 的不变量），校验逻辑用纯标准库完成。
- **桌面端**：`react ^18.3.1`、`vite ^6.3.5`、纯 CSS Modules（无 Tailwind），支持 4 套主题与中英双语 i18n。
- **进程模型**：Desktop 切换项目会重建 `zen rpc` 子进程；开关状态需要持久化在全局 `settings.json`（与 `builtin_browser` 同机制），避免切项目后丢失。

---

## 4. 方案对比与决策

### 4.1 架构方向对比
| 方案 | 优点 | 缺点 | 结论 |
|---|---|---|---|
| 集成 OpenUI (`@openuidev/react-lang`) | 支持图表+表单+动态布局 | 需升 React 19；DSL 在中小模型易漂移；无独立 HTML 产物 | 放弃 |
| **自研 Desktop 专属 `render_chart` Tool** | React 18 原生兼容；JSON Schema 极稳；多入口零侵入；可按需开关 | 专注数据图表，不覆盖通用表单 | **采用** |

### 4.2 前端图表渲染引擎对比
| 方案 | 优点 | 缺点 | 结论 |
|---|---|---|---|
| A. 轻量自研 SVG | 零依赖、体积极小、天然 CSS token | 多系列/双轴/缩放/标签防重叠维护成本高 | 备选 |
| **B. ECharts（按需引入 + 懒加载）** | 排版与交互能力强、React 18 兼容、导出 PNG 简单、后续扩展容易 | 懒加载 chunk 约 150–250 KB gzip；需做 CSS 变量主题映射 | **采用（用户已确认）** |
| C. Chart.js | 体积中等（~60 KB gzip） | 复杂交互与扩展性不如 ECharts | 放弃 |

### 4.3 默认开关策略
- **Desktop**：默认 **开启**（用户可在 Settings → 对话 中关闭）。
- **TUI / REPL / headless / ACP**：**永远禁用**（受 CLI/Runtime 入口门禁控制，不受 `settings.json` 影响）。

---

## 5. 系统设计

### 5.1 双层门禁与配置流（复刻 `builtin_browser` 范式）

为了确保「仅 Desktop 可用」且「Settings 开关实时生效」，采用与 `builtin_browser` 完全一致的双层门禁：

1. **入口门禁（Desktop-only opt-in）**
   - `desktop/src/state/prefs.ts` 派生 `zen rpc` 子进程时追加 `--desktop-charts` 参数（紧邻现有 `--automations`, `--builtin-browser`）。
   - `zenagent/cli/rpc/cli.py` 解析 `--desktop-charts` 并写入 `RuntimeOptions.desktop_charts: bool = False`。
   - 其他所有入口（TUI / REPL / headless / ACP / SDK 默认值）均为 `False`。

2. **用户偏好门禁（持久化开关）**
   - `zenagent/cli/rpc/ops_config.py` 的 `_BOOL_PREFS` 新增 `"desktop_charts": True`。
   - 生效条件：`bool(getattr(runtime._options, "desktop_charts", False)) and bool(settings.get_pref("desktop_charts", True))`。
   - 当 Desktop Settings 切换开关时，前端调用现有 `set_pref` RPC（`name: "desktop_charts"`, `value: boolean`）：
     - `ops_config.py` 持久化写入 `settings.json`；
     - 触发当前 `RpcServer`（及多项目 slot 池中所有活跃 runtime）重新装配工具列表并调用 `runtime._recompose()`；
     - 若某 slot 正在执行一个 turn，遵循与 `builtin_browser` 相同的安全策略：不打断当前 turn，待本轮结束后 / 下一轮生效，并在响应帧中按需返回状态。

### 5.2 后端 Tool 设计（`zenagent/tools/chart.py`）

- **工具名**：`render_chart`
- **权限级别**：只读免审批（`approval="read"`），在 `plan` / `ask` / `auto` 模式下均直接执行不弹窗。
- **支持图表类型（MVP）**：
  - `bar`（柱状图，支持 `stacked`、`horizontal`）
  - `line`（折线图，支持平滑/多系列）
  - `area`（面积图，支持 `stacked`）
  - `pie`（饼图 / 环图 `donut`）
  - `scatter`（散点图）
- **输入参数 Schema（面向 LLM 简化设计）**：
  ```json
  {
    "type": "bar | line | area | pie | scatter",
    "title": "图表标题（必填）",
    "subtitle": "副标题或单位说明（可选）",
    "summary": "1-2 句关键结论摘要（必填，用于 TUI 历史回看与渲染降级）",
    "labels": ["Q1", "Q2", "Q3", "Q4"],
    "series": [
      { "name": "收入", "data": [120, 150, 180, 210] }
    ],
    "x_label": "X 轴名称（可选）",
    "y_label": "Y 轴名称（可选）",
    "stacked": false,
    "horizontal": false,
    "donut": false
  }
  ```
  - 对于 `pie`：`labels` 与 `series[0].data` 一一对应（或允许 `data` 为 `[{name, value}]` 兼容结构，后端统一校验并归一化）。
  - 对于 `scatter`：`series[i].data` 为 `[[x, y], ...]` 二维数值对。
- **后端校验与防呆（纯 Python 标准库）**：
  - 校验 `type` 在白名单内、`title` 与 `summary` 非空、`series` 非空；
  - 限制单系列点数（如 `<= 2000`）与系列数量（如 `<= 20`），防止异常大数据拖死 WebView；
  - 校验数值有限（拒绝 `NaN` / `Inf`）；
  - 校验失败时返回清晰可读的错误信息（`is_error=True`），便于模型自动修正参数重试。
- **工具返回值（`ToolResultAgent`）**：
  - 成功时返回简洁文本：`Chart rendered: <title> (<type>, <N> series). Summary: <summary>`。
  - 这段文本既是给模型的执行确认，也是在 TUI / REPL 恢复历史会话时看到的降级文本；前端渲染直接从 `ToolNode.args` 读取规范化后的图表数据（或同时读取标准化 payload）。

### 5.3 前端渲染设计（`desktop/`）

1. **按需引入与懒加载**
   - 新增依赖：`echarts`（仅在 `desktop/package.json`）。
   - 封装独立模块 `desktop/src/ui/chat/ChartCanvas.tsx`，内部使用 `echarts/core` 仅注册 `BarChart`、`LineChart`、`PieChart`、`ScatterChart`、`GridComponent`、`TooltipComponent`、`LegendComponent`、`TitleComponent`、`CanvasRenderer`。
   - `ChartCard.tsx` 通过 `React.lazy(() => import('./ChartCanvas'))` 懒加载，**首屏不加载 ECharts**；加载中展示轻量骨架占位。

2. **Schema → ECharts Option 纯函数映射**
   - 单独放在 `desktop/src/ui/chat/chartOption.ts`（纯 TypeScript，不依赖 DOM/React，可直接用 `node --test` 跑单元测试）。
   - 负责：
     - 处理 5 种图表的坐标轴、图例、Tooltip 格式化、数字千分位/保留小数、长标签自动旋转/截断防重叠；
     - 根据传入的主题调色板对象生成完整 `EChartsCoreOption`。

3. **主题与自适应**
   - 从 `getComputedStyle(document.documentElement)` 读取现有 CSS 变量（文字色、次要文字色、边框/网格线色、背景色、强调色），结合亮/暗模式生成一组高对比度、和谐的系列调色板。
   - 监听 `useSettingsStore` 的 `theme` / `themeMode`（以及系统 `prefers-color-scheme`）变化，实时更新 ECharts 实例，无需销毁重建。
   - 使用 `ResizeObserver` 监听容器宽度变化，在拖动聊天宽度手柄（`ChatWidthHandles`）或分屏时丝滑 `chart.resize()`。

4. **在 `ToolRowView` 中的展示形态**
   - 在 [ToolRowView.tsx](file:///Users/mac/zen-agent/desktop/src/ui/chat/ToolRowView.tsx) 中为 `render_chart` 增加图标与摘要（显示图表标题），工具行默认保持折叠（不展示大段原始 JSON args）。
   - 在工具行下方（直接渲染或通过内联槽位）**默认展开渲染 `ChartCard`**：
     - 顶部栏：图表标题 + 副标题 + 轻量操作按钮（**切换表格视图** / **导出 PNG** / **复制 JSON**）；
     - 主体：ECharts 画布（或切换到原生表格视图）；
     - 底部：若失败（参数畸形或运行时异常），局部 `ErrorBoundary` 捕获并降级展示 `summary` + 报错提示 + 展开原始 JSON 按钮。
   - 当工具处于 `running` 状态（极短）或 `isError` 时不渲染空画布，直接走常规错误状态展示。

### 5.4 Desktop Settings 开关设计

- **位置**：[SettingsPage.tsx](file:///Users/mac/zen-agent/desktop/src/ui/pages/SettingsPage.tsx) → **Conversation（对话）** 页签（紧邻 `showThinking` / `enterToSend` 等对话行为设置），同步在 [settingsNav.tsx](file:///Users/mac/zen-agent/desktop/src/ui/pages/settingsNav.tsx) 添加搜索关键词。
- **状态管理**：
  - 启动连接 RPC 后通过现有 `prefs` 请求拉取 `desktop_charts`（默认 `true`）；
  - 切换开关时调用 `set_pref("desktop_charts", next)`，乐观更新或等待响应回写，失败时弹出 notice 回滚；
  - 同步在 `desktop/src/dev/bridgeSettings.ts` 补齐 dev mock，保证 `pnpm dev:browser` 和 Playwright E2E 可运行。
- **i18n**：在 `messages-settings.ts`（中/英）补充开关标题、说明文案、以及图表卡片操作按钮文案（导出 PNG、查看数据表、渲染失败提示等）。

---

## 6. 边界情况与测试策略

### 边界情况
1. **历史会话跨端打开**：Desktop 画过图的会话在 TUI/REPL 中 `resume` → 显示工具返回文本中的 `title + summary`，不乱码。
2. **开关关闭后回看旧图**：用户在 Settings 关闭「对话图表」后，**已有历史消息里的图表仍可正常渲染查看**（开关只控制后端是否给模型暴露 `render_chart` 工具，不破坏历史可读性）。
3. **非 Desktop 入口强行配置**：即便用户在 `settings.json` 手动写了 `"desktop_charts": true`，TUI/REPL/headless/ACP 因为 `RuntimeOptions.desktop_charts=False`，依然不会注册该工具。
4. **旧版 `zen` 二进制兼容**：需确认桌面端派生 `zen rpc` 时对 `--desktop-charts` 的传参策略与 `--builtin-browser` 保持一致。

### 测试计划
- **Python 单元测试（pytest）**：
  - `render_chart` 参数校验（5 种图表合法用例 + 缺字段/越界/NaN/非法 type 拒绝用例）；
  - 双层门禁矩阵测试（`desktop_charts` option × `prefs.desktop_charts` 4 种组合，验证工具存在性与 `set_pref` 热切换重装）。
- **Desktop 单元测试（`node --test`）**：
  - `chartOption.ts` 针对 5 种图表类型、堆叠/水平/环图变体、畸形输入降级的纯函数测试。
- **Desktop 构建与门禁**：
  - `pnpm build`、`pnpm lint`、`pnpm lint:tokens`、`pnpm lint:motion`、`pnpm lint:radius`、`pnpm lint:scales`、`pnpm test`；
  - 仓库全量门禁 `bash scripts/check.sh`。

---

## 7. 留待实施阶段确定的细节

- `render_chart` 工具描述文案（放在 `zenagent/prompts/` 对应位置，保持简短精准以减少开启时的 token 占用）。
- ECharts 5 套系列色值在 4 套主题 × 亮/暗模式下的微调，以及导出 PNG 时的背景色填充（使用当前主题卡片背景色而非透明底）。
- 多 slot 场景下 `set_pref("desktop_charts", ...)` 的广播复用 `ops_browser.py` 的遍历模式还是抽公共 helper。
