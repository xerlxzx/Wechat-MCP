"""A kept adapter answers like a freshly opened one after every kind of source change. Synthetic data only.

The oracle is a new LiveRepository opened after each change: every public read must give the same result,
with observed_at removed. The kept repository has served calls before each change, so its caches are warm.
"""
import os
import plistlib
import shutil

import pytest

from tests.integration.test_live_repository import COLUMNS, factory, live_case, without_times, write
from tests.support.encrypted import Engine
from tests.support.golden import DIRECT_TABLE, TABLE_SQL
from tests.support.live import TEXT_INDEX
from tests.support.schemas import TABLE
from wechat_bridge.adapters import wechat_4_1
from wechat_bridge.core.config import read_private_json, write_private_json
from wechat_bridge.core.errors import BridgeError
from wechat_bridge.search.live import LiveRepository

START = "2000-01-01T00:00:00Z"


def strip(value):
    if isinstance(value, dict):
        return {k: strip(v) for k, v in value.items() if k != "observed_at"}
    if isinstance(value, (list, tuple)):
        return [strip(v) for v in value]
    return value


def snapshot(repository):
    """Every public read of the account: lists, each conversation's pages and group, searches, status, SQL."""
    out = {}

    def call(name, function):
        try:
            out[name] = strip(function())
        except BridgeError as error:
            out[name] = "error:" + error.code
    call("contacts", lambda: repository.list_contacts(limit=200))
    call("contacts_fresh", lambda: repository.list_contacts("fresh", limit=200))
    call("conversations", lambda: repository.list_conversations(limit=200))
    call("recent", lambda: repository.list_conversations(sort="recent", limit=200))
    conversations = out["conversations"]["items"] if isinstance(out["conversations"], dict) else []
    for item in conversations:
        cid = item["conversation_id"]
        call("conversation:" + cid, lambda: repository.get_conversation(cid))
        call("messages:" + cid, lambda: repository.get_messages(cid, limit=200))
        call("sql:" + cid, lambda: repository.sql("SELECT count(*) AS n FROM {msg}", conversation_id=cid))
        if item["kind"] == "group":
            call("group:" + cid, lambda: repository.get_group(cid, limit=200))
        messages = out["messages:" + cid]
        if isinstance(messages, dict) and messages["items"]:
            mid = messages["items"][-1]["message_id"]
            call("context:" + cid, lambda: repository.get_context(mid))
    call("recent_messages", lambda: repository.recent_messages(START, limit=200))
    call("search_fresh", lambda: repository.search_messages("fresh", limit=50))
    call("search_line", lambda: repository.search_messages("line", limit=50))
    call("attachments", lambda: repository.list_attachments(limit=200))
    call("directory", repository.directory)
    call("status", repository.source_status)
    return out


def counting(opened):
    """The test factory with the production reuse argument, counting each adapter it opens."""
    def open_counted(cfg, reuse=None):
        opened.append(1)
        return wechat_4_1.open_adapter(cfg, build="270102", reuse=reuse)
    return open_counted


def assert_fresh(kept, cfg):
    """The kept repository answers like a new one, and no reader stays inside a read transaction."""
    fresh = LiveRepository(cfg, adapter_factory=factory)
    try:
        expected = snapshot(fresh)
    finally:
        fresh.close()
    assert snapshot(kept) == expected
    assert kept._adapter is not None and kept._adapter.idle()
    return expected


def add_key(cfg, relative):
    from wechat_bridge.source.discovery import discover
    from wechat_bridge.source.keys import KeyEntry, KeyManifest, load_manifest, publish_verified_manifest, verify_keys
    from tests.support.encrypted import KEY
    inventory = discover(cfg)
    db = next(d for d in inventory.databases if d.relative_path == relative)
    existing = load_manifest(cfg.state_dir / "keys.json")
    entries = tuple(e for e in existing.entries if e.relative_path != relative)
    manifest = KeyManifest(entries + (KeyEntry(db.account_id, db.relative_path, db.database_id, db.salt_hex, KEY),))
    publish_verified_manifest(manifest, verify_keys(inventory, manifest, cfg), cfg)


def index_append(cfg, text, local_id, owner, sender, created):
    """Append one row to WeChat's emulated text index, as WeChat adds a new message (rowids only grow)."""
    with Engine(cfg.account_root / "db_storage" / TEXT_INDEX) as writer:
        rows = {}
        for username in (owner, sender):
            found = writer.run(f"SELECT rowid FROM name2id WHERE username='{username}'")
            if not found:
                writer.run(f"INSERT INTO name2id(username) VALUES('{username}')")
                found = writer.run(f"SELECT rowid FROM name2id WHERE username='{username}'")
            rows[username] = found[0]["rowid"]
        writer.run(f"INSERT INTO message_fts_v4_1_content(c0,c1,c2,c3,c4,c5,c6) "
                   f"VALUES('{text}',{local_id},NULL,1,{rows[owner]},{rows[sender]},{created})")


def append_message(cfg):
    write(cfg, "message/message_0.db", f"INSERT INTO {DIRECT_TABLE}({COLUMNS}) VALUES(3,2003,1,1,1700000600,'fresh append',0)")
    index_append(cfg, "fresh append", 3, "fictional-alice", "fictional-alice", 1700000600)


def new_chat(cfg):
    username = "fictional-dana"
    table = "Msg_" + __import__("hashlib").md5(username.encode()).hexdigest()
    write(cfg, "contact/contact.db", f"INSERT INTO contact VALUES(4,'{username}','Dana fresh',NULL)")
    write(cfg, "session/session.db", f"INSERT INTO SessionTable VALUES('{username}',0)")
    write(cfg, "message/message_1.db", ";".join((
        f"INSERT INTO Name2Id(rowid,user_name,is_session) VALUES(4,'{username}',1)", TABLE_SQL.format(table),
        f"INSERT INTO {table}({COLUMNS}) VALUES(1,4001,1,4,1700000700,'fresh new chat',0)")))
    index_append(cfg, "fresh new chat", 1, username, username, 1700000700)


def new_shard(cfg):
    path = cfg.account_root / "db_storage" / "message/message_2.db"
    with Engine(path) as writer:
        writer.run(";".join((
            "CREATE TABLE Name2Id(user_name TEXT, is_session INTEGER)",
            "INSERT INTO Name2Id(rowid,user_name,is_session) VALUES(1,'fictional-alice',0),(3,'fictional-room@chatroom',1)",
            TABLE_SQL.format(TABLE),
            f"INSERT INTO {TABLE}({COLUMNS}) VALUES(1,5001,1,1,1700000800,'fictional-alice:\nfresh shard line',0)")))
    add_key(cfg, "message/message_2.db")
    index_append(cfg, "fresh shard line", 1, "fictional-room@chatroom", "fictional-alice", 1700000800)


def replace_contacts(cfg):
    """contact.db replaced by a changed copy: same salt, new inode."""
    path = cfg.account_root / "db_storage" / "contact/contact.db"
    copy = path.with_name("contact.copy")
    shutil.copy2(path, copy)
    with Engine(copy) as writer:
        writer.run("UPDATE contact SET nick_name='fresh renamed' WHERE id=2")
    os.replace(copy, path)


def session_type(cfg):
    write(cfg, "session/session.db", "UPDATE SessionTable SET type=type+5")


def group_member(cfg):
    write(cfg, "contact/contact.db", "INSERT INTO contact VALUES(5,'fictional-erin','Erin fresh',NULL);"
                                     "INSERT INTO chatroom_member VALUES(10,5)")


def drop_session(cfg):
    write(cfg, "session/session.db", "DELETE FROM SessionTable WHERE username='fictional-alice'")


def new_session(cfg):
    write(cfg, "session/session.db", "INSERT INTO SessionTable VALUES('fictional-bob',0)")


def reinsert_session(cfg):
    """The same chat in a new SessionTable row: its source row (sources[].local_id) changes."""
    write(cfg, "session/session.db", "UPDATE SessionTable SET rowid=rowid+10 WHERE username='fictional-alice'")


# (change, a new adapter opens, the change shows in some result). No read shows SessionTable.type.
@pytest.mark.parametrize("change, reopens, visible", [
    (append_message, False, True), (session_type, False, False), (group_member, False, True), (drop_session, False, True),
    (new_session, False, True), (reinsert_session, False, True),
    (new_chat, True, True), (new_shard, True, True), (replace_contacts, True, True)])
def test_a_kept_adapter_sees_each_change(tmp_path, monkeypatch, change, reopens, visible):
    cfg, _ = live_case(tmp_path, monkeypatch)
    opened = []
    kept = LiveRepository(cfg, adapter_factory=counting(opened))
    before = snapshot(kept)
    assert snapshot(kept) == before and len(opened) == 1  # Nothing changed: the kept adapter served every call.
    change(cfg)
    after = assert_fresh(kept, cfg)
    assert (after != before) == visible  # A visible change makes the comparison check a real difference.
    assert len(opened) == (2 if reopens else 1)  # A data write needs no new adapter; a new file or table does.
    kept.close()


def test_a_table_created_while_the_adapter_opens_is_seen_on_the_next_call(tmp_path, monkeypatch):
    """The race of the first prototype: a table created after a schema was read and before its reader was used."""
    cfg, _ = live_case(tmp_path, monkeypatch)
    kept = LiveRepository(cfg, adapter_factory=factory)
    real, done = wechat_4_1.read_schema, []

    def racing(reader, **kwargs):
        schema = real(reader, **kwargs)
        if reader.db.relative_path == "message/message_1.db" and not done:
            done.append(1)
            new_chat(cfg)  # creates a table in message_1.db right after its schema was read
        return schema
    monkeypatch.setattr(wechat_4_1, "read_schema", racing)
    kept.list_contacts()
    monkeypatch.setattr(wechat_4_1, "read_schema", real)
    assert done
    assert_fresh(kept, cfg)
    kept.close()


def test_a_key_saved_later_is_used_on_the_next_call(tmp_path, monkeypatch):
    def skipping(cfg):
        return wechat_4_1.open_adapter(cfg, build="270102", skip_unreadable_shards=True)
    cfg, _ = live_case(tmp_path, monkeypatch)
    path = cfg.state_dir / "keys.json"
    saved = read_private_json(path)
    write_private_json(path, saved | {"entries": [e for e in saved["entries"] if e["relative_path"] != "message/message_1.db"]})
    kept = LiveRepository(cfg, adapter_factory=skipping)
    without = snapshot(kept)
    assert kept._adapter.unreadable_shard_count == 1
    write_private_json(path, saved)
    expected = LiveRepository(cfg, adapter_factory=skipping)
    try:
        full = snapshot(expected)
    finally:
        expected.close()
    assert snapshot(kept) == full != without
    assert kept._adapter.unreadable_shard_count == 0
    kept.close()


def test_a_text_index_busy_at_first_bind_is_bound_again(tmp_path, monkeypatch):
    cfg, _ = live_case(tmp_path, monkeypatch)
    kept = LiveRepository(cfg, adapter_factory=factory)
    real = wechat_4_1.open_source

    def busy_index(db, *args, **kwargs):
        if db.relative_path == "message/message_fts.db":
            raise BridgeError("source_busy")
        return real(db, *args, **kwargs)
    monkeypatch.setattr(wechat_4_1, "open_source", busy_index)
    assert kept.source_status()["text_index_status"] == "busy"
    monkeypatch.setattr(wechat_4_1, "open_source", real)
    assert kept.source_status()["text_index_status"] == "available"
    kept.close()


def test_a_text_index_that_appears_later_is_used(tmp_path, monkeypatch):
    from tests.support.live import add_text_index
    cfg, kept = live_case(tmp_path, monkeypatch, index=False)
    assert kept.search_messages("line")["search_source"] == "message_scan"
    add_text_index(cfg)
    assert_fresh(kept, cfg)
    assert kept.search_messages("line")["search_source"] == "text_index"
    kept.close()


def test_a_new_build_or_new_state_closes_the_kept_adapter(tmp_path, monkeypatch):
    cfg, kept = live_case(tmp_path, monkeypatch)
    plist = tmp_path / "Info.plist"
    plist.write_bytes(plistlib.dumps({"CFBundleVersion": "270102", "CFBundleShortVersionString": "4.1.15"}))
    monkeypatch.setattr(wechat_4_1, "INFO_PLIST", plist)
    kept.list_contacts()
    adapter = kept._adapter
    assert adapter.is_current()
    plist.write_bytes(plistlib.dumps({"CFBundleVersion": "270135", "CFBundleShortVersionString": "4.1.15"}))
    assert not adapter.is_current()
    kept.list_contacts()
    assert kept._adapter is not adapter and kept._adapter.is_current()
    adapter = kept._adapter
    path = cfg.state_dir / "keys.json"
    write_private_json(path, read_private_json(path))  # rewritten: a new inode and time
    assert not adapter.is_current()
    kept.close()


def test_a_schema_change_on_any_reader_closes_the_kept_adapter(tmp_path, monkeypatch):
    cfg, kept = live_case(tmp_path, monkeypatch)
    kept.search_messages("line")  # binds the text index reader too
    adapter = kept._adapter
    assert set(adapter.schema_versions) == set(adapter._readers)
    write(cfg, "message/message_fts.db", "CREATE TABLE bridge_test_extra(id INTEGER PRIMARY KEY)")
    assert not adapter.is_current()
    kept.close()


def test_an_error_in_the_check_opens_a_fresh_adapter(tmp_path, monkeypatch):
    cfg, _ = live_case(tmp_path, monkeypatch)
    opened = []
    kept = LiveRepository(cfg, adapter_factory=counting(opened))
    kept.list_contacts()

    def broken(config, plist):
        raise OSError("unreadable")
    real = wechat_4_1.source_signature
    monkeypatch.setattr(wechat_4_1, "source_signature", broken)
    assert not kept._adapter.is_current()
    kept.list_contacts()  # A fresh adapter serves the call; it cannot check itself, so it is not kept.
    assert len(opened) == 2 and kept._adapter is None
    monkeypatch.setattr(wechat_4_1, "source_signature", real)
    kept.list_contacts()
    assert len(opened) == 3 and kept._adapter is not None
    kept.close()


@pytest.mark.parametrize("code, reopens", [("source_busy", True), ("source_changed", True), ("key_or_format_mismatch", True),
                                           ("conversation_not_found", False), ("call_timeout", False)])
def test_a_source_failure_closes_the_kept_adapter_so_a_retry_opens_a_fresh_one(tmp_path, monkeypatch, code, reopens):
    cfg, _ = live_case(tmp_path, monkeypatch)
    opened = []
    kept = LiveRepository(cfg, adapter_factory=counting(opened))
    kept.list_contacts()
    adapter = kept._adapter
    real = LiveRepository._contacts

    def failing(self, a):
        monkeypatch.setattr(LiveRepository, "_contacts", real)
        raise BridgeError(code)
    monkeypatch.setattr(LiveRepository, "_contacts", failing)
    with pytest.raises(BridgeError):
        kept.list_contacts()
    assert (kept._adapter is None) == reopens
    assert (not adapter._readers) == reopens  # A dropped adapter closed its readers.
    kept.list_contacts()
    assert len(opened) == (2 if reopens else 1)
    kept.close()


def test_an_adapter_without_a_check_serves_one_call(tmp_path, monkeypatch):
    """Adapters that cannot check themselves (test doubles) are closed after each call, as before."""
    cfg, _ = live_case(tmp_path, monkeypatch)
    closed = []

    class Plain:
        def __init__(self, adapter):
            self._adapter = adapter

        def __getattr__(self, name):
            if name in ("is_current", "idle", "begin_call"):
                raise AttributeError(name)
            return getattr(self._adapter, name)

        def close(self):
            closed.append(1)
            self._adapter.close()
    kept = LiveRepository(cfg, adapter_factory=lambda c: Plain(factory(c)))
    kept.list_contacts()
    kept.list_contacts()
    assert kept._adapter is None and len(closed) == 2


def test_an_idle_kept_reader_does_not_hold_back_a_checkpoint(tmp_path, monkeypatch):
    cfg, _ = live_case(tmp_path, monkeypatch)
    write(cfg, "contact/contact.db", "PRAGMA journal_mode=WAL")
    kept = LiveRepository(cfg, adapter_factory=factory)
    # The first open creates contact.db-wal, so it is not kept; the second adapter is, with an idle reader.
    kept.list_contacts(limit=200)
    count = len(kept.list_contacts(limit=200)["items"])
    path = cfg.account_root / "db_storage" / "contact/contact.db"
    reader = kept._adapter._readers["contact/contact.db"]
    assert reader.ptr and not reader.in_transaction
    with Engine(path) as writer:
        writer.run("PRAGMA wal_autocheckpoint=0")
        writer.run("INSERT INTO contact VALUES(6,'fictional-frank','Frank fresh',NULL)")
        assert os.path.getsize(str(path) + "-wal") > 0
        busy = writer.run("PRAGMA wal_checkpoint(TRUNCATE)")[0]["busy"]
        assert busy == "0" and os.path.getsize(str(path) + "-wal") == 0
    assert kept._adapter._readers["contact/contact.db"] is reader
    assert len(kept.list_contacts(limit=200)["items"]) == count + 1
    kept.close()


def required_paths(cfg):
    from wechat_bridge.source.discovery import discover
    return {d.relative_path for d in discover(cfg).databases if d.required}


# (change, the required files that a reopen opens again): only a new or replaced file opens again.
@pytest.mark.parametrize("change, files", [
    (new_chat, set()), (new_shard, {"message/message_2.db"}), (replace_contacts, {"contact/contact.db"})])
def test_a_reopen_keeps_the_connections_of_unchanged_files(tmp_path, monkeypatch, change, files):
    cfg, _ = live_case(tmp_path, monkeypatch)
    kept = LiveRepository(cfg, adapter_factory=counting([]))
    snapshot(kept)
    adapter, real, used = kept._adapter, wechat_4_1.read_schema, []
    before = dict(adapter._readers)
    real_open, adapter_opened = wechat_4_1.open_source, []

    def read_recorded(reader, *args, **kwargs):  # the open reads each connection's schema once
        used.append(reader)
        return real(reader, *args, **kwargs)

    def open_counted(db, *args, **kwargs):
        adapter_opened.append(db.relative_path)
        return real_open(db, *args, **kwargs)
    monkeypatch.setattr(wechat_4_1, "read_schema", read_recorded)
    monkeypatch.setattr(wechat_4_1, "open_source", open_counted)
    change(cfg)
    kept.list_contacts()
    assert kept._adapter is not adapter and not adapter._readers  # the old adapter closed what it kept
    # A connection that is not one of the old adapter's was opened again, wherever the open happened.
    opened = {reader.db.relative_path for reader in used if all(reader is not old for old in before.values())}
    assert opened & required_paths(cfg) == files
    # The adapter opens no required file itself: a new connection is the one that checked its key, so no
    # file is opened a second time and closed again.
    assert not set(adapter_opened) & required_paths(cfg)
    if kept._adapter is not None:  # an unchanged file keeps the very connection the old adapter had
        for path, reader in kept._adapter._readers.items():
            assert (reader is before.get(path)) == (path not in files), path
    monkeypatch.setattr(wechat_4_1, "read_schema", real)
    monkeypatch.setattr(wechat_4_1, "open_source", real_open)
    assert_fresh(kept, cfg)
    kept.close()


def test_a_reopen_after_a_failure_opens_every_file_again(tmp_path, monkeypatch):
    cfg, _ = live_case(tmp_path, monkeypatch)
    kept = LiveRepository(cfg, adapter_factory=counting([]))
    kept.list_contacts()
    real_contacts, real_open, opened = LiveRepository._contacts, wechat_4_1.open_source, []

    def failing(self, a):
        monkeypatch.setattr(LiveRepository, "_contacts", real_contacts)
        raise BridgeError("source_changed")

    def open_counted(db, *args, **kwargs):
        opened.append(db.relative_path)
        return real_open(db, *args, **kwargs)
    monkeypatch.setattr(LiveRepository, "_contacts", failing)
    monkeypatch.setattr(wechat_4_1, "open_source", open_counted)
    with pytest.raises(BridgeError):
        kept.list_contacts()
    kept.list_contacts()
    assert set(opened) >= required_paths(cfg)
    kept.close()


def test_a_reader_of_a_changed_key_is_not_taken_over(tmp_path, monkeypatch):
    cfg, _ = live_case(tmp_path, monkeypatch)
    kept = LiveRepository(cfg, adapter_factory=counting([]))
    kept.list_contacts()
    old = kept._adapter
    from dataclasses import replace
    inventory = wechat_4_1.discover(cfg)
    db = next(d for d in inventory.databases if d.relative_path == "contact/contact.db")
    entry = old._keys[db.database_id]
    assert wechat_4_1._take_reader(old, db, replace(entry, raw_key=bytes(32))) is None
    assert wechat_4_1._take_reader(old, replace(db, file_identity=(0, 0)), entry) is None
    reader = old._readers["contact/contact.db"]
    with reader.transaction():
        assert wechat_4_1._take_reader(old, db, entry) is None  # a reader inside a transaction stays
    assert wechat_4_1._take_reader(old, db, entry) is reader and "contact/contact.db" not in old._readers
    reader.close()
    kept.close()


def fail_once(monkeypatch, path, code):
    """Make the key check of one database fail once with `code`, as a lock or a reader error would."""
    from wechat_bridge.source import keys
    real, failed = keys.open_source, []

    def opened(db, *args, **kwargs):
        if db.relative_path == path and not failed:
            failed.append(path)
            raise BridgeError(code)
        return real(db, *args, **kwargs)
    monkeypatch.setattr(keys, "open_source", opened)


@pytest.mark.parametrize("code", ["source_busy", "source_query_failed"])
def test_a_text_index_that_the_open_found_busy_or_unreadable_is_checked_again_at_the_next_call(tmp_path, monkeypatch, code):
    cfg, _ = live_case(tmp_path, monkeypatch)
    fail_once(monkeypatch, TEXT_INDEX, code)
    opened = []
    kept = LiveRepository(cfg, adapter_factory=counting(opened))
    try:
        assert kept.source_status()["text_index_status"] != "available"
        assert kept.source_status()["text_index_status"] == "available" and len(opened) == 2
        kept.source_status()
        assert len(opened) == 2  # verified now, so the adapter is kept again
    finally:
        kept.close()


def test_a_shard_that_the_open_found_unreadable_is_read_again_at_the_next_call(tmp_path, monkeypatch):
    from wechat_bridge.mcp.service import _open_adapter
    cfg, _ = live_case(tmp_path, monkeypatch)
    fresh = LiveRepository(cfg, adapter_factory=_open_adapter)
    try:
        expected = fresh.recent_messages("2000-01-01T00:00:00Z", limit=200)["items"]
    finally:
        fresh.close()
    fail_once(monkeypatch, "message/message_1.db", "source_query_failed")
    kept = LiveRepository(cfg, adapter_factory=_open_adapter)
    try:
        first = kept.recent_messages("2000-01-01T00:00:00Z", limit=200)["items"]
        assert len(first) < len(expected)  # the open left the shard out
        assert without_times(kept.recent_messages("2000-01-01T00:00:00Z", limit=200)["items"]) == without_times(expected)
    finally:
        kept.close()


def test_a_kept_provisional_adapter_stops_when_wechat_adds_a_table(tmp_path, monkeypatch):
    """On an unlisted build, a table that WeChat adds while the server runs ends reading, as a fresh open would."""
    from tests.support.proof import installed_build
    from tests.unit.test_provisional_build import UNKNOWN_BUILD, UNKNOWN_VERSION, baseline_case, source
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = baseline_case(tmp_path)
    installed_build(monkeypatch, tmp_path, UNKNOWN_BUILD, UNKNOWN_VERSION)
    kept = LiveRepository(cfg, adapter_factory=open_adapter)
    kept.list_contacts()
    kept.list_contacts()
    assert kept._adapter is not None and kept._adapter.version.endswith("+provisional")
    with Engine(source(cfg, "contact/contact.db")) as writer:
        writer.run("CREATE TABLE contact_v2(id INTEGER PRIMARY KEY, username TEXT)")
    with pytest.raises(BridgeError) as caught:
        kept.list_contacts()
    assert (caught.value.code, caught.value.reason) == ("unsupported_build", "new_table")
    assert kept._adapter is None
    kept.close()
