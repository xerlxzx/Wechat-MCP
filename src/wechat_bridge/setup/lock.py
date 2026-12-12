"""Cross-process serialization of setup and recovery in the private state."""
from contextlib import contextmanager
import fcntl
import os
import uuid
from ..core.config import ensure_private_dir, read_private_json
from ..core.errors import BridgeError


@contextmanager
def setup_lock(config):
    """Hold the non-blocking setup flock; a second caller raises setup_busy instead of waiting."""
    ensure_private_dir(config.state_dir)
    fd = os.open(config.state_dir / ".setup.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BridgeError("setup_busy") from None
        yield
    finally:
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)


def check_active_plan(plan, *, allow_same=False):
    """Raise setup_recovery_required if another plan, or any plan unless allow_same, is active."""
    path = plan.config.state_dir / "setup/active.json"
    if path.exists():
        active = read_private_json(path)
        if not allow_same or active.get("plan_id") != plan.plan_id:
            raise BridgeError("setup_recovery_required")


def clear_active_plan(plan):
    """Remove the active marker only if it names this plan."""
    path = plan.config.state_dir / "setup/active.json"
    if path.exists() and read_private_json(path).get("plan_id") == plan.plan_id:
        path.unlink()


def active_plan(state_dir):
    """(True, plan ID) while a setup plan waits for recovery; (False, None) when none does.

    The ID is None when setup/active.json exists but cannot be read or names no valid
    plan; the plan still needs recovery. Never raises.
    """
    path = state_dir / "setup/active.json"
    try:
        if not os.path.lexists(path):
            return False, None
    except (OSError, ValueError):
        return True, None
    try:
        plan_id = read_private_json(path).get("plan_id")
        if isinstance(plan_id, str) and str(uuid.UUID(plan_id)) == plan_id:
            return True, plan_id
    except (BridgeError, OSError, ValueError, AttributeError):
        pass
    return True, None
