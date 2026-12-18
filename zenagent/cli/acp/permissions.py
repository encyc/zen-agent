"""Permission requests: ZenAgent's broker decision → ACP wire prompt."""

from __future__ import annotations

from pathlib import Path

from zenagent.cli.acp.mapper import tool_kind, tool_locations, tool_title


def permission_options(tool_name: str, arguments: dict) -> list[dict]:
    """The three options every gated call offers.

    ACP's ``allow_always`` scope is Agent-owned; the option name states it so
    the user knows what will stop asking.
    """
    path = arguments.get("path")
    scope = f"{tool_name} {path}" if isinstance(path, str) and path else tool_name
    return [
        {"optionId": "allow_once", "name": "Allow once", "kind": "allow_once"},
        {
            "optionId": "allow_always",
            "name": f"Always allow {scope} in this session",
            "kind": "allow_always",
        },
        {"optionId": "reject_once", "name": "Reject", "kind": "reject_once"},
    ]


async def ask_permission(
    connection,
    *,
    session_id: str,
    cwd: Path,
    tool_call_id: str,
    tool_name: str,
    arguments: dict,
    verdict: object = None,
) -> str:
    """Ask the client; return the broker's answer vocabulary.

    ACP is advisory: the Agent still performs the operation and must honour the
    answer. Cancellation and transport failures deny rather than hang.
    """
    request = {
        "sessionId": session_id,
        "toolCall": {
            "toolCallId": tool_call_id,
            "title": tool_title(tool_name, arguments),
            "kind": tool_kind(tool_name),
            "status": "pending",
            "rawInput": arguments,
            "locations": tool_locations(tool_name, arguments, cwd),
        },
        "options": permission_options(tool_name, arguments),
    }
    try:
        response = await connection.request(
            "session/request_permission", request, scope=session_id
        )
    except Exception:  # noqa: BLE001 - a dead client means "do not act"
        return "deny"
    outcome = response.get("outcome") if isinstance(response, dict) else None
    if not isinstance(outcome, dict) or outcome.get("outcome") != "selected":
        return "deny"
    option_id = outcome.get("optionId")
    if option_id == "allow_once":
        return "allow"
    if option_id == "allow_always":
        return "always"
    return "deny"
