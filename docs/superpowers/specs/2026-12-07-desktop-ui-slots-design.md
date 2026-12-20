# Spec 2：Desktop React Shell 构建期壳包与 Slot Registry 设计

- **日期**：2026-12-07
- **状态**：待评审
- **前置依赖**：[Spec 1：App SDK、具名 Subagent Profile 与 RPC `ext` 扩展设计](file:///Users/mac/zen-agent/docs/superpowers/specs/2026-12-07-app-sdk-and-rpc-ext-design.md)（已完成）

---

## 1. 背景与目标

`novel-vibe-v2`（灵器 AI）与 `zen-bot` 作为独立发行的下游产品，在桌面端需要自己的品牌图标、窗口标识（如 `art.lingqiai.novel-vibe`）、内置 sidecar 与专属业务面板，而不希望 fork 整个 `desktop/` 源码树。

Spec 2 的目标是在不拆分双包、零破坏现有 `zen-agent` 桌面端与 688 项前端测试的前提下，将 `desktop/src/` 收口为**构建期可装配的 React Shell 库**，向控制台与下游应用提供：
1. 统一的构建期入口 `<ZenShellApp config={...} />` 与 `ZenShellConfig` 契约；
2. 7 个收敛的 UI 注入槽位（`startupGate`、`topbarRight`、`sidebarFooter`、`sidebarBody`、`rightbarTabs`、`settingsSections`、`chatInlineRenderer`）；
3. 品牌替换与默认编码功能区域裁剪开关（隐藏不适用的 `automations`/`plugins`/`git`/`terminal` 等）；
4. 与 Spec 1 后端 `type: "ext"` / `ext_event` 对接的前端 `RpcClient.ext` / `onExtEvent` 与 React Hooks（`useShellRpc`、`useExtEvent`）。

---

## 2. 非目标

- **不做运行期动态插件 UI 加载**（`import()` 远端 JS/沙箱 iframe 插件）。下游在构建期通过 Vite/TS 直接组合 `<ZenShellApp config={...} />`。
- **不把 `desktop/` 拆成独立的 pnpm workspace 双包**。采用同仓 `desktop/src/shell/` + `package.json` `exports`（`"./shell"`）方式导出，下游可直接通过 workspace / submodule / 路径别名引用。
- **不引入具体的网文/机器人业务逻辑**（灵器登录页、章节树、大纲面板等均由下游实现并注入）。

---

## 3. 总体架构与导出边界

### 3.1 目录与导出入口

```text
desktop/
  package.json                 # 新增 "exports": { ".": "./src/App.tsx", "./shell": "./src/shell/index.ts" }
  src/
    main.tsx                   # 极薄入口：渲染 <ZenShellApp />（默认 config）
    App.tsx                    # 消费 ShellContext（startupGate / features / slots）
    shell/
      index.ts                 # 对外唯一正式导出面
      types.ts                 # ZenShellConfig, ZenShellSlots, 各 Slot Props 与 Spec 类型
      context.tsx              # ShellProvider, useShellConfig, useShellRpc, useExtEvent
      ZenShellApp.tsx          # <ShellProvider><App /></ShellProvider>
      defaults.ts              # DEFAULT_SHELL_CONFIG（保持 zen-agent 默认行为 100% 不变）
      filter.ts                # 纯函数：builtinRightbarTabs / builtinSettingsTabs / mergedTabs 过滤合并
```

下游独立桌面入口示例（如 `novel-vibe-v2/desktop/src/main.tsx`）：

```tsx
import { ZenShellApp } from '@zenagent/desktop/shell'
import { novelShellConfig } from './novelShellConfig'

createRoot(root).render(<ZenShellApp config={novelShellConfig} />)
```

---

## 4. `ZenShellConfig` 与 7 个核心 UI 槽位契约

### 4.1 配置结构（`desktop/src/shell/types.ts`）

```ts
export interface BrandConfig {
  /** 左上角品牌标题，默认使用 ZenWordmark。 */
  title?: string
  /** 自定义品牌图标（替代 PixelDial）。 */
  logo?: ReactNode | ((props: { size?: number }) => ReactNode)
}

export interface ShellFeaturesConfig {
  /** 是否显示侧栏顶部「新会话」按钮，默认 true。 */
  newChatButton?: boolean
  /** 是否显示侧栏「自动化」导航项，默认 true。 */
  automationsNav?: boolean
  /** 是否显示侧栏「插件」导航项，默认 true。 */
  pluginsNav?: boolean
  /** 允许显示的内置右栏 Tab（如 ['files', 'memory']）；undefined 表示全部允许。 */
  builtinRightbarTabs?: readonly string[]
  /** 允许显示的内置设置 Tab（如 ['appearance', 'models', 'conversation', 'about']）；undefined 表示全部允许。 */
  builtinSettingsTabs?: readonly string[]
}
```

> **2026-12-20 更新（图标列）**：侧栏拆成了「目的地图标列（`Rail.tsx`）+ 面板（`Sidebar.tsx`）」，上面三个开关的含义随之收窄，以 `desktop/src/shell/types.ts` 的注释为准：`newChatButton` 管面板标题行的新建键与 ⌘N；`automationsNav` 管图标列上的「自动化」目的地；`pluginsNav` 只管 Overview 启动器里的「插件」入口——插件不再默认出现在侧栏，新增 `pluginsRail?: boolean`（默认 `false`）把它钉到图标列。`slots.sidebarBody` / `slots.sidebarFooter` 落在面板上。同日稍后（目的地面板）：面板改为显示图标列所选目的地的列表——会话、自动化任务、Bot 成员——并提供 `slots.sidebarBody` 时例外：下游的列表在每个视图都占据这一列，不再随目的地切换。

```ts
export interface ZenShellConfig {
  appId?: string
  brand?: BrandConfig
  features?: ShellFeaturesConfig
  slots?: ZenShellSlots
}
```

### 4.2 7 个槽位定义（`ZenShellSlots`）

| 槽位名 | 挂载点 | 能力与契约 |
| :--- | :--- | :--- |
| `startupGate` | `App.tsx`（`connection === 'ready'` 且非 `automations`/`settings` 前置拦截，或包裹主界面之前） | `ComponentType<StartupGateProps>`：接收 `{ connection, projectRoot, bypass }`。返回非 `null` 元素时独占视口渲染引导/登录界面，返回 `null` 时放行进入三栏主界面。 |
| `topbarRight` | `ConversationTopbar.tsx` 右侧动作区（Overview/RightPanel 按钮之前） | `ComponentType<ShellSlotProps>`：渲染账号徽章、积分余额、同步状态图标等紧凑控件。 |
| `sidebarFooter` | `Sidebar.tsx` 底部 Footer 上方/动作区 | `ComponentType<ShellSlotProps>`：在侧栏左下/底部注入快捷入口或状态卡。 |
| `sidebarBody` | `Sidebar.tsx` 中部主体区 | `ComponentType<SidebarBodyProps>`：接收 `{ defaultBody: ReactNode }`（即 `<SidebarCoding />`），下游可完全替换为自己的项目/文档树，或包裹扩展。 |
| `rightbarTabs` | `RightPanel.tsx` 标签栏与 `+` 启动器 | `readonly RightbarTabSpec[]`：每项含 `{ id: string; label: string \| (() => string); icon: ComponentType<{ size?: number }>; render: ComponentType<RightbarTabRenderProps>; defaultOpen?: boolean }`。 |
| `settingsSections` | `SettingsPage.tsx` 与 `settingsNav.tsx` | `readonly SettingsSectionSpec[]`：每项含 `{ id: string; label: string \| (() => string); hint?: string \| (() => string); group: string; groupLabel?: string \| (() => string); icon: ReactNode; keywords?: readonly string[]; render: ComponentType<ShellSlotProps> }`。 |
| `chatInlineRenderer` | `ToolRowView.tsx` 与 `AssistantNodeView.tsx` | `(ctx: ChatInlineRenderContext) => ReactNode \| null \| undefined`：当返回非空 `ReactNode` 时紧随或替代内联区域渲染结构化表单/卡片；返回 `null`/`undefined` 则回落默认渲染。 |

> **命名与交互约束**：
> - `SettingsTab` 类型放宽为 `BuiltinSettingsTab | (string & {})`，`useSettingsStore.openSettings(tab)` 支持直接跳转到下游注册的 `settingsSections` id。
> - `WorkPanelTab.kind` 支持任意 `string`，`useWorkPanelStore.showTab(customId)` 可直接打开/激活下游注册的 `rightbarTabs`。
> - `chatInlineRenderer` 传入 `{ kind: 'tool' | 'assistant'; node; toolCall?; toolResult?; sessionPath }`，支持下游在识别到特定结构化工具（如表单确认、大纲卡）或消息标记时渲染交互组件，并通过 `useShellRpc().ext(...)` 回写后端。

---

## 5. 前端 RPC `ext` / `ext_event` 封装

### 5.1 `RpcClient` 扩展（`desktop/src/rpc/client.ts`）

Spec 1 已经在后端与 `desktop/src/rpc/types-events.ts` 落地了 `type: "ext"` 与 `type: "ext_event"` 协议。本 Spec 在 `RpcClient` 补全两个正式方法：

1. `ext<T = Record<string, unknown>>(ns: string, op: string, params?: Record<string, unknown>, target?: { project?: string; session?: string }): Promise<T>`
   - 自动构造 `{ type: 'ext', id, ns, op, ...(params ? { params } : {}), ...(target?.project ? { project: target.project } : {}), ...(target?.session ? { session: target.session } : {}) }` 并复用现有 `request()` 队列与 `RpcError` 错误解包。
2. `onExtEvent(ns: string, op: string | null, handler: (event: ExtEventFramePayload) => void): () => void`
   - 订阅 `rpc:frame` 中的 `{ type: 'event', event: { type: 'ext_event', data: { ns, op, data } }, project?, session? }`，按 `ns` 与可选 `op` 精准过滤并传给 `handler`，返回取消订阅函数。

### 5.2 React Hooks（`desktop/src/shell/context.tsx`）

- `useShellRpc()`：返回 `{ ext, onExtEvent, projectRoot, sessionPath, connection }`，绑定当前 `appStore` 管理的 `RpcClient` 实例。
- `useExtEvent(ns: string, op: string | null, handler: (event: ExtEventFramePayload) => void)`：在组件挂载期间自动订阅 `ext_event` 并在卸载时清理。

---

## 6. 各壳层组件改动清单

1. **`desktop/src/rpc/client.ts` & `desktop/src/state/appStore.ts`**：增加 `RpcClient.ext`、`RpcClient.onExtEvent`，在 `appStore` 暴露 `ext` / `onExtEvent`（或 `getRpcClient()`）。
2. **`desktop/src/shell/`**：新建 `types.ts`、`defaults.ts`、`filter.ts`、`context.tsx`、`ZenShellApp.tsx`、`index.ts`。
3. **`desktop/src/App.tsx`**：接入 `startupGate`（`connection === 'ready'` 时先判断 Gate 是否拦截），接入 `useShellConfig()`。
4. **`desktop/src/ui/ConversationTopbar.tsx`**：支持 `brand` 渲染与 `slots.topbarRight`。
5. **`desktop/src/ui/Sidebar.tsx`**：支持 `features.{newChatButton, automationsNav, pluginsNav}`、`slots.sidebarBody`、`slots.sidebarFooter`。
6. **`desktop/src/ui/rightbar/RightPanel.tsx` & `desktop/src/state/workPanelStore`**：通过 `filter.ts` 过滤 `TOOL_TABS` 并合并 `slots.rightbarTabs`。
7. **`desktop/src/ui/pages/SettingsPage.tsx` & `settingsNav.tsx` & `desktop/src/state/stores.ts`**：通过 `filter.ts` 过滤内置设置项并合并 `slots.settingsSections`。
8. **`desktop/src/ui/chat/ToolRowView.tsx` & `AssistantNodeView.tsx`**：调用 `slots.chatInlineRenderer`（无注册或返回 `null` 时零额外 DOM）。
9. **`desktop/src/main.tsx` & `desktop/package.json`**：`main.tsx` 使用 `<ZenShellApp />`；`package.json` 暴露 `"./shell"`。

---

## 7. 形状预算与验证策略

- **形状预算（`scripts/check_shape.py`）**：将纯过滤/合并逻辑拆到 `desktop/src/shell/filter.ts` 与 `context.tsx`，不新增过大的组件函数，不扩大 `desktop/src/i18n/messages.ts` 词条数（保留 821 预算不变）。
- **测试覆盖**：
  - 新增 `desktop/tests/shellSlots.test.ts`：覆盖 `filterRightbarTabs`、`filterSettingsSections` 裁剪与合并逻辑、`RpcClient.ext` 请求载荷/错误码透传、`RpcClient.onExtEvent` 按 `ns`/`op` 过滤与退订。
  - 全仓门禁：`cd desktop && pnpm run build && pnpm test && pnpm run lint`、`uv run python scripts/check_shape.py`。
