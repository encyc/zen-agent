"""Read-only search tools: ``glob`` and ``grep``.

``glob`` is pure pathlib. ``grep`` prefers ripgrep (fast, respects .gitignore)
and falls back to a pure-Python line scan when ``rg`` is not installed, so the
agent still works on a bare machine.

Both return a bounded result and say so when they truncate. ``grep`` pages by
file (not by hit): a page holds at most ``MAX_GREP_FILES_PER_PAGE`` files with
at most ``MAX_GREP_HITS_PER_FILE`` hits each, and ``skip`` addresses the next
page. Both engines share the same collector and renderer so they paginate
identically.
"""

from __future__ import annotations

import asyncio
import contextlib
import fnmatch
import json
import os
import re
import shutil
from collections.abc import Iterator
from pathlib import Path

from zenagent.agent.protocol import AgentTool, ToolResultAgent
from zenagent.prompts import tool_description
from zenagent.tools._result import text_result

__all__ = [
    "BATCH",
    "GLOB",
    "GREP",
    "MAX_GLOB_RESULTS",
    "MAX_GREP_FILES_PER_PAGE",
    "MAX_GREP_HITS_PER_FILE",
    "MAX_GREP_RESULTS",
]

#: Default/maximum paths returned by ``glob``.
MAX_GLOB_RESULTS = 500
MAX_GLOB_LIMIT = 2_000
#: Internal cap on hits collected by one ``grep`` call. This bounds the scan
#: (memory and time); it is *not* the flat output cap anymore — results are
#: paged by file. A capped scan says so and asks for a narrower pattern.
MAX_GREP_RESULTS = 2000
#: Distinct files with matches shown per ``grep`` page.
MAX_GREP_FILES_PER_PAGE = 20
#: Hits shown for a single file before its remainder is elided.
MAX_GREP_HITS_PER_FILE = 20
#: A NUL byte in this prefix marks a binary file for the fallback scanner.
_BINARY_SNIFF = 8192


class _GrepHits:
    """Per-file match collection shared by the rg and Python engines.

    The caps live here — not in either scan loop — so both engines produce
    exactly the same pages for the same tree.
    """

    def __init__(self) -> None:
        self.by_file: dict[str, list[tuple[int, str]]] = {}
        self.capped: set[str] = set()
        self.scan_capped = False
        self.total = 0

    def add(self, path: str, line_number: int, line: str) -> bool:
        """Record one hit; returns False when the scan can stop."""
        if self.scan_capped:
            return False
        bucket = self.by_file.get(path)
        if bucket is None:
            bucket = self.by_file[path] = []
        elif path in self.capped:
            return True  # a later file may still fit in the scan window
        if len(bucket) < MAX_GREP_HITS_PER_FILE:
            bucket.append((line_number, line))
            self.total += 1
            if self.total >= MAX_GREP_RESULTS:
                self.scan_capped = True
                return False
            return True
        self.capped.add(path)
        return True


def _gitignore_rules(root: Path) -> list[tuple[str, bool, bool, bool]]:
    """Read the root ``.gitignore`` into ``(pattern, negated, dir_only, anchored)``.

    Deliberately small: this is not a full gitignore implementation. It covers
    the patterns that matter for "don't list build junk": comments, blanks,
    ``*.ext``, ``name``, ``dir/``, leading ``/`` anchoring and ``!negation``
    (last match wins). Nested ``.gitignore`` files are not read.
    """
    path = root / ".gitignore"
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    rules: list[tuple[str, bool, bool, bool]] = []
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        negated = line.startswith("!")
        if negated:
            line = line[1:].strip()
        if not line:
            continue
        dir_only = line.endswith("/")
        if dir_only:
            line = line.rstrip("/")
        anchored = line.startswith("/")
        if anchored:
            line = line.lstrip("/")
        if line:
            rules.append((line, negated, dir_only, anchored))
    return rules


def _gitignored(
    rel: Path, rules: list[tuple[str, bool, bool, bool]], *, is_dir: bool = False
) -> bool:
    """Whether a path is ignored by ``rules`` (last matching rule wins).

    ``is_dir`` matters for the ``build/`` form: a trailing-slash rule matches
    a directory (and, for a file, one of its parents) but not a plain file of
    the same name.
    """
    if not rules:
        return False

    rel_posix = rel.as_posix()
    parts = rel.parts
    ignored = False
    for pattern, negated, dir_only, anchored in rules:
        if anchored or "/" in pattern:
            prefix = pattern.rstrip("/")
            matched = fnmatch.fnmatch(rel_posix, pattern) or (
                rel_posix == prefix or rel_posix.startswith(prefix + "/")
            )
        elif dir_only:
            candidates = parts if is_dir else parts[:-1]
            matched = any(fnmatch.fnmatch(part, pattern) for part in candidates)
        else:
            matched = any(fnmatch.fnmatch(part, pattern) for part in parts)
        if matched:
            ignored = not negated
    return ignored


def _ignored_rules(
    root: Path, *, include_ignored: bool
) -> list[tuple[str, bool, bool, bool]]:
    """The root ``.gitignore`` rules a walk should apply (none when ignored
    paths were asked for)."""
    return [] if include_ignored else _gitignore_rules(root)


def _match_glob(rel: str, pattern: str) -> bool:
    """Whether ``rel`` matches ``pattern`` with pathlib's ``**`` semantics.

    ``fnmatch`` alone is not enough: pathlib lets ``**`` match zero
    directories, so ``**/*.py`` finds a top-level ``a.py`` while fnmatch
    needs a slash. Dropping the ``**/`` segments covers that case.
    """
    if fnmatch.fnmatchcase(rel, pattern):
        return True
    if "**/" in pattern:
        return fnmatch.fnmatchcase(rel, pattern.replace("**/", ""))
    return False


def _walk_files(
    root: Path,
    rules: list[tuple[str, bool, bool, bool]],
    *,
    include_hidden: bool = False,
) -> Iterator[Path]:
    """Yield relative file paths under ``root``, pruning whole directories.

    ``rglob`` descends into everything and filters after the fact, so finding
    one file still stat-walks ``.venv`` and ``node_modules``; pruning
    ``dirnames`` in place is the difference between a scan and a stall. The
    walk is deterministic (sorted) because both a page and the next page's
    ``skip`` must agree on the order.
    """
    for dirpath, dirnames, filenames in os.walk(root):
        base = Path(dirpath)
        rel_base = base.relative_to(root)
        kept: list[str] = []
        for name in sorted(dirnames):
            if name == ".git":  # never useful, potentially enormous
                continue
            if not include_hidden and name.startswith("."):
                continue
            if rules and _gitignored(rel_base / name, rules, is_dir=True):
                continue
            kept.append(name)
        dirnames[:] = kept
        for name in sorted(filenames):
            yield rel_base / name if rel_base.parts else Path(name)


def _mtime(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _glob_scan(
    root: Path,
    pattern: str,
    *,
    include_hidden: bool,
    include_ignored: bool,
    sort: str,
) -> list[str]:
    """One pruned walk, applied to the pattern and sorted (runs in a thread)."""
    rules = _ignored_rules(root, include_ignored=include_ignored)
    found: list[Path] = []
    for rel in _walk_files(root, rules, include_hidden=include_hidden):
        if not _match_glob(rel.as_posix(), pattern):
            continue
        if not include_hidden and any(part.startswith(".") for part in rel.parts):
            continue
        if not include_ignored and _gitignored(rel, rules):
            continue
        found.append(rel)
    if sort == "mtime":
        found.sort(key=lambda item: (-_mtime(root / item), item.as_posix()))
    else:
        found.sort(key=lambda item: item.as_posix())
    return [str(item) for item in found]


async def _glob(tool_call_id: str, args: dict, abort, on_update=None) -> ToolResultAgent:
    pattern = args["pattern"]
    root = Path(args.get("path") or ".")
    if not root.is_dir():
        return text_result(f"not a directory: {root}", is_error=True)
    try:
        limit = MAX_GLOB_RESULTS if args.get("limit") is None else int(args["limit"])
    except (TypeError, ValueError):
        return text_result("limit must be an integer", is_error=True)
    if limit <= 0:
        return text_result(f"limit must be >= 1 (got {limit})", is_error=True)
    limit = min(limit, MAX_GLOB_LIMIT)
    # A pattern that names a dot segment (".github/**", "**/.env*") asks for
    # hidden paths explicitly; filtering them would report "no matches" for a
    # file the model already named.
    pattern_names_hidden = any(
        part.startswith(".") for part in Path(pattern).parts
    )
    include_hidden = bool(args.get("include_hidden", False)) or pattern_names_hidden
    include_ignored = bool(args.get("include_ignored", False))
    sort = args.get("sort") or "path"
    if sort not in ("path", "mtime"):
        return text_result("sort must be 'path' or 'mtime'", is_error=True)

    try:
        # Off the loop: the walk is blocking I/O over the whole tree.
        matches = await asyncio.to_thread(
            _glob_scan,
            root,
            pattern,
            include_hidden=include_hidden,
            include_ignored=include_ignored,
            sort=sort,
        )
    except (ValueError, NotImplementedError, OSError) as exc:
        return text_result(f"invalid glob pattern {pattern!r}: {exc}", is_error=True)

    total = len(matches)
    shown = matches[:limit]
    lines = list(shown)
    if total > len(shown):
        lines.append(f"... {total - len(shown)} more matches not shown")
    body = "\n".join(lines) if lines else f"no files match {pattern!r} under {root}"
    return text_result(body, matches=total, shown=len(shown), limit=limit)


def _python_grep(
    pattern: re.Pattern, root: Path, file_glob: str, abort=None
) -> _GrepHits:
    """Fallback line scan used when ripgrep is unavailable.

    It mirrors the rg path instead of being a dumb walk: no hidden files, no
    ``.git``, the root ``.gitignore`` honoured, and ``abort`` checked between
    files. On a machine without rg this is the *only* engine, and it runs in a
    worker thread (``_grep``) because a synchronous walk of a big tree used to
    freeze the event loop with no way to cancel it.
    """
    hits = _GrepHits()
    rules = _ignored_rules(root, include_ignored=False)
    for rel in _walk_files(root, rules):
        if abort is not None and abort.aborted:
            return hits
        if not _match_glob(rel.as_posix(), file_glob):
            continue
        if any(part.startswith(".") for part in rel.parts):
            continue
        if _gitignored(rel, rules):
            continue
        try:
            raw = (root / rel).read_bytes()
        except OSError:
            continue
        if b"\x00" in raw[:_BINARY_SNIFF]:
            continue
        text = raw.decode("utf-8", errors="replace")
        for lineno, line in enumerate(text.splitlines(), start=1):
            if pattern.search(line) and not hits.add(
                str(rel), lineno, line.strip()
            ):
                return hits
    return hits


async def _rg_grep(
    pattern: str, root: Path, file_glob: str
) -> _GrepHits | None:
    """Run ``rg --json``; returns None when rg cannot run the search.

    None also covers a rejected pattern (rg exits 2 on lookaround and
    backreferences, which RE2 does not have) and an unreadable root: an empty
    result there would be a false "no matches", so the Python engine retries.
    """
    rg = shutil.which("rg")
    if rg is None:
        return None
    args = [
        rg,
        "--json",
        "--line-number",
        "--no-heading",
        "--color",
        "never",
        "-e",
        pattern,
        "--glob",
        file_glob,
        str(root),
    ]
    try:
        proc = await asyncio.create_subprocess_exec(
            *args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
    except OSError:
        return None
    assert proc.stdout is not None
    hits = _GrepHits()
    async for raw in proc.stdout:
        try:
            event = json.loads(raw)
        except ValueError:
            continue
        if event.get("type") != "match":
            continue
        data = event.get("data") or {}
        path = (data.get("path") or {}).get("text")
        line_number = data.get("line_number")
        line = ((data.get("lines") or {}).get("text") or "").rstrip("\n")
        if path is None or line_number is None:
            continue
        # Normalize "./x" to "x" so both engines name files identically.
        if not hits.add(str(Path(path)), line_number, line.strip()):
            break
    if proc.returncode is None:
        with contextlib.suppress(ProcessLookupError):
            proc.kill()
    await proc.wait()
    # Exit 1 is the ordinary "no match". Anything else (2 = a pattern it
    # rejected, an unreadable root, a bad glob) is not an answer, so the
    # caller falls back to the Python engine instead of reporting no matches.
    # A capped scan is ours: it killed rg itself.
    if proc.returncode not in (0, 1) and not hits.scan_capped:
        return None
    return hits


def _grep_page(
    hits: _GrepHits, pattern_text: str, root: Path, skip: int, engine: str
) -> ToolResultAgent:
    """Render one file-addressed page of ``hits`` (shared by both engines)."""
    files = sorted(hits.by_file)
    total_files = len(files)
    if total_files == 0 and skip == 0:
        return text_result(
            f"no matches for {pattern_text!r} under {root}",
            matches=0,
            files=0,
            truncated=False,
            next_skip=None,
            engine=engine,
            skip=skip,
            total_files=0,
        )
    if skip >= total_files:
        return text_result(
            f"skip={skip} is past the last matching file: only {total_files} "
            f"file(s) have matches for {pattern_text!r} under {root}; nothing "
            "to show (omit skip to search from the first file)",
            matches=0,
            files=0,
            truncated=False,
            next_skip=None,
            engine=engine,
            skip=skip,
            total_files=total_files,
        )

    page = files[skip : skip + MAX_GREP_FILES_PER_PAGE]
    lines: list[str] = []
    hits_shown = 0
    page_capped = False
    for name in page:
        for line_number, line in hits.by_file[name]:
            lines.append(f"{name}:{line_number}:{line}")
            hits_shown += 1
        if name in hits.capped:
            page_capped = True
            lines.append(
                f"... [max {MAX_GREP_HITS_PER_FILE} matches per file: {name} "
                "has more matches; narrow the pattern to see the rest]"
            )
    end = skip + len(page)
    more_files = end < total_files
    if more_files:
        lines.append(
            f"[... showing files {skip + 1}-{end} of {total_files}; call grep "
            f"with skip={end} for the next page]"
        )
    if hits.scan_capped:
        lines.append(
            f"... [scan stopped at {MAX_GREP_RESULTS} matches; narrow the "
            "pattern to see more]"
        )
    return text_result(
        "\n".join(lines),
        matches=hits_shown,
        files=len(page),
        truncated=more_files or page_capped or hits.scan_capped,
        next_skip=end if more_files else None,
        engine=engine,
        skip=skip,
        total_files=total_files,
    )


async def _grep(tool_call_id: str, args: dict, abort, on_update=None) -> ToolResultAgent:
    pattern_text = args["pattern"]
    root = Path(args.get("path") or ".")
    file_glob = args.get("glob") or "*"
    skip = args.get("skip", 0)
    if skip is None:
        skip = 0
    if isinstance(skip, bool) or not isinstance(skip, int):
        return text_result(
            f"skip must be a non-negative integer (got {skip!r})", is_error=True
        )
    if skip < 0:
        return text_result(
            f"skip must be >= 0 (got {skip}); it counts matching files, "
            "not matches",
            is_error=True,
        )
    if not root.exists():
        return text_result(f"path not found: {root}", is_error=True)
    try:
        compiled = re.compile(pattern_text)
    except re.error as exc:
        return text_result(f"invalid regular expression {pattern_text!r}: {exc}", is_error=True)

    hits = await _rg_grep(pattern_text, root, file_glob)
    engine = "rg"
    if hits is None:
        hits = await asyncio.to_thread(
            _python_grep, compiled, root, file_glob, abort
        )
        engine = "python"
    return _grep_page(hits, pattern_text, root, skip, engine)


GLOB = AgentTool(
    name="glob",
    description=tool_description("glob", max_glob_results=str(MAX_GLOB_RESULTS)),
    parameters={
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": "Glob pattern, e.g. **/*.py"},
            "path": {"type": "string", "description": "Directory to search (default .)."},
            "limit": {
                "type": "integer",
                "description": (
                    f"Maximum paths to return (default {MAX_GLOB_RESULTS}, "
                    f"cap {MAX_GLOB_LIMIT})."
                ),
            },
            "include_hidden": {
                "type": "boolean",
                "description": "Include dotfiles/dot-directories (.git is always skipped).",
            },
            "include_ignored": {
                "type": "boolean",
                "description": "Include paths ignored by the root .gitignore (default false).",
            },
            "sort": {
                "type": "string",
                "enum": ["path", "mtime"],
                "description": "Order: 'path' (default) or 'mtime' (newest first).",
            },
        },
        "required": ["pattern"],
    },
    execute=_glob,
    approval="read",
)

GREP = AgentTool(
    name="grep",
    description=tool_description(
        "grep",
        max_grep_files_per_page=str(MAX_GREP_FILES_PER_PAGE),
        max_grep_hits_per_file=str(MAX_GREP_HITS_PER_FILE),
    ),
    parameters={
        "type": "object",
        "properties": {
            "pattern": {
                "type": "string",
                "description": (
                    "Regular expression. RE2 syntax when ripgrep is installed "
                    "(no lookaround or backreferences); Python re otherwise."
                ),
            },
            "path": {"type": "string", "description": "Directory to search (default .)."},
            "glob": {
                "type": "string",
                "description": "Only search files matching this glob (default *).",
            },
            "skip": {
                "type": "integer",
                "default": 0,
                "description": (
                    "Number of matching files to skip for pagination (a page "
                    f"is {MAX_GREP_FILES_PER_PAGE} files; use the value the "
                    "footer reports)."
                ),
            },
        },
        "required": ["pattern"],
    },
    execute=_grep,
    approval="read",
)

#: Convenience alias used by tests/importers that want the pair.
BATCH = [GLOB, GREP]
