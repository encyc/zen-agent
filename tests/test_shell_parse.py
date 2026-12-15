"""Tests for quote-aware shell command parser and unified rm/risk checks."""

from __future__ import annotations

from zenagent.app.shell_parse import analyze_rm, parse_shell_commands


def test_quotes_and_comments_prevent_false_split() -> None:
    cmds = parse_shell_commands('echo "rm -rf /" # rm -rf /')
    assert len(cmds) == 1
    assert cmds[0].executable == "echo"
    assert cmds[0].args == ("rm -rf /",)
    assert analyze_rm(cmds[0]) is None


def test_wrapper_stripping_with_options() -> None:
    cmds = parse_shell_commands('sudo -u root env -i FOO=1 timeout -k 5 10 /bin/rm "-rf" /')
    assert len(cmds) == 1
    cmd = cmds[0]
    assert cmd.executable == "rm"
    assert cmd.wrappers == ("sudo", "env", "timeout")
    rm = analyze_rm(cmd)
    assert rm is not None
    assert rm.recursive is True
    assert rm.force is True
    assert rm.targets == ("/",)


def test_end_of_options_and_redirections() -> None:
    cmds1 = parse_shell_commands("rm -r foo > -f")
    assert len(cmds1) == 1
    assert cmds1[0].redirections == ((">", "-f"),)
    rm1 = analyze_rm(cmds1[0])
    assert rm1 is not None
    assert rm1.recursive is True
    assert rm1.force is False
    assert rm1.targets == ("foo",)

    cmds2 = parse_shell_commands("rm -r -- -f")
    assert len(cmds2) == 1
    rm2 = analyze_rm(cmds2[0])
    assert rm2 is not None
    assert rm2.recursive is True
    assert rm2.force is False
    assert rm2.targets == ("-f",)


def test_command_substitution_extracted_independently() -> None:
    cmds1 = parse_shell_commands('rm -r "$(pwd)/src" -f')
    executables1 = [c.executable for c in cmds1]
    assert "rm" in executables1
    assert "pwd" in executables1
    rm_cmd = next(c for c in cmds1 if c.executable == "rm")
    rm1 = analyze_rm(rm_cmd)
    assert rm1 is not None
    assert rm1.recursive is True
    assert rm1.force is True
    assert any("$(pwd)" in t for t in rm1.raw_targets)

    cmds2 = parse_shell_commands("echo $(rm -rf /)")
    rm_inner = next((c for c in cmds2 if c.executable == "rm"), None)
    assert rm_inner is not None
    rm2 = analyze_rm(rm_inner)
    assert rm2 is not None
    assert rm2.recursive is True
    assert rm2.force is True
    assert rm2.targets == ("/",)


def test_lookup_only_and_incomplete_quotes() -> None:
    cmds_lookup = parse_shell_commands("command -v rm")
    assert len(cmds_lookup) == 1
    assert cmds_lookup[0].is_lookup_only is True
    assert analyze_rm(cmds_lookup[0]) is None

    cmds_incomplete = parse_shell_commands('rm -rf "/unclosed')
    assert len(cmds_incomplete) == 1
    assert cmds_incomplete[0].incomplete is True
    rm = analyze_rm(cmds_incomplete[0])
    assert rm is not None
    assert rm.incomplete is True
    assert rm.recursive is True
    assert rm.force is True


def test_catastrophic_rm_bypasses_blocked() -> None:
    from zenagent.app.permissions import dangerous_command_reason

    for cmd in (
        "env rm -rf /",
        'timeout 10 /bin/rm "-rf" /',
        "command rm -r / -f",
        "echo ok && sudo rm --recursive --force ~/",
    ):
        assert dangerous_command_reason(cmd) is not None, f"expected block for {cmd!r}"


def test_catastrophic_false_positives_allowed() -> None:
    from zenagent.app.permissions import dangerous_command_reason

    for cmd in (
        'echo "rm -rf /"',
        'git commit -m "fix rm -rf /"',
        "command -v rm",
        "rm -r foo > -f",
    ):
        assert dangerous_command_reason(cmd) is None, f"unexpected block for {cmd!r}"


def test_catastrophic_redirection_and_disruptive_wrappers() -> None:
    from zenagent.app.permissions import dangerous_command_reason

    assert dangerous_command_reason("env reboot") is not None
    assert dangerous_command_reason("echo hi > /dev/sda") is not None
    assert dangerous_command_reason('echo "> /dev/sda"') is None


def test_destructive_rm_and_git_false_positives(tmp_path) -> None:
    from zenagent.app.safety import GuardPolicy, destructive_command_reason

    policy = GuardPolicy(workspace=tmp_path)
    assert destructive_command_reason('git commit -m "git reset --hard"', policy) is None
    assert destructive_command_reason('echo "sudo ls"', policy) is None
    assert destructive_command_reason('rm -r "$(pwd)/src" -f', policy) is not None
    assert destructive_command_reason('rm -rf "/unclosed', policy) is not None
    assert destructive_command_reason("rm -rf ./node_modules", policy) is None


def test_review_help_after_double_dash_does_not_bypass() -> None:
    from zenagent.app.permissions import dangerous_command_reason
    from zenagent.app.safety import GuardPolicy, destructive_command_reason

    assert dangerous_command_reason("rm -rf -- / --help") is not None
    assert dangerous_command_reason("dd if=/dev/zero of=/dev/sda -- --help") is not None
    policy = GuardPolicy(workspace=__import__("pathlib").Path("/tmp/ws"))
    assert destructive_command_reason("git reset --hard -- --help", policy) is not None


def test_review_nested_subst_inside_double_quotes_does_not_swallow_following_cmd() -> None:
    from zenagent.app.permissions import dangerous_command_reason

    cmd = 'echo "$(echo "$(echo hi)")" && rm -rf /'
    assert dangerous_command_reason(cmd) is not None


def test_review_sudo_inline_env_assignment_and_catastrophic_path_variants() -> None:
    from zenagent.app.permissions import dangerous_command_reason

    assert dangerous_command_reason("sudo FOO=1 rm -rf /") is not None
    for variant in ("rm -rf //", "rm -rf /./", "rm -rf /.", 'rm -rf "${HOME}"', "rm -rf ~/*"):
        assert dangerous_command_reason(variant) is not None, f"expected block for {variant!r}"
