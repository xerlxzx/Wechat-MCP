"""The saved state of the UI automation helper: on or off, and which path reveal uses.

ui_automation.py writes it; the MCP status tool and ax_fetch.py read it.
"""
from .config import Config, read_private_json
from .errors import BridgeError

STATE_FILE = "ui-automation.json"
MODES = ("background", "focus", "offspace")


def _state(config: Config) -> dict:
    try:
        state = read_private_json(config.state_dir / STATE_FILE)
    except (BridgeError, OSError, ValueError):
        return {}
    return state if state.get("version") == 1 else {}


def ui_automation_enabled(config: Config) -> bool:
    """True only when the owner turned the helper on; a missing or unreadable state file means off."""
    return _state(config).get("enabled") is True


def ui_automation_mode(config: Config) -> str:
    """The chosen path; a state file without a valid mode means background, the path that never takes focus."""
    mode = _state(config).get("mode")
    return mode if mode in MODES else "background"


def ui_automation_status(config: Config) -> dict:
    """Public helper state: on or off, and which path reveal uses."""
    return {"enabled": ui_automation_enabled(config), "mode": ui_automation_mode(config)}
