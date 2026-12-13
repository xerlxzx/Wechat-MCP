"""The real UiDriver: a small compiled Swift helper (wechat_ui.swift) that drives WeChat through Accessibility.

Adapted from github.com/ethanyzhang/Wechat-MCP (MIT).

The helper runs as a child of the bridge, so the Accessibility grant belongs to the app that started the bridge.
It is compiled with /usr/bin/xcrun swiftc (absolute path, clean environment) into `<state dir>/send-helper/`, a
0700 folder. The build records the SHA-256 of the binary in a 0600 file. Before every run the binary must be a
regular file owned by this user, not a symlink, not writable by group or others, and match that digest; on any
mismatch it is rebuilt once and checked again. Old builds are removed after a successful build.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import threading

from ..core.config import ensure_private_dir, read_private_json, write_private_json
from ..core.errors import BridgeError
from .driver import PressUncertain, UiError, WindowState
from .sender import UI_REFUSALS

SOURCE = Path(__file__).with_name("wechat_ui.swift")
XCRUN = "/usr/bin/xcrun"
BUILD_DIR = "send-helper"
PREFIX = "wechat-ui-"
BUILD_TIMEOUT = 300
OPEN_TIMEOUT = 120
STEP_TIMEOUT = 20
PRESS_MARK = "wechat_ui: pressing"   # the helper writes this line to stderr right before it presses Send
DIAG = re.compile(r"(?:(?:rows_now|rows_max|steps|at_end|list|front)=(?:\d+|true|false|True|False)(?: |$))+", re.ASCII)


def _clean_env() -> dict:
    """A fixed PATH and no inherited toolchain overrides, so no earlier `swiftc` on PATH can stand in."""
    env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LC_ALL": "C"}
    for name in ("HOME", "TMPDIR"):
        if os.environ.get(name):
            env[name] = os.environ[name]
    return env


def _file_sha256(path: Path) -> str:
    """Digest of a private regular file read through O_NOFOLLOW; raises OSError or BridgeError."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022:
            raise BridgeError("send_helper_untrusted")
        digest = hashlib.sha256()
        while chunk := os.read(fd, 1 << 20):
            digest.update(chunk)
        return digest.hexdigest()
    finally:
        os.close(fd)


class MacDriver:
    def __init__(self, config, *, runner=subprocess.run, source: Path = SOURCE):
        self.config, self.runner, self.source, self._lock = config, runner, source, threading.Lock()

    def prepare(self) -> None:
        """Build the helper now, so that the send that follows does not wait for swiftc."""
        try:
            self._helper()
        except (UiError, BridgeError):
            pass  # Reported again, as a refusal, when a send needs the helper.

    # Build and checks -------------------------------------------------------------------------------------------

    def _paths(self, source_hash: str):
        directory = self.config.state_dir / BUILD_DIR
        tag = PREFIX + source_hash[:16]
        return directory, directory / tag, directory / (tag + ".json"), directory / (tag + ".swift")

    def _verified(self, binary: Path, record: Path, source_hash: str) -> bool:
        """The binary is this user's private regular file and matches the digest recorded at build time."""
        try:
            info = os.lstat(binary)
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o022
                    or not info.st_mode & stat.S_IXUSR):
                return False
            data = read_private_json(record)
            if data.get("version") != 1 or data.get("source_sha256") != source_hash:
                return False
            expected = data.get("binary_sha256")
            return isinstance(expected, str) and _file_sha256(binary) == expected
        except (OSError, BridgeError):
            return False

    def _build(self, directory: Path, binary: Path, record: Path, copy: Path, source: bytes, source_hash: str) -> None:
        """Compile a private copy of the source into a temporary file, then publish binary and record."""
        for path in (binary, record):
            if path.is_symlink() or path.exists():
                path.unlink()
        fd, temp_source = tempfile.mkstemp(dir=directory, prefix=".source-", suffix=".swift")
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(source)
            os.replace(temp_source, copy)
        finally:
            Path(temp_source).unlink(missing_ok=True)
        fd, temp = tempfile.mkstemp(dir=directory, prefix=".build-")
        os.close(fd)
        try:
            result = self.runner([XCRUN, "swiftc", "-O", "-o", temp, str(copy)], capture_output=True,
                                 timeout=BUILD_TIMEOUT, env=_clean_env(), check=False)
            if result.returncode != 0:
                raise UiError("helper_unavailable")
            os.chmod(temp, 0o700)   # swiftc replaces the file, so its mode came from the umask
            binary_hash = _file_sha256(Path(temp))
            os.replace(temp, binary)
        finally:
            Path(temp).unlink(missing_ok=True)
        write_private_json(record, {"version": 1, "source_sha256": source_hash, "binary_sha256": binary_hash})
        keep = {binary.name, record.name, copy.name}
        for stale in directory.glob(PREFIX + "*"):
            if stale.name not in keep:
                stale.unlink(missing_ok=True)

    def _helper(self) -> Path:
        """The checked helper binary, built or rebuilt as needed; raises UiError helper_unavailable or helper_untrusted."""
        with self._lock:
            try:
                source = self.source.read_bytes()
                source_hash = hashlib.sha256(source).hexdigest()
                directory, binary, record, copy = self._paths(source_hash)
                ensure_private_dir(directory)   # 0700, owned by this user, no symlink in the path
                if self._verified(binary, record, source_hash):
                    return binary
                self._build(directory, binary, record, copy, source, source_hash)
            except UiError:
                raise
            except BridgeError as error:
                raise UiError("helper_untrusted" if error.code in ("send_helper_untrusted", "private_permissions",
                                                                   "unsafe_state_path") else "helper_unavailable") from None
            except (OSError, subprocess.SubprocessError):
                raise UiError("helper_unavailable") from None
            if not self._verified(binary, record, source_hash):
                raise UiError("helper_untrusted")
            return binary

    # Helper runs -------------------------------------------------------------------------------------------------

    def _call(self, command: str, request: dict | None = None, *, timeout=STEP_TIMEOUT, pressing=False) -> dict:
        """One helper run. A reply carrying an error code is a UiError (the helper reports errors only before it acts).

        With pressing=True a crash, timeout or unreadable output raises PressUncertain once the helper has written
        PRESS_MARK, since the press may have happened. Without the mark the run ended before the press: UiError.
        """
        helper = self._helper()

        def fail(stderr=None):
            if isinstance(stderr, bytes):
                stderr = stderr.decode("utf-8", "replace")
            pressed = pressing and isinstance(stderr, str) and PRESS_MARK in stderr.splitlines()
            return (PressUncertain if pressed else UiError)("ui_unavailable")
        try:
            result = self.runner([str(helper), command], input=json.dumps(request) if request is not None else "",
                                 capture_output=True, encoding="utf-8", timeout=timeout, env=_clean_env(), check=False)
        except subprocess.TimeoutExpired as error:
            raise fail(error.stderr) from None
        except (OSError, ValueError, TypeError, subprocess.SubprocessError):
            raise fail() from None
        try:
            reply = json.loads(result.stdout)
        except (ValueError, TypeError):
            raise fail(result.stderr) from None
        if not isinstance(reply, dict):
            raise fail(result.stderr)
        if "error" in reply:
            code = reply["error"]
            diag = reply.get("diag")
            if isinstance(diag, str) and DIAG.fullmatch(diag):   # counts and flags only, never names; stderr is the server log
                print("wechat_ui " + str(code)[:40] + ": " + diag, file=sys.stderr, flush=True)
            raise UiError(code if code in UI_REFUSALS else "ui_unavailable")
        return reply

    @staticmethod
    def _request(pid, name="", kind="", text="", proof=()):
        return {"pid": pid, "name": name, "kind": kind, "text": text, "proof": list(proof)}

    def wechat_pid(self) -> int:
        pid = self._call("pid").get("pid")
        if type(pid) is not int or pid <= 0:
            raise UiError("ui_unavailable")
        return pid

    def trusted(self) -> bool:
        return self._call("trusted").get("trusted") is True

    def activate(self, pid: int) -> None:
        self._call("activate", self._request(pid))

    def open_chat(self, pid: int, name: str, kind: str) -> None:
        self._call("open", self._request(pid, name, kind), timeout=OPEN_TIMEOUT)

    def state(self, pid: int) -> WindowState:
        state = self._call("state", self._request(pid)).get("state")
        if not isinstance(state, dict):
            raise UiError("ui_unavailable")

        def text(key):
            value = state.get(key)
            return value if isinstance(value, str) else None
        send = state.get("send_enabled")
        bubbles = tuple(b for b in state["bubbles"] if isinstance(b, str)) if isinstance(state.get("bubbles"), list) else ()
        count = state.get("bubble_count")
        if type(count) is not int or count < len(bubbles):
            bubbles, count = (), None   # without a usable count the window rule cannot be checked: no bubble proves the chat
        return WindowState(title=text("title"), count_label=text("count_label"), composer_text=text("composer_text"),
                           send_enabled=send if isinstance(send, bool) else None, bubbles=bubbles, bubble_count=count)

    def set_composer(self, pid: int, name: str, kind: str, text: str, proof: tuple) -> None:
        self._call("set_composer", self._request(pid, name, kind, text, proof))

    def clear_composer(self, pid: int, name: str, kind: str, text: str) -> None:
        self._call("clear_composer", self._request(pid, name, kind, text))

    def click_send(self, pid: int, name: str, kind: str, text: str, proof: tuple) -> None:
        self._call("click_send", self._request(pid, name, kind, text, proof), pressing=True)
