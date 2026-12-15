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
