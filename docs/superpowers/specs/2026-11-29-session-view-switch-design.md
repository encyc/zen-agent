# 会话切换：只看不绑定（view ≠ run）设计

日期：2026-11-29
状态：已实现（feat/view-switch，未合并）
规模：小特性——桌面端为主（视图切换从 `appStore.ts` 拆成独立模块 + 状态/偏好处理 + 假后端 + 单测/e2e），
外加 Python `Runtime.close()` 一处顺序调整。**协议不变、RPC host 不变。**

## 意图与为什么

点击一个会话时，客户端先发 `session resume` 把它装进 Runtime 槽位，再串行请求全局 `session list`，
最后才取转录；槽位正忙时 host 会为此**新建一整套 Runtime**（连接全部 MCP server）。从点击到出画面
之间没有任何反馈（调查记录见本次会话；根因在 `appStore.ts` 的 `resumeSession` →
`refreshAfterSessionChange`，以及 `host.py` 的 `_session_resume`）。

目标：

- **看**一个会话不产生任何 Runtime 副作用；点击当场高亮；转录是点击后的第一段请求。
- 只有**写**（发消息、斜杠命令、改模型/模式）才把会话绑定到 Runtime。
- 顺带修掉三个切换上的既有缺陷：重复点击当前会话全量重载、行状态跨会话串台、冷启动时转录与列表的竞态。

先例：分屏里的侧栏 pane 已经是这套语义——`sessionPanes.ts` 用转录应答的 `resident: false` 标记
"静态快照"，提交时才 resume。本设计把同一套搬到主视图。

## 方案取舍

| 方案 | 机制 | 取舍 |
|---|---|---|
| **A. "当前视图"归客户端（选定）** | 点击 = `setCurrent` + 并发取转录/列表；未驻留的会话由 host 既有的 `disk_transcript` 应答；第一次写入时经既有的"`session_invalid` → resume"路径绑定 | 零协议、零 host 改动；分离窗口天然成立（每个窗口各看各的）。代价：客户端要自己管"当前"，并处理未驻留时的状态显示 |
| B. host 记"前台会话" | `resume` 变成纯查看；host 为每个项目记前台会话，列表/状态/绑定都围绕它 | 语义集中在服务端，但要改 host 和协议；一个项目只能有一个"前台"，与分离窗口冲突；这块状态正是"MCP 共享 + 会话注册表"设计要重做的，现在加等于做两遍 |
| C. 只做表面优化 | 保留点击即 resume，只加高亮和并发 | 改动最小，但"别的会话在跑时去看一个会话"仍要付整套启动 |

## 设计

### 1. 查看不绑定（新模块 `desktop/src/state/viewSwitch.ts`）

`appStore.ts` 在架构预算里只许减不许增，切换逻辑搬出去。

- `viewSession(path)`（同项目；`openSession` 的同项目分支改为调用它）：
  1. `path === currentPath` → 直接返回。
  2. 立即 `setCurrent(path)`：侧栏高亮、顶栏标题当场切换。
  3. 若有该会话的缓存快照，先画缓存（见第 4 节）；否则旧转录留屏，直到新快照落地（不闪空白）。
  4. 取转录——点击只花这一趟请求（实现时确认的裁定：高亮已归客户端，列表对切换没有用处；
     侧栏行由既有的 `turn_end`/结果帧刷新维持，别处新建的会话随之出现）。
- 记录应答里的 `resident`：`false` 表示这个会话没有槽位持有。此时不发 `status` 轮询，视图按空闲处理。
- 跨项目点击仍走 `openProject`，不变。

### 2. "当前"归客户端所有

今天列表应答里的 `current` 只有 `refreshSessions` 一个消费者，它在每次列表刷新时改写
`currentPath`。查看不再 resume 之后，被看的会话可能不是任何槽位的当前会话，这条改写会把高亮拽回去。

- `refreshSessions()` 不再改写 `currentPath`。
- 需要跟随服务端的只有三处，改成显式采纳：冷启动且没有 `--resume` 时；`new/fork/import/delete/archive`
  之后（`refreshAfterSessionChange`）；命令换了文件之后（`/compact`、`/undo` 的 `reset_transcript`）。
  规则：仅当客户端当前路径不在新列表里，或调用点明确要求时才采纳。
- 冷启动的采纳改为以**转录应答带回的会话**为准。现在转录请求先于 `currentPath` 发出，应答的会话守卫
  会把它判成"答非所问"而丢弃，全靠列表碰巧先到。

### 3. 绑定发生在第一次"写"

- 统一入口 `bindSession(path)`：只发 `session resume`（不重取转录），随后 `restorePrefs()`。
  新起的 Runtime 是配置默认的模型/模式，回放把人选过的选择补上；原地切换时回放与在屏状态一致，
  是空操作。（今天的兄弟槽位路径已经会以默认模型起跑，只是没人注意。）
- 适用：`submit`、`runCommand`、`setModel`、`setMode`、`followUp`、`steer`。已知未驻留时先绑定再发；
  不知道时沿用既有的"被 `session_invalid` 拒绝 → 绑定 → 重发一次"。
- 绑定期间顶栏出现与切换项目相同的进度条（复用 `switching` 状态条，文案换成"正在准备会话"）。
- 绑定被拒（四个槽位全忙、文件已不在）→ 显示错误，不重发，草稿放回输入框。
- **必须先绑定的范围是"一切会写入或隐式作用于槽位当前会话的请求"**，不只是发消息：`submit`、
  `runCommand`、`setModel`、`setMode`、`followUp`、`steer`，以及 `fork`、重命名、置顶、压缩、撤销、
  待发队列与待办的清理操作。原因：`prompt`/`command`/`model`/`mode` 对未驻留会话会被 host 拒绝
  （安全），但 `session op=compact|undo|fork|promote|…` 不在 host 的拒绝名单里——它会被转给项目的
  **活跃槽位**，作用到另一个会话上。`cancel` 例外：取消永远不该拉起 Runtime。
- `/new`、`/compact`、`/fork` 这类命令的结果帧不带新路径，客户端只能从列表的 `current` 得知，所以这些
  调用点保留对列表 `current` 的显式采纳；周期性的列表刷新（`turn_end`、结果帧）不采纳。
- 分屏静态 pane 的提交照旧先绑定：它需要驻留才能流式输出。pane 的 `focus` 改为纯查看。
- 未驻留视图上，composer 的模型/模式/思考档位显示**已保存的偏好**（绑定后回放的正是它们），
  不显示上一个会话的残留状态。

### 4. 按会话缓存快照（可裁剪）

复用 `PaneCache`（实现与 key 无关），再建一个以会话路径为 key 的实例（上限 8）。离开会话时存
`chat.pane()`；回到它时先 `restorePane` 再 `refreshTranscript()` 校正——与跨项目切换已有的
"先画缓存再校验"同一套路。在两个会话之间来回切时首屏零往返。

### 5. 转录按会话设 key

行 id 是每个会话从 `v1` 重新编号的（`views.py` 的 `TranscriptBuilder._append`），而 `ChatView` 不按
会话设 key，切会话时 React 按 key 复用旧行实例：工具卡的展开状态、图片加载标记会串到新会话。
`SessionView` 以会话路径为 key。

### 6. 假后端与测试

- `bridge.ts` 在架构预算里只剩 2 行余量（上限 1040，现 1038）。转录应答搬到新模块
  `dev/transcriptMock.ts`（同 `fsMock.ts` / `pluginsMock.ts` 的先例），按会话路径应答并带
  `session` / `resident`，能模拟"已驻留 / 未驻留"。
- 单测（`node --test`）：查看不发 `resume`；列表不改写当前；写操作先绑定再发并回放偏好；
  绑定失败放回草稿；重复点击不发请求。
- e2e：改写 `session.spec.ts` 的"同项目切换会话 resume"；新增"未驻留会话点击即高亮、取转录、
  不发 resume"与"提交时才 resume"。
- Python：`close()` 先落盘的回归测试（tail 非空，且 MCP 关闭很慢或抛错时消息仍在盘上）。
- 用脚本化 bridge 在无头浏览器里量一次切换绘制耗时，作为改动前后的对照（不入门禁）。

### 7. 非目标

- 跨项目切换（`openProject`）不变。
- 第一次写入若需要新起 Runtime，仍要等它启动（MCP 连接）。本设计只把这段时间从"点击"挪到
  "回车"并给出提示；根治在"MCP 共享 + 会话注册表"的设计里。
- 后台会话的实时可见性、每个 delta 的渲染开销（P2）。

## 附：`Runtime.close()` 先落盘

把 tail 的 join + flush 提到 `close()` 的第一步，先于 LSP / MCP / 后台 job 的收尾。0.16.0 之后
tail 通常为空，但写盘被拒后留待重试的尾巴、以及还在途的调度写入只有这一次机会，不该和最慢的
几步共享桌面壳给的 3 秒宽限。

## 验收

- 另一个会话正在跑时点击第三个会话：不出现新的 Runtime（host 常驻槽位数不变），高亮即时，
  转录一次往返到达。
- 回车后该会话才变成驻留；消息进入正确的会话；模型与模式是选过的。
- 在两个会话之间来回切，第二次起先看到缓存快照，随后被校正；工具卡展开状态不串台。
- `bash scripts/check.sh` 与桌面端 `pnpm build && pnpm test && pnpm e2e` 全绿。
