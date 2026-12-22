# 会话标题热区：悬停提示 + 双击改名 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 顶栏会话标题变成一块贴着文字的 hover 热区，悬停出现底块与「双击重命名」提示，双击进入改名；热区外顶栏照常拖动窗口。

**Architecture:** 利用 Tauri 2 `drag.js` 的规则（`data-tauri-drag-region="false"` 阻止拖动、可点元素自身不拖），把标题按钮从拖区后代改为显式非拖区，交互从单击改成双击，纯 CSS 画 hover 底块与提示。

**Tech Stack:** React 18 + TypeScript + CSS Modules（Tauri 2 桌面端，`desktop/`）。

**Spec:** `docs/superpowers/specs/2026-05-16-session-title-hover-rename-design.md`

## Global Constraints

- 不改应用窗口默认尺寸（`tauri.conf.json` 保持 1280×820）。
- 颜色/间距/字号只用设计 token（`--ds-*` / `--dsw-*`），`pnpm lint:tokens` 必须通过。
- 文案走 i18n：`desktop/src/i18n/messages.ts` 的 `zh` 与 `en` 各加一条键 `topbar.dblclickRename`，值分别为 `双击重命名` / `Double-click to rename`。
- 回归：`cd desktop && pnpm test`、`pnpm lint`、`pnpm build`（`tsc --noEmit`）全绿。

## Review Focus

- 热区内**单击**不再进入改名（旧行为是单击即编辑）——必须没有任何 `onClick` 残留路径能打开输入框。
- 热区**外**的顶栏空白段仍能拖动窗口、双击最大化：`.titleWrap` 必须保留 `data-tauri-drag-region`，标题按钮必须带 `data-tauri-drag-region="false"`。
- 编辑态输入框里拖动/选中文字不被 drag region 吞掉：`<input>` 自带 `data-tauri-drag-region="false"`，且输入框不在任何带 `"deep"` 的拖区子树内。
- 热区不能撑满整个中间栏：底块只包住标题按钮（`width: fit-content; max-width: 100%`），不能把 `.titleHeading` 的 flex:1 空间变成可点区。
- 提示气泡不能被 `.titleWrap` 的 `overflow: hidden` 裁掉：提示必须画在按钮内部（`position: absolute` 于按钮内，按钮自身不裁），不要放进 `.titleHeading` 里。

---

### Task 1: 标题热区、双击改名与提示

**Files:**
- Modify: `desktop/src/i18n/messages.ts`（zh 约 99 行、en 约 547 行）
- Modify: `desktop/src/ui/ConversationTopbar.tsx`（"rename 按钮" 段，约 165-180 行）
- Modify: `desktop/src/ui/ConversationTopbar.module.css`（`.titleButton` 段，约 120-160 行）
- Test: `desktop/tests/titleHotzone.test.ts`（新建）

**Interfaces:**
- Consumes: 现有 `t('topbar.rename')`、`startEditing()`、`css.titleButton`
- Produces: i18n 键 `topbar.dblclickRename`；标题按钮 DOM 形如
  `<button type="button" className={css.titleButton} data-topbar-title data-tauri-drag-region="false" aria-label={t('topbar.rename')} onDoubleClick={startEditing} title={title}>{title}<span className={css.titleHint} aria-hidden>{t('topbar.dblclickRename')}</span></button>`

- [ ] **Step 1: 写失败的守卫测试 `desktop/tests/titleHotzone.test.ts`**

三个断言（用 `node:fs` 读源文件，与 `tests/i18nKeys.test.ts` 同风格）：

```ts
import test from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { zh, en } from '../src/i18n/messages.ts'

const SRC = path.join(path.dirname(fileURLToPath(import.meta.url)), '..', 'src')
const topbar = fs.readFileSync(path.join(SRC, 'ui/ConversationTopbar.tsx'), 'utf8')
const css = fs.readFileSync(path.join(SRC, 'ui/ConversationTopbar.module.css'), 'utf8')

test('标题按钮是显式非拖区，且热区外仍可拖窗口', () => {
  assert.match(topbar, /data-topbar-title[\s\S]{0,200}data-tauri-drag-region="false"/)
  assert.match(topbar, /className=\{css\.titleWrap\}\s+data-tauri-drag-region/)
})

test('标题改名只由双击触发', () => {
  assert.match(topbar, /onDoubleClick=\{startEditing\}/)
  assert.doesNotMatch(topbar, /onClick=\{startEditing\}/)
})

test('悬停提示文案与底块存在', () => {
  assert.equal(zh['topbar.dblclickRename'], '双击重命名')
  assert.equal(en['topbar.dblclickRename'], 'Double-click to rename')
  assert.match(topbar, /className=\{css\.titleHint\}/)
  assert.match(css, /\.titleButton:hover[\s\S]{0,200}background:/)
  assert.match(css, /\.titleButton:hover \.titleHint[\s\S]{0,120}opacity:\s*1/)
})
```

- [ ] **Step 2: 跑测试确认失败**

Run: `cd desktop && node --test tests/titleHotzone.test.ts`
Expected: 三条断言失败（`onDoubleClick`、`titleHint`、`topbar.dblclickRename` 不存在）。

- [ ] **Step 3: 在 `messages.ts` 的 zh 与 en 各加一行**

zh（`'topbar.rename'` 下一行）: `'topbar.dblclickRename': '双击重命名',`
en（`'topbar.rename'` 下一行）: `'topbar.dblclickRename': 'Double-click to rename',`

- [ ] **Step 4: 改 `ConversationTopbar.tsx` 的标题按钮**

```tsx
<h1 className={css.titleHeading}>
  <button
    type="button"
    className={css.titleButton}
    data-topbar-title
    data-tauri-drag-region="false"
    aria-label={t('topbar.rename')}
    onDoubleClick={startEditing}
    title={title}
  >
    {title}
    <span className={css.titleHint} aria-hidden>
      {t('topbar.dblclickRename')}
    </span>
  </button>
</h1>
```

同时给编辑态 `<input>` 加上 `data-tauri-drag-region="false"`。

- [ ] **Step 5: 改 `ConversationTopbar.module.css`**

```css
.titleButton {
  position: relative;          /* 提示以按钮自身为锚 */
  display: block;
  width: fit-content;
  max-width: 100%;
  margin: 0;
  overflow: hidden;            /* 只裁文字，不裁提示：提示靠 clamp 留在栏内 */
  padding: var(--ds-space-2) var(--ds-space-6);
  border: 0;
  border-radius: var(--ds-radius-control);
  background: transparent;
  color: var(--dsw-alias-label-primary);
  font: inherit;
  letter-spacing: inherit;
  line-height: inherit;
  text-align: left;
  text-overflow: ellipsis;
  white-space: nowrap;
  cursor: text;
  transition: background-color var(--ds-motion-fast) var(--ds-ease-out);
}

.titleButton:hover {
  background: var(--ds-surface-hover);
}

.titleHint {
  position: absolute;
  left: 0;
  top: calc(100% + var(--ds-space-4));
  padding: var(--ds-space-4) var(--ds-space-8);
  border-radius: var(--ds-radius-small);
  background: var(--dsw-alias-tooltip-bg);
  color: var(--dsw-alias-label-primary-foreground);
  font-size: var(--ds-font-12);
  font-weight: 400;
  line-height: var(--ds-leading-compact);
  white-space: nowrap;
  pointer-events: none;
  opacity: 0;
  transition: opacity var(--ds-motion-fast) var(--ds-ease-out) var(--ds-motion-delay-tooltip);
  z-index: var(--ds-z-overlay);
}

.titleButton:hover .titleHint,
.titleButton:focus-visible .titleHint {
  opacity: 1;
}
```

注：若 `overflow: hidden` 把提示裁掉（按钮高约 24px），改为给按钮加一个内层 `<span className={css.titleText}>{title}</span>` 承载 `overflow: hidden; text-overflow: ellipsis`，按钮本身 `overflow: visible`；提示始终以按钮为锚，底块仍只包文字。

- [ ] **Step 6: 跑全套门禁**

Run: `cd desktop && pnpm test && pnpm lint && pnpm lint:tokens && pnpm build`
Expected: 全部 PASS（`i18nKeys` 守卫因新键已入 catalog 而绿）。

- [ ] **Step 7: Commit**

```bash
git add desktop/src/ui/ConversationTopbar.tsx desktop/src/ui/ConversationTopbar.module.css desktop/src/i18n/messages.ts desktop/tests/titleHotzone.test.ts docs/superpowers/specs docs/superpowers/plans
git commit -m "feat(topbar): session title hover hotzone with double-click rename hint"
```
