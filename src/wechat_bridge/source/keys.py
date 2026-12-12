"""Exact per-database keys; verified coverage never implies full-page integrity.

Adapted from github.com/ethanyzhang/Wechat-MCP (MIT).
"""
from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
import hashlib
import hmac
import os
from pathlib import Path, PurePosixPath
import re
import threading

from ..core.clock import now_utc
from ..core.config import Config, read_private_json, write_private_json, state_lock
from ..core.errors import BridgeError
from .discovery import Inventory, source_path
from .reader import open_source

@dataclass(frozen=True)
class KeyEntry:
    """One database key bound to account, relative path and salt; validated on construction.

    Raises invalid_key_manifest. The key bytes never appear in repr.
    """
    account_id: str
    relative_path: str = field(repr=False)
    database_id: str
    salt_hex: str = field(repr=False)
    raw_key: bytes = field(repr=False)
    profile: str = "sqlcipher4"
    verified_at: str | None = None

    def __post_init__(self):
        if not all(isinstance(v, str) and v for v in (self.account_id, self.relative_path, self.database_id, self.salt_hex)):
            raise BridgeError("invalid_key_manifest")
        path = PurePosixPath(self.relative_path)
        if (path.is_absolute() or ".." in path.parts or "\\" in self.relative_path
                or str(path) != self.relative_path or not self.relative_path.endswith(".db")
                or not re.fullmatch("[0-9a-f]{32}", self.salt_hex)
                or not isinstance(self.raw_key, bytes) or len(self.raw_key) != 32
                or self.profile != "sqlcipher4"
                or self.verified_at is not None and not isinstance(self.verified_at, str)):
            raise BridgeError("invalid_key_manifest")

    @property
    def identity(self) -> tuple[str, str, str]:
        return self.account_id, self.relative_path, self.salt_hex

    def private_dict(self):
        """Key-bearing form for keys.json only; never log or return it."""
        return {"account_id": self.account_id, "relative_path": self.relative_path,
                "database_id": self.database_id, "salt_hex": self.salt_hex,
                "raw_key_hex": self.raw_key.hex(), "profile": self.profile,
                "verified_at": self.verified_at}

@dataclass(frozen=True)
class KeyManifest:
    """Key entries with unique (account, path, salt) identities; raises invalid_key_manifest."""
    entries: tuple[KeyEntry, ...] = field(repr=False)
    version: int = 1

    def __post_init__(self):
        if self.version != 1 or len({e.identity for e in self.entries}) != len(self.entries):
            raise BridgeError("invalid_key_manifest")

    def private_dict(self):
        """Key-bearing form for keys.json only; never log or return it."""
        return {"version": self.version, "entries": [entry.private_dict() for entry in self.entries]}

@dataclass(frozen=True)
class DatabaseCoverage:
    """Verification status of one discovered database."""
    database_id: str
    required: bool
    status: str

@dataclass(frozen=True)
class Coverage:
    """Per-database key status. Verified means the schema reads, not full-page integrity."""
    databases: tuple[DatabaseCoverage, ...]
    issues: tuple[str, ...]
    verified_entries: tuple[KeyEntry, ...] = field(default=(), repr=False)

    def statuses(self) -> tuple[str, ...]:
        """Status strings in discovery order."""
        return tuple(item.status for item in self.databases)

    @property
    def ready(self):
        """True when at least one database is required and every required one is verified."""
        required = [item for item in self.databases if item.required]
        return bool(required) and "required_source_missing" not in self.issues and all(i.status == "verified" for i in required)

    def public_dict(self):
        """Redacted aggregate: counts, database IDs and statuses; no keys or paths."""
        return {"ready": self.ready, "discovered_count": len(self.databases),
                "required_count": sum(i.required for i in self.databases),
                "verified_count": sum(i.status == "verified" for i in self.databases),
                "verification_scope": "schema_read", "full_page_integrity_checked": False,
                "databases": [{"database_id": i.database_id, "required": i.required, "status": i.status}
                              for i in self.databases], "issues": list(self.issues)}


def load_manifest(path: Path) -> KeyManifest:
    """Load keys.json with strict field checks; raises invalid_key_manifest or private-state errors."""
    data = read_private_json(path)
    try:
        if data.get("version") != 1 or not isinstance(data.get("entries"), list):
            raise ValueError
        entries = []
        for row in data["entries"]:
            if not isinstance(row["raw_key_hex"], str) or not re.fullmatch("[0-9a-fA-F]{64}", row["raw_key_hex"]):
                raise ValueError
            entries.append(KeyEntry(row["account_id"], row["relative_path"], row["database_id"],
                row["salt_hex"], bytes.fromhex(row["raw_key_hex"]), row["profile"], row.get("verified_at")))
        return KeyManifest(tuple(entries))
    except (KeyError, TypeError, ValueError):
        raise BridgeError("invalid_key_manifest") from None


# Reader codes that say a key does not open its database; they clear the verification cache.
KEY_ERRORS = frozenset(("key_or_format_mismatch", "unsupported_cipher_version", "invalid_cipher_configuration"))


class VerificationCache:
    """In-memory record of keys that opened their database file, so a repeat open can skip the check.

    An entry is keyed by the file's relative path, header salt, inode, size and mtime, and holds a digest of
    the key, its profile and its database ID. Any change to one of those misses, so the key is verified
    again. At most `limit` entries are kept (least recently used first out). Nothing is written to disk.
    """

    def __init__(self, limit: int = 256):
        self.limit = limit
        self._entries = OrderedDict()
        self._lock = threading.Lock()

    def __len__(self):
        return len(self._entries)

    @staticmethod
    def file_key(db, config: Config):
        """(path, salt, inode, size, mtime) of one database file, or None when it cannot be read."""
        try:
            info = os.stat(source_path(db, config), follow_symlinks=False)
        except (BridgeError, OSError):
            return None
        return (db.relative_path, db.salt_hex, info.st_ino, info.st_size, info.st_mtime_ns)

    @staticmethod
    def _proof(entry):
        return (hashlib.sha256(entry.raw_key).digest(), entry.profile, entry.database_id)

    def hit(self, file_key, entry) -> bool:
        with self._lock:
            proof = self._entries.get(file_key)
            if proof is None or proof != self._proof(entry):
                return False
            self._entries.move_to_end(file_key)
            return True

    def put(self, file_key, entry) -> None:
        with self._lock:
            self._entries[file_key] = self._proof(entry)
            self._entries.move_to_end(file_key)
            while len(self._entries) > self.limit:
                self._entries.popitem(last=False)

    def drop(self, relative_path: str) -> None:
        """Forget every entry of one database path."""
        with self._lock:
            for key in [k for k in self._entries if k[0] == relative_path]:
                del self._entries[key]

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


_verification_cache: ContextVar = ContextVar("wechat_bridge_verification_cache", default=None)


@contextmanager
def use_verification_cache(cache: VerificationCache):
    """verify_keys inside this block skips files that `cache` holds as verified and records new successes."""
    token = _verification_cache.set(cache)
    try:
        yield cache
    finally:
        _verification_cache.reset(token)


def verify_keys(inventory: Inventory, candidates: KeyManifest, config: Config, *, keep: dict | None = None) -> Coverage:
    """Open each discovered database read-only with its candidate key and record a status.

    A reader failure maps to a status (source_busy and query_timeout map to busy); only
    BridgeError is caught, so other errors propagate. call_timeout always propagates.
    Inside use_verification_cache, a file whose salt, inode, size and mtime match an earlier
    success with the same key is not opened again; a failure drops that path's entries.
    With keep (a dict), a reader opened for a required database that ends verified stays open in keep[relative_path]
    instead of being closed, so the caller reads through it without opening the file again; the caller closes
    every reader left in keep, also when this function raises.
    """
    cache = _verification_cache.get()
    entries = {entry.identity: entry for entry in candidates.entries}
    results, verified = [], []
    for db in inventory.databases:
        candidate = entries.get((db.account_id, db.relative_path, db.salt_hex))
        status = "replaced" if db.replaced else "missing_key"
        if candidate is not None:
            file_key = cache.file_key(db, config) if cache is not None else None
            try:
                opened = None
                if file_key is None or not cache.hit(file_key, candidate):
                    opened = open_source(db, candidate.raw_key, config=config, profile=candidate.profile)
                    try:
                        if file_key is not None:
                            cache.put(file_key, candidate)
                    except BaseException:
                        opened.close()
                        raise
                # Same path and salt but another ID: the registry rotated this
                # incarnation. It stays unready until publication restores the key's ID.
                status = "verified" if candidate.database_id == db.database_id else "replaced"
                if opened is not None:
                    if keep is not None and status == "verified" and db.required:
                        keep[db.relative_path] = opened
                    else:
                        opened.close()
                verified.append(replace(candidate, verified_at=now_utc()))
            except BridgeError as error:
                if cache is not None:
                    cache.drop(db.relative_path)
                if error.code == "call_timeout":
                    raise
                # A lock or a slow open is transient: busy, never a key problem.
                status = {"key_or_format_mismatch": "key_or_format_mismatch", "source_busy": "busy", "query_timeout": "busy",
                          "source_changed": "replaced", "unsupported_cipher_version": "unsupported"}.get(error.code, "unreadable")
        results.append(DatabaseCoverage(db.database_id, db.required, status))
    return Coverage(tuple(results), inventory.issues, tuple(verified))


def publish_verified_manifest(manifest: KeyManifest, coverage: Coverage, config: Config) -> None:
    """Merge verified entries into keys.json under the state lock; unverified keys never persist.

    Raises coverage_manifest_mismatch if coverage names an entry the manifest lacks.
    """
    if not coverage.verified_entries:
        return
    supplied = {e.identity: e for e in manifest.entries}
    for verified in coverage.verified_entries:
        entry = supplied.get(verified.identity)
        if (entry is None or entry.database_id != verified.database_id or entry.profile != verified.profile
                or not hmac.compare_digest(entry.raw_key, verified.raw_key)):
            raise BridgeError("coverage_manifest_mismatch")
    with state_lock(config):
        registry_path = config.state_dir / "inventory.json"
        registry = read_private_json(registry_path) if registry_path.exists() else None
        accepted = []
        for entry in coverage.verified_entries:
            row = registry["databases"].get(entry.relative_path) if registry else None
            if registry is None:
                accepted.append(entry); continue
            if not row or row["salt_hex"] != entry.salt_hex:
                continue
            # Restore an ID only for a row flagged rotated, never onto an ID another
            # row owns. A rejected entry is not saved, so it cannot poison keys.json.
            taken = any(other is not row and other["database_id"] == entry.database_id
                        for other in registry["databases"].values())
            if row["database_id"] == entry.database_id or (row.get("replaced") and not taken):
                row["database_id"], row["replaced"] = entry.database_id, False
                accepted.append(entry)
        if not accepted:
            return
        path = config.state_dir / "keys.json"
        existing = load_manifest(path) if path.exists() else KeyManifest(())
        merged = {e.identity: e for e in existing.entries}
        for entry in accepted:
            merged[entry.identity] = entry
        write_private_json(path, KeyManifest(tuple(merged.values())).private_dict())
        if registry is not None:
            write_private_json(registry_path, registry)


# A master secret is the passphrase WeChat passes to SQLCipher. Each database key is
# PBKDF2-SHA512(secret, the database's salt, 256000 rounds), so the secret also opens
# databases WeChat rebuilds or creates later. It sits beside keys.json under the same
# private-state protection. Only the CLI loads it; it is never logged, exported or returned.
MASTER_SECRETS_FILE = "master_secrets.json"
SECRET_MAX_BYTES = 256  # the capture helper reads at most 256 bytes of each PBKDF input
# Statuses a derived key can fix. "unreadable" and "unsupported" are not key problems.
DERIVABLE_STATUSES = ("missing_key", "replaced", "key_or_format_mismatch")


def load_master_secrets(config: Config) -> dict[str, bytes]:
    """Account ID to master secret from master_secrets.json; empty when the file does not exist.

    Raises invalid_master_secrets or private-state errors.
    """
    path = config.state_dir / MASTER_SECRETS_FILE
    if not path.exists() and not path.is_symlink():
        return {}
    data = read_private_json(path)
    try:
        rows = data["secrets"]
        if data.get("version") != 1 or not isinstance(rows, dict):
            raise ValueError
        secrets = {}
        for account_id, secret_hex in rows.items():
            if not isinstance(account_id, str) or not account_id or not isinstance(secret_hex, str):
                raise ValueError
            secret = bytes.fromhex(secret_hex)
            if not 0 < len(secret) <= SECRET_MAX_BYTES:
                raise ValueError
            secrets[account_id] = secret
        return secrets
    except (KeyError, TypeError, ValueError):
        raise BridgeError("invalid_master_secrets") from None


def save_master_secret(config: Config, account_id: str, secret: bytes) -> None:
    """Store the secret for one account under the state lock; other accounts' secrets stay.

    A file with an invalid format is replaced, because the new secret has just been
    confirmed against real databases. Raises private-state errors.
    """
    if not isinstance(account_id, str) or not account_id or not 0 < len(secret) <= SECRET_MAX_BYTES:
        raise BridgeError("invalid_master_secrets")
    with state_lock(config):
        try:
            secrets = load_master_secrets(config)
        except BridgeError as error:
            if error.code != "invalid_master_secrets":
                raise
            secrets = {}
        secrets[account_id] = secret
        write_private_json(config.state_dir / MASTER_SECRETS_FILE,
                           {"version": 1, "secrets": {a: s.hex() for a, s in secrets.items()}})


def derive_entry(db, secret: bytes) -> KeyEntry:
    """The key SQLCipher computes from the secret and this database's salt (256000 rounds, CPU-heavy)."""
    key = hashlib.pbkdf2_hmac("sha512", secret, bytes.fromhex(db.salt_hex), 256000, 32)
    return KeyEntry(db.account_id, db.relative_path, db.database_id, db.salt_hex, key)


def verify_with_master_secrets(inventory: Inventory, manifest: KeyManifest, coverage: Coverage,
                               secrets: dict[str, bytes], config: Config) -> tuple[KeyManifest, Coverage]:
    """Derive keys for databases the stored keys do not open, then verify them like any candidate.

    Runs for any missing_key, replaced or key_or_format_mismatch status, also when the
    required databases are ready. Only the CLI calls this: derivation costs 256000 PBKDF2
    rounds per database, and the secret must not load into the MCP process. A database
    with another passphrase stays unverified, so a rotated passphrase needs a new capture.
    Returns the inputs unchanged when nothing needed a derived key. Never removes an entry:
    publish_verified_manifest merges only verified entries into keys.json.
    """
    merged = {e.identity: e for e in manifest.entries}
    derived = False
    for db, item in zip(inventory.databases, coverage.databases):
        secret = secrets.get(db.account_id)
        if secret is None or item.status not in DERIVABLE_STATUSES:
            continue
        existing = merged.get((db.account_id, db.relative_path, db.salt_hex))
        if existing is not None and item.status == "replaced":
            # Same path and salt: the stored key opens it, and a rotated ID stays unready
            # until publication restores the key's ID. A derived key would change nothing.
            continue
        entry = derive_entry(db, secret)
        if existing is not None:
            entry = replace(entry, database_id=existing.database_id)
        merged[entry.identity] = entry
        derived = True
    if not derived:
        return manifest, coverage
    manifest = KeyManifest(tuple(merged.values()))
    return manifest, verify_keys(inventory, manifest, config)


def confirm_master_secret(inventory: Inventory, candidates: list[bytes],
                          config: Config) -> tuple[str, bytes] | None:
    """The first candidate that opens at least two discovered databases of one account.

    Returns (account ID, secret), or None. One database proves nothing about a shared
    passphrase, so a secret that opens only one database is not stored.
    """
    accounts = sorted({db.account_id for db in inventory.databases})
    for secret in candidates:
        for account_id in accounts:
            manifest = KeyManifest(tuple(derive_entry(db, secret) for db in inventory.databases
                                         if db.account_id == account_id))
            coverage = verify_keys(inventory, manifest, config)
            if sum(item.status == "verified" for item in coverage.databases) >= 2:
                return account_id, secret
    return None
