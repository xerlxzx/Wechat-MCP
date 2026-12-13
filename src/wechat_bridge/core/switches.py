"""Switches a person sets at a terminal: the typed confirmation and the send switch.

Sending is on by default, and a send asks nobody: the recipient checks of send/sender.py and the optional
allowlist are what stand between a caller and a message. The switch is the read-only choice.
`wechat-bridge disable-send` writes SEND_STATE_FILE with enabled false; `serve` then registers no send_message
tool, a running server refuses each send, and the `send-message` command refuses too. `wechat-bridge enable-send`
turns sending on again after the person types SEND_PHRASE in a terminal. `ui-automation on` asks for its own
phrase through the same typed_confirmation.

The file has three states. No file: the person never chose, so the default (on) applies. A valid file: its
`enabled` value. Any other file (unreadable, malformed, a symlink, wrong permissions): off, because the choice
cannot be read.

This module imports nothing from the send package: a read-only server reads the switch without loading it.
The switch is not a security boundary against a process that runs as the same macOS user; such a process
can write or remove the file.
"""
import os
import stat
import sys
from pathlib import Path

from .clock import now_utc
from .config import read_private_json, write_private_json
from .errors import BridgeError

SEND_STATE_FILE = "send-enabled.json"
SEND_PHRASE = "I allow agents to send WeChat messages from this account"
SEND_RISKS = (
    "While sending is on, `serve` lists the send_message tool, unless it runs with --read-only.",
    "send_message sends real text messages from your WeChat account. Recipients see them as written by you.",
    "An agent decides when to call it. Text in your messages, Moments or files can try to steer the agent.",
    "Nobody is asked before a send. The bridge checks that the chat exists, that its name matches and that no other "
    "chat has that name. It cannot know which chat you meant: an agent that picks another real chat sends there.",
    "Without a send allowlist in config.json, an agent can send to any chat.",
    "The WeChat terms of use forbid unauthorized third-party tools. Tencent may limit, log out or ban the account.",
    "Turn sending off at any time with `wechat-bridge disable-send`. A running server then refuses each send.",
)
SEND_STATES = ("default", "turned_on", "turned_off", "unreadable")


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


def send_state(state_dir: Path | None) -> str:
    """One of SEND_STATES. "default": no switch file, the person never chose. "turned_on" and "turned_off": a
    valid file. "unreadable": no state folder to look in, or a file that cannot be read as the switch."""
    if state_dir is None:
        return "unreadable"
    path = Path(state_dir) / SEND_STATE_FILE
    try:
        info = os.lstat(path)   # lstat: a dangling link is a file here, and a folder that cannot be searched is an error
    except FileNotFoundError:
        return "default"
    except OSError:
        return "unreadable"
    if not stat.S_ISREG(info.st_mode):
        return "unreadable"   # a link, a folder or a pipe; a pipe would also block the read
    try:
        state = read_private_json(path)
    except (BridgeError, OSError):
        return "unreadable"
    if state.get("version") != 1 or type(state.get("enabled")) is not bool:
        return "unreadable"
    return "turned_on" if state["enabled"] else "turned_off"


def send_allowed(state_dir: Path | None) -> bool:
    """Sending is on: the default, or turned on again with `enable-send`. Off after `disable-send`, and off when
    the switch file cannot be read (fail closed)."""
    return send_state(state_dir) in ("default", "turned_on")


def send_switch_on(state_dir: Path | None) -> bool:
    """True only after `enable-send` ran in a terminal; a missing, unreadable or symlinked file is not "turned on"."""
    return send_state(state_dir) == "turned_on"


def enable_send(state_dir: Path, *, stdin=None, stderr=None) -> dict:
    """Turn the send switch on after the typed phrase; raises send_enable_requires_terminal or send_enable_cancelled."""
    typed_confirmation("Turn sending on again: the send_message tool of `serve` and the send-message command.",
                       SEND_RISKS, SEND_PHRASE,
                       terminal_code="send_enable_requires_terminal", cancelled_code="send_enable_cancelled",
                       stdin=stdin, stderr=stderr)
    write_private_json(Path(state_dir) / SEND_STATE_FILE, {"version": 1, "enabled": True, "enabled_at": now_utc()})
    return {"send_switch": {"turned_on": send_switch_on(state_dir)}}


def disable_send(state_dir: Path) -> dict:
    """Turn sending off (read-only mode) until `enable-send`; needs no confirmation."""
    write_private_json(Path(state_dir) / SEND_STATE_FILE, {"version": 1, "enabled": False})
    return {"send_switch": {"turned_on": send_switch_on(state_dir)}}
