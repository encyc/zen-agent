"""OS-level execution sandbox wrappers for shell commands (Phase 1A).

Zero third-party dependencies and zero imports from ``zenagent.app`` or
``zenagent.cli`` (this is a pure leaf module under ``zenagent.tools``).

Two native backends are provided:

* :class:`SeatbeltBackend` (macOS): wraps commands with ``/usr/bin/sandbox-exec``
  and a generated SBPL profile using last-match-wins ordering (allow workspace
  writes, lock intermediate ancestor directories against rename escapes, deny
  protected credential reads/writes, and carve out verified read-only authored
  ``~/.zenagent`` subdirs).
* :class:`BubblewrapBackend` (Linux): wraps commands with ``bwrap`` using
  ``--unshare-pid --new-session``, a read-only root bind, explicit workspace
  binds, ``--dev /dev --proc /proc``, and ``--tmpfs`` / ``/dev/null`` overlays
  over existing protected credential paths.

Explicit sandbox modes (``workspace-write`` and ``read-only``) fail closed with
:class:`SandboxError` when no OS backend is available on the host.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Protocol

__all__ = [
    "BubblewrapBackend",
    "SandboxBackend",
    "SandboxError",
    "SandboxMode",
    "SandboxPolicy",
    "SandboxSetting",
    "SeatbeltBackend",
    "available_backend",
    "configured_sandbox_mode",
    "default_policy",
    "is_sandbox_denial",
    "resolve_active_policy",
    "resolve_sandbox_backend",
    "sandbox_status",
    "sandbox_temp_dir",
]

SandboxMode = Literal["off", "read-only", "workspace-write"]
SandboxSetting = Literal["auto", "off", "read-only", "workspace-write"]
_VALID_MODES: frozenset[str] = frozenset({"off", "read-only", "workspace-write"})
_VALID_SETTINGS: frozenset[str] = frozenset({"auto", "off", "read-only", "workspace-write"})

#: Protected directories under ``$HOME`` (mirrors ``zenagent.app.safety``).
_PROTECTED_HOME_DIRS: tuple[str, ...] = (
    ".zenagent",
    ".ssh",
    ".aws",
    ".azure",
    ".kube",
    ".config/gcloud",
)

#: Authored subdirs inside ``~/.zenagent`` that remain read-only readable.
_READABLE_ZENAGENT_SUBDIRS: tuple[str, ...] = (
    "skills",
    "commands",
    "agents",
    "themes",
)

#: Protected individual credential files under ``$HOME``.
_PROTECTED_HOME_FILES: tuple[str, ...] = (
    ".docker/config.json",
    ".git-credentials",
    ".netrc",
    ".npmrc",
    ".pypirc",
)

_DENIAL_MARKERS: tuple[str, ...] = (
    "operation not permitted",
    "permission denied",
    "read-only file system",
)

_BWRAP_PROBED: dict[str, bool] = {}
_FALLBACK_TEMP_DIR: Path | None = None


class SandboxError(RuntimeError):
    """Sandbox configuration is invalid or the requested OS backend is unavailable."""


@dataclass(frozen=True)
class SandboxPolicy:
    """Filesystem and network containment policy for one spawned command."""

    mode: SandboxMode
    workspace: Path
    writable_roots: tuple[Path, ...] = ()
    denied_read_dirs: tuple[Path, ...] = ()
    denied_read_files: tuple[Path, ...] = ()
    denied_write_dirs: tuple[Path, ...] = ()
    denied_write_files: tuple[Path, ...] = ()
    readable_subdirs: tuple[Path, ...] = ()
    temp_dir: Path | None = None
    allow_network: bool = True


class SandboxBackend(Protocol):
    """Turns an ``(executable, argv)`` pair into a sandboxed command."""

    name: str

    def is_available(self) -> bool: ...

    def wrap(
        self,
        executable: str,
        argv: list[str],
        *,
        policy: SandboxPolicy,
    ) -> tuple[str, list[str]]: ...


def _is_owned_private_dir(path: Path, uid: int) -> bool:
    """Return True iff ``path`` is a real (non-symlink) dir owned by ``uid``."""
    try:
        st = os.lstat(path)
    except OSError:
        return False
    if not stat.S_ISDIR(st.st_mode) or stat.S_ISLNK(st.st_mode):
        return False
    return not (hasattr(os, "getuid") and st.st_uid != uid)


def sandbox_temp_dir() -> Path:
    """Return a verified user-private temp dir dedicated to sandboxed children.

    Rejects symlink-squatted or foreign-owned directories in shared ``/tmp`` by
    falling back to an atomically created ``mkdtemp`` directory (mode 0700).
    """
    global _FALLBACK_TEMP_DIR
    uid = getattr(os, "getuid", lambda: 0)()
    preferred = Path(tempfile.gettempdir()) / f"zenagent-sandbox-{uid}"
    try:
        if not preferred.exists() and not preferred.is_symlink():
            preferred.mkdir(mode=0o700, parents=False, exist_ok=True)
        if _is_owned_private_dir(preferred, uid):
            os.chmod(preferred, 0o700)
            return preferred.resolve()
    except OSError:
        pass
    if _FALLBACK_TEMP_DIR is not None and _is_owned_private_dir(
        _FALLBACK_TEMP_DIR, uid
    ):
        return _FALLBACK_TEMP_DIR
    created = Path(tempfile.mkdtemp(prefix=f"zenagent-sandbox-{uid}-")).resolve()
    os.chmod(created, 0o700)
    _FALLBACK_TEMP_DIR = created
    return created


def _is_forbidden_writable_root(
    candidate: Path, *, home: Path, denied_dirs: Iterable[Path]
) -> bool:
    """Reject roots that would expose the filesystem root, HOME, or secrets."""
    if candidate == candidate.parent or candidate == home:
        return True
    for protected in denied_dirs:
        if candidate == protected or candidate.is_relative_to(protected):
            return True
        if protected.is_relative_to(candidate):
            return True
    return False


def _linked_git_writable_roots(
    workspace: Path, *, home: Path, denied_dirs: Iterable[Path]
) -> tuple[tuple[Path, ...], tuple[Path, ...], tuple[Path, ...]]:
    """Verify and resolve linked worktree git dirs so ``git add/commit`` works.

    Returns ``(writable_roots, denied_write_dirs, denied_write_files)``.

    Hardened against crafted ``.git`` / ``commondir`` pointers:
    * ``workspace/.git`` must be a regular non-symlink file;
    * ``gitdir`` must be a real non-symlink directory whose parent is named
      ``worktrees``;
    * ``<gitdir>/gitdir`` must exist as a regular non-symlink file pointing
      back to ``workspace/.git`` (bidirectional proof an unprivileged sandboxed
      process cannot forge outside the workspace);
    * ``commondir`` must resolve strictly to ``gitdir.parent.parent`` and look
      like a real Git repo metadata dir (``HEAD`` + ``objects/`` + ``refs/``);
    * ``commondir/hooks`` and ``commondir/config`` stay write-denied so a
      sandboxed process cannot plant persistent host Git hooks or fsmonitor.
    """
    dot_git = workspace / ".git"
    if dot_git.is_symlink() or not dot_git.is_file():
        return (), (), ()
    try:
        first_line = dot_git.read_text(encoding="utf-8", errors="replace").splitlines()[0]
    except (OSError, IndexError):
        return (), (), ()
    prefix = "gitdir:"
    if not first_line.lower().startswith(prefix):
        return (), (), ()
    raw = first_line[len(prefix) :].strip()
    if not raw:
        return (), (), ()
    gitdir_raw = Path(raw)
    if not gitdir_raw.is_absolute():
        gitdir_raw = workspace / gitdir_raw
    if gitdir_raw.is_symlink() or not gitdir_raw.is_dir():
        return (), (), ()
    gitdir = gitdir_raw.resolve()
    if gitdir.parent.name != "worktrees":
        return (), (), ()

    # Bidirectional check: <gitdir>/gitdir must point right back at workspace/.git.
    back_file = gitdir / "gitdir"
    if back_file.is_symlink() or not back_file.is_file():
        return (), (), ()
    try:
        back_raw = back_file.read_text(encoding="utf-8", errors="replace").splitlines()[0].strip()
    except (OSError, IndexError):
        return (), (), ()
    if not back_raw:
        return (), (), ()
    back_path = Path(back_raw)
    if not back_path.is_absolute():
        back_path = gitdir / back_path
    if back_path.resolve() != dot_git.resolve():
        return (), (), ()

    if _is_forbidden_writable_root(gitdir, home=home, denied_dirs=denied_dirs):
        return (), (), ()

    roots: list[Path] = [gitdir]
    denied_w_dirs: list[Path] = []
    denied_w_files: list[Path] = []

    commondir_file = gitdir / "commondir"
    if not commondir_file.is_symlink() and commondir_file.is_file():
        try:
            common_raw = commondir_file.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            common_raw = ""
        if common_raw:
            common_candidate = Path(common_raw)
            if not common_candidate.is_absolute():
                common_candidate = gitdir / common_candidate
            common_resolved = common_candidate.resolve()
            expected_common = gitdir.parent.parent.resolve()
            is_valid_git_common = (
                common_resolved == expected_common
                and (common_resolved / "HEAD").is_file()
                and (common_resolved / "objects").is_dir()
                and (common_resolved / "refs").is_dir()
                and not _is_forbidden_writable_root(
                    common_resolved, home=home, denied_dirs=denied_dirs
                )
            )
            if is_valid_git_common:
                roots.append(common_resolved)
                denied_w_dirs.append(common_resolved / "hooks")
                denied_w_files.append(common_resolved / "config")

    return tuple(roots), tuple(denied_w_dirs), tuple(denied_w_files)


def _dedupe_paths(paths: Iterable[Path]) -> tuple[Path, ...]:
    seen: set[Path] = set()
    ordered: list[Path] = []
    for path in paths:
        resolved = path.expanduser().resolve()
        if resolved not in seen:
            seen.add(resolved)
            ordered.append(resolved)
    return tuple(ordered)


def _logical_and_resolved(paths: Iterable[Path]) -> tuple[Path, ...]:
    """Keep both parent-resolved logical paths and fully-resolved targets.

    Protects symlinked credential files (e.g. ``~/.netrc -> ~/dotfiles/netrc``)
    from both target reads and symlink replacement inside ``$HOME``.
    """
    seen: set[Path] = set()
    ordered: list[Path] = []
    for raw in paths:
        expanded = raw.expanduser()
        logical = expanded.parent.resolve() / expanded.name
        resolved = expanded.resolve()
        for item in (logical, resolved):
            if item not in seen:
                seen.add(item)
                ordered.append(item)
    return tuple(ordered)


def _safe_readable_subdirs(zen_home: Path, denied_others: Iterable[Path]) -> tuple[Path, ...]:
    """Return non-symlink authored subdirs strictly contained inside ``zen_home``."""
    zen_resolved = zen_home.resolve()
    other_denied = tuple(d for d in denied_others if d != zen_resolved)
    safe: list[Path] = []
    for sub in _READABLE_ZENAGENT_SUBDIRS:
        candidate = zen_home / sub
        if candidate.is_symlink():
            continue
        resolved = candidate.resolve()
        if resolved == zen_resolved or not resolved.is_relative_to(zen_resolved):
            continue
        if any(
            resolved == d or resolved.is_relative_to(d) or d.is_relative_to(resolved)
            for d in other_denied
        ):
            continue
        safe.append(resolved)
    return tuple(safe)


def default_policy(
    workspace: Path,
    *,
    mode: SandboxMode = "workspace-write",
    allow_network: bool | None = None,
    extra_writable: Iterable[Path] = (),
) -> SandboxPolicy:
    """Build a :class:`SandboxPolicy` anchored at ``workspace``."""
    if mode not in _VALID_MODES:
        raise SandboxError(
            f"unknown sandbox mode {mode!r}: expected off, workspace-write, or read-only"
        )
    ws = workspace.expanduser().resolve()
    effective_network = (mode != "read-only") if allow_network is None else allow_network
    if mode == "off":
        return SandboxPolicy(mode="off", workspace=ws, allow_network=effective_network)

    home = Path.home().expanduser().resolve()
    tmp = sandbox_temp_dir()

    from zenagent.project import app_dir_name

    app_dir = app_dir_name()
    protected_dirs = (
        _PROTECTED_HOME_DIRS
        if app_dir in _PROTECTED_HOME_DIRS
        else (app_dir, *_PROTECTED_HOME_DIRS)
    )
    denied_dirs = _logical_and_resolved(home / rel for rel in protected_dirs)
    denied_files = _logical_and_resolved(home / rel for rel in _PROTECTED_HOME_FILES)
    zen_home = home / app_dir
    readable = _safe_readable_subdirs(zen_home, denied_dirs)

    writable: list[Path] = []
    denied_w_dirs: list[Path] = []
    denied_w_files: list[Path] = []
    if mode == "workspace-write":
        writable.append(ws)
        git_roots, git_dw_dirs, git_dw_files = _linked_git_writable_roots(
            ws, home=home, denied_dirs=denied_dirs
        )
        writable.extend(git_roots)
        denied_w_dirs.extend(git_dw_dirs)
        denied_w_files.extend(git_dw_files)
        for extra in extra_writable:
            resolved_extra = Path(extra).expanduser().resolve()
            if not _is_forbidden_writable_root(
                resolved_extra, home=home, denied_dirs=denied_dirs
            ):
                writable.append(resolved_extra)
    writable.append(tmp)

    return SandboxPolicy(
        mode=mode,
        workspace=ws,
        writable_roots=_dedupe_paths(writable),
        denied_read_dirs=denied_dirs,
        denied_read_files=denied_files,
        denied_write_dirs=_dedupe_paths(denied_w_dirs),
        denied_write_files=_dedupe_paths(denied_w_files),
        readable_subdirs=readable,
        temp_dir=tmp,
        allow_network=effective_network,
    )


def _sbpl_quote(path: Path) -> str:
    text = str(path.expanduser())
    if any(ch in text for ch in ("\x00", "\n", "\r")):
        raise SandboxError(f"path contains unsupported control character: {text!r}")
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _protected_rename_ancestors(policy: SandboxPolicy) -> tuple[Path, ...]:
    """Intermediate directories between any writable root and a denied target.

    Denying ``file-write-unlink`` on these literals prevents ``mv ~/.docker ~/.docker2``
    from moving a protected subtree out from under its SBPL path rule when the
    workspace is ``$HOME`` or an ancestor of a protected path.
    """
    ancestors: list[Path] = []
    seen: set[Path] = set()
    protected_targets = (*policy.denied_read_dirs, *policy.denied_read_files)
    for target in protected_targets:
        for root in policy.writable_roots:
            if target == root or not target.is_relative_to(root):
                continue
            cur = target.parent
            while cur != root and cur.is_relative_to(root):
                if cur not in seen:
                    seen.add(cur)
                    ancestors.append(cur)
                if cur == cur.parent:
                    break
                cur = cur.parent
    return tuple(ancestors)


class SeatbeltBackend:
    """macOS ``/usr/bin/sandbox-exec`` wrapper."""

    name = "seatbelt"

    def __init__(self, executable: str = "/usr/bin/sandbox-exec") -> None:
        self._executable = executable

    def is_available(self) -> bool:
        return sys.platform == "darwin" and os.path.isfile(self._executable) and os.access(
            self._executable, os.X_OK
        )

    def build_profile(self, policy: SandboxPolicy) -> str:
        lines: list[str] = [
            "(version 1)",
            "(allow default)",
            "(deny file-write*)",
            (
                '(allow file-write* (literal "/dev/null") (literal "/dev/zero")'
                ' (literal "/dev/tty") (literal "/dev/dtracehelper"))'
            ),
        ]
        for root in policy.writable_roots:
            lines.append(f'(allow file-write* (subpath "{_sbpl_quote(root)}"))')

        # Lock intermediate ancestors (e.g. ~/.config, ~/.docker) against rename
        # escapes while keeping sibling writes inside those directories working.
        for anc in _protected_rename_ancestors(policy):
            lines.append(f'(deny file-write-unlink (literal "{_sbpl_quote(anc)}"))')

        # Write-only denies (e.g. main repo .git/hooks and .git/config).
        for d in policy.denied_write_dirs:
            lines.append(f'(deny file-write* (subpath "{_sbpl_quote(d)}"))')
        for f in policy.denied_write_files:
            lines.append(f'(deny file-write* (literal "{_sbpl_quote(f)}"))')

        # Credential denies MUST appear after allows because Seatbelt is last-match wins.
        for d in policy.denied_read_dirs:
            quoted = _sbpl_quote(d)
            lines.append(f'(deny file-write* (subpath "{quoted}"))')
            lines.append(f'(deny file-read-data (subpath "{quoted}"))')
        for f in policy.denied_read_files:
            quoted = _sbpl_quote(f)
            lines.append(f'(deny file-write* (literal "{quoted}"))')
            lines.append(f'(deny file-read-data (literal "{quoted}"))')

        # Re-open read-only access for verified authored ~/.zenagent subdirs.
        for sub in policy.readable_subdirs:
            lines.append(f'(allow file-read-data (subpath "{_sbpl_quote(sub)}"))')

        if not policy.allow_network:
            lines.append("(deny network-outbound (remote ip))")
            lines.append("(deny network-inbound (local ip))")
            lines.append("(deny network-bind (local ip))")

        return "\n".join(lines) + "\n"

    def wrap(
        self,
        executable: str,
        argv: list[str],
        *,
        policy: SandboxPolicy,
    ) -> tuple[str, list[str]]:
        profile = self.build_profile(policy)
        return self._executable, ["-p", profile, "--", executable, *argv]


class BubblewrapBackend:
    """Linux ``bwrap`` (bubblewrap) wrapper."""

    name = "bwrap"

    def __init__(self, executable: str | None = None) -> None:
        self._executable = executable

    def _bin(self) -> str | None:
        if self._executable is not None:
            return self._executable
        return shutil.which("bwrap")

    def is_available(self) -> bool:
        if not sys.platform.startswith("linux"):
            return False
        exe = self._bin()
        if not exe:
            return False
        cached = _BWRAP_PROBED.get(exe)
        if cached is not None:
            return cached
        probe_bin = shutil.which("true")
        probe_cmd = [probe_bin] if probe_bin else ["/bin/sh", "-c", "exit 0"]
        try:
            proc = subprocess.run(
                [
                    exe,
                    "--unshare-pid",
                    "--new-session",
                    "--ro-bind",
                    "/",
                    "/",
                    "--dev",
                    "/dev",
                    "--proc",
                    "/proc",
                    "--",
                    *probe_cmd,
                ],
                capture_output=True,
                timeout=5.0,
                check=False,
            )
            ok = proc.returncode == 0
        except (OSError, subprocess.SubprocessError):
            ok = False
        _BWRAP_PROBED[exe] = ok
        return ok

    def wrap(
        self,
        executable: str,
        argv: list[str],
        *,
        policy: SandboxPolicy,
    ) -> tuple[str, list[str]]:
        exe = self._bin()
        if not exe:
            raise SandboxError("bwrap executable not found")
        args: list[str] = [
            "--die-with-parent",
            "--unshare-pid",
            "--new-session",
            "--ro-bind",
            "/",
            "/",
        ]
        for root in policy.writable_roots:
            resolved = root.resolve()
            if resolved == resolved.parent:
                continue  # never bind host root '/' writable
            if resolved.exists():
                resolved_str = str(resolved)
                args.extend(["--bind", resolved_str, resolved_str])

        # Mount /dev and /proc after writable binds so they are never shadowed.
        args.extend(["--dev", "/dev", "--proc", "/proc"])

        # Re-lock write-only protected paths (e.g. main repo .git/hooks & config).
        for d in policy.denied_write_dirs:
            if d.is_dir():
                s = str(d.resolve())
                args.extend(["--ro-bind", s, s])
        for f in policy.denied_write_files:
            if f.is_file():
                s = str(f.resolve())
                args.extend(["--ro-bind", s, s])

        # Mask existing credential directories/files after workspace binds.
        seen_masked: set[str] = set()
        for d in policy.denied_read_dirs:
            if d.is_dir():
                s = str(d)
                if s not in seen_masked:
                    seen_masked.add(s)
                    args.extend(["--tmpfs", s])
        for f in policy.denied_read_files:
            if f.is_file():
                s = str(f)
                if s not in seen_masked:
                    seen_masked.add(s)
                    args.extend(["--ro-bind", "/dev/null", s])
        for sub in policy.readable_subdirs:
            if sub.is_dir():
                s = str(sub.resolve())
                args.extend(["--ro-bind", s, s])

        if not policy.allow_network:
            args.append("--unshare-net")

        args.extend(["--", executable, *argv])
        return exe, args


def available_backend() -> SandboxBackend | None:
    """Return the first functional OS sandbox backend for this host, or None."""
    for candidate in (SeatbeltBackend(), BubblewrapBackend()):
        if candidate.is_available():
            return candidate
    return None


def resolve_sandbox_backend(policy: SandboxPolicy) -> SandboxBackend:
    """Resolve an OS backend for an active policy, failing closed if absent."""
    backend = available_backend()
    if backend is None:
        raise SandboxError(
            f"sandbox mode {policy.mode!r} requested, but no OS sandbox backend "
            f"is available on platform {sys.platform!r} "
            "(install bubblewrap on Linux or set ZENAGENT_SANDBOX=off)"
        )
    return backend


def configured_sandbox_mode() -> SandboxSetting:
    """Persisted sandbox preference from ``~/.zenagent/settings.json`` (default ``auto``)."""
    from zenagent import settings

    raw = settings.get_pref("sandbox_mode", "auto")
    if isinstance(raw, str):
        cleaned = raw.strip().lower()
        if cleaned in _VALID_SETTINGS:
            return cleaned  # type: ignore[return-value]
    return "auto"


def _resolve_setting(setting: str) -> SandboxMode:
    if setting in ("off", "0", "false", "none"):
        return "off"
    if setting == "auto":
        return "workspace-write" if available_backend() is not None else "off"
    if setting in ("workspace-write", "read-only"):
        return setting  # type: ignore[return-value]
    raise SandboxError(
        f"unknown ZENAGENT_SANDBOX value {setting!r}: "
        "expected off, auto, workspace-write, or read-only"
    )


def sandbox_status(
    *, override_setting: SandboxSetting | None = None
) -> dict[str, str | None]:
    """Current persisted setting, effective mode, host backend and env override."""
    persisted = configured_sandbox_mode()
    raw_env = os.environ.get("ZENAGENT_SANDBOX", "").strip()
    env_override = raw_env or None
    backend = available_backend()
    backend_name = backend.name if backend is not None else ""
    source_setting = (
        override_setting
        if override_setting is not None
        else (raw_env.lower() if raw_env else persisted)
    )
    try:
        effective = _resolve_setting(source_setting)
    except SandboxError:
        effective = "off"
    return {
        "sandbox_mode": persisted,
        "sandbox_effective": effective,
        "sandbox_backend": backend_name,
        "sandbox_env_override": env_override,
    }


def resolve_active_policy(
    workspace: Path,
    *,
    mode: SandboxMode | None = None,
    setting: SandboxSetting | None = None,
    allow_network: bool | None = None,
    extra_writable: Iterable[Path] = (),
) -> SandboxPolicy:
    """Resolve the effective :class:`SandboxPolicy`.

    Precedence: explicit ``mode`` argument > explicit ``setting`` (CLI
    ``--sandbox``) > ``ZENAGENT_SANDBOX`` env var > persisted ``settings.json``
    ``prefs.sandbox_mode`` (defaults to ``auto``, which enables
    ``workspace-write`` whenever an OS backend is available and degrades
    cleanly to ``off`` otherwise).
    """
    if mode is not None:
        return default_policy(
            workspace,
            mode=mode,
            allow_network=allow_network,
            extra_writable=extra_writable,
        )
    if setting is not None:
        effective = _resolve_setting(setting.strip().lower())
        return default_policy(
            workspace,
            mode=effective,
            allow_network=allow_network,
            extra_writable=extra_writable,
        )
    raw = os.environ.get("ZENAGENT_SANDBOX", "").strip().lower()
    if raw:
        effective = _resolve_setting(raw)
        return default_policy(
            workspace,
            mode=effective,
            allow_network=allow_network,
            extra_writable=extra_writable,
        )
    effective = _resolve_setting(configured_sandbox_mode())
    return default_policy(
        workspace,
        mode=effective,
        allow_network=allow_network,
        extra_writable=extra_writable,
    )


def is_sandbox_denial(exit_code: int | None, output: str) -> bool:
    """Heuristic check for OS sandbox denials on non-zero command exits."""
    if exit_code is None or exit_code == 0:
        return False
    lowered = output.lower()
    return any(marker in lowered for marker in _DENIAL_MARKERS)
