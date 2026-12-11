"""Search without WeChat's text index scans the message tables; index builds continue across calls with index_building."""
from tests.integration.test_live_repository import (COLUMNS, budget_per_call, code, conversation, factory, live_case, pages,
                                                    until_done, without_times, write)
from tests.integration.test_shard_key_gap import drop_key
from tests.support.golden import DIRECT_TABLE
from tests.support.live import TEXT_INDEX, add_text_index, sync_text_index
from wechat_bridge.search.live import LiveRepository


def alpha_case(tmp_path, monkeypatch, *, index=True):
    """A live case with four 'alpha' messages in the direct chat, one of them upper case, and one other message."""
    cfg, repository = live_case(tmp_path, monkeypatch, index=index)
    write(cfg, "message/message_0.db", f"INSERT INTO {DIRECT_TABLE}({COLUMNS}) VALUES"
          "(3,2003,1,1,1700001000,'alpha one',0),(4,2004,1,1,1700001100,'alpha two',0),"
          "(5,2005,1,1,1700001200,'alpha three',0),(6,2006,1,1,1700001300,'ALPHA four',0),(7,2007,1,1,1700001400,'beta',0)")
    if index:
        sync_text_index(cfg)
    return cfg, repository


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
    assert all(DIRECT_TABLE not in (r["next_cursor"] or "") for r in results)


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
