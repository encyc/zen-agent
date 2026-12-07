"""Offline tests for BrowserHost: fake Chrome + fake CDP server, takeover, recovery, fallback."""

from __future__ import annotations

import asyncio
import json
import socket
import stat
import sys
from pathlib import Path
from typing import Any

import pytest

from zenagent.agent.protocol import AbortToken
from zenagent.browser.host import BrowserHost
from zenagent.browser.launcher import pick_free_port

_FAKE_CHROME_SCRIPT = '''#!{python}
import base64, hashlib, json, os, signal, socket, struct, sys, threading, time

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
port = 0
user_data_dir = ""
for arg in sys.argv[1:]:
    if arg.startswith("--remote-debugging-port="):
        port = int(arg.split("=", 1)[1])
    elif arg.startswith("--user-data-dir="):
        user_data_dir = arg.split("=", 1)[1]

if os.environ.get("FAKE_CHROME_FAIL") == "1":
    sys.stderr.write("simulated launch crash\\n")
    sys.exit(2)

sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
try:
    sock.bind(("127.0.0.1", port))
except OSError as exc:
    sys.stderr.write(f"bind failed: {{exc}}\\n")
    sys.exit(3)
sock.listen(5)

reported_port = int(os.environ.get("FAKE_CHROME_REPORT_PORT", str(port)))
with open(os.path.join(user_data_dir, "DevToolsActivePort"), "w", encoding="utf-8") as fh:
    fh.write(f"{{reported_port}}\\n/devtools/browser/fake\\n")

stop_event = threading.Event()
signal.signal(signal.SIGTERM, lambda *_: stop_event.set())

def ws_send(conn, obj):
    payload = json.dumps(obj).encode("utf-8")
    head = bytearray([0x81])
    if len(payload) < 126:
        head.append(len(payload))
    elif len(payload) < 65536:
        head.append(126)
        head.extend(struct.pack("!H", len(payload)))
    else:
        head.append(127)
        head.extend(struct.pack("!Q", len(payload)))
    conn.sendall(bytes(head) + payload)

def read_exact(conn, n):
    buf = bytearray()
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            return None
        buf.extend(chunk)
    return bytes(buf)

def handle_conn(conn):
    buf = b""
    while b"\\r\\n\\r\\n" not in buf:
        chunk = conn.recv(4096)
        if not chunk:
            return
        buf += chunk
    key = ""
    for line in buf.decode("latin-1").split("\\r\\n"):
        if line.lower().startswith("sec-websocket-key:"):
            key = line.split(":", 1)[1].strip()
    accept = base64.b64encode(hashlib.sha1((key + GUID).encode("ascii")).digest()).decode("ascii")
    conn.sendall(
        (
            "HTTP/1.1 101 Switching Protocols\\r\\n"
            "Upgrade: websocket\\r\\n"
            "Connection: Upgrade\\r\\n"
            f"Sec-WebSocket-Accept: {{accept}}\\r\\n\\r\\n"
        ).encode("ascii")
    )
    log_path = os.environ.get("FAKE_CHROME_LOG", "")
    while not stop_event.is_set():
        head = read_exact(conn, 2)
        if not head:
            break
        opcode = head[0] & 0x0F
        masked = bool(head[1] & 0x80)
        length = head[1] & 0x7F
        if length == 126:
            length = struct.unpack("!H", read_exact(conn, 2))[0]
        elif length == 127:
            length = struct.unpack("!Q", read_exact(conn, 8))[0]
        mask = read_exact(conn, 4) if masked else b""
        payload = read_exact(conn, length) if length else b""
        if payload is None:
            break
        if masked:
            payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        if opcode == 0x8:
            break
        msg = json.loads(payload.decode("utf-8"))
        if log_path:
            with open(log_path, "a", encoding="utf-8") as logf:
                logf.write(json.dumps(msg) + "\\n")
        mid = msg.get("id")
        method = msg.get("method")
        params = msg.get("params") or {{}}
        if method == "Target.getTargets":
            ws_send(conn, {{
                "id": mid,
                "result": {{
                    "targetInfos": [
                        {{"targetId": "p1", "type": "page", "url": "https://example.com/", "title": "Example"}},
                        {{"targetId": "p2", "type": "page", "url": "https://example.com/login", "title": "Login"}},
                        {{"targetId": "sw1", "type": "service_worker", "url": "https://example.com/sw.js", "title": ""}},
                    ]
                }}
            }})
        elif method == "Target.attachToTarget":
            tid = params.get("targetId", "p1")
            ws_send(conn, {{"id": mid, "result": {{"sessionId": f"sid-{{tid}}"}}}})
        elif method == "Page.startScreencast":
            ws_send(conn, {{"id": mid, "result": {{}}}})
            sid = msg.get("sessionId")
            for seq in (1, 2, 3):
                ws_send(conn, {{
                    "method": "Page.screencastFrame",
                    "sessionId": sid,
                    "params": {{
                        "data": base64.b64encode(f"jpeg-{{seq}}".encode()).decode("ascii"),
                        "metadata": {{"deviceWidth": 1280, "deviceHeight": 800}},
                        "sessionId": seq,
                    }},
                }})
        else:
            ws_send(conn, {{"id": mid, "result": {{}}}})
    conn.close()

sock.settimeout(0.2)
while not stop_event.is_set():
    try:
        conn, _ = sock.accept()
    except TimeoutError:
        continue
    except OSError:
        break
    threading.Thread(target=handle_conn, args=(conn,), daemon=True).start()
sock.close()
'''


def _make_fake_chrome(tmp_path: Path) -> Path:
    script = tmp_path / "fake-chrome.py"
    script.write_text(_FAKE_CHROME_SCRIPT.format(python=sys.executable), encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


@pytest.mark.asyncio
async def test_browser_host_lazy_start_screencast_takeover_and_tab_follow(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("zenagent.browser.profile.zenagent_home", lambda: tmp_path / ".zen")
    log_path = tmp_path / "cdp.jsonl"
    monkeypatch.setenv("FAKE_CHROME_LOG", str(log_path))
    fake_chrome = _make_fake_chrome(tmp_path)

    events: list[dict[str, Any]] = []
    host = BrowserHost(
        project_root=tmp_path,
        claimed_server="playwright",
        executable=fake_chrome,
        emit=events.append,
        fps=50.0,
        watch_lease_s=60.0,
        idle_timeout_s=60.0,
    )
    try:
        assert host.state_wire()["phase"] == "off"
        await host.before_call("playwright", "browser_navigate")
        assert host.is_live
        assert host.state_wire()["phase"] == "live"
        assert host.state_wire()["url"] == "https://example.com/"

        # Watch starts screencast and delivers frames.
        host.watch()
        for _ in range(40):
            if any(ev.get("kind") == "frame" for ev in events):
                break
            await asyncio.sleep(0.02)
        frames = [ev for ev in events if ev.get("kind") == "frame"]
        assert len(frames) >= 1
        assert frames[-1]["width"] == 1280

        # Takeover blocks agent tool calls until released, and forwards input.
        host.set_takeover(True)
        host.enqueue_pointer_events(
            [{"kind": "move", "x": 10, "y": 20}, {"kind": "down", "x": 10, "y": 20}]
        )
        host.enqueue_text("你好")

        call_task = asyncio.create_task(host.before_call("playwright", "browser_click"))
        await asyncio.sleep(0.05)
        assert not call_task.done()
        assert host.state_wire()["waiting_calls"] == 1

        host.set_takeover(False)
        await asyncio.wait_for(call_task, timeout=2.0)
        assert host.state_wire()["waiting_calls"] == 0

        # Tab follow via Playwright MCP Open tabs result text.
        host.after_call(
            "playwright",
            "browser_tabs",
            "### Open tabs\n- 0: [Example](https://example.com/)\n"
            "- 1: (current) [Login](https://example.com/login)\n",
        )
        for _ in range(40):
            if host.state_wire().get("url") == "https://example.com/login":
                break
            await asyncio.sleep(0.02)
        assert host.state_wire().get("url") == "https://example.com/login"

        # Verify input reached fake Chrome CDP.
        for _ in range(40):
            if log_path.exists() and "Input.insertText" in log_path.read_text(encoding="utf-8"):
                break
            await asyncio.sleep(0.02)
        cdp_lines = [json.loads(line) for line in log_path.read_text(encoding="utf-8").splitlines()]
        methods = [entry["method"] for entry in cdp_lines]
        assert "Input.dispatchMouseEvent" in methods
        assert "Input.insertText" in methods

        # Unwatch stops streaming.
        host.unwatch()
        await asyncio.sleep(0.06)
        count_after_unwatch = len([ev for ev in events if ev.get("kind") == "frame"])
        await asyncio.sleep(0.06)
        assert len([ev for ev in events if ev.get("kind") == "frame"]) == count_after_unwatch
    finally:
        await host.close()


@pytest.mark.asyncio
async def test_takeover_abort_and_concurrent_ensure_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("zenagent.browser.profile.zenagent_home", lambda: tmp_path / ".zen")
    fake_chrome = _make_fake_chrome(tmp_path)
    host = BrowserHost(
        project_root=tmp_path,
        claimed_server="playwright",
        executable=fake_chrome,
    )
    try:
        # Concurrent before_call must serialize startup and launch only one Chrome.
        await asyncio.gather(
            host.before_call("playwright", "t1"),
            host.before_call("playwright", "t2"),
        )
        assert host.is_live
        first_pid = host._chrome.pid if host._chrome else None
        assert first_pid is not None

        # Abort interrupts waiting tool call immediately.
        host.set_takeover(True)
        token = AbortToken()
        waiter = asyncio.create_task(host.before_call("playwright", "t3", abort=token))
        await asyncio.sleep(0.03)
        token.abort()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(waiter, timeout=1.0)
        assert host.state_wire()["waiting_calls"] == 0
    finally:
        await host.close()


@pytest.mark.asyncio
async def test_port_in_use_rotation_and_auto_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("zenagent.browser.profile.zenagent_home", lambda: tmp_path / ".zen")
    fake_chrome = _make_fake_chrome(tmp_path)

    # Occupy the initial port.
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    occupied_port = blocker.getsockname()[1]

    restarted_ports: list[int] = []

    async def restart_mcp(new_port: int) -> bool:
        restarted_ports.append(new_port)
        return True

    host = BrowserHost(
        project_root=tmp_path,
        claimed_server="playwright",
        port=occupied_port,
        executable=fake_chrome,
        restart_mcp=restart_mcp,
        port_retry_delay_s=0.01,
        port_retry_attempts=2,
        port_rotate_rounds=2,
    )
    try:
        ok = await host.ensure_ready()
        assert ok
        assert len(restarted_ports) == 1
        assert host.port == restarted_ports[0]
        assert host.port != occupied_port
    finally:
        await host.close()
        blocker.close()

    # Total launch failure triggers auto-fallback callback and marks unavailable.
    monkeypatch.setenv("FAKE_CHROME_FAIL", "1")
    fallback_called = False

    async def fallback_mcp() -> bool:
        nonlocal fallback_called
        fallback_called = True
        return True

    host2 = BrowserHost(
        project_root=tmp_path,
        claimed_server="playwright",
        port=pick_free_port(),
        executable=fake_chrome,
        fallback_mcp=fallback_mcp,
        port_retry_delay_s=0.01,
        port_retry_attempts=1,
        port_rotate_rounds=0,
    )
    try:
        await host2.before_call("playwright", "browser_navigate")
        assert fallback_called
        assert host2.state_wire()["phase"] == "unavailable"
    finally:
        await host2.close()


@pytest.mark.asyncio
async def test_session_switch_closes_chrome_and_releases_profile_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("zenagent.browser.profile.zenagent_home", lambda: tmp_path / ".zen")
    fake_chrome = _make_fake_chrome(tmp_path)
    host = BrowserHost(
        project_root=tmp_path,
        claimed_server="playwright",
        executable=fake_chrome,
    )
    try:
        await host.ensure_ready()
        assert host.is_live
        host.set_takeover(True)
        await host.on_session_switch()
        assert not host.is_live
        assert not host.takeover
        assert host.state_wire()["phase"] == "off"
        # Profile lock must be released so another host can claim durable profile.
        host2 = BrowserHost(
            project_root=tmp_path,
            claimed_server="playwright",
            executable=fake_chrome,
        )
        try:
            await host2.ensure_ready()
            assert not host2.state_wire().get("temp_profile", False)
        finally:
            await host2.close()
    finally:
        await host.close()
