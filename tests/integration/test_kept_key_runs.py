"""Kept key runs: a later page on an unchanged database reads no key statement, and a commit makes it read again."""
import random

import pytest

from tests.integration.test_adapter_reads import insert_sql, message_rows
from tests.integration.test_attachment_paging import follow, tied_case
from tests.integration.test_live_repository import COLUMNS, conversation, factory, live_case, pages, without_times, write
from tests.support.encrypted import Engine
from tests.support.golden import DIRECT_TABLE
from tests.support.schemas import CHAT, TABLE, account_case


def key_statements(monkeypatch):
    """Record the table name of every key statement (ReadTransaction.keys) that a read runs."""
    from wechat_bridge.source.reader import ReadTransaction
    real, tables = ReadTransaction.keys, []

    def counted(self, sql, params=(), **arguments):
        tables.append(next(t for t in (TABLE, DIRECT_TABLE, "Msg_") if t in sql))
        return real(self, sql, params, **arguments)
    monkeypatch.setattr(ReadTransaction, "keys", counted)
    return tables


def test_later_attachment_pages_on_an_unchanged_database_read_no_key_statement(tmp_path, monkeypatch):
    cfg, repository = tied_case(tmp_path, monkeypatch)
    complete = repository.list_attachments(limit=200)["items"]
    statements = key_statements(monkeypatch)
    first = repository.list_attachments(limit=1)
    rest, _ = follow(repository, first, limit=1)
    assert [i["attachment_id"] for i in first["items"] + rest] == [i["attachment_id"] for i in complete]
    assert statements == []


def test_later_message_pages_on_an_unchanged_database_read_no_key_statement(tmp_path, monkeypatch):
    cfg, repository = live_case(tmp_path, monkeypatch)
    chat = conversation(repository, "group")
    items, _ = pages(repository.get_messages, chat, limit=1)
    assert len(items) > 2
    statements = key_statements(monkeypatch)
    again, _ = pages(repository.get_messages, chat, limit=1)
    assert without_times(again) == without_times(items) and statements == []


@pytest.mark.parametrize("change", [
    f"INSERT INTO {TABLE}({COLUMNS}) VALUES(90,2090,1,1,1700000150,'appended text',0)",
    f"UPDATE {TABLE} SET create_time=1600000000 WHERE local_id=(SELECT max(local_id) FROM {TABLE})",
    f"DELETE FROM {TABLE} WHERE local_id=(SELECT min(local_id) FROM {TABLE} WHERE create_time IS NOT NULL)",
])
def test_a_commit_between_pages_makes_the_next_page_read_again_and_equal_a_fresh_server(tmp_path, monkeypatch, change):
    from wechat_bridge.search.live import LiveRepository
    cfg, repository = live_case(tmp_path, monkeypatch)
    chat = conversation(repository, "group")
    first = repository.get_messages(chat, limit=1)
    pages(repository.get_messages, chat, limit=1)  # every run of the chat is kept
    write(cfg, "message/message_0.db", change)
    statements = key_statements(monkeypatch)
    warm = repository.get_messages(chat, limit=1, cursor=first["next_cursor"])
    assert TABLE in statements
    cold = LiveRepository(cfg, adapter_factory=factory)
    fresh = cold.get_messages(chat, limit=1, cursor=first["next_cursor"])
    assert without_times(warm["items"]) == without_times(fresh["items"]) and warm["next_cursor"] == fresh["next_cursor"]
    assert without_times(pages(repository.get_messages, chat, limit=1)[0]) == without_times(pages(cold.get_messages, chat, limit=1)[0])


def fresh_keys(cfg, schema, table, arguments):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    with open_adapter(cfg, build="270102") as adapter:
        return list(adapter.message_keys(schema, table, **arguments))


@pytest.mark.parametrize("seed", range(4))
def test_kept_runs_give_the_keys_of_a_fresh_read_while_another_connection_writes(tmp_path, monkeypatch, seed):
    from wechat_bridge.adapters import wechat_4_1
    from wechat_bridge.adapters.wechat_4_1 import NO_TIME, open_adapter
    # Small runs, so runs are extended, cut at the front and dropped from the cap within a few hundred keys.
    monkeypatch.setattr(wechat_4_1, "KEY_RUN_LIMITS", (3, 30))
    monkeypatch.setattr(wechat_4_1, "MAX_RUN_KEYS", 20)
    monkeypatch.setattr(wechat_4_1, "MAX_KEPT_KEYS", 60)
    rng = random.Random(seed)
    cfg = account_case(tmp_path, changes={"message/message_0.db": insert_sql(message_rows())})
    path = cfg.account_root / "db_storage/message/message_0.db"
    with Engine(path) as writer:
        writer.run("PRAGMA journal_mode=WAL")
    kept = open_adapter(cfg, build="270102")
    schema, table = kept.message_tables(CHAT)[0]
    quoted = schema.quote_table(table)

    def commit():
        when = 1700000000 + rng.randrange(200)
        change = rng.choice([
            insert_sql([(1000 + rng.randrange(1000), rng.choice([None, when]))]).replace("INSERT", "INSERT OR REPLACE", 1),
            insert_sql([(-100 - rng.randrange(1000), when)]).replace("INSERT", "INSERT OR REPLACE", 1),  # below the newest row
            f"UPDATE {quoted} SET create_time={when} WHERE local_id={rng.randrange(-5, 445)}",
            f"DELETE FROM {quoted} WHERE local_id={rng.randrange(-5, 445)}"])
        with Engine(path) as writer:
            writer.run(change)
    starts = [None, NO_TIME] + [1700000000 + d for d in (0, 50, 100, 149, 150, 151)]
    for step in range(40):
        descending = rng.random() < 0.6
        arguments = {"descending": descending, "batch_size": rng.choice([1, 2, 7, 200])}
        if (start := rng.choice(starts)) is not None:
            arguments["start"] = start
        if rng.random() < 0.2:
            arguments["lower"] = 1700000000 + rng.randrange(100)
        if rng.random() < 0.2:
            arguments["type_sql"] = "local_type=1"
        if rng.random() < 0.15:
            commit()
        expected = fresh_keys(cfg, schema, table, arguments)
        found = kept.message_keys(schema, table, **arguments)
        cut = rng.randrange(len(expected) + 1)
        got = [key for _, key in zip(range(cut), found)]
        assert got == expected[:cut], (step, arguments)
        if got and rng.random() < 0.3:
            # A commit between two batches of one scan: the rest of the current batch comes from its read
            # transaction, as the rows of one statement do, and every later batch from the new data.
            commit()
            sign = -1 if descending else 1
            later = [k for k in fresh_keys(cfg, schema, table, arguments) if (sign * k[0], sign * k[1]) > (sign * got[-1][0], sign * got[-1][1])]
            rest, size, old = list(found), arguments["batch_size"], expected[cut:]
            allowed = [old] if len(old) < size else []
            for stale in range(min(len(old), size - 1) + 1):
                edge = old[stale - 1] if stale else got[-1]
                allowed.append(old[:stale] + [k for k in later if (sign * k[0], sign * k[1]) > (sign * edge[0], sign * edge[1])])
            assert rest in allowed, (step, arguments)
    assert kept._kept_total == sum(len(run.ids) for run in kept._runs.values()) <= 60
    kept.close()


def test_the_kept_keys_stay_within_the_cap_and_the_least_recently_used_run_goes_first(tmp_path, monkeypatch):
    from wechat_bridge.adapters import wechat_4_1
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    monkeypatch.setattr(wechat_4_1, "MAX_RUN_KEYS", 50)
    monkeypatch.setattr(wechat_4_1, "MAX_KEPT_KEYS", 120)
    cfg = account_case(tmp_path, changes={"message/message_0.db": insert_sql(message_rows())})
    with open_adapter(cfg, build="270102") as adapter:
        schema, table = adapter.message_tables(CHAT)[0]
        expected = fresh_keys(cfg, schema, table, {})
        assert len(expected) > 300
        # One long run: it keeps only its newest MAX_RUN_KEYS keys and still gives every key once, in order.
        assert list(adapter.message_keys(schema, table)) == expected
        assert [len(run.ids) for run in adapter._runs.values()] == [50]
        streams = [next(reversed(adapter._runs))]
        for lower in (1700000140, 1700000141, 1700000142, 1700000143):
            list(adapter.message_keys(schema, table, lower=lower, descending=True))
            streams.append(next(reversed(adapter._runs)))
            assert adapter._kept_total == sum(len(run.ids) for run in adapter._runs.values()) <= 120
        # The run read first and not used since is gone; the newest stays and serves its stream again.
        assert streams[0] not in adapter._runs and set(streams[2:]) <= set(adapter._runs)
        newest = fresh_keys(cfg, schema, table, {"lower": 1700000143, "descending": True})
        statements = key_statements(monkeypatch)
        assert list(adapter.message_keys(schema, table, lower=1700000143, descending=True, batch_size=7)) == newest
        assert statements == []


def test_only_the_key_statement_reads_more_than_200_rows(tmp_path):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    from wechat_bridge.core.errors import BridgeError
    from wechat_bridge.source.reader import KEY_ROWS
    cfg = account_case(tmp_path, changes={"message/message_0.db": insert_sql(message_rows())})
    with open_adapter(cfg, build="270102") as adapter:
        schema, table = adapter.message_tables(CHAT)[0]
        quoted = schema.quote_table(table)
        with adapter._open(schema.relative_path) as reader, reader.transaction() as tx:
            assert len(tx.keys(f"SELECT create_time,local_id FROM {quoted}", max_rows=KEY_ROWS)) == 450
            for call in (lambda: tx.query(f"SELECT local_id FROM {quoted}", max_rows=201),
                         lambda: tx.keys(f"SELECT create_time,local_id FROM {quoted}", max_rows=KEY_ROWS + 1)):
                with pytest.raises(BridgeError) as error:
                    call()
                assert error.value.code == "invalid_limit"
            with pytest.raises(BridgeError) as error:
                tx.keys(f"SELECT local_id FROM {quoted}", max_rows=KEY_ROWS)
            assert error.value.code == "invalid_query"


def timed_keys(monkeypatch, seconds):
    """Record the LIMIT of every key statement, and make each one appear to take `seconds` on the budget clock."""
    from wechat_bridge.core import budget
    from wechat_bridge.source.reader import ReadTransaction
    real_keys, real_now, offset, limits = ReadTransaction.keys, budget.now, [0.0], []

    def keys(self, sql, params=(), **arguments):
        rows = real_keys(self, sql, params, **arguments)
        limits.append(arguments["max_rows"])
        offset[0] += seconds
        return rows
    monkeypatch.setattr(ReadTransaction, "keys", keys)
    monkeypatch.setattr(budget, "now", lambda: real_now() + offset[0])
    return limits


@pytest.mark.parametrize("seconds, limits", [(0.0, [200, 2000]), (2.4, [200, 2000]), (2.6, [200, 200, 200])])
def test_a_run_extends_by_200_keys_once_its_last_statement_took_half_the_statement_limit(tmp_path, monkeypatch, seconds, limits):
    # So a table whose 200-key statement passes the 5 s limit never meets a statement ten times larger.
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = account_case(tmp_path, changes={"message/message_0.db": insert_sql(message_rows())})
    with open_adapter(cfg, build="270102") as adapter:
        schema, table = adapter.message_tables(CHAT)[0]
        expected = fresh_keys(cfg, schema, table, {})
        assert next(iter(adapter._readers.values())).query_timeout == 5.0
        recorded = timed_keys(monkeypatch, seconds)
        assert list(adapter.message_keys(schema, table)) == expected
    assert recorded == limits


@pytest.mark.parametrize("failure", ["query_timeout", "call_timeout"])
@pytest.mark.parametrize("failing", [1, 2, 4])  # the first statement of the run, its first and a later extension
def test_a_key_statement_that_fails_mid_scan_leaves_nothing_that_a_fresh_read_would_not_give(tmp_path, monkeypatch, failure, failing):
    from wechat_bridge.adapters import wechat_4_1
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    from wechat_bridge.core.errors import BridgeError
    from wechat_bridge.source.reader import ReadTransaction
    monkeypatch.setattr(wechat_4_1, "KEY_RUN_LIMITS", (3, 30))
    cfg = account_case(tmp_path, changes={"message/message_0.db": insert_sql(message_rows())})
    with open_adapter(cfg, build="270102") as adapter:
        schema, table = adapter.message_tables(CHAT)[0]
        for arguments in ({}, {"descending": True}, {"start": 1700000100}):
            expected = fresh_keys(cfg, schema, table, arguments)
            real, count = ReadTransaction.keys, [0]

            def cut(self, sql, params=(), **keywords):
                count[0] += 1
                if count[0] == failing:
                    raise BridgeError(failure)
                return real(self, sql, params, **keywords)
            with monkeypatch.context() as patch:
                patch.setattr(ReadTransaction, "keys", cut)
                got = []
                with pytest.raises(BridgeError) as error:
                    for key in adapter.message_keys(schema, table, batch_size=2, **arguments):
                        got.append(key)
                assert error.value.code == failure
            assert got == expected[:len(got)]
            assert list(adapter.message_keys(schema, table, batch_size=2, **arguments)) == expected
            write_rows = insert_sql([(5000 + failing, 1700000100)]).replace("INSERT", "INSERT OR REPLACE", 1)
            with Engine(cfg.account_root / "db_storage/message/message_0.db") as writer:
                writer.run(write_rows)
            assert list(adapter.message_keys(schema, table, batch_size=2, **arguments)) == fresh_keys(cfg, schema, table, arguments)


def test_a_reopened_connection_never_serves_a_run_of_the_closed_one(tmp_path, monkeypatch):
    # data_version counts commits per connection, so a new connection can show the number an old run was read at.
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = account_case(tmp_path, changes={"message/message_0.db": insert_sql(message_rows())})
    with open_adapter(cfg, build="270102") as adapter:
        schema, table = adapter.message_tables(CHAT)[0]
        assert list(adapter.message_keys(schema, table)) == fresh_keys(cfg, schema, table, {})
        adapter._readers[schema.relative_path].close()
        write(cfg, "message/message_0.db", insert_sql([(7000, 1700000100), (7001, None)]))
        assert list(adapter.message_keys(schema, table)) == fresh_keys(cfg, schema, table, {})


def test_a_run_read_again_is_kept_over_a_run_made_after_it(tmp_path, monkeypatch):
    from wechat_bridge.adapters import wechat_4_1
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    monkeypatch.setattr(wechat_4_1, "MAX_RUN_KEYS", 50)
    monkeypatch.setattr(wechat_4_1, "MAX_KEPT_KEYS", 120)
    cfg = account_case(tmp_path, changes={"message/message_0.db": insert_sql(message_rows())})
    with open_adapter(cfg, build="270102") as adapter:
        schema, table = adapter.message_tables(CHAT)[0]
        streams = []
        for lower in (1700000140, 1700000141):
            list(adapter.message_keys(schema, table, lower=lower, descending=True))
            streams.append(next(reversed(adapter._runs)))
        statements = key_statements(monkeypatch)
        list(adapter.message_keys(schema, table, lower=1700000140, descending=True))  # served by its kept run
        assert statements == []
        for lower in (1700000142, 1700000143, 1700000144, 1700000145):
            list(adapter.message_keys(schema, table, lower=lower, descending=True))
            if not set(streams) <= set(adapter._runs):
                break
        else:
            raise AssertionError("no run was dropped")
        # The run made second and not read since goes first; the run read again stays.
        assert streams[0] in adapter._runs and streams[1] not in adapter._runs


def test_a_later_oldest_first_page_reads_the_run_of_the_first_page(tmp_path, monkeypatch):
    cfg, repository = live_case(tmp_path, monkeypatch)
    chat = conversation(repository, "group")
    statements = key_statements(monkeypatch)
    counts, cursor = [], None
    for _ in range(4):
        before = len(statements)
        result = repository.get_messages(chat, limit=1, cursor=cursor)
        counts.append(len(statements) - before)
        cursor = result["next_cursor"]
        assert cursor is not None
    assert counts[0] > 0 and counts[1:] == [0, 0, 0]


@pytest.mark.parametrize("limit", [1, 2])
@pytest.mark.parametrize("only", [None, "type", "sender"])
def test_oldest_first_walks_with_kept_runs_equal_walks_without_them(tmp_path, monkeypatch, only, limit):
    from wechat_bridge.adapters import wechat_4_1
    from wechat_bridge.search.live import LiveRepository
    # Small runs, so a walk extends runs, cuts them at the front and starts new ones.
    monkeypatch.setattr(wechat_4_1, "KEY_RUN_LIMITS", (3, 4))
    monkeypatch.setattr(wechat_4_1, "MAX_RUN_KEYS", 6)
    cfg, repository = live_case(tmp_path, monkeypatch)
    chat = conversation(repository, "group")
    # Rows without a valid time (NULL, text, out of range) and runs of equal times, so pages cut inside a tie.
    write(cfg, "message/message_0.db", f"INSERT INTO {TABLE}({COLUMNS}) VALUES"
          "(81,2081,1,1,NULL,'no time',0),(82,2082,1,1,'1700000001','text time',0),(83,2083,1,1,99999999999999,'far',0),"
          + ",".join(f"({84 + n},{2084 + n},1,{1 + n % 2},1700000100,'tie {n}',0)" for n in range(7)))
    filters = {}
    if only == "type":
        filters["type"] = "text"
    elif only == "sender":
        filters["sender_id"] = next(i["sender_id"] for i in repository.get_messages(chat, limit=50)["items"] if i.get("sender_id"))
    warm, _ = pages(repository.get_messages, chat, limit=limit, **filters)
    cold, cursor = [], None
    while True:  # a new repository for each page keeps no run between pages
        result = LiveRepository(cfg, adapter_factory=factory).get_messages(chat, limit=limit, cursor=cursor, **filters)
        cold += result["items"]
        if (cursor := result["next_cursor"]) is None:
            break
    assert len(cold) > 4 and without_times(warm) == without_times(cold)


@pytest.mark.parametrize("seed", range(4))
def test_ascending_reads_from_a_start_give_the_keys_of_a_fresh_read_after_a_read_from_the_beginning(tmp_path, monkeypatch, seed):
    from wechat_bridge.adapters import wechat_4_1
    from wechat_bridge.adapters.wechat_4_1 import NO_TIME, open_adapter
    monkeypatch.setattr(wechat_4_1, "KEY_RUN_LIMITS", (5, 40))
    monkeypatch.setattr(wechat_4_1, "MAX_RUN_KEYS", 60)
    rng = random.Random(seed)
    rows = [(n, rng.choice([None, "abc", 1700000005.5, 1700000000 + rng.randrange(30)])) for n in range(-5, 120)]
    cfg = account_case(tmp_path, changes={"message/message_0.db": insert_sql(rows)})
    path = cfg.account_root / "db_storage/message/message_0.db"
    with Engine(path) as writer:
        writer.run("PRAGMA journal_mode=WAL")
    kept = open_adapter(cfg, build="270102")
    schema, table = kept.message_tables(CHAT)[0]
    starts = [1700000000 + d for d in (-1, 0, 7, 15, 29, 30)] + [NO_TIME + 1]
    for step in range(30):
        arguments = {"batch_size": rng.choice([1, 3, 200])}
        if rng.random() < 0.3:
            arguments["type_sql"] = "local_type=1"
        list(zip(range(rng.randrange(150)), kept.message_keys(schema, table, **arguments)))  # a first page keeps its run
        if rng.random() < 0.15:  # a commit between the two reads: the kept run must not serve the second
            with Engine(path) as writer:
                writer.run(insert_sql([(200 + step, rng.choice([None, 1700000000 + rng.randrange(30)]))]))
        arguments["start"] = rng.choice(starts)
        if rng.random() < 0.2:  # a bounded read has keys the ascending run does not order the same way
            arguments["lower"] = 1700000000 + rng.randrange(30)
        expected = fresh_keys(cfg, schema, table, arguments)
        cut = rng.randrange(len(expected) + 1)
        assert [key for _, key in zip(range(cut), kept.message_keys(schema, table, **arguments))] == expected[:cut], (step, arguments)
    kept.close()


def test_a_reopened_connection_never_serves_an_ascending_run_of_the_closed_one_to_a_read_from_a_start(tmp_path, monkeypatch):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = account_case(tmp_path, changes={"message/message_0.db": insert_sql(message_rows())})
    with open_adapter(cfg, build="270102") as adapter:
        schema, table = adapter.message_tables(CHAT)[0]
        assert list(adapter.message_keys(schema, table)) == fresh_keys(cfg, schema, table, {})
        adapter._readers[schema.relative_path].close()
        write(cfg, "message/message_0.db", insert_sql([(7000, 1700000100), (7001, None)]))
        start = {"start": 1700000000}
        assert list(adapter.message_keys(schema, table, **start)) == fresh_keys(cfg, schema, table, start)


@pytest.mark.parametrize("start", [None, "no time", 1600000000, 1700000075, 1800000000])
def test_valid_keys_read_after_an_ascending_read_hold_no_invalid_time(tmp_path, monkeypatch, start):
    # An ascending run from the beginning holds the invalid times first; a valid-time read without a start must not
    # take them from it, and a start below or above every stored time gives the keys of a fresh read.
    from wechat_bridge.adapters.wechat_4_1 import NO_TIME, open_adapter
    start = NO_TIME if start == "no time" else start
    cfg = account_case(tmp_path, changes={"message/message_0.db": insert_sql(message_rows())})
    arguments = (False, start, None, None, 200)
    with open_adapter(cfg, build="270102") as fresh:
        schema, table = fresh.message_tables(CHAT)[0]
        expected = list(fresh._valid_keys(schema, table, [], [], *arguments))
    with open_adapter(cfg, build="270102") as adapter:
        assert any(sort == NO_TIME for sort, _ in adapter.message_keys(schema, table))  # the run holds invalid times
        assert list(adapter._valid_keys(schema, table, [], [], *arguments)) == expected
        assert all(sort != NO_TIME for sort, _ in expected) and (expected or start == 1800000000)


def test_a_commit_after_an_ascending_read_keeps_its_run_from_a_read_from_a_start(tmp_path):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    cfg = account_case(tmp_path, changes={"message/message_0.db": insert_sql(message_rows())})
    with open_adapter(cfg, build="270102") as adapter:
        schema, table = adapter.message_tables(CHAT)[0]
        list(adapter.message_keys(schema, table))
        write(cfg, "message/message_0.db", insert_sql([(7000, 1700000050)]))
        start = {"start": 1700000000}
        assert list(adapter.message_keys(schema, table, **start)) == fresh_keys(cfg, schema, table, start)


def test_an_ascending_run_that_ends_before_the_start_leaves_the_read_to_its_own_statement(tmp_path, monkeypatch):
    from itertools import islice
    from wechat_bridge.adapters import wechat_4_1
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    monkeypatch.setattr(wechat_4_1, "KEY_RUN_LIMITS", (3, 4))
    cfg = account_case(tmp_path, changes={"message/message_0.db": insert_sql(message_rows())})
    with open_adapter(cfg, build="270102") as adapter:
        schema, table = adapter.message_tables(CHAT)[0]
        first = next(adapter.message_keys(schema, table, batch_size=1))  # a run of 3 keys, all before the start
        start = {"start": 1700000100}
        expected = fresh_keys(cfg, schema, table, start)
        assert expected and list(islice(adapter.message_keys(schema, table, **start), len(expected) + 1)) == expected
        statements = key_statements(monkeypatch)  # the read from the start kept its own run and left the first one
        assert next(adapter.message_keys(schema, table, batch_size=1)) == first and statements == []


def test_a_read_from_a_start_extends_the_ascending_run_with_its_own_statement(tmp_path, monkeypatch):
    # The valid-key statement sorts by the stored columns; the ascending one sorts by an expression over every row.
    from wechat_bridge.adapters import wechat_4_1
    from wechat_bridge.adapters.wechat_4_1 import NO_TIME, open_adapter
    from wechat_bridge.source.reader import ReadTransaction
    cfg = account_case(tmp_path, changes={"message/message_0.db": insert_sql(message_rows())})
    with open_adapter(cfg, build="270102") as adapter:
        schema, table = adapter.message_tables(CHAT)[0]
        everything = fresh_keys(cfg, schema, table, {})
        invalid = sum(sort == NO_TIME for sort, _ in everything)
        assert 0 < invalid < len(everything) - 20
        monkeypatch.setattr(wechat_4_1, "KEY_RUN_LIMITS", (invalid + 2, 7))
        next(adapter.message_keys(schema, table, batch_size=1))  # a run of every invalid time and 2 valid ones
        real, statements = ReadTransaction.keys, []

        def recorded(self, sql, params=(), **arguments):
            statements.append(sql)
            return real(self, sql, params, **arguments)
        monkeypatch.setattr(ReadTransaction, "keys", recorded)
        start = {"start": everything[invalid][0]}
        assert list(adapter.message_keys(schema, table, **start)) == fresh_keys(cfg, schema, table, start)
        assert len(statements) > 2 and all("CASE" not in sql and "ORDER BY create_time ASC" in sql for sql in statements)
        statements.clear()  # the statements extended the run of the first read, which now holds every key
        assert list(adapter.message_keys(schema, table)) == everything and statements == []

