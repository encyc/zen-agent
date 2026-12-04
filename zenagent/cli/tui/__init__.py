"""Textual frontend for ZenAgent.

Re-exports are lazy (PEP 562): importing a leaf module (``palette``, a widget)
must not pull in ``app`` and the whole Textual surface. Same pattern as
``zenagent.app``.
"""

import importlib

_LAZY = {
    "ZenAgentApp": "zenagent.cli.tui.app",
    "run_tui_session": "zenagent.cli.tui.run",
}

__all__ = ["ZenAgentApp", "run_tui_session"]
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
