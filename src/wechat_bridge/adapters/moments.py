"""Moments (朋友圈) from sns/sns.db: optional binding, bounded row reads and a strict field whitelist.

Adapted from github.com/ethanyzhang/Wechat-MCP (MIT).

The post XML carries media URLs, keys, tokens, hashes, file sizes, coordinates and the street address. None
of those is copied into a record. A record keeps only the post text, author, time, a media summary (inferred
kind, width and height), a link title, the venue name and city, the private flag, and the likes and comments.
Every value is untrusted text from other people.
"""
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import re

from ..core.clock import now_utc
from ..core.errors import BridgeError
from ..source.reader import open_source
from .identity import stable_id
from .messages import parse_xml
from .schema import read_schema

SNS_DB = "sns/sns.db"
# The columns each table must have, with their declared types. A table name with a numeric suffix is matched
# by pattern and must be unique in the database.
SNS_TABLES = (
    ("timeline", re.compile(r"SnsTimeLine"), {"tid": "INTEGER", "user_name": "TEXT", "content": "TEXT"}),
    ("top", re.compile(r"SnsTopItem_[0-9]{1,6}"),
     {"tid": "INTEGER", "username": "TEXT", "summary": "TEXT", "create_time": "INTEGER", "is_read": "INTEGER"}),
    ("messages", re.compile(r"SnsMessage_tmp[0-9]{1,6}"),
     {"local_id": "INTEGER", "create_time": "INTEGER", "type": "INTEGER", "feed_id": "INTEGER", "is_unread": "INTEGER",
      "from_username": "TEXT", "from_nickname": "TEXT", "to_username": "TEXT", "content": "TEXT",
      "del_status": "INTEGER", "is_relative_me": "INTEGER"}),
)
# Key status of sns.db from verify_keys to binding status; every other key status is unreadable.
KEY_STATUSES = {"verified": "available", "missing_key": "key_missing", "busy": "busy"}

MAX_CONTENT_BYTES = 262144   # a larger post body is never read (SQL side), only reported as oversize
CONTENT_PAGE = 25            # 25 x MAX_CONTENT_BYTES stays inside the reader's 8 MiB result limit
MAX_TEXT = 20000
MAX_SUMMARY = 2000
MAX_COMMENT_TEXT = 2000
MAX_NAME = 128
MAX_TITLE = 512
MAX_COMMENTS = 100
MAX_LIKES = 200
MAX_MEDIA = 30
MIN_TIME = -62135596800
MAX_TIME = 253402300799
NO_TIME = -(1 << 63)         # sort key of a record without a valid time: below every valid time
# Source media type codes to a word. Inferred from public descriptions of the format, not a source fact.
MEDIA_KINDS = {2: "image", 6: "video"}


@dataclass(frozen=True)
class Moment:
    """One Moments post. parse_status is ok, partial, summary_only (only the feed summary exists), oversize or malformed."""
    moment_id: str
    author_id: str | None
    utc_timestamp: str | None
    time_sort: int
    text: str | None
    text_truncated: bool = False
    author_nickname: str | None = None
    content_type: int | None = None
    link_title: str | None = None
    media: list = field(default_factory=list)
    media_count: int = 0
    location: dict | None = None
    private: bool | None = None
    likes: list = field(default_factory=list)
    like_count: int = 0
    likes_truncated: bool = False
    comments: list = field(default_factory=list)
    comment_count: int = 0
    comments_truncated: bool = False
    source_read_flag: int | None = None
    parse_status: str = "ok"
    diagnostic_codes: tuple = ()


@dataclass(frozen=True)
class MomentNotification:
    """One row of the account's Moments notification table. kind_inferred comes from the type code, not from the source."""
    notification_id: str
    moment_id: str | None
    utc_timestamp: str | None
    time_sort: int
    type_code: int | None
    kind_inferred: str
    from_id: str | None
    from_nickname: str | None
    to_id: str | None
    text: str | None
    text_truncated: bool
    involves_me: bool | None
    deleted: bool | None
    source_unread_flag: int | None
    parse_status: str = "ok"
    diagnostic_codes: tuple = ()


def moment_id(identities, tid: int) -> str:
    """The opaque ID of one post, from the account and the source post ID; stable across database rebuilds."""
    return stable_id("moment", (identities.account_id, str(tid)), identities._key)


def notification_id(identities, database_id: str, table: str, local_id: int) -> str:
    """From the database incarnation and table, like message IDs, so a rebuilt table never aliases an old row."""
    return stable_id("moment_notification", (identities.account_id, database_id, table, str(local_id)), identities._key)


def iso(seconds):
    """(UTC ISO time, sort key) for epoch seconds, or (None, NO_TIME) when not a plausible integer."""
    if type(seconds) is not int or not MIN_TIME <= seconds <= MAX_TIME:
        return None, NO_TIME
    return (datetime(1970, 1, 1, tzinfo=UTC) + timedelta(seconds=seconds)).isoformat(), seconds


def clean(value, limit):
    """(text cut to limit, was cut) of a stripped source string without NUL, or (None, False)."""
    if not isinstance(value, str) or "\0" in value:
        return None, False
    value = value.strip()
    if not value:
        return None, False
    return value[:limit], len(value) > limit


def _text_cut(element, tag, limit=MAX_TEXT):
    child = element.find(tag) if element is not None else None
    return clean(child.text if child is not None else None, limit)


def _text(element, tag, limit=MAX_TEXT):
    return _text_cut(element, tag, limit)[0]


def _int(element, tag):
    value = _text(element, tag, 24)
    try:
        return int(value) if value is not None else None
    except ValueError:
        return None


def _flag(value):
    """The source deletion flag: 0 live, 1 deleted, anything else unknown. Only a known live entry keeps its text."""
    return {0: False, 1: True}.get(value) if type(value) is int else None


def _person(identities, username):
    """The opaque contact ID of a source username, or None for a missing or unusable value."""
    if isinstance(username, str) and username and "\0" not in username and len(username) <= 256:
        return identities.contact_id(username)
    return None


def _people(parent, identities, limit, *, with_text):
    """Likes or comments of one user_comment list, the newest `limit` in time order, plus the total and a cut flag.

    Each entry keeps the contact ID, a bounded source nickname and the time; a comment also keeps the reply
    target and its text. An entry the source marks deleted keeps its time and author but never its text.
    """
    entries = []
    for item in (parent.findall("user_comment") if parent is not None else []):
        created, sort = iso(_int(item, "create_time"))
        deleted = _flag(_int(item, "b_deleted"))
        entry = {"user_id": _person(identities, _text(item, "username", 256)),
                 "nickname": _text(item, "nickname", MAX_NAME), "utc_timestamp": created, "deleted": deleted}
        if with_text:
            entry["reply_to_user_id"] = _person(identities, _text(item, "ref_username", 256))
            entry["text"], entry["text_truncated"] = (_text_cut(item, "content", MAX_COMMENT_TEXT) if deleted is False
                                                      else (None, False))
        entries.append((sort, entry))
    total = len(entries)
    entries.sort(key=lambda pair: pair[0])
    return [entry for _, entry in entries[-limit:]], total, total > limit


def _media(node):
    size = node.find("size")

    def number(name):
        value = size.get(name) if size is not None else None
        if not isinstance(value, str) or len(value) > 12:
            return None
        try:
            return int(value)
        except ValueError:
            return None
    code = _int(node, "type")
    # Width and height only; totalSize, URLs, keys, tokens and hashes stay in the source.
    return {"type_code": code, "kind_inferred": MEDIA_KINDS.get(code, "unknown"),
            "width": number("width"), "height": number("height")}


def _status_moment(mid, author, fallback, read_flag, status, code):
    return Moment(mid, author, fallback[0], fallback[1], None, source_read_flag=read_flag,
                  parse_status=status, diagnostic_codes=(code,))


def parse_moment(tid, username, content, identities, *, read_flag=None, fallback_time=None):
    """Build a Moment from one SnsTimeLine row; never raises for bad content, it returns a status record without text.

    content is the XML as text or bytes, or None when the row was over MAX_CONTENT_BYTES and was never read.
    fallback_time is the feed table's time for the post, used when the XML has none.
    """
    mid = moment_id(identities, tid)
    author = _person(identities, username)
    fallback = iso(fallback_time)
    data = content.encode("utf-8", "surrogatepass") if isinstance(content, str) else content
    if not isinstance(data, bytes) or len(data) > MAX_CONTENT_BYTES:
        return _status_moment(mid, author, fallback, read_flag, "oversize", "moment_content_oversize")
    try:
        root = parse_xml(data)
    except BridgeError as error:
        return _status_moment(mid, author, fallback, read_flag, "malformed", "moment_" + error.code)
    post = root.find("TimelineObject")
    if root.tag != "SnsDataItem" or post is None:
        return _status_moment(mid, author, fallback, read_flag, "malformed", "moment_unexpected_structure")
    extra = root.find("LocalExtraInfo")
    stamp, sort = iso(_int(post, "createTime"))
    codes, status = [], "ok"
    if stamp is None:
        stamp, sort = fallback
        codes.append("moment_time_from_feed" if stamp else "moment_time_missing")
        status = "ok" if stamp else "partial"
    objects = post.find("ContentObject")
    nodes = objects.findall("mediaList/media") if objects is not None else []
    location = None
    place = post.find("location")
    if place is not None:
        # The venue label and city the feed itself shows; never coordinates or the street address.
        name, city = clean(place.get("poiName"), MAX_NAME)[0], clean(place.get("city"), MAX_NAME)[0]
        if name or city:
            location = {"poi_name": name, "city": city}
    likes, like_count, likes_cut = _people(extra.find("like_user_list") if extra is not None else None,
                                           identities, MAX_LIKES, with_text=False)
    comments, comment_count, comments_cut = _people(extra.find("comment_user_list") if extra is not None else None,
                                                    identities, MAX_COMMENTS, with_text=True)
    private = _int(post, "private")
    text, cut = _text_cut(post, "contentDesc")
    return Moment(mid, author, stamp, sort, text, cut, _text(extra, "nickname", MAX_NAME), _int(objects, "type"),
                  _text(objects, "title", MAX_TITLE), [_media(n) for n in nodes[:MAX_MEDIA]], len(nodes), location,
                  None if private is None else private != 0, likes, like_count, likes_cut, comments, comment_count,
                  comments_cut, read_flag, status, tuple(codes))


def summary_moment(tid, username, summary, created, identities, *, read_flag=None):
    """A post that has only a feed summary row (no body in SnsTimeLine): author, time and the summary text."""
    stamp, sort = iso(created)
    text, cut = clean(summary, MAX_SUMMARY)
    return Moment(moment_id(identities, tid), _person(identities, username), stamp, sort, text, cut,
                  source_read_flag=read_flag, parse_status="summary_only", diagnostic_codes=("moment_body_missing",))


def notification(row, identities, database_id, table):
    """Build a MomentNotification from one notification row (explicit columns only); never raises for bad values."""
    stamp, sort = iso(row.get("create_time"))
    code = row.get("type") if type(row.get("type")) is int else None
    text, cut = clean(row.get("content"), MAX_COMMENT_TEXT)
    deleted = _flag(row.get("del_status"))
    codes = [] if stamp else ["notification_invalid_time"]
    if deleted is None:
        codes.append("notification_unknown_delete_flag")
    feed = row.get("feed_id") if type(row.get("feed_id")) is int else None
    kind = {1: "like", 2: "comment"}.get(code, "unknown") if code != 2 or text else "unknown"
    involves = row.get("is_relative_me")
    unread = row.get("is_unread")
    return MomentNotification(
        notification_id(identities, database_id, table, row["local_id"]), moment_id(identities, feed) if feed is not None else None,
        stamp, sort, code, kind, _person(identities, row.get("from_username")), clean(row.get("from_nickname"), MAX_NAME)[0],
        _person(identities, row.get("to_username")), text if deleted is False else None, cut and deleted is False,
        None if type(involves) is not int else involves != 0, deleted, unread if type(unread) is int else None,
        "ok" if stamp else "partial", tuple(codes))


# ---- binding and reads ----------------------------------------------------------------------------------------

TIMELINE_COLUMNS = (f"tid,user_name,CASE WHEN length(CAST(content AS BLOB))<={MAX_CONTENT_BYTES} THEN content END AS content")
# length() is measured on the BLOB cast: on TEXT it counts characters, and a page of multibyte text could
# otherwise pass the reader's 8 MiB result limit.
TOP_KEY_COLUMNS = "tid,create_time,is_read"
TOP_COLUMNS = f"tid,username,substr(summary,1,{MAX_SUMMARY + 1}) AS summary,create_time"
MESSAGE_KEY_COLUMNS = "local_id,create_time,feed_id"
MESSAGE_COLUMNS = ("local_id,create_time,type,feed_id,is_unread,from_username,substr(from_nickname,1,256) AS from_nickname,"
                   f"to_username,substr(content,1,{MAX_COMMENT_TEXT + 1}) AS content,del_status,is_relative_me")


class MomentsSource:
    """The bound sns.db of one adapter: one read-only reader, the matched tables, bounded keyset reads."""
    def __init__(self, adapter, db, schema, tables):
        self.adapter, self.db, self.schema, self.tables = adapter, db, schema, tables
        self.database_id = db.database_id

    def _reader(self):
        return self.adapter._readers[SNS_DB]

    def page(self, key, columns, *, after=None, size=200):
        """One page of rows of one table in rowid order above `after`; each row has bridge_rowid. Never SELECT *."""
        quoted = self.schema.quote_table(self.tables[key])
        with self._reader().transaction() as tx:
            rows = tx.query(f"SELECT rowid AS bridge_rowid,{columns} FROM {quoted} WHERE "
                            + ("rowid>?" if after is not None else "1") + f" ORDER BY rowid LIMIT {int(size)}",
                            (after,) if after is not None else (), max_rows=size)
            self.adapter.observations[self.database_id] = now_utc()
        return rows

    def rows_at(self, key, columns, rowids):
        """{rowid: row} for at most 200 rowids of one table; rows that no longer exist are absent."""
        rowids = list(rowids)
        if not rowids:
            return {}
        quoted = self.schema.quote_table(self.tables[key])
        with self._reader().transaction() as tx:
            rows = tx.query(f"SELECT rowid AS bridge_rowid,{columns} FROM {quoted} WHERE rowid IN ("
                            + ",".join("?" for _ in rowids) + ")", tuple(rowids), max_rows=len(rowids))
            self.adapter.observations[self.database_id] = now_utc()
        return {row["bridge_rowid"]: row for row in rows}


def bind(adapter):
    """(status, MomentsSource or None) for this adapter's sns.db, bound once per adapter; never fails the adapter.

    Status: available, not_present, key_missing, busy, unsupported_schema or unreadable. A problem leaves
    Moments unavailable and changes nothing else. call_timeout propagates.
    """
    bound = getattr(adapter, "_moments_binding", None)
    if bound is not None:
        return bound
    bound = _bind(adapter)
    adapter._moments_binding = bound
    return bound


def _bind(adapter):
    inventory, coverage = getattr(adapter, "inventory", None), getattr(adapter, "coverage", None)
    if inventory is None or coverage is None:
        return "not_present", None
    db = next((d for d in inventory.databases if d.relative_path == SNS_DB), None)
    if db is None:
        return "not_present", None
    status = KEY_STATUSES.get(next((c.status for c in coverage.databases if c.database_id == db.database_id), ""), "unreadable")
    entry = next((e for e in coverage.verified_entries if e.database_id == db.database_id and e.relative_path == db.relative_path), None)
    if status == "available" and entry is None:
        status = "key_missing"
    if status != "available":
        return status, None
    try:
        reader = open_source(db, entry.raw_key, config=adapter.config, profile=entry.profile)
    except BridgeError as error:
        if error.code == "call_timeout":
            raise
        return ("busy" if error.code in ("source_busy", "query_timeout") else "unreadable"), None
    try:
        schema = read_schema(reader)
    except BridgeError as error:
        reader.close()
        if error.code == "call_timeout":
            raise
        return ("busy" if error.code in ("source_busy", "query_timeout") else "unreadable"), None
    tables = {}
    for key, pattern, columns in SNS_TABLES:
        found = [t for t in schema.tables if pattern.fullmatch(t.name) and t.has_rowid and t.has(columns)]
        if len(found) != 1:
            reader.close()
            return "unsupported_schema", None
        tables[key] = found[0].name
    adapter._readers[SNS_DB] = reader
    versions = getattr(adapter, "schema_versions", None)
    if versions is not None:
        versions[SNS_DB] = schema.schema_version
    return "available", MomentsSource(adapter, db, schema, tables)


def require(adapter) -> MomentsSource:
    """The bound source; raises source_busy, or moments_unavailable with the status as its reason."""
    status, source = bind(adapter)
    if status == "busy":
        raise BridgeError("source_busy")
    if source is None:
        raise BridgeError("moments_unavailable", reason=status)
    return source
