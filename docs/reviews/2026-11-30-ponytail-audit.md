# Ponytail 审计修复清单（2026-11-30）

范围：`zenagent/`、`tests/`、`scripts/`。`desktop/`（TS/Rust）未读、未跑。

**基线证据**（审计当日 HEAD `8ed7dc86`，0.16.3）：`pytest -q` → **3334 passed / 2 failed**，两条失败都在
`tests/test_terminal.py`，根因是本机沙箱不能 `pty.openpty()`（`OSError: out of pty devices`），不是代码问题；
`ruff check .` → All checks passed；`mypy zenagent` → Success: no issues found in 273 source files；
`scripts/check_architecture.py` → ok。

**方法**：`ponytail-audit`（整仓只读审计，只出报告、不改代码），顺序是「对 → 安全 → 扛得住负载 → 有测试 →
快 → 精简」。标 ✅ 的三条由本人写出最小复现并跑过，其余为读码确认。按仓库约定，本文只写符号名，不贴行号。

**结论**：健康。没有架构性或安全问题，只有一处会给出错误答案、一处窄窗口数据丢失，其余是边界条件和浪费。
按下面顺序修即可，每条可独立提交。

**状态**：全部完成。分支 `ponytail-audit`（工作树 `.agents/worktrees/ponytail-audit`），每个条目一个提交，
落点见文末。闸门：`ruff`、`mypy`、`check_architecture.py`、prompt goldens、`gen_rpc_ts.py --check`、
`check_worktrees.py`、全量 `pytest` 全绿（本机沙箱不能建伪终端，`tests/test_terminal.py` 的两条按基线跳过）。

---

## 修复清单

- [x] **0. `grep` 参数描述写清引擎差异**（本轮已做，`zenagent/tools/search.py` 的 `GREP.parameters`）
  - 原来写的是 "Python/RE2 regular expression."：既不准确，掩盖了「装不装 ripgrep 行为不同」这件事。
  - 现写 "RE2 syntax when ripgrep is installed (no lookaround or backreferences); Python re otherwise"。
  - prompt golden 不受影响（`tests/golden/prompts/tools.json` 只存工具描述文本，不存参数 schema）；
    `pytest tests/test_tools_search.py tests/test_prompt_goldens_capture.py` → 31 passed。

- [x] **1. `grep`：ripgrep 拒绝的模式被当成「没有匹配」**（Must，错误答案）✅
  - 位置：`zenagent/tools/search.py` 的 `_rg_grep`、`_grep`。
  - 现象：`_rg_grep` 从不看 `proc.returncode`。rg 对不支持的模式（后行断言、反向引用）退出码 2、stdout 为空，
    于是工具返回 `no matches for ... (engine: rg)`。实测 `(?<=def )foo` 在含 `def foo():` 的文件上返回无匹配；
    同样的模式在没装 rg 的机器上能命中。
  - 修法：`await proc.wait()` 之后判断 `returncode`：`0`/`1` 正常，其余返回 `None`，让 `_python_grep` 重扫
    （或直接回一条「该模式需要 Python 引擎」的错误）。约 3 行。
  - 验收：单测把 `asyncio.create_subprocess_exec` 换成返回 `returncode=2` 的假进程，断言 `_rg_grep` 返回
    `None`；`pytest tests/test_tools_search.py`。

- [x] **2. 压缩上下文时被打断，最近的消息从重放里消失**（Must，窄窗口数据丢失）✅
  - 位置：`zenagent/app/compact.py` 的 `compact`、`zenagent/agent/session.py` 的 `Session.load`。
  - 现象：`compact` 先写 `compaction` 边界，再写总结，最后把尾部逐条重写。进程在「边界之后、尾部写完之前」
    被杀，重放就只看到「总结 + 已写入的那几条」；其余消息还在文件里但永远不再进上下文。实测（边界 + 总结 +
    3 条尾部只写 1 条）重放结果是 `['[summary]', 'user 3']`。
  - 修法：`compaction` 记录本来就存了 `kept`。在 `zenagent/app/records.py` 的 `open_session` 里做一次事后
    校验：若最后生效的 `compaction.kept` 大于「边界后消息数 − 1」，就退回不带 boundary 的整段重放。
    约 10 行，内核不引入记录词汇。
  - 验收：新测试写出上述半截文件，断言 `open_session(...).load()` 拿到完整对话；`pytest tests/test_app_records.py`。

- [x] **3. `fetch` 没有字节上限**（Should，内存） 
  - 位置：`zenagent/tools/web/tools.py` 的 `_fetch`、`zenagent/tools/web/net.py` 的 `get`。
  - 现象：`net.get` 是普通请求，整个响应体先进内存，之后才截到 12k 字符。抓一个 GB 级文件（镜像、数据包）
    时，45 s 超时内能把几 GB 塞进内存；被系统杀掉时会话一起没。
  - 修法：走 `client.stream("GET", ...)`，读到约 1 MB 就停；后续 `readable_text` 与 `MAX_FETCH_CHARS` 不变。
    约 10 行。
  - 验收：用假 transport 返回超长 body，断言只读了上限内的字节、结果标记 `truncated`；`pytest tests/test_tools_web.py`。

- [x] **4. `sudo reboot` / `sudo shutdown` 绕过灾难命令检查**（Should，安全）✅
  - 位置：`zenagent/app/permissions.py` 的 `dangerous_command_reason`。
  - 现象：`normalized.split()[0].removeprefix("sudo ")` 里的 `removeprefix` 是空操作（首词不含空格），命令以
    `sudo` 开头时首词是 `"sudo"`，永远匹配不到 `_DISRUPTIVE_COMMANDS`。实测 `"reboot"` → 拒绝，`"sudo reboot"`
    → `None`；`auto` 模式下就直接执行了。`rm` 那一段已经正确处理了 sudo，说明本意如此。
  - 修法：取首词前先剥掉开头的 `sudo` / `doas` / `env`。约 3 行。
  - 验收：`tests/test_app_permissions.py` 加参数化用例（带 sudo 的关机命令必须被 refuse）。

- [x] **5. 没有 ripgrep 时，`grep` 兜底把应用卡住**（Should，负载）
  - 位置：`zenagent/tools/search.py` 的 `_python_grep`、`_grep`。
  - 现象：兜底是同步函数，直接在事件循环上跑；不跳 `.git`、不读 `.gitignore`、整文件读进内存、也不检查
    `abort`。macOS 默认没有 rg，所以这是常见路径：在有 `.venv` / `node_modules` 的仓库里搜一次，界面整段
    冻结，Ctrl+C 停不下来。
  - 修法：`asyncio.to_thread` 执行；`os.walk` 时在 `dirnames[:]` 里剪掉 `.git` 与根 `.gitignore` 命中项；
    每文件前看一次 `abort`。约 15 行。
  - 验收：新测试断言兜底不进入 `.git`、`abort` 后提前返回；`pytest tests/test_tools_search.py`。

- [x] **6. 写文件是阻塞调用（读已经在后台线程了）**（Should，速度）
  - 位置：`zenagent/tools/fs.py` 的 `_write_file`、`_edit_file`。
  - 现象：`_read_file` 用 `asyncio.to_thread`；`write_file` / `edit_file` 的 `read_bytes` / `write_bytes` 仍在
    事件循环上。大文件或慢盘（网络挂载、U 盘）会把流式输出和界面一起卡住。
  - 修法：三处加 `await asyncio.to_thread(...)`，与 `_read_file` 一致。
  - 验收：现有 fs 测试全绿即可（行为不变，只改执行位置）。

- [x] **7. 读后写保护是全进程的，不是按会话**（Should，正确性）
  - 位置：`zenagent/tools/read_state.py` 的 `_FINGERPRINTS`。
  - 现象：桌面宿主一个进程跑多个会话；会话 A 读过 `app.py`，会话 B（从没读过）能直接覆盖它。
    「只能改自己看过的字节」跨会话不成立。
  - 修法：`Agent._drive` 用 contextvar 绑定"当前 run"，工具任务继承它；`read_state` 以
    `(run id, path)` 为键。内核知道 run、工具看不到 run，所以需要一个内核自有的身份（新增
    `zenagent/agent/active_run.py`，约 40 行；刻意不叫 `run_scope`，那个名字已经被 run ledger 的
    `runtime.run_scope` 占用）。
  - 验收：`tests/test_tools_fs.py` 的两会话用例 + `tests/test_agent_class.py` 的穿透用例（真实 loop 里工具
    确实看到 session id）。

- [x] **8. 截断提示里的字节数是写死的**（Nice，误导）
  - 位置：`zenagent/agent/result_budget.py` 的 `_truncate_bytes`。
  - 现象：提示固定写「kept the first 20000 and last 12000」，用的是模块常量而非 `head_bytes` / `tail_bytes`。
    把 `[limits.agent].max_result_bytes` 调成 8000，实际只留约 4 KB，提示仍说 20000/12000（已实测）。
  - 修法：f-string 改用参数，两个词。
  - 验收：`max_bytes=8000` 的用例中断言提示里的数字与实际长度一致；`pytest tests/test_result_budget.py`。

- [x] **9. `glob` 先走进 node_modules / .venv 再过滤**（Nice，速度）
  - 位置：`zenagent/tools/search.py` 的 `_glob`。
  - 现象：`rglob` 遍历全部路径后才按 `.gitignore`、隐藏目录过滤，且同步跑在事件循环上。本仓库 `**/*.py`
    实测 0.58 s、走过 9.1 万条路径；真有大 `node_modules` 的仓库是好几秒。
  - 修法：换 `os.walk`，在 `dirnames[:]` 里先剪枝，再放进 `asyncio.to_thread`。
  - 验收：断言 `**/*` 不访问 `.venv` / `node_modules`（monkeypatch 计数或检查返回路径集合）。

- [x] **10. 两套审批实现，其中一套只有测试在走**（Nice，精简）
  - 位置：`zenagent/app/permissions.py` 的 `PermissionGate._ask`（与 `check` 的交互分支）vs `PermissionBroker`。
  - 现象：生产只构造 `interactive=False` 的 gate（`zenagent/app/bootstrap.py` 的 `build_broker_for`），所有
    确认都走 broker；`PermissionGate(interactive=True)` 只出现在测试里。两套 grant 集合
    （`_always_allowed` / `_risk_grants` 对 `_allowed_targets` / `_risk_targets`）对 "always" 的记录方式已经不一样。
  - 修法：交互式 gate 自己持有一个包住自己的 broker，并把终端答案读取器装成它的 confirm 回调；
    `check()` 直接委托。删掉 gate 的 `_ask`、两套 grant 集合和一个已无人读的 `interactive` 属性。
    净变化约 −2 行，但重复实现只剩一套（提示文案、grant 记忆都只有一份）。
  - 验收：`pytest tests/test_permissions.py tests/test_app_permissions.py`，行为断言不改（原有交互用例现在
    走的正是生产路径）。

- [x] **11. 崩溃日志是 0644，且包含命令行参数**（Nice，隐私）
  - 位置：`zenagent/crash.py` 的 `write_crash_log`。
  - 现象：`argv` 原样写入，而 `zen -p "<提示词>"` 的提示词里常有用户粘贴的密钥或内网地址；文件按默认权限
    创建，同机其他用户可读（旁边的 `~/.zenagent/settings.json` 刻意是 0600）。
  - 修法：写完 `os.chmod(path, 0o600)`，一行。
  - 验收：断言文件 mode 为 0600（非 Windows 跳过）。

---

## 不修 / 已知前提

- **没有 OS 级沙箱**：README 已写明。第 3 条（`fetch`）与任何「把网页内容读进上下文」的路径合在一起，
  提示注入仍然能把数据带出去。这是设计前提，不是本次修的单。
- **不放宽依赖**：本轮不改 `pyproject.toml`。ripgrep 不是 Python 包，是 `shutil.which("rg")` 找的
  **可选外部程序**（同 `gh`、`git`、LSP server）；没有它就走第 5 条的 Python 兜底。
- **没读的部分**：`desktop/`（TS/Rust）、`cli/tui` 的 widgets/screens、`zenagent/i18n` 词表、
  `zenagent/mcp/manager.py`、插件安装管线、`docs/`。桌面端三套测试（pnpm / Playwright / cargo）没跑。

## 收尾闸门

逐条修完之后跑仓库唯一闸门 `bash scripts/check.sh`（sync + ruff + mypy + 架构预算 + wire 类型 + 测试）；
动了 `desktop/` 才需要额外跑桌面端那套。

---

## 落点

| 条目 | 提交 |
|---|---|
| 0, 1 | `a4a3a12a` fix(grep): a pattern ripgrep rejects is not "no matches"（含 schema 描述） |
| 2 | `8881664c` fix(compact): an interrupted tail write no longer hides recent turns |
| 3 | `2ae79cfc` fix(fetch): stop reading at a byte cap instead of buffering the whole page |
| 4 | `23595763` fix(permissions): `sudo reboot` is the same catastrophe as `reboot` |
| 5, 9 | `dfb9519d` perf(search): one pruned walker for glob and for the rg-less grep |
| 6 | `db44f372` perf(fs): write and edit off the event loop, like read already was |
| 7 | `1f6433e8` fix(tools): scope read-before-write state to the agent run；模块改名为 `active_run` 见 `2e654e11` |
| 8 | `04fc26cf` fix(result-budget): the truncation notice names the bytes it kept |
| 10 | `ba44764b` refactor(permissions): one approval implementation, not two |
| 11 | `af550878` fix(crash): keep the crash log private |
