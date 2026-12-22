"""Harness-side permission gate wired as the loop's ``before_tool_call``.

The kernel has no permission concept on purpose (pi's philosophy): confirmation
is the harness's job. This gate classifies tools and asks the user only for the
classes that can change the machine.

Reading tools pass straight through, except at credential locations (see
``safety.classify_read_path``); write/execute tools require either auto mode or
``--yes``, a previous "always allow" answer for that tool in this session, or an
interactive confirmation. In a non-interactive run without ``--yes`` they are
denied with an explanatory reason, which the model sees as an is_error result.

``auto`` is the top rung: even the confirmable risk tiers (destructive command,
protected path, outside workspace) run instead of asking. One tier never
downgrades — a credential read — because the read is silent and its result can
be fetched out. Policy — catastrophic commands, explicit deny patterns, plan
mode — still refuses.
"""

from __future__ import annotations

import asyncio
import fnmatch
import json
import re
from collections.abc import Sequence
from pathlib import Path

from zenagent.agent.hooks import compose_before_tool_call
from zenagent.app.modes import DEFAULT_MODE, normalize_mode
from zenagent.app.safety import (
    GuardPolicy,
    Verdict,
    classify_read_path,
    classify_write_path,
    default_allow_outside,
    destructive_command_reason,
    is_auto_executable_path,
    remote_destructive_command_reason,
    workspace_root,
)
from zenagent.app.shell_parse import analyze_rm, parse_shell_commands
from zenagent.i18n import t
from zenagent.ssh.store import get_ssh_host
from zenagent.types import ToolCall

__all__ = [
    "READ_ONLY_TOOLS",
    "PermissionGate",
    "build_permission_gate",
    "compose_before_tool_call",
    "dangerous_command_reason",
    "matches_any",
    "render_approval_prompt",
    "tool_is_read_only",
    "tool_target",
]

#: Fallback classification for callers that only have a tool name (tests, the
#: `check(name, args)` shorthand). Tools normally declare their own tier via
#: ``AgentTool.approval`` and that declaration is authoritative.
#:
#: ``read_skill`` reads a local markdown file, and ``web_search``/``fetch``
#: only read remote state, so they belong here even though they are not
#: filesystem tools.
READ_ONLY_TOOLS = frozenset(
    {
        "read_file",
        "read_image",
        "list_dir",
        "glob",
        "grep",
        "web_search",
        "fetch",
        "read_skill",
        "wait",
        "ask",
        "subagent",
        "subagent_control",
    }
)

#: Cap for argument text echoed in a prompt.
_MAX_ARGS_PREVIEW = 120

#: Tools whose path becomes the risk target (and the session grant key).
_PATH_WRITE_TOOLS = frozenset({"write_file", "edit_file"})

#: Read tools whose ``path`` argument is checked against credential locations:
#: anything read can be fetched out, so a credential read confirms in every
#: mode. Inside ``~/.zenagent`` the fence only keeps the secret-bearing parts
#: (settings, keys, project state); installed skills/commands/roles are readable.
#: glob/grep read too (their ``path`` is the search root) — a grep over
#: ~/.ssh reads every credential in it just like read_file would.
_PATH_READ_TOOLS = frozenset({"read_file", "read_image", "list_dir", "glob", "grep"})

#: How a non-interactive run can explicitly resolve each confirm-level risk.
_RISK_HINTS = {
    "outside": "pass --allow-outside PATH to allow it",
    "protected": "pass --allow-protected to allow it",
    "destructive": "pass --allow-destructive to allow it",
}

#: A credential read has no headless escape hatch: ``--allow-protected`` lifts
#: writes only (``classify_read_path`` never consults it). Quoting the flag here
#: would send the model after a switch that cannot change the verdict.
_READ_PROTECTED_HINT = "credential reads need interactive approval"

#: Paths whose recursive forced deletion is never a normal coding action.
_CATASTROPHIC_TARGETS = frozenset(
    {"/", "/*", "~", "~/", "~/*", "$home", "${home}", "*", "/.*", "/*/"}
)

#: Commands that take the machine down regardless of arguments.
_DISRUPTIVE_COMMANDS = frozenset({"shutdown", "reboot", "halt", "poweroff"})


def _hint_for(verdict: Verdict, tool_name: str) -> str:
    """The escape hatch to quote for a confirm verdict (``""`` when none)."""
    if verdict.risk == "protected" and tool_name in _PATH_READ_TOOLS:
        return _READ_PROTECTED_HINT
    return _RISK_HINTS.get(verdict.risk or "", "")


def matches_any(patterns: list[str], name: str) -> str | None:
    """Return the first fnmatch pattern matching ``name`` (or None)."""
    for pattern in patterns:
        if fnmatch.fnmatchcase(name, pattern):
            return pattern
    return None


#: Tools whose approval is scoped to a concrete filesystem path.
_PATH_TARGET_TOOLS = frozenset(
    {"read_file", "read_image", "write_file", "edit_file", "list_dir", "glob", "grep"}
)


def _write_path_for(tool_name: str, args: dict) -> str | None:
    """Return the filesystem path a tool call writes to, if any."""
    if not isinstance(args, dict):
        return None
    if tool_name in _PATH_WRITE_TOOLS:
        raw = args.get("path")
    elif tool_name == "desktop":
        raw = args.get("output_path")
    else:
        return None
    return raw if isinstance(raw, str) and raw.strip() else None


def _resolve_target_path(raw: str) -> Path:
    try:
        return Path(raw).expanduser().resolve()
    except (OSError, RuntimeError):
        return Path(raw)


def tool_target(tool_name: str, args: dict) -> str | None:
    """Stable target key for a session-scoped "always allow" grant.

    A grant is scoped to what the call touches, not to the tool class: one
    ``write_file`` approval must not silently allow every later write. File
    tools key on the resolved path; bash keys on the exact command; action-
    multiplexed tools (``desktop``, ``automation_edit``) key on the action
    (plus resolved ``output_path`` when writing a screenshot).
    Tools with no natural target return ``None`` and fall back to a
    tool-wide grant.
    """
    if not isinstance(args, dict):
        return None
    if tool_name in _PATH_TARGET_TOOLS:
        raw = args.get("path")
        if not raw:
            return None
        resolved = _resolve_target_path(str(raw))
        kind = "dir" if resolved.is_dir() else "file"
        return f"{tool_name}:{kind}:{resolved}"
    if tool_name == "bash":
        # Exact command only. Prefix grants for shell commands are a consent
        # trap: `git status`, `git status --short`, `git status && rm -rf x`
        # and multi-line scripts all share the same first words.
        command = str(args.get("command") or "").strip()
        if not command:
            return None
        return f"bash:{command}"
    if tool_name == "ssh_exec":
        host = str(args.get("host") or "").strip()
        command = str(args.get("command") or "").strip()
        if not host or not command:
            return None
        return f"ssh_exec:{host}:{command}"
    if tool_name == "ssh_transfer":
        host = str(args.get("host") or "").strip()
        direction = str(args.get("direction") or "").strip()
        if not host or not direction:
            return None
        return f"ssh_transfer:{host}:{direction}"
    if tool_name == "desktop":
        action = str(args.get("action") or "").strip()
        output = str(args.get("output_path") or "").strip()
        if output:
            resolved = _resolve_target_path(output)
            prefix = f"desktop:{action}" if action else "desktop"
            return f"{prefix}:file:{resolved}"
        return f"desktop:{action}" if action else None
    if tool_name == "automation_edit":
        action = str(args.get("action") or "").strip()
        return f"automation_edit:{action}" if action else None
    return None


def target_is_granted(tool_name: str, args: dict, grants: set[str]) -> bool:
    """Whether a call is covered by an already-remembered target grant.

    Exact targets cover themselves. A directory grant additionally covers the
    *direct children* of that directory for the same tool (one level only, no
    descendants, no cross-tool leakage).
    """
    target = tool_target(tool_name, args)
    if target is None:
        return False
    if target in grants:
        return True
    marker = ":file:"
    if marker in target:
        tool_part, path = target.split(marker, 1)
        parent = f"{tool_part}:dir:{Path(path).parent}"
        if parent in grants:
            return True
    return False


def expects_target(tool_name: str) -> bool:
    """Whether the tool always has a natural approval target."""
    return tool_name in _PATH_TARGET_TOOLS or tool_name in (
        "bash",
        "ssh_exec",
        "ssh_transfer",
        "desktop",
        "automation_edit",
    )


def tool_is_read_only(tool_name: str, tool=None, args: dict | None = None) -> bool:
    """Whether a call only reads state and never needs confirmation.

    Precedence, top to bottom:

    1. ``desktop`` with a non-empty ``output_path`` writes a file to disk and
       is never read-only.
    2. ``approval == "read"`` — the tool can never write.
    3. A declared ``read_only_arg`` whose value is in ``read_only_values``: a
       proxy tool (``desktop``) is one declaration that can read *or* click, so
       the declaration names the argument that decides, per call.
    4. The ``READ_ONLY_TOOLS`` name set, the fallback for callers that only have
       a name (direct ``check(name, args)`` calls and tests).

    ``args`` is optional because most call sites judge the tool, not the call;
    without it a conditional tool is treated as its declared tier.
    """
    if (
        tool_name == "desktop"
        and isinstance(args, dict)
        and str(args.get("output_path") or "").strip()
    ):
        return False
    approval = getattr(tool, "approval", None)
    if approval is not None and approval == "read":
        return True
    field = getattr(tool, "read_only_arg", "")
    values = getattr(tool, "read_only_values", ())
    if (
        field
        and values
        and isinstance(args, dict)
        and str(args.get(field) or "").strip() in values
    ):
        return True
    if approval is not None:
        return False
    return tool_name in READ_ONLY_TOOLS


def _normalize_rm_target(target: str) -> str:
    lowered = target.lower()
    collapsed = re.sub(r"/+", "/", lowered)
    if len(collapsed) > 1:
        collapsed = collapsed.rstrip("/") or "/"
    while collapsed.endswith("/.") and len(collapsed) > 2:
        collapsed = collapsed[:-2]
    if collapsed == "/.":
        collapsed = "/"
    return collapsed


def _dangerous_rm(command: str) -> str | None:
    """Recursive + forced ``rm`` aimed at a root/home/wildcard path."""
    for cmd in parse_shell_commands(command):
        rm = analyze_rm(cmd)
        if rm is None or not (rm.recursive and rm.force):
            continue
        for target in rm.targets:
            lowered = target.lower()
            normalized = _normalize_rm_target(target)
            if lowered in _CATASTROPHIC_TARGETS or normalized in _CATASTROPHIC_TARGETS:
                return f"recursive forced delete of {target!r}"
    return None


#: (predicate/regex, human reason). Kept small and explicit on purpose:
#: anything a normal coding task needs must never match.
def dangerous_command_reason(command: str) -> str | None:
    """Return why ``command`` is catastrophic, or ``None`` when it looks normal.

    Uses :func:`~zenagent.app.shell_parse.parse_shell_commands` so quoted text
    and comments do not trigger false positives, while wrapper chains
    (``sudo``, ``env``, ``timeout``, ``command``, ``/bin/rm``) cannot bypass
    catastrophic checks.
    """
    normalized = " ".join(command.lower().split())
    if not normalized:
        return None

    reason = _dangerous_rm(command)
    if reason:
        return reason
    if re.search(r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;?\s*:", normalized):
        return "fork bomb"

    for cmd in parse_shell_commands(command):
        for _op, redir_target in cmd.redirections:
            if re.match(r"^/dev/(sd|disk|nvme)", redir_target.lower()):
                return "overwrite a block device via redirection"
        if cmd.is_lookup_only or not cmd.executable:
            continue
        exe = cmd.executable
        if exe in _DISRUPTIVE_COMMANDS:
            return f"system power command ({exe})"
        if exe in ("init", "telinit") and cmd.args and cmd.args[0] in ("0", "6"):
            return "system power command (init 0/6)"
        if re.match(r"^mkfs(\.\w+)?$", exe):
            return "filesystem format (mkfs)"
        if exe == "dd" and any(a.lower().startswith("of=/dev/") for a in cmd.args):
            return "raw write to a block device (dd of=/dev/...)"
        if exe == "chmod":
            has_r = any(
                a.startswith("-") and not a.startswith("--") and "r" in a.lower()
                for a in cmd.args
            )
            has_777 = "777" in cmd.args
            has_root = any(a == "/" for a in cmd.args)
            if has_r and has_777 and has_root:
                return "chmod -R 777 /"
    return None


def render_approval_prompt(
    tool_name: str, args: dict, verdict: Verdict | None = None
) -> str:
    """The text prompt for one tool approval.

    Shared by ``PermissionGate._ask`` and the REPL's broker confirm callback so
    both interactive surfaces word the question — risk line, legible target and
    answer options — identically.
    """
    target = tool_target(tool_name, args)
    if target is not None:
        # Show what the grant will cover (path / command prefix), not just
        # the argument blob: a one-time path approval must be legible.
        preview = target.split(":", 1)[1]
    else:
        preview = ", ".join(f"{key}={value!r}" for key, value in args.items())
    if len(preview) > _MAX_ARGS_PREVIEW:
        preview = preview[:_MAX_ARGS_PREVIEW] + "…"
    risk_line = ""
    if verdict is not None and verdict.risk is not None:
        if verdict.risk == "destructive":
            risk_line = t("perm.risk_destructive", reason=verdict.reason) + "\n"
        else:
            risk_line = t(f"perm.risk_{verdict.risk}", target=preview) + "\n"
    return risk_line + t("perm.repl_prompt", tool=tool_name, args=preview)


async def _terminal_confirm(
    tool_name: str, args: dict, verdict: Verdict | None = None
) -> str:
    """Read one approval answer from stdin: ``allow`` / ``always`` / ``deny``.

    The only prompting code is the broker's; this is the terminal's answer
    reader, so an interactive gate and the TUI/desktop approval paths share
    one implementation of the prompt and its "always" memory.
    """
    try:
        answer = input(
            render_approval_prompt(tool_name, args, verdict)
        ).strip().lower()
    except (EOFError, KeyboardInterrupt):
        return "deny"
    if answer in ("a", "all"):
        return "always"
    if answer in ("y", "yes"):
        return "allow"
    return "deny"


def _normalize_arg_value(val: object) -> str:
    if isinstance(val, (dict, list)):
        return json.dumps(val, sort_keys=True, ensure_ascii=False, default=str)
    return str(val)


def _rule_matches(rule, tool_name: str, args: dict) -> bool:
    if not fnmatch.fnmatchcase(tool_name, rule.tool):
        return False
    if rule.arg is None:
        return True
    if not isinstance(args, dict) or rule.arg not in args or args[rule.arg] is None:
        return False
    val = args[rule.arg]
    if rule.pattern is None and rule.regex is None:
        return val not in ("", [], {})
    text = _normalize_arg_value(val)
    if rule.pattern is not None:
        return fnmatch.fnmatchcase(text, rule.pattern)
    compiled = getattr(rule, "compiled_regex", None)
    if compiled is not None:
        return compiled.search(text) is not None
    if rule.regex is not None:
        return re.search(rule.regex, text) is not None
    return False


class PermissionGate:
    """Decide whether a tool call may run, asking the user when needed."""

    def __init__(
        self,
        assume_yes: bool = False,
        interactive: bool = False,
        allow_dangerous: bool = False,
        allow: list[str] | None = None,
        deny: list[str] | None = None,
        read_only: bool = False,
        mode: str = DEFAULT_MODE,
        policy: GuardPolicy | None = None,
        rules: Sequence = (),
    ) -> None:
        self.assume_yes = assume_yes
        self.allow_dangerous = allow_dangerous
        self.allow = list(allow or [])
        self.deny = list(deny or [])
        self.read_only = read_only
        self.mode = self._validated_mode(mode)
        self.policy = policy or GuardPolicy(
            workspace=workspace_root(), allow_outside=default_allow_outside()
        )
        self.rules = list(rules)
        #: Interactive gates delegate prompting and its "always" grants to a
        #: broker around themselves: one implementation, no drifting copies.
        self._broker: PermissionBroker | None = None
        #: Optional audit callback notified on every policy decision.
        self.on_decision = None
        if interactive:
            self._broker = PermissionBroker.wrap(self)
            self._broker.set_confirm(_terminal_confirm)

    @staticmethod
    def _validated_mode(mode: str) -> str:
        normalized = normalize_mode(mode)
        if normalized is None:
            raise ValueError(t("mode.unknown", mode=mode))
        return normalized

    def set_mode(self, mode: str) -> None:
        """Switch the runtime mode; the next tool call sees it immediately.

        An explicit mode switch also lifts ``--read-only``: the flag decides how
        the session starts, and the user asking for a writable mode in-session
        is a deliberate override (it is what the frontends did before the flag
        reached the gate at all).
        """
        self.mode = self._validated_mode(mode)
        if self.mode != "plan":
            self.read_only = False

    def assess(self, tool_name: str, args: dict, tool=None) -> Verdict:
        """Classify a call as allow, confirm (with a risk label) or refuse.

        The order is the design's fixed precedence: catastrophic command, deny
        pattern, plan/read-only policy, then the new risk tiers, then allow.
        """
        read_only = tool_is_read_only(tool_name, tool, args)
        refusal = self._catastrophic_refusal(tool_name, args)
        if refusal is not None:
            return refusal
        denied_by = matches_any(self.deny, tool_name)
        if denied_by is not None:
            return Verdict(
                "refuse", f"tool {tool_name!r} is denied by policy ({denied_by})"
            )
        if self.mode == "plan" and not read_only:
            return Verdict(
                "refuse",
                f"tool {tool_name!r} is blocked by plan mode (read-only); "
                "switch to /mode ask or /mode auto to execute",
            )
        if self.read_only and not read_only:
            return Verdict("refuse", f"tool {tool_name!r} is blocked by --read-only")
        for rule in self.rules:
            if rule.action == "refuse" and _rule_matches(rule, tool_name, args):
                return Verdict(
                    "refuse",
                    rule.reason or f"refused by policy rule {rule.name!r}",
                    risk="policy_rule",
                    rule=rule.name,
                )
        mcp_findings = getattr(tool, "risk_findings", ()) if tool is not None else ()
        if mcp_findings:
            fp = getattr(tool, "risk_fingerprint", "") or ""
            return Verdict(
                "confirm",
                f"MCP security warning: {mcp_findings[0]}",
                risk="mcp_risk",
                target=f"mcp:{tool_name}:{fp}",
                rule="mcp_guard",
            )
        confirm_risks = self.mode != "auto"
        for rule in self.rules:
            if (
                rule.action == "confirm"
                and (confirm_risks or rule.enforce_in_auto)
                and _rule_matches(rule, tool_name, args)
            ):
                arg_suffix = (
                    f"{rule.arg}={_normalize_arg_value(args[rule.arg])}"
                    if rule.arg and isinstance(args, dict) and rule.arg in args
                    else tool_name
                )
                base_target = tool_target(tool_name, args) or arg_suffix
                return Verdict(
                    "confirm",
                    rule.reason or f"confirmation required by policy rule {rule.name!r}",
                    risk="policy_rule",
                    target=f"policy_rule:{rule.name}:{base_target}",
                    rule=rule.name,
                )
        if tool_name in ("ssh_exec", "ssh_transfer"):
            return self._assess_ssh(tool_name, args, confirm_risks=confirm_risks)
        # auto is the "never ask" rung: the three confirmable risk tiers below
        # run instead of asking. Everything above is policy and still wins.
        if confirm_risks and tool_name == "bash" and not self.allow_dangerous:
            # --allow-dangerous is the single escape hatch for catastrophic
            # *and* destructive shell commands; asking for it twice would be
            # a trap for scripted runs.
            reason = destructive_command_reason(
                str(args.get("command", "")), self.policy
            )
            if reason is not None:
                return Verdict(
                    "confirm",
                    f"destructive command ({reason})",
                    risk="destructive",
                    target=tool_target(tool_name, args),
                )
        write_raw = _write_path_for(tool_name, args)
        if write_raw is not None:
            try:
                scope, resolved = classify_write_path(write_raw, self.policy)
            except (OSError, RuntimeError) as exc:
                return Verdict("refuse", f"cannot resolve {write_raw!r}: {exc}")
            if (
                self.mode == "auto"
                and not self.policy.allow_protected
                and is_auto_executable_path(resolved)
            ):
                return Verdict(
                    "refuse",
                    f"{resolved} is an auto-loaded code path; use /mode ask to "
                    "approve changes explicitly",
                    risk="auto_loaded",
                )
            if confirm_risks and scope == "protected":
                return Verdict(
                    "confirm",
                    f"{resolved} is a protected credential path",
                    risk="protected",
                    target=tool_target(tool_name, args),
                )
            if confirm_risks and scope == "outside":
                return Verdict(
                    "confirm",
                    f"{resolved} is outside the workspace "
                    f"{self.policy.workspace}",
                    risk="outside",
                    target=tool_target(tool_name, args),
                )
        if tool_name in _PATH_READ_TOOLS:
            raw = args.get("path")
            if isinstance(raw, str) and raw:
                try:
                    scope, resolved = classify_read_path(raw, self.policy)
                except (OSError, RuntimeError) as exc:
                    return Verdict("refuse", f"cannot resolve {raw!r}: {exc}")
                # Not gated by confirm_risks: even auto mode surfaces a
                # credential read, because the read itself is silent and
                # whatever it yields can be fetched out. The fence is narrower
                # than the write one: installed skills/commands/agent roles are
                # readable (safety._is_protected_read), settings and project
                # state are not.
                if scope == "protected":
                    return Verdict(
                        "confirm",
                        f"{resolved} is a protected credential path",
                        risk="protected",
                        target=tool_target(tool_name, args),
                    )
        return Verdict("allow", "")

    def _catastrophic_refusal(self, tool_name: str, args: dict) -> Verdict | None:
        if tool_name not in ("bash", "ssh_exec") or self.allow_dangerous:
            return None
        danger = dangerous_command_reason(str(args.get("command", "")))
        if danger is None:
            return None
        return Verdict("refuse", f"refused {danger}; this needs --allow-dangerous")

    def _ssh_host_is_auto(self, tool_name: str, args: dict) -> bool:
        if tool_name not in ("ssh_exec", "ssh_transfer"):
            return False
        host_id = str(args.get("host") or "").strip()
        if not host_id:
            return False
        host = get_ssh_host(host_id)
        return host is not None and host.enabled and host.permission == "auto"

    def _assess_ssh(
        self, tool_name: str, args: dict, *, confirm_risks: bool
    ) -> Verdict:
        host_id = str(args.get("host") or "").strip()
        host = get_ssh_host(host_id) if host_id else None
        if host is None or not host.enabled:
            return Verdict(
                "refuse",
                f"SSH host {host_id!r} is not enabled or does not exist",
            )
        if tool_name == "ssh_transfer":
            direction = str(args.get("direction") or "").strip()
            local_raw = str(args.get("local_path") or "").strip()
            if local_raw:
                if direction == "upload":
                    try:
                        scope, resolved = classify_read_path(local_raw, self.policy)
                    except (OSError, RuntimeError) as exc:
                        return Verdict(
                            "refuse", f"cannot resolve {local_raw!r}: {exc}"
                        )
                    if scope == "protected":
                        return Verdict(
                            "refuse",
                            f"refused uploading protected credential path {resolved}",
                            risk="protected",
                        )
                elif direction == "download":
                    try:
                        scope, resolved = classify_write_path(local_raw, self.policy)
                    except (OSError, RuntimeError) as exc:
                        return Verdict(
                            "refuse", f"cannot resolve {local_raw!r}: {exc}"
                        )
                    if (
                        self.mode == "auto"
                        and not self.policy.allow_protected
                        and is_auto_executable_path(resolved)
                    ):
                        return Verdict(
                            "refuse",
                            f"{resolved} is an auto-loaded code path; use /mode ask to approve changes explicitly",
                            risk="auto_loaded",
                        )
                    if confirm_risks and scope == "protected":
                        return Verdict(
                            "confirm",
                            f"{resolved} is a protected credential path",
                            risk="protected",
                            target=tool_target(tool_name, args),
                        )
                    if confirm_risks and scope == "outside":
                        return Verdict(
                            "confirm",
                            f"{resolved} is outside the workspace {self.policy.workspace}",
                            risk="outside",
                            target=tool_target(tool_name, args),
                        )
        if tool_name == "ssh_exec" and confirm_risks and not self.allow_dangerous:
            reason = remote_destructive_command_reason(str(args.get("command", "")))
            if reason is not None:
                return Verdict(
                    "confirm",
                    f"destructive remote command ({reason})",
                    risk="destructive",
                    target=tool_target(tool_name, args),
                )
        if host.permission == "auto":
            return Verdict("allow", "")
        if confirm_risks:
            preview = (
                f"ssh:{host.id}: {str(args.get('command') or '').strip()}"
                if tool_name == "ssh_exec"
                else f"ssh:{host.id}: {args.get('direction')} {args.get('local_path')} -> {args.get('remote_path')}"
            )
            return Verdict(
                "confirm",
                preview,
                risk="ssh_host",
                target=tool_target(tool_name, args),
            )
        return Verdict("allow", "")

    def policy_refusal(self, tool_name: str, args: dict, tool=None) -> str | None:
        """Why a call is refused *before any confirmation*, or ``None``.

        Danger, explicit deny patterns, plan mode and ``--read-only`` are
        policy: they beat both ``--yes`` and a session-wide "always allow".
        """
        verdict = self.assess(tool_name, args, tool)
        return verdict.reason if verdict.kind == "refuse" else None

    async def check(self, tool_name: str, args: dict, tool=None) -> tuple[bool, str]:
        """Return ``(allowed, reason)``; reason is empty when allowed.

        An interactive gate hands the whole decision to its broker: the broker
        asks through the injected callback and remembers the "always" answers
        in its own grants. Everything below is the non-interactive policy.
        """
        if self._broker is not None:
            return await self._broker.check(tool_name, args, tool)
        verdict = self.assess(tool_name, args, tool)
        if verdict.kind == "refuse":
            return False, verdict.reason
        if verdict.kind == "confirm":
            hint = _hint_for(verdict, tool_name)
            return False, f"{verdict.reason}; {hint}" if hint else verdict.reason
        if matches_any(self.allow, tool_name) is not None:
            return True, ""
        if any(
            rule.action == "allow" and _rule_matches(rule, tool_name, args)
            for rule in self.rules
        ):
            return True, ""
        if tool_is_read_only(tool_name, tool, args):
            return True, ""
        if self._ssh_host_is_auto(tool_name, args):
            return True, ""
        if self.mode == "auto" or self.assume_yes:
            return True, ""
        return False, (
            f"permission denied for {tool_name!r}: this is a "
            "non-interactive run without --yes"
        )

    def _emit_decision(
        self,
        tool_name: str,
        decision: str,
        *,
        risk: str | None = None,
        rule: str | None = None,
        reason: str = "",
    ) -> dict:
        payload = {
            "tool": tool_name,
            "decision": decision,
            "risk": risk,
            "rule": rule,
            "reason": reason,
            "mode": self.mode,
        }
        cb = self.on_decision
        if cb is not None:
            try:
                cb(payload)
            except Exception:  # noqa: BLE001, S110 - audit callback must not crash policy gate
                pass
        return payload

    async def before_tool_call(
        self, tool_call: ToolCall | str, args: dict, tool=None
    ) -> dict | None:
        """Loop hook: ``{"block": True, "reason": ...}`` or ``None`` to allow.

        Accepts either a :class:`ToolCall` (the loop's hook contract) or a bare
        tool name, so tests and callers can reuse it directly. ``tool`` is the
        resolved tool object when the loop calls the hook.
        """
        if self._broker is not None:
            return await self._broker.before_tool_call(tool_call, args, tool)
        tool_name = tool_call.name if isinstance(tool_call, ToolCall) else str(tool_call)
        allowed, reason = await self.check(tool_name, args, tool)
        if allowed:
            matched_allow = next(
                (
                    r
                    for r in self.rules
                    if r.action == "allow" and _rule_matches(r, tool_name, args)
                ),
                None,
            )
            self._emit_decision(
                tool_name,
                "allow",
                risk="policy_rule" if matched_allow is not None else None,
                rule=matched_allow.name if matched_allow is not None else None,
            )
            return None
        verdict = self.assess(tool_name, args, tool)
        decision = "refuse" if verdict.kind == "refuse" else "confirm_deny"
        policy = self._emit_decision(
            tool_name, decision, risk=verdict.risk, rule=verdict.rule, reason=reason
        )
        if self.on_decision is not None:
            return {"block": True, "reason": reason, "policy": policy}
        return {"block": True, "reason": reason}


def build_permission_gate(
    *,
    interactive: bool,
    assume_yes: bool = False,
    allow_dangerous: bool = False,
    allow: list[str] | None = None,
    deny: list[str] | None = None,
    mode: str = DEFAULT_MODE,
    read_only: bool = False,
    policy: GuardPolicy | None = None,
    rules: Sequence = (),
) -> PermissionGate:
    """Build the gate every frontend uses, so policy wiring never drifts."""
    return PermissionGate(
        assume_yes=assume_yes,
        interactive=interactive,
        allow_dangerous=allow_dangerous,
        allow=allow,
        deny=deny,
        read_only=read_only,
        mode=mode,
        policy=policy,
        rules=rules,
    )


def build_broker_for(
    *,
    user_config,
    mode: str,
    read_only: bool = False,
    assume_yes: bool = False,
    allow_dangerous: bool = False,
    allow_outside: Sequence[str] = (),
    allow_destructive: bool = False,
    allow_protected: bool = False,
    cwd: Path | None = None,
) -> PermissionBroker:
    """Build the policy + gate + broker every frontend needs, in one place.

    Policy wiring used to be copied into each frontend, which is how the RPC
    ended up being the only one that forwarded ``read_only``. Frontends now
    supply only what is genuinely theirs: the mode, the CLI flags and (later)
    the confirm callback.
    """
    policy = GuardPolicy.from_config(
        user_config,
        cwd=cwd or Path.cwd(),
        allow_outside=list(allow_outside),
        allow_destructive=allow_destructive,
        allow_protected=allow_protected,
    )
    gate = build_permission_gate(
        assume_yes=assume_yes,
        interactive=False,
        allow_dangerous=allow_dangerous,
        allow=user_config.tool_allow,
        deny=user_config.tool_deny,
        mode=mode,
        read_only=read_only,
        policy=policy,
        rules=getattr(user_config, "policy_rules", ()),
    )
    return PermissionBroker.wrap(gate)


class PermissionBroker:
    """Interactive approval on top of PermissionGate.

    ``deny_all()`` is the headless/TUI fallback: reads pass, everything else is
    refused with a reason the model can see.
    """

    def __init__(self, gate=None) -> None:
        self._gate = gate or PermissionGate(assume_yes=False, interactive=False)
        self._confirm = None
        self._allowed: set[str] = set()
        #: Target-scoped "always" grants (paths / command prefixes).
        self._allowed_targets: set[str] = set()
        #: Targets a confirm-level risk was explicitly allowed for this session.
        self._risk_targets: set[str] = set()
        #: Optional audit callback notified on every policy decision.
        self.on_decision = None
        # Tool calls run concurrently; approval modals must not stack.
        self._confirm_lock = asyncio.Lock()
        #: The call a running confirm callback is asking about. ACP needs its
        #: id to answer ``session/request_permission`` against the same
        #: ``tool_call`` the client already saw; the callback signature predates
        #: that need, so the broker exposes it here while the callback runs.
        self.current_tool_call: ToolCall | None = None

    @classmethod
    def deny_all(cls) -> PermissionBroker:
        return cls()

    @classmethod
    def wrap(cls, gate) -> PermissionBroker:
        return cls(gate)

    @property
    def mode(self) -> str:
        return self._gate.mode

    @property
    def gate(self) -> PermissionGate:
        """The wrapped gate; policy inspection without broker ceremony."""
        return self._gate

    def set_mode(self, mode: str) -> None:
        self._gate.set_mode(mode)

    def set_confirm(self, callback) -> None:
        self._confirm = callback

    def allow_for_session(self, tool_name: str) -> None:
        self._allowed.add(tool_name)

    async def _ask(self, tool_call, name: str, arguments: dict, verdict):
        """Run the confirm callback with the current call exposed."""
        confirm = self._confirm
        if confirm is None:
            return "deny"
        async with self._confirm_lock:
            self.current_tool_call = (
                tool_call if isinstance(tool_call, ToolCall) else None
            )
            try:
                return await confirm(name, arguments, verdict)
            finally:
                self.current_tool_call = None

    def _emit_decision(
        self,
        tool_name: str,
        decision: str,
        *,
        verdict: Verdict | None = None,
        reason: str = "",
    ) -> dict:
        payload = {
            "tool": tool_name,
            "decision": decision,
            "risk": verdict.risk if verdict is not None else None,
            "rule": verdict.rule if verdict is not None else None,
            "reason": reason,
            "mode": self._gate.mode,
        }
        for cb in (self.on_decision, getattr(self._gate, "on_decision", None)):
            if cb is not None:
                try:
                    cb(payload)
                except Exception:  # noqa: BLE001, S110 - audit callback must not crash policy gate
                    pass
        return payload

    def _block(
        self,
        tool_name: str,
        decision: str,
        reason: str,
        *,
        verdict: Verdict | None = None,
    ) -> dict:
        policy = self._emit_decision(
            tool_name, decision, verdict=verdict, reason=reason
        )
        return {"block": True, "reason": reason, "policy": policy}

    async def before_tool_call(self, tool_call, arguments: dict, tool=None):
        name = (
            tool_call.name if isinstance(tool_call, ToolCall) else str(tool_call)
        )
        target = tool_target(name, arguments)
        if target is None and tool is not None:
            fp = getattr(tool, "risk_fingerprint", "") or ""
            if fp and name.startswith("mcp__"):
                target = f"mcp:{name}:{fp}"

        # Policy first: plan mode, deny patterns and catastrophic commands win
        # over a session-wide "always allow" grant.
        verdict = self._gate.assess(name, arguments, tool)
        if verdict.kind == "refuse":
            return self._block(name, "refuse", verdict.reason, verdict=verdict)
        if verdict.kind == "confirm":
            # Ask mode reaches here for every confirmable tier; auto reaches it
            # only for a credential read, which assess() never downgrades (a read
            # is silent and whatever it yields can be fetched out).
            risk_target = verdict.target or target
            if risk_target is not None and risk_target in self._risk_targets:
                self._emit_decision(name, "allow", verdict=verdict)
                return None
            if self._confirm is None:
                hint = _hint_for(verdict, name)
                reason = f"{verdict.reason}; {hint}" if hint else verdict.reason
                return self._block(name, "confirm_deny", reason, verdict=verdict)
            answer = await self._ask(tool_call, name, arguments, verdict)
            if answer is True or answer == "allow":
                self._emit_decision(name, "confirm_allow", verdict=verdict)
                return None
            if answer == "always":
                if risk_target is not None:
                    self._risk_targets.add(risk_target)
                self._emit_decision(name, "confirm_always", verdict=verdict)
                return None
            return self._block(name, "confirm_deny", f"denied by user: {name}", verdict=verdict)
        if target is not None and (
            target in self._allowed_targets
            or target_is_granted(name, arguments, self._allowed_targets)
        ):
            self._emit_decision(name, "allow", verdict=verdict)
            return None
        if tool_is_read_only(name, tool, arguments) or name in self._allowed:
            self._emit_decision(name, "allow", verdict=verdict)
            return None
        if matches_any(self._gate.allow, name) is not None:
            self._emit_decision(name, "allow", verdict=verdict)
            return None
        for rule in getattr(self._gate, "rules", ()):
            if rule.action == "allow" and _rule_matches(rule, name, arguments):
                self._emit_decision(
                    name,
                    "allow",
                    verdict=Verdict("allow", "", risk="policy_rule", rule=rule.name),
                )
                return None
        if self._gate.mode == "auto":
            self._emit_decision(name, "allow", verdict=verdict)
            return None
        if self._confirm is None:
            return self._block(
                name,
                "confirm_deny",
                (
                    f"permission denied for {name!r}: tool requires approval "
                    "(non-interactive run without --yes)"
                ),
                verdict=verdict,
            )
        answer = await self._ask(tool_call, name, arguments, verdict)
        if answer is True or answer == "allow":
            self._emit_decision(name, "confirm_allow", verdict=verdict)
            return None
        if answer == "always":
            if target is not None:
                self._allowed_targets.add(target)
            elif not expects_target(name):
                self.allow_for_session(name)
            self._emit_decision(name, "confirm_always", verdict=verdict)
            return None
        return self._block(name, "confirm_deny", f"denied by user: {name}", verdict=verdict)

    async def check(self, tool_name: str, args: dict, tool=None) -> tuple[bool, str]:
        """``(allowed, reason)`` for callers that used the gate's old shape."""
        verdict = await self.before_tool_call(tool_name, args, tool)
        if verdict is None:
            return True, ""
        return False, str(verdict.get("reason", ""))
