"""The desktop's keyless first boot: no model selected, no error, clean failure.

The desktop spawns ``zen rpc --no-default-model``, so a brand-new machine
boots with **no model at all** instead of silently claiming the catalog
default (``zai-coding-cn/glm-5.3``). These tests pin that contract: the boot
succeeds and reports no model; a prompt fails through the ordinary
terminal-error path with the actionable no-model headline; picking a model
heals everything; and an automation round on a model-less slot restores
"nothing selected" instead of leaving the job's model behind.
"""

import base64
import json
import queue

import pytest
from conftest import text_stream

from zenagent.app.chat import ChatController
from zenagent.app.models import ModelManager
from zenagent.config import UserConfig
from zenagent.i18n import t
from zenagent.types import AssistantMessage, UserMessage


@pytest.fixture
def empty_config(app_env, monkeypatch):
    """``app_env`` without the pinned ``default_model``: nothing selects a
    model, which is exactly a brand-new machine's state."""
    monkeypatch.setattr(
        "zenagent.app.runtime.assembly.load_user_config",
        lambda *args, **kwargs: UserConfig(),
    )
    return app_env


async def test_boot_without_a_model_succeeds_and_reports_none(
    runtime_factory, empty_config
):
    runtime = await runtime_factory(no_default_model=True, stream_fn=text_stream())
    assert runtime.model is None
    assert runtime.agent.model is None
    # No model means no key to miss: the boot-time missing-key banner must
    # stay silent — first paint shows nothing at all.
    assert runtime.missing_api_key is None

    chat = ChatController(runtime, on_change=lambda: None)
    status = chat.status
    assert status.model_id == ""
    assert status.last_error == ""
    assert status.context_window == 0


async def test_a_prompt_with_no_model_fails_with_the_actionable_notice(
    runtime_factory, empty_config
):
    runtime = await runtime_factory(no_default_model=True)
    events: list = []
    runtime.agent.subscribe(events.append)
    chat = ChatController(runtime, on_change=lambda: None)

    await chat.submit("你好")
    await chat.wait_for_idle()

    # The headline, not a Python exception and not a "file an issue" report.
    assert chat.status.last_error == t("notice.error.no_model")

    # The user's message stays in the transcript; the run ends through the
    # ordinary provider-failure contract (terminal error message, agent_end).
    assert any(
        isinstance(message, UserMessage) and message.content == "你好"
        for message in runtime.agent.messages
    )
    assistant = [
        message
        for message in runtime.agent.messages
        if isinstance(message, AssistantMessage)
    ]
    assert assistant and assistant[-1].stop_reason == "error"
    kinds = [event.type for event in events]
    assert kinds[-1] == "agent_end"
    assert kinds.count("turn_start") == kinds.count("turn_end") == 1


async def test_picking_a_model_from_no_model_heals_everything(
    runtime_factory, empty_config
):
    runtime = await runtime_factory(no_default_model=True, stream_fn=text_stream())
    models = ModelManager(runtime)
    # No row claims to be current while nothing is selected.
    assert all(not entry.current for entry in models.entries())

    result = models.switch("deepseek/deepseek-flash")
    assert result.ok
    model = runtime.agent.model
    assert model is not None and model.provider == "deepseek"
    assert runtime.agent.api_key == "test-key"
    assert runtime.agent.thinking in ("medium", "off")
    # The guard adopts the chosen model's window, so compaction sizing works.
    assert runtime.guard.context_window == model.context_window
    assert runtime.model is model

    current = [entry for entry in models.entries() if entry.current]
    assert len(current) == 1 and current[0].id == model.id


async def test_reset_settings_restores_no_model_on_a_modelless_slot(
    runtime_factory, empty_config
):
    from zenagent.app.permissions import PermissionBroker
    from zenagent.app.runtime.bootstrap import PreparedFrontend
    from zenagent.app.runtime.core import RuntimeOptions
    from zenagent.cli.rpc.slot import RuntimeSlot

    runtime = await runtime_factory(no_default_model=True, stream_fn=text_stream())
    broker = runtime.gate
    if not hasattr(broker, "set_confirm"):
        broker = PermissionBroker(broker)
    prepared = PreparedFrontend(runtime=runtime, broker=broker, chat=None)
    slot = RuntimeSlot.adopt(prepared, write_line=lambda line: None)
    options = RuntimeOptions(root=runtime.root, no_default_model=True)

    # An automation round pinned a model on this slot.
    assert ModelManager(runtime).switch("deepseek/deepseek-flash").ok
    assert runtime.agent.model is not None

    slot.reset_settings(options)
    assert runtime.agent.model is None
    assert runtime.model is None


class _LineFeeder:
    """A ``sys.stdin`` stand-in the test feeds line by line.

    The RPC pump answers ``status`` *while a run is in flight* (that is how the
    desktop shows busy), so a pre-written script would race: a status sent
    behind a prompt can be answered mid-run. Feeding each line only after the
    previous frame arrived makes the exchange deterministic.
    """

    def __init__(self) -> None:
        self._queue: queue.Queue[str] = queue.Queue()

    def put(self, line: str) -> None:
        self._queue.put(line)

    def readline(self) -> str:
        try:
            return self._queue.get(timeout=60)
        except queue.Empty:  # pragma: no cover - hang guard
            return ""


class _LineCapture:
    """A ``sys.stdout`` stand-in that keeps every written frame readable."""

    def __init__(self) -> None:
        import threading

        self._lock = threading.Lock()
        self._lines: list[str] = []

    def write(self, text: str) -> None:
        with self._lock:
            self._lines.append(text)

    def flush(self) -> None:  # pragma: no cover - interface parity
        pass

    def wait_frame(self, frame_id: str, timeout: float = 15.0) -> dict:
        import time

        end = time.monotonic() + timeout
        while time.monotonic() < end:
            with self._lock:
                snapshot = list(self._lines)
            for line in snapshot:
                stripped = line.strip()
                if not stripped:
                    continue
                frame = json.loads(stripped)
                if isinstance(frame, dict) and frame.get("id") == frame_id:
                    return frame
            time.sleep(0.01)
        raise AssertionError(f"no frame {frame_id!r} within {timeout}s")


def test_rpc_sidecar_boots_keyless_and_heals_after_pick(
    tmp_path, monkeypatch, empty_config
):
    """The desktop's exact wire contract, in-process: ``--no-default-model``
    boots with no error, a prompt fails cleanly, and saving a key plus picking
    a model heals the session without a restart."""
    import threading

    from zenagent import settings
    from zenagent.cli.rpc import cli as rpc_cli

    for env_name in ("DEEPSEEK_API_KEY", "ZAI_CODING_CN_API_KEY", "OPENCODE_API_KEY"):
        monkeypatch.delenv(env_name, raising=False)
    monkeypatch.setenv("ZENAGENT_SETTINGS_PATH", str(tmp_path / "settings.json"))
    settings.clear_cache()

    project_dir = tmp_path / "proj"
    project_dir.mkdir()

    feeder = _LineFeeder()
    capture = _LineCapture()
    monkeypatch.setattr("sys.stdin", feeder)
    monkeypatch.setattr("sys.stdout", capture)

    def run_sidecar() -> None:
        rpc_cli.main(
            [
                "--no-mcp",
                "--no-skills",
                "--no-templates",
                "--no-default-model",
                "--cwd",
                str(project_dir),
            ]
        )

    pump = threading.Thread(target=run_sidecar, daemon=True)
    pump.start()

    def send(request: dict) -> None:
        feeder.put(json.dumps(request))

    send({"type": "hello", "id": "h1"})
    assert capture.wait_frame("h1")["ok"] is True
    send({"type": "status", "id": "s1"})
    send({"type": "models", "id": "m1"})
    send({"type": "prompt", "id": "p1", "text": "你好"})
    prompt_frame = capture.wait_frame("p1")
    # The prompt fails through the provider-failure contract: termination
    # error, raw exception name only in the evidence channel (result.error).
    assert prompt_frame["ok"] is False
    assert prompt_frame["termination"] == "error"

    # Only now (post-run) is the status answer deterministic.
    send({"type": "status", "id": "s2"})
    status = capture.wait_frame("s2")
    assert status["model"] == ""
    assert status["last_error"] == t("notice.error.no_model")
    assert "｜" not in status["last_error"]
    assert "NoModelSelectedError" not in status["last_error"]

    # Healing: key + pick → a live model, no banner, no restart.
    send(
        {
            "type": "secrets",
            "op": "set",
            "id": "k1",
            "name": "DEEPSEEK_API_KEY",
            "value": "sk-from-desktop",
        }
    )
    assert capture.wait_frame("k1")["ok"] is True
    send({"type": "model", "id": "sw1", "model_id": "deepseek/deepseek-flash"})
    assert capture.wait_frame("sw1")["ok"] is True
    send({"type": "status", "id": "s3"})
    healed = capture.wait_frame("s3")
    assert healed["model"] == "deepseek-flash"
    assert healed["last_error"] == ""

    send({"type": "shutdown", "id": "q1"})
    pump.join(timeout=15)
    assert not pump.is_alive()
    assert settings.get_api_key("DEEPSEEK_API_KEY") == "sk-from-desktop"


def test_rpc_prompt_with_images_on_a_modelless_boot_is_a_clean_error(
    tmp_path, monkeypatch, empty_config
):
    """The composer lets a first-launch user attach an image before any model
    exists. The image pre-flight must answer with an error frame — an
    AttributeError here would kill the RPC host (run() has no try/except)."""
    import threading

    from zenagent import settings
    from zenagent.cli.rpc import cli as rpc_cli

    for env_name in ("DEEPSEEK_API_KEY", "ZAI_CODING_CN_API_KEY", "OPENCODE_API_KEY"):
        monkeypatch.delenv(env_name, raising=False)
    monkeypatch.setenv("ZENAGENT_SETTINGS_PATH", str(tmp_path / "settings.json"))
    settings.clear_cache()

    project_dir = tmp_path / "proj"
    project_dir.mkdir()
    image = tmp_path / "pic.png"
    image.write_bytes(
        base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8"
            "BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
        )
    )

    feeder = _LineFeeder()
    capture = _LineCapture()
    monkeypatch.setattr("sys.stdin", feeder)
    monkeypatch.setattr("sys.stdout", capture)

    def run_sidecar() -> None:
        rpc_cli.main(
            [
                "--no-mcp",
                "--no-skills",
                "--no-templates",
                "--no-default-model",
                "--cwd",
                str(project_dir),
            ]
        )

    pump = threading.Thread(target=run_sidecar, daemon=True)
    pump.start()

    def send(request: dict) -> None:
        feeder.put(json.dumps(request))

    send({"type": "hello", "id": "h1"})
    assert capture.wait_frame("h1")["ok"] is True
    send({"type": "prompt", "id": "p1", "text": "看这张图", "images": [str(image)]})
    frame = capture.wait_frame("p1")
    assert frame["type"] == "error"
    assert "no model selected" in frame["message"]
    # The pump survived: a follow-up request still answers.
    send({"type": "status", "id": "s1"})
    assert capture.wait_frame("s1")["ok"] is True
    send({"type": "shutdown", "id": "q1"})
    pump.join(timeout=15)
    assert not pump.is_alive()
