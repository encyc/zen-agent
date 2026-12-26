"""Skills: frontmatter parsing, discovery order, the read_skill tool, prompt index."""

from pathlib import Path

from zenagent.skills import (
    MAX_INDEX_BYTES,
    Skill,
    build_skill_tool,
    default_skill_roots,
    discover_skills,
    skills_prompt_index,
)


def make_skill(root: Path, directory: str, text: str) -> Path:
    path = root / directory / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text(text, encoding="utf-8")
    return path


def test_discovers_frontmatter_name_and_description(tmp_path):
    make_skill(
        tmp_path,
        "pdf",
        "---\nname: pdf-report\ndescription: Build a PDF report\n---\n\nStep one.\n",
    )
    skills, warnings = discover_skills([tmp_path])
    assert warnings == []
    assert [skill.name for skill in skills] == ["pdf-report"]
    assert skills[0].description == "Build a PDF report"
    assert skills[0].body.strip() == "Step one."


def test_falls_back_to_directory_name_and_first_body_line(tmp_path):
    make_skill(tmp_path, "deploy", "# Deploy\n\nPush to production carefully.\n")
    skills, warnings = discover_skills([tmp_path])
    assert warnings == []
    assert skills[0].name == "deploy"
    assert "Push to production" in skills[0].description


def test_unclosed_frontmatter_is_reported_and_skipped(tmp_path):
    make_skill(tmp_path, "broken", "---\nname: broken\nno closing fence\n")
    skills, warnings = discover_skills([tmp_path])
    assert skills == []
    assert warnings and "not closed" in warnings[0]


def test_bad_frontmatter_line_is_reported(tmp_path):
    make_skill(tmp_path, "bad", "---\njust a line without colon\n---\nbody\n")
    skills, warnings = discover_skills([tmp_path])
    assert skills == []
    assert warnings and "bad frontmatter line" in warnings[0]


def test_yaml_block_scalars_and_nested_metadata_are_read(tmp_path):
    """Real SKILL.md files use ``>-`` and ``triggers:``; neither may skip a skill."""
    make_skill(
        tmp_path,
        "aminer",
        "---\n"
        "name: aminer\n"
        "description: >-\n"
        "  Query academic data.\n"
        "  当用户需要查询论文时使用。\n"
        "compatibility:\n"
        "  requires:\n"
        "    - python3\n"
        "triggers:\n"
        "  - papers\n"
        "---\nbody\n",
    )
    skills, warnings = discover_skills([tmp_path])
    assert warnings == []
    assert skills[0].name == "aminer"
    assert "Query academic data." in skills[0].description
    assert "查询论文" in skills[0].description


def test_literal_block_scalar_keeps_its_lines(tmp_path):
    from zenagent.frontmatter import parse_frontmatter

    meta, _body, problem = parse_frontmatter(
        "---\ndescription: |\n  line one\n  line two\n---\nbody\n"
    )
    assert problem is None
    assert meta["description"] == "line one line two"


def test_project_root_wins_over_user_root(tmp_path):
    project = tmp_path / "project"
    user = tmp_path / "user"
    make_skill(project, "one", "---\nname: shared\ndescription: project version\n---\n")
    make_skill(user, "one", "---\nname: shared\ndescription: user version\n---\n")
    skills, warnings = discover_skills([project, user])
    assert len(skills) == 1
    assert skills[0].description == "project version"
    assert warnings and "duplicate skill" in warnings[0]


def test_directories_without_skill_md_are_ignored(tmp_path):
    (tmp_path / "not-a-skill").mkdir()
    (tmp_path / "not-a-skill" / "README.md").write_text("hi")
    assert discover_skills([tmp_path]) == ([], [])


def test_read_skill_tool_returns_the_body_and_rejects_unknown_names():
    import asyncio

    skills = [
        Skill(name="deploy", description="d", path=Path("/x/SKILL.md"), body="do it"),
    ]
    tool = build_skill_tool(skills)
    result = asyncio.run(tool.execute("c1", {"name": "deploy"}, None))
    assert result.is_error is False
    assert result.content[0].text == "do it"
    assert result.details["skill"] == "deploy"

    missing = asyncio.run(tool.execute("c2", {"name": "ghost"}, None))
    assert missing.is_error is True
    assert "deploy" in missing.content[0].text


def test_prompt_index_lists_skills_and_is_bounded():
    skills = [
        Skill(name=f"s{i}", description="x" * 60, path=Path("/x"), body="")
        for i in range(200)
    ]
    index = skills_prompt_index(skills, max_bytes=400)
    assert "s0" in index
    assert "more skills omitted" in index
    assert len(index.encode()) <= 400 + 100


def test_empty_skills_produce_no_index():
    assert skills_prompt_index([]) == ""
    assert MAX_INDEX_BYTES > 0


def test_default_roots_put_the_project_first(tmp_path):
    roots = default_skill_roots(tmp_path)
    assert roots[0] == tmp_path / ".zenagent" / "skills"
    assert roots[1] == tmp_path / ".agents" / "skills"
    # Both user tiers follow, zen's own layout before the cross-harness one.
    assert roots[2].name == "skills"
    assert roots[3].parent.name == ".agents"


def test_the_cross_harness_directory_is_discovered(tmp_path, monkeypatch):
    """``.agents/skills`` is the shape Codex/Cursor/Copilot read; zen joins it."""
    from zenagent.skills import default_skill_roots

    home = tmp_path / "home"
    project = tmp_path / "repo"
    (project / ".git").mkdir(parents=True)
    make_skill(project, ".agents/skills/shared", "---\ndescription: Shared skill\n---\n")
    make_skill(home, ".agents/skills/loose", "---\ndescription: Loose skill\n---\n")
    monkeypatch.setattr("zenagent.project.zenagent_home", lambda: home / ".zenagent")
    monkeypatch.setattr(Path, "home", lambda: home)
    skills, _warnings = discover_skills(default_skill_roots(project))
    assert {skill.name for skill in skills} == {"shared", "loose"}


def test_an_identical_duplicate_is_quiet_but_a_diverged_one_warns(tmp_path):
    """A library copied or symlinked between roots is normal; a fork is not."""
    project, shared = tmp_path / "project", tmp_path / "user"
    body = "---\ndescription: Same\n---\nStep one.\n"
    make_skill(project, "same", body)
    make_skill(shared, "same", body)
    assert discover_skills([project, shared])[1] == []

    (shared / "same" / "SKILL.md").write_text(
        "---\ndescription: Forked\n---\nStep two.\n", encoding="utf-8"
    )
    warnings = discover_skills([project, shared])[1]
    assert warnings and "differs" in warnings[0]


def test_routing_hint_keeps_the_headline_and_the_trigger():
    from zenagent.skills import routing_hint

    hint = routing_hint(
        "Compare coding agents on pass rate and cost. "
        "Use when choosing between agents.",
        90,
    )
    assert hint.startswith("Compare coding agents")
    assert "Use when choosing" in hint
    assert len(hint) <= 90


def test_routing_hint_survives_a_description_without_a_trigger():
    from zenagent.skills import routing_hint

    assert routing_hint("Extract frames from videos.", 90) == "Extract frames from videos."


def test_index_shrinks_hints_before_dropping_entries():
    """178 skills must not lose their names just because hints are long."""
    from zenagent.skills import format_skill_entries

    skills = [
        Skill(
            name=f"skill-{index:03d}",
            description="A long-winded description. " * 10,
            path=Path("/x/SKILL.md"),
            body="",
        )
        for index in range(178)
    ]
    entries = format_skill_entries(skills, max_bytes=16384, hint_chars=90)
    assert "more skills omitted" not in entries
    assert len(entries.splitlines()) == 178
    assert len(entries.encode("utf-8")) <= 16384


def test_index_drops_hints_before_dropping_names():
    """Past the hint floor every name still shows, without its hint."""
    from zenagent.skills import format_skill_entries

    skills = [
        Skill(
            name=f"skill-{index:03d}",
            description="A long-winded description. Use when doing the thing. " * 6,
            path=Path("/x/SKILL.md"),
            body="",
        )
        for index in range(200)
    ]
    entries = format_skill_entries(skills, max_bytes=6000, hint_chars=90)
    assert "more skills omitted" not in entries
    lines = entries.splitlines()
    assert len(lines) == 200
    assert lines[0] == "- skill-000"
    assert ":" not in entries


def test_many_diverged_duplicates_collapse_to_one_warning(tmp_path):
    """Nine forks in two roots are one fact, not nine startup lines."""
    project, shared = tmp_path / "project", tmp_path / "user"
    for i in range(3):
        make_skill(project, f"dup{i}", f"---\ndescription: Same {i}\n---\nStep.\n")
        make_skill(shared, f"dup{i}", f"---\ndescription: Fork {i}\n---\nStep.\n")

    warnings = discover_skills([project, shared])[1]

    dupes = [w for w in warnings if "duplicate" in w]
    assert len(dupes) == 1
    assert "3" in dupes[0]


def test_duplicate_skill_details_name_both_paths(tmp_path):
    """The one-line startup warning sends users to doctor; the detail lives here."""
    from zenagent.skills import duplicate_skill_details

    project, shared = tmp_path / "project", tmp_path / "user"
    make_skill(project, "dup", "---\ndescription: Same\n---\nStep.\n")
    make_skill(shared, "dup", "---\ndescription: Fork\n---\nStep.\n")

    details = duplicate_skill_details([project, shared])

    assert len(details) == 1
    assert "dup/SKILL.md" in details[0] and "user/dup" in details[0]
