"""JSONL RPC mode (package): codec + server + cli, re-exported flat.

The pre-split ``zenagent/cli/rpc.py`` module is now a package; every import
path keeps working (tests import ``zenagent.cli.rpc.main`` and friends).

Re-exports are lazy (PEP 562): importing the wire registry (``protocol``) or
the codec must not pull in the server. Same pattern as ``zenagent.app``.
"""

import importlib

_LAZY = {
    "PROTOCOL_VERSION": "zenagent.cli.rpc.codec",
    "RpcServer": "zenagent.cli.rpc.server",
    "main": "zenagent.cli.rpc.cli",
    "serialize_event": "zenagent.cli.rpc.codec",
}

__all__ = ["PROTOCOL_VERSION", "RpcServer", "main", "serialize_event"]
assert set(__all__) == set(_LAZY), "the lazy map and __all__ must stay in sync"


def __getattr__(name: str):
    module_name = _LAZY.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = getattr(importlib.import_module(module_name), name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted({*globals(), *__all__})
