"""Fetch one missing original file through Accessibility: open its chat off-Space and press its download control.

Used by `wechat-bridge fetch ATTACHMENT_ID` when the helper is on in mode `offspace`. It is the
non-network path next to the CDN option, and it is UNTESTED on a real WeChat. Steps, each one checked:

1. The switch is on and the mode is offspace, before any read.
2. A live read of the attachment: it is a file (else unsupported_kind) whose original does not
   resolve on this Mac (else attachment_already_local). The conversation name and the file name
   come from the same live source. WeChat gets only the name, so the name must be safe and unique by
   the send path's rules (send/names.py): no character that can hide or reorder text (else
   chat_name_unsafe), and no other contact or conversation whose display name, remark or nickname
   has the same look-alike skeleton (else chat_name_ambiguous). Both are checked before any
   Accessibility call.
3. The offspace reveal (offspace.reveal_offspace) presses the chat's recent-chat row once and
   confirms its chat window.
4. Exactly one chat window shows the chat name, and it holds exactly one message list.
5. Exactly one row of that list has a label that matches the file name by the offspace row rule
   (offspace.row_matches): the exact name, or the name followed by a line break or tab
   (offspace.ROW_SEPARATORS). Case counts; both sides are NFC. Any other label that starts with the
   file name and goes on makes the match ambiguous. Every row is read whole: a row with more than
   ROW_ELEMENTS elements or deeper than ROW_DEPTH levels is refused (row_too_large), so no check below
   decides on a partial view of a row.
6. The row shows no download in progress: no progress indicator and no cancel or pause control.
7. Exactly one control of that row is a download control: role AXButton, action AXPress, and every
   label it has is in DOWNLOAD_LABELS. The row itself is never pressed: its own press most likely
   opens the file. A control with an open label is never a candidate.
8. The row and the control are read again, then the control gets one AXPress. Never a second one.
9. Live reads of the attachment until its original resolves (original_available) or
   DOWNLOAD_SECONDS pass.

Row and control labels are compared in memory only. They never reach a result, an error, stdout or
a log. DOWNLOAD_LABELS are not verified against a real WeChat: `ui-automation probe --chat` counts
how many controls match them, without printing any text, so the owner can check them first.
"""
import time
import unicodedata
from collections import Counter

from . import offspace
from .core.errors import BridgeError

# The labels of WeChat's download control, English and Chinese. UNVERIFIED: no real WeChat was probed.
DOWNLOAD_LABELS = frozenset({"Download", "下载"})
# Labels that mark a control the helper must never press, and labels of a download that already runs.
OPEN_LABELS = frozenset({"Open", "打开", "Open Folder", "打开文件夹", "Show in Finder", "在访达中显示",
                         "Preview", "预览"})
CANCEL_LABELS = frozenset({"Cancel", "取消", "Pause", "暂停"})
CONTROL_ROLE = "AXButton"
PROGRESS_ROLES = frozenset({"AXProgressIndicator", "AXBusyIndicator"})
ROW_DEPTH = 6
ROW_ELEMENTS = 200
DOWNLOAD_SECONDS = 60.0
DOWNLOAD_POLL_SECONDS = 1.0
# Live-read codes that mean "not yet": the source can be busy while WeChat writes the download, and an index
# build that is still running is not a final answer (the next poll continues it).
NOT_YET = frozenset({"source_busy", "source_changed", "call_timeout", "query_timeout", "index_building"})
MAX_SHAPES = 24

FETCH_NEXT_STEP = ("WeChat downloaded the file to this Mac. Read it with get_attachment. The chat is now marked "
                   "read in WeChat, and its chat window stays open on the Space where WeChat is: close it there "
                   "when you are done.")


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text)


def _labels(session, element) -> list:
    """Every non-blank text attribute of one element, NFC."""
    out = []
    for name in offspace.TEXT_ATTRIBUTES:
        text = session.ax.attribute(element, name)
        if isinstance(text, str) and text.strip():
            out.append(_nfc(text))
    return out


def _subtree(session, row) -> tuple:
    """(nodes, truncated): (element, role) for the row and its descendants, depth and size bounded; editable
    controls are never read. truncated is True when an element lies past ROW_ELEMENTS or ROW_DEPTH."""
    nodes, stack, truncated = [], [(row, 0)], False
    while stack and len(nodes) < ROW_ELEMENTS:
        element, depth = stack.pop()
        role = session.ax.attribute(element, "AXRole")
        nodes.append((element, role))
        if role in offspace.EDITABLE_ROLES:
            continue
        children = [child for child in session.ax.attribute(element, "AXChildren") or [] if child is not None]
        if depth >= ROW_DEPTH:
            truncated = truncated or bool(children)
            continue
        stack.extend((child, depth + 1) for child in reversed(children))
    return nodes, truncated or bool(stack)


def _row_nodes(session, row) -> list:
    """The row's subtree; a row too large to read whole is refused, so no check decides on a partial view."""
    nodes, truncated = _subtree(session, row)
    if truncated:
        raise BridgeError("ui_element_ambiguous", reason="row_too_large")
    return nodes


def _row_match(session, row, file_name: str) -> tuple:
    """(matches, near) for one row, by the offspace row rule: a label equals the file name, or starts with it
    and a line break or tab; near is a label that starts with the file name and goes on in any other way."""
    matches = near = False
    for element, role in _row_nodes(session, row):
        if role in offspace.EDITABLE_ROLES:
            continue
        for label in _labels(session, element):
            if offspace.row_matches(label, file_name):
                matches = True
            elif label.startswith(file_name):
                near = True
    return matches, near


def _control_kind(session, element, role) -> str | None:
    """download, open, cancel, other or unlabeled for a pressable control; None for anything else."""
    if role in offspace.EDITABLE_ROLES or "AXPress" not in session.ax.action_names(element):
        return None
    labels = set(_labels(session, element))
    if not labels:
        return "unlabeled"
    if labels & OPEN_LABELS:
        return "open"
    if labels & CANCEL_LABELS:
        return "cancel"
    if role == CONTROL_ROLE and labels <= DOWNLOAD_LABELS:
        return "download"
    return "other"


def _download_controls(session, row) -> tuple:
    """(download controls, in_progress) among the row's descendants; the row itself never counts."""
    controls, in_progress = [], False
    for element, role in _row_nodes(session, row)[1:]:
        if role in PROGRESS_ROLES:
            in_progress = True
        kind = _control_kind(session, element, role)
        if kind == "cancel":
            in_progress = True
        elif kind == "download":
            controls.append(element)
    return controls, in_progress


def _chat_window(session, pid: int, name: str):
    """The one chat window that shows the chat name; a window with a recent-chat list never counts."""
    try:
        windows = session.windows(pid, offspace.SCAN_SECONDS)
    except offspace._ScanTimeout:
        raise BridgeError("ui_automation_timeout") from None
    found = []
    for window in windows.values():
        nodes = session.walk(window)
        if session.chat_list(window, nodes) is None and session.shows_header(window, name, nodes):
            found.append((window, nodes))
    if not found:
        raise BridgeError("ui_element_not_found", reason="chat_window_not_found")
    if len(found) > 1:
        raise BridgeError("ui_element_ambiguous", reason="chat_window_ambiguous")
    return found[0]


def _message_rows(session, nodes) -> list:
    """The rows of the one message list of a chat window: an AXList that is not inside another list."""
    lists = []
    for element, role, inside in nodes:
        if role == "AXList" and not inside:
            rows = [row for row in (session.ax.attribute(element, "AXChildren") or []) if row is not None]
            if rows:
                lists.append(rows)
    if not lists:
        raise BridgeError("ui_element_not_found", reason="message_list_not_found")
    if len(lists) > 1:
        raise BridgeError("ui_element_ambiguous", reason="message_list_ambiguous")
    return lists[0]


def _file_row(session, rows, file_name: str):
    matches, near = [], 0
    for row in rows:
        matched, close = _row_match(session, row, file_name)
        if matched:
            matches.append(row)
        near += close
    if len(matches) > 1 or near:
        raise BridgeError("ui_element_ambiguous", reason="file_row_ambiguous")
    if not matches:
        raise BridgeError("ui_element_not_found", reason="file_not_in_loaded_messages")
    return matches[0]


def press_download(name: str, file_name: str, ax=None, *, clock=time.monotonic, sleep=time.sleep,
                   dry_run: bool = False) -> dict:
    """Open the chat off-Space, find the file's one download control and press it once.

    Returns {"new_window", "focus_changed", "pressed", "press_timed_out"}. With dry_run nothing is pressed,
    not even the chat row: the chat must already have its own window. Raises BridgeError with the codes
    and reasons in docs/troubleshooting.md.
    """
    layer = ax if ax is not None else offspace.system_layer()
    wanted, file_name = _nfc(name), _nfc(file_name)
    new_window = focus_changed = False
    if not dry_run:
        opened = offspace.reveal_offspace(name, layer, clock=clock, sleep=sleep)
        new_window, focus_changed = opened["new_window"], opened["focus_changed"]
    session = offspace._Session(layer, clock, sleep)
    pid = session.open()
    window, nodes = _chat_window(session, pid, wanted)
    row = _file_row(session, _message_rows(session, nodes), file_name)
    controls, in_progress = _download_controls(session, row)
    if in_progress:
        raise BridgeError("download_in_progress")
    if not controls:
        raise BridgeError("download_control_missing")
    if len(controls) > 1:
        raise BridgeError("ui_element_ambiguous", reason="download_control_ambiguous")
    control = controls[0]
    # The list may have moved while it was read: check the row and the control again right before the press.
    if _row_match(session, row, file_name) != (True, False) or \
            _control_kind(session, control, session.ax.attribute(control, "AXRole")) != "download":
        raise BridgeError("ui_element_not_found", reason="file_not_in_loaded_messages")
    if dry_run:
        return {"new_window": False, "focus_changed": False, "pressed": False, "press_timed_out": False}
    front_before = layer.frontmost_pid()
    error = layer.press(control)
    if error == offspace.PRESS_API_DISABLED:
        raise BridgeError("ui_automation_permission_missing")
    if error not in (offspace.PRESS_OK, offspace.PRESS_CANNOT_COMPLETE):
        raise BridgeError("ui_automation_failed", reason="press_failed")
    front_after = layer.frontmost_pid()
    focus_changed = focus_changed or (front_before is not None and front_after is not None
                                      and front_before != front_after)
    return {"new_window": new_window, "focus_changed": focus_changed, "pressed": True,
            "press_timed_out": error == offspace.PRESS_CANNOT_COMPLETE}


def _original_state(config, service, attachment_id: str) -> tuple:
    """(AttachmentRef, availability) from one live read; the file is verified against its mapping."""
    from .attachments.resolver import resolve_attachment
    ref = service.queries.attachment_ref(attachment_id)
    if ref.kind != "file":
        return ref, None
    with resolve_attachment(ref, config, decode=False) as result:
        return ref, result.availability


def _wait_for_original(config, service, attachment_id: str, clock, sleep) -> None:
    """Poll live reads until the original resolves; raises download_timeout after DOWNLOAD_SECONDS."""
    deadline = clock() + DOWNLOAD_SECONDS
    while True:
        try:
            if _original_state(config, service, attachment_id)[1] == "original_available":
                return
        except BridgeError as error:
            if error.code not in NOT_YET:
                raise
        if clock() + DOWNLOAD_POLL_SECONDS > deadline:
            raise BridgeError("download_timeout")
        sleep(DOWNLOAD_POLL_SECONDS)


def fetch(config, attachment_id: str, *, ax=None, service=None, clock=time.monotonic, sleep=time.sleep,
          dry_run: bool = False) -> dict:
    """Download one missing original file through WeChat's own download control; one id per call.

    Raises ui_automation_disabled, or ui_automation_unverified with reason mode_not_offspace, before any
    read. Then unsupported_kind, attachment_already_local, attachment_unavailable,
    conversation_name_unavailable or a live-read code; then ui_element_ambiguous with reason chat_name_unsafe
    or chat_name_ambiguous, before any Accessibility call; then the offspace and fetch Accessibility codes;
    after the press, download_timeout. ax replaces the Accessibility layer (tests pass a fake).
    """
    from .search.query import CONTENT_TRUST
    from .core.ui_switch import ui_automation_enabled, ui_automation_mode
    if not ui_automation_enabled(config):
        raise BridgeError("ui_automation_disabled")
    if ui_automation_mode(config) != "offspace":
        raise BridgeError("ui_automation_unverified", reason="mode_not_offspace")
    if service is None:
        from .mcp.service import ToolService
        service = ToolService(config)
    from .core.budget import repeat_while_building
    from .send.names import unsafe_name
    from .send.recipient import resolve_recipient

    def target():
        ref, availability = _original_state(config, service, attachment_id)
        if ref.kind != "file":
            raise BridgeError("unsupported_kind")
        if availability == "original_available":
            raise BridgeError("attachment_already_local")
        if availability != "not_local":
            raise BridgeError("attachment_unavailable")
        context = service.queries.get_context(ref.message_id, before=0, after=0)
        message = context["message"]
        name = service.queries.get_conversation(message["conversation_id"]).get("display_name")
        if not name:
            raise BridgeError("conversation_name_unavailable")
        # WeChat is given only the chat name, so it must name one chat: the send path's name checks, before any press.
        if unsafe_name(name):
            raise BridgeError("ui_element_ambiguous", reason="chat_name_unsafe")
        if resolve_recipient(config, message["conversation_id"], repository=service.queries, proof=False).name_count != 1:
            raise BridgeError("ui_element_ambiguous", reason="chat_name_ambiguous")
        return ref, context, message, name
    # The reads before any Accessibility call repeat on index_building in this process, so the kept build
    # moves forward; service.queries opens a call budget for each read.
    ref, context, message, name = repeat_while_building(target, own_budget=False)
    if not ref.original_filename:
        raise BridgeError("ui_element_not_found", reason="file_name_unavailable")
    pressed = press_download(name, ref.original_filename, ax, clock=clock, sleep=sleep, dry_run=dry_run)
    result = {"content_trust": CONTENT_TRUST, "attachment_id": ref.attachment_id, "message_id": ref.message_id,
              "kind": ref.kind, "conversation_id": message["conversation_id"], "conversation_name": name,
              "utc_timestamp": message.get("utc_timestamp"), "path": "offspace"}
    if context.get("key_coverage_incomplete"):
        result["key_coverage_incomplete"] = True
    if dry_run:
        return result | {"status": "dry_run", "download_control_found": True, "pressed": False,
                         "availability": "not_local"}
    _wait_for_original(config, service, attachment_id, clock, sleep)
    return result | {"status": "downloaded", "confirmed": True, "action": "press", "pressed": True,
                     "availability": "original_available", "new_window": pressed["new_window"],
                     "focus_changed": pressed["focus_changed"], "next_step": FETCH_NEXT_STEP}


def _shape(roles: Counter, pressable: int) -> str:
    return "+".join(f"{role}*{count}" for role, count in sorted(roles.items())) + f";press*{pressable}"


def probe_chat_windows(ax=None, *, clock=time.monotonic, sleep=time.sleep) -> dict:
    """Read-only shape of WeChat's chat windows and their message rows: counts only, no text, no action.

    For each standard window without a recent-chat list it counts roles, actions and lists, and for the
    rows of each top-level list: row shapes (role counts and pressable count), controls by kind
    (download, open, cancel, other, unlabeled; the labels themselves are compared in memory only),
    rows with exactly one download control, rows with a download in progress, rows too large to read
    whole (fetch refuses them with row_too_large), and the separator characters in row labels as code
    points.
    """
    session = offspace._Session(ax if ax is not None else offspace.system_layer(), clock, sleep)
    pid = session.open()
    try:
        found = session.windows(pid, offspace.SCAN_SECONDS)
    except offspace._ScanTimeout:
        raise BridgeError("ui_automation_timeout") from None
    details = []
    for window in found.values():
        nodes = session.walk(window)
        if session.chat_list(window, nodes) is not None:
            continue
        roles, actions = Counter(), Counter()
        for element, role, _ in nodes:
            if isinstance(role, str) and offspace.AX_TOKEN.fullmatch(role):
                roles[role] += 1
            for action in session.ax.action_names(element):
                if offspace.AX_TOKEN.fullmatch(action):
                    actions[action] += 1
        lists = [element for element, role, inside in nodes if role == "AXList" and not inside]
        shapes, controls, characters = Counter(), Counter(), Counter()
        rows = one_download = in_progress = pressable_rows = too_large = 0
        for element in lists:
            for row in session.ax.attribute(element, "AXChildren") or []:
                if row is None:
                    continue
                rows += 1
                pressable_rows += "AXPress" in session.ax.action_names(row)
                subtree, truncated = _subtree(session, row)
                too_large += truncated
                row_roles = Counter(role for _, role in subtree
                                    if isinstance(role, str) and offspace.AX_TOKEN.fullmatch(role))
                kinds = [kind for el, role in subtree[1:] for kind in [_control_kind(session, el, role)] if kind]
                controls.update(kinds)
                shapes[_shape(row_roles, len(kinds))] += 1
                one_download += kinds.count("download") == 1
                in_progress += "cancel" in kinds or any(role in PROGRESS_ROLES for _, role in subtree)
                for el, role in subtree:
                    if role in offspace.EDITABLE_ROLES:
                        continue
                    for label in _labels(session, el):
                        characters.update(f"U+{ord(c):04X}" for c in set(label)
                                          if unicodedata.category(c) in offspace.SEPARATOR_CATEGORIES)
        common = shapes.most_common(MAX_SHAPES)
        details.append({"elements": len(nodes), "roles": dict(sorted(roles.items())),
                        "actions": dict(sorted(actions.items())), "lists": len(lists), "rows": rows,
                        "pressable_rows": pressable_rows, "row_shapes": dict(common),
                        "other_row_shapes": sum(shapes.values()) - sum(count for _, count in common),
                        "controls": {kind: controls.get(kind, 0)
                                     for kind in ("download", "open", "cancel", "other", "unlabeled")},
                        "rows_with_one_download_control": one_download, "rows_in_progress": in_progress,
                        "rows_too_large": too_large,
                        "row_characters": dict(sorted(characters.items()))})
    return {"windows": len(found), "chat_windows": len(details), "chat_window_details": details}
