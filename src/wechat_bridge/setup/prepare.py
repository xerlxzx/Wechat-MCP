"""Persist a concrete, expiring setup plan without changing the application."""
from dataclasses import dataclass, field
import hashlib
import json
from pathlib import Path
import re
import time
import uuid

from ..core.config import Config, ensure_private_dir, read_private_json, write_private_json
from ..core.errors import BridgeError
from ..source.discovery import Inventory
from ..source.native import load_native
from ..source.release import SUPPORTED_RELEASES, read_installed_release

# Builds on which setup capture is validated. Their version strings come from
# SUPPORTED_RELEASES. A supported build that is missing here (4.2.0 build 270348)
# still reads with saved keys, but setup refuses it.
SETUP_VALIDATED_BUILDS = frozenset({"270102", "270135"})
# The owner may run setup once on an unvalidated WeChat 4.x build to validate it:
# `--allow-unvalidated-build BUILD` names the installed build at prepare and at
# run, and run also asks for the build number on a terminal. Nothing records the
# build as validated; only a change to SETUP_VALIDATED_BUILDS does.
UNVALIDATED_BUILD = re.compile(r"[0-9]{1,12}")
UNVALIDATED_VERSION = re.compile(r"4\.[0-9]{1,4}\.[0-9]{1,4}")

@dataclass(frozen=True)
class SetupPlan:
    """Expiring, concrete setup plan bound to the app signature and the source fingerprint."""
    plan_id: str
    config: Config = field(repr=False)
    directory: Path = field(repr=False)
    app_path: Path = field(repr=False)
    original_signature: str = field(repr=False)
    source_fingerprint: str = field(repr=False)
    expires_at: float
    restore_original: bool
    unvalidated_build: str | None = None

    @property
    def copy_path(self): return self.directory / "WeChat-trial.app"

    def public_dict(self):
        """User-facing plan summary; no paths."""
        return {"plan_id": self.plan_id, "status": "prepared", "expires_at": self.expires_at,
                "requires_normal_client_exit": True, "may_require_phone_confirmation": True,
                "modifies_installed_application": False, "capture_timeout_seconds": 150,
                "restore_original": self.restore_original, "unvalidated_build": self.unvalidated_build}


def fingerprint(inventory: Inventory) -> str:
    """Digest of database IDs, salts and file identities; a plan is stale if this changes."""
    rows = [(d.relative_path, d.database_id, d.salt_hex, d.file_identity) for d in inventory.databases]
    return hashlib.sha256(json.dumps([inventory.account_id, rows], sort_keys=True).encode()).hexdigest()


def setup_validated(build, version) -> bool:
    """True only for a setup-validated build paired with its exact version string."""
    return (isinstance(build, str) and isinstance(version, str) and build in SETUP_VALIDATED_BUILDS
            and SUPPORTED_RELEASES.get(build) == version)


def require_validated_build(app_path: Path, unvalidated_build: str | None = None):
    """Refuse setup unless the app's Info.plist names a setup-validated build and its exact version.

    With unvalidated_build, the installed build must instead equal it and its
    version must be 4.x.y. Raises source_version_unavailable,
    setup_build_unvalidated or unvalidated_build_mismatch.
    """
    build, version = read_installed_release(app_path / "Contents/Info.plist")
    if not isinstance(build, str) or not isinstance(version, str):
        raise BridgeError("setup_build_unvalidated")
    if unvalidated_build is not None:
        if (build != unvalidated_build or not UNVALIDATED_BUILD.fullmatch(build)
                or not UNVALIDATED_VERSION.fullmatch(version)):
            raise BridgeError("unvalidated_build_mismatch")
        return
    if not setup_validated(build, version):
        raise BridgeError("setup_build_unvalidated")


def prepare_setup(config: Config, inventory: Inventory, *, backend=None,
                  unvalidated_build: str | None = None) -> SetupPlan:
    """Write a one-hour plan and journal without touching the application.

    unvalidated_build is the owner's override for one setup on an unvalidated
    4.x build; the plan records it. Raises source_version_unavailable,
    setup_build_unvalidated, unvalidated_build_mismatch, setup_prerequisites_missing or sqlcipher_unavailable.
    """
    from .system import SystemBackend
    backend = backend or SystemBackend()
    require_validated_build(backend.app, unvalidated_build)
    ready = backend.preflight()
    if not ready.get("platform_ready") or not ready.get("lldb_ready"):
        raise BridgeError("setup_prerequisites_missing")
    # A capture verifies each key by opening its database; without the library every key reads as
    # unreadable, the capture ends partial_coverage and asks for another capture.
    load_native(config.sqlcipher_library)
    signature = backend.signature(backend.app)
    plan_id = str(uuid.uuid4())
    parent = config.state_dir / "setup"; ensure_private_dir(parent)
    directory = parent / plan_id; ensure_private_dir(directory)
    plan = SetupPlan(plan_id, config, directory, backend.app, signature, fingerprint(inventory),
                     time.time() + 3600, backend.is_running(backend.app), unvalidated_build)
    write_private_json(directory / "plan.json", {
        "version": 1, "plan_id": plan_id, "app_path": str(plan.app_path),
        "original_signature": signature, "source_fingerprint": plan.source_fingerprint,
        "expires_at": plan.expires_at, "restore_original": plan.restore_original,
        "unvalidated_build": unvalidated_build,
        "actions": ["normal_client_exit_by_user", "copy_installed_bundle", "sign_copy_only",
                    "capture_selected_database_keys", "verify_and_publish_candidates",
                    "close_owned_process", "disable_copy", "restore_original_if_requested"]})
    write_private_json(directory / "journal.json", {"stage": "prepared", "recovered": False})
    return plan


def load_setup(config: Config, plan_id: str) -> SetupPlan:
    """Load a saved plan by UUID; the app path must be the standard install. Raises invalid_setup_plan."""
    try:
        if str(uuid.UUID(plan_id)) != plan_id: raise ValueError
        directory = config.state_dir / "setup" / plan_id
        data = read_private_json(directory / "plan.json")
        if data["version"] != 1 or data["plan_id"] != plan_id: raise ValueError
        if data["app_path"] != "/Applications/WeChat.app": raise ValueError
        # Plans written before the override existed have no such field.
        unvalidated = data.get("unvalidated_build")
        if unvalidated is not None and not (isinstance(unvalidated, str) and UNVALIDATED_BUILD.fullmatch(unvalidated)):
            raise ValueError
        return SetupPlan(plan_id, config, directory, Path(data["app_path"]), data["original_signature"],
                         data["source_fingerprint"], float(data["expires_at"]), bool(data["restore_original"]),
                         unvalidated)
    except (KeyError, ValueError, TypeError):
        raise BridgeError("invalid_setup_plan") from None


def update_journal(plan: SetupPlan, **changes):
    """Merge fields into the plan's private journal atomically."""
    path = plan.directory / "journal.json"
    data = read_private_json(path)
    data.update(changes)
    write_private_json(path, data)
