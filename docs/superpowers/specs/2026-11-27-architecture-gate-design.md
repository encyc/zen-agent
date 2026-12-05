# 架构门禁：从「数行数」换成「量结构」

日期：2026-11-27
状态：待批准
取代：`scripts/check_architecture.py` 的代码文件行数口径（catalog 条目口径保留）

## 意图

现有门禁用文件行数代理「上帝类」。代理选错了：它误报没人碰的文件、漏报单个巨型函数、并且把最便宜的合规路径训练成改 JSON。目标换成**直接测量三种结构病**，让门禁的红灯指向真正该拆的地方，且不可被绕过。

为什么现在做：allowlist 自 2026-11-07 起变更 50 次——新增 22、放宽 79、收紧 14、摘除 15，其中 **11 次是纯记账提交**（只改 JSON，零代码）。一个让合规比正确更便宜的门禁不提高质量，只把风险转移到没人认真 review 的 JSON diff 上。

## 证据（可复现，命令见文末）

**代理的三种失效**

| 文件 | 行数 | 事实 | LOC 门禁判定 |
|---|---|---|---|
| `tools/todo.py` | 784 | 90 天仅 3 次提交 | 接近报警（误报） |
| `cli/repl.py` | 788 | `repl()` 单函数 CX 133 / 597 行，占全文件 76% | 放行（漏报） |
| `limits.py` | 723 | 早已拆完 | allowlist 仍挂 963（240 行额度作废） |

**本仓库真实的结构病（包内 354 个类 / 2490 个函数）**

类表面积（`public > 15` 仅 4 个）：

| 类 | public | self 属性 | WMC | 是否已分解 |
|---|---|---|---|---|
| `ChatController` | 41 | 23 | 169 | 否 ← 真上帝 |
| `Runtime` | 21 | 60 | 121 | 否 ← 状态上帝 |
| `ZenAgentApp` | 44 | 32 | 127 | 是（10 个 `app_parts/` mixin） |
| `RpcHost` | 4 | — | 192 | 是（`RunsOps`+`AutomationsOps`） |
| `Agent` | 21 | 22 | 49 | 否（低复杂度门面） |

这张表本身就是论据：**WMC 单独用是废的**（把两个已拆净的门面判成最严重），**表面积单独用也偏**（`ZenAgentApp` 44 但健康）。能分开的是「表面积大」×「没有分解」。

函数复杂度（`CX > 30` 共 15 个）：`repl` 133、`_family_detail` 64、`main` 56、`_handle_line` 54、`_session_op` 52，三个 provider 的 `_events_from_chunks` 45–50，`agent_loop` 43。

循环依赖（`import_graph.py` 报 3 组，共 **16 个模块在环里**）：`app/*` 10 个、`agent/{timeouts,tool_exec,loop,result_budget}` 4 个、`agent.{session_index,session}` 2 个。`session.py`（912 行）拆不动的根因就是那个双模块环。依赖扇出最高的是 `cli/tui/app.py`（out=44）和 `app/runtime.py`（out=38）。

## 目标

1. 门禁的红灯指向**结构病**（类内耦合、状态面、函数复杂度、依赖拓扑），而不是文件长度。
2. 不可被绕过：拆分动作必须真的降低被测指标。
3. 白名单是个位数条目、按**被测量的对象**（类 / 函数 / 环）登记，不是按文件。
4. 误报可核查：每条判定都能指出具体方法名/属性名/环边。

## 非目标

- 不追求「架构评分」。不做趋势图、不做 dashboard、不做历史数据库。
- 不引入第三方依赖（延续 stdlib only）。
- 不改 `check.sh` 作为唯一入口的结构，不改 CI matrix。
- 不重构任何被登记的业务代码。这份设计只交付**测量与门禁**。拆分 `ChatController` / `Runtime` 是后续独立任务。

## 反目标（做到这些算失败）

- 新门禁上线半年内，白名单条目数超过 20，或出现「为了过门禁而登记」的纯记账提交节奏——那就是重蹈覆辙。
- 新门禁把已拆干净的文件判红（`ZenAgentApp`、`RpcHost` 误报），逼人拆掉健康的 mixin 结构。
- 新门禁与 `docs/guide/i18n.md` 的双形状决定冲突，导致文案目录被迫按语言再拆。

## 约束（已存在的决定，新门禁必须兼容）

1. **文案目录按条目计、不按行计**（`ca5f9a90`，见 memory `b88c`）。这是**对的**，不被本次改动推翻——LOC 门禁只删「代码文件按行」这一条，catalog 条目口径原样保留。
2. **i18n 两种形状并存**：TUI 一门语言一个文件、GUI 一个功能面一个文件内含 zh+en。不得以「结构门禁」为由要求统一。
3. **pyproject 的 mypy 棘轮范式**（67 模块冻结，注释写明「不要加条目，修好后删掉」）是本仓库最健康的白名单形态，本次对齐它。
4. `scripts/check.sh` 是唯一门禁入口（CI 与本地跑同一份）；`scripts/release-check.sh` 也要跑。
5. stdlib only；Python 3.11+；测试用 pytest，现有 `tests/test_architecture_gate.py` 的 8 个用例是替换对象，不是追加对象。

## 备选方案与取舍

**A. 换尺子：类表面积 + 函数复杂度 + 循环依赖，LOC 代码口径删除。** ← 已选

- 量的是病本身；白名单回归个位数（4 类 + 15 函数 + 16 模块环）；可被 CI 机械判定。
- 代价：要处理 4 个类 / 15 个函数的存量；扫描器要新写。

**B. 换对象：只做依赖拓扑（扩 `import_graph.py` 进 CI），不测类内部。**

- 最便宜，现成脚本，不误报。
- 致命缺陷：`ChatController`（41 个公开方法、873 行一个类）**完全漏网**。类内上帝正是本仓库最严重的形态，B 抓不到。

**C. 换机制：数值只报告，守门交给发版前的结构审查（subagent 读 diff）。**

- 零误报。
- 但结果不可复现、CI 无法判定，等于没有约束。与「要正确约束」相冲。

选 A：唯一同时满足「量的是病」「白名单个位数」「CI 可判定」三条。

## 设计

### 1. 三个门禁

所有门禁读同一份 `docs/architecture/budget.json`（**取代** `allowlist.json`，单一数据文件，不分散到 pyproject——pyproject 的 mypy 列表已经太长）。形状与 `_notes` 约定沿用现有文件：顶层只有被门禁读取的键 + `_notes`，出现裸键即报错（延续 `_stray_allowlist_keys` 的教训：没人执行的 cap 比没有 cap 更危险）。

```json
{
  "classes":   { "<dotted.Class>": {"public": n, "attrs": n, "wmc": n} },
  "functions": { "<relpath>::<qualname>": {"cx": n, "lines": n} },
  "cycles":    [ ["<module>", "..."], ["<module>", "..."] ],
  "catalogs":  { "<relpath>": n },
  "_notes":    { ... }
}
```

#### 1a. 类表面积棘轮

对每个类计算三个数，任一超过登记值即失败：

- `public`：公开方法数（`FunctionDef`/`AsyncFunctionDef`，名字不以 `_` 开头）。
- `attrs`：**实例属性数**——所有方法体内 `self.X = ...` / 注解赋值的 `X` 并集（含 `__init__` 之外的方法写入的属性）。
- `wmc`：所有方法（含私有）的圈复杂度之和。

**必须按继承闭包计数。** 这是本设计的关键点：如果只数类 `body` 里的方法，`ZenAgentApp` 拆成 10 个 mixin 后数字会掉到 44，门禁就把「拆分」误当「治好」。实现上：收集目标类 + 其所有在本包内的基类（`bases` 递归，遇 `ABC`/`ModalScreen[...]` 等外部基类停止），合并方法集后再计数。`RpcHost` 的 `RunsOps`/`AutomationsOps` 同样被并入。

`attrs` 不因 mixin 合并而重复计数（按属性名求并集）。方法按名字去重（子类覆盖算一次，WMC 取子类那份）。

判定按**类名**而非文件：`ChatController` 换个文件也还是 `ChatController`。

**两种计数的实测差异（这是本设计最需要拍板的一处）：**

| 类 | 单文件计数（public/attrs/WMC） | **闭包计数** | 单文件承载公开方法占比 |
|---|---|---|---|
| `ZenAgentApp` | 44 / 32 / 127 | **79 / 32 / 371** | 44/79 = **56%** |
| `RpcHost` | 4 / — / 192 | **4 / 15 / 263** | 4/4 = 100% |
| `ChatController` | 41 / 23 / 169 | 41 / 23 / 169 | **100%** |
| `Runtime` | 21 / 60 / 121 | 21 / 60 / 121 | **100%** |
| `Agent` | 21 / 22 / 49 | 21 / 22 / 49 | 100% |

闭包计数下 `ZenAgentApp` 是全仓最大的两个数之一。**这不是误报，是陈述事实**：拆成 10 个 `app_parts/` 治好了文件长度，79 个公开方法仍然挂在同一个对象上。是把它判为「已分解、放行」，还是「尚未真正分解、报出来」，取决于是否还要继续拆 TUI——见文末待决事项。

**阈值取实测断崖，不取整关口。** public 分布是 `>=21` 有 4 个、`16–20` **一个都没有**、`11–15` 有 6 个；attrs 是 `Runtime` 60 一枝独秀、第二名 32。因此闭包口径下的三档阈值取 `public >= 40`、`attrs >= 40`、`WMC >= 250`——恰好命中 4 个类、放行其余 350 个，且每个阈值都落在一段空档旁边而不是空档中间。

#### 1b. 函数复杂度棘轮

按 `相对路径::qualname` 登记 `cx` 与 `lines`，两个数只许降：

- `cx`：分支类节点计数——`if`/`for`/`async for`/`while`/`ifexp`/`except handler`/`with`/`async with`/`assert`/`BoolOp`/`comprehension`/`try`（与上文测量脚本口径一致，写进文档以免漂移）。
- `lines`：`end_lineno - lineno + 1`（物理行，含注释——此处刻意用物理行：判断一个函数是否过长，读的人面对的就是物理行）。

覆盖 `zenagent/**.py` **与 `tests/**.py`。后者不是补洞，是**指标天然就行**：`tests/test_rpc_v2.py` 2402 行不会被判红（它是一堆小测试函数），而 LOC 门禁当初把它排除在外，是因为按行数它必然红——这正是两个口径优劣的直接对照。

#### 1c. 循环依赖冻结

复用 `scripts/import_graph.py` 的 `scan_modules` / `parse_file` / `tarjan_scc`（已是 stdlib、已测过），不在新脚本里重写 AST 解析。

- 基线：`budget.json.cycles` 记录**当前 3 组 SCC 的成员集合**（按排序后的成员列表比较，与顺序无关）。
- 失败条件（三项任一）：(a) 出现基线里没有的 SCC；(b) 基线 SCC 的成员集合变大；(c) 某组的**环内边数**增长。每条失败都要打印出成员列表与新增的边，不能只说「环变大了」。
- 允许缩小：拆掉一条边让 SCC 分裂 → 更新基线、条目组数减少。
- 不要求现在就消灭这三组：`app/*` 那 10 个模块是 bootstrap 装配面，拆环是独立工程。

### 2. TypeScript 侧（补洞，不是新功能）

现状：`allowlist.json` 的 TS 截面覆盖 235 个文件，删掉行数口径后**disktop 将完全失去代码级门禁**。而 desktop 恰恰是「导出面爆炸」而非「类爆炸」的地方——144 个模块里 `exports > 25` 只有 3 个，`lines > 800` 只有 2 个，但 `icons.tsx`（40 个导出 / 384 行）、`stores.ts`（38 / 658）、`rpc/types.ts`（28 / 310）都短而宽。类只有 3 个（`PaneCache`、`RpcClient`、`ErrorBoundary`），拿类指标去测它们等于不测。

因此 TS 侧的指标是**模块导出面**：`^\s*export\s+(default\s+)?(async\s+)?(function|const|let|class|type|interface|enum)` 计数，按文件登记、只许降。`*.gen.ts` 继续跳过（生成的线协议派生文件，测在源头 `rpc/types.py`）。纯数据导出（`icons.tsx` 的图标表）未来可参照 catalog 口径给「条目」豁免，本版**不做**，先按实测值登记，留观察。

范围沿用现在的 `desktop/{src,e2e,tests}`，235 个文件、3 个超阈。

### 3. LOC 门禁的去留

- **删**：代码文件按行数（`DEFAULT_CAP = 800` + `python`/`ts` 截面）整条删除，`allowlist.json` 的 `python`/`ts` 段落随之消失。
- **留**：文案目录按条目（`CATALOG_CAP = 800`、`CATALOG_MIN_ENTRIES = 50`、`CATALOG_ENTRY_RATIO = 0.85`）**原样保留**，搬进 `budget.json.catalogs`。它本来就是正确的口径（数据文件没有耦合可测，只有导航成本），且 `i18n` 按 ~2.7 行/天在长。
- 依据：行数是耦合度的代理，catalog 条目数是导航成本本身。前者可以被更好的代理取代，后者取代不了。

### 4. 交付物

| 文件 | 动作 |
|---|---|
| `scripts/check_shape.py` | 新建：类 / 函数 / 模块导出面 / catalog 扫描与判定，stdlib only，`--root` 供自测 |
| `scripts/import_graph.py` | 小改：把 `scan_modules`/`parse_file`/`tarjan_scc` 变成可被 `check_shape.py` 导入（避免重复实现） |
| `docs/architecture/budget.json` | 新建，取代 `allowlist.json` |
| `docs/architecture/allowlist.json` | 删除 |
| `scripts/check.sh` | 换掉「architecture budget」那一步 |
| `scripts/release-check.sh` | 同上（保持两处同口径） |
| `tests/test_architecture_gate.py` | 重写：覆盖各门禁的通过 / 失败 / 缩小 / 绕过 |
| `docs/architecture.md`、`docs/guide/i18n.md` | 口径描述更新 |

三个提交：(1) 新扫描器 + 自测；(2) 换门禁入口 + 删 LOC 代码口径 + 文档；(3) 登记存量基线。第 3 步必须能在第 2 步之后独立验证「只登记、不改代码」。

### 5. 存量基线（新门禁上线当天的正确值）

- `classes`（闭包口径，4 条）：`ZenAgentApp` 79/32/371、`ChatController` 41/23/169、`Runtime` 21/60/121、`RpcHost` 4/15/263。（`Agent` 21/22/49 低于全部三档阈值，不入表。）
- `functions`（15 条）：`repl` 133、`_family_detail` 64、`main` 56、`_handle_line` 54、`_session_op` 52、三个 `_events_from_chunks` 45–50、`agent_loop` 43、`assemble` 33、`render_command_result` 33、`_load_config_file` 32、`format_query` 32、`_bash` 31、`_validate_questions` 31。阈值取实测值，不取整关口（沿用 `67635a0` 的教训）。
- `exports`（3 条）：`icons.tsx` 40、`stores.ts` 38、`rpc/types.ts` 28。
- `cycles`（3 组，16 个模块）。
- `catalogs`：现 `allowlist.json` 里已无 catalog 条目（catalog 走默认 800 上限），预计同样为空，除非 `i18n` 已超。

登记条目总数 **≤ 25**。若实施时超过，说明测量口径定错了，停下来重新讨论，而不是扩白名单。

## 验收标准

1. `scripts/check.sh` 全绿，`scripts/release-check.sh` 全绿。
2. 每类门禁各一条失败测试：类多一个公开方法、函数 CX +1、模块导出 +1、新增一个环。
3. 一条**绕过测试**：把 `ZenAgentApp` 的某个公开方法搬进新建的 mixin，闭包计数不变（类不因搬家而变「小」）。这是本设计的核心保障。
4. 一条**误报测试**：`RpcHost` 在基线内不报错——它 WMC 263 但只有 4 个公开方法，是全仓唯一「复杂但不宽」的类，必须证明门禁不判它。
5. 删掉 LOC 代码口径后，`todo.py`（784 行、3 次提交）与 `limits.py`（723 行）不再出现在任何警告里。
6. `i18n/{en,zh}.py` 与 `messages*.ts` 仍按条目计量，`docs/guide/i18n.md` 的口径与代码一致。

## 待你决定（写在文档里，不阻塞实施）

1. **`ZenAgentApp` 判红还是放行。** 闭包计数 79 public / WMC 371，是全仓最大。判红 = 承认「拆文件不等于拆类」，会逼出 TUI 的下一步拆分；放行 = 承认 10 个 `app_parts/` 是合理的最终形态，但门禁从此对这个对象失去约束力。
2. `ChatController` / `Runtime` 何时拆、怎么拆——本设计只登记，不拆。
3. 是否加「软报告」（churn 热点 + co-change 对）。数据已有（`chat.py↔views.py` 23 次、`tui/app.py↔commands.py` 18 次），但不进硬门禁。

## 留给 builder 的自由度

- `budget.json` 的键名与层级（只要一个文件、`_notes` 约定、只许降）。
- 各门禁的报错文案与排序。
- `check_shape.py` 内部结构；是否把 `cx` 计数抽成可复用函数。
- 测试文件怎么组织（现有 8 个用例替换成多少条、是否拆文件）。
- 基线更新方式（手工编辑 JSON，还是提供 `--update`；**若提供 `--update`，必须同时输出 diff 供 review**）。

## 风险

| 风险 | 对策 |
|---|---|
| 新门禁又变成「改 JSON 就绿」 | 白名单按被测对象登记（类 / 函数 / 文件 / 环），改动必然改多处；`_notes` 要求写明原因；条目数 ≤ 25 |
| 阈值定得太紧，正常开发频繁撞墙 | 阈值来自实测断崖，不取整关口；撞墙说明该拆，这是门禁的意图 |
| 闭包计数误判 | 只递归本包内基类，外部基类（Typer、Textual、pydantic）停止；用 `ZenAgentApp` 绕过测试与 `RpcHost` 误报测试钉住 |
| 阈值被「拆文件」骗过 | 闭包计数 + `ZenAgentApp` 绕过测试；TS 用模块导出面而非文件行数 |
| 拆环工程量大，门禁长期红灯 | cycles 只禁新增、不禁存量，存量已登记为基线 |
| 与已有 i18n 决定冲突 | catalog 口径原样保留（约束 1、2），验收标准 6 钉住 |
| 拆环工程量大，门禁长期只有红灯 | cycles 只禁新增、不禁存量；存量已登记为基线，不会每天红 |
| 与已有 i18n 决定冲突 | catalog 口径原样保留（约束 1、2），验收标准 6 钉住 |

## 复现本文所有数字

```bash
python3 scripts/check_architecture.py                 # 现有门禁现状
python3 scripts/import_graph.py                       # 3 组 SCC、fan-in/out
# 类表面积 / 函数 CX：见本设计的测量脚本（实施时落入 check_shape.py --report）
```
