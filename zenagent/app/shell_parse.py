"""Quote-aware shell command tokenizer, wrapper stripper, and rm analyzer.

Pure stdlib leaf module (zero imports from ``zenagent.app``, ``zenagent.cli``,
or ``zenagent.agent``). Bounded single-pass scanner designed to eliminate
quoting/comment/wrapper bypasses and false positives without claiming to be a
full POSIX shell evaluator.
"""

from __future__ import annotations

from dataclasses import dataclass

__all__ = [
    "ParsedCommand",
    "RmAnalysis",
    "analyze_rm",
    "parse_shell_commands",
]

_MAX_SUBST_DEPTH = 8

_SHELL_WRAPPERS = frozenset(
    {"sudo", "doas", "env", "command", "time", "nice", "nohup", "timeout"}
)

# Wrapper flags that consume the immediately following argument token.
_WRAPPER_ARG_FLAGS: dict[str, frozenset[str]] = {
    "sudo": frozenset({"-u", "-g", "-C", "-p", "-h", "-r", "-t", "-U", "-D"}),
    "doas": frozenset({"-u"}),
    "env": frozenset({"-u", "-C", "-S"}),
    "nice": frozenset({"-n"}),
    "timeout": frozenset({"-k", "-s"}),
}

_LOOKUP_BUILTINS = frozenset({"which", "type"})


@dataclass(frozen=True)
class ParsedCommand:
    """One parsed command segment (or extracted command substitution)."""

    executable: str
    raw_executable: str
    wrappers: tuple[str, ...]
    args: tuple[str, ...]
    raw_args: tuple[str, ...]
    redirections: tuple[tuple[str, str], ...]
    is_lookup_only: bool = False
    incomplete: bool = False


@dataclass(frozen=True)
class RmAnalysis:
    """Flag and target breakdown for an ``rm`` invocation."""

    recursive: bool
    force: bool
    targets: tuple[str, ...]
    raw_targets: tuple[str, ...]
    incomplete: bool = False


@dataclass(frozen=True)
class _Token:
    text: str
    raw: str
    kind: str  # "word" | "sep" | "redir"
    incomplete: bool = False


def _find_matching_paren(src: str, start: int, *, _depth: int = 0) -> tuple[int, bool]:
    """Return ``(end_index, complete)`` for ``$(...)`` starting at ``start`` (after ``$(``)."""
    if _depth > _MAX_SUBST_DEPTH * 2:
        return len(src), False
    i = start
    n = len(src)
    in_sq = False
    in_dq = False
    while i < n:
        ch = src[i]
        if in_sq:
            if ch == "'":
                in_sq = False
            i += 1
            continue
        if in_dq:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                in_dq = False
            elif ch == "$" and i + 1 < n and src[i + 1] == "(":
                end, ok = _find_matching_paren(src, i + 2, _depth=_depth + 1)
                if not ok:
                    return len(src), False
                i = end + 1
                continue
            i += 1
            continue
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "'":
            in_sq = True
        elif ch == '"':
            in_dq = True
        elif ch == "$" and i + 1 < n and src[i + 1] == "(":
            end, ok = _find_matching_paren(src, i + 2, _depth=_depth + 1)
            if not ok:
                return len(src), False
            i = end + 1
            continue
        elif ch == "(":
            end, ok = _find_matching_paren(src, i + 1, _depth=_depth + 1)
            if not ok:
                return len(src), False
            i = end + 1
            continue
        elif ch == ")":
            return i, True
        i += 1
    return n, False


def _find_matching_backtick(src: str, start: int) -> tuple[int, bool]:
    """Return ``(end_index, complete)`` for `` `...` `` starting after opening backtick."""
    i = start
    n = len(src)
    while i < n:
        ch = src[i]
        if ch == "\\" and i + 1 < n:
            i += 2
            continue
        if ch == "`":
            return i, True
        i += 1
    return n, False


def _scan_tokens(command: str, depth: int = 0) -> tuple[list[_Token], list[str]]:
    """Tokenize ``command`` into words/separators/redirections and collect nested substitutions."""
    tokens: list[_Token] = []
    substitutions: list[str] = []
    n = len(command)
    i = 0

    while i < n:
        ch = command[i]
        if ch in " \t\r":
            i += 1
            continue
        if ch == "#":
            # Comment runs to end of line.
            nl = command.find("\n", i)
            i = n if nl == -1 else nl
            continue
        if ch == "\n" or ch == ";":
            tokens.append(_Token(ch, ch, "sep"))
            i += 1
            continue
        if ch in "&|":
            if i + 1 < n and command[i + 1] == ch:
                op = command[i : i + 2]
                tokens.append(_Token(op, op, "sep"))
                i += 2
            elif ch == "&" and i + 1 < n and command[i + 1] == ">":
                op = "&>>" if i + 2 < n and command[i + 2] == ">" else "&>"
                tokens.append(_Token(op, op, "redir"))
                i += len(op)
            else:
                tokens.append(_Token(ch, ch, "sep"))
                i += 1
            continue
        if ch in "<>":
            if ch == ">" and i + 1 < n and command[i + 1] == ">":
                tokens.append(_Token(">>", ">>", "redir"))
                i += 2
            elif ch == "<" and i + 1 < n and command[i + 1] == "<":
                tokens.append(_Token("<<", "<<", "redir"))
                i += 2
            else:
                tokens.append(_Token(ch, ch, "redir"))
                i += 1
            continue
        # fd-prefixed redirection like 2>, 2>>, 1>, 2>&1
        if ch.isdigit() and i + 1 < n and command[i + 1] in "<>":
            j = i + 1
            if command[j : j + 2] in (">>", "<<"):
                j += 2
            else:
                j += 1
            if j < n and command[j] == "&":
                # e.g. 2>&1 — consume target fd digits as one redir-like word
                j += 1
                while j < n and command[j].isdigit():
                    j += 1
                raw = command[i:j]
                tokens.append(_Token(raw, raw, "word"))
                i = j
                continue
            op = command[i:j]
            tokens.append(_Token(op, op, "redir"))
            i = j
            continue

        # Word token
        start = i
        buf: list[str] = []
        incomplete = False
        while i < n:
            c = command[i]
            if c in " \t\r\n;|&<>":
                break
            if c == "'":
                i += 1
                close = command.find("'", i)
                if close == -1:
                    buf.append(command[i:])
                    incomplete = True
                    i = n
                    break
                buf.append(command[i:close])
                i = close + 1
                continue
            if c == '"':
                i += 1
                while i < n:
                    dc = command[i]
                    if dc == "\\" and i + 1 < n:
                        nxt = command[i + 1]
                        if nxt in ('"', "\\", "$", "`", "\n"):
                            buf.append(nxt)
                            i += 2
                            continue
                    if dc == '"':
                        i += 1
                        break
                    if dc == "$" and i + 1 < n and command[i + 1] == "(":
                        end, ok = _find_matching_paren(command, i + 2)
                        inner = command[i + 2 : end]
                        if depth < _MAX_SUBST_DEPTH:
                            substitutions.append(inner)
                        buf.append(command[i : end + (1 if ok else 0)])
                        if not ok:
                            incomplete = True
                        i = end + (1 if ok else 0)
                        continue
                    if dc == "`":
                        end, ok = _find_matching_backtick(command, i + 1)
                        inner = command[i + 1 : end]
                        if depth < _MAX_SUBST_DEPTH:
                            substitutions.append(inner)
                        buf.append(command[i : end + (1 if ok else 0)])
                        if not ok:
                            incomplete = True
                        i = end + (1 if ok else 0)
                        continue
                    buf.append(dc)
                    i += 1
                else:
                    incomplete = True
                continue
            if c == "\\" and i + 1 < n:
                buf.append(command[i + 1])
                i += 2
                continue
            if c == "$" and i + 1 < n and command[i + 1] == "(":
                end, ok = _find_matching_paren(command, i + 2)
                inner = command[i + 2 : end]
                if depth < _MAX_SUBST_DEPTH:
                    substitutions.append(inner)
                buf.append(command[i : end + (1 if ok else 0)])
                if not ok:
                    incomplete = True
                i = end + (1 if ok else 0)
                continue
            if c == "`":
                end, ok = _find_matching_backtick(command, i + 1)
                inner = command[i + 1 : end]
                if depth < _MAX_SUBST_DEPTH:
                    substitutions.append(inner)
                buf.append(command[i : end + (1 if ok else 0)])
                if not ok:
                    incomplete = True
                i = end + (1 if ok else 0)
                continue
            buf.append(c)
            i += 1
        tokens.append(_Token("".join(buf), command[start:i], "word", incomplete=incomplete))
    return tokens, substitutions


def _is_env_assignment(token: _Token) -> bool:
    raw = token.raw
    if "=" not in token.text or raw.startswith(("=", "/", "-", "'", '"')):
        return False
    name = token.text.split("=", 1)[0]
    return bool(name) and (name[0].isalpha() or name[0] == "_") and all(
        c.isalnum() or c == "_" for c in name
    )


def _basename(executable: str) -> str:
    if "/" in executable:
        return executable.rsplit("/", 1)[-1]
    return executable


def _build_command(segment: list[_Token]) -> ParsedCommand | None:
    words: list[_Token] = []
    redirections: list[tuple[str, str]] = []
    incomplete = any(tok.incomplete for tok in segment)

    i = 0
    while i < len(segment):
        tok = segment[i]
        if tok.kind == "redir":
            target = ""
            if i + 1 < len(segment) and segment[i + 1].kind == "word":
                target = segment[i + 1].text
                i += 2
            else:
                i += 1
            redirections.append((tok.text, target))
            continue
        words.append(tok)
        i += 1

    # Strip leading VAR=value assignments.
    idx = 0
    while idx < len(words) and _is_env_assignment(words[idx]):
        idx += 1

    wrappers: list[str] = []
    is_lookup_only = False

    while idx < len(words):
        base = _basename(words[idx].text).lower()
        if base not in _SHELL_WRAPPERS:
            break
        wrappers.append(base)
        idx += 1
        arg_flags = _WRAPPER_ARG_FLAGS.get(base, frozenset())
        # Skip wrapper options and their arguments.
        while idx < len(words):
            opt = words[idx].text
            if opt == "--":
                idx += 1
                break
            if base == "command" and opt in ("-v", "-V"):
                is_lookup_only = True
                idx += 1
                continue
            if opt.startswith("-") and opt != "-":
                idx += 1
                if opt in arg_flags and idx < len(words):
                    idx += 1
                continue
            if _is_env_assignment(words[idx]):
                idx += 1
                continue
            break
        # timeout takes a positional duration argument before the wrapped command.
        if base == "timeout" and idx < len(words) and not words[idx].text.startswith("-"):
            idx += 1

    if idx >= len(words):
        if not redirections and not incomplete:
            return None
        return ParsedCommand(
            executable="",
            raw_executable="",
            wrappers=tuple(wrappers),
            args=(),
            raw_args=(),
            redirections=tuple(redirections),
            is_lookup_only=is_lookup_only,
            incomplete=incomplete,
        )

    cmd_tok = words[idx]
    executable = _basename(cmd_tok.text).lower()
    arg_tokens = words[idx + 1 :]
    args = tuple(t.text for t in arg_tokens)
    raw_args = tuple(t.raw for t in arg_tokens)

    before_eoo: list[str] = []
    for a in args:
        if a == "--":
            break
        before_eoo.append(a)
    if executable in _LOOKUP_BUILTINS or any(a in ("--help", "--version") for a in before_eoo):
        is_lookup_only = True

    return ParsedCommand(
        executable=executable,
        raw_executable=cmd_tok.text,
        wrappers=tuple(wrappers),
        args=args,
        raw_args=raw_args,
        redirections=tuple(redirections),
        is_lookup_only=is_lookup_only,
        incomplete=incomplete,
    )


def parse_shell_commands(command: str, *, _depth: int = 0) -> list[ParsedCommand]:
    """Parse ``command`` into command segments plus nested ``$(...)`` / backtick commands."""
    if not command or not command.strip():
        return []
    tokens, substitutions = _scan_tokens(command, depth=_depth)
    commands: list[ParsedCommand] = []
    segment: list[_Token] = []
    for tok in tokens:
        if tok.kind == "sep":
            if segment:
                parsed = _build_command(segment)
                if parsed is not None:
                    commands.append(parsed)
                segment = []
        else:
            segment.append(tok)
    if segment:
        parsed = _build_command(segment)
        if parsed is not None:
            commands.append(parsed)

    if _depth < _MAX_SUBST_DEPTH:
        for inner in substitutions:
            commands.extend(parse_shell_commands(inner, _depth=_depth + 1))
    return commands


def analyze_rm(cmd: ParsedCommand) -> RmAnalysis | None:
    """Analyze an ``rm`` command's flags and targets, or return ``None`` if not an ``rm`` execution."""
    if cmd.executable != "rm" or cmd.is_lookup_only:
        return None
    recursive = False
    force = False
    targets: list[str] = []
    raw_targets: list[str] = []
    end_of_options = False

    for arg, raw in zip(cmd.args, cmd.raw_args, strict=True):
        if not end_of_options and arg == "--":
            end_of_options = True
            continue
        if not end_of_options and arg.startswith("-") and arg != "-":
            if arg.startswith("--"):
                lowered = arg.lower()
                if lowered == "--recursive":
                    recursive = True
                elif lowered == "--force":
                    force = True
            else:
                flags = arg[1:].lower()
                if "r" in flags:
                    recursive = True
                if "f" in flags:
                    force = True
            continue
        targets.append(arg)
        raw_targets.append(raw)

    return RmAnalysis(
        recursive=recursive,
        force=force,
        targets=tuple(targets),
        raw_targets=tuple(raw_targets),
        incomplete=cmd.incomplete,
    )
