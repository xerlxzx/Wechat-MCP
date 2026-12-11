"""Moments tools on the live layer: a compact in-memory index of sns.db, paged newest first, parsed per page.

Adapted from github.com/ethanyzhang/Wechat-MCP (MIT).

The index holds one small entry per post or notification (sort time, opaque ID, rowid, author and the
normalized post text for the query filter), never the parsed records. Each page reads its rows again by
rowid, parses them and checks the ID, so a page shows the row as it is now. The index is keyed by the stat
signature of sns.db. A build that reaches the call's soft deadline keeps its progress for the next call.
Until a first build completes, the page returns scan_incomplete with a cursor at the caller's position;
after that, the last complete index serves while a build for a changed sns.db runs (see _index).
"""
from bisect import bisect_left
from dataclasses import asdict
import json

from ..adapters import moments as sns
from ..core import budget
from ..core.clock import now_utc
from ..core.errors import BridgeError
from ..core.limits import DEFAULT_RECORDS
from ..core.serialize import compact_json
from .cursor import binding
from .query import public_record, query_text, timestamp, valid_id, valid_limit
from .tokenize import normalize

# Bounds of what the index holds in memory; a larger feed raises moments_feed_limit.
MAX_FEED_ENTRIES = 200000
MAX_SEARCH_CHARACTERS = 50000000
LIST_COMMENTS, LIST_LIKES = 5, 10   # entries per post in list_moments; get_moment returns all parsed ones
# A page stops adding items at this many bytes of JSON, well inside the 1 MiB wire bound of a tool reply.
PAGE_BYTES = 786432
# A cursor position above every key, for a first page that ended before the index was complete.
TOP = [sns.MAX_TIME + 1, ""]
# Fields kept in memory only; never returned.
PRIVATE = ("time_sort",)


class _Index:
    """The build state and, once complete, the sorted entries of one index kind for one sns.db signature."""
    def __init__(self, signature, database_id):
        self.signature, self.database_id = signature, database_id
        self.phase, self.after, self.complete = 0, None, False
        self.failed = False     # the build raised moments_feed_limit; it holds no entries
        self.top = {}           # tid -> [read flag (None when rows disagree), latest feed time, that row's rowid]
        self.with_body = set()  # tids that have a body row in the timeline table
        self.summaries = None   # [(tid, rowid)] of posts with only a feed row, read in the last phase
        self.entries = []       # see _add
        self.characters = 0
        self.keys = self.by_id = None

    def add(self, sort, opaque_id, kind, rowid, author_id=None, text=None, read_flag=None, fallback=None):
        if len(self.entries) >= MAX_FEED_ENTRIES:
            raise BridgeError("moments_feed_limit")
        search = normalize(text) if text else ""
        self.characters += len(search)
        if self.characters > MAX_SEARCH_CHARACTERS:
            raise BridgeError("moments_feed_limit")
        self.entries.append((sort, opaque_id, kind, rowid, author_id, search, read_flag, fallback))

    def finish(self):
        # One entry per ID: a post with two body rows keeps the first, as the timeline read sees them.
        seen, unique = set(), []
        for entry in self.entries:
            if entry[1] not in seen:
                seen.add(entry[1])
                unique.append(entry)
        unique.sort(key=lambda e: (e[0], e[1]))
        self.entries, self.keys = unique, [(e[0], e[1]) for e in unique]
        self.by_id = {e[1]: e for e in unique}
        self.top = self.with_body = self.summaries = None
        self.complete = True


def _feed_step(index, source, identities):
    """Read one page of the feed build; False when the build is complete."""
    if index.phase == 0:   # feed rows: read flag and latest time per post
        rows = source.page("top", sns.TOP_KEY_COLUMNS, after=index.after, size=200)
        for row in rows:
            tid = row["tid"]
            if type(tid) is not int:
                continue
            flag = row["is_read"] if type(row["is_read"]) is int else None
            created = row["create_time"] if sns.iso(row["create_time"])[0] else None
            item = index.top.get(tid)
            if item is None:
                if len(index.top) >= MAX_FEED_ENTRIES:
                    raise BridgeError("moments_feed_limit")
                item = index.top[tid] = [flag, created, row["bridge_rowid"]]
                continue
            if item[0] != flag:
                item[0] = None   # the feed rows of one post disagree: the flag is unknown
            if created is not None and (item[1] is None or created > item[1]):
                item[1], item[2] = created, row["bridge_rowid"]
        return _advance(index, rows, 200)
    if index.phase == 1:   # body rows: parse each post once for its time, author and text
        rows = source.page("timeline", sns.TIMELINE_COLUMNS, after=index.after, size=sns.CONTENT_PAGE)
        for row in rows:
            tid = row["tid"]
            if type(tid) is not int or tid in index.with_body:
                continue
            index.with_body.add(tid)
            flag, fallback = (index.top.get(tid) or [None, None])[:2]
            moment = sns.parse_moment(tid, row["user_name"], row["content"], identities, read_flag=flag, fallback_time=fallback)
            index.add(moment.time_sort, moment.moment_id, "t", row["bridge_rowid"], moment.author_id, moment.text, flag, fallback)
        return _advance(index, rows, sns.CONTENT_PAGE)
    if index.summaries is None:   # posts with a feed row and no body
        index.summaries = sorted((tid, item[2]) for tid, item in index.top.items() if tid not in index.with_body)
    batch = index.summaries[:200]
    found = source.rows_at("top", sns.TOP_COLUMNS, [rowid for _, rowid in batch])
    index.summaries = index.summaries[200:]   # only after the read: a failed read keeps the batch for the next call
    for tid, rowid in batch:
        row = found.get(rowid)
        if row is None or row["tid"] != tid:
            continue
        moment = sns.summary_moment(tid, row["username"], row["summary"], row["create_time"], identities, read_flag=index.top[tid][0])
        index.add(moment.time_sort, moment.moment_id, "s", rowid, moment.author_id, moment.text, index.top[tid][0])
    return bool(index.summaries)


def _notification_step(index, source, identities):
    rows = source.page("messages", sns.MESSAGE_KEY_COLUMNS, after=index.after, size=200)
    table = source.tables["messages"]
    for row in rows:
        if type(row["local_id"]) is not int:
            continue
        feed = row["feed_id"] if type(row["feed_id"]) is int else None
        index.add(sns.iso(row["create_time"])[1], sns.notification_id(identities, source.database_id, table, row["local_id"]),
                  "n", row["bridge_rowid"], sns.moment_id(identities, feed) if feed is not None else None)
    if len(rows) < 200:
        return False
    index.after = rows[-1]["bridge_rowid"]
    return True


def _advance(index, rows, size):
    """Move to the next phase when a page came back short; True while the build has more to read."""
    if len(rows) == size:
        index.after = rows[-1]["bridge_rowid"]
        return True
    index.phase, index.after = index.phase + 1, None
    return True


def _index(repository, adapter, source, kind):
    """The index of kind ('moments' or 'moment_notifications') to serve, or None while the first build runs.

    A complete index serves until a build for a changed sns.db completes. That build keeps the signature it
    started with and continues across later changes of sns.db: pages read their rows again and check each ID,
    so an entry that a write made stale is left out. A build for a newer signature starts only after the
    running one completes. A build reads at least one page per call, so it moves forward; while an older
    index can serve, it stops at half of the call's remaining time so the page keeps time to scan.
    At most two indexes of a kind are held: the serving one and the build. A build that went over the bound
    keeps no entries and raises moments_feed_limit again until sns.db changes.
    """
    from .live import file_signature
    signature = file_signature(adapter, (sns.SNS_DB,))
    name, pending = kind + ':index', 'rebuild:' + kind + ':index'
    caches = repository._caches
    for key in (name, pending):
        if key in caches and caches[key].database_id != source.database_id:
            del caches[key]   # another database ID is another database
    serving = caches.get(name)
    if serving is not None and serving.signature == signature:
        caches.pop(pending, None)
        return serving
    index = caches.get(pending)
    if index is not None and index.failed:
        if index.signature == signature:
            raise BridgeError('moments_feed_limit')
        index = None   # sns.db changed since the build went over the bound: try again
    if index is None:
        index = caches[pending] = _Index(signature, source.database_id)
    half = budget.remaining() / 2   # infinite outside a call budget
    step = _feed_step if kind == 'moments' else _notification_step
    try:
        while step(index, source, adapter.identities):
            if budget.soft_expired() or (serving is not None and budget.remaining() < half):
                return serving
    except BridgeError as error:
        if error.code == 'moments_feed_limit':
            failed = caches[pending] = _Index(index.signature, index.database_id)
            failed.failed = True
        raise
    index.finish()
    caches[name] = index
    del caches[pending]
    return index


def _window(start, end):
    lower, upper = timestamp(start), timestamp(end)
    if lower is not None and upper is not None and lower > upper:
        raise BridgeError('invalid_time_range')
    return lower, upper


def _last(cursor_last):
    """The [sort, id] of a decoded cursor; a signed cursor of another shape is invalid_cursor."""
    if cursor_last is None:
        return None
    if len(cursor_last) != 2 or type(cursor_last[0]) is not int or not isinstance(cursor_last[1], str):
        raise BridgeError('invalid_cursor')
    return cursor_last


def _select(index, last, keep, limit):
    """(entries newest first after last that pass keep, up to limit + 1; scan point or None)."""
    position = len(index.keys) if last is None else bisect_left(index.keys, (last[0], last[1]))
    selected = []
    for count, at in enumerate(range(position - 1, -1, -1)):
        entry = index.entries[at]
        if keep(entry):
            selected.append(entry)
            if len(selected) > limit:
                return selected, None
        if count % 2000 == 1999 and budget.soft_expired():
            return selected, [entry[0], entry[1]]
    return selected, None


def _names(repository, adapter):
    """contact ID -> display name from the contact cache (keyed on contact.db only)."""
    by_id = repository._contacts(adapter)['by_id']
    return lambda contact_id: (by_id.get(contact_id) or {}).get('display_name') if contact_id else None


def _public(record):
    """The record as the wire carries it (tuples become lists), without the private fields."""
    return json.loads(compact_json({k: v for k, v in public_record(record).items() if k not in PRIVATE}))


def _moment_items(repository, adapter, source, entries, *, trim):
    """Parse the posts of entries again from their rows; a row that changed its post is left out."""
    timeline = {e[3]: e for e in entries if e[2] == 't'}
    summary = {e[3]: e for e in entries if e[2] == 's'}
    rows = {}
    for kind, wanted, columns, size in (('t', timeline, sns.TIMELINE_COLUMNS, sns.CONTENT_PAGE), ('s', summary, sns.TOP_COLUMNS, 200)):
        rowids = list(wanted)
        for begin in range(0, len(rowids), size):
            for rowid, row in source.rows_at('timeline' if kind == 't' else 'top', columns, rowids[begin:begin + size]).items():
                rows[(kind, rowid)] = row
    name = _names(repository, adapter)
    identities = adapter.identities
    items = []
    for entry in entries:
        row = rows.get((entry[2], entry[3]))
        if row is None or type(row['tid']) is not int:
            continue
        if entry[2] == 't':
            moment = sns.parse_moment(row['tid'], row['user_name'], row['content'], identities, read_flag=entry[6], fallback_time=entry[7])
        else:
            moment = sns.summary_moment(row['tid'], row['username'], row['summary'], row['create_time'], identities, read_flag=entry[6])
        if moment.moment_id != entry[1]:
            continue
        item = _public(asdict(moment))
        if trim:
            item['comments'], item['likes'] = item['comments'][-LIST_COMMENTS:], item['likes'][:LIST_LIKES]
            item['comments_truncated'] = item['comments_truncated'] or item['comment_count'] > len(item['comments'])
            item['likes_truncated'] = item['likes_truncated'] or item['like_count'] > len(item['likes'])
        item['author_display_name'] = name(item['author_id']) or item['author_nickname']
        for person in item['likes'] + item['comments']:
            person['display_name'] = name(person['user_id']) or person['nickname']
            if 'reply_to_user_id' in person:
                person['reply_to_display_name'] = name(person['reply_to_user_id'])
        items.append((entry, item))
    return items


def _notification_items(repository, adapter, source, entries):
    found = source.rows_at('messages', sns.MESSAGE_COLUMNS, [e[3] for e in entries])
    name = _names(repository, adapter)
    items = []
    for entry in entries:
        row = found.get(entry[3])
        if row is None or type(row['local_id']) is not int:
            continue
        record = sns.notification(row, adapter.identities, source.database_id, source.tables['messages'])
        if record.notification_id != entry[1]:
            continue
        item = _public(asdict(record))
        item['from_display_name'] = name(item['from_id']) or item['from_nickname']
        item['to_display_name'] = name(item['to_id'])
        items.append((entry, item))
    return items


def _page(repository, kind, method, filters, keep, *, limit, cursor, render):
    valid_limit(limit)
    bound = binding(method, filters, limit)
    last = _last(repository._cursor(cursor, bound))
    with repository._source() as adapter:
        source = sns.require(adapter)
        index = _index(repository, adapter, source, kind)
        if index is None:
            # The index is not complete yet: nothing is returned, and the same position is tried again.
            return repository._result([], next_cursor=repository._token(bound, last or TOP), scan_incomplete=True)
        selected, scan_point = _select(index, last, keep, limit)
        items, size, stop = [], 0, None
        for entry, item in render(adapter, source, selected[:limit]):
            size += len(compact_json(item).encode())
            if items and size > PAGE_BYTES:
                stop = items[-1][0]
                break
            items.append((entry, item))
        if stop is not None:
            token, scan_point = repository._token(bound, [stop[0], stop[1]]), None
        elif len(selected) > limit:
            token, scan_point = repository._token(bound, [selected[limit - 1][0], selected[limit - 1][1]]), None
        elif scan_point is not None:
            token = repository._token(bound, scan_point)
        else:
            token = None
        return repository._result([item for _, item in items], next_cursor=token, scan_incomplete=scan_point is not None)


def list_moments(repository, *, author_id=None, query='', start=None, end=None, limit=DEFAULT_RECORDS, cursor=None):
    """Posts newest first, by author, text substring (normalized like message search) and time window."""
    valid_limit(limit)
    query = query_text(query)
    if author_id is not None:
        valid_id(author_id, 'contact')
    lower, upper = _window(start, end)

    def keep(entry):
        sort = entry[0]
        return ((author_id is None or entry[4] == author_id) and (not query or query in entry[5])
                and (lower is None or (sort != sns.NO_TIME and sort >= lower))
                and (upper is None or (sort != sns.NO_TIME and sort <= upper)))

    def render(adapter, source, entries):
        return _moment_items(repository, adapter, source, entries, trim=True)
    return _page(repository, 'moments', 'moments', {'author_id': author_id, 'query': query, 'start': lower, 'end': upper},
                 keep, limit=limit, cursor=cursor, render=render)


def get_moment(repository, moment_id):
    """One post with all parsed likes and comments; raises moment_not_found or moments_unavailable.

    index_building: the call ran out of time while the index build moved forward, and only the running
    build can say whether the post exists. The same call again continues the build.
    """
    valid_id(moment_id, 'moment')
    with repository._source() as adapter:
        source = sns.require(adapter)
        index = _index(repository, adapter, source, 'moments')
        if index is None:
            raise BridgeError('index_building')
        entry = index.by_id.get(moment_id)
        items = _moment_items(repository, adapter, source, [entry], trim=False) if entry is not None else []
        if not items:
            raise BridgeError('index_building' if 'rebuild:moments:index' in repository._caches else 'moment_not_found')
        item = items[0][1]
        if len(compact_json(item).encode()) > PAGE_BYTES:
            raise BridgeError('content_too_large')
        return {'source': 'live', 'observed_at': now_utc(), 'moment': item}


def list_moment_notifications(repository, *, moment_id=None, start=None, end=None, limit=DEFAULT_RECORDS, cursor=None):
    """Rows of the account's Moments notification table, newest first, by post and time window."""
    valid_limit(limit)
    if moment_id is not None:
        valid_id(moment_id, 'moment')
    lower, upper = _window(start, end)

    def keep(entry):
        sort = entry[0]
        return ((moment_id is None or entry[4] == moment_id)
                and (lower is None or (sort != sns.NO_TIME and sort >= lower))
                and (upper is None or (sort != sns.NO_TIME and sort <= upper)))

    def render(adapter, source, entries):
        return _notification_items(repository, adapter, source, entries)
    return _page(repository, 'moment_notifications', 'moment_notifications', {'moment_id': moment_id, 'start': lower, 'end': upper},
                 keep, limit=limit, cursor=cursor, render=render)


def status(adapter):
    """The binding status of sns.db for the status tool; never raises except call_timeout."""
    return sns.bind(adapter)[0]
