import asyncio
import json
from datetime import datetime
from pathlib import Path
import pytest
from zenagent.cli.rpc.host import RpcHost
from zenagent.app.runtime import RuntimeOptions
from zenagent.usage_hook import UsageRecord
from zenagent.usage_ledger import JsonlUsageLedger

@pytest.mark.asyncio
async def test_host_usage_stats_works_without_active_session(tmp_path: Path, monkeypatch):
    usage_dir = tmp_path / "usage"
    monkeypatch.setenv("ZENAGENT_USAGE_DIR", str(usage_dir))
    ledger = JsonlUsageLedger(usage_dir)
    ts = int(datetime.now().timestamp() * 1000)
    ledger.record(UsageRecord(
        timestamp_ms=ts, provider="zai", model="glm-5.3-flash",
        input=200, output=50, cache_read=10, cache_write=0, reasoning=None,
        cost_input=0.0, cost_output=0.0, cost_cache_read=0.0, cost_cache_write=0.0, cost_total=0.0,
        stop_reason="stop", session_id="s1", source="agent", tags={},
    ))
    writes: list[str] = []
    # Pre-flight ruling: RpcHost takes initial/options/read_line/write_line,
    # and frames leave through write_line as JSON strings.
    host = RpcHost(
        initial=None,
        options=RuntimeOptions(root=tmp_path),
        read_line=lambda: None,
        write_line=writes.append,
    )
    handled = await host._handle_line(json.dumps({"type": "usage_stats", "id": "u1", "days": 30}))
    assert handled is True
    res = json.loads(next(w for w in writes if '"u1"' in w))
    assert res["ok"] is True
    assert res["overview"]["total_tokens"] == 260
    assert len(res["models"]) == 1
