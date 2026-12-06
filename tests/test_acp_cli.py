"""The `zen acp` process: real pipes, first frame, session round trip."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading


def _send(proc: subprocess.Popen, message: dict) -> None:
    assert proc.stdin is not None
    proc.stdin.write(json.dumps(message) + "\n")
    proc.stdin.flush()


def _read_frame(proc: subprocess.Popen, timeout: float = 20.0) -> dict:
    assert proc.stdout is not None
    frames: queue.Queue[str] = queue.Queue()

    def read() -> None:
        frames.put(proc.stdout.readline())

    threading.Thread(target=read, daemon=True).start()
    line = frames.get(timeout=timeout)
    return json.loads(line)


def _read_response(proc: subprocess.Popen, expected_id: int, timeout: float = 20.0) -> dict:
    """Read frames until the JSON-RPC response matching ``expected_id`` arrives."""
    for _ in range(20):
        frame = _read_frame(proc, timeout=timeout)
        if frame.get("id") == expected_id:
            return frame
    raise AssertionError(f"response for id={expected_id} did not arrive")


def test_acp_first_frame_is_json_and_session_round_trips(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    env = os.environ.copy()
    env.update(
        {
            "HOME": str(home),
            "XDG_CONFIG_HOME": str(home / ".config"),
            "XDG_DATA_HOME": str(home / ".local" / "share"),
            "DEEPSEEK_API_KEY": "test-key",
            "NO_COLOR": "1",
        }
    )
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "zenagent.cli.main",
            "acp",
            "--no-mcp",
            "--no-skills",
            "--no-templates",
            "--no-context-files",
        ],
        cwd=tmp_path,
        env=env,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        _send(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": 1, "clientCapabilities": {}},
            },
        )
        first = _read_frame(proc)
        assert first["jsonrpc"] == "2.0"
        assert first["id"] == 1
        assert first["result"]["protocolVersion"] == 1

        _send(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "session/new",
                "params": {"cwd": str(tmp_path), "mcpServers": []},
            },
        )
        new = _read_response(proc, 2)
        session_id = new["result"]["sessionId"]
        assert session_id

        _send(
            proc,
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "session/close",
                "params": {"sessionId": session_id},
            },
        )
        closed = _read_response(proc, 3)
        assert closed["id"] == 3
        assert closed["result"] == {}
    finally:
        assert proc.stdin is not None
        proc.stdin.close()
        try:
            code = proc.wait(timeout=20)
        except subprocess.TimeoutExpired:
            proc.kill()
            code = proc.wait()
    assert code == 0, proc.stderr.read() if proc.stderr else ""
