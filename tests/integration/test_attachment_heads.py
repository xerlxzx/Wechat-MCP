"""Kept attachment heads after a write below a table's newest row, read by index and by table checksum."""
import pytest

from tests.integration.test_attachment_paging import kept_tables
from tests.integration.test_live_repository import COLUMNS, conversation, factory, live_case, without_times, write
from tests.support.golden import DIRECT_TABLE, FILE_TYPE
from tests.support.schemas import TABLE
from wechat_bridge.adapters.wechat_4_1 import ATTACHMENT_TYPE_SQL, SUM_MODULUS

IMAGE = "'<msg><img /></msg>'"
SHARDS = {"message/message_0.db": (TABLE, DIRECT_TABLE), "message/message_1.db": (TABLE,)}


def heads_case(tmp_path, monkeypatch, path):
    """The golden account plus, in the direct chat, an old image (3), a text with a late time (6) and a newer text
    with an old time as its newest row (7). local_ids 4 and 5 stay free below the newest row.

    path "index" gives each message table the indexes of WeChat 4.x message tables and sort_seq = create_time*1000,
    and checks tables of any size by index; path "table" keeps the golden tables, which have neither.
    """
    from wechat_bridge.adapters import wechat_4_1
    cfg, repository = live_case(tmp_path, monkeypatch)
    if path == "index":
        monkeypatch.setattr(wechat_4_1, "SUM_TABLE_ROWS", 0)
    write(cfg, "message/message_0.db", f"INSERT INTO {DIRECT_TABLE}({COLUMNS}) VALUES"
          f"(3,2003,3,1,1600000000,{IMAGE},0),(6,2006,1,1,1700000950,'late text',0),(7,2007,1,1,1600000001,'old text',0)")
    if path == "index":
        for relative, tables in SHARDS.items():
            write(cfg, relative, ";".join(
                f'CREATE INDEX "{t}_SENDERID" ON "{t}"(real_sender_id);CREATE INDEX "{t}_SERVERID" ON "{t}"(server_id);'
                f'CREATE INDEX "{t}_SORTSEQ" ON "{t}"(sort_seq);CREATE INDEX "{t}_TYPE_SEQ" ON "{t}"(local_type,sort_seq);'
                f'UPDATE "{t}" SET sort_seq=create_time*1000' for t in tables))
    return cfg, repository


def kinds(repository):
    """{(relative path, table): checksum kind} of every message table."""
    with repository._source() as adapter:
        found = {}
        for schema in {s.relative_path: s for s, _ in adapter.all_message_tables()}.values():
            tables = [t for s, t in adapter.all_message_tables() if s.relative_path == schema.relative_path]
            sums = adapter.attachment_sums(schema, adapter.newest_rows(schema, tables), ATTACHMENT_TYPE_SQL)
            found.update({(schema.relative_path, table): kind for table, (kind, _) in sums.items()})
    return found


def fresh(cfg, **arguments):
    from wechat_bridge.search.live import LiveRepository
    return LiveRepository(cfg, adapter_factory=factory).list_attachments(**arguments)


@pytest.mark.parametrize("path", ["index", "table"])
def test_the_fixture_reads_the_checksum_of_its_path(tmp_path, monkeypatch, path):
    _, repository = heads_case(tmp_path, monkeypatch, path)
    assert set(kinds(repository).values()) == {path}


def test_a_table_below_the_size_limit_is_read_whole_also_with_an_index(tmp_path, monkeypatch):
    from wechat_bridge.adapters import wechat_4_1
    _, repository = heads_case(tmp_path, monkeypatch, "index")
    monkeypatch.setattr(wechat_4_1, "SUM_TABLE_ROWS", 8)  # the direct table's newest local_id is 7
    found = kinds(repository)
    assert found[("message/message_0.db", DIRECT_TABLE)] == "table"
    assert found[("message/message_0.db", TABLE)] == "table"
    monkeypatch.setattr(wechat_4_1, "SUM_TABLE_ROWS", 7)
    assert kinds(repository)[("message/message_0.db", DIRECT_TABLE)] == "index"


def test_a_newest_row_whose_sort_seq_does_not_follow_create_time_gives_the_table_checksum(tmp_path, monkeypatch):
    cfg, repository = heads_case(tmp_path, monkeypatch, "index")
    write(cfg, "message/message_0.db",
          f"INSERT INTO {DIRECT_TABLE}({COLUMNS}, sort_seq) VALUES(8,2008,1,1,1600000002,'new',0,1600000002000+1000)")
    assert kinds(repository)[("message/message_0.db", DIRECT_TABLE)] == "table"
    repository.list_attachments(limit=1)
    write(cfg, "message/message_0.db", f"UPDATE {DIRECT_TABLE} SET create_time=1700000999 WHERE local_id=3")
    assert without_times(repository.list_attachments(limit=1)) == without_times(fresh(cfg, limit=1))


CHANGES = {
    "a newest image below the newest row": f"INSERT INTO {DIRECT_TABLE}({COLUMNS}) VALUES(4,2004,3,1,1700000900,{IMAGE},0)",
    "a deleted image below the newest row": f"DELETE FROM {DIRECT_TABLE} WHERE local_id=3",
    "a text below the newest row that becomes an image": f"UPDATE {DIRECT_TABLE} SET local_type=3,message_content={IMAGE} WHERE local_id=6",
}


@pytest.mark.parametrize("path", ["index", "table"])
@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.parametrize("limit", [1, 50])
def test_a_write_below_the_newest_row_gives_the_page_of_a_fresh_read(tmp_path, monkeypatch, path, change, limit):
    cfg, repository = heads_case(tmp_path, monkeypatch, path)
    repository.list_attachments(limit=limit)
    assert kept_tables(repository)["message/message_0.db"] == {TABLE, DIRECT_TABLE}
    sql = CHANGES[change]
    if path == "index":
        sql += f";UPDATE {DIRECT_TABLE} SET sort_seq=create_time*1000 WHERE local_id=4"
    write(cfg, "message/message_0.db", sql)
    # Only the changed table loses its head; the room table of the same shard keeps it.
    assert kept_tables(repository)["message/message_0.db"] == {TABLE}
    expected = fresh(cfg, limit=limit)
    assert without_times(repository.list_attachments(limit=limit)) == without_times(expected)


def test_an_append_of_other_messages_keeps_every_head_on_both_paths(tmp_path, monkeypatch):
    for path in ("index", "table"):
        cfg, repository = heads_case(tmp_path / path, monkeypatch, path)
        repository.list_attachments(limit=50)
        write(cfg, "message/message_0.db",
              f"INSERT INTO {DIRECT_TABLE}({COLUMNS}, sort_seq) VALUES(8,2008,1,1,1700001000,'new',0,1700001000000)")
        assert kept_tables(repository)["message/message_0.db"] == {TABLE, DIRECT_TABLE}


def test_a_head_outside_a_filtered_call_is_checked_by_the_next_call_that_scans_it(tmp_path, monkeypatch):
    cfg, repository = heads_case(tmp_path, monkeypatch, "index")
    repository.list_attachments(limit=1)
    write(cfg, "message/message_0.db", CHANGES["a newest image below the newest row"]
          + f";UPDATE {DIRECT_TABLE} SET sort_seq=create_time*1000 WHERE local_id=4")
    # This call scans the room's tables only, so the direct chat's head waits for its check.
    repository.list_missing_attachments(conversation_id=conversation(repository, "group"), limit=50)
    assert without_times(repository.list_attachments(limit=1)) == without_times(fresh(cfg, limit=1))


@pytest.mark.parametrize("path, seen", [("index", False), ("table", True)])
def test_a_write_of_create_time_alone_is_seen_only_by_the_table_checksum(tmp_path, monkeypatch, path, seen):
    # The known limit: an index holds sort_seq, not create_time. WeChat 4.x writes both; a write that changes only
    # create_time leaves an index checksum the same, so the head stays and a page that stops before the table
    # leaves the row out.
    cfg, repository = heads_case(tmp_path, monkeypatch, path)
    repository.list_attachments(limit=1)
    write(cfg, "message/message_0.db", f"UPDATE {DIRECT_TABLE} SET create_time=1700000999 WHERE local_id=3")
    assert (DIRECT_TABLE in kept_tables(repository)["message/message_0.db"]) is not seen
    got, expected = repository.list_attachments(limit=1), fresh(cfg, limit=1)
    assert (without_times(got) == without_times(expected)) is seen


@pytest.mark.parametrize("index", [
    'CREATE INDEX "{t}_TYPE_SEQ" ON "{t}"(local_type,sort_seq) WHERE local_type>0',
    'CREATE INDEX "{t}_TYPE_SEQ" ON "{t}"(local_type+0,sort_seq)',
    'CREATE INDEX "{t}_TYPE_SEQ" ON "{t}"(local_type)',
])
def test_a_partial_expression_or_narrower_index_gives_the_table_checksum(tmp_path, monkeypatch, index):
    cfg, repository = heads_case(tmp_path, monkeypatch, "table")
    write(cfg, "message/message_0.db", index.format(t=DIRECT_TABLE) + f";UPDATE {DIRECT_TABLE} SET sort_seq=create_time*1000")
    assert kinds(repository)[("message/message_0.db", DIRECT_TABLE)] == "table"


@pytest.mark.parametrize("path", ["index", "table"])
def test_the_checksum_of_extreme_values_does_not_overflow_and_sees_a_change(tmp_path, monkeypatch, path):
    cfg, repository = heads_case(tmp_path, monkeypatch, path)
    top = (1 << 63) - 1
    # Image types with a bit above the low 32 set, one of them negative, and the largest and smallest integers.
    write(cfg, "message/message_0.db", f"INSERT INTO {DIRECT_TABLE}({COLUMNS}, sort_seq) VALUES"
          f"(5,{top},{(1 << 62) | 3},1,{(1 << 62) // 1000},{IMAGE},0,{(1 << 62) // 1000 * 1000}),"
          f"(4,-{top},{3 - (1 << 32)},1,-{top},{IMAGE},0,-{top})")

    def checksum():
        with repository._source() as adapter:
            schema = next(s for s, t in adapter.all_message_tables() if t == DIRECT_TABLE)
            newest = adapter.newest_rows(schema, [DIRECT_TABLE])
            return adapter.attachment_sums(schema, newest, ATTACHMENT_TYPE_SQL)[DIRECT_TABLE]
    before = checksum()
    assert before[0] == path
    for local_id in (5, 4):
        write(cfg, "message/message_0.db", f"UPDATE {DIRECT_TABLE} SET sort_seq=sort_seq+1000 WHERE local_id={local_id}")
        assert checksum() not in (before, None)
        before = checksum()


def test_a_checksum_read_cut_at_a_first_open_keeps_no_head_without_its_checksum(tmp_path, monkeypatch):
    from wechat_bridge.adapters.wechat_4_1 import Wechat41Adapter
    from wechat_bridge.core.errors import BridgeError
    cfg, repository = heads_case(tmp_path, monkeypatch, "table")
    real, calls = Wechat41Adapter.attachment_sums, [0]

    def cut_once(self, *arguments, **keywords):
        calls[0] += 1
        if calls[0] == 1:
            raise BridgeError("call_timeout")  # the call deadline during the first checksum read
        return real(self, *arguments, **keywords)
    monkeypatch.setattr(Wechat41Adapter, "attachment_sums", cut_once)
    with pytest.raises(BridgeError):
        repository.list_attachments(limit=1)
    repository.list_attachments(limit=1)
    write(cfg, "message/message_0.db", CHANGES["a newest image below the newest row"])
    assert without_times(repository.list_attachments(limit=1)) == without_times(fresh(cfg, limit=1))


@pytest.mark.parametrize("path", ["index", "table"])
def test_large_negative_null_text_and_real_values_give_the_page_of_a_fresh_read(tmp_path, monkeypatch, path):
    cfg, repository = heads_case(tmp_path, monkeypatch, path)
    near = (1 << 61, (1 << 63) - 1, -5, "NULL", "'damaged'", 1.5)
    write(cfg, "message/message_0.db", f"INSERT INTO {DIRECT_TABLE}({COLUMNS}, sort_seq) VALUES"
          + ",".join(f"({100 + i},{2100 + i},3,1,{1600000010 + i},{IMAGE},0,{v})" for i, v in enumerate(near))
          + f",(106,2106,'x',1,1600000020,'text type',0,1600000020000),(107,2107,3,1,'later',{IMAGE},0,NULL)"
          + f",(200,2200,1,1,1600000030,'newest',0,1600000030000)")
    for limit in (1, 50):
        assert without_times(repository.list_attachments(limit=limit)) == without_times(fresh(cfg, limit=limit))
    write(cfg, "message/message_0.db", f"INSERT INTO {DIRECT_TABLE}({COLUMNS}, sort_seq) VALUES"
          f"(50,2050,3,1,1700000900,{IMAGE},0,1700000900000)")
    assert DIRECT_TABLE not in kept_tables(repository)["message/message_0.db"]
    for limit in (1, 50):
        assert without_times(repository.list_attachments(limit=limit)) == without_times(fresh(cfg, limit=limit))


@pytest.mark.parametrize("failing", ["every checksum statement", "statements of several tables"])
@pytest.mark.parametrize("error", ["source_query_failed", "query_timeout"])
def test_a_failed_checksum_statement_drops_the_head_and_never_fails_the_call(tmp_path, monkeypatch, failing, error):
    from wechat_bridge.core.errors import BridgeError
    from wechat_bridge.source.reader import ReadTransaction
    cfg, repository = heads_case(tmp_path, monkeypatch, "index")
    real = ReadTransaction.keys

    def failing_keys(self, sql, *arguments, **keywords):
        if "v * v" in sql and (failing == "every checksum statement" or sql.count(" AS i,") > 1):
            raise BridgeError(error)
        return real(self, sql, *arguments, **keywords)
    monkeypatch.setattr(ReadTransaction, "keys", failing_keys)
    for limit in (1, 50):
        assert without_times(repository.list_attachments(limit=limit)) == without_times(fresh(cfg, limit=limit))
    write(cfg, "message/message_0.db", CHANGES["a newest image below the newest row"]
          + f";UPDATE {DIRECT_TABLE} SET sort_seq=create_time*1000 WHERE local_id=4")
    for limit in (1, 50):
        assert without_times(repository.list_attachments(limit=limit)) == without_times(fresh(cfg, limit=limit))
    # Read one table at a time, the checksums still keep the head of the table that did not change.
    write(cfg, "message/message_0.db", f"INSERT INTO {TABLE}({COLUMNS}, sort_seq) VALUES(90,2090,1,1,1700000990,'new',0,1700000990000)")
    kept = kept_tables(repository)["message/message_0.db"]
    assert (TABLE in kept) is (failing != "every checksum statement")


def test_a_call_reads_the_checksum_of_a_failing_table_once(tmp_path, monkeypatch):
    from wechat_bridge.adapters.wechat_4_1 import Wechat41Adapter
    cfg, repository = heads_case(tmp_path, monkeypatch, "index")
    expected = fresh(cfg, limit=50)
    real, reads = Wechat41Adapter.attachment_sums, []

    def nothing_for_the_direct_table(self, schema, newest, type_sql):
        reads.append(sorted(newest))
        return {t: v for t, v in real(self, schema, newest, type_sql).items() if t != DIRECT_TABLE}
    monkeypatch.setattr(Wechat41Adapter, "attachment_sums", nothing_for_the_direct_table)
    assert without_times(repository.list_attachments(limit=50)) == without_times(expected)
    assert sum(DIRECT_TABLE in r for r in reads) == 1


@pytest.mark.parametrize("read", ["newest_rows", "appended_only", "attachment_sums"])
def test_a_table_outside_the_schema_is_refused_by_every_head_read(tmp_path, monkeypatch, read):
    from wechat_bridge.core.errors import BridgeError
    _, repository = heads_case(tmp_path, monkeypatch, "table")
    with repository._source() as adapter:
        schema = next(s for s, t in adapter.all_message_tables() if t == DIRECT_TABLE)
        call = {"newest_rows": lambda: adapter.newest_rows(schema, ["Msg_fictional_missing"]),
                "appended_only": lambda: adapter.appended_only(schema, "Msg_fictional_missing", (1, 1, 1, 1), ATTACHMENT_TYPE_SQL),
                "attachment_sums": lambda: adapter.attachment_sums(schema, {"Msg_fictional_missing": None}, ATTACHMENT_TYPE_SQL)}[read]
        with pytest.raises(BridgeError) as caught:
            call()
    assert caught.value.code == "source_table_not_allowed"


@pytest.mark.parametrize("path", ["index", "table"])
def test_the_checksum_is_an_exact_integer_for_real_text_and_null_values(tmp_path, monkeypatch, path):
    cfg, repository = heads_case(tmp_path, monkeypatch, path)
    # REAL, TEXT and NULL in every column the checksums mix; 3.5 and 25769803825.5 are attachment types.
    write(cfg, "message/message_0.db", f"INSERT INTO {DIRECT_TABLE}({COLUMNS}, sort_seq) VALUES"
          f"(4,2004,3,1,1600000004.5,{IMAGE},0,1.5),(5,2005,3.5,1,'late',{IMAGE},0,'damaged'),"
          f"(8,2008,25769803825.5,1,NULL,{IMAGE},0,NULL),(9,2009,1,1,1600000009,'newest',0,1600000009000)")

    def checksum():
        with repository._source() as adapter:
            schema = next(s for s, t in adapter.all_message_tables() if t == DIRECT_TABLE)
            return adapter.attachment_sums(schema, adapter.newest_rows(schema, [DIRECT_TABLE]), ATTACHMENT_TYPE_SQL)[DIRECT_TABLE]
    kind, before = checksum()
    assert kind == path and type(before) is int
    # A REAL time that becomes the same integer turns an undated message into a dated one: the table checksum sees it.
    write(cfg, "message/message_0.db", f"UPDATE {DIRECT_TABLE} SET create_time=1600000004 WHERE local_id=4")
    assert (checksum()[1] != before) is (path == "table")


# Values of local_type in each class that SQLite can store in an INTEGER column, around every edge of
# ATTACHMENT_TYPE_SQL: REAL near 3, 49 and 2**32, negative REAL, TEXT, BLOB and NULL.
TYPE_VALUES = ("3", "3.5", "3.999", "2.5", "4.5", "49", "49.5", "48.5", "4294967295.5", "4294967299.5", "25769803825.5",
               "-4294967293.5", "-4294967292.5", "-0.5", "'3'", "'3x'", "'abc'", "x'33'", "x'03'", "NULL")


def test_every_stored_value_of_an_attachment_type_lies_in_a_checksum_range(tmp_path):
    from tests.support.encrypted import Engine
    from wechat_bridge.adapters.wechat_4_1 import ATTACHMENT_TYPE_RANGES
    with Engine(tmp_path / "types.db") as engine:
        engine.run("CREATE TABLE t(local_id INTEGER PRIMARY KEY, local_type INTEGER)")
        engine.run("INSERT INTO t(local_type) VALUES" + ",".join(f"({v})" for v in TYPE_VALUES))
        ranges = " + ".join(f"coalesce({r},0)" for r in ATTACHMENT_TYPE_RANGES)
        rows = engine.run(f"SELECT local_id, typeof(local_type) AS kind, coalesce({ATTACHMENT_TYPE_SQL},0) AS attachment,"
                          f" {ranges} AS ranges FROM t")
    assert len(rows) == len(TYPE_VALUES)
    # Every attachment row is in exactly one range, so the index checksum reads it once.
    assert [r["local_id"] for r in rows if r["attachment"] == "1" and r["ranges"] != "1"] == []
    assert {r["kind"] for r in rows if r["attachment"] == "1"} >= {"integer", "real", "text"}


def test_a_written_row_with_a_real_attachment_type_drops_the_head_on_the_index_path(tmp_path, monkeypatch):
    cfg, repository = heads_case(tmp_path, monkeypatch, "index")
    write(cfg, "message/message_0.db", f"INSERT INTO {DIRECT_TABLE}({COLUMNS}, sort_seq) VALUES"
          f"(5,2005,3.5,1,1600000005,{IMAGE},0,1600000005000)")
    repository.list_attachments(limit=1)
    write(cfg, "message/message_0.db",
          f"UPDATE {DIRECT_TABLE} SET create_time=1700000960,sort_seq=1700000960000 WHERE local_id=5")
    assert DIRECT_TABLE not in kept_tables(repository)["message/message_0.db"]
    assert without_times(repository.list_attachments(limit=1)) == without_times(fresh(cfg, limit=1))


@pytest.mark.parametrize("path", ["index", "table"])
def test_a_time_change_of_the_newest_image_with_an_append_after_it_is_seen(tmp_path, monkeypatch, path):
    # The index checksum does not hold create_time, so the newest row read again by appended_only sees this write.
    cfg, repository = heads_case(tmp_path, monkeypatch, path)
    write(cfg, "message/message_0.db", f"INSERT INTO {DIRECT_TABLE}({COLUMNS}, sort_seq) VALUES"
          f"(8,2008,3,1,1600000002,{IMAGE},0,1600000002000)")
    repository.list_attachments(limit=1)
    write(cfg, "message/message_0.db",
          f"UPDATE {DIRECT_TABLE} SET create_time=1700000990 WHERE local_id=8;"
          f"INSERT INTO {DIRECT_TABLE}({COLUMNS}, sort_seq) VALUES(9,2009,1,1,1600000003,'new text',0,1600000003000)")
    assert without_times(repository.list_attachments(limit=1)) == without_times(fresh(cfg, limit=1))

def checksum_value(local_id, local_type, create_time, sort_seq, path):
    """The value that attachment_sums squares for one attachment row on the given path."""
    value = (local_id % SUM_MODULUS) * 1000003 + (local_type % SUM_MODULUS) * 999983 + sort_seq % SUM_MODULUS
    if path == "table":
        value += (create_time % SUM_MODULUS) * 1000033 + 7
    return value % SUM_MODULUS


@pytest.mark.parametrize("path", ["index", "table"])
def test_an_image_above_the_newest_row_is_listed_when_the_same_write_keeps_the_checksum_equal(tmp_path, monkeypatch, path):
    # The checksum is a sum, so a write that adds a row and deletes a row of the same value leaves it equal (by
    # chance about 1 in 2**31; the local_id here is solved for it). The read of the rows above the newest row is
    # then the only check, and the new image must still be listed.
    cfg, repository = heads_case(tmp_path, monkeypatch, path)
    sort_seq = (lambda time: time * 1000) if path == "index" else (lambda time: 0)  # the golden tables hold no sort_seq
    old, new_time = (3, 3, 1600000000), 1700001000  # the direct chat's old image; a time above every row
    target = checksum_value(*old, sort_seq(old[2]), path)
    rest = checksum_value(0, 3, new_time, sort_seq(new_time), path)
    local_id = (target - rest) * pow(1000003, -1, SUM_MODULUS) % SUM_MODULUS
    while local_id <= 7:
        local_id += SUM_MODULUS
    assert checksum_value(local_id, 3, new_time, sort_seq(new_time), path) == target
    first = repository.list_attachments(limit=200)  # keeps a head for every table
    assert first["items"]
    stored = sort_seq(new_time) if path == "index" else "NULL"
    write(cfg, "message/message_0.db",
          f"DELETE FROM {DIRECT_TABLE} WHERE local_id={old[0]};"
          f"INSERT INTO {DIRECT_TABLE}({COLUMNS},sort_seq) VALUES({local_id},2900,3,1,{new_time},{IMAGE},0,{stored})")
    assert without_times(repository.list_attachments(limit=1)) == without_times(fresh(cfg, limit=1))
    expected = fresh(cfg, limit=200)
    assert any(item["message_id"] not in {i["message_id"] for i in first["items"]} for item in expected["items"])
    assert without_times(repository.list_attachments(limit=200)) == without_times(expected)


@pytest.mark.parametrize("new_type, content", [
    ((1 << 32) | 3, None), (FILE_TYPE, "'<msg><appmsg><type>6</type><title>plan.txt</title></appmsg></msg>'")])
def test_a_type_and_time_change_below_the_newest_row_gives_the_page_of_a_fresh_read(tmp_path, monkeypatch, new_type, content):
    # The index checksum leaves out create_time, so the change of local_type is what shows this write.
    cfg, repository = heads_case(tmp_path, monkeypatch, "index")
    before = repository.list_attachments(limit=1)  # keeps the heads
    changed = f"local_type={new_type},create_time=1700000999" + (f",message_content={content}" if content else "")
    write(cfg, "message/message_0.db", f"UPDATE {DIRECT_TABLE} SET {changed} WHERE local_id=3")  # 7 stays the newest row
    expected = fresh(cfg, limit=1)
    assert without_times(expected["items"]) != without_times(before["items"])
    assert without_times(repository.list_attachments(limit=1)) == without_times(expected)
