"""Bounded schema observation and identifier whitelisting."""
from collections import OrderedDict
from dataclasses import dataclass, field
from functools import cached_property
import hashlib
import json
import re
import threading
from ..core.clock import now_utc
from ..core.errors import BridgeError

MSG_TABLE = re.compile(r"Msg_[0-9a-f]{32}")
# The form of what inspect_tables records. A saved descriptor of another form is not reused: change this
# number whenever inspect_tables records a table differently.
INSPECTION_VERSION = 2


@dataclass(frozen=True)
class TableSchema:
    """Observed columns, primary key and rowid alias of one table."""
    name: str = field(repr=False)
    columns: tuple[tuple[str, str], ...]
    primary_key: tuple[str, ...] = ()
    rowid_alias: str | None = None
    has_rowid: bool = True

    def has(self, mapping: dict[str, str]) -> bool:
        """True when every named column exists with the given declared type."""
        return all(dict(self.columns).get(k) == v for k, v in mapping.items())


@dataclass(frozen=True)
class SchemaDescriptor:
    """Observed table shapes of one database plus a fingerprint that ignores message-table hashes."""
    database_id: str
    relative_path: str = field(repr=False)
    tables: tuple[TableSchema, ...] = field(repr=False)
    fingerprint: str
    observed_at: str
    # PRAGMA schema_version read in the transaction of the inspection; None for a descriptor built elsewhere.
    schema_version: int | None = field(default=None, compare=False)
    # schema_digest() of the same transaction: a later process reuses the saved descriptor only if it still matches.
    schema_digest: str | None = field(default=None, compare=False, repr=False)

    @cached_property
    def _tables_by_name(self) -> dict[str, TableSchema]:
        # Built once per descriptor; setdefault keeps the first table of a repeated name.
        by_name = {}
        for t in self.tables:
            by_name.setdefault(t.name, t)
        return by_name

    def table(self, name: str) -> TableSchema | None:
        """Look up a table by exact name."""
        return self._tables_by_name.get(name)

    def quote_table(self, name: str) -> str:
        """Quote a table name only if the schema lists it; raises source_table_not_allowed."""
        if not self.table(name):
            raise BridgeError("source_table_not_allowed")
        return '"' + name.replace('"', '""') + '"'

    def private_dict(self):
        """Full shape for private state; contains source table names, never return it to callers."""
        return {"database_id": self.database_id, "relative_path": self.relative_path,
                "fingerprint": self.fingerprint, "observed_at": self.observed_at,
                "tables": [{"name": t.name, "columns": list(t.columns), "primary_key": t.primary_key,
                            "rowid_alias": t.rowid_alias, "has_rowid": t.has_rowid} for t in self.tables]}

    @classmethod
    def from_private(cls, item, version):
        """The descriptor that private_dict() saved, at schema version `version`; raises ValueError if malformed.

        The fingerprint is computed again from the tables and must equal the saved one.
        """
        def text(value):
            if not isinstance(value, str):
                raise ValueError("text expected")
            return value
        if not isinstance(item.get("tables"), list) or len(item["tables"]) > 10000:
            raise ValueError("tables expected")
        tables = []
        for table in item["tables"]:
            columns = table["columns"]
            if not isinstance(columns, list) or not all(isinstance(c, list) and len(c) == 2 for c in columns):
                raise ValueError("columns expected")
            alias = table["rowid_alias"]
            if not isinstance(table["primary_key"], list) or not isinstance(table["has_rowid"], bool):
                raise ValueError("table shape expected")
            tables.append(TableSchema(text(table["name"]), tuple((text(n), text(t)) for n, t in columns),
                                      tuple(text(n) for n in table["primary_key"]), None if alias is None else text(alias),
                                      table["has_rowid"]))
        if text(item["fingerprint"]) != table_fingerprint(tables):
            raise ValueError("fingerprint mismatch")
        return cls(text(item["database_id"]), text(item["relative_path"]), tuple(tables), item["fingerprint"],
                   text(item["observed_at"]), version, text(item["schema_digest"]))


def table_fingerprint(tables) -> str:
    """SHA-256 of the table shapes, with message-table names normalized, so new chats of a known shape add nothing."""
    shape = sorted({("Msg_<hash>" if MSG_TABLE.fullmatch(t.name) else t.name, t.columns,
                     t.primary_key, t.rowid_alias or "", t.has_rowid) for t in tables})
    return hashlib.sha256(json.dumps(shape, separators=(",", ":")).encode()).hexdigest()


def _digest(tables) -> str:
    """SHA-256 of (name, sql) pairs taken in name order, whatever order they were read in."""
    digest = hashlib.sha256()
    for name, sql in sorted(tables, key=lambda pair: pair[0]):
        digest.update(json.dumps([name, sql]).encode())
    return digest.hexdigest()


def schema_digest(tx) -> str:
    """SHA-256 of every table's name and SQL: it changes with any table change, also when schema_version does not.

    schema_version can repeat for another schema, for example when a -wal file that held a schema change is lost and
    a later change counts up to the same number. Kept in private state only: it hashes message-table names.
    Read in rowid order: sqlite_schema has no index on name, so a name-ordered page sorts the whole table again.
    Equal to the digest that inspect_tables computes, because both hash through _digest.
    """
    tables, after = [], 0
    while rows := tx.query("SELECT rowid AS r,name,sql FROM sqlite_schema WHERE type='table' AND rowid>? ORDER BY rowid LIMIT 200",
                           (after,), max_rows=200):
        tables += ((row["name"], row["sql"]) for row in rows)
        if len(tables) > 10000:
            raise BridgeError("schema_limit")
        after = rows[-1]["r"]
    return _digest(tables)


def inspect_tables(tx, db, version) -> SchemaDescriptor:
    """Read table shapes inside an open read transaction in 100-table pages; raises schema_limit past 10000 tables.

    version is PRAGMA schema_version, read in the same transaction, so the shapes belong to that version.
    """
    tables = []
    read = []
    after = ""
    while rows := tx.query("SELECT name,sql FROM sqlite_schema WHERE type='table' AND name>? ORDER BY name LIMIT 100", (after,), max_rows=100):
        for row in rows:
            name = row["name"]
            read.append((name, row["sql"]))
            cols = tx.query('PRAGMA table_info("' + name.replace('"', '""') + '")')
            indexes = tx.query('PRAGMA index_list("' + name.replace('"', '""') + '")')
            primary = tuple(c["name"] for c in sorted(cols, key=lambda c: c["pk"]) if c["pk"])
            has_rowid = not bool(re.search(r"\bWITHOUT\s+ROWID\b", row["sql"] or "", re.I))
            alias = (primary[0] if has_rowid and len(primary) == 1
                     and next(c["type"].upper() for c in cols if c["name"] == primary[0]) == "INTEGER"
                     and not any(i["origin"] == "pk" for i in indexes) else None)
            tables.append(TableSchema(name, tuple((c["name"], c["type"].upper()) for c in cols), primary, alias, has_rowid))
            if len(tables) > 10000:
                raise BridgeError("schema_limit")
        after = rows[-1]["name"]
    return SchemaDescriptor(db.database_id, db.relative_path, tuple(tables), table_fingerprint(tables), now_utc(), version,
                            _digest(read))


def schema_version(tx) -> int:
    """PRAGMA schema_version: SQLite increments it on every schema change of the database file."""
    return tx.query("PRAGMA schema_version")[0]["schema_version"]


class SchemaCache:
    """Inspected schemas per database file, reused while the file and its schema version are unchanged; memory only.

    One entry per relative path holds (key, descriptor). The key is the database ID, the header salt, the
    file identity (device, inode) and PRAGMA schema_version, so a schema change or a replaced file inspects
    again, and a data write does not. At most `limit` paths are kept, least recently used first out.
    """

    def __init__(self, limit: int = 256):
        self.limit = limit
        self._entries = OrderedDict()
        self._lock = threading.Lock()

    def __len__(self):
        return len(self._entries)

    @staticmethod
    def key(db, version):
        return (db.database_id, db.salt_hex, tuple(db.file_identity), version)

    def has(self, db) -> bool:
        """True when an entry, current or not, exists for the database's path."""
        with self._lock:
            return db.relative_path in self._entries

    def get(self, db, version):
        with self._lock:
            hit = self._entries.get(db.relative_path)
            if hit is None or hit[0] != self.key(db, version):
                return None
            self._entries.move_to_end(db.relative_path)
            return hit[1]

    def put(self, db, descriptor) -> None:
        with self._lock:
            self._entries[db.relative_path] = (self.key(db, descriptor.schema_version), descriptor)
            self._entries.move_to_end(db.relative_path)
            while len(self._entries) > self.limit:
                self._entries.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


SCHEMA_CACHE = SchemaCache()


def read_schema(reader, cache: SchemaCache | None = None, saved=None) -> SchemaDescriptor:
    """The schema of the reader's database: a cached descriptor of the same file and schema version, else an inspection.

    The version and any inspection share one read transaction, so the descriptor matches its version.
    cache defaults to SCHEMA_CACHE. saved (optional) is consulted only for a database that this process has
    not inspected yet: saved(db, version, digest) returns a descriptor that an earlier process saved, or None;
    digest() gives schema_digest of this transaction, read only when a saved entry's key matches.
    """
    cache = SCHEMA_CACHE if cache is None else cache
    with reader.transaction() as tx:
        version = schema_version(tx)
        descriptor = cache.get(reader.db, version)
        if descriptor is None and saved is not None and not cache.has(reader.db):
            descriptor = saved(reader.db, version, lambda: schema_digest(tx))
        if descriptor is None:
            descriptor = inspect_tables(tx, reader.db, version)
        cache.put(reader.db, descriptor)
        return descriptor
