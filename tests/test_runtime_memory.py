"""End-to-end: the runtime wires the memory store, tools and prompt index.

Memory is off by default, so every test that wants the tools asks for them.
The store is always built: the panels and ``/memory`` read it even when the
model cannot see it.
"""

from pathlib import Path

from zenagent import project
from zenagent.agent.memory_store import MEMORY_DIR, MemoryStore


def _tool(runtime, name):
    return next((tool for tool in runtime.agent.tools if tool.name == name), None)


def _names(runtime):
    return {tool.name for tool in runtime.agent.tools}


async def test_runtime_wires_memory_tools_and_store(runtime_factory, app_env, monkeypatch):
    monkeypatch.chdir(app_env)
    runtime = await runtime_factory(memory=True)
    assert isinstance(runtime.memory_store, MemoryStore)
    assert runtime.memory_store.root == Path(app_env).resolve()
    assert runtime.memory_enabled is True
    assert _tool(runtime, "memory") is not None
    assert _tool(runtime, "memory_write") is not None


async def test_add_then_recompose_reflects_in_prompt(runtime_factory, app_env, monkeypatch):
    monkeypatch.chdir(app_env)
    runtime = await runtime_factory(memory=True)
    assert "## Project memory" not in runtime.agent.system_prompt  # 空库无块

    store = runtime.memory_store
    store.write_entry(title="测试入口", body="always run scripts/check.sh", source="test")
    runtime.reconcile()
    prompt = runtime.agent.system_prompt
    assert "## Project memory" in prompt
    assert "测试入口" in prompt
    # 全文不进 prompt
    assert "always run scripts/check.sh" not in prompt


async def test_empty_project_has_no_memory_noise(runtime_factory, app_env, monkeypatch):
    monkeypatch.chdir(app_env)
    runtime = await runtime_factory(memory=True)
    assert not (app_env / MEMORY_DIR).exists()  # 只读装配不落目录
    assert "## Project memory" not in runtime.agent.system_prompt
    assert not [w for w in runtime.warnings if "memory" in w.lower()]


async def test_memory_is_off_by_default(runtime_factory, app_env, monkeypatch):
    monkeypatch.chdir(app_env)
    runtime = await runtime_factory()
    assert runtime.memory_enabled is False
    assert runtime.memory_source == "default"
    assert "memory" not in _names(runtime)
    assert "memory_write" not in _names(runtime)
    assert "## Project memory" not in runtime.agent.system_prompt
    # The store is still there: the UI must be able to show what is on disk.
    assert runtime.memory_store is not None


async def test_off_project_hides_entries_it_still_holds(
    runtime_factory, app_env, monkeypatch
):
    """Existing notes are neither injected nor destroyed by turning memory off."""
    monkeypatch.chdir(app_env)
    root = project.find_project_root(Path.cwd())
    MemoryStore(root).write_entry(title="旧条目", body="正文", source="test")

    runtime = await runtime_factory()
    assert runtime.memory_enabled is False
    assert "旧条目" not in runtime.agent.system_prompt
    assert len(runtime.memory_store.list_entries()) == 1


async def test_reconcile_after_switch_on_adds_tools(
    runtime_factory, app_env, monkeypatch
):
    monkeypatch.chdir(app_env)
    runtime = await runtime_factory()
    assert "memory" not in _names(runtime)

    runtime.memory_enabled = True
    runtime.reconcile()

    assert {"memory", "memory_write"} <= _names(runtime)


async def test_switching_off_hides_the_block_again(
    runtime_factory, app_env, monkeypatch
):
    """A project that closes memory must stop paying for the index in the prompt."""
    monkeypatch.chdir(app_env)
    runtime = await runtime_factory(memory=True)
    runtime.memory_store.write_entry(title="留下的条目", body="正文", source="test")
    runtime.reconcile()
    assert "## Project memory" in runtime.agent.system_prompt

    runtime.memory_enabled = False
    runtime.reconcile()

    assert "## Project memory" not in runtime.agent.system_prompt
    assert "memory" not in _names(runtime)
    assert len(runtime.memory_store.list_entries()) == 1


async def test_memory_write_tool_journals_the_live_session(
    runtime_factory, app_env, monkeypatch
):
    monkeypatch.chdir(app_env)
    runtime = await runtime_factory(memory=True)
    tool = _tool(runtime, "memory_write")
    await tool.execute("c1", {"action": "add", "title": "t", "body": "b"}, None)
    events = runtime.memory_store.read_journal()
    assert events[-1]["session"] == runtime.session.path.stem
