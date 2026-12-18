"""ACP ``elicitation/create`` bridge for ZenAgent's ``ask`` tool.

When the ACP client declares ``clientCapabilities.elicitation``, ``AcpSession``
installs a handler built here on ``runtime.ask_handler`` so structured
questions from the model open a native form in the editor instead of degrading
to ``_NO_UI_TEXT``.
"""

from __future__ import annotations

from zenagent.tools.ask import AskHandler

__all__ = ["build_elicitation_handler", "supports_elicitation"]


def supports_elicitation(client_capabilities: dict | None) -> bool:
    """Whether the connected ACP client advertised elicitation support."""
    if not isinstance(client_capabilities, dict):
        return False
    cap = client_capabilities.get("elicitation")
    return bool(cap)


def _question_schema(question: dict) -> tuple[dict, dict]:
    """Return ``(primary_field_schema, custom_field_schema)`` for one question."""
    labels = [opt["label"] for opt in question.get("options", [])]
    title = question.get("header") or question["id"]
    desc_lines = [question["question"]]
    for opt in question.get("options", []):
        if opt.get("description"):
            desc_lines.append(f"- {opt['label']}: {opt['description']}")
    description = "\n".join(desc_lines)

    if question.get("multi"):
        primary: dict = {
            "type": "array",
            "title": title,
            "description": description,
            "items": {"type": "string", "enum": labels},
        }
    else:
        primary = {
            "type": "string",
            "title": title,
            "description": description,
            "enum": labels,
        }
        if question.get("recommended") in labels:
            primary["default"] = question["recommended"]

    custom = {
        "type": "string",
        "title": f"{title} (custom / other)",
        "description": "Optional free-text supplement or custom answer.",
    }
    return primary, custom


def _build_request(session_id: str, questions: list[dict]) -> dict:
    properties: dict[str, dict] = {}
    required: list[str] = []
    prompt_lines: list[str] = []
    for question in questions:
        qid = question["id"]
        primary, custom = _question_schema(question)
        properties[qid] = primary
        properties[f"{qid}_custom"] = custom
        required.append(qid)
        header = question.get("header")
        prefix = f"[{header}] " if header else ""
        prompt_lines.append(f"{prefix}{question['question']}")

    return {
        "sessionId": session_id,
        "message": "\n".join(prompt_lines),
        "requestedSchema": {
            "type": "object",
            "properties": properties,
            "required": required,
        },
    }


def _parse_response(response: object, questions: list[dict]) -> list[dict]:
    if not isinstance(response, dict):
        return []
    action = response.get("action")
    if action != "accept":
        return []
    content = response.get("content")
    if not isinstance(content, dict):
        return []

    answers: list[dict] = []
    for question in questions:
        qid = question["id"]
        allowed = [opt["label"] for opt in question.get("options", [])]
        raw_value = content.get(qid)
        selected: list[str] = []
        if isinstance(raw_value, list):
            selected = [
                v.strip()
                for v in raw_value
                if isinstance(v, str) and v.strip() in allowed
            ]
        elif isinstance(raw_value, str) and raw_value.strip():
            if question.get("multi"):
                parts = [p.strip() for p in raw_value.split(",")]
                selected = [p for p in parts if p in allowed]
            elif raw_value.strip() in allowed:
                selected = [raw_value.strip()]
        custom = content.get(f"{qid}_custom")
        entry: dict = {"id": qid, "selected": selected}
        if isinstance(custom, str) and custom.strip():
            entry["custom"] = custom.strip()
        if entry["selected"] or entry.get("custom"):
            answers.append(entry)
    return answers


def build_elicitation_handler(connection, session_id: str) -> AskHandler:
    """Return an async ``AskHandler`` backed by ACP ``elicitation/create``."""

    async def _handler(questions: list[dict]) -> list[dict]:
        request = _build_request(session_id, questions)
        try:
            response = await connection.request(
                "elicitation/create", request, scope=session_id
            )
        except Exception:  # noqa: BLE001 - cancelled/disconnected degrades to dismissed
            return []
        return _parse_response(response, questions)

    return _handler
