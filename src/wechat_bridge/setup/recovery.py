"""Idempotent recovery limited to this setup's owned resources.

The master-secret scrub: Adapted from github.com/ethanyzhang/Wechat-MCP (MIT).
"""
from dataclasses import dataclass
import os
import shutil
import stat
from ..core.config import read_private_json, reject_symlinks, write_private_json
from ..core.errors import BridgeError
from .prepare import SetupPlan, update_journal
from .lock import setup_lock, check_active_plan, clear_active_plan

@dataclass(frozen=True)
class RecoveryResult:
    """Recovery stage reached, whether the raw-key copies are gone and whether the app copy is gone."""
    status: str
    key_copies_removed: bool = False
    app_copy_removed: bool = False

# captured.new is the helper's temp file; a killed helper can leave it behind.
KEY_COPIES = ("captured.json", "captured.new", "candidates.json")
DISABLED_COPY = "WeChat.disabled"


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


def _open_plan_directory(plan: SetupPlan) -> int:
    """A directory fd pinned to the plan directory, so a swapped path cannot redirect a delete."""
    reject_symlinks(plan.directory, "unsafe_state_path")
    return os.open(plan.directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)


def _remove_key_copies(plan: SetupPlan) -> bool:
    """Delete the raw-key copies of this plan; True only if all of them are gone.

    Runs on every recovery result, whatever the capture status: keys.json holds every
    verified key, and an unverified candidate opens nothing. A symlink, a non-regular
    file or a file another user owns stays in place. Failure returns False, never raises.
    """
    directory_fd = None
    try:
        directory_fd = _open_plan_directory(plan)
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


def _remove_disabled_copy(plan: SetupPlan) -> bool:
    """Delete WeChat.disabled of a recovered plan; True only if it is gone.

    The disabled copy is an ad-hoc-signed WeChat that a debugger can launch, so it does
    not stay. A symlink, a non-directory or a directory another user owns stays in
    place. Failure returns False, never raises.
    """
    directory_fd = None
    try:
        directory_fd = _open_plan_directory(plan)
        try:
            info = os.stat(DISABLED_COPY, dir_fd=directory_fd, follow_symlinks=False)
        except FileNotFoundError:
            return True
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            return False
        # rmtree with dir_fd never follows a symlink inside the tree (avoids_symlink_attacks).
        if not shutil.rmtree.avoids_symlink_attacks:
            return False
        shutil.rmtree(DISABLED_COPY, dir_fd=directory_fd)
        return True
    except (BridgeError, OSError):
        return False
    finally:
        if directory_fd is not None:
            os.close(directory_fd)


def _finish(plan: SetupPlan, status: str) -> RecoveryResult:
    """Every recovery result deletes the key copies; only a recovered plan deletes the app copy."""
    app_copy_removed = _remove_disabled_copy(plan) if status == "recovered" else False
    return RecoveryResult(status, _remove_key_copies(plan), app_copy_removed)


def recover_setup(plan: SetupPlan, *, backend=None) -> RecoveryResult:
    """Stop owned processes, disable and delete the copy and restore the original; safe to repeat.

    Runs under the setup lock. A running process that cannot be stopped yields manual_restore_required.
    """
    with setup_lock(plan.config):
        check_active_plan(plan, allow_same=True)
        return _recover_setup(plan, backend=backend)


def _recover_setup(plan: SetupPlan, *, backend=None) -> RecoveryResult:
    from .system import SystemBackend
    # First, before anything that can raise: a killed setup run can leave a secret behind.
    scrub_master_secrets(plan)
    backend = backend or SystemBackend()
    journal = read_private_json(plan.directory / "journal.json")
    if journal.get("recovered"):
        clear_active_plan(plan)
        return _finish(plan, "recovered")
    if not backend.stop_owned(plan):
        update_journal(plan, stage="manual_restore_required")
        return _finish(plan, "manual_restore_required")
    backend.disable_copy(plan)
    if backend.signature(plan.app_path) != plan.original_signature:
        update_journal(plan, stage="original_signature_changed")
        return _finish(plan, "original_signature_changed")
    if plan.restore_original and not backend.is_running(plan.app_path):
        backend.launch_original(plan.app_path)
    update_journal(plan, stage="recovered", recovered=True)
    clear_active_plan(plan)
    return _finish(plan, "recovered")
