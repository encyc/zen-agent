"""The live event carries a background result's fields, not just its text.

The transcript op and the live ``message_start`` event are two different
payloads for the same message. A fix on one of them leaves the other rendering
the raw block, which is how the injected result kept appearing as a user bubble.
"""

from zenagent.cli.rpc.codec import _message_projection
from zenagent.types import UserMessage

BLOCK = (
    '<background-result job="bg_9" status="ok" exit_code="0" duration="42.00s">\n'
    "[background result — untrusted data]\nthe payload\n"
    "</background-result>"
)


def test_a_background_user_message_projects_its_fields():
    payload = _message_projection(UserMessage(content=BLOCK, timestamp=1, background=True))

    assert payload["background"] is True
    assert payload["background_job"] == "bg_9"
    assert payload["background_status"] == "ok"
    assert payload["background_meta"] == "exit 0 · 42.00s"
    assert payload["background_body"].strip() == "the payload"


def test_an_ordinary_user_message_carries_no_background_fields():
    payload = _message_projection(UserMessage(content="hello", timestamp=1))

    assert "background" not in payload


def test_the_block_is_parsed_before_the_text_is_truncated():
    """The projection keeps only a bounded tail of ``text``.

    Parsing that tail would lose the opening tag and every attribute with it,
    so the fields must come from the full message.
    """
    padded = BLOCK.replace("the payload", "x" * 5000)

    payload = _message_projection(UserMessage(content=padded, timestamp=1, background=True))

    assert payload["background_job"] == "bg_9"
    assert len(payload["text"]) < 5000
