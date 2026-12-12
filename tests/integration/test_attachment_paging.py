"""list_attachments pages newest message first, then attachment ID, with cursors that hold across pages and deadlines."""
import pytest

from tests.integration.test_live_repository import COLUMNS, code, factory, live_case, pages, until_done, without_times, write
from tests.support.golden import DIRECT_TABLE
from tests.support.schemas import TABLE
from wechat_bridge.core.errors import BridgeError
from wechat_bridge.search.cursor import binding, decode_live_cursor

RESOURCE = ("INSERT INTO MessageResourceInfo(message_id,chat_id,message_local_id,message_svr_id,message_local_type,"
            "message_create_time,packed_info) VALUES")
DETAIL = "INSERT INTO MessageResourceDetail(resource_id,message_id,type,size,status,packed_info) VALUES"


def tied_case(tmp_path, monkeypatch):
    """The golden account plus two images in the direct chat at the time of room message 6, one with two resources,
    and one image without a valid time.

    So one sort value spans two tables, two messages at that time hold more than one attachment, and one
    attachment sorts after every dated one.
    """
    cfg, repository = live_case(tmp_path, monkeypatch)
    write(cfg, "message/message_0.db", f"INSERT INTO {DIRECT_TABLE}({COLUMNS}) VALUES"
          "(3,2003,3,1,1700000400,'<msg><img /></msg>',0),(4,2004,3,1,1700000400,'<msg><img /></msg>',0),"
          "(5,2005,3,1,NULL,'<msg><img /></msg>',0)")
    write(cfg, "message/message_resource.db",
          "INSERT INTO ChatName2Id(rowid,user_name) VALUES(2,'fictional-alice');"
          f"{RESOURCE}(203,2,3,2003,3,1700000400,NULL),(204,2,4,2004,3,1700000400,NULL);"
          f"{DETAIL}(2031,203,131073,5,0,NULL),(2032,203,262145,3,0,NULL),(2041,204,131073,5,0,NULL)")
    return cfg, repository


def message_time(repository, message_id):
    return repository.get_context(message_id, before=0, after=0)["message"]["utc_timestamp"]


def ordered(repository, items):
    """True when items are newest message first, then attachment ID ascending within one message time."""
    # A message without a valid time sorts after every dated one.
    keys = [(message_time(repository, i["message_id"]) or "", i["attachment_id"]) for i in items]
    return all(a[0] > b[0] or (a[0] == b[0] and a[1] < b[1]) for a, b in zip(keys, keys[1:]))


def test_every_page_size_gives_the_one_page_order_without_repeats_or_gaps(tmp_path, monkeypatch):
    _, repository = tied_case(tmp_path, monkeypatch)
    complete = repository.list_attachments(limit=200)["items"]
    tied = [i for i in complete if message_time(repository, i["message_id"]) == "2023-11-14T22:20:00+00:00"]
    assert len({i["message_id"] for i in tied}) == 3 and len(tied) >= 4  # one time, two tables, several attachments
    assert ordered(repository, complete) and len({i["attachment_id"] for i in complete}) == len(complete)
    assert message_time(repository, complete[-1]["message_id"]) is None
    for limit in (1, 2, 3, 5):
        items, results = pages(repository.list_attachments, limit=limit)
        assert without_times(items) == without_times(complete), limit
        assert not any(r["scan_incomplete"] for r in results)


@pytest.mark.parametrize("filters", [{}, {"kind": "image"}, {"kind": "file"}, {"availability": "identity_mismatch"}])
def test_a_scan_at_the_deadline_moves_forward_on_every_page_and_ends(tmp_path, monkeypatch, filters):
    from wechat_bridge.search import live
    _, repository = tied_case(tmp_path, monkeypatch)
    complete = repository.list_attachments(limit=200, **filters)["items"]
    times = len({message_time(repository, i["message_id"]) for i in repository.list_attachments(limit=200)["items"]})
    monkeypatch.setattr(live.budget, "soft_expired", lambda: True)
    for limit in (1, 2):
        items, results = pages(repository.list_attachments, limit=limit, **filters)
        assert without_times(items) == without_times(complete)
        tokens = [r["next_cursor"] for r in results if r["next_cursor"]]
        assert len(tokens) == len(set(tokens))  # no page repeats a cursor, so the paging cannot loop
        assert any(r["scan_incomplete"] for r in results)
        # Every page holds an item or passes at least one message time, so the pages end.
        assert len(results) <= len(complete) + times + 1


def test_a_scan_point_cursor_holds_a_time_and_the_after_all_attachments_mark(tmp_path, monkeypatch):
    from wechat_bridge.search import live
    _, repository = tied_case(tmp_path, monkeypatch)
    monkeypatch.setattr(live.budget, "soft_expired", lambda: True)
    first, error = until_done(lambda fn: fn(), lambda: repository.list_attachments(kind="file", limit=1))
    assert error is None and first["scan_incomplete"] and first["next_cursor"]
    bound = binding("attachments", {"message_id": None, "kind": "file", "representation": None, "availability": None,
                                    "query": ""}, 1)
    last = decode_live_cursor(first["next_cursor"], repository._key, bound)
    assert type(last[0]) is int and last[1] == live.AFTER_ATTACHMENTS and len(last) == 2
    second = repository.list_attachments(kind="file", limit=1, cursor=first["next_cursor"])
    assert second["next_cursor"] != first["next_cursor"]


def test_a_newer_message_between_pages_leaves_the_cursor_where_it_was(tmp_path, monkeypatch):
    cfg, repository = tied_case(tmp_path, monkeypatch)
    complete = repository.list_attachments(limit=200)["items"]
    first = repository.list_attachments(limit=2)
    write(cfg, "message/message_0.db", f"INSERT INTO {TABLE}({COLUMNS}) VALUES(8,1008,3,1,1700009000,'fictional-alice:\n<msg><img /></msg>',0)")
    write(cfg, "message/message_resource.db", f"{RESOURCE}(80,1,8,1008,3,1700009000,NULL);{DETAIL}(801,80,131073,5,0,NULL)")
    rest, _ = follow(repository, first)
    assert without_times(first["items"] + rest) == without_times(complete)
    assert repository.list_attachments(limit=1)["items"][0]["attachment_id"] not in {i["attachment_id"] for i in complete}


def follow(repository, first, limit=2):
    items, results, result = [], [], first
    while result["next_cursor"] is not None:
        result = repository.list_attachments(limit=limit, cursor=result["next_cursor"])
        items += result["items"]
        results.append(result)
    return items, results


def test_the_attachments_of_one_message_page_in_attachment_id_order(tmp_path, monkeypatch):
    _, repository = tied_case(tmp_path, monkeypatch)
    by_message = {}
    for item in repository.list_attachments(limit=200)["items"]:
        by_message.setdefault(item["message_id"], []).append(item["attachment_id"])
    several = [m for m, ids in by_message.items() if len(ids) > 1]
    assert len(several) >= 2
    for message_id in several:
        items, _ = pages(repository.list_attachments, message_id, limit=1)
        assert [i["attachment_id"] for i in items] == sorted(by_message[message_id])


ATTACHMENTS = {"message_id": None, "kind": None, "representation": None, "availability": None, "query": ""}


@pytest.mark.parametrize("last", [["attachment_" + "a" * 64], ["attachment_" + "0" * 16 + "f" * 48],
                                  [1700000000, "attachment_" + "a" * 64]])
def test_a_cursor_of_an_older_version_is_cursor_expired(tmp_path, monkeypatch, last):
    from wechat_bridge.search.cursor import encode_live_cursor
    _, repository = tied_case(tmp_path, monkeypatch)
    token = encode_live_cursor(repository._key, binding("attachments", ATTACHMENTS, 50), last)
    assert code(lambda: repository.list_attachments(limit=50, cursor=token)).code == "cursor_expired"
    token = encode_live_cursor(repository._key, binding("missing_attachments", {"conversation_id": None, "kind": None}, 50), last)
    assert code(lambda: repository.list_missing_attachments(limit=50, cursor=token)).code == "cursor_expired"


@pytest.mark.parametrize("last", [[1700000000], ["x", "attachment_g"], [1.5, "attachment_g"], [True, "attachment_g"],
                                  [1700000000, 5]])
def test_a_cursor_of_another_shape_is_invalid_cursor(tmp_path, monkeypatch, last):
    from wechat_bridge.search.cursor import encode_live_cursor
    _, repository = tied_case(tmp_path, monkeypatch)
    token = encode_live_cursor(repository._key, binding("attachments", ATTACHMENTS, 50), last)
    assert code(lambda: repository.list_attachments(limit=50, cursor=token)).code == "invalid_cursor"


def opened_tables(monkeypatch):
    """Record (relative path, table) of every attachment-key read that list_attachments opens."""
    from wechat_bridge.adapters.wechat_4_1 import Wechat41Adapter
    real, opened = Wechat41Adapter.message_keys, []

    def counted(self, schema, table, **arguments):
        opened.append((schema.relative_path, table))
        return real(self, schema, table, **arguments)
    monkeypatch.setattr(Wechat41Adapter, "message_keys", counted)
    return opened


def test_a_deep_page_opens_only_the_tables_that_can_reach_it(tmp_path, monkeypatch):
    from wechat_bridge.search.live import LiveRepository
    cfg, repository = tied_case(tmp_path, monkeypatch)
    complete = repository.list_attachments(limit=200)["items"]
    opened = opened_tables(monkeypatch)
    cold = LiveRepository(cfg, adapter_factory=factory)
    cold.list_attachments(limit=1)
    assert ("message/message_1.db", TABLE) in opened  # a first page with nothing kept opens every table
    opened.clear()
    first = repository.list_attachments(limit=1)
    rest, _ = follow(repository, first, limit=1)
    assert without_times(first["items"] + rest) == without_times(complete)
    # The second shard's room table holds no attachment, so no later page opens it again.
    assert set(opened) == {("message/message_0.db", TABLE), ("message/message_0.db", DIRECT_TABLE)}


def test_a_write_to_a_shard_between_pages_drops_its_kept_heads(tmp_path, monkeypatch):
    cfg, repository = tied_case(tmp_path, monkeypatch)
    first = repository.list_attachments(limit=1)
    # An older image arrives in a table whose head is kept, below the first page.
    write(cfg, "message/message_0.db", f"INSERT INTO {DIRECT_TABLE}({COLUMNS}) VALUES(6,2006,3,1,1700000450,'<msg><img /></msg>',0)")
    complete = repository.list_attachments(limit=200)["items"]
    rest, _ = follow(repository, first, limit=1)
    assert without_times(first["items"] + rest) == without_times(complete)


def test_a_kept_head_that_a_row_overtakes_unseen_is_source_changed_once(tmp_path, monkeypatch):
    from wechat_bridge.search import live
    cfg, repository = tied_case(tmp_path, monkeypatch)
    monkeypatch.setattr(live, "file_signature", lambda adapter, relatives: "unchanged")
    first = repository.list_attachments(limit=1)
    assert message_time(repository, first["items"][0]["message_id"]) == "2023-11-14T22:21:40+00:00"
    # Written under an unchanged signature, between the direct table's kept head (1700000400) and the page.
    write(cfg, "message/message_0.db", f"INSERT INTO {DIRECT_TABLE}({COLUMNS}) VALUES(6,2006,3,1,1700000450,'<msg><img /></msg>',0)")
    assert code(lambda: repository.list_attachments(limit=1, cursor=first["next_cursor"])).code == "source_changed"
    complete = repository.list_attachments(limit=200)["items"]
    rest, _ = follow(repository, first, limit=1)
    assert without_times(first["items"] + rest) == without_times(complete)


@pytest.mark.parametrize("tool", ["list_attachments", "list_missing_attachments"])
def test_a_first_page_cut_by_the_hard_deadline_goes_on_in_the_next_call(tmp_path, monkeypatch, tool):
    from wechat_bridge.adapters.wechat_4_1 import Wechat41Adapter
    from wechat_bridge.search.live import LiveRepository
    cfg, repository = tied_case(tmp_path, monkeypatch)
    expected = getattr(repository, tool)(limit=50)
    cold = LiveRepository(cfg, adapter_factory=factory)
    real, opens = Wechat41Adapter.message_keys, [0]

    def two_opens_per_call(self, schema, table, **arguments):
        opens[0] += 1
        if opens[0] > 2:  # the call's budget ends during its third table open
            raise BridgeError("call_timeout")
        return real(self, schema, table, **arguments)
    monkeypatch.setattr(Wechat41Adapter, "message_keys", two_opens_per_call)
    outcomes = []
    for _ in range(6):
        opens[0] = 0
        try:
            result = getattr(cold, tool)(limit=50)
            break
        except BridgeError as error:
            outcomes.append(error.code)
    else:
        raise AssertionError(outcomes)
    # Each cut call kept its opens and asked for the same call again; the last one finished the page.
    assert outcomes and set(outcomes) == {"index_building"}
    assert without_times(result["items"]) == without_times(expected["items"])
    assert result["next_cursor"] == expected["next_cursor"]
