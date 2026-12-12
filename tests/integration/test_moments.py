"""Moments on the live layer: field whitelist, parse statuses, paging, unavailable states, budget and caps."""
import asyncio
import base64
import json

import pytest

from tests.integration.test_live_repository import live_case, pages
from tests.support import moments as fixture
from tests.support.moments import AUTHOR, BASE, FRIEND, SECRETS, add_moments
from wechat_bridge.core.errors import BridgeError
from tests.support.errors import tool_error, tool_error_text

ZERO = "0" * 64


def code(call):
    with pytest.raises(BridgeError) as caught:
        call()
    return caught.value.code


@pytest.fixture
def case(tmp_path, monkeypatch):
    cfg, repository = live_case(tmp_path, monkeypatch)
    add_moments(cfg)
    return cfg, repository


def by_text(items):
    return {item["text"]: item for item in items}


def contact(repository, display_name="Same name"):
    """The contact IDs of the two synthetic contacts that share one display name, in contact ID order."""
    return [c["contact_id"] for c in repository.list_contacts(display_name)["items"]]


def test_posts_keep_only_whitelisted_fields_and_no_secret_or_raw_username(case):
    cfg, repository = case
    posts = repository.list_moments()["items"]
    full = [repository.get_moment(item["moment_id"])["moment"] for item in posts]
    notes = repository.list_moment_notifications()["items"]
    output = json.dumps([posts, full, notes], ensure_ascii=False)
    for secret in SECRETS:
        assert secret not in output, secret
    assert "size_bytes" not in output and "time_sort" not in output and "totalSize" not in output
    main = by_text(full)["Morning walk 晨练 by the river"]
    assert main["media"] == [{"type_code": 2, "kind_inferred": "image", "width": 640, "height": 480},
                             {"type_code": 6, "kind_inferred": "video", "width": 640, "height": 480}]
    assert main["location"] == {"poi_name": "Invented Teahouse", "city": "Sample City"}
    assert main["link_title"] == "Invented link title" and main["utc_timestamp"] == "2027-01-15T08:08:20+00:00"
    assert main["content_trust"] == "untrusted_external" and main["source_read_flag"] == 1
    assert [(c["text"], c["deleted"]) for c in main["comments"]] == [("Looks great", False), (None, True), ("Thank you", False)]
    assert main["comments"][2]["reply_to_user_id"] == main["comments"][0]["user_id"]
    assert [like["display_name"] for like in main["likes"]] == ["Same name", "Stranger nick"]
    assert main["author_display_name"] == "Same name" and main["author_id"] in contact(repository)
    assert all(item["content_trust"] == "untrusted_external" for item in posts + notes)
    assert not [p for p in cfg.state_dir.rglob("*") if "sns" in p.name or "moment" in p.name]  # nothing written to disk


def test_bad_rows_become_status_records_without_text(case):
    _, repository = case
    items = repository.list_moments()["items"]
    statuses = sorted(item["parse_status"] for item in items)
    assert statuses == ["malformed", "malformed", "ok", "ok", "ok", "oversize", "summary_only"]
    codes = {c for item in items for c in item["diagnostic_codes"]}
    assert {"moment_content_oversize", "moment_xml_declaration_denied", "moment_malformed_xml",
            "moment_time_from_feed", "moment_body_missing"} <= codes
    oversize = next(i for i in items if i["parse_status"] == "oversize")
    # The two feed rows of this post disagree on the read flag, so it is unknown; the time comes from the feed.
    assert oversize["text"] is None and oversize["source_read_flag"] is None
    assert oversize["utc_timestamp"] == "2027-01-15T08:01:40+00:00"
    undated = by_text(items)["Post whose time comes from the feed"]
    assert undated["utc_timestamp"] == "2027-01-15T08:05:00+00:00" and undated["diagnostic_codes"] == ["moment_time_from_feed"]
    summary = by_text(items)["Only the feed summary"]
    assert summary["parse_status"] == "summary_only" and summary["source_read_flag"] == 1
    assert all(i["text"] is None for i in items if i["parse_status"] in ("oversize", "malformed"))


def test_posts_are_newest_first_and_a_post_without_any_time_is_last(case):
    cfg, repository = case
    fixture.write(cfg, "INSERT INTO SnsTimeLine VALUES(508,'fictional-bob',"
                       + fixture.quote(fixture.post(508, FRIEND, "No time at all", None, count=0, venue=False, created_tag=False))
                       + ",NULL)")
    items = repository.list_moments()["items"]
    times = [i["utc_timestamp"] for i in items]
    dated = [t for t in times if t is not None]
    assert times[:len(dated)] == sorted(dated, reverse=True) and set(times[len(dated):]) == {None}
    undated = [i for i in items if i["utc_timestamp"] is None]
    assert sorted(i["parse_status"] for i in undated) == ["malformed", "malformed", "partial"]
    assert next(i for i in undated if i["parse_status"] == "partial")["diagnostic_codes"] == ["moment_time_missing"]


def test_pages_follow_the_cursor_and_the_cursor_holds_no_source_names(case):
    _, repository = case
    everything = repository.list_moments()["items"]
    items, results = pages(repository.list_moments, limit=2)
    assert [i["moment_id"] for i in items] == [i["moment_id"] for i in everything] and len(results) == 4
    token = results[0]["next_cursor"]
    raw = base64.urlsafe_b64decode(token + "=" * (-len(token) % 4))[:-32]
    payload = json.loads(raw)
    assert set(payload) == {"v", "b", "last"} and payload["v"] == 2 and len(payload["last"]) == 2
    assert b"Sns" not in raw and b"rowid" not in raw and b"tid" not in raw
    assert code(lambda: repository.list_moments(limit=3, cursor=token)) == "invalid_cursor"
    assert code(lambda: repository.list_moments(query="walk", limit=2, cursor=token)) == "invalid_cursor"


def test_filters_by_author_text_and_time(case):
    _, repository = case
    alice, bob = None, None
    for item in repository.list_moments()["items"]:
        if item["text"] == "Morning walk 晨练 by the river":
            alice = item["author_id"]
        if item["text"] == "Second invented post":
            bob = item["author_id"]
    assert {i["text"] for i in repository.list_moments(author_id=alice)["items"]} == {"Morning walk 晨练 by the river"}
    assert len(repository.list_moments(author_id=bob)["items"]) == 6
    assert [i["text"] for i in repository.list_moments(query="晨练")["items"]] == ["Morning walk 晨练 by the river"]
    assert [i["text"] for i in repository.list_moments(query="MORNING WALK")["items"]] == ["Morning walk 晨练 by the river"]
    window = repository.list_moments(start="2027-01-15T08:08:00+00:00", end="2027-01-15T08:15:00+00:00")["items"]
    assert [i["text"] for i in window] == ["Second invented post", "Morning walk 晨练 by the river"]
    assert code(lambda: repository.list_moments(start="2027-01-15T09:00:00+00:00", end="2027-01-15T08:00:00+00:00")) == "invalid_time_range"
    assert code(lambda: repository.list_moments(start="2027-01-15T09:00:00")) == "invalid_time_range"
    assert code(lambda: repository.list_moments(author_id="conversation_" + ZERO)) == "invalid_id"
    assert code(lambda: repository.list_moments(limit=201)) == "invalid_limit"
    assert code(lambda: repository.list_moments(query="x" * 257)) == "invalid_query"


def test_list_trims_likes_and_comments_and_get_moment_returns_them_all(case):
    cfg, repository = case
    many = "".join(fixture.comment(FRIEND, "Bob nick", f"note {i}", BASE + i) for i in range(12))
    likes = "".join(fixture.like(FRIEND, "Bob nick", BASE + i) for i in range(15))
    fixture.write(cfg, "INSERT INTO SnsTimeLine VALUES(509,'fictional-alice',"
                       + fixture.quote(fixture.post(509, AUTHOR, "Busy post", BASE + 5000, comments=many, likes=likes)) + ",NULL)")
    listed = by_text(repository.list_moments()["items"])["Busy post"]
    assert [c["text"] for c in listed["comments"]] == [f"note {i}" for i in range(7, 12)]
    assert len(listed["likes"]) == 10 and listed["likes_truncated"] and listed["comments_truncated"]
    assert listed["comment_count"] == 12 and listed["like_count"] == 15
    full = repository.get_moment(listed["moment_id"])["moment"]
    assert len(full["comments"]) == 12 and len(full["likes"]) == 15 and not full["comments_truncated"]


def test_get_moment_codes(case):
    _, repository = case
    assert code(lambda: repository.get_moment("moment_" + ZERO)) == "moment_not_found"
    assert code(lambda: repository.get_moment("message_" + ZERO)) == "invalid_id"
    assert code(lambda: repository.get_moment("moment_" + "A" * 64)) == "invalid_id"


def test_notifications_infer_kinds_drop_deleted_text_and_filter(case):
    _, repository = case
    items = repository.list_moment_notifications()["items"]
    assert [i["type_code"] for i in items] == [9, 2, 2, 1]
    assert [i["kind_inferred"] for i in items] == ["unknown", "comment", "comment", "like"]
    assert [i["deleted"] for i in items] == [False, True, False, False]
    assert items[1]["text"] is None and items[2]["text"] == "Looks great" and items[2]["involves_me"] is True
    assert items[2]["source_unread_flag"] == 1 and items[2]["from_display_name"] == "Same name"
    assert items[1]["from_display_name"] == "Stranger nick" and items[1]["from_id"].startswith("contact_")
    post = items[0]["moment_id"]
    assert by_text(repository.list_moments()["items"])["Morning walk 晨练 by the river"]["moment_id"] == post
    assert len(repository.list_moment_notifications(moment_id=post)["items"]) == 4
    assert repository.list_moment_notifications(moment_id="moment_" + ZERO)["items"] == []
    late = repository.list_moment_notifications(start="2027-01-15T08:10:00+00:00")["items"]
    assert [i["type_code"] for i in late] == [9, 2, 2]
    paged, _ = pages(repository.list_moment_notifications, limit=1)
    assert [i["notification_id"] for i in paged] == [i["notification_id"] for i in items]


def test_a_new_post_appears_on_the_next_call(case):
    cfg, repository = case
    first = repository.list_moments()["items"]
    fixture.write(cfg, "INSERT INTO SnsTimeLine VALUES(510,'fictional-alice',"
                       + fixture.quote(fixture.post(510, AUTHOR, "Fresh post", BASE + 9000, count=0)) + ",NULL)")
    second = repository.list_moments()["items"]
    assert len(second) == len(first) + 1 and second[0]["text"] == "Fresh post"


def test_a_build_cut_by_the_soft_deadline_resumes_and_reports_scan_incomplete(case, monkeypatch):
    from wechat_bridge.core import budget
    _, repository = case
    expected = repository.list_moments()["items"]
    repository._caches.clear()
    monkeypatch.setattr(budget, "soft_expired", lambda: True)  # every call reads one page of the build only
    results, cursor = [], None
    for _ in range(20):
        result = repository.list_moments(limit=200, cursor=cursor)
        results.append(result)
        if not result["scan_incomplete"]:
            break
        assert result["items"] == [] and result["next_cursor"]
        cursor = result["next_cursor"]
    assert len(results) > 2 and not results[-1]["scan_incomplete"]
    assert [i["moment_id"] for i in results[-1]["items"]] == [i["moment_id"] for i in expected]
    repository._caches.clear()
    assert code(lambda: repository.get_moment(expected[0]["moment_id"])) == "index_building"


def index_keys(repository):
    return sorted(k for k in repository._caches if k.endswith("moments:index"))


def test_a_build_completes_when_sns_db_changes_between_its_calls(case, monkeypatch):
    from wechat_bridge.core import budget
    cfg, repository = case
    expected = [i["moment_id"] for i in repository.list_moments()["items"]]
    repository._caches.clear()
    monkeypatch.setattr(budget, "soft_expired", lambda: True)
    cursor = None
    for local_id in range(100, 120):
        result = repository.list_moments(limit=200, cursor=cursor)
        if not result["scan_incomplete"]:
            break
        cursor = result["next_cursor"]
        # WeChat writes between the calls: the stat signature of sns.db changes every time.
        fixture.write(cfg, f"INSERT INTO SnsMessage_tmp3(local_id,create_time) VALUES({local_id},{BASE})")
        assert index_keys(repository) == ["rebuild:moments:index"]
    assert not result["scan_incomplete"] and [i["moment_id"] for i in result["items"]] == expected


def test_a_write_after_a_build_serves_the_old_index_until_the_new_build_completes(case, monkeypatch):
    from wechat_bridge.core import budget
    cfg, repository = case
    old = [i["moment_id"] for i in repository.list_moments()["items"]]
    fixture.write(cfg, "INSERT INTO SnsTimeLine VALUES(510,'fictional-alice',"
                       + fixture.quote(fixture.post(510, AUTHOR, "Fresh post", BASE + 9000, count=0)) + ",NULL)")
    monkeypatch.setattr(budget, "soft_expired", lambda: True)
    served = []
    for _ in range(20):
        result = repository.list_moments(limit=200)
        assert not result["scan_incomplete"] and result["next_cursor"] is None
        served.append([i["moment_id"] for i in result["items"]])
        assert len(index_keys(repository)) <= 2
        if len(served[-1]) > len(old):
            break
    assert served[0] == old and len(served) > 2
    assert len(served[-1]) == len(old) + 1 and served[-1][1:] == old
    assert index_keys(repository) == ["moments:index"]


def test_get_moment_reports_index_building_until_repeated_calls_finish_the_build(case, monkeypatch):
    from wechat_bridge.adapters import moments as sns
    from wechat_bridge.core import budget
    cfg, repository = case
    first = repository.list_moments()["items"][0]
    fixture.write(cfg, "INSERT INTO SnsTimeLine VALUES(511,'fictional-alice',"
                       + fixture.quote(fixture.post(511, AUTHOR, "Newer post", BASE + 9500, count=0)) + ",NULL)")
    with repository._source() as adapter:
        newer = sns.moment_id(adapter.identities, 511)
    monkeypatch.setattr(budget, "soft_expired", lambda: True)
    # The old index still serves a post it holds; a post that only the running build can hold is index_building.
    assert repository.get_moment(first["moment_id"])["moment"]["moment_id"] == first["moment_id"]
    codes = []
    for _ in range(20):
        try:
            found = repository.get_moment(newer)
            break
        except BridgeError as error:
            codes.append(error.code)
    assert codes and set(codes) == {"index_building"}
    assert found["moment"]["text"] == "Newer post"
    # Cold: no complete index at all. Each identical call continues the build until it answers.
    repository._caches.clear()
    codes = []
    for _ in range(20):
        try:
            found = repository.get_moment(first["moment_id"])
            break
        except BridgeError as error:
            codes.append(error.code)
    assert len(codes) >= 2 and set(codes) == {"index_building"}
    assert found["moment"]["moment_id"] == first["moment_id"]
    with pytest.raises(BridgeError) as caught:
        repository.get_moment(sns.moment_id(adapter.identities, 999))
    assert caught.value.code == "moment_not_found"


def test_a_feed_over_the_bound_raises_moments_feed_limit(case, monkeypatch):
    from wechat_bridge.search import moments
    _, repository = case
    monkeypatch.setattr(moments, "MAX_FEED_ENTRIES", 3)
    assert code(repository.list_moments) == "moments_feed_limit"
    assert code(repository.list_moment_notifications) == "moments_feed_limit"


def test_a_page_stops_at_its_byte_bound_and_the_cursor_continues(case, monkeypatch):
    from wechat_bridge.search import moments
    _, repository = case
    expected = [i["moment_id"] for i in repository.list_moments()["items"]]
    monkeypatch.setattr(moments, "PAGE_BYTES", 1)
    items, results = pages(repository.list_moments, limit=50)
    assert [i["moment_id"] for i in items] == expected and all(len(r["items"]) == 1 for r in results)


@pytest.mark.parametrize("change, reason", [
    ("absent", "not_present"), ("keyless", "key_missing"), ("schema", "unsupported_schema")])
def test_an_unavailable_moments_database_fails_only_the_moments_tools(tmp_path, monkeypatch, change, reason):
    from wechat_bridge.core.next_action import for_error
    cfg, repository = live_case(tmp_path, monkeypatch)
    if change == "keyless":
        add_moments(cfg, save_key=False)
    elif change == "schema":
        add_moments(cfg, schema=fixture.SNS_SCHEMA.replace("is_relative_me INTEGER", "is_relative_me TEXT"), rows=False)
    for call in (repository.list_moments, lambda: repository.get_moment("moment_" + ZERO), repository.list_moment_notifications):
        with pytest.raises(BridgeError) as caught:
            call()
        assert (caught.value.code, caught.value.reason) == ("moments_unavailable", reason)
    assert repository.source_status()["moments_status"] == reason
    assert repository.list_conversations()["items"] and repository.search_messages("line")["items"]
    expected = {"not_present": "ask_user", "key_missing": "run_verify_keys", "unsupported_schema": "wait_for_project_update"}
    assert for_error("moments_unavailable", reason=reason) == expected[reason]


@pytest.mark.parametrize("failure, status", [("source_corrupt", "unreadable"), ("key_or_format_mismatch", "unreadable"),
                                             ("source_busy", "busy"), ("query_timeout", "busy")])
def test_an_open_failure_of_sns_db_is_unreadable_or_busy(case, monkeypatch, failure, status):
    from wechat_bridge.adapters import moments
    _, repository = case

    def fail(*arguments, **keywords):
        raise BridgeError(failure)
    monkeypatch.setattr(moments, "open_source", fail)
    assert repository.source_status()["moments_status"] == status
    with pytest.raises(BridgeError) as caught:
        repository.list_moments()
    if status == "busy":
        assert (caught.value.code, caught.value.reason) == ("source_busy", None)
    else:
        assert (caught.value.code, caught.value.reason) == ("moments_unavailable", "unreadable")
        from wechat_bridge.core.next_action import for_error
        assert for_error("moments_unavailable", reason="unreadable") == "run_verify_keys"
    assert repository.list_conversations()["items"]


def test_a_call_timeout_while_binding_sns_db_is_not_hidden(case, monkeypatch):
    from wechat_bridge.adapters import moments
    _, repository = case

    def fail(*arguments, **keywords):
        raise BridgeError("call_timeout")
    monkeypatch.setattr(moments, "open_source", fail)
    assert code(repository.list_moments) == "call_timeout"


def test_status_reports_the_moments_block_without_changing_next_action(tmp_path, monkeypatch):
    from tests.integration.test_shard_key_gap import drop_key
    from wechat_bridge.mcp.service import ToolService
    monkeypatch.setattr("wechat_bridge.environment.doctor", lambda state_dir: {
        "sqlcipher_available": True, "wechat_version": "4.1.15", "wechat_build": "270102", "configured": True})
    cfg, _ = live_case(tmp_path, monkeypatch)
    service = ToolService(cfg)
    status = service.status()
    assert status["moments"] == {"available": False, "error": "moments_unavailable", "reason": "not_present", "next_action": "ask_user"}
    before = status["next_action"]
    add_moments(cfg)
    status = ToolService(cfg).status()
    assert status["moments"] == {"available": True, "error": None, "reason": None, "next_action": "none"}
    drop_key(cfg, fixture.SNS)
    status = ToolService(cfg).status()
    assert status["moments"]["reason"] == "key_missing" and status["moments"]["next_action"] == "run_verify_keys"
    assert status["next_action"] == before


def test_verify_keys_reports_moments_in_its_own_block_and_never_escalates_for_it(tmp_path, monkeypatch, capsys):
    from tests.integration.test_shard_key_gap import drop_key
    from tests.integration.test_text_index_actions import run
    from tests.unit.test_next_action import ENVIRONMENT
    environment = dict(ENVIRONMENT)
    monkeypatch.setattr("wechat_bridge.environment.doctor", lambda state_dir: environment)
    cfg, _ = live_case(tmp_path, monkeypatch)
    _, result = run(cfg, capsys, "verify-keys")
    assert result["next_action"] == "none"
    assert result["moments"] == {"available": False, "error": "moments_unavailable", "reason": "not_present", "next_action": "ask_user"}
    add_moments(cfg)
    _, result = run(cfg, capsys, "verify-keys")
    assert result["next_action"] == "none"
    assert result["moments"] == {"available": True, "error": None, "reason": None, "next_action": "none"}
    drop_key(cfg, fixture.SNS)
    code_, result = run(cfg, capsys, "verify-keys")
    assert (code_, result["ready"], result["next_action"]) == (0, True, "none")
    assert result["moments"] == {"available": False, "error": "moments_unavailable", "reason": "key_missing",
                                 "next_action": "ask_user_consent_for_setup"}
    environment.update({"wechat_version": "4.2.0", "wechat_build": "270348"})  # a build that setup refuses
    _, result = run(cfg, capsys, "verify-keys")
    assert result["next_action"] == "none" and result["moments"]["next_action"] == "wait_for_project_update"


def test_moments_results_never_carry_the_shard_flag(tmp_path, monkeypatch):
    from tests.integration.test_shard_key_gap import drop_key
    from wechat_bridge.mcp.service import ToolService
    monkeypatch.setattr("wechat_bridge.environment.doctor", lambda state_dir: {
        "sqlcipher_available": True, "wechat_version": "4.1.15", "wechat_build": "270102", "configured": True})
    cfg, _ = live_case(tmp_path, monkeypatch)
    add_moments(cfg)
    drop_key(cfg, "message/message_1.db")
    tools = ToolService(cfg)
    assert tools.queries.list_contacts()["key_coverage_incomplete"] is True  # a shard is skipped
    listed = tools.queries.list_moments()
    notes = tools.queries.list_moment_notifications()
    post = tools.queries.get_moment(listed["items"][0]["moment_id"])
    assert listed["items"] and notes["items"] and post["moment"]
    for result in (listed, notes, post):
        assert "key_coverage_incomplete" not in result


def test_the_sql_tool_still_refuses_the_moments_database(case):
    _, repository = case
    assert code(lambda: repository.sql("SELECT tid FROM SnsTimeLine", database=fixture.SNS)) == "sql_target_not_allowed"


def test_mcp_tools_return_pages_and_coded_errors(tmp_path):
    from tests.integration.test_mcp_service import service_case
    from wechat_bridge.mcp.server import create_server
    from mcp import Client
    case, _ = service_case(tmp_path)

    async def scenario(calls):
        async with Client(create_server(case.config)) as client:
            return [await client.call_tool(name, arguments) for name, arguments in calls]
    missing = asyncio.run(scenario([("list_moments", {}), ("get_moment", {"moment_id": "moment_" + ZERO})]))
    assert all(r.is_error for r in missing)
    assert missing[0].structured_content == tool_error('moments_unavailable', 'ask_user', reason='not_present')
    add_moments(case.config)
    listed, notes, bad, wrong = asyncio.run(scenario([
        ("list_moments", {"limit": 2}), ("list_moment_notifications", {}),
        ("get_moment", {"moment_id": "moment_" + "G" * 64}), ("get_moment", {"moment_id": "moment_" + ZERO})]))
    assert not listed.is_error and len(listed.structured_content["items"]) == 2 and listed.structured_content["next_cursor"]
    assert not notes.is_error and len(notes.structured_content["items"]) == 4
    assert bad.structured_content == tool_error('invalid_arguments', 'fix_request')
    assert wrong.structured_content == tool_error('moment_not_found', 'fix_request')
    text = "".join(b.text for r in (listed, notes) for b in r.content if b.type == "text")
    for secret in SECRETS:
        assert secret not in text, secret


def test_a_failed_read_of_feed_only_posts_loses_none_of_them_on_resume(case, monkeypatch):
    from wechat_bridge.adapters import moments as sns
    _, repository = case
    expected = [i["moment_id"] for i in repository.list_moments()["items"]]
    repository._caches.clear()
    real, failed = sns.MomentsSource.rows_at, []

    def busy_once(self, key, columns, rowids):
        if key == "top" and not failed:
            failed.append(key)
            raise BridgeError("source_busy")
        return real(self, key, columns, rowids)
    monkeypatch.setattr(sns.MomentsSource, "rows_at", busy_once)
    assert code(repository.list_moments) == "source_busy" and failed
    assert [i["moment_id"] for i in repository.list_moments()["items"]] == expected


def test_a_build_over_the_bound_is_replaced_once_sns_db_changes(case, monkeypatch):
    from wechat_bridge.search import moments
    cfg, repository = case
    expected = [i["moment_id"] for i in repository.list_moments()["items"]]
    fixture.write(cfg, f"INSERT INTO SnsMessage_tmp3(local_id,create_time) VALUES(200,{BASE})")
    monkeypatch.setattr(moments, "MAX_FEED_ENTRIES", 3)
    assert code(repository.list_moments) == "moments_feed_limit"
    monkeypatch.setattr(moments, "MAX_FEED_ENTRIES", 200000)
    assert code(repository.list_moments) == "moments_feed_limit"   # same sns.db: the failed build answers at once
    assert not repository._caches["rebuild:moments:index"].entries   # it keeps no entries in memory
    fixture.write(cfg, f"INSERT INTO SnsMessage_tmp3(local_id,create_time) VALUES(201,{BASE})")
    assert [i["moment_id"] for i in repository.list_moments()["items"]] == expected
    assert index_keys(repository) == ["moments:index"]


def test_a_rebuild_takes_half_of_the_remaining_time_while_an_old_index_serves(case, monkeypatch):
    from types import SimpleNamespace
    from wechat_bridge.search import moments
    cfg, repository = case
    old = [i["moment_id"] for i in repository.list_moments()["items"]]
    fixture.write(cfg, "INSERT INTO SnsTimeLine VALUES(512,'fictional-alice',"
                       + fixture.quote(fixture.post(512, AUTHOR, "Late post", BASE + 9900, count=0)) + ",NULL)")
    clock = {}

    def remaining():   # each look at the clock finds 3 seconds gone
        clock["left"] -= 3.0
        return clock["left"] + 3.0
    monkeypatch.setattr(moments, "budget", SimpleNamespace(remaining=remaining, soft_expired=lambda: False))
    clock["left"] = 10.0   # half is 5 s: the build stops after its second page and the old index serves
    assert [i["moment_id"] for i in repository.list_moments()["items"]] == old
    clock["left"] = 10.0
    assert [i["moment_id"] for i in repository.list_moments()["items"]][1:] == old
    assert index_keys(repository) == ["moments:index"]
