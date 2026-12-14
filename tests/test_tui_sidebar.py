"""Sidebar work panel: eight sections, keyed rows and live work rows.

The sidebar is the "what is happening right now" surface: session/model/runtime
info, the todo summary (when the side panel owns it), live subagents and
background jobs. Rows are keyed so a 1-second refresh updates text in place
instead of rebuilding the widget tree.
"""

import time

from zenagent.agent.loop import ToolResultAgent
from zenagent.cli.tui.app import ZenAgentApp
from zenagent.cli.tui.widgets.sidebar import Sidebar, SidebarRow, SidebarSection
from zenagent.cli.tui.widgets.work_strip import WorkStrip
from zenagent.clock import now_ms
from zenagent.events import AgentEvent
from zenagent.types import TextContent


def section(app: ZenAgentApp, title: str) -> SidebarSection:
    for candidate in app.query_one(Sidebar).query(SidebarSection):
        if candidate.title == title:
            return candidate
    raise AssertionError(f"no {title} section")


def rows(app: ZenAgentApp, title: str) -> list[str]:
    return [row.plain for row in section(app, title).query(SidebarRow)]


def todo_event(phases: list[dict]) -> AgentEvent:
    return AgentEvent(
        type="tool_execution_end",
        tool_call_id="t1",
        tool_name="todo",
        result=ToolResultAgent(
            content=[TextContent(text="todo")],
            details={"op": "init", "phases": phases},
        ),
    )


def task_start(call_id: str, name: str) -> AgentEvent:
    return AgentEvent(
        type="tool_execution_start",
        tool_call_id=call_id,
        tool_name="subagent",
        args={"prompt": "go", "name": name},
    )


def task_end(call_id: str, name: str, *, status: str = "ok") -> AgentEvent:
    return AgentEvent(
        type="tool_execution_end",
        tool_call_id=call_id,
        tool_name="subagent",
        args={"prompt": "go", "name": name},
        result=ToolResultAgent(
            content=[TextContent(text="<task-result …>")],
            details={
                "status": status,
                "duration_ms": 18400,
                "cost": 0.0031,
                "tokens": 812,
            },
        ),
        is_error=status == "error",
        duration_ms=18400,
    )


async def open_sidebar(app: ZenAgentApp, pilot) -> None:
    await pilot.press("ctrl+b")
    await pilot.pause()


async def test_sidebar_mounts_the_eight_sections_in_order(fake_runtime):
    app = ZenAgentApp(fake_runtime)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        await open_sidebar(app, pilot)

        titles = [item.title for item in app.query_one(Sidebar).query(SidebarSection)]

        assert titles == [
            "Session",
            "Model",
            "Runtime",
            "Goal",
            "Context",
            "Todo",
            "Subagent",
            "Jobs",
        ]


async def test_session_model_and_runtime_sections_are_populated(fake_runtime):
    app = ZenAgentApp(fake_runtime)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        await open_sidebar(app, pilot)

        session_rows = rows(app, "Session")
        assert app.runtime.session.path.stem in " ".join(session_rows)
        assert any("message" in row for row in session_rows)

        model_rows = rows(app, "Model")
        assert any(row.startswith("ctx ") for row in model_rows)
        assert any("$" in row for row in model_rows)

        runtime_rows = rows(app, "Runtime")
        assert "idle" in " ".join(runtime_rows)


async def test_work_sections_are_hidden_while_empty(fake_runtime):
    app = ZenAgentApp(fake_runtime)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        await open_sidebar(app, pilot)

        assert section(app, "Todo").display is False
        assert section(app, "Subagent").display is False
        assert section(app, "Jobs").display is False


async def test_todo_section_tracks_the_hud_snapshot(fake_runtime):
    app = ZenAgentApp(fake_runtime)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        await open_sidebar(app, pilot)

        app.chat._on_event(
            todo_event(
                [
                    {
                        "name": "Explore",
                        "tasks": [
                            {"content": "read a", "status": "in_progress"},
                            {"content": "read b", "status": "pending"},
                        ],
                    }
                ]
            )
        )
        app._refresh_status()

        todo = section(app, "Todo")
        assert todo.display is True
        texts = rows(app, "Todo")
        assert texts[0].startswith("Explore 0/2")
        assert "▶ read a" in texts[1]
        assert "○ read b" in texts[2]

        app.chat._on_event(todo_event([]))
        app._refresh_status()
        assert todo.display is False


async def test_subagent_rows_are_ordered_and_updated_in_place(fake_runtime):
    app = ZenAgentApp(fake_runtime)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        await open_sidebar(app, pilot)

        app.chat._on_event(task_start("t2", "research"))
        app.chat._on_event(task_end("t2", "research"))
        app.chat._on_event(task_start("t3", "scan"))
        app._refresh_status()

        subagent = section(app, "Subagent")
        assert subagent.display is True
        keys = [row.key for row in subagent.query(SidebarRow)]
        assert keys == ["t3", "t2"]
        assert "scan" in rows(app, "Subagent")[0]
        assert "research" in rows(app, "Subagent")[1]

        first_row = subagent.query(SidebarRow)[0]
        # started_at is an absolute epoch-ms clock now, so a live elapsed is
        # "now minus started_at" in the same unit.
        app.chat._builder.cards["t3"].started_at = now_ms() - 12_000
        app._refresh_status()

        assert subagent.query(SidebarRow)[0] is first_row
        assert "12s" in first_row.plain


async def test_new_subagent_inserts_above_already_mounted_rows(fake_runtime):
    """Regression: reordering mounted rows must not crash the TUI.

    The sidebar repaints every second, so when a second subagent starts the
    first row is already mounted and the section has to reorder in place. The
    old call ``_rows_box.move_child(row, index)`` passed the index positionally
    and Textual 8 declares ``move_child(child, *, before=..., after=...)``; the
    first such reorder raised TypeError and took the whole app down.
    """
    app = ZenAgentApp(fake_runtime)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        await open_sidebar(app, pilot)

        app.chat._on_event(task_start("t2", "research"))
        app._refresh_status()
        await pilot.pause()  # the first row is mounted now

        app.chat._on_event(task_start("t3", "scan"))
        app._refresh_status()
        await pilot.pause()

        subagent = section(app, "Subagent")
        assert [row.key for row in subagent.query(SidebarRow)] == ["t3", "t2"]
        assert "scan" in rows(app, "Subagent")[0]
        assert "research" in rows(app, "Subagent")[1]


async def test_empty_context_placeholder_resolves_under_chinese(fake_runtime, monkeypatch):
    """Regression: the placeholder row looked up the English heading "Context"."""
    from zenagent import i18n
    from zenagent.app.context import ContextReport

    empty = ContextReport(
        slices=(), total_tokens=0, window=1_000, measured=False, prompt_tokens=0
    )
    monkeypatch.setattr("zenagent.app.chat.build_context_report", lambda *a, **k: empty)

    app = ZenAgentApp(fake_runtime)
    try:
        async with app.run_test(size=(140, 40)) as pilot:
            await pilot.pause()
            i18n.set_locale("zh")
            app.query_one(Sidebar).refresh_language()
            app._refresh_status()

            context = next(
                section
                for section in app.query_one(Sidebar).query(SidebarSection)
                if section.key == "context"
            )
            assert context.display is False
    finally:
        i18n.set_locale("en")


async def test_jobs_section_renders_the_status_snapshot(fake_runtime, monkeypatch):
    class _Running:
        id = "bg_2"
        command = "pytest -q"
        status = "running"
        started_at = time.time() - 4
        duration_ms = None
        exit_code = None

    class _Finished:
        id = "bg_1"
        command = "ls"
        status = "ok"
        started_at = time.time() - 10
        duration_ms = 120
        exit_code = 0

    class _Manager:
        def list(self) -> list:
            return [_Finished(), _Running()]

    monkeypatch.setattr("zenagent.app.chat.get_job_manager", lambda: _Manager())

    app = ZenAgentApp(fake_runtime)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        await open_sidebar(app, pilot)
        app._refresh_status()

        jobs = section(app, "Jobs")
        assert jobs.display is True
        assert [row.key for row in jobs.query(SidebarRow)] == ["bg_2", "bg_1"]
        assert "bg_2" in rows(app, "Jobs")[0]


def _running_job(job_id="bg_1"):
    class _Job:
        id = job_id
        command = "sleep 5"
        status = "running"
        started_at = time.time()
        duration_ms = None
        exit_code = None

    return _Job()


async def test_work_strip_appears_only_while_the_sidebar_is_closed(fake_runtime, monkeypatch):
    class _Manager:
        def list(self) -> list:
            return [_running_job()]

    monkeypatch.setattr("zenagent.app.chat.get_job_manager", lambda: _Manager())

    app = ZenAgentApp(fake_runtime)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        strip = app.query_one(WorkStrip)
        app._refresh_status()
        await pilot.pause()

        assert strip.display is True
        assert "1 job" in strip.plain
        assert "ctrl+b" in strip.plain

        await pilot.click(WorkStrip)
        await pilot.pause()

        assert app.query_one(Sidebar).display is True
        assert strip.display is False, "the strip is only for a closed sidebar"


async def test_work_strip_mentions_a_running_subagent(fake_runtime):
    app = ZenAgentApp(fake_runtime)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        strip = app.query_one(WorkStrip)

        app.chat._on_event(task_start("t9", "scan"))
        app._refresh_status()
        await pilot.pause()

        assert strip.display is True
        assert "1 task" in strip.plain

        app.chat._on_event(task_end("t9", "scan"))
        app._refresh_status()
        await pilot.pause()
        assert strip.display is False, "finished work must clear the strip"


async def test_work_strip_is_hidden_without_background_work(fake_runtime):
    app = ZenAgentApp(fake_runtime)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        assert app.query_one(WorkStrip).display is False


async def test_work_timer_only_runs_while_something_is_live(fake_runtime, monkeypatch):

    jobs: list = []

    class _Manager:
        def list(self) -> list:
            return jobs

    monkeypatch.setattr("zenagent.app.chat.get_job_manager", lambda: _Manager())

    app = ZenAgentApp(fake_runtime)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        assert app._work_timer is None

        jobs.append(_running_job())
        app._refresh_status()
        await pilot.pause()
        assert app._work_timer is not None

        jobs.clear()
        # P2: fire the poll tick directly — a wall-clock wait made this test
        # flaky under CI load (audit P2 / Task 25).
        app._on_change()
        await pilot.pause()

        assert app._work_timer is None
        assert app.query_one(WorkStrip).display is False


async def test_work_timer_refresh_updates_the_sidebar_rows(fake_runtime, monkeypatch):

    job = _running_job()

    class _Manager:
        def list(self) -> list:
            return [job]

    monkeypatch.setattr("zenagent.app.chat.get_job_manager", lambda: _Manager())

    app = ZenAgentApp(fake_runtime)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        await pilot.press("ctrl+b")  # sidebar visible: rows are rendered
        await pilot.pause()
        app._refresh_status()
        await pilot.pause()
        assert any("bg_1" in row for row in rows(app, "Jobs"))

        job.status = "ok"
        job.duration_ms = 250
        # P2: fire the poll tick directly instead of sleeping past the timer.
        app._on_change()
        await pilot.pause()

        assert any("✓ bg_1" in row for row in rows(app, "Jobs"))


def _three_task_phases():
    return [
        {
            "name": "Explore",
            "tasks": [
                {"content": "read a", "status": "completed"},
                {"content": "read b", "status": "in_progress"},
            ],
        },
        {"name": "Build", "tasks": [{"content": "write c", "status": "pending"}]},
    ]


async def test_todo_section_lists_every_task_inline(fake_runtime):
    app = ZenAgentApp(fake_runtime)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        await open_sidebar(app, pilot)

        app.chat._on_event(todo_event(_three_task_phases()))
        app._refresh_status()
        await pilot.pause()

        todo = section(app, "Todo")
        assert [row.key for row in todo.query(SidebarRow)] == [
            "phase:0",
            "task:0:0",
            "task:0:1",
            "phase:1",
            "task:1:0",
        ]
        texts = rows(app, "Todo")
        assert texts[0].startswith("Explore 1/2")
        assert "✓ read a" in texts[1]
        assert "▶ read b" in texts[2]
        assert texts[3].startswith("Build 0/1")
        assert "○ write c" in texts[4]


async def test_clicking_a_todo_row_opens_the_detail_overlay(fake_runtime):
    from zenagent.cli.tui.screens.todo_list import TodoListScreen

    app = ZenAgentApp(fake_runtime)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        await open_sidebar(app, pilot)
        app.chat._on_event(todo_event(_three_task_phases()))
        app._refresh_status()
        await pilot.pause()

        row = next(
            row
            for row in section(app, "Todo").query(SidebarRow)
            if row.key == "task:1:0"
        )
        await pilot.click(row)
        await pilot.pause()

        assert isinstance(app.screen, TodoListScreen)


async def test_sidebar_rows_widen_when_the_panel_is_dragged(fake_runtime):
    long_item = "read a very long todo item that will not fit in the default sidebar width at all"
    app = ZenAgentApp(fake_runtime)
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        await open_sidebar(app, pilot)
        app.chat._on_event(
            todo_event(
                [{"name": "Explore", "tasks": [{"content": long_item, "status": "pending"}]}]
            )
        )
        app._refresh_status()
        await pilot.pause()
        narrow = next(row.plain for row in section(app, "Todo").query(SidebarRow) if row.key == "task:0:0")

        app.resize_sidebar(79)  # 140 - 79 - 1 = 60 wide sidebar
        await pilot.pause()
        app._refresh_status()
        await pilot.pause()
        wide = next(row.plain for row in section(app, "Todo").query(SidebarRow) if row.key == "task:0:0")

        assert len(wide) > len(narrow) + 20
        assert wide.endswith("…"), "rows still clip, but to the real content width"
