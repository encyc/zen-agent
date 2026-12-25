"""``zenagent doctor``: check the things that usually break a session.

Read-only and offline: no network probes, no model calls. It answers "did I set
up the environment correctly?" — keys present, catalog loadable, config parseable,
sessions writable, terminal interactive.
"""

from __future__ import annotations

import os
import platform
import re
import stat
import sys
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from zenagent import __version__, project, settings
from zenagent.agent.session import sessions_dir
from zenagent.config import UserConfig, apply_user_config, config_path, load_user_config
from zenagent.limits import describe
from zenagent.providers.catalog import load_catalog

__all__ = ["Check", "collect_checks", "collect_report", "run_doctor"]


@dataclass
class Check:
    """One diagnostic row.

    ``advisory`` marks a row that reports a fact without failing the run: a
    provider the user never configured is expected to have no key, so with a
    17-provider catalog treating each one as a failure would make ``zen
    doctor`` permanently red for everyone.
    """

    name: str
    ok: bool
    detail: str
    advisory: bool = False


_PLAINTEXT_KEY = re.compile(r'^\s*[A-Z][A-Z0-9_]*_API_KEY\s*=\s*".+"\s*$', re.MULTILINE)


def _check_secrets() -> Check:
    """Secrets belong in the app's store, not in a hand-edited config file."""
    problems: list[str] = []
    try:
        text = config_path().read_text(encoding="utf-8")
    except OSError:
        text = ""
    if _PLAINTEXT_KEY.search(text):
        problems.append(
            f"{config_path()} contains plaintext API keys (nothing reads them; "
            "set them in /settings instead)"
        )

    store = settings.settings_path()
    if store.is_file():
        mode = stat.S_IMODE(store.stat().st_mode)
        if mode & 0o077:
            problems.append(f"{store} is {oct(mode)}; run chmod 600")
        detail = f"{store} · {len(settings.describe()['keys'])} keys"
    else:
        detail = f"{store} · not created yet (set keys in /settings)"
    if settings.describe()["problem"]:
        problems.append(str(settings.describe()["problem"]))
    if problems:
        return Check("secrets", False, "; ".join(problems))
    return Check("secrets", True, detail)


def _check_policy(user_config: UserConfig) -> Check:
    """Offline lint of declarative [policy] rules and tool deny interactions."""
    import fnmatch

    rules = user_config.policy_rules
    shadowed: list[str] = []
    for rule in rules:
        if rule.action == "allow" and any(
            fnmatch.fnmatchcase(rule.tool, deny_pat) for deny_pat in user_config.tool_deny
        ):
            shadowed.append(rule.name)
    parts = [
        f"rules={len(rules)}",
        f"mcp_strict={'on' if user_config.policy_mcp_strict else 'off'}",
    ]
    if shadowed:
        parts.append(f"shadowed allow rules: {', '.join(shadowed)}")
    return Check("policy", True, " · ".join(parts))


def _check_sandbox() -> Check:
    from zenagent.tools.sandbox import sandbox_status

    info = sandbox_status()
    backend = info["sandbox_backend"] or "none"
    effective = info["sandbox_effective"] or "off"
    configured = info["sandbox_mode"] or "auto"
    env_override = info["sandbox_env_override"]
    parts = [f"mode={configured}", f"effective={effective}", f"backend={backend}"]
    if env_override:
        parts.append(f"ZENAGENT_SANDBOX={env_override}")
    if backend == "none" and sys.platform.startswith("linux"):
        parts.append("(install bubblewrap / bwrap to enable OS sandboxing)")
    ok = not (configured in ("workspace-write", "read-only") and backend == "none")
    return Check("sandbox", ok, " · ".join(parts), advisory=not ok and configured == "auto")


def _check_sessions_writable() -> Check:
    directory = sessions_dir()
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=directory, prefix=".doctor-", delete=True):
            pass
    except OSError as exc:
        return Check("sessions", False, f"{directory} is not writable ({exc})")
    detail = str(directory)
    legacy = project.legacy_sessions_dir()
    if legacy.is_dir():
        detail += f" · legacy {len(list(legacy.glob('*.jsonl')))}"
    return Check("sessions", True, detail)


def _check_skills() -> Check | None:
    """List diverged duplicate skills — what the startup warning only counts.

    Returns ``None`` when nothing is shadowed by a different copy, so a clean
    library adds no row.
    """
    from zenagent.skills import duplicate_skill_details

    details = duplicate_skill_details()
    if not details:
        return None
    shown = "; ".join(details[:5])
    more = f"; +{len(details) - 5} more" if len(details) > 5 else ""
    return Check(
        "skills",
        True,
        f"{len(details)} duplicate skills differ (earlier root wins): {shown}{more}",
        advisory=True,
    )


def _note_pinned_default_model(
    checks: list[Check], user_config: UserConfig, catalog: dict
) -> None:
    """Show the pinned form of a bare legacy ``default_model`` (doctor only).

    Startup stays quiet about it (2026-12-25): it resolves the same way every
    run, so it is not news. Doctor is where a user reads what it resolves to.
    """
    from zenagent.providers.catalog import ModelRefError, find_unique_model

    raw = (user_config.default_model or "").strip()
    if not raw or "/" in raw:
        return
    try:
        model = find_unique_model(catalog, raw)
    except (ModelRefError, KeyError, ValueError):
        return
    row = next((check for check in checks if check.name == "config"), None)
    if row is None:
        return
    row.detail += f" → {model.provider}/{model.id}"


def collect_checks(env: Mapping[str, str] | None = None) -> list[Check]:
    """Run every local check and return the rows in display order."""
    values = os.environ if env is None else env
    checks: list[Check] = [
        Check("python", sys.version_info >= (3, 11), sys.version.split()[0]),
        Check("zenagent", True, __version__),
    ]

    try:
        user_config = load_user_config()
        detail = user_config.default_model or "(no default_model)"
        project_config = project.project_config_path()
        suffix = f" + {project_config}" if project_config.is_file() else ""
        checks.append(Check("config", True, f"{config_path()}{suffix} · {detail}"))
        rows = describe(user_config.limits)
        if rows:
            checks.append(Check("limits", True, " · ".join(rows)))
    except ValueError as exc:
        user_config = UserConfig()
        checks.append(Check("config", False, str(exc)))

    warnings: list[str] = []
    try:
        catalog = apply_user_config(load_catalog(), user_config, warnings)
        providers = ", ".join(catalog)
        checks.append(Check("catalog", True, f"{len(catalog)} providers: {providers}"))
        _note_pinned_default_model(checks, user_config, catalog)
        for warning in warnings:
            checks.append(Check("catalog", True, warning))
    except Exception as exc:  # noqa: BLE001 - the point is to report, not raise
        catalog = {}
        checks.append(Check("catalog", False, f"cannot load: {exc}"))

    checks.append(_check_secrets())
    checks.append(_check_sessions_writable())
    skill_row = _check_skills()
    if skill_row is not None:
        checks.append(skill_row)
    checks.append(_check_sandbox())
    checks.append(_check_policy(user_config))

    for provider in catalog.values():
        # Settings (set in /settings) win; the environment is the fallback.
        stored = settings.get_api_key(provider.api_key_env) or values.get(
            provider.api_key_env
        )
        present = bool(stored)
        detail = provider.api_key_env + (" is set" if present else " is missing")
        # An unconfigured provider is not a broken install: with 17 providers
        # most keys will always be absent. Advisory, so doctor stays green.
        checks.append(
            Check(f"key:{provider.id}", present, detail, advisory=not present)
        )

    checks.append(
        Check(
            "terminal",
            True,
            "interactive" if sys.stdout.isatty() else "non-interactive (piped)",
        )
    )
    return checks


async def run_doctor(print_fn=print) -> int:
    """Print the checks and return 0 when everything passed, else 1."""
    checks = collect_checks()
    width = max(len(check.name) for check in checks)
    for check in checks:
        mark = "ok  " if check.ok else ("--  " if check.advisory else "FAIL")
        print_fn(f"{mark}  {check.name:<{width}}  {check.detail}")
    failures = [check for check in checks if not check.ok and not check.advisory]
    passed = len(checks) - len(failures)
    print_fn(f"\n{passed}/{len(checks)} checks passed")
    return 1 if failures else 0


def collect_report() -> str:
    """Doctor checks plus environment facts, with no credential values."""
    lines = [
        "zenagent diagnostics",
        f"version: {__version__}",
        f"python: {sys.version.split()[0]}",
        f"platform: {platform.platform()}",
        f"cwd: {Path.cwd()}",
        f"config: {config_path()}",
        "",
    ]
    for check in collect_checks():
        state = "ok  " if check.ok else "FAIL"
        lines.append(f"{state} {check.name}: {check.detail}")
    return "\n".join(lines) + "\n"
