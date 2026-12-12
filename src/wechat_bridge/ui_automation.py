"""Optional macOS Accessibility helper that opens a conversation in WeChat for the user.

Off by default. Two paths, chosen when the owner turns it on:

- background (default): no keystrokes and no change of the front app. It finds
  WeChat's search field in the Accessibility tree of a WeChat window on the
  current Space, sets its value to the conversation name, checks the value,
  then opens the match with an Accessibility action: AXConfirm on the field,
  or AXPress on the one result whose label equals the name. A WeChat window on
  another Space or minimized is not reachable, and the helper stops.
- focus: brings WeChat to the front, presses Cmd+F, checks the focused field,
  sets the name and presses Return, checking that WeChat is still frontmost
  before each key.
- offspace: presses the one row of WeChat's recent-chat list whose leading
  text is the conversation name, through the private remote-token
  Accessibility path, and confirms the chat window that opens. It works with
  WeChat on another Space and with WeChat 4.2 (see offspace.py).

No path types message text or touches the message box. Each check that
fails stops the helper with a fixed code and reason.
"""
import re
import subprocess
from collections import Counter

from .core.config import Config, read_private_json, write_private_json
from .core.errors import BridgeError

STATE_FILE = "ui-automation.json"
WECHAT_BUNDLE = "com.tencent.xinWeChat"
OSASCRIPT_TIMEOUT = 20
MODES = ("background", "focus", "offspace")
# The conversation name arrives as argv, never as script text, so it cannot inject AppleScript.
# One script checks and fills in a single run, so focus cannot move between the check and the input.
# AppleScript "contains" ignores case, so "Search" also matches "search".
FOCUS_SCRIPT = (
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


# Background path: no keystroke, no "frontmost", no app activation. The tree walk is bounded
# (depth 8, 600 elements per walk). A field or result is used only when exactly one matches.
BACKGROUND_SCRIPT = (
    'property budget : 600',
    'property baseline : {}',
    'on run argv',
    'set chatName to item 1 of argv',
    'tell application "System Events"',
    'if not UI elements enabled then return "accessibility_permission"',
    f'set wechat to first process whose bundle identifier is "{WECHAT_BUNDLE}"',
    'if (count of windows of wechat) is 0 then return "window_not_on_current_space"',
    'set win to window 1 of wechat',
    'end tell',
    'set budget to 600',
    'set fields to my collect(win, "field", "", 0, false)',
    'if (count of fields) is 0 then return "search_field_not_found"',
    'if (count of fields) > 1 then return "search_field_ambiguous"',
    'set target to item 1 of fields',
    # A field that already holds text could be a draft: refuse rather than overwrite or confirm it.
    'tell application "System Events" to set existing to (value of target as text)',
    'if existing is not "" and existing is not "missing value" then return "search_field_not_empty"',
    # Results that existed before the search (for example message bubbles) are never candidates.
    'set budget to 600',
    'set baseline to my signatures(my collect(win, "result", chatName, 0, false))',
    'tell application "System Events" to set value of target to chatName',
    'repeat 10 times',
    'delay 0.2',
    'tell application "System Events" to set current to (value of target as text)',
    'if current is chatName then exit repeat',
    'end repeat',
    'tell application "System Events"',
    'if (value of target as text) is not chatName then return "search_value_not_set"',
    'set actionNames to name of every action of target',
    'end tell',
    'if actionNames contains "AXConfirm" then',
    'tell application "System Events" to perform action "AXConfirm" of target',
    'return "ok_confirm"',
    'end if',
    'delay 0.6',
    'set budget to 600',
    'set rows to {}',
    'repeat with r in my collect(win, "result", chatName, 0, false)',
    'if baseline does not contain {my signature(contents of r)} then set end of rows to contents of r',
    'end repeat',
    'if (count of rows) is 0 then return "no_ax_action"',
    'if (count of rows) > 1 then return "result_ambiguous"',
    'tell application "System Events" to perform action "AXPress" of (item 1 of rows)',
    'return "ok_press"',
    'end run',
    'on collect(el, kind, wanted, depth, inList)',
    'set found to {}',
    'if depth > 8 or budget < 1 then return found',
    'try',
    'tell application "System Events" to set kids to UI elements of el',
    'on error',
    'return found',
    'end try',
    'repeat with k in kids',
    'set budget to budget - 1',
    'if budget < 1 then exit repeat',
    'set childList to inList',
    'try',
    'tell application "System Events" to set kr to role of (contents of k)',
    'if kr is in {"AXList", "AXOutline", "AXTable"} then set childList to true',
    'end try',
    'if my matches(contents of k, kind, wanted, inList) then set end of found to contents of k',
    'set found to found & my collect(contents of k, kind, wanted, depth + 1, childList)',
    'end repeat',
    'return found',
    'end collect',
    # Labels that name a control: never its current value, which could be user text.
    'on names(k)',
    'set out to {}',
    'tell application "System Events"',
    'try',
    'set end of out to (value of attribute "AXPlaceholderValue" of k) as text',
    'end try',
    'try',
    'set end of out to (description of k) as text',
    'end try',
    'try',
    'set end of out to (title of k) as text',
    'end try',
    'end tell',
    'return out',
    'end names',
    'on labels(k)',
    'set out to my names(k)',
    'tell application "System Events"',
    'try',
    'set end of out to (value of k) as text',
    'end try',
    'try',
    'repeat with c in (static texts of k)',
    'set end of out to (value of c) as text',
    'end repeat',
    'end try',
    'end tell',
    'return out',
    'end labels',
    'on signature(k)',
    'set out to ""',
    'tell application "System Events"',
    'try',
    'set out to (role of k) & "|" & ((position of k) as text) & "|" & ((size of k) as text)',
    'end try',
    'end tell',
    'return out',
    'end signature',
    'on signatures(items_)',
    'set out to {}',
    'repeat with i in items_',
    'set end of out to my signature(contents of i)',
    'end repeat',
    'return out',
    'end signatures',
    'on matches(k, kind, wanted, inList)',
    'try',
    'tell application "System Events" to set r to role of k',
    'on error',
    'return false',
    'end try',
    'if kind is "field" then',
    'if r is not in {"AXTextField", "AXSearchField"} then return false',
    'set joined to ""',
    'repeat with t in my names(k)',
    'set joined to joined & " " & (contents of t)',
    'end repeat',
    'return (joined contains "Search" or joined contains "搜索")',
    'end if',
    # A result must sit inside a list, outline or table and carry exactly the name, case included.
    'if not inList then return false',
    'if r is in {"AXTextField", "AXSearchField", "AXComboBox", "AXTextArea"} then return false',
    'try',
    'tell application "System Events" to set acts to name of every action of k',
    'on error',
    'return false',
    'end try',
    'if acts does not contain "AXPress" then return false',
    'considering case',
    'return (my labels(k)) contains {wanted}',
    'end considering',
    'end matches',
)

# Diagnostic probe: read-only. It reads only roles and action names, performs no action, sets no
# value, sends no key and never activates WeChat. The walk is bounded (depth 10, 800 elements).
PROBE_SCRIPT = (
    'property budget : 800',
    'property out : {}',
    'on run argv',
    'tell application "System Events"',
    'if not UI elements enabled then return "accessibility_permission"',
    f'set wechat to first process whose bundle identifier is "{WECHAT_BUNDLE}"',
    'set n to count of windows of wechat',
    'if n is 0 then return "windows:0"',
    'set win to window 1 of wechat',
    'end tell',
    'set out to {"windows:" & n}',
    'set budget to 800',
    'my walk(win, 0)',
    "set AppleScript's text item delimiters to linefeed",
    'return out as text',
    'end run',
    'on walk(el, depth)',
    'if depth > 10 or budget < 1 then return',
    'try',
    'tell application "System Events" to set kids to UI elements of el',
    'on error',
    'return',
    'end try',
    'repeat with k in kids',
    'set budget to budget - 1',
    'if budget < 1 then exit repeat',
    'try',
    'tell application "System Events" to set end of out to "R:" & (role of (contents of k))',
    'end try',
    'try',
    'tell application "System Events" to set acts to name of every action of (contents of k)',
    'repeat with a in acts',
    'set end of out to "A:" & (contents of a)',
    'end repeat',
    'end try',
    'my walk(contents of k, depth + 1)',
    'end repeat',
    'end walk',
)
# Only tokens shaped like an Accessibility role or action name may leave the process.
AX_TOKEN = re.compile(r"AX[A-Za-z]{1,48}")

# Script outcomes and the public code each one maps to. Codes carry no names, text or stderr.
OUTCOMES = {
    "accessibility_permission": ("ui_automation_permission_missing", None),
    "no_window": ("wechat_window_unavailable", None),
    "window_not_on_current_space": ("wechat_window_unavailable", "window_not_on_current_space"),
}
# Failed checks before any input: ui_automation_unverified with the check as a fixed reason.
UNVERIFIED = frozenset({"search_field_not_found", "search_field_not_verified", "search_value_not_set", "not_frontmost",
                        "search_field_ambiguous", "search_field_not_empty", "result_ambiguous", "no_ax_action"})
SUCCESS = {"ok": "return", "ok_confirm": "confirm", "ok_press": "press"}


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


ENABLE_PHRASE = "I allow the bridge to control the WeChat app"
RISKS = (
    "While the helper is on, `wechat-bridge reveal` and `wechat-bridge fetch` control the WeChat app through "
    "Accessibility. They type a chat name into WeChat search or press controls in WeChat windows.",
    "Any program or agent that can run commands as you can then run them, without asking you each time.",
    "fetch presses a download control in WeChat. It was never tested on a real WeChat account.",
    "The focus mode brings WeChat to the front and takes the keyboard focus.",
    "Turn the helper off at any time with `wechat-bridge ui-automation off`.",
)


def confirm_ui_automation(mode: str, *, stdin=None, stderr=None) -> None:
    """The person types ENABLE_PHRASE on a terminal before the helper turns on, for every mode.

    Raises ui_automation_enable_requires_terminal without a terminal and ui_automation_enable_cancelled for any
    other line. Turning the helper off needs no confirmation.
    """
    from .core.switches import typed_confirmation
    typed_confirmation(f"Turn on the WeChat-opening helper (mode {mode}).", RISKS, ENABLE_PHRASE,
                       terminal_code="ui_automation_enable_requires_terminal",
                       cancelled_code="ui_automation_enable_cancelled", stdin=stdin, stderr=stderr)


def set_ui_automation(config: Config, enabled: bool, mode: str = "background") -> dict:
    """Turn the helper on or off in the private state folder; raises invalid_arguments for an unknown mode."""
    if mode not in MODES:
        raise BridgeError("invalid_arguments")
    write_private_json(config.state_dir / STATE_FILE, {"version": 1, "enabled": bool(enabled), "mode": mode})
    return {"ui_automation": {"enabled": bool(enabled), "mode": mode}}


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


OFFSPACE_NEXT_STEP = ("WeChat opened the conversation in its own chat window on the Space where WeChat is; "
                      "the app you work in stays in front. Each reveal can leave one more chat window open in "
                      "WeChat: close it there when you are done. Scroll to the message time and open the file "
                      "or image to download it.")


def reveal(config: Config, message_id: str, *, runner=subprocess.run, ax=None) -> dict:
    """Open the conversation that holds message_id in WeChat; return the conversation and message time.

    Raises ui_automation_disabled when the helper is off; message_not_found,
    conversation_not_found or conversation_name_unavailable; ui_element_ambiguous with reason
    chat_name_unsafe or chat_name_ambiguous when the chat name could open another chat; and, from the
    Accessibility steps, ui_automation_permission_missing, wechat_window_unavailable,
    ui_automation_unverified, ui_automation_timeout, ui_automation_unavailable or
    ui_automation_failed. Never sends message text or input to the message box.
    ax replaces the Accessibility layer of the offspace path (tests pass a fake).
    """
    if not ui_automation_enabled(config):
        raise BridgeError("ui_automation_disabled")
    from .core.budget import repeat_while_building
    from .search.live import LiveRepository
    from .send.names import unsafe_name
    from .send.recipient import resolve_recipient
    repository = LiveRepository(config)

    def read():
        message = repository.get_context(message_id, before=0, after=0)["message"]
        name = repository.get_conversation(message["conversation_id"]).get("display_name")
        if not name:
            raise BridgeError("conversation_name_unavailable")
        # WeChat is given only the chat name, so it must name one chat: the same checks as fetch, before any step
        # in any mode.
        if unsafe_name(name):
            raise BridgeError("ui_element_ambiguous", reason="chat_name_unsafe")
        if resolve_recipient(config, message["conversation_id"], repository=repository).name_count != 1:
            raise BridgeError("ui_element_ambiguous", reason="chat_name_ambiguous")
        return message, name
    # Only the reads repeat on index_building; the Accessibility steps below run once.
    message, name = repeat_while_building(read)
    mode = ui_automation_mode(config)
    if mode == "offspace":
        from .offspace import reveal_offspace
        opened = reveal_offspace(name, ax)
        return {"status": "conversation_opened", "confirmed": True, "path": mode, "action": "press",
                "new_window": opened["new_window"], "focus_changed": opened["focus_changed"],
                "conversation_id": message["conversation_id"], "conversation_name": name,
                "message_id": message_id, "utc_timestamp": message.get("utc_timestamp"),
                "next_step": OFFSPACE_NEXT_STEP}
    if mode == "focus":
        # `open -b` reopens WeChat's main window even when it was closed to the menu bar.
        try:
            runner(["/usr/bin/open", "-b", WECHAT_BUNDLE], stdin=subprocess.DEVNULL, capture_output=True, timeout=10, check=False)
        except (OSError, subprocess.TimeoutExpired):
            raise BridgeError("wechat_window_unavailable") from None
    outcome = _run(FOCUS_SCRIPT if mode == "focus" else BACKGROUND_SCRIPT, name, runner)
    if outcome not in SUCCESS:
        if outcome in UNVERIFIED:
            raise BridgeError("ui_automation_unverified", reason=outcome)
        code, reason = OUTCOMES.get(outcome, ("ui_automation_failed", None))
        raise BridgeError(code, reason=reason)
    # WeChat does not expose its conversation title to Accessibility, so the helper cannot read back
    # which chat opened; the action opens the search match, and the user confirms the name.
    return {"status": "search_submitted", "path": mode, "action": SUCCESS[outcome],
            "conversation_id": message["conversation_id"], "conversation_name": name,
            "message_id": message_id, "utc_timestamp": message.get("utc_timestamp"),
            "next_step": "Check that WeChat opened the conversation with this name; if not, pick it from the search results. Then scroll to the message time and open the file or image to download it."}


def probe(config: Config, *, runner=subprocess.run, offspace: bool = False, ax=None, chat: bool = False) -> dict:
    """Diagnostic: count the Accessibility roles and action names in WeChat window 1; read-only.

    With offspace, count them in every standard WeChat window found by remote element id
    instead, plus the list and row counts that the offspace path checks (offspace.probe_offspace).
    With chat, count the message rows and controls of each chat window that fetch reads
    (ax_fetch.probe_chat_windows).

    Output holds only counts keyed by AX role or action names and whether a window is on the
    current Space; any other text the script returns is dropped and only counted. Raises
    ui_automation_disabled, ui_automation_permission_missing, ui_automation_timeout,
    ui_automation_unavailable or ui_automation_failed.
    """
    if not ui_automation_enabled(config):
        raise BridgeError("ui_automation_disabled")
    if chat:
        from .ax_fetch import probe_chat_windows
        return probe_chat_windows(ax)
    if offspace:
        from .offspace import probe_offspace
        return probe_offspace(ax)
    output = _run(PROBE_SCRIPT, "probe", runner)
    if output == "accessibility_permission":
        raise BridgeError("ui_automation_permission_missing")
    lines = output.splitlines()
    windows = 0
    if lines and lines[0].startswith("windows:") and lines[0][8:].isdigit():
        windows = int(lines.pop(0)[8:])
    roles, actions, dropped = Counter(), Counter(), 0
    for line in lines:
        kind, _, token = line.partition(":")
        if kind in ("R", "A") and AX_TOKEN.fullmatch(token):
            (roles if kind == "R" else actions)[token] += 1
        else:
            dropped += 1
    return {"window_on_current_space": windows > 0, "windows": windows, "elements": sum(roles.values()),
            "roles": dict(sorted(roles.items())), "actions": dict(sorted(actions.items())), "dropped_lines": dropped}
