"""ACP permission bridge: option kinds and outcome mapping."""

from pathlib import Path

from zenagent.cli.acp.permissions import ask_permission, permission_options


class FakeConnection:
    def __init__(self, outcome):
        self.outcome = outcome
        self.calls = []
        self.kwargs = []

    async def request(self, method, params, **kwargs):
        self.calls.append((method, params))
        self.kwargs.append(kwargs)
        return {"outcome": self.outcome}


def test_options_include_scope_and_kinds():
    options = permission_options("bash", {"command": "rm -rf build"})
    assert [o["kind"] for o in options] == [
        "allow_once",
        "allow_always",
        "reject_once",
    ]
    assert "bash" in options[1]["name"]


async def test_allow_once_maps_to_allow(tmp_path):
    conn = FakeConnection({"outcome": "selected", "optionId": "allow_once"})
    answer = await ask_permission(
        conn,
        session_id="s1",
        cwd=tmp_path,
        tool_call_id="c1",
        tool_name="bash",
        arguments={"command": "ls"},
        verdict=None,
    )
    assert answer == "allow"
    method, params = conn.calls[0]
    assert method == "session/request_permission"
    assert conn.kwargs[0].get("scope") == "s1"
    assert params["toolCall"]["toolCallId"] == "c1"
    assert params["options"][0]["kind"] == "allow_once"


async def test_allow_always_maps_to_always(tmp_path):
    conn = FakeConnection({"outcome": "selected", "optionId": "allow_always"})
    answer = await ask_permission(
        conn,
        session_id="s1",
        cwd=tmp_path,
        tool_call_id="c1",
        tool_name="bash",
        arguments={"command": "ls"},
        verdict=None,
    )
    assert answer == "always"


async def test_reject_and_cancelled_map_to_deny(tmp_path):
    for outcome in (
        {"outcome": "selected", "optionId": "reject_once"},
        {"outcome": "cancelled"},
    ):
        conn = FakeConnection(outcome)
        answer = await ask_permission(
            conn,
            session_id="s1",
            cwd=tmp_path,
            tool_call_id="c1",
            tool_name="bash",
            arguments={"command": "ls"},
            verdict=None,
        )
        assert answer == "deny"


async def test_locations_are_absolute(tmp_path):
    conn = FakeConnection({"outcome": "selected", "optionId": "allow_once"})
    await ask_permission(
        conn,
        session_id="s1",
        cwd=tmp_path,
        tool_call_id="c1",
        tool_name="write_file",
        arguments={"path": "a.txt", "content": "x"},
        verdict=None,
    )
    locations = conn.calls[0][1]["toolCall"]["locations"]
    assert locations == [{"path": str((tmp_path / "a.txt").resolve())}]
    assert Path(locations[0]["path"]).is_absolute()
