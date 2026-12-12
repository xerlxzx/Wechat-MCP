"""Send log, throttle, conversation blocks and the send lock, all in `<state dir>/send/`.

The log holds keyed digests, never message text. Adapted from github.com/ethanyzhang/Wechat-MCP (MIT).

A conversation is blocked from just before the press until the outcome is known. A `sent` result or a refusal
before the press lifts the block; `unconfirmed`, a crash or a lost result keeps it. Only `unblock` lifts a kept
block, and only the `send-unblock` command, after a person confirms on a terminal, calls it.
"""
from contextlib import contextmanager
import fcntl
import hashlib
import hmac
import json
import os
from pathlib import Path
import time

from ..core.config import check_private_fd, ensure_private_dir, read_private_json, write_private_json
from ..core.errors import BridgeError

MIN_INTERVAL_SECONDS = 3
MAX_PER_HOUR = 30
DUPLICATE_SECONDS = 600
LOCK_WAIT_SECONDS = 30
# One event per 3 s at most, so an hour holds at most ~1200 events of <300 bytes (~360 KB): this window always
# covers the whole hour the hourly cap looks at, however many refusals are logged.
TAIL_BYTES = 4 * 1024 * 1024
SUBDIR = "send"
LOG_NAME = "send-log.jsonl"
BLOCKS_NAME = "blocked.json"
LOCK_NAME = "send.lock"
BLOCK_STATES = ("pending", "unconfirmed")


def send_directory(config) -> Path:
    """The private send folder inside the state directory."""
    return config.state_dir / SUBDIR


def send_key(identity_key: bytes) -> bytes:
    """A subkey for text digests, so the identity key itself never keys a second purpose."""
    return hmac.new(identity_key, b"send-log-v1", hashlib.sha256).digest()


def digest(key: bytes, text: str) -> str:
    return hmac.new(key, text.encode("utf-8"), hashlib.sha256).hexdigest()


@contextmanager
def send_lock(directory: Path, *, wait=LOCK_WAIT_SECONDS, sleep=time.sleep, clock=time.monotonic):
    """Exclusive lock for one state directory; raises refused_busy when another send holds it past `wait` seconds."""
    ensure_private_dir(directory)
    try:
        fd = os.open(directory / LOCK_NAME, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    except OSError:
        raise BridgeError("send_log_unavailable") from None
    try:
        end = clock() + wait
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if clock() >= end:
                    raise BridgeError("refused_busy") from None
                sleep(0.2)
        try:
            yield
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


class SendLog:
    def __init__(self, directory: Path, key: bytes, clock=time.time):
        self.directory, self.path, self.key, self.clock = directory, directory / LOG_NAME, key, clock
        self.blocks_path = directory / BLOCKS_NAME

    def _tail(self) -> list[dict]:
        try:
            fd = os.open(self.path, os.O_RDONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            return []
        except OSError:
            raise BridgeError("send_log_unavailable") from None
        try:
            check_private_fd(fd)
            size = os.fstat(fd).st_size
            os.lseek(fd, max(0, size - TAIL_BYTES), os.SEEK_SET)
            data = os.read(fd, TAIL_BYTES)
        except (OSError, BridgeError):
            raise BridgeError("send_log_unavailable") from None   # an unreadable log is not "no history": refuse
        finally:
            os.close(fd)
        lines = data.decode("utf-8", "replace").splitlines()
        if size > TAIL_BYTES:
            lines = lines[1:]   # the first line of a tail window may be cut
        rows = []
        for line in lines:
            if not line:
                continue
            try:
                row = json.loads(line)
            except ValueError:
                row = None
            # Damaged history cannot be trusted to hide a recent attempt: refuse rather than skip it.
            if not isinstance(row, dict) or (row.get("event") in ("attempt", "refused") and not (
                    isinstance(row.get("time"), (int, float)) and isinstance(row.get("conversation_id"), str)
                    and (row["event"] == "refused" or isinstance(row.get("text_hmac"), str)))):
                raise BridgeError("send_log_unavailable")
            rows.append(row)
        return rows

    def blocks(self) -> dict:
        """Blocked conversation IDs and their state; raises send_log_unavailable for a damaged file."""
        if not self.blocks_path.exists() and not self.blocks_path.is_symlink():
            return {}
        try:
            data = read_private_json(self.blocks_path)
        except BridgeError:
            raise BridgeError("send_log_unavailable") from None
        value = data.get("conversations")
        if data.get("version") != 1 or not isinstance(value, dict) or not all(
                isinstance(k, str) and isinstance(v, dict) and v.get("state") in BLOCK_STATES for k, v in value.items()):
            raise BridgeError("send_log_unavailable")
        return value

    def _write_blocks(self, value: dict) -> None:
        try:
            write_private_json(self.blocks_path, {"version": 1, "conversations": value})
        except BridgeError:
            raise BridgeError("send_log_unavailable") from None

    def block(self, conversation_id: str, state: str) -> None:
        """Durably block the conversation; raises send_log_unavailable (the caller then does not press)."""
        if state not in BLOCK_STATES:
            raise ValueError("unknown block state")
        current = self.blocks()
        current[conversation_id] = {"state": state, "time": self.clock()}
        self._write_blocks(current)

    def unblock(self, conversation_id: str) -> bool:
        """Lift a block; returns whether one existed."""
        current = self.blocks()
        if conversation_id not in current:
            return False
        del current[conversation_id]
        self._write_blocks(current)
        return True

    def check_allowed(self, conversation_id: str, text: str) -> None:
        """Raise refused_conversation_blocked, throttled or duplicate_send.

        Attempts count, resolved or not, so an unknown outcome cannot be retried around; an attempt whose
        result says nothing was pressed (refused_*) no longer counts toward the duplicate window; its "refused" record
        still counts toward the hourly cap, as does every other "refused" record.
        """
        if conversation_id in self.blocks():
            raise BridgeError("refused_conversation_blocked")
        now = self.clock()
        rows = self._tail()
        marker = digest(self.key, text)
        events = [r for r in rows if r.get("event") in ("attempt", "refused")]
        if events and now - events[-1]["time"] < MIN_INTERVAL_SECONDS:
            raise BridgeError("throttled")
        # A result closes the latest attempt with the same key; a refused one means nothing was pressed.
        latest, attempts = {}, []
        for r in rows:
            key = (r.get("conversation_id"), r.get("text_hmac"))
            if r.get("event") == "attempt":
                latest[key] = r
                attempts.append(r)
            elif r.get("event") == "result" and str(r.get("state", "")).startswith("refused") and key in latest:
                attempts.remove(latest.pop(key))
        # A refusal after WeChat was brought to the front counts too: it moved the mouse and could mark a chat read.
        refusals = [r for r in rows if r.get("event") == "refused"]
        if sum(1 for r in attempts + refusals if now - r["time"] < 3600) >= MAX_PER_HOUR:
            raise BridgeError("throttled")
        if any(r["conversation_id"] == conversation_id and r["text_hmac"] == marker and now - r["time"] < DUPLICATE_SECONDS
               for r in attempts):
            raise BridgeError("duplicate_send")

    def _append(self, record: dict) -> None:
        ensure_private_dir(self.directory)
        created = not self.path.exists()
        fd = os.open(self.path, os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
        try:
            check_private_fd(fd)
            data = (json.dumps(record, sort_keys=True) + "\n").encode("utf-8")
            size = os.fstat(fd).st_size
            if size and os.pread(fd, 1, size - 1) != b"\n":
                data = b"\n" + data   # never glue a record onto an unfinished line from an earlier crash
            view = memoryview(data)
            while view:   # os.write may be short; the record is complete or the send does not happen
                view = view[os.write(fd, view):]
            os.fsync(fd)
        finally:
            os.close(fd)
        if created:
            directory_fd = os.open(self.directory, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)

    def _durable(self, record: dict) -> None:
        try:
            self._append(record)
        except (OSError, BridgeError):
            raise BridgeError("send_log_unavailable") from None

    def attempt(self, conversation_id: str, text: str) -> None:
        """Durable record written before the Send control is used; raises send_log_unavailable (nothing is sent)."""
        self._durable({"event": "attempt", "time": self.clock(), "conversation_id": conversation_id,
                       "text_hmac": digest(self.key, text), "text_length": len(text)})

    def refused(self, conversation_id: str) -> None:
        """A refusal after the chat was opened still touched WeChat (it marks the chat read); counts toward the interval."""
        self._durable({"event": "refused", "time": self.clock(), "conversation_id": conversation_id})

    def unblocked(self, conversation_id: str) -> None:
        self._durable({"event": "unblock", "time": self.clock(), "conversation_id": conversation_id})

    def result(self, conversation_id: str, text: str, state: str) -> None:
        try:
            self._append({"event": "result", "time": self.clock(), "conversation_id": conversation_id,
                          "text_hmac": digest(self.key, text), "state": state})
        except (OSError, BridgeError):
            pass  # The attempt record and the block already exist; the reply still reports the state.
