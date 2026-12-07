"""DOM pointer/keyboard/text events -> Chrome DevTools Protocol commands."""

from __future__ import annotations

import sys
from collections.abc import Mapping
from typing import Any

__all__ = [
    "cdp_key_event",
    "cdp_mouse_event",
    "cdp_text_event",
    "editing_commands_for",
    "modifiers_bitmask",
]

# CDP modifier bitmask: Alt=1, Ctrl=2, Meta=4, Shift=8.
_MOD_ALT = 1
_MOD_CTRL = 2
_MOD_META = 4
_MOD_SHIFT = 8

_BUTTON_MAP = {
    0: "left",
    1: "middle",
    2: "right",
    "left": "left",
    "middle": "middle",
    "right": "right",
    "none": "none",
}

_BUTTONS_BIT = {
    "left": 1,
    "right": 2,
    "middle": 4,
    "none": 0,
}

# Standard Windows virtual key codes expected by Chromium Input.dispatchKeyEvent.
_VK_CODES: dict[str, int] = {
    "Backspace": 8,
    "Tab": 9,
    "Enter": 13,
    "Shift": 16,
    "Control": 17,
    "Alt": 18,
    "Escape": 27,
    " ": 32,
    "PageUp": 33,
    "PageDown": 34,
    "End": 35,
    "Home": 36,
    "ArrowLeft": 37,
    "ArrowUp": 38,
    "ArrowRight": 39,
    "ArrowDown": 40,
    "Delete": 46,
    "Meta": 91,
    "F1": 112,
    "F2": 113,
    "F3": 114,
    "F4": 115,
    "F5": 116,
    "F6": 117,
    "F7": 118,
    "F8": 119,
    "F9": 120,
    "F10": 121,
    "F11": 122,
    "F12": 123,
}

# macOS shortcuts -> Chromium Blink editing commands (verified in spike).
_MAC_EDIT_COMMANDS: dict[tuple[int, str], list[str]] = {
    (_MOD_META, "a"): ["selectAll"],
    (_MOD_META, "z"): ["undo"],
    (_MOD_META | _MOD_SHIFT, "z"): ["redo"],
    (_MOD_META, "x"): ["cut"],
    (_MOD_META, "arrowleft"): ["moveToBeginningOfLine"],
    (_MOD_META, "arrowright"): ["moveToEndOfLine"],
    (_MOD_META, "arrowup"): ["moveToBeginningOfDocument"],
    (_MOD_META, "arrowdown"): ["moveToEndOfDocument"],
    (_MOD_META | _MOD_SHIFT, "arrowleft"): ["moveToBeginningOfLineAndModifySelection"],
    (_MOD_META | _MOD_SHIFT, "arrowright"): ["moveToEndOfLineAndModifySelection"],
    (_MOD_META | _MOD_SHIFT, "arrowup"): ["moveToBeginningOfDocumentAndModifySelection"],
    (_MOD_META | _MOD_SHIFT, "arrowdown"): ["moveToEndOfDocumentAndModifySelection"],
    (_MOD_META, "backspace"): ["deleteToBeginningOfLine"],
    (_MOD_ALT, "backspace"): ["deleteWordBackward"],
    (_MOD_ALT, "delete"): ["deleteWordForward"],
    (_MOD_ALT, "arrowleft"): ["moveWordLeft"],
    (_MOD_ALT, "arrowright"): ["moveWordRight"],
    (_MOD_ALT | _MOD_SHIFT, "arrowleft"): ["moveWordLeftAndModifySelection"],
    (_MOD_ALT | _MOD_SHIFT, "arrowright"): ["moveWordRightAndModifySelection"],
    (_MOD_SHIFT, "arrowleft"): ["moveLeftAndModifySelection"],
    (_MOD_SHIFT, "arrowright"): ["moveRightAndModifySelection"],
    (_MOD_SHIFT, "arrowup"): ["moveUpAndModifySelection"],
    (_MOD_SHIFT, "arrowdown"): ["moveDownAndModifySelection"],
}


def modifiers_bitmask(modifiers: object) -> int:
    """Normalize a modifier dict or int bitmask into CDP's bitmask."""
    if isinstance(modifiers, int) and not isinstance(modifiers, bool):
        return modifiers & 0xF
    if isinstance(modifiers, Mapping):
        mask = 0
        if modifiers.get("alt"):
            mask |= _MOD_ALT
        if modifiers.get("ctrl") or modifiers.get("control"):
            mask |= _MOD_CTRL
        if modifiers.get("meta"):
            mask |= _MOD_META
        if modifiers.get("shift"):
            mask |= _MOD_SHIFT
        return mask
    return 0


def editing_commands_for(
    key: str,
    modifiers: int,
    *,
    platform_name: str | None = None,
) -> list[str]:
    """Return Blink editing commands for a shortcut on the host platform."""
    plat = platform_name or sys.platform
    if plat != "darwin":
        return []
    return list(_MAC_EDIT_COMMANDS.get((modifiers, key.lower()), ()))


def _virtual_key_code(key: str) -> int:
    if key in _VK_CODES:
        return _VK_CODES[key]
    if len(key) == 1:
        upper = key.upper()
        if "A" <= upper <= "Z" or "0" <= upper <= "9":
            return ord(upper)
    return 0


def cdp_mouse_event(event: Mapping[str, Any]) -> tuple[str, dict[str, Any]] | None:
    """Translate one pointer event into ``(cdp_method, params)``."""
    kind = str(event.get("kind") or "")
    try:
        x = float(event["x"])
        y = float(event["y"])
    except (KeyError, TypeError, ValueError):
        return None
    modifiers = modifiers_bitmask(event.get("modifiers"))
    if kind == "wheel":
        return (
            "Input.dispatchMouseEvent",
            {
                "type": "mouseWheel",
                "x": x,
                "y": y,
                "deltaX": float(event.get("deltaX") or 0.0),
                "deltaY": float(event.get("deltaY") or 0.0),
                "modifiers": modifiers,
            },
        )
    if kind == "move":
        raw_button = event.get("button")
        button = _BUTTON_MAP.get(raw_button, "none") if raw_button is not None else "none"
        return (
            "Input.dispatchMouseEvent",
            {
                "type": "mouseMoved",
                "x": x,
                "y": y,
                "button": button,
                "buttons": _BUTTONS_BIT.get(button, 0),
                "modifiers": modifiers,
            },
        )
    if kind in ("down", "up"):
        raw_button = event.get("button", "left")
        button = _BUTTON_MAP.get(raw_button, "left")
        click_count = int(event.get("clickCount") or 1)
        return (
            "Input.dispatchMouseEvent",
            {
                "type": "mousePressed" if kind == "down" else "mouseReleased",
                "x": x,
                "y": y,
                "button": button,
                "buttons": _BUTTONS_BIT.get(button, 1) if kind == "down" else 0,
                "clickCount": max(1, click_count),
                "modifiers": modifiers,
            },
        )
    return None


def cdp_key_event(
    *,
    event_type: str,
    key: str,
    code: str = "",
    modifiers: object = 0,
    platform_name: str | None = None,
) -> tuple[str, dict[str, Any]] | None:
    """Translate one key event into ``Input.dispatchKeyEvent``."""
    if event_type not in ("down", "up") or not key:
        return None
    mask = modifiers_bitmask(modifiers)
    vk = _virtual_key_code(key)
    cdp_type = "rawKeyDown" if event_type == "down" else "keyUp"
    params: dict[str, Any] = {
        "type": cdp_type,
        "key": key,
        "code": code,
        "modifiers": mask,
        "windowsVirtualKeyCode": vk,
        "nativeVirtualKeyCode": vk,
    }
    if event_type == "down":
        if key == "Enter":
            params["text"] = "\r"
            params["unmodifiedText"] = "\r"
        commands = editing_commands_for(key, mask, platform_name=platform_name)
        if commands:
            params["commands"] = commands
    return ("Input.dispatchKeyEvent", params)


def cdp_text_event(text: str) -> tuple[str, dict[str, Any]] | None:
    """Translate IME/paste text into ``Input.insertText``."""
    if not text:
        return None
    return ("Input.insertText", {"text": text})
