"""Explicit column mappings observed on 4.1.15 builds 270102 and 270135 and 4.2.0 build 270348.

Source usernames and membership come from structured records. Unknown formats
retain diagnostics rather than inferred relationships.

Live read methods adapted from github.com/ethanyzhang/Wechat-MCP (MIT).
"""
from array import array
from bisect import bisect_right
from collections import OrderedDict
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
import weakref
import hashlib
import heapq
import json
import math
import re
from dataclasses import replace

from ..core import budget
from ..core.clock import now_utc
from ..core.config import Config, read_private_json, write_private_json
from ..core.errors import BridgeError
from ..core.validate import require_int_range
from ..source.discovery import discover, source_signature, MESSAGE_SHARD
from ..source.keys import load_manifest, verify_keys
from ..source.reader import open_source
from ..source.release import INFO_PLIST, SUPPORTED_RELEASES, read_installed_release
from .identity import IdentityLookup, load_identity_key
from .models import Contact, Conversation, Membership, SourceRef
from .schema import INSPECTION_VERSION, SchemaCache, SchemaDescriptor, MSG_TABLE, read_schema
from .wire import parse_fields

ADAPTER_VERSION = "wechat-4.1.15-4.2.0-270102-270135-270348-v5"
# SUPPORTED_RELEASES (source/release.py) binds each accepted build to its exact version string.
SUPPORTED_BUILDS = frozenset(SUPPORTED_RELEASES)
# A build missing from SUPPORTED_RELEASES is accepted provisionally only when its
# version is 4.x.y, the strict checks in select_adapter pass with parse_status
# ok, every table name in the required databases (except an ignored table, see
# IGNORABLE_TABLE_DATABASES) and every interpreted table shape already appear in
# the schemas recorded by the last successful open. The
# check runs on every open; nothing records a build as accepted. Setup and
# schema failures on that path become unsupported_build (PROVISIONAL_REFUSALS).
PROVISIONAL_VERSION = re.compile(r"4\.[0-9]{1,4}\.[0-9]{1,4}")
PROVISIONAL_BUILD = re.compile(r"[0-9]{1,12}")
PROVISIONAL_SUFFIX = "+provisional"
# On the provisional path these codes become unsupported_build: they point to
# setup or to a schema mismatch, and an unlisted build must never lead to setup.
# Other codes (source_changed, for example) pass through so a transient failure
# keeps its ordinary retry.
PROVISIONAL_REFUSALS = {"setup_required": "missing_key", "key_coverage_incomplete": "key_coverage_incomplete",
                        "unsupported_schema": "schema_changed"}
RECORDED_STATE_REASONS = {"private_permissions": "state_permissions", "unsafe_state_path": "state_permissions"}
INTERPRETED_TABLES = {"contact/contact.db": frozenset(("contact", "chat_room", "chatroom_member")),
                      "session/session.db": frozenset(("SessionTable",)),
                      "message/message_resource.db": frozenset(("ChatName2Id", "MessageResourceInfo", "MessageResourceDetail")),
                      "hardlink/hardlink.db": frozenset(("dir2id", "file_hardlink_info_v4", "image_hardlink_info_v4")),
                      "message/message_<n>.db": frozenset(("Name2Id", "Msg_<hash>"))}
# On the provisional path, a new table in session.db is ignored when the bridge never reads it: WeChat 4.2.1
# (build 270604) added SessionRedTipsTable without moving the data the bridge reads. A new table in any other
# required database, a table whose name contains msg or message or starts like SessionTable, and any change to
# an interpreted table still refuse. An ignored table stays out of the saved schema record, so later provisional opens find
# and report it again (until a listed build records it), and versions without this rule still refuse it.
IGNORABLE_TABLE_DATABASES = frozenset(("session/session.db",))
CONTACT = {"id": "INTEGER", "username": "TEXT", "nick_name": "TEXT", "remark": "TEXT"}
ROOM = {"id": "INTEGER", "username": "TEXT", "owner": "TEXT", "ext_buffer": "BLOB"}
MEMBER = {"room_id": "INTEGER", "member_id": "INTEGER"}
MESSAGE = {"local_id": "INTEGER", "server_id": "INTEGER", "local_type": "INTEGER",
           "real_sender_id": "INTEGER", "create_time": "INTEGER", "message_content": "TEXT",
           "WCDB_CT_message_content": "INTEGER"}
RESOURCE_INFO = {"message_id": "INTEGER", "chat_id": "INTEGER", "message_local_id": "INTEGER",
                 "message_svr_id": "INTEGER", "message_local_type": "INTEGER", "message_create_time": "INTEGER", "packed_info": "BLOB"}
RESOURCE_DETAIL = {"resource_id": "INTEGER", "message_id": "INTEGER", "type": "INTEGER",
                   "size": "INTEGER", "data_index": "TEXT", "packed_info": "BLOB", "status": "INTEGER"}
HARDLINK = {"md5": "TEXT", "file_name": "TEXT", "file_size": "INTEGER", "dir1": "INTEGER", "dir2": "INTEGER", "type": "INTEGER"}
KNOWN_CONTACT_COLUMNS = frozenset("id username local_type alias encrypt_username flag delete_flag verify_flag remark remark_quan_pin remark_pin_yin_initial nick_name pin_yin_initial quan_pin big_head_url small_head_url head_img_md5 chat_room_notify is_in_chat_room description extra_buffer chat_room_type".split())
KNOWN_MESSAGE_COLUMNS = frozenset("local_id server_id local_type sort_seq real_sender_id create_time status upload_status download_status server_seq origin_source source message_content compress_content packed_info_data WCDB_CT_message_content WCDB_CT_source".split())
KNOWN_SESSION_COLUMNS = frozenset("username type unread_count unread_first_msg_srv_id unread_first_pat_msg_local_id unread_first_pat_msg_sort_seq is_hidden summary draft status last_timestamp sort_timestamp last_clear_unread_timestamp last_msg_locald_id last_msg_type last_msg_sub_type last_msg_sender last_sender_display_name last_msg_ext_type".split())
KNOWN_HARDLINK_COLUMNS = frozenset("md5_hash md5 type file_name file_size modify_time dir1 dir2 _rowid_ extra_buffer".split())
MIN_TIME = -62135596800
MAX_TIME = 253402300799
TIME_VALID = f"(typeof(create_time)='integer' AND create_time BETWEEN {MIN_TIME} AND {MAX_TIME})"
# A message without a valid time sorts below every valid time, as it did in v0.2.0; the sentinel is
# assigned in Python to rows of the separate invalid-time stream, never written in SQL.
NO_TIME = -(1 << 63)
NEWEST_ROWS_TABLES = 200  # tables per newest_rows read transaction
NEWEST_COLUMNS = ("local_id", "create_time", "local_type", "sort_seq")  # of a newest_rows value
# attachment_sums: every row of ATTACHMENT_TYPE_SQL has a local_type in one of these ranges, so an index that starts
# with local_type reads them without the other rows. & cuts a REAL to an integer, so 3 is any value from 3 up to 4;
# a value with a bit above the low 32 set is at least 2**32 or negative; TEXT and BLOB sort above every number. They
# do not overlap, so each is read by its own SELECT: one OR of them makes SQLite keep every rowid it read to remove
# repeats.
ATTACHMENT_TYPE_RANGES = ("local_type>=3 AND local_type<4", "local_type=49", "local_type>=4294967296", "local_type<0")
SUM_MODULUS = 2147483629  # a prime below 2**31: each row adds less than twice it, so no sum overflows
SUM_SQL_CHARS = 60000  # characters of one attachment_sums statement; the reader takes up to 65536
# A table whose newest local_id is below this is read whole for its checksum, create_time included: about 0.3 us a
# row, so at most some ms a table, against about 0.05 us a row by index for a larger one (attachment_sums).
SUM_TABLE_ROWS = 20000
# The CREATE INDEX text of an index on plain columns, and one of its columns (group 1 quoted, group 2 bare);
# a partial index or one on an expression does not match.
_IDENTIFIER = r'(?:"(?:[^"]|"")+"|[A-Za-z_][A-Za-z0-9_]*)'
INDEX_SQL = re.compile(rf'\s*CREATE\s+(?:UNIQUE\s+)?INDEX\s+(?:IF\s+NOT\s+EXISTS\s+)?{_IDENTIFIER}\s+ON\s+{_IDENTIFIER}'
                       r'\s*\(([^()]*)\)\s*', re.I)
INDEX_COLUMN = re.compile(r'\s*(?:"((?:[^"]|"")+)"|([A-Za-z_][A-Za-z0-9_]*))(?:\s+(?:ASC|DESC))?\s*', re.I)
KEY_RUN_LIMITS = (200, 2000)  # keys of the first statement of a kept key run, and of each statement that extends it
# A run extends with KEY_RUN_LIMITS[1] keys only when its last statement took less than this share of the reader's
# statement limit; a slower table extends by KEY_RUN_LIMITS[0], as each batch read before, so a table whose
# 200-key statement passes the limit never meets a larger statement.
WIDE_RUN_SHARE = 0.5
MAX_RUN_KEYS = 20000  # keys one kept run holds; its oldest keys go first
MAX_KEPT_KEYS = 200000  # keys all kept runs of one adapter hold; the least recently used run goes first
BEGIN = (-math.inf, -math.inf)  # the order key before every key of a stream
# Source types each decoded message type can come from: a superset, decoding decides the final type.
# A pat is type 49 with subtype 62 in the high 32 bits, or with no subtype (decoding refuses any other subtype
# as appmsg_type_mismatch, so no other type 49 row can become a pat). Only a notice (10000) is a system message.
PAT_TYPE_SQL = f"local_type IN (49,{(62 << 32) | 49})"
RAW_TYPE_SQL = {"text": "local_type=1", "system": "local_type=10000", "pat": PAT_TYPE_SQL,
                "image": "(local_type & 4294967295)=3",
                "file": "(local_type & 4294967295)=49", "reply": "(local_type & 4294967295)=49",
                "voice": "(local_type & 4294967295)=34", "video": "(local_type & 4294967295)=43"}
# Messages that can decode to an image or a file: any type 3, and type 49 with subtype 6 or no subtype.
ATTACHMENT_TYPE_SQL = f"((local_type & 4294967295)=3 OR local_type IN (49,{(6 << 32) | 49}))"
# WeChat's own full-text index. Only its plain FTS5 content tables and name2id are read: WeChat's tokenizer
# is not available outside WeChat, so the virtual tables are never queried.
TEXT_INDEX_DB = "message/message_fts.db"
TEXT_INDEX_TABLE = re.compile(r"message_fts_v4_[0-9]+_content")
TEXT_INDEX_COLUMNS = {"id": "INTEGER", **{f"c{i}": "" for i in range(7)}}
# Characters of indexed text read per row in a page: 200 x 8192 x 4 bytes stays inside the reader's 8 MiB
# result limit. A longer text is read again on its own.
TEXT_INDEX_PREFIX = 8192
# Rows of one content table that one filtered read of the text index covers (text_index_rows with terms).
TEXT_INDEX_WINDOW = 2000
# Each filter term costs one instr() pass over a row. A row longer than TEXT_INDEX_FILTER_BYTES // terms bytes skips
# them and goes to Python as an unfiltered row does: the filter then costs little more than decoding the row, and
# one window statement stays short however long its rows are.
TEXT_INDEX_FILTER_BYTES = 16384
TEXT_INDEX_STATUSES = {"verified": "available", "missing_key": "key_missing", "busy": "busy"}
# Key coverage statuses that a later open can find verified without any change to files or keys (verify_keys maps a
# lock or a reader failure to them). An adapter whose coverage holds one is not kept for the next call.
TRANSIENT_KEY_STATUSES = frozenset(("busy", "unreadable"))
# Names are cut in SQL, so one oversized contact row cannot push a page over the reader's result limit.
MAX_NAME_CHARACTERS = 256
# Session activity: the SessionTable columns read for unread counts and recency, and the largest plausible count.
SESSION_ACTIVITY_COLUMNS = ("unread_count", "last_timestamp")
MAX_UNREAD = 1_000_000


def _capped(column):
    """A select item that keeps at most MAX_NAME_CHARACTERS of a text column; other value types pass unchanged."""
    return f"CASE WHEN typeof({column})='text' THEN substr({column},1,{MAX_NAME_CHARACTERS}) ELSE {column} END AS {column}"


def session_activity(row, columns):
    """(unread_count, last_timestamp, sort key, diagnostic codes) of one SessionTable row; never guesses a value.

    columns are the column names of this build's SessionTable. A missing column gives
    session_activity_unavailable. A value that is not a plausible integer (a bool, a negative count, a
    time outside 1..MAX_TIME seconds such as milliseconds) gives session_activity_invalid. last_timestamp
    is UTC ISO-8601; the sort key is the same time in seconds, or NO_TIME when it is unknown.
    """
    codes, unread, last, stamp = [], None, None, None
    if any(c not in columns for c in SESSION_ACTIVITY_COLUMNS):
        codes.append("session_activity_unavailable")
    if "unread_count" in columns:
        value = row.get("unread_count")
        if type(value) is int and 0 <= value <= MAX_UNREAD:
            unread = value
        elif value is not None:
            codes.append("session_activity_invalid")
    if "last_timestamp" in columns:
        value = row.get("last_timestamp")
        if type(value) is int and 0 < value <= MAX_TIME:
            last = value
            stamp = (datetime(1970, 1, 1, tzinfo=UTC) + timedelta(seconds=value)).isoformat()
        elif value is not None and value != 0:
            codes.append("session_activity_invalid")
    return unread, stamp, (last if last is not None else NO_TIME), tuple(dict.fromkeys(codes))


def select_adapter(build: str, schemas: tuple[SchemaDescriptor, ...], *, provisional_version: str | None = None):
    """Bind an adapter to a supported build after checking every required table, column and rowid alias.

    Unknown extra columns set parse_status to partial and are never dropped silently.
    With provisional_version, an unlisted build is bound only if parse_status stays ok.
    Raises unsupported_build or unsupported_schema.
    """
    provisional = build not in SUPPORTED_BUILDS
    if provisional and provisional_version is None:
        raise BridgeError("unsupported_build")
    by_path = {s.relative_path: s for s in schemas}
    expected = {"contact/contact.db": {"contact": CONTACT, "chat_room": ROOM},
                "session/session.db": {"SessionTable": {"username": "TEXT", "type": "INTEGER"}},
                "message/message_resource.db": {"ChatName2Id": {"user_name": "TEXT"}, "MessageResourceInfo": RESOURCE_INFO, "MessageResourceDetail": RESOURCE_DETAIL},
                "hardlink/hardlink.db": {"dir2id": {"username": "TEXT"}, "file_hardlink_info_v4": HARDLINK, "image_hardlink_info_v4": HARDLINK}}
    for path, mapping in expected.items():
        schema = by_path.get(path)
        if schema is None or any(not schema.table(t) or not schema.table(t).has(cols) or not schema.table(t).has_rowid for t, cols in mapping.items()):
            raise BridgeError("unsupported_schema")
    contact_schema = by_path["contact/contact.db"]
    if contact_schema.table("contact").rowid_alias != "id" or contact_schema.table("chat_room").rowid_alias != "id":
        raise BridgeError("unsupported_schema")
    shards = [s for s in schemas if MESSAGE_SHARD.fullmatch(s.relative_path)]
    if not shards:
        raise BridgeError("unsupported_schema")
    for schema in shards:
        if not schema.table("Name2Id") or not schema.table("Name2Id").has({"user_name": "TEXT"}) or not schema.table("Name2Id").has_rowid:
            raise BridgeError("unsupported_schema")
        if any(not t.has(MESSAGE) or t.rowid_alias != "local_id" for t in schema.tables if MSG_TABLE.fullmatch(t.name)):
            raise BridgeError("unsupported_schema")
        if any(t.name.startswith("Msg_") and not MSG_TABLE.fullmatch(t.name) for t in schema.tables):
            raise BridgeError("unsupported_schema")
    adapter = Wechat41Adapter(build, schemas)
    adapter.wechat_version = provisional_version if provisional else SUPPORTED_RELEASES[build]
    if provisional:
        adapter.version = ADAPTER_VERSION + PROVISIONAL_SUFFIX
    contact = by_path["contact/contact.db"]
    if (not contact.table("chatroom_member") or not contact.table("chatroom_member").has(MEMBER)
            or any(n not in KNOWN_CONTACT_COLUMNS for n, _ in contact.table("contact").columns)):
        adapter.parse_status = "partial"
    known = {"contact/contact.db": {"contact": KNOWN_CONTACT_COLUMNS, "chat_room": frozenset(ROOM), "chatroom_member": frozenset(MEMBER)},
             "session/session.db": {"SessionTable": KNOWN_SESSION_COLUMNS},
             "message/message_resource.db": {"ChatName2Id": frozenset(("user_name", "update_time")),
                 "MessageResourceInfo": frozenset("message_id chat_id sender_id message_local_type message_create_time message_local_id message_svr_id message_origin_source packed_info".split()),
                 "MessageResourceDetail": frozenset("resource_id message_id type size create_time access_time status data_index packed_info".split())},
             "hardlink/hardlink.db": {"dir2id": frozenset(("username",)), "file_hardlink_info_v4": KNOWN_HARDLINK_COLUMNS, "image_hardlink_info_v4": KNOWN_HARDLINK_COLUMNS}}
    for schema in schemas:
        for table in schema.tables:
            allowed = (KNOWN_MESSAGE_COLUMNS if MSG_TABLE.fullmatch(table.name) else frozenset(("user_name", "is_session"))) if MESSAGE_SHARD.fullmatch(schema.relative_path) and (MSG_TABLE.fullmatch(table.name) or table.name == "Name2Id") else known.get(schema.relative_path, {}).get(table.name)
            if allowed is not None and (not table.has_rowid or any(n not in allowed for n, _ in table.columns)):
                adapter.parse_status = "partial"
            if MSG_TABLE.fullmatch(table.name) and "packed_info_data" in dict(table.columns) and dict(table.columns)["packed_info_data"] != "BLOB":
                adapter.parse_status = "partial"
    if provisional and adapter.parse_status != "ok":
        raise BridgeError("unsupported_build", reason="schema_changed")
    return adapter


def _schema_signature(schemas) -> set:
    """Table names of the required databases plus interpreted table shapes, from private schema dicts.

    Shard paths and message-table names are normalized, so a new shard or chat with known shapes adds nothing.
    """
    shapes = set()
    for schema in schemas:
        path = "message/message_<n>.db" if MESSAGE_SHARD.fullmatch(schema["relative_path"]) else schema["relative_path"]
        for table in schema["tables"]:
            name = "Msg_<hash>" if MSG_TABLE.fullmatch(table["name"]) else table["name"]
            shapes.add(json.dumps(["table", path, name]))
            if name in INTERPRETED_TABLES.get(path, ()):
                shapes.add(json.dumps([path, name, [list(c) for c in table["columns"]], list(table["primary_key"]),
                                       table["rowid_alias"], table["has_rowid"]]))
    return shapes


def _ignorable(entry: str) -> bool:
    """True for a signature entry that names a table the bridge never reads, in a database that holds no messages."""
    value = json.loads(entry)
    if not (len(value) == 3 and value[0] == "table" and value[1] in IGNORABLE_TABLE_DATABASES):
        return False
    name = value[2].lower()
    stems = {re.sub(r"_?v?[0-9]+$", "", table.lower()) for table in INTERPRETED_TABLES[value[1]]}
    if "msg" in name or "message" in name:
        return False
    return not any(name.startswith(stem) for stem in stems)


def _recorded_signature(config: Config) -> set:
    """Schema signature from the last successful open; raises unsupported_build if absent, unreadable or malformed."""
    path = config.state_dir / "adapter-schemas.json"
    if not path.is_symlink() and not path.exists():
        raise BridgeError("unsupported_build", reason="no_baseline")
    try:
        recorded = read_private_json(path)
        if recorded.get("version") != 1 or not isinstance(recorded.get("schemas"), list):
            raise BridgeError("invalid_private_state")
        shapes = _schema_signature(recorded["schemas"])
    except BridgeError as error:
        raise BridgeError("unsupported_build", reason=RECORDED_STATE_REASONS.get(error.code, "invalid_baseline")) from None
    except (KeyError, TypeError, ValueError, AttributeError):
        raise BridgeError("unsupported_build", reason="invalid_baseline") from None
    if not shapes:
        raise BridgeError("unsupported_build", reason="invalid_baseline")
    return shapes


def open_adapter(config: Config, *, build: str | None = None, skip_unreadable_shards: bool = False, reuse=None):
    """Discover, verify the saved keys and return a bound adapter; never runs setup or touches WeChat.

    An installed build missing from SUPPORTED_RELEASES is tried provisionally (see
    PROVISIONAL_VERSION); setup and schema failures on that path raise
    unsupported_build with a redacted reason (PROVISIONAL_REFUSALS), so an unlisted
    build never leads to setup. An explicit build argument is allowlist-only.
    With skip_unreadable_shards (the MCP tools), a message shard without a verified key is left
    out and counted in adapter.unreadable_shard_count; a core database without one, or no readable
    shard, still raises key_coverage_incomplete. Without it every required database needs a key.
    Raises setup_required, source_busy, key_coverage_incomplete, unsupported_build or source_version_unavailable.
    The adapter keeps every reader it opened and carries the file signature taken before the open began
    (Wechat41Adapter.is_current). reuse (optional) is the adapter that this open replaces: the open takes over
    its idle readers of the same files under the same keys (_take_reader), and the caller closes the rest.
    """
    # First, so a change made while this open runs shows as a difference at the next check.
    try:
        signature = source_signature(config, INFO_PLIST)
    except OSError:
        signature = None  # The open below raises the proper code; this adapter is never kept.
    if build is not None:
        return _open_adapter(config, build, skip_unreadable_shards=skip_unreadable_shards, signature=signature, reuse=reuse)
    build, version = read_installed_release(INFO_PLIST)
    if not isinstance(build, str) or not isinstance(version, str):
        raise BridgeError("unsupported_build")
    if build in SUPPORTED_RELEASES:
        if SUPPORTED_RELEASES[build] != version:
            raise BridgeError("unsupported_build")
        return _open_adapter(config, build, skip_unreadable_shards=skip_unreadable_shards, signature=signature, reuse=reuse)
    if not PROVISIONAL_VERSION.fullmatch(version) or not PROVISIONAL_BUILD.fullmatch(build):
        raise BridgeError("unsupported_build", reason="invalid_version")
    recorded = _recorded_signature(config)
    try:
        return _open_adapter(config, build, provisional_version=version, recorded=recorded,
                             skip_unreadable_shards=skip_unreadable_shards, signature=signature, reuse=reuse)
    except BridgeError as error:
        if error.code in PROVISIONAL_REFUSALS:
            raise BridgeError("unsupported_build", reason=PROVISIONAL_REFUSALS[error.code]) from None
        raise


def _open_adapter(config: Config, build: str, *, provisional_version: str | None = None, recorded: set | None = None,
                  skip_unreadable_shards: bool = False, signature=None, reuse=None):
    inventory = discover(config)
    path = config.state_dir / "keys.json"
    if not path.exists():
        raise BridgeError("setup_required")
    # Each required database opens once: the reader that verifies its key reads its schema and stays open for
    # the adapter's reads (verified). Readers in verified that the adapter does not take are closed below.
    readers, verified = {}, {}
    try:
        coverage = verify_keys(inventory, load_manifest(path), config, keep=verified)
        # A locked required database is transient: report it before coverage, never as a key problem.
        if any(item.required and item.status == "busy" for item in coverage.databases):
            raise BridgeError("source_busy")
        if not coverage.ready and not skip_unreadable_shards:
            raise BridgeError("key_coverage_incomplete")
        skipped = _unreadable_shards(inventory, coverage)
        owners = {d.database_id: d.relative_path for d in inventory.databases}
        entries = {e.database_id: e for e in coverage.verified_entries if owners.get(e.database_id) == e.relative_path}
        schemas, saved = [], _SavedSchemas(config)
        for db in inventory.databases:
            if db.required and db.relative_path not in skipped:
                entry = entries[db.database_id]
                reader = (_take_reader(reuse, db, entry) or verified.pop(db.relative_path, None)
                          or open_source(db, entry.raw_key, config=config, profile=entry.profile))
                readers[db.relative_path] = reader
                schemas.append(read_schema(reader, saved=saved))
        adapter = select_adapter(build, tuple(schemas), provisional_version=provisional_version)
        ignored = set()
        if provisional_version is not None:
            unknown = _schema_signature([s.private_dict() for s in schemas]) - recorded
            ignored = {tuple(json.loads(entry)[1:]) for entry in unknown if _ignorable(entry)}
            unknown = {entry for entry in unknown if not _ignorable(entry)}
            if unknown:
                new_table = any(json.loads(entry)[0] == "table" for entry in unknown)
                raise BridgeError("unsupported_build", reason="new_table" if new_table else "schema_changed")
        adapter.config, adapter.inventory, adapter.coverage = config, inventory, coverage
        adapter._keys = entries
        adapter._dbs = {d.relative_path: d for d in inventory.databases if d.required and d.relative_path not in skipped}
        adapter.skipped_shards, adapter.unreadable_shard_count = skipped, len(skipped)
        adapter.identities = IdentityLookup(inventory.account_id, load_identity_key(config))
        # Counts only: a table name could be derived from private data.
        adapter.ignored_new_tables = {path: sum(1 for p, _ in ignored if p == path) for path in sorted({p for p, _ in ignored})}
        # The parsed saved file is freed here, so it is not in memory while _record_schemas reads the file again.
        unchanged, saved = saved.unchanged(schemas), None
        if not skipped and not unchanged:
            # A partial open is never the baseline for provisional builds. Each schema carries the key under which
            # a later process may reuse it (_SavedSchemas). An ignored table stays out of the record; its
            # database's saved fingerprint then differs, so that schema is inspected again at the next start.
            dbs = {d.relative_path: d for d in inventory.databases}
            records = []
            for schema in schemas:
                record = schema.private_dict() | _saved_key(dbs[schema.relative_path], schema.schema_version, schema.schema_digest)
                if any(path == record["relative_path"] for path, _ in ignored):
                    record["tables"] = [t for t in record["tables"] if (record["relative_path"], t["name"]) not in ignored]
                records.append(record)
            _record_schemas(config, {"version": 1, "adapter_version": adapter.version, "schemas": records})
    except BaseException:
        _close_readers(readers)
        raise
    finally:
        _close_readers(verified)
    adapter._readers.update(readers)
    adapter.schema_versions.update((s.relative_path, s.schema_version) for s in schemas)
    adapter._signature = signature
    return adapter


def _take_reader(old, db, entry):
    """The idle reader of the same file under the same key from the adapter `old`, taken out of it; else None.

    Same file: path, database ID, salt and file identity (device, inode) all match, so a replaced file is
    opened again. Its schema is read again by the caller (read_schema), so a changed schema is seen.
    """
    readers = getattr(old, "_readers", None)
    reader = readers.get(db.relative_path) if readers else None
    before = getattr(old, "_keys", {}).get(db.database_id)
    if (reader is None or before is None or not reader.ptr or reader.in_transaction
            or (before.raw_key, before.profile) != (entry.raw_key, entry.profile)):
        return None
    was = reader.db
    if (was.account_id, was.relative_path, was.database_id, was.salt_hex, was.file_identity) != (
            db.account_id, db.relative_path, db.database_id, db.salt_hex, db.file_identity):
        return None
    reader.db = db
    return readers.pop(db.relative_path)


def _unreadable_shards(inventory, coverage) -> frozenset:
    """Paths of the message shards that have no verified key and are left out of this open.

    The core databases (contact, session, message_resource, hardlink) and at least one message
    shard must be verified; otherwise raises key_coverage_incomplete. Call after the busy check.
    """
    if coverage.ready:
        return frozenset()
    skipped = frozenset(db.relative_path for db, item in zip(inventory.databases, coverage.databases)
                        if db.required and item.status != "verified")
    shards = [db.relative_path for db in inventory.databases if db.required and MESSAGE_SHARD.fullmatch(db.relative_path)]
    if (not skipped or "required_source_missing" in coverage.issues
            or any(not MESSAGE_SHARD.fullmatch(path) for path in skipped) or set(shards) <= skipped):
        raise BridgeError("key_coverage_incomplete")
    return skipped


def _saved_key(db, version, digest) -> dict:
    """The fields that let a later process reuse a saved schema: salt, file identity, schema version and digest, form."""
    return {"salt_hex": db.salt_hex, "file_identity": list(db.file_identity), "schema_version": version,
            "schema_digest": digest, "inspection": INSPECTION_VERSION}


class _SavedSchemas:
    """The descriptors in adapter-schemas.json, read once per open and only when read_schema asks.

    A saved descriptor is reused only for the same adapter version (provisional or not), inspection form,
    database ID, salt, file identity, schema version and schema digest (schema.schema_digest, read only when
    the rest matches), and only if it parses and its fingerprint matches its tables. A missing, unreadable, older or malformed file, or entry, gives None, and the caller
    inspects the schema.
    """
    def __init__(self, config: Config):
        self._path = config.state_dir / "adapter-schemas.json"
        self._found, self._served = None, set()

    def unchanged(self, schemas) -> bool:
        """True when every schema came from the saved file and it holds no other database: nothing new to record."""
        return self._found is not None and self._served == {s.relative_path for s in schemas} == set(self._found)

    def _load(self):
        found = {}
        try:
            recorded = None if self._path.is_symlink() or not self._path.exists() else read_private_json(self._path)
        except (BridgeError, OSError):
            recorded = None
        if (isinstance(recorded, dict) and recorded.get("version") == 1
                and recorded.get("adapter_version") in (ADAPTER_VERSION, ADAPTER_VERSION + PROVISIONAL_SUFFIX)
                and isinstance(recorded.get("schemas"), list)):
            for item in recorded["schemas"]:
                try:
                    version, identity = item["schema_version"], item["file_identity"]
                    if (type(version) is not int or item["inspection"] != INSPECTION_VERSION
                            or not (isinstance(identity, list) and len(identity) == 2 and all(type(v) is int for v in identity))):
                        continue
                    key = (item["database_id"], item["salt_hex"], tuple(identity), version)
                    found[item["relative_path"]] = (key, item)
                except (KeyError, TypeError):
                    continue
        return found

    def __call__(self, db, version, digest):
        if self._found is None:
            self._found = self._load()
        hit = self._found.get(db.relative_path)
        if hit is None or hit[0] != SchemaCache.key(db, version) or hit[1].get("schema_digest") != digest():
            return None
        try:
            descriptor = SchemaDescriptor.from_private(hit[1], version)
        except (KeyError, TypeError, ValueError, AttributeError):
            return None
        self._served.add(db.relative_path)
        return descriptor


def _record_schemas(config: Config, value: dict) -> None:
    """Write adapter-schemas.json only when a schema changed, so a read-only open leaves the file alone.

    observed_at changes on every open and is ignored in the comparison.
    """
    path = config.state_dir / "adapter-schemas.json"

    def shape(record):
        return {k: v for k, v in record.items() if k != "schemas"} | {
            "schemas": [{k: v for k, v in s.items() if k != "observed_at"} for s in record["schemas"]]}
    try:
        if not path.is_symlink() and path.exists() and shape(read_private_json(path)) == shape(json.loads(json.dumps(value))):
            return
    except (BridgeError, KeyError, TypeError, AttributeError):
        pass  # An unreadable or malformed record is replaced; write_private_json raises if the path itself is unsafe.
    write_private_json(path, value)


# Chunk size of the bounded-memory int64 sort that attachments/mapping.py uses.
_SORT_CHUNK = 1 << 13


def sorted_int64(values):
    """Iterate an array("q") in ascending order with bounded extra memory.

    Sorts fixed-size chunks in place (each chunk briefly becomes a Python list),
    then merges the chunks lazily. The array must not change while iterating.
    """
    view = memoryview(values)
    chunks = []
    for start in range(0, len(values), _SORT_CHUNK):
        values[start:start + _SORT_CHUNK] = array("q", sorted(values[start:start + _SORT_CHUNK]))
        chunks.append(view[start:start + _SORT_CHUNK])
    return iter(chunks[0]) if len(chunks) == 1 else heapq.merge(*chunks)


def _close_readers(readers):
    """Close and forget every reader in a cache dict; safe to call twice."""
    while readers:
        _, reader = readers.popitem()
        reader.close()


class _Run:
    """The keys of one message key stream from one position, as statements returned them (Wechat41Adapter._kept_keys).

    begin is the order key the keys come after; ids and sorts hold them in stream order; complete says that no key
    follows the last one. reader and version name the connection and PRAGMA data_version they were read at.
    """
    __slots__ = ("reader", "version", "begin", "sorts", "ids", "complete", "seconds")

    def __init__(self, reader, version, begin):
        self.reader, self.version, self.begin = reader, version, begin
        self.sorts, self.ids, self.complete = array("q"), array("q"), False
        self.seconds = float("inf")  # the time the last statement took

    def _key(self, index, sign):
        return (sign * self.sorts[index], sign * self.ids[index])

    def after(self, position, count, sign):
        """Up to count keys after the order key position, or None when this run cannot say which keys follow it."""
        if position < self.begin:
            return None
        at = bisect_right(range(len(self.ids)), position, key=lambda index: self._key(index, sign))
        if at == len(self.ids) and not self.complete:
            return None
        end = min(at + count, len(self.ids))
        return list(zip(self.sorts[at:end], self.ids[at:end]))

    def ends_at(self, position, sign):
        """True when position is this run's last key, so a statement after it extends the run."""
        return len(self.ids) > 0 and not self.complete and position == self._key(len(self.ids) - 1, sign)

    def extend(self, keys, complete, sign):
        self.sorts.extend(sort for sort, _ in keys)
        self.ids.extend(local_id for _, local_id in keys)
        self.complete = complete
        if len(self.ids) > MAX_RUN_KEYS:
            drop = len(self.ids) - MAX_RUN_KEYS
            self.begin = self._key(drop - 1, sign)
            del self.sorts[:drop], self.ids[:drop]


class Wechat41Adapter:
    """Maps WeChat 4.1.15 and 4.2.0 tables to bridge records. Reads are bounded and read-only; callers use open_adapter."""
    version = ADAPTER_VERSION
    # Message shards without a verified key, left out of every read of this adapter (see _unreadable_shards).
    skipped_shards = frozenset()
    unreadable_shard_count = 0
    # Tables ignored on the provisional path (IGNORABLE_TABLE_DATABASES), counted for each database; never names.
    ignored_new_tables = {}

    def __init__(self, build, schemas):
        self.build = build
        self.schemas = schemas
        self._schemas = {s.relative_path: s for s in schemas}
        self.parse_status = "ok"
        self.observations = {}
        self._conversations = None
        # Compact per-adapter caches; each is assigned only after a complete read.
        self._display_names = None   # conversation username -> display name
        self._room_index = None      # ((rowid, raw username), ...) of chat_room in rowid order
        self._room_ids = None        # raw username -> [rowid, ...]
        self._room_members = None    # room_id -> member_ids (array("q"), or a list when one is not an int)
        self._hardlink_maps = None   # see attachments/mapping.py
        self._text_index_status = None  # see bind_text_index
        self._text_index = None
        # One open reader per relative path, reused for every read of this adapter, and the schema version that
        # each reader's schema was read at. open_adapter fills both and sets the file signature (is_current).
        self._readers = {}
        self.schema_versions = {}
        self._signature = None
        self._finalizer = weakref.finalize(self, _close_readers, self._readers)
        # Kept key runs (_kept_keys) by stream, least recently used first, and the keys they hold in all.
        self._runs = OrderedDict()
        self._kept_total = 0

    def is_current(self) -> bool:
        """True while nothing that open_adapter read has changed, so this adapter can serve another call.

        Compares the file signature (source/discovery.py source_signature: files, keys, private state and the
        installed build) with the one taken before the open, and PRAGMA schema_version of every open reader with
        the version its schema was read at. Data writes change neither: each read transaction of a WAL reader
        sees the latest commit. A reader inside a transaction, a closed reader or any error counts as a change.
        A database that the open found busy or unreadable also does: those can pass, so the next call verifies
        the keys again, as a fresh open would.
        """
        if self._signature is None or not hasattr(self, "config"):
            return False
        try:
            if any(item.status in TRANSIENT_KEY_STATUSES for item in self.coverage.databases):
                return False
            if source_signature(self.config, INFO_PLIST) != self._signature:
                return False
            for relative, reader in list(self._readers.items()):
                if not reader.ptr or reader.in_transaction or reader.schema_version() != self.schema_versions.get(relative):
                    return False
        except Exception:
            return False
        return True

    def idle(self) -> bool:
        """True when no reader is inside a read transaction (an open one would hold back WeChat's checkpoints)."""
        return not any(reader.in_transaction for reader in self._readers.values())

    def begin_call(self):
        """Forget what a freshly opened adapter would not know yet, before a kept adapter serves another call.

        Readers, schemas, keys and the inventory stay: is_current checked them. Caches of source rows start
        empty, and a text index or Moments binding that was not available is tried again.
        """
        self._conversations = None
        self._display_names = self._room_index = self._room_ids = self._room_members = None
        self._hardlink_maps = None
        self.observations = {}
        if self._text_index_status != "available":
            self._text_index_status = self._text_index = None
        binding = getattr(self, "_moments_binding", None)
        if binding is not None and binding[0] != "available":
            del self._moments_binding

    @contextmanager
    def _open(self, relative):
        """Yield the cached reader for one database, opening it on first use; the reader stays open.

        Callers never nest transactions on one reader: generators yield only outside transactions.
        """
        if not hasattr(self, "config"):
            raise BridgeError("adapter_not_bound")
        reader = self._readers.get(relative)
        if reader is None or not reader.ptr:
            db = self._dbs[relative]; entry = self._keys[db.database_id]
            reader = open_source(db, entry.raw_key, config=self.config, profile=entry.profile)
            try:
                # A reopened reader must still see the schema this adapter read; otherwise the tables differ.
                if relative in self.schema_versions and reader.schema_version() != self.schema_versions[relative]:
                    raise BridgeError("source_changed")
            except BaseException:
                reader.close()
                raise
            self._readers[relative] = reader
        yield reader

    def close(self):
        """Close every cached source reader; safe to call twice. A later read reopens."""
        _close_readers(self._readers)

    def __enter__(self): return self
    def __exit__(self, *args): self.close()

    def _rows(self, relative, table, *, where="", params=(), columns="*"):
        quoted = self._schemas[relative].quote_table(table)
        # Conditions and columns are internal literals; source values are always bound.
        # Keyset paging on rowid in 100-row transactions keeps each read short and bounded.
        cursor = None
        with self._open(relative) as reader:
            while True:
                with reader.transaction() as tx:
                    condition = "rowid>?" if cursor is not None else "1"
                    values = (cursor, *params) if cursor is not None else params
                    rows = tx.query(f"SELECT rowid AS bridge_rowid,{columns} FROM {quoted} WHERE {condition} " + where + " ORDER BY rowid LIMIT 100", values, max_rows=100)
                    self.observations[reader.db.database_id] = now_utc()
                if not rows:
                    break
                for row in rows:
                    yield row
                cursor = rows[-1]["bridge_rowid"]

    def _source(self, relative, table, row, server_id=None):
        db = self._dbs[relative]
        return SourceRef(db.account_id, db.database_id, table, str(row["bridge_rowid"]), server_id,
                         self.observations[db.database_id])

    @staticmethod
    def _username(value):
        if not isinstance(value, str) or not value or "\0" in value:
            raise BridgeError("source_identity_invalid")
        return value

    def contacts(self):
        """Yield contacts in rowid order; raises source_identity_invalid for a malformed username.

        A complete read also keeps the display names of conversation usernames for conversations().
        """
        wanted = self._conversation_usernames() if self._display_names is None else None
        names = {}
        # Only the interpreted columns, with names cut in SQL (extra_buffer and head-image URLs stay unread).
        columns = ",".join(("username", _capped("nick_name"), _capped("remark")))
        for row in self._rows("contact/contact.db", "contact", columns=columns):
            contact = self._contact(row)
            if wanted is not None and contact.source_username in wanted:
                names[contact.source_username] = contact.display_name
            yield contact
        if wanted is not None:
            self._display_names = names

    def _contact(self, row):
        username = self._username(row["username"])
        nickname = row["nick_name"] or None; remark = row["remark"] or None
        return Contact(self.identities.contact_id(username), username, nickname, remark,
                       remark or nickname, self._source("contact/contact.db", "contact", row),
                       self.parse_status, ("schema_partial",) if self.parse_status == "partial" else ())

    def _rooms(self):
        """chat_room as ((rowid, raw username), ...) in rowid order, read once per adapter."""
        if self._room_index is None:
            index = tuple((row["bridge_rowid"], row["username"]) for row in self._rows("contact/contact.db", "chat_room", columns="username"))
            ids = {}
            for rowid, username in index:
                ids.setdefault(username, []).append(rowid)
            self._room_index, self._room_ids = index, ids
        return self._room_index

    def _conversation_usernames(self):
        """Raw usernames that can name a conversation: SessionTable plus chat_room."""
        usernames = {row["username"] for row in self._rows("session/session.db", "SessionTable", columns="username")}
        usernames.update(username for _, username in self._rooms())
        return usernames

    def _contact_display_names(self):
        """Display name per conversation username; the last contact row of a username wins, as before."""
        if self._display_names is None:
            for _ in self.contacts():
                pass
        return self._display_names

    def conversations(self):
        """Yield each session or group once; membership is recorded only when the source table supports it."""
        names = self._contact_display_names()
        rooms = self._rooms()
        groups = {self._username(username) for _, username in rooms}
        member = self._schemas["contact/contact.db"].table("chatroom_member")
        supported = bool(member and member.has(MEMBER) and member.has_rowid)
        seen = set()
        for relative, table in (("session/session.db", "SessionTable"), ("contact/contact.db", "chat_room")):
            for row in (self._rows(relative, table, columns="username") if table == "SessionTable"
                        else ({"bridge_rowid": rowid, "username": username} for rowid, username in rooms)):
                username = self._username(row["username"])
                if username in seen:
                    continue
                seen.add(username)
                group = username.endswith("@chatroom")
                membership = "recorded" if group and username in groups and supported else "unsupported"
                yield Conversation(self.identities.conversation_id(username), "group" if group else "direct", username,
                                   names.get(username), (self._source(relative, table, row),), membership, self.parse_status)

    def conversation(self, conversation_id):
        """Return the single matching conversation; zero or several matches raise conversation_not_found."""
        # An adapter serves one refresh or proof run; per-message lookups must
        # not rebuild the list (and reopen contact.db) every time.
        if self._conversations is None:
            self._conversations = {}
            for c in self.conversations():
                self._conversations.setdefault(c.conversation_id, []).append(c)
        found = self._conversations.get(conversation_id, [])
        if len(found) != 1:
            raise BridgeError("conversation_not_found")
        return found[0]

    def session_activity(self):
        """(missing columns, {username: session_activity() values}, rows) of SessionTable, read at call time.

        missing names the SESSION_ACTIVITY_COLUMNS that this build's SessionTable lacks. Only username and
        the activity columns that exist are read. The first row of a username wins, as in conversations().
        rows is ((username, rowid), ...) of those first rows in rowid order: what conversations() reads.
        """
        present = frozenset(name for name, _ in self._schemas["session/session.db"].table("SessionTable").columns)
        missing = tuple(c for c in SESSION_ACTIVITY_COLUMNS if c not in present)
        columns = ",".join(("username", *(c for c in SESSION_ACTIVITY_COLUMNS if c in present)))
        found, rows = {}, []
        for row in self._rows("session/session.db", "SessionTable", columns=columns):
            username = self._username(row["username"])
            if username not in found:
                found[username] = session_activity(row, present)
                rows.append((username, row["bridge_rowid"]))
        return missing, found, tuple(rows)

    def memberships(self, conversation_id):
        """Yield recorded group members. Unparsed nickname data becomes diagnostic codes, never guessed names."""
        try:
            group = self.conversation(conversation_id)
        except BridgeError:
            raise BridgeError("group_not_found") from None
        if group.kind != "group":
            raise BridgeError("group_not_found")
        if group.membership_status != "recorded":
            raise BridgeError("membership_unsupported")
        self._rooms()
        rooms = self._room_ids.get(group.source_username, ())
        if len(rooms) != 1:
            raise BridgeError("group_identity_conflicting")
        member_ids = self._members_for(rooms[0])
        room, contacts = self._room_and_members(rooms[0], group.source_username, member_ids)
        diagnostics = ()
        recorded_names = set(contacts.values())
        nicknames = {}
        if room["ext_buffer"]:
            try:
                for field in parse_fields(room["ext_buffer"]):
                    if field.number in (3, 4) and field.wire_type == 0:
                        continue
                    if field.number != 1 or field.wire_type != 2:
                        diagnostics += ("group_nickname_variant_unsupported",)
                        continue
                    fields = parse_fields(field.value)
                    names = [f.value.decode("utf-8") for f in fields if f.number == 1 and f.wire_type == 2]
                    cards = [f.value.decode("utf-8") for f in fields if f.number == 2 and f.wire_type == 2]
                    if len(names) != 1 or names[0] not in recorded_names:
                        diagnostics += ("group_member_mapping_mismatch",)
                    elif len(cards) == 1 and len(cards[0].encode()) <= 256:
                        if names[0] in nicknames and nicknames[names[0]] != cards[0]:
                            nicknames[names[0]] = None
                            diagnostics += ("group_nickname_conflicting",)
                        else:
                            nicknames[names[0]] = cards[0] or None
                    elif cards:
                        diagnostics += ("group_nickname_variant_unsupported",)
                    if any((f.number, f.wire_type) not in ((1, 2), (2, 2), (3, 0), (4, 2)) for f in fields):
                        diagnostics += ("group_nickname_variant_unsupported",)
            except BridgeError as error:
                diagnostics = (error.code,)
                nicknames = {}
            except UnicodeError:
                diagnostics = ("invalid_text_encoding",)
                nicknames = {}
        diagnostics = tuple(sorted(set(diagnostics)))
        for member_id in member_ids:
            username = contacts.get(member_id)
            codes = diagnostics + (() if username else ("member_contact_missing",))
            yield Membership(conversation_id, self.identities.contact_id(username) if username else None,
                             nicknames.get(username) if username else None,
                             self.observations[self._dbs["contact/contact.db"].database_id],
                             parse_status="partial" if codes else "ok", diagnostic_codes=codes)

    def _room_and_members(self, room_id, username, member_ids):
        """Read one chat_room row and its members' contact usernames by rowid in one transaction.

        Returns (room row, {member rowid: username}). A room that vanished or was
        renamed since the index was read is group_identity_conflicting, as a fresh
        lookup by username would be. Usernames are validated like contacts().
        """
        wanted = sorted({m for m in member_ids if type(m) is int})
        with self._open("contact/contact.db") as reader, reader.transaction() as tx:
            rooms = tx.query("SELECT id,username,ext_buffer FROM " + self._schemas["contact/contact.db"].quote_table("chat_room") + " WHERE rowid=?", (room_id,), max_rows=1)
            contacts = {}
            quoted = self._schemas["contact/contact.db"].quote_table("contact")
            for start in range(0, len(wanted), 200):
                chunk = wanted[start:start + 200]
                for row in tx.query("SELECT rowid AS bridge_rowid,username FROM " + quoted + " WHERE rowid IN (" + ",".join("?" for _ in chunk) + ")", tuple(chunk), max_rows=200):
                    contacts[row["bridge_rowid"]] = self._username(row["username"])
            self.observations[reader.db.database_id] = now_utc()
        if len(rooms) != 1 or rooms[0]["username"] != username:
            raise BridgeError("group_identity_conflicting")
        return rooms[0], contacts

    def _members_for(self, room_id):
        """member_id values of one room in chatroom_member rowid order; the table is read once per adapter.

        Ids are kept in an array("q") per room. A room with a non-integer member_id
        keeps a list with None in its place: such a value never matches a contact rowid.
        """
        if self._room_members is None:
            grouped = {}
            for row in self._rows("contact/contact.db", "chatroom_member"):
                room, member = row["room_id"], row["member_id"]
                if type(room) is not int:
                    continue  # INTEGER affinity: a non-integer room_id never equals a chat_room id
                members = grouped.get(room)
                if members is None:
                    members = grouped[room] = array("q")
                if type(member) is int:
                    members.append(member)
                else:
                    if isinstance(members, array):
                        members = grouped[room] = list(members)
                    members.append(None)
            self._room_members = grouped
        return self._room_members.get(room_id, ())

    def public_dict(self):
        """Redacted adapter summary: version, build and counts."""
        return {"adapter_version": self.version, "build": self.build, "schema_count": len(self.schemas),
                "status": self.parse_status, "message_shard_count": sum(bool(MESSAGE_SHARD.fullmatch(s.relative_path)) for s in self.schemas)}

    def _message_tables(self, username):
        name = "Msg_" + hashlib.md5(username.encode()).hexdigest()
        for schema in self.schemas:
            if MESSAGE_SHARD.fullmatch(schema.relative_path) and schema.table(name):
                yield schema, name

    def message_tables(self, username):
        """(schema, table) pairs that hold one conversation's messages, one per shard that has its table."""
        return tuple(self._message_tables(username))

    def all_message_tables(self):
        """Every (schema, table) message table of every shard, in schema order.

        Built once per schemas tuple: schemas and their tables are immutable, and a new schema means a new adapter.
        """
        cached = getattr(self, "_all_message_tables", None)
        if cached is None or cached[0] is not self.schemas:
            cached = self._all_message_tables = (self.schemas, tuple(
                (schema, table.name) for schema in self.schemas if MESSAGE_SHARD.fullmatch(schema.relative_path)
                for table in schema.tables if MSG_TABLE.fullmatch(table.name)))
        return cached[1]

    def message_shards(self):
        """The schemas that all_message_tables names, each once, in schema order; built once per schemas tuple."""
        cached = getattr(self, "_message_shards", None)
        if cached is None or cached[0] is not self.schemas:
            seen = {}
            for schema, _ in self.all_message_tables():
                seen.setdefault(schema.relative_path, schema)
            cached = self._message_shards = (self.schemas, tuple(seen.values()))
        return cached[1]

    def newest_rows(self, schema, tables):
        """{table: (local_id, create_time, local_type, sort_seq) of its row with the largest local_id, or None when it
        is empty}; sort_seq is None in a table without that column.

        Each statement stops at the first row of one table's rowid order; one read transaction holds
        NEWEST_ROWS_TABLES of them.
        """
        found = {}
        names = list(tables)
        with self._open(schema.relative_path) as reader:
            for offset in range(0, len(names), NEWEST_ROWS_TABLES):
                with reader.transaction() as tx:
                    for name in names[offset:offset + NEWEST_ROWS_TABLES]:
                        rows = tx.query("SELECT local_id,create_time,local_type," + self._sort_seq(schema, name)
                                        + " AS sort_seq FROM " + schema.quote_table(name) + " ORDER BY local_id DESC LIMIT 1",
                                        max_rows=1)
                        if rows and type(rows[0]["local_id"]) is not int:
                            raise BridgeError("source_identity_invalid")
                        found[name] = tuple(rows[0][c] for c in NEWEST_COLUMNS) if rows else None
                    self.observations[schema.database_id] = now_utc()
        return found

    @staticmethod
    def _sort_seq(schema, table):
        """sort_seq, or NULL for a table without that column; raises source_table_not_allowed for a table outside schema."""
        schema.quote_table(table)
        return "sort_seq" if any(name == "sort_seq" for name, _ in schema.table(table).columns) else "NULL"

    def attachment_sums(self, schema, newest, type_sql):
        """{table: (kind, checksum)} for each table of newest ({table: its newest_rows value}): a checksum of the
        rows of type_sql that changes when such a row is added, removed or changes its local_id, local_type or
        sort_seq, so a kept attachment head can tell an in-place write from an append.

        kind "index" mixes those three columns, which an index on local_type and sort_seq holds, so SQLite reads
        that index without the table. It is used when the table has such an index and its newest row has a local_id
        of at least SUM_TABLE_ROWS and create_time*1000 <= sort_seq < create_time*1000 + 1000, as WeChat 4.x message
        tables keep it; a write that changes only create_time is then not seen. Any other table is read whole with
        create_time too (kind "table"). The value does not depend on the plan, so a dropped index only makes the read
        slower. One read transaction holds NEWEST_ROWS_TABLES tables, and one statement as many as fit in
        SUM_SQL_CHARS; its two integer columns are read as keys (one prepare).

        Each row adds m + (v * v) % m, with m = SUM_MODULUS < 2**31 and v the sum of its columns, each first made an
        integer with CAST, then taken % m and times a factor below 2**20, then % m. % of a REAL gives a REAL in
        SQLite, so the CAST comes first: a REAL is cut to a 64-bit integer, a TEXT read as its leading integer or 0
        and NULL counts as 0, as the type tests of the key statements (the & of ATTACHMENT_TYPE_SQL) read them. A
        table checksum also adds whether create_time is an integer, as TIME_VALID tests it. Each column term is
        below 2**31 * 2**20 = 2**51 in size, the terms together below 2**53, so v is an exact integer below 2**31 in
        size, v * v below 2**62, and each row adds more than 0 and less than 2**32: the sum stays an exact integer
        below 2**63 up to 2**31 rows, whatever the stored values. A row counts even when v is 0,
        and the square mixes local_id with the other columns, so a swap of values between rows changes the sum.
        A table whose statement fails is left out of the result, so its head is dropped and read again; only
        call_timeout is raised.
        """
        m = SUM_MODULUS
        found = {}
        names = list(newest)
        with self._open(schema.relative_path) as reader:
            for offset in range(0, len(names), NEWEST_ROWS_TABLES):
                with reader.transaction() as tx:
                    indexed = self._sum_tables(tx, schema)
                    batch, parts, kinds, size = names[offset:offset + NEWEST_ROWS_TABLES], [], {}, 0
                    for number, name in enumerate(batch + [None]):
                        if name is not None:
                            row = newest[name]
                            kinds[number] = kind = "index" if (
                                name in indexed and row is not None and row[0] >= SUM_TABLE_ROWS and type(row[1]) is int
                                and type(row[3]) is int and row[1] * 1000 <= row[3] < row[1] * 1000 + 1000) else "table"
                            # Each column is made an integer and cut to below 2**31 first, so the sum stays below 2**53.
                            mixed = (f"(local_id % {m}) * 1000003 + (coalesce(CAST(local_type AS INTEGER),0) % {m}) * 999983"
                                     f" + coalesce(CAST({self._sort_seq(schema, name)} AS INTEGER),0) % {m}")
                            if kind == "table":
                                mixed += (f" + (coalesce(CAST(create_time AS INTEGER),0) % {m}) * 1000033"
                                          f" + (typeof(create_time)='integer') * 7")
                            ranges = ATTACHMENT_TYPE_RANGES if kind == "index" and type_sql == ATTACHMENT_TYPE_SQL else ("1",)
                            rows_of = " UNION ALL ".join(f"SELECT ({mixed}) % {m} AS v FROM {schema.quote_table(name)} "
                                                         f"WHERE {r} AND ({type_sql})" for r in ranges)
                            part = f"SELECT {number} AS i,sum(v * v % {m} + {m}) AS s FROM ({rows_of})"
                        # One statement holds as many tables as fit in SUM_SQL_CHARS.
                        if parts and (name is None or size + len(part) > SUM_SQL_CHARS):
                            try:
                                rows = tx.keys(" UNION ALL ".join(parts), max_rows=len(parts))
                            except BridgeError as error:
                                if error.code == "call_timeout":
                                    raise
                                rows = []
                                for alone in parts:  # a table whose own statement fails is left out
                                    try:
                                        rows += tx.keys(alone, max_rows=1)
                                    except BridgeError as error:
                                        if error.code == "call_timeout":
                                            raise
                            for i, checksum in rows:
                                found[batch[i]] = (kinds[i], checksum)
                            parts, size = [], 0
                        if name is not None:
                            parts.append(part)
                            size += len(part) + 11
                    self.observations[schema.database_id] = now_utc()
        return found

    def window_starts(self, schema, times):
        """{table: local_id} for each table of times ({table: a create_time}): the smallest local_id among the rows
        whose create_time is at least that value. When no row is, one more than the largest local_id (0 for an empty
        table), so that every later row has at least that local_id. Each statement reads its table once; a table
        whose statement fails is left out; only call_timeout is raised.
        """
        for value in times.values():
            if type(value) is not int:
                raise BridgeError("source_identity_invalid")
        return self._table_numbers(schema, list(times), lambda number, name: (
            f"SELECT {number} AS i,coalesce(min(CASE WHEN create_time>={times[name]} THEN local_id END),max(local_id)+1,0) AS s "
            f"FROM {schema.quote_table(name)}"))

    def window_sums(self, schema, lowers):
        """{table: checksum} for each table of lowers ({table: a local_id, or None}): a checksum of the rows with at
        least that local_id (None: of every row). SQLite reads such a range by the row ID, without the older rows.

        It changes when such a row is added or removed, or changes its local_type, create_time, sort_seq or
        compression flag, or the storage type or the length of its content. So a caller that kept what it read
        from those rows can tell that they are the same rows. Not seen: a write that changes only the content of a
        row to another content of the same storage type and length, and any write to a row below the bound. Each
        row adds m + (v * v) % m as in attachment_sums, with the same bounds: every column is first made an
        integer, taken % m and multiplied by a factor below 2**20, so v and the sum stay exact integers. A table
        whose statement fails is left out of the result; only call_timeout is raised.
        """
        m = SUM_MODULUS
        for value in lowers.values():
            if value is not None and type(value) is not int:
                raise BridgeError("source_identity_invalid")

        def part(number, name):
            mixed = (f"(local_id % {m}) * 1000003 + (coalesce(CAST(local_type AS INTEGER),0) % {m}) * 999983"
                     f" + coalesce(CAST({self._sort_seq(schema, name)} AS INTEGER),0) % {m}"
                     f" + (coalesce(CAST(create_time AS INTEGER),0) % {m}) * 1000033"
                     f" + (typeof(create_time)='integer') * 7"
                     f" + (coalesce(length(message_content),0) % {m}) * 1000037"
                     f" + (typeof(message_content)='text') * 11 + (typeof(message_content)='blob') * 13"
                     f" + (coalesce(CAST(WCDB_CT_message_content AS INTEGER),0) % {m}) * 1000039")
            within = "1" if lowers[name] is None else f"local_id>={lowers[name]}"
            return (f"SELECT {number} AS i,coalesce(sum(v * v % {m} + {m}),0) AS s FROM (SELECT ({mixed}) % {m} AS v "
                    f"FROM {schema.quote_table(name)} WHERE {within})")
        return self._table_numbers(schema, list(lowers), part)

    def _table_numbers(self, schema, names, part):
        """{table: integer} from one statement per table, part(number, table), that gives the row (number, integer).
        One read transaction holds NEWEST_ROWS_TABLES tables, and one statement as many as fit in SUM_SQL_CHARS."""
        found = {}
        with self._open(schema.relative_path) as reader:
            for offset in range(0, len(names), NEWEST_ROWS_TABLES):
                with reader.transaction() as tx:
                    batch, parts, size = names[offset:offset + NEWEST_ROWS_TABLES], [], 0
                    for number, name in enumerate(batch + [None]):
                        text = part(number, name) if name is not None else None
                        if parts and (name is None or size + len(text) > SUM_SQL_CHARS):
                            try:
                                rows = tx.keys(" UNION ALL ".join(parts), max_rows=len(parts))
                            except BridgeError as error:
                                if error.code == "call_timeout":
                                    raise
                                rows = []
                                for alone in parts:  # a table whose own statement fails is left out
                                    try:
                                        rows += tx.keys(alone, max_rows=1)
                                    except BridgeError as error:
                                        if error.code == "call_timeout":
                                            raise
                            for i, value in rows:
                                found[batch[i]] = value
                            parts, size = [], 0
                        if name is not None:
                            parts.append(text)
                            size += len(text) + 11
                    self.observations[schema.database_id] = now_utc()
        return found

    _sum_cache = {}  # (file, database_id, schema_version) -> _sum_tables; shared, as an adapter can be opened per call

    def _sum_tables(self, tx, schema):
        """The tables of schema's database that have an index whose key columns are plain columns that hold
        local_type and sort_seq. Read from the CREATE INDEX text in sqlite_schema; an index that is partial, on an
        expression or written in another form is left out. Kept per schema_version."""
        version = tx.query("PRAGMA schema_version", max_rows=1)[0]["schema_version"]
        key = (str(self.config.account_root), schema.relative_path, self._dbs[schema.relative_path].file_identity,
               schema.database_id, version)
        cache = Wechat41Adapter._sum_cache
        if key not in cache:
            found, after = set(), 0
            while rows := tx.query("SELECT rowid AS r,tbl_name,sql FROM sqlite_schema WHERE type='index' AND rowid>? "
                                   "AND instr(sql,'local_type') AND instr(sql,'sort_seq') ORDER BY rowid LIMIT 200",
                                   (after,), max_rows=200):
                after = rows[-1]["r"]
                for row in rows:
                    match = INDEX_SQL.fullmatch(row["sql"] or "")
                    columns = [INDEX_COLUMN.fullmatch(c) for c in match.group(1).split(",")] if match else [None]
                    names = {c.group(2) or c.group(1).replace('""', '"') for c in columns if c is not None}
                    if None not in columns and {"local_type", "sort_seq"} <= names:
                        found.add(row["tbl_name"])
            if len(cache) >= 64:
                cache.clear()
            cache[key] = frozenset(found)
        return cache[key]

    def appended_only(self, schema, table, newest, type_sql):
        """True when the row that newest (a newest_rows value) names still holds those values and no row above it
        matches type_sql; newest None means the table was empty, so no row at all may match."""
        quoted = schema.quote_table(table)
        with self._open(schema.relative_path) as reader, reader.transaction() as tx:
            if newest is not None:
                rows = tx.query("SELECT local_id,create_time,local_type," + self._sort_seq(schema, table) + " AS sort_seq FROM "
                                + quoted + " WHERE local_id=?", (newest[0],), max_rows=1)
                if not rows or tuple(rows[0][c] for c in NEWEST_COLUMNS) != tuple(newest):
                    return False
            since, values = ("local_id>? AND ", (newest[0],)) if newest is not None else ("", ())
            above = tx.query("SELECT 1 AS hit FROM " + quoted + " WHERE " + since + "(" + type_sql + ") LIMIT 1", values, max_rows=1)
            self.observations[schema.database_id] = now_utc()
        return not above

    def message_keys(self, schema, table, *, descending=False, start=None, lower=None, upper=None, senders=None,
                     type_sql=None, batch_size=200):
        """Yield (sort, local_id) of one message table in (sort, local_id) order without decoding.

        sort is create_time for a valid time and NO_TIME otherwise. Valid and invalid times are two
        streams: the valid one can follow an index on create_time, the invalid one is ordered by
        local_id only. start bounds sort inclusively (sort >= start ascending, <= start descending),
        lower and upper bound valid times in seconds and drop invalid ones, senders are Name2Id rowids
        (an empty tuple yields nothing) and type_sql is an internal predicate on local_type.
        """
        require_int_range(batch_size, 1, 200, "invalid_limit")
        if senders == ():
            return
        where, params = [], []
        if senders is not None:
            where.append("real_sender_id IN (" + ",".join("?" for _ in senders) + ")"); params += list(senders)
        if type_sql is not None:
            where.append("(" + type_sql + ")")
        invalid = lower is None and upper is None and (start is None or start == NO_TIME or descending)
        if invalid and not descending:
            # Ascending, invalid times come first and then every valid time (a start of NO_TIME bounds nothing):
            # one statement per batch reads both, so the table is scanned once, not once per stream.
            yield from self._ascending_keys(schema, table, where, params, batch_size)
            return
        streams = [self._valid_keys, self._invalid_keys] if descending else [self._invalid_keys, self._valid_keys]
        for stream in streams:
            if stream == self._invalid_keys and not invalid:
                continue
            yield from stream(schema, table, where, params, descending, start, lower, upper, batch_size)

    def _kept_keys(self, schema, table, stream, descending, origin, statement, batch_size, shared=None):
        """Yield the keys of one stream strictly after origin, at most batch_size per read transaction.

        Keys compare by their order key, (sort, local_id) negated when descending, so that stream order is
        ascending order. stream names the statement without its position. statement(after, limit) gives (sql, arguments) of the first
        limit keys after the key after (None: from the stream's own start, which origin stands for). A run is
        the rows of one such statement, kept with its connection and the PRAGMA data_version that the same read
        transaction saw first: SQLite gives that value a new number for every commit of another connection, and
        the pragma starts the transaction's snapshot, so equal numbers on one connection mean the same data. A
        batch serves keys from the run only when its own transaction sees the run's number, so a served batch
        is what the statement would return in that transaction. A run that ends before the batch continues with
        a statement of KEY_RUN_LIMITS[1] keys when its last statement took less than WIDE_RUN_SHARE of the
        statement limit, else of KEY_RUN_LIMITS[0]; any other miss reads a new run of KEY_RUN_LIMITS[0].
        shared names another stream that gives the same keys in the same order after every position of this
        one: when this stream has no usable run, a batch the other stream's run can serve or extend comes from
        that run, and this stream's statement extends it.
        """
        sign = -1 if descending else 1
        position = origin
        with self._open(schema.relative_path) as reader:
            while True:
                with reader.transaction() as tx:
                    version = tx.query("PRAGMA data_version", max_rows=1)[0]["data_version"]
                    using = stream
                    run = self._runs.get(stream)
                    if run is not None and (run.reader is not reader or run.version != version):
                        run = None
                    if run is None and shared is not None:
                        other = self._runs.get(shared)
                        if (other is not None and other.reader is reader and other.version == version
                                and (other.after(position, batch_size, sign) is not None or other.ends_at(position, sign))):
                            using, run = shared, other
                    if run is not None:
                        self._runs.move_to_end(using)  # a read keeps the run as the newest used one
                    keys = run.after(position, batch_size, sign) if run is not None else None
                    complete = run is not None and run.complete
                    if keys is None:
                        extend = run is not None and run.ends_at(position, sign)
                        wide = extend and run.seconds < WIDE_RUN_SHARE * reader.query_timeout
                        limit = KEY_RUN_LIMITS[1] if wide else KEY_RUN_LIMITS[0]
                        began = budget.now()
                        after = None if position is origin else (sign * position[0], sign * position[1])
                        rows = tx.keys(*statement(after, limit), max_rows=limit)
                        seconds = budget.now() - began
                        for row in rows:
                            if type(row[1]) is not int:
                                raise BridgeError("source_identity_invalid")
                        found = [(NO_TIME if sort is None else sort, local_id) for sort, local_id in rows]
                        complete = len(rows) < limit
                        target = run if extend else _Run(reader, version, position)
                        target.seconds = seconds
                        self._keep_run(using, target, found, complete, sign)
                        keys = found[:batch_size]
                    self.observations[schema.database_id] = now_utc()
                yield from keys
                if complete and len(keys) < batch_size:  # as a statement of batch_size keys that returns fewer
                    return
                position = (sign * keys[-1][0], sign * keys[-1][1])

    def _keep_run(self, stream, run, found, complete, sign):
        """Add found (the keys after run's last key, or its first keys) to run and keep it as the newest used run."""
        runs = self._runs
        old = runs.pop(stream, None)
        self._kept_total -= len(old.ids) if old is not None else 0
        run.extend(found, complete, sign)
        runs[stream] = run
        self._kept_total += len(run.ids)
        while self._kept_total > MAX_KEPT_KEYS and len(runs) > 1:
            _, dropped = runs.popitem(last=False)
            self._kept_total -= len(dropped.ids)

    def _valid_keys(self, schema, table, where, params, descending, start, lower, upper, batch_size):
        bounds, values = [TIME_VALID], []
        for value, operator in ((lower, ">="), (upper, "<=")):
            if value is not None:
                bounds.append("create_time" + operator + "?"); values.append(value)
        later, order = ("<", "DESC") if descending else (">", "ASC")
        quoted = schema.quote_table(table)

        def statement(after, limit):
            clauses, arguments = bounds + where, values + params
            if after is not None:
                clauses = clauses + [f"(create_time{later}? OR (create_time=? AND local_id{later}?))"]
                arguments = arguments + [after[0], after[0], after[1]]
            elif start is not None:
                clauses = clauses + ["create_time" + ("<=" if descending else ">=") + "?"]; arguments = arguments + [start]
            return ("SELECT create_time,local_id FROM " + quoted + " WHERE " + " AND ".join(clauses)
                    + f" ORDER BY create_time {order},local_id {order} LIMIT ?", (*arguments, limit))
        # A start bounds create_time inclusively: its keys are the ones after (start, before every local_id).
        origin = BEGIN if start is None else ((-1 if descending else 1) * start, -math.inf)
        stream = ("valid", schema.relative_path, table, descending, tuple(where), tuple(params), lower, upper)
        # Ascending and unbounded from a start, the keys after (start, before every local_id) are the valid keys of the
        # ascending stream there, as an invalid time sorts below every start: its kept run (an oldest-first first page)
        # serves, and the statement above, which sorts by the stored columns, extends it. Without a start the ascending
        # stream also holds the invalid times, so it never serves.
        shared = (self._ascending_stream(schema, table, where, params)[0]
                  if not descending and lower is upper is None and start is not None and start != NO_TIME else None)
        yield from self._kept_keys(schema, table, stream, descending, origin, statement, batch_size, shared)

    def _ascending_keys(self, schema, table, where, params, batch_size):
        """The ascending keys of _invalid_keys then _valid_keys, unbounded, in the same order: one scan per run."""
        stream, statement = self._ascending_stream(schema, table, where, params)
        yield from self._kept_keys(schema, table, stream, False, BEGIN, statement, batch_size)

    def _ascending_stream(self, schema, table, where, params):
        """(stream, statement) of _ascending_keys."""
        quoted = schema.quote_table(table)
        order = f" ORDER BY {TIME_VALID},CASE WHEN {TIME_VALID} THEN create_time END,local_id LIMIT ?"

        def statement(after, limit):
            clauses, arguments = list(where), list(params)
            if after is not None and after[0] == NO_TIME:
                clauses.append(f"((NOT {TIME_VALID} AND local_id>?) OR {TIME_VALID})"); arguments.append(after[1])
            elif after is not None:
                clauses.append(f"({TIME_VALID} AND (create_time>? OR (create_time=? AND local_id>?)))")
                arguments += [after[0], after[0], after[1]]
            return (f"SELECT CASE WHEN {TIME_VALID} THEN create_time END,local_id FROM " + quoted
                    + (" WHERE " + " AND ".join(clauses) if clauses else "") + order, (*arguments, limit))
        return ("ascending", schema.relative_path, table, tuple(where), tuple(params)), statement

    def _invalid_keys(self, schema, table, where, params, descending, start, lower, upper, batch_size):
        later, order = ("<", "DESC") if descending else (">", "ASC")
        quoted = schema.quote_table(table)

        def statement(after, limit):
            clauses = ["NOT " + TIME_VALID] + where + ([f"local_id{later}?"] if after is not None else [])
            arguments = params + ([after[1]] if after is not None else [])
            return ("SELECT NULL,local_id FROM " + quoted + " WHERE " + " AND ".join(clauses)
                    + f" ORDER BY local_id {order} LIMIT ?", (*arguments, limit))
        stream = ("invalid", schema.relative_path, table, descending, tuple(where), tuple(params))
        yield from self._kept_keys(schema, table, stream, descending, BEGIN, statement, batch_size)

    def messages_at(self, schema, table, username, local_ids):
        """Decode the given rows of one message table; returns {local_id: Message} for rows that still exist.

        Rows are read 200 at a time. A batch over the reader's 8 MiB result limit is split in half and
        read again, so only a single row that is itself too large raises result_too_large.
        """
        self.identities.add_conversation(schema.database_id, table, username)
        found = {}
        ids = sorted({i for i in local_ids if type(i) is int})
        pending = [ids[i:i + 200] for i in range(0, len(ids), 200)]
        quoted = schema.quote_table(table)
        with self._open(schema.relative_path) as reader:
            while pending:
                chunk = pending.pop(0)
                try:
                    with reader.transaction() as tx:
                        rows = tx.query("SELECT " + self._message_columns(schema, table) + " FROM " + quoted
                                        + " WHERE local_id IN (" + ",".join("?" for _ in chunk) + ")", tuple(chunk), max_rows=200)
                        messages = self._decode_rows(tx, schema, table, username, rows) if rows else []
                except BridgeError as error:
                    if error.code != "result_too_large" or len(chunk) == 1:
                        raise
                    pending[:0] = [chunk[:len(chunk) // 2], chunk[len(chunk) // 2:]]
                    continue
                for message in messages:
                    if message.reply:
                        message = replace(message, reply=self._resolve_reply(message.reply, username))
                    found[int(message.source.local_id)] = message
        return found

    def payloads_at(self, schema, table, local_ids):
        """{local_id: the payload bytes of the row} for the given rows of one message table that still exist.

        zstd is removed as decode_message does and nothing else is changed. For a payload that decode_payload
        refuses, the value is what readable_payload still gives, which can be None. Rows are read 200 at a time, and a batch over the reader's result limit is split in
        half and read again, as messages_at does; only a single row that is itself too large raises
        result_too_large.
        """
        from .messages import decode_payload, readable_payload
        found = {}
        ids = sorted({i for i in local_ids if type(i) is int})
        pending = [ids[i:i + 200] for i in range(0, len(ids), 200)]
        quoted = schema.quote_table(table)
        with self._open(schema.relative_path) as reader:
            while pending:
                chunk = pending.pop(0)
                try:
                    with reader.transaction() as tx:
                        rows = tx.query("SELECT local_id,CAST(message_content AS BLOB) AS content,WCDB_CT_message_content AS flag FROM "
                                        + quoted + " WHERE local_id IN (" + ",".join("?" for _ in chunk) + ")", tuple(chunk), max_rows=200)
                except BridgeError as error:
                    if error.code != "result_too_large" or len(chunk) == 1:
                        raise
                    pending[:0] = [chunk[:len(chunk) // 2], chunk[len(chunk) // 2:]]
                    continue
                for row in rows:
                    try:
                        found[row["local_id"]] = decode_payload(row["content"], row["flag"])
                    except BridgeError:
                        found[row["local_id"]] = readable_payload(row["content"], row["flag"])
            self.observations[schema.database_id] = now_utc()
        return found

    def message_payload(self, schema, table, username, local_id):
        """The decoded payload bytes of one message row, or None when the row is gone.

        zstd is removed as decode_message does. In a group, a leading "sender:\n" prefix that names the
        row's own sender is stripped. Raises the decode_payload codes for a malformed payload.
        """
        from .messages import decode_payload
        with self._open(schema.relative_path) as reader, reader.transaction() as tx:
            rows = tx.query("SELECT CAST(m.message_content AS BLOB) AS content,m.WCDB_CT_message_content AS flag,n.user_name AS sender "
                            "FROM " + schema.quote_table(table) + " m LEFT JOIN Name2Id n ON n.rowid=m.real_sender_id "
                            "WHERE m.local_id=?", (int(local_id),), max_rows=1)
            self.observations[schema.database_id] = now_utc()
        if not rows:
            return None
        data = decode_payload(rows[0]["content"], rows[0]["flag"])
        sender = rows[0]["sender"]
        if username.endswith("@chatroom") and isinstance(sender, str) and sender and data.startswith(sender.encode() + b":\n"):
            data = data[len(sender.encode()) + 2:]
        return data

    def shard_names(self, schema):
        """{Name2Id rowid: username} of one shard; message senders point at these rows."""
        names = {}
        for row in self._rows(schema.relative_path, "Name2Id"):
            value = row["user_name"]
            if isinstance(value, str) and value and "\0" not in value:
                names[row["bridge_rowid"]] = value
        return names

    def bind_text_index(self):
        """Bind WeChat's message_fts.db for search; returns its status and never fails the adapter.

        Status: available, not_present, key_missing, busy, unsupported_schema or unreadable. A problem
        leaves search unavailable and changes nothing else. call_timeout propagates.
        """
        if self._text_index_status is not None:
            return self._text_index_status
        db = next((d for d in self.inventory.databases if d.relative_path == TEXT_INDEX_DB), None)
        status = "not_present" if db is None else TEXT_INDEX_STATUSES.get(
            next((c.status for c in self.coverage.databases if c.database_id == db.database_id), ""), "unreadable")
        entry = next((e for e in self.coverage.verified_entries if db and e.database_id == db.database_id
                      and e.relative_path == db.relative_path), None)
        if status == "available" and entry is None:
            status = "key_missing"
        if status == "available":
            try:
                reader = open_source(db, entry.raw_key, config=self.config, profile=entry.profile)
            except BridgeError as error:
                if error.code == "call_timeout":
                    raise
                status = "busy" if error.code in ("source_busy", "query_timeout") else "unreadable"
            else:
                try:
                    schema = read_schema(reader)
                except BridgeError as error:
                    reader.close()
                    if error.code == "call_timeout":
                        raise
                    status = "busy" if error.code in ("source_busy", "query_timeout") else "unreadable"
                else:
                    tables = tuple(sorted(t.name for t in schema.tables if TEXT_INDEX_TABLE.fullmatch(t.name)))
                    names = schema.table("name2id")
                    # Every content table must have the expected shape: searching only some would miss messages silently.
                    if (not tables or any(not schema.table(t).has_rowid or not schema.table(t).has(TEXT_INDEX_COLUMNS) for t in tables)
                            or not names or not names.has({"username": "TEXT"}) or not names.has_rowid):
                        reader.close()
                        status = "unsupported_schema"
                    else:
                        self._readers[TEXT_INDEX_DB] = reader
                        self.schema_versions[TEXT_INDEX_DB] = schema.schema_version
                        self._text_index = (db, schema, tables)
        self._text_index_status = status
        return status

    def text_index_names(self):
        """{name2id rowid: username} of WeChat's text index; needs bind_text_index() == available."""
        db, schema, _ = self._text_index
        names = {}
        for row in self._index_rows(db, schema, "name2id", "username"):
            if isinstance(row["username"], str) and row["username"] and "\0" not in row["username"]:
                names[row["bridge_rowid"]] = row["username"]
        return names

    def _index_rows(self, db, schema, table, columns, where="", params=()):
        cursor = None
        reader = self._readers[TEXT_INDEX_DB]
        while True:
            with reader.transaction() as tx:
                rows = tx.query("SELECT rowid AS bridge_rowid," + columns + " FROM " + schema.quote_table(table) + " WHERE "
                                + ("rowid>?" if cursor is not None else "1") + where + " ORDER BY rowid LIMIT 200",
                                ((cursor,) if cursor is not None else ()) + tuple(params), max_rows=200)
                self.observations[db.database_id] = now_utc()
            yield from rows
            if len(rows) < 200:
                return
            cursor = rows[-1]["bridge_rowid"]

    @staticmethod
    def _row_identity(tx, schema, table, rowid):
        """(local_id, session, sender, create_time) of the text-index row at rowid, or None when there is none."""
        rows = tx.query("SELECT c1,c4,c5,c6 FROM " + schema.quote_table(table) + " WHERE rowid=?", (rowid,), max_rows=1)
        return (rows[0]["c1"], rows[0]["c4"], rows[0]["c5"], rows[0]["c6"]) if rows else None

    def text_index_bounds(self):
        """{content table: (largest rowid, _row_identity of that row), or None when it is empty} of WeChat's text
        index, in one read transaction."""
        db, schema, tables = self._text_index
        found = {}
        with self._readers[TEXT_INDEX_DB].transaction() as tx:
            for table in tables:
                high = tx.query("SELECT max(rowid) AS high FROM " + schema.quote_table(table), max_rows=1)[0]["high"]
                found[table] = None if high is None else (high, self._row_identity(tx, schema, table, high))
            self.observations[db.database_id] = now_utc()
        return found

    def text_index_rows_at(self, places):
        """{content table: _row_identity of the row at that rowid, or None when it is gone}.

        places maps content tables to rowids (a scan's place). One read transaction, one statement per table.
        """
        db, schema, tables = self._text_index
        with self._readers[TEXT_INDEX_DB].transaction() as tx:
            found = {table: self._row_identity(tx, schema, table, rowid) if table in tables else None
                     for table, rowid in places.items()}
            self.observations[db.database_id] = now_utc()
        return found

    def _window(self, schema, table, above, bound):
        """(last rowid, rows, _row_identity of the last row) of the next TEXT_INDEX_WINDOW rows above `above`
        (None: from the start), up to bound, in one read transaction."""
        clauses, values = (["rowid>?"], [above]) if above is not None else ([], [])
        if bound is not None:
            clauses, values = clauses + ["rowid<=?"], values + [bound]
        with self._readers[TEXT_INDEX_DB].transaction() as tx:
            row = tx.query("SELECT max(r) AS e,count(*) AS n FROM (SELECT rowid AS r FROM " + schema.quote_table(table)
                           + (" WHERE " + " AND ".join(clauses) if clauses else "") + " ORDER BY rowid LIMIT ?)",
                           tuple(values) + (TEXT_INDEX_WINDOW,), max_rows=1)[0]
            identity = None if row["e"] is None else self._row_identity(tx, schema, table, row["e"])
        return row["e"], row["n"], identity

    def text_index_rows(self, *, sessions=None, senders=None, lower=None, upper=None, type_sql=None, after=None, upto=None,
                        terms=None):
        """Yield text-index rows: whole text, local_id, raw type, session and sender rows and create_time.

        Filters run in SQL. sessions and senders are name2id rowids (an empty tuple yields nothing),
        lower and upper bound create_time in seconds, type_sql is a RAW_TYPE_SQL predicate. Rows come in
        rowid order per content table. after (None by default: no change) maps a content table to the
        highest rowid already read, so a scan resumes above it, and each row then also names its content
        table (bridge_table) beside its rowid (bridge_rowid). Both are in-memory scan progress only: they
        never go into a cursor, a result, an error or a log. upto (None: no bound) maps each content table to
        the largest rowid to read (text_index_bounds); a table whose bound is None is not read.
        terms (None: every row) keeps only the rows whose whole text holds one of these strings
        (search/tokenize.filter_terms), so SQL drops rows that cannot match before Python decodes them; a row
        longer than TEXT_INDEX_FILTER_BYTES // len(terms) bytes is kept without the check. Such a
        read covers TEXT_INDEX_WINDOW rows of a table at a time, so each statement stays short, and after each
        window yields a mark {bridge_table, bridge_rowid: the last rowid it covered, bridge_mark: the number of
        rows it covered, bridge_at: _row_identity of that last row, read before the window's rows}, so a scan
        keeps its place when no row passed. Use terms only with after.
        """
        if sessions == () or senders == ():
            return
        db, schema, tables = self._text_index
        where, params = ["typeof(c0)='text'", "typeof(c1)='integer'", "typeof(c4)='integer'"], []
        for column, values in (("c4", sessions), ("c5", senders)):
            if values is not None:
                where.append(column + " IN (" + ",".join("?" for _ in values) + ")"); params += list(values)
        for value, operator in ((lower, ">="), (upper, "<=")):
            if value is not None:
                where.append("typeof(c6)='integer' AND c6" + operator + "?"); params.append(value)
        if type_sql is not None:
            where.append("(" + type_sql.replace("local_type", "c3") + ")")
        if terms:
            # CASE is documented to stop at its first true WHEN: a long row costs no instr() call, and a short row
            # none after its first match. (An OR chain inside one CASE branch ran every instr() on SQLite 3.53.)
            where.append("CASE WHEN length(CAST(c0 AS BLOB))>? THEN 1" + "".join(" WHEN instr(c0,?)>0 THEN 1" for _ in terms)
                         + " ELSE 0 END")
            params += [TEXT_INDEX_FILTER_BYTES // len(terms), *terms]
        columns = (f"substr(c0,1,{TEXT_INDEX_PREFIX}) AS text,length(c0) AS text_length,c1 AS local_id,c3 AS local_type,"
                   "c4 AS session,c5 AS sender,c6 AS create_time")
        reader = self._readers[TEXT_INDEX_DB]

        def rows(table, above, bound):
            clauses, values = where + (["rowid>?"] if above is not None else []), params + ([above] if above is not None else [])
            if bound is not None:
                clauses, values = clauses + ["rowid<=?"], values + [bound]
            for row in self._index_rows(db, schema, table, columns, " AND " + " AND ".join(clauses), values):
                if after is not None:
                    row["bridge_table"] = table
                if row["text_length"] > TEXT_INDEX_PREFIX:
                    with reader.transaction() as tx:
                        row["text"] = tx.query("SELECT c0 FROM " + schema.quote_table(table) + " WHERE rowid=?",
                                               (row["bridge_rowid"],), max_rows=1)[0]["c0"]
                yield row
        for table in tables:
            above, bound = (after or {}).get(table), None if upto is None else upto.get(table)
            if upto is not None and bound is None:
                continue
            if not terms:
                yield from rows(table, above, bound)
                continue
            while (window := self._window(schema, table, above, bound))[0] is not None:
                yield from rows(table, above, window[0])
                yield {"bridge_table": table, "bridge_rowid": window[0], "bridge_mark": window[1], "bridge_at": window[2]}
                above = window[0]

    def _resolve_reply(self, reply, username):
        from .replies import resolve_replies
        if reply.target_server_id is None or reply.resolution_status == "unsupported":
            return reply
        # Candidates are only matched, never trusted: several matches stay ambiguous in resolve_replies.
        server = int(reply.target_server_id)
        if not -(1 << 63) <= server < (1 << 63):
            return reply
        candidates = []
        for schema, table in self._message_tables(username):
            with self._open(schema.relative_path) as reader, reader.transaction() as tx:
                rows = tx.query("SELECT local_id FROM " + schema.quote_table(table) + " WHERE server_id=? ORDER BY local_id LIMIT 2", (server,), max_rows=2)
                self.observations[reader.db.database_id] = now_utc()
                for row in rows:
                    source = SourceRef(reader.db.account_id, reader.db.database_id, table, str(row["local_id"]))
                    candidates.append(self.identities.message_id(source))
        key = (reply.account_id, reply.conversation_id, reply.target_server_id)
        return resolve_replies((reply,), {key: tuple(candidates)})[0]

    @staticmethod
    def _notice_prefix_usernames(tx, rows):
        """Name2Id usernames of this shard that open a system notice as a "name:\\n" prefix."""
        from .messages import LEADING, MAX_NOTICE_PREFIXES, MAX_NOTICE_TEXT, decode_payload, payload_text
        prefixes = set()
        for row in rows:
            if row["local_type"] == 10000:
                try:
                    body = payload_text(decode_payload(row["message_content"], row["WCDB_CT_message_content"]))
                except BridgeError:
                    continue
                # The decoder strips up to MAX_NOTICE_PREFIXES "name:\n" lines one after another.
                for _ in range(MAX_NOTICE_PREFIXES):
                    head, sep, body = body.lstrip(LEADING).partition(":\n")
                    if not sep or not head or len(head) > MAX_NOTICE_TEXT:
                        break
                    prefixes.add(head)
        if not prefixes:
            return frozenset()
        found = tx.query("SELECT DISTINCT user_name FROM Name2Id WHERE user_name IN (" + ",".join("?" for _ in prefixes) + ")",
                         tuple(sorted(prefixes)), max_rows=len(prefixes))
        return frozenset(r["user_name"] for r in found)

    @staticmethod
    def _message_columns(schema, table):
        columns = "local_id,server_id,local_type,real_sender_id,create_time,CAST(message_content AS BLOB) AS message_content,WCDB_CT_message_content"
        if "packed_info_data" in dict(schema.table(table).columns):
            columns += ",packed_info_data"
        return columns

    def _decode_rows(self, tx, schema, table, username, rows):
        """Decode message rows of one table inside the caller's transaction; replies are resolved by the caller."""
        from .messages import decode_message
        observed = now_utc()
        self.observations[schema.database_id] = observed
        sender_ids = tuple(sorted({r["real_sender_id"] for r in rows if type(r["real_sender_id"]) is int}))
        for sender_id in sender_ids:
            self.identities.clear_sender(schema.database_id, sender_id)
        for start in range(0, len(sender_ids), 200):
            chunk = sender_ids[start:start + 200]
            senders = tx.query("SELECT rowid,user_name FROM Name2Id WHERE rowid IN (" + ",".join("?" for _ in chunk) + ")", chunk, max_rows=200)
            for sender in senders:
                value = sender["user_name"]
                if isinstance(value, str) and value and "\0" not in value:
                    self.identities.add_sender(schema.database_id, sender["rowid"], value)
        shard_usernames = self._notice_prefix_usernames(tx, rows) if username.endswith("@chatroom") else frozenset()
        messages = []
        for row in rows:
            server = str(row["server_id"]) if row["server_id"] else None
            source = SourceRef(self.inventory.account_id, schema.database_id, table, str(row["local_id"]), server, observed)
            messages.append(decode_message(row | {"timestamp_unit": "seconds", "bridge_shard_usernames": shard_usernames},
                                           source, self.identities))
        return messages

    def attachment_refs(self, message):
        """Attachment references for one message; unmapped ones stay explicit."""
        from ..attachments.mapping import attachment_refs
        return attachment_refs(self, message)
