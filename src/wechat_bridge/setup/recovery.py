"""Idempotent recovery limited to this setup's owned resources.

The master-secret scrub: Adapted from github.com/ethanyzhang/Wechat-MCP (MIT).
"""
from dataclasses import dataclass, replace
import os
import stat
from ..core.config import read_private_json, reject_symlinks, write_private_json
from ..core.errors import BridgeError
from .prepare import SetupPlan, update_journal
from .lock import setup_lock, check_active_plan, clear_active_plan

@dataclass(frozen=True)
class RecoveryResult:
    """Recovery stage reached and whether the raw-key copies were deleted."""
    status: str
    key_copies_removed: bool = False

# captured.new is the helper's temp file; a killed helper can leave it behind.
KEY_COPIES = ("captured.json", "captured.new", "candidates.json")


def scrub_master_secrets(plan: SetupPlan) -> list:
    """Remove master_secrets from captured.json and delete captured.new; return the removed rows.

    The rows are not validated. If the rewrite fails, captured.json is deleted, because
    it is only a candidate copy. Never raises: recovery calls this first on every path.
    """
    try:
        reject_symlinks(plan.directory, "unsafe_state_path")
        new = plan.directory / "captured.new"
        if new.is_file() and not new.is_symlink():
            new.unlink()
    except (BridgeError, OSError):
        pass
    path = plan.directory / "captured.json"
    try:
        raw = read_private_json(path)
    except (BridgeError, OSError):
        return []
    if "master_secrets" not in raw:
        return []
    rows = raw["master_secrets"]
    try:
        write_private_json(path, {k: v for k, v in raw.items() if k != "master_secrets"})
    except (BridgeError, OSError):
        try:
            path.unlink()
        except OSError:
            pass
    return rows if isinstance(rows, list) else [None]


def _remove_key_copies(plan: SetupPlan) -> bool:
    """Delete the raw-key copies of this plan; True only if all of them are gone.

    Runs on every recovery result, whatever the capture status and whether or not the
    plan reached recovered: keys.json holds every verified key, and an unverified
    candidate opens nothing. A symlink, a non-regular file or a file another user owns
    stays in place. Failure is reported as False, never raised.
    """
    directory_fd = None
    try:
        # Unlink by name relative to a pinned directory fd so a swapped path cannot redirect the delete.
        reject_symlinks(plan.directory, "unsafe_state_path")
        directory_fd = os.open(plan.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        removed = True
        for name in KEY_COPIES:
            try:
                info = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
                removed = False
                continue
            try:
                os.unlink(name, dir_fd=directory_fd)
            except FileNotFoundError:
                pass
            except OSError:
                removed = False
        return removed
    except (BridgeError, OSError):
        return False
    finally:
        if directory_fd is not None:
            os.close(directory_fd)


def recover_setup(plan: SetupPlan, *, backend=None) -> RecoveryResult:
    """Stop owned processes, disable and delete the copy, and restore the original; safe to repeat.

    Runs under the setup lock. A running process that cannot be stopped yields
    manual_restore_required; a copy that cannot be deleted yields copy_cleanup_failed.
    """
    with setup_lock(plan.config):
        check_active_plan(plan, allow_same=True)
        return recover_setup_holding_lock(plan, backend=backend)


def recover_setup_holding_lock(plan: SetupPlan, *, backend=None) -> RecoveryResult:
    """recover_setup for a caller that already holds the setup lock and checked the active plan."""
    # First, before anything that can raise: a killed setup run can leave a secret behind.
    scrub_master_secrets(plan)
    try:
        result = _recovery_steps(plan, backend=backend)
    except BaseException:
        _remove_key_copies(plan)
        raise
    # Every result deletes the key copies, also one that leaves the plan unrecovered.
    return replace(result, key_copies_removed=_remove_key_copies(plan))


def _recovery_steps(plan: SetupPlan, *, backend=None) -> RecoveryResult:
    from .system import SystemBackend
    backend = backend or SystemBackend()
    # The key copies are left to recover_setup_holding_lock, which deletes them after every result.
    journal = read_private_json(plan.directory / "journal.json")
    if journal.get("recovered"):
        clear_active_plan(plan)
        # Also deletes a disabled copy that a plan recovered by an earlier version left behind.
        if not backend.remove_copy(plan):
            return RecoveryResult("copy_cleanup_failed")
        return RecoveryResult("recovered")
    if not backend.stop_owned(plan):
        update_journal(plan, stage="manual_restore_required")
        return RecoveryResult("manual_restore_required")
    backend.disable_copy(plan)
    # The re-signed copy can be debugged and opens the account data, so it never outlives the plan.
    copy_removed = backend.remove_copy(plan)
    if backend.signature(plan.app_path) != plan.original_signature:
        update_journal(plan, stage="original_signature_changed")
        return RecoveryResult("original_signature_changed")
    if plan.restore_original and not backend.is_running(plan.app_path):
        backend.launch_original(plan.app_path)
    if not copy_removed:
        # Not recovered: the active plan stays, so `setup recover` retries the delete.
        update_journal(plan, stage="copy_cleanup_failed")
        return RecoveryResult("copy_cleanup_failed")
    update_journal(plan, stage="recovered", recovered=True)
    clear_active_plan(plan)
    return RecoveryResult("recovered")
