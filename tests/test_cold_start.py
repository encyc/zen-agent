"""Cold-start end-to-end smoke tests simulating a brand-new machine.

Unlike unit tests that inherit ``app_env`` (fake API keys and pre-seeded
config), these tests spawn a real ``zenagent.cli.rpc`` child process against
an empty HOME/USERPROFILE, zero API keys, zero ``~/.zenagent`` files, and a
fresh non-git workspace with non-ASCII characters. Runs on Linux, macOS, and
Windows in CI so first-launch initialization regressions cannot ship again.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path


def _clean_machine_env(home: Path) -> dict[str, str]:
    """Strip every provider key and ZENAGENT_* override; isolate HOME/USERPROFILE."""
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.endswith("_API_KEY")
        and not key.startswith("ZENAGENT_")
        and key not in ("XDG_CONFIG_HOME", "XDG_DATA_HOME")
    }
    env["HOME"] = str(home)
    env["USERPROFILE"] = str(home)
    env["XDG_CONFIG_HOME"] = str(home / ".config")
    env["XDG_DATA_HOME"] = str(home / ".local" / "share")
    if sys.platform == "win32":
        env["APPDATA"] = str(home / "AppData" / "Roaming")
        env["LOCALAPPDATA"] = str(home / "AppData" / "Local")
    return env


def _parse_frames(stdout: str) -> dict[str, dict]:
    by_id: dict[str, dict] = {}
    for line in stdout.splitlines():
        line = line.strip()
        if not line:
            continue
        frame = json.loads(line)
        if isinstance(frame, dict) and isinstance(frame.get("id"), str):
            by_id[frame["id"]] = frame
    return by_id


def test_cold_start_desktop_first_paint_on_brand_new_machine(tmp_path: Path):
    """Real subprocess boot: empty HOME, no API keys, non-ASCII non-git cwd."""
    fresh_home = tmp_path / "fresh-home"
    fresh_home.mkdir()
    workspace = tmp_path / "全新工作区"
    workspace.mkdir()
    (workspace / "说明.txt").write_text("你好 ZenAgent\n", encoding="utf-8")

    requests = [
        {"type": "hello", "id": "b1"},
        {"type": "status", "id": "b2"},
        {"type": "transcript", "id": "b3"},
        {"type": "models", "id": "b4"},
        {"type": "commands", "id": "b5"},
        {"type": "prefs", "id": "b6"},
        {"type": "session", "op": "list", "scope": "all", "id": "b7"},
        {"type": "secrets", "op": "list", "id": "b8"},
        {"type": "git_changes", "id": "b9"},
        {"type": "fs_list", "id": "b10"},
        {"type": "shutdown", "id": "b11"},
    ]
    payload = "\n".join(json.dumps(req, ensure_ascii=False) for req in requests) + "\n"

    completed = subprocess.run(
        [sys.executable, "-m", "zenagent", "rpc", "--no-mcp", "--cwd", str(workspace)],
        input=payload,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=_clean_machine_env(fresh_home),
        timeout=60,
        check=False,
    )

    assert completed.returncode == 0, (
        f"cold-start zen rpc exited {completed.returncode}\n"
        f"stderr:\n{completed.stderr}\nstdout:\n{completed.stdout}"
    )

    by_id = _parse_frames(completed.stdout)
    for req in requests[:-1]:
        req_id = str(req["id"])
        assert req_id in by_id, f"missing response for {req}"
        frame = by_id[req_id]
        assert frame.get("type") == "result" and frame.get("ok") is True, (
            f"first-paint op {req} failed: {frame}"
        )

    assert isinstance(by_id["b1"]["protocol_version"], int)
    assert by_id["b1"]["protocol_version"] >= 4
    # Missing API key surfaces as a non-fatal status banner instead of crashing boot.
    assert "missing API key" in by_id["b2"].get("last_error", "")
    # Sandbox defaults to auto and degrades cleanly when no OS backend exists (e.g. Windows).
    assert by_id["b6"]["sandbox_mode"] == "auto"
    assert by_id["b6"]["sandbox_effective"] in ("workspace-write", "off")
    # Non-git directory degrades cleanly instead of raising.
    assert by_id["b9"]["changes"]["is_repo"] is False
    # Non-ASCII file listing survives JSONL round-trip cleanly.
    names = [entry["name"] for entry in by_id["b10"]["entries"]]
    assert "说明.txt" in names


def test_cold_start_desktop_shell_boots_with_no_model(tmp_path: Path):
    """The desktop spawns ``--no-default-model``: a brand-new machine boots
    with NO model selected, paints cleanly (no missing-key banner, no model
    named), and a first prompt fails with the classified headline instead of
    leaking an exception or silently claiming the catalog default."""
    fresh_home = tmp_path / "fresh-home"
    fresh_home.mkdir()
    workspace = tmp_path / "proj"
    workspace.mkdir()

    requests = [
        {"type": "hello", "id": "d1"},
        {"type": "status", "id": "d2"},
        {"type": "models", "id": "d3"},
        {"type": "prompt", "id": "d4", "text": "你好"},
        {"type": "transcript", "id": "d5"},
        {"type": "shutdown", "id": "d6"},
    ]
    payload = "\n".join(json.dumps(req, ensure_ascii=False) for req in requests) + "\n"

    completed = subprocess.run(
        [
            sys.executable, "-m", "zenagent", "rpc",
            "--no-mcp", "--no-skills", "--no-templates",
            "--no-default-model", "--cwd", str(workspace),
        ],
        input=payload,
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=_clean_machine_env(fresh_home),
        timeout=60,
        check=False,
    )

    assert completed.returncode == 0, (
        f"desktop cold-start zen rpc exited {completed.returncode}\n"
        f"stderr:\n{completed.stderr}\nstdout:\n{completed.stdout}"
    )

    by_id = _parse_frames(completed.stdout)
    assert by_id["d1"].get("ok") is True
    # First paint is clean: no model, no banner, nothing claims current.
    assert by_id["d2"]["model"] == ""
    assert by_id["d2"]["model_ref"] == ""
    assert by_id["d2"]["last_error"] == ""
    assert not [row for row in by_id["d3"]["models"] if row.get("current")]
    # The prompt fails through the provider-failure contract; the wire's
    # evidence channel stays raw, but nothing leaks a header/transport crash.
    assert by_id["d4"]["ok"] is False
    assert by_id["d4"]["termination"] == "error"
    assert "Bearer" not in by_id["d4"]["error"]
    # The user's message is kept in the transcript.
    assert by_id["d5"]["ok"] is True
    kinds = [node.get("kind") for node in by_id["d5"]["transcript"]]
    assert "user" in kinds


def test_cold_start_settings_key_entry_heals_live_sidecar(tmp_path: Path):
    """After keyless cold start, saving a key via secrets.set heals the live session."""
    fresh_home = tmp_path / "fresh-home"
    fresh_home.mkdir()
    workspace = tmp_path / "proj"
    workspace.mkdir()

    # Step 1: discover which provider env var the default model asks for.
    probe_requests = [
        {"type": "hello", "id": "h1"},
        {"type": "secrets", "op": "list", "id": "k_list"},
        {"type": "shutdown", "id": "q1"},
    ]
    probe = subprocess.run(
        [sys.executable, "-m", "zenagent", "rpc", "--no-mcp", "--cwd", str(workspace)],
        input="\n".join(json.dumps(r) for r in probe_requests) + "\n",
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=_clean_machine_env(fresh_home),
        timeout=60,
        check=False,
    )
    assert probe.returncode == 0, probe.stderr
    probe_frames = _parse_frames(probe.stdout)
    current_row = next(
        row for row in probe_frames["k_list"]["model_providers"] if row.get("current")
    )
    env_name = str(current_row["env"])

    # Step 2: cold-start again, save that key via RPC, and confirm status clears last_error.
    heal_requests = [
        {"type": "hello", "id": "h2"},
        {"type": "status", "id": "s_before"},
        {
            "type": "secrets",
            "op": "set",
            "id": "k_set",
            "name": env_name,
            "value": "sk-cold-start-test",
        },
        {"type": "status", "id": "s_after"},
        {"type": "shutdown", "id": "q2"},
    ]
    healed = subprocess.run(
        [sys.executable, "-m", "zenagent", "rpc", "--no-mcp", "--cwd", str(workspace)],
        input="\n".join(json.dumps(r) for r in heal_requests) + "\n",
        capture_output=True,
        text=True,
        encoding="utf-8",
        env=_clean_machine_env(fresh_home),
        timeout=60,
        check=False,
    )
    assert healed.returncode == 0, healed.stderr
    frames = _parse_frames(healed.stdout)
    assert env_name in frames["s_before"].get("last_error", "")
    assert frames["k_set"]["ok"] is True
    assert frames["s_after"].get("last_error", "") == ""
    assert (fresh_home / ".zenagent" / "settings.json").is_file()
