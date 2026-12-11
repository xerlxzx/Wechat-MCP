"""Discover database identities without reading messages."""
from dataclasses import dataclass, field
import copy
import os
from pathlib import Path
import re
import itertools
import uuid
from uuid import UUID

from ..core.config import Config, read_private_json, write_private_json, reject_symlinks, state_lock
from ..core.errors import BridgeError

REQUIRED = frozenset(("contact/contact.db", "session/session.db",
                      "message/message_resource.db", "hardlink/hardlink.db"))
MESSAGE_SHARD = re.compile(r"message/message_[0-9]+\.db")

@dataclass(frozen=True)
class SourceDb:
    """One source database incarnation, keyed by relative path plus header salt."""
    account_id: str
    relative_path: str = field(repr=False)
    database_id: str
    salt_hex: str = field(repr=False)
    file_identity: tuple[int, int] = field(repr=False)
    wal_present: bool
    required: bool
    replaced: bool = False

@dataclass(frozen=True)
class Inventory:
    """Discovered databases and issue codes for one account."""
    account_id: str
    databases: tuple[SourceDb, ...]
    issues: tuple[str, ...] = ()

    def public_dict(self) -> dict:
        """Redacted counts and issue codes; no paths or identifiers."""
        return {"database_count": len(self.databases),
                "required_count": sum(d.required for d in self.databases),
                "wal_count": sum(d.wal_present for d in self.databases),
                "replaced_count": sum(d.replaced for d in self.databases),
                "issues": list(self.issues)}


def source_path(db: SourceDb, config: Config) -> Path:
    """Absolute path of a database under db_storage; raises invalid_source_reference or source_symlink."""
    relative = Path(db.relative_path)
    if relative.is_absolute() or ".." in relative.parts:
        raise BridgeError("invalid_source_reference")
    path = config.account_root / "db_storage" / relative
    reject_symlinks(path, "source_symlink")
    return path


SALT_HEX = re.compile(r"[0-9a-f]{32}")
# Private files bound to the account_id in inventory.json; while any exists, a new account_id is refused.
ACCOUNT_BOUND_FILES = ("keys.json", "master_secrets.json", "identity.json")


def _uuid_text(value) -> bool:
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except ValueError:
        return False


def _valid_row(row) -> bool:
    """One registry row: the fields discover and key publication read, with their types."""
    identity = row.get("file_identity") if isinstance(row, dict) else None
    return (isinstance(row, dict) and isinstance(row.get("database_id"), str) and row["database_id"] != ""
            and isinstance(row.get("salt_hex"), str) and SALT_HEX.fullmatch(row["salt_hex"]) is not None
            and isinstance(identity, list) and len(identity) == 2
            and all(type(part) is int for part in identity)
            and isinstance(row.get("replaced", False), bool))


def load_registry(config: Config):
    """inventory.json, or a new registry with a new account_id when no account state exists yet; never a silent reset.

    The account_id and every database_id come from this file. keys.json, master_secrets.json
    and identity.json are bound to them. A new account_id while any of those exists would
    change every ID and orphan that state, so it is refused. Returns (registry, None) for a
    new one and (registry, registry) otherwise. Raises inventory_missing, invalid_inventory or a
    private-state error (unsafe_state_path, private_permissions, state_too_large).
    """
    path = config.state_dir / "inventory.json"
    if not os.path.lexists(path):
        if any(os.path.lexists(config.state_dir / name) for name in ACCOUNT_BOUND_FILES):
            raise BridgeError("inventory_missing")
        return {"version": 1, "account_id": str(uuid.uuid4()), "databases": {}}, None
    try:
        registry = read_private_json(path)
    except BridgeError as error:
        if error.code == "invalid_private_state":
            raise BridgeError("invalid_inventory") from None
        raise
    rows = registry.get("databases") if isinstance(registry, dict) else None
    if (not isinstance(registry, dict) or registry.get("version") != 1 or not _uuid_text(registry.get("account_id"))
            or not isinstance(rows, dict) or not all(isinstance(k, str) and _valid_row(v) for k, v in rows.items())):
        raise BridgeError("invalid_inventory")
    return registry, copy.deepcopy(registry)


def discover(config: Config) -> Inventory:
    """Scan db_storage (at most 4096 entries), read each 16-byte salt and update the ID registry.

    Reads no message content; inventory.json is written only when it changes. Raises source_unreadable, source_symlink,
    source_inventory_limit, source_header_invalid, inventory_missing or invalid_inventory.
    """
    try:
        with state_lock(config):
            registry_path = config.state_dir / "inventory.json"
            registry, original = load_registry(config)
            root = config.account_root / "db_storage"
            reject_symlinks(root, "source_symlink")
            if not root.is_dir():
                raise BridgeError("source_unreadable")
            databases, issues, observed = [], [], set()
            entries = list(itertools.islice(root.rglob("*"), 4097))
            if len(entries) > 4096:
                raise BridgeError("source_inventory_limit")
            for path in sorted(entries):
                if path.is_symlink():
                    raise BridgeError("source_symlink")
                if ".kvdb" in path.name:
                    issues.append("auxiliary_storage_unhandled")
                if path.suffix != ".db" or not path.is_file():
                    continue
                relative = path.relative_to(root).as_posix()
                with path.open("rb") as stream:
                    salt = stream.read(16).hex()
                if len(salt) != 32:
                    raise BridgeError("source_header_invalid")
                s = path.stat(); identity = [s.st_dev, s.st_ino]
                old = registry["databases"].get(relative)
                # The incarnation is path + salt. A same-salt rewrite keeps its
                # ID (and every message ID) but awaits key reverification.
                if old and old["salt_hex"] == salt:
                    entry = old if old["file_identity"] == identity else old | {
                        "file_identity": identity, "replaced": True}
                else:
                    entry = {"database_id": str(uuid.uuid4()), "salt_hex": salt,
                             "file_identity": identity, "replaced": old is not None}
                registry["databases"][relative] = entry
                observed.add(relative)
                databases.append(SourceDb(registry["account_id"], relative, entry["database_id"], salt,
                    tuple(identity), path.with_name(path.name + "-wal").exists(),
                    relative in REQUIRED or MESSAGE_SHARD.fullmatch(relative) is not None,
                    entry.get("replaced", False)))
            if not REQUIRED.issubset(observed) or not any(MESSAGE_SHARD.fullmatch(p) for p in observed):
                issues.append("required_source_missing")
            # Written only when something changed, so a read-only call leaves the file alone.
            if registry != original:
                write_private_json(registry_path, registry)
            return Inventory(registry["account_id"], tuple(databases), tuple(sorted(set(issues))))
    except OSError:
        raise BridgeError("source_unreadable") from None


# Private state files that an adapter open reads (source_signature).
STATE_FILES = ("keys.json", "inventory.json", "identity.json")


def _stat(path):
    """(device, inode, size, mtime_ns) of a path, not following a symlink; None when it does not exist."""
    try:
        info = os.stat(path, follow_symlinks=False)
    except FileNotFoundError:
        return None
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def source_signature(config: Config, plist: Path) -> tuple:
    """What an adapter open reads from files, without content; equal values mean the open would see the same.

    Holds the stat of the installed Info.plist and of the private state files (STATE_FILES), and of
    db_storage: each folder, symlink, -wal file and auxiliary (.kvdb) entry by name, and each .db file with
    its device, inode and 16-byte header salt. Data writes change none of these; a new, removed, replaced
    or rekeyed database file, a new key or a new build does. Reads no message content. Raises OSError.
    """
    parts = [_stat(plist), *(_stat(config.state_dir / name) for name in STATE_FILES)]
    root = config.account_root / "db_storage"
    info = os.stat(root, follow_symlinks=False)
    parts.append((info.st_dev, info.st_ino, info.st_mode))
    entries, pending, count = [], [(root, "")], 0
    while pending:
        folder, base = pending.pop()
        with os.scandir(folder) as listing:
            for entry in listing:
                count += 1
                if count > 4096:
                    return tuple(parts + ["source_inventory_limit"])
                relative = base + entry.name
                if ".kvdb" in entry.name:
                    entries.append(("kvdb", relative))
                if entry.is_symlink():
                    entries.append(("symlink", relative))
                elif entry.is_dir(follow_symlinks=False):
                    entries.append(("folder", relative))
                    pending.append((entry.path, relative + "/"))
                elif entry.name.endswith(".db-wal"):
                    entries.append(("wal", relative))
                elif entry.name.endswith(".db"):
                    stat = entry.stat(follow_symlinks=False)
                    with open(entry.path, "rb") as stream:
                        salt = stream.read(16)
                    entries.append(("db", relative, stat.st_dev, stat.st_ino, salt))
    parts.append(tuple(sorted(entries)))
    return tuple(parts)
