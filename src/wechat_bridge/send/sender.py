"""The send sequence. Fails closed: every step is verified by reading the window, never by a return code.

The recipient is checked with facts that the caller cannot make agree by accident. The conversation ID must name
exactly one conversation of the configured account, its display name must equal the name the caller gives, and no
other contact or conversation may have that name or a look-alike of it. When the caller also gives the ID of the
message that the send answers, that message must be in the same conversation. A Target holds what was resolved, and
the window steps take the recipient and the text from it and from nothing else. After the wait for the send lock,
again before the text is written, and again before Send is pressed, the sender checks that the call is still wanted,
that sending is still on, that the allowlist still holds the conversation and that it still resolves to the same
unique name and kind; any difference refuses.

The window shows a title and no conversation ID, and WeChat shows some chats under a title that the databases do not
hold. So a title alone does not say which conversation is open. The open chat must also show a message bubble equal
to a proof text: a recent text message that the databases hold for this conversation and for no other conversation
(search/live.py proof_texts). A conversation without such a text is refused before any window
step (refused_recipient_unverifiable), and a window that shows none of them is refused before anything is written
(refused_chat_unverified). The helper checks the same thing again in the step that writes the text and in the step
that presses Send.

A wrong conversation that is given with its own ID and its own name passes these checks: the sender cannot know
which chat the user meant. The allowlist limits where a send can go, and the result names the chat that got it.

Adapted from github.com/ethanyzhang/Wechat-MCP (MIT).
"""
from dataclasses import dataclass, field
import re
import time
import unicodedata

from ..core.errors import BridgeError
from .driver import UiDriver, UiError, WindowState
from .log import SendLog
from .names import emoji_joiner, ignorable, unsafe_name

MAX_TEXT_CHARACTERS = 2000
CONFIRM_SECONDS = 3.0
PROOF_SECONDS = 2.0   # how long the window may take to show the bubbles of a chat that was just opened
# The databases compare a proof text with this many messages of every other chat (PROOF_TAIL of search/live.py). A
# window that shows more bubbles than that can show an older message of another chat, so it proves nothing.
PROOF_MAX_BUBBLES = 40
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
    "chat_unverified": "refused_chat_unverified",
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


def shows_proof(state: WindowState, proof: tuple) -> bool:
    """A visible bubble equals one of the proof texts, compared code point by code point like the helper, in a
    window that shows no more than PROOF_MAX_BUBBLES bubbles, counted with the bubbles that have no text."""
    shown = len(state.bubbles) if state.bubble_count is None else state.bubble_count
    return shown <= PROOF_MAX_BUBBLES and any(bubble in proof for bubble in state.bubbles)


@dataclass(frozen=True)
class Target:
    """What one send was resolved to: one conversation, its name and kind as read from the databases, and the text."""
    conversation_id: str
    name: str = field(repr=False)
    kind: str
    text: str = field(repr=False)
    windows: tuple = field(default=(), repr=False)   # names the window may show (Recipient.window_names)


def sent_to(result: dict, target: Target) -> dict:
    """The result of a send with the chat it went to, so the caller can tell the user where the message is. The
    name is text that other people chose, so the result is marked like every other result that holds such text."""
    return dict(result, conversation_id=target.conversation_id,
                recipient={"display_name": target.name, "kind": target.kind}, content_trust="untrusted_external")


class Sender:
    def __init__(self, driver: UiDriver, log: SendLog, resolve, *, check_allowlist, check_account, lock, confirm=None,
                 check_enabled=None, abandoned=None, message_conversation=None, sleep=time.sleep, clock=time.monotonic):
        """Callables:

        resolve(conversation_id) -> Recipient (send/recipient.py), read live at call time.
        check_allowlist(conversation_id) raises refused_recipient_not_allowed or invalid_send_allowlist.
        check_account(pid) raises refused_wrong_account or refused_account_unverified.
        confirm(name, kind, text) -> bool is the person's answer (CLI only); the MCP tool passes None.
        check_enabled() raises send_disabled when sending was turned off; it runs at the start and before each
        window step. abandoned() -> bool says the caller stopped waiting; nothing more is written or pressed then.
        message_conversation(message_id) -> the conversation ID that holds that message (send/recipient.py).
        """
        self.driver, self.log, self.resolve = driver, log, resolve
        self.check_allowlist, self.check_account, self.lock, self.confirm = check_allowlist, check_account, lock, confirm
        self.check_enabled = check_enabled or (lambda: None)
        self.abandoned = abandoned or (lambda: False)
        self.message_conversation = message_conversation
        self.sleep, self.clock = sleep, clock

    def send(self, conversation_id: str, recipient_name: str, text: str, *, context_message_id: str | None = None) -> dict:
        """Send one text message. Returns SENT or UNCONFIRMED with the chat it went to; every refusal raises a
        BridgeError.

        `sent` means the window shows the message, not that WeChat delivered it. Never retried.
        context_message_id is the message that this send answers, when there is one. It must be in the conversation:
        a caller that read a message in one chat and took the ID of another chat is refused before any window step.
        """
        check_text(text)
        if not isinstance(conversation_id, str) or not CONVERSATION_ID.fullmatch(conversation_id):
            raise BridgeError("invalid_id")
        if not isinstance(recipient_name, str) or not recipient_name:
            raise BridgeError("refused_recipient_mismatch")
        if unsafe_name(recipient_name):
            raise BridgeError("refused_recipient_name_unsafe")
        self.check_enabled()
        self.check_allowlist(conversation_id)
        name, kind, proof, windows = self._resolved(conversation_id)
        if recipient_name != name and recipient_name not in windows:   # any unique name of the chat
            raise BridgeError("refused_recipient_mismatch")
        if context_message_id is not None:
            if self.message_conversation is None or self.message_conversation(context_message_id) != conversation_id:
                raise BridgeError("refused_context_mismatch")
        if not proof:
            raise BridgeError("refused_recipient_unverifiable")   # before the question and before any window step
        if self.confirm is not None and self.confirm(name, kind, text) is not True:
            raise BridgeError("send_cancelled")
        target = Target(conversation_id, name, kind, text, windows)
        with self.lock():
            self.log.check_allowed(conversation_id, text)
            self._check_again(target)   # the wait for the lock took time
            return self._send_locked(target)

    def _resolved(self, conversation_id):
        """Name, kind and proof texts of the conversation, read live; refuses a missing, unsafe or shared name."""
        recipient = self.resolve(conversation_id)
        name, kind = recipient.display_name, recipient.kind
        if not name or kind not in ("direct", "group"):
            raise BridgeError("refused_recipient_unnamed")
        if unsafe_name(name):
            raise BridgeError("refused_recipient_name_unsafe")
        if recipient.name_count != 1:
            raise BridgeError("refused_recipient_ambiguous")
        proof = recipient.proof
        if not isinstance(proof, tuple) or not all(isinstance(text, str) and text for text in proof):
            raise BridgeError("refused_recipient_unverifiable")
        windows = getattr(recipient, "window_names", ())
        if not isinstance(windows, tuple) or not all(isinstance(w, str) and w and not unsafe_name(w) for w in windows):
            raise BridgeError("refused_recipient_name_unsafe")
        return name, kind, proof, windows

    def _check_again(self, target: Target) -> tuple:
        """Before the first window step, before the text is written and before Send is pressed: the call is still
        wanted, sending is still on, the allowlist still holds the conversation and it still resolves to the same
        unique name and kind. Returns the proof texts as the databases hold them now; none refuses."""
        # The database read comes first: it can wait behind a read call, and the other three must be fresh after it.
        name, kind, proof, windows = self._resolved(target.conversation_id)
        if self.abandoned():
            raise BridgeError("send_cancelled")
        self.check_enabled()
        self.check_allowlist(target.conversation_id)
        if (name, kind, windows) != (target.name, target.kind, target.windows):
            raise BridgeError("refused_state_changed")
        if not proof:
            raise BridgeError("refused_recipient_unverifiable")
        return proof

    def _state(self, pid) -> WindowState:
        try:
            return self.driver.state(pid)
        except UiError as error:
            raise BridgeError(ui_refusal(error.code)) from None

    def _send_locked(self, target: Target):
        conversation_id, name, kind, text = target.conversation_id, target.name, target.kind, target.text
        driver = self.driver
        activated = False
        try:
            if not driver.trusted():
                raise BridgeError("refused_no_accessibility")
            pid = driver.wechat_pid()
            self.check_account(pid)
            activated = True
            driver.activate(pid)
            names = target.windows or (name,)
            for shown in names:      # the display name first; a system chat's interface label only if that is not listed
                try:
                    driver.open_chat(pid, shown, kind)
                    break
                except UiError as error:
                    if error.code != "chat_not_in_list" or shown == names[-1]:
                        raise
        except UiError as error:
            if activated:
                self._note_refused(conversation_id)   # WeChat came to the front; the refusal counts toward the cap
            raise BridgeError(ui_refusal(error.code)) from None
        try:
            return self._after_open(target, pid, shown)
        except BaseException:
            # Opening the chat already touched WeChat (it marks the chat read): a refusal, an interrupt or an error
            # nobody expected counts toward the limits.
            self._note_refused(conversation_id)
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

    def _after_open(self, target: Target, pid, shown):
        # shown: the name that the window shows for this chat. Every window check below uses it; the re-checks of the
        # databases (_check_again) use the stored name.
        conversation_id, name, kind, text = target.conversation_id, shown, target.kind, target.text
        driver = self.driver
        state = self._state(pid)
        if not title_matches(state, name, kind):
            raise BridgeError("refused_wrong_chat")
        if state.composer_text is None or state.send_enabled is None:
            raise BridgeError("refused_ui_unavailable")
        if state.composer_text != "":
            raise BridgeError("refused_draft_present")
        proof = self._check_again(target)   # opening the chat took time: nothing is written if anything changed
        state = self._proven(pid, name, kind, proof, self._state(pid))   # the window as it is after that check
        baseline = state.bubbles
        try:
            driver.set_composer(pid, name, kind, text, proof)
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
        except BaseException:
            # A refusal, an interrupt or an error nobody expected: nothing was pressed, so our text comes back out.
            self._clear_if_ours(pid, name, kind, text)
            raise
        try:
            proof = self._check_again(target)   # the last look before the press
        except BaseException:
            # Nothing was pressed: take our text back out, close the attempt as refused and lift the pending block.
            self._clear_if_ours(pid, name, kind, text)
            self.log.result(conversation_id, text, "refused_before_press")
            self._lift(conversation_id)
            raise
        try:
            driver.click_send(pid, name, kind, text, proof)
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
            return sent_to(SENT, target)
        try:
            self.log.block(conversation_id, "unconfirmed")
        except BridgeError:
            pass   # The pending block written before the press already holds.
        return sent_to(UNCONFIRMED, target)

    def _proven(self, pid, name, kind, proof, state) -> WindowState:
        """The window state once the open chat shows a proof text; refused_chat_unverified when it shows none.

        A chat that was just opened can take a moment to show its bubbles, so the window is read again for a short
        time. The title and kind must hold in every read."""
        end = self.clock() + PROOF_SECONDS
        while True:
            if not title_matches(state, name, kind):
                raise BridgeError("refused_wrong_chat")
            if shows_proof(state, proof):
                return state
            if self.clock() >= end:
                raise BridgeError("refused_chat_unverified")
            self.sleep(0.25)
            state = self._state(pid)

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


def check_send_enabled(state_dir) -> None:
    """Raise send_disabled unless sending is on for this state folder (core/switches.py send_allowed)."""
    from ..core.switches import send_allowed
    if not send_allowed(state_dir):
        raise BridgeError("send_disabled")


def build_sender(config, driver, *, confirm=None, resolve=None, account_runner=None, abandoned=None,
                 message_conversation=None) -> Sender:
    """The Sender every entry point uses (CLI and MCP): the send folder, lock and log of this state directory.

    confirm is the terminal prompt of the CLI; the MCP tool has none and sends without a question.
    """
    from functools import partial
    import subprocess
    from ..adapters.identity import load_identity_key
    from . import recipient
    from .account import check_account
    from .allowlist import check_allowed
    from .log import send_directory, send_key, send_lock
    directory = send_directory(config)
    log = SendLog(directory, send_key(load_identity_key(config)))
    return Sender(driver, log, resolve or partial(recipient.resolve_recipient, config),
                  check_allowlist=partial(check_allowed, config),
                  check_account=partial(check_account, config, runner=account_runner or subprocess.run),
                  lock=partial(send_lock, directory), confirm=confirm,
                  check_enabled=partial(check_send_enabled, config.state_dir), abandoned=abandoned,
                  message_conversation=message_conversation or partial(recipient.message_conversation, config))
