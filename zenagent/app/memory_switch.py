"""The memory switch: flag > pref > project config > default off.

Project memory is off unless something turns it on. Three layers may say so,
and they are checked in this order:

1. ``--memory`` / ``--no-memory`` — one run, and it always wins.
2. ``prefs.memory[project_key]`` — this machine, this checkout. Written by the
   settings UI and the RPC ops, so the app can toggle it.
3. ``<root>/.zenagent/config.toml`` ``[memory] enabled`` — committable, so a
   repository can ship "this project keeps agent memory" with its clone.

Nothing declared anywhere means off. The pref is a ``dict[str, bool]`` rather
than a list of enabled projects on purpose: a three-state value (absent / true
/ false) has to be expressible, or a machine could only add projects to the
set and never override a project that enables memory in its own config.

Junk tolerance matches the rest of the pref readers (``plugins/state.py``,
``mcp/builtin.py``): a hand-edited non-dict reads as "nothing declared" and
non-boolean entries are dropped, so a bad settings file never breaks a boot.
"""

from __future__ import annotations

from pathlib import Path

from zenagent import project, settings
from zenagent.agent.memory_store import MemoryStore

__all__ = [
    "MEMORY_PREF",
    "describe",
    "pref_map",
    "project_pref",
    "resolve",
    "set_project_enabled",
]

#: ``prefs`` key holding ``{project_key: enabled}``.
MEMORY_PREF = "memory"


def pref_map() -> dict[str, bool]:
    """``prefs.memory`` as ``{project_key: bool}``; junk reads as empty."""
    value = settings.get_pref(MEMORY_PREF, {})
    if not isinstance(value, dict):
        return {}
    return {
        str(key): item
        for key, item in value.items()
        if isinstance(key, str) and isinstance(item, bool)
    }


def project_pref(root: Path | str) -> bool | None:
    """This checkout's local override, or ``None`` when it has not taken sides."""
    return pref_map().get(project.project_key(root))


def set_project_enabled(root: Path | str, enabled: bool | None) -> None:
    """Write (or with ``None``, clear) this checkout's local override."""
    states = pref_map()
    key = project.project_key(root)
    if enabled is None:
        states.pop(key, None)
    else:
        states[key] = bool(enabled)
    settings.set_pref(MEMORY_PREF, states or None)


def resolve(
    *, flag: bool | None, config_value: bool | None, root: Path | str
) -> tuple[bool, str]:
    """``(enabled, source)`` with ``source`` naming the layer that decided.

    The source travels to the prompt/UI because a local pref can disagree with
    a committed ``[memory] enabled``: the person looking at the switch has to
    be able to tell which one is in force.
    """
    if flag is not None:
        return bool(flag), "flag"
    local = project_pref(root)
    if local is not None:
        return local, "pref"
    if config_value is not None:
        return bool(config_value), "project"
    return False, "default"


def describe(root: Path | str) -> dict:
    """The payload for a server with no runtime: re-resolve, then count notes.

    A live runtime reports its own resolved pair instead (``enabled`` and
    ``source`` are chosen once, at bootstrap, and a later re-resolution could
    disagree with the tools the model was actually given).

    ``entries`` is counted even when memory is off: the notes are still on
    disk, and a bare "0" would read as "you never had any".
    """
    enabled, source = resolve(flag=None, config_value=None, root=root)
    return {
        "enabled": enabled,
        "source": source,
        "entries": len(MemoryStore(Path(root)).list_entries()),
    }
