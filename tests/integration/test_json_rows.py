"""The reader's JSON row form gives the same rows, types, order, limits and errors as reading each cell."""
import pytest

from tests.integration.test_reader import source_case
from tests.support.encrypted import KEY

VALUES = ("(1, 9223372036854775807, 0.1, NULL, 'plain', x'00ff00')",
          "(2, -9223372036854775808, 1e308, 'x', '', x'')",
          "(3, 9007199254740993, -2.5e-300, NULL, 'nul' || char(0) || 'inside', x'7b2262223a2230227d')",
          "(4, 0, 0.30000000000000004, 'y', '{\"b\":\"00\"}', NULL)",
          "(5, 42, 1.0, NULL, '发票 🐈 \"quoted\" \\ back', x'5b315d')")


def reader_case(tmp_path):
    from wechat_bridge.source.reader import open_source
    path, writer, cfg, db = source_case(tmp_path)
    writer.run("CREATE TABLE typed(id INTEGER PRIMARY KEY, big INTEGER, r REAL, maybe TEXT, t TEXT, b BLOB)")
    writer.run("INSERT INTO typed VALUES " + ",".join(VALUES))
    writer.close()
    return open_source(db, KEY, config=cfg)


def both(reader, sql, params=(), **kw):
    """(rows through JSON, rows one cell at a time) of one statement."""
    with reader.transaction() as tx:
        fast = tx.query(sql, params, **kw)
    reader.json_rows = False
    try:
        with reader.transaction() as tx:
            slow = tx.query(sql, params, **kw)
    finally:
        reader.json_rows = True
    return fast, slow


@pytest.mark.parametrize("sql", [
    "SELECT * FROM typed ORDER BY id",
    "SELECT * FROM typed ORDER BY id DESC",
    "SELECT id, b, t FROM typed WHERE id > ? ORDER BY id LIMIT 3",
    "SELECT id AS a, t AS a FROM typed ORDER BY id",  # a repeated name keeps the last value, as before
    "SELECT rowid AS bridge_rowid, substr(t,1,3) AS text, length(t) AS n, typeof(b) AS k FROM typed ORDER BY rowid",
    "WITH x AS (SELECT id, r FROM typed) SELECT r, id FROM x ORDER BY r",
    "SELECT max(id) AS e, count(*) AS n FROM typed",
    "SELECT id FROM typed WHERE id < 0",
])
def test_json_rows_equal_cell_rows(tmp_path, sql):
    with reader_case(tmp_path) as reader:
        params = (1,) if "?" in sql else ()
        fast, slow = both(reader, sql, params)
        assert fast == slow
        assert [list(map(type, row.values())) for row in fast] == [list(map(type, row.values())) for row in slow]


def test_json_rows_keep_exact_values(tmp_path):
    with reader_case(tmp_path) as reader, reader.transaction() as tx:
        rows = {row["id"]: row for row in tx.query("SELECT * FROM typed")}
    assert rows[1]["big"] == 2 ** 63 - 1 and rows[2]["big"] == -2 ** 63 and rows[3]["big"] == 2 ** 53 + 1
    assert rows[4]["r"] == 0.30000000000000004 and rows[3]["r"] == -2.5e-300 and type(rows[5]["r"]) is float
    assert rows[3]["t"] == "nul\x00inside" and rows[4]["t"] == '{"b":"00"}' and rows[2]["t"] == ""
    assert rows[1]["b"] == b"\x00\xff\x00" and rows[2]["b"] == b"" and rows[3]["b"] == b'{"b":"0"}'
    assert rows[4]["b"] is None and rows[1]["maybe"] is None


def test_json_rows_use_one_statement_and_keep_the_row_limit(tmp_path):
    from wechat_bridge.core.errors import BridgeError
    with reader_case(tmp_path) as reader:
        steps = []
        real = reader.lib.sqlite3_column_type
        reader.lib.sqlite3_column_type = lambda *a: steps.append(a) or real(*a)
        try:
            with reader.transaction() as tx:
                assert len(tx.query("SELECT * FROM typed")) == 5
            assert steps == []  # no cell went through ctypes one at a time
        finally:
            reader.lib.sqlite3_column_type = real
        with reader.transaction() as tx, pytest.raises(BridgeError, match="result_limit"):
            tx.query("SELECT * FROM typed", max_rows=4)


def test_json_rows_fall_back_to_cells_for_the_exact_byte_limit_and_encoding_errors(tmp_path, monkeypatch):
    from wechat_bridge.core.errors import BridgeError
    from wechat_bridge.source import reader as module
    path, writer, cfg, db = source_case(tmp_path)
    # 600 quotes: 600 bytes per cell, about 1,200 as JSON text.
    writer.run("CREATE TABLE q(t TEXT, u TEXT)")
    writer.run("INSERT INTO q VALUES (replace(hex(zeroblob(300)),'0','\"'), CAST(x'ff' AS TEXT))")
    writer.close()
    monkeypatch.setattr(module, "MAX_RESULT_BYTES", 1000)
    with module.open_source(db, KEY, config=cfg) as reader, reader.transaction() as tx:
        assert tx.query("SELECT t FROM q") == [{"t": '"' * 600}]  # within the limit per cell, over it as JSON
        with pytest.raises(BridgeError, match="result_too_large"):
            tx.query("SELECT t, t AS again FROM q")
        with pytest.raises(BridgeError, match="invalid_text_encoding"):
            tx.query("SELECT u FROM q")


def test_json_functions_stay_denied_in_statements(tmp_path):
    import sqlite3
    from wechat_bridge.core.errors import BridgeError
    with reader_case(tmp_path) as reader:
        # The authorizer allows them only while the reader runs its own JSON row statement.
        for name in (b"json_array", b"json_object", b"json_group_array", b"json"):
            assert reader._authorize(None, sqlite3.SQLITE_FUNCTION, None, name, None, None) == sqlite3.SQLITE_DENY
        for sql in ("SELECT json_array(1) AS j", "SELECT json_object('b', 1) AS j FROM typed",
                    "SELECT id FROM typed WHERE json_array(id) IS NOT NULL"):
            codes = []
            for flag in (True, True, False):  # twice: a validated statement could be cached
                reader.json_rows = flag
                with reader.transaction() as tx, pytest.raises(BridgeError) as error:
                    tx.query(sql)
                codes.append(error.value.code)
            assert codes == ["source_query_failed"] * 3  # SQLite reports a denied function as not authorized
