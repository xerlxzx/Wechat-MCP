"""Off-Space reveal: open a chat from WeChat's recent-chat list without changing the front app.

Used by `reveal` when the helper mode is `offspace`. It works while WeChat is
on another Space or the terminal is full screen, and with WeChat 4.2, which
exposes no search field to Accessibility. Steps, each one checked:

1. The private Accessibility symbol resolves and the host app is trusted.
2. Exactly one WeChat process (bundle id) runs; its standard windows are found
   by remote element id, a bounded scan of ids 0 to ID_LIMIT.
3. Exactly one window holds the recent-chat list: one AXList with pressable
   rows that is a side column of the window.
4. Exactly one row's name label equals the conversation name, or (for a row
   that is one text) starts with the name and a line break or tab. Case
   counts; both sides are NFC. Any other row that starts with the name stops
   the helper.
5. One AXPress on that row. Nothing else is pressed, no value is set, and no
   window is raised, moved or closed.
6. Within CONFIRM_SECONDS one more chat window than before the press shows a
   header equal to the name (a group may show " (N)" after it), or a chat
   window for the name already existed.

Row and header texts are compared in memory only. They never reach a result,
an error, stdout or a log.
"""
import re
import time
import unicodedata
from collections import Counter

from .core.errors import BridgeError

WECHAT_BUNDLE = "com.tencent.xinWeChat"
ID_LIMIT = 4000
SCAN_SECONDS = 2.0
CONFIRM_SECONDS = 3.0
POLL_SECONDS = 0.25
MAX_DEPTH = 12
MAX_ELEMENTS = 3000
ROW_TEXT_DEPTH = 4
# The recent-chat list is a column at the side of the main window. A chat window's message list is not.
SIDE_COLUMN_RATIO = 0.6
# What may follow the name in a row whose one text also holds the preview and the time. A space is not
# one: "Alice" must never match the row of "Alice Smith".
ROW_SEPARATORS = ("\n", "\r", "\t")
TEXT_ATTRIBUTES = ("AXValue", "AXTitle", "AXDescription")
# Unicode categories that the probe counts in row texts: spaces, line and paragraph breaks, controls, format marks.
SEPARATOR_CATEGORIES = frozenset({"Zs", "Zl", "Zp", "Cc", "Cf"})
# Editable controls (the message box among them) are never read and never pressed.
EDITABLE_ROLES = frozenset({"AXTextArea", "AXTextField", "AXSearchField", "AXComboBox"})
AX_TOKEN = re.compile(r"AX[A-Za-z]{1,48}")
PRESS_OK, PRESS_API_DISABLED, PRESS_CANNOT_COMPLETE = 0, -25211, -25204


class _ScanTimeout(Exception):
    """A window scan passed its deadline."""


def system_layer():
    """The real Accessibility layer; a missing framework means the helper is unavailable here."""
    try:
        from .macos_ax import MacAX
        return MacAX()
    except (OSError, AttributeError):
        raise BridgeError("ui_automation_unavailable") from None


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def _row_matches(text: str, name: str) -> bool:
    return text == name or any(text.startswith(name + separator) for separator in ROW_SEPARATORS)


def _header_matches(text: str, name: str) -> bool:
    return text == name or re.fullmatch(re.escape(name) + r" \(\d+\)", text) is not None


class _Session:
    """One reveal or probe against one WeChat process, through an injected Accessibility layer."""

    def __init__(self, ax, clock, sleep):
        self.ax, self.clock, self.sleep = ax, clock, sleep

    def open(self) -> int:
        """Run the capability checks and return the WeChat pid."""
        if not self.ax.private_api_available():
            raise BridgeError("ui_automation_unavailable", reason="private_api_missing")
        if not self.ax.trusted():
            raise BridgeError("ui_automation_permission_missing")
        pids = self.ax.app_pids(WECHAT_BUNDLE)
        if not pids:
            raise BridgeError("wechat_window_unavailable", reason="wechat_not_running")
        if len(pids) > 1:
            raise BridgeError("wechat_window_unavailable", reason="wechat_process_ambiguous")
        return pids[0]

    def windows(self, pid: int, seconds: float) -> dict:
        """Standard windows of pid by remote element id; raises _ScanTimeout past the deadline."""
        deadline = self.clock() + seconds
        found = {}
        for element_id in range(ID_LIMIT):
            if self.clock() > deadline:
                raise _ScanTimeout
            element = self.ax.element(pid, element_id)
            if element is not None and self.ax.attribute(element, "AXSubrole") == "AXStandardWindow" \
                    and self.ax.attribute(element, "AXRole") == "AXWindow":
                found[element_id] = element
        return found

    def walk(self, root):
        """(element, role, inside_list) for the subtree of root, depth and size bounded, root excluded."""
        nodes, stack, budget = [], [(root, 0, False)], MAX_ELEMENTS
        while stack and budget > 0:
            element, depth, inside = stack.pop()
            if depth >= MAX_DEPTH:
                continue
            children = self.ax.attribute(element, "AXChildren") or []
            for child in reversed(children):
                if child is None or budget <= 0:
                    continue
                budget -= 1
                role = self.ax.attribute(child, "AXRole")
                nodes.append((child, role, inside))
                stack.append((child, depth + 1, inside or role == "AXList"))
        return nodes

    def pressable_rows(self, list_element) -> list:
        return [row for row in (self.ax.attribute(list_element, "AXChildren") or [])
                if row is not None and self.ax.attribute(row, "AXRole") not in EDITABLE_ROLES
                and "AXPress" in self.ax.action_names(row)]

    def side_column(self, list_element, window) -> bool:
        list_size, window_size = self.ax.attribute(list_element, "AXSize"), self.ax.attribute(window, "AXSize")
        if not (isinstance(list_size, tuple) and isinstance(window_size, tuple)) or window_size[0] <= 0:
            return False
        return list_size[0] <= window_size[0] * SIDE_COLUMN_RATIO

    def chat_list(self, window, nodes):
        """The recent-chat list of window, or None: exactly one AXList with pressable rows, at the side."""
        lists = [(element, rows) for element, role, _ in nodes if role == "AXList"
                 for rows in [self.pressable_rows(element)] if rows]
        if len(lists) != 1 or not self.side_column(lists[0][0], window):
            return None
        return lists[0][1]

    def leading_text(self, row):
        """The row's name label, NFC: the first label of a descendant, else the row's own label.

        A row that exposes its parts gives the name label alone. A row that is one text gives
        the whole text (name, preview and time). Editable controls are skipped.
        """
        stack = [(child, 1) for child in reversed(self.ax.attribute(row, "AXChildren") or []) if child is not None]
        while stack:
            element, depth = stack.pop()
            if self.ax.attribute(element, "AXRole") in EDITABLE_ROLES:
                continue
            text = self._label(element)
            if text is not None:
                return text
            if depth < ROW_TEXT_DEPTH:
                children = self.ax.attribute(element, "AXChildren") or []
                stack.extend((child, depth + 1) for child in reversed(children) if child is not None)
        return None if self.ax.attribute(row, "AXRole") in EDITABLE_ROLES else self._label(row)

    def _label(self, element):
        for name in TEXT_ATTRIBUTES:
            text = self.ax.attribute(element, name)
            if isinstance(text, str) and text.strip():
                return _nfc(text)
        return None

    def shows_header(self, window, name: str, nodes=None) -> bool:
        """True when the window title or a static text outside any list equals the name (or name + " (N)")."""
        title = self.ax.attribute(window, "AXTitle")
        if isinstance(title, str) and _header_matches(_nfc(title), name):
            return True
        for element, role, inside in (self.walk(window) if nodes is None else nodes):
            if role == "AXStaticText" and not inside:
                for attribute in ("AXValue", "AXTitle"):
                    text = self.ax.attribute(element, attribute)
                    if isinstance(text, str) and _header_matches(_nfc(text), name):
                        return True
        return False

    def chat_windows_showing(self, windows: dict, name: str) -> int:
        """How many chat windows show the name as header; a window with a recent-chat list never counts."""
        count = 0
        for window in windows.values():
            nodes = self.walk(window)
            count += self.chat_list(window, nodes) is None and self.shows_header(window, name, nodes)
        return count


def reveal_offspace(name: str, ax=None, *, clock=time.monotonic, sleep=time.sleep) -> dict:
    """Press the one recent-chat row for name and confirm that its chat window opened.

    Returns {"new_window": bool, "focus_changed": bool}. Raises BridgeError with the
    codes and reasons listed in docs/troubleshooting.md. Presses at most once.
    """
    session = _Session(ax if ax is not None else system_layer(), clock, sleep)
    pid = session.open()
    try:
        before = session.windows(pid, SCAN_SECONDS)
    except _ScanTimeout:
        raise BridgeError("ui_automation_timeout") from None
    if not before:
        raise BridgeError("wechat_window_unavailable", reason="window_not_found")
    candidates = []
    for window in before.values():
        rows = session.chat_list(window, session.walk(window))
        if rows is not None:
            candidates.append(rows)
    if not candidates:
        raise BridgeError("ui_automation_unverified", reason="chat_list_not_found")
    if len(candidates) > 1:
        raise BridgeError("ui_automation_unverified", reason="main_window_ambiguous")
    rows = candidates[0]
    wanted = _nfc(name)
    showing_before = session.chat_windows_showing(before, wanted)
    matches, near = [], 0
    for row in rows:
        text = session.leading_text(row)
        if text is not None and _row_matches(text, wanted):
            matches.append(row)
        elif text is not None and text.startswith(wanted):
            near += 1  # Starts with the name but goes on, as "Alice Smith" does for "Alice".
    if len(matches) > 1 or near:
        raise BridgeError("ui_automation_unverified", reason="row_ambiguous")
    if not matches:
        raise BridgeError("ui_automation_unverified", reason="chat_not_in_recent_list")
    # The row may have changed while the windows were scanned: read it again before the press.
    again = session.leading_text(matches[0])
    if again is None or not _row_matches(again, wanted):
        raise BridgeError("ui_automation_unverified", reason="chat_not_in_recent_list")
    front_before = session.ax.frontmost_pid()
    error = session.ax.press(matches[0])
    if error == PRESS_API_DISABLED:
        raise BridgeError("ui_automation_permission_missing")
    if error not in (PRESS_OK, PRESS_CANNOT_COMPLETE):
        raise BridgeError("ui_automation_failed", reason="press_failed")
    # A press that timed out may still have opened the chat: confirm before reporting anything.
    new_window = _confirm(session, pid, showing_before, wanted)
    if new_window is None:
        reason = "press_not_confirmed" if error == PRESS_CANNOT_COMPLETE else "open_not_confirmed"
        raise BridgeError("ui_automation_unverified", reason=reason)
    # Read after the confirmation wait, so a late switch of Space or app also shows.
    front_after = session.ax.frontmost_pid()
    focus_changed = front_before is not None and front_after is not None and front_before != front_after
    return {"new_window": new_window, "focus_changed": focus_changed}


def _confirm(session, pid, showing_before: int, name):
    """True for a new chat window, False for an existing one, None when neither shows the name in time.

    A chat window is new when more chat windows show the name than before the press. Element
    ids are not stable enough to tell windows apart, so the count decides. The window with the
    recent-chat list never counts.
    """
    deadline = session.clock() + CONFIRM_SECONDS
    showing = 0
    while True:
        try:
            after = session.windows(pid, SCAN_SECONDS)
        except _ScanTimeout:
            after = {}
        showing = session.chat_windows_showing(after, name)
        if showing > showing_before:
            return True
        if session.clock() + POLL_SECONDS > deadline:
            break
        session.sleep(POLL_SECONDS)
    return False if showing else None


def probe_offspace(ax=None, *, clock=time.monotonic, sleep=time.sleep) -> dict:
    """Read-only shape of WeChat's standard windows: counts of roles, actions and list rows; no text, no action."""
    session = _Session(ax if ax is not None else system_layer(), clock, sleep)
    pid = session.open()
    try:
        found = session.windows(pid, SCAN_SECONDS)
    except _ScanTimeout:
        raise BridgeError("ui_automation_timeout") from None
    details, candidates = [], 0
    for window in found.values():
        nodes = session.walk(window)
        roles, actions, dropped = Counter(), Counter(), 0
        for element, role, _ in nodes:
            if isinstance(role, str) and AX_TOKEN.fullmatch(role):
                roles[role] += 1
            else:
                dropped += 1
            for action in session.ax.action_names(element):
                if AX_TOKEN.fullmatch(action):
                    actions[action] += 1
        lists = [element for element, role, _ in nodes if role == "AXList"]
        pressable = [(element, session.pressable_rows(element)) for element in lists]
        pressable = [(element, rows) for element, rows in pressable if rows]
        rows = pressable[0][1] if len(pressable) == 1 else []
        texts = [session.leading_text(row) for row in rows]
        # Which whitespace and control characters the row texts hold, as code points: this shows the separator.
        separators = Counter(f"U+{ord(c):04X}" for t in texts if t is not None
                             for c in sorted(set(t)) if unicodedata.category(c) in SEPARATOR_CATEGORIES)
        is_main = session.chat_list(window, nodes) is not None
        candidates += is_main
        details.append({"elements": len(nodes), "roles": dict(sorted(roles.items())),
                        "actions": dict(sorted(actions.items())), "dropped": dropped, "lists": len(lists),
                        "pressable_lists": len(pressable),
                        "side_column": len(pressable) == 1 and session.side_column(pressable[0][0], window),
                        "rows": len(rows), "rows_with_text": sum(t is not None for t in texts),
                        "rows_with_separator": sum(t is not None and any(s in t for s in ROW_SEPARATORS) for t in texts),
                        "row_characters": dict(sorted(separators.items())),
                        "window_size_known": isinstance(session.ax.attribute(window, "AXSize"), tuple),
                        "list_size_known": len(pressable) == 1
                        and isinstance(session.ax.attribute(pressable[0][0], "AXSize"), tuple),
                        "recent_chat_list": is_main})
    return {"windows": len(found), "main_window_candidates": candidates, "window_details": details}
