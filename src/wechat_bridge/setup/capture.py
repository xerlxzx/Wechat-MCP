"""Explicit setup orchestration; keys are authenticated before publication.

The master-secret handling: Adapted from github.com/ethanyzhang/Wechat-MCP (MIT).
"""
from dataclasses import dataclass, field
from pathlib import Path
import time

from ..core.config import read_private_json, write_private_json
from ..core.errors import BridgeError
from ..source.discovery import discover
from ..source.keys import (SECRET_MAX_BYTES, KeyEntry, KeyManifest, confirm_master_secret,
                           publish_verified_manifest, save_master_secret, verify_keys)
from .prepare import SetupPlan, fingerprint, require_validated_build, update_journal
from .recovery import _recover_setup, scrub_master_secrets
from .lock import setup_lock, check_active_plan

@dataclass(frozen=True)
class CaptureResult:
    """Capture outcome code, candidate-key file path and what recovery did afterwards."""
    status: str
    candidate_manifest: Path | None = field(default=None, repr=False)
    recovery_status: str = "not_needed"
    key_copies_removed: bool = False


def run_capture(plan: SetupPlan, *, backend=None, unvalidated_build: str | None = None) -> CaptureResult:
    """Capture and verify keys from a signed copy, then always run recovery, under the setup lock.

    unvalidated_build must repeat the override the plan was prepared with (None
    for none). Raises setup_busy, setup_recovery_required, setup_plan_stale,
    client_exit_required, source_version_unavailable, setup_build_unvalidated or
    unvalidated_build_mismatch. Other failures return as a status code.
    """
    if unvalidated_build != plan.unvalidated_build:
        raise BridgeError("unvalidated_build_mismatch")
    with setup_lock(plan.config):
        check_active_plan(plan)
        return _run_capture(plan, backend=backend)


def _run_capture(plan: SetupPlan, *, backend=None) -> CaptureResult:
    from .system import SystemBackend
    backend = backend or SystemBackend()
    inventory = discover(plan.config)
    journal = read_private_json(plan.directory / "journal.json")
    if (time.time() > plan.expires_at or backend.signature(plan.app_path) != plan.original_signature
            or fingerprint(inventory) != plan.source_fingerprint or journal["stage"] != "prepared"):
        raise BridgeError("setup_plan_stale")
    if backend.is_running(plan.app_path):
        raise BridgeError("client_exit_required")
    # Checked before the active marker, so a refusal leaves nothing to recover.
    require_validated_build(plan.app_path, plan.unvalidated_build)
    # The active marker blocks other plans until recovery clears it.
    write_private_json(plan.config.state_dir / "setup/active.json", {"plan_id": plan.plan_id})
    status, candidate_path = "capture_failed", None
    try:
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
        manifest = KeyManifest(tuple(entries))
        candidate_path = plan.directory / "candidates.json"
        write_private_json(candidate_path, manifest.private_dict())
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
        try:
            update_journal(plan, capture_status=status)
        except (BridgeError, OSError):
            status = "journal_write_failed"
        finally:
            recovered = _recover_setup(plan, backend=backend)
    return CaptureResult(status, candidate_path, recovered.status, recovered.key_copies_removed)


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
