"""Confirmation by a person at the controlling terminal, for the CLI send commands.

The message text arrives on stdin, so the answer is read from /dev/tty instead. There is no flag that skips it:
without a controlling terminal the command refuses with send_confirmation_unavailable. A program that drives a
terminal can still type the answer; docs/mcp.md says so.
"""
import os
import unicodedata

from ..core.errors import BridgeError

TTY = "/dev/tty"
MAX_ANSWER_BYTES = 64


def printable(value: str, *, keep_newlines: bool = False) -> str:
    """Escape control and format characters, so a name or text cannot rewrite the terminal or hide characters."""
    out = []
    for c in value:
        if keep_newlines and c == "\n":
            out.append(c)
        elif unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp"):
            out.append(f"\\u{{{ord(c):04x}}}")
        else:
            out.append(c)
    return "".join(out)


class Terminal:
    """One open controlling terminal; raises send_confirmation_unavailable when there is none."""
    def __init__(self, path: str | None = None):
        self.fd = None
        try:
            self.fd = os.open(path or TTY, os.O_RDWR | os.O_NOCTTY)
        except OSError:
            raise BridgeError("send_confirmation_unavailable") from None
        if not os.isatty(self.fd):
            self.close()
            raise BridgeError("send_confirmation_unavailable")

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def ask(self, lines: list[str], word: str) -> bool:
        """Show the lines, then read one answer; True only when the answer is exactly `word`."""
        data = ("\n".join(lines) + f"\nType {word} and press Return to continue. Anything else cancels: ").encode("utf-8")
        try:
            view = memoryview(data)
            while view:
                view = view[os.write(self.fd, view):]
            answer = b""
            while not answer.endswith(b"\n") and len(answer) <= MAX_ANSWER_BYTES:
                chunk = os.read(self.fd, 1)
                if not chunk:
                    break
                answer += chunk
        except OSError:
            raise BridgeError("send_confirmation_unavailable") from None
        return answer.decode("utf-8", "replace").strip() == word

    def confirm_send(self, name: str, kind: str, text: str) -> bool:
        return self.ask(["", "About to send one WeChat message from this Mac.",
                         f"Recipient: {printable(name)} ({'group chat' if kind == 'group' else 'direct chat'})",
                         f"Text, {len(text)} characters:", "-----", printable(text, keep_newlines=True), "-----"], "send")

    def confirm_unblock(self, conversation_id: str, name: str | None) -> bool:
        label = printable(name) if name else "name unavailable"
        return self.ask(["", f"Allow sends again to {label} ({conversation_id}).",
                         "The last send to this chat may or may not have gone out. Check the chat in WeChat first."],
                        "unblock")
