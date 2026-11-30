"""File tool tests: read/write/edit/list against a temporary tree.

Tools are driven directly (``execute(tool_call_id, args, abort)``) rather than
through the loop; the loop integration is covered by ``test_loop.py``.
"""

import pathlib
import threading

import pytest

from zenagent.agent import active_run
from zenagent.tools import read_state
from zenagent.tools.fs import (
    DEFAULT_READ_LIMIT,
    EDIT_FILE,
    LIST_DIR,
    MAX_READ_LIMIT,
    READ_FILE,
    READ_TRUNCATION_MARKER,
    WRITE_FILE,
)


async def call(tool, **args):
    return await tool.execute("call_1", args, None)


async def test_read_before_write_is_scoped_to_the_agent_run(in_tmp):
    """A read in one session must not license a blind write in another.

    The desktop host keeps several sessions in one process; before the scope,
    "this file was read" was process-wide, so B could overwrite a file only A
    had ever seen.
    """
    target = in_tmp / "a.txt"
    target.write_text("old\n")

    with active_run.bind("session-a"):
        read = await call(READ_FILE, path=str(target))
    assert not read.is_error

    with active_run.bind("session-b"):
        blocked = await call(
            EDIT_FILE, path=str(target), old_string="old", new_string="new"
        )
    assert blocked.is_error
    assert "not been read" in blocked.content[0].text

    # same file, the session that did read it: still allowed
    with active_run.bind("session-a"):
        allowed = await call(
            EDIT_FILE, path=str(target), old_string="old", new_string="new"
        )
    assert not allowed.is_error


async def test_write_file_does_the_disk_write_off_the_loop(in_tmp, monkeypatch):
    """A cold or network disk must not stall the stream while the file lands."""
    seen: dict = {}
    real = pathlib.Path.write_bytes

    def spy(self, data):
        seen["thread"] = threading.get_ident()
        return real(self, data)

    monkeypatch.setattr(pathlib.Path, "write_bytes", spy)

    result = await call(WRITE_FILE, path="slow.txt", content="x")

    assert not result.is_error
    assert seen["thread"] != threading.get_ident()


@pytest.fixture(autouse=True)
def in_tmp(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.fixture(autouse=True)
def fresh_read_state():
    """The read gate is process state; each test starts and ends clean."""
    read_state.reset()
    yield
    read_state.reset()


# ---------------------------------------------------------------------------
# write + read round trip
# ---------------------------------------------------------------------------


async def test_paths_expand_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))

    written = await call(WRITE_FILE, path="~/note.txt", content="hi")
    assert not written.is_error
    assert (home / "note.txt").read_text() == "hi"

    read = await call(READ_FILE, path="~/note.txt")
    assert not read.is_error
    assert read.content[0].text == "hi"


async def test_edit_and_list_expand_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "sub").mkdir(parents=True)
    (home / "sub" / "a.txt").write_text("one\ntwo\n")
    monkeypatch.setenv("HOME", str(home))
    await call(READ_FILE, path="~/sub/a.txt")

    edited = await call(
        EDIT_FILE, path="~/sub/a.txt", old_string="two", new_string="three"
    )
    assert not edited.is_error
    assert (home / "sub" / "a.txt").read_text() == "one\nthree\n"

    listed = await call(LIST_DIR, path="~/sub")
    assert not listed.is_error
    assert "a.txt" in listed.content[0].text


async def test_write_then_read_round_trip():
    written = await call(WRITE_FILE, path="notes/a.txt", content="hello\nworld\n")
    assert not written.is_error
    assert "wrote 12 characters" in written.content[0].text

    read = await call(READ_FILE, path="notes/a.txt")
    assert not read.is_error
    assert read.content[0].text == "hello\nworld\n"


async def test_write_creates_parent_directories():
    result = await call(WRITE_FILE, path="deep/nested/dir/file.txt", content="x")
    assert not result.is_error
    from pathlib import Path

    assert Path("deep/nested/dir/file.txt").read_text() == "x"


async def test_read_missing_file_is_an_error_result():
    result = await call(READ_FILE, path="nope.txt")
    assert result.is_error
    assert "file not found" in result.content[0].text


async def test_read_directory_is_an_error_result():
    from pathlib import Path

    Path("adir").mkdir()
    result = await call(READ_FILE, path="adir")
    assert result.is_error
    assert "directory" in result.content[0].text


@pytest.mark.parametrize(
    "payload, mime",
    [
        (b"\x89PNG\r\n\x1a\n" + b"\x00" * 16, "image/png"),
        # a JPEG header with and without NUL bytes: both old refusal paths must redirect
        (b"\xff\xd8\xff\xe0\x00\x10JFIF\x00" + b"\x00" * 8, "image/jpeg"),
        (b"\xff\xd8\xff" + b"\xff" * 16, "image/jpeg"),
    ],
)
async def test_read_file_points_images_at_read_image(payload, mime):
    from pathlib import Path

    Path("shot.dat").write_bytes(payload)
    result = await call(READ_FILE, path="shot.dat")
    assert result.is_error
    assert result.content[0].text == (
        f"refusing to read shot.dat: it is an image ({mime}); call read_image to view it"
    )


async def test_read_binary_file_is_refused():
    from pathlib import Path

    Path("bin.dat").write_bytes(b"abc\x00def")
    result = await call(READ_FILE, path="bin.dat")
    assert result.is_error
    assert "binary" in result.content[0].text


async def test_read_non_utf8_is_refused():
    from pathlib import Path

    Path("latin1.txt").write_bytes("café".encode("latin-1"))
    result = await call(READ_FILE, path="latin1.txt")
    assert result.is_error
    assert "UTF-8" in result.content[0].text


async def test_read_truncates_long_files_with_a_hint():
    from pathlib import Path

    total = DEFAULT_READ_LIMIT + 50
    body = "\n".join(f"line {i}" for i in range(total))
    Path("long.txt").write_text(body)
    result = await call(READ_FILE, path="long.txt")
    assert not result.is_error
    text = result.content[0].text
    assert READ_TRUNCATION_MARKER in text
    assert f"of {total} lines" in text
    assert f"offset={DEFAULT_READ_LIMIT}" in text
    assert text.count("\n") >= DEFAULT_READ_LIMIT - 1
    assert result.details["total_lines"] == total
    assert result.details["truncated"] is True


async def test_read_pages_with_offset_and_limit():
    from pathlib import Path

    Path("page.txt").write_text("\n".join(f"line {i}" for i in range(100)))
    result = await call(READ_FILE, path="page.txt", offset=40, limit=10)
    assert not result.is_error
    text = result.content[0].text
    assert text.splitlines()[:10] == [f"line {i}" for i in range(40, 50)]
    assert READ_TRUNCATION_MARKER in text  # next page is reachable
    assert result.details["offset"] == 40
    assert result.details["limit"] == 10
    assert result.details["total_lines"] == 100


async def test_read_last_page_has_no_next_offset_hint():
    from pathlib import Path

    Path("tail.txt").write_text("\n".join(f"line {i}" for i in range(20)))
    result = await call(READ_FILE, path="tail.txt", offset=15, limit=10)
    assert not result.is_error
    assert result.content[0].text.splitlines() == [f"line {i}" for i in range(15, 20)]
    assert READ_TRUNCATION_MARKER not in result.content[0].text
    assert result.details["truncated"] is False


async def test_read_limit_is_clamped_to_the_maximum():
    from pathlib import Path

    Path("big.txt").write_text("\n".join(f"line {i}" for i in range(MAX_READ_LIMIT + 10)))
    result = await call(READ_FILE, path="big.txt", limit=999_999)
    assert not result.is_error
    assert result.details["limit"] == MAX_READ_LIMIT
    assert len(result.content[0].text.splitlines()) >= MAX_READ_LIMIT


async def test_read_rejects_a_negative_offset():
    from pathlib import Path

    Path("x.txt").write_text("a\nb\n")
    result = await call(READ_FILE, path="x.txt", offset=-1)
    assert result.is_error
    assert "offset" in result.content[0].text


async def test_read_offset_past_eof_is_an_error_result():
    from pathlib import Path

    Path("x.txt").write_text("a\nb\n")
    result = await call(READ_FILE, path="x.txt", offset=99)
    assert result.is_error
    assert "past" in result.content[0].text or "EOF" in result.content[0].text


async def test_write_refuses_to_overwrite_with_a_truncated_read_projection():
    """The model read a truncated page and is about to clobber the file."""
    from pathlib import Path

    total = DEFAULT_READ_LIMIT + 20
    Path("data.txt").write_text("\n".join(f"line {i}" for i in range(total)))
    read = await call(READ_FILE, path="data.txt")
    assert READ_TRUNCATION_MARKER in read.content[0].text

    result = await call(WRITE_FILE, path="data.txt", content=read.content[0].text)
    assert result.is_error
    assert "truncated" in result.content[0].text.lower()
    assert "read_file" in result.content[0].text
    # The original file is untouched.
    assert len(Path("data.txt").read_text().splitlines()) == total


async def test_write_allows_a_shorter_normal_overwrite():
    from pathlib import Path

    Path("data.txt").write_text("long content " * 100)
    await call(READ_FILE, path="data.txt")
    result = await call(WRITE_FILE, path="data.txt", content="short")
    assert not result.is_error
    assert Path("data.txt").read_text() == "short"


async def test_write_allows_content_with_the_marker_for_a_new_file():
    result = await call(WRITE_FILE, path="new.txt", content="[truncated: showing lines 1-2 of 9]")
    assert not result.is_error


# ---------------------------------------------------------------------------
# edit_file: unique match is the whole point
# ---------------------------------------------------------------------------


async def test_edit_replaces_a_unique_match():
    from pathlib import Path

    Path("code.py").write_text("def f():\n    return 1\n")
    await call(READ_FILE, path="code.py")
    result = await call(
        EDIT_FILE, path="code.py", old_string="return 1", new_string="return 2"
    )
    assert not result.is_error
    assert Path("code.py").read_text() == "def f():\n    return 2\n"


async def test_edit_with_two_matches_refuses_and_leaves_file_untouched():
    from pathlib import Path

    original = "x = 1\ny = 1\n"
    Path("two.py").write_text(original)
    await call(READ_FILE, path="two.py")
    result = await call(EDIT_FILE, path="two.py", old_string="= 1", new_string="= 2")
    assert result.is_error
    assert "2 times" in result.content[0].text
    assert "nothing changed" in result.content[0].text
    assert Path("two.py").read_text() == original  # Review Focus #4


async def test_edit_with_zero_matches_refuses():
    from pathlib import Path

    Path("one.py").write_text("a\n")
    await call(READ_FILE, path="one.py")
    result = await call(EDIT_FILE, path="one.py", old_string="zzz", new_string="b")
    assert result.is_error
    assert "not found" in result.content[0].text
    assert Path("one.py").read_text() == "a\n"


async def test_edit_with_empty_old_string_refuses():
    from pathlib import Path

    Path("f.txt").write_text("abc")
    result = await call(EDIT_FILE, path="f.txt", old_string="", new_string="x")
    assert result.is_error
    assert Path("f.txt").read_text() == "abc"


# ---------------------------------------------------------------------------
# list_dir
# ---------------------------------------------------------------------------


async def test_list_dir_marks_directories_and_sizes():
    from pathlib import Path

    Path("tree/sub").mkdir(parents=True)
    Path("tree/file.txt").write_text("12345")
    result = await call(LIST_DIR, path="tree")
    assert not result.is_error
    text = result.content[0].text
    assert "2 entries" in text
    assert "d  sub/" in text
    assert "f  file.txt" in text
    assert "5 B" in text
    # directories sort before files
    assert text.index("d  sub/") < text.index("f  file.txt")


async def test_list_dir_missing_is_an_error_result():
    result = await call(LIST_DIR, path="ghost")
    assert result.is_error
    assert "not found" in result.content[0].text


# ---------------------------------------------------------------------------
# read gate: edit_file / write_file refuse files the model has not seen
# ---------------------------------------------------------------------------


async def test_edit_refuses_a_file_never_read():
    from pathlib import Path

    Path("code.py").write_text("x = 1\n")
    result = await call(
        EDIT_FILE, path="code.py", old_string="x = 1", new_string="x = 2"
    )
    assert result.is_error
    assert "has not been read yet" in result.content[0].text
    assert "read_file" in result.content[0].text
    assert Path("code.py").read_text() == "x = 1\n"  # untouched


async def test_edit_refuses_after_an_external_modification():
    from pathlib import Path

    Path("code.py").write_text("x = 1\n")
    await call(READ_FILE, path="code.py")
    Path("code.py").write_text("x = 22\n")  # the user or a formatter, mid-session
    result = await call(
        EDIT_FILE, path="code.py", old_string="x = 22", new_string="x = 3"
    )
    assert result.is_error
    assert "modified since it was last read" in result.content[0].text
    assert Path("code.py").read_text() == "x = 22\n"  # untouched


async def test_read_refreshes_a_stale_fingerprint():
    from pathlib import Path

    Path("code.py").write_text("x = 1\n")
    await call(READ_FILE, path="code.py")
    Path("code.py").write_text("x = 22\n")
    await call(READ_FILE, path="code.py")
    result = await call(
        EDIT_FILE, path="code.py", old_string="x = 22", new_string="x = 3"
    )
    assert not result.is_error


async def test_edit_after_edit_needs_no_second_read():
    from pathlib import Path

    Path("code.py").write_text("a\nb\n")
    await call(READ_FILE, path="code.py")
    first = await call(EDIT_FILE, path="code.py", old_string="a", new_string="A")
    second = await call(EDIT_FILE, path="code.py", old_string="b", new_string="B")
    assert not first.is_error and not second.is_error
    assert Path("code.py").read_text() == "A\nB\n"


async def test_write_refuses_overwriting_a_file_never_read():
    from pathlib import Path

    Path("data.txt").write_text("original\n")
    result = await call(WRITE_FILE, path="data.txt", content="clobber\n")
    assert result.is_error
    assert "has not been read yet" in result.content[0].text
    assert Path("data.txt").read_text() == "original\n"  # untouched


async def test_write_refuses_after_an_external_modification():
    from pathlib import Path

    Path("data.txt").write_text("v1\n")
    await call(READ_FILE, path="data.txt")
    Path("data.txt").write_text("v22\n")
    result = await call(WRITE_FILE, path="data.txt", content="v3\n")
    assert result.is_error
    assert "modified since it was last read" in result.content[0].text
    assert Path("data.txt").read_text() == "v22\n"  # untouched


async def test_write_of_a_new_file_needs_no_read():
    from pathlib import Path

    result = await call(WRITE_FILE, path="new.txt", content="hi\n")
    assert not result.is_error
    assert Path("new.txt").read_text() == "hi\n"


async def test_the_read_gate_tracks_resolved_paths():
    """The same file under a different spelling is the same fingerprint."""
    from pathlib import Path

    Path("sub").mkdir()
    Path("sub/code.py").write_text("x = 1\n")
    await call(READ_FILE, path="sub/./code.py")
    result = await call(
        EDIT_FILE, path="sub/code.py", old_string="x = 1", new_string="x = 2"
    )
    assert not result.is_error
    assert Path("sub/code.py").read_text() == "x = 2\n"


# ---------------------------------------------------------------------------
# schemas must be truthful: the loop validates against them
# ---------------------------------------------------------------------------


async def test_schemas_declare_required_arguments():
    assert READ_FILE.parameters["required"] == ["path"]
    assert WRITE_FILE.parameters["required"] == ["path", "content"]
    assert EDIT_FILE.parameters["required"] == ["path", "old_string", "new_string"]
    assert LIST_DIR.parameters["required"] == ["path"]
    for tool in (READ_FILE, WRITE_FILE, EDIT_FILE, LIST_DIR):
        assert tool.parameters["type"] == "object"
        for name in tool.parameters["required"]:
            assert name in tool.parameters["properties"]


async def test_tools_are_validated_by_the_loop_before_execution():
    """A missing required argument never reaches the tool body."""
    from zenagent.agent.validate import validate_arguments

    assert validate_arguments(WRITE_FILE.parameters, {"path": "a"}) is not None
    assert validate_arguments(WRITE_FILE.parameters, {"path": "a", "content": "b"}) is None


# ---------------------------------------------------------------------------
# S1-T5: unified diff in tool details
# ---------------------------------------------------------------------------


async def test_edit_result_carries_a_unified_diff():
    from pathlib import Path

    Path("d.py").write_text("a = 1\nb = 2\n")
    await call(READ_FILE, path="d.py")
    result = await call(EDIT_FILE, path="d.py", old_string="b = 2", new_string="b = 99")
    diff = result.details["diff"]
    assert "-b = 2" in diff and "+b = 99" in diff
    assert diff.startswith("--- a/d.py") and "+++ b/d.py" in diff


async def test_write_result_diff_for_new_file_is_all_additions():
    result = await call(WRITE_FILE, path="new.txt", content="line1\nline2\n")
    diff = result.details["diff"]
    assert "+line1" in diff and "+line2" in diff
    assert "-line1" not in diff


async def test_write_result_diff_for_overwrite_shows_removals():
    from pathlib import Path

    Path("f.txt").write_text("old\n")
    await call(READ_FILE, path="f.txt")
    result = await call(WRITE_FILE, path="f.txt", content="brand new\n")
    diff = result.details["diff"]
    assert "-old" in diff and "+brand new" in diff


async def test_huge_diff_is_truncated():
    from zenagent.tools.fs import MAX_DIFF_LINES, unified_diff

    diff = unified_diff("big.txt", "", "\n".join(f"line{i}" for i in range(500)))
    assert "more diff lines" in diff
    assert len(diff.splitlines()) <= MAX_DIFF_LINES + 1


async def test_write_refuses_a_short_page_one_line_past_the_default():
    """The canonical near-boundary case: footer makes the page *longer* on disk."""
    from pathlib import Path

    from zenagent.tools.fs import DEFAULT_READ_LIMIT

    lines = DEFAULT_READ_LIMIT + 1
    Path("near.txt").write_text("\n".join("x" for _ in range(lines)))
    read = await call(READ_FILE, path="near.txt")
    assert READ_TRUNCATION_MARKER in read.content[0].text

    result = await call(WRITE_FILE, path="near.txt", content=read.content[0].text)
    assert result.is_error
    assert len(Path("near.txt").read_text().splitlines()) == lines


async def test_write_refuses_a_budget_truncated_whole_file_projection():
    """A whole-file read capped by the kernel budget has no page footer."""
    from pathlib import Path

    from zenagent.agent.result_budget import apply_result_budget

    Path("huge.txt").write_text("H" * 150_000)
    read = await call(READ_FILE, path="huge.txt")
    # The loop applies the kernel budget before the model sees the result.
    projected = apply_result_budget(
        type(read)(content=read.content, details=read.details)
    )
    assert projected.details["budget"]["truncated"] is True

    result = await call(
        WRITE_FILE, path="huge.txt", content=projected.content[0].text
    )
    assert result.is_error
    assert Path("huge.txt").stat().st_size == 150_000


async def test_write_refuses_a_crlf_truncated_page():
    from pathlib import Path

    body = "\r\n".join(f"line {i}" for i in range(DEFAULT_READ_LIMIT + 5))
    Path("crlf.txt").write_bytes(body.encode())
    read = await call(READ_FILE, path="crlf.txt")
    assert READ_TRUNCATION_MARKER in read.content[0].text

    result = await call(WRITE_FILE, path="crlf.txt", content=read.content[0].text)
    assert result.is_error
    assert Path("crlf.txt").read_bytes().decode().splitlines() == [
        f"line {i}" for i in range(DEFAULT_READ_LIMIT + 5)
    ]


async def test_read_limit_zero_is_rejected_not_silently_defaulted():
    from pathlib import Path

    Path("x.txt").write_text("a\nb\n")
    result = await call(READ_FILE, path="x.txt", limit=0)
    assert result.is_error
    assert "limit" in result.content[0].text


async def test_read_empty_file_with_offset_past_eof_is_an_error():
    from pathlib import Path

    Path("empty.txt").write_text("")
    result = await call(READ_FILE, path="empty.txt", offset=3)
    assert result.is_error
    assert "past" in result.content[0].text or "EOF" in result.content[0].text


# ---------------------------------------------------------------------------
# write_file / edit_file: keep the existing file's CRLF and BOM conventions
# ---------------------------------------------------------------------------


async def test_write_keeps_crlf_when_given_lf_content():
    from pathlib import Path

    Path("win.txt").write_bytes(b"one\r\ntwo\r\n")
    await call(READ_FILE, path="win.txt")
    result = await call(WRITE_FILE, path="win.txt", content="one\ntwo\nthree\n")
    assert not result.is_error
    assert Path("win.txt").read_bytes() == b"one\r\ntwo\r\nthree\r\n"


async def test_write_keeps_bom_and_crlf_of_the_existing_file():
    from pathlib import Path

    Path("bom.txt").write_bytes(b"\xef\xbb\xbfone\r\ntwo\r\n")
    await call(READ_FILE, path="bom.txt")
    result = await call(WRITE_FILE, path="bom.txt", content="one\ntwo\nthree\n")
    assert not result.is_error
    assert Path("bom.txt").read_bytes() == b"\xef\xbb\xbfone\r\ntwo\r\nthree\r\n"


async def test_write_does_not_double_convert_content_already_using_crlf():
    from pathlib import Path

    Path("win.txt").write_bytes(b"a\r\nb\r\n")
    await call(READ_FILE, path="win.txt")
    result = await call(WRITE_FILE, path="win.txt", content="a\r\nb\r\nc\r\n")
    assert not result.is_error
    assert Path("win.txt").read_bytes() == b"a\r\nb\r\nc\r\n"


async def test_write_new_file_stays_lf_without_a_bom():
    from pathlib import Path

    result = await call(WRITE_FILE, path="new.txt", content="a\nb\n")
    assert not result.is_error
    assert Path("new.txt").read_bytes() == b"a\nb\n"


async def test_edit_keeps_crlf_and_accepts_an_lf_old_string():
    from pathlib import Path

    Path("win.py").write_bytes(b"alpha\r\nbeta\r\ngamma\r\n")
    await call(READ_FILE, path="win.py")
    result = await call(
        EDIT_FILE,
        path="win.py",
        old_string="beta\ngamma",
        new_string="beta\nDELTA",
    )
    assert not result.is_error
    assert Path("win.py").read_bytes() == b"alpha\r\nbeta\r\nDELTA\r\n"


async def test_edit_keeps_bom_and_crlf_after_the_edit():
    from pathlib import Path

    Path("bom.py").write_bytes(b"\xef\xbb\xbfhello\r\nworld\r\n")
    await call(READ_FILE, path="bom.py")
    result = await call(
        EDIT_FILE, path="bom.py", old_string="world", new_string="there"
    )
    assert not result.is_error
    assert Path("bom.py").read_bytes() == b"\xef\xbb\xbfhello\r\nthere\r\n"


# ---------------------------------------------------------------------------
# edit_file: replace_all
# ---------------------------------------------------------------------------


async def test_edit_replace_all_replaces_every_occurrence():
    from pathlib import Path

    Path("vars.py").write_text("a = 1\nb = 1\nc = 1\n")
    await call(READ_FILE, path="vars.py")
    result = await call(
        EDIT_FILE,
        path="vars.py",
        old_string="= 1",
        new_string="= 2",
        replace_all=True,
    )
    assert not result.is_error
    assert Path("vars.py").read_text() == "a = 2\nb = 2\nc = 2\n"
    assert "3 occurrences" in result.content[0].text


async def test_edit_replace_all_with_zero_matches_is_an_error():
    from pathlib import Path

    Path("one.py").write_text("a\n")
    await call(READ_FILE, path="one.py")
    result = await call(
        EDIT_FILE,
        path="one.py",
        old_string="zzz",
        new_string="b",
        replace_all=True,
    )
    assert result.is_error
    assert "not found" in result.content[0].text
    assert Path("one.py").read_text() == "a\n"


async def test_edit_replace_all_false_still_requires_a_unique_match():
    from pathlib import Path

    original = "x = 1\ny = 1\n"
    Path("two.py").write_text(original)
    await call(READ_FILE, path="two.py")
    result = await call(
        EDIT_FILE,
        path="two.py",
        old_string="= 1",
        new_string="= 2",
        replace_all=False,
    )
    assert result.is_error
    assert "2 times" in result.content[0].text
    assert Path("two.py").read_text() == original


async def test_edit_schema_declares_replace_all():
    prop = EDIT_FILE.parameters["properties"]["replace_all"]
    assert prop["type"] == "boolean"
    assert prop.get("default") is False
    assert "replace_all" not in EDIT_FILE.parameters["required"]


async def test_edit_keeps_a_bom_even_when_old_string_mentions_it():
    from pathlib import Path

    Path("bom.py").write_bytes("\ufeffimport os\n".encode())
    await call(READ_FILE, path="bom.py")
    result = await call(EDIT_FILE, path="bom.py", old_string="import os", new_string="import sys")
    assert not result.is_error
    assert Path("bom.py").read_bytes().startswith(b"\xef\xbb\xbf")
    assert "import sys" in Path("bom.py").read_text(encoding="utf-8")


async def test_writing_empty_content_to_a_bom_only_file_truncates_to_zero():
    from pathlib import Path

    Path("bom.txt").write_bytes(b"\xef\xbb\xbf")
    await call(READ_FILE, path="bom.txt")
    result = await call(WRITE_FILE, path="bom.txt", content="")
    assert not result.is_error
    assert Path("bom.txt").read_bytes() == b""


async def test_read_file_can_number_lines(tmp_path):
    (tmp_path / "n.txt").write_text("alpha\nbeta\ngamma\n")
    result = await call(READ_FILE, path="n.txt", line_numbers=True)
    text = result.content[0].text
    assert text.splitlines()[:3] == ["1| alpha", "2| beta", "3| gamma"]
    assert result.details["numbered"] is True

    paged = await call(READ_FILE, path="n.txt", offset=1, limit=1, line_numbers=True)
    assert paged.content[0].text.splitlines()[0] == "2| beta"


async def test_read_file_default_output_is_unchanged(tmp_path):
    (tmp_path / "n.txt").write_text("alpha\nbeta\n")
    result = await call(READ_FILE, path="n.txt")
    assert result.content[0].text == "alpha\nbeta\n"
    assert result.details["numbered"] is False


async def test_write_file_preserves_an_executable_bit(tmp_path):
    script = tmp_path / "run.sh"
    script.write_text("#!/bin/sh\necho old\n")
    script.chmod(0o755)
    await call(READ_FILE, path="run.sh")

    result = await call(WRITE_FILE, path="run.sh", content="#!/bin/sh\necho new\n")
    assert not result.is_error
    assert script.stat().st_mode & 0o111, "the executable bit must survive a rewrite"

    edited = await call(
        EDIT_FILE, path="run.sh", old_string="echo new", new_string="echo newer"
    )
    assert not edited.is_error
    assert script.stat().st_mode & 0o111
