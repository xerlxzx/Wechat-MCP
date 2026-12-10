"""Unread counts and recency on conversations and display names on messages (synthetic data only)."""
import asyncio

import pytest

from tests.integration.test_live_repository import COLUMNS, code, conversation, live_case, pages, write
from tests.support.schemas import TABLE
from wechat_bridge.adapters.wechat_4_1 import MAX_NAME_CHARACTERS, Wechat41Adapter, session_activity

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
    items = repository.list_conversations()["items"]
    assert all(i[missing] is None and "session_activity_unavailable" in i["diagnostic_codes"] for i in items)
    from wechat_bridge.core.next_action import for_error
    assert for_error("session_activity_unavailable", reason=reason) == "wait_for_project_update"


def test_without_both_columns_every_option_that_needs_them_fails(tmp_path, monkeypatch):
    _, repository = live_case(tmp_path, monkeypatch)
    assert code(lambda: repository.list_conversations(unread_only=True)).reason == "unread_count_missing"
    assert code(lambda: repository.list_conversations(sort="recent")).reason == "last_timestamp_missing"
    items = repository.list_conversations()["items"]
    assert items and all(i["unread_count"] is None and i["last_timestamp"] is None for i in items)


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
    assert reads == {"contacts": 1, "activity": 4}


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


def test_a_sender_without_a_contact_row_has_no_display_name(tmp_path, monkeypatch):
    cfg, repository = live_case(tmp_path, monkeypatch)
    write(cfg, "contact/contact.db", "DELETE FROM contact WHERE id=2")
    items = repository.get_messages(conversation(repository, "group"))["items"]
    bob = [i for i in items if i["sender_id"] and i["sender_display_name"] is None]
    assert bob and all(i["conversation_display_name"] == "Fictional group" for i in bob)


def test_mcp_missing_column_error_carries_reason_and_next_action(tmp_path, monkeypatch):
    from mcp import Client
    from wechat_bridge.mcp.server import create_server
    cfg, _ = live_case(tmp_path, monkeypatch)

    async def scenario():
        async with Client(create_server(cfg, watch=False)) as client:
            error = (await client.call_tool("list_conversations", {"sort": "recent"})).structured_content
            assert error == {"error": "session_activity_unavailable", "next_action": "wait_for_project_update",
                             "reason": "last_timestamp_missing"}
    asyncio.run(scenario())
