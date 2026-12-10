"""Adapter read paths: two-pass message order, cached readers and per-adapter lookup maps."""
import hashlib
from collections import Counter

import pytest

from tests.support.encrypted import Engine
from tests.support.schemas import account_case, CHAT, TABLE

MIN_TIME = -62135596800
MAX_TIME = 253402300799
INSERT = f"INSERT INTO {TABLE}(local_id,server_id,local_type,real_sender_id,create_time,message_content,WCDB_CT_message_content) VALUES"


def expected_order(rows):
    """Reference order (time valid, time, local_id) computed in Python for (local_id, create_time) pairs."""
    def key(row):
        local_id, created = row
        valid = type(created) is int and MIN_TIME <= created <= MAX_TIME
        return (int(valid), created if valid else 0, local_id)
    return [str(local_id) for local_id, _ in sorted(rows, key=key)]


def sql_value(value):
    return "NULL" if value is None else repr(value) if not isinstance(value, str) else "'" + value + "'"


def message_rows():
    # local_id order runs against create_time order, with ties, invalid values and nonpositive ids.
    rows = []
    for i in range(450):
        local_id = i - 5
        created = 1700000000 + (450 - i) // 3
        if i % 37 == 0:
            created = None
        elif i % 41 == 0:
            created = "invalid"
        elif i % 43 == 0:
            created = 1.5
        elif i % 47 == 0:
            created = 9223372036854775807
        elif i % 53 == 0:
            created = MIN_TIME
        rows.append((local_id, created))
    return rows


def insert_sql(rows):
    return INSERT + ",".join(f"({local_id},0,1,1,{sql_value(created)},'m{local_id}',0)" for local_id, created in rows)


@pytest.mark.parametrize("batch_size", [1, 7, 200])
def test_message_order_matches_time_then_local_id_across_pages(tmp_path, batch_size):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    rows = message_rows()
    cfg = account_case(tmp_path, changes={"message/message_0.db": insert_sql(rows)})
    with open_adapter(cfg, build="270102") as adapter:
        chat = next(c for c in adapter.conversations() if c.source_username == CHAT)
        batches = list(adapter.message_batches(chat.conversation_id, batch_size=batch_size))
    assert all(len(b) == batch_size for b in batches[:-1]) and 0 < len(batches[-1]) <= batch_size
    messages = [m for b in batches for m in b]
    assert [m.source.local_id for m in messages] == expected_order(rows)
    assert [m.text for m in messages] == ["m" + m.source.local_id for m in messages]


def test_shard_merge_keeps_per_table_order_with_out_of_order_ids(tmp_path):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    first = [(30, 1700000003), (20, 1700000001), (10, None), (-1, 1700000002), (0, "bad")]
    second = [(5, 1700000002), (4, 1700000001), (3, None), (2, 1700000004)]
    cfg = account_case(tmp_path, changes={"message/message_0.db": insert_sql(first), "message/message_1.db": insert_sql(second)})
    with open_adapter(cfg, build="270102") as adapter:
        chat = next(c for c in adapter.conversations() if c.source_username == CHAT)
        messages = [m for b in adapter.message_batches(chat.conversation_id, batch_size=2) for m in b]
        shard0 = adapter._dbs["message/message_0.db"].database_id
    assert [m.source.local_id for m in messages if m.source.database_id == shard0] == expected_order(first)
    assert [m.source.local_id for m in messages if m.source.database_id != shard0] == expected_order(second)
    keys = [(int(m.utc_timestamp is not None), int(m.source_timestamp) if m.utc_timestamp is not None else 0) for m in messages]
    assert keys == sorted(keys)


def test_rows_deleted_between_passes_are_skipped_without_ending_the_stream(tmp_path):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    rows = [(i, 1700000000 + i) for i in range(1, 13)]
    cfg = account_case(tmp_path, changes={"message/message_0.db": insert_sql(rows)})
    adapter = open_adapter(cfg, build="270102")
    original = adapter._sorted_message_ids

    def delete_after_pass_one(schema, quoted):
        ids = original(schema, quoted)
        with Engine(cfg.account_root / "db_storage/message/message_0.db") as writer:
            # The second slice of three disappears entirely; one row of the fourth slice too.
            writer.run(f"DELETE FROM {TABLE} WHERE local_id IN (4,5,6,11)")
        return ids

    adapter._sorted_message_ids = delete_after_pass_one
    try:
        chat = next(c for c in adapter.conversations() if c.source_username == CHAT)
        messages = [m for b in adapter.message_batches(chat.conversation_id, batch_size=3) for m in b]
    finally:
        adapter.close()
    assert [m.source.local_id for m in messages] == ["1", "2", "3", "7", "8", "9", "10", "12"]


def test_empty_message_table_still_records_an_observation(tmp_path):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = account_case(tmp_path, changes={"message/message_0.db": insert_sql([(1, 1700000000)])})
    with open_adapter(cfg, build="270102") as adapter:
        chat = next(c for c in adapter.conversations() if c.source_username == CHAT)
        list(adapter.message_batches(chat.conversation_id))
        assert adapter._dbs["message/message_1.db"].database_id in adapter.observations


def counting_open(monkeypatch):
    from wechat_bridge.adapters import wechat_4_1
    opened, readers = Counter(), []
    real = wechat_4_1.open_source

    def wrapper(db, *args, **kwargs):
        reader = real(db, *args, **kwargs)
        opened[db.relative_path] += 1
        readers.append(reader)
        return reader

    monkeypatch.setattr(wechat_4_1, "open_source", wrapper)
    return opened, readers


def test_refresh_opens_each_source_database_a_bounded_number_of_times(tmp_path, monkeypatch):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    from wechat_bridge.archive.importer import refresh_archive
    from tests.support.samples import QUOTE
    cfg = account_case(tmp_path, changes={
        "message/message_0.db": INSERT + ",".join(f"({i},{100 + i},1,1,{1700000000 + i},'Text {i}',0)" for i in range(1, 300)),
        "message/message_1.db": f"{INSERT}(1,1,{(57 << 32) | 49},1,1700000500,x'{QUOTE.hex()}',0),(2,2,{(57 << 32) | 49},1,1700000501,x'{QUOTE.hex()}',0)"})
    with Engine(cfg.account_root / "db_storage/message/message_0.db") as writer:
        writer.run(f"INSERT INTO {TABLE}(local_id,server_id,local_type,real_sender_id,create_time,message_content,WCDB_CT_message_content) VALUES(400,400,3,1,1700000400,'<msg><img/></msg>',0),(401,401,3,1,1700000401,'<msg><img/></msg>',0)")
    opened, readers = counting_open(monkeypatch)
    result = refresh_archive(cfg, adapter_factory=lambda c: open_adapter(c, build="270102"))
    assert result["status"] == "complete"
    # One open for the schema check in open_adapter, then one cached reader per database.
    assert opened and max(opened.values()) <= 2, opened
    # The attachment and reply paths ran on cached readers.
    assert opened["message/message_resource.db"] == 2 and opened["message/message_1.db"] == 2, opened
    assert not [r for r in readers if r.ptr], "the importer closes the adapter"


def test_close_is_idempotent_and_a_later_read_reopens(tmp_path, monkeypatch):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = account_case(tmp_path)
    adapter = open_adapter(cfg, build="270102")
    opened, readers = counting_open(monkeypatch)
    assert len(list(adapter.contacts())) == 3
    assert len(list(adapter.conversations())) == 2
    assert opened == {"contact/contact.db": 1, "session/session.db": 1}
    adapter.close()
    adapter.close()
    assert not [r for r in readers if r.ptr]
    with adapter._open("contact/contact.db") as reader:
        assert reader.ptr
    assert opened["contact/contact.db"] == 2
    adapter.close()


def test_failed_open_is_not_cached(tmp_path, monkeypatch):
    from wechat_bridge.adapters import wechat_4_1
    from wechat_bridge.core.errors import BridgeError
    cfg = account_case(tmp_path)
    adapter = wechat_4_1.open_adapter(cfg, build="270102")
    real = wechat_4_1.open_source
    calls = []

    def failing(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise BridgeError("source_busy")
        return real(*args, **kwargs)

    monkeypatch.setattr(wechat_4_1, "open_source", failing)
    with pytest.raises(BridgeError, match="source_busy"):
        list(adapter.contacts())
    assert adapter._readers == {}
    assert len(list(adapter.contacts())) == 3
    adapter.close()


def test_memberships_of_several_groups_are_independent_and_read_contacts_once(tmp_path):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    member = b"\x0a\x0dfictional-bob\x12\x07BobCard"
    encoded = b"\x0a" + bytes([len(member)]) + member
    cfg = account_case(tmp_path, changes={"contact/contact.db": (
        "INSERT INTO contact VALUES(4,'fictional-carol','Carol',NULL),(5,'second-room@chatroom','Second',NULL);"
        f"INSERT INTO chat_room VALUES(20,'second-room@chatroom','fictional-carol',x'{encoded.hex()}');"
        "INSERT INTO chatroom_member VALUES(20,4),(20,2),(20,777),(10,4);")})
    adapter = open_adapter(cfg, build="270102")
    reads = Counter()
    original = adapter._rows

    def counting_rows(relative, table, **kwargs):
        reads[table] += 1
        return original(relative, table, **kwargs)

    adapter._rows = counting_rows
    try:
        ids = {c.source_username: c.contact_id for c in adapter.contacts()}
        groups = {c.source_username: c for c in adapter.conversations() if c.kind == "group"}
        first = list(adapter.memberships(groups[CHAT].conversation_id))
        second = list(adapter.memberships(groups["second-room@chatroom"].conversation_id))
        again = list(adapter.memberships(groups[CHAT].conversation_id))
    finally:
        adapter.close()
    assert [m.contact_id for m in first] == [ids["fictional-alice"], ids["fictional-bob"], ids["fictional-carol"]]
    assert all(m.group_nickname is None and m.parse_status == "ok" for m in first)
    assert [m.contact_id for m in second] == [ids["fictional-carol"], ids["fictional-bob"], None]
    assert [m.group_nickname for m in second] == [None, "BobCard", None]
    assert second[2].diagnostic_codes == ("member_contact_missing",)
    assert [(m.contact_id, m.group_nickname, m.diagnostic_codes) for m in again] == [(m.contact_id, m.group_nickname, m.diagnostic_codes) for m in first]
    # SessionTable: once in contacts() for the conversation usernames, once for the direct
    # conversations() call and once for the conversation() cache. Member contacts and the
    # room row are read by rowid, not by scans.
    assert reads == {"contact": 1, "chat_room": 1, "chatroom_member": 1, "SessionTable": 3}


def test_duplicate_chat_room_username_stays_conflicting(tmp_path):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    from wechat_bridge.core.errors import BridgeError
    cfg = account_case(tmp_path, changes={"contact/contact.db": f"INSERT INTO chat_room VALUES(11,'{CHAT}','fictional-bob',x'')"})
    with open_adapter(cfg, build="270102") as adapter:
        group = next(c for c in adapter.conversations() if c.source_username == CHAT)
        with pytest.raises(BridgeError, match="group_identity_conflicting"):
            next(adapter.memberships(group.conversation_id))


def file_message(local_id, local_name, size):
    title = b"original.txt"; local = local_name.encode()
    nested = b"\x0a" + bytes([len(title)]) + title + b"\x12" + bytes([len(local)]) + local
    packed = b"\x0a" + bytes([len(nested)]) + nested
    xml = "<msg><appmsg><title>original.txt</title><type>6</type></appmsg></msg>"
    kind = (6 << 32) | 49
    return (f"({local_id},{100 + local_id},{kind},1,{1700000000 + local_id},'{xml}',0)",
            f"({local_id},1,{local_id},{100 + local_id},{kind},{1700000000 + local_id})",
            f"({local_id},{local_id},3342339,{size},1,'index',x'{packed.hex()}')")


def test_file_hardlinks_use_exact_name_and_size_with_one_scan(tmp_path):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    digest = hashlib.md5(b"test").hexdigest()
    files = [file_message(1, "a.txt", 4), file_message(2, "b.txt", 4), file_message(3, "A.TXT", 4), file_message(4, "a.txt", 5)]
    cfg = account_case(tmp_path, changes={
        "message/message_0.db": INSERT + ",".join(f[0] for f in files),
        "message/message_resource.db": (f"INSERT INTO ChatName2Id(rowid,user_name) VALUES(1,'{CHAT}');"
            "INSERT INTO MessageResourceInfo(message_id,chat_id,message_local_id,message_svr_id,message_local_type,message_create_time) VALUES" + ",".join(f[1] for f in files) + ";"
            "INSERT INTO MessageResourceDetail(resource_id,message_id,type,size,status,data_index,packed_info) VALUES" + ",".join(f[2] for f in files)),
        "hardlink/hardlink.db": ("INSERT INTO dir2id(rowid,username) VALUES(1,'2026-01'),(2,'2026-02');"
            "INSERT INTO file_hardlink_info_v4(md5,type,file_name,file_size,dir1,dir2) VALUES"
            f"('{digest}',1,'a.txt',4,1,0),('{digest}',1,'b.txt',4,2,0),('{digest}',1,'b.txt',4,1,0),('{digest}',1,'A.TXT',4,99,0)")})
    adapter = open_adapter(cfg, build="270102")
    reads = Counter()
    original = adapter._rows

    def counting_rows(relative, table, **kwargs):
        reads[table] += 1
        return original(relative, table, **kwargs)

    adapter._rows = counting_rows
    try:
        chat = next(c for c in adapter.conversations() if c.source_username == CHAT)
        messages = [m for b in adapter.message_batches(chat.conversation_id) for m in b]
        refs = {m.source.local_id: adapter.attachment_refs(m) for m in messages}
    finally:
        adapter.close()
    assert refs["1"][0].relative_path == "msg/file/2026-01/a.txt"
    assert refs["1"][0].mapping_provenance == "resource_hardlink"
    assert refs["2"][0].mapping_provenance == "conflicting"
    assert refs["3"][0].diagnostic_code == "attachment_metadata_variant_unsupported"
    assert refs["4"][0].diagnostic_code == "attachment_hardlink_missing"
    assert reads["file_hardlink_info_v4"] == 1 and reads["dir2id"] == 1


def test_schema_table_lookup_keeps_first_match_and_equality():
    from wechat_bridge.adapters.schema import SchemaDescriptor, TableSchema
    first, second = TableSchema("t", (("a", "TEXT"),)), TableSchema("t", (("b", "TEXT"),))
    schema = SchemaDescriptor("db", "x.db", (first, second, TableSchema("u", ())), "fp", "now")
    other = SchemaDescriptor("db", "x.db", (first, second, TableSchema("u", ())), "fp", "now")
    assert schema.table("t") is first and schema.table("u").name == "u" and schema.table("v") is None
    assert schema == other and repr(schema) == repr(other) and hash(schema) == hash(other)


def test_identity_cache_returns_the_same_ids_and_rejects_invalid_names():
    from wechat_bridge.adapters.identity import IdentityLookup, stable_id
    from wechat_bridge.core.errors import BridgeError
    key = bytes(range(32))
    lookup = IdentityLookup("account", key)
    for _ in range(2):
        assert lookup.contact_id("someone") == stable_id("contact", ("account", "someone"), key)
        assert lookup.conversation_id("someone") == stable_id("conversation", ("account", "someone"), key)
    with pytest.raises(BridgeError, match="invalid_identity_components"):
        lookup.contact_id(None)
    with pytest.raises(BridgeError, match="invalid_identity_components"):
        lookup.conversation_id(["list"])


def test_undecodable_hardlink_row_falls_back_to_filtered_queries_once(tmp_path):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    digest = hashlib.md5(b"test").hexdigest()
    files = [file_message(1, "a.txt", 4), file_message(2, "b.txt", 4)]
    cfg = account_case(tmp_path, changes={
        "message/message_0.db": INSERT + ",".join(f[0] for f in files),
        "message/message_resource.db": (f"INSERT INTO ChatName2Id(rowid,user_name) VALUES(1,'{CHAT}');"
            "INSERT INTO MessageResourceInfo(message_id,chat_id,message_local_id,message_svr_id,message_local_type,message_create_time) VALUES" + ",".join(f[1] for f in files) + ";"
            "INSERT INTO MessageResourceDetail(resource_id,message_id,type,size,status,data_index,packed_info) VALUES" + ",".join(f[2] for f in files)),
        # The undecodable row matches neither file message; the old filtered query never decoded it.
        "hardlink/hardlink.db": ("INSERT INTO dir2id(rowid,username) VALUES(1,'2026-01'),(2,'2026-02');"
            "INSERT INTO file_hardlink_info_v4(md5,type,file_name,file_size,dir1,dir2) VALUES"
            f"('{digest}',1,CAST(x'ff' AS TEXT),4,1,0),('{digest}',1,'a.txt',4,1,0),('{digest}',1,'b.txt',4,2,0)")})
    adapter = open_adapter(cfg, build="270102")
    reads = Counter()
    original = adapter._rows

    def counting_rows(relative, table, **kwargs):
        reads[(table, bool(kwargs.get("where")))] += 1
        return original(relative, table, **kwargs)

    adapter._rows = counting_rows
    try:
        chat = next(c for c in adapter.conversations() if c.source_username == CHAT)
        messages = [m for b in adapter.message_batches(chat.conversation_id) for m in b]
        refs = {m.source.local_id: adapter.attachment_refs(m) for m in messages}
    finally:
        adapter.close()
    assert refs["1"][0].relative_path == "msg/file/2026-01/a.txt"
    assert refs["2"][0].relative_path == "msg/file/2026-02/b.txt"
    assert all(r[0].mapping_provenance == "resource_hardlink" for r in refs.values())
    # One failed full scan, then one filtered query per file message.
    assert reads[("file_hardlink_info_v4", False)] == 1 and reads[("dir2id", False)] == 0
    assert reads[("file_hardlink_info_v4", True)] == 2 and reads[("dir2id", True)] == 2


def test_wide_key_fallback_keeps_the_same_order(tmp_path, monkeypatch):
    from wechat_bridge.adapters import wechat_4_1
    # With 2-bit ranks every table of more than 3 rows takes the Python-int key path.
    monkeypatch.setattr(wechat_4_1, "_RANK_BITS", 2)
    monkeypatch.setattr(wechat_4_1, "_RANK_MASK", 3)
    rows = message_rows()[:40]
    cfg = account_case(tmp_path, changes={"message/message_0.db": insert_sql(rows)})
    with wechat_4_1.open_adapter(cfg, build="270102") as adapter:
        chat = next(c for c in adapter.conversations() if c.source_username == CHAT)
        messages = [m for b in adapter.message_batches(chat.conversation_id, batch_size=7) for m in b]
    assert [m.source.local_id for m in messages] == expected_order(rows)


def test_chunked_int64_sort_merges_in_order(monkeypatch):
    from array import array
    import random
    from wechat_bridge.adapters import wechat_4_1
    monkeypatch.setattr(wechat_4_1, "_SORT_CHUNK", 5)
    values = [random.Random(7).randrange(-(1 << 63), 1 << 63) for _ in range(1)] + [random.Random(i).randrange(-1000, 1000) for i in range(37)]
    assert list(wechat_4_1.sorted_int64(array("q", values))) == sorted(values)
    assert list(wechat_4_1.sorted_int64(array("q"))) == []


def test_non_integer_member_id_stays_a_missing_contact(tmp_path):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = account_case(tmp_path, changes={"contact/contact.db": "INSERT INTO chatroom_member VALUES(10,'not-a-rowid'),(10,NULL),(10,2.5),('x',1)"})
    with open_adapter(cfg, build="270102") as adapter:
        ids = {c.source_username: c.contact_id for c in adapter.contacts()}
        group = next(c for c in adapter.conversations() if c.source_username == CHAT)
        members = list(adapter.memberships(group.conversation_id))
    assert [m.contact_id for m in members] == [ids["fictional-alice"], ids["fictional-bob"], None, None, None]
    assert all(m.diagnostic_codes == ("member_contact_missing",) for m in members[2:])


def test_room_renamed_after_the_index_was_read_is_conflicting(tmp_path):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    from wechat_bridge.core.errors import BridgeError
    cfg = account_case(tmp_path)
    with open_adapter(cfg, build="270102") as adapter:
        group = next(c for c in adapter.conversations() if c.source_username == CHAT)
        with Engine(cfg.account_root / "db_storage/contact/contact.db") as writer:
            writer.run("UPDATE chat_room SET username='renamed@chatroom' WHERE id=10")
        with pytest.raises(BridgeError, match="group_identity_conflicting"):
            next(adapter.memberships(group.conversation_id))

