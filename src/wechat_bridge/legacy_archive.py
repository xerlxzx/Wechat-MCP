"""Removal of the plaintext archive copy that v0.2.0 and earlier wrote to the state directory.

`wechat-bridge archive-remove` is the only code path that deletes it. It needs a person at a terminal who
types "delete", and it refuses while a v0.2.0 process still holds an archive lock. It deletes a fixed list of
file names and nothing else: keys, identity, inventory, config and every other state file stay.
"""
from contextlib import contextmanager, ExitStack
import errno
import fcntl
import os
from pathlib import Path
import sys

from .core.config import reject_symlinks
from .core.errors import BridgeError

# Every file the archive code of v0.1.x and v0.2.0 created. The search index was a table inside
# archive.sqlite3, so it has no file of its own. SQLite adds -wal and -shm (WAL mode) and, before the
# switch to WAL, a short-lived -journal.
ARCHIVE_FILES = ("archive.sqlite3", "archive.sqlite3-wal", "archive.sqlite3-shm", "archive.sqlite3-journal")
# The import and watcher locks; a v0.2.0 process that holds either can write the archive again.
LOCK_FILES = (".archive-import.lock", ".archive-watcher.lock")
CONFIRMATION = "delete"
PROMPT = (
    "This deletes the archive copy of your WeChat history that wechat-bridge v0.2.0 or earlier wrote:\n"
    "{names}\n"
    "The archive can hold messages that WeChat no longer has. After removal they are gone. Keep it to keep that history.\n"
    "Keys, identity.json, inventory.json and config.json stay. Message, contact and attachment IDs do not change.\n"
    "Backups (Time Machine, APFS snapshots) can still hold copies.\n"
    f"Type {CONFIRMATION} to delete these files: ")


def present(state_dir: Path) -> list[str]:
    """Names from ARCHIVE_FILES and LOCK_FILES that exist in state_dir (a link counts; it is never followed)."""
    found = []
    for name in ARCHIVE_FILES + LOCK_FILES:
        try:
            os.lstat(state_dir / name)
        except FileNotFoundError:
            continue
        found.append(name)
    return found


@contextmanager
def _archive_locks(state_dir: Path):
    """Hold both v0.2.0 archive locks for the block; raises archive_in_use when a process holds one.

    The files are never created here; a missing lock file means no process holds that lock.
    """
    with ExitStack() as stack:
        for name in LOCK_FILES:
            try:
                fd = os.open(state_dir / name, os.O_RDWR | os.O_NOFOLLOW)
            except FileNotFoundError:
                continue
            except OSError as error:
                raise BridgeError("unsafe_state_path" if error.errno == errno.ELOOP else "state_unreadable") from None
            stack.callback(os.close, fd)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise BridgeError("archive_in_use") from None
            stack.callback(fcntl.flock, fd, fcntl.LOCK_UN)
        yield


def _confirmed(names, stdin, stderr) -> bool:
    """The person types CONFIRMATION on the terminal; the prompt goes to stderr so stdout stays one JSON result."""
    stderr.write(PROMPT.format(names="\n".join("  " + name for name in names)))
    stderr.flush()
    try:
        typed = stdin.readline(64)
    except (OSError, UnicodeDecodeError):
        return False
    return typed.strip() == CONFIRMATION


def remove_legacy_archive(state_dir: Path, *, stdin=None, stderr=None) -> dict:
    """Delete the v0.2.0 archive files after a typed confirmation; returns the removed file names.

    Raises confirmation_required without a terminal, archive_in_use while a v0.2.0 lock is held and
    unsafe_state_path for a linked state directory. Any answer other than CONFIRMATION changes nothing.
    """
    stdin, stderr = stdin or sys.stdin, stderr or sys.stderr
    reject_symlinks(state_dir, "unsafe_state_path")
    names = present(state_dir)
    if not names:
        return {"status": "nothing_to_remove", "removed": []}
    if not (stdin.isatty() and stderr.isatty()):
        raise BridgeError("confirmation_required")
    with _archive_locks(state_dir):
        if not _confirmed(names, stdin, stderr):
            return {"status": "not_removed", "removed": []}
        removed, failed = [], []
        # Open the directory once and unlink through it, so a path swap after the check cannot redirect the unlink.
        try:
            dir_fd = os.open(state_dir, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError as error:
            raise BridgeError("unsafe_state_path" if error.errno in (errno.ELOOP, errno.ENOTDIR) else "state_unreadable") from None
        try:
            # The lock files go last, while their locks are still held.
            for name in [n for n in ARCHIVE_FILES if n in names] + [n for n in LOCK_FILES if n in names]:
                try:
                    os.unlink(name, dir_fd=dir_fd)
                except FileNotFoundError:
                    continue
                except OSError:
                    failed.append(name)
                    continue
                removed.append(name)
        finally:
            os.close(dir_fd)
    if failed:
        return {"status": "partly_removed", "removed": removed, "not_removed": failed}
    return {"status": "removed", "removed": removed}
