"""The public surface an embedding host needs: its prompt, its session file."""

from __future__ import annotations

from pathlib import Path

import pytest
from conftest import text_stream

from zenagent.app.chat import ChatController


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


async def test_override_ignores_the_plan_mode_a_read_only_boot_sets(runtime_factory):
    runtime = await runtime_factory(
        system_prompt="BOT", read_only=True, stream_fn=text_stream()
    )

    assert runtime.mode == "plan"
    assert runtime.agent.system_prompt == "BOT"


async def test_extension_prompt_is_dropped_with_one_warning(runtime_factory):
    runtime = await runtime_factory(system_prompt="BOT", stream_fn=text_stream())
    runtime._extension_prompt = "EXTENSION ONLY TEXT"

    assert "EXTENSION ONLY TEXT" not in runtime._build_prompt([])
    assert "EXTENSION ONLY TEXT" not in runtime._build_prompt([])

    matching = [w for w in runtime.warnings if "extension prompt" in w]
    assert len(matching) == 1


async def test_extension_section_is_dropped_with_a_warning(runtime_factory):
    runtime = await runtime_factory(system_prompt="BOT", stream_fn=text_stream())
    runtime._extension_sections = (("extra", "SECTION ONLY TEXT"),)

    assert "SECTION ONLY TEXT" not in runtime._build_prompt([])

    matching = [w for w in runtime.warnings if "extension prompt" in w]
    assert len(matching) == 1


async def test_session_path_is_honored_and_lazy(runtime_factory, tmp_path):
    target = tmp_path / "not-yet" / "conv-1.jsonl"

    runtime = await runtime_factory(session_path=target, stream_fn=text_stream())

    assert runtime.session.path == target
    assert target.parent.is_dir(), "the host's directory is created for it"
    assert not target.exists(), "a lazy session writes nothing until a message"
    assert runtime.unused_session is False, "the host's file is never close()'s to delete"
    assert not any("resume" in w for w in runtime.warnings)

    await runtime.close()
    assert not target.exists(), "an unused host session is not materialized"


async def test_session_path_resumes_an_existing_transcript(runtime_factory, tmp_path):
    target = tmp_path / "platform" / "conv-1.jsonl"
    first = await runtime_factory(session_path=target, stream_fn=text_stream("hello"))
    chat = ChatController(first)
    await chat.submit("hi")
    await chat.wait_for_idle()
    written = len(first.session.messages)
    await first.close()

    second = await runtime_factory(session_path=target, stream_fn=text_stream())

    assert written > 0
    assert len(second.session.messages) >= written
    assert not any("resume" in w for w in second.warnings)
    assert not any("unscoped" in w for w in second.warnings)


async def test_session_path_rejects_resume(runtime_factory, tmp_path):
    with pytest.raises(ValueError, match="mutually exclusive"):
        await runtime_factory(
            session_path=tmp_path / "a.jsonl", resume=tmp_path / "b.jsonl"
        )


async def test_close_never_removes_a_host_pinned_file(runtime_factory, tmp_path):
    target = tmp_path / "precreated.jsonl"
    target.write_text("")  # the platform opened the file before the host booted

    runtime = await runtime_factory(session_path=target, stream_fn=text_stream())

    assert runtime.unused_session is False
    await runtime.close()
    assert target.exists()


async def test_session_path_is_not_rewritten(runtime_factory, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    runtime = await runtime_factory(session_path="rel.jsonl", stream_fn=text_stream())

    assert runtime.session.path == Path("rel.jsonl")


async def test_coding_scaffolding_off_skips_background_resources(runtime_factory):
    runtime = await runtime_factory(
        coding_scaffolding=False, stream_fn=text_stream()
    )

    assert runtime.subagent_tools is None
    assert runtime.journal is None


async def test_coding_scaffolding_keeps_the_shared_refcounts_balanced(runtime_factory):
    """The switch must not skip the refcounted singletons.

    bash/lsp are still registered when a host keeps the default tool set, and
    both acquire the process-wide manager/client cache lazily. Skipping the
    acquire would leave that lazily created manager with no one to release it,
    and a sibling runtime's close could tear it down under this one.
    """
    from zenagent.tools import jobs as jobs_mod
    from zenagent.tools import lsp as lsp_mod

    jobs_before, lsp_before = jobs_mod._refs, lsp_mod._refs
    runtime = await runtime_factory(coding_scaffolding=False, stream_fn=text_stream())

    assert jobs_mod._refs == jobs_before + 1
    assert lsp_mod._refs == lsp_before + 1

    await runtime.close()
    assert jobs_mod._refs == jobs_before
    assert lsp_mod._refs == lsp_before


async def test_coding_scaffolding_off_closes_cleanly(runtime_factory):
    runtime = await runtime_factory(
        coding_scaffolding=False, stream_fn=text_stream()
    )

    await runtime.close()
    await runtime.close()


async def test_coding_scaffolding_off_skips_the_titler(runtime_factory):
    runtime = await runtime_factory(coding_scaffolding=False)

    assert runtime.auto_titler is None
    assert runtime.hint_cache is None


async def test_coding_scaffolding_defaults_on(runtime_factory):
    runtime = await runtime_factory()

    assert runtime.subagent_tools is not None
    assert runtime.journal is not None
    assert runtime.auto_titler is not None
