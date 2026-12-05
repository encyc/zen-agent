# Phase 1 Design Spec: OS Execution Sandbox & Worktree Isolation Seam

> **Status:** Draft for review (post Phase 0)  
> **Scope:** `zenagent/tools/sandbox.py`, `zenagent/tools/shell.py`, `zenagent/tools/bash.py`, `zenagent/tools/jobs.py`, `zenagent/app/goal_verifier.py`, `zenagent/app/permissions.py`, `zenagent/settings.py`  
> **Design Goal:** Provide a thin, zero-dependency, kernel-enforced OS execution sandbox for `bash` / background `jobs` / `CheckVerifier` that closes host-write and credential-read escapes in `auto` mode without breaking everyday developer workflows (`git`, `uv`, `pytest`, `pnpm`, `cargo`).

---

## 1. Threat Model & Modes

Application-level static checks (`zenagent/app/safety.py` + `permissions.py`) already protect file tools (`read_file`, `write_file`, `edit_file`), but cannot reliably parse shell commands (`bash`, `CheckVerifier`). Phase 0 closed sensitive environment-variable leakage (`command_env()`); Phase 1 adds OS-enforced filesystem containment.

### Three explicit modes (`sandbox.mode`)

| Mode | Write Policy | Read Policy | Network | Intended Use |
|---|---|---|---|---|
| `off` | Unrestricted (still scrubs `command_env()`) | Unrestricted | Allow | Windows fallback, explicit opt-out, or single-run escape hatch |
| `workspace-write` | **Allowlist only**: `workspace_root` (resolved), `TMPDIR`/sandbox tmp, Git common dir (when inside a linked worktree), configured toolchain caches | **Default allow + Credential denylist** (reusing `safety.py`: `~/.ssh`, `~/.aws`, `~/.azure`, `~/.kube`, `~/.config/gcloud`, `~/.zenagent` minus authored subdirs, `.netrc`, `.npmrc`, `.pypirc`, `.git-credentials`, `.docker/config.json`) | Configurable (`allow_network: bool`, default `true` in 1A) | Default coding sessions, `auto` mode, background jobs, `CheckVerifier` |
| `read-only` | Deny all except `/dev/null` and dedicated sandbox temp dir | Same credential denylist | `false` by default | Plan mode, read-only subagents, untrusted repo exploration |

### Fail-Closed Rule
- If the user explicitly selects `workspace-write` or `read-only` on a host where no backend is available (e.g., Linux without `bwrap`, or Windows before AppContainer/Docker support), **never silently run unsandboxed**: return a clear structured `ShellError` / tool error explaining how to install `bwrap` or explicitly switch to `sandbox.mode = "off"`.
- During initial rollout (Milestone 1A), default config ships as `sandbox.mode = "off"` (opt-in) or `"auto"` (enable on macOS/Linux when available, surface exact active backend in `status` frame), then flip to `"workspace-write"` default after soak-testing on real repos and `evals`.

---

## 2. Minimal Architecture & Code Seam

Zero new third-party dependencies. All OS wrapping lives in one leaf module `zenagent/tools/sandbox.py` (~250–300 LOC):

```python
@dataclass(frozen=True)
class SandboxPolicy:
    mode: Literal["off", "read-only", "workspace-write"]
    workspace: Path
    writable_roots: tuple[Path, ...] = ()
    denied_read_paths: tuple[Path, ...] = ()
    allow_network: bool = True

class SandboxBackend(Protocol):
    name: str  # "seatbelt" | "bwrap" | "none"
    def is_available(self) -> bool: ...
    def wrap(
        self,
        executable: str,
        argv: list[str],
        *,
        policy: SandboxPolicy,
    ) -> tuple[str, list[str]]: ...
```

### Single Integration Point
In `zenagent/tools/shell.py::spawn_shell_process()`:
```python
executable, argv = resolve_shell(command)
if policy is not None and policy.mode != "off":
    backend = resolve_sandbox_backend(policy)
    executable, argv = backend.wrap(executable, argv, policy=policy)
```
Because foreground `bash`, background `jobs`, and (after unifying onto `spawn_shell_process`) `CheckVerifier` all flow through this single function, the agent loop, RPC protocol, and tool schemas remain untouched.

---

## 3. Platform Backends & Engineering Pitfalls

### 3.1 macOS: `SeatbeltBackend` (`/usr/bin/sandbox-exec`)
Wraps command as:
```text
/usr/bin/sandbox-exec -p <sbpl_profile> -- <executable> <argv...>
```

**Critical SBPL invariants (must be pinned by tests):**
1. **Resolve symlinks first**: macOS maps `/tmp -> /private/tmp`, `/var -> /private/var`, `/etc -> /private/etc`. Every path embedded in SBPL must pass `Path.resolve()` and escape `\` and `"`.
2. **Last-match wins ordering**:
   ```scheme
   (version 1)
   (allow default)
   (deny file-write*)
   (allow file-write* (literal "/dev/null"))
   (allow file-write* (subpath "<resolved-workspace>"))
   (allow file-write* (subpath "<resolved-tmpdir>"))
   ;; Additional writable_roots (e.g., worktree git common dir, caches)
   ;; Denies MUST come LAST so even workspace=$HOME cannot reopen credentials:
   (deny file-write* (subpath "<resolved-protected-dir>"))
   (deny file-read-data (subpath "<resolved-protected-dir>"))
   (deny file-read-data (literal "<resolved-protected-file>"))
   ;; Optional network deny when policy.allow_network is False:
   (deny network-outbound)
   ```
3. **Use `file-read-data`, NOT `file-read*`**: blocking `file-read-metadata` (`stat`/`lstat`) breaks `ls ~`, Python site discovery, and Git directory traversal.
4. **Authored `~/.zenagent` carve-out**: keep `~/.zenagent/{skills,commands,agents,themes}` readable (matching `safety.py::_READABLE_ZENAGENT_SUBDIRS`) while denying `file-read-data` on `~/.zenagent` machine state/secrets and denying all `file-write*` under `~/.zenagent`.

### 3.2 Linux: `BubblewrapBackend` (`bwrap`)
Wraps command as:
```text
bwrap --die-with-parent --ro-bind / / --dev /dev --proc /proc \
      --bind <workspace> <workspace> \
      --bind <tmpdir> <tmpdir> \
      [--tmpfs <protected-dir> ...] \
      [--ro-bind /dev/null <protected-file> ...] \
      [--unshare-net] \
      -- <executable> <argv...>
```
- Only mount `--tmpfs` / `/dev/null` overlays for protected paths that actually exist on disk (so `bwrap` never fails on missing `~/.kube`).
- Detect `bwrap` via `shutil.which("bwrap")` plus a cached probe `bwrap --ro-bind / / -- true` (since some unprivileged containers disable user namespaces).

### 3.3 Git Worktree Seam (Milestone 1B Synergy)
When a session or subagent runs inside a linked Git worktree (`.git` is a file containing `gitdir: /path/to/main/.git/worktrees/<name>`):
- Resolve the linked `gitdir` and its parent `commondir` (`.git` of the main repo) and include the worktree's own `gitdir` (and minimal refs/objects/logs paths needed for `git add`/`git commit`) in `policy.writable_roots`.
- This lets parallel write-enabled subagents run in isolated worktrees under the exact same `SandboxPolicy` without cross-contaminating working trees.

---

## 4. Escape Hatch & Observation Contract

When a sandboxed command exits non-zero and stderr contains OS denial markers (`Operation not permitted` / `Permission denied` / `Read-only file system`):
1. Annotate `ToolResultAgent.details["sandbox_denied"] = True` and `error_kind = "sandbox_denied"`.
2. Append a clear recovery hint to tool output naming the active sandbox mode (`workspace-write` / `read-only`) so the model stops retrying the same blocked write.
3. Optional single-shot escalation: `bash` accepts an explicit `unsandboxed: true` boolean argument that **always forces interactive user approval** (never auto-approved even in `auto` mode), allowing legitimate host operations (`brew install`, `docker build`) with explicit human consent.

---

## 5. Real Kernel Verification Gate (No Mock-Only Proofs)

Add `tests/test_sandbox.py` running real OS subprocesses (skipped cleanly only when the host lacks `sandbox-exec` / `bwrap`):
1. **Workspace write succeeds**: `touch <workspace>/ok.txt` exits 0 and creates file.
2. **Outside write blocked**: `touch <outside_tmp>/escape.txt` exits non-zero and file does **not** exist.
3. **Credential read blocked**: with a synthetic `HOME` containing `.ssh/id_rsa` holding sentinel `SENTINEL_SSH_KEY`, `cat ~/.ssh/id_rsa` exits non-zero and stdout/stderr does not contain `SENTINEL_SSH_KEY`.
4. **Symlink escape blocked**: symlink inside workspace pointing to `<outside_tmp>/target.txt` cannot be written through.
5. **Read-only mode blocks workspace writes**: `mode="read-only"` rejects `touch <workspace>/nope.txt`.
6. **Normal dev toolchain works**: `python3 -c "print(42)"`, `git status`, `git diff` succeed inside `workspace-write`.
7. **Fail-closed check**: when backend is unavailable and `mode="workspace-write"`, `spawn_shell_process` raises `ShellError` instead of running unsandboxed.
8. **Worktree git commit works**: inside a real `git worktree add` directory, `git add` + `git commit` succeed while writes outside the worktree still fail.

---

## 6. Phased Delivery Plan

- **Milestone 1A (~3 days)**: `zenagent/tools/sandbox.py` (`SandboxPolicy`, `SeatbeltBackend`, `BubblewrapBackend`) + `spawn_shell_process` & `CheckVerifier` wiring + `tests/test_sandbox.py` real kernel tests + `sandbox.mode` setting + `status` surface visibility.
- **Milestone 1B (~3–4 days)**: `unsandboxed: true` approval-gated escape hatch + `app/workspace.py` / `subagents_runtime.py` Git Worktree isolated execution feeding `writable_roots` into `SandboxPolicy`.
