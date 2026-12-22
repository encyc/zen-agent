# 会话标题热区：悬停提示 + 双击改名（短设计）

## 意图
顶栏整条是窗口拖动区，鼠标落在会话标题上时拖不动窗口，用户既不知道这里能改名，
也觉得不够顺手。要一个「只有贴着标题文字那一小块」的交互区：hover 才现身，
提示可以双击改名；离开这块，顶栏其余部分照常拖窗口。

## 目标
- 标题文字周围一块紧贴文字的 hover 热区（底块 + “双击重命名”小提示）
- 热区内双击进入改名输入框；单击不做任何事
- 热区外（顶栏其他部分）保持拖动窗口、双击最大化
- 热区大小贴合文字，不铺满中间栏（用户明确：不要太大）

## 非目标
- 不改变应用窗口默认尺寸（1280×820 保持）
- 不改侧栏、右侧栏顶栏按钮行为

## 做法（用户已选）
Tauri 2 的 drag.js 规则：拖动区元素自身只有直接命中才拖；遇到 button/input 等可点元素即阻止拖动；
`data-tauri-drag-region="false"` 显式阻止。因此把标题按钮从「拖区后代」变成「显式非拖区」：

- `.titleWrap` 保留 `data-tauri-drag-region`（空白处仍拖窗口）
- 标题按钮根节点加 `data-tauri-drag-region="false"`，`button` 标签本身已阻止拖动，
  双击时 Tauri 的 macOS mouseup 路径也会被拦截，不会触发最大化
- 按钮 hover/focus-visible 时出现稀释底块，并显示“双击重命名”的小提示（复用 primitives 的 tooltip 视觉 token）
- 交互从 onClick 改成 onDoubleClick；`cursor: text` 保持暗示可编辑
- 输入框保持 `data-tauri-drag-region="false"`（input 本身已阻止拖动）

## 触碰文件
- `desktop/src/ui/ConversationTopbar.tsx`
- `desktop/src/ui/ConversationTopbar.module.css`
