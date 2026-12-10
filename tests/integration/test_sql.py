"""The sql tool: read-only statements on synthetic encrypted databases, one code per refusal."""
import asyncio
import json

import pytest

from mcp import Client

from tests.support.encrypted import Engine
from tests.support.schemas import account_case, CHAT, TABLE
from wechat_bridge.core.errors import BridgeError
from wechat_bridge.core.next_action import for_error

INSERT = f"INSERT INTO {TABLE}(local_id,server_id,local_type,real_sender_id,create_time,message_content,WCDB_CT_message_content,packed_info_data) VALUES"
CHANGES = {
    "message/message_0.db": INSERT + "(1,11,1,1,1700000000,'plain text',0,x'0a0102'),(2,12,1,2,1700000001,'second',0,NULL)",
    "message/message_1.db": INSERT + "(7,17,1,1,1700000002,x'28b52ffd00',4,NULL)",
    "contact/contact.db": "CREATE TABLE note(id INTEGER PRIMARY KEY, body TEXT); INSERT INTO note VALUES(1, CAST(x'fffe' AS TEXT))",
}


@pytest.fixture
def account(tmp_path):
    return account_case(tmp_path, changes=CHANGES)


def database_bytes(cfg):
    root = cfg.account_root / "db_storage"
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


def run(cfg, query, **target):
    from wechat_bridge.core.budget import call_budget
    from wechat_bridge.search.live import LiveRepository
    with call_budget():
        return LiveRepository(cfg).sql(query, **target)


def conversation(cfg):
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    with open_adapter(cfg) as adapter:
        return adapter.identities.conversation_id(CHAT)


def test_default_filter_hides_binary_values_and_compression_flags_only(account):
    result = run(account, "SELECT * FROM {msg} ORDER BY local_id", conversation_id=conversation(account))
    assert result["raw"] is False
    first, second = result["results"]
    assert (first["database"], first["table"], first["row_count"]) == ("message/message_0.db", TABLE, 2)
    assert (second["database"], second["table"], second["row_count"]) == ("message/message_1.db", TABLE, 1)
    assert first["hidden_columns"] == second["hidden_columns"] == ["WCDB_CT_message_content"]
    assert first["rows"][0] == {"local_id": 1, "server_id": 11, "local_type": 1, "sort_seq": None, "real_sender_id": 1,
                                "create_time": 1700000000, "message_content": "plain text", "compress_content": None,
                                "packed_info_data": {"omitted": "binary", "bytes": 3}}
    assert second["rows"][0]["message_content"] == {"omitted": "binary", "bytes": 5}
    assert (first["omitted_values"], second["omitted_values"]) == (1, 1)


def test_raw_keeps_every_column_and_returns_binary_as_hex(account):
    result = run(account, "SELECT * FROM {msg} ORDER BY local_id", conversation_id=conversation(account), raw=True)
    first, second = result["results"]
    assert first["rows"][0]["packed_info_data"] == {"hex": "0a0102"}
    assert first["rows"][0]["WCDB_CT_message_content"] == 0
    assert second["rows"][0]["message_content"] == {"hex": "28b52ffd00"}
    assert first["hidden_columns"] == [] and first["omitted_values"] == 0


def test_source_usernames_are_not_hidden_and_read_functions_work(account):
    query = ("SELECT username, nick_name LIKE 'Same%' AS same, datetime(0, 'unixepoch') AS epoch, "
             "json_extract('{\"a\":2}', '$.a') AS j, 1e999 AS big FROM contact WHERE id < 3 ORDER BY id")
    rows = run(account, query, database="contact/contact.db")["results"][0]["rows"]
    assert rows == [{"username": "fictional-alice", "same": 1, "epoch": "1970-01-01 00:00:00", "j": 2, "big": {"float": "Infinity"}},
                    {"username": "fictional-bob", "same": 1, "epoch": "1970-01-01 00:00:00", "j": 2, "big": {"float": "Infinity"}}]
    total = run(account, "SELECT group_concat(username, ',') AS names FROM contact WHERE id < 3", database="contact/contact.db")
    assert total["results"][0]["rows"] == [{"names": "fictional-alice,fictional-bob"}]


REFUSALS = [
    ("INSERT INTO SessionTable VALUES('x',1)", "sql_write_denied"),
    ("UPDATE SessionTable SET type=2", "sql_write_denied"),
    ("DELETE FROM SessionTable", "sql_write_denied"),
    ("REPLACE INTO SessionTable VALUES('x',1)", "sql_write_denied"),
    ("CREATE TABLE forbidden(x)", "sql_write_denied"),
    ("DROP TABLE SessionTable", "sql_write_denied"),
    ("ALTER TABLE SessionTable ADD COLUMN y", "sql_write_denied"),
    ("CREATE INDEX i ON SessionTable(type)", "sql_write_denied"),
    ("REINDEX", "sql_write_denied"),
    ("ANALYZE", "sql_write_denied"),
    ("VACUUM", "sql_write_denied"),
    ("ATTACH DATABASE ':memory:' AS other", "sql_attach_denied"),
    ("DETACH DATABASE main", "sql_attach_denied"),
    ("PRAGMA query_only=OFF", "sql_pragma_denied"),
    ("PRAGMA journal_mode=DELETE", "sql_pragma_denied"),
    ("PRAGMA writable_schema=ON", "sql_pragma_denied"),
    ("PRAGMA user_version=7", "sql_pragma_denied"),
    ("PRAGMA rekey='bad'", "sql_pragma_denied"),
    ("PRAGMA wal_checkpoint(TRUNCATE)", "sql_pragma_denied"),
    ("PRAGMA integrity_check", "sql_pragma_denied"),
    ("PRAGMA quick_check", "sql_pragma_denied"),
    ("PRAGMA cipher_integrity_check", "sql_pragma_denied"),
    ("SELECT * FROM pragma_integrity_check", "sql_pragma_denied"),
    ("SELECT * FROM pragma_quick_check", "sql_pragma_denied"),
    ("SELECT * FROM pragma_cipher_integrity_check", "sql_statement_failed"),
    ("SELECT * FROM pragma_integrity_check('SessionTable')", "sql_pragma_denied"),
    ("SELECT load_extension('libbad')", "sql_function_denied"),
    ("SELECT sqlcipher_export('other')", "sql_function_denied"),
    ("SELECT randomblob(16)", "sql_function_denied"),
    ("CREATE TEMP TABLE scratch(x)", "sql_temp_object_denied"),
    ("CREATE TEMPORARY VIEW v AS SELECT 1", "sql_temp_object_denied"),
    ("CREATE TEMP TABLE scratch AS SELECT * FROM SessionTable", "sql_temp_object_denied"),
    ("BEGIN", "sql_transaction_denied"),
    ("COMMIT", "sql_transaction_denied"),
    ("SAVEPOINT a", "sql_transaction_denied"),
    ("ROLLBACK", "sql_transaction_denied"),
    ("RELEASE a", "sql_transaction_denied"),
    ("SELECT 1; DELETE FROM SessionTable", "sql_single_statement_required"),
    ("SELECT 1; SELECT 2", "sql_single_statement_required"),
    ("", "sql_single_statement_required"),
    ("  ;  ", "sql_single_statement_required"),
    ("SELEC 1", "sql_statement_failed"),
    ("SELECT nothing FROM SessionTable", "sql_statement_failed"),
    ("SELECT a.username, b.username FROM SessionTable a, SessionTable b", "sql_duplicate_column"),
]


@pytest.mark.parametrize("query,code", REFUSALS)
def test_each_refusal_has_its_own_code_and_changes_no_byte(account, query, code):
    before = database_bytes(account)
    with pytest.raises(BridgeError) as error:
        run(account, query, database="session/session.db")
    assert error.value.code == code
    assert for_error(code) == "fix_request"
    assert database_bytes(account) == before


def test_read_pragmas_and_query_plans_work(account):
    columns = run(account, "PRAGMA table_info(SessionTable)", database="session/session.db")["results"][0]["rows"]
    assert [c["name"] for c in columns] == ["username", "type"]
    plan = run(account, "EXPLAIN QUERY PLAN SELECT * FROM SessionTable WHERE username='x'", database="session/session.db")
    assert plan["results"][0]["row_count"] >= 1


def test_vacuum_into_writes_no_copy(account, tmp_path):
    copy = tmp_path / "copy.db"
    with pytest.raises(BridgeError, match="sql_write_denied"):
        run(account, f"VACUUM INTO '{copy}'", database="session/session.db")
    assert not copy.exists()


def test_the_index_fixture_really_has_an_index(account):
    # REINDEX above is refused because session.db has an index to rebuild.
    rows = run(account, "SELECT count(*) AS n FROM sqlite_schema WHERE type='index'", database="session/session.db")
    assert rows["results"][0]["rows"] == [{"n": 1}]


def test_targets(account):
    for query, target, code in [
            ("SELECT 1", {}, "sql_target_required"),
            ("SELECT 1", {"database": "contact/contact.db", "conversation_id": "conversation_" + "0" * 64}, "sql_target_required"),
            ("SELECT 1", {"database": "other/other.db"}, "sql_unknown_database"),
            ("SELECT 1", {"database": "../contact/contact.db"}, "sql_unknown_database"),
            ("SELECT 1", {"database": "message/message_9.db"}, "sql_unknown_database"),
            ("SELECT 1", {"conversation_id": conversation(account)}, "sql_placeholder_missing"),
            ("SELECT * FROM {msg}", {"conversation_id": "conversation_" + "0" * 64}, "conversation_not_found"),
            ("SELECT '" + "x" * 65536 + "'", {"database": "contact/contact.db"}, "sql_invalid_query"),
            ("SELECT '\u0000'", {"database": "contact/contact.db"}, "sql_invalid_query")]:
        with pytest.raises(BridgeError) as error:
            run(account, query, **target)
        assert error.value.code == code, (query[:20], target)


@pytest.mark.parametrize("relative", ["sns/sns.db", "message/message_fts.db"])
def test_moments_and_search_index_databases_are_never_targets(account, relative):
    from wechat_bridge.adapters.sql import run_sql
    from wechat_bridge.adapters.wechat_4_1 import open_adapter
    path = account.account_root / "db_storage" / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    with Engine(path) as writer:
        writer.run("CREATE TABLE t(x)")
    with pytest.raises(BridgeError, match="sql_target_not_allowed"):
        run(account, "SELECT 1", database=relative)
    # Still refused if a later version lists the database as required.
    with open_adapter(account) as adapter:
        adapter._dbs[relative] = adapter._dbs["contact/contact.db"]
        with pytest.raises(BridgeError, match="sql_target_not_allowed"):
            run_sql(adapter, "SELECT 1", database=relative)


def test_row_limit_is_200_for_the_whole_call(account):
    count = "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c LIMIT {n}) SELECT x FROM c"
    assert run(account, count.format(n=200), database="contact/contact.db")["results"][0]["row_count"] == 200
    with pytest.raises(BridgeError, match="sql_too_many_rows"):
        run(account, count.format(n=201), database="contact/contact.db")
    # Two shards of 150 rows each pass 200 together.
    per_shard = "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c LIMIT 150) SELECT x FROM c, (SELECT 1 FROM {msg} LIMIT 1)"
    with pytest.raises(BridgeError, match="sql_too_many_rows"):
        run(account, per_shard, conversation_id=conversation(account))


def test_byte_limit_is_8_mib_for_the_whole_call(account):
    with pytest.raises(BridgeError, match="sql_result_too_large"):
        run(account, "SELECT zeroblob(8388609) AS b", database="contact/contact.db", raw=True)
    with pytest.raises(BridgeError, match="sql_result_too_large"):
        run(account, "SELECT hex(zeroblob(5000000)) AS h", database="contact/contact.db")
    with pytest.raises(BridgeError, match="sql_result_too_large"):
        run(account, "SELECT printf('%.*c', 9000000, 'x') AS p", database="contact/contact.db")
    one = run(account, "SELECT zeroblob(5000000) AS b", database="contact/contact.db")
    assert one["results"][0]["rows"] == [{"b": {"omitted": "binary", "bytes": 5000000}}]
    # 5 MB on each of two shards passes 8 MiB together.
    with pytest.raises(BridgeError, match="sql_result_too_large"):
        run(account, "SELECT zeroblob(5000000) AS b FROM {msg} LIMIT 1", conversation_id=conversation(account))


def test_deadline_covers_the_whole_call(account, monkeypatch):
    from wechat_bridge.adapters import sql
    monkeypatch.setattr(sql, "DEADLINE_SECONDS", 0.3)
    endless = "WITH RECURSIVE c(x) AS (SELECT 1 UNION ALL SELECT x+1 FROM c) SELECT count(*) AS n FROM c"
    with pytest.raises(BridgeError, match="sql_timeout"):
        run(account, endless, database="contact/contact.db")
    with pytest.raises(BridgeError, match="sql_timeout"):
        run(account, endless + " WHERE (SELECT 1 FROM {msg} LIMIT 1)", conversation_id=conversation(account))


def test_invalid_utf8_text_has_its_own_code_and_raw_cast_reads_it(account):
    with pytest.raises(BridgeError, match="sql_text_encoding_invalid"):
        run(account, "SELECT body FROM note", database="contact/contact.db")
    rows = run(account, "SELECT CAST(body AS BLOB) AS n FROM note", database="contact/contact.db", raw=True)
    assert rows["results"][0]["rows"] == [{"n": {"hex": "fffe"}}]


def test_every_sql_code_asks_the_caller_to_fix_the_request():
    from wechat_bridge.adapters.sql import REFUSAL_CODES
    from wechat_bridge.core.next_action import ERROR_ACTIONS
    assert len(REFUSAL_CODES) == 18
    assert {ERROR_ACTIONS.get(code) for code in REFUSAL_CODES} == {"fix_request"}


def test_mcp_tool_returns_rows_and_refusal_codes(account):
    from wechat_bridge.mcp.server import create_server

    async def scenario():
        async with Client(create_server(account, watch=False)) as client:
            tool = next(t for t in (await client.list_tools()).tools if t.name == "sql")
            assert tool.annotations.read_only_hint and not tool.annotations.destructive_hint
            ok = await client.call_tool("sql", {"query": "SELECT username FROM SessionTable ORDER BY username",
                                                "database": "session/session.db"})
            assert not ok.is_error
            assert ok.structured_content["results"][0]["rows"] == [{"username": "fictional-alice"},
                                                                    {"username": "fictional-room@chatroom"}]
            denied = await client.call_tool("sql", {"query": "DELETE FROM SessionTable", "database": "session/session.db"})
            assert denied.is_error and denied.structured_content == {"error": "sql_write_denied", "next_action": "fix_request"}
            big_ids = await client.call_tool("sql", {"query": "SELECT 9007199254740993 AS id, 9007199254740991 AS safe, "
                                                     "-9223372036854775808 AS low", "database": "session/session.db"})
            assert big_ids.structured_content["results"][0]["rows"] == [
                {"id": {"integer": "9007199254740993"}, "safe": 9007199254740991, "low": {"integer": "-9223372036854775808"}}]
            for arguments in ({"query": "SELECT 1", "database": "session/session.db", "raw": "yes"},
                              {"query": "SELECT 1", "database": "session/session.db", "extra": 1},
                              {"query": "SELECT 1", "conversation_id": "not-an-id"}):
                bad = await client.call_tool("sql", arguments)
                assert bad.is_error and bad.structured_content == {"error": "invalid_arguments", "next_action": "fix_request"}
            # The 1 MiB reply cap still applies on top of the 8 MiB result cap.
            big = await client.call_tool("sql", {"query": "SELECT zeroblob(1048576) AS b", "database": "session/session.db",
                                                 "raw": True})
            assert big.structured_content == {"error": "content_too_large", "next_action": "fix_request"}

    asyncio.run(scenario())


def test_cli_prints_rows_and_refusals_with_next_action(account, capsys):
    from wechat_bridge.cli import main
    args = ["--state-dir", str(account.state_dir), "sql"]
    assert main(args + ["SELECT nick_name FROM contact WHERE id=3", "--database", "contact/contact.db"]) == 0
    assert json.loads(capsys.readouterr().out)["results"][0]["rows"] == [{"nick_name": "Fictional group"}]
    assert main(args + ["SELECT packed_info_data FROM {msg} WHERE local_id=1", "--conversation-id", conversation(account),
                        "--raw"]) == 0
    assert json.loads(capsys.readouterr().out)["results"][0]["rows"] == [{"packed_info_data": {"hex": "0a0102"}}]
    assert main(args + ["ATTACH ':memory:' AS x", "--database", "contact/contact.db"]) == 2
    assert json.loads(capsys.readouterr().out) == {"error": "sql_attach_denied", "next_action": "fix_request"}
    assert main(args + ["SELECT 1"]) == 2
    assert json.loads(capsys.readouterr().out) == {"error": "sql_target_required", "next_action": "fix_request"}


def test_sql_reuses_the_live_layer_without_a_conversation_scan(account, monkeypatch):
    """Each call takes the live layer's adapter; the conversation comes from its cached index."""
    from wechat_bridge.adapters import wechat_4_1
    from wechat_bridge.search.live import LiveRepository
    chat = conversation(account)
    opened, scans = [], []

    def factory(cfg):
        adapter = wechat_4_1.open_adapter(cfg)
        opened.append(adapter)
        return adapter
    real = wechat_4_1.Wechat41Adapter.conversations
    monkeypatch.setattr(wechat_4_1.Wechat41Adapter, "conversations", lambda self: scans.append(1) or real(self))
    repository = LiveRepository(account, adapter_factory=factory)
    repository.list_conversations()
    schemas = account.state_dir / "adapter-schemas.json"
    written = schemas.stat().st_mtime_ns
    query = "SELECT local_id FROM {msg} ORDER BY local_id"
    first = repository.sql(query, conversation_id=chat)
    second = repository.sql(query, conversation_id=chat)
    assert first == second and first["results"]
    assert len(opened) == 3 and len(scans) == 1  # One scan for list_conversations, none for sql.
    assert schemas.stat().st_mtime_ns == written
    assert all(not adapter._readers for adapter in opened)  # The call closed its readers.
