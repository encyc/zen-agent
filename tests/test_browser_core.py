"""Offline tests for zenagent.browser core modules (executable, profile, input_map, ws/cdp)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import stat
import struct
from pathlib import Path

import pytest

from zenagent.browser.cdp import CdpClient
from zenagent.browser.executable import (
    find_browser_executable,
    is_playwright_mcp_claimable,
)
from zenagent.browser.host import parse_current_tab_url
from zenagent.browser.input_map import (
    cdp_key_event,
    cdp_mouse_event,
    cdp_text_event,
    editing_commands_for,
)
from zenagent.browser.launcher import BrowserLaunchError, parse_devtools_stderr_line
from zenagent.browser.profile import acquire_profile

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


def _ws_server_frame(text: str) -> bytes:
    payload = text.encode("utf-8")
    head = bytearray([0x81])
    length = len(payload)
    if length < 126:
        head.append(length)
    elif length < 65536:
        head.append(126)
        head.extend(struct.pack("!H", length))
    else:
        head.append(127)
        head.extend(struct.pack("!Q", length))
    return bytes(head) + payload


async def _ws_read_client_text(reader: asyncio.StreamReader) -> str | None:
    try:
        head = await reader.readexactly(2)
    except asyncio.IncompleteReadError:
        return None
    opcode = head[0] & 0x0F
    masked = bool(head[1] & 0x80)
    length = head[1] & 0x7F
    if length == 126:
        (length,) = struct.unpack("!H", await reader.readexactly(2))
    elif length == 127:
        (length,) = struct.unpack("!Q", await reader.readexactly(8))
    mask = await reader.readexactly(4) if masked else b""
    payload = await reader.readexactly(length) if length else b""
    if masked:
        payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
    if opcode == 0x8:
        return None
    return payload.decode("utf-8", "replace")


def test_claimable_playwright_detection() -> None:
    assert is_playwright_mcp_claimable(["npx", "-y", "@playwright/mcp@latest"])
    assert is_playwright_mcp_claimable(["mcp-server-playwright"])
    assert is_playwright_mcp_claimable(["playwright-mcp", "--browser", "chromium"])
    assert not is_playwright_mcp_claimable(["npx", "-y", "agent-desktop", "mcp"])
    assert not is_playwright_mcp_claimable(
        ["npx", "-y", "@playwright/mcp@latest"],
        {"PLAYWRIGHT_MCP_CDP_ENDPOINT": "http://127.0.0.1:9222"},
    )
    assert not is_playwright_mcp_claimable(
        ["npx", "-y", "@playwright/mcp@latest", "--cdp-endpoint", "http://127.0.0.1:9222"]
    )
    assert not is_playwright_mcp_claimable(
        ["npx", "-y", "@playwright/mcp@latest", "--extension"]
    )
    assert not is_playwright_mcp_claimable(
        ["npx", "-y", "@playwright/mcp@latest", "--user-data-dir=/tmp/prof"]
    )
    assert not is_playwright_mcp_claimable(
        ["npx", "-y", "@playwright/mcp@latest", "--storage-state", "auth.json"]
    )
    assert not is_playwright_mcp_claimable(
        ["npx", "-y", "@playwright/mcp@latest", "--proxy-server=http://127.0.0.1:8080"]
    )
    assert not is_playwright_mcp_claimable(
        ["npx", "-y", "@playwright/mcp@latest", "--browser", "firefox"]
    )
    assert not is_playwright_mcp_claimable(
        ["npx", "-y", "@playwright/mcp@latest", "--browser=webkit"]
    )


def test_find_executable_priority_and_playwright_cache(tmp_path: Path) -> None:
    fake_override = tmp_path / "custom-chrome"
    fake_override.write_text("#!/bin/sh\n", encoding="utf-8")
    assert (
        find_browser_executable(
            env={"ZEN_BROWSER_EXECUTABLE": str(fake_override)},
            check_os_defaults=False,
        )
        == fake_override
    )
    assert (
        find_browser_executable(
            env={"ZEN_BROWSER_EXECUTABLE": str(tmp_path / "missing")},
            check_os_defaults=False,
        )
        is None
    )

    cache = tmp_path / "ms-playwright"
    # Higher version without INSTALLATION_COMPLETE should be ignored.
    incomplete = cache / "chromium-1200" / "chrome-mac-arm64"
    incomplete.mkdir(parents=True)
    (incomplete / "chrome").write_text("x", encoding="utf-8")

    # Complete headless shell fallback.
    hs_dir = cache / "chromium_headless_shell-1150" / "chrome-headless-shell-mac-arm64"
    hs_dir.mkdir(parents=True)
    (cache / "chromium_headless_shell-1150" / "INSTALLATION_COMPLETE").write_text("")
    hs_bin = hs_dir / "chrome-headless-shell"
    hs_bin.write_text("x", encoding="utf-8")

    assert (
        find_browser_executable(
            env={"PLAYWRIGHT_BROWSERS_PATH": str(cache)},
            platform_name="darwin",
            check_os_defaults=False,
        )
        == hs_bin
    )

    # Full chromium takes precedence over headless_shell.
    full_dir = cache / "chromium-1140" / "chrome-mac-arm64"
    full_dir.mkdir(parents=True)
    (cache / "chromium-1140" / "INSTALLATION_COMPLETE").write_text("")
    full_bin = full_dir / "chrome"
    full_bin.write_text("x", encoding="utf-8")

    assert (
        find_browser_executable(
            env={"PLAYWRIGHT_BROWSERS_PATH": str(cache)},
            platform_name="darwin",
            check_os_defaults=False,
        )
        == full_bin
    )


def test_profile_lock_and_temp_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("zenagent.browser.profile.zenagent_home", lambda: tmp_path / ".zen")
    project = tmp_path / "proj"
    project.mkdir()

    first = acquire_profile(project)
    assert not first.temp_profile
    assert first.user_data_dir.is_dir()
    assert stat.S_IMODE(first.user_data_dir.stat().st_mode) == 0o700

    second = acquire_profile(project)
    assert second.temp_profile
    assert second.user_data_dir != first.user_data_dir
    temp_path = second.user_data_dir
    assert temp_path.is_dir()

    second.release()
    assert not temp_path.exists()

    first.release()
    third = acquire_profile(project)
    assert not third.temp_profile
    assert third.user_data_dir == first.user_data_dir
    third.release()


def test_input_mapping_and_mac_commands() -> None:
    assert editing_commands_for("a", 4, platform_name="darwin") == ["selectAll"]
    assert editing_commands_for("z", 4 | 8, platform_name="darwin") == ["redo"]
    assert editing_commands_for("ArrowLeft", 8, platform_name="darwin") == [
        "moveLeftAndModifySelection"
    ]
    assert editing_commands_for("a", 2, platform_name="linux") == []

    key_cmd = cdp_key_event(
        event_type="down",
        key="a",
        code="KeyA",
        modifiers={"meta": True},
        platform_name="darwin",
    )
    assert key_cmd is not None
    assert key_cmd[0] == "Input.dispatchKeyEvent"
    assert key_cmd[1]["commands"] == ["selectAll"]
    assert key_cmd[1]["type"] == "rawKeyDown"

    wheel = cdp_mouse_event({"kind": "wheel", "x": 100, "y": 200, "deltaY": 120})
    assert wheel is not None
    assert wheel[1]["type"] == "mouseWheel"
    assert wheel[1]["deltaY"] == 120.0

    txt = cdp_text_event("你好世界")
    assert txt == ("Input.insertText", {"text": "你好世界"})


def test_parse_current_tab_url() -> None:
    sample = (
        "### Open tabs\n"
        "- 0: [Home](https://example.com/)\n"
        "- 1: (current) [Login](https://example.com/login?next=1)\n"
    )
    assert parse_current_tab_url(sample) == "https://example.com/login?next=1"
    assert parse_current_tab_url("no tabs here") is None


def test_parse_devtools_stderr_line() -> None:
    url = parse_devtools_stderr_line(
        "DevTools listening on ws://127.0.0.1:53472/devtools/browser/abc-123",
        53472,
    )
    assert url == "ws://127.0.0.1:53472/devtools/browser/abc-123"
    assert parse_devtools_stderr_line("unrelated log", 53472) is None
    with pytest.raises(BrowserLaunchError, match="mismatch"):
        parse_devtools_stderr_line(
            "DevTools listening on ws://127.0.0.1:9999/devtools/browser/abc",
            53472,
        )


@pytest.mark.asyncio
async def test_cdp_client_roundtrip_and_events() -> None:
    received: list[tuple[str, dict, str | None]] = []

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        raw = await reader.readuntil(b"\r\n\r\n")
        key = ""
        for line in raw.decode().split("\r\n"):
            if line.lower().startswith("sec-websocket-key:"):
                key = line.split(":", 1)[1].strip()
        accept = base64.b64encode(
            hashlib.sha1((key + _WS_GUID).encode("ascii")).digest()
        ).decode("ascii")
        writer.write(
            (
                "HTTP/1.1 101 Switching Protocols\r\n"
                "Upgrade: websocket\r\n"
                "Connection: Upgrade\r\n"
                f"Sec-WebSocket-Accept: {accept}\r\n\r\n"
            ).encode("ascii")
        )
        await writer.drain()
        while True:
            text = await _ws_read_client_text(reader)
            if text is None:
                break
            req = json.loads(text)
            if req["method"] == "Target.getTargets":
                writer.write(
                    _ws_server_frame(
                        json.dumps({"id": req["id"], "result": {"targetInfos": []}})
                    )
                )
                writer.write(
                    _ws_server_frame(
                        json.dumps(
                            {
                                "method": "Page.javascriptDialogOpening",
                                "sessionId": "s1",
                                "params": {"type": "alert", "message": "hi"},
                            }
                        )
                    )
                )
                await writer.drain()
        writer.close()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    async with server:
        client = await CdpClient.connect(f"ws://127.0.0.1:{port}/devtools/browser/test")
        got_event = asyncio.Event()

        def on_ev(method: str, params: dict, sid: str | None) -> None:
            received.append((method, params, sid))
            got_event.set()

        client.on_event(on_ev)
        res = await client.send("Target.getTargets")
        assert res == {"targetInfos": []}
        await asyncio.wait_for(got_event.wait(), timeout=2.0)
        assert received == [
            ("Page.javascriptDialogOpening", {"type": "alert", "message": "hi"}, "s1")
        ]
        await client.close()
