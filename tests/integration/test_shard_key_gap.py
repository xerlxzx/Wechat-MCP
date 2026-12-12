"""A message shard without a verified key is skipped by the tools, flagged on each result and counted in status."""
import pytest

from tests.integration.test_live_repository import code, live_case
from wechat_bridge.core.config import read_private_json, write_private_json


def drop_key(cfg, relative):
    path = cfg.state_dir / "keys.json"
    manifest = read_private_json(path)
    manifest["entries"] = [e for e in manifest["entries"] if e["relative_path"] != relative]
    write_private_json(path, manifest)


@pytest.fixture
def service(tmp_path, monkeypatch):
    from wechat_bridge.mcp.service import ToolService
    monkeypatch.setattr("wechat_bridge.environment.doctor", lambda state_dir: {
        "sqlcipher_available": True, "wechat_version": "4.1.15", "wechat_build": "270102", "configured": True})
    cfg, _ = live_case(tmp_path, monkeypatch)
    return cfg, ToolService(cfg)


def message_count(service):
    total = 0
    for item in service.queries.list_conversations()["items"]:
        total += len(service.queries.get_messages(item["conversation_id"], limit=200)["items"])
    return total


def test_full_coverage_carries_no_flag(service):
    _, tools = service
    assert "key_coverage_incomplete" not in tools.queries.list_contacts()
    status = tools.status()
    assert status["unreadable_shard_count"] == 0 and "key_coverage_incomplete" not in status
    assert status["next_action"] == "none"


def test_a_shard_without_a_key_is_skipped_and_flagged(service):
    cfg, tools = service
    before = message_count(tools)
    drop_key(cfg, "message/message_1.db")
    contacts = tools.queries.list_contacts()
    assert contacts["key_coverage_incomplete"] is True and contacts["items"]
    chat = tools.queries.list_conversations()["items"][0]["conversation_id"]
    assert tools.queries.get_messages(chat)["key_coverage_incomplete"] is True
    assert tools.missing_attachments()["key_coverage_incomplete"] is True
    assert message_count(tools) < before  # The verified shard is still read.
    status = tools.status()
    assert status["ready_for_local_queries"] is True and status["source_error"] is None
    assert status["unreadable_shard_count"] == 1 and status["key_coverage_incomplete"] is True
    assert status["next_action"] == "run_verify_keys"


def test_the_attachment_metadata_is_flagged_too(service):
    cfg, tools = service
    drop_key(cfg, "message/message_1.db")
    listed = tools.queries.list_attachments()
    assert listed["key_coverage_incomplete"] is True and listed["items"]
    metadata, _ = tools.attachment(listed["items"][0]["attachment_id"])
    assert metadata["key_coverage_incomplete"] is True


@pytest.mark.parametrize("relative", ["session/session.db", "contact/contact.db"])
def test_a_core_database_without_a_key_still_blocks(service, relative):
    cfg, tools = service
    drop_key(cfg, relative)
    assert code(lambda: tools.queries.list_contacts()).code == "key_coverage_incomplete"
    status = tools.status()
    assert status["source_error"] == "key_coverage_incomplete" and status["unreadable_shard_count"] is None
    assert status["next_action"] == "run_verify_keys"


def test_no_readable_shard_blocks(service):
    cfg, tools = service
    for relative in ("message/message_0.db", "message/message_1.db"):
        drop_key(cfg, relative)
    assert code(lambda: tools.queries.list_contacts()).code == "key_coverage_incomplete"


def test_warm_indexes_survive_a_shard_gap_and_its_repair(service):
    from wechat_bridge.core.errors import BridgeError
    cfg, tools = service
    path = cfg.state_dir / "keys.json"
    saved = read_private_json(path)
    chat = tools.queries.list_conversations()["items"][0]["conversation_id"]

    def calls():
        attachments = tools.queries.list_attachments()
        messages = tools.queries.get_messages(chat, limit=200)
        found = {"attachments": attachments, "messages": messages,
                 "search": tools.queries.search_messages("a"),
                 "sql": tools.queries.sql("SELECT count(*) AS n FROM {msg}", conversation_id=chat)}
        for item in messages["items"][:3]:
            found["context"] = tools.queries.get_context(item["message_id"])
        for item in attachments["items"][:3]:
            found["attachment"] = tools.attachment(item["attachment_id"])[0]
        return found

    def ids():
        return {i["message_id"] for item in tools.queries.list_conversations()["items"]
                for i in tools.queries.get_messages(item["conversation_id"], limit=200)["items"]}

    full, every = calls(), ids()
    assert all("key_coverage_incomplete" not in result for result in full.values())
    drop_key(cfg, "message/message_1.db")
    gap = calls()
    assert all(result.get("key_coverage_incomplete") is True for result in gap.values())
    partial = ids()
    assert partial < every
    for message_id in every - partial:
        try:
            tools.queries.get_context(message_id)
        except BridgeError as error:
            assert error.code == "key_coverage_incomplete"  # It may sit in the skipped shard.
        else:
            raise AssertionError("a message of the skipped shard was found")
    write_private_json(path, saved)
    repaired = calls()
    assert all("key_coverage_incomplete" not in result for result in repaired.values())
    assert ids() == every


MISSING = {"message": "message_" + "0" * 64, "attachment": "attachment_" + "0" * 64}


def test_a_miss_while_a_shard_is_skipped_is_not_a_definite_not_found(service):
    from wechat_bridge.attachments import cdn
    cfg, tools = service
    write_private_json(cfg.state_dir / cdn.STATE_FILE, {"version": 1, "enabled": True})
    lookups = {"get_context": lambda: tools.queries.get_context(MISSING["message"]),
               "list_attachments": lambda: tools.queries.list_attachments(MISSING["message"]),
               "get_attachment": lambda: tools.attachment(MISSING["attachment"]),
               "download_from_cdn": lambda: tools.cdn_download(MISSING["attachment"])}
    shard_sql = lambda: tools.queries.sql("SELECT 1 AS one", database="message/message_1.db")
    assert {name: code(call).code for name, call in lookups.items()} == {
        "get_context": "message_not_found", "list_attachments": "message_not_found",
        "get_attachment": "attachment_not_found", "download_from_cdn": "attachment_not_found"}
    assert shard_sql()["results"]
    drop_key(cfg, "message/message_1.db")
    lookups["sql"] = shard_sql
    assert {name: code(call).code for name, call in lookups.items()} == dict.fromkeys(lookups, "key_coverage_incomplete")
    # A database that does not exist keeps its own code.
    assert code(lambda: tools.queries.sql("SELECT 1", database="message/message_9.db")).code == "sql_unknown_database"
