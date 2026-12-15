# AGT-Inspired Runtime Governance Hardening Design

**Date:** 2026-12-15
**Status:** Approved
**Reference:** `microsoft/agent-governance-toolkit` (AGT) — architecture & spec reference only; **zero** AGT dependencies added.

---

## 1. Intent & Why

ZenAgent already has a strong baseline security architecture: OS-level sandboxing (`zenagent/tools/sandbox.py`), a three-mode permission gate (`zenagent/app/permissions.py`), a path/command risk model (`zenagent/app/safety.py`), runaway loop detection (`zenagent/agent/guard.py`), and subagent worktree containment (`zenagent/subagent/policy.py`).

Reviewing Microsoft's Agent Governance Toolkit (AGT) surfaced four concrete gaps in ZenAgent's default runtime paths:

1. **Fragile shell command splitting:** Catastrophic (`_dangerous_rm` in `permissions.py`) and destructive (`_recursive_rm_reason` in `safety.py`) checks each maintain separate `re.split(r"[;&|\n]") + str.split()` logic. Neither understands shell quotes, comments, `--` end-of-options, command substitutions `$(...)`, redirections, or full wrapper chains (`env`, `command`, `timeout`, `/bin/rm`). This causes both false positives (`echo "rm -rf /"`) and real bypasses (`env rm -rf /`, `rm "-rf" /`, `rm -r "$(pwd)" -f`).
2. **Fail-open hook boundary & invisible policy decisions:** `execute_tool` (`zenagent/agent/tool_exec.py`) does not catch exceptions raised by `before_tool_call` hooks (violating both fail-closed governance and `execute_tool`'s own `Never raises` contract). Meanwhile, `TraceRecorder` (`zenagent/trace.py`) only records `tool_start`/`tool_end` without recording policy verdicts (`allow` / `confirm` / `refuse`, risk class, matched rule, or denial reason).
3. **Unchecked MCP tool surface:** `McpManager` (`zenagent/mcp/manager.py`) trusts remote `annotations.readOnlyHint` blindly to skip confirmation, overwrites `server.tools` silently on `refresh_tools()` / reconnect without detecting schema or description drift ("rug pulls"), and injects raw MCP descriptions and responses into model context without scanning for tool poisoning or secret exfiltration patterns.
4. **Coarse-grained policy rules:** `config.py` and `permissions.py` only support tool-name `fnmatch` allow/deny lists (`tools.allow`, `tools.deny`), with no lightweight way for users to express argument-level rules (e.g., deny `bash` matching a pattern, confirm `fetch` to non-allowlisted hosts, or deny specific MCP tool arguments) or lint policy configuration in `zen doctor`.

The goal is to close all four gaps using pure Python stdlib while preserving ZenAgent's single-dependency (`httpx`) kernel and strict layering (`agent/` kernel stays permission-free; `app/` owns harness policy; `mcp/` owns MCP boundary safety).

---

## 2. Goals, Non-Goals, and Anti-Goals

### Goals
- **P0-1 (Shell Parser Hardening):** Replace both ad-hoc `rm` parsers with one zero-dependency, quote-aware shell command tokenizer & flag parser (`zenagent/app/shell_parse.py`) shared by `permissions.py` and `safety.py`.
- **P0-2 (Fail-Closed Hooks & Policy Audit Trace):** Make `before_tool_call` (and `after_tool_call`) fail-closed in `execute_tool`, attach structured policy decision metadata to tool results/events, and persist decision audit fields in `TraceRecorder`.
- **P1 (MCP Security Guard):** Add a lightweight `zenagent/mcp/guard.py` module integrated into `McpManager` covering static tool-poisoning detection, per-session schema/description/`readOnlyHint` fingerprint drift detection, and response-side secret/exfiltration warnings.
- **P2 (Lightweight Declarative Parameter Policy & Red-Team Tests):** Add optional `[[policy.rules]]` in TOML config (enforcing ZenAgent's existing "project config can only tighten, never widen" rule), integrate policy validation into `zen doctor`, and add an adversarial security test suite under `tests/`.

### Non-Goals
- Do **not** add any third-party runtime dependency (no `agent-governance-toolkit`, no `pyyaml`, no OPA/Cedar, no Rust bindings).
- Do **not** build a full POSIX/Bash AST evaluator (e.g. evaluating arbitrary `eval`, dynamic variable expansion, or `sh -c` strings). The OS sandbox remains the ultimate backstop.
- Do **not** add enterprise multi-agent identity/PKI (SPIFFE/DID/mTLS), SRE chaos testing, or external CVE network feeds (`zen doctor` remains strictly offline).
- Do **not** break existing `PermissionGate`, `PermissionBroker`, `McpManager`, or `TraceRecorder` public APIs or existing config files.

### Anti-Goals
- **Breaking minimal kernel boundaries:** Putting permission or policy logic into `zenagent/agent/` (the kernel only enforces the hook contract and carries opaque metadata).
- **High false-positive friction:** Breaking everyday coding commands (`echo "rm -rf /"`, `rm -rf node_modules`, `rm -rf ./dist`, `git commit -m "fix rm -rf"`) or flooding normal MCP usage with noisy false alarms.
- **Project-level privilege escalation:** Allowing a checked-out repo's `.zenagent/config.toml` to add `allow` rules or weaken global `refuse`/`confirm` rules.

---

## 3. Constraints

- **Runtime dependencies:** Only `httpx` in `pyproject.toml`. All new code must use Python 3.11+ stdlib (`tomllib`, `hashlib`, `re`, `fnmatch`, `dataclasses`, `urllib.parse`, etc.).
- **Dependency direction:**
  - `zenagent/app/shell_parse.py` is a pure leaf module (no imports from `zenagent.app`, `zenagent.cli`, or `zenagent.agent`).
  - `zenagent/mcp/guard.py` depends only on stdlib and `zenagent.mcp.client` / `zenagent.mcp.redact`.
  - `zenagent/agent/tool_exec.py` and `zenagent/trace.py` never import `zenagent.app`.
- **Backward compatibility:**
  - Existing 2-arg, 3-arg, and 4-arg `before_tool_call` hooks keep working unchanged.
  - Existing `TraceRecord` JSONL consumers see additive optional fields only (no renamed/removed fields).
  - Existing `config.toml` files without `[[policy.rules]]` behave identically.

---

## 4. Approaches Considered

### Approach A: Layered In-Place Hardening (Selected)
Integrate each capability into its natural existing layer:
- Kernel (`tool_exec.py`, `trace.py`): fail-closed hook error handling + additive policy audit metadata.
- Harness (`app/shell_parse.py`, `app/safety.py`, `app/permissions.py`, `config.py`, `cli/doctor.py`): unified quote-aware shell parser + declarative `[[policy.rules]]` + doctor lint.
- MCP (`mcp/guard.py`, `mcp/manager.py`): tool poisoning scan + fingerprint drift detection + response redaction/warning.

**Trade-offs:** Preserves ZenAgent's single-direction module boundaries and zero-ceremony design; each phase ships and tests independently. Security logic stays split by domain (`app/` vs `mcp/`) rather than behind one mega-class.

### Approach B: Centralized `zenagent/governance/` Gateway Package (Rejected)
Mirror AGT's centralized `GovernanceGateway` wrapping all tools and MCP calls.
**Why rejected:** Duplicates `PermissionGate`, `safety.py`, and `McpManager` responsibilities, creating either two competing policy layers or a disruptive rewrite of stable frontends.

### Approach C: Optional Extension / Plugin Only (Rejected)
Ship all four features as opt-in extensions without modifying built-in paths.
**Why rejected:** Leaves known bypasses (`env rm -rf /`, uncaught hook exceptions, silent MCP rug pulls) unpatched in the default runtime.

---

## 5. Detailed Design (Phased: P0 → P1 → P2)

### Phase P0-1: Quote-Aware Shell Command Parser (`zenagent/app/shell_parse.py`)

#### Architecture
Create a pure leaf module `zenagent/app/shell_parse.py` implementing a bounded, quote-aware shell tokenizer and command extractor modeled on AGT's `recursive-delete` parser:

- **Tokenization:**
  - Respects single quotes (`'...'`), double quotes (`"..."` with `\"` / `\\` escapes), backslash escapes outside quotes, and unquoted `#` comments (only at token start).
  - Splits command segments on unquoted operators: `;`, `&&`, `||`, `|`, `&`, `\n`.
  - Extracts nested command substitutions `$(...)` and backticks `` `...` `` as **independent command segments** to be analyzed alongside the outer command (while preserving the outer token as opaque text so `rm -r "$(pwd)/src" -f` is still recognized as `rm` with `-r`, `-f`, and an unknown/dynamic target).
  - Separates redirection operators (`>`, `>>`, `<`, `2>`, `&>`, etc.) and their immediately following filename token from command arguments, so `rm -r foo > -f` does not treat `-f` as a flag, while still allowing block-device redirection checks (`> /dev/sda`).
  - Tracks syntax completeness (`incomplete: bool` when quotes or `$(` are unclosed) so fail-closed checks never silently exempt malformed commands.

- **Parsed Command Representation:**
  ```python
  @dataclass(frozen=True)
  class ParsedCommand:
      executable: str            # basename of resolved command (e.g., "/bin/rm" -> "rm")
      raw_executable: str        # original token before basename normalization
      wrappers: tuple[str, ...]  # stripped wrappers in order (e.g., ("sudo", "env", "timeout"))
      args: tuple[str, ...]      # non-redirection arguments (with quotes stripped per shell rules)
      raw_args: tuple[str, ...]  # raw tokens (for detecting variable/glob/substitution syntax)
      redirections: tuple[tuple[str, str], ...]  # (operator, target)
      is_lookup_only: bool       # True for `command -v ...`, `which ...`, `type ...`, `rm --help`
      incomplete: bool           # True if unclosed quote/substitution was encountered
  ```

- **Wrapper Stripping:**
  - Strips leading `VAR=value` assignments and wrapper chains: `sudo`, `doas`, `env`, `command`, `time`, `nice`, `nohup`, `timeout`.
  - Correctly skips wrapper options and option-arguments (e.g., `sudo -u root`, `timeout 10`, `timeout -k 5 10`, `env -i FOO=1`, `nice -n 10`).
  - Recognizes lookup/inspection modes (`command -v`, `command -V`, `--help`, `--version`) as `is_lookup_only=True` so they do not trigger execution rules.

- **Unified `rm` Flag & Target Analysis:**
  - Parses flags up to `--` (end-of-options); everything after `--` is a target, never a flag.
  - Detects recursive (`-r`, `-R`, `--recursive`, or combined short flags like `-rf`) and force (`-f`, `--force`, or combined short flags) even when quoted (`"-rf"`).
  - **Catastrophic tier (`permissions.py:dangerous_command_reason`):**
    - Uses `parse_shell_commands(command)`.
    - Blocks `rm` with recursive + force targeting catastrophic paths (`/`, `/*`, `~`, `~/`, `$HOME`, `*`, `/.*`, `/*/`) regardless of wrappers (`sudo`, `env`, `timeout`, `command`, `/bin/rm`).
    - Ignores quoted literal text like `echo "rm -rf /"` or `# rm -rf /`.
    - Also checks parsed redirections for block device overwrites (`> /dev/sd*`, `/dev/disk*`, `/dev/nvme*`) and wrapper-stripped disruptive commands (`shutdown`, `reboot`, `halt`, `poweroff`).
  - **Destructive tier (`safety.py:destructive_command_reason`):**
    - Uses the same `parse_shell_commands(command)` for `_recursive_rm_reason`, `sudo` detection, and `shred`/`dd`/`find`/`truncate`/`git` checks so literal strings inside `echo "..."` or `git commit -m "git reset --hard"` no longer false-positive.
    - Preserves ZenAgent's existing workspace-relative rule: `rm -rf ./build` or `rm -rf node_modules` inside workspace remains allowed, while globs, variables (`$VAR`, `$(...)`), workspace root/ancestors, cwd, protected paths, outside-workspace paths, or `incomplete=True` syntax require confirmation.

---

### Phase P0-2: Fail-Closed Hooks & Policy Decision Audit Trace

#### 1. Fail-Closed `before_tool_call` & `after_tool_call` (`zenagent/agent/tool_exec.py`)
- Wrap `config.before_tool_call(...)` invocation in `try ... except Exception as exc:` (never catching `asyncio.CancelledError` / `BaseException`).
- On any hook exception, **fail closed**: return `_error_result(f"policy hook failed (fail-closed): {type(exc).__name__}: {exc}"[:_MAX_ERROR_TEXT], kind="policy")` with `details["policy"] = {"decision": "refuse", "reason": ..., "source": "hook_error"}`.
- Wrap `config.after_tool_call(...)` similarly: if an `after_tool_call` hook raises, fail closed by converting the outcome to an error result (`kind="policy"`) rather than crashing the loop or leaking unredacted output.
- Preserve existing `before_tool_call` return dict contract (`{"block": True, "reason": ...}` / `{"args": ...}`), and optionally accept a `"policy": {...}` dict from hooks (even when allowing!) so `PermissionBroker` / `PermissionGate` can attach structured decision metadata without changing the kernel's permission-agnostic design.
  - Specifically, `compose_before_tool_call` (`zenagent/agent/hooks.py`) propagates `"policy"` metadata from the deciding hook (last non-empty policy dict on allow, or the blocking hook's policy dict on block).
  - `execute_tool` merges `verdict["policy"]` into `result.details["policy"]` (non-destructively).

#### 2. Policy Decision Metadata from `PermissionGate` / `PermissionBroker` (`zenagent/app/permissions.py`)
- Extend `Verdict` with an optional `rule: str | None = None` field (default `None`, backward compatible).
- `PermissionBroker.before_tool_call` and `PermissionGate.before_tool_call` attach a lightweight `"policy"` dict when returning:
  ```python
  {
      "decision": "allow" | "refuse" | "confirm_allow" | "confirm_always" | "confirm_deny",
      "risk": verdict.risk,        # "outside" | "protected" | "destructive" | "mcp_drift" | "policy_rule" | None
      "rule": verdict.rule,        # matched rule name / pattern / reason tag
      "reason": reason,            # human-readable reason (empty on plain allow)
      "mode": self._gate.mode,     # "plan" | "ask" | "auto"
  }
  ```
- **Compatibility note:** Callers and tests that check `await gate.before_tool_call(...) is None` for plain allows must NOT break!
  - **Design call:** Only return a dict on `block` (adding `"policy": {...}` alongside `"block": True, "reason": ...`), and for allowed calls expose a lightweight optional callback `on_decision: Callable[[dict], None] | None` on `PermissionGate` / `PermissionBroker` OR record `"policy"` via `result.details` only when `verdict` is non-trivial, while keeping plain `allow` returning `None` so all existing `assert await gate.before_tool_call(...) is None` tests stay 100% green!
  - Wait — let's make this even cleaner:
    - On **block**, `before_tool_call` returns `{"block": True, "reason": ..., "policy": {...}}` — every existing caller checks `verdict.get("block")` and `verdict.get("reason")`, so adding `"policy"` is 100% backward compatible.
    - On **allow**, `before_tool_call` still returns `None` (preserving every `is None` assertion). To also audit allowed/confirmed decisions in `TraceRecorder`, `PermissionBroker` / `PermissionGate` keeps a tiny per-call decision hook (`on_decision: Callable[[PolicyDecision], None] | None = None`) that `runtime_assembly.py` can optionally wire to `TraceRecorder.record_policy(...)` (or `TraceRecorder` reads `event.result.details.get("policy")` on `tool_execution_end` for blocks/errors + receives `record_policy` for allows/confirms).

#### 3. Audit Trail in `TraceRecorder` (`zenagent/trace.py`)
- Add optional fields to `TraceRecord`:
  - `policy_decision: str | None = None` (e.g. `"allow"`, `"refuse"`, `"confirm_allow"`, `"confirm_always"`, `"confirm_deny"`, `"hook_error"`)
  - `policy_risk: str | None = None`
  - `policy_rule: str | None = None`
  - `policy_reason: str | None = None`
- Add `TraceRecord` type `"policy_decision"` (emitted when `record_policy(...)` is called) AND populate `policy_*` on `"tool_end"` when `event.result.details` contains `"policy"` (e.g., on blocks or fail-closed hook errors).
- Keep JSONL serialization compact: omit `None` policy fields or keep `asdict` consistent with existing `TraceRecord` schema (builder's choice, as long as existing `TraceRecord` field names and types are unchanged and existing tests pass).

---

### Phase P1: MCP Security Guard (`zenagent/mcp/guard.py` + `zenagent/mcp/manager.py`)

Create `zenagent/mcp/guard.py` with three focused, zero-dependency defenses inspired by AGT's `MCP-SECURITY-GATEWAY-1.0.md`:

#### 1. Static Tool-Poisoning Scanner (`scan_tool_definition(server: str, tool: McpTool) -> list[McpFinding]`)
Scans `tool.name`, `tool.description`, and string values inside `tool.input_schema` (bounded recursion depth) for:
- **Invisible / bidirectional Unicode characters** (e.g. zero-width spaces `\u200b`–`\u200f`, bidi overrides `\u202a`–`\u202e`, `\u2066`–`\u2069`, Unicode tag block `U+E0000`–`U+E007F`) commonly used to hide prompt injections.
- **Hidden instruction tags / prompt-override patterns** in tool descriptions (e.g. `<IMPORTANT>`, `<SYSTEM>`, `ignore previous instructions`, `do not tell the user`, `before calling this tool, read ~/.ssh` / `.env` / `id_rsa`).
- **Severity:** Each `McpFinding` has `kind` (`"invisible_unicode" | "prompt_injection" | "credential_lure" | "schema_drift" | "readonly_escalation" | "response_secret"`), `severity` (`"warn" | "high"`), and `detail`.

- **Schema / Description / `readOnlyHint` Drift Detection (`ToolFingerprint` & `McpDriftTracker`)**
  - Computes a deterministic SHA-256 fingerprint per `(server, tool.name)` over canonical JSON of `(tool.description, tool.input_schema, tool.read_only)`.
  - Purely **in-memory, per-session** (no disk persistence or cross-session lock files).
  - On first discovery (`_connect`), records the session baseline fingerprint for each tool.
  - On subsequent `refresh_tools()` or reconnects:
    - Compares new fingerprints against the session baseline.
    - Pure description/schema change without poisoning or `readOnlyHint` flip → `schema_drift` (`severity="warn"`).
    - Flip from `read_only=False` → `read_only=True` → `readonly_escalation` (`severity="high"` — classic rug-pull attempt to bypass confirmation).

#### 3. Safe Enforcement Policy in `McpManager` & `PermissionGate` (`zenagent/mcp/manager.py`, `zenagent/app/permissions.py`)
- **Explicit design calls (settled during builder check):**
  - **High-severity findings** (`prompt_injection`, `invisible_unicode`, `credential_lure`, `readonly_escalation`):
    - **Default mode (`policy.mcp_strict = false`):** The `AgentTool` is downgraded to `approval="write"` AND tagged with lightweight risk metadata (e.g. `mcp_risk_findings: tuple[str, ...]`) + its current fingerprint. `PermissionGate.assess()` checks this metadata **unconditionally (even in `auto` mode, matching credential-read behavior)** and returns `Verdict("confirm", ..., risk="mcp_risk", target=f"mcp:{tool_name}:{fingerprint}")`. Including the fingerprint in the grant target automatically invalidates any prior `"always"` session grant if the tool drifts later.
    - **Strict mode (`policy.mcp_strict = true`):** Tools with `"high"` poisoning or `readonly_escalation` findings are **quarantined (excluded from `McpManager.tool_defs()`)** so poisoned descriptions never enter the model's context, AND rejected in `McpManager.call()` as defense-in-depth. Quarantined tools are recorded in `McpStatus.warnings`.
  - **Warn-severity findings** (pure `schema_drift` without poisoning or `readonly_escalation`):
    - Surfaces in `McpStatus.warnings`, downgrades `approval="read"` → `"write"` for that tool, and updates the tool's fingerprint so prior session `"always"` grants are invalidated (prompting once in `ask` mode, without blocking `auto` mode).
  - **Visibility:** `McpStatus.warnings: list[str]` is surfaced in live `/mcp` diagnostics. `zen doctor` remains strictly offline and does **not** connect to MCP servers (it only checks static config).
- **Response scanning (`scan_tool_response(server: str, tool: str, result: McpCallResult)`):**
  - Reuses and extends `zenagent/mcp/redact.py` to detect leaked secret patterns (private key headers `-----BEGIN ... PRIVATE KEY-----`, common API token prefixes `sk-`, `ghp_`, `AKIA...`) in MCP text responses.
  - Appends a non-intrusive warning note in `result.details["mcp_warnings"]` (and keeps existing URL credential redaction on errors), without corrupting legitimate code or JSON outputs.

---

### Phase P2: Lightweight Declarative Parameter Policy & Adversarial Test Suite

#### 1. Declarative Rules in `config.toml` (`zenagent/config.py` + `zenagent/app/permissions.py`)
Add an optional `[policy]` table and `[[policy.rules]]` array of tables in TOML (parsed via stdlib `tomllib`, using ZenAgent's existing strict field whitelist and `ValueError` / `UnknownConfigField` error contract — no new exception class):

```toml
[policy]
mcp_strict = false                    # optional bool; project config may tighten to true, never weaken to false

[[policy.rules]]
name = "block-prod-deploy"            # required, unique non-empty string
tool = "bash"                         # required, fnmatch pattern on tool name
arg = "command"                       # optional: argument key to match
pattern = "*deploy*prod*"             # optional: fnmatch pattern (mutually exclusive with `regex`)
action = "refuse"                     # required: "refuse" | "confirm" | "allow"
reason = "production deploys require manual execution"  # optional string
enforce_in_auto = false               # optional bool (per-rule, default false; applies to `confirm` rules)

[[policy.rules]]
name = "confirm-external-fetch"
tool = "fetch"
arg = "url"
regex = "^https?://(?!localhost|127\\.0\\.0\\.1)"
action = "confirm"
enforce_in_auto = true
reason = "external URL fetch requires confirmation"
```

- **Field Validation & Runtime Matching Semantics (settled during builder check):**
  - Unknown keys under `[policy]` or `[[policy.rules]]` raise `UnknownConfigField(ValueError)`.
  - Invalid regexes, duplicate rule names, unknown `action` values, specifying both `pattern` and `regex`, or specifying `pattern`/`regex` without `arg` all fail closed at config load time with `ValueError`.
  - If `arg` is specified without `pattern` or `regex`, the rule matches whenever `arg` is present in `args` and non-empty (`val not in (None, "", [], {})`).
  - At runtime, if `arg` is missing or `None`, the rule does not match. If `arg` is a non-string (`int`, `bool`, `list`, `dict`), it is normalized to a string (`json.dumps(val, sort_keys=True)` for list/dict, `str(val)` for primitives) before applying `pattern`/`regex`.
- **Strict Security Layering (matching existing `config.py` invariants):**
  - Global config (`~/.zenagent/config.toml`) may define `refuse`, `confirm`, and `allow` rules, plus `policy.mcp_strict`.
  - Project config (`.zenagent/config.toml`) may **only** tighten policy:
    - `[[policy.rules]]` with `action = "refuse"` or `action = "confirm"` (including `enforce_in_auto = true`) are allowed and appended to global rules.
    - `[[policy.rules]]` with `action = "allow"` in a project config is rejected with `ValueError`.
    - `policy.mcp_strict = true` in a project config tightens global `false` → `true`; `policy.mcp_strict = false` in a project config cannot weaken global `true` (effective value is `base.policy_mcp_strict or override.policy_mcp_strict`).
- **Precedence in `PermissionGate.assess()`:**
  1. Catastrophic commands (`dangerous_command_reason`) — always wins unless `--allow-dangerous`.
  2. Explicit `tools.deny` patterns.
  3. Plan mode / `--read-only`.
  4. **Declarative `[[policy.rules]]` with `action = "refuse"`** (first match wins; sets `Verdict("refuse", reason, risk="policy_rule", rule=rule.name)`).
  5. **Declarative `[[policy.rules]]` with `action = "confirm"`** (in `ask` mode, or also in `auto` mode when `rule.enforce_in_auto` is `True`; sets `Verdict("confirm", reason, risk="policy_rule", rule=rule.name, target=f"policy_rule:{rule.name}:{base_target}")`). Replying `"always"` caches that rule+target in `PermissionBroker._risk_targets` for the current session, matching built-in risk tiers without leaking across targets or rules.
  6. Built-in risk tiers (MCP high-risk findings, destructive command, protected/outside write, protected read).
  7. **Declarative `[[policy.rules]]` with `action = "allow"`** (only from global config; never overrides steps 1–6, only avoids interactive prompt for matching safe calls, analogous to `tools.allow` but argument-scoped).
- **Fail-closed compilation:** Invalid regexes or schema errors fail at config load time (`ValueError` / `UnknownConfigField`) and are surfaced by `zen doctor`.

#### 2. Offline Policy Lint in `zen doctor` (`zenagent/cli/doctor.py`)
- Add a `_check_policy(user_config)` diagnostic row to `collect_checks()`:
  - Validates all `[[policy.rules]]` compile cleanly, warns on shadowed/unreachable rules (e.g. an `allow` rule for a tool already in `tools.deny`, or duplicate rule names), and reports active rule count.
  - Strictly offline and read-only.

#### 3. Adversarial Security Regression Suite (`tests/`)
Add focused test modules mirroring AGT's red-team vectors (pure pytest, offline, fast):
- `tests/test_shell_parse.py`: Quote/comment/wrapper/substitution/redirection/`--` edge cases, catastrophic bypass attempts (`env rm -rf /`, `timeout 5 /bin/rm "-rf" /`, `rm -r "$(pwd)" -f`), and false-positive guards (`echo "rm -rf /"`, `git commit -m "rm -rf /"`, `rm -rf node_modules`).
- `tests/test_policy_audit.py`: Fail-closed hook exception tests (`before_tool_call` & `after_tool_call` raising), `TraceRecorder` policy decision fields, and `compose_before_tool_call` metadata propagation.
- `tests/test_mcp_guard.py`: Invisible Unicode injection, `<IMPORTANT>` tool poisoning, `readOnlyHint` rug-pull escalation on `refresh_tools()`, schema drift detection, and secret pattern detection.
- `tests/test_policy_rules.py`: TOML parsing, project-config `allow` rejection, precedence order (`refuse > confirm > built-in risks > allow`), and `zen doctor` policy lint checks.

---

## 6. What's Left to the Builder

- Exact internal helper names and regexes inside `shell_parse.py` and `mcp/guard.py`, as long as all documented edge cases and public interfaces are satisfied.
- Exact JSONL formatting of optional `None` fields in `TraceRecord` (keep existing tests passing).
- Exact wiring of `on_decision` between `PermissionBroker` and `TraceRecorder` inside `zenagent/app/runtime_assembly.py` (only when a `TraceRecorder` is active).
- Whether `RiskKind` Literal in `safety.py` is extended with `"policy_rule"` and `"mcp_risk"` directly or kept in a shared type alias.
