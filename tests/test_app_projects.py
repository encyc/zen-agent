"""Project-level state housekeeping: deleting a project moves its transcripts
into the project's own trash and never touches the folder on disk."""

from zenagent import project
from zenagent.app.projects import trash_project_sessions


def _seed(root):
    (root / ".git").mkdir(parents=True)
    sessions = project.project_sessions_dir(root=root)
    sessions.mkdir(parents=True)
    return sessions


def test_moves_transcripts_and_their_task_dirs_into_the_project_trash(tmp_path):
    root = tmp_path / "repo"
    sessions = _seed(root)
    first = sessions / "20260101-000000.jsonl"
    first.write_text('{"type": "meta"}\n')
    tasks = sessions / "subagents" / first.stem
    tasks.mkdir(parents=True)
    (tasks / "call-1.jsonl").write_text("{}\n")
    archived = sessions / "20260102-000000.jsonl"
    archived.write_text("{}\n")

    assert trash_project_sessions(root) == 2

    trash = sessions / ".trash"
    assert (trash / first.name).is_file()
    assert (trash / archived.name).is_file()
    assert (trash / f"{first.stem}.subagents" / "call-1.jsonl").is_file()
    assert not first.exists() and not archived.exists()


def test_a_missing_sessions_dir_is_a_no_op(tmp_path):
    root = tmp_path / "never-opened"
    root.mkdir()
    assert trash_project_sessions(root) == 0


def test_an_existing_trash_name_is_kept_apart(tmp_path):
    root = tmp_path / "repo"
    sessions = _seed(root)
    (sessions / ".trash").mkdir()
    (sessions / ".trash" / "20260101-000000.jsonl").write_text("older\n")
    (sessions / "20260101-000000.jsonl").write_text("newer\n")

    assert trash_project_sessions(root) == 1

    assert (sessions / ".trash" / "20260101-000000.jsonl").read_text() == "older\n"
    assert len(list((sessions / ".trash").glob("20260101-000000*.jsonl"))) == 2
