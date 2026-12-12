"""Explicit setup orchestration; keys are authenticated before publication.

The master-secret handling: Adapted from github.com/ethanyzhang/Wechat-MCP (MIT).
"""
from dataclasses import dataclass
import signal
import threading
import time

from ..core.config import read_private_json, write_private_json
from ..core.errors import BridgeError
from ..source.discovery import discover
from ..source.keys import (SECRET_MAX_BYTES, KeyEntry, KeyManifest, confirm_master_secret,
                           publish_verified_manifest, save_master_secret, verify_keys)
from .prepare import SetupPlan, fingerprint, require_validated_build, update_journal
from .recovery import recover_setup_holding_lock, scrub_master_secrets
from .lock import setup_lock, check_active_plan

@dataclass(frozen=True)
class CaptureResult:
    """Capture outcome code and what recovery did afterwards."""
    status: str
    recovery_status: str = "not_needed"
    key_copies_removed: bool = False


class SetupInterrupted(KeyboardInterrupt):
    """SIGTERM, SIGHUP or SIGINT during setup run; it takes the same path as Ctrl-C, to recovery."""


class SignalGuard:
    """Turns the first SIGTERM, SIGHUP or SIGINT of a setup run into SetupInterrupted.

    A closed terminal (SIGHUP) or a stopped parent process (SIGTERM) would otherwise end the
    process before recovery, and leave the raw-key copy, the re-signed app copy and the
    active marker. Later signals are ignored, so they cannot stop recovery halfway. In
    defer mode a signal is kept and raised by arm(); in hold mode it is only kept.
    A signal the caller ignores (nohup) stays ignored. The previous handlers come back
    on exit. Only the main thread can install handlers; elsewhere this does nothing.
    """
    SIGNALS = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT)

    def __init__(self):
        self.mode, self.received, self._previous = "raise", False, {}

    def __enter__(self):
        if threading.current_thread() is threading.main_thread():
            for number in self.SIGNALS:
                previous = signal.getsignal(number)
                if previous is signal.SIG_IGN:
                    continue
                self._previous[number] = previous
                signal.signal(number, self._handle)
        return self

    def __exit__(self, *exc):
        for number, previous in self._previous.items():
            signal.signal(number, signal.SIG_DFL if previous is None else previous)
        self._previous.clear()
        return False

    def _handle(self, number, frame):
        if self.received:
            return
        self.received = True
        if self.mode == "raise":
            raise SetupInterrupted()

    def defer(self):
        """Keep a signal without raising, for a step that must not be cut in two."""
        self.mode = "defer"

    def arm(self):
        """Raise from now on; a signal kept since defer() raises at once."""
        self.mode = "raise"
        if self.received:
            raise SetupInterrupted()

    def hold(self):
        """Never raise again: recovery runs to its end."""
        self.mode = "hold"


def run_capture(plan: SetupPlan, *, backend=None, unvalidated_build: str | None = None) -> CaptureResult:
    """Capture and verify keys from a signed copy, then always run recovery, under the setup lock.

    unvalidated_build must repeat the override the plan was prepared with (None
    for none). Raises setup_busy, setup_recovery_required, setup_plan_stale,
    client_exit_required, source_version_unavailable, setup_build_unvalidated or
    unvalidated_build_mismatch. Other failures return as a status code. SIGTERM,
    SIGHUP and SIGINT after the active marker give status cancelled after recovery.
    """
    if unvalidated_build != plan.unvalidated_build:
        raise BridgeError("unvalidated_build_mismatch")
    with SignalGuard() as guard, setup_lock(plan.config):
        check_active_plan(plan)
        return _run_capture(plan, backend=backend, guard=guard)


def _run_capture(plan: SetupPlan, *, backend=None, guard: SignalGuard | None = None) -> CaptureResult:
    from .system import SystemBackend
    backend = backend or SystemBackend()
    guard = guard or SignalGuard()  # Not entered: no handlers, the mode calls only set flags.
    inventory = discover(plan.config)
    journal = read_private_json(plan.directory / "journal.json")
    if (time.time() > plan.expires_at or backend.signature(plan.app_path) != plan.original_signature
            or fingerprint(inventory) != plan.source_fingerprint or journal["stage"] != "prepared"):
        raise BridgeError("setup_plan_stale")
    if backend.is_running(plan.app_path):
        raise BridgeError("client_exit_required")
    # Checked before the active marker, so a refusal leaves nothing to recover.
    require_validated_build(plan.app_path, plan.unvalidated_build)
    # The active marker blocks other plans until recovery clears it. A signal while it is
    # written is kept, then raised inside the try, so recovery always follows the marker.
    status = "capture_failed"
    guard.defer()
    try:
        write_private_json(plan.config.state_dir / "setup/active.json", {"plan_id": plan.plan_id})
    except BaseException:
        guard.arm()  # No marker: a kept signal is raised here, with nothing to recover.
        raise
    try:
        guard.arm()
        update_journal(plan, stage="copy_started")
        backend.copy_bundle(plan.app_path, plan.copy_path)
        update_journal(plan, stage="sign_started")
        backend.sign_copy(plan.copy_path)
        update_journal(plan, stage="capture_started")
        if backend.is_running(plan.app_path):
            raise BridgeError("client_exit_required")
        backend.capture(plan)
        # Take any master secret out of captured.json before anything else can fail.
        secret_rows = scrub_master_secrets(plan)
        raw = read_private_json(plan.directory / "captured.json")
        current = discover(plan.config)
        if fingerprint(current) != plan.source_fingerprint:
            raise BridgeError("source_changed")
        keys = raw.get("keys")
        if not isinstance(keys, dict): raise BridgeError("invalid_capture_output")
        secrets = _parse_master_secrets(secret_rows)
        entries = []
        for db in current.databases:
            row = keys.get(db.relative_path)
            if row is not None:
                try:
                    key = bytes.fromhex(row["enc_key"])
                    entries.append(KeyEntry(db.account_id, db.relative_path, db.database_id, db.salt_hex, key))
                except (TypeError, KeyError, ValueError):
                    raise BridgeError("invalid_capture_output") from None
        # The candidates stay in memory: no second raw-key file is written beside captured.json.
        manifest = KeyManifest(tuple(entries))
        # Captured keys are candidates; only keys that open their database are published.
        coverage = verify_keys(current, manifest, plan.config)
        publish_verified_manifest(manifest, coverage, plan.config)
        # Stored only after it opens at least two real databases; an unconfirmed one is dropped.
        confirmed = confirm_master_secret(current, secrets, plan.config) if secrets else None
        if confirmed is not None:
            save_master_secret(plan.config, *confirmed)
        status = "verified" if coverage.ready else "partial_coverage"
        update_journal(plan, stage="keys_verified", coverage=coverage.public_dict())
    except KeyboardInterrupt:
        status = "cancelled"
    except BridgeError as error:
        status = error.code
    except OSError:
        status = "setup_io_failed"
    finally:
        # Recovery runs on every exit path so the copy never outlives the capture. It
        # scrubs the master secret and deletes the key copies whatever the status.
        # No signal may cut it short; one that comes before hold() still lands inside
        # this try, whose finally runs recovery.
        try:
            guard.hold()
            update_journal(plan, capture_status=status)
        except (BridgeError, OSError):
            status = "journal_write_failed"
        finally:
            recovered = recover_setup_holding_lock(plan, backend=backend)
    return CaptureResult(status, recovered.status, recovered.key_copies_removed)


def _parse_master_secrets(rows: list) -> list[bytes]:
    """Hex rows from the helper to secrets; raises invalid_capture_output on anything malformed."""
    if not isinstance(rows, list) or not all(isinstance(row, str) for row in rows):
        raise BridgeError("invalid_capture_output")
    try:
        secrets = [bytes.fromhex(row) for row in rows]
    except ValueError:
        raise BridgeError("invalid_capture_output") from None
    if any(not 0 < len(secret) <= SECRET_MAX_BYTES for secret in secrets):
        raise BridgeError("invalid_capture_output")
    return secrets
