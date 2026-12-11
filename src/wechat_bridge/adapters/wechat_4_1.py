"""Explicit column mappings observed on 4.1.15 builds 270102 and 270135 and 4.2.0 build 270348.

Source usernames and membership come from structured records. Unknown formats
retain diagnostics rather than inferred relationships.
"""
from array import array
from contextlib import contextmanager
import weakref
import hashlib
import heapq
from itertools import islice
import json
import re
from dataclasses import replace

from ..core.clock import now_utc
from ..core.config import Config, read_private_json, write_private_json
from ..core.errors import BridgeError
from ..core.validate import require_int_range
from ..source.discovery import discover, MESSAGE_SHARD
from ..source.keys import load_manifest, verify_keys
from ..source.reader import open_source
from ..source.release import INFO_PLIST, SUPPORTED_RELEASES, read_installed_release
from .identity import IdentityLookup, load_identity_key
from .models import Contact, Conversation, Membership, SourceRef
from .schema import SchemaDescriptor, MSG_TABLE, inspect_schema
from .wire import parse_fields

ADAPTER_VERSION = "wechat-4.1.15-4.2.0-270102-270135-270348-v4"
# SUPPORTED_RELEASES (source/release.py) binds each accepted build to its exact version string.
SUPPORTED_BUILDS = frozenset(SUPPORTED_RELEASES)
# A build missing from SUPPORTED_RELEASES is accepted provisionally only when its
# version is 4.x.y, the strict checks in select_adapter pass with parse_status
# ok, every table name in the required databases and every interpreted table
# shape already appear in the schemas recorded by the last successful open. The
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
# added one without moving the data the bridge reads. If sessions moved to a new table, a new chat's message
# table would map to no conversation and the import would still fail (message_table_mapping_incomplete). A new
# table in any other required database, a table named like a message table or like SessionTable, and any
# change to an interpreted table still refuse. An ignored table stays out of the saved schema record, so later
# provisional opens find and report it again (until a listed build records it), and versions without this
# rule still refuse it.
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
TIME_SORT = f"(CASE WHEN {TIME_VALID} THEN create_time ELSE 0 END)"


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
    return not name.startswith("msg") and not any(name.startswith(stem) for stem in stems)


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


def open_adapter(config: Config, *, build: str | None = None):
    """Discover, verify the saved keys and return a bound adapter; never runs setup or touches WeChat.

    An installed build missing from SUPPORTED_RELEASES is tried provisionally (see
    PROVISIONAL_VERSION); setup and schema failures on that path raise
    unsupported_build with a redacted reason (PROVISIONAL_REFUSALS), so an unlisted
    build never leads to setup. An explicit build argument is allowlist-only.
    Raises setup_required, key_coverage_incomplete, unsupported_build or source_version_unavailable.
    """
    if build is not None:
        return _open_adapter(config, build)
    build, version = read_installed_release(INFO_PLIST)
    if not isinstance(build, str) or not isinstance(version, str):
        raise BridgeError("unsupported_build")
    if build in SUPPORTED_RELEASES:
        if SUPPORTED_RELEASES[build] != version:
            raise BridgeError("unsupported_build")
        return _open_adapter(config, build)
    if not PROVISIONAL_VERSION.fullmatch(version) or not PROVISIONAL_BUILD.fullmatch(build):
        raise BridgeError("unsupported_build", reason="invalid_version")
    recorded = _recorded_signature(config)
    try:
        return _open_adapter(config, build, provisional_version=version, recorded=recorded)
    except BridgeError as error:
        if error.code in PROVISIONAL_REFUSALS:
            raise BridgeError("unsupported_build", reason=PROVISIONAL_REFUSALS[error.code]) from None
        raise


def _open_adapter(config: Config, build: str, *, provisional_version: str | None = None, recorded: set | None = None):
    inventory = discover(config)
    path = config.state_dir / "keys.json"
    if not path.exists():
        raise BridgeError("setup_required")
    coverage = verify_keys(inventory, load_manifest(path), config)
    if not coverage.ready:
        raise BridgeError("key_coverage_incomplete")
    owners = {d.database_id: d.relative_path for d in inventory.databases}
    entries = {e.database_id: e for e in coverage.verified_entries if owners.get(e.database_id) == e.relative_path}
    schemas = []
    for db in inventory.databases:
        if db.required:
            key = entries[db.database_id]
            with open_source(db, key.raw_key, config=config, profile=key.profile) as reader:
                schemas.append(inspect_schema(reader))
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
    adapter._dbs = {d.relative_path: d for d in inventory.databases if d.required}
    adapter.identities = IdentityLookup(inventory.account_id, load_identity_key(config))
    # Counts only: a table name could be derived from private data.
    adapter.ignored_new_tables = {path: sum(1 for p, _ in ignored if p == path)
                                  for path in sorted({p for p, _ in ignored})}
    records = []
    for schema in schemas:
        record = schema.private_dict()
        if any(path == record["relative_path"] for path, _ in ignored):
            record["tables"] = [t for t in record["tables"] if (record["relative_path"], t["name"]) not in ignored]
        records.append(record)
    write_private_json(config.state_dir / "adapter-schemas.json", {"version": 1, "adapter_version": adapter.version,
                       "schemas": records})
    return adapter


# Sort keys pack (time valid, time, local_id) into one int so the pass-1 sort
# needs no tuples. Valid times map to 1..MAX_TIME-MIN_TIME+1 (under 2**39) and
# every invalid time to 0, which equals SQL ordering on (valid, sort); local_id
# is offset into an unsigned 64-bit field.
_ID_BITS = 64
_ID_OFFSET = 1 << 63
_ID_MASK = (1 << _ID_BITS) - 1


def _pack_order_key(valid, sort, local_id):
    if type(local_id) is not int or not -_ID_OFFSET <= local_id < _ID_OFFSET:
        raise BridgeError("source_identity_invalid")
    time_key = sort - MIN_TIME + 1 if valid == 1 else 0
    return (time_key << _ID_BITS) | (local_id + _ID_OFFSET)


def _unpack_local_id(key):
    return (key & _ID_MASK) - _ID_OFFSET


# Compact pass-1 keys: (time key << 24) | rank, where rank is the row's position
# in local_id order. The time key is under 2**39, so a key fits a signed int64
# and the keys live in an array("q") at 8 bytes per row. Ties on the time key
# sort by rank, which is local_id order. Tables of 2**24 rows or more use the
# Python-int keys above.
_RANK_BITS = 24
_RANK_MASK = (1 << _RANK_BITS) - 1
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


class Wechat41Adapter:
    """Maps WeChat 4.1.15 and 4.2.0 tables to archive records. Reads are bounded and read-only; callers use open_adapter."""
    version = ADAPTER_VERSION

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
        # One open reader per relative path, reused for every read of this adapter.
        self._readers = {}
        self._finalizer = weakref.finalize(self, _close_readers, self._readers)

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
            self._readers[relative] = reader
        yield reader

    def close(self):
        """Close every cached source reader; safe to call twice. A later read reopens."""
        _close_readers(self._readers)

    def __enter__(self): return self
    def __exit__(self, *args): self.close()

    def _rows(self, relative, table, *, where="", params=()):
        quoted = self._schemas[relative].quote_table(table)
        # Conditions are internal literals; source values are always bound.
        # Keyset paging on rowid in 100-row transactions keeps each read short and bounded.
        cursor = None
        with self._open(relative) as reader:
            while True:
                with reader.transaction() as tx:
                    condition = "rowid>?" if cursor is not None else "1"
                    values = (cursor, *params) if cursor is not None else params
                    rows = tx.query(f"SELECT rowid AS bridge_rowid,* FROM {quoted} WHERE {condition} " + where + " ORDER BY rowid LIMIT 100", values, max_rows=100)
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
        for row in self._rows("contact/contact.db", "contact"):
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
            index = tuple((row["bridge_rowid"], row["username"]) for row in self._rows("contact/contact.db", "chat_room"))
            ids = {}
            for rowid, username in index:
                ids.setdefault(username, []).append(rowid)
            self._room_index, self._room_ids = index, ids
        return self._room_index

    def _conversation_usernames(self):
        """Raw usernames that can name a conversation: SessionTable plus chat_room."""
        usernames = {row["username"] for row in self._rows("session/session.db", "SessionTable")}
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
            for row in (self._rows(relative, table) if table == "SessionTable"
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
        from .messages import decode_payload, payload_text
        prefixes = set()
        for row in rows:
            if row["local_type"] == 10000:
                try:
                    head, sep, _ = payload_text(decode_payload(row["message_content"], row["WCDB_CT_message_content"])).partition(":\n")
                except BridgeError:
                    continue
                if sep and head:
                    prefixes.add(head)
        if not prefixes:
            return frozenset()
        found = tx.query("SELECT DISTINCT user_name FROM Name2Id WHERE user_name IN (" + ",".join("?" for _ in prefixes) + ")",
                         tuple(sorted(prefixes)), max_rows=len(prefixes))
        return frozenset(r["user_name"] for r in found)

    def _message_stream(self, schema, table, username, batch_size):
        """Yield one table's messages ordered by (time valid, time, local_id) in two passes.

        Pass 1 pages the sort keys with a keyset on local_id (the rowid alias), so no
        page scans or sorts the whole table. Pass 2 reads full rows by sorted id in
        batch_size slices. Rows added after pass 1 are not seen and deleted ones are
        skipped; the importer's source fingerprint rejects a source that moved.
        Every yield happens outside a transaction, so other reads may use the reader.
        """
        from .messages import decode_message
        self.identities.add_conversation(schema.database_id, table, username)
        quoted = schema.quote_table(table)
        columns = "local_id,server_id,local_type,real_sender_id,create_time,CAST(message_content AS BLOB) AS message_content,WCDB_CT_message_content," + TIME_VALID + " AS bridge_time_valid," + TIME_SORT + " AS bridge_time_sort"
        if "packed_info_data" in dict(schema.table(table).columns):
            columns += ",packed_info_data"
        ids = self._sorted_message_ids(schema, quoted)
        with self._open(schema.relative_path) as reader:
            while wanted := list(islice(ids, batch_size)):
                with reader.transaction() as tx:
                    found = tx.query("SELECT " + columns + " FROM " + quoted + " WHERE local_id IN (" + ",".join("?" for _ in wanted) + ")", tuple(wanted), max_rows=batch_size)
                    observed = now_utc()
                    self.observations[schema.database_id] = observed
                    by_id = {r["local_id"]: r for r in found}
                    rows = [by_id[i] for i in wanted if i in by_id]
                    sender_ids = tuple(sorted({r["real_sender_id"] for r in rows if type(r["real_sender_id"]) is int}))
                    if sender_ids:
                        for sender_id in sender_ids:
                            self.identities.clear_sender(schema.database_id, sender_id)
                        senders = tx.query("SELECT rowid,user_name FROM Name2Id WHERE rowid IN (" + ",".join("?" for _ in sender_ids) + ")", sender_ids, max_rows=batch_size)
                        for sender in senders:
                            value = sender["user_name"]
                            if isinstance(value, str) and value and "\0" not in value:
                                self.identities.add_sender(schema.database_id, sender["rowid"], value)
                    shard_usernames = self._notice_prefix_usernames(tx, rows) if username.endswith("@chatroom") else frozenset()
                for row in rows:
                    server = str(row["server_id"]) if row["server_id"] else None
                    source = SourceRef(reader.db.account_id, schema.database_id, table, str(row["local_id"]), server, observed)
                    message = decode_message(row | {"timestamp_unit": "seconds", "bridge_shard_usernames": shard_usernames},
                                             source, self.identities)
                    if message.reply:
                        message = replace(message, reply=self._resolve_reply(message.reply, username))
                    yield message

    def _sorted_message_ids(self, schema, quoted):
        """Pass 1: iterate the local_ids of one message table in (time valid, time, local_id) order.

        Reads 200 keys per short transaction with a keyset on local_id. Keeps two
        int64 arrays (ids in local_id order and packed sort keys), about 16 bytes
        per row, and merges sorted chunks lazily.
        """
        ids, keys = array("q"), array("q")
        cursor = None
        with self._open(schema.relative_path) as reader:
            while True:
                condition = "1" if cursor is None else "local_id>?"
                values = () if cursor is None else (cursor,)
                with reader.transaction() as tx:
                    rows = tx.query("SELECT local_id," + TIME_VALID + " AS bridge_time_valid," + TIME_SORT + " AS bridge_time_sort FROM " + quoted
                                    + " WHERE " + condition + " ORDER BY local_id LIMIT 200", values, max_rows=200)
                    self.observations[schema.database_id] = now_utc()
                if not rows:
                    break
                for row in rows:
                    if type(row["local_id"]) is not int:
                        raise BridgeError("source_identity_invalid")
                    time_key = row["bridge_time_sort"] - MIN_TIME + 1 if row["bridge_time_valid"] == 1 else 0
                    keys.append((time_key << _RANK_BITS) | (len(ids) & _RANK_MASK))
                    ids.append(row["local_id"])
                cursor = rows[-1]["local_id"]
        if len(ids) > _RANK_MASK:
            # Ranks no longer fit 24 bits: rebuild full Python-int keys for this rare table size.
            wide = sorted(_pack_order_key((k >> _RANK_BITS) != 0, (k >> _RANK_BITS) + MIN_TIME - 1, i) for k, i in zip(keys, ids))
            del keys
            return (_unpack_local_id(k) for k in wide)
        return (ids[k & _RANK_MASK] for k in sorted_int64(keys))

    def message_batches(self, conversation_id, *, batch_size=50):
        """Yield tuples of at most batch_size messages merged across shards in a stable order.

        Raises invalid_limit or conversation_has_no_local_message_table.
        """
        require_int_range(batch_size, 1, 200, "invalid_limit")  # source read batch, not the API record limit
        username = self.conversation(conversation_id).source_username
        tables = tuple(self._message_tables(username))
        if not tables:
            raise BridgeError("conversation_has_no_local_message_table")
        streams = [self._message_stream(s, t, username, batch_size) for s, t in tables]
        batch = []
        try:
            ordered = heapq.merge(*streams, key=lambda m: (int(m.utc_timestamp is not None), int(m.source_timestamp) if m.utc_timestamp is not None else 0, m.source.database_id, m.source.table, int(m.source.local_id)))
            for message in ordered:
                batch.append(message)
                if len(batch) == batch_size:
                    yield tuple(batch); batch = []
            if batch:
                yield tuple(batch)
        finally:
            for stream in streams:
                stream.close()

    def attachment_refs(self, message):
        """Attachment references for one message; unmapped ones stay explicit."""
        from ..attachments.mapping import attachment_refs
        return attachment_refs(self, message)
