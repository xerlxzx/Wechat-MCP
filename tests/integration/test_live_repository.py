"""Live reads: search over WeChat's text index, partial pages, retries, one rebuild before *_not_found, cursor content."""
import base64
import json
import re

import pytest

from tests.support.encrypted import Engine
from tests.support.golden import DIRECT_TABLE, golden_case
from tests.support.live import TEXT_INDEX, add_text_index, sync_text_index
from tests.support.schemas import TABLE
from wechat_bridge.adapters.wechat_4_1 import open_adapter
from wechat_bridge.core.errors import BridgeError

COLUMNS = "local_id,server_id,local_type,real_sender_id,create_time,message_content,WCDB_CT_message_content"
OPAQUE = re.compile(r"(contact|conversation|message|attachment)_[0-9a-f]{64}")


def factory(cfg):
    return open_adapter(cfg, build="270102")


def live_case(tmp_path, monkeypatch, *, index=True):
    from wechat_bridge.search.live import LiveRepository
    cfg = golden_case(tmp_path, monkeypatch)
    if index:
        add_text_index(cfg)
    return cfg, LiveRepository(cfg, adapter_factory=factory)


def write(cfg, relative, sql):
    with Engine(cfg.account_root / "db_storage" / relative) as writer:
        writer.run(sql)


def conversation(repository, kind):
    return next(c for c in repository.list_conversations()["items"] if c["kind"] == kind)["conversation_id"]


def pages(call, *args, **arguments):
    """(items, results) of every page of a paged call, following next_cursor."""
    items, results, cursor = [], [], None
    while True:
        result = call(*args, **arguments, cursor=cursor)
        items += result["items"]
        results.append(result)
        cursor = result["next_cursor"]
        if cursor is None:
            return items, results


def without_times(value):
    """value without observed_at, which differs between two reads of the same row."""
    if isinstance(value, dict):
        return {k: without_times(v) for k, v in value.items() if k != "observed_at"}
    if isinstance(value, list):
        return [without_times(v) for v in value]
    return value


def code(call):
    with pytest.raises(BridgeError) as caught:
        call()
    return caught.value


def test_search_ranks_by_position_length_then_newest_and_pages_without_repeats(tmp_path, monkeypatch):
    _, repository = live_case(tmp_path, monkeypatch)
    items, results = pages(repository.search_messages, "line", limit=1)
    assert [i["excerpt"] for i in items] == ["Second shard line", "First golden line"]
    assert len(results) == 2 and all(r["source"] == "live" and r["scan_incomplete"] is False for r in results)
    assert all("text" not in i for i in items)
    direct = conversation(repository, "direct")
    assert repository.search_messages("line", conversation_id=direct)["items"] == []
    assert [i["excerpt"] for i in repository.search_messages("SAME", conversation_id=direct)["items"]] == ["Same second"]


def test_search_confirms_each_candidate_on_the_decoded_text(tmp_path, monkeypatch):
    cfg, repository = live_case(tmp_path, monkeypatch)
    write(cfg, TEXT_INDEX, "UPDATE message_fts_v4_0_content SET c0='ghost words'; UPDATE message_fts_v4_1_content SET c0='ghost words'")
    assert repository.search_messages("ghost")["items"] == []


def test_new_messages_are_seen_on_the_next_call(tmp_path, monkeypatch):
    cfg, repository = live_case(tmp_path, monkeypatch)
    direct = conversation(repository, "direct")
    assert len(repository.get_messages(direct)["items"]) == 2
    write(cfg, "message/message_0.db", f"INSERT INTO {DIRECT_TABLE}({COLUMNS}) VALUES(3,2003,1,1,1700000900,'Fresh arrival',0)")
    sync_text_index(cfg)
    newest = repository.get_messages(direct)["items"][-1]
    assert newest["text"] == "Fresh arrival"
    assert repository.search_messages("fresh")["items"][0]["message_id"] == newest["message_id"]
    assert repository.get_context(newest["message_id"], before=1, after=0)["message"]["message_id"] == newest["message_id"]


def test_missing_text_index_falls_back_to_a_message_scan_with_a_diagnostic(tmp_path, monkeypatch):
    _, repository = live_case(tmp_path, monkeypatch, index=False)
    result = repository.search_messages("line")
    assert [i["excerpt"] for i in result["items"]] == ["Second shard line", "First golden line"]  # newest first
    assert (result["search_source"], result["text_index_status"], result["diagnostic_codes"]) == (
        "message_scan", "not_present", ["text_index_unavailable"])
    assert repository.source_status()["text_index_status"] == "not_present"
    # Timelines do not need the index.
    assert repository.get_messages(conversation(repository, "direct"))["items"]


def test_system_notice_search_scans_newest_first(tmp_path, monkeypatch):
    cfg, repository = live_case(tmp_path, monkeypatch)
    write(cfg, "message/message_0.db", f"INSERT INTO {TABLE}({COLUMNS}) VALUES"
          "(8,1008,10000,NULL,1700000600,'fictional-alice joined the group',0),"
          "(9,1009,10000,NULL,1700000700,'fictional-bob joined the group',0),"
          "(10,1010,10000,NULL,1700000800,'the group was renamed',0)")
    items, _ = pages(repository.search_messages, "joined", type="system", limit=1)
    assert [i["excerpt"] for i in items] == ["fictional-bob joined the group", "fictional-alice joined the group"]
    assert {i["type"] for i in items} == {"system"}


def system_case(tmp_path, monkeypatch):
    """A live case with a member-prefixed notice and two pats (subtype in the high bits and without)."""
    from tests.support.samples import pat
    cfg, repository = live_case(tmp_path, monkeypatch)
    pat_types = ((62 << 32) | 49, 49)
    rows = ",".join(f"({8 + i},{1008 + i},{t},2,{1700000600 + 100 * i},x'{('fictional-bob:' + chr(10) + pat()).encode().hex()}',0)"
                    for i, t in enumerate(pat_types))
    write(cfg, "message/message_0.db", f"INSERT INTO {TABLE}({COLUMNS}) VALUES {rows},"
          "(10,1010,10000,NULL,1700000800,'fictional-alice:\nfictional-alice patted the group notice board',0)")
    return repository


def test_system_and_pat_types_are_separate_and_exclude_other_messages(tmp_path, monkeypatch):
    repository = system_case(tmp_path, monkeypatch)
    group = conversation(repository, "group")
    notices, _ = pages(repository.get_messages, group, type="system", limit=1)
    assert [(i["source_type"], i["type"], i["text"], i["sender_id"]) for i in notices] == [
        ("10000", "system", "fictional-alice patted the group notice board", None)]
    # Plain notice text can hold member-chosen values: the result says so. Other results never carry the key.
    assert [i.get("member_text") for i in notices] == [True]
    every = repository.get_messages(group, limit=100)["items"]
    assert all("member_text" not in i for i in every if i["type"] != "system") and len(every) > len(notices)
    pats, _ = pages(repository.get_messages, group, type="pat", limit=1)
    assert [(i["source_type"], i["type"], i["text"]) for i in pats] == [
        (str((62 << 32) | 49), "pat", '"Alice" patted "Bob"'), ("49", "pat", '"Alice" patted "Bob"')]
    assert all(i["sender_id"] is not None for i in pats)
    assert [i["source_type"] for i in pages(repository.search_messages, "patted", type="system", limit=2)[0]] == ["10000"]
    assert [i["source_type"] for i in pages(repository.search_messages, "patted", type="pat", limit=1)[0]] == [
        "49", str((62 << 32) | 49)]
    for other in ("file", "reply"):
        assert all(i["type"] == other for i in repository.get_messages(group, type=other)["items"])
    assert "wxid_" not in json.dumps(notices + pats)


def test_system_and_pat_prefilters_keep_only_their_rows():
    import sqlite3
    from wechat_bridge.adapters.wechat_4_1 import RAW_TYPE_SQL
    db = sqlite3.connect(":memory:")
    db.execute("CREATE TABLE t(local_type INTEGER)")
    db.executemany("INSERT INTO t VALUES (?)", [(v,) for v in (1, 3, 10000, 49, (62 << 32) | 49, (6 << 32) | 49,
                                                               (57 << 32) | 49, (63 << 32) | 49, 10002)])

    def kept(kind):
        return [r[0] for r in db.execute(f"SELECT local_type FROM t WHERE {RAW_TYPE_SQL[kind]} ORDER BY rowid")]
    try:
        assert kept("system") == [10000]
        assert kept("pat") == [49, (62 << 32) | 49]
    finally:
        db.close()  # an unclosed connection warns later, in whichever test runs the collector


def soft_deadline_case(tmp_path, monkeypatch):
    """A live case with extra search candidates, one of them stale in the text index."""
    cfg, repository = live_case(tmp_path, monkeypatch)
    write(cfg, "message/message_0.db", f"INSERT INTO {DIRECT_TABLE}({COLUMNS}) VALUES"
          "(3,2003,1,1,1700001000,'alpha one',0),(4,2004,1,1,1700001100,'alpha two',0),"
          "(5,2005,1,1,1700001200,'alpha three',0),(6,2006,1,1,1700001300,'alpha four',0)")
    sync_text_index(cfg)
    write(cfg, "message/message_0.db", f"UPDATE {DIRECT_TABLE} SET message_content='beta four' WHERE local_id=6")
    return repository


@pytest.mark.parametrize("scanner", ["timeline", "search", "attachments", "missing"])
def test_each_scanner_returns_partial_pages_near_the_deadline_without_loss_or_repeats(tmp_path, monkeypatch, scanner):
    from wechat_bridge.search import live
    repository = soft_deadline_case(tmp_path, monkeypatch)
    room = conversation(repository, "group")
    call = {
        # 'unsupported' has no SQL filter, so rows are dropped after decoding.
        "timeline": lambda: pages(repository.get_messages, room, type="unsupported", limit=1),
        # The stale candidate is dropped on its decoded text.
        "search": lambda: pages(repository.search_messages, "alpha", limit=2),
        "attachments": lambda: pages(repository.list_attachments, limit=2),
        "missing": lambda: pages(repository.list_missing_attachments, limit=1),
    }[scanner]
    complete, _ = call()
    assert complete
    monkeypatch.setattr(live, "DECODE_BATCH", 1)
    monkeypatch.setattr(live.budget, "soft_expired", lambda: True)
    items, results = call()
    assert any(r["scan_incomplete"] for r in results)
    assert without_times(items) == without_times(complete)
    if scanner == "search":
        # Same position; shorter text first; then newest first.
        assert [i["excerpt"] for i in items] == ["alpha two", "alpha one", "alpha three"]


def test_missing_attachments_are_newest_first_with_where_to_find_them(tmp_path, monkeypatch):
    _, repository = live_case(tmp_path, monkeypatch)
    items, _ = pages(repository.list_missing_attachments, limit=1)
    assert items
    times = [i["message"]["utc_timestamp"] for i in items]
    assert times == sorted(times, reverse=True)
    assert all(i["attachment"]["availability"] == "not_local" and i["conversation"]["conversation_id"] for i in items)


def test_cursors_hold_only_sort_values_and_opaque_ids(tmp_path, monkeypatch):
    _, repository = live_case(tmp_path, monkeypatch)
    room = conversation(repository, "group")
    results = []
    for call, args in ((repository.list_contacts, ()), (repository.list_conversations, ()), (repository.get_group, (room,)),
                       (repository.get_messages, (room,)), (repository.search_messages, ("line",)),
                       (repository.list_attachments, ()), (repository.list_missing_attachments, ())):
        results += pages(call, *args, limit=1)[1]
    tokens = [r["next_cursor"] for r in results if r["next_cursor"]]
    assert len(tokens) > 10
    for token in tokens:
        data = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))[:-32]
        payload = json.loads(data)
        assert set(payload) == {"v", "b", "last"} and payload["v"] == 2 and re.fullmatch(r"[0-9a-f]{64}", payload["b"])
        for value in payload["last"]:
            assert type(value) is int or OPAQUE.fullmatch(value) or re.fullmatch(r"[0-9a-f]{32}", value) or value == "", value
        assert "Msg_" not in data.decode() and not re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-", data.decode())


def test_unknown_ids_rebuild_once_then_fail(tmp_path, monkeypatch):
    from wechat_bridge.search import live
    cfg, repository = live_case(tmp_path, monkeypatch)
    room = conversation(repository, "group")
    first = repository.get_messages(room, limit=1)["items"][0]["message_id"]
    repository.get_context(first)
    repository.list_attachments()
    # Rows written within the same stat signature are found through the one forced rebuild.
    monkeypatch.setattr(live, "file_signature", lambda adapter, relatives: "unchanged")
    write(cfg, "message/message_0.db", f"INSERT INTO {TABLE}({COLUMNS}) VALUES(8,1008,3,1,1700000600,'fictional-alice:\n<msg><img /></msg>',0)")
    write(cfg, "message/message_resource.db",
          "INSERT INTO MessageResourceInfo(message_id,chat_id,message_local_id,message_svr_id,message_local_type,message_create_time,packed_info)"
          " VALUES(80,1,8,1008,3,1700000600,NULL); INSERT INTO MessageResourceDetail(resource_id,message_id,type,size,status,packed_info)"
          " VALUES(801,80,131073,5,0,NULL)")
    newest = repository.get_messages(room)["items"][-1]
    assert repository.get_context(newest["message_id"], before=0, after=0)["message"]["message_id"] == newest["message_id"]
    attachment = repository.list_attachments(newest["message_id"])["items"][0]["attachment_id"]
    assert repository.attachment_ref(attachment).message_id == newest["message_id"]
    assert code(lambda: repository.get_context("message_" + "0" * 64)).code == "message_not_found"
    assert code(lambda: repository.attachment_ref("attachment_" + "0" * 64)).code == "attachment_not_found"


def test_oversized_same_time_group_is_timeline_tie_limit(tmp_path, monkeypatch):
    from wechat_bridge.search import live
    _, repository = live_case(tmp_path, monkeypatch)
    monkeypatch.setattr(live, "MAX_TIE_GROUP", 1)
    assert code(lambda: repository.get_messages(conversation(repository, "direct"))).code == "timeline_tie_limit"


def test_old_archive_cursor_is_cursor_expired_and_foreign_token_is_invalid(tmp_path, monkeypatch):
    from wechat_bridge.adapters.identity import load_identity_key
    from tests.support.cursors import v1_cursor
    from wechat_bridge.search.cursor import binding
    cfg, repository = live_case(tmp_path, monkeypatch)
    old = v1_cursor(load_identity_key(cfg), 3, binding("contacts", {"query": ""}, 1), ["contact_" + "0" * 64])
    assert code(lambda: repository.list_contacts(limit=1, cursor=old)).code == "cursor_expired"
    token = repository.list_contacts(limit=1)["next_cursor"]
    assert code(lambda: repository.list_contacts(limit=2, cursor=token)).code == "invalid_cursor"


def test_index_progress_survives_a_call_timeout(tmp_path, monkeypatch):
    from wechat_bridge.search import live
    _, repository = live_case(tmp_path, monkeypatch)
    room = conversation(repository, "group")
    newest = repository.get_messages(room)["items"][-1]["message_id"]
    real, calls = live.budget.check, []

    def check():
        calls.append(1)
        if len(calls) == 2:
            raise BridgeError("call_timeout")
        real()
    monkeypatch.setattr(live.budget, "check", check)
    assert code(lambda: repository.get_context(newest)).code == "index_building"
    pending = repository._caches["rebuild:ids:message/message_0.db"]  # the newest room message is in shard 0, with 9 rows
    assert 0 < len(pending.local_of) < 9
    assert repository.get_context(newest, before=0, after=0)["message"]["message_id"] == newest
    # A miss completes the interrupted build; the forced rebuild that follows in the same call is skipped.
    assert code(lambda: repository.get_context("message_" + "0" * 64)).code == "message_not_found"
    rows = repository._caches["ids:message/message_0.db"]
    assert rows is pending and "rebuild:ids:message/message_0.db" not in repository._caches
    assert len(rows.ids) == len(rows.local_of) == len(set(zip(rows.table_of, rows.local_of))) == 9


def test_message_payload_returns_the_decoded_xml_without_the_sender_prefix(tmp_path, monkeypatch):
    _, repository = live_case(tmp_path, monkeypatch)
    golden = __import__("tests.support.golden", fromlist=["frozen"]).frozen()
    payloads = {}
    for attachment_id in golden["attachments"]:
        ref, payload = repository.message_payload(attachment_id)
        assert ref.attachment_id == attachment_id
        payloads[ref.kind] = payload
    assert payloads["image"] == b"<msg><img /></msg>"
    assert payloads["file"].startswith(b"<msg><appmsg><type>6</type>")
    assert code(lambda: repository.message_payload("attachment_" + "0" * 64)).code == "attachment_not_found"


def budget_per_call(monkeypatch, checks):
    """Let each call pass `checks` budget checks, then raise call_timeout; returns call(fn) that runs one call."""
    from wechat_bridge.search import live
    real, used = live.budget.check, [0]

    def check():
        used[0] += 1
        if used[0] > checks:
            raise BridgeError("call_timeout")
        real()
    monkeypatch.setattr(live.budget, "check", check)

    def call(fn):
        used[0] = 0
        return fn()
    return call


def until_done(call, fn, attempts=12):
    """Repeat one call that ends with index_building until it returns or raises another code; fails after `attempts` calls."""
    for _ in range(attempts):
        try:
            return call(fn), None
        except BridgeError as error:
            if error.code != "index_building":
                return None, error
    raise AssertionError("the call never finished")


def test_a_miss_resumes_the_forced_rebuild_while_the_warm_index_keeps_serving(tmp_path, monkeypatch):
    from wechat_bridge.search import live
    cfg, repository = live_case(tmp_path, monkeypatch)
    monkeypatch.setattr(live, "file_signature", lambda adapter, relatives: "unchanged")
    room = conversation(repository, "group")
    known = repository.get_messages(room, limit=1)["items"][0]["message_id"]
    repository.get_context(known)  # warm ID index for every shard
    call = budget_per_call(monkeypatch, 2)  # two tables per call: no single call can rebuild all three
    seen_pending = False
    for _ in range(12):
        try:
            call(lambda: repository.get_context("message_" + "0" * 64))
        except BridgeError as error:
            if error.code == "message_not_found":
                break
            assert error.code == "index_building"
        if any(k.startswith("rebuild:ids:") for k in repository._caches):
            seen_pending = True
            # The warm index still answers a known ID while the rebuild is unfinished.
            assert call(lambda: repository.get_context(known, before=0, after=0))["message"]["message_id"] == known
    else:
        raise AssertionError("message_not_found never came")
    assert seen_pending and "ids" not in repository._rounds


def test_attachment_index_progress_survives_call_timeouts_across_shards(tmp_path, monkeypatch):
    from wechat_bridge.search.live import LiveRepository
    from tests.support.golden import TABLE_SQL
    cfg, repository = live_case(tmp_path, monkeypatch)
    # A second shard with two tables and an image of its own (local_id 9 is free in the resource map).
    write(cfg, "message/message_1.db", ";".join((
        f"INSERT INTO {TABLE}({COLUMNS}) VALUES(9,3009,3,1,1700000900,'fictional-alice:\n<msg><img /></msg>',0)",
        TABLE_SQL.format(DIRECT_TABLE),
        f"INSERT INTO {DIRECT_TABLE}({COLUMNS}) VALUES(1,4001,3,1,1700000950,'<msg><img /></msg>',0)")))
    write(cfg, "message/message_resource.db",
          "INSERT INTO MessageResourceInfo(message_id,chat_id,message_local_id,message_svr_id,message_local_type,message_create_time,packed_info)"
          " VALUES(90,1,9,3009,3,1700000900,NULL); INSERT INTO MessageResourceDetail(resource_id,message_id,type,size,status,packed_info)"
          " VALUES(901,90,131073,5,0,NULL)")
    expected, _ = pages(repository.list_attachments, limit=50)
    assert len(expected) > 2
    from wechat_bridge.search import live
    real = live.stable_id

    def timeout_in_second_shard(kind, components, key):
        # Shard 0 holds only text in its direct table, so this is the image in shard 1.
        if kind == "attachment" and components[2:4] == (DIRECT_TABLE, "1"):
            raise BridgeError("call_timeout")
        return real(kind, components, key)
    real_ids = live.StableIds

    class TimeoutIds(real_ids):  # the index build derives the same IDs through StableIds
        def __init__(self, kind, leading, trailing, key):
            super().__init__(kind, leading, trailing, key)
            self.named = kind, leading

        def __call__(self, *rest):
            if self.named[0] == "attachment" and (*self.named[1], *rest)[2:4] == (DIRECT_TABLE, "1"):
                raise BridgeError("call_timeout")
            return super().__call__(*rest)
    cold = LiveRepository(cfg, adapter_factory=factory)
    monkeypatch.setattr(live, "stable_id", timeout_in_second_shard)
    monkeypatch.setattr(live, "StableIds", TimeoutIds)
    assert code(lambda: cold.list_attachments(limit=50)).code == "index_building"
    first = cold._caches["attachments:message/message_0.db"]
    pending = cold._caches["rebuild:attachments:message/message_1.db"]
    read = len(pending.local_of)
    assert read == 1 and len(pending.ids) == 3  # row 9: two markers and one resource ID
    monkeypatch.setattr(live, "stable_id", real)
    monkeypatch.setattr(live, "StableIds", real_ids)
    result = cold.list_attachments(limit=50)
    assert without_times(result["items"]) == without_times(expected) and result["next_cursor"] is None
    # The second call went on with the same rows: shard 0 was not built again, shard 1 read only what was left.
    assert cold._caches["attachments:message/message_0.db"] is first
    assert cold._caches["attachments:message/message_1.db"] is pending and len(pending.local_of) == read + 1
    call = budget_per_call(monkeypatch, 3)
    other = LiveRepository(cfg, adapter_factory=factory)
    for item in expected:
        ref, error = until_done(call, lambda: other.attachment_ref(item["attachment_id"]))
        assert error is None and ref.attachment_id == item["attachment_id"]


def test_a_call_that_built_the_attachment_index_past_the_soft_deadline_leaves_the_page_to_the_next(tmp_path, monkeypatch):
    from wechat_bridge.search import live
    _, repository = live_case(tmp_path, monkeypatch)
    expected, _ = pages(repository.list_attachments, limit=50)
    _, cold = live_case(tmp_path / "cold", monkeypatch)
    late = []
    real = cold._attachment_index

    def slow_index(*args, **kwargs):
        found = real(*args, **kwargs)
        late.append(True)  # the build used up the soft budget of this call
        return found
    cold._attachment_index = slow_index
    monkeypatch.setattr(live.budget, "soft_expired", lambda: bool(late))
    decoded = []
    real_refs = cold._refs_at
    cold._refs_at = lambda *args: decoded.append(True) or real_refs(*args)
    assert code(lambda: cold.list_attachments(limit=50)).code == "index_building"
    assert not decoded and "attachments:message/message_0.db" in cold._caches
    # The next call has the index, so it decodes a page even past the soft deadline.
    result = cold.list_attachments(limit=50)
    assert decoded and result["items"]
    late.clear()
    items, _ = pages(cold.list_attachments, limit=50)
    assert without_times(items) == without_times(expected)


def test_attachments_of_a_table_mapped_later_are_listed_without_a_rebuild(tmp_path, monkeypatch):
    from tests.support.schemas import TABLE as ROOM_TABLE
    _, repository = live_case(tmp_path, monkeypatch)
    expected, _ = pages(repository.list_attachments, limit=50)
    _, cold = live_case(tmp_path / "cold", monkeypatch)
    real = cold._people

    def without_room(adapter):
        contacts, people = real(adapter)
        return contacts, people | {"tables": {t: u for t, u in people["tables"].items() if t != ROOM_TABLE}}
    cold._people = without_room
    assert cold.list_attachments(limit=50)["items"] == []
    rows = cold._caches["attachments:message/message_0.db"]
    assert rows.unmapped == {ROOM_TABLE}
    cold._people = real
    items, _ = pages(cold.list_attachments, limit=50)
    assert without_times(items) == without_times(expected)
    assert cold._caches["attachments:message/message_0.db"] is rows and not rows.unmapped


def test_attachment_miss_resumes_the_forced_rebuild_and_finds_rows_written_unseen(tmp_path, monkeypatch):
    from wechat_bridge.search import live
    cfg, repository = live_case(tmp_path, monkeypatch)
    monkeypatch.setattr(live, "file_signature", lambda adapter, relatives: "unchanged")
    room = conversation(repository, "group")
    known = repository.list_attachments()["items"][0]["attachment_id"]
    write(cfg, "message/message_0.db", f"INSERT INTO {TABLE}({COLUMNS}) VALUES(8,1008,3,1,1700000600,'fictional-alice:\n<msg><img /></msg>',0)")
    write(cfg, "message/message_resource.db",
          "INSERT INTO MessageResourceInfo(message_id,chat_id,message_local_id,message_svr_id,message_local_type,message_create_time,packed_info)"
          " VALUES(80,1,8,1008,3,1700000600,NULL); INSERT INTO MessageResourceDetail(resource_id,message_id,type,size,status,packed_info)"
          " VALUES(801,80,131073,5,0,NULL)")
    newest = repository.get_messages(room)["items"][-1]["message_id"]
    fresh = repository.list_attachments(newest)["items"][0]["attachment_id"]
    call = budget_per_call(monkeypatch, 2)
    seen_pending = False
    for _ in range(12):
        try:
            ref = call(lambda: repository.attachment_ref(fresh))
            break
        except BridgeError as error:
            assert error.code == "index_building"
        if any(k.startswith("rebuild:attachments:") for k in repository._caches):
            seen_pending = True
            assert call(lambda: repository.attachment_ref(known)).attachment_id == known
    else:
        raise AssertionError("the attachment was never found")
    assert ref.message_id == newest and seen_pending
    # The round goes on where it stopped, so a miss still ends with attachment_not_found.
    _, error = until_done(call, lambda: repository.attachment_ref("attachment_" + "0" * 64))
    assert error.code == "attachment_not_found" and "attachments" not in repository._rounds


def test_a_new_resource_row_adds_its_attachment_without_rebuilding_the_shard(tmp_path, monkeypatch):
    cfg, repository = live_case(tmp_path, monkeypatch)
    before, _ = pages(repository.list_attachments, limit=50)
    rows = repository._caches["attachments:message/message_0.db"]
    # Message 5 is an image with no resource row yet.
    write(cfg, "message/message_resource.db",
          "INSERT INTO MessageResourceInfo(message_id,chat_id,message_local_id,message_svr_id,message_local_type,message_create_time,packed_info)"
          " VALUES(50,1,5,1005,3,1700000300,NULL); INSERT INTO MessageResourceDetail(resource_id,message_id,type,size,status,packed_info)"
          " VALUES(501,50,131073,5,0,NULL)")
    after, _ = pages(repository.list_attachments, limit=50)
    assert repository._caches["attachments:message/message_0.db"] is rows and rows.extra
    added = {i["attachment_id"] for i in after} - {i["attachment_id"] for i in before}
    assert len(added) == 1
    assert repository.attachment_ref(added.pop()).message_id in {i["message_id"] for i in after}


def test_id_index_lookups_match_a_plain_dict_through_bulk_and_small_additions():
    import random
    from wechat_bridge.search.live import IdIndex
    rng, index, expected = random.Random(7), IdIndex(), {}
    for value in range(20000):  # one bulk build, sorted once on the first read
        key = rng.getrandbits(8) if value % 3 == 0 else rng.getrandbits(64)
        index.add(key, value); expected.setdefault(key, []).append(value)
    for value in range(20000, 20100):  # a small update stays in the unsorted tail
        key = rng.choice(list(expected)[:50])
        index.add(key, value); expected[key].append(value)
    for key in list(expected)[:500] + [rng.getrandbits(64)]:
        assert sorted(index.get(key)) == sorted(expected.get(key, []))
    assert len(index) == 20100
    assert [k for k, _ in index.items_from(0)] == sorted(k for k, values in expected.items() for _ in values)


def test_a_call_waits_for_the_lock_only_within_its_budget(tmp_path, monkeypatch):
    import threading
    from wechat_bridge.core import budget
    cfg, _ = live_case(tmp_path, monkeypatch)
    entered, release = threading.Event(), threading.Event()

    def slow(config):
        entered.set()
        assert release.wait(10)
        return factory(config)
    from wechat_bridge.search.live import LiveRepository
    repository = LiveRepository(cfg, adapter_factory=slow)
    results = {}

    def first():
        with budget.call_budget(30):
            results["first"] = repository.list_contacts()
    holder = threading.Thread(target=first)
    holder.start()
    assert entered.wait(10)
    errors = []

    def second():
        with budget.call_budget(0.2):
            try:
                repository.list_contacts()
            except BridgeError as error:
                errors.append(error.code)
    waiter = threading.Thread(target=second)
    waiter.start()
    waiter.join(5)
    assert not waiter.is_alive() and errors == ["source_busy"]
    release.set()
    holder.join(10)
    assert results["first"]["items"]
    # Free again, and outside a budget the lock waits without a limit.
    assert repository.list_contacts()["items"]


def test_ranked_search_with_only_stale_candidates_still_pages_forward_near_the_deadline(tmp_path, monkeypatch):
    from wechat_bridge.search import live
    cfg, repository = live_case(tmp_path, monkeypatch)
    write(cfg, "message/message_0.db", f"INSERT INTO {DIRECT_TABLE}({COLUMNS}) VALUES"
          "(3,2003,1,1,1700001000,'gamma one',0),(4,2004,1,1,1700001100,'gamma two',0),(5,2005,1,1,1700001200,'gamma three',0)")
    sync_text_index(cfg)
    write(cfg, "message/message_0.db", f"UPDATE {DIRECT_TABLE} SET message_content='delta' WHERE local_id IN (3,4,5)")
    monkeypatch.setattr(live.budget, "soft_expired", lambda: True)
    items, results = pages(repository.search_messages, "gamma", limit=1)
    assert items == [] and len(results) == 2  # chunks of limit + 1 candidates
    assert all(r["scan_incomplete"] for r in results[:-1]) and results[-1]["next_cursor"] is None
