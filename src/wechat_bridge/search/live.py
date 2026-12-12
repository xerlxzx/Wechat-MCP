"""Live bounded queries answered from WeChat's databases at call time; no archive, and no write to the .db files (a read-only open can leave -wal and -shm companion files).

Adapted from github.com/ethanyzhang/Wechat-MCP (MIT).

One adapter, with its open read-only connections, serves the calls of the process. Before each call it is
checked (Wechat41Adapter.is_current): the database files, their inodes and salts, the saved keys and other
private state, the installed build and the schema version of every open connection must be as they were when
it opened. A difference or an error in the check makes the call open a fresh adapter, which takes over the
idle connections of unchanged files; a failure that points at the source closes the adapter and every
connection, so a retry opens every file again. So new shards, tables and replaced databases are seen at
once. Message data needs no check: each read transaction of a WAL reader sees the latest commit. In-memory
caches (never on disk) map opaque IDs back to source rows and hold contacts, conversations and other
per-database reads. Each cache is keyed by the stat signature of exactly the databases it was built from;
the conversation list keys on the SessionTable rows that name the chats instead of session.db's stat (_people).
A cache hit is only a candidate: the row is decoded and its ID recomputed before it is returned, and a miss
rebuilds the affected index once before any *_not_found. A rebuild goes into a separate object, so the old
index keeps answering until it completes. A build cut by the call budget keeps its progress, the call ends
with index_building, and the next identical call continues it. Every page has a byte bound; scans in a fixed
order stop early near the call deadline and return a partial page with scan_incomplete and a cursor at the
scan point.
"""
from array import array
from bisect import bisect_left, bisect_right
from contextlib import contextmanager
from dataclasses import asdict, fields
import hashlib
import inspect
import hmac
import heapq
from itertools import groupby
import json
import math
import os
import threading

from ..adapters.identity import StableIds, load_identity_key, stable_id
from ..adapters.models import SourceRef
from ..adapters.wechat_4_1 import ATTACHMENT_TYPE_SQL, MAX_TIME, MIN_TIME, NO_TIME, RAW_TYPE_SQL, TEXT_INDEX_DB, open_adapter
from ..adapters.wechat_4_1 import MAX_NAME_CHARACTERS
from ..attachments.models import AttachmentRef
from ..core import budget
from ..core.clock import now_utc
from ..core.config import Config
from ..core.errors import BridgeError
from ..core.limits import DEFAULT_RECORDS, MAX_CONTEXT_NEIGHBORS
from ..source.keys import KEY_ERRORS, VerificationCache, use_verification_cache
from .cursor import binding, decode_live_cursor, encode_live_cursor
from . import moments as feed
from .query import CONTENT_TRUST, MAX_QUERY_BYTES, attachment_availability, public_record, query_text, timestamp, valid_id, valid_limit
from .tokenize import filter_ready, filter_terms, normalize, source_offset

MESSAGE_TYPES = ('text', 'image', 'file', 'reply', 'unsupported', 'voice', 'video', 'system')
# Types that a search reads from the message tables, not from WeChat's text index, newest first.
SCAN_TYPES = ('system', 'pat')
# Types the decoder returns as 'unsupported': the filter matches them on the low 32 bits of the raw type.
UNDECODED_TYPES = {'voice': 34, 'video': 43}
MESSAGE_TYPES += ('pat',)
# Largest group of messages that share one sort value across a conversation's tables. Paging orders a group
# by message ID, so the group is held in memory; a larger group fails with timeline_tie_limit.
MAX_TIE_GROUP = 20000
# A forced rebuild round of an index that no call continued for this long starts again.
ROUND_SECONDS = 600.0
DECODE_BATCH = 50
# Upper bound of every ID with a given prefix, for a cursor that sits at a scan point and not at a record.
SCAN_POINT_FILL = 'f' * 48
CONTACT_DB, SESSION_DB = 'contact/contact.db', 'session/session.db'
# Ranked search keeps the candidates of its text-index scans in memory, so a scan cut by the call budget goes
# on in the next identical call and later pages rank without a new scan. At most SEARCH_SCANS scans are kept,
# least recently used dropped first (also while a scan grows), and together at most MAX_SEARCH_CANDIDATES candidates (about 400 bytes
# each, so about 40 MB). A single scan over that bound is dropped, and its search scans the message tables
# instead, newest first.
SEARCH_SCANS = 4
MAX_SEARCH_CANDIDATES = 100000
# A candidate scan reads at least this many index rows in each call before it stops near the deadline.
SEARCH_CHECK_ROWS = 200
# The SQL prefilter needs a table that costs about 0.15 s and 8 MB to build once per process. A scan that has
# fewer index rows than this to read does not build it: Python reads those rows in about the same time.
SEARCH_FILTER_MIN_ROWS = 20000
# Failures after which the kept adapter closes, so the next call (and the service's retry) opens a fresh one.
REOPEN_CODES = KEY_ERRORS | frozenset(('reader_closed', 'transaction_closed', 'nested_transaction', 'setup_required',
                                       'key_coverage_incomplete', 'unsupported_build'))


def reopen_after(error):
    """True when a failure can mean the source changed or a connection is unusable (any source_* code)."""
    return not isinstance(error, BridgeError) or error.code in REOPEN_CODES or error.code.startswith('source_')


RESOURCE_DB, HARDLINK_DB = 'message/message_resource.db', 'hardlink/hardlink.db'


def file_signature(adapter, relatives):
    """(path, database ID, inode, size, mtime of the .db and its -wal) of the named databases; reads no content."""
    root = adapter.config.account_root / 'db_storage'
    ids = {d.relative_path: d.database_id for d in adapter.inventory.databases}
    parts = []
    for relative in sorted(relatives):
        entry = [relative, ids.get(relative)]
        for suffix in ('', '-wal'):
            try:
                info = os.stat(root / (relative + suffix), follow_symlinks=False)
                entry.append((info.st_ino, info.st_size, info.st_mtime_ns))
            except FileNotFoundError:
                entry.append(None)
            except OSError:
                raise BridgeError('source_unreadable') from None
        parts.append(tuple(entry))
    return tuple(parts)


class _NotPlain(Exception):
    """A value that _plain does not copy exactly; the caller takes the JSON round trip instead."""


_FIELDS = {}


def _plain(value, records):
    """The JSON round trip of value for the types it is exact for: str, 64-bit int, bool, None, finite float, list,
    tuple, dict with str keys and (records=True) dataclass instances, which asdict would turn into dicts.
    Anything else raises _NotPlain."""
    kind = type(value)
    if kind is str or kind is bool or value is None:
        return value
    if kind is int:
        if not -(1 << 64) < value < (1 << 64):  # json.dumps refuses ints past Python's digit limit
            raise _NotPlain
        return value
    if kind is float:
        if value != value or value in (math.inf, -math.inf):
            raise _NotPlain
        return value
    if kind is list or kind is tuple:
        return [_plain(item, records) for item in value]
    if kind is dict:
        copy = {}
        for key, item in value.items():
            if type(key) is not str:
                raise _NotPlain
            copy[key] = _plain(item, records)
        return copy
    if records and hasattr(kind, '__dataclass_fields__'):
        names = _FIELDS.get(kind)
        if names is None:
            names = _FIELDS[kind] = tuple(f.name for f in fields(kind))
        return {name: _plain(getattr(value, name), records) for name in names}
    raise _NotPlain


def plain(record):
    """The record as JSON carries it (tuples become lists), so in-process results equal the wire.

    Copied directly when every value is a JSON type; anything else takes the JSON round trip, as before.
    """
    try:
        return _plain(record, False)
    except (_NotPlain, RecursionError):  # a nesting past the recursion limit takes the JSON path, as before
        return json.loads(json.dumps(record, ensure_ascii=False))


def plain_record(instance):
    """plain(asdict(instance)) for a dataclass instance, without the deep copy of asdict and the JSON round trip."""
    try:
        return _plain(instance, True)
    except (_NotPlain, RecursionError):
        return plain(asdict(instance))


def table_of(username):
    """WeChat's message table name for one conversation username."""
    return 'Msg_' + hashlib.md5(username.encode()).hexdigest()


def prefix(opaque_id):
    """The first 64 bits of an opaque ID's digest; equal IDs have equal prefixes, ordered like the IDs."""
    return int(opaque_id[-64:-48], 16)


def valid_time(value):
    return type(value) is int and MIN_TIME <= value <= MAX_TIME


def _public(record):
    """public_record without the cached search_text, which only filters by name."""
    return {k: v for k, v in public_record(record).items() if k != 'search_text'}


def _budget(items):
    total = 0
    for item in items:
        total += len(json.dumps(item, ensure_ascii=False).encode())
        if total > MAX_QUERY_BYTES:
            raise BridgeError('content_too_large')


# ---- unread counts, recency and recent_messages -----------------------------------------------------------------
# Adapted from github.com/ethanyzhang/Wechat-MCP (MIT).

# Message keys that one recent_messages call walks at most; then the page is partial (scan_incomplete).
MAX_RECENT_KEYS = 20000
# Session activity of a conversation without a SessionTable row: no unread count, no time, sorts last.
NO_ACTIVITY = (None, None, NO_TIME, ())


def _name(record):
    """The display name of a cached contact or conversation record, at most MAX_NAME_CHARACTERS; None when absent."""
    name = record.get('display_name') if record else None
    return name[:MAX_NAME_CHARACTERS] if isinstance(name, str) and name else None


def _activity_item(record, activity):
    """A public conversation item with unread_count and last_timestamp; codes say why a value is null.

    session_activity_unavailable is not an item code: the page carries it once (list_conversations).
    """
    unread, stamp, _, codes = activity
    codes = tuple(c for c in codes if c != 'session_activity_unavailable')
    item = _public(record) | {'unread_count': unread, 'last_timestamp': stamp}
    item['diagnostic_codes'] = list(dict.fromkeys((*item.get('diagnostic_codes', ()), *codes)))
    return item


class IdIndex:
    """64-bit ID prefixes to int values: a sorted base in two arrays plus an unsorted tail of recent additions.

    About 16 bytes per entry. A prefix can match several values; callers recompute the full ID. An index
    build adds to the tail and sorts once when it is read; a small tail is searched in place.
    """
    def __init__(self):
        self._keys, self._values = array('Q'), array('q')
        self._tail_keys, self._tail_values = array('Q'), array('q')

    def __len__(self):
        return len(self._keys) + len(self._tail_keys)

    def add(self, key, value):
        self._tail_keys.append(key)
        self._tail_values.append(value)

    def settle(self):
        """Sort a large tail into the base."""
        if len(self._tail_keys) > max(4096, len(self._keys) >> 4):
            self._merge()

    def _merge(self):
        if not self._tail_keys:
            return
        keys, values = self._keys + self._tail_keys, self._values + self._tail_values
        order = sorted(range(len(keys)), key=keys.__getitem__)
        self._keys, self._values = array('Q', [keys[i] for i in order]), array('q', [values[i] for i in order])
        self._tail_keys, self._tail_values = array('Q'), array('q')

    def get(self, key):
        self.settle()
        found, index = [], bisect_left(self._keys, key)
        while index < len(self._keys) and self._keys[index] == key:
            found.append(self._values[index]); index += 1
        at = -1
        try:
            while True:
                at = self._tail_keys.index(key, at + 1)
                found.append(self._tail_values[at])
        except ValueError:
            return found

    def items_from(self, key):
        """(prefix, value) pairs in prefix order from key on; the index must not change while iterating."""
        self._merge()
        for index in range(bisect_left(self._keys, key), len(self._keys)):
            yield self._keys[index], self._values[index]


class _Rows:
    """Locations of indexed message rows of one shard: (table position, local_id) per entry, appended only.

    ids maps an ID prefix to positions: message IDs, or for attachment rows the attachment IDs derived with
    the resource map in resources. A negative value -n is the location extra[n - 1], added for a resource
    row that appeared after its message was indexed. rebuilt_in and rebuilt_for name the call and the
    rebuild round in which a full build of these rows completed.
    """
    def __init__(self, database_id, resources=None):
        self.database_id = database_id
        self.signature = None
        self.tables, self.positions, self.high = [], {}, {}
        self.table_of, self.local_of = array('I'), array('q')
        self.ids, self.extra, self.resources = IdIndex(), [], resources
        self.unmapped = set()  # attachment rows kept without IDs: their table had no conversation when read
        self.rebuilt_in = self.rebuilt_for = None

    def table_position(self, table):
        if table not in self.positions:
            self.positions[table] = len(self.tables)
            self.tables.append(table)
        return self.positions[table]

    def append(self, table, local_id):
        self.table_of.append(self.table_position(table))
        self.local_of.append(local_id)
        return len(self.local_of) - 1

    def location(self, position):
        if position < 0:
            return self.extra[-position - 1]
        return self.tables[self.table_of[position]], self.local_of[position]


class LiveRepository:
    """Bounded read-only queries over WeChat's databases at call time; see the module docstring."""
    def __init__(self, config: Config, *, adapter_factory=None, on_call=None):
        self.config = config
        self._factory = adapter_factory or open_adapter
        # A factory that takes reuse= keeps the connections of unchanged files when the source changed (_open).
        self._reuses = 'reuse' in inspect.signature(self._factory).parameters
        # Called with the adapter at the start of every call (the service counts skipped shards with it).
        self._on_call = on_call
        # The adapter kept across calls; only an adapter with is_current() is kept (see _source).
        self._adapter = None
        self._key = load_identity_key(config)
        self._lock = threading.Lock()
        self._caches = {}
        # One token per call, and the forced rebuild round of each index kind (see _round).
        self._call, self._rounds = None, {}
        # The token of the last call that kept index or search scan progress for the next call (see _source).
        self._progress = None
        self._building = None  # the call whose index build or search scan is unfinished right now
        # Key verification results per database file, reused across calls (source/keys.py).
        self._verified = VerificationCache()
        self._hmac = {'account': None, 'contact': {}, 'conversation': {}}

    # ---- adapter and caches ---------------------------------------------------------------------------------

    @contextmanager
    def _locked(self):
        """Hold the repository lock; inside a call budget, wait at most the time left and raise source_busy."""
        if budget.deadline() is None:
            self._lock.acquire()
        elif not self._lock.acquire(timeout=max(budget.remaining(), 0.0)):
            raise BridgeError('source_busy')  # another call held the source for the rest of this call's budget
        try:
            yield
        finally:
            self._lock.release()

    def close(self):
        """Close the kept adapter and its connections; the next call opens a fresh one. Safe to call twice."""
        with self._lock:
            self._drop()

    def _drop(self):
        adapter, self._adapter = self._adapter, None
        if adapter is not None:
            adapter.close()

    def _open(self, old=None):
        """A freshly opened adapter, kept for later calls when it can check itself and is still current.

        old (optional) is the kept adapter that stopped being current: the open may take over its idle
        connections to unchanged files, and the rest close here.
        """
        try:
            with use_verification_cache(self._verified):
                adapter = self._factory(self.config, reuse=old) if old is not None and self._reuses else self._factory(self.config)
        except BridgeError as error:
            if error.code in KEY_ERRORS:
                self._verified.clear()
            raise
        finally:
            if old is not None:
                old.close()
        identities = getattr(adapter, 'identities', None)
        if identities is not None:
            # The per-username HMAC results depend only on account and key: keep them across adapters.
            if self._hmac['account'] != (identities.account_id, identities._key):
                self._hmac = {'account': (identities.account_id, identities._key), 'contact': {}, 'conversation': {}}
            identities._contact_ids, identities._conversation_ids = self._hmac['contact'], self._hmac['conversation']
        # Kept only if it can check itself and nothing changed while it opened; otherwise it serves this call only.
        if callable(getattr(adapter, 'is_current', None)) and adapter.is_current():
            self._adapter = adapter
        return adapter

    @contextmanager
    def _source(self):
        """The adapter for one call, under the repository lock: the kept one if it is still current, else a fresh one.

        A failure that can mean the source changed (reopen_after) closes it, so a retry opens a fresh adapter.
        An adapter that cannot check itself serves one call and closes, as every adapter did before.
        """
        with self._locked():
            self._call = object()
            adapter, old = self._adapter, None
            if adapter is not None and not adapter.is_current():
                old, adapter, self._adapter = adapter, None, None
            if adapter is None:
                adapter = self._open(old)
            else:
                adapter.begin_call()
            keep = adapter is self._adapter
            try:
                if self._on_call is not None:
                    self._on_call(adapter)
                yield adapter
            except BaseException as error:
                if isinstance(error, BridgeError) and error.code in KEY_ERRORS:
                    # A key that stopped opening its database must be verified again on the next call.
                    self._verified.clear()
                if reopen_after(error):
                    keep = False
                # The budget ran out inside an unfinished index build or search scan, after this call kept
                # progress: the next identical call continues it, so the caller repeats the call instead of
                # narrowing it. A timeout after every build completed stays call_timeout, so a busy chat that
                # adds a row before each call cannot turn a slow call into an endless repeat.
                if (isinstance(error, BridgeError) and error.code == 'call_timeout' and self._progress is self._call
                        and self._building is self._call):
                    raise BridgeError('index_building') from None
                raise
            finally:
                idle = getattr(adapter, 'idle', None)
                if not keep or (idle is not None and not idle()):
                    if adapter is self._adapter:
                        self._adapter = None
                    close = getattr(adapter, 'close', None)
                    if close is not None:
                        close()

    def _cached(self, name, signature, build):
        hit = self._caches.get(name)
        if hit is not None and hit[0] == signature:
            return hit[1]
        value = build()
        self._caches[name] = (signature, value)
        return value

    def _contacts(self, adapter):
        """Contact records sorted by ID, a display name per username and the chat_room index; keyed on contact.db."""
        def build():
            adapter._display_names = {}  # contacts() then skips its session.db read; names are collected here
            contacts, names = [], {}
            for contact in adapter.contacts():
                names[contact.source_username] = contact.display_name
                record = plain_record(contact)
                record['search_text'] = normalize(' '.join(record.get(f) or '' for f in ('display_name', 'nickname', 'remark')))
                contacts.append(record)
            adapter._room_index = adapter._room_ids = None
            adapter._rooms()
            contacts.sort(key=lambda r: r['contact_id'])
            return {'records': contacts, 'by_id': {r['contact_id']: r for r in contacts}, 'names': names,
                    'rooms': (adapter._room_index, adapter._room_ids), 'members': None}
        value = self._cached('contacts', file_signature(adapter, (CONTACT_DB,)), build)
        adapter._display_names = value['names']
        adapter._room_index, adapter._room_ids = value['rooms']
        if value['members'] is not None:
            adapter._room_members = value['members']
        return value

    def _people(self, adapter):
        """Contacts plus conversations.

        Conversations are keyed on contact.db, the identity of session.db and the SessionTable rows that name
        them (_session). A new message changes unread counts and times, which the activity read gives, but
        not these rows, so the list is not built again.
        """
        contacts = self._contacts(adapter)

        def build():
            adapter._conversations = None
            conversations = list(adapter.conversations())
            records = []
            for conversation in conversations:
                record = plain_record(conversation)
                record['search_text'] = normalize(record.get('display_name') or '')
                records.append(record)
            records.sort(key=lambda r: r['conversation_id'])
            grouped = {}
            for conversation in conversations:
                grouped.setdefault(conversation.conversation_id, []).append(conversation)
            return {'records': records, 'by_id': {r['conversation_id']: r for r in records}, 'grouped': grouped,
                    'tables': {table_of(c.source_username): c.source_username for c in conversations}}
        # session.db's database ID and file identity: a replaced file gives new source IDs even with the same rows.
        identity = [(d.database_id, d.file_identity) for d in adapter.inventory.databases if d.relative_path == SESSION_DB]
        key = (file_signature(adapter, (CONTACT_DB,)), identity, getattr(adapter, 'parse_status', None), self._session(adapter)[2])
        value = self._cached('conversations', key, build)
        adapter._conversations = value['grouped']
        return contacts, value

    def _keep_members(self, adapter):
        hit = self._caches.get('contacts')
        if hit is not None and getattr(adapter, '_room_members', None) is not None:
            hit[1]['members'] = adapter._room_members

    def _hardlinks(self, adapter):
        """Hand the cached hardlink maps to the adapter; _keep_hardlinks stores what the call built."""
        signature = file_signature(adapter, (HARDLINK_DB,))
        hit = self._caches.get('hardlinks')
        adapter._hardlink_maps = hit[1] if hit is not None and hit[0] == signature else None
        return signature

    def _keep_hardlinks(self, adapter, signature):
        if getattr(adapter, '_hardlink_maps', None) is not None:
            self._caches['hardlinks'] = (signature, adapter._hardlink_maps)

    @staticmethod
    def _shards(adapter):
        return list(adapter.message_shards())

    def _round(self, kind):
        """The token of the forced rebuild of every shard that a miss of one ID kind starts.

        Later calls resume the same round, so shards rebuilt in it are not rebuilt again; the caller ends
        the round when every shard is done. A round that no call continued for ROUND_SECONDS starts again.
        """
        token, used = self._rounds.get(kind, (None, 0.0))
        if token is None or budget.now() - used > ROUND_SECONDS:
            token = object()
        self._rounds[kind] = (token, budget.now())
        return token

    def _existing_rows(self, adapter, kind):
        """(schema, rows) of every index of kind held now, complete or not, the serving one before a rebuild."""
        for schema in self._shards(adapter):
            for name in (kind + ':', 'rebuild:' + kind + ':'):
                rows = self._caches.get(name + schema.relative_path)
                if rows is not None:
                    yield schema, rows

    def _shard_rows(self, adapter, schema, kind, *, force=None, people=None, resources=None):
        """Indexed rows of one shard, updated above each table's high-water local_id when the shard changed.

        kind 'ids' indexes every message ID; kind 'attachments' keeps the rows that can carry an attachment and
        indexes their attachment IDs, which need people and the resource map (_attachment_index). force is a rebuild round token (_round): the shard is built again in full unless that was done in this
        call or in this round. A full build, also for a changed database ID, a vanished table or a table whose
        largest local_id dropped, goes into a separate object. The old rows keep serving until it completes,
        and a call_timeout keeps its progress for the next call.
        """
        name = kind + ':' + schema.relative_path
        signature = file_signature(adapter, (schema.relative_path,))
        rows = self._caches.get(name)
        if force is not None and rows is not None and (rows.rebuilt_in is self._call or rows.rebuilt_for is force):
            force = None
        if force is None and rows is not None and rows.signature == signature and rows.database_id == schema.database_id:
            return rows
        tables = [t for s, t in adapter.all_message_tables() if s.relative_path == schema.relative_path]

        def scan(target):
            return self._scan_rows(adapter, schema, kind, target, tables, signature, people, resources)
        if (force is None and rows is not None and rows.database_id == schema.database_id and not set(rows.high) - set(tables)
                and scan(rows)):
            return rows
        pending = self._caches.get('rebuild:' + name)
        if pending is None or pending.database_id != schema.database_id or set(pending.high) - set(tables):
            pending = self._caches['rebuild:' + name] = _Rows(schema.database_id, resources)
        if not scan(pending):
            # A table shrank under the build: start once more. A new build has no high-water mark to fall below.
            pending = self._caches['rebuild:' + name] = _Rows(schema.database_id, resources)
            scan(pending)
        pending.rebuilt_in, pending.rebuilt_for = self._call, force
        self._caches[name] = pending
        del self._caches['rebuild:' + name]
        return pending

    def _scan_rows(self, adapter, schema, kind, rows, tables, signature, people, resources):
        """Read each table's rows above its high-water local_id into rows; False when a table's largest local_id dropped."""
        # No signature until the scan completes: a call_timeout keeps the rows read so far, and the next call
        # resumes above each table's high-water local_id.
        rows.signature = None
        self._building = self._call
        account = adapter.inventory.account_id
        where = None
        if kind == 'attachments':
            where = ATTACHMENT_TYPE_SQL
            self._refresh_resources(account, people, rows, resources)
        for table in tables:
            budget.check()
            known = rows.high.get(table, 'new')
            if known == 'new' and kind == 'ids':
                high = None  # every row is read, so the last one is the high-water mark: no max_local_id query
            else:
                high = adapter.max_local_id(schema, table)
                if known not in ('new', None) and (high is None or high < known):
                    return False
                if known != 'new' and high == known:
                    continue
            above = None if known in ('new', None) else known
            username = people['tables'].get(table) if kind == 'attachments' else None
            derive = None  # the table's StableIds, made at its first row: the same IDs as message_id and _attachment_id
            for count, local_id in enumerate(adapter.local_ids(schema, table, above=above, where=where)):
                if count % 2000 == 1999:
                    budget.check()
                # IDs first, so a failure while deriving them leaves no half-indexed row behind.
                if kind == 'ids':
                    if derive is None:
                        derive = adapter.identities.message_ids(schema.database_id, table)
                    keys = [prefix(derive(str(local_id)))]
                elif username is not None:
                    if derive is None:
                        derive = StableIds('attachment', (account, rows.database_id, table), 2, self._key)
                    keys = [prefix(derive(str(local_id), marker))
                            for marker in ('missing', 'conflict', *resources.get((username, local_id), ()))]
                else:
                    keys = []
                    rows.unmapped.add(table)
                position = rows.append(table, local_id)
                for key in keys:
                    rows.ids.add(key, position)
                rows.high[table] = local_id  # ascending, so this is the high-water mark so far
                self._progress = self._call
            seen = rows.high.get(table)
            rows.high[table] = high if seen is None else max(high or seen, seen)
            self._progress = self._call
        rows.signature = signature
        self._building = None  # complete: a later timeout in this call is outside any build
        return True

    def _resources(self, adapter, *, force=None):
        """{(conversation username, local_id): [resource ID strings]} from message_resource.db; 'None' for a bare info row.

        Built again when the database changed, or for a rebuild round (force) unless done in this call or round.
        The old map stays cached until a new one is complete. resource_ids() cannot resume, so a build cut by
        call_timeout starts again on the next call.
        """
        signature = file_signature(adapter, (RESOURCE_DB,))
        hit = self._caches.get('resources')
        if hit is not None and hit['signature'] == signature and (
                force is None or hit['rebuilt_in'] is self._call or hit['rebuilt_for'] is force):
            return hit['map']
        found = {}
        for username, local_id, resource_id in adapter.resource_ids():
            found.setdefault((username, local_id), []).append(str(resource_id))
        self._caches['resources'] = {'signature': signature, 'map': found, 'rebuilt_in': self._call, 'rebuilt_for': force}
        return found

    def _attachment_id(self, account, database_id, table, local_id, marker):
        return stable_id('attachment', (account, database_id, table, str(local_id), marker), self._key)

    def _resource_changes(self, old, new):
        """{(username, local_id): resource IDs in new and not in old}; the last result is kept for the other shards."""
        last = self._caches.get('resource_changes')
        if last is not None and last[0] is old and last[1] is new:
            return last[2]
        changes = {}
        for key, ids in new.items():
            before = old.get(key, ())
            if ids != before:
                added = [i for i in ids if i not in before]
                if added:
                    changes[key] = added
        self._caches['resource_changes'] = (old, new, changes)
        return changes

    def _refresh_resources(self, account, people, rows, resources):
        """Index the attachment IDs of resource rows that appeared after their message was indexed in rows.

        A message above its table's high-water mark is not indexed yet; the scan derives it with the new map.
        IDs of removed resource rows stay as candidates; each hit is checked against the decoded message.
        """
        old = rows.resources
        if old is resources:
            return
        if old is not None:
            for (username, local_id), added in self._resource_changes(old, resources).items():
                table = table_of(username)
                high = rows.high.get(table)
                if (people['tables'].get(table) != username or table not in rows.positions or table in rows.unmapped
                        or high is None or local_id > high):
                    continue
                rows.extra.append((table, local_id))
                for marker in added:
                    rows.ids.add(prefix(self._attachment_id(account, rows.database_id, table, local_id, marker)), -len(rows.extra))
        rows.resources = resources

    def _map_tables(self, account, people, rows):
        """Index the attachment IDs of rows whose table has gained a conversation since the rows were read."""
        mapped = {rows.positions[t]: (t, people['tables'][t]) for t in rows.unmapped if t in people['tables']}
        if not mapped:
            return
        for position, table_position in enumerate(rows.table_of):
            if table_position in mapped:
                table, username = mapped[table_position]
                local_id = rows.local_of[position]
                for marker in ('missing', 'conflict', *rows.resources.get((username, local_id), ())):
                    rows.ids.add(prefix(self._attachment_id(account, rows.database_id, table, local_id, marker)), position)
        rows.unmapped -= {table for table, _ in mapped.values()}

    def _attachment_index(self, adapter, people, *, force=None):
        """{shard: rows} whose ids map every attachment ID that attachments/mapping.py can derive to its message row.

        The candidates of a message are its resource IDs plus the missing and conflict markers. Each shard's
        rows and IDs are kept incrementally and rebuilt like the ID index (_shard_rows); a changed
        message_resource.db adds the IDs of new resource rows without a rebuild.
        """
        resources = self._resources(adapter, force=force)
        found = {}
        for schema in self._shards(adapter):
            rows = self._shard_rows(adapter, schema, 'attachments', force=force, people=people, resources=resources)
            self._refresh_resources(adapter.inventory.account_id, people, rows, resources)
            self._map_tables(adapter.inventory.account_id, people, rows)
            found[schema.relative_path] = rows
        self._caches.pop('resource_changes', None)  # holds the old map
        return found

    # ---- shared helpers -------------------------------------------------------------------------------------

    @staticmethod
    def _result(items, *, next_cursor=None, scan_incomplete=False, **extra):
        return {'source': 'live', 'observed_at': now_utc(), 'items': items, 'next_cursor': next_cursor,
                'scan_incomplete': scan_incomplete} | extra

    def _cursor(self, cursor, bound):
        return decode_live_cursor(cursor, self._key, bound) if cursor is not None else None

    def _token(self, bound, last):
        return encode_live_cursor(self._key, bound, last)

    def _decode(self, adapter, people, keys):
        """Decode (database_id, table, local_id) keys; returns {key: Message} for rows that still exist in a mapped table."""
        schemas = {s.database_id: s for s in self._shards(adapter)}
        groups = {}
        for key in keys:
            groups.setdefault((key[0], key[1]), []).append(key[2])
        found = {}
        for (database_id, table), local_ids in groups.items():
            username = people['tables'].get(table)
            if username is None or database_id not in schemas:
                continue
            for local_id, message in adapter.messages_at(schemas[database_id], table, username, local_ids).items():
                found[(database_id, table, local_id)] = message
        return found

    def _message_items(self, messages, *, query=None, names):
        """Public message items; names is (contacts by ID, conversations by ID) from the caches, for display names."""
        contacts, conversations = names
        items = []
        for message in messages:
            item = plain(public_record(asdict(message)))
            if not item.get('member_text'):
                item.pop('member_text', None)  # the key is present only on a notice that holds member-chosen values
            if query is not None:
                text = item.pop('text') or ''
                offset = normalize(text).find(query)
                begin = max(0, source_offset(text, offset) - 80)
                item['excerpt'] = text[begin:begin + 240]
                item['excerpt_is_partial'] = len(text) > 240
            item['sender_display_name'] = _name(contacts.get(item.get('sender_id')))
            item['conversation_display_name'] = _name(conversations.get(item.get('conversation_id')))
            items.append(item)
        _budget(items)
        return items

    # ---- contacts, conversations, groups --------------------------------------------------------------------

    def list_contacts(self, query: str = '', *, limit: int = DEFAULT_RECORDS, cursor: str | None = None) -> dict:
        """Contacts by name substring in contact ID order; raises invalid_query, invalid_limit or invalid_cursor."""
        valid_limit(limit); query = query_text(query)
        bound = binding('contacts', {'query': query}, limit)
        last = self._cursor(cursor, bound)
        with self._source() as adapter:
            records = self._contacts(adapter)['records']
            selected = [r for r in records if (not query or query in r['search_text']) and (not last or r['contact_id'] > last[0])][:limit + 1]
            items = [_public(r) for r in selected[:limit]]
            _budget(items)
            token = self._token(bound, [selected[limit - 1]['contact_id']]) if len(selected) > limit else None
            return self._result(items, next_cursor=token)

    def list_conversations(self, query: str = '', *, kind: str | None = None, unread_only: bool = False, sort: str = 'name',
                           limit: int = DEFAULT_RECORDS, cursor: str | None = None) -> dict:
        """Conversations by name substring, each with unread_count and last_timestamp read from session.db at call time.

        kind keeps direct or group conversations only; unread_only keeps those with unread messages. sort 'name'
        is casefolded display name order, then conversation ID (the cursor holds the last ID only); 'recent' is last activity newest first, then
        conversation ID. When this build's SessionTable lacks a column, the page carries diagnostic_codes with
        session_activity_unavailable once, and each affected value is null. Raises
        invalid_filter, invalid_sort, and session_activity_unavailable when unread_only or sort='recent' needs a
        column that this build's SessionTable lacks.
        """
        if kind not in (None, 'direct', 'group') or type(unread_only) is not bool:
            raise BridgeError('invalid_filter')
        if sort not in ('name', 'recent'):
            raise BridgeError('invalid_sort')
        valid_limit(limit); query = query_text(query)
        filters = {'kind': kind, 'query': query}
        # Only options that are set enter the binding, so a default call binds its cursor as before.
        if unread_only:
            filters['unread_only'] = True
        if sort != 'name':
            filters['sort'] = sort
        bound = binding('conversations', filters, limit)
        last = self._cursor(cursor, bound)
        with self._source() as adapter:
            _, people = self._people(adapter)
            missing, activity = self._activity(adapter, unread_only=unread_only, recent=sort == 'recent')
            records = [(r, activity.get(r['source_username'], NO_ACTIVITY)) for r in people['records']
                       if (not query or query in r['search_text']) and (kind is None or r['kind'] == kind)]
            if unread_only:
                records = [(r, a) for r, a in records if (a[0] or 0) > 0]
            if sort == 'recent':
                records.sort(key=lambda p: (-p[1][2], p[0]['conversation_id']))
                if last:
                    records = [(r, a) for r, a in records if (-a[2], r['conversation_id']) > (-last[0], last[1])]
                key_of = lambda p: [p[1][2], p[0]['conversation_id']]
            else:
                name_of = lambda r: (_name(r) or '').casefold()
                records.sort(key=lambda p: (name_of(p[0]), p[0]['conversation_id']))
                if last:
                    # The cursor holds only the last conversation ID, never a name. Its name is read again here, so a
                    # conversation that left the list between pages gives cursor_expired.
                    anchor = people['by_id'].get(last[0]) if len(last) == 1 and isinstance(last[0], str) else None
                    if anchor is None:
                        raise BridgeError('invalid_cursor' if len(last) != 1 else 'cursor_expired')
                    after = (name_of(anchor), anchor['conversation_id'])
                    records = [(r, a) for r, a in records if (name_of(r), r['conversation_id']) > after]
                key_of = lambda p: [p[0]['conversation_id']]
            selected = records[:limit + 1]
            items = [_activity_item(r, a) for r, a in selected[:limit]]
            _budget(items)
            token = self._token(bound, key_of(selected[limit - 1])) if len(selected) > limit else None
            unavailable = missing or any('session_activity_unavailable' in a[3] for _, a in selected[:limit])
            extra = {'diagnostic_codes': ['session_activity_unavailable']} if unavailable else {}
            return self._result(items, next_cursor=token, **extra)

    def get_conversation(self, conversation_id: str) -> dict:
        """One conversation record without source usernames; raises conversation_not_found."""
        valid_id(conversation_id, 'conversation')
        with self._source() as adapter:
            record = self._people(adapter)[1]['by_id'].get(conversation_id)
            if record is None:
                raise BridgeError('conversation_not_found')
            return _public(record)

    def get_group(self, conversation_id: str, *, limit: int = DEFAULT_RECORDS, cursor: str | None = None) -> dict:
        """Group record plus a page of locally observed members, ordered by member contact ID; raises group_not_found."""
        valid_id(conversation_id, 'conversation'); valid_limit(limit)
        bound = binding('group', {'conversation_id': conversation_id}, limit)
        last = self._cursor(cursor, bound)
        with self._source() as adapter:
            _, people = self._people(adapter)
            group = people['by_id'].get(conversation_id)
            if group is None:
                raise BridgeError('conversation_not_found')
            if group['kind'] != 'group':
                raise BridgeError('group_not_found')
            members = []
            if group['membership_status'] == 'recorded':
                members = [plain_record(m) for m in adapter.memberships(conversation_id)]
                self._keep_members(adapter)
            # Keyset on the member's contact ID, so a member who leaves between pages shifts nobody else.
            # Members without a contact come last, in source order.
            keyed = sorted(([0, m['contact_id'], i] if m['contact_id'] else [1, '', i], m) for i, m in enumerate(members))
            selected = [(k, m) for k, m in keyed if not last or k > last][:limit + 1]
            items = [public_record(m) for _, m in selected[:limit]]
            _budget(items)
            token = self._token(bound, selected[limit - 1][0]) if len(selected) > limit else None
            return self._result(items, next_cursor=token, group=_public(group))

    # ---- messages ---------------------------------------------------------------------------------------------

    def _filters(self, query, conversation_id, sender_id, start, end, type):
        normalized = query_text(query, required=True) if query is not None else None
        if conversation_id is not None:
            valid_id(conversation_id, 'conversation')
        if sender_id is not None:
            valid_id(sender_id, 'contact')
        if type is not None and type not in MESSAGE_TYPES:
            raise BridgeError('invalid_filter')
        lower, upper = timestamp(start), timestamp(end)
        if lower is not None and upper is not None and lower > upper:
            raise BridgeError('invalid_time_range')
        return normalized, lower, upper

    @staticmethod
    def _is_type(message, type):
        """Whether a decoded message has the filter type; voice and video are not decoded, so they match on the raw type."""
        if type in UNDECODED_TYPES:
            return message.type == 'unsupported' and message.source_type.isdigit() and int(message.source_type) & 0xFFFFFFFF == UNDECODED_TYPES[type]
        return message.type == type

    @classmethod
    def _accept(cls, type, sender_id, lower, upper):
        def accept(message):
            if (type is not None and not cls._is_type(message, type)) or (sender_id is not None and message.sender_id != sender_id):
                return False
            if lower is None and upper is None:
                return True
            # Checked on the decoded row too, as v0.2.0 filtered on the stored time.
            when = int(message.source_timestamp) if message.utc_timestamp is not None else None
            return when is not None and (lower is None or when >= lower) and (upper is None or when <= upper)
        return accept

    def _senders(self, adapter, schema, sender_id):
        """Name2Id rowids of one shard whose username maps to sender_id; keyed on the shard."""
        names = self._cached('names:' + schema.relative_path, file_signature(adapter, (schema.relative_path,)),
                             lambda: adapter.shard_names(schema))
        return tuple(sorted(r for r, username in names.items() if adapter.identities.contact_id(username) == sender_id))

    def _scan(self, adapter, people, tables, *, limit, accept, descending=False, last=None, sender_id=None, max_keys=None, **filters):
        """Walk merged message keys, decode in batches and keep accepted messages until limit + 1.

        Returns (selected [(key, Message)], scan point or None). The scan point is the [sort, message_id]
        of the last key decoded when the soft budget ran out first, or when max_keys keys were walked; the
        page is then partial.
        """
        streams = []
        for schema, table in tables:
            senders = self._senders(adapter, schema, sender_id) if sender_id is not None else None
            streams.append((schema, table, senders))
        selected, batch = [], []

        def flush():
            decoded = self._decode(adapter, people, [k[2:] for k in batch])
            for key in batch:
                message = decoded.get(key[2:])
                if message is not None and accept(message) and len(selected) <= limit:
                    selected.append((key, message))
            batch.clear()
        start, after_id = (last[0], last[1]) if last else (None, None)
        walked = 0
        for sort, group in self._groups(adapter, streams, descending=descending, start=start, after_id=after_id, **filters):
            for message_id, database_id, table, local_id in group:
                batch.append((sort, message_id, database_id, table, local_id))
                walked += 1
                spent = max_keys is not None and walked >= max_keys
                if len(batch) >= limit + 1 - len(selected) or spent:
                    flush()
                    if len(selected) > limit:
                        return selected, None
                    if budget.soft_expired() or spent:
                        return selected, [sort, message_id]
        if batch:
            flush()
        return selected, None

    def _groups(self, adapter, streams, *, descending=False, start=None, after_id=None, **filters):
        """Yield (sort, [(message_id, database_id, table, local_id), ...]) over (schema, table, senders) streams.

        A group holds every key with one sort value, ordered by message ID (descending with descending=True),
        so pages equal the v0.2.0 order (time, then message ID). start resumes at a sort value; keys of that
        group at or before after_id are dropped. A group over MAX_TIE_GROUP raises timeline_tie_limit.
        Each stream carries its own Name2Id sender rowids (None for no sender filter).
        """
        account = adapter.inventory.account_id

        def keyed(schema, table, senders):  # a function, so each stream binds its own schema and table
            for sort, local_id in adapter.message_keys(schema, table, descending=descending, start=start, senders=senders, **filters):
                yield sort, schema.database_id, table, local_id
        iterators = [keyed(schema, table, senders) for schema, table, senders in streams]
        merged = heapq.merge(*iterators, key=lambda k: k[0], reverse=descending)
        for sort, keys in groupby(merged, key=lambda k: k[0]):
            group = []
            for _, database_id, table, local_id in keys:
                group.append((stable_id('message', (account, database_id, table, str(local_id)), self._key), database_id, table, local_id))
                if len(group) > MAX_TIE_GROUP:
                    raise BridgeError('timeline_tie_limit')
            group.sort(reverse=descending)
            if after_id is not None and sort == start:
                group = [k for k in group if (k[0] < after_id if descending else k[0] > after_id)]
            if group:
                yield sort, group

    def _messages(self, query: str | None, *, conversation_id: str | None = None, sender_id: str | None = None, start: str | None = None,
                  end: str | None = None, type: str | None = None, limit: int = DEFAULT_RECORDS, cursor: str | None = None) -> dict:
        valid_limit(limit)
        normalized, lower, upper = self._filters(query, conversation_id, sender_id, start, end, type)
        filters = {'query': normalized, 'conversation_id': conversation_id, 'sender_id': sender_id, 'start': lower, 'end': upper, 'type': type}
        bound = binding('search' if normalized is not None else 'timeline', filters, limit)
        # A search that falls back to a message scan signs its cursors under another method, so a cursor
        # names the source that issued it and is never read as the other source's keyset position.
        ranked = normalized is not None and type not in SCAN_TYPES
        source = None
        if ranked and cursor is not None:
            try:
                last, source = self._cursor(cursor, bound), 'text_index'
            except BridgeError as error:
                if error.code != 'invalid_cursor':
                    raise
                bound = binding('search_scan', filters, limit)
                last, source = self._cursor(cursor, bound), 'message_scan'
        else:
            last = self._cursor(cursor, bound)
        with self._source() as adapter:
            contacts, people = self._people(adapter)
            page = {}
            if normalized is not None:
                page = {'search_source': 'message_scan'}
            if ranked:
                status = adapter.bind_text_index()
                if status == 'busy' and source != 'message_scan':
                    raise BridgeError('source_busy')
                if source == 'text_index' and status != 'available':
                    raise BridgeError('cursor_expired')  # the ranked order cannot go on without the index
                if source is None:
                    source = 'text_index' if status == 'available' else 'message_scan'
                    if source == 'message_scan':
                        bound = binding('search_scan', filters, limit)
                page = {'search_source': source}
                if status not in ('available', 'busy'):
                    page |= {'text_index_status': status, 'diagnostic_codes': ['text_index_unavailable']}
                elif source == 'message_scan' and self._caches.get('search_scans', {}).get(
                        binding('search_scan_state', filters, 0), {}).get('too_broad'):
                    page['diagnostic_codes'] = ['search_candidate_limit']  # later pages of a too broad search
            conversation = None
            if conversation_id is not None:
                found = people['grouped'].get(conversation_id, [])
                if len(found) != 1:
                    raise BridgeError('conversation_not_found')
                conversation = found[0]
                if not adapter.message_tables(conversation.source_username):
                    return self._result([], local_history_status='no_local_message_table', **page)
            accept = self._accept(type, sender_id, lower, upper)
            if conversation is not None:
                tables = list(adapter.message_tables(conversation.source_username))
            else:
                everything = adapter.all_message_tables()
                tables = [(s, t) for s, t in everything if t in people['tables']]
                if len(tables) < len(everything):
                    page['unmapped_message_tables'] = True  # a Msg_ table with no known conversation is not searched
            if source == 'text_index':
                key = binding('search_scan_state', filters, 0)  # a digest: the query text is not kept as a key
                result = self._search(adapter, people, normalized, conversation, sender_id, lower, upper, type, limit, last, bound,
                                      accept, key)
                if result is not None:
                    codes = result.get('diagnostic_codes', []) + page.get('diagnostic_codes', [])
                    return result | page | ({'diagnostic_codes': codes} if codes else {})
                if last is not None:
                    raise BridgeError('cursor_expired')  # the search grew too broad between two pages
                # Too many candidates to rank in memory: scan the message tables newest first.
                bound = binding('search_scan', filters, limit)
                page |= {'search_source': 'message_scan', 'diagnostic_codes': ['search_candidate_limit']}
            # A message scan (SCAN_TYPES, or a search without a readable text index) is newest first.
            descending = normalized is not None
            if normalized is not None:
                base = accept
                accept = lambda m: base(m) and bool(m.text) and normalized in normalize(m.text)
            selected, scan_point = self._scan(adapter, people, tables, limit=limit, accept=accept, descending=descending, last=last,
                                              sender_id=sender_id, lower=lower, upper=upper, type_sql=RAW_TYPE_SQL.get(type))
            items = self._message_items([m for _, m in selected[:limit]], query=normalized, names=(contacts['by_id'], people['by_id']))
            if scan_point is not None:
                token = self._token(bound, scan_point)
            else:
                token = self._token(bound, [selected[limit - 1][0][0], selected[limit - 1][0][1]]) if len(selected) > limit else None
            return self._result(items, next_cursor=token, scan_incomplete=scan_point is not None,
                                local_history_status='available_local_scope', **page)

    def _candidate_tag(self, table, row):
        raw = '\0'.join(('wechat-search-candidate', table, str(row['local_id']), str(row['local_type']), str(row['create_time'])))
        return hmac.new(self._key, raw.encode(), 'sha256').hexdigest()[:32]

    def _search_scan(self, adapter, key, sessions, senders, lower, upper, type, normalized, names):
        """The candidate scan of one search (key: its query and filters), brought up to date; None when it is too broad.

        A candidate is (rank, table, local_id, local_type, create_time); its text is not kept. The scan reads
        each content table above the highest rowid it has read, up to the largest rowid read before it began,
        so a scan cut by the call budget continues in the next call, and a later call reads only the rows
        WeChat added since, even when the filters dropped every row. It starts again when
        message_fts.db is replaced, after ROUND_SECONDS without use, or when the row at its place in a table is
        gone or holds another message (WeChat deleted the newest row, and a new row can then take its rowid).
        Near the soft deadline it raises index_building.
        """
        signature = file_signature(adapter, (TEXT_INDEX_DB,))
        identity = tuple((entry[0], entry[1], entry[2] and entry[2][0]) for entry in signature)  # path, database ID, inode
        scans = self._caches.setdefault('search_scans', {})
        scan = scans.pop(key, None)
        if scan is None or scan['identity'] != identity or budget.now() - scan['used'] > ROUND_SECONDS:
            scan = {'identity': identity, 'high': {}, 'at': {}, 'candidates': [], 'tags': set(), 'current': None,
                    'too_broad': False}
        scan['used'] = budget.now()
        scans[key] = scan
        while len(scans) > SEARCH_SCANS or (len(scans) > 1 and sum(len(s['candidates']) for s in scans.values()) > MAX_SEARCH_CANDIDATES):
            del scans[next(iter(scans))]  # least recently used first; the current scan is last
        if scan['too_broad']:
            return None
        if scan['current'] == signature:
            return scan['candidates']
        # scan['at'] holds the identity of the row at each place, read no later than the scan read that row, so a
        # row deleted or replaced after it was read differs here, and one changed before it was read only costs
        # a new scan.
        if scan['high'] and adapter.text_index_rows_at(scan['high']) != scan['at']:
            scan = scans[key] = {'identity': identity, 'high': {}, 'at': {}, 'candidates': [], 'tags': set(),
                                 'current': None, 'too_broad': False, 'used': scan['used']}
        return self._scan_above(adapter, scan, scans, sessions, senders, lower, upper, type, normalized, names, signature)

    def _scan_above(self, adapter, scan, scans, sessions, senders, lower, upper, type, normalized, names, signature):
        """Read the index rows above the scan's place into its candidates (_search_scan); None when too broad.

        Each place in scan['high'] and its row identity in scan['at'] change together, from the same read.
        """
        candidates, tags, high, at, tables = scan['candidates'], scan['tags'], scan['high'], scan['at'], {}
        self._building = self._call
        others = sum(len(s['candidates']) for s in scans.values() if s is not scan)
        # The bound is read first, so a row that WeChat adds during the scan lies above it and is read next time.
        newest = adapter.text_index_bounds()
        bounds = {table: None if found is None else found[0] for table, found in newest.items()}
        pending = sum(max(0, bound - high.get(table, 0)) for table, bound in bounds.items() if bound is not None)
        terms = filter_terms(normalized) if filter_ready() or pending >= SEARCH_FILTER_MIN_ROWS else None
        # SQL keeps only rows that hold a literal form of one query character (tokenize.filter_terms), so few rows
        # may come back: the budget is checked every SEARCH_CHECK_ROWS rows read, and at the end of each window of
        # rows that SQL covered once this call has covered SEARCH_CHECK_ROWS rows.
        count = covered = 0
        for row in adapter.text_index_rows(sessions=sessions, senders=senders, lower=lower, upper=upper,
                                           type_sql=RAW_TYPE_SQL.get(type), after=dict(high), upto=bounds,
                                           terms=terms):
            if row.get('bridge_mark'):
                high[row['bridge_table']], at[row['bridge_table']] = row['bridge_rowid'], row['bridge_at']
                self._progress = self._call
                covered += row['bridge_mark']
                if covered >= SEARCH_CHECK_ROWS and budget.soft_expired():
                    raise BridgeError('index_building')
                continue
            if count and count % SEARCH_CHECK_ROWS == 0 and budget.soft_expired():
                raise BridgeError('index_building')
            count += 1
            high[row['bridge_table']] = row['bridge_rowid']
            at[row['bridge_table']] = (row['local_id'], row['session'], row['sender'], row['create_time'])
            self._progress = self._call
            username = names.get(row['session'])
            if username is None:
                continue
            text = normalize(row['text'])
            position = text.find(normalized)
            if position < 0:
                continue
            table = tables.setdefault(username, table_of(username))
            tag = self._candidate_tag(table, row)
            if tag in tags:  # one message in two content tables is one candidate
                continue
            tags.add(tag)
            created = row['create_time'] if valid_time(row['create_time']) else NO_TIME
            # Only the fields that rank and locate the candidate are kept, not its text.
            candidates.append(((position + 1, len(text), -created, tag), table, row['local_id'], row['local_type'], row['create_time']))
            while others and len(candidates) + others > MAX_SEARCH_CANDIDATES:
                others -= len(scans.pop(next(iter(scans)))['candidates'])  # least recently used; the current scan is last
            if len(candidates) > MAX_SEARCH_CANDIDATES:
                scan.update(candidates=[], tags=set(), high={}, at={}, too_broad=True)
                self._building = None
                return None
        candidates.sort(key=lambda c: c[0])  # new candidates were appended; a sorted run costs one pass
        # Every row up to each bound was read, also the rows that the filters dropped: the next scan starts above it.
        for table, found in newest.items():
            if found is not None and found[0] >= high.get(table, found[0]):
                high[table], at[table] = found
        scan['current'] = signature
        self._building = None  # complete: a later timeout in this call is outside any scan
        return candidates

    def _search(self, adapter, people, normalized, conversation, sender_id, lower, upper, type, limit, last, bound, accept, key):
        """Candidates from WeChat's text index, ranked on the indexed text and confirmed on the decoded text.

        Rank and cursor key: (position, length, time descending, candidate tag). Ranking needs every candidate,
        so the candidate scan (_search_scan) must complete first; until it does, each call ends with
        index_building and the next identical call continues it. Candidates decode in rank order until
        limit + 1 pass; a dropped candidate is dropped again on later pages, so none repeats. Returns None
        when the search is too broad for the candidate bound.
        """
        names = self._cached('text_index_names', file_signature(adapter, (TEXT_INDEX_DB,)), adapter.text_index_names)
        rows_of = {}
        for rowid, username in names.items():
            rows_of.setdefault(username, []).append(rowid)
        sessions = tuple(rows_of.get(conversation.source_username, ())) if conversation is not None else None
        senders = None
        if sender_id is not None:
            senders = tuple(r for username, rowids in rows_of.items() if adapter.identities.contact_id(username) == sender_id for r in rowids)
        candidates = self._search_scan(adapter, key, sessions, senders, lower, upper, type, normalized, names)
        if candidates is None:
            return None
        start = bisect_right(candidates, (last[0], last[1], -last[2], last[3]), key=lambda c: c[0]) if last else 0
        # Candidates of a table without a known conversation are skipped here, not in the scan, so the
        # scan does not depend on contact.db and session.db.
        mapped = people['tables']
        selected, index, last_rank, scan_point, ambiguous = [], start, None, None, False
        while len(selected) <= limit:
            while index < len(candidates) and candidates[index][1] not in mapped:
                index += 1
            if index >= len(candidates):
                break
            # Stop after at least one chunk even with no hit yet, so each retry moves the cursor forward.
            if last_rank is not None and budget.soft_expired():
                scan_point = last_rank
                break
            chunk, want = [], max(limit + 1 - len(selected), 1)
            while index < len(candidates) and len(chunk) < want:
                if candidates[index][1] in mapped:
                    chunk.append(candidates[index])
                index += 1
            last_rank = chunk[-1][0]
            found = {}
            for table in dict.fromkeys(c[1] for c in chunk):
                local_ids = [c[2] for c in chunk if c[1] == table]
                username = people['tables'][table]
                for schema, _ in adapter.message_tables(username):
                    for local_id, message in adapter.messages_at(schema, table, username, local_ids).items():
                        found.setdefault((table, local_id), []).append(message)
            for rank, table, local_id, local_type, create_time in chunk:
                # The index names no shard: a local_id in several shards narrows by type and time and is
                # skipped if still ambiguous.
                messages = found.get((table, local_id), [])
                if len(messages) > 1:
                    messages = [m for m in messages if m.source_type == str(local_type) and m.source_timestamp == str(create_time)]
                message = messages[0] if len(messages) == 1 else None
                ambiguous = ambiguous or len(messages) > 1
                if (message is not None and message.text and normalized in normalize(message.text) and accept(message)
                        and len(selected) <= limit):
                    selected.append((rank, message))
        names = (self._contacts(adapter)['by_id'], people['by_id'])
        items = self._message_items([m for _, m in selected[:limit]], query=normalized, names=names)
        if scan_point is not None and len(selected) <= limit:
            rank = scan_point
            token = self._token(bound, [rank[0], rank[1], -rank[2], rank[3]])
        elif len(selected) > limit:
            rank = selected[limit - 1][0]
            token = self._token(bound, [rank[0], rank[1], -rank[2], rank[3]])
            scan_point = None
        else:
            token = None
        extra = {'diagnostic_codes': ['search_candidate_ambiguous']} if ambiguous else {}
        return self._result(items, next_cursor=token, scan_incomplete=scan_point is not None, local_history_status='available_local_scope',
                            **extra)

    def search_messages(self, query: str, **filters) -> dict:
        """Literal substring search with conversation, sender, time and type filters; cursor-paginated.

        Candidates come from WeChat's own text index and are ranked (search_source 'text_index'). type='system'
        and type='pat', and every search while the index cannot be read for a reason other than busy, scan
        the message tables instead and return newest first (search_source 'message_scan'); without the index
        the page names its status in text_index_status. A text-index cursor that comes back after the index
        became unreadable raises cursor_expired.
        """
        return self._messages(query, **filters)

    def get_messages(self, conversation_id: str, **filters) -> dict:
        """Chronological timeline of one conversation with the same filters as search; unsupported messages stay in."""
        return self._messages(None, conversation_id=conversation_id, **filters)

    def _find_message(self, adapter, people, message_id):
        """The decoded Message for one message ID; raises message_not_found after one rebuild round of the ID index.

        A hit is only a candidate and is decoded and checked, so the lookup first tries the indexes held now,
        complete or not, then each shard's index brought up to date, then a forced rebuild of every shard.
        """
        key = prefix(message_id)

        def look(schema, rows):
            for position in rows.ids.get(key):
                table, local_id = rows.location(position)
                username = people['tables'].get(table)
                if username is None:
                    continue
                message = adapter.messages_at(schema, table, username, [local_id]).get(local_id)
                if message is not None and message.message_id == message_id:
                    return message
            return None
        for schema, rows in self._existing_rows(adapter, 'ids'):
            if (message := look(schema, rows)) is not None:
                return message
        for schema in self._shards(adapter):
            if (message := look(schema, self._shard_rows(adapter, schema, 'ids'))) is not None:
                return message
        force = self._round('ids')
        for schema in self._shards(adapter):
            if (message := look(schema, self._shard_rows(adapter, schema, 'ids', force=force))) is not None:
                self._rounds.pop('ids', None)
                return message
        self._rounds.pop('ids', None)
        raise BridgeError('message_not_found')

    def get_context(self, message_id: str, *, before: int = 10, after: int = 10) -> dict:
        """One message plus at most MAX_CONTEXT_NEIGHBORS neighbors in its conversation."""
        valid_id(message_id, 'message')
        if any(type(n) is not int or n < 0 for n in (before, after)) or before + after > MAX_CONTEXT_NEIGHBORS:
            raise BridgeError('invalid_context_limit')
        with self._source() as adapter:
            contacts, people = self._people(adapter)
            anchor = self._find_message(adapter, people, message_id)
            username = people['tables'][anchor.source.table]
            tables = [(s, t, None) for s, t in adapter.message_tables(username)]
            sort = int(anchor.source_timestamp) if anchor.utc_timestamp is not None else NO_TIME

            def neighbors(descending, count):
                keys = []
                if count:
                    for _, group in self._groups(adapter, tables, descending=descending, start=sort, after_id=message_id):
                        keys += [k[1:] for k in group[:count - len(keys)]]
                        if len(keys) >= count:
                            break
                decoded = self._decode(adapter, people, keys)
                return [decoded[k] for k in keys if k in decoded]
            messages = neighbors(True, before)[::-1] + [anchor] + neighbors(False, after)
            names = (contacts['by_id'], people['by_id'])
            items = self._message_items(messages, names=names)
            return self._result(items, message=self._message_items([anchor], names=names)[0])

    # ---- attachments --------------------------------------------------------------------------------------------

    @staticmethod
    def _attachment_item(ref):
        record = asdict(ref)
        item = plain(public_record(record))
        item['availability'] = attachment_availability(record)
        item['verification_status'] = 'not_checked'
        return item

    def _refs_at(self, adapter, people, locations):
        """{(shard, table, local_id): refs} for messages that still exist; refs are recomputed from the decoded row."""
        schemas = {s.relative_path: s for s in self._shards(adapter)}
        keys = [(schemas[rel].database_id, table, local_id) for rel, table, local_id in locations if rel in schemas]
        decoded = self._decode(adapter, people, keys)
        by_db = {s.database_id: rel for rel, s in schemas.items()}
        return {(by_db[k[0]], k[1], k[2]): adapter.attachment_refs(m) for k, m in decoded.items()}

    def list_attachments(self, message_id: str | None = None, *, kind: str | None = None, representation: str | None = None,
                         availability: str | None = None, limit: int = DEFAULT_RECORDS, cursor: str | None = None) -> dict:
        """Attachment metadata with an unverified availability label, in attachment ID order; raises invalid_filter."""
        if message_id is not None:
            valid_id(message_id, 'message')
        if kind not in (None, 'image', 'file') or representation not in (None, 'original', 'thumbnail'):
            raise BridgeError('invalid_filter')
        if availability not in (None, 'local_unverified', 'not_local', 'unsupported_format', 'identity_mismatch'):
            raise BridgeError('invalid_filter')
        valid_limit(limit)
        bound = binding('attachments', {'message_id': message_id, 'kind': kind, 'representation': representation,
                                        'availability': availability, 'query': ''}, limit)
        last = self._cursor(cursor, bound)

        def wanted(ref):
            return ((kind is None or ref.kind == kind) and (representation is None or ref.representation == representation)
                    and (availability is None or attachment_availability(asdict(ref)) == availability)
                    and (not last or ref.attachment_id > last[0]))
        with self._source() as adapter:
            _, people = self._people(adapter)
            hardlinks = self._hardlinks(adapter)
            scan_point = None
            if message_id is not None:
                message = self._find_message(adapter, people, message_id)
                refs = sorted((r for r in adapter.attachment_refs(message) if wanted(r)), key=lambda r: r.attachment_id)[:limit + 1]
            else:
                kept = {k: v for k, v in self._caches.items() if k.startswith('attachments:')}
                shards = self._attachment_index(adapter, people)
                if budget.soft_expired() and any(kept.get('attachments:' + r) is not rows for r, rows in shards.items()):
                    # This call built the index and has no time left to decode a page: the next call pages
                    # from the kept index at once, instead of this one ending at the hard deadline.
                    self._keep_hardlinks(adapter, hardlinks)
                    raise BridgeError('index_building')
                refs = []
                start = 0
                if last:
                    # A scan point covers every ID with its prefix, so resume after that prefix.
                    start = prefix(last[0]) + (1 if last[0].endswith(SCAN_POINT_FILL) else 0)

                def located(relative, rows):  # a function, so each stream binds its own shard
                    for key, value in rows.ids.items_from(start):
                        yield key, (relative, *rows.location(value))
                entries = heapq.merge(*(located(relative, rows) for relative, rows in shards.items()), key=lambda e: e[0])
                done = False
                while not done:
                    pending = []
                    for key, location in entries:
                        pending.append((key, location))
                        if len(pending) >= DECODE_BATCH:
                            break
                    if not pending:
                        break
                    refs_at = self._refs_at(adapter, people, list(dict.fromkeys(location for _, location in pending)))
                    for key, group in groupby(pending, key=lambda p: p[0]):
                        found = {}
                        for _, location in group:
                            for ref in refs_at.get(location, ()):
                                if prefix(ref.attachment_id) == key and wanted(ref):
                                    found[ref.attachment_id] = ref
                        refs += [found[a] for a in sorted(found)]
                    if len(refs) > limit:
                        break
                    if len(pending) < DECODE_BATCH:
                        done = True
                    elif budget.soft_expired():
                        scan_point = 'attachment_' + format(pending[-1][0], '016x') + SCAN_POINT_FILL
                        break
                if len(refs) > limit:
                    refs = refs[:limit + 1]
                    scan_point = None
            self._keep_hardlinks(adapter, hardlinks)
            items = [self._attachment_item(r) for r in refs[:limit]]
            _budget(items)
            if scan_point is not None:
                token = self._token(bound, [scan_point])
            else:
                token = self._token(bound, [refs[limit - 1].attachment_id]) if len(refs) > limit else None
            return self._result(items, next_cursor=token, scan_incomplete=scan_point is not None)

    def list_missing_attachments(self, conversation_id: str | None = None, *, kind: str | None = None, limit: int = DEFAULT_RECORDS,
                                 cursor: str | None = None) -> dict:
        """Original files and images that never reached this Mac, newest first, each with where to find it in WeChat.

        Order: message time descending, then attachment ID ascending. Raises invalid_filter, conversation_not_found,
        invalid_limit or invalid_cursor.
        """
        valid_limit(limit)
        if conversation_id is not None:
            valid_id(conversation_id, 'conversation')
        if kind not in (None, 'image', 'file'):
            raise BridgeError('invalid_filter')
        bound = binding('missing_attachments', {'conversation_id': conversation_id, 'kind': kind}, limit)
        last = self._cursor(cursor, bound)
        with self._source() as adapter:
            contacts, people = self._people(adapter)
            hardlinks = self._hardlinks(adapter)
            if conversation_id is not None:
                found = people['grouped'].get(conversation_id, [])
                if len(found) != 1:
                    raise BridgeError('conversation_not_found')
                tables = [(s, t, None) for s, t in adapter.message_tables(found[0].source_username)]
            else:
                tables = [(s, t, None) for s, t in adapter.all_message_tables() if t in people['tables']]
            start = last[0] if last else None
            selected, scan_point = [], None
            for sort, group in self._groups(adapter, tables, descending=True, start=start, type_sql=ATTACHMENT_TYPE_SQL):
                decoded = self._decode(adapter, people, [k[1:] for k in group])
                refs = []
                for key in group:
                    message = decoded.get(key[1:])
                    if message is None:
                        continue
                    for ref in adapter.attachment_refs(message):
                        if (ref.representation == 'original' and attachment_availability(asdict(ref)) == 'not_local'
                                and (kind is None or ref.kind == kind)
                                and not (last and sort == last[0] and ref.attachment_id <= last[1])):
                            refs.append((ref, message))
                refs.sort(key=lambda r: r[0].attachment_id)
                selected += [(sort, ref, message) for ref, message in refs]
                if len(selected) > limit:
                    break
                # The resumed group itself is never a scan point, so every partial page moves forward.
                if budget.soft_expired() and sort != start:
                    scan_point = [sort, 'attachment_' + 'f' * 64]
                    break
            self._keep_hardlinks(adapter, hardlinks)
            items = []
            for _, ref, message in selected[:limit]:
                conversation = people['by_id'].get(message.conversation_id) or {}
                sender = contacts['by_id'].get(message.sender_id) if message.sender_id else None
                text = message.text or ''
                items.append({'content_trust': CONTENT_TRUST, 'attachment': self._attachment_item(ref),
                              'message': {'message_id': message.message_id, 'utc_timestamp': message.utc_timestamp, 'type': message.type,
                                          'excerpt': text[:240], 'excerpt_is_partial': len(text) > 240},
                              'conversation': {'conversation_id': message.conversation_id, 'kind': conversation.get('kind'),
                                               'display_name': conversation.get('display_name')},
                              'sender': None if sender is None else {'contact_id': sender['contact_id'], 'display_name': sender.get('display_name')}})
            _budget(items)
            if len(selected) > limit:
                token, scan_point = self._token(bound, [selected[limit - 1][0], selected[limit - 1][1].attachment_id]), None
            else:
                token = self._token(bound, scan_point) if scan_point is not None else None
            return self._result(items, next_cursor=token, scan_incomplete=scan_point is not None)

    def _locate_attachment(self, adapter, people, attachment_id):
        """(AttachmentRef, (shard, table, local_id)) for one attachment ID; raises attachment_not_found after one rebuild round.

        Tried in the order of _find_message: the indexes held now, then brought up to date, then rebuilt.
        """
        key = prefix(attachment_id)

        def look(shards):
            locations = [(relative, *rows.location(v)) for relative, rows in shards for v in rows.ids.get(key)]
            for location, refs in self._refs_at(adapter, people, list(dict.fromkeys(locations))).items():
                for ref in refs:
                    if ref.attachment_id == attachment_id:
                        return ref, location
            return None
        if (hit := look((schema.relative_path, rows) for schema, rows in self._existing_rows(adapter, 'attachments'))) is not None:
            return hit
        if (hit := look(self._attachment_index(adapter, people).items())) is not None:
            return hit
        hit = look(self._attachment_index(adapter, people, force=self._round('attachments')).items())
        self._rounds.pop('attachments', None)
        if hit is not None:
            return hit
        raise BridgeError('attachment_not_found')

    def attachment_ref(self, attachment_id: str) -> AttachmentRef:
        """The current AttachmentRef for one attachment ID, recomputed from its message.

        Rebuilds the candidate index once before attachment_not_found.
        """
        valid_id(attachment_id, 'attachment')
        with self._source() as adapter:
            _, people = self._people(adapter)
            hardlinks = self._hardlinks(adapter)
            try:
                return self._locate_attachment(adapter, people, attachment_id)[0]
            finally:
                self._keep_hardlinks(adapter, hardlinks)

    def message_payload(self, attachment_id: str) -> tuple:
        """(AttachmentRef, decoded payload bytes) of the message that holds one attachment.

        The payload is the message XML after zstd decompression, without a group sender prefix. It is for
        in-process use (for example CDN fields) and must never be returned to a client as is.
        """
        valid_id(attachment_id, 'attachment')
        with self._source() as adapter:
            _, people = self._people(adapter)
            hardlinks = self._hardlinks(adapter)
            try:
                ref, (relative, table, local_id) = self._locate_attachment(adapter, people, attachment_id)
                schema = next(s for s in self._shards(adapter) if s.relative_path == relative)
                payload = adapter.message_payload(schema, table, people['tables'][table], local_id)
                if payload is None:
                    raise BridgeError('attachment_not_found')
                return ref, payload
            finally:
                self._keep_hardlinks(adapter, hardlinks)

    # ---- send ---------------------------------------------------------------------------------------------------

    def directory(self) -> tuple:
        """(conversation records, contact records) as the databases hold them now, for the send recipient check.

        Served from the caches keyed on contact.db and session.db, so a contact added since the last read is
        seen. The records keep source usernames: they are for in-process checks and never leave the process.
        """
        with self._source() as adapter:
            contacts, people = self._people(adapter)
            return people['records'], contacts['records']

    # ---- Moments (search/moments.py) ----------------------------------------------------------------------------

    def list_moments(self, *, author_id: str | None = None, query: str = '', start: str | None = None, end: str | None = None,
                     limit: int = DEFAULT_RECORDS, cursor: str | None = None) -> dict:
        """Moments posts newest first; raises moments_unavailable when sns.db cannot be read."""
        return feed.list_moments(self, author_id=author_id, query=query, start=start, end=end, limit=limit, cursor=cursor)

    def get_moment(self, moment_id: str) -> dict:
        """One Moments post with its likes and comments; raises moment_not_found or moments_unavailable."""
        return feed.get_moment(self, moment_id)

    def list_moment_notifications(self, *, moment_id: str | None = None, start: str | None = None, end: str | None = None,
                                  limit: int = DEFAULT_RECORDS, cursor: str | None = None) -> dict:
        """The account's Moments notification rows newest first; raises moments_unavailable when sns.db cannot be read."""
        return feed.list_moment_notifications(self, moment_id=moment_id, start=start, end=end, limit=limit, cursor=cursor)

    # ---- sql ----------------------------------------------------------------------------------------------------

    def sql(self, query: str, *, database: str | None = None, conversation_id: str | None = None, raw: bool = False) -> dict:
        """One caller-written read-only statement (adapters/sql.py) on this call's adapter and its verified keys.

        A conversation_id resolves through the cached conversation index, so no call scans every conversation.
        Raises the sql_* codes, conversation_not_found and the source read codes.
        """
        from ..adapters.sql import run_sql
        with self._source() as adapter:
            if conversation_id is not None:
                self._people(adapter)  # Sets adapter._conversations, which adapter.conversation() then reads.
            return run_sql(adapter, query, database=database, conversation_id=conversation_id, raw=raw)

    # ---- unread counts, recency and recent_messages ---------------------------------------------------------------

    def _session(self, adapter):
        """(missing columns, activity by username, first rows) of SessionTable; read again when session.db changes."""
        return self._cached('activity', file_signature(adapter, (SESSION_DB,)), adapter.session_activity)

    def _activity(self, adapter, *, unread_only=False, recent=False):
        """(missing columns, {username: (unread_count, last_timestamp, sort, codes)}) of SessionTable.

        Kept apart from contacts and conversations and keyed on session.db alone, so a new message re-reads
        only this small table. Raises session_activity_unavailable, with the missing column as reason, when
        unread_only or recent needs a column this build lacks: an empty page or zeros would look like an answer.
        """
        missing, activity, _ = self._session(adapter)
        for column, needed in (('unread_count', unread_only), ('last_timestamp', recent)):
            if needed and column in missing:
                raise BridgeError('session_activity_unavailable', reason=column + '_missing')
        return missing, activity

    def recent_messages(self, start: str | None, *, end: str | None = None, type: str | None = None, sender_id: str | None = None,
                        order: str = 'desc', limit: int = DEFAULT_RECORDS, cursor: str | None = None) -> dict:
        """Messages of every conversation from start (required, with a timezone) to an optional end, newest first.

        order='asc' gives oldest first. Order: time, then message ID. One call walks at most MAX_RECENT_KEYS
        message keys and stops near the call deadline; the page is then partial, with scan_incomplete and a
        cursor at the scan point. Raises start_required, invalid_order, invalid_time_range, invalid_filter,
        invalid_id, invalid_limit or invalid_cursor.
        """
        if start is None:
            raise BridgeError('start_required')
        if order not in ('asc', 'desc'):
            raise BridgeError('invalid_order')
        valid_limit(limit)
        _, lower, upper = self._filters(None, None, sender_id, start, end, type)
        bound = binding('recent', {'sender_id': sender_id, 'start': lower, 'end': upper, 'type': type, 'order': order}, limit)
        last = self._cursor(cursor, bound)
        with self._source() as adapter:
            contacts, people = self._people(adapter)
            tables = [(s, t) for s, t in adapter.all_message_tables() if t in people['tables']]
            selected, scan_point = self._scan(adapter, people, tables, limit=limit, accept=self._accept(type, sender_id, lower, upper),
                                              descending=order == 'desc', last=last, sender_id=sender_id, lower=lower, upper=upper,
                                              type_sql=RAW_TYPE_SQL.get(type), max_keys=MAX_RECENT_KEYS)
            items = self._message_items([m for _, m in selected[:limit]], names=(contacts['by_id'], people['by_id']))
            if scan_point is not None:
                token = self._token(bound, scan_point)
            else:
                token = self._token(bound, [selected[limit - 1][0][0], selected[limit - 1][0][1]]) if len(selected) > limit else None
            return self._result(items, next_cursor=token, scan_incomplete=scan_point is not None,
                                local_history_status='available_local_scope')

    # ---- status -------------------------------------------------------------------------------------------------

    def source_status(self) -> dict:
        """Readiness and coverage of the live source: build, parse status, the text index and unmapped tables."""
        with self._source() as adapter:
            _, people = self._people(adapter)
            tables = adapter.all_message_tables()
            present = {t for _, t in tables}
            return {'ready_for_local_queries': True, 'account_id': adapter.inventory.account_id,
                    'adapter_version': adapter.version, 'adapter_status': adapter.parse_status,
                    'wechat_version': getattr(adapter, 'wechat_version', None),
                    'ignored_new_tables': dict(getattr(adapter, 'ignored_new_tables', {})),
                    'text_index_status': adapter.bind_text_index(),
                    'moments_status': feed.status(adapter),
                    'key_coverage': adapter.coverage.public_dict(),
                    'coverage': {'message_tables': len(tables),
                                 'unmapped_message_tables': sum(1 for _, t in tables if t not in people['tables']),
                                 'conversations_without_local_messages': sum(1 for t in people['tables'] if t not in present),
                                 'database_count': len(adapter.inventory.databases), 'account_wide_atomic_snapshot': False,
                                 'auxiliary_storage_unhandled': 'auxiliary_storage_unhandled' in adapter.inventory.issues,
                                 'complete_phone_history': False}}
