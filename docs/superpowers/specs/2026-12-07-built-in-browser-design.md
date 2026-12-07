# 内置浏览器：把 Playwright 的浏览器显示在右侧栏

日期：2026-12-07
状态：已批准

## 意图与为什么

桌面端让 agent 用浏览器时，走的是用户 `~/.zenagent/mcp.json` 里的 `playwright` server
（`npx -y @playwright/mcp@latest`）。它自己启动一个**带界面的 Chrome 窗口**，和 zen 的界面是分开的：
人看不到 agent 在页面上做什么，也没法插手登录、过验证码。别的 harness 把浏览器直接放在侧栏里。

这个设计要的是两件事：

1. **看**：agent 操作的浏览器由 zen 自己启动（无界面），画面实时显示在右侧栏的「浏览器」标签页里，
   不再弹独立的 Chrome 窗口。
2. **接管**：人能在画面上点击、滚动、打字（含中文）、粘贴；接管期间 agent 的浏览器操作排队等待，
   点「交还」后它接着干。

为什么是"看 + 接管"而不是只看：浏览器内置之后窗口不再弹出，只看的话没地方登录。

为什么是"认领现有的 Playwright MCP"而不是 zen 自己做一套浏览器工具：agent 那边的工具、提示词、
审批语义一行不改，提示词预算也不动；人只多了一个看和操作的面板。

## 对话里已经定下的事

| 决定 | 谁定的 |
| --- | --- |
| 范围选 **B：看也能接管**（A 只看、C 完整浏览器面板含地址栏/多标签，都没选） | 用户选 |
| 实现走**方案 1：全部放在 Python 运行时里**，Tauri 壳不改 | 用户选 |
| 先做一次性实验验证三个假设，再写设计 | 用户同意 |
| 第一版只接用户**已配置的 `playwright` server**，不新增内置 server | 本设计的判断（用户已过目） |
| 先不做地址栏、多标签页，只跟着 agent 当前所在的标签页走 | 本设计的判断（用户已过目） |

## 证据（实验，2026-12-05 与 12-07）

环境：macOS 27.3 arm64，Chrome 158.0.8127.108，`@playwright/mcp` 0.0.86（playwright-core
1.66.0-alpha），Python 3.14。一次性脚本，不进代码库。

| 事实 | 数值 | 影响 |
| --- | --- | --- |
| 无界面 Chrome 同时被 Playwright MCP（调试端口）和 zen（调试管道或端口）连着 | MCP 0.31 s 接上，25 个工具可用；双方看到同一个页面，互相读到对方输入 | 两方并存是成立的；agent 工具不用改 |
| MCP 在浏览器没起时的行为 | 工具调用立刻报 `ECONNREFUSED`，MCP **进程不死** | 可以懒启动 |
| 浏览器崩溃后同端口重启 | 下一次工具调用自动成功，不用重启 MCP | 崩溃自愈只需"原端口拉起" |
| 换端口重启 | 仍然失败（MCP 的端点是启动时定死的） | 端口必须在 MCP 进程启动前定好，且保持不变 |
| 画面帧（1280×800，JPEG 质量 60） | 页面不动**不出帧**；有动画时最高约 48 帧/秒；每帧 19–46 KB base64；复杂页满速约 2.2 MB/s | 静止页面零成本 |
| 用"晚回执"限速 | 只能压到约 21 帧/秒 | 限速要靠丢旧帧 |
| Python 侧每帧成本 | 解析 CDP 消息 0.04 ms + 生成运行时行 0.08 ms | 运行时不是瓶颈 |
| 帧进界面（真实 WKWebView，Tauri 在 macOS 用的那个） | 每帧解码绘制中位数 3 ms（p95 4 ms），脚本注入 0.6 ms（p95 1.2–1.5 ms）；10/20/30 帧/秒全部处理完、不积压 | 现有 `rpc:frame` 通道够用 |
| 输入转发 18 项检查 | 16 项直接通过：点击坐标精确、聚焦、中文整句、退格、Tab、回车、粘贴文本、逐键英文、富文本框、上下滚动、右键事件、页面弹窗上报与代答 | 输入这条路成立 |
| 快捷键 | 只发按键事件时 Cmd+A 无效；带上 CDP 的"编辑命令"后 Cmd+A、撤销、重做、Shift+方向键选区、Cmd+← 全部生效 | 需要一张快捷键→编辑命令表 |
| 跨站 iframe 里的输入 | 发给顶层页面的点击、输入、Cmd+A、滚轮都落进了跨进程 iframe；滚轮只滚 iframe | 嵌入式登录框之类不用特殊处理 |
| 延迟 | 点一下到新画面回到运行时中位数 15 ms（最大 18 ms） | 体感接近实时 |
| agent 切换标签页时 zen 能看到什么 | 新开标签页、页面跳转都有事件；"切回已有标签页"**没有任何事件**；但 Playwright MCP 的工具返回里带着 `Open tabs … (current)` 标记 | 跟随规则要靠生命周期事件 + 解析工具返回 |
| 无界面标识 | UA 带 `HeadlessChrome`，`--user-agent` 启动参数可以去掉；客户端提示（brands）不带 Headless 字样；`navigator.webdriver` 为 true——而 Playwright 自己启动时是 false（它默认去掉 `--enable-automation`）。加 `--disable-blink-features=AutomationControlled` 后为 false（实测） | 两个启动参数都用上，和今天 Playwright 启动的浏览器保持一样的可见标识 |
| 没装 Chrome 时的兜底 | Playwright 缓存里的 `chromium-*`（Chrome for Testing 159）和 `chromium_headless_shell-*` 都能用同样的启动参数启动、出画面、收输入 | 没装 Chrome 的机器也能用 |
| 跟 Chrome 对话的代码量 | 手写 WebSocket 客户端约 80 行，纯标准库 | 不需要新依赖 |

**没验证到的**（见「留给 builder」）：

- 窗口真正显示在屏幕上时的流畅度——实验环境连不到显示器，测的是 WebView 的处理开销，不是屏幕合成。
- 只测了 macOS；Windows / Linux 没测。
- 登录态跨重启保留——用的是独立登录目录，按 Chrome 的行为应当保留，没拿真实登录试过。
- "接管时让 agent 等待"是纯 zen 侧逻辑，实验里没做。
- "agent 打字、zen 看得到"没实测（实验里 `browser_type` 的元素描述参数没传对，与连接方式无关；反方向是通的）。

## 目标

1. 桌面端 agent 调用 Playwright MCP 时，浏览器由 zen 以无界面方式启动，画面实时出现在右侧栏「浏览器」标签页；不再弹独立 Chrome 窗口。
2. 人能接管：点击、滚动、键盘（含中文输入法）、粘贴。接管期间该 agent 的浏览器工具调用等待，交还后继续。
3. agent 可见的面完全不变：同样的 `playwright` server、同样的工具、同样的审批；提示词预算不动。
4. 懒启动：第一次浏览器工具调用才启动 Chrome；没人在看时不出帧；闲置一段时间自动退出。
5. 崩溃自愈：Chrome 退出后，下一次调用在同一个端口自动拉起。
6. TUI、CLI、headless、ACP、第三方 RPC 嵌入的行为不变。
7. 全离线可测；不加 Python 依赖；不改 Tauri 壳（Rust）；不放宽 CSP。

## 非目标

- 地址栏、多标签管理、前进后退、书签、历史（那是 C）。
- 随 zen 发布一个内置的 `playwright` server（版本锁定 + 设置卡片）——后续可单独做。
- 把浏览器打进安装包。需要本机有 Chrome/Chromium，或 Playwright 缓存里有。
- 操作原生应用窗口（那是内置 `compute-use` 的事），或镜像原生窗口。
- 接管人**日常使用**的 Chrome（Playwright MCP 的 `--extension` 模式）。
- 录屏、保存画面帧。
- 从页面往外复制、原生右键菜单、文件选择框（见「已知限制」）。

## 反目标（宁可砍功能也不要）

- **画面和按键绝不能落盘**：不进会话记录、轨迹视图、日志、`ZEN_RPC_LOG`、崩溃报告。会话里只有工具调用。
- **不能改变桌面端以外的行为**：不是桌面端启动的运行时，一个字节都不许变（TUI/GUI 对齐）。
- **不能让 Playwright MCP 变得不可用**：内置浏览器起不来时，必须退回今天的行为（弹独立窗口），并说清原因。
- **接管不能变成绕过审批的后门**：交还之后 agent 的下一次操作照常走现有审批门禁；接管不切换任何模式、不改任何权限。
- **等待不能变成死等**：接管期间排队的工具调用必须能被停止运行（取消）打断，并且在界面上看得见它在等；人离开了（关面板、切会话）就自动交还。
- 不新增 Python 依赖（`zenagent-py` 的依赖只有 `httpx`，wheel 保持 kernel-only）；不改 Tauri 壳；不放宽 CSP（`img-src` 不加 `blob:`）。

## 约束

1. **桌面端 webview 不是 Chromium。** Tauri 2 在 macOS 上用的是系统 WKWebView（WebKit），Playwright 接不上。
   所以是"镜像 + 遥控"，不是在面板里放一个真 webview。
2. **Playwright MCP 认环境变量。** `PLAYWRIGHT_MCP_CDP_ENDPOINT` 让它连到现成的浏览器而不是自己启动
   （0.0.86 的 README 与实测）。zen 今天启动 stdio MCP server 时不注入任何环境变量，合并点是
   `zenagent/mcp/client.py:162`（`environment = {**os.environ, **self.env}`）。
3. **MCP 进程启动时端点就定死了。** 运行时要先选好端口，再启动 MCP server。
4. **Chrome 136 起拒绝在默认登录目录上开调试端口。** 必须用自己的 `--user-data-dir`。
5. **一个登录目录同一时间只能有一个 Chrome 实例。** 一个 `zen rpc` 进程最多驻留 4 个会话
   （`zenagent/app/slot_registry.py`，`DEFAULT_MAX_SLOTS = 4`），同一项目可能有多个活会话，各有自己的 MCP server。
6. **`mcp/` 不能向上依赖。** `tests/test_layering.py:121` 规定 `mcp/` 只能依赖 `zenagent.agent.protocol`；
   `tools/` 不能依赖 `app`/`cli`；`app/` 不能依赖 `cli`。浏览器模块必须是叶子包，通过回调接入 MCP 管理器。
7. **运行时今天没有"我是被桌面端启动的"标记。** 桌面端通过 `desktop/src/state/prefs.ts:110` 的 `spawnArgs()`
   传 `--mode/--retries/--automations`，在 `zenagent/cli/rpc/cli.py:138` 一带解析。内置浏览器需要自己的开关。
8. **帧走现有通道。** 运行时 → Tauri 壳 `emit("rpc:frame")` → webview，和内置终端同一条路；界面今天没有任何 Tauri
   `Channel`，也没有任何 canvas 绘制代码（base64 图片都是 `<img src="data:…">`）。CSP 允许 `data:` 不允许 `blob:`。
9. **界面侧的闸门。** 形状检查 `scripts/check_shape.py`（`EXPORT_CAP = 25`，目录类文件 `CATALOG_CAP = 800` 条）；
   样式闸门 `scripts/check-style-{tokens,refs,scales,radius,motion}.mjs`（颜色、间距、字号、圆角、动效只能用
   `desktop/src/styles/tokens.css` 里的令牌）；`desktop/tests/i18nKeys.test.ts` 与 `locale.test.ts`（中英键一致）。
10. **现有先例。** 内置终端：运行时驱动、只在桌面端出现、事件走 `event.type = "terminal"`
    （`zenagent/cli/rpc/terminal.py`，界面侧 `desktop/src/ui/rightbar/TerminalPanel.tsx:70` 用 `client.onFrame` 订阅）。
    终端是进程级的（客户端自己持令牌）；浏览器不同，它属于会话，见下文「多会话」。
11. **开关没有"立即生效"这条路。** `set_pref` 只写 `settings.json`；现成的重装配只有
    `zenagent/cli/rpc/ops_plugins.py:117` 的 `_apply_or_defer`，它在 agent 正在输出时自动推迟到空闲。

## 方案

### 考虑过的几条路

| | 做法 | 结论 |
| --- | --- | --- |
| **A** | **运行时全权负责**：运行时起无界面 Chrome（带调试端口），认领 Playwright MCP，自己通过 WebSocket 跟 Chrome 对话，画面走现有 RPC 到界面 | 一处状态、一处生命周期；Tauri 壳不改；无新依赖 —— **选它** |
| B | 运行时起浏览器，Tauri 壳负责观察和遥控 | 画面走二进制更高效，但壳只有一千行、只做转发，要加第一个网络组件和两三个依赖；端口、接管、关停要跨进程对齐 —— 弃 |
| C | 右侧栏放 Tauri 自己的 webview | macOS 上是 WebKit，Playwright 接不上；操作到不了 agent 的页面 —— 弃 |
| D | 接管时把真 Chrome 窗口亮出来 | 原生输入保真度最高，但 macOS 要"控制 Chrome"的系统授权，三个平台三套办法，而且不再是"内置" —— 弃 |
| E | 运行时用 Chrome 的调试管道而不是端口 | 本机可用，但要把句柄递给 Chrome 得靠一层 shell，Windows 上做不到 —— 弃；端口 + WebSocket 三平台一套代码 |
| F | Playwright MCP 照旧开窗口，zen 只是"搭车"看 | 窗口照样弹，不是内置 —— 弃 |

### 结构

```
桌面端 UI（React，运行在 WKWebView 里）
  右侧栏「浏览器」标签页
     │  browser_* 请求（订阅 / 输入 / 接管 / 弹窗），带当前会话标签
     ▼
  zen rpc 进程 ── 某个会话的运行时
     │  BrowserHost（新包 zenagent/browser/，叶子包，纯标准库）
     │    ├─ 认领：给 Playwright MCP 注入调试端点；调用前"确保浏览器在、人没在操作"
     │    ├─ 观察者：CDP over WebSocket → 跟随的页面、画面帧、页面状态
     │    └─ 输入：鼠标 / 按键 / 编辑命令 → CDP
     │         │  同一个调试端口（127.0.0.1，运行时创建时选定）
     │         ▼
     │    无界面 Chrome（自己的登录目录）
     │         ▲
     │         └── Playwright MCP 进程（不改，只是多了个环境变量）
     ▼
  event { type: "browser", kind: "state" | "frame" } ──► 回到界面（带会话标签）
```

### 运行时（Python）

**何时启用。** 四个条件同时成立才认领，缺一个就是今天的行为：

1. 桌面端启动运行时时带新开关 `--builtin-browser`（`zenagent/cli/rpc/cli.py`，和 `--automations` 并列；
   `desktop/src/state/prefs.ts::spawnArgs()` 负责传）。TUI / CLI / headless / ACP / 其他 RPC 嵌入都不传。
2. 用户偏好 `prefs.builtin_browser` 不为 false（`settings.json`，默认开）。
3. 这个运行时的 MCP 配置里有 Playwright MCP（stdio，命令行含 `@playwright/mcp`、`mcp-server-playwright` 或
   `playwright-mcp`），而且用户没有替它另作安排：自己配了 `PLAYWRIGHT_MCP_CDP_ENDPOINT`、命令行里带了
   `--cdp-endpoint`、`--extension`、`--user-data-dir`、`--storage-state`、`--proxy-server`，或者指定了非 Chromium 系的
   `--browser`，都算用户的选择，不碰（强制注入 CDP 端点会让这些参数静默失效）。
4. `start_mcp` 认领前按查找顺序探测到可用的 Chrome / Playwright 缓存可执行文件。探测不到时**不注入**
   `PLAYWRIGHT_MCP_CDP_ENDPOINT`（Playwright MCP 照今天的方式运行），同时把该会话的浏览器状态记为 `unavailable`
   （原因："没找到 Chrome"）；此时**不自动弹出面板**，仅当用户手动打开「浏览器」标签页时展示原因。

**开关何时生效。** 偏好改了之后走现成的"空闲时重装配"：由 `RpcHost` 通知**所有常驻 slot** 各自执行 `_apply_or_defer`
（`zenagent/cli/rpc/ops_plugins.py:117`）→ `plugin_wiring.reconfigure`（`zenagent/app/plugin_wiring.py:207`），避免只改了
当前 slot 而其他常驻 slot 仍握着旧端点。空闲 slot 立刻应用，正在跑的 run 结束后才应用，和今天改 MCP / 插件配置一样。
也就是说，正在跑的 run 会把已认领的端点用完；面板在等待期间提示"本轮结束后生效"。不做"立即生效"，不打断正在跑的 run。
重装配时把浏览器一起关掉并释放登录目录锁。

**认领 Playwright MCP。** `zenagent/app/plugin_wiring.py:166-192` 的 `start_mcp` 装配配置时，给满足上述四个条件的 server
写入 `env["PLAYWRIGHT_MCP_CDP_ENDPOINT"] = "http://127.0.0.1:<端口>"`，并把它记为"已认领"。端口在运行时创建时
选好（绑一个 0 端口读出来再放开）。`reconfigure` 重建配置时走同一段逻辑，所以用户关掉偏好、重装配之后，
新的 MCP 进程就不带端点，恢复成自己开窗口。

**多会话。** 浏览器属于**会话**，不属于进程：每个会话各有自己的 MCP server，所以各有自己的浏览器、端口、接管状态。
事件和请求本来就带会话标签（`zenagent/cli/rpc/server.py:236-248`、`desktop/src/rpc/client.ts:281-300`），
所以面板显示的永远是界面上当前会话的浏览器；切到另一个会话，面板就换成那一个的。后台会话的浏览器事件到了界面直接忽略，
既不触发自动打开，也不改面板。此外补齐三条边界：

- **原地切会话（in-place `switch_session`）**：空闲 slot 执行 `session resume` / `new` / `fork` 时会在同一个 `Runtime` 上原地切换会话
  （`zenagent/cli/rpc/host.py:520-616`、`zenagent/app/runtime.py:732`）。`Runtime.switch_session` 时必须立刻退订、交还接管、
  关闭当前 Chrome 并释放登录目录锁（下一次调用再按新会话懒启动），避免把上一个会话的页面或接管状态串进新会话。
- **路由强校验**：所有 `browser_*` 请求必须加入 `zenagent/cli/rpc/host.py:50` 的 `SESSION_ADDRESSED_KINDS`，
  确保指向未常驻（disk-only）历史会话的请求直接拒绝，绝不静默回落到其他活跃 slot。
- **后台定时任务（Automation）**：private slot 继承 `--builtin-browser`（后台无头运行、不弹窗）；任务结束进入 warm 池
  调用 `switch_session(None)`（`zenagent/cli/rpc/slot_pool.py:103`）时，走上述同一条清理路径关闭 Chrome 并释放项目登录目录锁，
  避免在 15 分钟 warm 窗口内占着登录目录把用户会话挤到临时目录。

**调用前的钩子。** `McpManager`（`zenagent/mcp/manager.py:213` 的 `call`）新增一个可选的 `before_call(server, tool, abort)`
回调，只对已认领的 server 生效，按顺序做两件事，都能被 `abort` 打断（沿用 `call` 里已有的"与 abort 竞速"写法）：

1. **确保浏览器在**：用 per-host 的 `asyncio.Lock` 串行化初始化/恢复流程（避免单轮并行工具调用或主/子 agent 并发调浏览器时
   拉起两个 Chrome 或重复重启 MCP）；没在运行就启动；启动失败按「端口被占时的恢复」处理，走到头还是不行时，
   **自动回退**：去掉该 server 的 `PLAYWRIGHT_MCP_CDP_ENDPOINT` 并只重启那一个 MCP server，把面板状态置为 `unavailable`
   （写明原因与已退回独立窗口），再放行本次调用（严格守住反目标 #3）；若连回退重启也失败，才以一句可读的 `McpError`
   结束这次调用（"内置浏览器不可用：<原因>"）。
2. **等人类交还**：处于接管状态就一直等，直到交还或调用被取消。

`mcp/` 因此不依赖 `browser/`。子 agent 镜像父级的工具，走的也是同一个管理器，所以自然被同一条规则覆盖。

**浏览器的启动与生命周期。**

- 可执行文件查找顺序：环境变量 `ZEN_BROWSER_EXECUTABLE`（逃生口）→ 平台默认路径
  （macOS `/Applications/Google Chrome.app/Contents/MacOS/Google Chrome`；Windows 的 Program Files / Program Files (x86) /
  LocalAppData 下的 `Google\Chrome\Application\chrome.exe`；Linux 的 `google-chrome`、`google-chrome-stable`、`chromium`、
  `chromium-browser`）→ Playwright 缓存（macOS `~/Library/Caches/ms-playwright`，Linux `~/.cache/ms-playwright`，
  Windows `%LOCALAPPDATA%\ms-playwright`）里的 `chromium-<版本号>`，再不行是 `chromium_headless_shell-<版本号>`。
  缓存里取版本号最大、带 `INSTALLATION_COMPLETE` 标记的那个，内层目录逐个试：`chromium-*` 是 `chrome-mac-arm64`、
  `chrome-mac`、`chrome-linux64`、`chrome-linux`、`chrome-win64`、`chrome-win`；无头版是 `chrome-headless-shell-mac-arm64`、
  `chrome-headless-shell-mac`、`chrome-headless-shell-linux64`、`chrome-headless-shell-linux`、
  `chrome-headless-shell-win64`、`chrome-headless-shell-win`。两种缓存浏览器在 macOS 上都实测可用。都找不到 → 不可用，
  原因写"没找到 Chrome"。
- 启动参数：`--headless`、`--remote-debugging-port=<端口>`、`--user-data-dir=<登录目录>`、`--window-size=1280,800`、
  `--no-first-run`、`--no-default-browser-check`、`--user-agent=<把 UA 里的 HeadlessChrome 换成 Chrome>`、
  `--disable-blink-features=AutomationControlled`（和 Playwright 自己启动时一样，`navigator.webdriver` 才是 false），
  macOS 上再加 `--use-mock-keychain`（避免碰用户钥匙串）。不加 `--no-sandbox`。
- **端口防串线**：启动前确认端口上没人监听；启动后读登录目录下的 `DevToolsActivePort`，确认写的就是这个端口。
  不符就视为启动失败——绝不能让 Playwright MCP 连到别人的浏览器上。
- **端口被占时的恢复**：预留的端口在 Chrome 启动前可能被别的进程占了（驻留很久的会话尤其容易碰上）。分三步：
  等 1 秒再试，最多 3 次（多半是别的程序临时占用）；仍然不行就换一个端口，更新已认领 server 的环境变量、只重启那一个
  MCP server（工具调用照常进行），最多 2 轮；还不行才去掉端点重启该 MCP server 自动退回独立窗口，并把面板标记为不可用。
- **登录目录按项目**：`~/.zenagent/browser/<project_key>/profile`（`zenagent/project.py:89` 的 `project_key`；没有项目
  根目录时用 `default`）。同一项目的会话共享登录态，跨 zen 重启保留。用 `zenagent/automations/file_lock.py:72` 的
  `try_lock` 给目录加锁：锁在 Chrome 启动时获取、随 Chrome 退出（闲置退出、原地切会话、重装配或关闭）释放，不绑死整个 Runtime 生命周期；
  锁被另一个活会话占着时，这个运行时改用一次性临时目录（关闭即删），并在状态里注明。
- **懒启动**：只在钩子里"确保浏览器在"时启动。
- **闲置退出**：15 分钟内没有浏览器工具调用、没人在看、也没人接管，就关掉 Chrome 并释放登录目录锁；下一次调用自动拉起
  （实测 MCP 会自己恢复）。
- **关闭**：桌面端 `desktop/src-tauri/src/rpc.rs:149` 给整个 `zen rpc` 进程的关停宽限总共只有约 3 秒，而 `SlotRegistry.close_all`
  （`zenagent/app/slot_registry.py:216`）目前串行关多个 slot。`Runtime.close`（`zenagent/app/runtime.py:584`）里先关浏览器
  （SIGTERM，宽限缩短至 0.5 秒内不退再 SIGKILL），再关 MCP；`host.close()` 在 `close_all` 前并发通知所有驻留 slot 的浏览器
  一起退出，避免多 slot 串行超 3 秒被强杀留下孤儿 Chrome 占着登录目录里的 `SingletonLock`（即使 Python 的 `flock` 已随进程退出释放，
  孤儿 Chrome 仍会导致下次同项目启动撞 `DevToolsActivePort` 不一致）。

**跟随哪一页。** 只看 `type == "page"` 的目标（实测还会看到 `browser_ui`、`service_worker`，跨站 iframe 也是单独的目标，
一律忽略）。镜像跟随"最近一次被导航、新开、或被显式激活"的页面。另外，每次已认领 server 的工具调用返回后，解析返回文本里
`Open tabs` 段落带 `(current)` 的那一行的 URL，和 CDP 页面目标按 URL 对上；对得上就以它为准。
这一条是为了补"agent 切回已有标签页时没有任何事件"的缺口，是启发式的（依赖 Playwright MCP 的返回格式），
解析不出来就退回只靠生命周期事件。

**画面。**

- 只在有人订阅时才对跟随的页面开 `Page.startScreencast`（JPEG，质量 60，最大 1280×800）。跟随切换时旧的停、新的开。
- 收到帧立刻回执，不靠晚回执限速；运行时只保留**最新一帧**，由一个 10 帧/秒的节拍器取走发给订阅者，中间的丢掉。
- 静止页面 Chrome 本来就不出帧，运行时不做任何轮询。
- 订阅有租期：`browser_watch` 起 2 分钟，面板每 30 秒续一次；租期过了或连接断开就停止出帧。
- 页面标题和地址随状态事件下发，不随帧。

**输入。** 只在接管状态下转发，运行时收到的一律转成 CDP，全部发给跟随的页面。
**严禁阻塞 RPC 主循环**：`RpcHost.run()`（`zenagent/cli/rpc/host.py:137`）是单协程顺序读 stdin 的循环，页面卡死或弹出 JS 对话框时
Chrome 不会响应 CDP 输入命令；因此 `browser_input` / `browser_key` / `browser_text` 在 `_handle_line` 里只做参数校验、
投递到每会话的有界异步队列后立刻回 `ok: true`（队列里积压的连续 `move` 事件合并/丢旧），由独立异步 worker 串行发给 CDP，
保证 `browser_dialog`、`browser_takeover {on: false}`、`cancel` 永远不被堵住。

| 面板发来的 | 运行时做的 |
| --- | --- |
| 指针移动 / 按下 / 抬起 / 滚轮（页面 CSS 像素坐标） | `Input.dispatchMouseEvent` |
| 控制键（回车、Tab、退格、删除、方向键、Home/End、翻页、Esc、F 键） | `Input.dispatchKeyEvent`（`rawKeyDown` / `keyUp`） |
| 文本（输入法合成结束后的整段，或粘贴的剪贴板文本） | `Input.insertText` |
| 带修饰键的组合 | 查"快捷键 → 编辑命令"表，带 `commands` 发出；表里没有的原样转发，让页面自己处理 |

快捷键表在运行时（知道平台）。macOS 上已验证的部分：Cmd+A `selectAll`、Cmd+Z `undo`、Cmd+Shift+Z `redo`、
Shift+← `moveLeftAndModifySelection`、Cmd+← `moveToBeginningOfLine`。Windows/Linux 用 Ctrl，预期 Chromium 会
自己从 Ctrl 组合推出编辑命令，**未验证**。

跨站的嵌入式页面（跨进程 iframe）不用特殊处理：Chrome 会按坐标和焦点把输入路由进去（实测点击、输入、Cmd+A、滚轮
都落进了跨站 iframe）。

页面的 `alert/confirm/prompt`：`Page.javascriptDialogOpening` 报给面板，面板显示文字和「确定 / 取消」，
运行时用 `Page.handleJavaScriptDialog` 代答。对话框开着时 Chrome 不收输入，面板禁用操作。

**接管。**

- `browser_takeover {on}` 打开；`off`、Esc、面板关闭、切到别的会话、原地切会话（`switch_session`）、订阅租期过期都会交还。
  不按"闲置多久"自动交还——人盯着屏幕想一会儿就掉出接管，比多等一会儿更糟。
- 接管中按 Esc 只交还接管（此时若已有排队的浏览器调用，交还后会立刻放行继续执行）；若用户想直接取消排队的调用而不放行它，
  点聊天栏停止按钮或接管提示条上的「停止本轮」触发 `cancel`，打断 `before_call` 等待并同步退出接管。
- 接管是会话级状态：这个会话所有已认领 server 的工具调用（包括只读的快照、列标签页）都等。
  只读的也等，是因为模型拿到快照后的下一步往往就是操作。
- 接管期间人在页面上做的事，agent 交还后看到的页面状态就是结果；zen 不往会话里写任何"人做了什么"。

**隐私与安全。**

- 帧和按键只在内存里走一遭：不进会话 JSONL、不进轨迹、不进日志。`ZEN_RPC_LOG` 只记请求的种类和耗时、从不记内容
  （`zenagent/cli/rpc/reqlog.py`），`browser_*` 请求也不例外；builder 要为"会话记录里搜不到帧数据"写一条测试。
- 调试端口只绑回环地址、随机端口。CDP 本身没有鉴权，本机任何进程都连得上——这和所有用 CDP 的工具一样，是已接受的
  风险；登录目录里只放人在内置浏览器里登录过的站点，权限 0700。
- 不加任何"免审批"路径。

### 线协议（RPC）

会话级请求，和现有 op 一样进协议注册表（`zenagent/cli/rpc/protocol/`），`wire.gen.ts` 用 `scripts/gen_rpc_ts.py`
重生成；事件是 `event.type = "browser"`，由面板用 `client.onFrame` 订阅（`desktop/src/rpc/client.ts:307`）。
名字可按协议注册表的惯例调整，语义如下。

| 请求 | 入参 | 出参 |
| --- | --- | --- |
| `browser_watch` | — | 当前状态；开始出帧并续租 |
| `browser_unwatch` | — | — |
| `browser_input` | 一批指针事件 `{kind: move/down/up/wheel, x, y, button?, deltaX?, deltaY?}` | — |
| `browser_key` | `{type: down/up, key, code, modifiers}` | — |
| `browser_text` | `{text}` | — |
| `browser_takeover` | `{on: bool}` | 当前状态 |
| `browser_dialog` | `{accept: bool, text?}` | — |

事件 `event.type = "browser"`，`kind` 两种：

- `state`：`{phase: off/starting/live/unavailable, reason?, url?, title?, takeover, dialog?: {kind, message}, viewport?, temp_profile?}`。
  任何订阅状态下都发，体积很小。
- `frame`：`{seq, width, height, data}`，`data` 是 base64 JPEG。只发给有效的订阅租期。

### 界面（桌面端）

**标签页。** `WorkPanelTabKind`（`desktop/src/state/stores.ts:230`）加 `'browser'`；`TOOL_TABS`
（`desktop/src/ui/rightbar/RightPanel.tsx:76`）加一项「浏览器」，启动器里能手动打开。标签页集合不持久化
（今天也不持久化），每次启动都是初始的两个。

**自动打开与帧分流。** 界面当前会话的一个 run 里，第一次收到 `phase` 为 `starting` 或 `live` 的状态时（后台会话的不算；
启动前因找不到 Chrome 置为 `unavailable` 也不自动打开），如果「浏览器」标签页没开着、而且用户在这个 run 里没手动关过它，
就自动打开并切过去。手动关过 = 这个 run 里不再自动开；下一个 run 重新来。
在 `desktop/src/state/frameRouter.ts:217` 里必须对 `event.type === "browser"` **显式短路并提前 `return`**（在进入 `noteAgentEvent`、
`deltaCoalescer` 和 `useChatStore` 之前）：`state` 事件按当前项目/会话过滤后交给浏览器状态 store 处理自动打开，
`frame` 事件绝不进任何 store，仅由面板通过 `client.onFrame` 直接接收。

**面板。** `BrowserPanel({ active })`，照 `TerminalPanel` 的样子写，但**不需要**像终端那样切走后还挂着：
标签页不可见就退订。退订会交还接管，所以切会话、关面板都不会让 agent 干等。
**切会话退订防错发**：订阅 effect 的闭包必须捕获订阅时的 `watchedSession` 路径，在所有 `browser_*` 请求尤其是 cleanup 的
`browser_unwatch` 里显式传入 `{ session: watchedSession }`（不依赖 `client.send` 的 `sessionProvider()`），避免切会话 A → B 时
`currentPath` 已先变成 B 导致退订误发给 B、把 A 卡在接管状态直到租期过期。

```
┌────────────────────────────────────────────┐
│ ● example.com                   [ 接管 ]    │  状态条：在线点 + 主机名或标题 + 接管/交还
├────────────────────────────────────────────┤
│                                            │
│            页面画面（等比缩放，居中）         │  <canvas>：base64 → Blob → createImageBitmap → drawImage
│                                            │  （不用 blob: URL，CSP 不用改）
├────────────────────────────────────────────┤
│ 你在操作，agent 正在等待  [停止本轮] [交还]  │  接管时才出现的提示条（有排队调用时显「停止本轮」）
└────────────────────────────────────────────┘
```

状态与文案（中英都要进 `desktop/src/i18n/` 的子文件）：

| 状态 | 显示 |
| --- | --- |
| `off` | "浏览器还没启动——agent 第一次用到时会自动出现" |
| `starting` | "正在启动…" |
| `live` | 画面 + 状态条 |
| `live` 但没有页面 | "还没有打开的页面" |
| `unavailable` | 原因 + 下一步，例如"没找到 Chrome"；并提供「改用独立窗口」 |
| 开关已关、等待生效 | "本轮结束后改用独立窗口" |
| 接管中 | 提示条；画面可操作 |
| 有对话框 | 对话框文字 + 确定 / 取消；此时画面不可操作 |

「改用独立窗口」= 把 `prefs.builtin_browser` 设为 false，再走「开关何时生效」里那条重装配路径（和设置页开关是同一个动作）。

**指针。** 接管时才转发。面板把指针位置按"等比缩放 + 居中"换算成页面像素；移动事件按动画帧合并（不超过 60 次/秒）。

**键盘。** 接管时点一下画面把焦点放进面板里的隐藏输入框：

- 可打印的键交给隐藏输入框，`compositionend` 之后的整段文本走 `browser_text`（中文输入法因此可用）；`keydown` 中忽略 `event.isComposing`。
- 控制键和组合键走 `browser_key`。
- 粘贴：拦截 `paste` 事件，把剪贴板文本走 `browser_text`；`Cmd+V` / `Ctrl+V` 不在 `keydown` 中 `preventDefault()` 也不走 `browser_key`，以免吃掉原生 `paste` 事件。
- **Esc 交还接管，并且不往下传**——`desktop/src/App.tsx:256` 把 Esc 当作"取消运行"，`:263` 把它当作"退出全屏"，
  接管中的那一下 Esc 必须在捕获阶段停掉。接管期间其余按键都归页面（`Cmd+K`、`Cmd+B` 这类应用快捷键会被页面拿走，
  先交还再用）。
- 交还后焦点回到对话输入框。

### 设置

一个运行时同步的偏好 `prefs.builtin_browser`（默认开），读写走现有的 `prefs` / `set_pref`（`SettingsPage.tsx:494-539`
的做法；名字要进 `zenagent/cli/rpc/ops_config.py:29` 的布尔偏好白名单）。开关放哪一页留给 builder，建议 MCP 设置页里
靠「内置」区的一行："内置浏览器 · 把 Playwright 的浏览器显示在右侧栏（需要 Chrome）"。

## 已知限制（第一版接受）

- 从页面往外复制不行：CDP 的复制命令没有系统剪贴板可写。往页面里粘贴可以。
- 右键菜单、文件选择框、浏览器自带的权限提示和下载界面进不了画面。页面的 `alert/confirm/prompt` 可以。
- agent 切回已有标签页后只点击、不跳转时，镜像靠解析工具返回来跟上；解析失败就停在原来那页，直到下一次跳转。
- 同一项目同时开着两个会话时，后到的那个用一次性登录目录，不共享登录态。
- 开关要等正在跑的 run 结束才生效。
- 窗口不可见（最小化、被遮挡）时的流畅度没有实测数据。

## 验收

1. 桌面端、配了 `playwright` server、偏好为开：agent 第一次调用浏览器工具时启动无界面 Chrome（没有窗口弹出），
   「浏览器」标签页自动打开并显示页面；导航、点击、打字、快照、开关标签页等工具照常可用。
2. 标签页关掉后 1 秒内不再出帧；页面静止时每秒不超过 1 帧。
3. 接管：点击、滚动、中文输入、粘贴都作用到页面（含跨站 iframe 里的输入框）；agent 的下一次浏览器调用进入等待且界面上
   看得到；交还后它继续。Esc 交还且不取消运行；点击「停止本轮」或聊天栏停止按钮直接取消排队中的调用并同步退出接管。
   页面弹 `alert/confirm/prompt` 时输入不会堵死 RPC，`browser_dialog` / 交还 / 取消照常响应。
4. 杀掉 Chrome：下一次工具调用在同一个端口拉起，Playwright MCP 不用重启，面板恢复。
5. 找不到 Chrome 或运行期启动彻底失败：启动前探测不到时（测试里把查找路径全部指向不存在的位置）不注入端点，
   Playwright MCP 照今天的方式自己开窗口，面板手动打开时写明原因且不自动弹出；运行期懒启动彻底失败时，自动去掉端点只重启该 MCP server
   退回独立窗口，面板写明原因。
6. 端口被占（测试里先占住端口）：重试、换端口并重启那一个 MCP server 后工具调用成功；并发工具调用进入 `before_call` 时串行化，不重复拉起 Chrome。
7. 关掉偏好：所有常驻 slot 各自按空闲时重装配（空闲的立刻生效，正在跑的 run 不被打断、结束后生效），新的 MCP 进程不带端点，恢复今天的行为。
8. 多会话与切会话：同一个项目开着两个会话时面板各自显示当前会话的浏览器、后台会话不抢面板；从 A 切到 B（含关闭/新建/恢复导致的空闲 slot 原地 `switch_session`）时，A 的 `browser_unwatch` 显式发给 A 并交还接管，原地切会话关闭旧 Chrome 释放登录目录锁；对未常驻历史会话的 `browser_*` 请求被拒绝、不串到其他活跃 slot。
9. 非 `zen rpc` 入口（TUI、CLI、headless、ACP）的 MCP 启动命令行与环境变量逐字节不变。
10. 会话记录、轨迹、日志里搜不到任何帧数据或按键内容。
11. 全离线测试：CDP 用测试里的假 WebSocket 服务端模拟，Chrome 用假的可执行文件；界面侧坐标换算、按键分类、
    帧缓冲这些纯函数用 `node --test` 覆盖；e2e 用假桥（`desktop/src/dev/`，和 `work-panel.spec.ts` 里终端帧的做法一样）
    推 `browser` 事件。`bash scripts/check.sh` 全绿，形状 / 分层 / 样式 / i18n 闸门全过。
12. **macOS 真机**：窗口可见时 10 帧/秒流畅、打字延迟可接受（含一个带跨站 iframe 的页面）。这一条实验环境测不了，
    必须是实施后的第一步。

## 发版与升级注意

- 不改 agent 可见的工具，提示词预算和 golden 都不用动。
- 依赖 Playwright MCP 的两个没写进文档的细节：环境变量 `PLAYWRIGHT_MCP_CDP_ENDPOINT`，以及工具返回里
  `Open tabs` 段落的 `(current)` 标记。用户的配置是 `@playwright/mcp@latest`，上游改格式时跟随规则会退化到只靠
  生命周期事件，功能不会坏。升 Chrome 或换机器后要重跑一遍「验收」的第 1、3、4 条。
- 文档：`docs/guide/mcp.md` 加一节「内置浏览器（桌面端）」，`docs/feature-map.md` 加一行，CHANGELOG 加条目。

## 本设计的判断（可推翻）

1. 第一版只认领用户已有的 `playwright` server，不做内置 server。
2. 登录目录按项目共享，不按会话；冲突时后到的用临时目录。
3. 接管不按闲置自动交还；只由按钮、Esc、面板关闭、切会话或租期过期交还。
4. 接管期间只读的浏览器工具也等。
5. 画面默认 10 帧/秒、JPEG 质量 60、最大 1280×800；面板全屏时可以由 builder 调高一档。
6. 闲置 15 分钟关浏览器。
7. 默认改写 UA 去掉 `HeadlessChrome`，并加上 `--disable-blink-features=AutomationControlled`。zen 直接启动的无界面
   Chrome 这两处都比 Playwright 自己启动的浏览器"更像自动化"，不加更容易被反爬拦截。
8. 一个 run 里自动打开一次标签页；用户关过就不再开。
9. 传输统一走端口 + WebSocket，不用管道。
10. 接管期间应用快捷键归页面，Esc 除外。

## 独立审读后补定的（本设计的判断，可推翻）

设计初稿交给一位读不到这段对话的实施者审过，代码引用逐条核对无误，他提了 6 个"只能靠猜"的问题。下面是答复：

1. **开关走哪条路生效？** 用现成的"空闲时重装配"，不做立即生效；重装配时关浏览器。理由：这是今天改 MCP / 插件
   配置的既有行为，立即生效就得打断正在跑的 run。
2. **多个会话时面板跟谁？** 浏览器属于会话。面板跟界面当前会话；后台会话的事件忽略；切会话等于交还接管。
   理由：MCP server 本来就是每个会话一份；不这样的话，输入会打进后台会话的页面，或者 agent 在没人看的地方干等。
3. **哪些用户配置不认领？** 用户自己配了端点、带了 `--cdp-endpoint` / `--extension`、或指定了非 Chromium 系
   `--browser` 的，一律不碰。理由：「不能让 Playwright MCP 变得不可用」。
4. **没装 Chrome 时用缓存里的哪个？** 先 `chromium-<版本号>`，再 `chromium_headless_shell-<版本号>`，各按内层目录逐个试
   （清单见上文，macOS 两种都实测可用）。理由：只装过无头版的机器否则会永远报"没找到 Chrome"。
5. **预留的端口被别人占了怎么办？** 重试 → 换端口并只重启那一个 MCP server → 才标记不可用。理由：常驻会话从选端口
   到启动 Chrome 可能隔很久，一次失败就永久降级太脆。
6. **跨站 iframe 里的输入？** 实测可用，不需要特殊处理（见「输入」）。

## 二次审读后补定的（结合代码核对）

对照 `host.py` / `runtime.py` / `slot_registry.py` / `slot_pool.py` / `frameRouter.ts` / `client.ts` / `rpc.rs` 核对后，补定以下 6 处：

1. **认领前探测 + 运行期失败自动回退**：`start_mcp` 认领前先探测可执行文件，找不到就不注入端点（面板记录 `unavailable` 但不自动弹出）；若认领后懒启动彻底失败，去掉端点只重启该 MCP server 自动回退独立窗口，与反目标 #3 和验收 #5 完全对齐。
2. **原地切会话、未常驻会话、多 slot 偏好与定时任务**：`Runtime.switch_session`（含定时任务进 warm 池）关闭 Chrome、交还接管并释放 profile 锁；`browser_*` 加入 `SESSION_ADDRESSED_KINDS`；`set_pref(builtin_browser)` 由 `RpcHost` 广播给所有常驻 slot 各自 `_apply_or_defer`。
3. **非阻塞输入与前端分流/退订防竞态**：`browser_input/key/text` 在 `_handle_line` 入有界队列后立刻回执，不阻塞 `RpcHost.run()`；`frameRouter.ts` 对 `event.type === "browser"` 显式短路；面板所有 `browser_*`（尤其 cleanup 的 `browser_unwatch`）显式携带捕获的 `watchedSession`。
4. **接管取消语义与并发初始化**：接管中按 Esc 只交还（排队调用立即放行）；要直接取消排队调用而不放行，用「停止本轮」/ 聊天停止按钮触发 `cancel` 并同步退出接管。`BrowserHost.ensure_ready()` 加 per-host `asyncio.Lock`。
5. **3 秒关停预算与 `SingletonLock`**：退出时并发关闭各 slot 浏览器（SIGTERM 0.5s 后 SIGKILL），避免 `close_all` 串行超 3 秒被 Tauri 强杀留下孤儿 Chrome 占锁；profile `try_lock` 随 Chrome 退出即释放。
6. **不认领参数与粘贴键**：用户显式配置 `--user-data-dir` / `--storage-state` / `--proxy-server` 时不认领；`Cmd+V` / `Ctrl+V` 不在 `keydown` 里 `preventDefault()`，留给原生 `paste` 事件。

## 留给 builder 的

- **先做真机验证**：在真实应用里把帧从运行时送到 WKWebView，量一下 Tauri 壳那一跳（`serde_json` 解析 + `emit`）
  的开销，以及窗口可见时的流畅度。实验只量到 WebView 的处理成本，没量到壳和屏幕合成。不够快再考虑降帧或
  换传输，那时方案 1 和方案 B 的取舍要重新看。
- 模块拆分（`zenagent/browser/` 下按启动 / 观察者 / 输入 / CDP 客户端分文件，满足 `scripts/check_shape.py` 的形状阈值
  和 `EXPORT_CAP`）、op 与事件在协议注册表里的最终命名、是否要动 `PROTOCOL_VERSION`。
- `before_call` 钩子的确切签名与它在 `call` 重连重放路径上的行为；"只重启一个 MCP server"的管理器接口。
- 快捷键表的完整内容；Windows / Linux 上 Ctrl 组合是否真的不需要 `commands`；两个平台的可执行文件路径和缓存内层目录。
- 跟随规则的细节：`Open tabs` 解析失败的退路；同 URL 多个页面时怎么选。
- 界面怎么判定"当前会话"、怎么过滤后台会话的 `browser` 事件。
- 设置开关放在哪一页；「改用独立窗口」和设置页开关如何共用一个动作；等待生效期间的提示。
- 排队中的工具调用在对话里怎么显示（沿用"执行中"的卡片，或加一句"等待你交还"）。
- 状态条显示主机名还是页面标题；鼠标指针在画面上怎么提示（CDP 不提供真实光标位置）。
- 订阅租期的心跳与断线清理怎么挂到现有连接生命周期上。
- 假 CDP 服务端、假 Chrome 可执行文件这两个测试夹具的形态。
