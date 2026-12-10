"""One caller-written, read-only SQL statement over the decrypted source databases.

Adapted from github.com/ethanyzhang/Wechat-MCP (MIT).

The live layer (search/live.py, LiveRepository.sql) passes in the adapter of the
call, so the keys are the ones that call verified and no conversation scan runs.
The statement runs on its own SourceReader, so the reader's authorizer, query_only
connection and progress deadline apply. This module adds a read-only statement
check, a few more read functions, a value length limit, one budget for the whole
call and one error code for each kind of refusal. Rows are raw source values:
usernames, WeChat IDs and paths are not mapped to opaque IDs. The default filter
only removes noise (binary values and WCDB compression flags); it is not a privacy
guard, and raw=True turns it off.
"""
import ctypes as C
import math
import re
import sqlite3 as constants
import time

from ..core.errors import BridgeError
from ..source.discovery import MESSAGE_SHARD, REQUIRED
from ..source.reader import FUNCTIONS, SourceReader, open_source  # noqa: F401  (open_source kept for patching)

MAX_ROWS = 200
MAX_BYTES = 8 * 1024 * 1024
DEADLINE_SECONDS = 5.0
MAX_QUERY_LENGTH = 65536
PLACEHOLDER = "{msg}"
# Optional databases that are never targets, even if a later version makes them required.
EXCLUDED_DATABASES = frozenset(("sns/sns.db", "message/message_fts.db"))
# Storage-engine flags that only say how a binary value is compressed.
INTERNAL_COLUMN = re.compile(r"WCDB_CT_.+", re.IGNORECASE)
# Read-only scalar and aggregate functions allowed for caller statements, on top of
# the reader's FUNCTIONS. Values they build are capped by SQLITE_LIMIT_LENGTH.
SQL_FUNCTIONS = FUNCTIONS | frozenset((
    b"like", b"glob", b"instr", b"replace", b"trim", b"ltrim", b"rtrim", b"round", b"nullif", b"iif",
    b"char", b"unicode", b"quote", b"printf", b"format", b"group_concat", b"avg", b"total",
    b"date", b"time", b"datetime", b"julianday", b"strftime", b"unixepoch",
    b"json", b"json_extract", b"json_type", b"json_valid", b"json_array_length", b"likely", b"unlikely"))
# Larger integers become {"integer": "<digits>"} so JavaScript clients do not round them.
MAX_SAFE_INTEGER = (1 << 53) - 1
SQLITE_LIMIT_LENGTH = 0
SQLITE_TOOBIG = 18

_TEMP_ACTIONS = frozenset((constants.SQLITE_CREATE_TEMP_INDEX, constants.SQLITE_CREATE_TEMP_TABLE,
                           constants.SQLITE_CREATE_TEMP_TRIGGER, constants.SQLITE_CREATE_TEMP_VIEW,
                           constants.SQLITE_DROP_TEMP_INDEX, constants.SQLITE_DROP_TEMP_TABLE,
                           constants.SQLITE_DROP_TEMP_TRIGGER, constants.SQLITE_DROP_TEMP_VIEW))
_TEMP_SCHEMA = frozenset((b"sqlite_temp_master", b"sqlite_temp_schema"))
_ATTACH_ACTIONS = frozenset((constants.SQLITE_ATTACH, constants.SQLITE_DETACH))
_TRANSACTION_ACTIONS = frozenset((constants.SQLITE_TRANSACTION, constants.SQLITE_SAVEPOINT))
# Reader codes and the sql code that replaces each one.
_READER_CODES = {
    "multiple_or_empty_statements": "sql_single_statement_required",
    "invalid_query": "sql_invalid_query",
    "query_timeout": "sql_timeout",
    "result_limit": "sql_too_many_rows",
    "result_too_large": "sql_result_too_large",
    "invalid_text_encoding": "sql_text_encoding_invalid",
    "source_query_failed": "sql_statement_failed",
    "operation_denied": "sql_write_denied",
}
# Every sql_* code this module raises; each maps to fix_request in core/next_action.py.
REFUSAL_CODES = frozenset(_READER_CODES.values()) | frozenset((
    "sql_target_required", "sql_unknown_database", "sql_target_not_allowed", "sql_placeholder_missing",
    "sql_attach_denied", "sql_temp_object_denied", "sql_pragma_denied", "sql_function_denied",
    "sql_transaction_denied", "sql_duplicate_column"))


# These checks read every page while the statement is prepared, before the progress handler can stop them.
FULL_SCAN_PRAGMAS = frozenset((b"integrity_check", b"quick_check", b"cipher_integrity_check"))


class SqlReader(SourceReader):
    """A SourceReader for caller statements: records denials and refuses statements that are not read-only."""

    def __init__(self, *args):
        self.denials = []
        self._guard = False
        super().__init__(*args)
        self.lib.sqlite3_limit(self.ptr, SQLITE_LIMIT_LENGTH, MAX_BYTES)
        self._guard = True

    def _authorize(self, handle, action, arg1, arg2, db, origin):
        try:
            if self._guard and action == constants.SQLITE_FUNCTION and arg2 and arg2.lower() in SQL_FUNCTIONS:
                return 0
            if action == constants.SQLITE_PRAGMA and (arg1 or b"").lower() in FULL_SCAN_PRAGMAS and self._guard:
                result = constants.SQLITE_DENY
            else:
                result = super()._authorize(handle, action, arg1, arg2, db, origin)
            if result and len(self.denials) < 16:
                self.denials.append((action, arg1))
            return result
        except BaseException:
            # Exceptions must never cross the ctypes callback boundary.
            return constants.SQLITE_DENY

    def _execute(self, sql, params=(), *, max_rows=200):
        if not self._guard or self._control:
            return super()._execute(sql, params, max_rows=max_rows)
        self.denials.clear()
        if not isinstance(sql, str) or "\u0000" in sql or len(sql) > MAX_QUERY_LENGTH:
            raise BridgeError("invalid_query")
        # A first prepare checks what the reader cannot see: a statement that writes
        # without an authorizer action (VACUUM, VACUUM INTO) and repeated column names.
        statement, tail = C.c_void_p(), C.c_char_p()
        encoded = sql.encode("utf-8")
        try:
            self._check(self.lib.sqlite3_prepare_v2(self.ptr, encoded, len(encoded), C.byref(statement), C.byref(tail)))
            if statement:
                if not self.lib.sqlite3_stmt_readonly(statement):
                    raise BridgeError("statement_not_read_only")
                names = [self.lib.sqlite3_column_name(statement, i) for i in range(self.lib.sqlite3_column_count(statement))]
                if len(set(names)) != len(names):
                    raise BridgeError("duplicate_column")
        finally:
            if statement:
                self.lib.sqlite3_finalize(statement)
        return super()._execute(sql, params, max_rows=max_rows)


def _classify(error, denials):
    """The sql code for a failed statement, from the recorded authorizer denials first."""
    actions = {action for action, _ in denials}
    if actions & _ATTACH_ACTIONS:
        return "sql_attach_denied"
    if actions & _TEMP_ACTIONS or any(target in _TEMP_SCHEMA for _, target in denials):
        return "sql_temp_object_denied"
    if constants.SQLITE_PRAGMA in actions:
        return "sql_pragma_denied"
    if constants.SQLITE_FUNCTION in actions:
        return "sql_function_denied"
    if actions & _TRANSACTION_ACTIONS:
        return "sql_transaction_denied"
    if denials or error.code == "statement_not_read_only":
        return "sql_write_denied"
    if error.code == "duplicate_column":
        return "sql_duplicate_column"
    if error.native_code is not None and error.native_code & 255 == SQLITE_TOOBIG:
        return "sql_result_too_large"
    return _READER_CODES.get(error.code, error.code)


def _value(value, raw):
    """One cell as strict JSON: a blob becomes {"hex"} (raw) or an omitted marker; infinity and big integers strings."""
    if isinstance(value, int) and not -MAX_SAFE_INTEGER <= value <= MAX_SAFE_INTEGER:
        return {"integer": str(value)}
    if isinstance(value, bytes):
        return {"hex": value.hex()} if raw else {"omitted": "binary", "bytes": len(value)}
    if isinstance(value, float) and not math.isfinite(value):
        return {"float": "Infinity" if value > 0 else "-Infinity"}
    return value


def _size(rows):
    return sum(len(v) if isinstance(v, bytes) else len(v.encode("utf-8")) if isinstance(v, str) else 0
               for row in rows for v in row.values())


def _shape(database, table, rows, raw):
    hidden = [] if raw else sorted({k for row in rows for k in row if INTERNAL_COLUMN.fullmatch(k)})
    omitted = 0 if raw else sum(isinstance(v, bytes) for row in rows for k, v in row.items() if k not in hidden)
    shaped = [{k: _value(v, raw) for k, v in row.items() if k not in hidden} for row in rows]
    return {"database": database, "table": table, "row_count": len(shaped), "rows": shaped,
            "hidden_columns": hidden, "omitted_values": omitted}


def _targets(adapter, query, database, conversation_id):
    """[(relative path, table or None, statement)] for one call; raises a sql_* or lookup code."""
    if (database is None) == (conversation_id is None):
        raise BridgeError("sql_target_required")
    if not isinstance(query, str) or "\u0000" in query or len(query) > MAX_QUERY_LENGTH:
        raise BridgeError("sql_invalid_query")
    if database is not None:
        if not isinstance(database, str) or database in EXCLUDED_DATABASES:
            raise BridgeError("sql_target_not_allowed")
        allowed = database in REQUIRED or MESSAGE_SHARD.fullmatch(database) is not None
        if database in getattr(adapter, "skipped_shards", ()):
            raise BridgeError("key_coverage_incomplete")  # The shard exists, but no verified key opens it.
        if not allowed or database not in adapter._dbs:
            raise BridgeError("sql_unknown_database")
        return [(database, None, query)]
    if PLACEHOLDER not in query:
        raise BridgeError("sql_placeholder_missing")
    username = adapter.conversation(conversation_id).source_username
    import hashlib
    name = "Msg_" + hashlib.md5(username.encode()).hexdigest()
    return [(schema.relative_path, name, query.replace(PLACEHOLDER, schema.quote_table(name)))
            for schema in adapter.schemas
            if MESSAGE_SHARD.fullmatch(schema.relative_path) and schema.table(name)
            and schema.relative_path in adapter._dbs]


def run_sql(adapter, query, *, database=None, conversation_id=None, raw=False):
    """Run one read-only statement on one database, or once per shard of one conversation.

    With conversation_id each {msg} becomes that shard's quoted message table. The
    whole call shares one budget: 200 rows, 8 MiB of text and blob data, 5 s.
    Raises a sql_* code, conversation_not_found, or a reader code such as source_busy.
    """
    if type(raw) is not bool:
        raise BridgeError("invalid_arguments")
    targets = _targets(adapter, query, database, conversation_id)
    deadline = time.monotonic() + DEADLINE_SECONDS
    results, rows_left, bytes_left = [], MAX_ROWS, MAX_BYTES
    for relative, table, statement in targets:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise BridgeError("sql_timeout")
        db = adapter._dbs[relative]
        entry = adapter._keys[db.database_id]
        if entry.profile != "sqlcipher4":
            raise BridgeError("invalid_cipher_configuration")
        reader = SqlReader(db, entry.raw_key, adapter.config, entry.profile)
        try:
            reader.query_timeout = remaining
            try:
                with reader.transaction() as tx:
                    rows = tx.query(statement, max_rows=max(rows_left, 1))
            except BridgeError as error:
                raise BridgeError(_classify(error, reader.denials), native_code=error.native_code) from None
        finally:
            reader.close()
        if len(rows) > rows_left:
            raise BridgeError("sql_too_many_rows")
        bytes_left -= _size(rows)
        if bytes_left < 0:
            raise BridgeError("sql_result_too_large")
        rows_left -= len(rows)
        results.append(_shape(relative, table, rows, raw))
    return {"raw": raw, "results": results}

