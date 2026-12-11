"""Search without WeChat's text index scans the message tables; index builds continue across calls with index_building."""
import base64
import json
import re

import pytest

from tests.integration.test_live_repository import (COLUMNS, budget_per_call, code, conversation, factory, live_case, pages,
                                                    until_done, without_times, write)
from tests.integration.test_shard_key_gap import drop_key
from tests.support.golden import DIRECT_TABLE
from tests.support.live import TEXT_INDEX, add_text_index, sync_text_index
from wechat_bridge.adapters.wechat_4_1 import Wechat41Adapter
from wechat_bridge.core.errors import BridgeError
from wechat_bridge.search.live import LiveRepository


@pytest.fixture(autouse=True)
def windows_move_forward(monkeypatch):
    """Each window of a filtered scan ends past its start: a window that does not would repeat forever."""
    real = Wechat41Adapter._window

    def checked(self, schema, table, above, bound):
        found = real(self, schema, table, above, bound)
        assert found[0] is None or above is None or found[0] > above, (table, above, found)
        return found
    monkeypatch.setattr(Wechat41Adapter, "_window", checked)


def alpha_case(tmp_path, monkeypatch, *, index=True):
    """A live case with four 'alpha' messages in the direct chat, one of them upper case, and one other message."""
    cfg, repository = live_case(tmp_path, monkeypatch, index=index)
    write(cfg, "message/message_0.db", f"INSERT INTO {DIRECT_TABLE}({COLUMNS}) VALUES"
          "(3,2003,1,1,1700001000,'alpha one',0),(4,2004,1,1,1700001100,'alpha two',0),"
          "(5,2005,1,1,1700001200,'alpha three',0),(6,2006,1,1,1700001300,'ALPHA four',0),(7,2007,1,1,1700001400,'beta',0)")
    if index:
        sync_text_index(cfg)
    return cfg, repository


TABLES = 2  # text-index content tables that hold rows in the live case

NEWEST_FIRST = ["ALPHA four", "alpha three", "alpha two", "alpha one"]


def test_search_without_an_index_key_scans_the_message_tables_newest_first(tmp_path, monkeypatch):
    cfg, repository = alpha_case(tmp_path, monkeypatch)
    ranked = repository.search_messages("alpha")
    assert ranked["search_source"] == "text_index" and "text_index_status" not in ranked
    drop_key(cfg, TEXT_INDEX)
    keyless = LiveRepository(cfg, adapter_factory=factory)
    result = keyless.search_messages("alpha")
    assert [i["excerpt"] for i in result["items"]] == NEWEST_FIRST
    assert (result["search_source"], result["text_index_status"], result["diagnostic_codes"]) == (
        "message_scan", "key_missing", ["text_index_unavailable"])
    # The same match rule as the ranked search: the same messages, in another order.
    assert sorted(i["message_id"] for i in result["items"]) == sorted(i["message_id"] for i in ranked["items"])
    items, results = pages(keyless.search_messages, "alpha", limit=1)
    assert without_times(items) == without_times(result["items"]) and len(results) == 4
    assert all(r["search_source"] == "message_scan" for r in results)
    # Filters still apply, and a conversation without a match is an empty page.
    assert keyless.search_messages("alpha", start="2023-11-14T22:33:20Z")["items"][-1]["excerpt"] == "alpha three"
    room = conversation(keyless, "group")
    assert keyless.search_messages("alpha", conversation_id=room)["items"] == []


def test_message_scan_pages_near_the_deadline_without_repeats_or_gaps(tmp_path, monkeypatch):
    from wechat_bridge.search import live
    _, repository = alpha_case(tmp_path, monkeypatch, index=False)
    complete, _ = pages(repository.search_messages, "alpha", limit=2)
    assert [i["excerpt"] for i in complete] == NEWEST_FIRST
    monkeypatch.setattr(live.budget, "soft_expired", lambda: True)
    items, results = pages(repository.search_messages, "alpha", limit=2)
    assert any(r["scan_incomplete"] for r in results) and any(not r["items"] for r in results)
    assert without_times(items) == without_times(complete)
    # A cursor holds a time and an opaque message ID, never a table name or row ID.
    tokens = [r["next_cursor"] for r in results if r["next_cursor"]]
    assert len(tokens) >= 2
    for token in tokens:
        last = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))[:-32])["last"]
        assert type(last[0]) is int and re.fullmatch(r"message_[0-9a-f]{64}", last[1]) and len(last) == 2


def test_a_cursor_stays_with_the_source_that_issued_it(tmp_path, monkeypatch):
    cfg, repository = alpha_case(tmp_path, monkeypatch, index=False)
    first = repository.search_messages("alpha", limit=1)
    assert first["search_source"] == "message_scan"
    add_text_index(cfg)  # the index arrives between two pages
    indexed = LiveRepository(cfg, adapter_factory=factory)
    second = indexed.search_messages("alpha", limit=1, cursor=first["next_cursor"])
    assert (second["search_source"], [i["excerpt"] for i in second["items"]]) == ("message_scan", ["alpha three"])
    assert "text_index_status" not in second
    ranked = indexed.search_messages("alpha", limit=1)
    assert ranked["search_source"] == "text_index"
    drop_key(cfg, TEXT_INDEX)  # the index becomes unreadable between two pages: the ranked order cannot go on
    keyless = LiveRepository(cfg, adapter_factory=factory)
    assert code(lambda: keyless.search_messages("alpha", limit=1, cursor=ranked["next_cursor"])).code == "cursor_expired"
    assert code(lambda: keyless.search_messages("alpha", limit=2, cursor=first["next_cursor"])).code == "invalid_cursor"


def test_index_building_comes_only_after_kept_progress_and_ends_by_repeating(tmp_path, monkeypatch):
    _, repository = live_case(tmp_path, monkeypatch)
    room = conversation(repository, "group")
    newest = repository.get_messages(room)["items"][-1]["message_id"]
    cold = LiveRepository(repository.config, adapter_factory=factory)
    # No table read in the budget: nothing is kept, so the code stays call_timeout.
    with monkeypatch.context() as patch:
        assert code(lambda: budget_per_call(patch, 0)(lambda: cold.get_context(newest))).code == "call_timeout"
    call = budget_per_call(monkeypatch, 1)  # one table per call
    assert code(lambda: call(lambda: cold.get_context(newest))).code == "index_building"
    result, error = until_done(call, lambda: cold.get_context(newest, before=0, after=0))
    assert error is None and result["message"]["message_id"] == newest


def test_a_timeout_after_a_completed_build_stays_call_timeout(tmp_path, monkeypatch):
    # A busy chat adds a row before each call. The build reads it and completes; a later timeout in the
    # same call has nothing to continue, so it must not tell the caller to repeat the call.
    cfg, repository = live_case(tmp_path, monkeypatch)
    direct = conversation(repository, "direct")
    newest = repository.get_messages(direct)["items"][-1]["message_id"]
    write(cfg, "message/message_0.db", f"INSERT INTO {DIRECT_TABLE}({COLUMNS}) VALUES(3,2003,1,1,1700000900,'Fresh',0)")
    real = LiveRepository._scan_rows

    def then_timeout(self, *args):
        assert real(self, *args) is True and self._building is None
        raise BridgeError("call_timeout")
    monkeypatch.setattr(LiveRepository, "_scan_rows", then_timeout)
    assert code(lambda: repository.get_context(newest)).code == "call_timeout"


def test_a_growing_scan_drops_older_scans_to_keep_the_candidate_bound(tmp_path, monkeypatch):
    from wechat_bridge.search import live
    _, repository = alpha_case(tmp_path, monkeypatch)
    monkeypatch.setattr(live, "MAX_SEARCH_CANDIDATES", 4)
    repository.search_messages("alpha", start="2023-01-01T00:00:00Z")  # 4 candidates kept
    repository.search_messages("alpha")  # a second scan that grows to 4: the first is dropped while it grows
    scans = repository._caches["search_scans"]
    assert len(scans) == 1 and sum(len(s["candidates"]) for s in scans.values()) <= 4


def count_index_reads(monkeypatch):
    """Count the text-index rows that each search reads; returns the list of per-read row counts."""
    from wechat_bridge.adapters.wechat_4_1 import Wechat41Adapter
    real, reads = Wechat41Adapter.text_index_rows, []

    def counted(self, **arguments):
        reads.append(0)
        for row in real(self, **arguments):
            reads[-1] += not row.get("bridge_mark")  # a window mark is not a row
            yield row
    monkeypatch.setattr(Wechat41Adapter, "text_index_rows", counted)
    return reads



def follow(call, first, *args, **arguments):
    """Items of the first page plus every page after it, following next_cursor."""
    items, result = list(first["items"]), first
    while result["next_cursor"] is not None:
        result = call(*args, **arguments, cursor=result["next_cursor"])
        items += result["items"]
    return items


RANKED = ["alpha two", "alpha one", "ALPHA four", "alpha three"]  # position, then length, then newest first


def test_text_index_rows_resume_only_when_asked(tmp_path, monkeypatch):
    cfg, _ = alpha_case(tmp_path, monkeypatch)
    adapter = factory(cfg)
    try:
        assert adapter.bind_text_index() == "available"
        plain = list(adapter.text_index_rows())
        assert plain and all("bridge_table" not in row for row in plain)  # the default is unchanged
        rows = list(adapter.text_index_rows(after={}))
        assert [r["bridge_rowid"] for r in rows] == [r["bridge_rowid"] for r in plain]
        first = rows[0]
        rest = list(adapter.text_index_rows(after={first["bridge_table"]: first["bridge_rowid"]}))
        assert [(r["bridge_table"], r["bridge_rowid"]) for r in rest] == [(r["bridge_table"], r["bridge_rowid"]) for r in rows[1:]]
    finally:
        adapter.close()


def ranked_cursor_last(token):
    return json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))[:-32])["last"]


def test_ranked_search_continues_its_candidate_scan_across_calls(tmp_path, monkeypatch):
    from wechat_bridge.search import live
    monkeypatch.setattr(live, "filter_terms", lambda normalized: None)  # every row: the scan without the SQL prefilter
    cfg, repository = alpha_case(tmp_path, monkeypatch)
    reads = count_index_reads(monkeypatch)
    complete, _ = pages(repository.search_messages, "alpha", limit=1)
    assert [i["excerpt"] for i in complete] == RANKED
    rows = reads[0]  # every index row
    del reads[:]
    cold = LiveRepository(cfg, adapter_factory=factory)
    with monkeypatch.context() as patch:
        patch.setattr(live, "SEARCH_CHECK_ROWS", 1)
        patch.setattr(live.budget, "soft_expired", lambda: True)
        calls = 0
        while True:
            calls += 1
            try:
                first = cold.search_messages("alpha", limit=1)
                break
            except BridgeError as error:
                assert error.code == "index_building" and calls <= rows
    # Each cut call kept one row and fetched one more that it did not use. A resumed call also reads back
    # the last row it kept in each table, to see that the table was not rewritten below it: no other kept
    # row is read again.
    assert rows > 2 and calls == rows and rows + calls - 1 <= sum(reads) <= rows + calls - 1 + TABLES * (calls - 1)
    assert first["search_source"] == "text_index"
    # Later pages rank from the kept candidates and read no index row again.
    del reads[:]
    items = follow(cold.search_messages, first, "alpha", limit=1)
    assert sum(reads) == 0 and without_times(items) == without_times(complete)
    # A ranked cursor holds the rank and an opaque tag: no content table, rowid or database ID.
    last = ranked_cursor_last(first["next_cursor"])
    assert [type(v) for v in last[:3]] == [int, int, int] and re.fullmatch(r"[0-9a-f]{32}", last[3]) and len(last) == 4
    assert "message_fts" not in json.dumps(last) and "Msg_" not in json.dumps(last)


def test_a_cut_candidate_scan_ends_with_index_building_and_reads_only_new_rows_later(tmp_path, monkeypatch):
    from wechat_bridge.adapters.wechat_4_1 import Wechat41Adapter
    cfg, repository = alpha_case(tmp_path, monkeypatch)
    real = Wechat41Adapter.text_index_rows

    def cut(self, **arguments):
        for count, row in enumerate(real(self, **arguments)):
            if count == 2:
                raise BridgeError("call_timeout")  # a statement hit the call deadline after two kept rows
            yield row
    with monkeypatch.context() as patch:
        patch.setattr(Wechat41Adapter, "text_index_rows", cut)
        assert code(lambda: repository.search_messages("alpha")).code == "index_building"
    reads = count_index_reads(monkeypatch)
    result = repository.search_messages("alpha", limit=10)
    assert [i["excerpt"] for i in result["items"]] == RANKED
    rows = reads[0]
    # A new message changes message_fts.db: WeChat appends its row, and the next call reads only that row.
    write(cfg, "message/message_0.db", f"INSERT INTO {DIRECT_TABLE}({COLUMNS}) VALUES(8,2008,1,1,1700001500,'alpha',0)")
    write(cfg, TEXT_INDEX, "INSERT INTO message_fts_v4_1_content(c0,c1,c2,c3,c4,c5,c6) SELECT 'alpha',8,NULL,1,c4,c5,1700001500"
          " FROM (SELECT * FROM message_fts_v4_0_content UNION ALL SELECT * FROM message_fts_v4_1_content) WHERE c0='alpha one'")
    del reads[:]
    result = repository.search_messages("alpha", limit=10)
    # The new row, and the last row kept of each content table that the scan has read.
    assert [i["excerpt"] for i in result["items"]] == ["alpha"] + RANKED and reads == [1 + TABLES]
    assert rows > 1


def test_the_candidate_bound_drops_old_scans_and_scans_the_message_tables_when_one_search_is_too_broad(tmp_path, monkeypatch):
    from wechat_bridge.search import live
    _, repository = alpha_case(tmp_path, monkeypatch)
    for query in ("one", "two", "three", "four", "alpha"):
        repository.search_messages(query)
    assert len(repository._caches["search_scans"]) == live.SEARCH_SCANS
    ranked = repository.search_messages("alpha", limit=1)
    monkeypatch.setattr(live, "MAX_SEARCH_CANDIDATES", 3)
    broad = repository.search_messages("alpha", start="2023-01-01T00:00:00Z")  # a new scan, with 4 candidates
    assert (broad["search_source"], broad["diagnostic_codes"]) == ("message_scan", ["search_candidate_limit"])
    assert [i["excerpt"] for i in broad["items"]] == NEWEST_FIRST
    assert "text_index_status" not in broad
    later = repository.search_messages("alpha", start="2023-01-01T00:00:00Z", limit=1)
    items = follow(repository.search_messages, later, "alpha", start="2023-01-01T00:00:00Z", limit=1)
    assert [i["excerpt"] for i in items] == NEWEST_FIRST
    second = repository.search_messages("alpha", start="2023-01-01T00:00:00Z", limit=1, cursor=later["next_cursor"])
    assert (second["search_source"], second["diagnostic_codes"]) == ("message_scan", ["search_candidate_limit"])
    # Kept scans fit the bound, and none holds the dropped candidates.
    assert sum(len(s["candidates"]) for s in repository._caches["search_scans"].values()) <= 3
    # A ranked cursor of a search that became too broad cannot go on.
    repository._caches["search_scans"].clear()
    assert code(lambda: repository.search_messages("alpha", limit=1, cursor=ranked["next_cursor"])).code == "cursor_expired"


def index_max(cfg):
    from tests.support.encrypted import Engine
    with Engine(cfg.account_root / "db_storage" / TEXT_INDEX) as reader:
        found = {t: reader.run(f"SELECT max(rowid) AS m FROM {t}")[0]["m"]
                 for t in ("message_fts_v4_0_content", "message_fts_v4_1_content")}
    return {t: int(m) for t, m in found.items() if m not in (None, "")}


def test_a_filtered_scan_moves_its_mark_past_the_rows_that_the_filter_drops(tmp_path, monkeypatch):
    """A search in one chat reads each index row once, also the rows of other chats that SQL drops."""
    from tests.integration.test_kept_source import index_append
    cfg, repository = alpha_case(tmp_path, monkeypatch)
    direct = conversation(repository, "direct")
    assert [i["excerpt"] for i in repository.search_messages("alpha", conversation_id=direct)["items"]] == RANKED
    for n in range(3):  # three messages of the group: the filtered scan drops them in SQL
        index_append(cfg, f"alpha group {n}", 20 + n, "fictional-room@chatroom", "fictional-alice", 1700002000 + n)
    assert [i["excerpt"] for i in repository.search_messages("alpha", conversation_id=direct)["items"]] == RANKED
    (scan,) = repository._caches["search_scans"].values()
    assert scan["high"] == index_max(cfg)
    reads = count_index_reads(monkeypatch)
    write(cfg, "message/message_0.db", f"INSERT INTO {DIRECT_TABLE}({COLUMNS}) VALUES(8,2008,1,1,1700001500,'alpha',0)")
    index_append(cfg, "alpha", 8, "fictional-alice", "fictional-alice", 1700001500)
    items = repository.search_messages("alpha", conversation_id=direct)["items"]
    assert [i["excerpt"] for i in items] == ["alpha"] + RANKED and reads == [1]


def test_a_row_added_while_a_scan_runs_is_read_by_the_next_call(tmp_path, monkeypatch):
    from tests.integration.test_kept_source import index_append
    from wechat_bridge.adapters.wechat_4_1 import Wechat41Adapter
    cfg, repository = alpha_case(tmp_path, monkeypatch)
    real = Wechat41Adapter.text_index_bounds

    def racing(self):
        bounds = real(self)
        monkeypatch.setattr(Wechat41Adapter, "text_index_bounds", real)
        write(cfg, "message/message_0.db", f"INSERT INTO {DIRECT_TABLE}({COLUMNS}) VALUES(8,2008,1,1,1700001500,'alpha late',0)")
        index_append(cfg, "alpha late", 8, "fictional-alice", "fictional-alice", 1700001500)
        return bounds  # read before the new row: the row lies above the bound
    monkeypatch.setattr(Wechat41Adapter, "text_index_bounds", racing)
    assert "alpha late" not in [i["excerpt"] for i in repository.search_messages("alpha", limit=10)["items"]]
    fresh = LiveRepository(cfg, adapter_factory=factory)
    expected = fresh.search_messages("alpha", limit=10)["items"]
    fresh.close()
    assert "alpha late" in [i["excerpt"] for i in expected]
    assert without_times(repository.search_messages("alpha", limit=10)["items"]) == without_times(expected)


def plain_search(cfg, monkeypatch, *args, **arguments):
    """A search by a new repository without the SQL prefilter: every index row goes to Python."""
    from wechat_bridge.search import live
    with monkeypatch.context() as patch:
        patch.setattr(live, "filter_terms", lambda normalized: None)
        plain = LiveRepository(cfg, adapter_factory=factory)
        try:
            return plain.search_messages(*args, **arguments)
        finally:
            plain.close()


def test_the_prefilter_drops_rows_in_sql_and_finds_the_same_items(tmp_path, monkeypatch):
    cfg, repository = alpha_case(tmp_path, monkeypatch)
    reads = count_index_reads(monkeypatch)
    filtered = repository.search_messages("alpha", limit=10)
    unfiltered = plain_search(cfg, monkeypatch, "alpha", limit=10)
    assert without_times(filtered["items"]) == without_times(unfiltered["items"])
    assert [i["excerpt"] for i in filtered["items"]] == RANKED and reads[0] < reads[1]


def test_a_compatibility_form_passes_the_prefilter(tmp_path, monkeypatch):
    from tests.integration.test_kept_source import index_append
    cfg, repository = alpha_case(tmp_path, monkeypatch)
    write(cfg, "message/message_0.db", f"INSERT INTO {DIRECT_TABLE}({COLUMNS}) VALUES(8,2008,1,1,1700001500,'ＡＬＰＨＡ five',0)")
    index_append(cfg, "ＡＬＰＨＡ five", 8, "fictional-alice", "fictional-alice", 1700001500)
    items = repository.search_messages("alpha", limit=10)["items"]
    assert without_times(items) == without_times(plain_search(cfg, monkeypatch, "alpha", limit=10)["items"])
    assert len(items) == len(RANKED) + 1


def test_a_long_row_skips_the_sql_filter_and_a_short_row_without_a_term_is_dropped(tmp_path, monkeypatch):
    """Past TEXT_INDEX_FILTER_BYTES // terms bytes a row goes to Python unchecked, so many terms never scan a long row."""
    from tests.integration.test_kept_source import index_append
    from wechat_bridge.adapters.wechat_4_1 import TEXT_INDEX_FILTER_BYTES
    from wechat_bridge.search.tokenize import filter_terms, normalize
    cfg, _ = alpha_case(tmp_path, monkeypatch)
    terms = filter_terms(normalize("alpha"))
    limit = TEXT_INDEX_FILTER_BYTES // len(terms)
    texts = {"short": "zz", "at the limit": "z" * limit, "past the limit": "z" * (limit + 1), "long, with the query": "z" * limit + " alpha"}
    for n, text in enumerate(texts.values()):
        index_append(cfg, text, 30 + n, "fictional-alice", "fictional-alice", 1700003000 + n)
    adapter = factory(cfg)
    try:
        assert adapter.bind_text_index() == "available"
        kept = {row["text"] for row in adapter.text_index_rows(after={}, terms=terms) if not row.get("bridge_mark")}
    finally:
        adapter.close()
    assert {name for name, text in texts.items() if text in kept} == {"past the limit", "long, with the query"}
    assert {"alpha one", "ALPHA four"} <= kept and "beta" not in kept


def record_windows(monkeypatch, size):
    from wechat_bridge.adapters import wechat_4_1
    monkeypatch.setattr(wechat_4_1, "TEXT_INDEX_WINDOW", size)
    real, windows = Wechat41Adapter._window, []

    def recorded(self, schema, table, above, bound):
        found = real(self, schema, table, above, bound)
        if found[0] is not None:
            windows.append((table, above, found[0]))
        return found
    monkeypatch.setattr(Wechat41Adapter, "_window", recorded)
    return windows


def test_a_filtered_scan_cut_at_each_window_resumes_at_its_end(tmp_path, monkeypatch):
    from wechat_bridge.search import live
    cfg, repository = alpha_case(tmp_path, monkeypatch)
    expected = without_times(repository.search_messages("alpha", limit=10)["items"])
    windows = record_windows(monkeypatch, 1)
    monkeypatch.setattr(live, "SEARCH_CHECK_ROWS", 1)
    monkeypatch.setattr(live.budget, "soft_expired", lambda: True)
    cold, calls = LiveRepository(cfg, adapter_factory=factory), 0
    while True:
        calls += 1
        try:
            result = cold.search_messages("alpha", limit=10)
            break
        except BridgeError as error:
            assert error.code == "index_building" and calls < 200
    assert without_times(result["items"]) == expected
    # Each window was read once, and each ended one call: the place moved to its end even when no row passed.
    assert len(windows) == len(set(windows)) and calls == len(windows) + 1


def test_sparse_rowids_cost_windows_by_rows_not_by_rowid_range(tmp_path, monkeypatch):
    from tests.support.encrypted import Engine
    cfg, repository = alpha_case(tmp_path, monkeypatch)
    expected = without_times(repository.search_messages("alpha", limit=10)["items"])
    repository.close()
    write(cfg, TEXT_INDEX, "UPDATE message_fts_v4_0_content SET id=id*1000003;UPDATE message_fts_v4_1_content SET id=id*1000003")
    with Engine(cfg.account_root / "db_storage" / TEXT_INDEX) as reader:
        rows = sum(int(reader.run(f"SELECT count(*) AS n FROM message_fts_v4_{n}_content")[0]["n"]) for n in (0, 1))
    windows = record_windows(monkeypatch, 2)
    fresh = LiveRepository(cfg, adapter_factory=factory)
    assert without_times(fresh.search_messages("alpha", limit=10)["items"]) == expected
    assert rows > 4 and len(windows) <= rows // 2 + 2
    fresh.close()


@pytest.mark.parametrize("in_one_chat", [True, False])
def test_a_new_row_that_takes_the_rowid_of_a_deleted_newest_row_is_found(tmp_path, monkeypatch, in_one_chat):
    """WeChat can delete its newest index row (a recalled message); the next row then gets the same rowid."""
    from tests.integration.test_kept_source import append_message
    from tests.support.encrypted import Engine
    cfg, repository = live_case(tmp_path, monkeypatch)
    filters = {"conversation_id": conversation(repository, "direct")} if in_one_chat else {}
    assert repository.search_messages("fresh", **filters)["items"] == []  # a complete scan: its place is the newest row
    with Engine(cfg.account_root / "db_storage" / TEXT_INDEX) as writer:
        newest = writer.run("SELECT max(id) AS m FROM message_fts_v4_1_content")[0]["m"]
        writer.run(f"DELETE FROM message_fts_v4_1_content WHERE id={newest}")
    append_message(cfg)
    with Engine(cfg.account_root / "db_storage" / TEXT_INDEX) as reader:
        assert reader.run("SELECT max(id) AS m FROM message_fts_v4_1_content")[0]["m"] == newest  # the rowid is taken again
    items = repository.search_messages("fresh", **filters)["items"]
    assert [i["excerpt"] for i in items] == ["fresh append"]


def test_a_scan_cut_at_the_call_deadline_keeps_its_progress(tmp_path, monkeypatch):
    """A call that ends at its hard deadline keeps the scan's place: no read of this call follows the cut."""
    from wechat_bridge.core import budget
    cfg, repository = alpha_case(tmp_path, monkeypatch)
    real_rows, real_now, offset = Wechat41Adapter.text_index_rows, budget.now, [0.0]
    monkeypatch.setattr(budget, "now", lambda: real_now() + offset[0])

    def cut(self, **arguments):
        for count, row in enumerate(real_rows(self, **arguments)):
            if count == 2:
                offset[0] += 20  # past this call's deadline, so the reader refuses any later statement of the call
                raise BridgeError("call_timeout")
            yield row
    monkeypatch.setattr(Wechat41Adapter, "text_index_rows", cut)
    outcomes = []
    for _ in range(12):
        with budget.call_budget(10):
            try:
                result = repository.search_messages("alpha", limit=10)
                break
            except BridgeError as error:
                outcomes.append(error.code)
    else:
        pytest.fail(f"the scan did not complete: {outcomes}")
    assert outcomes and set(outcomes) == {"index_building"}
    assert [i["excerpt"] for i in result["items"]] == RANKED


def test_a_row_replaced_right_after_the_scan_read_it_is_found(tmp_path, monkeypatch):
    """The identity at the scan's place comes from the read that set the place, not from a later read."""
    from tests.integration.test_kept_source import append_message
    from tests.support.encrypted import Engine
    cfg, repository = live_case(tmp_path, monkeypatch)
    real = LiveRepository._scan_above

    def replaced_after(self, *args):
        found = real(self, *args)
        monkeypatch.setattr(LiveRepository, "_scan_above", real)
        with Engine(cfg.account_root / "db_storage" / TEXT_INDEX) as writer:
            newest = writer.run("SELECT max(id) AS m FROM message_fts_v4_1_content")[0]["m"]
            writer.run(f"DELETE FROM message_fts_v4_1_content WHERE id={newest}")
        append_message(cfg)
        with Engine(cfg.account_root / "db_storage" / TEXT_INDEX) as reader:
            assert reader.run("SELECT max(id) AS m FROM message_fts_v4_1_content")[0]["m"] == newest
        return found
    monkeypatch.setattr(LiveRepository, "_scan_above", replaced_after)
    assert repository.search_messages("fresh")["items"] == []
    assert [i["excerpt"] for i in repository.search_messages("fresh")["items"]] == ["fresh append"]


def test_a_small_read_does_not_build_the_filter_table(tmp_path, monkeypatch):
    """The filter table costs about 0.15 s once per process; a scan of few rows reads them without it."""
    from wechat_bridge.search import live, tokenize
    monkeypatch.setattr(live, "SEARCH_FILTER_MIN_ROWS", 20000)
    cfg, repository = alpha_case(tmp_path, monkeypatch)
    tokenize._preimages.cache_clear()
    small = [i["excerpt"] for i in repository.search_messages("alpha", limit=10)["items"]]
    assert small == RANKED and not tokenize.filter_ready()
    monkeypatch.setattr(live, "SEARCH_FILTER_MIN_ROWS", 0)
    assert [i["excerpt"] for i in repository.search_messages("alpha one", limit=10)["items"]] == ["alpha one"]
    assert tokenize.filter_ready()
