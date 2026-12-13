"""Live bounded queries answered from WeChat's databases at call time; no archive, and no write to the .db files (a read-only open can leave -wal and -shm companion files).

Adapted from github.com/ethanyzhang/Wechat-MCP (MIT).

One adapter, with its open read-only connections, serves the calls of the process. Before each call it is
checked (Wechat41Adapter.is_current): the database files, their inodes and salts, the saved keys and other
private state, the installed build and the schema version of every open connection must be as they were when
it opened. A difference or an error in the check makes the call open a fresh adapter, which takes over the
idle connections of unchanged files; a failure that points at the source closes the adapter and every
connection, so a retry opens every file again. So new shards, tables and replaced databases are seen at
once. Message data needs no check: each read transaction of a WAL reader sees the latest commit. In-memory
caches (never on disk) hold contacts, conversations and other per-database reads. Each cache is keyed by the
stat signature of exactly the databases it was built from; the conversation list keys on the SessionTable rows
that name the chats instead of session.db's stat (_people). A message or attachment ID names its row (see
adapters/identity.py SelfIds), so a lookup reads that one row and checks that its recomputed ID is the same ID;
nothing is indexed. A search scan, or an attachment list that reads tables it keeps no head for (_head_groups),
cut by the call budget keeps its progress, the call ends with index_building, and the next identical call
continues it. Every page has a byte bound; scans in a fixed order stop early near
the call deadline and return a partial page with scan_incomplete and a cursor at the scan point.
"""
from bisect import bisect_right
from contextlib import contextmanager
from dataclasses import asdict, fields
import hashlib
import html
import inspect
import hmac
import heapq
from itertools import groupby
import json
import math
import os
import re
import threading
import time

from ..adapters.identity import database_prefix, load_identity_key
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
# A search scan that no call continued for this long starts again.
ROUND_SECONDS = 600.0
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


_STORED_ATTRIBUTE = re.compile(r"""="([^"]*)"|='([^']*)'""")
_TAG_STOP = re.compile(r"""[>"']""")
STORED_DEPTH = 3     # markup inside a text (escaped XML, XML in a CDATA section) is read again this many times
STORED_JOIN = 5000   # a text that is joined from pieces has at most this many characters, without the white space at its ends
STORED_PIECES = 64   # and at most this many pieces


_CHARACTER_ZEROS = re.compile(r'&#([xX]?)0+(?=[0-9A-Fa-f])')
_LONG_CHARACTER = re.compile(r'&#(?:[xX][0-9A-Fa-f]{7,}|[0-9]{8,});?')
_XML_ENTITY = re.compile(r'&(?:#[xX]([0-9A-Fa-f]{1,6})|#([0-9]{1,7})|(lt|gt|amp|quot|apos));')
_XML_NAMED = {'lt': '<', 'gt': '>', 'amp': '&', 'quot': '"', 'apos': "'"}


def _html_unescape(text: str) -> str:
    """html.unescape, with a numeric reference past the last code point replaced first: Python refuses to read a
    number of more than 4,300 digits, and html.unescape gives U+FFFD for any number past U+10FFFF."""
    return html.unescape(_LONG_CHARACTER.sub('\ufffd', text)) if '&' in text else text


def _xml_unescape(text: str) -> str:
    """The references that an XML parser replaces: the five named ones and numeric ones, each to its own code point.
    html.unescape maps U+0080 to U+009F to other characters, and an XML parser does not."""
    def one(match):
        if match.group(3):
            return _XML_NAMED[match.group(3)]
        number = int(match.group(1), 16) if match.group(1) else int(match.group(2))
        return chr(number) if 0 < number <= 0x10FFFF and not 0xD800 <= number <= 0xDFFF else match.group(0)
    return _XML_ENTITY.sub(one, text) if '&' in text else text


def _stored_parts(text: str) -> list:
    """The CDATA sections, text nodes and attribute values of one text, found by their marks alone, so that a text
    with markup that no parser accepts still gives its parts. Every step is linear in the length."""
    parts = [piece.split(']]>', 1)[0] for piece in text.split('<![CDATA[')[1:]]
    for piece in text.split('<')[1:]:
        if '>' in piece:
            parts.append(piece.split('>', 1)[1])     # a text node may hold ">" itself
            parts.append(piece.rsplit('>', 1)[1])
    for match in _STORED_ATTRIBUTE.finditer(text):
        parts.append(match.group(1) if match.group(1) is not None else match.group(2))
    return [part for part in parts if part]


def _markup_parts(text: str) -> list:
    """What an XML parser gives for one text, read in one pass that refuses nothing.

    Each piece of character data and each CDATA section; the pieces between two tags joined, so a comment or a
    second CDATA section does not split a text; all the text inside an element joined; and each attribute value,
    which may have white space around its "=", as written and with its tabs and line breaks as spaces. A joined
    text is given as written (when that has at most STORED_JOIN characters) and with the entities of its character
    data replaced (when that has at most STORED_JOIN characters without the white space at its ends). A join of more
    than STORED_PIECES pieces is left out. A tag that never ends is character data.
    """
    parts, pieces, ends, proper_ends, opened, gone = [], [], [0], [0], [], set()

    def find(mark, start):
        if mark in gone:
            return -1
        at = text.find(mark, start)
        if at < 0:
            gone.add(mark)      # no later search for this mark reads the rest of the text again
        return at

    def data(raw, plain):
        if raw:
            proper = raw if plain else _html_unescape(raw)
            xml = raw if plain else _xml_unescape(raw)
            # (as written, entities replaced as html does, as an XML parser does, white space at the start and end)
            pieces.append((raw, proper, xml, len(proper) - len(proper.lstrip()), len(proper) - len(proper.rstrip())))
            ends.append(ends[-1] + len(raw))
            proper_ends.append(proper_ends[-1] + len(proper))
            parts.append(raw)

    def joined(start):
        count = len(pieces) - start
        if not 2 <= count <= STORED_PIECES:
            return
        if ends[-1] - ends[start] <= STORED_JOIN:
            parts.append(''.join(piece[0] for piece in pieces[start:]))
        # Without the white space at its two ends, measured from the lengths alone, so that no long text is built.
        first, last = start, len(pieces) - 1
        while first <= last and pieces[first][3] == len(pieces[first][1]):
            first += 1
        while last >= first and pieces[last][4] == len(pieces[last][1]):
            last -= 1
        if first > last:
            return
        core = proper_ends[last + 1] - proper_ends[first] - pieces[first][3] - pieces[last][4]
        if core <= STORED_JOIN:
            for form in (1, 2):
                words = [piece[form] for piece in pieces[first:last + 1]]
                words[0] = words[0].lstrip()
                words[-1] = words[-1].rstrip()
                parts.append(''.join(words))

    run = at = 0      # the first piece since the last tag; the place in the text
    while at < len(text):
        mark = find('<', at)
        if mark < 0:
            data(text[at:], False)
            break
        data(text[at:mark], False)
        if text.startswith('<!--', mark):
            end = find('-->', mark + 4)
            if end < 0:
                break
            at = end + 3
        elif text.startswith('<![CDATA[', mark):
            end = find(']]>', mark + 9)
            data(text[mark + 9:] if end < 0 else text[mark + 9:end], True)
            if end < 0:
                break
            at = end + 3
        elif text.startswith('<?', mark):
            end = find('?>', mark + 2)
            if end < 0:
                break
            at = end + 2
        elif mark + 1 < len(text) and (text[mark + 1].isalpha() or text[mark + 1] in '_:/!'):
            close, look = -1, mark + 1
            while True:
                stop = _TAG_STOP.search(text, look)
                if stop is None:
                    break
                if stop.group() == '>':
                    close = stop.start()
                    break
                end = find(stop.group(), stop.end())
                if end < 0:
                    look = stop.end()        # a quote that never closes is no quote
                    continue
                value = text[stop.end():end]
                parts.append(value)
                if '\t' in value or '\n' in value or '\r' in value:
                    parts.append(value.replace('\r\n', ' ').replace('\t', ' ').replace('\n', ' ').replace('\r', ' '))
                look = end + 1
            if close < 0:
                data(text[mark:], False)
                break
            joined(run)
            if text[mark + 1] == '/':
                if opened:
                    joined(opened.pop())
            elif text[mark + 1] != '!' and text[close - 1] != '/':
                opened.append(len(pieces))
            run, at = len(pieces), close + 1
        else:
            data('<', False)     # a "<" that starts no markup is a character
            at = mark + 1
    joined(run)
    last = None
    for start in reversed(opened):       # elements that never close
        if len(pieces) - start > STORED_PIECES:
            break
        if start != last:
            joined(start)
            last = start
    return [part for part in parts if part]


def stored_texts(data: bytes | None) -> tuple:
    """The texts that the payload of a message row holds and that a chat could show for it as a label.

    The whole payload, the payload without a leading "sender:" line, and what its markup holds (_markup_parts and
    _stored_parts), each as stored and with its references replaced (as html.unescape does and as an XML parser
    does, after leading zeros in numeric references are removed), each also with CR LF and CR as LF, and each
    without the white space around it. A payload that declares an entity raises xml_declaration_denied. A text that holds markup itself (escaped XML, XML in a CDATA section) is
    read in the same way, STORED_DEPTH times. Bytes that are not UTF-8 are replaced and also left out, and NUL is
    removed, so a row that the message decoder refuses still gives its text. Only texts of PROOF_MIN_CHARACTERS to
    PROOF_MAX_CHARACTERS characters are kept: no other text can equal a proof text.
    """
    if not data:
        return ()
    if re.search(rb'<!entity', data, re.I):
        # A parser that reads the declaration would replace an entity with any text, which no reader here follows.
        raise BridgeError("xml_declaration_denied")
    level = []
    for errors in ('replace', 'ignore'):     # a chat may show a mark for a bad byte, or leave it out
        whole = data.decode('utf-8', errors).replace('\0', '')
        level.append(whole)
        if ':\n' in whole:
            level.append(whole.split(':\n', 1)[1])
    found = {}
    for depth in range(STORED_DEPTH + 2):
        inner = []
        for text in level:
            text = _CHARACTER_ZEROS.sub(r'&#\1', text)     # XML allows any number of leading zeros in a reference
            forms = [text, _html_unescape(text), _xml_unescape(text)]
            forms += [form.replace('\r\n', '\n').replace('\r', '\n') for form in forms if '\r' in form]
            for form in forms:
                if form not in found:
                    found[form] = None
                    if depth <= STORED_DEPTH and ('<' in form or '=' in form):
                        inner.extend(_stored_parts(form))
                        if '<' in form:
                            inner.extend(_markup_parts(form))
        level = inner
    texts = {}
    for text in found:
        for value in (text, text.strip()):
            if PROOF_MIN_CHARACTERS <= len(value) <= PROOF_MAX_CHARACTERS:
                texts[value] = None
    return tuple(texts)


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
# Most key times one kept attachment head joins from its earlier scans; past it, only the latest scan is kept.
MAX_KEPT_KEYS = 256
# The send window check (proof_texts): how many of the newest messages of a conversation may prove it, and how many
# of the newest messages of every other conversation are compared with them.
PROOF_NEAR = 12
PROOF_TAIL = 40
PROOF_MAX_TEXTS = 6          # the helper request stays small
PROOF_MIN_CHARACTERS = 4     # a shorter text is too likely to show in another chat before the databases hold it there
PROOF_MAX_CHARACTERS = 500
# Only text messages count toward PROOF_NEAR and PROOF_TAIL. A text message shows as a bubble in a chat. For every
# other type the bridge does not rely on how WeChat shows it: a bubble (an image, a call), a line between the bubbles
# (a notice, a pat) or nothing. A row that counted and is no bubble would push a bubble that is still on the screen
# out of the comparison. So every row of another type that is not older than the oldest counted text message is
# compared too, by every text that it stores (stored_texts), and the comparison reaches at least as far back as the
# newest PROOF_TAIL bubbles of any kind.
PROOF_TEXT_SQL = "(local_type=1)"
# A proof text must be near the end of its chat, or the window does not show it. This list only chooses which texts
# are asked for, so a wrong entry costs a refused send and nothing else: the types that are likely to show as a
# bubble (a type 49 row without a subtype can be a pat).
PROOF_SHOWN_SQL = (f"((local_type & 4294967295) IN (1,3,34,42,43,47,48,50) OR ((local_type & 4294967295)=49"
                   f" AND local_type NOT IN (49,{(62 << 32) | 49})))")
PROOF_OTHER_SQL = f"NOT coalesce({PROOF_TEXT_SQL},0)"
PROOF_OTHERS = 1000          # rows of another type, at most, whose texts one conversation gives to the comparison
PROOF_CHUNK = 200            # conversations read between two looks at the message database files
PROOF_KEEP_SECONDS = 600     # a kept answer of a conversation is read again after this long, whatever its checksum says
# Sorts after every attachment ID ('g' is not a hex digit): a scan point past all attachments of one message time.
AFTER_ATTACHMENTS = 'attachment_g'
# A message or attachment ID of v0.3 or earlier, as a cursor of that version holds it.
OLD_ROW_ID = re.compile(r'(message|attachment)_[0-9a-f]{64}')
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
        # One token per call.
        self._call = None
        # The token of the last call that kept search scan progress for the next call (see _source).
        self._progress = None
        self._building = None  # the call whose search scan is unfinished right now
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
                # The budget ran out inside an unfinished search scan, after this call kept progress: the next
                # identical call continues it, so the caller repeats the call instead of narrowing it. A timeout
                # after the scan completed stays call_timeout, so a busy chat that adds a row before each call
                # cannot turn a slow call into an endless repeat.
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

    # ---- shared helpers -------------------------------------------------------------------------------------

    @staticmethod
    def _result(items, *, next_cursor=None, scan_incomplete=False, **extra):
        return {'source': 'live', 'observed_at': now_utc(), 'items': items, 'next_cursor': next_cursor,
                'scan_incomplete': scan_incomplete} | extra

    def _cursor(self, cursor, bound):
        """The keyset position of a cursor; raises invalid_cursor, or cursor_expired for a cursor of v0.3 or earlier.

        A v0.3 cursor verifies under the same key and binding but holds a 64-hex message or attachment ID, which no
        longer orders against self-locating IDs, so paging starts again.
        """
        if cursor is None:
            return None
        last = decode_live_cursor(cursor, self._key, bound)
        if any(isinstance(value, str) and OLD_ROW_ID.fullmatch(value) for value in last):
            raise BridgeError('cursor_expired')
        return last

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

    def _heads(self, adapter, streams, type_sql):
        """The kept attachment-key heads, newest-row records and checksums of the shards of streams,
        {relative: ({table: head}, {table: newest}, {table: checksum})}.

        A head (next, upto, emitted) of one table says: at or below upto, its newest key of type_sql has the sort of
        the largest value in emitted at or below the new start, else next (None: no key). newest is the table's
        newest row (adapter.newest_rows) and checksum its adapter.attachment_sums value, both read before the keys
        of its head. A shard keeps its heads while its stat signature stays the same. When only its size or time
        changed (a write), each of its heads waits for a check, which runs when a call first scans its table: the
        head stays when the row that newest names is unchanged, no row above it is of type_sql and the checksum
        is the same, which an append of other messages leaves true. Any other table loses its head and opens
        again. A replaced file (another database ID or inode) loses every head. Not seen: a write that changes
        only the create_time of a row of a table checked by an index (attachment_sums). A scan that reaches such
        a table finds a key above its head (source_changed in _head_groups); a page that stops before it can
        leave that row out until the head is dropped.
        """
        kept = self._caches.setdefault('attachment_heads', {})
        shards = {}
        for schema, table, _ in streams:
            shards.setdefault(schema.relative_path, (schema, set()))[1].add(table)
        for relative, (schema, scanned) in shards.items():
            signature = file_signature(adapter, (relative,))  # before the checks, so a later write checks again
            old = kept.get(relative)
            changed = old is not None and old[0] != signature
            # (path, database ID) and the inode of the .db file name the same file; anything else is a new one.
            if old is None or changed and (old[0][0][:2] != signature[0][:2] or None in (old[0][0][2], signature[0][2])
                                           or old[0][0][2][0] != signature[0][2][0]):
                kept[relative] = (signature, {}, {}, {}, set())
                continue
            _, heads, newest, sums, waiting = old
            if changed:
                for table in [t for t in newest if t not in heads or schema.table(t) is None]:
                    del newest[table], sums[table]
                for table in [t for t in heads if t not in newest]:
                    del heads[table]
                waiting = set(heads)  # the new signature covers every head of the shard, also outside this call
            check = sorted(t for t in waiting if t in scanned and t in heads)
            if check:
                rows = adapter.newest_rows(schema, check)
                same = [t for t, now in rows.items()
                        if now == newest[t] or (now is not None and (newest[t] is None or now[0] > newest[t][0])
                                                and adapter.appended_only(schema, t, newest[t], type_sql))]
                found = adapter.attachment_sums(schema, {t: rows[t] for t in same}, type_sql)
                for table in check:
                    if table in found and found[table] == sums[table]:
                        newest[table] = rows[table]
                    else:
                        del heads[table], newest[table], sums[table]
                waiting = waiting - set(check)
            kept[relative] = (signature, heads, newest, sums, waiting)
        return {relative: kept[relative][1:4] for relative in shards}

    def _head_groups(self, adapter, streams, start, after_id, heads, **filters):
        """_groups newest first over attachment-type keys, opening only the tables whose kept head can reach the scan.

        A table opens when its bound (the kept head, or unknown) is the largest left, so a page reads the few tables
        near its place instead of the head of every table. Each table's next key and the keys it gave are kept
        (_heads) when the scan stops, also on an error, so the next call goes on from them. The first call on a
        large account opens many tables it has no head for: near the soft deadline, after at least one such
        open, it raises index_building, and a call_timeout after such an open becomes index_building (_source)
        until every such table is open. Each call so turns at least one unknown table into a kept one, and the
        next call opens only the rest.
        """
        ids = adapter.identities.self_ids
        unknown = math.inf
        place = unknown if start is None else start

        def bound(schema, table):
            head = heads[schema.relative_path][0].get(table)
            if head is None or place > head[1]:
                return unknown
            return next((sort for sort in head[2] if sort <= place), head[0])
        heap, opened, emitted = [], {}, {}
        for index, (schema, table, _) in enumerate(streams):
            limit = bound(schema, table)
            if limit is not None:
                heap.append((-limit, 0, index, None))
        heapq.heapify(heap)
        # The tables no call has opened at this place, by shard; each needs its newest row before its first open.
        unknown_tables = {}
        for negative, _, index, _ in heap:
            if -negative == unknown:
                unknown_tables.setdefault(streams[index][0].relative_path, []).append(streams[index][1])
        left = [sum(map(len, unknown_tables.values()))]
        tried = set()  # (relative path, table) whose newest row and checksum this call read, kept or not

        def keys():
            # The top entry leaves the heap only after its table's next key was read, so the heap, opened and
            # emitted agree after every step, also when a read fails: keep() can always save them.
            opens = 0
            while heap:
                negative, verified, index, key = heap[0]
                schema, table, senders = streams[index]
                if not verified:
                    first = -negative == unknown  # a table no call has opened at this place yet
                    if first:
                        if opens and budget.soft_expired():
                            raise BridgeError('index_building')  # the opens so far are kept; the next call goes on
                        # A call that keeps a table it opened first has made progress, so a timeout anywhere
                        # later in it is index_building: the next call does not open that table again.
                        self._building = self._call
                        newest = heads[schema.relative_path][1]
                        if table not in newest and (schema.relative_path, table) not in tried:
                            # Before the keys, so a row written in between makes the next check open it again.
                            unread = [t for t in unknown_tables[schema.relative_path]
                                      if t not in newest and (schema.relative_path, t) not in tried]
                            tried.update((schema.relative_path, t) for t in unread)
                            rows = adapter.newest_rows(schema, unread)
                            sums = adapter.attachment_sums(schema, rows, filters.get('type_sql'))
                            # Only with its checksum, so no kept head lacks one after an error; a table without one
                            # is read again by the next call.
                            newest.update((t, rows[t]) for t in sums)
                            heads[schema.relative_path][2].update(sums)
                    found = iter(adapter.message_keys(schema, table, descending=True, start=start, senders=senders, **filters))
                    following = next(found, None)
                    opened[index], emitted[index] = found, []
                    if first:
                        opens += 1
                        self._progress = self._call  # kept by keep(), so a timeout from here on is index_building
                        left[0] -= 1
                        if not left[0]:
                            self._building = None  # every table is open: a later timeout in this call is call_timeout
                else:
                    following = next(opened[index], None)
                    emitted[index].append(key[0])
                if following is None:
                    heapq.heappop(heap)
                else:
                    if not verified and -negative != unknown and following[0] > -negative:
                        # A kept head below a key that exists: the shard changed under the same signature.
                        self._caches.pop('attachment_heads', None)
                        raise BridgeError('source_changed')
                    heapq.heapreplace(heap, (-following[0], 1, index, (following[0], schema.database_id, table, following[1])))
                if verified:
                    yield key

        def keep():
            following = {index: key[0] for _, verified, index, key in heap if verified}
            for index in opened:
                schema, table, _ = streams[index]
                kept = heads[schema.relative_path][0]
                head = (following.get(index), place, tuple(sorted(set(emitted[index]), reverse=True)))
                old = kept.get(table)
                if old is not None and old[1] > place and (old[0] is None or old[0] <= place):
                    # The old head knows every key between this place and its own: join them, so a later scan
                    # from higher up (a first page again) still finds this table without opening it.
                    above = {sort for sort in old[2] if sort > place}
                    if len(above) + len(head[2]) <= MAX_KEPT_KEYS:
                        head = (head[0], old[1], tuple(sorted(above | set(head[2]), reverse=True)))
                kept[table] = head
        try:
            for sort, keyed in groupby(keys(), key=lambda k: k[0]):
                group = []
                for _, database_id, table, local_id in keyed:
                    group.append((ids.message(database_id, table, local_id), database_id, table, local_id))
                    if len(group) > MAX_TIE_GROUP:
                        raise BridgeError('timeline_tie_limit')
                group.sort(reverse=True)
                if after_id is not None and sort == start:
                    group = [k for k in group if k[0] < after_id]
                if group:
                    yield sort, group
        finally:
            keep()

    def _groups(self, adapter, streams, *, descending=False, start=None, after_id=None, **filters):
        """Yield (sort, [(message_id, database_id, table, local_id), ...]) over (schema, table, senders) streams.

        A group holds every key with one sort value, ordered by message ID (descending with descending=True),
        so pages equal the v0.2.0 order (time, then message ID). start resumes at a sort value; keys of that
        group at or before after_id are dropped. A group over MAX_TIE_GROUP raises timeline_tie_limit.
        Each stream carries its own Name2Id sender rowids (None for no sender filter).
        """
        ids = adapter.identities.self_ids

        def keyed(schema, table, senders):  # a function, so each stream binds its own schema and table
            for sort, local_id in adapter.message_keys(schema, table, descending=descending, start=start, senders=senders, **filters):
                yield sort, schema.database_id, table, local_id
        iterators = [keyed(schema, table, senders) for schema, table, senders in streams]
        merged = heapq.merge(*iterators, key=lambda k: k[0], reverse=descending)
        for sort, keys in groupby(merged, key=lambda k: k[0]):
            group = []
            for _, database_id, table, local_id in keys:
                group.append((ids.message(database_id, table, local_id), database_id, table, local_id))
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
        """The decoded Message that a message ID names; raises message_not_found.

        The ID carries its shard, table and row, so one row is read. An ID of another account, or one with a changed
        character, fails its seal and locates nothing. The ID names a place, not a content: a row that WeChat wrote
        again at the same row ID is returned. The recomputed ID is compared as a second check; it is equal while the
        ID seals only the place.
        """
        located = adapter.identities.self_ids.locate('message', message_id)
        if located is None:
            raise BridgeError('message_not_found')
        db, table, local_id, _ = located
        username = people['tables'].get(table)
        for schema in self._shards(adapter):
            if database_prefix(schema.database_id) == db:
                if username is None or schema.table(table) is None:
                    break  # a table this shard does not hold names no row here
                message = adapter.messages_at(schema, table, username, [local_id]).get(local_id)
                if message is not None and message.message_id == message_id:
                    return message
        raise BridgeError('message_not_found')

    def message_conversation(self, message_id: str) -> str:
        """The conversation ID that holds one message, for the send context check; the row itself is read."""
        valid_id(message_id, 'message')
        with self._source() as adapter:
            _, people = self._people(adapter)
            return self._find_message(adapter, people, message_id).conversation_id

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
        """Attachment metadata with an unverified availability label, newest message first, then attachment ID.

        With message_id, only the attachments of that message, in attachment ID order. Near the call deadline a
        partial page returns with scan_incomplete and a cursor at the scan point. Without message_id, any page
        can raise index_building while it reads tables that have no kept head (_head_groups). Raises
        invalid_filter.
        """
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
        if last is not None and not (
                [type(v) for v in last] == [str] and message_id is not None
                or [type(v) for v in last] == [int, str] and message_id is None
                and (last[1] == AFTER_ATTACHMENTS or last[1].startswith('attachment_'))):
            raise BridgeError('invalid_cursor')

        def wanted(ref):
            return ((kind is None or ref.kind == kind) and (representation is None or ref.representation == representation)
                    and (availability is None or attachment_availability(asdict(ref)) == availability))
        with self._source() as adapter:
            _, people = self._people(adapter)
            hardlinks = self._hardlinks(adapter)
            scan_point = cursor_key = None
            if message_id is not None:
                message = self._find_message(adapter, people, message_id)
                refs = sorted((r for r in adapter.attachment_refs(message) if wanted(r) and (not last or r.attachment_id > last[0])),
                              key=lambda r: r.attachment_id)[:limit + 1]
                if len(refs) > limit:
                    cursor_key = [refs[limit - 1].attachment_id]
            else:
                tables = [(s, t, None) for s, t in adapter.all_message_tables() if t in people['tables']]
                start = last[0] if last else None
                picked = []
                heads = self._heads(adapter, tables, ATTACHMENT_TYPE_SQL)
                groups = self._head_groups(adapter, tables, start, None, heads, type_sql=ATTACHMENT_TYPE_SQL)
                try:
                    for sort, group in groups:
                        decoded = self._decode(adapter, people, [k[1:] for k in group])
                        found = []
                        for key in group:
                            message = decoded.get(key[1:])
                            if message is None:
                                continue
                            found += [(sort, ref) for ref in adapter.attachment_refs(message)
                                      if wanted(ref) and not (last and sort == last[0] and ref.attachment_id <= last[1])]
                        found.sort(key=lambda r: r[1].attachment_id)
                        picked += found
                        if len(picked) > limit:
                            break
                        # The resumed group itself is never a scan point, so every partial page moves forward.
                        if budget.soft_expired() and sort != start:
                            scan_point = [sort, AFTER_ATTACHMENTS]
                            break
                finally:
                    groups.close()  # saves the kept heads under the lock, also on an error
                refs = [ref for _, ref in picked[:limit + 1]]
                if len(picked) > limit:
                    scan_point, cursor_key = None, [picked[limit - 1][0], picked[limit - 1][1].attachment_id]
            self._keep_hardlinks(adapter, hardlinks)
            items = [self._attachment_item(r) for r in refs[:limit]]
            _budget(items)
            token = self._token(bound, scan_point if scan_point is not None else cursor_key) if (scan_point or cursor_key) else None
            return self._result(items, next_cursor=token, scan_incomplete=scan_point is not None)

    def list_missing_attachments(self, conversation_id: str | None = None, *, kind: str | None = None, limit: int = DEFAULT_RECORDS,
                                 cursor: str | None = None) -> dict:
        """Original files and images that never reached this Mac, newest first, each with where to find it in WeChat.

        Order: message time descending, then attachment ID ascending. Any page can raise index_building while it
        reads tables that have no kept head (_head_groups). Raises invalid_filter, conversation_not_found,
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
            heads = self._heads(adapter, tables, ATTACHMENT_TYPE_SQL)
            groups = self._head_groups(adapter, tables, start, None, heads, type_sql=ATTACHMENT_TYPE_SQL)
            try:
                for sort, group in groups:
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
                        scan_point = [sort, AFTER_ATTACHMENTS]
                        break
            finally:
                groups.close()  # saves the kept heads under the lock, also on an error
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
        """(AttachmentRef, (shard, table, local_id)) for one attachment ID; raises attachment_not_found.

        The ID names its message row; the refs recomputed from that row must contain the ID.
        """
        located = adapter.identities.self_ids.locate('attachment', attachment_id)
        if located is None:
            raise BridgeError('attachment_not_found')
        db, table, local_id, _ = located
        for schema in self._shards(adapter):
            if database_prefix(schema.database_id) == db:
                if schema.table(table) is None:
                    break  # a table this shard does not hold names no row here
                where = (schema.relative_path, table, local_id)
                for ref in self._refs_at(adapter, people, [where]).get(where, ()):
                    if ref.attachment_id == attachment_id:
                        return ref, where
        raise BridgeError('attachment_not_found')

    def attachment_ref(self, attachment_id: str) -> AttachmentRef:
        """The current AttachmentRef for one attachment ID, recomputed from the one message row the ID names.

        Raises attachment_not_found when that row is gone or no longer yields the ID.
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

    def proof_texts(self, conversation_id: str) -> tuple:
        """The recent text messages that only this conversation holds, newest first, for the send window check.

        A chat window shows the newest messages of one conversation and no conversation ID. A text that the databases
        hold for this conversation and for no other conversation ties a window that shows it to this conversation.
        The texts are text messages among the newest PROOF_NEAR messages that are likely to show as a bubble
        (PROOF_SHOWN_SQL). A text is left out when any other conversation, direct or group, holds it among its newest
        PROOF_TAIL text messages, or in a row of another type that is not older than those: as what the decoder
        gives as its text, as the text that a reply quotes, or as a text that its payload stores (stored_texts), so
        a greeting that many chats share proves nothing, and neither does the title of a link. At most PROOF_MAX_TEXTS texts of
        PROOF_MIN_CHARACTERS to PROOF_MAX_CHARACTERS characters each are given. An empty tuple means the databases
        hold no such text. Raises conversation_not_found, plus the read codes.
        """
        valid_id(conversation_id, 'conversation')
        with self._source() as adapter:
            _, people = self._people(adapter)
            record = people['by_id'].get(conversation_id)
            if record is None:
                raise BridgeError('conversation_not_found')
            tails = self._text_tails(adapter, people, conversation_id)
            elsewhere = set()
            for other in people['records']:
                if other['conversation_id'] != conversation_id:
                    bubbles, others = tails[other['conversation_id']]
                    for _, _, texts in bubbles:
                        elsewhere.update(texts)
                    elsewhere.update(others)
            proof = []
            for position, is_text, texts in tails[conversation_id][0]:
                if len(proof) == PROOF_MAX_TEXTS or position >= PROOF_NEAR:
                    break
                text = texts[0] if is_text and texts else None
                if (text and PROOF_MIN_CHARACTERS <= len(text) <= PROOF_MAX_CHARACTERS
                        and text not in elsewhere and text not in proof):
                    proof.append(text)
            return tuple(proof)

    def _text_tails(self, adapter, people, asked):
        """{conversation ID: (bubbles, others)} of every conversation; see _text_tail for the two parts.

        While no message database has changed, the last answer is given again; the asked conversation is first
        read again when its part is a kept one. After a change, a conversation is read again unless the rows
        that its kept answer came from are the same rows: its tables, their database file, and a checksum
        (adapter.window_sums) of every row from the first row that is not older than its oldest counted text
        message (adapter.window_starts), or of every row when it has fewer than PROOF_TAIL of them. The message
        tables have no index on the time, so the range is one of row IDs, which SQLite reads without the older
        rows. A new, removed or changed row there gives another checksum. The asked conversation is always read
        again after a change, as its proof must be what its chat shows now. An answer is kept for the next call only
        when the message database files were the same before its rows were read and after their checksum was read,
        so a write between the two reads cannot hide behind the checksum. No kept answer is used for longer than
        PROOF_KEEP_SECONDS. Not seen in another conversation until then, or until it gets a new row: a write that
        changes only the content of a message to a content of the same length, and a write to a row that is stored
        before the range (a time that moves into the range, a new row with an old row ID).
        """
        shards = [schema.relative_path for schema in self._shards(adapter)]
        signature = file_signature(adapter, shards)
        key = (signature, tuple(sorted(r['conversation_id'] for r in people['records'])))
        now = time.monotonic()
        files = {entry[0]: (entry[1], entry[2][0] if entry[2] else None) for entry in signature}   # database ID, inode

        def tables_of(records):
            return {r['conversation_id']: tuple(adapter.message_tables(r['source_username'])) for r in records}

        def named(tables):
            return {found: tuple((schema.relative_path, table) + files.get(schema.relative_path, (None, None))
                                 for schema, table in tables[found]) for found in tables}

        def read(records, tables, names):
            """A part for each record: (names, range starts, checksum, tail, time of the read, files at the read).
            The checksum and the files are None when a message file changed while the rows were read."""
            parts = {}
            for offset in range(0, len(records), PROOF_CHUNK):
                before = file_signature(adapter, shards)
                tails = {r['conversation_id']: self._text_tail(adapter, r['source_username'], tables[r['conversation_id']])
                         for r in records[offset:offset + PROOF_CHUNK]}
                starts = self._window_starts(adapter, {found: (tables[found], bound) for found, (_, _, bound) in tails.items()})
                sums = self._window_sums(adapter, {found: (tables[found], starts[found]) for found in starts})
                quiet = file_signature(adapter, shards) == before
                for found, (bubbles, others, _) in tails.items():
                    parts[found] = (names[found], starts.get(found), sums.get(found) if quiet else None, (bubbles, others), now,
                                    before if quiet else None)
            return parts

        hit = self._caches.get('text_tails')
        kept = self._caches.get('text_tail_parts') or {}
        # While no message file has changed, the whole answer is given again, but only while its oldest part is young
        # enough, and only when the part of the asked conversation was read from these very files: a part that was
        # kept by its checksum can be out of date, and the proof of the asked conversation must not be.
        if hit is not None and hit[0] == key and 0 <= now - hit[2] < PROOF_KEEP_SECONDS:
            if asked in kept and kept[asked][5] == signature:
                return hit[1]
            record = people['by_id'].get(asked)
            if record is not None:
                tables = tables_of([record])
                own = read([record], tables, named(tables))
                if own[asked][5] == signature:
                    self._caches['text_tail_parts'] = kept | own
                    self._caches['text_tails'] = (key, hit[1] | {asked: own[asked][3]}, hit[2])
                    return self._caches['text_tails'][1]
        tables = tables_of(people['records'])
        names = named(tables)
        check = [found for found in tables if found != asked and found in kept and kept[found][0] == names[found]
                 and kept[found][1] is not None and kept[found][2] is not None
                 and 0 <= now - kept[found][4] < PROOF_KEEP_SECONDS]
        sums = self._window_sums(adapter, {found: (tables[found], kept[found][1]) for found in check})
        parts = {found: kept[found] for found in check if sums.get(found) == kept[found][2]}
        parts |= read([r for r in people['records'] if r['conversation_id'] not in parts], tables, names)
        self._caches['text_tail_parts'] = parts
        tails = {found: part[3] for found, part in parts.items()}
        self._caches['text_tails'] = (key, tails, min((part[4] for part in parts.values()), default=now))
        return tails

    @staticmethod
    def _window_starts(adapter, wanted):
        """{conversation ID: for each of its tables the first local_id of the checksum range, or None for every row}
        for wanted, {conversation ID: (tables, create_time bound or None)}; a conversation with a table whose start
        could not be read is left out."""
        by_shard = {}
        for tables, bound in wanted.values():
            if bound is not None:
                for schema, table in tables:
                    by_shard.setdefault(schema.relative_path, (schema, {}))[1][table] = bound
        found = {path: adapter.window_starts(schema, times) for path, (schema, times) in by_shard.items()}
        starts = {}
        for conversation_id, (tables, bound) in wanted.items():
            got = tuple(None if bound is None else found[schema.relative_path].get(table, ...) for schema, table in tables)
            if not any(start is ... for start in got):   # a start of 0 (an empty table) is a start
                starts[conversation_id] = got
        return starts

    @staticmethod
    def _window_sums(adapter, wanted):
        """{conversation ID: the adapter.window_sums value of each of its tables} for wanted, {conversation ID:
        (tables, the first local_id of each table's range or None)}; a conversation with a table whose checksum
        could not be read is left out."""
        by_shard = {}
        for tables, starts in wanted.values():
            for (schema, table), start in zip(tables, starts):
                by_shard.setdefault(schema.relative_path, (schema, {}))[1][table] = start
        found = {path: adapter.window_sums(schema, lowers) for path, (schema, lowers) in by_shard.items()}
        sums = {}
        for conversation_id, (tables, _) in wanted.items():
            got = tuple(found[schema.relative_path].get(table) for schema, table in tables)
            if None not in got:
                sums[conversation_id] = got
        return sums

    @staticmethod
    def _text_tail(adapter, username, tables):
        """(bubbles, others, bound) of one conversation's tables.

        bubbles is ((position, is a text message, texts), ...) of the newest PROOF_TAIL text messages
        (PROOF_TEXT_SQL), newest first, where position is the place of the message among the newest PROOF_NEAR rows
        that are likely to show as a bubble (PROOF_SHOWN_SQL; 0 is the newest, PROOF_NEAR means not among them),
        and texts holds the text of the message; for a row that the decoder gives no text for, texts holds what its payload stores (stored_texts).
        others holds the texts of the rows of every other type that are not older than the oldest of those text
        messages, from at most the newest PROOF_OTHERS of them: what the decoder gives as text, the text that a
        reply quotes, and what the payload stores. bound is the create_time of that oldest text message, or None
        when fewer than PROOF_TAIL text messages exist or it has no valid time: both parts come only from rows with
        a create_time of at least bound.
        """
        def newest(type_sql, most, lower=None):
            keys = []
            for schema, table in tables:
                stream = adapter.message_keys(schema, table, descending=True, lower=lower, type_sql=type_sql,
                                              batch_size=min(most, 200))
                for count, (sort, local_id) in enumerate(stream):
                    if count >= most:
                        break
                    keys.append((sort, local_id, schema, table))
            keys.sort(key=lambda key: (key[0], key[1]), reverse=True)
            return keys[:most]

        def decoded(keys):
            found = {}
            for schema, table in {(key[2].relative_path, key[3]): (key[2], key[3]) for key in keys}.values():
                ids = [key[1] for key in keys if key[2].relative_path == schema.relative_path and key[3] == table]
                for local_id, message in adapter.messages_at(schema, table, username, ids).items():
                    found[(schema.relative_path, table, local_id)] = message
            return [found.get((key[2].relative_path, key[3], key[1])) for key in keys]

        def texts_of(message):
            if message is None:
                return ()
            quoted = message.reply.quoted_text if message.reply is not None else None
            texts = [text for text in (message.text, quoted) if isinstance(text, str) and text]
            # A group text is stored as "sender:" and a line break before the words, and the chat shows the words
            # alone. The decoder keeps a prefix that it cannot tie to the sender, so the words count on their own too.
            texts += [text.split(':\n', 1)[1] for text in texts if ':\n' in text and text.split(':\n', 1)[1]]
            # The exact text stays first: it is the proof text. A chat may show a text without the white space around it.
            texts += [text.strip() for text in texts if text.strip() != text and text.strip()]
            return tuple(texts)

        def stored(keys):
            found = {}
            for schema, table in {(key[2].relative_path, key[3]): (key[2], key[3]) for key in keys}.values():
                ids = [key[1] for key in keys if key[2].relative_path == schema.relative_path and key[3] == table]
                for local_id, data in adapter.payloads_at(schema, table, ids).items():
                    found[(schema.relative_path, table, local_id)] = stored_texts(data)
            return [found.get((key[2].relative_path, key[3], key[1]), ()) for key in keys]

        keys = newest(PROOF_TEXT_SQL, PROOF_TAIL)
        rows = []
        for key, message in zip(keys, decoded(keys)):
            is_text = message is not None and message.type == 'text' and isinstance(message.text, str) and bool(message.text)
            rows.append((key, is_text, texts_of(message)))
        # A counted row that the decoder gives no text for (a NUL, bytes that are not UTF-8, a subtype) still shows.
        unclear = [key for key, is_text, _ in rows if not is_text]
        extra = dict(zip(((key[2].relative_path, key[3], key[1]) for key in unclear), stored(unclear)))
        # The first number is the place of the row among the newest PROOF_NEAR rows that are likely to show as a
        # bubble (0 is the newest), and PROOF_NEAR for a row that is not among them.
        near = {(key[2].relative_path, key[3], key[1]): place for place, key in enumerate(newest(PROOF_SHOWN_SQL, PROOF_NEAR))}
        bubbles = tuple((near.get((key[2].relative_path, key[3], key[1]), PROOF_NEAR), is_text,
                         texts + extra.get((key[2].relative_path, key[3], key[1]), ()))
                        for key, is_text, texts in rows)
        # With fewer text messages than PROOF_TAIL, or an oldest one without a valid time, no time bounds the others.
        oldest = keys[-1][0] if len(keys) == PROOF_TAIL and keys[-1][0] != NO_TIME else None
        others = []
        other_keys = newest(PROOF_OTHER_SQL, PROOF_OTHERS, oldest)
        for message, texts in zip(decoded(other_keys), stored(other_keys)):
            others.extend(texts_of(message))
            others.extend(texts)
        return bubbles, tuple(dict.fromkeys(others)), oldest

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
