"""The send sequence. Fails closed: every step is verified by reading the window, never by a return code.

Adapted from github.com/ethanyzhang/Wechat-MCP (MIT).
"""
import re
import time
import unicodedata

from ..core.errors import BridgeError
from .driver import UiDriver, UiError, WindowState
from .log import SendLog
from .names import emoji_joiner, ignorable, unsafe_name

MAX_TEXT_CHARACTERS = 2000
CONFIRM_SECONDS = 3.0
CONVERSATION_ID = re.compile(r"conversation_[0-9a-f]{64}")

# Helper codes and the public code each one maps to. Every helper code is reported before anything is pressed.
UI_REFUSALS = {
    "no_accessibility": "refused_no_accessibility",
    "wechat_not_running": "refused_wechat_not_running",
    "wechat_ambiguous": "refused_wechat_ambiguous",
    "wechat_changed": "refused_state_changed",
    "wechat_not_frontmost": "refused_wechat_not_frontmost",
    "target_obscured": "refused_target_obscured",
    "no_window": "refused_no_window",
    "chat_list_not_showing": "refused_chat_list_not_showing",
    "chat_not_in_list": "refused_chat_not_in_list",
    "chat_name_ambiguous": "refused_chat_ambiguous",
    "row_not_visible": "refused_row_not_visible",
    "state_changed": "refused_state_changed",
    "send_control_not_found": "refused_send_control_not_found",
    "ui_unavailable": "refused_ui_unavailable",
    "helper_unavailable": "send_helper_unavailable",
    "helper_untrusted": "send_helper_untrusted",
}
SENT = {"state": "sent", "evidence": "window_shows_message", "next_action": "none"}
UNCONFIRMED = {"state": "unconfirmed", "blocked": True, "next_action": "ask_user",
               "note": ("The message may or may not have been sent. Do not resend. Ask the user to check the chat in "
                        "WeChat. Sends to this conversation stay blocked until the user runs send-unblock in a terminal.")}


def ui_refusal(code: str) -> str:
    return UI_REFUSALS.get(code, "refused_ui_unavailable")


# A message may not hold a code point that can hide or reorder text: every Default_Ignorable_Code_Point and every
# character in Cc (C0 and C1 controls, except newline), Cf, Zl, Zp, Co, Cn (unassigned in Python's Unicode data) and
# Cs. Exceptions: U+FE0E and U+FE0F directly after an emoji base (a symbol, So, or a keycap digit, # or * followed by
# U+20E3), and U+200D between two emoji (names.emoji_joiner).
_TEXT_CATEGORIES = frozenset({"Cc", "Cf", "Zl", "Zp", "Co", "Cn", "Cs"})
_PRESENTATION = ("\ufe0e", "\ufe0f")
_KEYCAP_BASES = frozenset("0123456789#*")


def _presentation_selector(text: str, index: int) -> bool:
    if index == 0:
        return False
    before = text[index - 1]
    if unicodedata.category(before) == "So":
        return True
    return before in _KEYCAP_BASES and text[index + 1:index + 2] == "\u20e3"


def _hidden(text: str, index: int) -> bool:
    c = text[index]
    if c == "\n" or not (unicodedata.category(c) in _TEXT_CATEGORIES or ignorable(c)):
        return False
    if c in _PRESENTATION:
        return not _presentation_selector(text, index)
    if c == "\u200d":
        return not emoji_joiner(text, index)
    return True


def check_text(text) -> str:
    """Non-empty text of at most 2000 characters with no code point that can hide or reorder text (see
    _TEXT_CATEGORIES); raises invalid_text."""
    if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT_CHARACTERS:
        raise BridgeError("invalid_text")
    if any(_hidden(text, i) for i in range(len(text))):
        raise BridgeError("invalid_text")
    return text


def title_matches(state: WindowState, name: str, kind: str) -> bool:
    # Exact title, compared code point by code point like the helper (no normalization, so a look-alike title never
    # matches); a group also shows a member-count label, a direct chat never does.
    return state.title == name and (state.count_label is not None) == (kind == "group")


class Sender:
    def __init__(self, driver: UiDriver, log: SendLog, resolve, *, check_allowlist, check_account, lock,
                 confirm=None, sleep=time.sleep, clock=time.monotonic):
        """Callables:

        resolve(conversation_id) -> Recipient (send/recipient.py), read live at call time.
        check_allowlist(conversation_id) raises refused_recipient_not_allowed or invalid_send_allowlist.
        check_account(pid) raises refused_wrong_account or refused_account_unverified.
        confirm(name, kind, text) -> bool is the person's answer (CLI only); the MCP tool passes None.
        """
        self.driver, self.log, self.resolve = driver, log, resolve
        self.check_allowlist, self.check_account, self.lock, self.confirm = check_allowlist, check_account, lock, confirm
        self.sleep, self.clock = sleep, clock

    def send(self, conversation_id: str, recipient_name: str, text: str) -> dict:
        """Send one text message. Returns SENT or UNCONFIRMED; every refusal raises a BridgeError.

        `sent` means the window shows the message, not that WeChat delivered it. Never retried.
        """
        check_text(text)
        if not isinstance(conversation_id, str) or not CONVERSATION_ID.fullmatch(conversation_id):
            raise BridgeError("invalid_id")
        if not isinstance(recipient_name, str) or not recipient_name:
            raise BridgeError("refused_recipient_mismatch")
        if unsafe_name(recipient_name):
            raise BridgeError("refused_recipient_name_unsafe")
        self.check_allowlist(conversation_id)
        recipient = self.resolve(conversation_id)
        name, kind = recipient.display_name, recipient.kind
        if not name or kind not in ("direct", "group"):
            raise BridgeError("refused_recipient_unnamed")
        if unsafe_name(name):
            raise BridgeError("refused_recipient_name_unsafe")
        if recipient.name_count != 1:
            raise BridgeError("refused_recipient_ambiguous")
        if recipient_name != name:
            raise BridgeError("refused_recipient_mismatch")
        if self.confirm is not None and self.confirm(name, kind, text) is not True:
            raise BridgeError("send_cancelled")
        with self.lock():
            self.log.check_allowed(conversation_id, text)
            return self._send_locked(conversation_id, name, kind, text)

    def _state(self, pid) -> WindowState:
        try:
            return self.driver.state(pid)
        except UiError as error:
            raise BridgeError(ui_refusal(error.code)) from None

    def _send_locked(self, conversation_id, name, kind, text):
        driver = self.driver
        activated = False
        try:
            if not driver.trusted():
                raise BridgeError("refused_no_accessibility")
            pid = driver.wechat_pid()
            self.check_account(pid)
            activated = True
            driver.activate(pid)
            driver.open_chat(pid, name, kind)
        except UiError as error:
            if activated:
                self._note_refused(conversation_id)   # WeChat came to the front; the refusal counts toward the cap
            raise BridgeError(ui_refusal(error.code)) from None
        try:
            return self._after_open(conversation_id, pid, name, kind, text)
        except BridgeError as error:
            if error.code.startswith("refused_"):
                self._note_refused(conversation_id)   # opening the chat already touched WeChat (it marks the chat read)
            raise

    def _note_refused(self, conversation_id):
        try:
            self.log.refused(conversation_id)
        except BridgeError:
            pass   # The refusal itself still reaches the caller.

    def _lift(self, conversation_id):
        try:
            self.log.unblock(conversation_id)
        except BridgeError:
            pass   # The block stays: a person lifts it with send-unblock.

    def _after_open(self, conversation_id, pid, name, kind, text):
        driver = self.driver
        state = self._state(pid)
        if not title_matches(state, name, kind):
            raise BridgeError("refused_wrong_chat")
        if state.composer_text is None or state.send_enabled is None:
            raise BridgeError("refused_ui_unavailable")
        if state.composer_text != "":
            raise BridgeError("refused_draft_present")
        baseline = state.bubbles
        try:
            driver.set_composer(pid, name, kind, text)
            state = self._state(pid)
            if not title_matches(state, name, kind) or state.composer_text != text or state.send_enabled is not True:
                raise BridgeError("refused_composer_mismatch")
            # Durable before the press; either write failing raises send_log_unavailable and nothing is sent.
            self.log.block(conversation_id, "pending")
            try:
                self.log.attempt(conversation_id, text)
            except BridgeError:
                self._lift(conversation_id)
                raise
        except UiError as error:
            self._clear_if_ours(pid, name, kind, text)
            raise BridgeError(ui_refusal(error.code)) from None
        except BridgeError:
            self._clear_if_ours(pid, name, kind, text)
            raise
        try:
            driver.click_send(pid, name, kind, text)
        except UiError as error:
            # The helper refused before pressing: nothing was sent. Take our text back out and say so.
            code = ui_refusal(error.code)
            self._clear_if_ours(pid, name, kind, text)
            self.log.result(conversation_id, text, code)
            self._lift(conversation_id)
            raise BridgeError(code) from None
        except BaseException:
            # The press may have happened: never claim otherwise, never retry. BaseException: a Ctrl-C during the
            # press or the confirmation still ends as a logged `unconfirmed`, never as "cancelled".
            outcome = "unconfirmed"
        else:
            try:
                outcome = self._confirm(pid, name, kind, text, baseline)
            except BaseException:
                outcome = "unconfirmed"
        self.log.result(conversation_id, text, outcome)
        if outcome == "sent":
            self._lift(conversation_id)
            return dict(SENT)
        try:
            self.log.block(conversation_id, "unconfirmed")
        except BridgeError:
            pass   # The pending block written before the press already holds.
        return dict(UNCONFIRMED)

    def _clear_if_ours(self, pid, name, kind, text):
        """Take our text back out. The driver checks chat and contents in the same step it clears, so a chat switch
        between a check and the write cannot erase someone else's draft."""
        try:
            self.driver.clear_composer(pid, name, kind, text)
        except Exception:
            pass

    def _confirm(self, pid, name, kind, text, baseline) -> str:
        """sent only when, in the same chat, the composer emptied and exactly one new bubble, equal to the text, is last.

        The helper reports bubble texts but not who sent each one, so any other new bubble makes the result
        unconfirmed: an incoming message with the same text must not count as ours."""
        end = self.clock() + CONFIRM_SECONDS
        while True:
            state = self.driver.state(pid)
            if title_matches(state, name, kind) and state.composer_text == "" and one_new_bubble(baseline, state.bubbles, text):
                return "sent"
            if self.clock() >= end:
                return "unconfirmed"
            self.sleep(0.25)



def one_new_bubble(before, after, text) -> bool:
    """True when after is before plus one bubble equal to text at the end.

    Older bubbles may have scrolled out at the top, so everything before the last bubble must be the end of
    before. A list that did not change, that only lost bubbles at the top, or that gained any other bubble,
    gives False."""
    before, after = tuple(before), tuple(after)
    if not after or after[-1] != text or (len(after) <= len(before) and before[len(before) - len(after):] == after):
        return False
    rest = after[:-1]
    # With an earlier list, the bubble above the new one must still be its last bubble: a list that lost its
    # last bubble and now ends in an older bubble with the same text is not a send.
    if before and not rest:
        return False
    return len(rest) <= len(before) and before[len(before) - len(rest):] == rest


def build_sender(config, driver, *, confirm=None, resolve=None, account_runner=None) -> Sender:
    """The Sender every entry point uses (CLI and MCP): the send folder, lock and log of this state directory."""
    from functools import partial
    import subprocess
    from ..adapters.identity import load_identity_key
    from .account import check_account
    from .allowlist import check_allowed
    from .log import send_directory, send_key, send_lock
    from .recipient import resolve_recipient
    directory = send_directory(config)
    log = SendLog(directory, send_key(load_identity_key(config)))
    return Sender(driver, log, resolve or partial(resolve_recipient, config),
                  check_allowlist=partial(check_allowed, config),
                  check_account=partial(check_account, config, runner=account_runner or subprocess.run),
                  lock=partial(send_lock, directory), confirm=confirm)
