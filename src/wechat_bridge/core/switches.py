"""Switches that only a person at a terminal turns on: the typed confirmation and the send switch.

`wechat-bridge enable-send` writes SEND_STATE_FILE after the person types SEND_PHRASE in a terminal.
`serve --enable-send` registers send_message only while that file says on, so a process that starts
`serve` on a pipe with the flag alone gets no send tool. `ui-automation on` asks for its own phrase
through the same typed_confirmation.

This module imports nothing from the send package: a default server reads the switch without loading it.
The switch is not a security boundary against a process that runs as the same macOS user; such a process
can write the file or drive a terminal. It stops a start of `serve --enable-send` from a pipe and an
accidental turn-on.
"""
import sys
from pathlib import Path

from .clock import now_utc
from .config import read_private_json, write_private_json
from .errors import BridgeError

SEND_STATE_FILE = "send-enabled.json"
SEND_PHRASE = "I allow agents to send WeChat messages from this account"
SEND_RISKS = (
    "While this switch is on, `serve --enable-send` lists the send_message tool. Without the switch the flag "
    "does nothing.",
    "send_message sends real text messages from your WeChat account. Recipients see them as written by you.",
    "An agent decides when to call it. Text in your messages, Moments or files can try to steer the agent.",
    "Without a send allowlist in config.json, any chat can receive a message. Your MCP client may ask before "
    "each call; check that it does.",
    "The WeChat terms of use forbid unauthorized third-party tools. Tencent may limit, log out or ban the account.",
    "Turn the switch off at any time with `wechat-bridge disable-send`. A running server then refuses each send.",
)


def typed_confirmation(title: str, risks, phrase: str, *, terminal_code: str, cancelled_code: str,
                       stdin=None, stderr=None) -> None:
    """Show the risks on a terminal and return only when the person types phrase exactly.

    The prompt goes to stderr, so stdout stays one JSON result. Raises terminal_code when stdin or stderr is
    not a terminal (nothing is shown), and cancelled_code for any other line. There is no flag that skips it.
    """
    stdin = sys.stdin if stdin is None else stdin
    stderr = sys.stderr if stderr is None else stderr
    try:
        terminal = stdin.isatty() and stderr.isatty()
    except (AttributeError, OSError, ValueError):
        terminal = False
    if not terminal:
        raise BridgeError(terminal_code)
    lines = [title, ""] + [f"{number}. {risk}" for number, risk in enumerate(risks, 1)]
    lines += ["", "To turn it on, type this phrase exactly and press Return:", f"    {phrase}", "> "]
    stderr.write("\n".join(lines))
    stderr.flush()
    try:
        answer = stdin.readline(1024)
    except (OSError, KeyboardInterrupt, UnicodeDecodeError):
        raise BridgeError(cancelled_code) from None
    if answer.rstrip("\r\n") != phrase:
        raise BridgeError(cancelled_code)


def send_switch_on(state_dir: Path | None) -> bool:
    """True only after `enable-send` ran in a terminal; a missing, unreadable or symlinked file means off."""
    if state_dir is None:
        return False
    try:
        state = read_private_json(Path(state_dir) / SEND_STATE_FILE)
    except BridgeError:
        return False
    return state.get("version") == 1 and state.get("enabled") is True


def enable_send(state_dir: Path, *, stdin=None, stderr=None) -> dict:
    """Turn the send switch on after the typed phrase; raises send_enable_requires_terminal or send_enable_cancelled."""
    typed_confirmation("Allow the send_message tool of `serve --enable-send`.", SEND_RISKS, SEND_PHRASE,
                       terminal_code="send_enable_requires_terminal", cancelled_code="send_enable_cancelled",
                       stdin=stdin, stderr=stderr)
    write_private_json(Path(state_dir) / SEND_STATE_FILE, {"version": 1, "enabled": True, "enabled_at": now_utc()})
    return {"send_switch": {"turned_on": send_switch_on(state_dir)}}


def disable_send(state_dir: Path) -> dict:
    """Turn the send switch off; needs no confirmation."""
    write_private_json(Path(state_dir) / SEND_STATE_FILE, {"version": 1, "enabled": False})
    return {"send_switch": {"turned_on": send_switch_on(state_dir)}}
