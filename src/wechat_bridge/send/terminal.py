"""Confirmation by a person at the controlling terminal, for the CLI send commands.

The message text arrives on stdin, so the recipient name and the answer are read from /dev/tty instead. The name
is never an argument, so it does not show in the process list or the shell history. There is no flag that skips it:
without a controlling terminal the command refuses with send_confirmation_unavailable. A program that drives a
terminal can still type the answer; docs/mcp.md says so.
"""
import os
import unicodedata

from ..core.errors import BridgeError

TTY = "/dev/tty"
MAX_ANSWER_BYTES = 64
MAX_NAME_BYTES = 256 * 4   # the MCP tool's 256-character recipient_name limit, in UTF-8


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

    def _prompt(self, prompt: str, limit: int) -> bytes:
        """Write the prompt, then read one line of at most `limit` bytes (more when the line runs on)."""
        try:
            view = memoryview(prompt.encode("utf-8"))
            while view:
                view = view[os.write(self.fd, view):]
            answer = b""
            while not answer.endswith(b"\n") and len(answer) <= limit:
                chunk = os.read(self.fd, 1)
                if not chunk:
                    break
                answer += chunk
        except OSError:
            raise BridgeError("send_confirmation_unavailable") from None
        return answer

    def ask(self, lines: list[str], word: str) -> bool:
        """Show the lines, then read one answer; True only when the answer is exactly `word`."""
        answer = self._prompt("\n".join(lines) + f"\nType {word} and press Return to continue. Anything else cancels: ",
                              MAX_ANSWER_BYTES)
        return answer.decode("utf-8", "replace").strip() == word

    def ask_recipient(self) -> str:
        """The recipient name the person types: strict UTF-8, only the line ending removed (no trimming, so a stray
        space makes the name differ). A name over MAX_NAME_BYTES or not UTF-8 raises refused_recipient_mismatch."""
        answer = self._prompt("\nType the chat's full display name and press Return: ", MAX_NAME_BYTES)
        if answer.endswith(b"\n"):
            answer = answer[:-1].removesuffix(b"\r")
        elif len(answer) > MAX_NAME_BYTES:
            raise BridgeError("refused_recipient_mismatch")
        try:
            return answer.decode("utf-8")
        except UnicodeDecodeError:
            raise BridgeError("refused_recipient_mismatch") from None

    def confirm_send(self, name: str, kind: str, text: str) -> bool:
        return self.ask(["", "About to send one WeChat message from this Mac.",
                         f"Recipient: {printable(name)} ({'group chat' if kind == 'group' else 'direct chat'})",
                         f"Text, {len(text)} characters:", "-----", printable(text, keep_newlines=True), "-----"], "send")

    def confirm_unblock(self, conversation_id: str, name: str | None) -> bool:
        label = printable(name) if name else "name unavailable"
        return self.ask(["", f"Allow sends again to {label} ({conversation_id}).",
                         "The last send to this chat may or may not have gone out. Check the chat in WeChat first."],
                        "unblock")
