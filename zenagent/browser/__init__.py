"""Leaf built-in browser package: Chrome discovery, CDP client, and BrowserHost."""

from zenagent.browser.cdp import CdpClient, CdpError
from zenagent.browser.executable import (
    find_browser_executable,
    is_playwright_mcp_claimable,
    playwright_cache_dir,
)
from zenagent.browser.host import (
    BrowserHost,
    BrowserStateSnapshot,
    parse_current_tab_url,
)
from zenagent.browser.input_map import (
    cdp_key_event,
    cdp_mouse_event,
    cdp_text_event,
    editing_commands_for,
    modifiers_bitmask,
)
from zenagent.browser.launcher import (
    DEFAULT_VIEWPORT,
    BrowserLaunchError,
    ChromeProcess,
    PortInUseError,
    is_port_free,
    pick_free_port,
)
from zenagent.browser.profile import ProfileLease, acquire_profile, browser_profile_dir

__all__ = [
    "DEFAULT_VIEWPORT",
    "BrowserHost",
    "BrowserLaunchError",
    "BrowserStateSnapshot",
    "CdpClient",
    "CdpError",
    "ChromeProcess",
    "PortInUseError",
    "ProfileLease",
    "acquire_profile",
    "browser_profile_dir",
    "cdp_key_event",
    "cdp_mouse_event",
    "cdp_text_event",
    "editing_commands_for",
    "find_browser_executable",
    "is_playwright_mcp_claimable",
    "is_port_free",
    "modifiers_bitmask",
    "parse_current_tab_url",
    "pick_free_port",
    "playwright_cache_dir",
]
