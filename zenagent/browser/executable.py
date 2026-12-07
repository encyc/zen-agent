"""Browser executable discovery and Playwright MCP claimability checks.

Leaf module (stdlib only). Checks ``ZEN_BROWSER_EXECUTABLE``, OS Chrome/Chromium
installations, and Playwright's ``ms-playwright`` cache (full ``chromium-*``
first, then ``chromium_headless_shell-*``).
"""

from __future__ import annotations

import os
import re
import shutil
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path

__all__ = [
    "find_browser_executable",
    "is_playwright_mcp_claimable",
    "playwright_cache_dir",
]

_PLAYWRIGHT_MARKERS = (
    "@playwright/mcp",
    "mcp-server-playwright",
    "playwright-mcp",
)

_OPT_OUT_FLAGS = (
    "--cdp-endpoint",
    "--extension",
    "--user-data-dir",
    "--storage-state",
    "--proxy-server",
)

_NON_CHROMIUM_BROWSERS = frozenset({"firefox", "webkit", "safari"})

_CHROMIUM_SUBDIRS = (
    "chrome-mac-arm64",
    "chrome-mac",
    "chrome-linux64",
    "chrome-linux",
    "chrome-win64",
    "chrome-win",
)

_CHROMIUM_BINARIES = (
    "Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
    "Chromium.app/Contents/MacOS/Chromium",
    "chrome",
    "chrome.exe",
)

_HEADLESS_SHELL_SUBDIRS = (
    "chrome-headless-shell-mac-arm64",
    "chrome-headless-shell-mac",
    "chrome-headless-shell-linux64",
    "chrome-headless-shell-linux",
    "chrome-headless-shell-win64",
    "chrome-headless-shell-win",
)

_HEADLESS_SHELL_BINARIES = (
    "chrome-headless-shell",
    "headless_shell",
    "chrome-headless-shell.exe",
)

_REV_RE = re.compile(r"^[a-z_]+-(\d+)$")


def _flag_value(args: Sequence[str], flag: str) -> str | None:
    prefix = f"{flag}="
    for idx, token in enumerate(args):
        if token == flag and idx + 1 < len(args):
            return args[idx + 1]
        if token.startswith(prefix):
            return token[len(prefix) :]
    return None


def _has_flag(args: Sequence[str], flag: str) -> bool:
    prefix = f"{flag}="
    return any(token == flag or token.startswith(prefix) for token in args)


def is_playwright_mcp_claimable(
    command: Sequence[str] | None,
    env: Mapping[str, str] | None = None,
) -> bool:
    """True when a stdio MCP config is a default Chromium Playwright MCP server.

    Any explicit user arrangement (custom CDP endpoint, extension mode,
    user-data-dir, storage-state, proxy-server, or non-Chromium browser) opts
    out so zen never breaks or silently overrides the user's configuration.
    """
    if not command:
        return False
    if not any(marker in token for token in command for marker in _PLAYWRIGHT_MARKERS):
        return False
    if env and env.get("PLAYWRIGHT_MCP_CDP_ENDPOINT", "").strip():
        return False
    if any(_has_flag(command, flag) for flag in _OPT_OUT_FLAGS):
        return False
    browser_arg = _flag_value(command, "--browser")
    return not (
        browser_arg is not None
        and browser_arg.strip().lower() in _NON_CHROMIUM_BROWSERS
    )


def playwright_cache_dir(
    *,
    platform_name: str | None = None,
    env: Mapping[str, str] | None = None,
    home: Path | None = None,
) -> Path:
    """Platform-specific ``ms-playwright`` browser cache directory."""
    plat = platform_name or sys.platform
    mapping = os.environ if env is None else env
    override = mapping.get("PLAYWRIGHT_BROWSERS_PATH", "").strip()
    if override and override != "0":
        return Path(override).expanduser()
    base_home = Path.home() if home is None else home
    if plat == "darwin":
        return base_home / "Library" / "Caches" / "ms-playwright"
    if plat == "win32":
        local = mapping.get("LOCALAPPDATA", "").strip()
        base = Path(local) if local else base_home / "AppData" / "Local"
        return base / "ms-playwright"
    return base_home / ".cache" / "ms-playwright"


def _os_default_candidates(
    *,
    platform_name: str,
    env: Mapping[str, str],
) -> list[Path]:
    if platform_name == "darwin":
        return [
            Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            Path("/Applications/Chromium.app/Contents/MacOS/Chromium"),
        ]
    if platform_name == "win32":
        roots = [
            env.get("PROGRAMFILES", ""),
            env.get("PROGRAMFILES(X86)", ""),
            env.get("LOCALAPPDATA", ""),
        ]
        return [
            Path(root) / "Google" / "Chrome" / "Application" / "chrome.exe"
            for root in roots
            if root.strip()
        ]
    found: list[Path] = []
    for name in ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser"):
        resolved = shutil.which(name)
        if resolved:
            found.append(Path(resolved))
    return found


def _highest_cache_binary(
    cache_root: Path,
    prefix: str,
    subdirs: Sequence[str],
    binaries: Sequence[str],
) -> Path | None:
    if not cache_root.is_dir():
        return None
    candidates: list[tuple[int, Path]] = []
    try:
        entries = list(cache_root.iterdir())
    except OSError:
        return None
    for entry in entries:
        if not entry.is_dir() or not entry.name.startswith(prefix):
            continue
        match = _REV_RE.match(entry.name)
        if not match or not (entry / "INSTALLATION_COMPLETE").exists():
            continue
        candidates.append((int(match.group(1)), entry))
    candidates.sort(key=lambda item: item[0], reverse=True)
    for _, revision_dir in candidates:
        for subdir in subdirs:
            inner = revision_dir / subdir
            if not inner.is_dir():
                continue
            for rel_bin in binaries:
                exe = inner / rel_bin
                if exe.is_file():
                    return exe
    return None


def find_browser_executable(
    *,
    env: Mapping[str, str] | None = None,
    platform_name: str | None = None,
    home: Path | None = None,
    check_os_defaults: bool = True,
) -> Path | None:
    """Locate a Chrome/Chromium executable, or ``None`` if unavailable."""
    mapping = os.environ if env is None else env
    plat = platform_name or sys.platform

    explicit = mapping.get("ZEN_BROWSER_EXECUTABLE", "").strip()
    if explicit:
        path = Path(explicit).expanduser()
        return path if path.is_file() else None

    if check_os_defaults:
        for candidate in _os_default_candidates(platform_name=plat, env=mapping):
            if candidate.is_file():
                return candidate

    cache_root = playwright_cache_dir(platform_name=plat, env=mapping, home=home)
    full = _highest_cache_binary(
        cache_root, "chromium-", _CHROMIUM_SUBDIRS, _CHROMIUM_BINARIES
    )
    if full is not None:
        return full
    return _highest_cache_binary(
        cache_root,
        "chromium_headless_shell-",
        _HEADLESS_SHELL_SUBDIRS,
        _HEADLESS_SHELL_BINARIES,
    )
