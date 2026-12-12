"""Unread counts and recency on conversations, display names on messages, and recent_messages (synthetic data only)."""
import asyncio
import base64
import hashlib
import json
import re

import pytest

from tests.integration.test_live_repository import COLUMNS, OPAQUE, code, conversation, live_case, pages, write
from tests.integration.test_shard_key_gap import drop_key
from tests.support.errors import tool_error
from tests.support.schemas import TABLE
from wechat_bridge.adapters.wechat_4_1 import MAX_NAME_CHARACTERS, Wechat41Adapter, session_activity

START = "2023-11-14T22:13:20Z"  # 1700000000, the first dated synthetic message
ACTIVITY = ("ALTER TABLE SessionTable ADD COLUMN unread_count INTEGER;"
            "ALTER TABLE SessionTable ADD COLUMN last_timestamp INTEGER;")


def with_activity(cfg, *, room=(3, 1700000500), alice=(0, 1700000050)):
    write(cfg, "session/session.db", ACTIVITY + ";".join(
        f"UPDATE SessionTable SET unread_count={unread},last_timestamp={last} WHERE username='{name}'"
        for name, (unread, last) in (("fictional-room@chatroom", room), ("fictional-alice", alice))))


def by_kind(items):
    return {i["kind"]: i for i in items}


# ---- unread counts and recency --------------------------------------------------------------------------------------

def test_conversations_carry_unread_count_and_last_activity(tmp_path, monkeypatch):
    cfg, repository = live_case(tmp_path, monkeypatch)
    with_activity(cfg)
    items = by_kind(repository.list_conversations()["items"])
    assert (items["group"]["unread_count"], items["group"]["last_timestamp"]) == (3, "2023-11-14T22:21:40+00:00")
    assert (items["direct"]["unread_count"], items["direct"]["last_timestamp"]) == (0, "2023-11-14T22:14:10+00:00")
    assert all(not any(c.startswith("session_activity") for c in i["diagnostic_codes"]) for i in items.values())
    assert all(i["content_trust"] == "untrusted_external" and "source_username" not in i for i in items.values())


def test_unread_only_keeps_conversations_with_unread_messages(tmp_path, monkeypatch):
    cfg, repository = live_case(tmp_path, monkeypatch)
    with_activity(cfg)
    assert [i["kind"] for i in repository.list_conversations(unread_only=True)["items"]] == ["group"]
    write(cfg, "session/session.db", "UPDATE SessionTable SET unread_count=0")
    assert repository.list_conversations(unread_only=True)["items"] == []


def test_recent_sort_puts_newest_activity_first_and_pages_without_repeats(tmp_path, monkeypatch):
    cfg, repository = live_case(tmp_path, monkeypatch)
    with_activity(cfg)
    items, results = pages(repository.list_conversations, sort="recent", limit=1)
    assert [i["kind"] for i in items] == ["group", "direct"] and len(results) == 2
    write(cfg, "session/session.db", "UPDATE SessionTable SET last_timestamp=1700009999 WHERE username='fictional-alice'")
    assert [i["kind"] for i in repository.list_conversations(sort="recent")["items"]] == ["direct", "group"]
    # Equal times order by conversation ID; an unknown time sorts last.
    write(cfg, "session/session.db", "UPDATE SessionTable SET last_timestamp=1700000000")
    tied = repository.list_conversations(sort="recent")["items"]
    assert [i["conversation_id"] for i in tied] == sorted(i["conversation_id"] for i in tied)
    write(cfg, "session/session.db", "UPDATE SessionTable SET last_timestamp=NULL WHERE username='fictional-room@chatroom'")
    assert [i["kind"] for i in repository.list_conversations(sort="recent")["items"]] == ["direct", "group"]


@pytest.mark.parametrize("missing, call, reason", [
    ("unread_count", lambda r: r.list_conversations(unread_only=True), "unread_count_missing"),
    ("last_timestamp", lambda r: r.list_conversations(sort="recent"), "last_timestamp_missing"),
])
def test_a_missing_activity_column_is_an_error_not_an_empty_page(tmp_path, monkeypatch, missing, call, reason):
    cfg, repository = live_case(tmp_path, monkeypatch)
    present = "last_timestamp" if missing == "unread_count" else "unread_count"
    write(cfg, "session/session.db", f"ALTER TABLE SessionTable ADD COLUMN {present} INTEGER; UPDATE SessionTable SET {present}=1")
    error = code(lambda: call(repository))
    assert (error.code, error.reason) == ("session_activity_unavailable", reason)
    # The default listing still answers; each item says why its value is null.
    page = repository.list_conversations()
    assert page["diagnostic_codes"] == ["session_activity_unavailable"]
    assert all(i[missing] is None and "session_activity_unavailable" not in i["diagnostic_codes"] for i in page["items"])
    from wechat_bridge.core.next_action import for_error
    assert for_error("session_activity_unavailable", reason=reason) == "wait_for_project_update"


def test_without_both_columns_every_option_that_needs_them_fails(tmp_path, monkeypatch):
    _, repository = live_case(tmp_path, monkeypatch)
    assert code(lambda: repository.list_conversations(unread_only=True)).reason == "unread_count_missing"
    assert code(lambda: repository.list_conversations(sort="recent")).reason == "last_timestamp_missing"
    page = repository.list_conversations()
    items = page["items"]
    assert items and all(i["unread_count"] is None and i["last_timestamp"] is None for i in items)
    assert page["diagnostic_codes"] == ["session_activity_unavailable"]
    assert not any("session_activity_unavailable" in i["diagnostic_codes"] for i in items)


@pytest.mark.parametrize("unread, last", [(-1, 1700000000), (1_000_001, 1700000000), (1, 1700000000000), (1, -5), ("'7'", "'x'")])
def test_implausible_activity_values_become_null_with_a_code(tmp_path, monkeypatch, unread, last):
    cfg, repository = live_case(tmp_path, monkeypatch)
    write(cfg, "session/session.db", ACTIVITY + f"UPDATE SessionTable SET unread_count={unread},last_timestamp={last}")
    for item in repository.list_conversations()["items"]:
        assert "session_activity_invalid" in item["diagnostic_codes"]
        assert type(item["unread_count"]) is int or item["unread_count"] is None
        assert item["last_timestamp"] is None or item["last_timestamp"].endswith("+00:00")


def test_session_activity_rejects_bool_and_milliseconds():
    columns = {"unread_count", "last_timestamp"}
    assert session_activity({"unread_count": True, "last_timestamp": 1700000000}, columns)[0] is None
    assert session_activity({"unread_count": 2, "last_timestamp": 1700000000000}, columns)[1:3] == (None, -(1 << 63))
    assert session_activity({"unread_count": 2, "last_timestamp": 0}, columns)[3] == ()
    assert session_activity({}, {"unread_count"})[3] == ("session_activity_unavailable",)


def test_invalid_options_have_their_own_codes(tmp_path, monkeypatch):
    _, repository = live_case(tmp_path, monkeypatch)
    assert code(lambda: repository.list_conversations(sort="newest")).code == "invalid_sort"
    assert code(lambda: repository.list_conversations(unread_only=1)).code == "invalid_filter"


def test_a_new_message_rereads_session_activity_but_not_contacts(tmp_path, monkeypatch):
    cfg, repository = live_case(tmp_path, monkeypatch)
    with_activity(cfg)
    reads = {"contacts": 0, "activity": 0}
    contacts, activity = Wechat41Adapter.contacts, Wechat41Adapter.session_activity

    def counted(name, method):
        def call(self, *args, **kwargs):
            reads[name] += 1
            return method(self, *args, **kwargs)
        return call
    monkeypatch.setattr(Wechat41Adapter, "contacts", counted("contacts", contacts))
    monkeypatch.setattr(Wechat41Adapter, "session_activity", counted("activity", activity))
    repository.list_conversations()
    assert reads == {"contacts": 1, "activity": 1}
    for unread in (5, 6, 7):
        write(cfg, "session/session.db", f"UPDATE SessionTable SET unread_count={unread} WHERE username='fictional-room@chatroom'")
        write(cfg, "message/message_0.db", f"INSERT INTO {TABLE}({COLUMNS}) VALUES({100 + unread},{9000 + unread},1,1,{1700000900 + unread},"
                                           f"'fictional-alice:\nNew {unread}',0)")
        assert by_kind(repository.list_conversations()["items"])["group"]["unread_count"] == unread
        assert repository.recent_messages(START)["items"][0]["text"] == f"New {unread}"
    assert reads == {"contacts": 1, "activity": 4}


def test_a_new_message_does_not_build_the_conversation_list_again(tmp_path, monkeypatch):
    """Only new, removed or moved SessionTable rows change the list; unread counts and times come from the activity read."""
    cfg, repository = live_case(tmp_path, monkeypatch)
    with_activity(cfg)
    real, builds = Wechat41Adapter.conversations, []

    def counted(self):
        builds.append(1)
        yield from real(self)
    monkeypatch.setattr(Wechat41Adapter, "conversations", counted)
    first = repository.list_conversations()["items"]
    for unread in (5, 6):
        write(cfg, "session/session.db", f"UPDATE SessionTable SET unread_count={unread},last_timestamp={1700000900 + unread}"
                                         " WHERE username='fictional-room@chatroom'")
        assert by_kind(repository.list_conversations()["items"])["group"]["unread_count"] == unread
    assert len(builds) == 1
    write(cfg, "session/session.db", "INSERT INTO SessionTable(username,type) VALUES('fictional-bob',0)")
    assert len(repository.list_conversations()["items"]) == len(first) + 1 and len(builds) == 2


def test_names_are_cut_in_sql_and_an_oversized_name_does_not_break_the_listing(tmp_path, monkeypatch):
    cfg, repository = live_case(tmp_path, monkeypatch)
    # About 2 MB of name in one row; WeChat's own limit is not known.
    write(cfg, "contact/contact.db", "UPDATE contact SET nick_name=replace(hex(zeroblob(1000000)),'00','名') WHERE id=1;"
                                     "UPDATE contact SET remark=replace(hex(zeroblob(1000000)),'00','r') WHERE id=2")
    contacts = repository.list_contacts()["items"]
    names = sorted(len(c["display_name"]) for c in contacts if c["display_name"])
    assert names[-1] == MAX_NAME_CHARACTERS
    assert all(len(c["nickname"] or "") <= MAX_NAME_CHARACTERS and len(c["remark"] or "") <= MAX_NAME_CHARACTERS for c in contacts)
    direct = by_kind(repository.list_conversations()["items"])["direct"]
    assert direct["display_name"] == "名" * MAX_NAME_CHARACTERS


# ---- display names on message results -------------------------------------------------------------------------------

def test_every_message_result_carries_sender_and_conversation_display_names(tmp_path, monkeypatch):
    _, repository = live_case(tmp_path, monkeypatch)
    room = conversation(repository, "group")
    timeline = repository.get_messages(room)["items"]
    dated = [i for i in timeline if i["sender_id"]]
    assert dated and all(i["sender_display_name"] == "Same name" and i["conversation_display_name"] == "Fictional group" for i in dated)
    hit = repository.search_messages("line")["items"][0]
    assert hit["conversation_display_name"] == "Fictional group" and hit["sender_display_name"] == "Same name"
    context = repository.get_context(hit["message_id"], before=1, after=1)
    assert context["message"]["conversation_display_name"] == "Fictional group"
    assert all("sender_display_name" in i and "conversation_display_name" in i for i in context["items"])
    recent = repository.recent_messages(START)["items"]
    assert {i["conversation_display_name"] for i in recent} == {"Fictional group", "Same name"}


def test_a_sender_without_a_contact_row_has_no_display_name(tmp_path, monkeypatch):
    cfg, repository = live_case(tmp_path, monkeypatch)
    write(cfg, "contact/contact.db", "DELETE FROM contact WHERE id=2")
    items = repository.get_messages(conversation(repository, "group"))["items"]
    bob = [i for i in items if i["sender_id"] and i["sender_display_name"] is None]
    assert bob and all(i["conversation_display_name"] == "Fictional group" for i in bob)


# ---- recent_messages ----------------------------------------------------------------------------------------------

def test_recent_messages_spans_every_conversation_newest_first(tmp_path, monkeypatch):
    _, repository = live_case(tmp_path, monkeypatch)
    result = repository.recent_messages(START)
    items = result["items"]
    times = [i["utc_timestamp"] for i in items]
    assert times == sorted(times, reverse=True) and len(items) == 10
    assert {i["conversation_id"] for i in items} == {conversation(repository, k) for k in ("group", "direct")}
    assert all(i["content_trust"] == "untrusted_external" and i["utc_timestamp"] for i in items)
    assert result["source"] == "live" and result["scan_incomplete"] is False and result["next_cursor"] is None
    ascending = repository.recent_messages(START, order="asc")["items"]
    assert [i["message_id"] for i in ascending] == [i["message_id"] for i in items][::-1]


def test_recent_messages_filters_by_end_type_and_sender(tmp_path, monkeypatch):
    _, repository = live_case(tmp_path, monkeypatch)
    window = repository.recent_messages(START, end="2023-11-14T22:14:59Z")["items"]
    assert {i["utc_timestamp"] for i in window} == {"2023-11-14T22:13:20+00:00", "2023-11-14T22:14:10+00:00"}
    texts = repository.recent_messages(START, type="text")["items"]
    assert texts and all(i["type"] == "text" for i in texts)
    sender = texts[0]["sender_id"]
    assert all(i["sender_id"] == sender for i in repository.recent_messages(START, sender_id=sender)["items"])
    assert repository.recent_messages("2030-01-01T00:00:00Z")["items"] == []


def test_recent_messages_pages_equal_one_full_page(tmp_path, monkeypatch):
    _, repository = live_case(tmp_path, monkeypatch)
    full = [i["message_id"] for i in repository.recent_messages(START, limit=200)["items"]]
    for order in ("desc", "asc"):
        items, results = pages(repository.recent_messages, START, order=order, limit=1)
        expected = full if order == "desc" else full[::-1]
        assert [i["message_id"] for i in items] == expected and len(results) == len(full)


def test_recent_messages_argument_errors(tmp_path, monkeypatch):
    _, repository = live_case(tmp_path, monkeypatch)
    assert code(lambda: repository.recent_messages(None)).code == "start_required"
    assert code(lambda: repository.recent_messages(START, order="newest")).code == "invalid_order"
    for start, end in (("2023-11-14T22:13:20", None), ("yesterday", None), (START, "2023-11-14T00:00:00Z"), ("x" * 65, None)):
        assert code(lambda: repository.recent_messages(start, end=end)).code == "invalid_time_range"
    assert code(lambda: repository.recent_messages(START, type="sticker")).code == "invalid_filter"
    assert code(lambda: repository.recent_messages(START, sender_id="contact_x")).code == "invalid_id"
    token = repository.recent_messages(START, limit=1)["next_cursor"]
    assert code(lambda: repository.recent_messages(START, limit=1, order="asc", cursor=token)).code == "invalid_cursor"
    from wechat_bridge.core.next_action import for_error
    assert {for_error(c) for c in ("start_required", "invalid_order", "invalid_sort")} == {"fix_request"}


def test_recent_messages_cursors_hold_no_table_names_or_source_hashes(tmp_path, monkeypatch):
    cfg, repository = live_case(tmp_path, monkeypatch)
    with_activity(cfg)
    results = pages(repository.recent_messages, START, limit=1)[1] + pages(repository.list_conversations, sort="recent", limit=1)[1]
    tokens = [r["next_cursor"] for r in results if r["next_cursor"]]
    assert len(tokens) > 5
    for token in tokens:
        data = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))[:-32].decode()
        payload = json.loads(data)
        assert all(type(v) is int or OPAQUE.fullmatch(v) for v in payload["last"])
        # Only opaque IDs may hold hex: no Msg_ table, no other 32-hex value.
        assert "Msg_" not in data and not re.search(r"[0-9a-f]{32}", OPAQUE.sub("", data).replace(payload["b"], ""))


def many_conversations(cfg, count, per):
    """count synthetic direct chats in message_1.db, each with per text messages one second apart."""
    statements, sessions = [], []
    for n in range(count):
        name = f"fictional-many-{n}"
        table = "Msg_" + hashlib.md5(name.encode()).hexdigest()
        statements.append(f"CREATE TABLE {table}(local_id INTEGER PRIMARY KEY, server_id INTEGER, local_type INTEGER, sort_seq INTEGER,"
                          " real_sender_id INTEGER, create_time INTEGER, message_content TEXT, compress_content TEXT,"
                          " packed_info_data BLOB, WCDB_CT_message_content INTEGER)")
        statements.append(f"INSERT INTO {table}({COLUMNS}) VALUES" + ",".join(
            f"({i + 1},{n * 1000 + i},1,1,{1700100000 + n * per + i},'many {n} {i}',0)" for i in range(per)))
        sessions.append(f"('{name}',0)")
    write(cfg, "message/message_1.db", ";".join(statements))
    write(cfg, "session/session.db", "INSERT INTO SessionTable(username,type) VALUES" + ",".join(sessions))


def test_recent_messages_work_limit_gives_partial_pages_that_page_on(tmp_path, monkeypatch):
    from wechat_bridge.search import live
    cfg, repository = live_case(tmp_path, monkeypatch)
    many_conversations(cfg, 20, 5)
    full = [i["message_id"] for i in repository.recent_messages(START, limit=200)["items"]]
    assert len(full) == 110
    decoded = []
    real = live.LiveRepository._decode

    def counting(self, adapter, people, keys):
        decoded.append(len(keys))
        return real(self, adapter, people, keys)
    monkeypatch.setattr(live.LiveRepository, "_decode", counting)
    monkeypatch.setattr(live, "MAX_RECENT_KEYS", 7)
    first = repository.recent_messages(START, limit=200)
    assert first["scan_incomplete"] is True and first["next_cursor"] and len(first["items"]) < 110
    assert sum(decoded) <= 7 + 200
    items, results = pages(repository.recent_messages, START, limit=200)
    assert [i["message_id"] for i in items] == full
    assert all(r["scan_incomplete"] for r in results[:-1]) and results[-1]["scan_incomplete"] is False


@pytest.mark.parametrize("order", ["desc", "asc"])
def test_recent_messages_work_limit_cutting_inside_a_group_of_equal_times_repeats_and_skips_nothing(tmp_path, monkeypatch, order):
    from wechat_bridge.search import live
    cfg, repository = live_case(tmp_path, monkeypatch)
    many_conversations(cfg, 6, 3)
    # Every chat gets the same three times, so each time is a tie group of 6 messages across chats.
    write(cfg, "message/message_1.db", ";".join(
        f"UPDATE Msg_{hashlib.md5(f'fictional-many-{n}'.encode()).hexdigest()} SET create_time=1700100000+local_id" for n in range(6)))
    full = [i["message_id"] for i in repository.recent_messages(START, order=order, limit=200)["items"]]
    assert len(full) == 18 + 10  # the 6 chats plus the 10 dated golden messages
    for cut in (1, 4, 5, 6, 7):  # inside a group, on its last key, and past it
        monkeypatch.setattr(live, "MAX_RECENT_KEYS", cut)
        items, results = pages(repository.recent_messages, START, order=order, limit=200)
        ids = [i["message_id"] for i in items]
        assert ids == full, cut
        assert len(set(ids)) == len(ids)
        assert any(r["scan_incomplete"] for r in results[:-1])


def test_recent_messages_near_the_deadline_returns_partial_pages(tmp_path, monkeypatch):
    from wechat_bridge.search import live
    cfg, repository = live_case(tmp_path, monkeypatch)
    many_conversations(cfg, 5, 3)
    full = [i["message_id"] for i in repository.recent_messages(START, limit=200)["items"]]
    assert full
    monkeypatch.setattr(live.budget, "soft_expired", lambda: True)
    # No dated message is unsupported, so every decoded batch is dropped: each page is partial and moves on.
    items, results = pages(repository.recent_messages, START, type="unsupported", limit=3)
    assert items == [] and len(results) > 3
    assert all(r["scan_incomplete"] for r in results[:-1]) and results[-1]["next_cursor"] is None


def test_recent_messages_through_the_service_flags_a_skipped_shard(tmp_path, monkeypatch):
    from wechat_bridge.mcp.service import ToolService
    cfg, _ = live_case(tmp_path, monkeypatch)
    service = ToolService(cfg)
    full = service.queries.recent_messages(START)
    assert "key_coverage_incomplete" not in full
    drop_key(cfg, "message/message_1.db")
    partial = service.queries.recent_messages(START)
    assert partial["key_coverage_incomplete"] is True and 0 < len(partial["items"]) < len(full["items"])
    # The direct chat lives in message_0.db, which stays readable.
    assert {i["conversation_display_name"] for i in partial["items"]} == {"Fictional group", "Same name"}


def test_mcp_tools_expose_the_new_arguments_and_mark_content(tmp_path, monkeypatch):
    from mcp import Client
    from wechat_bridge.mcp.server import create_server
    cfg, _ = live_case(tmp_path, monkeypatch)
    with_activity(cfg)

    async def scenario():
        async with Client(create_server(cfg)) as client:
            schemas = {t.name: t.input_schema for t in (await client.list_tools()).tools}
            recent = schemas["recent_messages"]
            assert recent["required"] == ["start"] and recent["properties"]["start"]["maxLength"] == 64
            assert set(recent["properties"]) == {"start", "end", "type", "sender_id", "order", "limit", "cursor", "detail"}
            assert {"unread_only", "sort"} <= set(schemas["list_conversations"]["properties"])
            result = await client.call_tool("recent_messages", {"start": START, "limit": 2, "detail": "full"})
            data = result.structured_content
            assert not result.is_error and len(data["items"]) == 2 and data["next_cursor"]
            assert all(i["content_trust"] == "untrusted_external" and "conversation_display_name" in i for i in data["items"])
            # The default compact page names each conversation once, under the alias its items carry.
            compact = (await client.call_tool("recent_messages", {"start": START, "limit": 2})).structured_content
            assert [i["message_id"] for i in compact["items"]] == [i["message_id"] for i in data["items"]]
            assert all(i["content_trust"] == "untrusted_external" for i in compact["items"])
            assert [compact["conversation_names"][i["conversation"]] for i in compact["items"]] == [
                i["conversation_display_name"] for i in data["items"]]
            listed = (await client.call_tool("list_conversations", {"unread_only": True, "sort": "recent"})).structured_content
            assert [i["unread_count"] for i in listed["items"]] == [3]
            for arguments, expected in (({}, "invalid_arguments"), ({"start": START, "order": "up"}, "invalid_order"),
                                        ({"start": "2023-11-14"}, "invalid_time_range")):
                error = (await client.call_tool("recent_messages", arguments)).structured_content
                assert error["error"] == expected and error["next_action"] == "fix_request"
            error = (await client.call_tool("list_conversations", {"unread_only": "yes"})).structured_content
            assert error["error"] == "invalid_arguments"
    asyncio.run(scenario())


def test_mcp_missing_column_error_carries_reason_and_next_action(tmp_path, monkeypatch):
    from mcp import Client
    from wechat_bridge.mcp.server import create_server
    cfg, _ = live_case(tmp_path, monkeypatch)

    async def scenario():
        async with Client(create_server(cfg)) as client:
            error = (await client.call_tool("list_conversations", {"sort": "recent"})).structured_content
            assert error == tool_error("session_activity_unavailable", "wait_for_project_update", reason="last_timestamp_missing")
    asyncio.run(scenario())


# ---- sort by name ---------------------------------------------------------------------------------------------------

def rename(cfg, direct, group):
    write(cfg, "contact/contact.db", f"UPDATE contact SET nick_name='{direct}' WHERE username='fictional-alice';"
                                     f"UPDATE contact SET nick_name='{group}' WHERE username='fictional-room@chatroom'")


@pytest.mark.parametrize("direct, group, expected", [
    ("Bravo", "alpha", ["group", "direct"]),  # a case-sensitive sort puts "Bravo" first
    ("alpha", "Bravo", ["direct", "group"]),
])
def test_name_sort_orders_by_casefolded_display_name_and_pages_with_id_only_cursors(tmp_path, monkeypatch, direct, group, expected):
    cfg, repository = live_case(tmp_path, monkeypatch)
    rename(cfg, direct, group)
    assert [i["kind"] for i in repository.list_conversations()["items"]] == expected
    items, results = pages(repository.list_conversations, limit=1)
    assert [i["kind"] for i in items] == expected and len(results) == 2
    payload = base64.urlsafe_b64decode(results[0]["next_cursor"] + "==")[:-32]
    assert json.loads(payload)["last"] == [items[0]["conversation_id"]]
    assert "alpha" not in payload.decode().lower() and "bravo" not in payload.decode().lower()


def test_equal_names_fall_back_to_conversation_id(tmp_path, monkeypatch):
    cfg, repository = live_case(tmp_path, monkeypatch)
    rename(cfg, "Same", "same")
    ids = [i["conversation_id"] for i in repository.list_conversations()["items"]]
    assert ids == sorted(ids)
    assert [i["conversation_id"] for i in pages(repository.list_conversations, limit=1)[0]] == ids


def test_a_name_sort_cursor_for_an_unknown_conversation_expires(tmp_path, monkeypatch):
    from wechat_bridge.search.live import binding
    _, repository = live_case(tmp_path, monkeypatch)
    bound = binding("conversations", {"kind": None, "query": ""}, 1)
    gone = repository._token(bound, ["conversation_" + "0" * 64])
    assert code(lambda: repository.list_conversations(limit=1, cursor=gone)).code == "cursor_expired"
    wrong_shape = repository._token(bound, ["alpha", "conversation_" + "0" * 64])
    assert code(lambda: repository.list_conversations(limit=1, cursor=wrong_shape)).code == "invalid_cursor"
