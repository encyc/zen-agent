"""One metrics file for a runtime: a recorder per run, one line per run.

Split out of ``Runtime`` — the session owns the path and the recorder
lifecycle; the runtime only creates it at bootstrap and flushes at run end.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path

from zenagent.project import project_dir
from zenagent.telemetry import MetricsRecorder, append_metrics

__all__ = ["MetricsSession", "default_metrics_path", "load_metrics_history"]


def default_metrics_path(root: Path) -> Path:
    """Default per-project metrics log beside ``runs.jsonl``."""
    return project_dir(root=root) / "metrics.jsonl"


def load_metrics_history(path: Path | None, *, limit: int = 50) -> list[dict]:
    """Read up to ``limit`` most-recent persisted run metrics lines, newest first."""
    if path is None or not path.is_file():
        return []
    rows: list[dict] = []
    try:
        for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = raw.strip()
            if not line:
                continue
            try:
                parsed = json.loads(line)
            except ValueError:
                continue
            if isinstance(parsed, dict):
                rows.append(parsed)
    except OSError:
        return []
    rows.reverse()
    return rows[: max(1, limit)]


class MetricsSession:
    """Append-only metrics log with a fresh recorder per run."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._recorder: MetricsRecorder | None = None
        self._last: dict | None = None

    def start(self, agent) -> None:
        # No model selected yet: label runs "" until the first /model pick
        # (MetricsRecorder's model label already defaults to "").
        recorder = MetricsRecorder(getattr(agent.model, "id", "") or "")
        self._recorder = recorder
        agent.subscribe(recorder)

    def current_snapshot(self, termination: str | None = None) -> dict | None:
        """Live in-memory snapshot for the active run, or the last finished run."""
        if self._recorder is not None:
            return asdict(self._recorder.build(termination))
        return dict(self._last) if self._last is not None else None

    def history(self, *, limit: int = 50) -> list[dict]:
        return load_metrics_history(self.path, limit=limit)

    def flush(self, agent) -> None:
        """Append one metrics line for the finished run, then re-arm."""
        recorder, self._recorder = self._recorder, None
        if recorder is None or self.path is None:
            return
        built = recorder.build(agent.termination)
        self._last = asdict(built)
        append_metrics(self.path, built)
        self.start(agent)
