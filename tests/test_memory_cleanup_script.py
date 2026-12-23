import importlib.util
from pathlib import Path

from zenagent.agent.memory_store import MemoryStore


def _load():
    path = Path(__file__).resolve().parents[1] / "scripts" / "cleanup_test_memory.py"
    spec = importlib.util.spec_from_file_location("cleanup_test_memory", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_purge_only_deletes_test_sourced_entries(tmp_path):
    store = MemoryStore(tmp_path)
    junk = store.write_entry(title="旧", body="正文", source="test")
    real = store.write_entry(title="决策", body="理由", source="agent")

    module = _load()
    assert module.purge_test_entries(store, dry_run=True) == [junk.id]
    assert store.read_entry(junk.id) is not None  # dry run deletes nothing
    assert module.purge_test_entries(store, dry_run=False) == [junk.id]
    assert store.read_entry(junk.id) is None
    assert store.read_entry(real.id) is not None
    events = store.read_journal()
    assert events[-1]["op"] == "delete" and events[-1]["id"] == junk.id
