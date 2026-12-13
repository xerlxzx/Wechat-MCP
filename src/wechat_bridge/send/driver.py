"""The UI boundary of the send path: what the sender needs from the WeChat window, behind a swappable interface.

Adapted from github.com/ethanyzhang/Wechat-MCP (MIT).
"""
from dataclasses import dataclass
from typing import Protocol


class UiError(Exception):
    """A UI step failed before anything was pressed; `code` is a fixed helper code, never window content."""
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


class PressUncertain(Exception):
    """The Send press may or may not have happened (crash, timeout or unreadable output after dispatch)."""
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class WindowState:
    """What the WeChat window shows now. Text fields are None when the element is not reachable."""
    title: str | None = None            # current chat title
    count_label: str | None = None      # member-count label, present only in group chats
    composer_text: str | None = None    # draft in the input box
    send_enabled: bool | None = None    # whether the Send control is active
    bubbles: tuple[str, ...] = ()       # visible message bubble texts, oldest first
    bubble_count: int | None = None     # visible bubbles with or without a text; None: every bubble is in `bubbles`


class UiDriver(Protocol):
    """Every method returns or raises UiError. Callers verify results by reading `state()`, never by return codes.

    `pid` is the WeChat process the account check approved; every step refuses when another process is running.
    """
    def wechat_pid(self) -> int | None: ...
    def trusted(self) -> bool: ...
    def activate(self, pid: int) -> None: ...
    def open_chat(self, pid: int, name: str, kind: str) -> None: ...
    def state(self, pid: int) -> WindowState: ...
    def set_composer(self, pid: int, name: str, kind: str, text: str, proof: tuple) -> None:
        """Write `text` only if, in the same step, the named chat is open, it shows a bubble equal to one of the
        `proof` texts and the composer is still empty."""
        ...
    def clear_composer(self, pid: int, name: str, kind: str, text: str) -> None:
        """Empty the composer only if, in the same step, the named chat is open and holds exactly `text`."""
        ...
    def click_send(self, pid: int, name: str, kind: str, text: str, proof: tuple) -> None:
        """Re-verify title, kind, a `proof` bubble and composer text in the same step, then press Send once.

        UiError means nothing was pressed; any other exception means the press may have happened.
        """
        ...
