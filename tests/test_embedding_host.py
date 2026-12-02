"""The public surface an embedding host needs: its prompt, its session file."""

from __future__ import annotations

from conftest import text_stream


async def test_system_prompt_replaces_the_base_prompt(runtime_factory):
    runtime = await runtime_factory(
        system_prompt="YOU ARE BOT X", stream_fn=text_stream()
    )

    assert runtime.agent.system_prompt == "YOU ARE BOT X"


async def test_extra_prompt_still_appends_after_the_override(runtime_factory):
    runtime = await runtime_factory(
        system_prompt="BASE", extra_prompt="EXTRA", stream_fn=text_stream()
    )

    assert runtime.agent.system_prompt == "BASE\n\nEXTRA"


async def test_override_ignores_the_mode_note(runtime_factory):
    runtime = await runtime_factory(system_prompt="BOT", stream_fn=text_stream())

    runtime.set_mode("plan")
    assert runtime.agent.system_prompt == "BOT"

    runtime.set_mode("auto")
    assert runtime.agent.system_prompt == "BOT"


async def test_extension_prompt_is_dropped_with_one_warning(runtime_factory):
    runtime = await runtime_factory(system_prompt="BOT", stream_fn=text_stream())
    runtime._extension_prompt = "EXTENSION ONLY TEXT"

    assert "EXTENSION ONLY TEXT" not in runtime._build_prompt([])
    assert "EXTENSION ONLY TEXT" not in runtime._build_prompt([])

    matching = [w for w in runtime.warnings if "extension prompt" in w]
    assert len(matching) == 1
