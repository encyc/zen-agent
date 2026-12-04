"""The RPC error-code table is the single source for both sides.

Every wire code is emitted through ``error_frame`` / ``failure_frame`` /
``Refusal``, an inline ``{"code": ...}`` frame, or an ``exc.code or ...``
fallback; the client dictionary must speak exactly that vocabulary.
"""

import ast
import re
from pathlib import Path

from zenagent.cli.rpc import protocol

REPO = Path(__file__).resolve().parents[1]
RPC = REPO / "zenagent" / "cli" / "rpc"
ERRORS_TS = REPO / "desktop" / "src" / "i18n" / "errors.ts"

_FRAME_CALLS = {"error_frame", "failure_frame", "Refusal"}


def _literal(node: ast.AST) -> str | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    return None


def emitted_codes() -> set[str]:
    codes: set[str] = set()
    for path in RPC.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Call):
                name = getattr(node.func, "id", None)
                if name == "error_frame" and len(node.args) >= 3:
                    third = _literal(node.args[2])
                    if third is not None:
                        codes.add(third)
                if name in _FRAME_CALLS:
                    for kw in node.keywords:
                        value = _literal(kw.value) if kw.arg == "code" else None
                        if value is not None:
                            codes.add(value)
            elif isinstance(node, ast.Dict):
                for key, value in zip(node.keys, node.values):
                    if _literal(key) == "code":
                        code = _literal(value)
                        if code is not None:
                            codes.add(code)
            elif isinstance(node, ast.BoolOp) and isinstance(node.op, ast.Or):
                first = node.values[0]
                if isinstance(first, ast.Attribute) and first.attr == "code":
                    for value_node in node.values[1:]:
                        code = _literal(value_node)
                        if code is not None:
                            codes.add(code)
    return codes


def test_every_emitted_code_is_declared():
    assert emitted_codes() <= set(protocol.ERROR_CODES)


def test_the_table_has_no_dead_codes():
    assert set(protocol.ERROR_CODES) == emitted_codes()


def test_no_client_key_is_unknown_to_the_server():
    keys = set(re.findall(r"'([a-z_]+)':\s*'rpc\.error\.", ERRORS_TS.read_text()))
    assert keys, "the client dictionary parsed as empty"
    assert keys <= set(protocol.ERROR_CODES)
