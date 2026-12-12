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
