"""Optional macOS Accessibility helper that opens a conversation in WeChat for the user.

Off by default. When the owner turns it on, `reveal` brings WeChat to the
front, opens its search field with Cmd+F, puts the conversation name in that
field and presses Return to open the top match. It sends no other input: it
never types message text and never touches the message box. Each step is
verified first; if WeChat's focused control is not its search field, it stops
with ui_automation_unverified before it types anything.
"""
import subprocess

from .core.config import Config, read_private_json, write_private_json
from .core.errors import BridgeError

STATE_FILE = "ui-automation.json"
WECHAT_BUNDLE = "com.tencent.xinWeChat"
OSASCRIPT_TIMEOUT = 20
# The conversation name arrives as argv, never as script text, so it cannot inject AppleScript.
# One script checks and fills in a single run, so focus cannot move between the check and the input.
# AppleScript "contains" ignores case, so "Search" also matches "search".
SCRIPT = (
    'on run argv',
    'set chatName to item 1 of argv',
    'tell application "System Events"',
    'if not UI elements enabled then return "accessibility_permission"',
    f'tell (first process whose bundle identifier is "{WECHAT_BUNDLE}")',
    'if (count of windows) is 0 then return "no_window"',
    'set frontmost to true',
    'delay 0.3',
    # System Events sends keys to the frontmost app, so WeChat must be frontmost at each key press.
    'if frontmost is false then return "not_frontmost"',
    'keystroke "f" using command down',
    'delay 0.5',
    'set target to value of attribute "AXFocusedUIElement"',
    'if role of target is not in {"AXTextField", "AXSearchField", "AXComboBox"} then return "search_field_not_found"',
    'set label to ""',
    'try',
    'set label to label & " " & (value of attribute "AXPlaceholderValue" of target)',
    'end try',
    'try',
    'set label to label & " " & (description of target)',
    'end try',
    'try',
    'set label to label & " " & (title of target)',
    'end try',
    'if label does not contain "Search" and label does not contain "搜索" then return "search_field_not_verified"',
    'set value of target to chatName',
    'delay 0.8',
    'if (value of target as text) is not chatName then return "search_value_not_set"',
    'if frontmost is false then return "not_frontmost"',
    'if value of attribute "AXFocusedUIElement" is not target then return "search_field_not_found"',
    'key code 36',
    'return "ok"',
    'end tell',
    'end tell',
    'end run',
)


# Script outcomes and the public code each one maps to. Codes carry no names, text or stderr.
OUTCOMES = {
    "accessibility_permission": "ui_automation_permission_missing",
    "no_window": "wechat_window_unavailable",
}
# Failed checks before any typing: ui_automation_unverified with the check as a fixed reason.
UNVERIFIED = frozenset({"search_field_not_found", "search_field_not_verified", "search_value_not_set", "not_frontmost"})


def ui_automation_enabled(config: Config) -> bool:
    """True only when the owner turned the helper on; a missing or unreadable state file means off."""
    try:
        state = read_private_json(config.state_dir / STATE_FILE)
    except (BridgeError, OSError, ValueError):
        return False
    return state.get("version") == 1 and state.get("enabled") is True


def set_ui_automation(config: Config, enabled: bool) -> dict:
    """Turn the helper on or off in the private state folder."""
    write_private_json(config.state_dir / STATE_FILE, {"version": 1, "enabled": bool(enabled)})
    return {"ui_automation": {"enabled": bool(enabled)}}


def _run(script, argument: str, runner) -> str:
    """Run an AppleScript with one argv item; stdin closed, no shell, bounded by a timeout."""
    command = ["/usr/bin/osascript"]
    for line in script:
        command += ["-e", line]
    try:
        # "--" ends option parsing: a name such as "-e ..." stays data and never becomes a script line.
        result = runner(command + ["--", argument], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                        timeout=OSASCRIPT_TIMEOUT, check=False)
    except subprocess.TimeoutExpired:
        raise BridgeError("ui_automation_timeout") from None
    except OSError:
        raise BridgeError("ui_automation_unavailable") from None
    if result.returncode != 0:
        # -1743 (Automation) and -25211 (Accessibility) mean the host app lacks permission.
        denied = "-1743" in result.stderr or "-25211" in result.stderr
        raise BridgeError("ui_automation_permission_missing" if denied else "ui_automation_failed")
    return result.stdout.strip()


def reveal(config: Config, message_id: str, *, runner=subprocess.run) -> dict:
    """Open the conversation that holds message_id in WeChat; return the conversation and message time.

    Raises ui_automation_disabled when the helper is off; message_not_found,
    conversation_not_found or conversation_name_unavailable; and, from the
    Accessibility steps, ui_automation_permission_missing, wechat_window_unavailable,
    ui_automation_unverified, ui_automation_timeout, ui_automation_unavailable or
    ui_automation_failed. Never sends message text or input to the message box.
    """
    if not ui_automation_enabled(config):
        raise BridgeError("ui_automation_disabled")
    from .search.repository import QueryRepository
    repository = QueryRepository(config)
    message = repository.get_context(message_id, before=0, after=0)["message"]
    name = repository.get_conversation(message["conversation_id"]).get("display_name")
    if not name:
        raise BridgeError("conversation_name_unavailable")
    # `open -b` reopens WeChat's main window even when it was closed to the menu bar.
    try:
        runner(["/usr/bin/open", "-b", WECHAT_BUNDLE], stdin=subprocess.DEVNULL, capture_output=True, timeout=10, check=False)
    except (OSError, subprocess.TimeoutExpired):
        raise BridgeError("wechat_window_unavailable") from None
    outcome = _run(SCRIPT, name, runner)
    if outcome != "ok":
        if outcome in UNVERIFIED:
            raise BridgeError("ui_automation_unverified", reason=outcome)
        raise BridgeError(OUTCOMES.get(outcome, "ui_automation_failed"))
    # WeChat does not expose its conversation title to Accessibility, so the helper cannot read back
    # which chat opened; Return opens the top search match, and the user confirms the name.
    return {"status": "search_submitted", "conversation_id": message["conversation_id"], "conversation_name": name,
            "message_id": message_id, "utc_timestamp": message.get("utc_timestamp"),
            "next_step": "Check that WeChat opened the conversation with this name; if not, pick it from the search results. Then scroll to the message time and open the file or image to download it."}
