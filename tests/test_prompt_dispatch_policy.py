"""The wait/bash/task tool docs must state the real cost of staying async."""

from zenagent.prompts import tool_description


def test_wait_block_says_waiting_blocks_the_turn():
    text = tool_description("wait")
    assert "no tokens, no other tool" in text


def test_wait_block_says_results_also_arrive_on_their_own():
    text = tool_description("wait")
    assert "on its own" in text


def test_bash_block_warns_against_async_for_short_commands():
    text = tool_description("bash")
    assert "short, deterministic command" in text


def test_subagent_block_says_a_dispatch_does_not_need_an_immediate_wait():
    text = tool_description("subagent")
    assert "do not wait for it straight away" in text
